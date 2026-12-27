# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The browser driver over GAIA desktop's browser pane.

Python keeps the browsing semantics (the snapshot script, refs, the frame
merge, rendering); the desktop app's main process runs the browser (tabs,
CDP, the console and network buffers). The agent reads the tab the user is
looking at, so "the page open in the browser pane" means what it says.

Every op that reads or loads a page carries ``allowedOrigins``. The chat's
own running dev servers need no entry; localhost otherwise does, like any
site. Main refuses to read a page on any other origin, skips frames from
any other origin (and takes no picture while one shows), and stops a navigation that
would land on one during the op, so a page that wanders off while the agent
reads it is never handed to the model.
"""

from __future__ import annotations

import base64
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Literal,
    Optional,
    Sequence,
    Tuple,
)

from gaia.browser._pane_bridge import PaneBridge, dev_server_origins, origin_of
from gaia.browser.errors import (
    BrowserError,
    ElementNotFound,
    PageDialogOpen,
    PageOffScope,
    PaneNoReply,
    PaneSignInByHand,
    PaneStepFailed,
    StepDone,
    StepUnanswered,
    describe_dialog,
)
from gaia.browser.snapshot import (
    _FIND_JS,
    _SNAPSHOT_JS,
    in_frame_ref,
    is_pick_ref,
    merge_frames,
    ref_selector,
    snapshot_args,
)
from gaia.browser.untrusted import fence

# Pierces open shadow roots so confirmation labels match controls inside web components.
_DEEP_QUERY_JS = """const deepQuery = (sel, root = document) => {
    const hit = root.querySelector(sel);
    if (hit) return hit;
    for (const n of root.querySelectorAll("*")) {
      if (n.shadowRoot) {
        const inner = deepQuery(sel, n.shadowRoot);
        if (inner) return inner;
      }
    }
    return null;
  };"""

# The label the confirmation gate checks before a click on a picked element.
_PICK_LABEL_JS = f"""(sel) => {{
  {_DEEP_QUERY_JS}
  const el = deepQuery(sel);
  if (!el) return "";
  const secret = el.tagName === "INPUT" && String(el.type || "").toLowerCase() === "password";
  const parts = [el.getAttribute("aria-label"), el.innerText, secret ? null : el.value, el.getAttribute("title")];
  const label = [...new Set(parts.filter((p) => typeof p === "string" && p.trim()))].join(" / ");
  return String(label).replace(/\\s+/g, " ").trim().slice(0, 120);
}}"""

LogKind = Literal["console", "network"]

#: Most log lines one call returns; the newest are kept.
MAX_LOG_LINES = 50

#: The keys the pane presses. Main refuses any other (``KEYS`` in input.cjs).
PANE_KEYS = (
    "Enter",
    "Escape",
    "Tab",
    "Backspace",
    "Space",
    "PageDown",
    "PageUp",
    "Home",
    "End",
    "ArrowLeft",
    "ArrowUp",
    "ArrowRight",
    "ArrowDown",
)

#: Screens browser_viewport offers by name.
VIEWPORT_PRESETS: Dict[str, Dict[str, Any]] = {
    "mobile": {"width": 390, "height": 844, "mobile": True},
    "tablet": {"width": 820, "height": 1180, "mobile": True},
    "desktop": {"width": 1280, "height": 800, "mobile": False},
}


@dataclass(frozen=True)
class ScriptResult:
    """What browser_eval's expression gave: JSON text, or the page's error."""

    ok: bool
    text: str
    truncated: bool
    url: str
    #: What happened on the page meanwhile, "" for nothing to tell.
    note: str = ""


# Every label the element carries now (its aria-label and what it shows), or
# null when it is gone, so the gate never presses what it can't read.
_LIVE_LABEL_JS = f"""(sel) => {{
  {_DEEP_QUERY_JS}
  const el = deepQuery(sel);
  if (!el) return null;
  const secret = el.tagName === "INPUT" && String(el.type || "").toLowerCase() === "password";
  const parts = [el.getAttribute("aria-label"), el.innerText, secret ? null : el.value, el.getAttribute("title")];
  const label = [...new Set(parts.filter((p) => typeof p === "string" && p.trim()))].join(" / ");
  return String(label).replace(/\\s+/g, " ").trim().slice(0, 120);
}}"""


@dataclass(frozen=True)
class Shot:
    png: bytes
    width: int
    height: int
    url: str


def after_step(res: Dict[str, Any]) -> Optional[StepDone]:
    """What the pane says happened once the page got a step, or None for nothing to tell."""
    after = " ".join(str(line) for line in res.get("after") or ())
    did = str(res.get("did") or "")
    if res.get("blockedUrl"):
        after += (
            " To open it, call browser_open with the address below; GAIA will ask "
            "the user first.\n"
            + fence(
                "browser pane", "Where the page tried to go.", str(res["blockedUrl"])
            )
            + "\n"
        )
    if res.get("uncertain"):
        return StepUnanswered(after)
    return StepDone(after, did=did, missing=bool(did)) if after or did else None


class PaneDriver:
    """:class:`~gaia.browser.base.BrowserDriver` over the desktop browser pane."""

    where = "(in the browser pane)"

    def __init__(self, bridge: PaneBridge, session_id: str) -> None:
        self._bridge = bridge
        self._session = session_id
        self._generation = 0
        self._frames_by_ref: Dict[str, Any] = {}
        self._frame_urls: Dict[Any, str] = {}
        #: True once this turn used the pane, so it may have left a box open; the turn's end releases it.
        self._touched = False
        self._cursors: Dict[str, int] = {"console": 0, "network": 0}
        self._allowed: Tuple[str, ...] = ()
        #: Whether a frame from this origin may be read without asking (an earlier "always").
        self._frame_ok: Optional[Callable[[str], bool]] = None

    @property
    def started(self) -> bool:
        # The pane lives as long as the app does; nothing here can die.
        return True

    def close(self) -> None:
        """The tabs belong to the user, so there is nothing to close."""

    @contextmanager
    def scoped(
        self,
        origins: Sequence[str],
        frame_ok: Optional[Callable[[str], bool]] = None,
    ) -> Iterator[None]:
        """Let the ops inside read pages on ``origins`` as well as the chat's dev servers.

        ``frame_ok`` names the other frame origins already approved for the
        site, so a read includes those frames without asking again.
        """
        before = self._allowed, self._frame_ok
        self._allowed = tuple(origins)
        self._frame_ok = frame_ok
        try:
            yield
        finally:
            self._allowed, self._frame_ok = before

    # ----------------------------------------------------------------- reading

    def show_pane(self) -> Dict[str, Any]:
        """Reveal the chat's browser pane without navigating anywhere yet."""
        return self._call("tabs", {"op": "show"})

    def goto(self, url: str) -> Dict[str, Any]:
        """Load ``url`` in the tab the agent opened, or in a new tab.

        A tab showing the user's own page is never navigated away: the
        agent opens its own tab beside it instead.
        """
        listing = self._call("tabs", {"op": "list"})
        # No active tab in the listing means the user is looking at a private one.
        active = next(
            (t for t in listing["tabs"] if t["id"] == listing["activeTabId"]), None
        )
        if active and (active["url"] is None or active["openedBy"] == self._session):
            self._call("navigate", {"tabId": active["id"], "to": url, **self._scope()})
        else:
            self._call(
                "tabs",
                {"op": "open", "url": url, **self._scope()},
            )
        return self.snapshot()

    def snapshot(self) -> Dict[str, Any]:
        self._generation += 1
        gen = self._generation
        res = self._call(
            "evaluate",
            {
                "tabId": None,
                "script": _SNAPSHOT_JS,
                "args": snapshot_args(gen),
                "frames": "all",
                **self._frame_scope(),
            },
        )
        main, *subframes = res["frames"]
        if not main["ok"]:
            raise PaneStepFailed(
                "Could not read the page in the browser pane.", str(main["error"])
            )
        readable = [
            (f["frameId"], f["value"])
            for f in subframes
            if f["ok"] and isinstance(f.get("value"), dict)
        ]
        self._frame_urls = {f["frameId"]: f["url"] for f in subframes}
        snap, self._frames_by_ref = merge_frames(main["value"], readable, gen)
        unread = [f.get("unapproved") for f in subframes if not f["ok"]]
        if any(unread):
            snap["unread_frames"] = list(dict.fromkeys(o for o in unread if o))
        self._check_scope(snap.get("url") or "")
        if res.get("pressed"):
            snap["already_pressed"] = res["pressed"]
        return snap

    def back(self) -> Dict[str, Any]:
        try:
            reply = self._call(
                "navigate", {"tabId": None, "to": "back", **self._scope()}
            )
        except PaneNoReply as e:
            raise StepUnanswered(str(e)) from e
        return self.read_after(self._step_note(reply))

    def find(self, query: str, context: int = 160) -> Dict[str, Any]:
        res = self._call(
            "evaluate",
            {
                "tabId": None,
                "script": _FIND_JS,
                "args": [query, context],
                "frames": "main",
                **self._scope(),
            },
        )
        main = res["frames"][0]
        if not main["ok"]:
            raise PaneStepFailed(
                "Could not search the page in the browser pane.", str(main["error"])
            )
        return main["value"]

    def current_url(self) -> str:
        return self._call("origin", {"tabId": None})["url"] or ""

    def page_origins(self) -> Tuple[Optional[str], List[str]]:
        """The page's origin and its frames' other origins, live from the pane."""
        res = self._call("origin", {"tabId": None})
        return res["origin"], list(res.get("frameOrigins") or [])

    def origin_has_cookies(self, origin: str) -> bool:
        res = self._call("origin", {"tabId": None})
        return bool(res["hasCookies"]) and res["origin"] == origin

    def pick_label(self, ref: str) -> str:
        """The visible label of the element the user picked as ``ref``, or ""."""
        res = self._call(
            "evaluate",
            {
                "tabId": None,
                "script": _PICK_LABEL_JS,
                "args": ref_selector(ref),
                "frames": "main",
                **self._scope(),
            },
        )
        main = res["frames"][0]
        if not main["ok"]:
            raise PaneStepFailed(
                "Could not read the picked element in the browser pane.",
                str(main["error"]),
            )
        return str(main["value"] or "")

    def live_label(self, ref: str) -> Optional[str]:
        """The label ``ref`` shows now, read again from its frame; None when it is gone or unreadable."""
        target = self._target(ref)
        res = self._call(
            "evaluate",
            {
                "tabId": None,
                "script": _LIVE_LABEL_JS,
                "args": target["selector"],
                "frames": "main" if target["frameId"] is None else "all",
                **self._frame_scope(),
            },
        )
        frame = next(
            (f for f in res["frames"] if f["frameId"] == target["frameId"]), None
        )
        if frame is None or not frame["ok"] or not isinstance(frame.get("value"), str):
            return None
        return frame["value"]

    def frame_origin(self, ref: str) -> Optional[str]:
        """The origin of the frame ``ref`` is in, or None for the main frame or an unknown ref."""
        key = self._frames_by_ref.get(ref)
        return origin_of(self._frame_urls.get(key, "")) if key is not None else None

    def screenshot(self, ref: Optional[str] = None, *, max_width: int = 1280) -> Shot:
        """The visible part of the page, or one element of it."""
        clip = self._target(ref) if ref else None
        res = self._call(
            "screenshot",
            {"tabId": None, "clip": clip, "maxWidth": max_width, **self._frame_scope()},
        )
        self._check_scope(res["url"])
        return Shot(
            png=base64.b64decode(res["png"]),
            width=int(res["width"]),
            height=int(res["height"]),
            url=res["url"],
        )

    def logs(
        self,
        kind: LogKind,
        *,
        errors_only: bool,
        pattern: Optional[str],
        new_only: bool,
        limit: int = MAX_LOG_LINES,
    ) -> Dict[str, Any]:
        """Console or network entries for the page's tab, newest last.

        ``new_only`` returns only what arrived since the previous call for
        the same ``kind``; the cursor moves either way.
        """
        res = self._call(
            "logs",
            {
                "tabId": None,
                "kind": kind,
                "afterSeq": self._cursors[kind] if new_only else 0,
                "errorsOnly": errors_only,
                "pattern": pattern or None,
                "limit": limit,
                **self._scope(),
            },
        )
        self._cursors[kind] = max(self._cursors[kind], int(res["lastSeq"]))
        return res

    # ------------------------------------------------------------------ acting

    # ``read=False`` skips the snapshot after an action, so the refs the
    # agent already holds stay valid for the next step of a batch.

    def click(self, ref: str, *, read: bool = True) -> Optional[Dict[str, Any]]:
        return self._act({"kind": "click"}, self._target(ref), read)

    def type_text(
        self, ref: str, text: str, *, press_enter: bool = False, read: bool = True
    ) -> Optional[Dict[str, Any]]:
        """Type into a field (replacing what it held), or pick a dropdown option by label."""
        action = {"kind": "fill", "text": text, "pressEnter": press_enter}
        return self._act(action, self._target(ref), read)

    def upload(
        self, ref: str, files: Sequence[str], *, read: bool = True
    ) -> Optional[Dict[str, Any]]:
        """Upload 1 to 10 local files via a file input or upload button ref."""
        resolved = [str(Path(p).resolve()) for p in files]
        action = {"kind": "upload", "files": resolved}
        return self._act(action, self._target(ref), read)

    def press(
        self, key: str, ref: Optional[str] = None, *, read: bool = True
    ) -> Optional[Dict[str, Any]]:
        """Press one key, on ``ref`` or on whatever has focus."""
        if key not in PANE_KEYS:
            raise BrowserError(
                f"'{key}' is not a key GAIA can press. Use one of: "
                + ", ".join(PANE_KEYS)
                + "."
            )
        action = {"kind": "press", "key": key}
        return self._act(action, self._target(ref) if ref else None, read)

    def viewport(
        self, size: Optional[Dict[str, Any]], color_scheme: Optional[str]
    ) -> Dict[str, Any]:
        """Emulate a screen; ``applied`` is False when the user picked one in the pane."""
        return self._call(
            "viewport", {"tabId": None, "size": size, "colorScheme": color_scheme}
        )

    def tabs(self) -> Dict[str, Any]:
        """This chat's tabs in the pane, without the ones the user marked private."""
        return self._call("tabs", {"op": "list"})

    def select_tab(self, tab_id: str) -> Dict[str, Any]:
        return self._call("tabs", {"op": "select", "tabId": tab_id})

    # ------------------------------------------------------------- page boxes

    def dialog(self) -> Optional[Dict[str, Any]]:
        """The box the page waits on, or None."""
        self._require_op("dialog")
        return self._call("dialog", {"op": "get", "tabId": None})["dialog"]

    def answer_dialog(self, accept: bool, text: Optional[str]) -> Dict[str, Any]:
        """OK or Cancel on the page's box; ``text`` answers a prompt. The reply names the next box, if any."""
        self._require_op("dialog")
        body = {"op": "answer", "tabId": None, "accept": accept, "text": text}
        try:
            return self._call("dialog", {**body, **self._scope()})
        except PaneNoReply as e:
            raise StepUnanswered(str(e)) from e

    def release_dialogs(self) -> int:
        """Dismiss the boxes this chat's own steps opened and left. Called when a turn ends."""
        if not self._touched:
            return 0
        self._touched = False
        if "dialog" not in self._bridge.ops:
            return 0
        return int(self._call("dialog", {"op": "release"})["dismissed"])

    def run_script(self, expression: str) -> ScriptResult:
        """browser_eval: the expression in the page's main world. Main refuses any page off loopback."""
        self._require_op("script")
        try:
            res = self._call(
                "script", {"tabId": None, "expression": expression, **self._scope()}
            )
        except PaneNoReply as e:
            raise StepUnanswered(str(e)) from e
        if res.get("dialog"):
            raise PageDialogOpen(res["dialog"], done=True)
        note = str(after_step(res) or "")
        if res["ok"]:
            cut = bool(res["truncated"])
            return ScriptResult(True, res["json"], cut, res["url"], note)
        return ScriptResult(False, res["error"], False, res["url"], note)

    # ------------------------------------------------------------ dev servers

    def dev_servers(self) -> List[Dict[str, Any]]:
        """The dev servers this chat started or reused; main hides other chats'."""
        return self._dev("list")["servers"]

    def trusted_origins(self) -> FrozenSet[str]:
        """Where this chat's running dev servers answer: read and acted on with no ask."""
        if self._bridge.ops and "devServers" not in self._bridge.ops:
            return frozenset()
        return frozenset(
            origin
            for server in self.dev_servers()
            if server["status"] in ("starting", "ready")
            for origin in dev_server_origins(server["port"])
        )

    def dev_server_ensure(self, key: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        """Start ``spec``, or return it running; waits until its port answers."""
        # Main bounds the wait by the spec's own timeout; this only must outlast it.
        timeout = spec["readyTimeoutMs"] / 1000 + 30
        # The backend's PATH is the login shell's (apply_login_path); main's may be launchd's.
        body = {"key": key, "spec": spec, "searchPath": os.environ.get("PATH")}
        return self._dev("ensure", body, timeout_s=timeout)

    def dev_server_stop(self, key: str) -> Dict[str, Any]:
        return self._dev("stop", {"key": key})["server"]

    def dev_server_logs(
        self, key: str, *, errors_only: bool, pattern: Optional[str], limit: int
    ) -> Dict[str, Any]:
        return self._dev(
            "logs",
            {
                "key": key,
                "errorsOnly": errors_only,
                "pattern": pattern or None,
                "limit": limit,
            },
        )

    def _dev(
        self, op: str, body: Optional[Dict[str, Any]] = None, *, timeout_s=None
    ) -> Any:
        self._require_op("devServers")
        return self._call("devServers", {"op": op, **(body or {})}, timeout_s=timeout_s)

    def storage_state(self) -> Dict[str, Any]:
        raise PaneSignInByHand()

    def wait_for_login(self, url: str, *, timeout_s: float = 300.0) -> Dict[str, Any]:
        raise PaneSignInByHand()

    # --------------------------------------------------------------- internals

    def _target(self, ref: str) -> Dict[str, Any]:
        """Where ``ref`` lives: its frame and the selector the snapshot stamped on it."""
        ref_selector(ref)
        # The picker runs in the main frame only.
        if is_pick_ref(ref):
            return {"frameId": None, "selector": ref_selector(ref)}
        if ref not in self._frames_by_ref and not ref.startswith(
            f"g{self._generation}e"
        ):
            raise ElementNotFound(ref)
        return {
            "frameId": self._frames_by_ref.get(ref),
            "selector": ref_selector(in_frame_ref(ref)),
        }

    def _act(
        self, action: Dict[str, Any], target: Optional[Dict[str, Any]], read: bool
    ) -> Optional[Dict[str, Any]]:
        """Send one step, then read the page.

        Once the page got the step, every way out says so: the page, with
        ``step_note`` when something needs telling, or a ``StepOutcome``.
        """
        try:
            res = self._call(
                "act",
                {"tabId": None, "action": action, "target": target, **self._scope()},
            )
        except PaneNoReply as e:
            raise StepUnanswered(str(e)) from e
        note = self._step_note(res)
        if not read:
            if note:
                raise note
            return None
        return self.read_after(note)

    @staticmethod
    def _step_note(res: Dict[str, Any]) -> Optional[StepDone]:
        if not isinstance(res, dict) or not res:
            raise StepUnanswered("The browser pane returned no usable reply.")
        note = after_step(res)
        # The page now waits on a box: nothing can be read until it is answered.
        if res.get("dialog"):
            box = PageDialogOpen(res["dialog"], done=True)
            if not note:
                raise box
            if isinstance(note, StepUnanswered):
                raise StepUnanswered(f"{note.after} {box}".strip())
            raise StepDone(
                f"{note.after} {box}".strip(), did=note.did, missing=note.missing
            )
        return note

    def read_after(self, note: Optional[StepDone] = None) -> Dict[str, Any]:
        """The page after a step it already got; StepDone when it can't be read."""
        try:
            snap = self.snapshot()
        except Exception as e:  # noqa: BLE001 — a failure here would repeat the step
            seen = f"{note.after} " if note else ""
            why = describe_dialog(e.dialog) if isinstance(e, PageDialogOpen) else e
            detail = f"{seen}The page could not be read afterwards: {why}"
            if isinstance(note, StepUnanswered):
                raise StepUnanswered(detail) from e
            raise StepDone(
                detail,
                did=note.did if note else "",
                missing=bool(note and note.missing),
            ) from e
        if note:
            snap["step_note"] = str(note)
            if note.missing or isinstance(note, StepUnanswered):
                snap["step_incomplete"] = True
        return snap

    def _require_op(self, op: str) -> None:
        if self._bridge.ops and op not in self._bridge.ops:
            raise BrowserError(
                "This GAIA desktop app is older than the agent and can't do this "
                "in the browser pane. Ask the user to update GAIA desktop."
            )

    def _scope(self) -> Dict[str, List[str]]:
        return {"allowedOrigins": list(self._allowed)}

    def _frame_scope(self) -> Dict[str, List[str]]:
        """``_scope`` plus the page's frame origins already approved; main leaves out the rest."""
        allowed = list(self._allowed)
        if self._frame_ok is not None:
            _, frames = self.page_origins()
            allowed += [o for o in frames if o not in allowed and self._frame_ok(o)]
        return {"allowedOrigins": allowed}

    def _check_scope(self, url: str) -> None:
        """Main checks too; this covers a page that moved while it was read."""
        origin = origin_of(url)
        if origin and origin not in self._allowed:
            if origin not in self.trusted_origins():
                raise PageOffScope(origin)

    def _call(
        self, op: str, body: Dict[str, Any], *, timeout_s: Optional[float] = None
    ) -> Any:
        self._touched = self._touched or body.get("op") != "release"
        # Main checks it on every op: the user may have switched chats since attach.
        return self._bridge.call(
            op, {"sessionId": self._session, **body}, timeout_s=timeout_s
        )


__all__ = [
    "LogKind",
    "MAX_LOG_LINES",
    "PANE_KEYS",
    "VIEWPORT_PRESETS",
    "PaneDriver",
    "ScriptResult",
    "Shot",
]
