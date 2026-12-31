// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"strings"
	"testing"
)

func TestSkillAddErrorsReadAsTheDaemonWroteThem(t *testing.T) {
	for _, c := range []struct {
		status     int
		body, want string
	}{
		{400, `{"detail":"Refusing 'http://x': only https links are accepted"}`, "only https links"},
		{422, `{"detail":{"status":"not_a_skill","message":"notes.txt isn't a skill."}}`, "notes.txt isn't a skill."},
		{404, `{"detail":"Not Found"}`, "older than this app"},
		{500, ``, "HTTP 500"},
	} {
		if got := skillAddError(c.status, []byte(c.body)).Error(); !strings.Contains(got, c.want) {
			t.Errorf("%d %s: got %q, want %q", c.status, c.body, got, c.want)
		}
	}
}
