package preflight

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/setupapi"
	"github.com/amd/gaia/tui/internal/setupapi/setupapitest"
	"github.com/amd/gaia/tui/internal/ui/modelsetup"
	"github.com/amd/gaia/tui/internal/ui/status"
)

// --- what may be started at all ---------------------------------------------

func TestCanAutoStart(t *testing.T) {
	cases := []struct {
		name string
		l    launcher
		want bool
	}{
		{
			name: "installed with an argv",
			l:    launcher{Found: true, Argv: []string{"/usr/local/bin/lemond"}},
			want: true,
		},
		{
			// The whole point of the scope line: starting is free, installing
			// pulls gigabytes and stays behind the `f` key.
			name: "nothing installed",
			l:    launcher{},
			want: false,
		},
		{
			// A display command with no argv is one only a human can drive (an
			// app bundle, a tray icon). Guessing an argv for it would run
			// something nobody resolved.
			name: "found but no spawnable form",
			l:    launcher{Found: true, Start: "open /Applications/Lemonade.app"},
			want: false,
		},
		{
			// LEMONADE_SERVER_PATH naming something absent. Starting anything
			// else would ignore a choice the user made explicitly.
			name: "bad override",
			l:    launcher{Found: true, Argv: []string{"x"}, BadOverride: "/nope/lemonade"},
			want: false,
		},
		{
			// Foreground describes what the command does to a HUMAN's terminal.
			// Spawned detached there is no terminal to occupy.
			name: "foreground daemon is still startable",
			l:    launcher{Found: true, Argv: []string{"/usr/local/bin/lemond"}, Foreground: true},
			want: true,
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := canAutoStart(tc.l); got != tc.want {
				t.Fatalf("canAutoStart(%+v) = %v, want %v", tc.l, got, tc.want)
			}
		})
	}
}

func TestStartLemonadeRefusesWhatItMayNotStart(t *testing.T) {
	err := startLemonade(context.Background(), launcher{}, func(context.Context) bool { return true })
	if !errors.Is(err, errNoAutoStart) {
		t.Fatalf("want errNoAutoStart for an empty launcher, got %v", err)
	}
}

// --- waiting --------------------------------------------------------------

func TestWaitForLemonadeReturnsAsSoonAsItAnswers(t *testing.T) {
	calls := 0
	start := time.Now()
	ok := waitForLemonade(context.Background(), func(context.Context) bool {
		calls++
		return calls >= 2
	})
	if !ok {
		t.Fatal("want true once the probe succeeds")
	}
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Fatalf("took %v; it should return on the first success, not wait out the window", elapsed)
	}
}

func TestWaitForLemonadeGivesUpWhenCancelled(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if waitForLemonade(ctx, func(context.Context) bool { return false }) {
		t.Fatal("a cancelled context must not report the server up")
	}
}

// --- the row ---------------------------------------------------------------

// stubProbe makes the row tests independent of whether this machine has a
// Lemonade running. Without it, a developer box with one up short-circuits
// checkLemonade before auto-start is ever reached — the tests pass having
// exercised none of it.
func stubProbe(t *testing.T, reachable bool) {
	t.Helper()
	restore := probeLemonade
	t.Cleanup(func() { probeLemonade = restore })
	probeLemonade = func(context.Context) (string, bool, string) {
		if reachable {
			return "http://localhost:13305/api/v1", true, "stub: up"
		}
		return "", false, "stub: nothing answering"
	}
}

func TestLemonadeRowReportsAStartItPerformed(t *testing.T) {
	stubProbe(t, false)
	restore := tryAutoStartLemonade
	t.Cleanup(func() { tryAutoStartLemonade = restore })
	tryAutoStartLemonade = func(context.Context) (bool, string, string) {
		return true, "http://localhost:13305/api/v1", "auto-start: ran lemond"
	}

	row := localRunner{opts: LocalOptions{}}.checkLemonade(context.Background(), Config{})
	if row.State != StateOK {
		t.Fatalf("row state = %v, want StateOK after a successful start", row.State)
	}
	if !strings.Contains(row.Line, "started for you") {
		t.Fatalf("row line %q should say the server was started, not merely that "+
			"it is running — the user did not start it", row.Line)
	}
}

func TestLemonadeRowStillHaltsWhenTheStartFails(t *testing.T) {
	stubProbe(t, false)
	restore := tryAutoStartLemonade
	t.Cleanup(func() { tryAutoStartLemonade = restore })
	tryAutoStartLemonade = func(context.Context) (bool, string, string) {
		return false, "", "auto-start: could not run lemond: permission denied"
	}

	row := localRunner{opts: LocalOptions{}}.checkLemonade(context.Background(), Config{})
	if row.State != StateFailed || row.Disposition != status.DispositionHalt {
		t.Fatalf("a failed start must leave the row red and halting, got state=%v disposition=%v",
			row.State, row.Disposition)
	}
	if !strings.Contains(row.Raw, "permission denied") {
		t.Fatalf("the failure must reach the details pane, got Raw=%q", row.Raw)
	}
}

// A probe that was cancelled says nothing about the server, so nothing is
// started on its word: the server may be up and merely unasked.
func TestACancelledCheckStartsNoServer(t *testing.T) {
	stubProbe(t, false)
	restore := tryAutoStartLemonade
	t.Cleanup(func() { tryAutoStartLemonade = restore })
	tried := false
	tryAutoStartLemonade = func(context.Context) (bool, string, string) {
		tried = true
		return true, "http://localhost:13305/api/v1", "auto-start: ran lemond"
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	row := localRunner{opts: LocalOptions{}}.checkLemonade(ctx, Config{})
	if tried {
		t.Fatal("a cancelled check started the server")
	}
	if row.State == StateOK {
		t.Fatalf("a cancelled check reported the server up: %+v", row)
	}
}

// A launcher that hands off and exits is collected, not left a zombie.
func TestTheLauncherIsReapedOnceItExits(t *testing.T) {
	spawnAllowedInTest = true
	t.Cleanup(func() { spawnAllowedInTest = false })
	restore := reapLauncher
	t.Cleanup(func() { reapLauncher = restore })
	exited := make(chan error, 1)
	reapLauncher = func(cmd *exec.Cmd) {
		go func() { exited <- cmd.Wait() }()
	}

	l := launcher{Found: true, Argv: []string{exitStub(t, 0)}}
	if err := startLemonade(context.Background(), l, func(context.Context) bool { return true }); err != nil {
		t.Fatalf("startLemonade: %v", err)
	}
	select {
	case err := <-exited:
		if err != nil {
			t.Fatalf("the launcher stub failed: %v", err)
		}
	case <-time.After(30 * time.Second):
		t.Fatal("the launcher was never waited on")
	}
}

func TestLemonadeRowSaysNothingAboutStartingWhenItDidNotTry(t *testing.T) {
	stubProbe(t, false)
	restore := tryAutoStartLemonade
	t.Cleanup(func() { tryAutoStartLemonade = restore })
	tryAutoStartLemonade = func(context.Context) (bool, string, string) {
		return false, "", "" // nothing installed
	}

	row := localRunner{opts: LocalOptions{}}.checkLemonade(context.Background(), Config{})
	if strings.Contains(row.Raw, "auto-start") {
		t.Fatalf("no attempt was made, so the details must not mention one: %q", row.Raw)
	}
	if row.Fix != FixInstallServer {
		t.Fatalf("an uninstalled Lemonade must keep its one-key setup, got Fix=%v", row.Fix)
	}
}

func TestLemonadeRowDoesNotStartASecondServer(t *testing.T) {
	stubProbe(t, true)
	restore := tryAutoStartLemonade
	t.Cleanup(func() { tryAutoStartLemonade = restore })
	tryAutoStartLemonade = func(context.Context) (bool, string, string) {
		t.Fatal("a reachable Lemonade must short-circuit before any start attempt")
		return false, "", ""
	}

	row := localRunner{opts: LocalOptions{}}.checkLemonade(context.Background(), Config{})
	if row.State != StateOK {
		t.Fatalf("row state = %v, want StateOK for a server already up", row.State)
	}
}

// --- every resolver branch carries a spawnable form -------------------------

func TestResolvedLaunchersCarryAnArgv(t *testing.T) {
	cases := []struct {
		name string
		p    hostProbe
	}{
		{"windows", winProbeWithServer()},
		{"linux systemd", linuxProbeWithUnit()},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			l := resolveLauncherWith(tc.p)
			if !l.Found {
				t.Skipf("probe did not find a launcher; covered by lemonade_test.go")
			}
			if len(l.Argv) == 0 {
				t.Fatalf("%s resolved Start=%q but no Argv, so the TUI can only "+
					"print the fix and never apply it", tc.name, l.Start)
			}
			if strings.ContainsAny(l.Argv[0], `"`) {
				t.Fatalf("Argv[0]=%q is quoted; argv entries are passed to exec "+
					"directly and must not carry shell quoting", l.Argv[0])
			}
		})
	}
}

func winProbeWithServer() hostProbe {
	exe := `C:\Users\x\AppData\Local\lemonade_server\bin\LemonadeServer.exe`
	return hostProbe{
		goos: "windows",
		getenv: func(k string) string {
			if k == "LOCALAPPDATA" {
				return `C:\Users\x\AppData\Local`
			}
			return ""
		},
		exists:   func(p string) bool { return p == exe },
		lookPath: func(string) (string, error) { return "", os.ErrNotExist },
		homeDir:  func() (string, error) { return `C:\Users\x`, nil },
		readFile: func(string) ([]byte, error) { return nil, os.ErrNotExist },
	}
}

func linuxProbeWithUnit() hostProbe {
	return hostProbe{
		goos:   "linux",
		getenv: func(string) string { return "" },
		exists: func(p string) bool {
			return p == "/usr/bin/lemond" || strings.HasSuffix(p, ".service")
		},
		lookPath: func(name string) (string, error) {
			if name == "systemctl" {
				return "/usr/bin/systemctl", nil
			}
			return "", os.ErrNotExist
		},
		homeDir:  func() (string, error) { return "/home/x", nil },
		readFile: func(string) ([]byte, error) { return nil, os.ErrNotExist },
	}
}

// A test that reaches a real spawn must fail on the spot, never start the
// developer's installed server.
func TestATestCannotSpawnARealLemonade(t *testing.T) {
	defer func() {
		if recover() == nil {
			t.Fatal("startLemonade spawned from a test binary without opting in")
		}
	}()
	l := launcher{Argv: []string{"lemonade-that-must-not-run"}, Found: true}
	_ = startLemonade(context.Background(), l, func(context.Context) bool { return false })
}

func TestMain(m *testing.M) {
	if runtime.GOOS == "" { // keeps the import used on every platform
		return
	}
	// Automatic features follow this PC's RAM; pin it so a test that saves no
	// mode runs Full on every machine.
	os.Setenv("GAIA_HARNESS_RAM_GB", "64")
	// A developer's own Local only must not change what these tests write.
	os.Setenv("GAIA_POLICY_FILE", filepath.Join(os.TempDir(), "gaia-preflight-test-no-policy.json"))
	// A down Lemonade must never start the developer's real one: by default
	// the starter finds nothing to start. Tests of the starter opt back in via
	// autoStartForTest.
	tryAutoStartLemonade = func(context.Context) (bool, string, string) { return false, "", "" }
	// Nor may a test start the developer's real daemon to replay a key.
	replayKeptKey = func(context.Context, string) (bool, error) { return false, nil }
	// Nor register a text-only twin on the developer's real Lemonade.
	ensureTextTwin = func(_ context.Context, _, model string) error {
		if _, twin := catalog.TextTwinRegistration(model); !twin {
			return nil
		}
		return errors.New("no Lemonade in tests")
	}
	// Nor reach the network to check the AMD gateway.
	probeChatGateway = func(context.Context, string, string) error { return nil }
	// Full motion by default: go test's stdout is not a terminal, which would
	// otherwise switch every spinner off.
	setupMotion = func() modelsetup.Motion { return modelsetup.Motion{} }
	// Nor start the developer's real daemon to read the model plan.
	newSetupAPI = func() setupapi.API {
		return &setupapitest.Fake{PlanErr: errors.New("no daemon in tests")}
	}
	// Nor attach to the developer's real daemon to read NPU readiness.
	readNPUVerdict = func(context.Context) (setupapi.NPU, bool) {
		return setupapi.NPU{}, false
	}
	// Nor read the developer's own Lemonade choice, or find their server.
	cfgDir, err := os.MkdirTemp("", "gaia-preflight-config-")
	if err != nil {
		panic(err)
	}
	os.Setenv("GAIA_CONFIG_FILE", filepath.Join(cfgDir, "config.json"))
	detectRunningLemonade = func(context.Context) (lemonade.ProbeResult, bool) {
		return lemonade.ProbeResult{}, false
	}
	code := m.Run()
	os.RemoveAll(cfgDir)
	os.Exit(code)
}
