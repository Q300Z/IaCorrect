# Equivalent PowerShell de scripts/install_git_hooks.sh (Windows).
# Installe les hooks post-commit et post-merge d'un depot Git pour
# reindexer IaCorrect automatiquement apres chaque commit / merge.
#
# Le corps du hook est en bash : Git for Windows execute les hooks avec son
# propre bash et le hook detecte .venv\Scripts\iacorrect.exe sous Windows.
#
# Usage : .\scripts\install_git_hooks.ps1 [[-RepoDir] <chemin>]

param(
    [string]$RepoDir = "."
)

$ErrorActionPreference = "Stop"

$GitHooks = Join-Path $RepoDir ".git\hooks"
if (-not (Test-Path $GitHooks)) {
    Write-Error "Erreur : $RepoDir n'est pas un depot Git (.git\hooks introuvable)."
    exit 1
}

$HookBody = @'
#!/usr/bin/env bash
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
'@

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
foreach ($Hook in @("post-commit", "post-merge")) {
    $Target = Join-Path $GitHooks $Hook
    # LF + UTF-8 sans BOM : les hooks bash sont sensibles au CRLF et au BOM.
    [System.IO.File]::WriteAllText($Target, $HookBody + "`n", $Utf8NoBom)
    Write-Host "Hook Git installe : $Target"
}