// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"strings"
	"sync/atomic"
	"testing"
)

// net/http reads the proxy settings once per process, so the client runs in a child.
func TestAServerOnThisPCIsReachedWithoutTheProxy(t *testing.T) {
	if base := os.Getenv("TEST_LOCAL_SERVER"); base != "" {
		if err := New(base).get(context.Background(), "/models", &struct{}{}); err != nil {
			t.Fatal(err)
		}
		return
	}
	var asked, answered atomic.Int32
	proxy := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		asked.Add(1)
		w.WriteHeader(http.StatusBadGateway)
	}))
	defer proxy.Close()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		answered.Add(1)
		_, _ = w.Write([]byte(`{"data":[]}`))
	}))
	defer server.Close()

	child := exec.Command(os.Args[0], "-test.run=^"+t.Name()+"$")
	for _, entry := range os.Environ() {
		if name, _, _ := strings.Cut(entry, "="); !strings.HasSuffix(strings.ToUpper(name), "_PROXY") {
			child.Env = append(child.Env, entry)
		}
	}
	child.Env = append(child.Env, "TEST_LOCAL_SERVER="+server.URL+"/api/v1",
		"HTTP_PROXY="+proxy.URL, "HTTPS_PROXY="+proxy.URL, "ALL_PROXY="+proxy.URL)
	if out, err := child.CombinedOutput(); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	if asked.Load() != 0 || answered.Load() == 0 {
		t.Fatalf("proxy asked %d times, server answered %d", asked.Load(), answered.Load())
	}
}
