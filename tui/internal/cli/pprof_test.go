// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package cli

import (
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestPprofIsOffByDefault(t *testing.T) {
	if err := startPprof(""); err != nil {
		t.Fatalf("empty address must be a no-op, got %v", err)
	}
}

func TestPprofRefusesANonLoopbackAddress(t *testing.T) {
	for _, addr := range []string{"0.0.0.0:6060", "192.168.1.5:6060", "example.com:6060", "[::]:6060"} {
		err := startPprof(addr)
		if err == nil || !strings.Contains(err.Error(), "loopback") {
			t.Errorf("%s: want a loopback refusal, got %v", addr, err)
		}
	}
}

func TestPprofRefusesAnAddressWithoutAPort(t *testing.T) {
	if err := startPprof("127.0.0.1"); err == nil {
		t.Fatal("want an error for a missing port")
	}
}

func pprofGet(t *testing.T, url string, header map[string]string) (int, string) {
	t.Helper()
	req, err := http.NewRequest(http.MethodGet, url, nil)
	if err != nil {
		t.Fatal(err)
	}
	for k, v := range header {
		req.Header.Set(k, v)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(body)
}

func TestPprofServesTheIndexOnLoopbackOnlyWithItsToken(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	ln.Close()
	if err := startPprof(addr); err != nil {
		t.Fatal(err)
	}
	base := "http://" + addr + "/debug/pprof/"
	if code, _ := pprofGet(t, base, nil); code != http.StatusUnauthorized {
		t.Fatalf("no token: status %d, want 401", code)
	}
	code, body := pprofGet(t, base+"?token="+pprofToken, nil)
	if code != http.StatusOK || !strings.Contains(body, "goroutine") {
		t.Fatalf("status %d, body %.120q", code, body)
	}
}

func TestPprofTokensDifferPerRun(t *testing.T) {
	a, errA := newPprofToken()
	b, errB := newPprofToken()
	if errA != nil || errB != nil || a == b || len(a) != 64 {
		t.Fatalf("tokens %q %q, errors %v %v", a, b, errA, errB)
	}
}

func TestPprofRefusesAMissingOrWrongToken(t *testing.T) {
	token := strings.Repeat("ab", 32)
	srv := httptest.NewServer(pprofHandler(token))
	defer srv.Close()
	heap := srv.URL + "/debug/pprof/heap"
	cases := map[string]map[string]string{
		"none":         nil,
		"wrong bearer": {"Authorization": "Bearer " + strings.Repeat("cd", 32)},
		"prefix":       {"Authorization": "Bearer " + token[:len(token)-1]},
		"extended":     {"Authorization": "Bearer " + token + "0"},
		"no scheme":    {"Authorization": token},
		"basic":        {"Authorization": "Basic " + token},
		"empty bearer": {"Authorization": "Bearer "},
		"wrong cookie": {"Cookie": pprofCookie + "=nope"},
		"empty cookie": {"Cookie": pprofCookie + "="},
	}
	for name, hdr := range cases {
		code, body := pprofGet(t, heap, hdr)
		if code != http.StatusUnauthorized || strings.Contains(body, token) {
			t.Errorf("%s: status %d, want 401 without echoing the token", name, code)
		}
	}
	for _, q := range []string{"?token=", "?token=" + strings.Repeat("cd", 32), "?token=" + token[:8]} {
		if code, _ := pprofGet(t, heap+q, nil); code != http.StatusUnauthorized {
			t.Errorf("query %q: status %d, want 401", q, code)
		}
	}
}

func TestPprofAcceptsTheTokenAsHeaderQueryOrCookie(t *testing.T) {
	token := strings.Repeat("ab", 32)
	srv := httptest.NewServer(pprofHandler(token))
	defer srv.Close()
	index := srv.URL + "/debug/pprof/"
	for name, hdr := range map[string]map[string]string{
		"bearer": {"Authorization": "Bearer " + token},
		"cookie": {"Cookie": pprofCookie + "=" + token},
	} {
		if code, _ := pprofGet(t, index, hdr); code != http.StatusOK {
			t.Errorf("%s: status %d, want 200", name, code)
		}
	}
	resp, err := http.Get(index + "?token=" + token)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	var set *http.Cookie
	for _, c := range resp.Cookies() {
		if c.Name == pprofCookie {
			set = c
		}
	}
	if resp.StatusCode != http.StatusOK || set == nil || !set.HttpOnly || set.SameSite != http.SameSiteStrictMode {
		t.Fatalf("query token: status %d, cookie %+v", resp.StatusCode, set)
	}
}

func TestPprofRefusesABrowserPageEvenWithTheToken(t *testing.T) {
	token := strings.Repeat("ab", 32)
	srv := httptest.NewServer(pprofHandler(token))
	defer srv.Close()
	code, _ := pprofGet(t, srv.URL+"/debug/pprof/heap", map[string]string{
		"Authorization": "Bearer " + token,
		"Origin":        "http://evil.example",
	})
	if code != http.StatusForbidden {
		t.Fatalf("status %d, want 403", code)
	}
}
