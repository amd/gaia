// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"errors"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/whatsnew"
)

func stubWhatsNew(t *testing.T, note whatsnew.Note, due bool, err error) {
	t.Helper()
	orig := checkWhatsNew
	t.Cleanup(func() { checkWhatsNew = orig })
	checkWhatsNew = func() (whatsnew.Note, bool, error) { return note, due, err }
}

func whatsNewNotes(c chat.ChatModel) []string {
	var out []string
	for _, m := range c.Messages() {
		if m.Role == chat.RoleStatus && strings.HasPrefix(m.Content, "Updated to ") {
			out = append(out, m.Content)
		}
	}
	return out
}

func TestTheWhatsNewNoteIsAStatusLineInTheChat(t *testing.T) {
	note := whatsnew.Note{Version: "0.28.0", Releases: []whatsnew.Release{
		{Version: "0.28.0", URL: "https://amd-gaia.ai/docs/releases/v0.28.0", New: []string{"A"}},
	}}
	stubWhatsNew(t, note, true, nil)
	got := whatsNewNotes(noteWhatsNew(chat.NewChatModel(nil, "gaia", "")))
	if len(got) != 1 || got[0] != note.Text() {
		t.Fatalf("notes = %q, want one %q", got, note.Text())
	}
}

func TestNoWhatsNewNoteWhenNotDueOrUnknown(t *testing.T) {
	for name, err := range map[string]error{"not due": nil, "unreadable record": errors.New("whats_new.json is broken")} {
		t.Run(name, func(t *testing.T) {
			stubWhatsNew(t, whatsnew.Note{Version: "0.28.0"}, false, err)
			if got := whatsNewNotes(noteWhatsNew(chat.NewChatModel(nil, "gaia", ""))); len(got) != 0 {
				t.Fatalf("notes = %q, want none", got)
			}
		})
	}
}

func TestAWhatsNewNoteWithoutItsListStillNamesTheUpdate(t *testing.T) {
	stubWhatsNew(t, whatsnew.Note{Version: "0.28.0", ListErr: errors.New("no entry")}, true, nil)
	got := whatsNewNotes(noteWhatsNew(chat.NewChatModel(nil, "gaia", "")))
	want := "Updated to v0.28.0\nFull notes: https://amd-gaia.ai/docs/releases/v0.28.0"
	if len(got) != 1 || got[0] != want {
		t.Fatalf("notes = %q, want %q", got, want)
	}
}
