// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package providers owns the provider setup screen shared by startup and chat.
package providers

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/gaiamodel"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/setupapi"
	"github.com/amd/gaia/tui/internal/ui/theme"
	"github.com/charmbracelet/bubbles/spinner"
	"github.com/charmbracelet/bubbles/textinput"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
)

type SelectedMsg struct{ ID string }
type ClosedMsg struct{}
type loadedMsg struct {
	source    *lemonade.Client
	providers []lemonade.Provider
	err       error
	// restoreErr is why a saved key could not be handed back to Lemonade.
	restoreErr error
	// started is when the read was sent, so a slow one cannot undo a newer one.
	started time.Time
	// server is the one-line Model server summary; empty when unreadable.
	server string
}
type modelsMsg struct {
	source   *lemonade.Client
	entries  []lemonade.Entry
	capacity string
	err      error
	// note is a warning about an otherwise successful connect — the key
	// works, but could not be kept for the next session. noteDetail is the
	// full reason.
	note       string
	noteDetail string
}

// Pull messages carry their download's channel so a cancelled download's late
// result is never taken for a newer one's.
type pullProgressMsg struct {
	ch chan tea.Msg
	p  lemonade.PullProgress
}
type pullDoneMsg struct {
	ch  chan tea.Msg
	id  string
	err error
}
type clearedMsg struct {
	source *lemonade.Client
	err    error
}

// gatewayProbedMsg is whether the AMD gateway's host answered. seq orders
// checks; connect is set when the read that scheduled it may open the key form.
type gatewayProbedMsg struct {
	source  *lemonade.Client
	err     error
	seq     int
	connect bool
}

// probeGateway is a var so tests reach no network.
var probeGateway = lemonade.ProbeGatewayFrom

type Model struct {
	spin          spinner.Model
	ctx           context.Context
	cancel        context.CancelFunc
	search        string
	client        *lemonade.Client
	providers     []lemonade.Provider
	selected      int
	stage         string
	fields        []textinput.Model
	focus         int
	entries       []lemonade.Entry
	capacity      string
	pulling       *lemonade.Entry
	pullCh        chan tea.Msg
	pullCancel    context.CancelFunc
	pullLine      string
	busy          bool
	activity      string
	note          string
	width, height int
	// setupStep is the first-run step that installs Lemonade, or 0 once it
	// is past; while it is pending an unreachable Lemonade is expected.
	setupStep int
	// down is set while the last provider read found no Lemonade at all.
	down bool
	// readAt is when the provider read now shown was sent.
	readAt time.Time
	// read is set once a provider read has landed; until then no row can say
	// whether a key is saved.
	read bool
	// listRead is set once a read returned the provider list. A failed read
	// proves nothing absent, so registering waits for this, not for read.
	listRead bool
	// autoConnect opens the chosen provider's key form once the first
	// provider read lands (see WithConnect).
	autoConnect bool
	// detail is the full account behind note — route, alternatives, log path —
	// shown by `d` while detailNote is still the note on screen.
	detail     string
	detailNote string
	showDetail bool
	// server names the Lemonade in use and the backend its chat model runs on.
	server string
	// The "add" stage: the pasted link, what checking it found, and the
	// quantization chosen. The "remove" stage confirms removing removing.
	addInput  textinput.Model
	addReport *gaiamodel.Report
	addQuant  string
	// addNeedsGAIA: no `gaia` command to check links with, so enter opens the install page.
	addNeedsGAIA bool
	removing     *lemonade.Entry
	// focusID is the model to focus once the list next loads; afterRefresh
	// the note to show then.
	focusID      string
	afterRefresh string
	// currentModel is the model chat runs on, which can't be removed.
	currentModel  string
	missingModels map[string]bool
	// gatewayChecked is set once a reachability check of the AMD gateway has
	// answered; gatewayErr is what it found (nil: the host answered).
	gatewayChecked bool
	gatewayErr     error
	// gatewaySeq is the newest check sent; an older answer is dropped.
	gatewaySeq int
}

var names = lemonade.ChatProviders

func New(base string, width, height int) Model {
	ctx, cancel := context.WithCancel(context.Background())
	spin := spinner.New()
	spin.Spinner = spinner.Dot
	spin.Style = lipgloss.NewStyle().Foreground(theme.AccentBright)
	return Model{spin: spin, client: lemonade.New(base), ctx: ctx, cancel: cancel, stage: "providers", width: width, height: height}
}
func (m Model) Init() tea.Cmd {
	c := m.client
	return func() tea.Msg {
		// Lemonade forgets a pasted key when it restarts; give it back any key
		// kept from an earlier session before reading which providers have one.
		var restoreErr error
		for _, name := range names[1:] {
			err := restoreKey(name)
			if err != nil && restoreErr == nil {
				restoreErr = err
			}
			// A daemon that would not start fails the same way for every
			// provider; trying again only doubles the wait.
			if daemonUnreachable(err) {
				break
			}
		}
		started := time.Now()
		p, e := c.Providers(m.ctx)
		msg := loadedMsg{source: c, providers: p, err: e, restoreErr: restoreErr, started: started}
		if e == nil {
			if info, err := c.ServerInfo(m.ctx); err == nil {
				msg.server = localServerLine(info)
			}
		}
		return msg
	}
}

// localServerLine describes Lemonade under the Local row. A cloud model it
// is serving belongs to that provider's row, not here.
func localServerLine(info lemonade.ServerInfo) string {
	info.Chat = info.LocalChat
	return info.StatusLine()
}

// WithSetupStep tells the panel Lemonade is still first-run step n, so its
// absence reads as a step not reached rather than a fault.
func (m Model) WithSetupStep(n int) Model { m.setupStep = n; return m }

// WithCurrentModel names the model chat runs on, so it is not removed from under it.
func (m Model) WithCurrentModel(id string) Model { m.currentModel = id; return m }

// WithMissingModels marks models this provider still lists after answering 404.
func (m Model) WithMissingModels(ids map[string]bool) Model { m.missingModels = ids; return m }

// WithCurrent opens the panel on the provider chat runs on now, so enter
// continues with it; an unknown name leaves Local first.
func (m Model) WithCurrent(provider string) Model {
	for i, name := range names {
		if name == provider {
			m.selected = i
		}
	}
	return m
}

// WithConnect opens the panel on provider and goes straight to its key form
// once the provider read lands — for a choice the user already made elsewhere.
// A provider the panel does not offer leaves it on the list.
func (m Model) WithConnect(provider string) Model {
	for i, name := range names {
		if name == provider && name != "local" {
			m.selected, m.autoConnect = i, true
		}
	}
	return m
}

func (m Model) chosen() string { return names[m.selected] }

// checkGateway asks whether the AMD gateway this Lemonade is set up for
// answers, so the list can say so before anyone picks it. connect lets the
// answer open the key form.
func (m Model) checkGateway(connect bool) (Model, tea.Cmd) {
	m.gatewaySeq++
	c, ctx, base, seq := m.client, m.ctx, "", m.gatewaySeq
	for _, p := range m.providers {
		if p.Name == "amd" {
			base = p.BaseURL
		}
	}
	return m, func() tea.Msg {
		return gatewayProbedMsg{source: c, err: probeGateway(ctx, c.BaseURL, base), seq: seq, connect: connect}
	}
}

// gatewayDisabled reports whether the AMD gateway was found unreachable.
func (m Model) gatewayDisabled() bool {
	var u *lemonade.UnreachableError
	return m.gatewayChecked && errors.As(m.gatewayErr, &u)
}

// gatewayNote is what enter on an unreachable gateway says.
func (m Model) gatewayNote() string {
	var u *lemonade.UnreachableError
	if errors.As(m.gatewayErr, &u) {
		return u.Brief() + ". Connect to it, then press r to check again."
	}
	return ""
}

// openSetup is enter on a cloud provider: its key form, registering the
// provider with Lemonade first when a read has proved it absent.
func (m Model) openSetup() (Model, tea.Cmd) {
	m = m.setup()
	// Only once a read proves it absent: registering over a provider not yet
	// read would replace another gateway's settings.
	if m.listRead && !m.listed(m.chosen()) && m.formProvider().BaseURL != "" {
		return m, tea.Batch(textinput.Blink, m.register())
	}
	return m, textinput.Blink
}

// waiting is true when Lemonade is absent only because setup has not
// installed it yet.
func (m Model) waiting() bool { return m.down && m.setupStep > 0 }

// explain turns a Lemonade error into the note shown under the panel.
func (m Model) explain(err error) Model {
	if m.setupStep > 0 && errors.Is(err, lemonade.ErrUnreachable) {
		return m.withDetail(fmt.Sprintf("Lemonade isn't installed yet — setup step %d installs it. "+
			"Choose a provider once that step is done: close this panel and press enter to start it.", m.setupStep), "")
	}
	return m.withDetail(daemon.Brief(err), err.Error())
}

// withDetail shows note and keeps detail behind `d` when it says more.
func (m Model) withDetail(note, detail string) Model {
	m.note = note
	m.showDetail = false
	m.detail, m.detailNote = "", ""
	if detail != "" && detail != note {
		m.detail, m.detailNote = detail, note
	}
	return m
}

// hasDetail reports whether the note on screen has more behind `d`.
func (m Model) hasDetail() bool { return m.detail != "" && m.note == m.detailNote }

// restoreNote is the status line for a saved key that could not be handed back.
func restoreNote(err error) (note, detail string) {
	var start *daemon.StartError
	if errors.As(err, &start) && start.NoCLI {
		return "Saved keys need GAIA's background service, which this install doesn't include; a pasted key lasts this session.",
			"No saved key could be restored: " + strings.TrimSuffix(err.Error(), ".") + ". " + keyAlternative + "."
	}
	detail = "Could not check for a saved key: " + strings.TrimSuffix(err.Error(), ".") +
		". Until it is restored, a provider may show \"key needed\" while one is saved."
	var b daemon.Briefer
	if errors.As(err, &b) {
		return strings.TrimSuffix(b.Brief(), ".") + ", then press r.", detail
	}
	return "Could not check for a saved key: " + strings.TrimSuffix(err.Error(), ".") + ". Press r to retry.", detail
}

// register lists the chosen provider with Lemonade — the settings the form
// shows, without a key — because Lemonade reports an environment key only for
// a provider it has registered, and a kept key can only be restored into one.
// A Lemonade that has never seen the provider otherwise reads "key needed" and
// a blank connect finds no models, with a key saved.
func (m Model) register() tea.Cmd {
	c, p := m.client, m.formProvider()
	return func() tea.Msg {
		if err := c.Configure(m.ctx, p, ""); err != nil {
			return loadedMsg{source: c, err: err, started: time.Now()}
		}
		restoreErr := restoreKey(p.Name)
		started := time.Now()
		providers, err := c.Providers(m.ctx)
		return loadedMsg{source: c, providers: providers, err: err, restoreErr: restoreErr, started: started}
	}
}
func (m Model) listed(name string) bool {
	for _, p := range m.providers {
		if p.Name == name {
			return true
		}
	}
	return false
}

// keyStatus reports whether the chosen provider already has a credential,
// read live from m.providers rather than a value snapshotted at setup() time
// — so it stays correct across a key clear (Ctrl+D) or a provider chosen
// before the initial Providers() fetch has landed.
func (m Model) keyStatus() (env, runtime bool) {
	for _, p := range m.providers {
		if p.Name == m.chosen() {
			return p.EnvKey, p.RuntimeKey
		}
	}
	return false, false
}

// keyFindsNoModels reports whether the chosen provider's key discovered nothing.
func (m Model) keyFindsNoModels() bool {
	for _, p := range m.providers {
		if p.Name == m.chosen() {
			return p.KeyFindsNoModels()
		}
	}
	return false
}
func (m Model) fetchModels() tea.Cmd {
	c, p, ctx := m.client, m.chosen(), m.ctx
	return func() tea.Msg { return loadCatalog(ctx, c, p) }
}

func modelMemoryLine(c lemonade.Capacity) string {
	return fmt.Sprintf("This PC: %.1f GB for models (%s)", c.WithAppHeadroom().DecimalMemoryGB(), c.MemorySource)
}

// loadCatalog lists provider's models. For local ones it first reads what this
// PC can hold; when that fails every download is refused rather than guessed.
func loadCatalog(ctx context.Context, c *lemonade.Client, provider string) modelsMsg {
	var capacity lemonade.Capacity
	var capErr error
	line := ""
	if provider == "local" {
		capacity, capErr = c.Capacity(ctx)
		if capErr != nil {
			line = "Downloads disabled: could not read this PC's memory from Lemonade (" + capErr.Error() + ")"
		} else {
			line = modelMemoryLine(capacity)
			if capacity.DiskFreeGB >= 0 {
				line += fmt.Sprintf(" · %.0f GB disk free", capacity.DiskFreeGB)
			}
		}
	}
	var added []lemonade.Recommended
	note := ""
	if provider == "local" {
		var err error
		if added, err = readCustomModels(); err != nil {
			note = "Your added models aren't listed: " + err.Error()
		}
	}
	var plan setupapi.Plan
	if provider == "local" {
		plan = readSetupPlan(ctx, newSetupAPI())
	}
	entries, err := c.Catalog(ctx, provider, capacity, capErr, npuVerdict(plan), added...)
	if provider == "local" && err == nil {
		applyFloorFit(entries, plan)
		chosen, cerr := readChosenModels()
		if cerr != nil {
			note = "The model you chose last isn't listed: " + cerr.Error()
		}
		entries = lemonade.OnlyProvenNPU(entries, chosen)
		entries = lemonade.OnlyTestedEngines(entries, chosen, readExperimental())
	}
	return modelsMsg{source: c, entries: entries, capacity: line, err: err, note: note}
}

// newSetupAPI and planTimeout are hooks so tests reach no daemon.
var (
	newSetupAPI = func() setupapi.API { return setupapi.NewAttachedDaemon() }
	planTimeout = 10 * time.Second
)

// The local picker already reads setup for the NPU. The same plan knows the
// model server's configuration and whether document search shares its memory.
func readSetupPlan(ctx context.Context, api setupapi.API) setupapi.Plan {
	ctx, cancel := context.WithTimeout(ctx, planTimeout)
	defer cancel()
	plan, err := api.Plan(ctx)
	if err != nil {
		return setupapi.Plan{}
	}
	return plan
}

// Only tighten the local estimate. The plan's memory check cannot override a
// disk failure, an unavailable engine or an unknown model size.
func applyFloorFit(entries []lemonade.Entry, plan setupapi.Plan) {
	for i := range entries {
		e := &entries[i]
		if e.Recommended == nil || !e.Recommended.Floor || !e.Fits || e.FitUnknown || e.Unavailable() {
			continue
		}
		for _, row := range plan.Catalog {
			if row.Fits == nil || !lemonade.SameLocalID(row.ID, e.Model.ID) {
				continue
			}
			if *row.Fits {
				e.Tight = e.Tight || row.Tight
			} else if row.FitCode != nil && *row.FitCode == "memory" && row.FitReason != nil {
				e.Fits, e.Tight, e.Reason = false, false, *row.FitReason
			}
			break
		}
	}
}

// A plan that cannot be read is unknown, never "no NPU".
func npuVerdict(plan setupapi.Plan) lemonade.NPUVerdict {
	if plan.NPU == nil {
		return lemonade.NPUVerdict{}
	}
	reasons := make([]string, 0, len(plan.NPU.Problems))
	for _, p := range plan.NPU.Problems {
		reasons = append(reasons, strings.TrimSpace(strings.TrimRight(p.Title+" "+p.Fix, ".")))
	}
	return lemonade.NPUVerdict{
		Present: plan.NPU.Present,
		Ready:   plan.NPU.Ready,
		Known:   true,
		Reasons: reasons,
	}
}

func waitPull(ch chan tea.Msg) tea.Cmd {
	return func() tea.Msg {
		msg, ok := <-ch
		if !ok {
			return nil
		}
		return msg
	}
}

// startPull downloads e in the background and reports progress on m.pullCh.
func (m Model) startPull(e lemonade.Entry) (Model, tea.Cmd) {
	ctx, cancel := context.WithCancel(m.ctx)
	ch := make(chan tea.Msg, 16)
	c := m.client
	go func() {
		err := c.Pull(ctx, e, func(p lemonade.PullProgress) {
			// Drop progress rather than stall the download, and keep the last
			// slot free so the final message below never blocks once the
			// panel stops reading (the user pressed esc).
			if len(ch) < cap(ch)-1 {
				ch <- pullProgressMsg{ch: ch, p: p}
			}
		})
		ch <- pullDoneMsg{ch: ch, id: e.Model.ID, err: err}
		close(ch)
	}()
	m.stage = "download"
	m.pulling = &e
	m.pullCh = ch
	m.pullCancel = cancel
	m.pullLine = "Starting download"
	m.note = ""
	return m, tea.Batch(m.spin.Tick, waitPull(ch))
}

func entryName(e lemonade.Entry, provider string) string {
	if e.Recommended != nil && e.Recommended.Label != "" {
		return e.Recommended.Label
	}
	if _, twin := catalog.VisionOriginal(e.Model.ID); twin && !e.Model.Cloud() {
		return lemonade.LocalLabel(e.Model.ID)
	}
	return strings.TrimPrefix(e.Model.ID, provider+".")
}

func entryStatus(e lemonade.Entry) string {
	switch {
	case e.Unavailable():
		return "unavailable"
	case e.Model.Cloud():
		return ""
	case e.Model.Downloaded && e.Tight:
		return "downloaded · tight"
	case e.Model.Downloaded && !e.Fits && !e.FitUnknown:
		return "downloaded · may not fit"
	case e.Model.Downloaded:
		return "downloaded"
	case e.FitUnknown:
		return "fit unknown"
	case e.Fits && e.Tight:
		return fmt.Sprintf("download %.1f GB · tight", e.SizeGB())
	case e.Fits:
		return fmt.Sprintf("download %.1f GB", e.SizeGB())
	case e.SizeGB() > 0:
		return fmt.Sprintf("won't fit · %.0f GB", e.SizeGB())
	default:
		return "won't fit"
	}
}
func (m Model) setup() Model {
	p := lemonade.Provider{Name: m.chosen(), Header: "Authorization", Prefix: "Bearer "}
	if p.Name == "fireworks" {
		p.BaseURL = lemonade.FireworksURL
	}
	if p.Name == "amd" {
		p.BaseURL = lemonade.AMDGatewayURL
		p.Header = lemonade.AMDGatewayAuthHeader
		p.Prefix = ""
	}
	for _, existing := range m.providers {
		if existing.Name == p.Name {
			p = existing
		}
	}
	// The Fireworks destination is fixed even if another client edited it.
	if p.Name == "fireworks" {
		p.BaseURL = lemonade.FireworksURL
		p.Header = "Authorization"
		p.Prefix = "Bearer "
	}
	// AMD's gateway rejects any other header, so one stored by an earlier
	// client is corrected here rather than resent and 401'd.
	if p.Name == "amd" && lemonade.IsAMDGateway(p.BaseURL) {
		p.Header = lemonade.AMDGatewayAuthHeader
		p.Prefix = ""
	}
	values := []string{p.BaseURL, p.Header, p.Prefix, ""}
	m.fields = make([]textinput.Model, 4)
	for i, value := range values {
		f := textinput.New()
		f.SetValue(value)
		f.CharLimit = 2048
		f.Prompt = ""
		m.fields[i] = f
	}
	m.fields[3].EchoMode = textinput.EchoPassword
	m.fields[3].EchoCharacter = '•'
	m.fields[3].Placeholder = m.keyPlaceholder()
	m.focus = 3
	if p.Name == "amd" && p.BaseURL == "" {
		m.focus = 0
	}
	m.fields[m.focus].Focus()
	m.stage = "setup"
	m.note = ""
	return m
}

// formProvider is the provider the setup form describes, without its key.
func (m Model) formProvider() lemonade.Provider {
	return lemonade.Provider{Name: m.chosen(), BaseURL: strings.TrimSpace(m.fields[0].Value()),
		Header: strings.TrimSpace(m.fields[1].Value()), Prefix: m.fields[2].Value()}
}

func (m Model) keyPlaceholder() string {
	if env, runtime := m.keyStatus(); env || runtime {
		return "A key is already set — Enter connects"
	}
	return "Paste API key"
}
func (m Model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	if m.ctx.Err() != nil {
		return m, nil
	}
	switch v := msg.(type) {
	case spinner.TickMsg:
		if m.busy || m.stage == "download" {
			var cmd tea.Cmd
			m.spin, cmd = m.spin.Update(msg)
			return m, cmd
		}
		return m, nil
	case tea.WindowSizeMsg:
		m.width = v.Width
		m.height = v.Height
		return m, nil
	case loadedMsg:
		if v.source != nil && v.source != m.client {
			return m, nil
		}
		if v.started.Before(m.readAt) {
			return m, nil
		}
		m.readAt = v.started
		m.read = true
		m.server = v.server
		// A failed read keeps what is known rather than forgetting every key.
		if v.err == nil || v.providers != nil {
			m.providers = v.providers
			m.listRead = true
		}
		wasWaiting := m.waiting()
		m.down = errors.Is(v.err, lemonade.ErrUnreachable)
		switch {
		case v.err != nil:
			m = m.explain(v.err)
		case v.restoreErr != nil && (m.note == "" || wasWaiting):
			// Shown when the picker opens; a re-read keeps the note on what just happened.
			m = m.withDetail(restoreNote(v.restoreErr))
		case wasWaiting:
			m.note = ""
		}
		if m.stage == "setup" {
			m.fields[3].Placeholder = m.keyPlaceholder()
		}
		ready := m.autoConnect && m.stage == "providers" && v.err == nil
		var probe tea.Cmd
		m, probe = m.checkGateway(ready && m.chosen() == "amd")
		// The gateway's key form waits for its network check.
		if ready && m.chosen() != "amd" {
			m.autoConnect = false
			next, cmd := m.openSetup()
			return next, tea.Batch(cmd, probe)
		}
		return m, probe
	case gatewayProbedMsg:
		if (v.source != nil && v.source != m.client) || v.seq != m.gatewaySeq {
			return m, nil
		}
		m.gatewayChecked, m.gatewayErr = true, v.err
		if v.connect && m.autoConnect && m.stage == "providers" && m.chosen() == "amd" {
			m.autoConnect = false
			if m.gatewayDisabled() {
				m = m.withDetail(m.gatewayNote(), v.err.Error())
				return m, nil
			}
			return m.openSetup()
		}
		return m, nil
	case modelsMsg:
		if v.source != nil && v.source != m.client {
			return m, nil
		}
		m.busy = false
		if v.err != nil {
			m = m.explain(v.err)
			return m, nil
		}
		m.capacity = v.capacity
		if len(v.entries) == 0 {
			m.entries = nil
			if m.stage == "models" {
				if m.chosen() == "local" {
					m.stage = "providers"
				} else {
					m = m.setup()
				}
			}
			m.note = "No chat models discovered. Check the key, model access, and gateway URL; then retry."
			if m.chosen() == "local" {
				m.note = "Lemonade lists no local chat models. Update Lemonade, then retry."
			}
			// The key Lemonade holds may have changed; the list must show that.
			return m, m.Init()
		}
		m.entries = v.entries
		m.stage = "models"
		m.search = ""
		m.focus = 0
		for i, e := range m.entries {
			if e.Selectable() {
				m.focus = i
				break
			}
		}
		if m.focusID != "" {
			for i, e := range m.entries {
				if e.Model.ID == m.focusID || (e.Recommended != nil && e.Recommended.Matches(m.focusID)) {
					m.focus = i
				}
			}
			m.focusID = ""
		}
		m = m.withDetail(v.note, v.noteDetail)
		if m.afterRefresh != "" && v.note == "" {
			m.note = m.afterRefresh
		}
		m.afterRefresh = ""
		return m, m.Init()
	case customCheckedMsg:
		return m.onChecked(v)
	case customRemovedMsg:
		return m.onRemoved(v)
	case pullProgressMsg:
		if v.ch != m.pullCh || m.stage != "download" {
			return m, nil
		}
		m.pullLine = pullLine(v.p)
		return m, waitPull(m.pullCh)
	case pullDoneMsg:
		if v.ch != m.pullCh || m.stage != "download" {
			return m, nil
		}
		if m.pullCancel != nil {
			m.pullCancel()
			m.pullCancel = nil
		}
		m.pulling = nil
		if v.err != nil {
			m.stage = "models"
			m.note = v.err.Error()
			return m, nil
		}
		id := v.id
		m.cancel()
		return m, func() tea.Msg { return SelectedMsg{ID: id} }
	case clearedMsg:
		if v.source != nil && v.source != m.client {
			return m, nil
		}
		m.busy = false
		if v.err != nil {
			m = m.explain(v.err)
		} else {
			m.note = "Key cleared, here and for future sessions. An environment key, if set, remains active."
			// Reflect the clear immediately rather than waiting on the
			// m.Init() refresh below to land — otherwise the "key already
			// configured" notice keeps claiming a key that was just removed
			// for however long that request takes.
			for i := range m.providers {
				if m.providers[i].Name == m.chosen() {
					m.providers[i].RuntimeKey = false
				}
			}
		}
		return m, m.Init()
	case tea.KeyMsg:
		if v.String() == "ctrl+c" {
			m.fields = nil
			m.stage = "closing"
			m.cancel()
			return m, tea.Quit
		}
		if m.stage == "download" {
			if v.String() == "esc" && m.pullCancel != nil {
				m.pullCancel()
				m.pullCancel = nil
				m.pullCh = nil
				m.pulling = nil
				m.stage = "models"
				m.note = "Download stopped."
			}
			return m, nil
		}
		if m.busy {
			if v.String() == "esc" {
				m.cancel()
				m.stage = "closing"
				m.fields = nil
				return m, func() tea.Msg { return ClosedMsg{} }
			}
			return m, nil
		}
		switch m.stage {
		case "add":
			return m.updateAdd(v)
		case "remove":
			return m.updateRemove(v)
		}
		if v.String() == "esc" {
			if m.stage == "providers" {
				m.cancel()
				return m, func() tea.Msg { return ClosedMsg{} }
			}
			m.fields = nil
			m.stage = "providers"
			m.note = ""
			return m, nil
		}
		switch m.stage {
		case "providers":
			switch v.String() {
			case "d":
				m.showDetail = m.hasDetail() && !m.showDetail
			case "up":
				m.selected = (m.selected + len(names) - 1) % len(names)
			case "down", "tab":
				m.selected = (m.selected + 1) % len(names)
			case "enter":
				// Nothing to connect to until setup installs Lemonade.
				if m.waiting() {
					return m, nil
				}
				if m.chosen() == "local" {
					m.busy = true
					m.activity = "Loading models"
					return m, tea.Batch(m.spin.Tick, m.fetchModels())
				}
				if m.chosen() == "amd" && m.gatewayDisabled() {
					m = m.withDetail(m.gatewayNote(), m.gatewayErr.Error())
					return m, nil
				}
				m.autoConnect = false
				return m.openSetup()
			case "r":
				return m, m.Init()
			}
		case "models":
			entries := m.filteredEntries()
			switch v.String() {
			case "up":
				m.focus = max(0, m.focus-1)
			case "down", "tab":
				m.focus = max(0, min(len(entries)-1, m.focus+1))
			case "enter":
				if m.focus < 0 || m.focus >= len(entries) {
					return m, nil
				}
				e := entries[m.focus]
				if !e.Selectable() {
					reason := e.Reason
					if reason == "" && e.Recommended != nil {
						reason = e.Recommended.Note
					}
					m.note = entryName(e, m.chosen()) + " can't be used here: " + reason
					return m, nil
				}
				if e.NeedsDownload() {
					return m.startPull(e)
				}
				id := e.Model.ID
				m.cancel()
				return m, func() tea.Msg { return SelectedMsg{ID: id} }
			case "ctrl+r":
				m.busy = true
				m.note = ""
				m.activity = "Refreshing models"
				return m, tea.Batch(m.spin.Tick, m.fetchModels())
			case "ctrl+a":
				if m.chosen() == "local" {
					return m.openAdd()
				}
			case "ctrl+x", "delete":
				if m.chosen() == "local" && m.focus >= 0 && m.focus < len(entries) {
					return m.openRemove(entries[m.focus]), nil
				}
			case "backspace":
				r := []rune(m.search)
				if len(r) > 0 {
					m.search = string(r[:len(r)-1])
					m.focus = 0
					m.note = ""
				}
			default:
				if v.Type == tea.KeyRunes {
					m.search += string(v.Runes)
					m.focus = 0
					m.note = ""
				}
			}
		case "setup":
			switch v.String() {
			case "tab", "shift+tab":
				m.fields[m.focus].Blur()
				if m.chosen() == "fireworks" {
					m.focus = 3
				} else if v.String() == "tab" {
					m.focus = (m.focus + 1) % 4
				} else {
					m.focus = (m.focus + 3) % 4
				}
				return m, m.fields[m.focus].Focus()
			case "ctrl+d":
				m.fields[3].SetValue("")
				m.busy = true
				m.note = ""
				m.activity = "Clearing key"
				c, p := m.client, m.chosen()
				return m, tea.Batch(m.spin.Tick, func() tea.Msg {
					if err := c.Clear(m.ctx, p); err != nil {
						return clearedMsg{source: c, err: err}
					}
					// A kept copy would come straight back on the next launch.
					if err := forgetKey(p); err != nil {
						return clearedMsg{source: c, err: keptCopyError{err}}
					}
					return clearedMsg{source: c}
				})
			case "enter":
				p := m.formProvider()
				key := strings.TrimSpace(m.fields[3].Value())
				m.fields[3].SetValue("")
				m.busy = true
				m.note = ""
				m.activity = "Connecting"
				c := m.client
				return m, tea.Batch(m.spin.Tick, func() tea.Msg {
					if err := c.Configure(m.ctx, p, key); err != nil {
						return modelsMsg{source: c, err: err}
					}
					msg := loadCatalog(m.ctx, c, p.Name)
					if key != "" && msg.err == nil && len(msg.entries) == 0 {
						// Lemonade now holds the key that found nothing; put the kept
						// one back so a mistyped key does not break a working provider.
						// A failed listing says nothing about the key, so it stays.
						if err := c.Clear(m.ctx, p.Name); err != nil {
							return modelsMsg{source: c, err: fmt.Errorf(
								"That key found no models, and Lemonade would not drop it, so it is still in use: %w", err)}
						}
						restoreKey(p.Name)
						return msg
					}
					// Kept only once it has proven to work: a key that discovers
					// nothing would be replayed into every later session.
					if msg.err != nil || key == "" || len(msg.entries) == 0 {
						return msg
					}
					if err := rememberKey(p.Name, key); err != nil {
						msg.note = "Connected for this session only; the key wasn't saved. " + daemon.Brief(err)
						msg.noteDetail = "The key could not be kept for the next session: " + err.Error()
					}
					return msg
				})
			}
			var cmd tea.Cmd
			m.fields[m.focus], cmd = m.fields[m.focus].Update(msg)
			return m, cmd
		}
	}
	if m.stage == "setup" {
		var cmd tea.Cmd
		m.fields[m.focus], cmd = m.fields[m.focus].Update(msg)
		return m, cmd
	}
	return m, nil
}
func (m Model) filteredEntries() []lemonade.Entry {
	var out []lemonade.Entry
	needle := strings.ToLower(m.search)
	for _, e := range m.entries {
		if strings.Contains(strings.ToLower(e.Model.ID), needle) || strings.Contains(strings.ToLower(entryName(e, m.chosen())), needle) {
			out = append(out, e)
		}
	}
	return out
}

// gatewayDesc is the AMD row's line: whether its network answers, and only
// when it does, what its key found.
func (m Model) gatewayDesc(keyDesc string) string {
	var u *lemonade.UnreachableError
	switch {
	case !m.gatewayChecked:
		return keyDesc + " · checking the network"
	case errors.Is(m.gatewayErr, lemonade.ErrCannotCheck):
		return keyDesc
	case errors.As(m.gatewayErr, &u):
		return u.Brief()
	case m.gatewayErr != nil:
		return "Via Lemonade · " + m.gatewayErr.Error()
	}
	return strings.Replace(keyDesc, "Via Lemonade", "Via Lemonade · network available", 1)
}

func pullLine(p lemonade.PullProgress) string {
	parts := []string{}
	if p.TotalFiles > 1 {
		parts = append(parts, fmt.Sprintf("file %d of %d", p.FileIndex, p.TotalFiles))
	}
	if p.Total > 0 {
		parts = append(parts, fmt.Sprintf("%.1f of %.1f GB", float64(p.Downloaded)/1e9, float64(p.Total)/1e9))
	}
	parts = append(parts, fmt.Sprintf("%.0f%%", p.Percent))
	return strings.Join(parts, " · ")
}

func (m Model) View() string {
	w := max(1, m.width-4)
	title := lipgloss.NewStyle().Bold(true).Foreground(theme.AccentBright)
	lines := []string{title.Render("AI provider"), ""}
	switch m.stage {
	case "providers":
		lines = append(lines, "Choose where GAIA runs chat inference.", "")
		for i, name := range names {
			desc := "On this machine · models that fit this PC"
			if m.waiting() {
				desc = fmt.Sprintf("Available after setup step %d", m.setupStep)
			} else if name != "local" && !m.read {
				desc = "Via Lemonade · checking for a saved key"
			} else if name != "local" {
				desc = "Via Lemonade · key needed"
				for _, p := range m.providers {
					switch {
					case p.Name != name:
					case p.KeyFindsNoModels():
						desc = "Via Lemonade · key set, but it found no models — check the key"
					case p.EnvKey || p.RuntimeKey:
						desc = "Via Lemonade · key configured"
					}
				}
				if name == "amd" {
					desc = m.gatewayDesc(desc)
				}
			}
			marker := "  "
			if i == m.selected {
				marker = "› "
			}
			label := marker + lemonade.Label(name)
			switch {
			case name == "amd" && m.gatewayDisabled():
				label = lipgloss.NewStyle().Foreground(theme.Dim).Render(label)
			case i == m.selected:
				label = title.Render(label)
			}
			lines = append(lines, label, lipgloss.NewStyle().Foreground(theme.Dim).Render("    "+desc))
			if name == "local" && m.server != "" {
				lines = append(lines, lipgloss.NewStyle().Foreground(theme.Dim).Render("    "+ansi.Truncate(m.server, max(1, w-4), "…")))
			}
			lines = append(lines, "")
		}
	case "setup":
		lines = append(lines, title.Render(lemonade.Label(m.chosen())))
		if m.height < 22 {
			lines = append(lines, "Remote chat · key saved on this computer.")
			if m.chosen() == "fireworks" {
				lines = append(lines, "Usage may incur charges.")
			}
		} else if m.chosen() == "fireworks" {
			top := lemonade.TopRecommendation()
			lines = append(lines, "Chat history is sent to Fireworks AI. Usage may incur charges.", "Recommended model: "+strings.TrimPrefix(top.ID, "fireworks.")+" · "+top.Note, "Endpoint: "+lemonade.FireworksURL)
		} else {
			lines = append(lines, "Chat history is sent to your configured AMD gateway.")
		}
		if m.height >= 22 {
			lines = append(lines, "A pasted key is saved in this computer's credential store and handed back to Lemonade after it restarts.", "Provider settings are shared by clients of this Lemonade server.")
		}
		success := lipgloss.NewStyle().Foreground(theme.Success)
		warn := lipgloss.NewStyle().Foreground(theme.Warning)
		switch env, runtime := m.keyStatus(); {
		case m.keyFindsNoModels() && m.height < 22:
			lines = append(lines, warn.Render("The key set here found no models."))
		case m.keyFindsNoModels():
			lines = append(lines, warn.Render(
				"The key set for "+lemonade.Label(m.chosen())+" found no models. Check the key, model access, and gateway URL, or paste a new key."))
		case env && m.height < 22:
			lines = append(lines, success.Render("Environment key active — blank keeps it."))
		case runtime && m.height < 22:
			lines = append(lines, success.Render("Key already saved — blank keeps it."))
		case env:
			lines = append(lines, success.Render(
				"An environment key is already active for "+lemonade.Label(m.chosen())+" and takes precedence over any key entered below — leave API key blank to keep using it."))
		case runtime:
			lines = append(lines, success.Render(
				"A key is already configured for "+lemonade.Label(m.chosen())+" — leave API key blank to keep using it, or paste a new one to replace it."))
		}
		lines = append(lines, "")
		labels := []string{"Gateway URL", "Auth header", "Prefix (include trailing space for Bearer)", "API key"}
		for i := range m.fields {
			if m.chosen() == "fireworks" && i < 3 {
				continue
			}
			f := m.fields[i]
			f.Width = max(10, w-4)
			marker := "  "
			if m.focus == i {
				marker = "› "
			}
			lines = append(lines, marker+labels[i], "  "+f.View())
		}
	case "download":
		e := m.pulling
		name := ""
		if e != nil {
			name = entryName(*e, m.chosen())
		}
		lines = append(lines, title.Render("Downloading "+name), "Lemonade is downloading the model to this PC. It is selected when the download finishes.", "", m.spin.View()+" "+m.pullLine)
	case "add":
		lines = append(lines, m.addView(w)...)
	case "remove":
		lines = append(lines, m.removeView()...)
	case "models":
		entries := m.filteredEntries()
		dim := lipgloss.NewStyle().Foreground(theme.Dim)
		lines = append(lines, title.Render(lemonade.Label(m.chosen())+" models"), "Enter selects a model. Existing conversation is preserved.")
		if m.capacity != "" {
			lines = append(lines, dim.Render(m.capacity))
		}
		lines = append(lines, "Search: "+m.search, "")
		count := max(1, m.height-18) // two rows go to the group headers
		start := max(0, m.focus-count+1)
		for i := start; i < min(len(entries), start+count); i++ {
			e := entries[i]
			if group := entryGroup(e); i == start || entryGroup(entries[i-1]) != group {
				lines = append(lines, title.Render(group))
			}
			marker := "  "
			if i == m.focus {
				marker = "› "
			}
			label := entryName(e, m.chosen())
			if m.missingModels[e.Model.ID] {
				label = "Unavailable · " + label
			}
			if e.Featured() && !e.Recommended.Custom {
				label = "★ " + label
			}
			// Plain text: the whole row takes one style below.
			if e.BackendUntested() {
				label += " · " + lemonade.UntestedBackendTag
			}
			if e.Experimental() {
				label += " · " + lemonade.ExperimentalTag
			}
			if rank, note, ok := lemonade.Rank(e.Model.ID); ok {
				label += fmt.Sprintf(" · #%d %s", rank, note)
			}
			if status := entryStatus(e); status != "" {
				label += " · " + status
			}
			// One row per model: a wrapped row would push the rows above it out of the budget.
			label = ansi.Truncate(marker+label, w, "…")
			switch {
			case i == m.focus:
				lines = append(lines, title.Render(label))
			case !e.Selectable():
				lines = append(lines, dim.Render(label))
			default:
				lines = append(lines, label)
			}
		}
		if len(entries) == 0 {
			lines = append(lines, "No matching models. Backspace to change the search.")
		} else {
			lines = append(lines, fmt.Sprintf("%d of %d", m.focus+1, len(entries)))
			selected := entries[m.focus]
			details := []string{}
			if name := entryName(selected, m.chosen()); name != selected.Model.ID {
				details = append(details, selected.Model.ID)
			}
			if window := selected.Model.Window(); window > 0 {
				details = append(details, fmt.Sprintf("Context: %s tokens", formatTokens(window)))
			}
			for _, label := range selected.Model.Labels {
				switch label {
				case "tool-calling":
					details = append(details, "tool calling")
				case "vision":
					details = append(details, "images")
				case "reasoning":
					details = append(details, "reasoning")
				}
			}
			if len(details) > 0 {
				lines = append(lines, strings.Join(details, " · "))
			}
			if selected.Experimental() {
				lines = append(lines, lipgloss.NewStyle().Foreground(theme.Warning).Render(lemonade.ExperimentalWarning))
			}
			if selected.Recommended != nil && selected.Recommended.Note != "" && selected.Selectable() {
				lines = append(lines, dim.Render(selected.Recommended.Note))
			}
			if !selected.Selectable() && selected.Reason != "" {
				lines = append(lines, dim.Render("Can't use: "+selected.Reason))
			}
			if selected.Selectable() && selected.Tight {
				lines = append(lines, dim.Render(lemonade.TightNote))
			} else if selected.Selectable() && !selected.Fits && selected.Reason != "" {
				lines = append(lines, dim.Render(selected.Reason))
			}
			if selected.Selectable() && selected.LowDisk != "" {
				lines = append(lines, lipgloss.NewStyle().Foreground(theme.Warning).Render(selected.LowDisk))
			}
			if evidence := lemonade.Evidence(selected.Model.ID); evidence != "" {
				lines = append(lines, "Measured: "+evidence)
			}
		}
	}
	if m.note != "" {
		lines = append(lines, "", m.note)
	}
	if m.showDetail && m.hasDetail() {
		lines = append(lines, "", lipgloss.NewStyle().Foreground(theme.Dim).Render(m.detail))
	}
	hint := "↑/↓ choose · enter continue · r refresh · esc close"
	if m.stage == "models" {
		hint = "type to search · ↑/↓ choose · enter select · ctrl+r refresh · esc back"
		if m.chosen() == "local" {
			hint = "type to search · enter select · ctrl+a add from link · " + m.removeOrRefreshHint() + " · esc back"
		}
	}
	if m.stage == "add" && m.addNeedsGAIA {
		hint = "enter open install page · esc back"
	} else if m.stage == "add" {
		hint = "enter check · esc back"
		if m.addReport != nil && m.addReport.OK {
			hint = "enter add · esc back"
		}
		if m.addReport != nil && len(m.addReport.Variants) > 1 {
			hint = strings.Replace(hint, " · esc", " · tab quantization · esc", 1)
		}
	}
	if m.stage == "remove" {
		hint = "enter remove · esc keep"
	}
	if m.stage == "setup" {
		hint = "tab field · enter connect · ctrl+d forget key · esc back"
	}
	if m.stage == "download" {
		hint = "esc stop download"
	}
	// The full models hint is wider than 65 cells, so width alone decides too.
	if w < 65 || ansi.StringWidth(hint) > w {
		switch m.stage {
		case "models":
			hint = "type to search · ↑/↓ · enter · esc back"
			if m.chosen() == "local" {
				hint = "search · enter · ctrl+a add · " + strings.SplitN(m.removeOrRefreshHint(), " ", 2)[0] + " · esc"
			}
		case "add", "remove":
			hint = "enter · esc back"
		case "setup":
			hint = "tab field · enter connect · esc back"
		case "download":
			hint = "esc stop download"
		default:
			hint = "↑/↓ choose · enter · esc close"
		}
		if w < 40 {
			hint = "↑/↓ · enter · esc"
			switch m.stage {
			case "setup":
				hint = "tab · enter · esc"
			case "download":
				hint = "esc stop"
			}
		}
	}
	if m.waiting() && m.stage == "providers" {
		hint = "r re-check · esc close"
	}
	if m.stage == "providers" && m.hasDetail() {
		hint = "d details · " + hint
	}
	if m.busy {
		hint = m.spin.View() + " " + m.activity + "… · esc cancel"
	}
	// Keep the focused field and navigation visible on small terminals.
	var wrapped []string
	for _, line := range lines {
		wrapped = append(wrapped, strings.Split(ansi.Wrap(line, w, ""), "\n")...)
	}
	budget := max(1, m.height-4)
	if len(wrapped) > budget {
		wrapped = append(wrapped[:1], wrapped[len(wrapped)-budget+1:]...)
	}
	return lipgloss.NewStyle().Padding(1, 2).Render(strings.Join(append(wrapped, "", ansi.Truncate(hint, w, "…")), "\n"))
}

func formatTokens(n int) string {
	s := fmt.Sprint(n)
	for i := len(s) - 3; i > 0; i -= 3 {
		s = s[:i] + "," + s[i:]
	}
	return s
}

// entryGroup is the heading a picker row sits under.
func entryGroup(e lemonade.Entry) string {
	switch {
	case !e.Featured():
		return "All models"
	case e.Recommended.Custom:
		return "Added by you"
	default:
		return "Recommended"
	}
}

// removeOrRefreshHint offers ctrl+x on a model the user added, ctrl+r elsewhere.
func (m Model) removeOrRefreshHint() string {
	entries := m.filteredEntries()
	if m.focus >= 0 && m.focus < len(entries) && isCustom(entries[m.focus]) {
		return "ctrl+x remove"
	}
	return "ctrl+r refresh"
}
