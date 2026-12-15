// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	tea "github.com/charmbracelet/bubbletea"
)

const guideCommand = "/guide"

// guideURL is the terminal app's user guide.
const guideURL = "https://amd-gaia.ai/docs/guides/tui"

// openGuide puts the guide's address in the chat and opens it in the default
// browser. Over SSH a browser would open on the far machine, so the address is
// all it gives.
func (m ChatModel) openGuide() (tea.Model, tea.Cmd) {
	if remoteSession() {
		return m.statusNote("User guide: " + guideURL + " — open it in a browser on your own PC."), nil
	}
	return m.statusNote("User guide: " + guideURL + " — opening it in your browser."), openURL(guideURL)
}
