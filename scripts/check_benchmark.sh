#!/usr/bin/env bash
# Gate de non-régression du benchmark (Lot H0) :
#   1. construit le dépôt fixture déterministe dans un répertoire temporaire
#   2. l'indexe (iacorrect index, cwd = fixture)
#   3. lance le benchmark avec les requêtes naturelles curées
#   4. compare les métriques aux planchers de tests/baseline_benchmark.json
#      (recall_at_10 + mrr par mode ; violation => exit 1)
#
# Usage: scripts/check_benchmark.sh
# Variables d'environnement :
#   IACORRECT_BENCH_LIMIT  limite de cas minés (défaut 25 ; le défaut CLI est 40)
#
# En CI (variable d'environnement CI définie, comme sur GitHub Actions), un
# prérequis manquant (.venv, baseline, git) fait ÉCHOUER le gate : un SKIP
# silencieux masquerait une gate désactivée sur une CI mal configurée. En
# local, le prérequis manquant reste un SKIP (confort dev).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PY="${REPO_ROOT}/.venv/bin/python"
IACORRECT="${REPO_ROOT}/.venv/bin/iacorrect"
BASELINE="${REPO_ROOT}/tests/baseline_benchmark.json"
LIMIT="${IACORRECT_BENCH_LIMIT:-25}"

step() { printf '\n=== %s ===\n' "$1"; }
ok()   { printf '  OK   %s\n' "$1"; }
ko()   { printf '  KO   %s\n' "$1" >&2; }

if [[ ! -x "${PY}" || ! -x "${IACORRECT}" ]]; then
  if [[ -n "${CI:-}" ]]; then
    ko ".venv introuvable en CI — 'uv sync' doit précéder le gate (gate non évalué)"
    exit 1
  fi
  echo "  SKIP .venv introuvable (uv sync pour l'installer)"
  exit 0
fi
if [[ ! -f "${BASELINE}" ]]; then
  if [[ -n "${CI:-}" ]]; then
    ko "baseline absente en CI (${BASELINE}) — gate non évalué"
    exit 1
  fi
  echo "  SKIP baseline absente (${BASELINE})"
  exit 0
fi
if ! command -v git >/dev/null 2>&1; then
  if [[ -n "${CI:-}" ]]; then
    ko "git introuvable en CI (requis pour construire le fixture) — gate non évalué"
    exit 1
  fi
  echo "  SKIP git introuvable (requis pour construire le fixture)"
  exit 0
fi

WORKDIR="$(mktemp -d)"
trap 'rm -rf "${WORKDIR}"' EXIT
FIXTURE="${WORKDIR}/repo"

# --- 1. Fixture déterministe -------------------------------------------------
step "1/4 Fixture déterministe (${LIMIT} cas minés)"
if "${PY}" "${REPO_ROOT}/scripts/make_benchmark_fixture.py" "${FIXTURE}"; then
  ok "fixture construite (${FIXTURE##*/})"
else
  ko "construction de la fixture"
  exit 1
fi

# --- 2. Indexation -----------------------------------------------------------
# cwd = fixture => project_root et db_path résolus dans le temp (aucune
# pollution du dépôt) ; on neutralise les overrides d'environnement pour que
# le benchmark lise l'index du fixture.
step "2/4 Indexation (iacorrect index)"
(
  cd "${FIXTURE}" &&
  unset IACORRECT_ROOT IACORRECT_DB_PATH &&
  "${IACORRECT}" index >/dev/null 2>&1
)
if [[ -f "${FIXTURE}/.iacorrect/${FIXTURE##*/}.db" ]]; then
  ok "index construit"
else
  ko "indexation du fixture"
  exit 1
fi

# --- 3. Benchmark ------------------------------------------------------------
step "3/4 Benchmark (--limit ${LIMIT} --queries)"
(
  cd "${FIXTURE}" &&
  unset IACORRECT_ROOT IACORRECT_DB_PATH &&
  "${IACORRECT}" benchmark --json --limit "${LIMIT}" --queries queries.json \
    >"${WORKDIR}/results.json" 2>"${WORKDIR}/bench.log"
)
BENCH_EXIT=$?
if [[ ${BENCH_EXIT} -ne 0 || ! -s "${WORKDIR}/results.json" ]]; then
  ko "exécution du benchmark (exit ${BENCH_EXIT})"
  tail -5 "${WORKDIR}/bench.log" >&2 || true
  exit 1
fi
"${PY}" - "${WORKDIR}/results.json" <<'PYEOF'
import json, sys
res = json.load(open(sys.argv[1]))
print(f"  OK   benchmark : {res['cases_count']} cas commit + "
      f"{res['nl_queries']['count']} requêtes naturelles")
for section, modes in (("modes", res["modes"]), ("nl_queries", res["nl_queries"]["modes"])):
    for mode, m in modes.items():
        print(f"       {section}/{mode:<12} r@10={m['recall_at_10']:<6} mrr={m['mrr']}")
PYEOF

# --- 4. Comparaison aux planchers ---------------------------------------------
step "4/4 Comparaison aux planchers (tests/baseline_benchmark.json)"
if "${PY}" - "${WORKDIR}/results.json" "${BASELINE}" <<'PYEOF'
import json, sys
from iacorrect.benchmark import baseline_violations

results = json.load(open(sys.argv[1]))
baseline = json.load(open(sys.argv[2]))
violations = baseline_violations(results, baseline)
for v in violations:
    print(f"  KO   {v}")
sys.exit(1 if violations else 0)
PYEOF
then
  ok "aucune violation des planchers"
  exit 0
else
  ko "régression détectée vs planchers du gate"
  exit 1
fi