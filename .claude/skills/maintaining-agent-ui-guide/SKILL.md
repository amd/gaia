---
name: maintaining-agent-ui-guide
description: Keep the GAIA desktop app user guide (docs/guides/agent-ui*.mdx) current as features ship. Use whenever a change adds, renames, removes or changes anything a desktop app user can see or do in src/gaia/apps/webui or a user-facing backend string, when reviewing such a PR, and when cutting a release. Covers which guide page a feature belongs on, the short-lead-plus-accordion writing pattern, the features page and overview, screenshots, and the app-help catalog the agent answers from.
---

# Maintaining the desktop app user guide

**A user-visible change isn't done until the guide says so.** The guide is also what
GAIA answers from when a user asks "how do I … in GAIA?" (`app_help`), so a missing
or stale section is a wrong answer in the product, not just a stale web page.

## When this applies

Any change a desktop app user can see or do: a new screen, button, setting, card,
shortcut, chip, default, or a changed label or behaviour. Bug fixes that change what
the user sees count too. Purely internal changes don't.

## Where it goes

| Kind of change | Page |
|---|---|
| Install, setup screens, first chat | `docs/guides/agent-ui/getting-started.mdx` |
| Composer, answers, cards, read aloud, long chats | `chat.mdx` |
| Documents, files, session panel, undo, chat list | `documents.mdx` |
| Run mode, models, cost, resources, usage, permissions, privacy | `control.mdx` |
| Skills, connectors, memory, schedules, automations, Discord, phone | `extend.mdx` |
| Tray, windows, browser pane, updates, uninstall | `desktop.mdx` |
| A Settings tab, logs, model server, troubleshooting | `settings.mdx` |

Then, for a **new** feature, also:

1. Add an entry to `docs/guides/agent-ui/features.mdx`: a `###` title, what it does
   in one or two sentences, then `**Try:** *"a prompt"*` or `**Good for:** …`, and a
   link to its section.
2. If it is one of the app's headline abilities, consider a card in the overview's
   "What it's good for" (`docs/guides/agent-ui.mdx`). Keep it to six cards.
3. A new Settings tab gets a row in the `settings.mdx` table **and** its own
   accordion titled exactly as the app names the tab.

## How to write it

Every `##` section is a short lead, then detail behind accordions:

- **Lead:** 1–3 plain sentences: what it is, why you'd want it, the one action, with
  the exact UI label in **bold**.
- **Detail:** everything else in `<Accordion title="…">` blocks. Titles say what's
  inside.
- **Labels in bold match the app**: check `src/gaia/apps/webui/src/i18n/locales/en.ts`.
- **No terminal fixes for app users.** A CLI equivalent may sit inside an accordion.
- **Only what's proven**: Vulkan GPU and FastFlowLM NPU; never ROCm, CPU or Auto.
- **Say which models get it** when Automatic leaves a feature off for a chat model
  (`auto` in `src/gaia/harness_modes.json`).
- **Don't rename or remove a `##`/`###` heading**: other pages, runtime links and the
  app-help tests use the anchors. Grep `docs/` and `src/` for `#<anchor>` first.

MDX rules Mintlify enforces (a broken one blanks the whole page):

- `<Accordion>`, `</Accordion>`, `<AccordionGroup>`, `</AccordionGroup>` start at
  column 0.
- A blank line after every opening tag and before every closing tag, especially when
  the accordion ends with a list.
- A `###` heading never sits inside an `<AccordionGroup>`.

## Screenshots

`cd src/gaia/apps/webui && npm run docs:shots` re-renders every guide image from
fixtures (`visual/docs.shots.ts`, English, light theme). Add a test there for a new
screen worth showing. Images are fixture data only. Show new or changed images to the
maintainer for a privacy look before committing.

## Before you're done

```bash
python util/build_app_help.py            # regenerate the agent's help catalog
python -m pytest tests/unit/test_app_help_catalog.py tests/unit/test_amd_gaia_urls.py tests/unit/test_docs_navigation_integrity.py
python util/check_doc_links.py --internal-only
```

A new guide page also goes in `docs/docs.json` (the **Desktop app** group) and in
`GUIDES` in `util/build_app_help.py`.

Look at the page in Mintlify (`cd docs && npx mint dev`) when you add accordions,
tables or images. A parsing error shows only there.

The help catalog feeds an LLM tool, so a large guide rewrite names
`gaia_tool_selection` (scenario `select_app_help`) as a category to watch in its PR.

## Reviewing a PR

A user-visible change with no guide update is a 🟡 (REVIEW.md, Documentation drift),
unless the PR says why none is needed.

## At release time

While drafting the notes (`gaia-release` Phase 1), check each **What's New** entry that
touches the desktop app has a guide section and a features-page entry. Add any that are
missing in the release PR.
