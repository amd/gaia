// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/event"
)

const acmeSkill = "acme-tracker"

// skillsClient is a gaiacpp child beside a daemon that keeps one skill. A
// daemon call it does not fake panics on the nil interface.
type skillsClient struct {
	permissionClient
	client.SkillManager
	files     bool
	skills    []client.AddedSkill
	setup     client.SkillSetup
	setupNext []client.SkillSetup
	keepErr   error
	calls     []string
	tokens    []string
	levels    map[string]string
}

func (*skillsClient) Native() bool { return true }

func (c *skillsClient) did(format string, args ...any) {
	c.calls = append(c.calls, strings.TrimSpace(fmt.Sprintf(format, args...)))
}

func (c *skillsClient) SkillFiles(context.Context) (bool, error) { return c.files, nil }
func (c *skillsClient) PreviewSkills(_ context.Context, src client.SkillSource) (client.SkillPreview, error) {
	c.did("preview %s%s", src.Path, src.Link)
	return client.SkillPreview{Pin: "p1", Skills: []client.SkillPreviewEntry{{Name: acmeSkill, HasCode: true,
		Safety: &client.SkillSafety{Result: "passed"}}}}, nil
}
func (c *skillsClient) AddedSkills(context.Context) ([]client.AddedSkill, error) {
	return c.skills, nil
}
func (c *skillsClient) RemoveSkill(_ context.Context, name string) error {
	c.did("remove %s", name)
	return nil
}
func (c *skillsClient) SkillAccess(context.Context, string) (client.SkillAccess, error) {
	return client.SkillAccess{Name: acmeSkill, Level: client.SkillReadOnly, CodeOn: true}, nil
}
func (c *skillsClient) SetSkillLevel(_ context.Context, name, level string, confirmed bool) (client.SkillAccess, error) {
	c.did("level %s %s %v", name, level, confirmed)
	return client.SkillAccess{Name: name, Level: level}, nil
}
func (c *skillsClient) KeepSkillAlwaysRun(_ context.Context, name string, g client.SkillAlwaysRun) error {
	c.did("keep %s %s %s after %d answers", name, g.Action, g.CommandDigest, len(c.decisions))
	return c.keepErr
}
func (c *skillsClient) SkillSetup(context.Context, string) (client.SkillSetup, error) {
	return c.setup, nil
}
func (c *skillsClient) ActOnSkillSetup(_ context.Context, _ string, do client.SkillSetupAction) (client.SkillSetup, error) {
	c.did("%s %s", do.Action, do.Step)
	if do.Token != "" {
		c.tokens = append(c.tokens, do.Token)
		return client.SkillSetup{}, errors.New("Acme refused " + do.Token)
	}
	if len(c.setupNext) > 0 {
		c.setup, c.setupNext = c.setupNext[0], c.setupNext[1:]
	}
	return c.setup, nil
}
func (c *skillsClient) SkillActivity(context.Context, string) ([]client.SkillActivityLine, error) {
	return nil, nil
}
func (c *skillsClient) SetChatSkillLevels(levels map[string]string) error {
	c.levels = levels
	return nil
}

func skillsChat(t *testing.T) (ChatModel, *skillsClient) {
	t.Helper()
	c := &skillsClient{files: true, skills: []client.AddedSkill{{Name: acmeSkill, Status: "working", Level: client.SkillReadOnly}}}
	m := NewChatModelForCatalogAgent(c, setupAgentID, "GAIA")
	m.width, m.height = 80, 24
	m.setupChecking = false
	m.resize()
	return m, c
}

// settle runs a command and all it leads to. A command still waiting after a
// second is a blink or a clock, and is dropped.
func settle(t *testing.T, m ChatModel, cmd tea.Cmd) ChatModel {
	t.Helper()
	queue := []tea.Cmd{cmd}
	for steps := 0; len(queue) > 0 && steps < 60; steps++ {
		cmd, queue = queue[0], queue[1:]
		if cmd == nil {
			continue
		}
		got := make(chan tea.Msg, 1)
		go func() { got <- cmd() }()
		select {
		case msg := <-got:
			if batch, ok := msg.(tea.BatchMsg); ok {
				queue = append(queue, batch...)
				continue
			}
			if msg == nil {
				continue
			}
			next, more := m.Update(msg)
			m = next.(ChatModel)
			queue = append(queue, more)
		case <-time.After(time.Second):
		}
	}
	return m
}

func typeKey(t *testing.T, m ChatModel, msg tea.KeyMsg) ChatModel {
	t.Helper()
	next, cmd := m.Update(msg)
	return settle(t, next.(ChatModel), cmd)
}

func command(t *testing.T, m ChatModel, line string) ChatModel {
	t.Helper()
	next, cmd := m.submit(line)
	return settle(t, next.(ChatModel), cmd)
}

func skillText(s string) string { return strings.Join(strings.Fields(ansi.Strip(s)), " ") }

var enterKey = tea.KeyMsg{Type: tea.KeyEnter}

func TestSkillsCommandsOpenTheirView(t *testing.T) {
	for line, want := range map[string]string{
		"/skills":                                "Works · Read-only",
		`/skills add C:\acme.zip`:                "found nothing that looks unsafe",
		"/skills show acme-tracker":              "remove",
		"/skills setup acme-tracker":             "There is nothing to set up.",
		"/skills access acme-tracker read-write": "Let acme-tracker change things?",
		"/skills remove acme-tracker":            "Remove acme-tracker?",
	} {
		t.Run(line, func(t *testing.T) {
			m, c := skillsChat(t)
			m = command(t, m, line)
			if !m.skillPanelOpen || !strings.Contains(skillText(m.View()), want) {
				t.Fatalf("%q does not show %q:\n%s", line, want, ansi.Strip(m.View()))
			}
			if got := m.ControlSnapshot().Overlay; got != "skills" || m.Idle() {
				t.Errorf("overlay %q, idle %v", got, m.Idle())
			}
			if m.streaming || slices.ContainsFunc(c.calls, func(s string) bool { return !strings.HasPrefix(s, "preview") }) {
				t.Errorf("opening the view did something: %q", c.calls)
			}
			if m = typeKey(t, m, tea.KeyMsg{Type: tea.KeyEsc}); m.skillPanelOpen {
				t.Error("esc does not go back to the chat")
			}
		})
	}
}

func TestSkillsRemoveAndRaiseAfterTheirConfirm(t *testing.T) {
	m, c := skillsChat(t)
	m = typeKey(t, command(t, m, "/skills remove acme-tracker"), enterKey)
	if !slices.Equal(c.calls, []string{"remove acme-tracker"}) || m.skillPanelOpen || last(m).Content != "acme-tracker was removed." {
		t.Errorf("calls %q, last %+v", c.calls, last(m))
	}
	c.calls = nil
	m = typeKey(t, command(t, m, "/skills access acme-tracker read-write"), enterKey)
	if !slices.Equal(c.calls, []string{"level acme-tracker read-write true"}) || !strings.Contains(last(m).Content, "Read-write in every chat") {
		t.Errorf("calls %q, last %+v", c.calls, last(m))
	}
	// Lowering needs no question.
	c.calls = nil
	m = command(t, m, "/skills access acme-tracker off")
	if m.skillPanelOpen || !slices.Equal(c.calls, []string{"level acme-tracker off false"}) || last(m).Content != "acme-tracker is off in every chat." {
		t.Errorf("calls %q, last %+v", c.calls, last(m))
	}
}

func TestSkillsUsageNeverRepeatsTheLine(t *testing.T) {
	for _, line := range []string{"/skills wat hunter2", "/skills access acme-tracker hunter2", "/skills here acme-tracker hunter2", "/skills show"} {
		m, _ := skillsChat(t)
		m = command(t, m, line)
		if got := last(m); got.Role != RoleError || got.Content != skillsUsage {
			t.Errorf("%q answered %+v", line, got)
		}
	}
}

// nowhere fails if the token can be read back out of the chat.
func nowhere(t *testing.T, m ChatModel, token string) {
	t.Helper()
	snap, err := json.Marshal(m.ControlSnapshot())
	if err != nil {
		t.Fatal(err)
	}
	for where, text := range map[string]string{
		"view": ansi.Strip(m.View()), "transcript": fmt.Sprintf("%+v", m.messages), "control snapshot": string(snap),
		"composer": m.input.Value(), "queue": strings.Join(append(m.queued, m.sending...), " "),
	} {
		if strings.Contains(text, token) {
			t.Errorf("the token is in the %s:\n%s", where, text)
		}
	}
}

func TestATokenNeverReachesTheChat(t *testing.T) {
	const token = "tok-SECRET-93517"
	m, c := skillsChat(t)
	c.setup = client.SkillSetup{Name: acmeSkill, Status: "needs_setup",
		Steps: []client.SkillStep{{ID: "s1", Kind: "token", Text: "Add your token"}}}
	m = command(t, m, "/skills secret")
	if !strings.Contains(skillText(m.View()), "Token for acme-tracker") {
		t.Fatalf("no token page:\n%s", ansi.Strip(m.View()))
	}
	m = typeKey(t, m, runeKeyMsg(token))
	nowhere(t, m, token)
	m = typeKey(t, m, enterKey)
	nowhere(t, m, token)
	if !slices.Equal(c.tokens, []string{token}) || !strings.Contains(skillText(m.View()), "Acme refused …") {
		t.Errorf("sent %q:\n%s", c.tokens, ansi.Strip(m.View()))
	}
	m = typeKey(t, m, tea.KeyMsg{Type: tea.KeyEsc})
	nowhere(t, m, token)
	if m.streaming {
		t.Error("a turn was started")
	}
}

// Typed after the command, it is refused at once, even while a turn runs.
func TestATokenTypedInTheComposerIsNotKept(t *testing.T) {
	const token = "tok-SECRET-93517"
	for _, streaming := range []bool{false, true} {
		m, c := skillsChat(t)
		m.streaming = streaming
		m.input.SetValue("/skills secret " + token)
		m = typeKey(t, m, enterKey)
		nowhere(t, m, token)
		if got := last(m); got.Role != RoleError || !strings.Contains(got.Content, "`/skills secret` alone") || len(c.tokens)+len(c.calls) != 0 {
			t.Errorf("streaming %v: %+v, calls %q", streaming, got, c.calls)
		}
	}
}

func TestSkillsHereOnlyLowersAndOnlyWhereTheAgentCan(t *testing.T) {
	m, c := skillsChat(t)
	m.modelID = "m"
	if m = command(t, m, "/skills here acme-tracker off"); c.levels != nil || !strings.Contains(last(m).Content, "can't change a skill for one chat") {
		t.Fatalf("an agent that can't was told %v: %+v", c.levels, last(m))
	}
	m.chatSkillLevels = true
	m = command(t, m, "/skills here acme-tracker off")
	if c.levels[acmeSkill] != client.SkillOff || last(m).Content != "acme-tracker is Off in this chat only, from its next command." {
		t.Errorf("levels %v, last %+v", c.levels, last(m))
	}
	if m = command(t, m, "/skills here acme-tracker read-write"); last(m).Role != RoleError || c.levels[acmeSkill] != client.SkillOff {
		t.Errorf("one chat raised a skill: %v, %+v", c.levels, last(m))
	}
	if m = command(t, m, "/skills here stray off"); last(m).Role != RoleError || len(c.levels) != 1 {
		t.Errorf("an unknown skill was lowered: %v", c.levels)
	}
	if m = command(t, m, "/skills here acme-tracker reset"); len(c.levels) != 0 || !strings.Contains(last(m).Content, "back to Read-only") {
		t.Errorf("reset left %v, last %+v", c.levels, last(m))
	}
}

func TestTheAgentSaysWhetherItTakesChatLevels(t *testing.T) {
	m, _ := skillsChat(t)
	status, ok := event.ParseCanonicalEvent([]byte(`{"type":"status","state":"ready","model_id":"m","message":"ready",
		"capabilities":{"skill_access":{"chat_levels":true}}}`)).(event.CanonicalStatusEvent)
	if !ok {
		t.Fatal("not a status event")
	}
	if m = feed(t, m, status); !m.chatSkillLevels {
		t.Error("the capability was not read")
	}
}

// -- prompts during a turn -----------------------------------------------------

func skillAsk() event.CanonicalNeedsConfirmationEvent {
	return event.CanonicalNeedsConfirmationEvent{Type: "needs_confirmation", RunID: "run-1", Action: "bash_execute",
		Summary: "python acme.py comment T-1", ConfirmID: "cid-1", AlwaysScope: "bash_execute:x", AlwaysLabel: "Run `python acme.py`",
		ChangesScope: "all changes from acme-tracker", InWords: &event.InWords{Text: "Adds a comment to T-1", By: "review"},
		Skill: &event.SkillCard{Name: acmeSkill, Kind: "change", Sentence: "Adds a comment to T-1", Action: "comment",
			CommandDigest: "d1", AlwaysLabel: "Add a comment"}}
}

func TestEveryChatIsKeptBeforeTheCommandRuns(t *testing.T) {
	for _, keepErr := range []error{nil, errors.New("The daemon is stopping.")} {
		m, c := skillsChat(t)
		c.keepErr = keepErr
		m.streaming = true
		m = feed(t, m, skillAsk())
		if view := skillText(m.View()); !strings.Contains(view, "Adds a comment to T-1") || !strings.Contains(view, "in every chat") {
			t.Fatalf("the prompt:\n%s", ansi.Strip(m.View()))
		}
		rows := strings.Split(ansi.Strip(m.View()), "\n")
		if len(rows) > 24 || slices.ContainsFunc(rows, func(r string) bool { return ansi.StringWidth(r) > 80 }) {
			t.Errorf("the prompt does not fit 80x24:\n%s", strings.Join(rows, "\n"))
		}
		m = typeKey(t, typeKey(t, m, runeKeyMsg("e")), enterKey)
		if !slices.Equal(c.calls, []string{"keep acme-tracker comment d1 after 0 answers"}) ||
			!slices.Equal(c.decisions, []client.PermissionDecision{client.PermissionAllow}) {
			t.Errorf("calls %q, decisions %v", c.calls, c.decisions)
		}
		said := strings.Contains(fmt.Sprintf("%+v", m.messages), "couldn't be kept for every chat: The daemon is stopping.")
		if said != (keepErr != nil) {
			t.Errorf("keep error %v, said %v", keepErr, said)
		}
	}
}

func TestEveryChatIsNotOfferedForAnExactGrant(t *testing.T) {
	m, _ := skillsChat(t)
	m.streaming = true
	ask := skillAsk()
	ask.AlwaysExact = true
	if m = feed(t, m, ask); m.confirmation.OffersEveryChat() {
		t.Error("an answer for one exact call was offered for every chat")
	}
}

func TestOnlyAPersonCanAnswerMeansNothingLasts(t *testing.T) {
	m, _ := skillsChat(t)
	m.streaming = true
	ask := skillAsk()
	ask.NeedsPerson = true
	m = feed(t, m, ask)
	for _, key := range []string{"a", "c", "e"} {
		if m.confirmation.OffersGrant(key) {
			t.Errorf("%s is offered on a call only a person may approve", key)
		}
	}
}

func TestAllChangesIsItsOwnDecision(t *testing.T) {
	m, c := skillsChat(t)
	m.streaming = true
	m = feed(t, m, skillAsk())
	typeKey(t, typeKey(t, m, runeKeyMsg("c")), enterKey)
	if !slices.Equal(c.decisions, []client.PermissionDecision{client.PermissionAlwaysChanges}) || len(c.calls) != 0 {
		t.Errorf("decisions %v, calls %q", c.decisions, c.calls)
	}
}

func TestSentencesOpeningWithTheNewLettersAreText(t *testing.T) {
	for _, sentence := range []string{"every one of them", "stop that", "can you wait"} {
		m, c := skillsChat(t)
		m.streaming = true
		m = typeAndSettle(t, feed(t, m, skillAsk()), sentence)
		promptStillWaiting(t, m)
		if m.input.Value() != sentence || len(c.decisions) != 0 {
			t.Errorf("%q: composer %q, decisions %v", sentence, m.input.Value(), c.decisions)
		}
	}
}

func TestTheSignInCardAnswersItselfOnceSignedIn(t *testing.T) {
	m, c := skillsChat(t)
	step := client.SkillStep{ID: "s2", Kind: "sign_in", Text: "Sign in to Acme"}
	done := step
	done.State = "done"
	c.setup = client.SkillSetup{Name: acmeSkill, Status: "signed_out", Steps: []client.SkillStep{step}}
	m.streaming = true
	m = feed(t, m, event.CanonicalNeedsConfirmationEvent{Type: "needs_confirmation", RunID: "run-1", Action: "skill_sign_in",
		Summary: "Sign in", ConfirmID: "cid-2", Skill: &event.SkillCard{Name: acmeSkill, SignIn: true}})
	c.setupNext = []client.SkillSetup{{Name: acmeSkill, Status: "working", Steps: []client.SkillStep{done}}}
	m = typeKey(t, m, runeKeyMsg("y"))
	if !slices.Equal(c.calls, []string{"sign_in s2"}) || !slices.Equal(c.decisions, []client.PermissionDecision{client.PermissionAllow}) {
		t.Errorf("calls %q, decisions %v", c.calls, c.decisions)
	}
	if m.skillPanelOpen || !m.streaming {
		t.Errorf("panel open %v, turn running %v", m.skillPanelOpen, m.streaming)
	}
}

func TestASkippedStepIsSaidOnceInOneSentence(t *testing.T) {
	m, _ := skillsChat(t)
	m.streaming = true
	skipped := event.CanonicalToolResultEvent{Type: "tool_result", Tool: "bash_execute", Skill: &event.SkillCard{Name: acmeSkill,
		Sentence: "Adds a comment", Outcome: "not_done", Why: "acme-tracker is Read-only, so this was not done. Tell the user, and do not retry."}}
	m = feed(t, m, skipped, skipped)
	const want = "acme-tracker is Read-only, so this was not done. To allow changes: /skills access acme-tracker read-write"
	said := 0
	for _, msg := range m.messages {
		if msg.Content == want {
			said++
		}
		if strings.Contains(msg.Content, "do not retry") {
			t.Errorf("the model's instructions are on screen: %q", msg.Content)
		}
	}
	if said != 1 {
		t.Errorf("said %d times: %+v", said, m.messages)
	}
}

// -- the first screen and the palette ------------------------------------------

func TestTheOrganizationHintNeedsFilesOnAndNoSkills(t *testing.T) {
	added := []client.AddedSkill{{Name: acmeSkill}}
	for _, tc := range []struct {
		files  bool
		skills []client.AddedSkill
		want   bool
	}{{true, nil, true}, {false, nil, false}, {true, added, false}} {
		m, c := skillsChat(t)
		c.files, c.skills = tc.files, tc.skills
		m = settle(t, m, m.skillHintCmd())
		if got := strings.Contains(skillText(m.renderWelcome()), "Have a skill from your organization?"); got != tc.want {
			t.Errorf("files %v, %d skills: hint shown %v", tc.files, len(tc.skills), got)
		}
		for _, row := range strings.Split(ansi.Strip(m.renderWelcome()), "\n") {
			if strings.Contains(row, "organization") && ansi.StringWidth(row) > 80 {
				t.Errorf("the hint is wider than the window: %q", row)
			}
		}
	}
}

func TestSkillsPaletteHasASecondLevel(t *testing.T) {
	m, _ := skillsChat(t)
	m.input.SetValue("/skills ")
	var names []string
	for _, c := range m.paletteFiltered() {
		names = append(names, strings.TrimSpace(strings.TrimPrefix(c.Name, "/skills")))
	}
	if want := []string{"", "add", "show", "setup", "access", "here", "remove", "secret"}; !slices.Equal(names, want) {
		t.Errorf("rows %q, want %q", names, want)
	}
	m.input.SetValue("/skills se")
	if got := m.paletteFiltered(); len(got) != 2 {
		t.Errorf("/skills se offers %+v", got)
	}
	next, _ := m.runPaletteRow("/skills show ")
	if got := next.(ChatModel); got.input.Value() != "/skills show " || got.skillPanelOpen {
		t.Errorf("a row that needs a name must go on in the composer, got %q", got.input.Value())
	}
}

func TestSkillsOnTheNativeAgentWithAndWithoutTheDaemon(t *testing.T) {
	with, _ := skillsChat(t)
	if with = command(t, with, "/skills"); !with.skillPanelOpen {
		t.Error("/skills does not open the view with a daemon to answer it")
	}
	if view := skillText(with.View()); !strings.Contains(view, "hasn't reported its other skills yet") {
		t.Errorf("an unreported catalog looks empty:\n%s", view)
	}
	without := gaiacppChat(t)
	without.skillCommands = []event.SkillCommand{{Name: "sdk-note"}}
	if without = command(t, without, "/skills"); without.skillPanelOpen || !strings.Contains(last(without).Content, "sdk-note") {
		t.Errorf("without a daemon /skills must list what the agent reported: %+v", last(without))
	}
}

// A link on gaiacpp is reviewed by the native flow, a file by the skills view.
func TestALinkOnTheNativeAgentTakesTheNativeReview(t *testing.T) {
	m, c := skillsChat(t)
	next, cmd := m.submit("/skills add acme/project --replace")
	if m = next.(ChatModel); cmd == nil || m.skillPending == nil || m.skillPanelOpen || len(c.calls) != 0 {
		t.Errorf("pending %v, panel open %v, calls %q", m.skillPending, m.skillPanelOpen, c.calls)
	}
}

func TestResizeReachesTheSkillsView(t *testing.T) {
	m, _ := skillsChat(t)
	m = command(t, m, "/skills")
	next, _ := m.Update(tea.WindowSizeMsg{Width: 60, Height: 18})
	m = next.(ChatModel)
	rows := strings.Split(ansi.Strip(m.View()), "\n")
	for _, r := range rows {
		if ansi.StringWidth(r) > 60 {
			t.Errorf("too wide after a resize: %q", r)
		}
	}
	if len(rows) > 18 || m.width != 60 {
		t.Errorf("%d rows, chat width %d", len(rows), m.width)
	}
}
