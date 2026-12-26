#!/bin/sh
# GAIA Installer for Linux and macOS
# One-command installation: curl -fsSL https://amd-gaia.ai/install.sh | sh
#
# POSIX sh only: the documented one-liner pipes this into `sh`, which is dash on
# Debian/Ubuntu. Bash-only syntax here means nothing installs at all there.

set -eu

# Configuration
GAIA_HOME="$HOME/.gaia"
# Where installers before the frozen core built GAIA; only its PATH lines are
# still migrated (migrate_rc_path_line).
GAIA_VENV="$GAIA_HOME/venv"
GAIA_BIN="$GAIA_HOME/bin"
# The frozen gaia and its _internal folder, from the release (install_core).
GAIA_CORE="$GAIA_HOME/core"
# GAIA's commands, linked into $GAIA_BIN to the one frozen gaia: it runs as
# gaia-mcp when called by that name.
GAIA_COMMANDS="gaia gaia-mcp"

# The GAIA Terminal UI binary (gaia-cli) comes from the GitHub release:
# publish.yml attaches all six builds and gaia-tui-SHA256SUMS.txt to every
# release. Installed GAIAs find the newest release through that file's name.
GAIA_RELEASES_URL="${GAIA_RELEASES_URL:-https://github.com/amd/gaia/releases}"
GAIA_RELEASES_URL="${GAIA_RELEASES_URL%/}"
# Empty means the latest stable release. A tag pins the whole install to that
# release (resolve_pin): v0.25.0 or a candidate such as v0.25.1-rc2.
GAIA_RELEASE_TAG="${GAIA_RELEASE_TAG:-}"
# 1 installs only the gaia command: a package (.pkg, .deb, .rpm) owns gaia-cli,
# gaia-agent and gaiacpp.
GAIA_CLI_ONLY="${GAIA_CLI_ONLY:-}"
# Set by resolve_pin: "", "final" or "rc".
PIN_KIND=""
TUI_SUMS_FILE="gaia-tui-SHA256SUMS.txt"
CORE_SUMS_FILE="gaia-core-SHA256SUMS.txt"
GAIACPP_SUMS_FILE="gaiacpp-SHA256SUMS.txt"
GAIACPP_RECORD_FILE="gaiacpp.install.json"

# The flagship agent ships on its own cadence through the Agent Hub, the same
# place `gaia init` and `gaia hub install` take it from.
GAIA_HUB_BASE_URL="${GAIA_HUB_BASE_URL:-https://hub.amd-gaia.ai}"
GAIA_HUB_BASE_URL="${GAIA_HUB_BASE_URL%/}"
FLAGSHIP_AGENT_ID="gaia"

# Network limits: a black-holed connection must fail, not hang silently.
CONNECT_TIMEOUT=15
MAX_TIME=900

# Colors
if [ -t 1 ]; then
    COLOR_GREEN=$(printf '\033[0;32m')
    COLOR_YELLOW=$(printf '\033[1;33m')
    COLOR_RED=$(printf '\033[0;31m')
    COLOR_CYAN=$(printf '\033[0;36m')
    COLOR_RESET=$(printf '\033[0m')
else
    COLOR_GREEN=""
    COLOR_YELLOW=""
    COLOR_RED=""
    COLOR_CYAN=""
    COLOR_RESET=""
fi

# One scratch dir and one EXIT trap: a second `trap … EXIT` replaces the first,
# silently leaking whatever the first was meant to remove.
GAIA_TMP=""
cleanup() {
    if [ -n "$GAIA_TMP" ]; then
        rm -rf "$GAIA_TMP"
    fi
}
trap cleanup EXIT

# Sets $SCRATCH. Not a command substitution — that subshell would lose the
# $GAIA_TMP assignment and the trap would have nothing to remove.
scratch_dir() {
    if [ -z "$GAIA_TMP" ]; then
        GAIA_TMP="$(mktemp -d)"
    fi
    SCRATCH="$GAIA_TMP/$1"
    mkdir -p "$SCRATCH"
}

# Output functions
print_step() {
    printf '%s[*]%s %s\n' "$COLOR_CYAN" "$COLOR_RESET" "$1"
}

print_success() {
    printf '%s[OK]%s %s\n' "$COLOR_GREEN" "$COLOR_RESET" "$1"
}

print_error() {
    printf '%s[X]%s %s\n' "$COLOR_RED" "$COLOR_RESET" "$1"
}

print_warning() {
    printf '%s[!]%s %s\n' "$COLOR_YELLOW" "$COLOR_RESET" "$1"
}

# Detect environment
detect_environment() {
    print_step "Detecting environment..."

    OS_NAME=$(uname -s)
    case "$OS_NAME" in
        Linux)  OS_LABEL="Linux" ;;
        Darwin) OS_LABEL="macOS" ;;
        MINGW*|MSYS*|CYGWIN*)
            print_error "This installer is for Linux and macOS. Detected: $OS_NAME"
            echo "On Windows, run instead:"
            echo "  irm https://amd-gaia.ai/install.ps1 | iex"
            exit 1
            ;;
        *)
            print_error "Unsupported operating system: $OS_NAME"
            echo "GAIA supports Linux, macOS, and Windows."
            echo "Report an unexpected result at https://github.com/amd/gaia/issues"
            exit 1
            ;;
    esac

    ARCH=$(uname -m)
    case "$ARCH" in
        x86_64|amd64|arm64|aarch64) ;;
        *)
            print_error "Unsupported architecture: $ARCH"
            echo "GAIA ships x86_64 and arm64 builds only."
            echo "Report an unexpected result at https://github.com/amd/gaia/issues"
            exit 1
            ;;
    esac

    print_success "Environment: $OS_LABEL ($ARCH)"
}

# Check for curl or wget
check_download_tool() {
    if command -v curl > /dev/null 2>&1; then
        DOWNLOAD_CMD="curl"
        print_success "curl is available"
    elif command -v wget > /dev/null 2>&1; then
        DOWNLOAD_CMD="wget"
        print_success "wget is available"
    else
        print_error "Neither curl nor wget is installed"
        echo ""
        echo "Please install curl or wget:"
        echo "  Ubuntu/Debian: sudo apt install curl"
        echo "  Fedora: sudo dnf install curl"
        echo "  macOS: curl ships with the OS; check your PATH"
        exit 1
    fi
}

# Non-zero on any HTTP error, so a 404 is never mistaken for content.
fetch_file() {
    if [ "${DOWNLOAD_CMD:-curl}" = "wget" ]; then
        wget -q --timeout="$CONNECT_TIMEOUT" -O "$2" "$1"
    else
        curl -fsSL --connect-timeout "$CONNECT_TIMEOUT" --max-time "$MAX_TIME" "$1" -o "$2"
    fi
}

# The frozen gaia core (installer/core/freeze.py) from the GitHub release:
# publish.yml attaches gaia-core-<platform>.tar.gz and gaia-core-SHA256SUMS.txt
# to every release, so nothing here installs Python or a PyPI package.
install_core() {
    print_step "Installing GAIA"

    platform=""
    if ! platform="$(hub_platform)"; then
        print_error "No GAIA build for $(uname -s)/$(uname -m)."
        echo "  Published builds: Linux and macOS on x86_64 and arm64, and Windows."
        echo "  See $GAIA_RELEASES_URL/latest"
        exit 1
    fi
    filename="gaia-core-${platform}.tar.gz"
    release_url="$GAIA_RELEASES_URL/download/$RELEASE_TAG"

    scratch_dir core
    tmp="$SCRATCH"
    if ! fetch_file "$release_url/$CORE_SUMS_FILE" "$tmp/$CORE_SUMS_FILE"; then
        print_error "Could not fetch the GAIA checksums for $RELEASE_TAG."
        echo "  URL:  $release_url/$CORE_SUMS_FILE"
        echo "  Fix:  check your network and retry. A release from before GAIA shipped"
        echo "        as a binary has no such file: pick a newer one from"
        echo "        $GAIA_RELEASES_URL"
        exit 1
    fi
    want="$(awk -v f="$filename" '$2 == f || $2 == "*" f { print $1 }' "$tmp/$CORE_SUMS_FILE")"
    case "$want" in
        *[!0-9a-f]*|"") want="" ;;
    esac
    if [ "${#want}" -ne 64 ]; then
        print_error "$RELEASE_TAG publishes no GAIA build for $platform ($filename)."
        echo "  Look: $GAIA_RELEASES_URL/tag/$RELEASE_TAG lists the release's files."
        exit 1
    fi

    print_step "Downloading GAIA $RELEASE_TAG ($filename)"
    if ! download_and_verify "$release_url/$filename" "$tmp/$filename.part" "$want" \
            "$tmp/$filename" "GAIA"; then
        exit 1
    fi

    # The running daemon reads its files as it runs, so it stops before they change.
    if [ -x "$GAIA_BIN/gaia" ]; then
        _stop=0
        "$GAIA_BIN/gaia" daemon stop > /dev/null 2>&1 || _stop=$?
        case "$_stop" in
            0|3) ;;
            *) print_warning "Could not stop the running GAIA daemon (exit $_stop); it keeps the old version until it restarts." ;;
        esac
    fi

    rm -rf "$GAIA_CORE.new"
    if ! mkdir -p "$GAIA_CORE.new" || ! tar -xzf "$tmp/$filename" -C "$GAIA_CORE.new"; then
        rm -rf "$GAIA_CORE.new"
        print_error "Could not unpack GAIA into $GAIA_CORE.new."
        echo "  Fix:  check you own $GAIA_HOME and that the disk is not full, then retry."
        exit 1
    fi
    rm -rf "$GAIA_CORE"
    mv "$GAIA_CORE.new" "$GAIA_CORE"
    print_success "GAIA $RELEASE_TAG installed to $GAIA_CORE"
}

# ---------------------------------------------------------------------------
# Terminal hub (Go binary)
# ---------------------------------------------------------------------------

# Print the Agent Hub platform key for this machine, e.g. "linux-x64" -- the
# key the flagship agent publishes under, not GOARCH ("amd64").
hub_platform() {
    _os=""
    _arch=""
    case "$(uname -s)" in
        Linux)  _os="linux" ;;
        Darwin) _os="darwin" ;;
    esac
    case "$(uname -m)" in
        x86_64|amd64)  _arch="x64" ;;
        arm64|aarch64) _arch="arm64" ;;
    esac
    if [ -z "$_os" ] || [ -z "$_arch" ]; then
        return 1
    fi
    printf '%s-%s\n' "$_os" "$_arch"
}

# Print this machine's terminal binary as publish.yml names it on the release:
# gaia-cli-<GOOS>-<GOARCH>, e.g. "gaia-cli-linux-amd64".
tui_asset_name() {
    _os=""
    _arch=""
    case "$(uname -s)" in
        Linux)  _os="linux" ;;
        Darwin) _os="darwin" ;;
    esac
    case "$(uname -m)" in
        x86_64|amd64)  _arch="amd64" ;;
        arm64|aarch64) _arch="arm64" ;;
    esac
    if [ -z "$_os" ] || [ -z "$_arch" ]; then
        return 1
    fi
    printf 'gaia-cli-%s-%s\n' "$_os" "$_arch"
}

# Turn GAIA_RELEASE_TAG into one coherent release: gaia, the terminal binary
# and the agent all from it. Sets PIN_KIND; refuses anything but vX.Y.Z or
# vX.Y.Z-rcN before anything installs.
#   (unset)       latest everything
#   v0.25.0       that release; the agent from the Agent Hub, as that release's
#                 `gaia init` takes it
#   v0.25.1-rc2   that pre-release; the agent frozen on it, as an RC core takes
#                 it (gaia-agent-release.json)
resolve_pin() {
    PIN_KIND=""
    _tag="$GAIA_RELEASE_TAG"
    [ -n "$_tag" ] || return 0
    _v="${_tag#v}"
    # Character check first: grep matches line by line, so a newline in the
    # value would otherwise let a valid first line through.
    case "$_tag" in
        *[!A-Za-z0-9.-]*) _v="" ;;
        v*) ;;
        *) _v="" ;;
    esac
    if [ -n "$_v" ] && printf '%s\n' "$_v" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; then
        PIN_KIND="final"
    elif [ -n "$_v" ] && printf '%s\n' "$_v" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+-rc[1-9][0-9]*$'; then
        PIN_KIND="rc"
    else
        print_error "GAIA_RELEASE_TAG='$_tag' is not a GAIA release tag."
        echo "  Expected vX.Y.Z (e.g. v0.25.0) or a candidate vX.Y.Z-rcN (e.g. v0.25.1-rc2)."
        echo "  Fix:  unset it to install the latest release, or name one from"
        echo "        $GAIA_RELEASES_URL"
        exit 1
    fi
    print_step "Installing GAIA release $_tag"
    return 0
}

# Sets RELEASE_TAG. Asked once, so the checksums and the binary always come
# from the same release even if a new one is published mid-install.
resolve_release_tag() {
    RELEASE_TAG="$GAIA_RELEASE_TAG"
    if [ -z "$RELEASE_TAG" ]; then
        # /releases/latest redirects to /releases/tag/<newest stable>; reading
        # the redirect needs no API call, so no rate limit applies.
        _loc=""
        if [ "${DOWNLOAD_CMD:-curl}" = "wget" ]; then
            _loc="$(wget --max-redirect=0 -S -O /dev/null --timeout="$CONNECT_TIMEOUT" \
                "$GAIA_RELEASES_URL/latest" 2>&1 \
                | sed -n 's/^ *[Ll]ocation: *\([^ ]*\).*/\1/p' | tail -n 1 | tr -d '\r')"
        else
            _loc="$(curl -fsS -o /dev/null --connect-timeout "$CONNECT_TIMEOUT" --max-time 60 \
                -w '%{redirect_url}' "$GAIA_RELEASES_URL/latest")" || _loc=""
        fi
        case "$_loc" in
            */releases/tag/*) RELEASE_TAG="${_loc##*/releases/tag/}" ;;
        esac
    fi
    case "$RELEASE_TAG" in
        v[0-9]*) ;;
        *) return 1 ;;
    esac
    case "$RELEASE_TAG" in
        *[!A-Za-z0-9.-]*) return 1 ;;
    esac
    return 0
}

# The interpreter that reads the hub manifest: the gaia install_core put in
# place, which runs `-c` code as python would, so no Python is needed.
hub_python() {
    if [ -x "$GAIA_CORE/gaia" ]; then
        printf '%s\n' "$GAIA_CORE/gaia"
    else
        return 1
    fi
}

# Read one artifact's version and SHA-256 out of a hub manifest. The manifest is
# the only source for the version, the per-platform filename, and the
# Worker-computed digest, so both installers read it the same way.
#
# Args: python, manifest path, filename. Echoes "<version> <sha256>".
read_hub_manifest() {
    _code="$(cat <<'MANIFEST_PY'
import json
import sys

manifest_path, filename = sys.argv[1], sys.argv[2]
try:
    with open(manifest_path, encoding="utf-8") as fh:
        manifest = json.load(fh)
except (OSError, ValueError) as exc:
    sys.exit("the hub manifest is not readable JSON: %s" % exc)

version = manifest.get("latest_version")
if not version:
    sys.exit("the hub manifest declares no latest_version")

entry = (manifest.get("versions") or {}).get(version)
if not isinstance(entry, dict):
    sys.exit("the hub manifest names latest_version %s but publishes no such version" % version)

artifacts = entry.get("artifacts")
if not artifacts:
    primary = entry.get("artifact")
    artifacts = [primary] if primary else []

match = next((a for a in artifacts if a.get("filename") == filename), None)
if match is None:
    listed = ", ".join(sorted(a.get("filename", "?") for a in artifacts)) or "none"
    sys.exit("version %s publishes no %s (it publishes: %s)" % (version, filename, listed))

digest = match.get("sha256")
if not digest:
    sys.exit("version %s publishes %s with no SHA-256" % (version, filename))

print("%s %s" % (version, digest))
MANIFEST_PY
)"
    "$1" -c "$_code" "$2" "$3"
}

# Read one platform's agent version and SHA-256 out of a release candidate's
# gaia-agent-release.json (util/gaiapy_rc_assets.py writes it), the file an RC
# core installs its flagship from.
#
# Args: python, manifest path, platform key, filename. Echoes "<version> <sha256>".
read_release_manifest() {
    _code="$(cat <<'RELEASE_PY'
import json
import re
import sys

manifest_path, platform, filename = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(manifest_path, encoding="utf-8") as fh:
        manifest = json.load(fh)
except (OSError, ValueError) as exc:
    sys.exit("gaia-agent-release.json is not readable JSON: %s" % exc)

version = manifest.get("agentVersion")
if not version:
    sys.exit("gaia-agent-release.json declares no agentVersion")

entry = (manifest.get("platforms") or {}).get(platform)
if not isinstance(entry, dict):
    listed = ", ".join(sorted(manifest.get("platforms") or {})) or "none"
    sys.exit("this release candidate carries no agent for %s (it carries: %s)" % (platform, listed))
if entry.get("filename") != filename:
    sys.exit("gaia-agent-release.json names %r for %s, expected %r" % (entry.get("filename"), platform, filename))

digest = entry.get("sha256") or ""
if not re.fullmatch(r"[0-9a-f]{64}", digest):
    sys.exit("gaia-agent-release.json publishes %s with no valid SHA-256" % filename)

print("%s %s" % (version, digest))
RELEASE_PY
)"
    "$1" -c "$_code" "$2" "$3" "$4"
}

# Download one hub artifact and refuse to install it unless its SHA-256 matches
# what the manifest published. Shared by the terminal hub and the flagship agent
# so there is exactly one place the verification rule lives.
#
# Args: url, temp path, expected digest, destination path, label.
# Returns: 0 installed, 2 checksum mismatch, 1 anything else. Callers that treat
# the artifact as optional must still abort on 2 — only integrity is fatal there.
download_and_verify() {
    _url="$1"; _tmp="$2"; _want="$3"; _dest="$4"; _label="$5"

    if ! fetch_file "$_url" "$_tmp"; then
        print_error "Could not download the $_label binary."
        echo "  URL:  $_url"
        echo "  Fix:  check your network and retry."
        return 1
    fi

    # No checksum, no install.
    if command -v sha256sum > /dev/null 2>&1; then
        _got="$(sha256sum "$_tmp" | awk '{print $1}')"
    elif command -v shasum > /dev/null 2>&1; then
        _got="$(shasum -a 256 "$_tmp" | awk '{print $1}')"
    else
        print_error "No sha256sum or shasum available to verify the download."
        echo "  Fix:  install coreutils (Linux) or perl (macOS ships shasum), then retry."
        return 1
    fi

    if [ "$_want" != "$_got" ]; then
        print_error "Checksum mismatch for $_label — refusing to install."
        echo "  expected $_want"
        echo "  got      $_got"
        echo "  Fix:  retry; if it persists report it at https://github.com/amd/gaia/issues"
        return 2
    fi

    # Checked, because this is where a verified download still fails: an
    # unwritable directory, a full disk, a read-only $HOME. Both callers invoke
    # this as `if ! download_and_verify ...`, which switches `set -e` off inside
    # the body, so an unchecked failure here reached the caller as success and
    # printed "installed" over a binary that was never written.
    # (A running gaia-cli is not one of the cases: `install` unlinks the target
    # first, so the replace succeeds and the live process keeps the old inode.)
    if ! mkdir -p "$(dirname "$_dest")"; then
        print_error "Could not create $(dirname "$_dest") for $_label."
        echo "  Fix:  check you own that directory and that the disk is not full."
        return 1
    fi
    if ! install -m 0755 "$_tmp" "$_dest"; then
        print_error "Downloaded and verified $_label, but could not write $_dest."
        echo "  Fix:  check you own $(dirname "$_dest") and that it is writable, then retry."
        echo "  Look: free disk space, and whether $_dest is held by another tool."
        return 1
    fi
    return 0
}

# A missing terminal hub fails the install — it is the advertised entry point.
install_tui() {
    print_step "Installing the GAIA Terminal UI"

    filename=""
    if ! filename="$(tui_asset_name)"; then
        print_error "No GAIA Terminal UI build for $(uname -s)/$(uname -m)."
        echo "Published builds: Linux and macOS on x86_64 and arm64, and Windows."
        echo "See $GAIA_RELEASES_URL/latest"
        exit 1
    fi

    if [ -z "${RELEASE_TAG:-}" ] && ! resolve_release_tag; then
        print_error "Could not find the GAIA release to install the Terminal UI from."
        if [ -n "$GAIA_RELEASE_TAG" ]; then
            echo "  GAIA_RELEASE_TAG='$GAIA_RELEASE_TAG' is not a release tag (expected e.g. v0.25.0)."
            echo "  Fix:  unset it to install the latest release, or name one from"
            echo "        $GAIA_RELEASES_URL"
        else
            echo "  URL:  $GAIA_RELEASES_URL/latest"
            echo "  Fix:  check your network (github.com must be reachable), then retry."
        fi
        exit 1
    fi

    scratch_dir tui
    tmp="$SCRATCH"

    release_url="$GAIA_RELEASES_URL/download/$RELEASE_TAG"
    if ! fetch_file "$release_url/$TUI_SUMS_FILE" "$tmp/$TUI_SUMS_FILE"; then
        print_error "Could not fetch the GAIA Terminal UI checksums for $RELEASE_TAG."
        echo "  URL:  $release_url/$TUI_SUMS_FILE"
        echo "  Fix:  check your network and retry. A release published in the last"
        echo "        few minutes may still be uploading its files."
        exit 1
    fi

    # A release from before the binary became gaia-cli lists it without "cli".
    legacy="gaia-${filename#gaia-cli-}"
    if ! awk -v f="$filename" '$2 == f || $2 == "*" f { found = 1 } END { exit !found }' "$tmp/$TUI_SUMS_FILE" \
        && awk -v f="$legacy" '$2 == f || $2 == "*" f { found = 1 } END { exit !found }' "$tmp/$TUI_SUMS_FILE"; then
        print_warning "$RELEASE_TAG names its Terminal UI build $legacy; installing that as gaia-cli."
        filename="$legacy"
    fi

    # The checksum file is the only source for the digest: exactly one entry of
    # lowercase hex, or no install. A second line for the file is a newline in
    # $want, which the character check below refuses.
    want="$(awk -v f="$filename" '$2 == f || $2 == "*" f { print $1 }' "$tmp/$TUI_SUMS_FILE")"
    case "$want" in
        *[!0-9a-f]*|"") want="" ;;
    esac
    if [ "${#want}" -ne 64 ]; then
        print_error "$RELEASE_TAG publishes no single valid SHA-256 for $filename — refusing to install unverified."
        echo "  Look: $release_url/$TUI_SUMS_FILE"
        echo "  Fix:  report it at https://github.com/amd/gaia/issues"
        exit 1
    fi

    print_step "Downloading GAIA Terminal UI $RELEASE_TAG ($filename)"
    # Never `gaia`: tui/internal/daemon/client.go resolves `gaia` on PATH to
    # start the Python-owned daemon, so a Go binary by that name finds itself.
    if ! download_and_verify "$release_url/$filename" "$tmp/$filename" "$want" \
            "$GAIA_BIN/gaia-cli" "GAIA Terminal UI"; then
        echo "  Look: $GAIA_RELEASES_URL/tag/$RELEASE_TAG lists the release's files."
        exit 1
    fi
    print_success "GAIA Terminal UI $RELEASE_TAG installed to $GAIA_BIN/gaia-cli"

    # An install from before the rename keeps its gaia-tui command, as a link:
    # left as the old binary it would start the old version.
    if [ -e "$GAIA_BIN/gaia-tui" ] || [ -L "$GAIA_BIN/gaia-tui" ]; then
        if ! rm -f "$GAIA_BIN/gaia-tui" || ! ln -s gaia-cli "$GAIA_BIN/gaia-tui"; then
            print_error "Could not point $GAIA_BIN/gaia-tui at gaia-cli."
            echo "  Fix:  delete $GAIA_BIN/gaia-tui and start GAIA with gaia-cli."
            exit 1
        fi
        print_success "gaia-tui still starts it; the command is now gaia-cli"
    fi
}

# The flagship agent's frozen sidecar. The terminal hub spawns `gaia-agent` as a
# child process, so without this binary the flagship is listed but cannot run —
# which is what `curl | sh` left behind before: a UI with no agent under it.
#
# Installed into $GAIA_BIN because that is the directory this installer owns and
# has already put on PATH, so the hub's exec.LookPath finds gaia-agent there.
#
# Only a checksum mismatch is fatal. A missing build or a failed download leaves
# a working hub and a working Python CLI, so those warn and continue rather than
# failing an otherwise complete install. Never silent — an unrunnable flagship is
# exactly the thing a user must be told about.
install_flagship_agent() {
    print_step "Installing the GAIA flagship agent"

    platform=""
    if ! platform="$(hub_platform)"; then
        print_warning "No flagship agent build for $(uname -s)/$(uname -m) — skipping."
        echo "  The GAIA Terminal UI still works; the GAIA agent will show as unavailable."
        return 0
    fi
    filename="gaia-agent-${platform}"

    py=""
    if ! py="$(hub_python)"; then
        print_warning "No gaia at $GAIA_CORE/gaia to read the agent manifest with — skipping."
        return 0
    fi

    scratch_dir agent
    tmp="$SCRATCH"

    # A pinned candidate carries its own frozen agent; everything else takes
    # the Agent Hub's, the same source as `gaia init`.
    if [ "${PIN_KIND:-}" = "rc" ]; then
        base_url="$GAIA_RELEASES_URL/download/$GAIA_RELEASE_TAG"
        manifest_url="$base_url/gaia-agent-release.json"
    else
        manifest_url="$GAIA_HUB_BASE_URL/agents/$FLAGSHIP_AGENT_ID/manifest.json"
    fi
    if ! fetch_file "$manifest_url" "$tmp/manifest.json"; then
        print_warning "Could not fetch the flagship agent manifest — skipping."
        echo "  URL:  $manifest_url"
        echo "  The GAIA agent will show as unavailable until you re-run this installer."
        return 0
    fi

    resolved=""
    if [ "${PIN_KIND:-}" = "rc" ]; then
        resolved="$(read_release_manifest "$py" "$tmp/manifest.json" "$platform" "$filename")" || resolved=""
    else
        resolved="$(read_hub_manifest "$py" "$tmp/manifest.json" "$filename")" || resolved=""
    fi
    if [ -z "$resolved" ]; then
        print_warning "Could not resolve the flagship agent for $platform — skipping."
        echo "  Reported above by the manifest reader."
        echo "  Look: $manifest_url"
        return 0
    fi

    version="${resolved%% *}"
    want="${resolved##* }"

    if [ "${PIN_KIND:-}" = "rc" ]; then
        binary_url="$base_url/$filename"
    else
        binary_url="$GAIA_HUB_BASE_URL/agents/$FLAGSHIP_AGENT_ID/$version/$filename"
    fi
    print_step "Downloading GAIA agent $version for $platform"
    # `|| _rc=$?` rather than `if !`: `set -e` must stay armed, and the two
    # failure modes are not the same failure.
    _rc=0
    download_and_verify "$binary_url" "$tmp/$filename" "$want" \
            "$GAIA_BIN/gaia-agent" "GAIA agent" || _rc=$?
    if [ "$_rc" -eq 2 ]; then
        # A checksum mismatch is never downgraded to a warning.
        echo "  Look: $manifest_url"
        exit 1
    elif [ "$_rc" -ne 0 ]; then
        print_warning "The GAIA agent did not install — skipping."
        echo "  The GAIA Terminal UI still works; re-run this installer to retry."
        return 0
    fi
    # GAIA's background service starts this copy only when it still matches
    # the version and SHA-256 recorded beside it.
    _record="$GAIA_BIN/gaia-agent.install.json"
    if ! printf '{"id": "%s", "version": "%s", "sha256": "%s"}\n' \
            "$FLAGSHIP_AGENT_ID" "$version" "$want" > "$_record.tmp" ||
            ! mv -f "$_record.tmp" "$_record"; then
        rm -f "$_record.tmp"
        print_warning "Installed the GAIA agent, but could not write its install record $_record."
        echo "  Fix:  check you can write to $GAIA_BIN, then re-run this installer."
        return 0
    fi
    # Read by show_next_steps: every path above this line leaves the machine
    # without an agent, and the closing banner must not promise one.
    FLAGSHIP_INSTALLED=1
    print_success "GAIA agent $version installed to $GAIA_BIN/gaia-agent"
}

# Print this machine's gaiacpp as publish.yml attaches it, e.g.
# "gaiacpp-linux-x64". Fails where no gaiacpp is built.
gaiacpp_asset_name() {
    case "$(uname -s)/$(uname -m)" in
        Linux/x86_64|Linux/amd64)    printf 'gaiacpp-linux-x64\n' ;;
        Darwin/arm64|Darwin/aarch64) printf 'gaiacpp-darwin-arm64\n' ;;
        *) return 1 ;;
    esac
}

# A gaiacpp left by an earlier install would run for a user who chose it, beside
# a gaia-cli from another release, so it goes whenever this release's does not land.
remove_stale_gaiacpp() {
    if [ -e "$GAIA_BIN/gaiacpp" ] || [ -L "$GAIA_BIN/gaiacpp" ]; then
        if ! rm -f "$GAIA_BIN/gaiacpp"; then
            print_error "Could not remove $GAIA_BIN/gaiacpp, left by an earlier install."
            echo "  Fix:  check you own $GAIA_BIN, then retry."
            exit 1
        fi
        print_step "Removed the native GAIA agent an earlier install left in $GAIA_BIN"
    fi
    if ! rm -f "$GAIA_BIN/$GAIACPP_RECORD_FILE"; then
        print_error "Could not remove $GAIA_BIN/$GAIACPP_RECORD_FILE, left by an earlier install."
        echo "  Fix:  check you own $GAIA_BIN, then retry."
        exit 1
    fi
}

# Puts the verified gaiacpp $1 (version $2, SHA-256 $3) in $GAIA_BIN with the
# record GAIA checks it against before every run (gaia.daemon.sidecars.gaiacpp_fetch
# writes the same one). Stopped at any point, it leaves a program with its own
# record or with none, never with another version's.
publish_gaiacpp() {
    _record="$GAIA_BIN/$GAIACPP_RECORD_FILE"
    # GAIA's own download clears gaiacpp-part-* files left behind.
    _part="$GAIA_BIN/gaiacpp-part-install"
    _old="$GAIA_BIN/gaiacpp-part-previous.json"
    _rc=0
    # Both written in full first, so a full disk changes nothing.
    if ! install -m 0755 "$1" "$_part" ||
            ! printf '{"version": "%s", "sha256": "%s", "tag": "%s"}\n' \
                "$2" "$3" "$RELEASE_TAG" > "$_part.json"; then
        _rc=1
    elif [ -e "$_record" ] && ! mv -f "$_record" "$_old"; then
        _rc=1
    elif ! mv -f "$_part" "$GAIA_BIN/gaiacpp"; then
        _rc=1
        if [ -e "$_old" ]; then
            mv -f "$_old" "$_record" || print_error "Could not put back $_record."
        fi
    elif ! mv -f "$_part.json" "$_record"; then
        _rc=1
    fi
    rm -f "$_part" "$_part.json" "$_old"
    return "$_rc"
}

# True when the user chose the Python agent, which runs without a gaiacpp.
python_agent_is_saved() {
    grep -Eiq '"flagship_agent" *: *"gaiapy"' "$GAIA_HOME/config.json" 2>/dev/null
}

# No gaiacpp landed on a machine it is built for. GAIA never swaps in the Python
# agent by itself, so say what to run. $1 is the reason; $2 is "retry" when
# trying again can help.
gaiacpp_missing() {
    remove_stale_gaiacpp
    print_warning "$1."
    if python_agent_is_saved; then
        echo "  You chose the Python GAIA agent, so GAIA keeps running that one."
        return 0
    fi
    GAIACPP_MISSING=1
    echo "  gaiacpp is the default GAIA agent on this machine, and GAIA cannot answer without it."
    if [ "${2:-}" = "retry" ]; then
        echo "  Retry:  run this installer again, or open gaia-cli, which offers the download."
    fi
    _switch="gaia config set flagship_agent gaiapy"
    if [ "${FLAGSHIP_INSTALLED:-0}" != "1" ]; then
        _switch="$_switch && gaia init"
    fi
    echo "  Use the Python GAIA agent instead:  $_switch"
}

# gaiacpp, the native GAIA agent and the default where it is built. gaia-cli runs
# it from beside itself, so it comes from the same release into $GAIA_BIN.
#
# A machine with no gaiacpp build uses the Python agent. A checksum mismatch, or
# a binary from another release, fails the install.
install_gaiacpp() {
    print_step "Installing the native GAIA agent (gaiacpp)"

    filename=""
    if ! filename="$(gaiacpp_asset_name)"; then
        remove_stale_gaiacpp
        print_warning "No native GAIA agent is built for $(uname -s)/$(uname -m), so only the Python GAIA agent (the default) is available."
        return 0
    fi

    scratch_dir gaiacpp
    tmp="$SCRATCH"
    release_url="$GAIA_RELEASES_URL/download/$RELEASE_TAG"
    if ! fetch_file "$release_url/$GAIACPP_SUMS_FILE" "$tmp/$GAIACPP_SUMS_FILE"; then
        gaiacpp_missing "Could not fetch the native GAIA agent's checksums for $RELEASE_TAG" retry
        echo "  URL:  $release_url/$GAIACPP_SUMS_FILE"
        echo "  Releases before v0.28.1 run the Python GAIA agent by default and need none of this."
        return 0
    fi

    if ! awk -v f="$filename" '$2 == f || $2 == "*" f { found = 1 } END { exit !found }' \
            "$tmp/$GAIACPP_SUMS_FILE"; then
        gaiacpp_missing "$RELEASE_TAG publishes no native GAIA agent for this machine ($filename)"
        return 0
    fi
    # Listed, so from here it is verified or refused, like gaia-cli.
    want="$(awk -v f="$filename" '$2 == f || $2 == "*" f { print $1 }' "$tmp/$GAIACPP_SUMS_FILE")"
    case "$want" in
        *[!0-9a-f]*|"") want="" ;;
    esac
    if [ "${#want}" -ne 64 ]; then
        print_error "$RELEASE_TAG publishes no single valid SHA-256 for $filename — refusing to install unverified."
        echo "  Look: $release_url/$GAIACPP_SUMS_FILE"
        echo "  Fix:  report it at https://github.com/amd/gaia/issues"
        exit 1
    fi

    print_step "Downloading the native GAIA agent $RELEASE_TAG ($filename)"
    _rc=0
    download_and_verify "$release_url/$filename" "$tmp/$filename.part" "$want" \
            "$tmp/gaiacpp" "native GAIA agent" || _rc=$?
    if [ "$_rc" -eq 2 ]; then
        echo "  Look: $release_url/$GAIACPP_SUMS_FILE"
        exit 1
    elif [ "$_rc" -ne 0 ]; then
        gaiacpp_missing "The native GAIA agent did not install" retry
        return 0
    fi

    # gaia-cli runs this gaiacpp, so one that cannot start on this machine must
    # not be put there.
    expected="$(printf '%s\n' "${RELEASE_TAG#v}" | sed 's/-rc\([0-9][0-9]*\)$/-rc.\1/')"
    got=""
    if ! got="$("$tmp/gaiacpp" --version 2>/dev/null)"; then
        gaiacpp_missing "The native GAIA agent $RELEASE_TAG does not start on this machine"
        echo "  Report it at https://github.com/amd/gaia/issues with your OS version."
        return 0
    fi
    if [ "$got" != "gaiacpp $expected" ]; then
        print_error "The native GAIA agent on $RELEASE_TAG reports '$got', not 'gaiacpp $expected' — refusing to install it."
        echo "  Look: $GAIA_RELEASES_URL/tag/$RELEASE_TAG"
        echo "  Fix:  report it at https://github.com/amd/gaia/issues"
        exit 1
    fi

    if ! publish_gaiacpp "$tmp/gaiacpp" "$expected" "$want"; then
        print_error "Downloaded and verified the native GAIA agent, but could not put it and its install record in $GAIA_BIN."
        echo "  Fix:  check you own $GAIA_BIN and that it is writable, then retry."
        exit 1
    fi
    print_success "Native GAIA agent $RELEASE_TAG installed to $GAIA_BIN/gaiacpp. Switch between it and the Python GAIA agent with /agent in the GAIA Terminal UI"
}

# Link GAIA's own commands to the frozen gaia from $GAIA_BIN, the one directory on PATH
link_gaia_commands() {
    print_step "Linking GAIA commands into $GAIA_BIN..."
    if ! mkdir -p "$GAIA_BIN"; then
        print_error "Could not create $GAIA_BIN"
        exit 1
    fi
    # gaia-cli was a link to gaia before it became the Terminal UI's name.
    if [ -L "$GAIA_BIN/gaia-cli" ] && ! rm -f "$GAIA_BIN/gaia-cli"; then
        print_error "Could not remove the old link $GAIA_BIN/gaia-cli"
        exit 1
    fi
    for name in $GAIA_COMMANDS; do
        target="$GAIA_CORE/gaia"
        link="$GAIA_BIN/$name"
        if [ ! -x "$target" ]; then
            print_error "$target is missing after GAIA installed."
            echo "  Fix:  delete $GAIA_CORE and re-run this installer."
            exit 1
        fi
        if [ -e "$link" ] && [ ! -L "$link" ]; then
            print_error "$link exists and is not a link GAIA made; leaving it alone."
            echo "  Fix:  move $link out of the way and re-run this installer."
            exit 1
        fi
        if ! ln -sf "$target" "$link"; then
            print_error "Could not link $link to $target"
            exit 1
        fi
    done
    print_success "Linked $GAIA_COMMANDS into $GAIA_BIN"
}

# Rewrite PATH lines that earlier installers wrote, which also put
# $GAIA_VENV/bin on PATH. Other lines are left byte-for-byte; the file is
# written in place so a symlinked rc file and its permissions are kept.
migrate_rc_path_line() {
    _rc="$1"
    if ! grep -Fxq -e "$legacy_export" -e "$legacy_venv_export" "$_rc"; then
        return 0
    fi
    scratch_dir rc
    _tmp="$SCRATCH/rc"
    if ! GAIA_RC_OLD1="$legacy_export" GAIA_RC_OLD2="$legacy_venv_export" \
        GAIA_RC_NEW="$path_export" GAIA_RC_MARKER="# Added by GAIA installer" \
        awk '
            { line[NR] = $0 }
            END {
                n = 0
                seen = 0
                for (i = 1; i <= NR; i++) {
                    l = line[i]
                    if (l == ENVIRON["GAIA_RC_OLD1"] || l == ENVIRON["GAIA_RC_OLD2"]) {
                        l = ENVIRON["GAIA_RC_NEW"]
                    }
                    if (l == ENVIRON["GAIA_RC_NEW"]) {
                        if (seen) {
                            # A second installer block: drop it with its marker and blank line.
                            if (n > 0 && out[n] == ENVIRON["GAIA_RC_MARKER"]) n--
                            if (n > 0 && out[n] == "") n--
                            continue
                        }
                        seen = 1
                    }
                    out[++n] = l
                }
                for (i = 1; i <= n; i++) print out[i]
            }
        ' "$_rc" > "$_tmp"; then
        print_error "Could not read $_rc to update GAIA's PATH line."
        echo "  Fix:  in $_rc, change that line to:  $path_export"
        exit 1
    fi
    if ! cat "$_tmp" > "$_rc"; then
        print_error "Could not rewrite $_rc."
        echo "  Fix:  in $_rc, change GAIA's PATH line to:  $path_export"
        exit 1
    fi
    print_success "Updated $_rc: PATH now has only $GAIA_BIN, not $GAIA_VENV/bin"
}

# Add GAIA to PATH
add_to_path() {
    print_step "Adding GAIA to PATH..."

    path_export="export PATH=\"\$PATH:$GAIA_BIN\""
    # What earlier installers wrote: venv plus bin, and (pre-0.23) the venv alone.
    legacy_export="export PATH=\"\$PATH:$GAIA_VENV/bin:$GAIA_BIN\""
    legacy_venv_export="export PATH=\"\$PATH:$GAIA_VENV/bin\""

    # Export for the current session regardless of what we can write.
    PATH="$PATH:$GAIA_BIN"
    export PATH

    # Migrate every file an earlier install may have written, whatever the
    # current shell: a user who switched shells still has the old line.
    for rc in "$HOME/.zshrc" "$HOME/.bashrc" "$HOME/.bash_profile" "$HOME/.profile"; do
        if [ -f "$rc" ]; then
            migrate_rc_path_line "$rc"
        fi
    done

    primary_rc=""
    user_shell="${SHELL:-}"
    case "${user_shell##*/}" in
        zsh)
            primary_rc="$HOME/.zshrc"
            ;;
        bash)
            # macOS Terminal starts login shells, which read ~/.bash_profile and
            # never ~/.bashrc. Creating ~/.bash_profile where only ~/.profile
            # exists would shadow it, so prefer whichever the user already has.
            if [ "${OS_NAME:-}" = "Darwin" ]; then
                if [ -f "$HOME/.bash_profile" ]; then
                    primary_rc="$HOME/.bash_profile"
                elif [ -f "$HOME/.profile" ]; then
                    primary_rc="$HOME/.profile"
                else
                    primary_rc="$HOME/.bash_profile"
                fi
            else
                primary_rc="$HOME/.bashrc"
            fi
            ;;
        sh|ksh|dash)
            primary_rc="$HOME/.profile"
            ;;
    esac

    if [ -z "$primary_rc" ]; then
        print_warning "Unrecognized shell (${SHELL:-unset}); not editing any startup file."
        echo "  Add this directory to your PATH by hand:"
        echo "    $GAIA_BIN"
        if [ "${user_shell##*/}" = "fish" ]; then
            echo "  In fish:  fish_add_path --append $GAIA_BIN"
        fi
        echo "  Do not add $GAIA_VENV/bin: its python3 would replace your system's."
        echo "  If an earlier GAIA install had you add it, remove it from your PATH."
        RELOAD_FILE=""
        return 0
    fi

    RELOAD_FILE="$primary_rc"
    added=""

    for rc in "$primary_rc" "$HOME/.bashrc" "$HOME/.zshrc"; do
        # Create only the primary file; the others are updated if they exist.
        if [ ! -f "$rc" ] && [ "$rc" != "$primary_rc" ]; then
            continue
        fi
        # Match on $GAIA_BIN, not the whole line, so a line the user wrote
        # themselves is not duplicated.
        if [ -f "$rc" ] && grep -Fq "$GAIA_BIN" "$rc"; then
            continue
        fi
        {
            echo ""
            echo "# Added by GAIA installer"
            echo "$path_export"
        } >> "$rc"
        print_success "Added to $rc"
        added="yes"
    done

    if [ -n "$added" ]; then
        print_success "GAIA added to PATH"
    else
        print_success "GAIA is already on PATH in your shell config"
    fi
}

# Rejects any GAIA_CLI_ONLY value but unset or 1, before anything installs.
check_cli_only() {
    case "$GAIA_CLI_ONLY" in
        ""|1) ;;
        *)
            print_error "GAIA_CLI_ONLY='$GAIA_CLI_ONLY' is not valid."
            echo "  Fix:  set it to 1 to install only the gaia command, or unset it."
            exit 1
            ;;
    esac
}

show_cli_next_steps() {
    echo ""
    print_success "The gaia command is installed in $GAIA_BIN"
    if [ -n "${RELOAD_FILE:-}" ]; then
        printf '  New terminals find it. In this one, run: %ssource %s%s\n' "$COLOR_GREEN" "$RELOAD_FILE" "$COLOR_RESET"
    fi
    echo ""
}

# Show next steps
show_next_steps() {
    echo ""
    printf '%s================================%s\n' "$COLOR_GREEN" "$COLOR_RESET"
    printf '%s  GAIA Installed Successfully!%s\n' "$COLOR_GREEN" "$COLOR_RESET"
    printf '%s================================%s\n' "$COLOR_GREEN" "$COLOR_RESET"
    echo ""

    printf '%sNext steps:%s\n' "$COLOR_CYAN" "$COLOR_RESET"
    if [ -n "${RELOAD_FILE:-}" ]; then
        echo "  1. Reload your shell config:"
        printf '     %ssource %s%s\n' "$COLOR_GREEN" "$RELOAD_FILE" "$COLOR_RESET"
    else
        echo "  1. Open a new terminal (PATH was not written to a startup file)"
    fi
    if [ "${FLAGSHIP_INSTALLED:-0}" = "1" ]; then
        printf '  2. Open GAIA: %sgaia-cli%s\n' "$COLOR_GREEN" "$COLOR_RESET"
        echo "     On first launch it sets up the local model server and lets you"
        echo "     choose which models to download before anything downloads."
        printf '     (type %s/agents%s there to list installed agents)\n' "$COLOR_GREEN" "$COLOR_RESET"
        printf '  For a scripted or headless install, run %sgaia init --yes%s instead.\n' "$COLOR_GREEN" "$COLOR_RESET"
    else
        printf '  2. Set up the local model runtime: %sgaia init%s\n' "$COLOR_GREEN" "$COLOR_RESET"
        echo "     (installs GAIA's own Lemonade Server and the models — no password needed)"
        printf '  3. Open the GAIA Terminal UI: %sgaia-cli%s\n' "$COLOR_GREEN" "$COLOR_RESET"
        printf '     %sThe GAIA agent was skipped — see the warning above — so this\n' "$COLOR_YELLOW"
        printf '     opens the agent list, not a chat. Re-run this installer to retry.%s\n' "$COLOR_RESET"
    fi
    if [ "${GAIACPP_MISSING:-0}" = "1" ]; then
        printf '  %sBefore chatting: gaiacpp, the native GAIA agent, is not installed.\n' "$COLOR_YELLOW"
        printf '  The warning above says what to run.%s\n' "$COLOR_RESET"
    fi
    echo ""

    printf '%sDocumentation:%s https://amd-gaia.ai\n' "$COLOR_CYAN" "$COLOR_RESET"
    printf '%sIssues:%s https://github.com/amd/gaia/issues\n' "$COLOR_CYAN" "$COLOR_RESET"
    echo ""
}

# Main installation flow
main() {
    echo ""
    printf '%s========================================%s\n' "$COLOR_CYAN" "$COLOR_RESET"
    printf '%s  GAIA Installer for Linux and macOS%s\n' "$COLOR_CYAN" "$COLOR_RESET"
    printf '%s========================================%s\n' "$COLOR_CYAN" "$COLOR_RESET"
    echo ""

    check_cli_only

    # Check prerequisites
    detect_environment
    check_download_tool

    # Before anything installs: a bad tag must not leave a half-pinned machine.
    resolve_pin

    # Asked once, so gaia, the terminal binary and their checksums all come from
    # the same release even if a new one is published mid-install.
    RELEASE_TAG=""
    if ! resolve_release_tag; then
        print_error "Could not find the GAIA release to install."
        if [ -n "$GAIA_RELEASE_TAG" ]; then
            echo "  GAIA_RELEASE_TAG='$GAIA_RELEASE_TAG' is not a release tag (expected e.g. v0.25.0)."
            echo "  Fix:  unset it to install the latest release, or name one from"
            echo "        $GAIA_RELEASES_URL"
        else
            echo "  URL:  $GAIA_RELEASES_URL/latest"
            echo "  Fix:  check your network (github.com must be reachable), then retry."
        fi
        exit 1
    fi

    install_core

    # After every install and upgrade, so an install from before the links
    # existed gets them too.
    link_gaia_commands

    # Before the terminal hub, so a hard failure there still leaves the gaia
    # command reachable.
    add_to_path

    if [ "$GAIA_CLI_ONLY" = "1" ]; then
        show_cli_next_steps
        return 0
    fi

    # Install the terminal hub binary
    install_tui

    # The agent the hub spawns. After install_tui so it lands in the same
    # directory, which is where the hub looks for it first.
    install_flagship_agent

    # The native agent, the default where it is built, from the same release.
    install_gaiacpp

    # Show next steps
    show_next_steps
}

# Run installer
main "$@"
