// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//go:build windows

package ptye2e

import (
	"fmt"
	"os"
	"strings"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

// Terminal is a program running on a Windows pseudo-console.
type Terminal struct {
	Screen  *Screen
	console windows.Handle
	in      *os.File
	out     *os.File
	process windows.Handle
	done    chan struct{}
	closed  bool
}

// Start runs command (one command line) on a cols x rows pseudo-console with env.
func Start(command string, env []string, cols, rows int) (*Terminal, error) {
	var inRead, inWrite, outRead, outWrite windows.Handle
	if err := windows.CreatePipe(&inRead, &inWrite, nil, 0); err != nil {
		return nil, fmt.Errorf("input pipe: %w", err)
	}
	if err := windows.CreatePipe(&outRead, &outWrite, nil, 0); err != nil {
		return nil, fmt.Errorf("output pipe: %w", err)
	}
	var console windows.Handle
	size := windows.Coord{X: int16(cols), Y: int16(rows)}
	if err := windows.CreatePseudoConsole(size, inRead, outWrite, 0, &console); err != nil {
		return nil, fmt.Errorf("CreatePseudoConsole: %w", err)
	}
	// The pseudo-console holds its own copies.
	windows.CloseHandle(inRead)
	windows.CloseHandle(outWrite)

	attrs, err := windows.NewProcThreadAttributeList(1)
	if err != nil {
		return nil, fmt.Errorf("attribute list: %w", err)
	}
	defer attrs.Delete()
	// The attribute's value is the handle itself, not a pointer to it.
	if err := attrs.Update(windows.PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, *(*unsafe.Pointer)(unsafe.Pointer(&console)), unsafe.Sizeof(console)); err != nil {
		return nil, fmt.Errorf("pseudo-console attribute: %w", err)
	}
	startup := windows.StartupInfoEx{ProcThreadAttributeList: attrs.List()}
	startup.Cb = uint32(unsafe.Sizeof(startup))
	// With no handles named, a child of a process whose own output is a pipe
	// (go test) writes to that pipe instead of the pseudo-console.
	startup.Flags |= windows.STARTF_USESTDHANDLES
	commandLine, err := windows.UTF16PtrFromString(command)
	if err != nil {
		return nil, err
	}
	block, err := environmentBlock(env)
	if err != nil {
		return nil, err
	}
	var info windows.ProcessInformation
	flags := uint32(windows.EXTENDED_STARTUPINFO_PRESENT | windows.CREATE_UNICODE_ENVIRONMENT)
	if err := windows.CreateProcess(nil, commandLine, nil, nil, false, flags, block, nil, &startup.StartupInfo, &info); err != nil {
		windows.ClosePseudoConsole(console)
		return nil, fmt.Errorf("CreateProcess %s: %w", command, err)
	}
	windows.CloseHandle(info.Thread)

	t := &Terminal{
		Screen:  NewScreen(cols, rows),
		console: console,
		in:      os.NewFile(uintptr(inWrite), "pty-in"),
		out:     os.NewFile(uintptr(outRead), "pty-out"),
		process: info.Process,
		done:    make(chan struct{}),
	}
	go func() {
		defer close(t.done)
		buf := make([]byte, 8192)
		for {
			n, err := t.out.Read(buf)
			if n > 0 {
				t.Screen.Write(buf[:n])
			}
			if err != nil {
				return
			}
		}
	}()
	return t, nil
}

func environmentBlock(env []string) (*uint16, error) {
	var block []uint16
	for _, kv := range env {
		units, err := windows.UTF16FromString(kv)
		if err != nil {
			return nil, fmt.Errorf("environment entry %q: %w", kv, err)
		}
		block = append(block, units...)
	}
	block = append(block, 0)
	return &block[0], nil
}

// Type sends text as keystrokes, one at a time, the way a keyboard does.
func (t *Terminal) Type(text string) error {
	for _, r := range text {
		if _, err := t.in.WriteString(string(r)); err != nil {
			return err
		}
		time.Sleep(40 * time.Millisecond)
	}
	return nil
}

// Up and Down press an arrow key: one write, so the program reads one key and not an escape.
func (t *Terminal) Up() error   { return t.key("\x1b[A") }
func (t *Terminal) Down() error { return t.key("\x1b[B") }

func (t *Terminal) key(sequence string) error {
	_, err := t.in.WriteString(sequence)
	time.Sleep(150 * time.Millisecond)
	return err
}

// Enter presses the enter key.
func (t *Terminal) Enter() error { return t.Type("\r") }

// Esc presses the escape key and gives the program time to tell it from a sequence.
func (t *Terminal) Esc() error {
	err := t.Type("\x1b")
	time.Sleep(150 * time.Millisecond)
	return err
}

// WaitFor blocks until the screen shows any of texts, and returns the one seen.
func (t *Terminal) WaitFor(timeout time.Duration, texts ...string) (string, error) {
	deadline := time.Now().Add(timeout)
	for {
		screen := t.Screen.Text()
		for _, text := range texts {
			if strings.Contains(screen, text) {
				return text, nil
			}
		}
		if time.Now().After(deadline) {
			return "", fmt.Errorf("none of %q appeared in %s; the screen shows:\n%s", texts, timeout, screen)
		}
		select {
		case <-t.done:
			return "", fmt.Errorf("the program ended before %q appeared; the screen shows:\n%s", texts, t.Screen.Text())
		case <-time.After(50 * time.Millisecond):
		}
	}
}

// Close ends the program and the pseudo-console.
func (t *Terminal) Close() {
	if t.closed {
		return
	}
	t.closed = true
	windows.TerminateProcess(t.process, 1)
	windows.WaitForSingleObject(t.process, 5000)
	windows.CloseHandle(t.process)
	windows.ClosePseudoConsole(t.console)
	t.in.Close()
	select {
	case <-t.done:
	case <-time.After(2 * time.Second):
	}
	t.out.Close()
}
