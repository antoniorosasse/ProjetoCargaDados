# /home/neto/ProjetosPython/ProjetoCargaDados/etl/management/commands/precalcular_pontos_cnae.py
"""Pre-calcula c_mapa_pontos_cnae: um ponto por estabelecimento com coordenada.

Diferente de c_mapa_cnae (agregado por celula), esta tabela guarda a
coordenada de cada estabelecimento, com CNAE/situacao/matriz. Assim a
contagem dentro de um raio pode ser exata, usando indice por CNAE + bbox.

A coordenada segue a mesma regra do site: endereco (c_estab_geo) quando existe
e a folga do CEP e' <= 1 km; senao o centroide do CEP (c_ceps).

Uso:
    python manage.py precalcular_pontos_cnae --reconstruir
    python manage.py precalcular_pontos_cnae --uf SC,PR
    python manage.py precalcular_pontos_cnae --status
    python manage.py precalcular_pontos_cnae --incremental --uf SC
"""
import sys
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from etl.conexoes.postgres import get_postgres_connection

TABELA = 'c_mapa_pontos_cnae'
BUILD = 'c_mapa_pontos_cnae_build'

DDL_TABELA = """
CREATE TABLE IF NOT EXISTS {tabela} (
    cnpj_completo    char(14)      NOT NULL,
    uf               char(2)       NOT NULL,
    cnae_subclasse   integer       NOT NULL,
    cd_sit_cadastro  smallint      NOT NULL,
    cd_matriz_filial smallint      NOT NULL,
    latitude         numeric(9,6)  NOT NULL,
    longitude        numeric(9,6)  NOT NULL
)
"""

DDL_BUILD = """
CREATE TABLE {build} (
    cnpj_completo    char(14)      NOT NULL,
    uf               char(2)       NOT NULL,
    cnae_subclasse   integer       NOT NULL,
    cd_sit_cadastro  smallint      NOT NULL,
    cd_matriz_filial smallint      NOT NULL,
    latitude         numeric(9,6)  NOT NULL,
    longitude        numeric(9,6)  NOT NULL
)
"""

SQL_UF = """
INSERT INTO {tabela} (
    cnpj_completo, uf, cnae_subclasse, cd_sit_cadastro,
    cd_matriz_filial, latitude, longitude
)
SELECT e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv,
       e.uf,
       e.cnae_principal,
       e.cd_sit_cadastro,
       e.cd_matriz_filial,
       CASE WHEN g.latitude IS NOT NULL
             AND coalesce(f.folga_km, 0) <= 1
            THEN g.latitude ELSE c.latitude END,
       CASE WHEN g.latitude IS NOT NULL
             AND coalesce(f.folga_km, 0) <= 1
            THEN g.longitude ELSE c.longitude END
  FROM c_estabelecimentos e
  LEFT JOIN c_estab_geo g
         ON g.cnpj_completo = e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv
  LEFT JOIN c_ceps c ON c.cep = e.cep
  LEFT JOIN c_ceps_folga f ON f.cep = e.cep
 WHERE e.uf = %(uf)s
   AND CASE WHEN g.latitude IS NOT NULL
             AND coalesce(f.folga_km, 0) <= 1
            THEN g.latitude ELSE c.latitude END IS NOT NULL
   AND CASE WHEN g.latitude IS NOT NULL
             AND coalesce(f.folga_km, 0) <= 1
            THEN g.longitude ELSE c.longitude END IS NOT NULL
"""

SQL_INDICES = [
    'CREATE UNIQUE INDEX {prefixo}_cnpj ON {tabela} (cnpj_completo)',
    'CREATE INDEX {prefixo}_cnae_geo ON {tabela} '
    '(cnae_subclasse, latitude, longitude)',
    'CREATE INDEX {prefixo}_uf_geo ON {tabela} (uf, latitude, longitude)',
]


class Command(BaseCommand):
    help = 'Pre-calcula c_mapa_pontos_cnae (um ponto por estabelecimento).'

    def add_arguments(self, parser):
        parser.add_argument('--uf', default='',
                            help='UF ou lista separada por virgula (default: todas)')
        parser.add_argument('--incremental', action='store_true',
                            help='atualiza as UFs pedidas na tabela final')
        parser.add_argument('--retomar', action='store_true',
                            help='reaproveita o staging existente')
        parser.add_argument('--status', action='store_true',
                            help='mostra o andamento e nao carrega nada')

    def _ufs(self, conn, valor):
        if valor:
            lista = [u.strip().upper() for u in valor.split(',') if u.strip()]
        else:
            with conn.cursor() as cur:
                cur.execute('SELECT DISTINCT uf FROM c_estabelecimentos '
                            'WHERE uf IS NOT NULL ORDER BY uf')
                lista = [r[0] for r in cur.fetchall()]
        if not lista:
            raise CommandError('Nenhuma UF encontrada.')
        return lista

    def _status(self, conn):
        with conn.cursor() as cur:
            for tabela in (BUILD, TABELA):
                cur.execute('SELECT to_regclass(%s)', [f'public.{tabela}'])
                if not cur.fetchone()[0]:
                    self.stdout.write(f'{tabela}: nao existe')
                    continue
                cur.execute(f'SELECT count(*), pg_size_pretty(pg_total_relation_size(%s)) '
                            f'FROM {tabela}', [tabela])
                n, tam = cur.fetchone()
                self.stdout.write(f'{tabela}: {int(n):,} linhas, {tam}'
                                  .replace(',', '.'))
                cur.execute(f'SELECT uf, count(*) FROM {tabela} GROUP BY uf ORDER BY uf')
                for uf, n_uf in cur.fetchall():
                    self.stdout.write(f'  {uf}: {int(n_uf):,}'
                                      .replace(',', '.'))

    def _criar_indices(self, cur, tabela):
        prefixo = 'idx_mapa_pontos_stg_' + str(int(time.time()))
        for sql in SQL_INDICES:
            cur.execute(sql.format(prefixo=prefixo, tabela=tabela))

    def handle(self, *args, **options):
        conn = get_postgres_connection()
        conn.autocommit = False
        if options.get('status'):
            self._status(conn)
            conn.close()
            return
        ufs = self._ufs(conn, options.get('uf'))
        try:
            with conn.cursor() as cur:
                if options['incremental']:
                    cur.execute(DDL_TABELA.format(tabela=TABELA))
                    conn.commit()
                    alvo = TABELA
                    self.stdout.write(f'Incremental em {alvo}.')
                else:
                    if options['retomar']:
                        cur.execute('SELECT to_regclass(%s)', [f'public.{BUILD}'])
                        if not cur.fetchone()[0]:
                            raise CommandError(f'{BUILD} nao existe para retomar.')
                    else:
                        cur.execute(f'DROP TABLE IF EXISTS {BUILD}')
                        cur.execute(DDL_BUILD.format(build=BUILD))
                    conn.commit()
                    alvo = BUILD
                    self.stdout.write(f'Staging em {alvo}.')

                for uf in ufs:
                    ini = time.time()
                    cur.execute(f'DELETE FROM {alvo} WHERE uf=%s', [uf])
                    conn.commit()
                    cur.execute(SQL_UF.format(tabela=alvo), {'uf': uf})
                    conn.commit()
                    cur.execute(f'SELECT count(*) FROM {alvo} WHERE uf=%s', [uf])
                    n = int(cur.fetchone()[0])
                    self.stdout.write(
                        f'  {uf}: {n:,} pontos ({time.time() - ini:.1f}s)'
                        .replace(',', '.'))
                    sys.stdout.flush()

                ini = time.time()
                self.stdout.write('Criando indices...')
                self._criar_indices(cur, alvo)
                conn.commit()
                cur.execute(f'ANALYZE {alvo}')
                conn.commit()
                self.stdout.write(f'Indices/ANALYZE em {time.time() - ini:.1f}s.')

                if not options['incremental']:
                    cur.execute("SELECT to_regclass('public." + TABELA + "')")
                    existe = bool(cur.fetchone()[0])
                    if existe:
                        cur.execute(f'DROP TABLE IF EXISTS {TABELA}_old')
                        cur.execute(f'ALTER TABLE {TABELA} RENAME TO {TABELA}_old')
                    cur.execute(f'ALTER TABLE {BUILD} RENAME TO {TABELA}')
                    if existe:
                        cur.execute(f'DROP TABLE {TABELA}_old')
                    conn.commit()

                with conn.cursor() as cur2:
                    cur2.execute(f'SELECT count(*), '
                                 f'pg_size_pretty(pg_total_relation_size(%s)) '
                                 f'FROM {TABELA}', [TABELA])
                    n, tam = cur2.fetchone()
                self.stdout.write(self.style.SUCCESS(
                    f'OK: {TABELA}: {int(n):,} linhas, {tam}'
                    .replace(',', '.')))
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
