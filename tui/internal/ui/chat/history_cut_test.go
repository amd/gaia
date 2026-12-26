package chat

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
)

const cutNotice = "Older messages are now out of the model's view (6 turns). Ask me to recall them if you need them."

func TestHistoryCutLandsInTheTranscriptOnce(t *testing.T) {
	var cut event.CanonicalStatusEvent
	wire := `{"type":"status","message":"` + cutNotice + `","history_cut":{"turns":6,"tokens":60}}`
	if err := json.Unmarshal([]byte(wire), &cut); err != nil {
		t.Fatal(err)
	}
	if cut.HistoryCut == nil || cut.HistoryCut.Turns != 6 || cut.HistoryCut.Tokens != 60 {
		t.Fatalf("history_cut not decoded: %+v", cut.HistoryCut)
	}

	m, _ := newTestModel(t)
	m.streaming = true
	m = feed(t, m, cut, event.CanonicalStatusEvent{Type: "status", Message: "Scanning inbox"})

	var notices []Message
	for _, msg := range m.messages {
		if msg.Role == RoleStatus && strings.Contains(msg.Content, "out of the model's view") {
			notices = append(notices, msg)
		}
	}
	if len(notices) != 1 || notices[0].Content != cutNotice {
		t.Fatalf("want one transcript notice, got %+v", m.messages)
	}
	for _, a := range m.activity {
		if strings.Contains(a.Content, "out of the model's view") {
			t.Errorf("the notice belongs in the transcript, not the live work log: %+v", a)
		}
	}
	m.updateViewport()
	if view := ansi.Strip(m.viewport.View()); !strings.Contains(view, "out of the model's view") {
		t.Errorf("notice not rendered:\n%s", view)
	}
}

func TestCanonicalWarningStaysInChatAfterProgress(t *testing.T) {
	const warning = "Skill 'broken' was not restored after settings changed."
	wire := `{"type":"status","level":"warning","message":"` + warning + `"}`
	m, _ := newTestModel(t)
	m.streaming = true
	m = feed(t, m, event.ParseCanonicalEvent([]byte(wire)), event.CanonicalStatusEvent{
		Type: "status", Message: "Reading your request",
	})
	m.updateViewport()
	if view := ansi.Strip(m.viewport.View()); !strings.Contains(view, "was not restored") {
		t.Errorf("warning not kept in chat:\n%s", view)
	}
}

// gaiacpp's keyed warning, exactly as its own test pins what it sends.
func TestAKeyedWarningStaysInChatAfterProgress(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "..", "tests", "fixtures", "stdio", "gaia_stdio_wire.json"))
	if err != nil {
		t.Fatal(err)
	}
	var wire struct {
		Samples map[string]json.RawMessage `json:"samples"`
	}
	if err := json.Unmarshal(raw, &wire); err != nil {
		t.Fatal(err)
	}
	m, _ := newTestModel(t)
	m.streaming = true
	m = feed(t, m, event.ParseCanonicalEvent(wire.Samples["keyed_warning"]), event.CanonicalStatusEvent{
		Type: "status", Message: "Reading your request",
	})
	m.updateViewport()
	if view := ansi.Strip(m.viewport.View()); !strings.Contains(view, "could not start") {
		t.Errorf("warning not kept in chat:\n%s", view)
	}
}
