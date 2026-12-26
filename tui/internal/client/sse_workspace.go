// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"runtime"

	"github.com/amd/gaia/tui/internal/daemon"
)

// Workspace mode over the daemon (contract 2.35).
//
// The conversation's mode lives here and rides on every /query as
// workspace_folders once it has been chosen, so the first turn after a switch
// is covered from its first tool, and a session the sidecar rebuilt (eviction,
// restart) gets it back. A switch while a conversation is live also reaches it
// at once through /sessions/{id}/workspace, so a turn already running uses it
// from its next tool call. Turning it off is never refused.

var (
	_ WorkspaceSetter   = (*SSEClient)(nil)
	_ WorkspaceReporter = (*SSEClient)(nil)
)

type workspaceRequest struct {
	Enabled bool     `json:"enabled"`
	Folders []string `json:"folders,omitempty"`
}

type workspaceResponse struct {
	CommandsAsk *string `json:"commands_ask"`
}

// startInWorkspace records a launch in a trusted folder. The peer is not known
// yet: the chat checks SupportsWorkspace once its probe lands, and Send
// refuses rather than run a turn that would ask while the status bar says
// workspace.
func (s *SSEClient) startInWorkspace() {
	folder, err := os.Getwd()
	if err != nil {
		s.opts.Logf("sse: not starting in workspace mode: could not read the start folder (%v)", err)
		return
	}
	s.workspaceSet = true
	s.workspace = true
	s.workspaceFolder = folder
	s.workspaceAtLaunch = true
}

// WorkspaceAtLaunch reports whether the conversation starts in workspace mode.
func (s *SSEClient) WorkspaceAtLaunch() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.workspaceAtLaunch && s.workspace
}

// SupportsWorkspace reports whether the negotiated peer has workspace mode.
// False before any probe has answered, which is also before any turn.
func (s *SSEClient) SupportsWorkspace() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.peerProbed && s.peer.supportsWorkspace
}

// WorkspaceUnavailableReason says why workspace mode can't be turned on with
// this agent, or "" when it can.
func (s *SSEClient) WorkspaceUnavailableReason() string {
	s.mu.Lock()
	probed, peer := s.peerProbed, s.peer
	s.mu.Unlock()
	switch {
	case !probed:
		return fmt.Sprintf("the '%s' agent hasn't answered yet. Try again in a moment", s.agentID)
	case peer.supportsWorkspace:
		return ""
	default:
		return s.workspaceUnsupported(peer).Error()
	}
}

// workspaceUnsupported names why this peer has no workspace mode and the fix.
func (s *SSEClient) workspaceUnsupported(peer peerContract) error {
	if s.agentID != surfaceAgentID {
		return fmt.Errorf("the '%s' agent has no workspace mode", s.agentID)
	}
	if !peer.answered {
		return fmt.Errorf(
			"the '%s' agent didn't answer GAIA's version check, so GAIA can't tell "+
				"whether it has workspace mode. Restart GAIA, and if it persists run "+
				"`gaia-cli status`", s.agentID)
	}
	return fmt.Errorf(
		"this '%s' agent speaks contract %s, and %d.%d added workspace mode. "+
			"Update the agent with `gaia agent install %s`",
		s.agentID, peer.versionLabel(), workspaceContractMajor, workspaceContractMinor, s.agentID)
}

// WorkspaceCommandsAsk is why workspace mode's commands still ask on this PC:
// "unsupported_os", "not_installed", "blocked", or "" when they run in the
// sandbox. The agent's own answer when it has given one; until then, what this
// PC shows (the daemon runs on it), which can't tell "blocked" apart.
func (s *SSEClient) WorkspaceCommandsAsk() string {
	s.mu.Lock()
	reported := s.workspaceCommandsAsk
	reason := s.peer.workspaceCommandsAsk
	s.mu.Unlock()
	if reported != nil {
		return *reported
	}
	if reason != "" {
		return reason
	}
	if runtime.GOOS != "linux" {
		return "unsupported_os"
	}
	if _, err := exec.LookPath("bwrap"); err != nil {
		return "not_installed"
	}
	return ""
}

// SetWorkspace turns workspace mode on or off for this conversation.
func (s *SSEClient) SetWorkspace(enabled bool) error {
	s.mu.Lock()
	probed, peer, inst, sessionID := s.peerProbed, s.peer, s.inst, s.sessionID
	s.mu.Unlock()

	folder := ""
	if enabled {
		if !probed {
			return fmt.Errorf(
				"the '%s' agent hasn't answered yet, so workspace mode could not be turned on. "+
					"Try again in a moment", s.agentID)
		}
		if !peer.supportsWorkspace {
			return fmt.Errorf("%w. Nothing was changed", s.workspaceUnsupported(peer))
		}
		wd, err := os.Getwd()
		if err != nil {
			return fmt.Errorf("could not read the folder GAIA was started in, which workspace mode covers: %w", err)
		}
		folder = wd
	}
	// A live conversation hears it now. Before the first message there is none
	// yet, and the next /query carries it instead.
	if inst != nil && sessionID != "" && peer.supportsWorkspace {
		if err := s.postWorkspace(inst, sessionID, enabled, folder); err != nil {
			return err
		}
	}
	s.mu.Lock()
	s.workspaceSet = true
	s.workspace = enabled
	s.workspaceFolder = folder
	if !enabled {
		s.workspaceAtLaunch = false
	}
	s.mu.Unlock()
	return nil
}

// postWorkspace is /sessions/{id}/workspace. A 404 is a conversation the agent
// has not started yet (the first message is still on its way, or the sidecar
// restarted): the next /query carries the setting, so it is not an error.
func (s *SSEClient) postWorkspace(inst *daemon.Instance, sessionID string, enabled bool, folder string) error {
	body := workspaceRequest{Enabled: enabled}
	if enabled {
		body.Folders = []string{folder}
	}
	payload, err := json.Marshal(body)
	if err != nil {
		return fmt.Errorf("could not encode the workspace setting for '%s': %w", s.agentID, err)
	}
	resp, err := s.do(context.Background(), inst, daemon.Request{
		Method: http.MethodPost,
		Path: fmt.Sprintf("/v1/%s/sessions/%s/workspace",
			url.PathEscape(s.agentID), url.PathEscape(sessionID)),
		Body:       payload,
		Header:     http.Header{"Content-Type": []string{"application/json"}},
		HTTPClient: s.cancelHTTP,
		Op:         fmt.Sprintf("change the '%s' agent's workspace setting", s.agentID),
		RunScoped:  true,
	})
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case http.StatusOK:
		var out workspaceResponse
		if err := json.NewDecoder(resp.Body).Decode(&out); err == nil && enabled {
			ask := ""
			if out.CommandsAsk != nil {
				ask = *out.CommandsAsk
			}
			s.mu.Lock()
			s.workspaceCommandsAsk = &ask
			s.mu.Unlock()
		}
		return nil
	case http.StatusNotFound:
		return nil
	default:
		return fmt.Errorf("changing the '%s' agent's workspace setting failed (%s)",
			s.agentID, daemon.ErrorDetail(resp))
	}
}

// workspaceForQuery is /query's workspace_folders for this turn: nil (omitted)
// until the mode was ever chosen, then the folder while it is on and an empty
// list once it is off. A peer without the mode while it is on refuses the turn
// rather than letting it run asking first under a status bar that says
// workspace.
func (s *SSEClient) workspaceForQuery(peer peerContract) (*[]string, error) {
	s.mu.Lock()
	set, on, folder := s.workspaceSet, s.workspace, s.workspaceFolder
	s.mu.Unlock()
	if !set {
		return nil, nil
	}
	if !peer.supportsWorkspace {
		if on {
			return nil, fmt.Errorf("workspace mode is on, but %w, so nothing was sent. "+
				"Or type /workspace off and send it again", s.workspaceUnsupported(peer))
		}
		return nil, nil
	}
	folders := []string{}
	if on {
		folders = []string{folder}
	}
	return &folders, nil
}
