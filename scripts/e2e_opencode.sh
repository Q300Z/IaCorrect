#!/usr/bin/env bash
# D-11 : test E2E headless OpenCode ↔ plugin IaCorrect.
#
# Lance une véritable session OpenCode (`opencode run`, mode service par défaut)
# sur un dépôt jetable déjà indexé, demande l'appel de `iacorrect_search` via
# les outils du plugin, puis vérifie dans le flux JSONL que :
#   1. l'outil iacorrect a été appelé (directement ou via le runtime Code Mode) ;
#   2. le résultat remonte bien `src/payments.py` (symbole `process_refund`).
#
# Hermeticité : l'indexation préalable est 100 % CPU (modèles fastembed déjà en
# cache, `IACORRECT_EMBEDDING_AUTO_URL=""`, `IACORRECT_GPU_SIDECAR=off`) — aucun
# conteneur n'est lancé. La phase OpenCode peut utiliser le serveur d'embeddings
# local s'il est déjà démarré (aucun spawn) ou tomber en CPU sinon.
#
# Usage :
#   ./scripts/e2e_opencode.sh                 # autonome (skip propre si absent)
#   IACORRECT_E2E=1 ./scripts/check_integrations.sh   # étape 6 du hook pré-commit
#
# Variables d'environnement :
#   IACORRECT_E2E_MODEL   modèle OpenCode (défaut : local/qwen4-35b)
#   IACORRECT_E2E_TIMEOUT   timeout de la session OpenCode (secondes, défaut : 240)
#   IACORRECT_E2E_WORKDIR dossier de travail (défaut : /tmp/opencode/iacorrect_e2e)

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL="${IACORRECT_E2E_MODEL:-local/qwen4-35b}"
SESSION_TIMEOUT="${IACORRECT_E2E_TIMEOUT:-240}"
WORKDIR="${IACORRECT_E2E_WORKDIR:-/tmp/opencode/iacorrect_e2e}"
REPO="${WORKDIR}/repo"
IC="${REPO_ROOT}/.venv/bin/iacorrect"

skip() {
  echo "E2E OpenCode : SKIP — $1"
  exit 0
}

command -v opencode >/dev/null 2>&1 || skip "binaire opencode introuvable"
[[ -x "${IC}" ]] || skip "CLI absent (${IC} — lancez scripts/setup_integrations.sh)"
[[ -d "${HOME}/.cache/iacorrect/fastembed/models--jinaai--jina-embeddings-v2-base-code" ]] \
  || skip "modèle fastembed non mis en cache (pas de téléchargement en CI hermetic)"

echo "E2E OpenCode : dépôt jetable dans ${WORKDIR}"
rm -rf "${WORKDIR}"
mkdir -p "${REPO}/src"

cat > "${REPO}/src/payments.py" <<'EOF'
"""Payment processing module."""


class PaymentGateway:
    """Handles payment authorization and refunds."""

    def authorize(self, amount: float) -> bool:
        """Authorize a payment amount."""
        return amount > 0

    def process_refund(self, transaction_id: str) -> None:
        """Process a refund for a transaction."""
        print(f"Refunding {transaction_id}")
EOF

cat > "${REPO}/src/main.py" <<'EOF'
from payments import PaymentGateway

gateway = PaymentGateway()
gateway.authorize(42.0)
EOF

echo "E2E OpenCode : indexation hermetic (CPU, hors-ligne)…"
(
  cd "${REPO}"
  IACORRECT_EMBEDDING_AUTO_URL="" IACORRECT_GPU_SIDECAR=off IACORRECT_ROOT="${REPO}" \
    "${IC}" index --repo . >/dev/null
) || { echo "E2E OpenCode : KO — indexation échouée"; exit 1; }
[[ -f "${REPO}/.iacorrect/index.db" ]] || { echo "E2E OpenCode : KO — index.db absent"; exit 1; }

echo "E2E OpenCode : session headless « ${MODEL} » (timeout ${SESSION_TIMEOUT}s)…"
set +e
(
  cd "${REPO}"
  timeout "${SESSION_TIMEOUT}" opencode run \
    -m "${MODEL}" --auto --format json --title "iacorrect-e2e" \
    "Appelle l'outil iacorrect_search avec la requête « process refund » et repo \"${REPO}\", puis indique le chemin du fichier du meilleur résultat."
) > "${WORKDIR}/session.jsonl" 2>"${WORKDIR}/session.err"
RUN_EXIT=$?
set -e

if [[ "${RUN_EXIT}" -ne 0 ]]; then
  echo "E2E OpenCode : KO — session OpenCode exit ${RUN_EXIT} (voir ${WORKDIR}/session.err)"
  tail -5 "${WORKDIR}/session.err" 2>/dev/null || true
  exit 1
fi

echo "E2E OpenCode : assertions sur ${WORKDIR}/session.jsonl…"
"${REPO_ROOT}/.venv/bin/python" - "${WORKDIR}/session.jsonl" <<'PYEOF'
import json
import sys

path = sys.argv[1]
events = []
with open(path, encoding="utf-8") as handle:
    for line in handle:
        line = line.strip()
        if line:
            events.append(json.loads(line))

# 1. Au moins un appel d'outil, et iacorrect_search atteint (appel direct OU
#    via le runtime Code Mode `execute`, comme dans les sessions réelles).
tool_names = set()
iacorrect_called = False
outputs = []
for event in events:
    if event.get("type") != "tool_use":
        continue
    part = event.get("part", {})
    state = part.get("state", {})
    tool = part.get("tool", "")
    tool_names.add(tool)
    payload = json.dumps({"input": state.get("input"), "output": state.get("output")})
    outputs.append(payload)
    if tool.startswith("iacorrect_") or "iacorrect_search" in payload:
        iacorrect_called = True

assert tool_names, "aucun appel d'outil dans la session"
assert iacorrect_called, f"iacorrect_search jamais appelé (outils vus : {sorted(tool_names)})"

# 2. Le résultat remonte le fichier attendu (output d'outil OU texte final).
blob = "\n".join(outputs)
for event in events:
    if event.get("type") == "text":
        blob += "\n" + event.get("part", {}).get("text", "")
assert "payments.py" in blob, "src/payments.py absent des résultats de la session"

print(f"OK   session : {len(events)} événements, outils appelés : {sorted(tool_names)}")
PYEOF
ASSERT_EXIT=$?

if [[ "${ASSERT_EXIT}" -ne 0 ]]; then
  echo "E2E OpenCode : KO — assertions échouées (flux conservé dans ${WORKDIR})"
  exit 1
fi

echo "E2E OpenCode : OK (détails conservés dans ${WORKDIR})"