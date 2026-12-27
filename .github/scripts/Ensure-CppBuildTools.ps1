# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<#
.SYNOPSIS
    Make a working CMake and C++ compiler available to the rest of the job.

.DESCRIPTION
    Used by the STX self-hosted integration job in .github/workflows/build_cpp.yml.

    Every candidate toolchain -- one already on PATH, one cached from a previous
    run, one bundled with Visual Studio -- is functionally probed before it is
    accepted. A candidate that fails the probe is discarded and the next source is
    tried; if nothing works the tool is re-downloaded into a clean directory. If
    that also fails the script throws rather than leaving a broken tool on PATH.

.PARAMETER CMakeVersion
    Pinned CMake version downloaded when no usable CMake is found.

.PARAMETER W64DevkitVersion
    Pinned w64devkit (MinGW-w64) version downloaded when MSVC and g++ are absent.

.PARAMETER UseNinja
    Use Ninja instead of MinGW Makefiles when building with GNU compilers.
    Requires a working ninja on PATH.

.EXAMPLE
    .\.github\scripts\Ensure-CppBuildTools.ps1 -CMakeVersion 3.31.4 -W64DevkitVersion 2.5.0
#>

[CmdletBinding()]
param(
    [string]$CMakeVersion = '3.31.4',
    [string]$W64DevkitVersion = '2.5.0',
    [switch]$UseNinja
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

. (Join-Path $PSScriptRoot 'CppBuildTools.ps1')

$toolsRoot = Get-CppToolsRoot
Write-Host "C++ tools root: $toolsRoot"

# Resolved once: Join-Path throws on a null root, and this script must not die
# looking for Visual Studio on a machine that has none.
$vswhere = $null
if (-not [string]::IsNullOrWhiteSpace(${env:ProgramFiles(x86)})) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path -LiteralPath $vswhere)) { $vswhere = $null }
}

# ---------------------------------------------------------------------------
# CMake: PATH -> previous download -> Visual Studio -> fresh download
# ---------------------------------------------------------------------------
$cmakeBin = $null

# Select-Object -First 1: two cmake entries on PATH would otherwise make .Source
# an array and $candidate an unusable joined string.
$onPath = Get-Command cmake -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($onPath) {
    $candidate = Split-Path -Parent $onPath.Source
    Write-Host "Checking CMake already on PATH: $candidate"
    if (Test-CMakeInstallation -BinDir $candidate) {
        Write-Host "[OK] Using CMake from PATH"
        $cmakeBin = $candidate
    } else {
        Write-Host "::warning::CMake on PATH at $candidate is incomplete -- ignoring it"
    }
}

if (-not $cmakeBin) {
    $cached = Join-Path (Get-CMakeInstallDir -Version $CMakeVersion -ToolsRoot $toolsRoot) 'bin'
    Write-Host "Checking cached CMake: $cached"
    if (Test-CMakeInstallation -BinDir $cached) {
        Write-Host "[OK] Using cached CMake"
        $cmakeBin = $cached
    } else {
        Write-Host "Cached CMake is absent or incomplete -- it will be re-downloaded"
    }
}

if (-not $cmakeBin -and $vswhere) {
    $vsCmake = & $vswhere -latest `
        -requires Microsoft.VisualStudio.Component.VC.CMake.Project `
        -find "Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin" 2>$null
    if ($vsCmake) {
        $vsCmake = @($vsCmake)[0]
        Write-Host "Checking VS-bundled CMake: $vsCmake"
        if (Test-CMakeInstallation -BinDir $vsCmake) {
            Write-Host "[OK] Using VS-bundled CMake"
            $cmakeBin = $vsCmake
        } else {
            Write-Host "::warning::VS-bundled CMake at $vsCmake is incomplete -- ignoring it"
        }
    }
}

if (-not $cmakeBin) {
    $cmakeBin = Install-CMake -Version $CMakeVersion -ToolsRoot $toolsRoot
}

Add-PathEntry -Directory $cmakeBin
if ($UseNinja) {
    $ninja = Get-Command ninja -CommandType Application -ErrorAction Stop | Select-Object -First 1
    if (-not (Test-ToolInstallation -BinDir (Split-Path -Parent $ninja.Source) -ExecutableName $ninja.Name)) {
        throw "Ninja could not run at $($ninja.Source)"
    }
}

# ---------------------------------------------------------------------------
# C++ compiler: MSVC -> g++ on PATH -> previous download -> fresh download
# ---------------------------------------------------------------------------
$hasCompiler = $false
$compiler = 'gnu'

if ($vswhere) {
    $vsPath = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null
    if ($vsPath) {
        Write-Host "[OK] MSVC found at $(@($vsPath)[0])"
        $compiler = 'msvc'
        $hasCompiler = $true
    }
}

if (-not $hasCompiler) {
    $gxx = Get-Command g++ -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($gxx -and $UseNinja -and !(Test-W64DevkitInstallation -BinDir (Split-Path -Parent $gxx.Source) -UseNinja)) {
        throw "The C, C++ and resource compilers on PATH must run before configuring Ninja."
    }
    if ($gxx) {
        Write-Host "[OK] g++ found on PATH at $($gxx.Source)"
        $hasCompiler = $true
    }
}

if (-not $hasCompiler) {
    $cachedGxx = Join-Path (Get-W64DevkitInstallDir -ToolsRoot $toolsRoot) 'bin'
    Write-Host "Checking cached w64devkit: $cachedGxx"
    if (Test-W64DevkitInstallation -BinDir $cachedGxx -UseNinja:$UseNinja) {
        Write-Host "[OK] Using cached w64devkit"
        Add-PathEntry -Directory $cachedGxx
        $hasCompiler = $true
    } else {
        Write-Host "Cached w64devkit is absent or incomplete -- it will be re-downloaded"
        Add-PathEntry -Directory (Install-W64Devkit -Version $W64DevkitVersion -ToolsRoot $toolsRoot -UseNinja:$UseNinja)
        $hasCompiler = $true
    }
}

if (-not $hasCompiler) {
    throw "No C++ compiler is available: MSVC, g++ on PATH, and w64devkit all failed."
}

if ($UseNinja -and $env:GITHUB_OUTPUT) {
    [System.IO.File]::AppendAllText($env:GITHUB_OUTPUT, "compiler=$compiler" + [Environment]::NewLine)
}
Write-Host "Build tools ready"
