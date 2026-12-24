#!/bin/sh
# Starts Linux Download Manager from source with the environment made by linux/setup.sh.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
VENV="${XDG_DATA_HOME:-$HOME/.local/share}/linux-download-manager/venv"

if [ ! -x "$VENV/bin/python" ]; then
    echo "Önce kurulumu çalıştırın: $ROOT/linux/setup.sh" >&2
    exit 1
fi
exec "$VENV/bin/python" "$ROOT/app/main.py" "$@"
