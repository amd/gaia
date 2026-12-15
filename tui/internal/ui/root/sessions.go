// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/filelock"
	"github.com/amd/gaia/tui/internal/sessionstore"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/sessions"
)

// WithResume reopens session s at launch, its transcript already on screen.
func (m FlagshipModel) WithResume(s sessionstore.Session, turns []sessionstore.Turn) FlagshipModel {
	m.resumeID = s.ID
	m.pendingTranscript = resumedTranscript(s, turns)
	return m
}

// WithSessionPicker opens the /sessions list as soon as the chat does
// (--resume with no id).
func (m FlagshipModel) WithSessionPicker() FlagshipModel {
	m.pickSessionOnLaunch = true
	return m
}

// WithSessionsDir points the store somewhere else; tests use a temp dir.
func (m FlagshipModel) WithSessionsDir(dir string) FlagshipModel {
	m.sessionsDir = dir
	return m
}

// SessionID is the session the chat on screen writes to; empty before launch.
func (m FlagshipModel) SessionID() string { return m.sessionID }

// keepsSessions reports whether agent writes a session the list can reopen:
// only the flagship the TUI spawns over stdio does.
func keepsSessions(agent catalog.Agent) bool {
	return agent.ID == catalog.FlagshipID && agent.Transport == catalog.TransportSubprocess
}

func (m FlagshipModel) storeDir() (string, error) {
	if m.sessionsDir != "" {
		return m.sessionsDir, nil
	}
	return sessionstore.Dir()
}

// sessionPlan is how one launch keeps its history: the file, and the id and
// kind that list it. A file with no kind is kept but not listed; notice then
// tells the user why it is missing from /sessions.
type sessionPlan struct {
	id, file, kind, notice string
}

// sessionLaunch plans the agent's history: the session being resumed, the
// file GAIA_HISTORY_FILE pins, or a new session. Empty for an agent that
// keeps none.
func (m *FlagshipModel) sessionLaunch(agent catalog.Agent) (sessionPlan, error) {
	if !keepsSessions(agent) {
		return sessionPlan{}, nil
	}
	dir, err := m.storeDir()
	if err != nil {
		return sessionPlan{}, err
	}
	id := m.resumeID
	m.resumeID = ""
	if id == "" {
		if pinned := os.Getenv(client.HistoryFileEnv); pinned != "" {
			return pinnedPlan(dir, pinned), nil
		}
		if id, err = sessionstore.NewID(); err != nil {
			return sessionPlan{}, err
		}
	}
	return sessionPlan{id: id, file: sessionstore.HistoryPath(dir, id), kind: sessionstore.KindChat}, nil
}

// pinnedPlan honours GAIA_HISTORY_FILE. It is listed only when it is a file
// /sessions can find and reopen: <id>.sqlite3 inside the session store.
func pinnedPlan(dir, pinned string) sessionPlan {
	stem := filepath.Base(pinned)
	if filepath.Ext(stem) == ".sqlite3" {
		stem = stem[:len(stem)-len(".sqlite3")]
		if sessionstore.ValidID(stem) && sameDir(filepath.Dir(pinned), dir) {
			return sessionPlan{id: stem, file: pinned, kind: sessionstore.KindChat}
		}
	}
	return sessionPlan{file: pinned, notice: fmt.Sprintf(
		"This chat keeps its history in %s, as %s asks. It won't appear in /sessions: "+
			"only sessions GAIA names itself, in %s, are listed. Unset %s to get a listed session.",
		pinned, client.HistoryFileEnv, dir, client.HistoryFileEnv)}
}

func sameDir(a, b string) bool {
	ia, errA := os.Stat(a)
	ib, errB := os.Stat(b)
	return errA == nil && errB == nil && os.SameFile(ia, ib)
}

// launchOrPick is the gate's hand-off: straight into chat or, for a bare
// --resume, the session list first, so the one chat that opens is the one
// picked and its startup work (opening /model turn, warm-up) is never spent on
// a chat that is about to be replaced.
func (m FlagshipModel) launchOrPick(agent catalog.Agent, verified bool) (tea.Model, tea.Cmd) {
	if !m.pickSessionOnLaunch {
		return m.launchAgent(agent, verified)
	}
	m.pickSessionOnLaunch = false
	m.agent = agent
	m.launchVerified = verified
	return m.openSessions(false)
}

// say puts a line in the chat, or holds it for the first chat frame when the
// list was opened before any chat existed.
func (m *FlagshipModel) say(text string) {
	if m.chat != nil {
		m.chat.AppendStatus(text)
		return
	}
	if m.launchNotice != "" {
		text = m.launchNotice + " " + text
	}
	m.launchNotice = text
}

func (m FlagshipModel) openSessions(allKinds bool) (tea.Model, tea.Cmd) {
	if !keepsSessions(m.agent) {
		m.say(noSessionsReason(m.agent))
		return m.leaveSessions()
	}
	dir, err := m.storeDir()
	if err != nil {
		m.say("Cannot list sessions: " + err.Error())
		return m.leaveSessions()
	}
	panel := sessions.New(dir, m.sessionID, allKinds, m.held(), m.width, m.height)
	m.sessionsPanel = &panel
	m.activeView = viewSessions
	return m, panel.Init()
}

func noSessionsReason(agent catalog.Agent) string {
	if agent.ID == catalog.FlagshipID {
		return "This GAIA runs through the background service, which does not keep sessions to " +
			"reopen yet — only the GAIA agent the TUI starts itself does."
	}
	return fmt.Sprintf("%s does not keep sessions to reopen — only the built-in GAIA agent does.", agent.Name)
}

// leaveSessions closes the list: back to the chat, or into a new one when the
// list came first (bare --resume) and nothing was picked.
func (m FlagshipModel) leaveSessions() (tea.Model, tea.Cmd) {
	m.sessionsPanel = nil
	if m.chat == nil {
		return m.launchAgent(m.agent, m.launchVerified)
	}
	m.activeView = viewChat
	return m.syncChatSize()
}

// updateSessions drives the open list. Input is the list's alone; everything
// else also reaches the chat behind it, so a running turn, its spinner and its
// startup work carry on while the user looks for a session.
func (m FlagshipModel) updateSessions(msg tea.Msg) (tea.Model, tea.Cmd) {
	if m.sessionsPanel == nil {
		return m, nil
	}
	var cmds []tea.Cmd
	switch msg.(type) {
	case tea.KeyMsg, tea.MouseMsg:
	default:
		if m.chat != nil {
			updated, cmd := m.chat.Update(msg)
			c := updated.(chat.ChatModel)
			m.chat = &c
			cmds = append(cmds, cmd)
		}
	}
	updated, cmd := m.sessionsPanel.Update(msg)
	panel := updated.(sessions.Model)
	m.sessionsPanel = &panel
	return m, tea.Batch(append(cmds, cmd)...)
}

// resumeSession replaces the chat on screen with session s: its transcript is
// redrawn and the agent is restarted on its history file, so the model
// remembers it too. A turn still running, here or in a session this chat
// started, is only stopped once the user says so.
func (m FlagshipModel) resumeSession(s sessionstore.Session) (tea.Model, tea.Cmd) {
	switch {
	case m.chat != nil && s.ID == m.sessionID:
		m.say("That is the session you are in.")
		return m.leaveSessions()
	case s.Live && m.chatClient.closingDone(s.ID) != nil:
		return m.awaitClose(s)
	case s.Live && m.sessionID != "" && s.Parent == m.sessionID && m.sessionsPanel != nil:
		panel := m.sessionsPanel.AskStopChild(s)
		m.sessionsPanel = &panel
		return m, nil
	case s.Live:
		m.say(fmt.Sprintf("%q is open in another GAIA window. Close it there, then reopen it here.", title(s)))
		return m.leaveSessions()
	case m.chat != nil && m.chat.IsStreaming() && m.sessionsPanel != nil:
		panel := m.sessionsPanel.AskStopTurn(s)
		m.sessionsPanel = &panel
		return m, nil
	}
	return m.reopen(s)
}

// reopen switches to s, stopping a running turn if one is left; the user has
// already agreed to that. The new chat says which turn was stopped.
func (m FlagshipModel) reopen(s sessionstore.Session) (tea.Model, tea.Cmd) {
	dir, err := m.storeDir()
	if err != nil {
		m.say("Cannot reopen the session: " + err.Error())
		return m.leaveSessions()
	}
	turns, err := sessionstore.Transcript(dir, s.ID)
	if err != nil {
		m.say("Cannot reopen the session: " + err.Error())
		return m.leaveSessions()
	}
	stopping := ""
	if m.chat != nil && m.chat.IsStreaming() {
		stopping = m.currentTitle(dir)
	}
	m.sessionsPanel = nil
	m.resumeID = s.ID
	m.pendingTranscript = resumedTranscript(s, turns)
	// A chat on screen already passed the gate on this machine.
	verified := m.chat != nil || m.launchVerified
	updated, cmd := m.launchAgent(m.agent, verified)
	got, ok := updated.(FlagshipModel)
	if ok && stopping != "" && got.chat != nil && got.sessionID == s.ID {
		got.chat.AppendStatus(fmt.Sprintf("Stopped the turn that was running in %q to reopen %q.", stopping, title(s)))
		return got, cmd
	}
	return updated, cmd
}

// currentTitle names the session on screen for the stop notice.
func (m FlagshipModel) currentTitle(dir string) string {
	if m.sessionID != "" {
		if cur, err := sessionstore.Get(dir, m.sessionID, filelock.Held); err == nil && cur.Title != "" {
			return cur.Title
		}
	}
	return "the previous session"
}

// sessionClosedMsg reports that this window's agent for Session has exited.
// from is the session on screen when the reopen was asked for.
type sessionClosedMsg struct {
	Session sessionstore.Session
	from    string
}

// awaitClose handles picking a session this window only just left: its agent
// is still saving and holds the session, so it is reopened once that agent
// exits rather than refused as open elsewhere.
func (m FlagshipModel) awaitClose(s sessionstore.Session) (tea.Model, tea.Cmd) {
	done := m.chatClient.closingDone(s.ID)
	m.say(fmt.Sprintf("%q is still closing — GAIA is saving it. It reopens here as soon as that finishes.", title(s)))
	from := m.sessionID
	next, cmd := m.leaveSessions()
	wait := func() tea.Msg {
		<-done
		return sessionClosedMsg{Session: s, from: from}
	}
	return next, tea.Batch(cmd, wait)
}

// reopenClosed finishes awaitClose. If the user moved on meanwhile (another
// session, a new turn, another screen) it only says the session is free.
func (m FlagshipModel) reopenClosed(msg sessionClosedMsg) (tea.Model, tea.Cmd) {
	if m.chat == nil || m.sessionID != msg.from || m.chat.IsStreaming() || m.activeView != viewChat {
		if m.chat != nil {
			m.chat.AppendStatus(fmt.Sprintf("%q has finished closing. Reopen it from /sessions.", title(msg.Session)))
		}
		return m, nil
	}
	dir, err := m.storeDir()
	if err != nil {
		m.say("Cannot reopen the session: " + err.Error())
		return m, nil
	}
	s, err := sessionstore.Get(dir, msg.Session.ID, filelock.Held)
	if err != nil {
		m.say("Cannot reopen the session: " + err.Error())
		return m, nil
	}
	if s.Live {
		m.say(fmt.Sprintf("%q is open in another GAIA window. Close it there, then reopen it here.", title(s)))
		return m, nil
	}
	return m.reopen(s)
}

func title(s sessionstore.Session) string {
	if s.Title == "" {
		return "untitled session"
	}
	return s.Title
}

// resumedTranscript redraws a session's finished turns, then says where the
// conversation picks up.
func resumedTranscript(s sessionstore.Session, turns []sessionstore.Turn) []chat.Message {
	msgs := make([]chat.Message, 0, 2*len(turns)+1)
	for _, t := range turns {
		msgs = append(msgs, askedBy(t.User))
		if t.Error != "" {
			msgs = append(msgs, chat.Message{Role: chat.RoleError, Content: t.Error})
		} else {
			msgs = append(msgs, chat.Message{Role: chat.RoleAssistant, Content: t.Answer})
		}
	}
	note := fmt.Sprintf("Reopened %q — GAIA remembers everything above; carry on below.", title(s))
	if s.Interrupted {
		note = fmt.Sprintf("Reopened %q — its last turn stopped before it finished; ask again to retry it.", title(s))
	}
	return append(msgs, chat.Message{Role: chat.RoleStatus, Content: note})
}

// briefMarker is the first line of a turn another session asked for
// (BRIEF_MARKER in gaia/agents/tools/session_tools.py).
const briefMarker = "[session-brief]"

// askedBy redraws what a turn was asked: the user's own words as theirs, a
// brief from the session that started this one as a note, never as "You".
func askedBy(asked string) chat.Message {
	first, rest, _ := strings.Cut(asked, "\n")
	if strings.TrimSpace(first) != briefMarker {
		return chat.Message{Role: chat.RoleUser, Content: asked}
	}
	return chat.Message{Role: chat.RoleStatus, Content: "From the session that started this one:\n" + rest}
}

func (m FlagshipModel) held() sessionstore.Held {
	if m.sessionHeld != nil {
		return m.sessionHeld
	}
	return filelock.Held
}

// current is the client behind the chat on screen; nil before one is up.
func (b *clientBox) current() client.AgentClient {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.c
}

// sessionController is the chat's agent as something that can rename, file and
// stop sessions, or the line saying why it can't do action.
func (m FlagshipModel) sessionController(action string) (client.SessionController, string) {
	c := m.chatClient.current()
	if c == nil {
		return nil, fmt.Sprintf("No chat is open yet, so there is no agent to %s a session. Open one first.", action)
	}
	ctl, ok := c.(client.SessionController)
	if r, reports := c.(client.CapabilityReporter); ok && reports {
		if supported, known := r.Supports(client.CapabilitySessionControl); known && !supported {
			ok = false
		}
	}
	if !ok {
		return nil, fmt.Sprintf("This agent can't %s sessions. Only GAIA's Python agent can.", action)
	}
	return ctl, ""
}

// panelSay answers in the list when it is open, else in the chat.
func (m *FlagshipModel) panelSay(text string) {
	if m.sessionsPanel == nil {
		m.say(text)
		return
	}
	panel := m.sessionsPanel.Say(text)
	m.sessionsPanel = &panel
}

// renameSession asks the chat's agent to retitle a session. Nothing comes
// back on the wire: the list shows the new title once the agent has written it.
func (m FlagshipModel) renameSession(msg sessions.RenameMsg) (tea.Model, tea.Cmd) {
	ctl, why := m.sessionController("rename")
	switch {
	case ctl == nil:
		m.panelSay(why)
	default:
		if err := ctl.RenameSession(msg.ID, msg.Title); err != nil {
			m.panelSay("Could not rename the session: " + err.Error())
		} else {
			m.panelSay(fmt.Sprintf("Renaming it to %q.", msg.Title))
		}
	}
	return m, nil
}

// groupSession asks the chat's agent to file a session under a group, or take
// it out of one. The list moves the row once the agent has written it.
func (m FlagshipModel) groupSession(msg sessions.GroupMsg) (tea.Model, tea.Cmd) {
	ctl, why := m.sessionController("group")
	switch {
	case ctl == nil:
		m.panelSay(why)
	default:
		if err := ctl.GroupSession(msg.ID, msg.Group); err != nil {
			m.panelSay("Could not group the session: " + err.Error())
		} else if msg.Group == "" {
			m.panelSay("Taking it out of its group.")
		} else {
			m.panelSay(fmt.Sprintf("Moving it to %q.", msg.Group))
		}
	}
	return m, nil
}

// pinSession asks the chat's agent to pin or unpin a session.
func (m FlagshipModel) pinSession(msg sessions.PinMsg) (tea.Model, tea.Cmd) {
	ctl, why := m.sessionController("pin")
	switch {
	case ctl == nil:
		m.panelSay(why)
	default:
		if err := ctl.PinSession(msg.ID, msg.Pinned); err != nil {
			m.panelSay("Could not pin the session: " + err.Error())
		} else if msg.Pinned {
			m.panelSay("Pinning it to the top of the list.")
		} else {
			m.panelSay("Unpinning it.")
		}
	}
	return m, nil
}

// stopChild asks the chat's agent to stop a session it started.
func (m FlagshipModel) stopChild(msg sessions.StopChildMsg) (tea.Model, tea.Cmd) {
	ctl, why := m.sessionController("stop")
	switch {
	case ctl == nil:
		m.panelSay(why)
	default:
		if err := ctl.StopSession(msg.ID); err != nil {
			m.panelSay("Could not stop the session: " + err.Error())
		} else {
			m.panelSay("Stopping it. Its row changes once the turn has ended.")
		}
	}
	return m, nil
}

const (
	childStopPoll = 250 * time.Millisecond
	// childStopTries bounds the wait for a stopped session to let go: 15 s.
	childStopTries = 60
)

// childStopPollMsg is one look at whether session, asked to stop, still
// holds its lock.
type childStopPollMsg struct {
	session sessionstore.Session
	try     int
}

func pollChildStop(s sessionstore.Session, try int) tea.Cmd {
	return tea.Tick(childStopPoll, func(time.Time) tea.Msg { return childStopPollMsg{session: s, try: try} })
}

// stopAndOpenChild stops a session this chat's agent is still running and
// opens it once that agent's child process has exited.
func (m FlagshipModel) stopAndOpenChild(s sessionstore.Session) (tea.Model, tea.Cmd) {
	ctl, why := m.sessionController("stop")
	if ctl == nil {
		m.panelSay(why)
		return m, nil
	}
	if err := ctl.StopSession(s.ID); err != nil {
		m.panelSay("Could not stop the session: " + err.Error())
		return m, nil
	}
	if m.sessionsPanel == nil {
		return m, nil
	}
	panel := m.sessionsPanel.AwaitStop(s)
	m.sessionsPanel = &panel
	return m, pollChildStop(s, 1)
}

// openStoppedChild finishes stopAndOpenChild. A poll for a session the user
// is no longer waiting on is dropped.
func (m FlagshipModel) openStoppedChild(msg childStopPollMsg) (tea.Model, tea.Cmd) {
	s := msg.session
	if m.sessionsPanel == nil || m.sessionsPanel.Opening() != s.ID {
		return m, nil
	}
	dir, err := m.storeDir()
	if err != nil {
		m.panelSay("Cannot reopen the session: " + err.Error())
		return m, nil
	}
	live, err := m.held()(sessionstore.LockPath(dir, s.ID))
	if err != nil {
		m.panelSay(fmt.Sprintf("Cannot tell whether %q has stopped: %v", title(s), err))
		return m, nil
	}
	if live {
		if msg.try >= childStopTries {
			m.panelSay(fmt.Sprintf("%q was asked to stop but is still working after %d seconds, so it was not opened. "+
				"Try again in a moment.", title(s), int(childStopPoll*childStopTries/time.Second)))
			return m, nil
		}
		return m, pollChildStop(s, msg.try+1)
	}
	fresh, err := sessionstore.Get(dir, s.ID, m.held())
	if err != nil {
		m.panelSay("Cannot reopen the session: " + err.Error())
		return m, nil
	}
	m.panelSay("")
	return m.resumeSession(fresh)
}

// pruneOldChats deletes, once per run, the transcripts /retention no longer
// keeps. The session this launch opens is spared even before its agent locks it.
func (m *FlagshipModel) pruneOldChats(c chat.ChatModel, launching string) chat.ChatModel {
	if m.chatsPruned {
		return c
	}
	m.chatsPruned = true
	dir, err := m.storeDir()
	if err != nil {
		return c.WithNotice(fmt.Sprintf("GAIA couldn't find your chat history, so no old chats were deleted: %v", err))
	}
	held := func(lock string) (bool, error) {
		if launching != "" && filepath.Base(lock) == launching+".lock" {
			return true, nil
		}
		return filelock.Held(lock)
	}
	if notice := chat.PruneOldChats(dir, held); notice != "" {
		return c.WithNotice(notice)
	}
	return c
}
