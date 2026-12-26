# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The HTTP client a watched model stream reads through.

It reports every byte to a :class:`~gaia.llm.stream_watchdog.ByteActivity` and
stops reading once that is aborted. Kept apart from the watchdog because httpx
is slow to import and only a streamed model call needs it.
"""

from __future__ import annotations

import ssl
from typing import Any, Callable, Iterator, Optional

import httpcore
import httpx

from gaia.llm.stream_watchdog import _POLL_INTERVAL, ByteActivity
from gaia.tls import blocking_verify

_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


class _AbandonedStream(httpcore.ReadError):
    def __init__(self) -> None:
        super().__init__("The model stream was abandoned by the stall watchdog.")


class _AbortableStream(httpcore.NetworkStream):
    """A connection whose reads wait in short slices and stop once aborted."""

    def __init__(self, inner: httpcore.NetworkStream, activity: ByteActivity):
        self._inner = inner
        self._activity = activity

    def read(self, max_bytes: int, timeout: Optional[float] = None) -> bytes:
        # Time the PC spends asleep during the read does not use up its timeout.
        awake = self._activity.clock
        deadline = None if timeout is None else awake() + timeout
        while True:
            if self._activity.aborted:
                raise _AbandonedStream()
            wait = _POLL_INTERVAL
            if deadline is not None:
                left = deadline - awake()
                if left <= 0:
                    raise httpcore.ReadTimeout("timed out")
                wait = min(wait, left)
            try:
                data = self._inner.read(max_bytes, wait)
            except httpcore.ReadTimeout:
                continue
            except httpcore.ReadError:
                if self._activity.aborted:
                    raise _AbandonedStream() from None
                raise
            if self._activity.aborted:
                raise _AbandonedStream()
            return data

    def write(self, buffer: bytes, timeout: Optional[float] = None) -> None:
        if self._activity.aborted:
            raise httpcore.WriteError("The model stream was abandoned.")
        self._inner.write(buffer, timeout)

    def close(self) -> None:
        self._inner.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> httpcore.NetworkStream:
        tls = self._inner.start_tls(ssl_context, server_hostname, timeout)
        return _AbortableStream(tls, self._activity)

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _AbortableBackend(httpcore.NetworkBackend):
    def __init__(self, inner: httpcore.NetworkBackend, activity: ByteActivity):
        self._inner = inner
        self._activity = activity

    def _connect(self, connect: Callable[[], httpcore.NetworkStream]):
        if self._activity.aborted:
            raise httpcore.ConnectError("The model stream was abandoned.")
        return _AbortableStream(connect(), self._activity)

    def connect_tcp(
        self, host, port, timeout=None, local_address=None, socket_options=None
    ) -> httpcore.NetworkStream:
        return self._connect(
            lambda: self._inner.connect_tcp(
                host, port, timeout, local_address, socket_options
            )
        )

    def connect_unix_socket(
        self, path, timeout=None, socket_options=None
    ) -> httpcore.NetworkStream:
        return self._connect(
            lambda: self._inner.connect_unix_socket(path, timeout, socket_options)
        )

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class _ActivityStream(httpx.SyncByteStream):
    def __init__(self, inner: Any, activity: ByteActivity):
        self._inner = inner
        self._activity = activity

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._inner:
            self._activity.touch()
            yield chunk

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if callable(close):
            close()


class _ActivityTransport(httpx.BaseTransport):
    """An HTTP transport that reports every byte it receives to *activity*."""

    def __init__(self, inner: httpx.BaseTransport, activity: ByteActivity):
        self._inner = inner
        self._activity = activity

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._inner.handle_request(request)
        self._activity.touch()
        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            stream=_ActivityStream(response.stream, self._activity),
            extensions=response.extensions,
        )

    def close(self) -> None:
        self._inner.close()


def activity_http_client(activity: ByteActivity, base_url: str) -> httpx.Client:
    """An ``httpx.Client`` for the OpenAI SDK at *base_url* that feeds
    *activity* and whose reads end once *activity* is aborted."""
    client = httpx.Client(
        verify=blocking_verify(base_url),
        follow_redirects=True,
        # A proxy can't reach a server on this PC.
        trust_env=httpx.URL(base_url).host not in _LOOPBACK_HOSTS,
    )
    client._transport = _watched(client._transport, activity)
    # One transport per proxy the environment names; None means "no proxy".
    client._mounts = {
        pattern: transport and _watched(transport, activity)
        for pattern, transport in client._mounts.items()
    }
    return client


def _watched(transport: httpx.BaseTransport, activity: ByteActivity):
    """*transport* reporting to *activity*, its reads ending once that is aborted."""
    pool = getattr(transport, "_pool", None)
    if not isinstance(getattr(pool, "_network_backend", None), httpcore.NetworkBackend):
        raise RuntimeError(
            f"httpx {httpx.__version__} / httpcore {httpcore.__version__} no "
            "longer exposes the connection pool's network backend, so a stalled "
            "model stream could not be abandoned. Install the httpx version "
            "pinned in GAIA's setup.py and report this at "
            "https://github.com/amd/gaia/issues."
        )
    pool._network_backend = _AbortableBackend(pool._network_backend, activity)
    return _ActivityTransport(transport, activity)
