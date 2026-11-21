"""Testes do ETL.

Cobrem os dois pontos onde um erro silencioso custa dados: a conversao de
data e a aplicacao do `--filtro` no chunk. Nenhum teste abre conexao com
Postgres/Mongo: `CNPJProcessor` so e instanciado e `_transformar_chunk`
trabalha em memoria.
"""
import pandas as pd
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from etl.management.commands.migrar_postgres_para_mongo import validar_filtro
from etl.processadores.cnpj_processor import CNPJProcessor, _valor_numerico


def _processador(filtro=None, tabela='c_estabelecimentos'):
    return CNPJProcessor('lote.zip', tabela, filtro=filtro)


class ConversaoDeDataTests(SimpleTestCase):
    """Data invalida tem que virar NaT, nunca a data de hoje."""

    def test_data_aaaammdd_vira_timestamp(self):
        saida = _processador()._transformar_chunk(
            pd.DataFrame({'dt_sit_cadastro': ['20200131']})
        )
        self.assertEqual(saida['dt_sit_cadastro'].iloc[0], pd.Timestamp('2020-01-31'))

    def test_data_inexistente_vira_nat(self):
        saida = _processador()._transformar_chunk(
            pd.DataFrame({'dt_ini': ['20201345']})
        )
        self.assertTrue(pd.isna(saida['dt_ini'].iloc[0]))

    def test_data_vazia_vira_nat_e_a_valida_passa(self):
        saida = _processador()._transformar_chunk(
            pd.DataFrame({'dt_sit_cadastro': ['', '20200131']})
        )
        self.assertTrue(pd.isna(saida['dt_sit_cadastro'].iloc[0]))
        self.assertEqual(saida['dt_sit_cadastro'].iloc[1], pd.Timestamp('2020-01-31'))


class FiltroTests(SimpleTestCase):
    """Regressao: valor decimal em >= <= > < era descartado em silencio."""

    def test_maior_igual_com_decimal_filtra(self):
        df = pd.DataFrame({'capital_social': [500.0, 1000.5, 2000.0]})
        saida = _processador(filtro='capital_social >= 1000.5')._transformar_chunk(df)
        self.assertEqual(len(saida), 2)

    def test_igualdade_numerica(self):
        df = pd.DataFrame({'cd_sit_cadastro': [1, 2, 2, 8]})
        saida = _processador(filtro='cd_sit_cadastro == 2')._transformar_chunk(df)
        self.assertEqual(sorted(saida['cd_sit_cadastro']), [2, 2])

    def test_diferente_com_texto(self):
        df = pd.DataFrame({'uf': ['PR', 'SC', 'PR']})
        saida = _processador(filtro='uf != SC')._transformar_chunk(df)
        self.assertEqual(list(saida['uf']), ['PR', 'PR'])

    def test_valor_nao_numerico_em_maior_igual_avisa_e_nao_filtra(self):
        mensagens = []
        processador = _processador(filtro='uf >= SP')
        processador._write = mensagens.append
        saida = processador._transformar_chunk(pd.DataFrame({'uf': ['PR', 'SC']}))
        self.assertEqual(len(saida), 2)
        self.assertTrue(any('nao e numero' in msg for msg in mensagens), mensagens)

    def test_coluna_inexistente_avisa_e_nao_filtra(self):
        mensagens = []
        processador = _processador(filtro='coluna_que_nao_existe == 1')
        processador._write = mensagens.append
        saida = processador._transformar_chunk(pd.DataFrame({'uf': ['PR', 'SC']}))
        self.assertEqual(len(saida), 2)
        self.assertTrue(any('nao existe' in msg for msg in mensagens), mensagens)


class ValorNumericoTests(SimpleTestCase):
    def test_int_float_e_texto(self):
        self.assertEqual(_valor_numerico('10'), 10)
        self.assertEqual(_valor_numerico('10.5'), 10.5)
        self.assertIsNone(_valor_numerico('SP'))
        self.assertIsNone(_valor_numerico("'PR'"))


class ValidarFiltroTests(SimpleTestCase):
    """O --filtro entra no WHERE por interpolacao: tem que ser conferido."""

    VALIDOS = [
        'cd_sit_cadastro != 8',
        'uf = \'PR\' AND cd_sit_cadastro = 2',
        'cd_sit_cadastro IN (1, 2)',
        'capital_social >= 1000.5',
        'nome_fantasia ILIKE \'%MERCADO%\'',
    ]

    INVALIDOS = [
        '1=1; DROP TABLE c_empresas',
        'cd_sit_cadastro != 8; DELETE FROM c_estabelecimentos',
        '1=1 -- comentario',
        'pg_sleep(10)',
        'cd_sit_cadastro != (SELECT 1)',
        'uf = PR',
    ]

    def test_filtros_validos_passam(self):
        for filtro in self.VALIDOS:
            with self.subTest(filtro=filtro):
                self.assertEqual(validar_filtro(filtro), filtro)

    def test_filtros_com_injecao_sao_recusados(self):
        for filtro in self.INVALIDOS:
            with self.subTest(filtro=filtro):
                with self.assertRaises(CommandError):
                    validar_filtro(filtro)

    def test_filtro_vazio_e_recusado(self):
        for filtro in ('', '   '):
            with self.subTest(filtro=filtro):
                with self.assertRaises(CommandError):
                    validar_filtro(filtro)

