package textarea

import (
	"sync"
	"unicode"

	rw "github.com/mattn/go-runewidth"
	"github.com/rivo/uniseg"
)

// GAIA patch: this file replaces upstream's wrap() and its LRU of wrapped rows.

// minCacheRunes is the least text a cache generation holds before it turns over.
const minCacheRunes = 1 << 16

type wrapKey struct {
	text  string
	width int
}

// wrapCache remembers wrapped rows for two generations. Upstream kept the last
// 99 rows whatever their size: too few for a long paste, and too many when each
// keystroke in one long row stores a new copy of it.
type wrapCache struct {
	mu        sync.Mutex
	cur, prev map[wrapKey][][]rune
	runes     int // text held in cur
}

func newWrapCache() *wrapCache {
	return &wrapCache{cur: map[wrapKey][][]rune{}}
}

// turnOver drops rows not used for a generation, once the cache holds several
// times the text being edited.
func (c *wrapCache) turnOver(rows [][]rune) {
	c.mu.Lock()
	defer c.mu.Unlock()
	total := 0
	for _, row := range rows {
		total += len(row)
	}
	if c.runes > max(minCacheRunes, 3*total) {
		c.prev, c.cur, c.runes = c.cur, map[wrapKey][][]rune{}, 0
	}
}

func (c *wrapCache) wrap(runes []rune, width int) [][]rune {
	c.mu.Lock()
	defer c.mu.Unlock()
	key := wrapKey{string(runes), width}
	if v, ok := c.cur[key]; ok {
		return v
	}
	v, ok := c.prev[key]
	if !ok {
		v = wrap(runes, width)
	}
	c.cur[key] = v
	c.runes += len(runes)
	return v
}

func isPrintableASCII(r rune) bool { return r >= 0x20 && r <= 0x7e }

// wrap splits one row at word boundaries. Same result as upstream, but the
// widths are carried along instead of measured again for every rune.
func wrap(runes []rune, width int) [][]rune {
	var (
		lines     = [][]rune{{}}
		word      []rune
		row       int
		rowWidth  int
		wordWidth int
		ascii     = true // word holds only printable ASCII, one cell each
	)
	push := func(spaces int) {
		lines[row] = append(lines[row], word...)
		lines[row] = append(lines[row], repeatSpaces(spaces)...)
		rowWidth += wordWidth + spaces
		word, wordWidth, ascii = word[:0], 0, true
	}
	newRow := func() {
		row++
		lines = append(lines, []rune{})
		rowWidth = 0
	}

	for _, r := range runes {
		if unicode.IsSpace(r) {
			if rowWidth+wordWidth+1 > width {
				newRow()
			}
			push(1)
			continue
		}
		word = append(word, r)
		lastCharLen := 1
		if ascii && isPrintableASCII(r) {
			wordWidth++
		} else {
			ascii = false
			wordWidth = uniseg.StringWidth(string(word))
			lastCharLen = rw.RuneWidth(r)
		}
		// If the last character is a double-width rune, then we may not be able to add it to this line
		// as it might cause us to go past the width.
		if wordWidth+lastCharLen > width {
			// If the current line has any content, let's move to the next
			// line because the current word fills up the entire line.
			if len(lines[row]) > 0 {
				newRow()
			}
			push(0)
		}
	}

	if rowWidth+wordWidth >= width {
		newRow()
	}
	// We add an extra space at the end of the line to account for the
	// trailing space at the end of the previous soft-wrapped lines so that
	// behaviour when navigating is consistent and so that we don't need to
	// continually add edges to handle the last line of the wrapped input.
	push(1)
	return lines
}
