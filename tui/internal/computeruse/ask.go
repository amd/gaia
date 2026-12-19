// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"errors"
	"fmt"
	"os"
	"strings"

	xterm "golang.org/x/term"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/lemonade"
)

// Asking a person for a level. `/computer-use` in chat and the optional step
// in first-run setup both go through here, so there is one set of rules for
// who may raise the level: explain first, take a typed ConfirmWord second, and
// refuse both while a program could be the one typing.

// ConfirmWord is what a person types to turn computer use on.
const ConfirmWord = "confirm"

// Seams, so tests decide who is at the keyboard.
var (
	// KeysCanBeInjected reports whether a program can type into this GAIA.
	KeysCanBeInjected = control.Serving
	// AtATerminal reports whether the keyboard is a real terminal.
	AtATerminal = func() bool { return xterm.IsTerminal(int(os.Stdin.Fd())) }
)

// LevelText is one level: its name, one line on what it allows, and that line inside a sentence.
type LevelText struct{ Name, What, Lets string }

// Text describes each level.
var Text = map[Level]LevelText{
	Off: {Name: "Off", What: "No saved access. Chats ask for app access unless you use All access."},
	System: {Name: "System settings", What: "Settings, windows, devices and media, and opening or closing apps.",
		Lets: "settings, windows, devices and media, and opening or closing apps."},
	Apps: {Name: "Apps too", What: "Also the buttons and fields inside apps you allow, one app at a time.",
		Lets: "everything in System settings, plus the buttons and fields inside apps you allow, one app at a time."},
}

// HowLines is the longer explanation, one point a line.
var HowLines = []string{
	"Only you can turn this on. GAIA can't turn it on or raise it for itself.",
	"GAIA still asks before anything that can't be undone, such as sending, paying, deleting or installing.",
	"In chat, Always allow covers one app until the chat ends. All access skips app prompts. " +
		"It never controls password managers, banking apps or sign-in prompts.",
	"GAIA logs changes. Undo is available for reversible changes in this session.",
}

// Why names what stands in the way of computer use on this PC.
type Why int

const (
	Available Why = iota
	WhyUnsupported
	WhyLocked
	WhyAgent
	WhyModel
)

// Unavailable is why computer use cannot be turned on for chatModel with the
// agent that answers (native is gaiacpp), as a sentence, or Available and "".
func Unavailable(chatModel string, native bool) (Why, string) {
	switch {
	case !Supported():
		return WhyUnsupported, "Computer use works on Windows only for now."
	case Locked():
		return WhyLocked, "Locked off on this PC by " + LockEnv + "."
	case !native:
		return WhyAgent, fmt.Sprintf("Computer use needs the %s agent.", catalog.HarnessLabel(catalog.NativeAgentBinary))
	case TooSmall(chatModel):
		if chatModel == "" {
			return WhyModel, "The chat model is too small for computer use."
		}
		return WhyModel, lemonade.LocalLabel(chatModel) + " is too small for computer use."
	}
	return Available, ""
}

// NotByAPerson is why this GAIA cannot take a person's yes, or "".
func NotByAPerson() string {
	if KeysCanBeInjected() {
		return "Only a person at the keyboard can turn computer use on, and this GAIA was started with its " +
			"control API (--control or --dev), which lets a program type here. Start GAIA without it to turn " +
			"computer use on or raise it."
	}
	if !AtATerminal() {
		return "Only a person at the keyboard can turn computer use on, and this GAIA is not reading from a terminal."
	}
	// A terminal the agent types into is a terminal too: ask who started this GAIA.
	return StartedInsideGAIA()
}

// RaiseRefusal is why a higher level cannot be asked for or saved here, or "".
// unavailable is what the caller found in the way ("" for nothing). A program
// typing here is told so first, whatever else would also refuse it.
func RaiseRefusal(unavailable string) string {
	if why := NotByAPerson(); why != "" {
		return why + " Nothing was changed."
	}
	if unavailable != "" {
		return unavailable + " Nothing was changed."
	}
	if Simulated() {
		return SaveError(ErrSimulated) + " Nothing was changed."
	}
	return ""
}

// Explain is what a person reads before confirming level: what it lets agent do.
func Explain(level Level, agent string) []string {
	text := Text[level]
	return []string{
		"[!] " + text.Name + " would let " + agent + " change this PC for you: " + text.Lets,
		"It asks before irreversible actions. Undo applies to reversible changes in this session.",
	}
}

// SwitchError is a level that was saved while chat's switch could not be.
type SwitchError struct{ Err error }

func (e *SwitchError) Error() string { return e.Err.Error() }
func (e *SwitchError) Unwrap() error { return e.Err }

// TurnOn saves level and has chat ask the agent for the tools. Callers run it
// only on a typed ConfirmWord, after RaiseRefusal said "".
func TurnOn(store Store, level Level, setSwitch func(bool) error) error {
	if level.rank() <= Off.rank() {
		return fmt.Errorf("%q is not a level to turn on", string(level))
	}
	if why := NotByAPerson(); why != "" {
		return errors.New(why)
	}
	if err := store.Save(level); err != nil {
		return err
	}
	if err := setSwitch(true); err != nil {
		return &SwitchError{Err: err}
	}
	return nil
}

// TurnOff saves off, then clears chat's switch. The level goes first: a
// running agent's tools read it on every call, so off holds at once.
func TurnOff(store Store, setSwitch func(bool) error) error {
	if err := store.Save(Off); err != nil {
		return err
	}
	if err := setSwitch(false); err != nil {
		return &SwitchError{Err: err}
	}
	return nil
}

// SaveError is a failed save as one sentence.
func SaveError(err error) string {
	if errors.Is(err, ErrSimulated) {
		return fmt.Sprintf("This GAIA drives a simulated PC: its level comes from %s, so it is not saved.", SimLevelEnv)
	}
	text := err.Error()
	if strings.HasPrefix(text, "Only a person") {
		return text
	}
	return "GAIA " + text + "."
}
