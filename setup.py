# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import re

from setuptools import setup

with open("src/gaia/version.py", encoding="utf-8") as fp:
    version_content = fp.read()
    version_match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', version_content)
    if not version_match:
        raise ValueError("Unable to find version string in version.py")
    gaia_version = version_match.group(1)

# Standalone AMD agent wheels ('gaia-agent-<id>'), read statically by
# util/list_agent_packages.py for build_agent_package.yml and
# util/publish_agents_to_hub.py. Deliberately NOT an extras_require entry: the
# wheels are not on PyPI, and an 'amd-gaia[agents]' extra naming them made pip
# silently downgrade amd-gaia to the newest release without the extra (#2240).
AGENT_WHEEL_PACKAGES = [
    "gaia-agent-gaia",
]

setup(
    name="amd-gaia",
    version=gaia_version,
    description=(
        "AMD GAIA: open-source agent framework and SDK for building, running "
        "and embedding local AI agents."
    ),
    author="AMD",
    url="https://github.com/amd/gaia",
    project_urls={
        "Homepage": "https://amd-gaia.ai",
        "Documentation": "https://amd-gaia.ai/docs",
        "Release notes": "https://amd-gaia.ai/docs/releases",
        "Issues": "https://github.com/amd/gaia/issues",
    },
    keywords=[
        "ai-agents",
        "local-ai",
        "agent-framework",
        "agent-harness",
        "agent-sdk",
        "local-llm",
        "mcp",
        "rag",
        "amd",
        "ryzen-ai",
    ],
    license="MIT",
    license_files=["LICENSE.md", "THIRD_PARTY_NOTICES.md", "licenses/*"],
    package_dir={"": "src"},
    packages=[
        "gaia",
        "gaia.gaiacpp_client",
        "gaia.llm",
        "gaia.llm.providers",
        "gaia.audio",
        "gaia.automations",
        "gaia.chat",
        "gaia.schedule",
        "gaia.daemon",
        "gaia.daemon.custody",
        "gaia.daemon.scheduler",
        "gaia.daemon.sidecars",
        "gaia.ui",
        "gaia.ui.routers",
        "gaia.ui.devices",
        "gaia.ui.sidecar",
        "gaia.sidecar",
        "gaia.database",
        "gaia.talk",
        "gaia.testing",
        "gaia.utils",
        "gaia.apps",
        "gaia.apps.llm",
        "gaia.eval",
        "gaia.engineering",
        "gaia.eval.bench",
        "gaia.eval.retrieval",
        "gaia.eval.memory",
        "gaia.eval.code_retrieval",
        "gaia.installer",
        "gaia.hub",
        "gaia.rag",
        "gaia.mcp",
        "gaia.mcp.client",
        "gaia.mcp.client.transports",
        "gaia.mcp.servers",
        "gaia.agents",
        "gaia.agents.base",
        "gaia.agents.tools",
        "gaia.agents.tools._calendar",
        "gaia.agents.tools._email",
        "gaia.governance",
        "gaia.factory",
        "gaia.factory.harvest",
        "gaia.sd",
        "gaia.vlm",
        "gaia.api",
        "gaia.filesystem",
        "gaia.scratchpad",
        "gaia.web",
        "gaia.browser",
        "gaia.code_index",
        "gaia.apps.webui",
        "gaia.messaging",
        "gaia.messaging.slack",
        "gaia.messaging.discord",
        "gaia.connectors",
        "gaia.connectors.catalog",
        "gaia.connectors.providers",
        "gaia.computer",
        "gaia.computer.providers",
        "gaia.computer.providers.windows",
        "gaia.skills",
        "gaia.skills.audit",
    ],
    package_data={
        "gaia": ["harness_modes.json"],
        "gaia.ui": ["csp.json", "release_highlights.json"],
        "gaia.eval.memory": ["scenarios/*.yaml"],
        "gaia.eval.bench": ["swebench_verified_ids.json"],
        # Browser-mode Agent UI bundle. Recursive globs in package_data are
        # unreliable across setuptools versions, so we list shallow patterns
        # here and back them up with `recursive-include` in MANIFEST.in. The
        # CI verifier (util/verify_wheel_dist.py) enforces that the wheel
        # actually contains these entries before publish.
        "gaia.apps.webui": [
            "src/assets/gaia-eyes.png",
            "dist/index.html",
            "dist/*.svg",
            "dist/*.png",
            "dist/*.ico",
            "dist/*.webmanifest",
            "dist/*.json",
            "dist/*.txt",
            "dist/*.js",
            "dist/assets/*",
            "dist/icons/*",
        ],
    },
    install_requires=[
        # Staged by #382 for the Lemonade Realtime transcription work in #372.
        # OpenAI 1.58.0 is the first release with Realtime API support.
        "openai>=1.58.0",
        "pydantic>=2.9.2",
        # BatchStep needs the backported TypedDict with Pydantic on Python 3.10/3.11.
        "typing_extensions>=4.12.2",
        # Core imports these directly; never rely on a heavier dep pulling them in.
        "pyyaml>=6.0.1",
        "numpy>=1.24.0",
        "psutil>=5.9.0",
        "python-dateutil>=2.8.2",
        "python-dotenv",
        "aiohttp",
        "rich",
        # 2.32.3 added HTTPAdapter.build_connection_pool_key_attributes, which
        # PinnedIPAdapter overrides to set the TLS SNI while pinning the IP.
        # 2.32.2 is specifically unusable: it routes through
        # get_connection_with_tls_context but has no such hook, so the SNI
        # would silently revert to the pinned IP.
        "requests>=2.32.3",
        # gaia.utils.text_decoding detects Windows-1256 / Shift-JIS / GBK text
        # files with it, for the file tools, the Agent UI preview and RAG.
        "charset-normalizer>=3.0",
        # <1.0: openai checks any imported httpx for httpx.Timeout, which the
        # 1.0 pre-releases removed, so `pip install --pre` broke every chat turn.
        "httpx>=0.27.0,<1.0",
        "httpcore>=1.0,<2.0",
        "idna>=3.0",
        # HTTPS trusts the OS certificate store (gaia.tls), so a corporate
        # TLS-inspecting proxy's root works as it does for pip. 0.10 also
        # honours CA files loaded on top (certifi), so nothing stops verifying.
        "truststore>=0.10.3",
        # 4.10 tells script and style text apart from page text.
        "beautifulsoup4>=4.10",
        # watchdog 7.0.0 starves Windows change delivery while a neighbouring
        # file is written continuously; stay on the known-good 6.x line until
        # upstream fixes its DirectoryChangeReader.
        "watchdog>=2.1.0,<7",
        "pillow>=9.0.0",
        # Cron-based scheduler (issue #892): apscheduler drives the daemon;
        # tomli/tomli-w read+write ~/.gaia/schedules.toml (tomllib is stdlib on 3.11+).
        # <4: APScheduler 4 drops apscheduler.schedulers/.events, which gaia.schedule imports.
        "apscheduler>=3.10.0,<4.0",
        # Agent UI schedules run "daily at 9am" in the PC's own time zone;
        # tzlocal names it (IANA) and pulls in tzdata on Windows for zoneinfo.
        "tzlocal>=4.0",
        "tomli-w>=1.0.0",
        "tomli>=2.0.0; python_version < '3.11'",
        # gaia connectors is a base CLI command; keyring is its OS credential store (OAuth tokens #915). #1621
        "keyring>=24.0.0,<26.0.0",
        # The Discord bridge is set up from the TUI and Agent UI, whose installs
        # never add extras; it needs only aiohttp (already core) and audioop-lts on 3.13+.
        "discord.py>=2.7,<3",
        "tavily-python>=0.5.0",
        # Gateway Claude models (amd.Claude-*) call the gateway's Anthropic
        # route through this SDK, so a base install can pick one. 0.49 is the
        # first to export Omit, which keeps Anthropic credentials off that wire.
        "anthropic>=0.49.0,<3.0.0",
        # Ed25519 signature verification for `gaia skill install` (#2467). Core,
        # not an extra: a skill's security tier rests on its signature, and a
        # build that cannot verify one would have to either refuse every signed
        # skill or skip the check — neither is acceptable for a base install.
        # Intel Macs stay <49: 49+ has no x86_64 macOS wheel and its sdist needs
        # Rust. Elsewhere 49 is the floor: older releases carry known advisories.
        "cryptography>=49.0.0; sys_platform != 'darwin' or platform_machine != 'x86_64'",
        "cryptography>=42.0.0,<49; sys_platform == 'darwin' and platform_machine == 'x86_64'",
        # gaia.daemon locks the sidecar launch-secret file down with an
        # owner-only NTFS DACL (#2250) — chmod 0600 is inert on Windows. Core,
        # not an extra: without win32security the daemon cannot spawn ANY
        # sidecar. Distinct from keyring's pywin32-ctypes, which has no
        # win32security module.
        'pywin32; sys_platform == "win32"',
        # `gaia init` evaluates the extras' platform markers with it. 22 is the
        # first release that normalizes extra names when evaluating a marker.
        "packaging>=22.0",
    ],
    extras_require={
        # Live-browser automation (BrowserUseToolsMixin). Deliberately an
        # extra, not core: Playwright downloads a ~200 MB Chromium, which no
        # user who never drives a browser should pay for. The mixin registers
        # nothing when it is absent.
        "browser": [
            "playwright>=1.45.0",
        ],
        # Computer use (gaia.computer): the Windows providers' COM, audio and
        # media-session bindings. Windows only today; elsewhere computer use is
        # not offered and this installs nothing.
        "computer": [
            'comtypes>=1.4; sys_platform == "win32"',
            'pycaw>=20240316; sys_platform == "win32"',
            'winrt-runtime>=3.0; sys_platform == "win32"',
            'winrt-Windows.Media.Control>=3.0; sys_platform == "win32"',
            'winrt-Windows.Media.Ocr>=3.0; sys_platform == "win32"',
            'winrt-Windows.Graphics.Imaging>=3.0; sys_platform == "win32"',
        ],
        "image": [
            "term-image>=0.7.0,<0.8",
        ],
        "api": [
            "fastapi>=0.115.0",
            # <1.46: it made get_logger args keyword-only; FastAPI 0.165.1 passes them positionally.
            "opentelemetry-api<1.46",
            "uvicorn>=0.32.0",
            "python-multipart>=0.0.9",
            # Async client for the /v1/<agent>/* daemon relay (#2178): the API
            # server streams SSE from the daemon unbuffered via httpx. This is
            # the sole path to agent surfaces now — no agent is mounted
            # in-process (#2176), so [api] carries no per-agent deps (keyring is
            # already a core install_requires dep for `gaia connectors`, #1621).
            # <1.0: httpx 1.0 drops the top-level get()/HTTPError/ConnectError GAIA calls.
            "httpx>=0.27.0,<1.0",
            # The daemon relies on psutil for every liveness check and
            # _check_daemon_deps refuses to start without it. Also core; kept
            # here so [api] alone still names every daemon dep.
            "psutil>=5.9.0",
        ],
        "ui": [
            "fastapi>=0.115.0",
            # <1.46: it made get_logger args keyword-only; FastAPI 0.165.1 passes them positionally.
            "opentelemetry-api<1.46",
            "uvicorn>=0.32.0",
            "python-multipart>=0.0.9",
            "httpx>=0.27.0,<1.0",
            "psutil>=5.9.0",
            # OAuth connections (issue #915): keyring stores refresh tokens in
            # the OS credential store (macOS Keychain, Windows DPAPI, Linux
            # SecretService). Pinned upper bound per supply-chain advisory.
            "keyring>=24.0.0,<26.0.0",
            # RAG runtime deps — gaia.rag.sdk uses pypdf/pypdfium2/numpy and
            # embeds via Lemonade (NOT sentence-transformers). See #845.
            # Version specifiers match the standalone "rag" extra.
            "numpy>=1.24.0",
            "pypdfium2>=5.0.0,<6",
            "pypdf>=6.21.0",
            "python-pptx>=0.6.21",
            "python-docx>=1.1.0",
            "openpyxl>=3.1.0",
            "reportlab>=4.0.0",
            # No torch / sentence-transformers: every model the UI uses is
            # served by Lemonade.
        ],
        # Speaker diarization. Its own extra: this is a
        # ~29 MB native wheel (Apache-2.0; the onnxruntime it vendors is MIT)
        # with no torch in it, and the frozen agent needs it BUNDLED — the
        # lazy pip-install path cannot work inside a PyInstaller app, where
        # sys.executable is the .exe rather than an interpreter.
        "diarize": [
            "sherpa-onnx>=1.13,<3",
        ],
        # Fetches videos from links. Installed on first use in a source install;
        # a frozen build has to bundle it, as with diarize above.
        "media-url": [
            "yt-dlp>=2025.1.1",
        ],
        "mcp": [
            # Supports mcp 2.x: its public MCPServer API replaced
            # mcp.server.fastmcp (FastMCP). Keep the upper bound below the next
            # incompatible major release.
            "mcp>=2.0.0,<3.0",
            "starlette",
            "uvicorn",
        ],
        "telegram": [
            "psutil>=5.9.0",
        ],
        "slack": [
            "slack-sdk>=3.27",
            "psutil>=5.9.0",
        ],
        "dev": [
            "pytest",
            "pytest-cov",
            "pytest-mock",
            "pytest-asyncio",
            "pytest-xdist",
            "pyfakefs",
            "matplotlib",
            "black",
            "pylint",
            "isort",
            "flake8",
            "mypy",
            "bandit",
            # CVSS 4.0 scoring for the security-audit workflow (util/cvss4.py,
            # util/findings_to_sarif.py). Pinned: its 4.0 scores match the FIRST
            # v4 calculator, which the audit's scores must agree with.
            "cvss>=3.6,<4.0",
            "responses",
            "requests",
            # gaia.connectors runtime deps surfaced in [dev] so that
            # `pip install -e ".[dev]"` is sufficient to run the unit suite
            # without pulling in the heavier [ui] extra.
            "httpx>=0.27.0,<0.30.0",
            "respx>=0.21.0,<0.24.0",
            "keyring>=24.0.0,<26.0.0",
            # Tokenizer proxy for the tool-prompt cost harness (#1448,
            # gaia.eval.tool_cost) so the budget test can count tokens.
            "tiktoken>=0.7.0,<1.0.0",
        ],
        "eval": [
            "numpy>=2.0,<2.3.0",
            "pypdf>=6.21.0",
            "reportlab",
            # Tool-prompt cost measurement (#1448): tiktoken cl100k_base proxy.
            "tiktoken>=0.7.0,<1.0.0",
            # Wikipedia distractors for `gaia eval retrieval` scale tiers (parquet).
            "pyarrow",
        ],
        # Microphone and speaker I/O for `gaia talk`. Speech recognition
        # (Whisper) and voice output (Kokoro) both run inside Lemonade Server,
        # so this extra carries no model runtime — do NOT add torch, whisper or
        # kokoro back here.
        "talk": [
            "sounddevice",
            # WebSocket transport for the Lemonade Realtime transcription work
            # tracked in #372; #382 stages the packaging dependency first.
            "websockets",
        ],
        # The scheduler's Windows notification sink (`--sink notification`).
        # Without it the sink shows a message box that waits for a click.
        # No win32 marker: `gaia init` refuses a platform marker on an extra.
        "notify": [
            "plyer>=2.1.0,<3",
        ],
        "youtube": [
            "llama-index-readers-youtube-transcript",
        ],
        "rag": [
            # RAG embeds via Lemonade, not sentence-transformers — do NOT add it.
            # Vector search is exact numpy (gaia.utils.vector_index): do not add
            # faiss-cpu back, its Linux wheel vendors LGPL/GPL Fortran runtimes.
            "numpy>=1.24.0",
            # PDF rendering and image extraction (PDFium; Apache-2.0/BSD-3).
            # PyMuPDF is AGPL-3.0 and must not come back.
            "pypdfium2>=5.0.0,<6",
            "pypdf>=6.21.0",
            # Reading AND writing the common office formats. The read half is
            # what RAG needs; the write half is what the document skills need,
            # and this is the extra `gaia init --profile chat` installs. Without
            # openpyxl and reportlab the pdf and xlsx skills load fine and then
            # cannot do their job — the agent hand-writes raw PDF and raw OOXML
            # instead, which works and is not a plan.
            "python-pptx>=0.6.21",
            "python-docx>=1.1.0",
            "openpyxl>=3.1.0",
            "reportlab>=4.0.0",
        ],
        "lint": [
            "black",
            "pylint",
            "isort",
            "flake8",
            "mypy",
            "bandit",
        ],
        # Agent Hub packaging/publishing toolchain (issues #1093, #1179):
        # 'gaia agent pack' shells out to 'python -m build', 'gaia agent publish'
        # to 'twine upload'. Kept out of [dev] so the unit suite stays lean.
        # install with 'pip install "amd-gaia[publish]"' to package an agent.
        "publish": [
            "build>=1.0.0",
            # Agent pyprojects build with setuptools; `build --no-isolation` needs it here.
            "setuptools>=61.0",
            "twine>=5.0.0",
        ],
        # NOTE: no 'agent-<id>' / 'agents' extras here -- see
        # AGENT_WHEEL_PACKAGES above for why (#2240) and where that list
        # actually lives now. Install an agent from source until the wheels
        # are published:
        #   uv pip install "gaia-agent-<id> @ git+https://github.com/amd/gaia.git#subdirectory=hub/agents/<id>/python"
        # (see gaia.agents.install_hints.source_install_command).
    },
    classifiers=[
        "Development Status :: 4 - Beta",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Topic :: Scientific/Engineering :: Artificial Intelligence",
    ],
    entry_points={
        "console_scripts": [
            "gaia = gaia.cli:main",
            "gaia-mcp = gaia.mcp.mcp_bridge:main",
        ]
    },
    python_requires=">=3.10",
    long_description=open("README.md", "r", encoding="utf-8").read(),
    long_description_content_type="text/markdown",
    include_package_data=True,
)
