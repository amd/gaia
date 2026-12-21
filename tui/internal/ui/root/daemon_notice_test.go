// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
package root

import "testing"

// A deferred daemon restart reaches the first chat frame through the shared
// notice box, not through a captured model copy (#6002).
func TestDaemonNoticeReachesTheLaunchNotice(t *testing.T) {
	m := FlagshipModel{}
	_ = m.preflightTransport()
	if m.daemonNotice == nil {
		t.Fatal("the transport must create the shared notice box")
	}
	note := "GAIA's background service is out of date (it runs GAIA 0.25.1, and 0.25.2 is installed). " +
		"It keeps running because 1 Agent UI chat(s) are still answering."
	m.daemonNotice.add(note)

	got := m.drainDaemonNotice()
	if got.launchNotice != note {
		t.Errorf("launchNotice = %q, want the daemon note", got.launchNotice)
	}
	// Drained once: a later copy neither repeats nor duplicates it.
	if again := got.drainDaemonNotice(); again.launchNotice != note {
		t.Errorf("second drain = %q, want the note unchanged", again.launchNotice)
	}
}

func TestDaemonNoticeJoinsAnExistingLaunchNotice(t *testing.T) {
	m := FlagshipModel{launchNotice: "first"}
	m.daemonNotice = &noticeBox{}
	m.daemonNotice.add("second")

	got := m.drainDaemonNotice()
	if got.launchNotice != "first\nsecond" {
		t.Errorf("launchNotice = %q, want both joined", got.launchNotice)
	}
}
