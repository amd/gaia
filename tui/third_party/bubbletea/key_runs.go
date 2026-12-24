package tea

import "unicode/utf16"

// GAIA patch: this file is not in upstream.

// minTypedRun is the shortest run of characters JoinTypedRuns merges. It is
// longer than anyone types between two reads, so single-key shortcuts still
// arrive one key at a time.
const minTypedRun = 32

// JoinTypedRuns merges each long run of plain characters in msgs into one
// KeyMsg. A Windows console hands over a paste as one key event per character,
// and updating and redrawing for each of them makes a long paste take minutes.
// The two halves of a UTF-16 surrogate pair are joined whatever the run length.
func JoinTypedRuns(msgs []Msg) []Msg {
	out := make([]Msg, 0, len(msgs))
	for i := 0; i < len(msgs); {
		var run []rune
		j := i
		for ; j < len(msgs); j++ {
			k, ok := msgs[j].(KeyMsg)
			if !ok || k.Alt || k.Paste || (k.Type != KeyRunes && k.Type != KeySpace) {
				break
			}
			if n := len(run); n > 0 && len(k.Runes) == 1 && utf16.IsSurrogate(run[n-1]) {
				if r := utf16.DecodeRune(run[n-1], k.Runes[0]); r != '\uFFFD' {
					run[n-1] = r
					continue
				}
			}
			run = append(run, k.Runes...)
		}
		switch {
		case j == i:
			out = append(out, msgs[i])
			j++
		case len(run) >= minTypedRun:
			out = append(out, KeyMsg{Type: KeyRunes, Runes: run})
		case len(run) == j-i:
			out = append(out, msgs[i:j]...)
		default: // a surrogate pair was joined
			for _, r := range run {
				out = append(out, KeyMsg{Type: KeyRunes, Runes: []rune{r}})
			}
		}
		i = j
	}
	return out
}
