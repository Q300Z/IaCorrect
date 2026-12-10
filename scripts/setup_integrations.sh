#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

INSTALL_ANTIGRAVITY=1
INSTALL_OPENCODE=1
OPENCODE_TARGET=""
CHECK=0

usage() {
  cat <<'EOF'
Usage: scripts/setup_integrations.sh [options]

Configure IaCorrect pour Antigravity CLI et OpenCode.

Options:
  --antigravity-only      Installe uniquement le plugin Antigravity CLI
  --opencode-only         Installe uniquement le plugin OpenCode
  --target <chemin>       Installe OpenCode localement dans <chemin>/.opencode
                          (par défaut : installation globale dans ~/.config/opencode)
  --check                 Valide le plugin Antigravity et compare la copie OpenCode
                          sans rien modifier (code de sortie non nul si dérive)
  -h, --help              Affiche cette aide
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --antigravity-only)
      INSTALL_OPENCODE=0
      shift
      ;;
    --opencode-only)
      INSTALL_ANTIGRAVITY=0
      shift
      ;;
    --target)
      [[ $# -ge 2 ]] || { echo "Erreur: --target requiert un chemin." >&2; exit 1; }
      OPENCODE_TARGET="$2"
      shift 2
      ;;
    --check)
      CHECK=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Option inconnue : $1" >&2
      usage
      exit 1
      ;;
  esac
done

# Mode vérification : aucune modification, code de sortie non nul si dérive.
if [[ "${CHECK}" -eq 1 ]]; then
  echo "=== IaCorrect — Vérification (--check) : aucun fichier ne sera modifié ==="
  CHECK_EXIT=0

  if [[ "${INSTALL_ANTIGRAVITY}" -eq 1 ]]; then
    if command -v agy >/dev/null 2>&1; then
      if agy plugin validate --strict "${REPO_ROOT}/integrations/antigravity/iacorrect" >/dev/null 2>&1; then
        echo "OK   Plugin Antigravity (validation stricte)."
      else
        echo "KO   Plugin Antigravity : validation stricte échouée." >&2
        CHECK_EXIT=1
      fi
    else
      echo "SKIP Validation Antigravity : 'agy' introuvable."
    fi
  fi

  if [[ "${INSTALL_OPENCODE}" -eq 1 ]]; then
    if [[ -n "${OPENCODE_TARGET}" ]]; then
      DEST_DIR="${OPENCODE_TARGET}/.opencode"
    else
      DEST_DIR="${HOME}/.config/opencode"
    fi
    if [[ ! -d "${DEST_DIR}" ]]; then
      echo "KO   OpenCode : ${DEST_DIR} n'existe pas (rien à comparer)." >&2
      CHECK_EXIT=1
    else
      DRIFT=0
      while IFS= read -r -d '' src_file; do
        rel="${src_file#"${REPO_ROOT}/integrations/opencode/.opencode/"}"
        if [[ ! -f "${DEST_DIR}/${rel}" ]] || ! cmp -s "${src_file}" "${DEST_DIR}/${rel}"; then
          echo "KO   Divergence OpenCode : ${rel}" >&2
          DRIFT=1
        fi
      done < <(find "${REPO_ROOT}/integrations/opencode/.opencode" -type f -print0)
      if [[ ! -f "${DEST_DIR}/package.json" ]] || ! cmp -s "${REPO_ROOT}/integrations/opencode/package.json" "${DEST_DIR}/package.json"; then
        echo "KO   Divergence OpenCode : package.json" >&2
        DRIFT=1
      fi
      if [[ "${DRIFT}" -eq 0 ]]; then
        echo "OK   Plugin OpenCode synchronisé (${DEST_DIR})."
      else
        echo "→ Relancez ce script sans --check pour resynchroniser." >&2
        CHECK_EXIT=1
      fi
    fi
  fi

  if [[ "${CHECK_EXIT}" -eq 0 ]]; then
    echo "=== Vérification OK ==="
  else
    echo "=== Vérification en échec ===" >&2
  fi
  exit "${CHECK_EXIT}"
fi

echo "=== IaCorrect — Configuration des intégrations ==="

# 1. Vérifier / installer le CLI globalement via uv tool
if command -v uv >/dev/null 2>&1; then
  echo "[1/3] Installation globale de iacorrect via uv tool..."
  uv tool install --editable "${REPO_ROOT}"
elif [[ -x "${REPO_ROOT}/.venv/bin/iacorrect" ]]; then
  echo "[1/3] Environnement Python local détecté (${REPO_ROOT}/.venv/bin/iacorrect)."
else
  echo "Attention : 'uv' introuvable et .venv/bin/iacorrect absent." >&2
  echo "Installez uv (https://docs.astral.sh/uv/) puis relancez ce script." >&2
fi

# 2. Antigravity CLI
if [[ "${INSTALL_ANTIGRAVITY}" -eq 1 ]]; then
  echo "[2/3] Configuration d'Antigravity CLI..."
  if command -v agy >/dev/null 2>&1; then
    agy plugin validate --strict "${REPO_ROOT}/integrations/antigravity/iacorrect"
    agy plugin install "${REPO_ROOT}/integrations/antigravity/iacorrect"
    echo "Plugin Antigravity installé."
  else
    echo "Commande 'agy' introuvable : installation Antigravity ignorée."
    echo "Pour l'installer plus tard : agy plugin install ${REPO_ROOT}/integrations/antigravity/iacorrect"
  fi
fi

# 3. OpenCode
if [[ "${INSTALL_OPENCODE}" -eq 1 ]]; then
  echo "[3/3] Configuration d'OpenCode..."
  if [[ -n "${OPENCODE_TARGET}" ]]; then
    DEST_DIR="${OPENCODE_TARGET}/.opencode"
  else
    DEST_DIR="${HOME}/.config/opencode"
  fi

  mkdir -p "${DEST_DIR}"
  cp -r "${REPO_ROOT}/integrations/opencode/.opencode/." "${DEST_DIR}/"
  cp "${REPO_ROOT}/integrations/opencode/package.json" "${DEST_DIR}/"

  # Nettoyage des vestiges V1 : OpenCode V2 ne charge plus le dossier tools/
  if [[ -f "${DEST_DIR}/tools/iacorrect.ts" ]]; then
    rm -f "${DEST_DIR}/tools/iacorrect.ts"
    rmdir "${DEST_DIR}/tools" 2>/dev/null || true
    echo "Vestige V1 supprimé : tools/iacorrect.ts (les outils sont désormais dans le plugin)."
  fi

  if command -v bun >/dev/null 2>&1; then
    (cd "${DEST_DIR}" && bun install)
  elif command -v npm >/dev/null 2>&1; then
    (cd "${DEST_DIR}" && npm install)
  else
    echo "Attention : ni 'bun' ni 'npm' n'est disponible. Lancez 'bun install' dans ${DEST_DIR}." >&2
  fi
  echo "Plugin OpenCode installé dans ${DEST_DIR}."
fi

echo "=== Terminé ==="
