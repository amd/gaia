package preflight

import (
	"context"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/charmbracelet/bubbles/spinner"
	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/gaiainit"
	"github.com/amd/gaia/tui/internal/ui/modelsetup"
	"github.com/amd/gaia/tui/internal/update"
)

// ProceedMsg tells the host every precondition is satisfied (or the user
// accepted an indeterminate one) and the agent may be launched.
type ProceedMsg struct{ AgentID string }

// CancelMsg tells the host the user backed out of the launch.
type CancelMsg struct{ AgentID string }

// Timeouts for the work the screen kicks off. Each is bounded so a wedged
// daemon or sidecar surfaces as an actionable row instead of a frozen screen.
const (
	// CheckTimeout has to cover the one thing the walk DOES rather than merely
	// probes: starting the local model server when it is down (checkInit ->
	// autoStartLemonade). The starter's own budget is 120s
	// (lemonade_supervisor.DEFAULT_START_TIMEOUT_S), so a client deadline under
	// that would abort a start that was about to succeed and then report the
	// wrong cause. It also covers the model row, which LOADS the models
	// (gaiainit.VerifyTimeout). A deadline is a ceiling, not a cost.
	CheckTimeout     = 120*time.Second + gaiainit.VerifyTimeout + 30*time.Second
	startTimeout     = 90 * time.Second // above client.py's 60s daemon start
	ensureTimeout    = 15 * time.Minute
	updateTimeout    = 20 * time.Second
	provisionTimeout = 5 * time.Hour // the 82 GB Strix Halo default at ~5 MB/s; esc cancels
	// defaultReadyHold is how long an all-green screen is held so the user sees
	// what was verified before chat replaces it.
	defaultReadyHold = 800 * time.Millisecond
	// unknownHold is the longer hold used when nothing failed but something
	// could not be verified — long enough to read what went unproven.
	unknownHold = 2500 * time.Millisecond
)

type phase int

const (
	phaseChecking phase = iota
	phaseIdle
	phaseFixing
	phaseProvisioning
	phaseDone
)

// Options tunes the screen. The zero value is valid.
type Options struct {
	// ReadyHold is how long an all-ready report is shown before ProceedMsg.
	// Defaults to 800ms.
	ReadyHold time.Duration
	// ManualProceed keeps the screen up until the user presses enter, even when
	// everything is ready. Test-only: the sole caller of WithPreflight is
	// test/preflight_gate_test.go, not any interactive flag.
	ManualProceed bool
	// Logf receives diagnostics. Never given a token.
	Logf func(format string, args ...any)
	// StepsDone carries the first-run steps an earlier gate finished this
	// session into one the host rebuilt, so step 3 does not restart at 1.
	StepsDone int
	// Motion overrides how much the screen animates; nil reads NO_MOTION,
	// GAIA_REDUCED_MOTION, TERM and whether output is a terminal.
	Motion *modelsetup.Motion
	// OfferUpdate lets a blocked gate install a newer GAIA, the only way out
	// when this build is what blocks it. Set only where the host runs the
	// install on exit and no conversation would close with the gate.
	OfferUpdate bool
}

// cancelBox holds the cancel func for whatever background work the screen has
// in flight.
//
// A POINTER field on Model, shared by every copy Bubble Tea makes, because
// Init() has to satisfy tea.Model's value receiver: a plain context.CancelFunc
// stored there is parked on a copy that dies with the call, so the model the
// host keeps has none and Cancel() cannot stop the first probe. Abandoning the
// screen then left that probe running to its own 90s timeout — and with a fix
// that spawns `gaia init`, ctrl+c during preflight would leak a child.
type cancelBox struct {
	mu sync.Mutex
	fn context.CancelFunc
}

func (c *cancelBox) set(fn context.CancelFunc) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.fn = fn
}

// cancel stops the work in flight and forgets it. Safe to call more than once.
func (c *cancelBox) cancel() {
	c.mu.Lock()
	fn := c.fn
	c.fn = nil
	c.mu.Unlock()
	if fn != nil {
		fn()
	}
}

// Model is the readiness gate screen. It renders whatever Runner it was built
// with — see runner.go for why there is one screen and two runners.
type Model struct {
	cfg  Config
	r    Runner
	opts Options

	rep     Report
	phase   phase
	focus   int
	details bool
	// note is a transient line under the rows: what a fix did, or why it failed.
	note string

	width, height int
	spin          spinner.Model

	provisionCh chan provisionEvent
	// provision is what the running fix is doing, and on which row.
	provision Progress
	// provisionSince is when provision.Text last changed, for the elapsed time.
	provisionSince time.Time
	// provisionDone names rows the running fix has finished with, so the row it
	// moved on from reads as done rather than still broken.
	provisionDone map[string]bool
	cancel        *cancelBox
	// stepsDone is how many first-run steps finished this session;
	// stepsBefore is the step total when the last setup run succeeded, read
	// against the re-check that follows it.
	stepsDone, stepsBefore int

	// fixApplied is true once a fix has changed something on this machine —
	// setup ran, a daemon or sidecar started, a model downloaded.
	//
	// It stops the re-check that follows from handing off on its own. A fix can
	// run for minutes and then print the one line that says whether it worked;
	// auto-proceeding ~800ms later replaces that line with a chat prompt, so
	// the user never learns what the thing they waited for actually did. After
	// a fix the screen waits for enter. A launch that needed no fix is
	// untouched — nothing happened there worth pausing over.
	fixApplied bool

	// autoTried names the rows whose AutoFix already ran this session, so a
	// failed start is reported once and left to `f` rather than looped.
	autoTried map[string]bool
	// autoRow is the row as the check reported it, restored if the start fails
	// so the user gets its remedy and `f` key back.
	autoRow Row

	// choosing is true while "where should chat run?" is on screen; choice is
	// the option under the cursor.
	choosing bool
	choice   int
	// previous is the version before the last update, for `b`.
	previous string

	// setup is "choose your models" and the download after it, open over the
	// checklist; nil when the checklist is on screen.
	setup *modelsetup.Model
	// setupChoices are the model choices left with esc, for the next visit.
	setupChoices *modelsetup.Choices
	// saveFailure is why setup's chat model was not saved, shown once the
	// re-check that follows has cleared its own note.
	saveFailure string
	// motion is how much this screen animates (NO_MOTION and friends).
	motion modelsetup.Motion
}

// New builds the gate for an agent the GAIA daemon supervises.
func New(t Transport, cfg Config, opts Options) Model {
	return newWith(NewDaemonRunner(t), cfg, opts)
}

// NewLocal builds the gate for an agent the TUI spawns itself. Same screen,
// same keys, different probes — see runner.go.
func NewLocal(local LocalOptions, cfg Config, opts Options) Model {
	return newWith(NewLocalRunner(local), cfg, opts)
}

func newWith(r Runner, cfg Config, opts Options) Model {
	if opts.ReadyHold == 0 {
		opts.ReadyHold = defaultReadyHold
	}
	if opts.Logf == nil {
		opts.Logf = func(string, ...any) {}
	}
	cfg = cfg.withDefaults()

	s := spinner.New()
	s.Spinner = spinner.Dot

	updates, err := update.ReadConfig()
	if err != nil {
		opts.Logf("preflight: update settings unreadable, so `b` is not offered: %v", err)
	}

	return Model{
		cfg:       cfg,
		r:         r,
		opts:      opts,
		rep:       Report{AgentID: cfg.AgentID, AgentName: cfg.AgentName, Rows: checkingRows(r, cfg)},
		phase:     phaseChecking,
		width:     80,
		height:    24,
		spin:      s,
		cancel:    &cancelBox{},
		previous:  updates.Previous,
		autoTried: map[string]bool{},
		stepsDone: opts.StepsDone,
		motion:    motionFrom(opts),
	}
}

// checkingRows is the first frame: the shape of the answer before any of it is
// known, so the screen does not jump as rows arrive.
func checkingRows(r Runner, cfg Config) []Row {
	rows := r.Rows(cfg)
	rows[0].State = StateChecking
	rows[0].Line = "checking…"
	return rows
}

func (m Model) Init() tea.Cmd {
	return tea.Batch(m.checkCmd(), m.spin.Tick)
}

// Report is the current readiness answer — for an integrator's status line or
// control-API snapshot.
func (m Model) Report() Report { return m.rep }

// Ready reports whether every precondition passed.
func (m Model) Ready() bool { return m.rep.Ready() }

// Busy reports whether a probe or a fix is in flight. The model setup screens
// are the model step's fix, so they count while they are open.
func (m Model) Busy() bool {
	return m.setup != nil || m.phase == phaseChecking || m.phase == phaseFixing || m.phase == phaseProvisioning
}

// FocusKey is the row the user is on, for snapshots and tests.
func (m Model) FocusKey() string {
	if m.focus < 0 || m.focus >= len(m.rep.Rows) {
		return ""
	}
	return m.rep.Rows[m.focus].Key
}

// StepsDone is how many first-run steps finished this session.
func (m Model) StepsDone() int { return m.stepsDone }

// AgentID is the agent this gate is guarding.
func (m Model) AgentID() string { return m.cfg.AgentID }

// LaunchModel is the chat model the gate checks this launch against; empty
// means the agent's own default.
func (m Model) LaunchModel() string { return m.cfg.Model }

// Cancel stops any in-flight probe or fix — the first check included. The host
// calls it when tearing the screen down so a model pull, or a `gaia init` child,
// does not outlive the screen that started it.
func (m Model) Cancel() {
	if m.cancel != nil {
		m.cancel.cancel()
	}
}

// HeldForReview reports whether the screen is deliberately waiting for enter
// rather than handing off. The renderer asks this rather than re-deriving it,
// so the footer and the hand-off can never disagree about whether the launch
// is about to start.
func (m Model) HeldForReview() bool {
	return (m.opts.ManualProceed || m.fixApplied) && !m.Busy() && !m.rep.Blocked()
}

// --- messages --------------------------------------------------------------

type reportMsg struct{ rep Report }
type fixDoneMsg struct {
	key  string
	err  error
	note string
	// diag explains err when the runner had something specific to say.
	diag Diagnosis
	// auto marks a fix the screen applied on its own (Row.AutoFix); gate is
	// the screen that started it, so a late answer cannot land on another.
	auto bool
	gate *cancelBox
}
type provisionEvent struct {
	progress Progress
	done     bool
	result   ProvisionResult
}
type provisionMsg struct {
	ch    chan provisionEvent
	event provisionEvent
}
type proceedTickMsg struct{}

// updateFoundMsg is what `u` found: an install to run, or why there is none.
type updateFoundMsg struct {
	plan update.Plan
	note string
	err  error
	gate *cancelBox
}

// --- commands --------------------------------------------------------------

// begin builds the context for a piece of background work and parks its cancel
// on the model, so Cancel() stops EVERYTHING the screen started — not just a
// download. An abandoned ensure would otherwise keep spawning a sidecar minutes
// after the user left.
func (m Model) begin(timeout time.Duration) context.Context {
	m.Cancel()
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	m.cancel.set(cancel)
	return ctx
}

func (m Model) checkCmd() tea.Cmd {
	ctx := m.begin(CheckTimeout)
	r, cfg := m.r, m.cfg
	return func() tea.Msg { return reportMsg{rep: r.Check(ctx, cfg)} }
}

// quickFixCmd runs a fix that finishes in one call and reports a note.
func (m Model) quickFixCmd(key string, kind FixKind, timeout time.Duration) tea.Cmd {
	ctx := m.begin(timeout)
	r, cfg := m.r, m.cfg
	return func() tea.Msg {
		res := r.Fix(ctx, cfg, kind, nil)
		return fixDoneMsg{key: key, err: res.Err, note: res.Note, diag: res.Diagnosis}
	}
}

func (m Model) updateCmd() tea.Cmd {
	ctx := m.begin(updateTimeout)
	gate := m.cancel
	return func() tea.Msg {
		st, err := update.Check(ctx)
		if err != nil {
			return updateFoundMsg{err: err, gate: gate}
		}
		if !st.Available {
			return updateFoundMsg{note: st.Summary(), gate: gate}
		}
		p, err := update.NewPlan(st.Latest, false)
		return updateFoundMsg{plan: p, err: err, gate: gate}
	}
}

// backCmd plans the install `b` asked for: the version before the last update.
func (m Model) backCmd() tea.Cmd {
	ctx := m.begin(updateTimeout)
	gate := m.cancel
	tag := m.previous
	return func() tea.Msg {
		p, err := update.PlanTag(ctx, tag)
		return updateFoundMsg{plan: p, err: err, gate: gate}
	}
}

// offersUpdate reports whether `u` does anything on this screen.
func (m Model) offersUpdate() bool {
	if !m.opts.OfferUpdate || m.Busy() || m.choosing || !m.rep.Blocked() ||
		update.Disabled() || update.IsDevBuild() {
		return false
	}
	row, ok := m.focusedRow()
	return !ok || !row.FirstRun
}

// offersBack reports whether `b` does anything: an update may be what broke this.
func (m Model) offersBack() bool {
	return m.offersUpdate() && update.Newer(update.Current, m.previous)
}

// autoStart applies the blocking row's AutoFix — starting a daemon or an agent
// that is simply not running — so a launch after a reboot needs no keypress.
// It runs at most once per row per screen; a failure restores the row with its
// remedy and `f` key.
func (m Model) autoStart() (Model, tea.Cmd, bool) {
	blocker, blocked := m.rep.Blocker()
	if !blocked || !blocker.AutoFix || m.autoTried[blocker.Key] {
		return m, nil, false
	}
	var note string
	var timeout time.Duration
	switch blocker.Fix {
	case FixStartDaemon:
		note, timeout = "Starting the background service…", startTimeout
	case FixStartSidecar:
		note, timeout = "Starting the "+m.cfg.AgentName+" agent…", ensureTimeout
	default:
		return m, nil, false
	}
	idx := m.rowIndex(blocker.Key)
	if idx < 0 {
		return m, nil, false
	}
	m.autoTried[blocker.Key] = true
	m.autoRow = blocker
	shown := blocker
	shown.State, shown.Line, shown.Detail = StateChecking, "starting…", ""
	shown.Remedy, shown.Fix, shown.AutoFix = Remedy{}, FixNone, false
	m.rep.Rows[idx] = shown
	m.focus = idx
	m.phase = phaseFixing
	m.note = note
	m.opts.Logf("preflight: auto-starting %s (%s)", blocker.Key, blocker.Fix.Label())

	ctx := m.begin(timeout)
	r, cfg, key, kind, gate := m.r, m.cfg, blocker.Key, blocker.Fix, m.cancel
	return m, tea.Batch(func() tea.Msg {
		res := r.Fix(ctx, cfg, kind, nil)
		return fixDoneMsg{key: key, err: res.Err, note: res.Note, auto: true, gate: gate}
	}, m.spin.Tick), true
}

func waitProvision(ch chan provisionEvent, cfg Config) tea.Cmd {
	return func() tea.Msg {
		ev, ok := <-ch
		if ok {
			return provisionMsg{ch: ch, event: ev}
		}
		// The producer closed without a terminal event: the only way here is a
		// cancelled or timed-out pull. Say so — an empty "Download failed." with
		// no cause and no remedy is exactly the silent failure the rules forbid.
		return provisionMsg{ch: ch, event: provisionEvent{
			done: true,
			result: ProvisionResult{
				Final: "✗ the download stopped before it finished",
				Diagnosis: Diagnosis{
					Cause:   "The model download was cancelled, or ran past the time limit.",
					Remedy:  "Download it in a terminal instead, then press r to re-check.",
					Command: "gaia init",
					Where:   fmt.Sprintf("~/.gaia/agents/%s/logs/", cfg.AgentID),
				},
			},
		}}
	}
}

// send delivers ev, preferring delivery over an already-cancelled context.
//
// A plain `select { case ch <- ev: case <-ctx.Done(): }` picks UNIFORMLY when
// both are ready, so a pull that finished exactly as its deadline expired lost
// its result half the time — and the screen then had a failure with no cause
// and no remedy. The non-blocking attempt first makes delivery deterministic
// whenever the buffer has room; the fallback still refuses to park forever on a
// reader that is gone.
func send(ctx context.Context, ch chan provisionEvent, ev provisionEvent) {
	select {
	case ch <- ev:
		return
	default:
	}
	select {
	case ch <- ev:
	case <-ctx.Done():
	}
}

func (m Model) rowIndex(key string) int {
	for i, row := range m.rep.Rows {
		if row.Key == key {
			return i
		}
	}
	return -1
}

func (m Model) focusedRow() (Row, bool) {
	if m.focus < 0 || m.focus >= len(m.rep.Rows) {
		return Row{}, false
	}
	return m.rep.Rows[m.focus], true
}

// focusFix is the fix on the focused row, FixNone when there is none.
func (m Model) focusFix() FixKind {
	if m.focus < 0 || m.focus >= len(m.rep.Rows) {
		return FixNone
	}
	return m.rep.Rows[m.focus].Fix
}

// provisionOpeningLine promises minutes rather than a progress bar.
//
// The daemon relay BUFFERS non-SSE responses (src/gaia/daemon/relay.py), so a
// model pull's progress lines all arrive at the END of the pull rather than as
// it runs. `gaia init` is a local child whose pipes are read live, so that one
// really does narrate.
func provisionOpeningLine(kind FixKind) string {
	if runsSetup(kind) {
		return "Starting setup"
	}
	return "Downloading the model — the first pull takes several minutes"
}

func (m Model) startProvision() (Model, tea.Cmd) {
	ch := make(chan provisionEvent, 64)
	ctx := m.begin(provisionTimeout)
	m.provisionCh = ch
	m.provision = Progress{Row: m.FocusKey(), Text: provisionOpeningLine(m.focusFix()), Percent: -1}
	m.provisionSince = time.Now()
	m.provisionDone = map[string]bool{}
	m.phase = phaseProvisioning
	m.note = ""
	m.details = false

	r, cfg, kind := m.r, m.cfg, m.focusFix()
	go func() {
		defer close(ch)
		res := r.Fix(ctx, cfg, kind, func(p Progress) {
			send(ctx, ch, provisionEvent{progress: p})
		})
		send(ctx, ch, provisionEvent{done: true, result: ProvisionResult{
			OK:        res.OK(),
			Final:     res.Final,
			Lines:     res.Log,
			Diagnosis: res.Diagnosis,
		}})
	}()
	return m, tea.Batch(waitProvision(ch, m.cfg), m.spin.Tick)
}

// --- update ----------------------------------------------------------------

func (m Model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	if m.setup != nil {
		if next, cmd, handled := m.updateSetup(msg); handled {
			return next, cmd
		}
	}
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		return m, nil

	case spinner.TickMsg:
		if !m.Busy() {
			return m, nil
		}
		var cmd tea.Cmd
		m.spin, cmd = m.spin.Update(msg)
		return m, cmd

	case updateFoundMsg:
		if msg.gate != m.cancel {
			return m, nil
		}
		m.phase = phaseIdle
		switch {
		case msg.err != nil:
			m.note = "Could not update GAIA: " + msg.err.Error()
		case msg.note != "":
			m.note = msg.note
		default:
			update.Schedule(msg.plan)
			m.note = "Installing GAIA " + msg.plan.Tag + "…"
			m.Abandon()
			m.Cancel()
			return m, tea.Quit
		}
		return m, nil

	case reportMsg:
		m.rep = msg.rep
		if left := len(m.rep.Steps()); m.stepsBefore > 0 && left > 0 && left < m.stepsBefore {
			m.stepsDone = m.stepsBefore - left
		}
		m.stepsBefore = 0
		if len(m.rep.Steps()) > 0 {
			m.rep.StepsDone = m.stepsDone
		}
		m.phase = phaseIdle
		// The rows now say everything the "…re-checking" note did.
		m.note, m.saveFailure = m.saveFailure, ""
		if idx := m.rep.FirstAttention(); idx >= 0 {
			m.focus = idx
		} else {
			m.focus = 0
		}
		// An unanswered question outranks the steps below it: they need its answer.
		if q := m.rep.OpenQuestion(); q >= 0 && q < m.focus {
			m.focus = q
		}
		if started, cmd, ok := m.autoStart(); ok {
			return started, cmd
		}
		// The question is the step, so it opens on its own rather than behind
		// an enter on a row that only names it.
		if row, ok := m.focusedRow(); ok && row.Key == KeyChat && row.Fix == FixChooseChat {
			m = m.openChooser()
		}
		// A row the user can fix with one keypress holds the screen even when it
		// does not block: handing off past it would take its `f` away with the
		// screen it was on.
		if !m.rep.Blocked() && !m.opts.ManualProceed && !m.fixApplied && !m.rep.HasOneKeyFix() {
			if m.rep.HasHalt() {
				// Three edits together: the tick, the phase, and the note each
				// independently claim the launch is starting.
				m.note = "Waiting — " + m.unverifiedSummary()
				return m, m.haltOutcomesCmd()
			}
			// Nothing failed, and nothing unproven is consequential enough to
			// hold for. Indeterminate rows do not block the launch — the
			// sidecar itself does not treat an unadvertised version as fatal, and
			// making the user press enter on EVERY launch against such a server
			// would train them to press it without reading. They are held longer
			// and named, not silently skipped.
			hold := m.opts.ReadyHold
			if !m.rep.Ready() {
				hold = unknownHold
				m.note = "Starting anyway — " + m.unverifiedSummary()
			}
			m.phase = phaseDone
			return m, tea.Tick(hold, func(time.Time) tea.Msg { return proceedTickMsg{} })
		}
		return m, nil

	case proceedTickMsg:
		// A tick already in flight when the user pressed esc or r must not
		// launch the agent they backed out of.
		if m.phase != phaseDone {
			return m, nil
		}
		return m, m.proceed()

	case fixDoneMsg:
		if msg.auto {
			return m.autoStartDone(msg)
		}
		if msg.err == nil {
			m.fixApplied = true
		}
		if msg.err != nil {
			d := msg.diag
			if d.Cause == "" {
				d = Ladder{AgentID: m.cfg.AgentID}.Error("apply that fix", msg.err)
			}
			m.note = "Fix failed. " + d.String()
			m.phase = phaseIdle
			return m, nil
		}
		m.note = msg.note + " Re-checking…"
		m.phase = phaseChecking
		return m, tea.Batch(m.checkCmd(), m.spin.Tick)

	case provisionMsg:
		if msg.ch != m.provisionCh {
			// A late delivery from a cancelled pull: ignore it rather than let
			// it drive the screen that replaced it.
			return m, nil
		}
		if !msg.event.done {
			p := msg.event.progress
			if p.Row != "" && m.rowIndex(p.Row) > m.rowIndex(m.provision.Row) {
				// Only moving FORWARD finishes a row: setup revisits the server
				// before the models even when the server was already up.
				m.provisionDone[m.provision.Row] = true
			}
			if p.Text != m.provision.Text {
				m.provisionSince = time.Now()
			}
			m.provision = p
			return m, waitProvision(msg.ch, m.cfg)
		}
		m.provisionCh = nil
		m.Cancel()
		res := msg.event.result
		if res.OK {
			m.fixApplied = true
			m.stepsBefore = m.rep.StepCount()
			m.note = "Setup finished. Checking that everything loads…"
			if m.focusFix() == FixPullModel {
				m.note = "Download complete. Re-checking…"
			}
			m.phase = phaseChecking
			return m, tea.Batch(m.checkCmd(), m.spin.Tick)
		}
		m.phase = phaseIdle
		if len(res.Lines) > 0 && m.focus >= 0 && m.focus < len(m.rep.Rows) {
			// The raw transcript belongs behind `d`, never on the main screen.
			m.rep.Rows[m.focus].Raw = strings.Join(res.Lines, "\n")
		}
		lead := "Setup stopped. "
		if m.focusFix() == FixPullModel {
			lead = "Download failed. "
		}
		m.note = lead + res.Diagnosis.String()
		if res.Diagnosis.Cause == "" {
			m.note = lead + res.Final
		}
		return m, nil

	case tea.KeyMsg:
		return m.handleKey(msg)
	}
	return m, nil
}

// autoStartDone finishes an automatic start. Success re-checks WITHOUT marking
// fixApplied: nothing was asked of the user, so nothing holds the screen for
// enter. Failure puts the row back as the check left it, with why.
func (m Model) autoStartDone(msg fixDoneMsg) (tea.Model, tea.Cmd) {
	if msg.gate != m.cancel || m.phase != phaseFixing {
		// From a screen that was left, or a start this one already moved past.
		return m, nil
	}
	if msg.err == nil {
		m.note = msg.note + " Re-checking…"
		m.phase = phaseChecking
		return m, tea.Batch(m.checkCmd(), m.spin.Tick)
	}
	if idx := m.rowIndex(msg.key); idx >= 0 && m.autoRow.Key == msg.key {
		m.rep.Rows[idx] = m.autoRow
		m.focus = idx
	}
	what := "the background service"
	if msg.key == KeySidecar {
		what = "the " + m.cfg.AgentName + " agent"
	}
	d := Ladder{AgentID: m.cfg.AgentID}.Error("start "+what, msg.err)
	m.note = "Could not start " + what + " automatically. " + d.String() + " — press f to try again."
	m.phase = phaseIdle
	m.opts.Logf("preflight: auto-start of %s failed: %v", msg.key, msg.err)
	return m, nil
}

func (m Model) handleKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	if m.choosing && msg.String() != "ctrl+c" {
		return m.handleChooserKey(msg)
	}
	switch msg.String() {
	case "ctrl+c":
		// Matches chat: ctrl+c leaves the app, not just the screen.
		m.Abandon()
		m.Cancel()
		m.provisionCh, m.phase = nil, phaseIdle
		return m, tea.Quit

	case "esc", "q":
		// The details pane is a view over the gate, so back closes it.
		if m.details {
			m.details = false
			return m, nil
		}
		m.Cancel()
		// Back to idle, not left in phaseProvisioning/phaseDone: Busy() would
		// otherwise stay true forever and a re-shown gate would refuse every key.
		m.provisionCh, m.phase = nil, phaseIdle
		m.note = ""
		agentID := m.cfg.AgentID
		return m, func() tea.Msg { return CancelMsg{AgentID: agentID} }

	case "d":
		m.details = !m.details
		return m, nil

	case "up", "k":
		if m.focus > 0 {
			m.focus--
		}
		return m, nil

	case "down", "j":
		if m.focus < len(m.rep.Rows)-1 {
			m.focus++
		}
		return m, nil

	case "r":
		if m.Busy() {
			return m, nil
		}
		m.note = ""
		m.details = false
		m.fixApplied = false
		m.phase = phaseChecking
		m.rep.Rows = checkingRows(m.r, m.cfg)
		return m, tea.Batch(m.checkCmd(), m.spin.Tick)

	case "enter":
		if m.Busy() {
			return m, nil
		}
		if note := m.unansweredAbove(m.focus + 1); note != "" && m.rep.Blocked() {
			m.note = note
			return m, nil
		}
		// On a first run, enter is the one way forward: it starts the step.
		if row, ok := m.focusedRow(); ok && row.FirstRun && row.Fix != FixNone {
			return m.applyFix()
		}
		if blocker, blocked := m.rep.Blocker(); blocked {
			m.note = fmt.Sprintf("%s cannot start yet: %s is %s. Fix that row first.",
				m.cfg.AgentName, blocker.Label, blocker.Line)
			return m, nil
		}
		m.phase = phaseIdle
		return m, m.proceed()

	case "f":
		if m.Busy() {
			return m, nil
		}
		if note := m.unansweredAbove(m.focus); note != "" {
			m.note = note
			return m, nil
		}
		return m.applyFix()

	case "u":
		if !m.offersUpdate() {
			return m, nil
		}
		m.phase = phaseFixing
		m.note = "Checking for a newer GAIA…"
		return m, tea.Batch(m.updateCmd(), m.spin.Tick)

	case "b":
		if !m.offersBack() {
			return m, nil
		}
		m.phase = phaseFixing
		m.note = "Looking up GAIA " + m.previous + "…"
		return m, tea.Batch(m.backCmd(), m.spin.Tick)

	case "g":
		row, ok := m.focusedRow()
		if m.Busy() || !ok || row.DeclineFix == FixNone {
			return m, nil
		}
		m.phase = phaseFixing
		m.note = "Saving your choice…"
		return m, tea.Batch(m.quickFixCmd(row.Key, row.DeclineFix, startTimeout), m.spin.Tick)
	}
	return m, nil
}

// unansweredAbove is the line refusing a step while a row above index before
// still asks a question, "" when none does. The step would run against a
// server nobody chose; the choice stays the user's.
func (m Model) unansweredAbove(before int) string {
	q := m.rep.OpenQuestion()
	if q < 0 || q >= before {
		return ""
	}
	row := m.rep.Rows[q]
	keys := "press g to " + row.DeclineFix.Label()
	if row.Fix != FixNone {
		keys = "press f to " + row.Fix.Label() + ", or g to " + row.DeclineFix.Label()
	}
	if q != m.focus {
		keys = "move up to it, then " + keys
	}
	return fmt.Sprintf("Answer the %s row first: %s. The steps below depend on that choice.", row.Label, keys)
}

func (m Model) applyFix() (tea.Model, tea.Cmd) {
	if m.focus < 0 || m.focus >= len(m.rep.Rows) {
		return m, nil
	}
	row := m.rep.Rows[m.focus]
	switch row.Fix {
	case FixStartDaemon:
		m.phase = phaseFixing
		m.note = "Starting the background service…"
		return m, tea.Batch(m.quickFixCmd(KeyDaemon, FixStartDaemon, startTimeout), m.spin.Tick)
	case FixStartSidecar:
		m.phase = phaseFixing
		m.note = "Starting the " + m.cfg.AgentName + " agent…"
		return m, tea.Batch(m.quickFixCmd(KeySidecar, FixStartSidecar, ensureTimeout), m.spin.Tick)
	case FixRestartSidecar:
		m.phase = phaseFixing
		m.note = "Restarting the " + m.cfg.AgentName + " agent in the requested mode…"
		return m, tea.Batch(m.quickFixCmd(KeySidecar, FixRestartSidecar, ensureTimeout), m.spin.Tick)
	case FixRunSetup:
		if m.opensModelSetup() {
			return m.openModelSetup()
		}
		return m.startProvision()
	case FixPullModel, FixInstallServer:
		return m.startProvision()
	case FixUseRunningLemonade:
		m.phase = phaseFixing
		m.note = "Switching GAIA to your Lemonade…"
		return m, tea.Batch(m.quickFixCmd(KeyLemonade, FixUseRunningLemonade, startTimeout), m.spin.Tick)
	case FixChooseChat:
		return m.openChooser(), nil
	case FixConnectProvider:
		agentID, provider := m.cfg.AgentID, row.Provider
		return m, func() tea.Msg {
			return ConnectProviderMsg{AgentID: agentID, Provider: provider}
		}
	default:
		if cmds := row.Remedy.Commands(); len(cmds) > 0 {
			runs := make([]string, len(cmds))
			for i, c := range cmds {
				runs[i] = c.Label() + " " + c.Line
			}
			m.note = "Nothing here can be fixed safely from the TUI — " + strings.Join(runs, " — or ")
		}
		return m, nil
	}
}

// unverifiedSummary names what could not be proved, for the line shown while an
// indeterminate report is handed off.
//
// A known failure outranks an unproven row: if the launch proceeds over a broken
// row, saying "could not be verified" would understate a state we measured.
func (m Model) unverifiedSummary() string {
	for _, row := range m.rep.Rows {
		if row.State != StateFailed {
			continue
		}
		return row.Label + " is not working (" + row.Line +
			"). Press enter to start without it, or fix it first."
	}
	for _, row := range m.rep.Rows {
		if row.State == StateUnknown {
			return row.Label + " could not be verified (" + row.Line + ")."
		}
	}
	return "not everything could be verified."
}

func (m Model) proceed() tea.Cmd {
	agentID := m.cfg.AgentID
	return func() tea.Msg { return ProceedMsg{AgentID: agentID} }
}

// haltOutcomesCmd emits one status.Outcome per HaltingRows() row, for the
// host's listener to act on. Only reached from the HasHalt() branch above —
// a Blocked() report never calls this.
func (m Model) haltOutcomesCmd() tea.Cmd {
	rows := m.rep.HaltingRows()
	cmds := make([]tea.Cmd, 0, len(rows))
	for _, row := range rows {
		o := row.Outcome()
		cmds = append(cmds, func() tea.Msg { return o })
	}
	return tea.Batch(cmds...)
}

func (m Model) View() string {
	if m.setup != nil {
		return m.setup.View()
	}
	return m.render()
}

// Abandon stops a first-run model download the user is leaving: leaving the
// screen cancels it, and finished models and partial files stay. The host
// calls it when tearing the gate down.
func (m Model) Abandon() { m.abandonSetup() }
