#!/usr/bin/env bash
# WSL launcher for the Windows Python environment and Windows Credential Manager.
set -eu
cd "$(dirname "$0")/../.."
export WSLENV="${WSLENV:+$WSLENV:}HTTPS_PROXY/w"
python="$(command -v python.exe)"
if [ -d src/obj/probe-deps ]; then
    export PYTHONPATH="$(wslpath -w "$PWD/src/obj/probe-deps")"
    export WSLENV="$WSLENV:PYTHONPATH/w"
fi
exec "$python" -X utf8 -B api/live/probe.py "$@"
