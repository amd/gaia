---
name: reviewing-agent-ui
description: Review the Agent UI by looking at it, in English first, on the real desktop app when it matters. Use before calling any change to src/gaia/apps/webui, the Electron shell, or user-facing backend strings done, and when asked to test, polish or check the UI. Covers which screens to open, what to look for in each UI language, the automated checks, and the false passes that let visible bugs ship.
---

# Reviewing the Agent UI

**Green tests and an empty overflow list are not a review.** Open the screen, read
the screenshot, and name what looks wrong before you say it's fine. Arabic layout
bugs once shipped past 2,100 passing tests and a DOM audit because nobody looked: the
audit only asked two questions, and the bugs were answers to questions it never asked.

**Trust is the first thing to check:** can the user see what GAIA is doing, stay in
control, and rely on it ([Core Principles](../../../CLAUDE.md#core-principles-earn-the-users-trust))? Compare the screen before and after.
Every option, status and keyboard path must still be there and easy to find. A cleaner
screen that lost a control fails the review. With a local model, no dollar amount shows.

Testing a whole release or RC rather than one change? Use the
`testing-agent-ui-release` skill; it runs this review on every screen it touches.

A change users can see also needs its user guide section: see the
`maintaining-agent-ui-guide` skill.

## 1. Run the checks

```bash
cd src/gaia/apps/webui
npm test            # components
npm run test:rtl    # right-to-left layout rules, no baselines, runs in CI
npm run test:visual # pixel baselines, Windows, local only
npm run perf        # every click's time to its result, and a 400-chat, 160-message profile; local only
```

`perf` times real clicks and keystrokes with the CPU slowed 4× and writes
`visual/perf-results/<PERF_LABEL>.json`. Timings swing with machine load, so compare
two builds in alternating runs (`PERF_DIST=<other dist>` serves another build), never
one run against an old number.

`test:rtl` lives in `visual/rtl.visual.ts`. **When a review finds a bug it missed, add
the rule there first and watch it fail**, then fix the bug. **Every top-level screen,
dialog and popover has a scene there**: it only audits what it opens, so the Memory
dashboard, Scheduled tasks and the model-status popover shipped entirely in English
(#6590, #6591, #6585). Set `GAIA_VISUAL_CHROMIUM` to a Chrome or Edge binary to skip
downloading Chromium.

`npm test` also runs `src/gaia/apps/webui/src/i18n/__tests__/hardcodedText.test.ts`,
which fails when a component gains English written straight into JSX (text, `title`,
`placeholder`, `aria-label`, `alt`), including both arms of a ternary, the text after
`&&` or `||`, and template strings. Put the text through `useT`. When you translate
strings, lower the baseline (`UPDATE_I18N_BASELINE=1 npx vitest run hardcodedText`);
raise it only for text that stays English in every language, and say why in the PR. It
can't see strings built in variables or helpers, or sent by the backend, so those still
need the screenshot.

**Every option on a screen must be one GAIA has proven.** A backend, device, model or
setting the user can pick is a promise; list only what passed evals on that hardware
and the setup journey, never what the server merely reports it can run. See
[Offer users only what GAIA has proven](../../../CLAUDE.md#important-offer-users-only-what-gaia-has-proven).

## 2. Look at every screen you touched, in English

**English is the primary language.** Take a screenshot with real data, then open the
image and read it. Cover the states, not just the happy one:

- empty, loading, running, failed and long content
- a long filename, a long English model name, a 7-document library
- an open modal over a banner
- light and dark
- phone width (390 px)

## 3. Other languages, when the change calls for it

The UI ships English, German, Spanish (Latin America), Brazilian Portuguese and Arabic
(`src/gaia/apps/webui/src/i18n/locales/`). English comes first; the other four share a lower priority, and
Arabic is not ahead of the rest. An ordinary fix needs no screenshots in any of them.
Switch language in Settings → General and look by hand only when the change adds or
reworks translations, touches layout direction (`dir`, logical CSS, `<bdi>`), or adds
a new screen. Pick the language the change risks:

- **German** for length: its labels and buttons often run much longer than English, so check
  for clipped buttons, wrapped tabs and truncated menu items.
- **Spanish and Portuguese** for the same overflow, plus no English left behind.
- **Arabic** for direction, the only right-to-left language. `npm run test:rtl` checks
  it on every scene in CI. When you look at it by hand:

| Check | Wrong looks like |
|---|---|
| Latin names sit on the label's edge | A filename floating mid-row (`dir="auto"` flips `start`) |
| Latin names truncate at their end | `...en3.6 35B A3B` instead of `Qwen3.6 35B ...` |
| Numbers keep their units | `MB 9.7`; wrap sizes in `<bdi dir="ltr">` |
| English sentences keep their punctuation | `.GAIA stays in the tray`; the string needs `dir="auto"` or translating |
| Icons have a gap and mirror when directional | Icon touching text; an arrow pointing the wrong way |
| Nothing is hard-coded English | A string outside `useT`, including text from the backend |
| Padding and position use logical properties | `margin-left` left behind in a component |
| Window controls blend in | A pale block over the sidebar, or bright controls beside a dim modal |
| Text is slim, and what matters still stands out | A plain label, row or button heavier than 400; or an unread chat, the selected row or a page title that no longer differs from the text beside it |
| The English in brackets is quiet | Same size or weight as the Arabic; check a dark palette too, where primary buttons are mid-tone |

The mirror bites in English: a `dir="auto"` label holding an Arabic filename sits at
the far right of its row unless it is pinned left. Check the English UI with an
Arabic-named file too.

Backend strings are a real source of leftover English in every language: banners, step lines,
chat titles and error messages. Check them, not just the labels in the locale file.

## 4. Use the real app when the shell is involved

The browser preview has no window controls, tray, native dialogs or installer. Anything
touching those needs the packaged app, and a page screenshot won't show the native
controls either, so capture the desktop or ask the person to confirm them.

To test a build without touching the user's install:

1. Download the `windows-installer` and `gaia-wheel` artifacts from the release branch's
   `build-installers.yml` run, and `gaia-agent-win32-x64` from `build_gaiapy.yml`.
2. Unpack the installer into a scratch folder, and point `USERPROFILE`, `HOME`, `APPDATA`
   and `LOCALAPPDATA` at an empty profile.
3. Set `GAIA_LOCAL_WHEEL` to the wheel and launch `gaia-ui.exe --remote-debugging-port=9333`.
4. Attach with Playwright's `connectOverCDP`.

**Never put a test window in front of the person without saying so, and never call
something tested in the real app when the run was a browser preview.**

## 5. Report what you saw

List the screens and states you looked at, which languages you looked at, and whether
it was the browser preview or the packaged app. Say what you didn't look at. If the person spots
a bug you passed, treat it as a gap in this checklist or in `test:rtl` and close it in
the same change.
