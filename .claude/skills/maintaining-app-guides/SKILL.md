---
name: maintaining-app-guides
description: Keep GAIA's two app user guides current as features ship — the desktop app (Agent UI, docs/guides/agent-ui*.mdx) and the terminal app (TUI, docs/guides/tui*.mdx). Use whenever a change adds, renames, removes or changes anything a user can see or do in src/gaia/apps/webui, the Electron shell, a user-facing backend string in src/gaia/ui, or tui/; when reviewing such a PR; and when cutting a release. Covers which guide page a feature belongs on, the features page, the short-lead-plus-accordion writing pattern, screenshots, and regenerating the app-help catalog and the in-app guide bundle.
---

# Maintaining the app user guides

**A user-visible change isn't done until its app's guide says so.** The guides are
also what GAIA answers from when a user asks "how do I … in GAIA?" (`app_help`), and
the desktop app ships its guide for offline reading, so a missing or stale section is
a wrong answer in the product, not just a stale web page.

## When this applies

Any change a user can see or do in either app: a new screen, button, setting, card,
command, key, chip, default, or a changed label or behaviour. Bug fixes that change
what the user sees count too. Purely internal changes don't.

| App | Code | Guide |
|---|---|---|
| Desktop app (Agent UI) | `src/gaia/apps/webui/src/**`, `main.cjs`, `preload.cjs`, user-facing strings in `src/gaia/ui/**` | `docs/guides/agent-ui.mdx` + `docs/guides/agent-ui/*.mdx` |
| Terminal app (TUI) | `tui/**` | `docs/guides/tui.mdx` + `docs/guides/tui/*.mdx` |

A change to both apps updates both guides.

## Where it goes

**Desktop app:**

| Kind of change | Page |
|---|---|
| Install, setup screens, first chat | `docs/guides/agent-ui/getting-started.mdx` |
| Composer, answers, cards, read aloud, long chats | `chat.mdx` |
| Documents, files, session panel, undo, chat list | `documents.mdx` |
| Run mode, models, cost, resources, usage, permissions, privacy | `control.mdx` |
| Skills, connectors, memory, schedules, automations, Discord, phone | `extend.mdx` |
| Tray, windows, browser pane, updates, uninstall | `desktop.mdx` |
| A Settings tab, logs, model server, troubleshooting | `settings.mdx` |

**Terminal app:** install, the setup gate and first chat go in
`docs/guides/tui/getting-started.mdx`; everything else goes on the detail page that
already covers that area (`docs/docs.json` lists the `guides/tui/` pages).
`docs/guides/tui.mdx` is the overview.

Then, for a **new** feature in either app, also:

1. Add an entry to that app's features page (`docs/guides/agent-ui/features.mdx` or
   `docs/guides/tui/features.mdx`): a `###` title, what it does in one or two
   sentences, then `**Try:** *"a prompt"*` or `**Good for:** …`, and a link to its
   section.
2. If it is one of the app's headline abilities, consider a card in the overview's
   "What it's good for". Keep it to six cards.
3. A new desktop Settings tab gets a row in the `settings.mdx` table **and** its own
   accordion titled exactly as the app names the tab.

## How to write it

Every `##` section is a short lead, then detail behind accordions:

- **Lead:** 1–3 plain sentences: what it is, why you'd want it, the one action, with
  the exact UI label, command or key in **bold**.
- **Detail:** everything else in `<Accordion title="…">` blocks. Titles say what's
  inside.
- **Labels match the app.** Desktop: `src/gaia/apps/webui/src/i18n/locales/en.ts`.
  Terminal: the string in `tui/internal/`, or what the running TUI shows.
- **No terminal fixes for desktop app users.** A CLI equivalent may sit inside an
  accordion. In the TUI guide, a slash command or key is the action itself.
- **Only what's proven**: Vulkan GPU and FastFlowLM NPU; never ROCm, CPU or Auto.
- **Say which models get it** when a feature is withheld from compact models
  (`src/gaia/agents/base/model_features.py`).
- **Don't rename or remove a `##`/`###` heading**: other pages, runtime links, the
  TUI's `/guide` and the app-help tests use the anchors. Grep `docs/`, `src/` and
  `tui/` for `#<anchor>` first.

MDX rules Mintlify enforces (a broken one blanks the whole page):

- `<Accordion>`, `</Accordion>`, `<AccordionGroup>`, `</AccordionGroup>` start at
  column 0.
- A blank line after every opening tag and before every closing tag, especially when
  the accordion ends with a list.
- A `###` heading never sits inside an `<AccordionGroup>`.

## Screenshots

- **Desktop:** `cd src/gaia/apps/webui && npm run docs:shots` re-renders every guide
  image from fixtures (`visual/docs.shots.ts`, English, light theme). Add a test there
  for a new screen worth showing.
- **Terminal:** drive the TUI and take an SVG still from its control API
  (`GET /control/v1/screen?format=svg`); the `driving-the-tui` skill covers starting
  an isolated session, and `gaia-tui-manual` covers building and launching it.

Images are fixture data only. Show new or changed images to the maintainer for a
privacy look before committing.

## Before you're done

```bash
python util/build_app_help.py            # the agent's help catalog (both apps)
python util/build_app_guide.py           # the desktop app's bundled offline guide
python -m pytest tests/unit/test_app_help_catalog.py tests/unit/test_app_guide_bundle.py \
  tests/unit/test_amd_gaia_urls.py tests/unit/test_docs_navigation_integrity.py
python util/check_doc_links.py --internal-only
```

Run both generators after any guide edit; each test fails when its file is stale. A
new guide page also goes in `docs/docs.json` (next to its app's other pages) and in `GUIDES` in
`util/build_app_help.py`.

Look at the page in Mintlify (`cd docs && npx mint dev`) when you add accordions,
tables or images. A parsing error shows only there.

The help catalog feeds an LLM tool, so a large guide rewrite names
`gaia_tool_selection` (scenario `select_app_help`) as a category to watch in its PR.

## Reviewing a PR

A user-visible change to either app with no guide update is a 🟡 (REVIEW.md,
Documentation drift), unless the PR says why none is needed.

## Catching what slipped through

`.github/workflows/claude-guide-drift.yml` runs in the audit rotation. It reads the
PRs merged since its last successful run that touched either app, checks each
user-visible change against this skill, and opens one PR (branch `guide-drift/…`)
filling the gaps. Review it like any docs PR; nothing merges on its own.

## At release time

While drafting the notes (`gaia-release` Phase 1), check each **What's New** entry that
touches either app has a guide section and a features-page entry. Add any that are
missing in the release PR.
