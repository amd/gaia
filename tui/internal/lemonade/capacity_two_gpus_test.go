// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import "testing"

// An iGPU beside a discrete card: llama.cpp loads on the card, so the card is sized (#10116).
func TestTwoGPUsAreSizedForTheDiscreteCard(t *testing.T) {
	const igpu = `{"available":true,"integrated":true,"name":"AMD Radeon 8060S Graphics","vram_gb":0.5,"virtual_mem_gb":62.5}`
	const dgpu = `{"available":true,"integrated":false,"name":"AMD Radeon RX 7900 XTX","vram_gb":24.0}`
	for _, tc := range []struct {
		name, devices, source string
		want                  float64
	}{
		{"igpu first", `{"amd_gpu":[` + igpu + `,` + dgpu + `]}`, "AMD GPU", 24},
		{"dgpu first", `{"amd_gpu":[` + dgpu + `,` + igpu + `]}`, "AMD GPU", 24},
		{"separate keys", `{"amd_igpu":[` + igpu + `],"amd_dgpu":[` + dgpu + `]}`, "AMD GPU", 24},
		{"igpu alone", `{"amd_gpu":[` + igpu + `]}`, "AMD iGPU", 63},
		{"card unavailable", `{"amd_gpu":[` + igpu + `,{"available":false,"integrated":false,"vram_gb":24.0}]}`, "AMD iGPU", 63},
	} {
		c := capacityOf(t, `{"Physical Memory":"64 GB","OS Version":"Ubuntu 24.04","devices":`+tc.devices+`}`)
		if c.MemorySource != tc.source || c.MemoryGB != tc.want {
			t.Errorf("%s: %v GB on %q, want %v GB on %q", tc.name, c.MemoryGB, c.MemorySource, tc.want, tc.source)
		}
	}
}
