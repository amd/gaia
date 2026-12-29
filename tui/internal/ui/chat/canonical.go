package chat

import (
	"context"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/client"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/components"
)

// answerTimeout bounds the out-of-band POST that delivers an answer. Short: the
// daemon is local, and a hung answer must not look like a hung agent.
const answerTimeout = 15 * time.Second

// questionFailedMsg reports that an answer never reached the agent.
type questionFailedMsg struct{ err error }

// confirmActionResultMsg reports the outcome of delivering an approve/deny
// decision over the resume-model confirm seam (client.AgentConfirmer). Only
// produced when the triggering event carried a confirm_url — see
// (ChatModel).confirmAction.
type confirmActionResultMsg struct {
	Action   string
	Approved bool
	err      error
}

// modelSwitchRecorder is a transport whose respawned agent must keep a
// confirmed `/model` switch (client.SubprocessClient).
type modelSwitchRecorder interface {
	RecordModelSwitch(model string, claude bool) bool
}

// handleCanonicalEvent renders the canonical `/query` SSE vocabulary — what the
// daemon transport streams. handled is false for anything else, so the legacy
// in-process types (used by the subprocess transport) fall through untouched.
func (m ChatModel) handleCanonicalEvent(evt interface{}) (ChatModel, tea.Cmd, bool) {
	switch e := evt.(type) {
	case event.CanonicalStatusEvent:
		if e.RetractsAnswer {
			// Not narration: dropped, so the next tool call never files it as a note.
			m.buffer = ""
			m.markDirty()
		}
		if e.Skills != nil {
			m.setReportedSkills(e.Skills)
			if e.ModelID == "" && e.Message == "" {
				break
			}
		}
		// The model-state ping (ModelID set) is header metadata, not turn
		// progress — it never touches the activity log. Sent once at agent
		// startup and again after every `/model` switch, so the header always
		// names what the agent actually resolved, never a launch flag's guess.
		if e.ModelID != "" {
			// A change nobody here asked for means the agent process was
			// replaced and came back on a different model. The next message
			// respawns the child after it died (crash, external kill) or after
			// a hard stop — Esc or Ctrl+C pressed again while a stop is
			// pending. A first Esc only asks it to stop and keeps the process.
			// A confirmed `/model` switch is recorded on the client so the
			// respawn keeps it; this notice is for any change that slips past.
			if m.modelID != "" && e.ModelID != m.modelID && !m.awaitingModelSwitch {
				m.messages = append(m.messages, Message{
					Role: RoleStatus,
					Content: "[!] the agent process restarted and reverted to " +
						e.ModelDisplay + " — use /model to switch again.",
				})
			}
			if m.startup.inFlight {
				m.startup.pinged = true
			}
			if m.awaitingModelSwitch {
				m.switchedTo = savedChoice{provider: providerOfBackend(e.ModelBackend), model: e.ModelID}
				// A refused switch sends no ping, so a match is the confirmation.
				if sameModelID(e.ModelID, m.switchTarget) {
					if r, ok := m.client.(modelSwitchRecorder); ok {
						r.RecordModelSwitch(e.ModelID, e.ModelBackend == "claude")
					}
				}
			}
			m.modelID = e.ModelID
			m.modelDisplay = e.ModelDisplay
			m.modelBackend = e.ModelBackend
			m.modelRemote = e.ModelRemote
			// Replaced, not merged: a respawned agent may be another build.
			m.agentVersion = reportedVersion(e.AgentVersion)
			m.gaiaVersion = reportedVersion(e.GaiaVersion)
			// Replaced too: what a respawned build offers is what it says now.
			m.permissionModes = e.PermissionModes
			m.commandsAsk = e.CommandsAsk
			if e.LemonadeReachable != nil {
				m.lemonadeKnown = true
				m.lemonadeUp = *e.LemonadeReachable
				// Fresh evidence, so the one-shot pre-refusal is armed again.
				m.lemonadeDownRefused = false
				m.lemonadeVersion = e.LemonadeVersion
				m.lemonadeBaseURL = e.LemonadeBaseURL
				m.lemonadeStatus = e.LemonadeStatus
				// The agent shows the address without its sign-in part; requests need the user's own setting.
				if lemonade.SignInHidden(e.LemonadeBaseURL) {
					m.lemonadeBaseURL = lemonade.ResolveBaseURL("")
				}
			}
			// Keep the legacy flag in sync — renderClaudeChip is still the
			// pre-first-event fallback (see renderModelChip).
			m.claudeMode = e.ModelBackend == "claude"
			break
		}

		if e.Plan != nil {
			m.updatePlan(planFromWire(e.Plan.Steps, e.Plan.CurrentStep))
		}

		// Kept in the transcript, not the live line, so later progress cannot
		// erase a notice about the turn or what the agent is able to do.
		if e.HistoryCut != nil || e.Level == "warning" {
			m.messages = append(m.messages, Message{
				Role:    RoleStatus,
				Content: truncateRunes(clean(e.Message), narrationMax),
			})
			break
		}

		// Helper progress rides on the step running the helpers; with none open it is an ordinary status.
		if e.Phase == phaseHelpers {
			if m.setHelperProgress(e.Message) {
				break
			}
		} else if e.Phase != "" {
			// A phase report drives the live line and nothing else: it is not
			// narration, so it never lands in the work log.
			m.phase = modelPhase{name: e.Phase, words: e.Words, label: truncateRunes(clean(e.Message), narrationMax)}
			break
		}

		// Bounded on the way in, like every other agent-supplied line the log
		// keeps (see narrate.go). What PRINTS is still laid out to this terminal
		// at render time; this only stops a megabyte of "status" living in the
		// model for the rest of the session.
		if m.warming {
			// A warm-up step, not turn progress: it is the stage's checklist,
			// and the live line while the stage is hidden.
			if msg := strings.TrimSpace(e.Message); msg != "" {
				m.advanceWarmStep(truncateRunes(msg, narrationMax))
				m.setLiveStatus("Getting GAIA ready: " + m.warmStep)
			}
			break
		}
		if msg := userFacingStatus(e.Message); msg != "" {
			m.setLiveStatus(truncateRunes(msg, narrationMax))
		}

	case event.CanonicalTokenEvent:
		m.buffer += e.Delta
		// Deliberately NOT the shared updateViewport tail below: see markDirty.
		// A token is the one event that arrives faster than a person types, and
		// re-rendering the whole transcript for each one is what makes the
		// composer feel dead while an answer streams.
		m.markDirty()
		return m, waitForEvent(m.events), true

	case event.CanonicalToolCallEvent:
		m.stashNarration()
		m.phase = modelPhase{}
		if e.Tool == planTool {
			m.showStages(e.Args)
			break
		}
		wrapped := e.Tool == "call_tool"
		if wrapped {
			var call struct {
				Name      string          `json:"name"`
				Arguments json.RawMessage `json:"arguments"`
			}
			if json.Unmarshal(e.Args, &call) == nil && call.Name != "" && call.Name != e.Tool {
				e.Tool, e.Args, e.Narration = call.Name, call.Arguments, ""
			}
		}
		m.activity = append(m.activity, ActivityItem{
			Kind:        "tool",
			Tool:        e.Tool,
			viaCallTool: wrapped,
			Content:     toolNarration(e.Tool, e.Args, e.Narration),
			Call:        describeCall(e.Tool, e.Args, e.Narration),
			Goal:        m.takeGoal(),
			At:          m.workTime(m.now()),
			RetryKey:    retryKey(e.Tool, e.Args),
			Sources:     callSources(e.Tool, e.Args),
		})

	case event.CanonicalToolResultEvent:
		if e.Tool == "request_user_input" {
			// The native wait can expire before the turn ends or another tool asks for approval.
			m.question = nil
		}
		m.phase = modelPhase{}
		if e.Tool == planTool {
			// Its call drew no row, so there is none to close; a refusal goes to the model.
			break
		}
		// Results carry no arguments. Match on the name sent by the sidecar,
		// but use the inner name for narration, cards and /image open.
		wireTool := e.Tool
		if wireTool == "call_tool" {
			if at := m.openToolIndex(wireTool); at >= 0 && m.activity[at].viaCallTool {
				e.Tool = m.activity[at].Tool
			}
		}
		// Read before the generic failure path: its `error` text is for the model.
		if d, ok := delegationOf(e.Data); ok {
			m.setToolOutputAt(m.closeDelegation(wireTool, d), e)
			break
		}
		outcome, toolErr := event.ToolOutcomeOf(e)
		if e.Render == "" {
			// A tool that draws no card has no surface but its step row, so the
			// failure — usually the only remedy in the whole run — goes there,
			// and the row outlives the turn in the work record (commitWork).
			// Not the bordered panel: the agent often retries and answers
			// anyway, and a panel makes a recovered turn read as failed.
			if outcome == event.ToolOutcomeFailed {
				m.setToolOutputAt(m.setOpenToolOutcome(wireTool, false, failureDetail(e, toolErr)), e)
				break
			}
			m.markToolDone(wireTool, e)
			m.noteCreatedImage(e.Tool, e.Render, e.Data)
			break
		}
		if outcome == event.ToolOutcomeFailed {
			// ToolOutcomeFailed always ticks red here — deliberately overriding
			// ToolOutcome's "Unknown is never a pass" doc comment, but only for
			// this two-state presentation mapping (S3): Succeeded and Unknown
			// both still tick green via markToolDone below.
			// A failed call is the one whose payload a developer most wants.
			m.setToolOutputAt(m.setOpenToolOutcome(wireTool, false, failureDetail(e, toolErr)), e)
			m.messages = append(m.messages, Message{
				Role:    RoleError,
				Content: sanitizeErrorText(composeToolErrorText(e.Tool, toolErr)),
			})
			break
		}
		// The sidecar declared a card, so the card is the result.
		m.markToolDone(wireTool, e)
		m.appendCard(e.Tool, e.Render, e.Data)
		m.noteCreatedImage(e.Tool, e.Render, e.Data)

	case event.CanonicalNeedsInputEvent:
		// The run is parked waiting for this answer, on the stream we are still
		// reading. Put the question up and keep reading — the answer goes back
		// out of band (see answerQuestion) and the same stream resumes.
		m.question = questionFromEvent(e)
		m.question.SetWidth(m.cardWidth())
		m.messages = append(m.messages, Message{
			Role:    RoleStatus,
			Content: "the agent needs an answer to continue",
		})

	case event.CanonicalNeedsConfirmationEvent:
		// Shown once: the modal is the question, and the step it gates records
		// the answer as one word (see awaitApproval) — that row is the durable
		// record, kept in the transcript by commitWork.
		m.stashNarration()
		m.awaitApproval(e.Action)

		cm := components.NewConfirmationModel(e.RunID, e.Action, e.Summary, e.ConfirmURL).
			WithRisk(e.Risk).
			WithRerunQuestion(e.RerunQuestion).
			WithFullSummary(e.FullSummary)
		if m.canRespondToPermission() {
			var scope, changes string
			if !e.NeedsPerson && strings.TrimSpace(e.AlwaysScope) != "" {
				scope = grantShown(e.AlwaysLabel, e.AlwaysScope)
				changes = e.ChangesScope
			}
			cm = cm.WithLiveChannel(e.ConfirmID, scope).WithChangesScope(changes)
		}
		cm.SetModeHint(m.permissionModeHint())
		cm.SetWidth(m.cardWidth())
		m.confirmation = &cm
		// resize() reserves the modal's rows out of the transcript, so the
		// pinned block displaces neither the composer nor the status bar. It
		// has to run BEFORE updateViewport, which lays the transcript out to
		// the height resize just set.
		m.resize()

		// Every confirmation is armed, on its own clock — a long one where the
		// answer can be delivered, a short one where it cannot. Unbounded was
		// the old behaviour and it turned a prompt the user never saw into a
		// turn that could not end. See components.DeliverableConfirmationTimeout.
		cmds := []tea.Cmd{waitForEvent(m.events), cm.TimeoutCmd()}
		return m, tea.Batch(cmds...), true

	case event.CanonicalFinalEvent:
		if m.warming {
			// The warm-up's answer is a sentinel, not something to show.
			m.finishWarmUp(e.Answer)
			return m, nil, true
		}
		usage := event.CanonicalUsageOf(e)
		m.takeFinalContext(e)
		// ttft is the BACKEND's own measurement or nothing — see
		// CanonicalUsage. The client used to stamp it when the first token
		// reached the screen, which on a multi-step turn is the time the agent
		// took to finish deciding, not the model's latency: an 11-step turn
		// printed "2208.3s · ttft 2206.8s".
		ttft := time.Duration(usage.TTFT * float64(time.Second))
		// `answer` is the contract's authoritative field (§4), so it wins over the
		// streamed tokens rather than the other way round — otherwise the view and
		// the transcript pushed back as `context` could disagree. The buffered
		// tokens are the fallback for a sidecar that streams and then sends an
		// empty `final`. Either way the text is replaced, never printed twice.
		content := e.Answer
		if content == "" {
			content = m.buffer
		}
		if content == "" {
			content = m.stashed
		}
		content = StripVerificationScope(content)
		m.buffer = ""
		// Usage is optional. Only an answer, not a switch confirmation, shows
		// that the provider can serve the model and a pending pick can be saved.
		completed := !m.cancelPending && !e.Failed
		if completed && !m.awaitingModelSwitch && strings.TrimSpace(content) != "" {
			delete(m.missingModels, m.modelID)
			m.confirmRelayedSwitch()
		} else if refusal := e.ProviderError; !m.cancelPending && e.Failed && refusal != nil && refusal.StatusCode == 404 && refusal.Model != "" {
			if m.missingModels == nil {
				m.missingModels = make(map[string]bool)
			}
			m.missingModels[refusal.Model] = true
		}
		if completed && m.awaitingModelSwitch && m.switchTarget != "" && sameModelID(m.switchedTo.model, m.switchTarget) {
			m.rememberModel(m.switchedTo)
			if m.startup.inFlight && sameModelID(m.switchTarget, m.startup.model) {
				m.startup.confirmed = true
				m.startup.warmNext = true
				if m.startup.kind == StartupRestore {
					if rest, ok := strings.CutPrefix(content, "Switched to "); ok {
						content = "Restored your last model: " + rest
					} else {
						content = "Restored your last model.\n\n" + content
					}
				}
			}
		}
		active := m.turnElapsed(m.now())
		duration := active
		if m.startup.warmNext {
			// The opening switch's time is the agent starting up, not an answer.
			duration = 0
		}
		// The turn is over, so a confirmation still up is dead — resolved here,
		// before the work is committed, so its step carries the outcome.
		m.resolveConfirmationOnTurnEnd()
		work := append([]ActivityItem(nil), m.activity...)
		if content != "" {
			m.commitAnsweredWork()
		} else {
			m.commitWork()
		}
		// A turn stopped before it said anything ends with an empty final; the
		// "cancelled" line settleTurn adds is the whole story, not a blank bubble.
		if content != "" || !m.cancelPending {
			m.messages = append(m.messages, Message{
				Role:         RoleAssistant,
				Content:      content,
				Rendered:     components.RenderMarkdown(content),
				Duration:     duration,
				TTFT:         ttft,
				TokPerS:      usage.TokPerS,
				InputTokens:  usage.InputTokens,
				CachedTokens: usage.CachedTokens,
				Steps:        usage.Steps,
				ToolsUsed:    usage.ToolsUsed,
				Tokens:       usage.Tokens,
				Metrics:      usage.Metrics,
				Recap:        workRecap(work),
				Deliverables: findDeliverables(work, content, m.queryStart),
				Provenance:   turnProvenance(work, m.turnPlace()),
				FinishedAt:   m.now(),
				CostUSD:      m.turnCostUSD(usage.InputTokens, usage.CachedTokens, usage.Tokens),
				Startup:      m.startup.inFlight && m.startup.confirmed,
			})
			if duration > 0 {
				m.markFinish()
			}
		}
		// One ledger entry per turn, from what the backend reported. A turn
		// with no token counts still counts as a turn — see sessionCost.
		m.cost.add(turnCost{
			duration:  active,
			steps:     usage.Steps,
			tools:     usage.ToolsUsed,
			inTok:     usage.InputTokens,
			outTok:    usage.Tokens,
			cachedTok: usage.CachedTokens,
			measured:  usage.InputTokens > 0 || usage.Tokens > 0,
		})
		m.streaming = false
		m.activity = nil
		// The turn is over, so any question it was waiting on is dead. Leaving
		// the panel up would swallow every keystroke into a question nobody is
		// listening to — the composer becomes unreachable and Esc quits the app.
		m.question = nil
		// A still-pending confirmation was resolved above, before commitWork.
		// This — not doneMsg — is the real settlement point for a daemon-relay
		// turn: nothing below reschedules waitForEvent, so the channel's
		// eventual close is never observed here. A cancelled turn that ends
		// this way (the server's cooperative cancel just produces an ordinary
		// `final` with the "stopped" text) must still clear cancelPending here,
		// or the next Esc/Ctrl+C's guard is stuck failing for the rest of the
		// session (#2901 second-cycle crash).
		// Only a reply the user asked for: not a stopped turn, a /model
		// switch's confirmation, or the hidden warm-up.
		readable := content != "" && !m.cancelPending && !m.awaitingModelSwitch && !m.warming
		m.settleTurn()
		m.updateViewport()
		if readable {
			read, readCmd := m.autoReadAloud(content)
			return read, readCmd, true
		}
		return m, nil, true

	case event.CanonicalErrorEvent:
		m.resolveConfirmationOnTurnEnd()
		m.commitWork()
		m.flushBuffer()
		// The agent is up (it pinged) and refused the opening switch: the
		// failure line says why. An agent that died first shows its own error.
		if m.startup.inFlight && m.startup.pinged {
			m.startup.reason = startupFailureReason(m.startup.provider, m.startup.model, e.Detail)
		} else {
			m.messages = append(m.messages, Message{Role: RoleError, Content: sanitizeErrorText(e.Detail)})
		}
		m.streaming = false
		m.activity = nil
		m.question = nil
		// See the matching comment on CanonicalFinalEvent above — this is the
		// real settlement point, not doneMsg.
		m.settleTurn()
		m.updateViewport()
		return m, nil, true

	case event.CanonicalContextUsageEvent:
		m.takeContextUsage(e)

	case event.CanonicalDraftEvent:
		// The Agent UI's file preview; the tool call that follows says what was written.
	case event.CanonicalSpeedEvent:
		// The Agent UI's speed meter; the TUI shows the measured speed once the answer ends.

	case event.CanonicalUnsupportedEvent:
		// Contract §7: a newer agent's event type is shown, never dropped.
		m.messages = append(m.messages, Message{
			Role:    RoleStatus,
			Content: fmt.Sprintf("unsupported event %q from the agent (update GAIA to render it)", e.EventType),
		})

	case event.CanonicalNoticeEvent:
		m.messages = append(m.messages, Message{Role: RoleStatus, Content: e.Text})

	case event.CanonicalMalformedEvent:
		m.messages = append(m.messages, Message{
			Role:    RoleStatus,
			Content: "unreadable agent event skipped: " + e.Reason,
		})

	default:
		return m, nil, false
	}

	m.updateViewport()
	return m, waitForEvent(m.events), true
}

// questionFromEvent builds the picker from the wire event.
func questionFromEvent(e event.CanonicalNeedsInputEvent) *components.QuestionModel {
	opts := make([]components.QuestionOption, 0, len(e.Options))
	for _, o := range e.Options {
		label := o.Label
		if label == "" {
			label = o.Value
		}
		opts = append(opts, components.QuestionOption{
			Value:       o.Value,
			Label:       label,
			Description: o.Description,
		})
	}
	question := strings.TrimSpace(e.Question)
	if question == "" {
		question = "The agent needs an answer to continue."
	}
	q := components.NewQuestionModel(e.RequestID, question, opts, e.AllowFreeText, e.Sensitive)
	return &q
}

// answerQuestion delivers the answer on the transport's out-of-band seam.
//
// A transport with no Respond is a real dead end for the user — the agent is
// waiting on something this client structurally cannot send — so it says so
// rather than dropping the keystroke.
func (m ChatModel) answerQuestion(requestID, value string) tea.Cmd {
	responder, ok := m.client.(client.AgentResponder)
	if !ok {
		return func() tea.Msg {
			return questionFailedMsg{err: fmt.Errorf(
				"this agent connection cannot answer questions mid-run; " +
					"relaunch the agent through the GAIA daemon transport")}
		}
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), answerTimeout)
		defer cancel()
		if err := responder.Respond(ctx, requestID, value); err != nil {
			return questionFailedMsg{err: err}
		}
		return nil
	}
}

// resolveConfirmationOnTurnEnd clears a still-pending confirmation when the
// run's own terminal event gets there first — for a stateless sidecar,
// `needs_confirmation` is immediately followed, in the same stream read, by a
// synthesized `final` refusal (docs/spec/agent-ui-query-sse-contract.md §5).
// Leaving the modal up would trap every keystroke in a decision that can no
// longer change anything — the composer becomes unreachable, exactly the bug m.question=nil already
// fixes for a mid-run question. The gated step's row is the durable record of
// what happened.
func (m *ChatModel) resolveConfirmationOnTurnEnd() {
	if m.confirmation == nil {
		return
	}
	if m.confirmation.Pending() {
		m.recordApproval(m.confirmation.Action(), "denied — the run ended first", false)
	}
	m.confirmation = nil
}

// canRespondToPermission reports whether this transport can carry a decision
// back to an agent that is still parked on the prompt.
func (m ChatModel) canRespondToPermission() bool {
	if _, ok := m.client.(client.ToolPermissionResponder); !ok {
		return false
	}
	return livePermissionsAvailable(m.client)
}

// livePermissionsAvailable asks a transport whose support depends on its peer —
// the daemon relay reaches agents that do and do not serve the routes. One that
// does not report is taken as able: the stdio child always has its channel.
func livePermissionsAvailable(c client.AgentClient) bool {
	if r, ok := c.(client.LivePermissionReporter); ok {
		return r.SupportsLivePermissions()
	}
	return true
}

// resolveConfirmationDecision records a confirmation's outcome — from a
// keypress or the auto-deny — on the step it gated, then delivers it on
// whichever seam the transport offers.
//
// Two seams exist and they are not interchangeable. The LIVE one
// (ToolPermissionResponder) reaches an agent thread still blocked on the
// prompt; the resume-model one (confirm_url) reaches a run that already
// stopped. Neither present means the modal only ever recorded intent, and the
// outcome line has to say so rather than imply the tool ran.
func (m ChatModel) resolveConfirmationDecision(msg components.ConfirmationDecidedMsg) (tea.Model, tea.Cmd) {
	outcome, approved := confirmationOutcomeText(msg)
	m.recordApproval(msg.Action, outcome, approved)
	m.confirmation = nil
	m.updateViewport()

	if msg.Deliverable {
		return m, m.respondToolPermission(msg)
	}
	if msg.ConfirmURL == "" {
		// No channel to deliver a decision to, so there is nothing further to
		// do — recording the outcome above is the whole job.
		return m, nil
	}
	return m, m.confirmAction(msg.RunID, msg.Action, msg.Approved)
}

// respondToolPermission hands the decision to the live control channel. The
// agent is blocked waiting for exactly this, so a failure here strands the run
// — it is surfaced, never swallowed.
func (m ChatModel) respondToolPermission(msg components.ConfirmationDecidedMsg) tea.Cmd {
	responder, ok := m.client.(client.ToolPermissionResponder)
	if !ok {
		return func() tea.Msg {
			return confirmActionResultMsg{Action: msg.Action, Approved: msg.Approved, err: fmt.Errorf(
				"this agent connection cannot deliver a permission decision")}
		}
	}
	decision := client.PermissionDeny
	switch {
	case msg.TimedOut:
		// Said as a timeout, so the agent does not tell the user they refused.
		decision = client.PermissionTimeout
	case msg.Always && msg.AlwaysChanges:
		decision = client.PermissionAlwaysChanges
	case msg.Always:
		decision = client.PermissionAlways
	case msg.Approved:
		decision = client.PermissionAllow
	}
	return func() tea.Msg {
		err := responder.RespondToolPermission(msg.ConfirmID, decision)
		return confirmActionResultMsg{Action: msg.Action, Approved: msg.Approved, err: err}
	}
}

// grantShown is what an "always" answer grants, for one line of the card: the
// agent's wording when it sent one, and a multi-line command by its first line
// and "…", as the card above it already shows every line. gaiacpp writes a
// line break in a grant as [U+000A].
func grantShown(label, scope string) string {
	shown := label
	if shown == "" {
		shown = scope
	}
	shown = strings.ReplaceAll(shown, "[U+000A]", "\n")
	if first, _, multi := strings.Cut(shown, "\n"); multi {
		return strings.TrimRight(first, " \t\r") + " …"
	}
	return shown
}

// confirmationOutcomeText is the outcome recorded on a confirmed step — a word
// where a word is the whole truth. Never claims delivery that cannot happen:
// an approval with no channel says nothing was sent, not "approved" — see
// ConfirmationModel's doc comment for why (ui/oneshot.go's writeWithheld
// already draws this line for the one-shot surface; this is the same rule
// applied here).
func confirmationOutcomeText(msg components.ConfirmationDecidedMsg) (text string, success bool) {
	switch {
	case msg.TimedOut:
		return "not answered in " + components.HumanTimeout(msg.Timeout) +
			" — skipped, and the agent was told it timed out", false
	case msg.AlwaysChanges:
		return "approved this session — '" + clean(msg.AlwaysScope) + "'", true
	case msg.Always:
		if msg.AlwaysScope == "desktop app control in this chat" {
			return "desktop access allowed for this chat", true
		}
		return "approved — '" + clean(msg.AlwaysScope) + "' won't ask again this session", true
	case msg.Approved && (msg.Deliverable || msg.ConfirmURL != ""):
		return "approved", true
	case msg.Approved:
		return "approved, but not sent — no approval channel", false
	default:
		return "declined by you", false
	}
}

// confirmAction delivers the user's decision on the transport's out-of-band
// confirm seam. Only reachable when the triggering event carried a
// confirm_url — the resume model (spec §5). No shipped sidecar sets that
// field today, so this path exists for forward compatibility; see
// ConfirmationModel's doc comment for the full picture.
func (m ChatModel) confirmAction(runID, action string, approved bool) tea.Cmd {
	confirmer, ok := m.client.(client.AgentConfirmer)
	if !ok {
		return func() tea.Msg {
			return confirmActionResultMsg{Action: action, Approved: approved, err: fmt.Errorf(
				"this agent connection cannot deliver a confirmation decision; " +
					"relaunch the agent through the GAIA daemon transport")}
		}
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), answerTimeout)
		defer cancel()
		err := confirmer.Confirm(ctx, runID, approved)
		return confirmActionResultMsg{Action: action, Approved: approved, err: err}
	}
}

// markToolDone closes out the activity line opened by the matching tool_call,
// and hangs one `└` outcome line under it.
//
// The canonical tool_result carries no success flag, so the agent's own
// {"ok": bool} / {"success": bool} convention is read out of `data` when present;
// absent that, a delivered result counts as completed. The FULL result belongs
// to the render card in the transcript — this line only says it came back, how
// much of it, and how long it took.
func (m *ChatModel) markToolDone(wireTool string, e event.CanonicalToolResultEvent) {
	var ok bool
	var detail string
	if verb := computerVerb(e.Tool); verb != "" {
		ok, detail = computerOutcome(verb, e.Data)
	} else {
		ok, detail = toolResultSucceeded(e.Data), toolResultDetail(e)
	}
	at := m.setOpenToolOutcome(wireTool, ok, detail)
	m.planToolFinished(e.Tool, ok)
	m.setToolOutputAt(at, e)
}

// setToolOutputAt records what a result says about the call it closed: when it
// ended, how many lines of output came back, and where an edit landed. The raw
// payload is never kept here — it is in the trace.
//
// Indexed rather than searched: with two calls open at once, a search for "the
// last open line" attaches one call's result to the other.
func (m *ChatModel) setToolOutputAt(at int, e event.CanonicalToolResultEvent) {
	if at < 0 || at >= len(m.activity) {
		return
	}
	item := &m.activity[at]
	item.End = m.workTime(m.now())
	item.OutLines = outputLines(e.Data)
	if item.Tool == "pc_app" && item.Success != nil && !*item.Success {
		data := decodeObject(e.Data)
		item.DesktopUnconfirmed = data["unconfirmed_change"] == true
		switch stringOf(data["error"]) {
		case "Cannot verify the paused Calculator state. No buttons clicked.",
			"The user is active. Pause until they ask to resume.",
			"The user resumed control. Recheck the target when idle.",
			"User input interrupted the action. Check the current app and result before continuing. Do not replay a previous action.":
			item.DesktopPaused = true
		}
	}
	item.Sources = append(item.Sources, resultSources(item.Tool, e.Data)...)
	if c := item.Call.Change; c != nil && !c.Created && item.Success != nil && *item.Success {
		c.StartLine = locateEdit(c)
	}
}

// failureDetail is the `└` line for a tool the render-domain classifier judged
// failed. The tool's own error message is the most actionable thing available,
// so it wins over anything composed from the payload.
func failureDetail(e event.CanonicalToolResultEvent, te event.ToolError) string {
	head := "failed"
	if te.Code != "" {
		head += " — " + te.Code
	}
	// clean, not firstLine: the log wraps now, and a tool's error message puts
	// the remedy on its second line as often as not.
	if msg := shortenPaths(clean(te.Message)); msg != "" {
		return truncateRunes(head+": "+msg, detailMax)
	}
	if computerVerb(e.Tool) != "" {
		return "Desktop action failed"
	}
	if detail := toolResultDetail(e); detail != "" && !isBareStatusWord(detail) {
		return truncateRunes(head+": "+detail, detailMax)
	}
	return head
}

func (m *ChatModel) openToolIndex(tool string) int {
	for i := len(m.activity) - 1; i >= 0; i-- {
		item := &m.activity[i]
		if item.Kind != "tool" || item.Done {
			continue
		}
		name := item.Tool
		if item.viaCallTool {
			name = "call_tool"
		}
		if tool == "" || name == tool || name == "" {
			return i
		}
	}
	return -1
}

// setOpenToolOutcome closes out the activity line opened by the matching
// tool_call with an explicit success value and its outcome line. Shared by
// markToolDone (which derives success from toolResultSucceeded) and the
// failed-render path in handleCanonicalEvent (which must not: that classifier
// trusts the sidecar's `success: true` even when the tool's own nested result
// says otherwise).
//
// Returns the index of the item it closed, so a caller with more to attach to
// the SAME line does not have to re-derive which one that was.
func (m *ChatModel) setOpenToolOutcome(tool string, success bool, detail string) int {
	if at := m.openToolIndex(tool); at >= 0 {
		item := &m.activity[at]
		item.Done = true
		item.Success = &success
		item.Detail = detail
		return at
	}

	// A result with no matching call still has to be visible.
	m.activity = append(m.activity, ActivityItem{
		Kind:    "tool",
		Tool:    tool,
		Content: toolNarration(tool, nil, ""),
		Detail:  detail,
		Done:    true,
		Success: &success,
	})
	return len(m.activity) - 1
}

// composeToolErrorText builds the RoleError text for a failed render tool:
// the tool name, the error's machine-readable Code when present, then the
// tool's own message verbatim. Kept chat-local rather than shared with
// ui.writeToolError (D1): package ui imports ui/chat (app.go:19), so the
// reverse import would be a cycle.
func composeToolErrorText(tool string, te event.ToolError) string {
	head := tool + " failed"
	if te.Code != "" {
		head += " — " + te.Code
	}
	message := strings.TrimRight(te.Message, "\n")
	if message == "" {
		return head + " (the tool reported no detail)"
	}
	return head + ": " + message
}

func toolResultSucceeded(data json.RawMessage) bool {
	if len(data) == 0 {
		return true
	}
	var probe struct {
		OK            *bool  `json:"ok"`
		Success       *bool  `json:"success"`
		ReturnCode    *int   `json:"return_code"`
		ExpectedExit  string `json:"expected_exit"`
		CommandOutput *struct {
			ReturnCode   *int   `json:"return_code"`
			ExpectedExit string `json:"expected_exit"`
		} `json:"command_output"`
	}
	if err := json.Unmarshal(data, &probe); err != nil {
		return true
	}
	if probe.OK != nil && !*probe.OK || probe.Success != nil && !*probe.Success {
		return false
	}
	// The exit code is the command's own verdict, so pytest exiting 2 is a
	// failed step — unless the tool named it an answer (grep's 1: no match).
	if rc := probe.ReturnCode; rc != nil && *rc != 0 && probe.ExpectedExit == "" {
		return false
	}
	if co := probe.CommandOutput; co != nil && co.ReturnCode != nil && *co.ReturnCode != 0 && co.ExpectedExit == "" {
		return false
	}
	return true
}

// The desktop server's startup line otherwise becomes the first lookup's title.
var desktopReadyStatus = regexp.MustCompile(`^Connected to MCP server 'gaia-computer' with [1-9][0-9]* tools$`)
var stepCounterStatus = regexp.MustCompile(`^Step [0-9]+(?:/| of )[0-9]+$`)

// userFacingStatus keeps only what a person watching the turn can act on, and
// rewrites agent-loop vocabulary into it. Returns "" for noise.
//
// Dropped: the model name (identical on every message of every turn), the step
// counter (a loop bound, not progress), and bare "Thinking" (the spinner
// already says that).
func userFacingStatus(raw string) string {
	msg := strings.TrimSpace(raw)
	switch {
	case msg == "":
		return ""
	case msg == "Thinking", msg == "ERROR RECOVERY: Handling previous error":
		return ""
	case strings.HasPrefix(msg, "Processing with "):
		return ""
	case stepCounterStatus.MatchString(msg), desktopReadyStatus.MatchString(msg):
		return ""
	case strings.HasPrefix(msg, "Completed in "):
		return ""
	}
	return msg
}

// setLiveStatus places a stage line in the work log without letting stages pile
// up. Three cases, in the order the loop meets them:
//
//   - The same words as the stage already showing: nothing happened that the
//     user can see, so nothing is added. The gaia sidecar re-sends "Working out
//     how to answer" once per agent-loop step; unfiltered, one turn spent three
//     of its six log lines saying it.
//   - A new stage with no completed work since the last one: replaces it. Two
//     stages back to back are one stage changing, not two things done — unless
//     it returns to the stage standing before that work, in which case the
//     passing line is dropped. A plan run re-announces "Following the plan to
//     …" after each step's own status; replacing printed it once per tool call.
//   - A new stage after a tool ran: its own line. The tool is evidence of work,
//     and this is genuinely the next thing.
func (m *ChatModel) setLiveStatus(msg string) {
	// Placeholder goals ("objective", "Following the plan to <the whole
	// request>", "Plan: a → b") describe the harness, not the work (#5089).
	if isTemplateGoal(msg) {
		return
	}
	m.goalFresh = true
	sawWork := false

	for i := len(m.activity) - 1; i >= 0; i-- {
		switch m.activity[i].Kind {
		case "tool", "confirm":
			sawWork = true
		case "status":
			if m.activity[i].Content == msg {
				return
			}
			if sawWork {
				m.activity = append(m.activity, ActivityItem{Kind: "status", Content: msg})
				return
			}
			if m.standingStageBefore(i) == msg {
				m.activity = append(m.activity[:i], m.activity[i+1:]...)
				return
			}
			m.activity[i].Content = msg
			return
		}
	}
	m.activity = append(m.activity, ActivityItem{Kind: "status", Content: msg})
}

// standingStageBefore is the last stage line before index i, or "" when none.
func (m *ChatModel) standingStageBefore(i int) string {
	for j := i - 1; j >= 0; j-- {
		if m.activity[j].Kind == "status" {
			return m.activity[j].Content
		}
	}
	return ""
}
