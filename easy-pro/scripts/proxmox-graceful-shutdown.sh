#!/bin/bash
# Shutdown gracioso para Proxmox VE
# Caminho: /usr/local/bin/proxmox-graceful-shutdown.sh
#
# Disparado pelo upsmon quando a bateria está em estado crítico.
# Desliga VMs e LXCs antes do host para evitar corrupção de dados.

set -u

LOGFILE=/var/log/nut-shutdown.log
SHUTDOWN_TIMEOUT=60
QUEDAS_DIR=/var/log/nut-quedas
REGISTRO="$QUEDAS_DIR/$(date '+%Y-%m-%d_%H%M%S').log"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') [shutdown] $*" | tee -a "$LOGFILE"
}

# Guarda o estado do nobreak e as leituras da descarga para análise posterior.
# Nada aqui pode impedir ou atrasar muito o shutdown: tudo tem timeout.
salvar_registro() {
    mkdir -p "$QUEDAS_DIR" || return 0
    {
        echo "# $1 em $(date '+%Y-%m-%d %H:%M:%S')"
        timeout 5 upsc ragtech@localhost 2>/dev/null
        echo "# Leituras e eventos das últimas 6 horas"
        timeout 10 journalctl -b --since "6 hours ago" --no-pager -o short-iso \
            -u ragtech-nut -u nut-monitor
    } > "$REGISTRO.tmp" 2>&1 && mv "$REGISTRO.tmp" "$REGISTRO"
    timeout 5 sync -f "$QUEDAS_DIR"
}

log "=========================================="
log "Shutdown disparado pelo NUT (UPS crítico)"
log "=========================================="

# Primeira cópia já, em paralelo, caso a bateria acabe antes do fim
salvar_registro "Shutdown disparado" &

# 1. Desligar VMs (KVM)
if command -v qm >/dev/null 2>&1; then
    for vmid in $(qm list 2>/dev/null | awk 'NR>1 && $3=="running" {print $1}'); do
        log "Desligando VM $vmid (timeout ${SHUTDOWN_TIMEOUT}s)"
        qm shutdown "$vmid" --timeout "$SHUTDOWN_TIMEOUT" --forceStop 1 &
    done
fi

# 2. Desligar LXCs
if command -v pct >/dev/null 2>&1; then
    for ctid in $(pct list 2>/dev/null | awk 'NR>1 && $2=="running" {print $1}'); do
        log "Desligando LXC $ctid (timeout ${SHUTDOWN_TIMEOUT}s)"
        pct shutdown "$ctid" --timeout "$SHUTDOWN_TIMEOUT" --forceStop 1 &
    done
fi

# Aguarda todos os shutdowns terminarem (max ~SHUTDOWN_TIMEOUT)
log "Aguardando containers/VMs desligarem..."
wait

# Segunda cópia, agora com a descarga durante o desligamento dos guests
salvar_registro "Guests desligados"
log "Histórico da queda em $REGISTRO"

# 3. Sincroniza filesystems
log "Sincronizando filesystems"
sync
sync

# 4. Desliga o host
log "Desligando o host"
/sbin/shutdown -h +0 "Bateria do nobreak crítica"
