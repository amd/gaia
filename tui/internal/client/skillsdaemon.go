// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"

	"github.com/amd/gaia/tui/internal/daemon"
)

// The levels an added skill can have.
const (
	SkillOff       = "off"
	SkillReadOnly  = "read-only"
	SkillReadWrite = "read-write"
)

// SkillSafety is a skill's two-tier safety check. Result is passed, review or blocked.
type SkillSafety struct {
	Result   string `json:"result"`
	Why      string `json:"why"`
	Detail   string `json:"detail"`
	Model    string `json:"model"`
	Hosted   bool   `json:"hosted"`
	Concerns []struct {
		File string `json:"file"`
		Line int    `json:"line"`
		Why  string `json:"why"`
	} `json:"concerns"`
	ScriptedNotes []struct {
		File    string `json:"file"`
		Line    int    `json:"line"`
		Message string `json:"message"`
	} `json:"scripted_notes"`
	Commands  []SkillCommandKind `json:"commands"`
	Unsorted  []string           `json:"unsorted"`
	DraftedBy string             `json:"drafted_by"`
}

// SkillCommandKind is one command of a skill: read, change or irreversible.
type SkillCommandKind struct {
	ID      string `json:"id"`
	Command string `json:"command"`
	Kind    string `json:"kind"`
	Label   string `json:"label"`
}

// SkillCheck is how a package's review is going.
type SkillCheck struct {
	Done   bool        `json:"done"`
	Safety SkillSafety `json:"safety"`
}

// AddedSkill is one added skill, as a list shows it.
type AddedSkill struct {
	Name      string `json:"name"`
	Status    string `json:"status"`
	Detail    string `json:"detail"`
	Level     string `json:"level"`
	CheckedAt string `json:"checked_at"`
}

// SkillAccess is what an added skill may do.
type SkillAccess struct {
	Name      string `json:"name"`
	Level     string `json:"level"`
	AlwaysRun []struct {
		Action     string `json:"action"`
		AllChanges bool   `json:"all_changes"`
		Label      string `json:"label"`
	} `json:"always_run"`
	Commands    []SkillCommandKind `json:"commands"`
	CodeOn      bool               `json:"code_on"`
	Overlaps    []string           `json:"overlaps"`
	UsedInstead bool               `json:"used_instead"`
	Safety      struct {
		Result string `json:"result"`
		Detail string `json:"detail"`
	} `json:"safety"`
}

// SkillStep is one step of a skill's setup; State is empty while it is open.
type SkillStep struct {
	ID         string   `json:"id"`
	Kind       string   `json:"kind"`
	Text       string   `json:"text"`
	State      string   `json:"state"`
	Detail     string   `json:"detail"`
	Program    string   `json:"program"`
	Path       string   `json:"path"`
	URL        string   `json:"url"`
	Skill      string   `json:"skill"`
	SkillAdded bool     `json:"skill_added"`
	ReadOnly   bool     `json:"read_only"`
	Commands   []string `json:"commands"`
	CanRun     bool     `json:"can_run"`
	// Approval goes back with an install: it stands for exactly Commands.
	Approval string `json:"approval"`
	Live     *struct {
		Phase       string `json:"phase"`
		Code        string `json:"code"`
		Link        string `json:"link"`
		Note        string `json:"note"`
		AskWhenDone bool   `json:"ask_when_done"`
	} `json:"live"`
	SharedWith []string `json:"shared_with"`
}

// SkillSetup is an added skill's checklist and the last look at whether it works.
type SkillSetup struct {
	Name       string      `json:"name"`
	Status     string      `json:"status"`
	SetupState string      `json:"setup_state"`
	Steps      []SkillStep `json:"steps"`
	Health     struct {
		State     string `json:"state"`
		CheckedAt string `json:"checked_at"`
		Checks    []struct {
			ID     string `json:"id"`
			OK     bool   `json:"ok"`
			Detail string `json:"detail"`
		} `json:"checks"`
	} `json:"health"`
}

// SkillSetupAction is one thing the person did on the checklist.
type SkillSetupAction struct {
	Action   string `json:"action"`
	Step     string `json:"step,omitempty"`
	Approval string `json:"approval,omitempty"`
	Path     string `json:"path,omitempty"`
	Token    string `json:"token,omitempty"`
}

// SkillActivityLine is one command a skill ran, or one change made to the skill.
type SkillActivityLine struct {
	At      string `json:"at"`
	Kind    string `json:"kind"`
	Text    string `json:"text"`
	Outcome string `json:"outcome"`
	Why     string `json:"why"`
}

// SkillAlwaysRun is one "Always run" kept for every chat.
type SkillAlwaysRun struct {
	Action        string `json:"action,omitempty"`
	CommandDigest string `json:"command_digest,omitempty"`
	AllChanges    bool   `json:"all_changes,omitempty"`
}

// TokenTaker is implemented by a transport whose daemon can take a token out of a
// message before it is sent.
type TokenTaker interface {
	// TakePastedToken gives a token in a message to the setup waiting for it. It
	// returns the message to send, and the skill, empty when there was none to take.
	TakePastedToken(ctx context.Context, text string) (string, string, error)
}

// SkillManager is implemented by a transport whose daemon keeps the added
// skills, whichever agent program runs.
type SkillManager interface {
	SkillAdder
	// SkillFiles reports whether a skill may be added from a file. It attaches to
	// a running daemon and never starts one.
	SkillFiles(ctx context.Context) (bool, error)
	SetSkillFiles(ctx context.Context, on bool) error
	SkillCheck(ctx context.Context, checkID string) (SkillCheck, error)
	AddedSkills(ctx context.Context) ([]AddedSkill, error)
	RemoveSkill(ctx context.Context, name string) error
	SkillAccess(ctx context.Context, name string) (SkillAccess, error)
	// SetSkillLevel raises to read-write only with confirmed.
	SetSkillLevel(ctx context.Context, name, level string, confirmed bool) (SkillAccess, error)
	KeepSkillAlwaysRun(ctx context.Context, name string, grant SkillAlwaysRun) error
	SkillSetup(ctx context.Context, name string) (SkillSetup, error)
	ActOnSkillSetup(ctx context.Context, name string, do SkillSetupAction) (SkillSetup, error)
	SkillActivity(ctx context.Context, name string) ([]SkillActivityLine, error)
}

var (
	_ SkillManager = (*SSEClient)(nil)
	_ SkillManager = (*SubprocessClient)(nil)
	_ TokenTaker   = (*SSEClient)(nil)
	_ TokenTaker   = (*SubprocessClient)(nil)
)

// SkillsError is the daemon's own sentence, which is written for the user, and
// the code it came with when it has one.
type SkillsError struct {
	Code    string
	Message string
}

func (e *SkillsError) Error() string { return e.Message }

// IsSkillFilesOff reports that adding a skill from a file is turned off.
func IsSkillFilesOff(err error) bool {
	var e *SkillsError
	return errors.As(err, &e) && e.Code == "skill_files_off"
}

// skillsDaemon calls the daemon's /daemon/v1/skills routes.
type skillsDaemon struct{ dc *daemon.Client }

func skillRoute(name, rest string) string { return url.PathEscape(name) + rest }

func (s skillsDaemon) SkillFiles(ctx context.Context) (bool, error) {
	if _, err := s.dc.Attach(ctx); err != nil {
		return false, err
	}
	var out struct {
		Enabled bool `json:"enabled"`
	}
	err := s.skills(ctx, http.MethodGet, "files", nil, &out)
	return out.Enabled, err
}

func (s skillsDaemon) SetSkillFiles(ctx context.Context, on bool) error {
	return s.skills(ctx, http.MethodPut, "files", map[string]bool{"enabled": on}, nil)
}

func (s skillsDaemon) SkillCheck(ctx context.Context, checkID string) (SkillCheck, error) {
	var out SkillCheck
	return out, s.skills(ctx, http.MethodGet, "package/checks/"+url.PathEscape(checkID), nil, &out)
}

func (s skillsDaemon) AddedSkills(ctx context.Context) ([]AddedSkill, error) {
	var out struct {
		Skills []AddedSkill `json:"skills"`
	}
	err := s.skills(ctx, http.MethodGet, "added", nil, &out)
	return out.Skills, err
}

func (s skillsDaemon) RemoveSkill(ctx context.Context, name string) error {
	return s.skills(ctx, http.MethodDelete, skillRoute(name, ""), nil, nil)
}

func (s skillsDaemon) SkillAccess(ctx context.Context, name string) (SkillAccess, error) {
	var out SkillAccess
	return out, s.skills(ctx, http.MethodGet, skillRoute(name, "/access"), nil, &out)
}

func (s skillsDaemon) SetSkillLevel(ctx context.Context, name, level string, confirmed bool) (SkillAccess, error) {
	var out SkillAccess
	body := map[string]any{"level": level, "confirmed": confirmed}
	return out, s.skills(ctx, http.MethodPut, skillRoute(name, "/access"), body, &out)
}

func (s skillsDaemon) KeepSkillAlwaysRun(ctx context.Context, name string, grant SkillAlwaysRun) error {
	return s.skills(ctx, http.MethodPost, skillRoute(name, "/always-run"), grant, nil)
}

func (s skillsDaemon) SkillSetup(ctx context.Context, name string) (SkillSetup, error) {
	var out SkillSetup
	return out, s.skills(ctx, http.MethodGet, skillRoute(name, "/setup"), nil, &out)
}

func (s skillsDaemon) ActOnSkillSetup(ctx context.Context, name string, do SkillSetupAction) (SkillSetup, error) {
	var out SkillSetup
	return out, s.skills(ctx, http.MethodPost, skillRoute(name, "/setup"), do, &out)
}

func (s skillsDaemon) TakePastedToken(ctx context.Context, text string) (string, string, error) {
	var out struct {
		Text  string `json:"text"`
		Skill string `json:"skill"`
	}
	err := s.skills(ctx, http.MethodPost, "pasted-token", map[string]string{"text": text}, &out)
	return out.Text, out.Skill, err
}

func (s skillsDaemon) SkillActivity(ctx context.Context, name string) ([]SkillActivityLine, error) {
	var out struct {
		Lines []SkillActivityLine `json:"lines"`
	}
	err := s.skills(ctx, http.MethodGet, skillRoute(name, "/activity"), nil, &out)
	return out.Lines, err
}

// skills sends one JSON request; a nil out reads no answer.
func (s skillsDaemon) skills(ctx context.Context, method, route string, body, out any) error {
	var raw []byte
	if body != nil {
		var err error
		if raw, err = json.Marshal(body); err != nil {
			return err
		}
	}
	return s.skillsRaw(ctx, method, route, raw, "application/json", out)
}

func (s skillsDaemon) skillsRaw(ctx context.Context, method, route string, raw []byte, kind string, out any) error {
	inst, err := s.dc.StartOrAttach(ctx)
	if err != nil {
		return err
	}
	header := http.Header{"Accept": {"application/json"}}
	if len(raw) > 0 {
		header.Set("Content-Type", kind)
	}
	resp, _, err := s.dc.Do(ctx, inst, daemon.Request{
		Method: method,
		Path:   "/daemon/v1/skills/" + route,
		Body:   raw,
		Header: header,
		// A library is downloaded and checked first; ctx carries the deadline.
		HTTPClient: &http.Client{},
		Op:         "reach GAIA's skills through the daemon",
	})
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	answer, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if err != nil {
		return fmt.Errorf("could not read the daemon's answer: %w", err)
	}
	if resp.StatusCode != http.StatusOK {
		return skillAddError(resp.StatusCode, answer)
	}
	if out == nil {
		return nil
	}
	if err := json.NewDecoder(bytes.NewReader(answer)).Decode(out); err != nil {
		return fmt.Errorf("could not decode the daemon's answer: %w", err)
	}
	return nil
}

// skillAddError is the daemon's own sentence, or what an answer without one means.
func skillAddError(status int, raw []byte) error {
	var plain struct {
		Detail string `json:"detail"`
	}
	if json.Unmarshal(raw, &plain) == nil && plain.Detail != "" && plain.Detail != "Not Found" {
		return &SkillsError{Message: plain.Detail}
	}
	var worded struct {
		Detail struct {
			Status  string `json:"status"`
			Message string `json:"message"`
		} `json:"detail"`
	}
	if json.Unmarshal(raw, &worded) == nil && worded.Detail.Message != "" {
		return &SkillsError{Code: worded.Detail.Status, Message: worded.Detail.Message}
	}
	if status == http.StatusNotFound || status == http.StatusMethodNotAllowed {
		return &SkillsError{Code: "older_daemon", Message: "the GAIA running in the background is older than this " +
			"app and can't do this with skills; quit GAIA, then open it again"}
	}
	return fmt.Errorf("the daemon refused (%s)", errorDetailFromBody(status, raw))
}

// -- this chat's own levels ----------------------------------------------------

var (
	_ ChatSkillLevelSetter = (*SSEClient)(nil)
	_ ChatSkillLevelSetter = (*SubprocessClient)(nil)
)

func skillLevelsControl(levels map[string]string) map[string]interface{} {
	if levels == nil {
		levels = map[string]string{}
	}
	return map[string]interface{}{controlKey: "skill_levels", "levels": levels}
}

// SetChatSkillLevels tells a running agent now; one not started yet is told
// before its first message.
func (s *SubprocessClient) SetChatSkillLevels(levels map[string]string) error {
	s.mu.Lock()
	started := s.started
	s.mu.Unlock()
	if started {
		if err := s.writeControl(skillLevelsControl(levels)); err != nil {
			return err
		}
	}
	s.mu.Lock()
	s.skillLevels = levels
	s.mu.Unlock()
	return nil
}

// SetChatSkillLevels applies from the next message, which carries the levels.
func (s *SSEClient) SetChatSkillLevels(levels map[string]string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.skillLevels = levels
	return nil
}

// skillLevelsForQuery is the levels a query carries; it refuses to send a chat
// that lowered a skill to an agent that would not lower it.
func (s *SSEClient) skillLevelsForQuery(peer peerContract) (map[string]string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.skillLevels) == 0 || peer.chatSkillLevels {
		return s.skillLevels, nil
	}
	return nil, fmt.Errorf("this chat changed what a skill may do, and the '%s' agent can't apply that; "+
		"type /skills here <name> reset, then send your message again", s.agentID)
}
