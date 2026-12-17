// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package gaiainit

import (
	"reflect"
	"testing"
)

func TestParseStatusReadsTheGPUDriver(t *testing.T) {
	cases := []struct {
		name        string
		json        string
		wantDriver  bool
		wantProblem bool
	}{
		{"older gaia without the field", `{"ready": true, "models": []}`, false, false},
		{"null", `{"ready": true, "models": [], "gpu_driver": null}`, false, false},
		{"no problem (Linux)", `{"ready": true, "models": [], "gpu_driver": {"gpu": null, "summary": "ok", "problem": null, "vulkan_coopmat": null, "gaia_server": true, "coopmat_off": false, "workaround_in_effect": false}}`, true, false},
		{"flagged", `{"ready": true, "models": [], "gpu_driver": {"gpu": {"name": "AMD Radeon(TM) 8060S Graphics", "driver_version": "32.0.12078.30", "driver_source": "registry", "driver_readable": true, "os": "windows"}, "summary": "s", "problem": {"id": "coopmat", "symptom": "crash", "known_good_driver": "32.0.31041.1004", "coopmat_workaround": true, "download_url": "https://www.amd.com/en/support/download/drivers.html"}, "vulkan_coopmat": null, "gaia_server": true, "coopmat_off": false, "workaround_in_effect": false}}`, true, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			s, err := parseStatus(tc.json)
			if err != nil {
				t.Fatal(err)
			}
			if (s.GPUDriver != nil) != tc.wantDriver {
				t.Fatalf("gpu_driver = %+v, want present=%v", s.GPUDriver, tc.wantDriver)
			}
			if s.GPUDriver == nil {
				return
			}
			if (s.GPUDriver.Problem != nil) != tc.wantProblem {
				t.Fatalf("problem = %+v, want present=%v", s.GPUDriver.Problem, tc.wantProblem)
			}
			if tc.wantProblem {
				d := s.GPUDriver
				if d.GPU.Name != "AMD Radeon(TM) 8060S Graphics" || d.GPU.DriverVersion != "32.0.12078.30" ||
					d.Problem.KnownGoodDriver != "32.0.31041.1004" || !d.Problem.CoopmatWorkaround || !d.GAIAServer {
					t.Errorf("parsed %+v / %+v / %+v", d, d.GPU, d.Problem)
				}
			}
		})
	}
}

func TestSafeGPUModeArgsRestartTheServerWithCoopmatOff(t *testing.T) {
	want := []string{"init", "--server-only", "--yes", "--vulkan-coopmat", "auto"}
	if got := SafeGPUModeArgs(); !reflect.DeepEqual(got, want) {
		t.Errorf("args = %v, want %v", got, want)
	}
}
