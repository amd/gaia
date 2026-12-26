// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"errors"
	"fmt"
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/computeruse"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// `/computer-use` shows and changes whether GAIA may change this PC.
//
// Only a person may turn it on or raise it. `/computer-use system|apps` says
// what the level allows and changes nothing; a second, typed
// `/computer-use confirm` saves it. Both are refused while keys can come from
// a program (the control API) or the keyboard is not a terminal. Turning it
// off or lowering it is one command and is never refused.
//
// On sets two things: the level in the OS credential store and the harness
// switch that has chat ask gaiacpp for the tools. Off clears both.
const computerUseCommand = "/computer-use"

func isComputerUseCommand(query string) bool {
	trimmed := strings.TrimSpace(query)
	return trimmed == computerUseCommand || strings.HasPrefix(trimmed, computerUseCommand+" ")
}

// Seams, so tests never write the real config.
var (
	computerUseSwitch    = preflight.ReadComputerUseSwitch
	setComputerUseSwitch = func(on bool) error {
		_, err := preflight.WriteComputerUseSwitch(on)
		return err
	}
)

var computerUseLevels = computeruse.Text

var computerUseHow = "How computer use works:\n  " + strings.Join(computeruse.HowLines, "\n  ")

// computerUseChatModel is the model this session's chat runs on.
func (m ChatModel) computerUseChatModel() string {
	if m.modelID != "" {
		return m.modelID
	}
	return lemonade.GaiaChatModel()
}

// computerUseUnavailable is why computer use cannot be turned on in this
// session, with what to do about it, or "" when it can.
func (m ChatModel) computerUseUnavailable() string {
	if m.agentID != setupAgentID && computeruse.Supported() && !computeruse.Locked() {
		return m.agentName + " has no computer use. /computer-use is for the GAIA agent."
	}
	kind, why := computeruse.Unavailable(m.computerUseChatModel(), m.nativeAgent())
	switch kind {
	case computeruse.WhyAgent:
		return why + " Switch to it with /agent " + catalog.NativeAgentBinary + "."
	case computeruse.WhyModel:
		return why + " Choose a larger chat model with /model to use it."
	}
	return why
}

// computerUseListing is /computer-use alone: the state, each level in one line, and what to type.
func (m ChatModel) computerUseListing(level computeruse.Level, inChat bool) string {
	var b strings.Builder
	fmt.Fprintf(&b, "Computer use: %s\n", computerUseLevels[level].Name)
	for _, l := range computeruse.Levels {
		marker := "○"
		if l == level {
			marker = "●"
		}
		// The transcript folds runs of spaces, so the level is set off by a colon, not a column.
		fmt.Fprintf(&b, "\n%s %s: %s", marker, string(l), computerUseLevels[l].What)
	}
	b.WriteString("\n\n")
	why := m.computerUseUnavailable()
	switch {
	case why != "" && level == computeruse.Off:
		b.WriteString(why)
	case why != "":
		b.WriteString(why + " /computer-use off turns it off.")
	case computeruse.Simulated():
		fmt.Fprintf(&b, "This GAIA drives a simulated PC: its level comes from %s.", computeruse.SimLevelEnv)
	case level == computeruse.Off:
		b.WriteString("Turn it on with /computer-use system or /computer-use apps.")
	case !inChat:
		fmt.Fprintf(&b, "On for this PC, but chat isn't using it yet: /computer-use %s uses it in chat. "+
			"/computer-use off turns it off.", level)
	default:
		b.WriteString("Change it with /computer-use system or /computer-use apps; /computer-use off turns it off.")
	}
	b.WriteString(" /computer-use help says how it works.")
	return b.String()
}

func (m *ChatModel) appendComputerUseError(text string) {
	m.messages = append(m.messages, Message{Role: RoleError, Content: text})
}

// runComputerUseCommand answers /computer-use with arg, the text after the command.
func (m ChatModel) runComputerUseCommand(arg string) (tea.Model, tea.Cmd) {
	armed := m.computerUseArmed
	m.computerUseArmed = ""
	done := func() (tea.Model, tea.Cmd) {
		m.updateViewport()
		return m, nil
	}

	verb := strings.ToLower(strings.TrimSpace(arg))
	if verb == "help" {
		m.AppendStatus(computerUseHow)
		return done()
	}
	store := computeruse.Saved()
	level, loadErr := store.Load()
	if loadErr != nil && computeruse.Supported() {
		// Unreadable is off, and said: the agent's own check fails closed the same way.
		m.appendComputerUseError("GAIA " + loadErr.Error() + ".")
	}
	inChat, switchErr := computerUseSwitch()
	if switchErr != nil {
		m.appendComputerUseError("Could not read whether chat uses computer use: " + switchErr.Error() + ".")
	}

	if verb == "" {
		m.AppendStatus(m.computerUseListing(level, inChat))
		return done()
	}

	wanted, isLevel := computeruse.ParseLevel(verb)
	switch {
	case verb == computeruse.ConfirmWord:
		if armed == "" {
			m.AppendStatus("Nothing to confirm. Type /computer-use system or /computer-use apps first: " +
				"it says what you would be turning on.")
			return done()
		}
		wanted = armed
	case !isLevel:
		m.appendComputerUseError(fmt.Sprintf("%q is not a /computer-use choice. Use /computer-use, "+
			"/computer-use off, /computer-use system, /computer-use apps or /computer-use help.", arg))
		return done()
	}

	// Off, lower, or the level already saved: nothing is raised, so nothing is asked.
	if level.Allows(wanted) {
		return m.lowerComputerUse(store, level, wanted, inChat)
	}

	if why := computeruse.RaiseRefusal(m.computerUseUnavailable()); why != "" {
		m.appendComputerUseError(why)
		return done()
	}
	if m.streaming {
		m.appendComputerUseError("A turn is still running. Press Esc to stop it, or wait for it, then run " +
			"/computer-use " + verb + " again. Nothing was changed.")
		return done()
	}

	if verb != computeruse.ConfirmWord {
		m.computerUseArmed = wanted
		m.AppendStatus(strings.Join(computeruse.Explain(wanted, m.agentName), "\n    ") + "\n" +
			"    Type /computer-use " + computeruse.ConfirmWord + " to turn it on, or anything else to leave it as it is. " +
			"/computer-use off turns it back off at any time.")
		return done()
	}

	var switchErr2 *computeruse.SwitchError
	err := computeruse.TurnOn(store, wanted, setComputerUseSwitch)
	switch {
	case errors.As(err, &switchErr2):
		m.appendComputerUseError(fmt.Sprintf("The level is saved, but chat could not be set to use it: %v. "+
			"Run /computer-use %s again once that is fixed.", err, wanted))
		return done()
	case err != nil:
		m.appendComputerUseError(computeruse.SaveError(err) + " Nothing was changed.")
		return done()
	}
	return m.computerUseTakesEffect("[!] Computer use is ON: " + computerUseLevels[wanted].Name + ". /computer-use off turns it off.")
}

// lowerComputerUse saves a level at or below the current one. The level is
// saved first: a running agent's tools read it on every call, so off holds at once.
func (m ChatModel) lowerComputerUse(store computeruse.Store, level, wanted computeruse.Level, inChat bool) (tea.Model, tea.Cmd) {
	if !computeruse.Supported() {
		m.AppendStatus("Computer use works on Windows only for now, so it is off.")
		m.updateViewport()
		return m, nil
	}
	if wanted != level {
		if err := store.Save(wanted); err != nil {
			m.appendComputerUseError(computeruse.SaveError(err) + " Computer use is still " +
				computerUseLevels[level].Name + ".")
			m.updateViewport()
			return m, nil
		}
	}
	wantChat := wanted != computeruse.Off
	if wantChat && !inChat {
		if why := m.computerUseUnavailable(); why != "" {
			m.appendComputerUseError(why + " Chat was not changed.")
			m.updateViewport()
			return m, nil
		}
	}
	said := "[✓] Computer use is off. No saved access. Chats ask for app access unless you use All access."
	if wantChat {
		said = "[✓] Computer use: " + computerUseLevels[wanted].Name + "."
	}
	if wantChat == inChat {
		if wanted == level {
			said = "Computer use is already " + computerUseLevels[level].Name + "."
		}
		m.AppendStatus(said)
		m.updateViewport()
		return m, nil
	}
	if m.streaming && wantChat {
		m.appendComputerUseError("A turn is still running, so chat isn't using it yet. Run /computer-use " +
			string(wanted) + " again once it finishes.")
		m.updateViewport()
		return m, nil
	}
	if err := setComputerUseSwitch(wantChat); err != nil {
		m.appendComputerUseError(fmt.Sprintf("%s But chat's setting could not be saved: %v.", said, err))
		m.updateViewport()
		return m, nil
	}
	if m.streaming {
		m.AppendStatus(said + " The agent drops its computer-use tools the next time it starts.")
		m.updateViewport()
		return m, nil
	}
	return m.computerUseTakesEffect(said)
}

// computerUseTakesEffect says the change and has the host restart the agent,
// which reads the switch only when it starts.
func (m ChatModel) computerUseTakesEffect(said string) (tea.Model, tea.Cmd) {
	if !m.agentProgramHost || !m.nativeAgent() {
		m.AppendStatus(said + " Saved; chat follows it the next time GAIA starts.")
		m.updateViewport()
		return m, nil
	}
	m.AppendStatus(said)
	m.updateViewport()
	return m, func() tea.Msg { return FeaturesChangedMsg{} }
}
