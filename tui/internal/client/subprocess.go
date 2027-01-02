package client

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/lemonade"
)

var (
	_ ToolPermissionResponder = (*SubprocessClient)(nil)
	_ FullAccessSetter        = (*SubprocessClient)(nil)
	_ WorkspaceSetter         = (*SubprocessClient)(nil)
	_ AgentCanceler           = (*SubprocessClient)(nil)
	_ LocalAgentStopper       = (*SubprocessClient)(nil)
	_ CapabilityReporter      = (*SubprocessClient)(nil)
)

// closeGrace bounds the waits in Close() that are not the child's own exit:
// the in-flight turn's reader, that reader again after a kill, and the reap
// after a kill.
const closeGrace = 2 * time.Second

// agentExitGrace is how long Close() lets the child exit on its own once stdin
// is closed. The agent spends up to 15 s (EXTRACTION_EXIT_WAIT_S) saving the
// last turns' memories first; killing it sooner drops them. A child with
// nothing to save exits at once, so this only costs time when it is needed.
const agentExitGrace = 20 * time.Second

// markEmbedded reports whether the URL handed to the child is GAIA's own
// server, which moves port and key when the daemon restarts it.
func markEmbedded() bool {
	return lemonade.EnvBaseURL() == "" && lemonade.ReadEmbedded() != nil
}

// detectLemonadeURL resolves configured and embedded endpoints before probing
// the default port. An unrelated local server cannot override the private runtime.
func detectLemonadeURL() string {
	// The user's own server: the child reads the saved choice itself, so
	// pinning a URL here could only point it somewhere else.
	if lemonade.ExternalModeActive() {
		return ""
	}
	if lemonade.EnvBaseURL() != "" || lemonade.ReadEmbedded() != nil {
		return lemonade.ResolveBaseURL("")
	}
	// GAIA's own server is restarting. A probed port would reach the child as
	// a chosen LEMONADE_BASE_URL and get the cloud key; the child waits on the
	// daemon for GAIA's server instead.
	if lemonade.GAIARunsLemonade() {
		return ""
	}
	for _, port := range lemonade.LocalPorts {
		url := "http://localhost:" + port + "/api/v1"
		client := lemonade.New(url)
		client.HTTP.Timeout = 2 * time.Second
		if _, err := client.Models(context.Background(), "local"); err == nil {
			return url
		}
	}
	return ""
}

// nativeEnvOwned are the variables gaiacpp takes its model server from. The
// child gets the terminal UI's decision for each and never an inherited value:
// a key this process chose not to use would otherwise ride along to a server
// it was not meant for.
var nativeEnvOwned = []string{
	"LEMONADE_BASE_URL", "LEMONADE_API_KEY", "GAIA_LEMONADE_EMBEDDED",
	"GAIA_BASE_URL", "GAIA_CPP_BASE_URL", "GAIA_API_KEY",
}

func withoutModelServerEnv(inherited []string) []string {
	env := make([]string, 0, len(inherited)+2)
	for _, kv := range inherited {
		name, _, _ := strings.Cut(kv, "=")
		owned := false
		for _, o := range nativeEnvOwned {
			// Windows variable names are case-insensitive.
			owned = owned || strings.EqualFold(name, o)
		}
		if !owned {
			env = append(env, kv)
		}
	}
	return env
}

// nativeEnv is the environment for gaiacpp: inherited, minus nativeEnvOwned,
// plus the model server's address and its key when it has one.
func nativeEnv(ctx context.Context, inherited []string) ([]string, error) {
	url := lemonade.ResolveBaseURL("")
	key, err := lemonade.APIKeyFor(ctx, url)
	if err != nil {
		return nil, err
	}
	env := withoutModelServerEnv(inherited)
	env = append(env, "LEMONADE_BASE_URL="+url)
	if key != "" {
		env = append(env, "LEMONADE_API_KEY="+key)
	}
	return env, nil
}

// procHandle owns one child process AND every process that child started.
//
// Reaping is the READER's job: os/exec forbids calling Wait before all reads
// from a pipe have completed, so a kill from elsewhere must not also reap — it
// would close the stdout pipe under the reader and turn a deliberate kill into a
// spurious "file already closed" read error.
type procHandle struct {
	cmd      *exec.Cmd
	waitOnce sync.Once
	state    *os.ProcessState
	// served is set once the child has finished a turn, i.e. it now holds
	// session state (skills, grants, history) a replacement would not have.
	served atomic.Bool

	mu sync.Mutex
	// group is nil once released: a job handle is a reusable integer, so a
	// kill racing the reap must never terminate by a handle already closed.
	group   *processGroup
	killErr error
	// groupKilled: macOS refuses (EPERM) a second group kill once only the
	// unreaped leader is left, so a repeat kill must not reach the kernel.
	groupKilled bool
}

// reap waits for the child and returns its final state. Safe to call more than
// once; only the first call waits. Call it only once reads are done.
func (p *procHandle) reap() *os.ProcessState {
	p.waitOnce.Do(func() {
		_ = p.cmd.Wait()
		p.state = p.cmd.ProcessState
		p.mu.Lock()
		if p.group != nil {
			p.group.close()
			p.group = nil
		}
		p.mu.Unlock()
	})
	return p.state
}

// killError is the most recent kill's failure, or nil.
func (p *procHandle) killError() error {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.killErr
}

// kill terminates the child AND its descendants, without reaping it.
//
// The whole tree, not just cmd.Process: the released agent is a PyInstaller
// one-file binary, so cmd.Process is the bootloader and the interpreter that
// runs the turn is its child, holding both ends of the pipe. Killing the
// bootloader alone left the cancelled tool call running to completion, and the
// surviving child then consumed the user's next message.
//
// A group kill that fails must never be reported as a stopped agent: the
// direct kill then stops at least the process we started, and both failures
// are returned.
func (p *procHandle) kill() error {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.killErr = p.killLocked()
	return p.killErr
}

func (p *procHandle) killLocked() error {
	if p.group != nil {
		if p.groupKilled {
			return nil
		}
		gerr := p.group.terminate()
		if gerr == nil {
			p.groupKilled = true
			// The group includes the process we started. Killing it again races
			// its exit, and Windows answers TerminateProcess on a dying process
			// with "Access is denied" — a failure report for a kill that worked.
			return nil
		}
		if kerr := p.killDirect(); kerr != nil {
			return errors.Join(gerr, kerr)
		}
		return gerr
	}
	// The group is released only at reap, so the process has been waited for.
	return p.killDirect()
}

func (p *procHandle) killDirect() error {
	if p.cmd.Process == nil {
		return nil
	}
	if err := p.cmd.Process.Kill(); err != nil && !errors.Is(err, os.ErrProcessDone) {
		return fmt.Errorf("could not stop agent process %d: %w", p.cmd.Process.Pid, err)
	}
	return nil
}

// SubprocessClient communicates with a local agent binary via stdin/stdout JSONL.
// Send() calls must be serialized — do not overlap two Send() calls.
type SubprocessClient struct {
	path  string
	args  []string
	debug bool
	// logf receives --dev diagnostics. The caller picks it because stderr is
	// safe for a one-shot but lands on the frame of an interactive session.
	logf func(format string, args ...any)
	// canonical selects the event dialect read off the pipe: the frozen legacy
	// vocabulary (false) or the canonical one (true).
	canonical bool
	// native marks the C++ agent, which reads the
	// model server's address and key from its environment only.
	native        bool
	developerMode bool
	// trace records every event line this client reads, verbatim. Nil means
	// tracing is off (--trace not passed).
	trace *event.TraceWriter

	mu      sync.Mutex
	proc    *procHandle
	stdin   io.WriteCloser
	stdout  *bufio.Scanner
	stderr  *tailBuffer
	started bool
	// turnDone is closed by the in-flight turn's reader when it exits. nil when
	// no turn is running.
	turnDone   chan struct{}
	questionID string // live native clarification, guarded by mu
	// fullAccess is the permission mode the SESSION is in, which is not necessarily
	// the one the child was launched with. A respawn rebuilds argv from this, so
	// a `/full-access off` typed before a hard cancel cannot come back on by itself.
	fullAccess bool
	// acceptEdits is the session's "accept edits" mode, carried into a
	// respawned child's argv the same way fullAccess is.
	acceptEdits bool
	// workspace is the session's workspace mode, carried the same way.
	workspace bool
	// respawned records that the child now backing this client is a REPLACEMENT
	// for one that was killed. Read and cleared by the next Send, which reports
	// it: the replacement has no loaded skills, no "always" grants and no prompt
	// history, and a user who is not told that is reasoning about a session the
	// agent no longer has.
	respawned string
	// pinged is set by the child's first model ping, and replyStyles is what
	// the latest one listed (gaiacpp's reply_styles), read by voice mode.
	pinged      bool
	replyStyles []string
	// turnCtx is the running turn's context. Once the caller has cancelled it
	// the turn is being torn down, and the next Send waits for that to finish.
	turnCtx context.Context
	// exitGrace is agentExitGrace; a field so tests need not wait it out.
	exitGrace time.Duration
}

// NewSubprocessClient creates a client for an agent binary and its arguments.
//
// argv is taken pre-split: a single command string would have to be re-split on
// whitespace, which corrupts any path containing a space. Callers holding one
// string (e.g. `gaia tui chat --subprocess "..."`) split it with
// SplitCommandLine, which honours quoting.
func NewSubprocessClient(path string, args []string, debug bool) *SubprocessClient {
	c := &SubprocessClient{
		path:      path,
		args:      args,
		debug:     debug,
		exitGrace: agentExitGrace,
	}
	c.fullAccess = c.FullAccessAtLaunch()
	c.workspace = c.WorkspaceAtLaunch()
	return c
}

// spawnArgs is argv for the NEXT child: the launch arguments with the full access
// flag forced to match the session's current permission mode.
//
// Respawning from s.args verbatim silently reverted `/full-access off` — the killed
// child had prompts back on, its replacement did not, and the banner that is
// supposed to make unattended mode impossible to miss was gone. Deriving argv
// from the live mode means the flag cannot disagree with it; the control line
// SetFullAccess writes stays the mechanism for a LIVE child.
func (s *SubprocessClient) spawnArgs(fullAccess bool) []string {
	out := make([]string, 0, len(s.args)+1)
	for _, a := range s.args {
		if a == FullAccessFlag || a == AcceptEditsFlag || a == WorkspaceFlag {
			continue
		}
		out = append(out, a)
	}
	if fullAccess {
		out = append(out, FullAccessFlag)
	}
	if s.acceptEdits {
		out = append(out, AcceptEditsFlag)
	}
	if s.workspace && !fullAccess {
		out = append(out, WorkspaceFlag)
	}
	return out
}

// NewCanonicalSubprocessClient is NewSubprocessClient for an agent that speaks
// the CANONICAL event vocabulary over the pipe rather than the frozen legacy one.
//
// Same transport, different dialect. Canonical events carry the tool narration
// and result previews the activity log renders; the legacy vocabulary has
// nowhere to put them, so an agent moved onto this transport and parsed as
// legacy would silently lose its progress reporting.
func NewCanonicalSubprocessClient(path string, args []string, debug bool) *SubprocessClient {
	c := NewSubprocessClient(path, args, debug)
	c.canonical = true
	return c
}

// NewNativeSubprocessClient is NewCanonicalSubprocessClient for gaiacpp.
func NewNativeSubprocessClient(path string, args []string, debug bool) *SubprocessClient {
	c := NewCanonicalSubprocessClient(path, args, debug)
	c.native = true
	return c
}

// Native reports whether the child is the C++ agent, so the UI can name it and
// refuse what it cannot do before asking.
func (s *SubprocessClient) Native() bool { return s.native }

// processName is the child's program name, for a message that asks the user to
// find it among their running processes.
func (s *SubprocessClient) processName() string {
	return strings.TrimSuffix(filepath.Base(s.path), ".exe")
}

// WithTrace records every event line this client reads to w, verbatim. A nil w
// leaves tracing off. Returns the client so it can be chained onto a constructor.
func (s *SubprocessClient) WithTrace(w *event.TraceWriter) *SubprocessClient {
	s.trace = w
	return s
}

// WithLogf sends --dev diagnostics to logf. Returns the client so it can be
// chained onto a constructor.
func (s *SubprocessClient) WithLogf(logf func(format string, args ...any)) *SubprocessClient {
	s.logf = logf
	return s
}

func (s *SubprocessClient) debugf(format string, args ...any) {
	if s.debug && s.logf != nil {
		s.logf(format, args...)
	}
}

// turnState is everything one turn needs, captured under a single lock so it can
// never be read while a concurrent cancel is clearing the client's fields.
type turnState struct {
	stdin    io.WriteCloser
	scanner  *bufio.Scanner
	proc     *procHandle
	stderr   *tailBuffer
	turnDone chan struct{}
	// notice is non-empty when this turn is the first against a REPLACEMENT
	// child, and says what the replacement no longer knows.
	notice string
}

// startLocked spawns the subprocess if needed and returns the turn's handles.
// The caller MUST hold s.mu.
func (s *SubprocessClient) startLocked() (turnState, error) {
	if s.started {
		// Serialization is a contract, not a hope: two turns sharing one
		// bufio.Scanner means two goroutines reading the same pipe, and the
		// first one to finish closes it under the second ("file already
		// closed"). A caller that got here overlapped its Send calls.
		if s.turnDone != nil {
			select {
			case <-s.turnDone:
			default:
				if kerr := s.proc.killError(); kerr != nil {
					return turnState{}, fmt.Errorf(
						"the previous message is still running because stopping the agent failed "+
							"(%v) — end the leftover %s process in Task Manager, then restart the TUI", kerr, s.processName())
				}
				return turnState{}, fmt.Errorf(
					"the previous message is still running, so this one cannot be sent — " +
						"press Esc to stop it first")
			}
		}
		done := make(chan struct{})
		s.turnDone = done
		notice := s.respawned
		s.respawned = ""
		return turnState{s.stdin, s.stdout, s.proc, s.stderr, done, notice}, nil
	}
	if s.path == "" {
		return turnState{}, fmt.Errorf("no agent binary was given, so nothing can be launched")
	}

	cmd := exec.Command(s.path, s.spawnArgs(s.fullAccess)...)
	stderr := newTailBuffer(agentStderrCap)
	cmd.Stderr = stderr

	// Created before Start so a POSIX child is forked straight into its own
	// process group; on Windows it starts suspended and joins the job before it runs.
	group, err := newProcessGroup()
	if err != nil {
		return turnState{}, err
	}
	group.prepare(cmd)

	directClaude := s.native && slices.Contains(s.args, UseClaudeFlag)
	if err := lemonade.ChoiceError(); !directClaude && err != nil {
		group.close()
		return turnState{}, err
	}
	// Resolve once so provider setup and the native engine use the same endpoint.
	if directClaude {
		cmd.Env = withoutModelServerEnv(os.Environ())
	} else if s.native {
		env, err := nativeEnv(context.Background(), os.Environ())
		if err != nil {
			group.close()
			return turnState{}, err
		}
		if s.developerMode {
			env = append(env, "GAIA_DEVELOPER_MODE=1")
		}
		cmd.Env = env
	} else if url := detectLemonadeURL(); url != "" {
		cmd.Env = append(os.Environ(), "LEMONADE_BASE_URL="+url)
		// GAIA's own server moves port and key when the daemon restarts it; the
		// marker tells the child this URL is that server's, so it follows it.
		if markEmbedded() {
			cmd.Env = append(cmd.Env, "GAIA_LEMONADE_EMBEDDED=1")
		}
		s.debugf("Lemonade endpoint: %s", url)
	}

	stdinPipe, err := cmd.StdinPipe()
	if err != nil {
		group.close()
		return turnState{}, fmt.Errorf("failed to create stdin pipe: %w", err)
	}
	stdoutPipe, err := cmd.StdoutPipe()
	if err != nil {
		group.close()
		return turnState{}, fmt.Errorf("failed to create stdout pipe: %w", err)
	}

	scanner := bufio.NewScanner(stdoutPipe)
	// 1MB buffer for large tool outputs
	scanner.Buffer(make([]byte, 0, 1024*1024), 1024*1024)

	if s.native {
		if self, err := os.Executable(); err == nil {
			cmd.Env = withBundledHelpers(cmd.Env, self)
		}
	}
	if err := cmd.Start(); err != nil {
		group.close()
		return turnState{}, fmt.Errorf("failed to start agent %q: %w", s.path, err)
	}
	// A grouping failure is fatal, not a warning: without it a later cancel
	// would kill only the bootloader and leave the real agent running the tool
	// call the user asked to stop.
	if err := group.attach(cmd); err != nil {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		group.close()
		return turnState{}, fmt.Errorf(
			"started agent %q but could not take ownership of its child processes, "+
				"so a cancelled turn could not be stopped — refusing to run it: %w", s.path, err)
	}

	done := make(chan struct{})
	s.stdin = stdinPipe
	s.stdout = scanner
	s.stderr = stderr
	s.proc = &procHandle{cmd: cmd, group: group}
	s.started = true
	s.turnDone = done
	notice := s.respawned
	s.respawned = ""
	return turnState{stdinPipe, scanner, s.proc, stderr, done, notice}, nil
}

// awaitAbandonedTurn lets a turn whose caller has already given up finish
// tearing down, so a message typed straight after a hard stop starts the
// replacement agent instead of being refused as overlapping. Bounded: a
// teardown that never finishes still reaches startLocked's refusal.
func (s *SubprocessClient) awaitAbandonedTurn() {
	s.mu.Lock()
	done, ctx := s.turnDone, s.turnCtx
	s.mu.Unlock()
	if done == nil || ctx == nil || ctx.Err() == nil {
		return
	}
	select {
	case <-done:
	case <-time.After(closeGrace):
	}
}

// Send writes a query to stdin and returns a channel of parsed events.
func (s *SubprocessClient) Send(ctx context.Context, query string) (<-chan interface{}, error) {
	replyStyle := ReplyStyleFrom(ctx)
	if replyStyle != "" {
		if err := s.CheckVoiceReplies(ctx); err != nil {
			return nil, err
		}
	}
	s.awaitAbandonedTurn()
	s.mu.Lock()
	st, err := s.startLocked()
	if err == nil {
		s.turnCtx = ctx
	}
	s.mu.Unlock()
	if err != nil {
		return nil, err
	}

	// JSON-wrapped, never raw: the agent reads stdin a LINE at a time, so a
	// query written verbatim is split at every newline and each fragment
	// becomes its own turn. A five-line paste asked five questions, and the
	// agent answered the first one insisting it was all it had been sent.
	message := map[string]string{queryKey: query}
	if replyStyle != "" {
		message[replyStyleField] = replyStyle
	}
	line, err := json.Marshal(message)
	if err != nil {
		return nil, fmt.Errorf("failed to encode query: %w", err)
	}
	if _, err := fmt.Fprintf(st.stdin, "%s\n", line); err != nil {
		// The child is dead or its stdin is gone (the common case: agent
		// construction failed — Lemonade down — it printed its error and
		// exited, and the reader returned at that terminal event without
		// resetting). Keeping the state marks the corpse as "started" and
		// every later Send would fail exactly like this one, telling the
		// user to retry the one thing that can never work.
		s.resetDeadChild(st.proc)
		close(st.turnDone)
		return nil, fmt.Errorf(
			"failed to write to the agent (it will be restarted on your next message): %w", err)
	}

	ch := make(chan interface{}, 32)
	if st.notice != "" {
		ch <- event.CanonicalNoticeEvent{Text: st.notice}
	}

	// An ABANDONED turn (the caller's context; Cancel is the cooperative path)
	// must stop the child: abandoning the read while the agent keeps writing
	// leaves the tail of this turn's output in the pipe, which the NEXT turn
	// would read as its own. Kill only — the reader reaps. A failed kill is
	// recorded on the handle and reported by whichever path meets it next.
	go func() {
		select {
		case <-ctx.Done():
			// select picks at random when both are ready; a turn that already
			// ended has nothing to abandon, and killing it would lose the session.
			select {
			case <-st.turnDone:
				return
			default:
			}
			_ = st.proc.kill()
		case <-st.turnDone:
		}
	}()

	go func() {
		defer close(ch)
		defer close(st.turnDone)
		defer s.clearQuestion()

		// Registered last so it runs FIRST: every exit path from this goroutine
		// — including the early returns mid-loop — must reset the client when the
		// turn was cancelled, or the next Send reuses the child we just killed
		// and reads nothing.
		defer func() {
			if ctx.Err() != nil {
				// resetDeadChild, not a hand-rolled subset: kill() is
				// idempotent on the already-killed child, and one shared
				// sequence means a future reset change cannot miss the
				// cancellation path.
				s.resetDeadChild(st.proc)
			}
		}()

		// Deterministic: once the turn is cancelled nothing is pushed into the
		// abandoned channel. Selecting on both a ready send and a ready
		// ctx.Done() would pick randomly and leak events into the next turn.
		emit := func(evt interface{}) bool {
			if ctx.Err() != nil {
				return false
			}
			select {
			case ch <- evt:
				return true
			case <-ctx.Done():
				return false
			}
		}

		for st.scanner.Scan() {
			line := st.scanner.Bytes()
			if len(line) == 0 {
				continue
			}

			// Traced BEFORE parsing, so the file keeps the bytes that actually
			// arrived and an unreadable line is recorded rather than lost.
			//
			// A failure is not printed HERE: the alt screen owns the terminal
			// mid-turn, so a raw stderr write would land on top of the UI. The
			// writer keeps the first failure and Close() reports it once the
			// event loop has stopped.
			if terr := s.trace.Write(line); terr != nil {
				s.debugf("trace: %v", terr)
			}

			var evt interface{}
			var perr error
			if s.canonical {
				evt = event.ParseCanonicalStdioEvent(line)
			} else {
				evt, perr = event.ParseEvent(line)
			}
			if perr != nil {
				// Visible, not dropped: a status warning keeps the turn alive
				// while making a bad producer obvious.
				s.debugf("parse error: %v (line: %s)", perr, string(line))
				if !emit(event.StatusEvent{
					Type:    "status",
					Status:  "warning",
					Message: fmt.Sprintf("unreadable agent event (%v): %s", perr, truncateLine(string(line))),
				}) {
					return
				}
				continue
			}

			if ping, ok := evt.(event.CanonicalStatusEvent); ok && ping.ModelID != "" {
				s.mu.Lock()
				s.pinged, s.replyStyles = true, ping.ReplyStyles
				s.mu.Unlock()
			}

			// Skip stale "complete" status from a previous turn's trailing event
			if se, ok := evt.(event.StatusEvent); ok && se.Status == "complete" {
				continue
			}

			s.trackQuestion(evt)
			if !emit(evt) {
				return
			}

			// Turn boundary — stop reading after terminal events. Both dialects
			// are listed because the check runs before we know which one this
			// agent speaks: a canonical agent never sends AnswerEvent, so a
			// legacy-only check reads past the end of the turn and blocks until
			// something kills the child (a one-shot `run --query` sat for its
			// whole timeout before being reaped).
			if isTerminalEvent(evt) {
				st.proc.served.Store(true)
				return
			}
		}

		// The read is over, so reaping is safe from here on. A cancelled turn
		// killed the child on purpose: a dead child is the expected outcome, not
		// an error to report, and the deferred reset above respawns next time.
		if ctx.Err() != nil {
			return
		}

		if err := st.scanner.Err(); err != nil {
			emit(event.AgentErrorEvent{
				Type:    "agent_error",
				Content: fmt.Sprintf("agent stdout read error: %v", err),
			})
			// A scanner error (e.g. a line over the 1MB cap) is permanent on
			// this scanner — without a reset, every later turn re-emits this
			// same error without ever reading again.
			s.resetDeadChild(st.proc)
			return
		}

		// The child exited on its own — reap it for the exit code and report a
		// non-zero one. The next Send respawns.
		state := st.proc.reap()
		s.discard(st.proc, nil)
		// A canonical turn always ends with a terminal event, so one that did not
		// was cut short whatever the exit code says.
		if state != nil && (!state.Success() || s.canonical) {
			output := strings.TrimSpace(st.stderr.String())
			msg := describeAgentExit(state.ExitCode())
			if output != "" {
				path, err := saveExitLog(filepath.Base(s.path), state.ExitCode(), output)
				if err != nil {
					msg += fmt.Sprintf(" Its log could not be saved: %v.", err)
				} else {
					msg += " Its log: " + path
				}
			}
			emit(event.AgentErrorEvent{
				Type:    "agent_error",
				Content: msg,
				Output:  output,
			})
		}
	}()

	return ch, nil
}

// isTerminalEvent reports whether evt ends a turn in either dialect.
func isTerminalEvent(evt interface{}) bool {
	switch evt.(type) {
	case event.AnswerEvent, event.AgentErrorEvent, event.DoneEvent,
		event.CanonicalFinalEvent, event.CanonicalErrorEvent:
		return true
	}
	return false
}

// windowsTerminated is what Windows reports for a force-terminated process:
// 0xFFFFFFFF, which Go's ExitCode() hands back as this decimal.
const windowsTerminated = 4294967295

// describeAgentExit turns a raw exit status into a line a user can act on.
//
// The raw form was "agent process exited with code 4294967295" — observed after
// killing the agent mid-turn. That number is 0xFFFFFFFF, it is not a code the
// agent chose, and to a reader it looks like memory corruption rather than "it
// was killed".
//
// Both branches end with what actually happens next. The transport respawns the
// child on the following Send, so recovery needs no action — and a user staring
// at an error box has no way to know that unless it says so.
func describeAgentExit(code int) string {
	switch code {
	case windowsTerminated, -1:
		return "The agent process was stopped. Your next message will start it again."
	case 0:
		return "The agent process ended before it finished. Your next message will start it again."
	}
	return fmt.Sprintf(
		"The agent process exited unexpectedly (code %d). "+
			"Your next message will start it again.", code)
}

// controlKey marks a stdin line as a control message rather than a query.
// Pinned, with the verbs below, by tests/fixtures/stdio/gaia_stdio_wire.json —
// the agent only treats a line as control if it parses as a JSON object
// carrying exactly this key, so a question that merely looks like JSON is still
// a question.
const controlKey = "gaia_control"

// queryKey wraps a user's question so its newlines survive the trip. Pinned by
// tests/fixtures/stdio/gaia_stdio_wire.json. The agent still accepts a bare
// line as a query, so an older child paired with this build keeps working — it
// just cannot carry a multi-line question.
const queryKey = "gaia_query"

// replyStyleField rides beside queryKey for one spoken query (voice mode), sent
// only to an agent whose model ping listed the style. Pinned by the same fixture.
const replyStyleField = "reply_style"

// CheckVoiceReplies reports whether this agent takes reply_style "voice": only
// gaiacpp does over stdio, and only once its model ping has listed it.
func (s *SubprocessClient) CheckVoiceReplies(context.Context) error {
	if !s.native {
		return fmt.Errorf("%s", "Voice mode needs the GAIA agent running through the GAIA background "+
			"service, or gaiacpp; this session talks to "+s.processName()+" directly.")
	}
	s.mu.Lock()
	pinged, styles := s.pinged, s.replyStyles
	s.mu.Unlock()
	if !pinged {
		return fmt.Errorf("%s hasn't finished starting, so voice mode can't tell whether it can "+
			"answer aloud. Try /talk again in a moment", s.processName())
	}
	for _, style := range styles {
		if style == ReplyStyleVoice {
			return nil
		}
	}
	return fmt.Errorf("%s", "Voice mode needs a newer "+s.processName()+": this one can't give "+
		"spoken replies. Run gaia init to update it, then try again.")
}

var _ VoiceReplier = (*SubprocessClient)(nil)

// writeControl sends one control message to the child's stdin.
//
// Safe to call DURING a turn, which is the entire point: a permission decision
// is worth nothing after the prompt it answers has expired. stdin and stdout
// are independent directions of the pipe, and the agent reads stdin on its own
// thread, so this does not contend with the turn's reader.
//
// A control message for a child that was never started is an error, not a
// silent no-op: it means the caller thinks it is talking to an agent that does
// not exist, and swallowing that produces a UI that looks like it worked.
//
// IMPORTANT for anything built on this channel later: it is fire-and-forget
// ONLY. Nothing reads stdout except the goroutine Send spawns below, and that
// goroutine exists only for the duration of one turn — between turns nobody is
// scanning the pipe at all. A control message answered by writing a reply
// event (rather than resolving state already parked in-process, the way
// RespondToolPermission/SetFullAccess do) would sit unread in the OS
// pipe buffer until some LATER, unrelated Send() call started scanning again —
// at which point it would be misread as the first event of THAT turn. This is
// why live model switching (`/model`) does
// NOT use this channel despite looking like a natural fit: it needs an actual
// response (the switched-to model, or why the switch was refused), so it rides
// the ordinary query channel (Send) like a real turn instead, guaranteeing a
// reader is actually listening when the answer comes back.
func (s *SubprocessClient) writeControl(fields map[string]interface{}) error {
	s.mu.Lock()
	stdin, started := s.stdin, s.started
	s.mu.Unlock()

	if !started || stdin == nil {
		return fmt.Errorf("the agent process is not running, so it cannot be told %q", fields[controlKey])
	}
	line, err := json.Marshal(fields)
	if err != nil {
		return fmt.Errorf("could not encode the %q control message: %w", fields[controlKey], err)
	}
	if _, err := fmt.Fprintf(stdin, "%s\n", line); err != nil {
		return fmt.Errorf("could not reach the agent to send %q: %w", fields[controlKey], err)
	}
	return nil
}

func (s *SubprocessClient) clearQuestion() {
	s.mu.Lock()
	s.questionID = ""
	s.mu.Unlock()
}

func (s *SubprocessClient) trackQuestion(evt interface{}) {
	switch e := evt.(type) {
	case event.CanonicalNeedsInputEvent:
		s.mu.Lock()
		if s.native && slices.Contains(s.args, "--stdio-questions") && !e.Sensitive {
			s.questionID = e.RequestID
		}
		s.mu.Unlock()
	case event.CanonicalToolResultEvent:
		if e.Tool == "request_user_input" {
			s.clearQuestion()
		}
	}
}

// Respond sends a single answer to the current native question on the original turn.
func (s *SubprocessClient) Respond(ctx context.Context, requestID, value string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if strings.TrimSpace(value) == "" || strings.ContainsRune(value, 0) || len(value) > 8192 {
		return fmt.Errorf("answer with nonempty text up to 8192 bytes")
	}
	s.mu.Lock()
	if requestID == "" || s.questionID != requestID {
		s.mu.Unlock()
		return fmt.Errorf("this question is no longer waiting for an answer")
	}
	s.questionID = ""
	s.mu.Unlock()
	return s.writeControl(map[string]interface{}{
		controlKey: "question_answer", "request_id": requestID, "value": value,
	})
}

// RespondToolPermission delivers the user's yes/no/always decision to the
// agent thread parked on the prompt.
func (s *SubprocessClient) RespondToolPermission(confirmID string, decision PermissionDecision) error {
	if decision == PermissionAlwaysChanges {
		return fmt.Errorf("the folder changes grant requires the HTTP sidecar, nothing was sent")
	}
	fields := map[string]interface{}{
		controlKey: "tool_decision",
		"decision": string(decision),
	}
	if confirmID != "" {
		fields["confirm_id"] = confirmID
	}
	return s.writeControl(fields)
}

// SetFullAccess turns unattended approval on or off for the session.
//
// Recorded on the client as well as sent, because the client is what outlives
// a respawn: the next child's argv is built from it. With no child running
// there is nobody to tell, and recording it IS the whole change.
func (s *SubprocessClient) SetFullAccess(enabled bool) error {
	s.mu.Lock()
	started := s.started
	// A failed disable must never restore full access on respawn. A failed enable
	// must keep the prior mode, because the UI reports that enabling failed.
	if !enabled || !started {
		s.fullAccess = enabled
	}
	s.mu.Unlock()
	if !started {
		return nil
	}

	if err := s.writeControl(map[string]interface{}{
		controlKey: "full_access",
		"enabled":  enabled,
	}); err != nil {
		return err
	}
	if enabled {
		s.mu.Lock()
		s.fullAccess = true
		s.mu.Unlock()
	}
	return nil
}

// SetAcceptEdits turns "accept edits" on or off for the session. Recorded on the
// client like SetFullAccess, so a respawned child comes back in the same mode.
func (s *SubprocessClient) SetAcceptEdits(enabled bool) error {
	s.mu.Lock()
	started := s.started
	if !enabled || !started {
		s.acceptEdits = enabled
	}
	s.mu.Unlock()
	if !started {
		return nil
	}
	if err := s.writeControl(map[string]interface{}{
		controlKey: "accept_edits",
		"enabled":  enabled,
	}); err != nil {
		return err
	}
	if enabled {
		s.mu.Lock()
		s.acceptEdits = true
		s.mu.Unlock()
	}
	return nil
}

// Cancel asks the child to stop the running turn WITHOUT killing it.
//
// Killing throws away everything the child holds in memory: loaded skills,
// "always" grants, the prompt history, a /full-access toggle. A cooperative stop
// keeps the process, and the turn ends through its normal terminal event,
// which is what the caller's still-open read settles on. Killing stays the
// escalation for a turn that does not stop: the caller's context cancel.
//
// An agent too old to know the verb logs and ignores it, so the turn runs on
// until the caller escalates — which is why the caller keeps its read and its
// CancelFunc instead of treating this call as the end of the turn.
func (s *SubprocessClient) Cancel(context.Context) error {
	s.mu.Lock()
	started, turnDone := s.started, s.turnDone
	s.mu.Unlock()
	if !started || turnDone == nil {
		return nil
	}
	select {
	case <-turnDone:
		return nil
	default:
	}
	return s.writeControl(map[string]interface{}{controlKey: "cancel"})
}

// AbortStopsAgent implements LocalAgentStopper: the agent is this process's
// child, so abandoning a turn kills it rather than leaving it running
// somewhere this client cannot reach.
func (s *SubprocessClient) AbortStopsAgent() bool { return true }

// Supports implements CapabilityReporter. The stdio memory-dump sentinel
// (memory.go) is always there for a local child -- there is nothing to probe,
// so the answer is immediate and always known.
func (s *SubprocessClient) Supports(c Capability) (supported, known bool) {
	switch c {
	case CapabilityMemory:
		return true, true
	default:
		// Unknown, not "known to be unsupported": a capability this build has
		// never heard of would otherwise be hidden by whichever transport was
		// not taught about it, with nothing on screen saying why.
		return false, false
	}
}

// ProbeCapabilities implements the async-probe seam client.CapabilityReporter
// callers dispatch at chat start. A subprocess child has nothing to negotiate
// -- Supports already answers immediately -- so this is a no-op.
func (s *SubprocessClient) ProbeCapabilities(context.Context) error { return nil }

// AgentStarted reports whether the child is already spawned, so a caller can
// tell a fast round-trip to a warm agent from one that has to pay the cold
// start first (imports, skill loading, backend probe -- tens of seconds). The
// UI uses it to say which of the two the user is waiting on.
func (s *SubprocessClient) AgentStarted() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.started
}

// SetWorkspace turns workspace mode on or off for the session. Recorded on the
// client like SetAcceptEdits, so a respawned child comes back in the same mode.
func (s *SubprocessClient) SetWorkspace(enabled bool) error {
	s.mu.Lock()
	started := s.started
	if !enabled || !started {
		s.workspace = enabled
	}
	s.mu.Unlock()
	if !started {
		return nil
	}
	if err := s.writeControl(map[string]interface{}{
		controlKey: "workspace",
		"enabled":  enabled,
	}); err != nil {
		return err
	}
	if enabled {
		s.mu.Lock()
		s.workspace = true
		s.mu.Unlock()
	}
	return nil
}

// WorkspaceAtLaunch reports whether the child was spawned in workspace mode,
// for a folder the user trusted, so the UI says so from the first frame.
func (s *SubprocessClient) WorkspaceAtLaunch() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, a := range s.args {
		if a == WorkspaceFlag {
			return true
		}
	}
	return false
}

// FullAccessAtLaunch reports whether the child was spawned with full access already on,
// so the UI can show the warning from the very first frame rather than only
// after a toggle.
func (s *SubprocessClient) FullAccessAtLaunch() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, a := range s.args {
		if a == FullAccessFlag {
			return true
		}
	}
	return false
}

// LaunchArgs is the command line the child is started with.
func (s *SubprocessClient) LaunchArgs() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]string(nil), s.args...)
}

// ClaudeAtLaunch reports whether the child was spawned with --use-claude, so
// the UI's "claude" chip is driven by what actually reached the child's argv
// rather than by a second bool that could disagree with it.
func (s *SubprocessClient) ClaudeAtLaunch() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, a := range s.args {
		if a == UseClaudeFlag {
			return true
		}
	}
	return false
}

// ClaudeModelAtLaunch reports which Claude model the child was spawned with,
// or "" when none was named (--use-claude alone, or a local launch).
//
// Read back off argv for the same reason ClaudeAtLaunch is: the header must
// name what actually reached the child, never a second copy of the flag that
// could disagree. It is what lets the chip say "claude · haiku-4.5" from the
// first frame instead of a bare "claude" -- the agent's own model-state ping
// arrives when the first turn starts. A newly opened chat can sit idle.
func (s *SubprocessClient) ClaudeModelAtLaunch() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	for i, a := range s.args {
		if a == ClaudeModelFlag && i+1 < len(s.args) {
			return s.args[i+1]
		}
	}
	return ""
}

// resetDeadChild kills, reaps, and discards a child the client can no longer
// talk to. One helper, because the sequence is easy to get subtly wrong: a
// missed discard leaves a corpse marked "started" and every later Send fails
// against it. Closing the turn's done channel stays at the call sites — only
// the pre-reader failure path owns an unclosed one.
func (s *SubprocessClient) resetDeadChild(proc *procHandle) {
	killErr := proc.kill()
	proc.reap()
	s.discard(proc, killErr)
}

// discard clears the client's process state, but only if it still refers to
// proc — a newer Send may already have respawned.
//
// When the lost child had served a turn, the next Send says so: its
// replacement starts empty, and the user should hear that from the transport
// rather than find out when a follow-up resolves against nothing.
func (s *SubprocessClient) discard(proc *procHandle, killErr error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.proc != proc {
		return
	}
	s.proc = nil
	s.stdin = nil
	s.stdout = nil
	s.stderr = nil
	s.started = false
	s.turnDone = nil
	s.turnCtx = nil
	if proc.served.Load() || killErr != nil {
		s.respawned = respawnNotice(s.fullAccess, killErr, s.processName())
	}
}

// respawnNotice says what a replacement child no longer has. The permission
// mode is always stated: it is the state a user acts on without looking.
func respawnNotice(fullAccess bool, killErr error, process string) string {
	var b strings.Builder
	b.WriteString("The agent was restarted. The new process does not have this session's " +
		"loaded skills, \"always allow\" grants or earlier messages — repeat anything it needs.")
	if fullAccess {
		b.WriteString(" Full access is still ON: it runs tools without asking.")
	} else {
		b.WriteString(" Permission prompts are on.")
	}
	if killErr != nil {
		fmt.Fprintf(&b, " Stopping the previous process failed, so it may still be running "+
			"(end any leftover %s process in Task Manager): %v", process, killErr)
	}
	return b.String()
}

// Close terminates the subprocess.
func (s *SubprocessClient) Close() error {
	s.mu.Lock()
	if !s.started {
		s.mu.Unlock()
		return nil
	}
	proc, stdin, turnDone, exitGrace := s.proc, s.stdin, s.turnDone, s.exitGrace
	s.proc = nil
	s.stdin = nil
	s.stdout = nil
	s.stderr = nil
	s.started = false
	s.turnDone = nil
	s.mu.Unlock()

	// Closing stdin is how a well-behaved agent is asked to exit.
	if stdin != nil {
		stdin.Close()
	}
	if proc == nil {
		return nil
	}

	// Wait must not close stdout underneath the turn's reader.
	var killErr error
	if turnDone != nil {
		select {
		case <-turnDone:
		case <-time.After(closeGrace):
			// The agent ignored EOF. Kill it and let the reader finish.
			killErr = proc.kill()
			select {
			case <-turnDone:
			case <-time.After(closeGrace):
				return errors.Join(killErr, fmt.Errorf("agent output reader did not stop after the process was terminated"))
			}
		}
	}

	// A terminal event ends the reader, not the persistent child process.
	reaped := make(chan struct{})
	go func() {
		proc.reap()
		close(reaped)
	}()
	select {
	case <-reaped:
		return killErr
	case <-time.After(exitGrace):
		killErr = errors.Join(killErr, proc.kill())
	}
	select {
	case <-reaped:
		return killErr
	case <-time.After(closeGrace):
		return errors.Join(killErr, fmt.Errorf("agent process did not exit after termination"))
	}
}

func truncateLine(s string) string {
	const limit = 200
	if len(s) <= limit {
		return s
	}
	return s[:limit] + "…"
}

// ModelAtLaunch reports the Lemonade model in the child's launch arguments.
func (s *SubprocessClient) ModelAtLaunch() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	for i, a := range s.args {
		if a == "--model" && i+1 < len(s.args) {
			return s.args[i+1]
		}
	}
	return ""
}

// SetModelBeforeStart changes a canonical agent's pending launch after an
// explicit catalog selection. Once a child is running, /model must perform the
// switch inside that conversation instead. Credentials never enter argv.
func (s *SubprocessClient) SetModelBeforeStart(model string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.canonical || s.started || strings.TrimSpace(model) == "" {
		return false
	}
	s.args = append(withoutFlags(s.args, UseClaudeFlag, "--model", ClaudeModelFlag), "--model", model)
	return true
}

// RecordModelSwitch makes a live `/model` switch the running agent confirmed
// outlive a respawn: the next child's argv is built from s.args, so without
// this a crashed or killed child came back on the launch model.
//
// The flags mirror what the agent's own switch changes: a Claude switch keeps
// the Lemonade --model and adds the Claude pair; a Lemonade switch drops the
// Claude pair and replaces --model.
func (s *SubprocessClient) RecordModelSwitch(model string, claude bool) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.canonical || strings.TrimSpace(model) == "" || (s.native && claude != slices.Contains(s.args, UseClaudeFlag)) {
		return false
	}
	if claude {
		s.args = append(withoutFlags(s.args, UseClaudeFlag, ClaudeModelFlag), UseClaudeFlag, ClaudeModelFlag, model)
	} else {
		s.args = append(withoutFlags(s.args, UseClaudeFlag, "--model", ClaudeModelFlag), "--model", model)
	}
	return true
}

// withoutFlags returns a copy of args with each named flag removed, in both
// `--flag value` and `--flag=value` form. --use-claude is a bare switch, so
// it never consumes the next argument.
func withoutFlags(args []string, flags ...string) []string {
	out := make([]string, 0, len(args)+3)
	for i := 0; i < len(args); i++ {
		arg, drop := args[i], false
		for _, f := range flags {
			if arg == f {
				drop = true
				if f != UseClaudeFlag && i+1 < len(args) && !strings.HasPrefix(args[i+1], "--") {
					i++
				}
			} else if strings.HasPrefix(arg, f+"=") {
				drop = true
			}
		}
		if !drop {
			out = append(out, arg)
		}
	}
	return out
}
