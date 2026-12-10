#!/usr/bin/env bash
# PostToolUse hook: incremental reindex after write_file / edit_file.
# Disabled by default ("enabled": false in hooks.json) — see README.md.
# Fire-and-forget: the index runs in the background, output ignored (by design);
# verify freshness with `iacorrect stats` when in doubt.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

PAYLOAD="$(cat || true)"
CWD="$(iacorrect_parse_cwd "$PAYLOAD")"

if [ -z "$CWD" ] || [ ! -d "$CWD" ]; then
  printf '{}\n'
  exit 0
fi

BIN="$(iacorrect_resolve_bin "$CWD")"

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