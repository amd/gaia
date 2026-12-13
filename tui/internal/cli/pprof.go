// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package cli

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/pprof"
	"os"
	"strings"
)

var pprofAddr string

// pprofToken is the token the running profiler requires; set by startPprof.
var pprofToken string

const pprofCookie = "gaia_pprof_token"

// startPprof serves Go's profiler on a loopback address, for measuring the
// TUI's startup and render cost. Loopback only, and every request needs a
// per-run token: the profile endpoints expose heap contents, which can hold
// whatever the agent read, and any local process can reach loopback.
func startPprof(addr string) error {
	if addr == "" {
		return nil
	}
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return fmt.Errorf("--pprof %q: want host:port, e.g. 127.0.0.1:6060: %w", addr, err)
	}
	ip := net.ParseIP(host)
	if host != "localhost" && (ip == nil || !ip.IsLoopback()) {
		return fmt.Errorf("--pprof %q: only a loopback address is allowed (127.0.0.1, ::1 or localhost)", addr)
	}
	token, err := newPprofToken()
	if err != nil {
		return fmt.Errorf("--pprof: cannot generate an access token: %w", err)
	}
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		return fmt.Errorf("--pprof: cannot listen on %s: %w", addr, err)
	}
	pprofToken = token
	// Stderr, not the screen: the TUI owns stdout once it starts.
	fmt.Fprintf(os.Stderr, "pprof → http://%s/debug/pprof/?token=%s\n", ln.Addr(), token)
	go func() {
		if err := http.Serve(ln, pprofHandler(token)); err != nil && !errors.Is(err, net.ErrClosed) {
			fmt.Fprintf(os.Stderr, "pprof: %v\n", err)
		}
	}()
	return nil
}

func newPprofToken() (string, error) {
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}

// pprofHandler serves the profiler to callers holding token, sent as
// ?token=, a Bearer header, or the cookie a ?token= visit sets so the index
// page's relative links keep working in a browser.
func pprofHandler(token string) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/debug/pprof/", pprof.Index)
	mux.HandleFunc("/debug/pprof/cmdline", pprof.Cmdline)
	mux.HandleFunc("/debug/pprof/profile", pprof.Profile)
	mux.HandleFunc("/debug/pprof/symbol", pprof.Symbol)
	mux.HandleFunc("/debug/pprof/trace", pprof.Trace)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Origin") != "" {
			http.Error(w, "cross-origin browser requests are refused", http.StatusForbidden)
			return
		}
		if tokenMatches(token, r.URL.Query().Get("token")) {
			http.SetCookie(w, &http.Cookie{
				Name: pprofCookie, Value: token, Path: "/debug/pprof/",
				HttpOnly: true, SameSite: http.SameSiteStrictMode,
			})
			mux.ServeHTTP(w, r)
			return
		}
		if tokenMatches(token, bearer(r)) || tokenMatches(token, cookieValue(r)) {
			mux.ServeHTTP(w, r)
			return
		}
		w.Header().Set("WWW-Authenticate", "Bearer")
		http.Error(w, "missing or invalid pprof token: use the URL --pprof printed", http.StatusUnauthorized)
	})
}

func tokenMatches(expected, got string) bool {
	return got != "" && subtle.ConstantTimeCompare([]byte(expected), []byte(got)) == 1
}

func bearer(r *http.Request) string {
	scheme, value, ok := strings.Cut(r.Header.Get("Authorization"), " ")
	if !ok || scheme != "Bearer" {
		return ""
	}
	return value
}

func cookieValue(r *http.Request) string {
	c, err := r.Cookie(pprofCookie)
	if err != nil {
		return ""
	}
	return c.Value
}
