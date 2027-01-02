// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"regexp"
	"strconv"
	"strings"

	"github.com/amd/gaia/tui/internal/textutil"
)

// Capacity is what this machine can hold, read from Lemonade's /system-info so
// the answer matches the server that will load the model. Mirrors
// gaia.llm.model_fit.capacity_from_system_info.
type Capacity struct {
	MemoryGB     float64
	MemorySource string
	// DiskFreeGB is negative when Lemonade did not report its model store.
	DiskFreeGB float64
	// NPUMemoryGB is the system RAM an FLM model loads into: the RAM the OS
	// sees, so installed RAM less an APU's GPU carve-out. 0 when Lemonade
	// reports no available NPU.
	NPUMemoryGB float64
	// InstalledRAMGB is the PC's RAM, an APU's carve-out included; 0 when
	// Lemonade did not report it. Mirrors MachineCapacity.installed_ram_gb.
	InstalledRAMGB float64
	// engines holds the recipes Lemonade reports a usable backend for on this
	// PC, as gaia.llm.lemonade_client._engine_unavailable_for judges them.
	engines map[string]bool
	// hiddenEngines are installable engines whose models stay hidden until installation.
	hiddenEngines map[string]bool
}

// usableBackendStates mirrors gaia.llm.model_server_info._USABLE_STATES.
var usableBackendStates = map[string]bool{"installed": true, "installable": true, "update_required": true, "update_available": true}

// RunsEngine reports whether Lemonade says a backend of recipe is usable here.
// A recipe it reports no backends for is not proven to run.
func (c Capacity) RunsEngine(recipe string) bool { return c.engines[strings.ToLower(recipe)] }

// engineAvailability also identifies recipes Lemonade 2026.52 hides until
// GAIA installs a backend. Catalog checks the server version as well.
func engineAvailability(info systemInfo) (map[string]bool, map[string]bool) {
	usable, hidden := map[string]bool{}, map[string]bool{}
	for name, recipe := range info.Recipes {
		engine := strings.ToLower(name)
		needsInstall := preinstalledEngines[engine]
		for _, b := range recipe.Backends {
			if b.State == "unsupported" {
				continue
			}
			if usableBackendStates[b.State] {
				usable[engine] = true
			}
			if b.State != "installable" || (b.Tier != "experimental" && b.Tier != "guest") {
				needsInstall = false
			}
		}
		if usable[engine] && needsInstall {
			hidden[engine] = true
		}
	}
	for _, r := range info.UnavailableRecipes {
		delete(usable, strings.ToLower(r))
		delete(hidden, strings.ToLower(r))
	}
	return usable, hidden
}

// sharedRAMSources are the MemorySource values whose pool is the PC's own RAM,
// as gaia.llm.model_fit.SHARED_RAM_SOURCES.
var sharedRAMSources = map[string]bool{"AMD iGPU": true, "Apple GPU": true, "System RAM": true}

// AppReserveGB is the RAM kept for the OS and other apps when a model loads,
// as gaia.llm.model_fit.app_reserve_gb: 0 on a discrete GPU or unknown RAM.
func (c Capacity) AppReserveGB() float64 {
	if !sharedRAMSources[c.MemorySource] || c.InstalledRAMGB <= 0 {
		return 0
	}
	return math.Max(fitRule.AppReserveMinGB, fitRule.AppReserveFraction*c.InstalledRAMGB)
}

// DecimalMemoryGB converts Lemonade's GiB to the unit the setup plan uses.
func (c Capacity) DecimalMemoryGB() float64 {
	return c.MemoryGB * 1.073741824
}

// WithAppHeadroom is c less AppReserveGB, as gaia.llm.model_fit.with_app_headroom.
func (c Capacity) WithAppHeadroom() Capacity {
	kept := c.AppReserveGB()
	if kept == 0 {
		return c
	}
	c.MemoryGB = math.Min(c.MemoryGB, math.Max(0, c.InstalledRAMGB-kept))
	c.MemorySource += fmt.Sprintf(", %s GB kept for other apps", formatGB(kept))
	c.InstalledRAMGB = 0 // already applied
	return c
}

type gpuInfo struct {
	// Available is a pointer because an entry with no flag counts as available,
	// the way gaia.llm.lemonade_manager reads it.
	Available  *bool   `json:"available"`
	Integrated bool    `json:"integrated"`
	Name       string  `json:"name"`
	VRAMGB     float64 `json:"vram_gb"`
	VirtualGB  float64 `json:"virtual_mem_gb"`
}

func (g gpuInfo) available() bool { return g.Available == nil || *g.Available }

// gpuList accepts both an array and a single object, as Lemonade versions differ.
type gpuList []gpuInfo

func (g *gpuList) UnmarshalJSON(b []byte) error {
	var many []gpuInfo
	if err := json.Unmarshal(b, &many); err == nil {
		*g = many
		return nil
	}
	var one gpuInfo
	if err := json.Unmarshal(b, &one); err != nil {
		return err
	}
	*g = gpuList{one}
	return nil
}

type systemInfo struct {
	OSVersion      string `json:"OS Version"`
	PhysicalMemory string `json:"Physical Memory"`
	Devices        struct {
		AMD     gpuList `json:"amd_gpu"`
		AMDIGPU gpuList `json:"amd_igpu"`
		AMDDGPU gpuList `json:"amd_dgpu"`
		NVIDIA  gpuList `json:"nvidia_gpu"`
		Metal   gpuList `json:"metal"`
		NPU     *struct {
			Available bool `json:"available"`
		} `json:"amd_npu"`
	} `json:"devices"`
	Storage *struct {
		FreeBytes *float64 `json:"free_bytes"`
	} `json:"model_storage"`
	Recipes map[string]struct {
		Backends map[string]struct {
			State string `json:"state"`
			Tier  string `json:"tier"`
		} `json:"backends"`
	} `json:"recipes"`
	UnavailableRecipes []string `json:"unavailable_recipes"`
}

var physicalGB = regexp.MustCompile(`([\d.]+)\s*GB`)

// physicalMemoryGB is Lemonade's "Physical Memory" in GB, or 0 when absent.
func physicalMemoryGB(raw string) float64 {
	if m := physicalGB.FindStringSubmatch(raw); m != nil {
		if gb, err := strconv.ParseFloat(m[1], 64); err == nil && gb > 0 {
			return gb
		}
	}
	return 0
}

// windowsSharedGB is the system RAM Windows lets an integrated GPU use beyond
// its carve-out: half of the RAM Windows sees. Lemonade's "Physical Memory" is
// installed RAM, which still counts the carve-out. Mirrors
// gaia.llm.model_fit._windows_shared_gb.
func windowsSharedGB(physicalGB, carveOutGB float64) float64 {
	return math.Max(0, physicalGB-carveOutGB) * fitRule.WindowsIGPUSharedRAMFraction
}

// formatGB mirrors gaia.llm.model_fit.format_gb: under 1 GB keeps a decimal so
// 0.5 never reads as 0. Keep it apart from textutil.FormatGB, or the TUI and
// Python print different "will not fit" text.
func formatGB(gb float64) string {
	if gb > 0 && gb < 1 {
		return strconv.FormatFloat(gb, 'f', 1, 64)
	}
	return strconv.FormatFloat(gb, 'f', 0, 64)
}

type gpuEntry struct {
	vendor     string
	integrated bool
	gpuInfo
}

// capacityFrom mirrors gaia.llm.model_fit.capacity_from_system_info, including
// its refusal to judge a PC whose GPU is reported without its memory.
func capacityFrom(info systemInfo) (Capacity, error) {
	c, err := gpuCapacityFrom(info)
	c.NPUMemoryGB = npuMemoryGB(info)
	c.InstalledRAMGB = installedRAMGB(info)
	c.engines, c.hiddenEngines = engineAvailability(info)
	return c, err
}

// installedRAMGB mirrors gaia.llm.model_fit._installed_ram_gb: Physical Memory,
// plus an APU's carve-out on Linux, whose MemTotal leaves it out.
func installedRAMGB(info systemInfo) float64 {
	physical := physicalMemoryGB(info.PhysicalMemory)
	if physical <= 0 {
		return 0
	}
	if physicalCountsCarveOut(info) {
		return physical
	}
	for _, src := range []struct {
		list       gpuList
		integrated bool
	}{{info.Devices.AMD, false}, {info.Devices.AMDIGPU, true}, {info.Devices.AMDDGPU, false}} {
		for _, g := range src.list {
			if g.available() && (src.integrated || g.Integrated) && g.VRAMGB > 0 {
				return physical + g.VRAMGB
			}
		}
	}
	return physical
}

// physicalCountsCarveOut mirrors gaia.llm.model_fit._physical_counts_carve_out:
// only a Windows Lemonade reports installed RAM; Linux's MemTotal is already
// without the carve-out. A report naming no OS counts as Windows.
func physicalCountsCarveOut(info systemInfo) bool {
	os := strings.ToLower(strings.TrimSpace(info.OSVersion))
	return os == "" || strings.HasPrefix(os, "windows")
}

// npuMemoryGB mirrors gaia.llm.model_fit._npu_memory_gb.
func npuMemoryGB(info systemInfo) float64 {
	physical := physicalMemoryGB(info.PhysicalMemory)
	if info.Devices.NPU == nil || !info.Devices.NPU.Available || physical <= 0 {
		return 0
	}
	if !physicalCountsCarveOut(info) {
		return physical
	}
	carveOut := 0.0
	for _, src := range []struct {
		integrated bool
		list       gpuList
	}{{false, info.Devices.AMD}, {true, info.Devices.AMDIGPU}, {false, info.Devices.AMDDGPU}} {
		for _, g := range src.list {
			if g.available() && (src.integrated || g.Integrated) {
				if carveOut = g.VRAMGB; carveOut <= 0 {
					carveOut = adapterMemoryGB(g.Name)
				}
				return math.Max(0, physical-carveOut)
			}
		}
	}
	return physical
}

// NPU is c as an FLM model sees it: the NPU's system RAM as the memory pool.
// ok is false on a PC with no NPU. Mirrors gaia.llm.model_fit.npu_capacity.
func (c Capacity) NPU() (npu Capacity, ok bool) {
	if c.NPUMemoryGB <= 0 {
		return c, false
	}
	c.MemoryGB, c.MemorySource = c.NPUMemoryGB, "NPU, system RAM"
	return c, true
}

func gpuCapacityFrom(info systemInfo) (Capacity, error) {
	c := Capacity{DiskFreeGB: -1}
	if info.Storage != nil && info.Storage.FreeBytes != nil {
		c.DiskFreeGB = *info.Storage.FreeBytes / 1e9
	}
	d := info.Devices
	physical := physicalMemoryGB(info.PhysicalMemory)
	var gpus []gpuEntry
	for _, src := range []struct {
		vendor     string
		integrated bool
		list       gpuList
	}{{"AMD", false, d.AMD}, {"AMD", true, d.AMDIGPU}, {"AMD", false, d.AMDDGPU}, {"NVIDIA", false, d.NVIDIA}, {"Apple", false, d.Metal}} {
		for _, g := range src.list {
			if g.available() {
				gpus = append(gpus, gpuEntry{src.vendor, src.integrated || g.Integrated, g})
			}
		}
	}
	// llama.cpp loads on the discrete GPUs, and on an integrated one only when there are none.
	var discrete []gpuEntry
	for _, g := range gpus {
		if !g.integrated {
			discrete = append(discrete, g)
		}
	}
	if len(discrete) > 0 {
		gpus = discrete
	}
	for _, g := range gpus {
		if g.vendor != "AMD" || !g.integrated {
			continue
		}
		if g.VRAMGB > 0 {
			c.MemoryGB, c.MemorySource = g.VRAMGB+g.VirtualGB, "AMD iGPU"
			return c, nil
		}
		if carveOut := adapterMemoryGB(g.Name); carveOut > 0 {
			if physical <= 0 {
				return c, fmt.Errorf("Lemonade reports an AMD integrated GPU (%s) but not this PC's 'Physical Memory', and the GPU's BIOS carve-out alone is not the memory it loads into, so GAIA cannot tell which models fit. Update Lemonade and retry, or choose the model yourself with `gaia config set default_model <model>`", g.Name)
			}
			c.MemoryGB, c.MemorySource = carveOut+windowsSharedGB(physical, carveOut), "AMD iGPU"
			return c, nil
		}
	}
	for _, g := range gpus {
		if g.VRAMGB > 0 {
			c.MemoryGB, c.MemorySource = g.VRAMGB, g.vendor+" GPU"
			return c, nil
		}
	}
	if len(gpus) > 0 {
		var names []string
		for _, g := range gpus {
			if g.Name != "" {
				names = append(names, g.Name)
			} else {
				names = append(names, g.vendor)
			}
		}
		return c, fmt.Errorf("Lemonade reports a GPU (%s) but not its memory, so GAIA cannot tell which models fit. Update Lemonade and retry", strings.Join(names, ", "))
	}
	if physical > 0 {
		c.MemoryGB, c.MemorySource = physical, "System RAM"
		return c, nil
	}
	return c, fmt.Errorf("Lemonade reported neither GPU memory nor system memory, so GAIA cannot tell which models fit this PC. Update Lemonade and retry")
}

// Capacity asks Lemonade what this machine can hold.
func (c *Client) Capacity(ctx context.Context) (Capacity, error) {
	var info systemInfo
	if err := c.request(ctx, "GET", "/system-info", nil, &info); err != nil {
		return Capacity{}, err
	}
	return capacityFrom(info)
}

// versionAtLeast compares Lemonade versions by the leading digits of each part,
// as gaia.llm.model_fit.version_tuple does ("2026.39.0~12.abc" reads 2026.39.0).
func versionAtLeast(have, want string) bool {
	parse := func(v string) []int {
		var out []int
		for _, part := range strings.SplitN(strings.TrimPrefix(strings.TrimSpace(v), "v"), ".", 3) {
			n, digits := 0, 0
			for _, r := range part {
				if r < '0' || r > '9' {
					break
				}
				n, digits = n*10+int(r-'0'), digits+1
			}
			if digits == 0 {
				break
			}
			out = append(out, n)
		}
		return out
	}
	h, w := parse(have), parse(want)
	if len(h) == 0 {
		return false
	}
	for i := 0; i < len(w); i++ {
		hv := 0
		if i < len(h) {
			hv = h[i]
		}
		if hv != w[i] {
			return hv > w[i]
		}
	}
	return true
}

// RequiredMemoryGB is the memory a model of sizeGB weights needs to run.
// kvCacheGB is its KV cache at its floor window when larger than the shared
// margin allows for (0 otherwise).
func RequiredMemoryGB(sizeGB, kvCacheGB float64) float64 {
	return sizeGB*fitRule.MemoryOverheadFactor + fitRule.MemoryOverheadGB + kvCacheGB
}

// RuntimeExtraGB is what an engine holds beyond RequiredMemoryGB's charge:
// Loom sizes its own cache and pool, so its download size undercounts it.
func RuntimeExtraGB(recipe string, sizeGB float64) float64 {
	if strings.EqualFold(recipe, "loom") {
		return sizeGB * fitRule.LoomRuntimeFraction
	}
	return 0
}

// LowDiskNote says how little a download of sizeGB would leave on the model
// drive, or "" when it leaves the reserve, or a size is unknown.
func (c Capacity) LowDiskNote(sizeGB float64) string {
	left := c.DiskFreeGB - sizeGB
	if sizeGB <= 0 || c.DiskFreeGB < 0 || left >= fitRule.DiskReserveGB {
		return ""
	}
	return fmt.Sprintf("Downloading it leaves only %s free on the model drive. Free %s to keep %.0f GB spare.",
		textutil.FormatGB(left), textutil.FormatGB(fitRule.DiskReserveGB-left), fitRule.DiskReserveGB)
}

// Fit reports whether a local model of sizeGB fits, and if not why — in the
// same words as gaia.llm.model_fit.check_fit.
func (c Capacity) Fit(sizeGB, kvCacheGB float64) (bool, string) {
	if need := RequiredMemoryGB(sizeGB, kvCacheGB); need > c.MemoryGB {
		return false, fmt.Sprintf("needs ~%.0f GB of memory; this PC has %s GB (%s)", need, formatGB(c.MemoryGB), c.MemorySource)
	}
	if c.DiskFreeGB >= 0 && sizeGB > c.DiskFreeGB {
		return false, fmt.Sprintf("needs %.0f GB of disk; %.0f GB free", sizeGB, c.DiskFreeGB)
	}
	return true, ""
}
