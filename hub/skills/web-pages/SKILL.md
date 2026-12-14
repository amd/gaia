---
name: web-pages
description: Build a tracker, dashboard, planner, calculator, game, report or small tool the user can use right in GAIA, when no file format is named — one self-contained .html that opens beside the chat, runs its scripts and keeps what the user enters in GAIA. Use when the user asks to build, make or write such a thing, or asks for a web page or HTML. Not for a website project, a server or a change to a codebase.
license: MIT
version: 1.0.0
metadata:
  gaia:
    security_tier: community
    tools_required:
      - write_file
      - read_file
    provenance:
      source: starter-pack
---

# Web pages

A page GAIA writes opens beside the chat as a running app. The user clicks,
types and comes back to it later, so it has to work on the first open and
still hold their data next week. Everything below serves that.

## Procedure

1. **One file.** Write a single `.html` file with `write_file`, in the chat's
   folder unless the user names a place. Put the CSS in a `<style>` and the
   code in a `<script>` inside it. No server, no Python, no build step, no
   second file: images are inline SVG or `data:` URIs. Give it a `<title>`.
2. **Keep the user's data in GAIA.** A page that tracks, plans or scores
   anything must remember it. Use `gaia.storage`, which GAIA saves in its own
   database for this page:

   ```js
   const store = window.gaia?.storage ?? {
     // Opened outside GAIA: the browser's own storage.
     get: async (k) => JSON.parse(localStorage.getItem(k) ?? 'null'),
     set: async (k, v) => localStorage.setItem(k, JSON.stringify(v)),
     delete: async (k) => localStorage.removeItem(k),
   };
   let items = [];
   async function save() { await store.set('items', items); }
   async function start() {
     items = (await store.get('items')) ?? [];
     render();
   }
   start();
   ```

   Values are any JSON, up to 5 MB per page. Load before the first render,
   save after every change, and keep key names stable: when you edit the page
   later, the saved data must still load. `localStorage` also works inside
   GAIA and is saved the same way.
3. **Libraries are optional.** Plain JavaScript, `<canvas>` and inline SVG
   draw charts well and always work. When a library earns its place, load it
   over `https` from `cdn.jsdelivr.net` or `cdnjs.cloudflare.com` with an
   exact version (`chart.js@4.4.1`). It loads only while the chat's internet
   is on, so check for it (`if (window.Chart)`) and show the numbers as a
   table when it is missing.
4. **What a page cannot do.** It cannot reach GAIA, the user's files or
   anything on `http://` (that includes `localhost`), and it cannot submit a
   form anywhere: handle `submit` with `preventDefault()`. Call public web
   services only over `https`, and only when the user asked for live data.
5. **Fit the pane.** The page opens about 500 px wide beside the chat and
   full width in its own window: use a fluid layout that works at both. Use
   system fonts, follow `prefers-color-scheme` for dark and light, give
   every icon-only button an `aria-label`, and let forms work from the
   keyboard.
6. **Check before reporting.** Read the file back with `read_file` and walk
   through one real use, line by line: the page loads, the user clicks the
   first control, the data is saved, the page reloads. At each step check
   that:
   - an event listener is attached to an element that exists at that moment
     (attach after you create the elements, or listen on their container);
   - the state a handler tests (a "running" flag, a selected item) is set
     somewhere before the handler needs it;
   - numbers agree with what was asked (rows times columns, items per
     group) and a "best" or "record" keeps the better result, not the latest;
   - the keys and value shapes saved are the ones loaded.
   Fix what fails, then read it again.
7. **Report.** Give the file name and say it is open beside the chat and
   keeps what the user enters. It is already running there: don't open it
   in a browser, write no helper script, and don't ask the user to copy it
   anywhere.

## When the user edits

The user may edit the page in GAIA's Source view while you work. Read the
file before changing it, change only what was asked, and keep the storage
keys so nothing the user saved is lost.
