# Design directions when the `ui-design/...` tools are not offered

Read this only if `ui-design/design_brief` is not among your tools (the
native `gaiacpp` agent). Pick the direction whose use is closest to the
page, paste its CSS line into `<style>` unchanged, and follow its style
note. Each line holds the light theme, the dark theme and both font
stacks; every text colour in it passes 4.5:1 on its background. Then go on
with step 3 of the skill.

## Community

For a co-op, club, charity, repair shop or neighbourhood group. Style: Minimalism & Swiss Style - display: grid, gap: 2rem, font-family: sans-serif, color: #000 or #FFF, max-width: 1200px, clean borders, no box-shadow unless necessary

```css
:root{color-scheme:light dark;--bg:#ECFDF5;--fg:#064E3B;--card:#FFFFFF;--card-fg:#064E3B;--muted:#E8F1F3;--muted-fg:#475569;--border:#A7F3D0;--primary:#059669;--on-primary:#000000;--accent:#EA580C;--on-accent:#000000;--danger:#DC2626;--on-danger:#FFFFFF;--band:#174F3E;--on-band:#EFF5F3;--band-accent:#F8A478;--font-heading:"Newsreader", "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;--font-body:"Roboto", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E1613;--fg:#EBEFEE;--card:#16221E;--card-fg:#EBEFEE;--muted:#20322C;--muted-fg:#A4B7B1;--border:#304B42;--primary:#05A573;--on-primary:#0B0F14;--accent:#EA580C;--on-accent:#0B0F14;--danger:#E45B5B;--on-danger:#0B0F14;--band:#15372D;--on-band:#EFF5F3;--band-accent:#F47330;}}
```

## Growing and reuse

For gardening, compost, farming, cycling, recycling. Style: Organic Biophilic - border-radius: 16-24px (varied), background: earth tones, SVG organic shapes (blob), box-shadow: natural soft, color: #228B22 #8B4513 #87CEEB, texture overlays (subtle)

```css
:root{color-scheme:light dark;--bg:#F0FDF4;--fg:#14532D;--card:#FFFFFF;--card-fg:#14532D;--muted:#E8F0F1;--muted-fg:#475569;--border:#BBF7D0;--primary:#15803D;--on-primary:#FFFFFF;--accent:#A16207;--on-accent:#FFFFFF;--danger:#DC2626;--on-danger:#FFFFFF;--band:#174F2C;--on-band:#EFF5F1;--band-accent:#F6A42D;--font-heading:"Lora", "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;--font-body:"Raleway", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E1611;--fg:#EBEFED;--card:#16221A;--card-fg:#EBEFED;--muted:#203227;--muted-fg:#A4B7AB;--border:#304B3A;--primary:#199A4A;--on-primary:#0B0F14;--accent:#CD7D09;--on-accent:#0B0F14;--danger:#E45B5B;--on-danger:#0B0F14;--band:#153722;--on-band:#EFF5F1;--band-accent:#DC860A;}}
```

## Software business

For a software product, startup or company site. Style: Glassmorphism - backdrop-filter: blur(15px), background: rgba(255, 255, 255, 0.15), border: 1px solid rgba(255,255,255,0.2), -webkit-backdrop-filter: blur(15px), z-index layering for depth

```css
:root{color-scheme:light dark;--bg:#F8FAFC;--fg:#1E293B;--card:#FFFFFF;--card-fg:#1E293B;--muted:#E9EFF8;--muted-fg:#475569;--border:#E2E8F0;--primary:#2563EB;--on-primary:#FFFFFF;--accent:#EA580C;--on-accent:#000000;--danger:#DC2626;--on-danger:#FFFFFF;--band:#17294F;--on-band:#EFF1F5;--band-accent:#F46921;--font-heading:"Space Grotesk", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;--font-body:"DM Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E1016;--fg:#EBECEF;--card:#161A22;--card-fg:#EBECEF;--muted:#202532;--muted-fg:#A4AAB7;--border:#30384B;--primary:#4F81EF;--on-primary:#0B0F14;--accent:#EA580C;--on-accent:#0B0F14;--danger:#E24E4E;--on-danger:#0B0F14;--band:#152037;--on-band:#EFF1F5;--band-accent:#EA580C;}}
```

## Food

For a restaurant, cafe, bakery, recipes or events with food. Style: Vibrant & Block-based - display: flex/grid with large gaps (48px+), font-size: 32px+, background: animated patterns (CSS), color: neon/vibrant colors, animation: continuous pattern movement

```css
:root{color-scheme:light dark;--bg:#FEF3C7;--fg:#78350F;--card:#FFFFFF;--card-fg:#78350F;--muted:#EDEEF0;--muted-fg:#475569;--border:#FDE68A;--primary:#92400E;--on-primary:#FFFFFF;--accent:#92400E;--on-accent:#FFFFFF;--danger:#DC2626;--on-danger:#FFFFFF;--band:#4F2C17;--on-band:#F5F1EF;--band-accent:#EC803D;--font-heading:"Playfair Display SC", "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;--font-body:"Karla", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#16110E;--fg:#EFEDEB;--card:#221B16;--card-fg:#EFEDEB;--muted:#322720;--muted-fg:#B7ABA4;--border:#4B3A30;--primary:#D85F15;--on-primary:#0B0F14;--accent:#D85F15;--on-accent:#0B0F14;--danger:#E45B5B;--on-danger:#0B0F14;--band:#372215;--on-band:#F5F1EF;--band-accent:#EA6E22;}}
```

## Energy and data

For solar, batteries, a status page or any dashboard. Style: Organic Biophilic - border-radius: 16-24px (varied), background: earth tones, SVG organic shapes (blob), box-shadow: natural soft, color: #228B22 #8B4513 #87CEEB, texture overlays (subtle)

```css
:root{color-scheme:light dark;--bg:#ECFDF5;--fg:#064E3B;--card:#FFFFFF;--card-fg:#064E3B;--muted:#E8F1F3;--muted-fg:#475569;--border:#A7F3D0;--primary:#059669;--on-primary:#000000;--accent:#059669;--on-accent:#000000;--danger:#DC2626;--on-danger:#FFFFFF;--band:#174F3E;--on-band:#EFF5F3;--band-accent:#07D192;--font-heading:"Space Grotesk", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;--font-body:"DM Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#0E1613;--fg:#EBEFEE;--card:#16221E;--card-fg:#EBEFEE;--muted:#20322C;--muted-fg:#A4B7B1;--border:#304B42;--primary:#05A573;--on-primary:#0B0F14;--accent:#05A573;--on-accent:#0B0F14;--danger:#E45B5B;--on-danger:#0B0F14;--band:#15372D;--on-band:#EFF5F3;--band-accent:#05B47D;}}
```

## Creative

For a portfolio, studio, photographer, artist or personal site. Style: Motion-Driven - animation: @keyframes scroll-reveal, transform: translateY/X, Intersection Observer API, will-change: transform, scroll-behavior: smooth, animation-duration: 300-400ms

```css
:root{color-scheme:light dark;--bg:#FAFAFA;--fg:#09090B;--card:#FFFFFF;--card-fg:#09090B;--muted:#E8ECF0;--muted-fg:#475569;--border:#E4E4E7;--primary:#18181B;--on-primary:#FFFFFF;--accent:#2563EB;--on-accent:#FFFFFF;--danger:#DC2626;--on-danger:#FFFFFF;--band:#303036;--on-band:#F2F2F3;--band-accent:#799FF3;--font-heading:"Libre Bodoni", "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;--font-body:"Public Sans", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;}@media (prefers-color-scheme:dark){:root{--bg:#111113;--fg:#ECECEE;--card:#1A1A1E;--card-fg:#ECECEE;--muted:#26262B;--muted-fg:#A9A9B2;--border:#3A3A41;--primary:#868693;--on-primary:#0B0F14;--accent:#4F81EF;--on-accent:#0B0F14;--danger:#E45B5B;--on-danger:#0B0F14;--band:#242428;--on-band:#F2F2F3;--band-accent:#5D8BF0;}}
```

## Check before you answer

Without `ui-design/check_page`, read your file back once and fix:

- `<title>` and the viewport meta tag are there.
- The dark tokens are inside `@media (prefers-color-scheme: dark)`.
- No hex or `rgb()` colour outside `:root`; SVG uses `currentColor` or a token.
- Text on `--primary` is `--on-primary`, on `--accent` `--on-accent`, on
  `--band` `--on-band` or `--band-accent`. Never `--muted-fg` on `--muted`.
- Headings use `--font-heading`, the rest `--font-body`; five to seven font
  sizes, the largest at least 2.6rem.
- No `width` or grid track fixed above 300px; tables of four or more
  columns sit in an `overflow-x:auto` box.
- Every `<svg>` has `role="img"` and `aria-label`, or `aria-hidden="true"`.
- No placeholder text, no emoji as icons, no file loaded from the internet.
- No box style repeated more than ten times: change a section's form.
