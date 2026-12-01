// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The live GAIA agent cursor overlay. cursor.cjs runs this function in a CDP
// isolated world on the pane page, so page scripts cannot see its variables,
// style it, or intercept pointer events. All visuals live inside a closed
// shadow root on a non-interactive fixed host element.

(function startAgentCursor(_cfg) {
  "use strict";
  if (globalThis.__gaiaAgentCursor) globalThis.__gaiaAgentCursor.destroy();

  const host = document.createElement("gaia-agent-cursor");
  host.style.cssText = "all:initial;position:fixed;inset:0;pointer-events:none;z-index:2147483647;display:block;";
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `<style>
    .ring{
      position:fixed;
      box-sizing:border-box;
      pointer-events:none;
      border:2px solid rgba(37,99,235,.88);
      background:rgba(37,99,235,.09);
      border-radius:6px;
      box-shadow:0 0 0 3px rgba(37,99,235,.16);
      opacity:0;
      transition:opacity 160ms ease,left 180ms cubic-bezier(.22,1,.36,1),top 180ms cubic-bezier(.22,1,.36,1),width 180ms cubic-bezier(.22,1,.36,1),height 180ms cubic-bezier(.22,1,.36,1);
    }
    .ring.visible{opacity:1}
    .ripple{
      position:fixed;
      width:28px;
      height:28px;
      margin-left:-14px;
      margin-top:-14px;
      border-radius:50%;
      border:2px solid rgba(37,99,235,.88);
      background:rgba(37,99,235,.18);
      pointer-events:none;
      opacity:0;
      transform:scale(.35);
    }
    @keyframes gaia-cursor-ripple{
      0%{opacity:.92;transform:scale(.35)}
      100%{opacity:0;transform:scale(1.85)}
    }
    .ripple.active{animation:gaia-cursor-ripple 360ms cubic-bezier(.22,1,.36,1) forwards}
    .cursor{
      position:fixed;
      left:0;
      top:0;
      pointer-events:none;
      will-change:transform,opacity;
      opacity:0;
      transition:transform 200ms cubic-bezier(.22,1,.36,1),opacity 180ms ease;
    }
    .cursor.visible{opacity:1}
    .cursor.instant{transition:opacity 180ms ease}
    .pointer{
      display:block;
      width:22px;
      height:22px;
      filter:drop-shadow(0 2px 4px rgba(0,0,0,.28));
    }
    .pill{
      display:inline-flex;
      align-items:center;
      gap:5px;
      margin-left:14px;
      margin-top:-4px;
      padding:2px 8px;
      border-radius:9999px;
      background:rgba(15,23,42,.92);
      color:#f8fafc;
      font:600 11px/1.35 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;
      letter-spacing:.01em;
      box-shadow:0 2px 8px rgba(0,0,0,.24);
      border:1px solid rgba(255,255,255,.16);
      white-space:nowrap;
      max-width:240px;
      overflow:hidden;
      text-overflow:ellipsis;
    }
    .label{
      overflow:hidden;
      text-overflow:ellipsis;
    }
    .dot{
      width:6px;
      height:6px;
      border-radius:50%;
      background:#38bdf8;
      flex:none;
    }
    @keyframes gaia-cursor-think{
      0%,100%{opacity:1;transform:scale(1)}
      50%{opacity:.4;transform:scale(.75)}
    }
    .dot.thinking{
      background:#fbbf24;
      animation:gaia-cursor-think 1.1s ease-in-out infinite;
    }
  </style>
  <div class="ring"></div>
  <div class="ripple"></div>
  <div class="cursor">
    <svg class="pointer" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
      <path d="M4.5 3.5L19.5 11.2L12.6 13.1L9.8 19.8L4.5 3.5Z" fill="#2563eb" stroke="#ffffff" stroke-width="1.8" stroke-linejoin="round"/>
    </svg>
    <div class="pill"><span class="dot"></span><span class="label">GAIA</span></div>
  </div>`;

  const ring = root.querySelector(".ring");
  const ripple = root.querySelector(".ripple");
  const cursor = root.querySelector(".cursor");
  const dotEl = root.querySelector(".dot");
  const labelEl = root.querySelector(".label");

  (document.documentElement || document).appendChild(host);

  let shown = false;

  function targetRectAt(x, y) {
    if (typeof document.elementFromPoint !== "function") return null;
    const el = document.elementFromPoint(x, y);
    if (!el || el === host || el === document.documentElement || el === document.body) return null;
    const r = el.getBoundingClientRect();
    const vw = window.innerWidth || 0;
    const vh = window.innerHeight || 0;
    if (r.width < 2 || r.height < 2) return null;
    if (vw > 0 && vh > 0 && r.width >= vw * 0.95 && r.height >= vh * 0.95) return null;
    return { x: r.left, y: r.top, width: r.width, height: r.height };
  }

  function move(opts) {
    const x = Number(opts && opts.x) || 0;
    const y = Number(opts && opts.y) || 0;
    const label = (opts && typeof opts.label === "string" && opts.label) || "GAIA";
    const showRing = !opts || opts.showRing !== false;

    host.style.display = "block";
    labelEl.textContent = label;
    if (dotEl) dotEl.classList.toggle("thinking", Boolean(opts && opts.thinking));

    if (!shown && opts && typeof opts.fromX === "number" && typeof opts.fromY === "number") {
      cursor.classList.add("instant");
      cursor.style.transform = `translate3d(${opts.fromX}px, ${opts.fromY}px, 0)`;
      void cursor.offsetWidth;
      cursor.classList.remove("instant");
    }

    cursor.classList.add("visible");
    cursor.style.transform = `translate3d(${x}px, ${y}px, 0)`;
    shown = true;

    const box = showRing ? ((opts && opts.rect) || targetRectAt(x, y)) : null;
    if (box && box.width >= 2 && box.height >= 2) {
      ring.style.left = `${box.x}px`;
      ring.style.top = `${box.y}px`;
      ring.style.width = `${box.width}px`;
      ring.style.height = `${box.height}px`;
      ring.classList.add("visible");
    } else {
      ring.classList.remove("visible");
    }
    return true;
  }

  function pulse(opts) {
    const x = Number(opts && opts.x) || 0;
    const y = Number(opts && opts.y) || 0;
    ripple.style.left = `${x}px`;
    ripple.style.top = `${y}px`;
    ripple.classList.remove("active");
    void ripple.offsetWidth;
    ripple.classList.add("active");
    return true;
  }

  function hide(opts) {
    const immediate = Boolean(opts && opts.immediate);
    shown = false;
    cursor.classList.remove("visible");
    ring.classList.remove("visible");
    ripple.classList.remove("active");
    if (immediate) host.style.display = "none";
    return true;
  }

  function setVisible(visible) {
    host.style.display = visible ? "block" : "none";
    return true;
  }

  function setStatus(opts) {
    const label = (opts && typeof opts.label === "string" && opts.label) || "GAIA";
    const thinking = Boolean(opts && opts.thinking);
    host.style.display = "block";
    labelEl.textContent = label;
    if (dotEl) dotEl.classList.toggle("thinking", thinking);
    if (!shown) {
      const x = Math.round((window.innerWidth || 800) * 0.52);
      const y = Math.round((window.innerHeight || 600) * 0.30);
      cursor.classList.add("instant");
      cursor.style.transform = `translate3d(${x}px, ${y}px, 0)`;
      void cursor.offsetWidth;
      cursor.classList.remove("instant");
      cursor.classList.add("visible");
      ring.classList.remove("visible");
      shown = true;
    }
    return true;
  }

  function destroy() {
    shown = false;
    host.remove();
    if (globalThis.__gaiaAgentCursor === api) delete globalThis.__gaiaAgentCursor;
    return true;
  }

  const api = { move, pulse, setStatus, hide, setVisible, destroy };
  globalThis.__gaiaAgentCursor = api;
  return true;
})
