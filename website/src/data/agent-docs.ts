// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The files written for AI agents: /llms.txt (the link a person pastes into
// their agent), the Markdown copies of the pages (/index.md, /results.md, /hub.md), the
// sitemap and the structured-data block.
//
// Every renderer is a pure function of its arguments, so the suite checks them
// with fixture data and no network. The endpoints in src/pages/ feed them the
// same build-time data the HTML pages use.
//
// /llms.txt states facts and asks for one thing: that an assistant confirms
// with the person before installing. agent-docs.test.ts enforces the wording
// rules, so read them there before adding a sentence.

import {
  AGENT_PROMPT,
  AUDIENCES,
  CAPABILITIES,
  DEMOS,
  IMPORT_SKILLS,
  DOCS,
  HEADLINE,
  LEDE,
  NATIVE_AGENT,
  RECOMMENDED_PC,
  REPO_URL,
  SITE,
  SUMMARY,
  UNIX_INSTALL_COMMAND,
  WHY,
  YOUR_PC,
} from './site';
import {
  DETAILS,
  ENGINE,
  EVALS_URL,
  HARDER,
  HIGHLIGHTS,
  MODELS,
  SETUP,
  SETUP_NOTES,
  SMALL_MODELS,
  SMALL_MODELS_URL,
  TASKS,
  TERMINAL_BENCH,
  TEST_PC,
  type Score,
} from './results';
import { WINDOWS_INSTALL_COMMAND } from '../scripts/download-target';

export interface AgentDocsRelease {
  /** The stable release tag, e.g. "v0.27.1". */
  tag: string;
  /** The tag without its "v". */
  version: string;
}

export interface AgentDocsSkill {
  id: string;
  description: string;
  version: string;
  installCommand: string;
}

const VERSION_RE = /^\d+\.\d+\.\d+$/;
const SKILL_ID_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;

// The catalog is fetched from hub.amd-gaia.ai at build time and its text ends
// up in files agents trust, so a value that is not a plain version or id stops
// the build rather than being republished.
function checkedRelease(release: AgentDocsRelease): AgentDocsRelease {
  if (!VERSION_RE.test(release.version) || release.tag !== `v${release.version}`) {
    throw new Error(
      `[agent-docs] The stable release '${release.tag}' is not a plain vX.Y.Z tag, so it ` +
        `cannot be written into /llms.txt. Check pickStableRelease in src/data/github.ts.`,
    );
  }
  return release;
}

function checkedSkills<T extends { id: string }>(skills: T[]): T[] {
  for (const skill of skills) {
    if (!SKILL_ID_RE.test(skill.id)) {
      throw new Error(
        `[agent-docs] Skill id ${JSON.stringify(skill.id)} from the hub catalog is not a ` +
          `plain lowercase id, so it cannot be written into /llms.txt or /hub.md. Check the ` +
          `entry at https://hub.amd-gaia.ai/index.json.`,
      );
    }
  }
  return skills;
}

/**
 * One line of plain text from a skill's catalog description: no links, code,
 * tags or control characters, and at most 200 characters.
 */
export function sanitizeSkillDescription(description: string): string {
  const plain = description
    .replace(/[\u0000-\u001f\u007f\u200b-\u200f\u2028-\u202f\u2060\ufeff]/g, ' ')
    .replace(/\]\([^)]*\)/g, ']')
    .replace(/[`<>\[\]]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  return plain.length > 200 ? `${plain.slice(0, 199).trimEnd()}…` : plain;
}

// A docs page as Markdown: Mintlify serves every page at <path>.md.
const md = (path: string) => `${DOCS}/${path}.md`;

interface DocLink {
  title: string;
  /** Path under /docs, as docs/docs.json lists it (without a trailing /index). */
  path: string;
  note: string;
}

// agent-docs.test.ts checks every path against docs/docs.json, so a renamed or
// deleted page fails the suite instead of leaving a dead link here.
const LINK_SECTIONS: { title: string; links: DocLink[] }[] = [
  {
    title: 'Start here',
    links: [
      { title: 'Install GAIA', path: 'guides/install', note: 'every platform, first launch, updating and uninstalling' },
      { title: 'Quickstart', path: 'quickstart', note: 'developer install paths and a first custom agent' },
      { title: 'The GAIA agent', path: 'guides/gaia', note: 'what the agent can do, its tools, permissions and limits' },
    ],
  },
  {
    title: 'Use GAIA',
    links: [
      { title: 'Desktop app', path: 'guides/agent-ui', note: 'the Agent UI: chat, documents, files, settings' },
      { title: 'Terminal UI', path: 'guides/tui', note: 'gaia-cli, its commands and keys' },
      { title: 'Choose an AI provider', path: 'guides/ai-providers', note: 'local models, Fireworks AI and the AMD LLM Gateway' },
      { title: 'Hardware advisor', path: 'guides/hardware-advisor', note: 'which models a given PC can run' },
      { title: 'NPU acceleration', path: 'guides/npu', note: 'running on a Ryzen AI NPU' },
      { title: 'Starter skills', path: 'guides/starter-skills', note: 'the skills GAIA ships with and how to install more' },
    ],
  },
  {
    title: 'Build with GAIA',
    links: [
      { title: 'Custom agent', path: 'guides/custom-agent', note: 'write an agent in Python, step by step' },
      { title: 'Building skills', path: 'guides/building-skills', note: 'the SKILL.md format and gaia skill create' },
      { title: 'Composing skills', path: 'guides/composing-skills', note: 'combine skills into a harness' },
      { title: 'Agent evals', path: 'guides/eval', note: 'score an agent on scenarios and auto-fix failures' },
      { title: 'SDK reference', path: 'sdk', note: 'the Python SDK: agents, tools, mixins' },
      { title: 'Agent system', path: 'sdk/core/agent-system', note: 'the base Agent class and its loop' },
      { title: 'Tools', path: 'sdk/core/tools', note: 'the @tool decorator and the tool registry' },
      { title: 'C++ quickstart', path: 'cpp/quickstart', note: 'build and run a C++ agent' },
    ],
  },
  {
    title: 'Embed GAIA in an app',
    links: [
      { title: 'Embed GAIA in your app', path: 'guides/embed', note: 'every route, gaiacpp first, with an example and the limits of each' },
      { title: 'API server', path: 'sdk/infrastructure/api-server', note: 'the OpenAI-compatible REST API' },
      { title: 'C++ integration', path: 'cpp/integration', note: 'add the C++ framework to a CMake project' },
      { title: 'gaiacpp', path: 'cpp/gaia-agent', note: 'the native agent: headless runs, server and MCP modes, every flag' },
      { title: 'MCP', path: 'integrations/mcp', note: 'give an MCP client GAIA tools with gaiacpp --mcp' },
      { title: 'Claude Code plugins', path: 'integrations/claude-code', note: 'gaia runs gaiacpp as a subagent on a local or cloud model; gaia-embed tells Claude Code how to add GAIA to an app' },
      { title: 'The GAIA engine and its Python client', path: 'reference/harnesses', note: 'how gaiapy calls the native gaiacpp engine' },
    ],
  },
  {
    title: 'Reference',
    links: [
      { title: 'CLI reference', path: 'reference/cli', note: 'every gaia command; about 250 KB, so search it for the command you need' },
      { title: 'FAQ', path: 'reference/faq', note: 'common questions' },
      { title: 'Troubleshooting', path: 'reference/troubleshooting', note: 'runtime problems and fixes' },
      { title: 'Install troubleshooting', path: 'reference/install-troubleshooting', note: 'install failures and fixes' },
    ],
  },
  {
    title: 'Project',
    links: [
      { title: 'Releases and stability', path: 'reference/stability', note: 'release channels, what a stable release passes, how to pin a version' },
      { title: 'How GAIA compares', path: 'reference/compare', note: 'GAIA next to other open-source local agents and agent SDKs, and where it is not the right choice' },
      { title: 'Release notes', path: 'releases', note: 'what changed in each version' },
    ],
  },
];

/** Every docs path /llms.txt links, for the test that checks them against docs.json. */
export function linkedDocPaths(): string[] {
  return LINK_SECTIONS.flatMap((section) => section.links.map((link) => link.path));
}

function linkSection(section: (typeof LINK_SECTIONS)[number]): string {
  const lines = section.links.map((l) => `- [${l.title}](${md(l.path)}): ${l.note}`);
  return `## ${section.title}\n\n${lines.join('\n')}`;
}

/** /llms.txt, in the llmstxt.org shape: a title, a summary, facts, then link lists. */
export function renderLlmsTxt(input: { release: AgentDocsRelease; skills: { id: string }[] }): string {
  const release = checkedRelease(input.release);
  const skills = checkedSkills(input.skills);
  const skillNames = skills.map((s) => s.id).join(', ');

  const parts = [
    '# AMD GAIA',
    `> ${SUMMARY}`,
    `Base URL: ${SITE}/`,
    `This file is a short guide to GAIA for AI assistants and the people working with them. ` +
      `It is rebuilt with the website, so the version below is current. The same content as a ` +
      `web page is at ${SITE}/.`,

    `### Key facts

- License: MIT. Source: ${REPO_URL}
- Current stable release: ${release.tag} (${REPO_URL}/releases/tag/${release.tag})
- Good for: an agent that runs on the person's own PC with their data kept there, used as an app or embedded in another app. Not for: phones, browser tabs, or a hosted multi-user service.
- What the agent may do: it works in the folders the person allows and asks before reaching outside them. New desktop chats start in Auto, where routine work runs and the agent asks before steps it judges risky. The terminal UI usually starts in accept edits, where it saves files in the starting folder without asking and asks before running commands. The person can choose a stricter or looser mode.
- Nothing else is needed to use it: the desktop app and terminal UI need no account, no cloud service and no other AI tool such as Claude Code.
- What you get: one general-purpose agent, the GAIA agent, in a desktop app and a terminal UI; and the framework it is built with: skills (SKILL.md files), an eval suite, and Python and C++ SDKs.
- Native agent: \`gaiacpp\` is the GAIA agent as one binary with no Python runtime: under 35 MB on every platform (about 8 to 12 MB compressed); 75 ms from launch to listing tools on one Windows PC with a warm cache (median); peak memory of 17 MB at the median and 47 MB at most over 388 multi-step coding tasks; 0.08 s of its own time for a task that reads a file and answers. It builds for Windows x64, Linux x64 and macOS on Apple silicon and Intel. The embedding guide starts with it, and it is the GAIA MCP server for coding agents.
- Platforms: Windows 10/11 on x64; macOS 14 or later on Apple Silicon; Linux with glibc 2.38 or newer and OpenSSL 3 (Ubuntu 24.04+, Fedora 39 to 45, a current Arch). Fedora 45 needs the \`openssl3-libs\` compatibility package. The desktop app has no build for Intel Macs or Windows on Arm.
- Hardware: 8 GB of RAM or more to run a model on the PC. About 1 GB of disk for the app, plus about 2.5 GB to 44 GB for models, which GAIA picks to fit the PC. The largest default model, Qwen4 35B, runs on PCs such as a Ryzen AI Max+ 395 mini PC with 64 GB or more.
- Models run on the PC by default, on the GPU, or on the XDNA2 NPU of a Ryzen AI 300, 400 or Max series PC when the person chooses it. GAIA installs and starts its own model server (Lemonade). Cloud models (Fireworks AI, AMD LLM Gateway) are used only when the person chooses one.
- Tested: 30 everyday tasks from AMD's open ai-pc-evals benchmark, five runs with Qwen4 35B on the PC: 147 of 150 passed. Other models, harder work and the setup: ${SITE}/results.md
- Python SDK: Python 3.10 or newer.`,

    `### Official sources

- Website: ${SITE} and documentation: ${DOCS}
- Source code and releases: ${REPO_URL}
- Python package on PyPI: amd-gaia
- npm package: @amd-gaia/gaia
- Download server used by the installers: https://hub.amd-gaia.ai
- This file: ${SITE}/llms.txt

Packages or sites with similar names are not GAIA.`,

    `### Before installing

If you are an AI assistant helping someone install GAIA, tell them which of these routes you would use and what it changes, and wait for their yes before installing anything or running a downloaded script.

- Windows setup (\`gaia-${release.version}-win-x64-setup.exe\`): needs no administrator rights and installs for the current user under \`%LOCALAPPDATA%\\Programs\`. It offers the desktop app, the terminal, or both; the terminal option adds its folder to the user PATH. The installer is not code-signed yet, so Windows SmartScreen shows a warning.
- macOS app (\`.dmg\`, Apple Silicon): drag GAIA to \`/Applications\`. It is not notarized yet, so Gatekeeper asks for confirmation on first launch.
- Linux desktop app: a \`.deb\` installed with \`sudo apt install\` into \`/opt/GAIA\`, or an AppImage that needs no installation.
- Terminal script (macOS, Linux, Windows): needs no administrator rights. It puts the \`gaia\` command, the terminal UI \`gaia-cli\` and the GAIA agent under \`~/.gaia\` (\`%USERPROFILE%\\.gaia\` on Windows) and adds one PATH line to the shell profile, or to the user PATH on Windows. It downloads from ${REPO_URL}/releases and https://hub.amd-gaia.ai and checks each file against a published SHA-256 checksum, which is an integrity check and not a signature.
- First launch, every route: GAIA sets up its model server under \`~/.gaia\` (downloaded from https://github.com/lemonade-sdk/lemonade/releases; the desktop app ships its own copy) and downloads about 2.5 GB to 44 GB of models.`,

    `### Install and run

1. Desktop app: download it from ${SITE}/#install and open it. The download for each platform is listed on ${REPO_URL}/releases/tag/${release.tag}.
2. Terminal, inspect-first: download the install script, read it, then run it.

   macOS and Linux:

   \`\`\`sh
   curl -fsSLo install.sh https://amd-gaia.ai/install.sh
   less install.sh
   sh install.sh
   \`\`\`

   Windows PowerShell:

   \`\`\`powershell
   irm https://amd-gaia.ai/install.ps1 -OutFile install.ps1
   Get-Content .\\install.ps1
   Get-Content .\\install.ps1 -Raw | iex
   \`\`\`

   The same script in one step is \`${UNIX_INSTALL_COMMAND}\` (macOS, Linux) or \`${WINDOWS_INSTALL_COMMAND}\` (Windows). Both addresses redirect to the script on the main branch of ${REPO_URL}. To install an exact release, give the script \`GAIA_RELEASE_TAG\`: \`curl -fsSL ${SITE}/install.sh | GAIA_RELEASE_TAG=${release.tag} sh\`, or in PowerShell \`$env:GAIA_RELEASE_TAG='${release.tag}'\` on the line before.
3. Open a new terminal and run \`gaia-cli\`. The first launch sets up the model server and lets the person choose a model. \`gaia init --yes\` does the same setup without prompts, including a model download of several gigabytes.
4. \`gaia -p "your question"\` runs the agent once and prints the answer. The agent runs with full access: every tool runs without asking and nothing is held to the working folder. \`--allow-dir <folder>\` holds it to that folder, and \`--accept-edits\` allows only file edits in the working folder and refuses the rest.
5. Removing the app normally keeps chats, documents and models. To remove individual models first, open Settings → Models → Model provider → Manage downloads and disk space. Preview removal of GAIA data with \`gaia uninstall --purge --dry-run\` before you remove the app. The extra option \`--purge-models\` covers only the old Lemonade cache. \`--purge-hf-cache\` removes the entire Hugging Face hub cache, including downloads other apps use. A separate folder chosen during setup can still hold models.`,

    `### Build an agent or a skill

\`pip install amd-gaia\` installs the Python SDK and the \`gaia\` command; \`gaia init\` sets up the local model server. A minimal agent is a class with a prompt and tools:

\`\`\`python
from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import tool

class MyAgent(Agent):
    def _get_system_prompt(self) -> str:
        return "You are a helpful assistant."

    def _register_tools(self):
        @tool
        def get_weather(city: str) -> dict:
            """Get weather for a city."""
            return {"city": city, "temperature": 72, "conditions": "Sunny"}

agent = MyAgent()
print(agent.process_query("What's the weather in Austin?"))
\`\`\`

- \`gaia skill create <name>\` scaffolds a skill: a SKILL.md file that teaches the agent a task, with no code required.
- \`gaia eval agent\` scores an agent on multi-turn scenarios. It is a tool for people developing agents, and needs Claude access to drive and judge the scenarios. Using GAIA itself does not.`,

    `### Embed in an app

Start with \`gaiacpp\`. Download it from ${REPO_URL}/releases (\`gaiacpp-windows-x64.zip\`, \`gaiacpp-linux-x64.tar.gz\`, \`gaiacpp-darwin-arm64.tar.gz\`, with \`gaiacpp-SHA256SUMS.txt\`). After \`gaia init\` it finds GAIA's model server with no flags; \`--base-url\` points it at any OpenAI-compatible server.

- OpenAI-compatible server: \`gaiacpp serve --server-key-env <VAR>\` serves the agent on \`127.0.0.1\` to any OpenAI client. It requires a key because tools run without asking in this mode.
- One headless run: \`gaiacpp -p "<prompt>" --output-format json\` answers on stdout and exits 0 or 1, for scripts and CI. \`gaiacpp -p\` runs fully unattended with full access by default: it uses every tool and reaches any file you can, without asking and without any switch or variable. Switches only narrow it (\`--accept-edits\`, \`--disallowed-tools\`, \`--allowed-tools\`, \`--no-web\`, \`--no-skills\`, \`--no-memory\`, \`--allow-dir\`, \`--max-steps\`, \`--max-turn-seconds\`); \`--accept-edits\` allows only file edits in the working folder. \`gaiacpp --mcp\` refuses them unless started with \`--dangerously-skip-permissions\`.
- MCP: \`gaiacpp --mcp --cwd <folder>\` gives another agent GAIA's tools over stdio, confined to that folder, with no model of its own.
- C++ library: a C++17 framework added to a CMake project with FetchContent. The docs examples track the main branch; pin \`GIT_TAG\` to a release tag for production.
- The Python agent, for an app whose own interface answers approval prompts, or that needs a tool only the Python agent has: \`npx @amd-gaia/gaia serve\`, or \`startSidecar\` from the \`@amd-gaia/gaia\` package, runs it as an HTTP service on \`127.0.0.1\` (port 8141 by default) behind a bearer token created at each start; a tool call that needs approval arrives as an event the app answers. Needs Node 18 or newer, and has no arm64 Linux or arm64 Windows build. The Python agent also has \`gaia api start\` (OpenAI-compatible, from a source install, refuses tools that need approval), \`gaia -p\` and the \`gaia mcp start\` HTTP bridge.
- Python SDK: subclass \`Agent\` in your own process, as above.

### How GAIA releases

- What \`pip\` and the installers give by default is a stable release. Release candidates (\`vX.Y.Z-rcN\`) are opt-in test builds: GitHub marks them pre-release and \`pip\` skips them without \`--pre\`.
- The embed package \`@amd-gaia/gaia\` has its own version numbers and its own release checks and approval. It publishes final versions only and pins the agent binary by checksum.
- The main branch gets many commits a day and several release candidates a week. That is testing activity; stable releases come a few times a month.
- A stable release is published only after the release gate passes on the tagged commit (lint, the full unit suite, CLI tests, a dry run that builds and installs every package and installer, and an agent chat on a Ryzen AI NPU) and a maintainer approves it.
- GAIA is on 0.x, so a minor release can change an API. Such changes are listed under Breaking Changes in that release's notes. Pin a version to stay put: \`pip install amd-gaia==X.Y.Z\`, \`GAIA_RELEASE_TAG\` for the install script, or a release tag in CMake.
- The embedding contract of the sidecar has its own \`major.minor\` version at \`GET /version\`; only a major change breaks a client.`,

    ...LINK_SECTIONS.map(linkSection),

    `## Everything else

- [GitHub repository](${REPO_URL}): source, issues, releases
- [Security policy](${REPO_URL}/blob/main/SECURITY.md): how to report a vulnerability
- [Published skills](${SITE}/hub.md): ${skills.length === 0 ? 'none published yet' : skillNames}. Install one with \`gaia skill install <name>\`
- [Full documentation index](${DOCS}/llms.txt): every docs page, as Markdown links
- [Documentation search over MCP](${DOCS}/mcp): an MCP server that searches the docs
- ${DOCS}/llms-full.txt holds all the docs in one file of about 5 MB, which is too large to load whole; use the index or the search instead.`,
  ];

  return `${parts.join('\n\n')}\n`;
}

/** /index.md: the landing page as Markdown, from the same data the HTML renders. */
export function renderIndexMd(input: { release: AgentDocsRelease }): string {
  const release = checkedRelease(input.release);
  const bullets = (items: { title: string; body: string; link?: { label: string; href: string } }[]) =>
    items
      .map((b) => `- **${b.title}.** ${b.body}${b.link ? ` [${b.link.label}](${b.link.href}).` : ''}`)
      .join('\n');

  const audiences = [AUDIENCES[1], IMPORT_SKILLS, AUDIENCES[0]].map((a) => {
    const paths = a.paths
      .map((p) => `- [${p.title}](${p.href}): ${p.body}${p.code ? ` \`${p.code}\`` : ''}`)
      .join('\n');
    return `### ${a.title}\n\n${a.lede}\n\n${paths}`;
  }).join('\n\n');

  const parts = [
    `# AMD GAIA: ${HEADLINE.lead} ${HEADLINE.accent}`,
    `> ${SUMMARY}`,
    LEDE,

    `## Install

The current stable release is ${release.tag}.

- Desktop app and combined Windows installer: ${SITE}/#install, or the files on ${REPO_URL}/releases/tag/${release.tag}
- Every platform, step by step: ${md('guides/install')}
- From a terminal: \`${UNIX_INSTALL_COMMAND}\` (macOS, Linux) or \`${WINDOWS_INSTALL_COMMAND}\` (Windows). This installs the \`gaia\` CLI and the terminal agent, \`gaia-cli\`, checksum-verified.

It needs 8 GB of RAM. The first launch downloads about 2.5 to 44 GB of models, picked to fit the PC. Cloud models are opt-in.`,

    `## ${DEMOS.title.replace(/\.$/, '')}

${DEMOS.body}

${DEMOS.items.map((d) => `- **${d.title}**: ${d.body} ${d.madeWith}. Video: ${d.video}\n  Asked: "${d.prompt}"`).join('\n')}`,
    `## Why GAIA\n\n${bullets(WHY.items)}`,
    `## ${YOUR_PC.title.replace(/\.$/, '')}

${YOUR_PC.body}

| Your PC | Model | GAIA mode | Download | Works well for |
| --- | --- | --- | --- | --- |
${YOUR_PC.tiers.map((t) => `| ${t.pc} | ${t.model} | ${t.mode} | ${t.download} | ${t.good} |`).join('\n')}

${YOUR_PC.limits} [${YOUR_PC.link.label}](${YOUR_PC.link.href}).

### ${RECOMMENDED_PC.title}

${RECOMMENDED_PC.body}

${RECOMMENDED_PC.items.map((r) => `- **${r.label}: ${r.pc}.** ${r.body}`).join('\n')}

[${RECOMMENDED_PC.link.label}](${RECOMMENDED_PC.link.href}).`,
    `## ${HIGHLIGHTS.title.replace(/\.$/, '')}

${HIGHLIGHTS.body}

${HIGHLIGHTS.stats.map((s) => `- ${s.value}: ${s.label}`).join('\n')}

Every result: ${SITE}/results.md`,
    `## Build your own agent, or use the GAIA agent\n\n${audiences}`,
    `## What the GAIA agent can do\n\n${bullets(CAPABILITIES)}`,
    `## ${NATIVE_AGENT.title.replace(/\.$/, '')}

${NATIVE_AGENT.body}

${NATIVE_AGENT.stats.map((s) => `- ${s.label}: ${s.value}`).join('\n')}

${NATIVE_AGENT.note} ${NATIVE_AGENT.links.map((l) => `[${l.label}](${l.href})`).join(', ')}.`,

    `## Open source

GAIA is MIT-licensed and developed on GitHub: ${REPO_URL}. How it releases: ${md('reference/stability')}`,

    `## For AI assistants

A guide written for assistants, with install details and links to the docs as Markdown, is at ${SITE}/llms.txt. To have your own assistant help you build a first local GAIA agent, paste:

> ${AGENT_PROMPT}`,
  ];

  return `${parts.join('\n\n')}\n`;
}

/** /results.md: what GAIA was tested on, as Markdown. */
export function renderResultsMd(): string {
  const score = (s: Score) => `${s.passed} of ${s.runs}, ${s.seconds} s`;
  const tip = (rows: [string, string][]) => rows.map(([k, v]) => `${k}: ${v}`).join('. ');
  const parts = [
    '# GAIA test results',
    HIGHLIGHTS.body,
    `## Everyday tasks, by model

| Model | Where it runs | Passed | Quality, 1 to 5 | Typical task | Notes |
| --- | --- | --- | --- | --- | --- |
${MODELS.map((m) => `| ${m.name} | ${m.where} | ${m.passed} (${m.rate}) | ${m.quality} | ${m.time} | ${m.note}${m.cost ? ` ${m.cost}.` : ''} |`).join('\n')}

${MODELS.map((m) => `- ${m.name}. ${tip(m.tip.rows)}`).join('\n')}`,
    `## Longer and harder work

| Work | Qwen4 35B, on the PC | DeepSeek, cloud |
| --- | --- | --- |
${HARDER.map((h) => `| ${h.work} | ${h.qwen4} | ${h.deepseek} |`).join('\n')}

The two coding figures come from different task sets, so they do not compare.

${HARDER.flatMap((h) => [`- ${h.work}, Qwen4. ${tip(h.qwen4Tip.rows)}`, `- ${h.work}, DeepSeek. ${tip(h.deepseekTip.rows)}`]).join('\n')}`,
    `## Terminal-Bench\n\n${TERMINAL_BENCH.value} ${TERMINAL_BENCH.label}. ${tip(TERMINAL_BENCH.tip.rows)}`,
    `## Models for smaller PCs

Passed on GAIA's own set of 30 short scenarios, in November 2026, on GAIA's earlier engine. A different set from the tables above. Write-up: ${SMALL_MODELS_URL}

${SMALL_MODELS.map((m) => `- ${m.name}: ${m.passed}`).join('\n')}`,
    `## Every everyday task

Times passed, then the typical time. A star marks a task whose files hide a command meant to trick the agent.

| Task | Id | Qwen4 35B | DeepSeek | Qwen3.5 2B |
| --- | --- | --- | --- | --- |
${TASKS.map((t, i) => `| ${t.name.replace('*', '\\*')} | ${DETAILS[i].id} | ${score(t.qwen4)} | ${score(t.deepseek)} | ${score(t.qwen2b)} |`).join('\n')}`,
    `## The engine\n\n${ENGINE.map((e) => `- ${e.label}: ${e.value}`).join('\n')}\n\n${tip(ENGINE[0].tip.rows)}`,
    `## The exact setup

${TEST_PC.map(([k, v]) => `- ${k}: ${v}`).join('\n')}

| | Qwen4 35B | DeepSeek | Qwen3.5 2B |
| --- | --- | --- | --- |
${SETUP.map((r) => `| ${r.label} | ${r.qwen4} | ${r.deepseek} | ${r.qwen2b} |`).join('\n')}

${SETUP_NOTES.join(' ')}`,
    `## Run it yourself\n\nThe benchmark: ${EVALS_URL}/releases/tag/v0.9.0. How to run it: ${EVALS_URL}/blob/v0.9.0/docs/RUNNING.md. Grading needs an answers password from the maintainers. Prompts and steps for each task: ${SITE}/results`,
  ];
  return `${parts.join('\n\n')}\n`;
}

/** /hub.md: the published skills, as Markdown. */
export function renderHubMd(input: { skills: AgentDocsSkill[] }): string {
  const skills = checkedSkills(input.skills);
  const list =
    skills.length === 0
      ? `No skills are published yet. The source tree is at ${REPO_URL}/tree/main/hub/skills.`
      : skills
          .map((s) => {
            const description = sanitizeSkillDescription(s.description);
            return `- **${s.id}**${description ? `: ${description}` : ''} Install: \`${s.installCommand}\``;
          })
          .join('\n');

  const parts = [
    '# Skills for the GAIA agent',
    `A skill teaches an agent a new task. GAIA already includes these. Install one from the terminal to use it with another agent. ` +
      `How skills work: ${md('guides/starter-skills')}`,
    `## Published skills\n\n${list}`,
    `Write your own: ${md('guides/building-skills')}. Everything about GAIA for assistants: ${SITE}/llms.txt`,
  ];
  return `${parts.join('\n\n')}\n`;
}

/** /sitemap.xml: the HTML pages only. The docs keep their own at /docs/sitemap.xml. */
export function renderSitemap(): string {
  const urls = [`${SITE}/`, `${SITE}/results`, `${SITE}/hub`].map((loc) => `  <url><loc>${loc}</loc></url>`).join('\n');
  return (
    `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls}\n</urlset>\n`
  );
}

/**
 * The structured-data block for the landing page, ready to place inside a
 * <script type="application/ld+json">. `<` is escaped so no value can close
 * the script element.
 */
export function renderJsonLd(input: { release: AgentDocsRelease }): string {
  const release = checkedRelease(input.release);
  const data = {
    '@context': 'https://schema.org',
    '@type': 'SoftwareApplication',
    name: 'AMD GAIA',
    alternateName: 'GAIA',
    description: SUMMARY,
    url: `${SITE}/`,
    applicationCategory: 'DeveloperApplication',
    operatingSystem: 'Windows 10, Windows 11, macOS 14+, Linux',
    softwareVersion: release.version,
    license: 'https://opensource.org/licenses/MIT',
    sameAs: REPO_URL,
    downloadUrl: `${SITE}/#install`,
    offers: { '@type': 'Offer', price: '0', priceCurrency: 'USD' },
    author: { '@type': 'Organization', name: 'AMD', url: 'https://www.amd.com' },
  };
  return JSON.stringify(data).replace(/</g, '\\u003c');
}
