# A landing page, site page or mockup

A worked example for a pottery studio. Keep the structure and the CSS;
replace every word and the picture with the real subject.

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kiln Lane Pottery - open studio and classes, Leeds</title>
<style>
/* 1. tokens_css from the brief goes here, unchanged */
:root { /* 2. one type scale, one spacing scale; nothing else */
  --t-label: .8125rem; --t-body: 1.0625rem; --t-h3: 1.3rem;
  --t-h2: clamp(1.9rem, 4.5vw, 2.75rem); --t-hero: clamp(2.6rem, 7.5vw, 4.75rem);
  --gap: 24px; --section: clamp(64px, 9vw, 104px); --radius: 12px; }
*, *::before, *::after { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg); font: var(--t-body)/1.6 var(--font-body); }
h1, h2, h3 { font-family: var(--font-heading); line-height: 1.1; margin: 0 0 16px; text-wrap: balance; }
h1 { font-size: var(--t-hero); letter-spacing: -.02em; } h2 { font-size: var(--t-h2); } h3 { font-size: var(--t-h3); }
p { margin: 0 0 16px; max-width: 65ch; }
.wrap { width: min(100% - 2.5rem, 68rem); margin-inline: auto; }
section { padding-block: var(--section); }
.eyebrow { font-size: var(--t-label); font-weight: 700; letter-spacing: .14em; text-transform: uppercase; color: var(--accent); }
.btn { display: inline-flex; align-items: center; min-height: 44px; padding: 0 22px; border-radius: 999px;
  font-weight: 700; text-decoration: none; background: var(--accent); color: var(--on-accent); }
.btn.quiet { background: transparent; color: inherit; border: 2px solid currentColor; }
/* 3. first screen: a full-width band, text left, the subject's picture right */
.band { background: var(--band); color: var(--on-band); }
.band .eyebrow, .band em { color: var(--band-accent); }
.hero { display: grid; gap: 48px; align-items: center; grid-template-columns: repeat(auto-fit, minmax(min(100%, 320px), 1fr)); }
.hero em { font-style: italic; } .hero svg { width: min(100%, 400px); justify-self: center; }
.now { font-size: .95rem; margin-top: 20px; }
/* 4. three forms, no two sections alike */
.cols { display: grid; gap: 32px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr)); }
.cols > div { border-top: 2px solid var(--primary); padding-top: 16px; }           /* ruled columns, no box */
.hours { width: 100%; border-collapse: collapse; background: var(--card); color: var(--card-fg); border-radius: var(--radius); }
.hours td { padding: 12px 16px; border-top: 1px solid var(--border); } .hours td:last-child { text-align: right; }
.hours .today { background: var(--muted); font-weight: 700; }                       /* table */
.rows > li { display: grid; gap: 8px 24px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 200px), 1fr));
  padding-block: 20px; border-top: 1px solid var(--border); list-style: none; }      /* ruled rows */
.alt { background: var(--muted); }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 3px; }
@media (prefers-reduced-motion: reduce) { * { animation: none !important; transition: none !important; } }
</style>
</head>
<body>
<header class="wrap" style="display:flex;justify-content:space-between;align-items:center;padding-block:14px">
  <strong style="font-family:var(--font-heading);font-size:1.25rem">Kiln Lane Pottery</strong>
  <a class="btn" href="#join">Book a wheel</a>
</header>
<main>
<section class="band"><div class="wrap hero">
  <div>
    <p class="eyebrow">Open studio - Kirkstall, Leeds</p>
    <h1>Throw your first pot. <em>Keep the wobble.</em></h1>
    <p>Twelve wheels, two kilns and a shelf with your name on it. Tutors on the floor every session.</p>
    <a class="btn" href="#join">Book a wheel</a> <a class="btn quiet" href="#classes">See the classes</a>
    <p class="now" id="now"></p>
  </div>
  <svg viewBox="0 0 320 320" role="img" aria-label="A bowl on a potter's wheel" fill="none"
       stroke="currentColor" stroke-width="3"><!-- drawn for the subject: 6-12 shapes, one in --band-accent --></svg>
</div></section>
<section class="wrap"><p class="eyebrow">How it works</p><h2>A studio where the clay is yours</h2>
  <div class="cols"><div><h3>Wheel time</h3><p>Two hours a session, clay included up to 2 kg.</p></div></div></section>
<section class="alt"><div class="wrap"><h2>When the door is open</h2>
  <table class="hours"><tr data-day="1"><td>Monday</td><td>Closed</td></tr>
    <tr data-day="2" data-open="10" data-close="20"><td>Tuesday</td><td>10 am - 8 pm</td></tr></table></div></section>
<section class="wrap" id="classes"><h2>Classes</h2>
  <ul class="rows" style="padding:0"><li><div><h3>Beginners' wheel</h3><p>Six Thursdays.</p></div>
    <div>6:30 - 8:30 pm</div><div><strong>£140</strong> clay and firing included</div></li></ul></section>
</main>
<footer class="band"><div class="wrap" style="padding-block:32px">14 Kiln Lane, Leeds LS5</div></footer>
<script>
// The live detail: today's row, and whether the door is open right now.
const d = new Date(), row = document.querySelector(`[data-day="${d.getDay()}"]`);
if (row) { row.classList.add('today'); const o = +row.dataset.open, c = +row.dataset.close, h = d.getHours();
  document.getElementById('now').textContent = !o ? 'Closed today' :
    h < o ? `Closed right now - opens today at ${o}:00` : h < c ? `Open now - closes at ${c}:00` : 'Closed for today'; }
</script>
</body>
</html>
```

## Adapting it

- **Order**: band hero, how it works, hours and prices, the offer in
  detail, how to join on a second band, footer.
- **Headline**: what the visitor gets, one phrase in `<em>`. Not the
  organisation's name.
- **Prices**: three options side by side is the one place for cards; the
  recommended one on `--band` with `--on-band` text.
- **Numbers**: one row of three or four at most, each saying what it counts.
- **Mockup or app screen**: the screen in a `max-width: 390px` frame on a
  `--muted` page, in a real state.
