package test

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// scriptedTurn is what the model does with the user message containing when:
// call the tool, then, once its result is back, stream answer.
type scriptedTurn struct {
	when   string
	tool   string
	args   map[string]string
	answer []string
	// hold keeps the stream open after the first piece of answer, until it is
	// closed or the client hangs up.
	hold chan struct{}
	// hungUp is closed when the client drops a held stream.
	hungUp chan struct{}
}

func (s *ownServer) play(script ...*scriptedTurn) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.script = script
}

// chatRequests is every conversation the agent sent, oldest first.
func (s *ownServer) chatRequests() [][]chatMessage {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([][]chatMessage(nil), s.requests...)
}

// turnFor picks the turn the conversation is on: the scripted message asked
// last, and the tool results that came after it.
func turnFor(script []*scriptedTurn, messages []chatMessage) (turn *scriptedTurn, results int) {
	last := -1
	for _, t := range script {
		// Its first mention: an agent may quote a request back in a later note.
		for i, m := range messages {
			if m.Role == "user" && strings.Contains(fmt.Sprint(m.Content), t.when) {
				if i > last {
					turn, last = t, i
				}
				break
			}
		}
	}
	if turn == nil {
		return nil, 0
	}
	for _, m := range messages[last+1:] {
		if m.Role == "tool" {
			results++
		}
	}
	return turn, results
}

func (s *ownServer) playScript(w http.ResponseWriter, r *http.Request, script []*scriptedTurn, model string, stream bool, messages []chatMessage) {
	turn, results := turnFor(script, messages)
	answer, finish := []string{"Nothing is scripted for this."}, "stop"
	var calls []any
	if turn != nil {
		answer = turn.answer
		if turn.tool != "" && results == 0 {
			args, _ := json.Marshal(turn.args)
			calls = []any{map[string]any{"index": 0, "id": "call_" + turn.tool, "type": "function",
				"function": map[string]any{"name": turn.tool, "arguments": string(args)}}}
			answer, finish = nil, "tool_calls"
		}
	}
	usage := map[string]int{"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}
	if !stream {
		json.NewEncoder(w).Encode(map[string]any{"id": "chatcmpl-own", "object": "chat.completion", "model": model,
			"choices": []any{map[string]any{"index": 0, "finish_reason": finish,
				"message": map[string]any{"role": "assistant", "content": strings.Join(answer, ""), "tool_calls": calls}}},
			"usage": usage})
		return
	}
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Connection", "close")
	send := func(delta map[string]any, finish any) {
		chunk, _ := json.Marshal(map[string]any{"id": "chatcmpl-own", "object": "chat.completion.chunk", "model": model,
			"choices": []any{map[string]any{"index": 0, "delta": delta, "finish_reason": finish}}, "usage": usage})
		fmt.Fprintf(w, "data: %s\n\n", chunk)
		w.(http.Flusher).Flush()
	}
	if calls != nil {
		send(map[string]any{"role": "assistant", "tool_calls": calls}, nil)
	}
	for i, piece := range answer {
		send(map[string]any{"role": "assistant", "content": piece}, nil)
		if i > 0 || turn == nil || turn.hold == nil {
			continue
		}
		select {
		case <-turn.hold:
		case <-r.Context().Done():
			if turn.hungUp != nil {
				close(turn.hungUp)
			}
			return
		}
	}
	send(map[string]any{}, finish)
	io.WriteString(w, "data: [DONE]\n\n")
}

// ask sends a message and returns once its turn has ended, with answer on screen.
func (l *liveTUI) ask(message, answer string) {
	l.t.Helper()
	l.say(message)
	l.waitFor(map[string]any{"contains": answer, "state": map[string]any{"streaming": false}})
}

func fileText(t *testing.T, path string) string {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(raw)
}

// An answer is on screen while the model is still writing it, a tool call is a
// step in the transcript, and each message carries the chat so far to the model.
func TestNativeChatStreamsShowsStepsAndRemembers(t *testing.T) {
	server := startOwnServer(t)
	work := t.TempDir()
	if err := os.WriteFile(filepath.Join(work, "notes.txt"), []byte("The launch is on Tuesday.\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	hold := make(chan struct{})
	server.play(
		&scriptedTurn{when: "a poem about rain", hold: hold,
			answer: []string{"Rain taps the window, ", "and the kettle sings."}},
		&scriptedTurn{when: "check my notes", tool: "file_read", args: map[string]string{"path": "notes.txt"},
			answer: []string{"Your notes say Tuesday."}})
	tui := startNativeTUI(t, server, work)

	tui.say("Write a poem about rain")
	tui.waitFor(map[string]any{"contains": "Rain taps the window", "state": map[string]any{"streaming": true}})
	if screen := tui.screen(); strings.Contains(screen, "kettle") {
		t.Fatalf("the model has not written the second half yet:\n%s", screen)
	}
	close(hold)
	tui.waitFor(map[string]any{"contains": "Rain taps the window, and the kettle sings.",
		"state": map[string]any{"streaming": false}})

	tui.ask("Now check my notes", "Your notes say Tuesday.")
	if screen := tui.screen(); !strings.Contains(screen, "● Read notes.txt") || !strings.Contains(screen, "Read 1 line from notes.txt") {
		t.Errorf("the file read is not a step in the transcript:\n%s", screen)
	}

	var sent []string
	requests := server.chatRequests()
	for _, m := range requests[len(requests)-1] {
		sent = append(sent, m.Role+": "+fmt.Sprint(m.Content))
	}
	conversation := strings.Join(sent, "\n")
	at := 0
	for _, want := range []string{"Write a poem about rain", "and the kettle sings.", "Now check my notes", "tool: ", "The launch is on Tuesday."} {
		i := strings.Index(conversation[at:], want)
		if i < 0 {
			t.Fatalf("the last request does not carry %q in its place in the chat:\n%s", want, conversation)
		}
		at += i + len(want)
	}
}

// The permission card decides what reaches the disk: y runs that one call, n
// runs nothing and the turn still ends, and "always" stops the asking.
func TestNativeChatPermissionAnswersDecideWhatIsWritten(t *testing.T) {
	server := startOwnServer(t)
	work := t.TempDir()
	write := func(when, name, content, answer string) *scriptedTurn {
		return &scriptedTurn{when: when, tool: "file_write",
			args: map[string]string{"path": name, "content": content}, answer: []string{answer}}
	}
	server.play(
		write("save the first", "first.txt", "one", "First turn over."),
		write("save the second", "second.txt", "two", "Second turn over."),
		write("save the third", "third.txt", "three", "Third turn over."),
		write("change the third", "third.txt", "three again", "Fourth turn over."))
	tui := startNativeTUI(t, server, work)
	onCard := func(name string) {
		t.Helper()
		tui.waitFor(map[string]any{"contains": "Write this file?"})
		if _, err := os.Stat(filepath.Join(work, name)); err == nil {
			t.Fatalf("%s was written before the card was answered", name)
		}
	}
	ended := func(answer string) {
		t.Helper()
		tui.waitFor(map[string]any{"contains": answer, "state": map[string]any{"streaming": false}})
	}

	tui.say("save the first")
	onCard("first.txt")
	tui.keys("y")
	ended("First turn over.")
	if got := fileText(t, filepath.Join(work, "first.txt")); got != "one" {
		t.Errorf("first.txt holds %q after y", got)
	}

	// y was for one call, so this one asks again.
	tui.say("save the second")
	onCard("second.txt")
	tui.keys("n")
	ended("Second turn over.")
	if _, err := os.Stat(filepath.Join(work, "second.txt")); !os.IsNotExist(err) {
		t.Errorf("second.txt is on disk after n (%v)", err)
	}

	tui.say("save the third")
	onCard("third.txt")
	tui.keys("a", "enter")
	ended("Third turn over.")
	if got := fileText(t, filepath.Join(work, "third.txt")); got != "three" {
		t.Errorf("third.txt holds %q after always", got)
	}

	// No key is pressed, so a card here would leave the turn waiting.
	tui.ask("change the third", "Fourth turn over.")
	if got := fileText(t, filepath.Join(work, "third.txt")); got != "three again" {
		t.Errorf("third.txt holds %q, so the allowed write did not run", got)
	}
}

// Esc on a slow answer ends the turn and the model's work with it, and the
// chat takes the next message.
func TestNativeChatEscStopsASlowAnswerAndTheChatGoesOn(t *testing.T) {
	server := startOwnServer(t)
	slow := &scriptedTurn{when: "a long story", hold: make(chan struct{}), hungUp: make(chan struct{}),
		answer: []string{"Once upon a time ", "they all went home."}}
	server.play(slow, &scriptedTurn{when: "something short", answer: []string{"A short answer."}})
	tui := startNativeTUI(t, server, t.TempDir())

	tui.say("Tell me a long story")
	tui.waitFor(map[string]any{"contains": "Once upon a time", "state": map[string]any{"streaming": true}})
	tui.keys("esc")
	tui.waitFor(map[string]any{"contains": "cancelled", "state": map[string]any{"streaming": false}})
	select {
	case <-slow.hungUp:
	case <-time.After(20 * time.Second):
		t.Fatal("Esc ended the turn on screen, but the model is still being asked for the answer")
	}

	tui.ask("Say something short", "A short answer.")
	if screen := tui.screen(); strings.Contains(screen, "they all went home") {
		t.Errorf("the rest of the cancelled answer reached the screen:\n%s", screen)
	}
}
