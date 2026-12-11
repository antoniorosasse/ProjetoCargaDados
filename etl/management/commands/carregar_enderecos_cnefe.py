# /home/neto/ProjetosPython/ProjetoCargaDados/etl/management/commands/carregar_enderecos_cnefe.py
"""Grava a coordenada do ENDERECO de cada estabelecimento em c_estab_geo.

Problema que resolve: a base da RFB guarda logradouro e numero, mas nao a
coordenada. O `c_ceps` tem a coordenada do CEP (a media dos enderecos que ele
cobre), o que empilha milhares de empresas num ponto so - em Joinville/10 km a
mediana e 27 por CEP e o maximo 5.333. O CNEFE 2022 do IBGE tem a coordenada
de cada endereco (CEP + logradouro + numero), entao este comando casa as duas
bases e grava o ponto do endereco.

Tabela (uma linha por estabelecimento, PK no CNPJ completo):

    cnpj_completo  varchar(14) PRIMARY KEY
    latitude       numeric(9,6)
    longitude      numeric(9,6)
    precisao       varchar(6)  'exato' (CEP+logradouro+numero) ou
                               'rua'   (CEP+logradouro, numero sem par)
    atualizado_em  timestamp

Casamento (dois niveis, medidos em 24/11/2026 em SC):

    1. exato  - CEP + logradouro canonico + numero
    2. rua    - CEP + logradouro; a coordenada e a media dos enderecos daquela
                rua no CEP
    O que sobra fica sem linha em c_estab_geo e o app continua usando o c_ceps.
    Medido em SC (10/12/2026, normalizacao ampliada): 51,2% exato + 20,6%
    de rua = 71,8% (2.614.679 de 3.639.756). A validacao em 20 mil amostras
    mostrou 68,4% -> 71,7% no casamento de logradouro (+3,3 p.p.) com a
    ampliacao das tabelas de titulos/abreviacoes/numeros. Em Joinville
    (24/11/2026): 65,1% + 23,3% = 88,5% (cidade grande casa melhor).

Normalizacao (a parte que decide o resultado): acento, caixa e pontuacao fora;
o logradouro do CNEFE vem separado em tipo (`NOM_TIPO_SEGLOGR`) e titulo
(`NOM_TITULO_SEGLOGR`), entao as duas bases sao canonizadas para a mesma forma
(titulo expandido e removido: 'DR JOAO COLIN' e 'DOUTOR JOAO COLIN' viram
'JOAO COLIN'); numero 'S/N', 'SN' e '0' viram vazio nos dois lados.

Fonte: `~/ProjetosPython/DataSetsTeste/Ceps/cnefe/NN_UF.zip` (um zip por UF).
Roda no local (o ProjetoCargaDados nao existe na VPS); o cnpj_interface apenas
le a tabela. Como e idempotente, pode rodar por UF quantas vezes quiser.

Uso:
    python manage.py carregar_enderecos_cnefe --criar
    python manage.py carregar_enderecos_cnefe --uf SC
    python manage.py carregar_enderecos_cnefe --todas
    python manage.py carregar_enderecos_cnefe --uf SC --dry-run
    python manage.py carregar_enderecos_cnefe --uf SC --limite 5000

Memoria: o dicionario do CNEFE fica inteiro em RAM. SP (22,9 M enderecos)
passa de ~9 GB e estoura em maquina com pouca RAM livre; para isso o
--cep-prefixo processa so uma faixa de CEP (o dicionario cai para ~0,5 GB).
Os zips fatiados ficam em DataSetsTeste/Ceps/cnefe/sp_split/ (gerados por
`split_sp2.py`; o CNEFE 2022 e estatico, entao o fatiado e reaproveitavel
entre cargas da RFB).

    python manage.py carregar_enderecos_cnefe --uf SP --cep-prefixo 01 \
        --arquivo ~/ProjetosPython/DataSetsTeste/Ceps/cnefe/sp_split/35_SP_01.zip
"""
import csv
import io
import os
import time
import unicodedata
import zipfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from etl.conexoes.postgres import get_postgres_connection

PASTA_CNEFE = Path('/home/neto/ProjetosPython/DataSetsTeste/Ceps/cnefe')

# UF -> arquivo do CNEFE (o numero e o codigo IBGE da UF).
ARQUIVOS = {
    'RO': '11_RO.zip', 'AC': '12_AC.zip', 'AM': '13_AM.zip', 'RR': '14_RR.zip',
    'PA': '15_PA.zip', 'AP': '16_AP.zip', 'TO': '17_TO.zip', 'MA': '21_MA.zip',
    'PI': '22_PI.zip', 'CE': '23_CE.zip', 'RN': '24_RN.zip', 'PB': '25_PB.zip',
    'PE': '26_PE.zip', 'AL': '27_AL.zip', 'SE': '28_SE.zip', 'BA': '29_BA.zip',
    'MG': '31_MG.zip', 'ES': '32_ES.zip', 'RJ': '33_RJ.zip', 'SP': '35_SP.zip',
    'PR': '41_PR.zip', 'SC': '42_SC.zip', 'RS': '43_RS.zip', 'MS': '50_MS.zip',
    'MT': '51_MT.zip', 'GO': '52_GO.zip', 'DF': '53_DF.zip',
}

# Abreviacoes de titulo/patente que a RFB usa e o CNEFE escreve por extenso
# (ou o contrario). A canonizacao expande e depois REMOVE o titulo dos dois
# lados: 'DR JOAO COLIN' == 'DOUTOR JOAO COLIN' == 'JOAO COLIN'.
ABREVIACOES = {
    'DR': 'DOUTOR', 'DRA': 'DOUTORA', 'PROF': 'PROFESSOR', 'PROFA': 'PROFESSORA',
    'ENG': 'ENGENHEIRO', 'ENGA': 'ENGENHEIRA', 'CEL': 'CORONEL', 'COR': 'CORONEL',
    'PREF': 'PREFEITO', 'MAL': 'MARECHAL', 'GEN': 'GENERAL', 'TEN': 'TENENTE',
    'CAP': 'CAPITAO', 'MAJ': 'MAJOR', 'MIN': 'MINISTRO', 'DEL': 'DELEGADO',
    'DEP': 'DEPUTADO', 'SEN': 'SENADOR', 'VER': 'VEREADOR', 'MSGR': 'MONSENHOR',
    'MONS': 'MONSENHOR',
    # 10/12/2026: variantes vistas nos nao-casados (analise em SC).
    'GERAL': 'GENERAL', 'CONS': 'CONSELHEIRO', 'ALM': 'ALMIRANTE',
    'VIS': 'VISCONDE', 'MARQ': 'MARQUES',
}
TITULOS = {
    'DOUTOR', 'DOUTORA', 'PROFESSOR', 'PROFESSORA', 'ENGENHEIRO', 'ENGENHEIRA',
    'CORONEL', 'PREFEITO', 'MARECHAL', 'GENERAL', 'TENENTE', 'CAPITAO', 'MAJOR',
    'MINISTRO', 'DELEGADO', 'DEPUTADO', 'SENADOR', 'VEREADOR', 'PADRE', 'FREI',
    'BISPO', 'MONSENHOR', 'IRMA', 'IRMAO', 'DOM', 'DONA',
    # 10/12/2026: cargos/titulos que a RFB traz e o CNEFE nao (analise dos
    # nao-casados em SC). Sao removidos dos DOIS lados, entao o casamento
    # continua simetrico: 'ALMIRANTE TAMANDARE' == 'TAMANDARE'.
    'PRESIDENTE', 'GOVERNADOR', 'ALMIRANTE', 'DUQUE', 'BARAO',
    'EXPEDICIONARIO', 'MADRE', 'DESEMBARGADOR', 'PAPA', 'SENHORA',
    'JORNALISTA', 'CONSELHEIRO', 'PRINCESA', 'CONSUL', 'VISCONDE',
    'MARQUES', 'CONDE', 'IMPERADOR', 'PRINCIPE',
}
SEM_NUMERO = {'', 'SN', 'S N', 'S/N', '0', '00', '000'}

# Numeros em palavra/romano que as duas bases grafam de formas diferentes
# ('7 DE SETEMBRO' x 'SETE DE SETEMBRO', 'XV' x '15'). Viram digito nos DOIS
# lados, entao o casamento nao perde.
NUMEROS = {
    'UM': '1', 'DOIS': '2', 'TRES': '3', 'QUATRO': '4', 'CINCO': '5',
    'SEIS': '6', 'SETE': '7', 'OITO': '8', 'NOVE': '9', 'DEZ': '10',
    'ONZE': '11', 'DOZE': '12', 'TREZE': '13', 'QUATORZE': '14',
    'CATORZE': '14', 'QUINZE': '15', 'DEZESSEIS': '16', 'DEZESSETE': '17',
    'DEZOITO': '18', 'DEZENOVE': '19', 'VINTE': '20',
}
ROMANOS = {
    'I': '1', 'II': '2', 'III': '3', 'IV': '4', 'V': '5', 'VI': '6',
    'VII': '7', 'VIII': '8', 'IX': '9', 'X': '10', 'XI': '11', 'XII': '12',
    'XIII': '13', 'XIV': '14', 'XV': '15', 'XVI': '16', 'XVII': '17',
    'XVIII': '18', 'XIX': '19', 'XX': '20',
}

SQL_CRIAR = """
    CREATE TABLE IF NOT EXISTS c_estab_geo (
        cnpj_completo varchar(14) PRIMARY KEY,
        latitude      numeric(9,6) NOT NULL,
        longitude     numeric(9,6) NOT NULL,
        precisao      varchar(6) NOT NULL,
        atualizado_em timestamp NOT NULL DEFAULT now()
    )
"""

SQL_TEMP = """
    CREATE TEMP TABLE IF NOT EXISTS tmp_estab_geo (
        cnpj_completo varchar(14),
        latitude      numeric(9,6),
        longitude     numeric(9,6),
        precisao      varchar(6)
    )
"""

SQL_DROP_TEMP = 'DROP TABLE IF EXISTS tmp_estab_geo'

SQL_UPSERT = """
    INSERT INTO c_estab_geo (cnpj_completo, latitude, longitude, precisao)
    SELECT cnpj_completo, latitude, longitude, precisao FROM tmp_estab_geo
    ON CONFLICT (cnpj_completo) DO UPDATE
       SET latitude = EXCLUDED.latitude,
           longitude = EXCLUDED.longitude,
           precisao = EXCLUDED.precisao,
           atualizado_em = now()
"""

SQL_ROWS_UF = """
    SELECT cnpj_basico || cnpj_ordem || cnpj_dv AS cnpj_completo,
           cep, logradouro, numero
      FROM c_estabelecimentos
     WHERE uf = %s
"""

SQL_RESUMO = """
    SELECT count(*)                                          AS linhas,
           count(*) FILTER (WHERE precisao = 'exato')        AS exatos,
           count(*) FILTER (WHERE precisao = 'rua')          AS de_rua,
           pg_size_pretty(pg_total_relation_size('c_estab_geo')) AS tamanho
      FROM c_estab_geo
"""


def normalizar(texto):
    """Minusculas/acentos/pontuacao fora, espacos colapsados."""
    texto = unicodedata.normalize('NFKD', str(texto or ''))
    texto = texto.encode('ascii', 'ignore').decode()
    texto = ''.join(c if c.isalnum() or c == ' ' else ' ' for c in texto).upper()
    return ' '.join(texto.split())


def canonico(texto):
    """Logradouro canonico: normaliza, expande abreviacao/numero e tira o titulo."""
    tokens = []
    for t in normalizar(texto).split():
        t = ABREVIACOES.get(t, t)
        t = NUMEROS.get(t, t)
        t = ROMANOS.get(t, t)
        tokens.append(t)
    return ' '.join(t for t in tokens if t not in TITULOS)


# Tipos de logradouro que a RFB as vezes inclui no nome e o CNEFE guarda em
# coluna separada (`NOM_TIPO_SEGLOGR`). Para casar as duas bases, o nome do
# CNEFE e indexado nas duas formas (com e sem o tipo) e o da RFB tambem e
# testado sem o tipo quando comeca com um deles.
TIPOS_LOGRADOURO = (
    'RUA', 'AV', 'AVENIDA', 'ALAMEDA', 'TRAVESSA', 'TV', 'ESTRADA', 'RODOVIA',
    'PRACA', 'LARGO', 'SERVIDAO', 'VIA', 'VIELA', 'BECO', 'CAMINHO', 'PASSAGEM',
    'MARGINAL', 'ACESSO',
)


def nomes_do_cnefe(linha):
    """Formas canonicas do logradouro no CNEFE: nome e tipo+nome."""
    nomes = set()
    nome = canonico(linha['NOM_SEGLOGR'])
    if nome:
        nomes.add(nome)
    tipo = normalizar(linha['NOM_TIPO_SEGLOGR'])
    if tipo and nome:
        nomes.add(canonico(f'{tipo} {linha["NOM_SEGLOGR"]}'))
    return nomes


def sem_tipo_logradouro(nome):
    """'RUA SAO JOAO' -> 'SAO JOAO'; devolve None quando nao ha tipo."""
    for tipo in TIPOS_LOGRADOURO:
        if nome.startswith(tipo + ' '):
            return nome[len(tipo) + 1:]
    return None


def numero_canonico(texto):
    """Numero comparavel: 'S/N', 'SN' e '0' viram vazio nos dois lados."""
    n = normalizar(texto)
    return '' if n in SEM_NUMERO else n


class Command(BaseCommand):
    help = 'Grava em c_estab_geo a coordenada do endereco (CNEFE 2022) por CNPJ'

    def add_arguments(self, parser):
        parser.add_argument('--criar', action='store_true',
                            help='Cria a tabela c_estab_geo se nao existir (DDL)')
        parser.add_argument('--uf', type=str,
                            help='Carrega so esta UF (ex.: SC)')
        parser.add_argument('--todas', action='store_true',
                            help='Carrega as 27 UFs (demora horas)')
        parser.add_argument('--arquivo', type=str,
                            help='Caminho do zip do CNEFE (padrao: DataSetsTeste/Ceps/cnefe)')
        parser.add_argument('--cep-prefixo', type=str, dest='cep_prefixo',
                            help='Processa so CEPs com este prefixo (ex.: 0). '
                                 'Reduz a memoria para UFs grandes (SP).')
        parser.add_argument('--limite', type=int,
                            help='Processa no maximo N estabelecimentos da UF (teste)')
        parser.add_argument('--dry-run', action='store_true',
                            help='Mede o casamento sem gravar em c_estab_geo')
        parser.add_argument('--timeout', type=int, default=3600,
                            help='statement_timeout em segundos (padrao: 3600)')

    def handle(self, *args, **options):
        if options['uf'] and options['todas']:
            raise CommandError('use --uf ou --todas, nao os dois')
        if options['todas']:
            ufs = list(ARQUIVOS)
        elif options['uf']:
            ufs = [options['uf'].upper()]
            if ufs[0] not in ARQUIVOS:
                raise CommandError(f'UF desconhecida: {ufs[0]}')
        elif not options['criar']:
            raise CommandError('informe --uf XX, --todas ou --criar')
        else:
            ufs = []

        conn = get_postgres_connection()
        # A leitura da RFB usa cursor nomeado (server-side, sem carregar 74 M
        # linhas na memoria) e uma conexao propria: o COPY de c_estab_geo
        # commita por lote, e commit invalida cursor nomeado.
        conn_rfb = get_postgres_connection()
        cur = conn.cursor()
        try:
            if options['criar']:
                cur.execute(SQL_CRIAR)
                conn.commit()
                self.stdout.write(self.style.SUCCESS('Tabela c_estab_geo verificada/criada'))

            cur.execute("SELECT to_regclass('c_estab_geo')")
            if cur.fetchone()[0] is None and not options['dry_run']:
                raise CommandError('c_estab_geo nao existe: rode com --criar')

            if not ufs:
                self.stdout.write(self.style.SUCCESS(
                    'So o DDL: use --uf XX ou --todas para carregar'))
                return
            cur.execute(f"SET statement_timeout = '{options['timeout']}s'")
            if not options['dry_run']:
                cur.execute(SQL_TEMP)

            for uf in ufs:
                self.carregar_uf(conn, cur, conn_rfb, uf, options)

            if not options['dry_run']:
                cur.execute(SQL_RESUMO)
                linha = cur.fetchone()
                self.stdout.write(self.style.SUCCESS(
                    f'c_estab_geo: {linha[0]} linhas ({linha[1]} exatos, {linha[2]} de rua), '
                    f'{linha[3]}'))
        finally:
            if not options['dry_run']:
                try:
                    cur.execute(SQL_DROP_TEMP)
                    conn.commit()
                except Exception:
                    conn.rollback()
            conn_rfb.close()
            conn.close()

    def carregar_uf(self, conn, cur, conn_rfb, uf, options):
        arquivo = Path(options['arquivo']) if options['arquivo'] else PASTA_CNEFE / ARQUIVOS[uf]
        if not arquivo.is_file():
            raise CommandError(f'CNEFE nao encontrado: {arquivo}')

        inicio = time.time()
        # 1) agrega o CNEFE por chave: exato (cep, rua, numero) e rua (cep, rua).
        exato, rua = {}, {}
        enderecos = 0
        with zipfile.ZipFile(arquivo) as z:
            nome = z.infolist()[0].filename
            with z.open(nome) as f:
                leitor = csv.DictReader(
                    io.TextIOWrapper(f, encoding='utf-8', errors='replace'),
                    delimiter=';')
                prefixo = (options.get('cep_prefixo') or '').strip()
                for linha in leitor:
                    cep = (linha['CEP'] or '').strip()
                    if len(cep) != 8:
                        continue
                    if prefixo and not cep.startswith(prefixo):
                        continue
                    try:
                        lat = float(linha['LATITUDE'])
                        lon = float(linha['LONGITUDE'])
                    except (TypeError, ValueError):
                        continue
                    if not (-34.0 <= lat <= 6.5 and -74.5 <= lon <= -32.0):
                        continue
                    enderecos += 1
                    nomes = nomes_do_cnefe(linha)
                    if not nomes:
                        continue
                    numero = numero_canonico(linha['NUM_ENDERECO'])
                    for nome_rua in nomes:
                        for chave, destino in (
                            ((cep, nome_rua, numero), exato),
                            ((cep, nome_rua), rua),
                        ):
                            item = destino.get(chave)
                            if item is None:
                                destino[chave] = [lat, lon, 1]
                            else:
                                item[0] += lat
                                item[1] += lon
                                item[2] += 1
        self.stdout.write(
            f'{uf}: {enderecos} enderecos do CNEFE, {len(exato)} chaves exatas, '
            f'{len(rua)} ruas ({time.time() - inicio:.0f}s)')

        # 2) percorre os estabelecimentos da UF e monta o CSV para o COPY.
        sql = SQL_ROWS_UF
        params = [uf]
        if options.get('cep_prefixo'):
            sql += ' AND cep LIKE %s'
            params.append(options['cep_prefixo'] + '%')
        if options['limite']:
            sql += ' LIMIT %s'
            params.append(options['limite'])
        cur_rfb = conn_rfb.cursor(name=f'rfb_{uf}')
        cur_rfb.itersize = 50000
        cur_rfb.execute(sql, params)
        buffer = io.StringIO()
        lote = 0
        total = exatos = de_rua = 0
        for cnpj, cep, logradouro, numero in cur_rfb:
            total += 1
            nome = canonico(logradouro)
            if not cep or not nome:
                continue
            numero = numero_canonico(numero)
            candidatos = [nome]
            sem_tipo = sem_tipo_logradouro(nome)
            if sem_tipo:
                candidatos.append(sem_tipo)
            alvo = None
            precisao = 'exato'
            for candidato in candidatos:
                alvo = exato.get((cep, candidato, numero))
                if alvo is not None:
                    break
            if alvo is None:
                precisao = 'rua'
                for candidato in candidatos:
                    alvo = rua.get((cep, candidato))
                    if alvo is not None:
                        break
            if alvo is None:
                continue
            lat, lon, n = alvo
            buffer.write(f'{cnpj},{lat / n:.6f},{lon / n:.6f},{precisao}\n')
            if precisao == 'exato':
                exatos += 1
            else:
                de_rua += 1
            lote += 1
            if lote >= 50000:
                self._copiar(conn, cur, buffer, options)
                lote = 0
        if lote:
            self._copiar(conn, cur, buffer, options)
        cur_rfb.close()

        casados = exatos + de_rua
        self.stdout.write(self.style.SUCCESS(
            f'{uf}: {total} estabelecimentos, {casados} com endereco '
            f'({100 * casados / max(total, 1):.1f}%): {exatos} exatos, {de_rua} de rua '
            f'({time.time() - inicio:.0f}s)'))

    def _copiar(self, conn, cur, buffer, options):
        """COPY do lote para a temp e upsert em c_estab_geo (idempotente)."""
        buffer.seek(0)
        cur.copy_expert(
            'COPY tmp_estab_geo (cnpj_completo, latitude, longitude, precisao) '
            'FROM STDIN WITH (FORMAT csv)', buffer)
        buffer.seek(0)
        buffer.truncate(0)
        if options['dry_run']:
            cur.execute('DELETE FROM tmp_estab_geo')
            conn.commit()
            return
        cur.execute(SQL_UPSERT)
        cur.execute('DELETE FROM tmp_estab_geo')
        conn.commit()
