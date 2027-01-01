# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tell the paired user, right away, when someone else acts on a watched repo.

A deterministic poller, not a prompt: every few minutes the bridge asks GitHub
what was opened or commented on since the last check. Anything from an account
the user named as their own, or from a bot, is left for their summary schedule.
Everything else (a third-party developer's new PR, issue or comment) is posted
to the DM immediately, with its link.

No model is involved, so nothing is invented, missed or repeated: each item is
keyed by its GitHub id and reported once. A repo's first check only records
where to start; it never floods the DM with history.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from gaia.automations.github import github_token  # noqa: F401 - re-exported
from gaia.logger import get_logger
from gaia.messaging.discord import state

log = get_logger(__name__)

API = "https://api.github.com"
#: With a token GitHub allows 5000 requests an hour; a check costs 3, plus
#: one for each further page of a busy repo.
POLL_SECONDS_AUTHENTICATED = 120.0
#: Without one it allows 60 an hour; at 3 requests a check, 10 minutes per
#: watched repo stays well under that however many repos are watched.
POLL_SECONDS_ANONYMOUS_PER_REPO = 600.0
#: Consecutive failed checks before the user is told the watch is not working.
FAILURES_BEFORE_ALERT = 3
MAX_WATCHES = 5
MAX_ITEMS_PER_POST = 10
PAGE_SIZE = 100
#: Most items read from one list in a check; past it the user is told.
MAX_FETCHED = 1000
#: A check reads three lists, and none of its items may be forgotten.
_SEEN_KEEP = 3 * MAX_FETCHED


class WatchError(ValueError):
    """A watch request the user can fix; the message says how."""


@dataclass
class Watch:
    repo: str
    own_accounts: List[str] = field(default_factory=list)
    #: ISO time of the last check; GitHub's ``since`` filter starts here.
    since: str = ""
    seen: List[str] = field(default_factory=list)
    last_checked: float = 0.0
    #: Consecutive failed checks, and why the last one failed.
    failures: int = 0
    last_error: str = ""


@dataclass
class Item:
    key: str
    kind: str
    number: int
    title: str
    author: str
    url: str
    excerpt: str = ""


def path():
    return state.discord_dir() / "watches.json"


def load() -> List[Watch]:
    data = state.read_json_or_set_aside(path(), "GitHub watches")
    if data is None:
        return []
    try:
        return [Watch(**w) for w in data.get("watches", [])]
    except TypeError as e:
        raise state.BridgeStateError(
            f"{path()} is not usable: {e}. Delete it to clear your watches."
        ) from e


def save(items: List[Watch]) -> None:
    state.write_json(path(), {"watches": [asdict(w) for w in items]})


def normalize_repo(repo: str) -> str:
    repo = repo.strip().removeprefix("https://").removeprefix("github.com/")
    repo = repo.strip("/")
    parts = repo.split("/")
    if len(parts) != 2 or not all(parts):
        raise WatchError(
            f"{repo!r} is not a GitHub repository. Use owner/name, like amd/gaia."
        )
    return repo.lower()


def _locked():
    from gaia.utils.file_lock import file_lock

    return file_lock(path())


def _refuse_error(response: Any) -> None:
    """Raise a plain ``RuntimeError`` when GitHub answered with an error."""
    code = response.status_code
    if code < 400:
        return
    if code == 401:
        why = (
            "GitHub did not accept this PC's GitHub login (HTTP 401). Sign in to "
            "the GitHub CLI on the PC again."
        )
    elif code == 429 or (
        code == 403 and response.headers.get("x-ratelimit-remaining") == "0"
    ):
        why = (
            f"GitHub is limiting requests from this PC (HTTP {code}). Try again later."
        )
    elif code == 403:
        why = (
            "GitHub refused access (HTTP 403). The account signed in on this PC may "
            "not be allowed to see this repository, or GitHub is limiting requests."
        )
    elif code == 404:
        why = (
            "GitHub no longer shows this repository (HTTP 404). It may have been "
            "renamed, deleted or made private."
        )
    elif code >= 500:
        why = f"GitHub is having trouble right now (HTTP {code}). Try again later."
    else:
        why = f"GitHub answered with an unexpected error (HTTP {code})."
    raise RuntimeError(why)


def check_repo(repo: str, token: Optional[str]) -> None:
    """Refuse a repository GitHub will not show, so a typo is not a silent watch.

    Raises:
        WatchError: GitHub has no such repository, or it is private and this
            PC's GitHub login cannot see it.
        RuntimeError: GitHub could not be reached, or answered with an error.
    """
    import httpx

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "GAIA-discord-watch",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = httpx.get(f"{API}/repos/{repo}", headers=headers, timeout=30)
    except httpx.HTTPError as e:
        raise RuntimeError(
            f"Could not reach GitHub to check {repo}: {e}. Try again when online."
        ) from e
    if response.status_code == 404:
        hint = (
            ""
            if token
            else ", or sign in to the GitHub CLI on this PC if it is private"
        )
        raise WatchError(f"GitHub shows no repository {repo}. Check the name{hint}.")
    _refuse_error(response)


def add(repo: str, own_accounts: List[str]) -> Watch:
    """Watch *repo*, or update which accounts count as the user's own."""
    repo = normalize_repo(repo)
    own = sorted({a.strip().lstrip("@").lower() for a in own_accounts if a.strip()})
    with _locked():
        return _add(repo, own)


def _add(repo: str, own: List[str]) -> Watch:
    items = load()
    for existing in items:
        if existing.repo == repo:
            existing.own_accounts = own
            save(items)
            return existing
    if len(items) >= MAX_WATCHES:
        raise WatchError(
            f"Already watching {MAX_WATCHES} repositories. Stop one first."
        )
    watch = Watch(repo=repo, own_accounts=own)
    items.append(watch)
    save(items)
    return watch


def remove(repo: str) -> bool:
    repo = normalize_repo(repo)
    with _locked():
        items = load()
        kept = [w for w in items if w.repo != repo]
        save(kept)
    return len(kept) != len(items)


def is_bot(user: Dict[str, Any]) -> bool:
    login = str(user.get("login") or "")
    return user.get("type") == "Bot" or login.endswith("[bot]")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str) -> float:
    return (
        datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
        .replace(tzinfo=timezone.utc)
        .timestamp()
    )


def _excerpt(body: Optional[str]) -> str:
    text = " ".join((body or "").split())
    return text if len(text) <= 180 else text[:180] + "…"


def third_party_items(
    watch: Watch,
    issues: List[Dict[str, Any]],
    comments: List[Dict[str, Any]],
    review_comments: List[Dict[str, Any]],
) -> List[Item]:
    """What someone other than the user or a bot did since the last check."""
    since = _parse_iso(watch.since)
    own = set(watch.own_accounts)
    seen = set(watch.seen)
    titles = {int(i["number"]): str(i.get("title") or "") for i in issues}
    out: List[Item] = []

    def keep(user: Dict[str, Any], created: str, key: str) -> bool:
        login = str(user.get("login") or "").lower()
        if key in seen or is_bot(user) or login in own or _parse_iso(created) <= since:
            return False
        # Pages shift when something new arrives, so one item can be read twice.
        seen.add(key)
        return True

    for issue in issues:
        key = f"issue:{issue['id']}"
        if keep(issue.get("user") or {}, issue["created_at"], key):
            out.append(
                Item(
                    key,
                    # GitHub marks a PR with this key; its value can be empty.
                    "PR" if "pull_request" in issue else "issue",
                    int(issue["number"]),
                    str(issue.get("title") or ""),
                    issue["user"]["login"],
                    issue["html_url"],
                )
            )
    for comment, kind in [(c, "comment") for c in comments] + [
        (c, "review comment") for c in review_comments
    ]:
        key = f"{kind}:{comment['id']}"
        if not keep(comment.get("user") or {}, comment["created_at"], key):
            continue
        url = str(comment.get("issue_url") or comment.get("pull_request_url") or "")
        number = int(url.rstrip("/").rsplit("/", 1)[-1]) if url else 0
        out.append(
            Item(
                key,
                kind,
                number,
                titles.get(number, ""),
                comment["user"]["login"],
                comment["html_url"],
                _excerpt(comment.get("body")),
            )
        )
    return out


_MARKDOWN = re.compile(r"([\\`*_~|\[\]()<>#-])")


def escape_markdown(text: str) -> str:
    """Show GitHub text literally: a title must not render as a masked link."""
    return _MARKDOWN.sub(r"\\\1", text)


def format_items(repo: str, items: List[Item]) -> str:
    lines = [f"👤 **Third-party activity on {repo}**"]
    for item in items[:MAX_ITEMS_PER_POST]:
        what = (
            f"opened {item.kind} #{item.number}"
            if item.kind in ("PR", "issue")
            else f"left a {item.kind} on #{item.number}"
        )
        title = f" — {escape_markdown(item.title)}" if item.title else ""
        author = escape_markdown(item.author)
        lines.append(f"• **{author}** {what}{title}\n  <{item.url}>")
        if item.excerpt:
            lines.append(f"  > {escape_markdown(item.excerpt)}")
    if len(items) > MAX_ITEMS_PER_POST:
        lines.append(f"-# …and {len(items) - MAX_ITEMS_PER_POST} more on GitHub.")
    return "\n".join(lines)


def left_some_out(watch: Watch, newest_first: List[Dict[str, Any]]) -> bool:
    """Whether a list hit the cap before reaching what the last check covered."""
    return len(newest_first) >= MAX_FETCHED and _parse_iso(
        newest_first[-1]["created_at"]
    ) > _parse_iso(watch.since)


class Poller:
    """Checks each watched repo on its own interval and reports news."""

    def __init__(
        self,
        post: Callable[[str], None],
        *,
        fetch: Optional[
            Callable[[str, Dict[str, str], Optional[str]], List[Any]]
        ] = None,
        token: Callable[[], Optional[str]] = github_token,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._post = post
        self._fetch = fetch or _fetch
        self._token_source = token
        self._token: Optional[str] = None
        self._token_resolved = False
        self._clock = clock

    def interval(self, watch_count: int = 1) -> float:
        if self._token:
            return POLL_SECONDS_AUTHENTICATED
        return POLL_SECONDS_ANONYMOUS_PER_REPO * max(1, watch_count)

    def poll(self) -> None:
        """Check every watch that is due; report news and lasting failures.

        The network work runs without the file lock; the results are merged back
        under it into whatever the file holds by then, so a watch added or
        removed meanwhile (by the agent running ``gaia discord``) survives.
        """
        watches = load()
        if watches and not self._token_resolved:
            # Looked up when there is first something to watch, not when the
            # bridge starts: a watch is usually added after that.
            self._token = self._token_source()
            self._token_resolved = True
        now = self._clock()
        interval = self.interval(len(watches))
        results: Dict[str, Watch] = {}
        for watch in watches:
            if now - watch.last_checked < interval:
                continue
            results[watch.repo] = self._check_one(watch, now)
        if not results:
            return
        with _locked():
            current = load()
            for i, watch in enumerate(current):
                done = results.get(watch.repo)
                if done is not None:
                    done.own_accounts = watch.own_accounts
                    current[i] = done
            save(current)

    def _check_one(self, watch: Watch, now: float) -> Watch:
        watch.last_checked = now
        if not watch.since:
            # First look: start from now rather than replay the backlog.
            watch.since = _iso(now)
            return watch
        try:
            items, incomplete = self._check(watch)
        except Exception as e:  # noqa: BLE001 - reported to the user after repeats
            watch.failures += 1
            watch.last_error = str(e)
            log.warning(
                "GitHub check of %s failed (%d): %s", watch.repo, watch.failures, e
            )
            if watch.failures == FAILURES_BEFORE_ALERT:
                self._post(
                    f"⚠️ I couldn't check **{watch.repo}** the last "
                    f"{FAILURES_BEFORE_ALERT} times, so you may be missing alerts: "
                    f"{escape_markdown(watch.last_error)}\n-# I'll keep trying and "
                    "tell you when it works again."
                )
            return watch
        if watch.failures >= FAILURES_BEFORE_ALERT:
            self._post(f"✅ Checking **{watch.repo}** again.")
        watch.failures = 0
        watch.last_error = ""
        if items:
            self._post(format_items(watch.repo, items))
            watch.seen = (watch.seen + [i.key for i in items])[-_SEEN_KEEP:]
        if incomplete:
            self._post(
                f"⚠️ So much happened on **{watch.repo}** since my last check that I "
                "couldn't read all of it, so some older activity may be missing "
                f"here. See the rest on GitHub: <https://github.com/{watch.repo}>"
            )
        # Overlap by a minute: GitHub's ``since`` is inclusive and its clocks
        # drift; ``seen`` stops the overlap from repeating anything.
        watch.since = _iso(now - 60)
        return watch

    def _check(self, watch: Watch) -> Tuple[List[Item], bool]:
        """The news since the last check, and whether some of it was left out."""
        # By creation, not update: an edit made while paging can't move an unread item.
        params = {
            "since": watch.since,
            "per_page": str(PAGE_SIZE),
            "sort": "created",
            "direction": "desc",
        }
        base = f"{API}/repos/{watch.repo}"
        issues = self._fetch(f"{base}/issues", {**params, "state": "all"}, self._token)
        comments = self._fetch(f"{base}/issues/comments", params, self._token)
        reviews = self._fetch(f"{base}/pulls/comments", params, self._token)
        incomplete = any(left_some_out(watch, x) for x in (issues, comments, reviews))
        # Comments are shown oldest first, so a conversation reads in order.
        items = third_party_items(watch, issues, comments[::-1], reviews[::-1])
        return items, incomplete


def _fetch(url: str, params: Dict[str, str], token: Optional[str]) -> List[Any]:
    """Every page of a GitHub list, stopping once ``MAX_FETCHED`` items are read."""
    import httpx

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "GAIA-discord-watch",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    items: List[Any] = []
    next_url: Optional[str] = url
    query: Optional[Dict[str, str]] = params
    while next_url and len(items) < MAX_FETCHED:
        response = httpx.get(next_url, params=query, headers=headers, timeout=30)
        _refuse_error(response)
        data = response.json()
        if not isinstance(data, list):
            raise RuntimeError(
                f"GitHub answered {url} with something other than a list"
            )
        items.extend(data)
        next_url = response.links.get("next", {}).get("url")
        # The next link already carries the query.
        query = None
    return items
