// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"strings"
	"testing"
)

func TestChatRetentionDefaultsToKeepingEverything(t *testing.T) {
	for _, body := range []string{"", `{}`, `{"chat_retention_days": null}`, `{"chat_retention_days": 0}`} {
		useConfig(t, body)
		if days, err := ReadChatRetentionDays(); err != nil || days != 0 {
			t.Errorf("%q: got %d, %v", body, days, err)
		}
	}
}

func TestChatRetentionWritesTheKeyAndKeepsTheRest(t *testing.T) {
	path := useConfig(t, `{"default_model": "Gemma-4-E4B-it-GGUF"}`)
	if _, err := WriteChatRetentionDays(30); err != nil {
		t.Fatal(err)
	}
	doc := readDoc(t, path)
	if doc["chat_retention_days"] != float64(30) || doc["default_model"] != "Gemma-4-E4B-it-GGUF" {
		t.Fatalf("got %v", doc)
	}
	if days, err := ReadChatRetentionDays(); err != nil || days != 30 {
		t.Fatalf("read back %d, %v", days, err)
	}
}

func TestChatRetentionRefusesWhatIsNotAWholeNumberOfDays(t *testing.T) {
	for _, bad := range []string{`-1`, `1.5`, `"30"`, `true`} {
		useConfig(t, `{"chat_retention_days": `+bad+`}`)
		days, err := ReadChatRetentionDays()
		if err == nil || !strings.Contains(err.Error(), "chat_retention_days") || days != 0 {
			t.Errorf("%s: got %d, %v", bad, days, err)
		}
	}
	path := useConfig(t, `{"keep": 1}`)
	for _, bad := range []int{-1, MaxChatRetentionDays + 1} {
		if _, err := WriteChatRetentionDays(bad); err == nil {
			t.Errorf("%d was saved", bad)
		}
	}
	if doc := readDoc(t, path); len(doc) != 1 {
		t.Fatalf("a refused write changed config.json: %v", doc)
	}
}
