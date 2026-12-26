// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"context"
	"errors"
	"fmt"
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/gaiainit"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/setupapi"
	"github.com/amd/gaia/tui/internal/textutil"
	"github.com/amd/gaia/tui/internal/ui/components"
	"github.com/amd/gaia/tui/internal/ui/status"
)

// "Where should chat run?" is a first-run step of its own, ahead of every
// download: which models setup fetches depends on the answer, and a user who
// never sees the question gets the multi-GB local download by default.

const (
	chatRowLabel   = "Chat"
	chooseChatStep = "choose where chat runs"
	providersDocs  = "https://amd-gaia.ai/docs/guides/ai-providers"
)

// ChatOption is one answer to "where should chat run?".
type ChatOption struct {
	// Provider is "local" or the Lemonade cloud provider's name.
	Provider string
	Label    string
	// TradeOff is one plain line on privacy, cost and speed.
	TradeOff string
	// Needs is what the choice takes before the first message: a download and
	// whether it fits, or a key.
	Needs string
	// Unavailable is why the choice cannot be made right now; "" when it can.
	Unavailable string
}

// ChatChosenMsg tells the host where the user chose to run chat, so a gate it
// rebuilds later, after the provider panel for example, keeps the choice.
type ChatChosenMsg struct {
	AgentID  string
	Provider string
}

// ConnectProviderMsg asks the host to open the provider panel on Provider's key
// form. The gate does not own that form: it is the same one `p` and /provider
// open, and a second copy here would fork it.
type ConnectProviderMsg struct {
	AgentID  string
	Provider string
}

// chatChooser is a runner that can be told where chat runs.
type chatChooser interface {
	WithChatProvider(provider string) Runner
}

// chatOptions lists every place chat can run, Local first. localSize is what
// the local option downloads ("" when unknown) and localFit says whether its
// model fits this PC.
func chatOptions(localSize, localFit string) []ChatOption {
	if localSize == "" {
		localSize = gaiainit.ProfileSize
	}
	out := make([]ChatOption, 0, len(lemonade.ChatProviders))
	for _, provider := range lemonade.ChatProviders {
		out = append(out, chatOption(provider, localSize, localFit))
	}
	return out
}

func chatOption(provider, localSize, localFit string) ChatOption {
	o := ChatOption{Provider: provider, Label: lemonade.Label(provider)}
	switch provider {
	case "local":
		o.TradeOff = "Private and free: nothing leaves this PC. Speed depends on this PC."
		o.Needs = strings.TrimSpace("Downloads " + localSize + " of models. " + localFit)
	case "fireworks":
		o.TradeOff = "Fast on any PC. Conversations are sent to Fireworks AI, and usage is billed to your key."
		o.Needs = "Needs a Fireworks AI API key. Downloads under 1 GB."
	case "amd":
		o.TradeOff = "Fast on any PC. Conversations are sent to your organisation's AMD LLM Gateway."
		o.Needs = "Needs your gateway key (and its URL). Downloads under 1 GB."
	default:
		o.TradeOff = "Conversations are sent to " + o.Label + "."
		o.Needs = "Needs its key. Downloads under 1 GB."
	}
	return o
}

// probeChatGateway is a var so tests reach no network.
var probeChatGateway = lemonade.ProbeGatewayFrom

// withGatewayReach marks the AMD gateway unavailable when its host does not
// answer, so the choice says "no network" before anyone picks it.
func withGatewayReach(ctx context.Context, options []ChatOption) []ChatOption {
	for i := range options {
		if options[i].Provider != "amd" {
			continue
		}
		var u *lemonade.UnreachableError
		// The first run has no gateway set up yet, so the default is the one asked about.
		if err := probeChatGateway(ctx, "", ""); errors.As(err, &u) {
			options[i].Unavailable = u.Brief()
		}
	}
	return options
}

// withChatStep puts the choice in front of the first step still to do.
func withChatStep(rep Report, options []ChatOption) Report {
	steps := rep.Steps()
	if len(steps) == 0 {
		return rep
	}
	at := steps[0]
	row := Row{
		Key: KeyChat, Label: chatRowLabel, State: StateFailed, FirstRun: true,
		Disposition: status.DispositionHalt, Fix: FixChooseChat,
		Line: "not chosen yet", Step: chooseChatStep,
		Detail: "On this PC, or with a cloud provider. The answer decides what the last step downloads.",
		Remedy: Remedy{Action: "Choose Local, Fireworks AI or AMD LLM Gateway.", Where: providersDocs},
	}
	rows := make([]Row, 0, len(rep.Rows)+1)
	rows = append(rows, rep.Rows[:at]...)
	rows = append(rows, row)
	rep.Rows = append(rows, rep.Rows[at:]...)
	rep.ChatOptions = options
	return rep
}

// connectStep is the model row's step when chat runs on a cloud provider that
// is not connected yet.
func connectStep(provider string) string {
	return "connect " + lemonade.Label(provider) + ", then a <1 GB download"
}

// connectProviderRow is the model row for a cloud provider chosen before any of
// its models: it is connected first, then setup downloads only the embedder.
func connectProviderRow(provider string) Row {
	label := lemonade.Label(provider)
	return Row{
		Key: KeyModel, State: StateFailed, FirstRun: true,
		Disposition: status.DispositionHalt, Fix: FixConnectProvider, Provider: provider,
		Line: "not connected yet", Step: connectStep(provider),
		Detail: "Paste your " + label + " key and pick a model. Setup then downloads only the " +
			"embedding model, for document search and memory.",
		Remedy: Remedy{Action: "Press p, choose " + label + ", and connect it.", Where: providersDocs},
	}
}

// readCapacity asks Lemonade what this PC can hold. A var so tests need no server.
var readCapacity = func(ctx context.Context) (lemonade.Capacity, error) {
	ctx, cancel := context.WithTimeout(ctx, lemonadeProbeTimeout)
	defer cancel()
	return lemonade.New("").Capacity(ctx)
}

// localFit says whether the local chat model fits this PC, by the same rule the
// provider panel and `gaia init` use. Before Lemonade is installed nothing can
// measure the PC, and setup then picks the model that fits.
func (l localRunner) localFit(ctx context.Context, rep Report, models []gaiainit.Model) string {
	const later = "Setup picks the model that fits this PC's memory."
	if row, ok := rep.Find(KeyLemonade); !ok || row.State != StateOK {
		return later
	}
	capacity, err := readCapacity(ctx)
	if err != nil {
		return later
	}
	chat, ok := gaiainit.Status{Models: models}.Chat()
	var npu setupapi.NPU
	known := false
	if isFLMModel(chat.ID) {
		npu, known = readNPUVerdict(ctx)
	}
	return fitLine(capacity, npu, known, chat, ok)
}

// isFLMModel reports whether the chat model runs on the Ryzen AI NPU. Only
// these models need the setup plan's NPU verdict.
func isFLMModel(id string) bool {
	return strings.HasSuffix(strings.ToLower(id), "-flm")
}

// readNPUVerdict is the plan's NPU readiness, and whether the plan was read at
// all. It attaches to a running daemon rather than starting one: a first-run
// screen must not leave a background process behind just to draw a fit line.
// A plan that can't be read is not a claim that the PC has no NPU: the caller
// must not report absence it did not observe.
var readNPUVerdict = func(ctx context.Context) (setupapi.NPU, bool) {
	return readNPUVerdictFrom(ctx, setupapi.NewAttachedDaemon())
}

func readNPUVerdictFrom(ctx context.Context, api setupapi.API) (setupapi.NPU, bool) {
	ctx, cancel := context.WithTimeout(ctx, lemonadeProbeTimeout)
	defer cancel()
	plan, err := api.Plan(ctx)
	if err != nil || plan.NPU == nil {
		return setupapi.NPU{}, false
	}
	return *plan.NPU, true
}

// fitLine says whether the local chat model fits this PC. An NPU model is
// judged by the plan's own NPU verdict first, in four states that must stay
// distinct: no NPU found says so; one that is there but can't load a model yet
// keeps the model listed and says why, with the server's reasons; a ready NPU
// is judged on memory. When the plan could not be read (known false) the line
// keeps Lemonade's memory verdict and says readiness was not checked, claiming
// neither absence nor readiness.
func fitLine(c lemonade.Capacity, npu setupapi.NPU, known bool, chat gaiainit.Model, knownSize bool) string {
	readinessUnknown := false
	if isFLMModel(chat.ID) {
		if !known {
			n, ok := c.NPU()
			if !ok {
				return chat.ID + " needs a Ryzen AI NPU, and whether this PC's NPU is ready could not be checked."
			}
			c = n
			readinessUnknown = true
		} else if !npu.Present {
			return chat.ID + " will not fit: it runs on a Ryzen AI NPU, and Lemonade reports none on this PC."
		} else if !npu.Ready {
			return chat.ID + " is not set up yet: " + npuProblemsLine(npu.Problems) +
				". It needs this PC's NPU ready before chat can run on it."
		} else {
			n, ok := c.NPU()
			if !ok {
				// The plan says the NPU is ready; Lemonade's memory report is the
				// one that can't say how much of it there is.
				return chat.ID + " needs a Ryzen AI NPU, and Lemonade reports no NPU memory for it."
			}
			c = n
		}
	}
	caveat := ""
	if readinessUnknown {
		caveat = " Whether the NPU is set up could not be checked."
	}
	// Lemonade counts GiB; shown in decimal GB with one decimal, the figure
	// the setup plan reports (model_choice.to_decimal_gb), so both agree.
	budget := c
	if !isFLMModel(chat.ID) {
		budget = c.WithAppHeadroom()
	}
	memory := fmt.Sprintf("%.1f GB for models (%s)", budget.DecimalMemoryGB(), c.MemorySource)
	have := "this PC has " + memory
	if !knownSize || chat.SizeGB == nil {
		return "Setup picks the model that fits; " + have + "." + caveat
	}
	kv := 0.0
	for _, r := range lemonade.RecommendedFor("local") {
		if r.Matches(chat.ID) {
			// The smallest model's runtime depends on vision and search.
			// Only setup knows those choices, and a resumed download may
			// report just the remaining bytes.
			if r.Floor {
				return "Setup checks " + chat.ID + " with your selected features. This PC has " + memory + "."
			}
			kv = r.KVCacheGB()
		}
	}
	if fits, why := c.Fit(*chat.SizeGB, kv); !fits {
		if budget.MemoryGB < c.MemoryGB && lemonade.RequiredMemoryGB(*chat.SizeGB, kv) > c.MemoryGB {
			return chat.ID + " will not fit: " + have + "."
		}
		return chat.ID + " will not fit: " + why + "." + caveat
	}
	if fits, _ := budget.Fit(*chat.SizeGB, kv); !fits {
		return chat.ID + ": " + have + ". " + lemonade.TightNote + caveat
	}
	return chat.ID + " fits: " + have + "." + caveat
}

// npuProblemsLine is the plan's NPU problems as one clause: the first reason's
// title and fix joined, without a trailing full stop so the caller's sentence
// keeps one. It names the first reason and counts the rest, the way the picker
// caps its own warning.
func npuProblemsLine(problems []setupapi.NPUProblem) string {
	if len(problems) == 0 {
		return "its NPU is not ready"
	}
	p := problems[0]
	line := strings.TrimSpace(p.Title + " " + p.Fix)
	line = strings.TrimRight(line, ".")
	if len(problems) > 1 {
		line += fmt.Sprintf(" (and %d more)", len(problems)-1)
	}
	return line
}

// --- the choice on screen ---------------------------------------------------

func (m Model) chatOptions() []ChatOption {
	if len(m.rep.ChatOptions) > 0 {
		return m.rep.ChatOptions
	}
	return chatOptions("", "")
}

// Choosing reports whether the screen is asking where chat runs.
func (m Model) Choosing() bool { return m.choosing }

func (m Model) openChooser() Model {
	m.choosing = true
	m.details = false
	if n := len(m.chatOptions()); m.choice >= n {
		m.choice = 0
	}
	return m
}

func (m Model) handleChooserKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	n := len(m.chatOptions())
	switch key := msg.String(); key {
	case "esc", "q":
		m.choosing = false
		return m, nil
	case "up", "k", "shift+tab":
		m.choice = (m.choice + n - 1) % n
	case "down", "j", "tab":
		m.choice = (m.choice + 1) % n
	case "enter":
		return m.chooseChat()
	case "r":
		m.choosing = false
		return m.handleKey(msg)
	default:
		if len(key) == 1 && key[0] >= '1' && int(key[0]-'0') <= n {
			m.choice = int(key[0] - '1')
		}
	}
	return m, nil
}

// chooseChat records the choice and re-checks: the step it answered is done,
// and what the remaining steps download now follows from it.
func (m Model) chooseChat() (tea.Model, tea.Cmd) {
	option := m.chatOptions()[m.choice]
	if option.Unavailable != "" {
		m.note = option.Unavailable + ". Connect to it, then press r to check again."
		return m, nil
	}
	chooser, ok := m.r.(chatChooser)
	if !ok {
		m.choosing = false
		m.note = "This screen cannot record where chat runs (the " + m.r.Label() +
			" check has no such step). Press p to choose a provider instead."
		return m, nil
	}
	m.choosing = false
	m.r = chooser.WithChatProvider(option.Provider)
	m.stepsBefore = m.rep.StepCount()
	m.note = "Chat runs on " + option.Label + ". Re-checking…"
	m.phase = phaseChecking
	agentID, provider := m.cfg.AgentID, option.Provider
	return m, tea.Batch(m.checkCmd(), m.spin.Tick, func() tea.Msg {
		return ChatChosenMsg{AgentID: agentID, Provider: provider}
	})
}

// chooserLines is the body while the question is up. Every option keeps a text
// marker and a number, so the screen reads the same without colour and to a
// screen reader; when it does not fit, the blank lines go first, then the
// detail of the options not selected, their names always stay.
func (m Model) chooserLines(w, budget int) []string {
	options := m.chatOptions()
	textW := w - 2*indentW - 7
	// tight: 0 is everything, 1 drops blank lines and what the unselected
	// options need, 2 also drops their trade-off.
	build := func(tight int) []string {
		title := "Where should chat run?"
		if n := m.rep.StepNumber(m.rowIndex(KeyChat)); n > 0 {
			title = stepText(n, m.rep.StepCount(), "where should chat run?")
		}
		out := []string{
			components.Pad(labelStyle.Render(title)),
			components.Pad(dimStyle.Render(textutil.Truncate("Change it any time: p on this screen, /provider in chat.", w-2*indentW))),
		}
		if tight == 0 {
			out = append(out, "")
		}
		for i, o := range options {
			selected := i == m.choice
			cursor, style := "  ", labelStyle
			if selected {
				cursor, style = "> ", keyStyle
			}
			detail := []string{o.TradeOff, o.Needs}
			if o.Unavailable != "" {
				style = dimStyle
				detail = []string{o.Unavailable, o.TradeOff}
			}
			out = append(out, components.Pad(cursor+style.Render(fmt.Sprintf("%d. %s", i+1, o.Label))))
			if !selected {
				// An unavailable option keeps its reason however tight it gets.
				keep := max(0, 2-tight)
				if o.Unavailable != "" {
					keep = max(1, keep)
				}
				detail = detail[:keep]
			}
			for _, d := range detail {
				for _, l := range textutil.Wrap(d, textW) {
					out = append(out, components.Pad("     "+dimStyle.Render(l)))
				}
			}
			if tight == 0 {
				out = append(out, "")
			}
		}
		if m.note != "" {
			out = append(out, components.IndentAll(textutil.Wrap(m.note, w-2*indentW), indentW)...)
		}
		return out
	}
	lines := build(0)
	for tight := 1; tight <= 2 && len(lines) > budget; tight++ {
		lines = build(tight)
	}
	return lines
}
