#!/usr/bin/env bash
# Shared helpers for the IaCorrect Antigravity hooks.
# Sourced by session_status.sh and post_edit_reindex.sh — not executed directly.

# Echo the best available Python interpreter (python3 → python), empty if none.
# python3 (Linux/macOS) puis python (Windows/Git Bash, venv uv).
iacorrect_python() {
  if command -v python3 >/dev/null 2>&1; then printf 'python3'
  elif command -v python >/dev/null 2>&1; then printf 'python'
  fi
}

# Extract "cwd" from the hook payload (JSON captured on stdin by the caller).
# Resolution order: python3/python, then jq as a last resort.
# Usage: CWD="$(iacorrect_parse_cwd "$PAYLOAD")"  → path or empty string.
iacorrect_parse_cwd() {
  local payload="${1:-}" cwd="" py
  py="$(iacorrect_python)"
  if [ -n "$py" ]; then
    cwd="$(printf '%s' "$payload" | "$py" -c 'import json,sys; d=json.load(sys.stdin) if sys.stdin else {}; print(d.get("cwd",""))' 2>/dev/null || true)"
  fi
  if [ -z "$cwd" ] && command -v jq >/dev/null 2>&1; then
    cwd="$(printf '%s' "$payload" | jq -r '.cwd // empty' 2>/dev/null || true)"
  fi
  printf '%s' "$cwd"
}

# Resolve the iacorrect binary for a given workspace directory.
# Order: $IACORRECT_BIN → <cwd>/.venv/bin/iacorrect → <cwd>/.venv/Scripts/iacorrect.exe
#        → iacorrect on PATH → ~/.local/bin/iacorrect[.exe].
# Usage: BIN="$(iacorrect_resolve_bin "$CWD")"  → path or empty string.
iacorrect_resolve_bin() {
  local cwd="${1:-}" bin="${IACORRECT_BIN:-}"
  if [ -z "$bin" ] && [ -n "$cwd" ] && [ -x "$cwd/.venv/bin/iacorrect" ]; then
    bin="$cwd/.venv/bin/iacorrect"
  elif [ -z "$bin" ] && [ -n "$cwd" ] && [ -x "$cwd/.venv/Scripts/iacorrect.exe" ]; then
    bin="$cwd/.venv/Scripts/iacorrect.exe"
  elif [ -z "$bin" ] && command -v iacorrect >/dev/null 2>&1; then
    bin="$(command -v iacorrect)"
  elif [ -z "$bin" ] && [ -x "$HOME/.local/bin/iacorrect" ]; then
    bin="$HOME/.local/bin/iacorrect"
  elif [ -z "$bin" ] && [ -x "$HOME/.local/bin/iacorrect.exe" ]; then
    bin="$HOME/.local/bin/iacorrect.exe"
  fi
  printf '%s' "$bin"
}