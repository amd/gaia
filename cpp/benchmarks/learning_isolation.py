# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Run disposable project tests on a copy in a networkless Linux namespace.

Only the designated project and optional toolchain tree are mounted from
outside the OS, both read-only. Never execute candidate code on the host.
Works with bubblewrap in Linux or in a named WSL distribution on Windows.
"""

import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path


def linux_path(path):
    path = path.resolve(strict=True).as_posix()
    if os.name != "nt":
        return path
    if not re.match(r"^[A-Za-z]:/", path):
        raise ValueError("Use a local drive for the evaluation workspace")
    return f"/mnt/{path[0].lower()}{path[2:]}"


def sandbox_args(tools=None, distro="Ubuntu"):
    args = ["wsl.exe", "-d", distro, "--exec"] if os.name == "nt" else []
    args += [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/work",
    ]
    for directory in ("/usr", "/bin", "/lib", "/lib64"):
        args += ["--ro-bind", directory, directory]
    if tools:
        if not tools.startswith("/") or tools == "/" or ".." in tools.split("/"):
            raise ValueError("Use an absolute Linux toolchain directory")
        args += [
            "--ro-bind",
            tools,
            "/tools",
            "--setenv",
            "KW_CODING_ENVS",
            "/tools/coding-envs",
        ]
    for key, value in {
        "HOME": "/tmp",
        "LANG": "C.UTF-8",
        "PATH": "/tools/go/bin:/tools/package/bin:/usr/local/bin:/usr/bin:/bin",
        "GOCACHE": "/tmp/go-cache",
        "GOMAXPROCS": "3",
        "GOTOOLCHAIN": "local",
        "GOFLAGS": "-p=3",
        "OMP_NUM_THREADS": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }.items():
        args += ["--setenv", key, value]
    return args


def isolated(project, script, *, tools=None, distro="Ubuntu", timeout=150):
    """script is the trusted grader. Never include model text in its source."""
    project = Path(project)
    if project.is_symlink() or not project.is_dir():
        raise ValueError("The project must be a real directory")
    args = sandbox_args(tools, distro)
    args += [
        "--chdir",
        "/work",
        "--ro-bind",
        linux_path(project),
        "/input",
        "/usr/bin/python3",
        "-I",
        "-",
    ]
    setup = """
import os, resource, shutil
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_NOFILE, (512, 512))
resource.setrlimit(resource.RLIMIT_CPU, (90, 90))
shutil.copytree('/input', '/work/project', symlinks=True)
resource.setrlimit(resource.RLIMIT_FSIZE, (128 << 20, 128 << 20))
os.chdir('/work/project')
"""
    # Feeding the grader over stdin keeps it out of both argv and the project.
    return subprocess.run(
        args,
        input=(setup + "\n" + script).encode("utf-8"),
        capture_output=True,
        timeout=timeout,
        check=False,
    )


@contextmanager
def staged_project(project, base):
    """Use one real working directory across turns and replace its contents.

    Each driver stages a pristine project under its own disposable run root.
    Keep the directory identity fixed for both arms, just as a user would
    reuse an analysis workspace. Return the files to the original scratch
    folder for independent grading. Never mount another trial's files.
    """
    base = base.resolve(strict=True)
    if project.is_symlink() or project.parent.is_symlink() or not project.is_dir():
        raise ValueError("Expected an isolated project directory")
    project = project.resolve(strict=True)
    work = base / "active-workspace"
    if (
        base.parent == base
        or project.parent.parent != base
        or project.name != "project"
        or project.parent == work
        or work.is_symlink()
    ):
        raise ValueError("Expected this run's scratch tree")
    work.mkdir(exist_ok=True)
    if work.resolve(strict=True) != work or any(work.iterdir()):
        raise ValueError("Workspace contains another trial's files")
    try:
        for child in list(project.iterdir()):
            child.rename(work / child.name)
        yield work
    finally:
        for child in list(work.iterdir()):
            target = project / child.name
            if target.exists() or target.is_symlink():
                raise RuntimeError("Scratch contents changed during the trial")
            child.rename(target)


def public_research_args(project, home, prompt):
    """The sole networked trial uses a fixed public question and no input files."""
    import hashlib

    expected = "f83fbd62bb00048ac515d0fd893e6719f1b3807759adf3eddc9d0508e7f41a9f"
    if (
        hashlib.sha256(prompt.encode()).hexdigest() != expected
        or any(project.iterdir())
        or any(home.iterdir())
    ):
        raise ValueError(
            "Only the public v0.9.0 research prompt in empty folders can use the web"
        )
    # The worker enables web search, fetch and a single Markdown output.
    # All code and document workloads keep their isolated network namespace.
    args = ["--share-net"]
    for name in ("/etc/resolv.conf", "/etc/ssl/certs"):
        args += ["--ro-bind", name, name]
    return args


def agent_turn(
    binary,
    project,
    home,
    prompt,
    learn,
    *,
    tools=None,
    python_env=None,
    python_path=(),
    steps=30,
    session=None,
    timeout=1800,
    surface="project",
):
    """Execute one turn in its own process, with only the chosen scratch tree writable.

    Must be called by the Linux driver via learning_bridge. Inherited stdin
    and stdout carry model traffic only. The benchmark writes to files/stderr.
    """
    import json
    import tempfile

    if os.name != "posix" or not Path("/usr/bin/bwrap").is_file():
        raise RuntimeError("Linux with bubblewrap is required. No host execution.")
    for directory in (project, home):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Expected dedicated scratch directories")
    if project.resolve() == home.resolve():
        raise ValueError("Use separate project and memory roots")
    with tempfile.TemporaryDirectory(prefix="gaia-request-") as temp:
        spec = Path(temp) / "request"
        receipt = Path(temp) / "receipt"
        spec.write_text(
            json.dumps(
                dict(
                    prompt=prompt,
                    learn=learn,
                    steps=steps,
                    session=session,
                    surface=surface,
                )
            ),
            encoding="utf8",
        )
        receipt.touch()
        args = sandbox_args(tools=tools)
        if surface == "public_research":
            if tools or python_env or python_path:
                raise ValueError("Do not mount tools for a public web task")
            args += public_research_args(project, home, prompt)
        # The sandbox starts with an empty environment. Pass only the window
        # advertised by the selected model, never host configuration or paths.
        if window := os.environ.get("GAIA_BENCH_WINDOW"):
            if (
                not window.isascii()
                or not window.isdecimal()
                or not 1024 <= int(window) <= 2**31 - 1
            ):
                raise ValueError("Expected an active context size in tokens")
            args += ["--setenv", "GAIA_BENCH_WINDOW", window]
        if python_env:
            if not tools or not re.fullmatch("py-[0-9a-f]{16}", python_env):
                raise ValueError("Expected a reference environment name")
            if not (Path(tools) / "coding-envs" / python_env / "bin/python").is_file():
                raise ValueError("Missing pinned Python environment")
            path = args.index("PATH") + 1
            args[path] = f"/tools/coding-envs/{python_env}/bin:" + args[path]
        if python_path:
            for name in python_path:
                if (
                    not re.fullmatch(r"[a-zA-Z0-9_./-]+", name)
                    or name.startswith("/")
                    or ".." in name.split("/")
                ):
                    raise ValueError("Expected a relative Python import path")
            args += [
                "--setenv",
                "PYTHONPATH",
                ":".join(f"/project/{n}" for n in python_path),
            ]
        for module in (
            "learning_eval",
            "learning_transforms",
            "learning_bridge",
            "learning_worker",
        ):
            file = Path(__file__).resolve().with_name(module + ".py")
            args += ["--ro-bind", str(file), "/bench/" + file.name]
        args += [
            "--ro-bind",
            str(binary.resolve(strict=True)),
            "/bench/gaiacpp",
            "--ro-bind",
            str(spec),
            "/bench/request",
            "--bind",
            str(receipt),
            "/bench/receipt",
            "--bind",
            str(project.resolve()),
            "/project",
            "--bind",
            str(home.resolve()),
            "/state",
            "--chdir",
            "/project",
            "/usr/bin/python3",
            "-u",
            "-I",
            "/bench/learning_worker.py",
        ]
        subprocess.run(args, check=True, timeout=timeout)
        if receipt.stat().st_size > (4 << 20):
            raise RuntimeError("Unexpected worker output size")
        return json.loads(receipt.read_text(encoding="utf8"))
