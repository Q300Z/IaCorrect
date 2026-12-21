#!/usr/bin/env bash
# SessionStart hook: detect an existing IaCorrect index, inject a session hint,
# and trigger a background incremental sync. Degrades gracefully ({}, exit 0).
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

HAS_INDEX=0
DB_ARG=""
if [ -f "$CWD/iacorrect.toml" ]; then
  HAS_INDEX=1
elif compgen -G "$CWD/.iacorrect/*.db" >/dev/null 2>&1; then
  # Convention : .iacorrect/<nom-du-dépôt>.db ; repli : ancien index.db.
  HAS_INDEX=1
  NAMED_DB="$CWD/.iacorrect/$(basename "$CWD").db"
  if [ -f "$NAMED_DB" ]; then
    DB_ARG="$NAMED_DB"
  else
    DB_ARG="$(compgen -G "$CWD/.iacorrect/*.db" | head -1)"
  fi
elif compgen -G "$CWD/data/*.db" >/dev/null 2>&1; then
  HAS_INDEX=1
fi

if [ "$HAS_INDEX" -eq 1 ]; then
  # Trigger fast incremental sync in background if binary is available
  if [ -n "$BIN" ]; then
    if [ -f "$CWD/iacorrect.toml" ]; then
      (cd "$CWD" && "$BIN" index --all >/dev/null 2>&1 &) || true
    elif [ -n "$DB_ARG" ]; then
      (cd "$CWD" && "$BIN" index --repo "$CWD" --db "$DB_ARG" >/dev/null 2>&1 &) || true
    else
      (cd "$CWD" && "$BIN" index >/dev/null 2>&1 &) || true
    fi
  fi
  MSG="IaCorrect index is active in this workspace (auto-synced). Prefer IaCorrect hybrid search/analyze before broad grep."
else
  MSG="No IaCorrect index found yet in this workspace. Activate skill 'iacorrect-bootstrap' on your first codebase task to automatically configure and index it (greenfield or legacy Git/SVN)."
fi

PY="$(iacorrect_python)"
if [ -n "$PY" ]; then
  "$PY" -c 'import json,sys; print(json.dumps({"injectSteps":[{"systemMessage":{"systemMessage":sys.argv[1]}}]}))' "$MSG" 2>/dev/null || printf '{}\n'
else
  printf '{}\n'
fi
exit 0