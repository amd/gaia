// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"fmt"
	"strings"

	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/ui/components"
)

// The status bar is one row, and the hint shares it with the agent name. When
// the two do not fit, something has to go — and the interesting question is
// WHAT.
//
// Truncating the string is the wrong answer even though it is the easy one.
// The hint reads left to right in the order the items were concatenated, so a
// right-hand cut always eats the LAST item; "↑↓ scroll · Ctrl+C quit" at 20
// columns becomes "↑↓ scroll · Ctrl+C…", which drops the escape hatch and keeps
// the nice-to-have. On a narrow window that is exactly backwards: the smaller
// the screen, the more the user needs the way out and the less they need to be
// told the wheel scrolls.
//
// So hints carry a rank and whole items are dropped, lowest rank first, until
// the rest fit. Every item is either fully readable or absent — never a word
// ending in an ellipsis.
type hint struct {
	text string
	// rank orders survival, not display: lower rank is dropped first. Display
	// order is the order items were appended, which is what keeps the bar
	// stable as items come and go.
	rank int
}

// Hint ranks. The gaps are deliberate — they leave room to slot something in
// without renumbering.
const (
	// How to stop the agent acting on its own. Outranks even the way out:
	// while full access is on, every frame the user cannot see this is a frame in
	// which tools are running unasked and they do not know how to stop it.
	rankFullAccess = 110
	// Which permission mode is on. Outranks the scroll hints: whether the next
	// tool asks first is something the user needs before they need anything
	// about scrolling.
	rankMode = 80
	// How to get out. Survives to the last column: a user who cannot see this
	// closes the terminal window.
	rankEscape = 100
	// How to stop what is happening now — nearly as urgent, and only shown
	// while there is something to stop.
	rankInterrupt = 90
	// Where you are, when you are somewhere unexpected. Only present while
	// scrolled away from the newest content, and then it is the way back.
	rankOrient = 70
	// What else the keyboard does. Genuinely useful, genuinely droppable.
	rankAffordance = 40
	// Who owns the mouse, and how to switch (Ctrl+T). Worth a column when
	// there is one to spare — a drag that stops at the window's edge needs a
	// way past it — but it loses to every hint that says what is happening
	// right now.
	rankSecondary = 25
	// The default "ask" mode and the key that leaves it. Worth a spare column,
	// but it is the one mode nobody has to be warned about, so it yields to
	// anything saying what is happening right now.
	rankDefaultMode = 30
	// How full the model's context is. A glance, until it is nearly full and
	// the next message may push turns out of view.
	rankContext     = 35
	rankContextFull = 75
	// The Connectors entry: the TUI's toolbar button, so it outlives the
	// scroll and mouse hints but yields to anything about the current state.
	rankToolbar = 50
)

// statusHints builds the hint list for the current state, in display order.
func (m ChatModel) statusHints() []hint {
	var hints []hint

	// The banner is the primary indicator; this is the belt to its braces, on
	// the one row that is always drawn.
	if m.fullAccess {
		hints = append(hints, hint{text: "/full-access off", rank: rankFullAccess})
	}
	// A /models download running in the background, so the user can keep
	// chatting and still see how far it is.
	if dl := m.downloadHint(); dl != "" {
		hints = append(hints, hint{text: dl, rank: rankMode + 1})
	}
	// A mode the user switched into outranks the scroll hints; the default one
	// only takes a column nothing else wanted.
	// A pending prompt names the mode itself, one row up.
	pending := m.confirmation != nil && m.confirmation.Pending()
	if mode := m.permissionModeStatus(); mode != "" && !(pending && m.permissionMode() == modeAsk) {
		rank := rankMode
		if m.permissionMode() == modeAsk {
			rank = rankDefaultMode
		}
		hints = append(hints, hint{text: mode, rank: rank})
	}

	if !m.followTail {
		hints = append(hints, hint{text: "End to jump to latest", rank: rankOrient})
	}

	// What the session has spent, on the one row that is always drawn. A cost
	// nobody sees until they think to ask for it is a cost nobody sees: the
	// point of putting it here is that it is in front of you while you decide
	// whether to ask the expensive follow-up.
	if spend := m.sessionSpendHint(); spend != "" {
		hints = append(hints, hint{text: spend, rank: rankSecondary})
	}
	if h, ok := m.contextHint(); ok {
		hints = append(hints, h)
	}

	// In an alt-screen app the wheel and the arrows are the ONLY way back to
	// earlier turns; a user who does not know that concludes history is gone.
	// The warm-up stage has no transcript to scroll or select — it replaces
	// the transcript entirely.
	if m.connectorsHintShown() {
		hints = append(hints, hint{text: connectorsHint, rank: rankToolbar})
	}
	if !(m.warming && !m.warmHidden) {
		hints = append(hints, hint{text: "↑↓/wheel scroll", rank: rankAffordance})
		// The terminal's drag-select stops at the window's edge; Ctrl+T is the
		// way to select (and copy) past it, and the way back.
		if m.confirmation == nil {
			text := "Ctrl+T scroll-select"
			if m.appMouse {
				text = "Ctrl+T terminal mouse"
			}
			hints = append(hints, hint{text: text, rank: rankSecondary})
		}
		// Folded detail nobody knows how to open is detail thrown away. Idle only:
		// mid-turn the row already says how to type on and how to stop.
		if m.hasWork() && !m.streaming && m.confirmation == nil {
			text := "Ctrl+O details"
			if m.expandWork {
				text = "Ctrl+O fold"
			}
			hints = append(hints, hint{text: text, rank: rankSecondary})
		}
		// One key to the result, offered only once there is one to open.
		if _, ok := m.newerDeliverable(); ok {
			if !m.streaming && m.confirmation == nil && !remoteSession() {
				hints = append(hints, hint{text: "Ctrl+F open file", rank: rankAffordance})
			}
		} else if _, ok := m.latestMediaCandidate(); ok {
			hints = append(hints,
				hint{text: "Ctrl+F open · Ctrl+G reveal", rank: rankSecondary},
			)
		}
	}

	switch {
	case m.pick.open:
		hints = append(hints, hint{text: "↑↓ pick · Enter copy · Esc cancel", rank: rankInterrupt})
	case m.sel.active && !m.sel.dragging:
		hints = append(hints, hint{text: "Enter copy · Esc clear", rank: rankOrient})
	}

	if m.confirmation != nil && m.confirmation.Pending() {
		// Esc denies here rather than cancels, so the usual hints would be
		// two answers to the same key on the same screen. With a message in
		// the composer the letters type, so the row names the keys that
		// still answer.
		//
		// The way out is NOT named here — rankEscape appends it below and
		// outranks everything, so spelling it again only got the bar saying
		// "Ctrl+C quits · Ctrl+C quit".
		if !m.answeringByLetter() {
			hints = append(hints, hint{text: "Tab then Enter answers", rank: rankInterrupt})
		} else {
			hints = append(hints, hint{text: "answer above", rank: rankInterrupt})
		}
	} else if m.warming && !m.warmHidden {
		// Esc does not cancel here — it shows the chat; see warmup.go.
		hints = append(hints,
			hint{text: "type ahead", rank: rankAffordance},
			hint{text: "Esc show chat", rank: rankInterrupt},
		)
	} else if m.startup.inFlight && m.startup.kind == StartupRestore {
		// Say what the wait is; Esc still cancels a streaming restore turn.
		hints = append(hints, hint{text: "restoring " + m.startup.model + "…", rank: rankAffordance})
		if m.streaming {
			hints = append(hints, hint{text: "Esc cancel", rank: rankInterrupt})
		}
	} else if m.streaming {
		// Worth advertising exactly when it applies: someone who believes the
		// composer is frozen never tries it.
		hints = append(hints,
			hint{text: "keep typing", rank: rankAffordance},
			hint{text: "Esc to interrupt", rank: rankInterrupt},
		)
	} else if m.readAloud != nil {
		// Playback is transient. A transcript entry would still offer to stop
		// it after the same command has switched back to starting a reading.
		hints = append(hints, hint{text: "Reading aloud · /read-aloud stops", rank: rankInterrupt})
	}

	hints = append(hints, hint{text: "Ctrl+C quit", rank: rankEscape})
	return hints
}

// fitHints joins what fits into width display columns, dropping whole items by
// ascending rank. Ties break toward the later item, so when two affordances
// compete the more contextual one — appended later — is the one kept.
//
// A width that cannot hold even the top-ranked item yields that item alone and
// lets the caller decide: the status bar clips it, which is the honest outcome
// for a terminal too narrow to say "Ctrl+C quit".
func fitHints(hints []hint, width int) string {
	if len(hints) == 0 {
		return ""
	}
	keep := make([]bool, len(hints))
	for i := range keep {
		keep[i] = true
	}

	for hintsWidth(hints, keep) > width {
		// Lowest rank still standing; on a tie the earliest, so the later
		// (more contextual) item outlives it.
		victim, found := -1, false
		for i, h := range hints {
			if !keep[i] {
				continue
			}
			if !found || h.rank < hints[victim].rank {
				victim, found = i, true
			}
		}
		if !found {
			break
		}
		keep[victim] = false

		// Everything has been dropped but one item that still does not fit.
		// Returning it whole beats returning nothing.
		if remaining(keep) == 1 {
			break
		}
	}

	var out []string
	for i, h := range hints {
		if keep[i] {
			out = append(out, h.text)
		}
	}
	return strings.Join(out, hintSeparator)
}

const hintSeparator = " · "

func hintsWidth(hints []hint, keep []bool) int {
	total, n := 0, 0
	for i, h := range hints {
		if !keep[i] {
			continue
		}
		total += ansi.StringWidth(h.text)
		n++
	}
	if n > 1 {
		total += (n - 1) * ansi.StringWidth(hintSeparator)
	}
	return total
}

func remaining(keep []bool) int {
	n := 0
	for _, k := range keep {
		if k {
			n++
		}
	}
	return n
}

// hintBudget is how many columns the hint may use on this terminal: whatever
// the status bar has left once the agent name and its dot and padding are
// accounted for.
func (m ChatModel) hintBudget() int {
	return components.StatusHintBudget(components.StatusBarState{
		AgentName:        m.agentIdentity(),
		Connected:        m.connected,
		Streaming:        m.streaming,
		AwaitingDecision: m.confirmation != nil && m.confirmation.Pending(),
	}, m.width)
}

// sessionSpendHint is the running cost for the status bar, or "" when there is
// nothing worth saying.
//
// Only for a provider that bills per token. A local model costs nothing to run
// again, so a spend line there is noise on the one row that always has to
// carry the way out — and a gateway the organisation already pays for is not
// the user's spend to watch either.
//
// Dollars when a price is configured, tokens otherwise — never a guessed rate.
func (m ChatModel) sessionSpendHint() string {
	if len(m.cost.turns) == 0 || !m.isMeteredModel() {
		return ""
	}
	_, _, _, in, out, cached, _ := m.cost.totals()
	if in+out == 0 {
		return ""
	}
	if price := lookupPrice(m.modelID); price != nil {
		// Three decimals keep the status bar narrow, but a real spend must
		// never render as "$0.000" — that reads as free, and the /cost view
		// would disagree with it.
		usd := price.totalUSD(in, cached, out)
		if usd < 0.0005 {
			return "<$0.001 this session"
		}
		return fmt.Sprintf("$%.3f this session", usd)
	}
	return fmt.Sprintf("%s tok this session", thousands(in+out))
}

// isMeteredModel reports whether this session's inference is billed per token
// to the user.
//
// Keyed on the provider rather than on modelRemote alone: "remote" and "the
// user pays per token" are different claims, and an AMD gateway is remote
// without being the user's bill. Claude is the other way round — it is the
// most obviously metered thing the TUI runs, and it carries no provider
// prefix on its model id, so it has to be recognised by its backend.
func (m ChatModel) isMeteredModel() bool {
	if !m.modelRemote {
		return false
	}
	return m.modelBackend == "claude" || strings.HasPrefix(m.modelID, "fireworks.")
}
