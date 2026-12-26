// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package components

import (
	"strings"

	"github.com/amd/gaia/tui/internal/textutil"
)

// TrustQuestion asks, once per project, whether the agent may use the
// project's own instructions and work in it without asking.
func TrustQuestion(project string, width int) string {
	inner := max(width-4, 16)
	wrap := func(s string) string { return WrapText(s, inner) }
	lines := []string{
		confirmationTitleStyle.Render(wrap("Trust this project? It has its own instructions for AI agents.")),
		confirmationHintStyle.Render(wrap(textutil.SanitizeTerminal(project))),
		"",
		confirmationBodyStyle.Render(wrap("Yes: GAIA can use its instructions and skills, and does routine work here without asking. Anything risky still asks.")),
		confirmationBodyStyle.Render(wrap("No: GAIA doesn't load them, and asks before changing files.")),
		"",
		WrapText(ConfirmationModel{}.renderChoices([]confirmChoice{
			{ConfirmationApproved, "y", "yes"}, {ConfirmationDenied, "n", "no"}, {ConfirmationTimedOut, "esc", "not now"},
		}), inner),
	}
	return "\n " + strings.ReplaceAll(strings.Join(lines, "\n"), "\n", "\n ")
}
