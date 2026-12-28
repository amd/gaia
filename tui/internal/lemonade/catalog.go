// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"slices"
	"sort"
	"strings"
)

// Entry is one row of the model picker: a catalog model, or a local
// recommendation the catalog does not list yet (a custom model before its
// first pull).
type Entry struct {
	Model       Model
	Recommended *Recommended
	// Listed is false when the id came only from the recommendation list.
	Listed bool
	// Pull can make this unlisted model available by installing its engine.
	needsEngine bool
	// Fits is meaningful for local models only; Reason says why not.
	Fits   bool
	Reason string
	// FitUnknown is set when the PC or the model's size could not be read,
	// so the row is blocked without having been judged too big.
	FitUnknown bool
	// Tight: it fits, but leaves other apps less RAM than GAIA keeps for them.
	// Still selectable.
	Tight bool
	// LowDisk warns that downloading it would nearly fill the model drive.
	// Still selectable.
	LowDisk string
}

// TightNote says what a Tight model costs, in the Agent UI's words
// (setup.models.warn.tight).
const TightNote = "Leaves your other apps little memory, so your PC may slow down while it runs."

// NPUVerdict is what the setup plan says about this PC's Ryzen AI NPU, in the
// four states that must stay distinct: ready, present but not ready, absent,
// and not known because the plan could not be read.
//
// Known false is not "no NPU": it is "nobody measured", and it must not read as
// absence. It is not permission either; the memory rule decides. Reasons is the
// server's own words for what stops the NPU when it is present but not ready.
//
// Capacity cannot answer this. Its NPU memory is zero both for a PC with no NPU
// and for one that has one Lemonade did not measure.
type NPUVerdict struct {
	Present bool
	Ready   bool
	Known   bool
	Reasons []string
}

// Blocks reports whether a known verdict stops an NPU model from running here,
// and why. Ready and unknown both return false: ready is permission, and
// unknown is a gap that the memory check handles without claiming absence.
func (v NPUVerdict) Blocks() (reason string, blocked bool) {
	if v.Ready || !v.Known {
		return "", false
	}
	if !v.Present {
		return "runs on a Ryzen AI NPU, and Lemonade reports none on this PC", true
	}
	if len(v.Reasons) == 0 {
		return "this PC's NPU is not ready to run a model yet", true
	}
	return v.Reasons[0], true
}

// SizeGB is the download size, from the catalog or the recommendation.
func (e Entry) SizeGB() float64 {
	// Lemonade lists only the part of such a model the NPU loads.
	if e.Recommended != nil && e.Recommended.ListedOnly && e.Recommended.SizeGB > 0 {
		return e.Recommended.SizeGB
	}
	if e.Model.Size > 0 {
		return e.Model.Size
	}
	if e.Recommended != nil {
		return e.Recommended.SizeGB
	}
	return 0
}

// Featured reports a row shown under "Recommended": a recommendation that is
// neither just an option nor experimental.
func (e Entry) Featured() bool {
	return e.Recommended != nil && !e.Recommended.Option && !e.Recommended.Experimental &&
		(!e.Recommended.Floor || (e.Fits && !e.Tight))
}

// Experimental reports a row the picker tags Experimental, with ExperimentalWarning.
func (e Entry) Experimental() bool {
	return e.Recommended != nil && e.Recommended.Experimental
}

// engine is the Lemonade recipe the row's model runs on, lower-cased.
func (e Entry) engine() string {
	engine := e.Model.Recipe
	if engine == "" && e.Recommended != nil {
		engine = e.Recommended.Engine
	}
	return strings.ToLower(engine)
}

// OnNPU reports a FastFlowLM model, which the NPU runs from system RAM.
func (e Entry) OnNPU() bool {
	return e.Model.Recipe == "flm" || (e.Recommended != nil && e.Recommended.Device == "npu")
}

// Selectable reports whether choosing the row can proceed: a downloaded local
// model, a local model that fits (it downloads first), or a listed cloud model.
func (e Entry) Selectable() bool {
	if e.Unavailable() {
		return false
	}
	if e.Model.Cloud() {
		return true
	}
	// On a PC that can run it, a downloaded model need not be checked against
	// memory; a known absent or not-ready NPU already set FitUnknown, so it
	// stays blocked. An unknown verdict leaves the file selectable.
	if e.Model.Downloaded && !e.FitUnknown {
		return true
	}
	return e.Fits
}

// Unavailable reports a recommended built-in this Lemonade does not offer, as
// opposed to one that does not fit this PC.
func (e Entry) Unavailable() bool {
	return !e.Listed && !e.needsEngine && e.Recommended != nil && e.Recommended.RegisterAs == "" && e.Recommended.Device != "npu"
}

// NeedsDownload reports whether choosing the row must pull the model first.
func (e Entry) NeedsDownload() bool {
	return !e.Model.Cloud() && !e.Model.Downloaded && e.Recommended.providerOr("local") == "local"
}

func (r *Recommended) providerOr(def string) string {
	if r == nil {
		return def
	}
	return r.Provider
}

func isChatModel(m Model) bool {
	if m.ID == "" || strings.HasPrefix(m.Recipe, "collection.") {
		return false
	}
	chat, other := false, false
	// The same labels as NON_CHAT_LABELS in src/gaia/installer/model_choice.py, pinned by a test.
	for _, label := range m.Labels {
		switch label {
		case "embeddings", "embedding", "image", "reranker", "reranking", "audio", "tts", "stt", "transcription",
			"realtime-transcription", "classification", "video", "image-to-video", "3d", "audio-generation",
			"voice-design", "upscaling":
			other = true
		case "single-turn":
			// FLM builds that answer one message at a time cannot hold a conversation.
			return false
		case "chat":
			chat = true
		}
	}
	// `chat` wins, as in the Agent UI: FLM omni models are labeled `chat` and `audio`.
	// Cloud listings do not always carry labels; their provider prefix is enough.
	return chat || (!other && m.Cloud())
}

// Catalog lists every chat model Lemonade offers for provider, downloaded or
// not, with the recommendations first and each local model judged against
// capacity and the plan's NPU verdict. When capErr is set the machine could not
// be read, so no local download is allowed: a model that cannot be shown to
// fit must not be pulled. added are the models the user added from a link
// (ReadCustomModels).
func (c *Client) Catalog(ctx context.Context, provider string, capacity Capacity, capErr error, npu NPUVerdict, added ...Recommended) ([]Entry, error) {
	var reply struct {
		Data []Model `json:"data"`
	}
	if err := c.request(ctx, "GET", "/models?show_all=true", nil, &reply); err != nil {
		return nil, err
	}
	var models []Model
	for _, m := range reply.Data {
		if !isChatModel(m) {
			continue
		}
		if provider == "local" && !m.Cloud() {
			models = append(models, m)
		} else if provider != "local" && m.Cloud() && strings.HasPrefix(m.ID, provider+".") {
			models = append(models, m)
		}
	}
	entries := BuildEntries(provider, models, capacity, capErr, npu, added...)
	// Older servers can offer an experimental Loom backend without knowing
	// this model. Only check the version when the download relies on it.
	hidden := func(e Entry) bool { return e.needsEngine }
	if slices.ContainsFunc(entries, hidden) {
		_, external, err := SavedExternal()
		if err != nil {
			return nil, err
		}
		if external {
			return slices.DeleteFunc(entries, hidden), nil
		}
		var health healthReply
		if err := c.request(ctx, http.MethodGet, "/health", nil, &health); err != nil {
			return nil, fmt.Errorf("checking whether Lemonade hides models until backend installation: %w", err)
		}
		if !versionAtLeast(health.Version, "2026.52.0") {
			entries = slices.DeleteFunc(entries, hidden)
		}
	}
	return entries, nil
}

// BuildEntries orders and judges a provider's catalog: recommendations first
// (including ones the catalog lacks), then the models the user added, then
// the rest, selectable before not.
func BuildEntries(provider string, models []Model, capacity Capacity, capErr error, npu NPUVerdict, added ...Recommended) []Entry {
	judge := func(e *Entry) {
		// Readiness is a hardware check, so it runs before the ones that only
		// decide whether a download is needed: a downloaded model skips those,
		// never this.
		if e.OnNPU() {
			if reason, blocked := npu.Blocks(); blocked {
				e.FitUnknown = true
				e.Reason = reason
				return
			}
		}
		// A downloaded floor model can still leave other apps short of memory.
		// Keep it selectable even if the server can't report this PC's capacity.
		floor := e.Recommended != nil && e.Recommended.Floor
		if e.Model.Cloud() || (e.Model.Downloaded && (!floor || capErr != nil)) {
			e.Fits = true
			return
		}
		if capErr != nil {
			e.FitUnknown = true
			e.Reason = "cannot check this PC's memory: " + capErr.Error()
			return
		}
		size := e.SizeGB()
		if size <= 0 {
			e.FitUnknown = true
			e.Reason = "Lemonade did not report its size, so GAIA cannot check it fits"
			return
		}
		kv := 0.0
		if e.Recommended != nil {
			kv = e.Recommended.KVCacheGB()
		}
		kv += RuntimeExtraGB(e.engine(), size)
		pool := capacity
		if e.OnNPU() {
			npuMem, ok := capacity.NPU()
			if !ok {
				e.Reason = "it runs on a Ryzen AI NPU, and Lemonade reports no NPU memory for it"
				return
			}
			pool = npuMem
		}
		if e.Model.Downloaded {
			pool.DiskFreeGB = -1
		}
		e.Fits, e.Reason = pool.Fit(size, kv)
		if e.Fits && !e.OnNPU() {
			roomy, _ := pool.WithAppHeadroom().Fit(size, kv)
			e.Tight = !roomy
		}
		if e.Fits && !e.Model.Downloaded {
			e.LowDisk = pool.LowDiskNote(size)
		}
	}

	used := make([]bool, len(models))
	var head, rest []Entry
	place := func(e Entry) {
		if e.Featured() {
			head = append(head, e)
		} else {
			rest = append(rest, e)
		}
	}
	heads := RecommendedFor(provider)
	_, hasNPUMemory := capacity.NPU()
	if provider == "local" {
		heads = append(heads, added...)
	}
	for _, rec := range heads {
		rec := rec
		matched := false
		for i, m := range models {
			if !used[i] && rec.Matches(m.ID) {
				used[i], matched = true, true
				if rec.Engine != "" && !capacity.RunsEngine(rec.Engine) {
					// Lemonade lists it but reports no usable backend for its
					// engine here: not an option, as an absent NPU is not.
					continue
				}
				e := Entry{Model: m, Recommended: &rec, Listed: true}
				judge(&e)
				place(e)
			}
		}
		// A cloud recommendation the account does not list is simply absent.
		if matched || provider != "local" {
			continue
		}
		e := Entry{Model: Model{ID: rec.ID}, Recommended: &rec}
		switch {
		case rec.Device == "npu" && !rec.Custom && npu.Known && !npu.Present:
			// A confirmed-absent NPU is not a broken option to explain; it is
			// not an option. A custom model stays so the user can remove it.
			continue
		case rec.Device == "npu" && !rec.Custom && !npu.Known && (capErr != nil || !hasNPUMemory):
			// An unknown verdict cannot vouch for an NPU, and with no NPU memory
			// reported the row could never be selected. Hide it as before.
			continue
		case rec.ListedOnly:
			// An older Lemonade does not have it, so the pull could only fail.
			continue
		case rec.Device == "npu":
			// Lemonade lists FLM models only once its NPU backend is in; Pull
			// installs it. A PC whose NPU is not ready, or whose verdict is
			// unknown, keeps the row so the reason stays visible.
			judge(&e)
		case !rec.Custom && capacity.hiddenEngines[rec.Engine]:
			e.needsEngine = true
			e.Model.Recipe = rec.Engine
			judge(&e)
		case rec.Engine != "" && !rec.Custom:
			// An engine-specific built-in this Lemonade does not list: an older
			// Lemonade, or a PC its engine does not run on.
			continue
		case rec.RegisterAs == "":
			// A built-in this Lemonade does not ship: it cannot be pulled by name.
			e.Reason = "this Lemonade server does not offer it; update Lemonade with `gaia init`"
		default:
			judge(&e)
		}
		place(e)
	}
	for i, m := range models {
		if used[i] {
			continue
		}
		e := Entry{Model: m, Listed: true}
		judge(&e)
		rest = append(rest, e)
	}
	sort.SliceStable(rest, func(i, j int) bool {
		if rest[i].Selectable() != rest[j].Selectable() {
			return rest[i].Selectable()
		}
		if rest[i].Model.Downloaded != rest[j].Model.Downloaded {
			return rest[i].Model.Downloaded
		}
		return strings.ToLower(rest[i].Model.ID) < strings.ToLower(rest[j].Model.ID)
	})
	return append(head, rest...)
}

// PullProgress is one progress report from a streamed download.
type PullProgress struct {
	File       string  `json:"file"`
	FileIndex  int     `json:"file_index"`
	TotalFiles int     `json:"total_files"`
	Downloaded int64   `json:"bytes_downloaded"`
	Total      int64   `json:"bytes_total"`
	Percent    float64 `json:"percent"`
}

// PullRequest builds the /pull body for an entry. Built-ins go by name only —
// sending a recipe for one makes Lemonade treat it as a registration and 400
// (#1655); a custom model carries its registration fields.
func PullRequest(e Entry) map[string]any {
	body := map[string]any{"model_name": e.Model.ID, "stream": true}
	r := e.Recommended
	if r == nil || r.RegisterAs == "" {
		return body
	}
	body["model_name"] = r.RegisterAs
	body["checkpoint"] = r.Checkpoint
	body["recipe"] = r.Recipe
	if r.MMProj != "" {
		body["mmproj"] = r.MMProj
	}
	if r.Vision {
		body["vision"] = true
	}
	if r.Reasoning {
		body["reasoning"] = true
	}
	return body
}

// Pull downloads (and for a custom model, registers) an entry, reporting
// progress. It refuses an entry that does not fit: the picker should never
// offer one, and this is the last line that keeps it from happening anyway.
func (c *Client) Pull(ctx context.Context, e Entry, progress func(PullProgress)) error {
	if !e.NeedsDownload() {
		return fmt.Errorf("%s does not need a download", e.Model.ID)
	}
	if !e.Fits {
		return fmt.Errorf("%s will not fit this PC: %s", e.Model.ID, e.Reason)
	}
	base := c.current()
	if err := validateURL(base, true); err != nil {
		return err
	}
	if e.OnNPU() && !e.Listed {
		// Lemonade lists no FLM model, and pulls none, until the backend is in.
		// The install downloads a release, so like the pull only ctx bounds it.
		installer := &Client{BaseURL: base, HTTP: &http.Client{CheckRedirect: c.HTTP.CheckRedirect}}
		if err := installer.installNPUBackend(ctx); err != nil {
			return fmt.Errorf("could not install Lemonade's NPU backend for %s: %w", e.Model.ID, err)
		}
	}
	// On a user's server a listed built-in can be pulled by name without
	// changing the server's setup. The server owns its backend lifecycle.
	if engine := e.engine(); preinstalledEngines[engine] && !ExternalModeActive() {
		installer := &Client{BaseURL: base, HTTP: &http.Client{CheckRedirect: c.HTTP.CheckRedirect}}
		if err := installer.installEngineBackend(ctx, engine); err != nil {
			return fmt.Errorf("%s runs on Lemonade's %s engine, and nothing was downloaded: %w", e.Model.ID, engine, err)
		}
	}
	b, err := json.Marshal(PullRequest(e))
	if err != nil {
		return fmt.Errorf("could not encode the download request")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, base+"/pull", bytes.NewReader(b))
	if err != nil {
		return fmt.Errorf("invalid Lemonade address")
	}
	req.Header.Set("Content-Type", "application/json")
	key, err := APIKeyFor(ctx, base)
	if err != nil {
		return err
	}
	if key != "" {
		req.Header.Set("Authorization", "Bearer "+key)
	}
	// A download runs for as long as it takes; ctx is the only bound.
	httpc := &http.Client{CheckRedirect: c.HTTP.CheckRedirect}
	resp, err := httpc.Do(req)
	if err != nil {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		return fmt.Errorf("Lemonade did not respond to the download request. Check it is running and retry")
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("Lemonade refused to download %s (HTTP %d). Check its log, then retry", e.Model.ID, resp.StatusCode)
	}
	return readPullStream(resp.Body, e.Model.ID, progress)
}

func readPullStream(body interface{ Read([]byte) (int, error) }, id string, progress func(PullProgress)) error {
	scanner := bufio.NewScanner(body)
	scanner.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	event := ""
	for scanner.Scan() {
		line := scanner.Text()
		switch {
		case strings.HasPrefix(line, "event:"):
			event = strings.TrimSpace(strings.TrimPrefix(line, "event:"))
		case strings.HasPrefix(line, "data:"):
			data := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
			switch event {
			case "complete":
				return nil
			case "error":
				var e struct {
					Error string `json:"error"`
				}
				_ = json.Unmarshal([]byte(data), &e)
				if e.Error == "" {
					e.Error = data
				}
				return fmt.Errorf("download of %s failed: %s", id, e.Error)
			default:
				var p PullProgress
				if json.Unmarshal([]byte(data), &p) == nil && progress != nil {
					progress(p)
				}
			}
		}
	}
	if err := scanner.Err(); err != nil {
		return fmt.Errorf("download of %s was interrupted: %v", id, err)
	}
	return fmt.Errorf("download of %s ended without Lemonade confirming it finished. Retry to resume", id)
}
