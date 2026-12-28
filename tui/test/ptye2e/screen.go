// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package ptye2e drives the real terminal app on a real pseudo-terminal, with
// no control API: the only way to test what is refused while a program can
// type through that API.
package ptye2e

import (
	"strconv"
	"strings"
	"sync"
	"unicode/utf8"
)

// Screen is the little of a terminal a test needs to read what is on it: text
// at a cursor, and the moves and erases a pseudo-console sends. Colours are dropped.
type Screen struct {
	mu         sync.Mutex
	cols, rows int
	cells      [][]rune
	x, y       int
	pending    []byte
}

func NewScreen(cols, rows int) *Screen {
	s := &Screen{cols: cols, rows: rows}
	s.cells = make([][]rune, rows)
	for i := range s.cells {
		s.cells[i] = blankRow(cols)
	}
	return s
}

func blankRow(cols int) []rune {
	row := make([]rune, cols)
	for i := range row {
		row[i] = ' '
	}
	return row
}

// Text is the screen as lines, trailing spaces trimmed.
func (s *Screen) Text() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	lines := make([]string, s.rows)
	for i, row := range s.cells {
		lines[i] = strings.TrimRight(string(row), " ")
	}
	return strings.TrimRight(strings.Join(lines, "\n"), "\n")
}

// Write feeds terminal output in. A sequence split across writes is kept for the next.
func (s *Screen) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	data := append(s.pending, p...)
	s.pending = nil
	for i := 0; i < len(data); {
		b := data[i]
		switch {
		case b == 0x1b:
			n, complete := s.escape(data[i:])
			if !complete {
				s.pending = append([]byte(nil), data[i:]...)
				return len(p), nil
			}
			i += n
		case b == '\r':
			s.x = 0
			i++
		case b == '\n':
			s.lineFeed()
			i++
		case b == '\b':
			if s.x > 0 {
				s.x--
			}
			i++
		case b < 0x20:
			i++
		default:
			if !utf8.FullRune(data[i:]) {
				s.pending = append([]byte(nil), data[i:]...)
				return len(p), nil
			}
			r, size := utf8.DecodeRune(data[i:])
			s.put(r)
			i += size
		}
	}
	return len(p), nil
}

func (s *Screen) put(r rune) {
	if s.x >= s.cols {
		s.x = 0
		s.lineFeed()
	}
	s.cells[s.y][s.x] = r
	s.x++
}

func (s *Screen) lineFeed() {
	if s.y < s.rows-1 {
		s.y++
		return
	}
	s.cells = append(s.cells[1:], blankRow(s.cols))
}

// escape handles one escape sequence at the head of data, returning its length
// and whether all of it has arrived.
func (s *Screen) escape(data []byte) (int, bool) {
	if len(data) < 2 {
		return 0, false
	}
	switch data[1] {
	case '[':
		for i := 2; i < len(data); i++ {
			if data[i] >= 0x40 && data[i] <= 0x7e {
				s.csi(string(data[2:i]), data[i])
				return i + 1, true
			}
		}
		return 0, false
	case ']':
		for i := 2; i < len(data); i++ {
			if data[i] == 0x07 {
				return i + 1, true
			}
			if data[i] == 0x1b && i+1 < len(data) && data[i+1] == '\\' {
				return i + 2, true
			}
		}
		return 0, false
	case '(', ')':
		if len(data) < 3 {
			return 0, false
		}
		return 3, true
	}
	return 2, true
}

func (s *Screen) csi(params string, final byte) {
	if strings.HasPrefix(params, "?") {
		if final == 'h' && strings.Contains(params, "1049") {
			s.clear(0, s.rows)
			s.x, s.y = 0, 0
		}
		return
	}
	arg := func(i, def int) int {
		parts := strings.Split(params, ";")
		if i >= len(parts) {
			return def
		}
		n, err := strconv.Atoi(parts[i])
		if err != nil || n == 0 {
			return def
		}
		return n
	}
	clamp := func() {
		s.x = min(max(s.x, 0), s.cols-1)
		s.y = min(max(s.y, 0), s.rows-1)
	}
	switch final {
	case 'H', 'f':
		s.y, s.x = arg(0, 1)-1, arg(1, 1)-1
	case 'A':
		s.y -= arg(0, 1)
	case 'B':
		s.y += arg(0, 1)
	case 'C':
		s.x += arg(0, 1)
	case 'D':
		s.x -= arg(0, 1)
	case 'G':
		s.x = arg(0, 1) - 1
	case 'd':
		s.y = arg(0, 1) - 1
	case 'J':
		switch params {
		case "", "0":
			s.eraseLine(s.x, s.cols)
			s.clear(s.y+1, s.rows)
		case "1":
			s.clear(0, s.y)
			s.eraseLine(0, s.x+1)
		default:
			s.clear(0, s.rows)
		}
	case 'K':
		switch params {
		case "", "0":
			s.eraseLine(s.x, s.cols)
		case "1":
			s.eraseLine(0, s.x+1)
		default:
			s.eraseLine(0, s.cols)
		}
	case 'X':
		s.eraseLine(s.x, s.x+arg(0, 1))
	case 'L':
		for n := arg(0, 1); n > 0 && s.y < s.rows; n-- {
			copy(s.cells[s.y+1:], s.cells[s.y:s.rows-1])
			s.cells[s.y] = blankRow(s.cols)
		}
	case 'M':
		for n := arg(0, 1); n > 0 && s.y < s.rows; n-- {
			copy(s.cells[s.y:], s.cells[s.y+1:])
			s.cells[s.rows-1] = blankRow(s.cols)
		}
	case 'P':
		n := min(arg(0, 1), s.cols-s.x)
		row := s.cells[s.y]
		copy(row[s.x:], row[s.x+n:])
		for i := s.cols - n; i < s.cols; i++ {
			row[i] = ' '
		}
	}
	clamp()
}

func (s *Screen) eraseLine(from, to int) {
	for i := max(from, 0); i < min(to, s.cols); i++ {
		s.cells[s.y][i] = ' '
	}
}

func (s *Screen) clear(from, to int) {
	for y := max(from, 0); y < min(to, s.rows); y++ {
		s.cells[y] = blankRow(s.cols)
	}
}
