#!/usr/bin/env bash
set -euo pipefail

PAYLOAD="$(cat || true)"
CWD="$(printf '%s' "$PAYLOAD" | python3 -c 'import json,sys; d=json.load(sys.stdin) if sys.stdin else {}; print(d.get("cwd",""))' 2>/dev/null || true)"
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
elif [ -z "$BIN" ] && command -v iacorrect >/dev/null 2>&1; then
  BIN="$(command -v iacorrect)"
elif [ -z "$BIN" ] && [ -x "$HOME/.local/bin/iacorrect" ]; then
  BIN="$HOME/.local/bin/iacorrect"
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
