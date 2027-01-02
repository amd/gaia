package client

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"net/url"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/event"
)

// Timeouts mirror src/gaia/daemon/agent_query.py: connect fast (a dead daemon
// should fail quickly), read generously — a single upstream chunk can span a
// whole agent-loop step.
const (
	defaultConnectTimeout = 10 * time.Second
	defaultReadTimeout    = 300 * time.Second
	// A cancel POST must never wait out a stream read timeout.
	cancelTimeout = 10 * time.Second
	// The relay gives the sidecar the read budget to start answering, then
	// reports why it did not; waiting this much longer lets that report through.
	relayHeaderGrace = 30 * time.Second
	// agentToolTimeoutEnv and agentToolTimeoutGrace mirror src/gaia/daemon/timeouts.py.
	agentToolTimeoutEnv   = "GAIA_AGENT_TOOL_TIMEOUT"
	agentToolTimeoutGrace = 60 * time.Second
	maxAgentReadTimeout   = 100 * 365 * 24 * time.Hour
)

// agentReadTimeout is the relay's idle-read budget read from this process's
// environment, the way timeouts.py's agent_read_timeout() reads it. It is the
// fallback for a daemon too old to report its own budget on /status.
func agentReadTimeout() (time.Duration, error) {
	raw := os.Getenv(agentToolTimeoutEnv)
	if raw == "" {
		return defaultReadTimeout, nil
	}
	secs, ok := parsePythonFloat(raw)
	if !ok || secs <= 0 {
		return 0, fmt.Errorf("%s must be a positive number of seconds, got %q. "+
			"Unset it to use the default relay read budget (%s)",
			agentToolTimeoutEnv, raw, defaultReadTimeout)
	}
	return relayBudget(secs), nil
}

// relayBudget is max(300 s, configured + 60 s), as timeouts.py computes it. NaN
// compares false there, so it yields the default; past a century the duration is
// capped ("inf" is no limit), which keeps it from overflowing into a short one.
func relayBudget(secs float64) time.Duration {
	if math.IsNaN(secs) {
		return defaultReadTimeout
	}
	d := time.Duration(math.Min(secs*float64(time.Second), float64(maxAgentReadTimeout)))
	return max(defaultReadTimeout, d+agentToolTimeoutGrace)
}

// parsePythonFloat accepts what Python's float() accepts: surrounding
// whitespace, a sign, inf/infinity/nan in any case, and single underscores
// between digits — but not Go's hex floats.
func parsePythonFloat(raw string) (float64, bool) {
	s := strings.TrimSpace(raw)
	body := strings.ToLower(strings.TrimLeft(s, "+-"))
	if strings.HasPrefix(body, "0x") || strings.HasPrefix(body, "0b") || strings.HasPrefix(body, "0o") {
		return 0, false
	}
	if strings.Contains(s, "_") {
		for i, r := range s {
			if r == '_' && (i == 0 || i == len(s)-1 || !isDigit(s[i-1]) || !isDigit(s[i+1])) {
				return 0, false
			}
		}
		s = strings.ReplaceAll(s, "_", "")
	}
	v, err := strconv.ParseFloat(s, 64)
	if err != nil && !errors.Is(err, strconv.ErrRange) {
		return 0, false
	}
	return v, true
}

func isDigit(b byte) bool { return b >= '0' && b <= '9' }

// Turn is one entry of the host-owned transcript.
//
// The sidecar is stateless on /query (contract §2.4), so the TUI accumulates the
// transcript and pushes it on every turn: as `turns` to a peer that takes them,
// else as `context`. A turn is appended only when it terminated in `final`, so a
// failed run cannot poison the next one.
type Turn struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// pastTurn is one earlier turn of the transcript.
type pastTurn struct {
	// text is the turn as `context` carries it.
	text []Turn
	// record is the turn's `final.model_messages`, sent back unchanged in
	// `turns`; nil when the agent recorded none, and text stands in for it.
	record json.RawMessage
}

var _ FollowUpSender = (*SSEClient)(nil)

// SSEOptions configures an SSEClient. The zero value is valid.
type SSEOptions struct {
	// Model overrides the sidecar's default model id. Empty means "sidecar default".
	Model string
	// MaxSteps overrides the agent-loop step ceiling. Zero means "sidecar default".
	MaxSteps int
	// ConnectTimeout defaults to 10s. ReadTimeout is an idle timeout: it fires
	// only if no byte of the stream arrives within it. Unset, it is the relay's
	// own budget as the daemon reports it, so both ends give up together.
	ConnectTimeout time.Duration
	ReadTimeout    time.Duration
	// HeaderTimeout bounds the wait for the relay's response headers. Unset, it
	// is the read budget plus a grace period: the relay waits that budget for
	// the sidecar, so a model switch queued behind another app's lease is
	// reported by the relay rather than cut short here.
	HeaderTimeout time.Duration
	// Interactive declares that a human is watching and this client will render
	// a `needs_input` question and POST the answer. Default false: an agent that
	// asks a question nobody can answer parks the run until it times out, which
	// is indistinguishable from a hang. Only the interactive chat view sets it.
	Interactive bool
	// Logf receives progress and best-effort-failure notes. Never given a token.
	Logf func(format string, args ...any)
	// Trace records every canonical event this client receives, verbatim. Nil
	// means tracing is off (--trace not passed).
	Trace *event.TraceWriter
	// Workspace starts the conversation in workspace mode over the folder GAIA
	// was started in (a folder the user trusted, /workspace always). It rides
	// on the first /query, so that turn's first tool is already covered.
	Workspace bool
}

// SSEClient drives one agent through the GAIA daemon's relay: it ensures the
// daemon and the agent's sidecar are up, POSTs /v1/<agent>/query, and streams the
// canonical SSE events (contract §4) onto the AgentClient channel.
//
// It holds only the DAEMON client token — never the sidecar's bearer, which stays
// server-side. Send() calls must be serialized, matching the AgentClient contract.
type SSEClient struct {
	agentID string
	daemon  *daemon.Client
	opts    SSEOptions
	// cancelHTTP is the short-timeout client for the cancel POST.
	cancelHTTP *http.Client

	// done is closed by Close(). It is the only way to unblock a consume()
	// goroutine whose consumer has stopped reading and whose buffer is full —
	// without it, Close() could not deliver the shutdown it advertises.
	done chan struct{}

	// runs counts consume() goroutines plus the cancel each one posts on exit.
	// Close() waits on it so a process exiting right after abandoning a run
	// still delivers that cancel.
	runs sync.WaitGroup
	// cancelErrs are abandoned runs whose cancel did not land; Close reports them.
	cancelErrs []error

	mu         sync.Mutex
	inst       *daemon.Instance
	transcript []pastTurn
	closed     bool
	active     *runHandle
	// peer is what negotiation learned about the sidecar's contract version --
	// peer.answered distinguishes a real answer from a failed probe; peerProbed
	// guards the one-shot probe attempt itself, so a failed probe is cached as
	// "unanswered" rather than retried every call. See negotiate.go.
	peer       peerContract
	peerProbed bool
	// noticedOldPeer records that the "this agent cannot be asked anything"
	// notice has already been shown, so it appears once per launch, not per turn.
	noticedOldPeer bool
	// sessionID identifies this conversation to a peer that supports it
	// (#2829). Minted lazily on first Send (mirrors runID's own mint time,
	// so a mint failure surfaces the same way runID's does); "" means "mint
	// on next Send". /clear clears it here so the NEXT turn starts a new
	// conversation server-side too, not just in the visible transcript.
	sessionID string
	// model is what every turn is sent with; SetTurnModel changes it.
	model string
	// workspace is the conversation's workspace mode (sse_workspace.go):
	// workspaceSet once it was ever chosen, so every later /query carries it
	// (on, or off) and a session rebuilt by the sidecar gets it back.
	workspaceSet         bool
	workspace            bool
	workspaceFolder      string
	workspaceAtLaunch    bool
	workspaceCommandsAsk *string
}

// runHandle is the cancel side of the currently streaming run.
type runHandle struct {
	runID  string
	cancel context.CancelFunc
	// readTimeout is this turn's idle budget (see turnReadTimeout).
	readTimeout time.Duration
	// followUps are the mid-turn messages accepted against THIS run, in the
	// order they were delivered. The sidecar folds them into the turn's own
	// context, but /query is stateless (§2.4) — the host pushes the whole
	// transcript on every turn, so a follow-up left out here would vanish from
	// the conversation the moment the next turn overwrote the agent's history.
	// Guarded by SSEClient.mu, like every other field this client shares with
	// its consume goroutine.
	followUps []string
	// record is the answered turn's `final.model_messages`, nil without one, and
	// recorded the follow-ups in it that are not matched to a delivery yet.
	record   json.RawMessage
	recorded []string
}

// NewSSEClient builds a daemon-transport client for agentID (the path segment in
// /v1/<agent>/query, e.g. "gaia").
func NewSSEClient(agentID string, dc *daemon.Client, opts SSEOptions) *SSEClient {
	if opts.ConnectTimeout <= 0 {
		opts.ConnectTimeout = defaultConnectTimeout
	}
	if opts.Logf == nil {
		opts.Logf = func(string, ...any) {}
	}
	s := &SSEClient{
		agentID:    agentID,
		daemon:     dc,
		opts:       opts,
		model:      opts.Model,
		done:       make(chan struct{}),
		cancelHTTP: &http.Client{Timeout: cancelTimeout},
	}
	if opts.Workspace {
		s.startInWorkspace()
	}
	return s
}

type queryRequest struct {
	Sampling map[string]any `json:"sampling,omitempty"`
	Effort   string         `json:"reasoning_effort,omitempty"`
	Query    string         `json:"query"`
	RunID    string         `json:"run_id"`
	Context  []Turn         `json:"context"`
	Model    string         `json:"model,omitempty"`
	MaxSteps int            `json:"max_steps,omitempty"`
	// A POINTER, so nil omits the key entirely. Sidecar request models are
	// strict: a peer that predates this field 422s EVERY request carrying it,
	// including `false`. Only set once negotiation proves the peer accepts it,
	// and then send it explicitly — including `false`, which is a real answer
	// the agent branches on, not an absence.
	CanAnswerQuestions *bool `json:"can_answer_questions,omitempty"`
	// Plain string (not a pointer, unlike CanAnswerQuestions): unlike a bool,
	// there is no legitimate "explicit empty" session_id to distinguish from
	// absence -- a minted id is never "", so plain omitempty is enough. Sent
	// only once negotiation proves the peer is >= 2.12 (#2829).
	SessionID string `json:"session_id,omitempty"`
	// Sent only to a peer proven >= 2.20 (negotiate.go); empty omits it.
	Surface string `json:"surface,omitempty"`
	// The folder GAIA was started in: where relative paths and the project map
	// resolve. Sent only to a peer proven >= 2.24.
	WorkingDirectory string `json:"working_directory,omitempty"`
	// That same folder as the session's file scope, as `gaia -p` sends it, so
	// the agent looks there first and reads there without asking.
	AllowedPaths []string `json:"allowed_paths,omitempty"`
	// "voice" for a spoken turn (WithReplyStyle), sent only to a peer proven
	// >= 2.36; empty omits it.
	ReplyStyle string `json:"reply_style,omitempty"`
	// Workspace mode (sse_workspace.go): a POINTER, because an empty list is
	// a real answer ("off") and nil omits the key for a peer below 2.35.
	WorkspaceFolders *[]string `json:"workspace_folders,omitempty"`
	// Earlier turns as the model saw them, in place of Context. A POINTER,
	// because an empty list is what asks for the first turn's record and nil
	// omits the key for a peer below 2.25.
	Turns *[]json.RawMessage `json:"turns,omitempty"`
	// Turns is the whole chat, so the agent may summarize the older ones. Sent
	// only with Turns and SessionID, to a peer that takes it (negotiate.go).
	TurnsComplete bool `json:"turns_complete,omitempty"`
}

// Send starts one turn. The returned channel carries the canonical event types
// from the event package and is closed when the turn ends.
//
// Every turn ends with exactly one terminal event: the wire's `final` / `error`,
// or — if the stream ended without one — a synthesized CanonicalErrorEvent. A
// stream that stops early is a failure, never a quiet success.
func (s *SSEClient) Send(ctx context.Context, query string) (<-chan interface{}, error) {
	s.mu.Lock()
	closed := s.closed
	s.mu.Unlock()
	if closed {
		return nil, fmt.Errorf("the connection to the %s agent has closed; send your message again, and restart GAIA if it still fails", s.agentID)
	}
	runID, err := newRunID()
	if err != nil {
		return nil, err
	}

	// Blocking: daemon start-or-attach, sidecar spawn, and a possible first-run
	// binary fetch all happen here. Loud on failure — no in-process fallback.
	inst, err := s.daemon.EnsureAgent(ctx, s.agentID)
	if err != nil {
		return nil, err
	}
	readTimeout, err := s.turnReadTimeout(inst)
	if err != nil {
		return nil, err
	}
	headerTimeout := s.opts.HeaderTimeout
	if headerTimeout <= 0 {
		headerTimeout = readTimeout + relayHeaderGrace
	}

	s.mu.Lock()
	s.inst = inst
	model := s.model
	s.mu.Unlock()

	// Ask what the peer speaks BEFORE sending it an optional field (negotiate.go).
	// A published sidecar is routinely older than the source this TUI was built
	// from, and its strict request model rejects an unknown key outright.
	peer := s.negotiate(ctx, inst)
	var canAnswer *bool
	if peer.canAnswerQuestions {
		interactive := s.opts.Interactive
		canAnswer = &interactive
	}
	var sessionID string
	if peer.supportsSession {
		sessionID, err = s.ensureSessionID()
		if err != nil {
			return nil, err
		}
	}

	var surface string
	if peer.supportsSurface {
		surface = "tui"
	}
	var workingDirectory string
	var allowedPaths []string
	if peer.supportsWorkingDirectory {
		workingDirectory, err = os.Getwd()
		if err != nil {
			return nil, fmt.Errorf("could not read the folder GAIA was started in, which the agent needs to resolve file names you give without a full path; restart GAIA from a folder that exists: %w", err)
		}
		allowedPaths = []string{workingDirectory}
	}
	replyStyle := ReplyStyleFrom(ctx)
	if replyStyle != "" && !peer.supportsReplyStyle {
		return nil, fmt.Errorf("%s", noticeForMissingReplyStyle(s.agentID, peer.version))
	}
	workspaceFolders, err := s.workspaceForQuery(peer)
	if err != nil {
		return nil, err
	}

	sampling, effort, err := s.turnSampling(peer, model)
	if err != nil {
		return nil, err
	}

	history := s.transcriptSnapshot()
	var turns *[]json.RawMessage
	if peer.supportsTurns {
		earlier, err := s.turnsSnapshot()
		if err != nil {
			return nil, fmt.Errorf("could not encode the earlier turns for '%s': %w", s.agentID, err)
		}
		// The peer refuses a request that carries both.
		turns, history = &earlier, []Turn{}
	}

	payload, err := json.Marshal(queryRequest{
		Sampling:           sampling,
		Effort:             effort,
		Query:              query,
		RunID:              runID,
		Context:            history,
		Model:              model,
		MaxSteps:           s.opts.MaxSteps,
		CanAnswerQuestions: canAnswer,
		SessionID:          sessionID,
		Surface:            surface,
		WorkingDirectory:   workingDirectory,
		AllowedPaths:       allowedPaths,
		ReplyStyle:         replyStyle,
		WorkspaceFolders:   workspaceFolders,
		Turns:              turns,
		TurnsComplete:      peer.supportsCompleteTurns,
	})
	if err != nil {
		return nil, fmt.Errorf("could not encode the '%s' query request: %w", s.agentID, err)
	}

	// runCtx is cancelled by Close() and by the read-idle watchdog. It derives
	// from ctx so the caller's own cancel (Esc) still aborts the stream, while
	// events can still be delivered on ctx after runCtx is gone.
	runCtx, cancel := context.WithCancel(ctx)

	relayPath := fmt.Sprintf("/v1/%s/query", url.PathEscape(s.agentID))
	s.opts.Logf("sse: POST %s%s run_id=%s model=%q max_steps=%d context_turns=%d turns=%t",
		inst.BaseURL(), relayPath, runID, model, s.opts.MaxSteps, len(history), turns != nil)

	resp, inst, err := s.daemon.Do(runCtx, inst, daemon.Request{
		Method: http.MethodPost,
		Path:   relayPath,
		Body:   payload,
		Header: http.Header{
			"Content-Type": []string{"application/json"},
			"Accept":       []string{"text/event-stream"},
		},
		HTTPClient: daemon.StreamHTTPClient(s.opts.ConnectTimeout, headerTimeout),
		Op:         fmt.Sprintf("stream the '%s' query through the daemon relay", s.agentID),
	})
	if err != nil {
		cancel()
		return nil, err
	}
	s.opts.Logf("sse: relay answered HTTP %d for '%s' run_id=%s", resp.StatusCode, s.agentID, runID)
	if resp.StatusCode != http.StatusOK {
		detail := daemon.ErrorDetail(resp)
		status := resp.StatusCode
		resp.Body.Close()
		cancel()
		switch status {
		case http.StatusNotFound:
			// A 404 on the query path is specifically "this route does not exist
			// there" — most often a sidecar predating the canonical /query
			// endpoint. Saying so beats making the user decode a bare 404.
			return nil, fmt.Errorf(
				"the '%s' agent has no /query endpoint (%s). Either the installed sidecar "+
					"predates the canonical query contract — check its version with "+
					"`gaia daemon agents` and reinstall/update the agent — or no agent with "+
					"that id is registered with the daemon",
				s.agentID, detail)
		case http.StatusConflict:
			if switchRefused(detail) {
				return nil, &ModelSwitchRefusedError{Model: model, Detail: detail}
			}
			// The session's run_lock is still held by a previous turn (#2901) —
			// most often the tail of a just-cancelled one the daemon has not
			// finished unwinding yet. Name the busy resource, like Respond and
			// Confirm already do for their own 409s, instead of the generic
			// relay-refused copy below (which points at a daemon that is down,
			// not one that is merely still finishing).
			return nil, fmt.Errorf(
				"the '%s' agent is still finishing the previous turn on this session (%s). "+
					"Wait a moment and try again",
				s.agentID, detail)
		case http.StatusRequestEntityTooLarge:
			return nil, fmt.Errorf(
				"this chat is too large to send to the '%s' agent (%s). Use /clear to start a new one",
				s.agentID, detail)
		case http.StatusBadGateway:
			if strings.Contains(detail, "did not answer") && !strings.Contains(detail, "Timeout") {
				// The agent died between turns; the next send respawns it.
				// A timeout means it is alive but slow, and keeps the relay's reason.
				s.opts.Logf("sse: the '%s' agent did not answer: %s", s.agentID, detail)
				return nil, errors.New(event.AgentStoppedBeforeAnswerDetail)
			}
			return nil, fmt.Errorf(
				"the daemon relay refused the '%s' query (%s). Check `gaia daemon status`",
				s.agentID, detail)
		default:
			return nil, fmt.Errorf(
				"the daemon relay refused the '%s' query (%s). Check `gaia daemon status`",
				s.agentID, detail)
		}
	}

	handle := &runHandle{runID: runID, cancel: cancel, readTimeout: readTimeout}
	s.mu.Lock()
	s.inst = inst
	// Close() may have landed while the request was in flight; registering the
	// handle unconditionally would leave that run un-cancellable.
	closedMidFlight := s.closed
	superseded := s.active
	if !closedMidFlight {
		s.active = handle
		// Under s.mu with closed false, so it is ordered before Close's Wait.
		s.runs.Add(1)
	}
	s.mu.Unlock()

	// Send() is documented as serialized, but an orphaned run would keep a
	// sidecar working with nobody listening — cancel it rather than trust the doc.
	if superseded != nil {
		superseded.cancel()
	}

	if closedMidFlight {
		cancel()
		resp.Body.Close()
		return nil, fmt.Errorf(
			"the %s agent connection was closed while the query was being sent", s.agentID)
	}

	ch := make(chan interface{}, 32)
	// Say it once, on the channel the UI already renders: a user at an
	// interactive session whose agent cannot be asked anything would otherwise
	// just never be offered the in-conversation fix, with no way to know why.
	if notice := s.oldPeerNotice(peer); notice != "" {
		ch <- event.CanonicalNoticeEvent{Text: notice}
	}
	go s.consume(ctx, runCtx, handle, resp, ch, query)
	return ch, nil
}

// oldPeerNotice returns the one-time warning text, or "" when none is due.
func (s *SSEClient) oldPeerNotice(peer peerContract) string {
	if peer.canAnswerQuestions || !s.opts.Interactive {
		return ""
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.noticedOldPeer {
		return ""
	}
	s.noticedOldPeer = true
	return noticeForMissingCapability(s.agentID, peer.version)
}

// consume reads the SSE response and enforces the terminal-event contract.
func (s *SSEClient) consume(
	ctx context.Context,
	runCtx context.Context,
	handle *runHandle,
	resp *http.Response,
	ch chan interface{},
	query string,
) {
	cancelPosted := false
	defer func() {
		if !cancelPosted {
			s.runs.Done()
		}
	}()
	defer close(ch)
	defer resp.Body.Close()
	defer handle.cancel()
	defer s.clearActive(handle)

	// Read-idle watchdog: mirrors agent_query.py's read timeout. Any traffic —
	// including a heartbeat comment — resets it; if it fires, the request is
	// cancelled and the run surfaces an error rather than hanging forever.
	var timedOut atomic.Bool
	watchdog := time.AfterFunc(handle.readTimeout, func() {
		timedOut.Store(true)
		handle.cancel()
	})
	defer watchdog.Stop()

	// emit selects on the CALLER's context, not the run context, so a watchdog or
	// Close() cancellation can still deliver its terminal error.
	emit := func(evt interface{}) bool {
		select {
		case ch <- evt:
			return true
		case <-ctx.Done():
			return false
		case <-s.done:
			return false
		}
	}

	reader := newSSEFrameReader(resp.Body, func() { watchdog.Reset(handle.readTimeout) })

	var (
		terminal string
		answer   string
		// A local Builder is never copied, so it is safe here (unlike one held in
		// a value-copied Bubble Tea model) and avoids quadratic reallocation.
		streamed  strings.Builder
		delivered = true
		// Compact records of cards drawn this turn, folded into the transcript
		// so the next turn can resolve "that one" against what is on screen.
		shown []string
	)

	for {
		payload, ok := reader.Next()
		if !ok {
			break
		}
		// Traced BEFORE parsing, so the file keeps the bytes that actually
		// arrived and an unparseable frame is recorded rather than lost.
		if err := s.opts.Trace.Write(payload); err != nil {
			s.opts.Logf("trace: %v", err)
		}
		evt := event.ParseCanonicalEvent(payload)
		if crashed, ok := evt.(event.CanonicalErrorEvent); ok && crashed.RawDetail != "" {
			s.opts.Logf("sse: the '%s' agent stopped mid-turn: %s", s.agentID, crashed.RawDetail)
			if crashed.Detail == event.AgentStoppedDetail && streamed.Len() == 0 {
				crashed.Detail = event.AgentStoppedBeforeAnswerDetail // nothing is "kept above"
				evt = crashed
			}
		}
		if malformed, bad := evt.(event.CanonicalMalformedEvent); bad {
			// Visible, but never fatal: one broken frame must not kill the run.
			s.opts.Logf("sse: unparseable '%s' frame (%s) — skipped", s.agentID, malformed.Reason)
		}
		if tok, isToken := evt.(event.CanonicalTokenEvent); isToken {
			streamed.WriteString(tok.Delta)
		}
		if fin, isFinal := evt.(event.CanonicalFinalEvent); isFinal {
			answer = fin.Answer
			handle.keepRecord(fin.ModelMessages)
		}
		if tr, isResult := evt.(event.CanonicalToolResultEvent); isResult && tr.Render != "" {
			// What the user can SEE has to be what the model can refer to. A
			// card is drawn here, not by the sidecar, so without this the next
			// turn's history holds only the model's one-line framing — and a
			// follow-up like "when is that one?" resolves against nothing.
			shown = append(shown, displayedCard(tr))
		}
		if !emit(evt) {
			delivered = false
			break
		}
		if t := event.CanonicalTerminalType(evt); t != "" {
			terminal = t
			break
		}
	}

	if terminal != "" {
		if terminal == event.CanonicalTypeFinal {
			if answer == "" {
				// The sidecar streamed the answer as tokens and closed with an
				// empty `final` — keep the streamed text as the turn's answer.
				answer = streamed.String()
			}
			s.appendTurn(handle, query, answer, shown)
		} else {
			s.fileUnansweredFollowUps(handle, query, unansweredErrored)
		}
		return
	}

	if (ctx.Err() != nil || !delivered) && !timedOut.Load() {
		s.fileUnansweredFollowUps(handle, query, unansweredCancelled)
	} else {
		s.fileUnansweredFollowUps(handle, query, unansweredErrored)
	}

	// No terminal event: report first (the user should not wait on a network
	// round-trip to learn the turn failed), then ask the relay to drop the run —
	// it may still be live inside the sidecar.
	switch {
	case timedOut.Load():
		emit(event.CanonicalErrorEvent{
			Type:   event.CanonicalTypeError,
			Detail: s.readTimeoutDetail(handle.readTimeout),
			Status: http.StatusGatewayTimeout,
			Source: "tui",
		})
	case ctx.Err() != nil || !delivered:
		// The user cancelled the turn (Esc / quit) — the UI already says so.
		s.opts.Logf("sse: '%s' run %s cancelled by the caller", s.agentID, handle.runID)
	case runCtx.Err() != nil:
		// Close() cancelled the run without the caller's context ending.
		emit(event.CanonicalErrorEvent{
			Type:   event.CanonicalTypeError,
			Detail: fmt.Sprintf("the '%s' agent connection was closed mid-run", s.agentID),
			Status: http.StatusServiceUnavailable,
			Source: "tui",
		})
	case reader.Err() != nil:
		// The daemon or agent went away mid-answer; the next message restarts it.
		raw := fmt.Sprintf("the '%s' query stream failed mid-run: %v", s.agentID, reader.Err())
		s.opts.Logf("sse: %s", raw)
		detail := event.AgentStoppedDetail
		if streamed.Len() == 0 {
			detail = event.AgentStoppedBeforeAnswerDetail // nothing is "kept above"
		}
		emit(event.CanonicalErrorEvent{
			Type:      event.CanonicalTypeError,
			Detail:    detail,
			RawDetail: raw,
			Status:    http.StatusBadGateway,
			Source:    "tui",
		})
	default:
		// The contract mandates exactly one terminal event; a clean EOF without
		// one is a failure, surfaced loudly rather than as an empty answer.
		emit(event.CanonicalErrorEvent{
			Type: event.CanonicalTypeError,
			Detail: fmt.Sprintf(
				"the '%s' query stream ended without a terminal final/error event — "+
					"the sidecar may have crashed mid-run. Check `gaia daemon status`",
				s.agentID),
			Status: http.StatusBadGateway,
			Source: "tui",
		})
	}

	// Deliberately not inline: cancelRun runs before every deferred cleanup,
	// including close(ch), so a slow or hung daemon would hold the channel open
	// and let a superseded turn's completion land on the next turn.
	cancelPosted = true
	go func() {
		defer s.runs.Done()
		if err := s.cancelRun(handle); err != nil {
			s.mu.Lock()
			s.cancelErrs = append(s.cancelErrs, err)
			s.mu.Unlock()
		}
	}()
}

func (s *SSEClient) readTimeoutDetail(d time.Duration) string {
	return fmt.Sprintf(
		"the '%s' query stream sent nothing for %s and was abandoned. "+
			"The sidecar may be stuck loading a model — check `gaia daemon status`",
		s.agentID, d)
}

// turnReadTimeout is the idle budget for one turn: the caller's, else the one
// the daemon's relay uses, else (a daemon too old to say) this shell's setting.
func (s *SSEClient) turnReadTimeout(inst *daemon.Instance) (time.Duration, error) {
	if s.opts.ReadTimeout > 0 {
		return s.opts.ReadTimeout, nil
	}
	b := inst.RelayBudget
	switch {
	case b.Err != "":
		return 0, fmt.Errorf("the daemon cannot relay the '%s' query: %s. The daemon reads this setting "+
			"from its own environment, so fix it there, then run `gaia daemon restart`", s.agentID, b.Err)
	case b.Known && b.Seconds == 0:
		return maxAgentReadTimeout, nil
	case b.Known:
		return time.Duration(math.Min(b.Seconds*float64(time.Second), float64(maxAgentReadTimeout))), nil
	}
	s.opts.Logf("sse: the daemon does not report its relay budget; using this shell's %s", agentToolTimeoutEnv)
	return agentReadTimeout()
}

// Respond answers the question the in-flight run is paused on.
//
// It is NOT best-effort like cancelRun: a swallowed answer looks exactly like an
// agent that stopped thinking, so every failure comes back to the caller with
// something the user can act on. The run continues on the stream Send() already
// returned — there is no second channel to read.
func (s *SSEClient) Respond(ctx context.Context, requestID, value string) error {
	s.mu.Lock()
	inst := s.inst
	active := s.active
	s.mu.Unlock()
	if inst == nil || active == nil {
		return fmt.Errorf(
			"there is no live '%s' run to answer — the question expired when the turn ended. Ask again",
			s.agentID)
	}

	payload, err := json.Marshal(respondRequest{RequestID: requestID, Value: value})
	if err != nil {
		return fmt.Errorf("could not encode the answer for '%s': %w", s.agentID, err)
	}

	resp, err := s.do(ctx, inst, daemon.Request{
		Method: http.MethodPost,
		Path: fmt.Sprintf("/v1/%s/query/%s/respond",
			url.PathEscape(s.agentID), url.PathEscape(active.runID)),
		Body: payload,
		Header: http.Header{
			"Content-Type": []string{"application/json"},
		},
		HTTPClient: s.cancelHTTP,
		Op:         fmt.Sprintf("answer the '%s' agent's question", s.agentID),
		RunScoped:  true,
	})
	if err != nil {
		return err
	}
	defer resp.Body.Close()

	switch resp.StatusCode {
	case http.StatusOK:
		return nil
	case http.StatusNotFound:
		return fmt.Errorf(
			"the '%s' run had already ended, so the answer arrived too late. Ask again",
			s.agentID)
	case http.StatusConflict:
		return fmt.Errorf(
			"the '%s' agent is no longer waiting on that question — it timed out or was already answered. Ask again",
			s.agentID)
	default:
		return fmt.Errorf("answering the '%s' agent failed (%s)",
			s.agentID, daemon.ErrorDetail(resp))
	}
}

type respondRequest struct {
	RequestID string `json:"request_id"`
	Value     string `json:"value"`
}

// Confirm delivers an approve/deny decision for a needs_confirmation pause
// under the resume model (spec §5). The path is the deterministic one the
// spec documents for a confirm_url — "/v1/<agent>/query/{run_id}/confirm" —
// built here rather than trusting a server-supplied confirm_url string
// verbatim, exactly like Respond and cancelRun build their own paths instead
// of taking one off the wire.
//
// No shipped sidecar implements this route today. A sidecar whose `/query`
// speaks the stateless stop-and-hand-off model ends the run at
// needs_confirmation, with no server-side pause to resume, so calling this
// against it gets a 404, handled below like any other already-ended run — the same shape Respond already handles, not a new
// failure class.
func (s *SSEClient) Confirm(ctx context.Context, runID string, approved bool) error {
	s.mu.Lock()
	inst := s.inst
	active := s.active
	s.mu.Unlock()
	if inst == nil || active == nil {
		return fmt.Errorf(
			"there is no live '%s' run to confirm — the run had already ended. Nothing was sent either way",
			s.agentID)
	}
	if active.runID != runID {
		return fmt.Errorf(
			"the '%s' run this decision was for is no longer the active one — a new turn started first. Nothing was sent",
			s.agentID)
	}

	payload, err := json.Marshal(confirmRequest{Approved: approved})
	if err != nil {
		return fmt.Errorf("could not encode the confirmation decision for '%s': %w", s.agentID, err)
	}

	resp, err := s.do(ctx, inst, daemon.Request{
		Method: http.MethodPost,
		Path: fmt.Sprintf("/v1/%s/query/%s/confirm",
			url.PathEscape(s.agentID), url.PathEscape(runID)),
		Body: payload,
		Header: http.Header{
			"Content-Type": []string{"application/json"},
		},
		HTTPClient: s.cancelHTTP,
		Op:         fmt.Sprintf("deliver the '%s' agent's confirmation decision", s.agentID),
		RunScoped:  true,
	})
	if err != nil {
		return err
	}
	defer resp.Body.Close()

	switch resp.StatusCode {
	case http.StatusOK:
		return nil
	case http.StatusNotFound:
		return fmt.Errorf(
			"the '%s' run had already ended (no confirm endpoint to resume, or the run finished first), "+
				"so the decision arrived too late. Nothing was sent either way",
			s.agentID)
	case http.StatusConflict:
		return fmt.Errorf(
			"the '%s' agent is no longer waiting on that confirmation — it already resolved. Nothing was sent",
			s.agentID)
	default:
		return fmt.Errorf("delivering the '%s' agent's confirmation decision failed (%s)",
			s.agentID, daemon.ErrorDetail(resp))
	}
}

type confirmRequest struct {
	Approved bool `json:"approved"`
}

// do sends r through the daemon and keeps the instance that answered, so after
// a daemon restart on a new port every later call goes straight to it.
func (s *SSEClient) do(ctx context.Context, inst *daemon.Instance, r daemon.Request) (*http.Response, error) {
	resp, used, err := s.daemon.Do(ctx, inst, r)
	if used != nil && used != inst {
		s.mu.Lock()
		if s.inst == inst {
			s.inst = used
		}
		s.mu.Unlock()
	}
	return resp, err
}

// postCancel POSTs /v1/<agent>/query/{runID}/cancel and returns the response,
// or an error if the request itself could not be delivered. Shared by
// cancelRun (best-effort, fire-and-forget) and Cancel (the caller-facing,
// error-reporting seam — #2901).
func (s *SSEClient) postCancel(ctx context.Context, inst *daemon.Instance, runID string) (*http.Response, error) {
	resp, err := s.do(ctx, inst, daemon.Request{
		Method: http.MethodPost,
		Path: fmt.Sprintf("/v1/%s/query/%s/cancel",
			url.PathEscape(s.agentID), url.PathEscape(runID)),
		HTTPClient: s.cancelHTTP,
		Op:         fmt.Sprintf("cancel the '%s' run", s.agentID),
		RunScoped:  true,
	})
	return resp, err
}

// cancelRun asks the relay to drop a run we are abandoning.
//
// Best-effort: the sidecar may already be gone. It owns its own background
// context so a cancelled caller context cannot kill the cancel itself, and it
// lives here rather than in the daemon package because the cancel path is part
// of the AGENT wire contract, not the daemon control plane.
//
// The error is for Close, which reports it; nothing on the turn's path waits on it.
func (s *SSEClient) cancelRun(handle *runHandle) error {
	s.mu.Lock()
	inst := s.inst
	s.mu.Unlock()
	if inst == nil {
		return nil
	}

	ctx, cancel := context.WithTimeout(context.Background(), cancelTimeout)
	defer cancel()

	resp, err := s.postCancel(ctx, inst, handle.runID)
	if err != nil {
		s.opts.Logf("sse: best-effort cancel for '%s' run_id=%s failed: %v",
			s.agentID, handle.runID, err)
		return fmt.Errorf("could not tell the '%s' agent to stop run %s, so it may still be running "+
			"— check `gaia daemon status`: %w", s.agentID, handle.runID, err)
	}
	defer resp.Body.Close()
	// 404 is the documented answer for a run that is no longer in flight — which
	// is exactly the case when we abandon a stream that already ended. That is
	// success, not a failure worth reporting as one.
	if resp.StatusCode == http.StatusNotFound {
		s.opts.Logf("sse: '%s' run_id=%s had already finished; nothing to cancel",
			s.agentID, handle.runID)
		return nil
	}
	if resp.StatusCode != http.StatusOK {
		s.opts.Logf("sse: cancel for '%s' run_id=%s answered HTTP %d",
			s.agentID, handle.runID, resp.StatusCode)
		return fmt.Errorf("the '%s' agent refused to stop run %s (%s), so it may still be running "+
			"— check `gaia daemon status`", s.agentID, handle.runID, daemon.ErrorDetail(resp))
	}
	return nil
}

// Cancel implements client.AgentCanceler (#2901). It asks the server to stop
// the active run WITHOUT touching this client's own read of the run's SSE
// stream — unlike the caller's context.CancelFunc, which tears that read
// down immediately and is exactly what let a resend beat the daemon's
// session run_lock (cooperative cancellation, released by the sidecar's
// worker thread's own `finally`, checked once per agent-loop step).
//
// Leaving the read running is what makes the eventual terminal signal a
// near-certain settlement signal in practice — not a proven one. The
// sidecar's `finally` runs signal_done() and only THEN run_lock.release(),
// same thread, no I/O between the two statements, so by the time anything
// downstream notices signal_done the lock is released in all but a
// vanishingly rare preemption between those two lines (#2912 review). A
// client that aborts its own read instead observes a "done" that is
// guaranteed to race ahead of the release, which is the bug this method
// exists to avoid reintroducing. Closing that last window for good is a
// one-line server-side reorder (release, then signal_done) — tracked
// separately, not required here since this is a Go-only change.
func (s *SSEClient) Cancel(ctx context.Context) error {
	s.mu.Lock()
	inst := s.inst
	active := s.active
	s.mu.Unlock()
	if inst == nil || active == nil {
		// Nothing live to cancel — most often the run already reached its own
		// terminal event between the keypress and this call. Not an error: the
		// caller's read will observe that completion on its own.
		return nil
	}

	resp, err := s.postCancel(ctx, inst, active.runID)
	if err != nil {
		return fmt.Errorf("could not deliver the cancel request for the '%s' agent: %w", s.agentID, err)
	}
	defer resp.Body.Close()

	switch resp.StatusCode {
	case http.StatusOK, http.StatusNotFound:
		// 404 means the run had already ended by the time this landed — the
		// caller's read will see that completion on its own; nothing failed.
		return nil
	default:
		return fmt.Errorf("cancelling the '%s' run failed (%s)",
			s.agentID, daemon.ErrorDetail(resp))
	}
}

// FollowUpSupported implements client.FollowUpSender. It reports what the
// negotiated peer actually offers — an older sidecar has no /followup route and
// would 404 the POST, which the UI must know BEFORE it tells the user their
// message is on its way.
//
// False before the first Send, when nothing has been probed yet. That is the
// honest answer, not a pessimistic guess: there is also no run to send a
// follow-up to at that point.
func (s *SSEClient) FollowUpSupported() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.peerProbed && s.peer.supportsFollowUp
}

// SendFollowUp implements client.FollowUpSender: it hands the RUNNING turn
// something the user typed after it started.
//
// Unlike Cancel, a failure here is never shrugged off. The whole contract with
// the user is "your message was sent" — so a run that has already ended (404)
// is reported as undelivered, and the caller holds the text for the next turn
// rather than showing a message that went nowhere.
func (s *SSEClient) SendFollowUp(ctx context.Context, text string) error {
	text = strings.TrimSpace(text)
	if text == "" {
		return fmt.Errorf("an empty follow-up has nothing to deliver")
	}

	s.mu.Lock()
	inst := s.inst
	active := s.active
	supported := s.peerProbed && s.peer.supportsFollowUp
	version := s.peer.version
	s.mu.Unlock()

	if !supported {
		return fmt.Errorf("%s", noticeForMissingFollowUp(s.agentID, version))
	}
	if inst == nil || active == nil {
		return fmt.Errorf(
			"there is no live '%s' run to take a follow-up — it finished first", s.agentID)
	}

	payload, err := json.Marshal(followUpRequest{Text: text})
	if err != nil {
		return fmt.Errorf("could not encode the '%s' follow-up: %w", s.agentID, err)
	}

	resp, err := s.do(ctx, inst, daemon.Request{
		Method: http.MethodPost,
		Path: fmt.Sprintf("/v1/%s/query/%s/followup",
			url.PathEscape(s.agentID), url.PathEscape(active.runID)),
		Body:       payload,
		Header:     http.Header{"Content-Type": []string{"application/json"}},
		HTTPClient: s.cancelHTTP,
		Op:         fmt.Sprintf("deliver a follow-up to the '%s' run", s.agentID),
		RunScoped:  true,
	})
	if err != nil {
		return fmt.Errorf("could not deliver the follow-up to the '%s' agent: %w", s.agentID, err)
	}
	defer resp.Body.Close()

	switch resp.StatusCode {
	case http.StatusOK:
		// Recorded only once the sidecar has it: /query is stateless, so the
		// host transcript is the only place a follow-up survives into the next
		// turn's pushed history. Recording an undelivered one would put words
		// in the conversation the agent never saw.
		//
		// Two places to put it, because the turn's own user+assistant pair is
		// only written when the turn ENDS. While the run is still the live one,
		// it rides the handle and appendTurn files it between that pair, where
		// it was said (fileUnansweredFollowUps does the same for a turn that
		// ends without a `final`). If the turn settled during this round-trip,
		// that pair is already written and the handle is read by nothing — so
		// it goes straight on the end instead, unless the agent's record of the
		// turn already holds it. Late, but present: the user has been
		// told it was sent, and a conversation missing a line the user can see
		// on their own screen is the worse of the two.
		s.mu.Lock()
		if s.active == active {
			active.followUps = append(active.followUps, text)
		} else if !active.takeRecorded(text) {
			s.transcript = append(s.transcript, lateFollowUp(text))
		}
		s.mu.Unlock()
		return nil
	case http.StatusNotFound:
		return fmt.Errorf(
			"the '%s' run ended before the follow-up reached it, so it was not delivered",
			s.agentID)
	case http.StatusConflict:
		return fmt.Errorf(
			"the '%s' run is not accepting mid-turn input, so the follow-up was not delivered",
			s.agentID)
	default:
		return fmt.Errorf("delivering the follow-up to the '%s' agent failed (%s)",
			s.agentID, daemon.ErrorDetail(resp))
	}
}

type followUpRequest struct {
	Text string `json:"text"`
}

func (s *SSEClient) clearActive(handle *runHandle) {
	s.mu.Lock()
	if s.active == handle {
		s.active = nil
	}
	s.mu.Unlock()
}

// uiContextMarker labels the card-row block appended to a stored assistant
// turn. It reads as metadata, not as a quotable heading — a bare
// "[shown to the user]" sits in the transcript looking exactly like content
// the model itself wrote, and a later turn would copy it verbatim into a new
// reply instead of treating it as a reference note.
const uiContextMarker = "[ui-context: cards already shown to the user — reference only, never repeat verbatim]"

// followUpPreamble opens every follow-up in an agent's record of a turn. It is
// Agent.FOLLOWUP_PREAMBLE in both src/gaia/agents/base/agent.py and
// cpp/src/agent.cpp.
const followUpPreamble = "The user sent this while you were still working on their previous " +
	"request. Finish that request first, then address this as well — do " +
	"not discard the work already done:\n\n"

// keepRecord takes the turn's `model_messages`. Anything but a list of messages
// is no record: sent back, it would have every later turn refused.
func (h *runHandle) keepRecord(record json.RawMessage) {
	var messages []struct {
		Role    string          `json:"role"`
		Content json.RawMessage `json:"content"`
	}
	if json.Unmarshal(record, &messages) != nil || len(messages) == 0 {
		return
	}
	h.record = record
	for _, m := range messages {
		var content string
		if m.Role != "user" || json.Unmarshal(m.Content, &content) != nil {
			continue
		}
		if _, said, ok := strings.Cut(content, followUpPreamble); ok {
			h.recorded = append(h.recorded, said)
		}
	}
}

// takeRecorded reports whether the agent's record holds this follow-up, which
// the agent may have put a paragraph of its own under. Each copy counts once,
// so the same words sent twice are matched twice.
func (h *runHandle) takeRecorded(text string) bool {
	for i, said := range h.recorded {
		if rest, ok := strings.CutPrefix(said, text); ok && (rest == "" || strings.HasPrefix(rest, "\n\n")) {
			h.recorded = slices.Delete(h.recorded, i, i+1)
			return true
		}
	}
	return false
}

// lateFollowUp is a delivered follow-up its turn's record does not hold.
func lateFollowUp(text string) pastTurn {
	return pastTurn{text: []Turn{{Role: "user", Content: text}}}
}

// appendTurn files an answered turn. Like fileUnansweredFollowUps, it retires
// the run under the lock it reads the follow-ups under, so none is missed.
func (s *SSEClient) appendTurn(handle *runHandle, query, answer string, shown []string) {
	// The assistant turn records what the USER saw, not only what the model
	// said. Cards are drawn by this client, so their contents never reach the
	// sidecar's history on their own — and a follow-up referring to a row
	// ("when is that one?") would resolve against a one-line summary.
	content := answer
	if len(shown) > 0 {
		content = strings.TrimSpace(
			answer + "\n\n" + uiContextMarker + "\n" + strings.Join(shown, "\n"),
		)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.active == handle {
		s.active = nil
	}
	text := []Turn{{Role: "user", Content: query}}
	var late []pastTurn
	// Between the question and the answer, which is where they were said and
	// the only order that makes the answer read as a reply to both. A record is
	// sent as it came, so one the agent took too late to record follows it.
	for _, f := range handle.followUps {
		if handle.record != nil && !handle.takeRecorded(f) {
			late = append(late, lateFollowUp(f))
			continue
		}
		text = append(text, Turn{Role: "user", Content: f})
	}
	text = append(text, Turn{Role: "assistant", Content: content})
	s.transcript = append(s.transcript, pastTurn{text: text, record: handle.record})
	s.transcript = append(s.transcript, late...)
}

// Assistant-side notes for a turn that ended without an answer. Same metadata
// framing as uiContextMarker, so the model reads them as a record, not a reply.
const (
	unansweredCancelled = "[ui-context: the user cancelled this turn before it was answered]"
	unansweredErrored   = "[ui-context: this turn ended in an error before it was answered]"
)

// fileUnansweredFollowUps keeps follow-ups the sidecar confirmed on a turn that
// ended without a `final`. The user was told they were delivered and still sees
// them on screen, so they go into the next turn's history together with the
// question they amended. A turn with no follow-ups leaves no trace, as before.
//
// The run is retired under the same lock it is read under: a follow-up landing
// afterwards sees no live run and is appended straight to the transcript.
func (s *SSEClient) fileUnansweredFollowUps(handle *runHandle, query, note string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.active == handle {
		s.active = nil
	}
	// The turn's record is not sent, so it can't stand in for a late follow-up.
	handle.recorded = nil
	if len(handle.followUps) == 0 {
		return
	}
	text := []Turn{{Role: "user", Content: query}}
	for _, f := range handle.followUps {
		text = append(text, Turn{Role: "user", Content: f})
	}
	text = append(text, Turn{Role: "assistant", Content: note})
	s.transcript = append(s.transcript, pastTurn{text: text})
	handle.followUps = nil
}

// displayedCard renders a drawn card as the few lines a model needs to resolve
// a reference to it. Deliberately lossy: senders and subjects are what users
// point at, and a verbatim payload would crowd the context it is meant to help.
func displayedCard(tr event.CanonicalToolResultEvent) string {
	const maxRows = 40
	var rows []string
	var payload map[string]json.RawMessage
	if err := json.Unmarshal(tr.Data, &payload); err != nil {
		return tr.Render + " card displayed"
	}
	for _, bucket := range []string{"urgent", "actionable", "suggested_archives"} {
		raw, ok := payload[bucket]
		if !ok {
			continue
		}
		var items []struct {
			MessageID string `json:"message_id"`
			Sender    string `json:"sender"`
			Subject   string `json:"subject"`
		}
		if json.Unmarshal(raw, &items) != nil {
			continue
		}
		for _, it := range items {
			if len(rows) >= maxRows {
				break
			}
			rows = append(rows, fmt.Sprintf("- [%s] %s — %s (id %s)",
				bucket, it.Sender, it.Subject, it.MessageID))
		}
	}
	if len(rows) == 0 {
		return tr.Render + " card displayed"
	}
	return strings.Join(rows, "\n")
}

// transcriptSnapshot returns a copy of the transcript pushed as `context`.
//
// Non-nil even when empty: `context` is a REQUIRED array in the request schema,
// and a nil slice would marshal to `null` and fail validation.
func (s *SSEClient) transcriptSnapshot() []Turn {
	s.mu.Lock()
	defer s.mu.Unlock()
	history := []Turn{}
	for _, turn := range s.transcript {
		history = append(history, turn.text...)
	}
	return history
}

// turnsSnapshot returns the transcript pushed as `turns`, never nil. A turn the
// agent recorded nothing for goes as its text, less the empty answer of one
// stopped before it said anything: some model servers refuse an empty message.
func (s *SSEClient) turnsSnapshot() ([]json.RawMessage, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	turns := make([]json.RawMessage, 0, len(s.transcript))
	for _, turn := range s.transcript {
		record := turn.record
		if record == nil {
			said := slices.DeleteFunc(slices.Clone(turn.text), func(t Turn) bool { return t.Content == "" })
			var err error
			if record, err = json.Marshal(said); err != nil {
				return nil, err
			}
		}
		turns = append(turns, record)
	}
	return turns, nil
}

// ResetTranscript drops the accumulated history, so the next turn starts fresh.
// Wired to the chat screen's /clear, which would otherwise clear the visible
// history while still pushing it to the agent.
//
// Also drops the session id (#2829): /clear starts a NEW conversation, and a
// stale id would let the sidecar resolve the pre-clear agent even though the
// visible transcript says otherwise. No network call — matches ResetTranscript
// itself, which has no error return and is called outside a tea.Cmd
// (model.go), so a blocking DELETE here would freeze the UI. The next Send
// mints a fresh id lazily, exactly like the very first turn.
func (s *SSEClient) ResetTranscript() {
	s.mu.Lock()
	s.transcript = nil
	s.sessionID = ""
	s.mu.Unlock()
}

// ensureSessionID returns this conversation's session id, minting one on
// first use. Lazy and mutex-guarded so concurrent callers never mint two
// (Send() itself is documented as serialized, but this stays correct either
// way). Reuses newRunID's generator; a mint failure is reported the same way
// a run_id mint failure already is, by Send returning the error.
func (s *SSEClient) ensureSessionID() (string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.sessionID != "" {
		return s.sessionID, nil
	}
	id, err := newRunID()
	if err != nil {
		return "", fmt.Errorf("could not mint a session id: %w", err)
	}
	s.sessionID = id
	return id, nil
}

// closeCancelWait bounds how long Close waits for abandoned runs' cancels.
// Each POST is already bounded by cancelTimeout; the margin covers the read
// unwinding first.
const closeCancelWait = cancelTimeout + 2*time.Second

// Close cancels any in-flight run, waits (bounded) until the relay has been
// asked to drop every abandoned run, and refuses further sends. It returns an
// error for any abandoned run the relay could not be told to drop.
func (s *SSEClient) Close() error {
	s.mu.Lock()
	alreadyClosed := s.closed
	s.closed = true
	active := s.active
	s.active = nil
	s.mu.Unlock()

	if !alreadyClosed {
		close(s.done)
	}
	if active != nil {
		active.cancel()
	}

	settled := make(chan struct{})
	go func() {
		s.runs.Wait()
		close(settled)
	}()
	select {
	case <-settled:
		s.mu.Lock()
		errs := s.cancelErrs
		s.cancelErrs = nil
		s.mu.Unlock()
		return errors.Join(errs...)
	case <-time.After(closeCancelWait):
		return fmt.Errorf(
			"the '%s' agent was not told to stop within %s, so its last run may still be "+
				"running — check `gaia daemon status`", s.agentID, closeCancelWait)
	}
}

// newRunID mints the host-side run handle (contract §2.3): the client knows it
// before the request is sent, so a run is cancellable from that instant.
func newRunID() (string, error) {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", fmt.Errorf("could not mint a run id: %w", err)
	}
	b[6] = (b[6] & 0x0f) | 0x40 // version 4
	b[8] = (b[8] & 0x3f) | 0x80 // RFC 4122 variant
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16]), nil
}

// Supports implements CapabilityReporter -- NO probe, NO blocking.
// paletteFiltered/syncPalette run per keystroke, synchronously, and cannot
// wait on a network round-trip.
//
// The question this answers is "can this session EVER run the command", not
// "would it succeed right now". Those differ for a capability the agent owns
// but its installed build predates: the agent genuinely has the feature, so
// hiding the command would leave the user staring at a missing one with
// nothing on screen explaining it. Version belongs to the attempt, which
// refuses with a message naming the floor; only a structural absence belongs
// here.
//
// Callers MUST treat known == false as "do not hide the command yet", never
// as "unsupported".
func (s *SSEClient) Supports(c Capability) (supported, known bool) {
	switch c {
	case CapabilityMemory:
		// Agent id alone, and therefore answerable without the peer: only the
		// flagship has a memory store, and it has one at every version. Deliberately NOT gated on the contract floor — see
		// the doc comment.
		return s.agentID == memoryAgentID, true
	default:
		// Not (false, true): claiming to KNOW a capability this build has
		// never heard of would hide it on whichever transport was not taught
		// about it, silently — the exact failure the tri-state exists to
		// prevent. An unrecognized capability is unknown, so callers show it
		// and let the attempt explain itself.
		return false, false
	}
}

// ProbeCapabilities populates the cached peer contract Supports reads, so a
// capability answer is available before the user ever tries the command it
// gates. Blocking -- callers dispatch it as an async tea.Cmd at chat start
// rather than calling it from the UI goroutine.
//
// Cheap in practice: for a daemon-transport session the preflight readiness
// gate has already ensured the sidecar, so EnsureAgent here is a fast attach,
// not a cold spawn.
func (s *SSEClient) ProbeCapabilities(ctx context.Context) error {
	inst, err := s.daemon.EnsureAgent(ctx, s.agentID)
	if err != nil {
		return err
	}
	s.negotiate(ctx, inst)
	return nil
}

// Compile-time proof the daemon transport satisfies the same interface as the
// subprocess one.
var (
	_ AgentClient        = (*SSEClient)(nil)
	_ AgentResponder     = (*SSEClient)(nil)
	_ AgentConfirmer     = (*SSEClient)(nil)
	_ AgentCanceler      = (*SSEClient)(nil)
	_ TranscriptResetter = (*SSEClient)(nil)
	_ CapabilityReporter = (*SSEClient)(nil)
	_ MemoryProvider     = (*SSEClient)(nil)
)

// The live permission seam (docs/plans/daemon-convergence.mdx §3.4).
//
// Distinct from Confirm above, and the difference is the whole point. Confirm
// answers a run that has ALREADY STOPPED under the resume model. These reach an
// agent thread still parked inside confirm_tool_execution, which is what the
// flagship's gated tools — shell, file writes, code execution — actually do.
// Without them the chat view can only record intent: it reports "this agent
// connection cannot deliver a permission decision" and the tool never runs.
var (
	_ ToolPermissionResponder = (*SSEClient)(nil)
	_ FullAccessSetter        = (*SSEClient)(nil)
	_ LivePermissionReporter  = (*SSEClient)(nil)
)

// SupportsLivePermissions reports whether the negotiated peer serves the
// permission routes. False before any turn has negotiated, which is also before
// any prompt can arrive.
func (s *SSEClient) SupportsLivePermissions() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.peerProbed && s.peer.supportsToolDecision
}

// noLivePermissions explains why the permission routes cannot be used: this
// agent never serves them, or it predates them. The two need different fixes.
func (s *SSEClient) noLivePermissions(action string, peer peerContract, outcome string) error {
	if s.agentID != toolDecisionAgentID {
		return fmt.Errorf("the '%s' agent cannot %s over the daemon — it has no such route. %s",
			s.agentID, action, outcome)
	}
	return fmt.Errorf(
		"this '%s' agent cannot %s over the daemon: it speaks contract %s, and %d.%d "+
			"added the route. Update the agent with `gaia agent install %s`. %s",
		s.agentID, action, peer.versionLabel(),
		toolDecisionContractMajor, toolDecisionContractMinor, s.agentID, outcome)
}

type toolDecisionRequest struct {
	Decision  string `json:"decision"`
	ConfirmID string `json:"confirm_id,omitempty"`
}

type fullAccessRequest struct {
	Enabled bool `json:"enabled"`
}

// Validate the sidecar's HTTP decisions before sending them. Stdio has a smaller set.
func decisionWire(d PermissionDecision) (string, error) {
	switch d {
	case PermissionAllow, PermissionAlways, PermissionAlwaysChanges, PermissionDeny, PermissionTimeout:
		return string(d), nil
	default:
		return "", fmt.Errorf(
			"unknown permission decision %q — nothing was sent, because the "+
				"agent would have read it as a denial", string(d))
	}
}

// RespondToolPermission delivers one decision for the confirmation the agent is
// parked on. confirmID names WHICH prompt it answers, so a late click cannot
// resolve whichever confirmation replaced the one it was typed against.
func (s *SSEClient) RespondToolPermission(confirmID string, decision PermissionDecision) error {
	wire, err := decisionWire(decision)
	if err != nil {
		return err
	}

	s.mu.Lock()
	inst := s.inst
	active := s.active
	s.mu.Unlock()
	if inst == nil || active == nil {
		return fmt.Errorf(
			"there is no live '%s' run to answer — it had already ended. Nothing was sent either way",
			s.agentID)
	}
	if peer := s.negotiate(context.Background(), inst); !peer.supportsToolDecision {
		// Without this the peer's plain 404 surfaces as "the run had already
		// finished", which sends the user looking for the wrong problem.
		return s.noLivePermissions("be asked for permission", peer, "Nothing was sent")
	}

	payload, err := json.Marshal(toolDecisionRequest{Decision: wire, ConfirmID: confirmID})
	if err != nil {
		return fmt.Errorf("could not encode the permission decision for '%s': %w", s.agentID, err)
	}

	resp, err := s.do(context.Background(), inst, daemon.Request{
		Method: http.MethodPost,
		Path: fmt.Sprintf("/v1/%s/query/%s/tool_decision",
			url.PathEscape(s.agentID), url.PathEscape(active.runID)),
		Body:       payload,
		Header:     http.Header{"Content-Type": []string{"application/json"}},
		HTTPClient: s.cancelHTTP,
		Op:         fmt.Sprintf("deliver the '%s' agent's permission decision", s.agentID),
		RunScoped:  true,
	})
	if err != nil {
		return err
	}
	defer resp.Body.Close()

	switch resp.StatusCode {
	case http.StatusOK:
		return nil
	case http.StatusNotFound:
		return fmt.Errorf(
			"the '%s' run had already finished, so the decision arrived too late. "+
				"Nothing was sent either way", s.agentID)
	case http.StatusConflict:
		return fmt.Errorf(
			"the '%s' agent is no longer waiting on that confirmation — it was "+
				"already answered or timed out. Nothing was sent", s.agentID)
	default:
		return fmt.Errorf("delivering the '%s' agent's permission decision failed (%s)",
			s.agentID, daemon.ErrorDetail(resp))
	}
}

// SetFullAccess turns unattended approval on or off for this conversation.
// Session-scoped, not run-scoped: full access outliving a turn is the entire
// point of it, and it takes effect on the very next gated tool including one in
// a turn already running.
//
// The route is still spelled /bypass — renaming it would break every sidecar
// already published against the old path.
func (s *SSEClient) SetFullAccess(enabled bool) error {
	sessionID, err := s.ensureSessionID()
	if err != nil {
		return err
	}

	s.mu.Lock()
	inst := s.inst
	s.mu.Unlock()
	if inst == nil {
		return fmt.Errorf(
			"the '%s' agent is not connected yet, so full access could not be changed. "+
				"Send a message first", s.agentID)
	}
	if peer := s.negotiate(context.Background(), inst); !peer.supportsToolDecision {
		return s.noLivePermissions("toggle full access", peer, "Nothing was changed")
	}

	payload, err := json.Marshal(fullAccessRequest{Enabled: enabled})
	if err != nil {
		return fmt.Errorf("could not encode the full-access setting for '%s': %w", s.agentID, err)
	}

	resp, err := s.do(context.Background(), inst, daemon.Request{
		Method: http.MethodPost,
		Path: fmt.Sprintf("/v1/%s/sessions/%s/bypass",
			url.PathEscape(s.agentID), url.PathEscape(sessionID)),
		Body:       payload,
		Header:     http.Header{"Content-Type": []string{"application/json"}},
		HTTPClient: s.cancelHTTP,
		Op:         fmt.Sprintf("change the '%s' agent's full-access setting", s.agentID),
		RunScoped:  true,
	})
	if err != nil {
		return err
	}
	defer resp.Body.Close()

	switch resp.StatusCode {
	case http.StatusOK:
		return nil
	case http.StatusNotFound:
		// Full access applies to a conversation, and this one has not started.
		// Said plainly rather than as a bare 404: the user just pressed a key.
		return fmt.Errorf(
			"this '%s' conversation has not started yet, so there is nothing to "+
				"apply full access to. Send a message first, then toggle it", s.agentID)
	default:
		return fmt.Errorf("changing the '%s' agent's full-access setting failed (%s)",
			s.agentID, daemon.ErrorDetail(resp))
	}
}

// CheckVoiceReplies reports whether this agent takes reply_style "voice",
// probing its contract first if no turn has yet.
func (s *SSEClient) CheckVoiceReplies(ctx context.Context) error {
	inst, err := s.daemon.EnsureAgent(ctx, s.agentID)
	if err != nil {
		return err
	}
	peer := s.negotiate(ctx, inst)
	if !peer.answered {
		return fmt.Errorf("couldn't read the '%s' agent's version, so voice mode can't tell "+
			"whether it can answer aloud. The TUI log has the reason", s.agentID)
	}
	if !peer.supportsReplyStyle {
		return fmt.Errorf("%s", noticeForMissingReplyStyle(s.agentID, peer.version))
	}
	return nil
}

var _ VoiceReplier = (*SSEClient)(nil)
