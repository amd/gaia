# A landing page, site page or mockup

Start from this skeleton. Replace `/* tokens_css */` with the brief's
`tokens_css`, then fill the sections in the brief's `layout.section_order`.

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Page title - Brand</title>
<style>
/* tokens_css */
*, *::before, *::after { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 1.0625rem/1.6 var(--font-body); -webkit-font-smoothing: antialiased; }
h1, h2, h3 { font-family: var(--font-heading); line-height: 1.15; margin: 0 0 16px;
  letter-spacing: -0.01em; text-wrap: balance; }
h1 { font-size: clamp(2.2rem, 5vw, 3.75rem); }
h2 { font-size: clamp(1.6rem, 3vw, 2.4rem); }
h3 { font-size: 1.2rem; }
p { margin: 0 0 16px; max-width: 65ch; }
.wrap { width: min(100% - 2rem, 1120px); margin-inline: auto; }
section { padding-block: clamp(48px, 8vw, 96px); }
.eyebrow { font-size: .8rem; font-weight: 700; letter-spacing: .12em;
  text-transform: uppercase; color: var(--primary); }
.lead { font-size: 1.25rem; color: var(--muted-fg); }
.btn { display: inline-flex; align-items: center; gap: 8px; min-height: 44px;
  padding: 0 24px; border-radius: 8px; font-weight: 600; text-decoration: none;
  background: var(--primary); color: var(--on-primary); border: 2px solid var(--primary); }
.btn.ghost { background: transparent; color: var(--fg); border-color: var(--border); }
.grid { display: grid; gap: 24px; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); }
.card { background: var(--card); color: var(--card-fg); border: 1px solid var(--border);
  border-radius: 12px; padding: 24px; }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 3px; }
@media (prefers-reduced-motion: reduce) { * { animation: none !important; transition: none !important; } }
</style>
</head>
<body>
<header class="wrap" style="display:flex;justify-content:space-between;align-items:center;padding-block:16px">
  <a href="#" style="font:700 1.2rem var(--font-heading);color:var(--fg);text-decoration:none">Brand</a>
  <nav aria-label="Main"><a class="btn" href="#join">Main action</a></nav>
</header>
<main>
  <section class="wrap hero">
    <p class="eyebrow">Who it is for</p>
    <h1>The one thing this does for them</h1>
    <p class="lead">One sentence of proof or detail.</p>
    <a class="btn" href="#join">Main action</a> <a class="btn ghost" href="#how">Second action</a>
  </section>
  <section class="wrap"><h2>Section heading</h2><div class="grid"><article class="card">...</article></div></section>
</main>
<footer class="wrap" style="padding-block:32px;color:var(--muted-fg);border-top:1px solid var(--border)">...</footer>
</body>
</html>
```

Adjust the radius, borders and shadows to the brief's `style.css` (a flat
style has no shadows and 0-4px corners; a soft style has 16-24px corners).

## What makes it look designed

- **A hero with two columns on a wide screen**: text on one side, an inline
  SVG illustration or a stat panel on the other
  (`grid-template-columns: 1.1fr .9fr`, one column under 800px).
- **One main action**, repeated in the header, the hero and the last section,
  always with the same words. Every other link is quieter (`.btn.ghost`).
- **Alternate section backgrounds** between `--bg` and `--muted` so the page
  has rhythm; give at most one section the `--primary` background with
  `--on-primary` text.
- **Numbers as proof**: a row of three or four big figures (font-size 2.5rem,
  heading font) with a short label under each.
- **Section order that sells**: hero, proof or how it works, what you get
  (three to six cards with an SVG icon each), prices or hours, a quote from a
  real kind of customer, a final call to action, then the footer with address
  and contact.
- **Left-align long text.** Centre only short hero copy and section headings.

## A mockup or app screen

Draw the screen inside a frame (`max-width: 390px` for a phone, a card with a
title bar for a desktop window) centred on a `--muted` page. Show a real
state with real data, a primary button, and one empty or error state beside
it if there is room.

## Before you finish

- Every colour is a `var(--...)`.
- At 360px wide nothing overflows; grids fall to one column.
- Each picture has `role="img"` and an `aria-label`, or `aria-hidden="true"`
  when it only decorates.
