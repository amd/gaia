package ui

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/filelock"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/sessionstore"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/components"
	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/root"
	"github.com/amd/gaia/tui/internal/ui/theme"
	"github.com/amd/gaia/tui/internal/update"
)

// prepareTerminal does everything that has to TALK to the terminal before
// Bubble Tea takes over stdin. Every full-screen launch path calls it.
func prepareTerminal() {
	// First: it caches the light/dark answer that PrimeRenderer then reads, so
	// the markdown style and the palette can never disagree, and a
	// GAIA_TUI_THEME override reaches both.
	theme.Init()
	if err := components.PrimeRenderer(); err != nil {
		fmt.Fprintf(os.Stderr,
			"%v — replies will be shown as plain text. Report this with `gaia diagnostics`.\n", err)
	}
}

// RunFlagship launches the TUI: splash, readiness gate, then chat with the
// flagship agent. GAIA ships one agent, so this is the whole product — there is
// nothing to browse and nothing to pick.
//
// If mockAgent is non-empty, agent binary paths are overridden with it for
// testing. A non-nil ctrl starts the loopback control API against this very
// program. fullAccess starts the agent with confirmation prompts off.
// useClaude/claudeModel run it against Anthropic's Claude API instead of the
// local Lemonade backend. A non-nil trace records every agent event to a JSONL
// file; the caller owns it and closes it after this returns. agentChoice names
// the agent program to run (see catalog.SelectFlagshipAgent); empty picks one.
// Resume is --resume: Pick opens the session list at launch, ID reopens one
// session directly (a full id or a unique prefix). Zero starts a new session.
type Resume struct {
	Pick bool
	ID   string
}

// AgentChoice is the agent program a launch asked for. Pin names what fixed it
// for this session (a flag or a variable); empty when the saved choice or the
// catalog decided, which /agent may then change.
type AgentChoice struct {
	Program string
	Pin     string
}

// Only an explicit launch request may search for a build in the working tree.
func (choice AgentChoice) lookup() string {
	if choice.Pin == "" && choice.Program == catalog.NativeAgentBinary {
		return ""
	}
	return choice.Program
}

// started is process start, captured by the CLI entry point: the first
// chat's ready line counts the gate and agent spawn from it.
func RunFlagship(dev bool, mockAgent string, agentChoice AgentChoice, ctrl *control.Options, fullAccess, fullAccessSaved bool, useClaude bool, claudeModel string, trace *event.TraceWriter, resume Resume, started time.Time) error {
	cat, agentNotice, err := loadCatalog(mockAgent, agentChoice.lookup(), catalog.FlagshipID)
	if why, detail, ok := savedNativeBroken(agentChoice, err); ok {
		cat, agentNotice, err = recoverSavedAgent(why, detail, err, dev, ctrl)
		if errors.Is(err, errLeftRecovery) {
			return nil
		}
	}
	if err != nil {
		return err
	}
	agent := cat.Get(catalog.FlagshipID)
	if agent == nil {
		return fmt.Errorf("the catalog has no %q entry, so there is nothing to launch. "+
			"Report this with GAIA diagnostics", catalog.FlagshipID)
	}
	fullAccess, notice, err := launchFullAccess(*agent, fullAccess, fullAccessSaved)
	if err != nil {
		return err
	}
	// Resolved before the screen opens, so a bad id fails as a command-line error.
	resumed, err := resumeTarget(*agent, resume)
	if err != nil {
		return err
	}
	// Closing the TUI unloads GAIA's models unless another GAIA client is still
	// using them. Released after run() has closed the agent.
	if !useClaude && lemonade.GAIARunsLemonade() {
		hold := lemonade.HoldForApp("tui")
		defer func() {
			if err := hold.Release(releaseWait); err != nil {
				fmt.Fprintf(os.Stderr, "%v\n", err)
			}
		}()
	}
	if err := update.Settle(); err != nil {
		fmt.Fprintf(os.Stderr, "%v\n", err)
	}
	m := withLastModel(root.NewFlagshipModel(*agent, dev).
		WithCatalog(cat).
		WithAgentPin(agentChoice.Pin).
		WithFullAccess(fullAccess).
		WithFullAccessNotice(joinNotices(notice, agentNotice)).
		WithClaude(useClaude, claudeModel).
		WithLaunchTime(started).
		WithTerminalVersion(update.Current)).
		WithTrace(trace).
		WithUpdateCheck().
		WithLocalPreflight(preflight.LocalOptions{
			// The gate has to answer about the binary this launch will actually
			// spawn — with --mock that is the mock, not the name the seed carries.
			Binary: agent.BinaryPath, ClaudeMode: useClaude, Native: agent.Native,
		})
	if resumed != nil {
		m = m.WithResume(resumed.session, resumed.turns)
	}
	if resume.Pick {
		m = m.WithSessionPicker()
	}
	return run(m, dev, ctrl)
}

// loadCatalog builds the catalog for launching agentID: the mock when one was
// given, else what is installed. agentChoice names the flagship's agent
// program, so it is applied only when the flagship is what is being launched;
// the notice is what the user must be told about how it was honoured.
func loadCatalog(mockAgent, agentChoice, agentID string) (*catalog.Catalog, string, error) {
	cat := catalog.NewCatalog()
	if mockAgent != "" {
		cat.SetMockBinary(mockAgent)
		return cat, "", nil
	}
	if agentID != catalog.FlagshipID {
		cat.DiscoverBinaries()
		return cat, "", nil
	}
	return catalog.ForFlagship(agentChoice)
}

func joinNotices(notices ...string) string {
	var out []string
	for _, n := range notices {
		if n != "" {
			out = append(out, n)
		}
	}
	return strings.Join(out, "\n")
}

// RunChat launches the chat TUI directly with a subprocess agent (standalone mode).
//
// subprocess is a command line, so it is split with quoting honoured — a binary
// path containing a space must be quoted, not silently torn in two.
func RunChat(subprocess string, query string, dev bool, ctrl *control.Options, trace *event.TraceWriter) error {
	argv, err := client.SplitCommandLine(subprocess)
	if err != nil {
		return fmt.Errorf("invalid --subprocess command: %w", err)
	}
	// Checked before the alt screen opens: otherwise the chat says "connected"
	// and the exec failure only surfaces when the user sends their first message.
	bin, err := catalog.ResolveExecutable(argv[0], agentNameFromPath(argv[0]))
	if err != nil {
		return fmt.Errorf("cannot start --subprocess %q: %w", argv[0], err)
	}

	c := client.NewSubprocessClient(bin, argv[1:], dev)
	if catalog.IsNativeAgentBinary(bin) {
		if !hasArg(argv[1:], catalog.NativeStdioFlag) {
			return fmt.Errorf("--subprocess %q starts gaiacpp without %s, so it would open its own "+
				"interactive session instead of talking to the terminal UI. Add %s to the command",
				subprocess, catalog.NativeStdioFlag, catalog.NativeStdioFlag)
		}
		c = client.NewNativeSubprocessClient(bin, argv[1:], dev)
	}
	c = c.WithTrace(trace).WithLogf(control.DevLogf)
	defer func() {
		if err := closeSession(c, os.Stderr, slowCloseNotice); err != nil {
			fmt.Fprintf(os.Stderr, "%v\n", err)
		}
	}()

	return run(chat.NewChatModel(c, agentNameFromPath(argv[0]), query), dev, ctrl)
}

// slowCloseNotice is how long quit runs before it says what it is waiting on.
const slowCloseNotice = time.Second

// releaseWait bounds the exit-time release of GAIA's Lemonade Server.
const releaseWait = 5 * time.Second

// savingMemoriesNotice explains a quit that lingers: the agent saves the last
// turns' memories before it exits, bounded by the client's exit grace.
const savingMemoriesNotice = "Saving memories before exit…"

// closeSession closes what the session opened, printing savingMemoriesNotice
// to w if that takes longer than after, so a slow quit never looks hung.
func closeSession(c io.Closer, w io.Writer, after time.Duration) error {
	done := make(chan error, 1)
	go func() { done <- c.Close() }()
	select {
	case err := <-done:
		return err
	case <-time.After(after):
		fmt.Fprintln(w, savingMemoriesNotice)
	}
	return <-done
}

// DECSET/DECRST 1007, alternate scroll mode.
const (
	altScrollOn  = "\x1b[?1007h"
	altScrollOff = "\x1b[?1007l"
)

// teaOptions are the terminal capabilities every GAIA TUI program asks for.
//
// The mouse is deliberately NOT among them: who owns it is a per-screen
// decision, not a program-wide one, and it lives in one place —
// ui/chat/mousecapture.go. The chat model arms Cell-Motion tracking from its
// own Init and releases it again for SELECT MODE (Ctrl+T); the splash and the
// readiness gate never ask for the mouse at all. Setting a program-level mouse
// option here would fight that reconciliation on every frame.
func teaOptions() []tea.ProgramOption {
	return []tea.ProgramOption{
		tea.WithAltScreen(),
	}
}

// run boots the Bubble Tea program, optionally wrapping it with the control
// recorder so the live session can be driven over HTTP.
func run(model tea.Model, dev bool, ctrl *control.Options) error {
	prepareTerminal()

	// Alternate scroll mode: with the mouse left to the terminal (so drag-select
	// works), the terminal sends each wheel tick as ↑/↓, which scroll the
	// transcript. Reset on the way out so the shell gets its wheel back.
	fmt.Fprint(os.Stdout, altScrollOn)
	defer fmt.Fprint(os.Stdout, altScrollOff)

	// The agent is a child process, and on Windows nothing reaps it when this
	// one exits — so whatever the session opened is closed here, after the
	// event loop has stopped, rather than left to the OS.
	if closer, ok := model.(io.Closer); ok {
		defer func() {
			if err := closeSession(closer, os.Stderr, slowCloseNotice); err != nil {
				fmt.Fprintf(os.Stderr, "%v\n", err)
			}
		}()
	}

	// After the Closer check above, which has to see the real model.
	model = repaintOnResize{inner: model}

	// Swept whether or not this run publishes one of its own: a session started
	// WITHOUT --control used to leave a dead predecessor's file in place.
	if removed, err := control.ClearStale(daemon.PIDAlive); err != nil {
		fmt.Fprintf(os.Stderr, "%v\n", err)
	} else if removed && dev {
		control.DevLogf("removed a stale control discovery file")
	}

	if ctrl == nil {
		p := tea.NewProgram(model, teaOptions()...)
		// Bubble Tea quits on SIGINT/SIGTERM but not SIGHUP, so closing the
		// terminal window skipped the Close above and orphaned the agent.
		hup := make(chan os.Signal, 1)
		signal.Notify(hup, syscall.SIGHUP)
		defer func() {
			signal.Stop(hup)
			close(hup)
		}()
		go func() {
			if _, ok := <-hup; ok {
				p.Quit()
			}
		}()
		final, err := p.Run()
		if err != nil {
			return fmt.Errorf("TUI error: %w", err)
		}
		beforeExit(final)
		return nil
	}

	// One dev switch for both halves: --dev on the TUI implies control
	// logging, and the server must not end up quieter than the recorder.
	opts := *ctrl
	opts.Debug = opts.Debug || dev
	state := control.NewState(control.Debugf(opts.Debug))
	p := tea.NewProgram(control.NewRecorder(model, state), teaOptions()...)

	srv, err := control.Start(p, state, opts)
	if err != nil {
		return err
	}
	defer func() {
		if stopErr := srv.Stop(); stopErr != nil {
			fmt.Fprintf(os.Stderr, "%v\n", stopErr)
		}
	}()

	// A deferred Stop covers a normal exit only; a signalled one has to remove
	// the discovery file too, or it keeps advertising a pid, a port and a token.
	sigs := make(chan os.Signal, 1)
	signal.Notify(sigs, syscall.SIGINT, syscall.SIGTERM, syscall.SIGHUP)
	defer func() {
		signal.Stop(sigs)
		close(sigs)
	}()
	go func() {
		srv.WatchTermination(sigs, p.Quit)
		// Default disposition restored after the first one, so a second ctrl+c
		// still kills a quit that is wedged.
		signal.Stop(sigs)
	}()

	fmt.Fprintf(os.Stderr, "control API listening on %s:%d — token in %s\n",
		control.Host, srv.Port(), srv.DiscoveryPath())

	// Bracket Run: tea.Program.Send silently discards messages outside it, so
	// the control API must refuse injection rather than report a false success.
	srv.MarkRunning()
	final, err := p.Run()
	srv.MarkStopped()
	if err != nil {
		return fmt.Errorf("TUI error: %w", err)
	}
	beforeExit(final)
	return nil
}

// exitHook is a model with work to finish once the program has stopped —
// however it stopped: a key, a closed terminal, a signal.
type exitHook interface{ BeforeExit() error }

// beforeExit runs the final model's exit work, after unwrapping the
// recorder and repaint wrappers around it.
func beforeExit(m tea.Model) {
	for m != nil {
		if h, ok := m.(exitHook); ok {
			if err := h.BeforeExit(); err != nil {
				fmt.Fprintln(os.Stderr, err)
			}
			return
		}
		u, ok := m.(interface{ Unwrap() tea.Model })
		if !ok {
			return
		}
		m = u.Unwrap()
	}
}

// RunAgent launches one catalog agent by id, over whatever transport that entry
// declares — so the daemon/SSE transport is reachable without waiting for the
// hub's install flow.
//
// With query != "" this is a genuine non-interactive one-shot: no alt screen, the
// answer on stdout, progress on stderr, and a real exit code. That is what makes
// the transport exercisable from a script, from CI, and against a live daemon.
// timeout bounds that turn; it is ignored by the interactive path, where a person
// can see what is happening and press ctrl+c.
//
// ctrl is only honoured on the interactive path (query == ""): a one-shot has no
// session for the control API to attach to, so the caller is expected to have
// already refused that combination (see cli.agentControlOptions) rather than
// pass a non-nil ctrl through here.
//
// mockAgent stands in for the agent binary, for tests. It is honoured here and
// not only on the bare launch, because `run` launches an agent too — a flag
// that overrode the binary for one entry point and not the other let a test
// spawn the real agent while believing it had substituted a stand-in.
// started is process start, for the interactive path's ready-time clock.
// Returns the process exit code.
func RunAgent(agentID, query, model string, dev bool, timeout time.Duration, ctrl *control.Options, fullAccess bool, useClaude bool, claudeModel, mockAgent string, agentChoice AgentChoice, trace *event.TraceWriter, started time.Time, session string) (int, error) {
	cat, agentNotice, err := loadCatalog(mockAgent, agentChoice.lookup(), agentID)
	if err != nil {
		return 1, err
	}

	agent := cat.Get(agentID)
	if agent == nil {
		return 1, fmt.Errorf("no agent %q in the catalog. %s", agentID, knownIDs(cat))
	}

	model = explicitModel(model, useClaude)

	if err := client.CheckFullAccessSupported(*agent, fullAccess); err != nil {
		return 1, err
	}

	// A one-shot is always bounded — that is the whole point — so an unbounded
	// or negative one is refused here rather than quietly turned into "forever".
	if query != "" && timeout <= 0 {
		return 1, fmt.Errorf(
			"--timeout must be a positive duration, got %s: a one-shot that cannot "+
				"time out is exactly the hang this bound exists to prevent. Pass a "+
				"longer bound instead, e.g. --timeout 2h", timeout)
	}

	logf := func(string, ...any) {}
	if dev {
		logf = func(format string, args ...any) {
			fmt.Fprintf(os.Stderr, "[DEBUG] "+format+"\n", args...)
		}
	}

	if query != "" {
		if agentNotice != "" {
			fmt.Fprintln(os.Stderr, agentNotice)
		}
		// Before readiness, so a session that cannot be used fails at once.
		var history, kind string
		if session != "" {
			file, line, err := oneShotSession(*agent, session)
			if err != nil {
				return 1, err
			}
			fmt.Fprintln(os.Stderr, line)
			history, kind = file, sessionstore.KindChat
		}
		if notice := syncChatModel(); notice != "" {
			fmt.Fprintln(os.Stderr, notice)
		}
		var notice string
		model, notice = oneShotModel(agent.ID, model, useClaude, preflight.ReadLastModel)
		if notice != "" {
			fmt.Fprintln(os.Stderr, notice)
		}
		logf("one-shot: agent=%s transport=%s model=%q timeout=%s",
			agent.ID, agent.Transport, orDefault(model, "the agent's default"), timeout)

		// Readiness runs BEFORE the client is built, and over EITHER transport.
		//
		// Both halves used to be wrong for a subprocess agent. It ran only for a
		// relayed agent, because every row was probed through the daemon — and
		// it ran after the client, so a machine with no gaia-agent got
		// ForAgent's bare "no runnable binary" instead of the gate's three-part
		// answer, which names where it looked and how to get the program.
		cfg := oneShotConfig(agent.ID, agent.Name, model)
		var rep preflight.Report
		if agent.Transport == catalog.TransportDaemon {
			t := preflight.NewDaemonTransport(daemon.New(daemon.Options{Logf: logf}))
			rep = ReportReadiness(context.Background(), t, cfg, os.Stderr)
		} else {
			rep = ReportLocalReadiness(context.Background(),
				preflight.LocalOptions{Binary: agent.BinaryPath, ClaudeMode: useClaude, Model: model, Native: agent.Native},
				cfg, os.Stderr)
		}
		// Every row, not just the blocker: a turn that answers nothing is
		// usually explained by a row that passed for the wrong reason.
		for _, row := range rep.Rows {
			logf("readiness %s: state=%v %s | remedy=%q",
				row.Key, row.State, row.Line, row.Remedy.Command)
		}
		if rep.Blocked() {
			return 1, nil
		}

		c, err := client.ForAgent(*agent, client.ForAgentOptions{
			Dev:   dev,
			Model: model,
			Logf:  logf,
			// A one-shot has nobody at the keyboard; only the interactive chat
			// can answer a question, so it must not claim it can.
			Interactive: false,
			FullAccess:  fullAccess,
			UseClaude:   useClaude,
			ClaudeModel: claudeModel,
			Trace:       trace,
			HistoryFile: history,
			SessionKind: kind,
		})
		if err != nil {
			return 1, err
		}
		defer c.Close()

		ctx, cancel := context.WithTimeout(context.Background(), timeout)
		defer cancel()

		// The agent leads its own process group on POSIX, so a terminal Ctrl+C
		// never reaches it: left to the default disposition, this process died
		// and the turn ran on. Trapped, it is stopped the way Esc stops it.
		sigs := make(chan os.Signal, 2)
		signal.Notify(sigs, interruptSignals...)
		defer signal.Stop(sigs)
		res := runOneShotInterruptible(ctx, c, query, os.Stdout, os.Stderr, logf,
			interruptOptions{
				sigs:        sigs,
				cancelGrace: interruptCancelGrace,
				abandonWait: interruptAbandonWait,
				release:     func() { signal.Stop(sigs) },
			})
		// Explicit, not left to the defer: a stop or an abandoned turn's cancel
		// that did not land must say so before the process exits.
		if err := c.Close(); err != nil {
			if res.Interrupted {
				fmt.Fprintf(os.Stderr, "❌ Could not stop the agent, so it may still be running: %v\n", err)
			} else {
				fmt.Fprintf(os.Stderr, "❌ %v\n", err)
			}
		}
		return res.ExitCode, nil
	}

	// Interactive goes through the same splash -> readiness -> chat router the
	// flagship launch uses, and that router builds its own client once the gate
	// passes. That is what gains an interactive --agent launch a gate: it had
	// none, and went straight to chat and reported a missing daemon as a failed
	// first message.
	m := withLastModel(root.NewFlagshipModel(*agent, dev).
		WithCatalog(cat).
		WithAgentPin(agentChoice.Pin).
		WithFullAccess(fullAccess).
		WithFullAccessNotice(agentNotice).
		WithClaude(useClaude, claudeModel).
		WithLaunchTime(started).
		WithModel(model).
		WithTerminalVersion(update.Current)).
		WithTrace(trace)
	if err := run(m, dev, ctrl); err != nil {
		return 1, err
	}
	return 0, nil
}

// oneShotSession is --session on a --query run: the transcript the turn reads
// and adds to, created when there is none. line says which of the two it is, so
// a mistyped id does not pass for the conversation the user meant. Two runs at
// once are the agent's to refuse: it holds the session's lock.
func oneShotSession(agent catalog.Agent, id string) (file, line string, err error) {
	if agent.ID != catalog.FlagshipID || agent.Transport != catalog.TransportSubprocess {
		return "", "", fmt.Errorf("--session needs the built-in GAIA agent the TUI starts itself; "+
			"%q runs over the %s transport, which keeps no sessions", agent.ID, agent.Transport)
	}
	if !sessionstore.ValidID(id) {
		return "", "", fmt.Errorf("--session %q is not a session id: use 8 to 64 characters "+
			"from 0-9 and a-f, for example the output of `openssl rand -hex 8`", id)
	}
	// An older gaiacpp would answer without the session and say nothing.
	if agent.Native {
		keeps, err := client.GaiacppKeepsSessions(agent)
		if err != nil {
			return "", "", fmt.Errorf("--session could not check the agent: %w", err)
		}
		if !keeps {
			return "", "", errors.New("--session cannot be used: " + client.NativeSessionsUnavailable)
		}
	}
	if pinned := os.Getenv(client.HistoryFileEnv); pinned != "" {
		return "", "", fmt.Errorf("--session cannot be used while %s=%s pins every launch to that "+
			"transcript. Unset %s, or drop --session", client.HistoryFileEnv, pinned, client.HistoryFileEnv)
	}
	dir, err := sessionstore.Dir()
	if err != nil {
		return "", "", err
	}
	turns, err := sessionstore.Transcript(dir, id)
	if err != nil {
		return "", "", fmt.Errorf("--session: %w", err)
	}
	file = sessionstore.HistoryPath(dir, id)
	// The model replays the .sqlite3; a turn that timed out is only there, so
	// the .jsonl of finished turns cannot say whether the session is new.
	if _, err := os.Stat(file); errors.Is(err, os.ErrNotExist) {
		return file, "session " + id + ": new", nil
	} else if err != nil {
		return "", "", fmt.Errorf("--session: cannot read session %s: %w", id, err)
	}
	return file, fmt.Sprintf("session %s: continuing, %d finished turn(s)", id, len(turns)), nil
}

// knownIDs names the agents this build can address, for a --agent that named
// none of them. Whether each one is READY is the readiness gate's answer, not
// this list's: it runs a moment later and says so per row, with a remedy.
func knownIDs(cat *catalog.Catalog) string {
	var ids []string
	for _, a := range cat.All() {
		ids = append(ids, a.ID)
	}
	known := "Known ids: " + strings.Join(ids, ", ") + "."
	if len(ids) == 0 {
		known = "The catalog is empty."
	}
	// An agent whose install record is unreadable is missing from the list
	// above; say so, or it reads as never installed.
	if warnings := cat.Warnings(); len(warnings) > 0 {
		known += " " + strings.Join(warnings, " ")
	}
	return known
}

// orDefault names what will actually be used when a flag was left unset, so a
// diagnostic line never reads "model=\"\"".
func orDefault(value, fallback string) string {
	if value == "" {
		return fallback
	}
	return value
}

func hasArg(args []string, want string) bool {
	for _, a := range args {
		if a == want {
			return true
		}
	}
	return false
}

func agentNameFromPath(path string) string {
	name := filepath.Base(path)
	return strings.TrimSuffix(name, ".exe")
}

// launchFullAccess decides whether this launch runs with full access, and what
// to tell the user when a saved preference could not be honoured.
//
// The explicit flag is refused on a transport that cannot carry it. A saved
// preference is a default, not a demand: it is set aside for this launch and
// explained, never allowed to stop the TUI opening over a flag nobody typed.
func launchFullAccess(agent catalog.Agent, fullAccess, saved bool) (bool, string, error) {
	if fullAccess && saved && !client.FullAccessSupported(agent) {
		return false, "[!] Full access is saved as your default, but " + agent.Name +
			" runs through the GAIA background service, which does not support it yet. " +
			"Confirmation prompts are ON for this session.\n" +
			"    /full-access never clears the saved setting.", nil
	}
	if err := client.CheckFullAccessSupported(agent, fullAccess); err != nil {
		return false, "", err
	}
	return fullAccess, "", nil
}

// oneShotConfig is the readiness check for a --query turn. It carries the model
// the turn runs on, so a cloud model is checked rather than the local default.
func oneShotConfig(agentID, name, model string) preflight.Config {
	cfg := preflight.ConfigFor(agentID, name)
	// Only the flagship takes a per-turn model.
	if agentID == catalog.FlagshipID {
		cfg.Model = model
	}
	return cfg
}

// oneShotModel is the model a --query run uses: an explicit --model, else the
// flagship's remembered Lemonade model, so a one-shot answers on the provider
// the chat runs on instead of loading (or downloading) a local default.
func oneShotModel(agentID, model string, useClaude bool, read func() (preflight.LastModel, error)) (string, string) {
	if model != "" || useClaude || agentID != catalog.FlagshipID {
		return model, ""
	}
	saved, err := read()
	if err != nil {
		return "", "[!] Your last model was not restored: " + err.Error() + "."
	}
	if !saved.Set() {
		return "", ""
	}
	if client.IsClaudeModelID(saved.Model) {
		return "", "[!] Your last model, " + saved.Model + ", runs on Claude; add " +
			"--use-claude --claude-model " + saved.Model + " to use it for --query. " +
			"Using the agent's default model."
	}
	return saved.Model, ""
}

// withLastModel restores the model the user last chose and remembers the next
// one. Applied after the launch flags, which win over a saved choice.
func withLastModel(m root.FlagshipModel) root.FlagshipModel {
	m = m.WithModelMemory(func(provider, model string) error {
		_, err := preflight.WriteLastModel(provider, model)
		return err
	})
	// Before the saved model is read: with image reading off, the launch
	// starts on the model's text-only build.
	moved, err := preflight.MoveRetiredModels()
	if err != nil {
		moved = "[!] A model Fireworks is retiring is still saved as your choice: " + err.Error() + "."
	}
	if notice := joinNotices(moved, syncChatModel()); notice != "" {
		m = m.WithLaunchNotice(notice)
	}
	saved, err := preflight.ReadLastModel()
	if err != nil {
		return m.WithLaunchNotice("[!] Your last model was not restored: " + err.Error() +
			". Pick one with /provider.")
	}
	return m.WithSavedModel(saved)
}

// featureTwinTimeout bounds asking Lemonade for a text-only build at startup.
const featureTwinTimeout = 5 * time.Second

// syncChatModel points the saved chat model at the build the saved features
// run (preflight.SyncChatModel) and returns what to tell the user if it could
// not. A model kept on its vision build is logged there, not an error here.
func syncChatModel() string {
	ctx, cancel := context.WithTimeout(context.Background(), featureTwinTimeout)
	defer cancel()
	if _, err := preflight.SyncChatModel(ctx); err != nil {
		return "[!] The chat model was not matched to your features: " + err.Error() + "."
	}
	return ""
}

// explicitModel is a --model as the saved features run it: its text-only twin
// while image reading is off. Claude and cloud models are left as named.
func explicitModel(model string, useClaude bool) string {
	if model == "" || useClaude {
		return model
	}
	return featureChatModel(model)
}

// featureChatModel is model as the saved features run it (preflight.FeatureChatModel).
// A var so tests need no server.
var featureChatModel = func(model string) string {
	ctx, cancel := context.WithTimeout(context.Background(), featureTwinTimeout)
	defer cancel()
	return preflight.FeatureChatModel(ctx, "", model)
}

// sessionHeld tells whether another window has a session open; tests fake it.
var sessionHeld sessionstore.Held = filelock.Held

type resumedSession struct {
	session sessionstore.Session
	turns   []sessionstore.Turn
}

// resumeTarget reads the session --resume=<id> names, refusing one that cannot
// be reopened here. Nil for a launch that reopens nothing.
func resumeTarget(agent catalog.Agent, resume Resume) (*resumedSession, error) {
	if !resume.Pick && resume.ID == "" {
		return nil, nil
	}
	if agent.ID != catalog.FlagshipID || agent.Transport != catalog.TransportSubprocess {
		return nil, fmt.Errorf("--resume needs the built-in GAIA agent the TUI starts itself; "+
			"this install runs %q over the %s transport, which keeps no sessions to reopen", agent.ID, agent.Transport)
	}
	if agent.Native {
		keeps, err := client.GaiacppKeepsSessions(agent)
		if err != nil {
			return nil, fmt.Errorf("--resume could not check the agent: %w", err)
		}
		if !keeps {
			return nil, errors.New("--resume cannot reopen a session: " + client.NativeSessionsUnavailable)
		}
	}
	if pinned := os.Getenv(client.HistoryFileEnv); pinned != "" {
		return nil, fmt.Errorf("--resume cannot be used while %s=%s pins every launch to that "+
			"transcript. Unset %s to choose a session, or drop --resume to keep using that file",
			client.HistoryFileEnv, pinned, client.HistoryFileEnv)
	}
	if resume.Pick {
		return nil, nil
	}
	dir, err := sessionstore.Dir()
	if err != nil {
		return nil, err
	}
	s, err := sessionstore.Get(dir, resume.ID, sessionHeld)
	if err != nil {
		return nil, fmt.Errorf("--resume: %w", err)
	}
	if s.Live {
		return nil, fmt.Errorf("--resume: session %s (%q) is open in another GAIA window. "+
			"Close it there first, then resume it here", s.ID, s.Title)
	}
	turns, err := sessionstore.Transcript(dir, s.ID)
	if err != nil {
		return nil, fmt.Errorf("--resume: %w", err)
	}
	return &resumedSession{session: s, turns: turns}, nil
}
