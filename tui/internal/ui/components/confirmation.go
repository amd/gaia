package components

import (
	"encoding/json"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/textutil"
	"github.com/amd/gaia/tui/internal/ui/theme"
)

// RiskTier classifies a confirmation-gated action for the badge on the modal.
//
// Only Write and Destructive are ever reachable from a live
// event.CanonicalNeedsConfirmationEvent: a `read` tool never asks for
// confirmation in the first place (nothing to gate), and a tool the sidecar
// refuses outright is a governance BLOCK, which rides the canonical `error`
// event, not `needs_confirmation` (spec §6.2, `policy_alert` -> `error`). Read
// and Denied are still real, tested values — this is a complete, reusable
// classification, not one trimmed to fit only what the wire happens to send
// today.
type RiskTier int

const (
	RiskRead RiskTier = iota
	RiskWrite
	RiskDestructive
	RiskDenied
	// RiskExecute runs code GAIA cannot see into — tests, scripts, a program it
	// has no table entry for. Not DESTRUCTIVE: nothing about `pytest` deletes
	// anything, and saying so is what trains people to wave the real one through.
	RiskExecute
	// RiskAccess lets GAIA into one more file or folder. The call that raised
	// it is as often a read as a write, so the card claims neither.
	RiskAccess
)

// riskFromWire maps the agent's `risk` field onto a tier. The agent reads the
// command; this client only knows the tool name, so the agent's word wins.
var riskFromWire = map[string]RiskTier{
	"read":        RiskRead,
	"write":       RiskWrite,
	"execute":     RiskExecute,
	"destructive": RiskDestructive,
}

var (
	badgeReadStyle = lipgloss.NewStyle().Bold(true).
			Foreground(theme.OnFill).Background(theme.AccentFillBG).Padding(0, 1)
	badgeWriteStyle = lipgloss.NewStyle().Bold(true).
			Foreground(theme.OnFill).Background(theme.InfoFillBG).Padding(0, 1)
	badgeDestructiveStyle = lipgloss.NewStyle().Bold(true).
				Foreground(theme.OnFill).Background(theme.DangerFillBG).Padding(0, 1)
	badgeDeniedStyle = lipgloss.NewStyle().Bold(true).
				Foreground(theme.OnSurface).Background(theme.SurfaceBG).Padding(0, 1)
	badgeExecuteStyle = lipgloss.NewStyle().Bold(true).
				Foreground(theme.OnFill).Background(theme.WarnFillBG).Padding(0, 1)
)

// Badge is the short label shown on the modal. Colour is decoration only —
// each tier's word is also distinct, so the badge is legible with colour
// stripped (the same accessibility rule components.QuestionModel documents).
func (t RiskTier) Badge() string {
	switch t {
	case RiskRead:
		return badgeReadStyle.Render("READ")
	case RiskWrite:
		return badgeWriteStyle.Render("WRITE")
	case RiskDestructive:
		return badgeDestructiveStyle.Render("DESTRUCTIVE")
	case RiskExecute:
		return badgeExecuteStyle.Render("RUNS CODE")
	case RiskAccess:
		return badgeReadStyle.Render("ACCESS")
	case RiskDenied:
		return badgeDeniedStyle.Render("BLOCKED")
	default:
		return badgeDeniedStyle.Render("UNKNOWN")
	}
}

// confirmationRiskTiers classifies every gated tool this client knows about.
//
// The first group is the flagship's engineering-mode tools. The second is the
// base set every agent gates
// (agent.TOOLS_REQUIRING_CONFIRMATION in src/gaia/agents/base/agent.py) plus
// the flagship's own two. Left unlisted they all fell through to the cautious
// default and rendered "DESTRUCTIVE" — including a `pwd`. A badge that says
// DESTRUCTIVE for everything says nothing, and crying wolf on the safe calls
// is what makes the loud one ignorable.
//
// The shell and code runners default to Destructive because their name
// genuinely does not bound what they do: `run_shell_command` is `pwd` on one
// call and `rm -rf` on the next, `run_python` a groupby or a shutil.rmtree.
// That guess only stands for an agent too old to say what the call does — a
// current one sends `risk`, and WithRisk replaces the guess with it. The file
// writers and CLI setup are Write — scoped, and visible afterwards.
var confirmationRiskTiers = map[string]RiskTier{
	"share_engineering_context":  RiskWrite,
	"append_engineering_context": RiskWrite,
	"approve_engineering_code":   RiskWrite,
	"start_gaia_fix":             RiskWrite,
	"open_engineering_app":       RiskWrite,
	"revoke_engineering_context": RiskWrite,
	"send_now":                   RiskWrite,
	"send_draft":                 RiskWrite,
	"forward_message":            RiskWrite,
	"reply_to_message":           RiskWrite,
	"update_draft":               RiskWrite,
	"discard_draft":              RiskDestructive,
	// The flagship's send-email skill, under its namespaced names.
	"send-email/send_now":         RiskWrite,
	"send-email/send_draft":       RiskWrite,
	"send-email/forward_message":  RiskWrite,
	"send-email/reply_to_message": RiskWrite,
	"send-email/update_draft":     RiskWrite,
	"send-email/discard_draft":    RiskDestructive,

	"run_shell_command":        RiskDestructive,
	"wait_for_condition":       RiskDestructive,
	"run_python":               RiskDestructive,
	"execute_python_file":      RiskDestructive,
	"install_cli":              RiskWrite,
	"sign_in_cli":              RiskWrite,
	"notify_desktop":           RiskWrite,
	"write_file":               RiskWrite,
	"write_python_file":        RiskWrite,
	"edit_file":                RiskWrite,
	"edit_python_file":         RiskWrite,
	"write_markdown_file":      RiskWrite,
	"replace_function":         RiskWrite,
	"update_gaia_md":           RiskWrite,
	"bookmark":                 RiskWrite,
	"create_table":             RiskWrite,
	"insert_data":              RiskWrite,
	"drop_table":               RiskDestructive,
	"run_skill_tool":           RiskDestructive,
	"review_skill_suggestion":  RiskWrite,
	"dismiss_skill_suggestion": RiskWrite,
	"undo_skill_changes":       RiskWrite,
	"capture_skill":            RiskWrite,
	"install_skill":            RiskWrite,
	"remove_skill":             RiskWrite,
	// Erases every memory and past conversation; nothing brings them back.
	"forget_everything": RiskDestructive,
	// Private data on screen or clipboard, or a page in the user's own browser.
	"read_clipboard":       RiskRead,
	"list_windows":         RiskRead,
	"write_clipboard":      RiskWrite,
	"open_url":             RiskWrite,
	"search_documentation": RiskExecute,
	// gaiacpp's names for its gated tools.
	"bash_execute":           RiskDestructive,
	"file_write":             RiskWrite,
	"write_files":            RiskWrite,
	"file_edit":              RiskWrite,
	"generate_image":         RiskWrite,
	"edit_image":             RiskWrite,
	"upscale_image":          RiskWrite,
	"generate_3d_model":      RiskWrite,
	"generate_music":         RiskWrite,
	"text_to_speech":         RiskWrite,
	"dictate_document":       RiskWrite,
	"transcribe_media":       RiskWrite,
	"refine_transcript":      RiskWrite,
	"analyze_transcript":     RiskWrite,
	"export_transcript":      RiskWrite,
	"generate_sound_effect":  RiskWrite,
	"take_screenshot":        RiskWrite,
	"add_watch_directory":    RiskRead,
	"download_file":          RiskWrite,
	"web_fetch":              RiskWrite,
	"browser_login":          RiskWrite,
	"browser_open":           RiskWrite,
	"browser_snapshot":       RiskWrite,
	"browser_browse":         RiskWrite,
	"browser_click":          RiskWrite,
	"browser_type":           RiskWrite,
	"browser_upload":         RiskWrite,
	"browser_wait_for_login": RiskWrite,
	"forget":                 RiskDestructive,
	"update_memory":          RiskWrite,
	"remember":               RiskWrite,
	"git_status":             RiskExecute,
	"git_diff":               RiskExecute,
	"git_log":                RiskExecute,
	"git_show":               RiskExecute,
	"create_automation":      RiskWrite,
	"edit_automation":        RiskWrite,
	"pause_automation":       RiskWrite,
	"resume_automation":      RiskWrite,
	"remove_automation":      RiskDestructive,
	// Not a tool: PathValidator asking to widen this session's scope by one path (reads and changes).
	"allow_path_access": RiskAccess,
	// Not a tool: the agent asking whether to read this folder's CLAUDE.md, AGENTS.md and skills.
	"trust_project_folder": RiskWrite,
}

// actionTitles is the question the prompt asks, in words. The tool name is the
// machine's handle, not the user's: "Confirm: run_shell_command" above a body
// saying "Run 'run_shell_command' with command=…" asked the same thing twice
// before showing the one thing that mattered.
var actionTitles = map[string]string{
	"run_shell_command":          "Run this command?",
	"run_cli_command":            "Run this command?",
	"wait_for_condition":         "Poll with this command?",
	"run_python":                 "Run this Python code?",
	"execute_python_file":        "Run this Python file?",
	"write_file":                 "Write this file?",
	"write_python_file":          "Write this file?",
	"write_markdown_file":        "Write this file?",
	"edit_file":                  "Edit this file?",
	"edit_python_file":           "Edit this file?",
	"replace_function":           "Edit this file?",
	"update_gaia_md":             "Update GAIA.md?",
	"bookmark":                   "Read or change saved file and folder paths?",
	"create_table":               "Create a saved table for future chats?",
	"insert_data":                "Add rows to a saved table?",
	"drop_table":                 "Permanently delete a saved table?",
	"run_skill_tool":             "Run this installed skill's Python code with your account permissions?",
	"review_skill_suggestion":    "Review this skill correction?",
	"dismiss_skill_suggestion":   "Dismiss this skill correction?",
	"undo_skill_changes":         "Undo learned changes to this skill?",
	"capture_skill":              "Save this skill for future chats?",
	"install_skill":              "Install this skill?",
	"sign_in_cli":                "Sign in to GitHub CLI on this computer?",
	"install_cli":                "Install this command line tool?",
	"remove_skill":               "Remove this skill?",
	"forget_everything":          "Erase all of GAIA's memory?",
	"read_clipboard":             "Share clipboard text with the chat model?",
	"share_engineering_context":  "Share this snapshot with the coding app?",
	"append_engineering_context": "Share this update with the coding app?",
	"approve_engineering_code":   "Approve coding in this worktree?",
	"open_engineering_app":       "Open the coding app?",
	"revoke_engineering_context": "Revoke access to the snapshot?",
	"start_gaia_fix":             "Start a coding agent in a new worktree?",
	"notify_desktop":             "Show a desktop notification?",
	"write_clipboard":            "Replace your clipboard?",
	"list_windows":               "Share window titles with the chat model?",
	"open_url":                   "Open this page in your browser?",
	"search_documentation":       "Search documentation online?",
	"allow_path_access":          "Allow access to this location?",
	"trust_project_folder":       "Trust this folder's instructions and skills?",
	"continue_long_turn":         "Keep going?",
	"send_now":                   "Send this email?",
	"send_draft":                 "Send this email?",
	"reply_to_message":           "Send this reply?",
	"forward_message":            "Forward this email?",
	"discard_draft":              "Delete this draft?",
	"update_draft":               "Change this draft?",

	// gaiacpp's names for its gated tools.
	"bash_execute":           "Run this command?",
	"file_write":             "Write this file?",
	"write_files":            "Save these new files?",
	"file_edit":              "Edit this file?",
	"take_screenshot":        "Take a screenshot?",
	"generate_image":         "Create this image?",
	"edit_image":             "Edit a copy of this image?",
	"upscale_image":          "Upscale a copy of this image?",
	"generate_3d_model":      "Create and save a 3D model from this image?",
	"generate_music":         "Create and save this music?",
	"text_to_speech":         "Record and save this speech?",
	"dictate_document":       "Read this document and save a recording?",
	"transcribe_media":       "Transcribe this recording and save the timings?",
	"refine_transcript":      "Send the transcript to the chat model and save a refined copy?",
	"analyze_transcript":     "Send the transcript to the chat model and save a report?",
	"export_transcript":      "Export the transcript?",
	"generate_sound_effect":  "Create and save this sound effect?",
	"forget":                 "Forget this memory?",
	"update_memory":          "Change this memory?",
	"remember":               "Save this to memory?",
	"git_status":             "Run git in this repository?",
	"git_diff":               "Run git in this repository?",
	"git_log":                "Run git in this repository?",
	"git_show":               "Run git in this repository?",
	"add_watch_directory":    "Keep this folder indexed?",
	"download_file":          "Download this file?",
	"web_fetch":              "Open this web page?",
	"browser_login":          "Open a browser window and save your sign-in?",
	"browser_open":           "Open this page in GAIA Browser?",
	"browser_snapshot":       "Read this page in GAIA Browser?",
	"browser_browse":         "Browse pages with GAIA Browser?",
	"browser_click":          "Click this item in GAIA Browser?",
	"browser_type":           "Type into GAIA Browser?",
	"browser_upload":         "Upload files in GAIA Browser?",
	"browser_wait_for_login": "Open this sign-in page in GAIA Browser?",
	"create_automation":      "Create this automation?",
	"edit_automation":        "Change this automation?",
	"pause_automation":       "Pause this automation?",
	"resume_automation":      "Resume this automation?",
	"remove_automation":      "Remove this automation?",

	"send-email/send_now":         "Send this email?",
	"send-email/send_draft":       "Send this email?",
	"send-email/reply_to_message": "Send this reply?",
	"send-email/forward_message":  "Forward this email?",
	"send-email/discard_draft":    "Delete this draft?",
	"send-email/update_draft":     "Change this draft?",
}

// approveLabels names what y grants for a prompt whose yes outlasts the call.
var approveLabels = map[string]string{
	// Saved for the folder, so later sessions there are not asked again.
	"trust_project_folder": "trust this folder",
}

// ActionTitle is the prompt's question for a gated action.
func ActionTitle(action string) string {
	if title, ok := actionTitles[action]; ok {
		return title
	}
	// A connector's tools are named at runtime; the body shows the call.
	if strings.HasPrefix(action, "mcp_") {
		return "Use this connector tool?"
	}
	return "Allow " + strings.ReplaceAll(action, "_", " ") + "?"
}

// unboundedRiskActions are tiered Destructive because their name does not bound
// what they do — NOT because the call in front of the user is destructive.
// The value names what the user is approving, and whether it reads as a command
// or as code decides which text on screen the warning points at.
var unboundedRiskActions = map[string]string{
	"run_shell_command":   "command",
	"bash_execute":        "command",
	"wait_for_condition":  "command",
	"run_python":          "code",
	"execute_python_file": "code",
}

// destructiveWarning is the sentence shown beneath a RiskDestructive summary.
//
// Two different claims were hiding under one tier. forget_everything IS
// destructive, by name. run_shell_command is not: it is *unbounded* — `pwd` on
// one call and `rm -rf` on the next — which is exactly why it is tiered
// cautiously (see confirmationRiskTiers). Telling someone that `pwd` "is a
// destructive action and may not be reversible" is false, and a warning a user
// has learned is false on the safe calls is the warning they will dismiss
// without reading on the dangerous one.
//
// So the unbounded case says the true thing instead, and points at the one
// piece of information that actually settles it: the command, already on screen
// directly above this line.
func destructiveWarning(action string, fromAgent bool) string {
	if fromAgent {
		return "This deletes or discards data and may not be reversible."
	}
	switch unboundedRiskActions[action] {
	case "command":
		return "A shell command can read, change, or delete anything you can — " +
			"check the command above before approving."
	case "code":
		return "Python code can read, change, or delete anything you can — " +
			"check the code above before approving."
	}
	return "This is a destructive action and may not be reversible."
}

// ClassifyActionRisk returns the risk tier for a confirmation-gated action
// name. An action this client has never heard of still made the sidecar ask
// for confirmation, so it defaults to the MORE cautious tier — failing open to
// Write would understate a risk this build simply does not recognize yet.
func ClassifyActionRisk(action string) RiskTier {
	if tier, ok := confirmationRiskTiers[action]; ok {
		return tier
	}
	return RiskDestructive
}

// ConfirmState is where a confirmation sits in its state machine:
// pending -> approved / always / denied / timed-out. Once resolved it stays
// resolved — see ConfirmationModel.Update.
type ConfirmState int

const (
	ConfirmationPending ConfirmState = iota
	ConfirmationApproved
	ConfirmationDenied
	ConfirmationTimedOut
	// ConfirmationAlways is approve-and-stop-asking. Kept distinct from
	// ConfirmationApproved because the two grant different things and the
	// transcript has to be able to say which one the user chose.
	ConfirmationAlways
	// ConfirmationEveryChat keeps the answer for this skill action in every chat.
	ConfirmationEveryChat
	// ConfirmationAlwaysChanges stops asking about every change in changesScope.
	ConfirmationAlwaysChanges
)

// ConfirmationTimeout is how long an UNDELIVERABLE confirmation waits before
// auto-denying.
//
// It applies only where the answer has nowhere to go: a stateless sidecar ends
// the run with its own refusal within the same stream read the
// `needs_confirmation` event arrived on, so the modal there is a record of
// intent, not a live question, and letting it expire costs nothing.
//
// A person reading "run `rm -rf build`?" and deciding routinely takes longer
// than 30s, so a deliverable prompt gets DeliverableConfirmationTimeout
// instead: a prompt that silently denies under someone loses work they were in
// the middle of approving. Deny stays the default wherever a timeout applies —
// expiry never approves.
const ConfirmationTimeout = 30 * time.Second

// DeliverableConfirmationTimeout bounds a prompt the agent is genuinely parked
// on. It is long because a real decision is slow, and it is FINITE because the
// alternative is worse than either answer.
//
// This used to be "no timeout at all", and the reasoning was half right: 30s
// does steal decisions. But unbounded turned one missed prompt into a hang
// nobody could end — measured at 442s of spinner before the user pressed Esc
// out of it. An agent blocked forever on a question is not a safer state than
// a denied one; it is the state where the user cannot tell a prompt from a
// crash. Ten minutes is longer than any real decision and short enough that
// the turn always ends on its own, saying why.
const DeliverableConfirmationTimeout = 10 * time.Minute

// ConfirmationTimeoutMsg is the client-side auto-deny tick for one
// confirmation. Seq names the prompt it was armed for: one run asks many
// times, so RunID alone let an earlier prompt's timer deny a later one.
type ConfirmationTimeoutMsg struct {
	RunID string
	Seq   uint64
}

// confirmationSeq numbers every prompt this process builds; zero is never issued.
var confirmationSeq atomic.Uint64

// ExpiryMsg is the message this prompt's own timer delivers when it expires.
func (m ConfirmationModel) ExpiryMsg() ConfirmationTimeoutMsg {
	return ConfirmationTimeoutMsg{RunID: m.runID, Seq: m.seq}
}

func startConfirmationTimeoutIn(msg ConfirmationTimeoutMsg, after time.Duration) tea.Cmd {
	return tea.Tick(after, func(time.Time) tea.Msg { return msg })
}

// TimeoutCmd arms this confirmation's auto-deny on ITS clock.
//
// Every confirmation gets one — the only question is how long. Callers must not
// pick the duration themselves: the modal knows whether its answer can be
// delivered, and that is what sets the bound.
func (m ConfirmationModel) TimeoutCmd() tea.Cmd {
	return startConfirmationTimeoutIn(m.ExpiryMsg(), m.timeout())
}

func (m ConfirmationModel) timeout() time.Duration {
	if m.deliverable {
		return DeliverableConfirmationTimeout
	}
	return ConfirmationTimeout
}

// ConfirmationDecidedMsg is emitted once a confirmation resolves — by key or
// by the auto-deny timeout — carrying what the caller needs to record the
// outcome and, when a live channel exists, deliver it.
type ConfirmationDecidedMsg struct {
	RunID  string
	Action string
	// Seq is the prompt this decision resolved (see ConfirmationModel.Seq), so
	// a decision still in flight cannot close the prompt that replaced it.
	Seq uint64
	// ConfirmID identifies the prompt this decision was typed against, so a
	// late answer cannot resolve the confirmation that replaced it. Empty on
	// transports that do not mint one.
	ConfirmID string
	// ConfirmURL is only ever non-empty under the resume model (spec §5),
	// which no shipped sidecar implements today — see the doc comment on
	// ConfirmationModel.
	ConfirmURL string
	Approved   bool
	// Always is an approval that also stops the asking, for the scope named in
	// AlwaysScope — never for the whole tool. It implies Approved.
	Always bool
	// AlwaysChanges selects the second standing grant instead of the first.
	AlwaysChanges bool
	// AlwaysScope is what that grant covers, exactly as the agent described it.
	AlwaysScope string
	// EveryChat is an approval to keep for this skill action in every chat. It
	// implies Approved.
	EveryChat bool
	// Skill is the added skill the prompt was about, if any.
	Skill event.SkillCard
	// TimedOut records that the decision came from the auto-deny rather than
	// an explicit 'n'/Esc, so the caller can show the distinct warning the
	// issue's acceptance criteria require.
	TimedOut bool
	// Timeout is the clock this prompt was actually running, so a caller
	// naming it in its own copy cannot drift from the modal's. Deriving it
	// from Deliverable instead is what let the transcript go on saying "30s"
	// after a live prompt started waiting ten minutes.
	Timeout time.Duration
	// Deliverable is whether the transport this decision came from can
	// actually carry it back to the agent. False means the modal recorded
	// intent only.
	Deliverable bool
}

// wholeTextActions are the prompts whose text IS the decision: an email is
// approved as it will go out, so it can never be approved partly unseen. Mirrors
// EXACT_SUMMARY_TOOLS in PermissionPrompt.tsx. The flagship runs them from its
// send-email skill, so they arrive namespaced.
var wholeTextActions = map[string]bool{
	"review_skill_suggestion":     true,
	"send_now":                    true,
	"send_draft":                  true,
	"reply_to_message":            true,
	"forward_message":             true,
	"discard_draft":               true,
	"update_draft":                true,
	"send-email/send_now":         true,
	"send-email/send_draft":       true,
	"send-email/reply_to_message": true,
	"send-email/forward_message":  true,
	"send-email/discard_draft":    true,
	"send-email/update_draft":     true,
}

// ConfirmationModel renders a needs_confirmation pause: the gated action, its
// summary, a risk-tier badge, and a y/n/Esc prompt that auto-denies after
// ConfirmationTimeout.
//
// Approving here does not by itself deliver anything. A sidecar on the
// stateless stop-and-hand-off model (spec §5, D1) follows `needs_confirmation`
// immediately, in the same stream read, with a synthesized `final` refusal —
// there is no server-side pause and no confirm endpoint to resume it
// (`ConfirmURL` is always empty). Denying is
// therefore always real (nothing was ever going to be sent either way);
// approving only becomes real delivery once a peer implements the resume
// model documented in the spec — the caller checks ConfirmURL before treating
// Approved as anything more than the user's recorded intent. Inventing a fake
// delivery path here is exactly the mistake ui/oneshot.go's writeWithheld
// already documents avoiding for the one-shot surface.
type ConfirmationModel struct {
	// titleColour overrides the question's colour for one frame; nil keeps
	// the default. See WithTitleColour.
	titleColour lipgloss.TerminalColor

	runID     string
	seq       uint64
	action    string
	summary   string
	confirmID string
	// fullSummary is the call uncut, when the agent's summary cut part of it.
	// Shown in its place, and read to the end before y counts.
	fullSummary string
	// confirmURL is the resume-model seam (spec §5); deliverable is the
	// live-channel one (the stdio control channel). Either makes the decision
	// real; neither makes the modal a record of intent.
	confirmURL  string
	deliverable bool
	// alwaysScope is what an "always" answer grants, as the AGENT described it
	// (e.g. `gh issue list`). Empty means no grant is on offer for this call.
	alwaysScope  string
	changesScope string
	tier         RiskTier
	// calendarAccount is the account a calendar change lands on, shown under
	// the title: with several accounts connected it is half of the decision.
	calendarAccount string
	// riskFromAgent is set when tier came from the agent reading the call,
	// rather than this client guessing from the tool name.
	riskFromAgent bool
	// rerunQuestion says this call repeats an effect the user declined earlier
	// in the turn (#9855). Empty on an ordinary prompt.
	rerunQuestion string
	// modeHint is the line naming the permission mode and the key that changes
	// it. The chat view owns the mode, so it supplies the words.
	modeHint string
	state    ConfirmState
	width    int
	// maxRows is the height the chat view can spend on this prompt; zero means
	// unconstrained. scroll and seen only move on a wholeTextActions prompt that
	// doesn't fit: the first text line on screen, and how many have been shown.
	maxRows int
	scroll  int
	seen    int
	// words says what the command does, above the command. The command folds
	// behind them until commandOpen.
	words       event.InWords
	commandOpen bool
	skill       event.SkillCard
	// everyChat is set when an answer for this skill's action can be kept for every chat.
	everyChat bool
	// chosen is the answer highlighted and waiting for Enter; ConfirmationPending
	// means none.
	chosen ConfirmState
}

// NewConfirmationModel builds the modal for one needs_confirmation event.
func NewConfirmationModel(runID, action, summary, confirmURL string) ConfirmationModel {
	return ConfirmationModel{
		runID:      runID,
		seq:        confirmationSeq.Add(1),
		action:     action,
		summary:    summary,
		confirmURL: confirmURL,
		tier:       ClassifyActionRisk(action),
		state:      ConfirmationPending,
		width:      76,

		calendarAccount: calendarAccountOf(summary),
	}
}

// WithLiveChannel marks the decision as one the transport can actually deliver,
// and records the prompt id to echo back with it.
//
// This is what turns the modal from a record of the user's intent into a real
// question: a deliverable confirmation does not auto-deny, and it offers
// "always" — a grant that means nothing if nobody is listening for it.
func (m ConfirmationModel) WithLiveChannel(confirmID, alwaysScope string) ConfirmationModel {
	m.deliverable = true
	m.confirmID = confirmID
	m.alwaysScope = safeGrantLabel(alwaysScope)
	return m
}

// WithChangesScope adds the separate grant for every change in a folder or from a skill.
func (m ConfirmationModel) WithChangesScope(scope string) ConfirmationModel {
	m.changesScope = safeGrantLabel(scope)
	return m
}

// Do not rewrite spaces in a path or silently discard invisible controls.
func safeGrantLabel(scope string) string {
	if strings.TrimSpace(scope) == "" || strings.ContainsAny(scope, "\t\n") || textutil.SanitizeTerminal(scope) != scope {
		return ""
	}
	return scope
}

// WithRisk takes the agent's reading of what this call does. An unknown or
// empty value keeps the tool-name tier.
func (m ConfirmationModel) WithRisk(risk string) ConfirmationModel {
	if tier, ok := riskFromWire[risk]; ok {
		m.tier = tier
		m.riskFromAgent = true
	}
	return m
}

// WithRerunQuestion says on the card that this call repeats an effect the user
// declined earlier in the turn. It is answered once or not at all: no scope is
// on offer, whatever arrived, so "always" stays off the prompt.
func (m ConfirmationModel) WithRerunQuestion(question string) ConfirmationModel {
	m.rerunQuestion = strings.TrimSpace(question)
	return m
}

// WithFullSummary takes the uncut text of a call whose summary hid part of it.
// The card shows it instead and, when it doesn't fit, scrolls and holds y until
// the end has been on screen, as an email does. Full access never shows a card,
// so this costs it nothing.
func (m ConfirmationModel) WithFullSummary(full string) ConfirmationModel {
	if strings.TrimSpace(full) != "" && full != m.summary {
		m.fullSummary = full
	}
	return m
}

// body is the text the card shows: the uncut call when there is one, never
// carrying a terminal control from the agent.
func (m ConfirmationModel) body() string {
	if m.CommandFolded() {
		return ""
	}
	text := m.summary
	if m.fullSummary != "" {
		text = m.fullSummary
	}
	return textutil.SanitizeTerminal(strings.TrimSpace(text))
}

// SetModeHint sets the line that names the permission mode on this prompt.
func (m *ConfirmationModel) SetModeHint(hint string) { m.modeHint = hint }

// WithTitleColour draws the question in c for this frame — the chat view's
// gentle pulse on a prompt that is waiting. Bold and the words are unchanged,
// so a terminal with no colour still reads the same prompt.
func (m ConfirmationModel) WithTitleColour(c lipgloss.TerminalColor) ConfirmationModel {
	m.titleColour = c
	return m
}

// Summary is the call as the agent described it — the command, the file.
func (m ConfirmationModel) Summary() string { return m.summary }

func (m ConfirmationModel) RunID() string       { return m.runID }
func (m ConfirmationModel) Seq() uint64         { return m.seq }
func (m ConfirmationModel) Action() string      { return m.action }
func (m ConfirmationModel) State() ConfirmState { return m.state }
func (m ConfirmationModel) Pending() bool       { return m.state == ConfirmationPending }

// Deliverable reports whether answering this prompt actually reaches the agent.
func (m ConfirmationModel) Deliverable() bool { return m.deliverable }

// confirmationBorderCols is how many columns the rounded border itself adds
// (1 left + 1 right) on top of the style's Width — which lipgloss treats as
// the padded-content box, border excluded. Left uncorrected, a modal asked
// for width w renders at w+2, quietly breaking the "fits the terminal"
// contract at exactly the edge a narrow pane most needs it — see #2518, the
// ragged-wrap defect in a neighbouring card this modal must not repeat.
const confirmationBorderCols = 2

// SetWidth fits the panel to w: View() never renders a line wider than w.
func (m *ConfirmationModel) SetWidth(w int) {
	if w < 24 {
		w = 24
	}
	if w == m.width {
		return
	}
	m.width = w
	// Rewrapping renumbers every line, so what was seen can't be carried over.
	m.scroll, m.seen = 0, 0
	m.markSeen()
}

// SetMaxRows tells the prompt how many rows it may use. A prompt taller than
// that scrolls inside them, so all of what is being approved can be read.
func (m *ConfirmationModel) SetMaxRows(rows int) {
	if rows < 1 {
		rows = 1
	}
	m.maxRows = rows
	m.scrollBy(0)
}

func (m ConfirmationModel) textLines() []string {
	var parts []string
	for _, part := range append(m.leadIn(), m.body()) {
		if part != "" {
			parts = append(parts, WrapText(part, m.innerWidth()))
		}
	}
	return strings.Split(strings.Join(parts, "\n\n"), "\n")
}

// leadIn is what a scrolling prompt says above the call: whose calendar it
// changes, and that the user declined it before.
func (m ConfirmationModel) leadIn() []string {
	var lead []string
	if said := m.wordsSaid(); said != "" {
		lead = append(lead, said)
	}
	if m.calendarAccount != "" {
		lead = append(lead, "Calendar: "+m.calendarAccount)
	}
	if said := m.rerunSaid(); said != "" {
		lead = append(lead, said)
	}
	return lead
}

func (m ConfirmationModel) innerWidth() int {
	if inner := m.width - 4; inner > 16 {
		return inner
	}
	return 16
}

// scrolls reports whether this prompt is shown as a window over its text.
func (m ConfirmationModel) scrolls() bool {
	return m.state == ConfirmationPending &&
		m.maxRows > 0 && lipgloss.Height(m.fullView()) > m.maxRows
}

// unread reports whether part of a text that must be read whole (an email, or
// a call the agent's summary cut) has not been on screen yet, which is what
// keeps y from approving.
func (m ConfirmationModel) unread() bool {
	return m.mustReadWhole() && m.scrolls() && m.seen < len(m.textLines())
}

// mustReadWhole reports whether y waits until every line has been on screen.
func (m ConfirmationModel) mustReadWhole() bool {
	return wholeTextActions[m.action] || m.fullSummary != ""
}

// windowWarning is the risk sentence a scrolling prompt keeps under its text.
func (m ConfirmationModel) windowWarning() string {
	if m.tier != RiskDestructive {
		return ""
	}
	inner := m.innerWidth()
	warning := WrapText(m.warningText(), inner)
	// The warning yields before the text does.
	if m.maxRows-lipgloss.Height(WrapText(m.styledKeyHint(), inner))-lipgloss.Height(warning) < 4 {
		return ""
	}
	return warning
}

// windowLayout is the pieces of a scrolling prompt that fit in maxRows: the rows
// left for text, and whether the title and position line still get one. They go
// in that order, because the text and the keys are what the decision needs.
func (m ConfirmationModel) windowLayout() (rows int, title, position bool) {
	inner := m.innerWidth()
	rows = m.maxRows - lipgloss.Height(WrapText(m.styledKeyHint(), inner))
	if w := m.windowWarning(); w != "" {
		rows -= lipgloss.Height(w)
	}
	title, position = true, true
	titleRows := lipgloss.Height(WrapText(m.titleLine(), inner))
	if rows-titleRows-1 >= 1 {
		return rows - titleRows - 1, title, position
	}
	title = false
	if rows-1 >= 1 {
		return rows - 1, title, position
	}
	if rows < 0 {
		rows = 0
	}
	return rows, false, false
}

func (m *ConfirmationModel) markSeen() {
	if !m.scrolls() {
		return
	}
	rows, _, _ := m.windowLayout()
	if rows > 0 && m.scroll+rows > m.seen {
		m.seen = m.scroll + rows
	}
}

func (m *ConfirmationModel) scrollBy(delta int) {
	rows, _, _ := m.windowLayout()
	limit := len(m.textLines()) - rows
	m.scroll += delta
	if m.scroll > limit {
		m.scroll = limit
	}
	if m.scroll < 0 {
		m.scroll = 0
	}
	m.markSeen()
}

// Update handles one key while the confirmation is pending. y/Y (approve once)
// and n/N/Esc (deny) resolve it at once. Standing grants require Enter after
// a/A, c/C or e/E highlights one. Tab walks the highlight through every
// choice, which is how a prompt is answered without a letter. Every other key
// is swallowed. Once resolved, further input is a no-op: a decision is made once.
//
// "Always" is offered only on a deliverable prompt. Where the answer cannot
// reach the agent there is no session to grant anything for, so the key would
// promise a suppression that never happens.
func (m ConfirmationModel) Update(msg tea.Msg) (ConfirmationModel, tea.Cmd) {
	if m.state != ConfirmationPending {
		return m, nil
	}
	key, ok := msg.(tea.KeyMsg)
	if !ok {
		return m, nil
	}
	rows, _, _ := m.windowLayout()
	switch key.String() {
	case "y", "Y":
		if m.unread() {
			return m, nil
		}
		if m.skill.SignIn {
			asked := ConfirmationSignInMsg{Seq: m.seq, Skill: m.skill.Name}
			return m, func() tea.Msg { return asked }
		}
		return m.decide(ConfirmationApproved, false)
	case "a", "A", "c", "C", "e", "E":
		if choice := m.grantChoice(key.String()); choice != ConfirmationPending {
			m.chosen = choice
			return m, nil
		}
		switch {
		case !strings.EqualFold(key.String(), "c"):
		case m.skill.SignIn:
			return m.decide(ConfirmationApproved, false)
		case m.hasFold():
			m.commandOpen = !m.commandOpen
			m.scroll, m.seen = 0, 0
			m.markSeen()
		}
	case "tab":
		m.chosen = m.nextChoice()
	case "enter":
		for _, choice := range m.choices() {
			if choice.state == m.chosen {
				if m.skill.SignIn && m.chosen == ConfirmationApproved {
					return m.Update(tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune("y")})
				}
				return m.decide(m.chosen, false)
			}
		}
	case "down", "j":
		if m.scrolls() {
			m.scrollBy(1)
		}
	case "up", "k":
		if m.scrolls() {
			m.scrollBy(-1)
		}
	case "pgdown", " ":
		if m.scrolls() {
			m.scrollBy(rows)
		}
	case "pgup":
		if m.scrolls() {
			m.scrollBy(-rows)
		}
	case "n", "N", "esc":
		return m.decide(ConfirmationDenied, false)
	}
	return m, nil
}

// choices are the answers this prompt offers right now, in the order shown.
func (m ConfirmationModel) choices() []confirmChoice {
	var all []confirmChoice
	for _, c := range m.shownChoices() {
		if c.state != signedInChoice {
			all = append(all, c)
		}
	}
	return all
}

// signedInChoice is the sign-in card's c. Tab never reaches it: it only says the
// sign-in already happened.
const signedInChoice = ConfirmationTimedOut

func (m ConfirmationModel) shownChoices() []confirmChoice {
	if m.unread() {
		return []confirmChoice{{ConfirmationDenied, "n/esc", "deny"}}
	}
	return m.keyChoices()
}

func (m ConfirmationModel) nextChoice() ConfirmState {
	all := m.choices()
	for i, c := range all {
		if c.state == m.chosen {
			return all[(i+1)%len(all)].state
		}
	}
	return all[0].state
}

// Chosen reports whether an answer is highlighted and waiting for Enter.
func (m ConfirmationModel) Chosen() bool { return m.chosen != ConfirmationPending }

// ClearChoice drops the highlight, leaving the prompt unanswered.
func (m *ConfirmationModel) ClearChoice() { m.chosen = ConfirmationPending }

// OffersAlways reports whether a/A does anything on this prompt right now.
func (m ConfirmationModel) OffersAlways() bool { return m.OffersGrant("a") }

func (m ConfirmationModel) grantChoice(key string) ConfirmState {
	for _, c := range m.choices() {
		switch c.state {
		case ConfirmationAlways, ConfirmationAlwaysChanges, ConfirmationEveryChat:
			if strings.EqualFold(c.key, key) {
				return c.state
			}
		}
	}
	return ConfirmationPending
}

// OffersGrant tells the chat whether this letter highlights a grant or starts a draft.
func (m ConfirmationModel) OffersGrant(key string) bool {
	return m.grantChoice(key) != ConfirmationPending
}

// Scrolls reports whether j, k and space move this prompt's text.
func (m ConfirmationModel) Scrolls() bool { return m.scrolls() }

// allowAlways reports whether this prompt may be answered with "always".
//
// Two conditions, and the second is the important one. The decision has to be
// deliverable, AND the agent has to have said what a grant would cover. The
// client never invents that scope: an "always" the renderer decided the shape
// of would be a promise nothing enforces. No scope means no key — the user
// answers y/n each time, which is the correct outcome for a call too open-
// ended to describe (a bare `bash -c …`, say).
func (m ConfirmationModel) allowAlways() bool {
	return m.deliverable && m.rerunQuestion == "" && m.alwaysScope != ""
}

// allowChanges reports whether the agent's wider answer goes with this prompt.
func (m ConfirmationModel) allowChanges() bool {
	return m.allowAlways() && strings.TrimSpace(m.confirmID) != "" && m.changesScope != ""
}

// ResolveTimeout applies the auto-deny, but only if this confirmation is still
// pending and msg was armed for THIS prompt — a timer left by an answered or
// replaced prompt is a no-op, even on the same run.
//
// Every confirmation expires; deliverability sets how long, not whether (see
// TimeoutCmd). A prompt that waited forever was a turn with no way to end.
func (m ConfirmationModel) ResolveTimeout(msg ConfirmationTimeoutMsg) (ConfirmationModel, tea.Cmd) {
	if m.state != ConfirmationPending || msg.RunID != m.runID || msg.Seq != m.seq {
		return m, nil
	}
	return m.decide(ConfirmationDenied, true)
}

func (m ConfirmationModel) decide(state ConfirmState, timedOut bool) (ConfirmationModel, tea.Cmd) {
	if timedOut {
		state = ConfirmationTimedOut
	}
	m.state = state
	scope := m.grantedScope()
	always, everyChat := scope != "", state == ConfirmationEveryChat
	decided := ConfirmationDecidedMsg{
		RunID:         m.runID,
		Action:        m.action,
		Seq:           m.seq,
		ConfirmID:     m.confirmID,
		ConfirmURL:    m.confirmURL,
		Approved:      state == ConfirmationApproved || always || everyChat,
		Always:        always,
		AlwaysChanges: state == ConfirmationAlwaysChanges,
		AlwaysScope:   scope,
		EveryChat:     everyChat,
		Skill:         m.skill,
		TimedOut:      timedOut,
		Timeout:       m.timeout(),
		Deliverable:   m.deliverable,
	}
	return m, func() tea.Msg { return decided }
}

func (m ConfirmationModel) grantedScope() string {
	switch m.state {
	case ConfirmationAlways:
		return m.alwaysScope
	case ConfirmationAlwaysChanges:
		return m.changesScope
	}
	return ""
}

var (
	confirmationPanelStyle = lipgloss.NewStyle().
				Padding(0, 1)

	confirmationTitleStyle = lipgloss.NewStyle().Bold(true).Foreground(theme.Text)
	confirmationBodyStyle  = lipgloss.NewStyle().Foreground(theme.Text)
	confirmationWarnStyle  = lipgloss.NewStyle().Bold(true).Foreground(theme.Warning)
	confirmationHintStyle  = lipgloss.NewStyle().Foreground(theme.Dim).Italic(true)
	confirmationKeyStyle   = lipgloss.NewStyle().Bold(true).
				Foreground(theme.OnFill).Background(theme.AccentFillBG).Padding(0, 1)
	confirmationOkStyle = lipgloss.NewStyle().Foreground(theme.Success)
	confirmationNoStyle = lipgloss.NewStyle().Foreground(theme.Dim)
)

// View renders the panel. Wrapping happens here and only here, exactly like
// QuestionModel.View — handing the wrapped result to a width-constrained style
// as well would re-wrap already-wrapped lines and shear the border.
func (m ConfirmationModel) View() string {
	if m.scrolls() {
		return m.windowView()
	}
	return m.fullView()
}

// calendarAccountOf reads `calendar_account` from a summary that is the call's
// arguments as JSON, which is how the calendar skill's changes arrive.
func calendarAccountOf(summary string) string {
	var args struct {
		CalendarAccount string `json:"calendar_account"`
	}
	if json.Unmarshal([]byte(strings.TrimSpace(summary)), &args) != nil {
		return ""
	}
	return strings.TrimSpace(ansi.Strip(args.CalendarAccount))
}

func (m ConfirmationModel) titleLine() string {
	title := confirmationTitleStyle
	if m.titleColour != nil {
		title = title.Foreground(m.titleColour)
	}
	if m.skill.SignIn {
		return title.Render("Sign in to " + textutil.SanitizeTerminal(m.skill.Name) + " again?")
	}
	return m.tier.Badge() + " " + title.Render(ActionTitle(m.action))
}

// windowView is a prompt too long for the screen: a window over its text, where
// it stands, and the keys. It never exceeds maxRows, so nothing clips it. Its
// height doesn't change once the text has been read, so the keys don't jump.
func (m ConfirmationModel) windowView() string {
	inner := m.innerWidth()
	rows, title, position := m.windowLayout()
	text := m.textLines()

	var lines []string
	if title {
		lines = append(lines, WrapText(m.titleLine(), inner))
	}
	if rows > 0 {
		end := m.scroll + rows
		if end > len(text) {
			end = len(text)
		}
		lines = append(lines, confirmationBodyStyle.Render(strings.Join(text[m.scroll:end], "\n")))
	}
	if position {
		lines = append(lines, confirmationHintStyle.Render(ansi.Truncate(m.positionLine(rows, len(text)), inner, "…")))
	}
	if w := m.windowWarning(); w != "" {
		lines = append(lines, confirmationWarnStyle.Render(w))
	}
	lines = append(lines, lipgloss.PlaceVertical(
		lipgloss.Height(WrapText(m.styledKeyHint(), inner)), lipgloss.Bottom,
		WrapText(m.windowKeyHint(), inner)))
	return confirmationPanelStyle.Width(m.width - confirmationBorderCols).Render(strings.Join(lines, "\n"))
}

func (m ConfirmationModel) positionLine(rows, total int) string {
	end := m.scroll + rows
	if end > total {
		end = total
	}
	where := "lines " + strconv.Itoa(m.scroll+1) + "-" + strconv.Itoa(end) + " of " + strconv.Itoa(total)
	if end < total || m.unread() {
		return where + " · ↓ to read the rest"
	}
	if !m.mustReadWhole() && m.scroll > 0 {
		return where + " · ↑ to go back"
	}
	return where + " · read to the end"
}

// windowKeyHint offers only the keys that work right now: y arrives once the
// whole text has been on screen.
func (m ConfirmationModel) windowKeyHint() string {
	return m.renderChoices(m.shownChoices())
}

// fullView is the whole prompt, however tall.
func (m ConfirmationModel) fullView() string {
	inner := m.innerWidth()

	var lines []string
	lines = append(lines, m.titleLine())
	if m.calendarAccount != "" {
		lines = append(lines, confirmationBodyStyle.Render(WrapText("Calendar: "+m.calendarAccount, inner)))
	}
	if said := m.rerunSaid(); said != "" {
		// Said first: why this call is unusual, before what it would run.
		lines = append(lines, "", confirmationBodyStyle.Render(WrapText(said, inner)))
	}

	if m.skill.SignIn {
		lines = append(lines, "", confirmationBodyStyle.Render(WrapText(m.body(), inner)))
		if m.state == ConfirmationPending {
			lines = append(lines, "", confirmationHintStyle.Render(WrapText(m.footnote(), inner)))
		}
		lines = append(lines, "", m.resultOrHint(inner))
		return confirmationPanelStyle.Width(m.width - confirmationBorderCols).Render(strings.Join(lines, "\n"))
	}
	if said := m.wordsSaid(); said != "" {
		lines = append(lines, "", confirmationBodyStyle.Render(WrapText(said, inner)))
	}

	// The call itself, once. The title already says what kind of action it is.
	summary := m.body()
	if m.action == "continue_long_turn" {
		summary = longTurnSummary(summary)
	}
	if summary != "" {
		lines = append(lines, "", confirmationBodyStyle.Render(WrapText(summary, inner)))
	}

	if m.tier == RiskDestructive {
		lines = append(lines, "", confirmationWarnStyle.Render(WrapText(
			m.warningText(), inner)))
	}

	// The keys stay on the LAST line: clipConfirmation keeps the head and the
	// final line on a short terminal, and a prompt whose keys are clipped is
	// unanswerable. The mode line sits just above them.
	lines = append(lines, "")
	if m.state == ConfirmationPending {
		lines = append(lines, confirmationHintStyle.Render(WrapText(m.footnote(), inner)), "")
	}
	lines = append(lines, m.resultOrHint(inner))

	return confirmationPanelStyle.Width(m.width - confirmationBorderCols).Render(strings.Join(lines, "\n"))
}

// rerunSaid is the re-run question without its middle paragraph. The agent sets
// the call off by blank lines, and the call is the card's own line — shown
// twice it would read as two things to approve.
func (m ConfirmationModel) rerunSaid() string {
	paragraphs := strings.Split(strings.TrimSpace(m.rerunQuestion), "\n\n")
	if len(paragraphs) <= 2 {
		return textutil.SanitizeTerminal(strings.TrimSpace(m.rerunQuestion))
	}
	return textutil.SanitizeTerminal(strings.TrimSpace(paragraphs[0] + "\n\n" + paragraphs[len(paragraphs)-1]))
}

// longTurnSummary words the agent's every-N-steps check-in, whose arguments
// are {steps, model}: "200 steps so far on DeepSeek-V4.1-Flash". A summary in
// any other shape is shown as sent.
func longTurnSummary(summary string) string {
	var args struct {
		Steps json.Number `json:"steps"`
		Model string      `json:"model"`
	}
	dec := json.NewDecoder(strings.NewReader(summary))
	dec.UseNumber()
	if err := dec.Decode(&args); err != nil || args.Steps == "" {
		return summary
	}
	out := args.Steps.String() + " steps so far"
	if model := strings.TrimSpace(args.Model); model != "" {
		out += " on " + model
	}
	return out
}

func (m ConfirmationModel) resultOrHint(inner int) string {
	switch m.state {
	case ConfirmationApproved:
		return confirmationOkStyle.Render("approved")
	case ConfirmationAlways, ConfirmationAlwaysChanges:
		return confirmationOkStyle.Render(WrapText(
			"approved — "+m.grantedScope()+" won't ask again this session", inner))
	case ConfirmationEveryChat:
		return confirmationOkStyle.Render(WrapText("approved — "+m.everyChatLabel()+" won't ask again in any chat", inner))
	case ConfirmationDenied:
		return confirmationNoStyle.Render(WrapText("declined by you", inner))
	case ConfirmationTimedOut:
		return confirmationWarnStyle.Render(WrapText(
			"no answer in "+HumanTimeout(m.timeout())+
				" — skipped. The agent was told it timed out, not that you said no.", inner))
	default:
		return WrapText(m.styledKeyHint(), inner)
	}
}

// styledKeyHint spells out each choice as a filled keycap and a label. The keys
// are what the user must act on, so they are the loudest thing on the prompt —
// never dimmed.
//
// "always" names the scope the agent sent (`pytest`, `gh issue comment`), never
// the tool: that label is the only account of the grant anyone reads, and an
// empty scope hides the choice entirely.
func (m ConfirmationModel) styledKeyHint() string {
	return m.renderChoices(m.keyChoices())
}

func (m ConfirmationModel) keyChoices() []confirmChoice {
	approve, ok := approveLabels[m.action]
	if !ok {
		approve = "once"
	}
	if m.skill.SignIn {
		return []confirmChoice{{ConfirmationApproved, "y", "sign in again"},
			{signedInChoice, "c", "I've signed in, carry on"}, {ConfirmationDenied, "n/esc", "skip this step"}}
	}
	choices := []confirmChoice{{ConfirmationApproved, "y", approve}}
	if m.allowAlways() {
		choices = append(choices, confirmChoice{ConfirmationAlways, "a", "always: " + m.alwaysScope + " (this session)"})
	}
	if m.allowEveryChat() {
		choices = append(choices, confirmChoice{ConfirmationEveryChat, "e", "always, in every chat"})
	}
	choices = append(choices, confirmChoice{ConfirmationDenied, "n/esc", "deny"})
	// Keep Tab to deny in its usual position.
	if m.allowChanges() {
		choices = append(choices, confirmChoice{ConfirmationAlwaysChanges, "c", "always: " + m.changesScope + " (this session)"})
		if m.maxRows > 0 {
			preview := m
			preview.chosen = ConfirmationAlwaysChanges
			if lipgloss.Height(WrapText(preview.renderChoices(choices), m.innerWidth())) >= m.maxRows {
				choices = choices[:len(choices)-1]
			}
		}
	}
	return choices
}

type confirmChoice struct {
	state      ConfirmState
	key, label string
}

// renderChoices draws the answers. A highlighted one is marked with an arrow and
// named as waiting for Enter, in words, so it reads without colour.
func (m ConfirmationModel) renderChoices(choices []confirmChoice) string {
	parts := make([]string, 0, len(choices))
	for _, c := range choices {
		part := confirmationKeyStyle.Render(c.key) + " " + confirmationBodyStyle.Render(c.label)
		if m.chosen != ConfirmationPending && c.state == m.chosen {
			part = confirmationTitleStyle.Render("▸") + " " + part + " " +
				confirmationTitleStyle.Render("— enter to confirm")
		}
		parts = append(parts, part)
	}
	// Keep the second folder choice separate from the end of the first path.
	if len(choices) > 0 && choices[len(choices)-1].state == ConfirmationAlwaysChanges {
		return strings.Join(parts[:len(parts)-1], confirmationHintStyle.Render(" · ")) + "\n" + parts[len(parts)-1]
	}
	return strings.Join(parts, confirmationHintStyle.Render(" · "))
}

// footnote is the dim line above the keys: the mode, and when the prompt expires.
func (m ConfirmationModel) footnote() string {
	if m.skill.SignIn {
		return "expires in " + HumanTimeout(m.timeout())
	}
	if m.modeHint == "" {
		return "expires in " + HumanTimeout(m.timeout())
	}
	return m.modeHint + " · expires in " + HumanTimeout(m.timeout())
}

// HumanTimeout spells a duration the way a person would say it out loud.
//
// Exported so the transcript line the chat package writes and the modal's own
// copy come from one renderer fed by one clock — two hand-written spellings is
// how the transcript kept saying "30s" for a ten-minute wait.
func HumanTimeout(d time.Duration) string {
	if d < time.Minute {
		return strconv.Itoa(int(d.Seconds())) + "s"
	}
	minutes := int(d.Minutes())
	if minutes == 1 {
		return "1 minute"
	}
	return strconv.Itoa(minutes) + " minutes"
}
