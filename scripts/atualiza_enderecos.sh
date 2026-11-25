#!/usr/bin/env bash
# Reconstroi c_estab_geo (coordenada do endereco, CNEFE 2022) e c_ceps_folga.
#
# Roda depois de importar um lote novo da RFB e ANTES de publicar na VPS: o
# publica_lote.sh chama este script no inicio (PULAR_ENDERECOS=1 desliga).
#
#   scripts/atualiza_enderecos.sh
#
# Tempo medido (24/25-11-2026, 8 vCPU): 27 UFs com 4 processos em paralelo,
# ~1h20; SP roda sozinha (21,5 M estabelecimentos, pico ~9 GB de RAM). A folga
# nacional leva ~15 min. O log fica em logs/execucoes/enderecos_cnefe.log.
#
# Idempotente: o comando do ETL faz upsert por CNPJ e a folga por CEP.
set -uo pipefail

RAIZ=/home/neto/ProjetosPython/ProjetoCargaDados
cd "$RAIZ" || exit 1
PY=$RAIZ/venv/bin/python
LOG_DIR=$RAIZ/logs/execucoes
LOG=$LOG_DIR/$(date +%Y%m%d-%H%M%S)_enderecos.log
mkdir -p "$LOG_DIR"

registrar() {
    printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$LOG"
}

registrar "==== enderecos (CNEFE) ===="
if ! "$PY" scripts/atualiza_enderecos_cnefe.py 2>&1 | tee -a "$LOG"; then
    registrar "FALHOU: ETL do CNEFE nao terminou; nao publique a base sem c_estab_geo"
    exit 1
fi

registrar "---- folga por CEP ----"
if ! "$PY" -u manage.py carregar_folga_ceps --todas 2>&1 | tee -a "$LOG"; then
    registrar "FALHOU: c_ceps_folga nao foi recalculada"
    exit 2
fi

registrar "enderecos prontos: c_estab_geo e c_ceps_folga atualizadas"
