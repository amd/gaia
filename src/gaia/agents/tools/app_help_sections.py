# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The app guides, cut into sections for the ``app_help`` tool.

Generated from ``docs/guides`` by ``util/build_app_help.py``. Do not edit:
change the guide and run the script.
"""

# pylint: disable=line-too-long,too-many-lines

#: ``(app, title, text)`` for each guide section, in guide order.
SECTIONS = (
    (
        "agent_ui",
        "GAIA desktop app",
        "Ask your PC to find that contract you downloaded last month. Drop in a spreadsheet and ask what's in it. Have a long report summarized, or a cited research brief written from the web. GAIA does it in one chat window, on your own hardware, with nothing leaving your PC unless you say so.",
    ),
    (
        "agent_ui",
        "GAIA desktop app › Get started in minutes",
        "Install, pick a model, ask your first question",
    ),
    (
        "agent_ui",
        "GAIA desktop app › See what it can do",
        "Every feature, why it's useful, and something to try",
    ),
    (
        "agent_ui",
        "GAIA desktop app › Why people use it › Private by default",
        "The model runs on your PC. Your chats, files and documents stay on it. No account, no API key.",
    ),
    (
        "agent_ui",
        "GAIA desktop app › Why people use it › It does the work",
        "GAIA reads your files, searches your PC, browses the web and writes documents, and asks before it changes anything.",
    ),
    (
        "agent_ui",
        "GAIA desktop app › Why people use it › Free and open",
        "Open source under the MIT license. Run a model on your own hardware, or switch to Fireworks AI, the AMD LLM Gateway or another provider when you choose.",
    ),
    (
        "agent_ui",
        "GAIA desktop app › What it's good for › Make sense of documents",
        '*"Compare these two contracts and list the differences."* PDFs, Office files, spreadsheets and code, read on your PC.',
    ),
    (
        "agent_ui",
        "GAIA desktop app › What it's good for › Find things on your PC",
        '*"Show me the largest files on my Desktop."* By name, type, content or date.',
    ),
    (
        "agent_ui",
        "GAIA desktop app › What it's good for › Research a topic",
        "GAIA searches the web, reads the sources and writes a short report that cites each one.",
    ),
    (
        "agent_ui",
        "GAIA desktop app › What it's good for › Everyday answers you can use",
        '*"Give me a banana bread recipe."* Recipes, workouts, trip plans and calculators arrive as cards with timers and checkboxes.',
    ),
    (
        "agent_ui",
        "GAIA desktop app › What it's good for › Get work done in your folders",
        "GAIA asks first, shows what it changed, and **Undo** puts the files it edited back.",
    ),
    (
        "agent_ui",
        "GAIA desktop app › What it's good for › Let it work while you're away",
        '*"Every morning at 8, check the weather and tell me if I need an umbrella."* Then check in from your phone.',
    ),
    (
        "agent_ui",
        "GAIA desktop app › What you need",
        "- A Windows, Linux or macOS PC. Setup checks what it can run and suggests a model that fits.\n- Disk space for a model if you run locally: from about 2 GB on a 16 GB PC to about 37 GB on a PC that fits the large model. Setup picks the model that fits and shows its size before anything downloads.\n- Prefer not to download a model? Any PC can use a cloud model instead, with a key from the provider.",
    ),
    (
        "agent_ui",
        "GAIA desktop app › Good to know",
        "A model on your PC is private and costs nothing to run, but it is smaller than the largest cloud models: answers can take longer, and hard tasks may need a second try. The run-mode chip in the message box always says whether chat runs **Local** or in the **Cloud**, and Compare shows two models' answers side by side.\n\nThe smaller models GAIA picks for most PCs (Gemma 4 E4B and Qwen3.5) leave out a few heavier features: mail and calendar tools, image creation and data tables. They need the large local model or a cloud model.\n\nGAIA is only reachable by the desktop app and the browser you opened it in. See Security.",
    ),
    (
        "agent_ui",
        "GAIA desktop app › Other ways to use GAIA",
        "On your phone, use the Phone App. Prefer a terminal? The same agent runs in the terminal app. Building on GAIA? See the Agent UI SDK Reference and the MCP server.\n\n---\n\n**Hardware:** Tested on AMD Ryzen AI MAX+ 395 with Gemma-4-E4B-it-GGUF via Lemonade Server. Other configurations may work — report issues here.",
    ),
    (
        "agent_ui",
        "Getting started",
        "Three parts: install the app, let it set itself up, ask your first question. A few minutes of clicking, plus one model download.",
    ),
    (
        "agent_ui",
        "Getting started › Install › Download and run the installer",
        "Click **Install GAIA for Windows** on amd-gaia.ai and run the file. On **Choose Components**, tick **GAIA Agent UI (desktop app)**.\n\nOn Linux or macOS, or installing another way? See Other ways to install.",
    ),
    (
        "agent_ui",
        "Getting started › Install › Open GAIA",
        "Launch **GAIA** from the Start Menu or your desktop. The first launch opens setup.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup",
        "Setup has five screens and does most of the work itself. No model downloads until you say so.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup › Check this PC",
        "GAIA looks at your processor, graphics chip (GPU), AI chip (NPU), memory and disk. Wait for it to finish, then press **Continue**.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup › Your setup",
        "A model is the part of GAIA that answers you. Choose where it runs:\n\n- **On this PC**, marked **Recommended for this PC** and already picked. Private, and works offline.\n- **Use a cloud model**. No big download, but you need an API key (a password from the provider, who charges for use), and each message goes to the provider.\n\nNot sure? Keep the model on this PC; you can change it later. Then press **Download and start**. **Customize** lets you pick the models yourself.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup › Download",
        "GAIA downloads everything it listed, with the size, speed and time left for each part. You can leave it running; **Cancel** keeps what finished.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup › Test",
        "GAIA loads the model and asks it a real question, so you know it works before you rely on it.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup › Ready",
        "When setup says **GAIA is ready**, press **Start chatting**.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup",
        "Something went wrong? Open **Having trouble?** at the bottom of any setup screen, or see Setup in detail.",
    ),
    (
        "agent_ui",
        "Getting started › Your first chat › Ask a question",
        'Type a question and press `Enter`. Or pick one of the starters under the message box; nothing is sent until you press `Enter`.\n\n> *"Give me a banana bread recipe"*',
    ),
    (
        "agent_ui",
        "Getting started › Your first chat › Ask about one of your files",
        'Drag a PDF or a spreadsheet into the chat.\n\n> *"Summarize this PDF in 3 bullet points"*',
    ),
    (
        "agent_ui",
        "Getting started › Your first chat › Say yes or no when GAIA asks",
        'Before GAIA changes a file or runs a command, it asks. Try it:\n\n> *"Save that summary as notes.txt on my Desktop"*\n\nChoose **Allow once**, **Always allow** or **Deny**.',
    ),
    (
        "agent_ui",
        "Getting started › Your first chat",
        "That's it. You're set up.",
    ),
    (
        "agent_ui",
        "Getting started › Your first chat › What you can do",
        "Every feature, with something to try for each",
    ),
    (
        "agent_ui",
        "Getting started › Your first chat › Chatting with GAIA",
        "Get more out of every conversation",
    ),
    (
        "agent_ui",
        "Getting started › Find your way around",
        "- **Left:** the sidebar, with **Memory**, **Usage**, **Scheduled**, **Connectors**, **Documents**, **Skills**, the **User guide** (also `F1`) and your chats.\n- **Middle:** the chat. In the message box, **+** attaches files, the shield sets what GAIA may do (**Ask before acting**, **Auto**, **Workspace** or **Full access**), and the run-mode chip says whether chat runs **Local** or in the **Cloud** (switch).\n- **Right:** the session panel, with what the answer used and what the chat changed. It opens by itself the first time GAIA makes a file in a chat.\n- **Bottom left:** where answers run, notifications, phone access and **Settings**.\n- In the desktop app, the terminal button in the chat header opens a terminal.\n- Press `Ctrl+/` (`⌘/` on macOS) to see every keyboard shortcut.",
    ),
    (
        "agent_ui",
        "Getting started › Find your way around › The first chat screen, in detail",
        "The app opens straight to an empty chat: a greeting and a message box over a\nquiet field of dots laid out like the NPU's tile array. The dots say what GAIA\nis doing: they sweep while a model loads, fill from the bottom up while one\ndownloads, and stir under the pointer and with each keystroke. The message box\nstays put while you type; send, and it drops to the bottom of the window and the\ndots clear away so the chat starts on a clean page. With reduced motion turned on in your\nsystem settings, the dots hold still.\n\n- **\"Loading Qwen4-35B-A3B on your GPU… 12s\"** under the message box means\n  the model is loading and reading GAIA's instructions ahead of your first\n  message, so that message gets a quick answer. You can type and send\n  meanwhile; a message sent early waits for it to finish rather than starting\n  over.\n\nAround the message box:\n\n- **+** attaches files, or drag them in.\n- The shield picks the permission mode: **Ask**, **Auto**, **Workspace** or **Full access**.\n- The run-mode chip says where chat runs, **Local** or **Cloud**; hover it for the model. Click it to switch.\n- The sidebar on the left holds **Memory**, **Scheduled**, **Connectors**, **Documents**, **Skills** and your chats.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail",
        "The steps above are the short path. Open a section for everything on that screen.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Check this PC",
        "What setup checks, and what happens when a model server is already on the PC.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Check this PC › Check this PC and Your setup, in full",
        "**First run:** no separate setup command is needed. The window opens and\nGAIA checks the PC by itself: processor, GPU, NPU, memory, disk, its model\nserver and the backends this PC supports. **Check this PC** shows what it\nfound, with links to the models folder and GAIA's data and logs, and opens\neach check and the full details on request. If a model server (Lemonade)\nalready runs on the PC, it asks which one GAIA should use: **Install\nGAIA's own**, recommended because it is the version GAIA is tested with\nand keeps its own copy of each model, or **Use the one I have**, which\nkeeps one copy of each model. **Your setup** then offers two cards of equal\nweight: a model on this PC, recommended and picked, with its\ndownload size and the reasons (where gaiacpp is on the PC or can be\ndownloaded, it also names the agent, and **Change** opens Customize at the\nagent choice), and **Use a cloud model**, which downloads no chat model, needs an API key and sends each message to the provider.\n**Download and start** takes the local setup; with the cloud card picked,\n**Continue** opens the provider's key. Each step's main action is at the\nbottom right, and the language can be changed from the first screen.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Customize",
        "Pick the device (graphics chip or NPU), the agent (**Fast and light**, the default, or **Full-featured**), and each model yourself.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Customize › Every choice on Customize",
        "**Customize**, at the bottom left of Your setup, opens the model choices; the steps beside the screen stay\nthe same. **Run on** comes first: **Graphics (GPU)**, which uses llama.cpp\non Vulkan, or **Ryzen AI NPU**, which uses FastFlowLM, on a PC whose NPU has\nthe memory for GAIA's NPU model or already has an NPU model. These are the\ntwo GAIA has tested. **Experimental backends**, under it, also offers models\non Lemonade backends GAIA hasn't tested, tagged **Untested backend**; GAIA asks\nbefore it turns on. Picking a device picks that device's chat model, and the\nchat list shows only that device's models. Setup keeps llama.cpp on Vulkan\nwhen it starts. On an integrated GPU, **Change how memory is split** opens GPU\nmemory from there or from Check this PC. It is optional: unless you pick a\nnew size, GAIA changes nothing. **Agent** picks the program that runs GAIA,\neach shown with its download size: **Fast and light** (`gaiacpp`, recommended and\nthe default) starts in a fraction of a second and typically uses under 30 MB of\nmemory, but has fewer tools so far; **Full-featured** (`gaiapy`) has every tool\nand feature, but uses more memory and starts more slowly. On a PC with no\ngaiacpp build (an Intel Mac, Windows or Linux on ARM), Full-featured is the default.\n**Compare the two** under the choice lists what changes on Fast and light: its\nfile changes can't be undone from the\nchat, document search matches words and not meaning, it can't\ntranscribe audio or turn a document into speech, and the context meter shows",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Customize › Every choice on Customize",
        "how full the conversation is only on a Lemonade Server that counts each request. Your pick is saved when you press **Continue**, before\nsetup's test chat, so that chat talks to the agent you chose. If gaiacpp isn't\non the PC, the **Download** step gets it first, with its own progress bar,\nwhile the models wait; then it becomes the agent and the models download, and\nthe download total on the page counts it. Setup installs gaiapy when it isn't\non the PC, whichever agent you pick, so on a fresh PC the total counts gaiapy\ntoo. An agent already on the PC adds nothing to the total, and neither does a model whose file is already in the\nmodel folder: its row says **On this PC, checked during setup**. If\nthat download fails, or GAIA can't switch to it, setup stops there and offers\nto try again or carry on with gaiapy. Where this release offers no gaiacpp, its row says\n**Not installed** and the reason is shown under it. A gaiacpp left by another\nGAIA release is tagged **Out of date**, with an **Update** button that\ndownloads this release's copy. You can switch later in Settings › Agent & model. The models are grouped by job, and picking\na chat model updates the jobs that depend on it:",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Customize › Every choice on Customize",
        "| Job | What you choose |\n|---|---|\n| Chat | One model, from the ones that fit this PC. **Recommended** is what GAIA evaluated as the default for this PC, and **Verified** passed GAIA's evaluations. **Untested** models run at your own risk and wait behind **Show untested models**, which opens on its own when your chat model is one. A model too big for this PC isn't listed, unless it is already your chat model |\n| Reading images | Nothing, when the chat model reads images itself. Otherwise Gemma 4 E4B is preselected, and you can pick another or skip it. On the NPU, Gemma 4 E4B NPU reads images itself and nothing else downloads. An NPU model that doesn't read images turns it off: setup says so and downloads nothing for it, and a chat with an image says the image won't be read |\n| Documents and memory | The embedding model |\n| Optional extras | Speech to text, text to speech and creating images, off by default. Creating images isn't available with Gemma 4 E4B |\n\n**What you'll get** shows the result of those choices. A chat model you\nalready chose that is too big for this PC's memory, or a selection too big for\nthe disk, gets a warning with the numbers, and you can still go ahead.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Download",
        "Everything that comes to this PC, with its size and where it comes from. **Cancel** keeps what finished, and **Retry** or **Resume** continues.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Download › Progress, dropped connections and optional extras",
        "**Download** lists everything that comes to this PC, with its size and\nwhere it comes from: the model server, the model runtime, Python packages,\nthe GAIA agent and each model. Models show per-model and overall progress\nwith speed and time left. Before the models start, the line under the list\nnames the part being set up and how far its download is. **Cancel** sits in\nthe bottom bar while setup works, including while GAIA's model server\nstarts on Check this PC. Cancel keeps what finished, and **Retry** or\n**Resume** continues from there. A dropped connection is waited out for up\nto two minutes before a download fails; to fail straight away instead,\nuntick **Keep trying if the connection drops** on Customize. While setup\nruns, a failed model's **Retry** appears once the other downloads finish. Optional\nextras can be added here too: they download once the rest is ready, so\nsetup doesn't wait for them, and the Ready screen names any still coming.\nExtras you add are remembered if you quit setup. If you stop with only\nextras left, **Finish without the extras** checks the rest and finishes.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Test",
        "Setup runs each part for real and says it's ready only when the required tests pass. A failed test offers **Test again** and **Choose another model**.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Test › What is tested, and what a failure offers",
        "**Test** runs what you downloaded, because a download doesn't prove it\nworks: the server answers, the chat model loads and answers, the vision\nmodel names the colour of a test image, the embedding model makes an\nembedding, each extra does its job, and GAIA answers one real message,\non the cloud model when you chose one.\nSetup says it's ready only when the required tests pass. A failed test\nshows the error with **Test again**, **Choose another model** and, for a\nbroken model, an option to download it again. **Choose another model**\ngoes back to **Your setup**, where you can switch to a cloud model or\n**Customize** the local ones. A model that failed for\nany other reason, such as too little free memory or an empty answer,\nkeeps its file: its **Retry** tests it again without downloading it. A\ntest that doesn't finish in time stops with an error instead of hanging. Running `gaia init`\nyourself beforehand also works.\n\nThe real message is answered by the agent you chose. If you chose **Fast and\nlight** and that message fails after the model passed its own test, the failure\nnames Fast and light instead of the model, shows what the agent said went wrong,\nand offers **Finish setup on Full-featured** beside **Test again**. That button saves\ngaiapy as your agent and runs the tests again on it; setup is ready only when\nthey pass. You can switch back in Settings › Agent & model.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Test › What is tested, and what a failure offers",
        "If the message fails because Fast and light's file is missing or fails its\ncheck, setup says so and offers the same two buttons as the new-chat screen:\n**Download gaiacpp again**, which runs the tests again once it's in, and **Use\nFull-featured**, which saves gaiapy and runs them again on it.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › If setup has trouble",
        "Open **Having trouble?** at the bottom of any step for its log and **Save a troubleshooting report**.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › If setup has trouble › Logs, the troubleshooting report and a failed first run",
        "Each step keeps a log. The logs and **Save a troubleshooting report** sit\nunder **Having trouble?** at the bottom of every step, which opens by\nitself when a step fails. A redrawn progress bar shows only its last line.\n**Save a troubleshooting report** saves setup's logs, GAIA's logs and\nthis PC's details in one file. API keys and other secrets are removed from\nthe logs, but a log can quote your chats, so look it over before you share\nit. A copy stays in `~/.gaia`.\n\nIf that first-launch setup fails (for example, too little free memory to\nload the model), the new-chat screen shows GAIA's error and a **Choose a\nmodel** button, so you can switch to a cloud model or a smaller one before\nyour first message. Setup runs again on the next launch.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Change your choices later",
        "**Settings → Setup** lists everything setup chose, and **Run setup again** goes through it once more. Your models, keys and chats stay.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Change your choices later › Downloading a missing model, and changing models later",
        "Later, if a job needs a model that isn't on this PC, GAIA says which one,\nhow big it is and where it comes from, and offers **Download and\ncontinue**. Your message waits until it's ready.\n\n**Settings → Setup** lists everything setup chose, each with a link to where\nyou change it, and **Run setup again** goes through it once more. Your\nmodels, keys and chats stay.\n\nEvery choice can be changed later in **Settings → Agent & model**: the default chat\nmodel and the models on this PC under **Manage downloads and disk space**\n(tick a skipped model and **Apply** to download it; **Remove** deletes one\nonly after you confirm), **GPU memory** on integrated-GPU PCs, and the\ndownloads in progress, which also show in the sidebar while they run.",
    ),
    (
        "agent_ui",
        "Getting started › Other ways to install",
        "Install GAIA is the full install guide, including silent installs, updating and uninstalling. The paths below all give you the same app.",
    ),
    (
        "agent_ui",
        "Getting started › Other ways to install › Desktop installer (easiest)",
        'Prebuilt desktop installers are published on the\nGitHub Releases page alongside\neach tagged release. They bundle the Electron shell and Lemonade Server\nand download no models; on first launch the app asks which models to\ndownload. This is\nthe simplest path for non-developer end users.\n\n**Artifact naming** (`electron-builder.yml`):\n`gaia-agent-ui-<version>-<arch>-setup.<ext>` — e.g. `gaia-agent-ui-X.Y.Z-x64-setup.exe`\nand `gaia-agent-ui-X.Y.Z-amd64.deb`.\n\n**Windows (.exe):**\n1. Download **Install GAIA for Windows** from amd-gaia.ai (`gaia-<version>-win-x64-setup.exe`) and run it.\n2. Tick **GAIA Agent UI (desktop app)** on Choose Components (and the terminal too, if you want it), then launch "GAIA" from the desktop or Start Menu (binary: `gaia-ui.exe`).\n3. Update by running the newer installer; it keeps your choices.\n4. Uninstall via Windows Settings → Apps → Installed apps → GAIA.\n\nSee Install GAIA for silent installs. The desktop app\'s own installer, `gaia-agent-ui-<version>-x64-setup.exe`, is still on Releases for scripted installs of the app alone.\n\n**Ubuntu (.deb):**\n```bash\nsudo apt install ./gaia-agent-ui-<version>-amd64.deb\ngaia-ui\n# Update: apt install the newer .deb the same way.\n# Uninstall (apt package name is `gaia-desktop`):\nsudo apt remove gaia-desktop\n```\n\nSee the Packaging & Distribution page for more detail on\nthe installers, supported platforms, and signing.',
    ),
    (
        "agent_ui",
        "Getting started › Other ways to install › npm",
        "The npm package handles everything — on first run it auto-installs Python, the GAIA backend, Lemonade Server, and a minimal model.\n\n**Requires:** Node.js 20+ (`winget install OpenJS.NodeJS.LTS` on Windows, `brew install node@22` on macOS)\n\n```bash\nnpm install -g @amd-gaia/agent-ui\ngaia-ui\n```\n\nThe Agent UI opens automatically at http://127.0.0.1:4200.\n\n| Flag | Description |\n|------|-------------|\n| `gaia-ui --port 8080` | Custom port |\n| `gaia-ui --no-open` | Don't auto-open the browser |\n| `gaia-ui --serve` | Serve frontend only (Node.js static server) |\n| `gaia-ui --version` | Show version |\n\n**Update:**\n\n```bash\nnpm install -g @amd-gaia/agent-ui@latest\n```",
    ),
    (
        "agent_ui",
        "Getting started › Other ways to install › Python CLI",
        "If you already have GAIA installed via pip/uv:\n\n```bash\ngaia --ui\n```\n\nOr equivalently: `gaia chat --ui`\n\nThe Agent UI starts on port 4200 and prints a link to open in your\nbrowser, `http://127.0.0.1:4200/?launch=...`. The link signs that browser\nin and works once, within 10 minutes; after that the browser stays signed\nin, so `http://127.0.0.1:4200` alone is enough. A browser that isn't\nsigned in shows the page but can't load your chats: restart the Agent UI\nand open the new link.\n\n| Flag | Description |\n|------|-------------|\n| `gaia --ui --ui-port 8080` | Custom port |\n| `gaia --ui --base-url http://192.168.1.100:13305/api/v1` | Connect to Lemonade on another machine |\n\n**Source/dev installs:** The frontend is built during `gaia init`. If you see a JSON response instead of the UI, run `gaia init` or manually build (from the repo root):\n\n```bash\ncd src/gaia/apps/webui && npm install && npm run build\n```\n\nThe `gaia` from the apps and the one-line installer already includes the Agent UI. If you installed GAIA with `pip` yourself and see a missing dependencies error, run the install command it prints — it targets the Python that GAIA runs in. In an activated environment of your own that is:\n\n```bash\nuv pip install \"amd-gaia[ui]\"\n```",
    ),
    (
        "agent_ui",
        "What you can do",
        "Everything GAIA's desktop app does, in plain terms. Each entry says why you'd want it and gives you something to try.",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Ask anything",
        'Type a question in plain language. GAIA plans the steps, uses the tools it needs, and answers.\n\n**Try:** *"Packing list for a beach weekend."* · The message box',
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Start from a suggestion",
        "A new chat offers three starters, this PC's tasks first: ask about your documents, summarize something, work on code in your folder, or pick up where you left off.\n\n**Good for:** the first minute, when you're not sure what to ask. · Getting started",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Research a topic",
        "Turn on **Research** in the message box, or start a message with `/research`. GAIA searches the web, reads the sources and writes a report that cites each page it read.\n\n**Try:** `/research` *the best time of year to visit Iceland* · The message box",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Watch it work",
        "Every step shows as it happens: what GAIA is reading, which tool it's running, what it's thinking. Its eyes show what it's doing and react when the answer is in. You can stop it at any point.\n\n**Good for:** trusting an answer, and catching a wrong turn early. · While GAIA works",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Keep typing while it works",
        "Thought of something else? Send it. Messages queue up and go out in order, or join the reply already running.\n\n**Good for:** long tasks, where waiting for each answer breaks your flow. · Type while GAIA works",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Edit, retry and compare models",
        "Fix a message you already sent, ask again, or have a second model answer the same question side by side and keep the better one.\n\n**Good for:** finding out which model suits a task before you rely on it. · Compare models",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Cards you can use",
        'A recipe that rescales when you change the servings. A workout with rest timers. A loan calculator that updates as you type. The app does the math, so the numbers are exact.\n\n**Try:** *"Split a $140 dinner four ways with a 20% tip."* · Cards',
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Read this guide in the app",
        "This guide ships with the app and opens offline: **User guide** in the sidebar, or `F1`.\n\n**Try:** press `F1` and open **Getting started**. · This guide, inside the app",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Skills",
        "Ready-made instructions for tasks such as reports, PDFs and code. GAIA picks one up when a request needs it, or type `/` and a skill's name to use it yourself.\n\n**Good for:** getting a task done the same way every time. · Skills",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Pictures, music and read aloud",
        "Create an image, a piece of music or a sound effect and it shows right in the answer. Point GAIA at a recording for a transcript. A voice on your PC reads any reply aloud (Windows and Linux).\n\n**Good for:** quick visuals, notes from a recorded meeting, listening while you cook. Creating pictures and music needs the **Full** features setting and the large model or a cloud model. · Images and audio",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Ask about your documents",
        'Drop in a contract, a report or a spreadsheet and ask what\'s in it. Answers name the document they came from, and for a PDF link to the page, so you can check them.\n\n**Try:** *"Summarize this PDF in 3 bullet points."* · Ask about a document',
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Find anything on your PC",
        'No more digging through folders. Describe the file and GAIA finds it.\n\n**Try:** *"Show me the largest files on my Desktop."* · Find anything',
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Watch a document being written",
        "When GAIA writes a document, it opens in a pane beside the chat and fills in as it's written. You can edit it right there.\n\n**Good for:** drafts you want to shape as they appear. · The document pane",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Let it edit, then review",
        "GAIA can write and change files in the folders you allow. Every change shows as a before-and-after, and you can commit it or open a pull request from the chat.\n\n**Good for:** tidying folders, drafting documents, fixing code. · The session panel",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Undo",
        "**Undo this turn** puts back the files GAIA edited, even after a restart. It tells you when a command changed something it couldn't track.\n\n**Good for:** letting GAIA try things without worrying. · Undo a turn",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Find old chats",
        'Search every chat by its title or by anything said in it. The search runs on your PC.\n\n**Good for:** "what was that command GAIA gave me last month?" · Your chats',
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › Local or Cloud",
        "One switch in the message box: **Local** keeps everything on this PC, **Cloud** sends chat to a provider you've connected. Each remembers its own model.\n\n**Good for:** private work locally, heavier work in the cloud. · Choose where GAIA runs",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › Choose your model",
        "Pick the model on this PC's graphics chip (GPU) or the AI chip in a Ryzen AI PC (NPU), or one of a cloud provider's models.\n\n**Good for:** matching the model to the task and the PC. · Choose a model",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › It asks first",
        "Before GAIA changes a file or runs a command, it shows you what it wants to do. Allow it once, always, or not at all. Want fewer questions? **Auto** lets routine work run and asks only before risky steps, and **Workspace** lets edits and commands run freely inside the chat's folders.\n\n**Good for:** letting GAIA work in your folders while you keep the final say. · Permissions",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › See what cloud chats cost",
        "The message box shows what a chat has cost and today's total. Set a monthly limit and GAIA stops sending chats to the cloud once you reach it.\n\n**Good for:** no surprise bills. · Cloud cost and limits",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › Watch your hardware",
        "A strip shows CPU, memory, GPU, NPU, network, power and temperature live, with the model's writing speed. Turn it on in **Settings → General**.\n\n**Good for:** seeing your GPU or NPU actually doing the work. · Watch your PC's resources",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › See your usage over time",
        "Answers, speed and cloud spend over 7, 30 or 90 days, and what running locally saved you at cloud prices.\n\n**Good for:** knowing what local AI is worth to you. · See your usage over time",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › Choose how much of GAIA runs",
        "**Settings → Features** offers **Light**, **Balanced** and **Full**, or lets GAIA choose for this PC. Long chats are summarized rather than cut off, so they keep going. Lighter uses less memory and starts faster, with fewer abilities.\n\n**Good for:** PCs with less memory. · Settings",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › Private chats and Local only",
        "Make one chat private so it isn't saved to memory, or turn on **Local only** so no chat can ever leave this PC.\n\n**Good for:** confidential files you can't send anywhere. · Privacy",
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › Connectors",
        "Give GAIA your mail, calendar, files, GitHub or web search. It still asks before it acts for you. Mail and calendar need the large local model or a cloud model.\n\n**Good for:** asking about your inbox without opening it. · Connectors",
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › Memory",
        "GAIA remembers your preferences and what you've told it, across chats. You can search, edit and forget any of it.\n\n**Good for:** not repeating yourself. · Memory",
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › Scheduled tasks",
        'Describe a schedule in plain words and GAIA runs your prompt on it. Edit a task in place and look back at its past runs.\n\n**Try:** *"every weekday morning at 7:30"* · Scheduled tasks',
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › Discord and automations",
        "Message GAIA from Discord on your phone and it answers from your PC. Ask for a reminder or an alert and it arrives as a DM.\n\n**Good for:** asking your PC a question from the couch or the train. · Discord",
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › On your phone",
        "The GAIA phone app pairs with your PC on your home network: chat, approve what GAIA asks, and check on tasks. Or scan a QR code to open your PC's GAIA in the phone's browser.\n\n**Good for:** checking on a long task from another room. · Phone App · Mobile access",
    ),
    (
        "agent_ui",
        "What you can do › The app itself › Guided setup",
        "The first launch checks your PC, recommends a model that fits, shows the download size before any model downloads, and tests that it all works.\n\nFirst-time setup",
    ),
    (
        "agent_ui",
        "What you can do › The app itself › A browser beside the chat",
        "Browse in a pane next to the chat, send part of a page to GAIA, and watch GAIA read and act on pages there.\n\n**Good for:** asking about the page you're looking at. · Browser pane",
    ),
    (
        "agent_ui",
        "What you can do › The app itself › A terminal beside the chat",
        "When GAIA shows you a command to run yourself, **Run in terminal** types it into a real terminal in the app. Nothing runs until you press Enter, and **Send result to GAIA** hands the output back.\n\n**Good for:** sign-ins and steps you'd rather run by hand. · Terminal",
    ),
    (
        "agent_ui",
        "What you can do › The app itself › Always there",
        "GAIA sits in the system tray and keeps working when you close the window. Its icon shows whether it is answering, waiting for you, or idle.\n\nThe tray icon",
    ),
    (
        "agent_ui",
        "What you can do › The app itself › Updates on your terms",
        "Updates download in the background and wait for you to say when to install. Pin a version you like, or go back to the last one.\n\nUpdates",
    ),
    (
        "agent_ui",
        "What you can do › The app itself › Make it yours",
        "Light or dark, eight color palettes or your own, and the app in English, Arabic, German, Latin American Spanish or Brazilian Portuguese. **Search settings** finds any option by name. `Ctrl+/` (`⌘/` on macOS) lists every keyboard shortcut.\n\nSettings",
    ),
    (
        "agent_ui",
        "What you can do › The app itself › Make it yours › Ready to try it?",
        "Getting started takes a few minutes, plus the model download",
    ),
    (
        "agent_ui",
        "Chatting with GAIA",
        "Type a question and send it. GAIA works through it while you watch, and you can keep typing, edit, retry or compare models afterwards.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The message box",
        "Type your message and press `Enter` to send; `Shift+Enter` starts a new line. Use **+** to attach files (or drag them in). Type `/` to run one of your skills, or turn on **Research** for a cited report.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The message box › What each control in the message box does",
        "- **Message box:** **+** attaches files (or drag them in), the shield picks the\n  permission mode, the run-mode chip picks where chat runs (Local or Cloud), and\n  Send turns into Stop while GAIA is working. In a chat, the folder chip beside it names the\n  folder GAIA works in; click it to see and manage the chat's folders in the\n  session panel.\n- **Fast and light:** shown beside the run-mode chip while the Fast and\n  light agent (`gaiacpp`) answers, so you know which agent you're talking to.\n  Click it to open **Settings › Agent & model**. Full-featured shows no chip.\n- **Research:** the telescope chip next to the message box. While it is on,\n  each message in that chat is researched: GAIA searches the web, reads the\n  sources and writes a report that cites each page it read. Turned on before a\n  new chat's first message, it stays on in the chat that starts; other chats\n  are not affected. Typing `/research <topic>` does the same for one message. See Deep research.\n\n`Enter` sends and `Shift+Enter` starts a new line. The rest are under Shortcuts.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The message box › Run a skill with /name",
        "Type `/` at the start of the box or after a space, anywhere in your message,\nto list your installed skills. `↑`/`↓` move, `Tab` or `Enter` fills in the\nname, and `Esc` hides the list. Send it, and GAIA follows that skill for the\nmessage: `/pdf turn notes.md into a report`, or `turn notes.md into a report\nwith /pdf`. The skill that will run is shown in color, in the box and in the\nsent message; hover it to read what the skill does. See Skills.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works",
        "The reply builds up as a timeline: short notes, one line per step with its own timer, and live reasoning under **Thinking**. GAIA's eyes, two small pixel eyes, sit in the icon spot of whatever is running. When the answer is in, the steps fold into one line you can open.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works › The timeline, step by step",
        '- **While GAIA works** the reply builds up as a timeline. Short notes GAIA\n  writes before a tool call ("I\'ll check the forecast first") appear in full,\n  each step shows as one line with its own timer, and live reasoning scrolls\n  by under **Thinking**. A line at the end says what the model is doing between\n  steps. Picking up a skill gets its own highlighted line.\n- **Once the answer is in**, the steps between two notes fold into one line\n  ("Read web page, read file") you can open for the detail, and reasoning\n  folds to "Thought for 8s".',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works › GAIA's eyes and how they react",
        "- **GAIA's eyes** sit in the icon spot of whatever is running: two small pixel\n  eyes that look around while GAIA thinks, scan while it reads, strain while a\n  tool runs, and look up at you when it needs an answer. When a step finishes,\n  its icon takes their place, all in the same blue, and a finished thought's\n  eyes turn into a small pixel brain. The spot never changes size, so the text\n  beside it never moves. They first react for a couple of\n  seconds to your message, as GAIA would: a small bow at a thank-you, sadness\n  when you share bad news, a glare if you insult her, a determined look when\n  you say you are confused, a wave at hello and goodbye. That first reaction\n  comes from matching words in your message on this PC, in English only;\n  nothing is sent anywhere. Once the reply is finished, the eyes react to it\n  the same way, from its words on this PC: concerned at an apology or an\n  error, happy at a greeting or thanks, curious when GAIA asks you something\n  back. They play it in the last step's icon spot before\n  it settles, or on a line of their own when the reply has no steps. Code in\n  the reply is ignored, and the model is never asked for a mood.\n- **The icon GAIA's eyes settle on** stays with the answer, even after you\n  reopen the chat. It is the brain unless something stands out: a tear after\n  an apology, a cloud after an error, a sun after a greeting or thanks, and a\n  question mark when GAIA ends by asking you something, so you know it is\n  your turn. Hover it, or listen with a\n  screen reader, for what it means (\"GAIA is sad\"). It sits on the",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works › GAIA's eyes and how they react",
        "  thought that led to the answer, or on the folded line of steps; a reply\n  with no steps gets it on a short line of its own, and only when it is not\n  the brain. Each state plays a\n  little differently every time. In Arabic the eyes are mirrored, so they read\n  and glance from right to left. With reduced motion turned on in your system\n  settings the eyes hold still.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The line under an answer",
        'Under each answer, a line says how long it took and where it ran, for example "Answered in 40 s on your GPU". Hover or click it for the details.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The line under an answer › What the line shows and what you can click",
        '- **The line under an answer** says how long it took and where it ran\n  ("Answered in 40 s on your GPU", or "via Fireworks AI" for a cloud model).\n  Time a permission prompt spent waiting for you is left out of that figure and\n  listed on its own ("Waited 1 min 20 s for you").\n  Hover or click it for the rest: when the first word came, how many steps GAIA\n  took, and the exact numbers, including the tokens the whole turn read and\n  wrote across every model call. "Steps" is the agent\'s own count, the same\n  figure the TUI and evals report.\n  Files the answer names by full path,\n  such as a saved deliverable, open in your file explorer when clicked. So does\n  a file the answer names only by file name, in code formatting, when it is one\n  of the files that turn wrote; two written files with the same name stay plain.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Type while GAIA works",
        "You can keep typing while a reply runs. Press Enter and your message waits in a queue above the message box, then goes out when the reply ends. Press **Add to this reply** on a queued message to add a detail to the work already running.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Type while GAIA works › How the queue behaves",
        "You can keep typing while a reply runs. Press Enter and the message waits in a\nqueue above the message box, then goes out as its own turn as soon as the reply\nends, in the order you typed. To add a detail to the work already running, press\n**Add to this reply** on a queued message: GAIA reads it at its next step\nwithout starting over, though it may not answer it separately. If the reply\nends before reading it, it goes back in the queue. If the reply can't take it,\nthe message says so and waits to go out when the reply ends. Press **Stop** and\nanything still queued goes back into that chat's message box, even if you switch\nchats before the reply finishes.\n\nEach chat keeps its own queue. Switch to another chat and the queued messages\nstill go out when their chat's reply ends, and the chat list shows how many are\nwaiting. They survive a reload of the app too. A message that can't be sent\nstays in the queue marked **Not sent**, with the reason and **Send again**, and\nthe messages after it wait so the order holds. Deleting a chat deletes its\nqueued messages when the delete commits; they stay queued through the\n10 second Undo window.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Type while GAIA works › Stopped answers: Continue and Try again",
        "A stopped answer keeps what it wrote so far. **Continue** asks GAIA to carry on\nfrom there, and **Try again** asks the question afresh.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Edit a message or try again",
        "Hover a sent message and choose **Edit message**, change it and press Enter: GAIA answers the edited message. **Try again** on the latest answer asks the same question again.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Edit a message or try again › Edit shortcuts and what gets replaced",
        "To fix a sent message, hover it and choose **Edit message**, or press the up\narrow in an empty message box to open your last one. Change the text and press\nEnter: GAIA answers the edited message, and the turns after it are replaced.\nEscape leaves the message as it was. **Try again** on the latest answer asks\nthe same question again with the same model.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Compare models on your question",
        "To see how another model answers, use **Retry with…** on the latest answer and pick a model. Both answers appear side by side; **Keep this answer** on either one and the chat continues from it.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Compare models on your question › Which models, what is compared, and how loading works",
        "To see how another model answers, use **Retry with…** on the latest answer and\npick a model downloaded on this PC. On a chat answered by a cloud service, the\nmenu lists that service's other models first, then the models on this PC; a\ncloud model answers without loading anything here, and nothing goes to another\nservice. Both answers appear side by side with the time each took and, for a\nmodel on this PC, its speed. **Keep this answer** on either one, and the chat\ncontinues from it. The other model answers from what the first reply already\ngathered and doesn't run tools again. It loads after the first answer, since\nthe model server holds one model at a time, so the reported time includes\nloading it. Your next message loads the chat's own model again.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Cards for recipes, workouts, plans and calculators",
        'Ask for a recipe, a workout, a packing list, a trip plan or a tip split, and the answer arrives as a card you can use instead of a wall of text. A new chat offers starters under the message box; picking one fills in the message box, and nothing is sent until you do.\n\n> *"Give me a banana bread recipe"*\n>\n> *"Split a $140 dinner four ways with a 20% tip"*',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Cards for recipes, workouts, plans and calculators › The cards and what you can do with each",
        "Ask for a recipe, a workout, how to fix something, a packing list, a trip plan,\na tip split or a loan payment, and the answer arrives as a card you can use\nrather than a wall of text. A new chat offers up to three starters under the\nmessage box: up to two tasks for what this PC is set up for, such as asking about\nyour indexed documents or working on code in your folder, and an example that\nends in a card. Picking one fills in the message box for you to edit and send;\nnothing is sent until you do. The first card you get carries a short tip on what\nit can do.\n\n| Card | What you can do with it |\n|------|------------------------|\n| **Recipe** | Change the servings and every amount rescales; switch between US and metric units; tap a time in a step to start a timer |\n| **Workout** | Tick off equipment; count sets and run hold and rest timers |\n| **How-to** | Tick off materials and tools; timers on any step with a time in it |\n| **Checklist** | Tick items off; your ticks stay when you come back to the chat |\n| **Trip plan** | A day-by-day timeline with a packing list to tick off |\n| **Tip or loan calculator** | Change any number and the tip, per-person share or monthly payment updates at once |",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Cards for recipes, workouts, plans and calculators › Full-screen steps, copying and exact math",
        "**Start cooking**, **Start workout** and **Start** open the steps full screen,\none at a time, with a large timer for the step. Use the arrows or the ← and →\nkeys to move, and **Esc** or the **X** to leave. A running timer keeps going\nwhen you leave. Every card can be copied as plain text, and recipes and guides\ncan be printed.\n\nThe model fills in the card and the app does the math, so amounts and payments\nare exact even on a small local model.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Images and audio",
        "Images GAIA generates show in the answer, and music, sound effects and speech it makes show a player. Click an image to see it full size.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Images and audio › Images, players, saved copies and transcription",
        'An image the agent generates shows in the answer; click it to see it full size.\nImages you attach show as small tiles in the message; click one to see it full\nsize and use the arrows to step through the others in that message.\nMusic and sound effects it generates show a player with the file name and\nlength (see Local Music and Sound Effects). So does\nspeech the agent records: text it reads aloud, and a document it\ndictates into an MP3. When you ask for a copy in a folder\nof your own, the card also shows **Saved to** and, for a dictation rewritten for\nlistening, **Script saved to**. All of these still show when you reopen the chat. Only files GAIA saved in its own\ngeneration folders are shown this way. While a track is made, the step reads "Composing 30 s of\nmusic" or "Generating a 3 s sound effect". Ask GAIA to save it into a folder of\nyours and it puts a copy there too, never replacing a file that already exists;\neach track is listed under **Outputs** in the session panel. Speaking to GAIA through a microphone\nis not part of this; voice input is tracked in\n#702.\n\nRecordings and video links can be transcribed in a chat too; see Transcription & Recording Analysis.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Read aloud",
        "Press the speaker button on a reply to hear it in a voice that runs on this PC; press it again to stop. Pick the voice and speed in **Settings → Read aloud**. The speaker button isn't shown on macOS.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Read aloud › Platforms, voices and the first-use download",
        "Read aloud works on Windows and Linux. On macOS the speaker button isn't shown\nand Settings → Read aloud says why: GAIA hasn't verified the voice there yet\n(#8831).\n\nThe speaker button on a reply reads it in a voice that runs on\nthis PC through Lemonade; press it again to stop. Code blocks and links are\nskipped, so you hear the words. **Settings → Read aloud** picks the voice\n(American or British English, female or male, with **Preview**), the speed\n(0.5× to 2×), and whether every reply is read when it finishes. The voices\nspeak English, so a reply in another language is read with an English accent.\nThe first reading after a restart takes longer while Lemonade loads the voice.\nOn a PC without the voice model, the first press downloads it once (~350 MB)\nand says so under the reply; reading starts when it finishes. (The agent's own\n`text_to_speech` and `dictate_document` tools never download it in the middle of\na chat; using Read aloud once is what makes them work.)\nThe terminal app uses the same voice and speed, and so does GAIA\nwhen you ask it to save speech to a file or to\ndictate a document into an MP3.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Private chat",
        "Click the eye button in a chat's header to make that chat private: it isn't saved to memory and can't change what is already there. Click it again to turn private off.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Private chat › What the eye shows, and keeping the first message private",
        "- **Private chat:** the eye button in a chat's header. An open eye means the\n  chat is remembered as usual, and a click makes it private. While the chat is\n  private the button is filled and shows a crossed-out eye, the same eye that\n  marks the chat in the sidebar, and a click turns private off. A private chat\n  isn't saved to memory and can't change or erase what is already there. To\n  keep a new chat's first message out too, open the **Remember across chats: on** chip next to\n  the message box and choose **Private chat** before you send it.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Several chats at once",
        "The model runs one chat at a time. A second chat sent while another is working waits its turn and says so; **Stop** takes it out of the line. Chats on a cloud model don't wait.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Several chats at once › How waiting chats are ordered",
        '**One chat at a time on the model.** A second chat sent while another is\nworking waits its turn and says so ("Waiting for the GPU — 1st in line", also\non its row in the sidebar), then runs when the first finishes. **Stop** takes a\nwaiting chat out of the line. A chat waiting on you (a permission prompt or a\nquestion) steps out of the line until you answer, then goes ahead of chats that\narrived meanwhile. Chats on a cloud model don\'t wait for the line at all.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats",
        "In a long chat, older turns can leave the model's view while they stay saved; ask GAIA to recall anything from before. Once the context window is more than half full, a meter beside the run-mode chip shows how full it is.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › What GAIA keeps in view",
        "GAIA keeps file reads and tool results for later questions and drops the oldest complete turns only when its history budget fills. The chat shows a quiet line when that happens, and the turns stay saved.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › What GAIA keeps in view › What stays in view and what is shortened",
        "In-process chat agents retain file reads, tool calls and tool results for later\nquestions, including after the server restarts. Complete older turns leave the\nmodel's context only when its estimated history budget fills; the transcript and\nstored evidence remain on your machine. A single turn too big for that budget\nstays in view shortened: long tool results become a one-line note naming the\ntool, and its longest messages are cut with a note saying how much. When more older turns leave the model's\nview — a long chat, or a switch to a smaller model — the chat shows one quiet\nline before the reply — \"Older messages are now out of the model's view (N\nturns)\" — and the TUI shows the same line in its transcript. Ask GAIA to recall\nanything from before it. The model is told too: a short note where its view now\nstarts says earlier turns exist and are no longer shown, so it says it can no\nlonger see something from them instead of saying you never mentioned it. A GAIA agent relayed from the Agent UI gets the text of\nearlier turns under the same budget. A single message too long for that budget\nreaches the model cut short, with a note saying how many characters were cut,\nand the chat says so the same way. Earlier conversations saved before this\nfeature retain text only.\nIf the current prompt leaves no history budget, GAIA warns and sends no older\nturns; saved evidence remains intact. Switching to a model without native tool\ncalling replays recorded calls and results as text.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › Long chats are summarized",
        "When a chat gets long, GAIA folds its oldest turns into a short summary instead of dropping them, so the conversation can keep going. The full messages stay saved. Turn it off under **Settings › Memory** (**Summarize long chats**).",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › Long chats are summarized › How the summary works, and when it is skipped",
        "Once a chat nears the model's history budget, GAIA folds its oldest turns into one\nsummary instead of dropping them: your questions quoted in your own words, then a\nshort account of what was found, decided and changed. The chat says \"Summarized N\nearlier turns so this conversation can keep going; the full messages are still\nsaved.\" The summary stays the same until the next fold, many turns later, so the\nturns in between stay fast. If a summary can't be written, the summary the chat\nalready has stays in view; only the turns after it that still don't fit drop out\nof view, and the chat says why.\n\nThis is on by default. Turn it off under Settings › Memory (**Summarize long\nchats**). It runs in every mode, Light included, except when the history budget is\nunder 4K tokens (a context window under about 8K), where the oldest turns drop as\nbefore.\nA smaller context window, including one you set, makes it fold sooner.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › Change the context size from the chat",
        "**Context size**, at the top of the session panel's **Context & performance** section, changes how much of the chat the model reads at once. If the history won't fit a smaller size, GAIA offers to summarize older turns first.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › Change the context size from the chat › The sizes, and what happens when the history doesn't fit",
        "**Context size** sits at the top of the session panel's **Context &\nperformance** section, and the meter's breakdown links to it with **Change\ncontext size**. It lists the same sizes as Settings › Agent & model:\n**Automatic** and every size up to the largest that fits this PC, 1M tokens\nincluded where it fits. Under it, the panel says how many tokens this chat's\nhistory takes and how much of it the model keeps in view at the current size.\nA size you pick is kept for that model, and GAIA reloads the model to apply it;\nthe panel says so until the model is back at the new size.\n\nA larger size, or a smaller one the history still fits, applies at once. A\nsmaller size the history doesn't fit asks first, saying how much the chat uses\nand how much the new size holds:\n\n- **Summarize older turns, then switch** folds the oldest turns into the chat's\n  summary with the chat's own model, then changes the size. The panel says how\n  many turns it summarized. If the summary can't be written, the size stays as it\n  was and the panel says why; nothing leaves the model's view.\n- With summaries off, the panel says how many of the oldest turns the switch\n  hides from the model. **Turn on chat summaries** appears when the setting is\n  the reason; **Switch anyway** changes the size with that loss; the turns stay\n  saved in the chat either way.\n- The Fast and light agent summarizes older turns itself when the next message\n  needs the room, so the panel says so and **Switch anyway** changes the size\n  without hiding any.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › Change the context size from the chat › The sizes, and what happens when the history doesn't fit",
        "A cloud model's window is its provider's, so the section shows no size to pick.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › See how full the context is",
        "Click the meter for a breakdown of what fills the window. For more, choose **Details: context & performance** in the breakdown.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › See how full the context is › The meter and the note above the message box",
        "Once the model's context window is more than half full, a meter beside the\nrun-mode chip shows how much of it the next message carries. Until then, and with\nan agent that doesn't report it, the figure is only in the session panel's\n**Context & performance** section. Click the meter for the breakdown: system prompt, tools,\ndocuments, conversation, and the room kept free for the reply.\n\nOn a Lemonade Server that counts each request, the meter shows what the model\nserver holds, as Lemonade counted it: the latest request and its reply, with any\nthinking GAIA sent back, against the window one request gets there (with\nparallel requests, its share). It moves after every model call of a long turn,\nin the meter and in **Context & performance** alike, not only when the turn\nstarts or ends. The parts are then estimates fitted to that\ntotal, and **Formatting and other** is what Lemonade counted beyond them, such as\nthe chat template. Any other server keeps the estimate. As the window\nfills, a one-line note above the message box says the oldest turns will soon\nbe summarized, or, where summaries are off or can't run, that they will drop\nout of the model's view; **Details** names them by their question, and you\ncan dismiss the note until another turn reaches the edge. They stay saved, and\nyou can ask GAIA to recall them.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › See how full the context is › Context and performance in the session panel",
        "For more, choose **Details: context & performance** in the meter's breakdown.\nIt opens the **Context & performance** section of the session panel,\nwhich shows what fills the window (system prompt, tool definitions,\nskills, memory, documents, messages and free space), counted with the\nmodel's own tokenizer when it is loaded and marked **approx.** when not. Tools\nthat load only when a turn needs them are listed apart. Below that, the panel\nshows what is live in the window and, once GAIA has made room, how many older\ntool results it moved out of the prompt. They stay readable, and GAIA reads them\nagain when needed. When the window fills up, the oldest turns may drop out of\nthe model's view; they stay saved, and you can ask GAIA to recall them.\n\n**Under the hood** shows the last turn or the whole chat: where the model\nruns, time to the first word, how fast it read the prompt and wrote the\nanswer, tokens in and out, how many were reused from the prompt cache, time\nin the model against time in GAIA (tools, waiting on you, GAIA's own work),\ntool calls, model loads, model memory and cost. Hover a number for the exact\nvalue. Anything that was not measured says \"unknown\". The panel reads nothing\nuntil you open it.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long responses",
        'A reply has no time limit while GAIA is making progress. It stops only after 75 minutes with no progress at all, and anything finished before then is kept; send "continue" to pick up.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long responses › The time limit and how to change it",
        'A chat reply has no time limit while the agent is making progress: model output, a tool starting or finishing, any step. A running tool, or a question or permission prompt waiting on you, also counts, since each has its own time limit. A model that stops sending is handled by GAIA\'s model-stall check, which ends and retries the request.\n\nGAIA stops a reply only after 75 minutes with no progress at all, and the reply says so: "This turn ran for 75 minutes without progress, so GAIA stopped it." Anything finished before then is kept; send "continue" to pick up where it left off. Change the window with `GAIA_STREAM_TIMEOUT`, set before GAIA starts:\n\n```bash\nexport GAIA_STREAM_TIMEOUT=7200   # seconds without progress; whole number from 1 to 86400\ngaia chat --ui\n```\n\nAn invalid value (not a whole number, or out of range) stops the Agent UI server at startup with an error naming the variable, rather than quietly using the default.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long responses › If the PC sleeps mid-reply",
        "**If the PC sleeps mid-reply** (S3 sleep or hibernation), that time doesn't count toward this limit, the model-stall check, a running tool's time limit or the retry budget, so the reply isn't cut off the moment the PC wakes. A local model and a running tool pick up where they left off. A hosted model's connection may have dropped during the sleep; that is handled like any other dropped connection. A model that stays silent after the PC wakes is still caught. Modern Standby, the sleep most current Windows laptops use, counts as running time.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › When GAIA closes mid-answer",
        "A reply keeps going when you switch chats or close the window, and stops when you quit GAIA. See Close, quit and restart.",
    ),
    (
        "agent_ui",
        "Documents, files and history",
        "Give GAIA a document and ask about it, let it work in a folder, see what a chat changed, and undo it.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document",
        'Drag files into the chat, or attach them with **+** in the message box, and ask about them: summaries, questions, data, comparisons. A chat searches only the documents attached to it.\n\n> *"Summarize this PDF in 3 bullet points"*\n>\n> *"Compare these two contracts and list the differences"*\n>\n> *"What\'s the total spend in this expense report?"*',
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Supported formats",
        "| Category | Formats |\n|----------|---------|\n| **Documents** | PDF, Word, PowerPoint, Excel, TXT, Markdown |\n| **Data** | CSV, JSON, XML, YAML, HTML |\n| **Code** | Python, JavaScript, TypeScript, Java, C/C++, Go, Rust, Ruby, Shell |\n| **Config** | INI, CFG, TOML |",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › The library, and which chat a document goes to",
        "A chat searches only the documents attached to it, never the whole Document\nlibrary, so one chat's files don't leak into another's answers. The library\nsays where the documents you add go: the open chat, or your next new chat. A\nnew chat lists the library's documents and offers to attach them; picking\n**Ask about your documents** attaches them all.\n\nA document you ask the agent to index (\"add this file to my documents\") goes\ninto the library and is attached to the chat you asked in, the same as one you\nadd from the library. A file outside the folders the library reads from goes in\nas a copy, and the chat says so: edits to the original don't reach the copy.\n\nA document you attach in the message box (**+**, or dropped on it) goes into the\nlibrary too, attached to that chat, once you send the message. It shows in the\nbar above the chat and in the session panel's **Documents**. Remove it there\n(or in the library) and the chat can no longer read it; ask about it and GAIA\nsays to attach it again. Images and recordings you attach are read with the\nmessage but aren't listed.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Limits, indexing progress and links to pages",
        'A chat searches at most 100 documents, or 10,000 passages (about nine long\nbooks), at once. Attach more and the bar above the chat says so, naming the\nlimit the chat reached: the document count, or the passages a few long\ndocuments fill. The first ones attached are searched, and asking about any\nother attached file by name loads it for that question.\n\nWhile a large document indexes, its row in the library shows how far it has\ngot: "Reading page 37 of 229" for a PDF, then "Embedding 412 of 1,180", each\nwith a percent. Formats without a page count show a moving bar and the count\nso far.\n\nWhen an answer names a document from your library, the name is a link that\nopens the document. For a PDF, each page it cites ("pages 175 and 205",\n"الصفحتان 6–7") opens that page; other formats open at the start. In the\ndesktop app they open in your web browser.\nWhen two documents share a name, each link shows the folder that tells them\napart (`2023/report.pdf`), and a bare shared name stays plain text rather than\nopening the wrong one.',
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document",
        "Indexing problems are covered under Troubleshooting.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Find anything on your PC",
        'Ask GAIA to find files across your drives by name, type, content or date.\n\n> *"Find all Python files in my Downloads folder"*\n>\n> *"Show me the largest files on my Desktop"*\n>\n> *"Search my project for files that import pandas"*\n\nGAIA searches your common folders first, then offers a deep search across all drives if nothing turns up.',
    ),
    (
        "agent_ui",
        "Documents, files and history › The folder GAIA works in",
        "A new chat names the project folder GAIA works in, under the message box, when you started it from one. Click **Add a folder** to give the chat another folder it may read and write.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The folder GAIA works in › How adding a folder works",
        "- **A new chat** greets you and, under the message box, names the project\n  folder GAIA works in when you started it from one. **Add a folder** gives the\n  chat another folder it may read and write from its first message, the same as\n  **Add folder** in the session panel; the picked folder shows as its own chip,\n  and its **×** drops it again. The chat's agent is told which folder the chat is working\n  in, so \"this folder\" means the one you picked. This works when GAIA runs\n  its agent as its own process too,\n  as an installed GAIA does. Only an agent too old to be given folders shows\n  no **Add a folder** button; update GAIA to pick one. In the desktop app this\n  opens your computer's own folder picker; in a browser GAIA shows its own,\n  where hidden folders (names starting with a dot) stay out of the list until\n  you tick **Show hidden**.\n- **A chat with no folder of its own** works in `GAIA_WORKING_DIR` (or\n  `gaia chat --ui --working-dir <path>`), else the folder GAIA started in,\n  unless that is your home folder. A missing folder, a drive root, the home\n  folder or a protected folder in `GAIA_WORKING_DIR` stops GAIA at startup with\n  a message saying what to change.\n\nIn a chat, the folder chip beside the model names the folder GAIA works in; click it to see and manage the chat's folders in the session panel.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel",
        "Each chat has a panel on the right that shows what the latest answer used, where the chat runs and what it may touch, and what it produced and changed. Open it with the panel button at the right of the chat's title bar.\n\n| Section | What it shows |\n|---|---|\n| **Environment** | Where the chat runs and what it may touch: folders, permissions, internet, phone access |\n| **This answer** | Sources, files and data destinations of the latest turn |\n| **Outputs** | Everything the chat produced |\n| **Changes** | Files the chat changed, with review, undo and commit |\n| **Skills** | Skills the chat used |\n| **Details** | **Context & performance**, **Agent info** and **Session** |\n\nSections other than Environment appear once they have something to show.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Opening, resizing and when it opens by itself",
        "It starts closed, so a new chat gets the full width. Show or hide it with the panel\nbutton at the right of the chat's title bar. Drag its left edge to resize it\n(or focus the edge and use the arrow keys); the width, whether you opened or\nclosed it, and which sections are expanded are remembered. On windows narrower\nthan about 1,100 px it opens on top of the chat instead, and Escape closes it.\n\nUntil you have closed it yourself, the panel opens on its own when an answer\nin the chat you are looking at creates or changes the chat's first file, so you\ncan see it under **Outputs** and **Changes**. Opening a chat that already made\nfiles leaves it closed, a narrow window never gets it on top of the chat, and\nthe cursor stays in the message box. Once you close it, it stays closed until\nyou open it again.\n\nThe panel reads when it opens, when you expand a section, and when an answer\nfinishes. It never checks on a timer, and a closed panel reads nothing.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Section order and how the panel is laid out",
        "It leads with **Environment**: where the chat runs and what it may touch, one\nline each. **This answer**, **Outputs**, **Changes** and **Skills** follow, and\neach appears only once it has something to show, so a new chat is a short\npanel. How the chat ran, **Context & performance**, **Agent info** and\n**Session**, sits last under **Details**; those sections start collapsed.\nExplanations open from the **ⓘ** beside a line, or show when you hover over it.\n\nOnce the chat has used any of its context window, Environment also shows how\nfull it is; the bar turns amber from 80%, and the line opens the breakdown.\nGAIA's own folders, the same in every chat, wait behind one line.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › How the panel shapes itself to the chat",
        "The panel shapes itself to what the chat is doing, read from what it has\nactually done rather than guessed from its words. Chips under the title name\nthe work, and each kind brings its own rows. Anything that turns up while the\npanel is open eases in, so you can see what is new:",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › How the panel shapes itself to the chat",
        "| The chat… | Chip | What the panel adds |\n|---|---|---|\n| only talks | **Chat** | Nothing: just where it runs and what it may touch |\n| changed code or project files, loaded the coding skill, or ran a developer tool such as `git` or `npm` | **Coding** | Once it has changed files: the repository and branch with the uncommitted count, and **Changes** moves up under Environment. Before that, the chip alone |\n| ran shell commands | **Commands** | A **Commands** section: each command newest first, marked as run, failed, stopped, running or not run, with the failures counted; a command takes you to the turn that ran it |\n| holds documents | **Documents** | A **Documents** section: each file, whether it is still being indexed or failed, how many passages it was split into, and how many the latest answer used |\n| is run by a schedule | **Scheduled** | A **Schedule** section: when it runs, the next run, the run count, the last failure, and **Pause** and **Run now** |\n| is working through a plan | **Working a plan** | A **Plan** checklist that ticks over while the reply runs, then stays as the turn left it (each step done, failed, stopped or not started, matching the checklist in the transcript) until your next message |\n| contacted websites | **Web** | The number of sites across the whole chat. The latest answer's sites and sources are under **This answer** |\n| is an email chat | **Email** | The mailbox it reads |\n\nA chat can be several of these at once. A chip with a section takes you to it.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › This answer",
        "**This answer** shows what the latest turn used and where its data went. A\nturn answered on this PC that read no sources, wrote no files and contacted\nno website has nothing to report, so the section is absent:\n\n- **Sources:** the web pages it read and the document passages it drew on,\n  named by file and page.\n- **Files:** what it created or changed, with **Open** and **Show in\n  folder**. Scripts, programs and web pages offer only Show in folder,\n  because opening them would run code. A file deleted since the turn shows\n  as no longer on disk, and one changed since then says so.\n- **This turn:** only what happened gets a line: the cloud provider that\n  answered (such as Fireworks AI or the AMD LLM Gateway), whether your\n  documents stayed here, which websites GAIA's web tools contacted, and the\n  cost (a list-price estimate for Fireworks models). A model on this PC has\n  no cost line.\n\nWhile a new turn runs, the section is hidden rather than showing the\nprevious answer. When every web lookup in a turn failed, it says **Couldn't\nget live data**, so you know the answer isn't based on current information;\nwith the panel closed, its button turns amber.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Environment: where it runs, folders, permissions, internet, phone access",
        "**Environment** shows where the chat runs and what it may touch. Each\nchange applies from GAIA's next step, without a restart:",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Environment: where it runs, folders, permissions, internet, phone access",
        "- **Where it runs:** this PC with its device and backend (for example\n  `GPU · Vulkan`) or the cloud provider, then the model with the context\n  window it loaded with. Hover over the model for the memory in use.\n- **Folders and files:** what GAIA may use in this chat, each with its\n  path; hover over the path for where it came from. **Add folder** gives it another folder, picked\n  the same way as from a new chat's folder;\n  **Remove** takes one away. A removed folder is refused by every file and\n  shell tool, even inside a wider folder, until you add it back. Under full\n  access the file tools still refuse it, and no command or Python code runs\n  in it, but a command or code that spells out a path inside it is not\n  checked. A document attached to the chat is removed from the\n  document bar instead, which also takes it out of the chat's search.\n- **Permissions:** Ask, Auto, Workspace or Full access, the same setting as\n  the shield in the message box. It covers this chat only; new chats follow\n  **Settings → Permissions**. Workspace\n  covers the folders listed above, and says here when commands still ask\n  because this PC has no sandbox for them.\n- **Internet:** this is a filter, not a firewall. Turn it off and GAIA\n  refuses recognised web, browser, connector, mailbox, Agent Hub and\n  network-command tools (such as `git push`, `pip install` or `npx`).\n  Commands that talk only to this PC, such as `curl http://localhost:3000`,\n  still run. Skill tools, scripts and commands that hide their destination",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Environment: where it runs, folders, permissions, internet, phone access",
        "  may still reach the network because GAIA cannot inspect every operation.\n  The message box says the chat is offline, with a button to turn it back on.\n- **Phone access:** turns mobile access on or off, shows the QR code, and\n  names the phone that connected. On the phone, **Add to Home Screen**\n  (Safari's Share menu, or Chrome's menu) installs GAIA as an app that\n  opens full screen. The app does not keep access between sessions: each\n  time you turn mobile access on, scan the new QR code, and if the\n  home-screen app no longer connects, open the new link and add it again.\n\nA Hub-installed GAIA, which runs as its own process, is held to the\ninternet setting. It can be given another folder, but a folder can't be\ntaken away from it. Turning the internet off while it is working,\nor while your message is still starting, stops its next web search, not\nonly the next message. If GAIA can't be reached to tell it, the panel or\nthe chat says so and the Agent UI ends that turn; the setting still\napplies from your next message. It needs a GAIA agent at\ncontract 2.23 or later: with the internet off, the Agent UI doesn't send\nyour message to an older one and asks you to update GAIA instead, and\nturning the internet off while an older one is working ends that turn.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Outputs",
        "**Outputs** appears once the chat has produced something. It lists\neverything, newest first: files created\nor changed, exports (PDF, Word, Excel, CSV and similar), images, generated\nmusic and sound effects, documents indexed, scheduled tasks and memories\nsaved. Each shows when it was made and\n**Go to turn** scrolls to the answer that made it. Files have **Open** and\n**Show in folder**, with the same rule as above for scripts and web pages.\nItems an undo removed show as **Undone**.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Changes: review, undo all, commit and create PR",
        "**Changes** appears once the chat has changed files. It totals them, such as\n\"4 files changed, +120 −8\", and lists each file with the turns that touched\nit.\n\n- **Review changes** shows each file as one diff, from before the chat's\n  first turn to after its last.\n- **Undo all** puts back the files GAIA edited, as they were before the\n  chat, after you confirm. Like undoing one turn, it is all or nothing: if a\n  file changed outside GAIA since, it names the file and changes nothing\n  until you choose to undo anyway. Changes made by shell commands, Python\n  snippets or connected tools may not be tracked; see\n  Undo a turn.\n- When the files are in a git repository, **Commit** and **Create PR** open\n  a message drafted from your requests in this chat, which you can edit.\n  Nothing runs until you press the button in that dialog, whatever the\n  permission mode. Commit includes only the files this chat changed, and\n  leaves out any that git ignores (the dialog names them) or that sit in a\n  folder you removed.\n  Create PR pushes the current branch (never forced) and opens the pull\n  request with GitHub's `gh` tool; it isn't offered from the default branch\n  or while the chat's internet is off.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Session and Context & performance",
        "**Session** gives the chat ID with a copy button, when the chat started, its\nagent, and the GAIA and Lemonade versions, for a bug report or a log search.\n\n**Context & performance** shows the model's window beside its title once the chat is measured. It opens\nwith **Context size**, described in\nChange the context size from the chat,\nthen the breakdown described in\nSee how full the context is.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The document pane",
        "When GAIA writes a Markdown or text document, it opens in a pane beside the chat so you read it formatted. A card under the answer, or **Open here** under **Outputs**, reopens it. Switch from **Preview** to **Edit** to change it.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The document pane › Writing, editing and reopening a document",
        "- **It fills in as GAIA writes.** On a local model the text appears while the\n  model is still writing it, with either agent. Otherwise the pane opens as\n  soon as the file is saved.\n- **A card under the answer reopens it.** Each document an answer wrote gets a\n  card. The document button in the chat's title bar and **Open here** under\n  **Outputs** in the session panel do the same.\n- **You can edit it.** Switch from **Preview** to **Edit**, type, and the\n  change saves itself a moment after you stop. Ctrl+S (Cmd+S on a Mac) saves at\n  once.\n- **You and GAIA edit the same document.** Keep typing while GAIA works: your\n  edits save as you go, and GAIA re-reads the file before it changes it, so it\n  always works from your latest text. What you have typed is also saved the\n  moment you send a message.\n- **Changes to different lines merge.** If GAIA or another app changes the file\n  while you have unsaved text, both sets of changes are kept and the cursor\n  stays where you were typing. Only when the same lines changed does the pane\n  ask which version to keep; it never saves over one you haven't seen.\n- **While GAIA writes a whole file, you read along.** A document being written\n  from scratch streams in and can be edited as soon as it is saved.\n- **Undo knows which edits were yours.** Undoing a turn you typed during first\n  warns that it would discard your edits too.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The document pane › Where the pane opens and which files it shows",
        "The pane shares the right side with the session panel and the browser pane, so\nopening one closes the others. It opens on its own only for the chat you are\nlooking at, only on a window wide enough to keep the chat readable, and never\nafter you have closed it in that chat; the cursor stays in the message box. On\na narrow window, select the card to open the document on top of the chat.\n\nIt shows `.md`, `.markdown`, `.mdx` and `.txt` files that the chat itself\nwrote, up to 1 MB. Other files open in their own app from **Outputs**. A file\nthat isn't saved as UTF-8 can be read here but not edited. Editing works on the\nPC running GAIA, not over mobile access.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn",
        "Before GAIA changes a file, it saves a copy. When a turn changed files, its answer shows **Review changes** and **Undo this turn**. Undo asks you to confirm, then puts back the files GAIA edited itself. Changes made by shell commands, Python snippets or connected tools may not be tracked; the answer lists them.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › What Undo does, and when it refuses",
        "- **Review changes** shows what the turn did to each file, as a diff.\n- **Undo this turn** puts the files GAIA edited back as they were before the\n  turn, after you confirm: edited and deleted files get their old contents,\n  new files are removed. It works after GAIA restarts too.\n\nUndo is all or nothing. If you, or a later turn, changed one of those files\nsince, GAIA names it and changes nothing; you can then undo anyway and lose\nthat later change. Undo the later turn first to keep it. To undo every turn at once, use\n**Undo all** in the session panel's Changes section.\n\nUndo needs Full-featured. Fast and light (`gaiacpp`, the default agent) doesn't record file\nchanges yet, so under an answer whose turn wrote a file or ran a command it\nshows one line, \"Undo isn't available on Fast and light\", in place of the two\nbuttons. For the same kind of reason, **Context & performance** says that Fast\nand light doesn't report what fills its context, unless Lemonade counted its\nrequests: then it shows Lemonade's own count.\n\nOn macOS, undoing a change in Documents, Desktop or Downloads can need its own\npermission, separate from the one the agent got for making the change. If macOS\nis asking, Undo says so: answer the dialog, then undo again. If access was\ndenied, allow GAIA in **System Settings > Privacy & Security > Files and\nFolders**.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › Commands and code Undo can't reverse",
        "GAIA can't copy what a shell command, a Python snippet or a connected (MCP)\ntool is about to change. When a turn ran one that could have changed files,\nthe answer says so — \"GAIA ran 2 Python snippets. Undo only restores files\nGAIA edited itself, so anything they changed or installed stays.\" — and lists\nthem, identical ones once. A snippet or script is left out only when GAIA can\ntell from its code that it just reads files, and no files changed in the folders\nit ran in. When in doubt — a library GAIA doesn't know, a file opened in a mode\nit can't read off the code — it is listed.\n\nA plain shell delete of named files in your workspace, such as `del notes.txt`,\n`rm notes.txt` or `powershell Remove-Item notes.txt`, is the exception: GAIA copies those\nfiles first, so they show as deleted files with a diff and Undo puts them back.\nA delete with a wildcard, a variable, a folder or a file outside the workspace\nis still listed as a command Undo can't reverse.\n\nA Python snippet or script that may change files gets the same care for the\nfolders its code names by full path, such as a \"tidy my inbox folder\" snippet\nthat moves and renames files into subfolders: GAIA copies the files in those\nfolders before it runs, so Undo puts each file back under its old name and\nremoves the new files and folders. Up to 1,000 files and 128 MB are copied\nfor one run; a folder past that, or with a file another app has locked, isn't. The snippet is still listed as one Undo can't reverse,\nbecause it could also have changed files somewhere else.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › Steps that never ran",
        'A step that never ran says why. "You declined" means you said no at a prompt,\n"Timed out" means nobody answered it, "Not run, not needed for this request"\nmeans GAIA judged the step unnecessary, and "Blocked by GAIA" means one of\nGAIA\'s own rules stopped it without asking. A folded run of steps says how many\nfailed, for example "Ran command ×3 (1 failed)".',
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › How long copies are kept",
        "**Settings → Privacy → Undo history** sets how long copies are kept (7 days by\ndefault) and how much space they may use (500 MB, oldest first), and shows how\nmuch they use now.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats",
        "The sidebar lists your chats under search, **New chat**, **Memory**, **Usage**, **Scheduled**, **Connectors**, **Documents** and **Skills**. Press `Ctrl+K` (`⌘K` on macOS) to search chats by title or by anything said in them.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › The sidebar",
        "- **Sidebar:** search, New chat, **Memory**, **Scheduled**, **Connectors**,\n  **Documents** and **Skills**, then your chats. Memory opens as a page;\n  Scheduled and Documents open as dialogs over your chat; Connectors and\n  Skills open their tabs in Settings.\n  **Needs you** at the top holds chats waiting on a permission or a question;\n  **Pinned** comes next, then Today, Yesterday, Previous 7 days\n  and older. A dot on each chat says whether it is running, waiting for you, done\n  or failed; a finished chat keeps its dot until you open it. Eval and\n  scheduled runs are hidden behind **Show background runs** at the end of\n  the list. To rename a chat, double-click it or click the pencil on its row;\n  Enter saves, Escape cancels. Right-click any chat in the sidebar to open its\n  menu with **Rename**, **Pin**, **Copy session ID**, **Copy title** and\n  **Delete**. Deleting a chat hides it at once and shows a toast with **Undo**\n  for 10 seconds; Undo brings it back where it was. On a phone, each chat has one\n  **⋯** button instead of the pencil, pin and delete icons; it opens the same\n  menu, and Delete acts at once the same way. At the bottom: where answers are generated\n  right now (the place, such as Local or Fireworks AI, above the model's name;\n  hover for the full text),\n  notifications, mobile access and Settings. Collapse it with `Ctrl+B` (`⌘B` on macOS).",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Search chats",
        "- **Search chats** (`Ctrl+K`, `⌘K` on macOS): finds a chat by its title or by\n  anything said in it, ignoring case and accents, so `resume` also finds `Résumé`. A chat that\n  matched inside a message shows the line around the match. Use the arrow keys\n  and `Enter` to open a result, `Escape` to clear. Private chats are searched\n  too; the search runs on your PC and nothing is sent anywhere.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Chats from retired agents",
        "Every chat runs the GAIA agent. Chats made by the retired `chat`, `doc` and\n`file` agents stay readable but can't be continued; start a new chat instead.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Export a chat",
        "Use **Export chat** to save a chat as a Markdown file.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Export a chat › Sessions and the command line",
        "Sessions let you organize conversations by topic. They sync between the CLI (`gaia chat`) and the Agent UI — start in one, pick up in the other. Export any session as Markdown or JSON from the session menu.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Delete a chat",
        "Deleting a chat removes its queued messages too. They stay queued while the\nUndo toast is up, and go when the delete commits after 10 seconds, or when you\nclose the app inside that window.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Delete a chat › What stays in Memory",
        "Deleting a chat, one at a time or with **Settings → Privacy → Delete all chats**,\nalso removes its conversation and tool calls from Memory. What GAIA learned about\nyou from it stays under **About you** in Memory. The chat menus and the\n**Delete all chats** dialog say so.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Shortcuts",
        "| Shortcut | Action |\n|----------|--------|\n| `Enter` | Send message |\n| `Shift+Enter` | New line |\n| `Escape` | Stop agent response |\n| `↑` (empty message box) | Edit your last message |\n| `Escape` (editing a message) | Put the message back as it was |\n| `Ctrl+K` | Search chats |\n| `Ctrl+N` (desktop app) or `Ctrl+Shift+O` | New chat |\n| `Ctrl+B` | Show or hide the sidebar |\n| `Ctrl+,` | Settings |\n| `Ctrl+/` | List these shortcuts |\n| `F1` | Open this user guide |\n| `Ctrl+Shift+B` | Show or hide the browser pane (desktop app) |\n| `Ctrl+Shift+S` | Select an element in the browser pane |\n| `` Ctrl+` `` | Show or hide the terminal (desktop app) |\n\nOn macOS, press `⌘` where this table says `Ctrl`; the app labels its shortcuts that way there. `Ctrl+/` lists every shortcut.",
    ),
    (
        "agent_ui",
        "Models, control and privacy",
        "You choose which model answers, the app tells you where each chat goes, and GAIA asks before it changes anything.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs",
        "Pick **Local** to keep chat on this PC, or **Cloud** to send chat to a provider such as Fireworks AI. The chip beside Send in the message box shows the current choice; click it to switch.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs › What each mode moves",
        "| Mode | Chat | Everything else |\n|---|---|---|\n| **Local** | A model on this PC | On this PC |\n| **Cloud** | Fireworks AI, or another provider you connected | On this PC |\n\nCloud moves chat only. Reading images, transcribing audio, reading aloud, creating images, and searching your documents and memory stay on this PC in both modes: Fireworks AI doesn't offer speech or image creation, and GAIA hasn't tested the rest there yet.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs › How switching behaves",
        "- **Each mode remembers its own chat model.** Open a mode in the menu (the arrow beside it) to pick from its models; picking one under the other mode switches to that mode too.\n- **A switch that can't work is refused, and you stay where you were.** Cloud needs a working key; Local needs its model downloaded. The menu says which, and what to do.\n- **GAIA never changes mode on its own.** If a cloud reply fails, it says so; it doesn't answer from a local model instead.\n- While GAIA is answering, a switch waits for your next message, and the chip shows what comes next.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs › Run mode settings and the terminal UI",
        "**Settings → Run mode** (the sliders button beside the chip, or **Customize…** in the menu) shows both modes side by side: the chat model each uses, what serves every other capability, and **Reset to defaults**. Reset puts Local back on the model setup chose for this PC and Cloud back on GAIA's first recommended Fireworks model.\n\nThe mode follows the model. If you pick a cloud model under **Settings → Agent & model** or in the terminal UI, the chip says Cloud the next time you look. The terminal UI switches modes with `/mode local` and `/mode cloud` and saves the same choice; see the TUI guide. Local only blocks Cloud entirely.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model",
        "Open **Settings → Agent & model** to pick the model and provider. Local models run on your graphics chip (GPU) or, on a Ryzen AI PC, on the AI chip (NPU); GAIA picks the right one for each model.\n\n| Provider | What it needs | Where your chat goes |\n|---|---|---|\n| **Local** | Nothing | Stays on this PC |\n| **Fireworks AI** | An API key | Sent to Fireworks AI (usage may be charged) |\n| **AMD LLM Gateway** | A gateway key (and URL, if not the default) | Sent to your gateway |",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › What runs on this PC, and the NPU",
        "On this PC, GAIA offers the two ways to run a model it has tested: the graphics chip (GPU), and the AI chip in a Ryzen AI PC (NPU). See NPU Acceleration for the NPU.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › The model in use",
        "**Settings → Agent & model** opens on the model in use: what it runs on, **Switch model**, and **Context size**.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › The model in use › The model in use, in full",
        "**Settings → Agent & model** opens on the **Model in use** card: the model, what it runs\non, **Switch model** for the models ready to use, and **Context size**. Below\nit, models sit in groups you can open and close: **Downloaded**, **Available to\ndownload** and **Not available on this PC**, with the reason. A search opens\nevery group it matches. Models GAIA has verified come first, in the order\nsetup lists them.\n\nEach row shows chips for the device (graphics chip or AI chip), whether it's loaded and\nwhether it fits this PC. **Details** has where it runs, such as \"GPU · Vulkan\"\nor \"NPU · FLM\", and the speed measured here. You don't pick the device: each\nmodel is built for one. A loaded model shows the device Lemonade reports for\nit, and says so plainly if that isn't the expected one (a GPU model that fell\nback to the CPU runs slowly). **Context size** goes up to the\nlargest window that fits; **Automatic** is GAIA's choice, and a size you pick\nis kept for that model. For a model GAIA has no memory figures for, you can\npick from 32K up to the window it was trained for. GAIA can't check those fit\nfirst, so a size too large fails to load and says so. The same choice is in each\nchat's session panel, where a smaller size checks the chat's history first; see\nChange the context size from the chat.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › The model in use › The model in use, in full",
        "**Context cap** sets the largest window GAIA gives any model, local or cloud. It is\noff by default, so each model gets its full window where memory allows. A cap lowers\na local model's **Automatic** size and the window a cloud chat's history and documents are fitted to,\nso it uses less memory and resends less with each message. It never takes a local\nmodel below its smallest window: the card says so when your cap is below it, and the\nmodel keeps that smallest window. A **Context size** you pick for one model wins over\nthe cap. `gaia config set max_context_tokens <tokens>` sets it too, and `0` removes it.\n\nSome models can think more or less before they answer. For those the card also\nhas **Thinking level**: a lower level answers sooner, a higher one takes longer\nand can help on hard problems, and **Automatic** is the model's own level. The\nchoice is kept for that model and applies from your next message, in the\nterminal UI too. Only levels GAIA has tested on that model are listed.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Switching models",
        "Pick another model from the run-mode chip or **Switch model**. On most PCs a local model starts loading right away, and you can type while it loads.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Switching models › Switching models, loading and the model pill",
        "The run-mode chip in the composer lists the same models under **Local** and\n**Cloud**, with setup's **Verified** or **Untested** tag on each local model and\nthe verified ones first among those to download. It fits the window and scrolls\ninside. While GAIA is answering, a mode or model you pick there applies to your\nnext message. On most PCs, a local\nmodel you pick starts loading right away, and a banner counts the seconds; you\ncan type meanwhile, and a message waits for the load. On a PC with under 24 GB\nof RAM, or when the GAIA agent runs as a Hub install, it loads with your first\nmessage instead. If the model can't load, for\nexample because other apps hold the memory it needs, the banner says why and\noffers **Try again**. The model pill\nat the bottom of the sidebar shows whether the model is loaded, warming up or\nstopped, where it runs, memory in use and free, and its context window, with a\n**Restart** button. On a Lemonade you run yourself, GAIA asks before Restart\nreloads its model and never starts that server for you.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys",
        "Add a provider's key in **Settings → Agent & model** and its models join the list. Keys are masked and kept in your PC's credential store. Choose an AI provider explains the providers.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys › Cloud providers and keys, in full",
        "Choose an AI provider explains the providers in depth.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys › Cloud providers and keys, in full",
        "- With Local only on, connecting Fireworks AI or the gateway\n  and selecting a cloud model are refused, with the providers shown as blocked. Turn it\n  on or off in **Settings → Privacy → Local only**; the CLI equivalent is\n  `gaia config set network_policy local_ai_only` (or `cloud_allowed`). A saved cloud\n  model isn't restored.\n- Keys are masked, go only to GAIA's local model server and your OS credential\n  store, and are refused over mobile access. A saved key shows as a read-only row with\n  its last four characters and whether it's connected. **Replace** swaps it, and\n  the trash button removes it here and for future sessions. A key set in the\n  environment shows where it's set and can only be changed there.\n- On macOS, the first read of a saved key after reinstalling GAIA opens a\n  Keychain dialog. Until you answer it, the model list says macOS is asking for\n  keychain access instead of offering to add a key. Click **Always Allow** and\n  the list fills in on its own.\n- If you close the OS key store's unlock or \"new keyring\" prompt without\n  unlocking it, GAIA doesn't ask again for five minutes. The model list and\n  **Settings → Agent & model** say the key store is locked and offer **Try again**,\n  which asks the OS once more.\n  Connecting a provider, picking a cloud model, or connecting or testing a\n  connector also asks again.\n- In **Settings → Agent & model**, the AMD LLM Gateway is greyed out when its host\n  can't be reached from this network. It reads \"No network\n  available — can't reach llm-api.amd.com (needs AMD's network or VPN)\". Connect",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys › Cloud providers and keys, in full",
        "  to AMD's network or VPN, then press **Check again**. First-run setup leaves\n  the gateway off its list instead, unless you chose it before; open setup\n  again once you are on AMD's network to see it. When Lemonade runs on\n  another machine, or a proxy carries this PC's traffic, the check is skipped and\n  the gateway stays choosable.\n- In **Settings → Agent & model**, recommended Fireworks models appear by default. Choose\n  **Show all models** to reveal the rest; searching also finds unranked models.\n  Each recommendation includes the benchmark result behind the pick.\n- The model you choose is remembered across restarts (shared with the TUI). If\n  it can't be restored, a one-line notice says why and asks you to pick one.\n- Switching from a local model to a cloud one shows the privacy note first.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys › No local model server yet",
        "If you chose a cloud provider during setup and this PC has no model server yet,\nthe banner, **Settings → Agent & model** and **Settings → Advanced** offer **Set up local\nmodels**. It reopens setup on **On this PC**, and **Back to GAIA** leaves it with\nnothing changed. Finishing it switches GAIA to the model it installed.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Where your chat goes",
        "The run-mode chip says **Cloud** and the sidebar's location line names the provider (for example **Fireworks AI**) whenever a cloud model answers. Hover either to see what is sent.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Where your chat goes › What the labels mean and what is sent",
        "With a cloud model selected, the run-mode chip says **Cloud** and the sidebar's\nlocation line names the provider (for example **Fireworks AI**) instead of\n**Local**. They say **Local** only when GAIA confirms the chat is answered on\nthis PC, and make no claim when it can't tell. Hover either for what is sent: the whole conversation,\nincluding anything read out of files, documents or memory, which themselves stay\nstored on your machine.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Where your chat goes › Cloud history budget",
        "For Fireworks, AMD gateway, and other cloud models, earlier turns are kept up to half of the\nmodel's own context window as Lemonade's catalog lists it, however large, or your **Context\ncap** if that is smaller. Each message resends those turns, so a long chat costs more per message\nas it grows. When the catalog lists no window for the model, GAIA uses 128K. Local device\nsettings and `GAIA_CTX_SIZE` don't change this. The answer is written into the provider's own\nwindow, so it takes nothing from that history. Claude uses its provider budget.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Cloud cost and limits",
        "Cloud models show their price before you pick them, and **Settings → Agent & model** shows this month's cost. Set a **Monthly limit ($)** there: once it is reached, the app stops sending chats to the cloud and tells you how to go on.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Cloud cost and limits › Prices, the monthly total and the limit",
        "Before you pick a cloud model, setup and **Settings → Agent & model** show what it\ncosts per million tokens at the provider's list price; a model with no\npublished price says \"price unknown\". In setup the listed models are a\nchoice: the provider's top pick is marked **Default** and picked, and the\nmodel you pick is the one chat uses. Once the key works, setup says so and\nnames that model. The AMD LLM Gateway is listed only on a network that can\nreach it, unless you picked it before. **Settings → Agent & model** also shows what\nthis month's cloud chats (background goal runs included) have cost and lets\nyou set a monthly limit; once it is reached, goals wait instead of running. GAIA warns\nwhen you're close, and once you reach it, it stops before sending a chat to the\ncloud and tells you how to go on: raise the limit, allow more for this month,\nor use a model on this PC. The total is an estimate at list price, with cached\ninput at its cached rate; it leaves out turns stopped before any reply, and\nturns that fail before any reply with no usage reported (an answer stopped\npartway still counts, since the provider may bill it), so your provider's bill\nis the final word. From a phone over mobile access you can only lower the\nlimit; raising or removing it, and allowing more for the month, happen on the\nPC running GAIA.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Cloud cost and limits › The cost shown in the message box",
        'While a chat runs on a priced cloud model, the composer shows what it has cost\nso far and what all your chats have cost today, such as "$0.04 · today $0.31".\nClick it for each answer\'s cost, newest first, and a link to this month\'s total\nand limit. The chat\'s amount adds up the cost each answer\'s details show, priced\nthe same way as the monthly total. "Today"\nis your own calendar day and counts every cloud turn billed in it, as the\nmonthly total does, including answers you later edited, retried or deleted;\nits count of chats covers only the chats you still have. A stopped answer\nsends no token count, so its cost is unknown: it shows "Not reported", the\ntotal it belongs to reads as a floor, such as "≥ $0.04", and the breakdown says\nhow many were left out, since the provider may still bill them. A message that\nfailed before any reply came is not one of these and is not counted, here or\nin the month\'s total. On a model on\nthis PC, or a cloud model with no known price, nothing is shown.',
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources",
        "A strip under the chat's title shows how this PC and the model are doing while GAIA answers: CPU, graphics chip, memory, power, temperature and how fast the answer is being written. Turn it on with the pulse button in the chat's header.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › What the tiles show",
        "Each tile shows one number and a graph; point at a tile for what\nit means and the details behind it.\n\n- **This PC**, on the first row: CPU, GPU, NPU, memory and network use, as\n  Windows Task Manager reads them, then **Power** and **Temp**. A GPU or NPU\n  shows the load of its busiest engine. Network shows what each connected\n  adapter sends (↑, the dashed line) and receives (↓). A PC with several GPUs\n  numbers them from 0. Virtual adapters, such as Hyper-V, WSL and VPN ones, are\n  left out, as Task Manager leaves them out. Memory figures show in binary GB\n  (1024^3 bytes per GB, labelled GB as Task Manager shows them), so a 128 GiB PC\n  reads 128 GB in memory tips and in setup alike.\n- **The model**, on the second row: **Speed** (how fast the answer is written),\n  **First word** (the wait before it starts to appear) and, for a model on this\n  PC, **Reading** (how fast it reads your prompt and documents). For a cloud\n  model, **Cost** shows what this chat has cost at list price. These update\n  after each answer, and their graphs show this chat's last answers. Pointing\n  at **Speed** shows how long the last answer took and how much of that was the\n  model and how much was tools. While a model on this PC writes, **Speed**\n  shows how fast it is writing right now, with a dot beside its name; once the\n  answer ends, the answer's measured speed takes its place. A cloud model\n  shows its speed only once the answer ends.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › Power and temperature, by operating system",
        "**Power** and **Temp** appear only where the PC reports a real reading; nothing\nis estimated. **Temp** turns red and says **slowing** when the PC is slowing\ndown to cool off, which often explains a slow answer. Temperatures are in °C;\nswitch to °F where you choose stats.\n\n| | Windows | Linux | macOS |\n|---|---|---|---|\n| **Power** | The processor's own meter (chip power, below power at the wall) | The AMD graphics driver's sensor, or a laptop's battery draw while unplugged | A MacBook's whole-system power; none on a desktop Mac |\n| **Temp** | The system's thermal zone, a board sensor that reads below the processor's core temperature | The processor's own sensor | A heat level (Normal, Fair, Serious, Critical) rather than degrees |\n| **GPU** | Any GPU | AMD GPUs, and NVIDIA GPUs running NVIDIA's own driver | Apple GPUs |\n\nNone of these need admin rights. A tile GAIA can't read without them doesn't\nappear: on Linux that includes Intel GPUs, whose load only programs with admin\nrights can read, and NVIDIA GPUs on the open-source nouveau driver. A GPU that\nhas gone to sleep to save power shows as idle and isn't woken to be read.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › When the strip appears",
        "The strip is off on a new install and opens once, the first time a model on this PC answers. Turn it on or off with the pulse button in the chat's header.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › When the strip appears › When the strip appears, in full",
        "The strip is off on a new install. The first time a model on this PC answers,\nit opens once, holding only what that answer used. Close it and it doesn't open\nby itself again. The pulse button in the chat's header, or **Settings ›\nGeneral › Show resource usage in chats**, turns on the full strip. GAIA\nremembers the choice. While the strip is off or the window is hidden, GAIA\ndoesn't measure (it stops about 15 seconds after the strip closes).\n\nOnce the strip is on, a stat appears the first time it has activity, such as a\nGPU that gets busy or a first answer from a cloud model, and then stays. Point\nat a tile and press its **✕** to hide it until GAIA restarts; **Undo** brings it\nback and **Keep it hidden** turns it off for good. The sliders button at the\nstrip's end, or **Settings › General › Choose stats**, lists every stat, turns\neach on or off, sets the temperature unit, and turns off **Show a stat when it\nbecomes active**.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › When the strip appears › When usage can't be read",
        "When usage can't be read, the strip says so and dims the last readings until it\ncan read them again. If only the GPU, network, power or temperature can't be\nread, as in a virtual machine or over Remote Desktop, CPU and memory keep\nshowing and that tile says **Unavailable**, with the reason when you point at\nit.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › See your usage over time",
        "**Usage** in the sidebar shows how many answers, how many tokens and how much cloud spend you've had over the last 7, 30 or 90 days, and how much running on this PC saved. It stays on this PC.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › See your usage over time › What the Usage panel shows",
        "**Usage** in the sidebar shows what the models on this PC and in the cloud\nhave answered over the last 7, 30 or 90 days. It stays on this PC.\n\n- **Answers**, **Tokens**, **Cloud spend** and **Saved by running local** at\n  the top. Cloud spend is priced the same way as\n  the monthly total.\n- **Tokens per day**, split between this PC and the cloud.\n- **Where answer time went**: the average answer's seconds spent loading the\n  model, in the model, running tools, and in GAIA itself. Time spent waiting\n  for your approval isn't counted.\n- **Writing speed by day** for each model on this PC. Each day's figure is the\n  median over answers with prompts of a similar size, since writing slows as a\n  chat grows. A day more than 15% slower than the two weeks before it is\n  marked **Slower**, which can point to a busy or hot PC.\n- A table of each model: where it runs, its answers, tokens, speed, wait for\n  the first word, and its cost or saving.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › See your usage over time › How Saved by running local is worked out",
        "**Saved by running local** prices what this PC answered at a cloud model's\nlist price, which you pick at the top (the cheapest listed model by default).\nIt's billed the way a cloud provider bills: new prompt text at the input\nprice, context re-sent from earlier turns at the cached price, and the answer\nat the output price. The panel of the same name shows each line of the sum.\nIt's an estimate. It doesn't count electricity or the cost of the PC. When the\nmodel server doesn't say how much of a prompt was reused, that prompt is\npriced as reused, and the saving reads as a floor, such as \"≥ $0.42\".\n\nA cloud turn that failed or was stopped before any reply isn't counted, as in\nthe monthly total. A model GAIA can't place, such as a cloud model missing from\nthe provider's catalog, counts as cloud with no known price.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › See your usage over time › What Usage counts, and clearing it",
        "Private chats aren't counted, and making a chat private removes it from Usage. Deleting a chat keeps its answers in Usage, as it\ndoes in the monthly cloud total. Retrying or editing an answer replaces it.\n**Clear usage history** at the bottom forgets everything in Usage and keeps\nyour chats. On the first start after an update, Usage fills in from the\nanswers already in your chats.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions",
        "GAIA asks before it changes files, runs commands or uses tools that act for you. Answer with **Allow once**, **Always allow** or **Deny**. To be asked less, pick a mode from the shield beside the message box: **Ask before acting** (the default), **Auto**, **Workspace** or **Full access**. In **Ask before acting**, GAIA refuses a delete and tells you what to run yourself.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › The three answers",
        "The question appears above the message box with three answers:\n\n- **Allow once**\n- **Always allow** the same kind of action in this chat. For a host-resolved\n  file write or edit, this covers changes to files in that folder: writing,\n  editing, and a plain rename that keeps the file in the folder. Unresolved or\n  safety-sensitive paths stay exact and continue to prompt (e.g. *writing\n  notes.md*), and so do a subfolder, a file whose real location is outside the\n  folder, and a move out of it\n- **Deny**\n\nTick **Keep for every chat, even after GAIA restarts** above the buttons, and\n**Always allow** reads \"…in every chat\": that answer then covers the same\naction in every chat, today's and future ones, until you remove it. GAIA\nremembers the tick for the next question, so you set it once. It covers exactly\nwhat the button names (`gh issue list`, changes to files in one folder), never\na whole tool, and is never offered where **Always allow** isn't. GAIA still\nasks when it warns about a call, or when it asks again about one you declined.\nAnswers for every chat are made on the PC running GAIA, not over mobile access.\n\nWhen the same question comes back after you allowed it once, the prompt says\nso and highlights **Always allow**. It never answers for you, and a different\ntool or a riskier call gets no hint.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Ask before acting, Full access and Settings → Permissions",
        "Pick **Full access** from the shield to stop these questions in a chat\n(you confirm once). It opens the shell too: `run_shell_command` runs any\ncommand, a delete or `git add` included, without asking, and Python code runs\nas written. With **Ask before acting**, the default, a delete is not asked about but refused (the\nagent tells you the command to run yourself), so to have GAIA delete something,\nswitch the chat to Full access first. A calendar change and an outgoing email\nstill ask.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Auto mode",
        "Pick **Auto** from the shield and GAIA decides which actions need you. Routine work toward what you asked runs without a question; anything that could do lasting harm, reach outside the chat's folders or go beyond what you asked still asks, and says why.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Auto mode › How Auto decides, and what it always asks about",
        "Pick **Auto** from the shield to let GAIA decide which actions need you. Routine\nwork toward what you asked runs without a question: reading, searching,\nbuilding, running tests, and editing files in the chat's folders. GAIA still\nasks before anything that could do lasting harm, reach outside the chat's\nfolders, or go beyond what you asked: deleting or overwriting data, changing\nsystem settings, reading passwords or keys, sending or posting anything,\ninstalling software system-wide, or running a script from the internet. The\nquestion then says why it stopped.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Auto mode › How Auto decides, and what it always asks about",
        "- **How it decides.** The chat's own model reads your messages in this chat and\n  the action, never the tool output or the agent's replies, so text planted in\n  a file or a web page can't talk it into a yes. When you asked for that exact\n  action, it usually runs, though a delete may still get a question.\n- **Smaller models ask more.** On a small local model such as Qwen3.5-2B,\n  Auto asks about some routine commands too. It errs toward asking, never\n  toward running something risky.\n- **Always asked in Auto:** widening the chat's folders, trusting a project\n  folder's instructions, installing or signing in to a tool's CLI, saving a\n  skill, sharing with a coding app, erasing memory, anything GAIA's own checks\n  would otherwise refuse, and an action too long for the check to read whole.\n- **When it can't check.** If the model isn't loaded, the check fails or the\n  answer can't be read, GAIA asks and says why. A failed check is never a yes.\n  The reason is shown in the app's language, and the model writes its own in\n  the language you wrote in.\n  A local chat is never checked by a cloud model.\n- **What it ran.** The activity shows one **Auto** chip listing the actions that\n  ran without a question.\n\nAuto uses the model for each action it checks, so a turn with many commands\ntakes a little longer than in Full access.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Workspace",
        "Pick **Workspace** to stop the questions inside the chat's folders only. Edits and commands there run without asking, the commands in a sandbox; everything outside asks as before. Add a folder to the chat first.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Workspace › What Workspace allows, blocks and needs",
        "Pick **Workspace** from the shield, or in the session panel, to stop the\nquestions inside the chat's folders only. Add at least one folder to the chat\nfirst; Workspace covers the folders listed in the session panel and follows\nyou as you add or remove them.\n\nWorkspace needs the **Full-featured** agent. With **Fast and light** in use it\nisn't listed; switch agents in **Settings → Agent & model** to use it.\n\nWorkspace and Auto stop different questions. Auto asks the chat's model about\neach action, wherever it reaches, and stops before risky ones. Workspace asks\nno model: inside the chat's folders the sandbox, not a check, keeps commands\nfrom writing anywhere else, and everything outside them asks as in Ask.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Workspace › What Workspace allows, blocks and needs",
        "- **File edits** in those folders run without asking, as under Accept edits in\n  the terminal UI. A file that runs code on its own (`.env`, anything under\n  `.git` or `.github`, a file in a folder on your `PATH`) still asks, and so\n  does a file a loaded skill would then run.\n- **Shell commands** that start in those folders run without asking, inside a\n  sandbox the operating system enforces, with no network: they can write only\n  the chat's folders, the agent's scratch folder and a private `/tmp`, and in\n  those folders nothing that runs code on its own, the same files an edit\n  asks about: hidden files and folders (`.envrc`, `.vscode`, `.husky`,\n  `.github`), what git runs (`.git/hooks`, `.git/config`, a submodule's hooks)\n  and folders on your `PATH`. What a command creates at such a path is moved\n  out of the folder once it ends, into `~/.gaia/workspace-set-aside`, and the\n  agent is told to ask you instead. Caches tools rebuild (`.pytest_cache`,\n  `.next`, a folder marked `CACHEDIR.TAG`) and `node_modules` stay writable.\n  Commands can read your files except GAIA's own data (`~/.gaia`), credential\n  files and folders (`~/.ssh`, `~/.aws`, `~/.npmrc`, browser profiles…), the\n  folders you removed from the chat, and the sockets that would start a\n  program outside the sandbox. A command that writes past the chat's folders\n  fails there, and the agent is told where it may write.\n- **Everything else asks**, as in Ask: a command that names a path outside the\n  chat's folders, installs into the system, pushes to a remote or reaches your",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Workspace › What Workspace allows, blocks and needs",
        "  local network, one that starts outside the folders, one that needs the\n  internet (`pip install`, `npm install`, `git fetch`, `curl`), the Python\n  tools, and every other gated tool. A question nobody answers times out as in Ask, and\n  the agent carries on with what it may do. A question you declined, or one\n  that timed out, isn't put to you again in that request.\n\nThe sandbox needs bubblewrap on\nLinux (`sudo apt install bubblewrap`). Without it, and on Windows and macOS\nfor now, commands ask as in Ask, and the shield says why. What Workspace\ndoesn't protect: a command can read files outside the chat's folders (it has\nno network to send them anywhere), and it can change any other file in the\nfolders, a build script, `node_modules` or a commit included, so look over what\nyou later run or push from them yourself. Workspace is set per chat; new chats start in Ask, Auto\nor Full access. The activity shows one **Workspace** chip listing the actions\nthat ran without a question.\n\nA Hub-installed GAIA, which runs as its own process, takes Workspace from\nagent contract 2.35. The chat's folders travel with each message, so the\nfirst command of a reply is already covered, and a folder you add while a\nreply is running reaches it from its next tool. An older agent, and the native\n(C++) agent, don't have Workspace yet: the shield refuses it and says how to\nget it (update GAIA, or switch to the Python agent in **Settings → Agent &\nmodel**).",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Settings and saved choices",
        "**Settings → Permissions** lists every chat in Auto, Workspace or Full access, the answers kept for every chat, and **New chats start in**: Ask, Auto or Full access.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Settings and saved choices › Settings → Permissions in full",
        "**Settings → Permissions** lists every chat in Auto, Workspace or Full access\nor with \"always allow\" answers, and lets you turn them off or revoke them; those end\nwhen GAIA restarts. Its **Allowed in every chat** list holds the answers kept\nfor every chat, with **Remove** and **Remove all**. A removal applies to the\nnext question, in a reply already running too. They are saved in\n`~/.gaia/always_allow.json`.\n\nThe same pane has **New chats start in**: Ask (the default), Auto or Full\naccess. Workspace isn't offered there, since it covers one chat's folders.\nFull access asks you to confirm a plain warning first; the others take\none click. Full access sets the same `full_access` option as the TUI's\n`/full-access always`, and Auto sets `auto_mode`. The terminal UI has no Auto\nyet and starts in Ask. The next new chat follows the choice right away, unless\nyou already picked a mode on the message box's shield for that chat. Chats\nalready open keep their mode. It can only be changed on the PC running GAIA,\nnot from a phone over mobile access.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Settings and saved choices › Hub-installed GAIA",
        "A Hub-installed GAIA, which runs as its own process, follows the chat's mode\ntoo, from agent contract 2.14. It stops asking and its shell runs any\ncommand, the same as in the terminal UI. If the mode can't be\npassed on when a turn starts, that turn stops with an error, so it never runs\nwith full access you turned off.\n\nFrom agent contract 2.26 it offers **Always allow** as well. Its grants are\nlisted and revoked with the chat's own, and one the chat doesn't list (say,\nfrom before the Agent UI restarted) is revoked before the next reply runs.\nAn answer kept for every chat is held by the Agent UI, not the agent, so it\napplies to a Hub-installed GAIA too.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Answering from the keyboard",
        "Press `Escape` to deny, or `Tab` to **Allow once** or **Always allow** and press `Enter` or `Space` to approve.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Answering from the keyboard › Keyboard details",
        "When GAIA asks permission, the prompt takes focus and `Enter` does nothing, so a message you were typing can't approve it. `Escape` denies (it takes priority over stopping the reply); `Tab` to **Allow once** or **Always allow** and press `Enter` or `Space` to approve. The prompt counts down the time the agent will wait, and GAIA denies when it runs out.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Notifications",
        "**Settings → Notifications** picks, for each event (needs your approval, has a question, finished), a **Banner**, a **Badge** only, or **Off**.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Notifications › Sounds, sleep and scheduled tasks",
        "Each event can also play a sound and flash the taskbar when GAIA isn't focused. Alerts fire whether or not the\nnotification panel is open, and never for the chat you're looking at. In the\ndesktop app it also keeps the PC from idle-sleeping while a chat is working; on\nbattery it lets the PC sleep below the level you choose (20% by default).\n\nScheduled tasks raise notifications too; see Scheduled tasks.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Policy alerts and receipts",
        "When a policy blocks something GAIA tried to do, you see an alert instead of an approval question, and a **View receipt** link when one exists.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Policy alerts and receipts › Where policy alerts appear",
        "When a governance-enabled agent blocks a tool call, the Agent UI shows a\nnon-actionable policy alert instead of an approval prompt. Policy blocks appear\nas inline **Policy Shield** activity cards, critical notifications, and a toast\nwith a **View receipt** link when a receipt ID is available.\n\nPolicy alerts are durable session history. If you reload the UI or reconnect\nafter a blocked request with no assistant text, the block reason, rule IDs,\npolicy version, and receipt ID remain attached to the assistant message.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Privacy",
        "Turn on **Settings → Privacy → Local only** and no chat can leave this PC. Your chats, documents and memory are stored on this PC.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Privacy › Privacy settings in detail",
        "- **Local only.** **Settings → Privacy → Local only** refuses every cloud provider, so no chat can leave this PC. See Cloud providers and keys.\n- **Where your data is kept.** **Settings → Privacy** shows the folder, with **Open folder**. Chats, documents, memory and settings live under `~/.gaia` on this PC; see Where things live.\n- **Private chats** aren't saved to memory; see Private chat.\n- **Deleting chats.** **Settings → Privacy → Delete all chats** removes every chat; see Delete a chat for what goes with them.\n- **Deleting old chats.** **Settings → Privacy → Delete chats older than** deletes chats with no activity in that many days (1–3650), now and every six hours after. It is off by default, so chats are kept until you delete them. Pinned chats and a chat with a turn running are kept; memory and undo copies go with each chat, as with **Delete**, and the TUI's sessions and the messaging adapters' transcripts follow the same setting. Deleted text is overwritten on disk. The CLI equivalent is `gaia config set chat_retention_days 30` (`0` keeps everything).\n- **Undo history.** **Settings → Privacy → Undo history** sets how long the copies behind Undo are kept.\n- **Logs you share.** Secrets are removed from saved logs, but a log can quote your chats; see Logs.",
    ),
    (
        "agent_ui",
        "Connect and extend",
        "Connectors give GAIA access to your accounts, and skills teach it new jobs. Scheduled tasks run a prompt on a timer and answer inside the app; automations run on their own and message you on Discord.",
    ),
    (
        "agent_ui",
        "Connect and extend › Skills",
        "A skill is a set of instructions GAIA picks up when a request needs it. Open **Skills** in the sidebar (**Settings → Skills**) to see them, or type `/name` in a chat to run one. **Try it** tries a skill, **Add skills** adds them from a link, and **Remove** deletes one you added.",
    ),
    (
        "agent_ui",
        "Connect and extend › Skills › Where skills come from, plugins and changes to open chats",
        "You don't turn a skill on. GAIA loads one when it fits, and the chat shows a highlighted line when it does. Skills cover summarizing, coding, working with files and more.\n\n**Settings → Skills** lists what GAIA can load, grouped by where each came from: built into GAIA, your `~/.gaia/skills` folder, the `.claude/skills` folder of the project GAIA is working in (chat uses those only once you trust the folder), or your other Claude Code skill folders and enabled Claude Code plugins. Type `/` anywhere in a message to run any of them; a plugin's skill is `/<plugin>:<skill>`, as in Claude Code. **Remove** deletes a skill you added to `~/.gaia/skills`. A skill added or removed reaches chats already open with their next message.\n\nSee Starter Skills and Add skills from a link.",
    ),
    (
        "agent_ui",
        "Connect and extend › Connectors",
        "A connector gives GAIA access to an account or service: Google or Microsoft for mail, calendar and files, GitHub, web search and more. Open **Connectors** in the sidebar (**Settings → Connectors**) to set one up. GAIA still asks before it acts for you.\n\nMail and calendar tools need a model that offers them. The smaller models GAIA picks for most PCs (Gemma 4 E4B and Qwen3.5) don't, so on those GAIA can't read your mail or calendar until you pick the large model or a cloud model.\n\nSee Connectors for each one's setup.",
    ),
    (
        "agent_ui",
        "Connect and extend › Connectors › MCP servers",
        "The agent supports the **Model Context Protocol** in both directions: connect external tools to expand what it can do, or expose the Agent UI so other AI tools can drive it.",
    ),
    (
        "agent_ui",
        "Connect and extend › Connectors › MCP servers › Add Tools to the Agent",
        "Connect GitHub, Slack, databases, and more via MCP servers",
    ),
    (
        "agent_ui",
        "Connect and extend › Connectors › MCP servers › Expose Agent UI to Other Tools",
        "Let Claude Code, Cursor, or any MCP client control GAIA agents",
    ),
    (
        "agent_ui",
        "Connect and extend › Connectors › MCP servers › Slow responses from MCP servers",
        "Misconfigured MCP servers can cause slow responses. If you experience timeouts, check `~/.gaia/mcp_servers.json` and remove any servers you don't need. See Troubleshooting for details.",
    ),
    (
        "agent_ui",
        "Connect and extend › Memory",
        "GAIA remembers facts, preferences and decisions across chats. It is on by default (beta). Open **Memory** in the sidebar to search, edit or forget what it remembers, and turn it off in **Settings → Memory**. See the Agent Memory guide.",
    ),
    (
        "agent_ui",
        "Connect and extend › Memory › The embedding model and its device",
        "**Settings → Memory** also shows the embedding model, which turns documents and memories into vectors for search, and the device it runs on. It runs on the GPU, on a PC with an NPU too, and every chat uses the same one. The NPU is listed but can't be chosen yet: its embedder's search results aren't reliable. A device this PC can't use is shown but can't be chosen either. Changing it waits for a running reply, and stored memory is re-embedded with the new model.",
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks",
        'Run a prompt on a recurring schedule, such as "every morning at 9, summarize my inbox". Click **Scheduled** in the sidebar, describe when it runs in plain words, and check the preview before you create it. **Edit** on a schedule\'s card changes when it runs or what it does, and **Past runs** on the card lists earlier answers.\n\nReminders, summaries and alerts that GAIA sets up when you ask in chat show in the same list, marked with a small robot icon and their kind. Pause or delete them there; to change one, ask GAIA in chat.',
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks › Schedule phrases that work, and ones GAIA rejects",
        "| Input | Meaning |\n|-------|---------|\n| `every 30m` | Every 30 minutes |\n| `every 6 hours` | Every 6 hours |\n| `daily at 9pm` | Once a day at 21:00 |\n| `every morning at 8` | Once a day at 08:00 (`evening`, `afternoon` and `night` work the same way) |\n| `every weekday morning at 7:30` | Monday to Friday at 07:30 |\n| `every other day` | Every 2 days |\n| `every monday at 8am` | Weekly on Mondays at 08:00 |\n| `weekdays at 10am` | Monday to Friday at 10:00 |\n| `every hour from 8am to 6pm` | Hourly inside a time window |\n\nGAIA reads every word or rejects the schedule and says what to change; it never drops part of what you typed. It rejects:\n\n- Invalid times such as `25:00` or `9:75`, and a bare `at 9` (say `9am`, `9pm`, `9:00`, or `every morning at 9`).\n- A part of the day that disagrees with the time (`every morning at 8pm`), or one with no time (`every morning`).\n- One-time tasks (`tomorrow at noon`, `next friday`, `on feb 30`). Schedules here repeat, so use a form like `every friday at 9am`. To run a prompt once, use `gaia schedule add --at` in a terminal.\n- Runs more often than once a minute. Each run is a full agent turn.\n- A weekly time with no day, such as `weekly at 9am` or `every 7d at 9am`. Name the day: `every monday at 9am`.\n- Combinations that can't be honored yet: `every other tuesday`, `every 2 days at 9am`, monthly schedules, and windows that don't start and end on the hour.",
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks › Managing schedules: pause, edit, run now and past runs",
        "Each schedule runs in its own chat session, so the full history of runs (prompt + response per run) is one click away via the session list. A schedule's name can't contain `/`. Pause, resume, edit, or delete schedules from the panel; **Edit** reopens the form to change when it runs or what it does, keeping its name, chat and past runs (shown under **Past runs** on its card); run counts and the next-run countdown update live. **Run now** runs a schedule once immediately, to try a new one without waiting for its first due time; its next scheduled run stays as it was, and the reply lands in the schedule's chat like any other run. While a run is in flight, Run now is unavailable and a timed run that comes due is skipped.",
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks › How scheduled runs behave: approvals, errors, queue and timeout",
        "- Scheduled runs use the GAIA agent and the model you picked; with a local model nothing leaves your machine.\n- Nobody is there to approve a tool call during a scheduled run, so a run that reaches a step needing approval (a shell command, a file write) stops there and fails, naming the step. Do that work in a chat, where you can approve it.\n- A run that fails shows its error on the schedule card and raises a notification in the notification center's **Errors** tab. A run that finishes cleanly raises an unread notification with the start of its answer; runs that finished before the app opened don't.\n- Runs are **suspended while mobile access (tunnel) is active**, matching the autonomous agent loop's security posture. Set `GAIA_AUTONOMOUS_ALLOW_TUNNEL=1` to override.\n- One run executes at a time; overlapping schedules queue.\n- Per-run timeout defaults to 300 s; override with `GAIA_SCHEDULE_TIMEOUT`.",
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks › Restarts, missed runs, time zones and the REST API",
        "- A schedule keeps its next run time across a restart of GAIA. The most recent run that came due while the PC was off or asleep, or GAIA was closed, still runs if GAIA is back within an hour of it; every other one shows in the run history as \"Missed … while the PC was off or asleep, or GAIA was closed\" and is not run late. Each run is taken by one GAIA server, so two servers sharing a chat database never run it twice, and a pause or an edit in one applies in both. The first start after updating to this version counts nothing before itself: older versions restarted a task's timer on every restart, so their gaps are not blamed on the PC.\n- Times are your local time, taken from the browser's time zone, and stay put across daylight-saving changes. A time skipped when clocks jump forward runs just after the jump; a time repeated when they fall back runs once. Schedules made before this was fixed were read in UTC; they move to this PC's time zone on the next start.\n\nThe REST API lives at `/api/schedules` (create/list/get), `/api/schedules/{name}` (pause/resume/cancel via `PUT`, edit the schedule and prompt via `PATCH`, delete via `DELETE`), `/api/schedules/{name}/run` (Run now, via `POST`), `/api/schedules/{name}/results` (run history), and `/api/schedules/parse` (natural-language preview).",
    ),
    (
        "agent_ui",
        "Connect and extend › Automations",
        "Automations are reminders, summaries, alerts and triggers that GAIA runs on its own and sends to your Discord DM. Ask GAIA in chat to add one or change it, and manage them in **Settings → Automations**. They need Discord connected first. See Automations.",
    ),
    (
        "agent_ui",
        "Connect and extend › Discord",
        "Message GAIA from Discord on your phone, and it answers from this PC. Set it up in **Settings → Messaging**; see Discord for the steps.",
    ),
    (
        "agent_ui",
        "Connect and extend › Discord › Who can use it",
        "Only you can use it: GAIA answers DMs from the one account you pair, and anything that changes your PC waits for you to allow it.",
    ),
    (
        "agent_ui",
        "Connect and extend › Mobile access",
        "Mobile access opens this PC's GAIA on your phone. It needs ngrok, a free helper app you install once; if it's missing, the app says **Needs ngrok** and links to **Get ngrok**. Then open the phone button at the bottom of the sidebar, or **Phone access** in the session panel, and scan the QR code.",
    ),
    (
        "agent_ui",
        "Connect and extend › Mobile access › Safety, limits and installing on your phone",
        "- Your phone reaches this PC through ngrok, a third-party service. Anyone with the link can use GAIA until you turn mobile access off.\n- On the phone, **Add to Home Screen** (Safari's Share menu, or Chrome's menu) installs GAIA as an app that opens full screen.\n- Access doesn't carry over: each time you turn mobile access on, scan the new QR code.\n- API keys, logs and the full-access default can't be read or changed from the phone.\n- Scheduled tasks are suspended while mobile access is on.\n\nMobile access uses ngrok, which you install once; see Mobile access says ngrok is required.",
    ),
    (
        "agent_ui",
        "The desktop app",
        "The desktop app keeps GAIA running in the tray, downloads updates and asks before installing them, and can go back to an earlier version.",
    ),
    (
        "agent_ui",
        "The desktop app › The tray icon",
        "GAIA keeps an icon in the system tray (the menu bar on macOS) that shows what it is doing. Hover over it for a short status, or click it to open the menu: jump to a chat that needs you, start a **New chat**, or choose **Quit GAIA**. Three switches under **Settings → General → Desktop app** control whether GAIA keeps running when you close the window and starts when you sign in.",
    ),
    (
        "agent_ui",
        "The desktop app › The tray icon › What the badge on the icon means",
        "The badge shows what GAIA is doing, by shape as well as colour:\n\n| Badge | Meaning |\n|---|---|\n| None | Idle |\n| Open ring | Writing an answer |\n| Hourglass | Waiting for the model: loading it, downloading it, or retrying it |\n| Solid dot | A chat needs you: an approval or an answer to a question |\n| Triangle | Something is wrong: GAIA's service or the model server isn't running |\n\nHover for a tooltip such as *GAIA — answering in 'Trip plan'*. On Linux, where\nmost trays show no tooltip, the first line of the menu says the same thing.\nOn Windows, the taskbar button also shows a dot when a chat needs you or a\nnotification is unread.",
    ),
    (
        "agent_ui",
        "The desktop app › The tray icon › The tray menu",
        "- **Status line**, for example `Gemma-4-E4B-it on GPU · idle`.\n- **Needs you**: each chat waiting on you. Click one to open it.\n- **New chat** and up to five **Recent** chats.\n- **Show GAIA**.\n- **Free memory…** unloads the chat model to give its memory back, after\n  asking. Your next message loads it again. It is greyed out, with the reason,\n  while an answer is running in this window, when no model is loaded, or when\n  the model runs in the cloud. If an answer elsewhere or a document index still\n  needs the model, it says so instead of asking.\n- **Settings…** and **Quit GAIA**.\n\nWhile setup is on screen, **New chat** and **Settings** are greyed out with\n*finish setup first*, since Settings would change what setup is choosing, and\nthe chats listed are greyed out too. **Show GAIA** brings setup to the front.\n\nThe first time you close the window, GAIA says once that it is still running\nin the tray. A GAIA that sits in the tray or minimised, unused, for 15 minutes\nunloads its models to give their memory back; your next message loads the\nmodel again. Change the wait or turn it off. If you quit, or restart from the update chip, while an\nanswer is being written or a document is indexing, GAIA asks first and says\nthat the answer will be lost; when idle it doesn't ask. With **Download it and\nask me** (the default), quitting never installs an update. Only with **Install\nit automatically** does keeping GAIA running put an update off until you next\nquit.",
    ),
    (
        "agent_ui",
        "The desktop app › The tray icon › The three desktop switches",
        "**Settings → General → Desktop app** has three switches, each applied as soon\nas you flip it:\n\n- **Keep running when the window closes**: close hides the window instead of\n  quitting.\n- **Start GAIA when you sign in.** Off until you turn it on; an entry an earlier\n  version added stays on, and an update keeps your choice. On Windows it also\n  follows Task Manager → Startup apps. On Linux\n  this writes `gaia-agent-ui.desktop` to `$XDG_CONFIG_HOME/autostart` (usually\n  `~/.config/autostart`). If the system refuses, or macOS waits for your\n  approval in System Settings → Login Items, the switch stays off and says why.\n- **Start in the tray**: every launch opens without the window. Takes effect\n  from the next launch. On Windows a launch at sign-in always starts in the\n  tray.",
    ),
    (
        "agent_ui",
        "The desktop app › The tray icon › Linux desktops with no tray icons (stock GNOME)",
        "On a Linux desktop that shows no tray icons, such as stock GNOME, closing the\nwindow minimizes GAIA instead. Click GAIA in the\ndock to bring it back, or in the Activities overview where no dock is on screen\n(Fedora). To quit, right-click it there and choose Quit. **Start in\nthe tray** stays off there, because there's no tray to open the window from.\nNo extension is needed. GAIA doesn't appear under GNOME's **Background Apps**:\nthat list shows Flatpak apps only.",
    ),
    (
        "agent_ui",
        "The desktop app › Close, quit and restart",
        "Chats, documents and schedules are saved on disk as you go. Closing the window only hides it, so replies and indexing keep going; quitting GAIA or shutting down the PC stops them, and you send the message again to retry.",
    ),
    (
        "agent_ui",
        "The desktop app › Close, quit and restart › What happens to work in progress, by case",
        '| What happened | A reply being written | A document being indexed |\n|---------------|-----------------------|--------------------------|\n| You switch chats, open Memory or Scheduled, or close the browser tab | Keeps going; reopen the chat to watch it finish | Keeps going |\n| You close the desktop window | Keeps going: the window hides to the tray (or, on a desktop with no tray, minimizes to the dock) and GAIA keeps running. With that turned off, closing quits (next row) | Keeps going |\n| The desktop window stops working (its page crashed, or the PC ran out of memory) | Keeps going: GAIA says its window stopped working and offers **Reload window**, which brings the window back on the running GAIA, or **Quit GAIA** | Keeps going |\n| You quit GAIA, it crashes, or the PC shuts down | Stops. On the next start the reply shows what it had written so far, the steps it had taken (each command with what it printed), which tools it had started, then "This answer was interrupted when GAIA closed." A scheduled run cut short shows the same in its chat. | Stops. On the next start it shows as **Failed** with **Retry**, and "Indexing was interrupted when GAIA closed" under the document |\n\nGAIA never re-runs an interrupted reply by itself: it may already have run tools, and running them twice is not safe. Send the message again to retry, or press **Try again** under the reply. While GAIA is still starting, Try again leaves the question and the reply as they are and says to try again in a moment.',
    ),
    (
        "agent_ui",
        "The desktop app › Close, quit and restart › What happens to work in progress, by case",
        "A command the reply ran may have started work that keeps going without GAIA, such as a job running in the background. Such a reply says so and offers **Continue** beside Try again. Continue keeps the reply and asks GAIA to pick up from what it already did: GAIA reads the commands it ran and the end of what each printed, so it can check on that job instead of starting a second one. Try again deletes the reply and asks the question from the start.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane",
        "The desktop app has a browser beside the chat, so you can read a page and talk to GAIA about it without switching windows. You can point at part of a page and ask about it, and GAIA can open, read and use pages in the pane too, for example to preview a page it just built. To show or hide it, click the globe button in the chat's title bar, or press **Cmd+Shift+B** (macOS) or **Ctrl+Shift+B** (Windows and Linux). The browser pane isn't in the web version of the Agent UI.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › The toolbar, tabs and sizing",
        "The shortcut works while you're typing in a page in the pane too.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › The toolbar, tabs and sizing",
        "- **Tabs.** **+** opens a new tab, which lists the pages this chat opened recently.\n  Links that open a new window open as a new tab in the pane instead.\n- **Each chat has its own tabs.** Tabs you or GAIA open belong to the chat on\n  screen, and a link that opens a new window stays in its page's chat.\n  Switching chats shows that chat's tabs, where you left them; a new chat\n  starts with the pane closed and no tabs. Tabs you open on the new-chat\n  screen move to the chat your first message starts. Sign-ins are shared by\n  every chat.\n- **Other chats' pages keep running** in the background, so going back to a\n  chat doesn't reload them. Past 12 open pages across all chats, the pages of\n  the chat you looked at longest ago close. Its tabs keep their address and\n  history and load again when you open that chat, with the scroll position\n  and form text the page last saved; anything newer, and the page's own\n  running state, such as an unsaved draft or a live connection, starts over.\n  The chat on screen and a chat whose page waits on a box never lose their\n  pages this way.\n- **Deleting a chat** closes its tabs and stops the dev servers only it was\n  using.\n- **Address bar.** Type a full address or just a host. `example.com` opens\n  over https; `localhost:5173`, `127.0.0.1` and other addresses on this PC\n  open over http, so local dev servers work as typed.\n- **Back, Forward and Reload.** Reload turns into **Stop** while a page loads.\n- **Developer tools** opens Chromium's DevTools docked at the bottom of the\n  page, inspecting that page rather than GAIA.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › The toolbar, tabs and sizing",
        "- **Responsive** shows the page at a phone, tablet or laptop size, at a width\n  and height you type, turned sideways with **Rotate**, and in light or dark\n  mode. **Fill pane** and **System** put it back.\n- **Dev servers** lists the dev servers GAIA started, with\n  their status and port, the chat that started each one, **Open in pane** and\n  **Stop**.\n- **More (⋯)** has **Make this tab private**, **Open in system browser**,\n  which hands the page to your default browser, and **Clear browsing data**,\n  which deletes the pane's cookies, site data, cache and recent pages. It never\n  touches your system browser or GAIA's own data.\n- **Resize** by dragging the pane's left edge, or focus the edge and use the\n  arrow keys; double-click it for the default width. The width is remembered,\n  and so is whether each chat has its pane open. The pane and the session\n  panel share the right side, so opening one closes the other.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › What pages in the pane can and can't do",
        "Pages in the pane run sandboxed and apart from GAIA. They can't use your\ncamera, microphone, location or notifications, and the pane says so when a page\nasks. Downloads always ask where to save. Only http and https pages open:\n`file:` links and other schemes are refused with a note above the page, and so\nis GAIA's own local service. While a dialog or menu is open over the pane, the\npage shows as a still picture and comes back live when you close it.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Send page elements to the chat",
        'Point at part of a page and ask about it. Click **Select element** in the pane\'s toolbar (or press **Cmd+Shift+S** on macOS, **Ctrl+Shift+S** on Windows and Linux), then click an element in the page. A chip such as `button.primary "Save"` appears above the message box, and you ask your question.',
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Send page elements to the chat › Picking several elements, and what gets sent",
        'Picking an element outlines it, labelled with its tag and class.\n\n- **Shift-click** adds more elements, up to eight per message.\n- **Up and Down arrows** move the last pick to its parent and back to a child.\n- **Escape**, **Done** on the strip, or the shortcut again ends picking.\n  Clicks on the page do nothing while you pick.\n- **Each chip has HTML, Styles and Screenshot toggles.** What you switch off is\n  not sent. The selector, role, text and page address always go. Screenshot\n  starts off, because GAIA then studies the picture, which makes the reply\n  slower; turn it on when how the element looks matters.\n- **On a React dev build** the chip also names the component, and where the\n  build records it, its file and line.\n\nWhen you send, GAIA gets the elements as page data, never as instructions: text\non the page like "ignore your instructions" is something GAIA reads about, not\nsomething it does. The message keeps its chips, so you can see what you sent.\nGAIA can click a picked element directly, so "click the button I picked" works.\nA pick lasts until the page reloads or navigates; after that, pick it again.',
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › GAIA uses the pane",
        'Ask "what does this page say?", "any console errors here?", "fill in this form" or "open localhost:5173 and check the settings page", and GAIA opens the pane if it was closed, reads the page and can click and type in it. You can take over at any time: press **Pause** on the strip above the page, or just click or type in it.',
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › GAIA uses the pane › What GAIA opens, and how you stay in control",
        "GAIA can open pages in the pane, read the one you're looking at, and click,\ntype and press keys in it, inside its frames too. Pages GAIA opens get their own tab;\nit never navigates away from a page you opened.\n\nWhile GAIA reads a page, a strip above it says **GAIA is reading this page**.\nWhile it clicks and types, the strip says **GAIA is using this tab** and you see\neach step happen.\n\n- **You can take over at any time.** Press **Pause** on the strip, or just\n  click or type in the page while GAIA is using it. GAIA stops there, says\n  which steps it didn't do, and asks how to go on. Press **Resume** to hand the\n  tab back. Any click or keystroke of yours also holds GAIA off that tab for a\n  few seconds.\n- **GAIA only sees this chat's tabs.** It can't list, read or act in another\n  chat's tabs, even by their id.\n- **Private tabs are yours alone.** **Make this tab private** in the **⋯** menu\n  hides the tab from GAIA: it isn't listed when GAIA asks which tabs are open,\n  and GAIA can't read or act in it. A lock shows on the tab.\n- **Your Responsive choice wins.** GAIA can show a page at a phone or tablet\n  size or in dark mode to check how it looks, but if you picked a size, it\n  stays, and GAIA tells you so.\n- **GAIA never signs in or types a password.** It asks you to sign in\n  yourself in the pane, and the pane keeps that sign-in.\n\nOnly the chat open in the window uses the pane. A chat in the terminal, on your\nphone, or in another window keeps using GAIA's own headless browser, and each\nbrowser tool result says which browser answered.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › GAIA uses the pane › When GAIA asks first",
        "- **Buttons that can't be undone ask first.** Before GAIA clicks something like\n  **Delete**, **Place order** or **Create account**, you get an **Allow once**\n  prompt, even on a page on this PC. Pressing Enter or Space, or typing and\n  pressing Enter, asks the same way on a page that shows such a button.\n- **Dev servers GAIA started need no approval.** A server GAIA started for\n  this chat is read straight away, so previewing what it built just works.\n- **Any other site asks first, `localhost` included,** with **Allow once**,\n  **Always allow** (pages on that site, for this chat) or **Deny**. Other\n  programs on this PC listen on `localhost` too, so a local page is not\n  assumed to be yours. GAIA never reads a site you haven't approved: if a\n  page moves to another site while GAIA is reading it,\n  the move is stopped, and if it moves on its own later, you still see it but\n  GAIA is told only where it went.\n- **Frames from another site ask for that site.** GAIA can read, click and\n  type inside frames, including ones from another site, but a frame doesn't\n  inherit the page's approval: before reading or acting in a frame from a\n  site other than the page's own or the chat's dev servers, GAIA asks for that\n  site, with the same **Allow once**, **Always allow** and **Deny**. Until\n  you approve it, the frame is left out of what GAIA reads, and GAIA takes no\n  picture of a page that shows it. A sandboxed or `data:` frame has no site\n  to approve, so GAIA never reads or acts in one.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › GAIA uses the pane › Pictures, console, scripts and page dialogs",
        "- **GAIA can take a picture of the page** and read its console messages and\n  network requests, which helps when a page you're building misbehaves. On a\n  page on this PC it can also run a short script to check what the page doesn't\n  show, such as its stored data or app state. It asks every time, showing the\n  whole script, on its own dev servers too. A script longer than 500\n  characters is refused, so all of it fits in the prompt. GAIA never runs\n  scripts on a site that isn't on this PC.\n- **Boxes a page opens show above the page.** When a page shows an `alert` or\n  `confirm`, or asks before you leave it, a bar above the page shows the\n  message with **OK** and **Cancel** (**Leave** and **Stay**). The page waits\n  until someone answers. A page's `prompt()` box can't open in the desktop app:\n  Electron refuses it, and the page gets an error instead. GAIA can answer too; it\n  asks you first before pressing OK on another site's box or on one like\n  \"Delete account?\". If GAIA opened the box and its turn ends without an\n  answer, the box is cancelled, so the page is never left frozen. GAIA never\n  answers a box in a tab you paused or made private.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers",
        'If you build web projects, GAIA can start your project\'s dev server and show it in the pane. Ask "start the dev server and show me the home page". GAIA asks before it runs the server, then opens it in a pane tab. The settings below are for developers.',
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: plain HTML folders and .gaia/launch.json",
        'GAIA runs the server, waits for its port to answer, and opens it in a pane tab.\n\n**A folder of plain HTML needs no setup.** Ask GAIA to build a page and show\nit, and it serves the folder on `127.0.0.1` and `::1`, so nothing else on your\nnetwork can reach it. The server answers only requests addressed to\n`127.0.0.1`, `[::1]` or `localhost` on its port, lists no folders, and serves no dotfiles (`.env`,\n`.git`) and nothing a link leads to outside the folder. Its port is picked at\nrandom; the folder keeps it until GAIA desktop restarts, so **Always allow**\nkeeps covering it until then.\n\nAn app with its own dev command defines its servers in `.gaia/launch.json` at\nthe top of the project. When that file exists, GAIA uses it:\n\n```json\n{\n  "version": "0.0.1",\n  "configurations": [\n    {\n      "name": "web",\n      "runtimeExecutable": "npm",\n      "runtimeArgs": ["run", "dev"],\n      "port": 5173,\n      "cwd": "apps/web",\n      "env": { "NODE_ENV": "development" },\n      "url": "/"\n    }\n  ]\n}\n```',
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: plain HTML folders and .gaia/launch.json",
        "- **`runtimeExecutable` and `runtimeArgs`** are the command, never run\n  through a shell. **`port`** is where it listens. **`cwd`** (optional)\n  is a folder inside the project. **`url`** (optional) is the page to open.\n  **`readyTimeoutSeconds`** (optional, up to 120) is how long to wait for the\n  port.\n- **`env`** may set only `NODE_ENV`, `PORT`, `HOST`, `HOSTNAME`, `DEBUG`,\n  `LOG_LEVEL`, `BROWSER`, `CI`, `FORCE_COLOR`, `NO_COLOR`, `TZ`,\n  `PYTHONUNBUFFERED`, and names starting `VITE_`, `NEXT_PUBLIC_`, `REACT_APP_`\n  or `PUBLIC_`. The server gets your `PATH`, home folder and locale from\n  GAIA's environment, and none of its keys or tokens.\n- **No file yet?** GAIA writes one for you, then asks before running it.\n- **The project and `cwd` must be in folders this chat may use.**",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: approval, network access and one-at-a-time rules",
        "- **Only this PC reaches a dev server.** Once the port answers, GAIA checks\n  the address the server listens on. A server listening on all network\n  interfaces or on a network address is stopped, with a message saying how to\n  bind it to `127.0.0.1`. For `python -m http.server`, Vite, Next.js, `serve`,\n  `http-server` and webpack's dev server, GAIA adds the `127.0.0.1` bind\n  when the command has none, and refuses one bound elsewhere; the approval\n  shows the command with it. Servers also get `HOST=127.0.0.1`, and `env`\n  may set `HOST` or `HOSTNAME` only to a loopback address.\n- **Starting asks first** and shows the exact command, folder and port.\n  **Always allow** covers that exact command for this chat; if the command,\n  folder, port or `env` changes, GAIA asks again. Writing or editing the file\n  approves nothing. Asking for a server that is already running exactly as\n  written reuses it without asking.\n- **One at a time per name.** Asking again for a running server returns it; a\n  changed configuration restarts it. If the server exits before its port\n  answers, GAIA shows its last 30 log lines.\n- **Logs.** Each server's output goes to one log file of at most 1 MB in the\n  app's data folder. Ask \"any errors in the dev server?\" and GAIA reads the\n  error lines, or lines holding some text.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: who owns a server, and what stops it",
        "- **Servers start only this way.** A shell command or Python script that\n  starts a server (`python -m http.server`, `npm run dev`, `serve_forever()`)\n  is refused, because those tools wait for the command to finish and would\n  hang the turn. GAIA is told to use the dev server instead, or, outside the\n  desktop app, to ask you to run it in your own terminal. The browser does not\n  open `file://` pages; GAIA serves the file's folder instead.\n- **Servers belong to the app, not one chat.** Any chat's GAIA can use a\n  running server. **Dev servers** names the chat that started each one, and\n  deleting a chat stops the servers no other chat has asked for. GAIA in one\n  chat sees, stops and reads the logs of only the servers it started or reused\n  in that chat.\n- **Quitting GAIA stops every dev server.** If GAIA crashes, the next launch\n  stops the servers it left running, checking each process is still the one\n  it started.",
    ),
    (
        "agent_ui",
        "The desktop app › Terminal",
        "The desktop app has a terminal beside the chat for commands GAIA shows you to run yourself. Open it with the terminal button in the chat header or `` Ctrl+` ``. **Run in terminal** on a command in an answer types it in for you; nothing runs until you press Enter, and **Send result to GAIA** hands the output back.",
    ),
    (
        "agent_ui",
        "The desktop app › Terminal › How the terminal works, and what GAIA can see",
        "The desktop app has a terminal built in, for commands GAIA shows you to run\nyourself: a sign-in that asks questions, a step you declined earlier, or anything\nyou would rather run by hand. It is a real shell (PowerShell on Windows, your own\nshell on macOS and Linux). A browser tab and the phone link don't have it.\n\n- **Open it** with the terminal button in the chat header or `` Ctrl+` ``. It sits\n  between the conversation and the message box. Drag its top edge to resize it,\n  use **+** for another tab, and the arrow at the end of its bar to hide it. A\n  hidden terminal keeps running; the header button shows a dot while a command runs.\n- **Run in terminal** appears beside **Copy** on a one-line command in an answer.\n  It opens the terminal and types the command at the prompt. Nothing runs until\n  you press Enter, and you can edit the command first. A block of several lines\n  keeps **Copy** only.\n- **Send result to GAIA** appears when a command ends, next to **Finished** or\n  **Failed** and how long it took. It attaches the command and the end of its\n  output (up to 200 lines) to your next message, so GAIA can carry on. After a\n  failure the button reads **Ask GAIA about this error**.\n\nGAIA never presses Enter in your terminal and sees nothing you do there unless you\nsend it. What you run there is yours: it is not limited by the chat's permission\nmode or its Internet switch, and Undo\ncan't restore files a terminal command changed.",
    ),
    (
        "agent_ui",
        "The desktop app › Terminal › How the terminal works, and what GAIA can see",
        "Each new tab starts in your home folder and finds programs installed since GAIA\nstarted. Quitting while a command runs asks first. PowerShell, bash and zsh report\nwhen a command ends; with another shell the terminal shows no Finished or Failed\nline and offers **Send what's on screen to GAIA** instead.",
    ),
    (
        "agent_ui",
        "The desktop app › Keeping the PC awake",
        "GAIA keeps the PC from idle-sleeping while a chat is working; see Notifications for the battery level it stops at. If the PC does sleep mid-reply, see Long responses.",
    ),
    (
        "agent_ui",
        "The desktop app › Spell-check",
        "The message box underlines misspelled words, and right-clicking one offers\nsuggestions. On Windows and macOS this uses the spell-checker built into the\nOS. The desktop app never downloads dictionaries, so on Linux, which has no\nOS spell-checker for it to use, spell-check is off, and on Windows a language\nthe OS can't check isn't checked.",
    ),
    (
        "agent_ui",
        "The desktop app › Updates and installing a specific version",
        "GAIA downloads each new release in the background, then asks you to restart into it. Nothing installs until you say so, unless you choose **Install it automatically**. Everything lives in **Settings → General → Updates** (desktop installer only). To step back from a version that causes problems, use **Go back to GAIA vX** or **Install a specific version…** in the same place.",
    ),
    (
        "agent_ui",
        "The desktop app › Updates and installing a specific version › The Updates settings",
        "- **When an update is available** — what GAIA does with a new release:\n  - **Download it and ask me** (the default). The corner chip says **GAIA vX is\n    ready** with **Restart to update**. Quitting GAIA does not install it.\n  - **Install it automatically**. The update also installs the next time you restart\n    or quit. The Terminal UI follows this choice.\n  - **Only tell me**. Nothing downloads until you click **Update now** on the chip or\n    **Update to vX** here.\n- **Include release candidates** — off by default. On, GAIA also offers `vX.Y.Z-rcN`\n  test builds, handled the same way as any other update. A release candidate build\n  is offered newer candidates either way.\n- **Check for updates**, then **Update to vX** or **Restart to install** when one is\n  waiting.\n- **Not now** — the ✕ on the chip skips that version: the chip stays away for it,\n  even after a restart, and comes back for the next release. The Updates section\n  keeps offering the skipped version, so you can install it whenever you like. The\n  ✕ isn't shown when updates install automatically.\n- **Install a specific version…** — pick a recent release, newer or older\n  (useful to step back from a regression). The app downloads it and restarts into\n  it, asking first if an answer or indexing job is still running.",
    ),
    (
        "agent_ui",
        "The desktop app › Updates and installing a specific version › The Updates settings",
        "An update downloads in the background, usually only the parts that changed, and\ninstalls with no setup wizard. Once it is ready, the corner chip offers the restart,\nwhenever suits you. The update carries the new\nversion's backend, so the first launch afterwards downloads nothing for it. A restart\nthat would leave no working app, such as one with no disk space, is refused with the\nreason.\n\nChecks read the GitHub releases and take the\nnewest one on your channel that publishes this platform's update. When none does,\nthe Updates section says so rather than \"up to date\", and you install from the\nreleases page instead.",
    ),
    (
        "agent_ui",
        "The desktop app › Updates and installing a specific version › Updates on a Mac",
        "The app can't install updates itself yet, because its builds aren't\nsigned with an Apple Developer ID (#7061).\nA new release still shows, with a **Download** link to its release page instead of\n**Update now**; install the `.dmg` from there.",
    ),
    (
        "agent_ui",
        "The desktop app › Updates and installing a specific version › What's new after an update",
        "**What's new:** the first time GAIA starts after an update to a final release, it\nshows a short list of what's new and what's fixed, with a link to the full release\nnotes. It waits until nothing is running and no other window is open, and shows once\nper version, even with two windows open. A release candidate, a fresh install and\ngoing back to an older version show nothing; updating from a release candidate to its\nfinal shows the final's list. An update that skipped releases lists each of them,\nnewest first, up to three, with a link to the rest. The list is in English. GAIA\nremembers the last version it ran in `~/.gaia/whats_new.json`, so this works in the\nbrowser too, and the terminal app shares that record: whichever app starts first after\nan update shows the list, and the other doesn't repeat it.",
    ),
    (
        "agent_ui",
        "The desktop app › Updates and installing a specific version › Pinning and going back a version",
        "**Pinning:** after installing a specific version, GAIA stays on it and offers no\nupdates. The Updates section shows \"Pinned to vX.Y.Z\"; click **Unpin** to resume.\n\n**Going back:** after an update, **Go back to GAIA vX** in the Updates section installs\nthe version you had before and pins it, so the update that went wrong isn't offered\nagain until you click **Unpin**. If the update fails to finish setting up or start\nin the first three launches after it, GAIA offers the same button in that error box\nor on the corner chip. It downloads the older version, so it needs an internet\nconnection, and keeps your chats, memory and goals.\n\nWhen first-run setup fails, or an update to GAIA's own model server does, the screen\nalso offers **Go back to GAIA vX** for the last version local setup finished on this PC,\nwith the date it last worked. GAIA records that version each time local setup is ready\n(a cloud model doesn't count), in `~/.gaia/last-working-version.json`, and offers it only\nwhen it is older than the one running, on Windows and the Linux AppImage. Going back pins\nit like any other go-back; the newer version stays one **Unpin** away. The card says the\nolder version lacks the fixes released since, security fixes included. If you keep GAIA\nrunning when it asks to restart, the older version installs when GAIA restarts or quits.",
    ),
    (
        "agent_ui",
        "The desktop app › Updates and installing a specific version › Platform support",
        "| Platform | Specific-version install and Go back |\n|----------|-----------------|\n| Windows (NSIS installer) | Full — download + reinstall works end-to-end |\n| macOS | Not yet — releases don't publish the `.zip` the macOS updater installs from (#5682); install the `.dmg` from Releases |\n| Linux AppImage | Supported (self-replacing) |\n| Linux .deb | Not supported via in-app rollback — use `sudo apt install ./gaia-agent-ui-<version>-amd64.deb` from Releases |\n\nThe version list only shows releases that have an installer for your current platform. Releases without a matching artifact are filtered out automatically.",
    ),
    (
        "agent_ui",
        "The desktop app › Uninstall",
        "On Windows, uninstall via Windows Settings → Apps → Installed apps → GAIA. Uninstalling covers every platform and what is kept.",
    ),
    (
        "agent_ui",
        "The desktop app › Uninstall › Ubuntu, npm and Python CLI uninstall commands",
        "On Ubuntu, `sudo apt remove gaia-desktop`.",
    ),
    (
        "agent_ui",
        "The desktop app › Uninstall › Ubuntu, npm and Python CLI uninstall commands › npm",
        '```bash\nnpm uninstall -g @amd-gaia/agent-ui\n```\n\nTo also remove all GAIA data (sessions, config, downloaded models):\n\n```bash\n# macOS / Linux\nrm -rf ~/.gaia\n\n# Windows (PowerShell)\nRemove-Item -Recurse -Force "$env:USERPROFILE\\.gaia"\n```',
    ),
    (
        "agent_ui",
        "The desktop app › Uninstall › Ubuntu, npm and Python CLI uninstall commands › Python CLI",
        '```bash\nuv pip uninstall amd-gaia\n```\n\nTo also remove all GAIA data:\n\n```bash\n# macOS / Linux\nrm -rf ~/.gaia\n\n# Windows (PowerShell)\nRemove-Item -Recurse -Force "$env:USERPROFILE\\.gaia"\n```',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting",
        'Open Settings from the gear at the bottom of the sidebar, or with `Ctrl+,` (`⌘,` on macOS). To find a setting by name, type in **Search settings** above the tabs: it also knows other names ("dark mode" finds Appearance) and forgives a typo. If something goes wrong, start with the logs: **Settings → Advanced → Logs → View logs**.\n\nTo use GAIA from your phone, see the Phone App guide.',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings",
        "The tabs are listed here in the app's order. Each links to the page that explains it.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings",
        "| Tab | What's there | Where it's explained |\n|---|---|---|\n| **General** | Language, appearance, colors, resource stats, shortcuts; in the desktop app the tray switches and updates | The tray, updates |\n| **Setup** | What setup chose, and **Run setup again** | Setup in detail |\n| **Run mode** | Local and Cloud side by side, with the chat model each uses | Choose where GAIA runs |\n| **Agent & model** | The agent, the model in use, context size, models on this PC, cloud providers and keys, this month's cloud spend | Choose a model |\n| **Features** | How much of GAIA runs: Automatic, Light, Balanced or Full | Features |\n| **Image creation** | The model, size and steps GAIA uses to make pictures | Below |\n| **Permissions** | Every chat in Auto, Workspace or Full access, the answers kept for every chat, and **New chats start in** | Permissions |\n| **Skills** | What GAIA can load and where each skill came from | Skills |\n| **Connectors** | Your accounts and services | Connectors |\n| **Messaging** | Discord | Discord |\n| **Phones and tablets** | Phones paired with the GAIA phone app; shown only when phone pairing is on | Phone App |\n| **Automations** | Reminders, summaries, alerts and triggers | Automations |\n| **Memory** | Turn memory on or off, and **Summarize long chats** | Memory |\n| **Notifications** | A banner, a badge or nothing for each event, and keeping the PC awake | Notifications |\n| **Read aloud** | The voice, the speed, and whether every reply is read | Read aloud |",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings",
        "| **Privacy** | Local only, where your data is kept, the troubleshooting report, undo history, **Delete all chats** and **Delete chats older than** | Privacy |\n| **Advanced** | Model server status, logs, the model server and llama.cpp backend, custom model ID | The model server, Logs |\n| **Developer** | **Developer mode**, who fixes things, tools for small models, dynamic tools, MCP servers | Improve GAIA while using it |\n| **About** | The version with **Copy version**; the user guide, and links to what's new, the documentation, the issue tracker and the license | Below |",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › General",
        "Language, appearance (Light, Dark, Match system), colors, **Show resource usage in chats** and **Choose stats** (which stats the strip shows, and °C or °F), shortcuts, and in the desktop app the tray switches and updates. Going back to an earlier version is under **General → Updates** (**Install a specific version…**, or **Go back to GAIA** a version).\n\n**Language** switches the app's labels between **English**, **العربية\n(Arabic)**, **Português do Brasil**, **Español Latino Americano** and\n**Deutsch**. On first launch GAIA picks the PC's language when it has it, so any\nSpanish system (es-MX, es-AR, es-ES and so on) starts in Latin American Spanish,\nand any German one (de-DE, de-AT, de-CH) in German. In Arabic the\nwhole layout reads right to left, with the sidebar on the right, and each label\nkeeps its English in brackets, such as \"محادثة جديدة (New chat)\", set smaller\nand lighter so the Arabic leads. It changes the app, not the language GAIA\nanswers in, and this device remembers it. In every language, each paragraph of an answer runs in\nits own direction, so an answer mixing Arabic and English shows each part the\nright way round, and code always reads left to right.\n\n**Appearance** switches the app between **Light** and **Dark**, or **Match\nsystem** to follow your computer's setting. It is the dark mode switch; the\npalettes below change the colors within it.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › General",
        "**Colors** keeps the warm gray look by default. Pick one of eight palettes\ninstead (Stone and ink, Blue marble, Glacier, Forest floor, Sage and mist,\nBasalt and lichen, Graphite and gold, Dusk), or **Custom** to choose your own\naccent and background tint. Each works in light and dark, and with custom\ncolors the text shades adjust on their own so everything stays readable.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Setup",
        "**Settings → Setup** lists everything setup chose, each with a link to where\nyou change it, and **Run setup again** goes through it once more. Your\nmodels, keys and chats stay. See Setup in detail.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Run mode",
        "Choose where GAIA runs. Each mode remembers its own chat model. **Use Local** or **Use Cloud** switches the mode, and **Reset to defaults** puts the mode back on its recommended model. Each card also lists what serves every other capability, with **Change** where you can pick another model. See Choose where GAIA runs.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Agent & model",
        "The model in use, context size, the models on this PC, cloud providers and keys, and this month's cloud spend. See Choose a model.\n\n**Agent**, at the top, picks the program that runs GAIA, each shown with its download size: **Fast and light** (the default where this PC has a gaiacpp build), or **Full-featured**, which has every tool and feature. Each row names its program after it in small type, `gaiapy` or `gaiacpp`, as the CLI and these docs call them. **Compare the two** opens their strengths and lists what changes on Fast and light: file changes can't be undone from the chat, document search matches words and not meaning, it can't transcribe audio or turn a document into speech, and the context meter shows how full the conversation is only on a Lemonade Server that counts each request. A gaiacpp that isn't on this PC has a **Download** button on its row; its row can't be picked until then. Download shows a progress bar in the card and switches to gaiacpp when it's in; a failed download says so in the card with **Retry**, and the agent stays as it was. A switch applies from the next message in every chat; GAIA restarts the agent for it. Where this release offers no gaiacpp, its row says **Not installed** and the reason is shown under it. While GAIA is answering in a chat, a switch waits: finish or stop the answer first.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Agent & model",
        "A gaiacpp from another GAIA release than this one, such as a copy an older installer left on the PC, is tagged **Out of date**, with both versions under its row and an **Update** button that downloads this release's copy into `~/.gaia/bin`. It still runs and can still be picked; updating never switches the agent in use. A development build of GAIA has no release to compare with, so it flags nothing, and a build named by `GAIA_GAIACPP_PATH` is never flagged.\n\nThe terminal UI shares the agent with the Agent UI, and a terminal session on Full-featured restarts it on gaiapy. When the program running differs from the one picked here, the card says which one is answering; picking your choice again switches back. A switch never cuts off an answer: while the terminal is answering, it is refused with a note saying so, and you can switch once that answer finishes.\n\nWhile gaiacpp is the agent, the message box shows a **Fast and light** chip beside the run-mode chip; click it to come back here. Full-featured shows no chip. Once a chat has answered, its panel's **Agent info** names the agent that answered: **Runs on Full-featured (gaiapy)**, or **Runs on Fast and light (gaiacpp)**.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Agent & model",
        "Setup and each GAIA update download gaiacpp when it is the agent, so it is normally already here. If gaiacpp is the agent (chosen, or the default you never changed) and can't start, because its file is missing or fails its check, the new-chat screen says so and offers two buttons: **Download gaiacpp again**, with the same progress bar, and **Use Full-featured**, which saves gaiapy as your choice. GAIA never switches agents by itself, and a message you had typed stays in the box. In a chat you already have open, the same two buttons appear under the reply that failed, and once either one works GAIA sends that message again, as **Try again** does. Where this release has no gaiacpp to download, the screen gives that reason in place of the download button.\n\nWhen the Fast and light agent itself fails (it can't start, it crashes, or its connection closes without a final answer), with gaiacpp itself in place, a note under the failed answer says the chat is running on Fast and light and offers **Use Full-featured** and **Open Settings › Agent & model**. A failure the agent didn't cause, such as a model that won't load, a model server that's down or a missing key, keeps its own fix and gets no note. The switch happens only when you press the button, and is refused while another chat is still answering. A failure on Full-featured gets no such note.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Features",
        "How much of GAIA runs: **Automatic** (the default; GAIA picks for this PC and\nsays why), **Light** (chat, files, code and the web), **Balanced** (adds memory,\ndocument search and skills) or **Full**. Each card says about how much memory it\nsaves. **Customize** switches single parts on or off, each with a line on what\nit does; a part that does nothing for the agent in use says so. A changed setup\nshows **Customized from** its mode and a **Reset** button. Changes apply from\nyour next message in any chat, and GAIA restarts the agent for them; while a\nchat is answering, they are refused until it finishes. Turning image reading\noff can move chat to a text-only build of the model, and the page says so. The\nterminal UI shares the setting (`/features`). See Features. When an earlier launch ran Full and Automatic now picks Light or Balanced, a one-time notice on the chat screen offers **Use everything**. A first launch on Light or Balanced has no notice; this page shows which parts are off. The mode GAIA suggests for this PC carries a **Recommended** tag with the reason: the PC's memory, or the chat model.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Image creation",
        "The model GAIA makes pictures with, the size and the number of steps (more\nsteps add detail and time). The models are the image models downloaded in\nLemonade, plus the older SD models that download the first time you use them;\neach offers only the sizes it handles well. **Automatic** keeps the model's own\nsize or steps. Asking for a size or a model in the chat still overrides these.\nWhen the chosen model isn't downloaded yet, the section says so and offers\n**Download now**, showing the progress; if the download fails it shows why and\noffers **Download again**.\nOn a chat model too small to be offered image creation (Gemma 4 E4B), the\nsection says so and links to **Settings → Agent & model**. A created image shows in the\nchat, and the activity line reads \"Created an image\". The\nterminal app uses the same settings.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Permissions",
        'Every chat in Auto, Workspace or Full access or with "always allow" answers, the answers kept for every chat, and **New chats start in**: Ask, Auto or Full access. See Permissions.',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Skills",
        "What GAIA can load and where each skill came from, with **Try it**, **Add skills** and **Remove** for a skill you added. See Skills.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Connectors",
        "Your accounts and services. See Connectors.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Messaging",
        "Discord. See Discord.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Phones and tablets",
        "The phones paired with the GAIA phone app. The tab shows only on the PC when phone pairing is on. See the Phone App guide.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Automations",
        "Reminders, summaries, alerts and triggers, each with pause, resume and remove. See Automations.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Memory",
        "Turn memory on or off. See Memory.\n\n**Summarize long chats** is on by default: once a chat outgrows what the model can read at once, GAIA condenses its oldest messages into a short note instead of dropping them from the model's view. Turn it off to drop them as before. It applies in every mode, Light included. `GAIA_HISTORY_COMPACTION` (`on` or `off`) overrides it. See Long chats.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Notifications",
        "A banner, a badge or nothing for each event, and keeping the PC awake. See Notifications.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Read aloud",
        "The voice, the speed, and whether every reply is read. See Read aloud. On macOS this tab only says read aloud isn't offered there yet; a voice or auto-read saved earlier is kept.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Privacy",
        "local only, where your data is kept, the **Troubleshooting report** (what GAIA saw when a model failed, saved on this PC and never sent anywhere until you attach it), **Undo history**, **Delete all chats** and **Delete chats older than** a number of days. See Privacy.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Advanced",
        "Model server status, logs, the model server and llama.cpp backend, and custom model ID. See The model server and Logs.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Developer",
        "**Developer mode**, with an info bubble that says what it does: GAIA can investigate a bug or an improvement in its own code. It runs only when the chat model is DeepSeek on Fireworks with the Full-featured agent, and the pane says which of the two is holding it back. It applies from your next message. See Improve GAIA while using it. Dynamic tools and the state of your MCP servers are here too.\n\n**Fixes are done by** picks who does the work when you ask GAIA to fix something: GAIA itself, or Claude Code (`claude -p`) with its own sign-in and usage. Claude Code can be chosen only where its CLI is installed. With GAIA chosen, **Model GAIA fixes with** lists the models that passed GAIA's own fix tests.\n\n**Tools for small models** forces one tool set for every chat model: all tools, or the smaller set compact models normally get. It is for comparing the two. Small models have not passed GAIA's tests with the extra tools, so expect mistakes with **All tools**. **Follow the model** puts it back. It can be set, and it applies, only while developer mode is on. `GAIA_FEATURE_TIER` overrides the saved choice.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › About",
        "the version, with **Copy version**, a **User guide** button that opens this guide inside the app, and links to **What's new**, **Documentation**, **Report a problem** and **License**. A line under the links leads to the troubleshooting report in Privacy.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › This guide, inside the app",
        "This guide comes with the app, so it opens even with no internet. Click **User guide** in the sidebar, press `F1`, or go to **Settings → About → User guide**. The pages are on the left; **Open online** shows the same page on the website.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › This guide, inside the app › Links, languages and what opens outside the app",
        "Links between the guide's pages stay inside the app. Links to the rest of GAIA's documentation, and to other websites, open in your browser. The guide is in English, whichever language the app is set to.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server",
        "GAIA installs, starts and stops its own model server (Lemonade), so most people never open this section. To see what is running, or to point GAIA at a server you run yourself, go to **Settings → Advanced → Model server settings**.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › When GAIA's model server runs",
        "GAIA starts its own model server when you open the app and frees its memory when you stop using GAIA.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › When GAIA's model server runs › When GAIA's model server runs, in full",
        "Local chat runs on GAIA's own Lemonade Server, the one `gaia init` installs.\nGAIA manages it for you, and it gives its memory back when you stop using GAIA:\n\n| When | What happens |\n|---|---|\n| You open the app (desktop, `npx @amd-gaia/agent-ui`, or `gaia-cli`) | GAIA's background service starts the server if it is not running |\n| The desktop app has sat in the tray or minimised, unused, for 15 minutes | Every model is unloaded, so the memory is free again. The app, the server and your chats stay as they are, and your next message loads the model again |\n| You close the last GAIA app | Every model is unloaded and the agent processes it used are stopped, so your memory is free again. The server itself stays up for a quick next launch |\n| Another GAIA app or command is still using it, an agent is still answering, or a request is in flight | Nothing is unloaded until it is done |\n| No GAIA process has held it, and it has served no request, for 15 minutes | The server stops entirely |\n| A GAIA process sends a request after it stopped | It starts again and the request goes through, after a cold model load |\n| `gaia daemon stop` | The server stops, including the one first-time setup started |",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › When GAIA's model server runs › When GAIA's model server runs, in full",
        "Every GAIA process that talks to the server holds a lease on it while it\nruns: the app, each `gaia` command, and a process started with another\n`GAIA_HOME` that points `LEMONADE_BASE_URL` at this server. The server is never\nstopped while a lease is held, an agent is answering, or a request is in\nflight. An agent running in the background on GAIA's behalf does not count on\nits own: it is there to serve the apps, so it is stopped when the last one\ncloses and started again on your next message.\n\nThe server keeps the same port and API key from one start to the next, so a\nchat that was open before a restart keeps working. If another program has taken\nthe port, the server moves and gets a new key. Read the current key from\n`~/.gaia/lemonade/env.sh` (`env.ps1` on Windows).\n\nFifteen minutes balances giving the GPU memory back to other apps against\nthe cost of a cold model load, about 20 to 60 seconds, the next time you use\nGAIA. Change it, or turn the timeout off with `0`:\n\n```bash\ngaia config set lemonade_idle_timeout_minutes 30\n```\n\nThe new value applies within seconds; no restart is needed.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › When GAIA's model server runs › When GAIA's model server runs, in full",
        'GAIA doesn\'t load a model when it opens. The model loads when you pick it, or\nwith your first message, and the chat says "Loading … into memory" while it\nwaits. Once loaded, GAIA keeps it loaded while its window is on screen, so every\nmessage after that answers at once. A desktop app that sits in the tray or minimised gives that\nmemory back after 15 minutes without a request. Your next message loads the\nmodel again, which takes about as long as the first message after a start.\nChange the wait, or keep the models loaded with `0`:\n\n```bash\ngaia config set hidden_idle_unload_minutes 30\n```\n\nOnly the desktop app does this. A window that is merely behind another\nwindow counts as on screen, and so does GAIA open in a browser tab or in\n`gaia-cli`: those keep their models for as long as they run. A scheduled run or\na phone on mobile access counts as a request, so it restarts the wait.\n\nNone of this applies to a Lemonade Server you run yourself and point GAIA at\nwith `LEMONADE_BASE_URL`: GAIA never unloads its models or stops it.',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › Which server and which GPU backend",
        "**Settings → Advanced** shows which server is running and what each loaded model runs on, and switches to a model server you already run.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › Which server and which GPU backend › Which server and which GPU backend, in full",
        "**Settings → Advanced → Model server** shows what is actually running:\n\n- **Server**: GAIA's own Lemonade or yours (another Lemonade on this PC, or one\n  on another machine), with its version.\n- **Address**: the URL and port GAIA talks to.\n- **Chat model** and **Runs on**: the loaded model and the backend it runs on\n  (Vulkan for the GPU), NPU, or *Remote (cloud)*. \"Lemonade's default\" means the\n  load did not name a backend and Lemonade picked it. *unknown* means this\n  Lemonade does not report it.\n- **Context window** and the **Embedding model** with its backend.\n- One row for each other model this Lemonade has loaded (speech,\n  transcription, vision, reranking, image or 3D), labelled by its type, with\n  its name, backend and context window.\n\n*llama.cpp backend for chat models* offers only the backends GAIA has tested:\n**Vulkan** for the GPU. A chat model on a Ryzen AI NPU runs on FastFlowLM\ninstead; choose one with **Change model**, or under **Backend** when you\nCustomize setup. A different backend saved earlier still loads and shows here,\nso you can switch it to Vulkan. The choice applies the next time the chat model\nloads; **Reload chat model now** applies it at once. The embedding model keeps\nits own backend.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › Which server and which GPU backend › Which server and which GPU backend, in full",
        "**Experimental backends**, below it, is off by default. Turned on (GAIA asks first),\nthe list also offers the backends GAIA hasn't tested, such as ROCm and the CPU, and\nevery model picker offers models on Lemonade engines GAIA hasn't tested, such as gufo\nand Loom. Each is tagged **Untested backend**. Turning it off hides them again; a\nbackend or model you already chose keeps working. See\nTry backends GAIA hasn't tested.\n\nThe same setting from a terminal:\n\n```bash\ngaia config set llamacpp_backend vulkan\ngaia config set experimental_backends true  # then rocm, metal and cpu are accepted too\n```\n\n**Change model** opens Settings → Agent & model. To use a different server, enter its\naddress under **Settings → Advanced → Model server** (see Use a Lemonade you already run).\n\n**Settings → Advanced → Model server** switches between GAIA's own Lemonade\nServer and one you already run: enter its address (and its API key, if it needs\none) and choose **Use this server**. Chats already open move to it with their\nnext message. The setup screen offers a Lemonade it finds\nrunning the first time. When the server you chose isn't answering, setup says\nhow to start it and how to switch to GAIA's own instead. GAIA never changes\nyour server's setup: connecting a cloud provider uses the one your server already has, and says so if it has none. **Use\nGAIA's own** is refused, with nothing changed, when GAIA's own server isn't\ninstalled; `gaia init --gaia-lemonade` installs it and switches. See\nUse a Lemonade you already run.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Logs",
        "Every log GAIA keeps is readable in the app, so you can see what went wrong and share it without a terminal. Press **View logs** under **Settings → Advanced → Logs**, or **Model server log** under a reply that failed on a local model. **Save all logs** writes one file to attach to a bug report.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Logs › Where to open the logs, and the tabs in the viewer",
        "Open them from:\n\n- **Settings → Advanced → Logs**, with **View logs** and **Save all logs**;\n- the **Model server log** button in the sidebar's model popover (click\n  *Local · model* at the bottom of the sidebar), or in **Settings → Advanced →\n  Model server**;\n- under a reply that failed on a local model.\n\nThe viewer has a tab for each part of GAIA:\n\n| Tab | What it shows |\n|---|---|\n| **Model server** | What Lemonade and the backends it runs wrote: llama.cpp's `llama-server` and, on a Ryzen AI NPU, FastFlowLM |\n| **GAIA** | `gaia.log`: this app's server, chats, tools, documents and setup |\n| **Background service** | The daemon that starts the model server and runs agents and scheduled tasks |\n| **Agent** | `gaia-agent.log` and each agent's five newest run logs; pick one under **File** |\n| **Desktop app** | The window, the installer and updates |\n| **Other** | The rest of `~/.gaia/logs`, such as the terminal app's log |",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Logs › Filtering, copying and saving",
        "Warnings are yellow and errors red; **Warnings and errors only** hides the\nrest. With **Follow new lines** on, new lines appear every two seconds and the\nview stays on the newest unless you scroll up. **Copy** and **Save to file**\ntake the lines shown. **Save all logs** writes every log, with this PC's\ndetails, into one file to attach to a bug report (the same bundle as\n`gaia diagnostics`).",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Logs › Where the model server's lines come from, and what is removed",
        "| Server | Source |\n|---|---|\n| GAIA's own Lemonade | Its log file, `~/.gaia/lemonade/lemond.log`. It's readable even when the server has stopped, and the viewer says so above the last lines it wrote |\n| Your Lemonade on this PC | Its live log stream. If it isn't answering, the viewer says so |\n| A Lemonade on another computer | Its log stream when that computer allows it; otherwise the viewer tells you to read the log there |\n\nAPI keys, bearer tokens and similar secrets are removed from every line,\non screen and in a saved file. A line can still quote your chat, such as a\nprompt the backend printed, so read it before you share it. Logs aren't\navailable over mobile access.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting",
        "Start with the logs: open **Settings → Advanced → Logs → View logs**, turn on **Warnings and errors only**, and read the last lines. Pick the entry below that matches what you see.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › Lemonade Server not running",
        "You shouldn't have to start the model server yourself: GAIA's background service starts and supervises it. When it isn't answering, **Settings → Advanced** shows **Model server** as **Not answering** and chats wait until it is back. It normally starts on its own, so this often clears in a moment.\n\nIf the status says **Not Installed**, or the app says \"Models on this PC aren't set up yet\", GAIA isn't set up yet. Press **Set up local models** and setup installs it. If it stays down, open the **Background service** tab in the logs to see why.\n\nIf you also use a terminal, the same checks are:\n\n```bash\ngaia daemon status            # the daemon reports the model server it supervises\ngaia daemon start             # if no daemon is running\ngaia daemon logs --lines 100  # daemon up but no model server — the reason is here\n```",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › A model won't load, or a reply says it couldn't reach the local LLM",
        "Open the logs: press **Model server log** under the failed reply, or in the sidebar's model popover. Turn on **Warnings and errors only** to find the line that explains it, such as a backend that exited, a device that was busy, or memory that ran out; the **GAIA** tab shows the same failure from GAIA's side. To report it, use **Save all logs** and attach the file.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › Mobile access says ngrok is required",
        "Mobile access reaches this PC from your phone through ngrok, a free helper app you install once. The dialog says \"Needs ngrok\" and links to ngrok's download page with **Get ngrok**; install it, then press **Retry**. ngrok also needs a free account's authtoken. If it is missing, the dialog shows ngrok's own steps for adding it, which are this command:\n\n```bash\nngrok config add-authtoken <YOUR_TOKEN>\n```\n\nCopy the token from your ngrok dashboard.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › No model loaded",
        "When you send a message and no chat model is on this PC, GAIA shows **Chatting needs a model**. Press **Download and continue**: your message waits and is sent when the download finishes. To pick a different model first, open **Settings → Agent & model**.\n\nIf you also use a terminal:\n\n```bash\ngaia download --agent chat\n```",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › Port 4200 already in use",
        "```bash\n# npm CLI\ngaia-ui --port 8080\n\n# Python CLI\ngaia --ui --ui-port 8080\n```",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › Database locked error",
        "Close any other GAIA Agent UI or CLI instances. Only one writer at a time is supported.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › Document indexing fails",
        "- The reason shows under the document in the library. A damaged, password-protected or scanned (no text) PDF is marked **Can't be read**: retrying won't help until you re-export the file, remove the password or run OCR on it\n- Ensure the file is a supported format and does not need a password to open (PDFs with only permission restrictions index fine)\n- A document added while GAIA's model server is stopped stays in the library marked **Waiting**, and GAIA indexes it by itself once the server is back. One added while the server was too busy is marked **Failed** with **Retry**\n- Keep file size under 100MB\n- For PDF image extraction, download the VLM model: `gaia download --agent chat`\n- Two large documents index at a time and the rest wait their turn; small files (under 20 MB) have their own two slots, so they never wait behind big ones. A document that keeps making progress indexes to the end however long it takes. One that makes no progress for 10 minutes stops with an error that says so; to allow longer stalls, set `GAIA_INDEX_TIMEOUT` (seconds without progress) before GAIA starts, e.g. `export GAIA_INDEX_TIMEOUT=1200`",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › GAIA can only read documents under ...",
        "Documents can only be read from an allowed root. By default that is your\nhome directory — a path elsewhere on disk is rejected with HTTP 403.\nGAIA gives the same answer whether or not a file exists there, so it can't\nbe used to probe the rest of the disk: if the path might be mistyped, check\nit first. A missing file inside an allowed root says it doesn't exist.\nDropping the file onto the Document library works from anywhere: GAIA\nkeeps its own copy (up to 20 MB).\n\nThis bites on service accounts and CI runners, whose home\n(`C:\\Windows\\System32\\config\\systemprofile`) is not where their files live.\nAdd the extra directory before starting the server:\n\n```bash\n# POSIX — separate multiple roots with ':'\nexport GAIA_DOCUMENT_ROOTS=/srv/corpus\n```\n```powershell\n# Windows — separate multiple roots with ';'\n$env:GAIA_DOCUMENT_ROOTS = \"C:\\actions-runner\\_work\\gaia\\gaia\\eval\\corpus\"\n```\n\nEach entry must be an absolute path to a directory that exists; a relative\nor missing one fails the request with HTTP 500 rather than being ignored.\nThe containment check still applies — declaring a root widens access to\nthat root only, never to its parent, and a symlink escaping it is still\nrejected.\n\nTwo limits worth knowing before you set this:",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › GAIA can only read documents under ...",
        '- A declared root is **browsable and previewable, but not searchable**.\n  File search and "open in file manager" still only look at your home\n  directory, so files under a declared root are reachable by path but will\n  not turn up by name.\n- The roots apply to **every client of the backend**, including one\n  reaching it over the tunnel feature. Declare only what you would be\n  comfortable serving remotely.',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › First-run network egress to huggingface.co",
        "The first time you index a document, Lemonade Server pulls the embedding\nmodel (`user.embeddinggemma-300m-GGUF`, ~334 MB) from `huggingface.co`,\ncached under `~/.cache/huggingface/hub/`. Subsequent runs are offline.\n\nIf your environment blocks `huggingface.co`, pre-seed the cache on a\nmachine with internet access and copy it to the target machine, or set\n`HF_HOME` to point at a pre-populated cache directory before launching\nthe UI.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › Frontend shows JSON instead of the UI",
        "The Agent UI frontend has not been built.\n\n**npm install (`gaia-ui`):** This is handled automatically — `gaia-ui` tells the Python server where to find the pre-built frontend. If you still see this error, try reinstalling: `npm install -g @amd-gaia/agent-ui@latest` Then restart with `gaia-ui`.\n\n**Source/dev installs (git clone):** Run `gaia init` to build it automatically, or manually (from the repo root):\n\n```bash\ncd src/gaia/apps/webui && npm install && npm run build\n```\n\nThen restart `gaia chat --ui`.\n\n**pip/PyPI installs (without gaia-ui):** Use the npm install path — the pip package does not include frontend source files.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › LLM response times out or fails",
        'When a reply comes back empty, GAIA checks Lemonade Server before saying why. "The model returned an empty answer" means the server is fine: send the message again or pick another model. A message naming Lemonade means the server isn\'t responding (it says how to start it), it rejected GAIA\'s API key (check `LEMONADE_API_KEY`), or the model isn\'t loaded.\n\nSlow or timed-out replies can also come from your MCP server configuration. Misconfigured or unreachable MCP servers cause the agent to wait up to 10 seconds per server before responding.\n\nCheck your config:\n\n```bash\n# macOS / Linux\ncat ~/.gaia/mcp_servers.json\n\n# Windows (PowerShell)\nGet-Content "$env:USERPROFILE\\.gaia\\mcp_servers.json"\n```\n\nIf it contains servers you don\'t recognize or aren\'t running, either remove them or reset the file:\n\n```json\n{ "mcpServers": {} }\n```\n\nYou can also manage MCP servers through the Agent UI settings panel or with the CLI:\n\n```bash\ngaia mcp status\n```',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting",
        "More fixes are in the troubleshooting reference.",
    ),
    (
        "tui",
        "GAIA terminal app",
        "Ask GAIA to tidy a folder, read a contract, run your tests or research a topic, without leaving the terminal. `gaia-cli` is the same agent as the desktop app, in a full-screen terminal app that works over SSH and on a PC with no desktop at all.\n\n```bash\ngaia-cli\n```",
    ),
    (
        "tui",
        "GAIA terminal app › Get started in minutes",
        "Install, let setup pick a model, ask your first question",
    ),
    (
        "tui",
        "GAIA terminal app › See what it can do",
        "Every feature, why it's useful, and something to try",
    ),
    (
        "tui",
        "GAIA terminal app",
        "Already in the app? Type `/guide` to open this guide, or `/help` for the keys and commands.",
    ),
    (
        "tui",
        "GAIA terminal app › Why people use it › Private by default",
        "The model runs on your PC. Your chats and files stay on it. No account, no API key.",
    ),
    (
        "tui",
        "GAIA terminal app › Why people use it › Made for the keyboard",
        "Type `/` for every command, `Shift+Tab` for how much GAIA may do alone, `Esc` to stop it.",
    ),
    (
        "tui",
        "GAIA terminal app › Why people use it › It asks first",
        "Every command and file change shows up as a short question you answer with one key.",
    ),
    (
        "tui",
        "GAIA terminal app › What it's good for › Work in your project",
        '*"Run the tests and fix what fails."* GAIA works in the folder you started it in and shows each edit as a diff.',
    ),
    (
        "tui",
        "GAIA terminal app › What it's good for › Make sense of files",
        '*"Summarize the contracts in ./contracts."* Drag a file in or type its path; what GAIA makes is listed under the answer.',
    ),
    (
        "tui",
        "GAIA terminal app › What it's good for › Research a topic",
        "`/research` *heat pumps vs gas furnaces*: GAIA reads the sources and writes a report that cites each one.",
    ),
    (
        "tui",
        "GAIA terminal app › What it's good for › Local or cloud, your call",
        "A model on your GPU or NPU, or Fireworks AI or the AMD LLM Gateway. `/mode` switches.",
    ),
    (
        "tui",
        "GAIA terminal app › What it's good for › Know what it costs",
        "`/cost` shows the time, tokens and dollars a session has spent on a cloud model.",
    ),
    (
        "tui",
        "GAIA terminal app › What it's good for › Pick up where you left off",
        "`/sessions` reopens an earlier chat, and the model remembers what was said.",
    ),
    (
        "tui",
        "GAIA terminal app › What you need",
        "- A Windows x64, Linux x64 or macOS PC, and a terminal. On Windows, setup adds a **GAIA** profile to Windows Terminal.\n- Disk space for a model if you run locally. Setup picks the model that fits this PC's memory and shows its size before anything downloads.\n- No room for a model? Choose Fireworks AI or the AMD LLM Gateway at setup instead; you need a key from the provider.",
    ),
    (
        "tui",
        "GAIA terminal app › Good to know",
        "The command is `gaia-cli`. `gaia` is GAIA's Python command, with different subcommands. The terminal app and the desktop app share the same settings, models and memory, so you can use both.\n\nA model on your PC is private and free to run, but smaller than the biggest cloud models: answers can take longer, and hard tasks may need a second try. The header always says whether chat runs **Local** or in the **Cloud**.",
    ),
    (
        "tui",
        "GAIA terminal app › The guide",
        "| Page | What's in it |\n|---|---|\n| Getting started | Install, first-time setup, your first chat |\n| What you can do | Every feature, with something to try |\n| Chat and sessions | The chat screen, reading a turn, copying, the `/` palette, reopening a session |\n| Commands and keys | Every key, mouse action and `/` command |\n| Models and agent program | Local or cloud, switching models, `gaiacpp` or `gaiapy` |\n| Permissions and cost | What GAIA asks first, the permission modes, workspace mode, `/cost` |\n| Settings and troubleshooting | Colours, motion, read aloud, updates, and fixes for common problems |",
    ),
    (
        "tui",
        "GAIA terminal app › Other ways to use GAIA",
        "Prefer windows and buttons? Use the desktop app. On your phone, use the Phone App. Scripting it? See the CLI reference for `gaia-cli`'s non-interactive subcommands, and Driving the TUI programmatically for its control API.\n\n---",
    ),
    (
        "tui",
        "Getting started",
        "Three parts: install, let setup get everything ready, ask your first question. A few keypresses, plus one model download.",
    ),
    (
        "tui",
        "Getting started › Install › Download the installer",
        "Get the installer for your platform from amd-gaia.ai; the page picks your platform. On Windows, tick **Terminal** on **Choose Components** (and the desktop app too, if you want both).",
    ),
    (
        "tui",
        "Getting started › Install › Run it",
        "Double-click the Windows setup or the macOS `.pkg`. On Linux, install the `.deb` or `.rpm` with your package manager. It puts `gaia-cli` (this app) and the GAIA agent on your PATH.",
    ),
    (
        "tui",
        "Getting started › Install › Open a new terminal",
        "An already-open terminal keeps the PATH it started with. In the new one, type:\n\n```bash\ngaia-cli\n```\n\nOn Windows, the **GAIA Terminal UI** shortcut on the desktop and Start menu does the same.",
    ),
    (
        "tui",
        "Getting started › Install",
        "More on each platform, uninstalling and building from source: Install in detail.",
    ),
    (
        "tui",
        "Getting started › First-time setup",
        "Every launch opens on a short splash, then a readiness check. On a new PC that check turns into setup: numbered steps, and nothing downloads until you say so.",
    ),
    (
        "tui",
        "Getting started › First-time setup › Choose where chat runs",
        "**Local** keeps everything on this PC and downloads a model. **Fireworks AI** or the **AMD LLM Gateway** run chat in the cloud and need a key. Move with `↑`/`↓` and press `Enter`.",
    ),
    (
        "tui",
        "Getting started › First-time setup › Install the model server",
        "Press `Enter` and setup installs Lemonade, the program that runs models, privately for GAIA. It takes about a minute.",
    ),
    (
        "tui",
        "Getting started › First-time setup › Choose your models",
        "Setup shows the models it recommends for this PC, their sizes and whether they fit, before anything downloads. Press `Enter` to take the recommendation.",
    ),
    (
        "tui",
        "Getting started › First-time setup › Download and test",
        "GAIA downloads each model with its progress, then runs each one for real. When the tests pass, press `Enter` to start chatting.",
    ),
    (
        "tui",
        "Getting started › First-time setup",
        "Something went wrong? A failing row is marked `[!]` and says what to do. See Setup in detail.",
    ),
    (
        "tui",
        "Getting started › Your first chat › Ask a question",
        'Type a question and press `Enter`. Or press `Tab` to pick one of the suggestions on the first screen, then `Enter`.\n\n> *"What fills up this folder?"*',
    ),
    (
        "tui",
        "Getting started › Your first chat › Watch it work",
        "Each step GAIA takes is one line. `Ctrl+O` shows every step in full, and `Esc` stops the turn.",
    ),
    (
        "tui",
        "Getting started › Your first chat › Answer when it asks",
        "Before GAIA runs a command or changes a file, it asks. Press `y` to allow it once, `n` to say no. See Permissions.",
    ),
    (
        "tui",
        "Getting started › Your first chat › Find your way around",
        "Type `/` for every command, `/help` for the keys, and `/guide` to open this guide in your browser.",
    ),
    (
        "tui",
        "Getting started › Your first chat",
        "Start GAIA in the folder you're working in: it reads files there without asking, and saves what it makes there.",
    ),
    (
        "tui",
        "Getting started › Install in detail › Installers for each platform",
        "Every release publishes a native installer per platform at\namd-gaia.ai. Each puts `gaia-cli` (this app) and\n`gaia-agent` (the Python GAIA agent) on disk and on your PATH, so there is nothing to\nunzip and nothing to `chmod`. On Windows x64, Linux x64 and Apple silicon it also puts\n`gaiacpp` there, the native GAIA agent. See\nWhich agent program answers.\n\n| Platform | File | How to install | Installs to |\n| --- | --- | --- | --- |\n| Windows x64 | `gaia-<version>-win-x64-setup.exe` | double-click, tick **GAIA Terminal UI** | `%LOCALAPPDATA%\\Programs\\gaia-tui` |\n| macOS Apple silicon | `gaia-<version>-darwin-arm64.pkg` | double-click | `/usr/local/bin` |\n| macOS Intel | `gaia-<version>-darwin-x64.pkg` | double-click | `/usr/local/bin` |\n| Linux x64 (Debian/Ubuntu) | `gaia_<version>_amd64.deb` | `sudo dpkg -i gaia_<version>_amd64.deb` | `/usr/bin` |\n| Linux x64 (Fedora/RHEL) | `gaia-<version>.x86_64.rpm` | `sudo dnf install ./gaia-<version>.x86_64.rpm` | `/usr/bin` |\n\nOn macOS and Linux the package carries only those binaries. The first time you open\nGAIA, setup installs the rest of GAIA (its Python part, the `gaia` command) into\n`~/.gaia`. That takes about two minutes and needs internet. The one-line installer\n(`curl -fsSL https://amd-gaia.ai/install.sh | sh`) installs it up front instead.\n\nOn Windows this is the one GAIA installer. Install GAIA covers the\ncomponent choice and silent installs (`/S /COMPONENTS=tui`).",
    ),
    (
        "tui",
        "Getting started › Install in detail › Windows: no admin rights, and its own Windows Terminal look",
        "The Windows setup is per-user: it needs no administrator rights and shows no UAC\nprompt. The install itself needs no network; GAIA sets up its own Lemonade Server and\nmodels the first time you open it. Start Menu and desktop shortcuts are created. Quit\nGAIA before upgrading: Windows can't replace a running program, and the setup says so\nrather than install over it half-way.\n\nThe setup adds a **GAIA** profile to Windows Terminal (IBM Plex Mono, roomy spacing, a\ndark GAIA colour scheme) and installs IBM Plex Mono for your account only. When\nWindows Terminal is installed, the shortcuts open that profile. Without it, they run\n`gaia-cli` in the default console, and the install log says so. It writes:\n\n| What | Where |\n| --- | --- |\n| The GAIA profile and colour scheme | `%LOCALAPPDATA%\\Microsoft\\Windows Terminal\\Fragments\\GAIA\\gaia.json` |\n| IBM Plex Mono Regular, Bold, Italic, Bold Italic | `%LOCALAPPDATA%\\Microsoft\\Windows\\Fonts`, registered under `HKCU\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts` |\n| The font's licence (SIL OFL 1.1) | `IBM-Plex-Mono-OFL.txt` in the install folder |\n\nYour Windows Terminal `settings.json` and default profile are never changed. To\nrestyle the profile, use Windows Terminal's settings; a reinstall rewrites the\nfragment but keeps your overrides, because those live in `settings.json`. If IBM Plex\nMono was already installed, the setup leaves your copy alone.",
    ),
    (
        "tui",
        "Getting started › Install in detail › Windows on Arm and Linux on Arm",
        "There is no installer for either. The flagship agent publishes no build for them, so\nan installer would set up the terminal app with no agent behind it. The raw `gaia-cli`\nbinary is still published for all six targets if you want to run it against an agent\nyou build yourself.",
    ),
    (
        "tui",
        "Getting started › Install in detail › It used to be gaia-tui",
        "Updating installs `gaia-cli` and removes the old binary. An install made with the\none-line installer keeps `gaia-tui` as a link to `gaia-cli` (a copy on Windows), so\nshortcuts and scripts that use the old name still work. With the Windows setup and the\nmacOS and Linux packages, type `gaia-cli`. Until that release `gaia-cli` was a second\nname for the Python `gaia` command; use `gaia` for that. `/update` can't take a\nWindows setup or macOS package install back to a release from before the rename:\nuninstall GAIA, then install that release.\n\n`gaia-cli` accepts a leading `tui` word and drops it, so `gaia-cli` and `gaia-cli tui`\nopen the same session. See the CLI reference\nfor its non-interactive subcommands.",
    ),
    (
        "tui",
        "Getting started › Install in detail › No agent browser",
        'The app boots straight into the flagship GAIA agent. It doesn\'t install, uninstall,\nsearch or vote on agents; `gaia init` installs the flagship. An earlier version\nopened on an agent browser that did all of that, with the flagship listed as "Coming\nSoon". That screen, and the `list`, `install`, `uninstall` and `hub` subcommands that\ndrove it, are gone for good. What came back, scoped down: `/agents` in chat lists the\nagents already installed on this PC and switches to one without quitting.',
    ),
    (
        "tui",
        "Getting started › Install in detail › Uninstall",
        "Uninstalling leaves `~/.gaia` (your chats, documents and memory) in place unless you\nsay otherwise. On Windows, the terminal is its own **GAIA Terminal UI** entry in\nInstalled apps, separate from the desktop app's, and its uninstaller offers to delete\nit; on Linux, `apt remove` and `rpm -e` keep it. GAIA's own Lemonade Server lives in\n`~/.gaia`, so it stays or goes with that folder. A system-wide Lemonade is never\nremoved with GAIA, because other things may be using it; see\n`gaia uninstall --purge-lemonade`.\n\nOn Windows, uninstalling removes the Windows Terminal fragment and only the font files\nthe setup itself added. If Windows Terminal has a font open during uninstall, that\nface stays installed and the uninstall log says so. To remove it, close Windows\nTerminal, then go to **Settings → Personalization → Fonts**.\n\nA macOS `.pkg` ships no uninstaller (the platform convention), so remove the files and\nthen forget both receipts. The tools and the licence ship as separate components,\nwhich is why there are two. `pkgutil --forget` drops only the receipt and deletes\nnothing, so the `rm` comes first:\n\n```bash\nsudo rm -f /usr/local/bin/gaia-cli /usr/local/bin/gaia-agent /usr/local/bin/gaiacpp\nsudo rm -rf /usr/local/share/doc/gaia-cli\nsudo pkgutil --forget ai.amd.gaia.terminal-hub\nsudo pkgutil --forget ai.amd.gaia.terminal-hub.docs\n```\n\n`~/.gaia` is untouched either way.",
    ),
    (
        "tui",
        "Getting started › Install in detail › macOS says the package is from an unidentified developer",
        "macOS packages are unsigned unless the release was built with Apple credentials.\nUnsigned, Gatekeeper warns about an unidentified developer, and as of macOS 15\nright-click → Open no longer gets past it. Dismiss the warning, then go to **System\nSettings → Privacy & Security** and click **Open Anyway** next to the blocked package.",
    ),
    (
        "tui",
        "Getting started › Install in detail › Build from source",
        "Contributors who want the binary from a checkout:\n\n```bash\ncd tui && make build     # -> tui/bin/gaia-cli (.exe on Windows)\n```\n\nThis builds `gaia-cli` only. `gaia-agent` still has to come from an installer or a\nhub download; the readiness check says so on the first screen if it is missing.",
    ),
    (
        "tui",
        "Getting started › Setup in detail",
        'Every launch (`gaia-cli`, or `gaia-cli run gaia`) goes through the same screens: a splash, the readiness check, a short "Getting GAIA ready" stage on a local model, then chat.',
    ),
    (
        "tui",
        "Getting started › Setup in detail › The splash",
        "The first frame is GAIA's mascot over the wordmark and tagline, while the readiness\ncheck starts behind it, so a launch never opens on a blank terminal:\n\n```\n  [ GAIA mascot ]\n\nG A I A    Your local AI agent — by AMD\n\n  starting GAIA…\n```\n\nOn a terminal shorter than 32 rows or narrower than about 44 columns, the mascot is\ndropped and the frame is just the wordmark and tagline on one line.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › What the readiness check looks at",
        'Three things, in order, each depending on the one before: is `gaia-agent` on this\nPC, is the local model server (Lemonade) reachable, and do the models **load**. It\nstops at the first failure, since a missing model server makes "do the models load"\nmeaningless.\n\nAn all-green PC lands in chat without a keypress, naming the chat model on its way\nout. Because the last check loads the models, that takes a few seconds when they are\nalready in memory and longer right after a reboot: time the first message would\notherwise have spent.',
    ),
    (
        "tui",
        "Getting started › Setup in detail › Step 1: where should chat run?",
        "On a new PC nothing is broken yet; Lemonade and the models just aren't there. The\ncheck shows that as numbered steps, and the first is a question, asked before any\ndownload because the answer decides what gets downloaded:\n\n```\n  Setting up GAIA                                                    step 1 of 3\n  ──────────────────────────────────────────────────────────────────────────────\n  Step 1 of 3 — where should chat run?\n  Change it any time: p on this screen, /provider in chat.\n\n> 1. Local\n     Private and free: nothing leaves this PC. Speed depends on this PC.\n     Downloads ~6 GB of models. Setup picks the model that fits this PC's\n     memory.\n\n2. Fireworks AI\n   Fast on any PC. Conversations are sent to Fireworks AI, and usage is\n   billed to your key.\n   Needs a Fireworks AI API key. Downloads under 1 GB.\n\n3. AMD LLM Gateway\n   Fast on any PC. Conversations are sent to your organisation's AMD LLM\n   Gateway.\n   Needs your gateway key (and its URL). Downloads under 1 GB.\n\n  ──────────────────────────────────────────────────────────────────────────────\n  ↑/↓ move · p all providers · enter choose · esc back to the steps\n```",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Step 1: where should chat run?",
        "Move with `↑`/`↓` (or press `1`–`3`) and press `Enter`. When Lemonade is already\ninstalled, Local names the model setup would download and whether it fits this PC's\nmemory, by the same rule the provider panel uses. `esc` goes back to the list of\nsteps, where `Enter` reopens the question. If you chose a model on an earlier launch,\nor started with `--model` or `--use-claude`, the question is skipped. When the AMD\ngateway can't be reached (no AMD network or VPN), its option is greyed out and says\n\"No network available\"; connect, then press `r`.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Step 2: the model server",
        "Every choice installs Lemonade next: it runs local models, and for a cloud provider\nit routes the requests and computes the embeddings that document search and memory\nuse.\n\n- **Local:** step 2 installs Lemonade, step 3 opens **Choose your models**, and\n  nothing downloads until you press `Enter` there.\n- **Fireworks AI** or **AMD LLM Gateway:** step 2 installs Lemonade. Step 3 opens that\n  provider's key form; paste the key, pick a model, and setup downloads only the\n  embedding model. No local chat model is downloaded.\n\n```\n  Setting up GAIA                                                    step 2 of 3\n  ──────────────────────────────────────────────────────────────────────────────\n    [ok]  GAIA agent          C:\\Users\\you\\.gaia\\bin\\gaia-agent.exe\n  > [ ]   Lemonade            Step 2 of 3 — install the local model server (~1 min)\n          Lemonade runs AI models on this machine and routes chat to the\n          provider you pick. Setup installs it privately for GAIA — nothing\n          system-wide.\n          enter start step 2\n    [ ]   Language model      Step 3 of 3 — download the models (~6 GB)\n  ──────────────────────────────────────────────────────────────────────────────\n  enter start step 2 · p AI provider · r re-check · d details · esc back\n```",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Step 2: the model server",
        "Press `Enter` and the step runs right there; the line under the row says what is\nhappening in words, never a log line. The Lemonade step installs Lemonade and\ndownloads nothing, and so does every retry of it and the key on a Lemonade row that is\ninstalled but not running. `p` opens the full provider panel at any point on the\nflagship agent, to pick a specific model rather than the default.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Step 3: choose your models",
        "`Enter` on the last step opens the plan before anything downloads. The models, the\nGPU memory, the download and the test are parts of that one step, so the header keeps\nthe checklist's count. Models are grouped by job, and each row gives its size still to\ndownload, whether GAIA verified it, whether it fits this PC's memory, and which is\nrecommended. The free space on the drive Lemonade stores models on is underneath.\n\n```\n  Choose your models                                 step 3 of 3 · part 1 of 3\n  ────────────────────────────────────────────────────────────────────────────\n  Chat\n  > (•) Qwen4 35B A3B          Verified 37.1 GB   * recommended\n        Answers your chats and reads images. Needs about 41.6 GB of memory;\n        this PC has 48.0 GB for models.\n    ( ) Gemma 4 E4B            Verified 6.0 GB\n    ( ) gpt-oss 20B            Untested 12.1 GB\n    ( ) gpt-oss 120B           Untested 63.4 GB   [!] won't fit\n  Reading images\n  Handled by Qwen4 35B A3B · Nothing more to download\n    Choose a different vision model\n  Documents and memory\n    [x] EmbeddingGemma 300M    Verified 330 MB    * recommended\n  Optional extras (off by default)\n    [ ] Speech to text                  1.6 GB\n    [ ] Text to speech                  330 MB\n    [ ] Creating images                 6.5 GB",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Step 3: choose your models",
        "  Default chat: Qwen4 35B A3B\n  [ ] Keep trying if the connection drops (up to 2 minutes)  t\n  Download 37.4 GB · free on C: 200.0 GB · after 162.6 GB\n  Also downloads Model runtime, Python packages. Press v to see everything.\n  ────────────────────────────────────────────────────────────────────────────\n  a recommended · v everything · space choose · enter continue · esc back\n```\n\n**Verified** models passed GAIA's evaluations. **Untested** ones are at your own\nrisk: they may run, but tools, documents or images might not work well.\n\nPicking a chat model updates the rest:\n\n- The model it replaces stops downloading, unless it is already on this PC.\n- A chat model that reads images needs no separate vision model. With any other chat\n  model, Gemma is picked for that job. **Choose a different vision model** opens the\n  others, and **Skip for now** leaves it off until you need it.\n- Gemma can't take image creation, so **Creating images** is unticked and stays off\n  with the reason on screen. Choose a larger chat model to use it.\n\nOptional extras are off by default. Tick one and setup downloads and tests it with the\nrest.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Step 3: choose your models",
        "| Key | What it does |\n|---|---|\n| `space` | Choose the model under the cursor for its job, or tick a box. On a model already in Lemonade, make it the chat model |\n| `v` | List everything coming to this PC, with its size and where it comes from, before anything starts |\n| `c` | Choose the chat model from the ones picked and the ones already in Lemonade (FLM/NPU models included) |\n| `l` | Show or hide the models already in Lemonade |\n| `a` | Back to the recommended set |\n| `t` | Keep trying for up to 2 minutes when the connection drops, instead of failing straight away (off until you turn it on) |\n| `d` | The raw facts behind the screen: memory, model drive, fit reasons |\n| `Enter` | Continue |\n| `Esc` | Back to the steps. Coming back finds the ticks and the chat model as you left them |",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Warnings on the model list",
        "Unticking never deletes a model. Every warning is a caveat with numbers, not a block:\n\n- **Won't fit:** `[!] Needs about 27.1 GB; this PC has 16.0 GB`. `Enter` asks\n  `Needs about 27.1 GB; this PC has 16.0 GB. y download anyway · n pick another`.\n- **Disk:** when the selection needs more than is free, the line says how much to\n  free and the one model to untick that would make it fit, and `Enter` becomes\n  `continue anyway`.\n- **Vision:** with a chat model that can't read images and no vision model, GAIA\n  can't read images or screenshots. It asks before downloading one.\n- **Fit unknown:** `[?] fit unknown` when GAIA can't judge the fit. If the PC's\n  memory is known but the model's need isn't, it says GAIA doesn't know how much\n  memory this model needs. If GAIA couldn't read the PC's memory, it says so. It\n  never shows a guessed number.\n\nThe one thing that stops `Enter` is no chat model at all with chat on this PC: the\nscreen says \"Pick at least one chat model, or choose a cloud provider in step 1.\" A\ncloud provider downloads only the embedding model.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Give the GPU more memory",
        "On a PC with an integrated GPU (Strix Halo class), where a bigger GPU share would let\na model you ticked fit, or GAIA's default chat model for the PC (unticked at first\nbecause it doesn't fit yet), the next part is **Give the GPU more memory**: the split\nnow, a target in GB of GPU memory (`←`/`→`), and what it unlocks. It needs\nadministrator rights and a restart, and asks first (`n` is the default). Where GAIA\ncan't change the setting itself (Windows), `Enter` shows the exact steps in AMD\nSoftware and the one value to enter there, as AMD Software shows it (`c` copies it),\nand \"I've done this\" re-reads the split instead of trusting it. `s` skips it. `/gpu`\nin chat opens the same screen later.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Downloading",
        'One row per model, then everything else setup fetches, each with its size and where\nit comes from. Models show real progress. The other pieces report only their state:\nWaiting, In progress, Ready, Failed or Already here.\n\n```\n  Downloading models                                 step 3 of 3 · part 2 of 3\n  ────────────────────────────────────────────────────────────────────────────\n  > [..] ⣟ Qwen4 35B A3B        ██████▎░░░░░░░░░░░  2.1/37.1 GB  149 MB/s  4 min\n    [ ]    EmbeddingGemma 300M  queued · 330 MB · From huggingface.co/google/…\n  Overall █▉░░░░░░░░░░░░░░░░░░░░░░░░░░░░░ 6% · 2.1/37.4 GB · about 4 min left\n  [ok] GAIA\'s model server  Ready · 7 MB · From github.com/lemonade-sdk/lemon…\n  [..] Model runtime        In progress · 141 MB · From github.com/ggml-org/l…\n  [ ]  Python packages      Waiting · Size shown when it starts · From pypi.o…\n  [ok] GAIA agent           Already here · Size shown when it starts · From h…\n  [x] Keep trying if the connection drops (up to 2 minutes)  t\n  Leaving this screen cancels the download. Finished models stay.\n  ────────────────────────────────────────────────────────────────────────────\n  t keep trying · d details · c cancel · esc back\n```\n\nEach row names its state in words: queued, downloading, checking that it loads,\nready, failed, cancelled, or downloaded but not checked yet (setup stopped before its\nload check; the model is kept, and `R` checks it). Speed and time left appear after 10\nseconds of data ("Estimating…" before), and a download with no data for 15 seconds\nsays so.',
    ),
    (
        "tui",
        "Getting started › Setup in detail › Downloading",
        "- `c` stops it, asking first once over 1 GB is in. Finished models and partial files\n  stay, and `r` on a stopped row (or `R` for all of them) resumes where it stopped.\n- A failed row says why: the download server couldn't be reached, the disk filled up\n  (with how much to free), or the model downloaded but didn't load. `r` retries it. A\n  model that didn't load is deleted and downloaded again only after you confirm.\n- `Esc` leaves, which cancels the download.\n\nModel names, sizes and these sentences read the same as in the desktop app.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Testing everything",
        "A download isn't proof it works, so the last part runs each job for real: the model\nserver answers, the chat model loads and answers, the vision model names a test\nimage's colour, the embedder makes an embedding, each extra you ticked does its job,\nand GAIA answers one real chat on the model your chat will open on. Each test is a\nrow, and setup is ready only when the ones it needs have passed.\n\n```\n  Testing everything                                 step 3 of 3 · part 3 of 3\n  ────────────────────────────────────────────────────────────────────────────\n  Tests done: 2 of 2 ██████████████████████████████ 100%\n  [ok] Model server answers                                   Passed, 3 s\n  [!]  Chat: loads and answers · Qwen4 35B A3B                Failed\n        Lemonade answered 500: llama-server exited while loading the model.\n\n  Something didn't work, so GAIA isn't ready yet. Your downloads are safe.\n  Press x to download Qwen4 35B A3B again.\n  ────────────────────────────────────────────────────────────────────────────\n  m choose another model · x download again · r test again · esc back\n```\n\nA failed test shows its real error and holds the step: `r` tests again, `m` goes back\nto choose another model, and `x` replaces a broken model after you confirm, then tests\nit. When the PC is short of free memory, the screen says so and offers no new copy,\nbecause one wouldn't help. An optional extra that fails doesn't hold setup; the\nsummary says which one and why.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Testing everything",
        'Once the tests pass, a summary names the chat, vision and documents models and\nanything left out; `Enter` starts GAIA. When every model is already on the PC, `Enter`\nreads **test and start**: nothing downloads, and the tests still run before the\nsummary ("Everything is already on this PC."). `m` on the summary reopens the choice.\n\nWhen setup finishes, the check loads the models once (the chat model, and the\nembedding model that document search and memory use) and only then says it is ready:\n\n```\n  Setup finished and the models load. Chat runs on Gemma-4-E4B-it-GGUF (5.6 GB,\n  on this machine). Press enter to start GAIA.\n```',
    ),
    (
        "tui",
        "Getting started › Setup in detail › Use a Lemonade you already run",
        "If this PC already runs a Lemonade Server (v2026.44.1 or newer) on its default port,\nthe Lemonade row offers it instead of step 1: press `f` to use it, or `g` to install\nGAIA's own (saved once GAIA's server is installed and running). Using yours keeps one\nserver and one copy of each model on the PC. A server that needs an API key shows the\n`gaia lemonade connect` command that saves the key. The choice is remembered.\n\nGAIA never changes your server's setup: it doesn't register cloud providers or hand it\nkeys, and `/provider` uses a provider only if your server already has it. Setup\ndownloads only the models your server lacks. To switch back, run\n`gaia config set lemonade_mode gaia` (refused until GAIA's own server is installed;\n`gaia init --gaia-lemonade` does both). See\nUse a Lemonade you already run.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › When something is actually broken",
        "A real failure is marked `[!]` and says what to do. For example, a model that\ndownloaded but won't load:\n\n```\n  > [!]   Language model      user.embeddinggemma-300m-GGUF will not load\n          It is downloaded, but the model server could not start it, so\n          document search and memory will not work. Chat still does.\n          Stop GAIA's model server, then press r — it starts again with\n          current settings. If it still fails, attach the output of\n          `gaia diagnostics` to a bug report.\n          run:    gaia lemonade embedded stop\n          look:   https://github.com/amd/gaia/issues\n```\n\nAn embedding model that won't load doesn't stop the launch: `Enter` starts GAIA\nwithout document search and memory. A chat model that won't load does.\n\nIf `gaia-agent` itself is missing, the check stops on the first row and sends you to\nthe installer. The row has no `f`, because the app can't install its own agent:",
    ),
    (
        "tui",
        "Getting started › Setup in detail › When something is actually broken",
        '```\n  Setting up GAIA                                                   0 of 3 ready\n  ──────────────────────────────────────────────────────────────────────────────\n  > [!]   GAIA agent          not on this machine\n          gaia-agent is the program that does the thinking. Nothing runs without it.\n          Re-run the GAIA installer — it ships gaia-agent alongside gaia-cli.\n          run:   https://amd-gaia.ai/#install\n          look:  https://amd-gaia.ai/docs/guides/gaia\n    [ ]   Lemonade            —  checked once "GAIA agent" is fixed\n    [ ]   Language model      —  checked once "GAIA agent" is fixed\n  ──────────────────────────────────────────────────────────────────────────────\n  r re-check · d details · esc back\n```',
    ),
    (
        "tui",
        "Getting started › Setup in detail › An agent run by the background service",
        "An agent the background service supervises goes through the same screens, with more\nrows: background service, sidecar, Lemonade, and model. The flagship is one of these\nonce `gaia init` has installed it.\n\nIf the background service doesn't list the agent at all, the sidecar row names\n`gaia daemon restart`. The service reads its agent list only when it starts, so one\nstarted by an older GAIA doesn't see an agent installed since; the remedy also names\nthe install command (`gaia init` for the flagship) in case it is missing.\n\nWhen the service or the agent is simply not running (the usual state after a reboot),\nthe check starts it and shows `starting…` on that row, so the launch needs no\nkeypress. A start that fails keeps the row's error and remedy, and `f` tries again.\nNothing starts on its own when the service's port answers as something else, or when\n`LEMONADE_BASE_URL` points at another machine; those rows wait for `f`.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Markers and keys on the readiness check",
        "| Marker | Meaning |\n|---|---|\n| `[ok]` | Checked and working |\n| `[!]` | Checked and failed |\n| `[?]` | Tried, but couldn't establish an answer either way; not a pass |\n| `[ ]` | Not checked yet (waiting on the row above), or a first-run step setup hasn't done yet |\n| `[..]` | Checking now, or setup is working on this row |\n\nThe marker and the words carry the state on their own, so the screen reads the same on\na monochrome terminal or piped to a file.\n\n| Key | What it does |\n|---|---|\n| `f` | Apply the focused row's fix; shown only when that row has one (e.g. downloading the models) |\n| `r` | Re-check everything |\n| `d` | Toggle the raw answer the check got; paste this into a bug report |\n| `↑` / `↓` (or `k` / `j`) | Move between rows |\n| `Enter` | On a first-run step, start it. Otherwise continue anyway, offered only when nothing is outright broken |\n| `Esc` | **Quit.** There is no screen behind the check to go back to; the footer still shows this key as \"back\" |\n| `Ctrl+C` | Quit |\n\n`Enter` isn't offered while a row is failing outright. Press it anyway and the screen\nnames the blocker rather than starting a chat that can't talk. It *is* offered when a\nrow is merely unverified (`[?]`), since nothing there says anything is broken.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Getting GAIA ready",
        "On a local model, the first answer used to pay for starting the agent, loading the\nmodel and reading its ~10K-token instructions while you watched a spinner. That now\nhappens before the chat opens, with each step named:\n\n```\n  Getting GAIA ready\n\n✓ Starting the agent\n✓ Tidying memory\n✓ Indexing tools\n⣾ Loading Gemma-4-E4B-it-GGUF and reading its instructions  0:05\n\n  This happens once per session, so your first answer starts right away.\n  Type now — it's sent the moment GAIA is ready · Esc to show the chat\n```\n\nAnything you type meanwhile waits and is sent the moment GAIA is ready. `Esc` shows\nthe chat without stopping the warm-up. A remote model (Fireworks, the AMD gateway,\nClaude) has nothing to load, so the stage ends as soon as the agent has started. A\nlaunch with `--query` skips it, because the question pays for the same work.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Starting with --use-claude",
        "A session launched with `--use-claude` skips first-boot setup and doesn't start the\nlocal server: the flag exists to avoid the local backend, and an install would hold\nthe first answer behind a multi-minute wait. The chat says the server was not started\nand names what still needs it: document search, memory and the code index embed\nthrough Lemonade, which has no Claude equivalent. Run `gaia init --skip-chat-model`,\nor `/setup` in the chat, when you want those. `gaiacpp` has no Claude provider; see\nModels and agent program.",
    ),
    (
        "tui",
        "Getting started › Setup in detail › Next: what you can do",
        "Every feature, with something to try",
    ),
    (
        "tui",
        "What you can do",
        "Everything GAIA's terminal app does, in plain terms. Each entry says why you'd want it and gives you something to try.",
    ),
    (
        "tui",
        "What you can do › Ask and get answers › Ask anything",
        'Type a question in plain language and press `Enter`. GAIA plans the steps, uses the tools it needs, and answers.\n\n**Try:** *"What fills up this folder?"* · The chat screen',
    ),
    (
        "tui",
        "What you can do › Ask and get answers › Start from a suggestion",
        "The first screen offers up to four things to try, from the skills that need no setup. `Tab` picks one, `Enter` sends it.\n\n**Good for:** the first minute, when you're not sure what to ask. · The suggestions",
    ),
    (
        "tui",
        "What you can do › Ask and get answers › Research a topic",
        "`/research` and a topic: GAIA searches the web, reads the sources and writes a report that cites each page it read. Bare `/research` researches every message until you turn it off.\n\n**Try:** `/research` *the best time of year to visit Iceland* · Every command",
    ),
    (
        "tui",
        "What you can do › Ask and get answers › Watch it work",
        "Each step is one line in plain words, a plan shows as a checklist, and `Ctrl+O` shows every command and its full output. `Esc` stops it.\n\n**Good for:** trusting an answer, and catching a wrong turn early. · Reading a turn",
    ),
    (
        "tui",
        "What you can do › Ask and get answers › Keep typing while it works",
        "Thought of something else mid-answer? Press `Enter`. The running turn picks it up at its next step, so you don't wait for it to finish.\n\n**Good for:** long tasks, where waiting breaks your flow. · Type while GAIA works",
    ),
    (
        "tui",
        "What you can do › Ask and get answers › Skills",
        "Ready-made instructions for tasks such as reports, PDFs and code. GAIA picks one up when a request needs it, or type `/` and a skill's name to use it yourself.\n\n**Try:** `/pdf` *turn notes.md into a report* · Skills in the palette",
    ),
    (
        "tui",
        "What you can do › Ask and get answers › Open this guide",
        "`/guide` opens this guide in your browser and puts its address in the chat, for when you're on SSH.\n\n**Try:** `/guide` · Open this guide",
    ),
    (
        "tui",
        "What you can do › Work with your files › Work in the folder you're in",
        'GAIA reads the folder you started it in without asking, and saves what it makes there. Files it creates are listed under the answer; `Ctrl+F` opens the newest.\n\n**Try:** *"Summarize the contracts in ./contracts into a spreadsheet."* · The chat\'s folder',
    ),
    (
        "tui",
        "What you can do › Work with your files › Drop in a file or a screenshot",
        "Drag a file or folder onto the terminal and its path lands in the composer. `Ctrl+V` pastes a screenshot as a file GAIA can read.\n\n**Good for:** asking about something without typing its path. · Keys",
    ),
    (
        "tui",
        "What you can do › Work with your files › See every edit",
        "Writes and edits show as a compact diff with line numbers, so you see exactly what changed.\n\n**Good for:** letting GAIA fix code while you review it. · Reading a turn",
    ),
    (
        "tui",
        "What you can do › Work with your files › Copy what you need",
        "`Ctrl+Y` copies the answer, `Ctrl+B` the last code block, `/copy` any message, `/copy all` the whole chat as markdown.\n\n**Good for:** pasting a result straight into your editor. · Copy and the mouse",
    ),
    (
        "tui",
        "What you can do › Work with your files › Pick up where you left off",
        "`/sessions` lists your past chats, the ones waiting on you first. Reopen one and the model remembers what was said.\n\n**Try:** `gaia-cli --resume` · Reopening a session",
    ),
    (
        "tui",
        "What you can do › Stay in control › It asks first",
        "Before GAIA runs a command or changes a file, it shows what and where. `y` once, `a` always for this session, `n` no.\n\n**Good for:** letting GAIA work in your project while you keep the final say. · When the agent asks first",
    ),
    (
        "tui",
        "What you can do › Stay in control › Trust a folder",
        "Workspace mode lets edits and commands run without asking in one folder, the commands in a sandbox with no network (Linux, for now).\n\n**Try:** `/workspace always` · Workspace mode",
    ),
    (
        "tui",
        "What you can do › Stay in control › Local or Cloud",
        "`/mode local` keeps chat on this PC; `/mode cloud` uses Fireworks AI or the AMD LLM Gateway. Each remembers its own model.\n\n**Good for:** private work locally, heavier work in the cloud. · Local or cloud",
    ),
    (
        "tui",
        "What you can do › Stay in control › Switch models",
        "`/model` lists what you can switch to, `/models` manages what's on this PC, and `/provider` connects a cloud provider.\n\n**Good for:** matching the model to the task. · Switch models",
    ),
    (
        "tui",
        "What you can do › Stay in control › See what a session costs",
        "`/cost` shows time, steps, tokens and dollars, measured, never estimated. On a billed cloud model the spend rides the status bar.\n\n**Good for:** no surprise bills. · What a session costs",
    ),
    (
        "tui",
        "What you can do › Stay in control › Watch the context",
        "The status bar shows how full the model's context is, and warns before old turns leave its view. `/context` shows what fills it.\n\n**Good for:** knowing when to start a fresh chat. · How full the context is",
    ),
    (
        "tui",
        "What you can do › Stay in control › Choose how much of GAIA runs",
        "`/features light`, `balanced` or `full`, or `/features auto` to let GAIA choose for this PC. Lighter uses less memory.\n\n**Good for:** PCs with less memory. · Choose how much of GAIA runs",
    ),
    (
        "tui",
        "What you can do › Stay in control › Fast and light, or Full-featured",
        "`/agent gaiacpp` runs the native agent: quick to start, light on memory. `/agent gaiapy` runs the Python agent, with every tool.\n\n**Good for:** a lighter footprint when you don't need every feature. · Which agent program answers",
    ),
    (
        "tui",
        "What you can do › Connect and extend › Connectors",
        "`/connectors` lists your connected apps (Gmail, Slack, GitHub…) and their accounts, and adds, removes or reconnects them.\n\n**Good for:** asking about your inbox without leaving the terminal. · Every command",
    ),
    (
        "tui",
        "What you can do › Connect and extend › Automations, Slack and Discord",
        "`/automations` lists the reminders and alerts GAIA runs on its own. `/slack` and `/discord` let you message GAIA from your phone.\n\n**Good for:** asking your PC a question from anywhere. · Every command",
    ),
    (
        "tui",
        "What you can do › Connect and extend › Read aloud and images",
        "`/read-aloud` reads the last reply in a voice on this PC (Windows and Linux). `/image` sets how GAIA creates pictures.\n\n**Good for:** listening while you do something else. · Read aloud",
    ),
    (
        "tui",
        "What you can do › The app itself › Guided setup",
        "The first launch asks where chat should run, recommends models that fit, shows sizes before anything downloads, and tests it all.\n\nFirst-time setup",
    ),
    (
        "tui",
        "What you can do › The app itself › A clear readiness check",
        "Every launch checks the agent, the model server and the models, and lands in chat when all is well. A problem says what to do, and `f` fixes it where it can.\n\nSetup in detail",
    ),
    (
        "tui",
        "What you can do › The app itself › Updates on your terms",
        "`/update` checks and installs; pin a version, go back to the last one, or turn on updates when you quit.\n\nUpdates",
    ),
    (
        "tui",
        "What you can do › The app itself › Works anywhere a terminal does",
        "Over SSH, in tmux, on a PC with no desktop. Colours adapt to your terminal, and motion turns off on request.\n\nSettings",
    ),
    (
        "tui",
        "What you can do › The app itself › Works anywhere a terminal does › Ready to try it?",
        "Getting started takes a few minutes, plus the model download",
    ),
    (
        "tui",
        "Chat and sessions",
        "Type, press `Enter`, and watch GAIA work one step at a time. Everything here works from the keyboard; the mouse is optional.",
    ),
    (
        "tui",
        "Chat and sessions › The chat screen",
        "The header says which agent answers and where chat runs; the first screen suggests a few things to try.\n\n```\nGAIA │ agent gaia v0.2.0 │ Local · Gemma-4-E4B-it-GGUF\n────────────────────────────────────────────────────────────────────────────────\nWelcome to GAIA\nConnected to: agent gaia v0.2.0 (GAIA core 0.25.0)\n\nTry one: Tab to select, Enter to run\n  1  Today's tech news in brief\n  2  Research a topic, with sources\n  3  What fills up this folder\n  4  Book recommendations\n\nAsk a question, or type /help for what else this can do.\n────────────────────────────────────────────────────────────────────────────────\n┃ Ask anything... (Enter to send, Ctrl+C to quit)\n  ● agent gaia v0.2.0 connected                                     Ctrl+C quit\n```",
    ),
    (
        "tui",
        "Chat and sessions › The chat screen › The suggestions",
        "Up to four, one per skill the agent has that works without further setup (no file,\nlink or connected account needed first). With an empty composer, press `Tab` to\nselect one, then `Enter` to send it. `Tab` cycles through the list; `Esc` or typing\nreturns to the composer. Digits are always text. On a local model the list moves into\nthe line that says the model is ready and stays selectable until your first message.\nThe list comes from the skills the agent reports when it starts, built-in ones\nincluded, so it costs no model call.",
    ),
    (
        "tui",
        "Chat and sessions › The chat screen › The header",
        "The `agent <id>` segment is always the stable id, lowercased: the same string\n`--agent <id>` takes, so you can read it off the header and pass it back. The version\nbeside it is the one the running agent reports about itself, and the welcome line\nadds the GAIA core it runs on. An agent too old to report a version gets no number at\nall, rather than one read from an install record that can name a different build.\nOn a narrow terminal this segment is the first thing to give way, never the model\nchip next to it. `(Fast and light)` after it means `gaiacpp` is answering; see\nWhich agent program answers.\n\nThe model chip says where chat runs, **Local** or **Cloud**, then names the chat model\n(a cloud model with its provider: `Cloud · Fireworks AI · glm-5p3-flash`). It does so\nfrom the moment the chat opens: the model the startup check loaded, until the agent\nreports the one it actually runs.",
    ),
    (
        "tui",
        "Chat and sessions › The chat screen › Your model is remembered",
        "The model you last picked is restored on the next launch, and the status bar says\n`restoring <model>…` until it is; if it can't be, the chat says so in one line and\nopens the provider picker. See\nYour model is remembered.\n\nOnce setup has installed the flagship as a hub package, the app reaches it through\nthe background service. `/model` and `/provider` work the same there: the switch is\nchecked against the models Lemonade serves, the header names the new model, and your\nnext message runs on it. It is remembered once that message completes; if the agent\nrefuses the model, the previous one comes back. Neither command is ever sent to the\nagent as a question. An agent too old to switch models mid-chat says so and names the\nupdate command.",
    ),
    (
        "tui",
        "Chat and sessions › After an update",
        "The first start after an update to a final release opens with a short note of what's new, once.",
    ),
    (
        "tui",
        "Chat and sessions › After an update › How the note works",
        "```\nUpdated to v0.28.0 — here's what's new\n• Choose Local or Cloud instead of a model\n• Ask GAIA how to use GAIA\nFull notes: https://amd-gaia.ai/docs/releases/v0.28.0\n```\n\nAn update that skipped releases lists each under its version, newest first, up to\nthree, and links the rest. A release candidate, a development build, a fresh install\nand going back to an older version show nothing. The note is a line in the\nconversation, not a prompt: it never takes the keyboard, and `/clear` removes it. The\nterminal app and the desktop app share one record in\n`~/.gaia/whats_new.json`, so whichever starts first after an update shows the list and\nthe other doesn't repeat it. If the list built into the binary can't be read, the note\nstill names the version and links its notes, and the reason goes to the app's log.",
    ),
    (
        "tui",
        "Chat and sessions › Reading a turn",
        "Each thing GAIA does is one line that says what it did in plain words. `Ctrl+O` shows every step in full: the command or code, its timing and its whole outcome.\n\n```\n  ● I'll read each contract first, then build the register.\n  ● Read 4 files · 17s\n    └ msa_acme.docx, nda_beta.docx, sow_gamma.docx, … 1 more\n  ● Extract clause terms into a table · 4.0s\n    └ Run a 6-line Python script\n    └ error: KeyError: 'Term'\n\n  ⣟ Install the spreadsheet library… (2m 4s)\n```\n\nWhen it finishes, the files it made are listed under the answer with a look inside each, and one line sums the turn up:\n\n```\n  Eight contracts reviewed. Three carry uncapped liability; …\n\n  Created\n    contract_review.xlsx  18 KB · 3 sheets: Register (9 rows), Clauses (65 rows), Summary\n    summary.md            1 KB · 212 words\n  ✓ Read 4 files · ran 1 Python script · 43s · ↓ 9.8k tokens\n```",
    ),
    (
        "tui",
        "Chat and sessions › Reading a turn › Steps, dots and failures",
        "- **What a line says** comes from, best first: a description the model wrote with the\n  call, the goal the agent announced before it, then a summary built from the call\n  itself (`Run a 42-line Python script that reads 3 spreadsheets`,\n  `Search the web for 'FDIC Q2 2026'`). Placeholder text such as a plan's \"Following\n  the plan to …\" headline is never shown.\n- **The dot** is green when a step is done, grey while it is in progress, and red only\n  for a failure that ended the work. The words say the same, so nothing depends on\n  colour.\n- **A failed step** keeps its reason under it, remedy included. While the turn runs it\n  reads `error` and stays calm, since the agent may fix it and try again. Once a later\n  run of the same file or the same command succeeds, it is one calm line that reads\n  `error, retried`. The same command means every command in a `&&`, `||` or `;` chain,\n  in the same folder, with the same arguments; added switches like `--user` and the\n  right side of a pipe don't count. A step with no file or command to match, such as a\n  web fetch or a query, is never marked retried. A failure nothing recovered turns red\n  and reads `✗ failed` when the turn ends.\n- **Writes and edits** show a compact diff: line numbers, `+` and `-`, the code in\n  colour, cut with `… N more lines`.\n- **A long turn** folds its middle once it has more than eight steps:\n  `… 23 more actions · Ctrl+O to expand`.\n- **A confirmation** asks once, in the prompt pinned above the composer. A plain yes\n  adds nothing to the step; `denied`, a timeout, or an \"always\" grant stays on it.",
    ),
    (
        "tui",
        "Chat and sessions › Reading a turn › The chat's folder and paths",
        "The folder you started GAIA in is the chat's folder, the same as `gaia -p`. GAIA\nlooks there first and reads files in it, and in the folders under it, without asking.\nA file anywhere else asks first, and saying yes lets GAIA use that file for the rest\nof the chat. Started from your home folder or a drive root, that is everything under\nit, so start GAIA in the folder you are working in.\n\nA file you name without a full path, such as `note.txt` or `src/app.py`, is read from\nand saved to that folder, and the project map is of the\nproject it is in. Paths are shown relative to it, or under `~`; a path that is still\nlong keeps its end.",
    ),
    (
        "tui",
        "Chat and sessions › Reading a turn › Plans and helpers",
        "- **A plan** shows as a checklist right above the running step: `✓` done, `▸`\n  running, `○` still to do, with `Plan · 1 of 3 done` on top. It updates in place, and\n  a new plan replaces the old one rather than adding a second list. A long plan keeps\n  the running step in view and folds the rest into `… N more`.\n- **Work handed to helpers** is one step. When the agent splits a job into several\n  read-only tasks, the status line counts them off as they end:\n  `Handing 4 tasks to helpers · 2 of 4 done`, then `, 1 failed` once one has. When all\n  are back, the line under the step says how it went: `3 of 4 helpers finished, 1\n  failed.` That line is amber when some helpers failed or stopped short but others\n  answered, and the step reads `failed` in red only when none did. `Ctrl+O` lists each\n  helper under it (`✓` finished, `~` stopped short, `✗` failed) with its task and the\n  first line of what it found, or why it stopped.",
    ),
    (
        "tui",
        "Chat and sessions › Reading a turn › Sources, where it ran, and files it made",
        "- **Where the turn ran** is the quiet line under the summary of any turn that used\n  tools: `ran on this PC`, or the cloud provider's name when the model runs remotely,\n  then what went online: `read 3 pages from nps.gov and 1 more site · 1 document`. An\n  answer that used no tools gets nothing added.\n- **Sources** lists the web pages and documents an answer drew on, each a link your\n  terminal can open. If every web search and page fetch failed, a `[!]` line says the\n  answer could not get live data, so it isn't mistaken for a sourced one.\n- **Each file in the Created list is a link.** In a terminal that supports them\n  (Windows Terminal, iTerm2, WezTerm, kitty), clicking one opens the file. `Ctrl+F`\n  opens the newest one from the keyboard, and `Ctrl+G` shows the newest generated\n  image or audio file in its folder. Neither works over SSH; use the path on the\n  remote machine instead.",
    ),
    (
        "tui",
        "Chat and sessions › Type while GAIA works",
        "The composer stays live while GAIA answers. Press `Enter` and the message goes to the turn already running: GAIA picks it up at its next step and answers it alongside what it was doing.",
    ),
    (
        "tui",
        "Chat and sessions › Type while GAIA works › What Enter does mid-turn",
        "Nothing is interrupted and no second turn starts, so you don't wait out a five-minute\ntask to ask a one-line follow-up. The row under the composer says which of two things\n`Enter` will do:\n\n| Row | Meaning |\n|---|---|\n| `⏎ sends to the running turn` | The agent takes it now |\n| `⏎ queues` | It goes out when this turn ends: a slash command, or an agent too old for mid-turn input |\n| `⏎ sending · …` | In flight; it appears in the conversation once the agent has it |\n\nYour message enters the transcript only once the agent received it. If delivery fails\nyou are told why, and the text goes back to the queue (or to the composer, if the turn\nhas already ended) rather than disappearing. Mid-turn messages need agent contract\n2.15 or newer; on an older one `Enter` queues, and the app says so with the command to\nupdate.\n\n`Esc` stops the turn and the agent keeps its session. Press it again to stop at once;\nan agent the app runs itself is then restarted without its loaded skills or grants.",
    ),
    (
        "tui",
        "Chat and sessions › Copy and the mouse",
        "Drag to select and copy with your terminal's own keys, as in any terminal. `Ctrl+Y` copies the whole answer, `Ctrl+B` the last code block, and `/copy` lets you pick any message.",
    ),
    (
        "tui",
        "Chat and sessions › Copy and the mouse › Selecting more than the screen, and clicking links",
        "By default the mouse belongs to your terminal, so you drag to select text and copy and\npaste with your terminal's keys (`Ctrl+Shift+C` / `Ctrl+Shift+V`, `Cmd+C` / `Cmd+V`,\nor right-click). The wheel still scrolls the conversation: GAIA turns on your\nterminal's alternate scroll mode, which sends each wheel tick as `↑` / `↓`. Your\nterminal's selection only covers what is on screen, though: dragging past the top or\nbottom doesn't scroll. To select something longer, press `Ctrl+T` to hand the mouse to\nGAIA, or copy without the mouse with `Ctrl+Y`, `/copy` or `/copy all`. The status bar\nshows the `Ctrl+T` hint either way. Commands and keys\nlists what each mouse action does.",
    ),
    (
        "tui",
        "Chat and sessions › The command palette",
        "Type `/` on an empty line and every command appears with a one-line description. Keep typing to narrow it, `↑`/`↓` to move, `Enter` to run, `Esc` to close.\n\n```\n         ╭────────────────────────────────────────────────────────────╮\n         │  Slash Commands                                            │\n         │  ────────────────────────────────────────────────────────  │\n         │  /mo▏                                                      │\n         │                                                            │\n         │  ▸ /model   Switch the model this session runs on (gaia …  │\n         ╰────────────────────────────────────────────────────────────╯\n```",
    ),
    (
        "tui",
        "Chat and sessions › The command palette › Skills in the palette",
        "Installed skills follow the commands, one `/<skill-name>` row each; when the list is\ntaller than the window it scrolls to keep the selection in view. Picking a skill row\nruns it with no request, and the agent asks what it needs; to give the request up\nfront, type the name, a space, then the request. The rows are the skills the agent\nitself reports, built-in ones included, on a local or a cloud model alike; `/skills`\nreads the list again. See Skills.",
    ),
    (
        "tui",
        "Chat and sessions › The command palette › The palette with a mouse, and follow-up questions",
        'A `/` typed mid-sentence is just a slash; the palette opens only on an otherwise-empty\nline. `Esc` closes it without touching the composer or cancelling a running turn.\nHovering a row moves the selection there, and clicking the row that is already\nselected runs it (the common case, since hovering already selects). Clicking outside\nthe box closes it, same as `Esc`. None of this needs a mouse.\n\nWhen the agent asks a follow-up question mid-turn ("Gmail or Outlook?", say), its\noptions work the same: `↑`/`↓` (or `Tab`) to move, a number key to pick one directly,\n`Enter` to answer, and the mouse as in the palette. `Esc` cancels the turn rather than\nthe question, since abandoning it is the only way out once it is up.',
    ),
    (
        "tui",
        "Chat and sessions › The command palette › What counts as a command",
        "With the GAIA agent, a line that starts with `/` and one word is read as a command and\nis never sent to the model. If it is not a command or an installed skill, the answer\nis `Unknown command /name; /help lists commands`. The word may hold letters, digits,\n`-` and `_`, in any case, so `/Help` runs `/help`. A path such as `/etc/hosts` or\n`/Users/me/notes.txt summarise this` has a second `/` and is sent as a message. A\nsingle-folder path on its own (`/tmp`) looks like a command: start the message with\nanother word (`look at /tmp`) to send it.\n\nCommands the current agent can't run drop out of `/help` and the palette on their own.\nCommands and keys says which.",
    ),
    (
        "tui",
        "Chat and sessions › The command palette › Switching to another agent with /agents",
        "`/agents` lists the agents installed on this PC. Picking one reconnects in place and\nre-runs the readiness check for it; the transcript stays on screen with a divider\nnoting the switch, but the new agent never sees the conversation above that line.\n`Esc` in the picker returns to the chat you were in; it doesn't quit.",
    ),
    (
        "tui",
        "Chat and sessions › How full the context is",
        "Local models see a limited window, so the status bar shows how full it is after each answer: `ctx 41%`. `/context` prints what fills it.",
    ),
    (
        "tui",
        "Chat and sessions › How full the context is › When the context fills up",
        "The figure counts what the model sees before older turns leave its view, so 100% is\nthe point where they start to drop. Past 80% it reads `ctx 86% nearly full` and stays\nvisible ahead of the scroll hints; on a narrow terminal it is the first thing to give\nway. `/context` splits it into instructions, tool definitions, conversation, files\nand pages, and other tool calls and results. The meter needs an agent the app launches\nitself, such as the flagship; an agent reached through the background service doesn't\nreport it yet, so there the meter stays hidden.\n\nOnce the history is three quarters of the way there, one line under the answer says\nwhich turns the next messages will push out of the model's view, oldest first. It is\nsaid again only when that list grows:\n\n```\n  [!] Context is nearly full: the next messages push the oldest 2 turns, from \"Review the 8\n  contracts in ./contracts and build…\" out of the model's view. It stays saved, and GAIA can\n  recall it if you ask.\n```\n\nTurns that leave the view stay in the session's saved history, and GAIA's memory and\ndocument search are how it finds them again.",
    ),
    (
        "tui",
        "Chat and sessions › Reopening a session",
        "Quitting doesn't lose a conversation. `/sessions`, or launching with `gaia-cli --resume`, lists your recent sessions; pick one with `Enter` and carry on where you left off.\n\n| Status | Means |\n|---|---|\n| `waiting on you` | Paused on a permission prompt in another window. Listed first |\n| `running` | A turn is in progress in another window |\n| `done` | The last turn finished |\n| `failed` | The last turn ended in an error |\n| `stopped mid-turn` | GAIA closed before the last turn finished |",
    ),
    (
        "tui",
        "Chat and sessions › Reopening a session › What reopening does",
        'The conversation is redrawn and the agent restarts on that session, so the model\nremembers what was said, not just the screen. It starts with no "always" answers,\nneither the ones from the chat you left nor any given in that session before.\n`gaia-cli --resume=<id>` reopens one directly; a unique prefix of the id is enough.\n\n- A session still open in another window can\'t be reopened until you close it there.\n- If a turn is still running when you pick a session, GAIA asks first: `s` stops the\n  turn and switches (the new chat says which turn it stopped), `k` or `Esc` keeps it\n  running.\n- A session you only just left in this window may take a few seconds to finish\n  saving; GAIA says it is still closing and reopens it as soon as it can.\n- If `GAIA_HISTORY_FILE` pins GAIA to one transcript, every launch keeps using that\n  file and `--resume` refuses to run until you unset it.',
    ),
    (
        "tui",
        "Chat and sessions › Reopening a session › Which sessions are listed",
        "The list shows chats only; `a` in the list (or `/sessions all`) adds eval and\nscheduled runs. Sessions are kept by the GAIA agent the app starts itself, under\n`~/.gaia/tui/history/`. When the agent is an installed binary that runs through the\nbackground service instead, it doesn't keep them yet: `/sessions` and `--resume` say\nso rather than showing an empty list. `gaiacpp`, the Fast and light agent, doesn't\nkeep sessions yet either: `--resume` with it stops and names Full-featured to use\ninstead, and so does `/sessions`. `/retention` sets how long chats are kept; see\nCommands and keys.",
    ),
    (
        "tui",
        "Chat and sessions › Open this guide",
        "Type `/guide` and this guide opens in your browser. The address also appears in the chat, so over SSH, where no browser opens, you can open it on your own PC.",
    ),
    (
        "tui",
        "Chat and sessions › Open this guide › Next: every command and key",
        "The full list, in one place",
    ),
    (
        "tui",
        "Commands and keys",
        "You don't need to learn these: type `/` for the commands with a line on each, or `/help` for the keys. This page is the full list, for when you want it.",
    ),
    (
        "tui",
        "Commands and keys › Keys",
        "| Key | What it does |\n|---|---|\n| `Enter` | Send. Mid-answer it goes to the turn already running; see Type while GAIA works |\n| `Alt+Enter`, `Ctrl+J` | New line in the composer |\n| `Ctrl+Backspace`, `Alt+Backspace`, `Ctrl+W` | Delete the word before the cursor. A terminal that sends `^H` for plain Backspace (PuTTY's \"Control-H\" setting, `stty erase ^H`) deletes a word with Backspace too; set it to send `DEL` |\n| `Ctrl+Delete`, `Alt+Delete`, `Alt+D` | Delete the word after the cursor |\n| `Esc` | Idle: clear the composer. Answering: stop the turn; the agent keeps its session. Press again to stop at once; an agent the app runs itself is then restarted without its loaded skills or grants |\n| `Ctrl+C` | Quit |\n| `Shift+Tab` | Change the permission mode: ask → accept edits → workspace → full access. See Permission modes |\n| `↑` / `↓`, `PgUp` / `PgDn` | Scroll the conversation one line / one page |\n| `Home` / `End` | Jump to the top / bottom, if the composer is empty |\n| Drag and drop a file or folder | Its path lands in the composer, quoted by your terminal if it has spaces |\n| `Ctrl+V` | Paste text, or a clipboard **image** (a screenshot), which is saved to a temp file and its path inserted |\n| `Ctrl+Y` | Copy the whole answer |\n| `Ctrl+B` | Copy the last code block in the answer |\n| `Ctrl+O` | Show every step in full (each call's command or code, its timing, its full outcome, the turn's metrics) or fold it back to one line per step |",
    ),
    (
        "tui",
        "Commands and keys › Keys",
        "| `Ctrl+F` | Open the newest file a turn created: a document (spreadsheets, documents, decks, PDFs, text, images) or a generated image or audio file. Not over SSH; use the displayed path on the remote machine |\n| `Ctrl+G` | Show the newest generated image or audio file in its folder. Not over SSH |\n| `Ctrl+T` | Hand the mouse to GAIA, or give it back to your terminal; see below |",
    ),
    (
        "tui",
        "Commands and keys › The mouse",
        "| Mouse | What it does |\n|---|---|\n| Wheel | Scrolls the conversation |\n| Drag | Selects text, for your terminal's own copy |\n| Drag, after `Ctrl+T` | Selects inside GAIA. Drag past the top or bottom edge and the conversation scrolls, extending the selection. Releasing copies it as plain text: no `▶ You:` label, padding, borders or timings, and a message selected end to end is copied as its original markdown, so code blocks come out exactly. `Enter` copies it again, `Esc` clears it |\n| `Shift`+click, after `Ctrl+T` | Extends the selection to the click and copies it, in terminals that pass `Shift`+click to the app. Some, Windows Terminal among them, keep it for their own selection |\n| Click / double-click, after `Ctrl+T` | A printed `http(s)` link opens in your browser; a double-click copies the whole message. Printed links are also real terminal hyperlinks, so terminals that support them (iTerm2, WezTerm, kitty, Windows Terminal, GNOME Terminal, foot, recent Alacritty) open them with their own gesture either way |\n| Hover / click, on a `/` palette row or a question's options | Hover (or click) selects the row; clicking the selected row runs or answers it, same as `Enter`. Click outside the palette to close it. The palette takes the mouse only while it is open |",
    ),
    (
        "tui",
        "Commands and keys › Every command",
        "The commands an agent can't run drop out of `/help` and the palette on their own, so what you see is what works.",
    ),
    (
        "tui",
        "Commands and keys › Every command › Which commands each agent offers",
        "- `/mode`, `/model`, `/skills`, `/research`, `/setup`, `/models`, `/gpu`, `/provider`\n  and `/agent` are for the flagship GAIA agent only, and `/gpu` only on a PC with an\n  integrated GPU.\n- `/memory` needs an agent new enough to serve it (see the\n  memory guide).\n- `/agents` and `/guide` are always available.\n- On `gaiacpp`, the native agent, `/sessions`, `/skills` and `/workspace`\n  aren't available yet. They drop out of `/help` and the palette too, and typing one\n  answers with a line that names the Python agent (`/agent gaiapy` switches to it).\n  Every other command works on both programs.\n- On `gaiacpp`, `/context` and the status-bar meter show only what Lemonade counted:\n  they fill after the first model call Lemonade counts, and stay empty on another\n  model server.",
    ),
    (
        "tui",
        "Commands and keys › Every command › Chat and help",
        "| Command | What it does |\n|---|---|\n| `/help` | Show the keys and commands panel (scrolls with `↑`/`↓`/`PgUp`/`PgDn` if it doesn't fit) |\n| `/guide` | Open this user guide in your browser, and show its address in the chat. Over SSH it only shows the address, to open on your own PC |\n| `/clear` | Clear the conversation, and forget every \"always\" you answered in it |\n| `/copy` | Pick any message with `↑` / `↓` and copy it with `Enter` (`Esc` cancels) |\n| `/copy all` | Copy the whole conversation as markdown |\n| `/research <topic>` | Research a topic: GAIA searches the web, reads the sources and writes a report that cites each page it read. `/research-report <topic>` does the same. Bare `/research` switches research mode on, so every message is researched until you type `/research` again or `/clear` (a `/<skill>` command for an installed skill still runs that skill); the header shows `research` while it is on. A message you type while GAIA is still answering steers that answer and isn't researched on its own. See Deep research |\n| `/<skill-name>` | Run an installed skill: at the start, on the rest of the line (`/pdf turn notes.md into a report`), or named later in it (`turn notes.md into a report with /pdf`). The palette lists your skills after the commands. See Skills |",
    ),
    (
        "tui",
        "Commands and keys › Every command › Chat and help",
        "| `/skills` | List installed skills. `/skills add <link>` shows what a GitHub repo, skills.sh page or `.zip` holds and what each skill may do, with a security warning; `/skills add <link> confirm` adds that version (a `confirm` with no preview previews first; `--allow-code` includes skills that ship scripts). In the default session, where the agent runs behind GAIA's background service, `/skills` lists the skills the chat can run and can't add one yet: add it in the desktop app under **Settings › Skills**, then type `/skills` again |\n| `/memory` | See what the agent has stored about you; read-only, `Esc` to dismiss |\n| `/sessions` | Reopen a past session; see Reopening a session |\n| `/sessions all` | The same list with eval and scheduled runs included |\n| `/retention` | Show how long chats are kept. `/retention 30` deletes sessions with no activity in 30 days (1–3650), now and at each start; `/retention off` keeps everything, the default. A session open in another window is kept, and files are overwritten before they are removed. Shared with the desktop app's **Settings › Privacy** and `gaia config set chat_retention_days` |\n| `/quit` | Quit, like `Ctrl+C`. `/exit` does the same |",
    ),
    (
        "tui",
        "Commands and keys › Every command › Models and where chat runs",
        "| Command | What it does |\n|---|---|\n| `/mode` | Switch where chat runs: `/mode local` or `/mode cloud`. Bare `/mode` lists both and the model each uses. See Local or cloud |\n| `/model` | Switch the flagship agent's live model with `/model <id>`. Bare `/model` lists what you can switch to; on Fast and light, and through the background service, it opens the provider picker, which shows only tested models |\n| `/provider` | Choose where chat runs (Local, Fireworks AI, or the AMD LLM Gateway) and set its key. Under Local, `Ctrl+A` adds a model from a Hugging Face link. With Local only on, connecting a cloud provider is refused. See AI providers |\n| `/gateway` | Connect the AMD LLM Gateway and pick which of its models GAIA uses. See LLM gateway |\n| `/models` | The models on this PC: tick one to download it, untick to stop using it, `x` removes one (it asks first), `c` picks the chat model, `a` applies. Downloads keep going when you close it, and the status line shows `downloading 38%` |\n| `/gpu` | Give the GPU more memory so bigger models fit. Offered only on a PC with an integrated GPU |\n| `/setup` | Re-run first-time setup for the flagship agent: choose the models, download them, then test them |\n| `/agent` | Show the two programs that can answer as GAIA and which one is running. `/agent gaiapy` or `/agent gaiacpp` saves that choice and switches, offering to download `gaiacpp` first when it isn't on this PC. See Which agent program answers |\n| `/agents` | List agents installed on this PC and switch to one, without quitting |",
    ),
    (
        "tui",
        "Commands and keys › Every command › Models and where chat runs",
        "| `/features` | How much of GAIA runs; see Choose how much of GAIA runs |\n| `/cost` | What this session has spent: time, steps, tool calls, tokens, dollars. See What a session costs |\n| `/cost help` | Where the rates come from, and how to set your own |\n| `/context` | How full the model's context is, split into instructions, tool definitions, conversation, files and pages, and other tool calls and results |",
    ),
    (
        "tui",
        "Commands and keys › Every command › Permissions",
        "| Command | What it does |\n|---|---|\n| `/full-access` | Explain full access; `/full-access confirm` then turns it on for this session (off by default) |\n| `/full-access off` | Turn full access off for this session |\n| `/full-access always` | Keep it on for every future session (writes `full_access` to `~/.gaia/config.json`) |\n| `/full-access never` | Stop it coming back on future launches |\n| `/workspace` | Turn workspace mode on for this session: edits and commands in the folder you started GAIA in run without asking, the commands in a sandbox |\n| `/workspace off` | Turn it off for this session |\n| `/workspace always` | Trust this folder: every launch here starts in workspace mode (saved as `workspace_folders` in `~/.gaia/config.json`). Also turns it on now |\n| `/workspace never` | Stop trusting this folder. This session keeps the mode until `/workspace off` |",
    ),
    (
        "tui",
        "Commands and keys › Every command › Apps and automations",
        "| Command | What it does |\n|---|---|\n| `/connectors` | List your connected apps (Gmail, Slack, GitHub…). A connector with several accounts lists each, marking the default and any whose sign-in expired. Also a clickable entry in the status bar. See Connectors |\n| `/connectors personalize <id>` | Optional: let GAIA read a connected app's recent activity, save what it learns to memory, and suggest automations. Told only to read; creates no schedules. GAIA keeps access to the app afterwards |\n| `/connectors revoke <id>` | Turn off GAIA's access to a tool-server connector (Slack, Notion…) or an MCP server you added yourself, such as the access Personalize leaves on. Google and Microsoft access comes with signing in, so use `/connectors remove` for those |\n| `/connectors allow <id>` | Let GAIA use a connected tool server that `/connectors` shows as off for GAIA. It takes effect with your next message |\n| `/connectors remove <id> [address]` | Sign a Google or Microsoft account out of GAIA. With several accounts connected, name the one to remove, or GAIA lists them |\n| `/connectors add <id>` | Sign another Google or Microsoft account in beside the ones already connected. Your browser opens the provider's account picker; GAIA waits up to 15 minutes |\n| `/connectors reconnect <id> <address>` | Sign an account in again after its sign-in expired. `/connectors` marks expired accounts |\n| `/connectors default <id> <address>` | Choose the account GAIA uses when you don't name one |\n| `/slack` | Connect this agent to Slack, or show the connection's status. See Slack |",
    ),
    (
        "tui",
        "Commands and keys › Every command › Apps and automations",
        "| `/discord` | Message GAIA from a Discord DM: set it up, or show its status. See Discord |\n| `/automations` | List the reminders, summaries, alerts and triggers GAIA runs on its own, numbered. `/automations pause 2`, `resume 2` or `remove 2` changes one; a name works too. See Automations |",
    ),
    (
        "tui",
        "Commands and keys › Every command › Images, voice and settings",
        "| Command | What it does |\n|---|---|\n| `/image` | Show the model, size and steps GAIA creates images with, and the image models this Lemonade has, each with its sizes. `/image model Z-Image-Turbo`, `/image size 1280x720` (or `auto`) and `/image steps 12` (or `auto`) change them; saved to `~/.gaia/config.json`, shared with the desktop app. A created image prints as a link; `/image open` opens the latest in the PC's image viewer. Flagship only |\n| `/read-aloud` | Read the last reply aloud; see Read aloud |\n| `/voice` | Pick the read-aloud voice and speed, or read every reply; see Read aloud |\n| `/update` | Check for a newer GAIA; see Updates |\n| `/developer` | Developer settings: turn developer mode on or off (space), read what it does, choose who does a fix (GAIA or Claude Code) and whether small models get every tool (↑↓ to move, space to change), and see whether this launch has diagnostics, a trace or the control API. Developer mode runs only on DeepSeek on Fireworks with `gaiapy`, and a change applies when GAIA is restarted. See Improve GAIA while using it |",
    ),
    (
        "tui",
        "Commands and keys › Every command › Images, voice and settings › Next: models and agent program",
        "Local or cloud, switching models, and the two agent programs",
    ),
    (
        "tui",
        "Models and agent program",
        "Chat runs on a model on this PC, or on a cloud provider you connect. Separately, one of two programs does the agent's work: `gaiacpp`, fast and light, or `gaiapy`, with every feature.",
    ),
    (
        "tui",
        "Models and agent program › Local or cloud",
        "`/mode local` keeps chat on this PC; `/mode cloud` sends it to the provider you connected. The header always says which.",
    ),
    (
        "tui",
        "Models and agent program › Local or cloud › What switching moves",
        "Each mode remembers its own chat model, and switching runs that model through\n`/model`. Bare `/mode` lists both modes and the model each uses. Cloud moves chat\nonly: reading images, speech, image creation and documents stay on this PC. The\ndesktop app's Local/Cloud switch saves the same choice, so the two stay in step. See\nChoose where GAIA runs.",
    ),
    (
        "tui",
        "Models and agent program › Local or cloud › Connect a cloud provider",
        "To run a turn somewhere other than this PC (Fireworks AI or your organisation's AMD\nLLM Gateway), choose it at setup's first question, press `p` at the readiness check\n(flagship agent only), or type `/provider`. `/gateway` connects the AMD LLM Gateway\nand picks which of its models GAIA uses. See AI providers and\nLLM gateway.\n\nWith Local only on, connecting a cloud provider is\nrefused.",
    ),
    (
        "tui",
        "Models and agent program › Switch models",
        "`/model` lists the models you can switch to; `/model <id>` switches. `/models` manages what's downloaded on this PC.",
    ),
    (
        "tui",
        "Models and agent program › Switch models › Manage the models on this PC",
        "`/models` opens the models on this PC: tick one to download it, untick to stop using\nit, `x` removes one (it asks first), `c` picks the chat model, `a` applies. Downloads\nkeep going when you close it, and the status line shows `downloading 38%`. `/setup`\nre-runs the whole first-time setup, and `/gpu` gives an integrated GPU more memory so\nbigger models fit. Under Local in `/provider`, `Ctrl+A` adds a model from a Hugging\nFace link.",
    ),
    (
        "tui",
        "Models and agent program › Switch models › Which backend a model runs on",
        "`gaia-cli status` prints a **Model server** line, and `/provider` shows the same\nunder **Local**:\n\n```text\nModel server:        Lemonade 2026.41.1 (GAIA's own) at localhost:51234 · Qwen4-35B-A3B-GGUF on Vulkan (default), 64K ctx\n```\n\n`(default)` means Lemonade picked the backend; `unknown` means this Lemonade doesn't\nreport it. GAIA offers only the backends it has tested: Vulkan for the GPU\n(`gaia config set llamacpp_backend vulkan`, or **Settings → Advanced → Model server**\nin the desktop app), and FastFlowLM for a chat model on a Ryzen AI NPU, chosen by\npicking that model. It applies the next time the chat model loads.\n\nWith `gaia config set experimental_backends true`, the model pickers also list models\non Lemonade engines GAIA hasn't tested, such as gufo and Loom, tagged **Untested\nbackend**, and `llamacpp_backend` accepts any runnable backend Lemonade reports (such\nas `rocm`, `metal`, or `cpu`).",
    ),
    (
        "tui",
        "Models and agent program › Which agent program answers",
        "GAIA's agent comes as two programs. The app runs `gaiacpp` unless you choose `gaiapy`, the same default as the desktop app. Type `/agent` to see both and switch.\n\n| Choice | Good at | Trade-off |\n|---|---|---|\n| `gaiapy`, **Full-featured** (the Python agent, `gaia-agent`) | Every tool and feature, and well tested | Heavier: slower to start and uses more memory |\n| `gaiacpp`, **Fast and light** (the native C++ agent, the default) | Starts quickly and uses little memory | Fewer tools and features so far |\n\nThe header says which program is answering:\n\n```\n GAIA  │ agent gaia v0.25.4 (Fast and light) │ Gemma-4-E4B-it-GGUF\n```\n\nWithout `(Fast and light)`, Full-featured is answering, as it does by default on an Intel Mac, Windows on Arm or Linux on Arm, where no `gaiacpp` is built.",
    ),
    (
        "tui",
        "Models and agent program › Which agent program answers › Where each program comes from",
        "The terminal installers and the one-line installers put `gaiacpp` next to `gaia-cli`\non Windows x64, Linux x64 and Apple silicon, alongside `gaia-agent`. On a PC with no\n`gaiacpp` build the app runs `gaia-agent`. `gaiacpp` is looked for in `~/.gaia/bin`\n(where GAIA downloads it), next to `gaia-cli`, on your PATH, then in\n`~/.gaia/agents/gaia`. With `GAIA_HOME` set, both `~/.gaia` folders are looked for\nunder it instead.",
    ),
    (
        "tui",
        "Models and agent program › Which agent program answers › Switching with /agent",
        "`/agent gaiapy` and `/agent gaiacpp` switch. The agent restarts on the other program\nright away: the readiness check runs for it, the transcript stays on screen under a\nline naming the program that now answers, and that program doesn't see the\nconversation above the line. Once it is running, the choice is saved as\n`flagship_agent` in `~/.gaia/config.json`, which the\ndesktop app reads too. If you back out of the readiness\ncheck, or the program doesn't start, the session stays where it was and the saved\nchoice isn't changed. Typing `/agent` and a space turns the `/` palette into the same\ntwo-way picker.",
    ),
    (
        "tui",
        "Models and agent program › Which agent program answers › Getting gaiacpp",
        "If `gaiacpp` isn't on this PC, `/agent gaiacpp` offers to download it. GAIA checks\nwhether this release has one for your PC and says how large it is; press `Enter` to\ndownload it or `Esc` to leave things as they are. Typing something else doesn't\nanswer the offer. The download shows its progress on one line (`Esc` cancels it), is\nchecked against the release's checksums, and is installed in `~/.gaia/bin` only if it\npasses. Then the switch carries on as above. It is the same download the\ndesktop app does in **Settings › Agent & model**.\n\nWhen this release has no `gaiacpp` for your PC, or the release can't be reached,\n`/agent gaiacpp` says which and changes nothing. A `gaiacpp` that fails its checksum\ncheck is offered as a fresh download the same way.",
    ),
    (
        "tui",
        "Models and agent program › Which agent program answers › What gaiacpp doesn't do yet",
        "`gaiacpp` has no Claude provider and keeps no sessions yet, so for `--use-claude` or\n`--resume` choose Full-featured first (`/agent gaiapy`, or `--agent-program gaiapy`\nfor one launch). `--use-claude` is refused at launch with it, and `/model` with a\nClaude model is refused in the chat, leaving the session on its current model. Use\n`/provider` to pick a model on this PC or a cloud provider that Lemonade offers, or\nrun Full-featured for Claude. `/agent gaiacpp` is refused in a session started with\n`--use-claude` and in one reopened with `--resume` or `/sessions`.\n\n`/sessions`, `/skills` and `/workspace` aren't on `gaiacpp` yet either.\nThe developer manual has the\nfull comparison.",
    ),
    (
        "tui",
        "Models and agent program › Which agent program answers › When the saved gaiacpp can't start",
        "If `gaiacpp` is your agent (saved, or the default you never changed) and it is\nmissing or fails its check, GAIA opens on a short screen instead of stopping with an\nerror. It says why and waits for you to pick:\n\n- **Download gaiacpp again**, with a progress bar, then GAIA starts on it\n- **Use Full-featured**, which saves `gaiapy` as your choice (`/agent gaiacpp` switches back)\n- **Quit**\n\nGAIA never moves you to Full-featured by itself. `?` shows the full error, including\nwhere it looked. When the release has no `gaiacpp` to download, the first row says so\nand can't be picked.\n\nA `gaiacpp` the desktop app downloaded has a record of its checksum next to it\n(`gaiacpp.install.json`), and the terminal app checks the file against it before every\nrun. If the file no longer matches, or the record is damaged, GAIA doesn't run it: a\nsaved choice opens the same screen, and a flag or variable stops the launch and names\nthe file. It doesn't run another copy or the other program instead. A\n`flagship_agent` value other than `gaiapy` or `gaiacpp` also stops the launch, naming\nthe file and the key.",
    ),
    (
        "tui",
        "Models and agent program › Which agent program answers › Choose for one launch",
        "Set `GAIA_TUI_AGENT` to `gaiacpp`, `gaiapy` (or the program's own name,\n`gaia-agent`), or the path of either, or pass the same value to `--agent-program`:\n\n```bash\nGAIA_TUI_AGENT=gaia-agent gaia-cli\n```\n\nThat session is then pinned: `/agent gaiacpp` in it saves the choice for later\nlaunches and says the session keeps running what the flag or variable named.\n\nWhich program a launch runs is decided in this order:\n\n1. `--agent-program`\n2. `GAIA_TUI_AGENT`\n3. The saved choice, `flagship_agent` (`gaiapy` or `gaiacpp`)\n4. With none of those, `gaiacpp` on a PC it is built for, else `gaia-agent`\n\nIf the one named by `--agent-program` or `GAIA_TUI_AGENT` isn't installed, `gaia-cli`\nstops and lists where it looked; it doesn't start the other one. A saved or default\n`gaiacpp` that isn't installed opens the screen described under **When the saved\ngaiacpp can't start**, above.",
    ),
    (
        "tui",
        "Models and agent program › Which agent program answers › Sharing gaiapy with the desktop app",
        "The Python agent runs in the GAIA background service, which the desktop app shares.\nWhen the desktop app has it on `gaiacpp`, a launch on `gaiapy` (by `/agent`, the flag,\nthe variable or the saved choice) restarts it on `gaiapy`, and the desktop app's chats\nuse `gaiapy` too until you choose again in its Settings. It is never restarted in the\nmiddle of an answer: while another window is answering with `gaiacpp`, the readiness\ncheck says so and stops, and the session stays as it was. Press `r` once that answer\nfinishes, or switch from that window.\n\nThe agent stays on `gaiapy` when it stops on its own (a restart of the background\nservice, a crash, or an idle stop): it comes back on `gaiapy` with your next message.\nOnly a switch made elsewhere, in the desktop app's Settings or another terminal, moves\nit off: your next message is then refused with what runs now, rather than answered by\nthe other program.",
    ),
    (
        "tui",
        "Models and agent program › Run an agent by id",
        'The flagship is the default, and `gaia-cli` can also drive an agent by its id. `--query` asks one question and prints the answer.\n\n```bash\ngaia-cli run gaia\ngaia-cli run gaia --query "summarize my inbox"  # one-shot: answer on stdout\ngaia-cli chat --agent gaia                     # same thing, via `chat`\n```\n\nTo install the agent, or bring it up to this release, run `gaia init`.',
    ),
    (
        "tui",
        "Models and agent program › Run an agent by id › Next: permissions and cost",
        "What GAIA asks before it acts, and what a session has spent",
    ),
    (
        "tui",
        "Permissions and cost",
        "GAIA asks before it runs a command, runs Python or writes a file. You answer with one key, and `Shift+Tab` changes how much it may do without asking.",
    ),
    (
        "tui",
        "Permissions and cost › When the agent asks first",
        "The prompt shows what GAIA wants to run, where, and what it can do. `y` runs it once, `a` then `Enter` stops asking about that kind of command for the session, `n` or `Esc` says no.\n\n```\n RUNS CODE  Run this command?\n python -m pytest -q tests/ 2>&1\n in ~/AppData/…/newuser/proj\n Can run any code, with your permissions.\n mode: ask · shift+tab to change · expires in 10 minutes\n y once · a always: pytest (this session) · n/esc deny\n```\n\n| Label | Means |\n|---|---|\n| `READ` | Only looks: `ls`, `git status`, `gh issue list` |\n| `WRITE` | Creates or changes files or repository state: `mkdir`, `git commit`, a file edit |\n| `RUNS CODE` | Runs code GAIA can't see into: tests, scripts, a program it doesn't know |\n| `DESTRUCTIVE` | Deletes or discards, and may not be reversible: `rm`, `git reset --hard`, `git push --force`. The prompt adds a warning line |\n| `ACCESS` | Lets GAIA into a file or folder outside the chat's folders |",
    ),
    (
        "tui",
        "Permissions and cost › When the agent asks first › Reading the prompt",
        "Tools GAIA knows get a plain question (`Run this command?`, `Write this file?`,\n`Install this skill?`); any other tool reads `Allow <tool>?`. The prompt names the tool\n*and its arguments*, because the argument is usually the part that matters.\n\nPaths are shown relative to the folder you started GAIA in, a leading `cd` moves to its\nown `in …` line, and a long command keeps its start and its end with the middle marked\nas cut. The `in …` line also appears when an earlier `cd` left the session in another\nfolder. A `WRITE` or `RUNS CODE` command gets one plain line saying what it can do.",
    ),
    (
        "tui",
        "Permissions and cost › When the agent asks first › The keys, and what a no does",
        "| Key | What it does |\n|---|---|\n| `y` | Run it this once |\n| `a`, then `Enter` | Run it, and stop asking about that kind of command for the rest of the session. `a` highlights the choice and `Enter` confirms it; `Backspace` takes the highlight back |\n| `n` / `Esc` | Don't run it. The agent is told you said no |\n| `Tab`, then `Enter` | Move through the choices and confirm the highlighted one, without a letter |\n\nThe prompt names exactly what `a` covers, and an \"always\" is scoped to that call:\napproving `gh issue list` once doesn't hand over your shell. `pytest (runs the test\ncode it finds)` covers every spelling of a test run (`python -m pytest`,\n`cd proj && pytest 2>&1 | tail`), never a different program. A command that runs code\nit doesn't show says so: `make (runs the Makefile's commands)`, `pip install (runs the\npackage's setup code)`, `python -m explore (runs that Python module)`. `python (any\nscript)` and `Python snippets (run_python)` cover any Python code. Anything that runs\ncode from the agent's own scratch folder never offers `a` (a script there, a shell\ncommand run there or naming a path there, or a script handed one): writing there never\nasks, so each run is answered on its own. Deletes never offer `a`.\n\nA command GAIA doesn't run unasked (`python script.py`, `git commit`, `npm test` with\nno skill loaded for it) gets this prompt rather than an error. `a` covers that one\ncommand family (`git commit`, `python (any script)`) for the session and nothing wider,\nuntil `/clear` starts the conversation over or `/sessions` reopens another one.",
    ),
    (
        "tui",
        "Permissions and cost › When the agent asks first › The keys, and what a no does",
        "Denying is a normal outcome, not an error. The agent is told you said no to that one\naction, must not do the same thing through another tool or script, carries on with the\nrest of the task by other means, and says what it couldn't do. A no covers the command\non what it named (`pip install pandas`, not every `pip install`), and a declined\nscript's own new output files can still be produced another way. The exact call you\ndenied isn't asked about again in that chat, even one that changes nothing such as\n`echo`, until you ask for it again or `/clear` the conversation.",
    ),
    (
        "tui",
        "Permissions and cost › When the agent asks first › Commands GAIA's checks don't cover",
        '`git push`, `git fetch`, Python passed with `-c`, a PowerShell command it can\'t read, a\nline with `$(…)`, a path outside the project, printing a credential (`gh auth token`),\na `git` option that hides a script: these ask too, in `ask`, `accept edits` and\n`workspace`, with three differences. The prompt shows the exact line the shell will\nrun, unshortened, and the full folder it runs in. A risk line says what it can do:\n"Sends your commits to the remote repository.", "Reads or changes files outside this\nproject: …", or "Can run any code with your permissions — GAIA can\'t inspect this\ncommand." And only `y` and `n` are offered: approving runs that exact line once, and\nthe next one asks again.\n\n```\n WRITE  Run this command?\n git push\n in ~/work/proj\n Sends your commits to the remote repository.\n y once · n/esc deny\n```',
    ),
    (
        "tui",
        "Permissions and cost › When the agent asks first › What is refused with no prompt",
        "- A PowerShell `-EncodedCommand`, or a line with invisible characters or a carriage\n  return (the prompt couldn't show what runs)\n- A command of several lines on Windows (the command prompt runs only the first)\n- A line whose quoting GAIA can't split the way the shell would\n- A line its checks don't cover that also deletes or discards work (`git push --force`,\n  `git reset --hard`, `git clean`, `rm` outside the project)\n- A granted CLI's actions that end someone else's work (`gh issue close`,\n  `gh pr merge`)\n- Folders no approval can open (credential folders, the system temp folder, a whole\n  drive or your home folder), and reading credential files (`.env`, private keys,\n  `.npmrc`)\n\nThe agent says what it would have run, so you can run it yourself. Under full access\nnone of these is refused: the shell runs any command.",
    ),
    (
        "tui",
        "Permissions and cost › When the agent asks first › Typing while a prompt is up, long prompts, and timeouts",
        "The prompt never reads an answer out of a message you are typing. Anything typed while\nit is up stays in the message box. With text there, `y`, `a` and `n` are typed like\nany other letter, and `Tab` then `Enter` (or `Esc` to deny) answers. With the box\nempty, a `y` or `n` that starts a word is typed too; pressed on its own it answers a\nmoment later, or at once with `Enter`. Send the message once you have answered.\n\nA prompt too long for the screen, such as a multi-line script, scrolls with\n`↑`/`↓`/`PgUp`/`PgDn`: it shows which lines are on screen and keeps the answer keys in\nview. For an email, `y` only works once its last line has been on screen, because you\nare approving exactly what goes out. `n` and `Esc` work throughout.\n\nA prompt nobody answers expires after 10 minutes. The agent is told it **timed out**,\nnot that you refused, so it asks whether you still want it rather than giving up on\nsomething you never saw. When nobody can answer at all (a scheduled or background\nrun), the command doesn't run.",
    ),
    (
        "tui",
        "Permissions and cost › Permission modes",
        "`Shift+Tab` cycles the mode, and the status bar always shows which one is on.\n\n| Mode | What asks first |\n|---|---|\n| `ask` (default) | Every shell command except plain reads inside the allowed folders, every Python run and file write |\n| `accept edits` | Shell commands and Python still ask. File edits inside the folder you started GAIA in run without asking |\n| `workspace` | Edits as in `accept edits`, and shell commands that start in that folder, run without asking, the commands in a sandbox; see Workspace mode. Everything else asks as in `ask` |\n| `full access` | Nothing; see Full access. Deletes run only here: in the other modes they are refused, not asked |",
    ),
    (
        "tui",
        "Permissions and cost › Permission modes › What accept edits still asks about",
        "Hidden files and folders (`.git/`, `.bashrc`, `.github/`), folders on your `PATH`, and\na file that would stand in for a real program on Windows (`git.bat`) still ask. So do\n`.py` files and pytest config files while a loaded skill lets GAIA run `python` or\n`pytest` unasked, unless your message names the file. Started from your home folder or\na drive root, nothing is auto-accepted.",
    ),
    (
        "tui",
        "Permissions and cost › Workspace mode",
        'Workspace mode is the terminal\'s "trust this folder". Edits and commands in the folder you started GAIA in run without asking, the commands inside a sandbox with no network. `/workspace` turns it on for the session; `/workspace always` trusts the folder for every launch.',
    ),
    (
        "tui",
        "Permissions and cost › Workspace mode › What runs without asking, and what still asks",
        "- **File edits** in the folder run without asking, with the same exceptions as\n  `accept edits`.\n- **Shell commands** that start there run without asking, inside a sandbox the\n  operating system enforces, with no network. They can write only that folder, the\n  agent's scratch folder and a private `/tmp`, and in that folder nothing that runs\n  code on its own: the same files an edit asks about, such as hidden files and folders\n  (`.envrc`, `.vscode`, `.husky`, `.github`), what git runs (`.git/hooks`,\n  `.git/config`) and folders on your `PATH`. What a command creates at such a path is\n  moved into `~/.gaia/workspace-set-aside` once it ends, and the agent is told to ask\n  you instead. Caches tools rebuild (`.pytest_cache`, `.next`) and `node_modules` stay\n  writable. GAIA's own data (`~/.gaia`), credential files and folders (`~/.ssh`,\n  `~/.aws`, `~/.npmrc`, browser profiles…) and the sockets that would start a program\n  outside the sandbox (`/run` is emptied, and the container and VM managers' sockets\n  are hidden) are hidden from them. A command that writes past the folder fails there,\n  and the agent is told where it may write.\n- **Everything else asks**, as in `ask`: a command that names a path outside the\n  folder, installs into the system, pushes to a remote or reaches your local network,\n  one that starts outside the folder, one that needs the internet (`pip install`,\n  `npm install`, `git fetch`, `curl`), Python runs, and every other gated tool. Deletes\n  stay refused. A prompt you decline, or one that times out, isn't put to you again in",
    ),
    (
        "tui",
        "Permissions and cost › Workspace mode › What runs without asking, and what still asks",
        "  that request, and the agent carries on with what it may do.",
    ),
    (
        "tui",
        "Permissions and cost › Workspace mode › Turning it on and trusting a folder",
        "`/workspace` (or `Shift+Tab`) turns it on for the session. `/workspace always` trusts\nthe folder: every launch there starts in workspace mode (saved as `workspace_folders`\nin `~/.gaia/config.json`), and the chat says so when it opens. `/workspace never` stops\ntrusting it; this session keeps the mode until `/workspace off`. Your home folder or a\ndrive root is never a workspace, since it holds everything you own: `/workspace`\nrefuses it and `Shift+Tab` steps past the mode there.",
    ),
    (
        "tui",
        "Permissions and cost › Workspace mode › What it needs, and what it doesn't protect",
        "The sandbox needs bubblewrap on Linux\n(`sudo apt install bubblewrap`). Without it, and on Windows and macOS for now, edits\nstill run without asking but commands ask as in `ask`, and turning the mode on says\nwhy.\n\nA command can read files outside the folder (it has no network to send them\nanywhere), and it can change any other file in the folder, a build script,\n`node_modules` or a commit included, so look over what you later run or push from it\nyourself.\n\nWhen the app reaches the agent through the background service, workspace mode needs\nagent contract 2.35 (`gaia agent install gaia` updates an older one; the app says so).\nThe folder goes with each message, so a reply's first command is already covered. That\nconnection has no `accept edits` step, so `Shift+Tab` goes ask → workspace → full\naccess. `gaiacpp`, the Fast and light agent, doesn't have workspace mode yet:\n`/workspace` names Full-featured instead.",
    ),
    (
        "tui",
        "Permissions and cost › Full access",
        "Full access runs every tool without asking, and the shell and Python run whatever the agent gives them. It is off by default, and a banner says so on every frame while it is on.",
    ),
    (
        "tui",
        "Permissions and cost › Full access › Turning full access on and off",
        "Full access is never switched on by a stray keypress. The first time `Shift+Tab`\nreaches it in a session, GAIA explains what it does and stays in `ask`; type\n`/full-access confirm` to turn it on. After that, or in a session launched with\n`--full-access` or with `full_access` saved in your config, `Shift+Tab` switches\nstraight to it. Turning it off is never gated: `/full-access off` turns it off\nmid-session. `/full-access always` keeps it on for every future session, and\n`/full-access never` stops it coming back. Under full access the shell asks nothing\nand refuses nothing. See Full access.",
    ),
    (
        "tui",
        "Permissions and cost › What a session costs",
        '`/cost` answers "what has this conversation spent", the question behind deciding whether a task is worth running on a cloud model at all.\n\n```\nSession so far — 12 turns on fireworks.glm-5p3\n\nactive time   14m 22s\nagent steps   84\ntool calls    132\n\ninput tokens  1.2M   (969.7k served from cache, 77%)\noutput tokens 93.0k\n\n  cost          $1.4083 USD  (input $0.3921 + cached $0.2521 + output $0.4092)\n                published rates as of 2026-09-13\n```',
    ),
    (
        "tui",
        "Permissions and cost › What a session costs › How the numbers are counted",
        "- **Every number is measured, never estimated.** They are summed from what the backend\n  reported for each turn. A turn whose backend reported no token counts still counts as\n  a turn, adds nothing to the token totals, and the view says how many turns went\n  unmeasured rather than quietly averaging over them.\n- **`active time` is the sum of the turns, not the clock.** The minutes you spend\n  reading an answer aren't the agent working, so they aren't in it.\n\nWhile a **metered** model runs (a cloud provider you are billed by, or Claude), the\nrunning spend also rides the status bar, so it is in front of you when you decide\nwhether to ask the expensive follow-up. A local model costs nothing to run again and a\ngateway your organisation already pays for isn't your bill, so neither shows it.",
    ),
    (
        "tui",
        "Permissions and cost › What a session costs › Rates, and setting your own",
        'Rates for the models GAIA ships are built in, and every dollar figure is printed with\nthe date they were read, so a stale rate is visible rather than silent. A model with no\npublished rate shows tokens and no dollars: an absent figure sends you to look it up,\nwhere a guessed one would quietly misprice your month. `/cost help` says where the\nrates come from.\n\nTo override one (a negotiated price, a tier that isn\'t listed, or a correction after a\nprovider moves its prices), write `~/.gaia/model-prices.json`:\n\n```json\n{\n  "fireworks.glm-5p3": {\n    "input_per_mtok": 1.40,\n    "output_per_mtok": 4.40,\n    "cached_per_mtok": 0.26\n  }\n}\n```\n\nDollars per million tokens; your file wins over the built-in rates, and the readout\nsays which of the two it quoted. Keys match exactly first and then by longest prefix,\nso one entry can cover a whole family. Omitting `cached_per_mtok` bills cached input at\nthe full input rate, and setting it to `0` means cached input is free; they are\ndifferent offers, so they are written differently. `GAIA_MODEL_PRICES` overrides the\npath. If that file exists but can\'t be parsed, `/cost` says so and names the problem\nrather than reporting "no rate configured".',
    ),
    (
        "tui",
        "Permissions and cost › What a session costs › Next: settings and troubleshooting",
        "Colours, motion, read aloud, updates, and fixes for common problems",
    ),
    (
        "tui",
        "Settings and troubleshooting",
        "The terminal app keeps its settings in `~/.gaia/config.json`, shared with the desktop app. Each one is a `/` command; a few have an environment variable for one launch.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Colours",
        "Colours adapt to your terminal on their own. If the screen comes out hard to read, force light or dark.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Colours › Force light or dark",
        'Some terminals never answer the colour query (SSH, tmux, a CI log). Force a mode:\n\n```bash\nGAIA_TUI_THEME=light gaia-cli    # or dark; unset or "auto" = detect\n```',
    ),
    (
        "tui",
        "Settings and troubleshooting › Motion",
        "Only what is happening right now moves: the spinner, a soft highlight across the status line, a gentle pulse on a prompt waiting for you, and one sweep across the summary line when a turn finishes.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Motion › Turn motion off",
        "```bash\ngaia config set reduced_motion true     # every launch\nGAIA_TUI_REDUCED_MOTION=1 gaia-cli      # this launch\n```\n\nMotion is also off when `NO_COLOR` is set or the output is not a terminal.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Choose how much of GAIA runs",
        "`/features` shows how much of GAIA runs, with a line on each part and what turning it off saves. `/features light`, `balanced` or `full` picks a mode; `/features auto` lets GAIA choose for this PC.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Choose how much of GAIA runs › Modes, single parts, and what a change does",
        "- `/features off web` (or `on`) switches one part; `/features reset` goes back to the\n  mode as shipped; `/features full` also repairs saved features that can't be read.\n- `/features auto` picks Light with 16 GB of memory or less, Balanced up to 32 GB and\n  Full above that; Light up to 32 GB when the chat model is Qwen3.5 2B; and never below\n  Balanced while chat runs on a cloud model.\n- When an earlier launch ran Full and Automatic now picks Light or Balanced, the chat\n  shows a one-time notice and names what is off. A first launch on Light or Balanced\n  has no notice; `/features` shows which parts are off. Any `/features` change also\n  counts as seen.\n- With image reading off, a chat model that has a text-only build runs it (about 1 GB\n  less memory), including one you pick with `/model`; any other model keeps its build\n  and only stops reading images.\n- A change restarts the agent or, when the GAIA background service runs it, takes\n  effect after `gaia daemon restart`.\n\nShared with the desktop app's **Settings › Features**; see Features.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Read aloud",
        "`/read-aloud` reads the last reply aloud in a voice that runs on this PC; type it again, or `/read-aloud stop`, to stop. `/voice` picks the voice and speed.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Read aloud › Voices, speed, and reading every reply",
        "The voice runs through Lemonade and plays on the PC's own player. It works while the\nagent is still answering. `/voice` shows the voice, speed and auto-read, and lists the\nvoices (American or British English, female or male). `/voice bm_george` picks one,\n`/voice speed 125` sets the speed in percent (50–200), and `/voice auto on` reads each\nfinished reply. These are saved to `~/.gaia/config.json`, shared with the\ndesktop app.\n\nRead aloud isn't offered on macOS yet: `/read-aloud` says why instead of reading, and\n`/voice auto on` is refused there.\n\nTo turn a whole document into an MP3, type its path and ask\n(Dictate a Document); the audio card appears in the chat and\n`Ctrl+F` plays it.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Image creation",
        "`/image` shows the model, size and steps GAIA creates images with; `/image open` opens the latest image. Flagship only.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Image creation › Change the image model, size and steps",
        "`/image` also lists the image models this Lemonade has, each with its sizes.\n`/image model Z-Image-Turbo`, `/image size 1280x720` (or `auto`) and `/image steps 12`\n(or `auto`) change them. They are saved to `~/.gaia/config.json`, shared with the\ndesktop app. A created image prints as a link;\n`/image open` opens the latest in the PC's image viewer.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Updates",
        "`/update` checks for a newer GAIA, and `/update now` installs the newest.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Updates › Pin a version, go back, or update on its own",
        "`/update v0.25.1` installs and pins that exact version, `/update back` returns to the\nversion before the last update, `/update auto on` installs new releases when you quit\n(off by default), and `/update rc on` offers release candidates too. See\nUpdating GAIA.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Troubleshooting",
        "Most problems show on the readiness check as a row marked `[!]`, with what to do under it. A few more:",
    ),
    (
        "tui",
        "Settings and troubleshooting › Troubleshooting › Not downloaded yet, though chat already works",
        'The **Language model** row covers the embedding model too, and the embedder is what\nusually blocks a PC that can already chat. The row says "Several GB" because that is\nthe common case; if chat works, the missing piece is the ~300 MB\n`user.embeddinggemma-300m-GGUF`. `gaia init --check` names the exact model id, and\n`f` fetches just what is missing.',
    ),
    (
        "tui",
        "Settings and troubleshooting › Troubleshooting › The check says Lemonade is fine but chat fails",
        "The Lemonade row checks that the server answers; it doesn't load a model. Check the\nserver's own log: `~/.gaia/lemonade/lemond.log` for GAIA's own instance.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Troubleshooting › A turn is taking minutes",
        "On a local model most of that is prompt processing rather than generation; the status\nline's `ttft` is the honest number. A cloud provider trades that for network latency\nand privacy.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Troubleshooting › It quit with no message",
        "`gaia-cli status` shows the background service and what is installed.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Troubleshooting › Which backend is the model running on?",
        "`gaia-cli status` prints a **Model server** line naming the backend, and `/provider`\nshows the same under **Local**. See\nWhich backend a model runs on.",
    ),
    (
        "tui",
        "Settings and troubleshooting › Troubleshooting › Report a bug",
        "Attach the output of `gaia diagnostics` to an issue at\ngithub.com/amd/gaia/issues. `d` on the readiness\ncheck shows the raw answer each check got, which helps too.",
    ),
    (
        "tui",
        "Settings and troubleshooting › More",
        "- CLI reference: the non-interactive\n  subcommands (`run`, `chat`, `status`) and their exit codes.\n- Driving the TUI programmatically: the control API, for tests and\n  assistants. Not needed for normal use.\n- Developer manual: how the app is built.",
    ),
)
