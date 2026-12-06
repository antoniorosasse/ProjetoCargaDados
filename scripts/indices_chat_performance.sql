-- Indices de performance para consultas do Chat (ambiente de desenvolvimento)
-- Casos que estouravam 30 s:
--   B6  - quantas empresas por municipio em SC
--   C1  - empresas com capital > R$ 1 milhao em SC
--   C8  - metalurgicas de SC ordenadas por capital social
--
-- Medido no banco local (05-06/12/2026):
--   B6: ~28 s -> 0,33 s (apos VACUUM/visibilidade do indice)
--   C1: ~26 s -> 0,17 s
--   C8: ~41 s -> 0,63 s
--
-- Somente executar em producao depois de aprovacao explicita e em janela
-- de manutencao. O indice cobre a busca por cnpj_basico com as colunas que
-- o Chat devolve, evitando heap fetch aleatorio em 74 M/19 M de linhas.

-- C1/C8: lookup da empresa por CNPJ basico ja traz capital e razao.
CREATE INDEX IF NOT EXISTS idx_empresas_cnpj_capital_razao
    ON public.c_empresas (cnpj_basico)
    INCLUDE (capital_social, razao_social);

-- C1/C8: lookup do estabelecimento por CNPJ basico ja traz os campos da lista.
CREATE INDEX IF NOT EXISTS idx_estab_cnpj_cover
    ON public.c_estabelecimentos (cnpj_basico)
    INCLUDE (cnpj_ordem, cnpj_dv, uf, cd_matriz_filial,
             nm_fantasia, municipio, cnae_principal);

-- B6: o indice (uf, municipio, cnae) onde cd_matriz_filial=1 ja existe.
-- O que faltava era visibilidade para o Index Only Scan; depois de uma carga
-- grande o heap ainda nao esta all-visible.
-- Rodar em manutencao (nao bloqueia leituras):
-- VACUUM (ANALYZE) public.c_estabelecimentos;

ANALYZE public.c_empresas;
ANALYZE public.c_estabelecimentos;
