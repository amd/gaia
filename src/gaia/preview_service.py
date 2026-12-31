# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Run a built web app at two sizes inside a disposable, offline browser."""

from __future__ import annotations

import base64
import os
import secrets
import stat
import sys
import time
from io import BytesIO
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlsplit

from PIL import Image, ImageChops

from gaia.browser.untrusted import fence, page_words
from gaia.credential_shapes import redact_tool_output
from gaia.env import child_env
from gaia.native_service import run_service, serve_requests
from gaia.security import read_block

_ORIGIN = "https://preview.invalid"
_VIEWPORTS = ((1280, 800), (390, 844))
_MAX_ASSET = 32 * 1024**2
_MIME = {
    "html": "text/html",
    "htm": "text/html",
    "css": "text/css",
    "js": "text/javascript",
    "mjs": "text/javascript",
    "json": "application/json",
    "wasm": "application/wasm",
    "glb": "model/gltf-binary",
    "gltf": "model/gltf+json",
    "bin": "application/octet-stream",
    "svg": "image/svg+xml",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "ico": "image/x-icon",
    **{ext: "image/" + ext for ext in ("png", "webp", "gif", "avif")},
    **{ext: "font/" + ext for ext in ("woff", "woff2", "ttf", "otf")},
    **{ext: "video/" + ext for ext in ("mp4", "webm")},
    **{ext: "audio/" + ext for ext in ("ogg", "wav", "mpeg")},
    "mp3": "audio/mpeg",
}
# A virtual HTTPS origin allows ES modules and absolute /assets paths without a listener.
_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self' data: blob:; script-src 'self' 'unsafe-inline' "
        "'wasm-unsafe-eval' blob:; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self' data: blob:; form-action 'none'; base-uri 'self'; "
        "frame-src 'none'; object-src 'none'; sandbox allow-scripts allow-same-origin"
    ),
    "X-DNS-Prefetch-Control": "off",
    "X-Content-Type-Options": "nosniff",
}


def _asset(root: Path, url: str) -> tuple[Path, os.stat_result, str]:
    if not url.startswith(_ORIGIN + "/"):
        raise ValueError("External requests are blocked in preview.")
    relative = unquote(urlsplit(url).path[1:], errors="strict")
    if not relative or relative.endswith("/"):
        relative += "index.html"
    parts = relative.split("/")
    for part in parts:
        if (
            not part
            or part.startswith(".")
            or part.endswith((" ", "."))
            or any(c in part for c in "\\:\0")
            or PureWindowsPath(part).is_reserved()
        ):
            raise ValueError("Invalid or hidden asset path.")
    path = root
    for part in parts:
        path = path / part
        info = path.lstat()
        flags = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or flags & (
            stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_HIDDEN
        ):
            raise ValueError("Links and hidden assets are blocked.")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Expected one regular file without hard links.")
    if path.resolve(strict=True) != path or read_block(str(path))[0]:
        raise ValueError("Private files and path aliases are blocked.")
    mime = _MIME.get(path.suffix[1:].lower())
    if not mime:
        raise ValueError("Only built web assets are supported.")
    if info.st_size > _MAX_ASSET:
        raise ValueError("Asset exceeds 32 MiB.")
    return path, info, mime


def _inputs(method, params):
    if (
        method != "verify_app"
        or not isinstance(params, dict)
        or not params.keys() <= {"path", "clicks", "expect", "mobile_open"}
    ):
        raise ValueError(
            "Expected verify_app with path, optional clicks, mobile_open and expect."
        )
    raw, clicks = params.get("path"), params.get("clicks", [])
    expect = params.get("expect", "")
    if (
        not isinstance(expect, str)
        or len(expect.encode("utf-8")) > 200
        or any(ord(ch) < 32 for ch in expect)
        or (expect and (not clicks or not expect.strip()))
    ):
        raise ValueError("Use expect with clicks and one short, new visible label.")
    if not isinstance(raw, str) or not raw or raw.startswith(("\\\\", "//")):
        raise ValueError("Choose an absolute local HTML file.")
    entry = Path(raw)
    if (
        not entry.is_absolute()
        or entry.suffix.lower() not in (".html", ".htm")
        or ".." in entry.parts
        or entry.parent == Path(entry.anchor)
    ):
        raise ValueError("Choose a built .html file inside a project folder.")
    if not isinstance(clicks, list):
        raise ValueError("Use a list of labels or CSS selectors for clicks.")
    # Keep the last action and its assertion identical. A responsive layout
    # can require opening its menu first, within the existing per-view cap.
    phone = clicks
    if "mobile_open" in params:
        if not clicks or not expect:
            raise ValueError("Use mobile_open with clicks and expect.")
        phone = [params["mobile_open"], *clicks]
    if len(phone) > 3 or any(
        not isinstance(c, str)
        or not c.strip()
        or len(c.encode("utf-8")) > 200
        or ">>" in c
        or any(ord(ch) < 32 for ch in c)
        for c in phone
    ):
        raise ValueError(
            "Use up to three short CSS selectors or visible labels per view."
        )
    url = _ORIGIN + "/" + quote(entry.name)
    _asset(entry.parent, url)
    return entry.parent, url, (clicks, phone), expect


def _chrome(chromium):
    if sys.platform == "win32":
        locations = [
            Path(base) / tail
            for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
            if (base := os.getenv(var)) and Path(base).is_absolute()
            for tail in (
                "Google/Chrome/Application/chrome.exe",
                "Microsoft/Edge/Application/msedge.exe",
            )
        ]
    elif sys.platform == "darwin":
        locations = [
            Path(f"/Applications/{app}.app/Contents/MacOS/{app}")
            for app in ("Google Chrome", "Microsoft Edge", "Chromium")
        ]
    else:
        locations = [
            Path("/usr/bin") / name
            for name in (
                "google-chrome",
                "chromium",
                "chromium-browser",
                "microsoft-edge",
            )
        ]
    for path in [*locations, Path(chromium.executable_path)]:
        if path.is_absolute() and path.is_file():
            return str(path)
    raise RuntimeError(
        "Install Chrome or Edge, or run python -m playwright install chromium."
    )


def _browser_env(home):
    env = child_env({"HOME": home})
    if sys.platform == "win32":
        # Chrome checks its profile location even when Playwright supplies a fresh one.
        local = Path(home) / "AppData" / "Local"
        roaming = local.with_name("Roaming")
        local.mkdir(parents=True)
        roaming.mkdir()
        env.update(USERPROFILE=home, LOCALAPPDATA=str(local), APPDATA=str(roaming))
    else:
        env.update(XDG_CONFIG_HOME=home + "/.config", XDG_CACHE_HOME=home + "/.cache")
    return env


def _sheet(frames):
    for frame in frames:
        frame.thumbnail((960, 640))
    width, height = sum(f.width for f in frames) + 8, max(f.height for f in frames)
    sheet = Image.new("RGB", (width, height), "#303030")
    for frame, x in zip(frames, (0, frames[0].width + 8)):
        sheet.paste(frame, (x, (height - frame.height) // 2))
    output = BytesIO()
    sheet.save(output, "JPEG", quality=90)
    return base64.b64encode(output.getvalue()).decode("ascii")


def _frame(page):
    with Image.open(BytesIO(page.screenshot(timeout=6000))) as image:
        return image.convert("RGB")


def _controls(page):
    # Only public control labels, no field values. The app controls this text.
    labels = page.locator(
        "button:visible,[role=button]:visible,a[href]:visible"
    ).evaluate_all(
        """items => items.slice(0, 10).map(el =>
            (el.getAttribute('aria-label') || el.textContent || '')
                .trim().slice(0, 45)).filter(Boolean).join(', ')"""
    )
    return fence("preview", "Visible controls.", redact_tool_output(labels[:280]))


def _visible_lines(page):
    # A short before/after comparison helps distinguish a bad assertion from
    # a broken action. Avoid input values and keep page text out of instructions.
    text = page.evaluate("() => (document.body?.innerText || '').slice(0, 4096)")
    return [" ".join(s.split()) for s in text.splitlines() if s.strip()]


def _exposed_matches(locator):
    """Playwright considers text under an opaque menu visible. Sample the text runs too."""
    return locator.evaluate_all("""items => {
          function exposed(el) {
            if (!el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) return false;
            const tree = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let any = false, remaining = 128;
            for (let n = tree.nextNode(); n; n = tree.nextNode()) {
              if (!remaining--) return false;
              if (!n.textContent.trim()) continue;
              const range = document.createRange();
              range.selectNodeContents(n);
              for (const box of range.getClientRects()) {
                if (!box.width || !box.height) continue;
                if (!n.parentElement.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))
                  return false;
                for (const x of [0.1, 0.5, 0.9]) {
                  const top = document.elementFromPoint(box.left + x * box.width, box.top + box.height / 2);
                  if (!top || !(n.parentElement.contains(top) || top.contains(n.parentElement))) return false;
                }
                any = true;
              }
            }
            return any;
          }
          return items.slice(0, 64).filter(exposed).length;
        }""")


def _selection_state(target):
    """Look for a conflicting selection in a group, not unrelated toggles or actions."""
    return target.evaluate_all("""items => {
          if (items.length !== 1) return {};
          const el = items[0].closest('button,a,[role=button],[role=tab],[role=option]') || items[0];
          const siblings = [...(el.parentElement?.children || [])].filter(
            s => s.tagName === el.tagName && s.getClientRects().length);
          const exclusive = el.matches('[role=tab],[role=option],[aria-current]');
          const keyed = siblings.length > 1 && Object.keys(el.dataset).some(key =>
            siblings.every(s => s.dataset[key] !== undefined) &&
            new Set(siblings.map(s => s.dataset[key])).size === siblings.length);
          const state = {};
          if ((exclusive || keyed) && !el.closest('[aria-multiselectable=true]')) {
            const selected = siblings.filter(s =>
              s.matches('[aria-selected=true],[aria-current]:not([aria-current=false]):not([aria-current=""])') ||
              (keyed && s.classList.contains('selected')));
            if (selected.length === 1 && selected[0] !== el) state.selection_mismatch = true;
          }
          const box = el.getBoundingClientRect();
          for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
            const css = getComputedStyle(p);
            if ((css.overflowY !== 'visible' && p.clientHeight + 1 < box.height) ||
                (css.overflowX !== 'visible' && p.clientWidth + 1 < box.width)) {
              state.target_clipped = true;
              break;
            }
          }
          return state;
        }""")


def _check_outcome(page, view, expected, expect, baseline, prior_lines, issue):
    """Require a new exact value and a new exposed value after the last action."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    count, exposed = baseline
    view["new_text_confirmed"] = False
    try:
        expected.nth(count).wait_for(state="visible")
    except PlaywrightTimeout:
        fresh = [s for s in _visible_lines(page) if s not in prior_lines]
        if fresh:
            view["observed_change"] = fence(
                "preview",
                "New page text after the last click.",
                redact_tool_output("\n".join(fresh[:6])[:240]),
            )
        # A fragment can be part of the wrong result too. Only an exact
        # recheck may confirm it. Do not treat a guessed substring as a pass.
        needle = " ".join(expect.split())
        candidate = next((s for s in fresh[:6] if needle in s and s != needle), None)
        if candidate and len(candidate.encode("utf-8")) <= 200:
            other = page.get_by_text(candidate, exact=True).and_(
                page.locator(":visible")
            )
            if other.count() == 1:
                view["longer_text"] = True
                issue(
                    "The expected text is only part of a new label. Check the full label in observed_change."
                )
                if not _exposed_matches(other):
                    view["result_obscured"] = True
                    issue(
                        "The longer result is covered, clipped, transparent or outside the viewport."
                    )
                return
        issue(
            "Expected text was already visible. No new match appeared after the last click."
            if count
            else "Expected text did not appear after the last click."
        )
        return
    if _exposed_matches(expected) <= exposed:
        view["result_obscured"] = True
        issue(
            "The new result is covered, clipped, transparent or outside the viewport."
        )
        return
    view["new_text_confirmed"] = True


# A valid WebGL call with a non-finite matrix can silently lose an object.
# Observe the upload in the disposable preview only. Do not request a new
# context, clear the application's error state, or collect matrix contents.
# Bound the work even on a busy animation. Only inspect numeric storage, so
# general JS iterators, accessors and coercion hooks never run a second time.
_WEBGL_PROBE = r"""
(() => {
  const emit = console.warn.bind(console);
  const finite = Number.isFinite;
  const isView = ArrayBuffer.isView;
  const lengthOf = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(Float32Array.prototype), 'length').get;
  const integer = Number.isInteger;
  const min = Math.min;
  const invoke = Reflect.apply;
  let remaining = 65536;
  for (const api of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
    if (!api) continue;
    const proto = api.prototype;
    for (const name of Object.getOwnPropertyNames(proto)) {
      if (!/^uniformMatrix[234](x[234])?fv$/.test(name)) continue;
      const descriptor = Object.getOwnPropertyDescriptor(proto, name);
      if (!descriptor.configurable || typeof descriptor.value !== 'function') continue;
      const original = descriptor.value;
      descriptor.value = new Proxy(original, {
        apply(fn, gl, args) {
          const result = invoke(fn, gl, args);
          const data = args[2];
          if (!remaining || !args[0] || !isView(data)) return result;
          const offset = args[3] ?? 0, length = args[4] ?? 0;
          if (!integer(offset) || offset < 0 || !integer(length) || length < 0)
            return result;
          const size = invoke(lengthOf, data, []);
          const end = min(size, length ? offset + length : size, offset + remaining);
          for (let i = offset; i < end; i++) {
            remaining--;
            if (!finite(data[i])) {
              remaining = 0;
              emit('__MATRIX_SIGNAL__');
              break;
            }
          }
          return result;
        }
      });
      Object.defineProperty(proto, name, descriptor);
    }
  }
})();
"""


class _LoadBudget:
    """Share one allowance across browser launch and the two page loads."""

    def __init__(self):
        # A cold browser can spend most of this on one navigation. Keep the
        # same total (12 + 10 + 10 s) within the native service's 60 s limit.
        self.remaining = 32.0

    def run(self, operation, *args, **kwargs):
        timeout_ms = int(1000 * self.remaining)
        if timeout_ms < 1:  # Playwright treats zero as no timeout.
            raise RuntimeError("Offline preview ran out of time loading the app.")
        start = time.monotonic()
        try:
            return operation(*args, timeout=timeout_ms, **kwargs)
        finally:
            self.remaining -= time.monotonic() - start


def _view(browser, root, url, clicks, expect, width, height, issues, loads):
    from playwright.sync_api import Error

    def issue(message):
        note = f"{width}px {message}"
        if note not in issues and len(issues) < 12:
            issues.append(note)

    messages = {}
    matrix_signal = secrets.token_hex(16)
    invalid_transform = False

    def record(text, kind="warning"):
        nonlocal invalid_transform
        if kind == "warning" and text == matrix_signal:
            invalid_transform = True
            issue(
                "A WebGL matrix contains NaN or infinity. Some objects may be missing. "
                "Check transforms for uninitialized values and divisions by zero."
            )
            return
        if kind in ("exception", "error"):
            issue("Page or console error.")
        # The parentless document has a sandbox response header. It cannot remove it.
        if kind == "warning" and str(text).startswith(
            "An iframe which has both allow-scripts and allow-same-origin"
        ):
            return
        group = messages.setdefault(kind, [])
        if len(group) < 3:
            note = " ".join(str(text)[:256].split())[:160]
            if note not in group:
                group.append(note)

    served = 0
    count = 0
    entry_ns = _asset(root, url)[1].st_mtime_ns
    newest_code_ns = entry_ns

    def respond(route):
        nonlocal served, count, newest_code_ns
        request = route.request
        count += 1
        try:
            if count > 256 or request.method != "GET":
                raise ValueError("Only bounded GET requests are allowed.")
            asset, info, mime = _asset(root, request.url)
            if served + info.st_size > 128 * 1024**2:
                raise ValueError("Asset budget exceeded.")
            with asset.open("rb") as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    raise ValueError("Asset changed before it could be opened.")
                body = stream.read(_MAX_ASSET + 1)
            served += len(body)
            if len(body) > _MAX_ASSET or served > 128 * 1024**2:
                raise ValueError("Asset budget exceeded.")
        except (OSError, ValueError) as exc:
            issue("Missing or blocked resource.")
            name = urlsplit(request.url).path.rsplit("/", 1)[-1]
            record(f"{name} ({type(exc).__name__})", "resource")
            route.abort("blockedbyclient")
            return
        route.fulfill(body=body, content_type=mime, headers=_HEADERS)
        if mime in ("text/javascript", "text/css", "application/wasm"):
            newest_code_ns = max(newest_code_ns, info.st_mtime_ns)

    def block_socket(ws):
        issue("WebSocket blocked.")
        ws.close()

    context = browser.new_context(
        viewport={"width": width, "height": height},
        offline=True,
        service_workers="block",
        accept_downloads=False,
    )
    try:
        context.route("**/*", respond)
        context.route_web_socket("**/*", block_socket)
        context.add_init_script(
            _WEBGL_PROBE.replace("__MATRIX_SIGNAL__", matrix_signal)
        )
        # WebRTC can make connections outside normal page request routing.
        context.add_init_script(
            "for (const k of ['RTCPeerConnection', 'webkitRTCPeerConnection']) "
            "Object.defineProperty(window, k, {value: undefined, configurable: false})"
        )
        page = context.new_page()
        page.set_default_timeout(1800)
        page.on("pageerror", lambda e: record(e, "exception"))
        page.on(
            "console",
            lambda msg: (
                record(msg.text, msg.type) if msg.type in ("warning", "error") else None
            ),
        )
        page.on("dialog", lambda d: (issue("Dialog dismissed."), d.dismiss()))
        page.on("popup", lambda p: (issue("Popup blocked."), p.close()))
        loads.run(page.goto, url, wait_until="load")
        page.wait_for_timeout(450)
        view = {"width": width, "height": height, "clicks_completed": 0}
        before = _frame(page) if clicks else None
        expected = (
            page.get_by_text(expect, exact=True).and_(page.locator(":visible"))
            if expect
            else None
        )
        baseline = (0, 0)
        prior_lines = set()
        for index, selector in enumerate(clicks):
            matches = None
            try:
                target = page.get_by_role("button", name=selector, exact=True)
                if not target.count():
                    target = page.get_by_text(selector, exact=True)
                if not target.count():
                    target = page.locator("css=" + selector)
                matches = target.count()
                # Measure the actual target before it can disappear on click.
                # A still image of a scaled-down viewport cannot tell us this.
                if index == len(clicks) - 1:
                    metrics = target.evaluate_all("""items => {
                            if (items.length !== 1) return null;
                            const e = items[0].closest('button, a, [role=button]') || items[0];
                            const box = e.getBoundingClientRect();
                            const font = Number.parseFloat(getComputedStyle(e).fontSize);
                            return {width:Math.round(box.width),height:Math.round(box.height),
                                    font:Math.round(font)};
                        }""")
                    if metrics:
                        view["target_css_px"] = metrics
                if expected is not None and index == len(clicks) - 1:
                    # Only the last action can deliver the requested change.
                    # Back or Reset can restore a label seen at startup, after
                    # navigation removed it. A label still visible cannot pass.
                    target.click(trial=True)
                    baseline = (expected.count(), _exposed_matches(expected))
                    prior_lines = set(_visible_lines(page))
                target.click()
            except Error:
                # A strict match can fail even when every button works. Keep
                # the failure and let the agent disambiguate, never click an
                # arbitrary first match or rewrite the app on that evidence.
                if matches is not None and matches > 1:
                    issue(
                        f"Click {index + 1} matched {matches} elements. "
                        "Retry with a unique CSS selector for the intended control."
                    )
                elif matches == 1:
                    issue(
                        f"Click {index + 1} matched one element but did not complete. "
                        "Check visibility, disabled state and overlays."
                    )
                else:
                    issue(f"Click {index + 1} had no unique, actionable target.")
                view["available_controls"] = _controls(page)
                break
            view["clicks_completed"] += 1
            page.wait_for_timeout(250)
        if clicks:
            page.wait_for_timeout(550)
        complete = view["clicks_completed"] == len(clicks)
        if clicks and complete:
            if expected is not None:
                _check_outcome(
                    page, view, expected, expect, baseline, prior_lines, issue
                )
            view.update(_selection_state(target))
            if view.get("selection_mismatch"):
                issue(
                    "A different item in this group is marked selected after the click. Check the selection state."
                )
            if view.get("target_clipped"):
                issue(
                    "The clicked control is larger than its scrollable or clipped container."
                )
        if not page.url.startswith(_ORIGIN + "/"):
            raise ValueError("Preview left the local app.")
        frame = _frame(page)
        if all(lo == hi for lo, hi in frame.getextrema()):
            issue("The screenshot is a single color.")
        if before is not None and complete:
            diff = ImageChops.difference(frame, before).convert("L").histogram()
            view["changed_pixels_pct"] = round(
                100 * sum(diff[12:]) / (width * height), 2
            )
        overflow = page.evaluate(
            "Math.max(0, document.documentElement.scrollWidth - innerWidth)"
        )
        view["overflow_px"] = int(overflow)
        if overflow > 1:
            issue(f"Horizontal overflow of {int(overflow)}px.")
        view["canvas_count"] = page.locator("canvas").count()
        # A build can keep its HTML loader but replace a bundle. Only count
        # files the browser actually loaded, never an unrelated file on disk.
        if newest_code_ns > entry_ns:
            view["bundle_newer_ns"] = newest_code_ns - entry_ns
        if invalid_transform:
            view["invalid_webgl_transform"] = True
        if messages:
            lines = [
                f"{kind}: {message}"
                for kind in ("exception", "resource", "error", "warning")
                for message in messages.get(kind, [])
            ]
            view["diagnostics"] = fence(
                "preview", "Page diagnostics.", redact_tool_output("\n".join(lines[:6]))
            )
        return frame, view
    finally:
        context.close()


def verify(method, params):
    start = time.monotonic()
    root, url, paths, expect = _inputs(method, params)
    try:
        from playwright.sync_api import BrowserContext, Error, sync_playwright
    except ImportError as error:
        raise RuntimeError("Install amd-gaia[browser] for app previews.") from error
    if not hasattr(BrowserContext, "route_web_socket"):
        raise RuntimeError("App previews require Playwright 1.48 or newer.")
    frames, views, issues = [], [], []
    try:
        with (
            TemporaryDirectory(prefix="gaia-preview-") as home,
            sync_playwright() as pw,
        ):
            loads = _LoadBudget()
            browser = loads.run(
                pw.chromium.launch,
                executable_path=_chrome(pw.chromium),
                env=_browser_env(home),
                headless=True,
                chromium_sandbox=True,
                args=[
                    "--disable-gpu",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--host-resolver-rules=MAP * ~NOTFOUND",
                    "--disable-background-networking",
                    "--disable-quic",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                ],
            )
            try:
                for (width, height), clicks in zip(_VIEWPORTS, paths, strict=True):
                    frame, view = _view(
                        browser, root, url, clicks, expect, width, height, issues, loads
                    )
                    frames.append(frame)
                    views.append(view)
            finally:
                browser.close()
    except Error as error:
        reason = page_words(
            redact_tool_output(str(error)[:256]), what="browser diagnostics"
        )
        raise RuntimeError(f"Offline browser check failed. {reason}") from error
    return {
        "image": _sheet(frames),
        "views": views,
        "issues": issues,
        "render_ms": round(1000 * (time.monotonic() - start)),
    }


def serve(reader, writer):
    serve_requests(reader, writer, verify)


if __name__ == "__main__":
    run_service(serve)
