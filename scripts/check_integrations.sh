#!/usr/bin/env bash
# Vérifie les intégrations IaCorrect (lecture seule — ne modifie aucun fichier) :
#   1. Syntaxe bash des scripts et hooks
#   2. Qualité Python : ruff + mypy
#   3. Plugin OpenCode : syntaxe TypeScript + smoke fonctionnel du runner
#   4. Validation stricte du plugin Antigravity (agy, si présent)
#   5. Dérive de la schema-map vs l'index réel (.iacorrect/index.db)
#   6. Spécification d'arguments partagée (tool-spec.json ↔ CLI ↔ docs ↔ plugin)
#   7. E2E OpenCode headless (opt-in : IACORRECT_E2E=1, voir scripts/e2e_opencode.sh)
# Usage: scripts/check_integrations.sh
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
FAIL=0

step() { printf '\n=== %s ===\n' "$1"; }
ok()   { printf '  OK   %s\n' "$1"; }
ko()   { printf '  KO   %s\n' "$1" >&2; FAIL=1; }

# --- 1. Syntaxe bash --------------------------------------------------------
step "1/7 Syntaxe bash (scripts + hooks)"
while IFS= read -r -d '' f; do
  if bash -n "$f" 2>/dev/null; then
    ok "${f#"${REPO_ROOT}/"}"
  else
    ko "${f#"${REPO_ROOT}/"}"
  fi
done < <(find "${REPO_ROOT}/integrations" "${REPO_ROOT}/scripts" -name '*.sh' -type f -print0 | sort -z)

# --- 2. Qualité Python (ruff + mypy) ----------------------------------------
step "2/7 Qualité Python (ruff + mypy)"
RUFF="${REPO_ROOT}/.venv/bin/ruff"
MYPY="${REPO_ROOT}/.venv/bin/mypy"
if [[ -x "${RUFF}" && -x "${MYPY}" ]]; then
  if "${RUFF}" check "${REPO_ROOT}/src" "${REPO_ROOT}/tests"; then
    ok "ruff check src tests"
  else
    ko "ruff check src tests"
  fi
  if "${MYPY}" "${REPO_ROOT}/src/iacorrect"; then
    ok "mypy src/iacorrect"
  else
    ko "mypy src/iacorrect"
  fi
else
  echo "  SKIP .venv introuvable (uv sync pour l'installer)"
fi

# --- 3. Plugin OpenCode (TypeScript) ----------------------------------------
step "3/7 Plugin OpenCode (TypeScript)"
PLUGIN_TS="${REPO_ROOT}/integrations/opencode/.opencode/plugins/iacorrect.ts"
RUNNER_TS="${REPO_ROOT}/integrations/opencode/.opencode/lib/iacorrect-runner.ts"

if node --check "${PLUGIN_TS}" 2>/dev/null; then
  ok "iacorrect.ts (syntaxe)"
else
  ko "iacorrect.ts (syntaxe)"
fi
if node --check "${RUNNER_TS}" 2>/dev/null; then
  ok "iacorrect-runner.ts (syntaxe)"
else
  ko "iacorrect-runner.ts (syntaxe)"
fi

# Smoke fonctionnel : portée par défaut + erreurs actionnables (ENOENT, timeout).
# NB : le plugin ne peut pas être importé sans @opencode/plugin résolvable
# (import de valeur `Plugin.define`) — d'où --check syntaxique ici ; le test
# bout-en-bout a lieu au chargement réel par OpenCode.
unset IACORRECT_CONFIG IACORRECT_BIN IACORRECT_TIMEOUT_MS
if RUNNER_TS="${RUNNER_TS}" node --input-type=module -e '
  const mod = await import(process.env.RUNNER_TS);
  const assert = (cond, label) => { if (!cond) { console.error("  KO   smoke runner: " + label); process.exit(1); } };
  const fakeRoot = "/nonexistent-root-iacorrect-smoke";
  assert(
    JSON.stringify(mod.defaultScopeArgs(fakeRoot)) ===
      JSON.stringify(["--repo", fakeRoot, "--db", fakeRoot + "/.iacorrect/index.db"]),
    "portée par défaut (sans toml ni index)");
  process.env.IACORRECT_BIN = "/nonexistent-binary-smoke";
  const out1 = await mod.runIaCorrect("/tmp", ["stats"]);
  assert(out1.includes("binaire introuvable"), "message ENOENT actionnable");
  process.env.IACORRECT_BIN = "/bin/sleep";
  process.env.IACORRECT_TIMEOUT_MS = "300";
  const t0 = Date.now();
  const out2 = await mod.runIaCorrect("/tmp", ["5"]);
  assert(Date.now() - t0 < 5000, "timeout déclenché rapidement");
  assert(out2.includes("interrompue"), "message timeout");
  console.log("  OK   runner smoke (portée, ENOENT, timeout)");
'; then
  ok "runner smoke test"
else
  ko "runner smoke test"
fi

# --- 4. Plugin Antigravity (validation stricte) ------------------------------
step "4/7 Plugin Antigravity (validation stricte)"
if command -v agy >/dev/null 2>&1; then
  if agy plugin validate --strict "${REPO_ROOT}/integrations/antigravity/iacorrect" >/dev/null 2>&1; then
    ok "agy plugin validate --strict"
  else
    ko "agy plugin validate --strict"
    agy plugin validate --strict "${REPO_ROOT}/integrations/antigravity/iacorrect" 2>&1 | tail -3
  fi
else
  echo "  SKIP 'agy' introuvable"
fi

# --- 5. Dérive schema-map vs index réel --------------------------------------
step "5/7 Dérive schema-map vs index réel"
# Convention v3 (2026-12-21) : index nommé <répertoire>.db, repli index.db.
DB_NAME="$(basename "${REPO_ROOT}")"
DB_PATH="${REPO_ROOT}/.iacorrect/${DB_NAME}.db"
if [[ ! -f "${DB_PATH}" ]]; then
  DB_PATH="${REPO_ROOT}/.iacorrect/index.db"
fi
if [[ ! -f "${DB_PATH}" ]]; then
  echo "  SKIP index absent (${REPO_ROOT}/.iacorrect/*.db)"
else
  if python3 - "${DB_PATH}" "${REPO_ROOT}" <<'PYEOF'
import pathlib, re, sqlite3, sys

db_path = sys.argv[1]
repo_root = pathlib.Path(sys.argv[2])
docs = {
    "schema-map.md (OpenCode)": repo_root / "integrations/opencode/.opencode/skills/iacorrect/references/schema-map.md",
    "SKILL.md (Antigravity)": repo_root / "integrations/antigravity/iacorrect/skills/iacorrect-query/SKILL.md",
}
conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
try:
    live = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
finally:
    conn.close()
# Tables logiques = tout sauf l'interne moteur (FTS5, vec0).
live_logical = {t for t in live if not t.startswith(("fts_", "vec_", "sqlite_"))}
failed = False
for label, path in docs.items():
    text = path.read_text(encoding="utf-8")
    documented = set(re.findall(r"^\|\s*`([a-z_]+)`\s*\|", text, re.M))
    missing = documented - live_logical
    extra = live_logical - documented
    if missing or extra:
        failed = True
        if missing:
            print(f"  KO   {label} : documentées mais absentes de l'index : {sorted(missing)}")
        if extra:
            print(f"  KO   {label} : présentes dans l'index mais non documentées : {sorted(extra)}")
    else:
        print(f"  OK   {label} : {len(documented)} tables logiques synchronisées avec l'index")
sys.exit(1 if failed else 0)
PYEOF
  then
    ok "contrôle de dérive schema-map"
  else
    ko "contrôle de dérive schema-map"
  fi
fi

# --- 6. Spécification d'arguments partagée (P2-10) ----------------------------
step "6/7 Spécification d'arguments (tool-spec.json ↔ CLI ↔ docs ↔ plugin)"
if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  if "${REPO_ROOT}/.venv/bin/python" -m unittest discover -s "${REPO_ROOT}/tests" -p "test_tool_spec.py" >/dev/null 2>&1; then
    ok "tests/test_tool_spec.py (10 tests)"
  else
    ko "tests/test_tool_spec.py"
    "${REPO_ROOT}/.venv/bin/python" -m unittest discover -s "${REPO_ROOT}/tests" -p "test_tool_spec.py" 2>&1 | tail -8 >&2
  fi
else
  echo "  SKIP .venv absent (spec d'arguments non vérifiée)"
fi

# --- 7. E2E OpenCode headless (opt-in) ---------------------------------------
# Désactivé par défaut : une session LLM réelle (~1-2 min). Activation :
#   IACORRECT_E2E=1 ./scripts/check_integrations.sh
step "7/7 E2E OpenCode headless"
if [[ "${IACORRECT_E2E:-0}" == "1" ]]; then
  if "${REPO_ROOT}/scripts/e2e_opencode.sh"; then
    ok "e2e_opencode.sh"
  else
    ko "e2e_opencode.sh"
  fi
else
  echo "  SKIP désactivé par défaut (IACORRECT_E2E=1 pour activer — voir scripts/e2e_opencode.sh)"
fi

# --- Verdict -----------------------------------------------------------------
printf '\n'
if [[ "${FAIL}" -eq 0 ]]; then
  echo "=== Toutes les vérifications sont passées ==="
  exit 0
else
  echo "=== Une ou plusieurs vérifications ont échoué ===" >&2
  exit 1
fi