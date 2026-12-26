# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Pass every request through to a real Lemonade, but report a smaller PC.

/system-info describes a small iGPU PC with no NPU, and each --hide model reads as
not downloaded, so GAIA picks what it would pick on that PC while running on this one.

usage: fake_pc_proxy.py --listen PORT --upstream LEMONADE_URL [--ram 16] [--carve-out 4]
       [--hide MODEL_ID ...]
"""

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

HOP = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "content-length",
    "content-encoding",
}


def fake_system_info(info: dict, ram: float, carve_out: float) -> dict:
    """/system-info rewritten to describe a RAM GB PC whose iGPU has CARVE_OUT GB."""
    info["Physical Memory"] = f"{ram:.2f} GB"
    info["OS Version"] = "Windows 11 Pro (fake small PC)"
    devices = info.setdefault("devices", {})
    devices["amd_gpu"] = [
        {
            "available": True,
            "integrated": True,
            "name": "AMD Radeon(TM) 860M Graphics",
            "vram_gb": carve_out,
            "virtual_mem_gb": (ram - carve_out) / 2,
        }
    ]
    devices.pop("amd_npu", None)
    return info


def hide_models(data, hide, show_all: bool):
    """A /models reply with each HIDE model marked not downloaded (and dropped unless show_all)."""
    listing = isinstance(data, dict) and "data" in data
    for m in data["data"] if listing else [data]:
        if isinstance(m, dict) and m.get("id") in hide:
            m["downloaded"] = False
    if listing:
        data["data"] = [m for m in data["data"] if show_all or m.get("id") not in hide]
    return data


def make_handler(upstream: str, fake: dict):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("proxy: " + fmt % args + "\n")

        def _send_json(self, obj):
            payload = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _forward(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {
                k: v for k, v in self.headers.items() if k.lower() not in HOP | {"host"}
            }
            r = requests.request(
                self.command,
                upstream + self.path,
                data=body,
                headers=headers,
                stream=True,
                timeout=(10, 3600),
            )
            route = self.path.split("?")[0].rstrip("/")
            if route.endswith("/system-info") and r.status_code == 200:
                return self._send_json(
                    fake_system_info(r.json(), fake["ram"], fake["carve_out"])
                )
            if (
                fake["hide"]
                and "/models" in route
                and r.status_code == 200
                and self.command == "GET"
            ):
                return self._send_json(
                    hide_models(r.json(), fake["hide"], "show_all" in self.path)
                )
            self.send_response(r.status_code)
            for k, v in r.headers.items():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for chunk in r.iter_content(chunk_size=None):
                if chunk:
                    self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            return None

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _forward

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, required=True)
    ap.add_argument(
        "--upstream",
        required=True,
        help="the real Lemonade, e.g. http://127.0.0.1:PORT",
    )
    ap.add_argument("--ram", type=float, default=16.0)
    ap.add_argument("--carve-out", type=float, default=4.0)
    ap.add_argument(
        "--hide",
        action="append",
        default=[],
        help="report this model as not downloaded",
    )
    a = ap.parse_args()
    fake = {"ram": a.ram, "carve_out": a.carve_out, "hide": set(a.hide)}
    server = ThreadingHTTPServer(
        ("127.0.0.1", a.listen), make_handler(a.upstream, fake)
    )
    print(f"fake {a.ram:g} GB PC on :{a.listen} -> {a.upstream}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
