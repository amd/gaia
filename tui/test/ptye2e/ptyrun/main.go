// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build windows

// ptyrun gives a command a real Windows pseudo-console, optionally types into
// it, and prints what its screen showed. It stands in for the terminal an
// agent can type into, for tests of what a program does when it finds itself
// in one: `ptyrun <text to type, or ""> <command line>`.
package main

import (
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/amd/gaia/tui/test/ptye2e"
)

func main() {
	if len(os.Args) < 3 {
		fmt.Fprintln(os.Stderr, `usage: ptyrun <text to type, or ""> <command line>`)
		os.Exit(2)
	}
	typed, command := os.Args[1], strings.Join(os.Args[2:], " ")
	term, err := ptye2e.Start(command, os.Environ(), 200, 30)
	if err != nil {
		fmt.Fprintln(os.Stderr, "ptyrun:", err)
		os.Exit(1)
	}
	defer term.Close()
	// What the command says first: a refusal, or the question it asks.
	_, _ = term.WaitFor(90*time.Second, "Nothing changed", "keep it on:")
	if typed != "" {
		_ = term.Type(typed)
		_ = term.Enter()
		time.Sleep(3 * time.Second)
	}
	time.Sleep(time.Second)
	fmt.Println(strings.TrimSpace(term.Screen.Text()))
}
