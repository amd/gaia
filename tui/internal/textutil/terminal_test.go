// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package textutil

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// The vectors are shared with the Python console's sanitizer so the two never
// disagree about what reaches a terminal.
func TestSanitizeTerminalSharedVectors(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "tests", "fixtures", "terminal_text_vectors.json"))
	if err != nil {
		t.Fatalf("read shared vectors: %v", err)
	}
	var doc struct {
		Vectors [][3]string `json:"vectors"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("parse shared vectors: %v", err)
	}
	if len(doc.Vectors) < 10 {
		t.Fatalf("only %d vectors loaded", len(doc.Vectors))
	}
	for _, v := range doc.Vectors {
		if got := SanitizeTerminal(v[1]); got != v[2] {
			t.Errorf("%s: SanitizeTerminal(%q) = %q, want %q", v[0], v[1], got, v[2])
		}
	}
}

func TestSanitizeTerminalInvalidUTF8CannotSmuggleC1(t *testing.T) {
	// A bare 0x9b byte is CSI to an 8-bit terminal; it must not survive.
	got := SanitizeTerminal("a\x9b31mb\xc2")
	for i := 0; i < len(got); i++ {
		if got[i] == 0x9b {
			t.Fatalf("raw 0x9b byte survived: %q", got)
		}
	}
}

func TestSanitizeTerminalNeverLeavesAControl(t *testing.T) {
	// Every pair of interesting runes, so no ordering lets a control through.
	pieces := []string{"\x1b", "[", "]", "P", "\\", "\x07", "\x9b", "\x9c", "\x9d", "2J", "x", "\n", "\r", "\u202e"}
	for _, a := range pieces {
		for _, b := range pieces {
			for _, c := range pieces {
				in := a + b + c
				out := SanitizeTerminal(in)
				for _, r := range out {
					if r == '\n' || r == '\t' {
						continue
					}
					if r < 0x20 || (r >= 0x7f && r <= 0x9f) || (r >= 0x202a && r <= 0x202e) {
						t.Fatalf("SanitizeTerminal(%q) = %q keeps control %U", in, out, r)
					}
				}
			}
		}
	}
}

func TestSanitizeTerminalLongUnterminatedInputIsLinear(t *testing.T) {
	for _, unit := range []string{"\x1b]", "\u009d", "\x1bP", "\u009dab"} {
		in := strings.Repeat(unit, 200000)
		start := time.Now()
		got := SanitizeTerminal(in)
		if elapsed := time.Since(start); elapsed > 2*time.Second {
			t.Fatalf("%q x200000 took %v", unit, elapsed)
		}
		if strings.ContainsRune(got, 0x1b) || strings.ContainsRune(got, 0x9d) {
			t.Fatalf("%q: control survived", unit)
		}
	}
}
