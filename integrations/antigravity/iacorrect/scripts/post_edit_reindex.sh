#!/usr/bin/env bash
set -euo pipefail

PAYLOAD="$(cat || true)"
# python3 (Linux/macOS) puis python (Windows/Git Bash, venv uv) ; jq en dernier recours
PY=""
if command -v python3 >/dev/null 2>&1; then PY=python3; elif command -v python >/dev/null 2>&1; then PY=python; fi
CWD=""
if [ -n "$PY" ]; then
  CWD="$(printf '%s' "$PAYLOAD" | "$PY" -c 'import json,sys; d=json.load(sys.stdin) if sys.stdin else {}; print(d.get("cwd",""))' 2>/dev/null || true)"
fi
if [ -z "$CWD" ] && command -v jq >/dev/null 2>&1; then
  CWD="$(printf '%s' "$PAYLOAD" | jq -r '.cwd // empty' 2>/dev/null || true)"
fi

if [ -z "$CWD" ] || [ ! -d "$CWD" ]; then
  printf '{}\n'
  exit 0
fi

BIN="${IACORRECT_BIN:-}"
if [ -z "$BIN" ] && [ -x "$CWD/.venv/bin/iacorrect" ]; then
  BIN="$CWD/.venv/bin/iacorrect"
elif [ -z "$BIN" ] && [ -x "$CWD/.venv/Scripts/iacorrect.exe" ]; then
  BIN="$CWD/.venv/Scripts/iacorrect.exe"
elif [ -z "$BIN" ] && command -v iacorrect >/dev/null 2>&1; then
  BIN="$(command -v iacorrect)"
elif [ -z "$BIN" ] && [ -x "$HOME/.local/bin/iacorrect" ]; then
  BIN="$HOME/.local/bin/iacorrect"
elif [ -z "$BIN" ] && [ -x "$HOME/.local/bin/iacorrect.exe" ]; then
  BIN="$HOME/.local/bin/iacorrect.exe"
fi

if [ -n "$BIN" ]; then
  if [ -f "$CWD/iacorrect.toml" ]; then
    (cd "$CWD" && "$BIN" index --all >/dev/null 2>&1 &) || true
  elif [ -f "$CWD/.iacorrect/index.db" ]; then
    (cd "$CWD" && "$BIN" index --repo "$CWD" --db "$CWD/.iacorrect/index.db" >/dev/null 2>&1 &) || true
  elif compgen -G "$CWD/data/*.db" >/dev/null 2>&1; then
    (cd "$CWD" && "$BIN" index >/dev/null 2>&1 &) || true
  fi
fi

printf '{}\n'
exit 0
