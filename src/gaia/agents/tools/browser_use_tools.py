# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""BrowserUseToolsMixin — a real browser the agent can act in.

Complements :class:`~gaia.agents.tools.browser_tools.BrowserToolsMixin` rather
than replacing it. ``fetch_page`` is one HTTP GET and costs ~200 ms; this
carries a live Chromium. Most reading should still go through ``fetch_page``.
This is for what that cannot do: pages behind a login, and pages that only
exist after JavaScript runs.

Six tools, deliberately. Every tool schema is ~155 prompt tokens and the model
prefills at ~387 tok/s, so each one costs ~0.4 s on every LLM call that sees
it. They live in a lazy bundle for that reason.

Two browsers, one rule (:meth:`BrowserUseToolsMixin._pane`). A chat open in
GAIA desktop's window uses the desktop app's browser pane, which the user can
see; every other chat uses a headless Chromium through Playwright's Python API.
Every tool result's first line names which one answered.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Optional,
    Tuple,
)
from urllib.parse import urlparse

from gaia.agents.base.call_risk import NEEDS_PERSON_ARG, RISK_NOTE_ARG
from gaia.agents.base.tool_grants import (
    BROWSER_PANE_SKILL,
    DEV_SERVER_TOOL,
    SITE_ARG,
    pane_tool_name,
)
from gaia.browser.errors import (
    BrowserError,
    PageDialogOpen,
    PaneNoReply,
    PaneSignInByHand,
    StepOutcome,
)
from gaia.browser.snapshot import as_ref, is_pick_ref
from gaia.browser.untrusted import fence, page_words, site_words
from gaia.canonical_path import is_off_this_pc
from gaia.logger import get_logger

if TYPE_CHECKING:
    from gaia.browser.base import BrowserDriver
    from gaia.browser.dev_servers import DevServerSpec

logger = get_logger(__name__)

#: Origins the agent has an authenticated session for this run. Interacting
#: with one of these is what flips a click from ungated to confirmed.
_AUTHENTICATED_MARKER = "_browser_authenticated_origins"

#: Calls that act on the page rather than only describing it. ``browser_open``
#: is here because a GET can act: an unsubscribe, logout or "delete" link is a
#: plain navigation, and inside a signed-in session that is a real change.
_ACTING = frozenset({"browser_click", "browser_type", "browser_upload", "browser_open"})

#: Phrases in a control's own label that mark an action you cannot take back —
#: money moved, an account destroyed, something published.
#:
#: Deliberately phrases, not verbs. Bare "submit", "confirm", "save", "send",
#: "apply", "continue" and "order" are the most common words on the web —
#: gating them would put a prompt in front of every search box and sort
#: control, and a gate that fires constantly is one people learn to click
#: through. "Order by price" must not prompt; "Place order" must.
#:
#: Matched as whole words against the element's accessible name, so "reorder"
#: and "in order to" do not trip "order".
_IRREVERSIBLE_PHRASES = (
    # money
    "pay now",
    "pay and",
    "confirm payment",
    "complete purchase",
    "purchase",
    "buy now",
    "place order",
    "order now",
    "confirm order",
    "place your order",
    "place my order",
    "submit order",
    "submit your order",
    "complete order",
    "complete your order",
    "complete booking",
    "complete your booking",
    "place bid",
    "buy it now",
    "checkout",
    "check out",
    "transfer",
    "withdraw",
    "send money",
    "donate",
    # destruction
    "delete",
    "permanently",
    "deactivate",
    "close account",
    "terminate",
    "erase",
    "wipe",
    "empty trash",
    "cancel subscription",
    "cancel my subscription",
    "cancel your subscription",
    "cancel membership",
    "unsubscribe",
    # publishing / outbound
    "send email",
    "send message",
    "publish",
    "send invite",
    "create account",
    "create an account",
    "create your account",
    "create my account",
    "create new account",
    "create a new account",
    "create free account",
    "create a free account",
    "create your free account",
    # access and data
    "remove account",
    "revoke",
    "leave organization",
    "leave organisation",
    "leave team",
    "leave workspace",
    "reset",
    "discard",
)

#: Paying or buying with an amount on the button: "Pay $49.99", "Purchase 3 for 12".
_PAY_AMOUNT_RE = re.compile(
    r" (pay|purchase|buy|subscribe)( (usd|eur|gbp|cad|aud|inr|jpy|now|for))* \d"
)


#: Pane tools that read or act on a page. Off loopback, each asks before it touches a site.
_PANE_SITE_TOOLS = frozenset(
    {
        "browser_open",
        "browser_snapshot",
        "browser_find",
        "browser_back",
        "browser_screenshot",
        "browser_logs",
        "browser_click",
        "browser_type",
        "browser_upload",
        "browser_press",
        "browser_dialog",
        "browser_eval",
    }
)

#: Pane tools that act on one element, which may sit in a frame from another site.
_PANE_ELEMENT_TOOLS = frozenset(
    {"browser_click", "browser_type", "browser_upload", "browser_press"}
)

#: The longest browser_eval script; the prompt shows every character of one.
MAX_EVAL_SCRIPT_CHARS = 500

#: The most of a browser_eval value the model reads, however much the page returned.
MAX_SCRIPT_RESULT_CHARS = 4000

#: What a click on a ref the last read of the page didn't hold is, for the gate.
_UNKNOWN_REF_LABEL = "an element GAIA has not read on the page"

#: Shown when the gate could not read the page's box; it then asks, as for an unknown click.
_UNREAD_DIALOG = {
    "type": "confirm",
    "message": "a box on the page (it could not be read)",
    "url": "",
}

#: What browser_batch may run, and the ones that change the page without reading it back.
_BATCH_STEPS = (
    "browser_open",
    "browser_click",
    "browser_type",
    "browser_press",
    "browser_back",
    "browser_snapshot",
    "browser_screenshot",
)
_BATCH_ACTS = frozenset({"browser_click", "browser_type", "browser_press"})
#: Batch steps that are browser-pane skill tools when called on their own.
_PANE_SKILL_STEPS = frozenset({"browser_press", "browser_screenshot"})
MAX_BATCH_STEPS = 10

#: What a browser-pane skill tool says in a chat with no pane to drive.
PANE_SKILL_UNAVAILABLE = (
    "Error: not run. The browser-pane tools work only in a chat open in GAIA "
    "desktop with the browser pane beside it, and this chat has none. Use "
    "browser_open and browser_snapshot, or ask the user to open this chat in "
    "GAIA desktop."
)


#: Opt-in that lets the live browser reach loopback and private LAN addresses.
ALLOW_PRIVATE_ENV = "GAIA_BROWSER_ALLOW_PRIVATE"
_allow_private_logged = False


def browser_allows_private() -> bool:
    """Whether :data:`ALLOW_PRIVATE_ENV` is set; says so in the log once per process."""
    global _allow_private_logged  # pylint: disable=global-statement
    on = os.getenv(ALLOW_PRIVATE_ENV, "").strip().lower() in ("1", "true", "yes", "on")
    if on and not _allow_private_logged:
        _allow_private_logged = True
        logger.warning(
            "%s is set: the live browser may open loopback and private LAN "
            "addresses. Link-local, multicast and reserved addresses and blocked "
            "ports stay refused. Unset it when you are done with local servers.",
            ALLOW_PRIVATE_ENV,
        )
    return on


class _Refused(Exception):
    """A tool refusing its arguments; the message goes to the model as written."""


class BrowserUseToolsMixin:
    """Live-browser tools: open, observe, act, and sign in.

    Declares its own confirmation hook, so ANY agent composing this mixin —
    including one scaffolded by ``gaia agent init --tools browser_use`` — is
    gated. It used to rely on ``ChatAgent`` overriding the decision, which left
    every other composer with an ungated browser and a saved sign-in.

    The agent owns one :class:`~gaia.browser.driver.PlaywrightDriver` for its
    lifetime, created on the first call that needs it. Call
    :meth:`cleanup_browser_use` on shutdown to close the browser.
    """

    #: Consulted by ``Agent._tool_requires_confirmation``.
    CONFIRMATION_HOOKS = ("browser_call_needs_confirmation",)
    #: Run by ``Agent.process_query`` when a turn ends.
    TURN_END_HOOKS = ("browser_end_turn",)

    _browser_driver = None  # PlaywrightDriver, lazily created
    _browser_headless: Optional[bool] = None
    #: Origins whose saved sign-in the user already let this chat use.
    _browser_signins_allowed: FrozenSet[str] = frozenset()
    #: Origin of the page currently open. Tracked on navigation so the
    #: confirmation gate never costs a round trip to the browser.
    _browser_current_origin: Optional[str] = None
    _browser_current_url: str = ""
    #: ref -> accessible name, from the last snapshot.
    _browser_last_elements: Optional[dict] = None
    #: The pane serving this chat, or None for headless; read once (see _pane).
    _browser_route = None
    _browser_routed: bool = False
    #: (tool, origins) the site gate just asked about; the tool body takes them.
    _site_pending: Optional[Tuple[Any, str, Tuple[str, ...]]] = None
    #: Whether the browser_eval call the gate last read is on a page on this computer.
    _eval_local: bool = False
    #: (tool, id(args), origins) worked out for the prompt, reused by the gate.
    _site_memo: Optional[Tuple[Tuple[Any, str, str], Tuple[str, ...]]] = None
    #: (id(args), box) the gate read for browser_dialog, so the prompt and the gate agree.
    _dialog_memo: Optional[Tuple[Tuple[Any, str, str], Optional[dict]]] = None
    #: (id(args), spec, already running) of the dev server the prompt showed.
    _dev_pending: Optional[Tuple[Tuple[Any, str, str], "DevServerSpec", bool]] = None
    #: A browser tool's answer was a failure; whoever reads it resets it.
    browser_call_failed: bool = False
    #: That failure came before the page got anything.
    browser_call_refused: bool = False
    #: This chat is the one open in GAIA desktop's window, as of startup.
    _browser_pane_attached: bool = False
    #: Tool name -> body for the browser-pane skill; empty without a pane.
    _pane_tool_bodies: Optional[Dict[str, Callable[..., Any]]] = None

    # ------------------------------------------------------------------ internals

    def _authenticated_origins(self) -> set:
        origins = getattr(self, _AUTHENTICATED_MARKER, None)
        if origins is None:
            origins = set()
            setattr(self, _AUTHENTICATED_MARKER, origins)
        return origins

    def _pane(self):
        """The browser pane serving this chat, or None to use the headless browser.

        The one routing rule, decided once per agent. A chat with no Agent UI
        session, no running desktop app (no discovery file, or its process is
        gone), or an Agent UI session that is not the chat open in the desktop
        window goes headless. A desktop app that is running but does not answer
        raises ``PaneUnreachable`` and is asked again next call: the user is
        looking at the pane, so a hidden headless browser must never act instead.
        """
        if self._browser_routed:
            return self._browser_route
        route = None
        session_id = getattr(getattr(self, "config", None), "ui_session_id", None)
        if session_id:
            from gaia.browser._pane_bridge import PaneBridge, discover
            from gaia.browser.pane_driver import PaneDriver

            disc = discover()
            if disc is not None:
                bridge = PaneBridge(disc)
                bridge.hello()
                if bridge.attach(session_id)["status"] == "attached":
                    route = PaneDriver(bridge, session_id)
        self._browser_route = route
        self._browser_routed = True
        if route is not None:
            logger.info("Browser tools use GAIA desktop's browser pane for this chat")
        return route

    def _ensure_driver(self, *, headless: Optional[bool] = None):
        """Return a started driver: the pane by :meth:`_pane`, else a headless browser."""
        from gaia.browser import driver as browser_driver
        from gaia.browser.errors import BrowserUnavailable

        driver = self._browser_driver
        if driver is not None and driver.started:
            return driver

        # A driver that died (browser crash, user closed the window) is
        # replaced rather than reused — reusing it would raise on every call.
        if driver is not None:
            try:
                driver.close()
            except Exception as e:  # noqa: BLE001 — already dead; log and move on
                logger.debug("Discarding dead browser driver: %s", e)

        # A headed window is only ever asked for by browser_login, which the pane refuses.
        if headless is None:
            pane = self._pane()
            if pane is not None:
                self._browser_driver = pane
                return pane

        if not browser_driver.installed():
            raise BrowserUnavailable()
        self._authenticated_origins().clear()  # a new browser is signed in nowhere
        self._browser_driver = browser_driver.PlaywrightDriver(
            headless=self._browser_headless if headless is None else headless,
            allow_navigation=self._navigation_allowed,
        )
        self._browser_driver.start()
        return self._browser_driver

    @contextmanager
    def _reading(self, tool_name: str) -> Iterator["BrowserDriver"]:
        """The driver for one tool call, scoped to the site its gate approved.

        A pane op may read this chat's dev servers plus the origins the user
        approved for this call, and frames from sites already granted
        "always"; main refuses any other page and skips any other frame, so
        content the user was never asked about cannot reach the model even if
        the gate was skipped.
        """
        from gaia.browser.pane_driver import PaneDriver

        driver = self._ensure_driver()
        approved = self._take_site_approval(tool_name)
        if isinstance(driver, PaneDriver):
            with driver.scoped(approved, self._granted_frames(tool_name)):
                yield driver
        else:
            yield driver

    def _site_granted(self, tool_name: str, origin: str) -> bool:
        """Whether reading ``origin`` would not ask: an earlier "always" on it, or a run that approves everything."""
        console = getattr(self, "console", None)
        if console is None:
            return False
        if console.auto_approve_confirmations_enabled():
            return True
        return bool(console.call_is_granted(tool_name, {SITE_ARG: origin}))

    def _unasked_local(self, tool_name: str, origin: str) -> bool:
        """True for a pane site off the public internet that nobody approved, only Full access.

        Full access answers every prompt, so it must not reach what headless
        refuses (LAN, link-local, local services); an "always" on the site still counts.
        """
        console = getattr(self, "console", None)
        if console is None or not console.auto_approve_confirmations_enabled():
            return False
        if console.call_is_granted(tool_name, {SITE_ARG: origin}):
            return False
        return self._check_navigable(origin) is not None

    def _tab_site_shown(self, driver) -> Callable[[str], bool]:
        """Whether browser_tabs may show a tab's address and title: a dev server or an approved site."""
        from gaia.browser._pane_bridge import origin_of
        from gaia.browser.pane_driver import PaneDriver

        if not isinstance(driver, PaneDriver):
            return lambda url: True
        trusted: List[frozenset] = []

        def shown(url: str) -> bool:
            origin = origin_of(url)
            if not origin:
                return False
            if not trusted:
                try:
                    trusted.append(driver.trusted_origins())
                except BrowserError as e:
                    logger.warning("Could not read this chat's dev servers: %s", e)
                    trusted.append(frozenset())
            if origin in trusted[0]:
                return True
            return self._site_granted(
                "browser_snapshot", origin
            ) and not self._unasked_local("browser_snapshot", origin)

        return shown

    def _granted_frames(self, tool_name: str) -> Optional[Callable[[str], bool]]:
        """The frame-origin check a read uses, or None when nothing is granted yet (saves a lookup)."""
        console = getattr(self, "console", None)
        if console is None:
            return None
        if (
            not console.auto_approve_confirmations_enabled()
            and not console.session_grants()
        ):
            return None
        return lambda origin: self._site_granted(
            tool_name, origin
        ) and not self._unasked_local(tool_name, origin)

    def _take_site_approval(self, tool_name: str) -> List[str]:
        """The origins this call's gate asked about, once. Only a running tool body takes them.

        A local site Full access passed without asking is dropped, whatever the caller.
        """
        pending, self._site_pending = self._site_pending, None
        session = self._call_key(tool_name, None)[0]
        if pending and pending[:2] == (session, tool_name):
            return [o for o in pending[2] if not self._unasked_local(tool_name, o)]
        return []

    def _local_open_refusal(self, pane, url: str) -> Optional[str]:
        """Why the pane must not open ``url`` unasked: a local site that is not this chat's dev server."""
        from gaia.browser._pane_bridge import origin_of

        origin = origin_of(url)
        if (
            origin
            and self._unasked_local("browser_open", origin)
            and origin not in pane.trusted_origins()
        ):
            return self._check_navigable(url)
        return None

    def _pane_site(
        self, pane, tool_name: str, tool_args: Optional[dict]
    ) -> Tuple[str, ...]:
        """The origins this pane call would use that need the user's OK, the one it acts on first.

        Every site needs it, localhost included, except where this chat's own
        dev servers answer: another program listening locally is not the
        user's app just because it is local.

        ``browser_open`` reads the site it is asked to open; ``browser_dialog``
        needs the box's site only to accept a confirm, prompt or "leave this
        page?"; every other tool reads whatever page the pane shows now, which
        the user may have changed, and a click or typing in a frame also acts
        on that frame's site. A lookup failure gives none: no approval is
        recorded, so main then refuses anything but this chat's dev servers.

        ``browser_snapshot`` also reads the page's frames. Once the page needs
        no asking, it asks for the first frame site not yet approved, one
        site per prompt like any other; frames from sites still not approved
        are left out of the read.
        """
        from gaia.browser._pane_bridge import is_loopback_origin, origin_of

        args = tool_args if isinstance(tool_args, dict) else {}
        memo = self._site_memo
        self._site_memo = None
        if memo is not None and memo[0] == self._call_key(tool_name, tool_args):
            return memo[1]
        frame_origins: List[str] = []
        self._eval_local = False
        if tool_name == "browser_open":
            origins = [origin_of(str(args.get("url") or ""))]
        elif tool_name == "browser_dialog":
            box = self._gate_dialog(pane, tool_args)
            accepts = _truthy(args.get("accept", True))
            needs_site = box is not None and accepts and box.get("type") != "alert"
            origins = [origin_of(str(box.get("url") or ""))] if needs_site else []
        else:
            try:
                page, frame_origins = pane.page_origins()
            except BrowserError as e:
                logger.warning("Could not read the pane's page origin: %s", e)
                return ()
            origins = [page]
            ref = as_ref(str(args.get("ref") or ""))
            if tool_name in _PANE_ELEMENT_TOOLS and ref:
                origins.insert(0, pane.frame_origin(ref))
        origins = [o for o in origins if o]
        if tool_name == "browser_eval":
            # Main refuses browser_eval off this computer, so the user is never asked.
            origins = [o for o in origins if is_loopback_origin(o)]
            self._eval_local = bool(origins)
        frames: List[str] = []
        if tool_name == "browser_snapshot":
            frames = [o for o in frame_origins if o and o not in origins]
        trusted: frozenset = frozenset()
        if any(is_loopback_origin(o) for o in origins + frames):
            try:
                trusted = pane.trusted_origins()
            except BrowserError as e:
                logger.warning("Could not read this chat's dev servers: %s", e)
        needed = tuple(dict.fromkeys(o for o in origins if o not in trusted))
        ungranted = tuple(o for o in needed if not self._site_granted(tool_name, o))
        if ungranted:
            # The prompt and the grant check read the first site: it must be one not yet approved.
            return ungranted + tuple(o for o in needed if o not in ungranted)
        ask = next(
            (
                o
                for o in frames
                if o not in trusted and not self._site_granted(tool_name, o)
            ),
            None,
        )
        return (ask, *needed) if ask else needed

    def _gate_dialog(self, pane, tool_args) -> Optional[dict]:
        """The box browser_dialog would answer, read once per call; unreadable reads as an unknown confirm."""
        key = self._call_key("browser_dialog", tool_args)
        memo = self._dialog_memo
        if memo is not None and memo[0] == key:
            return memo[1]
        try:
            box = pane.dialog()
        except BrowserError as e:
            logger.warning("Could not read the box on the pane's page: %s", e)
            box = _UNREAD_DIALOG
        self._dialog_memo = (key, box)
        return box

    def confirmation_args_for_call(self, tool_name: str, tool_args):
        """The prompt's arguments, plus the site a pane call would read (``SITE_ARG``).

        Display and grant scope only; the tool runs with its own arguments.
        Cooperative: other mixins add their own fields through ``super()``.
        """
        parent = getattr(super(), "confirmation_args_for_call", None)
        shown = parent(tool_name, tool_args) if callable(parent) else tool_args
        tool_name = pane_tool_name(tool_name)
        if tool_name == DEV_SERVER_TOOL:
            return self._dev_server_prompt(tool_args) or shown
        if tool_name not in _PANE_SITE_TOOLS or not isinstance(tool_args, dict):
            return shown
        try:
            pane = self._pane()
        except BrowserError:
            return shown  # the tool body raises this before reading anything
        if pane is None:
            origin = (
                self._saved_signin_to_ask(tool_args)
                if tool_name == "browser_open"
                else None
            )
            if origin:
                shown = {
                    **shown,
                    RISK_NOTE_ARG: (
                        f"This opens {origin} with the sign-in you saved for it, "
                        "so GAIA can read your account's pages there for the "
                        "rest of this chat."
                    ),
                }
            return shown
        # A box read, or an approval recorded, for an earlier call must never answer for this one.
        self._dialog_memo = None
        self._site_pending = None
        origins = self._pane_site(pane, tool_name, tool_args)
        self._site_memo = (self._call_key(tool_name, tool_args), origins)
        if origins:
            shown = {**shown, SITE_ARG: origins[0]}
        # Each note makes the prompt one-time: a site grant must never cover it.
        notes: List[str] = []
        others = [o for o in origins[1:] if not self._site_granted(tool_name, o)]
        if others:
            notes.append(
                "This also uses pages on "
                + ", ".join(others)
                + ", which you have not approved."
            )
        label = self._irreversible_label(tool_name, tool_args)
        if label == _UNKNOWN_REF_LABEL:
            notes.append(
                "This acts on an element that was not in GAIA's last read of the "
                "page, so GAIA can't tell what it does."
            )
        elif label and tool_name in ("browser_press", "browser_type"):
            key = "Enter" if tool_name == "browser_type" else tool_args.get("key")
            notes.append(
                f'Pressing {key} here may set off "{label}" on the page, which may '
                "not be undoable."
            )
        elif label and tool_name == "browser_upload":
            notes.append(f"This uploads local files ({label}) to the page.")
        elif label:
            what = (
                "presses OK on the page's box"
                if tool_name == "browser_dialog"
                else "clicks"
            )
            notes.append(f'This {what} "{label}", which may not be undoable.')
        if tool_name == "browser_upload":
            shown = {**shown, NEEDS_PERSON_ARG: True}
        if tool_name == "browser_eval" and self._eval_local:
            notes.append(
                "This runs a script in the page, which can do anything the page "
                "can. The whole script: "
                + _visible_script(str(tool_args.get("expression") or ""))
            )
        if notes:
            shown = {**shown, RISK_NOTE_ARG: " ".join(notes)}
        return shown

    def _call_key(self, tool_name: str, tool_args: Any) -> Tuple[Any, str, str]:
        """One call, by chat, tool and arguments: what a memo from the gate may answer for."""
        session = getattr(getattr(self, "config", None), "ui_session_id", None)
        try:
            args = json.dumps(tool_args, sort_keys=True, default=str)
        except (TypeError, ValueError):
            args = repr(tool_args)
        return session, tool_name, args

    def _restore_session_for(self, url: str) -> bool:
        """Reopen the browser with a saved session for ``url``, if one exists.

        Sites the open browser is signed in to stay signed in.

        Raises ``SessionStoreError`` when a session exists but cannot be read —
        a corrupt blob or an unreachable keyring used to be logged and swallowed,
        leaving the agent quietly signed out with the actionable message going
        nowhere. "No session stored" is the only quiet outcome.
        """
        from gaia.browser import session as session_store

        state = session_store.load(url)
        if not state:
            return False

        from gaia.browser.driver import PlaywrightDriver

        if self._browser_driver is not None and self._browser_driver.started:
            live = self._browser_driver.storage_state()
            state = session_store.merge_states(live, state, url)
        else:
            self._authenticated_origins().clear()

        if self._browser_driver is not None:
            try:
                self._browser_driver.close()
            except Exception as e:  # noqa: BLE001 — best-effort
                logger.debug("Closing browser before session restore: %s", e)

        self._browser_driver = PlaywrightDriver(
            headless=(
                True if self._browser_headless is None else self._browser_headless
            ),
            storage_state=state,
            allow_navigation=self._navigation_allowed,
        )
        self._browser_driver.start()
        origin = session_store.origin_of(url)
        self._authenticated_origins().add(origin)
        self._browser_signins_allowed |= {origin}
        self._browser_current_origin = origin
        logger.info("Restored saved browser session for %s", url)
        return True

    @classmethod
    def _navigation_allowed(cls, url: str) -> bool:
        """Predicate form of :meth:`_check_navigable`, for the driver's guard."""
        return cls._check_navigable(url) is None

    @staticmethod
    def _check_navigable(url: str) -> Optional[str]:
        """Reject a URL the browser must not visit. Returns an error, or None.

        Routes through ``WebClient.validate_url`` — the single authority for
        "is this address safe to reach" — so the live browser gets the same
        SSRF screening ``fetch_page`` already has: http/https only, no blocked
        ports, and no private, loopback, link-local or reserved address. That
        last one is what keeps a page from steering the agent at a cloud
        metadata endpoint.

        Set ``GAIA_BROWSER_ALLOW_PRIVATE=1`` to permit loopback and private
        LAN addresses when the point is to drive a local dev server. Every
        other check stays on: the scheme, blocked ports, and link-local
        (cloud metadata), multicast and reserved addresses.

        This screens the URL the agent asks for; the driver additionally
        routes every top-level navigation through :meth:`_navigation_allowed`,
        so a redirect or a clicked link is screened too.
        """
        if not url.startswith(("http://", "https://")):
            return (
                f"Error: invalid URL {url!r}. It must start with http:// "
                "or https://."
            )
        from gaia.web.client import WebClient

        allow_private = browser_allows_private()
        try:
            WebClient().validate_url(url, allow_private=allow_private)
        except ValueError as e:
            if allow_private:
                return (
                    f"Error: refusing to open {url} — {e}\n"
                    "  GAIA_BROWSER_ALLOW_PRIVATE opens loopback and private LAN "
                    "addresses only; link-local, multicast and reserved "
                    "addresses and blocked ports stay refused."
                )
            return (
                f"Error: refusing to open {url} — {e}\n"
                "  This address is not on the public internet. Set "
                "GAIA_BROWSER_ALLOW_PRIVATE=1 to allow local addresses."
            )
        return None

    def _saved_signin_to_ask(self, tool_args: Optional[dict]) -> Optional[str]:
        """The site whose saved sign-in this ``browser_open`` would first put to use, or None.

        Asked once per site per chat, even if the browser is replaced later
        (``_browser_signins_allowed``). Not asked when the user's own message
        this turn names the address. A store that cannot be read asks.
        """
        from gaia.agents.base.agent import user_requested_call
        from gaia.browser import session as session_store
        from gaia.browser.errors import SessionStoreError

        url = (tool_args or {}).get("url") if isinstance(tool_args, dict) else None
        if not isinstance(url, str) or not url.strip():
            return None
        try:
            origin = session_store.origin_of(url.strip())
        except SessionStoreError:
            return None  # not a site, so there is no sign-in for it
        if origin in self._authenticated_origins() | self._browser_signins_allowed:
            return None
        try:
            saved = session_store.has_saved(url.strip())
        except OSError as e:
            logger.warning(
                "Could not check for a saved sign-in for %s (%s); asking first.",
                origin,
                e,
            )
            saved = True
        if not saved:
            return None
        request = getattr(self, "_original_user_input", None) or getattr(
            self, "_current_query", ""
        )
        if user_requested_call("browser_open", tool_args, str(request or "")):
            logger.info("Using the saved sign-in for %s: the user named it", origin)
            return None
        return origin

    def browser_origin_is_authenticated(self, url: str) -> bool:
        """True when this run holds a signed-in session for ``url``'s origin.

        Tells ``browser_open`` whether to restore a saved sign-in first. The
        confirmation gate is ``browser_call_needs_confirmation``, not this.
        """
        from gaia.browser import session as session_store
        from gaia.browser.errors import SessionStoreError

        try:
            origin = session_store.origin_of(url)
        except SessionStoreError:
            return False  # not a site, so there is no session for it
        return origin in self._authenticated_origins()

    def _note_elements(self, snap: dict) -> None:
        """Remember ref -> label so the gate can see what it is about to click.

        The confirmation decision happens before the tool body runs and only
        has the ref, so the label has to be carried over from the snapshot
        that produced it.
        """
        self._browser_last_elements = {
            e.get("ref"): " / ".join(
                dict.fromkeys(str(e[k]) for k in ("name", "shown", "value") if e.get(k))
            )
            for e in (snap or {}).get("elements") or []
            if e.get("ref")
        }

    def _note_location(self, snap: dict) -> None:
        """Record the origin the browser actually ended up on.

        Called after every navigating action, not just ``browser_open``: a
        click can leave the site entirely, and a gate reading a stale origin
        would wave through actions on a signed-in site the agent arrived at by
        following a link.

        A page can also land somewhere that has no origin worth tracking
        (``about:blank``, a data URL). That is not a failure of the
        navigation, so it clears the origin rather than raising — which is
        also the safe direction, since an unknown origin is never treated as
        authenticated.
        """
        from gaia.browser import session as session_store
        from gaia.browser.errors import SessionStoreError

        url = (snap or {}).get("url") or ""
        self._browser_current_url = url
        try:
            self._browser_current_origin = session_store.origin_of(url)
        except SessionStoreError:
            self._browser_current_origin = None

    def open_page_hint(self, url: str) -> str:
        """What to do instead when ``fetch_page`` refuses the site the browser has open, or ""."""
        # Origins leave out the port, and two local servers can share a host.
        asked, current = urlparse(url), urlparse(self._browser_current_url)
        if (
            self._browser_driver is None
            or not current.netloc
            or (asked.scheme, asked.netloc.lower())
            != (current.scheme, current.netloc.lower())
        ):
            return ""
        return (
            " That site is already open in the browser: read the page with "
            "browser_snapshot, and act on it with browser_click or browser_type."
        )

    def _element_label(self, ref: str) -> str:
        """Accessible name of ``ref`` from the last snapshot, or ""."""
        return (getattr(self, "_browser_last_elements", None) or {}).get(ref, "")

    def _irreversible_label(self, tool_name: str, tool_args: Optional[dict]) -> str:
        """What a click or a box's OK would press, when its words name an irreversible action."""
        if tool_name == "browser_upload":
            args = tool_args if isinstance(tool_args, dict) else {}
            raw_paths = args.get("paths")
            if not isinstance(raw_paths, (list, tuple)):
                return "Upload files"
            names = [
                Path(p).name for p in raw_paths[:3] if isinstance(p, str) and p.strip()
            ]
            suffix = f" (+{len(raw_paths) - 3} more)" if len(raw_paths) > 3 else ""
            return f"Upload {', '.join(names)}{suffix}" if names else "Upload files"
        if tool_name == "browser_dialog":
            args = tool_args if isinstance(tool_args, dict) else {}
            if not _truthy(args.get("accept", True)):
                return ""
            pane = self._pane()
            box = self._gate_dialog(pane, tool_args) if pane is not None else None
            if box is None or box.get("type") == "alert":
                return ""
            message = str(box.get("message") or "")
            return (
                message
                if box is _UNREAD_DIALOG or self._looks_irreversible(message)
                else ""
            )
        args = tool_args if isinstance(tool_args, dict) else {}
        if not _activates(tool_name, args):
            return ""
        ref = as_ref(str(args.get("ref") or ""))
        if ref:
            if is_pick_ref(ref):
                label = self._pick_label(ref)
                if label is None:
                    return "an element the user picked (its label could not be read)"
            elif ref not in (getattr(self, "_browser_last_elements", None) or {}):
                return _UNKNOWN_REF_LABEL
            else:
                # The page may have changed since the last read: check what it says now too.
                live = self._live_label(ref)
                if live is None:
                    return "an element whose label could not be read just now"
                label = " / ".join(
                    dict.fromkeys(x for x in (self._element_label(ref), live) if x)
                )
            if self._looks_irreversible(label):
                return label
        if tool_name == "browser_click":
            return ""
        # Enter or Space can submit a form or press whatever has focus, so any
        # irreversible control on the page counts.
        return next(
            (
                name
                for name in (
                    getattr(self, "_browser_last_elements", None) or {}
                ).values()
                if self._looks_irreversible(name)
            ),
            "",
        )

    def _live_label(self, ref: str) -> Optional[str]:
        """The label ``ref`` shows in the pane now; "" with no pane, None when it can't be read."""
        try:
            pane = self._pane()
        except BrowserError:
            return None
        live = getattr(pane, "live_label", None)
        if pane is None or not callable(live):
            return ""
        try:
            return live(ref)
        except BrowserError as e:
            logger.warning("Could not re-read the label of %s: %s", ref, e)
            return None

    def _label_changed(self, driver, ref: str) -> bool:
        """Whether a batch step that presses a control must stop: its live label names an irreversible action, or can't be read.

        Earlier steps may have changed the page since the gate read the label.
        A key with no element goes to whatever has focus, which can't be read,
        so it stops too.
        """
        live = getattr(driver, "live_label", None)
        if not callable(live) or is_pick_ref(ref):
            return False
        if not ref:
            return True
        try:
            label = live(ref)
        except BrowserError as e:
            logger.warning("Could not re-read the label of %s: %s", ref, e)
            return True
        return label is None or self._looks_irreversible(label)

    def _pick_label(self, ref: str) -> Optional[str]:
        """The live label of an element the user picked, or None when the pane can't say."""
        try:
            pane = self._pane()
            return pane.pick_label(ref) if pane is not None else ""
        except BrowserError as e:
            # Fails closed: the caller treats an unreadable label as irreversible.
            logger.warning("Could not read the label of picked element %s: %s", ref, e)
            return None

    @staticmethod
    def _looks_irreversible(label: str) -> bool:
        """Whether a control's own label names an action that cannot be undone.

        Read as it reads on screen: look-alike letters, soft hyphens and
        invisible characters can't hide a word from the check.
        """
        if not label:
            return False
        from gaia.browser.untrusted import fold_text

        words = re.sub(r"[^a-z0-9]+", " ", fold_text(label).lower()).strip()
        text = f" {words} "
        if any(f" {p} " in text for p in _IRREVERSIBLE_PHRASES):
            return True
        return _PAY_AMOUNT_RE.search(text) is not None

    def browser_call_needs_confirmation(
        self, tool_name: str, tool_args: Optional[dict] = None
    ) -> bool:
        """Whether this browser call must be confirmed by the user.

        Reading the open web is ungated — it is what ``fetch_page`` already
        does. What earns a prompt is acting *inside someone's signed-in
        session*, where a page carrying a prompt injection could otherwise talk
        the model into something consequential. Signing in is always confirmed:
        it opens a window and persists a session. So is the first
        ``browser_open`` that would put a saved sign-in to use in this chat.

        "Signed in" is answered by the **browser context**, not by the URL the
        user signed in at. Cookies are context-wide, so a login at
        ``accounts.google.com`` authenticates ``mail.google.com`` too; matching
        against the login origin missed every identity-provider split, which is
        most real sign-ins.

        Fails **closed**: if the browser cannot be asked, the call is treated as
        authenticated and prompts. A gate that opens when it is confused is not
        a gate.

        Named as a hook rather than an override because ``Agent`` precedes the
        tool mixins in the MRO — see ``Agent.CONFIRMATION_HOOKS``.
        """
        tool_name = pane_tool_name(tool_name)
        if tool_name == DEV_SERVER_TOOL:
            pending = self._dev_pending
            # Starting a server asks, unless that exact one already runs.
            return (
                pending is not None
                and pending[0] == self._call_key(DEV_SERVER_TOOL, tool_args)
                and not pending[2]
            )
        try:
            pane = self._pane()
        except BrowserError as e:
            # Not a gate opening: the tool body raises this same error before
            # it reads or does anything, and main serves no page off loopback
            # to a call nobody approved.
            logger.warning("Browser pane unreachable while gating %s: %s", tool_name, e)
            return False
        if pane is not None:
            return self._pane_needs_confirmation(pane, tool_name, tool_args)

        if tool_name == "browser_login":
            return True
        if tool_name not in _ACTING:
            return False
        if tool_name == "browser_open" and self._saved_signin_to_ask(tool_args):
            return True

        # Irreversible by its own label — gate regardless of sign-in state.
        # A transfer or a deletion is no more undoable on a site you happen not
        # to be signed into, and the live suite clicked "Send transfer now"
        # unprompted precisely because no session existed.
        ref = as_ref(str((tool_args or {}).get("ref") or ""))
        if ref and self._looks_irreversible(self._element_label(ref)):
            return True

        origin = getattr(self, "_browser_current_origin", None)
        if not origin:
            return False
        if origin in self._authenticated_origins():
            return True

        # Cookie presence alone does NOT mean signed in — almost every site
        # sets one, and treating that as a session gated ordinary browsing: a
        # live run was stopped for confirmation on a public weather page.
        # So the context is only consulted once a sign-in has actually
        # happened this run, which is what makes sibling origins of that login
        # (mail.google.com after accounts.google.com) gate without dragging in
        # every unrelated site.
        if not self._authenticated_origins():
            return False

        driver = self._browser_driver
        if driver is None or not driver.started:
            return False
        try:
            return driver.origin_has_cookies(origin)
        except Exception as e:  # noqa: BLE001 — see "fails closed" above
            logger.warning(
                "Could not check sign-in state for %s (%s); requiring confirmation.",
                origin,
                e,
            )
            return True

    def _pane_needs_confirmation(
        self, pane, tool_name: str, tool_args: Optional[dict]
    ) -> bool:
        """The site gate, plus the irreversible-click check headless has.

        A pane call asks before it reads or acts on a page that is not one of
        this chat's dev servers, localhost included;
        "Always" is a ``_site_scope`` grant on that origin, answered by the
        console before any prompt. A click on a control labelled with an
        irreversible action ("Delete", "Place order", "Create account") asks
        every time, on loopback too. Sign-in is not asked about: the pane
        refuses it.
        """
        if tool_name not in _PANE_SITE_TOOLS:
            return False
        origins = self._pane_site(pane, tool_name, tool_args)
        self._site_pending = (self._call_key(tool_name, None)[0], tool_name, origins)
        risky = bool(self._irreversible_label(tool_name, tool_args))
        self._dialog_memo = None
        # A script can reach anything the page can, so it asks every time, on dev servers too.
        # One too long to show in full is refused by the tool, unasked.
        script = str((tool_args or {}).get("expression") or "")
        eval_asks = (
            tool_name == "browser_eval"
            and self._eval_local
            and len(script) <= MAX_EVAL_SCRIPT_CHARS
        )
        return bool(origins) or risky or eval_asks

    def _step_would_ask(self, tool_name: str, tool_args: dict) -> bool:
        """Whether running this call on its own would put a prompt in front of the user.

        Runs the same gate the agent runs before any tool, so a batch step
        that would ask is never run unasked. A call an earlier "always"
        already covers, or a run that approves everything, does not ask.
        """
        shows = getattr(self, "confirmation_args_for_call", None)
        shown = shows(tool_name, tool_args) if callable(shows) else tool_args
        gate = getattr(self, "_tool_requires_confirmation", None)
        if callable(gate):
            needs = gate(tool_name, tool_args)
        else:
            needs = self.browser_call_needs_confirmation(tool_name, tool_args)
        if not needs:
            return False
        console = getattr(self, "console", None)
        if console is None:
            return True
        return not (
            console.auto_approve_confirmations_enabled()
            or console.call_is_granted(tool_name, shown)
        )

    # ------------------------------------------------------------- dev servers

    def _dev_allowed(self, folder: Path) -> bool:
        """Whether ``folder`` is inside the folders this chat may use. No sandbox, no folder."""
        from gaia.agents.tools.search_scope import path_validator_of

        validator = path_validator_of(self)
        return validator is not None and validator.is_path_allowed(
            str(folder), prompt_user=False
        )

    def _dev_project(self, project: str) -> Path:
        """The folder a dev_server call serves: the one named, or the one with a launch.json."""
        from gaia.agents.tools.path_access import read_access_error
        from gaia.agents.tools.search_scope import search_roots
        from gaia.browser.dev_servers import (
            LAUNCH_FILE,
            LaunchConfigError,
            find_projects,
        )

        if project:
            folder = Path(project).expanduser()
            # Asks the user for a folder outside the chat, as read_file does.
            refused = read_access_error(self, folder)
            if refused is not None:
                raise LaunchConfigError(refused["error"])
            return folder
        roots = search_roots(self)
        found = find_projects(roots)
        if len(found) == 1:
            return found[0]
        if found:
            raise LaunchConfigError(
                f"More than one project has a {LAUNCH_FILE}: "
                + ", ".join(str(f) for f in found)
                + ". Pass project= with the one you mean."
            )
        raise LaunchConfigError(
            f"No {LAUNCH_FILE} in the folders this chat uses ("
            + ", ".join(str(r) for r in roots)
            + "). Pass project= with the folder to serve."
        )

    def _dev_spec(self, name: str, project: str, static_port):
        from gaia.browser.dev_servers import resolve_spec

        return resolve_spec(
            self._dev_project(project),
            name,
            allowed=self._dev_allowed,
            static_port=static_port,
        )

    def _dev_server_prompt(self, tool_args) -> Optional[Dict[str, Any]]:
        """What the prompt shows for ``dev_server(action="start")``: the exact command, folder and port.

        Display and grant only. The tool body resolves the spec again and runs
        it only when its digest is the one shown here, so an edit between the
        prompt and the run is refused rather than run unseen. A static server's
        port is picked here once and carried to the body.
        """
        from gaia.browser.dev_servers import LaunchConfigError, static_port

        self._dev_pending = None
        args = tool_args if isinstance(tool_args, dict) else {}
        if args.get("action") != "start":
            return None
        try:
            pane = self._pane()
            if pane is None:
                return None
            servers = pane.dev_servers()
            spec = self._dev_spec(
                str(args.get("name") or ""),
                str(args.get("project") or ""),
                lambda key: static_port(key, servers),
            )
            running = any(_same_server(s, spec) for s in servers)
        except (LaunchConfigError, BrowserError) as e:
            # The tool body raises the same error before it runs anything.
            logger.info("dev_server start not prompted: %s", e)
            return None
        self._dev_pending = (self._call_key(DEV_SERVER_TOOL, tool_args), spec, running)
        return spec.prompt_args()

    def browser_end_turn(self) -> None:
        """Dismiss the boxes this turn's own pane steps opened and never answered.

        A page waiting on a box is frozen, for the user too, so the agent never
        leaves one behind. A box the page opened by itself, or one in a tab the
        user holds, is left for the user.
        """
        from gaia.browser.pane_driver import PaneDriver

        # An approval or a page read for this turn's calls never carries into the next turn.
        self._site_pending = None
        self._site_memo = None
        self._dialog_memo = None
        self._dev_pending = None
        driver = self._browser_driver
        if not isinstance(driver, PaneDriver):
            return
        dismissed = driver.release_dialogs()
        if dismissed:
            logger.info(
                "Dismissed %d box(es) left open on browser pane pages", dismissed
            )

    def cleanup_browser_use(self) -> None:
        """Close the browser. Safe to call when none was ever opened."""
        driver = self._browser_driver
        self._browser_driver = None
        if driver is None:
            return
        try:
            driver.close()
        except Exception as e:  # noqa: BLE001 — shutdown is best-effort
            logger.debug("Browser cleanup: %s", e)

    # ------------------------------------------------------------- registration

    def _let_read(self, path: str) -> None:
        """Let this chat read a file the agent itself just wrote, and nothing beside it."""
        from gaia.agents.tools.search_scope import path_validator_of

        validator = path_validator_of(self)
        if validator is not None:
            validator.add_read_only_path(path)

    def _pane_at_startup(self) -> Tuple[bool, bool]:
        """``(advertised, attached)`` for this chat when the agent is built.

        Advertised: GAIA desktop is running and offers a pane. Attached: this
        chat is the one open in its window, so the pane serves it.
        """
        from gaia.browser._pane_bridge import discover

        if not getattr(getattr(self, "config", None), "ui_session_id", None):
            return False, False
        try:
            if discover() is None:
                return False, False
            return True, self._pane() is not None
        except BrowserError as e:
            logger.warning(
                "GAIA desktop offers a browser pane but it did not answer (%s); the "
                "browser tools will report it when used.",
                e,
            )
            return True, False

    def register_browser_use_tools(self) -> None:
        """Register the live-browser tools.

        They register when Playwright is installed, or when this chat is open
        in GAIA desktop, whose browser pane needs no Playwright. With neither,
        nothing registers and the log names both remedies. Tools only the pane
        can serve come with the bundled browser-pane skill; this keeps their
        bodies, for a chat open in the pane only.
        """
        from gaia.agents.base.tools import tool
        from gaia.browser import driver as browser_driver

        mixin = self
        installed = browser_driver.installed()
        advertised, attached = self._pane_at_startup()

        if not installed and not advertised:
            # Registering tools whose backend can never work would spend prompt
            # tokens on an unusable capability and give the model something to
            # fail with. Say why, once, and register nothing.
            from gaia.browser.errors import browser_install_hint

            logger.info(
                "Browser-use tools not registered: this chat is not open in GAIA "
                "desktop's browser pane, and Playwright is not installed. Open the "
                "chat in GAIA desktop, or %s",
                browser_install_hint(),
            )
            return

        # Without Playwright these exist only because of this chat's pane, so
        # they must not leak into the shared registry another agent snapshots.
        here = getattr(self, "_tool_overrides", None)
        shared = None if installed else here

        from gaia.browser import session as session_store
        from gaia.browser.driver import DEFAULT_LOGIN_TIMEOUT_S
        from gaia.browser.snapshot import render

        def _fail(e: Exception) -> str:
            mixin.browser_call_failed = True
            # A step the page got comes back as a result, so these mean it got nothing.
            mixin.browser_call_refused = isinstance(
                e, (_Refused, BrowserError)
            ) and not isinstance(e, PaneNoReply)
            # BrowserError messages are already written for the model: what
            # failed, what to do, where to look. Anything else gets a prefix so
            # the model can tell a browser failure from a tool-arg mistake.
            if isinstance(e, _Refused):
                return str(e)
            msg = str(e) if isinstance(e, BrowserError) else f"Browser error: {e}"
            where = getattr(mixin._browser_driver, "where", None)
            return f"{where}\n{msg}" if where else msg

        def _answer(name: str, run, *args, **kwargs):
            try:
                return run(*args, **kwargs)
            except Exception as e:  # noqa: BLE001 — returned to the model
                logger.error("%s%s failed: %s", name, args, e)
                return _fail(e)

        def _seen(snap: dict) -> None:
            mixin._note_location(snap)
            mixin._note_elements(snap)

        def _open(url: str = "") -> str:
            if not url.strip():
                pane = mixin._pane()
                if pane is None:
                    raise _Refused(
                        "Error: url is required when no GAIA desktop browser pane is attached."
                    )
                pane.show_pane()
                return f"{pane.where}\nGAIA Browser pane is open beside this chat."
            if url.lower().startswith("file:"):
                from gaia.browser.dev_servers import (
                    dev_server_offered,
                    file_url_refusal,
                )

                raise _Refused(file_url_refusal(url, dev_server_offered(mixin)))
            pane = mixin._pane()
            if pane is None:
                bad = mixin._check_navigable(url)
                if bad:
                    raise _Refused(bad)
                # Restore whenever this origin has a stored session and this
                # run has not already loaded it — NOT only on the first
                # browser call. The common trajectory is "read something,
                # then go to the site that needs the account"; gating on a
                # cold driver meant the saved sign-in was skipped exactly
                # then, and the agent landed on a login screen.
                driver = mixin._browser_driver
                if driver is not None and not driver.started:
                    # The window was closed, and its sign-ins went with it.
                    mixin._authenticated_origins().clear()
                if not mixin.browser_origin_is_authenticated(url):
                    mixin._restore_session_for(url)
            elif not url.startswith(("http://", "https://")):
                raise _Refused(
                    f"Error: invalid URL {url!r}. It must start with http:// "
                    "or https://."
                )
            else:
                refusal = mixin._local_open_refusal(pane, url)
                if refusal:
                    raise _Refused(refusal)
            with mixin._reading("browser_open") as driver:
                snap = driver.goto(url)
            _seen(snap)
            return f"{driver.where}\n{render(snap)}"

        @tool(atomic=True, registry=shared)
        def browser_open(url: str = "") -> str:
            """Open GAIA's browser pane, or load a URL and list its interactive elements.

            Omit url to launch and reveal GAIA desktop's side browser pane without
            navigating anywhere yet. Pass an http:// or https:// URL to load it;
            prefer fetch_page for plain articles and docs — far faster, no browser.
            Reuses a saved sign-in for the site when one exists.

            Returns the title, URL, numbered element refs (e1, e2 — pass to
            browser_click and browser_type), and the readable page text.

            If the opened page shows a cookie consent box, click the choice
            that declines optional cookies (such as Reject, Decline, or
            Necessary only, or the same meaning in the page's language)
            before any other work on the page. Never click Accept all or an
            equivalent to get past the box unless the user has agreed to
            accept cookies for this site; if accepting optional cookies is
            the only way in, stop and ask the user. If you can still read
            and use the page behind the box, leave it and carry on. This
            applies when you (the agent) opened the page or are acting on
            it for the task, not when the user is browsing by hand.

            Args:
                url: Optional http:// or https:// URL to open. Omit to open the browser pane.
            """
            return _answer("browser_open", _open, url)

        def _snapshot() -> str:
            with mixin._reading("browser_snapshot") as driver:
                snap = driver.snapshot()
            _seen(snap)
            return f"{driver.where}\n{render(snap)}"

        @tool(atomic=True, registry=shared)
        def browser_snapshot() -> str:
            """Read the page open in the browser: its title, URL, text and interactive elements.

            In GAIA desktop this is the page in the browser pane beside the
            chat. Call it again after anything that changes the page, or when
            a ref from an earlier snapshot no longer works. Refs are only valid
            until the next snapshot.

            If a cookie consent box is showing and you are acting on this
            page for the task, first click the choice that declines optional
            cookies, by meaning in the page's language (such as Reject,
            Decline, or Necessary only), before other work on the page.
            Never click Accept all or an equivalent to get past the box
            unless the user has agreed to accept cookies for this site; if
            accepting optional cookies is the only way in and the box
            blocks the page, stop and ask the user. If you can still read
            and use the page, leave it and carry on. Leave the box alone
            when the user is browsing by hand.
            """
            return _answer("browser_snapshot", _snapshot)

        def _click(ref: str) -> str:
            ref = as_ref(ref)
            with mixin._reading("browser_click") as driver:
                try:
                    snap = driver.click(ref)
                except StepOutcome as e:
                    return f"{driver.where}\n" + _step_line(f"Clicked {ref}.", e)
            _seen(snap)
            return _step_page(driver.where, f"Clicked {ref}.", snap)

        @tool(atomic=True, registry=shared)
        def browser_click(ref: str) -> str:
            """Click an element on the current page.

            Args:
                ref: Element ref from browser_snapshot (e.g. 'e7'), or 'p1'
                     for an element the user picked. Not a CSS selector
            """
            return _answer("browser_click", _click, ref)

        def _type(ref: str, text: str, press_enter: bool = False) -> str:
            ref = as_ref(ref)
            with mixin._reading("browser_type") as driver:
                try:
                    snap = driver.type_text(ref, text, press_enter=press_enter)
                except StepOutcome as e:
                    return f"{driver.where}\n" + _step_line(f"Typed into {ref}.", e)
            _seen(snap)
            suffix = " and pressed Enter" if press_enter else ""
            return _step_page(driver.where, f"Typed into {ref}{suffix}.", snap)

        @tool(atomic=True, registry=shared)
        def browser_type(ref: str, text: str, press_enter: bool = False) -> str:
            """Type text into a field, or choose an option in a dropdown.

            Never type a password with this tool — use browser_login, which
            hands the keyboard to the user so the password is never seen.

            Args:
                ref: Element ref from browser_snapshot (e.g. 'e3')
                text: Text to enter, or the option label to select
                press_enter: Press Enter afterwards — use to submit a search box
            """
            return _answer("browser_type", _type, ref, text, press_enter)

        def _upload(ref: str, paths: List[str]) -> str:
            from gaia.agents.tools.search_scope import path_validator_of
            from gaia.security import read_block

            if not isinstance(paths, (list, tuple)) or not paths or len(paths) > 10:
                raise BrowserError("paths must contain 1 to 10 local file paths.")
            validator = path_validator_of(mixin)
            resolved: List[str] = []
            for raw in paths:
                if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
                    raise BrowserError(
                        "Each upload path must be a non-empty file path."
                    )
                p = Path(raw.strip()).expanduser()
                off_this_pc = is_off_this_pc(p)
                if not off_this_pc:
                    p = p.resolve()
                if not off_this_pc and not p.is_file():
                    raise BrowserError(
                        f"Upload file does not exist or is not a regular file: {raw}"
                    )
                blocked, cred_reason = read_block(str(p))
                if blocked:
                    raise BrowserError(f"Upload blocked for {raw}: {cred_reason}")
                if validator is None or not hasattr(validator, "validate_read"):
                    raise BrowserError(
                        "Upload refused: this agent has no workspace path validator configured."
                    )
                allowed, reason = validator.validate_read(str(p))
                if not allowed:
                    raise BrowserError(
                        f"Upload blocked by workspace policy for {raw}: {reason}"
                    )
                resolved.append(str(p))
            with mixin._reading("browser_upload") as driver:
                if not hasattr(driver, "upload"):
                    raise BrowserError(
                        "File upload is supported in the GAIA desktop browser pane."
                    )
                try:
                    snap = driver.upload(ref, resolved)
                except StepOutcome as e:
                    return f"{driver.where}\n" + _step_line(
                        f"Uploaded {len(resolved)} file(s) via {ref}.", e
                    )
            _seen(snap)
            names = ", ".join(Path(p).name for p in resolved)
            return _step_page(driver.where, f"Uploaded {names} via {ref}.", snap)

        @tool(atomic=True, registry=shared)
        def browser_upload(ref: str, paths: List[str]) -> str:
            """Upload 1 to 10 local files using an upload button or file input ref.

            Handles both direct file inputs and styled upload buttons/dropzones.

            Args:
                ref: Element ref from browser_snapshot of the upload button or file input
                paths: List of 1 to 10 local file paths to upload
            """
            return _answer("browser_upload", _upload, ref, paths)

        @tool(atomic=True, timeout=DEFAULT_LOGIN_TIMEOUT_S + 60, registry=shared)
        def browser_login(url: str) -> str:
            """Ask the user to sign in to a site, then save the session.

            Opens a visible window at the sign-in page and waits for the user
            to authenticate. GAIA never sees or types the password or any MFA
            step. The session is then saved encrypted, so later runs skip it.

            Use when a page says the user is signed out, or when browser_open
            returns a login screen instead of the content asked for.

            Args:
                url: The site's sign-in URL
            """
            try:
                pane = mixin._pane()
                if pane is not None:
                    return f"{pane.where}\n{PaneSignInByHand()}"
                bad = mixin._check_navigable(url)
                if bad:
                    return bad
                # A headed window is the whole mechanism — the user cannot sign
                # in to something they cannot see.
                if mixin._browser_driver is not None:
                    mixin.cleanup_browser_use()
                driver = mixin._ensure_driver(headless=False)
                snap = driver.wait_for_login(url)
                state = driver.storage_state()
                origin = session_store.save(url, state)
                mixin._authenticated_origins().add(origin)
                mixin._browser_signins_allowed |= {origin}
                mixin._browser_current_origin = origin
            except Exception as e:  # noqa: BLE001 — returned to the model
                logger.error("browser_login(%s) failed: %s", url, e)
                return _fail(e)
            return (
                f"{driver.where}\nSigned in to {origin} and saved the session. "
                "Later runs will reuse it without asking.\n\n" + render(snap)
            )

        def _back() -> str:
            with mixin._reading("browser_back") as driver:
                try:
                    snap = driver.back()
                except StepOutcome as e:
                    return f"{driver.where}\n" + _step_line("Went back.", e)
            _seen(snap)
            return _step_page(driver.where, "Went back.", snap)

        @tool(atomic=True, registry=shared)
        def browser_back() -> str:
            """Go back to the previous page, or close a tab and return to its opener.

            Use when a path turned out to be a dead end, or after reading a
            page that opened in a new tab and you need the one you came from.

            Returns the interactive elements of the page you land on.
            """
            return _answer("browser_back", _back)

        @tool(atomic=True, registry=shared)
        def browser_find(text: str) -> str:
            """Search the current page for text and return what surrounds it.

            A snapshot shows only the first part of a long page, so use this
            when what you need is not in it — a row far down a long list, a
            figure in a wall of text. Searches the whole page, not just the
            part the snapshot showed.

            Args:
                text: The text to look for (case-insensitive)
            """
            if not (text or "").strip():
                return "Error: give some text to search for."
            try:
                with mixin._reading("browser_find") as driver:
                    res = driver.find(text)
            except Exception as e:  # noqa: BLE001 — returned to the model
                logger.error("browser_find(%s) failed: %s", text, e)
                return _fail(e)
            hits = res.get("matches") or []
            if not hits:
                return (
                    f"{driver.where}\n"
                    f'"{text}" does not appear on this page '
                    f'({res.get("page_chars", 0):,} characters searched).'
                )
            body = "\n".join(f"  … {h} …" for h in hits)
            return "\n".join(
                [
                    driver.where,
                    f'Found "{text}" {len(hits)} time(s):',
                    fence("web page", "The text around each match.", body),
                ]
            )

        @tool(atomic=True, registry=shared)
        def browser_sessions() -> str:
            """List the sites GAIA has a saved sign-in for.

            Shows only which sites and when they were saved — never cookies or
            any credential.
            """
            try:
                rows = session_store.listing()
            except Exception as e:  # noqa: BLE001 — returned to the model
                return _fail(e)
            if not rows:
                return (
                    "No saved browser sign-ins. Use browser_login(url) to sign "
                    "in to a site."
                )
            lines = [f"Saved browser sign-ins ({len(rows)}):"]
            for r in rows:
                lines.append(
                    f"  {r.get('origin', '?')} — saved {r.get('saved_at', '?')}, "
                    f"{r.get('cookies', 0)} cookies"
                )
            return "\n".join(lines)

        # The pane-only tools ship in the browser-pane skill, so they cost no
        # prompt until it loads; the skill's tools call these bodies.
        self._browser_pane_attached = attached
        if attached:
            self._pane_tool_bodies = {
                **self._pane_tools(_fail, _answer, _seen),
                **self._dev_server_tools(_fail, _seen),
            }

    def run_pane_tool(self, tool_name: str, /, **kwargs: Any) -> Any:
        """Run one browser-pane skill tool's body; the skill checked the pane first."""
        body = (self._pane_tool_bodies or {}).get(tool_name)
        return PANE_SKILL_UNAVAILABLE if body is None else body(**kwargs)

    def pane_tool_refusal(self, name: str, args: Dict[str, Any]) -> Optional[str]:
        """Why a browser-pane skill call can't run, before anyone is asked, or None."""
        if not self._pane_tool_bodies or name not in self._pane_tool_bodies:
            return PANE_SKILL_UNAVAILABLE
        if name != "browser_eval":
            return None
        refused = _script_error(str(args.get("expression") or ""))
        if refused:
            return refused
        from gaia.browser._pane_bridge import is_loopback_origin

        try:
            pane = self._pane()
            page = pane.page_origins()[0] if pane is not None else ""
        except BrowserError as e:
            return str(e)
        if not is_loopback_origin(page):
            return (
                "Error: not run. browser_eval runs only on the user's own app on "
                f"this computer (localhost), and this page is on {page or 'no site'}. "
                "Read it with browser_snapshot instead."
            )
        return None

    def pane_call_needs_person(self, name: str, args: Dict[str, Any]) -> bool:
        """Whether a person must approve this call even when tools are pre-approved.

        A script in the page and a new dev server run code on this computer, so
        Full access does not answer them. Reusing a running server asks nobody.
        """
        name = pane_tool_name(name)
        if name in ("browser_eval", "browser_upload"):
            return True
        if name != DEV_SERVER_TOOL or not isinstance(args, dict):
            return False
        if args.get("action") != "start":
            return False
        self._dev_server_prompt(args)
        pending = self._dev_pending
        # None: the tool body reports why the start can't run.
        return pending is not None and not pending[2]

    def _pane_tools(self, fail, answer, seen) -> Dict[str, Callable[..., Any]]:
        """The bodies of the tools only the browser pane can serve."""
        from gaia.browser.pane_driver import VIEWPORT_PRESETS
        from gaia.browser.snapshot import render

        mixin = self

        def _picture(ref: str = "") -> Dict[str, Any]:
            ref = as_ref(ref)
            with mixin._reading("browser_screenshot") as driver:
                shot = driver.screenshot(ref or None)
            path = _save_screenshot(shot.png)
            mixin._let_read(path)
            what = f"element {ref}" if ref else "the visible page"
            return {
                "browser": driver.where,
                "status": "success",
                "message": f"Took a picture of {what} at {site_words(shot.url)}.",
                "image_path": path,
                "width": shot.width,
                "height": shot.height,
                "next_step": "To see what it shows, call analyze_image with this image_path.",
            }

        def browser_screenshot(ref: str = "") -> dict:
            try:
                return _picture(ref)
            except Exception as e:  # noqa: BLE001 — returned to the model
                logger.error("browser_screenshot(%s) failed: %s", ref, e)
                return {"status": "error", "error": fail(e)}

        def browser_logs(
            kind: str = "console",
            errors_only: bool = False,
            contains: str = "",
            new_only: bool = False,
        ) -> str:
            if kind not in ("console", "network"):
                return "Error: kind must be 'console' or 'network'."
            try:
                with mixin._reading("browser_logs") as driver:
                    res = driver.logs(
                        kind,
                        errors_only=errors_only,
                        pattern=contains,
                        new_only=new_only,
                    )
            except Exception as e:  # noqa: BLE001 — returned to the model
                logger.error("browser_logs(%s) failed: %s", kind, e)
                return fail(e)
            return f"{driver.where}\n" + _render_logs(kind, res, errors_only, contains)

        def _press(key: str, ref: str = "") -> str:
            ref = as_ref(ref)
            on = f" on {ref}" if ref else ""
            with mixin._reading("browser_press") as driver:
                try:
                    snap = driver.press(key, ref or None)
                except StepOutcome as e:
                    return f"{driver.where}\n" + _step_line(f"Pressed {key}{on}.", e)
            seen(snap)
            return _step_page(driver.where, f"Pressed {key}{on}.", snap)

        def browser_press(key: str, ref: str = "") -> str:
            return answer("browser_press", _press, key, ref)

        def browser_viewport(
            preset: str = "", width: int = 0, height: int = 0, color_scheme: str = ""
        ) -> str:
            if preset and preset not in (*VIEWPORT_PRESETS, "fill"):
                return "Error: preset must be 'mobile', 'tablet', 'desktop' or 'fill'."
            if color_scheme not in ("", "dark", "light"):
                return "Error: color_scheme must be 'dark', 'light' or empty."
            if (width or height) and not (
                200 <= width <= 4000 and 200 <= height <= 4000
            ):
                return (
                    "Error: give both width and height, each from 200 to 4000 pixels."
                )
            if width:
                size = {"width": width, "height": height, "mobile": width < 768}
            else:
                size = VIEWPORT_PRESETS.get(preset)

            def _set() -> str:
                driver = mixin._ensure_driver()
                res = driver.viewport(size, color_scheme or None)
                return f"{driver.where}\n" + _describe_viewport(res)

            return answer("browser_viewport", _set)

        def browser_tabs(switch_to: str = "") -> str:
            def _list() -> str:
                driver = mixin._ensure_driver()
                res = driver.select_tab(switch_to) if switch_to else driver.tabs()
                return f"{driver.where}\n" + _render_tabs(
                    res, switch_to, mixin._tab_site_shown(driver)
                )

            return answer("browser_tabs", _list)

        def _dialog(accept: bool, text: str) -> str:
            with mixin._reading("browser_dialog") as driver:
                from gaia.browser.pane_driver import after_step

                try:
                    res = driver.answer_dialog(accept, text or None)
                except StepOutcome as e:
                    return f"{driver.where}\n" + _step_line("The box was answered.", e)
                box = res["answered"]
                lines = [driver.where, _answered_line(box, accept)]
                note = after_step(res)
                if res.get("dialog"):
                    from gaia.browser.errors import describe_dialog

                    lines += [str(note)] if note else []
                    lines.append(describe_dialog(res["dialog"]))
                    return "\n".join(lines)
                try:
                    snap = driver.read_after(note)
                except StepOutcome as e:
                    return "\n".join([*lines, str(e)])
            seen(snap)
            return "\n".join(lines) + "\n\n" + render(snap)

        def browser_dialog(accept: bool = True) -> str:
            return answer("browser_dialog", _dialog, _truthy(accept), "")

        def _eval(expression: str) -> str:
            with mixin._reading("browser_eval") as driver:
                try:
                    res = driver.run_script(expression)
                except StepOutcome as e:
                    return f"{driver.where}\n" + _step_line("The script started.", e)
            text = str(res.text)
            after = f"\n{res.note}" if res.note else ""
            truncated = res.truncated or len(text) > MAX_SCRIPT_RESULT_CHARS
            text = text[:MAX_SCRIPT_RESULT_CHARS]
            if not res.ok:
                return (
                    f"{driver.where}\nThe script failed: "
                    + fence("web page", "The error the page's script raised.", text)
                    + "\nThe script may have changed the page. Don't run it again unless "
                    "the page shows nothing happened." + after
                )
            cut = " (cut short)" if truncated else ""
            return (
                f"{driver.where}\nValue on {site_words(res.url)}{cut}:\n"
                + fence(
                    "web page", "The value the script returned from the page.", text
                )
                + after
            )

        def browser_eval(expression: str) -> str:
            refused = _script_error(expression or "")
            return refused or answer("browser_eval", _eval, expression)

        def _act_step(driver, name: str, args: Dict[str, Any]) -> str:
            ref = as_ref(str(args.get("ref") or ""))
            if name == "browser_click":
                driver.click(ref, read=False)
            elif name == "browser_type":
                enter = args.get("press_enter") is True
                driver.type_text(ref, str(args["text"]), press_enter=enter, read=False)
            else:
                driver.press(str(args["key"]), ref or None, read=False)
            return _act_line(name, args)

        def _act_line(name: str, args: Dict[str, Any]) -> str:
            ref = as_ref(str(args.get("ref") or ""))
            if name == "browser_click":
                label = mixin._element_label(ref)
                return (
                    f"Clicked {ref} ({page_words(label, limit=80)})."
                    if label
                    else f"Clicked {ref}."
                )
            if name == "browser_type":
                enter = args.get("press_enter") is True
                return f"Typed into {ref}" + (" and pressed Enter." if enter else ".")
            return f"Pressed {args['key']}" + (f" on {ref}." if ref else ".")

        def _read_step(driver, name: str, args: Dict[str, Any]):
            if name == "browser_open":
                url = str(args["url"])
                if not url.startswith(("http://", "https://")):
                    raise _Refused(f"invalid URL {url!r}; it must start with http://")
                refusal = mixin._local_open_refusal(driver, url)
                if refusal:
                    raise _Refused(refusal)
                snap = driver.goto(url)
                return f"Opened {site_words(snap.get('url') or url)}.", snap
            if name == "browser_back":
                return "Went back.", driver.back()
            if name == "browser_snapshot":
                return "Read the page.", driver.snapshot()
            shot = driver.screenshot(str(args.get("ref") or "") or None)
            path = _save_screenshot(shot.png)
            mixin._let_read(path)
            return (
                f"Took a picture: image_path {path}. To see it, call "
                "analyze_image with this image_path.",
                None,
            )

        def browser_batch(steps: List[dict]) -> str:
            try:
                plan = _parse_batch(steps)
            except ValueError as e:
                return f"Error: {e}"
            try:
                driver = mixin._ensure_driver()
            except Exception as e:  # noqa: BLE001 — returned to the model
                return fail(e)
            done: List[str] = []
            stop = ""
            snap = None
            unread = False
            approved: List[str] = []
            for n, (name, args) in enumerate(plan, 1):
                if mixin._step_would_ask(name, args):
                    stop = (
                        f"Stopped before step {n} ({name}): it needs the user's "
                        f"approval. Call {_call_text(name, args)} on its own, and "
                        "GAIA will ask the user."
                    )
                    break
                approved = mixin._take_site_approval(name)
                try:
                    with driver.scoped(approved, mixin._granted_frames(name)):
                        if _activates(name, args) and mixin._label_changed(
                            driver, str(args.get("ref") or "")
                        ):
                            stop = (
                                f"Stopped before step {n} ({name}): the button now "
                                "reads differently, or can't be read, and may not be "
                                f"undoable. Call {_call_text(name, args)} on its "
                                "own, and GAIA will ask the user."
                            )
                            break
                        if name in _BATCH_ACTS:
                            done.append(f"{n}. {_act_step(driver, name, args)}")
                            unread = True
                            continue
                        line, read = _read_step(driver, name, args)
                except StepOutcome as e:
                    # The page waits on a box, or isn't what the next step was planned for.
                    box = isinstance(e, PageDialogOpen)
                    acted = name in _BATCH_ACTS
                    if e.done:
                        line = _act_line(name, args) if acted else "Went back."
                        done.append(f"{n}. {getattr(e, 'did', '') or line}")
                        why = "opened a box on the page" if box else "changed the plan"
                        stop = f"Step {n} ({name}) {why}, so the batch stopped. {e}"
                    else:
                        stop = f"Stopped at step {n} ({name}). {e}"
                    unread = e.done and not box and acted
                    break
                except Exception as e:  # noqa: BLE001 — reported in the result
                    logger.error("browser_batch step %d (%s) failed: %s", n, name, e)
                    stop = f"Step {n} ({name}) failed, so the batch stopped: {e}"
                    break
                if read is not None:
                    snap, unread = read, False
                    seen(snap)
                    if name == "browser_back" and snap.get("step_note"):
                        if snap.get("step_incomplete"):
                            line = "Requested the previous page."
                        stop = (
                            f"Step {n} ({name}) changed the plan, so the batch stopped."
                        )
                done.append(f"{n}. {line}")
                if stop:
                    break
            read_error = ""
            if unread:
                snap = None  # A previous snapshot does not describe the page after this action.
                try:
                    with driver.scoped(
                        approved, mixin._granted_frames("browser_snapshot")
                    ):
                        snap = driver.snapshot()
                    seen(snap)
                except Exception as e:  # noqa: BLE001 — reported in the result
                    read_error = f"Could not read the page afterwards: {e}"
            lines = [driver.where, f"Ran {len(done)} of {len(plan)} steps:", *done]
            if stop:
                lines.append(stop)
            if read_error:
                lines.append(read_error)
            if snap is not None:
                lines += ["", render(snap)]
            return "\n".join(lines)

        return {
            "browser_screenshot": browser_screenshot,
            "browser_logs": browser_logs,
            "browser_press": browser_press,
            "browser_viewport": browser_viewport,
            "browser_tabs": browser_tabs,
            "browser_dialog": browser_dialog,
            "browser_eval": browser_eval,
            "browser_batch": browser_batch,
        }

    def _dev_server_tools(self, fail, seen) -> Dict[str, Callable[..., Any]]:
        """The dev_server body: only GAIA desktop runs dev servers."""
        from gaia.agents.base.person_approval import preapproved
        from gaia.agents.base.tool_outcome import note_change
        from gaia.browser.dev_servers import describe, pick_running
        from gaia.browser.snapshot import render

        mixin = self

        def _ensure(driver, spec: "DevServerSpec", *, reuse_only: bool) -> str:
            if reuse_only:
                # No launch was approved. Even after a fresh list, ensure could
                # start the command if the server exits in between.
                if any(_same_server(s, spec) for s in driver.dev_servers()):
                    return "was already running"
                raise _Refused(
                    "Error: not started. The server was running and has just stopped. "
                    "Call browser-pane/dev_server again to ask the user to start it."
                )
            try:
                res = driver.dev_server_ensure(spec.key, spec.to_wire())
                if not isinstance(res, dict) or not isinstance(res.get("reused"), bool):
                    raise PaneNoReply("no report of whether the preview started")
            except BrowserError as exc:
                # The command may have written files before it exited, timed out
                # or lost its reply. A busy port is refused before launch.
                if isinstance(exc, PaneNoReply) or exc.bridge_code in (
                    "dev_server_failed",
                    "internal",
                    "timeout",
                ):
                    note_change("the dev server", sure=False)
                raise
            if res["reused"]:
                return "was already running"
            # The server keeps running even if the page fails to load.
            note_change("the dev server")
            return f"started in {res['ms'] / 1000:.1f} s"

        def _start(driver, name: str, project: str) -> str:
            pending, mixin._dev_pending = mixin._dev_pending, None
            port = pending[1].port if pending is not None else 0
            # Resolved even when unapproved, so a config error is what the model reads.
            spec = mixin._dev_spec(name, project, lambda _key: port)
            if pending is None or spec.digest != pending[1].digest:
                raise _Refused(
                    "Error: not started. The server's command changed after the user "
                    "approved it, or it was never approved. Call browser-pane/dev_server again and "
                    "GAIA will ask the user."
                )
            reuse_only = pending[2] and not preapproved(getattr(mixin, "console", None))
            how = _ensure(driver, spec, reuse_only=reuse_only)
            snap = driver.goto(spec.url)
            seen(snap)
            return (
                f'{driver.where}\nDev server "{spec.name}" (`{spec.command_line}`) {how} '
                f"on port {spec.port}. The browser pane shows {spec.url}.\n\n{render(snap)}"
            )

        def _running(driver, name: str) -> Dict[str, Any]:
            servers = driver.dev_servers()
            server = pick_running(servers, name)
            if server is None:
                listed = ", ".join(s["name"] for s in servers) or "none"
                raise _Refused(
                    f"Error: no single dev server matches name={name!r}. GAIA's dev "
                    f"servers: {listed}. Pass name= with one of them."
                )
            return server

        def _logs(driver, name: str, errors_only: bool, contains: str) -> str:
            server = _running(driver, name)
            res = driver.dev_server_logs(
                server["key"], errors_only=errors_only, pattern=contains, limit=40
            )
            lines = res.get("lines") or []
            what = "error line(s)" if errors_only else "line(s)"
            if contains:
                what += f' containing "{contains}"'
            head = f'Dev server "{server["name"]}" ({server["status"]}): {res.get("matched", 0)} {what}'
            if not lines:
                return f"{driver.where}\n{head}."
            shown = (
                f", the last {len(lines)}" if res.get("matched", 0) > len(lines) else ""
            )
            return f"{driver.where}\n{head}{shown}:\n" + fence(
                "dev server",
                "What the dev server printed.",
                "\n".join(f"  {line}" for line in lines),
            )

        def _run(
            action: str, name: str, project: str, errors_only: bool, contains: str
        ):
            pane = mixin._pane()
            if pane is None:
                raise _Refused(
                    "Error: dev servers run only in a chat open in GAIA desktop. "
                    "Use run_shell_command instead."
                )
            # Results name the pane, failures included.
            mixin._ensure_driver()
            if action == "start":
                return _start(pane, name, project)
            if action == "logs":
                return _logs(pane, name, errors_only, contains)
            if action == "stop":
                server = pane.dev_server_stop(_running(pane, name)["key"])
                return f'{pane.where}\nStopped dev server "{server["name"]}"; port {server["port"]} is free.'
            servers = pane.dev_servers()
            if not servers:
                return f"{pane.where}\nNo dev servers. Start one with browser-pane/dev_server(action='start')."
            return f"{pane.where}\nDev servers:\n" + "\n".join(
                f"  {describe(s)}" for s in servers
            )

        def dev_server(
            action: str,
            name: str = "",
            project: str = "",
            errors_only: bool = False,
            contains: str = "",
        ) -> str:
            from gaia.browser.dev_servers import LaunchConfigError

            if action not in ("start", "list", "logs", "stop"):
                return "Error: action must be 'start', 'list', 'logs' or 'stop'."
            try:
                return _run(action, name, project, errors_only, contains)
            except LaunchConfigError as e:
                return f"Error: {e}"
            except Exception as e:  # noqa: BLE001 — returned to the model
                logger.error("dev_server(%s, %s) failed: %s", action, name, e)
                return fail(e)

        return {DEV_SERVER_TOOL: dev_server}


def _step_page(where: str, line: str, snap: dict) -> str:
    """Keep the current page, without claiming an unconfirmed or partial step finished."""
    from gaia.browser.snapshot import render

    heading = "" if snap.get("step_incomplete") else f"{line}\n\n"
    return f"{where}\n{heading}" + render(snap)


def _step_line(line: str, e: StepOutcome) -> str:
    """A step that has no page to show: what was done, then what happened. Raises ``e`` if nothing was."""
    if not e.done:
        raise e
    return str(e) if getattr(e, "did", "") else f"{line} {e}"


def _answered_line(box: Dict[str, Any], accept: bool) -> str:
    """What browser_dialog did, for the model."""
    kind = box.get("type")
    message = str(box.get("message") or "").strip()
    if kind == "beforeunload":
        return "Left the page." if accept else "Stayed on the page."
    if kind == "alert":
        return f"Closed the notice {page_words(message)}."
    return f'Pressed {"OK" if accept else "Cancel"} on {page_words(message)}.'


def _script_error(expression: str) -> Optional[str]:
    """Why browser_eval won't run this expression, or None."""
    if not expression.strip():
        return "Error: give a JavaScript expression to run."
    if len(expression) > MAX_EVAL_SCRIPT_CHARS:
        return (
            f"Error: not run. A script for browser_eval is at most "
            f"{MAX_EVAL_SCRIPT_CHARS} characters, so the user can read all "
            "of it before approving. Use a shorter expression."
        )
    return None


def _visible_script(expression: str) -> str:
    """``expression`` as the prompt shows it: every character visible, no run of blanks able to push the rest out of sight."""
    escaped = json.dumps(expression, ensure_ascii=True)[1:-1]
    return re.sub(r" {3,}", lambda m: f" [{len(m.group(0))} spaces] ", escaped)


#: Keys that press the focused control, like a click.
_ACTIVATING_KEYS = frozenset({"Enter", "Space"})


def _activates(tool_name: str, args: Dict[str, Any]) -> bool:
    """Whether this call can press a control: a click, Enter or Space, or typing that ends with Enter."""
    if tool_name == "browser_click":
        return True
    if tool_name == "browser_press":
        return str(args.get("key") or "") in _ACTIVATING_KEYS
    if tool_name == "browser_type":
        # Anything not plainly false may press Enter, so it counts as pressing.
        return _flag(args.get("press_enter", False)) is not False
    return False


def _flag(value: Any) -> Optional[bool]:
    """A yes/no argument read strictly: True, False, or None when it is neither.

    The same words the agent's own argument check takes, so a batch step and
    a single call read a flag alike, and the gate and the step can't disagree.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "yes", "1"):
            return True
        if text in ("false", "no", "0"):
            return False
    return None


#: Batch step arguments that are yes/no; each is read with ``_flag``.
_BATCH_FLAGS = ("press_enter",)


def _truthy(value: Any) -> bool:
    """A model's yes: True, or text like "true" or "yes"."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1", "ok")
    return bool(value)


def _same_server(state: Dict[str, Any], spec) -> bool:
    """Whether main already runs exactly this spec, so starting it runs nothing new."""
    return (
        state.get("key") == spec.key
        and state.get("status") == "ready"
        and state.get("argv") == list(spec.argv)
        and state.get("cwd") == str(spec.cwd)
        and state.get("port") == spec.port
        and (state.get("env") or {}) == dict(spec.env)
    )


def _parse_batch(steps: Any) -> List[Tuple[str, Dict[str, Any]]]:
    """``[(tool, args), ...]`` from the model's steps; ValueError names what is wrong."""
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError as e:
            raise ValueError(f"steps is not a JSON list ({e}).") from e
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list of steps.")
    if len(steps) > MAX_BATCH_STEPS:
        raise ValueError(f"a batch runs at most {MAX_BATCH_STEPS} steps.")
    plan = []
    for n, step in enumerate(steps, 1):
        if not isinstance(step, dict) or "tool" not in step:
            raise ValueError(
                f'step {n} must be like {{"tool": "browser_click", "ref": "g2e5"}}.'
            )
        args = {k: v for k, v in step.items() if k not in ("tool", "args")}
        if isinstance(step.get("args"), dict):
            args.update(step["args"])
        name = str(step["tool"])
        if isinstance(args.get("ref"), str):
            args["ref"] = as_ref(args["ref"])
        if name not in _BATCH_STEPS:
            raise ValueError(
                f"step {n} uses {name}; a batch can use {', '.join(_BATCH_STEPS)}."
            )
        reserved = sorted(k for k in args if k.startswith("_"))
        if reserved:
            raise ValueError(
                f"step {n} has arguments GAIA sets itself: {', '.join(reserved)}."
            )
        needed = {
            "browser_open": ("url",),
            "browser_click": ("ref",),
            "browser_type": ("ref", "text"),
            "browser_press": ("key",),
        }.get(name, ())
        missing = [k for k in needed if k not in args]
        if missing:
            raise ValueError(f"step {n} ({name}) needs {', '.join(missing)}.")
        for key in _BATCH_FLAGS:
            if key in args:
                flag = _flag(args[key])
                if flag is None:
                    raise ValueError(
                        f"step {n} ({name}): {key} must be true or false, not "
                        f"{args[key]!r}."
                    )
                args[key] = flag
        plan.append((name, args))
    return plan


def _call_text(name: str, args: Dict[str, Any]) -> str:
    if name in _PANE_SKILL_STEPS:
        name = f"{BROWSER_PANE_SKILL}/{name}"
    return f"{name}({', '.join(f'{k}={v!r}' for k, v in args.items())})"


def _describe_viewport(res: dict) -> str:
    """What browser_viewport did, for the model."""
    v = res.get("viewport") or {}
    size = v.get("size")
    shown = f"{size['width']}x{size['height']}" if size else "the full pane width"
    scheme = v.get("colorScheme")
    look = f"{shown}, {scheme} mode" if scheme else shown
    if not res.get("applied"):
        return (
            f"Not changed. The user picked {look} in the pane's Responsive menu, "
            "and the user's choice wins, so the page still shows at that size. "
            "Tell the user, and ask them to pick Fill pane there if they want "
            "your size."
        )
    return (
        f"The page now shows at {look}. Call browser-pane/browser_screenshot to see it."
    )


#: What browser_tabs shows for a tab on a site this chat may not read.
_UNAPPROVED_TAB = (
    "a page on a site not approved for this chat; "
    "switch to it and read it to ask the user"
)


def _render_tabs(
    res: dict, switched_to: str, shown: Callable[[str], bool] = lambda url: True
) -> str:
    tabs = res.get("tabs") or []
    lines = [f"Switched to {switched_to}." if switched_to else f"{len(tabs)} tabs:"]
    pages = []
    for t in tabs:
        mark = " (showing)" if t.get("active") else ""
        paused = (
            " (the user has control; GAIA is paused there)"
            if t.get("control") == "user"
            else ""
        )
        lines.append(f"  {t.get('id')}{mark}{paused}")
        if t.get("url") and not shown(t["url"]):
            pages.append(f"  {t.get('id')}: {_UNAPPROVED_TAB}")
            continue
        pages.append(
            f"  {t.get('id')}: {t.get('title') or 'New tab'}  {t.get('url') or ''}".rstrip()
        )
    if pages:
        lines.append(
            fence("web page", "Each tab's page title and address.", "\n".join(pages))
        )
    return "\n".join(lines)


def _save_screenshot(png: bytes) -> str:
    """Write a pane screenshot where the Agent UI can show it, and return the path."""
    from datetime import datetime

    from gaia.config import gaia_home

    folder = gaia_home() / "screenshots" / "browser-pane"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"pane_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
    path.write_bytes(png)
    return str(path)


def _render_logs(kind: str, res: dict, errors_only: bool, contains: str) -> str:
    """One line per console message or request, for the model."""
    entries = res.get("entries") or []
    noun = "console messages" if kind == "console" else "network requests"
    filters = [
        f
        for f in (
            "errors only" if errors_only else "",
            f'containing "{contains}"' if contains else "",
        )
        if f
    ]
    on = site_words(res["url"]) if res.get("url") else "this page"
    head = f"{len(entries)} {noun} on {on}"
    if filters:
        head += f" ({', '.join(filters)})"
    if not entries:
        return head + "."
    lines = []
    for e in entries:
        if kind == "console":
            line = f"  [{e.get('level')}] {e.get('text')}"
            if e.get("source"):
                line += f"  ({e['source']})"
        else:
            status = e.get("status") or "FAILED"
            line = f"  {status} {e.get('method')} {e.get('url')}"
            if e.get("failure"):
                line += f" ({e['failure']})"
        lines.append(line)
    if res.get("dropped"):
        lines.append(f"  ... {res['dropped']} older entries were dropped.")
    return head + ":\n" + fence("web page", f"The page's {noun}.", "\n".join(lines))
