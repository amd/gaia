# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Install, verify and uninstall the one Windows GAIA setup on a CLEAN runner.
# It writes to HKCU, HKLM, the user PATH, fonts and the desktop: never run it on
# a machine you use. CI runs it from .github/workflows/windows_setup.yml.
#
#   pwsh installer/tui/nsis/smoke-test.ps1 -Setup dist/gaia-0.25.0-win-x64-setup.exe -Version 0.25.0
#
# -StubGaiacpp is for a setup whose gaiacpp.exe is a stand-in (the PR gate): it
# is still installed, refused while held and removed, but not asked its version.
# -StubSidecar is the same for gaia-agent.exe: a stand-in carries no install record.

param(
    [Parameter(Mandatory = $true)][string]$Setup,
    [Parameter(Mandatory = $true)][string]$Version,
    [switch]$StubGaiacpp,
    [switch]$StubSidecar
)

$ErrorActionPreference = 'Stop'
$Setup = (Resolve-Path $Setup).Path
$repo = (Resolve-Path "$PSScriptRoot\..\..\..").Path

$tuiDir    = "$env:LOCALAPPDATA\Programs\gaia-tui"
$tuiArp    = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\gaia-tui'
# Where an earlier setup installed the terminal, under the ids it used.
$legacyDir = "$env:LOCALAPPDATA\Programs\GAIA Terminal Hub"
$legacyArp = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\GAIATerminalHub'
$legacyKey = 'HKCU:\Software\GAIA\TerminalHub'
# electron-builder's identity for appId ai.amd.gaia; the .nsi pins the same.
$uiGuid    = '071ff68a-44b8-5d94-b099-f93e99d1c3f3'
$uiKey     = "HKCU:\Software\$uiGuid"
$uiArp     = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$uiGuid"
# Where the desktop app's per-user setup installs (electron-builder's own choice).
$uiDefault = "$env:LOCALAPPDATA\Programs\gaia-ui"
$desktop   = [Environment]::GetFolderPath('Desktop')
$startMenu = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs"
$runKey    = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$tuiName   = 'GAIA Terminal UI'
# Shortcuts an earlier setup made under the old display name.
$legacyLnks = @("$desktop\GAIA Terminal Hub.lnk", "$startMenu\GAIA\GAIA Terminal Hub.lnk", "$startMenu\GAIA\Uninstall GAIA Terminal Hub.lnk")

function Invoke-Setup([string[]]$Arguments) {
    $p = Start-Process -FilePath $Setup -ArgumentList $Arguments -PassThru -Wait
    Write-Host "setup $($Arguments -join ' ') -> exit $($p.ExitCode)"
    return $p.ExitCode
}

function Assert-NothingInstalled([string]$When) {
    if (Test-Path $tuiDir) { throw "$When - $tuiDir exists" }
    if (Test-Path $tuiArp) { throw "$When - the terminal's Installed-apps entry exists" }
    if (Test-Path $uiKey)  { throw "$When - the desktop app's registry key exists" }
}

# An NSIS uninstaller re-runs itself from %TEMP% and returns at once; wait for
# the thing it removes rather than a fixed sleep.
function Wait-Gone([string]$Path, [int]$Seconds = 90) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Test-Path $Path) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
    if (Test-Path $Path) { throw "$Path was still there $Seconds s after the uninstaller ran" }
}

# A freshly written exe can stay locked for a moment by something outside the
# setup's process tree (an on-access scan, shell icon extraction), and the setup
# reads any lock as "GAIA is running". Wait for the same write-open its
# running-check makes, but fail at once if a GAIA program really is running.
function Wait-Writable([string]$Path, [int]$Seconds = 60) {
    if (-not (Test-Path $Path)) { throw "$Path is missing" }
    # Long, normalised form on both sides: InstallLocation can carry a trailing \ or an 8.3 name.
    $full = (Get-Item -LiteralPath $Path).FullName
    # SilentlyContinue: "no process by that name" is the expected case.
    $running = Get-Process -Name ([System.IO.Path]::GetFileNameWithoutExtension($Path)) -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and (Get-Item -LiteralPath $_.Path).FullName -eq $full }
    if ($running) { throw "$Path is running (pid $($running.Id -join ', ')) - a silent install must not start it" }
    $start = Get-Date
    while ($true) {
        try {
            [System.IO.File]::Open($Path, 'Open', 'ReadWrite', 'ReadWrite').Dispose()
            break
        } catch {
            $err = $_.Exception.GetBaseException()
            if ($err -isnot [System.IO.IOException]) { throw }
            if (((Get-Date) - $start).TotalSeconds -ge $Seconds) {
                throw "$Path was still locked $Seconds s after the install, with no GAIA process running: $($err.Message)"
            }
            Start-Sleep -Milliseconds 250
        }
    }
    $waited = ((Get-Date) - $start).TotalSeconds
    if ($waited -ge 0.25) { Write-Host ("{0} was locked for {1:N1} s after the install" -f $Path, $waited) }
}

function Get-UiDir { (Get-ItemProperty -Path $uiKey -Name InstallLocation).InstallLocation }

# The desktop app's exe. A PR embeds a published release's app, which may still
# be gaia-desktop.exe; a release embeds the one it built, gaia-ui.exe.
function Get-UiExe([string]$Dir) {
    foreach ($n in 'gaia-ui.exe', 'gaia-desktop.exe') { if (Test-Path "$Dir\$n") { return "$Dir\$n" } }
    throw "neither gaia-ui.exe nor gaia-desktop.exe is in $Dir"
}

# Installed-apps entries for a system Lemonade, from either hive and both views.
function Get-LemonadeEntries {
    $roots = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
             'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
             'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'
    @($roots | Where-Object { Test-Path $_ } | ForEach-Object { Get-ChildItem $_ } |
        ForEach-Object { Get-ItemProperty $_.PSPath } |
        Where-Object { $_.PSObject.Properties.Name -contains 'DisplayName' -and $_.DisplayName -like '*Lemonade*' } |
        ForEach-Object DisplayName)
}

function Write-LockDiagnostics([string[]]$Paths) {
    Write-Host 'setup failed; checking GAIA executable locks:'
    foreach ($path in $Paths) {
        try {
            Wait-Writable $path -Seconds 5
            Write-Host "$path is writable after the failed setup (any lock that tripped setup has since cleared)"
        } catch {
            Write-Host "lock diagnostic: $($_.Exception.Message)"
        }
    }
    $processes = Get-Process -Name 'gaia-ui', 'gaia-desktop', 'gaia-cli', 'gaia-tui', 'gaia-agent', 'gaiacpp' -ErrorAction SilentlyContinue
    if ($processes) {
        Write-Host (($processes | Select-Object Id, ProcessName, Path | Format-Table -AutoSize | Out-String).TrimEnd())
    } else {
        Write-Host 'no GAIA processes were running after the failed setup'
    }
}


if ((Test-Path $tuiDir) -or (Test-Path $uiKey)) { throw "GAIA is already installed - this runner is not clean" }
$lemonadeBefore = (Get-LemonadeEntries | Sort-Object) -join ', '

# ── 1. Refusals change nothing ─────────────────────────────────────────────
foreach ($bad in '/COMPONENTS=bogus', '/COMPONENTS=', '/COMPONENTS=ui,nope') {
    $rc = Invoke-Setup @('/S', $bad)
    if ($rc -ne 3) { throw "$bad should exit 3 (usage), got $rc" }
    Assert-NothingInstalled "after $bad"
}

# The developer build has its own gaia-cli on PATH and its own "GAIA" entry:
# refused whatever is chosen.
$devDir = Join-Path ([System.IO.Path]::GetTempPath()) 'gaia-dev-build'
New-Item -ItemType Directory -Force -Path $devDir | Out-Null
New-Item -Path 'HKCU:\Software\AMD\GAIA' -Force | Out-Null
Set-ItemProperty -Path 'HKCU:\Software\AMD\GAIA' -Name InstallDir -Value $devDir
try {
    # Keys alone, folder gone: a stale leftover, which must not block Setup.
    # Checked with /COMPONENTS=bogus so the run stops at the usage refusal
    # instead of installing anything.
    $rc = Invoke-Setup @('/S', '/COMPONENTS=bogus')
    if ($rc -ne 3) { throw "a stale developer-build key should not block Setup, got exit $rc" }
    # Under either name: a developer build from before gaia-cli has gaia-tui.exe.
    foreach ($exe in 'gaia-cli.exe', 'gaia-tui.exe') {
        Get-ChildItem -Path $devDir -Filter 'gaia-*.exe' | Remove-Item -Force
        Set-Content -Path "$devDir\$exe" -Value 'stub'
        $rc = Invoke-Setup @('/S', '/COMPONENTS=tui')
        if ($rc -ne 4) { throw "a developer build present ($exe) should exit 4 (conflict), got $rc" }
        Assert-NothingInstalled "with a developer build present ($exe)"
    }
} finally {
    Remove-Item -Path 'HKCU:\Software\AMD\GAIA' -Recurse -Force
    Remove-Item -Path $devDir -Recurse -Force
}

# An all-users desktop app cannot be updated per-user without a second copy.
$hklmUi = "HKLM:\Software\$uiGuid"
New-Item -Path $hklmUi -Force | Out-Null
Set-ItemProperty -Path $hklmUi -Name InstallLocation -Value 'C:\Program Files\GAIA'
try {
    $rc = Invoke-Setup @('/S', '/COMPONENTS=ui')
    if ($rc -ne 4) { throw "an all-users desktop app should exit 4 (conflict), got $rc" }
    Assert-NothingInstalled 'with an all-users desktop app present'
} finally {
    Remove-Item -Path $hklmUi -Recurse -Force
}

# ── 2. Terminal only ───────────────────────────────────────────────────────
# Plant what an earlier setup left under the legacy ids -- shortcuts, folder,
# Installed-apps entry, settings key and PATH entry -- so the install below
# proves an upgrade moves off them rather than leaving both.
New-Item -ItemType Directory -Force -Path "$startMenu\GAIA" | Out-Null
foreach ($l in $legacyLnks) { Set-Content -Path $l -Value 'stale' }
New-Item -ItemType Directory -Force -Path $legacyDir | Out-Null
foreach ($f in 'gaia-tui.exe', 'gaia-agent.exe', 'Uninstall.exe') { Set-Content -Path "$legacyDir\$f" -Value 'stale' }
# And the exe a setup from before the terminal became gaia-cli left in this folder.
New-Item -ItemType Directory -Force -Path $tuiDir | Out-Null
Set-Content -Path "$tuiDir\gaia-tui.exe" -Value 'stale'
New-Item -Path $legacyKey -Force | Out-Null
Set-ItemProperty -Path $legacyKey -Name InstallDir -Value $legacyDir
New-Item -Path $legacyArp -Force | Out-Null
Set-ItemProperty -Path $legacyArp -Name DisplayName -Value 'GAIA Terminal Hub'
$pathBefore = (Get-ItemProperty -Path 'HKCU:\Environment' -Name Path -ErrorAction SilentlyContinue).Path
$planted = if ($pathBefore) { "$pathBefore;$legacyDir" } else { $legacyDir }
New-ItemProperty -Path 'HKCU:\Environment' -Name Path -Value $planted -PropertyType ExpandString -Force | Out-Null
$rc = Invoke-Setup @('/S', '/COMPONENTS=tui')
if ($rc -ne 0) { throw "terminal-only install exited $rc" }
if (Test-Path $legacyDir) { throw "the legacy folder was left behind: $legacyDir" }
if (Test-Path $legacyArp) { throw "the legacy Installed-apps entry was left behind" }
if (Test-Path $legacyKey) { throw "the legacy settings key was left behind" }
$regPath = (Get-ItemProperty -Path 'HKCU:\Environment' -Name Path).Path
if ($regPath -like "*$legacyDir*") { throw "the legacy folder was left on the user PATH" }

foreach ($d in $uiDefault, "$env:LOCALAPPDATA\Programs\gaia-desktop") {
    if (Test-Path $d) { throw "a terminal-only install wrote to $d - the desktop app's folder" }
}
if (Test-Path $uiKey) { throw "a terminal-only install installed the desktop app" }
foreach ($f in 'gaia-cli.exe', 'gaia-agent.exe', 'gaiacpp.exe', 'gaia.exe', '_internal', 'Uninstall.exe') {
    if (-not (Test-Path "$tuiDir\$f")) { throw "$f did not land in $tuiDir" }
}
# The daemon starts the installed gaia-agent.exe only when it matches this record.
if (-not $StubSidecar) {
    $record = "$tuiDir\gaia-agent.install.json"
    if (-not (Test-Path $record)) { throw "the setup installed no $record, so the daemon would refuse its gaia-agent.exe" }
    $recorded = (Get-Content -Raw $record | ConvertFrom-Json).sha256
    $actual = (Get-FileHash -Algorithm SHA256 "$tuiDir\gaia-agent.exe").Hash.ToLower()
    if ($recorded -ne $actual) { throw "$record records $recorded, but the installed gaia-agent.exe is $actual" }
}
if (Test-Path "$tuiDir\gaia-tui.exe") { throw "the old gaia-tui.exe was left in $tuiDir" }
# gaia-cli runs the gaiacpp beside it (and $tuiDir is on PATH, checked below),
# so this is the agent the terminal answers with.
if (-not $StubGaiacpp) {
    $nativeVersion = (& "$tuiDir\gaiacpp.exe" --version | Out-String).Trim()
    Write-Host "gaiacpp --version -> $nativeVersion"
    if ($LASTEXITCODE -ne 0) { throw "the installed gaiacpp.exe did not start (exit $LASTEXITCODE): $nativeVersion" }
    if ($nativeVersion -cne "gaiacpp $Version") { throw "the installed gaiacpp.exe printed '$nativeVersion', expected 'gaiacpp $Version'" }
}
# The frozen core the terminal runs setup and the daemon with: no Python needed.
$coreVersion = & "$tuiDir\gaia.exe" --version 2>&1 | Out-String
if ($LASTEXITCODE -ne 0) { throw "the installed gaia.exe did not start: $coreVersion" }
Write-Host "gaia --version -> $coreVersion"
# The registry PATH, not $env:PATH: this process inherited its environment
# before the install, so it cannot see the change.
$regPath = (Get-ItemProperty -Path 'HKCU:\Environment' -Name Path).Path
if ($regPath -notlike "*$tuiDir*") { throw "the terminal's folder was not added to the user PATH" }
if (-not (Test-Path $tuiArp)) { throw "no Installed-apps entry for the terminal" }
if (-not (Test-Path "$desktop\$tuiName.lnk")) { throw "no desktop shortcut for the terminal" }
if (-not (Test-Path "$startMenu\GAIA\Uninstall $tuiName.lnk")) { throw "no Start menu uninstall shortcut for the terminal" }
foreach ($l in $legacyLnks) { if (Test-Path $l) { throw "the old-named shortcut $l survived the install" } }
# GAIA runs its own Lemonade under ~/.gaia; the setup must not add a system one.
# Checked before the desktop app joins: a PR run takes that from the last release.
$lemonadeAfter = (Get-LemonadeEntries | Sort-Object) -join ', '
if ($lemonadeAfter -ne $lemonadeBefore) { throw "the terminal install added a system Lemonade: '$lemonadeAfter' (was '$lemonadeBefore')" }

# Terminal profile: the per-user fonts, their HKCU registration, and a Windows
# Terminal fragment that parses and names the bundled family.
$lock     = Get-Content "$repo\installer\tui\fonts\fonts.lock.json" -Raw | ConvertFrom-Json
$fontsDir = "$env:LOCALAPPDATA\Microsoft\Windows\Fonts"
$fontsReg = 'HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Fonts'
$fragment = "$env:LOCALAPPDATA\Microsoft\Windows Terminal\Fragments\GAIA\gaia.json"
foreach ($f in $lock.fonts) {
    if (-not (Test-Path "$fontsDir\$($f.filename)")) { throw "$($f.filename) was not installed to $fontsDir" }
    $reg = (Get-ItemProperty -Path $fontsReg -Name "$($f.full_name) (TrueType)" -ErrorAction Stop)."$($f.full_name) (TrueType)"
    if ($reg -ne "$fontsDir\$($f.filename)") { throw "$($f.full_name) is registered as '$reg'" }
}
if (-not (Test-Path "$tuiDir\$($lock.license.filename)")) { throw "the font licence did not land in $tuiDir" }
if (-not (Test-Path $fragment)) { throw "no Windows Terminal fragment at $fragment" }
$bytes = [System.IO.File]::ReadAllBytes($fragment)
$text  = (New-Object System.Text.UTF8Encoding($false, $true)).GetString($bytes)
$wtProfile = ($text | ConvertFrom-Json).profiles[0]
if ($wtProfile.font.face -ne $lock.family) { throw "fragment names font '$($wtProfile.font.face)', setup ships '$($lock.family)'" }
if ($wtProfile.commandline -ne "`"$tuiDir\gaia-cli.exe`"") { throw "fragment commandline is '$($wtProfile.commandline)'" }
if ($text -match '__GAIA_INSTDIR__') { throw "fragment still carries the install-dir placeholder" }

# Shortcuts go through Windows Terminal only when it is installed -- detected
# the way the setup does: the app alias, then PATH.
$wtExe = (Test-Path "$env:LOCALAPPDATA\Microsoft\WindowsApps\wt.exe") -or [bool](Get-Command wt.exe -ErrorAction SilentlyContinue)
$lnk = (New-Object -ComObject WScript.Shell).CreateShortcut("$startMenu\GAIA\$tuiName.lnk")
Write-Host "terminal shortcut -> $($lnk.TargetPath) $($lnk.Arguments) (wt.exe on runner: $wtExe)"
if ($wtExe) {
    if ($lnk.TargetPath -notlike '*wt.exe' -or $lnk.Arguments -notlike "*$($wtProfile.guid)*") {
        throw "Windows Terminal is installed but the shortcut does not open the GAIA profile"
    }
} elseif ($lnk.TargetPath -ne "$tuiDir\gaia-cli.exe") {
    throw "Windows Terminal is absent but the shortcut targets '$($lnk.TargetPath)'"
}

$out = & "$tuiDir\gaia-cli.exe" version 2>&1 | Out-String
Write-Host "gaia-cli version -> $out"
if ($out -notmatch [regex]::Escape($Version)) { throw "gaia-cli did not report $Version" }

# ── 3. Re-run while the terminal is in use ─────────────────────────────────
# A running image is held with FILE_SHARE_READ|DELETE, so the setup cannot open
# it for write -- reproduced with an exclusive handle, which is deterministic on
# a headless runner. Plain /S also proves the default: it keeps what is
# installed (the terminal) rather than adding the desktop app.
$before = Get-FileHash "$tuiDir\gaia-cli.exe" -Algorithm SHA256
$held   = [System.IO.File]::Open("$tuiDir\gaia-cli.exe", 'Open', 'Read', 'Read')
try {
    $rc = Invoke-Setup @('/S')
    if ($rc -ne 2) { throw "re-install over an in-use gaia-cli should exit 2 (running), got $rc" }
} finally {
    $held.Dispose()
}
if ((Get-FileHash "$tuiDir\gaia-cli.exe" -Algorithm SHA256).Hash -ne $before.Hash) { throw "the refused install still rewrote gaia-cli.exe" }
if (Test-Path $uiKey) { throw "a plain /S re-run on a terminal-only machine added the desktop app" }
# gaiacpp.exe outlives a closed gaia-cli when it is left behind, so it is checked on its own.
$held = [System.IO.File]::Open("$tuiDir\gaiacpp.exe", 'Open', 'Read', 'Read')
try {
    $rc = Invoke-Setup @('/S')
    if ($rc -ne 2) { throw "re-install over an in-use gaiacpp should exit 2 (running), got $rc" }
} finally {
    $held.Dispose()
}
if ((Get-FileHash "$tuiDir\gaia-cli.exe" -Algorithm SHA256).Hash -ne $before.Hash) { throw "the install refused over gaiacpp.exe still rewrote gaia-cli.exe" }

# ── 4. Add the desktop app ─────────────────────────────────────────────────
$rc = Invoke-Setup @('/S', '/COMPONENTS=ui')
if ($rc -ne 0) { throw "desktop app install exited $rc" }
$uiDir = Get-UiDir
Write-Host "desktop app installed to $uiDir"
$uiExe = Get-UiExe $uiDir
if ((Split-Path $uiExe -Leaf) -eq 'gaia-ui.exe' -and (Test-Path "$uiDir\gaia-desktop.exe")) { throw "the setup left the old gaia-desktop.exe in $uiDir" }
if (-not (Test-Path $uiArp)) { throw "no Installed-apps entry for the desktop app" }
if (-not (Test-Path "$desktop\GAIA.lnk")) { throw "no desktop shortcut for the desktop app" }
if (-not (Test-Path "$startMenu\GAIA.lnk")) { throw "no Start menu shortcut for the desktop app" }
if ((Get-FileHash "$tuiDir\gaia-cli.exe" -Algorithm SHA256).Hash -ne $before.Hash) { throw "adding the desktop app changed the terminal" }

# ── 5. Plain /S with both installed updates both, and leaves one of each ──
$bothExecutables = @($uiExe, "$tuiDir\gaia-cli.exe", "$tuiDir\gaia-agent.exe", "$tuiDir\gaiacpp.exe")
foreach ($exe in $bothExecutables) { Wait-Writable $exe }
$rc = Invoke-Setup @('/S')
if ($rc -ne 0) {
    Write-LockDiagnostics $bothExecutables
    throw "re-running with both installed exited $rc"
}
$entries = Get-ChildItem 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall' |
    ForEach-Object { Get-ItemProperty $_.PSPath } |
    Where-Object { $_.DisplayName -in @('GAIA', $tuiName, 'GAIA Terminal Hub') }
$names = ($entries | ForEach-Object DisplayName | Sort-Object) -join ', '
if ($names -ne "GAIA, $tuiName") { throw "expected one entry per component, found: $names" }

# ── 6. Refuse while the desktop app is in use ──────────────────────────────
$uiBefore = Get-FileHash $uiExe -Algorithm SHA256
$held = [System.IO.File]::Open($uiExe, 'Open', 'Read', 'Read')
try {
    $rc = Invoke-Setup @('/S', '/COMPONENTS=ui')
    if ($rc -ne 2) { throw "re-install over an in-use desktop app should exit 2 (running), got $rc" }
} finally {
    $held.Dispose()
}
if ((Get-FileHash $uiExe -Algorithm SHA256).Hash -ne $uiBefore.Hash) { throw "the refused install still rewrote $uiExe" }

# ── 7. Uninstall each component on its own ─────────────────────────────────
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.gaia" | Out-Null
Set-Content -Path "$env:USERPROFILE\.gaia\smoke-marker" -Value 'keep me'

$u = Start-Process -FilePath "$tuiDir\Uninstall.exe" -ArgumentList '/S' -PassThru -Wait
if ($u.ExitCode -ne 0) { throw "the terminal's uninstaller exited $($u.ExitCode)" }
Wait-Gone $tuiDir
$regPath = (Get-ItemProperty -Path 'HKCU:\Environment' -Name Path).Path
if ($regPath -like "*$tuiDir*") { throw "the terminal's folder was left on the user PATH" }
if (Test-Path $tuiArp) { throw "the terminal's Installed-apps entry survived its uninstall" }
if (Test-Path "$desktop\$tuiName.lnk") { throw "the terminal's desktop shortcut survived its uninstall" }
foreach ($f in $lock.fonts) {
    if (Test-Path "$fontsDir\$($f.filename)") { throw "$($f.filename) survived the uninstall" }
    if ((Get-ItemProperty -Path $fontsReg -ErrorAction SilentlyContinue).PSObject.Properties.Name -contains "$($f.full_name) (TrueType)") {
        throw "$($f.full_name) is still registered after the uninstall"
    }
}
if (Test-Path $fragment) { throw "the Windows Terminal fragment survived the uninstall" }
if (-not (Test-Path $uiExe)) { throw "uninstalling the terminal removed the desktop app" }

$quiet = (Get-ItemProperty -Path $uiArp -Name QuietUninstallString).QuietUninstallString
Write-Host "desktop app quiet uninstall: $quiet"
$u = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', $quiet -PassThru -Wait
if ($u.ExitCode -ne 0) { throw "the desktop app's uninstaller exited $($u.ExitCode)" }
Wait-Gone $uiArp
Wait-Gone $uiExe
if (Test-Path "$desktop\GAIA.lnk") { throw "the desktop app's shortcut survived its uninstall" }

if (-not (Test-Path "$env:USERPROFILE\.gaia\smoke-marker")) {
    throw "an uninstaller deleted ~/.gaia - it must keep user data unless asked"
}

# ── 8. Desktop app only, on a machine with nothing installed ───────────────
$rc = Invoke-Setup @('/S', '/COMPONENTS=ui')
if ($rc -ne 0) { throw "desktop-app-only install exited $rc" }
[void](Get-UiExe (Get-UiDir))
if (Test-Path $tuiDir) { throw "a desktop-app-only install created $tuiDir" }
if (Test-Path $tuiArp) { throw "a desktop-app-only install registered the terminal" }
$quiet = (Get-ItemProperty -Path $uiArp -Name QuietUninstallString).QuietUninstallString
$u = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', $quiet -PassThru -Wait
if ($u.ExitCode -ne 0) { throw "the desktop app's uninstaller exited $($u.ExitCode)" }
Wait-Gone $uiArp

# ── 9. Plain /S on a machine with nothing installed: the IT default ────────
$rc = Invoke-Setup @('/S')
if ($rc -ne 0) { throw "plain /S on a clean machine exited $rc" }
if (-not (Test-Path "$tuiDir\gaia-cli.exe")) { throw "plain /S on a clean machine did not install the terminal" }
[void](Get-UiExe (Get-UiDir))
$u = Start-Process -FilePath "$tuiDir\Uninstall.exe" -ArgumentList '/S' -PassThru -Wait
if ($u.ExitCode -ne 0) { throw "the terminal's uninstaller exited $($u.ExitCode)" }
Wait-Gone $tuiDir
$quiet = (Get-ItemProperty -Path $uiArp -Name QuietUninstallString).QuietUninstallString
$u = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', $quiet -PassThru -Wait
if ($u.ExitCode -ne 0) { throw "the desktop app's uninstaller exited $($u.ExitCode)" }
Wait-Gone $uiArp

Write-Host "OK -refusals changed nothing; terminal, desktop app and both installed, upgraded and uninstalled independently; user data intact"
