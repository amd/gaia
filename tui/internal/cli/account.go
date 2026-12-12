// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package cli

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strconv"
	"strings"

	"github.com/spf13/cobra"
	"golang.org/x/term"

	"github.com/amd/gaia/tui/internal/accounts"
	"github.com/amd/gaia/tui/internal/gaiainit"
)

// accountFlag is --account: the account (name or id) this launch runs for.
var accountFlag string

func init() {
	rootCmd.PersistentFlags().StringVar(&accountFlag, "account", "",
		"the GAIA account (name or id) to run for; default: the account opened last. "+
			"With several accounts and no --account, the terminal UI asks which")
}

// chooseAccount pins this process, and the agent it starts, to one account
// (#10108). The interactive UI asks which when the PC has several and none was
// named, and asks for a locked account's PIN or passphrase.
func chooseAccount(cmd *cobra.Command, in io.Reader, out io.Writer, interactive bool) error {
	doc, err := accounts.Load(accounts.MachineHome())
	if err != nil {
		return err
	}
	if doc == nil {
		if accountFlag != "" {
			return errors.New("--account: this PC has no GAIA accounts yet; open the GAIA app once to make the first one")
		}
		return nil
	}
	key := accountFlag
	if key == "" && strings.TrimSpace(os.Getenv(accounts.Env)) == "" && interactive && len(doc.Listed()) > 1 {
		picked, err := pickAccount(doc, in, out)
		if err != nil {
			return err
		}
		key = picked.ID
	}
	acct, _, err := accounts.Pin(key)
	if err != nil {
		return fmt.Errorf("--account: %w", err)
	}
	if interactive && acct.HasLock() {
		return unlockAccount(acct)
	}
	return nil
}

// pickAccount lists the accounts by name, the one opened last as the default.
func pickAccount(doc *accounts.Doc, in io.Reader, out io.Writer) (accounts.Account, error) {
	listed := doc.Listed()
	def := 0
	fmt.Fprintln(out, "Which GAIA?")
	for i, a := range listed {
		mark := " "
		if a.ID == doc.LastAccountID {
			mark, def = "*", i
		}
		lock := ""
		if a.HasLock() {
			lock = " (locked)"
		}
		fmt.Fprintf(out, " %s %d. %s%s\n", mark, i+1, a.Name, lock)
	}
	fmt.Fprintf(out, "Number [%d]: ", def+1)
	line, err := bufio.NewReader(in).ReadString('\n')
	if err != nil && !errors.Is(err, io.EOF) {
		return accounts.Account{}, fmt.Errorf("could not read the choice: %w", err)
	}
	line = strings.TrimSpace(line)
	if line == "" {
		return listed[def], nil
	}
	n, err := strconv.Atoi(line)
	if err != nil || n < 1 || n > len(listed) {
		return accounts.Account{}, fmt.Errorf("%q is not one of 1-%d; start again and pick a number", line, len(listed))
	}
	return listed[n-1], nil
}

// unlockAccount asks for the account's PIN or passphrase through `gaia account
// unlock`, which checks it the way the app does.
func unlockAccount(acct accounts.Account) error {
	bin, err := gaiainit.Binary()
	if err != nil {
		return err
	}
	c := exec.Command(bin, "account", "unlock", acct.ID)
	c.Stdin, c.Stdout, c.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := c.Run(); err != nil {
		return fmt.Errorf("%s stays locked: %w", acct.Name, err)
	}
	return nil
}

// isInteractive is true when the terminal UI itself is starting on a terminal.
func isInteractive(cmd *cobra.Command) bool {
	return cmd == rootCmd && term.IsTerminal(int(os.Stdin.Fd()))
}
