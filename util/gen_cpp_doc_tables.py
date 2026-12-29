#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Generate the C++ docs' environment-variable and public-header tables.

The tables in cpp/README.md and docs/cpp/ are written between marker comments
from what the code actually holds:

* every ``"GAIA_*"``, ``"GAIACPP_*"``, ``"LEMONADE_*"`` or ``"FIREWORKS_*"``
  string literal, and ``"NO_COLOR"``, in the shipped C++ (not its tests),
  described by ``ENV_VARS``;
* every header under cpp/include/gaia/, summarised by its opening comment.

Usage:
    python util/gen_cpp_doc_tables.py          # rewrite the tables
    python util/gen_cpp_doc_tables.py --check  # exit 1 when a table is stale
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CPP = REPO_ROOT / "cpp"
HEADER_DIR = CPP / "include" / "gaia"
FIX_COMMAND = "python util/gen_cpp_doc_tables.py"

# Shipped code only: tests and benchmarks set variables of their own.
SCANNED = {
    "cpp/src": "library",
    "cpp/include": "library",
    "cpp/agents/gaiacpp": "gaiacpp",
    "cpp/examples": "examples",
}
SOURCE_SUFFIXES = {".cpp", ".cc", ".h", ".hpp"}

# Found by name, not by call shape, so a read moved into a settings loader or a
# table of names is still found.
ENV_LITERAL = re.compile(r'"((?:GAIA|GAIACPP|LEMONADE|FIREWORKS)_[A-Z0-9_]+|NO_COLOR)"')

# The settings table names each variable once; a read is a use of its
# `Setting::X` id, credited to the part of the code that uses it.
SETTINGS_TABLE = "cpp/src/settings.cpp"
SETTING_ROW = re.compile(r'\{\s*Setting::(\w+)\s*,\s*"([A-Z][A-Z0-9_]*)"')
SETTING_USE = re.compile(r"\bSetting::(\w+)\b")

STABLE_HEADERS = ("agent.h", "types.h", "tool_registry.h", "console.h", "security.h")

# Headers whose opening comment doesn't start with a short sentence.
HEADER_SUMMARIES = {
    "keyring.h": "Secrets GAIA's Python runtime saved with `keyring` or in its encrypted vault",
    "local_only.h": "Local only: the user's network policy, which keeps chats off cloud models",
    "media_tools.h": "`transcribe_audio` and `generate_image` over OpenAI-compatible endpoints",
    "secrets.h": "Detects credential-shaped text, as the Python agent's memory does",
    "skill_library.h": "SkillLibrary: finds `SKILL.md` skills, lists them in the prompt and loads them on demand",
    "skill_signing.h": "Verifies a skill bundle's `SIGNATURE.json` as the Python runtime does",
    "tui_app.h": "Interactive fullscreen TUI for a GAIA agent, built on FTXUI",
    "tui_markdown.h": "Markdown to FTXUI element renderer",
    "visible_text.h": "`visible()`: shows characters that hide or reorder text, as approval cards do",
}


@dataclass(frozen=True)
class EnvVar:
    default: str
    description: str
    replaced_by: str = ""
    note: str = ""


_DAEMON_SECRET = (
    "Set by the GAIA daemon for its agents. gaiacpp doesn't use it, and removes it "
    "from the environment the shells it starts inherit"
)


class TableError(RuntimeError):
    """The code and the catalog in this script disagree."""


def headless_reasoning_budget(root: Path = REPO_ROOT) -> int:
    """The reasoning budget gaiacpp gives a ``-p`` run, read from its code."""
    main = root / "cpp" / "agents" / "gaiacpp" / "main.cpp"
    set_to = re.findall(
        r'merged\["reasoningBudget"\] = (\d+);', main.read_text(encoding="utf-8")
    )
    if len(set_to) != 1:
        raise TableError(
            f"Cannot tell the -p reasoning budget from {main}: update "
            "headless_reasoning_budget in util/gen_cpp_doc_tables.py to match it."
        )
    return int(set_to[0])


# One entry per variable the code names. Defaults are the ones the code states;
# "-" means unset, and what happens then is in the description.
ENV_VARS: dict[str, EnvVar] = {
    "FIREWORKS_API_KEY": EnvVar("-", "Key for `--provider fireworks`"),
    "GAIACPP_CONFIG": EnvVar(
        "`%APPDATA%\\gaiacpp\\config.json`, else `~/.config/gaiacpp/config.json`",
        "gaiacpp's settings file. The file tools refuse to write it",
    ),
    "GAIA_AGENT_CHILD": EnvVar(
        "-",
        "Not read. gaiacpp sets it to `1` for every process a tool starts, except with "
        "full access, and `gaia skill`, `gaia trust` and `gaia project` refuse to run "
        "under it",
    ),
    "GAIA_AGENT_MAX_STEPS": EnvVar(
        "-", "Step limit, as `--max-steps`. `GAIA_MAX_STEPS` wins when both are set"
    ),
    "GAIA_BROWSER_PANE_DISCOVERY": EnvVar(
        "`<gaiaHome>/run/browser-pane.json`",
        "Path to the Electron browser-pane bridge discovery file (`url` and bearer `token`). "
        "A query's `browser_pane_file` overrides it for that turn",
    ),
    "GAIA_BROWSER_TRACE_LOG": EnvVar(
        "-",
        "Path for browser activity logs. Defaults to `<gaiaHome>/logs/browser-actions.jsonl`. "
        "Set to `off` or `0` to disable logging.",
    ),
    "GAIA_AGENT_SURFACE": EnvVar(
        "`tui`",
        "The front-end `--stdio` serves, so answers about the GAIA app fit it: `agent_ui`, "
        "`cli`, `messaging` or `tui`. The Slack and Discord bridges set `messaging`",
    ),
    "GAIA_ALLOWED_PATHS": EnvVar(
        "-",
        "Narrows every folder the tools may use to these absolute paths (`;`-separated "
        "on Windows, `:` elsewhere). A path outside is refused without an approval card. "
        "When it leaves a chat no folder, every shell command is refused and the reply says why. "
        "Set but empty, a relative or missing entry, or full access beside it "
        '(`--full-access`, `--yolo`, `"yolo": true`) stops gaiacpp at start; a '
        "sidecar run asking for `full_access` gets a 422. `--stdio`'s full access, "
        "which keeps the folders, is allowed",
    ),
    "GAIA_API_KEY": EnvVar(
        "-", "Endpoint key when neither `AgentConfig::apiKey` nor `apiKeyEnv` names one"
    ),
    "GAIA_AUTO_APPROVE_TOOLS": EnvVar(
        "off",
        "`1`, `true`, `yes` or `on` runs gated tools and shell commands without asking, "
        "except installs, learned-skill changes and folders outside the allowed ones. "
        "A person in the Agent UI or terminal UI is no longer asked about shell "
        "commands, including ones GAIA can't check; `--mcp` still refuses those "
        "without `--full-access`",
    ),
    "GAIA_BASE_URL": EnvVar(
        "-", "Endpoint, as `--base-url` and `AgentConfig::baseUrl`"
    ),
    "GAIA_BRAVE_SEARCH_URL": EnvVar(
        "`https://api.search.brave.com/res/v1/web/search`",
        "Endpoint `web_search` asks with `BRAVE_API_KEY` once DuckDuckGo turns a "
        "search away",
    ),
    "GAIA_CONFIG_DIR": EnvVar(
        "-",
        "GAIA's settings folder (`config.json`, `project_trust.json`). Setting it alone "
        "leaves agent memory, the daemon and GAIA's own Lemonade Server in their "
        "usual locations. Set `GAIA_HOME` to move them too",
    ),
    "GAIA_CONFIG_FILE": EnvVar(
        "`$GAIA_CONFIG_DIR/config.json`, else `$GAIA_HOME/config.json`",
        "GAIA's `config.json`, read for the model picked in GAIA",
    ),
    "GAIA_AGENT_SHELL": EnvVar(
        "-",
        "Not read by gaiacpp: set to `1` in every command and MCP server it starts, "
        "so a program can tell an agent started it",
    ),
    "GAIA_COMPUTER_BACKEND": EnvVar(
        "platform default",
        "Set to `sim` for tests with a simulated desktop. Leave unset for real apps",
    ),
    "GAIA_COMPUTER_MCP": EnvVar(
        "-",
        "Not read by gaiacpp: `--computer-use` sets it to `1` for the computer-use "
        "server it starts, which will not serve without it",
    ),
    "GAIA_COMPUTER_USE_CLI": EnvVar(
        "the `gaia` beside gaiacpp, else on `PATH`",
        "The `gaia` program `--computer-use` starts as `gaia mcp computer`",
    ),
    "GAIA_CONFIRM_TIMEOUT_MS": EnvVar(
        "`600000` (10 minutes)",
        "Daemon sidecar: how long an approval card waits before its call is refused. "
        "`--stdio` waits 15 minutes",
    ),
    "GAIA_NOTIFY_TITLE": EnvVar(
        "-", "Title passed only to the approved desktop notification command"
    ),
    "GAIA_NOTIFY_MESSAGE": EnvVar(
        "-", "Body passed only to the approved desktop notification command"
    ),
    "GAIA_NOTIFY_MS": EnvVar("-", "Duration requested from notify-send on Linux"),
    "GAIA_DEVELOPER_MODE": EnvVar(
        "`0`",
        "Set to `1` to enable interactive engineering tools on DeepSeek V4.1 Flash 1214 through Fireworks",
    ),
    "GAIA_BROWSER_PYTHON": EnvVar(
        "-",
        "Absolute interpreter with GAIA and Playwright for interactive chats without the desktop browser pane",
    ),
    "GAIA_MEDIA_PYTHON": EnvVar(
        "-",
        "Absolute Python interpreter with the installed GAIA audio decoder for long recordings and videos",
    ),
    "GAIA_DATA_PYTHON": EnvVar(
        "-",
        "Absolute Python interpreter with the installed GAIA tabular analysis service",
    ),
    "GAIA_SKILL_PYTHON": EnvVar(
        "-",
        "Absolute Python interpreter with the installed GAIA skill package service",
    ),
    "GAIA_MAIL_PYTHON": EnvVar(
        "-",
        "Absolute Python interpreter with the installed GAIA read-only mailbox service",
    ),
    "GAIA_EVAL_MAILBOX": EnvVar(
        "-",
        "Evaluation only. Path to an offline mailbox fixture for read access checks and email tools",
    ),
    "GAIA_ENGINEERING_PYTHON": EnvVar(
        "-",
        "Absolute Python interpreter with the installed GAIA engineering service for developer mode",
    ),
    "GAIA_NO_DOTENV": EnvVar(
        "-",
        "Set internally to `1` for isolated Python helpers so they do not load a local .env file",
    ),
    "GAIA_WORKSPACE_PYTHON": EnvVar(
        "-",
        "Absolute Python interpreter with the installed GAIA workspace guard. Linux only. Commands ask without the guard or bubblewrap",
    ),
    "GAIA_COPY_TEXT": EnvVar(
        "-",
        "Internal to the clipboard writer on Linux and macOS. The agent sets it "
        "only for the approved copy command. Setting it in your shell has no effect",
    ),
    "GAIA_CONTEXT_EVICTION": EnvVar(
        "`auto`",
        "Evict old tool results from a request past half the loaded window: `off`, `on`, "
        "or `auto` (on for a local model; an online model with very cheap cached input "
        "waits until the window is full). Read at each turn's start",
    ),
    "GAIA_CONTEXT_SIZE": EnvVar(
        "gaiacpp `32768`, library `16384`", "Context window in tokens, as `--ctx-size`"
    ),
    "GAIA_CPP_BASE_URL": EnvVar(
        "-", "", replaced_by="GAIA_BASE_URL", note="Prints a warning"
    ),
    "GAIA_CPP_CTX_SIZE": EnvVar(
        "-", "", replaced_by="GAIA_CONTEXT_SIZE", note="Prints a warning"
    ),
    "GAIA_CTX_SIZE": EnvVar(
        "-",
        "Context window for local models when no `--ctx-size`, `GAIA_CONTEXT_SIZE`, "
        "`GAIA_CPP_CTX_SIZE` or settings file sets one. Takes precedence over the "
        "size saved in the GAIA app",
    ),
    "GAIA_DAEMON_HOME": EnvVar(
        "`$GAIA_HOME/host`",
        "The GAIA daemon's folder, read to ask a running daemon to start a stopped "
        "model server",
    ),
    "GAIA_DYNAMIC_TOOLS": EnvVar(
        "`dynamic_tools` setting (on by default)",
        "Select native tools per turn. Set to `0` to disable selection or `1` to enable it",
    ),
    "GAIA_ENGINEERING_TOKEN": EnvVar("-", _DAEMON_SECRET),
    "GAIA_EVICT_KEEP": EnvVar(
        "`3`",
        "Steps back whose tool results stay whole while they fit a quarter of the window",
    ),
    "GAIA_EVICT_MIN_BATCH": EnvVar(
        "15% of the window",
        "Tokens the evictable results must add up to before they go, in one batch",
    ),
    "GAIA_EVICT_THRESHOLD": EnvVar(
        "Half the window",
        "Prompt tokens past which old tool results are evicted",
    ),
    "GAIA_FEATURE_TIER": EnvVar(
        "`auto`", "Tool tier (`auto`, `full`, `compact`), as `--feature-tier`"
    ),
    "GAIA_FAST": EnvVar(
        "off",
        "`1` starts a short conversational session with shell, CLI setup and optional search tools",
    ),
    "GAIA_FINAL_CHECK": EnvVar(
        "`1`",
        "`0` takes a `-p` run's first answer as given, as `--no-final-check`",
    ),
    "GAIA_GAIA_SIDECAR_TOKEN": EnvVar(
        "-", "Set by the GAIA daemon: the token that starts the sidecar"
    ),
    "GAIA_GAIA_SIDECAR_TOKEN_FILE": EnvVar(
        "-", "Set by the GAIA daemon: a file holding the sidecar token"
    ),
    "GAIA_GATEWAY_FILE": EnvVar(
        "`$GAIA_HOME/gateway.json`",
        "Where GAIA records which hosted models reason",
    ),
    "GAIA_HOME": EnvVar(
        "`~/.gaia`", "GAIA's data folder: memory, sessions, skills, automations"
    ),
    "GAIA_HOST_CUSTODY_SECRET": EnvVar("-", _DAEMON_SECRET),
    "GAIA_HOST_KEYCHAIN_SECRET_FILE": EnvVar(
        "-",
        "Set by the GAIA daemon for its agents. gaiacpp doesn't use it: it deletes the "
        "file at start and removes the variable from its shells' environment",
    ),
    "GAIA_HISTORY_COMPACTION": EnvVar(
        "on",
        "`on` or `off`: summarize a long chat's oldest turns, or drop them. Beats `history_compaction` in GAIA's `config.json`; any other value stops the run",
    ),
    "GAIA_DAEMON_PID": EnvVar(
        "-",
        "Set by the GAIA daemon: its process id. The sidecar shuts down when that process ends",
    ),
    "GAIA_HISTORY_FILE": EnvVar(
        "unset",
        "The SQLite file a `--stdio` session keeps its conversation in, when "
        "`--history-file` is not passed",
    ),
    "GAIA_HUB_URL": EnvVar(
        "`https://hub.amd-gaia.ai`", "Skill hub for `skills install`"
    ),
    "GAIA_LEARNING": EnvVar(
        "off", "`1`, `true`, `yes` or `on` turns on skill learning, as `--learning`"
    ),
    "GAIA_LEARNING_IDLE_SECONDS": EnvVar(
        "`60`", "Daemon sidecar: quiet seconds before a skill-learning review starts"
    ),
    "GAIA_LLM_STREAM_IDLE_TIMEOUT": EnvVar(
        "`120`",
        "Seconds a hosted model's streamed reply may send nothing, keep-alives included, "
        "before gaiacpp gives up on it. A local model is not held to it. The Python "
        "agent reads it too",
    ),
    "GAIA_MCP_IDLE_SECONDS": EnvVar(
        "`900`",
        "Seconds an idle sidecar chat keeps its local MCP servers running. "
        "The next call restarts the server",
    ),
    "GAIA_LEMONADE_EMBEDDED": EnvVar(
        "-",
        "`1` marks `LEMONADE_BASE_URL` and `LEMONADE_API_KEY` as GAIA's own export, so "
        "gaiacpp follows GAIA's saved server instead",
    ),
    "GAIA_MAX_HELPERS": EnvVar(
        "Sized to the model", "Helpers `delegate_task` may run, as `--max-helpers`"
    ),
    "GAIA_MAX_STEPS": EnvVar(
        "gaiacpp `1000`, library `50`",
        "Steps per request, as `--max-steps`; 0 = no limit",
    ),
    "GAIA_MAX_TOKENS": EnvVar(
        "gaiacpp sized from the window, library `4096`",
        "Reply limit in tokens, as `--max-tokens`",
    ),
    "GAIA_MEMORY_DB": EnvVar("`$GAIA_HOME/memory.db`", "Memory database path"),
    "GAIA_PROJECT_CONTEXT": EnvVar(
        "auto",
        "Include trusted repository guidance for hosted Claude (`auto`), for any model (`full`), or for none (`off`). Folder trust and read access still apply.",
    ),
    "GAIA_PROJECT_MAP_AUTO_INDEX": EnvVar(
        "0",
        "Set `1` to start a local code index on the first turn in a trusted repository. The default waits for `search_code`.",
    ),
    "GAIA_PROJECT_ROOT": EnvVar(
        "-",
        "Project folder for guidance and imported skills. Defaults to the nearest repository or the chat's working folder.",
    ),
    "GAIA_DYNAMIC_SKILLS": EnvVar(
        "configured local embedder",
        "`0` keeps all skill-set bodies in the prompt. Always-on and user-pinned skills stay visible",
    ),
    "GAIA_DYNAMIC_SKILLS_TAU": EnvVar(
        "`0.20`", "Minimum similarity to include a skill-set body on this turn"
    ),
    "GAIA_DYNAMIC_TOOLS": EnvVar(
        "on",
        "Overrides the saved Dynamic tools switch for new chats. Set to 0 to list every eligible tool from the start. Disabled tools stay unavailable.",
    ),
    "GAIA_MEMORY_DISABLED": EnvVar("-", "`1` turns memory off, as `--no-memory`"),
    "GAIA_MODEL_BROKER_TOKEN": EnvVar("-", _DAEMON_SECRET),
    "GAIA_MODEL_BROKER_TOKEN_FILE": EnvVar("-", _DAEMON_SECRET),
    "GAIA_MODEL_ID": EnvVar(
        "gaiacpp the model GAIA set up, library `Qwen3-4B-GGUF`", "Model, as `-m`"
    ),
    "GAIA_NO_LEARNED_SKILLS": EnvVar(
        "-", "`1`, `true`, `yes` or `on` keeps learned skills out of the prompt"
    ),
    "GAIA_POLICY_FILE": EnvVar(
        "`$GAIA_HOME/policy.json`", "The network policy file that holds Local only"
    ),
    "GAIA_REASONING_BUDGET": EnvVar(
        f"gaiacpp `-p` `{headless_reasoning_budget()}`, otherwise `0` (none)",
        "Stop a reply that reasons past about this many tokens before acting, as `--reasoning-budget`",
    ),
    "GAIA_REASONING_EFFORT": EnvVar(
        "-", "Sent as `reasoning_effort` with every request, as `--effort`"
    ),
    "GAIA_RESEND_REASONING": EnvVar(
        "`1` under `-p`",
        "`1` sends a reply's reasoning back within the turn in the daemon sidecar too; `0` turns it off",
    ),
    "GAIA_SESSION_KIND": EnvVar(
        "unset",
        "Keeps a listing beside the history file so a host can show and reopen the "
        "`--stdio` session, when `--session-kind` is not passed",
    ),
    "GAIA_SHELL_STATE": EnvVar(
        "-",
        "Not a setting: a `ShellSession` never carries it from one command to the next",
    ),
    "GAIA_SKILL_AUTOLOAD": EnvVar(
        "off", "`1` loads strong, trusted skill matches before the turn"
    ),
    "GAIA_SKILL_AUTOLOAD_MARGIN": EnvVar(
        "`0.03`", "Minimum lead over unrelated skills for automatic loading"
    ),
    "GAIA_SKILL_AUTOLOAD_TAU": EnvVar(
        "`0.40`", "Minimum similarity for automatic loading"
    ),
    "GAIA_SKILL_DISCOVERY": EnvVar(
        "on",
        "`0` hides the skill catalogue and stops filtering, suggestions and automatic loading",
    ),
    "GAIA_SKILL_SUGGEST": EnvVar(
        "configured local embedder",
        "`1` requests suggestions, `0` disables suggestions and automatic loading. Requires memory and a local model",
    ),
    "GAIA_SKILL_SUGGEST_TAU": EnvVar(
        "`0.37`", "Minimum similarity for a skill suggestion"
    ),
    "GAIA_STEP_LOG": EnvVar(
        "-",
        "Records model and tool calls as JSON Lines. With `stream-json`, also records status messages",
    ),
    "GAIA_STREAMING": EnvVar(
        "off", "`1` streams replies; the default for `AgentConfig::streaming`"
    ),
    "GAIA_TAVILY_SEARCH_URL": EnvVar(
        "`https://api.tavily.com/search`",
        "Endpoint `web_search` asks with `TAVILY_API_KEY` once DuckDuckGo turns a "
        "search away",
    ),
    "GAIA_TIME_LIMIT": EnvVar(
        "`0` (none)",
        "The whole task's time limit in seconds, as `--time-limit`",
    ),
    "GAIA_TOOL_RESULT_SUMMARIES": EnvVar(
        "`on`",
        "`off` keeps every large tool result clipped instead of summarizing it (over a quarter "
        "of the loaded window, hosted models only) or saving it to a file (over half, or over a "
        "quarter on a local model). Read at each turn's start",
    ),
    "GAIA_TURN_LOG": EnvVar("-", "File that `-p` appends one JSON line per run to"),
    "GAIA_VAULT_FILE": EnvVar(
        "`~/.gaia/connectors/vault.enc`",
        "GAIA's encrypted credential store, where a saved key is read from",
    ),
    "GAIA_WEB_ALLOWED_HOSTS": EnvVar(
        "-",
        "Comma-separated host names the web tools may reach on this machine",
    ),
    "GAIA_WEB_FETCH_ALLOW_PRIVATE": EnvVar(
        "-",
        "`1` lets the web tools, and fetchers such as `curl` in shell commands, reach this PC "
        "and private network ranges; link-local addresses stay refused by the web tools, and a "
        "shell fetch of one still asks",
    ),
    "GAIA_WEB_SEARCH_URL": EnvVar(
        "DuckDuckGo", "Comma-separated search endpoints `web_search` uses instead"
    ),
    "LEMONADE_API_KEY": EnvVar(
        "-",
        "Endpoint key after `GAIA_API_KEY`; sent only to a loopback address or the "
        "server `LEMONADE_BASE_URL` names",
    ),
    "LEMONADE_BASE_URL": EnvVar(
        "`http://localhost:13305/api/v1`",
        "Endpoint when nothing else names one, unless `GAIA_LEMONADE_EMBEDDED` is `1`",
    ),
    "LEMONADE_MODEL": EnvVar(
        "-", "`LemonadeClient`'s model when its config names none"
    ),
    "NO_COLOR": EnvVar(
        "-",
        "When set and not empty, the console's progress, errors and approval prompts "
        "carry no colour codes ([no-color.org](https://no-color.org)). Unset, they are "
        "coloured only on a terminal, never into a pipe or a file, and never in a "
        "`-p` run whose stdout is not a terminal or that has `--output-format json`. "
        "The full-screen terminal UI keeps its own colours",
    ),
}

BLOCKS = {
    "cpp-env-vars": (
        "cpp/README.md",
        "docs/cpp/gaiacpp-reference.mdx",
    ),
    "cpp-headers": (
        "cpp/README.md",
        "docs/cpp/integration.mdx",
    ),
}


def scan_env_vars(root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """Map each variable the shipped C++ names to the parts that name it."""
    found: dict[str, set[str]] = {}
    table_path = root / SETTINGS_TABLE
    settings: dict[str, str] = {}
    if table_path.is_file():
        settings = dict(SETTING_ROW.findall(table_path.read_text(encoding="utf-8")))
        if not settings:
            raise TableError(
                f'{SETTINGS_TABLE} has no rows like {{Setting::X, "NAME", ...}}; '
                "update SETTING_ROW in util/gen_cpp_doc_tables.py to match it."
            )
    for rel, part in SCANNED.items():
        for path in sorted((root / rel).rglob("*")):
            if path.suffix not in SOURCE_SUFFIXES or not path.is_file():
                continue
            if path == table_path:
                continue
            text = path.read_text(encoding="utf-8", errors="surrogateescape")
            names = set(ENV_LITERAL.findall(text))
            names.update(
                settings[s] for s in SETTING_USE.findall(text) if s in settings
            )
            for name in names:
                found.setdefault(name, set()).add(part)
    order = list(dict.fromkeys(SCANNED.values()))
    return {
        name: sorted(parts, key=order.index) for name, parts in sorted(found.items())
    }


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def env_table(found: dict[str, list[str]]) -> str:
    missing = sorted(set(found) - set(ENV_VARS))
    stale = sorted(set(ENV_VARS) - set(found))
    if missing or stale:
        lines = []
        if missing:
            lines.append(
                "New in the C++ code, not described: "
                + ", ".join(missing)
                + ". Add each to ENV_VARS in util/gen_cpp_doc_tables.py."
            )
        if stale:
            lines.append(
                "Described but no longer in the C++ code: "
                + ", ".join(stale)
                + ". Remove each from ENV_VARS in util/gen_cpp_doc_tables.py."
            )
        raise TableError("\n".join(lines))

    rows = [
        "| Variable | Read by | Default | What it does |",
        "|---|---|---|---|",
    ]
    for name, parts in found.items():
        var = ENV_VARS[name]
        if var.replaced_by:
            text = f"**Deprecated:** the old name of `{var.replaced_by}`, read when that is unset"
            if var.note:
                text += f". {var.note}"
        else:
            text = var.description
        rows.append(
            f"| `{name}` | {', '.join(parts)} | {_cell(var.default)} | {_cell(text)} |"
        )
    return "\n".join(rows)


def _escape_outside_code(text: str) -> str:
    """Escape what a Markdown or MDX table cell can't hold; `|` even inside code."""
    parts = re.split(r"(`[^`]*`)", text.replace("|", "\\|"))
    for i in range(0, len(parts), 2):
        parts[i] = (
            parts[i]
            .replace("{", "\\{")
            .replace("}", "\\}")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
    return "".join(parts)


def header_summary(path: Path) -> str:
    """First sentence of the header's opening comment, after the license lines."""
    if path.name in HEADER_SUMMARIES:
        return HEADER_SUMMARIES[path.name]
    paragraph: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped and not paragraph:
            continue
        if not stripped.startswith("//"):
            break
        body = stripped.lstrip("/").strip()
        if body.startswith(("Copyright", "SPDX-License-Identifier")):
            continue
        if not body:
            if paragraph:
                break
            continue
        paragraph.append(body)
    text = " ".join(paragraph)
    match = re.match(r"(.+?)(?:\.(?:\s|$)| — )", text)
    summary = match.group(1) if match else text.rstrip(".")
    if not summary:
        raise TableError(
            f"cpp/include/gaia/{path.name} has no opening comment to "
            "summarise it. Start the header with a one-line // comment saying what "
            "it holds, or add it to HEADER_SUMMARIES in util/gen_cpp_doc_tables.py."
        )
    return _escape_outside_code(summary)


def header_table(header_dir: Path = HEADER_DIR) -> str:
    headers = sorted(p for p in header_dir.glob("*.h") if p.is_file())
    names = {p.name for p in headers}
    for table, listed in (
        ("STABLE_HEADERS", STABLE_HEADERS),
        ("HEADER_SUMMARIES", HEADER_SUMMARIES),
    ):
        gone = [h for h in listed if h not in names]
        if gone:
            raise TableError(
                f"{table} names {', '.join(gone)}, which cpp/include/gaia/ no longer "
                f"has. Update {table} in util/gen_cpp_doc_tables.py."
            )
    rows = ["| Header | Stability | What it holds |", "|---|---|---|"]
    for path in headers:
        stability = "Stable" if path.name in STABLE_HEADERS else "Experimental"
        rows.append(f"| `gaia/{path.name}` | {stability} | {header_summary(path)} |")
    return "\n".join(rows)


def _markers(name: str, doc: str) -> tuple[str, str]:
    note = f"generated by {FIX_COMMAND}; do not edit by hand"
    if doc.endswith(".mdx"):
        return (f"{{/* BEGIN {name}: {note} */}}", f"{{/* END {name} */}}")
    return (f"<!-- BEGIN {name}: {note} -->", f"<!-- END {name} -->")


def render(doc_text: str, doc: str, tables: dict[str, str]) -> str:
    """Return doc_text with every block this doc carries replaced."""
    for name, docs in BLOCKS.items():
        if doc not in docs:
            continue
        begin, end = _markers(name, doc)
        pattern = re.compile(re.escape(begin) + r"\n.*?" + re.escape(end), re.DOTALL)
        if len(pattern.findall(doc_text)) != 1:
            raise TableError(
                f"{doc} needs exactly one '{begin}' ... '{end}' block for the {name} table."
            )
        replacement = f"{begin}\n{tables[name]}\n{end}"
        doc_text = pattern.sub(lambda _m, r=replacement: r, doc_text)
    return doc_text


def build_tables(root: Path = REPO_ROOT) -> dict[str, str]:
    return {
        "cpp-env-vars": env_table(scan_env_vars(root)),
        "cpp-headers": header_table(root / "cpp" / "include" / "gaia"),
    }


def stale_docs(root: Path = REPO_ROOT) -> dict[str, str]:
    """Map each doc whose tables are out of date to its regenerated text."""
    tables = build_tables(root)
    docs = sorted({d for docs in BLOCKS.values() for d in docs})
    out = {}
    for doc in docs:
        path = root / doc
        current = path.read_text(encoding="utf-8")
        wanted = render(current, doc, tables)
        if wanted != current:
            out[doc] = wanted
    return out


def run_check() -> int:
    try:
        stale = stale_docs()
    except TableError as exc:
        print(f"[!] {exc}")
        return 1
    if stale:
        print(
            "[!] The C++ docs tables are out of date in: "
            + ", ".join(stale)
            + f".\n    Run `{FIX_COMMAND}` and commit the result."
        )
        return 1
    print("[OK] C++ environment-variable and header tables match the code")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="fail when a table is out of date"
    )
    args = parser.parse_args(argv)
    if args.check:
        return run_check()
    try:
        stale = stale_docs()
    except TableError as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 1
    for doc, text in stale.items():
        path = REPO_ROOT / doc
        newline = "\r\n" if b"\r\n" in path.read_bytes() else "\n"
        path.write_text(text, encoding="utf-8", newline=newline)
        print(f"Updated {doc}")
    if not stale:
        print("C++ docs tables already match the code")
    return 0


if __name__ == "__main__":
    sys.exit(main())
