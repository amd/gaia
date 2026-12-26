# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# One phase of one Windows installer journey:
#
#   pwsh installer/headless/windows-journey.ps1 -Step <download|install|upgrade|launch|health|setup|preflight|quit|uninstall|leftovers>
#
# It installs and uninstalls GAIA for the current user: HKCU, the user PATH,
# fonts, shortcuts and %LOCALAPPDATA%\Programs. It refuses to run anywhere but a
# GitHub-hosted CI runner. Run it from
# .github/workflows/test_installers_headless.yml, never on a machine you use.
#
# Inputs (environment):
#   KIND          win-setup | agent-ui-exe | win-setup-upgrade | install-ps1
#   COMPONENTS    (win-setup) ui | tui | ui,tui
#   WORK          a fresh directory under $env:RUNNER_TEMP
#   RELEASE_JSON  resolve_release.py's output for the release under test
#   RELEASE_MIRROR (pull requests) this run's verified copies of the release's
#                 files (release_mirror.py), used instead of downloading them
#   SETUP_JOURNEY 1 when the row runs the setup phase: the app starts against
#                 a fake Lemonade with nothing downloaded
#
# Paths and registry ids are the ones installer/tui/nsis/smoke-test.ps1 asserts.

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('download', 'install', 'upgrade', 'launch', 'health', 'setup', 'preflight', 'quit', 'uninstall', 'leftovers')]
    [string]$Step
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repo = (Resolve-Path "$here\..\..").Path
$journey = Join-Path $here 'journey.py'

function Fail([string]$Message) { throw "$($env:ROW) ${Step}: $Message" }

# ── Safety: CI runners only, and only inside a sandbox under RUNNER_TEMP ────
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:CI -ne 'true') {
    throw 'refusing to run outside GitHub Actions: this installs and removes GAIA for the current user.'
}
if (-not $env:RUNNER_TEMP -or -not (Test-Path $env:RUNNER_TEMP)) { throw 'RUNNER_TEMP is not set.' }
$work = $env:WORK
if (-not $work) { throw 'WORK is required.' }
$work = [System.IO.Path]::GetFullPath($work)
$runnerTemp = [System.IO.Path]::GetFullPath($env:RUNNER_TEMP)
if (-not $work.StartsWith($runnerTemp + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "WORK ($work) must be inside RUNNER_TEMP ($runnerTemp)."
}
foreach ($d in 'dl', 'logs', 'home') { New-Item -ItemType Directory -Force -Path "$work\$d" | Out-Null }
$logs = "$work\logs"

$rel = Get-Content $env:RELEASE_JSON -Raw | ConvertFrom-Json
$version = $rel.version
# gaia-cli stamps the tag itself: `gaia-cli version` -> "gaia v0.25.1-rc2 (...)".
$tuiVersion = $rel.tui_version
$pep440 = $rel.pep440

# The install-script row runs with a sandbox profile; every other row is the
# installers' own per-user locations on this throwaway runner.
if ($env:KIND -eq 'install-ps1') {
    $userHome = "$work\home"
} else {
    $userHome = $env:USERPROFILE
}
$gaiaHome = "$userHome\.gaia"

# Setups since #5204 install the terminal under gaia-tui ids; earlier releases,
# which the journeys may be testing, used the "Terminal Hub" ones. The release
# under test is whichever layout its setup recorded; before an install and
# after an uninstall there is none, so those steps check both.
$tuiLayouts = @(
    @{ Dir = "$env:LOCALAPPDATA\Programs\gaia-tui"
       Arp = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\gaia-tui'
       Key = 'HKCU:\Software\GAIA\gaia-tui' },
    @{ Dir = "$env:LOCALAPPDATA\Programs\GAIA Terminal Hub"
       Arp = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\GAIATerminalHub'
       Key = 'HKCU:\Software\GAIA\TerminalHub' }
)
$recorded = @($tuiLayouts | Where-Object { Test-Path $_.Key })
if ($recorded.Count -gt 1) { throw 'the terminal is recorded under both the gaia-tui and the legacy ids' }
$tuiLayout = if ($recorded.Count -eq 1) { $recorded[0] } else { $tuiLayouts[0] }
$tuiDir    = $tuiLayout.Dir
$tuiArp    = $tuiLayout.Arp
$tuiDirs   = @($tuiLayouts | ForEach-Object { $_.Dir })
$uiGuid    = '071ff68a-44b8-5d94-b099-f93e99d1c3f3'
$uiKey     = "HKCU:\Software\$uiGuid"
$uiArp     = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$uiGuid"
$uiDefault = "$env:LOCALAPPDATA\Programs\gaia-ui"
# The desktop app was gaia-desktop before; the published release a PR tests, and
# an install it upgrades, still use that name and folder.
$uiLegacyDefault = "$env:LOCALAPPDATA\Programs\gaia-desktop"
$uiExeNames = @('gaia-ui.exe', 'gaia-desktop.exe')
$desktop   = [Environment]::GetFolderPath('Desktop')
$startMenu = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs"
$runKey    = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$fragment  = "$env:LOCALAPPDATA\Microsoft\Windows Terminal\Fragments\GAIA\gaia.json"

function Asset-Name([string]$Id, [switch]$Previous) {
    $map = if ($Previous) { $rel.prev_assets } else { $rel.assets }
    $name = $map.$Id
    if (-not $name) { Fail "the release carries no $Id" }
    return $name
}
function Asset-Url([string]$Name, [switch]$Previous) {
    $urls = if ($Previous) { $rel.prev_urls } else { $rel.urls }
    return $urls.$Name
}
$releasesPage = 'https://github.com/amd/gaia/releases'
if ($env:RELEASE_MIRROR) {
    $env:GAIA_RELEASES_URL = ([uri]$env:RELEASE_MIRROR).AbsoluteUri
    # Where the installed release candidate's own setup gets its agent.
    if (Test-Path "$env:RELEASE_MIRROR\download\$($rel.tag)\gaia-agent-release.json") {
        $env:GAIA_RC_FLAGSHIP_URL = "$env:GAIA_RELEASES_URL/download/$($rel.tag)"
    }
}
function Fetch([string]$Url, [string]$Dest) {
    if ($env:RELEASE_MIRROR) {
        $copy = Join-Path $env:RELEASE_MIRROR $Url.Replace("$releasesPage/", '')
        if (Test-Path $copy) {
            Write-Host "using this run's copy of $Url"
            Copy-Item -LiteralPath $copy -Destination $Dest
            return
        }
    }
    Write-Host "GET $Url"
    & curl.exe -fL --retry 3 --retry-delay 5 --connect-timeout 30 -sS -o $Dest $Url
    if ($LASTEXITCODE -ne 0) { Fail "download failed (curl exit $LASTEXITCODE): $Url" }
    if ((Get-Item $Dest).Length -eq 0) { Fail "downloaded nothing from $Url" }
    Write-Host "$Dest $((Get-Item $Dest).Length) bytes"
}

function Invoke-Installer([string]$Exe, [string[]]$Arguments) {
    $p = Start-Process -FilePath $Exe -ArgumentList $Arguments -PassThru -Wait
    Write-Host "$(Split-Path $Exe -Leaf) $($Arguments -join ' ') -> exit $($p.ExitCode)"
    return $p.ExitCode
}

# An NSIS uninstaller re-runs itself from %TEMP% and returns at once; wait for
# the thing it removes rather than a fixed sleep.
function Wait-Gone([string]$Path, [int]$Seconds = 120) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Test-Path $Path) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
    if (Test-Path $Path) { Fail "$Path was still there $Seconds s after the uninstaller ran" }
}

function Ui-Dir {
    if (-not (Test-Path $uiKey)) { return $null }
    return (Get-ItemProperty -Path $uiKey -Name InstallLocation -ErrorAction SilentlyContinue).InstallLocation
}

# The installed app's executable under either name, or $null.
function Ui-Exe([string]$Dir) {
    foreach ($n in $uiExeNames) { if ($Dir -and (Test-Path "$Dir\$n")) { return "$Dir\$n" } }
    return $null
}

# A setup that ships gaia-ui.exe must have removed gaia-desktop.exe.
function Assert-NoLegacyUiExe([string]$Dir) {
    if ((Test-Path "$Dir\gaia-ui.exe") -and (Test-Path "$Dir\gaia-desktop.exe")) { Fail "the setup left the old gaia-desktop.exe in $Dir" }
}

# The `gaia` the app runs: the one it ships, or, for a release from before it
# shipped one (the upgrade row's first install), the venv it built.
function Backend-Gaia {
    $dir = Ui-Dir
    if ($dir -and (Test-Path "$dir\resources\core\gaia.exe")) { return "$dir\resources\core\gaia.exe" }
    return "$gaiaHome\venv\Scripts\gaia.exe"
}

# The frozen Python core, the only GAIA on the box that can reach its own FLM
# refusal: the TUI preflight refuses a model Lemonade hides before any backend
# is asked. install.ps1 puts it in bin; the terminal setup ships it beside
# gaia-cli; the desktop app carries it under resources\core.
function Core-Gaia {
    foreach ($p in "$gaiaHome\bin\gaia.exe", "$tuiDir\gaia.exe", "$gaiaHome\venv\Scripts\gaia.exe") {
        if ($p -and (Test-Path $p)) { return $p }
    }
    $dir = Ui-Dir
    if ($dir -and (Test-Path "$dir\resources\core\gaia.exe")) { return "$dir\resources\core\gaia.exe" }
    return ''
}

function Wants([string]$Component) {
    switch ($env:KIND) {
        'win-setup' { return ($env:COMPONENTS -split ',') -contains $Component }
        'agent-ui-exe' { return $Component -eq 'ui' }
        'win-setup-upgrade' { return $Component -eq 'ui' }
        'install-ps1' { return $Component -eq 'tui' }
    }
    return $false
}

# Resolved now, so a phase that puts GAIA's venv first on PATH still runs the
# runner's Python for the helpers.
$python = (Get-Command python -ErrorAction Stop).Source

# The PATH a terminal opened after the install gets: the setup writes the user
# PATH in the registry, which this already-running shell never re-reads.
function Use-NewTerminalPath {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:PATH = "$machine;$user;" + (Split-Path $python)
}

# The Terminal UI the row installed. A setup from before the binary became
# gaia-cli (the release a PR tests) has gaia-tui.exe there instead.
function Tui-Exe {
    if ($env:KIND -eq 'install-ps1') { return "$gaiaHome\bin\gaia-cli.exe" }
    if (-not (Test-Path "$tuiDir\gaia-cli.exe") -and (Test-Path "$tuiDir\gaia-tui.exe")) { return "$tuiDir\gaia-tui.exe" }
    return "$tuiDir\gaia-cli.exe"
}

# A release stamps gaia-cli in two spellings today: the raw binaries say the
# tag (v0.25.1-rc2), the setup's copy the package version (0.25.1-rc.2).
# Either names this release.
function Check-TuiVersion([string[]]$Expected) {
    $out = & (Tui-Exe) version 2>&1 | Out-String
    Write-Host "gaia-cli version -> $out"
    if ($LASTEXITCODE -ne 0) { Fail "gaia-cli version exited $LASTEXITCODE" }
    $want = @($Expected | Where-Object { $_ })
    if ($want.Count -and -not ($want | Where-Object { $out -match [regex]::Escape($_) })) {
        Fail "gaia-cli reports '$out', expected $($want -join ' or ')"
    }
}

# ── The Agent UI ──────────────────────────────────────────────────────────────
function Start-AgentUi {
    $dir = Ui-Dir
    $exe = Ui-Exe $dir
    if (-not $exe) { Fail "no installed gaia-ui.exe to launch (InstallLocation: '$dir')" }
    # These rows install a published release; one before #5629 runs gaia init
    # (several GB of models) on first launch. Later apps ignore the variable.
    $env:GAIA_SKIP_GAIA_INIT = '1'
    if ($env:SETUP_JOURNEY -eq '1') { $env:LEMONADE_BASE_URL = Start-Fake -Catalog -PidFile 'app-fake.pid' }
    $p = Start-Process -FilePath $exe -WindowStyle Hidden -PassThru
    Set-Content -Path "$work\app.pid" -Value $p.Id
    Start-Sleep -Seconds 10
    if ($p.HasExited) { Get-Content "$gaiaHome\electron-main.log" -Tail 50 -ErrorAction SilentlyContinue; Fail "the app exited within 10s of launch (exit $($p.ExitCode))" }
    if (-not (Test-Path "$gaiaHome\electron-main.log")) { Fail "the app is running but wrote no $gaiaHome\electron-main.log" }
    Write-Host "launched pid $($p.Id)"
}

# A release from before the app shipped its backend installs it from PyPI on
# first launch, so the bound is generous; the threshold file flags it slowing.
function Wait-AgentUiHealth {
    $pid0 = [int](Get-Content "$work\app.pid")
    $deadline = (Get-Date).AddMinutes(25)
    $port = $null; $ok = $false
    while ((Get-Date) -lt $deadline) {
        if (-not (Get-Process -Id $pid0 -ErrorAction SilentlyContinue)) {
            Get-Content "$gaiaHome\electron-main.log" -Tail 80 -ErrorAction SilentlyContinue
            Fail 'the app exited before its backend answered'
        }
        $m = Select-String -Path "$gaiaHome\electron-main.log" -Pattern 'ui-port[ =]+(\d+)' -ErrorAction SilentlyContinue | Select-Object -Last 1
        if ($m) {
            $port = $m.Matches[0].Groups[1].Value
            try {
                $h = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 5
                if ($h.service -eq 'gaia-agent-ui') { $ok = $true; break }
            } catch { }
        }
        Start-Sleep -Seconds 3
    }
    if (-not $ok) {
        Get-Content "$gaiaHome\electron-main.log" -Tail 80 -ErrorAction SilentlyContinue
        Fail 'the backend did not answer /api/health within 25 min'
    }
    Write-Host "GET /api/health on $port -> ok (service gaia-agent-ui)"
    $got = & (Backend-Gaia) --version 2>&1 | Out-String
    Write-Host "backend gaia --version -> $got"
    if ($got -notmatch [regex]::Escape($pep440)) { Fail "the backend the app runs is '$got', expected $pep440" }
}

# First-run setup through the installed app's own UI, which has been talking to
# the fake since it launched.
function Setup-Journey {
    $m = Select-String -Path "$gaiaHome\electron-main.log" -Pattern 'ui-port[ =]+(\d+)' -ErrorAction SilentlyContinue | Select-Object -Last 1
    if (-not $m) { Fail "no backend port in $gaiaHome\electron-main.log" }
    $env:GAIA_E2E_BASE_URL = "http://127.0.0.1:$($m.Matches[0].Groups[1].Value)"
    $env:GAIA_E2E_SCREENS = "$logs\setup-screens"
    $env:PLAYWRIGHT_BROWSERS_PATH = "$work\playwright-browsers"
    Push-Location "$repo\src\gaia\apps\webui"
    try {
        # Dependabot writes the Agent UI lockfile with npm 11; pin npm 11 explicitly so lockfile installs match.
        & npx -y npm@11 ci --ignore-scripts
        if ($LASTEXITCODE -ne 0) { Fail 'npm ci failed in the web UI' }
        & npx playwright install chromium
        if ($LASTEXITCODE -ne 0) { Fail 'Playwright could not install Chromium' }
        & npx playwright test -c e2e/playwright.config.ts --project=en
        if ($LASTEXITCODE -ne 0) { Fail 'setup did not finish through the installed app; its Playwright report is above' }
    } finally {
        Pop-Location
        Stop-Process -Id ([int](Get-Content "$work\app-fake.pid")) -Force -ErrorAction SilentlyContinue
    }
}

function Stop-AgentUi {
    # backend-pids\<app pid>.pid per app; backend.pid from older apps.
    $records = @(Get-Item "$gaiaHome\backend.pid" -ErrorAction SilentlyContinue) + @(Get-ChildItem "$gaiaHome\backend-pids\*.pid" -ErrorAction SilentlyContinue)
    foreach ($record in $records) {
        $backendPid = Get-Content $record.FullName -ErrorAction SilentlyContinue
        if ($backendPid) { & taskkill.exe /T /F /PID $backendPid 2>&1 | Out-Null }
    }
    foreach ($n in $uiExeNames) { & taskkill.exe /T /F /IM $n 2>&1 | Out-Null }
    Get-Process | Where-Object { $_.Path -and $_.Path -like "$gaiaHome\venv\*" } | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 3
}

# The daemon the backend started outlives the app by design, and keeps the
# agent sidecar it supervises running, so stop it the way a user would.
function Stop-Daemon {
    $gaia = Backend-Gaia
    if (-not (Test-Path $gaia)) { Write-Host "no ${gaia}: no backend was installed, so no daemon"; return }
    & $gaia daemon stop
    if ($LASTEXITCODE -ne 0) { Fail "``gaia daemon stop`` exited $LASTEXITCODE" }
}

# A venv daemon's Python is the base interpreter, not a path under ~\.gaia.
function Daemon-Processes {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match '-m gaia\.daemon' }
}

# ── The TUI checks ────────────────────────────────────────────────────────────
# -PidFile: the app's fake (from launch) and the one-shot's run side by side,
# and each must be stopped by its own id.
function Start-Fake([switch]$Catalog, [string]$PidFile = 'fake.pid') {
    Remove-Item "$work\fake.port" -ErrorAction SilentlyContinue
    $fakeArgs = @("$here\fake_model_server.py", '--port-file', "$work\fake.port", '--log', "$logs\fake-requests.jsonl")
    # --catalog: nothing downloaded. Otherwise the flagship profile's models
    # (INIT_PROFILES in src/gaia/installer/init_command.py) and the larger
    # default a big machine picks, as downloaded.
    if ($Catalog) { $fakeArgs += '--catalog' }
    else { $fakeArgs += @('--model', 'Gemma-4-E4B-it-GGUF', '--model', 'user.embeddinggemma-300m-GGUF', '--model', 'Qwen4-35B-A3B-GGUF') }
    $p = Start-Process -FilePath $python -ArgumentList $fakeArgs `
        -PassThru -RedirectStandardOutput "$logs\fake-server.out" -RedirectStandardError "$logs\fake-server.err"
    Set-Content -Path "$work\$PidFile" -Value $p.Id
    for ($i = 0; $i -lt 150 -and -not (Test-Path "$work\fake.port"); $i++) { Start-Sleep -Milliseconds 200 }
    if (-not (Test-Path "$work\fake.port")) { Get-Content "$logs\fake-server.err"; Fail 'the fake model server did not start' }
    return "http://127.0.0.1:$((Get-Content "$work\fake.port").Trim())/api/v1"
}

function One-Shot {
    Use-NewTerminalPath
    $url = Start-Fake
    $env:LEMONADE_BASE_URL = $url
    try {
        & $python $journey bounded --seconds 600 --stdout "$logs\oneshot.out" --stderr "$logs\oneshot.err" -- `
            (Tui-Exe) chat --agent gaia --query 'Reply with a short greeting.' --timeout 8m
        $rc = $LASTEXITCODE
    } finally {
        Remove-Item Env:\LEMONADE_BASE_URL -ErrorAction SilentlyContinue
        Stop-Process -Id ([int](Get-Content "$work\fake.pid")) -Force -ErrorAction SilentlyContinue
    }
    Write-Host '--- stdout ---'; Get-Content "$logs\oneshot.out" -ErrorAction SilentlyContinue
    Write-Host '--- stderr (tail) ---'; Get-Content "$logs\oneshot.err" -Tail 60 -ErrorAction SilentlyContinue
    Write-Host '--- endpoints the agent called ---'
    if (Test-Path "$logs\fake-requests.jsonl") {
        Get-Content "$logs\fake-requests.jsonl" | ForEach-Object { $_ | ConvertFrom-Json } |
            Group-Object { "$($_.method) $(($_.path -split '\?')[0]) $($_.status)" } | ForEach-Object { "$($_.Count) $($_.Name)" }
    } else { Write-Host '(no requests reached the fake server)' }
    if ($rc -ne 0) { Fail "the one-shot turn exited $rc" }
    if (-not (Select-String -Path "$logs\oneshot.out" -Pattern 'fake model server' -Quiet)) { Fail 'the one-shot exited 0 but did not print the model''s answer' }
}

# An FLM backend Lemonade reports as not installed must make init's model pull
# fail, naming the FLM backend -- never a success, and never a silent timeout.
# The TUI cannot show this: its preflight refuses a model Lemonade hides, which
# is the right refusal for a chat but never exercises the backend.
function InitFlmUnavailable {
    Use-NewTerminalPath
    $core = Core-Gaia
    if (-not $core) { Fail 'no frozen gaia core to run init with' }
    $env:FAKE_LEMONADE_NPU = '1'
    $env:FAKE_LEMONADE_FLM_STATE = 'installable'
    $url = Start-Fake -Catalog
    $env:LEMONADE_BASE_URL = $url
    $before = 0
    if (Test-Path "$logs\fake-requests.jsonl") { $before = @(Get-Content "$logs\fake-requests.jsonl").Count }
    $savedProfile = $env:USERPROFILE; $savedHome = $env:HOME
    $initHome = "$work\init-home"
    New-Item -ItemType Directory -Force -Path $initHome | Out-Null
    $env:USERPROFILE = $initHome; $env:HOME = $initHome
    try {
        & $python $journey bounded --seconds 300 --stdout "$logs\flm.out" --stderr "$logs\flm.err" -- `
            $core init --profile npu --yes --skip-webui-build --skip-pip-extras
        $rc = $LASTEXITCODE
    } finally {
        $env:USERPROFILE = $savedProfile; $env:HOME = $savedHome
        Remove-Item Env:\LEMONADE_BASE_URL -ErrorAction SilentlyContinue
        Remove-Item Env:\FAKE_LEMONADE_NPU -ErrorAction SilentlyContinue
        Remove-Item Env:\FAKE_LEMONADE_FLM_STATE -ErrorAction SilentlyContinue
        Stop-Process -Id ([int](Get-Content "$work\fake.pid")) -Force -ErrorAction SilentlyContinue
    }
    Write-Host '--- stdout ---'; Get-Content "$logs\flm.out" -ErrorAction SilentlyContinue
    Write-Host '--- stderr (tail) ---'; Get-Content "$logs\flm.err" -Tail 60 -ErrorAction SilentlyContinue
    if ($rc -eq 0) { Fail 'with an installable FLM backend, init exited 0' }
    # The fixture release says "FLM backend" (Lemonade's 400); the newer core
    # refuses before pulling with "FastFlowLM ... isn't ready". Match the
    # refusal itself: a bare FastFlowLM mention can come from a progress or
    # runtime line, and must not pass a timed-out or otherwise failed init.
    $refusedFastFlow = Select-String -Path "$logs\flm.out", "$logs\flm.err" `
        -Pattern "FastFlowLM.*isn't ready|isn't ready.*FastFlowLM" -Quiet -ErrorAction SilentlyContinue
    $refusedLegacy = Select-String -Path "$logs\flm.out", "$logs\flm.err" `
        -Pattern 'FLM backend' -Quiet -ErrorAction SilentlyContinue
    if (-not $refusedFastFlow -and -not $refusedLegacy) {
        Fail "the refusal does not say the FastFlowLM backend isn't ready"
    }
    # When the refusal is Lemonade's own 400, it must be a refused pull: that,
    # and not a preflight, is what the fake was set up to produce.
    $pulls = @(Get-Content "$logs\fake-requests.jsonl" -ErrorAction SilentlyContinue |
        Select-Object -Skip $before | ForEach-Object { $_ | ConvertFrom-Json } |
        Where-Object { $_.path -eq '/api/v1/pull' })
    if ($pulls -and -not ($pulls | Where-Object { $_.status -eq 400 })) {
        Write-Host ($pulls | Format-Table | Out-String)
        Fail 'the fake did not answer the FLM pull with a 400'
    }
    if (-not $pulls -and -not $refusedFastFlow) {
        Fail 'the FLM refusal came from neither Lemonade pull nor GAIA FastFlowLM message'
    }
}

# First-run setup would install GAIA's own Lemonade, so "no Lemonade" here is
# one that does not answer: LEMONADE_BASE_URL on a closed port. The
# one-shot must refuse quickly and say how to fix it -- not hang, not exit 0.
function Preflight-NoLemonade {
    # A running daemon's sidecar keeps the Lemonade it started with, so the
    # closed port below would never reach it.
    Stop-Daemon
    Use-NewTerminalPath
    $env:LEMONADE_BASE_URL = 'http://127.0.0.1:9/api/v1'
    try {
        & $python $journey bounded --seconds 120 --stdout "$logs\preflight.out" --stderr "$logs\preflight.err" --elapsed-file "$work\preflight.elapsed" -- `
            (Tui-Exe) chat --agent gaia --query 'hello' --timeout 2m
        $rc = $LASTEXITCODE
    } finally {
        Remove-Item Env:\LEMONADE_BASE_URL -ErrorAction SilentlyContinue
    }
    Write-Host '--- stderr ---'; Get-Content "$logs\preflight.err" -ErrorAction SilentlyContinue
    if ($rc -eq 124) { Fail 'with Lemonade not answering, the one-shot was still running after 120s; it should refuse in seconds' }
    if ($rc -eq 0) { Fail 'with Lemonade not answering, the one-shot exited 0' }
    $err = Get-Content "$logs\preflight.err" -Raw
    if ($err -notmatch 'is not ready') { Fail 'the refusal does not say what is not ready' }
    if ($err -notmatch '(?i)lemonade') { Fail 'the refusal does not name Lemonade' }
    if ($err -notmatch 'Nothing was sent') { Fail 'the refusal does not say the query was not sent' }
    Write-Host "refused in $((Get-Content "$work\preflight.elapsed").Trim())s with exit $rc"
}

# ── Uninstall helpers ─────────────────────────────────────────────────────────
function Uninstall-Tui {
    if (-not (Test-Path "$tuiDir\Uninstall.exe")) { return }
    $rc = Invoke-Installer "$tuiDir\Uninstall.exe" @('/S')
    if ($rc -ne 0) { Fail "the terminal's uninstaller exited $rc" }
    Wait-Gone $tuiDir
}
function Uninstall-Ui {
    if (-not (Test-Path $uiArp)) { return }
    $exe = Ui-Exe (Ui-Dir)
    $quiet = (Get-ItemProperty -Path $uiArp -Name QuietUninstallString).QuietUninstallString
    Write-Host "desktop app quiet uninstall: $quiet"
    $u = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', $quiet -PassThru -Wait
    if ($u.ExitCode -ne 0) { Fail "the desktop app's uninstaller exited $($u.ExitCode)" }
    Wait-Gone $uiArp
    if ($exe) { Wait-Gone $exe }
}

function Setup-Name { return Asset-Name 'win-setup' }

# The installer the previous stable release offered Windows users: its one
# setup when it had one, else the desktop app's own setup.
function Previous-Installer {
    if (-not $rel.prev_tag) { Fail 'there is no previous stable release to upgrade from' }
    if ($rel.prev_assets.'win-setup') { return @{ Id = 'win-setup'; Name = $rel.prev_assets.'win-setup' } }
    if ($rel.prev_assets.'agent-ui-exe') { return @{ Id = 'agent-ui-exe'; Name = $rel.prev_assets.'agent-ui-exe' } }
    Fail "$($rel.prev_tag) carries no Windows installer"
}

# ── Phases ────────────────────────────────────────────────────────────────────
switch ($Step) {
    'download' {
        switch ($env:KIND) {
            'win-setup' { $n = Setup-Name; Fetch (Asset-Url $n) "$work\dl\$n" }
            'agent-ui-exe' { $n = Asset-Name 'agent-ui-exe'; Fetch (Asset-Url $n) "$work\dl\$n" }
            'win-setup-upgrade' {
                $prev = Previous-Installer
                Fetch (Asset-Url $prev.Name -Previous) "$work\dl\$($prev.Name)"
                $n = Setup-Name; Fetch (Asset-Url $n) "$work\dl\$n"
            }
            default { Fail "no download for $($env:KIND)" }
        }
    }

    'install' {
        if ($env:KIND -ne 'install-ps1') {
            if (($tuiDirs | Where-Object { Test-Path $_ }) -or (Test-Path $uiKey) -or (Test-Path $gaiaHome)) { Fail 'GAIA is already on this runner: it is not clean' }
        }
        switch ($env:KIND) {
            'win-setup' {
                $rc = Invoke-Installer "$work\dl\$(Setup-Name)" @('/S', "/COMPONENTS=$($env:COMPONENTS)")
                if ($rc -ne 0) { Fail "setup exited $rc" }
            }
            'agent-ui-exe' {
                $rc = Invoke-Installer "$work\dl\$(Asset-Name 'agent-ui-exe')" @('/S')
                if ($rc -ne 0) { Fail "the desktop app's setup exited $rc" }
            }
            'win-setup-upgrade' {
                # The state an upgrading user is in: the previous release
                # installed AND used once, so its backend venv exists.
                $prev = Previous-Installer
                $args0 = if ($prev.Id -eq 'win-setup') { @('/S', '/COMPONENTS=ui') } else { @('/S') }
                $rc = Invoke-Installer "$work\dl\$($prev.Name)" $args0
                if ($rc -ne 0) { Fail "the $($rel.prev_tag) installer exited $rc" }
                $script:pep440 = $rel.prev_pep440
                Start-AgentUi
                Wait-AgentUiHealth
                Stop-AgentUi
                $marker = "$gaiaHome\headless-upgrade-marker"
                Set-Content -Path $marker -Value ([guid]::NewGuid().ToString())
                Copy-Item $marker "$work\marker.expected"
                Write-Host "$($rel.prev_tag) installed, launched once, marker written"
            }
            'install-ps1' {
                if (Test-Path $gaiaHome) { Fail "$gaiaHome exists before install: the sandbox is not fresh" }
                $script = "$repo\installer\scripts\install.ps1"
                if (Select-String -Path $script -Pattern 'GAIA_RELEASE_TAG' -Quiet) {
                    $env:GAIA_RELEASE_TAG = $rel.tag
                } else {
                    Write-Host "::notice::install.ps1 on this ref does not read GAIA_RELEASE_TAG (#5509 not merged): it installs the newest published release, not $($rel.tag)."
                }
                # The documented `irm ... | iex`, in Windows PowerShell, with the
                # profile pointed at the sandbox.
                $env:USERPROFILE = $userHome
                $env:HOME = $userHome
                & powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Get-Content -Raw '$script' | Invoke-Expression"
                if ($LASTEXITCODE -ne 0) { Fail "install.ps1 failed (exit $LASTEXITCODE)" }
                foreach ($f in "$gaiaHome\bin\_internal", "$gaiaHome\bin\gaia.exe", "$gaiaHome\bin\gaia-mcp.exe", "$gaiaHome\bin\gaia-cli.exe", "$gaiaHome\bin\gaia-agent.exe") {
                    if (-not (Test-Path $f)) { Fail "install.ps1 finished but $f is not there" }
                }
                # The venv's python.exe must not reach the user's PATH.
                $regPath = (Get-ItemProperty -Path 'HKCU:\Environment' -Name Path).Path
                $entries = @($regPath -split ';' | ForEach-Object { [Environment]::ExpandEnvironmentVariables($_).TrimEnd('\') })
                if (Test-Path "$gaiaHome\venv") { Fail "install.ps1 built $gaiaHome\venv; it installs the frozen gaia" }
                if ($entries -contains "$gaiaHome\venv\Scripts") { Fail "install.ps1 put $gaiaHome\venv\Scripts on the user PATH" }
                if ($entries -notcontains "$gaiaHome\bin") { Fail "install.ps1 did not put $gaiaHome\bin on the user PATH" }
            }
        }
        if (Wants 'tui') {
            if ($env:KIND -ne 'install-ps1') {
                # Read after the setup ran: it is what recorded the layout.
                $recorded = @($tuiLayouts | Where-Object { Test-Path $_.Key })
                if ($recorded.Count -ne 1) { Fail "the setup recorded the terminal under $($recorded.Count) sets of ids, expected 1" }
                $tuiDir = $recorded[0].Dir
                Write-Host "the release under test installed the terminal to $tuiDir"
                foreach ($f in (Tui-Exe), "$tuiDir\gaia-agent.exe", "$tuiDir\Uninstall.exe") {
                    if (-not (Test-Path $f)) { Fail "$f did not land" }
                }
                # Only a setup that ships gaia-cli can be held to having removed gaia-tui.
                if ((Test-Path "$tuiDir\gaia-cli.exe") -and (Test-Path "$tuiDir\gaia-tui.exe")) { Fail "the setup left the old gaia-tui.exe in $tuiDir" }
                $regPath = (Get-ItemProperty -Path 'HKCU:\Environment' -Name Path).Path
                if ($regPath -notlike "*$tuiDir*") { Fail "the terminal's folder was not added to the user PATH" }
            }
        } else {
            foreach ($d in $tuiDirs) { if (Test-Path $d) { Fail "$d exists though the terminal was not chosen" } }
        }
        if (Wants 'ui') {
            $dir = Ui-Dir
            if (-not (Ui-Exe $dir)) { Fail "the desktop app is not installed (InstallLocation: '$dir')" }
            Assert-NoLegacyUiExe $dir
        } elseif (Test-Path $uiKey) { Fail 'the desktop app was installed though it was not chosen' }
    }

    'upgrade' {
        if ($env:KIND -ne 'win-setup-upgrade') { Fail "no upgrade for $($env:KIND)" }
        # Plain /S keeps what is installed: the desktop app, upgraded in place.
        $rc = Invoke-Installer "$work\dl\$(Setup-Name)" @('/S')
        if ($rc -ne 0) { Fail "the upgrade setup exited $rc" }
        $shown = (Get-ItemProperty -Path $uiArp -Name DisplayVersion).DisplayVersion
        Write-Host "Installed apps now shows the desktop app at $shown"
        if ($shown -ne $version) { Fail "after the upgrade the desktop app is $shown, expected $version" }
        Assert-NoLegacyUiExe (Ui-Dir)
        if ((Get-Content "$gaiaHome\headless-upgrade-marker" -Raw) -ne (Get-Content "$work\marker.expected" -Raw)) {
            Fail 'the upgrade lost or changed ~\.gaia\headless-upgrade-marker'
        }
        Write-Host 'marker survived the upgrade'
    }

    'launch' {
        if (Wants 'ui') { Start-AgentUi }
        if (Wants 'tui') {
            if ($env:KIND -eq 'install-ps1') { Check-TuiVersion @() } else { Check-TuiVersion @($tuiVersion, $version) }
            if ($env:KIND -eq 'install-ps1') {
                # The copy on PATH, which is what `gaia` in a new terminal runs.
                & "$gaiaHome\bin\gaia.exe" --version
                if ($LASTEXITCODE -ne 0) { Fail "$gaiaHome\bin\gaia.exe --version exited $LASTEXITCODE" }
                if (Select-String -Path "$repo\installer\scripts\install.ps1" -Pattern 'GAIA_RELEASE_TAG' -Quiet) {
                    Check-TuiVersion @($tuiVersion, $version)
                    $got = & "$gaiaHome\bin\gaia.exe" --version 2>&1 | Out-String
                    if ($got -notmatch [regex]::Escape($pep440)) { Fail "install.ps1 was asked for $($rel.tag) but installed $got" }
                }
            }
        }
    }

    'health' {
        if (Wants 'ui') {
            Wait-AgentUiHealth
            if ($env:KIND -eq 'win-setup-upgrade' -and
                (Get-Content "$gaiaHome\headless-upgrade-marker" -Raw) -ne (Get-Content "$work\marker.expected" -Raw)) {
                Fail 'the upgraded app lost or changed ~\.gaia\headless-upgrade-marker on first launch'
            }
        }
        if (Wants 'tui') {
            # One-Shot takes the PATH a new terminal would, which is where
            # install.ps1 put GAIA too.
            if ($env:KIND -eq 'install-ps1') { $env:USERPROFILE = $userHome; $env:HOME = $userHome }
            One-Shot
            InitFlmUnavailable
        }
    }

    'setup' { Setup-Journey }

    'preflight' {
        if ($env:KIND -eq 'install-ps1') { $env:USERPROFILE = $userHome; $env:HOME = $userHome }
        Preflight-NoLemonade
    }

    # Closing the window only hides the app to the tray, and the tray's Quit
    # needs a click, so the app and its backend are stopped as a process tree.
    'quit' {
        Stop-AgentUi
        Stop-Daemon
        $left = Get-Process -ErrorAction SilentlyContinue | Where-Object {
            $_.ProcessName -in @('gaia-ui', 'gaia-desktop') -or ($_.Path -and ($_.Path -like "$gaiaHome\venv\*" -or $_.Path -like "*\resources\core\*"))
        }
        if ($left) { Fail "still running after the app was stopped: $(($left | ForEach-Object { "$($_.Id) $($_.Path)" }) -join '; ')" }
    }

    'uninstall' {
        if ($env:KIND -eq 'install-ps1') {
            $env:USERPROFILE = $userHome; $env:HOME = $userHome
            # Who holds files in the venv when the uninstall starts: a file a
            # running process has loaded cannot be deleted on Windows.
            $holders = Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like "$gaiaHome\*" -or $_.CommandLine -like "*$gaiaHome*" }
            Write-Host '--- processes using the GAIA home before uninstall ---'
            $holders | ForEach-Object { "  $($_.ProcessId) $($_.CommandLine)" }
            # Through ~\.gaia\bin, as `gaia` on PATH runs it: purge must cope with
            # its own launcher sitting in a folder it deletes.
            & "$gaiaHome\bin\gaia.exe" uninstall --purge --yes
            $rc = $LASTEXITCODE
            if ($rc -ne 0) {
                Write-Host '--- and after it ---'
                Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like "$gaiaHome\*" } | ForEach-Object { "  $($_.ProcessId) $($_.CommandLine)" }
                Fail "gaia uninstall --purge exited $rc"
            }
            # The venv and bin are deleted by helpers that wait for gaia.exe to exit.
            $venvDeadline = (Get-Date).AddSeconds(120)
            while (((Test-Path "$gaiaHome\venv") -or (Test-Path "$gaiaHome\bin")) -and (Get-Date) -lt $venvDeadline) { Start-Sleep -Seconds 1 }
            foreach ($deferred in "$gaiaHome\venv", "$gaiaHome\bin") {
                if (Test-Path $deferred) {
                    Get-ChildItem "$env:TEMP\gaia-uninstall-*-*.log" -ErrorAction SilentlyContinue | ForEach-Object {
                        Write-Host "--- $($_.FullName) ---"; Get-Content $_.FullName
                    }
                    Fail "$deferred was still there 120 s after gaia uninstall exited"
                }
            }
        } else {
            Uninstall-Tui
            Uninstall-Ui
        }
    }

    'leftovers' {
        $problems = @()
        if ($env:KIND -eq 'install-ps1') {
            foreach ($p in "$gaiaHome\venv", "$gaiaHome\bin") { if (Test-Path $p) { $problems += "left behind: $p" } }
            $regPath = (Get-ItemProperty -Path 'HKCU:\Environment' -Name Path -ErrorAction SilentlyContinue).Path
            if ($regPath -like "*$gaiaHome*") { $problems += 'the user PATH still names the sandbox .gaia' }
        } else {
            foreach ($p in @($tuiLayouts | ForEach-Object { $_.Dir; $_.Arp; $_.Key }) + @($uiArp, $uiDefault, $uiLegacyDefault, "$desktop\GAIA.lnk", "$desktop\GAIA Terminal UI.lnk",
                           "$startMenu\GAIA.lnk", "$startMenu\GAIA\GAIA Terminal UI.lnk", $fragment)) {
                if (Test-Path $p) { $problems += "left behind: $p" }
            }
            $regPath = (Get-ItemProperty -Path 'HKCU:\Environment' -Name Path -ErrorAction SilentlyContinue).Path
            foreach ($d in $tuiDirs) { if ($regPath -like "*$d*") { $problems += "the terminal's folder $d is still on the user PATH" } }
            if (Get-ItemProperty -Path $runKey -Name 'GAIA' -ErrorAction SilentlyContinue) { $problems += 'the desktop app still starts at sign-in (Run key GAIA)' }
            if (Test-Path $uiKey) { Write-Host "::warning::$uiKey survived the uninstall" }
        }
        $running = Get-Process -ErrorAction SilentlyContinue | Where-Object {
            $_.ProcessName -in @('gaia-ui', 'gaia-desktop', 'gaia-cli', 'gaia-tui', 'gaia-agent') -or ($_.Path -and $_.Path -like "$gaiaHome\venv\*")
        }
        foreach ($r in $running) { $problems += "still running: $($r.ProcessName) ($($r.Path))" }
        foreach ($d in Daemon-Processes) { $problems += "still running: the daemon, pid $($d.ProcessId) ($($d.CommandLine))" }
        # Kept on purpose: user data in ~\.gaia, and any system Lemonade Server
        # (only `gaia uninstall --purge-lemonade` removes that).
        Write-Host '--- kept by design ---'
        if (Test-Path $gaiaHome) { Get-ChildItem $gaiaHome -Force | Select-Object -First 30 | ForEach-Object { "  ~\.gaia\$($_.Name)" } }
        Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
            Where-Object { $_.DisplayName -like '*Lemonade*' } | ForEach-Object { "  $($_.DisplayName) $($_.DisplayVersion)" }
        if ($problems) { $problems | ForEach-Object { Write-Host "::error::$_" }; Fail "$($problems.Count) leftover(s)" }
        Write-Host 'nothing left behind'
    }
}
