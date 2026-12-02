#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
UNIT="hpc-head-recovery-$CLUSTER_NAME.service"
watchdog() { python3 "$ROOT/scripts/head-recovery.py" "$@"; }

case "${1:-}" in
  install)
    [[ "$(uname -s)" == Linux ]] || fail 'Watchdog harus dipasang pada host Linux/WSL.'
    systemctl show-environment >/dev/null
    sudo -v
    watchdog prepare
    watchdog wait
    export RECOVERY_USER RECOVERY_PATH
    RECOVERY_USER="$(id -un)"
    RECOVERY_PATH="$PATH"
    watchdog unit > "$ROOT/.runtime/$UNIT"
    sudo install -m 0644 "$ROOT/.runtime/$UNIT" "/etc/systemd/system/$UNIT"
    sudo systemctl daemon-reload
    sudo systemctl enable "$UNIT"
    sudo systemctl restart "$UNIT"
    systemctl is-active "$UNIT"
    ;;
  uninstall)
    if [[ -f "/etc/systemd/system/$UNIT" ]]; then
      sudo systemctl disable --now "$UNIT"
      sudo rm "/etc/systemd/system/$UNIT"
      sudo systemctl daemon-reload
    fi
    ;;
  run)
    [[ "${2:-$CLUSTER_NAME}" == "$CLUSTER_NAME" ]] || fail 'CLUSTER_NAME berbeda dari unit watchdog.'
    exec python3 "$ROOT/scripts/head-recovery.py" run
    ;;
  probe) watchdog probe ;;
  *) fail 'Pemakaian: bash scripts/head-recovery.sh {install|uninstall|probe}' ;;
esac
