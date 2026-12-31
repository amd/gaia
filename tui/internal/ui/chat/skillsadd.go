// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
)

// skillAddTimeout covers downloading and checking a large library.
const skillAddTimeout = 5 * time.Minute

const skillsAddUsage = "`/skills` lists the skills this chat can run. `/skills add <link or file>` shows what a " +
	"GitHub link, a zip or a skill folder on this PC holds, then `/skills add <link or file> confirm` adds it. " +
	"Add `--allow-code` to also add skills that ship scripts, and `--replace` to replace a skill of the same name."

// skillsAddRequest is a parsed `/skills add <source> [--allow-code] [--replace] [confirm]`.
type skillsAddRequest struct {
	typed     string
	source    client.SkillSource
	allowCode bool
	replace   bool
	confirmed bool
}

// parseSkillsAdd reads an add line. Options come after the source, which may
// hold spaces: a file dropped on the terminal arrives as its path.
func parseSkillsAdd(line string) (skillsAddRequest, bool) {
	var req skillsAddRequest
	rest, ok := strings.CutPrefix(strings.TrimSpace(line), skillsCommandPrefix+" add ")
	if !ok {
		return req, false
	}
	rest = strings.TrimSpace(rest)
options:
	for {
		cut := strings.LastIndexAny(rest, " \t")
		if cut < 0 {
			break
		}
		switch rest[cut+1:] {
		case "confirm":
			req.confirmed = true
		case "--allow-code":
			req.allowCode = true
		case "--replace":
			req.replace = true
		default:
			break options
		}
		rest = strings.TrimSpace(rest[:cut])
	}
	if rest == "" || strings.HasPrefix(rest, "--") {
		return req, false
	}
	req.typed = rest
	text := rest
	if n := len(text); n > 1 && (text[0] == '"' || text[0] == '\'') && text[n-1] == text[0] {
		text = text[1 : n-1]
	}
	if path, local := localSkillPath(text); local {
		req.source.Path = path
	} else {
		req.source.Link = text
	}
	return req, true
}

// localSkillPath is the full path text names on this PC, if it names one there
// or can only be a path.
func localSkillPath(text string) (string, bool) {
	if strings.Contains(text, "://") {
		return "", false
	}
	path := text
	if path == "~" || strings.HasPrefix(path, "~/") || strings.HasPrefix(path, `~\`) {
		if home, err := os.UserHomeDir(); err == nil {
			path = filepath.Join(home, path[1:])
		}
	}
	full, err := filepath.Abs(path)
	if err != nil {
		return "", false
	}
	if _, err := os.Stat(full); err == nil {
		return full, true
	}
	return full, filepath.IsAbs(path) || strings.HasPrefix(path, ".") || strings.Contains(path, `\`)
}

// skillsAddMsg answers `/skills add` over the daemon relay.
type skillsAddMsg struct {
	req     skillsAddRequest
	preview *client.SkillPreview
	result  *client.SkillAddResult
	err     error
}

// submitSkillsAdd previews a source, or adds it once its preview was shown.
func (m ChatModel) submitSkillsAdd(adder client.SkillAdder, line string, req skillsAddRequest) (tea.Model, tea.Cmd) {
	key := req.source.Link + "\x00" + req.source.Path
	shown, seen := m.skillPreviews[key]
	m.messages = append(m.messages, Message{Role: RoleUser, Content: line})
	if req.confirmed && seen {
		// One preview covers one add; the next add of the same source previews again.
		delete(m.skillPreviews, key)
	}
	m.updateViewport()
	return m, func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), skillAddTimeout)
		defer cancel()
		if req.confirmed && seen {
			result, err := adder.AddSkills(ctx, req.source, shown, req.allowCode, req.replace)
			return skillsAddMsg{req: req, result: &result, err: err}
		}
		preview, err := adder.PreviewSkills(ctx, req.source)
		return skillsAddMsg{req: req, preview: &preview, err: err}
	}
}

// showSkillsAdd writes a preview or an add's outcome into the transcript.
func (m ChatModel) showSkillsAdd(msg skillsAddMsg) (tea.Model, tea.Cmd) {
	if msg.err != nil {
		m.messages = append(m.messages, Message{Role: RoleError, Content: msg.err.Error()})
		m.updateViewport()
		return m, nil
	}
	if msg.preview != nil {
		if m.skillPreviews == nil {
			m.skillPreviews = map[string]client.SkillPreview{}
		}
		m.skillPreviews[msg.req.source.Link+"\x00"+msg.req.source.Path] = *msg.preview
		m.messages = append(m.messages, Message{Role: RoleAssistant, Content: skillPreviewText(msg.req, *msg.preview)})
		m.updateViewport()
		return m, nil
	}
	m.messages = append(m.messages, Message{Role: RoleAssistant, Content: skillAddedText(msg.req, *msg.result)})
	m.updateViewport()
	if len(msg.result.Added) == 0 {
		return m, nil
	}
	return m, m.listSkillsCmd()
}

func skillPreviewText(req skillsAddRequest, p client.SkillPreview) string {
	var b strings.Builder
	if req.confirmed {
		b.WriteString("**Nothing was added yet.** Look at what this holds first, then confirm again.\n\n")
	}
	fmt.Fprintf(&b, "**Skills in %s** (%d):\n", p.Source, len(p.Skills))
	needsReplace, needsCode := false, false
	for _, sk := range p.Skills {
		if sk.Error != "" {
			fmt.Fprintf(&b, "- ✗ `%s` — %s\n", sk.Name, sk.Error)
			continue
		}
		var notes []string
		if sk.HasCode {
			if req.allowCode {
				notes = append(notes, "ships code")
			} else {
				notes = append(notes, "ships code, skipped")
				needsCode = true
			}
		}
		switch {
		case sk.Installed && sk.Update:
			note := "will update"
			if sk.InstalledVersion != "" && sk.Version != "" && sk.InstalledVersion != sk.Version {
				note += " " + sk.InstalledVersion + " → " + sk.Version
			}
			notes = append(notes, note)
		case sk.Installed:
			if req.replace {
				notes = append(notes, "replaces the one from "+sk.InstalledFrom)
			} else {
				notes = append(notes, "you already have one from "+sk.InstalledFrom+", kept")
				needsReplace = true
			}
		}
		if sk.Verdict == "REVIEW" {
			notes = append(notes, "check it first")
		}
		suffix := ""
		if len(notes) > 0 {
			suffix = " (" + strings.Join(notes, ", ") + ")"
		}
		fmt.Fprintf(&b, "- `%s`%s — %s\n", sk.Name, suffix, sk.Description)
		switch {
		case len(sk.Permissions) > 0:
			b.WriteString("  - Can:\n")
			for _, g := range sk.Permissions {
				fmt.Fprintf(&b, "    - %s (`%s`)\n", g.Text, g.Grant)
			}
		case sk.PermissionsUnreadable:
			b.WriteString("  - Can: unknown (its permissions could not be read)\n")
		default:
			b.WriteString("  - Can: nothing beyond GAIA's own tools\n")
		}
		for _, f := range sk.Findings {
			fmt.Fprintf(&b, "  - Found: %s\n", f)
		}
	}
	fmt.Fprintf(&b, "\n⚠️ %s\n", p.Warning)
	if needsCode {
		b.WriteString("\nTo also add the skills that ship code, put `--allow-code` before `confirm`.\n")
	}
	if needsReplace {
		b.WriteString("\nTo replace a skill you already have, put `--replace` before `confirm`.\n")
	}
	options := ""
	if req.allowCode {
		options += " --allow-code"
	}
	if req.replace {
		options += " --replace"
	}
	fmt.Fprintf(&b, "\nTo add them, send `/skills add %s%s confirm`.", req.typed, options)
	return b.String()
}

func skillAddedText(req skillsAddRequest, r client.SkillAddResult) string {
	noun := "skills"
	if len(r.Added) == 1 {
		noun = "skill"
	}
	lines := []string{fmt.Sprintf("Added %d %s from %s.", len(r.Added), noun, req.typed)}
	var names []string
	for _, a := range r.Added {
		names = append(names, "`"+a.Name+"`")
	}
	if len(names) > 0 {
		lines = append(lines, strings.Join(names, ", "))
	}
	if len(r.Failed) > 0 {
		lines = append(lines, fmt.Sprintf("\nNot added (%d):", len(r.Failed)))
		var failed []string
		for name, why := range r.Failed {
			failed = append(failed, fmt.Sprintf("- `%s` — %s", name, why))
		}
		sort.Strings(failed)
		lines = append(lines, failed...)
	}
	return strings.Join(lines, "\n")
}
