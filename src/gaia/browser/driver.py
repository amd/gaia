# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Thread-confined Playwright driver with a persistent browser.

Two facts about the host decide this design.

**Every tool body runs in a fresh daemon thread.** ``Agent._call_tool_bounded``
spawns one per call, and Playwright's sync objects are thread-affine — created
on one thread, unusable from another. So Playwright lives on a single
long-lived worker thread of its own and every operation is marshalled to it.

**The browser stays open between calls.** A cold Chromium launch is 1–3 s; the
CDP command it carries is 1–10 ms. Launching per tool call would make the
driver, rather than the model, the thing the user waits for. The browser is
launched lazily on first use and reused for the rest of the session.
"""

from __future__ import annotations

import importlib.util
import os
import queue
import re
import threading
from typing import Any, Callable, Dict, List, Optional

from gaia.browser.errors import (
    BrowserLaunchFailed,
    BrowserNotInstalled,
    BrowserNotStarted,
    ElementNotFound,
    InteractionFailed,
    LoginTimedOut,
    NavigationBlocked,
    NavigationFailed,
    NavigationGuardFailed,
    StepDone,
    StepOutcome,
    StepUnanswered,
)
from gaia.browser.snapshot import (
    _FIND_JS,
    _SNAPSHOT_JS,
    in_frame_ref,
    merge_frames,
    ref_selector,
    snapshot_args,
)
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Per-operation ceiling. Generous enough for a slow page, short enough that a
#: wedged browser surfaces as an error instead of hanging the agent loop.
DEFAULT_OP_TIMEOUT_S = 45.0

#: Navigation budget. Distinct from the op timeout: a page load legitimately
#: takes longer than a click.
DEFAULT_NAV_TIMEOUT_MS = 30_000

#: How long a check that the browser is still open may take.
LIVENESS_TIMEOUT_S = 5.0

#: How long to let an action-triggered navigation commit before snapshotting.
#: Short: it is paid in full by every action that navigates nowhere, and the
#: model's own step costs tens of seconds either way.
NAV_SETTLE_S = 1.5

#: How long to let a script-driven redirect fire before describing the page.
SCRIPT_REDIRECT_S = 1.5

#: Redirect hops followed (and screened) before giving up.
MAX_REDIRECT_HOPS = 10

#: How long a user gets to finish signing in before browser_login gives up.
DEFAULT_LOGIN_TIMEOUT_S = 300.0

#: Never call a sign-in complete before this. Analytics and CSRF cookies land
#: in the first second on almost every login page.
MIN_DWELL_S = 3.0

#: Extra patience when no password field was ever shown (passkey, live SSO, or
#: an email-first page still on step one).
NO_PASSWORD_DWELL_S = 10.0

#: Feature switches that stop Chromium loading pages ahead of a click: no
#: prefetch may run, and a prerender may not fall back to one. Playwright
#: already turns prerendering itself off.
NO_SPECULATIVE_LOADS = {
    "--enable-features": (
        "PrefetchMultipleActiveSetSizeLimitForBase:"
        "prefetch_multiple_active_set_size_limit_for_base_value/0"
    ),
    "--disable-features": "Prerender2FallbackPrefetchSpecRules",
}

#: In Playwright's error for a click once the mouse press was on its way to the page.
CLICK_SENT = "performing click action"
#: Playwright's actionability checks, before dispatch. "waiting for" alone
#: also covers waiting for navigation after a click.
CLICK_WAITING = (
    "waiting for locator(",
    "waiting for element to be visible",
    "intercepts pointer events",
)
#: In Playwright's log for a field it waited on and never edited.
EDIT_WAITING = (
    "element is not enabled",
    "element is not editable",
    "element is not visible",
)

_CHOSEN_JS = "el => el.selectedOptions[0]?.label"
_TYPED_JS = "el => el.value ?? el.innerText"

_SHUTDOWN = object()

# Playwright's own launch switches: they only change with its version, so read them once.
_playwright_switches: Optional[List[str]] = None


def _headless_default() -> bool:
    """Headless unless the host says otherwise.

    Login needs a visible window, so ``browser_login`` overrides this per
    session; everything else runs headless because it is faster and does not
    steal focus.
    """
    raw = os.getenv("GAIA_BROWSER_HEADLESS")
    if raw is None:
        return True
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _first_line(e: BaseException) -> str:
    return str(e).split("\n", maxsplit=1)[0]


class _Step:
    """What one step has sent to the page so far."""

    def __init__(self) -> None:
        #: What was done, "" while the page got nothing.
        self.did = ""
        #: False while part of the step is still missing.
        self.whole = False
        self._abandoned = False
        self._lock = threading.Lock()

    def sending(self, did: str, *, whole: bool = True) -> None:
        """Call right before input that changes the page."""
        with self._lock:
            if self._abandoned:
                raise InteractionFailed("page", "act on", "GAIA stopped waiting")
            self.did, self.whole = did, whole

    def not_sent(self) -> None:
        self.did, self.whole = "", False

    def abandon(self) -> bool:
        """Send nothing more; True when the page already got something."""
        with self._lock:
            self._abandoned = True
            return bool(self.did)


class PlaywrightDriver:
    """A persistent Chromium, driven from one dedicated thread.

    Not thread-safe by accident — it is thread-safe *by construction*: callers
    never touch a Playwright object, they submit a callable that runs on the
    worker thread and get the return value back.
    """

    def __init__(
        self,
        *,
        headless: Optional[bool] = None,
        nav_timeout_ms: int = DEFAULT_NAV_TIMEOUT_MS,
        op_timeout_s: float = DEFAULT_OP_TIMEOUT_S,
        storage_state: Optional[Dict[str, Any]] = None,
        user_agent: Optional[str] = None,
        allow_navigation: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self._headless = _headless_default() if headless is None else headless
        self._nav_timeout_ms = nav_timeout_ms
        self._op_timeout_s = op_timeout_s
        self._storage_state = storage_state
        self._user_agent = user_agent
        self._allow_navigation = allow_navigation
        #: URL the guard most recently refused. Read when a navigation fails so
        #: the caller is told it was blocked, not that the site was slow.
        self._last_blocked: Optional[str] = None
        #: Why the guard itself failed on the last navigation; it then aborts.
        self._guard_failure: Optional[str] = None
        #: Why the guard gave up on the last navigation's redirects.
        self._fetch_failure: Optional[str] = None
        #: Paused request id -> redirects that led to it.
        self._redirects: Dict[str, int] = {}
        #: Bumped per snapshot so refs from an older page cannot resolve.
        self._generation = 0
        #: Snapshots older than this one read a page that has since closed.
        self._oldest_generation = 0
        #: ref -> frame that issued it, for refs inside an iframe.
        self._frames_by_ref: Dict[str, Any] = {}
        #: Last native dialog seen, surfaced once in the next snapshot.
        self._pending_dialog: Optional[str] = None

        self._jobs: "queue.Queue[Any]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._start_error: Optional[BaseException] = None
        self._lock = threading.Lock()

        # Owned by the worker thread only.
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None

    # ---------------------------------------------------------------- lifecycle

    @property
    def where(self) -> str:
        return "(headless browser)" if self._headless else "(browser window)"

    @property
    def started(self) -> bool:
        """Whether the browser can still be used, not only its worker thread.

        Asks the browser: the user may have closed the window, and Playwright
        learns of that only while it is being used.
        """
        if not self._running:
            return False
        try:
            return self._submit(self._usable, timeout=LIVENESS_TIMEOUT_S)
        except InteractionFailed:
            return True  # busy, not gone; the next call reports it if it is stuck

    @property
    def _running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _usable(self) -> bool:
        """Whether a page is open, moving to one still open if the current one closed."""
        try:
            self._context.cookies()  # a round trip, which delivers any close events
            if self._page.is_closed():
                pages = self._open_pages()
                if not pages:
                    return False
                self._page = pages[-1]
                # Refs read before the switch must fail: the approval check would
                # still judge them by the page that closed.
                self._oldest_generation = self._generation + 1
        except Exception as e:  # noqa: BLE001 — the browser is gone
            logger.debug("Browser no longer answers: %s", e)
            return False
        return True

    def start(self) -> None:
        """Launch the browser. Idempotent; blocks until it is usable."""
        with self._lock:
            if self._running:
                return
            self._ready.clear()
            self._start_error = None
            self._thread = threading.Thread(
                target=self._run, name="gaia-browser", daemon=True
            )
            self._thread.start()

        # Launch budget is deliberately larger than an op: a first run may be
        # unpacking the browser bundle.
        if not self._ready.wait(timeout=90.0):
            raise BrowserLaunchFailed("browser did not become ready within 90s")
        if self._start_error is not None:
            raise self._start_error

    def close(self) -> None:
        """Shut the browser down and join the worker thread."""
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                self._thread = None
                return
            self._jobs.put(_SHUTDOWN)
        thread.join(timeout=20.0)
        if thread.is_alive():
            logger.warning("Browser worker did not exit within 20s; abandoning it.")
        with self._lock:
            self._thread = None

    def _run(self) -> None:
        """Worker thread: owns every Playwright object for its whole life."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            self._start_error = BrowserNotInstalled(str(e))
            self._ready.set()
            return

        pw = None
        try:
            pw = sync_playwright().start()
            self._pw = pw
            try:
                self._browser = self._launch(pw)
            except Exception as e:  # noqa: BLE001 — re-raised as an actionable error
                msg = str(e)
                if "Executable doesn't exist" in msg or "playwright install" in msg:
                    self._start_error = BrowserNotInstalled(msg.split("\n")[0])
                else:
                    self._start_error = BrowserLaunchFailed(msg.split("\n")[0])
                self._ready.set()
                return

            ctx_kwargs: Dict[str, Any] = {}
            if self._storage_state:
                ctx_kwargs["storage_state"] = self._storage_state
            if self._user_agent:
                ctx_kwargs["user_agent"] = self._user_agent
            self._context = self._browser.new_context(**ctx_kwargs)
            self._context.set_default_timeout(self._nav_timeout_ms)
            self._install_navigation_guard()
            self._page = self._context.new_page()
            self._context.on("dialog", self._on_dialog)

            logger.info(
                "Browser started (headless=%s, session=%s)",
                self._headless,
                "restored" if self._storage_state else "fresh",
            )
            self._ready.set()
            self._pump()
        except BaseException as e:  # noqa: BLE001 — surfaced to start()/submit()
            if not self._ready.is_set():
                self._start_error = BrowserLaunchFailed(str(e).split("\n")[0])
                self._ready.set()
            else:
                logger.error("Browser worker died: %s", e)
        finally:
            for obj, what in (
                (self._context, "context"),
                (self._browser, "browser"),
                (pw, "playwright"),
            ):
                if obj is None:
                    continue
                try:
                    obj.stop() if what == "playwright" else obj.close()
                except Exception as e:  # noqa: BLE001 — teardown is best-effort
                    logger.debug("Browser %s teardown: %s", what, e)
            self._pw = self._browser = self._context = self._page = None
            logger.info("Browser stopped")

    def _launch(self, pw):
        """Launch Chromium, with speculative loading off when navigation is screened.

        Chromium does not pause a speculative load for the guard, so the guard
        cannot screen one.
        """
        if self._allow_navigation is None:
            return pw.chromium.launch(headless=self._headless)
        global _playwright_switches
        if _playwright_switches is None:
            # Chromium reports its command line only under --enable-automation.
            # Always headless, so no second window shows; the lists are the same.
            probe = pw.chromium.launch(headless=True, args=["--enable-automation"])
            try:
                _playwright_switches = probe.new_browser_cdp_session().send(
                    "Browser.getBrowserCommandLine"
                )["arguments"]
            finally:
                probe.close()
        # Only the last list of each switch counts, so extend Playwright's.
        args = []
        for switch, features in NO_SPECULATIVE_LOADS.items():
            defaults = [
                arg.partition("=")[2]
                for arg in _playwright_switches
                if arg.startswith(f"{switch}=")
            ]
            args.append(f"{switch}={','.join(defaults[-1:] + [features])}")
        return pw.chromium.launch(headless=self._headless, args=args)

    def _pump(self) -> None:
        """Run submitted jobs until shutdown."""
        while True:
            job = self._jobs.get()
            if job is _SHUTDOWN:
                return
            fn, result_q = job
            try:
                result_q.put(("ok", fn()))
            except BaseException as e:  # noqa: BLE001 — re-raised in the caller
                result_q.put(("err", e))

    def _submit(
        self,
        fn: Callable[[], Any],
        *,
        timeout: Optional[float] = None,
        waiting: Optional["_Step"] = None,
    ) -> Any:
        """Run ``fn`` on the worker thread and return its value.

        When the wait runs out, ``waiting`` sends nothing more to the page.
        """
        if not self._running:
            raise BrowserNotStarted()
        result_q: "queue.Queue[Any]" = queue.Queue(maxsize=1)
        self._jobs.put((fn, result_q))
        try:
            kind, payload = result_q.get(timeout=timeout or self._op_timeout_s)
        except queue.Empty:
            late = (
                f"the browser did not respond within {timeout or self._op_timeout_s:g}s"
            )
            if waiting is not None and waiting.abandon():
                raise StepUnanswered(f"In detail: {late}.") from None
            raise InteractionFailed("page", "complete the operation", late) from None
        if kind == "err":
            raise payload
        return payload

    def _submit_step(self, fn: Callable[["_Step"], Dict[str, Any]]) -> Dict[str, Any]:
        """Run one step that changes the page: once the page got it, no failure is a plain one."""
        step = _Step()
        try:
            return self._submit(lambda: fn(step), waiting=step)
        except StepOutcome:
            raise
        except Exception as e:  # noqa: BLE001 — re-raised, or named in the result
            if not step.did:
                raise
            raise StepDone(
                f"Then something went wrong: {_first_line(e)}",
                did=step.did,
                missing=not step.whole,
            ) from e

    # ------------------------------------------------------------------- actions

    def goto(self, url: str) -> Dict[str, Any]:
        """Navigate and return a fresh snapshot."""

        def _go() -> Dict[str, Any]:
            self._last_blocked = None
            self._guard_failure = None
            self._fetch_failure = None
            self._redirects.clear()
            try:
                self._page.goto(url, wait_until="domcontentloaded")
            except Exception as e:  # noqa: BLE001 — re-raised with the URL
                # A blocked hop surfaces as an abort or a timeout, neither of
                # which says why. Report the refusal instead of the symptom.
                if self._guard_failure:
                    raise NavigationGuardFailed(url, self._guard_failure) from e
                if self._last_blocked:
                    raise NavigationBlocked(url, self._last_blocked) from e
                if self._fetch_failure:
                    raise NavigationFailed(url, self._fetch_failure) from e
                raise NavigationFailed(url, str(e).split("\n")[0]) from e
            self._await_script_redirect()
            self._assert_landed_somewhere_allowed(url)
            self._settle()
            return self._snapshot()

        return self._submit(_go, timeout=self._nav_timeout_ms / 1000 + 15)

    def snapshot(self) -> Dict[str, Any]:
        return self._submit(self._snapshot)

    def click(self, ref: str) -> Dict[str, Any]:
        ref_selector(ref)  # validate before touching the page

        def _click(step: _Step) -> Dict[str, Any]:
            loc = self._locator_for(ref)
            if loc.count() == 0:
                raise ElementNotFound(ref)
            prev_url = self._page.url
            pages_before = self._open_pages()
            try:
                # A disabled control never becomes actionable, so Playwright
                # would wait out the entire timeout before saying so. Ask first:
                # 30 seconds to learn "the button is greyed out" is 30 seconds
                # the agent could have spent on the thing that does work.
                if not loc.first.is_enabled(timeout=2_000):
                    raise InteractionFailed(ref, "click", "the element is disabled")
                # Playwright auto-waits for actionability and scrolls into view,
                # which is most of what makes a hand-rolled driver flaky.
                step.sending(f"Clicked {ref}.")
                loc.first.click(timeout=self._nav_timeout_ms)
            except InteractionFailed:
                raise
            except Exception as e:  # noqa: BLE001 — re-raised with the ref
                detail = _first_line(e)
                log = str(e)
                # A lost connection may have no action log. A dialog covering
                # the button now could itself have been caused by the click.
                if step.did and (
                    CLICK_SENT in log or not any(msg in log for msg in CLICK_WAITING)
                ):
                    raise StepUnanswered(detail) from e
                step.not_sent()
                blocker = self._covering_element(ref)
                if blocker:
                    detail = (
                        f"it is covered by {blocker}. Dismiss or close that "
                        "first, then click again"
                    )
                raise InteractionFailed(ref, "click", detail) from e
            self._settle_after_action(prev_url, pages_before)
            self._assert_landed_somewhere_allowed(self._page.url)
            return self._snapshot()

        return self._submit_step(_click)

    def type_text(
        self, ref: str, text: str, *, press_enter: bool = False
    ) -> Dict[str, Any]:
        """Fill a text field, or pick an option when the target is a ``<select>``."""
        ref_selector(ref)  # validate before touching the page

        def _type(step: _Step) -> Dict[str, Any]:
            loc = self._locator_for(ref)
            if loc.count() == 0:
                raise ElementNotFound(ref)
            target = loc.first
            prev_url = self._page.url
            pages_before = self._open_pages()
            tag = target.evaluate(r"""el => {
                  const hints = (el.autocomplete || '').toLowerCase().split(/\s+/);
                  if (el.type === 'password' || hints.some(h =>
                      ['one-time-code', 'current-password', 'new-password'].includes(h))) return 'secret';
                  return el.tagName.toLowerCase();
                }""")
            if tag == "secret":
                raise InteractionFailed(
                    ref, "type into", "Use browser_login to sign in by hand."
                )
            # Ask before marking the edit as sent. A failed check here cannot
            # have changed the field, even if the page has since gone away.
            try:
                if not target.is_enabled(timeout=2_000):
                    raise InteractionFailed(ref, "edit", "the field is disabled")
                if tag != "select" and not target.is_editable(timeout=2_000):
                    raise InteractionFailed(ref, "edit", "the field is read-only")
            except InteractionFailed:
                raise
            except Exception as e:  # a non-field can reject is_editable itself
                raise InteractionFailed(ref, "edit", _first_line(e)) from e

            typed = False
            before = target.evaluate(_CHOSEN_JS if tag == "select" else _TYPED_JS)
            try:
                if tag == "select":
                    step.sending(f"Chose the option in {ref}.")
                    target.select_option(label=text)
                else:
                    step.sending(f"Typed into {ref}.", whole=not press_enter)
                    target.fill(text, timeout=self._nav_timeout_ms)
                    typed = True
                    if press_enter:
                        step.sending(
                            f"Typed into {ref}, but Enter was not pressed.", whole=False
                        )
                        # focus() + keyboard, rather than locator.press():
                        # press re-runs the full actionability check, which a
                        # live TUI run stalled on for its whole 30s budget on a
                        # field the next attempt typed into fine (the box had
                        # opened its autocomplete, and the machine was busy
                        # running inference). focus() is cheap and does not
                        # wait on actionability.
                        #
                        # The explicit focus() is load-bearing: relying on
                        # fill()'s focus and pressing at page level submitted
                        # nothing on Wikipedia, because the autocomplete
                        # re-renders the widget between the two calls.
                        target.focus(timeout=self._nav_timeout_ms)
                        step.sending(f"Typed into {ref} and pressed Enter.")
                        self._page.keyboard.press("Enter")
            except Exception as e:  # noqa: BLE001 — re-raised with the ref
                if not step.did or (typed and not step.whole):
                    raise
                # Playwright checks the target and the available options before
                # dispatch. A missing option can appear only in its call log.
                detail = _first_line(e)
                refused = ""
                if not typed:
                    if tag == "select" and "did not find some options" in str(e):
                        refused = "Playwright did not find some options."
                    elif tag != "select" and any(
                        reason in detail
                        for reason in (
                            "Element is not an <input>",
                            "cannot be filled",
                            "Malformed value",
                            "Cannot type text into input[type=number]",
                        )
                    ):
                        refused = detail
                    else:
                        try:
                            now = target.evaluate(
                                _CHOSEN_JS if tag == "select" else _TYPED_JS,
                                timeout=self._nav_timeout_ms,
                            )
                        except Exception as lost:  # noqa: BLE001 — named in the result
                            detail = f"{detail} {_first_line(lost)}"
                        else:
                            if now != before:
                                if press_enter and tag != "select":
                                    step.sending(
                                        f"Typed into {ref}, but Enter was not pressed.",
                                        whole=False,
                                    )
                                raise
                            # The field is as it was and the page still answers, so
                            # anything but a timeout is Playwright's own refusal.
                            if type(e).__name__ != "TimeoutError" or any(
                                msg in str(e) for msg in EDIT_WAITING
                            ):
                                refused = detail
                if refused:
                    step.not_sent()
                    action = "select an option in" if tag == "select" else "type into"
                    raise InteractionFailed(ref, action, refused) from e
                # Without a definite refusal, a change handler might have run
                # before the page stopped responding.
                if not typed and tag != "select" and press_enter:
                    detail = f"Enter was not pressed. {detail}"
                raise StepUnanswered(detail) from e
            self._settle_after_action(prev_url, pages_before)
            self._assert_landed_somewhere_allowed(self._page.url)
            return self._snapshot()

        return self._submit_step(_type)

    def back(self) -> Dict[str, Any]:
        """Go back: history for a normal page, close-and-return for a popup.

        A tab the driver adopted is not in the opener's history, so "back"
        there means closing it and describing the page that opened it —
        otherwise a task that opens a detail tab can never return to the index
        it came from.
        """

        def _back(step: _Step) -> Dict[str, Any]:
            pages = self._open_pages()
            # Check for an expired queue entry before closing or navigating.
            step.sending("Went back.")
            if len(pages) > 1 and self._page is pages[-1]:
                closing = self._page
                self._page = pages[-2]
                try:
                    closing.close()
                except Exception as e:  # noqa: BLE001 — already gone
                    logger.debug("Closing popup: %s", e)
            else:
                try:
                    self._page.go_back(wait_until="domcontentloaded")
                except Exception as e:  # the URL can change before the load times out
                    raise StepUnanswered(_first_line(e)) from e
            self._settle()
            return self._snapshot()

        return self._submit_step(_back)

    def find(self, query: str, context: int = 160) -> Dict[str, Any]:
        """Locate ``query`` in the page and return its surroundings.

        A snapshot caps interactive elements and readable text, so anything
        past those limits is invisible — a 200-row inventory simply has no
        item 150 in it. Searching the live DOM reaches what the snapshot had
        to leave out, and costs a few hundred tokens instead of the whole
        page.
        """

        def _find() -> Dict[str, Any]:
            return self._page.evaluate(_FIND_JS, [query, context])

        return self._submit(_find)

    def current_url(self) -> str:
        return self._submit(lambda: self._page.url)

    def origin_has_cookies(self, origin: str) -> bool:
        """Whether the live context holds a cookie that covers ``origin``.

        Sign-in state belongs to the browser context, not to the URL the user
        signed in at: after logging in at ``accounts.google.com`` the same
        context is authenticated for ``mail.google.com``. Asking the context
        is the only way to see that; comparing against the login origin misses
        every identity-provider split, which is most real sign-ins.
        """

        def _check() -> bool:
            from urllib.parse import urlparse

            host = (urlparse(origin).hostname or "").lower()
            if not host:
                return False
            for c in self._context.cookies():
                domain = str(c.get("domain") or "").lstrip(".").lower()
                if not domain:
                    continue
                if host == domain or host.endswith("." + domain):
                    return True
            return False

        return self._submit(_check)

    def cookies(self) -> List[Dict[str, Any]]:
        """Cookies held by the live context."""
        return self._submit(self._read_cookies)

    def storage_state(self) -> Dict[str, Any]:
        """Cookies + localStorage for the live context."""
        return self._submit(self._read_storage_state)

    def wait_for_login(
        self,
        url: str,
        *,
        timeout_s: float = DEFAULT_LOGIN_TIMEOUT_S,
        poll_s: float = 1.0,
    ) -> Dict[str, Any]:
        """Open ``url`` and block until the user has signed in.

        Sign-in is inferred, and the inference has to survive **email-first**
        flows (Google, Microsoft): step one asks for an address and shows no
        password field at all, while analytics and CSRF cookies land in the
        first second. "No password visible plus a new cookie" would call that
        a success about a second in and persist a logged-out session.

        So the signal is a *transition*, not a state: a password field has to
        have been seen and then gone, together with a navigation or a new
        cookie. Flows that never show one (passkey, an already-open SSO
        session) fall back to requiring both signals plus a longer dwell.
        Nothing is concluded inside ``MIN_DWELL_S`` either way.

        Conservative on purpose: a false negative costs the user a retry, a
        false positive saves a session that is not one and then fails
        confusingly on the next run.
        """

        def _login() -> Dict[str, Any]:
            import time as _time

            try:
                self._page.goto(url, wait_until="domcontentloaded")
            except Exception as e:  # noqa: BLE001 — re-raised with the URL
                raise NavigationFailed(url, str(e).split("\n")[0]) from e

            start_url = self._page.url
            cookies_before = {
                (c.get("name"), c.get("domain")) for c in self._context.cookies()
            }
            started = _time.monotonic()
            deadline = started + timeout_s
            saw_password = False

            while _time.monotonic() < deadline:
                _time.sleep(poll_s)
                try:
                    has_password = (
                        self._page.locator("input[type=password]:visible").count() > 0
                    )
                    now_url = self._page.url
                    cookies_now = {
                        (c.get("name"), c.get("domain"))
                        for c in self._context.cookies()
                    }
                except Exception:  # noqa: BLE001 — mid-navigation; try next poll
                    continue

                if has_password:
                    saw_password = True
                    continue

                elapsed = _time.monotonic() - started
                if elapsed < MIN_DWELL_S:
                    continue

                moved = now_url != start_url
                new_cookies = bool(cookies_now - cookies_before)
                if saw_password:
                    done = moved or new_cookies
                else:
                    # Never saw a password field: could be a passkey or an
                    # already-live SSO session, or could be an email-first
                    # page still on step one. Demand both signals and more
                    # time before believing it.
                    done = moved and new_cookies and elapsed >= NO_PASSWORD_DWELL_S

                if done:
                    self._settle()
                    snap = self._snapshot()
                    snap["signed_in"] = True
                    return snap

            raise LoginTimedOut(url, timeout_s)

        # The submit budget must outlast the human, not the machine.
        return self._submit(_login, timeout=timeout_s + 30)

    # ------------------------------------------------------------------ internals

    def _read_cookies(self) -> List[Dict[str, Any]]:
        return self._context.cookies()

    def _read_storage_state(self) -> Dict[str, Any]:
        # Named apart from ``self._storage_state`` (the seed state passed
        # to __init__): an instance attribute of the same name would
        # shadow this method and _submit would get a dict, not a callable.
        return self._context.storage_state()

    def _install_navigation_guard(self) -> None:
        """Screen every document navigation, not just the ones we initiate.

        Checking the URL at ``browser_open`` only covers the first hop. A link
        the model clicks, a redirect the server sends, and a script-driven
        navigation all reach the network without passing that check — so a page
        could walk the browser to a private address and hand its body back as
        page text. Screening in the browser covers all of them once, instead of
        bolting a check onto each entry point and missing the next.

        Uses the DevTools ``Fetch`` domain because it pauses at each redirect
        hop before the request is sent; Playwright's ``route`` only sees the
        first. Chromium follows the redirect itself, so method, body, cookies
        and the page's final address are the browser's own. The session is
        browser-wide, which covers popups and iframes from their first request.

        Only document requests are screened: subresources inherit the
        document's origin, and validating every image would put a DNS lookup in
        front of every asset on the page.
        """
        if self._allow_navigation is None:
            return
        cdp = self._browser.new_browser_cdp_session()
        cdp.on("Fetch.requestPaused", lambda event: self._screen_hop(cdp, event))
        cdp.send(
            "Fetch.enable",
            {"patterns": [{"resourceType": "Document", "requestStage": "Request"}]},
        )

    def _screen_hop(self, cdp, event: Dict[str, Any]) -> None:
        """Let one paused document request go out, or refuse it."""
        request_id = event["requestId"]
        refusal = self._hop_refusal(event)
        try:
            if refusal is None:
                cdp.send("Fetch.continueRequest", {"requestId": request_id})
            else:
                cdp.send(
                    "Fetch.failRequest",
                    {"requestId": request_id, "errorReason": refusal},
                )
        except Exception as e:  # noqa: BLE001 — an unanswered request is never sent
            logger.debug("Paused request %s went away: %s", request_id, e)

    def _hop_refusal(self, event: Dict[str, Any]) -> Optional[str]:
        """The DevTools error reason this request must fail with, or None to allow it."""
        url = event["request"]["url"]
        previous = event.get("redirectedRequestId")
        hops = self._redirects.pop(previous, 0) + 1 if previous else 0
        if hops:
            self._redirects[event["requestId"]] = hops
        if hops > MAX_REDIRECT_HOPS:
            self._fetch_failure = f"more than {MAX_REDIRECT_HOPS} redirects"
            return "Failed"
        try:
            allowed = self._allow_navigation(url)
        except Exception as e:  # noqa: BLE001 — a check that fails refuses
            logger.error(
                "Navigation guard failed for %s (%s); refusing the request.", url, e
            )
            self._guard_failure = f"{type(e).__name__}: {e}"
            return "BlockedByClient"
        if allowed:
            return None
        logger.warning("Blocked navigation to %s", url)
        self._last_blocked = url
        return "BlockedByClient"

    def _assert_landed_somewhere_allowed(self, requested: str) -> None:
        """Refuse to hand back a page that ended up off the public internet.

        The navigation guard screens each request before it is sent; this is
        the second check. It looks at where the page actually ended up and
        blanks it rather than snapshotting it, so the body never reaches the
        model.
        """
        if self._allow_navigation is None:
            return
        try:
            landed = self._page.url
        except Exception:  # noqa: BLE001 — nothing to vouch for
            return
        if not landed or landed.startswith(("about:", "chrome-error:")):
            return
        if self._allow_navigation(landed):
            return
        try:
            self._page.goto("about:blank")
        except Exception as e:  # noqa: BLE001 — best-effort scrub
            logger.debug("Could not blank a blocked page: %s", e)
        raise NavigationBlocked(requested, landed)

    def _on_dialog(self, dialog) -> None:
        """Record a native dialog and dismiss it.

        Playwright auto-dismisses ``confirm()`` when nothing is listening, so
        the call returns false and the branch the user asked for quietly does
        not run — a live probe clicked "Archive record" and the page reported
        KEPT. Dismissing is still the right default (accepting would be taking
        the irreversible choice on the user's behalf), but it must be VISIBLE:
        the message is carried into the next snapshot so the model can say a
        confirmation appeared and was declined.
        """
        try:
            self._pending_dialog = f"{dialog.type}: {dialog.message}"
            logger.info("Dismissed a %s dialog: %s", dialog.type, dialog.message)
            dialog.dismiss()
        except Exception as e:  # noqa: BLE001 — dialog already gone
            logger.debug("Dialog handling: %s", e)

    def _covering_element(self, ref: str) -> Optional[str]:
        """What sits on top of ``ref``, if anything.

        Playwright reports a covered control as a plain actionability timeout,
        which tells the model nothing it can act on. A cookie wall or a modal
        is the single most common reason a click will not land, and naming it
        turns a dead end into an obvious next step.
        """
        try:
            return self._locator_for(ref).evaluate(r"""(el) => {
                    const r = el.getBoundingClientRect();
                    const top = document.elementFromPoint(
                        r.left + r.width / 2, r.top + r.height / 2);
                    if (!top || top === el || el.contains(top)) return null;
                    const label = (top.innerText || '').replace(/\s+/g, ' ')
                        .trim().slice(0, 60);
                    return label
                        ? `"${label}"`
                        : `a <${top.tagName.toLowerCase()}> overlay`;
                }""")
        except Exception:  # noqa: BLE001 — diagnosis is best-effort
            return None

    def _open_pages(self) -> list:
        """Live pages in the context, newest last."""
        try:
            return [p for p in self._context.pages if not p.is_closed()]
        except Exception:  # noqa: BLE001 — context going away
            return []

    def _adopt_newest_page(self, before: Optional[list] = None) -> None:
        """Switch to a tab THIS action opened, before snapshotting.

        The context "page" event fires asynchronously — by the time it lands,
        the click has already returned and the snapshot has already described
        the opener. So the swap has to happen here, synchronously, in the same
        call the model is waiting on.

        ``before`` is the page list from just before the action, and it is
        load-bearing: adopting "the last page in the context" instead meant a
        popup left open by an EARLIER action got adopted by every later click.
        A live run clicked "Delete account permanently" and was handed a
        report page opened two tests previously — the tool reported success
        against a page it had never navigated to.
        """
        # Give the popup a beat to materialise — but pump Playwright's loop
        # rather than sleeping on it. time.sleep() on this thread starves the
        # sync API's own event loop, so the new page object is never created
        # and target=_blank looks like it did nothing at all.
        known = set(map(id, before if before is not None else self._open_pages()))
        try:
            for _ in range(10):
                if [p for p in self._open_pages() if id(p) not in known]:
                    break
                self._page.wait_for_timeout(100)
        except Exception:  # noqa: BLE001 — nothing to adopt
            return
        fresh = [p for p in self._open_pages() if id(p) not in known]
        if not fresh or fresh[-1] is self._page:
            return
        newest = fresh[-1]
        try:
            newest.wait_for_load_state("domcontentloaded", timeout=10_000)
        except Exception as e:  # noqa: BLE001 — describe it anyway
            logger.debug("Popup did not settle: %s", e)
        logger.info("Following popup to %s", newest.url)
        self._page = newest

    def _settle_after_action(
        self, prev_url: str, pages_before: Optional[list] = None
    ) -> None:
        """Settle after a click/keypress that *might* navigate.

        An action can start a navigation that has not committed by the time the
        call returns. Snapshotting then captures the OLD document: the tool
        reports the previous URL and hands the model refs that are about to
        stop existing. That is not theoretical — it is what made a Wikipedia
        search look like it had submitted nothing, while the browser was in
        fact mid-navigation ("Execution context was destroyed").

        So wait briefly for the URL to change, then for the new document. An
        action that navigates nowhere costs the poll window and no more.
        """
        import time as _time

        self._adopt_newest_page(pages_before)

        deadline = _time.monotonic() + NAV_SETTLE_S
        while _time.monotonic() < deadline:
            try:
                if self._page.url != prev_url:
                    break
            except Exception as e:  # noqa: BLE001 — mid-swap; try again
                logger.debug("Page URL unreadable mid-navigation: %s", e)
            try:
                self._page.wait_for_timeout(50)
            except Exception:  # noqa: BLE001 — page swapped under us
                _time.sleep(0.05)

        try:
            self._page.wait_for_load_state("domcontentloaded", timeout=10_000)
        except Exception as e:  # noqa: BLE001 — already loaded, or never navigated
            logger.debug("Load-state wait after navigation: %s", e)
        self._await_script_redirect()
        self._settle()

    def _await_script_redirect(self) -> None:
        """Give a ``setTimeout``-driven redirect a chance to fire.

        An interstitial that forwards itself a moment later is common on login
        and tracking hops. Returning the interstitial hands the model a page
        that says "Redirecting…" and nothing else, which reads as a dead end.
        """
        try:
            before = self._page.url
            for _ in range(int(SCRIPT_REDIRECT_S * 10)):
                self._page.wait_for_timeout(100)
                if self._page.url != before:
                    self._page.wait_for_load_state("domcontentloaded", timeout=10_000)
                    return
        except Exception as e:  # noqa: BLE001 — nothing to wait for
            logger.debug("Redirect wait: %s", e)

    def _settle(self) -> None:
        """Give client-side rendering a beat to finish.

        ``networkidle`` is the honest signal but hangs forever on pages with
        long-polling or analytics beacons, so it is bounded and its timeout is
        not an error — a page that never goes idle is still readable.
        """
        try:
            self._page.wait_for_load_state("networkidle", timeout=3000)
        except Exception as e:  # noqa: BLE001 — see docstring; this is not a failure
            logger.debug("Page did not reach network idle: %s", e)

    def _snapshot(self) -> Dict[str, Any]:
        """Describe the page, including anything inside same-origin iframes.

        Support portals, payment fields and embedded widgets live in iframes,
        and a document-level query cannot see into one — such a page came back
        with zero elements, so the agent reported there was nothing on it.

        Each frame is snapshotted in its own context and merged. A ref records
        which frame issued it (``g4f2e7``) so the click can be routed back to
        the same frame; the main frame keeps the plain ``g4e7`` form.
        """
        self._generation += 1
        gen = self._generation
        snap = self._page.evaluate(_SNAPSHOT_JS, snapshot_args(gen))
        if self._pending_dialog:
            snap["dialog"] = self._pending_dialog
            self._pending_dialog = None
        frames = [f for f in self._page.frames if f is not self._page.main_frame]
        readable = []
        for index, frame in enumerate(frames, 1):
            try:
                readable.append(
                    (frame, frame.evaluate(_SNAPSHOT_JS, snapshot_args(gen)))
                )
            except Exception as e:  # noqa: BLE001 — cross-origin or detached
                logger.debug("Frame %s not readable: %s", index, e)
        snap, self._frames_by_ref = merge_frames(snap, readable, gen)
        return snap

    def _locator_for(self, ref: str):
        """Locator for ``ref``, in whichever frame issued it.

        The frame number lives only in the ref we hand the model — inside the
        frame the attribute is still the plain ``g4e7`` the script stamped, so
        it has to come back off before the selector is built.
        """
        ref_selector(ref)  # validate the caller-supplied form
        issued = re.match(r"g(\d+)", ref)
        if issued and int(issued[1]) < self._oldest_generation:
            raise ElementNotFound(ref)
        frame = (getattr(self, "_frames_by_ref", None) or {}).get(ref)
        return (frame or self._page).locator(ref_selector(in_frame_ref(ref)))


def installed() -> bool:
    """True when the Playwright Python package is present.

    Uses ``find_spec`` rather than importing: this is called during tool
    registration on every agent build, and importing Playwright just to ask
    whether it exists would cost startup time on runs that never browse.

    Says nothing about the browser binary — that failure surfaces at launch
    with a message telling the user to run ``playwright install``.
    """
    try:
        return importlib.util.find_spec("playwright.sync_api") is not None
    except ModuleNotFoundError:
        # find_spec imports the PARENT package to search it, and raises rather
        # than returning None when the parent itself is absent. Core installs
        # do not ship Playwright, so that is the ordinary answer here, not an
        # error: no Playwright, no browser tools.
        return False


__all__: List[str] = ["PlaywrightDriver", "installed", "DEFAULT_LOGIN_TIMEOUT_S"]
