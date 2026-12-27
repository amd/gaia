// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The live GAIA agent cursor overlay. cursor.cjs runs this function in a CDP
// isolated world on the pane page, so page scripts cannot see its variables,
// style it, or intercept pointer events. All visuals live inside a closed
// shadow root on a non-interactive fixed host element.

(function startAgentCursor(cfg) {
  "use strict";
  if (globalThis.__gaiaAgentCursor) globalThis.__gaiaAgentCursor.destroy();

  const eyesSheetUrl = cfg && typeof cfg.eyesSheetUrl === "string" && cfg.eyesSheetUrl ? cfg.eyesSheetUrl : "";

  const EYES_CELL = 16;
  const EYES_COLUMNS = 48;
  const EYES_SHEET_W = 768;
  const EYES_SHEET_H = 1488;
  const EYES_VARIANTS = {
    think: [
      { start: 0, frames: 180, fps: 40, pose: 24 },
      { start: 180, frames: 144, fps: 40, pose: 24 },
      { start: 324, frames: 140, fps: 40, pose: 24 },
    ],
    read: [
      { start: 464, frames: 84, fps: 40, pose: 12 },
      { start: 548, frames: 76, fps: 40, pose: 12 },
    ],
    tool: [
      { start: 624, frames: 76, fps: 40, pose: 20 },
      { start: 700, frames: 84, fps: 40, pose: 20 },
    ],
  };

  const FADE_MS = 200;
  // Where .pill's margins put it from the pointer's tip, and the gap that keeps its float animation in view.
  const PILL_DX = 15;
  const PILL_DY = 21;
  const PILL_FLIPPED_GAP = 7;
  const EDGE_GAP = 8;
  const reducedMotion =
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const host = document.createElement("gaia-agent-cursor");
  // `all` leaves direction alone, and a right-to-left page would move the pointer off its spot.
  host.style.cssText = "all:initial;direction:ltr;position:fixed;inset:0;pointer-events:none;z-index:2147483647;display:block;";
  const root = host.attachShadow({ mode: "closed" });
  // Built node by node: pages that enforce Trusted Types (Google's consoles) refuse innerHTML.
  const SVG_NS = "http://www.w3.org/2000/svg";
  function el(tag, attrs, children, ns) {
    const node = ns ? document.createElementNS(ns, tag) : document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
    for (const c of children || []) node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    return node;
  }
  const svg = (tag, attrs, children) => el(tag, attrs, children, SVG_NS);
  const CURSOR_CSS = `
    :host{
      all:initial;
      position:fixed;
      inset:0;
      pointer-events:none;
      z-index:2147483647;
      display:block;
    }
    .ring{
      position:fixed;
      box-sizing:border-box;
      pointer-events:none;
      border:2px solid rgba(212,180,126,.92);
      background:rgba(212,180,126,.11);
      border-radius:8px;
      box-shadow:0 0 0 3px rgba(212,180,126,.22),0 0 16px rgba(212,180,126,.28);
      opacity:0;
      transition:opacity 180ms ease,left 220ms cubic-bezier(.22,1,.36,1),top 220ms cubic-bezier(.22,1,.36,1),width 220ms cubic-bezier(.22,1,.36,1),height 220ms cubic-bezier(.22,1,.36,1);
    }
    .ring.visible{opacity:1}
    .trail-dot{
      position:fixed;
      left:0;
      top:0;
      width:8px;
      height:8px;
      margin-left:-4px;
      margin-top:-4px;
      border-radius:50%;
      background:radial-gradient(circle,rgba(246,201,118,.9) 0%,rgba(212,180,126,.35) 60%,rgba(212,180,126,0) 100%);
      pointer-events:none;
      opacity:0;
      will-change:transform,opacity;
    }
    .ripple,.ripple-inner{
      position:fixed;
      border-radius:50%;
      pointer-events:none;
      opacity:0;
    }
    .ripple{
      width:34px;
      height:34px;
      margin-left:-17px;
      margin-top:-17px;
      border:2px solid rgba(246,201,118,.95);
      background:rgba(212,180,126,.20);
      box-shadow:0 0 12px rgba(246,201,118,.45);
      transform:scale(.3);
    }
    .ripple-inner{
      width:18px;
      height:18px;
      margin-left:-9px;
      margin-top:-9px;
      border:2px solid rgba(69,200,222,.92);
      background:rgba(69,200,222,.18);
      transform:scale(.25);
    }
    @keyframes gaia-cursor-ripple{
      0%{opacity:.95;transform:scale(.3)}
      100%{opacity:0;transform:scale(2.1)}
    }
    @keyframes gaia-cursor-ripple-inner{
      0%{opacity:.95;transform:scale(.25)}
      100%{opacity:0;transform:scale(1.65)}
    }
    .ripple.active{animation:gaia-cursor-ripple 440ms cubic-bezier(.16,1,.3,1) forwards}
    .ripple-inner.active{animation:gaia-cursor-ripple-inner 340ms cubic-bezier(.16,1,.3,1) 40ms forwards}
    .cursor{
      position:fixed;
      left:0;
      top:0;
      pointer-events:none;
      will-change:transform,opacity;
      opacity:0;
      transition:opacity 180ms ease;
    }
    .cursor.visible{opacity:1}
    .cursor.instant{transition:opacity 120ms ease}
    .float-wrap{
      position:relative;
      display:flex;
      flex-direction:column;
      align-items:flex-start;
      will-change:transform;
    }
    @keyframes gaia-cursor-float{
      0%,100%{transform:translate3d(0,0,0) rotate(0deg)}
      35%{transform:translate3d(1.5px,-2.5px,0) rotate(1.4deg)}
      70%{transform:translate3d(-1px,1.8px,0) rotate(-1.2deg)}
    }
    .cursor.floating .float-wrap{
      animation:gaia-cursor-float 2.8s ease-in-out infinite;
    }
    .pointer-wrap{
      display:block;
      transform-origin:4px 4px;
      will-change:transform;
      transition:transform 140ms cubic-bezier(.22,1,.36,1);
    }
    @keyframes gaia-pointer-press{
      0%{transform:scale(1) rotate(0deg)}
      35%{transform:scale(.82) rotate(-7deg)}
      75%{transform:scale(1.06) rotate(2deg)}
      100%{transform:scale(1) rotate(0deg)}
    }
    .pointer-wrap.pressing{
      animation:gaia-pointer-press 260ms cubic-bezier(.22,1,.36,1);
    }
    @keyframes gaia-pointer-scroll{
      0%,100%{transform:translateY(0)}
      40%{transform:translateY(4px)}
      75%{transform:translateY(-2px)}
    }
    .pointer-wrap.scrolling{
      animation:gaia-pointer-scroll 420ms ease-in-out;
    }
    .pointer{
      display:block;
      width:24px;
      height:24px;
      filter:drop-shadow(0 0 9px rgba(212,180,126,.62)) drop-shadow(0 3px 6px rgba(0,0,0,.48));
    }
    .pill{
      display:inline-flex;
      align-items:center;
      gap:7px;
      margin-left:15px;
      margin-top:-3px;
      padding:4px 10px 4px 7px;
      border-radius:9999px;
      background:rgba(18,17,15,.90);
      backdrop-filter:blur(10px);
      -webkit-backdrop-filter:blur(10px);
      color:#f5f2eb;
      font:600 11.5px/1.3 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;
      letter-spacing:.01em;
      box-shadow:0 6px 20px rgba(0,0,0,.45),0 0 14px rgba(69,200,222,.16),inset 0 1px 0 rgba(255,255,255,.08);
      border:1px solid rgba(212,180,126,.38);
      white-space:nowrap;
      max-width:min(250px,calc(100vw - 52px));
      overflow:hidden;
      text-overflow:ellipsis;
    }
    .pill.thinking{
      border-color:rgba(69,200,222,.48);
      box-shadow:0 6px 20px rgba(0,0,0,.45),0 0 16px rgba(69,200,222,.26),inset 0 1px 0 rgba(255,255,255,.08);
    }
    .label{
      overflow:hidden;
      text-overflow:ellipsis;
    }
    .eyes-slot{
      position:relative;
      display:inline-grid;
      place-items:center;
      width:16px;
      height:16px;
      flex:none;
    }
    .eyes-slot > *{
      grid-area:1/1;
    }
    .eyes{
      display:block;
      width:16px;
      height:16px;
      background-color:#45c8de;
      -webkit-mask-repeat:no-repeat;
      mask-repeat:no-repeat;
      -webkit-mask-size:${EYES_SHEET_W}px ${EYES_SHEET_H}px;
      mask-size:${EYES_SHEET_W}px ${EYES_SHEET_H}px;
      image-rendering:pixelated;
      transform-origin:50% 60%;
      filter:drop-shadow(0 0 5px rgba(69,200,222,.58));
      animation:gaia-eyes-float 1.4s ease-in-out infinite alternate;
    }
    @keyframes gaia-eyes-float{
      from{transform:translateY(-.5px)}
      to{transform:translateY(1px)}
    }
    @keyframes gaia-eyes-swap{
      0%{transform:scaleY(1)}
      35%{transform:scaleY(.2)}
      100%{transform:scaleY(1)}
    }
    .eyes.is-swapping{
      animation:gaia-eyes-swap 180ms cubic-bezier(.34,1.56,.64,1);
    }
    .eyes-fallback{
      display:none;
      width:16px;
      height:16px;
      filter:drop-shadow(0 0 4px rgba(69,200,222,.55));
    }
    .eyes-slot.fallback .eyes{display:none}
    .eyes-slot.fallback .eyes-fallback{display:block}
    @keyframes gaia-svg-blink{
      0%,90%,100%{transform:scaleY(1)}
      95%{transform:scaleY(.18)}
    }
    @keyframes gaia-svg-glance{
      0%,100%{transform:translateX(0)}
      30%{transform:translateX(1.5px)}
      70%{transform:translateX(-1.5px)}
    }
    .eyes-fallback .eye-pair{
      transform-origin:8px 8px;
      animation:gaia-svg-blink 3.2s ease-in-out infinite,gaia-svg-glance 2.2s ease-in-out infinite;
    }
    .dot{
      display:none;
      width:6px;
      height:6px;
      border-radius:50%;
      background:#45c8de;
      flex:none;
    }
    @media (prefers-reduced-motion: reduce){
      .cursor.floating .float-wrap,.pointer-wrap.pressing,.pointer-wrap.scrolling,.eyes,.eyes.is-swapping,.eyes-fallback .eye-pair{
        animation:none!important;
      }
      .ring,.cursor,.pointer-wrap{transition:none!important}
    }
`;
  // Prefer a constructable stylesheet over an inline <style> tag: pages with a
  // strict CSP (e.g. "style-src 'self'" without 'unsafe-inline') block inline
  // <style> elements inside shadow roots, stripping cursor layout and sizing.
  let adopted = false;
  if (typeof CSSStyleSheet === "function" && "adoptedStyleSheets" in root) {
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(CURSOR_CSS);
      root.adoptedStyleSheets = [sheet];
      adopted = true;
    } catch {
      // Fall back to <style> below if constructable stylesheets are unavailable.
    }
  }
  if (!adopted) {
    const style = document.createElement("style");
    style.textContent = CURSOR_CSS;
    root.appendChild(style);
  }
  root.appendChild(el("div", { class: "ring" }));
  for (let i = 0; i < 4; i += 1) root.appendChild(el("div", { class: "trail-dot" }));
  root.appendChild(el("div", { class: "ripple" }));
  root.appendChild(el("div", { class: "ripple-inner" }));
  const pointerSvg = svg("svg", { class: "pointer", width: "24", height: "24", viewBox: "0 0 24 24", fill: "none", "aria-hidden": "true" }, [
    svg("defs", {}, [
      svg("linearGradient", { id: "gaia-ptr-grad", x1: "4", y1: "3", x2: "19", y2: "20", gradientUnits: "userSpaceOnUse" }, [
        svg("stop", { offset: "0%", "stop-color": "#F8D286" }),
        svg("stop", { offset: "55%", "stop-color": "#E5B567" }),
        svg("stop", { offset: "100%", "stop-color": "#C89446" }),
      ]),
    ]),
    svg("path", {
      d: "M4.5 3.2L19.6 10.9C20.2 11.2 20.1 12.1 19.4 12.3L13.1 13.8L10.3 19.9C10.0 20.6 9.0 20.5 8.8 19.8L4.0 4.1C3.8 3.5 4.0 2.9 4.5 3.2Z",
      fill: "url(#gaia-ptr-grad)",
      stroke: "#FFF9EC",
      "stroke-width": "1.65",
      "stroke-linejoin": "round",
    }),
  ]);
  const eyesFallbackSvg = svg("svg", { class: "eyes-fallback", width: "16", height: "16", viewBox: "0 0 16 16", fill: "none", "aria-hidden": "true" }, [
    svg("g", { class: "eye-pair" }, [
      svg("rect", { x: "3", y: "5", width: "3.5", height: "6", rx: "1.4", fill: "#45C8DE" }),
      svg("rect", { x: "9.5", y: "5", width: "3.5", height: "6", rx: "1.4", fill: "#45C8DE" }),
    ]),
  ]);
  root.appendChild(
    el("div", { class: "cursor" }, [
      el("div", { class: "float-wrap" }, [
        el("div", { class: "pointer-wrap" }, [pointerSvg]),
        el("div", { class: "pill" }, [
          el("span", { class: eyesSheetUrl ? "eyes-slot" : "eyes-slot fallback" }, [el("span", { class: "eyes" }), eyesFallbackSvg]),
          el("span", { class: "dot" }),
          el("span", { class: "label", dir: "auto" }, ["GAIA"]),
        ]),
      ]),
    ])
  );

  const ring = root.querySelector(".ring");
  const ripple = root.querySelector(".ripple");
  const rippleInner = root.querySelector(".ripple-inner");
  const cursor = root.querySelector(".cursor");
  const pointerWrap = root.querySelector(".pointer-wrap");
  const pillEl = root.querySelector(".pill");
  const eyesSlot = root.querySelector(".eyes-slot");
  const eyesEl = root.querySelector(".eyes");
  const dotEl = root.querySelector(".dot");
  const labelEl = root.querySelector(".label");
  const trailDots = typeof root.querySelectorAll === "function" ? Array.from(root.querySelectorAll(".trail-dot")) : [];

  if (eyesEl && eyesSheetUrl) {
    eyesEl.style.webkitMaskImage = `url("${eyesSheetUrl}")`;
    eyesEl.style.maskImage = `url("${eyesSheetUrl}")`;
    // Probe whether the page's CSP allows data: images; fall back to inline SVG eyes if blocked.
    if (typeof Image === "function") {
      try {
        const probe = new Image();
        probe.onerror = () => {
          if (eyesSlot) eyesSlot.classList.add("fallback");
        };
        probe.src = eyesSheetUrl;
      } catch {
        // Ignore probe failures in headless/mock contexts.
      }
    }
  }

  // In a page still arriving, GAIA's element would become the root and the page's own content would never show.
  let waiting = null;
  if (document.documentElement) document.documentElement.appendChild(host);
  else {
    waiting = new MutationObserver(() => {
      if (!document.documentElement) return;
      waiting.disconnect();
      document.documentElement.appendChild(host);
    });
    waiting.observe(document, { childList: true });
  }

  let shown = false;
  let curX = 0;
  let curY = 0;
  let rafId = null;
  let eyesTimer = null;
  let eyesPhase = null;
  let eyesVariantIdx = -1;
  let eyesAnim = null;
  let eyesStartedAt = 0;
  let eyesFrame = 0;
  let fadeTimer = null;

  function setEyesCell(cell) {
    if (!eyesEl) return;
    const pos = `${-(cell % EYES_COLUMNS) * EYES_CELL}px ${-Math.floor(cell / EYES_COLUMNS) * EYES_CELL}px`;
    eyesEl.style.webkitMaskPosition = pos;
    eyesEl.style.maskPosition = pos;
  }

  function pickEyesVariant(phase) {
    const list = EYES_VARIANTS[phase] || EYES_VARIANTS.think;
    let idx = Math.floor(Math.random() * list.length);
    if (list.length > 1 && idx === eyesVariantIdx) idx = (idx + 1) % list.length;
    eyesVariantIdx = idx;
    return list[idx];
  }

  function stopEyesTimer() {
    if (eyesTimer !== null) {
      clearInterval(eyesTimer);
      eyesTimer = null;
    }
  }

  function setEyesPhase(nextPhase) {
    const phase = EYES_VARIANTS[nextPhase] ? nextPhase : "think";
    if (eyesPhase === phase && eyesTimer !== null) return;
    const changed = eyesPhase !== null && eyesPhase !== phase;
    eyesPhase = phase;
    if (eyesEl && changed && !reducedMotion) {
      eyesEl.classList.remove("is-swapping");
      void eyesEl.offsetWidth;
      eyesEl.classList.add("is-swapping");
    }
    stopEyesTimer();
    eyesAnim = pickEyesVariant(phase);
    eyesStartedAt = Date.now();
    eyesFrame = 0;
    if (reducedMotion || !eyesSheetUrl) {
      setEyesCell(eyesAnim.start + eyesAnim.pose);
      return;
    }
    setEyesCell(eyesAnim.start);
    if (typeof setInterval === "function") {
      eyesTimer = setInterval(() => {
        if (!shown) {
          stopEyesTimer();
          return;
        }
        eyesFrame = Math.max(eyesFrame, Math.round(((Date.now() - eyesStartedAt) * eyesAnim.fps) / 1000));
        if (eyesFrame >= eyesAnim.frames) {
          eyesAnim = pickEyesVariant(eyesPhase);
          eyesStartedAt = Date.now();
          eyesFrame = 0;
        }
        setEyesCell(eyesAnim.start + eyesFrame);
      }, Math.round(1000 / eyesAnim.fps));
    }
  }

  function cancelGlide() {
    if (rafId !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    for (let i = 0; i < trailDots.length; i += 1) {
      trailDots[i].style.opacity = "0";
    }
    if (pointerWrap) pointerWrap.style.transform = "";
  }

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

  let pillW = 0;
  let pillH = 0;

  /** Keep the label in view: left of the pointer near the right edge, above it near the bottom. */
  function placePill() {
    const fit = (tip, offset, size, room) => {
      let start = tip + offset;
      if (start + size + EDGE_GAP > room) start = tip - PILL_FLIPPED_GAP - size;
      return Math.round(Math.max(EDGE_GAP, Math.min(start, room - EDGE_GAP - size)) - tip - offset);
    };
    // The host fills the page without its scrollbars.
    const x = fit(curX, PILL_DX, pillW, host.clientWidth);
    const y = fit(curY, PILL_DY, pillH, host.clientHeight);
    pillEl.style.transform = `translate(${x}px, ${y}px)`;
  }

  function measurePill() {
    pillW = pillEl.offsetWidth;
    pillH = pillEl.offsetHeight;
    placePill();
  }

  function setLabel(label) {
    labelEl.textContent = label;
    measurePill();
  }

  function applyCoords(x, y) {
    curX = x;
    curY = y;
    cursor.style.transform = `translate3d(${Math.round(x)}px, ${Math.round(y)}px, 0)`;
    placePill();
  }

  function move(opts) {
    const x = Number(opts && opts.x) || 0;
    const y = Number(opts && opts.y) || 0;
    const label = (opts && typeof opts.label === "string" && opts.label) || "GAIA";
    const showRing = !opts || opts.showRing !== false;
    const thinking = Boolean(opts && opts.thinking);
    const eyes = (opts && typeof opts.eyes === "string" && opts.eyes) || (thinking ? "think" : "tool");
    const mode = (opts && typeof opts.mode === "string" && opts.mode) || "click";
    const durationMs = opts && typeof opts.durationMs === "number" ? opts.durationMs : 0;

    cancelGlide();
    host.style.display = "block";
    setLabel(label);
    if (dotEl) dotEl.classList.toggle("thinking", thinking);
    if (pillEl) pillEl.classList.toggle("thinking", thinking);

    const startX = shown ? curX : (opts && typeof opts.fromX === "number" ? opts.fromX : Math.max(0, x - 48));
    const startY = shown ? curY : (opts && typeof opts.fromY === "number" ? opts.fromY : Math.max(0, y - 48));

    if (!shown) {
      cursor.classList.add("instant");
      applyCoords(startX, startY);
      void cursor.offsetWidth;
      cursor.classList.remove("instant");
    }

    cursor.classList.add("visible");
    cursor.classList.remove("floating");
    shown = true;
    setEyesPhase(eyes);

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

    if (pointerWrap) {
      pointerWrap.classList.remove("scrolling");
      if (mode === "scroll" && !reducedMotion) {
        void pointerWrap.offsetWidth;
        pointerWrap.classList.add("scrolling");
      }
    }

    const dx = x - startX;
    const dy = y - startY;
    const dist = Math.hypot(dx, dy);
    if (reducedMotion || durationMs <= 0 || dist < 4 || typeof requestAnimationFrame !== "function") {
      applyCoords(x, y);
      cursor.classList.add("floating");
      return true;
    }

    // Smooth quadratic Bezier arc with gentle perpendicular curve + fading gold comet trail.
    const nx = -dy / dist;
    const ny = dx / dist;
    const arc = Math.min(28, Math.max(10, dist * 0.14)) * (dx >= 0 ? -1 : 1);
    const ctrlX = (startX + x) / 2 + nx * arc;
    const ctrlY = (startY + y) / 2 + ny * arc;
    const bankDeg = Math.max(-12, Math.min(12, (dx / Math.max(dist, 1)) * 10));
    const t0 = typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now();
    const history = [];

    const bezier = (u) => {
      const inv = 1 - u;
      return {
        x: inv * inv * startX + 2 * inv * u * ctrlX + u * u * x,
        y: inv * inv * startY + 2 * inv * u * ctrlY + u * u * y,
      };
    };

    const tick = (nowTs) => {
      const now = typeof nowTs === "number" ? nowTs : Date.now();
      const raw = Math.min(1, Math.max(0, (now - t0) / durationMs));
      const eased = 1 - Math.pow(1 - raw, 4);
      const pt = bezier(eased);
      applyCoords(pt.x, pt.y);

      if (pointerWrap) {
        const tilt = bankDeg * Math.sin(raw * Math.PI);
        pointerWrap.style.transform = `rotate(${tilt.toFixed(1)}deg)`;
      }

      history.unshift(pt);
      if (history.length > 16) history.pop();
      for (let i = 0; i < trailDots.length; i += 1) {
        const sample = history[(i + 1) * 2];
        if (sample && raw < 0.96) {
          const fade = (1 - i / trailDots.length) * (1 - raw) * 0.72;
          const sc = 1 - i * 0.18;
          trailDots[i].style.transform = `translate3d(${Math.round(sample.x)}px, ${Math.round(sample.y)}px, 0) scale(${sc.toFixed(2)})`;
          trailDots[i].style.opacity = fade.toFixed(2);
        } else {
          trailDots[i].style.opacity = "0";
        }
      }

      if (raw < 1) {
        rafId = requestAnimationFrame(tick);
      } else {
        rafId = null;
        applyCoords(x, y);
        if (pointerWrap) pointerWrap.style.transform = "";
        for (let i = 0; i < trailDots.length; i += 1) trailDots[i].style.opacity = "0";
        cursor.classList.add("floating");
      }
    };

    rafId = requestAnimationFrame(tick);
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
    if (rippleInner) {
      rippleInner.style.left = `${x}px`;
      rippleInner.style.top = `${y}px`;
      rippleInner.classList.remove("active");
      void rippleInner.offsetWidth;
      rippleInner.classList.add("active");
    }
    if (pointerWrap && !reducedMotion) {
      pointerWrap.classList.remove("pressing");
      void pointerWrap.offsetWidth;
      pointerWrap.classList.add("pressing");
    }
    return true;
  }

  function hide(opts) {
    const immediate = Boolean(opts && opts.immediate);
    cancelGlide();
    stopEyesTimer();
    shown = false;
    cursor.classList.remove("visible");
    cursor.classList.remove("floating");
    ring.classList.remove("visible");
    ripple.classList.remove("active");
    if (rippleInner) rippleInner.classList.remove("active");
    clearTimeout(fadeTimer);
    if (immediate) host.style.display = "none";
    else {
      // Looping animations keep the page drawing even at opacity 0, so drop the box after the fade.
      fadeTimer = setTimeout(() => {
        if (!shown) host.style.display = "none";
      }, FADE_MS);
    }
    return true;
  }

  function setVisible(visible) {
    host.style.display = visible ? "block" : "none";
    if (visible) measurePill(); // a hidden label has no size
    return true;
  }

  function setStatus(opts) {
    const label = (opts && typeof opts.label === "string" && opts.label) || "GAIA";
    const thinking = Boolean(opts && opts.thinking);
    const eyes = (opts && typeof opts.eyes === "string" && opts.eyes) || (thinking ? "think" : "read");
    host.style.display = "block";
    setLabel(label);
    if (dotEl) dotEl.classList.toggle("thinking", thinking);
    if (pillEl) pillEl.classList.toggle("thinking", thinking);
    if (!shown) {
      const x = Math.round((window.innerWidth || 800) * 0.52);
      const y = Math.round((window.innerHeight || 600) * 0.30);
      cursor.classList.add("instant");
      applyCoords(x, y);
      void cursor.offsetWidth;
      cursor.classList.remove("instant");
      cursor.classList.add("visible");
      ring.classList.remove("visible");
      shown = true;
    }
    cursor.classList.add("floating");
    setEyesPhase(eyes);
    return true;
  }

  function destroy() {
    cancelGlide();
    stopEyesTimer();
    shown = false;
    window.removeEventListener("resize", measurePill);
    if (waiting) waiting.disconnect();
    host.remove();
    if (globalThis.__gaiaAgentCursor === api) delete globalThis.__gaiaAgentCursor;
    return true;
  }

  window.addEventListener("resize", measurePill);
  const api = { move, pulse, setStatus, hide, setVisible, destroy };
  globalThis.__gaiaAgentCursor = api;
  return true;
})
