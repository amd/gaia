package brand

import (
	"strings"
	"testing"

	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"
	"github.com/muesli/termenv"

	"github.com/amd/gaia/tui/internal/ui/theme"
)

// artRows is the height every layout budgets for the logo. Banner's compact rule
// and CompactHeightRows are both sized against it, so a redraw that changes the
// row count has to change them too.
const artRows = 16

func setProfile(t *testing.T, p termenv.Profile) {
	t.Helper()
	prev := lipgloss.ColorProfile()
	lipgloss.SetColorProfile(p)
	t.Cleanup(func() { lipgloss.SetColorProfile(prev) })
}

func TestTheDrawingIsASquareOfKnownColours(t *testing.T) {
	size := ArtWidth - artIndent
	if len(logoRows) != size {
		t.Fatalf("logo.txt has %d rows, want %d", len(logoRows), size)
	}
	for i, row := range logoRows {
		if len(row) != size {
			t.Errorf("row %d is %d pixels wide, want %d", i, len(row), size)
		}
		for x := range len(row) {
			if _, ok := logoColours[row[x]]; !ok && row[x] != '.' {
				t.Errorf("row %d uses %q, which has no colour", i, row[x])
			}
		}
	}
}

func TestLogoFitsItsBudgetAtEveryColourDepth(t *testing.T) {
	for _, p := range []termenv.Profile{termenv.Ascii, termenv.ANSI, termenv.ANSI256, termenv.TrueColor} {
		setProfile(t, p)
		lines := strings.Split(strings.TrimSuffix(Logo(), "\n"), "\n")
		if len(lines) != artRows {
			t.Errorf("profile %v: %d rows, want %d", p, len(lines), artRows)
		}
		for i, line := range lines {
			if w := ansi.StringWidth(line); w > ArtWidth {
				t.Errorf("profile %v: row %d is %d columns, past ArtWidth %d", p, i, w, ArtWidth)
			}
		}
	}
}

// Decoding the cells back must give the drawing: a half block is easy to paint
// upside down, and the result still looks like a picture.
func TestColourCellsCarryBothPixels(t *testing.T) {
	setProfile(t, termenv.TrueColor)
	paint := func(c lipgloss.AdaptiveColor, bg bool) string {
		s := lipgloss.NewStyle().Foreground(c)
		if bg {
			s = lipgloss.NewStyle().Background(c)
		}
		seq := s.Render("x")
		return strings.TrimSuffix(strings.TrimPrefix(seq[:strings.Index(seq, "x")], "\x1b["), "m")
	}
	got := colourCell('y', 'k', 2)
	if !strings.Contains(got, paint(theme.LogoShell, false)) || !strings.Contains(got, paint(theme.LogoOutline, true)) {
		t.Errorf("the top pixel must be the foreground and the bottom one the background: %q", got)
	}
	for _, c := range []struct {
		top, bottom byte
		want        string
	}{{'y', 'k', "▀▀"}, {'y', '.', "▀▀"}, {'.', 'y', "▄▄"}, {'y', 'y', "██"}, {'.', '.', "  "}} {
		if got := ansi.Strip(colourCell(c.top, c.bottom, 2)); got != c.want {
			t.Errorf("%c over %c drew %q, want %q", c.top, c.bottom, got, c.want)
		}
	}
	if got := colourCell('.', 'y', 1); strings.Contains(got, "48;") {
		t.Errorf("an empty pixel must show the terminal, not a painted background: %q", got)
	}
}

// Without colour every painted cell is the same block, so the outline and visor
// have to be gaps for the head to have a face.
func TestThePlainLogoKeepsItsFace(t *testing.T) {
	setProfile(t, termenv.Ascii)
	logo := Logo()
	if strings.Contains(logo, "\x1b") {
		t.Fatalf("the plain logo carries escape codes: %q", logo)
	}
	// The middle of the visor: gap, eye, gap, eye.
	face := []rune(strings.Split(logo, "\n")[7])[artIndent+12:]
	if got := strings.Join(strings.Fields(string(face)), " "); !strings.HasPrefix(got, "███ ███") {
		t.Errorf("the eyes do not stand alone in the visor: %q", string(face))
	}
}

// 80x24 is the standard minimum terminal. Sixteen rows of logo above a
// checklist leaves the checklist nowhere to go, which is the bug the old
// hub layout test was written for.
func TestBannerDropsTheLogoOnAShortTerminal(t *testing.T) {
	banner := ansi.Strip(Banner(80, 24))

	if lines := strings.Count(banner, "\n") + 1; lines > 1 {
		t.Errorf("compact banner is %d lines, want 1:\n%s", lines, banner)
	}
	if !strings.Contains(banner, "G A I A") {
		t.Errorf("compact banner dropped the wordmark entirely:\n%s", banner)
	}
	if w := ansi.StringWidth(banner); w > 80 {
		t.Errorf("compact banner is %d columns wide at width 80", w)
	}
}

// The compact form is a fallback for small terminals, not a downgrade for
// everyone.
func TestBannerKeepsTheLogoWhenThereIsRoom(t *testing.T) {
	banner := ansi.Strip(Banner(120, CompactHeightRows))

	if lines := strings.Count(banner, "\n"); lines < artRows {
		t.Errorf("banner at %d rows is only %d lines — the logo is missing:\n%s",
			CompactHeightRows, lines, banner)
	}
	if !strings.Contains(banner, TaglineText) {
		t.Errorf("full banner is missing the tagline %q", TaglineText)
	}
}

// A narrow terminal wraps the art into gibberish, so width compacts too.
func TestBannerCompactsOnANarrowTerminal(t *testing.T) {
	banner := ansi.Strip(Banner(ArtWidth, 60))
	if lines := strings.Count(banner, "\n") + 1; lines > 1 {
		t.Errorf("banner kept the logo at %d columns (%d lines):\n%s", ArtWidth, lines, banner)
	}
}

func TestBannerFitsTheDrawingAndCaption(t *testing.T) {
	setProfile(t, termenv.TrueColor)
	captionWidth := ansi.StringWidth(Wordmark() + "  " + Tagline())
	for width := ArtWidth + 2; width <= captionWidth; width++ {
		banner := Banner(width, CompactHeightRows)
		if full := strings.Contains(banner, "\n"); full != (width == captionWidth) {
			t.Errorf("at %d columns got full banner = %t, caption needs %d", width, full, captionWidth)
		}
		for _, line := range strings.Split(banner, "\n") {
			if got := ansi.StringWidth(line); got > width {
				t.Errorf("at %d columns a banner line takes %d", width, got)
			}
		}
	}
}

// Bubble Tea renders once BEFORE the first WindowSizeMsg, against an assumed
// 80x24. A 19-row banner there overflows, scrolls the terminal, and misaligns
// the cursor-relative repaint for the whole session — the chat view then draws
// in the wrong place and looks broken. An unknown size must stay small.
func TestBannerCompactsOnAnUnknownSize(t *testing.T) {
	banner := ansi.Strip(Banner(0, 0))
	if lines := strings.Count(banner, "\n") + 1; lines > 1 {
		t.Errorf("banner rendered %d lines at an unknown size:\n%s", lines, banner)
	}
	if !strings.Contains(banner, "G A I A") {
		t.Error("the compact banner dropped the wordmark")
	}
}

// The tagline said "Local AI Agent Hub" while the hub was the product. It is
// not, and a tagline naming a screen that no longer exists is a lie the whole
// launch opens with.
func TestTaglineDoesNotAdvertiseAHub(t *testing.T) {
	if strings.Contains(strings.ToLower(TaglineText), "hub") {
		t.Errorf("tagline still names the Agent Hub: %q", TaglineText)
	}
}
