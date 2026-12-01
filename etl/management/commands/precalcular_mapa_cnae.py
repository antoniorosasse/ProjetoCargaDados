# /home/neto/ProjetosPython/ProjetoCargaDados/etl/management/commands/precalcular_mapa_cnae.py
"""Pre-calcula c_mapa_cnae: contagem de estabelecimentos por celula e CNAE.

Uma linha por:

    uf + celula de ~1,1 km + subclasse CNAE + situacao + matriz

A celula usa a coordenada do endereco (c_estab_geo) quando existe; senao cai
no centroide do CEP (c_ceps). A tabela e' a base de leitura para contagens
rapidas do chat/mapa e diminui o custo de consultas concorrentes.

A carga roda uma UF por vez, em transacoes separadas, e pode ser retomada.
Para a carga mensal completa use o modo staging: monta c_mapa_cnae_build,
cria os indices e so troca c_mapa_cnae no final; o site continua lendo a
tabela antiga ate a troca.

Uso:
    python manage.py precalcular_mapa_cnae --reconstruir
    python manage.py precalcular_mapa_cnae --uf SC,PR
    python manage.py precalcular_mapa_cnae --retomar --uf RS,SC
    python manage.py precalcular_mapa_cnae --incremental --uf SC
"""
import sys
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from etl.conexoes.postgres import get_postgres_connection

TABELA = 'c_mapa_cnae'
BUILD = 'c_mapa_cnae_build'
CELULA_GRAU = 0.01  # ~1,1 km

DDL_TABELA = """
CREATE TABLE IF NOT EXISTS {tabela} (
    uf                  char(2)  NOT NULL,
    cel_lat             integer  NOT NULL,
    cel_lon             integer  NOT NULL,
    cnae_subclasse      integer  NOT NULL,
    cd_sit_cadastro     smallint NOT NULL,
    cd_matriz_filial    smallint NOT NULL,
    n_estabelecimentos  bigint   NOT NULL
)
"""

DDL_BUILD = """
CREATE TABLE {build} (
    uf                  char(2)  NOT NULL,
    cel_lat             integer  NOT NULL,
    cel_lon             integer  NOT NULL,
    cnae_subclasse      integer  NOT NULL,
    cd_sit_cadastro     smallint NOT NULL,
    cd_matriz_filial    smallint NOT NULL,
    n_estabelecimentos  bigint   NOT NULL
)
"""

SQL_UF = """
INSERT INTO {tabela} (
    uf, cel_lat, cel_lon, cnae_subclasse,
    cd_sit_cadastro, cd_matriz_filial, n_estabelecimentos
)
SELECT e.uf,
       round(CASE WHEN g.latitude IS NOT NULL
                   AND coalesce(f.folga_km, 0) <= 1
                  THEN g.latitude ELSE c.latitude END / %(grao)s)::int AS cel_lat,
       round(CASE WHEN g.latitude IS NOT NULL
                   AND coalesce(f.folga_km, 0) <= 1
                  THEN g.longitude ELSE c.longitude END / %(grao)s)::int AS cel_lon,
       e.cnae_principal AS cnae_subclasse,
       e.cd_sit_cadastro,
       e.cd_matriz_filial,
       count(*)::bigint AS n_estabelecimentos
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
 GROUP BY 1, 2, 3, 4, 5, 6
"""

# Nomes com sufixo: o staging pode conviver com os indices da tabela antiga
# (que continuam existindo enquanto o site le a versao anterior).
SQL_INDICES = [
    'CREATE UNIQUE INDEX {prefixo}_uk ON {tabela} '
    '(uf, cel_lat, cel_lon, cnae_subclasse, cd_sit_cadastro, cd_matriz_filial)',
    'CREATE INDEX {prefixo}_geo ON {tabela} (uf, cel_lat, cel_lon)',
    'CREATE INDEX {prefixo}_cnae ON {tabela} (cnae_subclasse, uf)',
]


class Command(BaseCommand):
    help = 'Pre-calcula c_mapa_cnae por UF (celula + subclasse CNAE).'

    def add_arguments(self, parser):
        parser.add_argument('--uf', default='',
                            help='UF ou lista separada por virgula (default: todas)')
        parser.add_argument('--reconstruir', action='store_true',
                            help='Monta staging completo e troca no final (default)')
        parser.add_argument('--incremental', action='store_true',
                            help='Atualiza apenas as UFs pedidas na tabela final')
        parser.add_argument('--retomar', action='store_true',
                            help='Reaproveita staging existente e continua')
        parser.add_argument('--grao', type=float, default=CELULA_GRAU,
                            help='Tamanho da celula em graus (default 0.01)')
        parser.add_argument('--status', action='store_true',
                            help='mostra o andamento da tabela e nao carrega nada')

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

    def _contar(self, cur, tabela, uf=None):
        filtro = ' WHERE uf=%s' if uf else ''
        params = [uf] if uf else []
        cur.execute(f'SELECT count(*), coalesce(sum(n_estabelecimentos),0) '
                    f'FROM {tabela}{filtro}', params)
        return cur.fetchone()

    def _criar_indices(self, cur, tabela):
        prefixo = 'idx_mapa_cnae_stg_' + str(int(time.time()))
        for sql in SQL_INDICES:
            cur.execute(sql.format(prefixo=prefixo, tabela=tabela))

    def _status(self, conn):
        with conn.cursor() as cur:
            for tabela in (BUILD, TABELA):
                cur.execute('SELECT to_regclass(%s)', [f'public.{tabela}'])
                if not cur.fetchone()[0]:
                    self.stdout.write(f'{tabela}: nao existe')
                    continue
                cur.execute(f'SELECT count(*), coalesce(sum(n_estabelecimentos),0), '
                            f'pg_size_pretty(pg_total_relation_size(%s)) '
                            f'FROM {tabela}', [tabela])
                n, total, tamanho = cur.fetchone()
                self.stdout.write(
                    f'{tabela}: {int(n):,} linhas, {int(total):,} '
                    f'estabelecimentos, {tamanho}'.replace(',', '.'))
                cur.execute(f'SELECT uf, count(*), coalesce(sum(n_estabelecimentos),0) '
                            f'FROM {tabela} GROUP BY uf ORDER BY uf')
                for uf, n_uf, total_uf in cur.fetchall():
                    self.stdout.write(
                        f'  {uf}: {int(n_uf):,} linhas, {int(total_uf):,} estab.'
                        .replace(',', '.'))

    def handle(self, *args, **options):
        conn = get_postgres_connection()
        conn.autocommit = False
        if options.get('status'):
            self._status(conn)
            conn.close()
            return
        ufs = self._ufs(conn, options.get('uf'))
        grao = options['grao']
        try:
            with conn.cursor() as cur:
                if options['incremental']:
                    cur.execute(DDL_TABELA.format(tabela=TABELA))
                    conn.commit()
                    alvo = TABELA
                    self.stdout.write(f'Modo incremental em {alvo}.')
                else:
                    if options['retomar']:
                        cur.execute(
                            "SELECT to_regclass(%s)", [f'public.{BUILD}'])
                        if not cur.fetchone()[0]:
                            raise CommandError(
                                f'{BUILD} nao existe para retomar.')
                    else:
                        cur.execute(f'DROP TABLE IF EXISTS {BUILD}')
                        cur.execute(DDL_BUILD.format(build=BUILD))
                    conn.commit()
                    alvo = BUILD
                    self.stdout.write(f'Staging em {alvo}.')

                # Se retomou/incremental, limpa apenas as UFs que vao rodar.
                for uf in ufs:
                    ini = time.time()
                    cur.execute(f'DELETE FROM {alvo} WHERE uf=%s', [uf])
                    conn.commit()
                    cur.execute(SQL_UF.format(tabela=alvo),
                                {'uf': uf, 'grao': grao})
                    conn.commit()
                    n, total = self._contar(cur, alvo, uf)
                    self.stdout.write(
                        f'  {uf}: {int(total):,} estabelecimentos, '
                        f'{int(n):,} linhas ({time.time() - ini:.1f}s)'
                        .replace(',', '.'))
                    sys.stdout.flush()
                    conn.commit()

                # Indices no staging final.
                ini = time.time()
                self.stdout.write('Criando indices...')
                self._criar_indices(cur, alvo)
                conn.commit()
                cur.execute(f'ANALYZE {alvo}')
                conn.commit()
                self.stdout.write(f'Indices/ANALYZE em {time.time() - ini:.1f}s.')

                if not options['incremental']:
                    # Troca atomica: quem esta lendo continua na tabela antiga
                    # ate este ponto; depois o nome e' trocado.
                    cur.execute("SELECT to_regclass('public." + TABELA + "')")
                    existe = bool(cur.fetchone()[0])
                    if existe:
                        cur.execute(f'DROP TABLE IF EXISTS {TABELA}_old')
                        cur.execute(f'ALTER TABLE {TABELA} RENAME TO {TABELA}_old')
                    cur.execute(f'ALTER TABLE {BUILD} RENAME TO {TABELA}')
                    if existe:
                        cur.execute(f'DROP TABLE {TABELA}_old')
                    conn.commit()

                # Resumo da tabela final.
                with conn.cursor() as cur2:
                    cur2.execute(
                        "SELECT count(*), coalesce(sum(n_estabelecimentos),0), "
                        "pg_size_pretty(pg_total_relation_size(%s)) "
                        "FROM " + TABELA, [TABELA])
                    n, total, tamanho = cur2.fetchone()
                self.stdout.write(self.style.SUCCESS(
                    f'OK: {TABELA}: {int(n):,} linhas, '
                    f'{int(total):,} estabelecimentos, {tamanho}'
                    .replace(',', '.')))
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
