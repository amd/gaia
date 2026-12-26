package preflight

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/gaiainit"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/textutil"
	"github.com/amd/gaia/tui/internal/ui/status"
	"github.com/amd/gaia/tui/internal/update"
)

// The local runner: readiness for an agent the TUI spawns itself.
//
// The flagship is a child process — TUI → agent → Lemonade — with no daemon, no
// HTTP port, no bearer token and no model-slot lease in the path. So none of
// the daemon runner's probes apply: there is no relay to ask, and asking would
// answer "not installed" for a launch that works. That is exactly why this
// launch used to have NO gate at all.
//
// Three rows, each probed directly on this machine for a local session, plus
// the Claude credential row when --use-claude is active:
//
//	GAIA agent  is the program on disk?      catalog.Find
//	Claude      is the Anthropic credential set?  process environment
//	Local AI    is the model server up?      one GET on loopback
//	AI model    are the models downloaded?   gaia init --check
//
// Every remedy is the daemon runner's, verbatim where one exists —
// lemonadeStartRemedy in particular is host-local, has no daemon dependency,
// and resolves the launcher against THIS machine rather than a GOOS table. Two
// screens that answer "Lemonade is down" with two different commands is the
// drift this reuse exists to prevent.

// lemonadeProbeTimeout bounds the one loopback GET that proves the model server
// is serving. A healthy server answers in milliseconds; past this it is not
// answering rather than answering slowly.
const lemonadeProbeTimeout = 3 * time.Second

// lemonadeBaseURLEnv points the agent at a specific server, possibly on another
// machine. When it is set it is the ONLY thing probed: finding a local server
// on 13305 would prove nothing about the one the agent will actually use.
const lemonadeBaseURLEnv = "LEMONADE_BASE_URL"

// claudeAPIKeyEnv is the credential the agent's Claude provider reads before
// constructing its first client. The preflight only checks presence; it never
// prints the value or makes a remote request that could validate a secret.
const claudeAPIKeyEnv = "ANTHROPIC_API_KEY"

var (
	errFixFailed = errors.New("the fix did not succeed")
	errNoFix     = errors.New("this row has no fix that can be applied from here")
)

// LocalOptions describes the agent the local runner is checking.
type LocalOptions struct {
	// Binary is the executable to look for, e.g. "gaia-agent".
	Binary string
	// ClaudeMode mirrors --use-claude. It changes what "ready" means: a
	// Claude-backed session never calls the local chat LLM, so `gaia init` is
	// asked with --skip-chat-model and a down Lemonade must not refuse the
	// launch — see checkLemonade.
	ClaudeMode bool
	Model      string
	// ChatProvider is where the user chose to run chat — "local", "fireworks",
	// "amd", or another Lemonade provider — empty when no choice is known. A
	// cloud provider with no Model yet is connected before anything downloads.
	ChatProvider string
	// AskWhereChatRuns makes a first run with no known choice open on "where
	// should chat run?", so the chat-model download is never chosen by default.
	// Set by the interactive gate only: a headless run has nobody to ask.
	AskWhereChatRuns bool
	// Native marks the C++ agent (gaiacpp). It needs no Python setup and no
	// embedding model, so the model row is answered by the model server alone.
	Native bool
}

// NewLocalRunner builds the runner for an agent the TUI spawns itself.
func NewLocalRunner(opts LocalOptions) Runner { return localRunner{opts: opts} }

type localRunner struct{ opts LocalOptions }

// WithChatProvider is this runner once the user has said where chat runs.
func (l localRunner) WithChatProvider(provider string) Runner {
	l.opts.ChatProvider = provider
	return l
}

// chatChosen reports whether anything already says where chat runs.
func (l localRunner) chatChosen() bool {
	return l.opts.ClaudeMode || l.opts.Model != "" || l.opts.ChatProvider != ""
}

// asksWhereChatRuns reports whether a first run should open on the choice.
func (l localRunner) asksWhereChatRuns() bool {
	return l.opts.AskWhereChatRuns && !l.chatChosen()
}

// unconnectedCloud is the cloud provider the user chose before picking one of
// its models, or "" — that provider still has to be connected.
func (l localRunner) unconnectedCloud() string {
	if l.opts.ClaudeMode || l.opts.Model != "" || !lemonade.IsCloudProvider(l.opts.ChatProvider) {
		return ""
	}
	return l.opts.ChatProvider
}

func (l localRunner) Label() string { return "local" }

func (l localRunner) Rows(cfg Config) []Row {
	rows := []Row{
		{Key: KeyBinary, Label: cfg.AgentName + " agent"},
	}
	if l.opts.ClaudeMode {
		rows = append(rows, Row{Key: KeyClaudeCredential, Label: "Claude credential"})
	}
	modelLabel := modelRowLabel
	switch {
	case l.unconnectedCloud() != "":
		modelLabel = lemonade.Label(l.unconnectedCloud())
	case l.opts.Native:
	case l.skipChatModel() && l.pickedLocalModel() == "":
		modelLabel = "Embeddings"
	}
	rows = append(rows,
		Row{Key: KeyLemonade, Label: lemonadeRowLabel, Step: installServerStep},
		Row{Key: KeyModel, Label: modelLabel, Step: l.downloadStep(nil)},
	)
	for i := range rows {
		rows[i].State = StatePending
		rows[i].Line = "—"
	}
	return rows
}

// Check walks the rows in dependency order and STOPS at the first
// failure, the same way the daemon walk does: "the models are not downloaded"
// is meaningless when the program that would use them is not on the machine.
func (l localRunner) Check(ctx context.Context, cfg Config) Report {
	var models []gaiainit.Model
	rep := l.walk(ctx, cfg, &models)
	if l.asksWhereChatRuns() && len(rep.Steps()) > 0 {
		options := chatOptions(downloadSize(models), l.localFit(ctx, rep, models))
		rep = withChatStep(rep, withGatewayReach(ctx, options))
	}
	return rep
}

func (l localRunner) walk(ctx context.Context, cfg Config, models *[]gaiainit.Model) Report {
	cfg = cfg.withDefaults()
	rep := Report{AgentID: cfg.AgentID, AgentName: cfg.AgentName, Rows: l.Rows(cfg)}

	steps := []func(context.Context, Config) Row{l.checkBinary}
	if l.opts.ClaudeMode {
		steps = append(steps, l.checkClaudeCredential)
	}
	steps = append(steps, l.checkLemonade, func(ctx context.Context, cfg Config) Row {
		row, chat, chatID, st := l.verifyModelsStatus(ctx, cfg)
		rep.Chat = chat
		rep.ChatModel = chatID
		*models = st.Models
		if st.AgentOnly() {
			l.markUntrustedPathAgent(&rep, cfg, &row)
		}
		return row
	})
	for _, step := range steps {
		row := step(ctx, cfg)
		setRow(&rep, row)
		if row.State == StateFailed {
			markPending(&rep)
			return rep
		}
	}
	return rep
}

// --- 1.5. the Claude credential --------------------------------------------

// claudeCredentialConfigured mirrors the agent's credential sources that are
// available before the child starts: an inherited process variable or a .env
// file discoverable from the TUI's working directory. The subprocess inherits
// that same working directory, so accepting a .env here cannot turn a launch
// into a false pass that the child would reject.
func claudeCredentialConfigured() bool {
	if strings.TrimSpace(os.Getenv(claudeAPIKeyEnv)) != "" {
		return true
	}

	dir, err := os.Getwd()
	if err != nil {
		return false
	}
	for {
		if dotenvHasNonEmptyValue(filepath.Join(dir, ".env"), claudeAPIKeyEnv) {
			return true
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return false
		}
		dir = parent
	}
}

// dotenvHasNonEmptyValue reads only the named key. It is intentionally a
// small presence check rather than a general dotenv loader: preflight must not
// mutate the TUI environment or expose a credential in a report.
func dotenvHasNonEmptyValue(path, key string) bool {
	file, err := os.Open(path)
	if err != nil {
		return false
	}
	defer file.Close()

	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		line = strings.TrimSpace(strings.TrimPrefix(line, "export "))
		name, value, ok := strings.Cut(line, "=")
		if !ok || strings.TrimSpace(name) != key {
			continue
		}
		if strings.TrimSpace(dotenvValue(value)) != "" {
			return true
		}
	}
	return false
}

func dotenvValue(value string) string {
	value = strings.TrimSpace(value)
	if len(value) >= 2 && value[0] == '"' && value[len(value)-1] == '"' {
		if unquoted, err := strconv.Unquote(value); err == nil {
			return unquoted
		}
	}
	if len(value) >= 2 && value[0] == '\'' && value[len(value)-1] == '\'' {
		return value[1 : len(value)-1]
	}
	return value
}

func (l localRunner) checkClaudeCredential(_ context.Context, _ Config) Row {
	row := Row{Key: KeyClaudeCredential}
	if claudeCredentialConfigured() {
		row.State = StateOK
		row.Line = "set"
		return row
	}

	row.State = StateFailed
	row.Disposition = status.DispositionHalt
	row.Line = "not set"
	row.Detail = "Claude needs an Anthropic credential before the first message."
	row.Remedy = Remedy{
		Action: "Set " + claudeAPIKeyEnv + " (or put it in .env), then relaunch — this session cannot pick up a variable exported after it started.",
		Where:  "https://docs.anthropic.com/en/api/getting-started",
	}
	// Keep the raw answer diagnostic but never include the value of the secret.
	row.Raw = claudeAPIKeyEnv + " is not set"
	return row
}

// --- 1. the agent's own program --------------------------------------------

func (l localRunner) checkBinary(_ context.Context, cfg Config) Row {
	row := Row{Key: KeyBinary}
	found := catalog.Find(l.opts.Binary, cfg.AgentID)

	switch {
	case found.Found() && found.PresenceOnly:
		// Windows carries no exec bit, and this match had no PATHEXT extension
		// either, so all that was established is that a file is sitting there.
		// Notify, not Halt: the launch is about to prove it for real, and a
		// prompt the user cannot act on would fire on every launch forever.
		row.State = StateUnknown
		row.Disposition = status.DispositionNotify
		row.Line = "found at " + found.Path
		row.Detail = "Only that the file is there — Windows carries no way to check it " +
			"runs on this machine until it starts."
		row.Raw = found.Path
		return row

	case found.Found():
		row.State = StateOK
		row.Line = found.Path
		row.Raw = found.Path
		return row

	case found.Unverified != "":
		// A file IS there; nothing proves what it is. `gaia-agent` is both the
		// stdio child this wants and the frozen REST sidecar other installers
		// stage into the same directory (#3062), so running it is not safe.
		row.State = StateFailed
		row.Disposition = status.DispositionHalt
		row.Line = "install unfinished"
		row.Detail = fmt.Sprintf(
			"%s is there but the install left no %s behind, so nothing proves it is the "+
				"right program to run.", found.Unverified, catalog.SentinelName)
		row.Remedy = Remedy{
			Action:  "Install it again so the install can finish and verify itself.",
			Command: catalog.InstallCommand,
			Where:   catalog.AgentDocsURL,
		}
		row.Raw = found.Unverified
		return row
	}

	// The common case for anyone who ran only the TUI binary.
	//
	// The PROGRAM is named, not whatever path the entry happened to carry: the
	// installer ships `gaia-agent`, and "it ships C:/some/where/gaia-agent" is
	// a claim about a path nobody has.
	program := filepath.Base(l.opts.Binary)
	row.State = StateFailed
	row.Disposition = status.DispositionHalt
	row.Line = "not on this machine"
	row.Detail = fmt.Sprintf(
		"%s is the program that does the thinking. Nothing runs without it.\nLooked in:  %s",
		program, strings.Join(found.Looked, ", "))
	row.Remedy = Remedy{
		// The URL rides in the action, not in Command: that field renders under
		// `run:` and means "type this", and a URL is not a command.
		Action: "Re-run the GAIA installer — it ships " + program +
			" alongside gaia-cli: " + catalog.InstallerURL,
		Where: catalog.AgentDocsURL,
	}
	// No one-key fix: a TUI quietly fetching a ~90 MB binary over a path
	// nothing verifies is worse than telling the user where to get it.
	row.Fix = FixNone
	row.Raw = strings.Join(found.Looked, "\n")
	return row
}

// --- 2. the local model server ---------------------------------------------

func (l localRunner) checkLemonade(ctx context.Context, _ Config) Row {
	row := Row{Key: KeyLemonade}

	choice, err := lemonade.ReadChoice()
	if err != nil {
		row.State = StateFailed
		row.Disposition = status.DispositionHalt
		row.Line = "GAIA's config cannot be read"
		row.Detail = err.Error() + "."
		row.Raw = err.Error()
		return row
	}
	if external, active, err := lemonade.SavedExternal(); active {
		if err != nil {
			row.State = StateFailed
			row.Disposition = status.DispositionHalt
			row.Line = "your Lemonade Server is not set"
			row.Detail = err.Error() + "."
			row.Raw = err.Error()
			return row
		}
		// The user's own server: GAIA starts nothing for it, whatever it finds.
		return l.checkExternalLemonade(ctx, row, external)
	}
	if awaitsGAIALemonade(choice) {
		return gaiaLemonadeMissingRow(row)
	}
	if offersRunningLemonade(choice) {
		if found, ok := detectRunningLemonade(ctx); ok {
			return offerRow(found)
		}
	}

	base, reachable, probe := probeLemonade(ctx)
	row.Raw = probe

	if reachable {
		row.State = StateOK
		row.Line = "running at " + base
		return row
	}

	if l.opts.ClaudeMode {
		// --use-claude exists to avoid starting the local backend, so a down
		// Lemonade must not refuse this launch. It is not a pass either:
		// embeddings have no Anthropic equivalent, so document search, memory
		// and the code index still need it.
		row.State = StateUnknown
		row.Disposition = status.DispositionNotify
		row.Line = "not running — this session runs on Claude"
		row.Detail = "Chat works without it. Document search, memory and the code index " +
			"do not: embeddings are always computed locally."
		row.Remedy = lemonadeStartRemedy()
		return row
	}

	// A server on another machine is not GAIA's to start: a local one would not
	// make it answer, and the wait would only delay this row.
	if !isLoopback(base) {
		return remoteLemonadeDownRow(row, base)
	}
	// Starting Lemonade only brings up its standard port, so a chosen local
	// address on any other port would wait out the whole window for nothing.
	if env := lemonade.EnvBaseURL(); env != "" && !onLemonadePort(env) {
		return chosenLemonadeDownRow(row, base)
	}

	// Installed but stopped is the commonest way to land here, and it is the one
	// case this screen can resolve by itself. Starting is not installing: an
	// absent Lemonade still falls through to the `f` key below, because pulling
	// gigabytes needs a human to agree.
	if started, base, trace := tryAutoStartLemonade(ctx); started {
		row.State = StateOK
		row.Line = "started for you, running at " + base
		row.Raw = probe + "\n" + trace
		return row
	} else if trace != "" {
		// A failed attempt is reported, never swallowed: the row goes red as it
		// always did, and `d details` now shows what was run and how it failed.
		probe += "\n" + trace
		row.Raw = probe
	}

	row.State = StateFailed
	row.Disposition = status.DispositionHalt
	row.Line = "not running"
	row.Detail = "GAIA needs Lemonade to run local models or route chat to your chosen provider."
	row.Remedy = lemonadeStartRemedy()
	// Installing and starting Lemonade is `gaia init`'s job, so this row gets a
	// one-key setup — the server step only. The models wait for the model row,
	// which shows their real size once a provider can be picked.
	//
	// A bad LEMONADE_SERVER_PATH is excluded because `gaia init` provably cannot
	// fix it: setup would inherit the same bad value, so the key would fail
	// every time while the step that DOES fix it (unset the variable) sat below
	// as the optional alternative. A remote LEMONADE_BASE_URL never gets here.
	l0 := resolveLemonade()
	if l0.BadOverride != "" {
		return row
	}
	row.Fix = FixInstallServer
	if lemonadeNotInstalled() {
		// Nothing installed is how every new machine starts — a step, not a fault.
		row.FirstRun = true
		row.Line = "not installed yet"
		row.Step = installServerStep
		row.Detail = "Lemonade runs AI models on this machine and routes chat to the provider " +
			"you pick. Setup installs it privately for GAIA — nothing system-wide."
		return row
	}
	// Installed, and GAIA could not start it: a real failure, with the start
	// command as the manual alternative to `f`.
	if !l0.Found {
		// GAIA's own server is installed, which the shared remedy — resolved
		// from system installs — would call missing.
		row.Remedy = Remedy{
			Action:  "Press f and setup starts it. By hand instead: run this, then press r to re-check.",
			Command: "gaia lemonade embedded start",
			Where:   installDocs,
		}
		return row
	}
	row.Remedy.Action = "Press f and setup starts it. By hand instead: " + row.Remedy.Action
	return row
}

// remoteLemonadeDownRow is the row for a LEMONADE_BASE_URL on another machine
// that is not answering. It carries no command: how that server starts is up to
// whoever runs it, and no one-key setup either — `gaia init` refuses remote mode.
func remoteLemonadeDownRow(row Row, base string) Row {
	row.State = StateFailed
	row.Disposition = status.DispositionHalt
	row.Line = "not answering at " + base
	row.Detail = "LEMONADE_BASE_URL points at a Lemonade Server on another machine. " +
		"GAIA does not start that server, so it cannot bring it up from here."
	row.Remedy = Remedy{
		Action: "Make sure the Lemonade Server at " + base + " is running and reachable " +
			"from this machine, or fix LEMONADE_BASE_URL (unset it to use a local server). " +
			"Then press r to re-check.",
		Where: lemonadeDocs,
	}
	return row
}

// chosenLemonadeDownRow is the row for a down server LEMONADE_BASE_URL names on
// this machine at an address a started Lemonade does not listen on.
func chosenLemonadeDownRow(row Row, base string) Row {
	row.State = StateFailed
	row.Disposition = status.DispositionHalt
	row.Line = "not answering at " + base
	row.Detail = "LEMONADE_BASE_URL points at a model server you chose. GAIA doesn't " +
		"start a server at an address you chose, so it cannot bring this one up."
	row.Remedy = Remedy{
		Action: "Start the model server at " + base + " the way you usually do, " +
			"or fix LEMONADE_BASE_URL (unset it to use GAIA's local server). " +
			"Then press r to re-check.",
		Where: lemonadeDocs,
	}
	return row
}

// onLemonadePort reports whether a base URL names a port a started Lemonade
// listens on.
func onLemonadePort(baseURL string) bool {
	u, err := url.Parse(strings.TrimSpace(baseURL))
	if err != nil {
		return false
	}
	for _, p := range lemonade.LocalPorts {
		if u.Port() == p {
			return true
		}
	}
	return false
}

// installServerStep is the Lemonade row's first-run step.
const installServerStep = "install the local model server (~1 min)"

// probeLemonade asks the local model server for its model list, which is the
// smallest call that proves it is actually serving rather than merely bound.
// embeddedLemonade is what `gaia lemonade embedded` records about the private
// server it runs: a port chosen at start time, and a generated API key.
type embeddedLemonade = lemonade.EmbeddedState

// readEmbeddedLemonade loads that state file, or returns nil.
//
// Both fields matter and neither was used here. The port is picked when the
// server starts — 63207 on the machine this was found on — so probing the
// fixed 13305 could never reach it; and the key means an unauthenticated
// probe gets 401 from a server that is healthy and serving. Together they made
// this screen report "Lemonade not running" for GAIA's own model server, then
// offer to install a second one.
func readEmbeddedLemonade() *embeddedLemonade {
	return lemonade.ReadEmbedded()
}

// lemonadeAPIKey resolves the credential a local Lemonade may demand.
//
// LEMONADE_API_KEY wins when set, so an explicitly configured credential is
// never overridden by whatever a local state file happens to hold.
func lemonadeAPIKey() (string, error) {
	return lemonade.APIKeyFor(context.Background(), lemonade.ResolveBaseURL(""))
}

// It returns the base URL it settled on, whether it answered, and a trace for
// the details pane.
// probeLemonade asks whether a local model server is answering, and where.
//
// A var so a test can decide that answer. Without it every row-level test here
// depends on whether the developer running `go test` happens to have Lemonade
// up — which silently skipped the entire auto-start path on any machine that
// did, testing nothing while reporting green.
var probeLemonade = probeLemonadeHTTP

func probeLemonadeHTTP(ctx context.Context) (base string, reachable bool, trace string) {
	ctx, cancel := context.WithTimeout(ctx, lemonadeProbeTimeout)
	defer cancel()

	var bases []string
	if override := lemonade.EnvBaseURL(); override != "" {
		// The agent will use exactly this, so it is the only thing worth
		// probing — a local server on 13305 proves nothing about it.
		bases = []string{lemonade.ResolveBaseURL(override)}
	} else if readEmbeddedLemonade() != nil {
		// The agent resolves this recorded endpoint too. A different server
		// answering on a standard port cannot make that connection ready.
		bases = []string{lemonade.ResolveBaseURL("")}
	} else {
		for _, port := range lemonade.LocalPorts {
			bases = append(bases, "http://localhost:"+port+"/api/v1")
		}
	}

	// Authentication belongs to the endpoint being probed, not any redirect
	// target (even a different port on the same hostname).
	probeClient := *http.DefaultClient
	probeClient.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	var traces []string
	for _, b := range bases {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, b+"/models", nil)
		if err != nil {
			traces = append(traces, fmt.Sprintf("GET %s/models -> %v", b, err))
			continue
		}
		key, err := lemonade.APIKeyFor(ctx, b)
		if err != nil {
			traces = append(traces, err.Error())
			continue
		}
		if key != "" {
			req.Header.Set("Authorization", "Bearer "+key)
		}
		resp, err := probeClient.Do(req)
		if err != nil {
			traces = append(traces, fmt.Sprintf("GET %s/models -> %v", b, err))
			continue
		}
		resp.Body.Close()
		traces = append(traces, fmt.Sprintf("GET %s/models -> HTTP %d", b, resp.StatusCode))
		if resp.StatusCode == http.StatusUnauthorized {
			traces = append(traces, "  (401: a server IS listening but rejected the "+
				"credential — set LEMONADE_API_KEY, or check "+
				"~/.gaia/lemonade/state.json for the embedded server's key)")
		}
		if resp.StatusCode == http.StatusOK {
			return b, true, strings.Join(traces, "\n")
		}
	}
	return bases[len(bases)-1], false, strings.Join(traces, "\n")
}

// --- 3. the models -----------------------------------------------------------

// skipChatModel reports that setup must not pick and download the chat model:
// chat runs on Claude or a cloud provider, or the user already chose a local
// model — on a large PC the hardware default is an 82 GB download they may have
// picked Gemma precisely to avoid.
func (l localRunner) skipChatModel() bool {
	return l.opts.ClaudeMode || l.opts.Model != "" || lemonade.IsCloudProvider(l.opts.ChatProvider)
}

// pickedLocalModel is the local chat model the user chose, or "".
func (l localRunner) pickedLocalModel() string {
	if l.opts.ClaudeMode || isCloudChatID(l.opts.Model) {
		return ""
	}
	return l.opts.Model
}

// isCloudChatID is lemonade.IsCloudID plus the models of a provider the user
// added, which Lemonade stops listing once it forgets the key — so a missing one
// must reach the cloud check, not read as "not downloaded".
func isCloudChatID(id string) bool {
	if lemonade.IsCloudID(id) {
		return true
	}
	added, err := lemonade.IsAddedCloudID(id)
	if err != nil {
		// Reported where config.json is read; this keeps the id's own check.
		control.Logf("preflight: classifying %s without added providers: %v", id, err)
	}
	return added
}

// downloadedLocalModels lists the local models Lemonade has on disk. A var so
// tests can answer without a server.
var downloadedLocalModels = func(ctx context.Context) ([]lemonade.Model, error) {
	return lemonade.New("").Models(ctx, "local")
}

// checkPickedModel confirms the chosen local model is on disk; setup was told
// to leave the chat model alone, so nothing else would notice it missing.
func (l localRunner) checkPickedModel(ctx context.Context, row Row) Row {
	return checkLocalModelDownloaded(ctx, "", l.pickedLocalModel(), row)
}

// textTwinRow is the model row for a text-only twin that is not on the server
// and could not be registered.
func textTwinRow(row Row, model string, err error) Row {
	row.State = StateFailed
	row.Disposition = status.DispositionHalt
	row.Line = "could not set up " + lemonade.LocalLabel(model)
	row.Detail = err.Error()
	row.Raw = err.Error()
	row.Fix = FixNone
	row.Remedy = Remedy{Action: "Press r to try again, or press p and choose another model."}
	return row
}

// checkLocalModelDownloaded confirms a local model the user picked is on disk
// on the Lemonade at base ("" is the one GAIA talks to).
func checkLocalModelDownloaded(ctx context.Context, base, picked string, row Row) Row {
	// A twin registered elsewhere is unknown here. The listing still answers
	// first: with Lemonade down, its error is the one to show.
	twinErr := ensureTextTwin(ctx, base, picked)
	if twinErr != nil {
		control.Logf("preflight: %v", twinErr)
	}
	models, err := downloadedLocalModels(ctx)
	if err != nil {
		row.State = StateUnknown
		row.Disposition = status.DispositionNotify
		row.Line = "could not confirm " + picked + " is downloaded"
		row.Detail = err.Error()
		row.Raw = err.Error()
		return row
	}
	for _, m := range models {
		if lemonade.SameLocalID(m.ID, picked) {
			row.State = StateOK
			row.Line = "downloaded — chat uses " + picked
			return row
		}
	}
	if twinErr != nil {
		return textTwinRow(row, picked, twinErr)
	}
	row.State = StateFailed
	row.Disposition = status.DispositionHalt
	if lemonade.CouldBeCloudID(picked) {
		row.Line = picked + " can't be found"
		row.Detail = "Its cloud provider may not be connected any more, or the model was removed from this PC."
		row.Fix = FixNone
		row.Remedy = Remedy{Action: "Press p to connect its provider or pick another model."}
		return row
	}
	row.Line = picked + " is not downloaded"
	row.Detail = "Setup leaves a model you picked to you, so it will not fetch this one."
	row.Fix = FixNone
	row.Remedy = Remedy{
		Action: "Press p and choose it again to download it, or pick a downloaded model.",
	}
	return row
}

// listedCloudModels lists one provider's models on the Lemonade GAIA talks to.
// A var so tests can answer without a server.
var listedCloudModels = func(ctx context.Context, provider string) ([]lemonade.Model, error) {
	return lemonade.New("").Models(ctx, provider)
}

// checkCloudModel confirms the Lemonade GAIA talks to can serve the chosen
// cloud model. Provider settings live in each server, so a provider connected on
// another one — the system server, before setup installed GAIA's own — is unknown
// here, and the first turn would fail.
func checkCloudModel(ctx context.Context, chosen string, row Row) (Row, bool) {
	if lemonade.IsHybridID(chosen) {
		return checkHybridModels(ctx, row)
	}
	provider, _, _ := strings.Cut(chosen, ".")
	listed, err := cloudModelListed(ctx, provider, chosen)
	var (
		replayed  bool
		replayErr error
	)
	if err == nil && !listed {
		// Lemonade forgets a pasted key when it restarts and discovers nothing
		// until it has one again, so give back the kept key before calling the
		// provider disconnected.
		replayed, replayErr = replayKeptKey(ctx, provider)
		if replayed {
			listed, err = cloudModelListed(ctx, provider, chosen)
		}
	}
	if err != nil {
		row.State = StateUnknown
		row.Disposition = status.DispositionNotify
		row.Line = "could not confirm " + chosen + " is available"
		row.Detail = err.Error()
		row.Raw = err.Error()
		return row, false
	}
	if listed {
		return row, true
	}
	row.State = StateFailed
	row.Disposition = status.DispositionHalt
	row.Line = chosen + " is not available on GAIA's model server"
	row.Detail = lemonade.Label(provider) + " is not connected on the server GAIA uses, so it cannot answer."
	row.Fix = FixNone
	row.Remedy = Remedy{
		Action: "Press p, choose " + lemonade.Label(provider) + ", and connect it.",
	}
	if replayed {
		row.Detail = lemonade.Label(provider) + " is connected, but it does not offer " + chosen + "."
		row.Remedy.Action = "Press p, choose " + lemonade.Label(provider) + ", and pick a model it lists."
	}
	if replayErr != nil {
		row.Raw = "Could not give Lemonade back the kept " + lemonade.Label(provider) +
			" key: " + replayErr.Error()
	}
	return row, false
}

// readHybridModels is hybrid's concrete models. A var so tests need no config.
var readHybridModels = lemonade.ReadHybridModels

// checkHybridModels confirms every concrete model hybrid routes to can answer;
// `hybrid` itself is never downloaded or loaded.
func checkHybridModels(ctx context.Context, row Row) (Row, bool) {
	models, err := readHybridModels()
	if err != nil {
		row.State = StateFailed
		row.Disposition = status.DispositionHalt
		row.Line = "hybrid's models can't be read"
		row.Detail = err.Error()
		row.Raw = err.Error()
		row.Fix = FixNone
		row.Remedy = Remedy{Action: "Fix the hybrid_* keys in GAIA's config.json, then press r to check again."}
		return row, false
	}
	for _, r := range models.Roles() {
		var (
			got Row
			ok  bool
		)
		if isCloudChatID(r.Model) {
			got, ok = checkCloudModel(ctx, r.Model, row)
		} else {
			got = checkLocalModelDownloaded(ctx, "", r.Model, row)
			ok = got.State == StateOK
		}
		if ok {
			continue
		}
		got.Line = "hybrid's " + r.Role + " model: " + got.Line
		if got.State == StateFailed {
			got.Remedy.Action = strings.TrimSpace(got.Remedy.Action + " Or choose another " + r.Role +
				" model with `gaia config set " + r.Key + " <id>` — `gaia gateway models` lists the gateway's.")
			got.Remedy.Command = "gaia config set " + r.Key + " <id>"
		}
		return got, false
	}
	return row, true
}

func cloudModelListed(ctx context.Context, provider, chosen string) (bool, error) {
	models, err := listedCloudModels(ctx, provider)
	if err != nil {
		return false, err
	}
	for _, m := range models {
		if lemonade.SameCloudModel(m.ID, chosen) {
			return true, nil
		}
	}
	return false, nil
}

// replayKeptKey asks the daemon to hand Lemonade the key the provider panel
// kept in the OS credential store — only Python can read that store. It
// reports whether Lemonade is now authenticated. Starting the daemon is
// warranted: the user chose this provider, and without the key it cannot
// answer. A var so tests need no daemon.
var replayKeptKey = func(ctx context.Context, provider string) (bool, error) {
	raw, err := daemon.CallContext(ctx, http.MethodPost,
		"/daemon/v1/providers/"+url.PathEscape(provider)+"/authenticate", nil, true,
		"restore the "+provider+" key", "Press p and paste the key again")
	if err != nil {
		return false, err
	}
	var body struct {
		Authenticated bool `json:"authenticated"`
	}
	if err := json.Unmarshal(raw, &body); err != nil {
		return false, fmt.Errorf("the daemon's answer could not be read: %w", err)
	}
	return body.Authenticated, nil
}

// localChatModel is the local chat model to load when the user picked one other
// than the profile default; empty otherwise.
func (l localRunner) localChatModel() string {
	return l.pickedLocalModel()
}

// verifySkipsChatModel reports that the check has no local chat model to load:
// chat runs on Claude or in the cloud. A picked local model is still loaded.
func (l localRunner) verifySkipsChatModel() bool {
	return l.opts.ClaudeMode || isCloudChatID(l.opts.Model) || l.unconnectedCloud() != ""
}

// verifyModels answers the model row by LOADING the models, not listing them: an
// embedder llama-server cannot start is "downloaded" and still breaks document
// search and memory on the first turn. It also returns the chat line for the
// hand-off, empty when there is nothing proven to name.
func (l localRunner) verifyModels(ctx context.Context, cfg Config) (Row, string, string) {
	row, chat, chatID, _ := l.verifyModelsStatus(ctx, cfg)
	return row, chat, chatID
}

// verifyModelsStatus is verifyModels plus what setup reported about each model,
// which sizes the local option of the "where should chat run?" step.
func (l localRunner) verifyModelsStatus(ctx context.Context, _ Config) (Row, string, string, gaiainit.Status) {
	if l.opts.Native {
		row, chat, chatID := l.verifyNativeModel(ctx)
		return row, chat, chatID, gaiainit.Status{}
	}
	if provider := l.unconnectedCloud(); provider != "" {
		return connectProviderRow(provider), "", "", gaiainit.Status{}
	}
	return l.verifyModelsWith(ctx)
}

// nativeDefaultModel is the model gaiacpp runs when neither the launch nor
// GAIA's config names one.
const nativeDefaultModel = lemonade.DefaultChatModel

// nativeStartModel is the local model gaiacpp is started on when the launch
// names none: GAIA's local chat model (setup saves a small PC's pick), else
// Gemma. The client factory passes the same model.
func nativeStartModel() string {
	if m := lemonade.LocalChatModel(); m != "" {
		return m
	}
	return nativeDefaultModel
}

// verifyNativeModel answers the model row for gaiacpp from the model server
// alone: the chat model it will be started on is one the server can run.
// Nothing is loaded here; the agent loads its model on the first message.
func (l localRunner) verifyNativeModel(ctx context.Context) (Row, string, string) {
	row := Row{Key: KeyModel}
	if provider := l.unconnectedCloud(); provider != "" {
		row = connectProviderRow(provider)
		row.Detail = "Paste your " + lemonade.Label(provider) + " key and pick a model."
		return row, "", ""
	}
	if isCloudChatID(l.opts.Model) {
		checked, ok := checkCloudModel(ctx, l.opts.Model, row)
		if !ok {
			return checked, "", ""
		}
		checked.State = StateOK
		checked.Line = "chat uses " + l.opts.Model
		return checked, l.opts.Model + " (in the cloud)", ""
	}
	model, picked := l.opts.Model, true
	if model == "" {
		model, picked = nativeStartModel(), false
	}
	row = checkLocalModelDownloaded(ctx, "", model, row)
	if row.State == StateFailed && strings.Contains(model, ".") {
		served, err := lemonade.New("").LoopbackChatModel(ctx, model)
		if err != nil {
			row.Raw = "could not check a local model endpoint: " + err.Error()
		} else if served {
			return Row{Key: KeyModel, State: StateOK, Line: "chat uses " + model}, model + " (local endpoint)", ""
		}
	}
	switch {
	case row.State == StateOK:
		return row, model + " (on this machine)", model
	case row.State == StateFailed && !picked:
		row.Detail = "It is the model GAIA starts on when none is chosen."
		row.Remedy = Remedy{Action: "Press p and choose where chat runs: a model on this PC, or a cloud provider."}
	}
	return row, "", ""
}

func (l localRunner) verifyModelsWith(ctx context.Context) (Row, string, string, gaiainit.Status) {
	row, chat, chatID, st := l.verifyModelsRow(ctx)
	if st.Ready && st.NoAgentBuild {
		row = noAgentBuildRow(row, st)
	}
	return row, chat, chatID, st
}

// noAgentBuildRow keeps a ready model row from reading as a clean pass when
// there is no GAIA agent build for this PC: setup cannot help, so it notifies.
func noAgentBuildRow(row Row, st gaiainit.Status) Row {
	row.State = StateUnknown
	row.Disposition = status.DispositionNotify
	row.Line = "no GAIA agent build for this PC yet"
	row.Detail = strings.Join(st.Warnings, "\n")
	if row.Detail == "" {
		row.Detail = "There is no GAIA agent build for this PC yet, so chat isn't available here."
	}
	row.Fix = FixNone
	return row
}

func (l localRunner) verifyModelsRow(ctx context.Context) (Row, string, string, gaiainit.Status) {
	row := Row{Key: KeyModel}

	if !l.verifySkipsChatModel() {
		// The check loads the chat model, and Lemonade 404s a twin it has never seen.
		model := l.localChatModel()
		if model == "" {
			model = lemonade.LocalChatModel()
		}
		// Never in place of the check's own answer: with Lemonade down, that is the error to show.
		if err := ensureTextTwin(ctx, "", model); err != nil {
			control.Logf("preflight: %v", err)
		}
	}

	st, err := gaiainit.Verify(ctx, l.verifySkipsChatModel(), l.localChatModel())
	switch {
	case errors.Is(err, gaiainit.ErrUnanswered):
		// The question was never answered — an installed gaia older than
		// `--check --load` exits 2 for "unrecognized arguments". Reading that as
		// "not set up" ran a full multi-minute `gaia init` on every single launch.
		// Unknown is what this package already has for exactly that.
		row.State = StateUnknown
		row.Disposition = status.DispositionNotify
		row.Line = "could not be checked"
		row.Detail = err.Error()
		if errors.Is(err, gaiainit.ErrNoCLI) {
			row.Remedy = Remedy{
				Action:     "Install the GAIA CLI first; setup can run after it is on PATH.",
				Command:    gaiainit.InstallCommand,
				PowerShell: gaiainit.InstallPowerShellCommand,
				Where:      installDocs,
			}
		} else {
			row.Remedy = Remedy{
				Action:  "Run setup yourself if anything below behaves oddly.",
				Command: gaiainit.RunCommand(l.skipChatModel()),
				Where:   installDocs,
			}
		}
		row.Raw = err.Error()
		return row, "", "", st

	case err != nil:
		// Verify only ever wraps ErrUnanswered today; anything else reaching
		// here is a bug, and must not read as a clean machine.
		row.State = StateUnknown
		row.Disposition = status.DispositionHalt
		row.Line = "could not be checked"
		row.Detail = err.Error()
		row.Raw = err.Error()
		return row, "", "", st

	case st.Ready:
		row.State = StateOK
		row.Raw = strings.Join(modelSummaries(st), "\n")
		switch {
		case l.opts.ClaudeMode:
			row.Line = "embedder loads — chat runs on Claude"
			return row, "Claude", "", st
		case isCloudChatID(l.opts.Model):
			if missing, ok := checkCloudModel(ctx, l.opts.Model, row); !ok {
				return missing, "", "", st
			}
			row.Line = "embedder loads — chat uses " + l.opts.Model
			return row, l.opts.Model + " (in the cloud)", "", st
		}
		chat, ok := st.Chat()
		if !ok {
			row.Line = "loads"
			return row, "", "", st
		}
		row.Line = chat.ID + sizeSuffix(chat.SizeGB) + " and the embedder load"
		return row, describeChat(chat), chat.ID, st
	}

	switch st.Stage {
	case gaiainit.StageLoad:
		return l.loadFailedRow(st), "", "", st
	case gaiainit.StageServer:
		// Installed and not answering is a fault, not a step still to do.
		row.State = StateFailed
		row.Disposition = status.DispositionHalt
		row.Detail = strings.Join(st.Reasons, "\n")
		row.Raw = row.Detail
		if st.ModelListUnread {
			row.Line = "model server's model list can't be read"
			row.Remedy = Remedy{
				Action: "The model server answers, but not with a list of models. Check that GAIA " +
					"points at Lemonade Server, then press r to check again.",
				Where: installDocs,
			}
			return row, "", "", st
		}
		row.Line = "model server not answering"
		row.Fix = FixRunSetup
		row.Remedy = Remedy{
			Action:  "Press f and setup starts it again, then checks the models.",
			Command: gaiainit.RunCommand(l.skipChatModel()),
			Where:   installDocs,
		}
		return row, "", "", st
	}

	// Setup leaves a picked model alone, so a missing one is not a setup step.
	if l.pickedLocalModel() != "" {
		if picked := l.checkPickedModel(ctx, row); picked.State != StateOK {
			return picked, "", "", st
		}
	}

	if st.AgentOnly() {
		return l.agentMissingRow(st), "", "", st
	}

	// Not downloaded yet: the normal state of a first run.
	row.State = StateFailed
	row.FirstRun = true
	row.Disposition = status.DispositionHalt
	row.Line = "not downloaded yet"
	// Only what the server lacks: a model it already has is never offered again.
	missing := st.Missing()
	if len(missing) > 0 && len(missing) < len(st.Models) {
		var ids []string
		for _, m := range missing {
			ids = append(ids, m.ID)
		}
		row.Line = strings.Join(ids, ", ") + " not downloaded yet"
	}
	row.Step = l.downloadStep(missing)
	row.Detail = "Downloaded once, then reused by every GAIA session."
	remedy := "Setup downloads what is missing and starts the local server."
	if base, active, err := lemonade.SavedExternal(); active && err == nil {
		row.Detail = "Setup downloads what is missing onto your Lemonade Server at " + base +
			"; models it already has are not downloaded again."
		remedy = "Setup downloads what is missing."
	}
	if l.skipChatModel() {
		row.Line = "embedding models not downloaded"
		row.Detail = "Chat uses your selected remote provider. Setup downloads local embedding models for document search and memory."
		if picked := l.pickedLocalModel(); picked != "" {
			row.Detail = "Chat uses " + picked + ", which you picked. Setup downloads only the local embedding models for document search and memory."
		}
	}
	row.Fix = FixRunSetup
	row.Remedy = Remedy{
		Action:  remedy,
		Command: gaiainit.RunCommand(l.skipChatModel()),
		Where:   installDocs,
	}
	row.Raw = strings.Join(st.Reasons, "\n")
	return row, "", "", st
}

// agentMissingRow is a first run whose models are all on the server already:
// setup installs only the GAIA agent, so offering a model download would lie.
func (l localRunner) agentMissingRow(st gaiainit.Status) Row {
	return Row{
		Key:         KeyModel,
		State:       StateFailed,
		FirstRun:    true,
		Disposition: status.DispositionHalt,
		Line:        "models downloaded — the GAIA agent needs installing",
		Step:        "install the GAIA agent",
		Detail:      agentMissingDetail(st),
		Fix:         FixRunSetup,
		Remedy: Remedy{
			Action:  "Setup installs the GAIA agent.",
			Command: gaiainit.RunCommand(l.skipChatModel()),
			Where:   installDocs,
		},
		Raw: strings.Join(st.Reasons, "\n"),
	}
}

// markUntrustedPathAgent keeps the agent row from ticking a copy on PATH that
// setup is about to replace: `gaia init --check` trusts only a copy GAIA
// installed or verified, so a pip-installed one there doesn't count.
func (l localRunner) markUntrustedPathAgent(rep *Report, cfg Config, model *Row) {
	found := catalog.Find(l.opts.Binary, cfg.AgentID)
	if !found.Found() || !found.OnPATH {
		return
	}
	for i := range rep.Rows {
		row := &rep.Rows[i]
		if row.Key != KeyBinary || row.State != StateOK {
			continue
		}
		row.State = StateUnknown
		row.Disposition = status.DispositionNotify
		row.Line = "found on PATH, not installed by GAIA"
		row.Detail = found.Path + " is on your PATH, but GAIA didn't install it and " +
			"can't check it, so setup installs GAIA's own copy."
		model.Detail = "The copy on your PATH (" + found.Path + ") wasn't installed by " +
			"GAIA, so it doesn't count.\n" + model.Detail
		return
	}
}

// agentMissingDetail says setup only installs the agent, and keeps any other
// reason the check gave, such as a skipped chat model, in view.
func agentMissingDetail(st gaiainit.Status) string {
	detail := "Your models are already on the model server. Setup installs the GAIA agent and downloads no models."
	if others := st.OtherReasons(); len(others) > 0 {
		detail += "\nAlso: " + strings.Join(others, "\nAlso: ")
	}
	return detail
}

// loadFailedRow is a model that is downloaded and will not load — a real
// failure, which running setup again cannot fix.
func (l localRunner) loadFailedRow(st gaiainit.Status) Row {
	row := Row{Key: KeyModel, State: StateFailed, Disposition: status.DispositionHalt}
	var failed []gaiainit.Model
	chatFailed := false
	for _, m := range st.Models {
		if !m.Loaded {
			failed = append(failed, m)
			chatFailed = chatFailed || m.Role == "chat"
		}
	}
	if len(failed) == 0 {
		// A load-stage answer that names no failed model contradicts itself.
		failed = []gaiainit.Model{{ID: "a model", Error: strings.Join(st.Reasons, "; ")}}
		chatFailed = true
	}
	row.Line = failed[0].ID + " will not load"
	why := "the model server could not start it"
	switch failed[0].Kind {
	case "memory":
		row.Line = failed[0].ID + " needs more free memory"
		why = "this PC didn't have enough free memory to load it"
	case "stuck":
		row.Line = failed[0].ID + " got no answer from the model server"
		why = "the model server didn't answer while loading it"
	case "answer":
		row.Line = failed[0].ID + " answered with nothing usable"
		why = "it loaded but returned nothing usable"
	case "window":
		row.Line = failed[0].ID + " loaded with too small a context window"
		why = "it loaded with a smaller context window than GAIA needs"
	}
	if chatFailed {
		row.Detail = "It is downloaded, but " + why + ", so GAIA cannot answer."
	} else {
		// Chat still works, so the launch may go ahead — but never quietly.
		row.Optional = true
		row.Detail = "It is downloaded, but " + why + ", so document search and memory " +
			"will not work. Chat still does."
	}
	if failed[0].Kind == "memory" {
		// The file is fine: freeing memory is the fix, not a restart or a download.
		row.Remedy = Remedy{Action: "Close some apps to free memory, then press r to check again."}
	} else if readEmbeddedLemonade() != nil {
		row.Remedy = Remedy{
			Action: "Restart GAIA's model server, then press r — it starts again with current settings. " +
				"If it still fails, attach the output of `gaia diagnostics` to a bug report.",
			Command: "gaia daemon restart",
			Where:   "https://github.com/amd/gaia/issues",
		}
	} else {
		row.Remedy = lemonadeRestartRemedy()
	}
	var raw []string
	for _, m := range failed {
		raw = append(raw, m.ID+": "+m.Error)
	}
	row.Raw = strings.Join(raw, "\n")
	return row
}

// downloadStep is the model row's first-run step, sized from what Verify
// reported when the server could say, otherwise from the profile.
func (l localRunner) downloadStep(models []gaiainit.Model) string {
	switch size := downloadSize(models); {
	case l.unconnectedCloud() != "":
		return connectStep(l.unconnectedCloud())
	case l.asksWhereChatRuns():
		return "download what your choice needs"
	case size != "":
		return fmt.Sprintf("choose and download the models (%s)", size)
	case l.skipChatModel():
		return embeddingStep
	}
	return "choose and download the models (" + gaiainit.ProfileSize + ")"
}

// embeddingStep is the model step when chat does not run on a local model.
const embeddingStep = "download the embedding model (under 1 GB)"

// downloadSize is what models add up to, or "" when any size is unreported.
func downloadSize(models []gaiainit.Model) string {
	var total float64
	for _, m := range models {
		if m.SizeGB == nil {
			return ""
		}
		total += *m.SizeGB
	}
	if len(models) == 0 {
		return ""
	}
	return textutil.FormatGB(total)
}

// describeChat names a local chat model for the hand-off line.
func describeChat(m gaiainit.Model) string {
	if m.SizeGB == nil {
		return m.ID + " (on this machine)"
	}
	return fmt.Sprintf("%s (%s, on this machine)", m.ID, textutil.FormatGB(*m.SizeGB))
}

func sizeSuffix(gb *float64) string {
	if gb == nil {
		return ""
	}
	return " (" + textutil.FormatGB(*gb) + ")"
}

func modelSummaries(st gaiainit.Status) []string {
	var out []string
	for _, m := range st.Models {
		out = append(out, fmt.Sprintf("%s (%s)%s: loaded", m.ID, m.Role, sizeSuffix(m.SizeGB)))
	}
	return out
}

const installDocs = "https://amd-gaia.ai/docs/guides/install"

// --- fixes ------------------------------------------------------------------

// maxSetupLog bounds the setup transcript kept for `d details`.
const maxSetupLog = 200

// installCLI and canInstallCLI add the `gaia` CLI when setup finds none. Vars
// so tests need no network.
var (
	installCLI    = update.InstallCLI
	canInstallCLI = update.CanInstallCLI
)

// lastLines splits out into lines and keeps the last n non-empty ones.
func lastLines(out string, n int) []string {
	var lines []string
	for _, line := range strings.Split(strings.ReplaceAll(out, "\r", "\n"), "\n") {
		if line = strings.TrimSpace(line); line != "" {
			lines = append(lines, line)
		}
	}
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	return lines
}

// lemonadeNotInstalled is the first-run test: no Lemonade on this machine at
// all, neither a system install nor GAIA's own. A var so tests need no machine.
var lemonadeNotInstalled = func() bool {
	return !resolveLemonade().Found && !lemonade.EmbeddedInstalled() && readEmbeddedLemonade() == nil
}

func (l localRunner) Fix(ctx context.Context, _ Config, kind FixKind, onProgress func(Progress)) FixResult {
	switch kind {
	case FixUseRunningLemonade:
		return l.useRunningLemonade(ctx)
	case FixUseGAIALemonade:
		return l.useGAIALemonade()
	}
	if !runsSetup(kind) {
		return FixResult{Err: errNoFix}
	}

	// Step 1 stops after the server, so a provider can be picked before step 2
	// picks models. Decided by the row, not by what is on disk: a step 1 that
	// failed after installing Lemonade must not turn its retry into step 2.
	start := func() (<-chan gaiainit.Event, context.CancelFunc, error) {
		return gaiainit.Start(l.skipChatModel())
	}
	command := gaiainit.RunCommand(l.skipChatModel())
	if kind == FixInstallServer {
		start, command = gaiainit.StartServerOnly, gaiainit.ServerOnlyCommand()
		// Setup saves "GAIA's own" itself, once that server runs.
		if choice, err := lemonade.ReadChoice(); err == nil && awaitsGAIALemonade(choice) {
			start, command = gaiainit.StartGAIAServerOnly, gaiainit.GAIAServerOnlyCommand()
		}
	}

	ch, cancel, err := start()
	var log []string
	if errors.Is(err, gaiainit.ErrNoCLI) && canInstallCLI() {
		// A .pkg, .deb or .rpm install carries no CLI, so add this release's.
		if onProgress != nil {
			onProgress(Progress{Row: KeyLemonade, Text: "Installing GAIA's Python part, about 2 minutes", Percent: -1})
		}
		var out bytes.Buffer
		installErr := installCLI(ctx, &out)
		log = lastLines(out.String(), maxSetupLog)
		if installErr != nil {
			return FixResult{Err: installErr, Log: log, Diagnosis: Diagnosis{
				Cause:   fmt.Sprintf("GAIA could not install its Python part: %v.", installErr),
				Remedy:  "Press d for what the installer said. Or install GAIA with the command below, then open a new terminal and start GAIA again.",
				Command: gaiainit.InstallCommand,
				Where:   installDocs,
			}}
		}
		ch, cancel, err = start()
	}
	if errors.Is(err, gaiainit.ErrNoCLI) {
		return FixResult{Err: err, Log: log, Diagnosis: Diagnosis{
			Cause:      "The GAIA CLI isn't installed, and setup needs it.",
			Remedy:     "Install GAIA with the command below, then open a new terminal and start GAIA again.",
			Command:    gaiainit.InstallCommand,
			PowerShell: gaiainit.InstallPowerShellCommand,
			Where:      installDocs,
		}}
	}
	if err != nil {
		return FixResult{Err: err, Diagnosis: Diagnosis{
			Cause:   err.Error(),
			Remedy:  "Run setup in a terminal instead, then press r to re-check.",
			Command: command,
			Where:   installDocs,
		}}
	}
	defer cancel()

	var (
		current = Progress{Row: KeyLemonade, Text: "Starting setup", Percent: -1}
		failure string
	)
	stopped := func(cause string) string {
		if failure != "" {
			cause += " " + failure
		}
		return cause
	}
	for {
		select {
		case <-ctx.Done():
			// cancel() runs on the way out, so the child dies with the screen.
			return FixResult{Err: ctx.Err(), Final: current.Text, Log: log, Diagnosis: Diagnosis{
				Cause:   "Setup was cancelled, or ran past the time limit.",
				Remedy:  "Run it in a terminal instead, then press r to re-check.",
				Command: command,
				Where:   installDocs,
			}}
		case evt, ok := <-ch:
			if !ok {
				return FixResult{Err: errFixFailed, Final: current.Text, Log: log, Diagnosis: Diagnosis{
					Cause:   stopped("Setup ended without saying whether it worked."),
					Remedy:  "Press r to re-check whether the models landed, then retry.",
					Command: command,
					Where:   installDocs,
				}}
			}
			if !evt.Done {
				log = append(log, evt.Line)
				if len(log) > maxSetupLog {
					log = log[len(log)-maxSetupLog:]
				}
				if next, changed := advance(current, evt.Line, &failure); changed {
					current = next
					if onProgress != nil {
						onProgress(current)
					}
				}
				continue
			}
			if evt.Err != nil {
				return FixResult{Err: evt.Err, Final: current.Text, Log: log, Diagnosis: Diagnosis{
					Cause: stopped(fmt.Sprintf("Setup stopped while %s (%v).",
						lowerFirst(current.Text), evt.Err)),
					Remedy:  "Press d for the setup log, fix what it names, then retry.",
					Command: command,
					Where:   installDocs,
				}}
			}
			return FixResult{Note: "Setup complete.", Final: current.Text, Log: log}
		}
	}
}

// advance folds one line of `gaia init` output into the progress shown to the
// user. Lines that mean nothing to a person — Python log records above all —
// change nothing; they are kept for the details view only.
func advance(cur Progress, line string, failure *string) (Progress, bool) {
	p, ok := gaiainit.Describe(line)
	if !ok {
		return cur, false
	}
	if p.Failed {
		*failure = p.Text
		return cur, false
	}
	if p.Percent >= 0 {
		if p.Percent == cur.Percent {
			return cur, false
		}
		cur.Percent = p.Percent
		return cur, true
	}
	cur.Text, cur.Percent = p.Text, -1
	if p.Phase == gaiainit.PhaseServer {
		cur.Row = KeyLemonade
	} else if p.Phase != gaiainit.PhaseNone {
		cur.Row = KeyModel
	}
	return cur, true
}
