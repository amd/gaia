; Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
; SPDX-License-Identifier: MIT
;
; GAIA — the one Windows setup. The user picks the desktop app (Agent UI), the
; terminal (TUI), or both; at least one is required.
;
;   Desktop app  runs the embedded, unmodified electron-builder setup
;                (gaia-agent-ui-<v>-x64-setup.exe /S /currentuser). That setup
;                stays the app's owner -- its files, Installed-apps entry,
;                shortcuts and uninstaller -- because electron-updater
;                re-runs exactly that file to update the app. A second owner here
;                would be duplicated by the first auto-update.
;   Terminal     gaia-cli + gaia-agent + gaiacpp, PATH, Windows Terminal profile, shortcuts,
;                shown as "GAIA Terminal UI", installed under gaia-tui ids. An
;                install an earlier setup made under the "Terminal Hub" ids is
;                moved onto them on upgrade (MigrateLegacyInstall).
;
; No suite-level Installed-apps entry is written: each component is removed from
; its own entry, so nothing here can be left orphaned.
;
; Silent installs take /COMPONENTS=ui,tui (or ui, or tui). Without it, /S keeps
; what is already installed, and installs both on a fresh machine -- the same
; defaults the interactive page starts from.
;
; Built with STANDALONE makensis, not electron-builder. electron-builder is an
; Electron packager and the terminal hub is a pair of plain executables; routing
; through it would mean carrying an Electron app's assumptions (asar, an app
; bundle, a chrome-sandbox) for two files that need none of them. The
; conventions this repo already established for the Agent UI installer --
; per-user install, "leave ~/.gaia alone unless asked" -- are followed here; see
; installer/nsis/installer.nsh for their original statement and rationale.
;
; Nothing is downloaded at INSTALL time, so the install itself works offline and
; behind a proxy. GAIA's own Lemonade Server and models come with first-run setup
; in the app; no system-wide Lemonade is installed.
;
; Build:
;   makensis -DVERSION=<x.y.z, or x.y.z-rc.N for a release candidate> \
;            -DVERSION_QUAD=<x.y.z.0, VERSION's four-integer form> \
;            -DPAYLOAD_DIR=<dir with gaia-cli.exe, gaia-agent.exe, gaiacpp.exe, LICENSE.md, core\> \
;            -DICON=<path to gaia.ico> \
;            -DFONTS_DIR=<dir staged by installer/tui/fetch_fonts.py> \
;            -DAGENT_UI_SETUP=<path to gaia-agent-ui-<v>-x64-setup.exe> \
;            -DAGENT_UI_VERSION=<the version in that file name> \
;            -DOUTFILE=gaia-<version>-win-x64-setup.exe \
;            installer/tui/nsis/gaia-setup.nsi

Unicode true

; ─── Required defines ──────────────────────────────────────────────────────
; A missing define expands to an empty string, which would silently produce an
; installer that ships nothing or ships it under the wrong name.
!ifndef VERSION
  !error "VERSION is required: -DVERSION=<__version__ from src/gaia/version.py>"
!endif
!ifndef VERSION_QUAD
  !error "VERSION_QUAD is required: -DVERSION_QUAD=<x.y.z.0>, the four integers Windows stores the version as"
!endif
!ifndef PAYLOAD_DIR
  !error "PAYLOAD_DIR is required: the directory holding gaia-cli.exe, gaia-agent.exe, gaiacpp.exe, LICENSE.md and core\ (the frozen gaia)"
!endif
!ifndef ICON
  !error "ICON is required: -DICON=src/gaia/img/gaia.ico"
!endif
!ifndef OUTFILE
  !error "OUTFILE is required: -DOUTFILE=gaia-<version>-win-x64-setup.exe"
!endif
!ifndef FONTS_DIR
  !error "FONTS_DIR is required: the IBM Plex Mono faces staged and verified by installer/tui/fetch_fonts.py"
!endif
!ifndef AGENT_UI_SETUP
  !error "AGENT_UI_SETUP is required: the electron-builder gaia-agent-ui-<version>-x64-setup.exe this setup installs as the desktop app component"
!endif
!ifndef AGENT_UI_VERSION
  !error "AGENT_UI_VERSION is required: the version of the embedded desktop app setup"
!endif

!define SETUP_NAME        "GAIA"
; The terminal component's display name -- its Installed-apps entry and shortcuts.
!define PRODUCT_NAME      "GAIA Terminal UI"
!define PRODUCT_PUBLISHER "Advanced Micro Devices, Inc."
!define PRODUCT_URL       "https://amd-gaia.ai"
!define DOCS_URL          "https://amd-gaia.ai/docs"
!define UNINST_KEY        "Software\Microsoft\Windows\CurrentVersion\Uninstall\gaia-tui"
; Where the terminal is installed and which fonts are ours; read by gaia-cli's
; self-updater (tui/internal/update/setupdir_windows.go).
!define SETTINGS_KEY      "Software\GAIA\gaia-tui"

; The ids earlier setups used. Read only, to move an install made under them
; onto the ids above on upgrade, and to clean up after it on uninstall.
!define LEGACY_PRODUCT_NAME "GAIA Terminal Hub"
!define LEGACY_SETTINGS_KEY "Software\GAIA\TerminalHub"
!define LEGACY_UNINST_KEY   "Software\Microsoft\Windows\CurrentVersion\Uninstall\GAIATerminalHub"
!define LEGACY_FONTS_KEY    "${LEGACY_SETTINGS_KEY}\Fonts"
!define LEGACY_DEFAULT_DIR  "$LOCALAPPDATA\Programs\GAIA Terminal Hub"

!define TUI_EXE           "gaia-cli.exe"
; The terminal's exe before it became gaia-cli: an upgrade removes it.
!define LEGACY_TUI_EXE    "gaia-tui.exe"
!define AGENT_EXE         "gaia-agent.exe"
; The native agent a user can switch gaia-cli to; it runs from beside it.
!define NATIVE_AGENT_EXE  "gaiacpp.exe"
; What the daemon verifies gaia-agent.exe against before starting it.
!define AGENT_RECORD      "gaia-agent.install.json"
; The frozen gaia core; its _internal folder sits beside it.
!define CORE_EXE          "gaia.exe"

; The desktop app's registry identity, as electron-builder derives it:
; UUIDv5(appId "ai.amd.gaia", electron-builder's namespace). Pinned by
; tests/unit/installer/test_single_installer.py against electron-builder.yml.
!define UI_GUID           "071ff68a-44b8-5d94-b099-f93e99d1c3f3"
!define UI_INSTALL_KEY    "Software\${UI_GUID}"
!define UI_UNINST_KEY     "Software\Microsoft\Windows\CurrentVersion\Uninstall\${UI_GUID}"
!define UI_EXE            "gaia-ui.exe"
; The exe before it became gaia-ui: an upgrade can find that one running.
!define LEGACY_UI_EXE     "gaia-desktop.exe"
!define UI_SETUP_NAME     "gaia-agent-ui-setup.exe"

; The developer build (installer/nsis/gaia.nsi) puts its own gaia-cli on PATH
; under its own "GAIA" Installed-apps entry, so beside this setup there would be
; two of each. Setup refuses rather than guess which copy the user wants.
!define DEV_SETTINGS_KEY  "Software\AMD\GAIA"
!define DEV_UNINST_KEY    "Software\Microsoft\Windows\CurrentVersion\Uninstall\GAIA"

; Exit codes for silent installs. Every refusal leaves the machine unchanged.
!define EXIT_RUNNING      2   ; a GAIA program Setup would replace is running
!define EXIT_USAGE        3   ; /COMPONENTS named something unknown, or nothing
!define EXIT_CONFLICT     4   ; the developer build, or an all-users desktop app
!define EXIT_PARTIAL      5   ; a chosen component failed; any others installed

; Windows Terminal reads per-user fragments from here; settings.json is never touched.
!define WT_FRAGMENT_DIR   "$LOCALAPPDATA\Microsoft\Windows Terminal\Fragments\GAIA"
!define WT_FRAGMENT_FILE  "gaia.json"
; Must match the guid in wt-fragment.json.
!define WT_PROFILE_GUID   "{6b5d7d70-4ed6-471b-b773-f1cafc56246f}"
!define USER_FONTS_DIR    "$LOCALAPPDATA\Microsoft\Windows\Fonts"
!define FONTS_REG         "Software\Microsoft\Windows NT\CurrentVersion\Fonts"
; Which faces THIS setup installed, so uninstall never removes a copy the user had.
!define GAIA_FONTS_KEY    "${SETTINGS_KEY}\Fonts"
!define FONT_LICENSE      "IBM-Plex-Mono-OFL.txt"

Name "${SETUP_NAME} ${VERSION}"
OutFile "${OUTFILE}"
; Per-user by design: no admin prompt, no UAC dialog, nothing written outside
; the user's own profile. A machine-wide install would need elevation for a
; tool one user runs in their own terminal.
RequestExecutionLevel user
; NOT "...\Programs\gaia": Windows paths ignore case, so that can be the Agent
; UI's electron-builder folder (productName "GAIA", perMachine false), and its
; uninstaller removes its folder recursively.
!define DEFAULT_DIR       "$LOCALAPPDATA\Programs\gaia-tui"
InstallDir "${DEFAULT_DIR}"
InstallDirRegKey HKCU "${SETTINGS_KEY}" "InstallDir"
ShowInstDetails show
ShowUnInstDetails show
; Not solid: a solid block is unpacked whole on every run, refusals included,
; and a section that is not chosen would still pay to unpack its files.
SetCompressor lzma

; Explorer sorts on this binary field, so a literal 0.0.0.0 would make every
; build report as older than the last. build-setup.sh derives it from VERSION.
VIProductVersion "${VERSION_QUAD}"
VIAddVersionKey "ProductName"     "${SETUP_NAME}"
VIAddVersionKey "CompanyName"     "${PRODUCT_PUBLISHER}"
VIAddVersionKey "FileDescription" "${SETUP_NAME} Setup"
VIAddVersionKey "FileVersion"     "${VERSION}"
VIAddVersionKey "ProductVersion"  "${VERSION}"
VIAddVersionKey "LegalCopyright"  "Copyright (C) 2025-2026 ${PRODUCT_PUBLISHER}"

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "WinMessages.nsh"
!include "WordFunc.nsh"
!include "Sections.nsh"
!include "x64.nsh"

!insertmacro GetSize

; What the shortcuts and the Finish page launch: wt.exe with the GAIA profile
; when Windows Terminal is present, gaia-cli.exe directly otherwise.
Var LaunchExe
Var LaunchArgs
; Where the desktop app landed, read back from electron-builder's own key.
Var UiDir
; Its exe: the published app a PR's setup embeds can still be the legacy name.
Var UiExe
; 1 once a chosen component failed, so the exit code says so after the rest ran.
Var Failed
; The folder an earlier setup installed the terminal to under the legacy ids,
; emptied on upgrade; "" when there is none to move.
Var LegacyDir

!define MUI_ICON   "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING
; One checkbox per installed app; FinishShow hides the ones that weren't installed.
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchDesktopApp
!define MUI_FINISHPAGE_RUN_TEXT "Open GAIA Agent UI"
; MUI2 has one run checkbox; the readme checkbox is the standard second one.
!define MUI_FINISHPAGE_SHOWREADME ""
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION LaunchTerminal
!define MUI_FINISHPAGE_SHOWREADME_TEXT "Open GAIA Terminal UI"
!define MUI_FINISHPAGE_LINK "GAIA documentation"
!define MUI_FINISHPAGE_LINK_LOCATION "${DOCS_URL}"

!insertmacro MUI_PAGE_LICENSE "${PAYLOAD_DIR}\LICENSE.md"

!define MUI_COMPONENTSPAGE_TEXT_TOP "Choose how you want to use GAIA - the desktop app, the terminal, or both. Pick at least one.$\r$\n$\r$\nUnticking something that is already installed does not remove it; uninstall it from Settings > Apps > Installed apps."
!define MUI_PAGE_CUSTOMFUNCTION_SHOW ComponentsShow
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE ComponentsLeave
!insertmacro MUI_PAGE_COMPONENTS

; The folder choice is the terminal's; the desktop app's setup picks its own.
!define MUI_PAGE_CUSTOMFUNCTION_PRE DirectoryPre
!define MUI_DIRECTORYPAGE_TEXT_TOP "Setup will install the GAIA terminal (gaia-cli) in the following folder. The desktop app installs to its own folder."
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_PAGE_CUSTOMFUNCTION_SHOW FinishShow
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

; ─── PATH helpers ──────────────────────────────────────────────────────────
;
; ReadRegStr yields an EMPTY string with the error flag set for a PATH longer
; than ${NSIS_MAX_STRLEN}, indistinguishable from "not set" -- so a naive
; read-append-write REPLACES a long PATH. Every caller refuses what it cannot
; read whole, and EnumRegValue is what tells the two cases apart.
;
; Emitted twice via macros: an uninstall section can only call "un.<name>".

!macro ReadUserPath UN
Function ${UN}ReadUserPath
  ; out: $R0 = 0 read it whole (value may legitimately be empty)
  ;            1 the value exists but is too long for NSIS to hold
  ;      $R1 = the PATH when $R0 is 0
  Push $R3
  Push $R4
  ClearErrors
  ReadRegStr $R1 HKCU "Environment" "Path"
  ${IfNot} ${Errors}
    StrCpy $R0 0
    Pop $R4
    Pop $R3
    Return
  ${EndIf}
  ; Error flag set: either the value is absent, or it overflowed the buffer.
  ; EnumRegValue reports NAMES, which are short, so it answers that safely.
  StrCpy $R1 ""
  StrCpy $R0 0
  StrCpy $R3 0
  ${Do}
    EnumRegValue $R4 HKCU "Environment" $R3
    ${If} $R4 == ""
      ${Break}
    ${EndIf}
    ${If} $R4 == "Path"
      StrCpy $R0 1
      ${Break}
    ${EndIf}
    IntOp $R3 $R3 + 1
  ${Loop}
  Pop $R4
  Pop $R3
FunctionEnd
!macroend
!insertmacro ReadUserPath ""
!insertmacro ReadUserPath "un."

!macro PathSegmentPresent UN
Function ${UN}PathSegmentPresent
  ; in : $R1 = the full PATH, $R2 = the directory to look for
  ; out: $R0 = 1 when present, 0 when not
  ;
  ; Matched as ";<dir>;" inside ";<PATH>;" so ...\gaia-tui-old never counts
  ; as ...\gaia-tui.
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R3 ";$R1;"
  StrCpy $R4 ";$R2;"
  StrLen $R5 $R4
  StrCpy $R0 0
  StrCpy $R6 0
  ${Do}
    StrCpy $R7 $R3 $R5 $R6
    ${If} $R7 == ""
      ${Break}
    ${EndIf}
    ${If} $R7 == $R4
      StrCpy $R0 1
      ${Break}
    ${EndIf}
    IntOp $R6 $R6 + 1
  ${Loop}
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
FunctionEnd
!macroend
!insertmacro PathSegmentPresent ""
!insertmacro PathSegmentPresent "un."

; The installer drops the legacy folder on upgrade; the uninstaller drops $INSTDIR.
!macro PathWithoutSegment UN
Function ${UN}PathWithoutSegment
  ; in : $R1 = the full PATH, $R2 = the directory to drop
  ; out: $R0 = the PATH with every occurrence of $R2 removed
  ;
  ; Every OTHER segment is copied through verbatim, empty ones included: an empty
  ; PATH entry means "the current directory" to some Windows resolvers, so
  ; collapsing ";;" would change resolution order this uninstaller has no mandate
  ; to touch. $R6 tracks "nothing emitted yet" because an emitted empty segment
  ; is indistinguishable from an empty accumulator.
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  StrCpy $R0 ""
  StrCpy $R3 "$R1;"
  StrCpy $R6 1
  ${Do}
    ${If} $R3 == ""
      ${Break}
    ${EndIf}
    StrCpy $R4 ""
    ${Do}
      StrCpy $R5 $R3 1
      ${If} $R5 == ";"
      ${OrIf} $R5 == ""
        ${Break}
      ${EndIf}
      StrCpy $R4 "$R4$R5"
      StrCpy $R3 $R3 "" 1
    ${Loop}
    StrCpy $R3 $R3 "" 1
    ${If} $R4 != $R2
      ${If} $R6 == 1
        StrCpy $R0 "$R4"
        StrCpy $R6 0
      ${Else}
        StrCpy $R0 "$R0;$R4"
      ${EndIf}
    ${EndIf}
  ${Loop}
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
FunctionEnd
!macroend
!insertmacro PathWithoutSegment ""
!insertmacro PathWithoutSegment "un."

; Tell every running process the environment changed, so a NEW cmd.exe or
; PowerShell picks the PATH up without a sign-out. Already-open shells keep the
; copy they inherited -- that is Windows, not something an installer can fix.
!macro BroadcastEnvChange
  SendMessage ${HWND_BROADCAST} ${WM_WININICHANGE} 0 "STR:Environment" /TIMEOUT=5000
!macroend

; ─── Install ───────────────────────────────────────────────────────────────
;
; Section order is execution order and the components-page order: preflight,
; desktop app, terminal, terminal profile. .onInit and the selection
; logic sit after the last section because a section's index only exists below
; its own Section line.

; Windows refuses write access to a running image, so `File` over a live
; gaia-cli.exe fails mid-extraction and leaves a half-written install -- and
; under /S there is no dialog to notice it. Opening for append is the same test
; the extractor would make, one step before anything has been changed.
Function AbortIfRunning
  ; in: $R7 = folder, $R8 = file name inside it
retry:
  ${IfNot} ${FileExists} "$R7\$R8"
    Return
  ${EndIf}
  ; A freshly installed executable can be briefly held by antivirus or
  ; indexing software after the smoke-test's writable check. Give that
  ; transient lock a short window to clear before reporting a running app.
  ; A real running process still reaches the refusal below after this wait.
  StrCpy $R6 20
  DetailPrint "Waiting for $R8 to be released..."
wait_for_file:
  ClearErrors
  FileOpen $R9 "$R7\$R8" a
  ${IfNot} ${Errors}
    FileClose $R9
    Return
  ${EndIf}
  IntOp $R6 $R6 - 1
  ${If} $R6 > 0
    Sleep 500
    Goto wait_for_file
  ${EndIf}
  DetailPrint "$R8 is running - cannot replace it."
  ; /SD IDCANCEL: a silent install must fail rather than block on an invisible
  ; dialog, and must fail HERE, with the previous install still intact.
  MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION \
    "GAIA is still running, so Setup cannot replace $R8.$\r$\n$\r$\nClose GAIA - quit gaia-cli and the desktop app (including its icon in the notification area), and end any gaia-agent or gaiacpp left behind - then click Retry.$\r$\n$\r$\nNothing has been changed; your existing installation is intact." \
    /SD IDCANCEL IDRETRY retry
  SetErrorLevel ${EXIT_RUNNING}
  Abort "GAIA is running. Close it and run Setup again - nothing was changed."
FunctionEnd

; Every refusal happens here, before the first byte is written, so a refused
; setup leaves the machine exactly as it found it.
Section "-Preflight" SecPreflight
  Call Preflight
SectionEnd

Section "GAIA Agent UI (desktop app)" SecUI
  ; Extracted only now, inside the section, so a terminal-only install never
  ; unpacks it.
  SetOutPath "$PLUGINSDIR"
  ; Already compressed: lzma would spend minutes on it for no smaller setup.
  SetCompress off
  File "/oname=${UI_SETUP_NAME}" "${AGENT_UI_SETUP}"
  SetCompress auto
  DetailPrint "Installing the GAIA desktop app ${AGENT_UI_VERSION}..."
  StrCpy $0 ""
  ClearErrors
  ; /currentuser: the per-user install electron-builder.yml asks for
  ; (perMachine: false). Preflight already refused when an all-users copy exists.
  ExecWait '"$PLUGINSDIR\${UI_SETUP_NAME}" /S /currentuser' $0
  ${If} ${Errors}
    StrCpy $0 "could not be started"
  ${EndIf}
  Delete "$PLUGINSDIR\${UI_SETUP_NAME}"

  ReadRegStr $UiDir HKCU "${UI_INSTALL_KEY}" "InstallLocation"
  StrCpy $UiExe "${UI_EXE}"
  ${IfNot} ${FileExists} "$UiDir\${UI_EXE}"
  ${AndIf} ${FileExists} "$UiDir\${LEGACY_UI_EXE}"
    StrCpy $UiExe "${LEGACY_UI_EXE}"
  ${EndIf}
  ${If} $0 == 0
  ${AndIf} ${FileExists} "$UiDir\$UiExe"
    DetailPrint "Installed the GAIA desktop app to $UiDir."
    Return
  ${EndIf}

  ${If} $0 == 0
    StrCpy $0 "0, but $UiDir\${UI_EXE} is missing"
  ${EndIf}
  StrCpy $UiDir ""
  StrCpy $Failed 1
  DetailPrint "The GAIA desktop app did not install (its setup exited with $0)."
  ; /SD IDOK, or a silent install blocks forever on a dialog nobody can see.
  MessageBox MB_OK|MB_ICONEXCLAMATION \
    "The GAIA desktop app did not install (its setup exited with $0).$\r$\n$\r$\nSetup will still install anything else you chose. Run Setup again and choose the desktop app, or download it on its own from ${PRODUCT_URL}." \
    /SD IDOK
SectionEnd

Section "GAIA Terminal UI (terminal)" SecMain
  SetOutPath "$INSTDIR"

  File "${PAYLOAD_DIR}\${TUI_EXE}"
  ; A one-file freeze, already compressed.
  SetCompress off
  File "${PAYLOAD_DIR}\${AGENT_EXE}"
  SetCompress auto
  File "${PAYLOAD_DIR}\${NATIVE_AGENT_EXE}"
  ; build-setup.sh defines SHIP_AGENT_RECORD when the payload holds one.
!ifdef SHIP_AGENT_RECORD
  File "${PAYLOAD_DIR}\${AGENT_RECORD}"
!else
  Delete "$INSTDIR\${AGENT_RECORD}"
!endif
  File "${PAYLOAD_DIR}\LICENSE.md"
  ; The frozen gaia core: gaia.exe and its _internal folder, beside gaia-cli so
  ; the terminal UI and PATH both find it. An update's files replace all of it.
  RMDir /r "$INSTDIR\_internal"
  File /r "${PAYLOAD_DIR}\core\*.*"
  File "/oname=gaia.ico" "${ICON}"
  File "${FONTS_DIR}\${FONT_LICENSE}"

  ; After the new files land, so a failed extraction leaves the old install.
  Delete "$INSTDIR\${LEGACY_TUI_EXE}"
  Call MigrateLegacyInstall
  WriteRegStr HKCU "${SETTINGS_KEY}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${SETTINGS_KEY}" "Version"    "${VERSION}"

  ; ── Add/Remove Programs ──
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr   HKCU "${UNINST_KEY}" "DisplayName"          "${PRODUCT_NAME}"
  WriteRegStr   HKCU "${UNINST_KEY}" "DisplayVersion"       "${VERSION}"
  WriteRegStr   HKCU "${UNINST_KEY}" "Publisher"            "${PRODUCT_PUBLISHER}"
  WriteRegStr   HKCU "${UNINST_KEY}" "DisplayIcon"          "$INSTDIR\gaia.ico"
  WriteRegStr   HKCU "${UNINST_KEY}" "URLInfoAbout"         "${PRODUCT_URL}"
  WriteRegStr   HKCU "${UNINST_KEY}" "InstallLocation"      "$INSTDIR"
  WriteRegStr   HKCU "${UNINST_KEY}" "UninstallString"      '"$INSTDIR\Uninstall.exe"'
  WriteRegStr   HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" "$0"

  Call AddToUserPath
SectionEnd

; ─── Upgrading an install made under the legacy ids ────────────────────────

; Finds an install an earlier setup made under the legacy ids. Only its default
; folder moves to the new default; a folder the user chose stays theirs, unless
; /D= names another. Clobbers $R0 and $R1.
Function FindLegacyInstall
  StrCpy $LegacyDir ""
  ReadRegStr $R0 HKCU "${LEGACY_SETTINGS_KEY}" "InstallDir"
  ${If} $R0 == ""
    Return
  ${EndIf}
  ${If} $R0 == "${LEGACY_DEFAULT_DIR}"
    StrCpy $LegacyDir "$R0"
    Return
  ${EndIf}
  ; A current install already chose its folder through InstallDirRegKey, and
  ; /D= leaves $INSTDIR off the default: either one wins over the old folder.
  ReadRegStr $R1 HKCU "${SETTINGS_KEY}" "InstallDir"
  ${If} $R1 == ""
  ${AndIf} $INSTDIR == "${DEFAULT_DIR}"
    StrCpy $INSTDIR "$R0"
  ${EndIf}
FunctionEnd

!macro MoveFontRecord FILE
  ClearErrors
  ReadRegStr $R0 HKCU "${LEGACY_FONTS_KEY}" "${FILE}"
  ${IfNot} ${Errors}
    WriteRegStr HKCU "${GAIA_FONTS_KEY}" "${FILE}" "$R0"
  ${EndIf}
!macroend

; Moves an install made under the legacy ids onto the current ones: the record
; of which fonts are ours, then its files, PATH entry, Installed-apps entry and
; keys. Its own uninstaller is not run -- it would edit PATH while this does.
Function MigrateLegacyInstall
  !insertmacro MoveFontRecord "IBMPlexMono-Regular.ttf"
  !insertmacro MoveFontRecord "IBMPlexMono-Bold.ttf"
  !insertmacro MoveFontRecord "IBMPlexMono-Italic.ttf"
  !insertmacro MoveFontRecord "IBMPlexMono-BoldItalic.ttf"
  ${If} $LegacyDir != ""
  ${AndIf} $LegacyDir != $INSTDIR
    DetailPrint "Moving GAIA Terminal UI from $LegacyDir to $INSTDIR."
    Delete "$LegacyDir\${TUI_EXE}"
    Delete "$LegacyDir\${LEGACY_TUI_EXE}"
    Delete "$LegacyDir\${AGENT_EXE}"
    Delete "$LegacyDir\${CORE_EXE}"
    RMDir /r "$LegacyDir\_internal"
    Delete "$LegacyDir\LICENSE.md"
    Delete "$LegacyDir\gaia.ico"
    Delete "$LegacyDir\${FONT_LICENSE}"
    Delete "$LegacyDir\Uninstall.exe"
    ; Without /r: anything the user put there stays, and so does the folder.
    RMDir "$LegacyDir"
    ${If} ${FileExists} "$LegacyDir\*.*"
      DetailPrint "Left $LegacyDir in place: it still holds files. Delete it by hand once you no longer need them."
    ${EndIf}
    Call RemoveLegacyFromUserPath
  ${EndIf}
  DeleteRegKey HKCU "${LEGACY_UNINST_KEY}"
  DeleteRegKey HKCU "${LEGACY_SETTINGS_KEY}"
FunctionEnd

Function RemoveLegacyFromUserPath
  Call ReadUserPath
  ; A PATH too long to read whole is one a rewrite would destroy.
  ${If} $R0 == 1
    DetailPrint "Your user PATH is longer than Setup can hold - leaving it untouched. Remove $LegacyDir from it by hand."
    MessageBox MB_OK|MB_ICONEXCLAMATION \
      "GAIA Terminal UI moved to $INSTDIR, but your PATH still lists its old folder:$\r$\n$\r$\n$LegacyDir$\r$\n$\r$\nIt is too long for Setup to edit without losing entries, so remove that one line by hand." \
      /SD IDOK
    Return
  ${EndIf}
  StrCpy $R2 "$LegacyDir"
  Call PathSegmentPresent
  ${If} $R0 != 1
    Return
  ${EndIf}
  Call PathWithoutSegment
  ${If} $R0 == ""
    DeleteRegValue HKCU "Environment" "Path"
  ${Else}
    WriteRegExpandStr HKCU "Environment" "Path" "$R0"
  ${EndIf}
  !insertmacro BroadcastEnvChange
  DetailPrint "Removed $LegacyDir from your PATH."
FunctionEnd

; ─── Terminal profile: font, Windows Terminal fragment, shortcuts ──────────

; Per-user font install: no admin, nothing under C:\Windows\Fonts. A face the
; user already has (per-user or machine-wide) is left alone and not recorded,
; so the uninstaller never removes it.
Function ShouldInstallFont
  ; in : $R8 = file name, $R9 = registry value name ("<full name> (TrueType)")
  ; out: $R0 = 1 install it, 0 leave it
  ; clobbers $R1
  ClearErrors
  ReadRegStr $R1 HKCU "${GAIA_FONTS_KEY}" "$R8"
  ${IfNot} ${Errors}
    ; Ours from an earlier install. Windows Terminal holds an open font file, and
    ; the pinned bytes are identical, so an in-use copy is kept rather than
    ; failing the upgrade on it.
    ${If} ${FileExists} "${USER_FONTS_DIR}\$R8"
      ClearErrors
      FileOpen $R1 "${USER_FONTS_DIR}\$R8" a
      ${If} ${Errors}
        DetailPrint "$R8 is in use - keeping the copy this setup installed earlier."
        StrCpy $R0 0
        Return
      ${EndIf}
      FileClose $R1
    ${EndIf}
    StrCpy $R0 1
    Return
  ${EndIf}
  StrCpy $R0 0
  ClearErrors
  ReadRegStr $R1 HKCU "${FONTS_REG}" "$R9"
  ${IfNot} ${Errors}
    DetailPrint "$R9 is already installed for this user - leaving it as it is."
    Return
  ${EndIf}
  ClearErrors
  ReadRegStr $R1 HKLM "${FONTS_REG}" "$R9"
  ${IfNot} ${Errors}
    DetailPrint "$R9 is already installed for all users - leaving it as it is."
    Return
  ${EndIf}
  ${If} ${FileExists} "$FONTS\$R8"
    DetailPrint "$R8 is already in the Windows fonts folder - leaving it as it is."
    Return
  ${EndIf}
  ; In the per-user folder but registered nowhere: no font Windows offers, so
  ; it is replaced and registered rather than left as an unusable stray.
  ${If} ${FileExists} "${USER_FONTS_DIR}\$R8"
    ClearErrors
    FileOpen $R1 "${USER_FONTS_DIR}\$R8" a
    ${If} ${Errors}
      DetailPrint "$R8 is in your fonts folder but unregistered and in use - close Windows Terminal and run Setup again to install it."
      Return
    ${EndIf}
    FileClose $R1
  ${EndIf}
  StrCpy $R0 1
FunctionEnd

!macro InstallFontFace FILE FULL_NAME
  StrCpy $R8 "${FILE}"
  StrCpy $R9 "${FULL_NAME} (TrueType)"
  Call ShouldInstallFont
  ${If} $R0 == 1
    SetOutPath "${USER_FONTS_DIR}"
    File "${FONTS_DIR}\${FILE}"
    WriteRegStr HKCU "${FONTS_REG}" "${FULL_NAME} (TrueType)" "${USER_FONTS_DIR}\${FILE}"
    WriteRegStr HKCU "${GAIA_FONTS_KEY}" "${FILE}" "${FULL_NAME} (TrueType)"
    ; Makes the face usable now rather than after the next sign-in.
    System::Call 'gdi32::AddFontResourceW(w "${USER_FONTS_DIR}\${FILE}") i .r0'
    ${If} $0 == 0
      DetailPrint "Installed font ${FULL_NAME} for this user; it becomes available after you next sign in."
    ${Else}
      DetailPrint "Installed font ${FULL_NAME} for this user."
    ${EndIf}
  ${EndIf}
!macroend

; Writes $R3 to the open handle $R1 as UTF-8. FileWrite would write the ANSI
; code page, and Windows Terminal rejects a fragment that is not UTF-8 -- which
; any non-ASCII user name in the install path would produce.
Function WriteUtf8
  ClearErrors
  System::Call 'kernel32::WideCharToMultiByte(i 65001, i 0, w R3, i -1, p 0, i 0, p 0, p 0) i .r5'
  ${If} $5 <= 0
    SetErrors
    Return
  ${EndIf}
  System::Alloc $5
  Pop $6
  System::Call 'kernel32::WideCharToMultiByte(i 65001, i 0, w R3, i -1, p r6, i r5, p 0, p 0) i .r5'
  ; Drop the terminating NUL the -1 length counted.
  IntOp $5 $5 - 1
  System::Call 'kernel32::WriteFile(p R1, p r6, i r5, *i .r7, p 0) i .r8'
  System::Free $6
  ${If} $8 == 0
  ${OrIf} $7 != $5
    SetErrors
  ${EndIf}
FunctionEnd

; out: error flag set when the fragment could not be written whole.
Function WriteTerminalFragment
  ; A JSON string needs every backslash in the path doubled.
  ${WordReplace} "$INSTDIR" "\" "\\" "+" $R2
  SetOutPath "$PLUGINSDIR"
  File "/oname=wt-fragment.json" "${__FILEDIR__}\wt-fragment.json"
  CreateDirectory "${WT_FRAGMENT_DIR}"
  ClearErrors
  FileOpen $R0 "$PLUGINSDIR\wt-fragment.json" r
  ${If} ${Errors}
    Return
  ${EndIf}
  FileOpen $R1 "${WT_FRAGMENT_DIR}\${WT_FRAGMENT_FILE}" w
  ${If} ${Errors}
    FileClose $R0
    SetErrors
    Return
  ${EndIf}
  StrCpy $R4 0
  ${Do}
    ClearErrors
    FileRead $R0 $R3
    ${If} ${Errors}
      ${Break}
    ${EndIf}
    ${WordReplace} "$R3" "__GAIA_INSTDIR__" "$R2" "+" $R3
    ; WordReplace flags "no match", which is every line but two.
    ClearErrors
    Call WriteUtf8
    ${If} ${Errors}
      StrCpy $R4 1
      ${Break}
    ${EndIf}
  ${Loop}
  FileClose $R0
  FileClose $R1
  ClearErrors
  ${If} $R4 == 1
    Delete "${WT_FRAGMENT_DIR}\${WT_FRAGMENT_FILE}"
    SetErrors
  ${EndIf}
FunctionEnd

; out: $R0 = path to wt.exe, or "" when Windows Terminal is not installed
Function FindWindowsTerminal
  ; The Store build exposes wt.exe as an app execution alias here.
  StrCpy $R0 "$LOCALAPPDATA\Microsoft\WindowsApps\wt.exe"
  ${If} ${FileExists} "$R0"
    Return
  ${EndIf}
  SearchPath $R0 "wt.exe"
FunctionEnd

Function LaunchDesktopApp
  ${If} $UiDir != ""
    Exec '"$UiDir\$UiExe"'
  ${EndIf}
FunctionEnd

; The way the terminal's shortcuts open it.
Function LaunchTerminal
  ${If} $LaunchExe != ""
    Exec '"$LaunchExe" $LaunchArgs'
  ${EndIf}
FunctionEnd

; Unchecked as well as hidden: MUI reads the check state, not the visibility.
Function FinishShow
  ${If} $UiDir == ""
    SendMessage $mui.FinishPage.Run ${BM_SETCHECK} ${BST_UNCHECKED} 0
    ShowWindow $mui.FinishPage.Run ${SW_HIDE}
  ${EndIf}
  ${If} $LaunchExe == ""
    SendMessage $mui.FinishPage.ShowReadme ${BM_SETCHECK} ${BST_UNCHECKED} 0
    ShowWindow $mui.FinishPage.ShowReadme ${SW_HIDE}
  ${EndIf}
FunctionEnd

Section "-Terminal profile" SecTerminalProfile
  !insertmacro InstallFontFace "IBMPlexMono-Regular.ttf"    "IBM Plex Mono"
  !insertmacro InstallFontFace "IBMPlexMono-Bold.ttf"       "IBM Plex Mono Bold"
  !insertmacro InstallFontFace "IBMPlexMono-Italic.ttf"     "IBM Plex Mono Italic"
  !insertmacro InstallFontFace "IBMPlexMono-BoldItalic.ttf" "IBM Plex Mono Bold Italic"
  SendMessage ${HWND_BROADCAST} ${WM_FONTCHANGE} 0 0 /TIMEOUT=5000
  SetOutPath "$INSTDIR"

  ; Written even without Windows Terminal: it is inert until WT is installed,
  ; and then the GAIA profile simply appears.
  StrCpy $R5 1
  Call WriteTerminalFragment
  ${If} ${Errors}
    StrCpy $R5 0
  ${EndIf}
  ; Shortcuts take $OUTDIR as their start-in folder, and the function left it on $PLUGINSDIR.
  SetOutPath "$INSTDIR"
  ${If} $R5 == 0
    DetailPrint "Could not write the Windows Terminal profile to ${WT_FRAGMENT_DIR}\${WT_FRAGMENT_FILE}."
    ; /SD IDOK, or a silent install blocks forever on a dialog nobody can see.
    MessageBox MB_OK|MB_ICONEXCLAMATION \
      "GAIA is installed, but Setup could not write its Windows Terminal profile to:$\r$\n$\r$\n${WT_FRAGMENT_DIR}\${WT_FRAGMENT_FILE}$\r$\n$\r$\nThe shortcuts will run gaia-cli in the default console instead. Check that folder is writable, then run Setup again." \
      /SD IDOK
  ${Else}
    DetailPrint "Added the GAIA profile to Windows Terminal (${WT_FRAGMENT_DIR}\${WT_FRAGMENT_FILE})."
  ${EndIf}

  ; ── Shortcuts ──
  ; cobra's Explorer guard is disabled in gaia-cli (tui/internal/cli/root.go);
  ; left at its default, a shortcut that runs it directly would print "This is
  ; a command line tool" and exit, because a shortcut launches via Explorer.
  Call FindWindowsTerminal
  ${If} $R0 != ""
  ${AndIf} $R5 == 1
    StrCpy $LaunchExe "$R0"
    StrCpy $LaunchArgs '-p "${WT_PROFILE_GUID}"'
    DetailPrint "Shortcuts open GAIA in Windows Terminal with the GAIA profile."
  ${Else}
    StrCpy $LaunchExe "$INSTDIR\${TUI_EXE}"
    StrCpy $LaunchArgs ""
    ${If} $R0 == ""
      ; Explicit, not a fallback: the console host cannot load a WT profile.
      DetailPrint "Windows Terminal is not installed - shortcuts run gaia-cli in the default console, without the GAIA font and colours. Install Windows Terminal and re-run Setup to use the GAIA profile."
    ${Else}
      DetailPrint "Shortcuts run gaia-cli in the default console because the Windows Terminal profile could not be written."
    ${EndIf}
  ${EndIf}
  ; Shortcuts under the old name would sit beside the new ones after an upgrade.
  Delete "$SMPROGRAMS\GAIA\${LEGACY_PRODUCT_NAME}.lnk"
  Delete "$SMPROGRAMS\GAIA\Uninstall ${LEGACY_PRODUCT_NAME}.lnk"
  Delete "$DESKTOP\${LEGACY_PRODUCT_NAME}.lnk"
  CreateDirectory "$SMPROGRAMS\GAIA"
  CreateShortcut "$SMPROGRAMS\GAIA\${PRODUCT_NAME}.lnk" "$LaunchExe" "$LaunchArgs" "$INSTDIR\gaia.ico" 0
  CreateShortcut "$SMPROGRAMS\GAIA\Uninstall ${PRODUCT_NAME}.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortcut "$DESKTOP\${PRODUCT_NAME}.lnk" "$LaunchExe" "$LaunchArgs" "$INSTDIR\gaia.ico" 0
SectionEnd

!macro RefusePathEdit
  DetailPrint "Leaving your user PATH untouched - Setup cannot edit it safely."
  ; /SD IDOK, or a silent install (/S, GPO, SCCM) blocks forever on a dialog
  ; nobody can see.
  MessageBox MB_OK|MB_ICONEXCLAMATION \
    "GAIA is installed, but Setup could not safely update your PATH: it is longer than the 1023 characters this installer can hold, and rewriting it would lose the rest.$\r$\n$\r$\nAdd this folder to your PATH by hand to run gaia-cli from any terminal:$\r$\n$\r$\n$INSTDIR" \
    /SD IDOK
!macroend

Function AddToUserPath
  Call ReadUserPath
  ${If} $R0 == 1
    !insertmacro RefusePathEdit
    Return
  ${EndIf}

  StrCpy $R2 "$INSTDIR"
  Call PathSegmentPresent
  ${If} $R0 == 1
    DetailPrint "$INSTDIR is already on your PATH."
    Return
  ${EndIf}

  ; The APPENDED string has to fit too. StrCpy truncates at
  ; ${NSIS_MAX_STRLEN} without complaint, so a PATH that reads back fine can
  ; still lose its tail on the way out. +1 for the ";" separator.
  StrLen $R3 $R1
  StrLen $R5 "$INSTDIR"
  IntOp $R3 $R3 + $R5
  IntOp $R3 $R3 + 1
  ${If} $R3 >= ${NSIS_MAX_STRLEN}
    !insertmacro RefusePathEdit
    Return
  ${EndIf}

  ${If} $R1 == ""
    StrCpy $R4 "$INSTDIR"
  ${Else}
    StrCpy $R4 "$R1;$INSTDIR"
  ${EndIf}
  ; REG_EXPAND_SZ: a user PATH commonly contains %USERPROFILE% and friends, and
  ; rewriting it as a plain string would freeze those at today's values.
  WriteRegExpandStr HKCU "Environment" "Path" "$R4"
  !insertmacro BroadcastEnvChange
  DetailPrint "Added $INSTDIR to your PATH (open a new terminal to pick it up)."
FunctionEnd

; Last section: a component that failed after the others installed must still
; show in the exit code, or a silent install reports success.
Section "-Report" SecReport
  ${If} $Failed == 1
    SetErrorLevel ${EXIT_PARTIAL}
  ${EndIf}
SectionEnd

; ─── Component selection ───────────────────────────────────────────────────

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecUI} "GAIA Agent UI, the desktop app: a window with chat, your documents and files, and every tool call shown as it runs. Adds a GAIA shortcut to the desktop and Start menu."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecMain} "GAIA Terminal UI (gaia-cli): the same agent in your terminal, on your PATH, with a GAIA profile for Windows Terminal. Adds a GAIA Terminal UI shortcut to the desktop and Start menu."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

!macro RefuseUsage MSG
  ; /SD IDOK: under /S the exit code is the message.
  MessageBox MB_OK|MB_ICONSTOP "${MSG}$\r$\n$\r$\nUse /COMPONENTS=ui,tui, /COMPONENTS=ui or /COMPONENTS=tui. Nothing was installed." /SD IDOK
  SetErrorLevel ${EXIT_USAGE}
  Quit
!macroend

; in : $R3 = the value after /COMPONENTS=
; out: $R0 = 1 when the terminal was asked for, $R1 = 1 when the desktop app was
Function ParseComponents
  StrCpy $R0 0
  StrCpy $R1 0
  StrCpy $R4 "$R3,"
  ${Do}
    ${If} $R4 == ""
      ${Break}
    ${EndIf}
    StrCpy $R5 ""
    ${Do}
      StrCpy $R6 $R4 1
      StrCpy $R4 $R4 "" 1
      ${If} $R6 == ","
        ${Break}
      ${EndIf}
      StrCpy $R5 "$R5$R6"
    ${Loop}
    ; == is case-insensitive in LogicLib, so TUI and Ui are accepted too.
    ${If} $R5 == "tui"
      StrCpy $R0 1
    ${ElseIf} $R5 == "ui"
      StrCpy $R1 1
    ${ElseIf} $R5 != ""
      !insertmacro RefuseUsage "Unknown component '$R5' in /COMPONENTS=$R3."
    ${EndIf}
  ${Loop}
  ${If} $R0 == 0
  ${AndIf} $R1 == 0
    !insertmacro RefuseUsage "/COMPONENTS= must name at least one component."
  ${EndIf}
FunctionEnd

; out: $R0 = 1 when the desktop app is installed for all users (HKLM), which a
;      per-user setup cannot update without leaving a second copy beside it.
;      Clobbers $R9 only.
Function HasAllUsersUi
  StrCpy $R0 0
  ReadRegStr $R9 HKLM "${UI_INSTALL_KEY}" "InstallLocation"
  ${If} $R9 != ""
    StrCpy $R0 1
  ${EndIf}
FunctionEnd

Function .onInit
  ; $PLUGINSDIR is where the desktop app setup is unpacked, and it does not
  ; exist until something asks for it. MUI2 alone never does. Without it
  ; SetOutPath lands on "" and the desktop app install fails for every user.
  InitPluginsDir
  ; electron-builder writes the desktop app's all-users key in the 64-bit view;
  ; a 32-bit NSIS process would otherwise read WOW6432Node and never see it.
  ${If} ${RunningX64}
    SetRegView 64
  ${EndIf}
  StrCpy $Failed 0
  StrCpy $UiDir ""
  Call FindLegacyInstall

  ; Its files, not just its keys: a folder deleted by hand leaves keys behind
  ; and an uninstaller that cannot run, which must not block Setup forever.
  ReadRegStr $R0 HKCU "${DEV_SETTINGS_KEY}" "InstallDir"
  ${If} $R0 == ""
    ReadRegStr $R0 HKCU "${DEV_UNINST_KEY}" "InstallLocation"
  ${EndIf}
  ; A developer build from before the terminal became gaia-cli has gaia-tui.exe.
  ${If} $R0 != ""
  ${AndIfNot} ${FileExists} "$R0\${TUI_EXE}"
  ${AndIfNot} ${FileExists} "$R0\${LEGACY_TUI_EXE}"
    StrCpy $R0 ""
  ${EndIf}
  ${If} $R0 != ""
    ; /SD IDOK: under /S the exit code is the message.
    MessageBox MB_OK|MB_ICONSTOP \
      "A GAIA developer build is installed (Installed apps: GAIA).$\r$\n$\r$\nInstalled beside it, GAIA would have two gaia-cli programs on your PATH and two GAIA entries in Installed apps. Uninstall it from Settings > Apps > Installed apps, then run Setup again.$\r$\n$\r$\nNothing was installed." \
      /SD IDOK
    SetErrorLevel ${EXIT_CONFLICT}
    Quit
  ${EndIf}

  ; Start from what is installed, so re-running Setup -- or a silent upgrade --
  ; updates what the user has rather than adding what they did not choose. A
  ; fresh machine gets both. An all-users desktop app is not ours to update.
  ReadRegStr $R2 HKCU "${SETTINGS_KEY}" "InstallDir"
  ${If} $R2 == ""
    ReadRegStr $R2 HKCU "${LEGACY_SETTINGS_KEY}" "InstallDir"
  ${EndIf}
  ReadRegStr $R3 HKCU "${UI_INSTALL_KEY}" "InstallLocation"
  StrCpy $R0 0
  StrCpy $R1 0
  ${If} $R2 != ""
    StrCpy $R0 1
  ${EndIf}
  ${If} $R3 != ""
    StrCpy $R1 1
  ${EndIf}
  ${If} $R0 == 0
  ${AndIf} $R1 == 0
    Call HasAllUsersUi
    IntOp $R1 $R0 ^ 1
    StrCpy $R0 1
  ${EndIf}

  ${GetParameters} $R2
  ClearErrors
  ${GetOptions} $R2 "/COMPONENTS=" $R3
  ${IfNot} ${Errors}
    Call ParseComponents
  ${EndIf}

  ${If} $R0 == 1
    !insertmacro SelectSection ${SecMain}
  ${Else}
    !insertmacro UnselectSection ${SecMain}
  ${EndIf}
  ${If} $R1 == 1
    !insertmacro SelectSection ${SecUI}
  ${Else}
    !insertmacro UnselectSection ${SecUI}
  ${EndIf}
  Call SyncHiddenSections
FunctionEnd

; The terminal profile belongs to the terminal: it runs only when that does.
Function SyncHiddenSections
  ${If} ${SectionIsSelected} ${SecMain}
    !insertmacro SelectSection ${SecTerminalProfile}
  ${Else}
    !insertmacro UnselectSection ${SecTerminalProfile}
  ${EndIf}
FunctionEnd

Function UpdateNextButton
  GetDlgItem $0 $HWNDPARENT 1
  ${If} ${SectionIsSelected} ${SecUI}
  ${OrIf} ${SectionIsSelected} ${SecMain}
    EnableWindow $0 1
  ${Else}
    EnableWindow $0 0
  ${EndIf}
FunctionEnd

Function .onSelChange
  Call SyncHiddenSections
  Call UpdateNextButton
FunctionEnd

Function ComponentsShow
  Call UpdateNextButton
FunctionEnd

; Next is already disabled with nothing chosen; this is the second lock, for
; the keyboard and anything else that reaches the page's leave callback.
Function ComponentsLeave
  ${IfNot} ${SectionIsSelected} ${SecUI}
  ${AndIfNot} ${SectionIsSelected} ${SecMain}
    MessageBox MB_OK|MB_ICONEXCLAMATION "Choose the desktop app, the terminal, or both."
    Abort
  ${EndIf}
  ${If} ${SectionIsSelected} ${SecUI}
    Call HasAllUsersUi
    ${If} $R0 == 1
      MessageBox MB_OK|MB_ICONEXCLAMATION \
        "The GAIA desktop app is installed for all users on this PC, and this Setup installs it for your account only - that would leave two copies.$\r$\n$\r$\nUntick the desktop app here, or uninstall the all-users copy first (Settings > Apps > Installed apps, as an administrator)."
      Abort
    ${EndIf}
  ${EndIf}
FunctionEnd

Function DirectoryPre
  ${IfNot} ${SectionIsSelected} ${SecMain}
    Abort
  ${EndIf}
FunctionEnd

; The same refusals the components page makes, again here because /S never
; shows that page. Then the running-program checks, for what will be replaced.
Function Preflight
  ${If} ${SectionIsSelected} ${SecUI}
    Call HasAllUsersUi
    ${If} $R0 == 1
      DetailPrint "The desktop app is installed for all users - Setup cannot update it per-user."
      MessageBox MB_OK|MB_ICONSTOP \
        "The GAIA desktop app is installed for all users on this PC, and this Setup installs it for your account only - that would leave two copies.$\r$\n$\r$\nRun Setup without the desktop app (/COMPONENTS=tui), or uninstall the all-users copy first. Nothing was changed." \
        /SD IDOK
      SetErrorLevel ${EXIT_CONFLICT}
      Abort "The desktop app is installed for all users - nothing was changed."
    ${EndIf}
    ReadRegStr $R7 HKCU "${UI_INSTALL_KEY}" "InstallLocation"
    ${If} $R7 != ""
      StrCpy $R8 "${UI_EXE}"
      Call AbortIfRunning
      StrCpy $R8 "${LEGACY_UI_EXE}"
      Call AbortIfRunning
    ${EndIf}
  ${EndIf}
  ${If} ${SectionIsSelected} ${SecMain}
    ; The daemon runs this gaia.exe and has no window to close, so stop it here.
    Call StopDaemon
    StrCpy $R7 "$INSTDIR"
    StrCpy $R8 "${TUI_EXE}"
    Call AbortIfRunning
    StrCpy $R8 "${LEGACY_TUI_EXE}"
    Call AbortIfRunning
    StrCpy $R8 "${AGENT_EXE}"
    Call AbortIfRunning
    StrCpy $R8 "${NATIVE_AGENT_EXE}"
    Call AbortIfRunning
    StrCpy $R8 "${CORE_EXE}"
    Call AbortIfRunning
    ; An upgrade empties the legacy folder too, so what runs from there counts.
    ${If} $LegacyDir != ""
    ${AndIf} $LegacyDir != $INSTDIR
      Call StopLegacyDaemon
      StrCpy $R7 "$LegacyDir"
      StrCpy $R8 "${TUI_EXE}"
      Call AbortIfRunning
      StrCpy $R8 "${LEGACY_TUI_EXE}"
      Call AbortIfRunning
      StrCpy $R8 "${AGENT_EXE}"
      Call AbortIfRunning
      StrCpy $R8 "${CORE_EXE}"
      Call AbortIfRunning
    ${EndIf}
  ${EndIf}
FunctionEnd

; Stops the GAIA daemon (and the agents it runs) through the gaia.exe in DIR,
; which it runs from. A failure is logged; AbortIfRunning then says the file is
; still in use.
!macro STOP_DAEMON_BODY DIR
  ${If} ${FileExists} "${DIR}\${CORE_EXE}"
    DetailPrint "Stopping the GAIA daemon and its agents"
    ; gaia prints emoji, which the captured pipe's code page can't encode.
    System::Call 'Kernel32::SetEnvironmentVariable(t "PYTHONIOENCODING", t "utf-8")i'
    nsExec::ExecToLog /TIMEOUT=120000 '"${DIR}\${CORE_EXE}" daemon stop'
    Pop $0
    ; 3: the daemon stopped; only GAIA's Lemonade Server did not.
    ${If} $0 == 3
      DetailPrint "The GAIA daemon stopped, but GAIA's Lemonade Server did not."
    ${ElseIf} $0 != 0
      DetailPrint "Could not stop the GAIA daemon (gaia daemon stop returned $0)."
    ${EndIf}
  ${EndIf}
!macroend

Function StopDaemon
  Push $0
  !insertmacro STOP_DAEMON_BODY "$INSTDIR"
  Pop $0
FunctionEnd

Function StopLegacyDaemon
  Push $0
  !insertmacro STOP_DAEMON_BODY "$LegacyDir"
  Pop $0
FunctionEnd

Function un.StopDaemon
  Push $0
  !insertmacro STOP_DAEMON_BODY "$INSTDIR"
  Pop $0
FunctionEnd

; ─── Uninstall ─────────────────────────────────────────────────────────────

; Removes a face only when this setup, or one under the legacy ids, recorded
; installing it.
!macro UninstallFontFace FILE FULL_NAME
  ClearErrors
  ReadRegStr $R0 HKCU "${GAIA_FONTS_KEY}" "${FILE}"
  ${If} ${Errors}
    ClearErrors
    ReadRegStr $R0 HKCU "${LEGACY_FONTS_KEY}" "${FILE}"
  ${EndIf}
  ${IfNot} ${Errors}
    System::Call 'gdi32::RemoveFontResourceW(w "${USER_FONTS_DIR}\${FILE}") i .r0'
    Delete "${USER_FONTS_DIR}\${FILE}"
    ; Registration goes only with the file, so a face still in use stays a
    ; working installed font rather than an unregistered stray.
    ${If} ${FileExists} "${USER_FONTS_DIR}\${FILE}"
      DetailPrint "${FULL_NAME} is still installed - Windows Terminal has it open. Close Windows Terminal, then remove it from Settings > Personalization > Fonts."
    ${Else}
      DeleteRegValue HKCU "${FONTS_REG}" "${FULL_NAME} (TrueType)"
      DetailPrint "Removed font ${FULL_NAME}."
    ${EndIf}
  ${EndIf}
!macroend

Section "Uninstall"
  Call un.StopDaemon
  Delete "$INSTDIR\${TUI_EXE}"
  Delete "$INSTDIR\${LEGACY_TUI_EXE}"
  Delete "$INSTDIR\${AGENT_EXE}"
  Delete "$INSTDIR\${NATIVE_AGENT_EXE}"
  Delete "$INSTDIR\${AGENT_RECORD}"
  Delete "$INSTDIR\${CORE_EXE}"
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\LICENSE.md"
  Delete "$INSTDIR\gaia.ico"
  Delete "$INSTDIR\${FONT_LICENSE}"

  ; Before the GAIA key is deleted: it records which faces are ours to remove.
  !insertmacro UninstallFontFace "IBMPlexMono-Regular.ttf"    "IBM Plex Mono"
  !insertmacro UninstallFontFace "IBMPlexMono-Bold.ttf"       "IBM Plex Mono Bold"
  !insertmacro UninstallFontFace "IBMPlexMono-Italic.ttf"     "IBM Plex Mono Italic"
  !insertmacro UninstallFontFace "IBMPlexMono-BoldItalic.ttf" "IBM Plex Mono Bold Italic"
  SendMessage ${HWND_BROADCAST} ${WM_FONTCHANGE} 0 0 /TIMEOUT=5000

  Delete "${WT_FRAGMENT_DIR}\${WT_FRAGMENT_FILE}"
  RMDir  "${WT_FRAGMENT_DIR}"

  ; The original Uninstall.exe is still exiting here and Windows will not delete
  ; a running image, so a single Delete loses that race. Not /REBOOTOK either:
  ; that needs HKLM rights this per-user installer does not have, so it would
  ; no-op silently and promise a removal that never happens.
  StrCpy $R9 0
  ${Do}
    ClearErrors
    Delete "$INSTDIR\Uninstall.exe"
    ${IfNot} ${FileExists} "$INSTDIR\Uninstall.exe"
      ${Break}
    ${EndIf}
    IntOp $R9 $R9 + 1
    ${If} $R9 >= 20
      DetailPrint "Could not delete $INSTDIR\Uninstall.exe - it is still in use. Everything else is removed; delete that one file by hand."
      ${Break}
    ${EndIf}
    Sleep 250
  ${Loop}
  ; RMDir without /r: removes the directory only when it is empty, so anything
  ; the user put there is left alone rather than deleted on their behalf.
  RMDir "$INSTDIR"

  Delete "$SMPROGRAMS\GAIA\${PRODUCT_NAME}.lnk"
  Delete "$SMPROGRAMS\GAIA\Uninstall ${PRODUCT_NAME}.lnk"
  Delete "$SMPROGRAMS\GAIA\${LEGACY_PRODUCT_NAME}.lnk"
  Delete "$SMPROGRAMS\GAIA\Uninstall ${LEGACY_PRODUCT_NAME}.lnk"
  RMDir  "$SMPROGRAMS\GAIA"
  Delete "$DESKTOP\${PRODUCT_NAME}.lnk"
  Delete "$DESKTOP\${LEGACY_PRODUCT_NAME}.lnk"

  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "${SETTINGS_KEY}"
  ; Whatever an install under the legacy ids left; harmless when absent.
  DeleteRegKey HKCU "${LEGACY_UNINST_KEY}"
  DeleteRegKey HKCU "${LEGACY_SETTINGS_KEY}"
  DeleteRegKey /ifempty HKCU "Software\GAIA"

  Call un.RemoveFromUserPath

  ; Lemonade Server is not uninstalled here. GAIA's own copy lives in ~/.gaia, so
  ; it goes only if the user agrees to delete that below; a system Lemonade an
  ; older setup added stays. Same contract as installer/nsis/installer.nsh.

  ; Optional cleanup deletes the entire shared GAIA home, including other
  ; installations' runtimes. Interactive and silent defaults preserve it.
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 \
    "Delete ALL files in $PROFILE\.gaia?$\r$\n$\r$\nThis includes chats, documents, custom agents, skills, connector sign-ins and permissions, memory, MCP server settings, config, logs, and shared Python and terminal runtimes.$\r$\n$\r$\nOther GAIA installations using this folder will stop working. This cannot be undone. Choose No to keep everything." \
    /SD IDNO IDNO +2
  RMDir /r "$PROFILE\.gaia"
SectionEnd

Function un.RemoveFromUserPath
  Call un.ReadUserPath
  ; Same refusal as the installer, and for the same reason: a PATH too long to
  ; read whole is one that a rewrite would destroy.
  ${If} $R0 == 1
    DetailPrint "Your user PATH is longer than Setup can hold - leaving it untouched. Remove $INSTDIR from it by hand."
    MessageBox MB_OK|MB_ICONEXCLAMATION \
      "GAIA has been removed, but your PATH still lists:$\r$\n$\r$\n$INSTDIR$\r$\n$\r$\nIt is too long for Setup to edit without losing entries, so remove that one line by hand." \
      /SD IDOK
    Return
  ${EndIf}

  StrCpy $R2 "$INSTDIR"
  Call un.PathSegmentPresent
  ${If} $R0 != 1
    Return
  ${EndIf}

  Call un.PathWithoutSegment
  ${If} $R0 == ""
    DeleteRegValue HKCU "Environment" "Path"
  ${Else}
    WriteRegExpandStr HKCU "Environment" "Path" "$R0"
  ${EndIf}
  !insertmacro BroadcastEnvChange
  DetailPrint "Removed $INSTDIR from your PATH."
FunctionEnd
