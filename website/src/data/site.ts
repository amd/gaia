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
  'It works with your files, documents, code and the web. No account or subscription needed.';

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
    title: 'Use the GAIA agent',
    lede: 'No building needed. Install it and ask it to work on your files, documents and code.',
    paths: [
      {
        title: 'Desktop app guide',
        body: 'What each screen and setting does.',
        href: `${DOCS}/guides/agent-ui`,
      },
      {
        title: 'Terminal guide',
        body: 'Start it, then learn its commands and keys.',
        code: 'gaia-cli',
        href: `${DOCS}/guides/tui`,
      },
      {
        title: 'Ready-made skills',
        body: 'GAIA comes with the skills AMD publishes. Install one to use it with another agent. Each is signed and checked on install.',
        code: 'gaia skill install <name>',
        href: `${SITE}/hub`,
      },
    ],
  },
  {
    id: 'build',
    title: 'Build it yourself',
    lede: 'Prefer to write it yourself? Start with one of these.',
    paths: [
      {
        title: 'Write a skill',
        body: 'A skill is a text file, SKILL.md, that teaches the agent a new task. You do not need to write code.',
        code: 'gaia skill create <name>',
        href: `${DOCS}/guides/building-skills`,
      },
      {
        title: 'Python and C++ SDKs',
        body: 'Write your own agent from a prompt and a few tools. The SDK runs the loop and handles errors.',
        code: 'pip install amd-gaia',
        href: `${DOCS}/sdk`,
      },
      {
        title: 'Embed it in your own app',
        body: 'Run gaiacpp, the native agent, next to your app and call it from any OpenAI client. It adds about 10 MB to your download. Replace my-key with your own key. This is the macOS, Linux and Git Bash form.',
        code: 'SERVE_KEY=my-key gaiacpp serve --server-key-env SERVE_KEY',
        href: `${DOCS}/guides/embed`,
      },
    ],
  },
];

// Skills written for other agents use the same SKILL.md file. All three commands
// were run against the published package; code in a skill is refused by default.
export const IMPORT_SKILLS: Audience = {
  id: 'import-skills',
  title: 'Bring skills you already have',
  lede: 'GAIA uses the same SKILL.md format as Claude Code, Codex and other agents, so you can add their skills too.',
  paths: [
    {
      title: 'From a GitHub link',
      body: 'Link to a whole repository or one skill folder. GAIA shows you what is in it before adding anything.',
      code: 'gaia skill add https://github.com/anthropics/skills/tree/main/skills/internal-comms',
      href: `${DOCS}/guides/starter-skills#add-skills-from-a-link`,
    },
    {
      title: 'From a folder on your PC',
      body: 'Point to the folder that holds the SKILL.md file.',
      code: 'gaia skill import ~/.claude/skills/my-skill',
      href: `${DOCS}/guides/starter-skills#from-a-checkout-or-a-local-folder`,
    },
    {
      title: 'From a zip file',
      body: 'Use a file on your PC or an https link to one. GAIA checks every skill first and leaves out any that contain code unless you allow it.',
      code: 'gaia skill import my-skill.zip',
      href: `${DOCS}/guides/starter-skills#add-skills-from-a-link`,
    },
  ],
};

export interface Bullet {
  title: string;
  body: string;
  link?: { label: string; href: string; emoji?: string };
}

// Why someone would pick GAIA, strongest first: where does my work go, what does it
// cost, will it run here, is it a chore to set up, how much does it nag. Each line has to hold for a default install, and names its limit.
export const WHY = {
  title: 'Your work stays with you.',
  items: [
    {
      title: 'Private by default',
      body: 'With a local model, your chats and documents stay on your PC. There is no usage tracking, and one setting blocks cloud models. After setup, local chat works offline. Web searches, downloads and connected services need internet access.',
    },
    {
      title: 'No usage fees',
      body: 'A local model has no message limits and no subscription, and you do not pay per use.',
    },
    {
      title: 'Runs on the PC you have',
      body: 'Windows, Linux or an Apple Silicon Mac, from 8 GB of RAM. You do not need an AMD processor or an NPU. GAIA can use the XDNA2 NPU in Ryzen™ AI 300, 400 and Max series PCs.',
    },
    {
      title: 'Sets itself up',
      body: 'You do not need an API key. Setup picks a model that fits your memory, downloads it and runs it on your PC with',
      link: { label: 'Lemonade', href: 'https://lemonade-server.ai/', emoji: '🍋' },
    },
    {
      title: 'Asks before risky steps',
      body: 'In the desktop app, GAIA does routine work on its own and asks you first before risky steps, such as deleting data or sending a message. Smaller models ask more often. You can change this in Settings.',
    },
    {
      title: 'Open source',
      body: 'GAIA has an MIT license and is developed in public. You can read the code, change it, add skills or use it in your own app.',
    },
  ] as Bullet[],
};

export interface PcTier {
  pc: string;
  model: string;
  /** GAIA's mode on that PC, and what it turns on. */
  mode: string;
  download: string;
  good: string;
}

// What setup picks, from docs/reference/cli.mdx "Choosing models" and the
// download sizes in docs/guides/install.mdx. What starts switched off comes
// from src/gaia/harness_modes.json. `good` lists only work the model passed in
// tests: Qwen4 and Qwen3.5 2B on /results, Gemma in
// tests/fixtures/eval_baselines/gaia-flagship and small_models_2026-11.md.
export const YOUR_PC = {
  title: 'What to expect on your PC.',
  body:
    'Setup picks a model that fits your memory and turns on the parts of GAIA that model can handle. You can change both.',
  tiers: [
    {
      pc: '8 or 16 GB of RAM',
      model: 'Qwen3.5 2B',
      mode: 'Light: chat, files and the web',
      download: 'About 2.5 GB',
      good: 'Summarizing a short report, finding facts on a web page, and simple questions about a small sales file. It passed about one in three of our everyday test runs, so check its answers. It is too small for coding and large spreadsheets.',
    },
    {
      pc: '32 GB of RAM',
      model: 'Gemma 4 E4B',
      mode: 'Balanced: adds document search, reading pictures, memory and skills',
      download: 'About 6 GB',
      good: 'Answering questions from your documents, including long ones, looking things up on the web, and reading text in pictures.',
    },
    {
      pc: '64 or 128 GB of RAM, with a large integrated GPU such as Ryzen™ AI Max',
      model: 'Qwen4 35B',
      mode: 'Full: everything, including helper agents',
      download: 'About 44 GB',
      good: 'Cleaning up spreadsheets, fixing code, working through long documents, and building simple websites like the ones in the videos. For long office jobs, such as a full workbook or slide deck, use a cloud model.',
    },
  ] as PcTier[],
  limits:
    'A 24 GB PC gets the same as a 32 GB one. A 64 GB PC without a large integrated GPU gets Gemma 4 E4B, and a graphics card ' +
    'with its own memory can change the model. Local models are usually slower and less capable than the largest cloud ' +
    'models, and small ones make more mistakes, so check answers that matter. You can also use a cloud model with your own key. ' +
    'Your chat then goes to that provider. GAIA never switches to a cloud model unless you choose one.',
  link: { label: 'Local and cloud models', href: `${DOCS}/guides/ai-providers` },
};

// What to buy, for someone choosing a PC. Every entry runs the model setup picks
// for it (YOUR_PC); the 42 GB is Qwen4's need in docs/guides/ai-providers.mdx.
export const RECOMMENDED_PC = {
  title: 'Recommended hardware',
  body: 'You can start on the PC you have. If you are choosing one for local AI, look for this.',
  items: [
    {
      label: 'Best',
      pc: 'Ryzen™ AI Max+ 395 mini PC with 128 GB',
      body: 'The PC in both videos and in our tests. It runs Qwen4 35B with the most room for long chats, big documents and your other apps.',
    },
    {
      label: 'Good',
      pc: 'Ryzen™ AI Max PC with 64 GB',
      body: 'Runs the same model with less room for long chats. The GPU needs about 42 GB of the memory. You may have to raise its share first.',
    },
    {
      label: 'Everyday',
      pc: 'Any PC with 32 GB',
      body: 'Runs Gemma 4 E4B for questions, documents and shorter jobs, with memory left for your other apps.',
    },
  ],
  link: { label: 'Give the GPU more memory', href: `${DOCS}/guides/ai-providers#give-the-gpu-more-memory` },
};

// What the agent does in both apps, each with the limit that applies to it:
// Light mode (16 GB of RAM or less, local model) keeps chat, files, code, the
// shell and the web but not document search; automations deliver to the
// desktop app, and to Discord once connected; making pictures, music and sound
// effects is withheld on the compact model tier (Gemma E4B, the small Qwen3.5 models).
export const CAPABILITIES: Bullet[] = [
  {
    title: 'Answers from your documents',
    body: 'PDFs, Office files and notes, indexed on your PC. Starts switched off on PCs with 16 GB of RAM or less, unless you use a cloud model.',
  },
  {
    title: 'Works on your files and code',
    body: 'Reads, edits and runs commands in the folders you allow. In a chat, it asks before it reaches outside them, unless you give it full access.',
  },
  {
    title: 'Looks things up on the web',
    body: 'Searches and reads pages when a task needs something it does not have.',
  },
  {
    title: 'Works while you are away',
    body: 'Reminders, alerts and scheduled summaries arrive in the desktop app, and on Discord or Slack if you connect them. Your PC has to be on.',
  },
  {
    title: 'More with a larger model',
    body: 'Mail, calendar and large spreadsheets work best with a large local model or a cloud model.',
  },
  {
    title: 'Shows its work',
    body: 'Every step it takes is listed as it runs, so you can see what it read, changed and ran.',
  },
];

export interface Demo {
  title: string;
  /** The first message, word for word. */
  prompt: string;
  body: string;
  /** Which build of the model made it, as the video itself shows. */
  madeWith: string;
  video: string;
  poster: string;
}

// Filmed on GAIA v0.28.2 on a Strix Halo PC (128 GB); waiting is sped up and labelled in the videos.
export const DEMOS = {
  title: 'See what GAIA can do.',
  body: 'GAIA v0.28.2 did both jobs with Qwen4 35B, a model running on the PC itself: a Ryzen™ AI Max+ 395 with 128 GB. Waiting is sped up, and the videos show by how much. Smaller PCs run smaller models, which suit shorter jobs.',
  items: [
    {
      title: 'A solar system you can fly through',
      prompt:
        'Build me a 3D solar system that looks like the opening of a space movie. Fly me past the planets with some chill space music, then let me explore on my own. Make it gorgeous, and show me when it\'s ready!',
      body: 'One message, 11 minutes. GAIA wrote the page and its music, watched its own tour in the built-in browser and fixed the timing.',
      madeWith: 'Made with Qwen4 35B on Loom, an experimental option you can choose',
      video: 'https://assets.amd-gaia.ai/videos/solar-system.mp4',
      poster: '/demos/solar-system.jpg',
    },
    {
      title: "A coffee shop's website, tested like a customer",
      prompt:
        "Build a one-page website for Harbor Coffee from the files in this folder: our story, the full menu, and this month's best sellers. Make it warm and inviting, save it in a folder called site, then open it in the browser beside this chat.",
      body: 'Two messages. GAIA read the notes, prices and sales, built the site, then clicked through it and added the menu it was missing.',
      madeWith: 'Made with the standard Qwen4 35B',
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
// largest, Linux, is 32 MB in v0.28.3-rc17); memory is the agent's peak_rss_mb over
// 388 benchmark trials on Linux, the figures docs/cpp/gaia-agent.mdx states;
// start-up is launch to answering an MCP tools/list on Windows, warm; the
// one-task time is gaiacpp -p against a model server that replies at once
// (docs/guides/embed.mdx).
export const NATIVE_AGENT = {
  title: 'gaiacpp: the whole agent in under 35 MB.',
  body:
    'gaiacpp is the GAIA agent as one native program: files, shell, code, documents, web search and memory, ' +
    'with no Python runtime. That leaves more memory for your model and your other apps. The model and the ' +
    'desktop window run separately and need their own.',
  stats: [
    { value: '< 35 MB', label: 'The engine, on every platform' },
    { value: '75 ms', label: 'Median start-up on one Windows PC' },
    { value: '17 MB', label: 'Median peak memory' },
    { value: '47 MB', label: 'Most it used in 388 tasks' },
  ] as Stat[],
  note:
    'We timed start-up from launch to listing tools with a warm cache. ' +
    'Reading a file and answering took 0.08 s of agent time in a separate test. ' +
    'Run it by itself in a terminal or a script, or put it inside your own app.',
  links: [
    { label: 'Embed it in your app', href: `${DOCS}/guides/embed` },
    { label: 'gaiacpp guide', href: `${DOCS}/cpp/gaia-agent` },
  ],
};
