// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"fmt"
	"strconv"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/filelock"
	"github.com/amd/gaia/tui/internal/sessionstore"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// `/retention` reads and sets chat_retention_days, the key the Agent UI and
// `gaia config` share, and deletes the transcripts it no longer keeps.
const retentionCommand = "/retention"

const retentionUsage = "Use /retention to see the setting, /retention <days> (1 to %d) to delete older chats, or /retention off to keep everything."

// retentionDeps is where transcripts live and how an open one is told apart.
// A variable so tests use a temp dir and a fake lock check.
var retentionDeps = struct {
	dir  func() (string, error)
	held sessionstore.Held
	now  func() time.Time
}{sessionstore.Dir, filelock.Held, time.Now}

// pruneHistory deletes what days no longer keeps from the TUI's history dir.
func pruneHistory(days int) (int, error) {
	dir, err := retentionDeps.dir()
	if err != nil {
		return 0, fmt.Errorf("cannot find the chat history folder: %w", err)
	}
	return sessionstore.Prune(dir, days, retentionDeps.now(), retentionDeps.held)
}

func isRetentionCommand(query string) bool {
	trimmed := strings.TrimSpace(query)
	return trimmed == retentionCommand || strings.HasPrefix(trimmed, retentionCommand+" ")
}

func retentionSetting(days int) string {
	if days == 0 {
		return "Chats are kept until you delete them."
	}
	return fmt.Sprintf("Chats and transcripts older than %s are deleted.", dayCount(days))
}

func dayCount(days int) string {
	if days == 1 {
		return "1 day"
	}
	return fmt.Sprintf("%d days", days)
}

func chatCount(n int) string {
	if n == 1 {
		return "1 old chat"
	}
	return fmt.Sprintf("%d old chats", n)
}

// PruneOldChats deletes the transcripts in dir the saved setting no longer
// keeps, sparing any session held reports open. It returns what to tell the user;
// empty when there is nothing to say.
func PruneOldChats(dir string, held sessionstore.Held) string {
	days, err := preflight.ReadChatRetentionDays()
	if err != nil {
		return fmt.Sprintf("GAIA couldn't read your chat retention setting, so no old chats were deleted: %v. Type /retention to set it again.", err)
	}
	if days == 0 {
		return ""
	}
	removed, err := sessionstore.Prune(dir, days, retentionDeps.now(), held)
	if err != nil {
		return fmt.Sprintf("Some chats older than %s could not be deleted: %v", dayCount(days), err)
	}
	if removed == 0 {
		return ""
	}
	return fmt.Sprintf("Deleted %s (older than %s, as /retention is set).", chatCount(removed), dayCount(days))
}

// runRetentionCommand answers /retention with arg, the text after the command.
func (m ChatModel) runRetentionCommand(arg string) (tea.Model, tea.Cmd) {
	fail := func(text string) (tea.Model, tea.Cmd) {
		m.appendFeaturesError(text)
		m.updateViewport()
		return m, nil
	}
	arg = strings.ToLower(arg)
	if arg == "" {
		days, err := preflight.ReadChatRetentionDays()
		if err != nil {
			return fail(fmt.Sprintf("Your chat retention setting cannot be read: %v. Type /retention off or /retention <days> to set it again.", err))
		}
		m.AppendStatus(retentionSetting(days) + " " + fmt.Sprintf(retentionUsage, preflight.MaxChatRetentionDays))
		return m, nil
	}

	days := 0
	if arg != "off" {
		n, err := strconv.Atoi(arg)
		if err != nil || n < 1 || n > preflight.MaxChatRetentionDays {
			return fail(fmt.Sprintf("%q is not a /retention choice. "+retentionUsage, arg, preflight.MaxChatRetentionDays))
		}
		days = n
	}
	if _, err := preflight.WriteChatRetentionDays(days); err != nil {
		return fail(fmt.Sprintf("Could not save chat retention: %v", err))
	}
	said := "Saved. " + retentionSetting(days)
	if days == 0 {
		m.AppendStatus(said)
		return m, nil
	}
	removed, err := pruneHistory(days)
	if err != nil {
		m.AppendStatus(said)
		return fail(fmt.Sprintf("Some chats older than %s could not be deleted: %v", dayCount(days), err))
	}
	if removed == 0 {
		m.AppendStatus(said + " None are that old yet.")
		return m, nil
	}
	m.AppendStatus(fmt.Sprintf("%s Deleted %s now.", said, chatCount(removed)))
	return m, nil
}
