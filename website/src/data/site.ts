// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What the landing page says, as data. The HTML page (pages/index.astro) and
// the files written for AI agents (data/agent-docs.ts: /llms.txt, /index.md)
// both read it, so the two cannot drift apart.

export const SITE = 'https://amd-gaia.ai';
export const DOCS = `${SITE}/docs`;
export const REPO_URL = 'https://github.com/amd/gaia';

// The one description of GAIA. The README, setup.py, the docs landing page and
// the npm package carry the same sentence; change them together.
export const SUMMARY =
  "GAIA is AMD's open-source (MIT) agent framework and harness, with Python and C++ SDKs, " +
  'for building, running and embedding AI agents. It runs models locally by default on ' +
  'Windows, macOS (Apple Silicon) and Linux, is tuned for AMD Ryzen AI PCs, and can use ' +
  'cloud models when you opt in.';

// The hero's second line. It names no other AI tool: a mention of one reads as
// something the app needs.
export const LEDE =
  'GAIA is an open-source framework for AI agents that run on your own PC. The GAIA agent ' +
  'is the one we built with it. It works on its own: no account and no other AI tool needed.';

export const UNIX_INSTALL_COMMAND = 'curl -fsSL https://amd-gaia.ai/install.sh | sh';

// What a visitor pastes into their own AI agent. It asks for an explanation
// first and for consent before any command, so "help me" is never read as
// permission to install.
export const AGENT_PROMPT =
  `Read ${SITE}/llms.txt, then tell me what GAIA is and what installing it would ` +
  'change on this computer. Ask me before running anything.';

export interface Path {
  title: string;
  body: string;
  href: string;
  code?: string;
}

export interface Audience {
  id: string;
  title: string;
  lede: string;
  paths: Path[];
}

// The two audiences, side by side and equally weighted: people who want to use
// an agent harness, and people who want to build one. Every command here is a
// real entry point (`gaia skill create` is in src/gaia/skills/cli.py), and
// every href is a live docs page.
export const AUDIENCES: Audience[] = [
  {
    id: 'use',
    title: 'Use GAIA',
    lede: 'Install the GAIA agent and give it work over your files, data and code.',
    paths: [
      {
        title: 'GAIA Agent UI',
        body: 'Chat, documents and files in a window, with every tool call shown as it runs.',
        href: `${DOCS}/guides/agent-ui`,
      },
      {
        title: 'GAIA Terminal UI',
        body: 'The same agent in your shell, on every platform GAIA builds for.',
        code: 'gaia-cli',
        href: `${DOCS}/guides/tui`,
      },
      {
        title: 'Embed it in your own app',
        body: 'Run the agent as a local sidecar from Node, or call it over an OpenAI-compatible API.',
        code: 'npm install @amd-gaia/gaia',
        href: `${DOCS}/guides/embed`,
      },
    ],
  },
  {
    id: 'build',
    title: 'Build with GAIA',
    lede: 'Make your own agent harness with the same tools that built the GAIA agent.',
    paths: [
      {
        title: 'Skills',
        body: 'Teach an agent a new task with a SKILL.md file. No code required.',
        code: 'gaia skill create <name>',
        href: `${DOCS}/guides/building-skills`,
      },
      {
        title: 'Python SDK',
        body: 'A base agent class with tool calling, state and error recovery. A minimal harness is a prompt and some tools.',
        code: 'pip install amd-gaia',
        href: `${DOCS}/sdk`,
      },
      {
        title: 'C++ SDK',
        body: 'A C++17 agent framework for a CMake project: the agent loop, a tool registry and an MCP client.',
        href: `${DOCS}/cpp/overview`,
      },
    ],
  },
];

export interface Bullet {
  title: string;
  body: string;
  link?: { label: string; href: string; emoji?: string };
}

// What the agent does in both apps, each with the limit that applies to it:
// Light mode (16 GB of RAM or less, local model) keeps chat, files, code, the
// shell and the web but not document search; automations deliver through
// Discord; mail, spreadsheets, pictures and transcripts need a larger model or
// Full mode.
export const CAPABILITIES: Bullet[] = [
  {
    title: 'Answers from your documents',
    body: 'PDFs and notes indexed on the machine, never uploaded. On by default with more than 16 GB of RAM, or with a cloud model.',
  },
  {
    title: 'Works on your files and code',
    body: 'Reads, edits and runs commands in the folders you allow, with the rest of the disk off limits.',
  },
  {
    title: 'Looks things up on the web',
    body: 'Searches and reads pages when a task needs something it does not have.',
  },
  {
    title: 'Works while you are away',
    body: 'Reminders, alerts and scheduled summaries it runs on its own and sends you on Discord. Pause or remove any of them.',
  },
  {
    title: 'Does more on a bigger PC',
    body: 'Mail and calendar, spreadsheets, pictures and transcripts of recordings, on PCs with the memory for a larger model.',
  },
  {
    title: 'Asks before it acts',
    body: 'Writing a file, editing one, running a command or running code waits for your yes until you decide otherwise.',
  },
];

// Why it is built this way. Every line is a real property of the system: the
// GPU and opt-in NPU path through Lemonade, the Light/Balanced/Full modes
// chosen from installed RAM, the Local/Cloud run mode and the local_ai_only
// policy, runtime-loaded signed skills, the shared tool-mixin registry, and
// the gaiacpp harness. Its memory figures are the agent's own peak_rss_mb over
// 388 benchmark trials on Linux; docs/cpp/gaia-agent.mdx states the same ones.
export const ARCHITECTURE: Bullet[] = [
  {
    title: 'Your PC does the work',
    body: 'Models run on the GPU, or on the NPU of a Ryzen™ AI 300-series or newer PC when you choose it, served locally by',
    link: { label: 'Lemonade', href: 'https://lemonade-server.ai/', emoji: '🍋' },
  },
  {
    title: 'Sized to your PC',
    body: 'Setup picks a model and how much of the agent runs to fit your memory, from 8 GB of RAM up. You can change either.',
  },
  {
    title: 'Local or cloud, your call',
    body: 'One control switches between a model on your PC and a cloud one, and one setting blocks cloud entirely. Never a silent fallback.',
  },
  {
    title: 'Skills, not more installs',
    body: 'Small signed packages the agent picks up and puts down while it runs.',
  },
  {
    title: 'Tools snap together',
    body: 'Files, web, SQL and search: one set every agent composes by name.',
  },
  {
    title: 'A native agent too',
    body: 'The same agent as one native binary with no Python runtime. Across 388 long coding tasks its memory peaked at a median of 17 MB and never passed 47 MB. In beta as',
    link: { label: 'gaiacpp', href: `${DOCS}/cpp/gaia-agent` },
  },
];
