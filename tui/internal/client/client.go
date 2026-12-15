package client

import (
	"context"
)

// AgentClient is the interface for communicating with an agent backend.
// Both subprocess (JSONL) and daemon-relay (SSE) transports implement it.
type AgentClient interface {
	// Send starts a conversation turn. Events stream on the returned channel.
	// The channel is closed when the turn is complete (answer/done/status-complete event).
	Send(ctx context.Context, query string) (<-chan interface{}, error)

	// Close terminates the connection or process.
	Close() error
}

// AgentResponder is implemented by transports that can answer a mid-run
// question (a `needs_input` event) and let the paused run continue on its
// ORIGINAL stream. Send() would start a new turn instead — the answer has to go
// out of band, which is the whole point of the resume seam.
//
// A transport that cannot do this simply does not implement it, and the UI says
// so instead of silently swallowing the answer.
type AgentResponder interface {
	// Respond delivers value as the answer to requestID on the in-flight run.
	// It returns an actionable error if the run is gone (the question expired)
	// or is not waiting on that question.
	Respond(ctx context.Context, requestID, value string) error
}

// FollowUpSender is implemented by transports that can hand a RUNNING turn
// something the user typed after it started.
//
// Distinct from Send, which starts a new turn and is refused while one is in
// flight (the sidecar serialises turns per session on a run_lock), and from
// AgentResponder, which answers a question the run is parked on. This one
// interrupts nothing: the agent folds the text into the turn already running at
// its next agent-loop step boundary, so a second thought during a five-minute
// turn is answered in that turn instead of waiting it out.
//
// A transport that cannot do this simply does not implement it, and the UI
// holds the message locally until the turn ends — today's behaviour — rather
// than pretending it was delivered.
type FollowUpSender interface {
	// SendFollowUp delivers text to whatever run is currently streaming. It
	// returns an actionable error if there is no live run to take it, or the
	// request could not be delivered; the caller must then hold the message
	// rather than drop it.
	SendFollowUp(ctx context.Context, text string) error

	// FollowUpSupported reports whether the PEER on the other end accepts
	// follow-ups. Implementing the interface only says this transport speaks
	// the call; an older sidecar has no endpoint for it, and the UI needs to
	// know that before it tells the user the message is on its way.
	FollowUpSupported() bool
}

// TranscriptResetter is implemented by transports that own the conversation
// transcript host-side and push it back to a stateless agent on every turn.
// Clearing the visible history must also clear what gets pushed.
type TranscriptResetter interface {
	ResetTranscript()
}

// AgentCanceler is implemented by transports where the server, not this
// client dropping its connection, decides when a cancelled run has actually
// settled (#2901) — e.g. a daemon-relay session guarded by a server-side
// lock that a worker thread releases on its own cooperative schedule.
//
// Cancel asks the server to stop the active run out of band. It deliberately
// does NOT tear down the caller's own read of the run's event channel: that
// read has to keep going until the channel closes on its own, because THAT
// closure — not this call returning — is the one signal proven to follow the
// server's cleanup.
//
// The local subprocess implements it too: killing the child would discard the
// session state it holds, so Cancel asks it to stop and the caller's own
// context.CancelFunc stays the escalation that kills it.
type AgentCanceler interface {
	// Cancel asks the agent to stop the currently active run. It returns an
	// actionable error if the request could not be delivered; a run that has
	// already ended is not an error (there is nothing left to cancel).
	Cancel(ctx context.Context) error
}

// LocalAgentStopper is implemented by transports whose agent is a child of
// this process, so abandoning a turn stops the agent itself instead of leaving
// the run finishing somewhere out of reach.
type LocalAgentStopper interface {
	AbortStopsAgent() bool
}

// AgentConfirmer is implemented by transports that can resolve a
// needs_confirmation pause under the resume model (spec §5: the event carries
// a non-empty confirm_url and the run stays paused server-side awaiting it).
//
// No shipped sidecar sets confirm_url today — every current agent speaks the
// stateless stop-and-hand-off model, where needs_confirmation is immediately
// terminal and there is nothing to resume. A transport still implements this
// so a future resume-model peer is not left unreachable by the client; the UI
// only calls it when the triggering event actually carried a confirm_url.
type AgentConfirmer interface {
	// Confirm delivers the user's decision for runID's pending confirmation.
	// It returns an actionable error if the run is gone (the pause expired) or
	// is not waiting on a confirmation.
	Confirm(ctx context.Context, runID string, approved bool) error
}

// PermissionDecision is one answer to a live tool-permission prompt.
type PermissionDecision string

const (
	// PermissionAllow runs this call and asks again next time.
	PermissionAllow PermissionDecision = "allow"
	// PermissionDeny refuses this call. The run continues — the agent sees a
	// denied tool result and can choose something else.
	PermissionDeny PermissionDecision = "deny"
	// PermissionAlways runs this call and stops asking for the same TOOL for
	// the rest of the session, whatever arguments later calls carry. That is
	// the scope the agent actually records
	// (OutputHandler.session_approved_tools); any UI offering this must say so.
	PermissionAlways PermissionDecision = "always"
	// PermissionTimeout refuses this call because nobody answered in time. The
	// agent reports it as a timeout, never as the user saying no.
	PermissionTimeout PermissionDecision = "timeout"
)

// ToolPermissionResponder is implemented by transports that can answer a
// permission prompt WHILE the run is parked on it.
//
// Distinct from AgentConfirmer, which resolves an already-finished run's
// recorded pause out of band. This one is the live seam: the agent thread is
// blocked inside confirm_tool_execution and resumes the moment the decision
// lands. A transport that cannot do this leaves the modal a record of intent —
// which is what produced the original defect, where every gated tool
// auto-denied because the answer had nowhere to go.
type ToolPermissionResponder interface {
	// RespondToolPermission delivers one decision. confirmID identifies the
	// prompt it was typed against so a late answer cannot resolve whichever
	// confirmation replaced it; empty means "whatever is pending".
	RespondToolPermission(confirmID string, decision PermissionDecision) error
}

// LivePermissionReporter is implemented by a transport whose ability to answer
// a live permission prompt, or toggle full access, depends on the peer it
// reached. Implementing ToolPermissionResponder is a static fact about the Go
// type; this is the runtime answer. A transport without it is taken as always
// able.
type LivePermissionReporter interface {
	SupportsLivePermissions() bool
}

// FullAccessSetter is implemented by transports that can put the agent into
// (or take it out of) full-access mode, where gated tools run without
// asking.
type FullAccessSetter interface {
	// SetFullAccess turns unattended approval on or off. It takes
	// effect on the next gated tool, including one in a turn already running.
	SetFullAccess(enabled bool) error
}

// AcceptEditsSetter is implemented by transports that can put the agent into
// "accept edits" mode: file edits inside the workspace run without asking,
// while shell commands and code still ask.
type AcceptEditsSetter interface {
	SetAcceptEdits(enabled bool) error
}

// SessionController is implemented by transports that can ask the chat's agent
// to rename, group or pin a listed session or stop one it started. No call is
// acknowledged: the effect shows in the session's index file. Whether the peer
// handles them is CapabilitySessionControl.
type SessionController interface {
	// RenameSession gives session id a new title.
	RenameSession(id, title string) error
	// GroupSession files session id under group; an empty group takes it out
	// of the one it is in.
	GroupSession(id, group string) error
	// PinSession keeps session id at the top of the list, or lets it go.
	PinSession(id string, pinned bool) error
	// StopSession stops the running turn of a session this agent started.
	StopSession(id string) error
}

// WorkspaceSetter is implemented by transports that can put the agent into
// workspace mode: file edits inside the workspace run without asking, and so
// do shell commands that start there, inside an OS sandbox that can write only
// the workspace. Everything else still asks. The agent says whether it offers
// the mode (the status event's permission_modes); a transport implementing
// this only means the toggle can be carried. A transport that learns it some
// other way (the daemon's negotiated contract) implements WorkspaceReporter.
type WorkspaceSetter interface {
	SetWorkspace(enabled bool) error
}

// WorkspaceReporter is implemented by a transport that knows from its own
// negotiation whether the agent has workspace mode, instead of from the status
// event: SSEClient, whose sidecar sends no such event.
type WorkspaceReporter interface {
	// SupportsWorkspace is false until the agent has answered.
	SupportsWorkspace() bool
	// WorkspaceUnavailableReason says why not, or "" when it is supported.
	WorkspaceUnavailableReason() string
	// WorkspaceCommandsAsk is why its commands still ask on this PC, or "".
	WorkspaceCommandsAsk() string
}

// Capability names one optional thing a session can do, so the UI can offer
// or refuse a command without hard-coding transport type switches.
type Capability string

// CapabilityMemory gates the /memory command: whether this session can fetch
// the agent's stored memory dump.
const CapabilityMemory Capability = "memory"

// CapabilitySessionControl gates renaming, grouping, pinning and stopping
// sessions from /sessions: whether the agent reads the rename_session,
// group_session, pin_session and stop_session control messages.
const CapabilitySessionControl Capability = "session_control"

// CapabilityReporter is implemented by transports that can answer, WITHOUT
// blocking or probing, which optional commands this session supports right
// now. Both return values matter: supported is the answer, known is whether
// the answer is trustworthy yet.
//
// A daemon-relayed transport only learns the peer's contract from an async
// probe (negotiate.go), which the UI cannot wait on from a synchronous,
// per-keystroke call site (paletteFiltered, syncPalette). known == false
// means "the probe hasn't resolved" -- callers must treat that as "do not
// hide the command yet", never as "unsupported", or a command flickers away
// on every keystroke until the probe lands.
type CapabilityReporter interface {
	Supports(c Capability) (supported, known bool)
}
