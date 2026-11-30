package chat

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/client"
)

// fakeMemoryClient implements client.AgentClient + client.MemoryProvider
// without spawning a subprocess, so submit()/Update() can be driven directly.
type fakeMemoryClient struct {
	dump    client.MemoryDump
	err     error
	fetched int
}

func (f *fakeMemoryClient) Send(context.Context, string) (<-chan interface{}, error) {
	ch := make(chan interface{})
	close(ch)
	return ch, nil
}
func (f *fakeMemoryClient) Close() error { return nil }
func (f *fakeMemoryClient) FetchMemory(context.Context) (client.MemoryDump, error) {
	f.fetched++
	return f.dump, f.err
}

// findMemoryDumpMsg unwraps startMemoryFetch's tea.Batch(spinner.Tick, fetch)
// to find the fetch's own message, ignoring the spinner tick sitting beside it.
func findMemoryDumpMsg(msg tea.Msg) (memoryDumpMsg, bool) {
	if m, ok := msg.(memoryDumpMsg); ok {
		return m, true
	}
	batch, ok := msg.(tea.BatchMsg)
	if !ok {
		return memoryDumpMsg{}, false
	}
	for _, c := range batch {
		if c == nil {
			continue
		}
		if m, ok := findMemoryDumpMsg(c()); ok {
			return m, true
		}
	}
	return memoryDumpMsg{}, false
}

func memConf(v float64) *float64 { return &v }

func sampleMemoryDump() client.MemoryDump {
	return client.MemoryDump{
		Available: true,
		Stats: client.MemoryStats{
			TotalKnowledge: 3,
			ByCategory:     map[string]int{"fact": 2, "preference": 1},
			ByContext:      map[string]int{"global": 3},
			SensitiveCount: 1,
			EntityCount:    1,
			AvgConfidence:  memConf(0.71),
		},
		Contexts: []client.MemoryContext{{Context: "global", Count: 3}},
		Shown:    3,
		Total:    3,
		Items: []client.MemoryItem{
			{ID: "1", Category: "fact", Content: "likes go", Context: "global", Confidence: memConf(0.8)},
			{ID: "2", Category: "fact", Content: "works at AMD", Context: "global", Confidence: memConf(0.6)},
			{
				ID: "3", Category: "preference", Content: "wifi password is hunter2",
				Context: "global", Confidence: memConf(0.9), Sensitive: true,
			},
		},
	}
}

// ---------------------------------------------------------------------------
// /memory is dispatched as a command, never sent to the agent as a literal
// question — the switch in submit() takes it before falling through to
// sendQuery, mirroring how /clear and /full-access are tested.
// ---------------------------------------------------------------------------

func TestSlashMemoryIsDispatchedNotSentAsAQuestion(t *testing.T) {
	fc := &fakeMemoryClient{dump: sampleMemoryDump()}
	m := NewChatModel(fc, "gaia", "")
	m.width, m.height = 80, 24
	m.resize()

	updated, cmd := m.submit("/memory")
	m = updated.(ChatModel)

	if cmd == nil {
		t.Fatal("/memory returned no command — the fetch never runs")
	}
	dumpMsg, ok := findMemoryDumpMsg(cmd())
	if !ok {
		t.Fatalf("/memory did not fetch memory: got %T", cmd())
	}
	if dumpMsg.err != nil {
		t.Fatalf("unexpected fetch error: %v", dumpMsg.err)
	}
	if fc.fetched != 1 {
		t.Errorf("FetchMemory called %d times, want 1", fc.fetched)
	}
	for _, msg := range m.messages {
		if msg.Role == RoleUser && msg.Content == "/memory" {
			t.Error("/memory was appended to the transcript as a user question")
		}
	}
	if !m.memoryLoading {
		t.Error("submitting /memory did not enter the loading state")
	}
}

func TestMemoryDumpResultIsShownNotSentToChat(t *testing.T) {
	m := newTestChat(t)
	m.streaming = false

	m.memoryLoading = true // a dump only ever lands on a fetch in flight
	updated, _ := m.update(memoryDumpMsg{dump: sampleMemoryDump()})
	m = updated.(ChatModel)

	if m.memoryLoading {
		t.Error("memoryLoading stayed true after the dump arrived")
	}
	if m.memoryView == nil {
		t.Fatal("a successful dump did not populate memoryView")
	}
	if len(m.messages) != 0 {
		t.Errorf("the dump was appended to the chat transcript: %+v", m.messages)
	}
}

func TestMemoryFetchFailureIsReportedNotSilent(t *testing.T) {
	m := newTestChat(t)
	m.streaming = false

	m.memoryLoading = true // a dump only ever lands on a fetch in flight
	updated, _ := m.update(memoryDumpMsg{err: errors.New("agent closed the connection")})
	m = updated.(ChatModel)

	if m.memoryView != nil {
		t.Error("a failed fetch still populated memoryView")
	}
	last := m.messages[len(m.messages)-1]
	if last.Role != RoleError || !strings.Contains(last.Content, "agent closed the connection") {
		t.Errorf("failure was not reported: %+v", last)
	}
}

// A too-old sidecar's own error already names the contract floor and the fix
// (gaia hub uninstall/install) -- it must survive verbatim, not get
// flattened into the generic "could not load memory" line above.
func TestMemoryContractTooOldSurfacesItsOwnMessage(t *testing.T) {
	m := newTestChat(t)
	m.streaming = false

	tooOld := &client.ErrMemoryContractTooOld{AgentID: "gaia", Version: "2.10"}
	m.memoryLoading = true // a dump only ever lands on a fetch in flight
	updated, _ := m.update(memoryDumpMsg{err: tooOld})
	m = updated.(ChatModel)

	last := m.messages[len(m.messages)-1]
	if last.Role != RoleError || last.Content != tooOld.Error() {
		t.Errorf("expected the contract error's own message verbatim, got: %+v", last)
	}
	// The type-equality check above passes even if Error() itself went blank —
	// assert the words a user actually needs: the agent it is about, the
	// version it is on, the floor it is below, and where a newer build comes
	// from.
	for _, want := range []string{"gaia", "2.10", "2.13", "gaia hub install gaia"} {
		if !strings.Contains(last.Content, want) {
			t.Errorf("contract-too-old message missing %q: %q", want, last.Content)
		}
	}
	// It must NOT promise that reinstalling fixes it: `gaia hub install` fetches
	// the published artifact, so while the floor is newer than the latest
	// release the same build comes back.
	if strings.Contains(last.Content, "gaia hub uninstall gaia") {
		t.Errorf("message still sends the user round a reinstall loop that changes nothing: %q", last.Content)
	}
}

func TestMemoryUnsupportedClientReportsPlainly(t *testing.T) {
	m := newTestChat(t) // nullClient: no MemoryProvider

	updated, cmd := m.submit("/memory")
	m = updated.(ChatModel)

	if cmd != nil {
		t.Error("an unsupported client should not start a fetch")
	}
	last := m.messages[len(m.messages)-1]
	if last.Role != RoleError || !strings.Contains(last.Content, "/memory") ||
		!strings.Contains(last.Content, "gaia-cli status") {
		t.Errorf("no actionable explanation for an unsupported client: %+v", last)
	}
}

// ---------------------------------------------------------------------------
// /help lists it
// ---------------------------------------------------------------------------

func TestHelpListsMemoryCommand(t *testing.T) {
	// helpoverlay.go's chatHelpText is exercised end to end via the root
	// package's RenderHelpOverlay in its own tests; here we only need proof
	// that /help stays a recognised local command (it must not become a turn).
	m := newTestChat(t)
	m.streaming = false

	_, cmd := m.submit("/help")
	if cmd == nil {
		t.Fatal("/help returned no command")
	}
	if _, ok := cmd().(ToggleHelpMsg); !ok {
		t.Fatalf("/help no longer toggles the help overlay: %T", cmd())
	}
}

// ---------------------------------------------------------------------------
// Rendering stays inside the pane width
// ---------------------------------------------------------------------------

func TestMemoryViewNeverExceedsThePaneWidth(t *testing.T) {
	dump := sampleMemoryDump()
	dump.Items = append(dump.Items, client.MemoryItem{
		ID: "4", Category: "note", Entity: "person:kalin", Context: "work", Confidence: memConf(0.55),
		Content: strings.Repeat("a very long note about the user that keeps going ", 20),
	})

	for _, width := range []int{40, 80, 120} {
		out := ansi.Strip(renderMemoryView(dump, width))
		for i, line := range strings.Split(out, "\n") {
			if w := ansi.StringWidth(line); w > width {
				t.Errorf("width=%d: line %d is %d cols wide: %q", width, i, w, line)
			}
		}
	}
}

func TestMemoryViewReportsUnavailablePlainly(t *testing.T) {
	dump := client.MemoryDump{Available: false, Reason: "Lemonade is not reachable at 127.0.0.1:13305."}

	// Case-insensitive: the panel's band sets its title in caps.
	out := strings.ToLower(ansi.Strip(renderMemoryView(dump, 80)))
	if !strings.Contains(out, "unavailable") {
		t.Errorf("does not say memory is unavailable: %q", out)
	}
	if !strings.Contains(out, "lemonade is not reachable") {
		t.Errorf("dropped the actionable reason: %q", out)
	}
}

func TestMemoryViewGroupsByCategory(t *testing.T) {
	out := ansi.Strip(renderMemoryView(sampleMemoryDump(), 80))
	if !strings.Contains(out, "fact") || !strings.Contains(out, "preference") {
		t.Errorf("categories are not visibly grouped: %q", out)
	}
	if !strings.Contains(out, "hunter2") {
		t.Error("a sensitive item was hidden instead of shown — this view exists to surface it")
	}
}

// ---------------------------------------------------------------------------
// Esc dismisses without quitting (idleesc_test.go pins the same invariant for
// the ordinary idle case — this pins it for the /memory overlay specifically).
// ---------------------------------------------------------------------------

func TestEscDismissesMemoryViewWithoutQuitting(t *testing.T) {
	m := newTestChat(t)
	m.streaming = false
	dump := sampleMemoryDump()
	m.memoryView = &dump

	updated, cmd := m.handleKey(tea.KeyMsg{Type: tea.KeyEsc})
	m = updated.(ChatModel)

	if quits(cmd) {
		t.Fatal("Esc on the memory view quit the app")
	}
	if m.memoryView != nil {
		t.Error("Esc did not dismiss the memory view")
	}
}

func TestEscCancelsAnInFlightMemoryFetch(t *testing.T) {
	m := newTestChat(t)
	m.streaming = false
	m.memoryLoading = true
	cancelled := false
	m.memoryCancelFn = func() { cancelled = true }

	updated, cmd := m.handleKey(tea.KeyMsg{Type: tea.KeyEsc})
	m = updated.(ChatModel)

	if quits(cmd) {
		t.Fatal("Esc while loading memory quit the app")
	}
	if !cancelled {
		t.Error("Esc did not cancel the in-flight fetch")
	}
	if m.memoryLoading {
		t.Error("Esc did not clear the loading state")
	}
}

// A second, ordinary idle Esc (nothing memory-related active) must still not
// quit — regression guard alongside idleesc_test.go for this file's changes
// to handleKey's top.
func TestOrdinaryIdleEscStillDoesNotQuitAfterMemoryChanges(t *testing.T) {
	m := newTestChat(t)
	m.streaming = false

	_, cmd := m.handleKey(tea.KeyMsg{Type: tea.KeyEsc})

	if quits(cmd) {
		t.Fatal("idle Esc quit the app")
	}
}

// Esc cancels the fetch, and its result lands afterwards carrying a
// cancellation error. Reporting that back would answer a question the user
// withdrew — and before the timeout/EOF split it read as "the agent closed the
// connection", blaming the agent for the user's own keypress.
func TestDismissedMemoryFetchReportsNothingWhenItLandsLate(t *testing.T) {
	m := gaiaTestModel(t)
	m.memoryLoading = true
	before := len(m.messages)

	dismissed := m.dismissMemoryView().(ChatModel)
	if dismissed.memoryLoading {
		t.Fatal("test setup: Esc should have cleared memoryLoading")
	}

	late, _ := dismissed.handleMemoryDump(memoryDumpMsg{err: context.Canceled})
	if got := len(late.(ChatModel).messages); got != before {
		t.Errorf("a dismissed fetch posted %d message(s) after Esc: %+v",
			got-before, late.(ChatModel).messages[before:])
	}
}

// A long entry is cut between characters, never inside one.
func TestALongMemoryEntryIsCutOnACharacterBoundary(t *testing.T) {
	// Four characters in seven bytes, so the old byte cut landed inside one.
	word := "ééé "
	item := client.MemoryItem{Content: strings.Repeat(word, memoryContentTruncateAt/4+20)}
	out := ansi.Strip(strings.Join(renderMemoryEntry(item, 100), "\n"))
	if !utf8.ValidString(out) || strings.ContainsRune(out, utf8.RuneError) {
		t.Fatalf("the cut split a character:\n%s", out)
	}
	if got, want := strings.Count(out, "é"), memoryContentTruncateAt/4*3; got != want {
		t.Errorf("kept %d characters, want %d", got, want)
	}
	if !strings.Contains(out, "(+80 more)") {
		t.Errorf("the count of what was cut is wrong:\n%s", out)
	}
}

// gaiacpp stamps memories in UTC ("Z"); the Python agent in local time with an
// offset. Both must render in the PC's zone, not in whatever zone was stamped.
func TestFormatMemoryTimestampRendersLocalTime(t *testing.T) {
	saved := time.Local
	time.Local = time.FixedZone("UTC-7", -7*60*60)
	t.Cleanup(func() { time.Local = saved })

	cases := map[string]string{
		"2026-08-13T21:22:05Z":             "2026-08-13 14:22",
		"2026-08-13T14:22:05.123456-07:00": "2026-08-13 14:22",
		"2026-08-13T23:22:05.5+02:00":      "2026-08-13 14:22",
		"2026-08-14T15:36:00":              "2026-08-14 15:36",
		"":                                 "",
	}
	for in, want := range cases {
		if got := formatMemoryTimestamp(in); got != want {
			t.Errorf("formatMemoryTimestamp(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestMemoryViewPrintsConfidenceTheAgentSent(t *testing.T) {
	out := ansi.Strip(renderMemoryView(sampleMemoryDump(), 88))

	for _, want := range []string{
		"1 entities · avg confidence 0.71",
		"confidence 0.80",
		"confidence 0.60",
		"confidence 0.90 · sensitive",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("view is missing %q:\n%s", want, out)
		}
	}
}

func TestMemoryViewKeepsAReportedZeroConfidence(t *testing.T) {
	dump := sampleMemoryDump()
	dump.Stats.AvgConfidence = memConf(0)
	dump.Items = []client.MemoryItem{{
		ID: "1", Category: "fact", Content: "likes go", Context: "global", Confidence: memConf(0),
	}}

	out := ansi.Strip(renderMemoryView(dump, 88))
	if !strings.Contains(out, "avg confidence 0.00") {
		t.Errorf("a reported average of zero was dropped:\n%s", out)
	}
	if !strings.Contains(out, "  confidence 0.00") {
		t.Errorf("a reported item confidence of zero was dropped:\n%s", out)
	}
}

func TestMemoryViewOmitsConfidenceTheAgentDidNotSend(t *testing.T) {
	dump := sampleMemoryDump()
	dump.Stats.AvgConfidence = nil
	dump.Items = []client.MemoryItem{
		{ID: "1", Category: "fact", Content: "likes go", Context: "global"},
		{
			ID: "2", Category: "fact", Content: "works at AMD", Entity: "org:amd",
			Context: "work", UpdatedAt: "2026-08-14T15:36:00", Sensitive: true,
		},
	}

	out := ansi.Strip(renderMemoryView(dump, 88))
	if strings.Contains(out, "confidence") {
		t.Errorf("view prints a confidence nobody reported:\n%s", out)
	}
	if strings.Contains(out, "0.00") {
		t.Errorf("view prints a made-up 0.00:\n%s", out)
	}
	if !strings.Contains(out, "1 entities") {
		t.Errorf("the entity count went missing with the average:\n%s", out)
	}
	if !strings.Contains(out, "org:amd · work · 2026-08-14 15:36 · sensitive") {
		t.Errorf("the rest of the metadata line changed:\n%s", out)
	}
	for _, line := range strings.Split(out, "\n") {
		if strings.Contains(line, "likes go") {
			continue
		}
		if strings.TrimSpace(line) == "·" || strings.HasSuffix(strings.TrimSpace(line), "·") {
			t.Errorf("a dangling separator was left behind: %q", line)
		}
	}
}
