// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package lemonade

import "testing"

func TestSameModelID(t *testing.T) {
	const long = "fireworks.accounts/fireworks/models/glm-5p3-flash"
	for _, c := range []struct {
		name string
		a, b string
		want bool
	}{
		{"identical", "Gemma-4-E4B-it-GGUF", "Gemma-4-E4B-it-GGUF", true},
		{"case", "Gemma-4-E4B-it-GGUF", "gemma-4-e4b-it-gguf", true},
		{"surrounding space", "  Gemma-4-E4B-it-GGUF\n", "Gemma-4-E4B-it-GGUF", true},
		{"user prefix", "user.My-Model-GGUF", "My-Model-GGUF", true},
		{"user prefix, case and space", " user.My-Model-GGUF ", "my-model-gguf", true},
		{"user prefix on both", "user.My-Model-GGUF", "user.my-model-gguf", true},
		{"different local models", "Gemma-4-E4B-it-GGUF", "gemma4-it-e4b-FLM", false},
		{"fireworks long name", "fireworks.glm-5p3-flash", long, true},
		{"fireworks long name, case and space", "fireworks.GLM-5p3-Flash ", long, true},
		{"cloud case", "amd.DeepSeek-V4.1-Flash", "amd.deepseek-v4.1-flash", true},
		{"same name, other provider", "amd.glm-5p3-flash", "fireworks.glm-5p3-flash", false},
		{"cloud name against a local one", "fireworks.glm-5p3-flash", "glm-5p3-flash", false},
		{"a local path is not shortened", "user.org/My-Model-GGUF", "My-Model-GGUF", false},
		{"hybrid", "hybrid", " Hybrid", true},
		{"both unset", "", "", false},
		{"one unset", "", "Gemma-4-E4B-it-GGUF", false},
	} {
		if got := SameModelID(c.a, c.b); got != c.want {
			t.Errorf("%s: SameModelID(%q, %q) = %v, want %v", c.name, c.a, c.b, got, c.want)
		}
		if got := SameModelID(c.b, c.a); got != c.want {
			t.Errorf("%s: SameModelID(%q, %q) = %v, want %v", c.name, c.b, c.a, got, c.want)
		}
	}
}

// sameID in modelsetup and the preflight download check rely on these.
func TestSameLocalID(t *testing.T) {
	for _, c := range []struct {
		a, b string
		want bool
	}{
		{"Gemma-4-E4B-it-GGUF", "gemma-4-e4b-it-gguf", true},
		{"user.My-Model-GGUF", "My-Model-GGUF", true},
		{"user.My-Model-GGUF", "user.my-model-gguf", true},
		{" My-Model-GGUF", "My-Model-GGUF", false},
		{"fireworks.glm-5p3-flash", "fireworks.accounts/fireworks/models/glm-5p3-flash", false},
		{"", "", false},
		{"", "My-Model-GGUF", false},
	} {
		if got := SameLocalID(c.a, c.b); got != c.want {
			t.Errorf("SameLocalID(%q, %q) = %v, want %v", c.a, c.b, got, c.want)
		}
	}
}
