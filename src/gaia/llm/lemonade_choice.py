# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which Lemonade Server GAIA uses: its own private one, or one the user runs.

GAIA installs and starts a private Lemonade by default. A user who already runs
Lemonade can point GAIA at it instead, so one machine never holds two servers
and two copies of every model. The choice lives in ``~/.gaia/config.json``:

* ``lemonade_mode``: ``"gaia"`` (GAIA's own) or ``"external"`` (the user's).
  Unset means nobody has chosen yet, which behaves as ``"gaia"`` and lets
  first-run setup offer a Lemonade it finds running.
* ``lemonade_base_url``: the user's server, used only in ``external`` mode.
* ``lemonade_api_key_stored``: the server's API key is in the OS credential
  store (never in the config file).
* ``lemonade_env_url_ignored``: a ``LEMONADE_BASE_URL`` value the person chose
  GAIA's own over in the app (see :func:`ignore_env_url`).

``LEMONADE_BASE_URL`` / ``LEMONADE_API_KEY`` still win over all of this, except
while ``LEMONADE_BASE_URL`` equals ``lemonade_env_url_ignored``. A different
value applies again.

In ``external`` mode GAIA never starts a Lemonade of any kind. A server that is
down, too old, needs a key it does not have, or is not Lemonade at all is an
error that names the next step, never a reason to start GAIA's own.

Every call reads the config file afresh, so a long-lived process (the daemon,
the Agent UI server) follows a changed setting without a restart.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

from gaia.credential_shapes import redact_url_userinfo
from gaia.logger import get_logger
from gaia.this_pc import proxies_for

log = get_logger(__name__)

MODE_GAIA = "gaia"
MODE_EXTERNAL = "external"
MODES = (MODE_GAIA, MODE_EXTERNAL)

#: Credential-store slot for the user's Lemonade API key.
API_KEY_SECRET_NAME = "lemonade_api_key"

#: Ports a locally installed Lemonade listens on. Same list as the TUI's
#: lemonade.LocalPorts, pinned by tests/unit/test_default_model_drift.py.
DETECT_PORTS = (13305,)

# A busy server accepts the connection at once but can take seconds to answer.
_DETECT_TIMEOUT = (0.5, 10.0)
_PROBE_TIMEOUT = (3.0, 10.0)

#: Where a user who wants GAIA's own server back is pointed, in one line.
SWITCH_BACK_HINT = "run `gaia config set lemonade_mode gaia` to use GAIA's own instead"


def unreachable_server_message(url: str) -> str:
    """The remedy for a server the user named that does not answer.

    Shared by the error printer and the start path so both say the same thing:
    a configured endpoint is never reported as something GAIA can start.
    """
    switch_back = (
        "unset LEMONADE_BASE_URL to use GAIA's own server"
        if _env_url()
        else SWITCH_BACK_HINT
    )
    return (
        f"Lemonade Server at {redact_url_userinfo(url)} not reachable. "
        f"Start Lemonade on that host, or {switch_back}."
    )


class LemonadeChoiceError(ValueError):
    """The Lemonade choice is unusable; the message names the fix.

    ``status`` is the probe outcome when a server answered badly (for
    example ``needs_key``), so a UI can ask for what is missing.
    """

    def __init__(self, message: str, status: Optional[str] = None):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# The saved choice
# ---------------------------------------------------------------------------


def normalize_external_url(raw: Optional[str]) -> str:
    """Validate a user-typed Lemonade URL and return it in canonical form.

    Bare origins gain ``/api/v1``, matching ``resolve_lemonade_base_url``.

    Raises:
        LemonadeChoiceError: Not an http(s) URL with a host, or it carries
            credentials, a query, or a fragment that GAIA would mishandle.
    """
    value = (raw or "").strip()
    if not value:
        raise LemonadeChoiceError(
            "No Lemonade URL given. Use the address your Lemonade Server "
            "listens on, e.g. http://localhost:13305."
        )
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError as e:
        raise LemonadeChoiceError(f"{value!r} is not a valid URL: {e}.") from e
    if parsed.scheme not in ("http", "https"):
        raise LemonadeChoiceError(
            f"{value!r} is not an http:// or https:// address. Use the address "
            "your Lemonade Server listens on, e.g. http://localhost:13305."
        )
    if not parsed.hostname:
        raise LemonadeChoiceError(f"{value!r} has no host name.")
    if parsed.username is not None or parsed.password is not None:
        raise LemonadeChoiceError(
            "Don't put credentials in the Lemonade URL. Give the API key "
            "separately; GAIA keeps it in the OS credential store."
        )
    if parsed.query or parsed.fragment:
        raise LemonadeChoiceError(
            f"{value!r} has a query or fragment; give just the server address."
        )
    if port == 0:
        raise LemonadeChoiceError(f"{value!r} has port 0.")
    trimmed = value.rstrip("/")
    if not parsed.path.strip("/"):
        return urlparse(trimmed)._replace(path="/api/v1").geturl()
    return trimmed


def _config():
    from gaia.config import GaiaConfig

    return GaiaConfig.load()


def saved_mode() -> Optional[str]:
    """The saved ``lemonade_mode``, or None when nobody has chosen."""
    return _config().lemonade_mode


def external_lemonade_url() -> Optional[str]:
    """The user's server when ``lemonade_mode`` is ``external``, else None.

    Raises:
        LemonadeChoiceError: ``external`` is saved without a usable URL.
    """
    cfg = _config()
    if cfg.lemonade_mode != MODE_EXTERNAL:
        return None
    if not cfg.lemonade_base_url:
        raise LemonadeChoiceError(
            "lemonade_mode is 'external' but lemonade_base_url is not set. Run "
            "`gaia lemonade connect <url>`, or " + SWITCH_BACK_HINT + "."
        )
    return normalize_external_url(cfg.lemonade_base_url)


def external_mode_active() -> bool:
    """True when the saved choice, not ``LEMONADE_BASE_URL``, picks the server.

    In that mode GAIA starts nothing: the server is the user's to run.
    """
    if _env_url():
        return False
    return _config().lemonade_mode == MODE_EXTERNAL


def _raw_env_url() -> Optional[str]:
    """``LEMONADE_BASE_URL`` unless it is GAIA's own export."""
    if os.getenv("GAIA_LEMONADE_EMBEDDED", "").strip() == "1":
        return None
    return os.getenv("LEMONADE_BASE_URL", "").strip() or None


def _same_env_value(a: Optional[str], b: Optional[str]) -> bool:
    """Same server: the TUI hands its child a bare origin with ``/api/v1`` added."""
    if not (isinstance(a, str) and isinstance(b, str) and a.strip() and b.strip()):
        return False
    from gaia.llm.lemonade_client import resolve_lemonade_base_url

    return resolve_lemonade_base_url(a) == resolve_lemonade_base_url(b)


def is_ignored_env_value(url: Optional[str], marker: Optional[str] = None) -> bool:
    """True when *url*, a ``LEMONADE_BASE_URL`` value, is one the app chose
    GAIA's own over. *marker* is that environment's ``GAIA_LEMONADE_EMBEDDED``.
    """
    if (marker or "").strip() == "1" or not (url or "").strip():
        return False
    return _same_env_value(url, _config().lemonade_env_url_ignored)


def env_url_ignored() -> Optional[str]:
    """This process's ``LEMONADE_BASE_URL`` when the app chose GAIA's own over it."""
    env = _raw_env_url()
    return env if is_ignored_env_value(env) else None


def child_lemonade_env(env: Mapping[str, str]) -> Dict[str, str]:
    """*env* for a process GAIA spawns, without a ``LEMONADE_BASE_URL`` it ignores.

    The child may be an agent built apart from this GAIA that never reads
    ``lemonade_env_url_ignored``, so it must not inherit that value or its
    key. It gets GAIA's own running server, marked as GAIA's so it follows a
    restart, or no address at all when the saved setting picks the server.
    """
    out = dict(env)
    if not is_ignored_env_value(
        out.get("LEMONADE_BASE_URL"), out.get("GAIA_LEMONADE_EMBEDDED")
    ):
        return out
    out.pop("LEMONADE_BASE_URL", None)
    out.pop("LEMONADE_API_KEY", None)
    if external_lemonade_url() is None:
        from gaia.llm.lemonade_client import running_embedded_lemonade_url

        url = running_embedded_lemonade_url()
        if url:
            out["LEMONADE_BASE_URL"] = url
            out["GAIA_LEMONADE_EMBEDDED"] = "1"
    return out


def _env_url() -> Optional[str]:
    """``LEMONADE_BASE_URL`` when it is the user's choice (not GAIA's export)."""
    return None if env_url_ignored() else _raw_env_url()


def ignore_env_url() -> Optional[str]:
    """Let GAIA's own, chosen in the app, win over this ``LEMONADE_BASE_URL``.

    Saves the value it overrides, so a later, different value applies again.
    Returns that value, or None when no ``LEMONADE_BASE_URL`` picks a server.
    """
    from gaia.config import GaiaConfig

    env = _raw_env_url()
    if env is None:
        return None
    GaiaConfig.save_key("lemonade_env_url_ignored", env)
    log.info("GAIA's own Lemonade chosen over LEMONADE_BASE_URL=%s", env)
    return env


def configured_source() -> Optional[str]:
    """Who chose the server: ``"env"``, ``"config"``, or None for GAIA's own."""
    if _env_url():
        return "env"
    if external_lemonade_url():
        return "config"
    return None


def switch_back_hint() -> str:
    """How to stop using the configured server, for the source that set it."""
    if configured_source() == "env":
        return "unset LEMONADE_BASE_URL to use GAIA's own instead"
    return SWITCH_BACK_HINT


def external_api_key(base_url: Optional[str]) -> Optional[str]:
    """The stored key for the saved external server, when *base_url* is it.

    Scoped like the embedded key: it is only ever sent to the server it was
    saved for.

    Raises:
        LemonadeChoiceError: A key was saved but the credential store cannot
            return it.
    """
    cfg = _config()
    if cfg.lemonade_mode != MODE_EXTERNAL or not cfg.lemonade_api_key_stored:
        return None
    if not cfg.lemonade_base_url or not base_url:
        return None
    try:
        saved = normalize_external_url(cfg.lemonade_base_url)
        target = normalize_external_url(base_url)
    except LemonadeChoiceError:
        return None
    if saved != target:
        return None
    from gaia.connectors.errors import ConnectorsError

    try:
        from gaia.connectors.store import peek_secret

        key = peek_secret(API_KEY_SECRET_NAME)
    except ConnectorsError as e:
        raise LemonadeChoiceError(
            f"GAIA saved an API key for the Lemonade Server at {saved}, but the "
            f"OS credential store could not return it: {e}. Re-enter it with "
            "`gaia lemonade connect <url>`."
        ) from e
    if not key:
        raise LemonadeChoiceError(
            f"GAIA expected an API key for the Lemonade Server at {saved} in the "
            "OS credential store, but none is there. Re-enter it with "
            "`gaia lemonade connect <url>`."
        )
    return key


# ---------------------------------------------------------------------------
# Probing a server
# ---------------------------------------------------------------------------

#: Probe outcomes.
OK = "ok"
NEEDS_KEY = "needs_key"
BAD_KEY = "bad_key"
TOO_OLD = "too_old"
NOT_LEMONADE = "not_lemonade"
UNREACHABLE = "unreachable"


@dataclass(frozen=True)
class ProbeResult:
    """What answered at a URL, and whether GAIA can use it."""

    url: str
    status: str
    version: Optional[str] = None
    minimum: Optional[str] = None
    detail: str = ""
    #: Something accepted the connection but did not answer in time.
    timed_out: bool = False

    @property
    def usable(self) -> bool:
        return self.status == OK

    def to_dict(self) -> dict:
        return {
            "url": redact_url_userinfo(self.url),
            "status": self.status,
            "version": self.version,
            "minimum": self.minimum,
            "message": self.message(),
        }

    def message(self, *, in_use: bool = False) -> str:
        """One plain sentence and the next step.

        ``in_use``: GAIA is already set to this server, so the way back to its
        own is a next step. Before a switch GAIA still runs its own, so it isn't.
        """
        if self.status == OK:
            return f"Lemonade Server v{self.version} is running at {redact_url_userinfo(self.url)}."
        if self.status == NEEDS_KEY:
            return (
                f"The Lemonade Server at {redact_url_userinfo(self.url)} needs an API key. Enter the "
                "key it was started with (its LEMONADE_API_KEY)."
            )
        if self.status == BAD_KEY:
            return (
                f"The Lemonade Server at {redact_url_userinfo(self.url)} rejected the API key. Check "
                "the key it was started with (its LEMONADE_API_KEY)."
            )
        if self.status == TOO_OLD:
            return (
                f"The Lemonade Server at {redact_url_userinfo(self.url)} is v{self.version}; GAIA needs "
                f"v{self.minimum} or newer. Upgrade it from "
                "https://lemonade-server.ai"
                + (", or " + SWITCH_BACK_HINT if in_use else "")
                + "."
            )
        if self.status == NOT_LEMONADE:
            return (
                f"Something answers at {redact_url_userinfo(self.url)}, but it is not a Lemonade "
                f"Server ({self.detail}). Check the address and port."
            )
        next_step = SWITCH_BACK_HINT if in_use else "check the address and port"
        return (
            f"No Lemonade Server is answering at {redact_url_userinfo(self.url)}: {self.detail}. "
            f"Start it, or {next_step}."
        )


def minimum_version() -> str:
    """The oldest Lemonade GAIA runs against."""
    from gaia.version import LEMONADE_MIN_VERSION

    return LEMONADE_MIN_VERSION


def probe(
    url: str,
    api_key: Optional[str] = None,
    *,
    timeout: Tuple[float, float] = _PROBE_TIMEOUT,
) -> ProbeResult:
    """Ask ``<url>/health`` what is there. Never raises for a bad answer.

    Only a JSON body with ``status: ok`` and a parseable ``version`` counts as
    Lemonade: a web server returning HTML, or any other JSON, does not.
    """
    import requests

    from gaia.version import parse_version

    base = normalize_external_url(url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    minimum = minimum_version()
    try:
        response = requests.get(
            f"{base}/health",
            headers=headers,
            timeout=timeout,
            allow_redirects=False,
            proxies=proxies_for(base),
        )
    except requests.exceptions.RequestException as e:
        log.debug(
            "Lemonade probe of %s/health failed: %r", redact_url_userinfo(base), e
        )
        return ProbeResult(
            base,
            UNREACHABLE,
            minimum=minimum,
            detail=_unreachable_reason(e),
            timed_out=isinstance(e, requests.exceptions.ReadTimeout),
        )
    if response.status_code in (401, 403):
        return ProbeResult(base, BAD_KEY if api_key else NEEDS_KEY, minimum=minimum)
    if response.status_code != 200:
        return ProbeResult(
            base, NOT_LEMONADE, minimum=minimum, detail=f"HTTP {response.status_code}"
        )
    try:
        body = response.json()
    except ValueError:
        kind = response.headers.get("content-type", "").split(";")[0] or "not JSON"
        return ProbeResult(base, NOT_LEMONADE, minimum=minimum, detail=kind)
    version = body.get("version") if isinstance(body, dict) else None
    if (
        not isinstance(body, dict)
        or body.get("status") != "ok"
        or not isinstance(version, str)
        or parse_version(version) is None
    ):
        return ProbeResult(
            base, NOT_LEMONADE, minimum=minimum, detail="no Lemonade health answer"
        )
    if parse_version(version) < parse_version(minimum):
        return ProbeResult(base, TOO_OLD, version=version, minimum=minimum)
    return ProbeResult(base, OK, version=version, minimum=minimum)


def connection_refused(error: Exception) -> bool:
    """Keep TLS, proxy, DNS and timeout errors distinct from a stopped server."""
    import requests

    cause = error.__cause__ or error.__context__ or error
    if isinstance(cause, ConnectionRefusedError):
        return True
    if not isinstance(cause, requests.ConnectionError) or isinstance(
        cause,
        (
            requests.exceptions.SSLError,
            requests.exceptions.ProxyError,
            requests.Timeout,
        ),
    ):
        return False
    for nested in _causes(cause):
        if nested is not cause and isinstance(nested, OSError):
            return isinstance(nested, ConnectionRefusedError)
    # Some adapters preserve only the error text. A generic connection error
    # can also mean the server closed the connection after accepting it.
    return "connection refused" in str(cause).lower()


def _unreachable_reason(error: Exception) -> str:
    """Why nothing answered, in plain words a person can act on."""
    import socket

    import requests

    # SSLError and ConnectTimeout are ConnectionErrors too: check them first.
    if isinstance(error, requests.exceptions.SSLError):
        return "the secure (HTTPS) connection could not be set up"
    if isinstance(error, requests.exceptions.ConnectTimeout):
        return "nothing accepted the connection in time"
    if isinstance(error, requests.exceptions.ReadTimeout):
        return "it accepted the connection but did not answer in time"
    if isinstance(error, requests.exceptions.ConnectionError):
        for cause in _causes(error):
            if isinstance(cause, ConnectionRefusedError):
                return "nothing is listening on that port"
            if isinstance(cause, socket.gaierror):
                return "the host name could not be found"
    return "the connection failed"


def _causes(error: BaseException):
    """*error* and what it wraps: urllib3 nests the socket error a few deep."""
    seen = set()
    stack = [error]
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        stack.extend((current.__cause__, current.__context__))
        stack.append(getattr(current, "reason", None))
        stack.extend(a for a in current.args if isinstance(a, BaseException))


@dataclass(frozen=True)
class Detection:
    """What :func:`detect_lemonade` found, and the ports it could not judge."""

    found: Optional[ProbeResult]
    #: URLs where something accepted the connection but never answered.
    unchecked: Tuple[str, ...] = ()


def detect_running_lemonade() -> Optional[ProbeResult]:
    """A Lemonade the user runs on this machine's default ports, if any."""
    return detect_lemonade().found


def detect_lemonade() -> Detection:
    """A Lemonade the user runs on this machine's default ports, if any.

    Only offered when it really is Lemonade: a ``/health`` answer that says so,
    or a 401 on a port where this machine has a Lemonade install (found the way
    :func:`~gaia.llm.lemonade_launcher.resolve_lemonade` finds one). GAIA's own
    private server is never offered back to it.

    ``found`` is the first usable or key-protected server, else a too-old one
    so the caller can say why it was not offered, else None. ``unchecked``
    names ports that did not answer in time, so "none found" is not claimed
    when the answer is "could not tell".
    """
    from gaia.llm.lemonade_client import running_embedded_lemonade_url
    from gaia.llm.lemonade_launcher import resolve_lemonade

    own = running_embedded_lemonade_url()
    too_old: Optional[ProbeResult] = None
    installed: Optional[bool] = None
    unchecked = []
    for port in DETECT_PORTS:
        url = f"http://localhost:{port}/api/v1"
        if own and urlparse(own).port == port:
            continue
        result = probe(url, timeout=_DETECT_TIMEOUT)
        if result.status == OK:
            return Detection(result)
        if result.status == NEEDS_KEY:
            if installed is None:
                installed = resolve_lemonade().found
            if installed:
                return Detection(result)
        if result.status == TOO_OLD and too_old is None:
            too_old = result
        if result.timed_out:
            unchecked.append(result.url)
    return Detection(too_old, tuple(unchecked))


# ---------------------------------------------------------------------------
# Changing the choice
# ---------------------------------------------------------------------------


def use_external(url: str, api_key: Optional[str] = None) -> ProbeResult:
    """Check the user's server and save it as GAIA's Lemonade.

    Nothing is saved unless the server answers as a new-enough Lemonade with
    the key given (or needs none). Without a key, one already saved for this
    same address is reused.

    Raises:
        LemonadeChoiceError: The URL is malformed, or the server is not usable;
            the message is the probe's one-sentence answer.
    """
    from gaia.config import GaiaConfig

    base = normalize_external_url(url)
    key = (api_key or "").strip() or None
    if key is None:
        cfg = GaiaConfig.load()
        if cfg.lemonade_base_url == base:
            key = _stored_key(cfg)
    result = probe(base, key)
    if not result.usable:
        raise LemonadeChoiceError(result.message(), result.status)
    cfg = GaiaConfig.load()
    if key:
        _store_key(key)
    elif cfg.lemonade_api_key_stored:
        # Only touch the keyring when a key is saved: a locked one can block forever.
        _forget_key()
    cfg.lemonade_mode = MODE_EXTERNAL
    cfg.lemonade_base_url = base
    cfg.lemonade_api_key_stored = bool(key)
    cfg.save()
    return result


def use_gaia() -> None:
    """Go back to GAIA's own server. The saved URL is kept for a later switch."""
    from gaia.config import GaiaConfig

    cfg = GaiaConfig.load()
    cfg.lemonade_mode = MODE_GAIA
    cfg.save()


#: Probe status for a switch to GAIA's own server when it is not installed.
NOT_INSTALLED = "not_installed"


def require_gaia_lemonade_installed() -> None:
    """Refuse to leave the user's server for a GAIA server that isn't there.

    Without it GAIA would fall back to the default port, which is usually the
    user's own server, while saying it had switched.

    Raises:
        LemonadeChoiceError: GAIA's own server is missing or only partly
            unpacked; status ``not_installed``.
    """
    from gaia.llm.lemonade_embedded import EmbeddedLemonade

    if EmbeddedLemonade().is_installed():
        return
    raise LemonadeChoiceError(
        "GAIA's own Lemonade Server is not installed, so GAIA is still using "
        "yours. Install it and switch in one step with `gaia init "
        "--gaia-lemonade`. Nothing was changed.",
        NOT_INSTALLED,
    )


def restore_mode(previous: Optional[str]) -> None:
    """Put back the saved mode after a switch the daemon could not apply."""
    from gaia.config import GaiaConfig

    GaiaConfig.save_key("lemonade_mode", previous)


def _store_key(key: str) -> None:
    from gaia.connectors.errors import ConnectorsError

    try:
        from gaia.connectors.store import save_secret

        save_secret(API_KEY_SECRET_NAME, key)
    except ConnectorsError as e:
        raise LemonadeChoiceError(
            f"Could not keep the Lemonade API key in the OS credential store: "
            f"{e}. GAIA does not write keys to its config file. Set "
            "LEMONADE_API_KEY in the environment instead."
        ) from e


def _forget_key() -> None:
    from gaia.connectors.errors import ConnectorsError

    try:
        from gaia.connectors.store import delete_secret

        delete_secret(API_KEY_SECRET_NAME)
    except ConnectorsError as e:
        # lemonade_api_key_stored goes false with this, so no reader asks for it.
        log.warning("Could not remove the old Lemonade API key: %s", e)


# ---------------------------------------------------------------------------
# Never changing the user's server
# ---------------------------------------------------------------------------

#: Lemonade routes that change a server's setup instead of using it, and what
#: each one would have done, for the refusal.
_SETUP_ROUTES = {
    "install": "register a cloud provider or install a backend",
    "uninstall": "remove a cloud provider or backend",
    "delete": "delete a model",
    "unload": "unload a model",
    "cloud/auth": "set a cloud provider key",
}

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _server_identity(url: str) -> Optional[Tuple[str, str, int, str]]:
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    if host in _LOOPBACK_HOSTS:
        host = "localhost"
    scheme = parsed.scheme.lower()
    port = port or (443 if scheme == "https" else 80)
    return scheme, host, port, parsed.path.rstrip("/")


def users_server_route(url: str) -> Optional[Tuple[str, str]]:
    """``(saved_url, route)`` when *url* is on the user's own server, else None.

    Only the saved ``external`` choice counts: ``LEMONADE_BASE_URL`` is an
    override, not a server GAIA promised to leave alone.
    """
    if not external_mode_active():
        return None
    saved = external_lemonade_url()
    mine = _server_identity(saved or "")
    theirs = _server_identity(url)
    if mine is None or theirs is None or mine[:3] != theirs[:3]:
        return None
    path = theirs[3]
    if path != mine[3] and not path.startswith(mine[3] + "/"):
        return None
    return saved, path[len(mine[3]) :].strip("/")


def users_server_unchanged_message(saved_url: str, action: str) -> str:
    """The refusal: GAIA won't change the user's server, and what to do."""
    return (
        f"GAIA is set to use your Lemonade Server at {redact_url_userinfo(saved_url)}, and it does not "
        f"change that server's setup, so it did not {action}. Do it on your server "
        f"yourself, or {SWITCH_BACK_HINT}."
    )


def users_server_repair_message(url: str, model: str, cause: Exception) -> str:
    """A broken model on the user's server: theirs to repair, never GAIA's."""
    match = users_server_route(url)
    server = match[0] if match else url
    return (
        f"The model '{model}' on your Lemonade Server at {server} is incomplete "
        f"or corrupt, and resuming its download did not fix it ({cause}). GAIA "
        "does not change models on your server. Repair it there by downloading "
        f"it again with your server's own tools, or {SWITCH_BACK_HINT}."
    )


def setup_change_refusal(
    url: str, method: str, payload: Optional[dict] = None
) -> Optional[str]:
    """Why a request must not go to the user's server, or None when it may.

    Using the server is fine: chat, embeddings, loading a model, downloading
    one. Changing how it is set up is not: registering or removing providers,
    handing it keys, installing backends, deleting or unloading models, or
    saving load options into its config.
    """
    if method.upper() in ("GET", "HEAD", "OPTIONS"):
        return None
    match = users_server_route(url)
    if match is None:
        return None
    saved, route = match
    route = route.split("?", 1)[0]
    if _allowed_provider_change(route, method, payload, _consented(saved)):
        return None
    if route.startswith("cloud/auth"):
        return users_server_unchanged_message(saved, _SETUP_ROUTES["cloud/auth"])
    if route in _SETUP_ROUTES:
        return users_server_unchanged_message(saved, _SETUP_ROUTES[route])
    if method.upper() == "DELETE":
        return users_server_unchanged_message(saved, f"delete {route}")
    if route == "load" and isinstance(payload, dict) and payload.get("save_options"):
        return users_server_unchanged_message(saved, "save model load options")
    return None


def _allowed_provider_change(
    route: str, method: str, payload: Optional[dict], allowed: List[str]
) -> bool:
    """A cloud provider registration or key the user let GAIA manage on their server."""
    if not allowed:
        return False
    if method.upper() == "DELETE" and route.startswith("cloud/auth/"):
        return route[len("cloud/auth/") :] in allowed
    if not isinstance(payload, dict) or payload.get("provider") not in allowed:
        return False
    if route == "cloud/auth":
        return True
    return route in ("install", "uninstall") and payload.get("backend") == "cloud"


def users_server_key(url: str) -> Optional[str]:
    """The address a yes is saved under: ``scheme://host:port``, loopback spellings as one."""
    identity = _server_identity(url or "")
    if identity is None:
        return None
    scheme, host, port, _path = identity
    return f"{scheme}://{host}:{port}"


def _saved_server_key() -> str:
    """The saved own server's key; raises when GAIA isn't set to use one."""
    saved = external_lemonade_url()
    key = users_server_key(saved or "")
    if key is None:
        raise LemonadeChoiceError(
            "GAIA is not set to use your own Lemonade Server, so there is no "
            "server to save a yes for. Choose yours under Settings > Models, or run `gaia lemonade connect <address>`."
        )
    return key


def _consented(saved_url: Optional[str] = None) -> List[str]:
    """Providers the user let GAIA set up on their saved server; none for any other."""
    if saved_url is None:
        if not external_mode_active():
            return []
        saved_url = external_lemonade_url() or ""
    key = users_server_key(saved_url)
    return list(_config().users_server_providers.get(key, [])) if key else []


def provider_allowed_on_users_server(provider: str) -> bool:
    """True once the user let GAIA set *provider* up on the own server saved now."""
    return provider in _consented()


def allow_provider_on_users_server(provider: str) -> None:
    """Remember the user's yes: GAIA may register *provider* on this server only."""
    from gaia.config import GaiaConfig

    key = _saved_server_key()

    def add(config) -> None:
        ids = config.users_server_providers.get(key, [])
        if provider not in ids:
            config.users_server_providers = {
                **config.users_server_providers,
                key: [*ids, provider],
            }

    GaiaConfig.update(add)


def forget_provider_on_users_server(provider: str) -> None:
    """Take back the user's yes for *provider* on the saved server."""
    from gaia.config import GaiaConfig

    key = _saved_server_key()

    def drop(config) -> None:
        ids = [p for p in config.users_server_providers.get(key, []) if p != provider]
        rest = {k: v for k, v in config.users_server_providers.items() if k != key}
        config.users_server_providers = {**rest, key: ids} if ids else rest

    GaiaConfig.update(drop)


def is_users_server(url: str) -> bool:
    """True when *url* is on the user's own server (saved ``external`` mode)."""
    return users_server_route(url) is not None


def external_down_message(url: str) -> str:
    """The error for the user's server not answering: GAIA starts nothing."""
    from gaia.llm.lemonade_launcher import describe_start_hint

    return (
        f"Your Lemonade Server at {redact_url_userinfo(url)} is not answering, and GAIA does not "
        "start it or its own while set to use yours. Start it "
        f"({describe_start_hint().instruction}), or {SWITCH_BACK_HINT}."
    )


def apply_to_daemon() -> Optional[dict]:
    """Make a running daemon follow the saved choice; None when none runs.

    Raises:
        DaemonError: The daemon could not apply it or restart.
    """
    from gaia.daemon.client import reconfigure_lemonade

    return reconfigure_lemonade()


def apply_gaia_switch(previous_mode: Optional[str]) -> Optional[dict]:
    """Tell the daemon about a switch to GAIA's own, and wait until it answers.

    The daemon starts GAIA's server in the background, so a start that fails
    would otherwise leave ``gaia`` saved while nothing serves it. Leaving the
    user's server is checked end to end; a first-run choice is not, because
    setup installs the server afterwards.

    Raises:
        DaemonError: The daemon did not switch, or GAIA's server did not start.
            The previous mode is saved back first.
    """
    from gaia.daemon.client import ensure_lemonade
    from gaia.daemon.errors import DaemonError

    try:
        applied = apply_to_daemon()
        if applied is not None and previous_mode == MODE_EXTERNAL:
            applied = {**applied, "lemonade": ensure_lemonade()}
    except DaemonError:
        # The daemon reads the choice live, so it follows this too.
        restore_mode(previous_mode)
        raise
    return applied


def switch_to_gaia_over_env() -> Optional[dict]:
    """Use GAIA's own instead of the server ``LEMONADE_BASE_URL`` names.

    Saved together with the value it overrides. When GAIA's own is installed
    the daemon must have it answering, else both are put back; when it isn't,
    nothing starts and setup installs it next.

    Raises:
        DaemonError: The daemon did not switch, or GAIA's server did not start.
    """
    from gaia.config import GaiaConfig
    from gaia.daemon.client import ensure_lemonade
    from gaia.daemon.errors import DaemonError
    from gaia.llm.lemonade_embedded import EmbeddedLemonade

    cfg = GaiaConfig.load()
    previous = {
        "lemonade_mode": cfg.lemonade_mode,
        "lemonade_env_url_ignored": cfg.lemonade_env_url_ignored,
    }
    ignore_env_url()
    use_gaia()
    if not EmbeddedLemonade().is_installed():
        return None
    try:
        applied = apply_to_daemon()
        if applied is not None:
            applied = {**applied, "lemonade": ensure_lemonade()}
    except DaemonError:
        GaiaConfig.save_keys(previous)
        raise
    return applied


def saved_target() -> dict:
    """The server the saved setting picks, ignoring ``LEMONADE_BASE_URL``.

    What the machine-wide daemon should use: one shell's environment
    variable is that shell's override, not the machine's choice.
    """
    url = external_lemonade_url()
    return {"mode": MODE_EXTERNAL if url else MODE_GAIA, "base_url": url}


def env_override_note() -> Optional[str]:
    """A warning when this process's ``LEMONADE_BASE_URL`` overrides the setting."""
    env = _env_url()
    if not env:
        return None
    return (
        f"LEMONADE_BASE_URL is set to {env} here, so commands run from this "
        "shell still use that server. Unset it to follow the setting."
    )


def describe() -> dict:
    """The effective choice, for status screens and the daemon."""
    from gaia.llm.lemonade_client import (
        configured_lemonade_url,
        resolve_lemonade_base_url,
    )

    cfg = _config()
    source = configured_source()
    configured = configured_lemonade_url()
    return {
        "mode": MODE_EXTERNAL if source else MODE_GAIA,
        "saved_mode": cfg.lemonade_mode,
        "source": source or "gaia",
        "base_url": resolve_lemonade_base_url(configured) if configured else None,
        "saved_base_url": cfg.lemonade_base_url,
        "api_key_stored": bool(cfg.lemonade_api_key_stored),
        "env_url_ignored": env_url_ignored(),
    }


def _stored_key(cfg) -> Optional[str]:
    """The key saved for ``cfg.lemonade_base_url``, regardless of mode."""
    if not cfg.lemonade_api_key_stored:
        return None
    from gaia.connectors.errors import ConnectorsError

    try:
        from gaia.connectors.store import peek_secret

        return peek_secret(API_KEY_SECRET_NAME)
    except ConnectorsError as e:
        raise LemonadeChoiceError(
            f"The OS credential store could not return the saved Lemonade API "
            f"key: {e}. Re-enter it with `gaia lemonade connect <url>`."
        ) from e


def set_mode(mode: str) -> Optional[ProbeResult]:
    """Switch ``lemonade_mode``, checking the user's server before using it.

    Raises:
        LemonadeChoiceError: Unknown mode, no saved server, or the saved
            server is not usable right now (nothing is changed).
    """
    from gaia.config import GaiaConfig

    if mode == MODE_GAIA:
        if saved_mode() == MODE_EXTERNAL:
            require_gaia_lemonade_installed()
        use_gaia()
        return None
    if mode != MODE_EXTERNAL:
        raise LemonadeChoiceError(
            f"lemonade_mode must be one of {', '.join(MODES)}, got {mode!r}."
        )
    cfg = GaiaConfig.load()
    if not cfg.lemonade_base_url:
        raise LemonadeChoiceError(
            "No Lemonade Server saved yet. Run `gaia lemonade connect <url>` "
            "with the address yours listens on."
        )
    result = probe(cfg.lemonade_base_url, _stored_key(cfg))
    if not result.usable:
        in_use = cfg.lemonade_mode == MODE_EXTERNAL
        raise LemonadeChoiceError(result.message(in_use=in_use), result.status)
    cfg.lemonade_mode = MODE_EXTERNAL
    cfg.save()
    return result


def set_url(url: Optional[str]) -> Optional[ProbeResult]:
    """Change the saved server. In ``external`` mode it must work first.

    A new address drops the saved key: it belonged to the old server.

    Raises:
        LemonadeChoiceError: Malformed URL, or (in external mode) the server
            is not usable without a key -- use ``gaia lemonade connect``.
    """
    from gaia.config import GaiaConfig

    cfg = GaiaConfig.load()
    base = normalize_external_url(url) if url and url.strip() else None
    if base is None and cfg.lemonade_mode == MODE_EXTERNAL:
        raise LemonadeChoiceError(
            "GAIA is using your Lemonade Server, so it needs its address. "
            + SWITCH_BACK_HINT[0].upper()
            + SWITCH_BACK_HINT[1:]
            + " first."
        )
    result = None
    if base and cfg.lemonade_mode == MODE_EXTERNAL:
        result = probe(base)
        if result.status == NEEDS_KEY:
            raise LemonadeChoiceError(
                f"The Lemonade Server at {base} needs an API key. Run `gaia "
                f"lemonade connect {base}` to enter it.",
                NEEDS_KEY,
            )
        if not result.usable:
            raise LemonadeChoiceError(result.message(in_use=True), result.status)
    if base != cfg.lemonade_base_url and cfg.lemonade_api_key_stored:
        _forget_key()
        cfg.lemonade_api_key_stored = False
    cfg.lemonade_base_url = base
    cfg.save()
    return result
