// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package components

import (
	"strings"

	"github.com/amd/gaia/tui/internal/textutil"
)

// ToolServersNote says what else a yes allows where the project has its own
// mcp_servers.json.
const ToolServersNote = "It can also start this project's own tool servers."

// TrustQuestion asks, once per project, whether the agent may use what the
// project brings and work in it without asking.
func TrustQuestion(project string, instructions, toolServers bool, width int) string {
	inner := max(width-4, 16)
	wrap := func(s string) string { return WrapText(s, inner) }
	brings := "instructions for agents"
	yes := "Yes: GAIA can use its instructions and skills, and does routine work here without asking. "
	if !instructions {
		brings = "tool servers"
	}
	if toolServers {
		yes += ToolServersNote + " "
	}
	yes += "Anything risky still asks."
	lines := []string{
		confirmationTitleStyle.Render(wrap("Trust this project? It has its own " + brings + ".")),
		confirmationHintStyle.Render(wrap(textutil.SanitizeTerminal(project))),
		"",
		confirmationBodyStyle.Render(wrap(yes)),
		confirmationBodyStyle.Render(wrap("No: GAIA uses none of that, and asks before changing files.")),
		"",
		WrapText(ConfirmationModel{}.renderChoices([]confirmChoice{
			{ConfirmationApproved, "y", "yes"}, {ConfirmationDenied, "n", "no"}, {ConfirmationTimedOut, "esc", "not now"},
		}), inner),
	}
	return "\n " + strings.ReplaceAll(strings.Join(lines, "\n"), "\n", "\n ")
}
