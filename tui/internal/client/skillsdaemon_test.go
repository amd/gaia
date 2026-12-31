// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"bytes"
	"context"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/daemon"
)

// skillCalls records what reaches the daemon's skills routes.
type skillCalls struct {
	seen   []string
	status int
	answer string
}

func (s *skillCalls) on(t *testing.T) *fakeRelay {
	t.Helper()
	f := newFakeRelay(t)
	f.srv.Config.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		rest, ok := strings.CutPrefix(r.URL.EscapedPath(), "/daemon/v1/skills/")
		if !ok {
			f.handle(w, r)
			return
		}
		raw, _ := io.ReadAll(r.Body)
		s.seen = append(s.seen, strings.TrimSpace(r.Method+" "+rest+" "+string(raw)))
		if s.status != 0 {
			w.WriteHeader(s.status)
		}
		_, _ = io.WriteString(w, s.answer)
	})
	return f
}

func skillContext(t *testing.T) context.Context {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	t.Cleanup(cancel)
	return ctx
}

// Both transports ask the same daemon, in the shapes its routes take.
func TestSkillManagerSendsWhatTheRoutesTake(t *testing.T) {
	calls := &skillCalls{answer: `{"enabled":true,"skills":[{"name":"acme-tracker","status":"working"}]}`}
	f := calls.on(t)
	sse := f.clientFor(t, "gaia")
	defer sse.Close()
	sub := NewSubprocessClient("", nil, false)
	defer sub.Close()
	ctx := skillContext(t)

	for _, c := range []SkillManager{sse, sub} {
		for _, step := range []struct {
			want string
			do   func() error
		}{
			{`GET files`, func() error {
				on, err := c.SkillFiles(ctx)
				if err == nil && !on {
					t.Error("the setting read as off")
				}
				return err
			}},
			{`PUT files {"enabled":true}`, func() error { return c.SetSkillFiles(ctx, true) }},
			{`GET package/checks/c%2F1`, func() error { _, err := c.SkillCheck(ctx, "c/1"); return err }},
			{`GET added`, func() error {
				got, err := c.AddedSkills(ctx)
				if err == nil && (len(got) != 1 || got[0].Name != "acme-tracker") {
					t.Errorf("added skills read as %+v", got)
				}
				return err
			}},
			{`DELETE acme-tracker`, func() error { return c.RemoveSkill(ctx, "acme-tracker") }},
			{`GET acme-tracker/access`, func() error { _, err := c.SkillAccess(ctx, "acme-tracker"); return err }},
			{`PUT acme-tracker/access {"confirmed":true,"level":"read-write"}`, func() error {
				_, err := c.SetSkillLevel(ctx, "acme-tracker", SkillReadWrite, true)
				return err
			}},
			{`POST acme-tracker/always-run {"action":"comment","command_digest":"d1"}`, func() error {
				return c.KeepSkillAlwaysRun(ctx, "acme-tracker", SkillAlwaysRun{Action: "comment", CommandDigest: "d1"})
			}},
			{`GET acme-tracker/setup`, func() error { _, err := c.SkillSetup(ctx, "acme-tracker"); return err }},
			{`POST acme-tracker/setup {"action":"install","step":"s1","approval":"a1"}`, func() error {
				_, err := c.ActOnSkillSetup(ctx, "acme-tracker", SkillSetupAction{Action: "install", Step: "s1", Approval: "a1"})
				return err
			}},
			{`GET acme-tracker/activity`, func() error { _, err := c.SkillActivity(ctx, "acme-tracker"); return err }},
			{`POST package/preview path=C%3A%5Cacme.zip`, func() error {
				_, err := c.PreviewSkills(ctx, SkillSource{Path: `C:\acme.zip`})
				return err
			}},
			{`POST package/add allow_code=true&path=C%3A%5Cacme.zip&pin=p1`, func() error {
				_, err := c.AddSkills(ctx, SkillSource{Path: `C:\acme.zip`}, SkillPreview{Pin: "p1"}, true, false)
				return err
			}},
			{`POST link/preview {"url":"acme/skills"}`, func() error {
				_, err := c.PreviewSkills(ctx, SkillSource{Link: "acme/skills"})
				return err
			}},
		} {
			calls.seen = nil
			if err := step.do(); err != nil {
				t.Errorf("%T %s: %v", c, step.want, err)
			}
			if len(calls.seen) != 1 || calls.seen[0] != step.want {
				t.Errorf("%T sent %q, want %q", c, calls.seen, step.want)
			}
		}
	}
}

func TestSkillRefusalsKeepTheirCodeAndWords(t *testing.T) {
	calls := &skillCalls{status: 403, answer: `{"detail":{"status":"skill_files_off","message":"Adding a skill from a file is off."}}`}
	c := calls.on(t).clientFor(t, "gaia")
	defer c.Close()
	_, err := c.PreviewSkills(skillContext(t), SkillSource{Path: `C:\acme.zip`})
	if !IsSkillFilesOff(err) || !strings.Contains(err.Error(), "from a file is off") {
		t.Errorf("got %v", err)
	}
	calls.status, calls.answer = 409, `{"detail":"This step is already under way."}`
	if err := c.SetSkillFiles(skillContext(t), true); err == nil || IsSkillFilesOff(err) || err.Error() != "This step is already under way." {
		t.Errorf("got %v", err)
	}
}

// Asking whether to show a hint must not start GAIA's service.
func TestSkillFilesNeverStartsADaemon(t *testing.T) {
	t.Setenv(daemon.EnvHome, t.TempDir())
	c := NewSubprocessClient("", nil, false)
	defer c.Close()
	if on, err := c.SkillFiles(skillContext(t)); err == nil || on {
		t.Errorf("with no daemon running: on=%v err=%v", on, err)
	}
}

type lineSink struct{ bytes.Buffer }

func (*lineSink) Close() error { return nil }

func TestChatSkillLevelsOverStdio(t *testing.T) {
	c := NewSubprocessClient("", nil, false)
	levels := map[string]string{"acme-tracker": SkillOff}
	if err := c.SetChatSkillLevels(levels); err != nil || c.skillLevels["acme-tracker"] != SkillOff {
		t.Fatalf("levels set before the agent starts must be kept: %v %v", c.skillLevels, err)
	}
	sink := &lineSink{}
	c.stdin, c.started = sink, true
	if err := c.SetChatSkillLevels(levels); err != nil {
		t.Fatal(err)
	}
	if err := c.SetChatSkillLevels(nil); err != nil {
		t.Fatal(err)
	}
	c.stdin, c.started = nil, false
	got := sink.String()
	for _, want := range []string{`"skill_levels"`, `"levels":{"acme-tracker":"off"}`, `"levels":{}`} {
		if !strings.Contains(got, want) {
			t.Errorf("the agent was not sent %s:\n%s", want, got)
		}
	}
}

func TestChatSkillLevelsRideTheQueryOnlyToAnAgentThatAppliesThem(t *testing.T) {
	send := func(version string) (*fakeRelay, *SSEClient, error) {
		f := newFakeRelay(t)
		f.versionBody = version
		f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
			_, _ = io.WriteString(w, "data: {\"type\":\"final\",\"answer\":\"ok\"}\n\n")
			flush()
		}
		c := f.clientFor(t, "gaia")
		t.Cleanup(func() { _ = c.Close() })
		if err := c.SetChatSkillLevels(map[string]string{"acme-tracker": SkillReadOnly}); err != nil {
			t.Fatal(err)
		}
		ch, err := c.Send(skillContext(t), "hello")
		if err == nil {
			for range ch {
			}
		}
		return f, c, err
	}
	f, c, err := send(`{"apiVersion":"2.27","version":"1","capabilities":{"skill_access":{"chat_levels":true}}}`)
	if err != nil {
		t.Fatal(err)
	}
	if len(f.queries) != 1 || f.queries[0].SkillLevels["acme-tracker"] != SkillReadOnly {
		t.Errorf("the query carried %+v", f.queries)
	}
	if ok, known := c.Supports(CapabilityChatSkillLevels); !ok || !known {
		t.Errorf("Supports = %v, %v", ok, known)
	}
	f, _, err = send(`{"apiVersion":"2.27","version":"1"}`)
	if err == nil || !strings.Contains(err.Error(), "/skills here") || len(f.queries) != 0 {
		t.Errorf("an agent that ignores the level must not get the message: %v, %d queries", err, len(f.queries))
	}
}
