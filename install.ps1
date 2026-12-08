<#
.SYNOPSIS
  Install oh-my-antigravity plugins (workflow, memory, and runtime) on Windows.

.DESCRIPTION
  Installs the workflow, memory, and runtime plugins into %USERPROFILE%\.gemini\config\plugins,
  creates agy-reviewer.cmd and agy-eval.cmd wrappers in %USERPROFILE%\.local\bin,
  and patches installed hooks.json / mcp_config.json to invoke the resolved Python executable
  directly (avoiding POSIX sh and broken Microsoft Store python3 stubs).

.EXAMPLE
  .\install.ps1

.EXAMPLE
  .\install.ps1 -WithBrowserRelay -WithAutomations -Tz Asia/Shanghai
#>
[CmdletBinding()]
param(
    [switch]$WithBrowserRelay,
    [switch]$SkipRuntime,
    [switch]$WithAutomations,
    [switch]$ForceAutomations,
    [string]$Tz = $(if ($env:CRON_TZ) { $env:CRON_TZ } else { "Asia/Shanghai" }),
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$HomeDir = if ($env:USERPROFILE) { $env:USERPROFILE } else { [Environment]::GetFolderPath("UserProfile") }
$GeminiConfigDir = if ($env:GEMINI_CONFIG_DIR) { $env:GEMINI_CONFIG_DIR } else { Join-Path $HomeDir ".gemini\config" }
$PluginsDir = Join-Path $GeminiConfigDir "plugins"
$SidecarsDir = Join-Path $GeminiConfigDir "sidecars"
$LocalBinDir = Join-Path $HomeDir ".local\bin"

if ($Help) {
    Write-Host @"
Usage: .\install.ps1 [OPTIONS]

Install the oh-my-antigravity plugins (workflow, memory, and runtime) into:
  $PluginsDir

Options:
  -WithBrowserRelay   Also stage the unpacked Chrome Relay extension and register its
                      Native Messaging host (~/.gemini/omp-runtime/browser-relay/)
  -SkipRuntime        Skip building and installing the runtime plugin
  -WithAutomations    Also install scheduled automation templates (memory-consolidate,
                      skills-maintain) into $SidecarsDir
  -ForceAutomations   Overwrite existing sidecar.json files when used with -WithAutomations
  -Tz <IANA_TZ>       Timezone for scheduled automations (default: $Tz)
  -Help               Show this help message
"@
    exit 0
}

# Prepend common user tool directories to PATH for this session
$ExtraPaths = @(
    (Join-Path $HomeDir ".bun\bin"),
    (Join-Path $HomeDir ".cargo\bin"),
    $LocalBinDir
)
foreach ($p in $ExtraPaths) {
    if ((Test-Path $p) -and ($env:PATH -notlike "*$p*")) {
        $env:PATH = "$p;$env:PATH"
    }
}

$Utf8NoBom = [System.Text.UTF8Encoding]::new($false)

function Write-Utf8NoBom {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Content
    )
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($Path, $Content, $Utf8NoBom)
}

function Find-Python {
    $candidates = @()
    if ($env:PYTHON3_BIN) {
        $candidates += ,@($env:PYTHON3_BIN)
    }
    $candidates += ,@("python")
    $candidates += ,@("python3")
    $candidates += ,@("py", "-3")

    $probe = "import sys; assert sys.version_info >= (3, 9); print(sys.executable)"
    foreach ($cand in $candidates) {
        $exe = $cand[0]
        $prefixArgs = if ($cand.Count -gt 1) { $cand[1..($cand.Count - 1)] } else { @() }
        $cmdInfo = Get-Command $exe -ErrorAction SilentlyContinue
        if (-not $cmdInfo) {
            continue
        }
        try {
            $out = & $cmdInfo.Source @prefixArgs -c $probe 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                $resolved = ($out | Select-Object -First 1).Trim()
                if ($resolved -and (Test-Path $resolved)) {
                    return $resolved
                }
            }
        } catch {
            continue
        }
    }
    return $null
}

function Mirror-Directory {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination,
        [string[]]$ExcludeDirs = @(),
        [string[]]$ExcludeFiles = @()
    )
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    $rcArgs = @($Source, $Destination, "/MIR", "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS", "/NP")
    if ($ExcludeDirs.Count -gt 0) {
        $rcArgs += "/XD"
        $rcArgs += $ExcludeDirs
    }
    if ($ExcludeFiles.Count -gt 0) {
        $rcArgs += "/XF"
        $rcArgs += $ExcludeFiles
    }
    & robocopy @rcArgs | Out-Null
    # Robocopy exit codes 0..7 indicate success; >= 8 indicates failure.
    if ($LASTEXITCODE -ge 8) {
        throw "robocopy failed with exit code $LASTEXITCODE ($Source -> $Destination)"
    }
}

function Patch-HooksJson {
    param(
        [Parameter(Mandatory = $true)][string]$HooksPath,
        [Parameter(Mandatory = $true)][string]$PythonExe
    )
    if (-not (Test-Path $HooksPath)) {
        return
    }
    $pyForward = $PythonExe -replace '\\', '/'
    $pyCmd = if ($pyForward -match '\s') { "`"$pyForward`"" } else { $pyForward }
    $raw = [System.IO.File]::ReadAllText($HooksPath, $Utf8NoBom)
    $data = $raw | ConvertFrom-Json
    foreach ($groupProp in $data.PSObject.Properties) {
        $group = $groupProp.Value
        foreach ($eventProp in $group.PSObject.Properties) {
            foreach ($entry in $eventProp.Value) {
                if ($entry.PSObject.Properties["command"] -and ($entry.command -is [string])) {
                    if ($entry.command.StartsWith("python3 ")) {
                        $entry.command = $pyCmd + $entry.command.Substring(7)
                    }
                }
            }
        }
    }
    $updated = ($data | ConvertTo-Json -Depth 10) + "`n"
    Write-Utf8NoBom -Path $HooksPath -Content $updated
}

$PythonExe = Find-Python
if (-not $PythonExe) {
    Write-Error "Python 3.9+ not found in PATH. Install Python from https://www.python.org/downloads/ (or set `$env:PYTHON3_BIN) and retry."
    exit 1
}

$BunCmd = Get-Command bun -ErrorAction SilentlyContinue
$BunBin = if ($env:BUN_BIN) { $env:BUN_BIN } elseif ($BunCmd) { $BunCmd.Source } else { $null }
$CargoCmd = Get-Command cargo -ErrorAction SilentlyContinue
$CargoBin = if ($env:CARGO_BIN) { $env:CARGO_BIN } elseif ($CargoCmd) { $CargoCmd.Source } else { $null }

New-Item -ItemType Directory -Path $PluginsDir -Force | Out-Null
New-Item -ItemType Directory -Path $LocalBinDir -Force | Out-Null

Write-Host "Using Python: $PythonExe"
Write-Host "Installing workflow and memory plugins to $PluginsDir ..."

foreach ($plugin in @("workflow", "memory")) {
    $src = Join-Path $RepoDir "plugins\$plugin"
    $dst = Join-Path $PluginsDir $plugin
    Mirror-Directory -Source $src -Destination $dst `
        -ExcludeDirs @("__pycache__") `
        -ExcludeFiles @("*.pyc", ".DS_Store")
    Patch-HooksJson -HooksPath (Join-Path $dst "hooks.json") -PythonExe $PythonExe
}

# Patch memory mcp_config.json so Windows invokes Python directly instead of POSIX `sh -c`.
$MemoryServerPath = Join-Path $PluginsDir "memory\mcp\memory_server.py"
$MemoryMcpConfig = [ordered]@{
    mcpServers = [ordered]@{
        store = [ordered]@{
            command = $PythonExe
            args    = @($MemoryServerPath)
        }
    }
}
Write-Utf8NoBom `
    -Path (Join-Path $PluginsDir "memory\mcp_config.json") `
    -Content (($MemoryMcpConfig | ConvertTo-Json -Depth 5) + "`n")

# Create agy-reviewer.cmd wrapper in %USERPROFILE%\.local\bin
$ReviewerScript = Join-Path $PluginsDir "workflow\scripts\reviewer.py"
Write-Utf8NoBom `
    -Path (Join-Path $LocalBinDir "agy-reviewer.cmd") `
    -Content "@echo off`r`n`"$PythonExe`" `"$ReviewerScript`" %*`r`n"

$RuntimeInstalled = $false
if ($SkipRuntime) {
    Write-Host "Skipping runtime (-SkipRuntime)."
} elseif (-not $BunBin -or -not $CargoBin) {
    $bunDesc = if ($BunBin) { $BunBin } else { "missing" }
    $cargoDesc = if ($CargoBin) { $CargoBin } else { "missing" }
    Write-Warning "Skipping runtime build because bun ($bunDesc) or cargo ($cargoDesc) was not found."
} else {
    Write-Host "Building runtime plugin (native desktop addon + Chrome Relay extension) ..."
    $OmpSrc = Join-Path $RepoDir "plugins\runtime"
    Push-Location $OmpSrc
    try {
        & $BunBin install --offline *> $null
        if ($LASTEXITCODE -ne 0) {
            & $BunBin install
            if ($LASTEXITCODE -ne 0) { throw "bun install failed" }
        }
        & $CargoBin build --release --offline --manifest-path native/Cargo.toml *> $null
        if ($LASTEXITCODE -ne 0) {
            & $CargoBin build --release --manifest-path native/Cargo.toml
            if ($LASTEXITCODE -ne 0) { throw "cargo build --release failed" }
        }
        $NativeDll = Join-Path $OmpSrc "native\target\release\omp_desktop_natives.dll"
        if (-not (Test-Path $NativeDll)) {
            throw "Expected native desktop addon at $NativeDll"
        }
        Copy-Item -Path $NativeDll -Destination (Join-Path $OmpSrc "native\omp_desktop_natives.node") -Force
        & $BunBin scripts/build-relay-extension.ts
        if ($LASTEXITCODE -ne 0) { throw "build-relay-extension.ts failed" }
    } finally {
        Pop-Location
    }

    # Remove legacy omp-runtime plugin directory if present.
    $LegacyRuntimeDir = Join-Path $PluginsDir "omp-runtime"
    if (Test-Path $LegacyRuntimeDir) {
        Remove-Item -Path $LegacyRuntimeDir -Recurse -Force
    }

    $RuntimeDst = Join-Path $PluginsDir "runtime"
    Write-Host "Installing runtime plugin to $RuntimeDst ..."
    Mirror-Directory -Source $OmpSrc -Destination $RuntimeDst `
        -ExcludeDirs @(
            "__pycache__",
            (Join-Path $OmpSrc "node_modules"),
            (Join-Path $OmpSrc "test"),
            (Join-Path $OmpSrc "native\target"),
            (Join-Path $OmpSrc "native\src"),
            (Join-Path $OmpSrc "browser-relay-extension\src")
        ) `
        -ExcludeFiles @(
            "*.pyc",
            ".DS_Store",
            "Cargo.toml",
            "Cargo.lock",
            "build.rs"
        )

    Copy-Item -Path (Join-Path $RepoDir "THIRD-PARTY-NOTICES.md") -Destination (Join-Path $RuntimeDst "THIRD-PARTY-NOTICES.md") -Force
    Patch-HooksJson -HooksPath (Join-Path $RuntimeDst "hooks.json") -PythonExe $PythonExe

    $EvalScript = Join-Path $RuntimeDst "scripts\eval_cli.py"
    Write-Utf8NoBom `
        -Path (Join-Path $LocalBinDir "agy-eval.cmd") `
        -Content "@echo off`r`n`"$PythonExe`" `"$EvalScript`" %*`r`n"
    $LegacyLspCmd = Join-Path $LocalBinDir "agy-lsp.cmd"
    if (Test-Path $LegacyLspCmd) { Remove-Item $LegacyLspCmd -Force }

    Push-Location $RuntimeDst
    try {
        & $BunBin install --offline --production *> $null
        if ($LASTEXITCODE -ne 0) {
            & $BunBin install --production
            if ($LASTEXITCODE -ne 0) { throw "bun install --production failed" }
        }
    } finally {
        Pop-Location
    }
    $RuntimeInstalled = $true

    if ($WithBrowserRelay) {
        Write-Host "Registering Chrome Relay Native Messaging host ..."
        Push-Location $RuntimeDst
        try {
            & $BunBin -e @"
import os from "node:os";
import path from "node:path";
import { installBrowserRelay } from "./src/browser/relay/install.ts";
const stateDir = process.env.OMP_RUNTIME_STATE_DIR || path.join(os.homedir(), ".gemini", "omp-runtime");
const res = await installBrowserRelay({ stateDir, pluginRoot: process.cwd() });
console.log(res.instructions);
"@
            if ($LASTEXITCODE -ne 0) { throw "installBrowserRelay failed" }
        } finally {
            Pop-Location
        }
    }
}

# Ensure %USERPROFILE%\.local\bin is on the User PATH
$PathAdded = $false
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
$UserEntries = @()
if ($UserPath) {
    $UserEntries = $UserPath -split ';' | Where-Object { $_ -and $_.Trim() -ne "" }
}
$AlreadyOnPath = $false
foreach ($entry in $UserEntries) {
    if ($entry.TrimEnd('\') -ieq $LocalBinDir.TrimEnd('\')) {
        $AlreadyOnPath = $true
        break
    }
}
if (-not $AlreadyOnPath) {
    $NewUserPath = if ($UserPath) { "$UserPath;$LocalBinDir" } else { $LocalBinDir }
    [Environment]::SetEnvironmentVariable("Path", $NewUserPath, "User")
    $PathAdded = $true
}

if ($WithAutomations) {
    Write-Host "Installing scheduled automation templates to $SidecarsDir (TZ=$Tz) ..."
    $HomeForward = $HomeDir -replace '\\', '/'
    $PyForward = $PythonExe -replace '\\', '/'
    foreach ($id in @("memory-consolidate", "skills-maintain")) {
        $targetDir = Join-Path $SidecarsDir $id
        $targetFile = Join-Path $targetDir "sidecar.json"
        if ((Test-Path $targetFile) -and (-not $ForceAutomations)) {
            Write-Host "  [skip] $targetFile already exists (pass -ForceAutomations to overwrite)"
            continue
        }
        $srcTemplate = Join-Path $RepoDir "automations\$id.sidecar.json"
        $text = [System.IO.File]::ReadAllText($srcTemplate, $Utf8NoBom)
        $text = $text.Replace("__HOME__", $HomeForward).Replace("__PYTHON3__", $PyForward).Replace("__TZ__", $Tz)
        Write-Utf8NoBom -Path $targetFile -Content $text
        Write-Host "  [ok]   $targetFile"
    }
    Write-Host ""
    Write-Host "Reminder: Open Antigravity's Automations dashboard to review permissions and enable"
    Write-Host "          'Memory Consolidate' and 'Skills Maintain'."
}

Write-Host ""
Write-Host "Done! Installed plugins:"
Write-Host "  - $PluginsDir\workflow (CLI: $LocalBinDir\agy-reviewer.cmd)"
Write-Host "  - $PluginsDir\memory"
if ($RuntimeInstalled) {
    Write-Host "  - $PluginsDir\runtime (CLI: $LocalBinDir\agy-eval.cmd)"
}
Write-Host ""
Write-Host "Notes:"
Write-Host "  - Plugins load automatically in Antigravity on the next turn."
if ($PathAdded) {
    Write-Host "  - Added $LocalBinDir to your User PATH. Restart your terminal / Antigravity to pick it up."
}
Write-Host "  - To customize the Codex reviewer model/effort/binary, set REVIEWER_MODEL / REVIEWER_EFFORT / CODEX_BIN."
if ($RuntimeInstalled -and (-not $WithBrowserRelay)) {
    Write-Host "  - To set up the Chrome Relay extension for real-Chrome browser automation, run:"
    Write-Host "      .\install.ps1 -WithBrowserRelay"
}
