# A dashboard or status page

Use the page skeleton's base styles (reset, `body`, headings, `.wrap`,
`.card`, focus and reduced-motion rules from `references/page.md`) with the
brief's `tokens_css`. A dashboard is denser than a landing page: body text
0.95rem, cards 16-20px inside, 16px gaps.

## Layout

1. **Header row**: the name of what is being watched, a status pill, and when
   the data was last updated.
2. **Three to five number tiles** in
   `grid-template-columns: repeat(auto-fit, minmax(200px, 1fr))`. Each tile:
   a small label in `--muted-fg`, the number in the heading font at 2rem with
   `font-variant-numeric: tabular-nums`, the unit smaller beside it, and a
   change line ("+12% vs yesterday").
3. **The main chart** in a card that spans the full width, with a title that
   says what it shows and the period.
4. **Secondary cards** side by side: a second chart, a table of recent
   readings, alerts.

A status is never colour alone: write the word ("Producing", "Fault") beside
the dot, and add an icon for warnings.

## Charts are inline SVG

No chart library. Pick the chart with
`ui-design/search_design_data(query, domain="chart")`: change over time is a
line or area chart, a few categories compared is a bar chart, parts of a
whole is a stacked bar, one value against a goal is a progress bar.

Work the coordinates out from the data before writing the SVG:

- Use `viewBox="0 0 720 280"` with `width="100%"` so it scales, and leave a
  margin: left 44, right 12, top 12, bottom 28. The plot is 664 wide and 240
  tall.
- For N points, `x = 44 + i * 664 / (N - 1)`. For a value v with axis
  maximum M (a round number above the largest value),
  `y = 12 + 240 * (1 - v / M)`.
- Bars: `width = 664 / N * 0.6`, `height = 240 * v / M`,
  `y = 252 - height`.

```html
<figure class="card" style="margin:0">
  <figcaption><h2 style="font-size:1.1rem">Power today, kW</h2></figcaption>
  <svg viewBox="0 0 720 280" width="100%" role="img"
       aria-label="Power rose from 0 kW at 6:00 to a 4.8 kW peak at 13:00 and fell to 0 by 20:00">
    <g stroke="var(--border)" stroke-width="1">
      <line x1="44" x2="708" y1="252" y2="252"/><line x1="44" x2="708" y1="132" y2="132"/>
      <line x1="44" x2="708" y1="12" y2="12"/>
    </g>
    <g fill="var(--muted-fg)" font-size="12">
      <text x="36" y="256" text-anchor="end">0</text><text x="36" y="136" text-anchor="end">3</text>
      <text x="36" y="16" text-anchor="end">6</text>
      <text x="44" y="272" text-anchor="middle">06:00</text><text x="708" y="272" text-anchor="middle">20:00</text>
    </g>
    <path d="M44,252 L139,212 ... L708,252 Z" fill="var(--primary)" fill-opacity=".18"/>
    <polyline points="44,252 139,212 ... 708,252" fill="none" stroke="var(--primary)"
              stroke-width="2.5" stroke-linejoin="round"/>
  </svg>
</figure>
```

Rules for every chart:

- Gridlines in `--border`, axis text in `--muted-fg` at 12px, data in
  `--primary`. A second series uses `--accent` **and** a dashed line
  (`stroke-dasharray="6 4"`), never a different colour alone.
- Label the axis ends and the peak directly. Put the unit in the title.
- The `aria-label` states the finding in words, with the numbers.
- Under the chart or in a `<details>`, give the same numbers as a `<table>`
  so they can be read without the picture.
- No more than six points labelled on the x axis; no legend for one series.

## Tables

`<table>` with `<th scope="col">`, numbers right-aligned with
`font-variant-numeric: tabular-nums`, rows separated by a 1px `--border`
line, and `overflow-x: auto` on a wrapper so a phone can scroll it.
