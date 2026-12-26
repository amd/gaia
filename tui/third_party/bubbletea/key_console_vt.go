// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package tea

import (
	"bytes"
	"regexp"
	"unicode/utf16"
)

// GAIA patch: a Windows console read can end inside a VT sequence or a UTF-16 pair.
type ConsoleVT struct {
	pending []byte
	high    uint16
}

var partialCSI = regexp.MustCompile(`^\x1b\[[\x30-\x3f]*[\x20-\x2f]*$`)

func (v *ConsoleVT) pasting() bool {
	return bytes.HasPrefix(v.pending, []byte(bpStart))
}

// Decode returns complete messages from one run of Windows VT input records.
// more distinguishes an ESC cut off by the read buffer from a standalone Esc.
func (v *ConsoleVT) Decode(units []uint16, more bool) []Msg {
	if v.high != 0 {
		units = append([]uint16{v.high}, units...)
		v.high = 0
	}
	if n := len(units); n > 0 && units[n-1] >= 0xd800 && units[n-1] <= 0xdbff {
		v.high = units[n-1]
		units = units[:n-1]
	}

	// Only search the new bytes and a possibly split delimiter on a long paste.
	pasting := v.pasting()
	start := max(len(bpStart), len(v.pending)-len(bpEnd)+1)
	v.pending = append(v.pending, string(utf16.Decode(units))...)
	if pasting && !bytes.Contains(v.pending[start:], []byte(bpEnd)) {
		return nil
	}

	var msgs []Msg
	for len(v.pending) > 0 {
		b := v.pending
		if b[0] == '\x1b' && ((len(b) == 1 && more) || partialCSI.Match(b)) {
			return msgs
		}
		// An Esc immediately before a paste is its own key. Decoding
		// both escapes as Alt+Esc would turn pasted newlines into Enter.
		if len(b) >= 2 && b[0] == '\x1b' && b[1] == '\x1b' {
			next := b[1:]
			if bytes.HasPrefix(next, []byte(bpStart)) ||
				((len(next) > 1 || more) && bytes.HasPrefix([]byte(bpStart), next)) {
				msgs = append(msgs, KeyMsg{Type: KeyEscape})
				v.pending = next
				continue
			}
		}
		w, msg := detectOneMsg(b, false)
		if w == 0 {
			return msgs
		}
		msgs = append(msgs, msg)
		v.pending = b[w:]
	}
	v.pending = nil
	return msgs
}
