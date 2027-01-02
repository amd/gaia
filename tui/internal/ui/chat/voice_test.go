// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"errors"
	"strings"
	"sync"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/voice"
	"github.com/amd/gaia/tui/internal/voice/voicetest"
)

// teaLoop is a small Bubble Tea loop: commands run on goroutines and their
// messages come back through Update, so a test can wait on state instead of
// sleeping.
type teaLoop struct {
	t    *testing.T
	m    ChatModel
	msgs chan tea.Msg
}

func newRuntime(t *testing.T, m ChatModel) *teaLoop {
	return &teaLoop{t: t, m: m, msgs: make(chan tea.Msg, 256)}
}

func (r *teaLoop) run(cmd tea.Cmd) {
	if cmd == nil {
		return
	}
	go func() {
		if msg := cmd(); msg != nil {
			r.msgs <- msg
		}
	}()
}

func (r *teaLoop) send(msg tea.Msg) {
	next, cmd := r.m.Update(msg)
	r.m = next.(ChatModel)
	r.run(cmd)
}

func (r *teaLoop) until(what string, cond func(ChatModel) bool) {
	r.t.Helper()
	deadline := time.After(10 * time.Second)
	for !cond(r.m) {
		select {
		case msg := <-r.msgs:
			if batch, ok := msg.(tea.BatchMsg); ok {
				for _, c := range batch {
					r.run(c)
				}
				continue
			}
			r.send(msg)
		case <-deadline:
			r.t.Fatalf("timed out waiting for %s", what)
		}
	}
}

func vkey(s string) tea.KeyMsg {
	switch s {
	case "esc":
		return tea.KeyMsg{Type: tea.KeyEsc}
	case "ctrl+r":
		return tea.KeyMsg{Type: tea.KeyCtrlR}
	case "enter":
		return tea.KeyMsg{Type: tea.KeyEnter}
	case " ":
		return tea.KeyMsg{Type: tea.KeySpace, Runes: []rune(" ")}
	}
	return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(s)}
}

func useVoiceServer(t *testing.T) *voicetest.Server {
	t.Helper()
	srv := voicetest.New(t)
	prev := voice.Dialer
	voice.Dialer = srv.Dialer()
	t.Cleanup(func() { voice.Dialer = prev })
	return srv
}

func waitFor(t *testing.T, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %s", what)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// ---------------------------------------------------------------- dictation

func TestDictationInsertsTheTranscriptAtTheCursor(t *testing.T) {
	srv := useVoiceServer(t)
	srv.CommitText = "and the second part"
	m, _ := newTestModel(t)
	m.input.SetValue("Note:")
	r := newRuntime(t, m)

	r.send(vkey("ctrl+r"))
	r.until("dictation to be listening", func(m ChatModel) bool { return m.dictation != nil && m.dictation.ready })
	srv.Push(voice.Event{Type: "partial", Text: "first words"})
	r.until("the partial", func(m ChatModel) bool { return m.dictation.partial == "first words" })

	view := ansi.Strip(r.m.View())
	if !strings.Contains(view, "● Listening — Ctrl+R or Esc to stop") || !strings.Contains(view, "first words") {
		t.Fatalf("the composer border doesn't show dictation:\n%s", view)
	}

	// A pause ends a segment, not the dictation.
	srv.Push(voice.Event{Type: "final", Text: "first words"})
	r.until("the segment", func(m ChatModel) bool { return len(m.dictation.heard) == 1 })

	r.send(vkey("ctrl+r"))
	r.until("dictation to end", func(m ChatModel) bool { return m.dictation == nil })
	if got := r.m.input.Value(); got != "Note: first words and the second part" {
		t.Fatalf("composer = %q", got)
	}
	waitFor(t, "the session to stop", func() bool { return srv.Saw("commit") && srv.Saw("stop") })
	if view := ansi.Strip(r.m.View()); strings.Contains(view, "Listening") {
		t.Fatalf("the border still says Listening after stop:\n%s", view)
	}
}

func TestEscStopsDictationWithoutClearingTheComposer(t *testing.T) {
	srv := useVoiceServer(t)
	srv.CommitText = "dictated"
	m, _ := newTestModel(t)
	m.input.SetValue("typed")
	r := newRuntime(t, m)
	r.send(vkey("ctrl+r"))
	r.until("ready", func(m ChatModel) bool { return m.dictation != nil && m.dictation.ready })
	r.send(vkey("esc"))
	r.until("dictation to end", func(m ChatModel) bool { return m.dictation == nil })
	if got := r.m.input.Value(); got != "typed dictated" {
		t.Fatalf("composer = %q", got)
	}
}

func TestDictateCommandTogglesLikeCtrlR(t *testing.T) {
	useVoiceServer(t)
	m, _ := newTestModel(t)
	r := newRuntime(t, m)
	next, cmd := r.m.submit("/dictate")
	r.m = next.(ChatModel)
	r.run(cmd)
	r.until("ready", func(m ChatModel) bool { return m.dictation != nil && m.dictation.ready })
}

func TestDictationMissingModelOffersADownload(t *testing.T) {
	srv := useVoiceServer(t)
	var pulled []string
	prev := voice.DownloadModel
	voice.DownloadModel = func(_ context.Context, model string) error {
		pulled = append(pulled, model)
		return nil
	}
	t.Cleanup(func() { voice.DownloadModel = prev })

	m, _ := newTestModel(t)
	r := newRuntime(t, m)
	r.send(vkey("ctrl+r"))
	r.until("ready", func(m ChatModel) bool { return m.dictation != nil && m.dictation.ready })
	srv.Push(voice.Event{Type: "error", Code: "model_missing", Message: "Voice needs the speech model.", Detail: "Moonshine-Tiny-Streaming"})
	r.until("the offer", func(m ChatModel) bool { return m.dictation != nil && m.dictation.missing != "" })
	if view := ansi.Strip(r.m.View()); !strings.Contains(view, "Ctrl+R downloads it") {
		t.Fatalf("no download offer on the border:\n%s", view)
	}
	r.send(vkey("ctrl+r"))
	r.until("dictation to restart", func(m ChatModel) bool {
		return m.dictation != nil && m.dictation.missing == "" && m.dictation.ready
	})
	if len(pulled) != 1 || pulled[0] != "Moonshine-Tiny-Streaming" {
		t.Fatalf("pulled %v", pulled)
	}
}

// ---------------------------------------------------------------- voice mode

// voiceClient is a flagship that can answer aloud and replies with script.
type voiceClient struct {
	mu      sync.Mutex
	script  []interface{}
	styles  []string
	queries []string
	refuse  error
}

func (c *voiceClient) Send(ctx context.Context, q string) (<-chan interface{}, error) {
	c.mu.Lock()
	c.styles = append(c.styles, client.ReplyStyleFrom(ctx))
	c.queries = append(c.queries, q)
	script := c.script
	c.mu.Unlock()
	ch := make(chan interface{}, len(script))
	for _, e := range script {
		ch <- e
	}
	close(ch)
	return ch, nil
}

// sent is how many queries were sent and the first one with its style.
func (c *voiceClient) sent() (int, string, string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if len(c.queries) == 0 {
		return 0, "", ""
	}
	return len(c.queries), c.queries[0], c.styles[0]
}

func (c *voiceClient) Close() error                                { return nil }
func (c *voiceClient) CheckVoiceReplies(ctx context.Context) error { return c.refuse }

func readyStatus() voice.Status {
	return voice.Status{Ready: true, Speaks: true, Captions: true, StatusUpdates: true,
		TurnTaking: "hands_free", Microphone: voice.Microphone{Available: true, Name: "Desk mic"}}
}

func useStatus(t *testing.T, st voice.Status) {
	prev := voice.FetchStatus
	voice.FetchStatus = func(context.Context) (voice.Status, error) { return st, nil }
	t.Cleanup(func() { voice.FetchStatus = prev })
}

func voiceModel(t *testing.T, c *voiceClient) *teaLoop {
	m := NewChatModel(c, "gaia", "")
	m.width, m.height = 100, 30
	r := newRuntime(t, m)
	next, cmd := r.m.submit("/talk")
	r.m = next.(ChatModel)
	r.run(cmd)
	return r
}

func listening(m ChatModel) bool { return m.voice != nil && m.voice.phase == voiceListening }

func TestVoiceTurnSpeaksTheSummaryAndStatusLines(t *testing.T) {
	srv := useVoiceServer(t)
	useStatus(t, readyStatus())
	answer := "<spoken>You have two meetings today.</spoken>\n\nThe **first** is at 9."
	c := &voiceClient{script: []interface{}{
		event.CanonicalTokenEvent{Type: "token", Delta: "Let me check your calendar."},
		event.CanonicalToolCallEvent{Type: "tool_call", Tool: "calendar", Narration: "Checking your calendar for today"},
		event.CanonicalTokenEvent{Type: "token", Delta: "<spoken>You have two"},
		event.CanonicalTokenEvent{Type: "token", Delta: " meetings today.</spoken>\n\nThe **first** is at 9."},
		event.CanonicalFinalEvent{Type: "final", Answer: answer},
	}}
	r := voiceModel(t, c)
	r.until("listening", listening)
	if word, _, _ := r.m.voiceStateWord(); word != "Listening" {
		t.Fatalf("state = %q", word)
	}

	srv.Push(voice.Event{Type: "final", Text: "what's on today"})
	r.until("the turn to end", func(m ChatModel) bool {
		n, _, _ := c.sent()
		return m.voice != nil && !m.voice.turn && !m.streaming && n == 1
	})
	waitFor(t, "speak_end", func() bool { return srv.Saw("speak_end") })

	if _, q, style := c.sent(); style != client.ReplyStyleVoice || q != "what's on today" {
		t.Fatalf("sent %q with style %q", q, style)
	}
	if got := srv.Spoken(voice.KindSpoken); got != "You have two meetings today." {
		t.Fatalf("spoken = %q (narration before the tool must not be said)", got)
	}
	if got := srv.Spoken(voice.KindStatus); got != "Checking your calendar for today" {
		t.Fatalf("status = %q", got)
	}

	// The chat shows the summary as a lead line, never the tags.
	r.m.voice = nil
	r.m.updateViewport()
	view := ansi.Strip(r.m.View())
	if strings.Contains(view, "<spoken>") || !strings.Contains(view, "You have two meetings today.") {
		t.Fatalf("chat history rendering:\n%s", view)
	}
	var stored string
	for _, msg := range r.m.messages {
		if msg.Role == RoleAssistant {
			stored = msg.Content
		}
	}
	if stored != answer {
		t.Fatalf("the stored answer lost its tags: %q", stored)
	}
}

func TestVoiceTurnWithoutASpokenBlockSaysTheFixedLine(t *testing.T) {
	srv := useVoiceServer(t)
	useStatus(t, readyStatus())
	c := &voiceClient{script: []interface{}{
		event.CanonicalFinalEvent{Type: "final", Answer: "Just text."},
	}}
	r := voiceModel(t, c)
	r.until("listening", listening)
	srv.Push(voice.Event{Type: "final", Text: "hi"})
	r.until("the turn to end", func(m ChatModel) bool {
		n, _, _ := c.sent()
		return n == 1 && !m.voice.turn && !m.streaming
	})
	waitFor(t, "speak_end", func() bool { return srv.Saw("speak_end") })
	if got := srv.Spoken(voice.KindSpoken); got != voice.MissingSpokenLine {
		t.Fatalf("spoken = %q", got)
	}
}

func TestAnyKeyWhileSpeakingInterrupts(t *testing.T) {
	srv := useVoiceServer(t)
	useStatus(t, readyStatus())
	r := voiceModel(t, &voiceClient{})
	r.until("listening", listening)
	srv.Push(voice.Event{Type: "speaking", Kind: "spoken"})
	r.until("speaking", func(m ChatModel) bool { return m.voice.speaking })
	if word, _, _ := r.m.voiceStateWord(); word != "Speaking" {
		t.Fatalf("state = %q", word)
	}
	r.send(vkey("x"))
	if r.m.voice.speaking {
		t.Fatal("still speaking after a key")
	}
	waitFor(t, "interrupt", func() bool { return srv.Saw("interrupt") })
	if r.m.voice == nil {
		t.Fatal("the interrupting key also left voice mode")
	}
}

func TestVoiceKeysPauseCaptionsAndLeave(t *testing.T) {
	srv := useVoiceServer(t)
	useStatus(t, readyStatus())
	r := voiceModel(t, &voiceClient{})
	r.until("listening", listening)

	r.send(vkey("c"))
	if r.m.voice.captions {
		t.Fatal("c did not hide captions")
	}
	r.send(vkey("p"))
	if r.m.voice.phase != voicePaused {
		t.Fatalf("phase = %v after p", r.m.voice.phase)
	}
	if word, _, moving := r.m.voiceStateWord(); word != "Paused" || moving {
		t.Fatalf("paused state = %q (shimmer %t)", word, moving)
	}
	waitFor(t, "the session to close on pause", func() bool { return srv.Saw("stop") })
	r.send(vkey("p"))
	r.until("listening again", listening)
	if r.m.voice.captions {
		t.Fatal("resuming reset the captions toggle")
	}
	r.send(vkey("esc"))
	if r.m.voice != nil {
		t.Fatal("Esc did not leave voice mode")
	}
}

func TestPushToTalkSpaceOpensAndSendsTheUtterance(t *testing.T) {
	srv := useVoiceServer(t)
	st := readyStatus()
	st.TurnTaking = "push_to_talk"
	useStatus(t, st)
	r := voiceModel(t, &voiceClient{})
	r.until("listening", listening)
	if word, _, _ := r.m.voiceStateWord(); !strings.Contains(word, "Space") {
		t.Fatalf("push-to-talk state = %q", word)
	}
	r.send(vkey(" "))
	r.send(vkey(" "))
	waitFor(t, "ptt", func() bool { return srv.Saw("ptt_down") && srv.Saw("ptt_up") })
}

func TestVoiceModeRefusesAnOldAgent(t *testing.T) {
	useVoiceServer(t)
	useStatus(t, readyStatus())
	r := voiceModel(t, &voiceClient{refuse: errors.New("Voice mode needs a newer GAIA agent: the installed 'gaia' agent can't give spoken replies")})
	r.until("the refusal", func(m ChatModel) bool { return m.voice == nil })
	last := r.m.messages[len(r.m.messages)-1]
	if last.Role != RoleError || !strings.Contains(last.Content, "newer GAIA agent") {
		t.Fatalf("last message = %+v", last)
	}
}

func TestTalkOpensVoiceModeOnGaiacpp(t *testing.T) {
	useVoiceServer(t)
	useStatus(t, readyStatus())
	m := gaiacppChat(t)
	m.client = &voiceClient{}
	updated, cmd := m.submit("/talk")
	next := updated.(ChatModel)
	if next.voice == nil || cmd == nil || gateError(next) != "" {
		t.Fatalf("/talk on gaiacpp did not open voice mode: %q", gateError(next))
	}
}

func TestVoiceModeOffersTheMissingModels(t *testing.T) {
	useVoiceServer(t)
	st := readyStatus()
	st.Ready, st.ErrorCode, st.Error = false, "model_missing", "Voice needs speech models: kokoro-v1"
	st.Models = []voice.Model{{ID: "kokoro-v1", Purpose: "tts"}}
	useStatus(t, st)
	var pulled []string
	prev := voice.DownloadModel
	voice.DownloadModel = func(_ context.Context, model string) error {
		pulled = append(pulled, model)
		useStatus(t, readyStatus())
		return nil
	}
	t.Cleanup(func() { voice.DownloadModel = prev })

	r := voiceModel(t, &voiceClient{})
	r.until("the failure", func(m ChatModel) bool { return m.voice != nil && m.voice.phase == voiceFailed })
	if view := ansi.Strip(r.m.View()); !strings.Contains(view, "d download") || !strings.Contains(view, "kokoro-v1") {
		t.Fatalf("no download offer:\n%s", view)
	}
	r.send(vkey("d"))
	r.until("listening after the download", listening)
	if len(pulled) != 1 || pulled[0] != "kokoro-v1" {
		t.Fatalf("pulled %v", pulled)
	}
}

func TestVoiceViewFillsTheWindowExactly(t *testing.T) {
	useVoiceServer(t)
	useStatus(t, readyStatus())
	r := voiceModel(t, &voiceClient{})
	r.until("listening", listening)
	r.m.voice.heard = strings.Repeat("a long caption ", 40)
	for _, size := range [][2]int{{100, 30}, {60, 12}, {40, 8}} {
		r.m.width, r.m.height = size[0], size[1]
		view := r.m.View()
		lines := strings.Split(view, "\n")
		if len(lines) != size[1] {
			t.Errorf("%dx%d: %d rows", size[0], size[1], len(lines))
		}
		for i, line := range lines {
			if w := ansi.StringWidth(line); w > size[0] {
				t.Errorf("%dx%d: row %d is %d wide", size[0], size[1], i, w)
			}
		}
	}
}

func TestShimmerMovesOnlyWhileActive(t *testing.T) {
	a := ansi.Strip(shimmer("Listening", nil, 1, true))
	if a != "Listening" {
		t.Fatalf("shimmer changed the word: %q", a)
	}
	if shimmer("Paused", nil, 1, false) != shimmer("Paused", nil, 5, false) {
		t.Fatal("a still state shimmered")
	}
}

func TestVoiceCaptionKeepsAStatusLineApartFromTheAnswer(t *testing.T) {
	srv := useVoiceServer(t)
	useStatus(t, readyStatus())
	r := voiceModel(t, &voiceClient{})
	r.until("listening", listening)
	caption := func() string { return ansi.Strip(r.m.View()) }
	say := func(kind, text string) {
		srv.Push(voice.Event{Type: "spoken_piece", Kind: kind, Text: text})
		r.until(text, func(m ChatModel) bool { return strings.Contains(ansi.Strip(m.View()), text) })
	}

	say(voice.KindStatus, "Checking your calendar for today")
	say(voice.KindSpoken, "You have two meetings.")
	if strings.Contains(caption(), "Checking your calendar") {
		t.Fatalf("the status line runs into the answer:\n%s", caption())
	}
	say(voice.KindSpoken, "The first is at nine.")
	if !strings.Contains(caption(), "You have two meetings. The first is at nine.") {
		t.Fatalf("spoken pieces must stay together:\n%s", caption())
	}
	say(voice.KindStatus, "Looking in Downloads")
	say(voice.KindStatus, "Reading the file")
	if strings.Contains(caption(), "Downloads Reading") || strings.Contains(caption(), "two meetings") {
		t.Fatalf("a status line is a caption of its own:\n%s", caption())
	}
}

// runVoiceTurn plays one scripted voice turn to its end.
func runVoiceTurn(t *testing.T, script ...interface{}) (*voicetest.Server, ChatModel) {
	t.Helper()
	srv := useVoiceServer(t)
	useStatus(t, readyStatus())
	c := &voiceClient{script: script}
	r := voiceModel(t, c)
	r.until("listening", listening)
	srv.Push(voice.Event{Type: "final", Text: "total the invoices"})
	r.until("the turn to end", func(m ChatModel) bool {
		n, _, _ := c.sent()
		return n == 1 && !m.voice.turn && !m.streaming
	})
	waitFor(t, "speak_end", func() bool { return srv.Saw("speak_end") })
	return srv, r.m
}

func voiceToken(s string) event.CanonicalTokenEvent {
	return event.CanonicalTokenEvent{Type: "token", Delta: s}
}

func TestVoiceTurnSaysAnAnswerWrittenBesideALastCallOnce(t *testing.T) {
	const answer = "<spoken>Found four invoices.</spoken>\n\n| a | b |"
	noted := "Let me check that off. " + answer
	for _, tc := range []struct {
		name          string
		before, after string
		final         string
	}{
		{"the same tokens again", answer, answer, answer},
		{"only the final repeats it", answer, "", answer},
		{"an empty final", answer, "", ""},
		{"a final with no block", answer, "", "All ticked off."},
		{"half said at the call", "<spoken>Found fo", answer, answer},
		{"half said in the closing tag", "<spoken>Found four invoices.</spo", answer, answer},
		{"a note before the block", noted, noted, noted},
	} {
		t.Run(tc.name, func(t *testing.T) {
			script := []interface{}{voiceToken(tc.before), event.CanonicalToolCallEvent{Type: "tool_call", Tool: "calendar"}}
			for _, r := range tc.after {
				script = append(script, voiceToken(string(r)))
			}
			script = append(script, event.CanonicalFinalEvent{Type: "final", Answer: tc.final})
			srv, m := runVoiceTurn(t, script...)
			if got := srv.Spoken(voice.KindSpoken); got != "Found four invoices." {
				t.Fatalf("spoken = %q", got)
			}
			work := 0
			for _, msg := range m.messages {
				for _, item := range msg.Work {
					work++
					if strings.Contains(item.Content, "spoken>") || strings.Contains(item.Content, "</spo") {
						t.Fatalf("work log shows tags: %q", item.Content)
					}
				}
			}
			if work == 0 {
				t.Fatal("no work log to check")
			}
		})
	}
}

func TestVoiceTurnSpeaksADifferentAnswerAfterMoreWork(t *testing.T) {
	const second = "<spoken>Found four more.</spoken> New table."
	script := []interface{}{
		voiceToken("<spoken>Found four invoices.</spoken>"),
		event.CanonicalToolCallEvent{Type: "tool_call", Tool: "calendar"},
	}
	for _, r := range second {
		script = append(script, voiceToken(string(r)))
	}
	script = append(script, event.CanonicalFinalEvent{Type: "final", Answer: second})
	srv, _ := runVoiceTurn(t, script...)
	if got := srv.Spoken(voice.KindSpoken); got != "Found four invoices. Found four more." {
		t.Fatalf("spoken = %q", got)
	}
}

func TestAnswerWithANoteBeforeTheBlockShowsAndCopiesNoTags(t *testing.T) {
	m, _ := newTestModel(t)
	m.width, m.height = 100, 30
	m.messages = []Message{{Role: RoleAssistant, Content: "Let me check. <spoken>Four invoices.</spoken> Table below."}}
	picked, _ := messageCopyText(&m.messages[0])
	for name, text := range map[string]string{
		"shown":      ansi.Strip(m.renderMessage(&m.messages[0])),
		"picked":     picked,
		"last":       m.lastAnswer(),
		"transcript": transcriptMarkdown(m.messages, "GAIA"),
	} {
		if strings.Contains(text, "spoken>") || !strings.Contains(text, "Four invoices.") {
			t.Errorf("%s = %q", name, text)
		}
	}
}
