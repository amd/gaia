package event

import "encoding/json"

// The LEGACY in-process event vocabulary, spoken only by the subprocess
// transport (the local C++ agents). It is FROZEN: do not add types here, and do
// not implement new UI features against it.
//
// Everything reached over the daemon relay speaks the canonical seven-event
// contract in canonical.go instead. New rendering work — approval prompts, result
// cards, error remedies — belongs on the canonical path only, or it has to be
// written and maintained twice. The two sets deliberately do not share Go types
// even where they share wire names (`status`, `tool_result`, `error`), because
// the parser is chosen by transport and the payload shapes differ.

// Event is the base for all events. Use ParseEvent() to get concrete types.
type Event struct {
	Type string `json:"type"`
}

// StepEvent — agent loop iteration (step N of M)
type StepEvent struct {
	Type   string `json:"type"`
	Step   int    `json:"step"`
	Total  int    `json:"total"`
	Status string `json:"status"`
}

// ThinkingEvent — agent reasoning/chain-of-thought
type ThinkingEvent struct {
	Type    string `json:"type"`
	Content string `json:"content"`
}

// StatusEvent — agent state change (working, warning, info, complete)
type StatusEvent struct {
	Type    string `json:"type"`
	Status  string `json:"status"`
	Message string `json:"message,omitempty"`
	Steps   int    `json:"steps,omitempty"`
	Total   int    `json:"total,omitempty"`
}

// ToolStartEvent — tool invocation begins
type ToolStartEvent struct {
	Type   string `json:"type"`
	Tool   string `json:"tool"`
	Detail string `json:"detail,omitempty"`
}

// ToolArgsEvent — tool arguments
type ToolArgsEvent struct {
	Type string          `json:"type"`
	Tool string          `json:"tool"`
	Args json.RawMessage `json:"args"`
}

// ToolResultEvent — tool execution output
type ToolResultEvent struct {
	Type          string          `json:"type"`
	Title         string          `json:"title"`
	Success       bool            `json:"success"`
	CommandOutput json.RawMessage `json:"command_output,omitempty"`
	Summary       string          `json:"summary,omitempty"`
	ResultData    json.RawMessage `json:"result_data,omitempty"`
}

// ToolEndEvent — tool invocation complete
type ToolEndEvent struct {
	Type    string `json:"type"`
	Success bool   `json:"success"`
}

// AnswerEvent — final agent response
type AnswerEvent struct {
	Type      string `json:"type"`
	Content   string `json:"content"`
	Steps     int    `json:"steps"`
	ToolsUsed int    `json:"tools_used"`
	// The same backend-measured figures the canonical transport carries in
	// usage (see CanonicalUsage): absent — and so zero — whenever the backend
	// reported none, never derived from anything observed on this side.
	Tokens  int     `json:"tokens"`
	TTFT    float64 `json:"ttft"`
	TokPerS float64 `json:"tok_per_s"`
}

// ChunkEvent — streaming LLM token (disabled in v1 json-events mode)
type ChunkEvent struct {
	Type    string `json:"type"`
	Content string `json:"content"`
}

// ErrorEvent — transport/system error
type ErrorEvent struct {
	Type    string `json:"type"`
	Content string `json:"content"`
}

// AgentErrorEvent — agent-level error
type AgentErrorEvent struct {
	Type    string `json:"type"`
	Content string `json:"content"`
	// Output is what a dead agent process last logged. Kept apart from Content
	// so a transcript never fills with it.
	Output string `json:"-"`
}

// PlanEvent — multi-step plan
type PlanEvent struct {
	Type        string          `json:"type"`
	Steps       json.RawMessage `json:"steps"`
	CurrentStep int             `json:"current_step"`
	// Items is the structured form of Steps, from agents that send it.
	Items []PlanStep `json:"items,omitempty"`
}

// DoneEvent — stream complete marker
type DoneEvent struct {
	Type      string `json:"type"`
	MessageID string `json:"message_id,omitempty"`
	Content   string `json:"content,omitempty"`
}
