package daemon

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// An update that replaced GAIA must not leave the TUI on the previous release's
// daemon (#5695): the record names the daemon's own version.py, and a release
// that no longer matches it is restarted through the GAIA CLI.

func versionFile(t *testing.T, version string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "gaia", "version.py")
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(`__version__ = "`+version+"\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestReplacedInstall(t *testing.T) {
	current := versionFile(t, "0.25.1")
	cases := []struct {
		name string
		inst Instance
		want string
	}{
		{"no record", Instance{}, ""},
		{"still installed", Instance{GaiaVersion: "0.25.1", VersionFile: current}, ""},
		{"replaced", Instance{GaiaVersion: "0.25.0", VersionFile: current}, "it runs GAIA 0.25.0, and 0.25.1 is installed"},
		{"gone", Instance{GaiaVersion: "0.25.0", VersionFile: filepath.Join(t.TempDir(), "version.py")}, "is gone"},
	}
	for _, tc := range cases {
		got := ReplacedInstall(&tc.inst)
		if (tc.want == "") != (got == "") || !strings.Contains(got, tc.want) {
			t.Errorf("%s: ReplacedInstall = %q, want %q", tc.name, got, tc.want)
		}
	}
}

func TestStartOrAttachKeepsACurrentDaemon(t *testing.T) {
	f := newFakeDaemon(t)
	path := versionFile(t, "0.25.1")
	f.writeInstance(func(i *Instance) { i.GaiaVersion, i.VersionFile = "0.25.1", path })

	c := testClient(t, func(o *Options) {
		o.StartCommand = func(context.Context) (*exec.Cmd, error) {
			t.Error("a current daemon must not be restarted")
			return nil, &StartError{Reason: "unreachable"}
		}
	})
	if _, err := c.StartOrAttach(context.Background()); err != nil {
		t.Fatalf("StartOrAttach: %v", err)
	}
}

func TestStartOrAttachRestartsAnOutOfDateDaemon(t *testing.T) {
	f := newFakeDaemon(t)
	path := versionFile(t, "0.25.2")
	f.writeInstance(func(i *Instance) { i.GaiaVersion, i.VersionFile = "0.25.1", path })

	fresh := &Instance{
		PID: os.Getpid(), Port: f.port(), Token: "token-A", Host: DefaultHost,
		APIVersion: "1.1", Service: ServiceID, GaiaVersion: "0.25.2", VersionFile: path,
	}
	payload, err := json.Marshal(fresh)
	if err != nil {
		t.Fatal(err)
	}
	c := testClient(t, func(o *Options) { o.StartCommand = launcher(t, f.dir, string(payload), "") })

	got, err := c.StartOrAttach(context.Background())
	if err != nil {
		t.Fatalf("StartOrAttach: %v", err)
	}
	if got.GaiaVersion != "0.25.2" {
		t.Errorf("attached to GAIA %q, want the restarted 0.25.2", got.GaiaVersion)
	}
}

func TestStartOrAttachKeepsABusyOutOfDateDaemon(t *testing.T) {
	f := newFakeDaemon(t)
	path := versionFile(t, "0.25.2")
	f.writeInstance(func(i *Instance) { i.GaiaVersion, i.VersionFile = "0.25.1", path })

	// The CLI found it busy and left the same daemon registered.
	c := testClient(t, func(o *Options) { o.StartCommand = launcher(t, f.dir, "", "") })

	got, err := c.StartOrAttach(context.Background())
	if err != nil {
		t.Fatalf("StartOrAttach: %v", err)
	}
	if got.GaiaVersion != "0.25.1" {
		t.Errorf("attached to GAIA %q, want the busy 0.25.1 daemon kept", got.GaiaVersion)
	}
}

func TestABusyOutOfDateDaemonIsNotAskedAboutOnEveryRequest(t *testing.T) {
	f := newFakeDaemon(t)
	path := versionFile(t, "0.25.2")
	f.writeInstance(func(i *Instance) { i.GaiaVersion, i.VersionFile = "0.25.1", path })

	runs := 0
	keep := launcher(t, f.dir, "", "")
	c := testClient(t, func(o *Options) {
		o.StartCommand = func(ctx context.Context) (*exec.Cmd, error) {
			runs++
			return keep(ctx)
		}
	})
	for i := 0; i < 3; i++ {
		if _, err := c.StartOrAttach(context.Background()); err != nil {
			t.Fatalf("StartOrAttach #%d: %v", i, err)
		}
	}
	if runs != 1 {
		t.Errorf("ran the GAIA CLI %d times while the restart waited, want 1", runs)
	}

	// After the recheck interval the CLI is asked again.
	inst, err := c.Attach(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	deferredMu.Lock()
	deferredAt[deferredKey(inst)] = time.Now().Add(-2 * deferredRecheck)
	deferredMu.Unlock()
	if _, err := c.StartOrAttach(context.Background()); err != nil {
		t.Fatal(err)
	}
	if runs != 2 {
		t.Errorf("ran the GAIA CLI %d times after the recheck interval, want 2", runs)
	}
}

func TestStartOrAttachSaysWhatToRunWhenTheRestartLeavesItOutOfDate(t *testing.T) {
	f := newFakeDaemon(t)
	path := versionFile(t, "0.25.2")
	f.writeInstance(func(i *Instance) { i.GaiaVersion, i.VersionFile = "0.25.1", path })

	// A new daemon came up, but still on the old release.
	restarted := &Instance{
		PID: os.Getpid(), Port: f.port(), Token: "token-A", Host: DefaultHost,
		APIVersion: "1.1", Service: ServiceID, StartedAt: 2.0,
		GaiaVersion: "0.25.1", VersionFile: path,
	}
	payload, err := json.Marshal(restarted)
	if err != nil {
		t.Fatal(err)
	}
	c := testClient(t, func(o *Options) { o.StartCommand = launcher(t, f.dir, string(payload), "") })

	_, err = c.StartOrAttach(context.Background())
	var se *StartError
	if !asError(err, &se) || !strings.Contains(se.Reason, "gaia daemon restart") {
		t.Fatalf("expected a StartError naming `gaia daemon restart`, got %v", err)
	}
}

func TestStartOrAttachShowsADeferredRestartNoticeOncePerWindow(t *testing.T) {
	f := newFakeDaemon(t)
	path := versionFile(t, "0.25.2")
	f.writeInstance(func(i *Instance) { i.GaiaVersion, i.VersionFile = "0.25.1", path })

	notice := "GAIA's background service is out of date (it runs GAIA 0.25.1, and 0.25.2 is installed). " +
		"It keeps running because 1 Agent UI chat(s) are still answering, and restarts on the next GAIA " +
		"command once that work is done. Run `gaia daemon restart` to restart it now."
	var notices []string
	c := testClient(t, func(o *Options) {
		o.Noticef = func(format string, args ...any) {
			notices = append(notices, fmt.Sprintf(format, args...))
		}
		o.StartCommand = func(ctx context.Context) (*exec.Cmd, error) {
			cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestHelperProcess$")
			cmd.Env = append(os.Environ(),
				"GAIA_TUI_TEST_LAUNCHER=1",
				"GAIA_TUI_TEST_OUTPUT="+notice,
				EnvHome+"="+f.dir,
			)
			return cmd, nil
		}
	})
	for i := 0; i < 3; i++ {
		if _, err := c.StartOrAttach(context.Background()); err != nil {
			t.Fatalf("StartOrAttach #%d: %v", i, err)
		}
	}
	if len(notices) != 1 || notices[0] != notice {
		t.Fatalf("notices = %q, want the deferred-restart line once", notices)
	}

	inst, err := c.Attach(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	deferredMu.Lock()
	deferredAt[deferredKey(inst)] = time.Now().Add(-2 * deferredRecheck)
	deferredMu.Unlock()
	if _, err := c.StartOrAttach(context.Background()); err != nil {
		t.Fatal(err)
	}
	if len(notices) != 2 {
		t.Errorf("notices = %q, want it shown again after the recheck interval", notices)
	}
}
