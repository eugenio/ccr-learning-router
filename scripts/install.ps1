<#
.SYNOPSIS
    Installs ccr-learning-router into %USERPROFILE%\.claude-code-router\learning
    on Windows. PowerShell 5.1+ or PowerShell 7+.

.DESCRIPTION
    Mirrors scripts/install.sh:
      - Creates the learning directory and models subdirectory
      - Installs the Node runtime dep (better-sqlite3) into router/
      - Creates a Python venv and installs numpy + scikit-learn
      - Initializes the SQLite database from schema.sql
      - Emits the env-var block to add to your $PROFILE
      - Writes a Windows-friendly retrain.ps1 alongside this script

    Designed to be idempotent: re-running upgrades deps without touching data.

.PARAMETER LearnDir
    Override the install location. Defaults to
    "$env:USERPROFILE\.claude-code-router\learning".

.PARAMETER Force
    Reinstall Node modules and recreate the Python venv even if they exist.

.PARAMETER SkipNode
    Skip Node dep installation (useful if you manage node_modules elsewhere).

.PARAMETER SkipPython
    Skip Python venv setup.

.EXAMPLE
    .\install.ps1
    .\install.ps1 -Force
    .\install.ps1 -LearnDir "D:\ccr-data"
#>

[CmdletBinding()]
param(
    [string]$LearnDir = (Join-Path $env:USERPROFILE ".claude-code-router\learning"),
    [switch]$Force,
    [switch]$SkipNode,
    [switch]$SkipPython
)

# Stop on any uncaught error -- installers should fail loudly, not partially.
$ErrorActionPreference = 'Stop'
$PSDefaultParameterValues['*:Encoding'] = 'utf8'

# --- Resolve paths ----------------------------------------------------------
# $PSScriptRoot is the directory of this script. Project root is one level up.
$Here = Resolve-Path (Join-Path $PSScriptRoot "..")
$Here = $Here.Path

$DbPath    = if ($env:CCR_LEARNING_DB)     { $env:CCR_LEARNING_DB }     else { Join-Path $LearnDir "db.sqlite" }
$ModelsDir = if ($env:CCR_LEARNING_MODELS) { $env:CCR_LEARNING_MODELS } else { Join-Path $LearnDir "models" }
$VenvDir   = Join-Path $LearnDir "venv"

# --- Helpers ----------------------------------------------------------------

function Write-Step($msg) {
    Write-Host ">> $msg" -ForegroundColor Cyan
}

function Write-Ok($msg) {
    Write-Host "   $msg" -ForegroundColor DarkGray
}

function Test-Command($name) {
    return [bool](Get-Command $name -ErrorAction SilentlyContinue)
}

function Require-Command($name, $hint) {
    if (-not (Test-Command $name)) {
        throw "$name not found on PATH. $hint"
    }
}

function Invoke-Checked {
    <#
    Invokes a native command and throws if its exit code is non-zero.
    PowerShell's $? is unreliable for native commands; explicit $LASTEXITCODE
    check is the correct pattern.
    #>
    param([scriptblock]$Block, [string]$What)
    & $Block
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed (exit code $LASTEXITCODE)"
    }
}

# --- 1. Directory layout ----------------------------------------------------

Write-Step "Creating directories under $LearnDir"
New-Item -ItemType Directory -Force -Path $LearnDir   | Out-Null
New-Item -ItemType Directory -Force -Path $ModelsDir  | Out-Null
Write-Ok "learn dir:   $LearnDir"
Write-Ok "models dir:  $ModelsDir"
Write-Ok "db path:     $DbPath"

# --- 2. Node dependencies ---------------------------------------------------

if (-not $SkipNode) {
    Require-Command "node" "Install Node.js 18+ from https://nodejs.org/"
    Require-Command "npm"  "npm should ship with Node.js -- reinstall Node."

    $RouterDir       = Join-Path $Here "router"
    $NodeModulesPath = Join-Path $RouterDir "node_modules"
    $PackageJsonPath = Join-Path $RouterDir "package.json"

    if ($Force -and (Test-Path $NodeModulesPath)) {
        Write-Step "Removing existing node_modules (Force)"
        Remove-Item -Recurse -Force $NodeModulesPath
    }

    if (-not (Test-Path $NodeModulesPath)) {
        Write-Step "Installing better-sqlite3 into router/"
        Push-Location $RouterDir
        try {
            if (-not (Test-Path $PackageJsonPath)) {
                Invoke-Checked { npm init -y | Out-Null } "npm init"
            }
            # better-sqlite3 ships prebuilt binaries for Win x64; this should
            # not trigger a node-gyp build on a vanilla install. If it does,
            # the user needs windows-build-tools or VS Build Tools.
            Invoke-Checked { npm install better-sqlite3 --save | Out-Null } "npm install"
            Write-Ok "better-sqlite3 installed"
        }
        finally {
            Pop-Location
        }
    }
    else {
        Write-Step "Node modules present -- skipping (use -Force to reinstall)"
    }
}
else {
    Write-Step "Skipping Node setup (-SkipNode)"
}

# --- 3. Python venv + deps --------------------------------------------------

if (-not $SkipPython) {
    # On Windows the launcher is `py`; the binary may be `python` or `python3`.
    $PyCmd = $null
    foreach ($candidate in @("py", "python", "python3")) {
        if (Test-Command $candidate) { $PyCmd = $candidate; break }
    }
    if (-not $PyCmd) {
        throw "Python 3 not found. Install from https://python.org/ and ensure 'py' or 'python' is on PATH."
    }

    # Detect a half-broken venv (dir exists but Scripts\python.exe missing)
    # and clean it up. This happens when a previous run failed mid-creation,
    # e.g. due to a stdlib-shadowing .py file in CWD on Python 3.13+.
    $VenvPython = Join-Path $VenvDir "Scripts\python.exe"
    if ((Test-Path $VenvDir) -and -not (Test-Path $VenvPython)) {
        Write-Step "Removing incomplete venv at $VenvDir"
        Remove-Item -Recurse -Force $VenvDir
    }

    if ($Force -and (Test-Path $VenvDir)) {
        Write-Step "Removing existing venv (Force)"
        Remove-Item -Recurse -Force $VenvDir
    }

    if (-not (Test-Path $VenvDir)) {
        Write-Step "Creating Python venv at $VenvDir"
        # CRITICAL: run `py -m venv` from a neutral directory. If CWD contains
        # a .py file named like a stdlib module (e.g. inspect.py, json.py),
        # Python 3.13+ will fail venv creation because its import chain now
        # reaches those modules. We've renamed our own offender (inspect.py
        # -> review.py) but defending here too is cheap insurance against
        # the user dropping a similarly-named script into scripts/.
        Push-Location $env:TEMP
        try {
            $venvArgs = if ($PyCmd -eq "py") { @("-3", "-m", "venv", $VenvDir) } else { @("-m", "venv", $VenvDir) }
            Invoke-Checked { & $PyCmd @venvArgs } "venv creation"
        }
        finally {
            Pop-Location
        }
    }

    if (-not (Test-Path $VenvPython)) {
        throw "venv python not found at $VenvPython -- venv creation appears to have failed."
    }

    Write-Step "Installing numpy + scikit-learn into venv"
    Invoke-Checked { & $VenvPython -m pip install --upgrade pip --quiet } "pip upgrade"
    Invoke-Checked { & $VenvPython -m pip install numpy scikit-learn --quiet } "pip install"
    Write-Ok "Python deps installed"
}
else {
    Write-Step "Skipping Python setup (-SkipPython)"
}

# --- 4. SQLite schema -------------------------------------------------------
# We avoid requiring a sqlite3.exe on PATH -- Node's better-sqlite3 (already
# installed) is the canonical client. We invoke it from a one-liner.

Write-Step "Initializing/upgrading SQLite schema at $DbPath"
$SchemaPath = Join-Path $Here "learner\schema.sql"
if (-not (Test-Path $SchemaPath)) {
    throw "schema.sql not found at $SchemaPath"
}

if (-not $SkipNode) {
    $RouterDir = Join-Path $Here "router"
    $ApplySchemaJs = Join-Path $RouterDir "apply-schema.js"
    if (-not (Test-Path $ApplySchemaJs)) {
        throw "apply-schema.js not found at $ApplySchemaJs"
    }
    # Run from $RouterDir so require('better-sqlite3') resolves via the
    # adjacent node_modules. Node's require() looks up __dirname (NOT CWD),
    # so the script's location matters more than Push-Location, but we set
    # both to be safe and to keep any relative paths sane.
    Push-Location $RouterDir
    try {
        Invoke-Checked { node $ApplySchemaJs $DbPath $SchemaPath } "schema apply"
        Write-Ok "schema applied"
    }
    finally {
        Pop-Location
    }
}
else {
    Write-Warning "Skipped Node setup -> cannot apply schema automatically. Apply manually with sqlite3.exe < $SchemaPath."
}

# --- 5. Write a sibling retrain.ps1 ----------------------------------------
# The repo ships retrain.sh for *nix; on Windows we generate a PS equivalent.

$RetrainPath = Join-Path $PSScriptRoot "retrain.ps1"
$retrainContent = @"
# Auto-generated by install.ps1. Wire to Task Scheduler for periodic retraining.
`$ErrorActionPreference = 'Stop'
`$Here = Resolve-Path (Join-Path `$PSScriptRoot "..")
`$VenvPython = if (`$env:CCR_LEARNING_VENV) {
    Join-Path `$env:CCR_LEARNING_VENV "Scripts\python.exe"
} else {
    Join-Path `$env:USERPROFILE ".claude-code-router\learning\venv\Scripts\python.exe"
}
if (-not (Test-Path `$VenvPython)) { throw "venv python not found at `$VenvPython" }

# Log to a rolling file so Task Scheduler runs leave a trail.
`$LogDir = Join-Path `$env:USERPROFILE ".claude-code-router\learning\logs"
New-Item -ItemType Directory -Force -Path `$LogDir | Out-Null
`$LogFile = Join-Path `$LogDir ("retrain-" + (Get-Date -Format 'yyyyMMdd') + ".log")
Start-Transcript -Path `$LogFile -Append | Out-Null

try {
    Write-Host "[retrain] `$(Get-Date -Format o) -- labeling outcomes"
    & `$VenvPython (Join-Path `$Here "learner\label_outcomes.py")

    Write-Host "[retrain] `$(Get-Date -Format o) -- training GBDT"
    & `$VenvPython (Join-Path `$Here "learner\train_gbdt.py")
    if (`$LASTEXITCODE -ne 0) { Write-Host "GBDT training skipped (insufficient data is normal early on)" }

    Write-Host "[retrain] `$(Get-Date -Format o) -- updating LinUCB"
    & `$VenvPython (Join-Path `$Here "learner\train_bandit.py")
    if (`$LASTEXITCODE -ne 0) { Write-Host "bandit update skipped" }

    Write-Host "[retrain] done"
}
finally {
    Stop-Transcript | Out-Null
}
"@

Write-Step "Writing retrain.ps1 alongside this installer"
$retrainContent | Set-Content -Path $RetrainPath -Encoding utf8
Write-Ok "wrote $RetrainPath"

# --- 6. Final instructions --------------------------------------------------

# Path to the custom router for the CCR config. Forward slashes so JSON is
# clean and works in both PowerShell display and CCR's path resolution.
$RouterJsPath = (Join-Path $Here "router\custom-router.js") -replace '\\', '/'
$LogDir       = (Join-Path $LearnDir "logs")
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$envBlock = @"

# --- ccr-learning-router environment ---
`$env:CCR_TIER             = '0'
`$env:CCR_LEARNING_DB      = '$DbPath'
`$env:CCR_LEARNING_MODELS  = '$ModelsDir'
`$env:CCR_LEARNING_VENV    = '$VenvDir'
# --- end ---
"@

$cronEntry = @"

# Register a scheduled task that runs every 6 hours (paste in elevated PowerShell):
`$action  = New-ScheduledTaskAction -Execute 'powershell.exe' ``
    -Argument '-NoProfile -ExecutionPolicy Bypass -File "$RetrainPath"'
# NOTE: -RepetitionDuration cannot be [TimeSpan]::MaxValue -- Task Scheduler's
# XML schema rejects the resulting P99999999D... duration. 9999 days (~27y)
# is the conventional workaround for "indefinite".
`$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) ``
    -RepetitionInterval (New-TimeSpan -Hours 6) ``
    -RepetitionDuration (New-TimeSpan -Days 9999)
Register-ScheduledTask -TaskName 'ccr-retrain' -Action `$action -Trigger `$trigger -Force
"@

Write-Host ""
Write-Host "[OK] Installed." -ForegroundColor Green
Write-Host ""
Write-Host "1. Add to your PowerShell `$PROFILE (run notepad `$PROFILE):"
Write-Host $envBlock -ForegroundColor Yellow
Write-Host ""
Write-Host "2. In `$env:USERPROFILE\.claude-code-router\config.json set:"
Write-Host "   `"CUSTOM_ROUTER_PATH`": `"$RouterJsPath`"" -ForegroundColor Yellow
Write-Host ""
Write-Host "3. Restart CCR:"
Write-Host "   ccr restart" -ForegroundColor Yellow
Write-Host ""
Write-Host "4. To wire up periodic retraining via Task Scheduler:"
Write-Host $cronEntry -ForegroundColor Yellow
Write-Host ""
Write-Host "Verify by running:"
Write-Host "   node `"$Here\tests\test_digest.js`"" -ForegroundColor DarkGray
Write-Host "   & `"$VenvDir\Scripts\python.exe`" `"$Here\tests\test_learner.py`"" -ForegroundColor DarkGray
