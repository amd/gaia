// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"os/exec"
	"strings"
	"time"
	"unicode"

	"github.com/amd/gaia/tui/internal/gaiainit"
	tea "github.com/charmbracelet/bubbletea"
)

const dictateCommand = "/dictate"

type dictationRun struct {
	cancel      context.CancelFunc
	stop        chan struct{}
	events      chan tea.Msg
	placeholder string
}

type dictationEvent struct {
	Listening bool
	Text      string
	Error     string
	run       *dictationRun
}

func (m ChatModel) startDictation(path string) (tea.Model, tea.Cmd) {
	if m.streaming || m.dictation != nil {
		return m.errorNote("Finish the current request before dictating."), nil
	}
	m.StopReadAloud()
	ctx, cancel := context.WithTimeout(context.Background(), 110*time.Second)
	run := &dictationRun{cancel: cancel, stop: make(chan struct{}), events: make(chan tea.Msg, 2), placeholder: m.input.Placeholder}
	m.dictation = run
	m.input.Placeholder = "Starting microphone… Esc cancels"
	if path != "" {
		m.input.Placeholder = "Transcribing recording locally… Esc cancels"
	}
	go func() {
		defer close(run.events)
		defer cancel()
		result := run.transcribe(ctx, path)
		result.run = run
		run.events <- result
	}()
	return m, waitReadAloud(run.events)
}

// One worker owns the microphone. Killing it drops unsubmitted audio, even
// if the terminal closes before the user finishes speaking.
func (run *dictationRun) transcribe(ctx context.Context, path string) dictationEvent {
	bin, err := gaiainit.ResolveCLI()
	if err != nil {
		return dictationEvent{Error: "Install GAIA Core to enable dictation."}
	}
	cmd := exec.CommandContext(ctx, bin, "--dictation-worker")
	in, err := cmd.StdinPipe()
	if err != nil {
		return dictationEvent{Error: err.Error()}
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return dictationEvent{Error: err.Error()}
	}
	if err = cmd.Start(); err != nil {
		return dictationEvent{Error: err.Error()}
	}
	defer cmd.Wait()
	defer run.cancel()
	defer in.Close()
	request := map[string]any{"record": true}
	if path != "" {
		request = map[string]any{"wav": strings.Trim(path, "\"")}
	}
	if err = json.NewEncoder(in).Encode(request); err != nil {
		return dictationEvent{Error: "Unable to start dictation."}
	}
	scanner := bufio.NewScanner(out)
	ready := false
	for scanner.Scan() {
		var event dictationEvent
		if json.Unmarshal(scanner.Bytes(), &event) != nil {
			continue
		}
		if event.Listening && !ready && path == "" {
			ready = true
			run.events <- dictationEvent{Listening: true, run: run}
			go func() {
				select {
				case <-ctx.Done():
				case <-run.stop:
					if _, err := in.Write([]byte("s")); err != nil {
						run.cancel()
					}
				}
			}()
		} else if event.Error != "" || event.Text != "" {
			return event
		}
	}
	return dictationEvent{Error: "Dictation failed. Check GAIA Core and the local speech server."}
}

func (m *ChatModel) cancelDictation() {
	if m.dictation != nil {
		m.dictation.cancel()
		m.input.Placeholder = m.dictation.placeholder
		m.dictation = nil
		m.listening = false
	}
}

func (m ChatModel) handleDictation(event dictationEvent) (tea.Model, tea.Cmd) {
	if m.dictation == nil || event.run != m.dictation {
		return m, nil
	}
	if event.Listening {
		m.listening = true
		m.input.Placeholder = "Listening… Enter stops · Esc cancels · 60s limit"
		return m, waitReadAloud(event.run.events)
	}
	m.cancelDictation()
	if event.Error != "" {
		return m.errorNote(event.Error), nil
	}
	text := strings.Join(strings.Fields(event.Text), " ")
	if text == "" || strings.HasPrefix(text, "/") || strings.IndexFunc(text, unicode.IsControl) >= 0 {
		return m.errorNote("Dictate a message in plain text."), nil
	}
	if m.input.Value() != "" {
		return m.errorNote("The draft changed. Dictate again after editing."), nil
	}
	m.restoreToComposer(text)
	if m.input.Value() != text {
		m.input.Reset()
		m.syncComposerHeight()
		return m.errorNote(fmt.Sprintf("Could not fit the full recording in the composer (%d character limit).", m.input.CharLimit)), nil
	}
	return m, nil
}
