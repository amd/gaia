// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"strconv"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
)

// --- discoverability: "/" opens, mid-word doesn't ---------------------------

// Uses gaiaTestModel, not newTestModel: only the flagship agent is offered
// every command (availability.go gates /setup, /model, /provider to it), so
// an empty filter offering all 7 needs a flagship-capable session.
func TestSlashOnAnEmptyComposerOpensThePalette(t *testing.T) {
	m := gaiaTestModel(t)
	m.gpuApplies = true // /gpu is offered only on an integrated-GPU PC
	m = typeInto(t, m, "/")

	if !m.palette.open {
		t.Fatal("\"/\" as the first character of an empty composer must open the palette")
	}
	if got := len(m.paletteFiltered()); got != len(paletteCommands) {
		t.Errorf("an empty filter should offer every command, got %d of %d", got, len(paletteCommands))
	}
}

// A non-flagship agent never runs /model, /setup, or /provider (submit
// refuses all three), so the palette must not offer them either — offering a
// command that can only end in a refusal is worse than not listing it.
// /memory stays offered: this agent's client (nullClient) implements neither
// CapabilityReporter nor MemoryProvider, which availableCommandSet treats as
// "not yet known" rather than "unsupported".
func TestPaletteHidesFlagshipOnlyCommandsForOtherAgents(t *testing.T) {
	m, _ := newTestModel(t)
	m = typeInto(t, m, "/")

	names := paletteNames(m.paletteFiltered())
	for _, hidden := range []string{"/model", "/setup", "/provider"} {
		for _, got := range names {
			if got == hidden {
				t.Errorf("a non-flagship agent must not offer %q, got %v", hidden, names)
			}
		}
	}
	if !containsAll(names, "/memory") {
		t.Errorf("an unresolved capability must still be offered, got %v", names)
	}
}

func TestSlashMidSentenceDoesNotOpenThePalette(t *testing.T) {
	m, _ := newTestModel(t)
	m = typeInto(t, m, "meet me at 5/")

	if m.palette.open {
		t.Error("a \"/\" typed mid-sentence must not hijack the composer into a command palette")
	}
}

// Backspacing the leading "/" away has to close the palette same as never
// having opened it — the user is back to plain text either way.
func TestBackspacingTheSlashAwayClosesThePalette(t *testing.T) {
	m, _ := newTestModel(t)
	// /clear rather than /model: this agent is non-flagship, and /model is
	// now gated away from it (availability.go) — /clear is offered to every
	// agent, and this test only needs SOME open palette to backspace out of.
	m = typeInto(t, m, "/cl")
	if !m.palette.open {
		t.Fatal("test setup: \"/cl\" should have opened the palette")
	}

	m, _ = press(t, m, tea.KeyBackspace)
	m, _ = press(t, m, tea.KeyBackspace)
	m, _ = press(t, m, tea.KeyBackspace)
	if m.input.Value() != "" {
		t.Fatalf("test setup: composer should be empty, got %q", m.input.Value())
	}
	if m.palette.open {
		t.Error("an empty composer must close the palette")
	}
}

// --- filtering ---------------------------------------------------------------

// gaiaTestModel, not newTestModel: /model is flagship-only, so narrowing to
// "/model and /memory" needs a session where /model is actually offered.
func TestPaletteFiltersAsYouType(t *testing.T) {
	m := gaiaTestModel(t)

	m = typeInto(t, m, "/m")
	names := paletteNames(m.paletteFiltered())
	if !containsAll(names, "/mode", "/model", "/memory", "/models") || len(names) != 4 {
		t.Fatalf("\"/m\" should narrow to /mode, /model, /models and /memory, got %v", names)
	}

	m = typeInto(t, m, "o")
	names = paletteNames(m.paletteFiltered())
	if len(names) != 3 || !containsAll(names, "/mode", "/model", "/models") {
		t.Fatalf("\"/mo\" should narrow to just /mode, /model and /models, got %v", names)
	}
}

// An agent that refuses /model must not let the second-level picker open just
// because the user typed the space by hand — filterPaletteCommands's own
// CutPrefix branch has to re-check availability, not just the top-level list.
func TestModelPaletteSecondLevelGatedByAvailability(t *testing.T) {
	blocked := filterPaletteCommands(modelPalettePrefix+"haiku", map[string]bool{})
	if len(blocked) != 0 {
		t.Fatalf("typing %q on an agent that refuses /model must not open the model picker, got %v",
			modelPalettePrefix+"haiku", blocked)
	}

	allowed := filterPaletteCommands(modelPalettePrefix+"haiku", map[string]bool{modelCommandPrefix: true})
	if len(allowed) == 0 {
		t.Fatal("test setup: an agent that supports /model should still get the picker")
	}
}

// A filter that matches nothing closes the palette rather than showing an
// empty box — there is nothing left to suggest.
func TestPaletteClosesWhenNothingMatches(t *testing.T) {
	m, _ := newTestModel(t)
	m = typeInto(t, m, "/zzz")

	if m.palette.open {
		t.Error("a filter with no matches must close the palette")
	}
}

// --- ↑/↓ navigation, with wraparound ------------------------------------------

func TestPaletteUpDownWrapsAtTheEnds(t *testing.T) {
	m, _ := newTestModel(t)
	m = typeInto(t, m, "/")
	n := len(m.paletteFiltered())
	if n < 2 {
		t.Fatalf("test setup: need at least two commands to test wraparound, got %d", n)
	}
	if m.palette.selected != 0 {
		t.Fatalf("test setup: expected selection to start at 0, got %d", m.palette.selected)
	}

	// Up from the top wraps to the last row.
	m, _ = press(t, m, tea.KeyUp)
	if m.palette.selected != n-1 {
		t.Errorf("Up from the top row should wrap to row %d, got %d", n-1, m.palette.selected)
	}

	// Down from there returns to the top.
	m, _ = press(t, m, tea.KeyDown)
	if m.palette.selected != 0 {
		t.Errorf("Down from the last row should wrap to row 0, got %d", m.palette.selected)
	}

	// Down all the way around lands back on 0.
	for i := 0; i < n; i++ {
		m, _ = press(t, m, tea.KeyDown)
	}
	if m.palette.selected != 0 {
		t.Errorf("stepping Down exactly %d times should return to row 0, got %d", n, m.palette.selected)
	}
}

// --- Enter runs the SELECTED command, not the literal text -------------------

// Mirrors TestSetupCommandIsNeverSentAsAQuery (setup_test.go): picking a row
// must dispatch through submit()'s local-command handling, never fall to
// sendQuery — which would post it as a chat bubble and ship it to the agent.
func TestPaletteEnterRunsTheSelectedCommandNotTheTypedText(t *testing.T) {
	m, _ := newTestModel(t)
	m = typeInto(t, m, "/") // every command, in declaration order
	m.messages = []Message{{Role: RoleStatus, Content: "something /clear must remove"}}

	names := paletteNames(m.paletteFiltered())
	if len(names) < 2 || names[0] != "/help" || names[1] != "/clear" {
		t.Fatalf("test setup: expected /help then /clear, got %v", names)
	}

	// Move the selection down to /clear without ever typing more than "/".
	m, _ = press(t, m, tea.KeyDown)
	if m.palette.selected != 1 {
		t.Fatalf("test setup: expected row 1 selected, got %d", m.palette.selected)
	}

	updated, _ := m.Update(tea.KeyMsg{Type: tea.KeyEnter})
	m = updated.(ChatModel)

	if m.palette.open {
		t.Error("Enter must close the palette")
	}
	if m.input.Value() != "" {
		t.Errorf("Enter must clear the composer, got %q", m.input.Value())
	}
	for _, msg := range m.messages {
		if msg.Role == RoleUser {
			t.Errorf("the command must never be posted as a chat message, found: %q", msg.Content)
		}
	}
	// An emptied transcript is proof it ran /clear — the SELECTED row — and
	// not the literally-typed "/", which is not a command at all and would
	// have gone to sendQuery instead.
	if len(m.messages) != 0 {
		t.Errorf("Enter did not run /clear: %+v", m.messages)
	}
}

// A selection made while a turn is running queues exactly like manually
// typing the command and pressing Enter would (see handleKey's own Enter
// case) — it runs once that turn is actually over, not immediately.
func TestPaletteEnterMidTurnQueuesLikeAnyOtherLine(t *testing.T) {
	m, _ := newTestModel(t)
	m.streaming = true
	m = typeInto(t, m, "/c") // matches only /clear

	updated, _ := m.Update(tea.KeyMsg{Type: tea.KeyEnter})
	m = updated.(ChatModel)

	if m.palette.open {
		t.Error("Enter must close the palette even mid-turn")
	}
	if len(m.messages) != 0 {
		t.Error("/clear must not run yet — the turn is still streaming")
	}
	if len(m.queued) != 1 || m.queued[0] != "/clear" {
		t.Fatalf("expected /clear queued behind the running turn, got %v", m.queued)
	}
}

// Copying, reading aloud and the voice picker are local, so picking one from
// the palette mid-turn runs it now, as typing it does.
func TestPaletteRunsLocalCommandsMidTurn(t *testing.T) {
	for _, name := range []string{copyCommand, readAloudCommand, voiceCommand} {
		m, _ := newTestModel(t)
		m.streaming = true
		updated, _ := m.runPaletteRow(name)
		if q := updated.(ChatModel).queued; len(q) != 0 {
			t.Errorf("%s was queued behind the running turn: %v", name, q)
		}
	}
}

// --- Esc closes without quitting or touching the turn -------------------------

func TestPaletteEscClosesWithoutQuittingOrCancelling(t *testing.T) {
	m, _ := newTestModel(t)
	m.streaming = true
	m.cancelFn = func() {} // present, so a real cancel path is reachable if wrongly triggered
	// /clear rather than /model: this test runs on newTestModel's non-flagship
	// agent, and /model is now gated away from it (availability.go) — /clear
	// is what every agent always offers, and this test only needs A command.
	m = typeInto(t, m, "/cl")
	if !m.palette.open {
		t.Fatal("test setup: palette should be open")
	}

	updated, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEsc})
	m = updated.(ChatModel)

	if m.palette.open {
		t.Error("Esc must close the palette")
	}
	// Not "no Cmd at all": the palette closing legitimately releases the
	// mouse it captured for its own clicks (mousecapture.go), and THAT is a
	// Cmd too. What must never happen is a quit or a cancel request — the
	// cancelPending/streaming checks below already cover the latter
	// directly, regardless of what the returned Cmd resolves to.
	if quits(cmd) {
		t.Error("Esc on an open palette must not quit")
	}
	if !m.streaming || m.cancelPending {
		t.Error("Esc on an open palette must not touch a running turn")
	}
	if m.input.Value() != "/cl" {
		t.Errorf("Esc must not clear the composer, got %q", m.input.Value())
	}
}

// --- anti-drift: every command submit() handles is offered here --------------

// submitCommandLiterals parses the real `switch query` inside submit (in this
// same package's model.go), the same way
// components/helpoverlay_test.go's chatModelCommands parses handleKey's
// switch — so this test is checking the commands submit ACTUALLY answers to,
// not a hand-copied list that can silently fall behind it.
func submitCommandLiterals(t *testing.T) []string {
	t.Helper()
	fset := token.NewFileSet()
	// go test's working directory is this package's own directory.
	file, err := parser.ParseFile(fset, "model.go", nil, 0)
	if err != nil {
		t.Fatalf("could not parse model.go: %v", err)
	}
	var fn *ast.FuncDecl
	for _, decl := range file.Decls {
		if f, ok := decl.(*ast.FuncDecl); ok && f.Name.Name == "submit" {
			fn = f
		}
	}
	if fn == nil {
		t.Fatal("chat/model.go no longer has a submit function")
	}

	var cmds []string
	ast.Inspect(fn, func(n ast.Node) bool {
		sw, ok := n.(*ast.SwitchStmt)
		if !ok {
			return true
		}
		id, ok := sw.Tag.(*ast.Ident)
		if !ok || id.Name != "query" {
			return true
		}
		for _, stmt := range sw.Body.List {
			cc, ok := stmt.(*ast.CaseClause)
			if !ok {
				continue
			}
			for _, expr := range cc.List {
				lit, ok := expr.(*ast.BasicLit)
				if !ok || lit.Kind != token.STRING {
					continue
				}
				v, err := strconv.Unquote(lit.Value)
				if err != nil {
					t.Fatalf("could not unquote command literal %s: %v", lit.Value, err)
				}
				cmds = append(cmds, v)
			}
		}
		return false // that's the one switch that matters; don't recurse into it
	})
	if len(cmds) == 0 {
		t.Fatal("found no string cases in submit's command switch — the AST walk broke, not the source")
	}
	return cmds
}

// TestPaletteListsEverySubmitCommand fails the moment submit() grows a
// command paletteCommands does not know about — the anti-drift test the task
// requires in place of deriving the list at runtime (a description belongs
// with each entry, which the switch's case labels don't carry).
func TestPaletteListsEverySubmitCommand(t *testing.T) {
	known := make(map[string]bool, len(paletteCommands))
	for _, c := range paletteCommands {
		known[c.Name] = true
	}

	seen := make(map[string]bool)
	for _, cmd := range submitCommandLiterals(t) {
		if strings.HasPrefix(cmd, "/bypass") {
			// The retired name: answered with a rename notice and deliberately
			// never offered, so it has no palette or help entry.
			continue
		}
		base := cmd
		// A command and its sub-forms are one palette row: "/full-access
		// on|confirm|off|always|never", "/cost help" and "/slack
		// setup|skip|never" are extra case values for a command the palette
		// already offers, not commands of their own. Listing them at the top
		// level would put rows nobody asked for above the command that
		// explains them.
		for _, prefix := range []string{"/full-access", "/workspace", "/cost", "/slack"} {
			if strings.HasPrefix(cmd, prefix) {
				base = prefix
			}
		}
		seen[base] = true
		if !known[base] {
			t.Errorf("submit now handles %q but paletteCommands (palette.go) does not offer %q — add it", cmd, base)
		}
	}
	// /model takes a free-form model-id argument, so submit dispatches it via
	// isModelCommand before the switch above and never appears as a case
	// literal there (see modelcmd.go) — assert it directly, mirroring how
	// TestChatHelpNamesEveryChatBinding checks it against chatHelpText.
	seen["/skills"] = true   // dispatched by isSkillsCommand, like /model
	seen[quitCommand] = true // dispatched by isQuitCommand (commandgate.go)
	seen["/research"] = true // dispatched by isResearchCommand (research.go)
	seen["/model"] = true
	seen["/mode"] = true // dispatched by isModeCommand (runmode.go)
	if !known["/model"] {
		t.Error("paletteCommands does not offer /model")
	}
	// /update takes a version argument and is dispatched the same way
	// (isUpdateCommand, updatecmd.go).
	seen["/update"] = true
	if !known["/update"] {
		t.Error("paletteCommands does not offer /update")
	}
	// /discord and its sub-forms go through handleDiscordCommand (discord.go).
	seen["/discord"] = true
	if !known["/discord"] {
		t.Error("paletteCommands does not offer /discord")
	}
	// /automations and its sub-forms go through handleAutomationsCommand.
	seen["/automations"] = true
	if !known["/automations"] {
		t.Error("paletteCommands does not offer /automations")
	}
	// /read-aloud and /voice take arguments too (readaloud.go), and so do
	// /agent (agentcmd.go) and /retention (retention.go).
	for _, cmd := range []string{"/read-aloud", "/voice", agentCommand, featuresCommand, retentionCommand} {
		seen[cmd] = true
		if !known[cmd] {
			t.Errorf("paletteCommands does not offer %s", cmd)
		}
	}

	// /image takes a model id or size and is dispatched the same way
	// (isImageCommand, imagecmd.go).
	seen["/image"] = true
	if !known["/image"] {
		t.Error("paletteCommands does not offer /image")
	}

	// The other direction: an entry nobody dispatches is a stale row that
	// will mislead exactly the discoverability this feature exists for.
	for name := range known {
		if !seen[name] {
			t.Errorf("paletteCommands offers %q but submit()/isModelCommand does not dispatch it — remove it or fix the dispatch", name)
		}
	}
}

// --- layout: never taller or wider than the window ----------------------------

// Mirrors components/helpoverlay_test.go's TestHelpOverlayNeverOutgrowsTheWindow:
// the palette is composited full-window (see renderCommandPalette), so it
// must return exactly the screen it was handed, or fall back to the
// untouched background when there is truly no room.
func TestPaletteNeverOutgrowsTheWindow(t *testing.T) {
	sizes := []struct{ w, h int }{
		{100, 40},
		{80, 24}, // the size this feature is built for
		{80, 14},
		{80, 10},
		{80, 6},
		{40, 24},
		{20, 12},
		{8, 20},
		{80, 2},
	}
	background := strings.TrimSuffix(strings.Repeat("background\n", 40), "\n")

	for _, s := range sizes {
		out := renderCommandPalette(background, "/", paletteCommands, 0, s.w, s.h)
		if out == background {
			// Too small to draw a box — the documented fallback, same as
			// RenderHelpOverlay's.
			continue
		}
		rows := strings.Split(out, "\n")
		if len(rows) != s.h {
			t.Errorf("%dx%d rendered %d rows, want %d", s.w, s.h, len(rows), s.h)
			continue
		}
		for i, row := range rows {
			if wd := ansi.StringWidth(row); wd != s.w {
				t.Errorf("%dx%d: row %d is %d columns, want %d", s.w, s.h, i, wd, s.w)
				break
			}
		}
	}
}

// A window with no room for the box gets the view it already had.
func TestATinyWindowKeepsTheViewItHasForThePalette(t *testing.T) {
	const background = "the chat view"
	if got := renderCommandPalette(background, "/", paletteCommands, 0, 8, 20); got != background {
		t.Errorf("an 8-column window rendered a palette anyway: %q", got)
	}
	if got := renderCommandPalette(background, "/", paletteCommands, 0, 80, 2); got != background {
		t.Errorf("a 2-row window rendered a palette anyway: %q", got)
	}
}

// --- helpers -------------------------------------------------------------------

func paletteNames(items []paletteCommand) []string {
	names := make([]string, len(items))
	for i, c := range items {
		names[i] = c.Name
	}
	return names
}

func containsAll(haystack []string, want ...string) bool {
	set := make(map[string]bool, len(haystack))
	for _, h := range haystack {
		set[h] = true
	}
	for _, w := range want {
		if !set[w] {
			return false
		}
	}
	return true
}

// With room to spare, every description shows whole and starts in one column.
func TestPaletteShowsDescriptionsWholeAndAligned(t *testing.T) {
	items := filterPaletteCommands("/", nil)
	box, _, ok := buildPaletteBox("/", items, 0, 160, 40)
	if !ok {
		t.Fatal("palette did not render on a 160x40 window")
	}
	plain := ansi.Strip(box)
	col := -1
	for _, c := range items {
		var row string
		for _, line := range strings.Split(plain, "\n") {
			if strings.Contains(line, c.Name+" ") {
				row = line
				break
			}
		}
		at := strings.Index(row, c.Desc)
		if at < 0 {
			t.Errorf("description of %s not shown whole: %q", c.Name, row)
			continue
		}
		at = ansi.StringWidth(row[:at])
		if col >= 0 && at != col {
			t.Errorf("description of %s starts at column %d, others at %d", c.Name, at, col)
		}
		col = at
	}
}

// The borderless palette adds no rows of its own, so the full list renders on
// any window that can hold its lines. A shorter window shows the rows around
// the selection instead, down to paletteMinRows, and draws nothing below that.
func TestPaletteRendersOnEveryWindowTallEnoughForItsLines(t *testing.T) {
	items := filterPaletteCommands("/", nil)
	lines := len(paletteBodyLines("/", items, 0, paletteBoxMaxWidth-4))
	for h := lines; h <= lines+6; h++ {
		box, start, ok := buildPaletteBox("/", items, 0, 100, h)
		if !ok || start != 0 || lipgloss.Height(box) != lines {
			t.Errorf("height %d: drew ok=%v start=%d rows=%d, want the whole %d-line list", h, ok, start, lipgloss.Height(box), lines)
		}
	}
	if box, _, ok := buildPaletteBox("/", items, 0, 100, lines-1); !ok || lipgloss.Height(box) != lines-1 {
		t.Error("a window one row too short should show one item fewer, not nothing")
	}
	if _, _, ok := buildPaletteBox("/", items, 0, 100, paletteBodyPrefixRows+paletteMinRows-1); ok {
		t.Error("a window too short for paletteMinRows rows should draw nothing")
	}
}

// Installed skills join the palette as /<name> rows after the built-ins, with
// a short description, and never shadow a built-in of the same name.
func TestPaletteListsInstalledSkills(t *testing.T) {
	skills := []event.SkillCommand{
		{Name: "pdf", Description: "Make and edit PDF files. Use when the user asks for a PDF report or form."},
		{Name: "help", Description: "A skill named like a built-in."},
	}
	rows := filterSkillCommands("/p", skills, filterPaletteCommands("/p", nil))
	if len(rows) != 1 || rows[0].Name != "/pdf" {
		t.Fatalf("rows for /p = %+v, want just /pdf", rows)
	}
	if rows[0].Desc != "Skill · Make and edit PDF files." {
		t.Errorf("desc = %q, want the first sentence", rows[0].Desc)
	}
	for _, r := range filterSkillCommands("/", skills, filterPaletteCommands("/", nil)) {
		if r.Name == "/help" {
			t.Error("a skill named help must not be listed: /help runs the built-in")
		}
	}
	if rows := filterSkillCommands("/pdf make", skills, nil); rows != nil {
		t.Errorf("a typed request closes the skill rows, got %+v", rows)
	}
}

// A list longer than the window scrolls to keep the selection visible, and a
// click maps to the row actually under the pointer.
func TestPaletteScrollsToTheSelectionAndClicksTheShownRow(t *testing.T) {
	var items []paletteCommand
	for i := 0; i < 40; i++ {
		items = append(items, paletteCommand{Name: fmt.Sprintf("/skill-%02d", i), Desc: "Skill"})
	}
	const width, height = 100, 20
	box, start, ok := buildPaletteBox("/", items, 35, width, height)
	if !ok {
		t.Fatal("a long list on a short window drew nothing")
	}
	shown := lipgloss.Height(box) - paletteBodyPrefixRows
	if start == 0 || 35 < start || 35 >= start+shown {
		t.Fatalf("selection 35 not in shown rows [%d,%d)", start, start+shown)
	}
	if !strings.Contains(ansi.Strip(box), "/skill-35") || strings.Contains(ansi.Strip(box), "/skill-00 ") {
		t.Error("the shown rows are not the ones around the selection")
	}
	top := centerOffset(height, lipgloss.Height(box))
	left := centerOffset(width, lipgloss.Width(box))
	row, inside := paletteHitTest("/", items, 35, width, height, left+3, top+paletteBodyPrefixRows)
	if !inside || row != start {
		t.Errorf("click on the first shown row hit %d (inside=%v), want %d", row, inside, start)
	}
}
