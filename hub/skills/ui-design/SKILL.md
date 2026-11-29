---
name: ui-design
description: Design and build good-looking web pages as one self-contained HTML file - landing pages, dashboards with charts, UI mockups, app screens and HTML slide decks. Use when the user asks for a web page, website, landing page, dashboard, mockup, HTML presentation, or to restyle or improve the look of one. Picks a visual style, colour palette, fonts and layout for the product, with light and dark themes, responsive layout and readable contrast.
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
    provenance:
      source: starter-pack
---

# UI Design

A page looks designed when its choices were made on purpose: one style, one
palette, two fonts, one spacing scale. Get those choices from
`ui-design/design_brief` first, then write the HTML to match them.

## Procedure

1. **Call `ui-design/design_brief` before writing any HTML.** `product` is a few
   plain words on what the page is for ("neighbourhood bike repair co-op").
   `page_type` is `landing`, `dashboard`, `slides` or `app`. If it returns
   `"status": "error"`, send what the error asks for and call it again.
   **If that tool is not among your tools**, read
   `references/without-tools.md` instead and take the direction closest to
   the product; it gives the same `tokens_css` and style.
2. **Read the one reference for what you are building**, with `read_file`:
   - `references/page.md` - a landing page, site page, mockup or app screen.
   - `references/dashboard.md` - a dashboard, status page or anything with a chart.
   - `references/slides.md` - an HTML slide deck.
3. **Write the whole page with one `write_file` call**, as a single `.html`
   file in the folder the user named (else the current folder). Paste the
   brief's `tokens_css` into `<style>` unchanged and build everything else
   from those variables.
4. **Check any colour you added yourself** with `ui-design/check_contrast`,
   and fix any pair the brief lists under `low_contrast`. Text needs 4.5:1;
   large headings and icons need 3:1.
5. **Reply with the file's path and two sentences** on the style and palette
   you used. Do not paste the HTML into the reply.

To change a page that already exists, `read_file` it first, keep its tokens,
and use `edit_file` for the parts that change.

The native agent names the file tools `file_read`, `file_write` and
`file_edit`; use whichever your tool list has. If a reference cannot be
read, build from the rules below alone. With no brief, make the tokens
yourself in `:root`: one brand hue for `--primary`, a near-white `--bg` and
near-black `--fg` tinted with it, one contrasting `--accent`, and the same
names again for dark under `@media (prefers-color-scheme: dark)`.

## Rules every page follows

- **One file, no network.** All CSS in one `<style>`, any script inline,
  pictures as inline SVG. No CDN links, no external images, no icon fonts.
  Use `var(--font-heading)` and `var(--font-body)`: they name the pairing's
  font, then fonts already on the PC. Add the brief's `online_font_url` as a
  `<link>` only if the user asks for web fonts or will publish the page.
- **Colour comes from the tokens.** `--bg` and `--fg` for the page, `--card`
  for raised surfaces, `--muted-fg` for secondary text, `--border` for lines,
  `--primary` for the main action, `--accent` at most a few times per screen.
  Never write a hex colour outside `:root`. The dark theme is already in
  `tokens_css`, so a page built only from variables works in both.
- **Type scale, not ad-hoc sizes.** Body 1rem-1.125rem at line-height 1.6.
  Headings step up by about 1.25x and use `clamp()` so they shrink on a
  phone: `h1 { font-size: clamp(2.2rem, 5vw, 3.75rem); line-height: 1.1; }`.
  Keep paragraphs under 70 characters wide (`max-width: 65ch`).
- **Spacing in steps of 8px** (8, 16, 24, 32, 48, 64, 96). Sections get 64px
  to 96px above and below; cards get 24px inside. More space between groups
  than inside them.
- **Responsive without fixed widths.** `<meta name="viewport"
  content="width=device-width, initial-scale=1">`, a centred container of
  `min(100% - 2rem, 1120px)`, and grids of
  `repeat(auto-fit, minmax(260px, 1fr))`. Nothing scrolls sideways at 360px.
- **Accessible.** One `<h1>`, headings in order, `<header> <main> <footer>`,
  real `<button>` and `<a>` elements, `alt` or `aria-label` on every picture,
  a visible `:focus-visible` outline, targets at least 44px tall, and
  `@media (prefers-reduced-motion: reduce)` turning animation off.
- **Icons are inline SVG**, drawn with `stroke="currentColor"`. Never use
  emoji as icons.
- **Real content.** Write specific headlines, numbers and labels for this
  product. No lorem ipsum, no "Feature 1".
- **Follow the brief's `style`.** Its `css` line gives the corner radius,
  shadows and borders that make the style recognisable; use them everywhere.

## Looking something up

`ui-design/search_design_data(query, domain)` returns the best rows of one
table. Domains: `style`, `palette`, `typography`, `ux`, `chart`, `landing`,
`product`. Use it when the user asks for a different look ("make it
brutalist" -> `domain="style"`), when you need a chart type for the data
(`domain="chart"`), or to check a UX rule (`domain="ux"`, "form error").

## Not this skill

A PowerPoint file (.pptx) is the `slide-decks` skill. This skill makes slides
only as an HTML page.
