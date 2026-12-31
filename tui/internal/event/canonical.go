package event

import "encoding/json"

// The canonical `/query` SSE vocabulary from
// docs/spec/agent-ui-query-sse-contract.md §4, streamed by every v2 agent
// sidecar through the daemon relay: the frozen seven, plus `needs_input` — the
// additive-MINOR eighth type that resolved spec §9 Q3 (#2469) — and the
// non-terminal `context_usage` (contract 2.28) and `speed` (contract 2.33) meters.
//
// These are NOT the legacy in-process types in types.go (step / thinking /
// tool_start / chunk / answer / …), which the subprocess transport still uses.
// Both vocabularies coexist: the transport decides which parser runs.
//
// Two extra types carry the contract's receiving-end rules (§7) into the type
// system, so an event can never be silently dropped:
// CanonicalUnsupportedEvent (a `type` outside the seven) and
// CanonicalMalformedEvent (a frame that is not valid JSON for its type).
const (
	CanonicalTypeStatus            = "status"
	CanonicalTypeToken             = "token"
	CanonicalTypeToolCall          = "tool_call"
	CanonicalTypeToolResult        = "tool_result"
	CanonicalTypeNeedsConfirmation = "needs_confirmation"
	CanonicalTypeNeedsInput        = "needs_input"
	CanonicalTypeFinal             = "final"
	CanonicalTypeError             = "error"
	CanonicalTypeContextUsage      = "context_usage"
	CanonicalTypeDraft             = "draft"
	CanonicalTypeSpeed             = "speed"
)

// CanonicalStatusEvent — progress narration (spinner label / status line).
//
// The Model* fields are additive, riding the existing `status` type rather
// than a new one — but unlike Narration/Preview they are NOT part of the
// frozen `/query` HTTP contract other hub agents publish
// (docs/spec/agent-ui-query-sse-contract.md governs that one; the gaia
// flagship agent has no such surface). They are a stdio-transport-local
// extension: a model-state ping gaiapy/stdio.py sends at startup and
// after a live `/model` switch. Safe to share this Go type with the
// daemon-relay path anyway — an agent that never sets these fields leaves
// them at their zero value, which decodes as an ordinary (blank) status
// line. ModelID is empty on every ordinary progress status — that's the
// field a receiver checks to tell the two apart (see
// ChatModel.handleCanonicalEvent).
type CanonicalStatusEvent struct {
	Type    string `json:"type"`
	Message string `json:"message"`
	Level   string `json:"level,omitempty"` // "warning" is kept as a chat notice.
	// ModelID is the model actually resolved for chat (e.g. "claude-sonnet-5"
	// or "Gemma-4-E4B-it-GGUF") — empty means this is a plain status line, not
	// a model banner.
	ModelID string `json:"model_id,omitempty"`
	// ModelDisplay is the short header name for ModelID (e.g. "Sonnet 5"),
	// falling back to ModelID itself when there is no friendlier form.
	ModelDisplay string `json:"model_display,omitempty"`
	// ModelBackend is "claude" or "lemonade".
	ModelBackend string `json:"model_backend,omitempty"`
	// ModelRemote is true while inference runs off-machine (Anthropic) —
	// the header chip's warning color is keyed on this, not on ModelBackend,
	// so a future non-Claude remote backend still gets the warning.
	ModelRemote bool `json:"model_remote,omitempty"`
	// LemonadeReachable/LemonadeVersion/LemonadeBaseURL report the local model
	// server, and are sent even for a remote chat model: embeddings (RAG,
	// memory) still run on Lemonade, so "chat is remote" does not make Lemonade
	// being down harmless. Reachable is a *bool so "not reported" (an older
	// agent) stays distinguishable from "reported as down".
	LemonadeReachable *bool  `json:"lemonade_reachable,omitempty"`
	LemonadeVersion   string `json:"lemonade_version,omitempty"`
	LemonadeBaseURL   string `json:"lemonade_base_url,omitempty"`
	// LemonadeStatus says WHY an unreachable server is unreachable: a bad
	// address, a rejected key, a server error or a timeout are not a stopped
	// server. Empty from an older agent, which renders as the plain down chip.
	LemonadeStatus string `json:"lemonade_status,omitempty"`
	// AgentVersion/GaiaVersion are what the running agent says it is — the
	// only version the header may show. Empty from an agent that predates them.
	AgentVersion string `json:"agent_version,omitempty"`
	GaiaVersion  string `json:"gaia_version,omitempty"`
	// Phase names what the model is doing while nothing else is on the wire:
	// "loading_model", "downloading_model", "reading", "loading_tools",
	// "reasoning" or "tool_call". Empty on narration and on agents that predate it. Words
	// (reasoning) and Chars (tool_call) count the progress so far.
	Phase string `json:"phase,omitempty"`
	Words int    `json:"words,omitempty"`
	Chars int    `json:"chars,omitempty"`
	// RetractsAnswer takes back the answer text streamed since the last tool
	// call: it was cut off ("answer_restart") or a check replaces it ("answer_check").
	RetractsAnswer bool `json:"retracts_answer,omitempty"`
	// HistoryCut is set when older turns just left the model's view; Message
	// then carries the line to keep in the transcript.
	HistoryCut *HistoryCut `json:"history_cut,omitempty"`
	// Plan is the agent's current plan and the step it is on, re-sent each
	// time the step moves. Message is then a headline or empty.
	Plan *PlanState `json:"plan,omitempty"`
	// Skills are the installed skills the user can run by typing /<name>. Sent
	// with the model ping and after /skills; nil means "not reported".
	Skills []SkillCommand `json:"skills,omitempty"`
	// PermissionModes are the modes the agent can be put in, sent with the
	// model ping. The TUI offers workspace only to an agent that lists it;
	// nil (an older agent, or a native one) offers none of the newer modes.
	PermissionModes []string `json:"permission_modes,omitempty"`
	// CommandsAsk says why workspace mode's shell commands still ask on this
	// PC ("unsupported_os", "not_installed", "blocked"); empty when they run
	// in the sandbox, or when not reported.
	CommandsAsk string `json:"commands_ask,omitempty"`
	// Capabilities is what the agent says it can do with added skills; nil from
	// one that doesn't say.
	Capabilities *struct {
		SkillAccess struct {
			ChatLevels bool `json:"chat_levels"`
		} `json:"skill_access"`
	} `json:"capabilities,omitempty"`
}

// SkillCard is the added skill whose command a prompt or a result is about.
// Kind is read, change or irreversible; Sentence is empty for a command the
// skill's review does not know.
type SkillCard struct {
	Name          string `json:"name"`
	Kind          string `json:"kind,omitempty"`
	Label         string `json:"label,omitempty"`
	Sentence      string `json:"sentence,omitempty"`
	Action        string `json:"action,omitempty"`
	CommandDigest string `json:"command_digest,omitempty"`
	AlwaysLabel   string `json:"always_label,omitempty"`
	// SignIn marks the card that waits while the person signs in again.
	SignIn bool `json:"sign_in,omitempty"`
	// Outcome is on a result: ran, failed, not_approved, or not_done with Why.
	Outcome string `json:"outcome,omitempty"`
	Why     string `json:"why,omitempty"`
}

// InWords says what a command does. By is "review" for a skill's checked
// sentence and "model" for the model's own reading, which Label names.
type InWords struct {
	Text        string `json:"text"`
	By          string `json:"by"`
	Label       string `json:"label,omitempty"`
	ShowCommand bool   `json:"show_command,omitempty"`
}

// PlanState is a plan as the agent runs it.
type PlanState struct {
	Steps       []PlanStep `json:"steps"`
	CurrentStep int        `json:"current_step"`
}

// PlanStep is one step: the tool it will call and its arguments, and the
// model's own description when it wrote one.
type PlanStep struct {
	Tool        string          `json:"tool,omitempty"`
	Description string          `json:"description,omitempty"`
	Args        json.RawMessage `json:"args,omitempty"`
}

// SkillCommand is one installed skill as the "/" palette lists it.
type SkillCommand struct {
	Name        string `json:"name"`
	Description string `json:"description"`
}

// ContextMeasured is the exact count of the latest request: its prompt, what
// it wrote back, and the window one request gets there. Source is who counted
// it: "lemonade", or "provider" for an online model.
type ContextMeasured struct {
	Source           string `json:"source"`
	Model            string `json:"model,omitempty"`
	PromptTokens     int    `json:"prompt_tokens"`
	CompletionTokens int    `json:"completion_tokens"`
	Window           int    `json:"window,omitempty"`
	CachedTokens     *int   `json:"cached_tokens,omitempty"`
	Slot             *int   `json:"slot,omitempty"`
}

// CanonicalContextUsageEvent is how full the model's context is, by kind
// (contract 2.28). Not terminal. Sent before the answer and after every model
// call. With Measured, Used is the server's count of the latest request and the
// parts are estimates fitted to it (Other is what they could not itemize);
// without it every number is an estimate. HistoryBudget is how much history is
// replayed before older turns drop, and AtRisk previews the turns the next ones
// will push out of view.
type CanonicalContextUsageEvent struct {
	Type            string           `json:"type"`
	Window          int              `json:"window"`
	ReplyReserve    int              `json:"reply_reserve"`
	System          int              `json:"system"`
	Skills          int              `json:"skills"`
	Memory          int              `json:"memory"`
	Tools           int              `json:"tools"`
	ToolDefinitions int              `json:"tool_definitions"`
	Documents       int              `json:"documents"`
	History         int              `json:"history"`
	Query           int              `json:"query"`
	Thinking        int              `json:"thinking"`
	HistoryBudget   int              `json:"history_budget"`
	HistoryUsed     int              `json:"history_used"`
	TurnsInView     int              `json:"turns_in_view"`
	TurnsHidden     int              `json:"turns_hidden"`
	TurnsSummarized int              `json:"turns_summarized"`
	AtRisk          []string         `json:"at_risk"`
	AtRiskTokens    int              `json:"at_risk_tokens"`
	Used            int              `json:"used"`
	EstimatedUsed   int              `json:"estimated_used"`
	Other           int              `json:"other"`
	Measured        *ContextMeasured `json:"measured"`
}

// CanonicalDraftEvent is the text a tool call is being written with so far,
// such as a file write_file is about to save, resent whole as it grows.
// Target is the file it is for, when the tool names one. Not terminal.
type CanonicalDraftEvent struct {
	Type   string `json:"type"`
	Tool   string `json:"tool"`
	Text   string `json:"text"`
	Target string `json:"target,omitempty"`
}

// CanonicalSpeedEvent is how fast a local model is writing (contract 2.33):
// Tokens written after its first, over MS milliseconds since it. Not terminal.
type CanonicalSpeedEvent struct {
	Type   string `json:"type"`
	Tokens int    `json:"tokens"`
	MS     int    `json:"ms"`
}

// HistoryCut sizes the turns no longer replayed to the model.
type HistoryCut struct {
	Turns  int `json:"turns"`
	Tokens int `json:"tokens"`
}

// CanonicalTokenEvent — one incremental chunk of assistant answer text.
type CanonicalTokenEvent struct {
	Type  string `json:"type"`
	Delta string `json:"delta"`
}

// CanonicalToolCallEvent — a tool invocation with its arguments.
//
// Narration is the sidecar's own plain-language sentence for this call ("Reading
// issue #2924"). Additive and optional: an agent that doesn't send one gets a
// phrase derived from the tool name and its salient argument (see toolNarration
// in ui/chat), because a bare tool name is not what the user asked about.
type CanonicalToolCallEvent struct {
	Type      string          `json:"type"`
	Tool      string          `json:"tool"`
	Args      json.RawMessage `json:"args,omitempty"`
	Narration string          `json:"narration,omitempty"`
}

// CallToolName is gaiacpp's wrapper for running a tool outside the model's list.
const CallToolName = "call_tool"

// Unwrapped is the call with the tool the wrapper ran and that tool's own
// arguments; any other call is unchanged. The matching result names only the
// wrapper, so a reader must remember this name for it.
func (e CanonicalToolCallEvent) Unwrapped() CanonicalToolCallEvent {
	var inner struct {
		Name      string          `json:"name"`
		Arguments json.RawMessage `json:"arguments"`
	}
	if e.Tool != CallToolName || json.Unmarshal(e.Args, &inner) != nil || inner.Name == "" {
		return e
	}
	e.Tool, e.Args = inner.Name, inner.Arguments
	return e
}

// CanonicalToolResultEvent — a tool's structured result.
//
// Render is the sidecar's declared card key: one of the generic primitives
// "table" / "key_value" / "list" / "image" / "audio" / "media" / "diff". Data is
// the render-specific payload. An unknown Render must degrade to a generic result
// card — never to a blank.
//
// Preview is the sidecar's own one-line outcome for the work log ("18 skills ·
// 21ms"). Additive and optional: absent, one is composed from Data (see
// toolResultDetail in ui/chat). It is never a substitute for the card — the card
// is the full result, this is the line under the tool call.
type CanonicalToolResultEvent struct {
	Type    string          `json:"type"`
	Tool    string          `json:"tool"`
	Render  string          `json:"render,omitempty"`
	Data    json.RawMessage `json:"data,omitempty"`
	Preview string          `json:"preview,omitempty"`
	Skill   *SkillCard      `json:"skill,omitempty"`
	// ChatAttachment marks generated media for messaging clients. The terminal never uploads it.
	ChatAttachment bool `json:"chat_attachment,omitempty"`
}

// CanonicalNeedsConfirmationEvent — the run pauses for a user decision.
// ConfirmURL is present only under the resume model; the stateless surface omits it.
type CanonicalNeedsConfirmationEvent struct {
	Type    string `json:"type"`
	RunID   string `json:"run_id"`
	Action  string `json:"action"`
	Summary string `json:"summary"`
	// ConfirmID is the emitter's handle for THIS prompt, echoed back with the
	// decision so a late answer cannot resolve the confirmation that replaced
	// the one it was typed for. Absent on transports that do not mint one.
	ConfirmID string `json:"confirm_id,omitempty"`
	// AlwaysScope is what an "always" answer would grant, e.g. `gh issue list`.
	// Empty means this call has no scope narrow enough to grant, so the client
	// must not offer the choice — the agent decides that, not the renderer.
	AlwaysScope string `json:"always_scope,omitempty"`
	// AlwaysExact says the grant covers only the exact call shown.
	AlwaysExact bool `json:"always_exact,omitempty"`
	// AlwaysLabel is the grant in words ("Run `gh issue list`"), from an agent
	// whose AlwaysScope is its own key (bash_execute:exact:…). Empty otherwise.
	AlwaysLabel string `json:"always_label,omitempty"`
	// ChangesScope is a second, wider answer: every change in a folder (HTTP only),
	// or every change from one added skill.
	ChangesScope string `json:"changes_scope,omitempty"`
	// Risk is what the agent read the call as doing: read, write, execute or
	// destructive. Empty from an older agent; the client then labels by tool.
	Risk       string `json:"risk,omitempty"`
	ConfirmURL string `json:"confirm_url,omitempty"`
	// RerunQuestion is why this call is unusual: it repeats an effect the user
	// declined earlier in this turn. Shown in place of the card's usual
	// silence, and only ever answered once — the agent sends no scope for it.
	RerunQuestion string `json:"rerun_question,omitempty"`
	// NeedsPerson is set when only a person may approve this call: no standing
	// grant and no pre-approval answers it for them.
	NeedsPerson bool `json:"needs_person,omitempty"`
	// FullSummary is Summary with nothing cut, sent only when Summary cuts
	// something (long code, a long command). The card shows it and asks for it
	// to be read to the end before y counts.
	FullSummary string     `json:"full_summary,omitempty"`
	InWords     *InWords   `json:"in_words,omitempty"`
	Skill       *SkillCard `json:"skill,omitempty"`
}

// CanonicalNeedsInputEvent — the run pauses on a QUESTION and resumes on this
// same stream once the answer is POSTed to RespondURL (contract §5.1).
//
// Distinct from needs_confirmation on the one axis that matters: that one is a
// terminal approve/deny the run does not come back from, this one is answerable.
// Options are mutually exclusive; each carries a Label to pick and a Description
// of what picking it does. AllowFreeText adds the typed escape hatch — with no
// options at all it is a plain free-text prompt.
type CanonicalNeedsInputEvent struct {
	Type           string                 `json:"type"`
	RunID          string                 `json:"run_id"`
	RequestID      string                 `json:"request_id"`
	Question       string                 `json:"question"`
	Options        []CanonicalInputOption `json:"options,omitempty"`
	AllowFreeText  bool                   `json:"allow_free_text"`
	Sensitive      bool                   `json:"sensitive,omitempty"`
	RespondURL     string                 `json:"respond_url,omitempty"`
	TimeoutSeconds int                    `json:"timeout_seconds,omitempty"`
}

// CanonicalInputOption is one mutually-exclusive answer. Value is what goes back
// on the wire; Label is what the user picks; Description says what it will do.
type CanonicalInputOption struct {
	Value       string `json:"value"`
	Label       string `json:"label"`
	Description string `json:"description,omitempty"`
}

// ProviderError identifies the model refused inside a provider's stream.
type ProviderError struct {
	StatusCode int    `json:"status_code"`
	Model      string `json:"model"`
}

// CanonicalFinalEvent — terminal answer. Usage is an optional
// {steps?, tools_used?, elapsed?, tokens?, ttft?} object.
//
// Context is the HTTP sidecar's context measurement for the finished turn.
// ContextError is why it has none.
//
// ModelMessages is the turn as the model saw it, tool results included, for the
// next request's `turns`. Raw, so a field this client doesn't know survives.
type CanonicalFinalEvent struct {
	Type          string          `json:"type"`
	Answer        string          `json:"answer"`
	Failed        bool            `json:"failed,omitempty"`
	ProviderError *ProviderError  `json:"provider_error,omitempty"`
	Usage         json.RawMessage `json:"usage,omitempty"`
	Context       json.RawMessage `json:"context,omitempty"`
	ContextError  string          `json:"context_error,omitempty"`
	ModelMessages json.RawMessage `json:"model_messages,omitempty"`
}

// ContextUsage is the measurement a final carries, when it has one.
func (e CanonicalFinalEvent) ContextUsage() (CanonicalContextUsageEvent, bool) {
	var usage CanonicalContextUsageEvent
	if len(e.Context) == 0 {
		return usage, false
	}
	if err := json.Unmarshal(e.Context, &usage); err != nil || usage.Window <= 0 {
		return CanonicalContextUsageEvent{}, false
	}
	usage.Type = CanonicalTypeContextUsage
	return usage, true
}

// CanonicalUsage is the shape the TUI reads out of CanonicalFinalEvent.Usage.
// Fields absent from the payload stay zero and are simply not displayed.
//
// Tokens is the real generated-token count. TTFT is the turn's first LLM
// call's own measured time-to-first-token and TokPerS its measured generation
// rate — both come from the backend that did the inference, and both are
// absent whenever it reported none (an OpenAI-compatible remote endpoint, for
// instance). Zero therefore means unmeasured, never zero-valued, and the
// client must print nothing rather than derive a stand-in: a rate or a
// latency taken off the turn's own wall clock counts tool execution as model
// time and is wrong by an order of magnitude on any multi-step turn.
//
// Metrics is the agent's per-turn performance record, present only when the
// agent ran with GAIA_TURN_LOG set. Nil on every ordinary turn and from any
// agent older than the record — callers must treat absence as normal.
type CanonicalUsage struct {
	Steps     int     `json:"steps"`
	ToolsUsed int     `json:"tools_used"`
	Elapsed   float64 `json:"elapsed"`
	Tokens    int     `json:"tokens"`
	TTFT      float64 `json:"ttft"`
	TokPerS   float64 `json:"tok_per_s"`
	// InputTokens is the prompt the turn sent, CachedTokens the part of it the
	// backend served from its own cache. Cached is the one class billed
	// differently, so a session total that does not separate it cannot be
	// turned into a cost.
	InputTokens  int                 `json:"input_tokens"`
	CachedTokens int                 `json:"cached_tokens"`
	Metrics      *CanonicalTurnStats `json:"-"`
}

// usageWire decodes the usage object with the record left as raw bytes, so a
// record whose inner shape we misread cannot take steps/tokens/ttft down with
// it — those are what the user sees on every turn.
type usageWire struct {
	CanonicalUsage
	Metrics json.RawMessage `json:"metrics,omitempty"`
}

// CanonicalTurnStats mirrors gaia.turn/1 (see turn_metrics.py). Only the fields
// the TUI renders are decoded; the record carries more, and the log file is
// where the rest is read.
type CanonicalTurnStats struct {
	TurnID    string              `json:"turn_id"`
	Model     string              `json:"model"`
	StartedAt string              `json:"started_at"`
	EndedAt   string              `json:"ended_at"`
	TotalS    float64             `json:"total_s"`
	Steps     int                 `json:"steps"`
	Prompt    CanonicalTurnPrompt `json:"prompt"`
	LLMCalls  []CanonicalTurnCall `json:"llm_calls"`
	ToolCalls []CanonicalTurnTool `json:"tool_calls"`
	Totals    CanonicalTurnTotals `json:"totals"`
}

// CanonicalTurnPrompt is the fixed cost re-sent on every call of the turn:
// FixedPrefillTokens is the system prompt plus tool schemas, which is the
// dominant term in a local turn's latency.
type CanonicalTurnPrompt struct {
	FixedPrefillTokens int      `json:"fixed_prefill_tokens"`
	SystemTokens       int      `json:"system_tokens"`
	ToolSchemaTokens   int      `json:"tool_schema_tokens"`
	ToolsSent          int      `json:"tools_sent"`
	SkillsActive       []string `json:"skills_active"`
}

// CanonicalTurnCall is one backend request. InputTokensCached is the KV-cache
// prefix this call could reuse; PrefillTokPerS is measured over the tokens the
// server actually had to read, so it reads far above the cold rate on a hit.
type CanonicalTurnCall struct {
	Step              int     `json:"step"`
	At                string  `json:"at"`
	WallS             float64 `json:"wall_s"`
	TTFTS             float64 `json:"ttft_s"`
	TokPerS           float64 `json:"tok_per_s"`
	InputTokensLocal  int     `json:"input_tokens_local"`
	InputTokensCached int     `json:"input_tokens_cached"`
	InputTokensNew    int     `json:"input_tokens_new"`
	InputTokens       float64 `json:"input_tokens"`
	OutputTokens      float64 `json:"output_tokens"`
	PrefillTokPerS    float64 `json:"prefill_tok_per_s"`
	// Reported by the backend itself, on backends that report it at all
	// (Anthropic's prefix cache does; a local llama.cpp KV cache does not).
	// Absent means unmeasured — not a miss.
	CacheReadInputTokens     float64 `json:"cache_read_input_tokens"`
	CacheCreationInputTokens float64 `json:"cache_creation_input_tokens"`
}

// CanonicalTurnTool is one tool execution, timed around every return path.
type CanonicalTurnTool struct {
	Step  int     `json:"step"`
	Name  string  `json:"name"`
	WallS float64 `json:"wall_s"`
	OK    bool    `json:"ok"`
	// Absent unless this call actually waited on a human.
	WaitedS float64 `json:"waited_s"`
}

// CanonicalTurnTotals splits the turn's wall time and its token counts. The
// *Local counts come from the client-side estimator and the *Server ones from
// the backend: they use different tokenizers, so a cached/new split is only
// ever valid within one source — never Cached_Server against Local.
type CanonicalTurnTotals struct {
	LLMS  float64 `json:"llm_s"`
	ToolS float64 `json:"tool_s"`
	// Blocked on a human approving a tool. Neither tool nor model cost, so it
	// gets its own line rather than inflating either.
	WaitingOnUserS          float64 `json:"waiting_on_user_s"`
	OverheadS               float64 `json:"overhead_s"`
	InputTokensLocal        int     `json:"input_tokens_local"`
	InputTokensCachedLocal  int     `json:"input_tokens_cached_local"`
	InputTokensNewLocal     int     `json:"input_tokens_new_local"`
	InputTokensServer       int     `json:"input_tokens_server"`
	InputTokensCachedServer int     `json:"input_tokens_cached_server"`
	CacheWriteTokensServer  int     `json:"cache_write_tokens_server"`
	OutputTokensServer      float64 `json:"output_tokens_server"`
}

// CanonicalErrorEvent — terminal failure. Detail is actionable and surfaced
// verbatim. Source is set by whoever synthesized the event when it did not come
// off the wire (e.g. "tui" for a stream that ended with no terminal event).
type CanonicalErrorEvent struct {
	Type   string `json:"type"`
	Detail string `json:"detail"`
	Status int    `json:"status,omitempty"`
	Source string `json:"source,omitempty"`
	// RawDetail is the wire detail when Detail was reworded for the user, kept
	// for the log so the cause is not lost.
	RawDetail string `json:"-"`
}

// CanonicalUnsupportedEvent — a top-level `type` outside the frozen seven, from a
// newer agent talking to this client. Contract §7: surface it visibly, never drop it.
type CanonicalUnsupportedEvent struct {
	EventType string
	Raw       string
}

// CanonicalMalformedEvent — a data frame that could not be parsed as its declared
// type. Surfaced so a broken producer is visible instead of looking like silence.
type CanonicalMalformedEvent struct {
	Payload string
	Reason  string
}

// CanonicalNoticeEvent — something the CLIENT has to say about this run, not a
// wire event. Used when contract negotiation finds the installed agent too old
// for a capability the user is about to want: the alternative is a feature that
// silently never appears, which reads as broken rather than as out of date.
type CanonicalNoticeEvent struct {
	Text string
}

// CanonicalUsageOf decodes a final event's usage object. A missing or unreadable
// usage payload yields the zero value — it is display metadata, not an outcome.
func CanonicalUsageOf(e CanonicalFinalEvent) CanonicalUsage {
	var u CanonicalUsage
	if len(e.Usage) == 0 {
		return u
	}
	var wire usageWire
	if err := json.Unmarshal(e.Usage, &wire); err != nil {
		return CanonicalUsage{}
	}
	u = wire.CanonicalUsage
	if len(wire.Metrics) == 0 {
		return u
	}
	var stats CanonicalTurnStats
	if err := json.Unmarshal(wire.Metrics, &stats); err != nil {
		// The turn's own stats still stand; only the breakdown is lost.
		return u
	}
	u.Metrics = &stats
	return u
}

// CanonicalTerminalType returns "final" or "error" if evt terminates a run, else "".
// Exactly one terminal event ends a `/query` stream (contract §3).
func CanonicalTerminalType(evt interface{}) string {
	switch evt.(type) {
	case CanonicalFinalEvent:
		return CanonicalTypeFinal
	case CanonicalErrorEvent:
		return CanonicalTypeError
	}
	return ""
}
