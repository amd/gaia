// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package update

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"time"
)

// Kind is how this gaia-cli was installed, which decides how it is replaced.
type Kind string

const (
	// KindScript is the one-line installer (install.ps1 / install.sh), which
	// owns ~/.gaia/bin and takes GAIA_RELEASE_TAG to install an exact release.
	KindScript Kind = "script"
	// KindWindowsSetup is gaia-<v>-win-x64-setup.exe.
	KindWindowsSetup Kind = "windows-setup"
	// KindMacPkg is gaia-<v>-darwin-<arch>.pkg, which owns /usr/local/bin.
	KindMacPkg Kind = "macos-pkg"
	// KindDeb and KindRpm are the Linux packages, which own /usr/bin.
	KindDeb Kind = "deb"
	KindRpm Kind = "rpm"
)

// installerSums is the checksum file each release publishes for its platform
// installers and one-line installers, so an install.sh or install.ps1 can be
// checked before it runs.
const installerSums = "gaia-installers-SHA256SUMS.txt"

// Swapped by tests.
var (
	executable = os.Executable
	goos       = runtime.GOOS
	goarch     = runtime.GOARCH
	lookPath   = exec.LookPath
	ownsFile   = packageOwns
	// releaseForScript finds the release InstallCLI installs from.
	releaseForScript = GetRelease
	// startDetached opens the Windows setup without waiting for it.
	startDetached = func(path string) error { return exec.Command(path).Start() }
	// windowsSetupDir is where the GAIA Windows setup installed the terminal
	// (HKCU\Software\GAIA\gaia-tui InstallDir), or "".
	windowsSetupDir = setupInstallDir
)

// DetectKind works out how the running binary was installed. A binary no
// GAIA installer put there (a `go build`, a copied file) cannot be updated in
// place, and says so instead of guessing.
func DetectKind() (Kind, error) {
	exe, err := executable()
	if err != nil {
		return "", fmt.Errorf("cannot find the running gaia-cli: %w", err)
	}
	if resolved, err := filepath.EvalSymlinks(exe); err == nil {
		exe = resolved
	}
	if home, err := homeDir(); err == nil && sameDir(dirOf(exe), filepath.Join(home, ".gaia", "bin")) {
		return KindScript, nil
	}
	switch goos {
	case "windows":
		// Only the folder the GAIA setup recorded it installed to; a copied or
		// extracted exe elsewhere is not one the setup can replace.
		if dir := windowsSetupDir(); dir != "" && sameDir(dirOf(exe), dir) {
			return KindWindowsSetup, nil
		}
	case "darwin":
		if filepath.ToSlash(filepath.Dir(exe)) == "/usr/local/bin" {
			return KindMacPkg, nil
		}
	case "linux":
		if filepath.ToSlash(filepath.Dir(exe)) == "/usr/bin" {
			if ownsFile("dpkg-query", "-S", exe) {
				return KindDeb, nil
			}
			if ownsFile("rpm", "-qf", exe) {
				return KindRpm, nil
			}
		}
	}
	return "", fmt.Errorf("this gaia-cli (%s) was not put there by a GAIA installer, so it cannot update itself — "+
		"install a release from %s, or run the installer from https://amd-gaia.ai", exe, ReleasesPage)
}

// dirOf and sameDir read Windows paths by Windows rules (either slash, any
// case) whatever OS the code is built for, so the Windows logic is tested on
// every CI runner.
func dirOf(p string) string {
	if goos != "windows" {
		return filepath.Dir(p)
	}
	if i := strings.LastIndexAny(p, `\/`); i >= 0 {
		return p[:i]
	}
	return "."
}

func sameDir(a, b string) bool {
	if goos != "windows" {
		return filepath.Clean(a) == filepath.Clean(b)
	}
	norm := func(p string) string {
		return strings.TrimRight(strings.ReplaceAll(p, "/", `\`), `\`)
	}
	return strings.EqualFold(norm(a), norm(b))
}

func packageOwns(tool string, args ...string) bool {
	if _, err := lookPath(tool); err != nil {
		return false
	}
	return exec.Command(tool, args...).Run() == nil
}

// Plan is one install the user asked for, run after the TUI exits.
type Plan struct {
	Tag     string
	Kind    Kind
	Release Release
	Pin     bool // keep this version: an exact-version install pins it
}

// assetPattern is the installer file for kind on this machine. The version
// part never takes a slash or backslash, so a name cannot smuggle in a path.
func assetPattern(kind Kind) (*regexp.Regexp, error) {
	const ver = `[0-9][^/\\]*`
	switch kind {
	case KindWindowsSetup:
		return regexp.MustCompile(`^gaia-` + ver + `-win-x64-setup\.exe$`), nil
	case KindMacPkg:
		arch := "x64"
		if goarch == "arm64" {
			arch = "arm64"
		}
		return regexp.MustCompile(`^gaia-` + ver + `-darwin-` + arch + `\.pkg$`), nil
	case KindDeb:
		return regexp.MustCompile(`^gaia_` + ver + `_` + regexp.QuoteMeta(goarch) + `\.deb$`), nil
	case KindRpm:
		arch := "x86_64"
		if goarch == "arm64" {
			arch = "aarch64"
		} else if goarch != "amd64" {
			arch = regexp.QuoteMeta(goarch)
		}
		return regexp.MustCompile(`^gaia-` + ver + `\.` + arch + `\.rpm$`), nil
	}
	return nil, fmt.Errorf("no installer file for %s installs", kind)
}

// tuiBinary is the build the install scripts fetch for this machine, e.g.
// gaia-cli-linux-amd64 or gaia-cli-windows-arm64.exe.
func tuiBinary() string {
	return "gaia-cli-" + platformSuffix()
}

// legacyTuiBinary is tuiBinary's name on releases from before the binary
// became gaia-cli, e.g. gaia-linux-amd64.
func legacyTuiBinary() string {
	return "gaia-" + platformSuffix()
}

func platformSuffix() string {
	name := goos + "-" + goarch
	if goos == "windows" {
		name += ".exe"
	}
	return name
}

// scriptBinary finds this machine's build in r under either name.
func scriptBinary(r Release) (Asset, bool) {
	if a, ok := r.Asset(tuiBinary()); ok {
		return a, true
	}
	return r.Asset(legacyTuiBinary())
}

// tuiSums is the checksum file the install scripts verify tuiBinary against.
// Every installed GAIA finds the newest release through this name, so it
// keeps it.
const tuiSums = "gaia-tui-SHA256SUMS.txt"

// Installable reports whether r carries what kind needs to install on this
// machine. An empty kind (an install GAIA cannot replace) asks only for a
// build for this OS and architecture.
func Installable(r Release, kind Kind) bool {
	if kind == "" || kind == KindScript {
		_, bin := scriptBinary(r)
		_, sums := r.Asset(tuiSums)
		if !bin || !sums {
			return false
		}
		if kind == KindScript {
			// The one-line installer is checked against the release's checksum
			// file before it runs, so a release that ships no installer, or
			// whose checksum file does not name it, is not offered as an
			// update to a script install.
			if _, ok := r.AssetFrom(installerSums, installScriptName()); !ok {
				return false
			}
			if _, ok := r.Asset(installerSums); !ok {
				return false
			}
		}
		return true
	}
	if _, err := installerAsset(r, kind); err != nil {
		return false
	}
	_, ok := r.Asset(installerSums)
	return ok
}

// installerAsset finds the installer file for kind in r.
func installerAsset(r Release, kind Kind) (Asset, error) {
	re, err := assetPattern(kind)
	if err != nil {
		return Asset{}, err
	}
	for _, a := range r.Assets {
		if !re.MatchString(a.Name) {
			continue
		}
		// An older setup or pkg writes gaia-tui and leaves this gaia-cli on PATH beside it.
		if kind == KindWindowsSetup || kind == KindMacPkg {
			if !namesGaiaCli(r) {
				return Asset{}, fmt.Errorf("GAIA %s names the terminal gaia-tui, so its %s would leave this gaia-cli installed beside it — uninstall GAIA first, then install %s from %s", r.Tag, kind.label(), r.Tag, ReleasesPage)
			}
		}
		return a, nil
	}
	// Releases before the installers existed (v0.25.3 and older) publish none.
	if _, ok := r.Asset(installerSums); !ok {
		return Asset{}, fmt.Errorf("GAIA %s came out before GAIA had a %s installer, so this install can't switch to it — pick a newer release at %s", r.Tag, kind.label(), ReleasesPage)
	}
	return Asset{}, fmt.Errorf("GAIA %s has no %s installer for this machine — pick another release at %s", r.Tag, kind.label(), ReleasesPage)
}

// namesGaiaCli reports whether r ships the terminal as gaia-cli.
func namesGaiaCli(r Release) bool {
	for _, a := range r.Assets {
		if strings.HasPrefix(a.Name, "gaia-cli-") {
			return true
		}
	}
	return false
}

// label names kind the way a person would.
func (k Kind) label() string {
	switch k {
	case KindWindowsSetup:
		return "Windows setup"
	case KindMacPkg:
		return "macOS package"
	case KindDeb:
		return ".deb package"
	case KindRpm:
		return ".rpm package"
	}
	return string(k)
}

// installFile is the file installing r on this machine needs from the release.
func installFile(r Release, kind Kind) (Asset, error) {
	if kind != "" && kind != KindScript {
		return installerAsset(r, kind)
	}
	if a, ok := scriptBinary(r); ok {
		return a, nil
	}
	return Asset{}, fmt.Errorf("GAIA %s has no %s for this machine — pick another release at %s", r.Tag, tuiBinary(), ReleasesPage)
}

// OldestScriptTag is the oldest release whose install script honours
// GAIA_RELEASE_TAG; an older one installs the latest release whatever is asked.
const OldestScriptTag = "v0.25.1-rc3"

var oldestScriptTarget, _ = parseVersion(OldestScriptTag)

// NewPlan checks that tag can be installed here, before the TUI exits for it.
func NewPlan(r Release, pin bool) (Plan, error) {
	kind, err := DetectKind()
	if err != nil {
		return Plan{}, err
	}
	if _, err := installFile(r, kind); err != nil {
		return Plan{}, err
	}
	sums := installerSums
	if kind == KindScript {
		sums = tuiSums
		if v, ok := parseVersion(r.Tag); ok && v.less(oldestScriptTarget) {
			return Plan{}, fmt.Errorf("GAIA %s's install script can't be pinned to a version, so it would install the latest release instead — %s is the oldest version /update can switch to; for an older one, install it by hand from %s", r.Tag, OldestScriptTag, ReleasesPage)
		}
	}
	if _, ok := r.Asset(sums); !ok {
		return Plan{}, fmt.Errorf("GAIA %s publishes no %s, so it cannot be verified — pick another release at %s", r.Tag, sums, ReleasesPage)
	}
	if kind == KindScript {
		// The one-line installer is what runs, and it is checked against the
		// release's checksum file, so a release that ships no installer, or
		// whose checksum file does not name it, cannot be planned: failing
		// here keeps GAIA open instead of exiting it for an install that
		// would only fail.
		if _, ok := r.AssetFrom(installerSums, installScriptName()); !ok {
			return Plan{}, fmt.Errorf("GAIA %s publishes no %s for %s, so its installer cannot be verified — pick another release at %s", r.Tag, installScriptName(), installerSums, ReleasesPage)
		}
		if _, ok := r.Asset(installerSums); !ok {
			return Plan{}, fmt.Errorf("GAIA %s publishes no %s, so its installer cannot be verified — pick another release at %s", r.Tag, installerSums, ReleasesPage)
		}
	}
	return Plan{Tag: r.Tag, Kind: kind, Release: r, Pin: pin}, nil
}

// PlanTag plans an exact-version install, which stays pinned, once its file is
// known to be up: failing here keeps GAIA open instead of closing it for nothing.
func PlanTag(ctx context.Context, tag string) (Plan, error) {
	r, err := GetRelease(ctx, tag)
	if err != nil {
		return Plan{}, err
	}
	p, err := NewPlan(r, true)
	if err != nil {
		return Plan{}, err
	}
	file, err := installFile(r, p.Kind)
	if err != nil {
		return Plan{}, err
	}
	up, err := uploaded(ctx, file)
	if err != nil {
		return Plan{}, err
	}
	if !up {
		return Plan{}, fmt.Errorf("GAIA %s is still publishing: %s is not up yet — try again in a few minutes, or pick another release at %s", tag, file.Name, ReleasesPage)
	}
	return p, nil
}

var (
	pendingMu sync.Mutex
	pending   *Plan
)

// Schedule queues p to run once the TUI has exited.
func Schedule(p Plan) {
	pendingMu.Lock()
	defer pendingMu.Unlock()
	pending = &p
}

// Pending returns the queued install, if any.
func Pending() (Plan, bool) {
	pendingMu.Lock()
	defer pendingMu.Unlock()
	if pending == nil {
		return Plan{}, false
	}
	return *pending, true
}

// Cancel drops the queued install.
func Cancel() {
	pendingMu.Lock()
	defer pendingMu.Unlock()
	pending = nil
}

// RunPending runs the queued install, if any, in the terminal the TUI just
// gave back. Called after the TUI has closed, so the installer can replace it.
func RunPending(ctx context.Context, stdout, stderr io.Writer) error {
	p, ok := Pending()
	if !ok {
		return nil
	}
	Cancel()
	fmt.Fprintf(stdout, "Installing GAIA %s…\n", p.Tag)
	var err error
	if p.Kind == KindScript {
		err = runScript(ctx, p.Release, stdout, stderr)
	} else {
		err = runPackage(ctx, p, stdout, stderr)
	}
	if err != nil {
		return fmt.Errorf("GAIA %s was not installed: %w", p.Tag, err)
	}
	result := Awaiting{Tag: p.Tag, Pin: p.Pin}
	// Going back is not an update to undo.
	if Newer(p.Tag, Current) {
		result.Previous = TagFor(Current)
	}
	// These installers hand off to a window whose outcome only the next launch
	// knows; applying the pin now would pause updates for what may never land.
	if p.Kind == KindWindowsSetup || p.Kind == KindMacPkg {
		if err := writeKey(awaitingKey, result); err != nil {
			return fmt.Errorf("GAIA %s is installing, but its settings were not saved: %w", p.Tag, err)
		}
		return nil
	}
	if err := land(result); err != nil {
		return fmt.Errorf("GAIA %s installed, but its settings were not saved: %w", p.Tag, err)
	}
	return nil
}

// installScriptName is the one-line installer asset for this OS, which the
// release puts in its checksum file under this name.
func installScriptName() string {
	if goos == "windows" {
		return "install.ps1"
	}
	return "install.sh"
}

// scriptCommand downloads the release's one-line installer, verifies it against
// the release's checksums, and returns the command that runs it pinned to the
// release tag.
func scriptCommand(ctx context.Context, dir string, r Release) (*exec.Cmd, error) {
	if !ValidTag(r.Tag) {
		return nil, fmt.Errorf("%q is not a GAIA release tag (expected v<major>.<minor>.<patch>[-rcN]), so there is no installer to run for it", r.Tag)
	}
	script, err := downloadVerified(ctx, dir, r, installScriptName(), "installer script", io.Discard)
	if err != nil {
		return nil, err
	}
	var cmd *exec.Cmd
	if goos == "windows" {
		cmd = exec.CommandContext(ctx, "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script)
	} else {
		cmd = exec.CommandContext(ctx, "sh", script)
	}
	cmd.Env = append(os.Environ(), "GAIA_RELEASE_TAG="+r.Tag)
	return cmd, nil
}

// CanInstallCLI reports whether InstallCLI works on this OS: install.ps1 has
// no CLI-only mode.
func CanInstallCLI() bool { return goos != "windows" }

// InstallCLI installs the `gaia` Python CLI from this build's release, for an
// install whose package (.pkg, .deb, .rpm) carries only the binaries. It runs
// the one-line installer in its CLI-only mode and writes its output to out.
func InstallCLI(ctx context.Context, out io.Writer) error {
	if !CanInstallCLI() {
		return fmt.Errorf("the GAIA command line can't be installed on its own on %s", goos)
	}
	if IsDevBuild() {
		return fmt.Errorf("this is an unreleased build of GAIA (%s), so there is no release to take the command line from", Current)
	}
	dir, err := os.MkdirTemp("", "gaia-cli-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	r, err := releaseForScript(ctx, TagFor(Current))
	if err != nil {
		return err
	}
	cmd, err := scriptCommand(ctx, dir, r)
	if err != nil {
		return err
	}
	cmd.Env = append(cmd.Env, "GAIA_CLI_ONLY=1")
	cmd.Stdout, cmd.Stderr = out, out
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("the installer stopped (%w)", err)
	}
	return nil
}

// runScript re-runs the one-line installer pinned to the release tag.
func runScript(ctx context.Context, r Release, stdout, stderr io.Writer) error {
	dir, err := os.MkdirTemp("", "gaia-update-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)

	cmd, err := scriptCommand(ctx, dir, r)
	if err != nil {
		return err
	}
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, stdout, stderr

	// Windows will not overwrite a running .exe but will rename one, so move
	// this binary aside for the installer and put it back if the install fails.
	restore := func() error { return nil }
	if goos == "windows" {
		if restore, err = moveSelfAside(); err != nil {
			return err
		}
	}
	if err := cmd.Run(); err != nil {
		if rerr := restore(); rerr != nil {
			return fmt.Errorf("the installer stopped (%v), and %w", err, rerr)
		}
		return fmt.Errorf("the installer stopped (%v) — its output above says why", err)
	}
	// An installer that succeeded without writing this binary must not leave
	// the user with none.
	if err := restore(); err != nil {
		return err
	}
	return nil
}

func moveSelfAside() (func() error, error) {
	exe, err := executable()
	if err != nil {
		return nil, err
	}
	old := exe + ".old"
	_ = os.Remove(old) // a leftover from an earlier update; absent is fine
	if err := os.Rename(exe, old); err != nil {
		return nil, fmt.Errorf("cannot move %s aside for the installer: %w", exe, err)
	}
	// Puts the old binary back only when nothing replaced it.
	return func() error {
		if _, err := os.Stat(exe); !errors.Is(err, os.ErrNotExist) {
			return nil
		}
		if err := os.Rename(old, exe); err != nil {
			return fmt.Errorf("gaia-cli is missing: putting it back from %s failed (%v) — rename that file to %s by hand", old, err, exe)
		}
		return nil
	}, nil
}

// RemoveLeftover deletes the binary an earlier Windows update moved aside.
func RemoveLeftover() error {
	exe, err := executable()
	if err != nil {
		return fmt.Errorf("cannot find the running gaia-cli to tidy after an update: %w", err)
	}
	err = os.Remove(exe + ".old")
	if err == nil || errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return fmt.Errorf("cannot remove %s.old left by the last update: %w", exe, err)
}

// runPackage downloads the platform installer, verifies it against the
// release's checksums, and hands it to the system's installer.
func runPackage(ctx context.Context, p Plan, stdout, stderr io.Writer) error {
	asset, err := installerAsset(p.Release, p.Kind)
	if err != nil {
		return err
	}
	if _, ok := p.Release.Asset(installerSums); !ok {
		return fmt.Errorf("GAIA %s publishes no %s, so its installer cannot be verified", p.Tag, installerSums)
	}
	dir, err := os.MkdirTemp("", "gaia-update-")
	if err != nil {
		return err
	}
	// The Windows setup outlives this process and runs from dir, so it alone
	// keeps it; every other path, failures included, removes it.
	keepDir := false
	defer func() {
		if !keepDir {
			os.RemoveAll(dir)
		}
	}()
	file, err := downloadVerified(ctx, dir, p.Release, asset.Name, "installer", stdout)
	if err != nil {
		return err
	}

	var cmd *exec.Cmd
	switch p.Kind {
	case KindWindowsSetup:
		// Started, not waited on: setup replaces this binary, so it must
		// outlive it. Its own window takes it from here, which is also why
		// its temp folder is left for the OS to clear.
		fmt.Fprintf(stdout, "Opening the GAIA %s setup. Finish it there.\n", p.Tag)
		if err := startDetached(file); err != nil {
			return fmt.Errorf("cannot open the verified setup %s: %w", file, err)
		}
		keepDir = true
		return nil
	case KindMacPkg:
		fmt.Fprintf(stdout, "Opening the GAIA %s installer. Finish it there.\n", p.Tag)
		cmd = exec.CommandContext(ctx, "open", "-W", file)
	case KindDeb:
		cmd = exec.CommandContext(ctx, "sudo", "dpkg", "-i", file)
	case KindRpm:
		// Unsigned, so RPM 6 refuses it by default; the checksum above vouches for it.
		cmd = exec.CommandContext(ctx, "sudo", "rpm", "-U", "--oldpackage", "--nosignature", file)
	default:
		return fmt.Errorf("no installer for %s installs", p.Kind)
	}
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, stdout, stderr
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("%s stopped (%v) — its output above says why; run /update again to retry", cmd.Path, err)
	}
	return nil
}

var downloadClient = newDownloadClient(30 * time.Second)

func newDownloadClient(headerTimeout time.Duration) *http.Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.ResponseHeaderTimeout = headerTimeout
	return &http.Client{Transport: transport}
}

// downloadVerified downloads the release's checksum file and the release file
// it names, checks the copy against that checksum, and returns the copy's path.
// What runs next is the file the release published, or nothing runs: a checksum
// that is missing means the release did not publish one, and a mismatch means
// the copy is not the one the release shipped.
func downloadVerified(ctx context.Context, dir string, r Release, name, what string, stdout io.Writer) (string, error) {
	sums, ok := r.Asset(installerSums)
	if !ok {
		return "", fmt.Errorf("GAIA %s publishes no %s, so its %s cannot be verified", r.Tag, installerSums, what)
	}
	sumsPath := filepath.Join(dir, installerSums)
	if err := download(ctx, sums.URL, sumsPath); err != nil {
		return "", err
	}
	want, err := checksumFor(sumsPath, name)
	if err != nil {
		return "", err
	}
	asset, ok := r.Asset(name)
	if !ok {
		return "", fmt.Errorf("GAIA %s publishes no %s, so its %s cannot be verified", r.Tag, name, what)
	}
	file := filepath.Join(dir, name)
	if stdout != nil {
		fmt.Fprintf(stdout, "Downloading %s…\n", name)
	}
	if err := download(ctx, asset.URL, file); err != nil {
		return "", err
	}
	if got, err := sha256File(file); err != nil {
		return "", err
	} else if got != want {
		return "", fmt.Errorf("%s does not match its published checksum (expected %s, got %s) — refusing to install it; retry, and report it at https://github.com/amd/gaia/issues if it persists", name, want, got)
	}
	return file, nil
}

func download(ctx context.Context, url, dest string) error {
	return fetchTo(ctx, downloadClient, url, dest)
}

// downloadStall is how long a download may go without a byte. A var for tests.
var downloadStall = 60 * time.Second

var errDownloadStalled = errors.New("the server stopped sending")

// stallReader restarts timer on every byte, so it fires after limit of silence.
type stallReader struct {
	r     io.Reader
	timer *time.Timer
	limit time.Duration
}

func (s *stallReader) Read(p []byte) (int, error) {
	n, err := s.r.Read(p)
	if n > 0 {
		s.timer.Reset(s.limit)
	}
	return n, err
}

func fetchTo(ctx context.Context, client *http.Client, url, dest string) error {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return err
	}
	// No overall timeout: an installer is large. A server that never answers
	// fails through the client's header timeout, one that goes quiet through
	// stallReader.
	resp, err := client.Do(req)
	if err != nil {
		return fmt.Errorf("cannot download %s: %w", url, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("cannot download %s: %s", url, resp.Status)
	}
	f, err := os.Create(dest)
	if err != nil {
		return err
	}
	stall := time.AfterFunc(downloadStall, func() { cancel(errDownloadStalled) })
	defer stall.Stop()
	if _, err := io.Copy(f, &stallReader{resp.Body, stall, downloadStall}); err != nil {
		f.Close()
		if errors.Is(context.Cause(ctx), errDownloadStalled) {
			err = fmt.Errorf("%w for %s; check your connection and try again", errDownloadStalled, downloadStall)
		}
		return fmt.Errorf("download of %s stopped: %w", url, err)
	}
	return f.Close()
}

// checksumFor reads name's digest out of a sha256sum-format file.
func checksumFor(sumsPath, name string) (string, error) {
	f, err := os.Open(sumsPath)
	if err != nil {
		return "", err
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		fields := strings.Fields(sc.Text())
		if len(fields) == 2 && strings.TrimPrefix(fields[1], "*") == name {
			return strings.ToLower(fields[0]), nil
		}
	}
	if err := sc.Err(); err != nil {
		return "", err
	}
	return "", fmt.Errorf("%s has no checksum for %s — refusing to install an unverified file", installerSums, name)
}

func sha256File(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
