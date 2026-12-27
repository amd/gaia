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
	// Cache one immutable copy of the input. Every display row is a slice of it.
	text := make([]rune, len(runes)+1)
	copy(text, runes)
	text[len(runes)] = ' ' // cursor cell at the end of the final line
	lines := make([][]rune, 0, len(runes)/max(1, width)+1)
	var rowStart, wordStart, rowWidth, wordWidth int
	ascii := true
	newRow := func() {
		lines = append(lines, text[rowStart:wordStart:wordStart])
		rowStart, rowWidth = wordStart, 0
	}

	for i, r := range runes {
		if unicode.IsSpace(r) {
			text[i] = ' '
			if rowWidth+wordWidth+1 > width {
				newRow()
			}
			rowWidth += wordWidth + 1
			wordStart, wordWidth, ascii = i+1, 0, true
			continue
		}
		lastCharLen := 1
		if ascii && isPrintableASCII(r) {
			wordWidth++
		} else {
			ascii = false
			wordWidth = uniseg.StringWidth(string(runes[wordStart : i+1]))
			lastCharLen = rw.RuneWidth(r)
		}
		// If the last character is a double-width rune, then we may not be able to add it to this line
		// as it might cause us to go past the width.
		if wordWidth+lastCharLen > width {
			// If the current line has any content, let's move to the next
			// line because the current word fills up the entire line.
			if wordStart > rowStart {
				newRow()
			}
			rowWidth += wordWidth
			wordStart, wordWidth, ascii = i+1, 0, true
		}
	}

	if rowWidth+wordWidth >= width {
		newRow()
	}
	return append(lines, text[rowStart:])
}
