# GAIA Terminal UI installers

Native double-click installers for the GAIA Terminal UI (`gaia-cli`). Each one
puts these executables on disk and on `PATH`:

- **`gaia-cli`** — the Terminal UI itself (built from [`tui/`](../../tui))
- **`gaiacpp`** runs the chat session. The terminal launches it directly on
  Windows x64, Linux x64 and both Mac architectures.
- **`gaia-agent`** keeps older launch commands working by starting `gaiacpp`.
  Both programs must be in the payload before packaging.

**On Windows this is the one GAIA installer.** `nsis/gaia-setup.nsi` asks for the
desktop app (Agent UI), the terminal, or both — at least one — and installs the
desktop app by running the unmodified electron-builder
`gaia-agent-ui-<version>-x64-setup.exe` it embeds. That setup stays the app's
owner (files, Installed-apps entry, shortcuts, uninstaller) because
electron-updater re-runs exactly that file. The terminal shows as
`GAIA Terminal UI` and installs to `%LOCALAPPDATA%\Programs\gaia-tui` under
`gaia-cli` registry ids. Upgrading an install an earlier setup made under the
legacy `GAIA Terminal Hub` folder and `TerminalHub` ids moves it there and
removes the old folder, keys, PATH entry and shortcuts. Silent installs take `/S /COMPONENTS=ui,tui`; the
exit codes are listed in `gaia-setup.nsi` and [Install GAIA](../../docs/guides/install.mdx).

| Platform | Builder | Artifact |
| --- | --- | --- |
| Windows x64 | [`nsis/build-setup.sh`](nsis/build-setup.sh) | `gaia-<version>-win-x64-setup.exe` (desktop app and/or terminal) |
| macOS arm64 / x64 | [`macos/build-pkg.sh`](macos/build-pkg.sh) | `gaia-<version>-darwin-<arch>.pkg` |
| Linux x64 | [`linux/build-packages.sh`](linux/build-packages.sh) | `gaia_<version>_amd64.deb`, `gaia-<version>.x86_64.rpm` |

The macOS and Linux builders source [`lib.sh`](lib.sh) from this folder for the helpers they share, so it must sit beside their folders wherever they run.

**No installer is built for `win-arm64` or `linux-arm64`** — the flagship agent
publishes no build for either, and [`fetch_gaiapy.py`](fetch_gaiapy.py) refuses
those platform keys rather than let a half-empty installer get built.

## Staging a payload

All three builders take `--payload <dir>` holding `gaia-cli` and `gaia-agent`
(with `.exe` suffixes on Windows), the matching `gaiacpp`, and `core/`: the frozen `gaia` and its
`_internal` folder, unpacked from a `gaia-core-<platform>` build of
[`build_core.yml`](../../.github/workflows/build_core.yml). The terminal UI runs
setup and starts the daemon with that `gaia`, so the PC needs no Python. The Windows and macOS builders read
`LICENSE.md` from that directory too; the Linux one reads it from the repo root
instead, because it already resolves the repo for its `.desktop` file and icon.
For a release that includes the four native builds, set `TAG` to its tag and
`VERSION` to its version without the leading `v`. Stage the frozen core under
`stage/core/`, then add the executables and license.

```bash
cd tui && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o ../stage/gaia-cli ./cmd/gaia && cd ..
cp LICENSE.md stage/
python installer/tui/fetch_gaiapy.py --platform linux-x64 --out stage
python installer/tui/fetch_gaiacpp.py release --tag "$TAG" --version "$VERSION" --out verified
python installer/tui/fetch_gaiacpp.py stage --dir verified --platform linux-x64 --version "$VERSION" --dest stage
```

`fetch_gaiapy.py` verifies the downloaded sidecar's SHA-256 against the digest
committed in `hub/agents/gaia/npm/binaries.lock.json` — never against one served
by the same host as the download, which would only prove the host agrees with
itself. A mismatch deletes the file and exits non-zero, and a placeholder digest
in the lock is refused outright rather than downgraded to that weaker check. Same
contract as `hub/agents/gaia/npm/src/fetch.ts`. There is no unverified path; do
not add one.

Beside the agent it writes `gaia-agent.install.json` (its version and SHA-256),
and every package installs that file next to `gaia-agent`. GAIA's daemon starts
the packaged agent only when it still matches the record, as it does for the
one-line installers' copy. A builder refuses a payload whose record does not
match its `gaia-agent`, and warns when there is none: that is only right for a
stand-in agent, never for a release.

The committed lock carries real hashes only once a flagship release fills it in:
`release_agent_gaia.yml` regenerates it with
`hub/agents/gaia/python/packaging/gen_binaries_lock.py` and opens a PR
(`flagship-lock/v<version>`) committing it to main. Until that PR merges,
the installer build fails — on a placeholder, or on hashes from the previous
release. That is the intended state; the same placeholder already blocks
`npx @amd-gaia/gaia`. Merge the PR rather than editing the hashes by hand.

The Windows setup also bundles IBM Plex Mono for its Windows Terminal profile.
Stage it separately and pass the directory as `--fonts`. Same contract: the
release zip and every face are checked against the digests committed in
[`fonts/fonts.lock.json`](fonts/fonts.lock.json), and the
[fonts README](fonts/README.md) records the pinned version:

```bash
python installer/tui/fetch_fonts.py --out stage/fonts
```

The Windows setup also needs the desktop app's setup, passed as
`--agent-ui-setup`. [`fetch_agent_ui_setup.py`](fetch_agent_ui_setup.py) fetches
it from a named source and checks its name, PE header and size — never "latest":

```bash
python installer/tui/fetch_agent_ui_setup.py --release v0.24.1 --out stage/agent-ui
```

On Windows the payload also needs `gaia-cli.exe` to carry its icon, which the Go
linker only embeds when a resource object sits beside the main package:

```bash
tui/scripts/gen-winres.sh --version 0.23.0     # or: make -C tui winres
python util/check_pe_resources.py bin/gaia-win-x64.exe
```

## Building

For each GitHub release, including release candidates, `publish.yml` builds the
six terminal binaries once. The installers use those same files under platform
names. For example, Windows setup installs `gaia-cli-windows-amd64.exe` as
`gaia-cli.exe`. Its SHA-256 matches the entry in `gaia-tui-SHA256SUMS.txt`.

CI builds the macOS and Linux packages in `.github/workflows/tui_installers.yml`
and the Windows setup in `.github/workflows/windows_setup.yml`; both smoke-test on
a runner that did not build them, on PRs (via `build_tui.yml`) and on release
(via `publish.yml`). The Windows smoke test is
[`nsis/smoke-test.ps1`](nsis/smoke-test.ps1). It installs, writes HKCU/HKLM keys,
fonts and shortcuts, and uninstalls — run it only on a throwaway machine. Locally, each
builder is self-contained — see the per-platform READMEs for the toolchain each
one needs.
