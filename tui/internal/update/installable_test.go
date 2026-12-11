// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package update

import (
	"context"
	"strings"
	"testing"
)

func TestCheckSkipsAReleaseWithNothingForThisMachine(t *testing.T) {
	prev := Current
	Current = "0.24.0"
	t.Cleanup(func() { Current = prev })
	// v0.26.0 carries only the desktop app's setup; v0.25.0 shipped no
	// Terminal UI Windows setup at all.
	withGitHub(t, &fakeGitHub{
		feed:   atom("v0.26.0", "v0.25.1", "v0.25.0"),
		latest: "v0.26.0",
		sums: map[string]string{
			"v0.26.0/" + installerSums: sumsOf("gaia-agent-ui-0.26.0-x64-setup.exe"),
			"v0.25.1/" + installerSums: sumsOf("gaia-0.25.1-win-x64-setup.exe"),
			"v0.25.1/" + tuiSums:       sumsOf("gaia-cli-linux-amd64"),
			"v0.25.0/" + installerSums: sumsOf("gaia_0.25.0_amd64.deb"),
			"v0.25.0/" + tuiSums:       sumsOf("gaia-windows-amd64.exe"),
		},
	})

	withHome(t)
	withExecutable(t, `C:\Programs\GAIA Terminal Hub\gaia-cli.exe`, "windows")
	st, err := Check(context.Background())
	if err != nil || !st.Available || st.Latest.Tag != "v0.25.1" {
		t.Fatalf("windows setup install offered %q (%v, %v); want v0.25.1", st.Latest.Tag, st.Available, err)
	}
	if len(st.Releases) != 3 {
		t.Errorf("/update list must still show every release, got %d", len(st.Releases))
	}

	// A script install on arm64 Linux needs that build, and none ships it.
	withScriptInstall(t)
	goarch = "arm64"
	st, err = Check(context.Background())
	if err != nil || st.Available || st.Latest.Tag != "" {
		t.Fatalf("arm64 script install offered %q (%v, %v); want nothing", st.Latest.Tag, st.Available, err)
	}
	if st.Unsupported.Tag != "v0.26.0" || !strings.Contains(st.Summary(), "no installer for this machine") {
		t.Errorf("arm64 must hear v0.26.0 is out but not installable here, got %q", st.Summary())
	}

	// A binary no installer put there is offered only a release with a build
	// for this OS and architecture.
	home := withHome(t)
	withExecutable(t, home+"/src/gaia-cli.exe", "windows")
	goarch = "amd64"
	st, err = Check(context.Background())
	if err != nil || st.Latest.Tag != "v0.25.0" {
		t.Fatalf("hand-placed binary offered %q (%v); want v0.25.0", st.Latest.Tag, err)
	}
}

func TestInstallableMatchesThisMachinesArch(t *testing.T) {
	withHome(t)
	sums := Asset{Name: installerSums}
	amd := Release{Tag: "v0.26.0", Assets: []Asset{{Name: "gaia_0.26.0_amd64.deb"}, {Name: "gaia-0.26.0.x86_64.rpm"}, sums}}
	arm := Release{Tag: "v0.26.0", Assets: []Asset{{Name: "gaia_0.26.0_arm64.deb"}, {Name: "gaia-0.26.0.aarch64.rpm"}, sums}}
	prevArch := goarch
	t.Cleanup(func() { goarch = prevArch })
	for _, c := range []struct {
		arch string
		r    Release
		want bool
	}{
		{"amd64", amd, true}, {"amd64", arm, false},
		{"arm64", arm, true}, {"arm64", amd, false},
	} {
		goarch = c.arch
		for _, k := range []Kind{KindDeb, KindRpm} {
			if got := Installable(c.r, k); got != c.want {
				t.Errorf("%s on %s with %v = %v, want %v", k, c.arch, c.r.Assets, got, c.want)
			}
		}
	}
	goarch = "amd64"
	if Installable(Release{Tag: "v0.26.0", Assets: []Asset{{Name: "gaia_0.26.0_amd64.deb"}}}, KindDeb) {
		t.Error("an installer with no checksums was taken as installable")
	}
	if Installable(Release{Tag: "v0.26.0", Assets: []Asset{{Name: "gaia-linux-amd64"}}}, KindScript) {
		t.Error("a script build with no checksums was taken as installable")
	}
}

func TestInstallerNamesRejectPathSeparators(t *testing.T) {
	prevArch := goarch
	t.Cleanup(func() { goarch = prevArch })
	goarch = "amd64"
	bad := map[Kind][]string{
		KindWindowsSetup: {`gaia-0.26.0\..\evil-win-x64-setup.exe`, "gaia-0.26.0/../evil-win-x64-setup.exe"},
		KindMacPkg:       {`gaia-0.26.0\x-darwin-x64.pkg`},
		KindDeb:          {`gaia_0.26.0\x_amd64.deb`, "gaia_0.26.0/x_amd64.deb"},
		KindRpm:          {`gaia-0.26.0\x.x86_64.rpm`},
	}
	for kind, names := range bad {
		re, err := assetPattern(kind)
		if err != nil {
			t.Fatal(err)
		}
		for _, n := range names {
			if re.MatchString(n) {
				t.Errorf("%s pattern accepted %q", kind, n)
			}
		}
	}
	// The real asset names of v0.25.2-rc3 still match.
	good := map[Kind]string{
		KindWindowsSetup: "gaia-0.25.2-rc.3-win-x64-setup.exe",
		KindMacPkg:       "gaia-0.25.2-rc.3-darwin-x64.pkg",
		KindDeb:          "gaia_0.25.2-rc.3_amd64.deb",
		KindRpm:          "gaia-0.25.2-rc.3.x86_64.rpm",
	}
	for kind, n := range good {
		if re, _ := assetPattern(kind); !re.MatchString(n) {
			t.Errorf("%s pattern rejected the real asset %q", kind, n)
		}
	}
}

func TestCheckHidesAScriptReleaseWithoutItsInstallerOrChecksum(t *testing.T) {
	withScriptInstall(t)
	onVersion(t, "0.25.1")
	// v0.26.0 predates the one-line installer being a release asset: it has
	// the terminal binary and its checksums, but no install.sh and no
	// installer checksums. Running it would only find out after GAIA exits.
	withGitHub(t, &fakeGitHub{
		feed:   atom("v0.26.0", "v0.25.2"),
		latest: "v0.26.0",
		sums: merged(
			map[string]string{"v0.26.0/" + tuiSums: sumsOf("gaia-linux-amd64")},
			tuiFiles("v0.25.2"),
		),
	})

	st, err := Check(context.Background())
	if err != nil || !st.Available || st.Latest.Tag != "v0.25.2" {
		t.Fatalf("offered %q (%v, %v); want v0.25.2", st.Latest.Tag, st.Available, err)
	}
	if st.Unsupported.Tag != "v0.26.0" {
		t.Errorf("v0.26.0 must be named as uninstallable, got %q", st.Unsupported.Tag)
	}
	if len(st.Releases) != 2 {
		t.Errorf("/update list must still name every release, got %d", len(st.Releases))
	}
	if _, err := NewPlan(st.Releases[0], false); err == nil || !strings.Contains(err.Error(), installScriptName()) {
		t.Errorf("NewPlan(v0.26.0) = %v; want it refused before GAIA exits", err)
	}
}

// A release can carry the installer checksum file yet not list the installer
// in it. The asset list is parsed from that file, so the entry is absent, and
// the install would fail only after GAIA exits if it were offered.
func TestAScriptReleaseWhoseChecksumsOmitTheInstallerIsRefused(t *testing.T) {
	withScriptInstall(t)
	onVersion(t, "0.25.1")
	withGitHub(t, &fakeGitHub{
		feed:   atom("v0.26.0", "v0.25.2"),
		latest: "v0.26.0",
		sums: merged(
			map[string]string{
				"v0.26.0/" + tuiSums:       sumsOf("gaia-linux-amd64"),
				"v0.26.0/" + installerSums: sumsOf("gaia-0.26.0-win-x64-setup.exe"),
			},
			tuiFiles("v0.25.2"),
		),
	})
	r, err := GetRelease(context.Background(), "v0.26.0")
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := r.Asset(installerSums); !ok {
		t.Fatal("the fixture must carry the checksum file")
	}
	if Installable(r, KindScript) {
		t.Error("a release whose checksum file omits the installer was taken as installable")
	}
	if _, err := NewPlan(r, false); err == nil || !strings.Contains(err.Error(), installScriptName()) {
		t.Errorf("NewPlan = %v; want it refused before GAIA exits", err)
	}
	st, err := Check(context.Background())
	if err != nil || !st.Available || st.Latest.Tag != "v0.25.2" {
		t.Fatalf("offered %q (%v, %v); want v0.25.2", st.Latest.Tag, st.Available, err)
	}
	if st.Unsupported.Tag != "v0.26.0" {
		t.Errorf("v0.26.0 must be named as uninstallable, got %q", st.Unsupported.Tag)
	}
}

// A checksum in the wrong manifest must not count: the installer is verified
// against gaia-installers-SHA256SUMS.txt, so only that file naming it makes
// the install safe to schedule.
func TestAScriptChecksummedInTheWrongManifestIsRefused(t *testing.T) {
	withScriptInstall(t)
	withGitHub(t, &fakeGitHub{sums: map[string]string{
		"v0.26.0/" + tuiSums:       sumsOf("gaia-linux-amd64", installScriptName()),
		"v0.26.0/" + installerSums: sumsOf("gaia-0.26.0-win-x64-setup.exe"),
	}})
	r, err := GetRelease(context.Background(), "v0.26.0")
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := r.Asset(installScriptName()); !ok {
		t.Fatal("the fixture must merge the wrongly listed installer into the release")
	}
	if Installable(r, KindScript) {
		t.Error("an installer the checksum file it is verified against does not name was taken as installable")
	}
	if _, err := NewPlan(r, false); err == nil || !strings.Contains(err.Error(), installerSums) {
		t.Errorf("NewPlan = %v; want it refused before GAIA exits", err)
	}
}

func TestGoingBackBeforeTheInstallersExistedSaysWhy(t *testing.T) {
	// v0.25.3 shipped the Terminal UI binaries only: no setup, .pkg, .deb or .rpm.
	withGitHub(t, &fakeGitHub{
		feed:   atom("v0.25.4", "v0.25.3"),
		latest: "v0.25.4",
		sums: map[string]string{
			"v0.25.4/" + installerSums: sumsOf("gaia-0.25.4-win-x64-setup.exe"),
			"v0.25.3/" + tuiSums:       sumsOf("gaia-windows-amd64.exe"),
		},
	})
	withHome(t)
	withExecutable(t, `C:\Programs\GAIA Terminal Hub\gaia-cli.exe`, "windows")

	_, err := PlanTag(context.Background(), "v0.25.3")
	if err == nil || !strings.Contains(err.Error(), "came out before GAIA had a Windows setup installer") {
		t.Fatalf("going back to v0.25.3 from a Windows setup install said %v; want why it can't", err)
	}
}
