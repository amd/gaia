# An HTML slide deck

One `.html` file where each slide fills the window, the arrow keys move
between slides, and printing gives one slide per page. For a PowerPoint file
use the `slide-decks` skill instead.

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Deck title</title>
<style>
/* tokens_css */
*, *::before, *::after { box-sizing: border-box; }
html { scroll-snap-type: y mandatory; scroll-behavior: smooth; }
body { margin: 0; background: var(--bg); color: var(--fg); font: 1.25rem/1.5 var(--font-body); }
.slide { min-height: 100vh; scroll-snap-align: start; display: grid; align-content: center;
  gap: 24px; padding: clamp(32px, 7vw, 112px); position: relative; }
.slide.cover, .slide.accent { background: var(--primary); color: var(--on-primary); }
h1, h2 { font-family: var(--font-heading); line-height: 1.08; margin: 0; text-wrap: balance;
  letter-spacing: -0.02em; }
h1 { font-size: clamp(2.6rem, 7vw, 5.5rem); }
h2 { font-size: clamp(2rem, 4.5vw, 3.5rem); max-width: 22ch; }
p, li { max-width: 60ch; }
.eyebrow { font-size: .85rem; font-weight: 700; letter-spacing: .14em; text-transform: uppercase;
  color: var(--accent); }
.cols { display: grid; gap: 32px; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); }
.big { font: 700 clamp(3rem, 8vw, 6rem)/1 var(--font-heading); color: var(--primary); }
.num { position: absolute; right: 32px; bottom: 24px; font-size: .85rem; color: var(--muted-fg); }
@media (prefers-reduced-motion: reduce) { html { scroll-behavior: auto; } }
@media print { html { scroll-snap-type: none; }
  .slide { min-height: auto; height: 100vh; break-after: page; } }
@page { size: 1280px 720px; margin: 0; }
</style>
</head>
<body>
<main>
  <section class="slide cover"><p class="eyebrow">Company - date</p><h1>The deck's one claim</h1>
    <p>Presenter, audience</p></section>
  <section class="slide"><p class="eyebrow">Problem</p><h2>A full sentence that states the point</h2>
    <div class="cols"><div><p class="big">62%</p><p>what the number means</p></div></div>
    <span class="num">2 / 5</span></section>
</main>
<script>
const slides = [...document.querySelectorAll('.slide')];
addEventListener('keydown', e => {
  const step = { ArrowRight: 1, ArrowDown: 1, PageDown: 1, ' ': 1, ArrowLeft: -1, ArrowUp: -1, PageUp: -1 }[e.key];
  if (!step) return;
  e.preventDefault();
  const at = Math.round(scrollY / innerHeight);
  slides[Math.max(0, Math.min(slides.length - 1, at + step))].scrollIntoView();
});
</script>
</body>
</html>
```

## What makes a slide work

- **Build exactly the number of slides the user asked for**, the cover
  included, and number them ("2 / 5").
- **The title is the takeaway**, written as a sentence: "Repairs cost a third
  of a new bike", not "Pricing".
- **One idea per slide** and at most about 40 words. Three bullets beat six.
- **Vary the layouts**: cover, one big number, two or three columns, a small
  SVG chart or diagram, a quote, a closing ask. Never five bullet slides.
- **Text on `.cover` and `.accent` slides uses `--on-primary`**; on those
  slides `.eyebrow` and `.big` must use `--on-primary` too, not `--accent` or
  `--primary`.
- **Charts and diagrams are inline SVG** using the token variables; see
  `references/dashboard.md` for the coordinate recipe.
- **A usual pitch order**: cover, problem, solution, proof (numbers or a
  chart), the ask.
