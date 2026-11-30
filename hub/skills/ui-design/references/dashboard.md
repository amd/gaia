# A dashboard or status page

A worked example for a greenhouse monitor. Keep the structure; replace the
data, labels and units with the real subject's.

```html
<style>
/* tokens_css from the brief, unchanged, then: */
:root { --t-label: .75rem; --t-body: .95rem; --t-h2: 1.1rem; --t-num: clamp(2.25rem, 5vw, 3.25rem); --gap: 16px; --radius: 12px; }
*, *::before, *::after { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg); font: var(--t-body)/1.5 var(--font-body); }
.wrap { width: min(100% - 2rem, 76rem); margin-inline: auto; padding-block: 24px; display: grid; gap: var(--gap); }
h1 { font: 700 1.5rem/1.2 var(--font-heading); margin: 0; } h2 { font: 700 var(--t-h2)/1.3 var(--font-heading); margin: 0 0 4px; }
.label { font-size: var(--t-label); font-weight: 700; letter-spacing: .1em; text-transform: uppercase; color: var(--muted-fg); }
.card { background: var(--card); color: var(--card-fg); border: 1px solid var(--border); border-radius: var(--radius); padding: 20px; }
/* the first screen is one answer, not five equal tiles */
.lead { background: var(--band); color: var(--on-band); border: 0; display: grid; gap: 24px; align-items: end;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 260px), 1fr)); }
.lead .label { color: var(--band-accent); }
.num { font: 700 var(--t-num)/1 var(--font-heading); font-variant-numeric: tabular-nums; }
.num small { font-size: .4em; font-weight: 500; margin-left: 4px; }
.tiles { display: grid; gap: var(--gap); grid-template-columns: repeat(auto-fit, minmax(min(100%, 200px), 1fr)); }
.note { color: var(--muted-fg); margin: 6px 0 0; }
.scroll { overflow-x: auto; } table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
th, td { padding: 8px 12px; border-top: 1px solid var(--border); text-align: right; } th:first-child, td:first-child { text-align: left; }
</style>
<main class="wrap">
  <header style="display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap">
    <h1>Greenhouse 2</h1><p style="margin:0"><strong>Heating on</strong> - updated 14:20</p></header>
  <section class="card lead">
    <div><p class="label">Inside now</p><p class="num">21.4<small>°C</small></p>
      <p style="margin:6px 0 0">Target 22 °C. Reaches it in about 25 minutes.</p></div>
    <svg viewBox="0 0 320 120" role="img" aria-label="Temperature rose from 14 to 21.4 degrees since 08:00"
         fill="none" stroke="currentColor" stroke-width="3"><polyline points="0,100 80,84 160,52 240,30 320,24"/></svg>
  </section>
  <section class="tiles">
    <div class="card"><p class="label">Humidity</p><p class="num">68<small>%</small></p><p class="note">Vents open above 75%</p></div>
    <div class="card"><p class="label">Water used today</p><p class="num">41<small>L</small></p><p class="note">12 L less than yesterday</p></div>
  </section>
  <figure class="card" style="margin:0"><figcaption><h2>Temperature today, °C</h2>
    <p class="note">Inside (solid) and outside (dashed), hourly, 06:00-14:00</p></figcaption>
    <svg viewBox="0 0 720 280" width="100%" role="img" aria-label="Inside rose from 14 to 21.4 °C; outside peaked at 9 °C">
      <g stroke="var(--border)"><line x1="44" x2="708" y1="252" y2="252"/><line x1="44" x2="708" y1="132" y2="132"/><line x1="44" x2="708" y1="12" y2="12"/></g>
      <g fill="var(--muted-fg)" font-size="12"><text x="36" y="256" text-anchor="end">0</text><text x="36" y="136" text-anchor="end">12</text>
        <text x="36" y="16" text-anchor="end">24</text><text x="44" y="272">06:00</text><text x="708" y="272" text-anchor="end">14:00</text></g>
      <polyline fill="none" stroke="var(--primary)" stroke-width="2.5" points="44,112 127,104 210,92 293,76 376,62 459,52 542,44 625,40 708,38"/>
      <polyline fill="none" stroke="var(--fg)" stroke-width="2" stroke-dasharray="6 4" points="44,212 127,208 210,196 293,182 376,170 459,164 542,162 625,166 708,172"/>
      <text x="700" y="30" text-anchor="end" fill="var(--fg)" font-size="12">21.4 inside</text>
    </svg>
    <details><summary>The same numbers as a table</summary><div class="scroll"><table>
      <tr><th>Time</th><th>Inside °C</th><th>Outside °C</th></tr><tr><td>06:00</td><td>14.0</td><td>4.0</td></tr></table></div></details>
  </figure>
</main>
```

## Adapting it

- **Lead with the one answer** the reader came for (producing now, battery
  left, service up) on the `--band` card, with a sentence that interprets
  it. The other numbers are smaller tiles: label, value, unit, context.
- **A status is a word**, never colour alone: "Heating on", "Fault".
- **Pick the chart** with `ui-design/search_design_data(query,
  domain="chart")`: change over time is a line or area, categories are
  bars from zero, one value against a goal is a progress bar.
- **Draw to scale.** Decide the axis maximum M (a round number above the
  data). With left margin 44 and a plot 664 wide and 240 tall:
  `x = 44 + i * 664 / (N - 1)`, `y = 12 + 240 * (1 - v / M)`. Bars:
  `height = 240 * v / M`, `y = 252 - height`. Work the numbers out; never
  guess a curve. Label both axes, the unit in the title, and the last or
  peak value on the line.
- **Colour by meaning**: a series takes the colour of what it is (solar in
  `--accent`, home use in `--primary`, the grid in `--muted-fg`), and its
  tile shows the same colour as a small dot by the label. A second series
  is also dashed or thinner, so it reads without colour. Legend only for
  two or more series, as text beside the title.
- **Stop at now**: draw today's line up to the current time, mark that
  point, and print its value beside it; the hours to come stay empty.
- **Sample data** should be plausible for the hardware named (a 6.4 kW
  array peaks below 6.4 kW; a 13.5 kWh battery holds at most 13.5).
