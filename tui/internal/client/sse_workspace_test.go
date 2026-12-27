// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"context"
	"net/http"
	"os"
	"strings"
	"testing"
)

// Workspace mode over the daemon (contract 2.35): the mode rides on /query, so
// the first turn after a switch is covered from its first tool, and a live
// conversation also hears a switch at once.

// workspaceRelay is a 2.35 flagship relay whose turns end at once.
func workspaceRelay(t *testing.T, version string) (*fakeRelay, *SSEClient, string) {
	t.Helper()
	f := newFakeRelay(t)
	f.contractVersion = version
	f.strictBody = true
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"final","answer":"done"}`)
		flush()
	}
	t.Chdir(t.TempDir())
	folder, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	return f, f.clientFor(t, "gaia"), folder
}

func sendAndWait(t *testing.T, c *SSEClient) {
	t.Helper()
	ch, err := c.Send(context.Background(), "hi")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	collect(t, ch)
}

func TestWorkspaceBeforeTheFirstMessageRidesOnIt(t *testing.T) {
	f, c, folder := workspaceRelay(t, "2.35")
	defer c.Close()
	if err := c.ProbeCapabilities(context.Background()); err != nil {
		t.Fatal(err)
	}
	if !c.SupportsWorkspace() {
		t.Fatal("a 2.35 flagship has workspace mode")
	}
	if err := c.SetWorkspace(true); err != nil {
		t.Fatalf("SetWorkspace before the first message: %v", err)
	}
	f.mu.Lock()
	posted := len(f.workspaces)
	f.mu.Unlock()
	if posted != 0 {
		t.Errorf("there is no conversation to POST to yet, got %d calls", posted)
	}

	sendAndWait(t, c)
	q := f.lastQuery()
	if q.WorkspaceFolders == nil || len(*q.WorkspaceFolders) != 1 || (*q.WorkspaceFolders)[0] != folder {
		t.Fatalf("workspace_folders = %v, want [%s] on the first /query", q.WorkspaceFolders, folder)
	}

	// A switch in a live conversation reaches it now, and the next turn too.
	if err := c.SetWorkspace(false); err != nil {
		t.Fatalf("SetWorkspace(false): %v", err)
	}
	f.mu.Lock()
	got := append([]workspaceRequest(nil), f.workspaces...)
	f.mu.Unlock()
	if len(got) != 1 || got[0].Enabled {
		t.Errorf("workspace POSTs = %+v, want one turning it off", got)
	}
	sendAndWait(t, c)
	if q := f.lastQuery(); q.WorkspaceFolders == nil || len(*q.WorkspaceFolders) != 0 {
		t.Errorf("workspace_folders = %v, want [] (off) once it was ever on", q.WorkspaceFolders)
	}
	if !strings.Contains(f.lastRawBody(), `"workspace_folders":[]`) {
		t.Errorf("off must be sent as an empty list, got %s", f.lastRawBody())
	}
}

func TestANeverChosenWorkspaceIsNotSent(t *testing.T) {
	f, c, _ := workspaceRelay(t, "2.35")
	defer c.Close()
	sendAndWait(t, c)
	if strings.Contains(f.lastRawBody(), "workspace_folders") {
		t.Errorf("an untouched mode must be omitted, got %s", f.lastRawBody())
	}
}

func TestTheAgentsCommandsAskReachesTheChat(t *testing.T) {
	f, c, folder := workspaceRelay(t, "2.35")
	defer c.Close()
	f.workspaceCommandsAsk = "blocked"
	sendAndWait(t, c) // starts the conversation
	if err := c.SetWorkspace(true); err != nil {
		t.Fatalf("SetWorkspace: %v", err)
	}
	f.mu.Lock()
	got := append([]workspaceRequest(nil), f.workspaces...)
	f.mu.Unlock()
	if len(got) != 1 || !got[0].Enabled || len(got[0].Folders) != 1 || got[0].Folders[0] != folder {
		t.Fatalf("workspace POSTs = %+v, want one turning it on for %s", got, folder)
	}
	if ask := c.WorkspaceCommandsAsk(); ask != "blocked" {
		t.Errorf("WorkspaceCommandsAsk = %q, want the agent's own answer", ask)
	}
}

func TestAConversationTheAgentLostTakesItFromTheNextMessage(t *testing.T) {
	f, c, folder := workspaceRelay(t, "2.35")
	defer c.Close()
	sendAndWait(t, c)
	f.workspaceStatus = http.StatusNotFound
	if err := c.SetWorkspace(true); err != nil {
		t.Fatalf("a 404 is a conversation not started yet, not a failure: %v", err)
	}
	sendAndWait(t, c)
	if q := f.lastQuery(); q.WorkspaceFolders == nil || (*q.WorkspaceFolders)[0] != folder {
		t.Errorf("workspace_folders = %v, want [%s]", q.WorkspaceFolders, folder)
	}
}

func TestAnOlderAgentIsNotPutInWorkspace(t *testing.T) {
	f, c, _ := workspaceRelay(t, "2.34")
	defer c.Close()
	if err := c.ProbeCapabilities(context.Background()); err != nil {
		t.Fatal(err)
	}
	if c.SupportsWorkspace() {
		t.Fatal("2.35 added workspace mode")
	}
	err := c.SetWorkspace(true)
	if err == nil || !strings.Contains(err.Error(), "gaia agent install gaia") {
		t.Fatalf("SetWorkspace on 2.34 = %v, want a refusal naming the update", err)
	}
	if why := c.WorkspaceUnavailableReason(); !strings.Contains(why, "2.35") {
		t.Errorf("WorkspaceUnavailableReason = %q, want it to name 2.35", why)
	}
	// Off is never refused.
	if err := c.SetWorkspace(false); err != nil {
		t.Errorf("SetWorkspace(false) must not be refused: %v", err)
	}
	sendAndWait(t, c)
	if strings.Contains(f.lastRawBody(), "workspace_folders") {
		t.Errorf("a 2.34 agent rejects the field outright, got %s", f.lastRawBody())
	}
}

// A launch in a trusted folder whose agent turns out to lack the mode must not
// run a turn that asks before every command under a status bar that says
// workspace.
func TestALaunchInWorkspaceOnAnOlderAgentRefusesToSend(t *testing.T) {
	f, c, _ := workspaceRelay(t, "2.34")
	defer c.Close()
	c.startInWorkspace()
	if !c.WorkspaceAtLaunch() {
		t.Fatal("the launch option must start the conversation in workspace mode")
	}
	_, err := c.Send(context.Background(), "hi")
	if err == nil || !strings.Contains(err.Error(), "/workspace off") {
		t.Fatalf("Send = %v, want a refusal that says how to go on", err)
	}
	f.mu.Lock()
	sent := len(f.queries)
	f.mu.Unlock()
	if sent != 0 {
		t.Errorf("nothing may be sent, got %d queries", sent)
	}
	if err := c.SetWorkspace(false); err != nil {
		t.Fatal(err)
	}
	if c.WorkspaceAtLaunch() {
		t.Error("turned off, the launch state must not come back")
	}
	sendAndWait(t, c)
}

func TestALaunchInWorkspaceRidesOnTheFirstQuery(t *testing.T) {
	f, c, folder := workspaceRelay(t, "2.35")
	defer c.Close()
	c.startInWorkspace()
	sendAndWait(t, c)
	if q := f.lastQuery(); q.WorkspaceFolders == nil || (*q.WorkspaceFolders)[0] != folder {
		t.Errorf("workspace_folders = %v, want [%s]", q.WorkspaceFolders, folder)
	}
}

func TestOnlyTheFlagshipIsOfferedWorkspace(t *testing.T) {
	f := newFakeRelay(t)
	f.contractVersion = "2.40"
	c := f.client(t) // "notes"
	defer c.Close()
	if err := c.ProbeCapabilities(context.Background()); err != nil {
		t.Fatal(err)
	}
	if c.SupportsWorkspace() {
		t.Error("another sidecar's 2.35 is not the flagship's")
	}
}

func TestWorkspaceCapabilityOnNativeContract(t *testing.T) {
	f, c, folder := workspaceRelay(t, "2.27")
	f.versionBody = `{"apiVersion":"2.27","capabilities":{"workspace_folders":true,"workspace_commands_ask":"blocked"}}`
	defer c.Close()
	if err := c.ProbeCapabilities(context.Background()); err != nil {
		t.Fatal(err)
	}
	if !c.SupportsWorkspace() || c.WorkspaceCommandsAsk() != "blocked" {
		t.Fatal("missing native workspace capability")
	}
	if err := c.SetWorkspace(true); err != nil {
		t.Fatal(err)
	}
	sendAndWait(t, c)
	if q := f.lastQuery(); q.WorkspaceFolders == nil || len(*q.WorkspaceFolders) != 1 || (*q.WorkspaceFolders)[0] != folder {
		t.Fatal(f.lastRawBody())
	}
}
