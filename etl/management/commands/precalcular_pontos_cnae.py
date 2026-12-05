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
    longitude        numeric(9,6)  NOT NULL,
    municipio        integer,
    nat_juridica     integer,
    op_simples       char(1),
    op_mei           char(1),
    porte_empresa    smallint,
    capital_social   double precision,
    dt_ini           date,
    tem_telefone     boolean NOT NULL DEFAULT false,
    tem_email        boolean NOT NULL DEFAULT false,
    tem_socio_pj     boolean NOT NULL DEFAULT false,
    qtd_socios       integer NOT NULL DEFAULT 0,
    tem_sit_esp      boolean NOT NULL DEFAULT false,
    qtd_filiais      integer NOT NULL DEFAULT 0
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
    longitude        numeric(9,6)  NOT NULL,
    municipio        integer,
    nat_juridica     integer,
    op_simples       char(1),
    op_mei           char(1),
    porte_empresa    smallint,
    capital_social   double precision,
    dt_ini           date,
    tem_telefone     boolean NOT NULL DEFAULT false,
    tem_email        boolean NOT NULL DEFAULT false,
    tem_socio_pj     boolean NOT NULL DEFAULT false,
    qtd_socios       integer NOT NULL DEFAULT 0,
    tem_sit_esp      boolean NOT NULL DEFAULT false,
    qtd_filiais      integer NOT NULL DEFAULT 0
)
"""

SQL_UF = """
INSERT INTO {tabela} (
    cnpj_completo, uf, cnae_subclasse, cd_sit_cadastro,
    cd_matriz_filial, latitude, longitude,
    municipio, nat_juridica, op_simples, op_mei, porte_empresa,
    capital_social, dt_ini, tem_telefone, tem_email,
    tem_socio_pj, qtd_socios, tem_sit_esp, qtd_filiais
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
            THEN g.longitude ELSE c.longitude END,
       e.municipio,
       emp.nat_juridica,
       s.op_simples,
       s.op_mei,
       emp.porte_empresa::smallint,
       COALESCE(emp.capital_social, 0),
       e.dt_ini,
       (coalesce(e.ddd_1, '') <> '' AND coalesce(e.tel_1, '') <> ''),
       (coalesce(e.email, '') <> ''),
       coalesce(soc.tem_socio_pj, false),
       coalesce(soc.qtd_socios, 0),
       (coalesce(btrim(e.sit_esp), '') <> ''),
       greatest(coalesce(fil.qtd_estab, 1) - 1, 0)
  FROM c_estabelecimentos e
  JOIN c_empresas emp ON emp.cnpj_basico = e.cnpj_basico
  LEFT JOIN c_simples s ON s.cnpj_basico = e.cnpj_basico
  LEFT JOIN tmp_socios_resumo soc ON soc.cnpj_basico = e.cnpj_basico
  LEFT JOIN tmp_filiais_resumo fil ON fil.cnpj_basico = e.cnpj_basico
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

SQL_UF_TODAS = SQL_UF.replace("WHERE e.uf = %(uf)s", "WHERE true")

SQL_COPIAR = """
INSERT INTO {tabela} (
    cnpj_completo, uf, cnae_subclasse, cd_sit_cadastro,
    cd_matriz_filial, latitude, longitude,
    municipio, nat_juridica, op_simples, op_mei, porte_empresa,
    capital_social, dt_ini, tem_telefone, tem_email,
    tem_socio_pj, qtd_socios, tem_sit_esp, qtd_filiais
)
SELECT p.cnpj_completo, p.uf, p.cnae_subclasse, p.cd_sit_cadastro,
       p.cd_matriz_filial, p.latitude, p.longitude,
       e.municipio,
       emp.nat_juridica,
       s.op_simples,
       s.op_mei,
       emp.porte_empresa::smallint,
       COALESCE(emp.capital_social, 0),
       e.dt_ini,
       (coalesce(e.ddd_1, '') <> '' AND coalesce(e.tel_1, '') <> ''),
       (coalesce(e.email, '') <> ''),
       coalesce(soc.tem_socio_pj, false),
       coalesce(soc.qtd_socios, 0),
       (coalesce(btrim(e.sit_esp), '') <> ''),
       greatest(coalesce(fil.qtd_estab, 1) - 1, 0)
  FROM c_mapa_pontos_cnae p
  JOIN c_estabelecimentos e
    ON e.cnpj_basico = substr(p.cnpj_completo, 1, 8)
   AND e.cnpj_ordem = substr(p.cnpj_completo, 9, 4)
   AND e.cnpj_dv = substr(p.cnpj_completo, 13, 2)
  JOIN c_empresas emp ON emp.cnpj_basico = e.cnpj_basico
  LEFT JOIN c_simples s ON s.cnpj_basico = e.cnpj_basico
  LEFT JOIN tmp_socios_resumo soc ON soc.cnpj_basico = e.cnpj_basico
  LEFT JOIN tmp_filiais_resumo fil ON fil.cnpj_basico = e.cnpj_basico
"""

SQL_LOTE = SQL_COPIAR.replace(
    "  LEFT JOIN tmp_filiais_resumo fil ON fil.cnpj_basico = e.cnpj_basico\n",
    "  LEFT JOIN tmp_filiais_resumo fil ON fil.cnpj_basico = e.cnpj_basico\n"
    " WHERE p.uf = %(uf)s\n",
)


SQL_RESTANTE = SQL_COPIAR.replace(
    "  LEFT JOIN tmp_filiais_resumo fil ON fil.cnpj_basico = e.cnpj_basico\n",
    "  LEFT JOIN tmp_filiais_resumo fil ON fil.cnpj_basico = e.cnpj_basico\n"
    " WHERE p.uf = ANY(%(ufs)s)\n",
)


SQL_INDICES = [
    'CREATE UNIQUE INDEX {prefixo}_cnpj ON {tabela} (cnpj_completo)',
    'CREATE INDEX {prefixo}_cnae_geo ON {tabela} '
    '(cnae_subclasse, latitude, longitude)',
    'CREATE INDEX {prefixo}_uf_geo ON {tabela} (uf, latitude, longitude)',
    'CREATE INDEX {prefixo}_cidade_geo ON {tabela} '
    '(municipio, latitude, longitude)',
    'CREATE INDEX {prefixo}_filtros ON {tabela} '
    '(municipio, cnae_subclasse, cd_sit_cadastro, op_simples, op_mei)',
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
        self.prefixo_indices = prefixo
        for sql in SQL_INDICES:
            cur.execute(sql.format(prefixo=prefixo, tabela=tabela))

    def _renomear_indices(self, cur):
        prefixo = getattr(self, 'prefixo_indices', None)
        if not prefixo:
            return
        for sufixo in ('cnpj', 'cnae_geo', 'uf_geo', 'cidade_geo', 'filtros'):
            cur.execute(f'ALTER INDEX IF EXISTS {prefixo}_{sufixo} '
                        f'RENAME TO idx_mapa_pontos_{sufixo}')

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

                cur.execute('DROP TABLE IF EXISTS tmp_socios_resumo')
                cur.execute('DROP TABLE IF EXISTS tmp_filiais_resumo')
                self.stdout.write('Agregando socios e filiais por CNPJ...')
                ini_ag = time.time()
                cur.execute('''
                    CREATE TEMP TABLE tmp_socios_resumo AS
                    SELECT cnpj_basico,
                           count(*)::integer AS qtd_socios,
                           bool_or(id_tipo_socio = 1) AS tem_socio_pj
                      FROM c_socios GROUP BY cnpj_basico
                ''')
                cur.execute('''
                    CREATE TEMP TABLE tmp_filiais_resumo AS
                    SELECT cnpj_basico, count(*)::integer AS qtd_estab
                      FROM c_estabelecimentos GROUP BY cnpj_basico
                ''')
                cur.execute('CREATE INDEX ON tmp_socios_resumo (cnpj_basico)')
                cur.execute('CREATE INDEX ON tmp_filiais_resumo (cnpj_basico)')
                cur.execute('ANALYZE tmp_socios_resumo')
                cur.execute('ANALYZE tmp_filiais_resumo')
                conn.commit()
                self.stdout.write(f'  agregacoes em {time.time() - ini_ag:.1f}s.')

                if options['incremental'] and not options.get('uf'):
                    raise CommandError('--incremental exige --uf')
                if options.get('uf'):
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
                else:
                    # Base antiga ja tem cnpj/coordenada/CNAE: copia e so
                    # acrescenta os campos novos. Muito mais barato que
                    # reprocessar c_estab_geo/c_ceps de 74 M linhas.
                    cur.execute("SELECT to_regclass('public.c_mapa_pontos_cnae')")
                    old_table = cur.fetchone()[0]
                    ini = time.time()
                    if old_table:
                        cur.execute('CREATE INDEX IF NOT EXISTS '
                                    'idx_mapa_pontos_uf_aux '
                                    'ON c_mapa_pontos_cnae (uf)')
                        conn.commit()
                        if options.get('retomar'):
                            # Retomada: staging ja tem UFs prontas; carrega
                            # todas as restantes em UMA varredura (hash joins),
                            # em vez de repetir as dimensoes UF por UF.
                            cur.execute(f'SELECT DISTINCT uf FROM {alvo}')
                            prontas = {r[0] for r in cur.fetchall()}
                            faltam = [u for u in ufs if u not in prontas]
                            self.stdout.write(
                                f'Retomando: {len(prontas)} UF(s) prontas; '
                                f'{len(faltam)} restante(s).')
                            if faltam:
                                cur.execute("SET LOCAL enable_nestloop=off")
                                cur.execute("SET LOCAL work_mem='512MB'")
                                ini_rest = time.time()
                                cur.execute(SQL_RESTANTE.format(tabela=alvo),
                                            {'ufs': faltam})
                                conn.commit()
                                self.stdout.write(
                                    f'  restantes inseridas em {time.time() - ini_rest:.1f}s')
                            n = 0
                        else:
                            # Carga completa nova: uma varredura unica com
                            # hash joins. A versao UF-a-UF foi medida e ficou
                            # cerca de 3x mais lenta no total.
                            self.stdout.write('Carga completa em varredura unica...')
                            cur.execute("SET LOCAL enable_nestloop=off")
                            cur.execute("SET LOCAL work_mem='512MB'")
                            ini_full = time.time()
                            cur.execute(SQL_COPIAR.format(tabela=alvo))
                            conn.commit()
                            cur.execute(f'SELECT count(*) FROM {alvo}')
                            n = int(cur.fetchone()[0])
                            self.stdout.write(
                                f'  total: {n:,} pontos '
                                f'({time.time() - ini_full:.1f}s)'.replace(',', '.'))
                            sys.stdout.flush()
                    else:
                        self.stdout.write('Base antiga ausente; varrendo UFs...')
                        cur.execute(SQL_UF_TODAS.format(tabela=alvo))
                        conn.commit()
                        cur.execute(f'SELECT count(*) FROM {alvo}')
                        n = int(cur.fetchone()[0])
                    self.stdout.write(
                        f'  pontos: {n:,} ({time.time() - ini:.1f}s)'
                        .replace(',', '.'))
                    sys.stdout.flush()

                ini = time.time()
                self.stdout.write('Criando indices...')
                self._criar_indices(cur, alvo)
                self._renomear_indices(cur)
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
