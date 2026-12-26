# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Headers the daemon relay and the API server's agent proxy never pass on."""

# Hop-by-hop headers never forwarded in either direction (RFC 9110 §7.6.1).
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
# Request headers a relay owns: host (rewritten by httpx), authorization
# (swapped for the next hop's token), content-length (recomputed),
# accept-encoding (forced to identity so relayed bytes stay uncompressed and
# the SSE watcher can read them).
REQUEST_DROP = HOP_BY_HOP | {
    "host",
    "authorization",
    "content-length",
    "accept-encoding",
}
# Response headers a relay owns: length/encoding are recomputed for the
# (decoded) body; date/server would duplicate uvicorn's own.
RESPONSE_DROP = HOP_BY_HOP | {"content-length", "content-encoding", "date", "server"}
