// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
package agents

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/amd/gaia/tui/internal/catalog"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/x/ansi"
)

// stubLister is a HubAgentLister the tests fully control — no daemon, no
// network.
type stubLister struct {
	catalogOut *catalog.HubCatalog
	catalogErr error
	agentsOut  []catalog.AgentRuntime
	agentsErr  error
}

func (s *stubLister) Catalog(ctx context.Context, start, installedOnly, refresh bool) (*catalog.HubCatalog, error) {
	return s.catalogOut, s.catalogErr
}
func (s *stubLister) Agents(ctx context.Context, start bool) ([]catalog.AgentRuntime, error) {
	return s.agentsOut, s.agentsErr
}

func loadSync(m Model) Model {
	msg := m.load()()
	next, _ := m.Update(msg)
	return next.(Model)
}

// rowFields locates the row whose id token is id and returns everything from
// that token onward, split on whitespace — name, version, state, in that
// column order. Locating by id (rather than asserting the whole view as one
// blob) is what lets a test tie a value to the row it actually came from, so
// swapping two rows' running/stopped fails here instead of passing.
func rowFields(t *testing.T, view, id string) []string {
	t.Helper()
	for _, line := range strings.Split(ansi.Strip(view), "\n") {
		fields := strings.Fields(line)
		for i, tok := range fields {
			if tok == id {
				return fields[i:]
			}
		}
	}
	t.Fatalf("no row for id %q in view: %s", id, view)
	return nil
}

func TestPopulatedListShowsIDNameVersionAndState(t *testing.T) {
	client := &stubLister{
		catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{
			{ID: "gaia", Name: "GAIA", InstalledVersion: "0.2.0"},
			{ID: "notes", Name: "Notes", InstalledVersion: "0.1.3"},
		}},
		agentsOut: []catalog.AgentRuntime{
			{AgentID: "gaia", State: "running"},
			{AgentID: "notes", State: "stopped"},
		},
	}
	m := loadSync(New(client, 80, 24))
	view := m.View()

	gaia := rowFields(t, view, "gaia")
	if len(gaia) < 4 || gaia[1] != "GAIA" || gaia[2] != "v0.2.0" || gaia[3] != "running" {
		t.Fatalf("gaia row wrong: %v", gaia)
	}
	notes := rowFields(t, view, "notes")
	if len(notes) < 4 || notes[1] != "Notes" || notes[2] != "v0.1.3" || notes[3] != "stopped" {
		t.Fatalf("notes row wrong: %v", notes)
	}
}

func TestZeroInstalledAgentsShowsVerbatimMessage(t *testing.T) {
	client := &stubLister{catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{}}}
	m := loadSync(New(client, 80, 24))
	assertOnlyFlagshipMessage(t, m.View())
}

func TestUncachedHubIndexUsesLocallyKnownDisplayName(t *testing.T) {
	client := &stubLister{
		// Mirrors the daemon's fallback when the hub index has never been
		// cached: src/gaia/daemon/sidecars/install.py:207 returns
		// {"id": id, "name": id}.
		catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{
			{ID: "gaia", Name: "gaia"},
			{ID: "notes", Name: "notes"},
		}},
		agentsOut: []catalog.AgentRuntime{{AgentID: "gaia", State: "running"}},
	}
	m := loadSync(New(client, 80, 24))
	view := m.View()

	gaia := rowFields(t, view, "gaia")
	if len(gaia) < 2 || gaia[1] != "GAIA" {
		t.Fatalf("expected known display name GAIA, got: %v", gaia)
	}
	// An id this binary does not ship is never given a guessed name.
	notes := rowFields(t, view, "notes")
	if len(notes) < 2 || notes[1] != "notes" {
		t.Fatalf("expected the id verbatim for an unknown agent, got: %v", notes)
	}
}

func TestOnlyFlagshipInstalledShowsVerbatimMessage(t *testing.T) {
	client := &stubLister{
		catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{{ID: "gaia", Name: "GAIA"}}},
	}
	m := loadSync(New(client, 80, 24))
	assertOnlyFlagshipMessage(t, m.View())
}

// GAIA ships one agent, and terminal-only installs have no `gaia` CLI, so the
// panel must not offer an install command.
func assertOnlyFlagshipMessage(t *testing.T, view string) {
	t.Helper()
	if !strings.Contains(view, "Only the GAIA agent is installed.") {
		t.Fatalf("missing only-flagship message: %s", view)
	}
	if strings.Contains(view, "gaia hub") || strings.Contains(view, "Install another") {
		t.Fatalf("panel names an install command: %s", view)
	}
}

func TestDaemonUnreachableShowsActionableErrorNotEmptyList(t *testing.T) {
	client := &stubLister{catalogErr: &daemonDownError{}}
	m := loadSync(New(client, 80, 24))
	view := m.View()
	if !strings.Contains(view, "Could not list installed agents") || !strings.Contains(view, "start one") {
		t.Fatalf("error path is not actionable: %s", view)
	}
	if len(m.rows) != 0 {
		t.Fatal("error path should not report an empty success")
	}
}

type daemonDownError struct{}

func (e *daemonDownError) Error() string {
	return "no GAIA daemon is registered. start one with `gaia daemon start`."
}

func TestSelectionAndCancelKeys(t *testing.T) {
	client := &stubLister{
		catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{
			{ID: "gaia", Name: "GAIA"},
			{ID: "notes", Name: "Notes"},
		}},
		agentsOut: []catalog.AgentRuntime{{AgentID: "gaia", State: "running"}, {AgentID: "notes", State: "stopped"}},
	}
	m := loadSync(New(client, 80, 24))

	next, _ := m.Update(tea.KeyMsg{Type: tea.KeyDown})
	m = next.(Model)
	if m.selected != 1 {
		t.Fatalf("down did not move selection: %d", m.selected)
	}

	before := m.ctx
	next, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEnter})
	m = next.(Model)
	sel, ok := cmd().(SelectedMsg)
	if !ok || sel.ID != "notes" {
		t.Fatalf("enter did not select the highlighted row: %+v", sel)
	}
	// Selection drops the fetch that was in flight...
	if before.Err() == nil {
		t.Error("selection did not cancel the load that was in flight")
	}
	// ...but leaves the panel itself live, so a host that re-shows it after an
	// abandoned switch still has a working list.
	if m.ctx.Err() != nil {
		t.Error("selection left the panel's own context cancelled, which makes it deaf to every later key")
	}
}

func TestEscCancelsWithoutSelecting(t *testing.T) {
	client := &stubLister{catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{{ID: "gaia", Name: "GAIA"}}}}
	m := loadSync(New(client, 80, 24))
	_, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEsc})
	if _, ok := cmd().(ClosedMsg); !ok {
		t.Fatal("esc did not close the panel")
	}
}

func TestAbandonedLoadResultsCannotLandOnTheCurrentList(t *testing.T) {
	m := New(&stubLister{catalogOut: &catalog.HubCatalog{}}, 80, 24)
	stale := m.gen
	m.abandonLoad()

	next, _ := m.Update(loadedMsg{gen: stale, rows: []row{{id: "stale"}}})
	m = next.(Model)
	if len(m.rows) != 0 {
		t.Fatal("a result from an abandoned load overwrote the current list")
	}

	// ...while the load that IS current still lands.
	next, _ = m.Update(loadedMsg{gen: m.gen, rows: []row{{id: "gaia"}}})
	if len(next.(Model).rows) != 1 {
		t.Fatal("the current load's result was dropped")
	}
}

func TestPanelNeverOutgrowsItsWindow(t *testing.T) {
	client := &stubLister{
		catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{
			{ID: "gaia", Name: "GAIA"}, {ID: "notes", Name: "Notes"}, {ID: "another", Name: "Another"},
		}},
		agentsOut: []catalog.AgentRuntime{{AgentID: "gaia", State: "running"}},
	}
	for _, size := range [][2]int{{80, 24}, {40, 10}, {20, 6}} {
		m := loadSync(New(client, size[0], size[1]))
		for _, line := range strings.Split(ansi.Strip(m.View()), "\n") {
			if ansi.StringWidth(line) > size[0] {
				t.Fatalf("overflow at %v: %q", size, line)
			}
		}
	}
}

var _ error = (*daemonDownError)(nil)

// A selection the host does not follow through on must leave the panel
// usable. Found on a real machine, not in a test: picking an agent, backing
// out of its readiness gate, and landing back on this panel left Esc — and
// every other key — doing nothing, with no way out of the list.
func TestThePanelStaysUsableAfterAnAbandonedSelection(t *testing.T) {
	client := &stubLister{
		catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{
			{ID: "gaia", Name: "GAIA", InstalledVersion: "0.2.0"},
			{ID: "notes", Name: "Notes", InstalledVersion: "0.1.3"},
		}},
		agentsOut: []catalog.AgentRuntime{{AgentID: "gaia", State: "running"}},
	}
	m := loadSync(New(client, 80, 24))

	picked, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEnter})
	m = picked.(Model)
	if cmd == nil {
		t.Fatal("test setup: Enter should have emitted a SelectedMsg")
	}
	if _, ok := cmd().(SelectedMsg); !ok {
		t.Fatal("test setup: Enter should have emitted a SelectedMsg")
	}

	// The host kept this panel rather than replacing it — Esc must still work.
	closed, cmd := m.Update(tea.KeyMsg{Type: tea.KeyEsc})
	if cmd == nil {
		t.Fatal("Esc after an abandoned selection produced no command — the panel cannot be closed")
	}
	if _, ok := cmd().(ClosedMsg); !ok {
		t.Fatal("Esc after an abandoned selection did not emit ClosedMsg")
	}

	// ...and so must navigation, so the list is not merely dismissible-but-dead.
	moved, _ := closed.(Model).Update(tea.KeyMsg{Type: tea.KeyDown})
	if moved.(Model).selected == 0 {
		t.Error("the panel stopped responding to navigation after an abandoned selection")
	}
}

// A panel that was closed while its list fetch was still in flight must not be
// able to overwrite the NEXT panel's list when that fetch finally returns.
// Reproduced on review: with a per-panel counter both panels start at zero, so
// the dead panel's "context canceled" error landed on the fresh one.
func TestAStalePanelsLoadCannotLandOnTheNextPanel(t *testing.T) {
	first := New(&stubLister{catalogOut: &catalog.HubCatalog{}}, 80, 24)
	inFlight := first.gen // the generation its Init() load is carrying
	first.abandonLoad()   // user pressed Esc while it was still loading

	second := New(&stubLister{catalogOut: &catalog.HubCatalog{}}, 80, 24)
	next, _ := second.Update(loadedMsg{gen: inFlight, err: context.Canceled})
	second = next.(Model)

	if second.loadErr != "" {
		t.Fatalf("a closed panel's abandoned load reached the next panel: %q", second.loadErr)
	}
	if !second.loading {
		t.Error("the fresh panel stopped showing its own load as in-progress")
	}
}

// A list taller than the window showed only its tail, so the highlighted agent
// at the top (or middle) was off screen and Enter picked a row you could not see.
func TestSelectedAgentStaysVisibleInALongList(t *testing.T) {
	entries := []catalog.HubEntry{{ID: "gaia", Name: "GAIA"}}
	for i := 0; i < 30; i++ {
		entries = append(entries, catalog.HubEntry{ID: fmt.Sprintf("agent-%02d", i), Name: "Agent"})
	}
	for _, width := range []int{30, 80} {
		m := loadSync(New(&stubLister{catalogOut: &catalog.HubCatalog{Agents: entries}}, width, 12))
		for i := 0; i < len(entries); i++ {
			view := ansi.Strip(m.View())
			if !strings.Contains(view, "› "+m.rows[m.selected].id) {
				t.Fatalf("width %d: selected %q is off screen:\n%s", width, m.rows[m.selected].id, view)
			}
			if n := strings.Count(view, "\n") + 1; n > 12 {
				t.Fatalf("width %d: %d lines in a 12-line window", width, n)
			}
			next, _ := m.Update(tea.KeyMsg{Type: tea.KeyDown})
			m = next.(Model)
		}
	}
}

// The warning lines come after the rows, and the panel keeps only its tail
// when it is too short, so a long warning must not push the selected row out.
func TestASelectedRowStaysVisibleBesideInstallWarnings(t *testing.T) {
	writeCorruptInstall(t, "broken")
	client := &stubLister{catalogOut: &catalog.HubCatalog{Agents: []catalog.HubEntry{
		{ID: "gaia", Name: "GAIA"}, {ID: "alpha", Name: "Alpha"}, {ID: "bravo", Name: "Bravo"},
		{ID: "charlie", Name: "Charlie"}, {ID: "delta", Name: "Delta"}, {ID: "echo", Name: "Echo"},
	}}}
	const width, height = 40, 14

	view := ansi.Strip(loadSync(New(client, width, height)).View())

	if !strings.Contains(view, "› gaia") {
		t.Fatalf("the selected row was cropped off the panel:\n%s", view)
	}
	if !strings.Contains(view, "! ") {
		t.Fatalf("the install warning is missing:\n%s", view)
	}
	if n := len(strings.Split(view, "\n")); n > height {
		t.Fatalf("the panel is %d lines, taller than its %d-line window:\n%s", n, height, view)
	}
}

// writeCorruptInstall leaves an install record GAIA cannot read, the way an
// interrupted install or a damaged disk does.
func writeCorruptInstall(t *testing.T, id string) {
	t.Helper()
	home := t.TempDir()
	dir := filepath.Join(home, ".gaia", "agents", id)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, catalog.SentinelName), []byte("{"), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GAIA_HOME", "")
	t.Setenv("HOME", home)
	if runtime.GOOS == "windows" {
		t.Setenv("USERPROFILE", home)
	}
}

func TestAnUnreadableInstallIsNamedNotDropped(t *testing.T) {
	writeCorruptInstall(t, "notes")
	client := &stubLister{catalogOut: &catalog.HubCatalog{}}

	view := ansi.Strip(loadSync(New(client, 120, 30)).View())

	if !strings.Contains(view, "'notes' is not listed as installed") || !strings.Contains(view, "reinstall it") {
		t.Fatalf("the panel dropped the unreadable install silently:\n%s", view)
	}
}
