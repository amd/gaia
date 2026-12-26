# Vendored dependencies

Patched copies of upstream modules, wired in with `replace` in `tui/go.mod`.
Each one exists because the upstream bug reaches the screen and the project
has no maintained release that fixes it. Drop the copy and its `replace` line
as soon as upstream ships the fix.

| Module | Version | Patch | Why |
|---|---|---|---|
| `github.com/muesli/reflow` | v0.3.0 | `wordwrap/wordwrap.go`: the hyphen breakpoint is counted toward the line length | Glamour wraps every paragraph with this writer. Upstream wrote a `-` without counting it, so each hyphen made a line one column over its limit; glamour then re-wrapped the over-long line and stranded words on short rows ("python -" / "m" / "pytest"). |
| `github.com/charmbracelet/bubbletea` | v1.3.10 | `key_windows.go`: Ctrl+Backspace reports `ctrl+h` and Ctrl+Delete reports a new `KeyCtrlDelete`; `key.go`: adds `KeyCtrlDelete` (`ctrl+delete`) and maps `ESC[3;5~` / `ESC[3;7~` to it | The Windows console reader dropped the Ctrl state on Backspace and Delete, so Ctrl+Backspace and Ctrl+Delete deleted one character in the composer instead of a word (#5084). v1 has no Ctrl+Delete key at all on any OS. The Windows reader also changes mouse mode in place when opening overlays, preventing a second reader from scrambling fast input in the command palette. Patched lines are marked `GAIA patch`. Upstream's own key tests pass against the copy. |
| `github.com/charmbracelet/bubbletea` | v1.3.10 | `key_runs.go` (new) and `key_windows.go`: a read takes up to 2,048 console events, and 32 or more plain characters in a row become one key message; the two halves of an emoji are joined | A Windows console delivers a paste as one key event per character, and the app updates and redraws for each: 35,000 characters took 40 to 56 seconds. |
| `github.com/charmbracelet/bubbletea` | v1.3.10 | `inputreader_windows.go`, `key_windows.go`, `key_console_vt.go` and `key_sequences.go`: keep VT input enabled and pass UTF-16 console input through the shared key, mouse and paste parser across reads | Without VT input ConPTY strips the paste markers and every line break sends a separate message (#11191). |
| `github.com/charmbracelet/bubbles/textarea` | v1.0.1 | Its own module, `third_party/textarea`, so the rest of `bubbles` stays upstream. `textarea.go`: no 10,000-line cap, only the rows on screen are styled, and drawing scrolls to the cursor. `wrap.go` (new): wrapping without re-measuring each rune, and a cache sized to the text | Upstream drops every line past 10,000 without a word, and one keystroke took about 64 ms with 100,000 characters in the composer (5 ms now). Drawn output matches upstream's in a randomised comparison; its own tests pass except `TestVerticalScrolling`, which scrolls the cursor out of view. |
