package cli

import (
	"fmt"
	"os"
	"time"

	"github.com/spf13/cobra"

	"github.com/amd/gaia/tui/internal/ui"
)

var (
	subprocess  string
	query       string
	agentID     string
	chatModel   string
	chatTimeout time.Duration
	chatSession string
)

var chatCmd = &cobra.Command{
	Use:   "chat",
	Short: "Start interactive chat with an agent",
	Long: "Launch the chat TUI connected to an agent, either by catalog id " +
		"(--agent, which uses the transport that agent declares) or by spawning a " +
		"binary directly (--subprocess).",
	SilenceUsage: true,
	// Everything this command takes is a flag. Without this, a stray argument
	// was accepted and dropped — and `chat --trace out.jsonl` recorded to the
	// default path while the file the user named never appeared.
	Args: func(cmd *cobra.Command, args []string) error {
		if err := traceArgAdvice(args, 0); err != nil {
			return err
		}
		return cobra.NoArgs(cmd, args)
	},
	RunE: func(cmd *cobra.Command, args []string) error {
		if agentID != "" && subprocess != "" {
			return fmt.Errorf("--agent and --subprocess are mutually exclusive: pick one")
		}
		if subprocess != "" {
			if cmd.Flags().Changed("full-access") {
				return fmt.Errorf("--full-access is not supported with --subprocess: " +
					"pass permission options inside the subprocess command if it supports them, " +
					"or drop --full-access")
			}
			// Both were accepted and then silently dropped here — RunChat is
			// given neither. (--query IS honoured: it opens the chat and sends
			// that first message.)
			for _, f := range []struct{ name, why string }{
				{"model", "a subprocess agent's model is fixed by the command you passed"},
				{"session", "only the built-in GAIA agent the TUI starts itself keeps sessions"},
				{"timeout", "nothing bounds an interactive session; press ctrl+c to leave it"},
				{"use-claude", "you own the command line here — append --use-claude to it yourself"},
				{"claude-model", "you own the command line here — append --claude-model to it yourself"},
			} {
				if cmd.Flags().Changed(f.name) {
					return fmt.Errorf(
						"--%s is not supported with --subprocess: %s. Use `gaia-cli chat --agent gaia --%s …`, "+
							"or drop --%s",
						f.name, f.why, f.name, f.name)
				}
			}
		}
		if agentID == "" && subprocess == "" {
			return fmt.Errorf("one of --agent or --subprocess is required\n\n" +
				"Usage: gaia-cli chat --agent gaia\n" +
				"       gaia-cli chat --agent gaia --query \"summarize my inbox\"\n" +
				"       gaia-cli chat --subprocess \"./my-agent --json-events\"")
		}
		if cmd.Flags().Changed("session") {
			if chatSession == "" {
				return fmt.Errorf("--session was given an empty id: pass --session <id>, or drop it")
			}
			if query == "" {
				return fmt.Errorf("--session goes with --query; to reopen a session in the chat, " +
					"run `gaia-cli --resume=<id>`")
			}
		}
		// Opened only once the command is known to be runnable, so a refused
		// launch never announces a trace it is not going to write.
		trace, err := openTrace(orSubprocess(agentID))
		if err != nil {
			return err
		}
		defer closeTrace(trace)
		if agentID != "" {
			ctrl, err := controlOptionsForAgentRun(cmd, query != "")
			if err != nil {
				return err
			}
			program, err := agentProgramFor(agentID)
			if err != nil {
				return err
			}
			code, err := ui.RunAgent(agentID, query, chatModel, dev, chatTimeout, ctrl,
				fullAccessFlag, useClaude, claudeModelArg(), mockAgent, program, trace, launchTime, chatSession)
			if err != nil {
				return err
			}
			if code != 0 {
				// Closed explicitly: os.Exit runs no deferred function, so the
				// trace would never report a recording that stopped early.
				closeTrace(trace)
				// The failure was already rendered to stderr; exit without
				// letting cobra print a second, less useful message.
				os.Exit(code)
			}
			return nil
		}
		ctrl, err := controlOptionsFor(cmd)
		if err != nil {
			return err
		}
		return ui.RunChat(subprocess, query, dev, ctrl, trace)
	},
}

// orSubprocess names the run for the default trace filename. --subprocess has
// no catalog id, so it gets the transport's name rather than another agent's.
func orSubprocess(agentID string) string {
	if agentID != "" {
		return agentID
	}
	return "subprocess"
}

func init() {
	chatCmd.Flags().StringVar(&agentID, "agent", "", "catalog agent id to chat with (e.g. \"gaia\")")
	chatCmd.Flags().StringVar(&chatModel, "model", "", "model id override (--agent only; the sidecar default is used when unset)")
	chatCmd.Flags().StringVar(&subprocess, "subprocess", "", "command to spawn agent subprocess (e.g. \"./my-agent --json-events\")")
	chatCmd.Flags().StringVar(&query, "query", "", "single query to send. With --agent it is a genuine non-interactive one-shot: it refuses in seconds when a precondition is unmet, answers on stdout, and exits 0 answered / 1 failed / 3 needs approval / 130 interrupted. With --subprocess it opens the interactive chat and sends this as the first message, so it still needs a terminal")
	chatCmd.Flags().StringVar(&chatSession, "session", "", "session id for --query to continue, created when it does not exist: 8 to 64 characters from 0-9 and a-f. Calls with the same id share one conversation, which gaia-cli --resume=<id> opens. Built-in GAIA agent only")
	chatCmd.Flags().DurationVar(&chatTimeout, "timeout", ui.DefaultOneShotTimeout,
		"how long one --query turn may take before it is abandoned and reported (--agent only)")
	rootCmd.AddCommand(chatCmd)
}
