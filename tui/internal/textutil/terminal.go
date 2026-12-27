// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package textutil

import "strings"

// SanitizeTerminal removes everything in untrusted text that a terminal would
// act on instead of print: ESC-introduced sequences (CSI, OSC, DCS, SOS, PM,
// APC and two-byte escapes), their 8-bit C1 forms, the other C0/C1 controls and
// DEL, and bidi overrides. Newlines and tabs survive so layout does.
//
// Apply it to model and tool text BEFORE styling it; the app's own styling is
// added afterwards and is untouched.
//
// src/gaia/utils/terminal_text.py is the Python twin; both are pinned by
// tests/fixtures/terminal_text_vectors.json.
func SanitizeTerminal(s string) string {
	if s == "" {
		return s
	}
	rs := []rune(s)
	// Past this index there is no BEL, ST or ESC, so an unterminated string
	// sequence needs no second scan: keeps hostile input linear.
	noStop := len(rs) + 1
	var b strings.Builder
	b.Grow(len(s))
	for i := 0; i < len(rs); {
		r := rs[i]
		switch {
		case r == 0x1b:
			i = skipEscape(rs, i, &noStop)
		case r == 0x9b:
			i = skipCSI(rs, i+1)
		case r == 0x9d || r == 0x90 || r == 0x98 || r == 0x9e || r == 0x9f:
			i = skipString(rs, i+1, &noStop)
		case r == '\n' || r == '\t':
			b.WriteRune(r)
			i++
		case r < 0x20 || (r >= 0x7f && r <= 0x9f) || isBidiControl(r):
			i++
		default:
			b.WriteRune(r)
			i++
		}
	}
	return b.String()
}

// skipEscape returns the index after the escape sequence starting at rs[i].
func skipEscape(rs []rune, i int, noStop *int) int {
	if i+1 >= len(rs) {
		return i + 1
	}
	switch rs[i+1] {
	case '[':
		return skipCSI(rs, i+2)
	case ']', 'P', 'X', '^', '_':
		return skipString(rs, i+2, noStop)
	}
	// Two-byte escape: optional intermediates (0x20-0x2f) then one final byte.
	j := i + 1
	for j < len(rs) && rs[j] >= 0x20 && rs[j] <= 0x2f {
		j++
	}
	if j < len(rs) && rs[j] >= 0x30 && rs[j] <= 0x7e {
		return j + 1
	}
	return i + 1
}

// skipCSI skips parameter and intermediate bytes and the final byte. A
// sequence cut short by a byte outside the grammar drops only what was read.
func skipCSI(rs []rune, j int) int {
	for j < len(rs) && rs[j] >= 0x20 && rs[j] <= 0x3f {
		j++
	}
	for j < len(rs) && rs[j] >= 0x20 && rs[j] <= 0x2f {
		j++
	}
	if j < len(rs) && rs[j] >= 0x40 && rs[j] <= 0x7e {
		return j + 1
	}
	return j
}

// skipString skips an OSC/DCS/SOS/PM/APC body up to BEL or ST (ESC \ or
// U+009C). Unterminated, only the introducer goes: the rest stays visible as
// plain text, which is harmless once its ESC is gone.
func skipString(rs []rune, j int, noStop *int) int {
	if j >= *noStop {
		return j
	}
	for k := j; k < len(rs); k++ {
		switch rs[k] {
		case 0x07, 0x9c:
			return k + 1
		case 0x1b:
			if k+1 < len(rs) && rs[k+1] == '\\' {
				return k + 2
			}
			return j
		}
	}
	*noStop = j
	return j
}

func isBidiControl(r rune) bool {
	return (r >= 0x202a && r <= 0x202e) || (r >= 0x2066 && r <= 0x2069)
}
