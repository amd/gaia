// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package voice

import (
	"slices"
	"strings"
)

// TurnSpeech picks what is said from one voice turn's stream. A model may write
// its answer beside a last tool call and then again, so a block already said is
// not said twice. The webui's turnTap.core.ts follows the same rules.
type TurnSpeech struct {
	splitter SpokenSplitter
	// segment is the text since the last tool call; block is its spoken part as
	// received, sent how much of that has been said.
	segment, block string
	sent           int
	// said are earlier blocks; cut is one a tool call stopped part-way.
	said []string
	cut  string
}

// Feed takes the next delta and returns what to say now.
func (t *TurnSpeech) Feed(delta string) string {
	t.segment += delta
	t.read(delta)
	return t.say(!t.open())
}

// ToolCall ends a segment, remembering what it said.
func (t *TurnSpeech) ToolCall() {
	if heard := t.heard(); heard != "" {
		if t.open() {
			t.cut = t.block
		} else {
			t.cut = ""
			if !slices.Contains(t.said, heard) {
				t.said = append(t.said, heard)
			}
		}
	}
	t.splitter.Reset()
	t.segment, t.block, t.sent = "", "", 0
}

// Finish returns what is left to say when the answer ends.
func (t *TurnSpeech) Finish() string {
	var tail string
	for _, p := range t.splitter.Finish() {
		if p.Channel == Spoken {
			tail += p.Text
		}
	}
	if tail == "" {
		return ""
	}
	t.block += tail
	return t.say(true)
}

// Spoke reports whether any spoken block was said this turn.
func (t *TurnSpeech) Spoke() bool {
	return t.heard() != "" || len(t.said) > 0 || t.cut != ""
}

func (t *TurnSpeech) open() bool {
	return t.splitter.state == stateStart || t.splitter.state == stateSpoken
}

func (t *TurnSpeech) read(text string) {
	for _, p := range t.splitter.Feed(text) {
		if p.Channel == Spoken {
			t.block += p.Text
		}
	}
	// Most answers have no tag at all: skip masking them on every delta.
	if !t.splitter.missing || !strings.Contains(t.segment, openTag) {
		return
	}
	// A note ahead of the block: the block is still the spoken answer.
	if at := strings.Index(outsideCode(t.segment), openTag); at >= 0 {
		t.splitter.Reset()
		t.block = ""
		t.read(t.segment[at:])
	}
}

// say returns what is new in the block, holding it while it may be a repeat.
func (t *TurnSpeech) say(closed bool) string {
	key := strings.Join(strings.Fields(t.block), " ")
	for _, old := range t.said {
		if old == key || (!closed && strings.HasPrefix(old, key)) {
			return ""
		}
	}
	if t.cut != "" {
		if strings.HasPrefix(t.block, t.cut) {
			t.sent = max(t.sent, len(t.cut))
		} else if strings.HasPrefix(t.cut, t.block) {
			return ""
		}
	}
	if len(t.block) <= t.sent {
		return ""
	}
	out := t.block[t.sent:]
	if t.sent == 0 && (len(t.said) > 0 || t.cut != "") {
		out = " " + out
	}
	t.sent = len(t.block)
	return out
}

// heard is this segment's block, if it was said now or earlier.
func (t *TurnSpeech) heard() string {
	text := t.splitter.SpokenText()
	if text != "" && (t.sent > 0 || slices.Contains(t.said, text)) {
		return text
	}
	return ""
}

// Untagged is text without its <spoken> tags, wherever they are, keeping every
// word. Tags inside code are left alone.
func Untagged(text string) string {
	masked := outsideCode(text)
	end := len(text)
	for _, tag := range []string{openTag, closeTag} {
		// "<" alone is ordinary text.
		if n := partialSuffix(masked, tag); n > 1 {
			end = len(text) - n
			break
		}
	}
	var parts []string
	from := 0
	for i := 0; i < end; {
		var tag string
		switch {
		case strings.HasPrefix(masked[i:], openTag):
			tag = openTag
		case strings.HasPrefix(masked[i:], closeTag):
			tag = closeTag
		default:
			i++
			continue
		}
		parts = append(parts, text[from:i])
		i += len(tag)
		from = i
	}
	if from == 0 && end == len(text) {
		return text
	}
	kept := parts[:0]
	for _, part := range append(parts, text[from:end]) {
		if part = strings.TrimSpace(part); part != "" {
			kept = append(kept, part)
		}
	}
	return strings.Join(kept, "\n\n")
}

// AnswerText is an answer as plain text, for the clipboard: no tags.
func AnswerText(answer string) string {
	lead, detail := DisplayParts(answer)
	if lead == "" {
		return detail
	}
	return strings.TrimSpace(lead + "\n\n" + detail)
}

// outsideCode is text with code spans and fenced blocks blanked, byte for byte.
func outsideCode(text string) string {
	out := []byte(text)
	blank := func(from, to int) {
		for i := from; i < to; i++ {
			out[i] = 'x'
		}
	}
	for i := 0; i < len(text); {
		if i == 0 || text[i-1] == '\n' {
			if end := fenceEnd(text, i); end > i {
				blank(i, end)
				i = end
				continue
			}
		}
		if text[i] != '`' {
			i++
			continue
		}
		n := backticks(text, i)
		if end := spanEnd(text, i+n, n); end > 0 {
			blank(i, end)
			i = end
			continue
		}
		// Still streaming: a tag right after a backtick is being quoted.
		if strings.HasPrefix(text[i+n:], "<") {
			blank(i, min(len(text), i+n+len(closeTag)))
		}
		i += n
	}
	return string(out)
}

// fenceEnd is where the fenced block opening at line start i ends, or i when
// that line opens none. An unclosed fence runs to the end.
func fenceEnd(text string, i int) int {
	first := strings.TrimLeft(text[i:], " \t")
	if !strings.HasPrefix(first, "```") && !strings.HasPrefix(first, "~~~") {
		return i
	}
	fence := first[:3]
	for at := i; ; {
		next := strings.IndexByte(text[at:], '\n')
		if next < 0 {
			return len(text)
		}
		at += next + 1
		if strings.HasPrefix(strings.TrimLeft(text[at:], " \t"), fence) {
			if stop := strings.IndexByte(text[at:], '\n'); stop >= 0 {
				return at + stop
			}
			return len(text)
		}
	}
}

func backticks(text string, i int) int {
	n := 0
	for i+n < len(text) && text[i+n] == '`' {
		n++
	}
	return n
}

// spanEnd is where the code span opened by n backticks closes, or 0: the same
// run again, in the same paragraph.
func spanEnd(text string, from, n int) int {
	for i := from; i < len(text); {
		switch {
		case strings.HasPrefix(text[i:], "\n\n"):
			return 0
		case text[i] == '`':
			run := backticks(text, i)
			if run == n {
				return i + run
			}
			i += run
		default:
			i++
		}
	}
	return 0
}
