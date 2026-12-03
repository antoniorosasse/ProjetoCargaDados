# /home/neto/ProjetosPython/ProjetoCargaDados/etl/management/commands/precalcular_tiles_mapa.py
"""Pre-calcula a piramide de tiles do mapa a partir de c_mapa_cnae.

Cada tile guarda as celulas de 0,01 grau e a contagem de estabelecimentos.
O mapa usa os niveis 13, 14 e 15 (1 km, 500 m e 300 m) para nao consultar
c_mapa_cnae a cada movimentacao.

Uso:
    python manage.py precalcular_tiles_mapa --reconstruir
    python manage.py precalcular_tiles_mapa --status
"""
import json
import sys
import time

from django.core.management.base import BaseCommand
from etl.conexoes.postgres import get_postgres_connection

TABELA = 'c_mapa_tiles'
BUILD = 'c_mapa_tiles_build'
ZOOMS = (13, 14, 15)

DDL = """
CREATE TABLE {tabela} (
    z smallint NOT NULL,
    x integer NOT NULL,
    y integer NOT NULL,
    matrizes smallint NOT NULL,
    grao numeric(8,4) NOT NULL,
    celulas jsonb NOT NULL,
    total_empresas bigint NOT NULL,
    PRIMARY KEY (z, x, y, matrizes)
)
"""

SQL = """
INSERT INTO {tabela} (z, x, y, matrizes, grao, celulas, total_empresas)
WITH base AS (
    SELECT z,
           floor(((cel_lon + 0.5) * 0.01 + 180.0) / 360.0 * (2 ^ z))::int AS x,
           floor((1.0 - ln(tan(radians((cel_lat + 0.5) * 0.01))
                         + 1.0 / cos(radians((cel_lat + 0.5) * 0.01))) / pi())
                 / 2.0 * (2 ^ z))::int AS y,
           round((cel_lat + 0.5) * 0.01, 5) AS lat,
           round((cel_lon + 0.5) * 0.01, 5) AS lon,
           n_estabelecimentos
      FROM c_mapa_cnae
     CROSS JOIN (SELECT {z}::smallint AS z) zz
     WHERE {filtro}
)
SELECT z, x, y, {matrizes},
       0.01,
       jsonb_agg(jsonb_build_array(lat, lon, n_estabelecimentos)),
       sum(n_estabelecimentos)
  FROM base
 GROUP BY z, x, y
"""


class Command(BaseCommand):
    help = 'Pre-calcula tiles do mapa (zooms 13, 14 e 15).'

    def add_arguments(self, parser):
        parser.add_argument('--status', action='store_true')
        parser.add_argument('--reconstruir', action='store_true')

    def _status(self, cur):
        cur.execute('SELECT to_regclass(%s)', [f'public.{TABELA}'])
        if not cur.fetchone()[0]:
            self.stdout.write(f'{TABELA}: nao existe')
            return
        cur.execute(f'SELECT z, count(*), pg_size_pretty(pg_total_relation_size(%s)) '
                    f'FROM {TABELA} GROUP BY z ORDER BY z', [TABELA])
        for z, n, tam in cur.fetchall():
            self.stdout.write(f'  z{z}: {n:,} tiles ({tam})'.replace(',', '.'))

    def handle(self, *args, **options):
        conn = get_postgres_connection()
        conn.autocommit = False
        cur = conn.cursor()
        if options['status']:
            self._status(cur)
            return
        cur.execute(f'DROP TABLE IF EXISTS {BUILD}')
        cur.execute(DDL.format(tabela=BUILD))
        conn.commit()
        for z in ZOOMS:
            ini = time.time()
            for matrizes, filtro in ((1, 'cd_matriz_filial = 1'), (0, 'TRUE')):
                cur.execute(SQL.format(tabela=BUILD, z=z, matrizes=matrizes,
                                       filtro=filtro))
                conn.commit()
            cur.execute(f'SELECT count(*) FROM {BUILD} WHERE z=%s', [z])
            n = cur.fetchone()[0]
            self.stdout.write(f'  z{z}: {n:,} tiles ({time.time() - ini:.1f}s)'
                              .replace(',', '.'))
            sys.stdout.flush()
        self.stdout.write('Criando chave primaria...')
        cur.execute(f'ALTER TABLE {BUILD} ADD PRIMARY KEY (z, x, y, matrizes)')
        conn.commit()
        cur.execute(f'DROP TABLE IF EXISTS {TABELA}')
        cur.execute(f'ALTER TABLE {BUILD} RENAME TO {TABELA}')
        conn.commit()
        cur.execute(f'SELECT count(*), pg_size_pretty(pg_total_relation_size(%s)) '
                    f'FROM {TABELA}', [TABELA])
        n, tam = cur.fetchone()
        self.stdout.write(self.style.SUCCESS(
            f'OK: {TABELA}: {n:,} tiles ({tam})'.replace(',', '.')))
        conn.close()
