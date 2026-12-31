// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/ui/components"
	"github.com/amd/gaia/tui/internal/ui/skillpanel"
)

const skillsUsage = "`/skills` lists your skills. `/skills add <zip, folder or link>` checks one and adds it. " +
	"`/skills show <name>` and `/skills setup <name>` open one. `/skills access <name> off|read-only|read-write` sets " +
	"what it may do in every chat, and `/skills here <name> <level>` or `reset` in this chat only. " +
	"`/skills remove <name>` deletes one. `/skills secret` asks for the token a setup step waits for."

const skillHintText = "Have a skill from your organization? /skills add <path to its zip or folder>"

// skillCallTimeout bounds one small question to the daemon, which may have to start.
const skillCallTimeout = 90 * time.Second

// skillLevelMsg answers `/skills access` when it lowered a skill.
type skillLevelMsg struct {
	name  string
	level string
	err   error
}

// chatLevelMsg answers `/skills here`; level is "" for reset.
type chatLevelMsg struct {
	name, level string
	skills      []client.AddedSkill
	err         error
}

// skillHintMsg says whether the first screen mentions an organization's skills.
type skillHintMsg struct{ show bool }

func skillLevel(word string) (string, bool) {
	switch strings.ToLower(word) {
	case "off":
		return client.SkillOff, true
	case "read-only", "readonly":
		return client.SkillReadOnly, true
	case "read-write", "readwrite":
		return client.SkillReadWrite, true
	}
	return "", false
}

// isSkillsSecret reports `/skills secret`, with or without a token typed after it.
func isSkillsSecret(line string) bool {
	words := strings.Fields(strings.ToLower(line))
	return len(words) > 1 && words[0] == skillsCommandPrefix && words[1] == "secret"
}

var skillLevels = []string{client.SkillOff, client.SkillReadOnly, client.SkillReadWrite}

// runSkillsCommand runs a `/skills …` line the daemon answers. handled is false
// for a link add, which keeps its own flow.
func (m ChatModel) runSkillsCommand(mgr client.SkillManager, line string) (tea.Model, tea.Cmd, bool) {
	args := strings.Fields(strings.TrimPrefix(line, skillsCommandPrefix))
	verb := ""
	if len(args) > 0 {
		verb, args = strings.ToLower(args[0]), args[1:]
	}
	var next tea.Model
	var cmd tea.Cmd
	usage := func() (tea.Model, tea.Cmd, bool) {
		// The line itself is never repeated: a token may have been typed in it.
		next, cmd = m.refuseCommand(skillsUsage)
		return next, cmd, true
	}
	switch {
	case verb == "" && len(args) == 0:
		next, cmd = m.openSkillPanel(mgr, func(p skillpanel.Model) (skillpanel.Model, tea.Cmd) {
			return p.OpenList(m.otherSkills())
		})
	case verb == "add":
		req, ok := parseSkillsAdd(line)
		switch {
		case !ok:
			return usage()
		case req.source.Path == "":
			return m, nil, false
		default:
			next, cmd = m.openSkillPanel(mgr, func(p skillpanel.Model) (skillpanel.Model, tea.Cmd) {
				return p.OpenReview(req.typed, req.source)
			})
		}
	case verb == "show" && len(args) == 1:
		next, cmd = m.openSkillPanel(mgr, func(p skillpanel.Model) (skillpanel.Model, tea.Cmd) { return p.OpenShow(args[0]) })
	case verb == "setup" && len(args) == 1:
		next, cmd = m.openSkillPanel(mgr, func(p skillpanel.Model) (skillpanel.Model, tea.Cmd) { return p.OpenSetup(args[0], false) })
	case verb == "remove" && len(args) == 1:
		next, cmd = m.openSkillPanel(mgr, func(p skillpanel.Model) (skillpanel.Model, tea.Cmd) { return p.OpenRemove(args[0]) })
	case verb == "secret" && len(args) == 0:
		next, cmd = m.openSkillPanel(mgr, func(p skillpanel.Model) (skillpanel.Model, tea.Cmd) { return p.OpenToken("") })
	case verb == "secret":
		next, cmd = m.refuseCommand("Don't type a token in the chat box. Send `/skills secret` alone, and GAIA asks for it " +
			"where it can't be seen.")
	case verb == "access" && len(args) == 2:
		level, ok := skillLevel(args[1])
		if !ok {
			return usage()
		}
		if level == client.SkillReadWrite {
			next, cmd = m.openSkillPanel(mgr, func(p skillpanel.Model) (skillpanel.Model, tea.Cmd) { return p.OpenRaise(args[0]) })
			break
		}
		next, cmd = m, func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), skillCallTimeout)
			defer cancel()
			access, err := mgr.SetSkillLevel(ctx, args[0], level, false)
			return skillLevelMsg{name: args[0], level: access.Level, err: err}
		}
	case verb == "here" && len(args) == 2:
		level, ok := skillLevel(args[1])
		if !ok && !strings.EqualFold(args[1], "reset") {
			return usage()
		}
		next, cmd = m.lowerHere(mgr, args[0], level)
	default:
		return usage()
	}
	return next, cmd, true
}

func (m ChatModel) openSkillPanel(
	mgr client.SkillManager, open func(skillpanel.Model) (skillpanel.Model, tea.Cmd),
) (tea.Model, tea.Cmd) {
	var panel skillpanel.Model
	if m.skillPanel != nil {
		panel = *m.skillPanel
	} else {
		panel = skillpanel.New(mgr, m.width, m.height)
	}
	panel, cmd := open(panel)
	panel = panel.Resize(m.width, m.height)
	m.skillPanel, m.skillPanelOpen = &panel, true
	m.palette.open = false
	return m, cmd
}

// updateSkillPanel gives the view its keys and its own messages, and leaves
// everything else to the chat: a turn may be running behind it.
func (m ChatModel) updateSkillPanel(msg tea.Msg) (tea.Model, tea.Cmd, bool) {
	if m.skillPanel == nil {
		return m, nil, false
	}
	switch v := msg.(type) {
	case skillpanel.ClosedMsg:
		m.skillPanelOpen = false
		if v.Say != "" {
			m.messages = append(m.messages, Message{Role: RoleStatus, Content: v.Say})
		}
		if v.Failed != "" {
			m.messages = append(m.messages, Message{Role: RoleError, Content: sanitizeErrorText(v.Failed)})
		}
		m.updateViewport()
		return m, nil, true
	case skillpanel.ChangedMsg:
		m.skillHint = false
		m.refreshReadyLine()
		m.updateViewport()
		return m, m.listSkillsCmd(), true
	case skillpanel.SignedInMsg:
		m.skillPanelOpen = false
		if m.confirmation == nil || !m.confirmation.Pending() || m.confirmation.Skill().Name != v.Skill ||
			!m.confirmation.Skill().SignIn {
			m.updateViewport()
			return m, nil, true
		}
		next, cmd := m.forwardToConfirmation(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("c")})
		return next, cmd, true
	}
	if size, ok := msg.(tea.WindowSizeMsg); ok {
		m.width, m.height = size.Width, size.Height
		m.resize()
		panel := m.skillPanel.Resize(size.Width, size.Height)
		m.skillPanel = &panel
		return m, nil, true
	}
	if _, mouse := msg.(tea.MouseMsg); mouse && m.skillPanelOpen {
		return m, nil, true
	}
	if _, key := msg.(tea.KeyMsg); !skillpanel.Owns(msg) && !(key && m.skillPanelOpen) {
		return m, nil, false
	}
	updated, cmd := m.skillPanel.Update(msg)
	panel := updated.(skillpanel.Model)
	m.skillPanel = &panel
	return m, cmd, true
}

// otherSkills is every skill this chat can run, nil until the agent says; the view
// leaves out the added ones.
func (m ChatModel) otherSkills() []string {
	if m.skillCommands == nil {
		return nil
	}
	out := []string{}
	for _, s := range m.skillCommands {
		out = append(out, s.Name)
	}
	return out
}

func (m ChatModel) showSkillLevel(msg skillLevelMsg) (tea.Model, tea.Cmd) {
	if msg.err != nil {
		return m.refuseCommand(sanitizeErrorText(msg.err.Error()))
	}
	return m.statusNote(skillpanel.LevelSaid(msg.name, msg.level)), nil
}

// -- this chat only ------------------------------------------------------------

func (m ChatModel) lowerHere(mgr client.SkillManager, name, level string) (tea.Model, tea.Cmd) {
	applies, known := m.commandSupported(client.CapabilityChatSkillLevels)
	if !known {
		applies, known = m.chatSkillLevels, m.modelID != ""
	}
	_, sets := m.client.(client.ChatSkillLevelSetter)
	switch {
	case !known:
		return m.refuseCommand("The agent hasn't started yet, so it can't say whether it can do this. Try again in a moment.")
	case !applies || !sets:
		return m.refuseCommand("The agent this chat runs can't change a skill for one chat. " +
			"`/skills access <name> <level>` changes it for every chat.")
	}
	return m, func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), skillCallTimeout)
		defer cancel()
		skills, err := mgr.AddedSkills(ctx)
		return chatLevelMsg{name: name, level: level, skills: skills, err: err}
	}
}

func (m ChatModel) showChatLevel(msg chatLevelMsg) (tea.Model, tea.Cmd) {
	if msg.err != nil {
		return m.refuseCommand(sanitizeErrorText(msg.err.Error()))
	}
	at := slices.IndexFunc(msg.skills, func(s client.AddedSkill) bool { return s.Name == msg.name })
	if at < 0 {
		return m.refuseCommand("You haven't added a skill with that name. `/skills` lists yours.")
	}
	own := msg.skills[at].Level
	name := clean(msg.name)
	if slices.Index(skillLevels, msg.level) > slices.Index(skillLevels, own) {
		return m.refuseCommand(fmt.Sprintf("%s is %s in every chat, and one chat can only lower that. "+
			"`/skills access %s %s` raises it.", name, skillpanel.LevelWord(own), name, msg.level))
	}
	levels := map[string]string{}
	for k, v := range m.chatLevels {
		levels[k] = v
	}
	said := fmt.Sprintf("%s is %s in this chat only, from its next command.", name, skillpanel.LevelWord(msg.level))
	if msg.level == "" {
		delete(levels, msg.name)
		said = fmt.Sprintf("%s is back to %s in this chat, as in every other.", name, skillpanel.LevelWord(own))
	} else {
		levels[msg.name] = msg.level
	}
	if err := m.client.(client.ChatSkillLevelSetter).SetChatSkillLevels(levels); err != nil {
		return m.refuseCommand("This chat's level was not changed: " + sanitizeErrorText(err.Error()))
	}
	m.chatLevels = levels
	return m.statusNote(said), nil
}

// -- during a turn -------------------------------------------------------------

// signInForCard opens the skill's sign-in; the step keeps waiting behind it.
func (m ChatModel) signInForCard(msg components.ConfirmationSignInMsg) (tea.Model, tea.Cmd) {
	if m.confirmation == nil || m.confirmation.Seq() != msg.Seq {
		return m, nil
	}
	mgr, ok := m.client.(client.SkillManager)
	if !ok {
		return m.refuseCommand("This connection can't start the sign-in. Sign in with the skill's own command, then press c.")
	}
	return m.openSkillPanel(mgr, func(p skillpanel.Model) (skillpanel.Model, tea.Cmd) { return p.OpenSetup(msg.Skill, true) })
}

// keepThenAllow keeps the answer for every chat, then lets this call run. A
// failure to keep it still runs the call the person approved, and says so.
func (m ChatModel) keepThenAllow(msg components.ConfirmationDecidedMsg) tea.Cmd {
	allow := m.respondToolPermission(msg)
	mgr, ok := m.client.(client.SkillManager)
	if !ok {
		return allow
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), skillCallTimeout)
		defer cancel()
		notKept := mgr.KeepSkillAlwaysRun(ctx, msg.Skill.Name,
			client.SkillAlwaysRun{Action: msg.Skill.Action, CommandDigest: msg.Skill.CommandDigest})
		answered := allow()
		if result, ok := answered.(confirmActionResultMsg); ok {
			result.notKept = notKept
			return result
		}
		return answered
	}
}

// noteSkillNotDone says once per turn that a skill's level stopped a step. The
// reason goes on with advice for the model, which is left out.
func (m *ChatModel) noteSkillNotDone(card *event.SkillCard) {
	if card == nil || card.Outcome != "not_done" {
		return
	}
	key := card.Name + "\x00" + card.Sentence
	if m.notDone[key] {
		return
	}
	seen := map[string]bool{key: true}
	for k := range m.notDone {
		seen[k] = true
	}
	m.notDone = seen
	name := clean(card.Name)
	said := clean(card.Why)
	if cut := strings.Index(said, ". "); cut >= 0 {
		said = said[:cut+1]
	}
	if said == "" {
		said = "Not done: " + name + " did not run this step."
	}
	if strings.Contains(said, " is Read-only, so ") {
		said += " To allow changes: /skills access " + name + " read-write"
	}
	m.messages = append(m.messages, Message{Role: RoleStatus, Content: said})
}

// -- the first screen ----------------------------------------------------------

// skillHintCmd asks a running daemon whether the first screen should mention
// skills from an organization: adding one is on, and nobody has yet.
func (m ChatModel) skillHintCmd() tea.Cmd {
	mgr, ok := m.client.(client.SkillManager)
	if !ok || m.agentID != setupAgentID {
		return nil
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), skillCallTimeout)
		defer cancel()
		on, err := mgr.SkillFiles(ctx)
		if err != nil || !on {
			// No daemon yet is an ordinary start, not worth a line in the log.
			var notRunning *daemon.NotRunningError
			if err != nil && !errors.As(err, &notRunning) {
				control.DevLogf("chat: could not ask whether skills can be added from a file: %v", err)
			}
			return skillHintMsg{}
		}
		added, err := mgr.AddedSkills(ctx)
		if err != nil {
			control.DevLogf("chat: could not list the added skills: %v", err)
		}
		return skillHintMsg{show: err == nil && len(added) == 0}
	}
}

// -- the palette ---------------------------------------------------------------

const skillsPalettePrefix = skillsCommandPrefix + " "

// skillsPaletteCommands is what follows `/skills `. A name ending in a space
// takes an argument, so picking it goes on in the composer.
var skillsPaletteCommands = []paletteCommand{
	{skillsCommandPrefix, "Your skills: whether each works, and its level"},
	{skillsPalettePrefix + "add ", "Check a zip, folder or link, then add it"},
	{skillsPalettePrefix + "show ", "One skill: its level and what it did"},
	{skillsPalettePrefix + "setup ", "Install, sign in and test a skill"},
	{skillsPalettePrefix + "access ", "Off, Read-only or Read-write, in every chat"},
	{skillsPalettePrefix + "here ", "Lower a skill in this chat only"},
	{skillsPalettePrefix + "remove ", "Delete a skill from this PC"},
	{skillsPalettePrefix + "secret", "Enter the token a setup step waits for"},
}

// filterSkillsCommands is the rows for what is typed after `/skills`. One that
// is already typed out, space included, has nothing left to offer.
func filterSkillsCommands(value string) []paletteCommand {
	value = strings.ToLower(value)
	var out []paletteCommand
	for _, c := range skillsPaletteCommands {
		if value == skillsPalettePrefix || strings.HasPrefix(c.Name, value) && !strings.HasSuffix(value, " ") {
			out = append(out, c)
		}
	}
	return out
}
