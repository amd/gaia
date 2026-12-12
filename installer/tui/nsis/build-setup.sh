#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Build the one GAIA Windows setup -- desktop app, terminal, or both -- with
# standalone makensis.
#
# Mirrors the CLI of installer/tui/macos/build-pkg.sh and
# installer/tui/linux/build-packages.sh so the three read the same way.
#
#   build-setup.sh --version 0.23.0 \
#                  --payload dist/payload \
#                  --out dist \
#                  --fonts dist/fonts \
#                  --agent-ui-setup dist/gaia-agent-ui-0.23.0-x64-setup.exe
#
# --payload must already hold gaia-cli.exe, gaia-agent.exe, gaiacpp.exe,
# LICENSE.md and core/ (the frozen gaia: gaia.exe and its _internal folder).
# A gaia-agent.install.json there, which fetch_gaiapy.py writes, is installed
# beside gaia-agent.exe; without it GAIA's daemon refuses to start that agent.
# --fonts must hold the faces installer/tui/fetch_fonts.py staged and verified.
# --agent-ui-setup is the electron-builder setup for the desktop app component,
# as installer/tui/fetch_agent_ui_setup.py downloads it.
# Produces <out>/gaia-<version>-win-x64-setup.exe.

set -euo pipefail

usage() {
  cat >&2 <<'EOF'
usage: build-setup.sh --version <x.y.z[-rc.N]> --payload <dir> --out <dir> --fonts <dir> --agent-ui-setup <path>

  --version       version to stamp into the installer and its filename (x.y.z, or x.y.z-rc.N)
  --payload       directory holding gaia-cli.exe, gaia-agent.exe, gaiacpp.exe, LICENSE.md and core/
  --out           directory the setup .exe is written to
  --fonts         IBM Plex Mono faces staged by installer/tui/fetch_fonts.py
  --agent-ui-setup  gaia-agent-ui-<x.y.z>-x64-setup.exe, the desktop app component
  --icon          .ico to use (default: <repo>/src/gaia/img/gaia.ico)
EOF
  exit 2
}

die() {
  echo "build-setup.sh: $1" >&2
  shift
  for line in "$@"; do echo "  ${line}" >&2; done
  exit 1
}

VERSION="" PAYLOAD="" OUT="" ICON="" FONTS="" AGENT_UI_SETUP=""

# Each flag guards its own `shift 2`: without the guard a trailing --version
# makes shift fail, which under `set -e` aborts with no message at all.
while [ $# -gt 0 ]; do
  case "$1" in
    --version)      [ $# -ge 2 ] || die "--version requires a value." "Example: --version 0.23.0";                                 VERSION="$2";      shift 2 ;;
    --payload)      [ $# -ge 2 ] || die "--payload requires a value." "Example: --payload dist/payload";                           PAYLOAD="$2";      shift 2 ;;
    --out)          [ $# -ge 2 ] || die "--out requires a value." "Example: --out dist";                                           OUT="$2";          shift 2 ;;
    --fonts)        [ $# -ge 2 ] || die "--fonts requires a value." "Example: --fonts dist/fonts";                               FONTS="$2";        shift 2 ;;
    --agent-ui-setup) [ $# -ge 2 ] || die "--agent-ui-setup requires a value." "Example: --agent-ui-setup dist/gaia-agent-ui-0.23.0-x64-setup.exe"; AGENT_UI_SETUP="$2"; shift 2 ;;
    --icon)         [ $# -ge 2 ] || die "--icon requires a value." "Example: --icon src/gaia/img/gaia.ico";                        ICON="$2";         shift 2 ;;
    -h|--help)      usage ;;
    *) echo "build-setup.sh: unknown argument '$1'" >&2; usage ;;
  esac
done

missing=""
[ -n "${VERSION}" ]      || missing="${missing} --version"
[ -n "${PAYLOAD}" ]      || missing="${missing} --payload"
[ -n "${OUT}" ]          || missing="${missing} --out"
[ -n "${FONTS}" ]        || missing="${missing} --fonts"
[ -n "${AGENT_UI_SETUP}" ] || missing="${missing} --agent-ui-setup"
if [ -n "${missing}" ]; then
  echo "build-setup.sh: missing required argument(s):${missing}" >&2
  usage
fi

# VIProductVersion is four integers, so a release candidate gets its final's
# x.y.z.0 there -- the same numeric version electron-builder and gen-winres.sh
# give it -- and keeps its full version in the filename, strings and registry.
if ! [[ "${VERSION}" =~ ^([0-9]+\.[0-9]+\.[0-9]+)(-rc\.[1-9][0-9]*)?$ ]]; then
  die "--version '${VERSION}' is not a valid version." \
      "Expected MAJOR.MINOR.PATCH, or MAJOR.MINOR.PATCH-rc.N for a release candidate," \
      "e.g. 0.23.0 or 0.25.0-rc.2. Windows stores the setup's version as four" \
      "integers, so any other suffix or a 'v' prefix has no numeric form."
fi
VERSION_QUAD="${BASH_REMATCH[1]}.0"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../../.." && pwd)"
: "${ICON:=${REPO}/src/gaia/img/gaia.ico}"

# Every input checked before makensis runs, so a missing file is one clear
# message rather than an NSIS compile error pointing at a generated path.
for f in "${PAYLOAD}/gaia-cli.exe" "${PAYLOAD}/gaia-agent.exe" "${PAYLOAD}/gaiacpp.exe" "${PAYLOAD}/LICENSE.md" "${PAYLOAD}/core/gaia.exe"; do
  [ -f "${f}" ] || {
    echo "build-setup.sh: payload is incomplete -- '${f}' is missing." >&2
    echo "  --payload must hold gaia-cli.exe (cross-compiled from tui/), gaia-agent.exe" >&2
    echo "  (installer/tui/fetch_gaiapy.py --platform win-x64), gaiacpp.exe" >&2
    echo "  (installer/tui/fetch_gaiacpp.py stage --platform win-x64), the repo's LICENSE.md" >&2
    echo "  and core/, the gaia-core-win32-x64 build (.github/workflows/build_core.yml)." >&2
    exit 1
  }
done
[ -f "${ICON}" ] || { echo "build-setup.sh: icon '${ICON}' does not exist" >&2; exit 1; }
AGENT_RECORD="${PAYLOAD}/gaia-agent.install.json"
RECORD_DEFINE=()
if [ -f "${AGENT_RECORD}" ]; then
  want="$(sed -n 's/.*"sha256": *"\([0-9a-fA-F]\{64\}\)".*/\1/p' "${AGENT_RECORD}" | tr 'A-F' 'a-f')"
  actual="$(sha256sum "${PAYLOAD}/gaia-agent.exe" | cut -d' ' -f1)"
  if [ -z "${want}" ] || [ "${actual}" != "${want}" ]; then
    echo "build-setup.sh: ${PAYLOAD}/gaia-agent.exe does not match ${AGENT_RECORD}." >&2
    echo "  recorded ${want:-<no SHA-256>}" >&2
    echo "  actual   ${actual}" >&2
    echo "  GAIA's daemon would refuse to start it. Re-stage it with" >&2
    echo "  installer/tui/fetch_gaiapy.py --platform win-x64, which verifies it and writes the record." >&2
    exit 1
  fi
  RECORD_DEFINE=("-DSHIP_AGENT_RECORD=1")
else
  echo "build-setup.sh: WARNING - the payload has no gaia-agent.install.json, so GAIA's daemon will refuse this setup's gaia-agent.exe (fine for a stand-in, never for a release)" >&2
fi
# Every file the committed pin names, faces and licence -- not a directory
# listing, which would accept a staging dir missing one.
FONT_FILES="$(grep -oE '"filename": "[^"]+"' "${HERE}/../fonts/fonts.lock.json" | cut -d'"' -f4)"
[ -n "${FONT_FILES}" ] || { echo "build-setup.sh: no filenames found in installer/tui/fonts/fonts.lock.json" >&2; exit 1; }
for f in ${FONT_FILES}; do
  [ -f "${FONTS}/${f}" ] || {
    echo "build-setup.sh: --fonts '${FONTS}' has no ${f}." >&2
    echo "  Stage the pinned IBM Plex Mono faces first:" >&2
    echo "    python installer/tui/fetch_fonts.py --out ${FONTS}" >&2
    exit 1
  }
done

# The name carries the version the setup reports while installing it, and is
# what electron-builder.yml's artifactName produces -- anything else is not a
# desktop app setup.
UI_NAME="$(basename "${AGENT_UI_SETUP}")"
if ! [[ "${UI_NAME}" =~ ^gaia-agent-ui-([0-9]+\.[0-9]+\.[0-9]+(-rc\.[1-9][0-9]*)?)-x64-setup\.exe$ ]]; then
  die "--agent-ui-setup '${AGENT_UI_SETUP}' is not a desktop app setup." \
      "Expected gaia-agent-ui-<x.y.z[-rc.N]>-x64-setup.exe, as electron-builder names it." \
      "Download one with: python installer/tui/fetch_agent_ui_setup.py --release v<x.y.z> --out <dir>"
fi
AGENT_UI_VERSION="${BASH_REMATCH[1]}"
[ -f "${AGENT_UI_SETUP}" ] || die "--agent-ui-setup '${AGENT_UI_SETUP}' does not exist."
[ "$(head -c 2 "${AGENT_UI_SETUP}")" = "MZ" ] || die "--agent-ui-setup '${AGENT_UI_SETUP}' is not a Windows executable."

# GitHub's windows-latest ships NSIS at the first path; the second covers a
# local winget/choco install. Not found is an error, not a skip.
MAKENSIS="${MAKENSIS:-}"
if [ -z "${MAKENSIS}" ]; then
  for c in makensis "/c/Program Files (x86)/NSIS/makensis.exe" "/c/Program Files/NSIS/makensis.exe"; do
    if command -v "${c}" >/dev/null 2>&1; then MAKENSIS="${c}"; break; fi
  done
fi
[ -n "${MAKENSIS}" ] || {
  echo "build-setup.sh: makensis not found. Install NSIS (winget install NSIS.NSIS, or" >&2
  echo "  choco install nsis), or point MAKENSIS at it. Skipping the Windows installer is" >&2
  echo "  not an option -- a release that silently omits it looks green and ships nothing." >&2
  exit 1
}

mkdir -p "${OUT}"
OUTFILE_NAME="gaia-${VERSION}-win-x64-setup.exe"

# makensis is a native Windows binary and does not understand MSYS paths, so
# every path it receives goes through cygpath when one is available.
winpath() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi
}

# -WX: an NSIS warning is a shipped bug (an unreachable label, a define that
# expanded to nothing), and makensis exits 0 with one by default.
"${MAKENSIS}" -WX \
  "-DVERSION=${VERSION}" \
  "-DVERSION_QUAD=${VERSION_QUAD}" \
  "-DPAYLOAD_DIR=$(winpath "$(cd "${PAYLOAD}" && pwd)")" \
  "-DICON=$(winpath "${ICON}")" \
  "-DFONTS_DIR=$(winpath "$(cd "${FONTS}" && pwd)")" \
  "-DAGENT_UI_SETUP=$(winpath "$(cd "$(dirname "${AGENT_UI_SETUP}")" && pwd)/${UI_NAME}")" \
  "-DAGENT_UI_VERSION=${AGENT_UI_VERSION}" \
  "${RECORD_DEFINE[@]+"${RECORD_DEFINE[@]}"}" \
  "-DOUTFILE=$(winpath "$(cd "${OUT}" && pwd)")\\${OUTFILE_NAME}" \
  "$(winpath "${HERE}/gaia-setup.nsi")"

RESULT="${OUT}/${OUTFILE_NAME}"
[ -s "${RESULT}" ] || {
  echo "build-setup.sh: makensis exited 0 but ${RESULT} was not written." >&2
  exit 1
}
echo "built ${RESULT} ($(wc -c < "${RESULT}" | tr -d ' ') bytes, desktop app ${AGENT_UI_VERSION})"
