# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reach servers on this PC directly, whatever the proxy settings say.

``requests``, ``httpx`` and ``urllib`` send even a call to ``127.0.0.1`` through
``HTTP_PROXY``, and a proxy can't reach this PC. Every HTTP call in GAIA passes one
of these; other addresses keep following the proxy settings.
``tests/unit/test_local_calls_skip_the_proxy.py`` fails for a call that doesn't.

Standard library only, so any module can import it.
"""

import functools
import urllib.request
from typing import Any, Dict, Optional, Union
from urllib.parse import urlsplit

#: The names of this PC, besides ``*.localhost``. One list, so every library agrees.
_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")

#: ``requests``' ``proxies=`` for an address always on this PC. ``no_proxy`` also
#: holds for ``ALL_PROXY`` and after a redirect, which a None per scheme does not.
DIRECT = {"no_proxy": ",".join(_HOSTS)}


@functools.lru_cache(maxsize=1)
def _opener() -> urllib.request.OpenerDirector:
    # Built on first use: it loads the CA certificates.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def is_this_pc(url: str) -> bool:
    """Whether *url* names a server on this PC."""
    host = (urlsplit(url).hostname or "").lower()
    return host in _HOSTS or host.endswith(".localhost")


def proxies_for(url: str) -> Optional[Dict[str, str]]:
    """``proxies=`` for a ``requests`` call to *url*."""
    return dict(DIRECT) if is_this_pc(url) else None


def follows_proxy(url: str) -> bool:
    """``trust_env=`` for an ``httpx`` call to *url*."""
    return not is_this_pc(url)


def direct_mounts() -> Dict[str, Any]:
    """``mounts=`` for an ``httpx`` client, whichever addresses it will call."""
    hosts = [f"[{host}]" if ":" in host else host for host in _HOSTS]
    return {f"all://{host}": None for host in [*hosts, "*.localhost"]}


def urlopen(request: Union[str, urllib.request.Request], **kwargs: Any) -> Any:
    """``urllib.request.urlopen``, direct for a server on this PC."""
    url = request if isinstance(request, str) else request.full_url
    if is_this_pc(url):
        return _opener().open(request, **kwargs)
    return urllib.request.urlopen(request, **kwargs)
