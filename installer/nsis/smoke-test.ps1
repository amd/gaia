# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# This smoke test writes to HKCU. Run it only on a disposable hosted runner.
param(
    [Parameter(Mandatory)][string]$PayloadDir,
    [Parameter(Mandatory)][string]$NativeBinary
)

$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'Use a fresh GitHub-hosted Windows runner for this install test.'
}

$work = Join-Path $env:RUNNER_TEMP ('shareable-' + [guid]::NewGuid().ToString('N'))
$dest = Join-Path $work 'GAIA terminal'
New-Item -ItemType Directory -Path $work | Out-Null

$version = & $NativeBinary --version
if ($LASTEXITCODE -or "$version" -notmatch '^gaiacpp (.+)$') { throw "Engine probe failed: $version" }
$stamp = $Matches[1]

$build = Join-Path $PSScriptRoot '..\scripts\build-gaia-installer.ps1'
$argsForBuild = @{
    TuiBinary = Join-Path $PayloadDir 'gaia-cli.exe'
    CoreDir = Join-Path $PayloadDir 'core'
    OutputDir = $work
    NativeBinary = $NativeBinary
    Version = '0.2.0-test'
}
& $build @argsForBuild
$setup = Join-Path $work 'gaia-setup-0.2.0-test.exe'

function Invoke-SetupTest {
    param([string]$File, [string]$Options)
    $proc = Start-Process -FilePath $File -ArgumentList $Options -PassThru -Wait -WindowStyle Hidden
    if ($proc.ExitCode) { throw "$File exited with $($proc.ExitCode)" }
}

function Test-TerminalPath {
    $entry = [Environment]::GetEnvironmentVariable('Path', 'User')
    return ($entry -split ';' -contains $dest)
}

$marker = Join-Path $dest '_internal\user-owned.txt'
$engine = Join-Path $dest 'gaiacpp.exe'
$env:GAIA_HOME = Join-Path $work 'empty-home'
$env:GAIA_CONFIG_DIR = $env:GAIA_HOME
$env:GAIA_GAIACPP_PATH = $null
$env:GAIA_GAIACPP_ASSETS_URL = ([uri](Join-Path $work 'offline')).AbsoluteUri
$homeSentinel = Join-Path $env:USERPROFILE '.gaia\agents\gaia\.installed'
$expected = (Get-FileHash -LiteralPath $NativeBinary -Algorithm SHA256).Hash
if (Test-Path -LiteralPath $homeSentinel) { throw 'The runner already has a Hub agent.' }
foreach ($action in @('install', 'upgrade')) {
    # NSIS reads /D= through end of line, including spaces in the path.
    Invoke-SetupTest $setup "/S /D=$dest"
    if (-not (Test-TerminalPath)) { throw "User PATH missing the terminal after $action" }
    foreach ($file in @('gaia.exe', 'gaia-cli.exe', '_internal', 'gaiacpp.exe', 'gaiacpp.install.json')) {
        if (-not (Test-Path -LiteralPath (Join-Path $dest $file))) { throw "$action missed $file" }
    }
    if ((Test-Path -LiteralPath $homeSentinel) -or (Test-Path -LiteralPath (Join-Path $dest 'gaia-agent.exe'))) {
        throw "Unexpected Hub install or Python launcher after $action"
    }
    $record = Get-Content -LiteralPath (Join-Path $dest 'gaiacpp.install.json') -Raw | ConvertFrom-Json
    if ($record.version -ne $stamp -or $record.sha256 -ne $expected -or
        (Get-FileHash -LiteralPath $engine -Algorithm SHA256).Hash -ne $expected) {
        throw "Native executable or install record mismatch after $action"
    }
    $tools = & (Join-Path $dest 'gaia.exe') chat --list-tools
    if ($LASTEXITCODE -or "$tools" -notmatch 'file_read') {
        throw "Frozen CLI did not find the installed engine after $action"
    }
    if ($action -eq 'install') {
        'preserve' | Set-Content -LiteralPath $marker
        'old build' | Set-Content -LiteralPath $engine
    }
}

Invoke-SetupTest (Join-Path $dest 'Uninstall.exe') "/S _?=$dest"
foreach ($file in @('gaia.exe', 'gaia-cli.exe', 'gaiacpp.exe', 'gaiacpp.install.json')) {
    if (Test-Path -LiteralPath (Join-Path $dest $file)) { throw "Uninstall left $file" }
}
if (Test-TerminalPath) { throw "Terminal still on user PATH after removal" }
if ((Get-Content -LiteralPath $marker) -ne 'preserve') { throw 'Lost the user file' }
