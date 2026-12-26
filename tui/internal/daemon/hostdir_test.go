package daemon

import (
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

// GAIA_HOME isolates the daemon too; mirrors tests/unit/test_daemon_home_follows_gaia_home.py.
func TestHostDirFollowsGaiaHome(t *testing.T) {
	gaiaHome := t.TempDir()
	t.Setenv(EnvHome, "")
	t.Setenv("GAIA_HOME", gaiaHome)
	got, err := HostDir()
	if err != nil || got != filepath.Join(gaiaHome, "host") {
		t.Fatalf("HostDir() = %q, %v; want %q", got, err, filepath.Join(gaiaHome, "host"))
	}

	override := t.TempDir()
	t.Setenv(EnvHome, override)
	if got, _ := HostDir(); got != override {
		t.Fatalf("GAIA_DAEMON_HOME must win: got %q", got)
	}

	t.Setenv(EnvHome, "")
	t.Setenv("GAIA_HOME", "")
	home, _ := os.UserHomeDir()
	if got, _ := HostDir(); got != filepath.Join(home, ".gaia", "host") {
		t.Fatalf("default = %q", got)
	}
}

// A GAIA_HOME written with ~ or $VAR must expand the same way config and
// Lemonade do, or the daemon resolves relative to cwd instead of $HOME.
func TestHostDirExpandsTildeAndEnvVar(t *testing.T) {
	t.Setenv(EnvHome, "")
	t.Setenv("GAIA_PROFILE_DIR", "profile2")
	t.Setenv("GAIA_HOME", "~/$GAIA_PROFILE_DIR")

	home, err := os.UserHomeDir()
	if err != nil {
		t.Fatalf("UserHomeDir: %v", err)
	}
	want := filepath.Join(home, "profile2", "host")
	if got, err := HostDir(); err != nil || got != want {
		t.Fatalf("HostDir() = %q, %v; want %q", got, err, want)
	}

	// Bare ~ must expand cleanly without panicking.
	t.Setenv("GAIA_HOME", "~")
	if got, err := HostDir(); err != nil || got != filepath.Join(home, "host") {
		t.Fatalf("HostDir(~) = %q, %v; want %q", got, err, filepath.Join(home, "host"))
	}

	// Undefined env vars stay literal as Python does, and ~ expands before $VAR.
	t.Setenv("GAIA_HOME", "~/$GAIA_UNSET_PROFILE_9099")
	wantUnset := filepath.Join(home, "$GAIA_UNSET_PROFILE_9099", "host")
	if got, err := HostDir(); err != nil || got != wantUnset {
		t.Fatalf("HostDir(unset var) = %q, %v; want %q", got, err, wantUnset)
	}

	t.Setenv("GAIA_TILDE_VAL", "~/inner")
	t.Setenv("GAIA_HOME", "$GAIA_TILDE_VAL")
	wantTildeVar := filepath.Join("~", "inner", "host")
	if got, err := HostDir(); err != nil || got != wantTildeVar {
		t.Fatalf("HostDir($VAR->~) = %q, %v; want %q", got, err, wantTildeVar)
	}
}

// The shared table, so the TUI looks for the daemon where Python and the desktop app do.
func TestDaemonHomeExpandsAsTheSharedTable(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "tests", "fixtures", "gaia_home_expand_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var fx struct {
		PosixHome   string            `json:"posix_home"`
		WindowsHome string            `json:"windows_home"`
		Env         map[string]string `json:"env"`
		Cases       []struct{ Name, Raw, Posix, Windows string }
	}
	if err := json.Unmarshal(raw, &fx); err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", fx.PosixHome)
	t.Setenv("USERPROFILE", fx.WindowsHome)
	t.Setenv("GAIA_HOME", "")
	for name, value := range fx.Env {
		t.Setenv(name, value)
	}
	for _, tc := range fx.Cases {
		if tc.Raw == "" {
			continue
		}
		want := tc.Posix
		if runtime.GOOS == "windows" {
			want = tc.Windows
		}
		t.Setenv(EnvHome, tc.Raw)
		if got, err := HostDir(); err != nil || filepath.Clean(got) != filepath.Clean(want) {
			t.Errorf("%s: HostDir() = %q, %v; want %q", tc.Name, got, err, want)
		}
	}
}

func TestBlankDaemonHomeIsUnset(t *testing.T) {
	gaiaHome := t.TempDir()
	t.Setenv("GAIA_HOME", gaiaHome)
	t.Setenv(EnvHome, "   ")
	if got, err := HostDir(); err != nil || got != filepath.Join(gaiaHome, "host") {
		t.Fatalf("HostDir() = %q, %v; want %q", got, err, filepath.Join(gaiaHome, "host"))
	}
}
