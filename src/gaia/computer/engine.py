# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The verbs. Everything computer use can do goes through this one class.

``find``, ``get``, ``set``, ``act``, ``wait``, ``save``, ``restore`` and
``look`` work on any resource from any provider. What is written once here, for
every capability: the permission check, a person's approval for risky calls,
reading a change back to confirm it, the undo journal, paging, and stopping
when the user says stop.
"""

from __future__ import annotations

import json
import threading
import time
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from gaia.computer.errors import (
    ASK_FOR_APP,
    AppNotGranted,
    ApprovalNeeded,
    Cancelled,
    ComputerError,
    NotConfirmed,
    NotFound,
    NotSupported,
    Refused,
)
from gaia.computer.gate import TIER_CONFIRM, TIER_NEVER, Gate, app_key, tier_of
from gaia.computer.journal import Entry, Journal
from gaia.computer.model import (
    MAX_TAB_ITEMS,
    NEEDS_PERSON,
    ActionSpec,
    Level,
    Provider,
    Resource,
    Risk,
    split_address,
)
from gaia.logger import get_logger

logger = get_logger(__name__)

DEFAULT_LIMIT = 10
MAX_LIMIT = 25
#: How many names a search that matched nothing lists to choose from.
NAMES_IN_A_MISS = 30
#: Searches in a row that found nothing before the caller is told to stop.
EMPTY_FINDS_BEFORE_STOP = 6
STOP_SEARCHING = (
    "Several searches in a row have found nothing. Stop searching: tell the "
    "user what you could not find and ask how they want to go on."
)
#: How long a change gets to show up when read back.
VERIFY_SECONDS = 2.0
SCOPES = ("layout", "settings", "all")
#: Most steps one batch may carry.
MAX_STEPS = 20
#: Longest one batch may run, whatever its steps ask for.
BATCH_SECONDS = 120.0
BATCH_VERBS = ("find", "get", "set", "act", "wait", "save", "restore")
#: How long a person's approval for one call stays usable.
APPROVAL_SECONDS = 120.0

_TRUE = {"true", "on", "yes", "1", "enabled"}
_FALSE = {"false", "off", "no", "0", "disabled"}


def same_value(a: Any, b: Any) -> bool:
    """Whether two values mean the same thing: ``"on"`` is ``True``, ``"40"`` is ``40``."""
    if a == b:
        return True
    sa, sb = str(a).strip().casefold(), str(b).strip().casefold()
    if sa == sb:
        return True
    if (sa in _TRUE and sb in _TRUE) or (sa in _FALSE and sb in _FALSE):
        return True
    try:
        return float(sa) == float(sb)
    except ValueError:
        pass
    return sa.replace("\\", "/") == sb.replace("\\", "/")


def _number(value: Any, what: str, default: float) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as e:
        raise NotSupported(f"{what} must be a number, not {value!r}.") from e


_FILLER_WORDS = frozenset("a an and do for in is my not of on or the to".split())
_MAX_QUERY_WORDS = 6


def _meaningful_words(query: str) -> List[str]:
    """The distinct words of *query* worth searching for one at a time."""
    words = dict.fromkeys(query.casefold().replace("_", " ").split())
    return [w for w in words if len(w) > 2 and w not in _FILLER_WORDS][
        :_MAX_QUERY_WORDS
    ]


def _no_action(address: str, action: str, resource: Resource) -> NotSupported:
    actions = ", ".join(resource.actions) or "none"
    if not action:
        return NotSupported(
            f'An act needs "action" (a property is changed with set). '
            f"Actions on {address}: {actions}."
        )
    return NotSupported(f"{address} has no action {action!r}. Actions: {actions}.")


def _level_rank(level: Level) -> int:
    return (Level.OFF, Level.SYSTEM, Level.APPS).index(level)


def approval_key(verb: str, args: Optional[Dict[str, Any]]) -> str:
    """One call's identity, so an approval for it cannot be spent on another."""
    verb = str(verb).removeprefix("pc_")
    args = args if isinstance(args, dict) else {}
    kept = {str(k): str(v) for k, v in args.items() if not str(k).startswith("_")}
    return f"{verb}:{json.dumps(kept, sort_keys=True)}"


@dataclass(eq=False)
class _BatchApproval:
    """A pending approval is claimed once by a matching batch invocation."""

    pending_tag: Optional[str] = None
    recorded: set[int] = field(default_factory=set)


class Computer:
    """The PC, as a set of resources the caller can find, read and change."""

    def __init__(
        self,
        providers: Sequence[Provider],
        *,
        gate: Optional[Gate] = None,
        journal: Optional[Journal] = None,
        cancelled: Callable[[], bool] = lambda: False,
        look_fn: Optional[Callable[[bytes, str], str]] = None,
        verify_seconds: float = VERIFY_SECONDS,
        before_change: Optional[Callable[[], Callable[[], None]]] = None,
    ) -> None:
        """Build the engine.

        Args:
            providers: Tried in order for each kind, so list API providers
                before the ones that operate an app's own controls.
            gate: Capability level and app grants. A fresh gate is off.
            journal: Where changes are recorded for undo.
            cancelled: Returns True once the user has stopped the task.
            look_fn: ``(jpeg_bytes, question) -> answer`` from a vision model.
            verify_seconds: How long a change gets to show up when read back.
        """
        self.gate = gate or Gate()
        self.journal = journal or Journal()
        self._cancelled = cancelled
        self._before_change = before_change or (lambda: self._check_cancelled)
        self._look_fn = look_fn
        self._verify_seconds = verify_seconds
        self._by_kind: Dict[str, List[Provider]] = {}
        self._providers: List[Provider] = []
        self.unavailable: List[str] = []
        for provider in providers:
            try:
                ok = provider.available()
            except (
                Exception
            ) as e:  # noqa: BLE001 — a broken probe withdraws the provider, loudly
                logger.warning(
                    "Computer-use provider %s failed its probe: %s",
                    type(provider).__name__,
                    e,
                )
                ok = False
            if not ok:
                self.unavailable.append(type(provider).__name__)
                continue
            # Lets a provider skip an ungranted app's window before reading it.
            provider.visible_to = lambda app: self.gate.tier(app) is not None
            self._providers.append(provider)
            for kind in provider.kinds:
                self._by_kind.setdefault(kind, []).append(provider)
        self._saved: Dict[str, Tuple[str, Dict[int, Any], int]] = {}
        self._approved: List[Tuple[str, int, float, Optional[_BatchApproval]]] = []
        self._lock = threading.Lock()
        self._empty_finds = 0
        # One change at a time: read-old, set and read-back must not interleave.
        self._change_lock = threading.RLock()

    # -- plumbing ------------------------------------------------------------

    def kinds(self) -> List[str]:
        return sorted(self._by_kind)

    def _check_cancelled(self) -> None:
        if self._cancelled():
            raise Cancelled()

    def _providers_for(self, kind: str) -> List[Provider]:
        providers = self._by_kind.get(kind)
        if not providers:
            raise NotSupported(
                f"There is no resource kind {kind!r} on this PC. "
                f"Kinds: {', '.join(self.kinds())}."
            )
        return providers

    def _enter(self, kind: Optional[str] = None) -> List[Provider]:
        """Stop and permission checks that come before any provider is asked anything."""
        self._check_cancelled()
        self.gate.require(Level.SYSTEM)
        if kind is None:
            return []
        providers = self._providers_for(kind)
        lowest = min((p.level for p in providers), key=_level_rank)
        self.gate.require(lowest if lowest is not Level.OFF else Level.SYSTEM)
        return providers

    def _resolve(self, address: str) -> Tuple[Provider, Resource]:
        try:
            kind, _ = split_address(address)
        except ValueError as e:
            self._enter()
            raise NotFound(str(address), str(e)) from e
        last: Optional[ComputerError] = None
        for provider in self._enter(kind):
            if not self.gate.level().allows(provider.level):
                continue
            try:
                return provider, provider.describe(address)
            except ComputerError as e:
                last = e
        if last is None:
            self.gate.require(Level.APPS)
        raise last or NotFound(address)

    def _lookup(self, address: str) -> Provider:
        """The provider for *address*, without a permission check.

        Only for deciding how risky a call is. The answer is a risk level,
        never the resource, so nothing is revealed while computer use is off.
        """
        kind, _ = split_address(address)
        last: Optional[ComputerError] = None
        for provider in self._providers_for(kind):
            try:
                provider.describe(address)
                return provider
            except ComputerError as e:
                last = e
        raise last or NotFound(address)

    def _never(self, provider: Provider, address: str) -> Optional[str]:
        """The app key when *address* belongs to an app GAIA never touches."""
        app = provider.app_of(address)
        return app_key(app) if app and tier_of(app) == TIER_NEVER else None

    def _authorize(
        self, provider: Provider, address: str, *, acting: bool, typing: bool = False
    ) -> None:
        self.gate.require(provider.level)
        if provider.level is Level.APPS:
            self.gate.require_app(
                provider.app_of(address), acting=acting, typing=typing
            )
        elif acting:
            # A system-level provider (the window list) must still never close,
            # move or focus a password manager or a security prompt.
            app = self._never(provider, address)
            if app:
                raise AppNotGranted(app, "GAIA never controls this kind of app")
            if provider.app_bound and not provider.app_of(address):
                raise AppNotGranted(
                    "unknown", "the app behind it could not be identified"
                )

    def _granted(self, provider: Provider, address: str) -> bool:
        app = provider.app_of(address)
        return bool(app) and self.gate.tier(app) is not None

    def _visible(self, provider: Provider, resource: Resource) -> Resource:
        """What the caller may see of *resource*.

        An app GAIA never touches shows only what is marked public. Any other
        app's own content (a window title) shows only once the user granted it.
        """
        app = self._never(provider, resource.address)
        if app:
            props = {
                k: v for k, v in resource.properties.items() if k in resource.public
            }
            return Resource(
                resource.address,
                app,
                props,
                [],
                [],
                "GAIA does not read or control this app.",
                public=list(resource.public),
            )
        if resource.content and not self._granted(provider, resource.address):
            owner = provider.app_of(resource.address)
            props = {
                k: v
                for k, v in resource.properties.items()
                if k not in resource.content
            }
            return Resource(
                resource.address,
                app_key(owner) if owner else "",
                props,
                list(resource.settable),
                list(resource.actions),
                resource.note,
                content=list(resource.content),
                public=list(resource.public),
            )
        return resource

    def _readable(self, provider: Provider, resource: Resource, name: str) -> None:
        """Refuse a property the caller may not see."""
        app = self._never(provider, resource.address)
        if app and name not in resource.public:
            raise AppNotGranted(app, "GAIA does not read this app")
        if name in resource.content and not self._granted(provider, resource.address):
            raise AppNotGranted(
                provider.app_of(resource.address) or "unknown",
                "its content is shown only after the user grants the app",
                askable=True,
            )

    @staticmethod
    def _still_matches(resource: Resource, query: str) -> bool:
        """Whether *query* matches what is left of a resource after stripping.

        A search must not succeed by matching text the caller is not shown.
        """
        hay = (
            " ".join(
                [
                    resource.address,
                    resource.name,
                    *(str(v) for v in resource.properties.values()),
                ]
            )
            .casefold()
            .replace("_", " ")
        )
        return all(word in hay for word in query.casefold().replace("_", " ").split())

    def _hands_off(self, provider: Provider, address: str) -> bool:
        """Whether a restore must leave this resource exactly where it is."""
        if self._never(provider, address):
            return True
        return provider.app_bound and not provider.app_of(address)

    def _action_risk(self, provider: Provider, address: str, spec: ActionSpec) -> Risk:
        # Replacing a Settings search query changes only the suggestion list.
        # Keep the app grant, input checks and password/irreversible refusals.
        if (
            spec.name == "type"
            and spec.typing
            and spec.search_only
            and spec.risk in (Risk.REVERSIBLE, Risk.UNRESTORABLE)
            and provider.app_of(address) == "systemsettings"
        ):
            return Risk.REVERSIBLE
        # Only the Windows Settings sidebar provider attests to a matched
        # navigation item. Regular clicks and setting edits retain the floor.
        if (
            spec.name == "click"
            and spec.navigation_only
            and not spec.typing
            and spec.risk is Risk.REVERSIBLE
            and provider.app_of(address) == "systemsettings"
        ):
            return spec.risk
        # A wheel step on a verified viewport changes no system setting.
        # The app grant and normal input checks still apply.
        if (
            spec.name == "scroll"
            and spec.viewport_only
            and not spec.typing
            and spec.risk is Risk.REVERSIBLE
        ):
            return spec.risk
        return self._risk_floor(provider, address, spec.risk)

    def _risk_floor(self, provider: Provider, address: str, risk: Risk) -> Risk:
        """Raise *risk* for changes to apps such as system settings."""
        app = provider.app_of(address)
        if app and tier_of(app) == TIER_CONFIRM and risk.rank < Risk.CONSEQUENTIAL.rank:
            return Risk.CONSEQUENTIAL
        return risk

    # -- a person's approval -------------------------------------------------

    def approve_once(self, verb: str, args: Optional[Dict[str, Any]]) -> None:
        """Record that a person approved exactly this call.

        The host calls this only after its own prompt returned yes. The
        approval is spent by the next matching call and cannot be reused.
        """
        key = self._approval_key(verb, args)
        with self._lock:
            self._approved.append((key, self.gate.epoch, time.monotonic(), None))

    def _approval_key(self, verb: str, args: Optional[Dict[str, Any]]) -> str:
        verb = str(verb).removeprefix("pc_")
        args = dict(args) if isinstance(args, dict) else {}
        if verb == "set":
            args["value"] = self._canonical(
                str(args.get("address", "")),
                str(args.get("property", "")),
                args.get("value"),
            )
        elif verb == "restore":
            args = self._restore_call(str(args.get("handle") or "last").strip())
        if verb in ("set", "act"):
            args["identity"] = self._identity(str(args.get("address", "")))
        return approval_key(verb, args)

    def _identity(self, address: str) -> str:
        """What is at *address* now, so an approval cannot outlive a reused address."""
        try:
            return str(self._lookup(address).identity(address))
        except (ComputerError, ValueError):
            return ""

    def clear_approvals(self) -> None:
        """Forget every approval that has not been spent."""
        with self._lock:
            self._approved.clear()

    def _canonical(self, address: str, name: str, value: Any) -> Any:
        """*value* as ``set`` will send it: the matching allowed value when there is one."""
        try:
            spec = self._lookup(address).property_spec(address, name)
        except (ComputerError, ValueError):
            return value
        match = [v for v in (spec.values if spec else ()) if same_value(value, v)]
        return match[0] if match else value

    def _restore_call(self, handle: str) -> Dict[str, Any]:
        """A restore's identity: the handle and exactly which changes it would undo."""
        try:
            _, _, entries = self._restore_plan(handle)
        except ComputerError:
            entries = []
        return self._restore_args(handle, entries)

    @staticmethod
    def _restore_args(handle: str, entries: Sequence[Entry]) -> Dict[str, Any]:
        return {"handle": handle, "undoes": ",".join(str(e.seq) for e in entries)}

    def approve_call(self, tool_name: str, tool_args: Optional[Dict[str, Any]]) -> None:
        """Record a person's approval for one tool call, as the tool will make it.

        Hosts call this, with the tool's own name and arguments, only after
        their prompt for that exact call returned yes.
        """
        args = tool_args if isinstance(tool_args, dict) else {}
        verb = str(tool_name).removeprefix("pc_")
        if verb == "batch":
            # Validate and bind every target before publishing any approval.
            steps, verbs = self._validated_batch(args.get("steps"))
            epoch, now = self.gate.epoch, time.monotonic()
            batch = _BatchApproval(self._batch_tag(steps))
            keys = [
                self._tool_key(action, step)
                for action, step in zip(verbs, steps)
                if self.needs_person(action, step)
            ]
            with self._lock:
                self._approved.extend((key, epoch, now, batch) for key in keys if key)
            return
        key = self._tool_key(verb, args)
        if key:
            with self._lock:
                self._approved.append((key, self.gate.epoch, time.monotonic(), None))

    def _tool_key(self, verb: str, args: Dict[str, Any]) -> Optional[str]:
        """Bind the tool's argument names and defaults to the engine call."""
        address = str(args.get("address", ""))
        if verb == "set":
            call = {
                "address": address,
                "property": str(args.get("property", "")),
                "value": args.get("value"),
            }
        elif verb == "act":
            call = {"address": address, "action": str(args.get("action", ""))}
            if args.get("value"):
                call["value"] = args["value"]
        elif verb == "restore":
            call = {"handle": args.get("handle")}
        else:
            return None
        return self._approval_key(verb, call)

    @staticmethod
    def _batch_tag(steps: Any) -> str:
        return "batch:" + json.dumps(steps, sort_keys=True, default=str)

    def _claim_batch(self, steps: List[Any]) -> _BatchApproval:
        tag = self._batch_tag(steps)
        with self._lock:
            self._expire_approvals()
            for _, _, _, batch in self._approved:
                if batch is not None and batch.pending_tag == tag:
                    batch.pending_tag = None
                    return batch
        # Unapproved batches may still run reversible steps, but may never
        # borrow a standalone approval or another invocation's remaining steps.
        return _BatchApproval()

    def _expire_approvals(self) -> None:
        epoch, now = self.gate.epoch, time.monotonic()
        self._approved = [
            a
            for a in self._approved
            if a[1] == epoch and now - a[2] <= APPROVAL_SECONDS
        ]

    def _record_change(self, entry: Entry, batch: Optional[_BatchApproval]) -> None:
        # Other tasks can write to this journal between two steps.
        seq = self.journal.record(entry)
        if batch is not None:
            batch.recorded.add(seq)

    def _spend_approval(
        self,
        verb: str,
        args: Dict[str, Any],
        risk: Risk,
        what: str,
        batch: Optional[_BatchApproval],
    ) -> None:
        if risk not in NEEDS_PERSON:
            return
        key = approval_key(verb, args)
        with self._lock:
            self._expire_approvals()
            for approval in self._approved:
                if approval[3] is batch and approval[0] == key:
                    self._approved.remove(approval)
                    return
        raise ApprovalNeeded(what, risk.value)

    # -- reading -------------------------------------------------------------

    def _search(
        self, providers: List[Provider], kind: str, query: str
    ) -> Tuple[List[Resource], set]:
        """What the caller may see of *kind* matching *query*, and the apps left out."""
        found: List[Resource] = []
        seen: set = set()
        ungranted: set = set()
        for provider in providers:
            if not self.gate.level().allows(provider.level):
                continue
            for resource in provider.find(kind, query):
                if resource.address in seen:
                    continue
                if provider.level is Level.APPS:
                    app = provider.app_of(resource.address)
                    if not app or self.gate.tier(app) is None:
                        if app and tier_of(app) != TIER_NEVER:
                            ungranted.add(app)
                        continue
                shown = self._visible(provider, resource)
                if (
                    query
                    and shown is not resource
                    and not self._still_matches(shown, query)
                ):
                    continue  # matched only on text the caller is not shown
                seen.add(resource.address)
                found.append(shown)
        return found, ungranted

    def _closest(
        self, providers: List[Provider], kind: str, words: List[str]
    ) -> Tuple[List[Resource], set]:
        """Resources matching at least one of *words*, most words first.

        Each word goes through the same search as a whole query, so a word
        counts only where the caller is shown the text it matched.
        """
        hits: Dict[str, List[Any]] = {}
        ungranted: set = set()
        for word in words:
            found, missing = self._search(providers, kind, word)
            ungranted |= missing
            for resource in found:
                hits.setdefault(resource.address, [resource, 0])[1] += 1
        ranked = sorted(hits.values(), key=lambda hit: -hit[1])
        return [hit[0] for hit in ranked], ungranted

    def find(
        self,
        kind: str,
        query: str = "",
        limit: Any = DEFAULT_LIMIT,
        offset: Any = 0,
        *,
        closest_matches: bool = True,
    ) -> Dict[str, Any]:
        """Search resources of one kind.

        Returns at most *limit* results and says how many there are in all, so
        a long list is paged on purpose and never cut silently.
        """
        kind = str(kind or "").strip().lower()
        query = str(query or "").strip()
        limit = int(_number(limit, "limit", DEFAULT_LIMIT)) or DEFAULT_LIMIT
        # The desktop worker requests one scoped tab snapshot. Public search
        # keeps its normal page size, including requests for all controls.
        strip = (
            kind == "control"
            and not closest_matches
            and query.casefold().endswith(" tabs")
        )
        limit = max(1, min(limit, MAX_TAB_ITEMS if strip else MAX_LIMIT))
        offset = max(0, int(_number(offset, "offset", 0)))
        providers = self._enter(kind)
        found, ungranted = self._search(providers, kind, query)
        if not found and not ungranted:
            # Nothing a lower level may see; say so if a higher level exists.
            highest = max((p.level for p in providers), key=_level_rank)
            if not self.gate.level().allows(highest):
                self.gate.require(highest)
        closest = False
        words = _meaningful_words(query)
        if closest_matches and not found and not ungranted and len(words) > 1:
            found, ungranted = self._closest(providers, kind, words)
            closest = bool(found)
        page = found[offset : offset + limit]
        out: Dict[str, Any] = {
            "results": [r.to_dict() for r in page],
            "total": len(found),
        }
        if offset + len(page) < len(found):
            out["more"] = (
                f"{len(found) - offset - len(page)} more; narrow the query or "
                f"call again with offset={offset + len(page)}"
            )
        if ungranted:
            out["not_granted"] = (
                "The user has not granted these apps this session: "
                f"{', '.join(sorted(ungranted))}. "
                "Their contents are hidden until the user allows them. " + ASK_FOR_APP
            )
        if closest:
            out["note"] = (
                f"Nothing of kind {kind!r} matches every word of {query!r}. "
                "These are the closest; one or two words work best."
            )
        elif not found and not ungranted:
            out["note"] = (
                f"Nothing of kind {kind!r} matches {query!r}."
                if query
                else f"No {kind} found."
            )
            # An empty control query targets the foreground window. Never
            # broaden a scoped lookup just to suggest names after a miss.
            if query and closest_matches:
                out["note"] += self._what_exists(providers, kind)
        if not ungranted:
            # Asking for an app is the way on from a hidden one, not a wrong guess.
            with self._lock:
                self._empty_finds = 0 if found else self._empty_finds + 1
                stuck = self._empty_finds >= EMPTY_FINDS_BEFORE_STOP
            if stuck:
                out["note"] = out.get("note", "") + " " + STOP_SEARCHING
        return out

    def _what_exists(self, providers: List[Provider], kind: str) -> str:
        """The names a miss could have picked from: what an empty query lists."""
        listed, _ = self._search(providers, kind, "")
        names = [r.name or r.address for r in listed]
        if not names:
            return f" There is no {kind} here to choose from."
        shown = ", ".join(names[:NAMES_IN_A_MISS])
        more = len(names) - NAMES_IN_A_MISS
        return (
            f" The {kind} names here are: {shown}"
            + (f", and {more} more" if more > 0 else "")
            + ". Pick one of these instead of guessing another word."
        )

    def get(self, address: str, name: str = "") -> Dict[str, Any]:
        """Read one property, or every property when *name* is empty."""
        provider, resource = self._resolve(address)
        self._authorize(provider, address, acting=False)
        if not name:
            return self._visible(provider, resource).to_dict()
        self._readable(provider, resource, name)
        if (
            name not in resource.properties
            and provider.property_spec(address, name) is None
        ):
            raise NotSupported(
                f"{address} has no property {name!r}. It has: "
                f"{', '.join(sorted(resource.properties)) or 'none'}."
            )
        return {
            "address": address,
            "property": name,
            "value": provider.get(address, name),
        }

    def wait(
        self, address: str, name: str, equals: Any, timeout: Any = 30.0
    ) -> Dict[str, Any]:
        """Wait until a property reads *equals*, or *timeout* seconds pass."""
        provider, resource = self._resolve(address)
        self._authorize(provider, address, acting=False)
        self._readable(provider, resource, name)
        timeout = max(0.0, min(_number(timeout, "timeout", 30.0), 300.0))
        start = time.monotonic()
        delay = 0.05
        while True:
            self._check_cancelled()
            value = provider.get(address, name)
            waited = time.monotonic() - start
            if same_value(value, equals):
                return {"met": True, "value": value, "waited_s": round(waited, 2)}
            if waited >= timeout:
                return {"met": False, "value": value, "waited_s": round(waited, 2)}
            time.sleep(min(delay, max(0.0, timeout - waited)))
            delay = min(delay * 1.5, 0.5)

    def look(self, address: str, question: str = "") -> Dict[str, Any]:
        """Screenshot a window or screen and ask the vision model about it."""
        provider, _ = self._resolve(address)
        # Seeing inside a window is app content whoever provides the window,
        # so it always needs the apps level and a grant for that app.
        self.gate.require_app(provider.app_of(address), acting=False)
        capture = getattr(provider, "capture_image", None)
        if capture is None:
            raise NotSupported(
                f"{address} cannot be looked at; try a window or screen address."
            )
        if self._look_fn is None:
            raise NotSupported(
                "No vision model is available to read the screen. Use pc_find with "
                "kind 'control' to read the window's controls as text instead."
            )
        image = capture(address)
        answer = self._look_fn(image, question or "Describe what this window shows.")
        return {"address": address, "answer": answer}

    # -- changing ------------------------------------------------------------

    def _read_back(
        self, provider: Provider, address: str, name: str, expected: Any
    ) -> Any:
        deadline = time.monotonic() + self._verify_seconds
        delay = 0.02
        while True:
            value = provider.get(address, name)
            if same_value(value, expected) or time.monotonic() >= deadline:
                return value
            self._check_cancelled()
            time.sleep(delay)
            delay = min(delay * 2, 0.25)

    def _set_risk(self, provider: Provider, address: str, name: str) -> Risk:
        spec = provider.property_spec(address, name)
        if spec is None:
            return Risk.CONSEQUENTIAL
        risk = spec.risk
        if not spec.restorable and risk.rank < Risk.UNRESTORABLE.rank:
            risk = Risk.UNRESTORABLE
        return self._risk_floor(provider, address, risk)

    def set(
        self,
        address: str,
        name: str,
        value: Any,
        *,
        _undo_of: Optional[Entry] = None,
        _batch: Optional[_BatchApproval] = None,
    ) -> Dict[str, Any]:
        """Change a property, confirm it by reading back, and record the old value."""
        check_input = self._before_change()
        provider, resource = self._resolve(address)
        spec = provider.property_spec(address, name)
        if spec is None or not spec.settable:
            note = f" {resource.note}" if resource.note else ""
            raise NotSupported(
                f"{name!r} cannot be set on {address}. Settable: "
                f"{', '.join(resource.settable) or 'nothing'}.{note}"
            )
        if spec.risk is Risk.REFUSED:
            raise Refused(
                f"GAIA does not change {name!r} on {address}. {spec.description}".strip()
            )
        self._authorize(provider, address, acting=True, typing=spec.typing)
        if spec.values:
            match = [v for v in spec.values if same_value(value, v)]
            if not match:
                raise NotSupported(
                    f"{value!r} is not a value of {name!r} on {address}. "
                    f"Values: {', '.join(str(v) for v in spec.values)}."
                )
            value = match[0]
        identity = str(provider.identity(address))
        if _undo_of is not None and identity != _undo_of.target_identity:
            raise Refused("The original target changed. The new target was left alone.")
        if _undo_of is None:
            self._spend_approval(
                "set",
                {
                    "address": address,
                    "property": name,
                    "value": value,
                    "identity": identity,
                },
                self._set_risk(provider, address, name),
                f"Changing {name!r} on {address}",
                _batch,
            )
        shown = (
            (lambda v: f"<text, {len(str(v))} chars>") if spec.typing else (lambda v: v)
        )
        with self._change_lock, provider.bind_target(address, identity):
            old = provider.get(address, name)
            if _undo_of is not None and not same_value(old, _undo_of.new):
                raise Refused(
                    f"{address} {name} changed since GAIA set it. "
                    "The newer value was left alone."
                )
            # The read or another operation holding the lock may have blocked.
            self._authorize(provider, address, acting=True, typing=spec.typing)
            check_input()
            entry = Entry(
                "undo" if _undo_of is not None else "set",
                address,
                name,
                shown(old),
                None,
                confirmed=False,
                restorable=spec.restorable and not spec.typing,
                target_identity=identity,
            )
            try:
                expected = provider.set(address, name, value)
                expected = value if expected is None else expected
                now = self._read_back(provider, address, name, expected)
                entry.new = shown(now)
                entry.confirmed = same_value(now, expected)
            finally:
                # Sent is sent: the record exists even if stop arrived mid-check.
                if not spec.typing:
                    entry.old = old
                self._record_change(entry, _batch)
        if not entry.confirmed:
            raise NotConfirmed(address, name, shown(expected), shown(now))
        out: Dict[str, Any] = {
            "confirmed": True,
            "address": address,
            "property": name,
            "was": shown(old),
            "now": shown(now),
        }
        if not spec.restorable:
            out["note"] = "The previous state cannot be restored automatically."
        return out

    def act(
        self,
        address: str,
        action: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        expected_toggle: Optional[str] = None,
        _batch: Optional[_BatchApproval] = None,
    ) -> Dict[str, Any]:
        """Perform an action and report whether its effect was confirmed."""
        check_input = self._before_change()
        args = dict(args) if isinstance(args, dict) else {}
        provider, resource = self._resolve(address)
        spec = provider.action_spec(address, action)
        if spec is None:
            raise _no_action(address, action, resource)
        if spec.risk is Risk.REFUSED:
            raise Refused(
                f"GAIA does not {action} {address}. {spec.description}".strip()
            )
        # A verified wheel direction is not text passed to the application.
        # Keep other strings (including extra arguments) behind the typing gate.
        wheel = (
            action == "scroll"
            and spec.viewport_only
            and args in ({"value": "up"}, {"value": "down"})
        )
        typing = spec.typing or (
            not wheel
            and provider.level is Level.APPS
            and any(isinstance(v, str) and v for v in args.values())
        )
        self._authorize(provider, address, acting=True, typing=typing)
        self._spend_approval(
            "act",
            {
                # Empty arguments carry no meaning, so they do not change which
                # call an approval covers.
                **{k: v for k, v in args.items() if v not in ("", None)},
                "address": address,
                "action": action,
                "identity": str(provider.identity(address)),
            },
            self._action_risk(provider, address, spec),
            f"{action} on {address}",
            _batch,
        )
        with self._change_lock:
            if expected_toggle is not None and not same_value(
                provider.get(address, "value"), expected_toggle
            ):
                raise Refused("The switch changed since it was found. Read it again.")
            self._authorize(provider, address, acting=True, typing=typing)
            check_input()
            entry = Entry("act", address, action, None, None, False, restorable=False)
            try:
                result = dict(provider.act(address, action, args) or {})
                entry.confirmed = bool(result.get("confirmed", False))
                # Visible neighbouring records help plan the next step. They
                # are observations, not part of the persisted action.
                entry.new = (
                    "<typed text>"
                    if typing
                    else {k: v for k, v in result.items() if k != "aligned_rows"}
                )
            finally:
                self._record_change(entry, _batch)
        if not entry.confirmed:
            raise NotConfirmed(
                address, action, "done", result.get("detail", "not confirmed")
            )
        return {
            "confirmed": True,
            "address": address,
            "action": action,
            **{k: v for k, v in result.items() if k != "confirmed"},
        }

    def app_for(self, address: str) -> Optional[str]:
        """The app key a resource belongs to, or None when it is not app-bound.

        For keying a host's "always allow" on something stable: window handles
        and control numbers are reused, the app they belong to is not.
        """
        try:
            app = self._lookup(str(address)).app_of(str(address))
        except (ComputerError, ValueError):
            return None
        return app_key(app) if app else None

    def check(self, verb: str, args: Optional[Dict[str, Any]] = None) -> None:
        """Raise what a call would be refused for, without doing it.

        Covers the level, the app grant, the address, and whether the property
        or action exists and may be used. It does not ask for or spend a
        person's approval. Hosts use it to fail early with the real reason.
        """
        args = args if isinstance(args, dict) else {}
        verb = str(verb).removeprefix("pc_")
        if verb in ("find", "save", "restore", "batch"):
            self._enter()
            return
        address = str(args.get("address", ""))
        provider, resource = self._resolve(address)
        if verb == "look":
            self.gate.require_app(provider.app_of(address), acting=False)
        elif verb == "set":
            name = str(args.get("property", ""))
            spec = provider.property_spec(address, name)
            if spec is None or not spec.settable:
                note = f" {resource.note}" if resource.note else ""
                raise NotSupported(
                    f"{name!r} cannot be set on {address}. Settable: "
                    f"{', '.join(resource.settable) or 'nothing'}.{note}"
                )
            if spec.risk is Risk.REFUSED:
                raise Refused(
                    f"GAIA does not change {name!r} on {address}. {spec.description}".strip()
                )
            self._authorize(provider, address, acting=True, typing=spec.typing)
        elif verb == "act":
            action = str(args.get("action", ""))
            spec = provider.action_spec(address, action)
            if spec is None:
                raise _no_action(address, action, resource)
            if spec.risk is Risk.REFUSED:
                raise Refused(
                    f"GAIA does not {action} {address}. {spec.description}".strip()
                )
            self._authorize(
                provider,
                address,
                acting=True,
                typing=spec.typing or bool(args.get("value")),
            )
        else:
            self._authorize(provider, address, acting=False)

    # -- several steps in one call ------------------------------------------

    @staticmethod
    def _step_verb(step: Any) -> str:
        verb = (
            str(step.get("do", "")).removeprefix("pc_")
            if isinstance(step, dict)
            else ""
        )
        if verb not in BATCH_VERBS:
            raise NotSupported(
                f"Each step needs \"do\" set to one of: {', '.join(BATCH_VERBS)}."
            )
        # Validate the entire sequence before the first change. A wait is
        # a condition on a resource, never a generic delay.
        if verb == "wait" and (
            not step.get("address")
            or not step.get("property")
            or step.get("equals") is None
        ):
            raise NotSupported(
                "A wait step needs address, property and equals. "
                "Use timeout_seconds to limit how long to wait for that condition."
            )
        return verb

    @staticmethod
    def _fill(step: Dict[str, Any], outputs: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Replace ``"$2.handle"`` with that field of step 2's result."""
        filled = {}
        for key, value in step.items():
            if isinstance(value, str) and value.startswith("$"):
                if key != "handle":
                    raise NotSupported(
                        f"Only a restore's handle may refer to an earlier step, not {key!r}. "
                        "Look the address up first, then send the batch."
                    )
                number, _, field_name = value[1:].partition(".")
                if not number.isascii() or not number.isdecimal() or not field_name:
                    raise NotSupported(
                        f"{value!r} is not a step reference like $1.handle."
                    )
                index = int(number) - 1
                if (
                    index < 0
                    or index >= len(outputs)
                    or field_name not in outputs[index]
                ):
                    raise NotSupported(
                        f"{value!r} refers to a result that does not exist yet."
                    )
                value = outputs[index][field_name]
            filled[key] = value
        return filled

    def _run_step(
        self,
        verb: str,
        step: Dict[str, Any],
        batch: _BatchApproval,
    ) -> Dict[str, Any]:
        address = str(step.get("address", ""))
        name = str(step.get("property", ""))
        if verb == "find":
            return self.find(
                step.get("kind", ""),
                step.get("query", ""),
                step.get("limit"),
                step.get("offset"),
            )
        if verb == "get":
            return self.get(address, name)
        if verb == "set":
            return self.set(address, name, step.get("value"), _batch=batch)
        if verb == "act":
            value = step.get("value")
            return self.act(
                address,
                str(step.get("action", "")),
                {"value": value} if value else {},
                _batch=batch,
            )
        if verb == "wait":
            return self.wait(
                address, name, step.get("equals"), step.get("timeout_seconds", 30.0)
            )
        if verb == "save":
            return self.save(step.get("scope", "layout"))
        return self.restore(step.get("handle", "last"), _batch=batch)

    def batch(self, steps: Any) -> Dict[str, Any]:
        """Run several steps in order, stopping at the first that fails.

        Each step is ``{"do": verb, ...that verb's arguments}``. A later step may
        use an earlier result with ``"$N.field"``, e.g. ``"$1.handle"``. Every
        step goes through the same checks, confirmation and journal as a single
        call; a batch is only fewer round trips, never fewer safeguards.
        """
        steps, verbs = self._validated_batch(steps)
        outputs: List[Dict[str, Any]] = []
        results: List[Dict[str, Any]] = []
        batch = self._claim_batch(steps)
        try:
            self._enter()
            return self._run_batch(steps, verbs, outputs, results, batch)
        finally:
            with self._lock:
                self._approved = [a for a in self._approved if a[3] is not batch]

    def _validated_batch(self, steps: Any) -> Tuple[List[Dict[str, Any]], List[str]]:
        if not isinstance(steps, list) or not steps:
            raise NotSupported("steps must be a non-empty list of steps.")
        if len(steps) > MAX_STEPS:
            raise NotSupported(f"A batch may carry at most {MAX_STEPS} steps.")
        steps = deepcopy(steps)
        verbs = [self._step_verb(step) for step in steps]
        for number, step in enumerate(steps, 1):
            if self._refers_back(step) and not self._is_own_restore(step, steps):
                raise NotSupported(
                    f"Step {number} refers to an earlier result. Only a restore of a "
                    "save made in this batch may do that; split the rest into two calls."
                )
        return steps, verbs

    def _run_batch(
        self,
        steps: List[Any],
        verbs: List[str],
        outputs: List[Dict[str, Any]],
        results: List[Dict[str, Any]],
        batch: _BatchApproval,
    ) -> Dict[str, Any]:
        deadline = time.monotonic() + BATCH_SECONDS
        for number, (verb, step) in enumerate(zip(verbs, steps), 1):
            self._check_cancelled()
            try:
                if time.monotonic() > deadline:
                    raise NotSupported(
                        f"The batch ran out of time ({BATCH_SECONDS:.0f} s)."
                    )
                call = self._fill(step, outputs)
                if verb == "wait":
                    left = max(0.0, deadline - time.monotonic())
                    call["timeout_seconds"] = min(
                        _number(call.get("timeout_seconds"), "timeout_seconds", 30.0),
                        left,
                    )
                out = self._run_step(verb, call, batch)
            except Cancelled:
                raise
            except ComputerError as e:
                out = {"error": str(e)}
            # Standalone waits and restores report a negative result as data.
            # A later step may depend on that condition, so keep the evidence
            # but stop before executing the next operation.
            if "error" not in out:
                if verb == "wait" and out.get("met") is not True:
                    out = {
                        **out,
                        "error": "The wait timed out before the condition was met.",
                    }
                elif verb == "restore" and out.get("confirmed") is not True:
                    out = {**out, "error": "The restore was not fully confirmed."}
            results.append({"step": number, "do": verb, **out})
            if "error" in out:
                if verb == "wait" and out.get("met") is False:
                    note = f"Step {number} timed out. The condition was not met."
                else:
                    note = f"Step {number} failed. Check its effect before retrying."
                if number < len(steps):
                    note += f" The remaining {len(steps) - number} step(s) did not run."
                return {
                    "completed": number - 1,
                    "of": len(steps),
                    "stopped_at": number,
                    "results": results,
                    "note": note,
                }
            outputs.append(out)
        return {"completed": len(steps), "of": len(steps), "results": results}

    # -- save and restore ----------------------------------------------------

    def _layout_kinds(self) -> set:
        return {
            kind
            for p in self._providers
            if "layout" in p.scopes
            for kind in (p.layout_kinds or p.kinds)
        }

    def save(self, scope: str = "layout") -> Dict[str, Any]:
        """Capture state so it can be put back: the window layout, settings, or both."""
        self._enter()
        scope = str(scope or "layout").strip().lower()
        if scope not in SCOPES:
            raise NotSupported(f"Unknown scope {scope!r}. Scopes: {', '.join(SCOPES)}.")
        states: Dict[int, Any] = {}
        captured: List[str] = []
        if scope in ("layout", "all"):
            for index, provider in enumerate(self._providers):
                if "layout" in provider.scopes and self.gate.level().allows(
                    provider.level
                ):
                    states[index] = provider.capture("layout")
            if states:
                captured.append("window layout")
            elif scope == "layout":
                raise NotSupported("Nothing on this PC can capture the window layout.")
        if scope in ("settings", "all"):
            captured.append("settings changed from now on")
        with self._lock:
            handle = f"saved:{len(self._saved) + 1}"
            self._saved[handle] = (scope, states, self.journal.mark())
        return {"handle": handle, "scope": scope, "captured": captured}

    def _undo(self, entries: Sequence[Entry]) -> Tuple[List[str], List[str]]:
        """Undo *entries* newest first. Returns (restored, not restored)."""
        restored: List[str] = []
        failed: List[str] = []
        for entry in entries:
            label = f"{entry.address} {entry.name}"
            with self._lock:
                if not entry.open:
                    continue
                if not entry.undoable:
                    entry.dismissed = True
                    failed.append(f"{label}: cannot be undone automatically")
                    continue
                entry.undone = (
                    True  # claimed before the set, so two undos cannot both run it
                )
            try:
                self.set(entry.address, entry.name, entry.old, _undo_of=entry)
                restored.append(f"{label} -> {entry.old!r}")
            except Cancelled:
                entry.undone = False
                raise
            except ComputerError as e:
                entry.undone = False  # still pending: the failure may be temporary
                failed.append(f"{label}: {e}")
        return restored, failed

    def _restore_plan(self, handle: str) -> Tuple[str, Dict[int, Any], List[Entry]]:
        """What a restore of *handle* would touch."""
        if handle == "last":
            return "last", {}, self.journal.open_entries()[:1]
        with self._lock:
            saved = self._saved.get(handle)
        if saved is None:
            raise NotFound(handle, "Handles come from pc_save.")
        scope, states, mark = saved
        layout_kinds = self._layout_kinds()
        entries = self.journal.open_entries(mark)
        if scope == "layout":
            entries = []
        elif scope == "settings":
            entries = [
                e for e in entries if e.address.partition(":")[0] not in layout_kinds
            ]
        elif states:
            entries = [
                e for e in entries if e.address.partition(":")[0] not in layout_kinds
            ]
        return scope, states, entries

    def restore(
        self,
        handle: str = "last",
        *,
        _batch: Optional[_BatchApproval] = None,
    ) -> Dict[str, Any]:
        """Put back saved state, or undo the most recent change with ``"last"``."""
        self._enter()
        handle = str(handle or "last").strip()
        _, states, entries = self._restore_plan(handle)
        risk = self._restore_risk(entries)
        if _batch is not None and all(e.seq in _batch.recorded for e in entries):
            # Every change being undone was made, and approved, in this same batch.
            risk = Risk.REVERSIBLE
        self._spend_approval(
            "restore",
            self._restore_args(handle, entries),
            risk,
            f"Restoring {handle}",
            _batch,
        )
        if handle == "last" and not entries:
            return {
                "confirmed": True,
                "restored": [],
                "note": "Nothing to undo: no change GAIA made in this session is "
                "waiting to be put back. Earlier sessions' changes are listed in "
                "the action log and are not undone from here.",
            }
        restored, failed = self._undo(entries)
        focus = ""
        for index, state in states.items():
            check_input = self._before_change()
            provider = self._providers[index]
            self.gate.require(provider.level)
            check_input()
            result = dict(
                provider.restore(
                    "layout", state, skip=lambda a, p=provider: self._hands_off(p, a)
                )
                or {}
            )
            if result.get("confirmed"):
                restored.append("window layout")
            else:
                failed.append(f"window layout: {result.get('detail', 'not confirmed')}")
            failed.extend(str(extra) for extra in result.get("skipped", []))
            if result.get("focus"):
                focus = str(result["focus"])
        if states:
            layout_kinds = self._layout_kinds()
            with self._lock:
                saved = self._saved.get(handle)
            for entry in self.journal.open_entries(saved[2] if saved else 0):
                if (
                    entry.verb == "set"
                    and entry.address.partition(":")[0] in layout_kinds
                ):
                    entry.undone = True
        out: Dict[str, Any] = {
            "confirmed": not failed,
            "restored": restored,
            "not_restored": failed,
        }
        if focus:
            out["focus"] = focus
        if handle == "last" and failed:
            out["note"] = "Call again to undo the change before that one."
        return out

    # -- for the permission prompt -------------------------------------------

    def _restore_risk(self, entries: Sequence[Entry]) -> Risk:
        worst = Risk.REVERSIBLE
        for entry in entries:
            if not entry.undoable:
                continue
            try:
                provider = self._lookup(entry.address)
                risk = self._set_risk(provider, entry.address, entry.name)
            except ComputerError:
                risk = Risk.CONSEQUENTIAL
            # Putting a value back is restorable by definition; what still
            # matters is whether the change itself needs a person or an admin.
            if risk is Risk.UNRESTORABLE:
                risk = Risk.REVERSIBLE
            if risk.rank > worst.rank:
                worst = risk
        return worst

    def classify(self, verb: str, args: Optional[Dict[str, Any]] = None) -> Risk:
        """How risky a call is, decided from the resource, never from the verb's name.

        Fails closed: anything that cannot be classified is consequential.
        """
        args = args if isinstance(args, dict) else {}
        verb = str(verb).removeprefix("pc_")
        if verb in ("find", "get", "wait", "look", "save"):
            return Risk.READ
        if self.gate.level() is Level.OFF:
            # Off means no provider is asked anything, so nothing can be learned.
            return Risk.CONSEQUENTIAL
        if verb == "batch":
            steps = args.get("steps")
            if not isinstance(steps, list) or not steps:
                return Risk.CONSEQUENTIAL
            worst = Risk.READ
            for step in steps:
                if not isinstance(step, dict) or self._refers_back(step):
                    # A step built from an earlier result cannot be judged yet.
                    risk = (
                        Risk.REVERSIBLE
                        if self._is_own_restore(step, steps)
                        else Risk.CONSEQUENTIAL
                    )
                else:
                    risk = self.classify(str(step.get("do", "")), step)
                if risk.rank > worst.rank:
                    worst = risk
            return worst
        try:
            if verb == "restore":
                _, _, entries = self._restore_plan(
                    str(args.get("handle") or "last").strip()
                )
                return self._restore_risk(entries)
            address = str(args.get("address", ""))
            provider = self._lookup(address)
            if verb == "set":
                name = str(args.get("property", args.get("name", "")))
                return self._set_risk(provider, address, name)
            if verb == "act":
                spec = provider.action_spec(address, str(args.get("action", "")))
                if spec is None:
                    return Risk.CONSEQUENTIAL
                return self._action_risk(provider, address, spec)
        except Exception as e:  # noqa: BLE001 — fail closed, see docstring
            logger.debug("classify(%s) could not decide: %s", verb, e)
        return Risk.CONSEQUENTIAL

    @staticmethod
    def _refers_back(step: Dict[str, Any]) -> bool:
        return any(isinstance(v, str) and v.startswith("$") for v in step.values())

    @staticmethod
    def _is_own_restore(step: Any, steps: List[Any]) -> bool:
        """A restore of a save made earlier in the same batch: its changes are
        the batch's own steps, each already judged."""
        if (
            not isinstance(step, dict)
            or str(step.get("do", "")).removeprefix("pc_") != "restore"
        ):
            return False
        ref = str(step.get("handle", ""))
        number = ref[1:].partition(".")[0]
        if (
            not ref.endswith(".handle")
            or not number.isascii()
            or not number.isdecimal()
        ):
            return False
        index = int(number) - 1
        target = steps[index] if 0 <= index < len(steps) else None
        return (
            isinstance(target, dict)
            and str(target.get("do", "")).removeprefix("pc_") == "save"
        )

    def needs_person(self, verb: str, args: Optional[Dict[str, Any]] = None) -> bool:
        """Whether a person must approve this call even when full access is on."""
        return self.classify(verb, args) in NEEDS_PERSON

    def close(self) -> None:
        for provider in self._providers:
            try:
                provider.close()
            except (
                Exception
            ) as e:  # noqa: BLE001 — shutdown continues, but is not silent
                logger.warning("Closing %s failed: %s", type(provider).__name__, e)
