# An HTML slide deck

A worked example for a repair-cafe pitch: each slide fills the window, the
arrow keys move between slides, a phone scrolls them, print gives one per
page. Keep the structure; replace the story. For a .pptx use `slide-decks`.

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mend - seed deck</title>
<style>
/* tokens_css from the brief, unchanged, then: */
:root { --t-label: .85rem; --t-body: clamp(1rem, 1.6vw, 1.3rem); --t-h2: clamp(1.8rem, 4.6vw, 3.6rem);
  --t-hero: clamp(2.6rem, 9vw, 7rem); --t-num: clamp(2.6rem, 8vw, 6rem); --pad: clamp(24px, 7vw, 112px); }
*, *::before, *::after { box-sizing: border-box; }
html { scroll-snap-type: y mandatory; }
body { margin: 0; background: var(--bg); color: var(--fg); font: var(--t-body)/1.5 var(--font-body); }
.slide { min-height: 100vh; scroll-snap-align: start; padding: var(--pad); position: relative; overflow: hidden;
  display: grid; align-content: center; gap: 24px; }
.slide > * { min-width: 0; max-width: 100%; }              /* nothing can push a phone sideways */
.band { background: var(--band); color: var(--on-band); }
h1, h2 { font-family: var(--font-heading); line-height: 1.05; margin: 0; letter-spacing: -.02em; text-wrap: balance; }
h1 { font-size: var(--t-hero); } h2 { font-size: var(--t-h2); max-width: 20ch; }
h1 em, h2 em { font-style: italic; color: var(--accent); } .band em, .band .label { color: var(--band-accent); }
p { margin: 0; max-width: 56ch; }
.label { font-size: var(--t-label); font-weight: 700; letter-spacing: .14em; text-transform: uppercase; color: var(--accent); }
.split { display: grid; gap: 40px; align-items: center; grid-template-columns: repeat(auto-fit, minmax(min(100%, 280px), 1fr)); }
.split > div { display: grid; gap: 20px; }                 /* big type needs room below its descenders */
.fact { border-top: 2px solid currentColor; padding-top: 12px; }
.num { font: 700 var(--t-num)/1 var(--font-heading); font-variant-numeric: tabular-nums; }
.bars { display: grid; gap: 10px; } .bars > div { display: grid; grid-template-columns: minmax(0, 9em) minmax(0, 1fr) 4em; gap: 12px; align-items: center; }
.bars u { display: block; height: 14px; border-radius: 7px; background: color-mix(in srgb, currentColor 16%, transparent); }  /* the track */
.bars i { display: block; height: 100%; border-radius: inherit; background: var(--primary); }   /* width = value / largest value */
.band .bars i { background: var(--band-accent); }
.page { position: absolute; right: var(--pad); bottom: 24px; font-size: var(--t-label); opacity: .7; }
svg { max-width: 100%; height: auto; }
@media print { html { scroll-snap-type: none; } .slide { height: 100vh; break-after: page; } }
@page { size: 1280px 720px; margin: 0; }
</style>
</head>
<body>
<main>
<section class="slide band"><p class="label">Mend - seed round - 2026</p>
  <div class="split"><div><h1>Fixed, <em>not binned.</em></h1><p>Repair cafes in every library, run by the people who use them.</p></div>
    <svg viewBox="0 0 320 240" role="img" aria-label="A toaster with a screwdriver" fill="none" stroke="currentColor" stroke-width="3"></svg></div>
  <span class="page">1 / 5</span></section>
<section class="slide"><p class="label">The problem</p><h2>A kettle costs £18 to replace and <em>£4 to fix.</em></h2>
  <div class="split"><div class="fact"><p class="num">1.6<small style="font-size:.35em"> Mt</small></p><p>of small electricals thrown away in the UK each year</p></div>
    <div class="fact"><p class="num">7 in 10</p><p>people say they would repair if someone showed them how</p></div></div>
  <span class="page">2 / 5</span></section>
<section class="slide band"><p class="label">The ask</p><h2>£400k to open <em>40 more cafes.</em></h2>
  <div class="bars"><div><span>Tools and benches</span><u><i style="width:100%"></i></u><b>45%</b></div>
    <div><span>Volunteer training</span><u><i style="width:67%"></i></u><b>30%</b></div><div><span>Runway</span><u><i style="width:56%"></i></u><b>25%</b></div></div>
  <span class="page">5 / 5</span></section>
</main>
<script>
const slides = [...document.querySelectorAll('.slide')];
addEventListener('keydown', e => {
  const step = { ArrowRight: 1, ArrowDown: 1, PageDown: 1, ' ': 1, ArrowLeft: -1, ArrowUp: -1, PageUp: -1 }[e.key];
  if (!step) return; e.preventDefault();
  const at = Math.round(scrollY / innerHeight);
  slides[Math.max(0, Math.min(slides.length - 1, at + step))].scrollIntoView({ behavior: 'smooth' });
});
</script>
</body>
</html>
```

## Adapting it

- **Exactly the number of slides asked for**, cover included, numbered.
- **Each title is the takeaway as a sentence**, with the key phrase in
  `<em>`. "A kettle costs £18 to replace and £4 to fix", not "Problem".
- **One idea and about 40 words per slide.** A number is a `.fact`: the
  value large (`.num`, never the label's size), its unit, and the sentence
  saying what it counts. No boxes around facts; the top rule is enough.
- **A different layout on every slide**: cover with the subject's picture,
  two or three facts, a diagram of how it works, a chart, the ask. Use
  `.band` for the cover and the close, plain for the rest.
- **Charts to scale**: a bar's width is `value / largest value`; print the
  value at the end of each bar. For a line or column chart use the
  coordinate recipe in `references/dashboard.md`.
- **Phone check**: no track or element has a fixed pixel width over 300px.
- **Usual pitch order**: cover, problem, solution, proof, ask.
