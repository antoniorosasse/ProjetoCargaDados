# Regras do projeto ProjetoCargaDados

Este arquivo e lido pelo DSH quando a sessao trabalha neste diretorio (cwd do
projeto ou arquivo tocado). Mantenha-o enxuto e versionado no git.

## Onde esta o que

| Assunto | Arquivo |
|---|---|
| Regras globais (valem nos 4 projetos: menu, as400, cnpj, carga) | `~/.dsh/AGENTS.md` |
| Estado atual, pendencias, decisoes e arquitetura | `/home/neto/ProjetosPython/Projetos/docs/PROJETOS.md` (secao 7.4) |
| Comandos (carga, dry-run, migrate) | `/home/neto/ProjetosPython/Projetos/docs/COMANDOS.md` |
| Historico detalhado (com commits e erros) | `/home/neto/ProjetosPython/Projetos/docs/HISTORICO.md` |
| Briefing portatil (para outra IA) | `/home/neto/ProjetosPython/Projetos/docs/TODOS_PROJETOS.md` |

## Tarefa que atravessa projetos

Uma conversa pode comecar neste repositorio e mexer em outro (`.env` do vizinho,
`deploy.sh`, backups e docs em `~/ProjetosPython/Projetos`). A regra global vale
nos quatro, mas o spec de cada repo **nao** e carregado automaticamente: antes
de editar fora daqui, **leia** o `AGENTS.md` do projeto que vai ser tocado.

- `/home/neto/ProjetosPython/menu_interface/AGENTS.md`
- `/home/neto/ProjetosPython/as400_interface/AGENTS.md`
- `/home/neto/ProjetosPython/cnpj_interface/AGENTS.md`
- `/home/neto/ProjetosPython/ProjetoCargaDados/AGENTS.md`

O que muda de um para o outro e o spec do repo (stack, schema, comandos,
decisoes que nao se reabrem).

## Idioma e estilo

- Responda sempre em **portugues do Brasil (pt-BR)**.
- Codigo, comentarios e docstrings: **sem acentos**. Prosa em .md com acentos.
- Nao traduza nomes de tabela/coluna da RFB (`c_estabelecimentos`,
  `cnpj_basico`, `cd_matriz_filial`) nem do DB2 (`PESSOAS`).
- Siga o estilo dos arquivos vizinhos (4 espacos, aspas simples, SQL em
  triple-quote quando o arquivo ja usa).

## Stack e arquitetura

- Django **5.1.7**, Python 3.13, venv **`venv`**. SQLite (`db.sqlite3`) **so**
  para o admin.
- Pacote Django: **`carga_dados/`** (`urls.py` registra apenas `admin/`).
- **Nao existe interface web**: `etl/models.py` esta vazio e `etl/views.py` so
  tem boilerplate. Tudo acontece por `manage.py <comando>`.
- `etl/conexoes/`: `postgres.py` (psycopg2, usa `PG_*` do settings),
  `mongo.py` (pymongo), `as400.py` (JPype + `lib/jt400.jar`).
- `etl/processadores/`: `cnpj_processor.py` (le Parquet em chunks com
  pandas/pyarrow e grava em lote), `controle_arquivos.py` (marca arquivos ja
  processados).
- `etl/management/commands/`: `importar_cnpj`, `carregar_base_cnpj` (carga local
  em fases), `publicar_base_cnpj` (leva o lote para a VPS), `carregar_ceps`,
  `carregar_municipios`,
  `contar_estab_por_cep`, `contar_estab_por_cep_situacao`,
  `carregar_enderecos_cnefe` (CNEFE 2022 -> c_estab_geo), `carregar_folga_ceps`
  (c_ceps_folga), `carregar_pessoas_db2`, `migrar_para_mongo`,
  `migrar_postgres_para_mongo`, `migrar_tudo_para_mongo`, `testar_as400`,
  `testar_mongo`, `testar_postgres`.
- `scripts/publica_lote.sh`: encadeia as fases `enviar -> restaurar -> indices`
  com retomada (6 tentativas por fase) e anexa o RESUMO no log da execucao.
  **Antes do envio** roda `scripts/atualiza_enderecos.sh` (CNEFE + folga) e
  exporta `c_estab_geo`/`c_ceps_folga`; `PULAR_ENDERECOS=1` desliga.
- `scripts/atualiza_enderecos.sh` + `scripts/atualiza_enderecos_cnefe.py`:
  reconstroem `c_estab_geo` e `c_ceps_folga` com 4 processos e freio de memoria
  (SP roda sozinha).
- `carga_dados/settings.py` **exige** `.env` completo (`SECRET_KEY`, `AS400_*`,
  `PG_*`, `MONGO_*`) e levanta `ValueError` se faltar — e proposital: todo
  comando precisa do `.env` real para subir.

## Comandos do projeto

    source venv/bin/activate

    # Importa Parquet da RFB (default: postgres)
    python manage.py importar_cnpj --pasta <dir> [--destino postgres|mongo|ambos] \
        [--tabela c_estabelecimentos] [--test] [--batch 10000] \
        [--conflict update|nothing|none] [--force]

    # DB2: dry-run (nao insere) e carga real (aborta sozinha em SQL0904 = cota cheia)
    python manage.py carregar_pessoas_db2 --quantidade 100000 --test
    python manage.py carregar_pessoas_db2 --quantidade 500000 --batch 2000 --progress 10000

    # Replica Postgres -> Mongo (usado pelo chat do cnpj)
    python manage.py migrar_tudo_para_mongo

    # CEP: cria c_ceps e carrega coordenada/nome do logradouro
    # (ordem importa para o nome: tbl_cep -> geocep -> bq)
    # o tbl_cep tambem marca c_ceps.generico (CEP que cobre o municipio inteiro)
    python manage.py carregar_ceps --criar
    python manage.py carregar_ceps --fonte tbl_cep --arquivo ~/DataSetsTeste/Ceps/tbl_cep_201805_csv.csv
    python manage.py carregar_ceps --fonte geocep  --arquivo ~/DataSetsTeste/Ceps/geocep.csv
    python manage.py carregar_ceps --fonte bq      --arquivo ~/DataSetsTeste/Ceps/bq-results-*.csv

    # Endereco (CNEFE 2022): c_estab_geo (coordenada por CNPJ) e c_ceps_folga
    # (desvio endereco x centroide do CEP). Leem os 27 zips de DataSetsTeste/Ceps/cnefe.
    # Idempotente; o publica_lote.sh roda scripts/atualiza_enderecos.sh antes do envio.
    python manage.py carregar_enderecos_cnefe --uf SC           # 1 UF, ~7-9 min
    python manage.py carregar_enderecos_cnefe --uf SP --cep-prefixo 01 --arquivo ...sp_split/35_SP_01.zip
    python manage.py carregar_enderecos_cnefe --todas           # sequencial (NAO usar: SP estoura a RAM)
    python manage.py carregar_folga_ceps --todas                # ~15 min
    scripts/atualiza_enderecos.sh    # padrao: 4 processos, memoria controlada, SP em blocos por CEP

    # Municipios: cria c_municipios_geo (TOM <-> IBGE <-> UF + centroide)
    # espinha = c_municipios (todo TOM do CNPJ tem linha); centroide = c_ceps
    # fallback de uf/centroide = c_estabelecimentos (usa o indice de municipio)
    python manage.py carregar_municipios --criar --exportar /tmp/municipios_geo.csv

    # Contagem por CEP: cria/atualiza c_ceps_estab (cep, n_matrizes, n_total)
    # da o total e o "Pagina X de Y" da /proximidade/ do cnpj_interface.
    # Rodar DEPOIS do importar_cnpj: GROUP BY em 74,4M (~90 s medidos em 38,5M) + troca (~30 s).
    python manage.py contar_estab_por_cep --criar --exportar /tmp/ceps_estab.csv

    # Contagem por CEP e situacao: c_ceps_estab_sit (cep, cd_sit_cadastro,
    # n_matrizes, n_total). Mesmo total/Pagina X de Y, mas com o filtro de
    # situacao ligado. Rodar depois do contar_estab_por_cep (~154 s medidos em 38,5M).
    python manage.py contar_estab_por_cep_situacao --criar --exportar /tmp/ceps_estab_sit.csv

    # Publicacao na VPS (dump local -> rsync -> pg_restore por SSH). O lote de
    # 14 tabelas (7,05 GB / 231,2 M linhas) levou 1h28 em 18/11/2026: enviar
    # 2 min, restaurar 24 min, indices 55 min (54 deles no indice de
    # c_estabelecimentos) e estatisticas 7 min. Tempos por tabela no README.
    setsid nohup scripts/publica_lote.sh [rotulo] [tabelas] >/dev/null 2>&1 &
    python manage.py publicar_base_cnpj --fase <exportar|enviar|restaurar|indices|status> \
        --rotulo 2026-11 --tabelas <lista> --jobs 4

- Use sempre o Python do `venv/`. Nao altere `requirements.txt` sem pedir.
- `etl/tests.py` esta vazio: a validacao pratica e `--test` / `--quantidade 100`
  em dev, com o resultado relatado.

## Regras de dados e seguranca

- **Nunca** `TRUNCATE`, `DROP` ou recarga completa sem confirmacao explicita: a
  `bancocnpj` e a fonte do site em producao. Antes, exigir backup
  (`backup_bancos_servidor.sh`) e relatar o volume afetado.
- `carregar_pessoas_db2` grava no DB2 remoto do pub400, cuja cota e ~140 MB:
  `PESSOAS` fica limitada a **500.000 linhas** (IDs 1.770.681-2.270.680). Nao
  liberar `CEPSGEN`.
- `cnpj_dv` e **texto** com `zfill(2)` (o DV `05` nao pode virar `5`).
- `c_ceps` (coordenada/nome por CEP) e idempotente: recarregar e rodar o
  comando de novo (nao precisa `TRUNCATE`). A **coordenada** nao depende da
  ordem (`PRIORIDADE = tbl_cep 1, geocep 2, bq 3`, medida em 1M de CEPs); o
  **nome** fica com a fonte carregada primeiro, por isso a ordem
  `tbl_cep -> geocep -> bq`. `geocep` tem uma linha por numero do endereco e e
  agregada por CEP no fim da carga.
- `c_ceps.generico` marca o CEP que cobre o **municipio inteiro** (Correios sem
  logradouro, ex.: `89669-000` Ipira/SC). Sao 10.218 CEPs que alcancam 24% dos
  estabelecimentos; neles a coordenada e o centroide da area do municipio (cai
  no interior) e o `cnpj_interface` usa o endereco em texto. So o `tbl_cep`
  marca o flag (`OR` no conflito: marcado nunca desmarca).
- `importar_cnpj` e idempotente por `--conflict`; `etl_arquivoprocessado` evita
  reprocessar arquivo. Nao burlar esse controle (`--force` so com motivo).
- Nunca commitar `.env`, `lib/jt400.jar` (driver IBM), `dumps/` ou `backups/`.
- Proibido criar arquivos de backup manuais (`*.bak`) no repo.

## Convencoes de implementacao

- Mudanca de schema/coluna da RFB: ajustar o processador **e**
  `chat/services/schema_context.py` do `cnpj_interface` na mesma tarefa.
- Registrar bloco novo em `docs/HISTORICO.md` + 3 linhas em `docs/PROJETOS.md`
  (secao 2) + comando novo em `docs/COMANDOS.md`.
- Prefira editar arquivos existentes em vez de criar modulos novos.
