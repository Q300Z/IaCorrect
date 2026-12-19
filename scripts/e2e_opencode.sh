#!/usr/bin/env bash
# D-11 + E3 : test E2E headless OpenCode ↔ plugin IaCorrect.
#
# Lance une véritable session OpenCode (`opencode run`, mode service par défaut)
# sur un dépôt jetable déjà indexé, demande l'appel de `iacorrect_search` via
# les outils du plugin, puis analyse le flux JSONL en deux temps :
#
#   GATES (échec = exit 1) :
#     1. l'outil iacorrect a été appelé (directement ou via le runtime Code Mode) ;
#     2. le résultat remonte bien `src/payments.py` (symbole `process_refund`).
#
#   RAPPORT D'UTILISATION E3 (`${WORKDIR}/e2e_report.json`, écrit même en cas
#   d'échec pour diagnostic) — feedback sur l'utilisation faite par le LLM :
#     - appels d'outils (nom, comptage, erreurs de state) ;
#     - qualité des appels iacorrect_search : requête transmise, repo passé
#       explicitement (important en mode service), résultat attendu présent ;
#     - réponse finale : citation du fichier / du symbole ;
#     - efficacité : étapes, retries, appels d'outils en erreur ;
#     - verdict PASS/FAIL + lignes de feedback lisibles.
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

echo "E2E OpenCode : analyse du flux + rapport d'utilisation (E3)…"
set +e
"${REPO_ROOT}/.venv/bin/python" - "${WORKDIR}/session.jsonl" "${WORKDIR}" <<'PYEOF'
"""Analyse du flux JSONL d'une session OpenCode E2E (D-11) + rapport E3.

Gates (exit 1 si violés) : iacorrect_search appelé ; payments.py présent dans
les résultats ou la réponse finale. Le rapport d'utilisation (feedback sur la
manière dont le LLM a employé les outils) est TOUJOURS écrit dans
e2e_report.json, même quand un gate échoue — c'est le diagnostic principal.
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path

jsonl_path, workdir = Path(sys.argv[1]), Path(sys.argv[2])

events = []
with jsonl_path.open(encoding="utf-8") as handle:
    for line in handle:
        line = line.strip()
        if line:
            events.append(json.loads(line))

# ------------------------------------------------------------------ collecte
tool_calls: list[dict] = []  # un dict par appel d'outil
tool_name_counts: Counter[str] = Counter()
final_text_parts: list[str] = []
retry_count = 0
step_count = 0

for event in events:
    etype = event.get("type")
    if etype == "retry":
        retry_count += 1
    elif etype == "step_start":
        step_count += 1
    elif etype == "text":
        final_text_parts.append(event.get("part", {}).get("text", ""))
    elif etype == "tool_use":
        part = event.get("part", {})
        state = part.get("state", {})
        tool_calls.append(
            {
                "tool": part.get("tool", ""),
                "status": state.get("status", ""),
                "input": state.get("input"),
                "output": state.get("output"),
            }
        )
        tool_name_counts[part.get("tool", "?")] += 1

final_text = "\n".join(final_text_parts)
call_blobs = [
    json.dumps({"input": c["input"], "output": c["output"]}, ensure_ascii=False)
    for c in tool_calls
]

# ------------------------------------------------- détection iacorrect_search
iacorrect_calls: list[dict] = []
via_code_mode = False
for call in tool_calls:
    blob = json.dumps({"input": call["input"], "output": call["output"]}, ensure_ascii=False)
    if call["tool"].startswith("iacorrect_") or "iacorrect_search" in blob:
        iacorrect_calls.append(call)
        if call["tool"] == "execute":  # appel via le runtime Code Mode
            via_code_mode = True

# Paramètres des appels search (input direct OU code Code Mode)
queries: list[str] = []
repo_passed = False
for call in iacorrect_calls:
    inp = call["input"]
    if isinstance(inp, dict):
        query = inp.get("query") or inp.get("q") or ""
        if query:
            queries.append(str(query))
        if inp.get("repo"):
            repo_passed = True
    code = ""
    if isinstance(inp, dict):
        code = str(inp.get("code", ""))
    elif isinstance(inp, str):
        code = inp
    if code:
        # Forme 1 : appel direct avec args nommés — iacorrect_search(query="…", …)
        m = re.search(
            r"iacorrect_search\([^)]*?query\s*=\s*[\"']([^\"']+)[\"']", code
        )
        # Forme 2 : appel Code Mode avec objet JSON/JS — clés quotées ou non :
        # iacorrect_search({"query": "…", …})  ou  tools.iacorrect_search({query: "…", …})
        if not m:
            m = re.search(
                r"iacorrect_search\(\s*\{[^}]*?[\"]?query[\"]?\s*:\s*[\"']([^\"']+)[\"']",
                code,
            )
        if m:
            queries.append(m.group(1))
        if re.search(r"[\"']?repo[\"']?\s*[:=]", code):
            repo_passed = True

# Résultat attendu présent dans les sorties d'outils ?
tool_blob = "\n".join(call_blobs)
results_expected = "payments.py" in tool_blob or "process_refund" in tool_blob

# Réponse finale
answer_file = "payments.py" in final_text
answer_symbol = "process_refund" in final_text

# Erreurs d'outils (state en erreur OU sortie signalant un échec)
errored_calls = [
    c["tool"]
    for c in tool_calls
    if str(c["status"]).lower() in ("error", "failed")
    or (isinstance(c["output"], str) and "Traceback" in c["output"])
]

# --------------------------------------------------------------------- gates
gate_tool_called = bool(iacorrect_calls)
gate_result = "payments.py" in tool_blob or "payments.py" in final_text
verdict = "PASS" if (gate_tool_called and gate_result) else "FAIL"

# --------------------------------------------------------------- feedback E3
feedback: list[str] = []
feedback.append(
    f"iacorrect_search appelé {len(iacorrect_calls)} fois "
    f"({'via Code Mode execute' if via_code_mode else 'directement'})."
)
if queries:
    relevance = [q for q in queries if "refund" in q.lower()]
    feedback.append(
        f"requêtes transmises : {queries} — "
        f"{'requête pertinente' if relevance else 'requête hors-sujet (attendu : refund)'}."
    )
else:
    feedback.append("requête iacorrect_search non identifiable dans les inputs.")
feedback.append(
    f"repo passé explicitement aux appels search : {'oui' if repo_passed else 'non'} "
    "(important en mode service, sinon la racine du service est utilisée)."
)
feedback.append(
    f"résultat attendu (payments.py/process_refund) dans les sorties d'outils : "
    f"{'oui' if results_expected else 'non'}."
)
feedback.append(
    f"réponse finale : fichier cité {'oui' if answer_file else 'non'}, "
    f"symbole cité {'oui' if answer_symbol else 'non'}."
)
feedback.append(
    f"efficacité : {step_count} étape(s), {retry_count} retry, {len(tool_calls)} appel(s) d'outil."
)
if len(tool_calls) > 8:
    feedback.append(
        f"⚠ {len(tool_calls)} appels d'outils pour une tâche simple — cheminement possible "
        "à rationaliser (prompt plus explicite, ou outils du plugin mieux découverts)."
    )
if errored_calls:
    feedback.append(f"⚠ appels d'outils en erreur : {errored_calls}.")
if not gate_tool_called:
    feedback.append(f"✗ GATE : iacorrect_search jamais appelé (outils vus : {sorted(tool_name_counts)}).")
if not gate_result:
    feedback.append("✗ GATE : payments.py absent des résultats et de la réponse finale.")

report = {
    "verdict": verdict,
    "gates": {"tool_called": gate_tool_called, "result_expected": gate_result},
    "events": len(events),
    "steps": step_count,
    "retries": retry_count,
    "tool_calls": dict(tool_name_counts),
    "iacorrect": {
        "calls": len(iacorrect_calls),
        "via": "code_mode" if via_code_mode else ("direct" if iacorrect_calls else "none"),
        "queries": queries,
        "repo_passed": repo_passed,
        "results_expected": results_expected,
        "errored_tools": errored_calls,
    },
    "answer": {"mentions_file": answer_file, "mentions_symbol": answer_symbol},
    "feedback": feedback,
}

report_path = workdir / "e2e_report.json"
report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

print(f"Verdict : {verdict}")
for line in feedback:
    print(f"  - {line}")
print(f"Rapport écrit : {report_path}")

sys.exit(0 if verdict == "PASS" else 1)
PYEOF
ANALYSE_EXIT=$?
set -e

if [[ "${ANALYSE_EXIT}" -ne 0 ]]; then
  echo "E2E OpenCode : KO — gates/assertions échoués (flux + rapport conservés dans ${WORKDIR})"
  exit 1
fi

echo "E2E OpenCode : OK (détails conservés dans ${WORKDIR})"