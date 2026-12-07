#!/usr/bin/env bash
set -uo pipefail

input="$(cat || true)"
cwd=""

if [ -n "$input" ]; then
  if command -v python3 >/dev/null 2>&1; then
    cwd="$(printf '%s' "$input" | python3 -c 'import json, sys
try:
    data = json.load(sys.stdin)
    print(data.get("cwd") or "")
except Exception:
    pass' 2>/dev/null || true)"
  elif command -v jq >/dev/null 2>&1; then
    cwd="$(printf '%s' "$input" | jq -r '.cwd // empty' 2>/dev/null || true)"
  fi
fi

if [ -z "$cwd" ] || [ ! -d "$cwd" ]; then
  echo '{}'
  exit 0
fi

has_index=0
if [ -f "$cwd/iacorrect.toml" ]; then
  has_index=1
else
  shopt -s nullglob
  dbs=("$cwd"/data/*.db)
  shopt -u nullglob
  if [ ${#dbs[@]} -gt 0 ]; then
    has_index=1
  fi
fi

if [ "$has_index" -eq 0 ]; then
  echo '{}'
  exit 0
fi

iacorrect_bin=""
if [ -x "$cwd/.venv/bin/iacorrect" ]; then
  iacorrect_bin="$cwd/.venv/bin/iacorrect"
elif command -v iacorrect >/dev/null 2>&1; then
  iacorrect_bin="$(command -v iacorrect)"
fi

if [ -n "$iacorrect_bin" ]; then
  (cd "$cwd" && "$iacorrect_bin" index >/dev/null 2>&1 || true)
fi

echo '{}'
exit 0
