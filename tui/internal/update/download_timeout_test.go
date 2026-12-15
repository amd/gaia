// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package update

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestADownloadFromASilentServerGivesUp(t *testing.T) {
	release := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {
		<-release
	}))
	defer srv.Close()
	defer close(release)

	previous := downloadClient
	downloadClient = newDownloadClient(100 * time.Millisecond)
	defer func() { downloadClient = previous }()

	done := make(chan error, 1)
	go func() {
		done <- download(context.Background(), srv.URL, filepath.Join(t.TempDir(), "installer"))
	}()

	select {
	case err := <-done:
		if err == nil {
			t.Fatal("download from a server that never answers reported success")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("download from a server that never answers did not give up")
	}
}

func withStall(t *testing.T, d time.Duration) {
	t.Helper()
	previous := downloadStall
	downloadStall = d
	t.Cleanup(func() { downloadStall = previous })
}

func TestADownloadThatGoesQuietPartwayGivesUp(t *testing.T) {
	withStall(t, 200*time.Millisecond)
	release := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Length", "1000")
		_, _ = w.Write([]byte("partial"))
		w.(http.Flusher).Flush()
		<-release
	}))
	defer srv.Close()
	defer close(release)

	done := make(chan error, 1)
	go func() {
		done <- download(context.Background(), srv.URL, filepath.Join(t.TempDir(), "installer"))
	}()
	select {
	case err := <-done:
		if !errors.Is(err, errDownloadStalled) {
			t.Fatalf("want the stall named, got %v", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("a download that went quiet partway did not give up")
	}
}

// A slow server that keeps sending is fine, however long the whole file takes.
func TestASlowDownloadThatKeepsSendingFinishes(t *testing.T) {
	withStall(t, time.Second)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		for i := 0; i < 15; i++ {
			_, _ = w.Write([]byte("x"))
			w.(http.Flusher).Flush()
			time.Sleep(100 * time.Millisecond)
		}
	}))
	defer srv.Close()

	dest := filepath.Join(t.TempDir(), "installer")
	if err := download(context.Background(), srv.URL, dest); err != nil {
		t.Fatal(err)
	}
	if got, err := os.ReadFile(dest); err != nil || len(got) != 15 {
		t.Fatalf("got %d bytes, err %v; want 15", len(got), err)
	}
}
