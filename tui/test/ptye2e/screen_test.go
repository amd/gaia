// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package ptye2e

import "testing"

func TestScreenFollowsMovesErasesAndSplitSequences(t *testing.T) {
	s := NewScreen(20, 4)
	s.Write([]byte("\x1b[?1049h\x1b[1;1Hhello world\x1b[2;3H\x1b[1mbold\x1b[m"))
	s.Write([]byte("\x1b[1;7H\x1b[K\x1b[3;"))
	s.Write([]byte("1Hsplit \xe2"))
	s.Write([]byte("\x9c\x93\x1b]0;title\x07!"))
	want := "hello\n  bold\nsplit ✓!"
	if got := s.Text(); got != want {
		t.Fatalf("screen =\n%q\nwant\n%q", got, want)
	}
	s.Write([]byte("\x1b[1;1H\x1b[5X\x1b[4;1Hlast\r\nscrolled"))
	want = "  bold\nsplit ✓!\nlast\nscrolled"
	if got := s.Text(); got != want {
		t.Fatalf("after a scroll, screen =\n%q\nwant\n%q", got, want)
	}
}
