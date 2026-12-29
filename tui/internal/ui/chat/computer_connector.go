// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"encoding/json"
	"fmt"
	"strings"
)

// Only GAIA's own MCP server has this contract. Do not print arbitrary query
// strings, typed values or window titles in the one-line activity feed.
func computerVerb(tool string) string {
	verb, ok := strings.CutPrefix(tool, "mcp_gaia-computer_")
	if ok {
		switch verb {
		case "pc_find", "pc_get", "pc_set", "pc_act", "pc_wait", "pc_save", "pc_restore", "pc_look", "pc_batch", "request_app_access":
			return verb
		}
	}
	return ""
}

func computerApp(id string) string {
	switch strings.TrimPrefix(strings.ToLower(strings.TrimSpace(id)), "app:") {
	case "chrome", "managedchrome", "managed chrome":
		return "Chrome"
	case "settings", "systemsettings":
		return "Settings"
	case "notepad":
		return "Notepad"
	case "paint", "mspaint", "microsoft paint", "microsoftpaint":
		return "Paint"
	case "character map", "charmap":
		return "Character Map"
	case "calculator":
		return "Calculator"
	case "time", "clock":
		return "Clock"
	case "outlook":
		return "Outlook"
	case "slack":
		return "Slack"
	case "claude":
		return "Claude"
	case "libreoffice impress", "simpress":
		return "LibreOffice Impress"
	case "libreoffice calc", "scalc":
		return "LibreOffice Calc"
	case "libreoffice writer", "swriter":
		return "LibreOffice Writer"
	case "libreoffice draw", "sdraw":
		return "LibreOffice Draw"
	case "libreoffice base", "sbase":
		return "LibreOffice Base"
	case "libreoffice math", "smath":
		return "LibreOffice Math"
	case "blender":
		return "Blender"
	}
	return ""
}

func computerLabel(verb string, args json.RawMessage) string {
	obj := decodeObject(args)
	address := stringOf(obj["address"])
	kind, _, _ := strings.Cut(address, ":")
	if verb == "pc_find" {
		kind = stringOf(obj["kind"])
	}
	target := map[string]string{"app": "an app", "setting": "a setting", "window": "a window", "display": "a display", "control": "a control", "device": "a device"}[kind]
	if target == "" {
		target = "the desktop"
	}
	if kind == "app" {
		id := address
		if verb == "pc_find" {
			id = stringOf(obj["query"])
		}
		if name := computerApp(id); name != "" {
			target = name
		}
	}
	if kind == "setting" {
		id := strings.TrimPrefix(address, "setting:")
		if verb == "pc_find" {
			id = strings.ToLower(strings.TrimSpace(stringOf(obj["query"])))
		}
		switch id {
		case "dark_mode", "dark mode":
			target = "dark mode"
		case "volume":
			target = "volume"
		}
	}
	switch verb {
	case "pc_find":
		return "Find " + target
	case "pc_get":
		return "Check " + target
	case "pc_set":
		return "Change " + target
	case "pc_act":
		action := map[string]string{"launch": "Open", "quit": "Quit", "press": "Press", "toggle": "Toggle", "pause": "Pause"}[stringOf(obj["action"])]
		if action == "" {
			return "Interact with " + target
		}
		return action + " " + target
	case "pc_wait":
		return "Wait for a desktop change"
	case "pc_save":
		return "Save desktop state"
	case "pc_restore":
		return "Restore desktop state"
	case "pc_look":
		return "Inspect the screen"
	case "pc_batch":
		return "Run desktop steps"
	case "request_app_access":
		if name := computerApp(stringOf(obj["app"])); name != "" {
			return "Request access to " + name
		}
		return "Request app access"
	}
	return ""
}

// The native relay wraps the JSON receipt in content. Never treat the
// presence of a delivered message alone as proof a change took effect.
func computerOutcome(verb string, raw json.RawMessage) (bool, string) {
	var envelope struct{ Content string }
	var result struct {
		Confirmed bool
		Met       *bool
		Results   []struct {
			Do             string
			Met, Confirmed *bool
			Error          string
		}
		Total, Completed, Of *int
		StoppedAt            *int `json:"stopped_at"`
		Error                string
		Status               string
	}
	failure := "Desktop action failed"
	if !toolResultSucceeded(raw) {
		return false, failure
	}
	if json.Unmarshal(raw, &envelope) == nil && envelope.Content != "" {
		raw = json.RawMessage(envelope.Content)
	}
	if json.Unmarshal(raw, &result) != nil || !toolResultSucceeded(raw) || result.Error != "" || result.Status == "error" {
		return false, failure
	}
	switch verb {
	case "pc_wait":
		if result.Met == nil || !*result.Met {
			return false, "Condition not met"
		}
		return true, "Condition met"
	case "pc_act", "pc_set", "pc_restore":
		if !result.Confirmed {
			return false, "Change not confirmed"
		}
		return true, "Confirmed"
	case "pc_batch":
		if result.Of == nil || result.Completed == nil || *result.Of < 1 || *result.Completed < 0 || *result.Completed > *result.Of {
			return false, "Steps not confirmed"
		}
		if result.StoppedAt != nil && (*result.StoppedAt != *result.Completed+1 || *result.StoppedAt > *result.Of) {
			return false, "Steps not confirmed"
		}
		if *result.Completed < *result.Of {
			if *result.Of == 1 && len(result.Results) == 1 {
				step := result.Results[0]
				if step.Do == "wait" && step.Met != nil && !*step.Met {
					return false, "Condition not met"
				}
			}
			return false, fmt.Sprintf("Stopped on step %d of %d", *result.Completed+1, *result.Of)
		}
		// Older servers counted timed-out waits as completed steps.
		if result.Results != nil && len(result.Results) != *result.Of {
			return false, "Steps not confirmed"
		}
		for _, step := range result.Results {
			if step.Error != "" || (step.Met != nil && !*step.Met) || (step.Confirmed != nil && !*step.Confirmed) {
				return false, "Some steps could not be verified"
			}
		}
		if *result.Of == 1 {
			return true, "Completed 1 step"
		}
		return true, fmt.Sprintf("Completed %d steps", *result.Of)
	case "pc_find":
		if result.Total != nil {
			switch *result.Total {
			case 0:
				return true, "No matches"
			case 1:
				return true, "1 match"
			}
			if *result.Total > 1 {
				return true, fmt.Sprintf("%d matches", *result.Total)
			}
		}
	}
	return true, ""
}
