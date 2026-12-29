// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package modelsetup

import (
	"errors"
	"strings"
	"testing"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/setupapi"
	f "github.com/amd/gaia/tui/internal/setupapi/setupapitest"
)

// --- choose your models ------------------------------------------------------

// Fresh machine: the choice comes first and nothing downloads until Continue.
func TestColdMachineShowsThePlanBeforeAnyDownload(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)

	if h.m.Screen() != "models" {
		t.Fatalf("screen = %s, want models", h.m.Screen())
	}
	for _, c := range api.CallList() {
		if strings.HasPrefix(c, "run") || strings.HasPrefix(c, "download") {
			t.Fatalf("%q was sent before the user pressed Continue", c)
		}
	}
	h.expect("Choose your models")
	h.expect("(•) Qwen3.6-35B-A3B")
	h.expect("(•) Gemma-4-E4B-it")
	h.expect("[x] embeddinggemma-300m")
	h.expect("( ) gpt-oss-20b")
	h.expect("* recommended")
	// Remaining download, decimal GB, one decimal; below 1 GB in MB.
	h.expect("23.3 GB")
	h.expect("330 MB")
	h.expect("Download 29.6 GB · free on C: 412.0 GB · after 382.4 GB")
	h.expect("step 2 of 2 · part 1 of 3")
}

// Already-downloaded rows say so; a partial one shows what is left.
func TestSizesAreWhatIsLeftToDownload(t *testing.T) {
	p := coldPlan()
	p.Catalog[1] = f.Entry(gemma, vision, 5.97, true, true, true, f.Bool(true), 8.4, 96)
	left := 1.2
	p.Catalog[0].SizeGB, p.Catalog[0].Partial, p.Catalog[0].PartialGB = &left, true, 22.1
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})

	h.expect("on PC")
	h.expect("1.2 GB left")
	h.expect("Download 1.5 GB")
	// A partial download found at load offers to resume, never auto-resumes.
	h.expect(resumeBanner)
	if h.api.Called("run") {
		t.Fatal("a partial download must not resume on its own")
	}
}

// A PC with every model still goes through the tests: being on disk proves
// nothing about whether they run.
func TestEverythingPresentIsTestedBeforeItIsReady(t *testing.T) {
	api := &f.Fake{P: warmPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	if h.m.Screen() != "models" {
		t.Fatalf("screen = %s, want models", h.m.Screen())
	}
	h.expect("enter test and start")
	h.key("enter")
	if !api.Called("run") {
		t.Fatalf("nothing was tested: %v", api.CallList())
	}
	api.SetRunState(setupapi.RunReady)
	h.poll()
	if h.m.Screen() != "ready" {
		t.Fatalf("screen = %s, want ready", h.m.Screen())
	}
	h.expect(everythingHere)
	h.expect("m change models")
	h.key("m")
	if h.m.Screen() != "models" {
		t.Fatal("m must reopen the model choice")
	}
}

// Skipping the vision model warns, in words, and does not block.
func TestSkippingVisionShowsTheCaveatAndDoesNotBlock(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.focusAction(actionNoVision)
	h.key("space")

	h.expect(skipVisionNote)
	h.focusJob(jobVision, gemma)
	h.expect("( ) Gemma-4-E4B-it")
	h.expect("Without Gemma-4-E4B-it, GAIA can't read images or screenshots.")
	h.expect("enter continue")
	h.key("enter")
	if !api.Called("skip " + gemma + " true") {
		t.Fatalf("Continue did not save the skip: %v", api.CallList())
	}
	if !api.Called("run") {
		t.Fatalf("Continue did not start the download: %v", api.CallList())
	}
}

// A model that won't fit warns with real numbers and can be confirmed past.
func TestTooBigModelAsksWithRealNumbersAndCanBeConfirmed(t *testing.T) {
	api := &f.Fake{P: small16(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.focusID(qwen)
	h.key("space")
	h.expect("[!] Needs about 27.1 GB; this PC has 16.0 GB.")
	h.expect("[!] won't fit")

	h.key("enter")
	h.expect("Needs about 27.1 GB; this PC has 16.0 GB.")
	h.expect("y download anyway")
	h.expect("n pick another")
	if api.Called("run") {
		t.Fatal("downloaded before the user confirmed")
	}

	// n: pick another — the cursor lands on the model in question.
	h.key("n")
	if r, _ := h.m.focusedRow(); r.id != qwen {
		t.Errorf("focus = %s, want %s", r.id, qwen)
	}
	h.key("enter", "y")
	if !api.Called("chat "+qwen+" ack=true") || !api.Called("run") {
		t.Fatalf("confirmed download did not start: %v", api.CallList())
	}
	h.expect("Qwen3.6-35B-A3B queued")
}

// #12032: a download that fits but nearly fills the drive went ahead unasked.
func TestADownloadThatNearlyFillsTheDriveAsksFirst(t *testing.T) {
	p := coldPlan()
	p.Disk.FreeGB = f.Float(29.7)
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.expect("This download leaves only 100 MB free on C:. Free 9.9 GB to keep 10 GB spare, or untick Qwen3.6-35B-A3B (saves 23.3 GB).")
	h.key("enter")
	h.expect("y continue anyway")
	if api.Called("run") {
		t.Fatal("downloaded before the user confirmed")
	}
	h.key("y")
	if !api.Called("run cloud=false ack=true") {
		t.Fatalf("the confirmed run must acknowledge the low disk: %v", api.CallList())
	}
}

func TestDiskWarningStaysQuiet(t *testing.T) {
	downloading := selection{rows: []rowEntry{{id: "m", name: "M", leftGB: f.Float(5)}}, ticked: map[string]bool{"m": true}}
	nothing := selection{}
	for name, c := range map[string]struct {
		sel  selection
		disk setupapi.Disk
		want bool
	}{
		"nothing to download":  {nothing, setupapi.Disk{FreeGB: f.Float(1), ReserveGB: 10}, false},
		"free space unknown":   {downloading, setupapi.Disk{ReserveGB: 10}, false},
		"exactly the reserve":  {downloading, setupapi.Disk{FreeGB: f.Float(15), ReserveGB: 10}, false},
		"under the reserve":    {downloading, setupapi.Disk{FreeGB: f.Float(14.9), ReserveGB: 10}, true},
		"older GAIA, it fits":  {downloading, setupapi.Disk{FreeGB: f.Float(5)}, false},
		"older GAIA, too full": {downloading, setupapi.Disk{FreeGB: f.Float(4)}, true},
	} {
		if got := c.sel.shortfall(c.disk, "C:") != ""; got != c.want {
			t.Errorf("%s: warned = %v, want %v", name, got, c.want)
		}
	}
}

func TestDiskShortfallNamesHowMuchToFreeAndTheModelToDrop(t *testing.T) {
	p := coldPlan()
	p.Disk.FreeGB = f.Float(17)
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)

	h.expect("Needs 29.6 GB; only 17.0 GB free on C:. Free 22.6 GB to keep 10 GB spare, or untick Qwen3.6-35B-A3B (saves 23.3 GB).")
	h.expect("enter continue anyway")

	// Every choice updates the totals.
	h.focusID(gemma)
	h.key("space")
	h.expect("Download 6.3 GB · free on C: 17.0 GB · after 10.7 GB")
	h.expectNot("GB spare")
	h.focusID(qwen)
	h.key("space")

	h.key("enter")
	h.expect("y continue anyway")
	h.key("y")
	if !api.Called("run cloud=false ack=true") {
		t.Fatalf("the confirmed run must acknowledge the low disk: %v", api.CallList())
	}
}

func TestShortfallWithNoSingleModelToDropSaysUntickMore(t *testing.T) {
	p := coldPlan()
	p.Disk.FreeGB = f.Float(1)
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	h.expect("Free 38.6 GB to keep 10 GB spare, or untick more models.")
}

func TestUnknownFreeSpaceNeverGuesses(t *testing.T) {
	p := coldPlan()
	p.Disk.FreeGB = nil
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	h.expect("Free space unknown")
	h.expectNot("after")
	h.expect("enter continue")
}

// fits null: "fit unknown", never a made-up number, and nothing to confirm.
func TestUnknownFitNeverInventsANumber(t *testing.T) {
	p := coldPlan()
	for i := range p.Catalog {
		p.Catalog[i].Fits, p.Catalog[i].NeedGB, p.Catalog[i].CapacityGB = nil, nil, nil
	}
	p.CapacityGB = nil
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.expect("[?] fit unknown")
	h.focusID(qwen)
	h.expect(fitUnknownLine)
	if s := h.screen(); strings.Contains(s, "Needs about") || strings.Contains(s, "needs ~") {
		t.Fatalf("a number was invented for an unknown fit:\n%s", s)
	}
	h.key("enter")
	if !api.Called("run") {
		t.Fatal("an unknown fit must not ask for confirmation")
	}
}

func TestKnownPCUnknownModelNeedBlamesTheModel(t *testing.T) {
	p := coldPlan()
	for i := range p.Catalog {
		p.Catalog[i].Fits, p.Catalog[i].NeedGB = nil, nil
	}
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	h.focusID(qwen)
	h.expect("GAIA doesn't know how much memory this model needs")
	h.expectNot(fitUnknownLine)
}

func TestUnknownPCMemoryKeepsTheOldLine(t *testing.T) {
	p := coldPlan()
	for i := range p.Catalog {
		p.Catalog[i].Fits, p.Catalog[i].NeedGB, p.Catalog[i].CapacityGB = nil, nil, nil
	}
	p.CapacityGB = nil
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	h.focusID(qwen)
	h.expect(fitUnknownLine)
	h.expectNot("GAIA doesn't know how much memory this model needs")
}

// An FLM-only user picks the FLM model and downloads nothing; setup still
// tests it before calling GAIA ready.
func TestFLMOnlyUserDownloadsNothingAndIsTested(t *testing.T) {
	api := &f.Fake{P: flmOnly(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.expect("1 more already in Lemonade (press l)")
	h.key("l")
	h.expect("gemma4-it-e2b-FLM")
	h.expect("NPU")
	h.focusID(flm)
	h.key("space")
	h.expect("Default chat: gemma4-it-e2b-FLM (NPU)")
	h.focusAction(actionNoVision)
	h.key("space")
	h.focusID(emb)
	h.key("space")
	h.expect("Download 0 MB")
	h.key("enter")

	if !api.Called("chat " + flm) {
		t.Fatalf("the FLM model was not saved as the chat model: %v", api.CallList())
	}
	if api.Called("download") {
		t.Fatalf("an FLM-only finish must download nothing: %v", api.CallList())
	}
	api.SetRunState(setupapi.RunReady)
	h.poll()
	if h.m.Screen() != "ready" {
		t.Fatalf("screen = %s, want ready", h.m.Screen())
	}
	h.expect("Chat       gemma4-it-e2b-FLM   (on this PC, NPU)")
	h.expect("Vision: off.")
	h.expect("Documents and memory: off.")
	// Two models were left out, so it must not claim everything is here.
	h.expectNot(everythingHere)
}

// Zero chat models with local chat is the one disabled Continue, with its
// reason in words.
func TestNoChatModelIsTheOnlyDisabledContinue(t *testing.T) {
	p := small16()
	p.ChatModel.ID = ""
	p.Catalog = p.Catalog[1:2]
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.expect(zeroChat)
	h.expectNot("enter continue")
	h.expect("Default chat: none")
	h.key("enter")
	if api.Called("run") || api.Called("skip") {
		t.Fatal("Continue went ahead with no chat model")
	}
}

// /models ticks, so it can reach zero chat models, and ticking one clears it.
func TestUntickingTheOnlyChatModelInModelsSaysSo(t *testing.T) {
	api := &f.Fake{P: small16(), G: discreteGPU()}
	h := newHarness(t, ModeModels, api)
	h.focusID(gemma)
	h.key("space")
	h.expect(zeroChat)
	h.expect("Default chat: none")
	h.focusID(qwen)
	h.key("space")
	h.expectNot(zeroChat)
}

func TestCloudChatOffersOnlyTheEmbedder(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api, func(o *Options) { o.Cloud = true })
	h.expect(cloudNoDownload)
	h.expect("embeddinggemma-300m")
	h.expectNot("Qwen3.6")
	h.key("enter")
	if !api.Called("run cloud=true") {
		t.Fatalf("a cloud run must skip the chat model: %v", api.CallList())
	}
}

func TestResetTicksTheRecommendedSetOnly(t *testing.T) {
	h := newHarness(t, ModeFirstRun, &f.Fake{P: coldPlan(), G: discreteGPU()})
	h.focusID(oss)
	h.key("space")
	h.focusAction(actionNoVision)
	h.key("space")
	h.key("a")
	h.expect("(•) Qwen3.6-35B-A3B")
	h.expect("(•) Gemma-4-E4B-it")
	h.expect("( ) gpt-oss-20b")
}

func TestChatPickerChoosesTheDefault(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.key("c")
	if h.m.Screen() != "chat-pick" {
		t.Fatalf("c did not open the picker: %s", h.m.Screen())
	}
	h.key("down", "enter")
	h.expect("Default chat: Gemma-4-E4B-it")
	h.key("enter")
	if !api.Called("chat " + gemma) {
		t.Fatalf("the picked chat model was not saved: %v", api.CallList())
	}
}

func TestBackPreservesTheSelection(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: gpuShared()}
	h := newHarness(t, ModeFirstRun, api)
	h.focusID(emb)
	h.key("space", "enter")
	if h.m.Screen() != "gpu" {
		t.Fatalf("screen = %s, want gpu", h.m.Screen())
	}
	h.key("esc")
	if h.m.Screen() != "models" {
		t.Fatalf("esc on the GPU step went to %s", h.m.Screen())
	}
	h.expect("[ ] embeddinggemma-300m")
	h.key("esc")
	// esc on the first screen leaves to the host.
	var got bool
	h.m, _ = h.m.Update(keyMsg("esc"))
	_, cmd := h.m.Update(keyMsg("esc"))
	for _, msg := range collect(cmd) {
		if _, ok := msg.(BackMsg); ok {
			got = true
		}
	}
	if !got {
		t.Fatal("esc on step 2 must hand back to the host")
	}
}

// --- GPU memory step ---------------------------------------------------------

func TestDiscreteGPUHasNoGPUStepAndContiguousNumbers(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.expect("step 2 of 2 · part 1 of 3")
	h.key("enter")
	if h.m.Screen() != "download" {
		t.Fatalf("screen = %s, want download", h.m.Screen())
	}
	h.expect("step 2 of 2 · part 2 of 3")
}

func TestUnknownGPUHasNoGPUStep(t *testing.T) {
	api := &f.Fake{P: coldPlan(), GPUErr: errDropped}
	h := newHarness(t, ModeFirstRun, api)
	h.expect("part 1 of 3")
}

func TestIntegratedGPUShowsTheStepWithConsentAndCancelByDefault(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: gpuShared()}
	h := newHarness(t, ModeFirstRun, api)
	h.expect("step 2 of 2 · part 1 of 4")
	h.key("enter")
	h.expect("Give the GPU more memory")
	h.expect("step 2 of 2 · part 2 of 4")
	h.expect("This PC shares 128.0 GB between the CPU and the GPU. The GPU has 24.0 GB now.")
	h.expect("CPU 104.0 GB  |  GPU 24.0 GB")
	// The GPU memory the user reads, and the setting that gives it.
	h.expect("Target: GPU 40.0 GB")
	// The target is the GPU memory the user gets, never a preset's setting.
	h.expectNot("Set Variable Graphics Memory to")
	h.expect("GAIA keeps at least 16.0 GB for Windows and your apps.")
	h.expect("With 40.0 GB for the GPU, Qwen3.6-35B-A3B fits.")

	h.key("right")
	h.expect("Target: GPU 72.0 GB")
	// Setup names only what the user chose: gpt-oss-120b also fits at 72.0 GB,
	// but nobody ticked it.
	h.expect("With 72.0 GB for the GPU, Qwen3.6-35B-A3B fits.")
	h.expectNot("gpt-oss-120b")
	h.key("left")

	h.key("enter")
	h.expect(gpuConsentKey)
	h.expect("GAIA will change Variable Graphics Memory so the GPU has 40.0 GB.")
	h.expectNot("Variable Graphics Memory 32")
	h.expect("GAIA saves this setting so you can undo.")
	h.expect("y continue")
	h.expect("n cancel")
	// esc is no: the safe answer.
	h.key("esc")
	if api.Called("gpu-apply") {
		t.Fatal("cancel applied the change")
	}
	h.key("enter", "y")
	// The setting goes to the backend, never the GPU total.
	if !api.Called("gpu-apply 32") {
		t.Fatalf("y did not apply: %v", api.CallList())
	}
	h.expect("Done. Restart your PC to use 40.0 GB.")
	h.key("enter")
	if h.m.Screen() != "download" {
		t.Fatalf("after the GPU step the download should start, got %s", h.m.Screen())
	}
}

func TestRefusedElevationChangesNothingAndOffersThreeWays(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: gpuShared(),
		ApplyErr: &setupapi.StatusError{Op: "change the GPU memory", Status: 403, Detail: "admin permission not given"}}
	h := newHarness(t, ModeFirstRun, api)
	h.key("enter", "enter", "y")
	h.expect(gpuDeniedText)
	h.expect("t try again")
	h.expect("h show me how")
	h.expect("s skip")
}

func TestStepHiddenWhenTheUserGaveUpEveryModelThatGains(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: gpuShared()}
	h := newHarness(t, ModeFirstRun, api)
	h.focusID(oss)
	h.key("space")
	h.expect("part 1 of 3")
}

// coldStrixHalo is a first run on a Strix Halo before the GPU share grows:
// GAIA's default chat model for the PC (Qwen) doesn't fit yet, so it starts
// unticked and Gemma chats until the share is bigger.
func coldStrixHalo() setupapi.Plan {
	p := coldPlan()
	p.ChatModel = setupapi.ChatModel{ID: gemma}
	for i := range p.Catalog {
		if p.Catalog[i].ID == qwen {
			p.Catalog[i].Selected = false
			p.Catalog[i].Fits = f.Bool(false)
		}
	}
	return p
}

// The GPU step is for a model the user ticked or chats with, or for GAIA's
// default chat model for the PC, which a cold Strix Halo can't tick yet. The
// default stops counting once the user unticks it or picks their own chat
// model (an NPU pick, say).
func TestGPUStepRuleOnAColdStrixHalo(t *testing.T) {
	cases := []struct {
		name string
		plan func() setupapi.Plan
		keys func(h *harness)
		want bool
	}{
		{"default model that doesn't fit yet", coldStrixHalo, nil, true},
		{"user ticked it", coldStrixHalo, func(h *harness) { h.focusID(qwen); h.key("space") }, true},
		{"user picked it, then went back", coldStrixHalo, func(h *harness) {
			h.focusID(qwen)
			h.key("space")
			h.focusID(gemma)
			h.key("space")
		}, false},
		{"user picked their own chat model", coldStrixHalo, func(h *harness) { h.key("c", "enter") }, false},
		{"chat model saved earlier", func() setupapi.Plan {
			p := coldStrixHalo()
			p.ChatModel.UserSet = true
			return p
		}, nil, false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			h := newHarness(t, ModeFirstRun, &f.Fake{P: tc.plan(), G: gpuShared()})
			h.expect("( ) Qwen3.6-35B-A3B")
			if tc.keys != nil {
				tc.keys(h)
			}
			if got := h.m.gpuStepShown(); got != tc.want {
				t.Fatalf("GPU step shown = %v, want %v", got, tc.want)
			}
			if tc.want {
				h.expect("part 1 of 4")
			} else {
				h.expect("part 1 of 3")
			}
			// Enter saves the choice and re-reads the plan: the answer must
			// survive it, not flip because the save recorded a chat model.
			h.key("enter")
			if h.m.ask == askNoFit {
				h.key("y") // a ticked model that doesn't fit yet asks first
			}
			if tc.want {
				if h.m.Screen() != "gpu" {
					t.Fatalf("screen = %s, want the GPU step", h.m.Screen())
				}
				h.expect("Qwen3.6-35B-A3B fits.")
				h.expect("part 2 of 4")
			} else {
				if s := h.m.Screen(); s == "gpu" || s == "gpu-guide" {
					t.Fatalf("Enter opened the GPU step the choice ruled out")
				}
				h.expectNot("part 2 of 4")
			}
		})
	}
}

// "I've done this" re-reads the split; it never trusts the claim.
func TestGuidedWalkthroughRereadsTheSplit(t *testing.T) {
	g := gpuShared()
	g.Method = setupapi.MethodGuided
	api := &f.Fake{P: coldPlan(), G: g}
	h := newHarness(t, ModeFirstRun, api)
	h.key("enter", "enter")
	if h.m.Screen() != "gpu-guide" {
		t.Fatalf("enter on a guided PC should open the steps, got %s", h.m.Screen())
	}
	h.expect("1. Open AMD Software: Adrenalin Edition.")
	h.expect("Value: 30")
	h.key("enter")
	if !api.Called("gpu 32") {
		t.Fatalf("I've done this did not re-read the split: %v", api.CallList())
	}
	// Still the old setting: a restart is pending, recorded for the next start.
	if !api.Called("gpu-pending 32") {
		t.Fatalf("an unchanged split must be recorded as pending: %v", api.CallList())
	}
	h.expect("Restart your PC to use 40.0 GB.")
}

func TestAfterRestartTheSplitIsReportedHonestly(t *testing.T) {
	g := gpuShared()
	g.Pending = &setupapi.GPUPending{SettingGB: 32, State: setupapi.PendingNotApplied}
	h := newHarness(t, ModeGPU, &f.Fake{G: g})
	h.expect("The PC still reports 24.0 GB. The change may not have applied.")
	h.expect("k keep 24.0 GB")
	h.key("k")
	if !h.api.Called("gpu-keep") {
		t.Fatal("keep did not clear the pending record")
	}

	g2 := gpuShared()
	g2.GPUGB, g2.Setting.CurrentGB = 40, 32
	g2.Pending = &setupapi.GPUPending{SettingGB: 32, State: setupapi.PendingTookEffect}
	h2 := newHarness(t, ModeGPU, &f.Fake{G: g2})
	h2.expect("GPU memory is now 40.0 GB.")
}

// --- download ---------------------------------------------------------------

func startedDownload(t *testing.T) *harness {
	t.Helper()
	api := &f.Fake{P: coldPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.key("enter")
	for _, id := range []string{emb, qwen, gemma} {
		api.Progress(setupapi.ModelProgress{ID: id, State: setupapi.StateQueued, BytesTotal: total(id)})
	}
	h.poll()
	return h
}

func total(id string) int64 {
	switch id {
	case qwen:
		return 23_300_000_000
	case gemma:
		return 5_970_000_000
	}
	return 330_000_000
}

func TestProgressShowsEveryStateInWords(t *testing.T) {
	h := startedDownload(t)
	h.expect("Downloading models")
	h.expect("queued")
	h.expect(leavingCancels)

	h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateReady, BytesDone: total(emb), BytesTotal: total(emb)})
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 1e9, BytesTotal: total(qwen), SpeedBPS: 40e6})
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateVerifying, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.poll()
	h.expect("[ok]")
	h.expect("ready")
	h.expect("[..]")
	h.expect("1.0/23.3 GB")
	// Downloaded while another still downloads: waiting for the load check.
	h.expect(verifyWaiting)
	h.expect(estimating)

	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateFailed, BytesDone: 2e9, BytesTotal: total(qwen),
		ErrorKind: strp("network"), CanRetry: true})
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateCancelled, BytesDone: 3e9, BytesTotal: total(gemma)})
	h.poll()
	h.expect("[!]")
	h.expect("failed")
	// What was on disk stays counted: it verified at 6.0 GB before it stopped.
	h.expect("cancelled, 6.0 GB kept")
	h.expect("1 failed")
}

func TestSpeedAndETAAppearAfterTenSecondsAndMoveSmoothly(t *testing.T) {
	h := startedDownload(t)
	var done int64
	var etas []time.Duration
	speeds := []int64{40e6, 40e6, 200e6, 10e6, 40e6, 40e6, 300e6, 40e6, 40e6, 40e6, 40e6, 40e6, 40e6, 40e6}
	for _, s := range speeds {
		done += s
		h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: done, BytesTotal: total(qwen), SpeedBPS: s})
		h.tick(time.Second)
		r := h.m.rates[qwen]
		if r == nil {
			t.Fatal("no rate kept")
		}
		if h.clock.Sub(r.started) < etaAfter && r.showETA(h.clock) {
			t.Fatalf("ETA shown after only %v", h.clock.Sub(r.started))
		}
		if r.showETA(h.clock) {
			etas = append(etas, r.eta)
		}
	}
	h.expect("MB/s")
	h.expect("min")
	for i := 1; i < len(etas); i++ {
		// Smoothed: one read with a burst or a dip moves the shown time by
		// a fraction of itself, in either direction.
		if d := etas[i] - etas[i-1]; d > etas[i-1]/3 || -d > etas[i-1]/3 {
			t.Fatalf("ETA jumped on one read: %v -> %v", etas[i-1], etas[i])
		}
	}
}

// Resumed after a cancel, or retried after a failure: the row's speed and the
// overall time left start over instead of counting the bytes already on disk
// as one second's download.
func TestResumeAndRetryStartTheSpeedOver(t *testing.T) {
	for _, stop := range []string{setupapi.StateCancelled, setupapi.StateFailed} {
		t.Run(stop, func(t *testing.T) {
			h := startedDownload(t)
			const bps = 150e6
			done := int64(0)
			for i := 0; i < 15; i++ {
				done += bps
				h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: done, BytesTotal: total(qwen)})
				h.tick(time.Second)
			}
			h.api.Progress(setupapi.ModelProgress{ID: qwen, State: stop, BytesDone: done, BytesTotal: total(qwen)})
			h.tick(time.Second)
			// The new pull reports nothing yet, then everything on disk at once.
			h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesTotal: total(qwen)})
			h.tick(time.Second)
			h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: done, BytesTotal: total(qwen)})
			h.tick(time.Second)
			for i := 0; i < 12; i++ {
				done += bps
				h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: done, BytesTotal: total(qwen)})
				h.tick(time.Second)
				if r := h.m.rates[qwen]; r.speed > 2*bps {
					t.Fatalf("speed after %s = %.0f MB/s; the bytes on disk counted as downloaded", stop, r.speed/1e6)
				}
				if h.m.total.speed > 2*bps {
					t.Fatalf("overall speed after %s = %.0f MB/s; the bytes on disk counted as downloaded", stop, h.m.total.speed/1e6)
				}
			}
			r := h.m.rates[qwen]
			if !r.showETA(h.clock) {
				t.Fatal("no ETA 12 s after the restart")
			}
			want := time.Duration(float64(total(qwen)-done) / bps * float64(time.Second))
			if r.eta < want*8/10 || r.eta > want*12/10 {
				t.Fatalf("ETA %v, want about %v", r.eta, want)
			}
			h.expectNot("GB/s")
		})
	}
}

func TestStalledDownloadSaysSoThenOffersRetry(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 1e9, BytesTotal: total(qwen)})
	h.poll()
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 2e9, BytesTotal: total(qwen)})
	h.poll()
	h.tick(16 * time.Second)
	h.expect(stalledShort)
	h.tick(50 * time.Second)
	h.expect("The download seems stuck.")
}

func TestCancelKeepsFilesAndResumeContinues(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 7_600_000_000, BytesTotal: total(qwen)})
	h.poll()
	h.key("c")
	h.expect(cancelAsk)
	h.key("n")
	if h.api.Called("cancel") {
		t.Fatal("n still cancelled")
	}
	h.key("c", "y")
	if !h.api.Called("cancel ") {
		t.Fatalf("y did not cancel: %v", h.api.CallList())
	}
	h.poll()
	h.expect("cancelled, 7.6 GB kept")
	h.expect(setupCancelled)
	h.expect("R resume all")
	// The overall bar keeps its value.
	h.expect("7.6/29.6 GB")

	runs := countPrefix(h.api.CallList(), "run")
	h.key("R")
	if countPrefix(h.api.CallList(), "run") != runs+1 {
		t.Fatalf("Resume did not run setup again: %v", h.api.CallList())
	}
	before := 7.6
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 8e9, BytesTotal: total(qwen), DownloadedBeforeGB: &before})
	h.poll()
	h.focusOnProgress(qwen)
	h.expect("Resumed: 7.6 GB was already on this PC.")
}

func (h *harness) focusOnProgress(id string) {
	for i, r := range h.m.shownRows() {
		if sameID(r.ID, id) {
			h.m.focus = i
		}
	}
}

func countPrefix(calls []string, prefix string) int {
	n := 0
	for _, c := range calls {
		if strings.HasPrefix(c, prefix) {
			n++
		}
	}
	return n
}

// A small cancel (under 1 GB in) goes straight through.
func TestSmallCancelDoesNotAsk(t *testing.T) {
	h := startedDownload(t)
	h.key("c")
	if !h.api.Called("cancel") {
		t.Fatal("a cancel under 1 GB should not ask")
	}
}

// The daemon drops mid-stream: never a stale bar, a reconnect that works.
func TestLostContactNeverShowsStaleProgress(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 23e9, BytesTotal: total(qwen)})
	h.poll()
	h.api.SetStatusErr(errDropped)
	h.poll()
	// One plain sentence; what failed waits behind d.
	h.expect(lostContact)
	h.expectNot("connection refused")
	h.key("d")
	h.expect("connection refused")
	h.key("d")
	h.expect("last known: downloading")
	h.expectNot("Overall")
	h.expectNot("%")
	if busy, _ := h.m.Downloading(); busy {
		t.Fatal("a lost download must not report progress to the status line")
	}
	// No hidden retry: nothing polls until the user asks.
	n := countPrefix(h.api.CallList(), "status")
	h.tick(5 * time.Second)
	if countPrefix(h.api.CallList(), "status") != n {
		t.Fatal("polled again without the user pressing r")
	}
	h.api.SetStatusErr(nil)
	h.key("r")
	h.expectNot("Lost contact")
	h.expect("Overall")
}

func TestNetworkDropWithKeepTryingShowsTheWait(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.key("t")
	h.expect("[x] " + keepTryingLabel)
	h.key("enter")
	if !api.Called("run cloud=false ack=false keep=true") {
		t.Fatalf("keep trying was not sent: %v", api.CallList())
	}
	until := h.clock.Add(90 * time.Second).Unix()
	api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 1e9, BytesTotal: total(qwen), RetryingUntil: &until})
	h.poll()
	h.expect("connection dropped · retrying")
}

func TestFailuresSayWhatHappenedAndRetryWorks(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateFailed, BytesDone: 14_200_000_000, BytesTotal: total(qwen), ErrorKind: strp("disk_full")})
	h.api.SetRunState(setupapi.RunFailed)
	h.poll()
	h.focusOnProgress(qwen)
	h.expect("Ran out of disk space on C: after 14.2 GB of Qwen3.6-35B-A3B. Free 9.1 GB and press r.")
	h.key("r")
	if !h.api.Called("download " + qwen) {
		t.Fatalf("retry did not download the model again: %v", h.api.CallList())
	}

	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, ErrorKind: strp("verify"), BytesTotal: total(gemma)})
	h.poll()
	h.focusOnProgress(gemma)
	h.expect("Gemma-4-E4B-it downloaded but didn't load. Press r to delete it and")

	h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateFailed, ErrorKind: strp("network"), BytesTotal: total(emb)})
	h.poll()
	h.focusOnProgress(emb)
	h.expect("GAIA couldn’t reach the download server for embeddinggemma-300m. Check your")
}

func TestRetryWhileSetupRunsSaysWhy(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateFailed, ErrorKind: strp("network"), BytesTotal: total(qwen)})
	h.poll()
	h.focusOnProgress(qwen)
	h.key("r")
	h.expect(runOwnsRetry)
}

// Reaching 100% waits for every row to be ready, then shows the summary.
func TestReadySummaryWaitsForEveryRow(t *testing.T) {
	h := startedDownload(t)
	for _, id := range []string{emb, qwen} {
		h.api.Progress(setupapi.ModelProgress{ID: id, State: setupapi.StateReady, BytesDone: total(id), BytesTotal: total(id)})
	}
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateVerifying, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.poll()
	if h.m.Screen() != "download" {
		t.Fatal("jumped to done with a model still verifying")
	}
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateReady, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.api.SetRunState(setupapi.RunReady)
	h.poll()
	if h.m.Screen() != "ready" {
		t.Fatalf("screen = %s, want ready", h.m.Screen())
	}
	h.expect("Chat       Qwen3.6-35B-A3B   (on this PC)")
	h.expect("Vision     Gemma-4-E4B-it")
	h.expect("Documents  embeddinggemma-300m")
	h.expect("enter start chatting")
}

func TestSkipAFailedModelUnblocksTheSummary(t *testing.T) {
	api := &f.Fake{P: warmPlan(), G: discreteGPU()}
	h := newHarness(t, ModeModels, api)
	h.focusID(oss)
	h.key("space", "a")
	api.Progress(setupapi.ModelProgress{ID: oss, State: setupapi.StateFailed, ErrorKind: strp("lemonade"), BytesTotal: 12e9})
	h.poll()
	h.focusOnProgress(oss)
	h.expect("s skip this model")
	h.key("s")
	h.expectNot("gpt-oss-20b")
}

// Two windows: a run already going is attached to, never started again.
func TestReopeningAttachesToARunningDownload(t *testing.T) {
	api := &f.Fake{P: coldPlan(), G: discreteGPU()}
	api.S = setupapi.Status{State: setupapi.RunRunning, Models: []setupapi.ModelProgress{
		{ID: qwen, State: setupapi.StateDownloading, BytesDone: 5e9, BytesTotal: total(qwen)},
	}}
	h := newHarness(t, ModeFirstRun, api)
	if h.m.Screen() != "download" {
		t.Fatalf("screen = %s, want download", h.m.Screen())
	}
	if api.Called("run") {
		t.Fatal("reopening restarted the run")
	}
	h.expect("5.0/23.3 GB")
}

// A status read sent before a new download started is never taken for it.
func TestAStaleStatusIsIgnored(t *testing.T) {
	h := startedDownload(t)
	stale := setupapi.Status{State: setupapi.RunCancelled}
	h.send(statusMsg{st: stale, issued: h.clock.Add(-time.Hour), at: h.clock})
	if h.m.Screen() != "download" || !h.m.dl.active {
		t.Fatal("a stale read ended the download")
	}
}

// --- /models -----------------------------------------------------------------

func TestModelsAppliesDownloadsOneAtATimeAndKeepsGoingWhenClosed(t *testing.T) {
	api := &f.Fake{P: warmPlan(), G: discreteGPU()}
	h := newHarness(t, ModeModels, api)
	if h.m.Screen() != "models" {
		t.Fatalf("screen = %s", h.m.Screen())
	}
	h.expect("Models on this PC")
	h.expect("a apply")
	h.focusID(oss)
	h.key("space")
	h.expect("Download 12.1 GB")
	h.key("a")
	if !api.Called("download " + oss) {
		t.Fatalf("apply did not download: %v", api.CallList())
	}
	if api.Called("run") {
		t.Fatal("/models must not run all of setup")
	}
	h.expect(leavingKeeps)
	_, cmd := h.m.Update(keyMsg("esc"))
	var closed *ClosedMsg
	for _, msg := range collect(cmd) {
		if c, ok := msg.(ClosedMsg); ok {
			closed = &c
		}
	}
	if closed == nil || !closed.Downloading {
		t.Fatalf("closing during a download must say it keeps going: %+v", closed)
	}
}

func TestNothingIsDeletedWithoutRemoveAndConfirm(t *testing.T) {
	api := &f.Fake{P: warmPlan(), G: discreteGPU()}
	h := newHarness(t, ModeModels, api)
	h.focusID(gemma)
	h.key("space", "a")
	if api.Called("remove") {
		t.Fatal("unticking deleted a model")
	}
	if !api.Called("skip " + gemma + " true") {
		t.Fatalf("unticking should only skip: %v", api.CallList())
	}
	h.focusID(gemma)
	h.key("x")
	h.expect("Remove Gemma-4-E4B-it? This frees 6.0 GB and turns off vision. You can download it again.")
	h.key("n")
	if api.Called("remove") {
		t.Fatal("n removed it")
	}
	h.key("x", "y")
	if !api.Called("remove " + gemma) {
		t.Fatalf("y did not remove: %v", api.CallList())
	}
}

func TestApplyShowsTheSameWarningsAsSetup(t *testing.T) {
	p := small16()
	p.Disk.FreeGB = f.Float(10)
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeModels, api)
	h.focusID(qwen)
	h.key("space", "a")
	h.expect("Needs about 27.1 GB; this PC has 16.0 GB.")
	h.key("y")
	h.expect("Needs 29.6 GB; only 10.0 GB free on C:.")
	h.key("y")
	if !api.Called("download") {
		t.Fatalf("confirmed apply did not download: %v", api.CallList())
	}
}

func TestLoadFailureOffersTryAgainAndTheRecommendedSet(t *testing.T) {
	api := &f.Fake{PlanErr: errDropped, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.expect("Couldn't read the model list from Lemonade: connection refused.")
	h.expect("r try again")
	h.expect("u use the recommended set")
	api.PlanErr = nil
	api.P = coldPlan()
	h.key("r")
	if h.m.Screen() != "models" {
		t.Fatalf("try again did not reload: %s", h.m.Screen())
	}
}

func TestNoServerOffersInstallOnlyWhenTheHostCan(t *testing.T) {
	p := coldPlan()
	p.Lemonade.Reachable = false
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	h.expect(titleNoServer)
	h.expectNot("enter install it")

	h2 := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()}, func(o *Options) { o.OfferInstall = true })
	h2.expect("enter install it")
	_, cmd := h2.m.Update(keyMsg("enter"))
	var asked bool
	for _, msg := range collect(cmd) {
		if _, ok := msg.(InstallServerMsg); ok {
			asked = true
		}
	}
	if !asked {
		t.Fatal("enter did not ask the host to install the server")
	}
}

func strp(s string) *string { return &s }

// After setup saves a chat model, the plan stops listing Gemma, which stays on
// this PC for vision. It must still show as the vision model, ticked, and
// unticking it can't send a skip the backend would refuse.
func TestAVisionModelSetupNoLongerPlansStaysVisible(t *testing.T) {
	p := warmPlan()
	for i := range p.Catalog {
		if p.Catalog[i].ID == gemma {
			p.Catalog[i].Planned, p.Catalog[i].Selected = false, false
		}
	}
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeModels, api)
	h.expect("[x] Gemma-4-E4B-it")
	h.expectNot("more already in Lemonade")
	h.focusID(gemma)
	h.key("space")
	h.expect("[x] Gemma-4-E4B-it")
	h.expect("nothing to untick")
	h.key("a")
	if api.Called("skip") {
		t.Fatalf("a skip was sent for a model setup no longer plans: %v", api.CallList())
	}
	h.expect("Nothing to apply.")
}

// Resuming: the new run lists a half-downloaded model as queued with no bytes
// until its pull restarts. The overall bar keeps what is on disk.
func TestResumeNeverDropsTheOverallBar(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateDownloading, BytesDone: 2_300_000_000, BytesTotal: total(gemma)})
	h.poll()
	h.key("c", "y")
	h.poll()
	h.expect("2.3/29.6 GB")
	h.key("R")
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateQueued, BytesTotal: total(gemma)})
	h.poll()
	h.expect("2.3/29.6 GB")
	h.expect("queued, 2.3 GB already here")
}

// Over the free space, the totals line says how much is missing rather than
// claiming 0 MB would be left.
func TestTotalsLineSaysHowShortTheDiskIs(t *testing.T) {
	p := coldPlan()
	p.Disk.FreeGB = f.Float(10)
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	h.expect("Download 29.6 GB · free on C: 10.0 GB · 19.6 GB short")
	h.expectNot("after 0 MB")
}

// The warning words survive a narrow mark column; the recommendation shrinks.
func TestUnknownFitKeepsItsWordsWhenTheRowIsTight(t *testing.T) {
	p := coldPlan()
	for i := range p.Catalog {
		p.Catalog[i].Fits, p.Catalog[i].NeedGB, p.Catalog[i].CapacityGB = nil, nil, nil
	}
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	for _, l := range strings.Split(h.screen(), "\n") {
		if strings.Contains(l, "(•) Qwen3.6-35B-A3B ") && !strings.Contains(l, "[?] fit unknown *") {
			t.Fatalf("row lost its words: %q", l)
		}
	}
}

// The count is the host's: after "where chat runs" and "install the server",
// the models are step 3 of the host's 3, and the GPU memory and the download
// are parts of it, never steps the host didn't count.
func TestStepsCarryOnFromTheHost(t *testing.T) {
	h := newHarness(t, ModeFirstRun, &f.Fake{P: coldPlan(), G: gpuShared()},
		func(o *Options) { o.StepsBefore = 2; o.StepsTotal = 3 })
	h.expect("step 3 of 3 · part 1 of 4")
	h.key("enter")
	h.expect("step 3 of 3 · part 2 of 4")
	h.key("s")
	h.expect("step 3 of 3 · part 3 of 4")
}

// A host with steps after this one keeps its total.
func TestTheHostsTotalIsKept(t *testing.T) {
	h := newHarness(t, ModeFirstRun, &f.Fake{P: coldPlan(), G: discreteGPU()},
		func(o *Options) { o.StepsBefore = 1; o.StepsTotal = 4 })
	h.expect("step 2 of 4 · part 1 of 3")
}

// A single pull stops at its next chunk, after the cancel call returns. The
// screen keeps reading until the backend says it stopped, and never leaves a
// frozen "downloading" row behind.
func TestCancellingASinglePullWaitsForItToStop(t *testing.T) {
	api := &f.Fake{P: warmPlan(), G: discreteGPU(), CancelLater: true}
	h := newHarness(t, ModeModels, api)
	h.focusID(oss)
	h.key("space", "a")
	api.Progress(setupapi.ModelProgress{ID: oss, State: setupapi.StateDownloading, BytesDone: 2e9, BytesTotal: 12e9})
	h.poll()
	h.key("c", "y")
	// The backend still reports it downloading for a moment.
	api.Progress(setupapi.ModelProgress{ID: oss, State: setupapi.StateDownloading, BytesDone: 2_100_000_000, BytesTotal: 12e9})
	h.poll()
	if !h.m.dl.active {
		t.Fatal("stopped following a pull that has not stopped yet")
	}
	h.expect("stopping…")
	api.Progress(setupapi.ModelProgress{ID: oss, State: setupapi.StateCancelled, BytesDone: 2_100_000_000, BytesTotal: 12e9})
	h.poll()
	if h.m.dl.active {
		t.Fatal("still active after the pull stopped")
	}
	h.expect("cancelled, 2.1 GB kept")
}

// A partly downloaded model shows what is left in full.
func TestPartlyDownloadedSizeIsNotCut(t *testing.T) {
	p := warmPlan()
	for i := range p.Catalog {
		if p.Catalog[i].ID == oss {
			left := 10.8
			p.Catalog[i].SizeGB, p.Catalog[i].Partial = &left, true
		}
	}
	h := newHarness(t, ModeModels, &f.Fake{P: p, G: discreteGPU()})
	h.expect("10.8 GB left")
}

// Found driving the real daemon: a status read sent while the retry was still
// being started showed the model as failed, and the screen took that for the
// retry's result and stopped following a download that went on to finish.
func TestAReadFromBeforeTheRetryStartedIsNotItsResult(t *testing.T) {
	h := startedDownload(t)
	errText := "gaia init failed"
	for _, id := range []string{emb, qwen} {
		h.api.Progress(setupapi.ModelProgress{ID: id, State: setupapi.StateReady, BytesDone: total(id), BytesTotal: total(id)})
	}
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, BytesDone: 5e8, BytesTotal: total(gemma), ErrorKind: strp("disk_full")})
	h.api.S.State, h.api.S.Error = setupapi.RunFailed, &errText
	h.poll()
	h.focusOnProgress(gemma)

	// Press r, but hold the backend's answer back.
	var cmd tea.Cmd
	h.m, cmd = h.m.Update(keyMsg("r"))
	stale := setupapi.Status{State: setupapi.RunFailed, Models: []setupapi.ModelProgress{
		{ID: gemma, State: setupapi.StateFailed, BytesDone: 5e8, BytesTotal: total(gemma)},
	}}
	h.send(statusMsg{st: stale, issued: h.clock, at: h.clock})
	if !h.m.dl.active {
		t.Fatal("a read from before the retry started ended it")
	}
	h.run(cmd)
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateDownloading, BytesDone: 1e9, BytesTotal: total(gemma)})
	h.poll()
	if !h.m.dl.active {
		t.Fatal("not following the retried download")
	}
	before := countPrefix(h.api.CallList(), "run")
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateReady, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.poll()
	// Downloaded by a single pull, so not load-checked: setup checks it now
	// on its own, and until then it never reads "ready".
	if countPrefix(h.api.CallList(), "run") != before+1 {
		t.Fatalf("the load check did not start on its own: %v", h.api.CallList())
	}
	h.expect(checkingModels)
	h.api.SetRunState(setupapi.RunReady)
	h.poll()
	h.poll()
	if h.m.Screen() != "ready" {
		t.Fatalf("screen = %s, want ready once the check passed", h.m.Screen())
	}
}

// A failed run, a retry that finishes, and a neighbour the run never checked:
// the retried model reads "not checked yet" like its neighbour, and setup
// runs the load check by itself instead of stalling at 100%.
func TestARetryAfterAFailedRunFinishesSetupByItself(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateUnchecked, BytesDone: total(emb), BytesTotal: total(emb)})
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateUnchecked, BytesDone: total(qwen), BytesTotal: total(qwen)})
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, BytesDone: 5e8, BytesTotal: total(gemma), ErrorKind: strp("network")})
	h.api.SetRunState(setupapi.RunFailed)
	h.api.SetRunError(true, "gaia init failed")
	h.poll()
	h.poll()
	h.focusOnProgress(gemma)
	runs := countPrefix(h.api.CallList(), "run")
	h.key("r")
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateDownloading, BytesDone: 3e9, BytesTotal: total(gemma)})
	h.poll()
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateReady, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.poll()
	if got := countPrefix(h.api.CallList(), "run"); got != runs+1 {
		t.Fatalf("setup did not finish by itself after the retry: %v", h.api.CallList())
	}
	h.expect(checkingModels)
	for _, r := range h.m.shownRows() {
		if r.ID == gemma && h.m.shownState(r) == setupapi.StateReady {
			t.Fatal("the retried model read ready before any load check")
		}
	}
}

// A load-check failure says which case it is, in the backend's words.
func TestALoadCheckFailureUsesTheBackendsWords(t *testing.T) {
	h := startedDownload(t)
	msg := "Setup stopped before GAIA could check that Gemma-4-E4B-it-GGUF loads. Fix the error above, then run setup again."
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, ErrorKind: strp("verify"), Error: &msg, BytesTotal: total(gemma)})
	h.api.SetRunState(setupapi.RunFailed)
	h.poll()
	h.focusOnProgress(gemma)
	h.expect("Setup stopped before GAIA could check that Gemma-4-E4B-it-GGUF loads.")
	h.expect("Press r to try again.")
}

// When a run ends with failures, the cursor lands on the one that caused it
// (the full disk), not on a model the run merely stopped before checking.
func TestTheCursorLandsOnTheRootCause(t *testing.T) {
	h := startedDownload(t)
	stopped := "Setup stopped before GAIA could check that it loads."
	h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateFailed, ErrorKind: strp("verify"), Error: &stopped, BytesTotal: total(emb)})
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateFailed, ErrorKind: strp("disk_full"), BytesDone: 2e9, BytesTotal: total(qwen)})
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, ErrorKind: strp("verify"), Error: &stopped, BytesTotal: total(gemma)})
	h.api.SetRunState(setupapi.RunFailed)
	h.poll()
	h.expect("Ran out of disk space on C:")
}

// esc hands the choice back; reopening with it finds the same ticks, default
// chat model and keep-trying toggle, even on a plan read afresh.
func TestLeavingAndComingBackKeepsTheChoice(t *testing.T) {
	h := newHarness(t, ModeFirstRun, &f.Fake{P: coldPlan(), G: discreteGPU()})
	h.focusID(oss)
	h.key("space") // tick gpt-oss-20b
	h.focusID(emb)
	h.key("space") // untick the embedder
	h.key("t")
	h.focusID(oss)
	h.key("space")
	var back *BackMsg
	_, cmd := h.m.Update(keyMsg("esc"))
	for _, msg := range collect(cmd) {
		if b, ok := msg.(BackMsg); ok {
			back = &b
		}
	}
	if back == nil || back.Choices == nil {
		t.Fatal("esc did not hand the choice back")
	}
	h2 := newHarness(t, ModeFirstRun, &f.Fake{P: coldPlan(), G: discreteGPU()},
		func(o *Options) { o.Keep = back.Choices })
	h2.expect("(•) gpt-oss-20b")
	h2.expect("[ ] embeddinggemma-300m")
	h2.expect("Default chat: gpt-oss-20b")
	h2.expect("[x] Keep trying")
	// A model the new plan no longer lists is simply not there.
	gone := coldPlan()
	gone.Catalog = gone.Catalog[:3]
	h3 := newHarness(t, ModeFirstRun, &f.Fake{P: gone, G: discreteGPU()},
		func(o *Options) { o.Keep = back.Choices })
	h3.expectNot("gpt-oss-20b")
	if !h3.m.sel.canChat(h3.m.sel.chat) {
		t.Fatalf("chat model %q can't chat on the new plan", h3.m.sel.chat)
	}
}

// A stopped row and the footer use one verb.
func TestACancelledRowAndTheFooterBothSayResume(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 5e9, BytesTotal: total(qwen)})
	h.poll()
	h.api.SetRunState(setupapi.RunCancelled)
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateCancelled, BytesDone: 5e9, BytesTotal: total(qwen)})
	h.poll()
	h.key("down")
	h.expect("Press r to resume")
	h.expect("r resume")
	h.expectNot("r retry")
}

// The download screen counts the gigabytes "Choose your models" promised,
// even when the pull reports a slightly different size.
func TestTheDownloadTotalIsThePlansFigure(t *testing.T) {
	h := startedDownload(t)
	h.expect("0.0/29.6 GB")
	// Lemonade reports Qwen as 22.4 GB; the plan said 23.3.
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateDownloading, BytesDone: 11_200_000_000, BytesTotal: 22_400_000_000})
	h.poll()
	h.expect("11.7/23.3 GB")
	h.expect("/29.6 GB")
	h.expectNot("22.4")
}

// Raw setup output in the details reads as words: no panel frames cut into
// stray rules and corners.
func TestDetailsDropPanelFrames(t *testing.T) {
	for _, tc := range []struct{ in, want string }{
		{"──────────┘", ""},
		{"│ Step 1/5: Starting Lemonade Server... │", "Step 1/5: Starting Lemonade Server..."},
		{"\x1b[32m✓ Using Lemonade\x1b[0m", "✓ Using Lemonade"},
		{"   ", ""},
		{"a\tb", "a    b"},
	} {
		got, ok := cleanLogLine(tc.in)
		if ok != (tc.want != "") || (ok && got != tc.want) {
			t.Errorf("cleanLogLine(%q) = %q, %v; want %q", tc.in, got, ok, tc.want)
		}
	}
}

// The value to enter is the backend's guided_value, in the units the place
// it is entered counts in (AMD Software's GB on Windows, 4 KiB pages on
// Linux), never read out of the steps' text or converted from a setting here.
func TestTheValueToEnterIsTheBackendsGuidedValue(t *testing.T) {
	for _, tc := range []struct{ os, value, notShown string }{
		{"windows", "28", "30"},
		{"linux", "9765625", "30"},
	} {
		t.Run(tc.os, func(t *testing.T) {
			g := gpuShared()
			g.OS, g.Method = tc.os, setupapi.MethodGuided
			v := tc.value
			g.GuidedValue = &v
			// A quoted number in the steps is not the value to copy.
			g.GuidedSteps = append(g.GuidedSteps, "Or use a tool that counts in GiB: `amd-ttm --set 30`")
			h := newHarness(t, ModeFirstRun, &f.Fake{P: coldPlan(), G: g})
			h.key("enter", "enter")
			if h.m.Screen() != "gpu-guide" {
				t.Fatalf("screen = %s, want the guide", h.m.Screen())
			}
			h.expect("Value: " + tc.value)
			if got := h.m.copyValue(); got != tc.value {
				t.Fatalf("copy value = %q, want %q", got, tc.value)
			}
			h.expectNot("Value: " + tc.notShown)
		})
	}
}

// No guided_value means the PC has nothing to give: no setup step, and /gpu
// says so instead of showing steps or a value to copy.
func TestNothingToGiveHidesTheStepsAndTheValue(t *testing.T) {
	g := gpuShared()
	g.Method = setupapi.MethodGuided
	g.GuidedValue, g.GuidedSteps = nil, nil
	h := newHarness(t, ModeFirstRun, &f.Fake{P: coldPlan(), G: g})
	h.expect("part 1 of 3")
	h.key("enter")
	if h.m.Screen() == "gpu" || h.m.Screen() == "gpu-guide" {
		t.Fatalf("a PC with nothing to give got the GPU step: %s", h.m.Screen())
	}

	h2 := newHarness(t, ModeGPU, &f.Fake{P: coldPlan(), G: g})
	h2.key("enter")
	if h2.m.Screen() != "gpu-guide" {
		t.Fatalf("/gpu enter went to %s, want the guide", h2.m.Screen())
	}
	h2.expect(gpuNothingToGive)

	// Steps without a value are never captioned "nothing to give".
	g2 := gpuShared()
	g2.Method, g2.GuidedValue = setupapi.MethodGuided, nil
	h3 := newHarness(t, ModeGPU, &f.Fake{P: coldPlan(), G: g2})
	h3.key("enter")
	h3.expectNot(gpuNothingToGive)
	h2.expectNot("Value:")
	h2.expectNot("copy value")
}

// A setting is never shown as GPU memory: a preset says what it gives, and a
// setting no preset names reads as "the new GPU memory".
func TestGPUMessagesNameGPUMemoryNotTheSetting(t *testing.T) {
	h := newHarness(t, ModeGPU, &f.Fake{P: coldPlan(), G: gpuShared()})
	if got := h.m.poolFor(32); got != "40.0 GB" {
		t.Fatalf("poolFor(32) = %q, want the preset's 40.0 GB", got)
	}
	if got := h.m.poolFor(17); got != "the new GPU memory" {
		t.Fatalf("poolFor(17) = %q; an unnamed setting must not read as GPU memory", got)
	}
}

// A model that downloaded but failed its load check is only deleted and
// downloaded again after the user says yes; no answer, or no, removes nothing.
func TestRetryNeverRemovesAModelWithoutConfirmation(t *testing.T) {
	h := startedDownload(t)
	kind := "verify"
	msg := "Gemma-4-E4B-it-GGUF would not load."
	h.api.SetRunState(setupapi.RunFailed)
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, ErrorKind: &kind, Error: &msg,
		BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateReady, BytesDone: total(qwen), BytesTotal: total(qwen)})
	h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateReady, BytesDone: total(emb), BytesTotal: total(emb)})
	h.poll()
	h.poll()
	for i, r := range h.m.shownRows() {
		if r.ID == gemma {
			h.m.focus = i
		}
	}
	removed := func() bool {
		for _, c := range h.api.CallList() {
			if strings.HasPrefix(c, "remove") {
				return true
			}
		}
		return false
	}
	h.key("r")
	h.expect("Gemma-4-E4B-it downloaded but didn't load. Delete it and download it again?")
	h.key("n")
	if removed() {
		t.Fatalf("no removed a model: %v", h.api.CallList())
	}
	h.key("r", "y")
	if !h.api.Called("remove " + gemma) {
		t.Fatalf("yes did not delete the broken copy: %v", h.api.CallList())
	}
	if !h.api.Called("download " + gemma) {
		t.Fatalf("yes did not download it again: %v", h.api.CallList())
	}
}

// A model whose test failed with nothing wrong with its file (short of memory,
// a silent answer) is tested again on r: never deleted, and no delete prompt.
func TestRetryTestsAFineFileAgainWithoutRemovingIt(t *testing.T) {
	for _, kind := range []string{"memory", "answer"} {
		t.Run(kind, func(t *testing.T) {
			h := startedDownload(t)
			msg := "raw test error"
			h.api.SetRunState(setupapi.RunReady)
			h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, ErrorKind: &kind, Error: &msg,
				BytesDone: total(gemma), BytesTotal: total(gemma)})
			h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateReady, BytesDone: total(qwen), BytesTotal: total(qwen)})
			h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateReady, BytesDone: total(emb), BytesTotal: total(emb)})
			h.poll()
			h.poll()
			for i, r := range h.m.shownRows() {
				if r.ID == gemma {
					h.m.focus = i
				}
			}
			h.expect("Nothing is downloaded again.")
			h.key("r")
			if h.m.ask != askNone {
				t.Fatalf("a fine file asked before retrying (ask %v)", h.m.ask)
			}
			for _, c := range h.api.CallList() {
				if strings.HasPrefix(c, "remove") {
					t.Fatalf("retrying a fine file removed it: %v", h.api.CallList())
				}
			}
			if !h.api.Called("download " + gemma) {
				t.Fatalf("r did not ask the backend to test it again: %v", h.api.CallList())
			}
			// The backend tests it: the row reads as being checked, not ready.
			h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateVerifying, BytesDone: total(gemma), BytesTotal: total(gemma)})
			h.poll()
			row, _ := h.m.progressFor(gemma)
			if got := h.m.shownState(row); got != setupapi.StateVerifying {
				t.Fatalf("a model being tested again shows %q, want verifying", got)
			}
			h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateReady, BytesDone: total(gemma), BytesTotal: total(gemma)})
			h.poll()
			row, _ = h.m.progressFor(gemma)
			if got := h.m.shownState(row); got != setupapi.StateReady {
				t.Fatalf("a model that passed its test again shows %q, want ready", got)
			}
		})
	}
}

// A model from setup's own plan that failed the run's load check for want of
// memory is tested again on r, never deleted; once it passes, the failed run
// is run again to finish setup, as nothing has proven setup ready yet.
func TestRetryOfAPlanModelsLoadCheckFinishesSetupWithoutRemovingIt(t *testing.T) {
	h := startedDownload(t)
	kind, msg := setupapi.ErrTestMemory, "Gemma-4-E4B-it-GGUF is downloaded, but this PC didn't have enough free memory to test it."
	h.api.SetRunState(setupapi.RunFailed)
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, ErrorKind: &kind, Error: &msg,
		BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateReady, BytesDone: total(qwen), BytesTotal: total(qwen)})
	h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateReady, BytesDone: total(emb), BytesTotal: total(emb)})
	h.poll()
	h.poll()
	for i, r := range h.m.shownRows() {
		if r.ID == gemma {
			h.m.focus = i
		}
	}
	h.expect("Nothing is downloaded again.")
	runs := func() int {
		n := 0
		for _, c := range h.api.CallList() {
			if strings.HasPrefix(c, "run ") {
				n++
			}
		}
		return n
	}
	before := runs()
	h.key("r")
	if h.m.ask != askNone {
		t.Fatalf("a fine file asked before retrying (ask %v)", h.m.ask)
	}
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateVerifying, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.poll()
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateReady, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.poll()
	for _, c := range h.api.CallList() {
		if strings.HasPrefix(c, "remove") {
			t.Fatalf("retrying a fine file removed it: %v", h.api.CallList())
		}
	}
	if runs() == before {
		t.Fatalf("a passed retest on a failed run did not finish setup: %v", h.api.CallList())
	}
}

// A run that failed before its load check keeps what it downloaded: those rows
// read "downloaded", are no failure, offer no retry, and the run's own note
// shows only when no download failed (its row would already say why).
func TestUncheckedModelsAreKeptNotFailed(t *testing.T) {
	for _, modelFailed := range []bool{false, true} {
		t.Run(map[bool]string{false: "run stopped", true: "a download failed"}[modelFailed], func(t *testing.T) {
			h := startedDownload(t)
			h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateUnchecked, BytesDone: total(gemma), BytesTotal: total(gemma)})
			h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateUnchecked, BytesDone: total(emb), BytesTotal: total(emb)})
			if modelFailed {
				kind, msg := "network", "The connection dropped."
				h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateFailed, ErrorKind: &kind, Error: &msg, BytesDone: 5e9, BytesTotal: total(qwen)})
			} else {
				h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateUnchecked, BytesDone: total(qwen), BytesTotal: total(qwen)})
			}
			h.api.SetRunState(setupapi.RunFailed)
			raw := "Traceback: init exited 1"
			h.api.SetRunError(modelFailed, raw)
			h.poll()
			h.poll()
			h.expect("downloaded · not checked yet")
			h.expectNot("didn't pass its check")
			h.expectNot(raw)
			want := 0
			if modelFailed {
				want = 1
			}
			if got := h.m.failedCount(); got != want {
				t.Fatalf("failed count = %d, want %d: unchecked models are not failures", got, want)
			}
			if modelFailed {
				h.expectNot(stoppedBeforeCheck)
			} else {
				h.expect("Setup stopped before it could check that the models load.")
			}
			// Focus an unchecked row: r never re-downloads it on its own.
			for i, r := range h.m.shownRows() {
				if r.ID == emb {
					h.m.focus = i
				}
			}
			h.expect(uncheckedLine)
			h.key("d")
			h.expect(raw)
			h.key("d")
			before := len(h.api.CallList())
			h.key("r")
			for _, c := range h.api.CallList()[before:] {
				if strings.HasPrefix(c, "download "+emb) || strings.HasPrefix(c, "remove") {
					t.Fatalf("r on a kept model re-downloaded or removed it: %v", h.api.CallList()[before:])
				}
			}
		})
	}
}

// Models read by the name the backend gives them, the one the Agent UI shows,
// on the choice, the download rows and the GPU step.
func TestModelsUseTheBackendsDisplayName(t *testing.T) {
	p := coldPlan()
	for i := range p.Catalog {
		if p.Catalog[i].ID == qwen {
			p.Catalog[i].Name = "Qwen3.6 35B A3B"
		}
	}
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: gpuShared()})
	h.expect("Qwen3.6 35B A3B")
	h.expect("Default chat: Qwen3.6 35B A3B")
	h.key("enter")
	h.expect("With 40.0 GB for the GPU, Qwen3.6 35B A3B fits.")
	h.key("s")
	h.expect("Qwen3.6 35B A3B")
	h.expectNot("Qwen3.6-35B-A3B")
}

// /gpu names models as the rest of setup does.
func TestSlashGPUUsesDisplayNames(t *testing.T) {
	p := coldPlan()
	for i := range p.Catalog {
		if p.Catalog[i].ID == qwen {
			p.Catalog[i].Name = "Qwen3.6 35B A3B"
		}
	}
	h := newHarness(t, ModeGPU, &f.Fake{P: p, G: gpuShared()})
	h.expect("With 40.0 GB for the GPU, Qwen3.6 35B A3B fits.")
}

// The run downloads Gemma but has no load check for it once another chat
// model is saved: it stays "verifying" in the backend, and the summary still
// counts it as on this PC rather than calling vision off.
func TestTheSummaryCountsAModelTheRunDidNotCheck(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateVerifying, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateReady, BytesDone: total(qwen), BytesTotal: total(qwen)})
	h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateReady, BytesDone: total(emb), BytesTotal: total(emb)})
	h.api.SetRunState(setupapi.RunReady)
	h.poll()
	h.poll()
	if h.m.Screen() != "ready" {
		t.Fatalf("screen = %s, want ready", h.m.Screen())
	}
	h.expect("Vision     Gemma-4-E4B-it")
	h.expectNot("Vision: off")
}

// The load check's run lists no models until `gaia init` starts; meanwhile
// every row is being checked, not queued.
func TestTheLoadCheckNeverReadsQueued(t *testing.T) {
	h := startedDownload(t)
	h.api.Progress(setupapi.ModelProgress{ID: emb, State: setupapi.StateUnchecked, BytesDone: total(emb), BytesTotal: total(emb)})
	h.api.Progress(setupapi.ModelProgress{ID: qwen, State: setupapi.StateUnchecked, BytesDone: total(qwen), BytesTotal: total(qwen)})
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateFailed, BytesDone: 5e8, BytesTotal: total(gemma), ErrorKind: strp("network")})
	h.api.SetRunState(setupapi.RunFailed)
	h.poll()
	h.poll()
	h.focusOnProgress(gemma)
	h.key("r")
	h.api.Progress(setupapi.ModelProgress{ID: gemma, State: setupapi.StateReady, BytesDone: total(gemma), BytesTotal: total(gemma)})
	h.poll()
	h.expect(checkingModels)
	h.api.S.Models = nil
	h.poll()
	h.expectNot("queued")
	h.expectNot("already here")
	h.expect(verifyingLine)
}

// After a /models download the plan has nothing left to download: the overall
// line goes rather than reading 0% of 0 MB.
func TestFinishedModelsDownloadDropsTheEmptyOverallLine(t *testing.T) {
	api := &f.Fake{P: warmPlan(), G: discreteGPU()}
	h := newHarness(t, ModeModels, api)
	h.focusID(oss)
	h.key("space", "a")
	for i := range api.P.Catalog {
		if api.P.Catalog[i].ID == oss {
			api.P.Catalog[i] = f.Entry(oss, chat, 12.1, true, false, false, f.Bool(true), 14.0, 96)
		}
	}
	api.Progress(setupapi.ModelProgress{ID: oss, State: setupapi.StateReady, BytesDone: 12_100_000_000, BytesTotal: 12_100_000_000})
	h.poll()
	h.expect("Downloads finished.")
	h.expectNot("Overall")
	h.expectNot("0/0 MB")
}

// --- a model the NPU can't run yet -------------------------------------------

// The NPU isn't set up, so the FLM model is hard-blocked: the backend marks it
// unfit with the "npu" code and no memory numbers, and refuses the pull.
func TestUnreadyNPUModelIsBlockedNotAcknowledged(t *testing.T) {
	api := &f.Fake{P: flmBlocked(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.key("l")
	h.focusID(flm)
	h.expect("[!] won't fit")
	if m := h.m.marks(h.m.items()[h.m.focus], 80); strings.Contains(m, markRecommended) {
		t.Fatalf("a blocked NPU model kept the recommendation star: %q", m)
	}
	h.expect(cantRunLine(f.Str(notReadyReason)))
	if s := h.screen(); strings.Contains(s, "Needs about") {
		t.Fatalf("a blocked NPU model was given a memory warning:\n%s", s)
	}
}

// Every NPU reason is shown as its own clause with exactly one full stop:
// no NPU is a hardware statement, not ready names a fix, an unavailable
// backend starts with "this", and a driver message may already end in a stop.
func TestUnreadyNPUModelShowsEachReasonVerbatim(t *testing.T) {
	for _, tc := range []struct{ name, reason, want string }{
		{
			"not ready",
			notReadyReason,
			"This model can't be used on this PC: Needs this PC's NPU set up first: " +
				"Locked-memory limit is too low. Raise the limit.",
		},
		{
			"no NPU",
			noNpuReason,
			"This model can't be used on this PC: Runs on a Ryzen AI NPU, " +
				"and Lemonade reports none on this PC.",
		},
		{
			"backend cannot run FLM",
			"this Lemonade cannot run flm models on this PC",
			"This model can't be used on this PC: This Lemonade cannot run flm models on this PC.",
		},
		{
			"driver message ends in a full stop",
			"needs an AMD Ryzen AI NPU and its driver (install the driver.)",
			"This model can't be used on this PC: Needs an AMD Ryzen AI NPU " +
				"and its driver (install the driver).",
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			api := &f.Fake{P: flmBlockedWith(tc.reason), G: discreteGPU()}
			h := newHarness(t, ModeFirstRun, api)
			h.key("l")
			h.focusID(flm)
			h.expect(tc.want)
			if s := flat(h.screen()); strings.Contains(s, "..") {
				t.Fatalf("the reason was punctuated twice:\n%s", s)
			}
			// Still blocked, whichever reason it is.
			if h.m.sel.canChat(flm) {
				t.Fatal("a blocked NPU model was a chat candidate")
			}
		})
	}
}

// The caption must not read as a model that runs on the NPU now.
func TestUnreadyNPUModelCaptionDoesNotSayItRuns(t *testing.T) {
	api := &f.Fake{P: flmBlocked(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.key("l")
	h.focusID(flm)
	h.expect(npuBlockedPurpose)
	h.expectNot("Answers your chats. Runs on the NPU")
}

// Pressing space on a blocked model can't make it the chat model, whether it
// is already in Lemonade or would have to download first.
func TestUnreadyNPUModelIsNeverTheChatModel(t *testing.T) {
	// Downloaded but not planned, so it sits in "Already in Lemonade" and space
	// would otherwise make it the chat model.
	p := flmBlocked()
	for i := range p.Catalog {
		if sameID(p.Catalog[i].ID, flm) {
			p.Catalog[i].Planned, p.Catalog[i].Selected = false, false
		}
	}
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	if !h.m.sel.canChat(gemma) {
		t.Fatal("the fixture's working chat model must be selectable")
	}
	if h.m.sel.canChat(flm) {
		t.Fatal("a blocked NPU model was a chat candidate")
	}
	for _, c := range h.m.sel.chatCandidates() {
		if sameID(c.id, flm) {
			t.Fatal("a blocked NPU model was offered in the chat picker")
		}
	}
	h.key("l")
	h.focusID(flm)
	h.key("space")
	if sameID(h.m.sel.chat, flm) {
		t.Fatal("a blocked NPU model became the chat model")
	}
	h.key("enter")
	if api.Called("chat " + flm) {
		t.Fatalf("a blocked NPU model was saved as chat: %v", api.CallList())
	}
}

// The tick is the download set: space must not add a blocked model to it, nor
// leave one there when it arrived ticked (recommended, or from a kept model).
func TestUnreadyNPUModelCannotEnterTheDownloadSet(t *testing.T) {
	api := &f.Fake{P: flmBlocked(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.key("l")
	h.focusID(flm)
	h.key("space")
	for _, r := range h.m.sel.pending() {
		if sameID(r.id, flm) {
			t.Fatalf("a blocked NPU model was queued to download: %v", h.m.sel.pending())
		}
	}
	if h.m.sel.ticked[flm] {
		t.Fatal("a blocked NPU model was ticked for download")
	}

	// Already ticked before it was blocked: newSelection ticks every selected
	// model, so pending must still keep it out and space must not re-add it.
	// Not downloaded, so it has a real tick rather than being installed.
	p := flmBlocked()
	for i := range p.Catalog {
		if sameID(p.Catalog[i].ID, flm) {
			p.Catalog[i].Selected, p.Catalog[i].Downloaded = true, f.Bool(false)
		}
	}
	api2 := &f.Fake{P: p, G: discreteGPU()}
	h2 := newHarness(t, ModeFirstRun, api2)
	if !h2.m.sel.ticked[flm] {
		t.Fatal("the fixture must arrive ticked, to prove pending skips it")
	}
	for _, r := range h2.m.sel.pending() {
		if sameID(r.id, flm) {
			t.Fatalf("a ticked blocked NPU model stayed in the download set: %v", h2.m.sel.pending())
		}
	}
	h2.key("l")
	h2.focusID(flm)
	h2.key("space")
	for _, r := range h2.m.sel.pending() {
		if sameID(r.id, flm) {
			t.Fatalf("unticking reinstated a blocked NPU model: %v", h2.m.sel.pending())
		}
	}
}

// A cloud chat downloads no chat model, and a blocked NPU model must not
// appear among its candidates either.
func TestCloudPickerUnaffectedByNPUBlock(t *testing.T) {
	p := flmBlocked()
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api, func(o *Options) { o.Cloud = true })
	h.expect(cloudNoDownload)
	for _, c := range h.m.sel.chatCandidates() {
		if sameID(c.id, flm) {
			t.Fatal("a blocked NPU model was offered to a cloud chat")
		}
	}
	h.expect("embeddinggemma-300m")
	h.expectNot(flm)
	h.key("enter")
	if !api.Called("run cloud=true") {
		t.Fatalf("a cloud run must skip the chat model: %v", api.CallList())
	}
}

// The memory path is unchanged: an unfit model with numbers still asks, and
// acknowledging it still lets the download go ahead.
func TestMemoryUnfitModelStillAsksAndCanBeConfirmed(t *testing.T) {
	api := &f.Fake{P: small16(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.focusID(qwen)
	h.expect("won't fit")
	h.key("space", "enter")
	h.expect(noFitAsk(27.1, 16))
	if api.Called("run") {
		t.Fatal("a memory-unfit model downloaded before it was confirmed")
	}
	h.key("y")
	if !api.Called("run") {
		t.Fatalf("an acknowledged memory-unfit model must go ahead: %v", api.CallList())
	}
}

// --- a model no runtime on this PC can run (#7341) ----------------------------

const backendReason = "this Lemonade cannot run llamacpp models on this PC"

// qwenBackendBlocked is small16 with Qwen's llama.cpp backend unable to run
// here. The plan keeps the memory numbers alongside the "backend" code, which
// is what sent it down the memory-warning path.
func qwenBackendBlocked() setupapi.Plan {
	p := small16()
	for i := range p.Catalog {
		if p.Catalog[i].ID == qwen {
			p.Catalog[i].NeedGB, p.Catalog[i].CapacityGB = f.Float(5), f.Float(16)
			p.Catalog[i].FitCode = f.Str("backend")
			p.Catalog[i].FitReason = f.Str(backendReason)
		}
	}
	return p
}

func TestBackendUnrunnableModelIsBlockedNotAcknowledged(t *testing.T) {
	api := &f.Fake{P: qwenBackendBlocked(), G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.focusID(qwen)
	h.expect(cantRunLine(f.Str(backendReason)))
	h.expect(backendBlockedPurpose)
	h.expectNot("Needs about")
	h.expectNot(npuBlockedPurpose)
	h.key("space")
	if h.m.sel.ticked[qwen] {
		t.Fatal("a model no runtime here can run was ticked")
	}
	if h.m.sel.canChat(qwen) {
		t.Fatal("a model no runtime here can run was a chat candidate")
	}
	h.m.sel.pickChat(qwen)
	if sameID(h.m.sel.chat, qwen) {
		t.Fatal("a model no runtime here can run became the chat model")
	}
	h.key("enter")
	if s := h.screen(); strings.Contains(s, "download anyway") {
		t.Fatalf("a backend-blocked model was offered behind a memory prompt:\n%s", s)
	}
	for _, r := range h.m.sel.pending() {
		if sameID(r.id, qwen) {
			t.Fatalf("a backend-blocked model was queued: %v", h.m.sel.pending())
		}
	}
}

// Only "npu" and "backend" block; a memory verdict, an unknown code, or a fit
// never does.
func TestCantRunHereOnlyForRuntimeCodes(t *testing.T) {
	no, yes := false, true
	for _, tc := range []struct {
		fits *bool
		code *string
		want bool
	}{
		{&no, f.Str("npu"), true},
		{&no, f.Str("backend"), true},
		{&no, f.Str("memory"), false},
		{&no, f.Str(""), false},
		{&no, f.Str("Backend"), false},
		{&no, nil, false},
		{&yes, f.Str("backend"), false},
		{nil, f.Str("backend"), false},
	} {
		r := rowEntry{fits: tc.fits, fitCode: tc.code}
		if got := r.cantRunHere(); got != tc.want {
			t.Errorf("fits=%v code=%v: cantRunHere=%v, want %v", tc.fits, tc.code, got, tc.want)
		}
	}
}

// A PC whose model shares its RAM says how much it keeps for other apps,
// behind d with the other machine details; a PC with no reserve never does.
func TestAPCThatSharesRAMSaysWhatItKeepsForApps(t *testing.T) {
	h := newHarness(t, ModeFirstRun, &f.Fake{P: smallPC(), G: discreteGPU()})
	h.expectNot(leftForAppsLine(13.1))
	h.key("d")
	h.expect(leftForAppsLine(13.1))

	big := newHarness(t, ModeFirstRun, &f.Fake{P: coldPlan(), G: discreteGPU()})
	big.key("d")
	big.expectNot("for your other apps")
}

// A tight default still appears but is not labelled as a recommendation.
func TestATightDefaultWarnsInsteadOfPromisingRoom(t *testing.T) {
	p := smallPC()
	p.Catalog[0].Tight = true
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	h.focusID(qwen2b)
	h.expect(tightLine)
	h.expectNot(fitLine(4.1, 10.7))
	// The embedding model can still be recommended independently of chat.
	var chatRow, embeddingRow string
	for _, line := range strings.Split(h.screen(), "\n") {
		switch {
		case strings.Contains(line, "(•) "+shortName(qwen2b)):
			chatRow = line
		case strings.Contains(line, "[x] "+shortName(emb)):
			embeddingRow = line
		}
	}
	if !strings.Contains(chatRow, tightChip) || strings.Contains(chatRow, markRecommended) {
		t.Fatalf("expected a tight chat model without a recommendation, got %q", chatRow)
	}
	if !strings.Contains(embeddingRow, markRecommended) {
		t.Fatalf("expected the embedding recommendation, got %q", embeddingRow)
	}
	h.key("d")
	h.expectNot(leftForAppsLine(13.1))
}

func TestTightDefaultNeedsConfirmationEvenOnDisk(t *testing.T) {
	for _, installed := range []bool{false, true} {
		p := smallPC()
		p.Catalog[0].Tight = true
		p.Catalog[0].Downloaded = f.Bool(installed)
		api := &f.Fake{P: p, G: discreteGPU()}
		h := newHarness(t, ModeFirstRun, api)
		h.key("enter")
		h.expect("use it anyway")
		h.key("n")
		if api.Called("run") || api.Called("chat") {
			t.Fatalf("declining the tight default changed setup: %v", api.CallList())
		}
		h.key("enter", "y")
		if !api.Called("run") || api.Called("chat") {
			t.Fatalf("accepting the default should run without changing the chat choice: %v", api.CallList())
		}
	}
}

func TestOverBudgetDefaultNeedsConfirmationEvenOnDisk(t *testing.T) {
	p := smallPC()
	p.Catalog[0].Fits = f.Bool(false)
	p.Catalog[0].NeedGB = f.Float(12.0)
	p.Catalog[0].Downloaded = f.Bool(true)
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.key("enter")
	h.expect("Needs about 12.0 GB; this PC has 10.7 GB.")
	h.expect("use it anyway")
	h.expectNot("download anyway")
	h.key("n")
	if api.Called("run") || api.Called("chat") {
		t.Fatalf("declining a downloaded default changed setup: %v", api.CallList())
	}
	h.key("enter", "y")
	if !api.Called("run") || api.Called("chat") {
		t.Fatalf("confirmation should use the default: %v", api.CallList())
	}
}

func TestChatRowUsesTheSameBudgetAsTheMachineDetails(t *testing.T) {
	p := smallPC()
	p.CapacityGB = f.Float(6.4)
	h := newHarness(t, ModeFirstRun, &f.Fake{P: p, G: discreteGPU()})
	h.focusID(qwen2b)
	h.expect(fitLine(4.1, 6.4))
	h.expectNot(fitLine(4.1, 10.7))
}

func TestRevertingSearchAfterDecliningChatSavesTheVisibleChoice(t *testing.T) {
	p := smallPC()
	api := &f.Fake{P: p, G: discreteGPU(), NoFit: map[string]setupapi.Ack{
		qwen4b: {Code: "no_fit", ModelID: qwen4b, Message: "This model may be slow."},
	}}
	h := newHarness(t, ModeFirstRun, api)
	// The real backend returns a fresh plan for every change.
	api.P.Catalog = append([]setupapi.CatalogEntry(nil), p.Catalog...)
	h.m.sel.pickChat(qwen4b)
	h.focusID(emb)
	h.key("space", "enter")
	h.expect("This model may be slow.")
	if !api.Called("skip "+emb+" true") || api.Called("run") {
		t.Fatalf("expected only the search change before confirmation: %v", api.CallList())
	}
	h.key("n")
	h.m.sel.pickChat(qwen2b)
	h.focusID(emb)
	h.key("space", "enter")
	if !api.Called("skip "+emb+" false") || !api.Called("run") || api.P.Catalog[1].Skipped {
		t.Fatalf("expected the restored search choice before setup: %v", api.CallList())
	}
}

func TestSaveErrorKeepsTheLastSavedSearchChoiceAndPendingEdits(t *testing.T) {
	h := newHarness(t, ModeFirstRun, &f.Fake{P: smallPC(), G: discreteGPU()})
	h.m.sel.pickChat(qwen4b)
	h.focusID(emb)
	h.key("space")
	saved := smallPC()
	saved.Catalog[1].Skipped, saved.Catalog[1].Selected = true, false
	h.m, _ = h.m.applied(appliedMsg{plan: saved, err: errors.New("chat model unavailable")})
	if _, changed := h.m.sel.searchChange(); changed || h.m.sel.chat != qwen4b {
		t.Fatal("lost the saved search change or the pending chat model")
	}
	h.focusID(emb)
	h.key("space")
	if _, changed := h.m.sel.searchChange(); !changed {
		t.Fatal("reverting search must send a new choice")
	}
}

func TestChangingSearchDefersAnOldChatMemoryVerdict(t *testing.T) {
	p := smallPC()
	p.Catalog[0].Fits = f.Bool(false)
	p.Catalog[0].NeedGB = f.Float(12.0)
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.focusID(emb)
	h.key("space")
	// Skipping the pending search download brings the default back in budget.
	api.P.Catalog[0].Fits, api.P.Catalog[0].NeedGB = f.Bool(true), f.Float(9.0)
	h.key("enter")
	if !api.Called("skip") || !api.Called("run") {
		t.Fatalf("the stale plan prevented the updated fit check: %v", api.CallList())
	}
}

func TestRecheckTightChatAfterEnablingSearch(t *testing.T) {
	p := smallPC()
	p.Catalog[1].Skipped, p.Catalog[1].Selected = true, false
	api := &f.Fake{P: p, G: discreteGPU()}
	h := newHarness(t, ModeFirstRun, api)
	h.focusID(emb)
	h.key("space")
	// Skip returns a new plan where the two models together need more RAM.
	api.P.Catalog[0].Tight = true
	h.key("enter")
	h.expect("use it anyway")
	if !api.Called("skip") || api.Called("run") {
		t.Fatalf("new search model downloaded before confirmation: %v", api.CallList())
	}
	h.key("y")
	if !api.Called("run") {
		t.Fatalf("the confirmed selection didn't run: %v", api.CallList())
	}
}

// A model that fits but leaves other apps little room is marked and explained.
func TestATightModelIsMarkedAndSaysWhy(t *testing.T) {
	h := newHarness(t, ModeFirstRun, &f.Fake{P: smallPC(), G: discreteGPU()})
	h.focusID(qwen4b)
	h.expect("[!] " + tightChip)
	h.expect(tightLine)
	h.focusID(qwen2b)
	h.expectNot(tightLine)
}
