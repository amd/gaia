package test

import (
	"net/http"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/filelock"
	"github.com/amd/gaia/tui/internal/sessionstore"
	"github.com/amd/gaia/tui/internal/ui/root"
)

// A chat that was quit comes back with --resume: its messages are on screen,
// and the agent is handed the same history, so the next turn carries them. The
// native agent keeps no sessions yet (--resume refuses it), so a stand-in for
// the Python one keeps them in the files the two agree on.
func TestResumeReopensAChatAndItsNextTurnCarriesIt(t *testing.T) {
	for _, tc := range []struct {
		name string
		// reopen is what the command line does with --resume, or with
		// --resume=<id>.
		reopen func(t *testing.T, m root.FlagshipModel, s sessionstore.Session, dir string) root.FlagshipModel
		pick   bool
	}{
		{"from the list", func(_ *testing.T, m root.FlagshipModel, _ sessionstore.Session, _ string) root.FlagshipModel {
			return m.WithSessionPicker()
		}, true},
		{"by its id", func(t *testing.T, m root.FlagshipModel, s sessionstore.Session, dir string) root.FlagshipModel {
			turns, err := sessionstore.Transcript(dir, s.ID)
			if err != nil {
				t.Fatal(err)
			}
			return m.WithResume(s, turns)
		}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			home := t.TempDir()
			// A subtest each, so the first TUI and its agent are gone before
			// the second starts.
			start := func(t *testing.T, adjust func(root.FlagshipModel) root.FlagshipModel) *liveTUI {
				t.Helper()
				tui := startLiveTUIWith(t, func(m root.FlagshipModel) root.FlagshipModel {
					t.Setenv(control.EnvHome, home)
					t.Setenv("MOCKAGENT_SESSIONS", "1")
					return adjust(m)
				})
				tui.call(http.MethodPost, "/resize", map[string]any{"cols": 120, "rows": 40})
				return tui
			}
			inChat := map[string]any{"contains": "Ask anything", "state": map[string]any{"view": control.ViewChat}}

			t.Run("chat and quit", func(t *testing.T) {
				tui := start(t, func(m root.FlagshipModel) root.FlagshipModel { return m })
				tui.waitFor(inChat)
				tui.ask("the code word is heron", "heard so far: the code word is heron")
			})

			t.Setenv(control.EnvHome, home)
			dir, err := sessionstore.Dir()
			if err != nil {
				t.Fatal(err)
			}
			kept, err := sessionstore.List(dir, sessionstore.ListOptions{Held: filelock.Held})
			if err != nil || len(kept.Problems) > 0 || len(kept.Sessions) != 1 {
				t.Fatalf("want the one chat just closed, got %+v (%v)", kept, err)
			}

			t.Run("resume", func(t *testing.T) {
				tui := start(t, func(m root.FlagshipModel) root.FlagshipModel { return tc.reopen(t, m, kept.Sessions[0], dir) })
				if tc.pick {
					tui.waitFor(map[string]any{"contains": "the code word is heron", "state": map[string]any{"overlay": "sessions"}})
					tui.keys("enter")
				}
				tui.waitFor(inChat)
				tui.waitFor(map[string]any{"contains": `Reopened "the code word is heron"`})
				if screen := tui.screen(); !strings.Contains(screen, "You: the code word is heron") ||
					!strings.Contains(screen, "heard so far: the code word is heron") {
					t.Errorf("the earlier message and its answer are not on screen:\n%s", screen)
				}
				tui.ask("what is it", "heard so far: the code word is heron / what is it")
			})
		})
	}
}
