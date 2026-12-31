// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What the landing page says, as data. The HTML page (pages/index.astro) and
// the files written for AI agents (data/agent-docs.ts: /llms.txt, /index.md)
// both read it, so the two cannot drift apart.

export const SITE = 'https://amd-gaia.ai';
export const DOCS = `${SITE}/docs`;
export const REPO_URL = 'https://github.com/amd/gaia';

// The one description of GAIA. The README opens with it and repeats WHY and
// YOUR_PC below; readme.test.ts fails when the two differ.
export const SUMMARY =
  'GAIA is a free, open-source (MIT) AI agent from AMD that runs on your own PC. It works with your ' +
  'files, documents, code and the web, in a desktop app or a terminal, on Windows, macOS (Apple Silicon) ' +
  'and Linux. Models run locally by default, and cloud models are opt-in. Its engine, gaiacpp, is one ' +
  'program of under 35 MB that you can embed in your own app, and Python and C++ SDKs let you build your ' +
  'own agents.';

// The headline, split where the page changes color. The Markdown copy joins the two.
export const HEADLINE = { lead: 'An AI agent that runs on', accent: 'your PC' };

// The hero's second line. It names no other AI tool: a mention of one reads as
// something the app needs.
export const LEDE =
  'Give it your files, documents, code or a question for the web. It does the work on your own PC, ' +
  'and what you give it stays there by default. No account and no other AI tool needed.';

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
    lede: 'Make your own agent, or put one inside your app, with the skills, tests and SDKs that built the GAIA agent.',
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
        body: 'Run gaiacpp, the native agent, beside your app and call it from any OpenAI client or over MCP. It adds about 10 MB to your download.',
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

// Why someone would pick GAIA, in the order people ask: will it run here, is it
// a chore to set up, where does my work go, how much does it nag, what does it
// cost me. Each line has to hold for a default install, and names its limit.
export const WHY = {
  title: 'Your work stays with you.',
  items: [
    {
      title: 'Runs on the PC you have',
      body: 'Windows, Linux or an Apple Silicon Mac, from 8 GB of RAM. You do not need an AMD processor or an NPU. If you have a Ryzen™ AI PC, GAIA can use its NPU too.',
    },
    {
      title: 'Sets itself up',
      body: 'No model server to configure and no API key to find. Setup picks a model that fits your memory, downloads it and starts it.',
    },
    {
      title: 'Private by default',
      body: 'No account and no usage tracking. With a local model, your chats and documents stay on your PC, and once set up, GAIA works without a connection, apart from the web, mail and calendar. One setting blocks cloud models entirely.',
    },
    {
      title: 'Asks when it matters',
      body: 'In the desktop app, routine work just runs. Anything that could do lasting harm stops and asks, and says why. Pick a stricter or looser mode at any time.',
    },
    {
      title: 'No meter running',
      body: 'A local model has no message limit, no subscription and no price per word. Leave it on a long job without watching a bill.',
    },
    {
      title: 'Yours to open up',
      body: 'MIT-licensed and developed in public. Read how it works, change it, teach it new skills or put it inside your own app.',
    },
  ] as Bullet[],
};

export interface PcTier {
  pc: string;
  model: string;
  download: string;
  gets: string;
}

// What setup picks, from docs/reference/cli.mdx "Choosing models" and the
// download sizes in docs/guides/install.mdx. What starts switched off comes
// from src/gaia/harness_modes.json.
export const YOUR_PC = {
  title: 'What to expect on your PC.',
  body:
    'Setup picks the model for you, and you can change it. A graphics card with its own memory can change the pick.',
  tiers: [
    {
      pc: '8 to 16 GB of RAM',
      model: 'Qwen3.5 2B',
      download: 'About 2.5 GB',
      gets: 'Chat, files, code and the web. Good for short, simple jobs. Memory and document search start switched off.',
    },
    {
      pc: '24 GB of RAM or more',
      model: 'Gemma 4 E4B',
      download: 'About 6 GB',
      gets: 'Adds answers from your documents, pictures it can read, memory and skills.',
    },
    {
      pc: '64 GB or more with a large integrated GPU, such as Ryzen™ AI Max, or a 48 GB graphics card',
      model: 'Qwen4 35B',
      download: 'About 44 GB',
      gets: 'Adds mail, calendar and spreadsheets, and suits longer jobs, like the two in the videos.',
    },
  ] as PcTier[],
  limits:
    'A model on your PC is usually slower and less capable than the largest cloud models, and small models make more mistakes, ' +
    'so check answers that matter. For a harder job you can choose a cloud model with your own key. Your chat then goes to that ' +
    'provider, and GAIA only switches when you do.',
  link: { label: 'Local and cloud models', href: `${DOCS}/guides/ai-providers` },
};

// What the agent does in both apps, each with the limit that applies to it:
// Light mode (16 GB of RAM or less, local model) keeps chat, files, code, the
// shell and the web but not document search; automations deliver to the
// desktop app, and to Discord once connected; mail, calendar and spreadsheets are withheld on the compact model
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
    body: 'Reminders, alerts and scheduled summaries arrive in the desktop app, and on Discord if you connect it. Your PC has to be on.',
  },
  {
    title: 'More with a larger model',
    body: 'Mail, calendar and spreadsheets work with a large local model or a cloud model.',
  },
  {
    title: 'Shows its work',
    body: 'Every step it takes is listed as it runs, so you can see what it read, changed and ran.',
  },
];

// How it is built. Every line is a real property of the system: the GPU and
// opt-in NPU path through Lemonade, runtime-loaded signed skills, and the
// shared tool-mixin registry.
export const ARCHITECTURE: Bullet[] = [
  {
    title: 'Your PC does the work',
    body: 'Models run on your GPU, or on the NPU of a Ryzen™ AI 300-series or newer PC when you choose it, served locally by',
    link: { label: 'Lemonade', href: 'https://lemonade-server.ai/', emoji: '🍋' },
  },
  {
    title: 'Skills, not more installs',
    body: 'Small signed packages the agent picks up and puts down while it runs.',
  },
  {
    title: 'Tools snap together',
    body: 'Files, web, SQL and search: one set every agent composes by name.',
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
  body: 'Two real jobs, done by a local model (Qwen4 35B) on one Ryzen™ AI Max PC with 128 GB of memory. Waiting is sped up, and the videos say by how much.',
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

// gaiacpp's own figures. The size covers every platform's release file (the
// largest, Linux, is 32 MB in v0.28.3); memory is the agent's peak_rss_mb over
// 388 benchmark trials on Linux, the figures docs/cpp/gaia-agent.mdx states;
// start-up is launch to answering an MCP tools/list on Windows, warm; the
// one-task time is gaiacpp -p against a model server that replies at once
// (docs/guides/embed.mdx).
export const NATIVE_AGENT = {
  title: 'gaiacpp: the whole agent in under 35 MB.',
  body:
    'gaiacpp is the GAIA agent as one native program: files, shell, code, documents, web search and memory, ' +
    'with no Python runtime. The memory it saves goes to your model and your other apps. The model and the ' +
    'desktop window run separately and need their own.',
  stats: [
    { value: '< 35 MB', label: 'The whole engine, on any platform' },
    { value: '50 ms', label: 'To start and list its tools' },
    { value: '17 MB', label: 'Median peak memory' },
    { value: '47 MB', label: 'Most it used in 388 tasks' },
  ] as Stat[],
  note:
    'A task that reads a file and answers takes it 0.08 s of its own time; the rest is the model. ' +
    'Run it by itself in a terminal or a script, or put it inside your own app.',
  links: [
    { label: 'Embed it in your app', href: `${DOCS}/guides/embed` },
    { label: 'gaiacpp guide', href: `${DOCS}/cpp/gaia-agent` },
  ],
};
