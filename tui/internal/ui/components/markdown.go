package components

import (
	"fmt"
	"os"
	"regexp"
	"strings"
	"sync"

	"github.com/amd/gaia/tui/internal/textutil"
	"github.com/charmbracelet/glamour"
	"github.com/charmbracelet/glamour/styles"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/term"
)

var (
	mu          sync.Mutex
	renderer    *glamour.TermRenderer
	rendererErr error
	built       bool
	wordWrap    = 100
	// styleName is resolved once, by PrimeRenderer, and never re-detected.
	styleName = styles.DarkStyle
)

// blockquoteIndentDeficit compensates for a bug in glamour itself: its
// wrap-budget math (ansi.BlockStack.Width) charges one column per unit of
// StyleBlock.Indent for a blockquote's indent token, but the indent writer
// (muesli/reflow's indent.Writer) renders that token verbatim regardless of
// its actual display width — and both glamour's own shipped styles and ours
// (markdown_style.go) use the two-column "│ " token with Indent left at its
// default of 1. Every wrapped blockquote line therefore comes out one column
// over the requested width, which used to force the chat panel's own re-wrap
// step to split the overflow onto a new line with no indent at all (#2518).
//
// Indent and IndentToken are the same field in glamour's config — raising
// Indent to 2 to match the token's real width would make the indent writer
// print the token TWICE ("│ │ ") instead of charging more for one write, so
// the budget can't be fixed at the token's own level. Charging every element
// one column less here closes the gap for blockquotes and, since answers
// rarely fill every last column anyway, costs nothing visible on anything
// else.
const blockquoteIndentDeficit = 1

// PrimeRenderer resolves the style and builds the renderer BEFORE Bubble Tea
// owns stdin. Call it once per process, from the launch path.
//
// glamour's auto style queries the terminal for its background colour and reads
// the reply off stdin; done lazily, Bubble Tea consumes that reply and types it
// into the focused input. An error means plain text, so the caller can say so.
func PrimeRenderer() error {
	mu.Lock()
	defer mu.Unlock()
	styleName = detectStyle()
	built = false
	return buildLocked()
}

// EnvStyle names a glamour style explicitly and skips the terminal query
// entirely. It is glamour's own variable, so a user who already sets it for
// other charm tools gets the same result here.
const EnvStyle = "GLAMOUR_STYLE"

// detectStyle asks the terminal for its background colour, once. A terminal
// that never answers costs termenv's 5s OSC timeout here instead of mid-session;
// GLAMOUR_STYLE skips the query entirely.
func detectStyle() string {
	if explicit := os.Getenv(EnvStyle); explicit != "" {
		return explicit
	}
	// Nothing is watching a pipe or a file, and a query written into one is
	// noise nobody will ever answer.
	if !term.IsTerminal(os.Stdout.Fd()) {
		return styles.NoTTYStyle
	}
	if lipgloss.HasDarkBackground() {
		return styles.DarkStyle
	}
	return styles.LightStyle
}

// buildLocked constructs the renderer from the already-resolved style. It does
// no terminal I/O, so it is safe at any point in the program's life.
//
// The GAIA style (markdown_style.go) is used for the two builtin variants this
// TUI resolves on its own. An explicit GLAMOUR_STYLE is left completely alone:
// a user who set it — or pointed it at a style FILE — asked for that style, not
// for ours layered over it.
func buildLocked() error {
	if built {
		return rendererErr
	}
	built = true

	effectiveWrap := wordWrap - blockquoteIndentDeficit
	if effectiveWrap < 1 {
		effectiveWrap = 1
	}

	// PreservedNewLines because this renders CHAT, not a document. Markdown
	// folds a single newline into a space, which is right for prose a human
	// wrote in a file and wrong for an answer a model laid out line by line:
	// "1. …\n2. …\n3. …" arrives as one run-on paragraph, and a URL that
	// straddles the reflowed wrap gets split across two lines. The model's own
	// line structure is the closest thing to its intent about layout.
	opts := []glamour.TermRendererOption{
		glamour.WithWordWrap(effectiveWrap),
		glamour.WithPreservedNewLines(),
	}
	switch {
	case os.Getenv(EnvStyle) != "":
		// WithStylePath, not WithStandardStyle: it resolves a builtin name the
		// same way but also accepts a style FILE, which is what GLAMOUR_STYLE
		// usually holds. Neither queries the terminal once the name is concrete.
		opts = append(opts, glamour.WithStylePath(styleName))
	case styleName == styles.DarkStyle:
		opts = append(opts, glamour.WithStyles(gaiaStyle(true)))
	case styleName == styles.LightStyle:
		opts = append(opts, glamour.WithStyles(gaiaStyle(false)))
	default:
		// NoTTY and anything else: the builtin, verbatim. A pipe has no colours
		// to theme.
		opts = append(opts, glamour.WithStylePath(styleName))
	}

	renderer, rendererErr = glamour.NewTermRenderer(opts...)
	if rendererErr != nil {
		renderer = nil
		rendererErr = fmt.Errorf("cannot build the %s markdown renderer: %w", styleName, rendererErr)
	}
	return rendererErr
}

// SetWordWrap re-wraps subsequent renders. It rebuilds the renderer, which is
// why the style must already be resolved — see PrimeRenderer.
func SetWordWrap(width int) {
	mu.Lock()
	defer mu.Unlock()
	if width == wordWrap {
		return
	}
	wordWrap = width
	built = false
}

// RenderMarkdown renders content, returning the plain text when the renderer
// could not be built (PrimeRenderer reported that at startup) or when this one
// document cannot be rendered. Terminal controls in content are stripped
// either way; only the renderer's own styling reaches the terminal.
func RenderMarkdown(content string) string {
	content = textutil.SanitizeTerminal(content)
	mu.Lock()
	defer mu.Unlock()
	if err := buildLocked(); err != nil || renderer == nil || content == "" {
		return content
	}
	out, err := renderer.Render(protectWindowsPaths(content))
	if err != nil {
		return content
	}
	return out
}

// windowsPath matches a drive-letter or UNC path up to whitespace or markup.
var windowsPath = regexp.MustCompile(`(?:\b[A-Za-z]:\\|\\\\[A-Za-z0-9])[^\s` + "`" + `*<>\[\]()]*`)

// listItem matches a line that opens a list item.
var listItem = regexp.MustCompile(`^ {0,3}(?:[-*+]|\d+[.)])(?:\s|$)`)

// protectWindowsPaths doubles the backslashes in Windows paths outside code, so
// markdown does not read `C:\Work\.claude` as escapes and drop them.
func protectWindowsPaths(content string) string {
	if !strings.Contains(content, `\`) {
		return content
	}
	lines := strings.Split(content, "\n")
	fence := ""
	inList, inIndentedCode, prevBlank := false, false, true
	for i, line := range lines {
		trimmed := strings.TrimLeft(line, " ")
		if fence != "" {
			if strings.HasPrefix(trimmed, fence) {
				fence = ""
			}
			continue
		}
		blank := strings.TrimSpace(line) == ""
		indented := strings.HasPrefix(line, "    ") || strings.HasPrefix(line, "\t")
		// An indented block after a blank line is code, unless it continues a list.
		inIndentedCode = indented && !inList && (prevBlank || inIndentedCode)
		if !blank && !indented {
			inList = listItem.MatchString(line)
		}
		prevBlank = blank
		if inIndentedCode {
			continue
		}
		if strings.HasPrefix(trimmed, "```") || strings.HasPrefix(trimmed, "~~~") {
			fence = trimmed[:3]
			continue
		}
		// Even segments lie outside inline code spans.
		parts := strings.Split(line, "`")
		for j := 0; j < len(parts); j += 2 {
			parts[j] = windowsPath.ReplaceAllStringFunc(parts[j], func(p string) string {
				return strings.ReplaceAll(p, `\`, `\\`)
			})
		}
		lines[i] = strings.Join(parts, "`")
	}
	return strings.Join(lines, "\n")
}
