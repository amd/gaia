---
name: ui-design
description: Design and build good-looking web pages as one self-contained HTML file - landing pages, dashboards with charts, UI mockups, app screens and HTML slide decks. Use when the user asks for a web page, website, landing page, dashboard, mockup, HTML presentation, or to restyle or improve the look of one. Picks a visual style, colour palette, fonts and layout that suit the subject, with light and dark themes, responsive layout and readable contrast, then checks the finished page.
license: MIT
version: 1.0.0
metadata:
  gaia:
    security_tier: community
    requirements:
      python: ">=3.10"
    tools_required:
      - write_file
      - read_file
      - edit_file
    pairs_with:
      - slide-decks
    tools:
      - name: design_brief
        description: Get the style, layout, colours and fonts for a page before writing its HTML.
        parameters:
          product:
            type: string
            required: true
          page_type:
            type: string
            required: false
            default: landing
          direction:
            type: string
            required: false
            default: ""
        returns:
          type: object
      - name: search_design_data
        description: Look up a visual style, palette, font pairing, chart type, landing pattern or UX rule.
        parameters:
          query:
            type: string
            required: true
          domain:
            type: string
            required: true
          max_results:
            type: integer
            required: false
            default: 3
        returns:
          type: object
      - name: check_contrast
        description: Measure the WCAG contrast of a text colour on a background colour.
        parameters:
          foreground:
            type: string
            required: true
          background:
            type: string
            required: true
        returns:
          type: object
      - name: check_page
        description: Check a saved HTML page for design faults and list the fixes.
        parameters:
          file_path:
            type: string
            required: true
        returns:
          type: object
    provenance:
      source: starter-pack
---

# UI Design

A page looks designed when it could only be for this subject. Decide what
it is about before any HTML, build from tokens, then check the file.

## Procedure

1. **Say what it is.** In one line each, to yourself: the subject, who
   reads it, and the page's one job (join, book, see today's numbers, fund
   us). Everything on the first screen serves that job.
2. **Get the direction: call `ui-design/design_brief`** with `product` as a
   plain description ("neighbourhood bike repair co-op") and `page_type`
   `landing`, `dashboard`, `slides` or `app`. On `"status": "choose"`, take
   the candidate whose `why` fits and call again with `direction`.
   If that tool is not among your tools, read `references/without-tools.md`
   instead.
3. **Read the one reference for the kind of page**, with `read_file`, and
   adapt its worked example:
   `references/page.md` (landing page, site, mockup, app screen),
   `references/dashboard.md` (dashboard, status page, any chart),
   `references/slides.md` (HTML slide deck).
4. **Write the whole page with one `write_file` call**: one `.html` file in
   the folder the user named, else the current folder. Start `<style>` with
   the brief's `tokens_css` unchanged, then the type and spacing scale from
   the reference. Build everything from those variables. Write the first
   screen first: the headline, the one action, the drawn picture and the
   live detail; then the rest.
5. **Call `ui-design/check_page` on the file.** Fix every finding with
   `edit_file` and check once more. Two rounds at most; report what is left.
6. **Reply with the path and two sentences** on the direction you took. Do
   not paste the HTML.

To change an existing page, `read_file` it first and keep its tokens. The
native agent names the file tools `file_read`, `file_write` and
`file_edit`. If a reference cannot be read, build from the rules below.
With no brief, write the tokens yourself: colours from the subject's own
world, the same names again under `@media (prefers-color-scheme: dark)`.

## What makes it this subject's page

- **One strong first screen, not a stack of equal boxes.** A headline that
  makes a claim, one main action, and one picture drawn for this subject
  (inline SVG: a wheel for a bike shop, the day's curve for solar). Put it
  on a full-width `--band` surface or give it a two-column layout.
- **One live or local detail only this subject has**: "Open now, closes at
  8 pm" worked out from the opening hours, today's row marked in the
  timetable, the next class date, the battery's hours left.
- **Charts coloured by meaning.** Each series takes the colour of what it
  is (sun and solar in the warm accent, the grid in a neutral), and the
  tile for that number carries the same colour dot. Label the line's last
  value where it ends; leave the hours still to come empty.
- **Real copy with real units.** Named classes, actual prices, street,
  times, kWh. A number never stands alone: label, value, unit, and one
  line of context ("3.4 kWh - all before 07:40").
- **Two typefaces with roles.** `var(--font-heading)` for headings and big
  numbers, `var(--font-body)` for the rest. Emphasise a phrase in the
  headline with italics or `--band-accent`, not with a bigger box.
- **Every section a different form.** Cards once at most. Use a table for
  hours and prices, ruled rows for a list of classes, numbered steps for
  joining, columns with a top rule and no box for benefits.
- **Rhythm.** Alternate `--bg`, `--muted` and one `--band` section; 64 to
  104px above and below each; text left-aligned in a 65ch measure.

## Looks generated - do not ship

Default blue on white. Everything centred. Bold sans headings and nothing
else. A number the same size as its label. A picture in a grey box. Rows
of identical rounded cards. Emoji as icons. A gradient hero. Filler numbers
("10k+ users"). Hex colours scattered through the CSS. A phone that
scrolls sideways.

## Rules the check enforces

- One file, no network: CSS and script inline, pictures as inline SVG with
  `stroke="currentColor"`, `role="img"` and an `aria-label` (or
  `aria-hidden="true"`). Add the brief's `online_font_url` only if the user
  asks for web fonts.
- Colours only as `var(--token)`; hex values live in `:root`. Text on
  `--primary` is `--on-primary`, on `--band` it is `--on-band`.
- `<title>`, the viewport meta tag, both themes, one `<h1>`, visible
  `:focus-visible`, targets 44px tall, motion off under
  `prefers-reduced-motion`.
- Nothing wider than a 390px phone: `max-width` not `width`, grid tracks as
  `minmax(min(100%, 240px), 1fr)`, wide tables in an `overflow-x:auto` box.

## Looking something up

`ui-design/search_design_data(query, domain)` searches one table: `style`,
`palette`, `typography`, `ux`, `chart`, `landing` or `product`. Use it when
the user asks for a different look or you need a chart type.
`ui-design/check_contrast` measures a colour pair you added yourself.

A PowerPoint file (.pptx) is the `slide-decks` skill, not this one.
