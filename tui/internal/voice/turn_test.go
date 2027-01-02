// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package voice

import "testing"

func TestUntagged(t *testing.T) {
	for _, tc := range [][2]string{
		{"<spoken>Four invoices.</spoken>\n\n| a | b |", "Four invoices.\n\n| a | b |"},
		{"Let me check. <spoken>Four.</spoken> Table.", "Let me check.\n\nFour.\n\nTable."},
		{"Checking. <spoken>Four inv", "Checking.\n\nFour inv"},
		{"<spoken>Four.</spo", "Four."},
		{"Checking. <spo", "Checking."},
		{"The `<spoken>` tag wraps it.", "The `<spoken>` tag wraps it."},
		{"Use ``a ` <spoken>`` here.", "Use ``a ` <spoken>`` here."},
		{"```\n<spoken>x</spoken>\n```", "```\n<spoken>x</spoken>\n```"},
		{"~~~xml\n<spoken>", "~~~xml\n<spoken>"},
		{"Streaming `<spoken>", "Streaming `<spoken>"},
		{"A stray ` then <spoken>Hi.</spoken>", "A stray ` then\n\nHi."},
		{"  Nothing to do, x < y.  ", "  Nothing to do, x < y.  "},
	} {
		if got := Untagged(tc[0]); got != tc[1] {
			t.Errorf("Untagged(%q) = %q, want %q", tc[0], got, tc[1])
		}
	}
}

func TestDisplayPartsWithANoteBeforeTheBlock(t *testing.T) {
	for _, tc := range [][2]string{
		{"Let me check. <spoken>Four.</spoken> Table.", "Let me check.\n\nFour.\n\nTable."},
		{"Checking. <spoken>Four inv", "Checking.\n\nFour inv"},
		{"Checking. <spoken>Four.</spo", "Checking.\n\nFour."},
		{"Checking. <spo", "Checking."},
		{"The `<spoken>` tag wraps it.", "The `<spoken>` tag wraps it."},
		{"Struck with <s", "Struck with <s"},
	} {
		if lead, detail := DisplayParts(tc[0]); lead != "" || detail != tc[1] {
			t.Errorf("DisplayParts(%q) = (%q, %q), want body %q", tc[0], lead, detail, tc[1])
		}
	}
}
