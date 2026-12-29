package root

import (
	"context"
	"errors"
	"fmt"
	"os"
	"sync"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/gaiaprogram"
	"github.com/amd/gaia/tui/internal/ui/agents"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/components"
	"github.com/amd/gaia/tui/internal/ui/gateway"
	"github.com/amd/gaia/tui/internal/ui/modelsetup"
	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/providers"
	"github.com/amd/gaia/tui/internal/ui/sessions"
	"github.com/amd/gaia/tui/internal/ui/status"
)

type view int

const (
	// viewSplash is the first frame: GAIA's mascot while the readiness gate
	// spins up behind it. It exists so the launch never opens on a blank
	// terminal, and it is what makes the boot feel like starting a product
	// rather than waiting on a probe.
	viewSplash view = iota
	// viewPreflight is the readiness gate every launch passes through before
	// chat opens.
	viewPreflight
	viewChat
	// viewGateway connects GAIA to the AMD LLM gateway (Lemonade cloud offload).
	viewGateway
	// viewSessions is the /sessions list.
	viewSessions
)

// FlagshipModel is the whole TUI: splash, readiness, chat, for exactly one
// agent. GAIA ships one, so there is nothing to browse and nothing to pick —
// the launch goes straight at it.
type FlagshipModel struct {
	providerPanel *providers.Model
	// computerUse is the optional computer-use step a first launch shows
	// between the gate and chat; computerUseAsked keeps it to once a launch.
	computerUse      *modelsetup.Model
	computerUseAsked bool
	computerUseCheck *modelsetup.ComputerUseStep
	activeView       view
	agent            catalog.Agent
	chat             *chat.ChatModel
	// chatClient is held behind a pointer shared by every copy Bubble Tea
	// makes, so whoever tears the program down can close the child this model
	// opened. Stored by value it would live on a copy that dies with the
	// Update call, and the agent process would outlive the TUI — on Windows
	// nothing reaps it, so gaia-agent stays running after the terminal is gone.
	chatClient *clientBox
	// help is the shared overlay state machine (components.HelpState) — the
	// same one the chat view uses on a direct launch, so open/scroll/dismiss
	// behavior can never diverge between the two paths.
	help   components.HelpState
	width  int
	height int
	dev    bool
	// fullAccess starts the agent with confirmation prompts off
	// (--full-access). Off unless the launch asked for it.
	fullAccess bool
	// fullAccessNotice explains, in the first chat frame, why a saved full-access
	// preference was not applied to this launch. Empty when there is nothing to say.
	fullAccessNotice string
	// useClaude starts the agent against Anthropic's Claude API instead of the
	// local Lemonade backend (--use-claude). claudeModel optionally picks the
	// Claude model.
	useClaude   bool
	claudeModel string
	// model overrides the agent's own default (--model). Only a daemon-backed
	// agent can honour it; cli.checkModelSupported refuses it for the rest.
	model string
	// startupKind/startupProvider/startupModel are the chat's opening /model
	// turn — a saved choice to restore or a gate pick to confirm (lastmodel.go).
	startupKind     chat.StartupModelKind
	startupProvider string
	startupModel    string
	// saveModel persists a switch the agent confirmed; nil saves nothing.
	saveModel func(provider, model string) error
	// last is the flagship's remembered model (lastmodel.go).
	last *lastModel
	// gateChatModel is the local chat model the last gate loaded, named in the
	// header until the agent reports its own.
	gateChatModel string
	// launchNotice is shown once in the first chat frame.
	launchNotice string
	// launchTime is process start, handed to the first chat once for its
	// ready-time clock (lastmodel.go). Zero when no caller set it.
	launchTime time.Time
	// daemonNotice collects deferred-restart notes from the daemon client,
	// which calls back off the Update goroutine; drained into launchNotice
	// when the chat opens.
	daemonNotice *noticeBox
	// updateCheck asks the first chat to check for a newer GAIA release.
	updateCheck bool
	// terminalVersion is the release stamped into this TUI binary.
	terminalVersion        string
	terminalVersionChecked bool
	// trace records every agent event to a JSONL file (--trace). Nil when off.
	// Owned by the caller of RunFlagship, which closes it after the event loop.
	trace *event.TraceWriter

	// gw is the AMD LLM gateway screen, nil until the user opens it.
	gw *gateway.GatewayModel

	// preflight is the gate currently on screen, nil when there is none.
	preflight *preflight.Model
	// pending is the agent that gate is guarding — launched only on ProceedMsg.
	pending *catalog.Agent
	// pfTransport is built on first launch and reused for the session.
	pfTransport preflight.Transport
	pfOpts      preflight.Options
	// pfLocal overrides the local runner's options. Tests point it at a
	// different binary name; a real session leaves it alone.
	pfLocal *preflight.LocalOptions
	// chatChoice is where the user said chat runs on the gate's first-run
	// step; gateSteps is the steps that gate had finished when it was left for
	// the provider panel, carried into the gate rebuilt after it.
	chatChoice string
	gateSteps  int

	// halted is every Outcome the active screen is currently holding on.
	// FlagshipModel does not render it or intercept keys for it — the screen
	// that raised it (preflight.Model) already pauses itself and shows its own
	// explanation; this is purely a state flag automation reads via
	// ControlSnapshot's Overlay. Cleared when the gate closes, whether by
	// proceeding or backing out.
	halted []status.Outcome
	// suppressed is every StepID the user has already proceeded past this
	// session — per-process, never persisted.
	suppressed map[string]bool
	// listeners decide whether an Outcome halts.
	listeners []Listener
	// beginPending is set when the launch was asked to start before the
	// terminal size was known. See beginMsg.
	beginPending bool

	// catalog resolves an id picked from /agents into the full catalog.Agent
	// record (transport, binary path, version) beginPreflight and launchAgent
	// need — the hub-agents panel's own rows (agents.HubAgentLister) carry
	// only what the daemon reports at runtime, not that. Nil in a test that
	// never drives a switch.
	catalog *catalog.Catalog
	// hubClient feeds the /agents panel. Built lazily by hub(), the same
	// lazy-pointer pattern as pfTransport, so a session that never opens the
	// panel never constructs a daemon client for it. WithHubClient overrides
	// it for tests.
	hubClient agents.HubAgentLister
	// pendingTranscript carries the outgoing chat's transcript, plus the
	// divider naming an in-progress switch, across the readiness gate into
	// the replacement ChatModel launchAgent is about to build. Cleared once
	// consumed there, or if the switch is cancelled from the gate.
	pendingTranscript []chat.Message

	// agentPin names what fixed the agent program at launch (a flag or a
	// variable); empty leaves /agent free to switch it (agentprogram.go).
	agentPin string
	// programSwitch is a switch of agent program waiting on the gate.
	programSwitch *programSwitch
	// featuresRelaunch is set while a /features change waits at the gate.
	featuresRelaunch *featuresRelaunch
	// featuresNoticeShown keeps the one-time features notice to once per run.
	featuresNoticeShown bool
	// chatsPruned keeps the start-up /retention sweep to once per run.
	chatsPruned bool
	// programs, savedProgram and saveProgram stand in for the machine in tests.
	programs     func(program string) (*catalog.Catalog, string, error)
	savedProgram func() (preflight.FlagshipAgent, error)
	saveProgram  func(choice string) (string, error)
	// programFetch is gaiacpp being offered or downloaded (programfetch.go).
	programFetch *programFetch
	// programFetched marks the switch that follows a finished download, so a
	// gaiacpp still not found is an error rather than a second offer.
	programFetched bool
	// checkProgram and downloadProgram stand in for the gaia CLI in tests.
	checkProgram    func(context.Context) (gaiaprogram.Status, error)
	downloadProgram func(context.Context, func(gaiaprogram.Progress)) (string, error)
	// reopened is set while the session on screen is one that was reopened.
	reopened bool

	// sessionID is the session the chat on screen writes to (sessions.go).
	sessionID string
	// resumeID is the session the next launch reopens instead of starting one.
	resumeID string
	// sessionsDir overrides where sessions are kept; tests only.
	sessionsDir string
	// sessionsPanel is the /sessions list, nil unless open.
	sessionsPanel *sessions.Model
	// pickSessionOnLaunch opens the list before the first chat (bare --resume).
	pickSessionOnLaunch bool
	// launchVerified carries the gate's setup answer across that list.
	launchVerified bool
}

// clientBox owns the agent client across the copies Bubble Tea makes of the
// model. See FlagshipModel.chatClient.
type clientBox struct {
	mu sync.Mutex
	c  client.AgentClient
	// retiring tracks clients closed off the event loop by retire; close
	// waits for them so quit cannot orphan one mid-shutdown.
	retiring  sync.WaitGroup
	retireErr error
	// closing maps a retiring client's session id to a channel closed once
	// its agent has exited and let go of the session.
	closing map[string]chan struct{}
}

func (b *clientBox) set(c client.AgentClient) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.c = c
}

// retire closes the current client in the background. A departing agent can
// spend seconds saving memories before it exits, and an /agents switch must
// not freeze the screen for that. sessionID, when set, is the session that
// agent holds; closingDone reports it until the agent is gone.
func (b *clientBox) retire(sessionID string) {
	b.mu.Lock()
	c := b.c
	b.c = nil
	var done chan struct{}
	if c != nil {
		b.retiring.Add(1)
		if sessionID != "" {
			if b.closing == nil {
				b.closing = map[string]chan struct{}{}
			}
			done = make(chan struct{})
			b.closing[sessionID] = done
		}
	}
	b.mu.Unlock()
	if c == nil {
		return
	}
	go func() {
		defer b.retiring.Done()
		err := c.Close()
		b.mu.Lock()
		if err != nil {
			b.retireErr = errors.Join(b.retireErr, err)
		}
		if done != nil {
			if b.closing[sessionID] == done {
				delete(b.closing, sessionID)
			}
			close(done)
		}
		b.mu.Unlock()
	}()
}

// closingDone is closed once this window's agent for sessionID has exited;
// nil when no agent of this window is still closing it.
func (b *clientBox) closingDone(sessionID string) <-chan struct{} {
	b.mu.Lock()
	defer b.mu.Unlock()
	if ch, ok := b.closing[sessionID]; ok {
		return ch
	}
	return nil
}

func (b *clientBox) close() error {
	b.mu.Lock()
	c := b.c
	b.c = nil
	b.mu.Unlock()
	var err error
	if c != nil {
		err = c.Close()
	}
	b.retiring.Wait()
	b.mu.Lock()
	defer b.mu.Unlock()
	retireErr := b.retireErr
	b.retireErr = nil
	return errors.Join(err, retireErr)
}

// NewFlagshipModel builds the TUI around one agent.
func NewFlagshipModel(agent catalog.Agent, dev bool) FlagshipModel {
	return FlagshipModel{
		activeView: viewSplash,
		agent:      agent,
		chatClient: &clientBox{},
		dev:        dev,
		suppressed: map[string]bool{},
		listeners:  []Listener{haltOnDisposition},
	}
}

// chatCommandNames is the chat model's available-command set, or nil (show
// everything) when help is toggled before any chat model exists yet — the
// splash and preflight-gate views before a session's agent is even known.
func (m FlagshipModel) chatCommandNames() []string {
	if m.chat == nil {
		return nil
	}
	return m.chat.AvailableCommandNames()
}

// BeforeExit runs once the event loop has stopped, however it stopped. With
// an update queued it saves the conversation to reopen afterwards.
func (m FlagshipModel) BeforeExit() error {
	if m.chat == nil {
		return nil
	}
	return m.chat.KeepConversationForUpdate()
}

// Close releases everything the session opened — the agent child in
// particular. The host calls it once the event loop has stopped.
//
// Cancel before close: the chat model owns the per-turn context, so closing the
// transport without cancelling it can leave a reader streaming into a screen
// that no longer exists.
func (m FlagshipModel) Close() error {
	if m.programFetch != nil && m.programFetch.cancel != nil {
		m.programFetch.cancel()
	}
	if m.chat != nil {
		m.chat.Retire()
	}
	if m.chatClient != nil {
		// Returned, not dropped: app.go prints it, and a wedged agent that
		// outlives quit is only diagnosable from this line.
		return m.chatClient.close()
	}
	return nil
}

// WithPreflight points the readiness gate at a specific transport and tunes its
// options. Tests use it to drive the gate against a fake daemon; a real session
// leaves it alone and gets the daemon transport.
func (m FlagshipModel) WithPreflight(t preflight.Transport, opts preflight.Options) FlagshipModel {
	m.pfTransport = t
	m.pfOpts = opts
	return m
}

// WithLocalPreflight overrides what the local runner looks for. Tests point it
// at a mock binary so the gate answers about the thing the launch will spawn.
func (m FlagshipModel) WithLocalPreflight(opts preflight.LocalOptions) FlagshipModel {
	m.pfLocal = &opts
	return m
}

// WithFullAccess starts the agent with confirmation prompts off.
//
// A builder rather than a constructor parameter, for the same reason
// WithPreflight is one: the flag is opt-in and rare, and threading it through
// every caller — including a dozen tests that do not care — would make the
// default path noisier than the feature.
func (m FlagshipModel) WithFullAccess(enabled bool) FlagshipModel {
	m.fullAccess = enabled
	return m
}

// WithFullAccessNotice carries a status line into the chat view when it opens.
func (m FlagshipModel) WithFullAccessNotice(text string) FlagshipModel {
	m.fullAccessNotice = text
	return m
}

// WithClaude starts the agent against Anthropic's Claude API instead of the
// local Lemonade backend.
func (m FlagshipModel) WithClaude(enabled bool, model string) FlagshipModel {
	m.useClaude = enabled
	m.claudeModel = model
	return m
}

// WithModel overrides the agent's own default model (--model).
//
// It has to be threaded all the way here because the router builds the client
// AFTER the gate passes: dropping it made `gaia tui run gaia --model X` accept
// the flag and quietly run the default instead, which is the silent-fallback
// shape the rules forbid.
func (m FlagshipModel) WithModel(model string) FlagshipModel {
	m.model = model
	return m
}

// WithTrace records every agent event to w (--trace). The caller keeps
// ownership and closes w once the event loop has stopped, so a copy of this
// model made by Bubble Tea can never close the file out from under a live turn.
func (m FlagshipModel) WithTrace(w *event.TraceWriter) FlagshipModel {
	m.trace = w
	return m
}

// WithUpdateCheck has the first chat check once for a newer GAIA release.
func (m FlagshipModel) WithUpdateCheck() FlagshipModel {
	m.updateCheck = true
	return m
}

// WithTerminalVersion records the release stamped into this TUI binary.
func (m FlagshipModel) WithTerminalVersion(version string) FlagshipModel {
	m.terminalVersion = version
	return m
}

// Init opens the gate immediately. The splash is what is on screen while the
// first probe runs, not a screen the user has to dismiss.
func (m FlagshipModel) Init() tea.Cmd { return beginCmd() }

func beginCmd() tea.Cmd { return func() tea.Msg { return beginMsg{} } }

// beginMsg leaves the splash and starts the readiness gate. A message rather
// than a direct call so the splash gets at least one rendered frame — Init's
// command runs after the first View.
//
// It waits for the terminal size before acting. Bubble Tea's first View happens
// before the first WindowSizeMsg, so acting immediately would race: the splash
// would render once at an unknown size — where the banner is deliberately
// compact, since an over-tall frame there scrolls the terminal and misaligns
// every frame after it — and the gate would replace it before the real size
// ever arrived. Whether the mascot appeared at all came down to which message
// won. Now it always does, at the size it was measured for.
type beginMsg struct{}

func (m FlagshipModel) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	if result, ok := msg.(checkedComputerUse); ok {
		return m.finishComputerUseCheck(result)
	}
	if m.computerUseCheck != nil {
		switch key := msg.(type) {
		case preflight.ProceedMsg, tea.MouseMsg:
			return m, nil
		case tea.KeyMsg:
			switch key.String() {
			case "enter", "esc":
				m.computerUseCheck = nil
				return m.proceedFromGate()
			case "ctrl+c":
				// Let the normal exit path cancel the gate.
			default:
				return m, nil
			}
		}
	}
	if m.providerPanel != nil {
		switch v := msg.(type) {
		case providers.ClosedMsg:
			m.restartLaunchClock()
			m.providerPanel = nil
			// Resizes while the panel was open reached only the panel.
			if m.width > 0 && m.height > 0 {
				updated, _ := m.preflight.Update(tea.WindowSizeMsg{Width: m.width, Height: m.height})
				gate := updated.(preflight.Model)
				m.preflight = &gate
			}
			return m, m.preflight.Init()
		case providers.SelectedMsg:
			m.restartLaunchClock()
			m.providerPanel = nil
			// The build the saved features run: the text-only twin while image reading is off.
			id := featureChatModel(v.ID)
			m.model = id
			m.useClaude = false
			m.claudeModel = ""
			m = m.pickedAtGate(id)
			// m.pending, not m.agent — the gate being reopened is the one the
			// 'p' key was pressed on, which during a switch is the incoming
			// agent, not the still-live outgoing one m.agent names until the
			// switch commits.
			return m.beginPreflightCarrying(*m.pending, m.gateSteps)
		default:
			if size, ok := msg.(tea.WindowSizeMsg); ok {
				m.width = size.Width
				m.height = size.Height
			}
			updated, cmd := m.providerPanel.Update(msg)
			panel := updated.(providers.Model)
			m.providerPanel = &panel
			return m, cmd
		}
	}
	if m.computerUse != nil {
		if next, cmd, took := m.updateComputerUse(msg); took {
			return next, cmd
		}
	}
	// m.pending, not m.agent: while an agent-switch gate is up, m.agent is
	// still the OUTGOING agent until launchAgent commits the switch, and this
	// key is only ever meant for whichever agent the gate on screen is for.
	if key, ok := msg.(tea.KeyMsg); ok && key.String() == "p" && m.activeView == viewPreflight && m.preflight != nil && !m.preflight.Busy() && m.pending != nil && m.pending.ID == catalog.FlagshipID {
		m.preflight.Cancel()
		m.gateSteps = m.preflight.StepsDone()
		panel := providers.New("", m.width, m.height).WithSetupStep(m.preflight.Report().LemonadeStep())
		m.providerPanel = &panel
		return m, panel.Init()
	}

	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width = msg.Width
		m.height = msg.Height
		if m.beginPending {
			// Re-emit rather than starting here: Bubble Tea renders between
			// messages, so bouncing through the queue is what gives the splash
			// its one frame at the real size. Starting inline would set the
			// size and switch the view in the same update, and the mascot would
			// never be drawn at all.
			m.beginPending = false
			return m, beginCmd()
		}
		switch m.activeView {
		case viewPreflight:
			return m.updatePreflight(msg)
		case viewChat:
			if m.chat != nil {
				updated, cmd := m.chat.Update(msg)
				chatModel := updated.(chat.ChatModel)
				m.chat = &chatModel
				return m, cmd
			}
		case viewGateway:
			return m.updateGateway(msg)
		case viewSessions:
			return m.updateSessions(msg)
		}
		return m, nil

	case beginMsg:
		if m.width == 0 || m.height == 0 {
			// No size yet — the WindowSizeMsg branch starts the gate instead.
			m.beginPending = true
			return m, nil
		}
		return m.beginPreflight(m.agent)

	case chat.OpenGatewayMsg:
		return m.openGateway()

	case chat.OpenSessionsMsg:
		return m.openSessions(msg.AllKinds)

	case sessions.ClosedMsg:
		m.restartLaunchClock()
		return m.leaveSessions()

	case sessions.SelectedMsg:
		m.restartLaunchClock()
		return m.resumeSession(msg.Session)

	case sessions.StopAndSwitchMsg:
		m.restartLaunchClock()
		return m.reopen(msg.Session)

	case sessionClosedMsg:
		return m.reopenClosed(msg)

	case gateway.CloseMsg:
		m.gw = nil
		m.activeView = viewChat
		return m.syncChatSize()

	case preflight.ProceedMsg:
		if !m.gateIsFor(msg.AgentID) {
			return m, nil
		}
		return m.proceedFromGate()

	case preflight.CancelMsg:
		if !m.gateIsFor(msg.AgentID) {
			return m, nil
		}
		return m.cancelFromGate()

	case preflight.ChatChosenMsg:
		if m.gateIsFor(msg.AgentID) {
			m.restartLaunchClock()
			m.chatChoice = msg.Provider
		}
		return m, nil

	case preflight.ConnectProviderMsg:
		if !m.gateIsFor(msg.AgentID) {
			return m, nil
		}
		m.preflight.Cancel()
		m.gateSteps = m.preflight.StepsDone()
		panel := providers.New("", m.width, m.height).WithConnect(msg.Provider)
		m.providerPanel = &panel
		return m, panel.Init()

	case agents.SelectedMsg:
		// The chat model's own agentsPanel does NOT close itself on a pick —
		// agents.Model emits SelectedMsg, never ClosedMsg, on Enter (see its
		// own doc comment) — so this is the "the host is responsible for
		// switching to it" half of agents.SelectedMsg's contract, and also
		// for closing the panel it is switching away from. Every outcome
		// below that does not build a fresh ChatModel keeps rendering
		// through this same one, whose View() draws agentsPanel first; left
		// open, it would hide the status line the outcome writes underneath.
		if m.chat != nil {
			m.chat.CloseAgentsPanel()
		}
		return m.switchAgent(msg.ID)

	case chat.AgentProgramMsg:
		return m.agentProgram(msg.Arg)

	case chat.FeaturesChangedMsg:
		return m.relaunchForFeatures()

	case programStatusMsg:
		return m.programStatus(msg)

	case programProgressMsg:
		return m.programProgress(msg)

	case programDownloadedMsg:
		return m.programDownloaded(msg)

	case status.Outcome:
		return m.applyOutcome(msg)

	case chat.ToggleHelpMsg:
		m.help.Toggle(components.HelpContextChat, m.chatCommandNames())
		return m, nil

	case components.HelpContext:
		m.help.Toggle(msg, m.chatCommandNames())
		return m, nil

	case tea.MouseMsg:
		// The help panel is drawn over the whole window, and on THIS path the
		// root model owns it — the chat model's own gate never sees it. A
		// click here must not reach the transcript behind the panel, where it
		// would open a link or copy a message the reader cannot see. The wheel
		// scrolls the panel, the same as the arrow keys below.
		if m.help.Open {
			if tea.MouseEvent(msg).IsWheel() {
				m.help.HandleWheel(
					tea.MouseEvent(msg).Button == tea.MouseButtonWheelUp,
					m.width, m.height)
			}
			return m, nil
		}

	case tea.KeyMsg:
		if m.help.Open {
			// Navigation keys scroll the open panel; anything else dismisses
			// it — HelpState owns that vocabulary for every view.
			m.help.HandleKey(msg, m.width, m.height)
			return m, nil
		}
		// Nothing on the splash is interactive except the way out, and a user
		// who presses ctrl+c there means it.
		if m.activeView == viewSplash && msg.String() == "ctrl+c" {
			return m, tea.Quit
		}
		if model, cmd, took := m.programFetchKey(msg); took {
			return model, cmd
		}
	}

	switch m.activeView {
	case viewPreflight:
		// Everything the gate started answers with a message this package cannot
		// name — the probe result, a fix outcome, setup progress, the hold tick —
		// so the gate gets the whole default stream, spinner ticks and all.
		return m.updatePreflight(msg)
	case viewChat:
		if m.chat != nil {
			updated, cmd := m.chat.Update(msg)
			chatModel := updated.(chat.ChatModel)
			m.chat = &chatModel
			return m, cmd
		}
	case viewGateway:
		// Everything the screen started answers with a message this package
		// cannot name (probe, install, auth, model list, cursor blink), so it
		// gets the whole default stream.
		return m.updateGateway(msg)
	case viewSessions:
		return m.updateSessions(msg)
	}

	return m, nil
}

// openGateway switches to the AMD LLM gateway screen. A Lemonade that cannot
// be reached surfaces on the screen's first request, so the user sees why on
// the screen they asked for.
func (m FlagshipModel) openGateway() (tea.Model, tea.Cmd) {
	gw := gateway.New(gateway.NewClient(), nil)
	m.gw = &gw
	m.activeView = viewGateway

	cmds := []tea.Cmd{gw.Init()}
	if m.width > 0 && m.height > 0 {
		updated, cmd := gw.Update(tea.WindowSizeMsg{Width: m.width, Height: m.height})
		sized := updated.(gateway.GatewayModel)
		m.gw = &sized
		cmds = append(cmds, cmd)
	}
	return m, tea.Batch(cmds...)
}

// syncChatSize hands the chat the current window size on the way back to it:
// resizes while another screen was up reached only that screen.
func (m FlagshipModel) syncChatSize() (FlagshipModel, tea.Cmd) {
	if m.chat == nil || m.width <= 0 || m.height <= 0 {
		return m, nil
	}
	updated, cmd := m.chat.Update(tea.WindowSizeMsg{Width: m.width, Height: m.height})
	chatModel := updated.(chat.ChatModel)
	m.chat = &chatModel
	return m, cmd
}

func (m FlagshipModel) updateGateway(msg tea.Msg) (tea.Model, tea.Cmd) {
	if m.gw == nil {
		return m, nil
	}
	updated, cmd := m.gw.Update(msg)
	gw := updated.(gateway.GatewayModel)
	m.gw = &gw
	return m, cmd
}

func (m FlagshipModel) View() string {
	if m.providerPanel != nil {
		return m.providerPanel.View()
	}
	if m.computerUseCheck != nil {
		return "Checking computer use…  Enter to skip"
	}
	if m.computerUse != nil {
		return m.computerUse.View()
	}
	var base string
	switch m.activeView {
	case viewSplash:
		base = m.renderSplash()
	case viewPreflight:
		if m.preflight != nil {
			base = m.preflight.View()
		}
	case viewChat:
		if m.chat != nil {
			base = m.chat.View()
		}
	case viewGateway:
		if m.gw != nil {
			base = m.gw.View()
		}
	case viewSessions:
		if m.sessionsPanel != nil {
			base = m.sessionsPanel.View()
		}
	}

	if m.help.Open {
		return m.help.Render(base, m.width, m.height)
	}

	return base
}

// logf writes transport diagnostics to the session log in dev mode. It must
// never be given a daemon token — daemon.Instance redacts its own token when formatted.
func (m FlagshipModel) logf(format string, args ...any) {
	if !m.dev {
		return
	}
	control.DevLogf(format, args...)
}

// launchWorkspace is whether this launch starts in workspace mode: the user
// trusted the folder GAIA runs in (/workspace always), and the agent is one
// that has the mode. A trust list that can't be read trusts nothing.
func (m FlagshipModel) launchWorkspace(agent catalog.Agent) bool {
	// Only the flagship has the mode; another agent never hears of it.
	if m.fullAccess || agent.ID != catalog.FlagshipID {
		return false
	}
	folder, err := os.Getwd()
	if err != nil {
		return false
	}
	saved := preflight.ReadWorkspaceFolders()
	if saved.Err != nil {
		m.logf("could not read the trusted workspace folders: %v", saved.Err)
		return false
	}
	return saved.WorkspaceTrusted(folder)
}

// startMode is the permission mode of a new session: accept edits, unless the
// ask_mode setting or the folder says to ask first.
func startMode(agent catalog.Agent, c chat.ChatModel) chat.ChatModel {
	folder, err := os.Getwd()
	if err != nil || agent.ID != catalog.FlagshipID {
		return c
	}
	acceptEdits, note := preflight.ReadStartMode(folder)
	if acceptEdits {
		return c.StartInAcceptEdits()
	}
	if note != "" && c.CanStartInAcceptEdits() {
		return c.WithNotice(note)
	}
	return c
}

func (m FlagshipModel) launchAgent(agent catalog.Agent, setupVerified bool) (tea.Model, tea.Cmd) {
	resuming := m.resumeID != ""
	m.settleChatModel(agent)
	plan, err := m.sessionLaunch(agent)
	// Interactive: this launch opens the chat view, which renders a mid-run
	// question and answers it.
	var c client.AgentClient
	if err == nil {
		c, err = client.ForAgent(agent, client.ForAgentOptions{
			Dev: m.dev, Logf: m.logf, Interactive: true,
			DeveloperMode: preflight.ReadDeveloperMode().Enabled,
			Model:         m.launchModel(agent),
			Trace:         m.trace,
			FullAccess:    m.fullAccess && (m.chat == nil || m.chat.InFullAccess()),
			Workspace:     m.launchWorkspace(agent) && (m.chat == nil || m.chat.InWorkspace()),
			UseClaude:     m.useClaude,
			ClaudeModel:   m.claudeModel,
			HistoryFile:   plan.file,
			SessionKind:   plan.kind,
		})
	}
	if err != nil {
		m.pendingTranscript = nil
		// A non-nil m.chat means this launch was an /agents switch commit,
		// not the original one — the session it is replacing is still alive
		// and untouched (nothing has cancelled its turn or closed its client
		// yet), so there IS something to fall back to. Report it there and
		// stay, rather than quitting a working session over a switch that
		// didn't even get as far as the agent that failed.
		if m.chat != nil && resuming {
			m.chat.AppendStatus(fmt.Sprintf("Could not reopen that session: %v. Staying in this one.", err))
			m.activeView = viewChat
			return m, nil
		}
		if m.chat != nil && m.programSwitch != nil {
			sw := m.programSwitch
			m.programSwitch = nil
			m.chat.AppendStatus(fmt.Sprintf(
				"Could not switch to %s: %v. Staying on %s. Your saved choice was not changed.",
				sw.to, err, sw.from))
			m.activeView = viewChat
			return m, nil
		}
		if m.chat != nil && m.featuresRelaunch != nil {
			m.abandonFeaturesRelaunch()
			m.chat.AppendStatus(fmt.Sprintf("Could not restart the agent: %v. %s", err, featuresNotApplied))
			m.activeView = viewChat
			return m, nil
		}
		if m.chat != nil {
			m.chat.AppendStatus(fmt.Sprintf("Could not switch to %s: %v. Staying on %s.", agent.ID, err, m.agent.ID))
			m.activeView = viewChat
			return m, nil
		}
		// The original launch: nothing to fall back to, so this is the
		// gate's problem — re-raise it as a blocked report rather than open
		// a chat that cannot talk.
		return m.haltOnLaunchFailure(agent, err)
	}

	// The new client built cleanly, so the switch (if this is one) is
	// actually happening now: stop the outgoing turn and close the
	// connection reaching it. clientBox.set below would otherwise overwrite
	// b.c without closing it (see clientBox's own doc comment).
	if m.chat != nil {
		m.chat.Retire()
		m.chatClient.retire(m.sessionID)
	}
	m.chatClient.set(c)
	m.sessionID = plan.id
	m.featuresRelaunch = nil

	chatModel := chat.NewChatModelForFlagship(c, agent.ID, agent.Name, setupVerified).
		WithHubClient(m.hub()).
		WithAgentPrograms()
	// Full access confirmed by hand was for the session it was confirmed in.
	sameSession := !resuming && agent.ID == m.agent.ID
	if m.chat == nil || (m.chat.InFullAccess() && !sameSession) {
		chatModel = startMode(agent, chatModel)
	} else {
		chatModel = chatModel.WithModeOf(*m.chat, sameSession)
	}
	if len(m.pendingTranscript) > 0 {
		// Set only on the switch path (switchAgent) — a fresh launch never
		// has one, so this is a no-op there.
		chatModel = chatModel.WithMessages(m.pendingTranscript)
		m.pendingTranscript = nil
	}
	if m.fullAccessNotice != "" {
		chatModel = chatModel.WithNotice(m.fullAccessNotice)
		// It explains this launch only; an /agents switch must not repeat it.
		m.fullAccessNotice = ""
	}
	m = m.drainDaemonNotice()
	if m.launchNotice != "" {
		chatModel = chatModel.WithNotice(m.launchNotice)
		m.launchNotice = ""
	}
	if plan.notice != "" {
		chatModel = chatModel.WithNotice(plan.notice)
	}
	chatModel = m.pruneOldChats(chatModel, plan.id)
	chatModel = m.noteAutomaticFeatures(agent, chatModel)
	if m.updateCheck {
		// Once per launch; an /agents switch must not check again.
		chatModel = chatModel.WithUpdateCheck()
		m.updateCheck = false
		// The conversation an update closed comes back on the launch after it.
		if resumed, err := chat.TakeResumedConversation(); err != nil {
			chatModel = chatModel.WithNotice("Could not restore the conversation from before the update: " + err.Error())
		} else if len(resumed) > 0 {
			chatModel = chatModel.WithMessages(resumed)
		}
		chatModel = noteWhatsNew(chatModel)
	}
	chatModel = m.withStartupModel(agent, chatModel, m.gateChatModel)
	m.gateChatModel = ""
	m.chat = &chatModel
	m.agent = agent
	m.reopened = resuming
	m.commitProgramSwitch(agent)
	m.activeView = viewChat

	var cmds []tea.Cmd
	cmds = append(cmds, m.chat.Init())
	if m.width > 0 && m.height > 0 {
		cmds = append(cmds, m.sizeCmd())
	}

	return m, tea.Batch(cmds...)
}
