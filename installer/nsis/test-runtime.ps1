# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Exercise the exact install helper in a private folder without touching HKCU.
$ErrorActionPreference = 'Stop'
$work = Join-Path ([IO.Path]::GetTempPath()) ("gaia-test-" + [guid]::NewGuid().ToString("N"))
$runtime = Join-Path $PSScriptRoot 'gaia-runtime.ps1'
$dest = Join-Path $work 'terminal folder'
$old = Join-Path $work 'old'
$new = Join-Path $work 'new'
New-Item -ItemType Directory -Path $dest | Out-Null

function Assert-Content([string]$File, [string]$Value) {
    if ((Get-Content -LiteralPath (Join-Path $dest $File) -Raw).Trim() -ne $Value) {
        throw "Incorrect contents in $File"
    }
}

function Assert-Failure([scriptblock]$Attempt, [string]$Message) {
    try { & $Attempt } catch {
        if ("$_" -notmatch $Message) { throw }
        return
    }
    throw "Unexpected success, expected $Message"
}

foreach ($dir in @($old, $new)) {
    New-Item -ItemType Directory -Path (Join-Path $dir '_internal') | Out-Null
    $name = Split-Path -Leaf $dir
    foreach ($file in @('gaia-cli.exe', 'gaia.exe', '_internal\core.dll')) {
        Set-Content -LiteralPath (Join-Path $dir $file) -Value $name
    }
    $apps = @('gaiacpp')
    if ($dir -eq $old) {
        $apps += 'gaia-agent'
        Set-Content -LiteralPath (Join-Path $dir '_internal\retired.dll') -Value $name
    }
    foreach ($app in $apps) {
        $exe = Join-Path $dir "$app.exe"
        Set-Content -LiteralPath $exe -Value $name
        @{version = $name; sha256 = (Get-FileHash -LiteralPath $exe).Hash} |
            ConvertTo-Json | Set-Content -LiteralPath (Join-Path $dir "$app.install.json")
    }
}
# nsExec uses the 32-bit PowerShell host, where Get-FileHash may be
# unavailable. It must still reject changed bytes before copying anything.
& {
    function Get-FileHash { throw 'Get-FileHash not available in this host' }
    $candidate = Join-Path $old 'gaiacpp.exe'
    $valid = [IO.File]::ReadAllBytes($candidate)
    Add-Content -LiteralPath $candidate -Value 'corrupt'
    Assert-Failure { & $runtime -Source $old -Destination $dest } 'Invalid gaiacpp install record'
    if (Get-ChildItem -LiteralPath $dest -Force) { throw 'Wrote files from an invalid package' }
    [IO.File]::WriteAllBytes($candidate, $valid)
    & $runtime -Source $old -Destination $dest
}
$marker = Join-Path $dest '_internal\personal.txt'
Set-Content -LiteralPath $marker -Value 'unrelated'
$record = Join-Path $dest 'gaiacpp.install.json'
$oldHash = (Get-FileHash -LiteralPath $record).Hash
$lock = [IO.File]::Open((Join-Path $dest 'gaiacpp.exe'), 'Open', 'Read', 'None')
try {
    Assert-Failure { & $runtime -Source $new -Destination $dest } 'could not change'
    Assert-Failure { & $runtime -Uninstall -Destination $dest } 'could not change'
} finally {
    $lock.Dispose()
}
Assert-Content 'gaiacpp.exe' 'old'
Assert-Content 'gaia-cli.exe' 'old'
Assert-Content '_internal\core.dll' 'old'
if ((Get-FileHash -LiteralPath $record).Hash -ne $oldHash) { throw 'Replaced a locked engine record' }

$item = Get-Item -LiteralPath $record
$item.IsReadOnly = $true
try {
    Assert-Failure { & $runtime -Uninstall -Destination $dest } 'read-only'
    Assert-Content 'gaiacpp.exe' 'old'
} finally {
    $item.IsReadOnly = $false
}

$inventory = Join-Path $dest 'gaia-runtime-files.txt'
$files = Get-Content -LiteralPath $inventory
Add-Content -LiteralPath $inventory -Value '_internal\..\gaia.exe'
Assert-Failure { & $runtime -Uninstall -Destination $dest } 'Invalid runtime file name'
Set-Content -LiteralPath $inventory -Value $files -Encoding UTF8
$collision = Join-Path $new '_internal\personal.txt'
Set-Content -LiteralPath $collision -Value 'from package'
Assert-Failure { & $runtime -Source $new -Destination $dest } 'does not own'
Assert-Content '_internal\personal.txt' 'unrelated'
Assert-Content 'gaiacpp.exe' 'old'
Remove-Item -LiteralPath $collision
& $runtime -Source $new -Destination $dest
Assert-Content 'gaiacpp.exe' 'new'
Assert-Content '_internal\core.dll' 'new'
Assert-Content '_internal\personal.txt' 'unrelated'
foreach ($file in @('gaia-agent.exe', 'gaia-agent.install.json', '_internal\retired.dll')) {
    if (Test-Path -LiteralPath (Join-Path $dest $file)) { throw "Upgrade left $file" }
}
& $runtime -Uninstall -Destination $dest
Assert-Content '_internal\personal.txt' 'unrelated'
if (@(Get-ChildItem -LiteralPath $dest -File -Recurse -Force).Count -ne 1) { throw 'Files left behind' }
Set-Content -LiteralPath (Join-Path $dest 'gaia-tui.exe') -Value 'original'
Set-Content -LiteralPath (Join-Path $dest 'gaia-cli.exe') -Value 'original'
Assert-Failure { & $runtime -Source $new -Destination $dest } 'does not own'
Assert-Content 'gaia-cli.exe' 'original'
& $runtime -Source $new -Destination $dest -Legacy
Assert-Content 'gaia-cli.exe' 'new'
if (Test-Path -LiteralPath (Join-Path $dest 'gaia-tui.exe')) { throw 'Legacy terminal left behind' }
& $runtime -Uninstall -Destination $dest
Write-Host 'Verified clean install, locked upgrade and removal, changed payload and uninstall'
