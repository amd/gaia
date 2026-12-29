package client

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/event"
)

func nativeAgent(t *testing.T) catalog.Agent {
	t.Helper()
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	// The flags come from the catalog's own entry, so a change to what the
	// catalog launches gaiacpp with is what the tests below check.
	seed := catalog.NewCatalog().Get(catalog.FlagshipID)
	return catalog.Agent{
		ID: catalog.FlagshipID, BinaryPath: self,
		BinaryArgs: []string{catalog.NativeStdioFlag}, DevArgs: seed.DevArgs,
		CanonicalEvents: true, Native: true,
	}
}

// gaiacppParser is where gaiacpp declares the flags it accepts.
const gaiacppParser = "cpp/agents/gaiacpp/main.cpp"

var gaiacppFlagRe = regexp.MustCompile(`\ba == "(--?[A-Za-z][A-Za-z0-9-]*)"`)

// gaiacppFlags reads the flags gaiacpp accepts, and the ones it names only to
// refuse, out of its argument parser. Read from the source rather than listed
// here, so a flag renamed in C++ fails the tests that pass it.
func gaiacppFlags(t *testing.T) (accepted, refused map[string]bool) {
	t.Helper()
	dir, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	var src []byte
	for {
		src, err = os.ReadFile(filepath.Join(dir, filepath.FromSlash(gaiacppParser)))
		if err == nil {
			break
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			t.Fatalf("%s was not found above the test's folder, so the flags the terminal UI passes "+
				"to gaiacpp cannot be checked against the ones it accepts. Run the tests from the GAIA "+
				"checkout, or update gaiacppParser if the parser moved", gaiacppParser)
		}
		dir = parent
	}
	text := string(src)
	start := strings.Index(text, "Cli parseArgs(")
	end := strings.Index(text, `usageError("unknown argument`)
	if start < 0 || end < start {
		t.Fatalf("%s no longer has a parseArgs that ends in an unknown-argument error; "+
			"update this reader to match the parser", gaiacppParser)
	}
	accepted, refused = map[string]bool{}, map[string]bool{}
	lines := strings.Split(text[start:end], "\n")
	for i, line := range lines {
		into := accepted
		// A branch whose body is a usage error names the flag to reject it.
		if i+1 < len(lines) && strings.HasPrefix(strings.TrimSpace(lines[i+1]), "usageError(") {
			into = refused
		}
		for _, m := range gaiacppFlagRe.FindAllStringSubmatch(line, -1) {
			into[m[1]] = true
		}
	}
	if len(accepted) < 5 {
		t.Fatalf("only %d flags were read out of %s; the reader no longer matches the parser", len(accepted), gaiacppParser)
	}
	return accepted, refused
}

// assertGaiacppAccepts fails for any argument in args that gaiacpp would exit on.
func assertGaiacppAccepts(t *testing.T, args []string) {
	t.Helper()
	accepted, _ := gaiacppFlags(t)
	for i, a := range args {
		if i > 0 && slices.Contains([]string{"--model", ClaudeModelFlag, "--max-helpers", HistoryFileFlag, SessionKindFlag}, args[i-1]) {
			continue
		}
		if !accepted[a] {
			t.Errorf("argv %v carries %q, which %s does not accept", args, a, gaiacppParser)
		}
	}
}

// Every flag the terminal UI can put on gaiacpp's command line, at launch or on
// a respawn, has to be one its parser accepts: it exits on anything else.
func TestEveryFlagPassedToGaiacppIsOneItsParserAccepts(t *testing.T) {
	accepted, refused := gaiacppFlags(t)
	for _, flag := range append([]string{catalog.NativeStdioFlag, FullAccessFlag, AcceptEditsFlag, WorkspaceFlag, "--model", HistoryFileFlag, SessionKindFlag},
		nativeAgent(t).DevArgs...) {
		if !accepted[flag] {
			t.Errorf("the terminal UI passes %s, which %s does not accept", flag, gaiacppParser)
		}
	}
	for _, flag := range []string{UseClaudeFlag, ClaudeModelFlag} {
		if !accepted[flag] || refused[flag] {
			t.Errorf("%s must be accepted by %s", flag, gaiacppParser)
		}
	}

	for _, opts := range []ForAgentOptions{
		{},
		{Workspace: true},
		{Dev: true},
		{FullAccess: true},
		{Model: "fireworks.deepseek-v4p1-flash"},
		{Dev: true, FullAccess: true, Model: "Gemma-4-E4B-it-GGUF"},
	} {
		c, err := ForAgent(nativeAgent(t), opts)
		if err != nil {
			t.Fatal(err)
		}
		sub := c.(*SubprocessClient)
		assertGaiacppAccepts(t, sub.args)
		for _, acceptEdits := range []bool{false, true} {
			sub.acceptEdits = acceptEdits
			for _, fullAccess := range []bool{false, true} {
				spawn := sub.spawnArgs(fullAccess)
				assertGaiacppAccepts(t, spawn)
				if slices.Contains(spawn, WorkspaceFlag) != (opts.Workspace && !fullAccess) {
					t.Errorf("incorrect workspace flag for full access %t: %v", fullAccess, spawn)
				}
				if len(spawn) == 0 || spawn[0] != catalog.NativeStdioFlag {
					t.Errorf("a respawn dropped %s: %v", catalog.NativeStdioFlag, spawn)
				}
			}
		}
		sub.RecordModelSwitch("amd.gpt-4.1", false)
		sub.RecordModelSwitch("claude-sonnet-5", true)
		assertGaiacppAccepts(t, sub.spawnArgs(true))
		c.Close()
	}
}

func TestDeveloperModeOnlyReachesInteractiveNativeSessions(t *testing.T) {
	for _, interactive := range []bool{false, true} {
		c, err := ForAgent(nativeAgent(t), ForAgentOptions{Interactive: interactive, DeveloperMode: true})
		if err != nil {
			t.Fatal(err)
		}
		if c.(*SubprocessClient).developerMode != interactive {
			t.Errorf("wrong developer mode for interactive=%v", interactive)
		}
		c.Close()
	}
}

func TestTheNativeAgentIsLaunchedOnStdioWithTheFlagsItAccepts(t *testing.T) {
	c, err := ForAgent(nativeAgent(t), ForAgentOptions{
		Dev: true, FullAccess: true, Model: "fireworks.deepseek-v4p1-flash",
	})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	sub := c.(*SubprocessClient)
	if !sub.Native() || !sub.canonical {
		t.Fatalf("native=%v canonical=%v; gaiacpp speaks the canonical dialect", sub.Native(), sub.canonical)
	}
	want := []string{"--stdio", "--dev", "--full-access", "--model", "fireworks.deepseek-v4p1-flash"}
	if !reflect.DeepEqual(sub.args, want) {
		t.Errorf("argv = %v, want %v", sub.args, want)
	}
}

// With no model named, gaiacpp (which reads no GAIA config) is told GAIA's
// local chat model, so a small PC starts on its Qwen3.5 pick, not Gemma; a
// Claude default names nothing.
func TestTheNativeAgentStartsOnGAIAsLocalModel(t *testing.T) {
	for _, tc := range []struct {
		config string
		want   []string
	}{
		{`{"harness_mode":"full","default_model":"Qwen3.5-2B-GGUF"}`, []string{"--stdio", "--model", "Qwen3.5-2B-GGUF"}},
		{`{"default_model":"claude-sonnet-4-6"}`, []string{"--stdio"}},
	} {
		path := filepath.Join(t.TempDir(), "config.json")
		if err := os.WriteFile(path, []byte(tc.config), 0o600); err != nil {
			t.Fatal(err)
		}
		t.Setenv("GAIA_CONFIG_FILE", path)
		c, err := ForAgent(nativeAgent(t), ForAgentOptions{})
		if err != nil {
			t.Fatal(err)
		}
		sub := c.(*SubprocessClient)
		if !reflect.DeepEqual(sub.args, tc.want) {
			t.Errorf("%s: argv = %v, want %v", tc.config, sub.args, tc.want)
		}
		c.Close()
	}
}

// The Python agent's launch is unchanged: no --stdio, and Claude still reaches it.
func TestThePythonAgentKeepsItsLaunchAndItsClaudeFlags(t *testing.T) {
	agent := nativeAgent(t)
	agent.Native, agent.BinaryArgs = false, nil
	c, err := ForAgent(agent, ForAgentOptions{UseClaude: true, ClaudeModel: "claude-sonnet-5"})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	sub := c.(*SubprocessClient)
	if sub.Native() {
		t.Error("the Python agent was built as the native one")
	}
	want := []string{UseClaudeFlag, ClaudeModelFlag, "claude-sonnet-5"}
	if !reflect.DeepEqual(sub.args, want) {
		t.Errorf("argv = %v, want %v", sub.args, want)
	}
}

func TestNativeClaudeLaunchAndRespawn(t *testing.T) {
	for _, id := range []string{"", "claude-sonnet-5"} {
		c, err := ForAgent(nativeAgent(t), ForAgentOptions{UseClaude: true, ClaudeModel: id, Model: "local"})
		if err != nil {
			t.Fatal(err)
		}
		sub := c.(*SubprocessClient)
		if !sub.Native() || !sub.ClaudeAtLaunch() || sub.ClaudeModelAtLaunch() != id || sub.ModelAtLaunch() != "" {
			t.Errorf("unexpected launch: %v", sub.args)
		}
		if !sub.RecordModelSwitch("claude-haiku-4-5", true) || sub.ClaudeModelAtLaunch() != "claude-haiku-4-5" {
			t.Errorf("lost Claude model change: %v", sub.args)
		}
		if sub.RecordModelSwitch("local", false) {
			t.Error("changed provider without a new launch")
		}
		for _, full := range []bool{false, true} {
			argv := sub.spawnArgs(full)
			assertGaiacppAccepts(t, argv)
			if !strings.Contains(strings.Join(argv, " "), UseClaudeFlag) {
				t.Errorf("lost provider: %v", argv)
			}
		}
		c.Close()
	}
}

// Changes to a remote provider require an explicit launch.
func TestNativeLemonadeClientCannotSwitchProviders(t *testing.T) {
	c := NewNativeSubprocessClient("unused", []string{"--stdio", "--model", "Gemma-4-E4B-it-GGUF"}, false)
	if c.RecordModelSwitch("claude-sonnet-5", true) {
		t.Fatal("a Claude switch was recorded for gaiacpp")
	}
	assertGaiacppAccepts(t, c.spawnArgs(false))
	if c.ModelAtLaunch() != "Gemma-4-E4B-it-GGUF" || c.ClaudeAtLaunch() {
		t.Errorf("a refused switch changed the launch: %v", c.args)
	}

	if !c.RecordModelSwitch("fireworks.deepseek-v4p1-flash", false) || c.ModelAtLaunch() != "fireworks.deepseek-v4p1-flash" {
		t.Errorf("a Lemonade switch was not recorded: %v", c.args)
	}
	if !c.SetModelBeforeStart("amd.gpt-4.1") {
		t.Error("a model picked before the first message was refused")
	}
	assertGaiacppAccepts(t, c.spawnArgs(true))
}

// gaiacpp reads only its environment, so the address and key GAIA resolved have
// to be handed to it; the Python agent finds both by itself. What it is handed
// is the terminal UI's decision and nothing else: an inherited address or key
// must never reach it beside, or in place of, the chosen one.
func TestTheNativeAgentGetsExactlyTheModelServerTheTUIChose(t *testing.T) {
	inherited := []string{
		"PATH=/bin",
		"LEMONADE_API_KEY=inherited-key",
		"GAIA_LEMONADE_EMBEDDED=1",
		"lemonade_base_url=http://stale.example:1/api/v1",
		"GAIA_BASE_URL=http://other.example:2/v1",
		"GAIA_CPP_BASE_URL=http://older.example:3/v1",
		"GAIA_API_KEY=other-key",
		"GAIA_MODEL_ID=kept",
	}
	envOf := func(t *testing.T) []string {
		t.Helper()
		env, err := nativeEnv(context.Background(), inherited)
		if err != nil {
			t.Fatal(err)
		}
		return env
	}

	t.Run("an address and key the user set", func(t *testing.T) {
		isolateSubprocessConnection(t)
		t.Setenv("LEMONADE_BASE_URL", "http://127.0.0.1:9123")
		t.Setenv("LEMONADE_API_KEY", "user-key")
		want := []string{"PATH=/bin", "GAIA_MODEL_ID=kept",
			"LEMONADE_BASE_URL=http://127.0.0.1:9123/api/v1", "LEMONADE_API_KEY=user-key"}
		if got := envOf(t); !reflect.DeepEqual(got, want) {
			t.Errorf("env = %v\nwant  %v", got, want)
		}
	})

	t.Run("GAIA's own server, with its key", func(t *testing.T) {
		dir := isolateSubprocessConnection(t)
		writeEmbeddedState(t, dir, 49152, "embedded-key")
		want := []string{"PATH=/bin", "GAIA_MODEL_ID=kept",
			"LEMONADE_BASE_URL=http://localhost:49152/api/v1", "LEMONADE_API_KEY=embedded-key"}
		if got := envOf(t); !reflect.DeepEqual(got, want) {
			t.Errorf("env = %v\nwant  %v", got, want)
		}
	})

	// The user chose GAIA's own server over the one LEMONADE_BASE_URL names, so
	// the key exported for that other server is not GAIA's to send anywhere.
	t.Run("a key that belongs to a server GAIA no longer uses", func(t *testing.T) {
		dir := isolateSubprocessConnection(t)
		config := `{"lemonade_mode": "gaia", "lemonade_env_url_ignored": "http://elsewhere.example:8000/api/v1"}`
		if err := os.WriteFile(filepath.Join(dir, "config.json"), []byte(config), 0o600); err != nil {
			t.Fatal(err)
		}
		t.Setenv("LEMONADE_BASE_URL", "http://elsewhere.example:8000")
		t.Setenv("LEMONADE_API_KEY", "elsewhere-key")
		want := []string{"PATH=/bin", "GAIA_MODEL_ID=kept", "LEMONADE_BASE_URL=http://localhost:13305/api/v1"}
		got := envOf(t)
		if !reflect.DeepEqual(got, want) {
			t.Errorf("env = %v\nwant  %v", got, want)
		}
		for _, kv := range got {
			if strings.Contains(kv, "key") {
				t.Errorf("a key reached the child for a server it was not issued for: %s", kv)
			}
		}
	})

	t.Run("nothing chosen", func(t *testing.T) {
		isolateSubprocessConnection(t)
		want := []string{"PATH=/bin", "GAIA_MODEL_ID=kept", "LEMONADE_BASE_URL=http://localhost:13305/api/v1"}
		if got := envOf(t); !reflect.DeepEqual(got, want) {
			t.Errorf("env = %v\nwant  %v", got, want)
		}
	})
}

func writeEmbeddedState(t *testing.T, gaiaHome string, port int, key string) {
	t.Helper()
	state := filepath.Join(gaiaHome, "lemonade")
	if err := os.MkdirAll(state, 0o755); err != nil {
		t.Fatal(err)
	}
	body := fmt.Sprintf(`{"pid": %d, "port": %d, "api_key": %q}`, os.Getpid(), port, key)
	if err := os.WriteFile(filepath.Join(state, "state.json"), []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestLeftoverProcessMessagesNameTheProgramThatRan(t *testing.T) {
	c := NewNativeSubprocessClient(filepath.Join("some", "dir", "gaiacpp.exe"), nil, false)
	if c.processName() != "gaiacpp" {
		t.Errorf("process name = %q", c.processName())
	}
	notice := respawnNotice(false, fmt.Errorf("access denied"), c.processName())
	if !strings.Contains(notice, "leftover gaiacpp process") || strings.Contains(notice, "gaia-agent") {
		t.Errorf("the notice names the wrong program: %s", notice)
	}
}

// The parts /features switched off reach gaiacpp as flags, and every one is a flag it accepts.
func TestTheNativeAgentGetsTheFlagsForTheSavedFeatures(t *testing.T) {
	for _, tc := range []struct {
		config string
		want   []string
	}{
		{`{"harness_mode":"light"}`, []string{"--stdio", "--model", "m", "--no-memory", "--no-documents", "--no-vision", "--no-skills", "--no-media", "--max-helpers", "0", "--no-full-model-server"}},
		{`{"harness_mode":"full","harness_parts":{"web":false}}`, []string{"--stdio", "--model", "m", "--no-web"}},
		{`{"harness_mode":"full","harness_parts":{"full_model_server":false}}`, []string{"--stdio", "--model", "m", "--no-full-model-server"}},
		{`{}`, []string{"--stdio", "--model", "m"}},
	} {
		t.Setenv(catalog.HarnessRAMEnv, "64")
		path := filepath.Join(t.TempDir(), "config.json")
		if err := os.WriteFile(path, []byte(tc.config), 0o600); err != nil {
			t.Fatal(err)
		}
		t.Setenv("GAIA_CONFIG_FILE", path)
		c, err := ForAgent(nativeAgent(t), ForAgentOptions{Model: "m"})
		if err != nil {
			t.Fatal(err)
		}
		sub := c.(*SubprocessClient)
		if !reflect.DeepEqual(sub.args, tc.want) {
			t.Errorf("%s: argv = %v, want %v", tc.config, sub.args, tc.want)
		}
		assertGaiacppAccepts(t, sub.args)
		c.Close()
	}
}

// A malformed saved feature refuses the launch instead of starting with every part on.
func TestTheNativeAgentRefusesUnreadableFeatures(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"harness_parts":{"web":"off"}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
	_, err := ForAgent(nativeAgent(t), ForAgentOptions{})
	if err == nil || !strings.Contains(err.Error(), "harness_parts.web") {
		t.Fatalf("err = %v, want one naming harness_parts.web", err)
	}
	// The gate has no input line, so the way out is a command, not /features.
	if !strings.Contains(err.Error(), "gaia config set harness_mode full") || strings.Contains(err.Error(), "/features") {
		t.Errorf("err = %v, want it to name `gaia config set harness_mode full` and no chat command", err)
	}
}

// A cloud chat model gets the same part flags and no window cap: the compact
// model server is a local load setting.
func TestTheNativeAgentOnACloudModelGetsNoWindowCap(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"harness_mode":"light"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
	t.Setenv(catalog.HarnessRAMEnv, "16")
	c, err := ForAgent(nativeAgent(t), ForAgentOptions{Model: "fireworks.glm"})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	args := c.(*SubprocessClient).args
	want := []string{"--stdio", "--model", "fireworks.glm", "--no-memory", "--no-documents", "--no-vision", "--no-skills", "--no-media", "--max-helpers", "0", "--no-full-model-server"}
	if !reflect.DeepEqual(args, want) {
		t.Errorf("argv = %v, want %v", args, want)
	}
	for _, a := range args {
		if a == "--ctx-size" || a == strconv.Itoa(catalog.CompactContext) {
			t.Errorf("argv %v caps the window of a cloud model", args)
		}
	}
}

// With no saved mode the flags follow this PC: a 16 GB one, or one of up to
// 32 GB whose chat model is the 2B, runs Light, and never on a cloud chat model.
// The user's own overrides go on top.
func TestTheNativeAgentGetsTheFlagsAutomaticPicks(t *testing.T) {
	light := []string{"--no-memory", "--no-documents", "--no-vision", "--no-skills", "--no-media", "--max-helpers", "0", "--no-full-model-server"}
	for _, tc := range []struct {
		ram, config string
		want        []string
	}{
		{"16", `{}`, light},
		{"15.9", `{"harness_mode":null}`, light},
		{"32", `{"default_model":"Qwen3.5-2B-GGUF"}`, light},
		{"32.1", `{"default_model":"Qwen3.5-2B-GGUF"}`, nil},
		{"64", `{"default_model":"Qwen3.5-2B-GGUF"}`, nil},
		{"16", `{"run_mode":"cloud"}`, []string{"--no-media", "--max-helpers", "0", "--no-full-model-server"}},
		{"16", `{"last_model":"fireworks.glm-5","default_model":"Qwen3.5-2B-GGUF"}`, []string{"--no-media", "--max-helpers", "0", "--no-full-model-server"}},
		{"16", `{"last_model":"hybrid"}`, light},
		{"64", `{"run_mode":"cloud"}`, nil},
		{"16", `{"harness_parts":{"memory":true}}`, light[1:]},
		{"32", `{}`, []string{"--no-media", "--max-helpers", "0", "--no-full-model-server"}},
		{"64", `{}`, nil},
		{"16", `{"harness_mode":"full"}`, nil},
	} {
		path := filepath.Join(t.TempDir(), "config.json")
		if err := os.WriteFile(path, []byte(tc.config), 0o600); err != nil {
			t.Fatal(err)
		}
		t.Setenv("GAIA_CONFIG_FILE", path)
		t.Setenv(catalog.HarnessRAMEnv, tc.ram)
		c, err := ForAgent(nativeAgent(t), ForAgentOptions{Model: "m"})
		if err != nil {
			t.Fatal(err)
		}
		sub := c.(*SubprocessClient)
		want := append([]string{"--stdio", "--model", "m"}, tc.want...)
		if !reflect.DeepEqual(sub.args, want) {
			t.Errorf("%s GB %s: argv = %v, want %v", tc.ram, tc.config, sub.args, want)
		}
		assertGaiacppAccepts(t, sub.args)
		c.Close()
	}
}

// A GAIA_HARNESS_RAM_GB that is not a size refuses the launch, naming the variable.
func TestTheNativeAgentRefusesABadRAMOverride(t *testing.T) {
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(t.TempDir(), "config.json"))
	t.Setenv(catalog.HarnessRAMEnv, "plenty")
	if _, err := ForAgent(nativeAgent(t), ForAgentOptions{}); err == nil || !strings.Contains(err.Error(), catalog.HarnessRAMEnv) {
		t.Fatalf("err = %v, want one naming %s", err, catalog.HarnessRAMEnv)
	}
}

// An agent binary older than the terminal app exits on a flag it doesn't know:
// it gets only the flags its --help lists, and the log names the rest.
func TestAnOlderGaiacppGetsOnlyTheFlagsItKnows(t *testing.T) {
	old := gaiacppKnownFlags
	t.Cleanup(func() { gaiacppKnownFlags = old })
	gaiacppKnownFlags = func(string) (map[string]bool, error) {
		return parseHelpFlags("  --no-web   no web\n  --no-skills  ...\n  --no-memory\n  --max-helpers N\n"), nil
	}
	t.Setenv(catalog.HarnessRAMEnv, "64")
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"harness_mode":"light"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
	var logged []string
	c, err := ForAgent(nativeAgent(t), ForAgentOptions{Model: "m", Logf: func(f string, a ...any) {
		logged = append(logged, fmt.Sprintf(f, a...))
	}})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	want := []string{"--stdio", "--model", "m", "--no-memory", "--no-skills", "--max-helpers", "0"}
	if got := c.(*SubprocessClient).args; !reflect.DeepEqual(got, want) {
		t.Errorf("argv = %v, want %v", got, want)
	}
	said := strings.Join(logged, "\n")
	if !strings.Contains(said, "document_search, image_reading") || !strings.Contains(said, "gaia init") {
		t.Errorf("the log does not name the parts left on and the fix: %q", said)
	}
}

// gaiacpp keeps a session in the same files as the Python agent, so it gets the
// same two flags; one from before it did gets neither, and the log says so.
func TestGaiacppGetsTheSessionFlagsUnlessItPredatesThem(t *testing.T) {
	t.Setenv(catalog.HarnessRAMEnv, "64")
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(t.TempDir(), "config.json"))
	old := gaiacppKnownFlags
	t.Cleanup(func() { gaiacppKnownFlags = old })
	history := filepath.Join(t.TempDir(), "00000000abcdef12.sqlite3")
	launch := func(known string) ([]string, string) {
		gaiacppKnownFlags = func(string) (map[string]bool, error) { return parseHelpFlags(known), nil }
		var logged []string
		c, err := ForAgent(nativeAgent(t), ForAgentOptions{Model: "m", HistoryFile: history, SessionKind: "chat",
			Logf: func(f string, a ...any) { logged = append(logged, fmt.Sprintf(f, a...)) }})
		if err != nil {
			t.Fatal(err)
		}
		defer c.Close()
		return c.(*SubprocessClient).args, strings.Join(logged, "\n")
	}
	args, said := launch("  --stdio\n  --history-file PATH\n  --session-kind KIND\n")
	want := []string{"--stdio", "--model", "m", HistoryFileFlag, history, SessionKindFlag, "chat"}
	if !reflect.DeepEqual(args, want) || said != "" {
		t.Errorf("argv = %v, want %v (log %q)", args, want, said)
	}
	assertGaiacppAccepts(t, args)
	args, said = launch("  --stdio\n")
	if want := []string{"--stdio", "--model", "m"}; !reflect.DeepEqual(args, want) {
		t.Errorf("an older gaiacpp got flags it exits on: %v", args)
	}
	if !strings.Contains(said, "keeps no sessions") {
		t.Errorf("the log does not say the chat is not kept: %q", said)
	}
}

func TestHelpFlagsAreReadWholeAndNotFromInsideWords(t *testing.T) {
	known := parseHelpFlags("Usage: gaiacpp [--stdio] -m, --model ID\n  --no-vision   Image reading off (pre--no-vision is not one)\n  see a--b\n")
	for _, f := range []string{"--stdio", "--model", "--no-vision"} {
		if !known[f] {
			t.Errorf("%s was not read from the help text: %v", f, known)
		}
	}
	if known["--b"] {
		t.Errorf("a flag was read from inside a word: %v", known)
	}
}

func TestDirectClaudeDropsLocalCredentials(t *testing.T) {
	env := withoutModelServerEnv([]string{"GAIA_BASE_URL=other", "GAIA_API_KEY=local", "lemonade_api_key=local", "ANTHROPIC_API_KEY=direct", "HOME=test"})
	if !reflect.DeepEqual(env, []string{"ANTHROPIC_API_KEY=direct", "HOME=test"}) {
		t.Fatalf("wrong provider environment: %v", env)
	}
}

func TestNativeQuestionsNeedALiveHostAndSupportingBinary(t *testing.T) {
	t.Setenv(catalog.HarnessRAMEnv, "64")
	t.Setenv("GAIA_CONFIG_FILE", filepath.Join(t.TempDir(), "config.json"))
	old := gaiacppKnownFlags
	t.Cleanup(func() { gaiacppKnownFlags = old })
	for _, interactive := range []bool{true, false} {
		for _, supported := range []bool{true, false} {
			gaiacppKnownFlags = func(string) (map[string]bool, error) {
				return map[string]bool{"--stdio-questions": supported}, nil
			}
			c, err := ForAgent(nativeAgent(t), ForAgentOptions{Model: "m", Interactive: interactive})
			if err != nil {
				t.Fatal(err)
			}
			args := c.(*SubprocessClient).args
			c.Close()
			if slices.Contains(args, "--stdio-questions") != (interactive && supported) {
				t.Fatalf("interactive=%v supported=%v argv=%v", interactive, supported, args)
			}
		}
	}
}

func TestNativeQuestionReplyIsBoundToOneRequest(t *testing.T) {
	c, stdin := startedWithRecorder()
	c.native = true
	c.args = []string{"--stdio", "--stdio-questions"}
	ctx := context.Background()
	card := event.CanonicalNeedsInputEvent{RequestID: "q1"}
	c.trackQuestion(card)
	if c.Respond(ctx, "old", "wrong") == nil {
		t.Fatal("stale answer accepted")
	}
	if err := c.Respond(ctx, "q1", "turquoise"); err != nil {
		t.Fatal(err)
	}
	if c.Respond(ctx, "q1", "late") == nil {
		t.Fatal("duplicate answer accepted")
	}
	c.trackQuestion(card)
	c.trackQuestion(event.CanonicalToolResultEvent{Tool: "request_user_input"})
	if c.Respond(ctx, "q1", "expired") == nil {
		t.Fatal("expired answer accepted")
	}
	var got map[string]string
	if err := json.Unmarshal(stdin.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	want := map[string]string{"gaia_control": "question_answer", "request_id": "q1", "value": "turquoise"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("reply = %v", got)
	}
}

func TestNativeQuestionResumesOriginalStream(t *testing.T) {
	bin := buildAgentFrom(t, t.TempDir(), "question", `package main
import ("os"; "encoding/json")
func main() {
    in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
    var query, reply map[string]string
    if in.Decode(&query) != nil {return}
    out.Encode(map[string]string{"type":"needs_input","request_id":"pick", "question":"Which color?"})
    if in.Decode(&reply) != nil || reply["gaia_control"] != "question_answer" || reply["request_id"] != "pick" {return}
    out.Encode(map[string]string{"type":"final","answer":reply["value"]})
    in.Decode(&query)
}
`)
	c := NewNativeSubprocessClient(bin, []string{"--stdio", "--stdio-questions"}, false)
	defer c.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	ch, err := c.Send(ctx, "ask for the color")
	if err != nil {
		t.Fatal(err)
	}
	var answer string
	for msg := range ch {
		switch e := msg.(type) {
		case event.CanonicalNeedsInputEvent:
			if err := c.Respond(ctx, e.RequestID, "green"); err != nil {
				t.Fatal(err)
			}
		case event.CanonicalFinalEvent:
			answer = e.Answer
		}
	}
	if answer != "green" {
		t.Fatalf("reply did not reach the running turn: %q", answer)
	}
}

// A switch turned on in config.json reaches gaiacpp's command line, after the part flags.
func TestTheNativeAgentGetsComputerUseOnlyWhenItsSwitchIsOn(t *testing.T) {
	for _, tc := range []struct {
		config string
		want   []string
	}{
		{`{"harness_mode":"full"}`, []string{"--stdio", "--model", "m"}},
		{`{"harness_mode":"full","harness_switches":{"computer_use":false}}`, []string{"--stdio", "--model", "m"}},
		{`{"harness_mode":"full","harness_switches":{"computer_use":true}}`, []string{"--stdio", "--model", "m", "--computer-use"}},
		{`{"harness_mode":"full","harness_parts":{"web":false},"harness_switches":{"computer_use":true}}`,
			[]string{"--stdio", "--model", "m", "--no-web", "--computer-use"}},
	} {
		t.Setenv(catalog.HarnessRAMEnv, "64")
		path := filepath.Join(t.TempDir(), "config.json")
		if err := os.WriteFile(path, []byte(tc.config), 0o600); err != nil {
			t.Fatal(err)
		}
		t.Setenv("GAIA_CONFIG_FILE", path)
		c, err := ForAgent(nativeAgent(t), ForAgentOptions{Model: "m"})
		if err != nil {
			t.Fatal(err)
		}
		sub := c.(*SubprocessClient)
		if !reflect.DeepEqual(sub.args, tc.want) {
			t.Errorf("%s: argv = %v, want %v", tc.config, sub.args, tc.want)
		}
		assertGaiacppAccepts(t, sub.args)
		c.Close()
	}
}

// An older gaiacpp exits on --computer-use, so it starts without it and the log says so.
func TestAnOlderGaiacppStartsWithoutComputerUse(t *testing.T) {
	old := gaiacppKnownFlags
	gaiacppKnownFlags = func(string) (map[string]bool, error) { return map[string]bool{"--no-web": true}, nil }
	t.Cleanup(func() { gaiacppKnownFlags = old })
	t.Setenv(catalog.HarnessRAMEnv, "64")
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"harness_mode":"full","harness_switches":{"computer_use":true}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
	var logged []string
	c, err := ForAgent(nativeAgent(t), ForAgentOptions{Model: "m", Logf: func(f string, a ...any) { logged = append(logged, fmt.Sprintf(f, a...)) }})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	if sub := c.(*SubprocessClient); !reflect.DeepEqual(sub.args, []string{"--stdio", "--model", "m"}) {
		t.Errorf("argv = %v, want no --computer-use", sub.args)
	}
	if text := strings.Join(logged, "\n"); !strings.Contains(text, "cannot turn on computer_use") {
		t.Errorf("log = %q, want it to say computer_use stays off", text)
	}
}

// A switch value that is not a bool refuses the launch and names the key.
func TestTheNativeAgentRefusesAnUnreadableSwitch(t *testing.T) {
	t.Setenv(catalog.HarnessRAMEnv, "64")
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"harness_switches":{"computer_use":"on"}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_CONFIG_FILE", path)
	_, err := ForAgent(nativeAgent(t), ForAgentOptions{})
	if err == nil || !strings.Contains(err.Error(), "harness_switches.computer_use") {
		t.Fatalf("err = %v, want one naming harness_switches.computer_use", err)
	}
}
