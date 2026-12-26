// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What the landing page says, as data. The HTML page (pages/index.astro) and
// the files written for AI agents (data/agent-docs.ts: /llms.txt, /index.md)
// both read it, so the two cannot drift apart.

export const SITE = 'https://amd-gaia.ai';
export const DOCS = `${SITE}/docs`;
export const REPO_URL = 'https://github.com/amd/gaia';

// The one description of GAIA. The README opens with the same sentence, and
// setup.py and the docs landing page carry a shorter form of it.
export const SUMMARY =
  "GAIA is AMD's open-source (MIT) agent framework and harness, with Python and C++ SDKs, " +
  'for building, running and embedding local AI agents. Its native agent, gaiacpp, is one 18 to 28 MB ' +
  'binary that typically uses under 30 MB of memory. It runs models on your own PC by default, on ' +
  'Windows, macOS (Apple Silicon) and Linux, is tuned for AMD Ryzen AI PCs, and can use ' +
  'cloud models when you opt in.';

// The hero's second line. It names no other AI tool: a mention of one reads as
// something the app needs.
export const LEDE =
  'GAIA is a free, open-source local AI agent: it runs on your own PC. It works with your files, ' +
  'your documents and the web, and what you give it stays on your machine by default. ' +
  'No account and no other AI tool needed.';

export const UNIX_INSTALL_COMMAND = 'curl -fsSL https://amd-gaia.ai/install.sh | sh';

// The live guide for building a first local agent, and the short prompt a
// visitor pastes into their own AI agent. The prompt asks for consent before
// any command, so "help me" is never read as permission to run one.
// AGENT_GUIDE is the HTML page for human visitors. The docs site serves the
// same page as Markdown at the .md suffix, and the agent-facing prompt points
// at that variant: agents fetch clean Markdown, not the HTML app shell.
export const AGENT_GUIDE = `${DOCS}/guides/custom-agent`;
export const AGENT_GUIDE_MD = `${AGENT_GUIDE}.md`;
export const AGENT_PROMPT =
  `Read ${SITE}/llms.txt and ${AGENT_GUIDE_MD}, then help me build my first local GAIA agent. ` +
  'Ask me before running anything.';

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
    lede: 'Install the ready-made GAIA agent and give it work over your files, data and code.',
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
        title: 'Ready-made skills',
        body: 'Add a published skill to teach the agent a new task. Each one is signed and checked on install.',
        code: 'gaia skill install <name>',
        href: `${SITE}/hub`,
      },
    ],
  },
  {
    id: 'build',
    title: 'Build with GAIA',
    lede: 'Make your own agent, or put one inside your app, with the tools that built the GAIA agent.',
    paths: [
      {
        title: 'Skills',
        body: 'Teach an agent a new task with a SKILL.md file. No code required.',
        code: 'gaia skill create <name>',
        href: `${DOCS}/guides/building-skills`,
      },
      {
        title: 'Python and C++ SDKs',
        body: 'A base agent class that runs the tool loop, state and error recovery. A minimal agent is a prompt and some tools.',
        code: 'pip install amd-gaia',
        href: `${DOCS}/sdk`,
      },
      {
        title: 'Embed it in your own app',
        body: 'Run gaiacpp, the native agent, beside your app and call it from any OpenAI client or over MCP. It adds a few megabytes to your download.',
        code: 'gaiacpp serve --server-key-env SERVE_KEY',
        href: `${DOCS}/guides/embed`,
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
// Discord; mail, calendar and spreadsheets are withheld on the compact model
// tier (Gemma E4B, the small Qwen3.5 models).
export const CAPABILITIES: Bullet[] = [
  {
    title: 'Answers from your documents',
    body: 'PDFs and notes are indexed on your PC, and with a local model nothing leaves it. Starts switched off on PCs with 16 GB of RAM or less, unless you use a cloud model.',
  },
  {
    title: 'Works on your files and code',
    body: 'Reads, edits and runs commands in the folders you allow. Reaching outside them asks first.',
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
    title: 'More with a larger model',
    body: 'Mail, calendar and spreadsheets work with a large local model or a cloud model.',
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
    title: 'A native agent',
    body: 'One small native program with no Python, in the desktop app, the terminal or your own app. Fewer tools than the Python agent so far. See',
    link: { label: 'gaiacpp', href: `${DOCS}/cpp/gaia-agent` },
  },
];

export interface Demo {
  title: string;
  /** The first message, word for word. */
  prompt: string;
  body: string;
  video: string;
  poster: string;
}

// Filmed on GAIA v0.28.2 with Qwen4-35B-A3B on a Strix Halo PC (128 GB); waiting is sped up and labelled in the videos.
export const DEMOS = {
  title: 'Ask in plain words. Watch it work.',
  body: 'Two real jobs, done by a model running on one PC. Waiting is sped up, and the videos say by how much.',
  items: [
    {
      title: 'A solar system you can fly through',
      prompt:
        'Build me a 3D solar system that looks like the opening of a space movie. Fly me past the planets with some chill space music, then let me explore on my own. Make it gorgeous, and show me when it\'s ready!',
      body: 'One message, 11 minutes. GAIA wrote the page and its music, watched its own tour in the built-in browser and fixed the timing.',
      video: 'https://assets.amd-gaia.ai/videos/solar-system.mp4',
      poster: '/demos/solar-system.jpg',
    },
    {
      title: "A coffee shop's website, tested like a customer",
      prompt: 
        "Build a one-page website for Harbor Coffee from the files in this folder: our story, the full menu, and this month's best sellers. Make it warm and inviting, save it in a folder called site, then open it in the browser beside this chat.",
      body: 'Two messages, a little over three minutes. GAIA read the notes, prices and sales, built the site, then clicked through it and added the menu it was missing.',
      video: 'https://assets.amd-gaia.ai/videos/coffee-shop-website.mp4',
      poster: '/demos/coffee-shop.jpg',
    },
  ] as Demo[],
};

export interface Stat {
  value: string;
  label: string;
}

// gaiacpp's own figures. Sizes are the v0.28.2 release files; memory is the
// agent's peak_rss_mb over 388 benchmark trials on Linux, the figures
// docs/cpp/gaia-agent.mdx states; start-up is launch to answering an MCP tools/list on Windows, warm;
// the one-task time is gaiacpp -p against a model server that replies at once (docs/guides/embed.mdx).
export const NATIVE_AGENT = {
  title: 'gaiacpp: the whole agent in 18 to 28 MB.',
  body:
    'gaiacpp is the GAIA agent as one native program: files, shell, code, documents, web search and memory, ' +
    'with no Python runtime. The model runs separately, so the agent stays this small on any PC.',
  stats: [
    { value: '18 MB', label: 'Binary on Windows (8 MB zipped)' },
    { value: '50 ms', label: 'To start and list its tools' },
    { value: '17 MB', label: 'Median peak memory' },
    { value: '47 MB', label: 'Most it used in 388 tasks' },
  ] as Stat[],
  note:
    'A task that reads a file and answers takes it 0.08 s of its own time; the rest is the model. ' +
    'Choose gaiacpp in the desktop app under Settings › Agent & model, or with /agent gaiacpp in the terminal.',
  links: [
    { label: 'Embed it in your app', href: `${DOCS}/guides/embed` },
    { label: 'gaiacpp guide', href: `${DOCS}/cpp/gaia-agent` },
  ],
};
