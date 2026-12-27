# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Page → compact ref-addressable snapshot.

The observation format is the load-bearing performance decision. The model
prefills at ~387 tok/s on the reference box, so every token in a snapshot is
~2.6 ms of wall clock; a raw DOM dump or a screenshot costs thousands of
tokens per step where this costs a few hundred.

So the snapshot carries only what a decision needs: interactive elements,
visible, each with a stable ``ref`` the model cites back. Clicking resolves
``ref`` to a real selector — never coordinates, which a 4B model cannot
predict reliably.

The ref is stamped onto the element as ``data-gaia-ref`` so the follow-up
``click``/``type`` is an exact selector match rather than a re-scrape.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from gaia.browser.untrusted import fence, site_words

#: Attribute stamped on each snapshotted element; also the click selector.
REF_ATTR = "data-gaia-ref"

#: Attribute the browser pane's element picker stamps on what the user picked
#: (``p1``, ``p2`` ...). A snapshot clears and restamps ``REF_ATTR``, so picks
#: live in their own attribute and survive it.
PICK_ATTR = "data-gaia-pick"

#: Ceiling on elements returned in one snapshot. A page with more than this is
#: almost always a list/feed where the first N carry the affordances; the
#: snapshot says it truncated so the model knows to scroll or refine.
MAX_ELEMENTS = 120

#: Max characters of accessible name kept per element.
MAX_NAME_CHARS = 120

#: Max characters of link ``href`` kept per anchor element.
MAX_HREF_CHARS = 180

#: Max characters of readable page text returned with a snapshot. Separate from
#: the name cap on purpose — see the two helpers in the injected script.
MAX_TEXT_CHARS = 4000

#: Table extraction limits. A data table is worth its tokens; a page of them is
#: not, and a 200-row table would swamp the step on its own.
MAX_TABLES = 3
MAX_TABLE_ROWS = 30
MAX_TABLE_COLS = 12


# Visible text of every shadow root under ``root``. ``textContent`` would join
# neighbouring blocks into one word and include stylesheets.
_SHADOW_TEXT_JS = r"""(function shadowText(root) {
    let out = '';
    for (const el of root.querySelectorAll('*')) {
      if (!el.shadowRoot) continue;
      out += ' ';
      for (const node of el.shadowRoot.childNodes) {
        if (node.nodeType === Node.TEXT_NODE) out += node.data;
        if (node.nodeType !== Node.ELEMENT_NODE) continue;
        const display = getComputedStyle(node).display;
        if (display === 'none') continue;
        const gap = /^(inline|contents)/.test(display) ? '' : '\n';
        out += gap + (node.innerText || '') + gap;
      }
      out += shadowText(el.shadowRoot);
    }
    return out;
  })"""


# Collects interactive elements, stamps a ref on each, returns compact records.
#
# Runs in the page, not in Python, so the whole traversal is one CDP round trip
# instead of one per element. Skips hidden, zero-size, and `inert` subtrees the
# way a user's eye would.
_SNAPSHOT_JS = (
    """
(args) => {
  const { attr, gen, maxElements, maxNameChars, maxTextChars,
          maxTables, maxTableRows, maxTableCols } = args;
  const maxHrefChars = args.maxHrefChars || 180;
  const SELECTOR = [
    'a[href]', 'button', 'input', 'select', 'textarea',
    '[role=button]', '[role=link]', '[role=checkbox]', '[role=radio]',
    '[role=tab]', '[role=menuitem]', '[role=option]', '[role=switch]',
    '[role=textbox]', '[role=combobox]', '[role=searchbox]',
    '[contenteditable=""]', '[contenteditable=true]', '[onclick]',
  ].join(',');

  // Two caps, deliberately separate. `clean` is for an element's accessible
  // name; `squash` only normalises whitespace. Sharing one helper capped the
  // whole page text at the NAME length — 120 chars of a 63,000-char article —
  // because the later slice(0, maxTextChars) had nothing left to trim.
  const squash = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const clean = (s) => squash(s).slice(0, maxNameChars);

  const closestDeep = (el, sel) => {
    let cur = el;
    while (cur) {
      if (cur.nodeType === 1 && typeof cur.closest === 'function') {
        const hit = cur.closest(sel);
        if (hit) return hit;
      }
      const root = typeof cur.getRootNode === 'function' ? cur.getRootNode() : null;
      cur = root && root.host ? root.host : null;
    }
    return null;
  };
  const isDisabled = (el) =>
    Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || closestDeep(el, 'fieldset[disabled]'));
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const st = window.getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') return false;
    if (parseFloat(st.opacity || '1') < 0.05) return false;
    if (el.closest('[inert]')) return false;
    // Ancestor, not just self: a11y hiding is inherited, and modals /
    // carousels routinely wrap whole subtrees in aria-hidden.
    if (el.closest('[aria-hidden="true"]')) return false;
    return true;
  };

  // Keyed on the input's type, not its role: role="textbox" can sit on a password input.
  const isSecret = (el) => el.tagName.toLowerCase() === 'input'
    && (el.getAttribute('type') || '').toLowerCase() === 'password';

  // Accessible name, in roughly the order a screen reader resolves it.
  const nameOf = (el) => {
    const labelledby = el.getAttribute('aria-labelledby');
    if (labelledby) {
      const parts = labelledby.split(/\\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((n) => n.innerText || n.textContent || '');
      const joined = clean(parts.join(' '));
      if (joined) return joined;
    }
    const aria = clean(el.getAttribute('aria-label'));
    if (aria) return aria;
    if (el.id) {
      const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lab) { const t = clean(lab.innerText); if (t) return t; }
    }
    const wrapping = el.closest('label');
    if (wrapping) { const t = clean(wrapping.innerText); if (t) return t; }
    const text = clean(el.innerText || el.textContent);
    if (text) return text;
    // Not the name attribute: a form field name ("commit") is not what the control says.
    for (const a of ['placeholder', 'title', 'alt', 'value']) {
      if (a === 'value' && isSecret(el)) continue;
      const v = clean(el.getAttribute(a));
      if (v) return v;
    }
    return '';
  };

  const roleOf = (el) => {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button') return 'button';
    if (tag === 'select') return 'select';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (['submit', 'button', 'reset', 'image'].includes(t)) return 'button';
      if (t === 'checkbox') return 'checkbox';
      if (t === 'radio') return 'radio';
      if (t === 'password') return 'password';
      if (['file', 'range', 'color', 'date', 'time'].includes(t)) return t;
      return 'textbox';
    }
    return 'clickable';
  };

  // Collect across shadow roots too. A web component's controls live inside
  // its shadow tree, where querySelectorAll on the document cannot see them —
  // a device panel built that way returned zero elements, so the agent
  // reported a page with nothing on it.
  const collect = (root, out) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.matches(SELECTOR)) out.push(el);
      if (el.shadowRoot) collect(el.shadowRoot, out);
    }
    return out;
  };

  const shadowText = """
    + _SHADOW_TEXT_JS
    + """;

  // Clear refs from any previous snapshot (including open shadow trees) so stale ids never resolve.
  const clearRefs = (root) => {
    root.querySelectorAll('[' + attr + ']').forEach((el) => el.removeAttribute(attr));
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) clearRefs(el.shadowRoot);
    }
  };
  clearRefs(document);

  const out = [];
  let truncated = false;
  let n = 0;
  for (const el of collect(document, [])) {
    if (!visible(el)) continue;
    if (out.length >= maxElements) { truncated = true; break; }
    const ref = 'g' + gen + 'e' + (++n);
    el.setAttribute(attr, ref);
    const rec = { ref, role: roleOf(el), name: nameOf(el) };
    // What the control shows, when its accessible name says something else.
    const shown = clean(el.innerText || el.textContent)
      || (isSecret(el) ? '' : clean(el.getAttribute('value')));
    if (shown && shown !== rec.name) rec.shown = shown;
    // Three buttons all labelled "Select" are indistinguishable to the model.
    // Carry the row's own text so it can tell which account it is choosing.
    const holder = el.closest('li,tr,[role=row],[role=listitem],div');
    if (holder) {
      const around = squash(holder.innerText || '');
      if (around && around !== rec.name && around.length <= 160) rec.context = around;
    }
    if (isDisabled(el)) rec.disabled = true;
    if (el.checked || el.getAttribute('aria-checked') === 'true') rec.checked = true;
    if (el.getAttribute('aria-selected') === 'true') rec.selected = true;
    const tag = el.tagName.toLowerCase();
    const role = rec.role;
    if (tag === 'a') {
      const rawHref = (el.getAttribute('href') || '').trim();
      const rawLower = rawHref.toLowerCase();
      if (
        rawHref &&
        !rawLower.startsWith('javascript:') &&
        !rawLower.startsWith('mailto:') &&
        !rawHref.startsWith('#')
      ) {
        const resolved = squash(el.href || rawHref);
        const resolvedLower = resolved.toLowerCase();
        if (
          resolved &&
          !resolvedLower.startsWith('javascript:') &&
          !resolvedLower.startsWith('mailto:')
        ) {
          rec.href = resolved.slice(0, maxHrefChars);
        }
      }
    }
    if (tag === 'input' || tag === 'textarea') {
      const v = clean(el.value);
      // Never echo a password back into the model's context. For a checkbox
      // or radio the `checked` flag already carries the state, and the value
      // ('on') is pure noise.
      const noisy = isSecret(el) || role === 'password' || role === 'checkbox' || role === 'radio';
      if (v && !noisy) rec.value = v;
    }
    if (tag === 'select') {
      rec.options = Array.from(el.options).slice(0, 20).map((o) => clean(o.label || o.value));
      // Report what is currently chosen, so the model can verify a selection
      // took rather than guessing from the options list.
      rec.option_count = el.options.length;
      rec.value = Array.from(el.selectedOptions).slice(0, 8).map((o) => clean(o.label || o.value)).join(', ');
    }
    out.push(rec);
  }

  // Tables, kept as a grid. Flattening a forecast or price table into prose
  // destroys the row/column association the numbers only mean anything inside
  // — which is exactly where a model starts inventing values. `fetch_page`
  // has had an extract="tables" mode all along; a live browser should not be
  // worse at the thing it was opened for.
  const tables = [];
  for (const t of document.querySelectorAll('table')) {
    if (!visible(t)) continue;
    const rows = [];
    for (const r of [...t.rows].slice(0, maxTableRows)) {
      const cells = [...r.cells].slice(0, maxTableCols).map((c) => clean(c.innerText));
      if (cells.some((c) => c)) rows.push(cells);
    }
    // Two rows is the floor for a data table; one row is usually layout.
    if (rows.length >= 2) tables.push(rows);
    if (tables.length >= maxTables) break;
  }

  return {
    url: location.href,
    title: document.title || '',
    tables,
    elements: out,
    truncated,
    // Readable page text, capped. Gives the model page content without a
    // second round trip, and without the markup a raw DOM dump would carry.
    // Shadow roots do not contribute to body.innerText, so a component's own
    // content is missing from the page text even when its controls are
    // listed — a device panel showed its Reboot button but not the serial
    // number printed right next to it.
    text: squash(
      ((document.body && document.body.innerText) || '') + ' ' + shadowText(document)
    ).slice(0, maxTextChars),
  };
}
"""
)


# Finds text anywhere in the page and returns what surrounds each hit. Takes
# ``[query, context]``. Shadow roots are included: a web component's content
# is not part of body.innerText, so searching without it misses exactly the
# text a snapshot could not show either.
_FIND_JS = (
    r"""([q, ctx]) => {
    const shadowText = """
    + _SHADOW_TEXT_JS
    + r""";
    const text = ((document.body && document.body.innerText) || '')
               + shadowText(document);
    const hay = text.toLowerCase();
    const needle = q.toLowerCase();
    const hits = [];
    let i = hay.indexOf(needle);
    while (i !== -1 && hits.length < 10) {
      hits.push(text.slice(Math.max(0, i - ctx), i + needle.length + ctx)
                    .replace(/\s+/g, ' ').trim());
      i = hay.indexOf(needle, i + needle.length);
    }
    return {matches: hits, total: hits.length,
            page_chars: text.length};
}"""
)


def merge_frames(
    main: Dict[str, Any],
    subframes: List[Tuple[Any, Dict[str, Any]]],
    gen: int,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Merge per-frame snapshots into one, and say which frame issued each ref.

    Support portals, payment fields and embedded widgets live in iframes, and
    a document-level query cannot see into one, so each frame is snapshotted
    on its own. ``subframes`` is ``(frame_key, snap)`` in document order, for
    the frames that could be read; ``frame_key`` is whatever the driver needs
    to reach that frame again. A frame ref is rewritten ``g4e3`` -> ``g4f1e3``
    so an action knows which frame to look in; the main frame keeps ``g4e3``.

    Returns the merged snapshot (``main``, extended in place) and
    ``{ref: frame_key}`` for the refs that came from a frame.
    """
    frames_by_ref: Dict[str, Any] = {}
    main.setdefault("elements", [])
    for index, (key, sub) in enumerate(subframes, 1):
        for el in sub.get("elements") or []:
            el["ref"] = el["ref"].replace(f"g{gen}e", f"g{gen}f{index}e", 1)
            frames_by_ref[el["ref"]] = key
            main["elements"].append(el)
        if sub.get("text"):
            main["text"] = (main.get("text") or "") + "\n" + sub["text"]
        main.setdefault("tables", []).extend(sub.get("tables") or [])
    return main, frames_by_ref


def in_frame_ref(ref: str) -> str:
    """``g4f2e7`` -> ``g4e7``: inside its frame an element carries the plain ref."""
    return re.sub(r"^g(\d+)f\d+e(\d+)$", r"g\1e\2", ref)


def snapshot_args(generation: int = 0) -> Dict[str, Any]:
    """Arguments passed into :data:`_SNAPSHOT_JS`."""
    return {
        "attr": REF_ATTR,
        "gen": generation,
        "maxElements": MAX_ELEMENTS,
        "maxNameChars": MAX_NAME_CHARS,
        "maxHrefChars": MAX_HREF_CHARS,
        "maxTextChars": MAX_TEXT_CHARS,
        "maxTables": MAX_TABLES,
        "maxTableRows": MAX_TABLE_ROWS,
        "maxTableCols": MAX_TABLE_COLS,
    }


#: A ref carries the snapshot that issued it, and the frame when it came from
#: an iframe: ``g4e12`` is element 12 of snapshot 4, ``g4f2e12`` the same from
#: frame 2. ``g4e12`` is element 12 of
#: snapshot 4. Without the generation, every page numbers its elements from e1,
#: so a ref held over from the previous page silently resolves to a DIFFERENT
#: element — a live run clicked "e2" three times expecting one control and
#: bounced between two pages, because e2 meant "Back to shop" on one and
#: "Widget B" on the other. Scoping the ref turns that into an honest "not on
#: the page any more", which the model already knows how to recover from.
_REF_RE = re.compile(r"^g\d+(?:f\d+)?e\d+$")

#: An element the user picked in the browser pane: ``p1``, ``p2`` ...
_PICK_REF_RE = re.compile(r"^p\d{1,6}$")


def is_pick_ref(ref: str) -> bool:
    """True for a ref the user's pick made (``p1``), not a snapshot."""
    return bool(ref) and bool(_PICK_REF_RE.match(ref))


def as_ref(ref: str) -> str:
    """The ref in what the model sent: small models copy the whole line, ``g1e1 button "Go"``."""
    first = ref.split(maxsplit=1)[0] if isinstance(ref, str) and ref.strip() else ref
    if first and (_REF_RE.match(first) or _PICK_REF_RE.match(first)):
        return first
    return ref


def ref_selector(ref: str) -> str:
    """CSS selector addressing the element stamped with ``ref``."""
    # Whitelist, not escaping: this is interpolated into a CSS selector, so
    # model-supplied text must never reach it.
    if is_pick_ref(ref):
        return f'[{PICK_ATTR}="{ref}"]'
    if not ref or not _REF_RE.match(ref):
        raise ValueError(
            f"Invalid element ref {ref!r}. Refs look like 'g4e12' and come "
            "from browser_snapshot(), or 'p1' for an element the user picked."
        )
    return f'[{REF_ATTR}="{ref}"]'


def render(snap: Dict[str, Any], include_text: bool = True) -> str:
    """Render a snapshot for the model.

    One line per element — ``ref role "name"`` — which is the cheapest form
    that still lets the model say which thing it means.
    """
    lines: List[str] = [
        f"Page: {snap.get('title') or '(untitled)'}",
        f"URL: {snap.get('url', '')}",
        "",
    ]

    notes: List[str] = []
    notes.extend(str(line) for line in snap.get("already_pressed") or ())
    if snap.get("step_note"):
        notes.append(str(snap["step_note"]))
    if snap.get("unread_frames"):
        notes.append(
            "Not read: frames from "
            + ", ".join(site_words(str(o)) for o in snap["unread_frames"])
            + ", because the user has not approved those sites. browser_snapshot "
            "asks the user before reading them."
        )

    if snap.get("elements"):
        # Outside the fence: the model is told not to follow what is inside it.
        notes.append(
            "To act on an element below, pass its ref to browser_click or "
            "browser_type."
        )

    if not (snap.get("elements") or snap.get("text") or snap.get("tables")):
        notes.append(
            "The page shows nothing GAIA can read yet. It may still be filling in, "
            "so read it again before deciding that an earlier step failed."
        )

    if snap.get("dialog"):
        lines.insert(
            2,
            f"A browser dialog appeared and was declined — {snap['dialog']}. "
            "Nothing was confirmed; say so rather than assuming the action ran.",
        )

    elements = snap.get("elements") or []
    if elements:
        lines.append(f"Interactive elements ({len(elements)}):")
        for el in elements:
            bits = [f"  {el['ref']} {el.get('role', '?')}"]
            name = el.get("name")
            if name:
                bits.append(f'"{name}"')
            if el.get("href"):
                bits.append(f"-> {str(el['href'])[:MAX_HREF_CHARS]}")
            if el.get("value"):
                bits.append(f"(value: {el['value']})")
            if el.get("options"):
                shown = el["options"][:8]
                more = el.get("option_count", len(el["options"])) - len(shown)
                tail = f" and {more} more" if more > 0 else ""
                bits.append(f"(options: {', '.join(shown)}{tail})")
            if el.get("checked"):
                bits.append("(checked)")
            if el.get("selected"):
                bits.append("(selected)")
            if el.get("context"):
                bits.append(f"— in: {el['context']}")
            if el.get("disabled"):
                bits.append("(disabled)")
            lines.append(" ".join(bits))
    else:
        lines.append("Interactive elements: none found.")

    if snap.get("truncated"):
        lines.append(f"  ... truncated at {MAX_ELEMENTS} elements — the page has more.")

    for i, rows in enumerate(snap.get("tables") or [], 1):
        lines.extend(["", f"Table {i} ({len(rows)} rows):"])
        for row in rows:
            lines.append("  " + " | ".join(row))
        if len(rows) >= 30:
            lines.append("  ... more rows not shown")

    if include_text and snap.get("text"):
        lines.extend(["", "Page text:", snap["text"]])

    page = fence("web page", "What the page showed.", "\n".join(lines))
    return "\n".join([*notes, page])
