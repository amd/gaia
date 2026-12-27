// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"encoding/json"
	"fmt"
)

// ChatRetentionKey is the config.json key the Agent UI and `gaia config` share.
const ChatRetentionKey = "chat_retention_days"

// MaxChatRetentionDays is the longest retention /retention accepts.
const MaxChatRetentionDays = 3650

// ReadChatRetentionDays returns how many days chats are kept; 0 keeps them
// all. A missing file or key is 0; a value that is not a whole number of days
// is an error naming the file.
func ReadChatRetentionDays() (int, error) {
	return readChatRetentionDays(realHostProbe())
}

func readChatRetentionDays(p hostProbe) (int, error) {
	path := configPath(p)
	if path == "" {
		return 0, nil
	}
	raw, ok, err := readSharedConfig(p, path)
	if err != nil || !ok {
		return 0, err
	}
	var cfg struct {
		Days *json.RawMessage `json:"chat_retention_days"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return 0, fmt.Errorf("%s cannot be read (%v) — fix the file by hand or delete it", path, err)
	}
	if cfg.Days == nil || string(*cfg.Days) == "null" {
		return 0, nil
	}
	var days int
	if err := json.Unmarshal(*cfg.Days, &days); err != nil || days < 0 {
		return 0, fmt.Errorf("%s: %s must be a whole number of days, 0 to keep every chat, got %s",
			path, ChatRetentionKey, string(*cfg.Days))
	}
	return days, nil
}

// WriteChatRetentionDays saves days; 0 keeps every chat. Other keys are kept.
func WriteChatRetentionDays(days int) (string, error) {
	if days < 0 || days > MaxChatRetentionDays {
		return "", fmt.Errorf("%s must be from 0 to %d, got %d", ChatRetentionKey, MaxChatRetentionDays, days)
	}
	return writeConfigKeys(map[string]any{ChatRetentionKey: days})
}
