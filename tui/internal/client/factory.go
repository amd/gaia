package client

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"strings"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/event"
	"github.com/amd/gaia/tui/internal/lemonade"
)

// ForAgentOptions configures the transport built by ForAgent.
type ForAgentOptions struct {
	// Dev is developer mode (the TUI's --dev). It turns on the subprocess
	// transport's stderr diagnostics and appends the agent's DevArgs to its
	// argv, so the child logs verbosely too.
	Dev bool
	// Model / MaxSteps override the sidecar defaults on the daemon transport.
	// Ignored by the subprocess transport, which takes its model via BinaryArgs.
	Model    string
	MaxSteps int
	// Logf receives transport diagnostics. Never given a token.
	Logf func(format string, args ...any)
	// Interactive declares that a human is watching and can answer a question
	// the agent asks mid-run. Only the interactive chat view sets it; a one-shot
	// leaves it false so an agent that needs an answer says so and stops,
	// instead of parking until the question times out.
	Interactive bool
	// FullAccess starts the agent with confirmation prompts OFF: every
	// gated tool runs without asking. Off unless the launch explicitly asked
	// for it, and the UI must say so on every frame while it is on.
	FullAccess bool
	// Workspace starts the agent in workspace mode (see WorkspaceSetter):
	// set for a folder the user trusted with /workspace always. A subprocess
	// agent gets --workspace; a daemon one carries it on its first /query.
	// Never for a native agent, which has no such mode.
	Workspace bool
	// UseClaude routes the agent's inference to Anthropic's Claude API instead
	// of the local Lemonade backend — the conversation leaves the machine.
	// Subprocess transport only; the daemon transport refuses it.
	UseClaude bool
	// ClaudeModel picks which Claude model UseClaude uses; empty lets the
	// agent pick its default. Meaningless without UseClaude, and refused.
	ClaudeModel string
	// Trace records every event the transport receives to a JSONL file
	// (the TUI's --trace). Nil means tracing is off. Honoured by BOTH
	// transports: the flagship's is chosen by install state, so tracing only
	// one of them would leave --trace silently recording nothing.
	Trace *event.TraceWriter
	// HistoryFile is the flagship session transcript to open (or reopen), and
	// SessionKind asks the agent to keep a listing of it beside the file — what
	// /sessions and --resume read (see sessionstore). Subprocess flagship only.
	// A file with no kind is kept but not listed.
	HistoryFile string
	SessionKind string
}

// Flags the flagship's stdio child takes for a listed session, in both agent
// programs. Must match gaiapy.stdio's parser and gaiacpp's main.cpp; pinned by
// tests/fixtures/stdio/gaia_stdio_wire.json.
const (
	HistoryFileFlag = "--history-file"
	SessionKindFlag = "--session-kind"
)

// HistoryFileEnv pins the flagship's transcript to one file for every launch
// (gaiapy.stdio reads the same variable as --history-file's default).
const HistoryFileEnv = "GAIA_HISTORY_FILE"

// FullAccessFlag is the argument that starts a subprocess agent with
// prompts off. Must match the flag gaiapy.stdio's parser declares, and
// SubprocessClient.FullAccessAtLaunch scans argv for exactly this string.
// Deliberately the same name as the TUI's own flag: an agent too old to know
// it exits on the unrecognized argument instead of starting with prompts on
// under a full-access banner, and a new agent refuses the retired
// --bypass-permissions the same way.
const FullAccessFlag = "--full-access"

// AcceptEditsFlag starts a subprocess agent in "accept edits" mode. Only ever
// added on a respawn, to carry a mode the user picked with Shift+Tab over to
// the replacement child; must match gaiapy.stdio's parser.
const AcceptEditsFlag = "--accept-edits"

// WorkspaceFlag starts a subprocess agent in workspace mode: at launch in a
// folder the user trusted, and on a respawn to carry the mode over. Must match
// gaiapy.stdio's parser; SubprocessClient.WorkspaceAtLaunch scans argv for it.
const WorkspaceFlag = "--workspace"

// UseClaudeFlag is the argument that points a subprocess agent at Anthropic's
// Claude API instead of the local Lemonade backend. Must match the flag the
// agent's parser declares, and SubprocessClient.ClaudeAtLaunch scans argv for
// exactly this string.
const UseClaudeFlag = "--use-claude"

// ClaudeModelFlag selects the Claude model; forwarded only alongside
// UseClaudeFlag, followed by the model id as its own argv entry.
const ClaudeModelFlag = "--claude-model"

// NativeClaudeUnavailable is what a user is told when Claude is asked of the
// native agent, which has no Claude provider. One text for the launch flag and
// for /model, so the two cannot disagree.
const NativeClaudeUnavailable = "Claude models are not available with the native GAIA agent (gaiacpp). " +
	"Choose a model your Lemonade server offers instead — one on this PC, or a cloud " +
	"provider such as Fireworks AI or the AMD LLM Gateway — with /provider."

// ForAgent builds the transport a catalog entry declares.
//
// This is the single transport switch: the chat UI, the hub, and the
// non-interactive CLI paths all go through it, so adding a transport never means
// finding every launch site. It deliberately lives here rather than on a Bubble
// Tea model — the headless CLI paths need it without a UI.
func ForAgent(agent catalog.Agent, opts ForAgentOptions) (AgentClient, error) {
	if err := CheckFullAccessSupported(agent, opts.FullAccess); err != nil {
		return nil, err
	}
	// A model with no backend switch would be accepted and then change nothing.
	if opts.ClaudeModel != "" && !opts.UseClaude {
		return nil, fmt.Errorf(
			"a Claude model (%q) was set without Claude mode — pass --use-claude too, "+
				"or drop --claude-model", opts.ClaudeModel)
	}

	if opts.SessionKind != "" && opts.HistoryFile == "" {
		return nil, fmt.Errorf("session kind %q was set with no history file: the listing lives beside it",
			opts.SessionKind)
	}
	if opts.HistoryFile != "" && (agent.ID != catalog.FlagshipID || agent.Transport != catalog.TransportSubprocess) {
		return nil, fmt.Errorf("agent %q cannot keep a resumable session: only the built-in GAIA "+
			"agent the TUI starts itself writes one", agent.ID)
	}

	switch agent.Transport {
	case catalog.TransportDaemon:
		if opts.UseClaude {
			return nil, fmt.Errorf(
				"agent %q runs over the daemon transport, which cannot switch inference "+
					"backends — --use-claude only works for an agent the TUI spawns itself. "+
					"Drop the flag, or run the flagship (`gaia-cli`), which is one",
				agent.ID)
		}
		return NewSSEClient(agent.ID, daemon.New(daemon.Options{Logf: opts.Logf}), SSEOptions{
			Model:       opts.Model,
			MaxSteps:    opts.MaxSteps,
			Logf:        opts.Logf,
			Interactive: opts.Interactive,
			Trace:       opts.Trace,
			Workspace:   opts.Workspace && !opts.FullAccess,
		}), nil

	case catalog.TransportSubprocess:
		if agent.BinaryPath == "" {
			return nil, fmt.Errorf(
				"agent %q uses the subprocess transport but no binary was found — "+
					"build it, put it on PATH, or pass --mock <path> to run against a stub",
				agent.ID)
		}
		// Resolved HERE, before any caller can report "connected".
		bin, err := catalog.ResolveExecutable(agent.BinaryPath, agent.ID)
		if err != nil {
			return nil, fmt.Errorf("cannot start agent %q: %w", agent.ID, err)
		}
		// Appended, never mutated in place: BinaryArgs belongs to the catalog
		// entry, and appending to it directly would let a full slice alias the
		// catalog's backing array and leak --dev into the next launch. A traced
		// launch is a debugging one too, so it gets the agent's DEBUG log.
		args := agent.BinaryArgs
		if (opts.Dev || opts.Trace != nil) && len(agent.DevArgs) > 0 {
			args = append(append([]string{}, args...), agent.DevArgs...)
		}
		if opts.FullAccess {
			args = append(append([]string{}, args...), FullAccessFlag)
		}
		workspace := opts.Workspace && !opts.FullAccess
		if workspace && !agent.Native {
			args = append(append([]string{}, args...), WorkspaceFlag)
		}
		if opts.UseClaude && agent.Native {
			return nil, errors.New(NativeClaudeUnavailable)
		}
		if opts.UseClaude {
			extra := []string{UseClaudeFlag}
			if opts.ClaudeModel != "" {
				extra = append(extra, ClaudeModelFlag, opts.ClaudeModel)
			}
			args = append(append([]string{}, args...), extra...)
		}
		model := opts.Model
		if model == "" && agent.Native && agent.ID == catalog.FlagshipID {
			// gaiacpp reads no GAIA config: name GAIA's local chat model, which
			// on a small PC is not the Gemma it would otherwise start on.
			model = lemonade.LocalChatModel()
		}
		if model != "" {
			if agent.ID != catalog.FlagshipID {
				return nil, fmt.Errorf("model override is unsupported for subprocess agent %q", agent.ID)
			}
			args = append(append([]string{}, args...), "--model", model)
		}
		if agent.Native {
			// gaiacpp reads no GAIA config, so the parts /features switched off go on its command line.
			setup, err := harnessSetup()
			if err != nil {
				return nil, fmt.Errorf("cannot start agent %q: the saved features cannot be read: %w", agent.ID, err)
			}
			flags, leftOn := catalog.GaiacppFlags(setup), []string(nil)
			if len(flags) > 0 {
				// Only now: with every part on there is no flag to check.
				known, err := gaiacppKnownFlags(bin)
				if err != nil {
					return nil, fmt.Errorf("cannot start agent %q: %w", agent.ID, err)
				}
				flags, leftOn = catalog.GaiacppFlagsItTakes(setup, known)
			}
			args = append(append([]string{}, args...), flags...)
			if workspace {
				// An older gaiacpp has no workspace mode and exits on the flag: it starts in ask.
				known, err := gaiacppKnownFlags(bin)
				if err != nil {
					return nil, fmt.Errorf("cannot start agent %q: %w", agent.ID, err)
				}
				if known[WorkspaceFlag] {
					args = append(args, WorkspaceFlag)
				} else if opts.Logf != nil {
					opts.Logf("this gaiacpp is older than the terminal app and has no workspace mode: it starts in ask until GAIA is updated")
				}
			}
			if opts.HistoryFile != "" {
				// An older gaiacpp exits on a flag it doesn't know.
				known, err := gaiacppKnownFlags(bin)
				if err != nil {
					return nil, fmt.Errorf("cannot start agent %q: %w", agent.ID, err)
				}
				switch {
				case !known[HistoryFileFlag] || !known[SessionKindFlag]:
					// Reopening a session with it is refused before this; a new chat still runs.
					if opts.Logf != nil {
						opts.Logf("this gaiacpp is older than the terminal app and keeps no sessions: this chat will not be in /sessions until GAIA is updated")
					}
				default:
					args = append(args, HistoryFileFlag, opts.HistoryFile)
					if opts.SessionKind != "" {
						args = append(args, SessionKindFlag, opts.SessionKind)
					}
				}
			}
			if len(leftOn) > 0 && opts.Logf != nil {
				opts.Logf("this gaiacpp is older than the terminal app and cannot turn off %s: those stay on in the agent until it is updated (run gaia init)",
					strings.Join(leftOn, ", "))
			}
			return NewNativeSubprocessClient(bin, args, opts.Dev).WithTrace(opts.Trace).WithLogf(opts.Logf), nil
		}
		if opts.HistoryFile != "" {
			args = append(append([]string{}, args...), HistoryFileFlag, opts.HistoryFile)
		}
		if opts.SessionKind != "" {
			args = append(args, SessionKindFlag, opts.SessionKind)
		}
		if agent.CanonicalEvents {
			return NewCanonicalSubprocessClient(bin, args, opts.Dev).WithTrace(opts.Trace).WithLogf(opts.Logf), nil
		}
		return NewSubprocessClient(bin, args, opts.Dev).WithTrace(opts.Trace).WithLogf(opts.Logf), nil

	default:
		return nil, fmt.Errorf(
			"agent %q declares transport %d, which this build does not know how to reach — "+
				"upgrade GAIA or fix the catalog entry", agent.ID, int(agent.Transport))
	}
}

// harnessSetup is the features config.json asks for; with no saved mode,
// the automatic one for this PC.
func harnessSetup() (catalog.HarnessSetup, error) {
	path := lemonade.ConfigPath()
	if path == "" {
		return catalog.HarnessSetupFromConfig(nil, lemonade.IsProviderCloudID)
	}
	raw, err := os.ReadFile(path)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return catalog.HarnessSetup{}, err
	}
	setup, err := catalog.HarnessSetupFromConfig(raw, lemonade.IsProviderCloudID)
	if err != nil && !errors.Is(err, catalog.ErrHarnessRAMEnv) {
		return setup, fmt.Errorf("%s: %w. Fix the value, or start over with `gaia config set %s full`",
			path, err, catalog.HarnessModeKey)
	}
	return setup, err
}

// FullAccessSupported reports whether this agent's transport can carry full access.
func FullAccessSupported(agent catalog.Agent) bool {
	return agent.Transport != catalog.TransportDaemon
}

// CheckFullAccessSupported validates launch options before readiness can connect.
func CheckFullAccessSupported(agent catalog.Agent, enabled bool) error {
	if enabled && !FullAccessSupported(agent) {
		return fmt.Errorf("--full-access is not supported for agent %q over the daemon transport. Drop --full-access to keep confirmation prompts enabled", agent.ID)
	}
	return nil
}
