// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
package root

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/sessionstore"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/sessions"
)

// controlClient records the session control calls it is sent. unsupported
// makes it answer like gaiacpp: the methods exist, the agent reads neither.
type controlClient struct {
	calls       []string
	err         error
	unsupported bool
}

func (c *controlClient) Send(context.Context, string) (<-chan interface{}, error) {
	return make(chan interface{}), nil
}
func (c *controlClient) Close() error { return nil }
func (c *controlClient) RenameSession(id, title string) error {
	c.calls = append(c.calls, "rename "+id+" "+title)
	return c.err
}
func (c *controlClient) GroupSession(id, group string) error {
	c.calls = append(c.calls, fmt.Sprintf("group %s %q", id, group))
	return c.err
}
func (c *controlClient) PinSession(id string, pinned bool) error {
	c.calls = append(c.calls, fmt.Sprintf("pin %s %t", id, pinned))
	return c.err
}
func (c *controlClient) StopSession(id string) error {
	c.calls = append(c.calls, "stop "+id)
	return c.err
}
func (c *controlClient) Supports(cap client.Capability) (supported, known bool) {
	return cap == client.CapabilitySessionControl && !c.unsupported, true
}

// locks is a lock probe a test can change between polls.
type locks struct {
	held map[string]bool
	err  error
}

func (l *locks) probe(lock string) (bool, error) {
	return l.held[strings.TrimSuffix(filepath.Base(lock), ".lock")], l.err
}

func seedChild(t *testing.T, dir, id, title, parent, status string) {
	t.Helper()
	meta, _ := json.Marshal(map[string]any{
		"version": 1, "id": id, "title": title, "kind": "chat", "status": status,
		"created_at": 1.0, "updated_at": 2.0, "pid": 7, "turns": 1, "parent": parent, "title_custom": true,
	})
	if err := os.WriteFile(filepath.Join(dir, id+".json"), meta, 0o600); err != nil {
		t.Fatal(err)
	}
	turn, _ := json.Marshal(sessionstore.Turn{User: "the brief", Answer: "the report"})
	if err := os.WriteFile(filepath.Join(dir, id+".jsonl"), append(turn, '\n'), 0o600); err != nil {
		t.Fatal(err)
	}
}

// parentChat is a chat with the list open over it, a child (abcdef21) its
// agent is still running, and a client and lock probe the test controls.
func parentChat(t *testing.T) (FlagshipModel, string, *controlClient, *locks) {
	t.Helper()
	m, dir := sessionChat(t)
	ctl := &controlClient{}
	m.chatClient.set(ctl)
	lk := &locks{held: map[string]bool{m.SessionID(): true, "abcdef21": true}}
	m.sessionHeld = lk.probe
	seedSession(t, dir, m.SessionID(), "Compare and check", true, sessionstore.Turn{User: "q", Answer: "a"})
	seedChild(t, dir, "abcdef21", "Compare CSV parsers", m.SessionID(), "running")
	return step(t, m, chat.OpenSessionsMsg{}), dir, ctl, lk
}

func child(t *testing.T, m FlagshipModel, dir, id string) sessionstore.Session {
	t.Helper()
	s, err := sessionstore.Get(dir, id, m.held())
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func TestRenameAndStopReachTheChatsAgent(t *testing.T) {
	m, _, ctl, _ := parentChat(t)
	m = step(t, m, sessions.RenameMsg{ID: "abcdef21", Title: "CSV parsers"})
	if !strings.Contains(m.sessionsPanel.Notice(), `Renaming it to "CSV parsers"`) {
		t.Fatalf("notice %q", m.sessionsPanel.Notice())
	}
	m = step(t, m, sessions.StopChildMsg{ID: "abcdef21"})
	if !strings.Contains(m.sessionsPanel.Notice(), "Stopping it") {
		t.Fatalf("notice %q", m.sessionsPanel.Notice())
	}
	if got := strings.Join(ctl.calls, "|"); got != "rename abcdef21 CSV parsers|stop abcdef21" {
		t.Fatalf("calls = %q", got)
	}
	if m.activeView != viewSessions {
		t.Fatal("the list closed")
	}
}

func TestAnAgentThatCannotControlSessionsSaysSo(t *testing.T) {
	for name, c := range map[string]client.AgentClient{
		"a transport without the calls":    &nullClient{},
		"an agent that reads neither verb": &controlClient{unsupported: true},
	} {
		t.Run(name, func(t *testing.T) {
			m, dir, _, _ := parentChat(t)
			m.chatClient.set(c)
			m = step(t, m, sessions.RenameMsg{ID: "abcdef21", Title: "New"})
			if got := m.sessionsPanel.Notice(); !strings.Contains(got, "This agent can't rename sessions") {
				t.Fatalf("rename notice %q", got)
			}
			m = step(t, m, sessions.StopChildMsg{ID: "abcdef21"})
			if got := m.sessionsPanel.Notice(); !strings.Contains(got, "This agent can't stop sessions") {
				t.Fatalf("stop notice %q", got)
			}
			next, cmd := m.Update(sessions.StopAndOpenChildMsg{Session: child(t, m, dir, "abcdef21")})
			m = next.(FlagshipModel)
			if got := m.sessionsPanel.Notice(); cmd != nil || m.sessionsPanel.Opening() != "" || !strings.Contains(got, "can't stop sessions") {
				t.Fatalf("stop-and-open: notice %q, opening %q", got, m.sessionsPanel.Opening())
			}
			if ctl, ok := c.(*controlClient); ok && len(ctl.calls) != 0 {
				t.Fatalf("sent %v to an agent that cannot read it", ctl.calls)
			}
		})
	}
}

func TestAFailedControlWriteIsShown(t *testing.T) {
	m, dir, ctl, _ := parentChat(t)
	ctl.err = errors.New("could not reach the agent")
	m = step(t, m, sessions.RenameMsg{ID: "abcdef21", Title: "New"})
	if got := m.sessionsPanel.Notice(); !strings.Contains(got, "Could not rename the session: could not reach the agent") {
		t.Fatalf("rename notice %q", got)
	}
	m = step(t, m, sessions.StopChildMsg{ID: "abcdef21"})
	if got := m.sessionsPanel.Notice(); !strings.Contains(got, "Could not stop the session: could not reach the agent") {
		t.Fatalf("stop notice %q", got)
	}
	next, cmd := m.Update(sessions.StopAndOpenChildMsg{Session: child(t, m, dir, "abcdef21")})
	if cmd != nil || next.(FlagshipModel).sessionsPanel.Opening() != "" {
		t.Fatal("a stop that was never sent is being waited on")
	}
}

// The real client, with no agent process up yet, refuses instead of dropping it.
func TestControlWithNoAgentRunningIsShown(t *testing.T) {
	m, _ := sessionChat(t)
	m = step(t, m, chat.OpenSessionsMsg{})
	m = step(t, m, sessions.RenameMsg{ID: "abcdef21", Title: "New"})
	if got := m.sessionsPanel.Notice(); !strings.Contains(got, "Could not rename the session") || !strings.Contains(got, "not running") {
		t.Fatalf("notice %q", got)
	}
}

func TestOpeningAChildThisChatIsRunningAsksFirst(t *testing.T) {
	m, dir, ctl, _ := parentChat(t)
	before := m.SessionID()
	m = step(t, m, sessions.SelectedMsg{Session: child(t, m, dir, "abcdef21")})
	if m.SessionID() != before || len(ctl.calls) != 0 {
		t.Fatalf("session %q calls %v: nothing may happen before the answer", m.SessionID(), ctl.calls)
	}
	if !strings.Contains(m.sessionsPanel.View(), `"Compare CSV parsers" is still working. Stop it and open it?`) {
		t.Fatalf("no question:\n%s", m.sessionsPanel.View())
	}
	// Keeping it running goes back to the list, with nothing sent.
	m = step(t, m, key("k"))
	if m.activeView != viewSessions || len(ctl.calls) != 0 || m.SessionID() != before {
		t.Fatalf("k: view %v calls %v", m.activeView, ctl.calls)
	}
}

func TestAChildAnotherChatIsRunningIsNotStoppedFromHere(t *testing.T) {
	m, dir, ctl, lk := parentChat(t)
	seedChild(t, dir, "abcdef22", "Someone else's", "abcdef99", "running")
	lk.held["abcdef22"] = true
	m = step(t, m, sessions.SelectedMsg{Session: child(t, m, dir, "abcdef22")})
	if len(ctl.calls) != 0 || !strings.Contains(lastStatus(m), "open in another GAIA window") {
		t.Fatalf("calls %v status %q", ctl.calls, lastStatus(m))
	}
}

// stopAndWait answers the question with s and returns the first poll.
func stopAndWait(t *testing.T, m FlagshipModel, dir string) (FlagshipModel, tea.Cmd) {
	t.Helper()
	m = step(t, m, sessions.SelectedMsg{Session: child(t, m, dir, "abcdef21")})
	next, cmd := m.Update(sessions.StopAndOpenChildMsg{Session: child(t, m, dir, "abcdef21")})
	m = next.(FlagshipModel)
	if cmd == nil || m.sessionsPanel.Opening() != "abcdef21" {
		t.Fatalf("no wait started: opening %q", m.sessionsPanel.Opening())
	}
	return m, cmd
}

func TestStopThenOpenWaitsForTheChildToLetGo(t *testing.T) {
	m, dir, ctl, lk := parentChat(t)
	before := m.SessionID()
	m, _ = stopAndWait(t, m, dir)
	if got := strings.Join(ctl.calls, "|"); got != "stop abcdef21" {
		t.Fatalf("calls = %q", got)
	}
	s := child(t, m, dir, "abcdef21")

	// Still held: keep polling, open nothing.
	next, cmd := m.Update(childStopPollMsg{session: s, try: 1})
	m = next.(FlagshipModel)
	if cmd == nil || m.SessionID() != before || m.sessionsPanel.Opening() != "abcdef21" {
		t.Fatalf("held: cmd %v session %q", cmd != nil, m.SessionID())
	}

	// The child's process exits: its lock goes and its index says done.
	lk.held["abcdef21"] = false
	seedChild(t, dir, "abcdef21", "Compare CSV parsers", before, "done")
	m = step(t, m, childStopPollMsg{session: s, try: 2})
	if m.SessionID() != "abcdef21" || m.activeView != viewChat || m.sessionsPanel != nil {
		t.Fatalf("session %q view %v: the stopped child did not open", m.SessionID(), m.activeView)
	}
	if got := m.chat.Messages(); len(got) < 3 || got[1].Content != "the report" {
		t.Fatalf("transcript %+v", got)
	}
}

func TestAChildThatNeverLetsGoIsReportedNotOpened(t *testing.T) {
	m, dir, _, _ := parentChat(t)
	before := m.SessionID()
	m, _ = stopAndWait(t, m, dir)
	s := child(t, m, dir, "abcdef21")
	next, cmd := m.Update(childStopPollMsg{session: s, try: childStopTries})
	m = next.(FlagshipModel)
	got := m.sessionsPanel.Notice()
	if cmd != nil || m.SessionID() != before || m.sessionsPanel.Opening() != "" ||
		!strings.Contains(got, "still working after 15 seconds") {
		t.Fatalf("cmd %v session %q notice %q", cmd != nil, m.SessionID(), got)
	}
}

func TestALockProbeErrorWhileWaitingIsShown(t *testing.T) {
	m, dir, _, lk := parentChat(t)
	m, _ = stopAndWait(t, m, dir)
	s := child(t, m, dir, "abcdef21")
	lk.err = errors.New("permission denied")
	next, cmd := m.Update(childStopPollMsg{session: s, try: 1})
	got := next.(FlagshipModel).sessionsPanel.Notice()
	if cmd != nil || !strings.Contains(got, "has stopped: permission denied") {
		t.Fatalf("cmd %v notice %q", cmd != nil, got)
	}
}

// Esc ends the wait, so a poll that lands afterwards must not switch chats.
func TestAPollAfterTheUserStoppedWaitingDoesNothing(t *testing.T) {
	m, dir, _, lk := parentChat(t)
	before := m.SessionID()
	m, _ = stopAndWait(t, m, dir)
	s := child(t, m, dir, "abcdef21")
	m = step(t, m, key("esc"))
	if m.sessionsPanel == nil || m.sessionsPanel.Opening() != "" {
		t.Fatal("esc did not end the wait")
	}
	lk.held["abcdef21"] = false
	next, cmd := m.Update(childStopPollMsg{session: s, try: 2})
	if cmd != nil || next.(FlagshipModel).SessionID() != before {
		t.Fatal("a poll nobody is waiting on opened the session")
	}
}

func TestThePollTimeoutIsFifteenSeconds(t *testing.T) {
	if got := childStopPoll * childStopTries; got.Seconds() != 15 {
		t.Fatalf("the wait is %v", got)
	}
}

// A brief is the parent session's words, so a reopened child must not show it
// as something the user typed.
func TestABriefIsRedrawnAsANoteNotAsTheUser(t *testing.T) {
	turns := []sessionstore.Turn{
		{User: "[session-brief]\ncount the files\n\n(This brief came from ...)", Answer: "3 files"},
		{User: "and the folders?", Answer: "2 folders"},
	}

	msgs := resumedTranscript(sessionstore.Session{Title: "Kid"}, turns)

	if msgs[0].Role != chat.RoleStatus || !strings.HasPrefix(msgs[0].Content, "From the session that started this one:\ncount the files") {
		t.Fatalf("brief redrawn as %q: %q", msgs[0].Role, msgs[0].Content)
	}
	if strings.Contains(msgs[0].Content, "[session-brief]") {
		t.Fatalf("the marker leaked into the transcript: %q", msgs[0].Content)
	}
	if msgs[2].Role != chat.RoleUser || msgs[2].Content != "and the folders?" {
		t.Fatalf("a typed question redrawn as %q: %q", msgs[2].Role, msgs[2].Content)
	}
}

func TestGroupAndPinReachTheChatsAgent(t *testing.T) {
	m, _, ctl, _ := parentChat(t)
	id := m.SessionID()
	for _, tc := range []struct {
		msg    tea.Msg
		notice string
	}{
		{sessions.GroupMsg{ID: id, Group: "رحلات العائلة"}, `Moving it to "رحلات العائلة".`},
		{sessions.GroupMsg{ID: id}, "Taking it out of its group."},
		{sessions.PinMsg{ID: id, Pinned: true}, "Pinning it to the top of the list."},
		{sessions.PinMsg{ID: id}, "Unpinning it."},
	} {
		m = step(t, m, tc.msg)
		if got := m.sessionsPanel.Notice(); got != tc.notice {
			t.Fatalf("%#v: notice %q, want %q", tc.msg, got, tc.notice)
		}
	}
	want := fmt.Sprintf(`group %[1]s "رحلات العائلة"|group %[1]s ""|pin %[1]s true|pin %[1]s false`, id)
	if got := strings.Join(ctl.calls, "|"); got != want {
		t.Fatalf("calls = %q, want %q", got, want)
	}
	if m.activeView != viewSessions {
		t.Fatal("the list closed")
	}
}

func TestAnAgentThatCannotFileSessionsSaysSo(t *testing.T) {
	for name, c := range map[string]client.AgentClient{
		"a transport without the calls":    &nullClient{},
		"an agent that reads neither verb": &controlClient{unsupported: true},
	} {
		t.Run(name, func(t *testing.T) {
			m, _, _, _ := parentChat(t)
			m.chatClient.set(c)
			m = step(t, m, sessions.GroupMsg{ID: m.SessionID(), Group: "Work"})
			if got := m.sessionsPanel.Notice(); !strings.Contains(got, "This agent can't group sessions. Only GAIA's Python agent can.") {
				t.Fatalf("group notice %q", got)
			}
			m = step(t, m, sessions.PinMsg{ID: m.SessionID(), Pinned: true})
			if got := m.sessionsPanel.Notice(); !strings.Contains(got, "This agent can't pin sessions. Only GAIA's Python agent can.") {
				t.Fatalf("pin notice %q", got)
			}
			if ctl, ok := c.(*controlClient); ok && len(ctl.calls) != 0 {
				t.Fatalf("sent %v to an agent that cannot read it", ctl.calls)
			}
		})
	}
}

func TestAFailedGroupOrPinWriteIsShown(t *testing.T) {
	m, _, ctl, _ := parentChat(t)
	ctl.err = errors.New("could not reach the agent")
	m = step(t, m, sessions.GroupMsg{ID: m.SessionID(), Group: "Work"})
	if got := m.sessionsPanel.Notice(); got != "Could not group the session: could not reach the agent" {
		t.Fatalf("group notice %q", got)
	}
	m = step(t, m, sessions.PinMsg{ID: m.SessionID(), Pinned: true})
	if got := m.sessionsPanel.Notice(); got != "Could not pin the session: could not reach the agent" {
		t.Fatalf("pin notice %q", got)
	}
	if !strings.Contains(m.sessionsPanel.View(), "Could not pin the session") {
		t.Fatalf("the error is not on screen:\n%s", m.sessionsPanel.View())
	}
}

// The keys, end to end: the panel's message reaches the agent through the host.
func TestPAndGInTheListReachTheChatsAgent(t *testing.T) {
	m, _, ctl, _ := parentChat(t)
	id := m.SessionID()
	next, load := m.Update(chat.OpenSessionsMsg{})
	m = step(t, next.(FlagshipModel), load())
	// send presses a key and delivers what the list answers with, if anything.
	send := func(k tea.KeyMsg, answers bool) {
		t.Helper()
		next, cmd := m.Update(k)
		m = next.(FlagshipModel)
		if !answers {
			return
		}
		if cmd == nil {
			t.Fatalf("%q answered nothing: %q", k.String(), m.sessionsPanel.Notice())
		}
		m = step(t, m, cmd())
	}
	send(key("p"), true)
	send(key("g"), false)
	for _, r := range "Work" {
		send(key(string(r)), false)
	}
	send(tea.KeyMsg{Type: tea.KeyEnter}, true)
	want := fmt.Sprintf(`pin %[1]s true|group %[1]s "Work"`, id)
	if got := strings.Join(ctl.calls, "|"); got != want {
		t.Fatalf("calls = %q, want %q", got, want)
	}
	// The started session under it is refused in the list, and nothing is sent.
	send(tea.KeyMsg{Type: tea.KeyDown}, false)
	for _, k := range []string{"p", "g"} {
		next, cmd := m.Update(key(k))
		m = next.(FlagshipModel)
		if cmd != nil || m.sessionsPanel.Grouping() {
			t.Fatalf("%s on a started session did something", k)
		}
		if got := m.sessionsPanel.Notice(); !strings.Contains(got, "filed with the session that started it") {
			t.Fatalf("%s notice %q", k, got)
		}
	}
	if got := strings.Join(ctl.calls, "|"); got != want {
		t.Fatalf("a started session was filed: %q", got)
	}
}
