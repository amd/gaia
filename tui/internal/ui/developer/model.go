// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package developer

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"

	"github.com/amd/gaia/tui/internal/ui/preflight"
	"github.com/amd/gaia/tui/internal/ui/theme"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
)

// ClosedMsg reports the user left the screen.
type ClosedMsg struct{}

// Launch is what this launch of the terminal UI was started with. These are
// flags, not saved settings: the screen shows them and how to turn each on.
type Launch struct {
	// Diagnostics is --dev: the session log and an agent that logs at DEBUG.
	Diagnostics bool
	// LogPath is the session log's file.
	LogPath string
	// TracePath is where --trace records every event, or "".
	TracePath string
	// ControlAPI is --control or --dev: a script can drive this session.
	ControlAPI bool
	// DeveloperMode is developer mode as asked for when this launch started,
	// which is what the agent it started was built with.
	DeveloperMode bool
}

var launch Launch

// SetLaunch records the launch's developer flags; the command line calls it once.
func SetLaunch(l Launch) { launch = l }

// Session is the chat the screen was opened from.
type Session struct {
	// ModelID is the model this chat runs on, "" before the agent has said.
	ModelID string
	// Native is true for a direct gaiacpp launch.
	Native bool
}

// Store reads and saves the switch and the coder choice; tests replace it.
type Store struct {
	Read  func() preflight.DeveloperModeConfig
	Write func(bool) (string, error)
	// ReadCoder and WriteCoder are who does a fix, and on which model.
	ReadCoder  func() preflight.DeveloperCoderConfig
	WriteCoder func(coder, model string) (string, error)
	// ClaudeInstalled reports the Claude Code CLI on PATH.
	ClaudeInstalled func() bool
	// ReadTier and WriteTier are the feature tier forced on every chat model.
	ReadTier  func() preflight.FeatureTierConfig
	WriteTier func(string) (string, error)
}

func defaultStore() Store {
	return Store{
		Read: preflight.ReadDeveloperMode, Write: preflight.WriteDeveloperMode,
		ReadCoder: preflight.ReadDeveloperCoder, WriteCoder: preflight.WriteDeveloperCoder,
		ClaudeInstalled: func() bool { _, err := exec.LookPath("claude"); return err == nil },
		ReadTier:        preflight.ReadFeatureTier, WriteTier: preflight.WriteFeatureTier,
	}
}

// The screen's rows, top to bottom.
const (
	rowMode = iota
	rowCoder
	rowTier
	rowCount
)

// tiers are the forced feature tiers in the order space cycles them; ""
// follows the model. The names match TIERS in model_features.py.
var tiers = []string{"", "full", "compact"}

func tierLabel(tier string) string {
	switch tier {
	case "":
		return "follow the model"
	case "full":
		return "all tools"
	case "compact":
		return "small-model set"
	}
	return "unknown tool set"
}

// choice is one thing the coder row can be set to.
type choice struct{ coder, model string }

func (c choice) label() string {
	if c.coder == CoderClaudeCode {
		return "Claude Code"
	}
	if c.model == UltraFastModel {
		return "GAIA on DeepSeek V4.1 Flash 1214 (Ultra-fast)"
	}
	return "GAIA on DeepSeek V4.1 Flash 1214"
}

// choices are GAIA on each model it may fix with, then Claude Code.
func choices() []choice {
	var out []choice
	for _, id := range CoderModels {
		out = append(out, choice{CoderGaia, id})
	}
	return append(out, choice{coder: CoderClaudeCode})
}

// Model is the Developer screen.
type Model struct {
	store   Store
	session Session
	launch  Launch

	cfg    preflight.DeveloperModeConfig
	note   string
	failed bool

	row int
	// coder is the saved choice with the defaults filled in; coderErr is why
	// it could not be read or is not one GAIA can run.
	coder    choice
	coderErr string
	claude   bool
	tier     preflight.FeatureTierConfig

	width, height int
}

// New builds the screen for session at the given size.
func New(session Session, width, height int) Model {
	return newWith(defaultStore(), session, width, height)
}

func newWith(store Store, session Session, width, height int) Model {
	m := Model{store: store, session: session, launch: launch, width: width, height: height}
	m.cfg = store.Read()
	if m.cfg.Err != nil {
		m.note, m.failed = m.cfg.Err.Error(), true
	}
	m.coder = choice{CoderGaia, UltraFastModel}
	if store.ClaudeInstalled != nil {
		m.claude = store.ClaudeInstalled()
	}
	if store.ReadCoder != nil {
		m.coder, m.coderErr = savedChoice(store.ReadCoder())
	}
	if store.ReadTier != nil {
		m.tier = store.ReadTier()
	}
	return m
}

// savedChoice is the saved coder with defaults filled in, or why it is not
// one GAIA can run: a bad value is shown, never swapped for another coder.
func savedChoice(cfg preflight.DeveloperCoderConfig) (choice, string) {
	c := choice{CoderGaia, UltraFastModel}
	if cfg.Err != nil {
		return c, cfg.Err.Error()
	}
	switch cfg.Coder {
	case "", CoderGaia:
	case CoderClaudeCode:
		// The model is GAIA's; a bad one does not matter while Claude Code fixes.
		return choice{coder: CoderClaudeCode}, ""
	default:
		return c, "GAIA cannot run the saved developer_coder. Press space to choose again."
	}
	if cfg.Model != "" {
		if !slices.Contains(CoderModels, cfg.Model) {
			return c, "GAIA cannot use the saved developer_coder_model. Press space to choose again."
		}
		c.model = cfg.Model
	}
	return c, ""
}

func (m Model) Init() tea.Cmd { return nil }

// Enabled reports developer mode as the screen last read or saved it.
func (m Model) Enabled() bool { return m.cfg.Enabled }

func (m Model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch v := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = v.Width, v.Height
	case tea.KeyMsg:
		switch v.String() {
		case "ctrl+c":
			return m, tea.Quit
		case "esc", "q":
			return m, func() tea.Msg { return ClosedMsg{} }
		case "up", "k", "shift+tab":
			m.row = (m.row + rowCount - 1) % rowCount
		case "down", "j", "tab":
			m.row = (m.row + 1) % rowCount
		case " ", "enter":
			if m.row == rowCoder {
				return m.nextCoder(), nil
			}
			if m.row == rowTier {
				return m.nextTier(), nil
			}
			return m.toggle(), nil
		}
	}
	return m, nil
}

func (m Model) toggle() Model {
	if m.cfg.Locked {
		m.note, m.failed = fmt.Sprintf(
			"%s decides developer mode for this launch. Start GAIA without it (and without --developer-mode) to use the switch.",
			preflight.DeveloperModeEnv), true
		return m
	}
	next := !m.cfg.Enabled
	path, err := m.store.Write(next)
	if err != nil {
		m.note, m.failed = "Could not save developer mode: "+err.Error(), true
		return m
	}
	m.cfg.Enabled, m.cfg.Path, m.cfg.Err = next, path, nil
	m.failed = false
	m.note = fmt.Sprintf("Saved in %s.", path)
	if next {
		m.note += " Restart GAIA to apply it to this session. Use `gaia-cli --resume` to reopen it."
	}
	return m
}

// nextCoder saves the next choice in the list. Claude Code is skipped, with
// the reason, where its CLI is not installed.
func (m Model) nextCoder() Model {
	all := choices()
	next := all[(slices.Index(all, m.coder)+1)%len(all)]
	if next.coder != CoderClaudeCode || m.claude {
		return m.saveCoder(next)
	}
	// Skip the unavailable CLI and wrap to GAIA's first route.
	if m.coder != all[0] || m.coderErr != "" {
		m = m.saveCoder(all[0])
		if m.failed {
			return m
		}
	}
	m.note, m.failed = claudeMissing, true
	return m
}

const claudeMissing = "Claude Code is not installed (`claude` is not on PATH), so it can't be chosen. Install it from https://claude.com/claude-code."

// nextTier saves the next forced tier. A saved value that is not a tier goes
// back to following the model.
func (m Model) nextTier() Model {
	if m.tier.Locked {
		m.note, m.failed = preflight.FeatureTierEnv+" decides the tool set for this launch. Start GAIA without it to change it here.", true
		return m
	}
	if m.store.WriteTier == nil {
		return m
	}
	next := tiers[(slices.Index(tiers, m.tier.Tier)+1)%len(tiers)]
	if !m.cfg.Enabled && next != "" {
		m.note, m.failed = "Forcing a tool set is a developer-mode setting. Turn developer mode on first.", true
		return m
	}
	path, err := m.store.WriteTier(next)
	if err != nil {
		m.note, m.failed = "Could not save the tool set: "+err.Error(), true
		return m
	}
	m.tier, m.failed = preflight.FeatureTierConfig{Tier: next}, false
	m.note = fmt.Sprintf("Saved in %s. Restart GAIA to apply it to this session.", path)
	return m
}

func (m Model) saveCoder(next choice) Model {
	if m.store.WriteCoder == nil {
		return m
	}
	path, err := m.store.WriteCoder(next.coder, next.model)
	if err != nil {
		m.note, m.failed = "Could not save who fixes: "+err.Error(), true
		return m
	}
	m.coder, m.coderErr, m.failed = next, "", false
	m.note = fmt.Sprintf("Saved in %s. The next fix uses it.", path)
	return m
}

// state is the one line under the switch: off, loaded, or what holds it back.
// The agent loads developer mode once, as it starts, so the launch's value and
// not the saved one says what this session has.
func (m Model) state() (string, bool) {
	loaded := m.launch.DeveloperMode
	switch {
	case !m.cfg.Enabled && loaded:
		return "Off. Restart GAIA to remove the tools from this session.", false
	case !m.cfg.Enabled:
		return "Off.", false
	case m.session.Native && !filepath.IsAbs(os.Getenv("GAIA_ENGINEERING_PYTHON")):
		return "Set GAIA_ENGINEERING_PYTHON to an absolute Python path with amd-gaia installed, then restart GAIA.", true
	case m.session.ModelID != "" && !IsDeveloperModel(m.session.ModelID):
		return fmt.Sprintf("On, but not running: this chat is on %s. Developer mode needs %s; switch with /model %s.",
			m.session.ModelID, RequiredModelLabel, RecommendedModel), true
	case !loaded:
		return "On from the next launch: restart GAIA to load it.", false
	}
	return "On. It runs in sessions started on " + RequiredModelLabel + ".", false
}

func onOff(on bool) string {
	if on {
		return "on "
	}
	return "off"
}

func (m Model) View() string {
	w := max(1, m.width-4)
	title := lipgloss.NewStyle().Bold(true).Foreground(theme.AccentBright)
	muted := lipgloss.NewStyle().Foreground(theme.Dim)
	warn := lipgloss.NewStyle().Foreground(theme.Warning)

	box := "[ ]"
	if m.cfg.Enabled {
		box = "[x]"
	}
	mark := func(row int) string {
		if m.row == row {
			return "› "
		}
		return "  "
	}
	lines := []string{title.Render("Developer"), "", title.Render(mark(rowMode) + box + " Developer mode")}
	state, blocked := m.state()
	stateStyle := lipgloss.NewStyle()
	if blocked {
		stateStyle = warn
	}
	lines = append(lines, hang(stateStyle, "      ", "      ", state, w)...)
	if m.cfg.Locked {
		lines = append(lines, hang(muted, "      ", "      ", "Set by "+preflight.DeveloperModeEnv+" for this launch.", w)...)
	}
	lines = append(lines, "")
	for i, l := range []string{
		"Lets GAIA work on its own code: describe a bug or an improvement in chat, and GAIA investigates it in a separate copy of its source.",
		"Nothing is shared with a coding app until you approve exactly what is sent.",
		"Runs only when the chat model is " + RequiredModelLabel + ".",
		"GAIA counts recurring problems locally by category. Review the patch and account before publishing any fix.",
	} {
		first := "  "
		if i == 0 {
			first = "ⓘ "
		}
		lines = append(lines, hang(muted, first, "  ", l, w)...)
	}
	lines = append(lines, "", title.Render(mark(rowCoder)+"Fixes are done by"))
	lines = append(lines, hang(lipgloss.NewStyle().Bold(true), "      ", "      ", m.coder.label(), w)...)
	switch {
	case m.coderErr != "":
		lines = append(lines, hang(warn, "      ", "      ", m.coderErr, w)...)
	case !m.claude && m.coder.coder == CoderClaudeCode:
		lines = append(lines, hang(warn, "      ", "      ", "Claude Code is chosen but not installed here, so a fix can't start. Install it, or press space to choose GAIA.", w)...)
	case !m.claude:
		lines = append(lines, hang(muted, "      ", "      ", "Claude Code is not installed here, so GAIA is the only choice.", w)...)
	default:
		lines = append(lines, hang(muted, "      ", "      ", "GAIA, or Claude Code with its own sign-in and usage.", w)...)
	}
	lines = append(lines, "", title.Render(mark(rowTier)+"Tools for small models"))
	lines = append(lines, hang(lipgloss.NewStyle().Bold(true), "      ", "      ", tierLabel(m.tier.Tier), w)...)
	switch {
	case m.tier.Err != nil:
		lines = append(lines, hang(warn, "      ", "      ", m.tier.Err.Error(), w)...)
	case !slices.Contains(tiers, m.tier.Tier):
		lines = append(lines, hang(warn, "      ", "      ", "The feature_tier setting is invalid. Press space to choose again.", w)...)
	case m.session.Native:
		lines = append(lines, hang(warn, "      ", "      ", "gaiacpp doesn't read this setting. Start GAIA with "+preflight.FeatureTierEnv+" set to force a tool set for it.", w)...)
	case m.tier.Locked:
		lines = append(lines, hang(muted, "      ", "      ", "Set by "+preflight.FeatureTierEnv+" for this launch.", w)...)
	case !m.cfg.Enabled:
		lines = append(lines, hang(muted, "      ", "      ", "Applies only in developer mode. While it is off, every chat model gets its own tool set.", w)...)
	case m.tier.Tier == "full":
		lines = append(lines, hang(warn, "      ", "      ", "Small models haven't passed GAIA's tests with the extra tools, so expect mistakes.", w)...)
	default:
		lines = append(lines, hang(muted, "      ", "      ", "Small chat models normally get fewer tools. Force one set to compare.", w)...)
	}
	trace := "off   start with --trace"
	if m.launch.TracePath != "" {
		trace = "on    " + m.launch.TracePath
	}
	lines = append(lines, "", title.Render("This launch"),
		"  Diagnostics log   "+onOff(m.launch.Diagnostics)+"   "+hintFor(m.launch.Diagnostics, "--dev", m.launch.LogPath),
		"  Event trace       "+trace,
		"  Control API       "+onOff(m.launch.ControlAPI)+"   "+hintFor(m.launch.ControlAPI, "--control", "a script can drive this session"),
	)
	if m.note != "" {
		style := lipgloss.NewStyle().Foreground(theme.Success)
		if m.failed {
			style = warn
		}
		lines = append(lines, "")
		lines = append(lines, hang(style, "", "", m.note, w)...)
	}

	hint := "↑↓ move · space change · esc close"
	if w < 40 {
		hint = "↑↓ · space · esc"
	}
	var wrapped []string
	for _, line := range lines {
		wrapped = append(wrapped, strings.Split(ansi.Wrap(line, w, ""), "\n")...)
	}
	budget := max(1, m.height-4)
	if len(wrapped) > budget {
		// The switch and its state sit at the top; a short window loses the tail.
		wrapped = wrapped[:budget]
	}
	return lipgloss.NewStyle().Padding(1, 2).Render(strings.Join(append(wrapped, "", ansi.Truncate(hint, w, "…")), "\n"))
}

// hang wraps text to width w with first before its first line and rest before
// the others, so a wrapped line stays under the text it continues.
func hang(style lipgloss.Style, first, rest, text string, w int) []string {
	room := max(1, w-ansi.StringWidth(rest))
	var out []string
	for i, l := range strings.Split(ansi.Wrap(text, room, ""), "\n") {
		lead := rest
		if i == 0 {
			lead = first
		}
		out = append(out, style.Render(lead+l))
	}
	return out
}

func hintFor(on bool, flag, when string) string {
	if on {
		return when
	}
	return "start with " + flag
}
