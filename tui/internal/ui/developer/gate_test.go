// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package developer

import (
	"encoding/json"
	"os"
	"testing"
)

// The cases tests/unit/test_developer_mode.py runs through the Python gate.
func TestOnlyDeepSeekOnFireworksIsADeveloperModel(t *testing.T) {
	raw, err := os.ReadFile("testdata/developer_models.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Model     string `json:"model"`
		Developer bool   `json:"developer"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	if len(cases) < 10 {
		t.Fatalf("only %d shared cases; the file was cut", len(cases))
	}
	for _, c := range cases {
		if got := IsDeveloperModel(c.Model); got != c.Developer {
			t.Errorf("IsDeveloperModel(%q) = %v, want %v", c.Model, got, c.Developer)
		}
	}
	if !IsDeveloperModel(RecommendedModel) {
		t.Errorf("the recommended model %q fails its own gate", RecommendedModel)
	}
}
