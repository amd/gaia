// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Command fakegaiacpp stands in for gaiacpp in pty tests: it lists the flags
// the terminal app checks for, records how it was started, and hands the
// conversation to the mock agent.
//
//	FAKEGAIACPP_MOCK   the mock agent to run for the conversation
//	FAKEGAIACPP_ARGS   file that gets one line of arguments per start
package main

import (
	"fmt"
	"os"
	"os/exec"
	"strings"
)

const help = `gaiacpp stand-in
  --stdio  --model  --ctx-size  --full-access  --computer-use
  --no-memory  --no-documents  --no-vision  --no-web  --no-skills  --max-helpers
`

func main() {
	for _, arg := range os.Args[1:] {
		switch arg {
		case "--help", "-h":
			fmt.Print(help)
			return
		case "--version":
			fmt.Println("gaiacpp 0.0.0-test")
			return
		}
	}
	if path := os.Getenv("FAKEGAIACPP_ARGS"); path != "" {
		f, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
		if err != nil {
			fmt.Fprintf(os.Stderr, "fakegaiacpp: cannot record arguments in %s: %v\n", path, err)
			os.Exit(1)
		}
		fmt.Fprintln(f, strings.Join(os.Args[1:], " "))
		f.Close()
	}
	mock := os.Getenv("FAKEGAIACPP_MOCK")
	if mock == "" {
		fmt.Fprintln(os.Stderr, "fakegaiacpp: FAKEGAIACPP_MOCK must name the mock agent to run")
		os.Exit(1)
	}
	cmd := exec.Command(mock)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
	// Started on a pseudo-console with no standard handles: hand the child the console itself.
	if os.Getenv("FAKEGAIACPP_CONSOLE") != "" {
		in, inErr := os.OpenFile("CONIN$", os.O_RDWR, 0)
		out, outErr := os.OpenFile("CONOUT$", os.O_RDWR, 0)
		if inErr != nil || outErr != nil {
			fmt.Fprintf(os.Stderr, "fakegaiacpp: no console to hand on: %v %v\n", inErr, outErr)
			os.Exit(1)
		}
		cmd.Stdin, cmd.Stdout, cmd.Stderr = in, out, out
	}
	cmd.Env = append(os.Environ(), "MOCKAGENT_CANONICAL=1")
	if err := cmd.Run(); err != nil {
		if exit, ok := err.(*exec.ExitError); ok {
			os.Exit(exit.ExitCode())
		}
		fmt.Fprintf(os.Stderr, "fakegaiacpp: could not run %s: %v\n", mock, err)
		os.Exit(1)
	}
}
