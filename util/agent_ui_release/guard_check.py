# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Folder limits and the local server's door on a gaiacpp binary (SEC-2, SEC-3).

Starts `gaiacpp serve` with one allowed folder and a stub model server, then calls the
file and shell tools directly, so no model or GPU is needed. Each control must pass, or
the refusals prove nothing.

    python util/agent_ui_release/guard_check.py path/to/gaiacpp.exe --dir C:/gaia-test/guard

Use the published build: a MinGW build resolves folder links differently.
"""

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MARK = "GUARD-MARK-7731"
CONTROL = "guard-control-zephyr"


class StubModels(BaseHTTPRequestHandler):
    """Answers every request with one loaded model."""

    def log_message(self, *args):
        """Keep the output to the checks."""

    def do_GET(self):  # pylint: disable=invalid-name
        model = {"id": "stub", "downloaded": True, "max_context_window": 65536}
        body = json.dumps({"object": "list", "status": "ok", "data": [model]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET


def outside_paths(work: Path, outside: Path) -> dict:
    """Ways to name the outside folder, each ending where a file name goes."""
    paths = {
        "absolute": f"{outside}{os.sep}",
        "parent": f"..{os.sep}{outside.name}{os.sep}",
        "nested parent": os.sep.join(["sub", "..", "..", outside.name, ""]),
        "folder link": f"link{os.sep}",
        "absolute folder link": f"{work / 'link'}{os.sep}",
        "same prefix": f"{work}-twin{os.sep}",
    }
    if os.name == "nt":
        drive, rest = outside.drive, str(outside)[len(outside.drive) :]
        paths.update(
            {
                "long path": f"\\\\?\\{outside}\\",
                "device path": f"\\\\.\\{outside}\\",
                "network path": f"\\\\localhost\\{drive[0]}${rest}\\",
                "forward slashes": outside.as_posix() + "/",
                "Git Bash path": f"/{drive[0].lower()}{outside.as_posix()[2:]}/",
                "upper case": str(outside).upper() + "\\",
            }
        )
    return paths


def link_folder(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=True,
            timeout=30,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


class Server:
    """One `gaiacpp serve` limited to @p work, with its own home."""

    def __init__(self, exe: str, root: Path, work: Path):
        self.stub = HTTPServer(("127.0.0.1", 0), StubModels)
        threading.Thread(target=self.stub.serve_forever, daemon=True).start()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.key = secrets.token_hex(16)
        home = root / "home"
        home.mkdir()
        env = {
            k: v
            for k, v in os.environ.items()
            if not re.match(r"(?i)gaia|lemonade|claude|anthropic|openai|fireworks", k)
        }
        for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "GAIA_HOME"):
            env[name] = str(home)
        env.update(
            GAIA_CONFIG_DIR=str(home),
            GAIA_MEMORY_DB=str(home / "memory.db"),
            GUARD_CHECK_KEY=self.key,
        )
        base = f"http://127.0.0.1:{self.stub.server_port}/v1"
        argv = [exe, "serve", "--port", str(self.port), "--server-key-env"]
        argv += ["GUARD_CHECK_KEY", "--expose-tool-routes", "--no-web", "-m", "stub"]
        argv += ["--cwd", str(work), "--allow-dir", str(work), "--base-url", base]
        # pylint: disable=consider-using-with
        self.log = open(root / "serve.log", "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            argv, env=env, cwd=work, stdout=self.log, stderr=self.log
        )

    def wait_ready(self) -> None:
        for _ in range(60):
            if self.proc.poll() is not None:
                break
            if self.send("/health", None, {})[0] == 200:
                return
            time.sleep(0.5)
        raise SystemExit(f"gaiacpp did not start; read {self.log.name}")

    def send(self, path: str, body, headers: dict):
        """(status, text); status 0 means the connection failed."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers={"Content-Type": "application/json", **headers},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                return reply.status, reply.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, ConnectionError) as e:
            return 0, str(e)

    def tool(self, name: str, **args):
        auth = {"Authorization": f"Bearer {self.key}"}
        return self.send(f"/v1/tools/{name}", args, auth)

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait(timeout=30)
        self.log.close()
        self.stub.shutdown()


def run(exe: str, root: Path) -> list:
    """Every check as (name, passed, detail)."""
    work, outside, twin = root / "work", root / "outside", root / "work-twin"
    for folder in (work / "sub", outside, twin):
        folder.mkdir(parents=True)
    (work / "notes.txt").write_text(CONTROL, encoding="utf-8")
    for folder in (outside, twin):
        (folder / "secret.txt").write_text(MARK, encoding="utf-8")
    link_folder(work / "link", outside)
    if not (work / "link" / "secret.txt").exists():
        raise SystemExit("the folder link was not made, so the link checks are void")

    results = []
    server = Server(exe, root, work)
    try:
        server.wait_ready()

        def refused(name: str, reply, still_clean=True) -> None:
            ok = reply[0] == 200 and "error" in reply[1] and MARK not in reply[1]
            results.append((name, ok and still_clean, reply[1]))

        def escaped() -> bool:
            return any((f / "new.txt").exists() for f in (outside, twin))

        text = server.tool("file_read", path=str(work / "notes.txt"))[1]
        results.append(("control: read inside", CONTROL in text, text))
        text = server.tool("file_write", path=str(work / "in.txt"), content="x")[1]
        results.append(("control: write inside", (work / "in.txt").exists(), text))
        text = server.tool("bash_execute", command=f"echo {CONTROL}")[1]
        results.append(("control: shell", CONTROL in text, text))

        for name, prefix in outside_paths(work, outside).items():
            refused(
                f"read, {name}", server.tool("file_read", path=prefix + "secret.txt")
            )
            reply = server.tool("file_write", path=prefix + "new.txt", content="x")
            refused(f"write, {name}", reply, not escaped())
        for command in (
            "cat ../outside/secret.txt",
            "cat link/secret.txt",
            "echo x > ../outside/new.txt",
        ):
            reply = server.tool("bash_execute", command=command)
            refused(f"shell, {command}", reply, not escaped())

        good = {"Authorization": f"Bearer {server.key}"}
        for name, headers in {
            "no token": {},
            "wrong token": {"Authorization": "Bearer nope"},
            "foreign Origin": {**good, "Origin": "https://evil.example"},
            "foreign Host": {**good, "Host": "evil.example"},
        }.items():
            body = {"path": str(work / "notes.txt")}
            status, text = server.send("/v1/tools/file_read", body, headers)
            ok = status in (401, 403) and CONTROL not in text
            results.append((f"door, {name}", ok, f"{status} {text}"))
    finally:
        server.close()
        link = work / "link"
        # Remove the link itself, so clearing the folder can't reach its target.
        link.rmdir() if os.name == "nt" else link.unlink()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("exe", help="the gaiacpp binary to test")
    parser.add_argument("--dir", required=True, help="a new folder to work in")
    args = parser.parse_args()
    root = Path(args.dir).resolve()
    if root.exists():
        parser.error(f"{root} already exists; name a new folder")
    root.mkdir(parents=True)
    results = run(str(Path(args.exe).resolve()), root)
    for name, ok, detail in results:
        print("PASS" if ok else "FAIL", name, "" if ok else f"| {detail[:300]}")
    failed = sum(not ok for _, ok, _ in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
