// Package brand is GAIA's identity on screen: the logo, the wordmark, and
// the tagline every full-screen entry point opens with.
//
// It depends on lipgloss and the theme palette and nothing else, so any screen
// can render it without pulling in a view package.
package brand

import (
	_ "embed"
	"strings"

	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
	"github.com/muesli/termenv"

	"github.com/amd/gaia/tui/internal/ui/theme"
)

// CompactHeightRows is the terminal height below which Banner drops the logo
// for a one-line wordmark. The art alone is 16 rows; keeping it on an 80x24
// terminal leaves nothing for the rows underneath it and pushes the footer off
// screen.
const CompactHeightRows = 28

// ArtWidth is the widest row of the logo, in columns, with its indent. A
// terminal narrower than this plus a margin gets the compact form too — art
// that wraps is worse than no art.
const ArtWidth = artIndent + 32

const artIndent = 2

// logoArt is the 32-pixel drawing in installer/logo/, copied here by
// util/build_logo.py because go:embed cannot reach outside the module.
//
//go:embed logo.txt
var logoArt string

// logoRows is one string of colour letters per pixel row; "." is empty.
var logoRows = strings.Fields(logoArt)

// logoColours gives each letter of the drawing its colour.
var logoColours = map[byte]lipgloss.AdaptiveColor{
	'k': theme.LogoOutline,
	'd': theme.LogoVisor,
	'q': theme.LogoReflection,
	't': theme.LogoGlow,
	'c': theme.LogoEye,
	'w': theme.LogoEyeCore,
	'y': theme.LogoShell,
	'h': theme.LogoHighlight,
	'l': theme.LogoRim,
	'm': theme.LogoShade,
	's': theme.LogoDeepShade,
	'x': theme.LogoDeepShade,
	'g': theme.LogoEar,
	'r': theme.LogoRed,
}

// plainInk is what stays drawn without colour: the shell and the eyes. The
// outline and visor become gaps, or the head would be one solid block.
const plainInk = "cwyhlmsxr"

// Logo renders the robot head, one row per line, with a trailing newline. A
// cell holds two pixels, so 32 pixels take 16 rows. Trailing padding is
// trimmed — it only shows up as noise in a captured frame.
func Logo() string {
	plain := lipgloss.ColorProfile() == termenv.Ascii
	var out strings.Builder
	for y := 0; y+1 < len(logoRows); y += 2 {
		top, bottom := logoRows[y], logoRows[y+1]
		width := max(len(strings.TrimRight(top, ".")), len(strings.TrimRight(bottom, ".")))
		draw := colourRow
		if plain {
			draw = plainRow
		}
		row := strings.Repeat(" ", artIndent) + draw(top[:width], bottom[:width])
		out.WriteString(strings.TrimRight(row, " ") + "\n")
	}
	return out.String()
}

func plainRow(top, bottom string) string {
	var row strings.Builder
	for x := range len(top) {
		row.WriteString(halfBlock(
			strings.IndexByte(plainInk, top[x]) >= 0,
			strings.IndexByte(plainInk, bottom[x]) >= 0))
	}
	return row.String()
}

func halfBlock(top, bottom bool) string {
	switch {
	case top && bottom:
		return "█"
	case top:
		return "▀"
	case bottom:
		return "▄"
	default:
		return " "
	}
}

// colourRow draws each run of identical cells with one style.
func colourRow(top, bottom string) string {
	var row strings.Builder
	for x := 0; x < len(top); {
		end := x + 1
		for end < len(top) && top[end] == top[x] && bottom[end] == bottom[x] {
			end++
		}
		row.WriteString(colourCell(top[x], bottom[x], end-x))
		x = end
	}
	return row.String()
}

func colourCell(top, bottom byte, n int) string {
	style := lipgloss.NewStyle()
	glyph := halfBlock(top != '.', bottom != '.')
	switch {
	case top == '.' && bottom == '.':
		return strings.Repeat(" ", n)
	case top == '.':
		style = style.Foreground(logoColours[bottom])
	case bottom == '.' || top == bottom:
		style = style.Foreground(logoColours[top])
	default:
		glyph = "▀"
		style = style.Foreground(logoColours[top]).Background(logoColours[bottom])
	}
	return style.Render(strings.Repeat(glyph, n))
}

// Wordmark is the product name, spaced and accented.
func Wordmark() string {
	return lipgloss.NewStyle().Bold(true).Foreground(theme.AccentBright).Render("  G A I A")
}

// Tagline is the one-line description under the wordmark.
func Tagline() string {
	return lipgloss.NewStyle().Foreground(theme.Dim).Italic(true).Render("  " + TaglineText)
}

// TaglineText is the tagline in plain words, so a test can assert on it
// without stripping ANSI.
const TaglineText = "Your local AI agent — by AMD"

// Banner is the header for a full-screen view: the logo over the wordmark
// where there is room, and the wordmark alone where there is not.
//
// An UNKNOWN size (zero width or height) gets the compact form. Bubble Tea
// renders once before the first WindowSizeMsg and assumes 80x24 until then, so
// a 19-row banner drawn at that moment overflows, scrolls the terminal, and
// leaves the cursor-relative repaint misaligned for the rest of the session —
// every later frame, chat included, then draws in the wrong place. The banner
// growing on the first resize costs far less than that.
func Banner(width, height int) string {
	if compact(width, height) {
		return truncate(Wordmark()+Tagline(), width)
	}
	return Logo() + "\n" + Wordmark() + "  " + Tagline() + "\n"
}

// compact reports whether the logo fits. An unknown dimension counts as not
// fitting — see Banner.
func compact(width, height int) bool {
	return height < CompactHeightRows || width < ArtWidth+2
}

func truncate(s string, width int) string {
	if width <= 0 {
		return s
	}
	return ansi.Truncate(s, width, "…")
}
