param(
    [switch]$AntigravityOnly,
    [switch]$OpenCodeOnly,
    [string]$Target = "",
    [switch]$Help
)

$ErrorActionPreference = "Stop"

if ($Help) {
    Write-Host @"
Usage: scripts\setup_integrations.ps1 [options]

Configure IaCorrect pour Antigravity CLI et OpenCode sous Windows.

Options:
  -AntigravityOnly    Installe uniquement le plugin Antigravity CLI
  -OpenCodeOnly       Installe uniquement le plugin OpenCode
  -Target <chemin>    Installe OpenCode localement dans <chemin>\.opencode
                      (par défaut : installation globale dans %USERPROFILE%\.config\opencode)
  -Help               Affiche cette aide
"@
    exit 0
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$InstallAntigravity = -not $OpenCodeOnly
$InstallOpenCode = -not $AntigravityOnly

Write-Host "=== IaCorrect — Configuration des intégrations (Windows) ==="

# 1. Installer le CLI globalement via uv tool
if (Get-Command uv -ErrorAction SilentlyContinue) {
    Write-Host "[1/3] Installation globale de iacorrect via uv tool..."
    uv tool install --editable $RepoRoot
} elseif (Test-Path (Join-Path $RepoRoot ".venv\Scripts\iacorrect.exe")) {
    Write-Host "[1/3] Environnement Python local détecté."
} else {
    Write-Warning "'uv' introuvable. Installez uv (https://docs.astral.sh/uv/) puis relancez ce script."
}

# 2. Antigravity CLI
if ($InstallAntigravity) {
    Write-Host "[2/3] Configuration d'Antigravity CLI..."
    $PluginDir = Join-Path $RepoRoot "integrations\antigravity\iacorrect"
    if (Get-Command agy -ErrorAction SilentlyContinue) {
        agy plugin validate --strict $PluginDir
        agy plugin install $PluginDir
        Write-Host "Plugin Antigravity installé."
    } else {
        Write-Host "Commande 'agy' introuvable : installation Antigravity ignorée."
        Write-Host "Pour l'installer plus tard : agy plugin install $PluginDir"
    }
}

# 3. OpenCode
if ($InstallOpenCode) {
    Write-Host "[3/3] Configuration d'OpenCode..."
    if ($Target) {
        $DestDir = Join-Path $Target ".opencode"
    } else {
        $DestDir = Join-Path $env:USERPROFILE ".config\opencode"
    }

    New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    # NB : -Force inclut les fichiers cachés dans le wildcard \* (équivalent de
    # cp -r .opencode/. côté bash) — aucun fichier caché n'existe actuellement
    # dans .opencode/, mais la parité est garantie pour l'avenir.
    Copy-Item -Path (Join-Path $RepoRoot "integrations\opencode\.opencode\*") -Destination $DestDir -Recurse -Force
    Copy-Item -Path (Join-Path $RepoRoot "integrations\opencode\package.json") -Destination $DestDir -Force

    # Nettoyage des vestiges V1 : OpenCode V2 ne charge plus le dossier tools/
    $LegacyTool = Join-Path $DestDir "tools\iacorrect.ts"
    if (Test-Path $LegacyTool) {
        Remove-Item $LegacyTool -Force
        Write-Host "Vestige V1 supprimé : tools\iacorrect.ts (les outils sont désormais dans le plugin)."
    }

    Push-Location $DestDir
    try {
        if (Get-Command bun -ErrorAction SilentlyContinue) {
            bun install
        } elseif (Get-Command npm -ErrorAction SilentlyContinue) {
            npm install
        } else {
            Write-Warning "Ni 'bun' ni 'npm' n'est disponible. Lancez 'bun install' dans $DestDir."
        }
    } finally {
        Pop-Location
    }
    Write-Host "Plugin OpenCode installé dans $DestDir."
}

Write-Host "=== Terminé ==="
