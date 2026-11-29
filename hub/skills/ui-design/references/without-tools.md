# Design directions when the `ui-design/...` tools are not offered

Read this only if `ui-design/design_brief` is not among your tools (the
native `gaiacpp` agent). Pick the direction whose use is closest to the
page, paste its CSS line into `<style>` unchanged, and follow its style
note. Each line holds the light theme, the dark theme and both font
stacks; every text colour in it passes 4.5:1 on its background. Then go on
with step 2 of the skill.

## Local service

For a repair shop, trade, co-op, club or neighbourhood business. Style: Flat Design - box-shadow: none, background: solid color, border-radius: 0-4px, color: solid (no gradients), fill: solid, stroke: 1-2px, font: bold sans-serif, icons: simplified SVG

```css
:root{color-scheme:light dark;--bg:#EFF6FF;--fg:#1E3A8A;--card:#FFFFFF;--card-fg:#1E3A8A;--muted:#E9EEF6;--muted-fg:#475569;--border:#BFDBFE;--primary:#1E40AF;--on-primary:#FFFFFF;--accent:#EA580C;--on-accent:#000000;--danger:#DC2626;--on-danger:#FFFFFF;--font-heading:"Poppins", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;--font-body:"Open Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E1016;--fg:#EBECEF;--card:#161922;--card-fg:#EBECEF;--muted:#202432;--muted-fg:#A4A8B7;--border:#30364B;--primary:#6381E4;--on-primary:#0B0F14;--accent:#EA580C;--on-accent:#0B0F14;--danger:#E24E4E;--on-danger:#0B0F14;}}
```

## Energy and outdoors

For solar, climate, gardening, farming, sustainability. Style: Organic Biophilic - border-radius: 16-24px (varied), background: earth tones, SVG organic shapes (blob), box-shadow: natural soft, color: #228B22 #8B4513 #87CEEB, texture overlays (subtle)

```css
:root{color-scheme:light dark;--bg:#ECFDF5;--fg:#064E3B;--card:#FFFFFF;--card-fg:#064E3B;--muted:#E8F1F3;--muted-fg:#475569;--border:#A7F3D0;--primary:#059669;--on-primary:#000000;--accent:#059669;--on-accent:#000000;--danger:#DC2626;--on-danger:#FFFFFF;--font-heading:"Fira Code", ui-monospace, "SF Mono", "Cascadia Code", Menlo, Consolas, monospace;--font-body:"Fira Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E1613;--fg:#EBEFEE;--card:#16221E;--card-fg:#EBEFEE;--muted:#20322C;--muted-fg:#A4B7B1;--border:#304B42;--primary:#05A573;--on-primary:#0B0F14;--accent:#05A573;--on-accent:#0B0F14;--danger:#E45B5B;--on-danger:#0B0F14;}}
```

## Business

For a company site, software product, pitch deck or anything unsure. Style: Accessible & Ethical - color-contrast: 7:1+, font-size: 16px+, outline: 3-4px on :focus-visible, aria-label, role attributes, @media (prefers-reduced-motion), touch-target: 44x44px, cursor: pointer

```css
:root{color-scheme:light dark;--bg:#F8FAFC;--fg:#020617;--card:#FFFFFF;--card-fg:#020617;--muted:#E8ECF1;--muted-fg:#475569;--border:#E2E8F0;--primary:#0F172A;--on-primary:#FFFFFF;--accent:#0369A1;--on-accent:#FFFFFF;--danger:#DC2626;--on-danger:#FFFFFF;--font-heading:"Plus Jakarta Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;--font-body:"Plus Jakarta Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E1016;--fg:#EBECEF;--card:#161A22;--card-fg:#EBECEF;--muted:#202532;--muted-fg:#A4A9B7;--border:#30384B;--primary:#6683C8;--on-primary:#0B0F14;--accent:#0490DD;--on-accent:#0B0F14;--danger:#E24E4E;--on-danger:#0B0F14;}}
```

## Food

For a restaurant, cafe, bakery, recipes or events with food. Style: Vibrant & Block-based - display: flex/grid with large gaps (48px+), font-size: 32px+, background: animated patterns (CSS), color: neon/vibrant colors, animation: continuous pattern movement

```css
:root{color-scheme:light dark;--bg:#FEF2F2;--fg:#450A0A;--card:#FFFFFF;--card-fg:#450A0A;--muted:#F0EDF1;--muted-fg:#475569;--border:#FECACA;--primary:#DC2626;--on-primary:#FFFFFF;--accent:#A16207;--on-accent:#FFFFFF;--danger:#DC2626;--on-danger:#FFFFFF;--font-heading:"Playfair Display SC", "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;--font-body:"Karla", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#160E0E;--fg:#EFEBEB;--card:#221616;--card-fg:#EFEBEB;--muted:#322020;--muted-fg:#B7A4A4;--border:#4B3030;--primary:#E24E4E;--on-primary:#0B0F14;--accent:#BE7408;--on-accent:#0B0F14;--danger:#E24E4E;--on-danger:#0B0F14;}}
```

## Wellness

For health, beauty, yoga, therapy, calm personal services. Style: Soft UI Evolution - box-shadow: softer multi-layer (0 2px 4px), background: improved contrast pastels, border-radius: 8-12px, animation: 200-300ms smooth, outline: 2-3px on focus, contrast: 4.5:1+

```css
:root{color-scheme:light dark;--bg:#FDF2F8;--fg:#831843;--card:#FFFFFF;--card-fg:#831843;--muted:#F1EEF5;--muted-fg:#475569;--border:#FBCFE8;--primary:#EC4899;--on-primary:#000000;--accent:#8B5CF6;--on-accent:#000000;--danger:#DC2626;--on-danger:#FFFFFF;--font-heading:"Lora", "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;--font-body:"Raleway", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#160E12;--fg:#EFEBED;--card:#22161C;--card-fg:#EFEBED;--muted:#322029;--muted-fg:#B7A4AD;--border:#4B303D;--primary:#EC4899;--on-primary:#0B0F14;--accent:#956AF7;--on-accent:#0B0F14;--danger:#E24E4E;--on-danger:#0B0F14;}}
```

## Data

For an analytics dashboard, status page, monitoring or finance screen. Style: Data-Dense Dashboard - display: grid, grid-template-columns: repeat(12, 1fr), gap: 8px, padding: 12px, font-size: 12-14px, overflow: auto for tables, compact card design, sticky headers

```css
:root{color-scheme:light dark;--bg:#F8FAFC;--fg:#1E3A8A;--card:#FFFFFF;--card-fg:#1E3A8A;--muted:#E9EEF6;--muted-fg:#475569;--border:#DBEAFE;--primary:#1E40AF;--on-primary:#FFFFFF;--accent:#D97706;--on-accent:#000000;--danger:#DC2626;--on-danger:#FFFFFF;--font-heading:"Fira Code", ui-monospace, "SF Mono", "Cascadia Code", Menlo, Consolas, monospace;--font-body:"Fira Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E1016;--fg:#EBECEF;--card:#161922;--card-fg:#EBECEF;--muted:#202432;--muted-fg:#A4A8B7;--border:#30364B;--primary:#6381E4;--on-primary:#0B0F14;--accent:#D97706;--on-accent:#0B0F14;--danger:#E24E4E;--on-danger:#0B0F14;}}
```

## Creative

For a portfolio, studio, photographer, artist or personal site. Style: Motion-Driven - animation: @keyframes scroll-reveal, transform: translateY/X, Intersection Observer API, will-change: transform, scroll-behavior: smooth, animation-duration: 300-400ms

```css
:root{color-scheme:light dark;--bg:#FAFAFA;--fg:#09090B;--card:#FFFFFF;--card-fg:#09090B;--muted:#E8ECF0;--muted-fg:#475569;--border:#E4E4E7;--primary:#18181B;--on-primary:#FFFFFF;--accent:#2563EB;--on-accent:#FFFFFF;--danger:#DC2626;--on-danger:#FFFFFF;--font-heading:"Caveat", "Snell Roundhand", "Segoe Script", "Brush Script MT", cursive;--font-body:"Quicksand", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#111113;--fg:#ECECEE;--card:#1A1A1E;--card-fg:#ECECEE;--muted:#26262B;--muted-fg:#A9A9B2;--border:#3A3A41;--primary:#868693;--on-primary:#0B0F14;--accent:#4F81EF;--on-accent:#0B0F14;--danger:#E45B5B;--on-danger:#0B0F14;}}
```

## Learning

For a school, course, children's product or tutorial. Style: Claymorphism - border-radius: 16-24px, border: 3-4px solid, box-shadow: inset -2px -2px 8px, 4px 4px 8px, background: pastel-gradient, animation: soft bounce (cubic-bezier 0.34, 1.56)

```css
:root{color-scheme:light dark;--bg:#EEF2FF;--fg:#1E1B4B;--card:#FFFFFF;--card-fg:#1E1B4B;--muted:#EBEEF8;--muted-fg:#475569;--border:#C7D2FE;--primary:#4F46E5;--on-primary:#FFFFFF;--accent:#EA580C;--on-accent:#000000;--danger:#DC2626;--on-danger:#FFFFFF;--font-heading:"Crimson Pro", "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;--font-body:"Atkinson Hyperlegible", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E0E16;--fg:#ECEBEF;--card:#171622;--card-fg:#ECEBEF;--muted:#212032;--muted-fg:#A5A4B7;--border:#31304B;--primary:#827CED;--on-primary:#0B0F14;--accent:#EA580C;--on-accent:#0B0F14;--danger:#E24E4E;--on-danger:#0B0F14;}}
```

## Colours you add yourself

Without `ui-design/check_contrast`, stay on the tokens: text is `--fg`,
`--card-fg` or `--muted-fg`; text on a `--primary` or `--accent` fill is
`--on-primary` or `--on-accent`. Do not put `--muted-fg` on `--muted`, or
`--primary` text on `--accent`.
