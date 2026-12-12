// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package update

import (
	"context"
	"net/http"
	"net/url"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestTheInstallerComesFromTheReleasesDownloadOverHTTPSAndIsPinned(t *testing.T) {
	withGitHub(t, &fakeGitHub{sums: map[string]string{
		"v0.27.1/" + installerSums: sumsOf("install.sh", "install.ps1"),
	}})
	assets, err := releaseFiles(context.Background(), "v0.27.1", installerSums)
	if err != nil {
		t.Fatal(err)
	}
	var script Asset
	for _, a := range assets {
		if a.Name == "install.sh" {
			script = a
		}
	}
	if script.URL == "" {
		t.Fatalf("releaseFiles named no install.sh: %+v", assets)
	}
	u, err := url.Parse(script.URL)
	if err != nil {
		t.Fatal(err)
	}
	if u.Scheme != "https" || u.Host != "github.com" {
		t.Errorf("installer script URL %s is not HTTPS on github.com", u)
	}
	if !strings.Contains(u.Path, "/download/v0.27.1/") {
		t.Errorf("installer script URL %s is not pinned to the release", u)
	}
}

func TestInstallScriptNameIsTheOneLineInstallerForThisOS(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("the name is computed with the OS vars")
	}
	if got := installScriptName(); got != "install.sh" {
		t.Errorf("installScriptName = %q, want install.sh", got)
	}
	prev := goos
	goos = "windows"
	t.Cleanup(func() { goos = prev })
	if got := installScriptName(); got != "install.ps1" {
		t.Errorf("installScriptName = %q, want install.ps1", got)
	}
}

func TestScriptCommandRunsTheReleasesOwnVerifiedInstaller(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("runs install.sh under sh")
	}
	scriptName := installScriptName()
	body := "exit 0\n"
	r := scriptRelease(t, scriptName, sha256Hex(body)+"  "+scriptName+"\n", http.StatusOK, body)
	dir := t.TempDir()
	cmd, err := scriptCommand(context.Background(), dir, r)
	if err != nil {
		t.Fatal(err)
	}
	if got, err := sha256File(filepath.Join(dir, scriptName)); err != nil {
		t.Fatal(err)
	} else if got != sha256Hex(body) {
		t.Errorf("the installer that would run is %q, want the release's checksum of %q", got, body)
	}
	if len(cmd.Args) < 2 || cmd.Args[1] != filepath.Join(dir, scriptName) {
		t.Errorf("the command runs %v, want the verified file beside it", cmd.Args)
	}
}

func TestAScriptThatMatchesItsChecksumRuns(t *testing.T) {
	scriptName := installScriptName()
	body := "exit 0\n"
	r := scriptRelease(t, scriptName, sha256Hex(body)+"  "+scriptName+"\n", http.StatusOK, body)
	cmd, err := scriptCommand(context.Background(), t.TempDir(), r)
	if err != nil {
		t.Fatal(err)
	}
	if cmd == nil {
		t.Fatal("a checksum that matches is not refused, so the installer must run")
	}
}

func TestAScriptWithoutAChecksumIsRefused(t *testing.T) {
	scriptName := installScriptName()
	r := scriptRelease(t, scriptName, sha256Hex("exit 0\n")+"  other.sh\n", http.StatusOK, "exit 0\n")
	if _, err := scriptCommand(context.Background(), t.TempDir(), r); err == nil ||
		!strings.Contains(err.Error(), "has no checksum for "+scriptName) {
		t.Fatalf("err = %v; want one naming the missing checksum", err)
	}
}

func TestAScriptThatDoesNotMatchItsChecksumIsRefused(t *testing.T) {
	scriptName := installScriptName()
	r := scriptRelease(t, scriptName, sha256Hex("the real script")+"  "+scriptName+"\n", http.StatusOK, "the real script\n")
	if _, err := scriptCommand(context.Background(), t.TempDir(), r); err == nil ||
		!strings.Contains(err.Error(), "does not match its published checksum") {
		t.Fatalf("err = %v; want a mismatch refused", err)
	}
}

func TestScriptCommandRefusesATagThatIsNotARelease(t *testing.T) {
	for _, tag := range []string{
		"", "main", "v0.26.0/../../evil", "..", "v0.26.0%2F..", `v0.26.0\..\x`,
		"v0.26.0?x=", "v0.26.0#", "V0.26.0", "v0.26.0-rc0", "v0.26", "v0.26.0 ",
		"v０.26.0", "refs/tags/v0.26.0",
	} {
		if _, err := scriptCommand(context.Background(), t.TempDir(), Release{Tag: tag}); err == nil {
			t.Errorf("tag %q was accepted", tag)
		}
	}
}
