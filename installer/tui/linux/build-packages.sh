#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Build the Linux .deb and .rpm packages for the GAIA Terminal UI.
#
#   ./build-packages.sh --version <x.y.z|x.y.z-rc.N> --payload <dir> --out <dir>
#   ./build-packages.sh --version <x.y.z|x.y.z-rc.N> --print-package-version
#
# Produces BOTH of:
#   <out>/gaia_<version>_amd64.deb
#   <out>/gaia-<version>.x86_64.rpm
#
# A release candidate's file names keep its -rc.N, but the version INSIDE both
# packages is X.Y.Z~rc.N: dpkg and rpm sort a tilde before the bare version, so
# the final installs over its candidates as an upgrade.
#
# x86-64 only. Requires fpm and rpmbuild — see README.md for the container.
#
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd)"

readonly PKG_NAME="gaia"
readonly MAINTAINER="GAIA maintainers <gaia@amd.com>"
readonly VENDOR="Advanced Micro Devices, Inc."
readonly HOMEPAGE="https://amd-gaia.ai"
readonly LICENSE_NAME="MIT"
readonly DOC_DIR="usr/share/doc/gaia-cli"
readonly ICON_DIR="usr/share/icons/hicolor/256x256/apps"
readonly SUMMARY="AMD GAIA Terminal UI - local AI assistant"
# Not `readonly`: bash 3.2 rejects `readonly name=(...)`.
PAYLOAD_BINARIES=(gaia-cli gaia-agent)
# gaiacpp, the native agent a user can switch gaia-cli to, is packaged
# when the payload holds it. tui_installers.yml stages it wherever one is built,
# and its smoke test fails a package that should carry it and does not.
readonly NATIVE_AGENT="gaiacpp"
readonly AGENT_RECORD="gaia-agent.install.json"
# The frozen `gaia` core (installer/core/freeze.py): an executable and its
# _internal folder, installed together and linked onto PATH.
readonly CORE_DIR="usr/lib/gaia"
readonly PRERM_FILE="${SCRIPT_DIR}/prerm"

readonly DESKTOP_FILE="${SCRIPT_DIR}/gaia-tui.desktop"
readonly ICON_FILE="${SCRIPT_DIR}/gaia-cli.png"
readonly LICENSE_FILE="${REPO_ROOT}/LICENSE.md"

usage() {
    cat >&2 <<'EOF'
Usage: build-packages.sh --version <x.y.z|x.y.z-rc.N> --payload <dir> --out <dir> [--without-core]
       build-packages.sh --version <x.y.z|x.y.z-rc.N> --print-package-version

  --version   Release version: 1.4.0, or 1.4.0-rc.2 for a release candidate.
              The candidate's packages carry 1.4.0~rc.2, which sorts before 1.4.0.
  --payload   Directory containing the executables gaia-cli and gaia-agent, and
              core/, the frozen gaia (its executable and _internal folder).
              A gaiacpp there is packaged beside them.
  --out       Directory to write the .deb and .rpm into (created if absent).
  --without-core
              Build a package with no gaia core, as releases before it shipped
              one were. Only for rebuilding such a release's package in CI.
  --print-package-version
              Print the version the packages would carry, and build nothing.

To build, --version, --payload and --out are all required. Both packages are
always built; there is no flag to produce only one. See
installer/tui/linux/README.md.
EOF
}

die() {
    printf 'build-packages.sh: %s\n' "$1" >&2
    shift
    for line in "$@"; do
        printf '  %s\n' "$line" >&2
    done
    exit 1
}

# The record GAIA's daemon verifies gaia-agent against before starting it
# (gaia.daemon.sidecars.fetch.installer_verified_binary). fetch_gaiapy.py and
# gaiapy_rc_assets.py write it while staging; a payload without one is a
# stand-in agent, and its package's daemon refuses that agent.
check_agent_record() {
    local record="${PAYLOAD_DIR}/${AGENT_RECORD}" want actual
    want="$(sed -n 's/.*"sha256": *"\([0-9a-fA-F]\{64\}\)".*/\1/p' "$record" | tr 'A-F' 'a-f')"
    [ -n "$want" ] || die "${record} names no SHA-256." \
        "Re-stage gaia-agent with installer/tui/fetch_gaiapy.py, which writes the record."
    if command -v sha256sum >/dev/null 2>&1; then
        actual="$(sha256sum "${PAYLOAD_DIR}/gaia-agent" | cut -d' ' -f1)"
    else
        actual="$(shasum -a 256 "${PAYLOAD_DIR}/gaia-agent" | cut -d' ' -f1)"
    fi
    [ "$actual" = "$want" ] || die \
        "${PAYLOAD_DIR}/gaia-agent does not match ${record}." \
        "  recorded ${want}" "  actual   ${actual}" \
        "GAIA's daemon would refuse to start it. It was changed after staging; re-stage it" \
        "with installer/tui/fetch_gaiapy.py, which verifies it and writes the record."
}

# ── Arguments ───────────────────────────────────────────────────────────────

VERSION=""
PAYLOAD_DIR=""
OUT_DIR=""
PRINT_PACKAGE_VERSION=0
WITHOUT_CORE=0

while [ $# -gt 0 ]; do
    case "$1" in
        --version) [ $# -ge 2 ] || die "--version requires a value." "Example: --version 1.4.0"; VERSION="$2"; shift 2 ;;
        --payload) [ $# -ge 2 ] || die "--payload requires a value." "Example: --payload ./stage/linux-x64"; PAYLOAD_DIR="$2"; shift 2 ;;
        --out)     [ $# -ge 2 ] || die "--out requires a value." "Example: --out ./dist"; OUT_DIR="$2"; shift 2 ;;
        --print-package-version) PRINT_PACKAGE_VERSION=1; shift ;;
        --without-core) WITHOUT_CORE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *)         usage; die "unknown argument: $1" ;;
    esac
done

MISSING_ARGS=()
[ -n "$VERSION" ]     || MISSING_ARGS+=(--version)
if [ "$PRINT_PACKAGE_VERSION" -eq 0 ]; then
    [ -n "$PAYLOAD_DIR" ] || MISSING_ARGS+=(--payload)
    [ -n "$OUT_DIR" ]     || MISSING_ARGS+=(--out)
fi

if [ ${#MISSING_ARGS[@]} -gt 0 ]; then
    usage
    die "missing required argument(s): ${MISSING_ARGS[*]}"
fi

# RPM forbids '-' in the Version field, so only the one prerelease form the
# release pipeline produces is accepted, and it is respelled for the packages.
# Anything else stops here rather than inside rpmbuild three minutes later.
if [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    PKG_VERSION="$VERSION"
elif [[ "$VERSION" =~ ^([0-9]+\.[0-9]+\.[0-9]+)-rc\.([1-9][0-9]*)$ ]]; then
    PKG_VERSION="${BASH_REMATCH[1]}~rc.${BASH_REMATCH[2]}"
else
    die "--version '${VERSION}' is not a valid version." \
        "Expected MAJOR.MINOR.PATCH with digits only, e.g. 1.4.0, or a release candidate" \
        "spelled MAJOR.MINOR.PATCH-rc.N, e.g. 1.4.0-rc.2 (util/release_tag.py's npm form)."
fi
readonly PKG_VERSION

if [ "$PRINT_PACKAGE_VERSION" -eq 1 ]; then
    printf '%s\n' "$PKG_VERSION"
    exit 0
fi

# ── Inputs ──────────────────────────────────────────────────────────────────

[ -d "$PAYLOAD_DIR" ] || die "--payload directory does not exist: ${PAYLOAD_DIR}" \
    "Stage the built binaries there first; the directory must contain gaia-cli and gaia-agent."

for binary in "${PAYLOAD_BINARIES[@]}"; do
    [ -f "${PAYLOAD_DIR}/${binary}" ] || die \
        "payload is missing '${binary}': ${PAYLOAD_DIR}/${binary} not found." \
        "The staging directory must contain both gaia-cli and gaia-agent (no extension)." \
        "Check the build step that copies the binaries into ${PAYLOAD_DIR}."
done

SHIPPED_BINARIES=("${PAYLOAD_BINARIES[@]}")
if [ -f "${PAYLOAD_DIR}/${NATIVE_AGENT}" ]; then
    SHIPPED_BINARIES+=("$NATIVE_AGENT")
else
    echo "build-packages.sh: the payload has no ${NATIVE_AGENT}, so the package ships gaia-agent alone" >&2
fi

if [ -f "${PAYLOAD_DIR}/${AGENT_RECORD}" ]; then
    check_agent_record
    SHIPPED_RECORD=1
else
    SHIPPED_RECORD=0
    echo "build-packages.sh: WARNING - the payload has no ${AGENT_RECORD}, so GAIA's daemon will refuse this package's gaia-agent (fine for a stand-in, never for a release)" >&2
fi

[ "$WITHOUT_CORE" -eq 1 ] || { [ -f "${PAYLOAD_DIR}/core/gaia" ] && [ -d "${PAYLOAD_DIR}/core/_internal" ]; } || die \
    "payload is missing the frozen gaia core: ${PAYLOAD_DIR}/core/gaia and core/_internal." \
    "Unpack the gaia-core-linux-x64 build (.github/workflows/build_core.yml) into ${PAYLOAD_DIR}/core." \
    "Without it the terminal UI cannot run setup or start the daemon."

for required in "$DESKTOP_FILE" "$ICON_FILE" "$PRERM_FILE"; do
    [ -f "$required" ] || die "packaging asset not found: ${required}" \
        "It ships alongside this script; the checkout looks incomplete."
done

[ -f "$LICENSE_FILE" ] || die "LICENSE.md not found at ${LICENSE_FILE}" \
    "Every package must ship the licence at /${DOC_DIR}/LICENSE.md." \
    "This script expects to run from inside a GAIA checkout."

mkdir -p "$OUT_DIR"
OUT_DIR="$(cd -- "$OUT_DIR" && pwd)"
PAYLOAD_DIR="$(cd -- "$PAYLOAD_DIR" && pwd)"

readonly DEB_PATH="${OUT_DIR}/${PKG_NAME}_${VERSION}_amd64.deb"
readonly RPM_PATH="${OUT_DIR}/${PKG_NAME}-${VERSION}.x86_64.rpm"

# ── Toolchain ───────────────────────────────────────────────────────────────
#
# Checked only now, so argument and payload errors surface on any host.

command -v fpm >/dev/null 2>&1 || die \
    "'fpm' not found on PATH." \
    "Both packages are built with fpm; there is no fallback path that emits only one." \
    "Install it with 'gem install --no-document fpm', or use the container recipe in" \
    "installer/tui/linux/README.md."

command -v rpmbuild >/dev/null 2>&1 || die \
    "'rpmbuild' not found on PATH." \
    "fpm shells out to rpmbuild to produce the .rpm; without it only the .deb could be built," \
    "and a half-built release is not an acceptable outcome." \
    "Install the 'rpm' package (Debian/Ubuntu) or 'rpm-build' (Fedora/RHEL)."

# ── Staging ─────────────────────────────────────────────────────────────────

STAGE="$(mktemp -d)"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT

# mktemp -d gives 0700, and fpm archives the staging root itself as `./` — which
# unpacks to `/`. dpkg happens to ignore the mode on `/`, but shipping 0700 for
# the filesystem root in a package is not something to leave to that.
chmod 0755 "$STAGE"

install -d -m 0755 "${STAGE}/usr/bin" "${STAGE}/usr/share/applications" \
                   "${STAGE}/${ICON_DIR}" "${STAGE}/${DOC_DIR}"

for binary in "${SHIPPED_BINARIES[@]}"; do
    install -m 0755 "${PAYLOAD_DIR}/${binary}" "${STAGE}/usr/bin/${binary}"
done
# Beside gaia-agent: the daemon reads the record next to the gaia-agent on PATH.
[ "$SHIPPED_RECORD" -eq 0 ] || install -m 0644 "${PAYLOAD_DIR}/${AGENT_RECORD}" "${STAGE}/usr/bin/${AGENT_RECORD}"

if [ "$WITHOUT_CORE" -eq 0 ]; then
    install -d -m 0755 "${STAGE}/${CORE_DIR}"
    cp -a "${PAYLOAD_DIR}/core/." "${STAGE}/${CORE_DIR}/"
    chmod 0755 "${STAGE}/${CORE_DIR}/gaia"
    # Relative, so the link holds wherever the package is unpacked.
    ln -s "../lib/gaia/gaia" "${STAGE}/usr/bin/gaia"
fi

install -m 0644 "$DESKTOP_FILE"  "${STAGE}/usr/share/applications/gaia-tui.desktop"
install -m 0644 "$ICON_FILE"     "${STAGE}/${ICON_DIR}/gaia-cli.png"
install -m 0644 "$LICENSE_FILE"  "${STAGE}/${DOC_DIR}/LICENSE.md"

# ── Package ─────────────────────────────────────────────────────────────────
#
# Shared across both targets. Ownership is forced to root:root because the
# build runs as an unprivileged CI user whose uid would otherwise be baked in.

FPM_COMMON=(
    -s dir
    -C "$STAGE"
    --name "$PKG_NAME"
    --version "$PKG_VERSION"
    --maintainer "$MAINTAINER"
    --vendor "$VENDOR"
    --url "$HOMEPAGE"
    --license "$LICENSE_NAME"
    --description "$SUMMARY"
    --deb-user root  --deb-group root
    --rpm-user root  --rpm-group root
    # The one removal hook stops a daemon running the gaia this package is
    # about to remove or replace. It never deletes anything under ~/.gaia.
    --before-remove "$PRERM_FILE"
    --force
)

# rpmbuild otherwise emits /usr/lib/.build-id/** symlinks keyed on the binary's
# build ID. They serve debuginfo lookups we do not ship, and two packages that
# ever share a build ID collide on those paths at install time.
# rpm owns only the files it is told about, so without --directories removing
# the package left the core's folder tree behind; dpkg tracks directories itself.
RPM_ONLY=(--rpm-rpmbuild-define '_build_id_links none')
[ "$WITHOUT_CORE" -eq 1 ] || RPM_ONLY+=(--directories "/${CORE_DIR}")

build_one() {
    target="$1"; arch="$2"; output="$3"
    extra=()
    [ "$target" = "rpm" ] && extra=("${RPM_ONLY[@]}")

    echo "build-packages.sh: building $(basename "$output")"
    fpm "${FPM_COMMON[@]}" "${extra[@]+"${extra[@]}"}" \
        -t "$target" --architecture "$arch" --package "$output" . \
        || die "fpm failed to build the ${target} package." \
               "The fpm output above names the cause. Common ones: a payload file the build user" \
               "cannot read under ${PAYLOAD_DIR}, or a missing rpmbuild for the rpm target." \
               "Nothing was written to ${output}; the release is incomplete without it."

    [ -s "$output" ] || die "fpm reported success but ${output} is missing or empty." \
        "Treat this as a build failure; do not publish the other package on its own."
}

build_one deb amd64  "$DEB_PATH"
build_one rpm x86_64 "$RPM_PATH"

# ── Done ────────────────────────────────────────────────────────────────────
#
# Both or neither. A green build that quietly produced one package is exactly
# the outcome the explicit re-check above exists to prevent.

echo "build-packages.sh: wrote"
for artifact in "$DEB_PATH" "$RPM_PATH"; do
    printf '  %s (%s bytes)\n' "$artifact" "$(stat -c %s "$artifact")"
done
