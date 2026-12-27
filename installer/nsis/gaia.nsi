; Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
; SPDX-License-Identifier: MIT
;
; GAIA terminal installer — the single .exe you can hand to a colleague.
;
; Place gaia-cli.exe, gaiacpp.exe with its checksum record and the frozen
; gaia.exe core together. Hub installs in a user's GAIA home are independent.
;
; Lemonade and the models are deliberately NOT bundled — they are gigabytes and
; `gaia init` already owns them. See docs/deployment/shareable-build.mdx.
;
; Build with installer/scripts/build-gaia-installer.ps1, which passes every
; define this script requires. Running makensis on it by hand fails at compile
; time with the missing define named, rather than producing an empty installer.

Unicode true
ManifestDPIAware true

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "WinMessages.nsh"
!include "x64.nsh"

; ─── Required defines ───────────────────────────────────────────────────
;
; Every one of these describes payload, so there is no sane default: an
; installer built without them would install nothing, or install the wrong
; version under the right name. Fail at compile time instead.

!ifndef GAIA_VERSION
  !error "GAIA_VERSION is not defined. Build via installer\scripts\build-gaia-installer.ps1 (it reads src/gaia/version.py), or pass -DGAIA_VERSION=x.y.z to makensis."
!endif
!ifndef TUI_BINARY
  !error "TUI_BINARY is not defined — the path to gaia-cli.exe. Build it with `cd tui && go build -o bin/gaia-cli.exe ./cmd/gaia`, then pass -DTUI_BINARY=<path> (build-gaia-installer.ps1 does this for you)."
!endif
!ifndef STAGE_DIR
  !error "STAGE_DIR is required. Run installer\scripts\build-gaia-installer.ps1 to stage gaiacpp and its install record."
!endif
!ifndef CORE_DIR
  !error "CORE_DIR is required. Build gaia.exe with python installer/core/freeze.py."
!endif
!ifndef OUT_FILE
  !define OUT_FILE "gaia-setup-${GAIA_VERSION}.exe"
!endif

; ─── Product identity ───────────────────────────────────────────────────

!define PRODUCT_NAME "GAIA"
!define PRODUCT_PUBLISHER "Advanced Micro Devices, Inc."
!define PRODUCT_WEB_SITE "https://amd-gaia.ai"
!define ARP_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\GAIA"
!define SETTINGS_KEY "Software\AMD\GAIA"

; Assets sit next to this script; ${__FILEDIR__} keeps that true no matter
; which directory makensis was invoked from.
!define ASSET_DIR "${__FILEDIR__}"

Name "${PRODUCT_NAME} ${GAIA_VERSION}"
OutFile "${OUT_FILE}"
BrandingText "${PRODUCT_NAME} ${GAIA_VERSION}"
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUnInstDetails show

; Per-user install, no elevation: a colleague who has to raise a ticket for
; admin rights is back to where this installer exists to get them out of.
RequestExecutionLevel user
InstallDir "$LOCALAPPDATA\Programs\GAIA"
InstallDirRegKey HKCU "${SETTINGS_KEY}" "InstallDir"

!ifdef VERSION_4PART
  VIProductVersion "${VERSION_4PART}"
  VIAddVersionKey "ProductName" "${PRODUCT_NAME}"
  VIAddVersionKey "ProductVersion" "${GAIA_VERSION}"
  VIAddVersionKey "FileVersion" "${GAIA_VERSION}"
  VIAddVersionKey "FileDescription" "${PRODUCT_NAME} installer"
  VIAddVersionKey "CompanyName" "${PRODUCT_PUBLISHER}"
  VIAddVersionKey "LegalCopyright" "Copyright (C) 2025-2026 ${PRODUCT_PUBLISHER}"
!endif

; ─── Interface ──────────────────────────────────────────────────────────

!define MUI_ABORTWARNING
!define MUI_ICON "${ASSET_DIR}\icon.ico"
!define MUI_UNICON "${ASSET_DIR}\icon.ico"
!define MUI_WELCOMEFINISHPAGE_BITMAP "${ASSET_DIR}\installer-sidebar.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "${ASSET_DIR}\installer-sidebar.bmp"

!define MUI_WELCOMEPAGE_TITLE "Install ${PRODUCT_NAME} ${GAIA_VERSION}"
!define MUI_WELCOMEPAGE_TEXT "This installs the GAIA terminal UI and the GAIA agent for your user account only — no administrator rights needed.$\r$\n$\r$\nThe language model server (Lemonade) and the models are not included. Open GAIA (gaia-cli) after this finishes: on first launch it sets those up and lets you choose which models to download. For a scripted install, run 'gaia init --yes' instead.$\r$\n$\r$\nClose any GAIA terminal windows before continuing."

!define MUI_FINISHPAGE_TITLE "${PRODUCT_NAME} is installed"
!define MUI_FINISHPAGE_TEXT "Open a NEW terminal window (PATH changes do not reach terminals that are already open) and run:$\r$\n$\r$\n    gaia-cli$\r$\n$\r$\nOn first launch GAIA sets up Lemonade and lets you choose which models to download. For a scripted install, run 'gaia init --yes' instead."
!define MUI_FINISHPAGE_RUN "$INSTDIR\gaia-cli.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Start ${PRODUCT_NAME} now"
!define MUI_FINISHPAGE_LINK "GAIA documentation"
!define MUI_FINISHPAGE_LINK_LOCATION "${PRODUCT_WEB_SITE}"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

; ─── Install ────────────────────────────────────────────────────────────

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK|MB_ICONSTOP "${PRODUCT_NAME} ships 64-bit binaries and this is a 32-bit version of Windows.$\r$\n$\r$\nNothing was installed." /SD IDOK
    Abort
  ${EndIf}
FunctionEnd

Section "GAIA" SecCore
  SectionIn RO

  ; Per-user shell folders ($SMPROGRAMS) to match the per-user install.
  SetShellVarContext current

  ; Extract completely before changing the existing installation.
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File "${ASSET_DIR}\gaia-runtime.ps1"
  SetOutPath "$PLUGINSDIR\runtime"
  File "/oname=gaia-cli.exe" "${TUI_BINARY}"
  File "${STAGE_DIR}\gaiacpp.exe"
  File "${STAGE_DIR}\gaiacpp.install.json"
  File "${CORE_DIR}\gaia.exe"
  SetOutPath "$PLUGINSDIR\runtime\_internal"
  File /r "${CORE_DIR}\_internal\*.*"

  SetOutPath "$INSTDIR"
  StrCpy $R3 ""
  ReadRegStr $R2 HKCU "${SETTINGS_KEY}" "InstallDir"
  ${If} $R2 == $INSTDIR
  ${AndIf} ${FileExists} "$INSTDIR\Uninstall.exe"
    StrCpy $R3 "-Legacy"
  ${EndIf}
  nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\gaia-runtime.ps1" -Destination "$INSTDIR" -Source "$PLUGINSDIR\runtime" $R3'
  Pop $0
  ${If} $0 != "0"
    MessageBox MB_OK|MB_ICONSTOP "Could not install GAIA in $INSTDIR. Close GAIA, stop its daemon and retry. See Details for the failed step." /SD IDOK
    Abort "GAIA install failed ($0)."
  ${EndIf}
  File "/oname=gaia.ico" "${ASSET_DIR}\icon.ico"
  File "${ASSET_DIR}\gaia-path.ps1"

  ; ── PATH ──────────────────────────────────────────────────────────────
  ;
  ; Done in PowerShell rather than ReadRegStr/WriteRegStr because NSIS
  ; truncates strings at NSIS_MAX_STRLEN (1024 in the stock build) with no
  ; error — reading a longer PATH and writing it back would silently destroy
  ; entries the user needs. The helper also preserves REG_EXPAND_SZ, which is
  ; what keeps %USERPROFILE%-style entries working.
  DetailPrint "Adding $INSTDIR to your PATH..."
  nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\gaia-path.ps1" -Action Add -Directory "$INSTDIR"'
  Pop $0
  ${If} $0 != "0"
    MessageBox MB_OK|MB_ICONEXCLAMATION "${PRODUCT_NAME} is installed, but your PATH could not be updated (the helper exited with '$0').$\r$\n$\r$\nAdd this folder to your user PATH by hand, or gaia-cli will only run from its install folder:$\r$\n$\r$\n$INSTDIR" /SD IDOK
  ${Else}
    ; Tell the shell the environment changed; new processes pick it up without
    ; a sign-out. Already-open terminals keep their old PATH regardless.
    SendMessage ${HWND_BROADCAST} ${WM_SETTINGCHANGE} 0 "STR:Environment" /TIMEOUT=5000
  ${EndIf}

  ; ── Start Menu ────────────────────────────────────────────────────────
  ;
  ; SetOutPath sets the shortcut's working directory, so GAIA starts in the
  ; user's home rather than inside its own program folder.
  CreateDirectory "$SMPROGRAMS\${PRODUCT_NAME}"
  SetOutPath "$PROFILE"
  CreateShortcut "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk" \
      "$INSTDIR\gaia-cli.exe" "" "$INSTDIR\gaia.ico" 0 SW_SHOWNORMAL "" \
      "GAIA — chat, documents, data and web research in your terminal"
  SetOutPath "$INSTDIR"

  ; ── Registry + uninstaller ────────────────────────────────────────────
  WriteRegStr HKCU "${SETTINGS_KEY}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${SETTINGS_KEY}" "Version" "${GAIA_VERSION}"

  WriteUninstaller "$INSTDIR\Uninstall.exe"

  WriteRegStr HKCU "${ARP_KEY}" "DisplayName" "${PRODUCT_NAME}"
  WriteRegStr HKCU "${ARP_KEY}" "DisplayVersion" "${GAIA_VERSION}"
  WriteRegStr HKCU "${ARP_KEY}" "Publisher" "${PRODUCT_PUBLISHER}"
  WriteRegStr HKCU "${ARP_KEY}" "DisplayIcon" "$INSTDIR\gaia.ico"
  WriteRegStr HKCU "${ARP_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${ARP_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${ARP_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegStr HKCU "${ARP_KEY}" "URLInfoAbout" "${PRODUCT_WEB_SITE}"
  WriteRegDWORD HKCU "${ARP_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${ARP_KEY}" "NoRepair" 1

  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKCU "${ARP_KEY}" "EstimatedSize" "$0"
SectionEnd

; ─── Uninstall ──────────────────────────────────────────────────────────

Section "Uninstall"
  SetShellVarContext current

  ; Keep PATH, the uninstaller and registration intact if removal fails.
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File "${ASSET_DIR}\gaia-runtime.ps1"
  nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\gaia-runtime.ps1" -Destination "$INSTDIR" -Uninstall'
  Pop $0
  ${If} $0 != "0"
    MessageBox MB_OK|MB_ICONSTOP "Could not remove GAIA. Close GAIA, stop its daemon and retry. See Details for the failed step." /SD IDOK
    Abort "GAIA uninstall failed ($0)."
  ${EndIf}
  SetOutPath "$TEMP"

  ${If} ${FileExists} "$INSTDIR\gaia-path.ps1"
    DetailPrint "Removing $INSTDIR from your PATH..."
    nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\gaia-path.ps1" -Action Remove -Directory "$INSTDIR"'
    Pop $0
    ${If} $0 != "0"
      MessageBox MB_OK|MB_ICONEXCLAMATION "Could not remove $INSTDIR from your PATH (the helper exited with '$0').$\r$\n$\r$\nRemove it by hand: Settings -> System -> About -> Advanced system settings -> Environment Variables -> Path (User)." /SD IDOK
    ${Else}
      SendMessage ${HWND_BROADCAST} ${WM_SETTINGCHANGE} 0 "STR:Environment" /TIMEOUT=5000
    ${EndIf}
  ${Else}
    MessageBox MB_OK|MB_ICONEXCLAMATION "The PATH helper ($INSTDIR\gaia-path.ps1) is missing, so this uninstaller cannot clean your PATH.$\r$\n$\r$\nRemove this entry by hand: $INSTDIR" /SD IDOK
  ${EndIf}

  Delete "$INSTDIR\gaia-path.ps1"
  Delete "$INSTDIR\gaia.ico"
  Delete "$INSTDIR\Uninstall.exe"
  ClearErrors
  RMDir "$INSTDIR"
  ${If} ${Errors}
    DetailPrint "$INSTDIR still contains files that were not installed by GAIA — left in place."
  ${EndIf}

  Delete "$SMPROGRAMS\${PRODUCT_NAME}\${PRODUCT_NAME}.lnk"
  RMDir "$SMPROGRAMS\${PRODUCT_NAME}"

  DeleteRegKey HKCU "${ARP_KEY}"
  DeleteRegKey HKCU "${SETTINGS_KEY}"

  ; Chats, documents and config under $PROFILE\.gaia are the user's, not ours,
  ; and are left alone. `gaia uninstall` is what removes those.
SectionEnd
