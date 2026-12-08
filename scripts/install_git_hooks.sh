#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="${1:-.}"
if [[ ! -d "${REPO_DIR}/.git/hooks" ]]; then
  echo "Erreur : ${REPO_DIR} n'est pas un dépôt Git (.git/hooks introuvable)." >&2
  exit 1
fi

HOOK_BODY='#!/usr/bin/env bash
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
BIN=""
if [[ -x "${REPO_ROOT}/.venv/bin/iacorrect" ]]; then
  BIN="${REPO_ROOT}/.venv/bin/iacorrect"
elif [[ -x "${REPO_ROOT}/.venv/Scripts/iacorrect.exe" ]]; then
  BIN="${REPO_ROOT}/.venv/Scripts/iacorrect.exe"
elif command -v iacorrect >/dev/null 2>&1; then
  BIN="$(command -v iacorrect)"
elif [[ -x "${HOME}/.local/bin/iacorrect" ]]; then
  BIN="${HOME}/.local/bin/iacorrect"
elif [[ -x "${HOME}/.local/bin/iacorrect.exe" ]]; then
  BIN="${HOME}/.local/bin/iacorrect.exe"
fi

if [[ -n "${BIN}" ]]; then
  if [[ -f "${REPO_ROOT}/iacorrect.toml" ]]; then
    (cd "${REPO_ROOT}" && "${BIN}" index --all >/dev/null 2>&1 &) || true
  elif [[ -f "${REPO_ROOT}/.iacorrect/index.db" ]]; then
    (cd "${REPO_ROOT}" && "${BIN}" index --repo "${REPO_ROOT}" --db "${REPO_ROOT}/.iacorrect/index.db" >/dev/null 2>&1 &) || true
  fi
fi
'

for hook in post-commit post-merge; do
  TARGET="${REPO_DIR}/.git/hooks/${hook}"
  printf '%s' "${HOOK_BODY}" > "${TARGET}"
  chmod +x "${TARGET}"
  echo "Hook Git installé : ${TARGET}"
done
