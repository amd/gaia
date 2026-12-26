# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reach servers on this PC directly, whatever the proxy settings say.

``requests``, ``httpx`` and ``urllib`` send even a call to ``127.0.0.1`` through
``HTTP_PROXY``, and a proxy can't reach this PC. Every HTTP call in GAIA passes one
of these; other addresses keep following the proxy settings.
``tests/unit/test_local_calls_skip_the_proxy.py`` fails for a call that doesn't.

Standard library only, so any module can import it.
"""

import ipaddress
import urllib.request
from typing import Any, Dict, Optional, Union
from urllib.parse import urlsplit

#: ``requests``' ``proxies=`` for an address always on this PC. ``no_proxy`` also
#: holds for ``ALL_PROXY`` and after a redirect, which a None per scheme does not.
DIRECT = {"no_proxy": "localhost,127.0.0.0/8,0.0.0.0,::1"}

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def is_this_pc(url: str) -> bool:
    """Whether *url* names a server on this PC."""
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def proxies_for(url: str) -> Optional[Dict[str, str]]:
    """``proxies=`` for a ``requests`` call to *url*."""
    return dict(DIRECT) if is_this_pc(url) else None


def follows_proxy(url: str) -> bool:
    """``trust_env=`` for an ``httpx`` call to *url*."""
    return not is_this_pc(url)


def direct_mounts() -> Dict[str, Any]:
    """``mounts=`` for an ``httpx`` client, whichever addresses it will call."""
    hosts = ("localhost", "*.localhost", "127.0.0.1", "0.0.0.0", "[::1]")
    return {f"all://{host}": None for host in hosts}


def urlopen(request: Union[str, urllib.request.Request], **kwargs: Any) -> Any:
    """``urllib.request.urlopen``, direct for a server on this PC."""
    url = request if isinstance(request, str) else request.full_url
    if is_this_pc(url):
        return _OPENER.open(request, **kwargs)
    return urllib.request.urlopen(request, **kwargs)
