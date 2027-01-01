// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package cli

import (
	"strings"
	"testing"
)

func TestChatSessionFlagRefusals(t *testing.T) {
	for _, tc := range []struct {
		argv []string
		want string
	}{
		{[]string{"--agent=gaia", "--session=", "--query=hi"}, "empty id"},
		{[]string{"--agent=gaia", "--session=feed0001"}, "goes with --query"},
		{[]string{"--subprocess=x", "--session=feed0001", "--query=hi"}, "--session is not supported with --subprocess"},
	} {
		reset := func() {
			agentID, subprocess, query, chatSession = "", "", "", ""
			for _, name := range []string{"agent", "subprocess", "query", "session"} {
				chatCmd.Flags().Lookup(name).Changed = false
			}
		}
		reset()
		t.Cleanup(reset)
		if err := chatCmd.Flags().Parse(tc.argv); err != nil {
			t.Fatal(err)
		}
		err := chatCmd.RunE(chatCmd, nil)
		if err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%v: err = %v, want %q", tc.argv, err, tc.want)
		}
	}
}
