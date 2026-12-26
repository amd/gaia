# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Build the checked-out native agent and pin it for the following CI steps."""

import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(build_dir: Path) -> Path:
    """Build just the agent, with one known output for Ninja and Visual Studio."""
    output = build_dir / "bin"
    configure = [
        "cmake",
        "-S",
        str(ROOT / "cpp"),
        "-B",
        str(build_dir),
        "-DCMAKE_BUILD_TYPE=Release",
        "-DGAIA_BUILD_TESTS=OFF",
        "-DGAIA_BUILD_INTEGRATION_TESTS=OFF",
        "-DGAIA_BUILD_EXAMPLES=OFF",
        "-DGAIA_BUILD_TUI=OFF",
        "-DGAIA_BUILD_GAIA_AGENT=ON",
        f"-DCMAKE_RUNTIME_OUTPUT_DIRECTORY_RELEASE={output.as_posix()}",
    ]
    if os.name == "nt":
        # Only the executable goes to the lab. Use the same runtime and
        # OpenSSL triplet as build_agents.yml so no runner DLLs are needed.
        vcpkg = Path(os.environ["VCPKG_INSTALLATION_ROOT"])
        toolchain = vcpkg / "scripts/buildsystems/vcpkg.cmake"
        configure.extend(
            [
                "-DBUILD_SHARED_LIBS=OFF",
                "-DGAIA_STATIC_CXX_RUNTIME=ON",
                "-DVCPKG_MANIFEST_MODE=OFF",
                "-DVCPKG_TARGET_TRIPLET=x64-windows-static",
                f"-DVCPKG_OVERLAY_TRIPLETS={(ROOT / 'cpp/triplets').as_posix()}",
                f"-DCMAKE_TOOLCHAIN_FILE={toolchain.as_posix()}",
            ]
        )
    subprocess.run(configure, check=True, timeout=300)
    subprocess.run(
        [
            "cmake",
            "--build",
            str(build_dir),
            "--config",
            "Release",
            "--target",
            "gaiacpp",
            "--parallel",
            "3",
        ],
        check=True,
        timeout=32 * 60,
    )
    binary = output / ("gaiacpp.exe" if os.name == "nt" else "gaiacpp")
    subprocess.run([str(binary), "--version"], check=True, timeout=30)
    return binary


def main() -> None:
    env = Path(os.environ["GITHUB_ENV"])
    # Never discover last night's executable in a reused runner workspace.
    directory = tempfile.mkdtemp(dir=os.environ["RUNNER_TEMP"], prefix="gaia-eval-")
    binary = build(Path(directory).resolve())
    with env.open("a", encoding="utf-8") as stream:
        print(f"GAIA_BENCH_GAIACPP={binary}", file=stream)


if __name__ == "__main__":
    main()
