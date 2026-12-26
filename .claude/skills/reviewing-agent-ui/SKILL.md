---
name: reviewing-agent-ui
description: Review and improve the Agent UI by looking at it, in English first, on the real desktop app when it matters, for bugs, clutter, colour, motion and small automatic delights. Use before calling any change to src/gaia/apps/webui, the Electron shell, or user-facing backend strings done, and when asked to test, polish, design or check the UI. Covers which screens to open, what to look for in each UI language, the automated checks, and the false passes that let visible bugs ship.
---

# Reviewing the Agent UI

**Green tests and an empty overflow list are not a review.** Open the screen, read
the screenshot, and name what looks wrong before you say it's fine. Arabic layout
bugs once shipped past 2,100 passing tests and a DOM audit because nobody looked: the
audit only asked two questions, and the bugs were answers to questions it never asked.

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

### Clutter and motion

A screen with no bugs can still be tiring. For every screen you open, ask:

- **What repeats?** Three or more alike (files, steps, prompts) become one group with a
  count, which opens on click. Try the screen with 8 and 30 items, not one.
- **What is always shown but rarely used?** Move it behind the thing it belongs to.
  Never hide safety, cost or whether a message goes to the cloud.
- **Can two rows be told apart?** Same-named chats or files need something that differs.
- **Does movement explain something?** Items fan out from the group they came from, in
  under about 300 ms, and not at all with reduced motion. Movement for show is clutter.

### Colour that means something

- **Status is a shape, a colour and a word:** blue working, amber needs you, green ready,
  red failed. Colour is never the only signal, and a finished, read item goes quiet.
- **Each place has its own hue**, as a two-tone icon: outline in the hue, the same hue
  faint inside. People find things by colour and shape before they read.
- **Show the thing, not a picture of a file:** a small real preview, joined to what made
  it by a thin line. Two-line rows: a strong title, then a quiet line saying what is
  going on.
- Take hues from the shared tokens, at 4.5:1 for text and 3:1 for icons on every palette.

### Taste: minimal, not bland

**Never remove or bury a control to make a screen calmer.** GAIA earns trust by showing
what it does, leaving the person in charge, and working every time. Put a before and
after table of every control in the PR. Group rare ones under a menu that names them;
keep the model, Light / Balanced / Full, permissions and context readings in view. The
animated eyes stay: improve them, don't replace them.

v0.28.2 was minimal and still looked flat: the sidebar differed from the page by 1.04:1
and cards by 1.12:1, every surface was the same brown, and one accent did all the work.

- **Measure the layers.** Ground, raised and selected must be told apart at a glance.
  Read the tokens' contrast against the page instead of trusting your eye on a good screen.
- **Separate by fill, and outline only what can be used:** fields, buttons, focus. No
  boxes inside boxes.
- **About 95% neutral, 5% colour,** and at most three hues in the conversation at once.
  Colour goes on place icons, status, links and the one main action. Never on headings,
  large fills or borders for decoration. If nobody would miss a colour, remove it.
- **Squint, then go grey.** Blurred, the layers and the next step are still clear. In
  greyscale, nothing is lost.

### Text and Markdown

A person found v0.28.2's text "too clustered and thick". Read one long answer with a
table, a list, code and a file path, on Windows at 100% scaling, and check:

- Answers are about 16 to 17px with a line height near 1.7 and at most about 70
  characters a line. Light text on dark looks heavier, so it may need a lighter weight.
- Headings stand out by size and space, with more room above than below.
- Tables have no box: plain headers in a quiet colour, thin row lines, numbers aligned
  right. No tiny spaced capitals.
- Code and paths are one calm chip or block, never several outlined pieces.
- Sentences written between steps don't run together ("...first.Now let me...").

### Watch a whole job, not one screen

A screen can look right in every state and still be tiring to use. Record one real job
from start to finish and watch it once at normal speed:

- **Count the interruptions.** Each approval card must be about something the user would
  want to decide. The same card twice, or a card for something GAIA then refuses, is a bug.
- **Is the result on screen as soon as it exists?** Checking and polishing afterwards must
  say so, and must not cover it.
- **Can you tell what GAIA is doing at any second?** "Working" for a minute is not enough.
- **Does the layout jump** when the pane opens, a card appears or a step finishes?

The jobs and how to score them are in
[testing-agent-ui-release/references/demos.md](../testing-agent-ui-release/references/demos.md).

### Look for the next delight, every time

GAIA already writes a chat's title by itself. That is the bar: small work the app does
for people, shown with a gentle movement. On every review ask three questions, and build
or file at least one answer:

1. **What does a person name, sort, pick or tidy here that GAIA could do?** Examples: an
   icon and colour for a chat, a sensible file name, a group for things made together.
2. **What appears with a jump that could arrive?** A title fades in, a stack fans out, a
   ring closes when the work is done. Once, short, and never in the way.
3. **What would make someone smile the first time and still not annoy them the hundredth?**

An automatic choice must be free (reuse a request that already runs, never make the first
word later), changeable by hand, never overwrite a person's own choice, and fall back to
something plain when the model answers badly. Judge movement from a recording, not a still.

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
