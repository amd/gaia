package test

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestInstalledFlagshipRejectsFullAccessBeforeReadiness(t *testing.T) {
	bin, _ := buildBinaries(t)
	home := t.TempDir()
	installed := filepath.Join(home, ".gaia", "agents", "gaia")
	if err := os.MkdirAll(installed, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(installed, ".installed"), []byte(`{"id":"gaia","version":"0.1.1","artifact_kind":"binary"}`), 0600); err != nil {
		t.Fatal(err)
	}
	// The installed flagship above is gaiapy's; an unset choice would run gaiacpp, absent here.
	if err := os.WriteFile(filepath.Join(home, ".gaia", "config.json"), []byte(`{"flagship_agent":"gaiapy"}`), 0600); err != nil {
		t.Fatal(err)
	}
	// A hub-installed daemon sidecar other than the flagship.
	sidecar := filepath.Join(home, ".gaia", "agents", sidecarID)
	if err := os.MkdirAll(sidecar, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(sidecar, ".installed"), []byte(`{"id":"`+sidecarID+`","version":"0.1.0","artifact_kind":"binary"}`), 0600); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{
		{"--full-access"},
		{"run", "gaia", "--full-access", "--query", "hello"},
		{"run", sidecarID, "--full-access", "--query", "hello"},
		{"chat", "--subprocess", "missing-agent-binary", "--full-access", "--query", "hello"},
	} {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		cmd := exec.CommandContext(ctx, bin, args...)
		cmd.Env = append(os.Environ(), "HOME="+home, "USERPROFILE="+home)
		output, err := cmd.CombinedOutput()
		cancel()
		if err == nil || !strings.Contains(string(output), "--full-access is not supported") {
			t.Fatalf("%v did not reject full access: %v %s", args, err, output)
		}
		if strings.Contains(string(output), altScreenEnter) {
			t.Fatal("invalid flag opened the UI")
		}
		if len(args) > 1 && args[0] == "chat" && strings.Contains(string(output), "--agent <id>") {
			t.Fatalf("full access refusal recommended an unsupported agent launch: %s", output)
		}
		if _, err := os.Stat(filepath.Join(home, ".gaia", "daemon", "instance.json")); !os.IsNotExist(err) {
			t.Fatalf("invalid option launched a daemon: %v", err)
		}
	}
}

func TestTheRetiredBypassFlagNamesTheNewOne(t *testing.T) {
	bin, _ := buildBinaries(t)
	home := t.TempDir()
	for _, args := range [][]string{
		{"--bypass-permissions"},
		{"run", "gaia", "--bypass-permissions", "--query", "hello"},
	} {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		cmd := exec.CommandContext(ctx, bin, args...)
		cmd.Env = append(os.Environ(), "HOME="+home, "USERPROFILE="+home)
		output, err := cmd.CombinedOutput()
		cancel()
		if err == nil || !strings.Contains(string(output), "renamed to --full-access") {
			t.Fatalf("%v did not name the new flag: %v %s", args, err, output)
		}
		if strings.Contains(string(output), altScreenEnter) {
			t.Fatal("a retired flag opened the UI")
		}
	}
}
