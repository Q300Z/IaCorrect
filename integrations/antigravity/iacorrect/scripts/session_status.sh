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

# Resolve iacorrect binary
BIN="${IACORRECT_BIN:-}"
if [ -z "$BIN" ] && [ -x "$CWD/.venv/bin/iacorrect" ]; then
  BIN="$CWD/.venv/bin/iacorrect"
elif [ -z "$BIN" ] && command -v iacorrect >/dev/null 2>&1; then
  BIN="$(command -v iacorrect)"
elif [ -z "$BIN" ] && [ -x "$HOME/.local/bin/iacorrect" ]; then
  BIN="$HOME/.local/bin/iacorrect"
fi

HAS_INDEX=0
DB_ARG=""
if [ -f "$CWD/iacorrect.toml" ]; then
  HAS_INDEX=1
elif [ -f "$CWD/.iacorrect/index.db" ]; then
  HAS_INDEX=1
  DB_ARG="$CWD/.iacorrect/index.db"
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

python3 -c 'import json,sys; print(json.dumps({"injectSteps":[{"systemMessage":{"systemMessage":sys.argv[1]}}]}))' "$MSG" 2>/dev/null || printf '{}\n'
exit 0
