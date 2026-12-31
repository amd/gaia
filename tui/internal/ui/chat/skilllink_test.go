// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/gaiainit"
)

func TestNativeSkillLinkRequiresSameReviewAndExplicitConfirmation(t *testing.T) {
	m := gaiacppChat(t)
	line := "/skills add acme/project"
	for _, bad := range []string{line + " confirm", line + " --force", "/skills add --yes", line + " --allow-code confirm"} {
		updated, cmd := m.submit(bad)
		if next := updated.(ChatModel); cmd != nil || next.streaming || next.skillPending != nil || gateError(next) == "" {
			t.Fatalf("accepted %q", bad)
		}
	}
	updated, cmd := m.submit(line)
	pending := updated.(ChatModel)
	if cmd == nil || pending.streaming || pending.skillPending == nil {
		t.Fatal("preview must run outside the model")
	}
	req := pending.skillPending
	if !slices.Equal(req.args(), []string{"skill", "add", "acme/project", "--json", "--list"}) {
		t.Fatal(req.args())
	}
	if _, cmd = pending.submit(line); cmd != nil {
		t.Fatal("accepted concurrent preview")
	}
	text, pin, err := req.render([]byte(`{"source":"acme","pin":"commit:abc","warning":"trust","skills":[{"name":"example","has_code":true,"permissions":[{"text":"Read","grant":"file_read"}],"findings":["notice"]}]}`))
	if err != nil || pin != "commit:abc" {
		t.Fatal(err, pin)
	}
	for _, want := range []string{"example", "Read (file_read)", "notice", "trust", "Code excluded", line + " confirm"} {
		if !strings.Contains(text, want) {
			t.Fatalf("preview omits %q: %s", want, text)
		}
	}
	updated, _ = pending.Update(skillLinkMsg{request: req, text: text, pin: pin})
	reviewed := updated.(ChatModel)
	cleared, _ := reviewed.clearConversation()
	if cleared.(ChatModel).skillReview != nil {
		t.Fatal("clearing chat must clear approval state")
	}
	for _, bad := range []string{line + " --allow-code confirm", "/skills add other/repo confirm"} {
		if _, cmd = reviewed.submit(bad); cmd != nil {
			t.Fatalf("accepted changed review %q", bad)
		}
	}
	updated, cmd = reviewed.submit(line + " confirm")
	adding := updated.(ChatModel)
	if cmd == nil || adding.skillReview != nil || adding.streaming {
		t.Fatal("approval must be single-use")
	}
	if args := adding.skillPending.args(); !slices.Equal(args, []string{"skill", "add", "acme/project", "--json", "--yes", "--pin=commit:abc"}) {
		t.Fatal(args)
	}
	updated, _ = adding.Update(skillLinkMsg{request: req, text: "stale", pin: "other"})
	if next := updated.(ChatModel); next.skillPending != adding.skillPending || next.skillReview != nil {
		t.Fatal("stale result overwrote pending install")
	}
	updated, _ = adding.Update(skillLinkMsg{request: adding.skillPending, err: errors.New("changed after review")})
	failed := updated.(ChatModel)
	if !strings.Contains(gateError(failed), "changed after review") || failed.skillPending != nil {
		t.Fatal("missing install error")
	}
	if _, cmd = failed.submit(line + " confirm"); cmd != nil {
		t.Fatal("replayed confirmation")
	}
}

func TestNativeSkillLinkShowsPartialResultsAndRejectsUnpinnedPreview(t *testing.T) {
	r := skillLinkRequest{skillLinkReview{link: "acme/repo", code: true}}
	if _, _, err := r.render([]byte(`{"skills":[{"name":"a"}],"warning":"test"}`)); err == nil {
		t.Fatal("missing pin accepted")
	}
	r.pin = "sha256:123"
	if !slices.Contains(r.args(), "--allow-code") {
		t.Fatal("lost explicit consent")
	}
	text, pin, err := r.render([]byte(`{"added":[{"name":"a"}],"failed":{"b":"audit failed"}}`))
	if err != nil || pin != "" || !strings.Contains(text, "Added a") || !strings.Contains(text, "b: audit failed") {
		t.Fatal(text, err)
	}
}

// The test binary stands in for the CLI so Windows and Unix use the same
// argv, exit codes and streams. No skill is downloaded or installed.
func skillLinkCLI(args []string) int {
	switch {
	case slices.Equal(args, []string{"skill", "add", "acme/tools", "--json", "--list"}):
		fmt.Print(`{"source":"acme","pin":"commit:123","warning":"check the source","skills":[{"name":"a","has_code":true,"update":true},{"name":"b","installed":true,"permissions_unreadable":true,"error":"no manifest"}]}`)
		return 0
	case slices.Equal(args, []string{"skill", "add", "acme/tools", "--json", "--allow-code", "--yes", "--pin=commit:123"}):
		fmt.Print(`{"added":[{"name":"a"}],"failed":{"b":"no manifest"}}`)
		return 0
	case slices.Equal(args, []string{"skill", "add", "acme/broken", "--json", "--yes", "--pin=commit:123"}):
		fmt.Print(`{"added":[],"failed":{"b":"no manifest"}}`)
		return 4
	default:
		fmt.Fprintln(os.Stderr, "unexpected skill arguments:", args)
		return 2
	}
}

func TestNativeSkillLinkRunsTheReviewedCommand(t *testing.T) {
	original := gaiainit.Binary
	t.Cleanup(func() { gaiainit.Binary = original })
	gaiainit.Binary = os.Executable
	t.Setenv("GAIA_TEST_SKILL_LINK_CLI", "1")

	const line = "/skills add acme/tools --allow-code"
	submit := func(m ChatModel, command string, want ...string) ChatModel {
		t.Helper()
		pending, run := m.submit(command)
		if run == nil {
			t.Fatalf("no command for %q", command)
		}
		result, _ := pending.(ChatModel).Update(run())
		next := result.(ChatModel)
		if next.skillPending != nil || len(next.messages) == 0 {
			t.Fatal("skill command did not finish")
		}
		last := next.messages[len(next.messages)-1]
		if last.Role != RoleAssistant {
			t.Fatal(last.Content)
		}
		for _, part := range want {
			if !strings.Contains(last.Content, part) {
				t.Errorf("missing %q in %q", part, last.Content)
			}
		}
		return next
	}
	review := submit(gaiacppChat(t), line, "Includes executable code", "Updates the installed copy",
		"Already installed from another source", "Permissions could not be read", "no manifest", line+" confirm")
	// The CLI reports success if at least one skill was added.
	done := submit(review, line+" confirm", "Added a", "Could not add b: no manifest", "Restart this chat")
	if done.skillReview != nil {
		t.Fatal("the completed request left its approval reusable")
	}
}

func TestNativeSkillLinkReportsCommandFailures(t *testing.T) {
	original := gaiainit.Binary
	t.Cleanup(func() { gaiainit.Binary = original })
	t.Setenv("GAIA_TEST_SKILL_LINK_CLI", "1")
	req := skillLinkRequest{skillLinkReview{link: "unknown/repo"}}
	missing := errors.New("no CLI installed")
	gaiainit.Binary = func() (string, error) { return "", missing }
	if msg := req.run(t.Context()); !errors.Is(msg.err, missing) {
		t.Fatalf("lost the lookup error: %v", msg.err)
	}

	gaiainit.Binary = os.Executable
	cancelled, cancel := context.WithCancel(t.Context())
	cancel()
	if msg := req.run(cancelled); !errors.Is(msg.err, context.Canceled) {
		t.Fatalf("lost cancellation: %v", msg.err)
	}
	if msg := req.run(t.Context()); msg.err == nil || !strings.Contains(msg.err.Error(), "unexpected skill arguments") || msg.pin != "" {
		t.Fatalf("failed preview must show stderr without granting approval: %+v", msg)
	}
	// A failed install still returns the reason for each skill on stdout.
	req = skillLinkRequest{skillLinkReview{link: "acme/broken", pin: "commit:123"}}
	if msg := req.run(t.Context()); msg.err != nil || strings.TrimSpace(msg.text) != "Could not add b: no manifest" || msg.pin != "" {
		t.Fatalf("expected just the install failure: %+v", msg)
	}
}

func TestNativeSkillLinkRejectsInvalidCLIOutput(t *testing.T) {
	for _, pin := range []string{"", "commit:123"} {
		req := skillLinkRequest{skillLinkReview{link: "acme/tools", pin: pin}}
		for _, output := range []string{"not JSON", "{}"} {
			if text, approved, err := req.render([]byte(output)); err == nil || text != "" || approved != "" {
				t.Fatalf("pin %q: accepted invalid result %q", pin, output)
			}
		}
	}
}

func TestNativeSkillLinkReplacesOnlyAfterThatReview(t *testing.T) {
	const line = "/skills add acme/project"
	m := gaiacppChat(t)
	updated, _ := m.submit(line + " --replace --allow-code")
	pending := updated.(ChatModel)
	text, pin, err := pending.skillPending.render([]byte(`{"source":"acme","pin":"commit:abc","warning":"trust","skills":[{"name":"example","installed":true}]}`))
	if err != nil || !strings.Contains(text, "Replaces the copy") || !strings.Contains(text, line+" --allow-code --replace confirm") {
		t.Fatal(text, err)
	}
	updated, _ = pending.Update(skillLinkMsg{request: pending.skillPending, text: text, pin: pin})
	reviewed := updated.(ChatModel)
	if _, cmd := reviewed.submit(line + " --allow-code confirm"); cmd != nil {
		t.Fatal("accepted settings that were not reviewed")
	}
	updated, _ = reviewed.submit(line + " --allow-code --replace confirm")
	want := []string{"skill", "add", "acme/project", "--json", "--allow-code", "--force", "--yes", "--pin=commit:abc"}
	if args := updated.(ChatModel).skillPending.args(); !slices.Equal(args, want) {
		t.Fatal(args)
	}
}
