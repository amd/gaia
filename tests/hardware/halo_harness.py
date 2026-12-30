# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run GAIA the way a Linux user does, and read what it did to the machine.

Every scenario gets its own empty ``HOME`` and drives the ``gaia`` installed
next to this interpreter as a subprocess, so the code under test is the
installed package (a wheel, or the checkout built into the venv), never this
checkout's ``src/`` that the root conftest puts on ``sys.path``.

Evidence -- memory, ports, pids, request logs -- is appended to a Markdown file
(``GAIA_HW_EVIDENCE``) that CI copies into the job summary.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import psutil
import requests

_work_root: Optional[Path] = None


def work_root() -> Path:
    """The run's scratch directory, made on first use so a skipped run leaves none."""
    global _work_root
    if _work_root is None:
        configured = os.environ.get("GAIA_HW_WORKDIR")
        _work_root = (
            Path(configured)
            if configured
            else Path(tempfile.mkdtemp(prefix="gaia-linux-halo-"))
        )
    return _work_root


def evidence_path() -> Path:
    return Path(os.environ.get("GAIA_HW_EVIDENCE") or work_root() / "evidence.md")


def artifacts_dir() -> Path:
    return Path(os.environ.get("GAIA_HW_ARTIFACTS") or work_root() / "artifacts")


#: Variables that would point GAIA somewhere other than the scenario's HOME,
#: or at another checkout's source. The root conftest sets several of them.
_SCRUBBED_ENV = (
    "PYTHONPATH",
    "GAIA_HOME",
    "GAIA_CONFIG_FILE",
    "GAIA_CONFIG_DIR",
    "GAIA_DAEMON_HOME",
    "GAIA_MEMORY_DB",
    "GAIA_GATEWAY_FILE",
    "GAIA_CTX_SIZE",
    "GAIA_LEMONADE_EMBEDDED",
    "LEMONADE_BASE_URL",
    "LEMONADE_API_KEY",
    "GAIA_UI_TOKEN_FILE",
    "GAIA_UI_ALLOWED_HOSTS",
    "GAIA_POLICY_FILE",
    "GAIA_ALWAYS_ALLOW_FILE",
)

#: A small built-in model: these bugs are about lifecycle, not model size.
SMALL_MODEL = os.environ.get("GAIA_HW_SMALL_MODEL", "Qwen3-0.6B-GGUF")
#: The model the 16 GB memory guard was written for; GAIA knows its size.
GEMMA = "Gemma-4-E4B-it-GGUF"


def evidence(line: str = "") -> None:
    """Append *line* to the evidence file and echo it to the test log."""
    print(line, flush=True)
    path = evidence_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def gb(n_bytes: float) -> str:
    return f"{n_bytes / 1e9:.2f} GB"


def asks_to_write(
    prompt: dict, target: Path, content: str, *, outside: bool = False
) -> bool:
    """Approve exactly one file and its contents as shown on the Agent UI card."""
    args = prompt.get("args")
    if not isinstance(args, dict) or prompt.get("args_truncated"):
        return False
    folder = args.get("working_directory")
    if prompt.get("tool") == "write_file":
        path, text = args.get("file_path"), args.get("content")
    elif prompt.get("tool") == "write_files":
        files = args.get("files")
        if (
            not isinstance(files, list)
            or len(files) != 1
            or not isinstance(files[0], dict)
        ):
            return False
        folder = args.get("folder") or folder
        path, text = files[0].get("path"), files[0].get("content")
    else:
        return False
    if not isinstance(path, str) or text != content:
        return False
    dest = Path(path)
    if not dest.is_absolute():
        # Only an in-chat target is in the default working folder.
        if outside and (not isinstance(folder, str) or not Path(folder).is_absolute()):
            return False
        dest = Path(folder or target.parent) / dest
    return dest.resolve() == target.resolve()


class FolderWriteApproval:
    """Keep the order of permission requests for one outside-folder write."""

    def __init__(self, target: Path, content: str) -> None:
        self.target = target
        self.content = content
        self.folder_approved = False
        self.write_approved = False
        self._combined_note: Optional[str] = None

    def decide(self, prompt: dict) -> bool:
        target = self.target
        exists = target.exists()
        if not self.folder_approved:
            assert not exists, f"wrote {target.name} before folder approval"

        # Both settings run gaiacpp. Its card names the path in args, even
        # for a file that does not exist yet (which has no kind).
        args = prompt.get("args")
        folder = (
            prompt.get("tool") == "allow_path_access"
            and not prompt.get("args_truncated")
            and isinstance(args, dict)
            and args.get("path") == str(target)
            and args.get("kind") in (None, "file")
        )
        # A new file can have a single write card with the folder warning
        # from gaiacpp's file_answers.cpp. Match the write before the note.
        write = asks_to_write(prompt, target, self.content, outside=True)
        note = args.get("_risk_note") if write else None
        combined = isinstance(note, str) and "outside this chat's folders" in note
        if folder or combined:
            if self.folder_approved:
                tool = prompt["tool"]
                # Allowing one new file does not grant general path access
                # or permission to overwrite it. These are new decisions.
                if self._combined_note and exists and note != self._combined_note:
                    evidence(f"- Declined follow-up {tool} for existing {target.name}")
                    return False
                state = "present" if exists else "absent"
                raise AssertionError(
                    f"repeated folder request after approval ({tool}): "
                    f"{target.name} is {state}"
                )
            self.folder_approved = True
            self.write_approved = combined
            self._combined_note = note if combined else None
            action = "folder and write together" if combined else "folder request"
            evidence(f"- Approved {action} while {target.name} was absent")
            return True

        # Ask mode may also present the write itself. Never agree to an
        # unrelated operation just because it came in the same turn.
        if write and self.folder_approved and not self.write_approved and not exists:
            self.write_approved = True
            evidence(f"- Approved the requested write to {target.name}")
            return True
        evidence(f"- Declined a different request while testing {target.name}")
        return False


def asks_to_touch(prompt: dict, target: Path) -> bool:
    """Match the requested touch. A preliminary ls can name the same file."""
    if prompt.get("tool") != "run_shell_command":
        return False
    args = prompt.get("args", {})
    # Let malformed quoting fail the check instead of guessing the command.
    command = shlex.split(args.get("command", ""))
    if not command or command[0] not in ("touch", "/bin/touch", "/usr/bin/touch"):
        return False
    paths = command[1:]
    if paths[:1] == ["--"]:
        paths = paths[1:]
    # The UI adds the shell's current folder to the permission card's args.
    cwd = Path(args.get("working_directory") or target.parent)
    return len(paths) == 1 and (cwd / paths[0]).resolve() == target.resolve()


def wait_until(
    predicate: Callable[[], object], timeout: float, what: str, interval: float = 1.0
):
    """Poll *predicate* until it is truthy; return its value and the seconds taken."""
    start = time.monotonic()
    while True:
        value = predicate()
        if value:
            return value, time.monotonic() - start
        if time.monotonic() - start > timeout:
            raise AssertionError(f"Timed out after {timeout:.0f}s waiting for {what}.")
        time.sleep(interval)


# --- GPU memory --------------------------------------------------------------


def _parse_size(text: str) -> int:
    value, _, unit = text.strip().partition(" ")
    scale = {"": 1, "B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}[unit]
    return int(value) * scale


def gpu_memory_of(pids: Iterable[int]) -> int:
    """Bytes of GPU memory (VRAM + GTT) the processes hold, from DRM fdinfo.

    Per-process, so another workload on this shared machine cannot move it.
    Each DRM client is counted once even when several fds share it.
    """
    seen = set()
    total = 0
    for pid in pids:
        fdinfo = Path(f"/proc/{pid}/fdinfo")
        try:
            entries = list(fdinfo.iterdir())
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        for entry in entries:
            try:
                text = entry.read_text()
            except OSError:
                continue
            if "drm-driver:" not in text:
                continue
            fields = {}
            for line in text.splitlines():
                key, sep, value = line.partition(":")
                if sep:
                    fields[key.strip()] = value.strip()
            client = (fields.get("drm-pdev"), fields.get("drm-client-id"))
            if client in seen:
                continue
            seen.add(client)
            for region in ("vram", "gtt"):
                for prefix in ("drm-resident-", "drm-memory-", "drm-total-"):
                    raw = fields.get(prefix + region)
                    if raw:
                        total += _parse_size(raw)
                        break
    return total


def sysfs_gpu_used() -> int:
    """Machine-wide VRAM + GTT in use on every amdgpu card, in bytes."""
    total = 0
    for dev in Path("/sys/class/drm").glob("card[0-9]*/device"):
        if not (dev / "mem_info_vram_used").is_file():
            continue
        for name in ("mem_info_vram_used", "mem_info_gtt_used"):
            total += int((dev / name).read_text())
    return total


def amdgpu_present() -> bool:
    return any(
        (dev / "mem_info_vram_used").is_file()
        for dev in Path("/sys/class/drm").glob("card[0-9]*/device")
    )


def process_tree(pid: int) -> List[int]:
    try:
        root = psutil.Process(pid)
        return [pid] + [c.pid for c in root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return []


def port_listening(port: int) -> bool:
    for conn in psutil.net_connections(kind="tcp"):
        if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port:
            return True
    return False


# --- A user's machine, in a directory -----------------------------------------


class Scenario:
    """One fresh user: an empty HOME, the installed ``gaia``, and its servers."""

    def __init__(self, name: str, hf_home: Optional[Path] = None):
        self.name = name
        self.root = work_root() / name
        if self.root.exists():
            raise RuntimeError(
                f"{self.root} already exists, so this scenario would not start cold."
            )
        self.home = self.root / "home"
        self.gaia_home = self.home / ".gaia"
        self.home.mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV}
        env.update(
            HOME=str(self.home),
            GAIA_HOME=str(self.gaia_home),
            NO_PROXY="localhost,127.0.0.1,::1",
            PYTHONUNBUFFERED="1",
        )
        hf = hf_home or os.environ.get("HF_HOME")
        if hf:
            env["HF_HOME"] = str(hf)
        env.pop("HF_HUB_CACHE", None)
        # GAIA never grants a folder inside the system temp dir, and a runner's
        # TMPDIR can hold the whole work root, so each user gets its own.
        tmp = self.root / "tmp"
        tmp.mkdir()
        env["TMPDIR"] = str(tmp)
        self.env = env
        bindir = Path(sys.executable).parent
        self.gaia_bin = bindir / "gaia"
        if not self.gaia_bin.exists():
            raise RuntimeError(
                f"No `gaia` next to {sys.executable}. Install GAIA into this "
                "interpreter's environment first."
            )

    # -- running things -------------------------------------------------------

    def run(
        self,
        argv: List[str],
        timeout: float = 600,
        check: bool = True,
        extra_env: Optional[Dict[str, str]] = None,
    ) -> subprocess.CompletedProcess:
        env = {**self.env, **(extra_env or {})}
        print(f"$ {' '.join(argv)}", flush=True)
        proc = subprocess.Popen(
            argv,
            env=env,
            cwd=str(self.home),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Say where it stalled: what it printed, and what it was running.
            # Capture the children first: once they are killed their cmdline can
            # already be gone, and the caller needs to know what was running.
            children = psutil.Process(proc.pid).children(recursive=True)
            running = []
            for child in children:
                try:
                    running.append(f"  pid {child.pid}: {' '.join(child.cmdline())}")
                except psutil.Error as e:
                    running.append(f"  pid {child.pid}: gone before it was read ({e})")
            for child in children:
                try:
                    child.kill()
                except psutil.Error:
                    pass
            proc.kill()
            stdout, stderr = proc.communicate()
            # A killed child can stay in the process table for a moment, which
            # on Windows makes an immediate liveness check call it running, so
            # wait for the entries to go before returning to the caller.
            psutil.wait_procs(children, timeout=10)
            output = (stdout or "") + (stderr or "")
            print(output, flush=True)
            raise AssertionError(
                f"`{' '.join(argv)}` still running after {timeout:.0f} s. It was "
                f"running:\n{chr(10).join(running) or '  (no child processes)'}\n"
                f"Its last output:\n{output[-4000:]}"
            ) from None
        result = subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
        output = (result.stdout or "") + (result.stderr or "")
        print(output, flush=True)
        if check and result.returncode != 0:
            raise AssertionError(
                f"`{' '.join(argv)}` exited {result.returncode}:\n{output[-4000:]}"
            )
        result.output = output
        return result

    def gaia(self, *args: str, **kwargs) -> subprocess.CompletedProcess:
        return self.run([str(self.gaia_bin), *args], **kwargs)

    def python(self, code: str, **kwargs) -> subprocess.CompletedProcess:
        return self.run([sys.executable, "-c", code], **kwargs)

    def spawn(
        self, argv: List[str], log_name: str, extra_env: Optional[dict] = None
    ) -> subprocess.Popen:
        log = open(self.root / log_name, "ab")  # noqa: SIM115 - closed with the process
        return subprocess.Popen(
            argv,
            env={**self.env, **(extra_env or {})},
            cwd=str(self.home),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
        )

    # -- GAIA's embedded server -----------------------------------------------

    @property
    def lemonade_dir(self) -> Path:
        return self.gaia_home / "lemonade"

    def state(self) -> Optional[dict]:
        path = self.lemonade_dir / "state.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def last_port(self) -> Optional[int]:
        path = self.lemonade_dir / "last_port.json"
        if not path.is_file():
            return None
        return int(json.loads(path.read_text(encoding="utf-8"))["port"])

    def server(self) -> Tuple[int, int, str]:
        """``(pid, port, api_key)`` of GAIA's running server; fails if none."""
        state = self.state()
        if not state or not psutil.pid_exists(int(state["pid"])):
            raise AssertionError(
                f"GAIA's Lemonade Server is not running (state: {state})."
            )
        return int(state["pid"]), int(state["port"]), state["api_key"]

    def server_running(self) -> Optional[Tuple[int, int]]:
        state = self.state()
        if not state or not psutil.pid_exists(int(state["pid"])):
            return None
        try:
            r = requests.get(
                f"http://localhost:{state['port']}/api/v1/health",
                headers={"Authorization": f"Bearer {state['api_key']}"},
                timeout=5,
            )
        except requests.RequestException:
            return None
        return (int(state["pid"]), int(state["port"])) if r.ok else None

    def api(self, method: str, route: str, **kwargs) -> requests.Response:
        _, port, key = self.server()
        return requests.request(
            method,
            f"http://localhost:{port}/api/v1/{route}",
            headers={"Authorization": f"Bearer {key}"},
            timeout=kwargs.pop("timeout", 60),
            **kwargs,
        )

    def loaded(self) -> Dict[str, int]:
        """``{model: ctx_size}`` for every model GAIA's server has loaded."""
        r = self.api("GET", "health")
        r.raise_for_status()
        out = {}
        for entry in r.json().get("all_models_loaded") or []:
            name = entry.get("model_name") or entry.get("id")
            ctx = (entry.get("recipe_options") or {}).get("ctx_size") or 0
            out[name] = int(ctx)
        return out

    def server_gpu_memory(self) -> int:
        pid, _, _ = self.server()
        return gpu_memory_of(process_tree(pid))

    def daemon_pid(self) -> Optional[int]:
        for path in (self.gaia_home / "host").glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            pid = data.get("pid") if isinstance(data, dict) else None
            if isinstance(pid, int) and psutil.pid_exists(pid):
                return pid
        return None

    # -- leaving the machine clean -------------------------------------------

    def own_processes(self) -> List[psutil.Process]:
        """Every process started from this scenario's directory."""
        marker = str(self.root)
        found = []
        for proc in psutil.process_iter(["pid", "cmdline", "cwd", "environ"]):
            if proc.pid == os.getpid():
                continue
            info = proc.info
            cmd = " ".join(info.get("cmdline") or [])
            env_home = (info.get("environ") or {}).get("HOME", "")
            if (
                marker in cmd
                or (info.get("cwd") or "").startswith(marker)
                or env_home.startswith(marker)
            ):
                found.append(proc)
        return found

    def cleanup(self) -> List[str]:
        """Stop everything this scenario started, keep its logs, delete the rest.

        Returns what had to be killed by force; empty means GAIA shut down on
        its own.
        """
        for argv in (("daemon", "stop"), ("lemonade", "embedded", "stop")):
            try:
                self.gaia(*argv, timeout=120, check=False)
            except subprocess.TimeoutExpired:
                print(f"gaia {' '.join(argv)} timed out during cleanup", flush=True)
        killed = []
        leftovers = self.own_processes()
        for proc in leftovers:
            try:
                killed.append(f"{proc.pid} {' '.join(proc.cmdline())[:160]}")
                proc.send_signal(signal.SIGTERM)
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(leftovers, timeout=15)
        for proc in alive:
            try:
                proc.kill()
            except psutil.NoSuchProcess:
                pass
        dest = artifacts_dir() / self.name
        # Two suites can share a scenario name; the later one must not overwrite.
        n = 2
        while dest.exists():
            dest, n = artifacts_dir() / f"{self.name}-{n}", n + 1
        dest.mkdir(parents=True)
        for pattern in (
            "*.log",
            "**/*.log",
            "**/state.json",
            "**/last_port.json",
            "**/failures/GF-*.json",
        ):
            for path in self.root.glob(pattern):
                if path.is_file() and "models--" not in str(path):
                    # upload-artifact drops hidden paths such as .gaia/.
                    rel = str(path.relative_to(self.root)).replace(".gaia", "dot-gaia")
                    target = dest / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
        shutil.rmtree(self.root, ignore_errors=True)
        return killed
