// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package skillpanel

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/client"
)

const skill = "acme-tracker"

// fake is a daemon with one skill. Each queue is answered in order, its last
// entry again and again.
type fake struct {
	files   bool
	skills  []client.AddedSkill
	preview client.SkillPreview
	checks  []client.SkillCheck
	result  client.SkillAddResult
	access  client.SkillAccess
	setups  []client.SkillSetup
	actErr  error
	calls   []string
	tokens  []string
}

func (f *fake) did(format string, args ...any) {
	f.calls = append(f.calls, fmt.Sprintf(format, args...))
}

func (f *fake) SkillFiles(context.Context) (bool, error) { return f.files, nil }
func (f *fake) SetSkillFiles(_ context.Context, on bool) error {
	f.did("files %v", on)
	f.files = on
	return nil
}
func (f *fake) PreviewSkills(_ context.Context, src client.SkillSource) (client.SkillPreview, error) {
	f.did("preview %s", src.Path)
	if !f.files {
		return client.SkillPreview{}, &client.SkillsError{Code: "skill_files_off", Message: "off"}
	}
	return f.preview, nil
}
func (f *fake) AddSkills(_ context.Context, _ client.SkillSource, p client.SkillPreview, code, replace bool) (client.SkillAddResult, error) {
	f.did("add %s code=%v replace=%v", p.Pin, code, replace)
	return f.result, nil
}
func (f *fake) SkillCheck(context.Context, string) (client.SkillCheck, error) {
	f.did("check")
	c := f.checks[0]
	if len(f.checks) > 1 {
		f.checks = f.checks[1:]
	}
	return c, nil
}
func (f *fake) AddedSkills(context.Context) ([]client.AddedSkill, error) { return f.skills, nil }
func (f *fake) RemoveSkill(_ context.Context, name string) error {
	f.did("remove %s", name)
	return nil
}
func (f *fake) SkillAccess(context.Context, string) (client.SkillAccess, error) { return f.access, nil }
func (f *fake) SetSkillLevel(_ context.Context, name, level string, confirmed bool) (client.SkillAccess, error) {
	f.did("level %s %s %v", name, level, confirmed)
	f.access.Level = level
	return f.access, nil
}
func (f *fake) KeepSkillAlwaysRun(context.Context, string, client.SkillAlwaysRun) error { return nil }
func (f *fake) next() client.SkillSetup {
	s := f.setups[0]
	if len(f.setups) > 1 {
		f.setups = f.setups[1:]
	}
	return s
}
func (f *fake) SkillSetup(context.Context, string) (client.SkillSetup, error) { return f.next(), nil }
func (f *fake) ActOnSkillSetup(_ context.Context, _ string, do client.SkillSetupAction) (client.SkillSetup, error) {
	f.did("%s %s%s%s", do.Action, do.Step, do.Approval, do.Path)
	if do.Token != "" {
		f.tokens = append(f.tokens, do.Token)
	}
	if f.actErr != nil {
		return client.SkillSetup{}, f.actErr
	}
	return f.next(), nil
}
func (f *fake) SkillActivity(context.Context, string) ([]client.SkillActivityLine, error) {
	return []client.SkillActivityLine{{At: "2026-01-02T10:11:12Z", Text: "Listed your issues", Outcome: "ran"}}, nil
}

func (f *fake) called(want string) bool {
	for _, c := range f.calls {
		if strings.TrimSpace(c) == want {
			return true
		}
	}
	return false
}

func fast(t *testing.T) {
	t.Helper()
	old := pollEvery
	pollEvery = time.Millisecond
	t.Cleanup(func() { pollEvery = old })
}

// screen checks the page fits 80x24 and keeps its keys, then returns its text.
func screen(t *testing.T, m Model) string {
	t.Helper()
	view := ansi.Strip(m.View())
	rows := strings.Split(view, "\n")
	if len(rows) > m.height {
		t.Errorf("%d rows on a %d-row window:\n%s", len(rows), m.height, view)
	}
	for _, r := range rows {
		if w := ansi.StringWidth(r); w > m.width {
			t.Errorf("a row is %d wide on a %d-column window: %q", w, m.width, r)
		}
	}
	if !strings.Contains(view, "esc") {
		t.Errorf("the way out is off the screen:\n%s", view)
	}
	return strings.Join(strings.Fields(view), " ")
}

func has(t *testing.T, m Model, want ...string) {
	t.Helper()
	got := screen(t, m)
	for _, w := range want {
		if !strings.Contains(got, w) {
			t.Errorf("the screen lacks %q:\n%s", w, ansi.Strip(m.View()))
		}
	}
}

// run lets every command finish, checking each screen on the way, and returns
// what the view told the chat.
func run(t *testing.T, m Model, cmd tea.Cmd) (Model, []tea.Msg) {
	t.Helper()
	var told []tea.Msg
	queue := []tea.Cmd{cmd}
	for steps := 0; len(queue) > 0; steps++ {
		if steps > 200 {
			t.Fatal("the view never stopped asking")
		}
		cmd, queue = queue[0], queue[1:]
		if cmd == nil {
			continue
		}
		switch msg := cmd().(type) {
		case nil:
		case tea.BatchMsg:
			queue = append(queue, msg...)
		default:
			if !Owns(msg) {
				told = append(told, msg)
				continue
			}
			next, more := m.Update(msg)
			m = next.(Model)
			screen(t, m)
			queue = append(queue, more)
		}
	}
	return m, told
}

func press(t *testing.T, m Model, key string) (Model, []tea.Msg) {
	t.Helper()
	msg := tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(key)}
	switch key {
	case "enter":
		msg = tea.KeyMsg{Type: tea.KeyEnter}
	case "esc":
		msg = tea.KeyMsg{Type: tea.KeyEsc}
	case "down":
		msg = tea.KeyMsg{Type: tea.KeyDown}
	case "pgdown":
		msg = tea.KeyMsg{Type: tea.KeyPgDown}
	}
	next, cmd := m.Update(msg)
	return run(t, next.(Model), cmd)
}

func pkg(result, why string, commands ...client.SkillCommandKind) client.SkillPreview {
	return client.SkillPreview{Pin: "p1", Skills: []client.SkillPreviewEntry{{
		Name: skill, Description: "Finds and updates tickets.", HasCode: true, CheckID: "c1",
		Safety: &client.SkillSafety{Result: result, Why: why, Detail: "It sends files to another site.", Commands: commands},
	}}}
}

func addedOne() client.SkillAddResult {
	var r client.SkillAddResult
	r.Added = append(r.Added, struct {
		Name    string `json:"name"`
		Updated bool   `json:"updated"`
	}{Name: skill})
	return r
}

var acmeCommands = []client.SkillCommandKind{
	{Kind: "read", Label: "List your tickets"}, {Kind: "change", Label: "Add a comment"}, {Kind: "irreversible", Label: "Delete a ticket"},
}

func review(t *testing.T, f *fake) Model {
	t.Helper()
	fast(t)
	m, cmd := New(f, 80, 24).OpenReview(`C:\acme.zip`, client.SkillSource{Path: `C:\acme.zip`})
	has(t, m, "Reading C:\\acme.zip")
	m, _ = run(t, m, cmd)
	return m
}

func TestReviewFollowsTheCheckThenAddsAndSetsUp(t *testing.T) {
	passed := pkg("passed", "", acmeCommands...).Skills[0].Safety
	f := &fake{files: true, preview: pkg("review", "running"), result: addedOne(),
		checks: []client.SkillCheck{{}, {Done: true, Safety: *passed}},
		setups: []client.SkillSetup{{Name: skill, Status: "needs_setup", Steps: []client.SkillStep{{ID: "s1", Kind: "token", Text: "Add your token"}}}}}
	f.checks[0].Safety.Why = "running"
	m := review(t, f)
	has(t, m, "Add acme-tracker", "found nothing that looks unsafe", "Can look up", "List your tickets",
		"Can change", "Add a comment", "Delete a ticket (can't be undone)", "enter Add and set up", "starts Read-only")

	m, told := press(t, m, "enter")
	if !f.called("add p1 code=true replace=false") {
		t.Errorf("calls: %q", f.calls)
	}
	if len(told) != 1 || told[0] != (ChangedMsg{}) {
		t.Errorf("the chat was told %v", told)
	}
	has(t, m, "Set up acme-tracker", "Needs setup", "Add your token", "enter enter the token")
}

func TestReviewLeavesAndComesBackWithoutAskingAgain(t *testing.T) {
	f := &fake{files: true, preview: pkg("passed", "")}
	m := review(t, f)
	m, told := press(t, m, "esc")
	if len(told) != 1 || told[0] != (ClosedMsg{}) {
		t.Fatalf("esc told the chat %v", told)
	}
	list, cmd := m.OpenList(nil)
	list, _ = run(t, list, cmd)
	has(t, list, "acme.zip", "Waiting for you")
	m, cmd = m.OpenReview(`C:\acme.zip`, client.SkillSource{Path: `C:\acme.zip`})
	if cmd != nil || len(f.calls) != 1 {
		t.Errorf("the package was read again: %q", f.calls)
	}
	has(t, m, "Add and set up")
}

func TestReviewButtonFollowsTheResult(t *testing.T) {
	blocked := review(t, &fake{files: true, preview: pkg("blocked", "bad")})
	has(t, blocked, "GAIA won't add acme-tracker: It sends files to another site.")
	if strings.Contains(screen(t, blocked), "enter") {
		t.Error("a blocked skill still has an add button")
	}
	f := &fake{files: true, preview: pkg("review", "unsure"), result: client.SkillAddResult{Failed: map[string]string{skill: "The file changed."}}}
	f.preview.Skills[0].Installed, f.preview.Skills[0].InstalledFrom = true, "other.zip"
	m := review(t, f)
	has(t, m, "GAIA isn't sure about acme-tracker", "Replaces the one you have from other.zip", "Replace without its scripts")
	m, _ = press(t, m, "enter")
	if !f.called("add p1 code=false replace=true") {
		t.Errorf("calls: %q", f.calls)
	}
	has(t, m, "wasn't added: The file changed.")
}

func TestFilesOffOffersToTurnItOn(t *testing.T) {
	f := &fake{preview: pkg("passed", "")}
	m := review(t, f)
	has(t, m, "turned off on this PC", "turn it on and go on")
	m, _ = press(t, m, "enter")
	if !f.called("files true") {
		t.Errorf("calls: %q", f.calls)
	}
	has(t, m, "Add and set up")
}

func TestAPageLongerThanTheWindowScrolls(t *testing.T) {
	var many []client.SkillCommandKind
	for i := range 40 {
		many = append(many, client.SkillCommandKind{Kind: "change", Label: fmt.Sprintf("Change number %d", i)})
	}
	f := &fake{files: true, preview: pkg("passed", "", many...), access: client.SkillAccess{Name: skill, Level: client.SkillReadOnly, Commands: many}}
	m := review(t, f)
	has(t, m, "pgdn for more", "Add and set up")
	for range 6 {
		m, _ = press(t, m, "pgdown")
	}
	has(t, m, "Change number 39")

	// Every change must have been on screen before enter allows them.
	m, cmd := m.OpenRaise(skill)
	m, _ = run(t, m, cmd)
	m, _ = press(t, m, "enter")
	if f.called("level acme-tracker read-write true") {
		t.Fatal("allowed with most of the list unseen")
	}
	for range 6 {
		m, _ = press(t, m, "enter")
	}
	if !f.called("level acme-tracker read-write true") {
		t.Error("enter never allowed the changes")
	}
}

func TestListShowsHealthAndLevel(t *testing.T) {
	f := &fake{skills: []client.AddedSkill{{Name: skill, Status: "signed_out", Level: "read-only", Detail: "Sign in again."}}}
	m, cmd := New(f, 80, 24).OpenList([]string{skill, "daily-brief"})
	m, _ = run(t, m, cmd)
	has(t, m, "acme-tracker", "Signed out · Read-only", "Sign in again.", "to run one): daily-brief")
	m, cmd = New(&fake{}, 80, 24).OpenList(nil)
	m, _ = run(t, m, cmd)
	has(t, m, "haven't added any skills", "/skills add")
}

func TestShowLowersAtOnceAndAsksBeforeRaising(t *testing.T) {
	f := &fake{skills: []client.AddedSkill{{Name: skill, Status: "working"}},
		access: client.SkillAccess{Name: skill, Level: client.SkillReadOnly, CodeOn: true, Commands: acmeCommands}}
	m, cmd := New(f, 80, 24).OpenShow(skill)
	m, _ = run(t, m, cmd)
	has(t, m, "Works", "Read-only", "Listed your issues", "2026-01-02 10:11")
	m, _ = press(t, m, "w")
	has(t, m, "Let acme-tracker change things?", "GAIA still asks before each change", "Add a comment")
	if len(f.calls) != 0 {
		t.Fatalf("raised without asking: %q", f.calls)
	}
	m, _ = press(t, m, "enter")
	has(t, m, "Read-write in every chat")
	m, _ = press(t, m, "o")
	if !f.called("level acme-tracker read-write true") || !f.called("level acme-tracker off false") {
		t.Errorf("calls: %q", f.calls)
	}
}

func TestRemoveAsksFirst(t *testing.T) {
	f := &fake{access: client.SkillAccess{Name: skill, Level: client.SkillReadOnly}}
	m, cmd := New(f, 80, 24).OpenRemove(skill)
	m, _ = run(t, m, cmd)
	has(t, m, "Remove acme-tracker?", "deletes acme-tracker", "enter remove it", "esc keep it")
	if _, told := press(t, m, "esc"); len(told) != 1 || len(f.calls) != 0 {
		t.Fatalf("esc: told %v, calls %q", told, f.calls)
	}
	_, told := press(t, m, "enter")
	if !f.called("remove acme-tracker") || len(told) != 2 || told[0] != (ClosedMsg{Say: "acme-tracker was removed."}) || told[1] != (ChangedMsg{}) {
		t.Errorf("told %v, calls %q", told, f.calls)
	}
}

func setupOf(steps ...client.SkillStep) client.SkillSetup {
	return client.SkillSetup{Name: skill, Status: "needs_setup", Steps: steps}
}

func live(s client.SkillStep, phase, code, link string, ask bool) client.SkillStep {
	s.Live = &struct {
		Phase       string `json:"phase"`
		Code        string `json:"code"`
		Link        string `json:"link"`
		Note        string `json:"note"`
		AskWhenDone bool   `json:"ask_when_done"`
	}{Phase: phase, Code: code, Link: link, AskWhenDone: ask}
	return s
}

func state(s client.SkillStep, state string) client.SkillStep {
	s.State, s.Live = state, nil
	return s
}

func openSetup(t *testing.T, f *fake, forCard bool) (Model, []tea.Msg) {
	t.Helper()
	fast(t)
	m, cmd := New(f, 80, 24).OpenSetup(skill, forCard)
	return run(t, m, cmd)
}

func TestInstallShowsTheExactCommandAndSendsItsApproval(t *testing.T) {
	step := client.SkillStep{ID: "s1", Kind: "program", Text: "Install acme-cli", CanRun: true, Approval: "-ok", Commands: []string{"pip install acme-cli==1.2"}}
	f := &fake{setups: []client.SkillSetup{setupOf(step)}}
	m, _ := openSetup(t, f, false)
	if !f.called("look") {
		t.Errorf("setup must first look at what is already there: %q", f.calls)
	}
	has(t, m, "runs exactly this on your PC", "pip install acme-cli==1.2", "enter run this", "s skip")
	f.setups = []client.SkillSetup{setupOf(live(step, "installing", "", "", false)), setupOf(state(step, "done"))}
	m, _ = press(t, m, "enter")
	if !f.called("install s1-ok") {
		t.Errorf("calls: %q", f.calls)
	}
	has(t, m, "✓ Install acme-cli")

	f = &fake{setups: []client.SkillSetup{setupOf(client.SkillStep{ID: "s1", Kind: "program", Program: "acme-cli", Text: "Install acme-cli", Commands: []string{"a | b"}})}}
	m, _ = openSetup(t, f, false)
	has(t, m, "GAIA can't run this for you", "i I installed it")
	if m, _ = press(t, m, "enter"); f.called("install s1") {
		t.Error("ran a command that has no approval")
	}
	m, _ = press(t, m, "p")
	has(t, m, "Where is acme-cli?")
	m, _ = press(t, m, "/opt/acme")
	press(t, m, "enter")
	if !f.called("installed s1/opt/acme") {
		t.Errorf("calls: %q", f.calls)
	}
}

func TestALongInstallIsReadToTheEndFirst(t *testing.T) {
	long := client.SkillStep{ID: "s1", Kind: "program", Text: "Install", CanRun: true, Approval: "-ok"}
	for i := range 30 {
		long.Commands = append(long.Commands, fmt.Sprintf("acme step %d", i))
	}
	f := &fake{setups: []client.SkillSetup{setupOf(long)}}
	m, _ := openSetup(t, f, false)
	m, _ = press(t, m, "enter")
	if f.called("install s1-ok") {
		t.Fatal("approved commands that were never on screen")
	}
	for range 5 {
		m, _ = press(t, m, "enter")
	}
	if !f.called("install s1-ok") {
		t.Error("enter never approved it")
	}
}

func TestSignInShowsTheCodeAndTellsTheWaitingChat(t *testing.T) {
	var opened []string
	old := openLink
	openLink = func(u string) error { opened = append(opened, u); return nil }
	t.Cleanup(func() { openLink = old })

	done := client.SkillStep{ID: "s2", Kind: "sign_in", Text: "Sign in to Acme", State: "done"}
	waiting := live(done, "waiting", "ABCD-1234", "https://login.example.com/device", true)
	f := &fake{setups: []client.SkillSetup{setupOf(done), setupOf(waiting)}}
	fast(t)
	m, cmd := New(f, 80, 24).OpenSetup(skill, true)
	// The sign-in waits on the person, so drive it by hand: read, start, look.
	next, cmd := m.Update(cmd())
	m = next.(Model)
	next, _ = m.Update(cmd())
	m = next.(Model)
	if !f.called("sign_in s2") {
		t.Fatalf("calls: %q", f.calls)
	}
	has(t, m, "Enter this code: ABCD-1234", "https://login.example.com/device", "I'm done", "c stop")
	next, cmd = m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("o")})
	m = next.(Model)
	cmd()
	if len(opened) != 1 || opened[0] != "https://login.example.com/device" {
		t.Errorf("opened %q", opened)
	}
	f.setups = []client.SkillSetup{setupOf(done)}
	_, told := press(t, m, "enter")
	if !f.called("finished s2") || len(told) != 1 || told[0] != (SignedInMsg{Skill: skill}) {
		t.Errorf("told %v, calls %q", told, f.calls)
	}
}

func TestATokenIsMaskedSentOnceAndNeverShown(t *testing.T) {
	const token = "tok-SECRET-93517"
	step := client.SkillStep{ID: "s3", Kind: "token", Text: "Add your Acme token", URL: "https://example.com/tokens"}
	f := &fake{skills: []client.AddedSkill{{Name: skill}}, setups: []client.SkillSetup{setupOf(step)},
		actErr: errors.New("Acme said no to " + token)}
	fast(t)
	m, cmd := New(f, 80, 24).OpenToken("")
	m, _ = run(t, m, cmd)
	has(t, m, "Token for acme-tracker", "https://example.com/tokens", "keychain", "enter save it")
	hidden := func() {
		t.Helper()
		if v := ansi.Strip(m.View()); strings.Contains(v, "SECRET") || strings.Contains(v, "93517") {
			t.Fatalf("the token is on screen:\n%s", v)
		}
	}
	for _, part := range []string{token[:7], token[7:]} {
		m, _ = press(t, m, part)
		hidden()
	}
	has(t, m, "••••")
	m, _ = press(t, m, "enter")
	hidden()
	has(t, m, "Acme said no to …")
	if len(f.tokens) != 1 || f.tokens[0] != token {
		t.Errorf("the daemon got %q", f.tokens)
	}
	if m.input.Value() != "" {
		t.Error("the view kept the token after sending it")
	}
	// Left without sending, it is gone too.
	m, _ = press(t, m, "enter")
	m, _ = press(t, m, token)
	m, _ = press(t, m, "esc")
	hidden()
	if m.input.Value() != "" {
		t.Error("esc kept the token")
	}
}

func TestNoTokenStepWaiting(t *testing.T) {
	m, cmd := New(&fake{}, 80, 24).OpenToken("")
	if _, told := run(t, m, cmd); len(told) != 1 || !strings.Contains(told[0].(ClosedMsg).Failed, "No skill is waiting") {
		t.Errorf("told %v", told)
	}
}

// A skill's own text can't move the cursor or fake a line.
func TestSkillTextIsMadeSafe(t *testing.T) {
	f := &fake{files: true, preview: pkg("passed", "", client.SkillCommandKind{Kind: "read", Label: "\x1b[2Jevil\nline"})}
	if v := review(t, f).View(); strings.Contains(v, "\x1b[2J") || !strings.Contains(ansi.Strip(v), "evil line") {
		t.Errorf("unsafe text reached the screen: %q", v)
	}
}

func TestAnotherViewsAnswersAreIgnored(t *testing.T) {
	m, _ := New(&fake{}, 80, 24).OpenList(nil)
	next, _ := m.Update(listMsg{from: from{m.id + 1}, skills: []client.AddedSkill{{Name: "stray"}}})
	if len(next.(Model).skills) != 0 {
		t.Error("an answer meant for another view was taken")
	}
}
