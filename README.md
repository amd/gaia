# <img src="https://raw.githubusercontent.com/amd/gaia/main/src/gaia/img/gaia.ico" alt="GAIA Logo" width="64" height="64" style="vertical-align: middle;"> AMD GAIA: an AI agent that runs on your PC

[![GAIA CLI Tests](https://github.com/amd/gaia/actions/workflows/test_gaia_cli_linux.yml/badge.svg)](https://github.com/amd/gaia/tree/main/tests "Check out our cli tests")
[![Latest Release](https://img.shields.io/github/v/release/amd/gaia)](https://github.com/amd/gaia/releases/latest "Download the latest release")
[![PyPI](https://img.shields.io/pypi/v/amd-gaia)](https://pypi.org/project/amd-gaia/)
[![GitHub downloads](https://img.shields.io/github/downloads/amd/gaia/total.svg)](https://github.com/amd/gaia/releases)
[![OS - Windows](https://img.shields.io/badge/OS-Windows-blue)](https://amd-gaia.ai/docs/quickstart "Windows installation")
[![OS - Linux](https://img.shields.io/badge/OS-Linux-green)](https://amd-gaia.ai/docs/quickstart "Linux installation")
[![OS - macOS](https://img.shields.io/badge/OS-macOS-lightgrey)](https://amd-gaia.ai/docs/guides/install "macOS installation")
[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-blue?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Discord](https://img.shields.io/badge/Discord-Join%20Community-7289DA?logo=discord&logoColor=white)](https://discord.com/invite/5xXzkMu8Zk)

**GAIA** is a free, open-source (MIT) AI agent from AMD that runs **on your own PC**. It works with your files, documents, code and the web, in a desktop app or a terminal, on Windows, macOS (Apple Silicon) and Linux. Models run locally by default, and cloud models are opt-in. Its engine, **gaiacpp**, is one program of under 35 MB that you can embed in your own app, and Python and C++ SDKs let you build your own agents.

No account and no other AI tool needed.

[![Download for Windows](https://img.shields.io/badge/Download-Windows-0078d4?style=for-the-badge&logo=windows)](https://amd-gaia.ai/#install)
[![Download for macOS](https://img.shields.io/badge/Download-macOS-000000?style=for-the-badge&logo=apple)](https://amd-gaia.ai/#install)
[![Download for Linux](https://img.shields.io/badge/Download-Linux-FCC624?style=for-the-badge&logo=linux&logoColor=black)](https://amd-gaia.ai/#install)

Or install from a terminal, then run `gaia-cli`:

```bash
curl -fsSL https://amd-gaia.ai/install.sh | sh
```

```powershell
irm https://amd-gaia.ai/install.ps1 | iex
```

On Windows, one installer offers the desktop app, the terminal, or both. The [install guide](https://amd-gaia.ai/docs/guides/install) covers every platform, plus `pip`, `uv` and source installs.

---

## See it work

Two real jobs, done by a local model (Qwen4 35B) on one Ryzen AI Max PC with 128 GB of memory. Waiting is sped up, and the videos say by how much.

| [![A solar system you can fly through](https://raw.githubusercontent.com/amd/gaia/main/website/public/demos/solar-system.jpg)](https://assets.amd-gaia.ai/videos/solar-system.mp4) | [![A coffee shop's website](https://raw.githubusercontent.com/amd/gaia/main/website/public/demos/coffee-shop.jpg)](https://assets.amd-gaia.ai/videos/coffee-shop-website.mp4) |
|---|---|
| **[A solar system you can fly through](https://assets.amd-gaia.ai/videos/solar-system.mp4).** One message, 11 minutes. GAIA wrote the page and its music, watched its own tour and fixed the timing. | **[A coffee shop's website, tested like a customer](https://assets.amd-gaia.ai/videos/coffee-shop-website.mp4).** Two messages, a little over three minutes. GAIA built the site from a folder of notes, clicked through it and added the menu it was missing. |

---

## Why GAIA?

| Reason | What it means |
|---|---|
| **Runs on the PC you have** | Windows, Linux or an Apple Silicon Mac, from 8 GB of RAM. You do not need an AMD processor or an NPU. If you have a Ryzen AI PC, GAIA can use its NPU too. |
| **Sets itself up** | No model server to configure and no API key to find. Setup picks a model that fits your memory, downloads it and starts it. |
| **Private by default** | No account and no usage tracking. With a local model, your chats and documents stay on your PC, and once set up, GAIA works without a connection, apart from the web, mail and calendar. |
| **Asks when it matters** | In the desktop app, routine work just runs. Anything that could do lasting harm stops and asks, and says why. Pick a stricter or looser mode at any time. |
| **No meter running** | A local model has no message limit, no subscription and no price per word. |
| **Yours to open up** | Read how it works, change it, teach it new skills or put it inside your own app. |

## What to expect on your PC

Setup picks the model for you, and you can change it. A graphics card with its own memory can change the pick.

| Your PC | Model setup picks | Download | What you get |
|---|---|---|---|
| 8 to 16 GB of RAM | Qwen3.5 2B | About 2.5 GB | Chat, files, code and the web. Good for short, simple jobs. Memory and document search start switched off. |
| 24 GB of RAM or more | Gemma 4 E4B | About 6 GB | Adds answers from your documents, pictures it can read, memory and skills. |
| 64 GB or more with a large integrated GPU, such as Ryzen AI Max, or a 48 GB graphics card | Qwen4 35B | About 44 GB | Adds mail, calendar and spreadsheets, and suits longer jobs, like the two in the videos. |

A model on your PC is usually slower and less capable than the largest cloud models, and small models make more mistakes, so check answers that matter. For a harder job you can choose a cloud model (Fireworks AI or the AMD LLM Gateway) with your own key. Your chat then goes to that provider, and GAIA only switches when you do. See [AI providers](docs/guides/ai-providers.mdx).

To block cloud models entirely, run `gaia config set network_policy local_ai_only`.

GAIA runs on Windows 10/11 (x64), macOS 14 or later (Apple Silicon) and Linux with glibc 2.38 or newer, and needs about 1 GB of disk plus the model.

## What it can do

- **Answers from your documents:** PDFs, Office files and notes, indexed on your PC ([guide](https://amd-gaia.ai/docs/guides/chat))
- **Works on your files and code:** reads, edits and runs commands in the folders you allow
- **Looks things up on the web:** searches and reads pages, with no search key
- **Works while you are away:** reminders, alerts and scheduled summaries, in the desktop app and on Discord ([guide](https://amd-gaia.ai/docs/guides/automations))
- **Mail and calendar:** Gmail or Outlook, with a large local model or a cloud model ([guide](https://amd-gaia.ai/docs/guides/email))
- **Voice and pictures:** talk to it and transcribe recordings, or create images with a larger model ([guide](https://amd-gaia.ai/docs/guides/talk))
- **Learns new tasks:** add a skill, or write one in a `SKILL.md` with no code ([guide](https://amd-gaia.ai/docs/guides/starter-skills))
- **Connects to other tools:** any MCP server ([guide](https://amd-gaia.ai/docs/integrations/mcp))

**[Every feature, by app and by model →](docs/cpp/gaiacpp-features.mdx)**

---

## For developers

| I want to... | Start here |
|--------------|-----------|
| **Embed GAIA** in my own app, behind any OpenAI client, MCP or a script | [Embed GAIA in your app](docs/guides/embed.mdx) |
| **Give my agent GAIA's tools**: files, shell, documents, code search and web search over MCP | `gaiacpp --mcp`, see [MCP](docs/integrations/mcp.mdx) |
| **Use GAIA from Claude Code** as a subagent on a local model | [Claude Code plugins](docs/integrations/claude-code.mdx) |
| **Build my own agent** in Python or C++ | [Build with GAIA](#build-with-gaia), [SDK reference](https://amd-gaia.ai/docs/sdk) |
| **Test and improve an agent** with scored scenarios | [Agent evals](https://amd-gaia.ai/docs/guides/eval), [Composing skills](https://amd-gaia.ai/docs/guides/composing-skills) |

## Build with GAIA

```bash
pip install amd-gaia
```

The package installs the SDK and the `gaia` command. `gaia init` then sets up the model server, a model and the GAIA agent. A minimal agent is a class with a prompt and tools:

```python
from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import tool

class MyAgent(Agent):
    """A simple agent with custom tools."""

    def _get_system_prompt(self) -> str:
        return "You are a helpful assistant."

    def _register_tools(self):
        @tool
        def get_weather(city: str) -> dict:
            """Get weather for a city."""
            return {"city": city, "temperature": 72, "conditions": "Sunny"}

agent = MyAgent()
result = agent.process_query("What's the weather in Austin?")
print(result)
```

**[See the full quickstart guide →](https://amd-gaia.ai/docs/quickstart)**

---

## gaiacpp: the GAIA agent in under 35 MB

`gaiacpp` is the GAIA agent as one native program, with no Python runtime. It reads and writes files, runs shell commands, edits code, searches documents and the web, and remembers, while the model runs separately on the model server.

| | `gaiacpp` | Previous Python agent (historical baseline) |
|---|---|---|
| Size | Under 35 MB on every platform; about 8 to 12 MB compressed | 156 to 169 MB |
| Peak memory over 388 coding tasks | 17 MB at the median, 47 MB at most | About 190 MB after one turn |
| Start-up | Under 50 ms to start and list its tools | About 5 seconds |
| One task, end to end, model time left out | 0.08 s and 11 MB | 5.9 s and 218 MB |

The model and the desktop window run separately and need their own memory. The agent's own memory is its `peak_rss_mb`, measured on Linux over tasks of up to 297 steps; CI fails a build where a scripted run passes 128 MB or the median passes 30 MB. Start-up was timed on Windows. See [How these were measured](docs/guides/embed.mdx#why-gaiacpp).

It runs the way you need it: `gaiacpp` in a terminal, `gaiacpp -p` for scripts, `gaiacpp serve` as an OpenAI-compatible server, `gaiacpp --mcp` for another agent, and as the agent of the desktop app and the terminal UI. Every [release](https://github.com/amd/gaia/releases) carries it for Windows x64, Linux x64 and macOS on Apple Silicon. See the [gaiacpp guide](docs/cpp/gaia-agent.mdx).

The desktop app, terminal UI and GAIA CLI run [`gaiacpp`](cpp/agents/gaiacpp/).
The [Python client](src/gaia/gaiacpp_client/) exposes `gaiapy.run` for a single task
and `gaiapy.Session` for conversation, approvals and cancellation. See the
[installation and migration guide](docs/reference/harnesses.mdx).

---

## C++ Framework

`gaiacpp` is built on a C++17 port of the GAIA base agent framework, under [`cpp/`](cpp/README.md). It implements the same agent loop, tool registry, and MCP client interface without any Python dependency — suitable for embedding in native applications or resource-constrained environments.

```cpp
#include <gaia/agent.h>

class MyAgent : public gaia::Agent {
protected:
    std::string getSystemPrompt() const override {
        return "You are a helpful assistant.";
    }
};
```

**[C++ build and usage instructions →](cpp/README.md)**

---

## Documentation

- **[Quickstart](https://amd-gaia.ai/docs/quickstart)** — Install the SDK and build a first agent
- **[SDK Reference](https://amd-gaia.ai/docs/sdk)** — Complete API documentation
- **[Guides](https://amd-gaia.ai/docs/guides)** — Chat, Voice, RAG, and more
- **[FAQ](https://amd-gaia.ai/docs/reference/faq)** — Frequently asked questions

---

## Releases

See the full [Release Notes](https://amd-gaia.ai/docs/releases) on the documentation site, or browse [GitHub Releases](https://github.com/amd/gaia/releases). GAIA is on version 0.x: a stable release ships only after its tests, installer checks and a maintainer's approval, and a minor release can change an API. See [Releases and stability](docs/reference/stability.mdx).

### Release Process

To publish a new release (e.g. `v0.17.0`), create a release PR that updates these 3 files:

| # | File | What to change |
|---|------|----------------|
| 1 | `src/gaia/version.py` | Set `__version__ = "0.17.0"` |
| 2 | `docs/releases/v0.17.0.mdx` | Create release notes (see [format guide](https://amd-gaia.ai/docs/releases)) |
| 3 | `docs/docs.json` | Add `"releases/v0.17.0"` to the Releases tab pages array |

Then run `python util/release_versions.py --stamp`. It writes every version field that follows `version.py`, including the `docs.json` navbar label, the Agent UI package, and the Terminal UI's hub manifest; lint fails if one drifts. Commit what it changed with the PR, then merge and tag:

```bash
git tag v0.17.0 && git push origin v0.17.0
```

CI validates all three files are consistent with the tag before publishing to [GitHub Releases](https://github.com/amd/gaia/releases) and [PyPI](https://pypi.org/project/amd-gaia/).

---

## Contributing

We welcome contributions! See our [Contributing Guide](CONTRIBUTING.md) for details.

- **Build agents** in your own repository using GAIA as a dependency
- **Improve the framework** — check [GitHub Issues](https://github.com/amd/gaia/issues) for open tasks
- **Add documentation** — examples, tutorials, and guides

---

## Contact

- **Email**: [gaia@amd.com](mailto:gaia@amd.com)
- **Discord**: [Join our community](https://discord.com/invite/5xXzkMu8Zk)
- **Issues**: [GitHub Issues](https://github.com/amd/gaia/issues)

---

## License

[MIT License](./LICENSE.md)

Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
SPDX-License-Identifier: MIT
