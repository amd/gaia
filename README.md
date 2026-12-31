# <img src="https://raw.githubusercontent.com/amd/gaia/main/src/gaia/img/gaia.ico" alt="GAIA Logo" width="64" height="64" style="vertical-align: middle;"> AMD GAIA: an AI agent that runs on your PC

**GAIA** is a free, open-source (MIT) AI agent from AMD that runs **on your own PC**. It works with your files, documents, code and the web, in a desktop app or a terminal, on Windows, macOS (Apple Silicon) and Linux. Models run locally by default, and cloud models are opt-in. Its engine, **gaiacpp**, is one program of under 35 MB that you can embed in your own app, and Python and C++ SDKs let you build your own agents.

No account or subscription needed.

[![GAIA CLI Tests](https://github.com/amd/gaia/actions/workflows/test_gaia_cli_linux.yml/badge.svg)](https://github.com/amd/gaia/tree/main/tests "Check out our cli tests")
[![Latest Release](https://img.shields.io/github/v/release/amd/gaia)](https://github.com/amd/gaia/releases/latest "Download the latest release")
[![PyPI](https://img.shields.io/pypi/v/amd-gaia)](https://pypi.org/project/amd-gaia/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Discord](https://img.shields.io/badge/Discord-Join%20Community-7289DA?logo=discord&logoColor=white)](https://discord.com/invite/5xXzkMu8Zk)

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

GAIA v0.28.2 did both jobs with Qwen4 35B, a model running on the PC itself: a Ryzen AI Max+ 395 with 128 GB. Waiting is sped up, and the videos show by how much. Smaller PCs run smaller models, which suit shorter jobs.

| [![A solar system you can fly through](https://raw.githubusercontent.com/amd/gaia/a6078f9b475512e1a88e0d9046d0465d9a776960/website/public/demos/solar-system.jpg)](https://assets.amd-gaia.ai/videos/solar-system.mp4) | [![A coffee shop's website](https://raw.githubusercontent.com/amd/gaia/a6078f9b475512e1a88e0d9046d0465d9a776960/website/public/demos/coffee-shop.jpg)](https://assets.amd-gaia.ai/videos/coffee-shop-website.mp4) |
|---|---|
| **[A solar system you can fly through](https://assets.amd-gaia.ai/videos/solar-system.mp4).** One message, 11 minutes. GAIA wrote the page and its music, watched its own tour and fixed the timing. Made with Qwen4 35B on Loom, an experimental option you can choose. | **[A coffee shop's website, tested like a customer](https://assets.amd-gaia.ai/videos/coffee-shop-website.mp4).** Two messages. GAIA built the site from a folder of notes, clicked through it and added the menu it was missing. Made with the standard Qwen4 35B. |

---

## Why GAIA?

| Reason | What it means |
|---|---|
| **Private by default** | With a local model, your chats and documents stay on your PC. There is no usage tracking, and one setting blocks cloud models. After setup, local chat works offline. Web searches, downloads and connected services need internet access. |
| **No usage fees** | A local model has no message limits and no subscription, and you do not pay per use. |
| **Runs on the PC you have** | Windows, Linux or an Apple Silicon Mac, from 8 GB of RAM. You do not need an AMD processor or an NPU. GAIA can use the XDNA2 NPU in Ryzen AI 300, 400 and Max series PCs. |
| **Sets itself up** | You do not need an API key. Setup picks a model that fits your memory, downloads it and runs it on your PC with [Lemonade](https://lemonade-server.ai/). |
| **Asks before risky steps** | In the desktop app, GAIA does routine work on its own and asks you first before risky steps, such as deleting data or sending a message. Smaller models ask more often. You can change this in Settings. |
| **Open source** | You can read the code, change it, add skills or use it in your own app. |

## What to expect on your PC

Setup picks a model that fits your memory and turns on the parts of GAIA that model can handle. You can change both.

| Your PC | Model | GAIA mode | Download | Works well for |
|---|---|---|---|---|
| 8 or 16 GB of RAM | Qwen3.5 2B | Light: chat, files and the web | About 2.5 GB | Summarizing a short report, finding facts on a web page, and simple questions about a small sales file. It passed about one in three of our everyday test runs, so check its answers. It is too small for coding and large spreadsheets. |
| 32 GB of RAM | Gemma 4 E4B | Balanced: adds document search, reading pictures, memory and skills | About 6 GB | Answering questions from your documents, including long ones, looking things up on the web, and reading text in pictures. |
| 64 or 128 GB of RAM, with a large integrated GPU such as Ryzen AI Max | Qwen4 35B | Full: everything, including mail, calendar and helper agents | About 44 GB | Cleaning up spreadsheets, fixing code, working through long documents, and building simple websites like the ones in the videos. For long office jobs, such as a full workbook or slide deck, use a cloud model. |

In tests of 30 everyday tasks, run five times each, GAIA with Qwen4 35B on a PC passed 147 of 150 runs. [See every result](https://amd-gaia.ai/results), including smaller and cloud models.

A 24 GB PC gets the same as a 32 GB one. A 64 GB PC without a large integrated GPU gets Gemma 4 E4B, and a graphics card with its own memory can change the model. Local models are usually slower and less capable than the largest cloud models, and small ones make more mistakes, so check answers that matter. You can also use a cloud model (Fireworks AI or the AMD LLM Gateway) with your own key. Your chat then goes to that provider. GAIA never switches to a cloud model unless you choose one. See [AI providers](docs/guides/ai-providers.mdx).

To block cloud models entirely, run `gaia config set network_policy local_ai_only`.

GAIA runs on Windows 10/11 (x64), macOS 14 or later (Apple Silicon) and Linux with glibc 2.38 or newer, and needs about 1 GB of disk plus the model.

### Recommended hardware

You can start on the PC you have. If you are choosing one for local AI, look for this.

| | PC | Why |
|---|---|---|
| **Best** | Ryzen AI Max+ 395 mini PC with 128 GB | The PC in both videos and in our tests. It runs Qwen4 35B with the most room for long chats, big documents and your other apps. |
| **Good** | Ryzen AI Max PC with 64 GB | Runs the same model with less room for long chats. The GPU needs about 42 GB of the memory. You may have to raise its share first ([how](https://amd-gaia.ai/docs/guides/ai-providers#give-the-gpu-more-memory)). |
| **Everyday** | Any PC with 32 GB | Runs Gemma 4 E4B for questions, documents and shorter jobs, with memory left for your other apps. |

## What it can do

- **Answers from your documents:** PDFs, Office files and notes, indexed on your PC ([guide](https://amd-gaia.ai/docs/guides/chat))
- **Works on your files and code:** reads, edits and runs commands in the folders you allow
- **Looks things up on the web:** searches and reads pages, with no search key
- **Works while you are away:** reminders, alerts and scheduled summaries, in the desktop app and on Discord ([guide](https://amd-gaia.ai/docs/guides/automations))
- **Mail and calendar:** Gmail or Outlook, with a large local model or a cloud model ([guide](https://amd-gaia.ai/docs/guides/email))
- **Voice and pictures:** talk to it, transcribe recordings (switch this on in Settings with 32 GB of RAM or less), or create images with a larger model ([guide](https://amd-gaia.ai/docs/guides/talk))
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

GAIA comes with a ready-made agent you can use right away. You can also build your own, with the same skills and SDKs we used to make it.

**The easiest way is with Claude Code or Codex.** Paste this prompt into it, or into another coding agent:

```text
Read https://amd-gaia.ai/llms.txt and https://amd-gaia.ai/docs/guides/custom-agent.md, then help me build my first local GAIA agent. Ask me before running anything.
```

**Bring skills you already have.** GAIA uses the same `SKILL.md` format as Claude Code, Codex and other agents:

```bash
gaia skill add https://github.com/anthropics/skills/tree/main/skills/internal-comms   # a GitHub link
gaia skill import ~/.claude/skills/my-skill                                            # a folder on your PC
gaia skill import my-skill.zip                                                         # a zip file, or an https link to one
```

GAIA checks every skill first and leaves out any that contain code unless you allow it. See [Add skills from a link](https://amd-gaia.ai/docs/guides/starter-skills#add-skills-from-a-link).

**Or write the agent yourself:**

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

| | `gaiacpp` |
|---|---|
| Size | Under 35 MB on every platform; about 8 to 12 MB compressed |
| Peak memory over 388 coding tasks | 17 MB at the median, 47 MB at most |
| Start-up | Under 50 ms to start and list its tools |

The model and the desktop window run separately and need their own memory. See [How these were measured](docs/guides/embed.mdx#why-gaiacpp).

It runs the way you need it: `gaiacpp` in a terminal, `gaiacpp -p` for scripts, `gaiacpp serve` as an OpenAI-compatible server, `gaiacpp --mcp` for another agent, and as the agent of the desktop app and the terminal UI. Every [release](https://github.com/amd/gaia/releases) carries it for Windows x64, Linux x64 and macOS on Apple Silicon. See the [gaiacpp guide](docs/cpp/gaia-agent.mdx).

The desktop app, terminal UI and GAIA CLI run [`gaiacpp`](cpp/agents/gaiacpp/).
The [Python client](src/gaia/gaiacpp_client/) exposes `gaiapy.run` for a single task
and `gaiapy.Session` for conversation, approvals and cancellation. See the
[installation and migration guide](docs/reference/harnesses.mdx).

---

## C++ Framework

`gaiacpp` is built on a C++17 port of the GAIA base agent framework, under [`cpp/`](cpp/README.md). It implements the same agent loop, tool registry and MCP client. It needs no Python, so you can build it into a native app.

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

See the full [Release Notes](https://amd-gaia.ai/docs/releases) on the documentation site, or browse [GitHub Releases](https://github.com/amd/gaia/releases). GAIA is on version 0.x: a stable release ships only after its tests, installer checks and a maintainer's approval, and a minor release can change an API. See [Releases and stability](docs/reference/stability.mdx). Maintainers: the steps to cut one are in the [release process](docs/releases/index.mdx#release-process).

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
