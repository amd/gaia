// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"context"
	"fmt"
	"reflect"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/lemonade"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// `/features` chooses which parts of the agent run (catalog/harness_modes.json),
// saved to config.json as harness_mode and harness_parts; no saved mode is
// automatic. The agent reads them only when it starts, so a change asks the
// host to relaunch it.
const (
	featuresCommand = "/features"
	featuresAuto    = "auto"
)

// featuresStartOver is the way out of saved features that cannot be read, from a chat.
const featuresStartOver = " Or run /features full here to start over."

// FeaturesChangedMsg asks the host to relaunch the agent so saved features take effect.
type FeaturesChangedMsg struct{}

func isFeaturesCommand(query string) bool {
	trimmed := strings.TrimSpace(query)
	return trimmed == featuresCommand || strings.HasPrefix(trimmed, featuresCommand+" ")
}

// featurePart is how /features describes one part. featureWhat writes the
// line for the parts with no what here: theirs depends on the session.
type featurePart struct {
	title string
	what  string
	// short names the part inside a sentence; plural is whether it takes "are".
	short  string
	plural bool
}

var featureParts = map[string]featurePart{
	"memory":            {title: "Remember things across chats", what: "Keeps what you tell it from one chat to the next.", short: "memory"},
	"document_search":   {title: "Search documents by meaning", short: "document search"},
	"image_reading":     {title: "Image reading", short: "image reading"},
	"web":               {title: "Look things up on the web", what: "Searches the web and reads pages.", short: "web lookups", plural: true},
	"skills":            {title: "Skills", what: "Follows installed step-by-step skills for tasks like research and reports.", short: "skills", plural: true},
	"pictures":          {title: "Create pictures", what: "Makes images from a description.", short: "picture creation"},
	"media":             {title: "Create music and speech", what: "Makes music, sound effects and read-aloud audio, and transcribes recordings.", short: "sound creation"},
	"email":             {title: "Email and calendar", what: "Reads connected mail and calendars.", short: "email and calendar"},
	"helpers":           {title: "Helper agents", what: "Hands side tasks to helper agents that work at the same time.", short: "helper agents", plural: true},
	"full_model_server": {title: "Full-size model server"},
}

// FeaturesNotice tells the user, once, that GAIA picked less than Full for
// this PC: the parts that are off on harness, and how to get them back. The
// model server's size is left out; it is not something the agent stops doing.
func FeaturesNotice(setup catalog.HarnessSetup, harness string) string {
	var off []string
	plural := false
	for _, p := range catalog.HarnessParts() {
		if setup.On(p.ID) || !p.AppliesToHarness(harness) || p.ID == catalog.FullModelServerPart {
			continue
		}
		off = append(off, featureParts[p.ID].short)
		plural = featureParts[p.ID].plural
	}
	text := "GAIA is running in " + featureModeLabel(setup.Mode)
	if setup.AutoReason == catalog.AutoReasonModel {
		text += " " + featureAutoReason(setup)
	} else {
		text += " on this PC to save memory"
	}
	switch len(off) {
	case 0:
		text += "."
	case 1:
		verb := "is"
		if plural {
			verb = "are"
		}
		text += ": " + off[0] + " " + verb + " off."
	default:
		text += ": " + strings.Join(off[:len(off)-1], ", ") + " and " + off[len(off)-1] + " are off."
	}
	return text + " Type /features full to use everything, or /features to see the parts."
}

// WithFeaturesNotice puts FeaturesNotice for this session's agent in the transcript.
func (m ChatModel) WithFeaturesNotice(setup catalog.HarnessSetup) ChatModel {
	return m.WithNotice(FeaturesNotice(setup, m.featureHarness()))
}

// featureTwinTimeout bounds asking Lemonade for a text-only build from the
// update loop: a listing and an instant registration on this PC.
const featureTwinTimeout = 5 * time.Second

// featureChatModel is model as the saved features run it on the Lemonade at
// base (preflight.FeatureChatModel). A var so tests need no server.
var featureChatModel = func(base, model string) string {
	ctx, cancel := context.WithTimeout(context.Background(), featureTwinTimeout)
	defer cancel()
	return preflight.FeatureChatModel(ctx, base, model)
}

// syncFeatureChatModel points the saved chat model at the build the saved features run.
var syncFeatureChatModel = func() (preflight.ChatModelSync, error) {
	ctx, cancel := context.WithTimeout(context.Background(), featureTwinTimeout)
	defer cancel()
	return preflight.SyncChatModel(ctx)
}

// followFeatures is the model a pick or `/model <id>` really switches to: the
// text-only twin while image reading is off. It says so when that differs.
func (m *ChatModel) followFeatures(model string) string {
	run := featureChatModel(m.lemonadeBaseURL, model)
	if run != model {
		m.AppendStatus(fmt.Sprintf("Image reading is off, so chat uses %s (%s), the same model without picture reading.",
			lemonade.LocalLabel(run), run))
	}
	return run
}

var featureModeLabels = map[string]string{"light": "Light", "balanced": "Balanced", "full": "Full"}

func featureModeLabel(mode string) string {
	if l, ok := featureModeLabels[mode]; ok {
		return l
	}
	return mode
}

// featureHarness is the harness this session runs: gaiacpp or gaiapy.
func (m ChatModel) featureHarness() string {
	if m.nativeAgent() {
		return catalog.NativeAgentBinary
	}
	return catalog.PythonAgentChoice
}

func gbText(mb int) string {
	return fmt.Sprintf("%.1f GB", float64(mb)/1024)
}

// featureAutoReason is why automatic picked the mode, in plain words.
func featureAutoReason(setup catalog.HarnessSetup) string {
	switch setup.AutoReason {
	case catalog.AutoReasonModel:
		return "because the chat model is " + lemonade.LocalLabel(setup.Host.ChatModel)
	case catalog.AutoReasonCloud:
		return "because the chat model runs in the cloud"
	case catalog.AutoReasonRAM:
		if setup.Host.RAMGB != nil {
			return fmt.Sprintf("for this PC (%.0f GB of memory)", *setup.Host.RAMGB)
		}
	}
	return "(could not read this PC's memory)"
}

// featuresHead names the mode, and when nobody chose it, why GAIA did.
func featuresHead(setup catalog.HarnessSetup) string {
	head := featureModeLabel(setup.Mode)
	if setup.Customized() {
		head += " (customized)"
	}
	if setup.Auto {
		return head + ", chosen automatically " + featureAutoReason(setup)
	}
	// A chosen mode: say what GAIA would pick when that differs.
	mode, why := catalog.AutoHarnessMode(setup.Host)
	if mode != setup.Mode && why != catalog.AutoReasonUnknownRAM {
		pick := setup
		pick.AutoReason = why
		head += ". Recommended: " + featureModeLabel(mode) + " " + featureAutoReason(pick)
	}
	return head
}

// unreliableWhy is what GAIA knows against part on the chat model, or "".
func unreliableWhy(part string, setup catalog.HarnessSetup) string {
	switch setup.Unreliable[part] {
	case "failed_tests":
		return "This model did not pass GAIA's tests for it."
	case "not_tested":
		return "This model has not been tested for it yet."
	}
	return ""
}

// featureNote says why part is off when the user did not turn it off, or that
// it is on but not reliable on the chat model; "" when there is nothing to
// say. A part this agent never uses keeps its own note.
func featureNote(p catalog.HarnessPart, setup catalog.HarnessSetup, harness string) string {
	if !p.AppliesToHarness(harness) {
		return ""
	}
	model, why := lemonade.LocalLabel(setup.Model), unreliableWhy(p.ID, setup)
	_, changed := setup.Overrides[p.ID]
	switch {
	case setup.On(p.ID) && why != "":
		return "Not reliable on " + model + ". " + why
	case setup.On(p.ID) || changed || !setup.Auto:
		return ""
	case setup.OffForModel(p.ID):
		return strings.TrimSpace("Not offered on "+model+". A larger chat model gets it. "+why) +
			" /features on " + p.ID + " turns it on anyway."
	}
	return "Off to save memory on this PC."
}

// unreliableParts names the parts that are on for harness but not reliable on
// the chat model, as a sentence, or "".
func unreliableParts(setup catalog.HarnessSetup, harness string) string {
	var names []string
	for _, p := range catalog.HarnessParts() {
		if setup.On(p.ID) && p.AppliesToHarness(harness) && unreliableWhy(p.ID, setup) != "" {
			names = append(names, featureParts[p.ID].short)
		}
	}
	if len(names) == 0 {
		return ""
	}
	return " Not reliable on " + lemonade.LocalLabel(setup.Model) + ": " + strings.Join(names, ", ") + "."
}

// featuresMoved is the one line a model switch earns when it changed what
// automatic runs on harness, or "".
func featuresMoved(before, after catalog.HarnessSetup, harness string) string {
	var on, off []string
	for _, p := range catalog.HarnessParts() {
		switch {
		case before.On(p.ID) == after.On(p.ID) || !p.AppliesToHarness(harness):
		case after.On(p.ID):
			on = append(on, strings.ToLower(featureTitle(p.ID)))
		default:
			off = append(off, strings.ToLower(featureTitle(p.ID)))
		}
	}
	var changes []string
	if len(on) > 0 {
		changes = append(changes, "now on: "+strings.Join(on, ", "))
	}
	if len(off) > 0 {
		changes = append(changes, "now off: "+strings.Join(off, ", "))
	}
	if len(changes) == 0 {
		return ""
	}
	return fmt.Sprintf("Features: %s %s; %s. See /features.",
		featureModeLabel(after.Mode), featureAutoReason(after), strings.Join(changes, "; "))
}

// featureTitle names a part in a list.
func featureTitle(part string) string {
	if s := featureParts[part].short; s != "" {
		return s
	}
	return featureParts[part].title
}

// featureWhat is the line under one part: what it does and what turning it off saves.
func featureWhat(p catalog.HarnessPart, setup catalog.HarnessSetup, harness, chatModel string) string {
	info := featureParts[p.ID]
	if !p.AppliesToHarness(harness) {
		return strings.TrimSpace(info.what + " Not used by the " + catalog.HarnessLabel(harness) + " agent.")
	}
	switch p.ID {
	case "document_search":
		what := fmt.Sprintf("Add documents to your library and search them by meaning. "+
			"Off: no document library, and the %s search model is never loaded.", gbText(catalog.EmbedderMB()))
		off := setup
		off.Parts = map[string]bool{}
		for k, v := range setup.Parts {
			off.Parts[k] = v && k != p.ID
		}
		if off.NeedsEmbedder(harness) {
			what += " Memory uses that model too, so it stays loaded while memory is on."
		}
		return what
	case catalog.ImageReadingPart:
		const what = "Lets GAIA read pictures and scans. Off: GAIA stops reading images"
		if chatModel != "" && !catalog.HasTextBuild(chatModel) {
			return fmt.Sprintf("%s. %s has no text-only build, so turning this off saves no memory.",
				what, lemonade.LocalLabel(chatModel))
		}
		return fmt.Sprintf("%s, and chat uses the model's text-only build, about %s less memory.", what, gbText(p.SavesMB))
	case catalog.FullModelServerPart:
		return fmt.Sprintf("On: the chat model loads with its usual window. "+
			"Off: a smaller model server that loads it with a %dK window at most, about %s less memory.",
			catalog.CompactContext/1024, gbText(p.SavesMB))
	}
	var bits []string
	if p.SavesMB > 0 {
		bits = append(bits, "about "+gbText(p.SavesMB))
	}
	if p.LoadsEmbedder(harness) {
		bits = append(bits, fmt.Sprintf(
			"the %s embedder (the model behind memory and document search) once both are off",
			gbText(catalog.EmbedderMB())))
	}
	if len(bits) == 0 {
		return info.what + " Off saves little memory; it only stops the agent doing this."
	}
	return info.what + " Off saves " + strings.Join(bits, ", plus ") + "."
}

// featuresListing is /features alone: the mode, and every part with what it does.
func featuresListing(setup catalog.HarnessSetup, harness, path, chatModel string) string {
	var b strings.Builder
	fmt.Fprintf(&b, "Features: %s\n", featuresHead(setup))
	if setup.Auto && !setup.Measured {
		fmt.Fprintf(&b, "GAIA has not measured %s at this size yet, so this is a default.\n", lemonade.LocalLabel(setup.Model))
	}
	fmt.Fprintf(&b, "This session runs the %s agent (%s).\n", catalog.HarnessLabel(harness), harness)
	if saved := setup.SavedMB(harness, chatModel); saved > 0 {
		fmt.Fprintf(&b, "Saves about %s of memory against Full on this agent.\n", gbText(saved))
	}
	for _, p := range catalog.HarnessParts() {
		state := "on "
		marker := "●"
		if !setup.On(p.ID) {
			state, marker = "off", "○"
		}
		note := ""
		if _, changed := setup.Overrides[p.ID]; changed {
			note = " · changed from " + featureModeLabel(setup.Mode)
		}
		fmt.Fprintf(&b, "\n%s %s  %s (%s)%s\n", marker, state, featureParts[p.ID].title, p.ID, note)
		fmt.Fprintf(&b, "      %s\n", featureWhat(p, setup, harness, chatModel))
		if note := featureNote(p, setup, harness); note != "" {
			fmt.Fprintf(&b, "      %s\n", note)
		}
	}
	fmt.Fprintf(&b, "\nChoose a mode with /features %s, or /features %s to let GAIA choose for this PC; "+
		"turn one part on or off with /features on|off <part>; /features reset undoes those. "+
		"Saved in %s and shared with the Agent UI.",
		strings.Join(catalog.HarnessModes(), "|"), featuresAuto, path)
	return b.String()
}

func featuresUsage() string {
	ids := strings.Join(catalog.HarnessPartIDs(), ", ")
	return fmt.Sprintf("Use /features, /features %s, /features %s, /features on <part>, /features off <part> or /features reset. Parts: %s.",
		strings.Join(catalog.HarnessModes(), ", "), featuresAuto, ids)
}

// modelChangeLines says which build the chat model moved to, once per model.
func modelChangeLines(changes []preflight.ModelChange) []string {
	var lines []string
	seen := map[string]bool{}
	for _, c := range changes {
		if seen[c.Now] {
			continue
		}
		seen[c.Now] = true
		if _, twin := catalog.VisionOriginal(c.Now); twin {
			lines = append(lines, fmt.Sprintf("The chat model is now %s (%s): the same model without picture reading, about %s less memory.",
				lemonade.LocalLabel(c.Now), c.Now, gbText(imageReadingSavesMB())))
		} else {
			lines = append(lines, fmt.Sprintf("The chat model is now %s (%s), which reads pictures.",
				lemonade.LocalLabel(c.Now), c.Now))
		}
	}
	return lines
}

func imageReadingSavesMB() int {
	p, _ := catalog.HarnessPartNamed(catalog.ImageReadingPart)
	return p.SavesMB
}

// modelHeldLines says which chat model stayed on its vision build, and why, once per model.
func modelHeldLines(held []preflight.HeldModel) []string {
	var lines []string
	seen := map[string]bool{}
	for _, h := range held {
		if seen[h.Model] {
			continue
		}
		seen[h.Model] = true
		lines = append(lines, fmt.Sprintf("Image reading is off, so GAIA no longer reads images, but the chat model stays %s (%s) "+
			"and that saves no memory yet: %v. GAIA tries again the next time it starts.",
			lemonade.LocalLabel(h.Model), h.Model, h.Why))
	}
	return lines
}

// runFeaturesCommand answers /features with arg, the text after the command.
func (m ChatModel) runFeaturesCommand(arg string) (tea.Model, tea.Cmd) {
	if m.agentID != setupAgentID {
		m.appendFeaturesError(m.agentName + " has no features to choose. /features is for the GAIA agent.")
		m.updateViewport()
		return m, nil
	}
	fields := strings.Fields(strings.ToLower(arg))
	harness := m.featureHarness()
	before, path, readErr := preflight.ReadHarnessSetup()

	if len(fields) == 0 {
		if readErr != nil {
			m.appendFeaturesError("Your saved features cannot be read: " + readErr.Error() + featuresStartOver)
		} else {
			m.AppendStatus(featuresListing(before, harness, path, lemonade.GaiaChatModel()))
		}
		m.updateViewport()
		return m, nil
	}

	var write func() (catalog.HarnessSetup, string, error)
	// done reads the saved setup: automatic names the mode it picked.
	var done func(after catalog.HarnessSetup) string
	switch verb := fields[0]; {
	case len(fields) == 1 && isFeatureMode(verb):
		write = func() (catalog.HarnessSetup, string, error) { return preflight.WriteHarnessMode(verb) }
		done = func(after catalog.HarnessSetup) string {
			return "Features set to " + featureModeLabel(verb) + "." + unreliableParts(after, harness)
		}
	case len(fields) == 1 && verb == featuresAuto:
		write = preflight.ClearHarnessMode
		done = func(after catalog.HarnessSetup) string { return "Features are automatic: " + featuresHead(after) + "." }
	case len(fields) == 1 && verb == "reset":
		write = preflight.ResetHarnessParts
		done = func(after catalog.HarnessSetup) string {
			return "Features reset to " + featureModeLabel(after.Mode) + " as shipped."
		}
	case (verb == "on" || verb == "off") && len(fields) == 2:
		part := strings.ReplaceAll(fields[1], "-", "_")
		p, ok := catalog.HarnessPartNamed(part)
		if !ok {
			m.appendFeaturesError(fmt.Sprintf("%q is not a part. Parts: %s.",
				fields[1], strings.Join(catalog.HarnessPartIDs(), ", ")))
			m.updateViewport()
			return m, nil
		}
		on := verb == "on"
		write = func() (catalog.HarnessSetup, string, error) { return preflight.WriteHarnessPart(part, on) }
		done = func(after catalog.HarnessSetup) string {
			text := fmt.Sprintf("%s is now %s.", featureParts[p.ID].title, verb)
			if note := featureNote(p, after, harness); on && note != "" {
				text += " " + note
			}
			if !p.AppliesToHarness(harness) {
				text += fmt.Sprintf(" The %s agent doesn't use it, so this session is unchanged.", catalog.HarnessLabel(harness))
			}
			return text
		}
	default:
		m.appendFeaturesError(fmt.Sprintf("%q is not a /features choice. %s", arg, featuresUsage()))
		m.updateViewport()
		return m, nil
	}

	if m.streaming {
		m.appendFeaturesError("A turn is still running. Press Esc to stop it, or wait for it, then run /features " +
			arg + " again. Nothing was changed.")
		m.updateViewport()
		return m, nil
	}
	after, path, err := write()
	if err != nil {
		hint := ""
		if readErr != nil {
			hint = featuresStartOver
		}
		m.appendFeaturesError(fmt.Sprintf("Could not save your features: %v. Nothing was changed.%s", err, hint))
		m.updateViewport()
		return m, nil
	}
	// Before the agent restarts: it must start on the build these features run.
	synced, syncErr := syncFeatureChatModel()
	m.AppendStatus(featuresListing(after, harness, path, lemonade.GaiaChatModel()))
	for _, line := range modelChangeLines(synced.Moved) {
		m.AppendStatus(line)
	}
	for _, line := range modelHeldLines(synced.Held) {
		m.AppendStatus(line)
	}
	if syncErr != nil {
		m.appendFeaturesError(fmt.Sprintf("Your features are saved, but the chat model could not be switched to match: %v.", syncErr))
	}
	said := done(after)
	if readErr == nil && len(synced.Moved) == 0 && before.Decided() == after.Decided() && reflect.DeepEqual(before.LaunchParts(), after.LaunchParts()) {
		m.AppendStatus(said + " The same parts run as before, so the agent keeps running.")
		m.updateViewport()
		return m, nil
	}
	if !m.agentProgramHost {
		m.AppendStatus(said + " Saved; it takes effect the next time you start GAIA.")
		m.updateViewport()
		return m, nil
	}
	// The host says how the change takes effect: it knows who runs the agent.
	m.AppendStatus(said)
	m.updateViewport()
	return m, func() tea.Msg { return FeaturesChangedMsg{} }
}

func (m *ChatModel) appendFeaturesError(text string) {
	m.messages = append(m.messages, Message{Role: RoleError, Content: text})
}

func isFeatureMode(s string) bool {
	for _, mode := range catalog.HarnessModes() {
		if s == mode {
			return true
		}
	}
	return false
}
