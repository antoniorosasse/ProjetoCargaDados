"""Roda o carregar_enderecos_cnefe em todas as UFs, com controle de memoria.

Chamado por scripts/atualiza_enderecos.sh (e esse pelo publica_lote.sh, antes
do envio do lote). Le /proc/meminfo antes de cada lancamento e mantem no
maximo MAX_CONCORRENTES processos: SP (21,5 M estabelecimentos) sozinha, as
demais em paralelo. O log fica em logs/execucoes/<carimbo>_enderecos.log.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path('/home/neto/ProjetosPython/ProjetoCargaDados')
CNEFE = Path('/home/neto/ProjetosPython/DataSetsTeste/Ceps/cnefe')
VENV = BASE / 'venv/bin/python'
LOG = Path('/home/neto/ProjetosPython/ProjetoCargaDados/logs/execucoes/enderecos_cnefe.log')

# Tamanho de cada zip (MB) -> estimativa de memoria e ordem de execucao.
TAMANHOS = {
    'SP': 1082, 'MG': 537, 'BA': 398, 'RJ': 338, 'RS': 247, 'PR': 242,
    'PE': 151, 'CE': 139, 'GO': 121, 'PA': 103, 'MA': 78, 'PB': 41, 'ES': 42,
    'MT': 38, 'PI': 35, 'RN': 34, 'AL': 29, 'MS': 30, 'AM': 30, 'SE': 21,
    'DF': 20, 'RO': 16, 'TO': 15, 'AC': 7, 'AP': 5, 'RR': 5,
}
ARQUIVO = {
    'RO': '11_RO.zip', 'AC': '12_AC.zip', 'AM': '13_AM.zip', 'RR': '14_RR.zip',
    'PA': '15_PA.zip', 'AP': '16_AP.zip', 'TO': '17_TO.zip', 'MA': '21_MA.zip',
    'PI': '22_PI.zip', 'CE': '23_CE.zip', 'RN': '24_RN.zip', 'PB': '25_PB.zip',
    'PE': '26_PE.zip', 'AL': '27_AL.zip', 'SE': '28_SE.zip', 'BA': '29_BA.zip',
    'MG': '31_MG.zip', 'ES': '32_ES.zip', 'RJ': '33_RJ.zip', 'SP': '35_SP.zip',
    'PR': '41_PR.zip', 'SC': '42_SC.zip', 'RS': '43_RS.zip', 'MS': '50_MS.zip',
    'MT': '51_MT.zip', 'GO': '52_GO.zip', 'DF': '53_DF.zip',
}
MAX_CONCORRENTES = 4
RESERVA_MB = 2500          # nunca deixar a maquina com menos que isso
MEM_POR_MB_ZIP = 8         # estimativa conservadora por MB de zip
MEM_BASE_MB = 500


def memoria_disponivel_mb():
    for linha in Path('/proc/meminfo').read_text().splitlines():
        if linha.startswith('MemAvailable:'):
            return int(linha.split()[1]) // 1024
    return 0


def estimar(uf):
    return TAMANHOS[uf] * MEM_POR_MB_ZIP + MEM_BASE_MB


def registrar(msg):
    with LOG.open('a') as f:
        f.write(f'{time.strftime("%d/%m %H:%M:%S")} {msg}\n')
    print(msg, flush=True)


def main():
    restantes = sorted(TAMANHOS, key=lambda u: TAMANHOS[u])
    restantes = [u for u in restantes if u != 'SC']
    LOG.parent.mkdir(parents=True, exist_ok=True)
    LOG.write_text('inicio: ' + ', '.join(restantes) + '\n')
    rodando = {}
    falhas = []

    while restantes or rodando:
        # Lanca enquanto houver memoria e vaga.
        while restantes and len(rodando) < MAX_CONCORRENTES:
            uf = restantes[0]
            livre = memoria_disponivel_mb()
            if livre - estimar(uf) < RESERVA_MB and rodando:
                break
            restantes.pop(0)
            cmd = ['nice', '-n', '10', str(VENV), 'manage.py',
                   'carregar_enderecos_cnefe', '--uf', uf]
            proc = subprocess.Popen(cmd, cwd=BASE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            rodando[proc] = (uf, time.time())
            registrar(f'start {uf} (livre {livre} MB, estimado {estimar(uf)} MB)')

        if not rodando:
            # Nada rodando e nada lancado: espera memoria liberar.
            time.sleep(30)
            continue

        # Recolhe o que terminou.
        for proc in list(rodando):
            if proc.poll() is None:
                continue
            uf, inicio = rodando.pop(proc)
            saida = proc.stdout.read().strip().splitlines()
            resumo = saida[-1] if saida else '(sem saida)'
            dur = time.time() - inicio
            if proc.returncode == 0:
                registrar(f'ok {uf} em {dur/60:.1f} min :: {resumo}')
            else:
                registrar(f'FALHOU {uf} em {dur/60:.1f} min (exit {proc.returncode}) :: {resumo}')
                falhas.append(uf)
        time.sleep(5)

    registrar(f'fim. falhas: {falhas or "nenhuma"}')


if __name__ == '__main__':
    main()
