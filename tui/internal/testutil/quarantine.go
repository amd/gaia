// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package testutil holds helpers shared by the TUI's tests.
package testutil

import (
	"fmt"
	"testing"
	"time"
)

// QuarantineMaxDays is how long a quarantine lasts before the test fails it.
const QuarantineMaxDays = 14

// Quarantine marks a known flaky test tracked by a GitHub issue:
//
//	testutil.Quarantine(t, 10178, "2026-12-08")
//
// The test still runs and still fails as usual; a failure names its issue. The
// call fails the test when the issue is missing or the quarantine, dated by
// since (YYYY-MM-DD), is older than QuarantineMaxDays days. See "Flaky tests"
// in docs/reference/dev.mdx.
func Quarantine(t testing.TB, issue int, since string) {
	t.Helper()
	if problem := quarantineProblem(issue, since, time.Now()); problem != "" {
		t.Fatalf("quarantine: %s", problem)
	}
	t.Cleanup(func() {
		if t.Failed() {
			t.Logf("known flaky test, quarantined since %s: issue #%d", since, issue)
		}
	})
}

func quarantineProblem(issue int, since string, now time.Time) string {
	if issue <= 0 {
		return "needs the GitHub issue number tracking the flake"
	}
	started, err := time.Parse("2006-01-02", since)
	if err != nil {
		return fmt.Sprintf("since %q is not a YYYY-MM-DD date", since)
	}
	today := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, time.UTC)
	age := int(today.Sub(started).Hours() / 24)
	if age < 0 {
		return fmt.Sprintf("since %s is in the future", since)
	}
	if age > QuarantineMaxDays {
		return fmt.Sprintf("quarantined %d days ago (limit %d); fix the test or re-date it on issue #%d",
			age, QuarantineMaxDays, issue)
	}
	return ""
}
