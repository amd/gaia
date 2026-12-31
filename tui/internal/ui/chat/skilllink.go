// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"encoding/json"
	"fmt"
	"os/exec"
	"sort"
	"strings"
	"time"

	"github.com/amd/gaia/tui/internal/gaiainit"
	tea "github.com/charmbracelet/bubbletea"
)

const skillLinkUsage = "Use /skills add <link> [--allow-code] [--replace] to review a skill or library before installing it."

type skillLinkReview struct {
	link    string
	code    bool
	replace bool
	pin     string
}

type skillLinkRequest struct{ skillLinkReview }
type skillLinkMsg struct {
	request   *skillLinkRequest
	text, pin string
	err       error
}

func (m ChatModel) submitSkillLink(line string) (tea.Model, tea.Cmd) {
	fail := func(detail string) (tea.Model, tea.Cmd) {
		m.messages = append(m.messages, Message{Role: RoleError, Content: detail})
		m.updateViewport()
		return m, nil
	}
	if m.skillPending != nil {
		return fail("A skill request is still running.")
	}
	fields := strings.Fields(line)
	confirm := fields[len(fields)-1] == "confirm"
	if confirm {
		fields = fields[:len(fields)-1]
	}
	code, replace := false, false
options:
	for {
		switch fields[len(fields)-1] {
		case "--allow-code":
			code = true
		case "--replace":
			replace = true
		default:
			break options
		}
		fields = fields[:len(fields)-1]
	}
	if len(fields) != 3 || strings.HasPrefix(fields[2], "-") {
		return fail(skillLinkUsage)
	}
	req := &skillLinkRequest{skillLinkReview{link: fields[2], code: code, replace: replace}}
	if confirm {
		if m.skillReview == nil || req.link != m.skillReview.link || code != m.skillReview.code || replace != m.skillReview.replace {
			return fail("Review this exact link and settings before confirming. " + skillLinkUsage)
		}
		req.pin = m.skillReview.pin
	}
	m.skillReview = nil
	m.skillPending = req
	m.messages = append(m.messages, Message{Role: RoleUser, Content: line})
	m.updateViewport()
	return m, func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
		defer cancel()
		return req.run(ctx)
	}
}

func (r *skillLinkRequest) args() []string {
	args := []string{"skill", "add", r.link, "--json"}
	if r.pin == "" {
		return append(args, "--list")
	}
	if r.code {
		args = append(args, "--allow-code")
	}
	if r.replace {
		args = append(args, "--force")
	}
	return append(args, "--yes", "--pin="+r.pin)
}

func (r *skillLinkRequest) run(ctx context.Context) skillLinkMsg {
	msg := skillLinkMsg{request: r}
	bin, err := gaiainit.Binary()
	if err != nil {
		msg.err = err
		return msg
	}
	cmd := exec.CommandContext(ctx, bin, r.args()...)
	cmd.WaitDelay = 2 * time.Second
	data, err := cmd.Output()
	if err != nil {
		if ctx.Err() != nil {
			msg.err = ctx.Err()
			return msg
		}
		exit, ok := err.(*exec.ExitError)
		if !ok || r.pin == "" || len(data) == 0 {
			msg.err = err
			if ok && len(exit.Stderr) > 0 {
				msg.err = fmt.Errorf("%w: %s", err, exit.Stderr)
			}
			return msg
		}
	}
	msg.text, msg.pin, msg.err = r.render(data)
	return msg
}

func (r *skillLinkRequest) render(data []byte) (string, string, error) {
	var out strings.Builder
	if r.pin != "" {
		var result struct {
			Added  []struct{ Name string }
			Failed map[string]string
		}
		if err := json.Unmarshal(data, &result); err != nil {
			return "", "", err
		}
		if len(result.Added)+len(result.Failed) == 0 {
			return "", "", fmt.Errorf("the installer reported no skills")
		}
		for _, a := range result.Added {
			fmt.Fprintf(&out, "Added %s\n", a.Name)
		}
		var names []string
		for n := range result.Failed {
			names = append(names, n)
		}
		sort.Strings(names)
		for _, n := range names {
			fmt.Fprintf(&out, "Could not add %s: %s\n", n, result.Failed[n])
		}
		if len(result.Added) > 0 {
			out.WriteString("Restart this chat to refresh the skill list.")
		}
		return out.String(), "", nil
	}
	var review struct {
		Pin, Warning, Source string
		Skills               []struct {
			Name, Description, Error string
			HasCode                  bool `json:"has_code"`
			Installed, Update        bool
			Findings                 []string
			Permissions              []struct{ Text, Grant string }
			Unreadable               bool `json:"permissions_unreadable"`
		}
	}
	if err := json.Unmarshal(data, &review); err != nil {
		return "", "", err
	}
	if review.Pin == "" || review.Warning == "" || len(review.Skills) == 0 {
		return "", "", fmt.Errorf("the skill preview is incomplete; nothing was installed")
	}
	fmt.Fprintf(&out, "Reviewing %s\n", review.Source)
	for _, s := range review.Skills {
		fmt.Fprintf(&out, "\n• %s  %s\n", s.Name, s.Description)
		if s.Error != "" {
			fmt.Fprintln(&out, s.Error)
		}
		if s.Update {
			fmt.Fprintln(&out, "Updates the installed copy.")
		} else if s.Installed && r.replace {
			fmt.Fprintln(&out, "Replaces the copy installed from another source.")
		} else if s.Installed {
			fmt.Fprintln(&out, "Already installed from another source. Review again with --replace to replace it.")
		}
		if s.HasCode {
			if r.code {
				fmt.Fprintln(&out, "Includes executable code.")
			} else {
				fmt.Fprintln(&out, "Code excluded. Review again with --allow-code to include it.")
			}
		}
		if s.Unreadable {
			fmt.Fprintln(&out, "Permissions could not be read.")
		}
		for _, p := range s.Permissions {
			fmt.Fprintf(&out, "Permission: %s (%s)\n", p.Text, p.Grant)
		}
		for _, f := range s.Findings {
			fmt.Fprintln(&out, "Audit:", f)
		}
	}
	flag := ""
	if r.code {
		flag = " --allow-code"
	}
	if r.replace {
		flag += " --replace"
	}
	fmt.Fprintf(&out, "\n%s\n\nTo approve this version, type /skills add %s%s confirm", review.Warning, r.link, flag)
	return out.String(), review.Pin, nil
}

func (m ChatModel) showSkillLink(msg skillLinkMsg) (tea.Model, tea.Cmd) {
	if msg.request != m.skillPending || msg.request == nil {
		return m, nil
	}
	m.skillPending = nil
	role := RoleAssistant
	if msg.err != nil {
		role = RoleError
		msg.text = "Skill request failed: " + msg.err.Error()
	} else if msg.pin != "" {
		review := msg.request.skillLinkReview
		review.pin = msg.pin
		m.skillReview = &review
	}
	m.messages = append(m.messages, Message{Role: role, Content: sanitizeErrorText(msg.text)})
	m.updateViewport()
	return m, nil
}
