# shellcheck shell=bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Helpers the macOS and Linux package builders share. Sourced, never run:
# macos/build-pkg.sh and linux/build-packages.sh load it from beside their folder.

# die <message> [detail line...]: print them under the calling script's name and stop.
die() {
    printf '%s: %s\n' "${0##*/}" "$1" >&2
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
# Reads the caller's PAYLOAD_DIR and AGENT_RECORD.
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
