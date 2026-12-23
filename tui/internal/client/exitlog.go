// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"time"

	"github.com/amd/gaia/tui/internal/control"
)

// ExitLogName is the file a dead agent process's last output is kept in.
const ExitLogName = "agent-exit.log"

// exitLogMax is the size past which the log starts over, keeping one old copy.
const exitLogMax = 1 << 20

// saveExitLog appends what a dead agent process last logged to ExitLogName,
// beside the TUI's own log, and returns the file's path.
func saveExitLog(program string, code int, output string) (path string, err error) {
	dir, err := control.LogDir()
	if err != nil {
		return "", err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	path = filepath.Join(dir, ExitLogName)
	info, err := os.Stat(path)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return "", err
	}
	if err == nil && info.Size() > exitLogMax {
		if err := os.Rename(path, path+".1"); err != nil {
			return "", err
		}
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600) // #nosec G304 -- path derived from the home dir or GAIA_TUI_HOME
	if err != nil {
		return "", err
	}
	_, err = fmt.Fprintf(f, "=== %s %s exited with code %d ===\n%s\n\n",
		time.Now().Format("2006-01-02 15:04:05"), program, code, output)
	return path, errors.Join(err, f.Close())
}
