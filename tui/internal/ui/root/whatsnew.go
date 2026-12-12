// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/gaiahome"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/update"
	"github.com/amd/gaia/tui/internal/whatsnew"
)

// checkWhatsNew is whatsnew.Check for this build. A var so tests need no home folder.
var checkWhatsNew = func() (whatsnew.Note, bool, error) {
	return whatsnew.Check(gaiahome.Dir(), update.Current)
}

// noteWhatsNew puts the "Updated to vX.Y.Z" note in the transcript on the
// first start after an update. It is a status line: it never takes the
// keyboard, and /clear removes it.
func noteWhatsNew(c chat.ChatModel) chat.ChatModel {
	note, due, err := checkWhatsNew()
	if err != nil {
		control.Logf("whats-new: cannot tell whether this start follows an update, so no note: %v", err)
		return c
	}
	if !due {
		return c
	}
	if note.ListErr != nil {
		control.Logf("whats-new: showing the update without its list: %v", note.ListErr)
	}
	return c.WithNotice(note.Text())
}
