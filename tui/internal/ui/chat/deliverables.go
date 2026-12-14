// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	"archive/zip"
	"bufio"
	"encoding/xml"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"

	"github.com/amd/gaia/tui/internal/ui/theme"
)

// For knowledge work the file IS the result. A turn that wrote a workbook, a
// deck or a report ends with it named: what it is, how big, a one-line peek
// inside it, and a link that opens it. Only files changed during the turn are
// listed, so an input the agent merely mentioned never shows up as "created".

// deliverable is one file a turn produced.
type deliverable struct {
	Path string // absolute
	Size int64
	Peek string
}

// deliverableMax caps how many files the block lists; the rest are counted.
const deliverableMax = 5

// deliverableSlack forgives a filesystem clock that rounds mtimes down.
const deliverableSlack = 2 * time.Second

// deliverableExts are the file types worth calling a result.
var deliverableExts = map[string]bool{
	"xlsx": true, "xlsm": true, "xls": true, "csv": true, "tsv": true,
	"docx": true, "doc": true, "pptx": true, "ppt": true, "pdf": true,
	"md": true, "txt": true, "json": true, "html": true, "htm": true,
	"png": true, "jpg": true, "jpeg": true, "svg": true, "zip": true,
}

// openableExts are the deliverables Ctrl+F may hand to the system opener:
// documents that cannot carry code. An executable, a script, a page or a
// macro-enabled or legacy Office file the agent wrote is never launched by a
// keystroke.
var openableExts = map[string]bool{
	"xlsx": true, "csv": true, "tsv": true, "docx": true, "pptx": true, "pdf": true,
	"md": true, "txt": true, "json": true, "png": true, "jpg": true, "jpeg": true,
}

var deliverablePathRe = regexp.MustCompile(
	`(?i)(?:[a-z]:[\\/]|[\\/]|\.{1,2}[\\/]|~[\\/])?[^\s"'<>|*?,;()\[\]{}` + "`" + `]*\.(?:` +
		`xlsx|xlsm|xls|csv|tsv|docx|doc|pptx|ppt|pdf|md|txt|json|html|htm|png|jpe?g|svg|zip)\b`)

// findDeliverables lists the files this turn created or changed: the ones its
// calls wrote, and the ones its commands or its answer name — kept only if they
// exist and changed since the turn began.
func findDeliverables(work []ActivityItem, answer string, since time.Time) []deliverable {
	// What a call was asked to write is a deliverable wherever it is. A path
	// that only appears in text — a command, the answer — is model output a
	// page or an email can steer, so it is only looked at under the folder
	// GAIA started in or the user's home.
	type candidate struct {
		path    string
		written bool
	}
	var candidates []candidate
	// A file the turn only read is an input, however recently the user saved it.
	onlyRead := map[string]bool{}
	touched := map[string]bool{}
	note := func(set map[string]bool, p string) {
		if abs := resolveCandidate(p); abs != "" {
			set[strings.ToLower(abs)] = true
		}
	}
	for _, it := range work {
		if !isStep(it) || failedItem(it) {
			continue
		}
		for _, r := range it.Call.Reads {
			note(onlyRead, r)
		}
		for _, w := range it.Call.Writes {
			candidates = append(candidates, candidate{w, true})
			note(touched, w)
		}
		if c := it.Call.Command; c != "" {
			reads := onlyReadsFiles(c)
			for _, at := range commandPaths(c) {
				if reads {
					note(onlyRead, at)
					continue
				}
				candidates = append(candidates, candidate{at, false})
				note(touched, at)
			}
		}
	}
	for _, p := range deliverablePathRe.FindAllString(answer, -1) {
		candidates = append(candidates, candidate{p, false})
	}
	if len(candidates) > deliverableScan {
		candidates = candidates[:deliverableScan]
	}

	seen := map[string]bool{}
	var out []deliverable
	for _, c := range candidates {
		abs := resolveCandidate(c.path)
		if abs == "" || seen[strings.ToLower(abs)] || remotePath(abs) {
			continue
		}
		if !c.written && !underLocalRoot(abs) {
			continue
		}
		if key := strings.ToLower(abs); onlyRead[key] && !touched[key] {
			continue
		}
		seen[strings.ToLower(abs)] = true
		info, err := os.Stat(abs)
		if err != nil || !info.Mode().IsRegular() {
			continue
		}
		if !since.IsZero() && info.ModTime().Before(since.Add(-deliverableSlack)) {
			continue
		}
		if !deliverableExts[extOf(abs)] {
			continue
		}
		out = append(out, deliverable{Path: abs, Size: info.Size(), Peek: peekFile(abs)})
	}
	return out
}

// readerPrograms show or search a file and never change it.
var readerPrograms = map[string]bool{
	"cat": true, "head": true, "tail": true, "less": true, "more": true, "wc": true, "nl": true,
	"grep": true, "egrep": true, "fgrep": true, "rg": true, "file": true, "stat": true, "ls": true,
	"type": true, "sort": true, "uniq": true, "cut": true, "diff": true, "cd": true, "pwd": true,
}

var harmlessRedirectRe = regexp.MustCompile(`\d?>&\d|\d?>\s*/dev/null`)

// onlyReadsFiles reports a command that writes nothing: every part of it is a
// reader and no output is sent to a file.
func onlyReadsFiles(cmd string) bool {
	cmd = harmlessRedirectRe.ReplaceAllString(cmd, "")
	if strings.ContainsAny(cmd, ">`") || strings.Contains(cmd, "$(") {
		return false
	}
	parts := splitShell(cmd)
	if len(parts) == 0 {
		return false
	}
	for _, part := range parts {
		prog, args := program(part)
		if !readerPrograms[prog] || readerWrites(prog, args) {
			return false
		}
	}
	return true
}

// readerWrites reports a reader given a file to write: `sort -o out`, `uniq in out`.
func readerWrites(prog string, args []string) bool {
	operands := 0
	for _, a := range args {
		switch {
		case a == "--output" || strings.HasPrefix(a, "--output="):
			return prog == "sort"
		case strings.HasPrefix(a, "--"):
		case strings.HasPrefix(a, "-") && len(a) > 1:
			// A short-option cluster with o (`-o`, `-uo`, `-ofile`) names sort's output.
			if prog == "sort" && strings.ContainsRune(a[1:], 'o') {
				return true
			}
		default:
			operands++
		}
	}
	return prog == "uniq" && operands > 1
}

// commandPaths lists the paths a command names, each joined onto the folder
// the shell has moved to by the part that names it. A relative path after a
// move whose folder can't be known is dropped, so a same-named file somewhere
// else is never taken for it.
func commandPaths(cmd string) []string {
	out, _, _ := commandPathsFrom(cmd, "", true, detectShell(cmd))
	return out
}

// shellKind is the shell a command line runs in. Only cmd.exe runs a single
// & in sequence. In POSIX shells it starts the part before it in a subshell.
type shellKind uint8

const (
	shellPOSIX shellKind = iota
	shellCmd
)

// detectShell only names cmd.exe when the line itself says so. A bare & stays
// conservative, since the same line can reach sh on any platform.
func detectShell(cmd string) shellKind {
	prog, args := program(strings.TrimSpace(cmd))
	for _, a := range args {
		if wrapperFlag(prog, strings.Trim(a, `"'`)) {
			return wrapperShell(prog)
		}
	}
	return shellPOSIX
}

func wrapperShell(prog string) shellKind {
	if prog == "cmd" {
		return shellCmd
	}
	return shellPOSIX
}

type commandPart struct {
	text   string
	before string
	after  string
}

// splitCommandParts cuts commands at the separators a shell or cmd uses,
// outside quotes and inside no group. Braces and parentheses mask a group, so
// a cd in a function, a subshell or a command substitution cannot move the
// shell that runs the later parts. A |& is one pipe separator, not a pipe
// followed by a background marker.
func splitCommandParts(cmd string) []commandPart {
	var out []commandPart
	var cur strings.Builder
	pending := ""
	var quote rune
	braces, parens := 0, 0
	runes := []rune(cmd)
	flush := func(sep string) {
		seg := strings.TrimSpace(cur.String())
		cur.Reset()
		if seg == "" {
			return
		}
		out = append(out, commandPart{text: seg, before: pending, after: sep})
		pending = sep
	}
	for i := 0; i < len(runes); i++ {
		r := runes[i]
		if quote != 0 {
			cur.WriteRune(r)
			if r == quote {
				quote = 0
			}
			continue
		}
		switch r {
		case '\'', '"':
			quote = r
			cur.WriteRune(r)
		case '{':
			braces++
			cur.WriteRune(r)
		case '}':
			if braces > 0 {
				braces--
			}
			cur.WriteRune(r)
		case '(':
			parens++
			cur.WriteRune(r)
		case ')':
			if parens > 0 {
				parens--
			}
			cur.WriteRune(r)
		default:
			if braces > 0 || parens > 0 {
				cur.WriteRune(r)
				continue
			}
			switch {
			case r == '\n' || r == ';':
				flush(string(r))
			case r == '&':
				switch {
				case i+1 < len(runes) && runes[i+1] == '&':
					i++
					flush("&&")
				case (i > 0 && runes[i-1] == '>') || (i+1 < len(runes) && runes[i+1] == '>'):
					cur.WriteRune(r)
				default:
					flush("&")
				}
			case r == '|':
				switch {
				case i+1 < len(runes) && runes[i+1] == '|':
					i++
					flush("||")
				case i+1 < len(runes) && runes[i+1] == '&':
					i++
					flush("|")
				default:
					flush("|")
				}
			default:
				cur.WriteRune(r)
			}
		}
	}
	flush("")
	return out
}

// commandPathsFrom walks parts with the folder state they run in. A wrapper
// body is walked with that state but cannot move the shell around it. Heredoc
// bodies are blanked before the split, so their lines are never commands.
func commandPathsFrom(cmd, dir string, known bool, shell shellKind) ([]string, string, bool) {
	cmd = stripHeredocBodies(cmd)
	var out []string
	lastMoved := false
	for _, part := range splitCommandParts(cmd) {
		text := strings.TrimSpace(part.text)
		if isFunctionDefinition(text) {
			lastMoved = false
			continue
		}
		if strings.HasPrefix(text, "(") || strings.HasPrefix(text, "{") {
			out = append(out, anchoredPaths(text)...)
			out = append(out, pathsIn(groupTail(text), dir, known)...)
			lastMoved = false
			continue
		}
		if body, outer, bodyShell, ok := shellWrapperBody(text); ok {
			inner, _, _ := commandPathsFrom(body, dir, known, bodyShell)
			out = append(out, inner...)
			out = append(out, pathsIn(outer, dir, known)...)
			lastMoved = false
			continue
		}
		if part.before == "||" && !isExit(text) && (lastMoved || movesShell(text)) {
			known = false
		}
		if part.before == "|" || part.after == "|" {
			if movesShell(text) {
				out = append(out, anchoredPaths(text)...)
				known = false
			} else {
				out = append(out, pathsIn(text, dir, known)...)
			}
			lastMoved = false
			continue
		}
		if shell == shellPOSIX && part.after == "&" && movesShell(text) {
			// A background cd runs in a subshell. Keep paths in that part
			// under the old folder, then stop resolving relative paths.
			out = append(out, pathsIn(text, dir, known)...)
			known = false
			lastMoved = false
			continue
		}
		if next, moves := cdInto(text); moves {
			switch {
			case next == "":
				known = false
			case anchoredPath(next):
				dir, known = next, true
			default:
				dir = filepath.Join(dir, next)
			}
			out = append(out, anchoredPaths(text)...)
			lastMoved = true
			continue
		}
		out = append(out, pathsIn(text, dir, known)...)
		lastMoved = false
	}
	return out, dir, known
}

func pathsIn(text, dir string, known bool) []string {
	var out []string
	for _, p := range deliverablePathRe.FindAllString(text, -1) {
		switch {
		case anchoredPath(p):
			out = append(out, p)
		case !known:
		case dir != "" && (p[0] == '/' || p[0] == '\\'):
			// Rooted but not absolute (`\out` on Windows): not under dir.
		default:
			out = append(out, filepath.Join(dir, p))
		}
	}
	return out
}

func anchoredPaths(text string) []string {
	var out []string
	for _, p := range deliverablePathRe.FindAllString(text, -1) {
		if anchoredPath(p) {
			out = append(out, p)
		}
	}
	return out
}

func isFunctionDefinition(text string) bool {
	fields := strings.Fields(text)
	return len(fields) > 0 && (strings.EqualFold(fields[0], "function") || strings.HasSuffix(fields[0], "()"))
}

func isExit(text string) bool {
	prog, _ := program(text)
	return prog == "exit" || prog == "return" || prog == "throw"
}

func movesShell(text string) bool {
	_, moves := cdInto(text)
	return moves
}

// shellWrapperBody unwraps `bash -c '…'` and its equivalents. The body runs in
// the wrapper's shell; the outer text keeps only redirects and other paths.
func shellWrapperBody(part string) (body, outer string, shell shellKind, ok bool) {
	prog, args := program(part)
	if prog == "" {
		return "", "", shellPOSIX, false
	}
	for i, a := range args {
		if i+1 >= len(args) || !wrapperFlag(prog, strings.Trim(a, `"'`)) {
			continue
		}
		body = trimShellQuotes(strings.Join(args[i+1:], " "))
		if body == "" {
			return "", "", shellPOSIX, false
		}
		outer = ""
		if at := strings.Index(part, body); at >= 0 {
			outer = part[:at] + strings.Repeat(" ", len(body)) + part[at+len(body):]
		}
		return body, outer, wrapperShell(prog), true
	}
	return "", "", shellPOSIX, false
}

func trimShellQuotes(s string) string {
	s = strings.TrimSpace(s)
	if len(s) >= 2 && (s[0] == '\'' || s[0] == '"') && s[len(s)-1] == s[0] {
		return s[1 : len(s)-1]
	}
	return s
}

// cdInto reports whether a command part changes the shell's folder, and to
// which folder "" when that can't be read off the part.
func cdInto(part string) (string, bool) {
	prog, args := program(strings.TrimSpace(part))
	for prog == "builtin" || prog == "command" {
		if len(args) == 0 {
			return "", false
		}
		prog, args = program(strings.Join(args, " "))
	}
	switch prog {
	case "cd", "chdir", "pushd", "set-location", "sl", "push-location":
	case "popd", "pop-location":
		return "", true
	default:
		return "", false
	}
	args = dropCdOptions(args)
	if len(args) == 0 {
		if prog == "cd" {
			return "~", true
		}
		return "", true
	}
	arg := strings.TrimSpace(strings.Join(args, " "))
	if n := len(arg); n >= 2 && (arg[0] == '"' || arg[0] == '\'') && arg[n-1] == arg[0] &&
		!strings.ContainsRune(arg[1:n-1], rune(arg[0])) {
		arg = arg[1 : n-1]
	} else if strings.ContainsAny(arg, " \t\r\n\"'") {
		return "", true
	}
	if arg == "" || strings.HasPrefix(arg, "-") || strings.ContainsAny(arg, "$`*?%") ||
		(strings.HasPrefix(arg, "~") && arg != "~" && arg[1] != '/' && arg[1] != '\\') {
		return "", true
	}
	if !anchoredPath(arg) && (arg[0] == '/' || arg[0] == '\\' || (len(arg) > 1 && arg[1] == ':')) {
		// Rooted but not absolute (`\out`), or drive-relative (`D:`): not knowable.
		return "", true
	}
	return arg, true
}

func dropCdOptions(args []string) []string {
	var out []string
	for _, a := range args {
		lower := strings.ToLower(a)
		switch lower {
		case "--", "-l", "-p", "-path", "-literalpath":
			continue
		}
		if _, ok := strings.CutPrefix(lower, "-path="); ok {
			out = append(out, a[len("-path="):])
			continue
		}
		if _, ok := strings.CutPrefix(lower, "-literalpath="); ok {
			out = append(out, a[len("-literalpath="):])
			continue
		}
		out = append(out, a)
	}
	return out
}

// anchoredPath reports a path that doesn't depend on the shell's folder.
func anchoredPath(p string) bool {
	return filepath.IsAbs(p) || strings.HasPrefix(p, "~") ||
		(len(p) > 2 && p[1] == ':' && (p[2] == '\\' || p[2] == '/'))
}

// stripHeredocBodies blanks heredoc bodies so their lines are never read as
// shell commands. An unterminated heredoc drops the rest of the text, which is
// the conservative result.
func stripHeredocBodies(cmd string) string {
	lines := strings.Split(cmd, "\n")
	remaining := []string{}
	out := make([]string, 0, len(lines))
	for _, raw := range lines {
		line := strings.TrimSuffix(raw, "\r")
		if len(remaining) > 0 {
			out = append(out, "")
			end := strings.TrimLeft(line, "\t ")
			for i := 0; i < len(remaining); {
				if end == remaining[i] {
					remaining = append(remaining[:i], remaining[i+1:]...)
					continue
				}
				i++
			}
			continue
		}
		out = append(out, line)
		remaining = append(remaining, heredocDelimiters(line)...)
	}
	return strings.Join(out, "\n")
}

// heredocDelimiters reads <<WORD, <<'WORD', <<"WORD" and <<-WORD outside
// quotes and groups. A here-string (<<<) is not a heredoc.
func heredocDelimiters(line string) []string {
	runes := []rune(line)
	var delims []string
	var quote rune
	braces, parens := 0, 0
	for i := 0; i < len(runes); i++ {
		r := runes[i]
		if quote != 0 {
			if r == quote {
				quote = 0
			}
			continue
		}
		switch r {
		case '\'', '"', '`':
			quote = r
		case '{':
			braces++
		case '}':
			if braces > 0 {
				braces--
			}
		case '(':
			parens++
		case ')':
			if parens > 0 {
				parens--
			}
		case '<':
			if braces > 0 || parens > 0 || i+1 >= len(runes) || runes[i+1] != '<' {
				continue
			}
			if i+2 < len(runes) && runes[i+2] == '<' {
				i += 2
				continue
			}
			i += 2
			if i < len(runes) && runes[i] == '-' {
				i++
			}
			if i >= len(runes) {
				break
			}
			var delim strings.Builder
			if q := runes[i]; q == '\'' || q == '"' || q == '`' {
				i++
				for i < len(runes) && runes[i] != q {
					delim.WriteRune(runes[i])
					i++
				}
			} else {
				for i < len(runes) && !heredocWordEnd(runes[i]) {
					if runes[i] == '\\' && i+1 < len(runes) {
						i++
					}
					delim.WriteRune(runes[i])
					i++
				}
			}
			if delim.Len() > 0 {
				delims = append(delims, delim.String())
			}
		}
	}
	return delims
}

func heredocWordEnd(r rune) bool {
	return strings.ContainsRune(" \t\r;|&<>(){}", r)
}

// groupTail returns the text after a parenthesised or braced group. The group
// cannot move the outer shell, but a redirect after it still belongs to the
// outer command.
func groupTail(text string) string {
	runes := []rune(text)
	if len(runes) == 0 || (runes[0] != '(' && runes[0] != '{') {
		return ""
	}
	open, close := runes[0], rune(')')
	if open == '{' {
		close = '}'
	}
	depth := 0
	var quote rune
	for i, r := range runes {
		if quote != 0 {
			if r == quote {
				quote = 0
			}
			continue
		}
		switch r {
		case '\'', '"', '`':
			quote = r
		case open:
			depth++
		case close:
			depth--
			if depth == 0 {
				return string(runes[i+1:])
			}
		}
	}
	return ""
}

// deliverableScan bounds how many candidate paths one turn may stat.
const deliverableScan = 40

// remotePath reports a UNC, device or network path. Statting one can block on
// the network, and a path the model named should never make the TUI reach out.
func remotePath(p string) bool {
	return strings.HasPrefix(p, `\\`) || strings.HasPrefix(p, "//")
}

// underLocalRoot reports whether p sits under the folder GAIA started in or the
// user's home folder.
func underLocalRoot(p string) bool {
	for _, root := range []string{pathBase, homeDir} {
		if root == "" {
			continue
		}
		if rel, err := filepath.Rel(root, p); err == nil && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator)) && !filepath.IsAbs(rel) {
			return true
		}
	}
	return false
}

func resolveCandidate(p string) string {
	p = strings.Trim(strings.TrimSpace(p), "`'\".,:;")
	if p == "" {
		return ""
	}
	if strings.HasPrefix(p, "~") && homeDir != "" {
		p = filepath.Join(homeDir, p[1:])
	}
	if !filepath.IsAbs(p) && !(runtime.GOOS == "windows" && len(p) > 2 && p[1] == ':') {
		if pathBase == "" {
			return ""
		}
		p = filepath.Join(pathBase, p)
	}
	return filepath.Clean(p)
}

func extOf(p string) string {
	return strings.ToLower(strings.TrimPrefix(filepath.Ext(p), "."))
}

var (
	deliverableLabelStyle = lipgloss.NewStyle().Foreground(theme.Dim)
	deliverableNameStyle  = lipgloss.NewStyle().Foreground(theme.Text).Bold(true)
)

// renderDeliverables is the "Created" block under an answer.
func (m ChatModel) renderDeliverables(ds []deliverable) []string {
	if len(ds) == 0 {
		return nil
	}
	width := max(m.width-6, 16)
	lines := []string{"  " + deliverableLabelStyle.Render("Created")}
	nameW := 0
	for _, d := range ds[:min(len(ds), deliverableMax)] {
		nameW = max(nameW, displayWidth(clean(filepath.Base(d.Path))))
	}
	nameW = min(nameW, width/2)
	for i, d := range ds {
		if i == deliverableMax {
			lines = append(lines, "    "+foldLineStyle.Render(fmt.Sprintf("… %d more %s", len(ds)-i, pluralize("files", len(ds)-i))))
			break
		}
		name := clean(filepath.Base(d.Path))
		meta := []string{humanSize(d.Size)}
		if d.Peek != "" {
			meta = append(meta, d.Peek)
		}
		if dir := filepath.Dir(d.Path); !strings.EqualFold(dir, pathBase) {
			meta = append(meta, shortenPath(clean(dir)))
		}
		name = truncateRunes(name, nameW)
		pad := strings.Repeat(" ", max(nameW-displayWidth(name), 0))
		metaText := truncateRunes(strings.Join(meta, " · "), max(width-nameW-2, 1))
		lines = append(lines, "    "+fileLink(d.Path, deliverableNameStyle.Render(name))+pad+"  "+activityStyle.Render(metaText))
	}
	return lines
}

// fileLink wraps styled text in an OSC 8 link to path, so a terminal that
// supports it opens the file on click. Zero-width: column math is unchanged.
func fileLink(path, text string) string {
	u := url.URL{Scheme: "file", Path: filepath.ToSlash(path)}
	if !strings.HasPrefix(u.Path, "/") {
		u.Path = "/" + u.Path
	}
	return osc8Prefix + u.String() + osc8Sep + text + osc8Close
}

func humanSize(n int64) string {
	switch {
	case n < 1024:
		return fmt.Sprintf("%d B", n)
	case n < 1024*1024:
		return fmt.Sprintf("%d KB", (n+512)/1024)
	}
	return fmt.Sprintf("%.1f MB", float64(n)/(1024*1024))
}

// --- peeking inside ----------------------------------------------------------

// peekMaxBytes bounds how much of any one file a peek reads.
const peekMaxBytes = 8 << 20

// peekFile is a one-line look inside a deliverable, or "" when there is nothing
// cheap and certain to say.
func peekFile(path string) string {
	switch extOf(path) {
	case "xlsx", "xlsm":
		return peekWorkbook(path)
	case "pptx":
		return peekDeck(path)
	case "docx":
		if n := zipWords(path, "word/document.xml"); n > 0 {
			return countNoun(n, "word")
		}
	case "md", "txt":
		if n := textWords(path); n > 0 {
			return countNoun(n, "word")
		}
	case "csv", "tsv":
		if n := textLines(path); n > 1 {
			return countNoun(n-1, "row")
		}
	}
	return ""
}

func openZip(path string) (*zip.ReadCloser, bool) {
	info, err := os.Stat(path)
	if err != nil || info.Size() > 256<<20 {
		return nil, false
	}
	z, err := zip.OpenReader(path)
	if err != nil {
		return nil, false
	}
	return z, true
}

func zipEntry(z *zip.ReadCloser, name string) io.ReadCloser {
	for _, f := range z.File {
		if f.Name == name {
			r, err := f.Open()
			if err != nil {
				return nil
			}
			return r
		}
	}
	return nil
}

// peekWorkbook: "3 sheets: Register (8 rows), Clauses (64 rows), Summary".
func peekWorkbook(path string) string {
	z, ok := openZip(path)
	if !ok {
		return ""
	}
	defer z.Close()

	type sheet struct{ name, target string }
	var sheets []sheet
	if r := zipEntry(z, "xl/workbook.xml"); r != nil {
		dec := xml.NewDecoder(io.LimitReader(r, peekMaxBytes))
		for {
			tok, err := dec.Token()
			if err != nil {
				break
			}
			if se, ok := tok.(xml.StartElement); ok && se.Name.Local == "sheet" {
				var s sheet
				for _, a := range se.Attr {
					switch {
					case a.Name.Local == "name":
						s.name = a.Value
					case a.Name.Local == "id":
						s.target = a.Value
					}
				}
				sheets = append(sheets, s)
			}
		}
		r.Close()
	}
	if len(sheets) == 0 {
		return ""
	}
	targets := map[string]string{}
	if r := zipEntry(z, "xl/_rels/workbook.xml.rels"); r != nil {
		dec := xml.NewDecoder(io.LimitReader(r, peekMaxBytes))
		for {
			tok, err := dec.Token()
			if err != nil {
				break
			}
			if se, ok := tok.(xml.StartElement); ok && se.Name.Local == "Relationship" {
				var id, target string
				for _, a := range se.Attr {
					switch a.Name.Local {
					case "Id":
						id = a.Value
					case "Target":
						target = a.Value
					}
				}
				targets[id] = strings.TrimPrefix(strings.TrimPrefix(target, "/xl/"), "/")
			}
		}
		r.Close()
	}
	var parts []string
	for i, s := range sheets {
		if i == 3 {
			parts = append(parts, fmt.Sprintf("+%d more", len(sheets)-3))
			break
		}
		label := clean(s.name)
		if t := targets[s.target]; t != "" {
			if rows := sheetRows(z, "xl/"+strings.TrimPrefix(t, "xl/")); rows > 0 {
				label += " (" + countNoun(rows, "row") + ")"
			}
		}
		parts = append(parts, label)
	}
	return countNoun(len(sheets), "sheet") + ": " + strings.Join(parts, ", ")
}

// sheetRows reads a worksheet's declared extent (<dimension ref="A1:H1205">),
// which every writer puts at the top, so only the head of the sheet is read.
func sheetRows(z *zip.ReadCloser, name string) int {
	r := zipEntry(z, name)
	if r == nil {
		return 0
	}
	defer r.Close()
	dec := xml.NewDecoder(io.LimitReader(r, 64<<10))
	for {
		tok, err := dec.Token()
		if err != nil {
			return 0
		}
		se, ok := tok.(xml.StartElement)
		if !ok {
			continue
		}
		switch se.Name.Local {
		case "dimension":
			for _, a := range se.Attr {
				if a.Name.Local == "ref" {
					return lastRow(a.Value)
				}
			}
			return 0
		case "sheetData":
			return 0
		}
	}
}

var cellRowRe = regexp.MustCompile(`(\d+)$`)

func lastRow(ref string) int {
	parts := strings.Split(ref, ":")
	m := cellRowRe.FindStringSubmatch(parts[len(parts)-1])
	if m == nil {
		return 0
	}
	n, _ := strconv.Atoi(m[1])
	return n
}

var slideRe = regexp.MustCompile(`^ppt/slides/slide\d+\.xml$`)

func peekDeck(path string) string {
	z, ok := openZip(path)
	if !ok {
		return ""
	}
	defer z.Close()
	n := 0
	for _, f := range z.File {
		if slideRe.MatchString(f.Name) {
			n++
		}
	}
	if n == 0 {
		return ""
	}
	return countNoun(n, "slide")
}

// zipWords counts the words in a docx body's text runs.
func zipWords(path, entry string) int {
	z, ok := openZip(path)
	if !ok {
		return 0
	}
	defer z.Close()
	r := zipEntry(z, entry)
	if r == nil {
		return 0
	}
	defer r.Close()
	dec := xml.NewDecoder(io.LimitReader(r, peekMaxBytes))
	words, inText := 0, false
	for {
		tok, err := dec.Token()
		if err != nil {
			return words
		}
		switch t := tok.(type) {
		case xml.StartElement:
			inText = t.Name.Local == "t"
		case xml.EndElement:
			inText = false
		case xml.CharData:
			if inText {
				words += len(strings.Fields(string(t)))
			}
		}
	}
}

func textWords(path string) int {
	f, err := os.Open(path) // #nosec G304 -- a file this turn wrote, peeked to describe it
	if err != nil {
		return 0
	}
	defer f.Close()
	sc := bufio.NewScanner(io.LimitReader(f, peekMaxBytes))
	sc.Split(bufio.ScanWords)
	n := 0
	for sc.Scan() {
		n++
	}
	return n
}

func textLines(path string) int {
	f, err := os.Open(path) // #nosec G304 -- a file this turn wrote, peeked to describe it
	if err != nil {
		return 0
	}
	defer f.Close()
	sc := bufio.NewScanner(io.LimitReader(f, peekMaxBytes))
	sc.Buffer(make([]byte, 64<<10), 1<<20)
	n := 0
	for sc.Scan() {
		n++
	}
	return n
}

// --- opening -----------------------------------------------------------------

// newerDeliverable is the newest created document, unless a generated media
// card came after it: Ctrl+F opens whichever a turn made last.
func (m ChatModel) newerDeliverable() (deliverable, bool) {
	for i := len(m.messages) - 1; i >= 0; i-- {
		if _, ok := mediaCandidate(m.messages[i]); ok {
			return deliverable{}, false
		}
		for _, d := range m.messages[i].Deliverables {
			if openableExts[extOf(d.Path)] {
				return d, true
			}
		}
	}
	return deliverable{}, false
}

type fileOpenResultMsg struct {
	path string
	err  error
}

// openFile hands a deliverable to the platform's opener. Documents only — see
// openableExts — and only a path this session saw a turn produce. It refuses
// the same sessions and paths the media opener does.
func openFile(path string) tea.Cmd {
	return func() tea.Msg {
		if !openableExts[extOf(path)] {
			return fileOpenResultMsg{path: path, err: fmt.Errorf("only documents open from here")}
		}
		if remoteSession() {
			return fileOpenResultMsg{path: path, err: fmt.Errorf("opening local files is unavailable over SSH; use the displayed path")}
		}
		if isRemoteOrDevicePath(path) || hasStreamOrExpansion(path) {
			return fileOpenResultMsg{path: path, err: fmt.Errorf("this path can't be opened from here")}
		}
		var cmd *exec.Cmd
		switch runtime.GOOS {
		case "darwin":
			cmd = exec.Command("open", path)
		case "windows":
			cmd = exec.Command("rundll32", "url.dll,FileProtocolHandler", path)
		default:
			cmd = exec.Command("xdg-open", path)
		}
		if err := cmd.Start(); err != nil {
			return fileOpenResultMsg{path: path, err: err}
		}
		go func() { _ = cmd.Wait() }()
		return fileOpenResultMsg{path: path}
	}
}
