# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Small RunPod helper for the fine-tune: GPU prices, create, status, delete.

The API key comes from RUNPOD_API_KEY, or on Windows from the user variable of that
name (set after this shell started), and is never printed. Pods bill until deleted.

usage: runpod_ctl.py gpus
       runpod_ctl.py create GPU_ID --pubkey KEY.pub [--cloud COMMUNITY] --yes
       runpod_ctl.py status POD [--porcelain]     (porcelain: "HOST PORT UPTIME", "-" if none)
       runpod_ctl.py delete POD --yes
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

IMAGE = "runpod/pytorch:3.1.0-cu1290-torch291-ubuntu2404"


def api_key():
    key = os.environ.get("RUNPOD_API_KEY", "").strip()
    if not key and sys.platform == "win32":
        key = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Environment]::GetEnvironmentVariable('RUNPOD_API_KEY','User')",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    if not key:
        raise SystemExit(
            "RUNPOD_API_KEY is not set: create a key at "
            "https://console.runpod.io/user/settings and export it as RUNPOD_API_KEY."
        )
    return key


def direct_ssh(pod):
    """(host, port, uptime_s) of a pod's direct SSH, from runpod.get_pod; host None if none yet."""
    direct = (pod.get("ssh") or {}).get("direct") or {}
    uptime = (pod.get("runtime") or {}).get("uptime") or 0
    return direct.get("host"), direct.get("port"), uptime


def create_body(gpu_id, cloud, disk, image, pubkey):
    # The SDK refuses support_public_ip; without a public IP only the SSH proxy works,
    # and it can't copy files.
    body = {
        "name": "gaia-2b-lora",
        "image": image,
        "startSsh": True,
        "disk": disk,
        "ports": ["22/tcp"],
        "env": {"PUBLIC_KEY": pubkey},
        "gpu": {
            "id": gpu_id,
            "count": 1,
            "allowedCudaVersions": ["13.0", "13.1", "13.2"],
        },
    }
    if cloud != "ALL":
        body["cloud"] = cloud
    return body


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["gpus", "create", "status", "delete"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument(
        "--cloud", default="COMMUNITY", choices=["COMMUNITY", "SECURE", "ALL"]
    )
    ap.add_argument("--disk", type=int, default=50)
    ap.add_argument("--image", default=IMAGE)
    ap.add_argument("--pubkey", type=Path, help="SSH public key the pod will accept")
    ap.add_argument("--porcelain", action="store_true")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    if a.cmd != "gpus" and not a.arg:
        raise SystemExit(f"{a.cmd} needs an argument; see --help")

    import runpod

    runpod.api_key = api_key()

    if a.cmd == "gpus":
        rows = [
            (
                g["price"].get("community"),
                g["price"].get("secure"),
                g["memory"],
                g["id"],
                g.get("community"),
            )
            for g in runpod.get_gpus()
            if (g.get("memory") or 0) >= 40 and "NVIDIA" in g["id"]
        ]
        for c, s_, mem, gid, com in sorted(rows, key=lambda r: (not r[4], r[0] or 99)):
            community = f"${c}" if com else "n/a"
            print(
                f"{gid:34s} {mem:>4} GB  community {community:>6}/hr  secure ${s_}/hr"
            )
        return

    if a.cmd == "create":
        if not a.pubkey:
            raise SystemExit("create needs --pubkey, e.g. ~/.ssh/runpod_gaia_ft.pub")
        plan = f"1x {a.arg}, {a.cloud} cloud, on-demand, {a.disk} GB container disk, image {a.image}"
        if not a.yes:
            raise SystemExit(f"Would create: {plan}. Re-run with --yes to create it.")
        from runpod.api.rest import run_rest_request

        body = create_body(
            a.arg, a.cloud, a.disk, a.image, a.pubkey.read_text().strip()
        )
        pod = run_rest_request("POST", "/v2/pods", json=body)
        print(f"created pod {pod['id']}: {plan}")
        return

    if a.cmd == "status":
        pod = runpod.get_pod(a.arg)
        if not pod:
            raise SystemExit(f"no pod {a.arg}")
        host, port, uptime = direct_ssh(pod)
        if a.porcelain:
            print(host or "-", port or "-", uptime)
            return
        print(
            f"{pod.get('id', a.arg)} {pod.get('desiredStatus')} "
            f"${pod.get('costPerHr')}/hr uptime {uptime}s"
        )
        print(f"SSH root@{host} -p {port}" if host else "no direct SSH yet")
        return

    if a.cmd == "delete":
        if not a.yes:
            raise SystemExit(f"Would terminate pod {a.arg}. Re-run with --yes.")
        runpod.terminate_pod(a.arg)
        print(f"terminated {a.arg}")


if __name__ == "__main__":
    main()
