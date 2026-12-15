// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package update

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func withHome(t *testing.T) string {
	t.Helper()
	home := t.TempDir()
	prev := homeDir
	homeDir = func() (string, error) { return home, nil }
	t.Cleanup(func() { homeDir = prev })
	return home
}

func TestNewerOrdersFinalsAndCandidates(t *testing.T) {
	cases := []struct {
		tag, current string
		want         bool
	}{
		{"v0.26.0", "0.25.0", true},
		{"v0.25.0", "0.25.0", false},
		{"v0.24.9", "0.25.0", false},
		{"v0.25.1", "0.25.1-rc.4", true},     // the final upgrades its candidate
		{"v0.25.1-rc5", "0.25.1-rc.4", true}, // a later candidate
		{"v0.25.1-rc4", "0.25.1", false},     // a candidate never beats its final
		{"v0.25.1-rc4", "0.25.1-rc.4", false},
		{"v0.26.0", "dev", false}, // a dev build is never behind
		{"latest", "0.25.0", false},
	}
	for _, c := range cases {
		if got := Newer(c.tag, c.current); got != c.want {
			t.Errorf("Newer(%q, %q) = %v, want %v", c.tag, c.current, got, c.want)
		}
	}
	if !SameVersion("v0.25.1-rc4", "0.25.1-rc.4") {
		t.Error("a tag and the binary's spelling of the same candidate must match")
	}
}

func TestValidTagMatchesTheInstallScripts(t *testing.T) {
	for _, ok := range []string{"v0.25.0", "v1.2.3", "v0.25.1-rc2"} {
		if !ValidTag(ok) {
			t.Errorf("ValidTag(%q) = false", ok)
		}
	}
	for _, bad := range []string{"0.25.0", "v0.25", "v0.25.0-rc0", "v0.25.0-beta", "v0.25.0/../x", "latest", ""} {
		if ValidTag(bad) {
			t.Errorf("ValidTag(%q) = true", bad)
		}
	}
}

func TestLatestSkipsCandidatesUnlessRunningOne(t *testing.T) {
	rs := []Release{{Tag: "v0.26.0-rc1", Prerelease: true}, {Tag: "v0.25.0"}}
	if r, _ := Latest(rs, "0.25.0", false); r.Tag != "v0.25.0" {
		t.Errorf("a final install was offered %s", r.Tag)
	}
	if r, _ := Latest(rs, "0.25.1-rc.1", false); r.Tag != "v0.26.0-rc1" {
		t.Errorf("an RC tester was offered %s", r.Tag)
	}
}

func TestConfigDefaultsOffAndKeepsOtherKeys(t *testing.T) {
	home := withHome(t)
	cfg, err := ReadConfig()
	if err != nil || cfg.AutoUpdate || cfg.PinnedVersion != "" {
		t.Fatalf("defaults = %+v, %v; want auto-update off, no pin", cfg, err)
	}
	path := filepath.Join(home, ".gaia", "update-config.json")
	os.MkdirAll(filepath.Dir(path), 0o755)
	os.WriteFile(path, []byte(`{"feedUrl":"https://feed","pinnedVersion":"v0.20.0"}`), 0o644)

	if err := SetAutoUpdate(true); err != nil {
		t.Fatal(err)
	}
	if err := SetPin("v0.24.0"); err != nil {
		t.Fatal(err)
	}
	var raw map[string]any
	data, _ := os.ReadFile(path)
	json.Unmarshal(data, &raw)
	want := map[string]any{"feedUrl": "https://feed", "pinnedVersion": "v0.20.0", "autoUpdate": true, "tuiPinnedVersion": "v0.24.0"}
	for k, v := range want {
		if raw[k] != v {
			t.Errorf("%s = %v, want %v (whole file: %s)", k, raw[k], v, data)
		}
	}
	cfg, _ = ReadConfig()
	if !cfg.AutoUpdate || cfg.PinnedVersion != "v0.24.0" {
		t.Errorf("read back %+v", cfg)
	}
	if err := SetPin(""); err != nil {
		t.Fatal(err)
	}
	if cfg, _ = ReadConfig(); cfg.PinnedVersion != "" {
		t.Errorf("unpin left %q", cfg.PinnedVersion)
	}
}

func TestBrokenConfigIsAnErrorNotTheDefaults(t *testing.T) {
	home := withHome(t)
	path := filepath.Join(home, ".gaia", "update-config.json")
	os.MkdirAll(filepath.Dir(path), 0o755)
	os.WriteFile(path, []byte(`{not json`), 0o644)
	if _, err := ReadConfig(); err == nil || !strings.Contains(err.Error(), path) {
		t.Fatalf("err = %v, want one naming %s", err, path)
	}
	if err := SetAutoUpdate(true); err == nil {
		t.Fatal("writing over a broken file must fail, not replace it")
	}
}

func TestListReleasesKeepsGAIATagsAndSortsNewestFirst(t *testing.T) {
	withGitHub(t, &fakeGitHub{
		feed:   atom("v0.24.0", "agent-pkg-gaia-v0.3.3", "v0.25.1-rc2", "v0.25.0", "nightly"),
		latest: "v0.25.0",
	})
	rs, err := ListReleases(context.Background(), "0.25.0")
	if err != nil {
		t.Fatal(err)
	}
	var tags []string
	for _, r := range rs {
		tags = append(tags, r.Tag)
	}
	if got := strings.Join(tags, ","); got != "v0.25.1-rc2,v0.25.0,v0.24.0" {
		t.Errorf("tags = %s", got)
	}
}

func TestListReleasesSaysWhyItFailed(t *testing.T) {
	withGitHub(t, &fakeGitHub{feedCode: http.StatusServiceUnavailable, latest: "v0.25.0"})
	_, err := ListReleases(context.Background(), "0.25.0")
	if err == nil || !strings.Contains(err.Error(), "503") || !strings.Contains(err.Error(), ReleasesPage) {
		t.Fatalf("err = %v", err)
	}
}

func TestGetReleaseLooksUpAnyTag(t *testing.T) {
	withGitHub(t, &fakeGitHub{sums: tuiFiles("v0.20.0")})
	if r, err := GetRelease(context.Background(), "v0.20.0"); err != nil || r.Tag != "v0.20.0" || len(r.Assets) == 0 {
		t.Fatalf("got %+v, %v", r, err)
	}
	if _, err := GetRelease(context.Background(), "v0.19.0"); err == nil || !strings.Contains(err.Error(), "no such release") {
		t.Fatalf("missing tag err = %v", err)
	}
	if _, err := GetRelease(context.Background(), "../../x"); err == nil {
		t.Fatal("a malformed tag must be refused before any request")
	}
}

func withExecutable(t *testing.T, path, os string) {
	t.Helper()
	prevExe, prevOS, prevSetup := executable, goos, windowsSetupDir
	executable = func() (string, error) { return path, nil }
	goos = os
	windowsSetupDir = func() string { return `C:\Programs\GAIA Terminal Hub` }
	t.Cleanup(func() { executable, goos, windowsSetupDir = prevExe, prevOS, prevSetup })
}

func TestDetectKind(t *testing.T) {
	home := withHome(t)
	scriptExe := filepath.Join(home, ".gaia", "bin", "gaia-cli")

	withExecutable(t, scriptExe, "linux")
	if k, err := DetectKind(); err != nil || k != KindScript {
		t.Errorf("~/.gaia/bin → %q, %v; want script", k, err)
	}
	withExecutable(t, `C:\Programs\GAIA Terminal Hub\gaia-cli.exe`, "windows")
	if k, _ := DetectKind(); k != KindWindowsSetup {
		t.Errorf("windows setup install → %q", k)
	}
	withExecutable(t, `D:\tools\gaia-cli.exe`, "windows")
	if _, err := DetectKind(); err == nil {
		t.Error("an exe outside the setup's folder must not be taken for a setup install")
	}
	withExecutable(t, "/usr/local/bin/gaia-cli", "darwin")
	if k, _ := DetectKind(); k != KindMacPkg {
		t.Errorf("macOS pkg install → %q", k)
	}
	withExecutable(t, filepath.Join(home, "src", "gaia-cli"), "linux")
	if _, err := DetectKind(); err == nil || !strings.Contains(err.Error(), "cannot update itself") {
		t.Errorf("a hand-built binary must refuse, got %v", err)
	}
}

func TestNewPlanNeedsAVerifiableInstaller(t *testing.T) {
	withHome(t)
	withExecutable(t, `C:\Programs\GAIA Terminal Hub\gaia-cli.exe`, "windows")
	setup := Asset{Name: "gaia-0.26.0-win-x64-setup.exe", URL: "https://x/setup.exe"}
	sums := Asset{Name: installerSums, URL: "https://x/sums"}

	if _, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{sums}}, false); err == nil {
		t.Error("a release without a Windows setup must be refused")
	}
	if _, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{setup}}, false); err == nil {
		t.Error("a release without checksums must be refused")
	}
	// The desktop app's own setup is not the GAIA setup.
	ui := Asset{Name: "gaia-agent-ui-0.26.0-x64-setup.exe"}
	if _, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{ui, sums}}, false); err == nil {
		t.Error("the Agent UI setup was taken for the GAIA setup")
	}
	p, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{setup, sums, {Name: tuiBinary()}}}, true)
	if err != nil || p.Kind != KindWindowsSetup || !p.Pin {
		t.Fatalf("plan = %+v, %v", p, err)
	}
}

// A setup or pkg from before the rename writes gaia-tui and leaves this
// gaia-cli on PATH, still the newer version.
func TestNewPlanRefusesAPackageFromBeforeGaiaCli(t *testing.T) {
	home := withHome(t)
	prevArch := goarch
	t.Cleanup(func() { goarch = prevArch })
	for _, c := range []struct {
		exe, os, installer, legacy string
	}{
		{`C:\Programs\GAIA Terminal Hub\gaia-cli.exe`, "windows", "gaia-0.25.4-win-x64-setup.exe", "gaia-windows-amd64.exe"},
		{"/usr/local/bin/gaia-cli", "darwin", "gaia-0.25.4-darwin-arm64.pkg", "gaia-darwin-arm64"},
	} {
		withExecutable(t, c.exe, c.os)
		if c.os == "darwin" {
			goarch = "arm64"
		}
		old := Release{Tag: "v0.25.4", Assets: []Asset{{Name: c.installer}, {Name: installerSums}, {Name: c.legacy}}}
		if _, err := NewPlan(old, true); err == nil || !strings.Contains(err.Error(), "uninstall GAIA first") {
			t.Errorf("%s: a pre-gaia-cli installer must be refused, got %v", c.os, err)
		}
		if Installable(old, mustKind(t)) {
			t.Errorf("%s: a pre-gaia-cli installer must not be offered", c.os)
		}
	}
	// The one-line installer replaces gaia-cli itself, so it can still go back.
	withExecutable(t, filepath.Join(home, ".gaia", "bin", "gaia-cli.exe"), "windows")
	goarch = "amd64"
	old := Release{Tag: "v0.25.4", Assets: []Asset{
		{Name: tuiSums},
		{Name: "gaia-windows-amd64.exe"},
		{Name: installScriptName(), Sums: installerSums},
		{Name: installerSums},
	}}
	if _, err := NewPlan(old, true); err != nil {
		t.Errorf("a script install must still go back before the rename: %v", err)
	}
}

func mustKind(t *testing.T) Kind {
	t.Helper()
	k, err := DetectKind()
	if err != nil {
		t.Fatal(err)
	}
	return k
}

// A release after the rename carries both names; one from before it only
// the older one, and switching back to it must still work.
func TestScriptInstallTakesTheGaiaCliBuildAndElseTheOlderName(t *testing.T) {
	withScriptInstall(t)
	sums := Asset{Name: tuiSums}
	renamed := Asset{Name: "gaia-cli-linux-amd64"}
	older := Asset{Name: "gaia-linux-amd64"}

	got, err := installFile(Release{Tag: "v0.27.0", Assets: []Asset{older, renamed, sums}}, KindScript)
	if err != nil || got.Name != renamed.Name {
		t.Errorf("with both names = %q, %v; want %q", got.Name, err, renamed.Name)
	}
	before := Release{Tag: "v0.25.0", Assets: []Asset{older, sums, {Name: installScriptName(), Sums: installerSums}, {Name: installerSums}}}
	got, err = installFile(before, KindScript)
	if err != nil || got.Name != older.Name {
		t.Errorf("before the rename = %q, %v; want %q", got.Name, err, older.Name)
	}
	if !Installable(before, KindScript) {
		t.Error("a release from before the rename must stay installable")
	}
}

func TestNewPlanNeedsAVerifiableScriptBuild(t *testing.T) {
	withScriptInstall(t)
	build := Asset{Name: "gaia-linux-amd64"}
	sums := Asset{Name: tuiSums}
	if _, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{sums}}, false); err == nil {
		t.Error("a release with no build for this machine must be refused")
	}
	if _, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{build}}, false); err == nil {
		t.Error("a build with no checksums must be refused")
	}
	if _, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{build, sums}}, false); err == nil {
		t.Error("a script build without its one-line installer must be refused")
	}
	if _, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{build, sums, {Name: installScriptName()}}}, false); err == nil {
		t.Error("a script build whose installer has no checksum must be refused")
	}
	if p, err := NewPlan(Release{Tag: "v0.26.0", Assets: []Asset{build, sums, {Name: installScriptName(), Sums: installerSums}, {Name: installerSums}}}, false); err != nil || p.Kind != KindScript {
		t.Fatalf("plan = %+v, %v", p, err)
	}
}

func TestScriptRollbackStopsAtTheFirstScriptThatHonoursTheTag(t *testing.T) {
	withScriptInstall(t)
	assets := []Asset{{Name: "gaia-linux-amd64"}, {Name: tuiSums}, {Name: installScriptName(), Sums: installerSums}, {Name: installerSums}}
	for _, tag := range []string{"v0.25.1-rc3", "v0.25.1", "v0.26.0"} {
		if _, err := NewPlan(Release{Tag: tag, Assets: assets}, true); err != nil {
			t.Errorf("%s: %v; its install script honours GAIA_RELEASE_TAG", tag, err)
		}
	}
	for _, tag := range []string{"v0.25.1-rc2", "v0.25.0", "v0.25.0-rc19", "v0.20.0"} {
		_, err := NewPlan(Release{Tag: tag, Assets: assets}, true)
		if err == nil || !strings.Contains(err.Error(), "v0.28.0 is the oldest") {
			t.Errorf("%s: err = %v; its install script would install the latest release", tag, err)
		}
	}
	unlisted := []Asset{{Name: "gaia-linux-amd64"}, {Name: tuiSums}, {Name: installerSums}}
	_, err := NewPlan(Release{Tag: "v0.27.2", Assets: unlisted}, true)
	if err == nil || !strings.Contains(err.Error(), "pick v0.28.0 or newer, or install v0.27.2 by hand") {
		t.Errorf("v0.27.2: err = %v; want it to say which releases it can switch to", err)
	}
}

func TestScheduleAndCancel(t *testing.T) {
	t.Cleanup(Cancel)
	if _, ok := Pending(); ok {
		t.Fatal("nothing should be pending")
	}
	Schedule(Plan{Tag: "v0.26.0"})
	if p, ok := Pending(); !ok || p.Tag != "v0.26.0" {
		t.Fatalf("pending = %+v, %v", p, ok)
	}
	Cancel()
	if err := RunPending(context.Background(), nil, nil); err != nil {
		t.Fatalf("nothing pending must be a no-op, got %v", err)
	}
}

func TestChecksumFor(t *testing.T) {
	path := filepath.Join(t.TempDir(), installerSums)
	os.WriteFile(path, []byte("ABC123  gaia_0.26.0_amd64.deb\ndef456 *gaia-0.26.0.x86_64.rpm\n"), 0o644)
	if got, err := checksumFor(path, "gaia_0.26.0_amd64.deb"); err != nil || got != "abc123" {
		t.Errorf("deb = %q, %v", got, err)
	}
	if got, _ := checksumFor(path, "gaia-0.26.0.x86_64.rpm"); got != "def456" {
		t.Errorf("binary-mode line = %q", got)
	}
	if _, err := checksumFor(path, "other.pkg"); err == nil {
		t.Error("a file with no checksum must be refused")
	}
}

func TestSummary(t *testing.T) {
	prev := Current
	Current = "0.25.0"
	t.Cleanup(func() { Current = prev })
	st := Status{Current: "0.25.0", Latest: Release{Tag: "v0.26.0"}, Available: true}
	if s := st.Summary(); !strings.Contains(s, "v0.26.0 is available") || !strings.Contains(s, "Auto-update is off") {
		t.Errorf("summary = %q", s)
	}
	st.Config.PinnedVersion = "v0.24.0"
	if s := st.Summary(); !strings.Contains(s, "pinned v0.24.0") {
		t.Errorf("pinned summary = %q", s)
	}
}

func TestAFailedInstallKeepsThePin(t *testing.T) {
	withHome(t)
	if err := SetPin("v0.20.0"); err != nil {
		t.Fatal(err)
	}
	// A package kind whose installer is missing fails before running anything.
	Schedule(Plan{Tag: "v0.26.0", Kind: KindDeb, Release: Release{Tag: "v0.26.0"}})
	if err := RunPending(context.Background(), io.Discard, io.Discard); err == nil {
		t.Fatal("a release with no installer must fail")
	}
	if cfg, _ := ReadConfig(); cfg.PinnedVersion != "v0.20.0" {
		t.Errorf("a failed install changed the pin to %q", cfg.PinnedVersion)
	}
}

func TestMoveSelfAsideRestoresAMissingBinary(t *testing.T) {
	dir := t.TempDir()
	exe := filepath.Join(dir, "gaia-cli.exe")
	os.WriteFile(exe, []byte("old"), 0o755)
	prev := executable
	executable = func() (string, error) { return exe, nil }
	t.Cleanup(func() { executable = prev })

	restore, err := moveSelfAside()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(exe); !os.IsNotExist(err) {
		t.Fatal("the binary was not moved aside")
	}
	// The installer "succeeded" without writing a new binary.
	if err := restore(); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(exe); string(b) != "old" {
		t.Fatal("the old binary was not put back")
	}

	restore, _ = moveSelfAside()
	os.WriteFile(exe, []byte("new"), 0o755) // the installer wrote one
	restore()
	if b, _ := os.ReadFile(exe); string(b) != "new" {
		t.Fatal("restore overwrote the freshly installed binary")
	}
}
