// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package skillpanel

import (
	"context"
	"strings"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
)

func (m Model) key(msg tea.KeyMsg) (Model, tea.Cmd) {
	key := msg.String()
	switch key {
	case "ctrl+c":
		m.input.Reset()
		return m, closeWith(ClosedMsg{})
	case "esc":
		if m.page() != pageEntry {
			return m.back()
		}
		m.input.Reset()
		row := m.row
		next, cmd := m.back()
		next.row = row
		return next, cmd
	}
	if m.page() == pageEntry {
		return m.entryKey(msg)
	}
	switch key {
	case "pgdown", " ":
		m.scroll += m.room()
		return m, nil
	case "pgup":
		m.scroll = max(0, m.scroll-m.room())
		return m, nil
	}
	if m.busy != "" {
		return m, nil
	}
	switch m.page() {
	case pageList:
		return m.listKey(key)
	case pageReview:
		return m.reviewKey(key)
	case pageShow:
		return m.showKey(key)
	case pageSetup:
		return m.setupKey(key)
	case pageRaise:
		return m.raiseKey(key)
	case pageRemove:
		if key != "enter" || m.access == nil {
			return m, nil
		}
		mgr, me, name := m.mgr, from{m.id}, m.name
		m.err, m.busy = "", "Removing…"
		return m, call(callTimeout, func(ctx context.Context) removedMsg {
			return removedMsg{from: me, name: name, err: mgr.RemoveSkill(ctx, name)}
		})
	}
	return m, nil
}

func (m Model) scrollKey(key string) Model {
	switch key {
	case "up", "k":
		m.scroll = max(0, m.scroll-1)
	case "down", "j":
		m.scroll++
	}
	return m
}

func (m Model) listKey(key string) (Model, tea.Cmd) {
	switch key {
	case "up", "k":
		m.row = max(0, m.row-1)
	case "down", "j":
		m.row = min(m.row+1, max(0, m.rows()-1))
	case "enter", "s":
		if m.row >= m.rows() {
			return m, nil
		}
		at := m.row
		if m.preview != nil {
			if at == 0 {
				return m.push(pageReview), nil
			}
			at--
		}
		skill := m.skills[at]
		if key == "s" || skill.Status == "needs_setup" || skill.Status == "setup_failed" || skill.Status == "signed_out" {
			return m.toSetup(skill.Name)
		}
		return m.push(pageShow).enterShow(skill.Name)
	}
	return m, nil
}

func (m Model) toSetup(name string) (Model, tea.Cmd) {
	m = m.push(pageSetup).about(name)
	return m, m.setupCmd(name)
}

// rows is how many rows the list has: a waiting review comes first.
func (m Model) rows() int {
	if m.preview != nil {
		return len(m.skills) + 1
	}
	return len(m.skills)
}

func (m Model) reviewKey(key string) (Model, tea.Cmd) {
	if key != "enter" {
		return m.scrollKey(key), nil
	}
	m.err = ""
	mgr, me := m.mgr, from{m.id}
	if m.filesOff {
		m.busy = "Turning it on…"
		return m, call(callTimeout, func(ctx context.Context) filesOnMsg {
			return filesOnMsg{from: me, err: mgr.SetSkillFiles(ctx, true)}
		})
	}
	if m.preview == nil {
		m.busy = "Reading " + clean(m.typed) + "…"
		return m, m.previewCmd()
	}
	offer := m.offer()
	if offer.label == "" {
		return m, nil
	}
	src, preview := m.source, *m.preview
	m.busy = "Adding…"
	return m, call(addTimeout, func(ctx context.Context) addedMsg {
		r, err := mgr.AddSkills(ctx, src, preview, offer.code, offer.replace)
		return addedMsg{from: me, result: r, err: err}
	})
}

func (m Model) showKey(key string) (Model, tea.Cmd) {
	set := func(level string) (Model, tea.Cmd) {
		if m.access == nil || m.access.Level == level {
			return m, nil
		}
		if level == client.SkillReadWrite {
			return m.push(pageRaise), nil
		}
		m.err, m.note, m.busy = "", "", "Saving…"
		return m, m.levelCmd(level, false)
	}
	switch key {
	case "o":
		return set(client.SkillOff)
	case "r":
		return set(client.SkillReadOnly)
	case "w":
		return set(client.SkillReadWrite)
	case "x":
		if m.access != nil {
			return m.push(pageRemove), nil
		}
		return m, nil
	case "s", "enter":
		return m.toSetup(m.name)
	}
	return m.scrollKey(key), nil
}

func (m Model) raiseKey(key string) (Model, tea.Cmd) {
	if key != "enter" {
		return m.scrollKey(key), nil
	}
	if m.access == nil {
		return m, nil
	}
	if !m.readToEnd() {
		m.scroll += m.room()
		return m, nil
	}
	m.err, m.busy = "", "Saving…"
	return m, m.levelCmd(client.SkillReadWrite, true)
}

func (m Model) act(step client.SkillStep, action string) (Model, tea.Cmd) {
	m.err, m.note, m.busy, m.moved = "", "", "Working…", false
	do := client.SkillSetupAction{Action: action, Step: step.ID}
	if action == "install" {
		do.Approval = step.Approval
	}
	return m, m.actCmd(do)
}

func (m Model) setupKey(key string) (Model, tea.Cmd) {
	step, ok := m.step()
	if !ok {
		if m.setup != nil && key == "t" {
			return m.act(client.SkillStep{}, "test")
		}
		return m, nil
	}
	switch key {
	case "up", "k":
		m.row, m.moved = max(0, m.row-1), true
		return m, nil
	case "down", "j":
		m.row, m.moved = min(m.row+1, len(m.setup.Steps)-1), true
		return m, nil
	case "o":
		link := stepLink(step)
		if link == "" {
			return m, nil
		}
		me := from{m.id}
		return m, func() tea.Msg { return openedMsg{from: me, err: openLink(link)} }
	}
	if step.Live != nil {
		switch {
		case key == "c":
			return m.act(step, "cancel")
		case key == "enter" && step.Live.AskWhenDone:
			return m.act(step, "finished")
		}
		return m, nil
	}
	switch key {
	case "enter":
		switch action := primary(step); action {
		case "":
			return m, nil
		case "token":
			return m.enterText(step, true), nil
		case "install":
			// The exact commands are what is approved, so none may be off screen.
			if !m.readToEnd() {
				m.scroll += m.room()
				return m, nil
			}
			return m.act(step, action)
		default:
			return m.act(step, action)
		}
	case "i":
		if installs(step) && open(step) {
			return m.act(step, "installed")
		}
	case "p":
		if installs(step) && open(step) {
			return m.enterText(step, false), nil
		}
	case "s":
		if open(step) {
			return m.act(step, "skip")
		}
	case "t":
		return m.act(step, "test")
	}
	return m, nil
}

// stepLink is the web address a step sends the person to, if it has one.
func stepLink(s client.SkillStep) string {
	link := s.URL
	if s.Live != nil && s.Live.Link != "" {
		link = s.Live.Link
	}
	if strings.HasPrefix(link, "https://") || strings.HasPrefix(link, "http://") {
		return link
	}
	return ""
}

func installs(s client.SkillStep) bool { return s.Kind == "program" || s.Kind == "runtime" }

// primary is what enter does on a step, or "".
func primary(s client.SkillStep) string {
	switch s.Kind {
	case "sign_in", "token", "test":
		return s.Kind
	case "skill":
		if open(s) {
			return "look"
		}
	case "program", "runtime":
		if open(s) && s.CanRun && s.Approval != "" {
			return "install"
		}
	}
	return ""
}

func (m Model) entryKey(msg tea.KeyMsg) (Model, tea.Cmd) {
	if msg.Type != tea.KeyEnter {
		var cmd tea.Cmd
		m.input, cmd = m.input.Update(msg)
		return m, cmd
	}
	typed := strings.TrimSpace(m.input.Value())
	if typed == "" {
		return m, nil
	}
	m.input.Reset()
	do := client.SkillSetupAction{Action: "installed", Step: m.entry.ID, Path: typed}
	busy := "Checking that program…"
	if m.secret {
		do = client.SkillSetupAction{Action: "token", Step: m.entry.ID, Token: typed}
		busy = "Checking the token and saving it in this PC's keychain…"
	}
	row := m.row
	m, _ = m.back()
	m.row, m.moved, m.busy = row, false, busy
	return m, m.actCmd(do)
}
