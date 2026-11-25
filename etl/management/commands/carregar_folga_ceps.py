# /home/neto/ProjetosPython/ProjetoCargaDados/etl/management/commands/carregar_folga_ceps.py
"""Grava em c_ceps_folga o desvio maximo do endereco em relacao ao centroide do CEP.

Por que existe: a ordenacao por distancia de endereco precisa de uma janela de
CEPs, e a janela tem que incluir os CEPs cujos enderecos possam estar mais
perto que o corte. `folga_km` e a maior distancia (km) entre um endereco com
coordenada (c_estab_geo) e o centroide do seu CEP (c_ceps): com ela, um CEP
cuja `km - folga` ja passou do corte nao pode contribuir com linha mais perto.

Medido em SC (24/11/2026, dados completos): p50 0,19 km; 90% dos CEPs <= 0,5 km;
95,8% <= 1 km; 97,7% <= 2 km; maximo 54,8 km (CEP generico/rural).

Tabela: cep varchar(8) PK, folga_km numeric(6,3), atualizado_em.
Rodar depois do carregar_enderecos_cnefe. Idempotente (upsert por CEP).

Uso:
    python manage.py carregar_folga_ceps --criar
    python manage.py carregar_folga_ceps --uf SC
    python manage.py carregar_folga_ceps --todas
"""
import time

from django.core.management.base import BaseCommand, CommandError

from etl.conexoes.postgres import get_postgres_connection

SQL_CRIAR = """
    CREATE TABLE IF NOT EXISTS c_ceps_folga (
        cep           varchar(8) PRIMARY KEY,
        folga_km      numeric(6,3) NOT NULL,
        atualizado_em timestamp NOT NULL DEFAULT now()
    )
"""

SQL_FOLGA = """
    INSERT INTO c_ceps_folga (cep, folga_km)
    SELECT e.cep,
           max(6371 * 2 * asin(least(1.0, sqrt(
                 power(sin(radians(g.latitude - c.latitude) / 2), 2) +
                 cos(radians(c.latitude)) * cos(radians(g.latitude)) *
                 power(sin(radians(g.longitude - c.longitude) / 2), 2)
           ))))::numeric(6,3) AS folga
      FROM c_estabelecimentos e
      JOIN c_estab_geo g
        ON g.cnpj_completo = e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv
      JOIN c_ceps c ON c.cep = e.cep
     WHERE c.latitude IS NOT NULL
       {filtro_uf}
     GROUP BY e.cep
    ON CONFLICT (cep) DO UPDATE
       SET folga_km = EXCLUDED.folga_km,
           atualizado_em = now()
"""

SQL_RESUMO = """
    SELECT count(*) AS ceps,
           count(*) FILTER (WHERE folga_km <= 1) AS ate_1km,
           count(*) FILTER (WHERE folga_km > 1) AS acima_1km,
           pg_size_pretty(pg_total_relation_size('c_ceps_folga')) AS tamanho
      FROM c_ceps_folga
"""


class Command(BaseCommand):
    help = 'Cria/atualiza c_ceps_folga (desvio maximo endereco x centroide do CEP)'

    def add_arguments(self, parser):
        parser.add_argument('--criar', action='store_true', help='Cria a tabela (DDL)')
        parser.add_argument('--uf', type=str, help='Calcula so esta UF')
        parser.add_argument('--todas', action='store_true', help='Calcula o Brasil inteiro')
        parser.add_argument('--timeout', type=int, default=3600,
                            help='statement_timeout em segundos (padrao: 3600)')

    def handle(self, *args, **options):
        if not (options['uf'] or options['todas'] or options['criar']):
            raise CommandError('informe --uf XX, --todas ou --criar')

        conn = get_postgres_connection()
        cur = conn.cursor()
        inicio = time.time()
        try:
            if options['criar']:
                cur.execute(SQL_CRIAR)
                conn.commit()
                self.stdout.write(self.style.SUCCESS('Tabela c_ceps_folga verificada/criada'))

            cur.execute("SELECT to_regclass('c_ceps_folga')")
            if cur.fetchone()[0] is None:
                raise CommandError('c_ceps_folga nao existe: rode com --criar')
            if not (options['uf'] or options['todas']):
                return

            filtro = ''
            params = []
            if options['uf']:
                filtro = 'AND e.uf = %s'
                params = [options['uf'].upper()]
            cur.execute(f"SET statement_timeout = '{options['timeout']}s'")
            cur.execute(SQL_FOLGA.format(filtro_uf=filtro), params)
            conn.commit()
            self.stdout.write(self.style.SUCCESS(
                f'c_ceps_folga: {cur.rowcount} CEPs calculados em {time.time() - inicio:.0f}s'))

            cur.execute(SQL_RESUMO)
            r = cur.fetchone()
            self.stdout.write(f'c_ceps_folga: {r[0]} CEPs ({r[1]} com folga <= 1 km, '
                              f'{r[2]} acima), {r[3]}')
        finally:
            conn.close()
