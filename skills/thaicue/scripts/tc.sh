#!/usr/bin/env sh
# macOS / Linux launcher for ThaiCue. Prefers the per-install inference environment.
set -eu
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
RUNNER="$SCRIPT_DIR/thaicue.py"
CONFIG="$SCRIPT_DIR/runtime.local.json"
PY="${THAICUE_PYTHON:-}"

if [ -z "$PY" ] && [ -f "$CONFIG" ] && [ ! -L "$CONFIG" ]; then
    SYS_PY="$(command -v python3 || command -v python || true)"
    if [ -n "$SYS_PY" ]; then
        PY="$("$SYS_PY" -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8-sig")); p=d.get("python",""); print(p if isinstance(p,str) and p.startswith("/") else "")' "$CONFIG" 2>/dev/null || true)"
    fi
fi
if [ -z "$PY" ]; then
    PY="$(command -v python3 || command -v python || true)"
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
    echo "Set THAICUE_PYTHON to an existing Python 3.11+ executable." >&2
    exit 1
fi
exec "$PY" -B -X utf8 "$RUNNER" "$@"
