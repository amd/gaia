# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# NSIS extracts a complete payload into its private plugin directory. Replace
# the previous file set together so a locked program cannot get a new record.
[CmdletBinding(DefaultParameterSetName = 'install')]
param(
    [Parameter(Mandatory)][string]$Destination,
    [Parameter(Mandatory, ParameterSetName = 'install')][string]$Source,
    [Parameter(ParameterSetName = 'install')][switch]$Legacy,
    [Parameter(Mandatory, ParameterSetName = 'remove')][switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$root = (Get-Item -LiteralPath $Destination).FullName.TrimEnd('\')
$inventory = 'gaia-runtime-files.txt'
$record = Join-Path $root $inventory
$programs = @('gaia-cli.exe', 'gaia-tui.exe', 'gaia.exe', 'gaiacpp.exe', 'gaiacpp.install.json',
              'gaia-agent.exe', 'gaia-agent.install.json')

# NSIS starts 32-bit Windows PowerShell, often with a module path inherited
# from PowerShell 7. Verify the payload without relying on the Get-FileHash
# module being discoverable or reading the entire executable into memory.
function Get-RuntimeDigest([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    try {
        $hash = [Security.Cryptography.SHA256]::Create()
        try {
            return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '')
        } finally {
            $hash.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
}

# A damaged list must never turn into deletion outside this private runtime.
# Refuse redirections in the destination, including directory junctions.
function Assert-RuntimePath([string]$Name) {
    if (($Name -notin $programs -and -not $Name.StartsWith('_internal\')) -or
        $Name -match '[:/*?"<>|]' -or $Name -match '(^|\\)(\.{1,2}|[^\\]*[. ]|)(\\|$)') {
        throw "Invalid runtime file name: $Name"
    }
    $path = $root
    foreach ($part in $Name.Split('\')) {
        $path = Join-Path $path $part
        if ((Test-Path -LiteralPath $path) -and
            ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Unexpected link in runtime path: $path"
        }
    }
}

$previous = @()
if (Test-Path -LiteralPath $record -PathType Leaf) {
    $previous = @(Get-Content -LiteralPath $record -Encoding UTF8)
    if ('gaiacpp.exe' -notin $previous) { throw 'Invalid GAIA file list. Reinstall GAIA.' }
} elseif ($Uninstall) {
    throw 'GAIA file list missing. Reinstall GAIA before uninstalling.'
}
$next = @()
if (-not $Uninstall) {
    $Source = (Get-Item -LiteralPath $Source).FullName.TrimEnd('\')
    $next = @(Get-ChildItem -LiteralPath $Source -Force -Recurse -File |
        ForEach-Object { $_.FullName.Substring($Source.Length + 1) })
    foreach ($file in @('gaia-cli.exe', 'gaia.exe', 'gaiacpp.exe', 'gaiacpp.install.json')) {
        if ($file -notin $next) { throw "Incomplete GAIA package: $file is missing" }
    }
    if (-not ($next -like '_internal\*')) { throw 'Empty frozen core' }
    foreach ($app in @('gaiacpp', 'gaia-agent')) {
        if ("$app.exe" -in $next -or "$app.install.json" -in $next) {
            $info = Get-Content -LiteralPath (Join-Path $Source "$app.install.json") -Raw | ConvertFrom-Json
            if (-not $info.version -or
                $info.sha256 -ne (Get-RuntimeDigest (Join-Path $Source "$app.exe"))) {
                throw "Invalid $app install record"
            }
        }
    }
}

# Ownership comes from the previous installer, never from the incoming list.
# A recognized pre-inventory install shipped only a terminal here.
if ($Legacy -and -not $previous.Count) { $previous = @('gaia-cli.exe', 'gaia-tui.exe') }
$affected = @(($previous + $next) | Sort-Object -Unique)
foreach ($file in $affected) { Assert-RuntimePath $file }
$incoming = $next
if (-not $Uninstall -and -not $previous.Count) {
    $incoming += @('Uninstall.exe', 'gaia.ico', 'gaia-path.ps1')
}
foreach ($file in $incoming) {
    if ($file -notin $previous -and (Test-Path -LiteralPath (Join-Path $root $file))) {
        throw "GAIA does not own $root\$file. Choose another installation directory."
    }
}

# Move everything that will change out of the way first. Keep the backup
# on the same volume. An in-use file aborts before new bytes are installed.
$backup = Join-Path $root ('.gaia-backup-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $backup | Out-Null
$moved = @{}
$added = [Collections.Generic.List[string]]::new()
try {
    foreach ($file in ($affected + $inventory)) {
        $path = Join-Path $root $file
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            $attrs = [IO.File]::GetAttributes($path)
            if ($attrs -band ([IO.FileAttributes]::ReadOnly -bor [IO.FileAttributes]::ReparsePoint)) {
                throw "Cannot replace a read-only file or link at $path"
            }
            $slot = Join-Path $backup "$($moved.Count)"
            [IO.File]::Move($path, $slot)
            $moved[$path] = $slot
        }
    }
    foreach ($file in $next) {
        $path = Join-Path $root $file
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path)) | Out-Null
        $pending = Join-Path $backup 'pending'
        [IO.File]::Copy((Join-Path $Source $file), $pending)
        [IO.File]::Move($pending, $path)
        $added.Add($path)
    }
    if (-not $Uninstall) {
        $added.Add($record)
        [IO.File]::WriteAllLines($record, [string[]]$next, [Text.Encoding]::UTF8)
    }
} catch {
    $problem = $_
    [IO.File]::Delete((Join-Path $backup 'pending'))
    foreach ($path in $added) { [IO.File]::Delete($path) }
    foreach ($path in $moved.Keys) { [IO.File]::Move($moved[$path], $path) }
    [IO.Directory]::Delete($backup)
    throw "GAIA could not change the installation. Close GAIA and retry. $problem"
}

# The change is now committed. Report leftover files with their paths so
# cleanup trouble does not leave a misleading failed installation in Apps.
try {
    foreach ($slot in $moved.Values) { [IO.File]::Delete($slot) }
    [IO.Directory]::Delete($backup)
    # Remove obsolete directories only when empty. User files stay in place.
    foreach ($file in $previous) {
        $dir = [IO.Path]::GetDirectoryName((Join-Path $root $file))
        while ($dir -ne $root -and [IO.Directory]::Exists($dir) -and
               -not [IO.Directory]::EnumerateFileSystemEntries($dir).GetEnumerator().MoveNext()) {
            [IO.Directory]::Delete($dir)
            $dir = [IO.Path]::GetDirectoryName($dir)
        }
    }
} catch {
    Write-Warning "GAIA runtime changed, but cleanup failed in $root (backup: $backup). $_"
}
