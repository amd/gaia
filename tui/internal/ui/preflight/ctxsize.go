package preflight

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"strings"

	"github.com/amd/gaia/tui/internal/accounts"
	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/lemonade"
)

// The context window this machine's profile pins.
//
// Modern Lemonade takes no window at launch: it has no `--ctx-size` flag and
// reads no environment variable for it (#3320), so a start command cannot carry
// one. GAIA sends the window with every `/load` instead. The value here is used
// for the AI model row only, which reports the window the server really loaded
// and says so when it falls short of this target (see markCtxShortfall).
//
// The value is DERIVED, never hardcoded. GAIA pins one context window per device
// profile (lemonade_client.GPU_CTX_SIZE / NPU_CTX_SIZE) and `gaia init` records
// which profile this machine runs in ~/.gaia/config.json as `default_device`.
// Reading that file is how the TUI stays consistent with the Python without
// depending on the `gaia` CLI being on PATH.

// Context windows per device profile. These MUST equal
// gaia.llm.lemonade_client.GPU_CTX_SIZE / NPU_CTX_SIZE: collapsing them to one
// number would cap GPU doc-Q&A at 32K and re-open the #1030 context overflow.
// An NPU model GAIA recommends with a larger min_ctx_size starts from that, as
// lemonade_client.npu_default_ctx does.
const (
	gpuCtxSize = 65536 // GPU/CPU — Gemma-4-E4B-it-GGUF (llama.cpp)
	npuCtxSize = 32768 // NPU — FastFlowLM's default, for builds without memory figures
)

// Env overrides for where the config lives, mirroring gaia.config exactly
// (GAIA_CONFIG_FILE wins over GAIA_CONFIG_DIR, which wins over ~/.gaia).
const (
	configFileEnv = "GAIA_CONFIG_FILE"
	configDirEnv  = "GAIA_CONFIG_DIR"
)

// profileCtxSize resolves the context window for this machine's device profile.
//
// It mirrors lemonade_client.profile_ctx_size, including its fallback: anything
// that is not "npu" — an absent config, an unreadable one, an unknown device —
// resolves to the GPU window, which is also GaiaConfig's own default. Guessing
// NPU instead would hand a GPU machine a window half what its model can use.
func profileCtxSize(p hostProbe) int {
	cfg := readDeviceConfig(p)
	for _, r := range lemonade.RecommendedFor("local") {
		if r.Device == "npu" && r.Matches(cfg.DefaultModel) && r.MinCtxSize > npuCtxSize {
			return int(r.MinCtxSize)
		}
	}
	if strings.EqualFold(strings.TrimSpace(cfg.DefaultDevice), "npu") {
		return npuCtxSize
	}
	return gpuCtxSize
}

type deviceConfig struct {
	DefaultDevice string `json:"default_device"`
	DefaultModel  string `json:"default_model"`
}

// readDeviceConfig returns `default_device` and `default_model` from
// ~/.gaia/config.json, empty when there is no readable answer. A missing file is
// the normal state on a machine that has never run `gaia init`, so it is not an
// error — the caller falls back the same way GaiaConfig does.
func readDeviceConfig(p hostProbe) deviceConfig {
	var cfg deviceConfig
	path := configPath(p)
	if path == "" {
		return cfg
	}
	raw, ok, err := readSharedConfig(p, path)
	if err != nil || !ok {
		return cfg
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return deviceConfig{}
	}
	return cfg
}

func configPath(p hostProbe) string {
	if p.getenv != nil {
		return lemonade.ConfigPathFrom(p.getenv, p.homeDir)
	}
	if p.lookupEnv != nil {
		return lemonade.ConfigPathFromLookup(p.lookupEnv, p.homeDir)
	}
	return ""
}

// readSharedConfig reads config.json at path through the probe's locked reader.
// ok is false when the file does not exist, the normal state before `gaia init`;
// any other failure is an error naming the file.
func readSharedConfig(p hostProbe, path string) (raw []byte, ok bool, err error) {
	read := p.readConfig
	if read == nil {
		read = p.readFile
	}
	raw, err = read(path)
	if errors.Is(err, fs.ErrNotExist) {
		raw, err = nil, nil
	}
	if err != nil {
		return nil, false, fmt.Errorf("cannot read %s: %w", path, err)
	}
	// With accounts, the account's own keys (model, modes) live beside the PC's.
	merged, err := accounts.MergedConfig(path, raw, read)
	if err != nil {
		return nil, false, err
	}
	if len(merged) == 0 {
		return nil, false, nil
	}
	return merged, true, nil
}

// osReadFile is the real file reader for hostProbe.
func osReadFile(path string) ([]byte, error) { return os.ReadFile(path) }

// profileCtxTarget is the window this machine's profile pins, for callers that
// have no probe of their own.
func profileCtxTarget() int { return profileCtxSize(realHostProbe()) }

// ctxTarget is the window the chat model is loaded with on purpose: the
// profile's, capped while the saved features turn the full model server off.
// Unreadable features leave the profile's; the launch reports those itself.
func ctxTarget(p hostProbe) int {
	profile := profileCtxSize(p)
	setup, _, _, err := readHarnessSetup(p)
	if err != nil {
		return profile
	}
	return catalog.ContextTarget(setup, profile)
}
