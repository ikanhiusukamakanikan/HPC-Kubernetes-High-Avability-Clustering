#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/../scripts/common.sh"
exec python3 "$ROOT/tests/recovery_cluster.py" "$@"
