// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package setupapi reads setup's model plan and GPU memory split from the GAIA
// daemon, and sends the user's choices back.
//
// The daemon serves the Agent UI's own setup handlers under /daemon/v1/setup
// and /daemon/v1/gpu-memory, so the TUI and the Agent UI read one plan and make
// one set of choices. Nothing here decides what setup downloads; it only
// carries the backend's answer. Every *_gb field is decimal GB (10^9 bytes).
package setupapi

// Plan is GET /daemon/v1/setup/plan.
type Plan struct {
	Profile            string         `json:"profile"`
	Lemonade           LemonadeInfo   `json:"lemonade"`
	ChatModel          ChatModel      `json:"chat_model"`
	RecommendedModel   *string        `json:"recommended_model"`
	DecidedAfterServer bool           `json:"decided_after_server"`
	CapacityGB         *float64       `json:"capacity_gb"`
	MemoryGB           *float64       `json:"memory_gb"`
	MemorySource       *string        `json:"memory_source"`
	Disk               Disk           `json:"disk"`
	DownloadGB         *float64       `json:"download_gb"`
	DiskWarning        *string        `json:"disk_warning"`
	SkippedModels      []string       `json:"skipped_models"`
	Catalog            []CatalogEntry `json:"catalog"`
	Models             []CatalogEntry `json:"models"`
	// Components is everything besides the models that setup fetches.
	Components []Component `json:"components"`
	// Backends is what Lemonade reports for this PC.
	Backends []Backend `json:"backends"`
	// VisionModel is the model the user chose to read images; nil is GAIA's
	// choice.
	VisionModel *string `json:"vision_model"`
	// NPU is whether this PC has a Ryzen AI NPU and whether it can run a model
	// yet, as the backend's own checks in npu_linux.py see it. It is nil when
	// the plan omits the field, as daemons before v0.25.4 do; that is unknown,
	// not evidence that the PC has no NPU.
	NPU *NPU `json:"npu"`
	// LeftForAppsGB is the RAM other apps keep with the recommended model
	// loaded; nil when the model has its own GPU memory, or from daemons that
	// predate it.
	LeftForAppsGB *float64 `json:"left_for_apps_gb"`
}

// NPU is the plan's "npu" field: present is whether Lemonade reports one on
// this PC at all, ready whether it can load a model today, and Problems what
// stops it when it can't (an empty list when nothing does).
//
// A model that needs the NPU and finds it present but not ready is not a model
// to drop: it is one to set the NPU up for. Only absent is "this PC has none".
type NPU struct {
	Present  bool         `json:"present"`
	Ready    bool         `json:"ready"`
	Problems []NPUProblem `json:"problems"`
}

// NPUProblem is one reason the NPU can't load a model yet, in words to show:
// npu_linux.NpuProblem as the plan sends it.
type NPUProblem struct {
	Code  string `json:"code"`
	Title string `json:"title"`
	Fix   string `json:"fix"`
}

// Component is something setup fetches that isn't a model. SizeGB is nil when
// it can't be known before the download starts, Installed when the plan can't
// tell yet.
type Component struct {
	ID        string   `json:"id"`
	Version   *string  `json:"version"`
	SizeGB    *float64 `json:"size_gb"`
	Source    string   `json:"source"`
	Installed *bool    `json:"installed"`
}

// IsInstalled is false for a component not here yet and for an unknown answer.
func (c Component) IsInstalled() bool { return c.Installed != nil && *c.Installed }

// Backend is one way Lemonade can run a recipe on this PC.
type Backend struct {
	Recipe  string  `json:"recipe"`
	Backend string  `json:"backend"`
	State   *string `json:"state"`
	Default bool    `json:"default"`
}

// LemonadeInfo is which model server setup uses, and whether it answered.
type LemonadeInfo struct {
	Mode      string  `json:"mode"`
	URL       *string `json:"url"`
	Reachable bool    `json:"reachable"`
}

// ChatModel is the chat model setup will use.
type ChatModel struct {
	ID         string   `json:"id"`
	UserSet    bool     `json:"user_set"`
	SizeGB     *float64 `json:"size_gb"`
	Downloaded *bool    `json:"downloaded"`
}

// Disk is the drive Lemonade stores models on. FreeGB is nil when unknown.
type Disk struct {
	Path   *string  `json:"path"`
	FreeGB *float64 `json:"free_gb"`
	// ReserveGB is the free space a download should leave there.
	ReserveGB float64 `json:"reserve_gb"`
	Source    *string `json:"source"`
}

// Roles a catalog model can have.
const (
	RoleChat      = "chat"
	RoleVision    = "vision"
	RoleEmbedding = "embedding"
	// The optional extras.
	RoleSpeech        = "speech"
	RoleVoice         = "voice"
	RoleImageCreation = "image_creation"
)

// Support labels, and the feature tier that withholds image creation.
const (
	SupportVerified = "verified"
	SupportUntested = "untested"
	TierCompact     = "compact"
)

// CatalogEntry is one model setup can pull or use.
type CatalogEntry struct {
	ID          string   `json:"id"`
	Name        string   `json:"name"`
	Roles       []string `json:"roles"`
	Purpose     string   `json:"purpose"`
	IfSkipped   *string  `json:"if_skipped"`
	Recipe      *string  `json:"recipe"`
	SizeGB      *float64 `json:"size_gb"`
	FullSizeGB  *float64 `json:"full_size_gb"`
	Partial     bool     `json:"partial"`
	PartialGB   float64  `json:"partial_gb"`
	Downloaded  *bool    `json:"downloaded"`
	InLemonade  bool     `json:"in_lemonade"`
	Recommended bool     `json:"recommended"`
	Planned     bool     `json:"planned"`
	Selected    bool     `json:"selected"`
	Skipped     bool     `json:"skipped"`
	ChatChoice  bool     `json:"chat_choice"`
	// GaiaModel is GAIA's own model, not one only this Lemonade has.
	GaiaModel bool `json:"gaia_model"`
	// Support is SupportVerified or SupportUntested; nil for an optional model.
	Support *string `json:"support"`
	// BackendUntested: it runs on a Lemonade engine GAIA hasn't tested.
	BackendUntested bool `json:"backend_untested"`
	// Experimental: offered, but it may crash; never setup's own pick.
	Experimental bool `json:"experimental"`
	// ReadsImages: GAIA reads images with this model itself, so no second
	// model loads.
	ReadsImages bool   `json:"reads_images"`
	FeatureTier string `json:"feature_tier"`
	// Source is where it downloads from; nil when the server doesn't say.
	Source     *string  `json:"source"`
	Fits       *bool    `json:"fits"`
	NeedGB     *float64 `json:"need_gb"`
	CapacityGB *float64 `json:"capacity_gb"`
	FitReason  *string  `json:"fit_reason"`
	// FitCode is why it doesn't fit: "memory", "npu" or "backend"; nil when it fits.
	FitCode *string `json:"fit_code"`
	// Tight: it fits, but leaves other apps less memory than GAIA keeps for them.
	Tight bool `json:"tight"`
	// SetupOffer: setup lists it as a chat choice; it runs here, or it is the
	// user's chat model already.
	SetupOffer bool `json:"setup_offer"`
	// Role is set on Plan.Models only: "chat" or "embedding".
	Role string `json:"role,omitempty"`
}

// HasRole reports whether the model does that job.
func (e CatalogEntry) HasRole(role string) bool {
	for _, r := range e.Roles {
		if r == role {
			return true
		}
	}
	return false
}

// IsDownloaded is false for a model not on disk and for an unknown answer.
func (e CatalogEntry) IsDownloaded() bool { return e.Downloaded != nil && *e.Downloaded }

// RunsOnNPU is true for an FLM (NPU) model.
func (e CatalogEntry) RunsOnNPU() bool { return e.Recipe != nil && *e.Recipe == "flm" }

// Ack is a 409 that asks the user to confirm before going on.
type Ack struct {
	Code    string   `json:"code"`
	Message string   `json:"message"`
	ModelID string   `json:"model_id"`
	NeedGB  *float64 `json:"need_gb"`
	// CapacityGB is the PC's memory for models (no_fit).
	CapacityGB *float64 `json:"capacity_gb"`
	// FreeGB, FreeUpGB, Path and Drop describe a disk shortfall (low_disk).
	FreeGB      *float64 `json:"free_gb"`
	FreeUpGB    *float64 `json:"free_up_gb"`
	Path        string   `json:"path"`
	Drop        []string `json:"drop"`
	Acknowledge string   `json:"acknowledge"`
}

// Confirmation codes.
const (
	AckNoFit   = "no_fit"
	AckLowDisk = "low_disk"
)

// Status is GET /daemon/v1/setup/status.
type Status struct {
	State  string          `json:"state"`
	Text   string          `json:"text"`
	Error  *string         `json:"error"`
	Models []ModelProgress `json:"models"`
	// Overall is nil until a run or download has reported.
	Overall   *Overall `json:"overall"`
	ChatModel *string  `json:"chat_model"`
	LogTail   []string `json:"log_tail"`
	Command   string   `json:"command"`
	// ModelFailed: a model's download failed in this run, and its row
	// already says why, so the run needs no note of its own.
	ModelFailed bool `json:"model_failed"`
	// Components is each piece besides the models, by id: ComponentActive,
	// ComponentDone or ComponentFailed. One not started yet is absent.
	Components map[string]string `json:"components"`
	// Tests are the Test step's rows, in the order they ran.
	Tests []TestRow `json:"tests"`
}

// Component run states.
const (
	ComponentActive = "active"
	ComponentDone   = "done"
	ComponentFailed = "failed"
)

// TestRow is one real test of one job.
type TestRow struct {
	// Job is a role, JobServer or JobAgent.
	Job     string   `json:"job"`
	Subject *string  `json:"subject"`
	State   string   `json:"state"`
	Error   *string  `json:"error"`
	Kind    *string  `json:"kind"`
	Seconds *float64 `json:"seconds"`
}

// Test jobs that aren't a model's role.
const (
	JobServer = "server"
	JobAgent  = "agent"
)

// Test states.
const (
	TestRunning = "running"
	TestPassed  = "passed"
	TestFailed  = "failed"
	TestSkipped = "skipped"
)

// Why a test failed.
const (
	KindMemory = "memory"
	KindStuck  = "stuck"
	KindBroken = "broken"
)

// Optional is true for a job setup can be ready without.
func (r TestRow) Optional() bool {
	return r.Job == RoleSpeech || r.Job == RoleVoice || r.Job == RoleImageCreation
}

// Run states.
const (
	RunIdle      = "idle"
	RunRunning   = "running"
	RunVerifying = "verifying"
	RunReady     = "ready"
	RunFailed    = "failed"
	RunCancelled = "cancelled"
)

// Running reports whether a setup run is still working.
func (s Status) Running() bool { return s.State == RunRunning || s.State == RunVerifying }

// Model states.
const (
	StateQueued      = "queued"
	StateDownloading = "downloading"
	StateVerifying   = "verifying"
	StateReady       = "ready"
	StateFailed      = "failed"
	StateSkipped     = "skipped"
	StateCancelled   = "cancelled"
	// StateUnchecked: downloaded and kept, but the run stopped before its
	// load check. Nothing is wrong with the file: no retry, no delete.
	StateUnchecked = "unchecked"
)

// ModelProgress is one model's download.
type ModelProgress struct {
	ID                 string   `json:"id"`
	Roles              []string `json:"roles"`
	State              string   `json:"state"`
	BytesDone          int64    `json:"bytes_done"`
	BytesTotal         int64    `json:"bytes_total"`
	SpeedBPS           int64    `json:"speed_bps"`
	ETAS               *int64   `json:"eta_s"`
	Error              *string  `json:"error"`
	ErrorKind          *string  `json:"error_kind"`
	CanRetry           bool     `json:"can_retry"`
	RetryingUntil      *int64   `json:"retrying_until"`
	DownloadedBeforeGB *float64 `json:"downloaded_before_gb"`
}

// Error kinds.
const (
	ErrNetwork  = "network"
	ErrDiskFull = "disk_full"
	ErrLemonade = "lemonade"
	ErrVerify   = "verify"
	// ErrPathTooLong is Windows' path limit; retrying can't get past it.
	ErrPathTooLong = "path_too_long"
	// A test that failed with nothing wrong with the file: retrying tests it
	// again, and never deletes or downloads it.
	ErrTestMemory = "memory"
	ErrTestStuck  = "stuck"
	ErrTestAnswer = "answer"
	ErrTestWindow = "window"
)

// IsTestKind reports whether kind is a failed test of a file that is fine.
func IsTestKind(kind *string) bool {
	if kind == nil {
		return false
	}
	switch *kind {
	case ErrTestMemory, ErrTestStuck, ErrTestAnswer, ErrTestWindow:
		return true
	}
	return false
}

// Overall is the bytes-weighted total across the models being set up.
type Overall struct {
	BytesDone  int64  `json:"bytes_done"`
	BytesTotal int64  `json:"bytes_total"`
	SpeedBPS   int64  `json:"speed_bps"`
	ETAS       *int64 `json:"eta_s"`
	Percent    *int   `json:"percent"`
	Failed     int    `json:"failed"`
}

// RunRequest is POST /daemon/v1/setup/run.
type RunRequest struct {
	SkipChatModel      bool `json:"skip_chat_model"`
	AcknowledgeLowDisk bool `json:"acknowledge_low_disk"`
	KeepTrying         bool `json:"keep_trying"`
	// ExtraModels are pulled and tested beside the plan's. Omitted when empty:
	// the backend's list refuses a JSON null.
	ExtraModels []string `json:"extra_models,omitempty"`
}

// GPU is GET /daemon/v1/gpu-memory.
type GPU struct {
	Applies      bool        `json:"applies"`
	ShowInSetup  bool        `json:"show_in_setup"`
	HiddenReason *string     `json:"hidden_reason"`
	OS           string      `json:"os"`
	TotalGB      float64     `json:"total_gb"`
	GPUGB        float64     `json:"gpu_gb"`
	CPUGB        float64     `json:"cpu_gb"`
	Setting      GPUSetting  `json:"setting"`
	ReserveGB    float64     `json:"reserve_gb"`
	Method       string      `json:"method"`
	MethodReason string      `json:"method_reason"`
	NeedsAdmin   bool        `json:"needs_admin"`
	NeedsRestart bool        `json:"needs_restart"`
	Presets      []GPUPreset `json:"presets"`
	Recommended  *float64    `json:"recommended_setting_gb"`
	Models       []GPUModel  `json:"models"`
	Pending      *GPUPending `json:"pending"`
	Revert       GPURevert   `json:"revert"`
	GuidedSteps  []string    `json:"guided_steps"`
	// GuidedValue is the one value the steps ask the user to enter, in the
	// units the place they enter it counts in (AMD Software's GB on Windows,
	// 4 KiB pages on Linux). Nil when the PC has nothing to give.
	GuidedValue *string `json:"guided_value"`
}

// GPU methods.
const (
	MethodApply       = "apply"
	MethodGuided      = "guided"
	MethodUnsupported = "unsupported"
)

// GPUSetting is the one knob the user changes.
type GPUSetting struct {
	Name      string  `json:"name"`
	CurrentGB float64 `json:"current_gb"`
	MinGB     float64 `json:"min_gb"`
	MaxGB     float64 `json:"max_gb"`
}

// GPUPreset is one safe value for the setting, and what it unlocks.
type GPUPreset struct {
	SettingGB float64  `json:"setting_gb"`
	GPUGB     float64  `json:"gpu_gb"`
	Unlocks   []string `json:"unlocks"`
}

// GPUModel is a model and the setting it needs.
type GPUModel struct {
	ID              string   `json:"id"`
	SizeGB          *float64 `json:"size_gb"`
	NeedGB          *float64 `json:"need_gb"`
	Default         bool     `json:"default"`
	FitsNow         bool     `json:"fits_now"`
	FitsAtSettingGB *float64 `json:"fits_at_setting_gb"`
}

// GPUPending is a change waiting for (or past) a restart.
type GPUPending struct {
	SettingGB         float64  `json:"setting_gb"`
	PreviousSettingGB *float64 `json:"previous_setting_gb"`
	Source            string   `json:"source"`
	State             string   `json:"state"`
}

// Pending states.
const (
	PendingRestart    = "restart_required"
	PendingTookEffect = "took_effect"
	PendingNotApplied = "not_applied"
)

// GPURevert is whether the last change can be undone.
type GPURevert struct {
	Available         bool     `json:"available"`
	PreviousSettingGB *float64 `json:"previous_setting_gb"`
}
