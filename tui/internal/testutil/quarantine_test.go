// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package testutil

import (
	"strings"
	"testing"
	"time"
)

func TestQuarantineProblem(t *testing.T) {
	now := time.Date(2026, 12, 8, 15, 30, 0, 0, time.UTC)
	cases := []struct {
		issue int
		since string
		want  string
	}{
		{10178, "2026-12-08", ""},
		{10178, "2026-11-24", ""},
		{10178, "2026-11-23", "15 days ago"},
		{0, "2026-12-08", "issue number"},
		{-1, "2026-12-08", "issue number"},
		{10178, "", "not a YYYY-MM-DD"},
		{10178, "12/08/2026", "not a YYYY-MM-DD"},
		{10178, "2026-12-09", "future"},
	}
	for _, c := range cases {
		got := quarantineProblem(c.issue, c.since, now)
		if c.want == "" && got != "" || c.want != "" && !strings.Contains(got, c.want) {
			t.Errorf("quarantineProblem(%d, %q) = %q, want %q", c.issue, c.since, got, c.want)
		}
	}
}

func TestQuarantineLetsAValidTestRun(t *testing.T) {
	Quarantine(t, 10178, time.Now().Format("2006-01-02"))
}
