// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package update

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// withScriptURL points the installer-script download at format (tag, name).
func withScriptURL(t *testing.T, format string) {
	t.Helper()
	prev := installScriptURL
	installScriptURL = format
	t.Cleanup(func() { installScriptURL = prev })
}

func TestTheInstallerScriptComesFromTheReleaseTagOverHTTPS(t *testing.T) {
	u, err := url.Parse(fmt.Sprintf(installScriptURL, "v0.27.1", "install.sh"))
	if err != nil {
		t.Fatal(err)
	}
	if u.Scheme != "https" || u.Host != "raw.githubusercontent.com" {
		t.Errorf("installer script URL %s is not HTTPS on raw.githubusercontent.com", u)
	}
	if !strings.Contains(u.Path, "/amd/gaia/v0.27.1/") {
		t.Errorf("installer script URL %s is not pinned to the tag", u)
	}
}

func TestScriptCommandAsksForTheTagsOwnScript(t *testing.T) {
	var got []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got = append(got, r.URL.Path)
		fmt.Fprintln(w, "exit 0")
	}))
	t.Cleanup(srv.Close)
	withScriptURL(t, srv.URL+"/%s/%s")
	for _, os_ := range []string{"linux", "windows"} {
		prev := goos
		goos = os_
		_, err := scriptCommand(context.Background(), t.TempDir(), "v0.26.0-rc2")
		goos = prev
		if err != nil {
			t.Fatalf("%s: %v", os_, err)
		}
	}
	want := []string{"/v0.26.0-rc2/install.sh", "/v0.26.0-rc2/install.ps1"}
	if strings.Join(got, ",") != strings.Join(want, ",") {
		t.Errorf("requested %v, want %v", got, want)
	}
}

func TestScriptCommandRefusesATagThatIsNotARelease(t *testing.T) {
	var hits int
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		hits++
		fmt.Fprintln(w, "exit 0")
	}))
	t.Cleanup(srv.Close)
	withScriptURL(t, srv.URL+"/%s/%s")
	for _, tag := range []string{
		"", "main", "v0.26.0/../../evil", "..", "v0.26.0%2F..", `v0.26.0\..\x`,
		"v0.26.0?x=", "v0.26.0#", "V0.26.0", "v0.26.0-rc0", "v0.26", "v0.26.0 ",
		"v０.26.0", "refs/tags/v0.26.0",
	} {
		if _, err := scriptCommand(context.Background(), t.TempDir(), tag); err == nil {
			t.Errorf("tag %q was accepted", tag)
		}
	}
	if hits != 0 {
		t.Errorf("%d downloads for tags that are not releases", hits)
	}
}

func TestScriptDownloadRefusesARedirectToAnotherHost(t *testing.T) {
	other := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprintln(w, "echo not the installer")
	}))
	t.Cleanup(other.Close)
	// Same IP, different port, is a different host too.
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, other.URL+r.URL.Path, http.StatusFound)
	}))
	t.Cleanup(srv.Close)
	dest := filepath.Join(t.TempDir(), "install.sh")
	err := downloadScript(context.Background(), srv.URL+"/v0.26.0/install.sh", dest)
	if err == nil || !strings.Contains(err.Error(), "refusing a redirect") {
		t.Fatalf("err = %v", err)
	}
	if _, err := os.Stat(dest); err == nil {
		t.Error("a script was written from a redirect to another host")
	}
}

func TestScriptDownloadFollowsARedirectOnTheSameHost(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/moved" {
			fmt.Fprint(w, "exit 0\n")
			return
		}
		http.Redirect(w, r, "/moved", http.StatusMovedPermanently)
	}))
	t.Cleanup(srv.Close)
	dest := filepath.Join(t.TempDir(), "install.sh")
	if err := downloadScript(context.Background(), srv.URL+"/x", dest); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(dest); string(b) != "exit 0\n" {
		t.Errorf("script = %q", b)
	}
}

func TestScriptDownloadStopsARedirectLoop(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, r.URL.Path+"x", http.StatusFound)
	}))
	t.Cleanup(srv.Close)
	if err := downloadScript(context.Background(), srv.URL+"/a", filepath.Join(t.TempDir(), "s")); err == nil {
		t.Fatal("a redirect loop was followed to completion")
	}
}
