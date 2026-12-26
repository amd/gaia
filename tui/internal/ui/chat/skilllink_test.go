// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"errors"
	"slices"
	"strings"
	"testing"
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
