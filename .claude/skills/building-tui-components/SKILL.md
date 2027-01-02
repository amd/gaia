---
name: building-tui-components
description: Use before changing Go code in the GAIA TUI (tui/) — adding or extending a screen, panel, modal, overlay, slash command, key binding, timer or message type. Covers where state lives, where a new modal goes, publishing it to the control API, sanitizing untrusted text, and which tests to write. For running, driving or debugging a built TUI, use driving-the-tui instead.
---

# Building TUI components

This is for writing `tui/` code. To run the result and see it work, use
[driving-the-tui](../driving-the-tui/SKILL.md). For the process layout, building
and the full control API, see the
[TUI developer manual](../../../docs/reference/tui-dev.mdx).

Each claim cites the line that proves it. If a line has moved, search for the
name beside it, and fix the citation in the same PR.

## What it is

- **Go and Bubble Tea** (`tui/go.mod:10`), from a patched copy in this repo
  (`tui/go.mod:56`). State changes only in `Update`, and `View` draws it.
- **`FlagshipModel` is the root** (`tui/internal/ui/root/model.go:49`): splash,
  readiness gate, then chat. Some comments still call it `RootModel`.
- **`ChatModel` holds the conversation** and most panels
  (`tui/internal/ui/chat/model.go:148`).
- **Screens talk through messages.** A child returns a `tea.Msg` and the parent
  handles it: `chat.OpenSessionsMsg` opens the sessions list
  (`tui/internal/ui/root/model.go:524`). Don't add an event bus, or channels
  between screens.
- **`internal/event` is not UI events.** It parses what the agent sends
  (`tui/internal/event/canonical.go:3-7`). Don't put UI message types there.
  `internal/ui/status` is only a message shape for "how did this check turn out"
  (`tui/internal/ui/status/status.go:1-6`).

## Where a new modal goes

**A field on the model that uses it, never a wrapper around the root.** Copy
`developerPanel`, the simplest full example:

1. Its own package with `Init`/`Update`/`View` and a `ClosedMsg`
   (`tui/internal/ui/developer/model.go:22`).
2. A pointer on `ChatModel`, nil when closed (`tui/internal/ui/chat/model.go:173`).
3. Opened by its slash command (`tui/internal/ui/chat/model.go:2012-2015`).
4. Updated before the chat's own message switch, resizes included
   (`tui/internal/ui/chat/model.go:919-933`).
5. Drawn instead of the chat (`tui/internal/ui/chat/model.go:3633-3635`).
6. **Named in `ControlSnapshot`** (`tui/internal/ui/chat/introspect.go:34-36`).
   See the next section.
7. Added to `Idle()` (`tui/internal/ui/chat/introspect.go:102-105`) and to the
   check that holds queued messages (`tui/internal/ui/chat/model.go:823-827`).
   Without these, Enter can answer a question the panel hides, or a queued
   message is sent behind it.
8. A test like `TestDeveloperCommandOpensTheDeveloperScreen`
   (`tui/internal/ui/chat/developerpanel_test.go:14`).

**Chat or root?** Use the chat unless the modal replaces the chat or works
before it opens. `gaia-cli chat --subprocess` runs `ChatModel` with no root
around it (`tui/internal/ui/app.go:203`), so a root-only modal doesn't exist
there. Help broke that way once, which is why `HelpState` is shared by both
(`tui/internal/ui/components/helpstate.go:12-17`).

**While open, `developerPanel` receives almost every message**, including
results the chat was waiting for. If chat work can finish while your panel is
open, pass on only the panel's own messages, as `modelSetup` does
(`tui/internal/ui/chat/modelsetup.go:130-132`).

**Why no wrapper.** The control API finds the model's state with a type
assertion (`tui/internal/control/state.go:427-432`). A wrapper without
`ControlSnapshot` fails it with no error, and every status says
`view: "unknown"`. The two wrappers that exist do whole-program jobs: `Recorder`
(`tui/internal/control/state.go:366`) and `repaintOnResize`, which has to
forward the snapshot (`tui/internal/ui/repaint.go:51-56`).

## A new slash command or key

A command is named in several places. For one handled in `submit`'s
`switch query` (`tui/internal/ui/chat/model.go:1982`), tests fail if you miss one
of the first three, or skip the script in the last. A command that takes
free-form arguments is dispatched before that switch, where those tests can't see
it. Add it to every place by hand, and to `seen` in
`TestPaletteListsEverySubmitCommand` (`tui/internal/ui/chat/palette_test.go:338`):

- `paletteCommands` (`tui/internal/ui/chat/palette.go:34`).
- `chatHelpText` (`tui/internal/ui/components/helpoverlay.go:289`), and
  `commandText` in its test
  (`tui/internal/ui/components/helpoverlay_test.go:183`).
- `worksOnGaiacpp` (`tui/internal/ui/chat/commandgate_test.go:49`).
- `availableCommandSet`, if only the flagship has it
  (`tui/internal/ui/chat/availability.go:87`).
- The command table in the user guide (`docs/guides/tui.mdx:844`). GAIA's own
  help is generated from that guide (`util/build_app_help.py:66`), so then run
  `python util/build_app_help.py` and commit what it changes.

The full palette has to fit the 160x40 window in
`TestPaletteShowsDescriptionsWholeAndAligned`
(`tui/internal/ui/chat/palette_test.go:500`). If your command pushes the last
one out, make that window taller.

A new key in the chat's `handleKey` needs `chatHelpText` and the guide too, and a
row in `keyBindingText` (`tui/internal/ui/components/helpoverlay_test.go:151`).

## Publish it to the control API

Set `Snapshot.Overlay` (`tui/internal/control/state.go:22`) while the modal is
open. `driving-the-tui` and the TUI's MCP server
(`src/gaia/mcp/servers/tui_mcp.py:446`) read it, and `POST /wait` can match only
`view`, `agent`, `overlay`, `blocker` and `streaming`
(`tui/internal/control/server.go:1048-1054`). Without it, a script has to match
screen text.

- The root copies the chat's overlay (`tui/internal/ui/root/introspect.go:46`),
  so a chat modal sets it in one place.
- Root state overrides it. `help`, `halt` and `provider` are set in that order
  and the last one that applies wins (`tui/internal/ui/root/introspect.go:54-72`).
- A new top-level view needs its own `case` in that function's switch, or it
  reports `unknown` (`tui/internal/ui/root/introspect.go:15-17`).
- Don't copy the approval prompt or the agent's questions here. The chat's
  `ControlSnapshot` sets no overlay for them
  (`tui/internal/ui/chat/introspect.go:28-39`).

## Rules that prevent real bugs

**A timer never picks the risky answer.** For every `tea.Tick`, ask what happens
if the user does nothing.

- An approval prompt that expires is denied
  (`tui/internal/ui/components/confirmation.go:405-406`).
- The readiness gate continues by itself only past rows marked
  `DispositionNotify`. Any other unproven row holds, including one nobody
  classified (`tui/internal/ui/preflight/report.go:372-381`).
- The handler checks that the tick still applies, because one already in flight
  can't be cancelled (`tui/internal/ui/preflight/model.go:631-637`).

**A zero value never means "fine".** `StatePending` is zero and `StateUnknown`
is documented as not a pass (`tui/internal/ui/preflight/report.go:64-71`).
`status.LevelUnset` follows the same rule
(`tui/internal/ui/status/status.go:11-19`).

**Clean text you didn't write, before styling it.** Agent, daemon and Lemonade
text can carry escape codes. Use `textutil.SanitizeTerminal`
(`tui/internal/textutil/terminal.go:8-18`). `textutil.Wrap` and
`textutil.Truncate` only measure and cut, they don't clean
(`tui/internal/textutil/textutil.go:47`, `tui/internal/textutil/truncate.go:19`).

**Colours come from `internal/ui/theme`.** A colour literal anywhere else fails
`TestColourReachesTheTerminalThroughARoleNeverALiteral`
(`tui/internal/ui/theme/literals_test.go:680`).

**A `tea.Cmd` can't be inspected.** It is a `func() Msg`
(`tui/third_party/bubbletea/tea.go:65`): it compares only to nil, and
`tea.Batch` promises no order (`tui/third_party/bubbletea/commands.go:7`). So
nothing can filter another screen's commands. Decide in `Update`, when the
message arrives.

## Tests

There is no `teatest`. Use what is here:

| To test | Copy |
|---|---|
| Unexported state or messages | A same-package test, such as `tui/internal/ui/chat/developerpanel_test.go:14` |
| Several screens through the root | `send` and `pump` on `rootDriver` (`tui/test/preflight_gate_test.go:290-307`) |
| Text on screen | `ansi.Strip` the `View`. If it can wrap, also `flatten` it (`tui/test/oneshot_readiness_test.go:51`) |
| A whole chat frame | Golden frames (`tui/internal/ui/chat/frames_test.go:22-29`). Rewrite with `-update` and review the diff |
| "No timer was started" | Send the tick yourself, and run the command under a short deadline (`tui/internal/ui/preflight/model_test.go:417-437`) |
| A wrapper or the control server | The fake model from `newTestModel` (`tui/internal/control/server_test.go:30`) |

```bash
cd tui && go test ./internal/ui/... ./internal/control/... ./test/... && go vet ./...
```

## Prove it in the real program

No test calls `run()`, which builds the program with fixed options
(`tui/internal/ui/app.go:252`, `tui/internal/ui/app.go:311`). Passing tests
don't show that a change works in the real binary. Build it with `make build`
(`tui/Makefile:13`), then follow
[driving-the-tui](../driving-the-tui/SKILL.md): open your modal, wait on
`{"state": {"overlay": "<name>"}}`, read the screen, close it, and check that
the chat takes keys again.

**New keys need a Windows check.** Releases cover six targets
(`tui/Makefile:97-102`), and Windows reads its console through separate code
(`tui/third_party/bubbletea/key_windows.go:1`) that needed patches for
Ctrl+Backspace and paste (`tui/third_party/README.md:11-13`). If you have no
Windows machine, say so in the PR.
