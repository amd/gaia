// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package providers

import (
	"context"
	"errors"
	"reflect"
	"strings"
	"testing"

	"github.com/charmbracelet/x/ansi"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/gaiamodel"
	"github.com/amd/gaia/tui/internal/lemonade"
	tea "github.com/charmbracelet/bubbletea"
)

const addedID = "user.Qwen3-0.6B-Q4_K_M-GGUF"

var passedReport = gaiamodel.Report{
	OK:  true,
	URL: "https://huggingface.co/unsloth/Qwen3-0.6B-GGUF",
	Checks: []gaiamodel.Check{
		{ID: "link", Label: "Hugging Face link", OK: true, Detail: "unsloth/Qwen3-0.6B-GGUF"},
		{ID: "architecture", Label: "Supported architecture", OK: true, Detail: "qwen3 runs on llama.cpp b10825"},
	},
	Variants: []gaiamodel.Variant{
		{Quant: "Q4_K_M", File: "Qwen3-0.6B-Q4_K_M.gguf", SizeGB: 0.4, Fits: true},
		{Quant: "Q8_0", File: "Qwen3-0.6B-Q8_0.gguf", SizeGB: 0.6, Fits: true},
	},
	ModelID:     addedID,
	DisplayName: "Qwen3-0.6B Q4_K_M",
	Quant:       "Q4_K_M",
	File:        "Qwen3-0.6B-Q4_K_M.gguf",
	SizeGB:      0.4,
}

// localModels opens the picker on the local list with one built-in and one added model.
func localModels(t *testing.T) Model {
	t.Helper()
	m := New("", 110, 40)
	m.stage = "models"
	added := &lemonade.Recommended{ID: addedID, Provider: "local", Label: "Qwen3-0.6B Q4_K_M",
		RegisterAs: addedID, Custom: true, SourceURL: passedReport.URL, Note: "added by you"}
	m.entries = []lemonade.Entry{
		{Model: lemonade.Model{ID: "Gemma-4-E4B-it-GGUF", Downloaded: true}, Listed: true, Fits: true},
		{Model: lemonade.Model{ID: "Qwen3-0.6B-Q4_K_M-GGUF", Downloaded: true, Size: 0.4}, Recommended: added, Listed: true, Fits: true},
	}
	return m
}

func pressKey(m Model, k string) (Model, tea.Cmd) {
	var msg tea.KeyMsg
	switch k {
	case "enter":
		msg = tea.KeyMsg{Type: tea.KeyEnter}
	case "esc":
		msg = tea.KeyMsg{Type: tea.KeyEsc}
	case "tab":
		msg = tea.KeyMsg{Type: tea.KeyTab}
	case "ctrl+a":
		msg = tea.KeyMsg{Type: tea.KeyCtrlA}
	case "ctrl+x":
		msg = tea.KeyMsg{Type: tea.KeyCtrlX}
	default:
		msg = tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(k), Paste: true}
	}
	next, cmd := m.Update(msg)
	return next.(Model), cmd
}

// feed runs cmd and any batch it returns, and feeds back the first message of type T.
func feed[T tea.Msg](t *testing.T, m Model, cmd tea.Cmd) (Model, T) {
	t.Helper()
	var zero T
	var walk func(tea.Cmd) (T, bool)
	walk = func(c tea.Cmd) (T, bool) {
		if c == nil {
			return zero, false
		}
		switch v := c().(type) {
		case tea.BatchMsg:
			for _, inner := range v {
				if got, ok := walk(inner); ok {
					return got, true
				}
			}
		case T:
			return v, true
		}
		return zero, false
	}
	got, ok := walk(cmd)
	if !ok {
		t.Fatalf("no %T came back", zero)
	}
	next, _ := m.Update(got)
	return next.(Model), got
}

func stubLinks(t *testing.T) *[]string {
	t.Helper()
	calls := []string{}
	oc, oa, or, om := checkLink, addLink, removeModel, linkCLIMissing
	linkCLIMissing = func() bool { return false }
	checkLink = func(_ context.Context, url, quant string) (gaiamodel.Report, error) {
		calls = append(calls, "check "+url+" "+quant)
		r := passedReport
		if quant != "" {
			r.File = quant
		}
		return r, nil
	}
	addLink = func(_ context.Context, url, quant string) (gaiamodel.Report, error) {
		calls = append(calls, "add "+url+" "+quant)
		return passedReport, nil
	}
	removeModel = func(_ *lemonade.Client, _ context.Context, id string) (lemonade.CustomRemoved, error) {
		calls = append(calls, "remove "+id)
		return lemonade.CustomRemoved{ID: id, DisplayName: "Qwen3-0.6B Q4_K_M"}, nil
	}
	t.Cleanup(func() { checkLink, addLink, removeModel, linkCLIMissing = oc, oa, or, om })
	return &calls
}

func TestAddedModelsHaveTheirOwnGroupAndNoStar(t *testing.T) {
	view := localModels(t).View()
	if !strings.Contains(view, "Added by you") || !strings.Contains(view, "Qwen3-0.6B Q4_K_M") {
		t.Fatalf("added group missing:\n%s", view)
	}
	if strings.Contains(view, "★ Qwen3-0.6B") {
		t.Error("an added model is not a recommendation")
	}
	if !strings.Contains(view, "ctrl+a add") {
		t.Errorf("the local list must offer adding from a link:\n%s", view)
	}
}

func TestPasteCheckThenAddALink(t *testing.T) {
	calls := stubLinks(t)
	m, _ := pressKey(localModels(t), "ctrl+a")
	if m.stage != "add" {
		t.Fatalf("ctrl+a opened %q", m.stage)
	}
	m, _ = pressKey(m, passedReport.URL+"?_sm_nck=1")
	m, cmd := pressKey(m, "enter")
	m, _ = feed[customCheckedMsg](t, m, cmd)
	view := m.View()
	if strings.Contains(view, "Supported architecture") {
		t.Errorf("passing checks must collapse to one line:\n%s", view)
	}
	for _, want := range []string{"✓ All 2 checks passed", "Enter adds Qwen3-0.6B Q4_K_M", "tab quantization"} {
		if !strings.Contains(view, want) {
			t.Errorf("view lacks %q:\n%s", want, view)
		}
	}
	// tab picks the next quantization and checks again.
	m, cmd = pressKey(m, "tab")
	m, _ = feed[customCheckedMsg](t, m, cmd)
	if m.addQuant != "Qwen3-0.6B-Q8_0.gguf" {
		t.Errorf("variant = %q after tab, want the Q8_0 file", m.addQuant)
	}
	m, cmd = pressKey(m, "enter")
	m, _ = feed[customCheckedMsg](t, m, cmd)
	if m.stage != "models" || m.focusID != addedID || !m.busy {
		t.Errorf("after adding: stage %q focus %q busy %v; want the list refreshing onto it", m.stage, m.focusID, m.busy)
	}
	want := []string{
		"check " + passedReport.URL + "?_sm_nck=1 ",
		"check " + passedReport.URL + "?_sm_nck=1 Qwen3-0.6B-Q8_0.gguf",
		"add " + passedReport.URL + "?_sm_nck=1 Qwen3-0.6B-Q8_0.gguf",
	}
	if strings.Join(*calls, "|") != strings.Join(want, "|") {
		t.Errorf("calls = %q, want %q", *calls, want)
	}
}

func TestARefusedLinkShowsWhyAndCannotBeAdded(t *testing.T) {
	calls := stubLinks(t)
	checkLink = func(_ context.Context, url, quant string) (gaiamodel.Report, error) {
		*calls = append(*calls, "check")
		return gaiamodel.Report{OK: false, Error: "'flint' is not supported by llama.cpp b10825",
			Checks: []gaiamodel.Check{{ID: "architecture", Label: "Supported architecture", OK: false,
				Detail: "'flint' is not supported by llama.cpp b10825"}}}, nil
	}
	m, _ := pressKey(localModels(t), "ctrl+a")
	m, _ = pressKey(m, "https://huggingface.co/unsloth/flint-GGUF")
	m, cmd := pressKey(m, "enter")
	m, _ = feed[customCheckedMsg](t, m, cmd)
	if !strings.Contains(m.View(), "✗ Supported architecture — 'flint' is not supported") {
		t.Fatalf("refusal not shown:\n%s", m.View())
	}
	// enter checks again rather than adding.
	m, cmd = pressKey(m, "enter")
	_, _ = feed[customCheckedMsg](t, m, cmd)
	if strings.Join(*calls, ",") != "check,check" {
		t.Errorf("calls = %q; a refused link must never be added", *calls)
	}
}

func TestEditingTheLinkDropsTheOldCheck(t *testing.T) {
	stubLinks(t)
	m, _ := pressKey(localModels(t), "ctrl+a")
	m, _ = pressKey(m, passedReport.URL)
	m, cmd := pressKey(m, "enter")
	m, _ = feed[customCheckedMsg](t, m, cmd)
	m, _ = pressKey(m, "x")
	if m.addReport != nil {
		t.Fatal("a check of another link must not carry over")
	}
}

func TestACheckThatCannotRunIsANote(t *testing.T) {
	stubLinks(t)
	checkLink = func(context.Context, string, string) (gaiamodel.Report, error) {
		return gaiamodel.Report{}, errors.New("the `gaia` CLI is not on PATH")
	}
	m, _ := pressKey(localModels(t), "ctrl+a")
	m, _ = pressKey(m, passedReport.URL)
	m, cmd := pressKey(m, "enter")
	m, _ = feed[customCheckedMsg](t, m, cmd)
	if m.busy || !strings.Contains(m.note, "not on PATH") || m.stage != "add" {
		t.Fatalf("want the reason as a note, still on the add step: %+v", m.note)
	}
}

func TestRemoveAnAddedModelAfterConfirming(t *testing.T) {
	calls := stubLinks(t)
	m := localModels(t)
	m.focus = 1
	if !strings.Contains(m.View(), "ctrl+x remove") {
		t.Errorf("an added row must offer removal:\n%s", m.View())
	}
	m, _ = pressKey(m, "ctrl+x")
	if m.stage != "remove" || !strings.Contains(m.View(), "Remove Qwen3-0.6B Q4_K_M?") ||
		!strings.Contains(m.View(), "download (0.4 GB) is deleted") {
		t.Fatalf("no confirmation:\n%s", m.View())
	}
	m, cmd := pressKey(m, "enter")
	m, _ = feed[customRemovedMsg](t, m, cmd)
	if m.stage != "models" || !m.busy || !strings.HasPrefix(m.afterRefresh, "Removed Qwen3-0.6B Q4_K_M") {
		t.Errorf("after removing: stage %q busy %v note %q", m.stage, m.busy, m.afterRefresh)
	}
	if strings.Join(*calls, ",") != "remove "+addedID {
		t.Errorf("calls = %q", *calls)
	}
}

func TestRemoveCanBeCancelledAndBuiltInsCannotBeRemoved(t *testing.T) {
	calls := stubLinks(t)
	m := localModels(t)
	m.focus = 1
	m, _ = pressKey(m, "ctrl+x")
	m, _ = pressKey(m, "esc")
	if m.stage != "models" {
		t.Fatalf("esc left stage %q", m.stage)
	}
	m.focus = 0
	m, _ = pressKey(m, "ctrl+x")
	if m.stage != "models" || !strings.Contains(m.note, "Only models you added") {
		t.Errorf("a built-in must not be removable: stage %q note %q", m.stage, m.note)
	}
	if len(*calls) != 0 {
		t.Errorf("nothing should have run: %q", *calls)
	}
}

func TestTheModelChatRunsOnCannotBeRemoved(t *testing.T) {
	calls := stubLinks(t)
	m := localModels(t).WithCurrentModel(addedID)
	m.focus = 1
	m, _ = pressKey(m, "ctrl+x")
	if m.stage != "models" || !strings.Contains(m.note, "the model this chat runs on") {
		t.Fatalf("stage %q note %q", m.stage, m.note)
	}
	if len(*calls) != 0 {
		t.Errorf("nothing should have run: %q", *calls)
	}
}

func TestTheListFocusesTheModelJustAdded(t *testing.T) {
	m := localModels(t)
	entries := m.entries
	m.focusID = addedID
	m.afterRefresh = "Added Qwen3-0.6B Q4_K_M."
	next, _ := m.Update(modelsMsg{source: m.client, entries: entries})
	m = next.(Model)
	if m.focus != 1 || m.note != "Added Qwen3-0.6B Q4_K_M." || m.focusID != "" {
		t.Errorf("focus %d note %q", m.focus, m.note)
	}
}

// #7694: with only gaia-cli and gaiacpp installed there is no `gaia` to check a
// link, so ctrl+a says so and offers the install page instead of a command.
func TestAddingALinkWithoutTheGaiaCLIOffersTheInstallPage(t *testing.T) {
	calls := stubLinks(t)
	linkCLIMissing = func() bool { return true }
	opened := []string{}
	origOpen := openInstallPage
	openInstallPage = func(u string) error { opened = append(opened, u); return nil }
	t.Cleanup(func() { openInstallPage = origOpen })

	m, cmd := pressKey(localModels(t), "ctrl+a")
	if m.stage != "add" || cmd != nil {
		t.Fatalf("ctrl+a opened %q (cmd %v)", m.stage, cmd)
	}
	view := ansi.Strip(m.View())
	for _, want := range []string{"needs GAIA's full install", "enter open install page"} {
		if !strings.Contains(view, want) {
			t.Errorf("view lacks %q:\n%s", want, view)
		}
	}
	if strings.Contains(view, "curl") || strings.Contains(view, "irm ") || strings.Contains(view, "gaia model") {
		t.Errorf("the screen names a command to run:\n%s", view)
	}
	m, _ = pressKey(m, passedReport.URL)
	if m.addInput.Value() != "" {
		t.Error("a link was typed into a screen that can't check it")
	}
	m, _ = pressKey(m, "enter")
	if !reflect.DeepEqual(opened, []string{catalog.InstallerURL}) {
		t.Errorf("opened %q, want the install page", opened)
	}
	if len(*calls) != 0 {
		t.Errorf("a link check ran with no CLI: %q", *calls)
	}
	if !strings.Contains(m.View(), "Opened GAIA's install page") {
		t.Errorf("no word that the page opened:\n%s", m.View())
	}
}

// Removing an added model needs no `gaia` CLI.
func TestRemovingWorksWithoutTheGaiaCLI(t *testing.T) {
	calls := stubLinks(t)
	linkCLIMissing = func() bool { return true }
	m := localModels(t)
	m.focus = 1
	m, _ = pressKey(m, "ctrl+x")
	m, cmd := pressKey(m, "enter")
	m, _ = feed[customRemovedMsg](t, m, cmd)
	if !reflect.DeepEqual(*calls, []string{"remove " + addedID}) {
		t.Errorf("calls = %q", *calls)
	}
}

// Qwen4 on Loom shows its Experimental tag in the list and, once focused, the
// warning that it may crash and what to switch to.
func TestTheLocalPickerTagsAnExperimentalModel(t *testing.T) {
	var loom *lemonade.Recommended
	for _, r := range lemonade.RecommendedFor("local") {
		if r.ID == "Qwen4-35B-A3B-UD-Q4_K_XL-Loom" {
			loom = &r
		}
	}
	if loom == nil {
		t.Fatal("recommended_models.json lost Qwen4-35B-A3B-UD-Q4_K_XL-Loom")
	}
	m := New("", 140, 40)
	m.stage = "models"
	m.entries = []lemonade.Entry{
		{Model: lemonade.Model{ID: "Qwen4-35B-A3B-UD-Q4_K_XL-Loom", Recipe: "loom", Downloaded: true, Size: 39.2}, Recommended: loom, Listed: true, Fits: true},
		{Model: lemonade.Model{ID: "Gemma-4-E4B-it-GGUF", Downloaded: true}, Listed: true, Fits: true},
	}
	view := m.View()
	if !strings.Contains(view, "· "+lemonade.ExperimentalTag) {
		t.Fatalf("no Experimental tag:\n%s", view)
	}
	if strings.Contains(view, "★ Qwen4") {
		t.Fatalf("an experimental model is starred as recommended:\n%s", view)
	}
	if !strings.Contains(view, lemonade.ExperimentalWarning) {
		t.Fatalf("focused on Qwen4 on Loom, the warning is missing:\n%s", view)
	}
	m.focus = 1
	if strings.Contains(m.View(), lemonade.ExperimentalWarning) {
		t.Fatal("the warning shows for a model that is not experimental")
	}
}
