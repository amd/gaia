package test

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"

	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/control"

	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/root"
)

// nativeAgentEnv names a real gaiacpp for this test to switch to. Unset, a
// copy of the mock agent stands in for it, unless requireNativeEnv says the
// run must test the real one (CI does).
const nativeAgentEnv = "GAIA_TEST_GAIACPP"

// shotsEnv optionally names a directory to save each stage's screen into, as
// text and as an SVG picture.
const shotsEnv = "GAIA_AGENT_CHOICE_SHOTS"

func copyProgram(t *testing.T, src, dst string) {
	t.Helper()
	in, err := os.Open(src)
	if err != nil {
		t.Fatal(err)
	}
	defer in.Close()
	out, err := os.OpenFile(dst, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o755)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		t.Fatal(err)
	}
	if err := out.Close(); err != nil {
		t.Fatal(err)
	}
}

// The test removes the user's PATH, so a dynamic Windows build needs its local libraries too.
func copyNativeProgram(t *testing.T, src, dst string) {
	t.Helper()
	copyProgram(t, src, dst)
	if runtime.GOOS != "windows" {
		return
	}
	entries, err := os.ReadDir(filepath.Dir(src))
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		name := entry.Name()
		if entry.Type().IsRegular() && strings.EqualFold(filepath.Ext(name), ".dll") {
			copyProgram(t, filepath.Join(filepath.Dir(src), name), filepath.Join(filepath.Dir(dst), name))
		}
	}
}

// shot saves the screen for one stage when shotsEnv asks for it.
func (l *liveTUI) shot(name string) {
	l.t.Helper()
	dir := os.Getenv(shotsEnv)
	if dir == "" {
		return
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		l.t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, name+".txt"), []byte(l.screen()), 0o644); err != nil {
		l.t.Fatal(err)
	}
	req, err := http.NewRequest(http.MethodGet, l.srv.BaseURL()+"/control/v1/screen?format=svg", nil)
	if err != nil {
		l.t.Fatal(err)
	}
	req.Header.Set("Authorization", "Bearer "+l.token)
	resp, err := (&http.Client{Timeout: 30 * time.Second}).Do(req)
	if err != nil {
		l.t.Fatal(err)
	}
	defer resp.Body.Close()
	svg, err := io.ReadAll(resp.Body)
	if err != nil || resp.StatusCode != http.StatusOK {
		l.t.Fatalf("GET /screen?format=svg: status %d, %v", resp.StatusCode, err)
	}
	if err := os.WriteFile(filepath.Join(dir, name+".svg"), svg, 0o644); err != nil {
		l.t.Fatal(err)
	}
}

func (l *liveTUI) run(command string) {
	l.t.Helper()
	status, body := l.call(http.MethodPost, "/text", map[string]any{"text": command})
	if status != http.StatusOK {
		l.t.Fatalf("POST /text %q: status %d (%v)", command, status, body)
	}
	// Esc closes the palette, so Enter submits exactly what was typed.
	l.keys("esc", "enter")
}

// A legacy name launches gaiacpp, and the palette offers only that engine.
func startFlagshipProgram(t *testing.T) *liveTUI {
	t.Helper()
	t.Setenv("GAIA_MEMORY_DB", filepath.Join(t.TempDir(), "memory.db"))
	suffix := ""
	if runtime.GOOS == "windows" {
		suffix = ".exe"
	}
	mock := mockBinaryPath(t)
	programs := t.TempDir()
	copyProgram(t, mock, filepath.Join(programs, catalog.PythonAgentBinary+suffix))
	nativePath := filepath.Join(programs, catalog.NativeAgentBinary+suffix)
	nativeSource := os.Getenv(nativeAgentEnv)
	if nativeSource == "" {
		if os.Getenv(requireNativeEnv) == "1" {
			t.Fatalf("%s is not set, and %s=1 says this run must switch to a real gaiacpp, not the mock agent",
				nativeAgentEnv, requireNativeEnv)
		}
		nativeSource = mock
	}
	copyNativeProgram(t, nativeSource, nativePath)

	// gaiacpp's gate asks the model server whether its default model is on disk.
	lemonadeStub := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/models") {
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, `{"data":[{"id":"Gemma-4-E4B-it-GGUF","downloaded":true,"labels":["chat"]}]}`)
			return
		}
		http.NotFound(w, r)
	}))
	t.Cleanup(lemonadeStub.Close)

	// A program found by name is run as the real flagship, which speaks the
	// canonical protocol and warms up; the stand-ins have to as well.
	t.Setenv("MOCKAGENT_CANONICAL", "1")
	tui := startLiveTUIWith(t, func(root.FlagshipModel) root.FlagshipModel {
		// Set here, after the harness has built its binaries and isolated the
		// home: only these two programs are findable, whatever is installed
		// on the machine running the test.
		path := programs
		if runtime.GOOS == "windows" {
			path += string(os.PathListSeparator) + filepath.Join(os.Getenv("SystemRoot"), "System32")
		} else {
			path += string(os.PathListSeparator) + "/usr/bin" + string(os.PathListSeparator) + "/bin"
		}
		t.Setenv("PATH", path)
		t.Chdir(t.TempDir())
		t.Setenv("LEMONADE_BASE_URL", lemonadeStub.URL+"/api/v1")
		t.Setenv("GAIA_CONFIG_FILE", filepath.Join(t.TempDir(), "config.json"))

		// The launch goes through the real selection, as gaia-cli does when
		// a legacy name is given.
		cat, _, err := catalog.ForFlagship(catalog.PythonAgentBinary)
		if err != nil {
			t.Fatalf("selecting the flagship's program: %v", err)
		}
		agent := cat.Get(catalog.FlagshipID)
		return root.NewFlagshipModel(*agent, false).WithCatalog(cat).
			WithLocalPreflight(preflight.LocalOptions{Binary: agent.BinaryPath}).
			WithPreflight(nil, preflight.Options{ReadyHold: time.Millisecond})
	})

	tui.call(http.MethodPost, "/resize", map[string]any{"cols": 120, "rows": 46})
	tui.waitFor(map[string]any{"state": map[string]any{"view": control.ViewChat}})
	tui.waitFor(map[string]any{"contains": "Ask anything"})

	return tui
}

func TestSamplingCommandEndToEnd(t *testing.T) {
	tui := startFlagshipProgram(t)
	tui.say("/sampling temperature 0.7")
	tui.waitFor(map[string]any{"contains": "Saved temperature = 0.7"})
	tui.say("/sampling thinking off")
	tui.waitFor(map[string]any{"contains": "Saved thinking = off"})
	tui.say("/sampling show")
	tui.waitFor(map[string]any{"contains": "thinking = off · temperature = 0.7"})
	tui.shot("sampling")
	tui.say("/sampling reset")
	tui.waitFor(map[string]any{"contains": "Restored the default thinking"})
	tui.say("/sampling show")
	tui.waitFor(map[string]any{"contains": "thinking = auto · temperature = auto"})
	tui.shot("sampling-reset")
}

func TestAgentProgramSwitchEndToEnd(t *testing.T) {
	tui := startFlagshipProgram(t)
	tui.run("/agent")
	tui.waitFor(map[string]any{"contains": "Agent programs"})
	listing := tui.screen()
	if !strings.Contains(listing, "gaiacpp") || !strings.Contains(listing, "running now") || strings.Contains(listing, "gaiapy") {
		t.Fatalf("unexpected listing: %s", listing)
	}
	tui.shot("1-agent-listing")
	tui.call(http.MethodPost, "/text", map[string]any{"text": "/agent "})
	tui.waitFor(map[string]any{"contains": "/agent gaiacpp"})
	if strings.Contains(tui.screen(), "/agent gaiapy") {
		t.Fatal("offered legacy engine")
	}
	tui.shot("2-agent-picker")
	tui.keys("esc", "esc")
	tui.call(http.MethodPost, "/text", map[string]any{"text": "/agent gaiapy"})
	tui.keys("enter")
	tui.waitFor(map[string]any{"contains": "Already running gaiacpp"})
	if saved, err := preflight.ReadFlagshipAgent(); err != nil || saved.Choice != preflight.FlagshipAgentNative {
		t.Fatalf("alias saved %+v, %v", saved, err)
	}
}
