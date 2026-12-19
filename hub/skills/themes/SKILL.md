---
name: themes
description: Create, customize, and package custom GAIA Agent UI themes with color palettes and optional Home or Chat wallpapers under ~/.gaia/themes/. Use when the user asks to create a theme, make a custom theme, restyle GAIA, pick custom colors, or add a Home or Chat wallpaper.
license: MIT
version: 1.0.0
metadata:
  gaia:
    security_tier: community
    tools_required:
      - read_file
      - write_file
      - edit_file
      - get_file_info
    provenance:
      source: starter-pack
---

# Custom Agent UI Themes

GAIA loads user-installed themes from `~/.gaia/themes/<theme-id>/theme.json`
(or `$GAIA_HOME/themes/<theme-id>/theme.json` when `GAIA_HOME` is set).

## Before Writing

Briefly clarify any unspecified direction before creating files:

- **Mode:** Dark, Light, or a paired Light + Dark set.
- **Palette feel:** Mood, reference colors, or inspiration (for example warm paper, forest slate, retro terminal, or a favorite brand palette).
- **Wallpapers:** None (default), Home, Chat, or both. Leave wallpapers unset unless the user asks for them.

If the user already gave a clear brief, go straight ahead and build it.

## Bundle Layout

```text
~/.gaia/themes/<theme-id>/
  theme.json
  assets/<wallpaper>.svg   # optional local wallpaper assets
```

- `id` must be 1–64 lowercase letters, digits, hyphens, or underscores starting with a letter or digit.
- Reserved built-in IDs cannot be reused: `default`, `stone`, `marble`, `glacier`, `forest`, `sage`, `basalt`, `gold`, `dusk`, `custom`.
- For paired Light + Dark variants, create two folders (such as `oregon-light` and `oregon-dark`) that share the exact same `label`, with `"mode": "light"` in one and `"mode": "dark"` in the other. GAIA groups them under one picker card and switches automatically when the user toggles Light/Dark.

## `theme.json` Schema

JSONC (comments and trailing commas) is accepted. Unknown fields are ignored, and files must be 64 KiB or smaller.

```json
{
  "id": "pacific-pine",
  "label": "Pacific Pine",
  "mode": "dark",
  "description": "Deep evergreen canvas with misty sage text",
  "seeds": {
    "background": "#101D18",
    "foreground": "#E9F1EC",
    "primary": "#58B37C",
    "primaryForeground": "#0A1410",
    "sidebar": "#0C1713",
    "card": "#172821",
    "border": "#365044",
    "codeBackground": "#0A130F",
    "codeForeground": "#E4EFE9",
    "codeAccent": "#7BD69E",
    "success": "#5FD07A",
    "warning": "#E6B85C",
    "error": "#F27D7D"
  },
  "wallpapers": {
    "home": { "src": "assets/pine.svg", "opacity": 0.55, "rendering": "auto" },
    "chat": { "src": "assets/pine.svg", "opacity": 0.2, "rendering": "auto" }
  }
}
```

### Color Rules

- Core seeds (`background`, `foreground`, `primary`, `primaryForeground`) and most extra seeds accept opaque `#rgb` or `#rrggbb` hex values only.
- `border` and `homeGlow` also accept `#rrggbbaa`.
- Aim for WCAG AA readability (`>= 4.5:1` for body text over `background` and `card`, `>= 3:1` for `primary` accents). GAIA also adjusts foreground, muted, accent, and border tokens at runtime so text stays readable.

### Wallpaper Rules

- `src` must be a relative path inside the theme folder (no URLs, absolute paths, `..`, or escaping symlinks).
- Allowed formats: `.svg` (up to 512 KiB), `.webp`, `.png`, `.jpg`, `.jpeg` (up to 4 MiB). `.gif` is rejected.
- SVGs must be well-formed UTF-8 XML with an `<svg>` root and no `<!DOCTYPE>`, `<!ENTITY>`, `<script>`, `<foreignObject>`, inline event handlers (`on*`), external `href`/`src` links, or `@import` / external `url(...)` rules.
- `opacity` is in `(0, 1]` (keep Chat wallpaper opacity subtle, usually `0.15`–`0.30`). `rendering` is `"auto"` or `"pixelated"`.

## After Writing

1. Use `write_file` to create `theme.json` (and any local SVG assets), `read_file` to inspect an existing theme before tweaking it, and `edit_file` for targeted adjustments.
2. Check the files with `get_file_info` (or re-read `theme.json` with `read_file`) to make sure paths, sizes, and JSON syntax are valid.
3. Never claim the active theme switched automatically — GAIA refreshes the list without changing what the user is looking at.
4. Tell the user to open **Settings → General → Colors**, click their new theme card under **Custom themes** to apply it, and note they can export it as a `.zip` from the card or revert to **Warm gray** anytime.
