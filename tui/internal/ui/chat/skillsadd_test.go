// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/event"
)

// addingClient is the daemon relay with a daemon that adds skills.
type addingClient struct {
	relaySkillsClient
	preview   client.SkillPreview
	result    client.SkillAddResult
	addErr    error
	previewed []client.SkillSource
	added     []string
}

func (c *addingClient) PreviewSkills(_ context.Context, src client.SkillSource) (client.SkillPreview, error) {
	c.previewed = append(c.previewed, src)
	return c.preview, c.addErr
}

func (c *addingClient) AddSkills(
	_ context.Context, src client.SkillSource, p client.SkillPreview, allowCode, replace bool,
) (client.SkillAddResult, error) {
	call := src.Link + src.Path + "@" + p.Pin
	if allowCode {
		call += "+code"
	}
	if replace {
		call += "+replace"
	}
	c.added = append(c.added, call)
	return c.result, c.addErr
}

func send(t *testing.T, m ChatModel, line string) ChatModel {
	t.Helper()
	updated, cmd := m.submit(line)
	m = updated.(ChatModel)
	if cmd == nil || m.streaming {
		t.Fatalf("%q must be answered by the daemon, not sent as a turn", line)
	}
	next, _ := m.Update(cmd())
	return next.(ChatModel)
}

func last(m ChatModel) Message { return m.messages[len(m.messages)-1] }

func TestSkillsAddShowsFirstThenAddsExactlyThat(t *testing.T) {
	c := &addingClient{preview: client.SkillPreview{Source: "acme/skills", Pin: "p1", Warning: "Only add skills you trust.",
		Skills: []client.SkillPreviewEntry{
			{Name: "tracker", Description: "Tickets.", HasCode: true, Installed: true, Update: true, InstalledVersion: "1.0.0", Version: "2.0.0"},
			{Name: "notes", Installed: true, InstalledFrom: "notes.zip"},
		}}}
	c.result.Added = append(c.result.Added, struct {
		Name    string `json:"name"`
		Updated bool   `json:"updated"`
	}{Name: "tracker"})
	c.result.Failed = map[string]string{"notes": "kept"}
	c.skills = []event.SkillCommand{{Name: "tracker"}}
	m := NewChatModelForFlagship(c, "gaia", "gaia", true)
	m.width, m.height = 100, 30

	m = send(t, m, "/skills add acme/skills confirm")
	shown := last(m).Content
	for _, want := range []string{"Nothing was added yet", "1.0.0 → 2.0.0", "ships code, skipped", "from notes.zip, kept",
		"--replace", "Only add skills you trust.", "/skills add acme/skills confirm"} {
		if !strings.Contains(shown, want) {
			t.Errorf("the preview lacks %q:\n%s", want, shown)
		}
	}
	if len(c.added) != 0 {
		t.Fatalf("a confirm before any preview added %v", c.added)
	}

	m = send(t, m, "/skills add acme/skills --allow-code --replace confirm")
	if len(c.added) != 1 || c.added[0] != "acme/skills@p1+code+replace" {
		t.Fatalf("added %v", c.added)
	}
	if got := last(m).Content; !strings.Contains(got, "Added 1 skill from acme/skills") || !strings.Contains(got, "`notes` — kept") {
		t.Errorf("outcome: %s", got)
	}

	// The preview was used up: another confirm looks again.
	send(t, m, "/skills add acme/skills confirm")
	if len(c.added) != 1 || len(c.previewed) != 2 {
		t.Errorf("a second confirm must preview again: added %v, previewed %v", c.added, c.previewed)
	}
}

func TestSkillsAddSaysWhyItFailed(t *testing.T) {
	c := &addingClient{addErr: errors.New("notes.txt isn't a skill")}
	m := NewChatModelForFlagship(c, "gaia", "gaia", true)
	m.width, m.height = 100, 30
	if m = send(t, m, "/skills add notes.txt"); last(m).Role != RoleError || !strings.Contains(last(m).Content, "isn't a skill") {
		t.Errorf("got %+v", last(m))
	}
	updated, cmd := m.submit("/skills add")
	if got := last(updated.(ChatModel)); cmd != nil || got.Role != RoleError || !strings.Contains(got.Content, "/skills add <link or file>") {
		t.Errorf("an empty add must show the usage, got %+v", got)
	}
}

func TestSkillsAddTellsAFileFromALink(t *testing.T) {
	dir := t.TempDir()
	spaced := filepath.Join(dir, "my skill.zip")
	if err := os.WriteFile(spaced, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	for line, want := range map[string]client.SkillSource{
		"/skills add " + spaced + " confirm":               {Path: spaced},
		`/skills add "` + spaced + `" --allow-code`:        {Path: spaced},
		"/skills add " + filepath.Join(dir, "missing.zip"): {Path: filepath.Join(dir, "missing.zip")},
		"/skills add acme/skills":                          {Link: "acme/skills"},
		"/skills add https://example.com/a.zip":            {Link: "https://example.com/a.zip"},
	} {
		req, ok := parseSkillsAdd(line)
		if !ok || req.source != want {
			t.Errorf("%q read as %+v (%v), want %+v", line, req.source, ok, want)
		}
	}
	if _, ok := parseSkillsAdd("/skills add confirm"); ok {
		req, _ := parseSkillsAdd("/skills add confirm")
		if req.confirmed {
			t.Error("a bare confirm names nothing to add")
		}
	}
}
