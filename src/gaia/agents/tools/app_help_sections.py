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
        "GAIA reads your files, searches your PC, browses the web and writes documents, and asks before anything risky.",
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
        "GAIA asks before anything risky, shows what it changed, and **Undo** puts the files it edited back.",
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
        "A model on your PC is private and costs nothing to run, but it is smaller than the largest cloud models: answers can take longer, and hard tasks may need a second try. The run-mode chip in the message box always says whether chat runs **Local** or in the **Cloud**, and Compare shows two models' answers side by side.\n\nThe smaller models GAIA picks for most PCs (Gemma 4 E4B and Qwen3.5) leave out a few heavier features, such as helper agents, music and image creation. They can use mail, calendar and data tables, but the large local model or a cloud model does those more reliably. See which models get what.\n\nGAIA is only reachable by the desktop app and the browser you opened it in. See Security.",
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
        "A model is the part of GAIA that answers you. Choose where it runs:\n\n- **On this PC** is selected first. It keeps your messages private and works offline. Look for **Recommended for this PC** when the model leaves enough memory for your other apps.\n- **Use a cloud model**. No big download, but you need an API key (a password from the provider, who charges for use), and each message goes to the provider.\n- **Use the AMD LLM Gateway**, shown only on AMD's network or VPN. Models AMD hosts for its employees; messages go to AMD's gateway, not a third party.\n\nEach card shows the essentials; **More about this** opens the rest.\n\nPress **Download and start** to use the local model. **Customize** lets you pick the models yourself.\n\nIf even the smallest model would leave your other apps little memory, GAIA warns you and asks before downloading. Choose **Use it anyway** to stay local, or **Change models** to go back and select **Use a cloud model**.\n\nWith a cloud or gateway card picked, **Continue** opens its connect screen. Enter a key or leave the field blank to use a saved key. Press **Test and connect**, check the model it names, then press **Continue** to start setup. See Connect a cloud model.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup › Download",
        "GAIA downloads everything it listed, with one bar for the whole download, its speed and the time left. You can close the window and GAIA carries on in the background, unless you turned off **Keep running when the window closes** in Settings; the line under the title says which applies. **Cancel** keeps what finished.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup › Test",
        "GAIA loads the model and asks it a real question, so you know it works before you rely on it.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup › Ready",
        "GAIA says hello and offers a few first jobs that suit the model you chose.\nChoose **Quick tour** to try the message box with a sample question. You can also pick a job or go straight to **Start chatting**. For a local setup, expand **Model details** to see what GAIA installed.",
    ),
    (
        "agent_ui",
        "Getting started › First-time setup",
        "Something went wrong? Open **Logs and report** beside the steps on any setup screen, or see Setup in detail.",
    ),
    (
        "agent_ui",
        "Getting started › Your first chat",
        "Select **Quick tour** in **New chat** whenever you want a refresher. The four\nsteps cover writing a request, attaching files, checking where messages go\nand finding tools. **Try an example** puts a weekend trip in an empty message\nbox for you to edit. The tour sends nothing and leaves your settings alone.\nPress `Esc` to leave the tour and keep your draft.",
    ),
    (
        "agent_ui",
        "Getting started › Your first chat › Ask a question",
        'Type a question and press `Enter`. Or choose an example under the message box. You can edit it before sending.\n\n> *"Give me a banana bread recipe"*',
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
        "- On the desktop, My work brings projects, tasks and results together, with anything you follow. The little number beside it opens items ready for review.\n- The sidebar keeps **New chat**, **Documents** and **Memory** above your chats. Open **More tools** for **Usage**, **Scheduled**, **Connectors** and **Skills**. GAIA remembers if you leave it open.\n- **Middle:** the chat. In the message box, **+** adds files, a folder or a skill. Under it, the shield sets what GAIA may do (**Ask before acting**, **Auto**, **Workspace** or **Full access**), and the run-mode chip says whether chat runs **Local** or in the **Cloud**, and on which model (switch).\n- **Right:** the session panel, with what the answer used and what the chat changed. It opens by itself the first time GAIA makes a file in a chat.\n- **Bottom left:** where answers run, notifications, phone access and **Settings**.\n- In the desktop app, the terminal button in the chat header opens a terminal.\n- Press `Ctrl+/` (`⌘/` on macOS) to see every keyboard shortcut.",
    ),
    (
        "agent_ui",
        "Getting started › Find your way around › The first chat screen, in detail",
        "The app opens straight to an empty chat: GAIA's eyes, a greeting and a message box over a\nquiet field of dots laid out like the NPU's tile array. The dots say what GAIA\nis doing: they sweep while a model loads, fill from the bottom up while one\ndownloads, and stir under the pointer and with each keystroke. The eyes greet you\nonce, then rest, and read along while you type. The message box\nstays put while you type; send, and it drops to the bottom of the window and the\ndots clear away so the chat starts on a clean page. With reduced motion turned on in your\nsystem settings, the dots and the eyes hold still. The dots also come to rest after a minute without you, to save power, and\nmove again as soon as you do.\n\n- **\"Loading Qwen4-35B-A3B on your GPU… 12s\"** under the message box means\n  the model is loading and reading GAIA's instructions ahead of your first\n  message, so that message gets a quick answer. You can type and send\n  meanwhile; a message sent early waits for it to finish rather than starting\n  over.\n\nAs you use the app, a card may take you back to a chat, a file or something\nyou asked GAIA to follow. Select **Why this suggestion?** to see what brought it\nback. In **My work → Home suggestions** you can choose **Examples only** or\n**Hide suggestions**.\n\nAround the message box:",
    ),
    (
        "agent_ui",
        "Getting started › Find your way around › The first chat screen, in detail",
        "- **+** attaches files (or drag them in), adds a folder, runs a skill, and offers **Research**, **Private chat** and **Internet off for this chat**. This filters online tools. Scripts can still use the network.\n- The shield under the box picks the permission mode: **Ask**, **Auto**, **Workspace** or **Full access**.\n- The run-mode chip says where chat runs, **Local** or **Cloud**, and names the model. Click it to switch.\n- The sidebar has **Documents**, **Memory** and your chats. Open **More tools** for **Usage**, **Scheduled**, **Connectors** and **Skills**. GAIA remembers whether you leave it open.",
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
        "**First run:** no separate setup command is needed. The window opens and\nGAIA checks the PC by itself: processor, GPU, NPU, memory, disk, its model\nserver and the backends this PC supports. **Check this PC** shows what it\nfound, with links to the models folder and GAIA's data and logs, and opens\neach check and the full details on request. **Software** identifies the GAIA\nbuild. **All details** lists the model server (Lemonade) separately.\nIf your server is too old, GAIA uses its own and leaves yours unchanged.\nSetup shows the two versions when available. Models may already be on disk\neven when your server is too old.\n\nIf a compatible server already runs on the PC, setup offers **Install\nGAIA's own**, recommended because it is the version GAIA is tested with\nand keeps its own copy of each model, or **Use the one I have**, which\nkeeps one copy of each model. **Continue** saves that choice and opens\n**Your setup**, unless GAIA's own server still has to be installed: that runs first. **Your setup** offers two cards of equal\nweight, three on AMD's network, where **Use the AMD LLM Gateway** sits between them.\nThe local card shows the download size and warns if the model would leave your other apps little memory.\n**Use a cloud model** downloads no chat model, needs an API key and sends each message to the provider.\n**Download and start** takes the local setup; with the cloud or gateway card picked,\n**Continue** opens that card's connect screen. Each step's main action is at the\nbottom right, and the language can be changed from the first screen.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Check this PC › Check this PC and Your setup, in full",
        "**Fedora 45** ships OpenSSL 4. If **Check this PC** asks for OpenSSL 3,\ninstall `openssl3-libs` using the command shown. Both versions can stay installed.\nIf the command uses `rpm-ostree` (as on Silverblue or Kinoite), restart your PC\nand reopen GAIA. If it uses `dnf`, select **Try again**.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Connect a cloud model",
        "The cloud and gateway cards each open their own connect screen. Nothing downloads until you press **Continue** there.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Connect a cloud model › The connect screens, in full",
        "**Connect the AMD LLM Gateway** tells you when GAIA finds a saved key.\nLeave the field blank and press **Test and connect** to check it, or enter\na different key. The screen also links to instructions for getting a key.\n**Connect a cloud provider** lists the providers GAIA can set up:\nFireworks AI, any provider you already added, Venice, and **Another\nOpenAI-compatible API**, which takes a name, the API address and the key (the\nkey header waits under **Key header**). Leave the key blank if Lemonade already\nhas one for the provider you are adding. The gateway appears only on AMD's network\nor VPN, or when it is the model you already use.\n\n**Test and connect** shows each stage as it runs: testing the key, reading the\nmodels, choosing the model. **Cancel** stops it and leaves the form as it was.\nOnce connected, the screen says **Connected to** the provider and the model it\nuses, with a list to pick another model. Setup starts only when you press\n**Continue**. For Fireworks AI the price list is the model choice, before you\nconnect.\n\n**Your own Lemonade Server:** when it already has the provider set up, the screen\nsays so and asks for no key. When it doesn't, GAIA asks before adding it there,\nand adds nothing else. A yes counts for that server only; pointing GAIA at\nanother server asks again.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Customize",
        "Open **Customize** to change the chat model, where it runs and what else GAIA downloads.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Customize › Every choice on Customize",
        "**Customize** is at the bottom left of **Your setup**. If everything is\nalready on this PC, press **Change models** to see the choices.\n\nSetup names the agent, **Fast and light** (`gaiacpp`), then lists the\n**Chat** models. A filled radio button and a shaded row show your choice.\n**Recommended for this PC** stays on GAIA's pick even if you choose another.\nOther models that passed GAIA's evaluations say **Verified**.\n\n**Run on** follows the chat models. Changing the device selects a chat\nmodel for it and updates the list above.\n\n- **Graphics (GPU)** uses llama.cpp on Vulkan. On an integrated GPU,\n  **Change how memory is split** opens GPU memory here or from **Check this PC**.\n  GAIA changes nothing unless you pick a new size.\n- **Ryzen AI NPU** uses FastFlowLM. You can pick it when the NPU has room\n  for one of GAIA's NPU models or already has an NPU model it can run.\n\n**Experimental backends** sits with **Show untested models** under **Chat**.\nGAIA asks before turning it on. It also lists models on Lemonade backends\nGAIA hasn't tested, including Qwen4 35B A3B on the NPU, with an **Untested backend** tag.\n\nThe download total includes the agent if it needs downloading. Setup checks\nmodels already in the model folder. Changing the chat model updates the jobs\nthat depend on it.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Customize › Every choice on Customize",
        "| Job | What you choose |\n|---|---|\n| Chat | One model, from the ones that fit this PC. **Untested** models run at your own risk and wait behind **Show untested models**, which opens on its own when your chat model is one. **Experimental** marks a model GAIA offers but setup never picks, because it may crash mid-chat: Qwen4 35B A3B on Loom, on a PC where Lemonade runs Loom. Pick it and its warning says to switch to Qwen4 35B A3B if chat stops. A model too big for this PC isn't listed, unless it is already your chat model |\n| Reading images | Nothing, when the chat model reads images itself. Otherwise Gemma 4 E4B is preselected and is the one marked **Recommended for this PC**; you can pick another or skip it. With **Experimental backends** on, a downloaded model Lemonade labels `vision` is listed too, marked **Untested**. On the NPU, Gemma 4 E4B NPU reads images itself and nothing else downloads. An NPU model that doesn't read images turns it off: setup says so and downloads nothing for it, and a chat with an image says the image won't be read. With **Experimental backends** on, you can still pick such an NPU model under **Reading images** in Settings if Lemonade labels it `vision` |\n| Documents and memory | Chats search attached documents by words and, when the search model is installed locally, by meaning. Chat memory uses word search. |\n| Optional extras | Speech to text, text to speech and creating images, off by default. Creating images isn't available with Gemma 4 E4B |",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Customize › Every choice on Customize",
        "**What you'll get** shows the result of those choices. A chat model you\nalready chose that is too big for this PC's memory gets a warning with the\nnumbers, and so does a download that would leave less than 10 GB free on the\ndrive. The disk warning says how much would be left and how much to free. You can\nstill go ahead with either.\n\nIf the disk is too full for the chat model or for GAIA itself, **Download and\nstart** stays off. The screen says which drive is short and how much to free;\nfree it, then press **Check again**, or pick a smaller chat model under\n**Customize**. A chat model already on this PC needs no\nroom for its download.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Download",
        "Everything that comes to this PC, with its size and where it comes from. **Cancel** keeps what finished, and **Retry** or **Resume** continues.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Download › Progress, dropped connections and optional extras",
        "**Download** lists everything that comes to this PC, with its size and\nwhere it comes from: the model server, the model runtime, Python packages,\nthe GAIA agent and each model. Models show per-model and overall progress\nwith speed and time left. Before the models start, the line above the list\nnames the part being set up and how far its download is. **Cancel** sits in\nthe bottom bar while setup works, including while GAIA's model server\nstarts on Check this PC. Cancel keeps what finished, and **Retry** or\n**Resume** continues from there. A dropped connection is waited out for up\nto two minutes before a download fails; to fail straight away instead,\nuntick **Keep trying if the connection drops** on Customize. While setup\nruns, a failed model's **Retry** appears once the other downloads finish. Optional\nextras can be added here too: they download once the rest is ready, so\nsetup doesn't wait for them, and the Ready screen names any still coming.\nExtras you add are remembered if you quit setup. If you stop with only\nextras left, **Finish without the extras** checks the rest and finishes.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Test",
        "Setup runs each part for real and says it's ready only when the required tests pass. A failed test offers **Test again** and **Choose another model**.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Test › What is tested, and what a failure offers",
        "**Test** runs what you downloaded, because a download doesn't prove it\nworks: the server answers, the chat model loads and answers, the vision\nmodel names the colour of a test image, the embedding model makes an\nembedding, each extra does its job, and GAIA answers one real message,\non the cloud model when you chose one.\nSetup says it's ready only when the required tests pass. When one fails, the\ntitle says what went wrong and that your downloads are kept. A failed test\nshows the error with **Test again**, **Choose another model** and, for a\nbroken model, an option to download it again. **Choose another model**\ngoes back to **Your setup**, where you can switch to a cloud model or\n**Customize** the local ones. A model that failed for\nany other reason, such as too little free memory or an empty answer,\nkeeps its file: its **Retry** tests it again without downloading it. When\nthe model server stops partway through a test, or can't get the graphics\nmemory it needs, setup says the file is fine and that another program may be\nusing the PC's graphics memory: close it and choose **Test again**, or choose\na smaller model. A\ntest that doesn't finish in time stops with an error instead of hanging. Running `gaia init`\nyourself beforehand also works.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Test › What is tested, and what a failure offers",
        "After checking the model, GAIA sends a test message through `gaiacpp`.\nIf the model passed but the agent failed, check the agent error and choose\n**Test again**. Setup needs a working copy of the native agent to finish.\nIf its copy is missing or fails verification, select **Download Fast and light again** where available. GAIA retries the test after the download.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › If setup has trouble",
        "Open **Logs and report**, beside the steps on every screen (at the top in a narrow window), for each step's log and **Save a troubleshooting report**.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › If setup has trouble › Logs, the troubleshooting report and a failed first run",
        "Each step keeps a log. The logs and **Save a troubleshooting report** sit\nunder **Logs and report**, beside the steps on every screen. They open by\nthemselves, right under the message, when a step fails. A redrawn progress bar shows only its last line.\n**Save a troubleshooting report** saves setup's logs, GAIA's logs and\nthis PC's details in one file. API keys and other secrets are removed from\nthe logs, but a log can quote your chats, so look it over before you share\nit. A copy stays in `~/.gaia`.\n\nIf that first-launch setup fails (for example, too little free memory to\nload the model), the new-chat screen shows GAIA's error and a **Choose a\nmodel** button, so you can switch to a cloud model or a smaller one before\nyour first message. Setup runs again on the next launch.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Change your choices later",
        "**Settings → Models → Setup** lists everything setup chose, and **Run setup again** goes through it once more. Your models, keys and chats stay.",
    ),
    (
        "agent_ui",
        "Getting started › Setup in detail › Change your choices later › Downloading a missing model, and changing models later",
        "Later, if a job needs a model that isn't on this PC, GAIA says which one,\nhow big it is and where it comes from, and offers **Download and\ncontinue**. Your message waits until it's ready.\n\n**Settings → Models → Setup** lists everything setup chose, each with a link to where\nyou change it, and **Run setup again** goes through it once more. Your\nmodels, keys and chats stay. Its **Models on this PC** count is the\n**Downloaded** group of the model list it opens. **Other downloads** names the\nrest of setup's own models that are on this PC (search, speech and image models,\nand any chat model this PC can't run); models setup doesn't know about aren't\nlisted there.\n\nEvery choice can be changed later in **Settings → Models → Model provider**: the default chat\nmodel and the models on this PC under **Manage downloads and disk space**\n(tick a skipped model and **Apply** to download it; **Remove** deletes one\nonly after you confirm), **GPU memory** on integrated-GPU PCs, and the\ndownloads in progress, which also show in the sidebar while they run.\n\nThe **Default chat model** list offers the same models as the **Models** list on\nthat page: NPU builds GAIA hasn't tested stay out unless one is already your chat\nmodel, a model on a backend GAIA hasn't tested is tagged **Untested backend**, and\nQwen4 35B A3B on Loom is tagged **Experimental**.",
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
        "The npm package handles everything — on first run it auto-installs Python, the GAIA backend, Lemonade Server, and a minimal model.\n\n**Requires:** Node.js 26+ (`winget install OpenJS.NodeJS.LTS` on Windows, `brew install node` on macOS)\n\n```bash\nnpm install -g @amd-gaia/agent-ui\ngaia-ui\n```\n\nThe Agent UI opens automatically at http://127.0.0.1:4200.\n\n| Flag | Description |\n|------|-------------|\n| `gaia-ui --port 8080` | Custom port |\n| `gaia-ui --no-open` | Don't auto-open the browser |\n| `gaia-ui --serve` | Serve frontend only (Node.js static server) |\n| `gaia-ui --version` | Show version |\n\n**Update:**\n\n```bash\nnpm install -g @amd-gaia/agent-ui@latest\n```",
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
        "What you can do › Ask and get answers › Try the message box",
        "Choose **Quick tour** when setup finishes or in **New chat**. You can try a sample message, see how to add files and find the model and memory controls before sending anything.\n\nChoose **Try an example** and change the destination or the number of days. · Your first chat",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Start from a suggestion",
        "A new chat can show up to three ideas. Try an example, continue a draft or pick up a next step from a project. Use **Home suggestions** in **My work** to choose what appears.\n\n**Good for:** the first minute, when you're not sure what to ask. · Getting started",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Research a topic",
        "Turn on **Research** in the message box's **+** menu, or start a message with `/research`. GAIA searches the web, reads the sources and writes a report that cites each page it read.\n\n**Try:** `/research` *the best time of year to visit Iceland* · The message box",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Watch it work",
        "One line with GAIA's eyes says what it's doing now and for how long; click it for every step so far. On a longer job GAIA lists its stages above that line and ticks each one off. You can stop it at any point.\n\n**Good for:** trusting an answer, and catching a wrong turn early. · While GAIA works",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › See what every chat is doing",
        "Leave a chat and its row in the list keeps you posted: GAIA's eyes act out the step it is on, beside what that is and how long it has run. A chat that needs you moves to the top and says what it asks.\n\n**Good for:** running a few jobs at once without opening each one. · Several chats at once",
    ),
    (
        "agent_ui",
        "What you can do › Ask and get answers › Keep typing while it works",
        "Thought of something else? Send it. Messages queue up and go out in order, or join the reply already running. Changed your mind? **Edit** takes one back. It works while GAIA is starting, too.\n\n**Good for:** long tasks, where waiting for each answer breaks your flow. · Type while GAIA works",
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
        'Describe the file and tell GAIA which folder to search.\n\n**Try:** *"Show me the largest files on my Desktop."* · Find anything',
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Find large files and see disk usage by folder",
        'Choose a folder to see its largest files and subfolders. GAIA checks names and sizes without reading file contents.\n\n**Try:** *"What\'s using the most space in this project folder?"* · See what is filling your disk',
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Compare rows from several documents",
        "GAIA can collect structured rows in temporary tables, then group and total\nthem. Clearing or closing the conversation discards temporary tables.\n\nTo reuse the rows in another chat, ask GAIA to save the table for future\nchats. With memory enabled, GAIA asks before each change to a saved table.\nReading one doesn't ask. Clearing the chat leaves saved tables in place. To remove one, ask\nGAIA to delete the saved table by name.\n\n**Try** *“Collect the amounts from these invoices and total them by vendor.”*\n\nHow temporary and saved tables work",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Read connected mail",
        "Once you give GAIA read access to a mailbox, it reads mail without asking each\ntime. What it reads goes to the chat model, which can run in the cloud. Sending\nstill asks.\n\n**Try** *“Which messages in my inbox need a reply?”*\n\nReading connected mail",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Watch a document being written",
        "When GAIA writes a document, it opens in a pane beside the chat and fills in as it's written. You can edit it right there.\n\n**Good for:** drafts you want to shape as they appear. · The document pane",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › See what an answer made",
        'Documents an answer wrote sit under it as small pages with their first lines. Three or more fold into one stack that opens into a grid.\n\n**Try:** *"Write a one-page brief for each of our four projects."* · The document pane',
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Let it edit, then review",
        "GAIA can write and change files in the folders you allow. Every change shows as a before-and-after, and you can commit it or open a pull request from the chat.\n\n**Good for:** tidying folders, drafting documents, fixing code. · The session panel",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Undo",
        "**Undo this turn** restores files even after a restart. If a file changed mid-turn, you can choose between the version GAIA read again and the original. **Undo all** does the same for the whole chat, and a copy of the other version is saved.\n\n**Good for:** letting GAIA try things without worrying. · Undo a turn",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › My work",
        "Keep the chats, answers and files for a project together on your desktop. Use **Creations** to retrace a file to the answer that made it. Type a task and press **Enter** to add it to your list. Choose **Follow** to bring something back on a date or when its activity changes.\n\nOrganize and follow your work",
    ),
    (
        "agent_ui",
        "What you can do › Work with your files › Chats with their own icons",
        "GAIA gives each chat a colored icon when it names it, so you can spot the right one at a glance. Pick another icon or color whenever you like.\n\n**Good for:** finding the trip, the recipe or the bug in a long list. · Your chats",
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
        "Pick the model on this PC's graphics chip (GPU) or the AI chip in a Ryzen AI PC (NPU), or one of a cloud provider's models. The tools available for images, audio and skills depend on your model and settings.\n\n**Good for:** matching the model to the task and the PC. · Choose a model · What each model can do",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › It asks first",
        "New chats start in **Auto**: routine work runs, and before a risky step GAIA shows you what it wants to do and why. Allow it once, always, or not at all. Want a question before every change? Pick **Ask before acting**. **Workspace** lets edits and commands run freely inside the chat's folders.\n\n**Good for:** letting GAIA work in your folders while you keep the final say. · Permissions",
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
        "**Settings → Abilities → Features** offers **Light**, **Balanced** and **Full**, or lets GAIA choose for this PC. Long chats are summarized rather than cut off, so they keep going. Lighter uses less memory and starts faster, with fewer abilities.\n\n**Good for:** PCs with less memory. · Settings",
    ),
    (
        "agent_ui",
        "What you can do › Stay in control › Private chats and Local only",
        "Make one chat private so it isn't saved to memory, or turn on **Local only** so no chat can ever leave this PC.\n\n**Good for:** confidential files you can't send anywhere. · Privacy",
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › Connectors",
        "Give GAIA your mail, calendar, files, GitHub or web search. It still asks before it acts for you. Mail and calendar work best with the large local model or a cloud model.\n\n**Good for:** asking about your inbox without opening it. · Connectors",
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › Memory",
        "GAIA remembers your preferences and what you've told it across chats. You can search, edit and forget entries. When you forget one, you can review other entries that may say the same thing.\n\n**Good for:** not repeating yourself. · Memory",
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › Scheduled tasks",
        'Describe a schedule in plain words and GAIA runs your prompt on it. Edit a task in place and look back at its past runs.\n\n**Try:** *"every weekday morning at 7:30"* · Scheduled tasks',
    ),
    (
        "agent_ui",
        "What you can do › Connect and extend › Discord and automations",
        "Message GAIA from Discord on your phone and it answers from your PC. Ask for a reminder or an alert and it arrives in the app, and as a DM once Discord is connected.\n\n**Good for:** asking your PC a question from the couch or the train. · Discord",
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
        "What you can do › The app itself › Tell the GAIA team",
        "Send a bug or an idea from the button at the top of the sidebar. Add a screenshot of GAIA, images or documents if they help. You see exactly what goes and can leave any of it out. After an unexpected error GAIA offers it by itself.\n\n**Good for:** getting something fixed without leaving the app. · Send feedback",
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
        "Light or dark, eight color palettes or your own, and the app in English, Arabic, German, Latin American Spanish or Brazilian Portuguese. **Search settings** finds any option by name. In the desktop app, `Ctrl` and `+` (`⌘` and `+` on macOS) makes everything bigger. `Ctrl+/` (`⌘/` on macOS) lists every keyboard shortcut.\n\nSettings",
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
        "Type your message and press `Enter` to send; `Shift+Enter` starts a new line. Use **+** to attach files (or drag them in), work in a folder, run a skill, or turn on **Research** for a cited report. Under the box you can see what GAIA may do, which model answers and where it runs. After the first answer, **Context** shows how full the chat is.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The message box › What each control in the message box does",
        "- **+** opens a menu: **Attach files** (or drag them in), **Add a folder** in a\n  new chat or **This chat's folders** in an open one, **Use a skill**,\n  **Research**, **Internet off for this chat** and **Private chat**. The arrow\n  keys move through it, Enter picks and Escape closes it. Whatever is on shows\n  as a chip beside **+**; click the chip to turn it off. The folder you gave the\n  chat shows there too (**+1** means there is one more), and opens the chat's\n  folders in the session panel. **Internet off for this chat** filters online\n  tools. Scripts can still use the network. Choose **Turn on** above the box\n  to remove the filter.\n- **Attached files** fold into a count when you add five or more. Open it to see each file and remove any you don’t want.\n  Keep typing while files upload. If three or more fail, open the file count to see each error. Choose **Try again** for one interrupted upload or **Retry uploads** for several. GAIA keeps the files that already arrived. You can also remove failed uploads and send the rest. Your draft stays in the box until you press **Send**.\n  If a later selection matches a file's name, size and date, choose **Attach anyway** to keep both or **Skip** to keep only the first.\n- **Draft** in the sidebar marks a message you started. Choose that chat to\n  continue typing at the end. While a chat opens, you can keep typing or\n  press **Queue** to send a follow-up after the first message. Wait for the\n  chat to open before you add more files.\n- If you cancel model setup, your message and its files stay in the box.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The message box › What each control in the message box does",
        "  If the first send fails after you switch chats, check **New chat**.\n  Open **An earlier message was not sent** to review it. Finish your current\n  draft first, then choose **Restore draft**. A folder you've picked since\n  stays, and permissions or Internet access may be stricter. Review them\n  before you send.\n- **The one button** says what it will do: **Send**, **Queue** while GAIA is\n  answering, **Answer** when it asked you something, or **Stop** when the box is\n  empty. While you type during a reply, **Stop** stays beside **Queue**.\n- **Under the box** you can choose the permission mode, where chat runs and\n  which model answers. **Advanced** opens run modes, features, keyboard\n  shortcuts or the model server and logs. Use ↑ and ↓ to move between choices, Enter to open one and Escape to return to the draft. After the first reply, **Context**\n  shows how full the model's view of the chat is. A priced cloud model adds\n  what the chat has cost. A new chat also says whether it will\n  be remembered (**Memory · On**). Click it to choose **Private\n  chat**, or, when memory is off, to open the setting.\n- **Research:** in the **+** menu. While it is on,\n  each message in that chat is researched: GAIA searches the web, reads the\n  sources and writes a report that cites each page it read. Turned on before a\n  new chat's first message, it stays on in the chat that starts; other chats\n  are not affected. Typing `/research <topic>` does the same for one message. See Deep research.\n\n`Enter` sends and `Shift+Enter` starts a new line. The rest are under Shortcuts.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The message box › Run a skill with /name",
        "Type `/` at the start of the box or after a space, anywhere in your message,\nto list your installed skills. `↑`/`↓` move, `Tab` or `Enter` fills in the\nname, and `Esc` hides the list. Send it, and GAIA follows that skill for the\nmessage: `/pdf turn notes.md into a report`, or `turn notes.md into a report\nwith /pdf`. The skill that will run is shown in color, in the box and in the\nsent message; hover it to read what the skill does. See Skills.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works",
        "One quiet line with GAIA's eyes says what it is doing now, opens to a card of its steps, and folds to a summary once the answer is in. On a longer job, GAIA lists its stages above the line and ticks each one off as it finishes.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works › The timeline, step by step",
        '- **While GAIA works** one quiet line says what it is doing now and for how\n  long ("Running tests · 12s"). Short notes GAIA writes before a\n  tool call ("I\'ll check the forecast first") appear in full above it. Click\n  the line for a card of the steps so far, one row each, with the running one\n  last and thinking shown as "Thought for 3s". An error, a warning or an offer\n  to download a model never hides behind the line. If a local model spends a\n  whole reply thinking without answering, the line reads "Trying again without\n  extended reasoning" while GAIA asks it once more with thinking off.\n- **Reading the prompt on the NPU** appears while a new chat on the NPU\n  waits for the model\'s first words. Reading the instructions for a new chat\n  can take longer than answering a follow-up.\n- **Reading files** groups a run of three or more file reads under one label.\n  The count tracks completed steps across the turn. Open the line to see\n  individual filenames and the latest step.\n- **On a longer job** GAIA first lists the stages it will go through, two to\n  five short lines in its own words ("Get the price", "Check market signals",\n  "Weigh the evidence"), and ticks each one off as it finishes. The list stays\n  put, and under it one line with GAIA\'s eyes says what it is doing now and how\n  long the turn has run; click it for the steps of the stage under way. Click a\n  finished stage to see the steps it took. A quick question gets no stages,\n  only its steps.\n- **Open a step** for what went in and what came out: the command or the file',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works › The timeline, step by step",
        '  name in one block and its output in another, with a note when GAIA ran it\n  without asking because Full access was on. A step that failed says\n  "failed" at the end of its row and why when you open it. **Details** under\n  the output shows the tool\'s name, its raw arguments and, for a command, the\n  folder it ran in and its exit code.\n- **Once the answer is in**, the whole turn folds into one muted line above it\n  ("Ran 30 commands, read 8 files, 1 failed · 2m 10s") that opens to the same\n  card, with the notes and steps. The line says what GAIA did for you: picking up\n  a skill, looking up a tool, or a web page another one replaced shows only in\n  the card. A turn with stages opens to its stages, all\n  ticked off. Reopened chats show it folded too. A turn that failed, was\n  stopped or was cut off stays open, so you can see what happened, and a\n  stopped turn marks the stage it reached and shows its steps.\n  Reasoning folds to "Thought for 8s".',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works › GAIA's eyes and how they react",
        "- **GAIA's eyes** lead the turn's one live line, and stay there until the turn\n  ends: two small pixel eyes that look around while GAIA thinks, scan while it\n  reads, strain while a tool runs, and turn amber and look up at you when it needs an\n  answer.\n  In the card of steps each step shows its own icon, all in the same blue, and\n  a thought shows a small pixel brain. The spot never changes size, so the text\n  beside it never moves. They first react for a couple of\n  seconds to your message, as GAIA would: a small bow at a thank-you, sadness\n  when you share bad news, a glare if you insult her, a determined look when\n  you say you are confused, a wave at hello and goodbye. That first reaction\n  comes from matching words in your message on this PC, in English only;\n  nothing is sent anywhere. Once the reply is finished, the eyes react to it\n  the same way, from its words on this PC: concerned at an apology or an\n  error, happy at a greeting or thanks, curious when GAIA asks you something\n  back. After a job of a minute or more, not counting time spent waiting for you,\n  with nothing else to react to, they give you a short thank-you. They\n  play it in the last step's icon spot before it settles, or on a line of their own when the reply has no steps. Code in\n  the reply is ignored, and the model is never asked for a mood.\n- **The icon GAIA's eyes settle on** stays with the answer, even after you\n  reopen the chat. It is the brain unless something stands out: a tear after\n  an apology, a cloud after an error, a sun after a greeting or thanks, and a",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › While GAIA works › GAIA's eyes and how they react",
        '  question mark when GAIA ends by asking you something, so you know it is\n  your turn. Hover it, or listen with a\n  screen reader, for what it means ("GAIA is sad"). It sits on the\n  thought that led to the answer, or on the folded line of the turn; a reply\n  with no steps gets it on a short line of its own, and only when it is not\n  the brain. Each state plays a\n  little differently every time. In Arabic the eyes are mirrored, so they read\n  and glance from right to left. With reduced motion turned on in your system\n  settings the eyes hold still.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The line under an answer",
        'After an answer, a suggested question can appear in the empty message box. Click **Use suggestion** or press the Right arrow (Left in a right-to-left interface) to put it in your draft. Edit it before sending, type your own question, or press Escape to dismiss it. GAIA uses the current exchange on this device. It makes no extra model request.\n\nOn the desktop, choose the bookmark **Save exchange to project** under an answer to keep just that question and answer with a project.\n\nUnder each answer, a line says how long it took and where it ran, for example "Answered in 40 s on your GPU". Hover or click it for the details.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › The line under an answer › What the line shows and what you can click",
        '- **The line under an answer** says how long it took and where it ran\n  ("Answered in 40 s on your GPU", or "via Fireworks AI" for a cloud model).\n  GAIA leaves out the time you spend answering a question or a permission\n  prompt and lists it separately ("Waited 1 min 20 s for you").\n  Hover or click it for the rest: when the first word came, how many steps GAIA\n  took, and the exact numbers, including the tokens the whole turn read and\n  wrote across every model call. "Steps" is the agent\'s own count, the same\n  figure the TUI and evals report.\n  Files the answer names by full path,\n  such as a saved deliverable, open in your file explorer when clicked. So does\n  a file the answer names only by file name, in code formatting, when it is one\n  of the files that turn wrote; two written files with the same name stay plain.\n  When a path can\'t be opened, the reason shows beside it.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Type while GAIA works",
        "You can keep typing while a reply runs. Press Enter and your message waits in a queue above the message box, then goes out when the reply ends. Press **Edit** on a queued message to change it before it goes, or **Add to this reply** to add a detail to the work already running. You can also type as soon as the window opens: a message sent while GAIA is still starting waits the same way.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Type while GAIA works › Typing while GAIA starts",
        "The message box works from the moment it appears, in a new chat or an open one.\nPress Enter while GAIA is still starting and the message waits above the box,\nmarked **Sends when GAIA is ready.** It goes out once, by itself. **Edit** takes\nit back into the box and **Remove** drops it. It is still there if the window\nreloads or GAIA restarts while it waits, except in a private chat,\nwhere closing or reloading the window loses it. One typed before your chats have\nloaded is saved once they have. Close or reload the window before then and it is\nlost. If GAIA can't start, the message stays\nand the bar at the top says why. The **+** menu turns on once GAIA is ready.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Type while GAIA works",
        "When three or more messages are waiting for the same reply, a stack above\nthe box shows the count and the first message. Open it to see the order,\nedit a message or add it to the current reply. Press Escape inside the\nstack to close it. If a send fails, the queue opens to show what happened.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Type while GAIA works › How the queue behaves",
        "You can keep typing while a reply runs. Press Enter and the message waits in a\nqueue above the message box, then goes out as its own turn as soon as the reply\nends, in the order you typed. To add a detail to the work already running, press\n**Add to this reply** on a queued message: GAIA reads it at its next step\nwithout starting over, though it may not answer it separately. If the reply\nends before reading it, it goes back in the queue. If the reply can't take it,\nthe message says so and waits to go out when the reply ends. **Edit** takes a\nqueued message out of the line and puts it back in the message box, ahead of\nanything you have typed there; the up arrow in an empty box does the same for the\nlast one. Press **Stop** and\nanything still queued goes back into that chat's message box, even if you switch\nchats before the reply finishes.\n\nEach chat keeps its own queue. Switch to another chat and the queued messages\nstill go out when their chat's reply ends, and the chat list shows how many are\nwaiting. They survive a reload of the app too, except in a\nprivate chat. A message that can't be sent\nstays in the queue marked **Not sent**, with the reason and **Send again**, and\nthe messages after it wait so the order holds. Deleting a chat deletes its\nqueued messages when the delete commits; they stay queued through the\n10 second Undo window.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Type while GAIA works › Stopped answers: Continue and Try again",
        "A stopped answer keeps what it wrote so far. **Continue** asks GAIA to carry on\nfrom there, and **Try again** asks the question afresh. The stopped answer goes away only\nonce the new one is finished.\n\nIf the model server on this PC reports a crash while the model is still\nthinking, GAIA tries once more. You may see it start thinking again. Once\nthe model starts writing an answer or calling a tool, GAIA won't repeat\nthat request.\n\nIf the server stops again or the answer breaks off, GAIA keeps any text it\nalready wrote and tells you the server stopped. Send your message again or\npress **Try again**. If the server is still down, press **Start the model\nserver** first.\n\nIf a cloud provider drops the connection before any of the answer has arrived,\nGAIA asks it again a few times. If that doesn't help, or part of the answer\nwas already there, the reply says which provider it was, such as \"Fireworks AI\nclosed the connection before it finished.\" Your key is fine: press **Try again**.\nIt also says when the provider took too long to answer, when your PC looks\noffline, or when a secure connection couldn't be made. Any other network\nfault is shown in the connection's own words.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Edit a message or try again",
        "Hover a sent message and choose **Edit message**, change it and press Enter: GAIA answers the edited message. **Try again** on the latest answer asks the same question again. The answer you had stays until the new one is finished. **Delete message** takes one message out of the chat, with **Undo** for a few seconds.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Edit a message or try again › Edit shortcuts and what gets replaced",
        'To fix a sent message, hover it and choose **Edit message**, or press the up\narrow in an empty message box to open your last one. Change the text and press\nEnter: once GAIA has answered the edited message, that answer replaces the old\none and the turns after it. Escape leaves the message as it was. **Try again** on\nthe latest answer asks the same question again with the same model.\n\nIf the new answer never finishes, nothing is lost: your spending limit was\nreached, the provider or your connection failed, you pressed Stop, or GAIA\nclosed. The earlier answer and the turns after it come back, with their file\nchanges still undoable, and the failed try is shown under them with the reason\nand "Your earlier answer is still above." Press **Try again** there to ask once\nmore. An answer you stop partway is kept too, below the earlier one.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Edit a message or try again › Deleting one message",
        "**Delete message**, the bin under a message, takes it away at once and shows\n**Undo** above the message box for 6 seconds. Undo puts it back where it was.\nSending a new message or leaving the chat finishes the delete straight away, so\nGAIA never reads a message you removed.",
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
        'Ask for a recipe, a workout, a packing list, a trip plan or a tip split, and the answer arrives as a card you can use instead of a wall of text. Choose an example under the message box to try a prompt. You can edit it before sending. A card with a chat, project or file name opens that work for review.\n\n> *"Give me a banana bread recipe"*\n>\n> *"Split a $140 dinner four ways with a 20% tip"*',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Cards for recipes, workouts, plans and calculators › The cards and what you can do with each",
        "On a wide screen, drag a starter into place or focus it and press\n`Alt+Left` or `Alt+Right`. Click it to put its prompt in the message box.\nYou can edit it before sending.\n\nWhen the slide-decks skill shares a draft, open the session panel to see\n**Slide preview**. In decks with four or more slides, choose a title to jump\nto that slide. Open the PowerPoint file to check the final layout.\n\nAsk for a recipe, a workout, how to fix something, a packing list, a trip plan,\na tip split or a loan payment, and the answer arrives as a card you can use.\nOn the desktop, **More ideas** lets you look through the personal suggestions\nand examples. See My work for the\ncontrols that change what appears.\n\n| Card | What you can do with it |\n|------|------------------------|\n| **Recipe** | Change the servings and every amount rescales; switch between US and metric units; tap a time in a step to start a timer |\n| **Workout** | Tick off equipment; count sets and run hold and rest timers |\n| **How-to** | Tick off materials and tools; timers on any step with a time in it |\n| **Checklist** | Tick items off; your ticks stay when you come back to the chat |\n| **Trip plan** | A day-by-day timeline with a packing list to tick off |\n| **Tip or loan calculator** | Change any number and the tip, per-person share or monthly payment updates at once |",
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
        "Press the speaker button on a reply to hear it in a voice that runs on this PC; press it again to stop. Pick the voice and speed in **Settings → Models → Read aloud**. The speaker button isn't shown on macOS.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Read aloud › Platforms, voices and the first-use download",
        "Read aloud works on Windows and Linux. On macOS the speaker button isn't shown\nand Settings → Models → Read aloud says why: GAIA hasn't verified the voice there yet\n(#8831).\n\nThe speaker button on a reply reads it in a voice that runs on\nthis PC through Lemonade; press it again to stop. Code blocks and links are\nskipped, so you hear the words. **Settings → Models → Read aloud** picks the voice\n(American or British English, female or male, with **Preview**), the speed\n(0.5× to 2×), and whether every reply is read when it finishes. The voices\nspeak English, so a reply in another language is read with an English accent.\nThe first reading after a restart takes longer while Lemonade loads the voice.\nOn a PC without the voice model, the first press downloads it once (~350 MB)\nand says so under the reply; reading starts when it finishes. (The agent's own\n`text_to_speech` and `dictate_document` tools never download it in the middle of\na chat; using Read aloud once is what makes them work.)\nThe terminal app uses the same voice and speed, and so does GAIA\nwhen you ask it to save speech to a file or to\ndictate a document into an MP3.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Private chat",
        "Click the eye button in a chat's header to make that chat private: it isn't saved to memory and can't change what is already there. Click it again to turn private off.\n\nYou can switch **Private** on or off without losing the text in the message box.\nOnce you make a draft private, GAIA keeps it in this window only. You can\nswitch chats and come back to it. Closing or reloading the window loses that\nunsent draft, even if you turned **Private** back off. Send or clear it to\nstart a new draft with the current setting. If you left before a private\nchat could open, a failed message stays hidden until you choose to review it.\n\nMessages waiting in a private chat's queue still go out on their own, but they\naren't saved. A note under them says they wait only in this window: close or\nreload it, and any that haven't been sent are lost. Turn **Private** off and\nGAIA saves the ones still waiting.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Private chat › What the eye shows, and keeping the first message private",
        "- **Private chat:** the eye button in a chat's header. An open eye means the\n  chat is remembered as usual, and a click makes it private. While the chat is\n  private the button is filled and shows a crossed-out eye, the same eye that\n  marks the chat in the sidebar, and a click turns private off. Where the header\n  has room, words beside the eye say it too: **Private: off** or **Private\n  chat**. A private chat\n  isn't saved to memory and can't change or erase what is already there. To\n  keep a new chat's first message out too, choose **Private chat** in the\n  message box's **+** menu before you send it. While a chat is private the box\n  shows a **Private** chip; click it to turn private off.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Several chats at once",
        "You can leave a chat while it works: its row in the chat list shows GAIA's eyes acting out the step it is on, what that step is and how long it has run. The model runs one chat at a time. A second chat sent while another is working waits its turn and says so; **Stop** takes it out of the line. Chats on a cloud model don't wait.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Several chats at once › What a working chat's row says",
        'The chat\'s icon gives way to GAIA\'s eyes, and a line under the title says the rest:\n\n| The row shows | What it means |\n|---|---|\n| Eyes scanning, "Reading · quotes.pdf · 20 sec" | It is reading a file or a page |\n| Eyes at work, "Writing file · notes.txt · 1 min" | It is using a tool |\n| Eyes looking up, "Thinking · 8 sec" or "Writing · 8 sec" | It is thinking, or writing the reply |\n| "Working · 5 sec" | It is at work and has not said on what |\n| Gray sleeping eyes, "Waiting · Next in line" | It waits for the model |\n| Amber ring, "Needs your OK" or "Has a question", and what it asks | It waits for you, at the top of the list |\n| The eyes smile once, then a green check, "Ready" | It finished; the chat\'s icon returns once you open it |\n| Red ring, "Failed" | The turn failed |\n\nThe time counts from when you sent the message, so it includes any wait in line.\nCollapse the sidebar and one button counts the chats at work or waiting for you;\nclick it to open the list. With reduced motion on, the eyes hold still.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Several chats at once › How waiting chats are ordered",
        '**One chat at a time on the model.** A second chat sent while another is\nworking waits its turn and says so ("Waiting for the GPU — 1st in line"; its row in\nthe sidebar says "Waiting · Next in line"), then runs when the first finishes. **Stop** takes a\nwaiting chat out of the line. A chat waiting on you (a permission prompt or a\nquestion) steps out of the line until you answer, then goes ahead of chats that\narrived meanwhile. Chats on a cloud model don\'t wait for the line at all.',
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats",
        "In a long chat, older turns can leave the model's view while they stay saved; ask GAIA to recall anything from before. **Context**, under the message box, shows how full its view is.",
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
        "Once a chat nears the model's history budget, GAIA folds its oldest turns into one\nsummary instead of dropping them: your questions quoted in your own words, then a\nshort account of what was found, decided and changed. The chat says \"Summarized N\nearlier turns so this conversation can keep going\", and the full messages stay\nsaved. The summary stays the same until the next fold, many turns later, so the\nturns in between stay fast. If a summary can't be written, the summary the chat\nalready has stays in view; only the turns after it that still don't fit drop out\nof view, and the chat says why.\n\nThis is on by default. Turn it off under Settings › Memory (**Summarize long\nchats**). It runs in every mode, Light included, except in a context window too\nsmall for it, since GAIA's own instructions take part of the window: under about\n20K tokens. A smaller context window makes GAIA summarize sooner or leave\nthe oldest turns out of the request.\n\nEven with summaries on, the model server may say a new question and the chat\nhistory are too long together. GAIA tries again with fewer older turns and\ntells you when it does. Your question stays intact and the full chat stays saved.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › Change the context size from the chat",
        "**Context size**, at the top of the session panel's **Context & performance** section, changes how much of the chat the model reads at once. If the history won't fit a smaller size, GAIA offers to summarize older turns first.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › Change the context size from the chat › The sizes, and what happens when the history doesn't fit",
        "**Context size** sits at the top of the session panel's **Context &\nperformance** section, and the meter's breakdown links to it with **Change\ncontext size**. It lists the same sizes as Settings › Models › Agent:\n**Automatic** and every size up to the largest that fits this PC, 1M tokens\nincluded where it fits. Under it, the panel says how many tokens this chat's\nhistory takes and how much of it the model keeps in view at the current size.\nA size you pick is kept for that model, and GAIA reloads the model to apply it;\nthe panel says so until the model is back at the new size.\n\nA larger size, or a smaller one the history still fits, applies at once. A\nsmaller size the history doesn't fit asks first, saying how much the chat uses\nand how much the new size holds:\n\n- **Summarize older turns, then switch** folds the oldest turns into the chat's\n  summary with the chat's own model, then changes the size. The panel says how\n  many turns it summarized. If the summary can't be written, the size stays as it\n  was and the panel says why; nothing leaves the model's view.\n- With summaries off, the panel says how many of the oldest turns the switch\n  hides from the model. **Turn on chat summaries** appears when the setting is\n  the reason; **Switch anyway** changes the size with that loss; the turns stay\n  saved in the chat either way.\n- GAIA summarizes older turns itself when the next message\n  needs the room, so the panel says so and **Switch anyway** changes the size\n  without hiding any.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › Change the context size from the chat › The sizes, and what happens when the history doesn't fit",
        "If a local model's window shrinks during a request on a server GAIA manages,\nthe default agent tries once to restore the size and retry the same step.\nCompleted tools don't run again. If the request still won't fit, GAIA tries\nto shorten earlier results to make room.\n\nA cloud model's window is its provider's, so the section shows no size to pick.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › See how full the context is",
        "Click the meter for a breakdown of what fills the window. For more, choose **Details: context & performance** in the breakdown.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › See how full the context is › The meter and the note above the message box",
        "**Context**, under the message box, shows how much of the model's context window\nthe next message carries, once the chat has answered. An agent that doesn't\nreport it shows none. The session panel's **Context & performance** section has\nthe same figure. Click the meter for the breakdown: system prompt, tools,\ndocuments, conversation, and the room kept free for the reply.\n\nOn a Lemonade Server that counts each request, the meter shows what the model\nserver holds, as Lemonade counted it: the latest request and its reply, with any\nthinking GAIA sent back, against the window one request gets there (with\nparallel requests, its share). It moves after every model call of a long turn,\nin the meter and in **Context & performance** alike, not only when the turn\nstarts or ends. The parts are then estimates fitted to that\ntotal, and **Formatting and other** is what Lemonade counted beyond them, such as\nthe chat template. With an online model, the provider's own\ncount is shown the same way, against the window the provider sets or your\ncontext limit if that is smaller. Any other server keeps the estimate. As the window\nfills, a one-line note above the message box says the oldest turns will soon\nbe summarized, or, where summaries are off or can't run, that they will drop\nout of the model's view; **Details** names them by their question, and you\ncan dismiss the note until another turn reaches the edge. They stay saved, and\nyou can ask GAIA to recall them.",
    ),
    (
        "agent_ui",
        "Chatting with GAIA › Long chats › See how full the context is › Context and performance in the session panel",
        "For more, choose **Details: context & performance** in the meter's breakdown.\nIt opens the **Context & performance** section of the session panel,\nwhich shows what fills the window (system prompt, tool definitions,\nskills, memory, documents, messages and free space), counted with the\nmodel's own tokenizer when it is loaded and marked **approx.** when not. Tools\nthat load only when a turn needs them are listed apart. Below that, the panel\nshows what is live in the window and, once GAIA has made room, how many older\ntool results it moved out of the prompt. They stay readable, and GAIA reads them\nagain when needed. When the window fills up, the oldest turns may drop out of\nthe model's view; they stay saved, and you can ask GAIA to recall them.\n\n**Under the hood** shows the last turn or the whole chat: where the model\nruns, time to the first word, how fast it read the prompt and wrote the\nanswer, tokens in and out, how many were reused from the prompt cache, time\nin the model against time in GAIA (tools, waiting on you, GAIA's own work),\ntool calls, model loads and model memory. A turn on a cloud model also shows its\ncost; one on this PC says **On this PC**, with no amount of money. Hover a number\nfor the exact value. Anything that was not measured says \"unknown\", such as the\nwriting speed of a one-word answer; hover it for the reason. The panel reads nothing\nuntil you open it.",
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
        "Chatting with GAIA › Long responses › When the model thinks without answering",
        "If a short message still gets no answer after GAIA tries again without extended reasoning, GAIA says it couldn't make sense of the message and asks you to rephrase it.",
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
        "| Category | Formats |\n|----------|---------|\n| **Documents** | PDF, Word, PowerPoint, Excel, TXT, Markdown |\n| **Data** | CSV, JSON, XML, YAML, HTML |\n| **Code** | Python, JavaScript, TypeScript (with JSX/TSX), Java, Kotlin, Scala, C/C++, C#, Go, Rust, Ruby, PHP, Swift, R, SQL, CSS, Vue, Svelte, Shell, PowerShell, Batch |\n| **Config** | INI, CFG, CONF, TOML, `.properties`, Gradle, CMake, Make. Not `.env` files, which hold secrets |\n\nGAIA searches the title and readable text of a saved HTML page, including table rows.\nIf JavaScript fills in the page and GAIA finds no readable text, open it in a\nbrowser, print it to PDF and attach the PDF instead.\n\nIn settings files (INI, CFG, CONF, TOML, YAML, `.properties`), GAIA tries to hide\nthe values of settings whose names end in a word such as `password`, `secret`,\n`token` or `credential`, or in a key such as `api_key` or `private_key`, before it\nindexes them. That includes settings that are commented out and command-line flags\nsuch as `--password`. The setting's name stays searchable. A secret under another name,\nsuch as `license_key`, isn't recognized, so keep files that hold real secrets out of\nthe library.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Files that hold passwords and keys",
        "When GAIA recognizes a settings file such as `.env`, `.env.staging`, `secrets.yaml`\nor `terraform.tfstate`, its file reader shows the model the setting names and\nhides the values and comments.\n\nYou can still ask it to check which settings a file has, change one, add one or\nremove one. Settings it doesn't touch keep their values. If a task needs a hidden\nvalue, GAIA tells you which setting it is and you can fill it in yourself.\n\nGAIA doesn't open files that are a secret on their own, such as SSH keys, certificates\nand token files.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › The library, and which chat a document goes to",
        "A chat searches only the documents attached to it, never the whole Document\nlibrary, so one chat's files don't leak into another's answers. A new chat\nlists the library's documents and offers to attach them. Picking **Ask about\nyour documents** attaches them all. Ask about a library document\nthat isn't attached and GAIA says so and how to attach it, instead of looking\nfor it on your disk.\n\nA document you ask the agent to index (\"add this file to my documents\") goes\ninto the library and is attached to the chat you asked in. If GAIA says the file\nis still indexing in the background, it appears in **Documents** with your\nnext message in that chat after indexing finishes.\n\nA file outside the folders the library reads from goes in\nas a copy, and the chat says so: edits to the original don't reach the copy.\n\nA document you attach in the message box (**+**, or dropped on it) goes into the\nlibrary too, attached to that chat, once you send the message. It shows in the\nbar above the chat and in the session panel's **Documents**. Remove it there\n(or in the library) and the chat can no longer read it; ask about it and GAIA\nsays to attach it again. Images and recordings you attach are read with the\nmessage but aren't listed.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Adding documents in the Document library",
        "Open **Documents** in the sidebar. With a chat open, use **Add documents to**\nto choose this chat or the next new one. With no chat open, the library shows\n**For your next new chat**.\n\nDrop files on the dashed box, click it to pick files, or use **Browse files**.\nHover over the box for supported formats. Screen readers can read the same\nlist when you focus the box.\n\nTo add by path, type or paste a file or folder into **Add a file or folder by\npath** and press **Add**. A folder adds only the files directly inside it unless\nyou tick **Include subfolders**.\n\nIf a file reaches the library but can't be attached to the chat, GAIA names it\nand says why. **Ask GAIA about these** in the file browser asks only about the\nfiles that were attached, and sends nothing when none were. The file stays\nselected, so you can press it again.\n\nThe list shows the open chat's documents first, under **In this chat**, then the\nrest under **Other documents**. Each row has the name, then its size, when it\nwas added and which other chats use it. The buttons at the row's end open its\nfolder, add it to the chat, or remove it. A long name keeps its end, so the file type stays readable.\nWhen names repeat, the folder appears below each name if GAIA knows it.\nWith more than five files, filter by filename or folder across the whole library.\nLarge groups start with 30 files and keep failed and pending files visible.\nChoose **Show 30 more** to continue browsing.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Editing a document after you attach it",
        "A document you added by its path or from the file browser is read from where it\nis on your PC. Edit and save it, and GAIA reads it again before it answers your\nnext message, so you don't have to add it again.\n\nA file you dropped, attached in the message box, or picked with your PC's own\nfile window is a copy that GAIA keeps. Changes to your original don't reach the\ncopy: add the file again and remove the old one.\n\nIf a document was moved, renamed or deleted, or another program has it locked,\nGAIA says it can't read it instead of answering from its old text.\n\nIf some pages of a PDF are damaged, GAIA reads the others and names the pages it\ncouldn't read. When only part of a page can be read, GAIA keeps that part and\nsays the page was only partly read, so check that page yourself before you rely\non a number or a total from it. On a Mac, or a PC with `pdftotext` installed, a\ndamaged page may be listed as having no text, or not be named at all. To get\nthe missing text, save a new copy of the PDF from a viewer, or get it again from\nits source.\n\nIf the PDF reader times out, split the file into smaller PDFs and try again.\nIf it stops with an exit code, open the PDF in a viewer, save a new copy\nand attach that copy. If GAIA says the reader crashed, update or remove the\nprogram it names; without it GAIA reads PDFs itself.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Limits, indexing progress and links to pages",
        'A chat searches at most 100 documents, or 10,000 passages (about nine long\nbooks), at once. Attach more and the bar above the chat says so, naming the\nlimit the chat reached: the document count, or the passages a few long\ndocuments fill. The first ones attached are searched, and asking about any\nother attached file by name loads it for that question.\n\nGAIA summarizes long documents in sections. If it runs out of time or reaches\nthe section limit, the partial summary tells you how far it got. For PDFs,\ncheck which pages it covered and which had no readable text. Ask about a\nspecific topic to search the rest of the document.\n\nA file appears in **Documents** as soon as GAIA has it, with its progress:\n"Reading page 37 of 229", then "Embedding 412 of 1,180", and a percent.\nWithout a total, a moving bar shows the count. You can close Documents or\nreload the app meanwhile: GAIA\'s eyes read beside **Documents** in the sidebar\nuntil the file is done. Press **Cancel** to stop, and drop the file again to\nrestart. If GAIA closes first, the row says so; press **Retry**.\n\nIf the row says the document search model isn\'t downloaded, open **Settings ›\nModels › Model provider › Manage downloads and disk space**. Select the\nsearch model (normally **EmbeddingGemma 300M**) and press **Apply**. When the\ndownload finishes, press **Retry** on each failed row.',
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Limits, indexing progress and links to pages",
        'When an answer names a document from your library, the name is a link that\nopens the document. For a PDF, each page it cites ("pages 175 and 205",\n"الصفحتان 6–7") opens that page; other formats open at the start. In the\ndesktop app they open in your web browser.\nWhen two documents share a name, each link shows the folder that tells them\napart (`2023/report.pdf`), and a bare shared name stays plain text rather than\nopening the wrong one.',
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Adding a whole folder",
        "Type or paste a folder's path into the library's path box and GAIA adds the\ndocuments directly inside it, or in its subfolders too when **Include\nsubfolders** is ticked, one at a time, while you carry on. The dialog\nlists every file in the folder with what it is doing: **Waiting**, **Reading**,\n**Embedding 412 of 1,180**, **Added**, or **Couldn't add** with the reason\nbeside it (\"looks damaged\", \"is empty\", \"needs a password to open\"). Every\nfile shows in the library at once, waiting, and each is ready the moment it\nfinishes, so you can attach and ask about the first ones before the last one\nis done. Large spreadsheets and\ntext files are read in a helper process, so chat and the rest of the app keep\nanswering while a big CSV is cut into passages.\n\n**Stop adding** leaves the file it is on and the rest; the files already\nadded stay in the library, and the summary says how far it got. Closing the\ndialog doesn't stop anything: reopen it and the list is still there. When the\nfolder is done, a line sums up what was added, skipped and couldn't be read,\nand a file that failed keeps a row in the library with its reason, to retry\nfrom. If adding the folder fails as a whole (the embedding model won't load,\nsay), the dialog stops and says why, and the files it hadn't reached stay in\nthe library marked failed, each with **Retry**.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document › Adding a whole folder",
        "One folder is added at a time: adding another while one runs says so, and you\ncan add it once the first is done or stopped. Quitting GAIA while a folder is\nbeing added asks first. If GAIA closes or stops partway through, the files it\nhadn't added show in the library marked interrupted, each with **Retry**, and\nadding the folder again picks them up. Removing a file that is still waiting\ntakes it out of the folder, and files with the same contents keep one row.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Ask about a document",
        "Indexing problems are covered under Troubleshooting.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Find anything on your PC",
        'Ask GAIA to find files by name, type, content or date. Name the folder to\nsearch, or use the chat\'s working folder. Use **Add a folder** in the **+**\nmenu to give the chat access to another folder.\n\n> *"Find all Python files in my Downloads folder"*\n>\n> *"Show me the largest files on my Desktop"*\n>\n> *"Search my project for files that import pandas"*\n\nWhen you search file contents for "passport", GAIA shows only lines with\n"passport" if it finds any. Otherwise it also looks for spellings such as\n"Passport" and "PASSPORT".\n\nIf nothing matches, the search stops at that folder. In **Ask** mode, GAIA\nasks about each additional folder before searching it. Choosing **Deny**\nkeeps that folder out of the search. You can ask again in a later message.',
    ),
    (
        "agent_ui",
        "Documents, files and history › Find anything on your PC › See what is filling your disk",
        '> *"What\'s using the most space in this project folder?"*\n\nGAIA shows which files and subfolders take up the most space in the folder you choose. It checks names and sizes without reading file contents, downloading cloud files or changing anything.\n\nFor a folder outside this chat, give its path. In **Ask** mode, GAIA asks for permission before scanning it. Choose **Deny** to leave it out.\n\nGAIA spends up to about 20 seconds on the scan. If time runs out or GAIA can\'t read part of a folder, it marks the result as partial. A size marked "at least" can be larger than shown. Ask about a smaller folder to narrow the search.',
    ),
    (
        "agent_ui",
        "Documents, files and history › The folder GAIA works in",
        "A new chat names the project folder GAIA works in, in the message box, when you started it from one. Choose **Add a folder** in the **+** menu to give the chat another folder it may read and write.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The folder GAIA works in › How adding a folder works",
        "- **A new chat** greets you and, in the message box, names the project\n  folder GAIA works in when you started it from one. **Add a folder** in the **+** menu gives the\n  chat another folder it may read and write from its first message, the same as\n  **Add folder** in the session panel; the picked folder shows as its own chip,\n  and its **×** drops it again. The chat's agent is told which folder the chat is working\n  in, so \"this folder\" means the one you picked. This works when GAIA runs\n  its agent as its own process too,\n  as an installed GAIA does. Only an agent too old to be given folders shows\n  no **Add a folder**; update GAIA to pick one. In the desktop app this\n  opens your computer's own folder picker; in a browser GAIA shows its own,\n  where hidden folders (names starting with a dot) stay out of the list until\n  you tick **Show hidden**.\n- **A chat with no folder of its own** works in `GAIA_WORKING_DIR` (or\n  `gaia chat --ui --working-dir <path>`), else the folder GAIA started in,\n  unless that is your home folder. A missing folder, a drive root, the home\n  folder or a protected folder in `GAIA_WORKING_DIR` stops GAIA at startup with\n  a message saying what to change.\n\nIn a chat, the folder chip beside **+** names the folder GAIA works in; click it to see and manage the chat's folders in the session panel.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel",
        "Each chat has a panel on the right that shows what the latest answer used, where the chat runs and what it may touch, and what it produced and changed. Open it with the panel button at the right of the chat's title bar.\n\n| Section | What it shows |\n|---|---|\n| **Environment** | Where the chat runs and what it may touch: folders, permissions, internet, phone access |\n| **This answer** | Sources and data destinations of the latest turn |\n| **Outputs** | Files and other things the chat produced, with actions for each file |\n| **Changes** | Totals for the whole chat, with review, undo and commit |\n| **Skills** | Skills the chat used |\n| **Details** | **Context & performance**, **Agent info** and **Session** |\n\nSections other than Environment appear once they have something to show.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Opening, resizing and when it opens by itself",
        "It starts closed, so a new chat gets the full width. Show or hide it with the panel\nbutton at the right of the chat's title bar. Drag its left edge to resize it\n(or focus the edge and use the arrow keys); the width, whether you opened or\nclosed it, and which sections are expanded are remembered. On windows narrower\nthan about 1,100 px it opens on top of the chat instead, and Escape closes it.\n\nUntil you have closed it yourself, the panel opens on its own when an answer\nin the chat you are looking at creates or changes the chat's first file, so you\ncan see it under **Outputs**. Opening a chat that already made\nfiles leaves it closed, a narrow window never gets it on top of the chat, and\nthe cursor stays in the message box. Once you close it, it stays closed until\nyou open it again.\n\nThe panel reads when it opens, when you expand a section, and when an answer\nfinishes. With **Outputs** expanded, GAIA also checks the latest answer's\nfiles for edits and deletions every few seconds. A closed panel reads nothing.",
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
        "**This answer** shows what the latest turn used and where its data went. A\nturn answered on this PC that read no sources and contacted no website\nusually has nothing to report here. Find any files it wrote under **Outputs**.\n\n- **Sources:** the web pages it read and the document passages it drew on,\n  named by file and page.\n- **This turn:** only what happened gets a line: the cloud provider that\n  answered (such as Fireworks AI or the AMD LLM Gateway), whether your\n  documents stayed here, which websites GAIA's web tools contacted, and the\n  cost (a list-price estimate for Fireworks models). A model on this PC has\n  no cost line.\n\nWhile a new turn runs, the section is hidden rather than showing the\nprevious answer. When every web lookup in a turn failed, it says **Couldn't\nget live data**, so you know the answer isn't based on current information;\nwith the panel closed, its button turns amber.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Environment: where it runs, folders, permissions, internet, phone access",
        "**Environment** shows where the chat runs and what it may touch. Each\nchange applies from GAIA's next step, without a restart:",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Environment: where it runs, folders, permissions, internet, phone access",
        "- **Where it runs:** this PC with its device and backend (for example\n  `GPU · Vulkan`) or the cloud provider, then the model with the context\n  window it loaded with. Hover over the model for the memory in use.\n- **Folders and files:** what GAIA may use in this chat, each with its\n  path; hover over the path for where it came from. **Add folder** gives it another folder, picked\n  the same way as from a new chat's folder;\n  **Remove** takes one away. A removed folder is refused by every file and\n  shell tool, even inside a wider folder, until you add it back. Under full\n  access the file tools still refuse it, and no command or Python code runs\n  in it, but a command or code that spells out a path inside it is not\n  checked. A document attached to the chat is removed from the\n  document bar instead, which also takes it out of the chat's search.\n- **Permissions:** Ask, Auto, Workspace or Full access, the same setting as\n  the shield in the message box. It covers this chat only; new chats follow\n  **Settings → Safety and privacy → Permissions**. Workspace\n  covers the folders listed above, and says here when commands still ask\n  because this PC has no sandbox for them.\n- **Internet** filters the tools this chat can use. Select the info button\n  next to the switch to see what stays connected.\n- **Phone access:** turns mobile access on or off, shows the QR code, and\n  names the phone that connected. On the phone, **Add to Home Screen**\n  (Safari's Share menu, or Chrome's menu) installs GAIA as an app that\n  opens full screen. The app does not keep access between sessions: each",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Environment: where it runs, folders, permissions, internet, phone access",
        "  time you turn mobile access on, scan the new QR code, and if the\n  home-screen app no longer connects, open the new link and add it again.\n\nWhen GAIA runs as a separate program, you can give it another folder,\nbut you can't take a folder away from it.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › What does Internet off for this chat block?",
        "Choose **+ → Internet off for this chat** before your first message or turn\noff **Internet** under **Environment** at any time. This filter blocks\nGAIA's web searches, remote pages in its browser, file downloads, mailbox\nand connector tools, and commands GAIA recognises as going online. GAIA\nalso blocks searches for published skills and attempts to download them.\nLocal work still follows your permission mode.\n\nThe filter leaves your PC's network connection and firewall unchanged.\nScripts and commands, including those a skill uses, can still reach the\nnetwork when GAIA can't tell where they connect. If you use a cloud\nmodel, your messages still go to its provider.\nTo keep model requests on this PC across all chats, turn on\n**Local only**.\n\nThe switch applies from the next tool call, even during a reply. If you\nturn **Internet** off and GAIA can't apply the filter right away, the\napp stops the reply and saves your choice for the next message. If the\nagent is too old to apply it, the app asks you to update before sending\nyour message. Choose **Turn on** above the message box to remove the filter.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Outputs",
        "Look under the answer for a presentation, spreadsheet, PDF or Word document\nGAIA recorded. Choose **Open** to use the current file or the folder icon to\nfind it on disk. Select the file count to unfold a set. In a large set,\nthe first file stays in place while you browse the rest eight at a time.\nUse **Find another file** to search by filename or folder. **Esc** folds\nthe list back up.\n\nSometimes GAIA only saw a file change while a command ran. Those files share\na note under the answer while GAIA has that record. Check the folder and\nchoose **Open current file** to open a particular copy. Seeing a file change\nalone does not add it to **My work** → **Creations**.\n\n**Outputs** lists results from the chat, newest first. Each file has one row.\nIf a file changed in a folder while a command ran, GAIA may have seen the\nchange without knowing which app saved it. A note on that row says another\napp may have saved the file. **Undo** leaves it in place. You can show it\nin its folder. GAIA does not add it to the chat editor on that evidence alone.\n\n**Go to turn** takes you to the last change still in effect. Undo the latest\nedit and the row returns to the earlier version. The line counts cover the\nwhole chat, so a file GAIA created and then edited still says **Created**\nbeside the counts. The row also shows whether the file changed outside GAIA.\n\nUse **Open** or **Show in folder**. Scripts, programs and web pages offer\nonly **Show in folder** because opening them could run code. A missing file\nsays **No longer on disk**. Items an undo removed show as **Undone**.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Outputs",
        "Exports, images, generated audio, scheduled tasks and saved memories also\nappear here. A document GAIA newly indexed can appear here. A file you\nattached stays under **Documents** when GAIA indexes it again.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Changes: review, undo all, commit and create PR",
        '**Changes** totals the edits across the chat, such as "4 files changed,\n+120 −8". Its actions apply to the whole chat. The actions under an answer\napply only to that turn.',
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Changes: review, undo all, commit and create PR",
        "- **Review changes** shows each file as one diff, from before the chat's\n  first turn to after its last. For a file that also changed while GAIA was\n  working, it starts from the version GAIA read again. Type part of a filename\n  or folder to narrow the list. Filtering leaves the commit selection unchanged.\n- **Undo all** puts back the files GAIA edited, as they were before the\n  chat, after you confirm. If a file also changed while GAIA was working, it\n  names the file and keeps the version GAIA read again, unless you check\n  **Restore the original file**. Like undoing one turn, it is all or nothing:\n  if a file changed outside GAIA since, it names the file and changes nothing\n  until you choose to undo anyway. It saves a copy of any version you or a\n  script left that it doesn't put back, and names the folder. Changes made by shell commands, Python\n  snippets or connected tools may not be tracked; see\n  Undo a turn.\n- When the files are in a git repository, **Commit** and **Create PR** open\n  a message drafted from your requests in this chat, which you can edit.\n  Expand the file count to check the paths in a large change.\n  Nothing runs until you press the button in that dialog, whatever the\n  permission mode. **Commit** includes current edits to the files this chat\n  changed, even edits you made outside GAIA. It leaves out files Git\n  ignores (the dialog names them) and files in folders you removed.\n  **Create PR** shows the branch and remote. The list shows files touched\n  in this chat. **Push and open PR** pushes the branch's commits, including",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Changes: review, undo all, commit and create PR",
        "  commits made outside the chat. Uncommitted edits stay on your PC, so\n  commit them first if you want them included. GAIA uses GitHub's `gh`\n  tool and never force-pushes. You can't open a PR from the default\n  branch or while the chat's internet is off.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The session panel › Session and Context & performance",
        "**Session** gives the chat ID with a copy button, when the chat started, its\nagent, and the GAIA and Lemonade versions, for a bug report or a log search.\n\n**Context & performance** shows the model's window beside its title once the chat is measured. It opens\nwith **Context size**, described in\nChange the context size from the chat,\nthen the breakdown described in\nSee how full the context is.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The document pane",
        "When GAIA writes a Markdown or text document, it opens in a pane beside the chat so you read it formatted. A small page under the answer shows its first lines; select it, or **Open here** under **Outputs**, to reopen the document. Switch from **Preview** to **Edit** to change it.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The document pane › Writing, editing and reopening a document",
        "- **It fills in as GAIA writes.** On a local model the text appears while the\n  model is still writing it. Otherwise the pane opens as\n  soon as the file is saved.\n- **A page under the answer reopens it.** Each document an answer wrote gets a\n  small page with its first lines. The document button in the chat's title bar\n  and **Open here** under **Outputs** in the session panel do the same.\n- **You can edit it.** Switch from **Preview** to **Edit**, type, and the\n  change saves itself a moment after you stop. Ctrl+S (Cmd+S on a Mac) saves at\n  once.\n- **You and GAIA edit the same document.** Keep typing while GAIA works: your\n  edits save as you go, and GAIA re-reads the file before it changes it, so it\n  always works from your latest text. What you have typed is also saved the\n  moment you send a message.\n- **Changes to different lines merge.** If GAIA or another app changes the file\n  while you have unsaved text, both sets of changes are kept and the cursor\n  stays where you were typing. Only when the same lines changed does the pane\n  ask which version to keep; it never saves over one you haven't seen.\n- **While GAIA writes a whole file, you read along.** A document being written\n  from scratch streams in and can be edited as soon as it is saved.\n- **Undo knows which edits were yours.** Undoing a turn you typed during first\n  warns that it would discard your edits too.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The document pane › When an answer writes three or more documents",
        "Three or more documents fold into one stack under the answer, such as\n**8 documents**, with the first names beside it. Select it, or press Enter or\nSpace, to spread the pages into a grid; select it again to fold them. It stays\nthe way you left it until you close GAIA.\n\n- **Folded, it still tells you what matters:** which document GAIA is writing and\n  how many are ready, that **One is open beside the chat**, and how many were\n  deleted, declined or not finished.\n- **Long names fade at the end.** Point at a page to see the full path.\n- **Many documents scroll inside the group,** so the chat stays short.\n- **Pages show plain text.** GAIA reads only the start of each file for them, and\n  nothing in a file is run.\n\nOther files, such as code, pictures and sound, aren't in the stack. Open them from\nthe links in the answer or from **Outputs**.",
    ),
    (
        "agent_ui",
        "Documents, files and history › The document pane › Where the pane opens and which files it shows",
        "The pane shares the right side with the session panel and the browser pane, so\nopening one closes the others. It opens on its own only for the chat you are\nlooking at, only on a window wide enough to keep the chat readable, and never\nafter you have closed it in that chat; the cursor stays in the message box. On\na narrow window, select its page under the answer to open the document on top of the chat.\n\nIt shows `.md`, `.markdown`, `.mdx` and `.txt` files that the chat itself\nwrote, up to 1 MB, wherever GAIA wrote them, including a folder you allowed with\nFull access or for this chat only. Taking that folder away from the chat later\ndoesn't hide what it already wrote there. Files the chat didn't change, and\nfiles in a credentials or system folder, aren't shown. Other files open in their own app from **Outputs**. A file\nthat isn't saved as UTF-8 can be read here but not edited. Editing works on the\nPC running GAIA, not over mobile access.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Keep a file or folder unchanged",
        'Name the file or folder in your message, such as *"Don\'t change anything in tests/"* or *"Don\'t change anything in tests/ except conftest.py"*. GAIA refuses to write there for that request. *"Leave tests/ alone"* works too. A file you ask it to write by path still gets written: *"Save the result to data/clean.csv. Don\'t change data/"* saves that one file. If a script it runs changes one of those files anyway, the answer names the file. To lift it while GAIA is working, say so, such as *"You can change tests/ after all"*; only mentioning the folder keeps it. A rule with a condition, such as *"unless you have to"*, leaves the choice to GAIA. Name the path: GAIA doesn\'t enforce *"don\'t change the tests"* without one. *"Don\'t delete anything in src/"* doesn\'t block anything either, because GAIA may still need to edit those files; say *"don\'t change"* to keep them as they are. The rule covers one request, so repeat it in your next message if you still want it.',
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn",
        "Before GAIA changes a file, it saves a copy. When a turn changed files, its answer shows **Review changes** and **Undo this turn**. Undo asks you to confirm, then puts back the files GAIA edited itself. When the turn ran something Undo can't put back, the answer adds a small note, in the same words as its steps, such as **Undo doesn't cover this: Ran 1 command** or **Saved a draft in your mailbox**; click it to see everything that stays. It also lists what changed in GAIA's memory and automations: a memory it erased, one you asked it to save, or a reminder it set, changed, paused or removed. Where you can still change it, the note says where.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › What Undo does, and when it refuses",
        "- **Review changes** shows what the turn did to each file, as a diff.\n- GAIA leaves temporary working files out of the count. It still lists files its\n  answer names, media and transcripts it saves, and images or documents it\n  made in its temporary folder when there is no other output. If you want to\n  keep a file from that folder, save a copy elsewhere before you delete the\n  chat or close GAIA.\n- **Undo this turn** asks you to confirm. It restores edited or deleted files\n  and removes new files, even after you restart GAIA.\n\nIf a file changed while GAIA was working, GAIA may have read it again before\nthe next edit. A script could have changed it, or you could have saved it yourself.\nBy default, Undo keeps the version GAIA read again, including a deletion.\nTo go back further, check **Restore the original file** next to its path.\nIf the file did not exist at the start, the choice is **Remove this new file**.\nLeave a box unchecked to keep the later version. **Undo all** in the session\npanel offers the same boxes; there, the original is the file from before the chat.\n\nUndo is all or nothing. If a file changed after the turn, GAIA names it and\nchanges nothing. Undo the later turn first or choose **Undo anyway and save a\ncopy**.\n\nUndo saves a copy of any version you or a script left that it doesn't put back,\nand names the folder. GAIA's own drafts are not saved unless you undo anyway. The\ncopies stay for as long as the undo history is kept.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › What Undo does, and when it refuses",
        "GAIA compares each file with the bytes it wrote. This covers direct writes,\nedits, downloads, images, audio, 3D models and transcripts. Undo also covers\na separate copy you asked GAIA to save, a listening script and transcript\ntimings. Even an edit you made before the answer appeared can trigger a\nconflict.\n\nIf GAIA couldn't record a finished media file or transcript, it leaves the\nfile in place and warns that Undo may be incomplete. For shell commands,\nGAIA checks the state of the recorded files at the end of the turn.\n\nOn macOS, undoing a change in Documents, Desktop or Downloads can need its own\npermission, separate from the one the agent got for making the change. If macOS\nis asking, Undo says so: answer the dialog, then undo again. If access was\ndenied, allow GAIA in **System Settings > Privacy & Security > Files and\nFolders**.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › Commands and code Undo can't reverse",
        'Before running a simple shell command, GAIA can back up files it expects\nthe command to delete, move, rename, copy over or write with `>`. This can\ninclude wildcards and folders. The limits are 64 MB per named file and up to\n1,000 files or 128 MB across folders per command. On Windows, shell tracking\nrequires Git Bash.\n\nIf a command, script or connected tool may have changed files outside these\nbackups, the answer lists what Undo cannot cover. Click the notice to see\nthe actions and why they may need a separate check. "Possibly" in front of an\naction means GAIA lost touch before it ended, so check whether it happened.\n\nWhen a script names a folder by its full path, GAIA can save that folder’s\nfiles within the same limits. For example, if a script sorts your inbox into\nsubfolders, Undo can return the recorded files to their old locations. A\nfolder above the limit or with a file GAIA can’t copy may be left out.\n\nA script can save a picture or document in its working folder without GAIA\nrecording a copy for Undo. The file can still appear under **Outputs**.\nUndo leaves it in place. Check the file before removing it. A file another\napp saved in that folder while the command ran can appear here too.\n\nReview the list of actions outside Undo before restoring files. A script\ncan also write elsewhere. Installations, changes to connected services and\nother unrecorded effects remain after Undo.',
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › Steps that never ran",
        'A step that never ran says why. "You declined" means you said no at a prompt,\n"Timed out" means nobody answered it, "Not run, not needed for this request"\nmeans GAIA judged the step unnecessary, and "Blocked by GAIA" means one of\nGAIA\'s own rules stopped it without asking. A finished turn\'s line says how many\nsteps failed, for example "Ran 3 commands, 1 failed". It counts only the files\nGAIA really wrote. A save cut off when GAIA closed says it "didn\'t finish".',
    ),
    (
        "agent_ui",
        "Documents, files and history › Undo a turn › How long copies are kept",
        "**Settings → Safety and privacy → Privacy → Undo history** sets how long copies are kept (7 days by\ndefault) and how much space they may use (500 MB, oldest first), and shows how\nmuch they use now.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work",
        "On the desktop, open **My work** in the sidebar. You can keep an answer with a project, find a file you made, or ask GAIA to bring something back to your attention. Your original chats and files stay where they are.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Keep a decision with a project",
        "Suppose your launch plan is spread over three chats. One also covers hiring, and only the answer about the launch date matters.\n\n1. Open **My work → Projects → New project**. Give it a name and a **Next step**, such as “Decide whether to extend the beta.” Select the chats and library files you want to keep together. You can also choose **Review group** when GAIA notices that chats share a library file. Review the sources before you save.\n2. In the mixed chat, choose **Save exchange to project** under the answer about the date. To keep a whole chat instead, open its sidebar menu and choose **Add to project**.\n3. Open the project and choose **Start a chat**. Review the question. Choose any notes, excerpts or documents you want to include. Clear **Keep the new chat in this project** if this conversation should stand alone.\n4. Choose **Continue in new chat**. Check the text, files and model before you send. Linking a chat to a project does not give the model every message in that project.\n\nIf the message box is already in use, finish that draft or clear it first. To put a finished project away, open **More project actions → Archive**. You can bring it back from **My work → Archive → Restore**. A reminder on the project waits in the archive too, and returns when you restore it.\n\nWhen a **Next step** is ready to act on, open the project and choose **Make it a task**. The step moves to the project’s task list.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Track tasks across projects",
        "Open **My work → Tasks**, type in **Add a task** and press **Enter**. The box is ready for the next one at once, and the task joins your list as soon as it is saved. If that takes a moment, GAIA shows what it is saving. A title is enough. Beside it, choose **Today** or **Tomorrow**, or pick a project. Otherwise the task goes into **My tasks**. You can rename that list. If you archive it, your next task there brings it back. A project you pick stays picked for the next task. You can add tasks the same way inside a project. What you just added sits under **Added** at the top until you next open the list. If a task can’t be saved, GAIA keeps your words until you quit and shows **Try again**, even if you have moved to another tab. If you have already closed My work, a line above your chat says so. A task from a project with a private chat never moves to another project.\n\nFor a deadline, an owner or notes, choose **Add with details** (the **⋯** button). Your typed words come with you. Owner, status and notes are under **More details**. Save a task or project before you quit GAIA; unlike a chat message, a form you haven’t saved doesn’t come back.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Track tasks across projects",
        "- **Plan for** is the day you plan to work on it. **Due date** is the deadline. For example, work on a presentation on Tuesday and set the deadline to Thursday at 3 PM. A date without a time stays current until the end of that day. A timed deadline displays in your local time.\n- **Open** groups your tasks under **Overdue**, **Today**, **Upcoming** and **No date**.\n- **Today** brings overdue tasks, work due today and unfinished plans through today together. **Waiting** keeps a handoff visible. Putting a name in **Owner** keeps track of who has the next step. It gives them no access and sends no notification.\n- Open a task and choose **Mark complete** to finish it from there. The box beside it in the list does the same.\n- Open a saved task and choose **Draft a message** or **Find time**. Review the request in the message box. For a task marked **Waiting**, the message asks for the next step and a date. Only the task title and any deadline go into the draft. Opening a draft leaves your calendar and messages unchanged.\n- Check a task off to record when you finished. You can check off several in a row. **Undo** takes back the latest one first and restores its last status. If a change can’t be saved, GAIA says which task and puts it back. Open **Completed** to compare the finish time with the deadline or reopen the task. Archiving a project keeps its tasks with it. Deleting the project removes its tasks.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Track tasks across projects",
        "Tasks are saved on this PC. When personal suggestions are on, a task from your plan can come back on a Home card. Open it to find that exact task. For a recurring check by GAIA, use **Scheduled**.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Follow a chat, project or file",
        "Open a chat’s menu and choose **Follow**. For a project or library file, open **My work → Following → Follow something**.\n\n- **For a date**, choose **On a date I choose** and write a note such as “Return the signed school form.” You can keep it out of suggestions until then. On return, open the source, move it to **Tomorrow**, or choose **Done**. **Undo** restores the reminder. The reminder and its note still come back if you delete the chat or file in the meantime.\n- **For a change**, follow a chat’s message count or run status, a file’s library record, or the sources linked to a project. An update such as “2 more messages” tells you why a chat came back. If several sources changed, check the list before marking them all reviewed. You keep following them. A chat you have already opened and read is not reported again.\n- **While you’re writing**, the small number beside **My work** opens the updates ready for review. Everything you follow is in **Following**, including when home suggestions are off, except projects you have archived. To pause or stop following something, open it and choose **Edit** if the reminder is showing.\n\nIf My work says this version of GAIA can’t read your saved work, update GAIA first. **Start fresh, keep the old copy** gives you an empty My work and leaves the old one stored on this PC.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Follow a chat, project or file",
        "GAIA checks its own records while the app is open and when you return. Editing a file outside GAIA can go unnoticed until its library record changes. To check an external service, choose **Prepare a recurring check** and review the prompt and timing in Scheduled. Following something never starts a recurring task.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Find a decision when all you remember is one word",
        "Open **My work** and search for a word, such as `Baker`. It might be in a project note, a note on something you follow, a conversation, a library filename or the name or folder of a spreadsheet you made. Private chats stay out of My work.\n\n1. Check the matching line under each result. Open the ski weekend project to review the plan. Press **Esc** to return to the same search.\n2. Choose the line about the cabin to open that part of the conversation. GAIA briefly highlights the matching words. If formatting splits them up, look for an outline around the message. Your draft in that chat stays in the message box.\n3. To narrow the list, choose a section such as **Chats**. You can also filter chats for an unfinished draft, an unread result or a question waiting on you.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Check which version of a file you are looking at",
        "Open **My work → Creations** and search for a filename, folder or chat title. Compare folders if two reports have the same name. Open a result to see the answers that created or changed it.\n\nWhen one answer produces four or more consecutively numbered files in the same folder, you may see a stack. Open it and choose a number. For example, choose **12** to check **chart-12.svg**. Use the arrow keys to move between numbers and **Enter** to select one. In a narrow window, use the grid button to see all the numbers again. Searching lists each matching file separately.\n\nIf you press **Stop** after GAIA saves a file, check **Creations** for it. Working copies can appear here too if GAIA was still recording the changes. The chat's **Outputs** panel can show additional files from a large job.\n\n- **Preview current file** and **Open current file** use what's on disk now.\n- **See changes** shows an edit recorded with an earlier answer. A minus marks a removed line. A plus marks an added line. A notice tells you when part of the change is missing. Choose **Hide changes** to close it.\n- **Go to source** returns to the conversation, even if the file moved. Save separate copies if you need older versions.",
    ),
    (
        "agent_ui",
        "Documents, files and history › My work › Choose what appears under the message box",
        "With Memory on, **New chat** can suggest a draft, an update on something you follow or a next step from a project. Select **Why this suggestion?** on a card to see the reason. You can dismiss it or choose **More ideas** without changing your message.\n\nIn **My work → Home suggestions**, choose **Use my work**, **Examples only** or **Hide suggestions**. **Reset suggestions** clears your past topic choices and dismissals. It leaves your projects, conversations and the things you follow intact. Private chats stay out of personal suggestions. GAIA can use the presence of a saved draft and its local edit time to offer a shortcut. It does not read your unsent words to choose suggestions. Find older drafts and results in **My work → Chats → Drafts** or **Unread**.\n\nSuppose you used **Choir rehearsal notes** on the last two Fridays. This Friday you may see both dates on one card. Choose **Continue chat** for the most recent one, or select **2 chats** to pick a date. **Dismiss** puts both away. **Undo** brings them back. The original chats stay in place.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats",
        "The sidebar keeps **New chat**, **Documents** and **Memory** above your chats. On the desktop, open My work for projects, tasks, files you made and things you follow. Open **More tools** for **Usage**, **Scheduled**, **Connectors** and **Skills**. Press `Ctrl+K` (`⌘K` on macOS) to find a chat by its title or by anything said in it.\nWhile the list shows **Loading**, you can start a new chat. If the list fails to load, GAIA tells you and tries again automatically.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › The sidebar",
        "- **Draft** marks an unfinished message beside its chat or **New chat**. Only\n  the label appears in the sidebar. Select the chat to resume writing.\n- Leave **More tools** open to keep its shortcuts handy. GAIA remembers the choice on this device.\n  The collapsed sidebar still shows the tools as icons. Memory opens as a page.\n  Scheduled and Documents open as dialogs over your chat; Connectors and\n  Skills open their tabs in Settings.\n  **Needs you** at the top holds chats waiting on a permission or a question, and a chat\n  leaves it once there is nothing left to answer: you answered, the time ran out, or the turn ended;\n  **Pinned** comes next, then Today, Yesterday, Previous 7 days\n  and older. A mark and a word on each chat say how it stands: **Working**,\n  **Needs your OK**, **Has a question**, **Ready**, **Stopped** or **Failed**. A finished chat keeps\n  its ring and word until you open it, then goes back to a plain line; a failed\n  one keeps its ring until your next message. A working chat shows GAIA's eyes and\n  says its step and how long it has run\n  (every state). Chats with the same title show when each was last used,\n  so you can tell them apart. Eval and\n  scheduled runs are hidden behind **Show background runs** at the end of\n  the list. To rename a chat, double-click it or click the pencil on its row;\n  Enter saves, Escape cancels. Right-click any chat in the sidebar to open its\n  menu with **Rename**, **Change icon**, **Pin**, **Copy session ID**, **Copy title** and\n  **Delete**. For a regular desktop chat, you can also choose **Add to project**",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › The sidebar",
        "  or **Follow**. Deleting a chat hides it at once and shows a toast with **Undo**\n  for 10 seconds; Undo brings it back where it was. On a phone, each chat has one\n  **⋯** button instead of the pencil, pin and delete icons; it opens the same\n  menu, and Delete acts at once the same way.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › The bottom of the sidebar",
        "Here you see where answers are generated right now (the place, such as Local or\nFireworks AI, above the model's name, which wraps onto a second line rather than\nbeing cut off; hover for the full text and the model's exact ID), then notifications,\nmobile access and Settings. Collapse the sidebar with `Ctrl+B` (`⌘B` on macOS).",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Chat icons",
        "- When GAIA names a chat, it also gives it a small colored icon, such as a plane for\n  a trip or a bug for a code problem. Most models suggest an icon in the same\n  request as the title. If the model suggests none or is too small to be asked\n  (Qwen3.5 2B), GAIA picks one from the title's words. Older chats get theirs\n  that way too. A chat with no clear topic keeps a plain speech bubble.\n- When the compact model server in **Light**\n  or **Balanced** has one slot, GAIA names the chat from your first message and picks\n  the icon from the title's words. A title you type stays as you wrote it.\n- While a chat works, waits for you or has failed, that status shows in the icon's place.\n- To change one, right-click the chat (on a phone, tap **⋯**) and choose **Change icon**,\n  then pick an icon and a color. GAIA never replaces an icon you picked; **Let GAIA pick**\n  hands it back. Renaming a chat changes its icon only when the new name clearly fits another.\n- To turn them off, switch off **Chat icons** in **Settings → General**. Only the icons you\n  picked yourself still show.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Search chats",
        "- Large groups show their total and start with 30 chats each, even in **Today** and **Pinned**. **Needs you** always shows every chat.\n  Up to 30 additional chats with unfinished drafts stay visible in each group.\n  Choose **Show 30 more** to keep browsing. Search covers the whole list even\n  when you haven't opened the rest. Large search results also appear in batches.\n  The arrow keys reveal the next matches as you go. Your current chat, unread chats and chats\n  still working or queued stay visible.\n- **Search chats** (`Ctrl+K`, `⌘K` on macOS): finds a chat by its title or by\n  anything said in it, ignoring case and accents, so `resume` also finds `Résumé`. A chat that\n  matched inside a message shows the line around the match. Use the arrow keys\n  and `Enter` to open a result, `Escape` to clear. Private chats are searched\n  too; the search runs on your PC and nothing is sent anywhere.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Chats from retired agents",
        "Every chat runs the GAIA agent. Chats made by the retired `chat`, `doc` and\n`file` agents stay readable but can't be continued; start a new chat instead.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Export a chat",
        "Use the download button in the chat's header to save a chat as a Markdown file. When the header is too narrow to show the chat's whole title, **Browse files on this PC** and **Export as Markdown** move into its **…** menu.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Export a chat › Sessions and the command line",
        "Sessions let you organize conversations by topic. They sync between the CLI (`gaia chat`) and the Agent UI — start in one, pick up in the other. Export any session as Markdown or JSON from the session menu.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Delete a chat",
        "Deleting a chat removes its queued messages too. They stay queued while the\nUndo toast is up, and go when the delete commits after 10 seconds, or when you\nclose the app inside that window.\n\nA chat deleted somewhere else, in another window, in the TUI or by **Delete\nchats older than**, leaves the screen if it is the one open: the view moves to\nthe chat with the latest activity, or to a new chat when none is left, and an\nanswer it was still writing stops there. Its unsent draft goes with it.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Your chats › Delete a chat › What stays in Memory",
        "Deleting a chat, one at a time or with **Settings → Safety and privacy → Privacy → Delete all chats**,\nalso removes its conversation and tool calls from Memory. What GAIA learned about\nyou from it stays under **About you** in Memory. The chat menus and the\n**Delete all chats** dialog say so.",
    ),
    (
        "agent_ui",
        "Documents, files and history › Shortcuts",
        "| Shortcut | Action |\n|----------|--------|\n| `Enter` | Send message |\n| `Shift+Enter` | New line |\n| `Escape` | Stop agent response |\n| `↑` (empty message box) | Edit your last message, or the last one queued |\n| `Escape` (editing a message) | Put the message back as it was |\n| `Ctrl+K` | Search chats |\n| `Ctrl+N` (desktop app) or `Ctrl+Shift+O` | New chat |\n| `Ctrl+B` | Show or hide the sidebar |\n| `Ctrl+,` | Settings |\n| `Ctrl+/` | List these shortcuts |\n| `Ctrl+Shift+B` | Show or hide the browser pane (desktop app) |\n| `Ctrl+Shift+S` | Select an element in the browser pane |\n| `` Ctrl+` `` | Show or hide the terminal (desktop app) |\n| `Ctrl` and `+`, `-` or `0` | Zoom in, out or back to normal size (desktop app) |\n| `Ctrl+Q` | Quit GAIA (desktop app) |\n\nOn macOS, press `⌘` where this table says `Ctrl`; the app labels its shortcuts that way there. `Ctrl+/` lists every shortcut.",
    ),
    (
        "agent_ui",
        "Models, control and privacy",
        "You choose which model answers, the app tells you where each chat goes, and you decide how much GAIA asks before it acts.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs",
        "The chip under the message box shows where chat runs and on which model; click it to switch. The menu has up to three choices:\n\n- **Local**: on this PC.\n- **AMD LLM Gateway**: AMD's network. Listed only when this PC reaches the gateway, or while chat runs on it.\n- **Cloud**: third-party providers, such as Fireworks AI, Venice or one you added.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs › What each mode moves",
        "| Mode | Chat | Everything else |\n|---|---|---|\n| **Local** | A model on this PC | On this PC |\n| **AMD LLM Gateway** | A model AMD hosts on its own network | On this PC (except images on a `vision` model) |\n| **Cloud** | Fireworks AI, or another third-party provider you connected | On this PC (except images on a `vision` model) |\n\nThe gateway and Cloud move chat, and reading images when the selected hosted model can read them: it carries the `vision` label in the model catalog or, for a provider you added, the provider's own model list says it accepts images (unless a local `vision_model` is pinned). Other hosted models still read images on this PC. Transcribing audio, reading aloud, creating images, and searching your documents and memory stay on this PC in every mode: the providers don't offer speech or image creation, and GAIA hasn't tested the rest there yet.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs › How switching behaves",
        "- **Each mode remembers its own chat model**, the gateway and Cloud included: going from one to the other and back reopens each on its model. Open a mode in the menu (the arrow beside it) to pick from its models; picking one under another mode switches to that mode too.\n- **Type in the menu's search box** to filter every mode by model or provider name. Matching modes open on their own, and the search also finds Fireworks models the short list hides.\n- **Unavailable** marks an online model the provider still lists but couldn't serve. Press **Choose another model** under the failed reply to open the menu. The warning clears when that model answers again. A blocked message or a rate limit leaves the model unmarked.\n- If a reply says **This model isn't available**, press **Choose a model** to open the menu. If the latest reply failed on the ID you typed in **Settings → Advanced → Custom model ID**, **Clear custom model ID** removes that override. GAIA returns to your previous pick if you had one. If clearing would leave the same model selected, GAIA asks you to choose another one first. Neither button resends your message.\n- **New cloud models show up on Refresh.** Click the refresh icon beside a connected cloud provider in the menu, or **Refresh** under **Settings → Models → Model provider**, to pull newly released models without restarting GAIA.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs › How switching behaves",
        "- **A key that found no models gets a retry.** If a provider's model list doesn't arrive, the menu says the key may be wrong or the provider didn't answer, since GAIA can't tell which. Click the refresh icon beside the provider to ask again; if it still finds nothing, check the key under **Check your key**.\n- **A switch that can't work is refused, and you stay where you were.** Cloud needs a working key, the gateway needs connecting, and Local needs its model downloaded. The menu says which, and what to do.\n- **GAIA never changes mode on its own.** If a cloud reply fails, it says so; it doesn't answer from a local model instead.\n- While GAIA is answering, a switch waits for your next message, and the chip shows what comes next.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose where GAIA runs › Run mode settings and the terminal UI",
        "The top of **Settings → Models → Model provider** (**Advanced → Customize run modes** beside the chip, or **Customize…** in its menu) shows the modes side by side: the chat model each uses, what serves every other capability, and **Reset to defaults**. Reset puts Local back on the model setup chose for this PC, the gateway back on its first recommended model, and Cloud back on GAIA's first recommended Fireworks model.\n\nThe mode follows the model. If you pick a gateway or cloud model under **Settings → Models → Model provider** or in the terminal UI, the chip names it the next time you look. The terminal UI has two modes, `/mode local` and `/mode cloud`, and counts the gateway as cloud; see the TUI guide. Local only blocks the gateway and Cloud entirely.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model",
        "Open **Settings → Models → Model provider** to pick the model and provider. Local models run on your graphics chip (GPU) or, on a Ryzen AI PC, on the AI chip (NPU); GAIA picks the right one for each model.\n\n| Provider | What it needs | Where your chat goes |\n|---|---|---|\n| **Local** | Nothing | Stays on this PC |\n| **Fireworks AI** | An API key | Sent to Fireworks AI (usage may be charged) |\n| **AMD LLM Gateway** | A gateway key (and URL, if not the default) | Sent to your gateway |",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › What runs on this PC, and the NPU",
        "On this PC, GAIA offers the two ways to run a model it has tested: the graphics chip (GPU), and the AI chip in a Ryzen AI PC (NPU). See NPU Acceleration for the NPU.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › What each model can do",
        "GAIA offers fewer tools to smaller models such as Gemma 4 E4B and Qwen3.5 4B or 2B. If a tool is missing, check the model list and the settings for that feature.\n\n| Task | What to check |\n|---|---|\n| Create pictures | Choose a larger chat model. |\n| Generate music or sound effects | Choose a larger chat model and set up audio generation. |\n| Read mail | Connect a mailbox and give GAIA read access. |\n| Install a skill | Use an interactive chat with web access and the skill service available. |\n| Save skill corrections | Choose a larger model and enable learning in a saved chat. |\n\nSmaller models can mix up tools. Check important answers against the source documents. For account and permission options, see Settings.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › The model in use",
        "**Settings → Models → Agent** shows the model in use: what it runs on, and **Context size**. Pick another model in the composer's menu or under **Settings → Models → Model provider**.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › The model in use › The model in use, in full",
        "**Settings → Models → Agent** has the **Model in use** card: the model, what it runs\non, and **Context size**. Under **Settings → Models → Model provider**, a provider's\nmodels sit in groups you can open and close: **Downloaded**, **Available to\ndownload** and **Not available on this PC**, with the reason. A search opens\nevery group it matches. Models GAIA has verified come first, in the order\nsetup lists them.\n\nEach row shows chips for the device (graphics chip or AI chip), whether it's loaded and\nwhether it fits this PC. **Details** has where it runs, such as \"GPU · Vulkan\"\nor \"NPU · FLM\", and the speed measured here. You don't pick the device: each\nmodel is built for one. A loaded model shows the device Lemonade reports for\nit, and says so plainly if that isn't the expected one (a GPU model that fell\nback to the CPU runs slowly). On Linux, if your account can't open the GPU, the\nchat says the model is running on the CPU and how to fix it; see\nTroubleshooting. **Context size** goes up to the\nlargest window that fits; **Automatic** is GAIA's choice, and a size you pick\nis kept for that model. For a model GAIA has no memory figures for, you can\npick from 32K up to the window it was trained for. GAIA can't check those fit\nfirst, so a size too large fails to load and says so. The same choice is in each\nchat's session panel, where a smaller size checks the chat's history first; see\nChange the context size from the chat.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › The model in use › The model in use, in full",
        "**Context cap** sets the largest window GAIA gives any model, local or cloud. It is\noff by default, so each model gets its full window where memory allows. A cap lowers\na local model's **Automatic** size and the window a cloud chat's history and documents are fitted to,\nso it uses less memory and resends less with each message. A model that is already loaded with a larger\nwindow stays loaded. GAIA applies the cap from your next message and during long tasks.\nAs the chat fills up, gaiacpp clears older file contents and tool results to make room.\nIt can read them again. If the request still exceeds the cap, GAIA sends it and shows a\nwarning in the chat with the request size. When the cap falls below the smallest window\na local model supports, the card tells you and the model\nkeeps that smallest window. A **Context size** you pick for one model wins over\nthe cap. `gaia config set max_context_tokens <tokens>` sets it too, and `0` removes it.\n\nFor a local model, **Thinking level** lists the levels Lemonade reports while\nthe model is loaded. Without a list, GAIA shows the levels it knows for that\nmodel or an **On** and **Off** switch. Some model templates ignore the switch.\nOn Qwen3.5 2B and 4B, GAIA offers only **Automatic** and **Off** because\nthose models repeated their reasoning in tests with thinking enabled.\n**Automatic** uses the model default.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › The model in use › The model in use, in full",
        "Under **Sampling**, a lower **Temperature** makes answers more predictable.\n**Top-p**, **Top-k** and **Min-p** narrow the choice of the next token.\nA **Repeat penalty** above 1 discourages repetition. Leave a field blank for\nits default, then press **Save sampling**. A zero is an explicit choice.\n\nGAIA remembers these choices per model across restarts. They apply from the\nnext message in the Agent UI, the terminal UI and local `gaiacpp -p` runs.\n**Reset to defaults** clears both thinking and sampling for this model.\nIt leaves the context size, context cap and other models alone.\n\nIf you see **Thinking level** without **Sampling**, update and restart GAIA,\nthen reload the app. If the server did not return the settings, **Try again**\nchecks for them without changing your saved choices.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › The model in use › When the model you picked is gone",
        "If a cloud provider is no longer connected, its models can't run. A notice at the top\nsays which provider it was, and the card is titled **Last model picked** instead of\n**Model in use**. Choose **Reconnect** to add the provider again: the form opens on\nthat provider and asks for its key. If it isn't in the form's list, enter its address\ntoo; its name is already filled in. Or choose **Pick a model** to use another one. If\nthe provider is still connected but dropped that model, the notice says so and offers\nonly **Pick a model**.\n\nWhen GAIA has no record of who ran the model, it says it can't find it and calls it\nneither local nor cloud. GAIA never switches to another model by itself: messages you\nsend stop with the same explanation until you choose.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Switching models",
        "Pick another model from the run-mode chip or **Settings → Models → Model provider**. On most PCs a local model starts loading right away, and you can type while it loads.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Switching models › Switching models and providers, loading and the model pill",
        "The run-mode chip in the composer lists the same models under **Local**,\n**AMD LLM Gateway** and **Cloud**, with setup's **Verified**, **Untested** or **Experimental** tag on each local model\n(**Untested backend** in place of **Untested** for one on a backend GAIA hasn't tested) and\nthe verified ones first among those to download. It fits the window and scrolls\ninside. While GAIA is answering, a mode or model you pick there applies to your\nnext message. On most PCs, a local\nmodel you pick starts loading right away, and a banner counts the seconds; you\ncan type meanwhile, and a message waits for the load. On a PC with under 24 GB\nof RAM, it loads with your first message instead. If the model can't load,\nfor example because other apps hold the memory it needs, the banner says why and\noffers **Try again**. A message you sent that couldn't go out goes back into\nthe message box, so you can send it again once the model loads. The model pill\nat the bottom of the sidebar shows whether the model is loaded, warming up or\nstopped, where it runs, memory in use and free, and its context window, with a\n**Restart** button. On a Lemonade you run yourself, GAIA asks before Restart\nreloads its model and never starts that server for you.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys",
        "Add a provider's key in **Settings → Models → Model provider** and its models join the list. Keys are masked and kept in your PC's credential store. Choose an AI provider explains the providers.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys › Cloud providers and keys, in full",
        "Choose an AI provider explains the providers in depth.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys › Cloud providers and keys, in full",
        "- With Local only on, connecting Fireworks AI or the gateway\n  and selecting a cloud model are refused, with the providers shown as blocked. Turn it\n  on or off in **Settings → Safety and privacy → Privacy → Local only**; the CLI equivalent is\n  `gaia config set network_policy local_ai_only` (or `cloud_allowed`). A saved cloud\n  model isn't restored.\n- Keys are masked, go only to GAIA's local model server and your OS credential\n  store, and are refused over mobile access. A saved key shows as a read-only row with\n  its last four characters and whether it's connected. **Replace** swaps it, and\n  the trash button removes it here and for future sessions. A key set in the\n  environment shows where it's set and can only be changed there.\n- On macOS, the first read of a saved key after reinstalling GAIA opens a\n  Keychain dialog. Until you answer it, the model list says macOS is asking for\n  keychain access instead of offering to add a key. Click **Always Allow** and\n  the list fills in on its own.\n- If you close the OS key store's unlock or \"new keyring\" prompt without\n  unlocking it, GAIA doesn't ask again for five minutes. The model list and\n  **Settings → Models → Model provider** say the key store is locked and offer **Try again**,\n  which asks the OS once more.\n  Connecting a provider, picking a cloud model, or connecting or testing a\n  connector also asks again.\n- The AMD LLM Gateway is offered only where this PC reaches it. Off AMD's\n  network or VPN it is left out of first-run setup, the mode menu, the model",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys › Cloud providers and keys, in full",
        "  menus and **Settings → Models → Model provider**, even if you connected it before.\n  Connect to AMD's network or VPN and open the menu or Settings again to see it.\n  While chat already runs on the gateway it stays listed, and its page reads\n  \"No network available — can't reach llm-api.amd.com (needs AMD's network or\n  VPN)\" with **Check again**. When Lemonade runs on another machine, or a proxy\n  carries this PC's traffic, GAIA cannot check the network, so a gateway you\n  already connected stays listed.\n- In **Settings → Models → Model provider**, a provider's recommended models appear first. Choose\n  **Show all models** to reveal the rest; searching also finds unranked models.\n  Each recommendation includes the benchmark result behind the pick.\n- The model you choose is remembered across restarts (shared with the TUI). If\n  it can't be restored, a one-line notice says why and asks you to pick one.\n- When a provider is about to remove the model you saved, GAIA moves you and your\n  chats to its replacement. A one-line notice names both models and stays until you\n  close it; **Pick a model** there opens the model settings if you'd rather use another.\n- Switching from a local model to a cloud one shows the privacy note first.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Choose a model › Cloud providers and keys › No local model server yet",
        "If you chose a cloud provider during setup and this PC has no model server yet,\nthe banner, **Settings → Models → Model provider** and **Settings → Advanced** offer **Set up local\nmodels**. It reopens setup on **On this PC**, and **Back to GAIA** leaves it with\nnothing changed. Finishing it switches GAIA to the model it installed.",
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
        "Cloud models show their price before you pick them, and **Settings → Models → Model provider** shows this month's cost. Set a **Monthly limit ($)** there: once it is reached, the app stops sending chats to the cloud and tells you how to go on.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Cloud cost and limits › Prices, the monthly total and the limit",
        "Before you pick a cloud model, setup and **Settings → Models → Model provider** show what it\ncosts per million tokens at the provider's list price; a model with no\npublished price shows none (the gateway's prices are set by whoever runs it). In setup the listed models are a\nchoice: the provider's top pick is marked **Default** and picked, and the\nmodel you pick is the one chat uses. Once the key works, setup says so and\nnames that model. The AMD LLM Gateway is listed only on a network that can\nreach it, unless you picked it before. **Settings → Models → Model provider** also shows what\nthis month's cloud chats (background goal runs included) have cost and lets\nyou set a monthly limit; once it is reached, goals wait instead of running. GAIA warns\nwhen you're close, and once you reach it, it stops before sending a chat to the\ncloud and tells you how to go on: raise the limit, allow more for this month,\nor use a model on this PC. The total is an estimate at list price, with cached\ninput at its cached rate; it leaves out turns stopped before any reply, and\nturns that fail before any reply with no usage reported (an answer stopped\npartway still counts, since the provider may bill it), so your provider's bill\nis the final word. From a phone over mobile access you can only lower the\nlimit; raising or removing it, and allowing more for the month, happen on the\nPC running GAIA.",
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
        "Each tile shows one number and a graph; point at a tile for what\nit means and the details behind it.\n\n- **This PC**, on the first row: CPU, GPU, NPU, memory and network use, as\n  Windows Task Manager reads them, then **Power** and **Temp**. A GPU or NPU\n  shows the load of its busiest engine. Network shows what each connected\n  adapter sends (↑, the dashed line) and receives (↓). A PC with several GPUs\n  numbers them from 0. Virtual adapters, such as Hyper-V, WSL and VPN ones, are\n  left out, as Task Manager leaves them out. Memory figures show in binary GB\n  (1024^3 bytes per GB, labelled GB as Task Manager shows them), so a 128 GiB PC\n  reads 128 GB in memory tips and in setup alike.\n- **The model**, on the second row: **Speed** (how fast the answer is written),\n  **First word** (the wait before it starts to appear) and, for a model on this\n  PC, **Reading** (how fast it reads your prompt and documents). For a cloud\n  model, **Cost** shows what this chat has cost at list price. These update\n  after each answer, and their graphs show this chat's last answers. Pointing\n  at **Speed** shows how long the last answer took and how much of that was the\n  model and how much was tools. While a model on this PC writes, **Speed**\n  shows how fast it is writing right now, with a dot beside its name; once the\n  answer ends, the answer's measured speed takes its place. A cloud model\n  shows its speed only once the answer ends. An answer too short to time, such\n  as one word, has no speed of its own: the tile keeps the last speed it\n  measured for that model, or shows a dash.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › How to show CPU temperature or change its unit",
        "If the resource strip is hidden, open **Settings › General** and turn on\n**Show resource usage in chats**. If **Temp** is missing, open **Choose stats**\nand select **Temp**. Under **Temperature**, choose **°C** for Celsius or **°F**\nfor Fahrenheit. A Mac shows a heat level instead of degrees. If GAIA can't\nfind a supported sensor, selecting **Temp** won't add a reading.\n\nIf **Show a stat when it becomes active** is on, **Temp** appears as soon\nas the PC reports slowing down to cool off. It also appears after two CPU\nreadings in a row at 20% usage or higher if the processor reports its own\ntemperature or a board sensor reports degrees without a slowdown signal.\nIf you hid **Temp**, turn it back on in **Choose stats**.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › Power and temperature, by operating system",
        "**Power** and **Temp** appear only where the PC reports a real reading; nothing\nis estimated. **Temp** turns red and says **slowing** when the PC is slowing\ndown to cool off, which often explains a slow answer.\n\n| | Windows | Linux | macOS |\n|---|---|---|---|\n| **Power** | The processor's own meter (chip power, below power at the wall) | The AMD graphics driver's sensor, or a laptop's battery draw while unplugged | A MacBook's whole-system power; none on a desktop Mac |\n| **Temp** | The system's thermal zone, a board sensor that reads below the processor's core temperature | The processor's own sensor, or a board sensor if that's all the system provides | A heat level (Normal, Fair, Serious, Critical) rather than degrees |\n| **GPU** | Any GPU | AMD GPUs, and NVIDIA GPUs running NVIDIA's own driver | Apple GPUs |\n\nNone of these need admin rights. A tile GAIA can't read without them doesn't\nappear: on Linux that includes Intel GPUs, whose load only programs with admin\nrights can read, and NVIDIA GPUs on the open-source nouveau driver. A GPU that\nhas gone to sleep to save power shows as idle and isn't woken to be read.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › When the strip appears",
        "The strip is off on a new install and opens once, the first time a model on this PC answers. Turn it on or off with the pulse button in the chat's header. The stats sit on one row when there is room and wrap when there isn't; a narrow window drops the small graphs but never a reading.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › When the strip appears › When the strip appears, in full",
        "The strip is off on a new install. The first time a model on this PC answers,\nit opens once, holding only what that answer used. Close it and it doesn't open\nby itself again. The pulse button in the chat's header, or **Settings ›\nGeneral › Show resource usage in chats**, turns on the full strip. GAIA\nremembers the choice. While the strip is off or the window is hidden, GAIA\ndoesn't measure (it stops about 15 seconds after the strip closes).\n\nOnce the strip is on, a stat appears the first time it has activity, such as a\nGPU that gets busy or a first answer from a cloud model, and then stays.\n\nPoint at a tile and press its **✕** to hide it until GAIA restarts. **Undo** brings it\nback and **Keep it hidden** turns it off for good. The sliders button at the\nstrip's end, or **Settings › General › Choose stats**, lists every stat, turns\neach on or off, sets the temperature unit, and turns off **Show a stat when it\nbecomes active**.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Watch your PC's resources › When the strip appears › When usage can't be read",
        "When usage can't be read, the strip says so and dims the last readings until it\ncan read them again. If only the GPU, network, power or temperature can't be\nread, as in a virtual machine or over Remote Desktop, CPU and memory keep\nshowing and that tile says **Unavailable**, with the reason when you point at\nit.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › See your usage over time",
        "**More tools → Usage** in the sidebar shows how many answers and tokens you've had over the last 7, 30 or 90 days, and what any paid cloud work cost. It stays on this PC.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › See your usage over time › What the Usage panel shows",
        "**More tools → Usage** in the sidebar shows what the models on this PC and in the cloud\nhave answered over the last 7, 30 or 90 days. It stays on this PC.\n\n- **Answers**, **Tokens** and the tokens **Run on this PC** at the top.\n- **Cloud spend**, once the period has paid cloud work, priced the same way as\n  the monthly total. Until then the page shows no\n  dollar figures, unless you choose to price local work.\n- **Tokens per day**, split between this PC and the cloud.\n- **Where answer time went**: the average answer's seconds spent loading the\n  model, in the model, running tools, and in GAIA itself. Time spent waiting\n  for your approval isn't counted.\n- **Writing speed by day** for each model on this PC. Each day's figure is the\n  median over answers with prompts of a similar size, since writing slows as a\n  chat grows, and answers too short to time are left out. A day more than 15% slower than the two weeks before it is\n  marked **Slower**, which can point to a busy or hot PC.\n- A table of each model: where it runs, its answers, tokens, speed, wait for\n  the first word, and, when the page shows prices, its cost or saving.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › See your usage over time › How Saved by running local is worked out",
        "Work on this PC costs nothing per answer, so Usage puts no price on it. To see\nwhat it would have cost in the cloud, pick a cloud model under\n**Price local work as** at the top. GAIA keeps your choice until you go back to\n**Don't price local work**.\n\n**Saved by running local** then prices what this PC answered at that model's\nlist price.\nIt's billed the way a cloud provider bills: new prompt text at the input\nprice, context re-sent from earlier turns at the cached price, and the answer\nat the output price. The panel of the same name shows each line of the sum.\nIt's an estimate. It doesn't count electricity or the cost of the PC. When the\nmodel server doesn't say how much of a prompt was reused, that prompt is\npriced as reused, and the saving reads as a floor, such as \"≥ $0.42\".\n\nA cloud turn that failed or was stopped before any reply isn't counted, as in\nthe monthly total. A model GAIA can't place, such as a cloud model missing from\nthe provider's catalog, counts as cloud with no known price.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › See your usage over time › What Usage counts, and clearing it",
        "Private chats aren't counted, and making a chat private removes it from Usage. Deleting a chat keeps its answers in Usage, as it\ndoes in the monthly cloud total. Retrying or editing an answer replaces it.\n**Clear usage history** at the bottom forgets everything in Usage and keeps\nyour chats. On the first start after an update, Usage fills in from the\nanswers already in your chats.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions",
        "New chats start in **Auto**: routine work runs, and GAIA asks before anything that could do lasting harm. Answer with **Allow once**, **Always allow** or **Deny**. To change how much it asks, pick a mode from the shield under the message box: **Ask before acting** (asks before it changes files, runs commands or uses tools that act for you), **Auto**, **Workspace** or **Full access**.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › The three answers",
        "The question appears above the message box with three answers:\n\n- **Allow once**\n- **Always allow** the same kind of action in this chat. For a host-resolved\n  file write or edit, this covers changes to files in that folder: writing,\n  editing, and a plain rename that keeps the file in the folder. Unresolved or\n  safety-sensitive paths stay exact and continue to prompt (e.g. *writing\n  notes.md*), and so do a subfolder, a file whose real location is outside the\n  folder, and a move out of it. For a folder this chat can't use yet, it covers\n  new files there and the files you gave this answer on; opening or changing any\n  other file already there still asks. For a connector (MCP) tool it covers that\n  one tool in this chat, and **Keep for every chat** is not offered: the same\n  tool can do something different on its next call\n- **Deny**\n\nFor files outside the chat's folders, the buttons say what they do instead (see\n**Several files in one question** below). A connector's question names the\nserver (*Let GAIA use tide?*) and the line under it is the tool with the\narguments the server receives (*tide height · harbour: Whitby*); **Details**\nlists exactly those arguments.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › The three answers",
        "Tick **Keep for every chat, even after GAIA restarts** above the buttons, and\n**Always allow** reads \"…in every chat\": that answer then covers the same\naction in every chat, today's and future ones, until you remove it. GAIA\nremembers the tick for the next question, so you set it once. It covers exactly\nwhat the button names (`gh issue list`, changes to files in one folder), never\na whole tool (except a connector's tool, which is this chat's only), and is\nnever offered where **Always allow** isn't. GAIA still\nasks when it warns about a call, or when it asks again about one you declined.\nAnswers for every chat are made on the PC running GAIA, not over mobile access.\nFor a folder outside the chat's own, the answer covers this chat right away. A later\nchat still asks before it uses that folder.\n\nWhen the same question comes back after you allowed it once, the prompt says\nso and highlights **Always allow**. It never answers for you, and a different\ntool or a riskier call gets no hint.\n\nSome questions have no **Always allow**, on purpose, because a standing yes\nwould defeat the reason for asking. Each of these asks every time:\n\n- letting the chat use a folder it can't reach yet (a yes covers this chat\n  only). For a file, you can also allow reading the files beside it in this chat;\n- a call GAIA warns about (one that could delete, overwrite or reach outside\n  what you asked);\n- a shell line GAIA can't split into the programs it runs, or one that chains\n  a delete (`rm`, `git reset`) with other commands;\n- sharing context with a coding app in developer mode.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › The three answers",
        "A line of several commands (`mkdir out && cp a out`) does get **Always allow**,\nfor the programs it names (*Always allow running mkdir, cp commands*).\n\nFor a script or inline code, the button names the language (*Always allow running\nPython code in this chat*), so the next script runs without a question even though\nit is a different one. That lets GAIA read and change any file you can, not only\nthis chat's folders, start other programs and use the internet, and the card says\nso. It lasts for this chat only: **Keep for\nevery chat** isn't offered. It covers only that language: a line that also deletes\nsomething, prints a password or key, or runs a program GAIA can't name still asks,\nand a module such as `python -m pip install` has its own answer.\n\nTrusting a project folder asks once per folder: GAIA saves the answer, and\n`gaia trust list` and `gaia trust forget` show and undo it.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Several files in one question",
        "When GAIA saves files in a folder this chat can't use yet, one question covers\nthem. If it writes them in one step, the card lists every file: open a name to\nread what will be saved, and **Show all 8 files** to see the whole list.\n\n| Button | What it covers |\n|---|---|\n| **Save 8 files** | Exactly the files listed, once |\n| **Allow new files in reports for this chat** | Every new file directly in that folder, and changing or reading the ones GAIA made there |\n| **More choices → Always allow changing files in reports in this chat** | The wider **Always allow** answer above, with **Keep for every chat** |\n| **Deny** | None of them is saved |\n\nGAIA can read back the files it just wrote, and list their folder while it holds\nnothing else, without asking again. Once a file is changed by someone else, or the\nfolder holds anything GAIA didn't put there, it asks.\n\nWhile a chat asks before acting, GAIA checks its own files that way and says what it\ndidn't check, such as how a picture looks. It asks to run a program when the job needs\none, for example to test code it wrote, or when you ask for the check. With\n**Full access** it checks as much as it can.\n\nIf GAIA writes them one at a time, choose **Allow new files in reports for this\nchat** on the first card and the rest are saved without asking. GAIA still asks about:\n\n- a file that was already there (**Replace budget.md?**), one card for each;\n- any other folder, subfolders included, judged by where a link really leads;\n- private files, programs and scripts, and files that run on their own;\n- shell commands.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Several files in one question",
        "Reading works the same way: several files GAIA wants to open in one step are\none card that lists them, and **Allow reading files in reports for this chat**\ncovers the others directly in that folder, never private ones. It doesn't allow\nchanging them. For a drive root, your home folder, Documents, Desktop or\nDownloads themselves, and system folders, the card offers only this once and\n**Deny**: pick a folder inside them.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Ask before acting, Full access and Settings → Safety and privacy → Permissions",
        "You can approve a file deletion in **Ask before acting**. Check the command\nand the file it names on the card. Choose **Allow once** to run it or **Deny**\nto leave the file in place. You can stay in **Ask before acting**.\n\nIf you choose **Full access** from the shield and confirm, GAIA can change or\ndelete files and run commands without asking each time. Sending an email,\nchanging your calendar and installing a skill still need your approval.\nOpen a step to see when it ran without asking.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Auto mode",
        "In **Auto**, the mode new chats start in, GAIA decides which actions need you. Routine work toward what you asked runs without a question; anything that could do lasting harm, reach outside the chat's folders or go beyond what you asked still asks, and says why.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Auto mode › How Auto decides, and what it always asks about",
        "Pick **Auto** from the shield to let GAIA decide which actions need you. Routine\nwork toward what you asked runs without a question: reading, searching,\nbuilding, running tests, and editing files in the chat's folders. GAIA still\nasks before anything that could do lasting harm, reach outside the chat's\nfolders, or go beyond what you asked: deleting or overwriting data, changing\nsystem settings, reading passwords or keys, sending or posting anything,\ninstalling software system-wide, or running a script from the internet. The\nquestion then says why it stopped.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Auto mode › How Auto decides, and what it always asks about",
        "- **How it decides.** The chat's own model reads your messages in this chat and\n  the action, never the tool output or the agent's replies, so text planted in\n  a file or a web page can't talk it into a yes. When you asked for that exact\n  action, it usually runs, though a delete may still get a question.\n- **Decks and workbooks.** A starter skill's new file in the chat's folder is\n  saved like any other file. Changing a deck or workbook GAIA didn't make in\n  this chat, or that changed since, still asks.\n- **Smaller models ask more.** Qwen3.5-2B may ask about routine commands.\n  When the model gives no clear reason, you see **Auto mode flagged this action.**\n- **Always asked in Auto:** widening the chat's folders, trusting a project\n  folder's instructions, installing or signing in to a tool's CLI, saving a\n  skill, sharing with a coding app, erasing memory, anything GAIA's own checks\n  would otherwise refuse, and an action too long for the check to read whole.\n- **When it can't check.** If the model isn't loaded or stops, the check fails or the\n  answer can't be read, GAIA asks and says why. A failed check is never a yes.\n  After a minute with no answer, GAIA asks you.\n  The reason is shown in the app's language, and the model writes its own in\n  the language you wrote in.\n  A local chat is never checked by a cloud model.\n- **What it ran.** The activity shows one **Auto** chip listing the actions that\n  ran without a question.\n\nAuto uses the model for each action it checks, so a turn with many commands\ntakes a little longer than in Full access.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Workspace",
        "Pick **Workspace** to stop the questions inside the chat's folders only. Edits and commands there run without asking, the commands in a sandbox; everything outside asks as before. Add a folder to the chat first.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Workspace › What Workspace allows, blocks and needs",
        "Pick **Workspace** from the shield, or in the session panel, to stop the\nquestions inside the chat's folders only. Add at least one folder to the chat\nfirst; Workspace covers the folders listed in the session panel and follows\nyou as you add or remove them.\n\nOn Linux, automatic commands require the GAIA workspace guard and bubblewrap.\nWhen the guard is unavailable, commands follow the usual approval rules.\nEach sandboxed command starts a new shell.\n\nWorkspace and Auto stop different questions. Auto asks the chat's model about\neach action, wherever it reaches, and stops before risky ones. Workspace asks\nno model: inside the chat's folders the sandbox, not a check, keeps commands\nfrom writing anywhere else, and everything outside them asks as in Ask.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Workspace › What Workspace allows, blocks and needs",
        "- **File edits** in those folders, and a starter skill's new files such as a\n  deck, run without asking, as under Accept edits in the terminal UI. A file that runs code on its own (`.env`, anything under\n  `.git` or `.github`, a file in a folder on your `PATH`) still asks, and so\n  does a file a loaded skill would then run.\n- **Shell commands** that start in those folders run without asking, inside a\n  sandbox the operating system enforces, with no network: they can write only\n  the chat's folders, the agent's scratch folder and a private `/tmp`, and in\n  those folders nothing that runs code on its own: hidden files and folders\n  (`.envrc`, `.vscode`, `.husky`, `.github`), what git runs (`.git/hooks`,\n  `.git/config`, a submodule's hooks), a project's `mcp_servers.json` and\n  folders on your `PATH`. What a command creates at such a path is moved\n  out of the folder once it ends, into `~/.gaia/workspace-set-aside`, and the\n  agent is told to ask you instead. Caches tools rebuild (`.pytest_cache`,\n  `.next`, a folder marked `CACHEDIR.TAG`) and `node_modules` stay writable.\n  Commands can read your files except GAIA's own data (`~/.gaia`), credential\n  files and folders (`~/.ssh`, `~/.aws`, `~/.npmrc`, browser profiles…), the\n  folders you removed from the chat, and the sockets that would start a\n  program outside the sandbox. A command that writes past the chat's folders\n  fails there, and the agent is told where it may write.\n- **Everything else asks**, as in Ask: a command that names a path outside the",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Workspace › What Workspace allows, blocks and needs",
        "  chat's folders, installs into the system, pushes to a remote or reaches your\n  local network, one that starts outside the folders, one that needs the\n  internet (`pip install`, `npm install`, `git fetch`, `curl`), the Python\n  tools, and every other gated tool. A question nobody answers times out as in Ask, and\n  the agent carries on with what it may do. A question you declined, or one\n  that timed out, isn't put to you again in that request.\n\nThe sandbox needs bubblewrap on\nLinux (`sudo apt install bubblewrap`). Without it, and on Windows and macOS\nfor now, commands ask as in Ask, and the shield says why. What Workspace\ndoesn't protect: a command can read files outside the chat's folders (it has\nno network to send them anywhere), and it can change any other file in the\nfolders, a build script, `node_modules` or a commit included, so look over what\nyou later run or push from them yourself. Workspace is set per chat; new chats start in Ask, Auto\nor Full access. The activity shows one **Workspace** chip listing the actions\nthat ran without a question.\n\nThe native agent supports Workspace edits.\nOn Linux, shell commands also need the workspace guard and its sandbox\ndependencies. If the shield reports an older agent contract, update GAIA\nand restart the chat.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Settings and saved choices",
        "**Settings → Safety and privacy → Permissions** lists every chat in Workspace or Full access (and in Auto, when new chats start in Ask), the answers kept for every chat, and **New chats start in**: Ask, Auto or Full access.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Settings and saved choices › Settings → Safety and privacy → Permissions in full",
        "**Settings → Safety and privacy → Permissions** lists every chat in Workspace or Full access, in Auto when new chats start in Ask,\nor with \"always allow\" answers, and lets you turn them off or revoke them; those end\nwhen GAIA restarts. Its **Allowed in every chat** list holds the answers kept\nfor every chat, with **Remove** and **Remove all**. A removal applies to the\nnext question, in a reply already running too. They are saved in\n`~/.gaia/always_allow.json`.\n\nThe same pane has **New chats start in**: Ask, Auto (the default) or Full\naccess. Workspace isn't offered there, since it covers one chat's folders.\nFull access asks you to confirm a plain warning first; the others take\none click. Full access sets the same `full_access` option as the TUI's\n`/full-access always`, and Ask sets `ask_mode`. The terminal UI has no Auto\nyet: it starts in accept edits, or in Ask when\n`ask_mode` is set. The next new chat follows the choice right away, unless\nyou already picked a mode on the message box's shield for that chat. Chats\nalready open keep their mode. It can only be changed on the PC running GAIA,\nnot from a phone over mobile access.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Settings and saved choices › How the GAIA agent applies permissions",
        "The GAIA agent runs in a separate process and follows the chat's mode\nfrom agent contract 2.14. If the mode can't be passed on when a turn\nstarts, that turn stops with an error, so it never runs with full access you\nturned off.\n\nFrom agent contract 2.26 it offers **Always allow** as well. Its grants are\nlisted and revoked with the chat's own, and one the chat doesn't list (say,\nfrom before the Agent UI restarted) is revoked before the next reply runs.\nThe Agent UI keeps answers saved for every chat and applies them to the\nagent as well.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Answering from the keyboard",
        "Press `Escape` to deny, or `Tab` to **Allow once** or **Always allow** and press `Enter` or `Space` to approve.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Permissions › Answering from the keyboard › Keyboard details",
        'When GAIA asks permission, the prompt takes focus and `Enter` does nothing, so a message you were typing can\'t approve it. `Escape` denies (it takes priority over stopping the reply); `Tab` to **Allow once** or **Always allow** and press `Enter` or `Space` to approve. On a card that lists files, `Tab` also reaches each file name, **Show all** and **More choices**, and `Enter` or `Space` opens them. The prompt counts down the time the agent will wait in its top corner (for example "9:40 left"), and GAIA denies when it runs out.',
    ),
    (
        "agent_ui",
        "Models, control and privacy › Notifications",
        "**Settings → Notifications** picks, for each event (needs your approval, has a question, finished, a reminder or other automation), a **Banner**, a **Badge** only, or **Off**.\n\nBanners only appear for a chat you aren't looking at, so use **Send a test banner** to see that they work. If nothing appears, allow GAIA in your system's notification settings; on a Mac, that's **System Settings → Notifications → GAIA**. In a browser, the button shows once you've allowed banners for the site.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Notifications › Sounds, sleep and scheduled tasks",
        "Each event can also play a sound. Alerts fire even with the notification panel\nclosed and never for the chat you're looking at.\n\nIn the desktop app you can flash the taskbar when GAIA isn't focused. Under\n**Keep awake**, choose whether to keep the PC awake while a chat is working.\nOn battery, the PC can sleep below the level you choose (20% by default).\n\nWhen several automations came due while the app was closed, you get one banner for all of them. Turning\nthem off only stops the alert: the message is still in its chat or in **Notifications**.\n\nScheduled tasks raise notifications too; see Scheduled tasks.",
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
        "Turn on **Settings → Safety and privacy → Privacy → Local only** and no chat can leave this PC. Your chats, documents and memory are stored on this PC.",
    ),
    (
        "agent_ui",
        "Models, control and privacy › Privacy › Privacy settings in detail",
        "- **Local only.** **Settings → Safety and privacy → Privacy → Local only** refuses every cloud provider, so no chat can leave this PC. See Cloud providers and keys.\n- **Where your data is kept.** **Settings → Safety and privacy → Privacy** shows the folder, with **Open folder**. Chats, documents, memory and settings live under `~/.gaia` on this PC; see Where things live.\n- **Private chats** aren't saved to memory; see Private chat.\n- **Deleting chats.** **Settings → Safety and privacy → Privacy → Delete all chats** removes every chat; see Delete a chat for what goes with them.\n- **Deleting old chats.** **Settings → Safety and privacy → Privacy → Delete chats older than** deletes chats with no activity in that many days (1–3650), now and every six hours after. It is off by default, so chats are kept until you delete them. Pinned chats and a chat with a turn running are kept; memory and undo copies go with each chat, as with **Delete**, and the TUI's sessions, the messaging adapters' transcripts and the sessions `gaiacpp` saves follow the same setting. Deleted text is overwritten on disk. The CLI equivalent is `gaia config set chat_retention_days 30` (`0` keeps everything).\n- **Undo history.** **Settings → Safety and privacy → Privacy → Undo history** sets how long the copies behind Undo are kept.\n- **Logs you share.** Secrets are removed from saved logs, but a log can quote your chats; see Logs.",
    ),
    (
        "agent_ui",
        "Connect and extend",
        "Connectors give GAIA access to your accounts, and skills teach it new jobs. Scheduled tasks run a prompt on a timer and answer inside the app; automations run on their own and message you in the app, and on Discord once it is connected.",
    ),
    (
        "agent_ui",
        "Connect and extend › Skills",
        "A skill is a set of instructions GAIA picks up when a request needs it. Open **More tools → Skills** in the sidebar (**Settings → Abilities → Skills**) to see them, or type `/name` in a chat to run one. **Try it** tries a skill, **Add skills** adds them from a link, and **Remove** deletes one you added.\n\nSome skills include Python tools. Opening a skill shows its instructions.\nGAIA asks before a call that changes or sends something, and shows what it will\ndo, such as the whole email. For a skill you installed yourself it asks before\nevery Python call. Only approve code you trust. It runs with your account's access to files and\nthe network. See Python skill tools\nfor details about installation and trust.",
    ),
    (
        "agent_ui",
        "Connect and extend › Skills › Where skills come from, plugins and changes to open chats",
        "You don't turn a skill on. GAIA loads one when it fits, and the chat shows a highlighted line when it does. Skills cover summarizing, coding, working with files and more.\n\n**Settings → Abilities → Skills** lists what GAIA can load, grouped by where each came from: built into GAIA, your `~/.gaia/skills` folder, the `.claude/skills` folder of the project GAIA is working in (chat uses those only once you trust the folder), or your other Claude Code skill folders and enabled Claude Code plugins. Type `/` anywhere in a message to run any of them; a plugin's skill is `/<plugin>:<skill>`, as in Claude Code. **Remove** deletes a skill you added to `~/.gaia/skills`. A skill added or removed reaches chats already open with their next message.\n\nGAIA checks which tools a skill needs before loading it. If image generation is unavailable, for example, GAIA explains why it cannot load the image-gen skill. See What each model can do.\n\nSee Starter Skills and Add skills from a link.",
    ),
    (
        "agent_ui",
        "Connect and extend › Connectors",
        "A connector gives GAIA access to an account or service, such as Google, Microsoft, GitHub or web search. Open **More tools → Connectors** in the sidebar (**Settings → Connectors**) to set one up. GAIA still asks before it acts for you.\n\nFor mail and calendar, the chat card offers **Connect Google** and **Connect Microsoft Personal**. You can manage **Microsoft Work or School** in **Settings → Connectors**, but chat can’t use that account’s mail or calendar. A work or school account alone won’t show **Triage my inbox** in a new chat.\n\nWhat you've connected is under **Connected**. Other accounts are under **Accounts**; GitHub, Slack, Notion and the rest are under **Tools and services**. To stop using one, open its card and choose **Disconnect**. GAIA asks first, because any saved sign-in or key is deleted and can't be brought back. To pause a tool or service and keep its key, choose **Disable** in the **⋯** menu on its closed card. To pause an account, open its card and switch GAIA off there.\n\nMail and calendar work best with the large local model or a cloud model. The smaller models GAIA picks for most PCs (Gemma 4 E4B and Qwen3.5) can use them too, but make more mistakes, so check what they tell you.\n\nFor Google, the sign-in guide covers both personal Gmail (**External**, with a test user) and Google Workspace accounts in your organization only (**Internal**). See Connectors for each service's setup.",
    ),
    (
        "agent_ui",
        "Connect and extend › Connectors › MCP servers",
        "Use **Check** on a connector to see whether its server starts. If the saved settings differ from the catalog, GAIA skips the check. Open **Details** to see which setting differs. Back up any custom settings, then follow the steps on the tile to restore the catalog settings.\n\nThe agent supports the **Model Context Protocol** in both directions: connect external tools to expand what it can do, or expose the Agent UI so other AI tools can drive it.",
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
        "Connect and extend › Connectors › MCP servers",
        "Each chat runs its own copy of a server that runs on your PC. Once a chat has gone 15 minutes without a message, GAIA closes its copies to free memory, and starts one again the next time the chat needs it. Anything a server held only in memory, such as an open browser page, is gone by then; what it saved to disk stays.",
    ),
    (
        "agent_ui",
        "Connect and extend › Connectors › MCP servers › Slow responses from MCP servers",
        "When a chat starts, GAIA waits up to three seconds for your connectors as a group. A slow connector can finish starting in the background. Its tools become available on the next message after it connects.\n\nIf a connector fails, the chat names it. Open **Settings → Connectors** and use **Check** on that connector. If a single tool has a problem, GAIA skips that tool and keeps the others available. See Troubleshooting.",
    ),
    (
        "agent_ui",
        "Connect and extend › Memory",
        "GAIA remembers facts, preferences and decisions across chats. It is on by default (beta). Open **Memory** in the sidebar to search, edit or forget what it remembers, and turn it off in **Settings → Memory**. When stored memories can't be read, the **Advanced** tab says so and offers **Retry**, so a failed read never looks like an empty memory. A memory deleted under **Advanced** can be put back with **Undo** for a few seconds. **Delete all** counts all saved memories, including those hidden by filters, and asks before clearing them, conversation history in memory and tool logs. If the count changes, GAIA deletes nothing and asks again with the new total. Learned skills stay. This cannot be undone. See the Agent Memory guide.",
    ),
    (
        "agent_ui",
        "Connect and extend › Memory › Forget a memory saved in different words",
        "Under **About you**, click **Forget**. GAIA removes the entry and its copies. If it finds a possible rewording, it shows the full text. Choose **Forget this too** beside each one you want removed. Anything you leave stays available to future chats.\n\n**Undo** restores the original entry, its copies and the rewordings you chose. Sensitive memories have no Undo or suggestions.",
    ),
    (
        "agent_ui",
        "Connect and extend › Memory › The embedding model and its device",
        "**Settings → Memory** shows the embedding model and the device it runs on. GAIA uses this model for document search and for searching by meaning on the Memory page. In a chat, GAIA recalls memories by keyword without loading an embedding model. The device setting applies across chats. Under **Embedding model**, unavailable devices are dimmed. If your PC has an NPU, GAIA marks it **not supported yet** because search results on it are unreliable. A device change waits for the current reply to finish. If it changes the model, GAIA rebuilds the Memory page's search vectors.",
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks",
        'Run a prompt on a recurring schedule, such as "every morning at 9, summarize my inbox". Click **More tools → Scheduled** in the sidebar, describe when it runs in plain words, and check the preview before you create it. **Edit** on a schedule\'s card changes when it runs or what it does, and **Past runs** on the card lists earlier answers.\n\nReminders, summaries and alerts that GAIA sets up when you ask in chat show in the same list, marked with a small robot icon and their kind. Pause or delete them there; to change one, ask GAIA in chat.',
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks › Schedule phrases that work, and ones GAIA rejects",
        "| Input | Meaning |\n|-------|---------|\n| `every 30m` | Every 30 minutes |\n| `every 6 hours` | Every 6 hours |\n| `daily at 9pm` | Once a day at 21:00 |\n| `every morning at 8` | Once a day at 08:00 (`evening`, `afternoon` and `night` work the same way) |\n| `every weekday morning at 7:30` | Monday to Friday at 07:30 |\n| `every other day` | Every 2 days |\n| `every monday at 8am` | Weekly on Mondays at 08:00 |\n| `weekdays at 10am` | Monday to Friday at 10:00 |\n| `every hour from 8am to 6pm` | Hourly inside a time window |\n\nGAIA reads every word or rejects the schedule and says what to change; it never drops part of what you typed. It rejects:\n\n- Invalid times such as `25:00` or `9:75`, and a bare `at 9` (say `9am`, `9pm`, `9:00`, or `every morning at 9`).\n- A part of the day that disagrees with the time (`every morning at 8pm`), or one with no time (`every morning`).\n- One-time tasks (`tomorrow at noon`, `next friday`, `on feb 30`). Schedules here repeat, so use a form like `every friday at 9am`. To run a prompt once, use `gaia schedule add --at` in a terminal.\n- Runs more often than once a minute. Each run is a full agent turn.\n- A weekly time with no day, such as `weekly at 9am` or `every 7d at 9am`. Name the day: `every monday at 9am`.\n- Combinations that can't be honored yet: `every other tuesday`, `every 2 days at 9am`, monthly schedules, and windows that don't start and end on the hour.",
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks › Managing schedules: pause, edit, run now and past runs",
        "Each schedule has its own chat. Open it from the session list to see each prompt and reply, or choose **Past runs** on the schedule card. Run counts and the countdown to the next run update live.\n\nChoose **Edit** to change **When to run** or **What GAIA does**. The schedule keeps its name, chat and past runs. You can see the name in the heading. To use a different name, choose **New schedule** and enter a **Name** without `/`. Pause or delete the old schedule if you no longer want it to run. You can resume a paused schedule.\n\n**Run now** tries the schedule immediately and sends the reply to its chat. The next scheduled time stays the same. While a run is in progress, **Run now** is unavailable and GAIA skips any timed run that comes due.",
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks › How scheduled runs behave: approvals, errors, queue and timeout",
        "- Scheduled runs use the GAIA agent and the model you picked; with a local model nothing leaves your machine.\n- Nobody is there to approve a tool call during a scheduled run, so a run that reaches a step needing approval (a shell command, a file write) stops there and fails, naming the step and any file it did not save. Do that work in a chat, where you can approve it. One kind of file is saved without anyone there: a new one a built-in skill makes in the chat's folder, such as a slide deck. Replacing a file GAIA didn't make in that chat still stops the run.\n- A run that fails shows its error on the schedule card and raises a notification in the notification center's **Errors** tab. A run that finishes cleanly raises an unread notification with the start of its answer; runs that finished before the app opened don't.\n- Runs are **suspended while mobile access (tunnel) is active**, matching the autonomous agent loop's security posture. Set `GAIA_AUTONOMOUS_ALLOW_TUNNEL=1` to override.\n- One run executes at a time; overlapping schedules queue.\n- Per-run timeout defaults to 300 s; override with `GAIA_SCHEDULE_TIMEOUT`.",
    ),
    (
        "agent_ui",
        "Connect and extend › Scheduled tasks › Restarts, missed runs, time zones and the REST API",
        "- A schedule keeps its next run time across a restart of GAIA. The most recent run that came due while the PC was off or asleep, or GAIA was closed, still runs if GAIA is back within an hour of it; every other one shows in the run history as \"Missed … while the PC was off or asleep, or GAIA was closed\" and is not run late. Each run is taken by one GAIA server, so two servers sharing a chat database never run it twice, and a pause or an edit in one applies in both. The first start after updating to this version counts nothing before itself: older versions restarted a task's timer on every restart, so their gaps are not blamed on the PC.\n- Times are your local time, taken from the browser's time zone, and stay put across daylight-saving changes. A time skipped when clocks jump forward runs just after the jump; a time repeated when they fall back runs once. Schedules made before this was fixed were read in UTC; they move to this PC's time zone on the next start.\n\nThe REST API lives at `/api/schedules` (create/list/get), `/api/schedules/{name}` (pause/resume/cancel via `PUT`, edit the schedule and prompt via `PATCH`, delete via `DELETE`), `/api/schedules/{name}/run` (Run now, via `POST`), `/api/schedules/{name}/results` (run history), and `/api/schedules/parse` (natural-language preview).",
    ),
    (
        "agent_ui",
        "Connect and extend › Automations",
        'Automations are reminders, summaries, alerts and triggers that GAIA runs on its own. Ask GAIA in chat to add one or change it ("remind me at 5pm to call Sam"), and manage them in **Settings → Abilities → Automations**. See Automations.\n\nEach one arrives as a card in the chat where you asked for it, with the time it was due, or in **Notifications** if that chat is gone. One that came due while the app was closed shows when you open it, marked **Late**. Once Discord is connected you get it there too.',
    ),
    (
        "agent_ui",
        "Connect and extend › Discord",
        "Message GAIA from Discord on your phone, and it answers from this PC. Set it up in **Settings → Connectors → Messaging**; see Discord for the steps.",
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
        "- Your phone reaches this PC through ngrok, a third-party service. Anyone with the link can use GAIA until you turn mobile access off.\n- On the phone, **Add to Home Screen** (Safari's Share menu, or Chrome's menu) installs GAIA as an app that opens full screen.\n- To switch models, tap the chip under the message box. **Customize…** is at the bottom of the menu.\n- Access doesn't carry over: each time you turn mobile access on, scan the new QR code.\n- API keys, logs and the full-access default can't be read or changed from the phone.\n- Scheduled tasks are suspended while mobile access is on.\n\nMobile access uses ngrok, which you install once; see Mobile access says ngrok is required.",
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
        "On a Linux desktop that shows no tray icons, such as stock GNOME, closing the\nwindow minimizes GAIA instead. Click GAIA in the\ndock to bring it back, or in the Activities overview where no dock is on screen\n(Fedora). To quit, press `Ctrl+Q` or choose **Quit GAIA** in Settings. The\ndock's own Quit works once GAIA is minimized; while its window is showing, it\nonly minimizes it. **Start in\nthe tray** stays off there, because there's no tray to open the window from.\nNo extension is needed. GAIA doesn't appear under GNOME's **Background Apps**:\nthat list shows Flatpak apps only.",
    ),
    (
        "agent_ui",
        "The desktop app › Close, quit and restart",
        "Chats, documents and schedules are saved on disk as you go. So is a message you haven't sent, a second or two after you type it, unless the chat is private. Closing the window only hides it, so replies and indexing keep going; quitting GAIA or shutting down the PC stops them, and you send the message again to retry. To quit, press `Ctrl+Q` or choose **Quit GAIA** at the foot of Settings (on macOS, `⌘Q` or the GAIA menu); GAIA asks first if a reply would be lost. In the terminal, `Ctrl+Q` goes to the program you are running; in a browser pane page it does nothing, so click the GAIA window first.",
    ),
    (
        "agent_ui",
        "The desktop app › Close, quit and restart › What happens to work in progress, by case",
        '| What happened | A reply being written | A document being indexed |\n|---------------|-----------------------|--------------------------|\n| You switch chats, open Memory or Scheduled, or close the browser tab | Keeps going; reopen the chat to watch it finish | Keeps going |\n| You close the desktop window | Keeps going: the window hides to the tray (or, on a desktop with no tray, minimizes to the dock) and GAIA keeps running. With that turned off, closing quits (next row) | Keeps going |\n| The desktop window stops working (its page crashed, or the PC ran out of memory) | Keeps going: GAIA says its window stopped working and offers **Reload window**, which brings the window back on the running GAIA, or **Quit GAIA** | Keeps going |\n| You quit GAIA, it crashes, or the PC shuts down | Stops. On the next start the reply shows what it had written so far, the steps it had taken (each command with what it printed), which tools it had started, then "This answer was interrupted when GAIA closed." A scheduled run cut short shows the same in its chat. | Stops. On the next start it shows as **Failed** with **Retry**, and "Indexing was interrupted when GAIA closed" under the document |\n\nGAIA never re-runs an interrupted reply by itself: it may already have run tools, and running them twice is not safe. Send the message again to retry, or press **Try again** under the reply. While GAIA is still starting, Try again leaves the question and the reply as they are and says to try again in a moment.',
    ),
    (
        "agent_ui",
        "The desktop app › Close, quit and restart › What happens to work in progress, by case",
        "A command the reply ran may have started work that keeps going without GAIA, such as a job running in the background. Such a reply says so and offers **Continue** beside Try again. Continue keeps the reply and asks GAIA to pick up from what it already did: GAIA reads the commands it ran and the end of what each printed, so it can check on that job instead of starting a second one. Try again asks the question from the start, and the new answer replaces the reply once it is finished.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane",
        "The desktop app has a browser beside the chat, so you can read a page and talk to GAIA about it without switching windows. You can point at part of a page and ask about it, and GAIA can open, read and use pages in the pane too, for example to preview a page it just built. To show or hide it, click the globe button in the chat's title bar, press **Cmd+Shift+B** (macOS) or **Ctrl+Shift+B** (Windows and Linux), or type `/gaia-browser` (alias `/browser`) in the chat composer to open the pane and direct your message to it. The browser pane isn't in the web version of the Agent UI.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › The toolbar, tabs and sizing",
        "The shortcut works while you're typing in a page in the pane too.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › The toolbar, tabs and sizing",
        "- **Tabs.** **+** opens a new tab, which lists the pages this chat opened recently.\n  Links that open a new window open as a new tab in the pane instead. When GAIA's\n  own click opens one, it waits behind the page GAIA is using.\n- **Each chat has its own tabs.** Tabs you or GAIA open belong to the chat on\n  screen, and a link that opens a new window stays in its page's chat.\n  Switching chats shows that chat's tabs, where you left them; a new chat\n  starts with the pane closed and no tabs. Tabs you open on the new-chat\n  screen move to the chat your first message starts. Sign-ins are shared by\n  every chat.\n- **Switched chats before your first request went out?** If you were using\n  the browser, choose **Open chat** to return to the page. Review the message\n  and any follow-ups in the box, then press **Send**. If the chat couldn't\n  be created, open **An earlier message was not sent** in New chat and choose\n  **Restore draft**.\n- **Other chats' pages keep running** in the background, so going back to a\n  chat doesn't reload them. Past 12 open pages across all chats, the pages of\n  the chat you looked at longest ago close. Its tabs keep their address and\n  history and load again when you open that chat, with the scroll position\n  and form text the page last saved; anything newer, and the page's own\n  running state, such as an unsaved draft or a live connection, starts over.\n  The chat on screen and a chat whose page waits on a box never lose their\n  pages this way.\n- **Deleting a chat** closes its tabs and stops the dev servers only it was\n  using.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › The toolbar, tabs and sizing",
        "- **Address bar.** Type a full address or just a host. `example.com` opens\n  over https; `localhost:5173`, `127.0.0.1` and other addresses on this PC\n  open over http, so local dev servers work as typed.\n- **Back, Forward and Reload.** Reload turns into **Stop** while a page loads.\n- **A frozen page doesn't hold you up.** If a page stops answering, press\n  **Reload**, go **Back** or **Forward**, or open an address, the same one or\n  another. The frozen page is ended after about 10 seconds and the page you asked\n  for loads. GAIA does the same when it opens an address, and says so. Anything\n  typed into the frozen page is lost. A page that still answers is never reloaded\n  by GAIA opening its address again, so text typed in it stays.\n- **Developer tools** opens Chromium's DevTools docked at the bottom of the\n  page, inspecting that page rather than GAIA.\n- **Responsive** shows the page at a phone, tablet or laptop size, at a width\n  and height you type, turned sideways with **Rotate**, and in light or dark\n  mode. **Fill pane** and **System** put it back.\n- **Dev servers** lists the dev servers GAIA started, with\n  their status and port, the chat that started each one, **Open in pane** and\n  **Stop**.\n- **More (⋯)** has **Make this tab private**, **Open in system browser**,\n  which hands the page to your default browser, and **Clear browsing data**,\n  which deletes the pane's cookies, site data, cache and recent pages. It never\n  touches your system browser or GAIA's own data.\n- **Resize** by dragging the pane's left edge, or focus the edge and use the",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › The toolbar, tabs and sizing",
        "  arrow keys; double-click it for the default width. The width is remembered,\n  and so is whether each chat has its pane open. The pane and the session\n  panel share the right side, so opening one closes the other.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › What pages in the pane can and can't do",
        "Pages in the pane run sandboxed and apart from GAIA. They can't use your\ncamera, microphone, location or notifications, and the pane says so when a page\nasks. Downloads always ask where to save. Only http and https pages open:\n`file:` links and other schemes are refused with a note above the page, and so\nis GAIA's own local service. While a dialog or menu is open over the pane, the\npage shows as a still picture and comes back live when you close it.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Send page elements to the chat",
        "Point at part of a page and ask about it. Click **Select element** in the pane's toolbar (or press **Cmd+Shift+S** on macOS, **Ctrl+Shift+S** on Windows and Linux), then click an element in the page. A chip such as `button.primary \"Save\"` appears above the message box, and you ask your question.\n\nSelected elements stay with their chat while the window is open. Wait for\nthe chat to open before selecting more. Switching chats won't attach them\nto your next conversation.",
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
        "GAIA can open pages in the pane, read the one you're looking at, and click,\ntype and press keys in it, inside its frames too. Pages GAIA opens get their own tab;\nit never navigates away from a page you opened.\n\nWhile GAIA reads a page, a strip above it says **GAIA is reading this page**.\nWhile it clicks and types, the strip says **GAIA is using this tab** and you see\neach step happen. The strip goes when GAIA finishes its answer.\n\n- **You can take over at any time.** Press **Pause** on the strip, or just\n  click or type in the page while GAIA is using it. GAIA stops there, says\n  which steps it didn't do, and asks how to go on. Press **Resume** to hand the\n  tab back. Any click or keystroke of yours also holds GAIA off that tab for a\n  few seconds.\n- **GAIA only sees this chat's tabs.** It can't list, read or act in another\n  chat's tabs, even by their id.\n- **Private tabs are yours alone.** **Make this tab private** in the **⋯** menu\n  hides the tab from GAIA: it isn't listed when GAIA asks which tabs are open,\n  and GAIA can't read or act in it. A lock shows on the tab.\n- **Your Responsive choice wins.** GAIA can show a page at a phone or tablet\n  size or in dark mode to check how it looks, but if you picked a size, it\n  stays, and GAIA tells you so.\n- **GAIA never signs in or types a password.** It asks you to sign in\n  yourself in the pane, and the pane keeps that sign-in.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › GAIA uses the pane › What GAIA opens, and how you stay in control",
        "Only the chat open in the window uses the pane. A chat in the terminal, on your\nphone, or in another window keeps using GAIA's own headless browser, and each\nbrowser tool result says which browser answered.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › GAIA uses the pane › When GAIA asks first",
        "- **Buttons that can't be undone ask first.** Before GAIA clicks something like\n  **Delete**, **Place order** or **Create account**, you get an **Allow once**\n  prompt, even on a page on this PC. Pressing Enter or Space, or typing and\n  pressing Enter, asks the same way on a page that shows such a button.\n- **The prompt names what GAIA will press.** It reads like *Click the button\n  \"Open the gate\" on http://localhost:5173*. When several buttons share a name,\n  it adds the words beside the one GAIA picked, like *Click the button \"Add to\n  cart\" in \"Desk lamp $20\"*. The words in quotes come from the page, so check\n  the site after them. If GAIA can't tell\n  what it would press, or the page has changed since it looked, the prompt says so.\n- **GAIA doesn't send the same thing twice.** After a press that sent\n  something, such as an order, it won't press the same button again while the\n  site hasn't answered or the page looks the same. If it can't tell whether the\n  order went through, it asks you. Your next message lets it press again.\n- **The GAIA window has to be open for clicks.** It can sit behind your other\n  windows while GAIA works. If it is minimized or in the tray, a page may not\n  get GAIA's clicks or typing; GAIA then stops after the first one and asks you\n  to open the window.\n- **GAIA doesn't ask about an address the pane can't open,** such as the port\n  one of GAIA's own services uses. It is told why and what to use instead.\n- **Dev servers GAIA started need no approval.** A server GAIA started for",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › GAIA uses the pane › When GAIA asks first",
        "  this chat is read straight away, so previewing what it built just works.\n- **Any other site asks first, `localhost` included,** with **Allow once**,\n  **Always allow** (pages on that site, for this chat) or **Deny**. Other\n  programs on this PC listen on `localhost` too, so a local page is not\n  assumed to be yours. GAIA never reads a site you haven't approved: if a\n  page moves to another site while GAIA is reading it,\n  the move is stopped, and if it moves on its own later, you still see it but\n  GAIA is told only where it went.\n- **Frames from another site ask for that site.** GAIA can read, click and\n  type inside frames, including ones from another site, but a frame doesn't\n  inherit the page's approval. In Fast and light, a click or typing in a frame\n  from another site asks each time, dev servers included, with no\n  **Always allow**, unless you already chose it for that site. The Python agent\n  offers **Always allow** there and doesn't ask for the chat's dev servers.\n  Until a frame's site is approved, the frame is left out of what GAIA reads,\n  and GAIA takes no picture of a page that shows it; a dev server's frame needs\n  no approval for that. In Fast and light, GAIA is told which sites were left\n  out and can ask for the one it needs. That card is about reading, so it offers\n  **Allow once** and no **Always allow**. Your answer lasts for the chat, and GAIA\n  still asks before it clicks or types on that site. A sandboxed or `data:` frame has no\n  site to approve, so GAIA never reads or acts in one.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › GAIA uses the pane › Pictures, console, scripts and page dialogs",
        "- **GAIA can take a picture of the page** and read its console messages and\n  network requests, which helps when a page you're building misbehaves. On a\n  page on this PC it can also run a short script to check what the page doesn't\n  show, such as its stored data or app state. It asks every time, showing the\n  whole script, on its own dev servers too. A script longer than 500\n  characters is refused, so all of it fits in the prompt. GAIA never runs\n  scripts on a site that isn't on this PC.\n- **Boxes a page opens show above the page.** When a page shows an `alert` or\n  `confirm`, or asks before you leave it, a bar above the page shows the\n  message with **OK** and **Cancel** (**Leave** and **Stay**). The page waits\n  until someone answers. When a step of GAIA's own makes a page ask before\n  leaving, GAIA stays on it, keeps what you typed, and opens the next address in\n  a new tab. A page's `prompt()` box can't open in the desktop app:\n  Electron refuses it, and the page gets an error instead. GAIA can answer too; it\n  asks you first before pressing OK on another site's box or on one like\n  \"Delete account?\". If GAIA opened the box and its turn ends without an\n  answer, the box is cancelled, so the page is never left frozen. GAIA never\n  answers a box in a tab you paused or made private.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers",
        'If you build web projects, GAIA can start your project\'s dev server and show it in the pane. Ask "start the dev server and show me the home page". GAIA asks before it runs the server, then opens it in a pane tab. The settings below are for developers.',
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: plain HTML folders and .gaia/launch.json",
        'GAIA runs the server, waits for its port to answer, and opens it in a pane tab.\n\n**A folder of plain HTML needs no setup.** Ask GAIA to build a page and show\nit, and it serves the folder on `127.0.0.1` and `::1`, so nothing else on your\nnetwork can reach it. The server answers only requests addressed to\n`127.0.0.1`, `[::1]` or `localhost` on its port, lists no folders, and serves no dotfiles (`.env`,\n`.git`) and nothing a link leads to outside the folder. Its port is picked at\nrandom. If you restart the server, GAIA reuses the port when it\'s still\navailable. If the folder has no HTML page yet, GAIA tells you what\'s missing\nwithout asking to start a server.\n\nAn app with its own dev command defines its servers in `.gaia/launch.json` at\nthe top of the project. Check this file before starting a server. If it lists\nseveral configurations, tell GAIA which one to start by name, such as `web`\nin this example.\n\n```json\n{\n  "version": "0.0.1",\n  "configurations": [\n    {\n      "name": "web",\n      "runtimeExecutable": "npm",\n      "runtimeArgs": ["run", "dev"],\n      "port": 5173,\n      "cwd": "apps/web",\n      "env": { "NODE_ENV": "development" },\n      "url": "/"\n    }\n  ]\n}\n```',
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: plain HTML folders and .gaia/launch.json",
        "- **`runtimeExecutable` and `runtimeArgs`** are the command, never run\n  through a shell. **`port`** is where it listens. **`cwd`** (optional)\n  is a folder inside the project. **`url`** (optional) is the page to open.\n  **`readyTimeoutSeconds`** (optional, up to 120) is how long to wait for the\n  port.\n- **`env`** may set only `NODE_ENV`, `PORT`, `HOST`, `HOSTNAME`, `DEBUG`,\n  `LOG_LEVEL`, `BROWSER`, `CI`, `FORCE_COLOR`, `NO_COLOR`, `TZ`,\n  `PYTHONUNBUFFERED`, and names starting `VITE_`, `NEXT_PUBLIC_`, `REACT_APP_`\n  or `PUBLIC_`. The server gets your `PATH`, home folder and locale from\n  GAIA's environment, and none of its keys or tokens.\n- **No file yet?** GAIA writes one for you, then asks before running it.\n- **The project and `cwd` must be in folders this chat may use.**",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: approval, network access and one-at-a-time rules",
        "- **Only this PC reaches a dev server.** Once the port answers, GAIA checks\n  the address the server listens on. A server listening on all network\n  interfaces or on a network address is stopped, with a message saying how to\n  bind it to `127.0.0.1`. For `python -m http.server`, Vite, Next.js, `serve`,\n  `http-server` and webpack's dev server, GAIA adds the `127.0.0.1` bind\n  when the command has none, and refuses one bound elsewhere; the approval\n  shows the command with it. Servers also get `HOST=127.0.0.1`, and `env`\n  may set `HOST` or `HOSTNAME` only to a loopback address.\n- **Each new start needs your approval**, even with Full access. Check the\n  command, folder and port on the card. If the server stops or crashes,\n  GAIA asks again before restarting it.\n- **Reopening a running preview** in the same chat needs no new approval\n  if the command, folder, port and `env` still match. If any of them changes,\n  GAIA asks before starting the new configuration.\n- **One server runs at a time per name.** If the server exits before its\n  port answers, GAIA shows its last 30 log lines.\n- **Logs.** Each server's output goes to one log file of at most 1 MB in the\n  app's data folder. Ask \"any errors in the dev server?\" and GAIA reads the\n  error lines, or lines holding some text.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: who owns a server, and what stops it",
        "- **Previewing a page.** In Ask and Auto, GAIA refuses a shell command it\n  recognizes as waiting for a server, such as `python -m http.server` or\n  `npm run dev`. It suggests the browser pane's dev server if available.\n  For a short test outside the pane, bind the server to `127.0.0.1`, start\n  it in the background, stop it after the check and keep the check's exit\n  status. To keep it running, use your own terminal. A background\n  server that other computers on your network could reach is refused too.\n  Full access runs the command as requested. Scripts such as `npm run dev:seed` still run.\n  If `npm start` ends by itself, you can run it in your own terminal. On Linux with GNU\n  `timeout`, you can also ask GAIA to run `timeout 120 npm start`.\n  If a shell command times out, GAIA can flag a\n  possible server. Check which step was running before giving it more time.\n  A timed-out check that may have started a server stops polling. The browser\n  serves a page from its folder instead of opening a `file://` link.\n- **Commands that never end.** In Ask and Auto, GAIA also refuses commands that\n  only stop when someone stops them, such as `tail -f app.log`, and uses one that\n  ends, such as `tail -n 50 app.log`.\n- **Servers belong to the app, not one chat.** Any chat's GAIA can use a\n  running server. **Dev servers** names the chat that started each one, and\n  deleting a chat stops the servers no other chat has asked for. GAIA in one\n  chat sees, stops and reads the logs of only the servers it started or reused\n  in that chat.",
    ),
    (
        "agent_ui",
        "The desktop app › Browser pane › Dev servers › For developers: who owns a server, and what stops it",
        "- **Quitting GAIA stops every dev server.** If GAIA crashes, the next launch\n  stops the servers it left running, checking each process is still the one\n  it started.",
    ),
    (
        "agent_ui",
        "The desktop app › Send feedback",
        "Select **Send feedback**, the speech-bubble button at the top of the sidebar\nor near **Settings** when the sidebar is collapsed. Describe the problem or\nyour idea, review what you’re sharing and select **Send**.\nYour feedback goes to the GAIA team without an account or installation ID.",
    ),
    (
        "agent_ui",
        "The desktop app › Send feedback › What is sent, what GAIA masks and what you can leave out",
        '- **Your message goes with five details:** the GAIA version, your system, the\n  model, the agent program, and whether you use the desktop app or a browser.\n  They are listed under **Sent with your message**. Select one to leave it\n  out; select it again to add it back. A model you added yourself is sent as\n  "custom model".\n- **You choose what to attach.** You can add **This chat**, **Recent logs**\n  and **PC specs and settings**. After **Report this**, choose **The error**\n  to include it. Long errors and logs can be shortened. Read each attachment in\n  the preview before sending.\n- **GAIA masks sensitive text on your PC.** In chats, logs, error reports and\n  system details, it removes keys it recognizes, email addresses and your home\n  folder. In the settings, web addresses, accounts, file paths and cloud\n  providers you added show only as "(set)". Chats and logs can still name\n  files or people. GAIA also removes recognized keys and your home folder\n  from your message. If the text changes, GAIA shows you the result and waits\n  for you to press **Send** again.\n- **Want a reply?** Add your email.\n- **How long it is kept.** Your email and everything you attach (chat, logs,\n  error, PC specs, files) are deleted after 90 days. Your message and the app\n  details stay until someone deletes them, and the team may turn a message into\n  a public GitHub issue. To have a report deleted, email\n  gaia@amd.com with the reference number shown after\n  you send.\n- **Your internet address isn\'t kept with the report.** Like any website, the',
    ),
    (
        "agent_ui",
        "The desktop app › Send feedback › What is sent, what GAIA masks and what you can leave out",
        "  server sees it. To limit abuse it keeps a one-way code made from it, apart\n  from the reports, and deletes it within two days.",
    ),
    (
        "agent_ui",
        "The desktop app › Send feedback › Add a screenshot, images or documents",
        "- **Include a screenshot of GAIA** adds a picture of GAIA's own window, taken\n  just before the feedback window opened. It is off until you tick it, and shows\n  as a small picture you can select to enlarge. Clear the checkbox to leave it\n  out of the report. You can add it back while the feedback window is open.\n  The picture excludes pages in the browser pane. Only the desktop app offers it.\n- **Add image or document** takes PNG, JPEG and WebP images, and PDF, Word,\n  PowerPoint, Excel, text, Markdown, log and CSV files. You can also drag files\n  in, or paste an image.\n- **Limits:** 4 files, 1.5 MB each and 3 MB together, the screenshot included.\n  GAIA makes images smaller and saves them as JPEG, which also drops where a\n  photo was taken.\n- **Check files and screenshots before sending.** GAIA can't remove names,\n  keys or private details from them. A document also keeps its own details, such\n  as the author's name. GAIA keeps the files you add in memory while you work on\n  the report.",
    ),
    (
        "agent_ui",
        "The desktop app › Send feedback › How to report a failed answer or an unexpected error",
        "- **Report this** under a failed answer opens the feedback window as a bug\n  report. You can include a screenshot, images and documents.\n- **GAIA can also offer to open the window** after a crash or an answer that\n  failed for no known reason. The offer appears once per error until GAIA\n  restarts. Problems with their own fix, such as no model, no credit or\n  Internet off, don't trigger an offer.\n- **Nothing is sent by itself.** **Send feedback** opens the window with the\n  error in it, where you can read it or take it out.\n- **To turn it off,** select **Don't show this on errors**. To turn it back on,\n  use **Offer to send feedback after an error** in **Settings → Safety and privacy → Privacy**. The\n  command line follows the same setting.",
    ),
    (
        "agent_ui",
        "The desktop app › Send feedback › If it can't be sent",
        "- **Your text stays** in the window until it is sent, even after you close\n  GAIA. Attachments and files are not kept, so you choose them again.\n- **Local only, Offline, or Internet off for the chat:** GAIA sends nothing and\n  says which one is on.\n- **The inbox can't take files right now.** Remove them and send the message\n  alone, or try again the next day.\n- **The team's inbox isn't open or is paused, or a company network refuses the\n  connection.** Select **Copy text**\n  to copy the message as shown in the preview, with GAIA's masking applied.\n  Review the text before using **Report on GitHub**. GitHub issues are public.\n- **From another device:** you can send feedback only on the PC running GAIA.\n- **From a terminal:** use `gaia feedback`.",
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
        "The desktop app › Text size and zoom",
        "If GAIA's text is too small to read, zoom in: press `Ctrl` and `+` to make everything bigger. `Ctrl` and `-` makes everything smaller, and `Ctrl` and `0` puts it back to normal size. On a Mac, use `⌘` in place of `Ctrl`. Zoom is also how you change the font size; there is no separate setting for it.",
    ),
    (
        "agent_ui",
        "The desktop app › Text size and zoom › How far it zooms, and what it leaves alone",
        "- Zoom changes the whole window, not only the text.\n- On Windows and Linux, `Ctrl` and `=` also zooms in, so you don't need `Shift`. Each press is a step of about 10%, from about 60% to 250% of normal size.\n- On a Mac, the same three are in the **View** menu: **Zoom In**, **Zoom Out** and **Actual Size**.\n- GAIA remembers the size you chose, so it looks the same when you quit and reopen it.\n- Pages in the browser pane keep their own size. If the keys do nothing, click in GAIA's own part of the window first.\n- These keys belong to the desktop app. If you use GAIA in a web browser, use the browser's own zoom.",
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
        "- **When an update is available** — what GAIA does with a new release:\n  - **Download it and ask me** (the default). The corner chip says **GAIA vX is\n    ready** with **Restart to update**. Quitting GAIA does not install it.\n  - **Install it automatically**. The update also installs the next time you restart\n    or quit. The Terminal UI follows this choice.\n  - **Only tell me**. Nothing downloads until you click **Update now** on the chip or\n    **Update to vX** here.\n- **Include release candidates** — off by default. On, GAIA also offers `vX.Y.Z-rcN`\n  test builds, handled the same way as any other update. On a release candidate\n  build the switch shows on and can't be changed, because newer candidates are\n  offered either way.\n- **Check for updates**, then **Update to vX** or **Restart to install** when one is\n  waiting.\n- **Not now** — the ✕ on the chip skips that version: the chip stays away for it,\n  even after a restart, and comes back for the next release. The Updates section\n  keeps offering the skipped version, so you can install it whenever you like. The\n  ✕ isn't shown when updates install automatically.\n- **Install a specific version…** — pick a recent release, newer or older\n  (useful to step back from a regression). The app downloads it and restarts into\n  it, asking first if an answer or indexing job is still running.",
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
        "If you want to free space, remove individual models **before** uninstalling.\nOpen **Settings → Models → Model provider → Manage downloads and disk space**.\nOther apps may use the same files. Removing the app or deleting `~/.gaia`\ncan leave models in the shared Hugging Face cache or a separate folder you\nchose during setup.\n\nTo remove GAIA data such as chats and settings, back up what you want to keep\nand close the app. Check what will be removed before confirming. The\ncleanup guide explains\nwhich files each option removes. For a desktop installer, follow the\nsteps for your platform. For npm, use the\npreview in the npm tab. If you installed the GAIA terminal, its preview\nlists the affected files without changing them.\n\n```bash\ngaia uninstall --purge --dry-run\n```\n\nOn Windows, uninstall via Windows Settings → Apps → Installed apps → GAIA. Uninstalling covers every platform and what is kept.",
    ),
    (
        "agent_ui",
        "The desktop app › Uninstall › Ubuntu, npm and Python CLI uninstall commands",
        "Removing the Ubuntu package leaves your personal data in place.\n\n```bash\nsudo apt remove gaia-desktop\n```",
    ),
    (
        "agent_ui",
        "The desktop app › Uninstall › Ubuntu, npm and Python CLI uninstall commands › npm",
        'After the first full launch of `gaia-ui`, use the installed copy to preview\ncleanup even if your terminal cannot find `gaia`.\n\n```powershell Windows (PowerShell)\n& "$HOME\\.gaia\\venv\\Scripts\\gaia.exe" uninstall --purge --dry-run\n```\n\n```bash macOS and Linux\n~/.gaia/venv/bin/gaia uninstall --purge --dry-run\n```\n\nRemoving just the npm package keeps your chats, settings and models.\n\n```bash\nnpm uninstall -g @amd-gaia/agent-ui\n```',
    ),
    (
        "agent_ui",
        "The desktop app › Uninstall › Ubuntu, npm and Python CLI uninstall commands › Python CLI",
        "Uninstalling the Python package also keeps your personal data.\n\n```bash\nuv pip uninstall amd-gaia\n```",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting",
        'Open Settings from the gear at the bottom of the sidebar, or with `Ctrl+,` (`⌘,` on macOS). To find a setting by name, type in **Search settings** above the menu: it also knows other names ("dark mode" finds Appearance) and forgives a typo. If something goes wrong, start with the logs: **Settings → Advanced → Logs → View logs**.\n\nThe menu has eight groups. A group\'s page shows its main settings, and rows below them open the rest, one click away: **Models → Model provider**, for example. **Back to Models** returns to the row you came from.\n\nOn a phone or in a narrow window, Settings opens on the menu, with the search on top. Pick a group to see it on its own, and **Back to Settings** returns to the menu. A button that opens one section, such as **More tools → Connectors** in the sidebar, goes straight to it.\n\nTo use GAIA from your phone, see the Phone App guide.',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings",
        "The groups are listed here in the app's order. Each section links to the page that explains it.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings",
        "| Group | Section | What's there | Where it's explained |\n|---|---|---|---|\n| **General** | **General** | Language, appearance, colors, chat icons, resource stats, shortcuts; in the desktop app the tray switches and updates | The tray, updates |\n|  | **About** | The version with **Copy version**; links to what's new, the documentation, the issue tracker and the license | Below |\n| **Models** | **Agent** | The agent program, the model in use, context size, thinking level and sampling | The model in use |\n|  | **Model provider** | Where chat runs (Local, AMD LLM Gateway, Cloud), models on this PC, cloud providers and keys, this month's cloud spend | Choose where GAIA runs, Choose a model |\n|  | **Image creation** | The model, size and steps GAIA uses to make pictures | Below |\n|  | **Read aloud** | The voice, the speed, and whether every reply is read | Read aloud |\n|  | **Setup** | What setup chose, and **Run setup again** | Setup in detail |\n| **Abilities** | **Features** | How much of GAIA runs: Automatic, Light, Balanced or Full | Features |\n|  | **Skills** | What GAIA can load and where each skill came from | Skills |\n|  | **Automations** | Reminders, summaries, alerts and triggers | Automations |\n|  | **Browser** (desktop app) | Logins and history imported from your browser, and **Clear browsing data** | Browser pane |\n| **Connectors** | **Connectors** | Your accounts and services | Connectors |\n|  | **Messaging** | Discord | Discord |\n|  | **Phones and tablets** | Phones paired with the GAIA phone app; shown only when phone pairing is on | Phone App |",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings",
        "| **Memory** | **Memory** | Turn memory on or off, and **Summarize long chats** | Memory |\n| **Notifications** | **Notifications** | A banner, a badge or nothing for each event, and keeping the PC awake | Notifications |\n| **Safety and privacy** | **Permissions** | Every chat in Workspace or Full access (and in Auto, when new chats start in Ask), the answers kept for every chat, and **New chats start in** | Permissions |\n|  | **Privacy** | Local only, where your data is kept, the troubleshooting report, undo history, **Delete all chats** and **Delete chats older than** | Privacy |\n| **Advanced** | **Advanced** | Model server status, logs, the model server and llama.cpp backend, custom model ID | The model server, Logs |\n|  | **Developer** | **Developer mode**, who fixes things, tools for small models, dynamic tools, MCP servers | Improve GAIA while using it |\n\n**Models** also has rows straight to cloud keys, cloud spending, the models on this PC, adding one from Hugging Face, GPU memory, the model server and the embedding model. **Abilities** has one to **Summarize long chats**.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › General",
        "Language, appearance (Light, Dark, Match system), colors, **Chat icons** (whether chats show the icon GAIA picked), **Show resource usage in chats** and **Choose stats** (which stats the strip shows, and °C or °F), shortcuts, and in the desktop app the tray switches and updates. Going back to an earlier version is under **General → Updates** (**Install a specific version…**, or **Go back to GAIA** a version).\n\n**Language** switches the app's labels between **English**, **العربية\n(Arabic)**, **Português do Brasil**, **Español Latino Americano** and\n**Deutsch**. On first launch GAIA picks the PC's language when it has it, so any\nSpanish system (es-MX, es-AR, es-ES and so on) starts in Latin American Spanish,\nand any German one (de-DE, de-AT, de-CH) in German. In Arabic the\nwhole layout reads right to left, with the sidebar on the right, and each label\nkeeps its English in brackets, such as \"محادثة جديدة (New chat)\", set smaller\nand lighter so the Arabic leads. This device remembers your choice. It applies\nto labels such as the document search step and leaves the language of GAIA's\nreplies unchanged. Each paragraph follows its own direction as GAIA writes,\nso an English paragraph stays left-aligned in the Arabic app even after an\nArabic paragraph. An English sentence that starts with an Arabic filename\nlike `التقرير.pdf` also stays left-aligned. Code always reads left to right.\n\n**Appearance** switches the app between **Light** and **Dark**, or **Match\nsystem** to follow your computer's setting. It is the dark mode switch; the\npalettes below change the colors within it.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › General",
        "**Colors** uses Slate, a soft, slightly warm gray, by default. Pick one of eight palettes\ninstead (Stone and ink, Blue marble, Glacier, Forest floor, Sage and mist,\nBasalt and lichen, Graphite and gold, Dusk), or **Custom** to choose your own\naccent and background tint. Each works in light and dark, and with custom\ncolors the text shades adjust on their own so everything stays readable.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Setup",
        "**Settings → Models → Setup** lists everything setup chose, each with a link to where\nyou change it, and **Run setup again** goes through it once more. Your\nmodels, keys and chats stay. **Models on this PC** counts the same chat models\nas the **Downloaded** group in **Model provider**, and **Other downloads** names\nthe rest of setup's own models that are on this PC. See Setup in detail.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Model provider",
        "Where chat runs, the models on this PC, cloud providers and keys, and this month's cloud spend. See Choose a model.\n\nBefore a model download that would leave less than 10 GB on the drive, GAIA shows how much space to free. Choose **Cancel** to keep the space or **Download anyway** to continue. When you choose **Resume all**, GAIA asks separately about each model that would leave too little space. If you close Settings, choose **Review download** to return to the waiting model.\n\nAt the top, one card per mode: **Local** (on this PC), **AMD LLM Gateway** (AMD's network; shown only when this PC reaches it, or while chat runs on it) and **Cloud** (third-party providers). Each mode remembers its own chat model. **Use Local**, **Use AMD LLM Gateway** or **Use Cloud** switches the mode, and **Reset to defaults** puts the mode back on its recommended model. Each card also lists what serves every other capability, with **Change** where you can pick another model. Each card's **Chat** picker sets that mode's chat model; the run-mode chip in the composer switches it too. See Choose where GAIA runs and Switching models.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Agent",
        "The desktop and terminal apps use the same agent program, **Fast and light** (`gaiacpp`).\n**Agent** shows its installation status, the model in use, context size, thinking level and sampling.\nTo change models, open **Model provider**. To choose how much of GAIA runs, open **Settings → Abilities → Features**.\n\nIf the agent is missing or **Out of date**, use **Download** or **Update** where available.\nIf its file fails verification when starting a chat, **Download Fast and light again** fetches a fresh copy and retries.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Features",
        'How much of GAIA runs: **Automatic** (the default; GAIA picks for this PC and\nsays why), **Light** (chat, files, code and the web), **Balanced** (adds memory,\ndocument search and skills) or **Full**. Each card says about how much memory it\nsaves. **Customize** switches single parts on or off, each with a line on what\nit does; a part that does nothing for the agent in use says so, and so does a part the chat model never gets ("Not offered on Qwen3.5 2B"), whatever the mode. A changed setup\nshows **Customized from** its mode and a **Reset** button. Changes apply from\nyour next message in any chat, and GAIA restarts the agent for them; while a\nchat is answering, they are refused until it finishes. Turning image reading\noff can move chat to a text-only build of the model, and the page says so. The\nterminal UI shares the setting (`/features`). See Features. When an earlier launch ran Full and Automatic now picks Light or Balanced, a one-time notice on the chat screen offers **Use everything**. A first launch on Light or Balanced has no notice; this page shows which parts are off. The mode GAIA suggests for this PC carries a **Recommended** tag with the reason: the PC\'s memory, or the chat model.',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Image creation",
        "The model GAIA makes pictures with, the size and the number of steps (more\nsteps add detail and time). The models are the image models downloaded in\nLemonade, plus the older SD models that download the first time you use them;\neach offers only the sizes it handles well. **Automatic** keeps the model's own\nsize or steps. Asking for a size or a model in the chat still overrides these.\nWhen the chosen model isn't downloaded yet, the section says so and offers\n**Download now**, showing the progress; if the download fails it shows why and\noffers **Download again**.\nOn a chat model too small to be offered image creation (Gemma 4 E4B), the\nsection says so and links to **Settings → Models → Model provider**. A created image shows in the\nchat, and the activity line reads \"Created an image\". The\nterminal app uses the same settings.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Permissions",
        'Every chat in Workspace or Full access (and in Auto, when new chats start in Ask) or with "always allow" answers, the answers kept for every chat, and **New chats start in**: Ask, Auto or Full access. See Permissions.',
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
        "local only, where your data is kept, the **Troubleshooting report** (what GAIA saw when a model failed, saved on this PC and never sent anywhere until you attach it), **Undo history**, **Delete all chats** and **Delete chats older than** a number of days. The two limits, on undo copies and on old chats, change only when you press **Save**, since saving can delete old ones right away. See Privacy.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Advanced",
        "Model server status, logs, the model server and llama.cpp backend, and custom model ID. See The model server and Logs.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › Developer",
        "**Developer mode** lets GAIA work on its own code in a separate worktree.\nIt requires DeepSeek V4.1 Flash 1214 on Fireworks and the GAIA engineering service.\nThe pane explains what is missing. Review the problem statement, coder and\nmodel before approving a fix. The coder runs with your permissions and can\napprove its own tool calls. Review the resulting branch before merging.\nSee Developer mode for setup and limitations.\nDynamic tools and the state of your MCP servers are here too.\n\n**Fixes are done by** picks who does the work when you ask GAIA to fix something: GAIA itself, or Claude Code (`claude -p`) with its own sign-in and usage. Claude Code can be chosen only where its CLI is installed. With GAIA chosen, **Model GAIA fixes with** lists the models that passed GAIA's own fix tests.\n\n**Tools for small models** forces one tool set for every chat model: all tools, or the smaller set compact models normally get. It is for comparing the two. Small models have not passed GAIA's tests with the extra tools, so expect mistakes with **All tools**. **Follow the model** puts it back. It can be set, and it applies, only while developer mode is on. `GAIA_FEATURE_TIER` overrides the saved choice.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Settings › About",
        "the version, with **Copy version**, and links to **What's new**, **Documentation**, **Report a problem** and **License**. A line under the links leads to the troubleshooting report in Privacy.",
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
        "Local chat runs on GAIA's own Lemonade Server, the one `gaia init` installs.\nGAIA manages it for you, and it gives its memory back when you stop using GAIA:\n\n| When | What happens |\n|---|---|\n| You open the app (desktop, `npx @amd-gaia/agent-ui`, or `gaia-cli`) | GAIA's background service starts the server if it is not running |\n| The desktop app has sat in the tray or minimised, unused, for 15 minutes | Every model is unloaded, so the memory is free again. The app, the server and your chats stay as they are, and your next message loads the model again |\n| You close the last GAIA app | GAIA stops idle agents and unloads unused models. If a model is still loading and nobody is waiting for it, GAIA stops its own server to cancel the load |\n| Another GAIA app or command is still using it, an agent is still answering, or a request is in flight | GAIA lets the request finish. This includes a command waiting for a model to load |\n| No GAIA process has held it, and it has served no request, for 15 minutes | The server stops entirely |\n| A GAIA process sends a request after it stopped | It starts again and the request goes through, after a cold model load |\n| `gaia daemon stop` | The server stops, including the one first-time setup started |\n\nGAIA apps and `gaia` commands register with the background service while they\nuse the server. A program that connects directly, such as `gaiacpp -p`, can\nalso be waiting for the same model. Closing the app leaves that load running.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › When GAIA's model server runs › When GAIA's model server runs, in full",
        'Once the last app closes and nothing needs the service for 30 seconds, the\nservice can exit and stop its server. A scheduled automation can keep the\nservice running. In that case, if GAIA delayed an unload to finish a request,\nit waits for a minute of quiet before unloading the model.\n\nThe server keeps the same port and API key from one start to the next, so a\nchat that was open before a restart keeps working. If another program has taken\nthe port, the server moves and gets a new key. Read the current key from\n`~/.gaia/lemonade/env.sh` (`env.ps1` on Windows).\n\nFifteen minutes balances giving the GPU memory back to other apps against\nthe cost of a cold model load, about 20 to 60 seconds, the next time you use\nGAIA. Change it, or turn the timeout off with `0`:\n\n```bash\ngaia config set lemonade_idle_timeout_minutes 30\n```\n\nThe new value applies within seconds; no restart is needed.\n\nGAIA doesn\'t load a model when it opens. The model loads when you pick it, or\nwith your first message, and the chat says "Loading … into memory" while it\nwaits. Once loaded, GAIA keeps it loaded while its window is on screen, so every\nmessage after that answers at once. A desktop app that sits in the tray or minimised gives that\nmemory back after 15 minutes without a request. Your next message loads the\nmodel again, which takes about as long as the first message after a start.\nChange the wait, or keep the models loaded with `0`:\n\n```bash\ngaia config set hidden_idle_unload_minutes 30\n```',
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › When GAIA's model server runs › When GAIA's model server runs, in full",
        "Only the desktop app does this. A window that is merely behind another\nwindow counts as on screen, and so does GAIA open in a browser tab or in\n`gaia-cli`: those keep their models for as long as they run. A scheduled run or\na phone on mobile access counts as a request, so it restarts the wait.\n\nThe models that speak, transcribe, and make pictures or sounds are freed sooner:\neach one unloads after 5 minutes without use, even with the window open. The next\ntime you use one, it takes a few seconds longer while it loads. No setting turns\nthis off; the settings above are for the chat model and the server.\n\nNone of this applies to a Lemonade Server you run yourself and point GAIA at\nwith `LEMONADE_BASE_URL`: GAIA never unloads its models or stops it.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › Which server and which GPU backend",
        "Open **Settings → Advanced** to check which server is running, see what each loaded model runs on or switch servers. The **llama.cpp backend for chat models** selector appears when Lemonade can run **Vulkan**, when you have a saved choice or when **Experimental backends** adds another option.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › Which server and which GPU backend › Which server and which GPU backend, in full",
        "**Settings → Advanced → Model server** shows what is actually running:\n\n- **Server**: GAIA's own Lemonade or yours (another Lemonade on this PC, or one\n  on another machine), with its version.\n- **Address**: the URL and port GAIA talks to.\n- **Chat model** and **Runs on**: the loaded model and the backend it runs on\n  (Vulkan for the GPU), NPU, or *Remote (cloud)*. \"Lemonade's default\" means the\n  load did not name a backend and Lemonade picked it. *unknown* means this\n  Lemonade does not report it.\n- **Context window** and the **Embedding model** with its backend.\n- One row for each other model this Lemonade has loaded (speech,\n  transcription, vision, reranking, image or 3D), labelled by its type, with\n  its name, backend and context window.\n\nBy default, **llama.cpp backend for chat models** offers one tested option on supported systems,\n**Vulkan** for the GPU. A chat model on a Ryzen AI NPU runs on FastFlowLM\ninstead. Choose one with **Change model**, or select **Ryzen AI NPU** under\n**Run on** in **Customize**. A different backend saved earlier still loads and shows here,\nso you can switch it to Vulkan. The choice applies the next time the chat model\nloads; **Reload chat model now** applies it at once. The embedding model keeps\nits own backend.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › Which server and which GPU backend › Which server and which GPU backend, in full",
        "**Experimental backends** is off by default. Turned on (GAIA asks first),\nthe list also offers the backends GAIA hasn't tested, such as Metal, ROCm and the CPU, and\nevery model picker offers models on Lemonade engines GAIA hasn't tested, such as gufo\nand Loom, and Qwen4 35B A3B NPU on a PC whose NPU holds it. Each is tagged\n**Untested backend**. **Reading images** also lists downloaded models Lemonade\nlabels `vision`, tagged **Untested**. Turning the setting off hides those choices.\nA backend or model you already chose keeps working.\n\nQwen4-35B-A3B-Loom needs no opt-in and is tagged **Experimental**. On your own\nLemonade 2026.52 or newer, install Loom on that server first. If\n`lemonade backends` lists `loom:hrx` as compatible, run\n`lemonade backends install loom:hrx`, then refresh the list. See\nTry backends GAIA hasn't tested.\n\nThe same setting from a terminal:\n\n```bash\ngaia config set llamacpp_backend vulkan\ngaia config set experimental_backends true  # then rocm, metal and cpu are accepted too\n```\n\n**Change model** opens Settings → Models → Model provider. To use a different server, enter its\naddress under **Settings → Advanced → Model server** (see Use a Lemonade you already run).",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › The model server › Which server and which GPU backend › Which server and which GPU backend, in full",
        "**Settings → Advanced → Model server** switches between GAIA's own Lemonade\nServer and one you already run: enter its address (and its API key, if it needs\none) and choose **Use this server**. Chats already open move to it with their\nnext message. The setup screen offers a Lemonade it finds\nrunning the first time. When the server you chose isn't answering, setup says\nhow to start it and how to switch to GAIA's own instead. Connecting a cloud provider\nuses the one your server already has; when it has none, GAIA asks before adding it\nthere, and changes nothing else on your server. **Use\nGAIA's own** is refused, with nothing changed, when GAIA's own server isn't\ninstalled. In a terminal, `gaia init --gaia-lemonade` installs it and switches.\nIf `LEMONADE_BASE_URL` selects a server in that terminal, unset it there first. See\nUse a Lemonade you already run.",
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
        "Settings and troubleshooting › Troubleshooting › GAIA says its chat list, settings or memory file is damaged",
        "A power cut or a full disk can damage a file GAIA needs to start. GAIA then names the file on screen, and changes nothing until you press the button. Restarting or reinstalling GAIA won't fix it, because the file is yours and stays on your PC.\n\n- **GAIA's chat list is damaged.** Press **Repair the chat list**. GAIA sets the damaged file aside, puts back every chat and message it can still read, and says how many came back. If it can read none, your chat list starts empty. The same file holds your document list and scheduled tasks, so check those too. Messages whose chat was lost come back in a private chat called \"Recovered chat\".\n- **GAIA's settings file is damaged.** Press **Start with default settings**. You may need to choose your model and preferences again. Your chats, documents and models aren't affected.\n- **GAIA's memory file is damaged.** GAIA still opens, but it can't answer in a chat until the file is repaired. Press **Open Memory** under the failed reply, or open **Memory** yourself, then press **Repair memory**. GAIA keeps the memories it can still read and says how many came back. If a reply is running, wait for it to finish first.\n\nThe damaged file is never deleted. GAIA shows where it is kept: beside the new one, with the date in its name, such as `gaia_chat.damaged-20261221-131500.db`. It still holds your old chats or memories, so delete it yourself once you no longer need it.\n\nIf the repair doesn't finish, the screen says why. Close other GAIA windows and free some disk space, then press the button again.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › GAIA says its chat list, settings or memory file is damaged",
        "If you also use a terminal, close GAIA and run `gaia repair chats`, `gaia repair settings` or `gaia repair memory`.",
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
        "When you send a message and no chat model is on this PC, GAIA shows **Chatting needs a model**. Press **Download and continue**: your message waits and is sent when the download finishes. To pick a different model first, open **Settings → Models → Model provider**.\n\nIf you also use a terminal:\n\n```bash\ngaia download --agent chat\n```",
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
        "Settings and troubleshooting › Troubleshooting › The disk is full",
        "When there's no room left, GAIA says **The disk is full**, names the drive, and tells you it couldn't save what you just did: a new chat, a message, a setting, a memory or a document. Nothing already saved is lost.\n\n- **Free some space on that drive**, then do it again. You don't need to restart GAIA. A document that failed for this reason has **Retry**\n- **An answer that couldn't be saved stays on screen** with a note under it. Copy it before you send another message or leave the chat, because GAIA has no other copy\n- **Models take the most room.** Remove ones you don't use in **Settings → Models → Model provider**, under **Manage downloads and disk space**",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › Document indexing fails",
        "- Check the reason under the document in the library. If only some pages are damaged, GAIA can still index the text it can read. Check which pages are missing or only partly read before relying on a summary. If no text can be read, try a fresh copy, remove the password or use text recognition (OCR) on a scan.\n- Ensure the file is a supported format and does not need a password to open (PDFs with only permission restrictions index fine)\n- A document added while GAIA's model server is stopped stays in the library marked **Waiting**, and GAIA indexes it by itself once the server is back. One added while the server was too busy, or stopped partway through reading it, is marked **Failed** with **Retry**\n- Keep file size under 100MB\n- For PDF image extraction, download the VLM model: `gaia download --agent chat`\n- Two large documents index at a time and the rest wait their turn; small files (under 20 MB) have their own two slots, so they never wait behind big ones. A document that keeps making progress indexes to the end however long it takes. One that makes no progress for 10 minutes stops with an error that says so; to allow longer stalls, set `GAIA_INDEX_TIMEOUT` (seconds without progress) before GAIA starts, e.g. `export GAIA_INDEX_TIMEOUT=1200`",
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
        "Setup downloads the default document search model, **EmbeddingGemma 300M**\n(`user.embeddinggemma-300m-GGUF`, about 334 MB), from `huggingface.co`.\nLemonade caches it under `~/.cache/huggingface/hub/`. Indexing a document\ndoesn't download the model.\n\nIf you skipped it, open **Settings › Models › Model provider › Manage\ndownloads and disk space**, select **EmbeddingGemma 300M** and press\n**Apply**. In a terminal, the equivalent for the default model is\n`gaia init --download-model user.embeddinggemma-300m-GGUF`.\n\nIf your environment blocks `huggingface.co`, pre-seed the cache on a\nmachine with internet access and copy it to the target machine, or set\n`HF_HOME` to point at a pre-populated cache directory before launching\nthe UI.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › Frontend shows JSON instead of the UI",
        "The Agent UI frontend has not been built.\n\n**npm install (`gaia-ui`):** This is handled automatically — `gaia-ui` tells the Python server where to find the pre-built frontend. If you still see this error, try reinstalling: `npm install -g @amd-gaia/agent-ui@latest` Then restart with `gaia-ui`.\n\n**Source/dev installs (git clone):** Run `gaia init` to build it automatically, or manually (from the repo root):\n\n```bash\ncd src/gaia/apps/webui && npm install && npm run build\n```\n\nThen restart `gaia chat --ui`.\n\n**pip/PyPI installs (without gaia-ui):** Use the npm install path — the pip package does not include frontend source files.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting › LLM response times out or fails",
        "When a reply comes back empty, GAIA checks Lemonade Server before saying why. \"The model returned an empty answer\" means the server is fine: send the message again or pick another model. A message naming Lemonade means the server isn't responding (it says how to start it), it rejected GAIA's API key (check `LEMONADE_API_KEY`), or the model isn't loaded.\n\nGAIA starts your connectors together and waits up to three seconds for the group before continuing with the first message. If a connector is still starting, try it on a later message. If it fails, open **Settings → Connectors** and use **Check** on the named connector. You can turn it off there if you don't need it. More about connector startup.",
    ),
    (
        "agent_ui",
        "Settings and troubleshooting › Troubleshooting",
        "More fixes are in the troubleshooting reference.",
    ),
    (
        "tui",
        "Terminal UI",
        "`gaia-cli` is GAIA's terminal-native front door. It opens directly on the flagship\n`gaia` agent — conversation, documents, data, web research, memory, skills — behind a\nreadiness gate that runs on every launch and checks the few things that would\notherwise make the agent fail. Where it can fix a problem itself, one key does it.\nWhere it can't, it says so and gives you the exact command.\n\nDownload the installer for your platform from **amd-gaia.ai**,\nrun it, then open a new terminal:\n\n```bash\ngaia-cli\n```\n\nThe Terminal UI and the Agent UI are two front ends over the same\nagents. Use the terminal when you live in one or are on a headless box; use the Agent\nUI when you want rendered cards and a browser. Both take a dropped file or a pasted\nscreenshot.\n\n`gaia-cli` is the Go terminal binary — never `gaia`, which is the Python CLI's\nname and has entirely different subcommands. It accepts a leading `tui` word and\ndrops it, so `gaia-cli` and `gaia-cli tui` open the same session. See the\nCLI reference for its non-interactive\nsubcommands.",
    ),
    (
        "tui",
        "Terminal UI",
        "**It used to be `gaia-tui`.** Updating installs `gaia-cli` and removes the old\nbinary. An install made with the one-line installer keeps `gaia-tui` as a link\nto `gaia-cli` (a copy on Windows), so shortcuts and scripts that use the old name still work. With\nthe Windows setup and the macOS and Linux packages, type `gaia-cli`. Until this\nrelease `gaia-cli` was a second name for the Python `gaia` command; use `gaia`\nfor that. `/update` can't take a Windows setup or macOS package install back to\na release from before the rename: uninstall GAIA, then install that release.\n\nThis binary boots straight into the flagship, and it does not install, uninstall,\nsearch, or vote on agents — that stays the Python CLI's job (`gaia init` installs the flagship).\nAn earlier version of the TUI opened on an agent browser that did all of that,\nwith the flagship listed as \"Coming Soon.\" That screen, and the `list` / `install` /\n`uninstall` / `hub` subcommands that drove it, are gone for good.\n\nWhat did come back, scoped down: type `/agents` in chat to list every agent already\ninstalled on this machine and switch to one, without quitting the TUI. See\n`/agents` below.",
    ),
    (
        "tui",
        "Terminal UI › Installing",
        "Every release publishes a native installer per platform at\namd-gaia.ai (the page picks your platform). Each puts\n`gaia-cli` (this app) and `gaiacpp` (the native GAIA agent) on your PATH.\nSee Which agent program answers.\n\n| Platform | File | How to install | Installs to |\n| --- | --- | --- | --- |\n| Windows x64 | `gaia-<version>-win-x64-setup.exe` | double-click, tick **GAIA Terminal UI** | `%LOCALAPPDATA%\\Programs\\gaia-tui` |\n| macOS Apple silicon | `gaia-<version>-darwin-arm64.pkg` | double-click | `/usr/local/bin` |\n| macOS Intel | `gaia-<version>-darwin-x64.pkg` | double-click | `/usr/local/bin` |\n| Linux x64 (Debian/Ubuntu) | `gaia_<version>_amd64.deb` | `sudo dpkg -i gaia_<version>_amd64.deb` | `/usr/bin` |\n| Linux x64 (Fedora/RHEL) | `gaia-<version>.x86_64.rpm` | `sudo dnf install ./gaia-<version>.x86_64.rpm` | `/usr/bin` |\n\nOn macOS and Linux the package carries only those binaries. The first time you\nopen GAIA, setup installs the rest of GAIA (its Python part, the `gaia` command) into\n`~/.gaia`. That takes about two minutes and needs internet. The one-line installer\n(`curl -fsSL https://amd-gaia.ai/install.sh | sh`) installs it up front instead. If its\n`gaiacpp` download fails, it explains\nhow to recover.\n\nOn Windows this is the one GAIA installer: on **Choose Components**, tick\n**Terminal** — and the desktop app too, if you want both. Install GAIA\ncovers the choice and silent installs (`/S /COMPONENTS=tui`).",
    ),
    (
        "tui",
        "Terminal UI › Installing",
        "The Windows setup is per-user: it needs no administrator rights and shows no UAC\nprompt. The install itself needs no network; GAIA sets up its own Lemonade Server\nand models the first time you open it. Start Menu\nand desktop shortcuts are created; open a **new** terminal afterwards, because an\nalready-open one keeps the PATH it started with. Quit GAIA before upgrading —\nWindows cannot replace a running program, and the setup will tell you so rather\nthan install over it half-way.\n\nThe Windows setup also gives GAIA its own look in Windows Terminal. It adds a\n**GAIA** profile (IBM Plex Mono, roomy spacing, a dark GAIA colour scheme) and installs\nIBM Plex Mono for your account only. When Windows Terminal is installed, the shortcuts\nopen that profile. Without it, they run `gaia-cli` in the default console, and the\ninstall log says so. Specifically, the setup writes:\n\n| What | Where |\n| --- | --- |\n| The GAIA profile and colour scheme | `%LOCALAPPDATA%\\Microsoft\\Windows Terminal\\Fragments\\GAIA\\gaia.json` |\n| IBM Plex Mono Regular, Bold, Italic, Bold Italic | `%LOCALAPPDATA%\\Microsoft\\Windows\\Fonts`, registered under `HKCU\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts` |\n| The font's licence (SIL OFL 1.1) | `IBM-Plex-Mono-OFL.txt` in the install folder |",
    ),
    (
        "tui",
        "Terminal UI › Installing",
        "Your Windows Terminal `settings.json` and default profile are never changed. To\nrestyle the profile, use Windows Terminal's settings. A reinstall rewrites the fragment\nbut keeps your overrides, because those live in `settings.json`. If IBM Plex Mono was\nalready installed, the setup leaves your copy alone. Uninstalling removes the\nfragment and only the font files the setup itself added. If Windows Terminal has a\nfont open during uninstall, that face stays installed and the uninstall log says so.\nTo remove it, close Windows Terminal, then go to **Settings → Personalization → Fonts**.\n\nThere is no installer for Windows on Arm or Linux on Arm. The flagship agent\npublishes no build for either, so an installer there would set up the terminal app\nwith no agent behind it. The raw `gaia-cli` binary is still published for all six targets\nif you want to run it against an agent you build yourself.\n\nUninstalling leaves `~/.gaia` — your chats, documents and memory — in place unless\nyou say otherwise. On Windows, the terminal is its own **GAIA Terminal UI** entry\nin Installed apps, separate from the desktop app's, and its uninstaller offers to delete it; on Linux,\n`apt remove` and `rpm -e` keep it. GAIA's own Lemonade Server lives in `~/.gaia`,\nso it stays or goes with that folder. A system-wide Lemonade is never removed with\nGAIA, because other things may be using it — see `gaia uninstall --purge-lemonade`.\n\nA macOS `.pkg` ships no uninstaller — that is the platform convention, not an\nomission — so remove the files and then forget the receipt:",
    ),
    (
        "tui",
        "Terminal UI › Installing",
        "```bash\nsudo rm -f /usr/local/bin/gaia-cli /usr/local/bin/gaia-agent /usr/local/bin/gaiacpp\nsudo rm -rf /usr/local/share/doc/gaia-cli\nsudo pkgutil --forget ai.amd.gaia.terminal-hub\nsudo pkgutil --forget ai.amd.gaia.terminal-hub.docs\n```\n\nThere are two receipts because the tools and the licence ship as separate\ncomponents — forget both. `pkgutil --forget` drops only the installation receipt\nand deletes nothing, which is why the `rm` comes first. `~/.gaia` is untouched either way.\n\nmacOS packages are unsigned unless the release was built with Apple credentials\nconfigured. Unsigned, Gatekeeper warns that the package comes from an\nunidentified developer. Right-click → Open no longer bypasses that as of macOS 15:\ndismiss the warning, then go to **System Settings → Privacy & Security** and click\n**Open Anyway** next to the blocked package.",
    ),
    (
        "tui",
        "Terminal UI › Installing › Building from source",
        "Contributors who want the binary from a checkout, rather than the installer:\n\n```bash\ncd tui && make build     # -> tui/bin/gaia-cli (.exe on Windows)\n```\n\nThis builds `gaia-cli` only. Use `gaia agent-program download` or build\n`gaiacpp` from source before starting a chat.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence",
        'Every launch — `gaia-cli` with no arguments, or `gaia-cli run gaia` — goes\nthrough the same screens: a splash, a readiness gate, then chat. The flagship\nagent adds a short "Getting GAIA ready" stage before chat opens — see\nGetting ready.\n\n```bash\ngaia-cli                 # the flagship agent\ngaia-cli run gaia        # the same agent, by id\n```',
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 1. Splash",
        "The first frame is GAIA's logo over the wordmark and tagline, while the readiness\ngate spins up behind it — the launch never opens on a blank terminal:\n\n```\n  [ GAIA logo ]\n\nG A I A    Your local AI agent — by AMD\n\n  starting GAIA…\n```\n\nOn a terminal shorter than 28 rows or narrower than about 36 columns, the logo\nis dropped and the frame is just the wordmark and tagline on one line.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate",
        'For the flagship, three things are checked, in order, each depending on the one\nbefore it: is `gaiacpp` on this machine, is the local model server (Lemonade)\nreachable, and do the models **load**. The gate stops at the first failure — a\nmissing model server makes "do the models load" meaningless.\n\nAn all-green machine lands in chat without a keypress, naming the chat model on\nits way out. Because the last check loads the models, that takes a few seconds\nwhen they are already in memory and longer right after a reboot — time the first\nmessage would otherwise have spent.',
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › First run",
        "On a new machine nothing is broken yet — Lemonade and the models just are not\nthere. The gate shows that as numbered steps, not failures, and the first step\nis a question: where should chat run? It comes before any download, because the\nanswer decides what gets downloaded.\n\n```\n  Setting up GAIA                                                    step 1 of 3\n  ──────────────────────────────────────────────────────────────────────────────\n  Step 1 of 3 — where should chat run?\n  Change it any time: p on this screen, /provider in chat.\n\n> 1. Local\n     Private and free: nothing leaves this PC. Speed depends on this PC.\n     Downloads ~6 GB of models. Setup picks the model that fits this PC's\n     memory.\n\n2. Fireworks AI\n   Fast on any PC. Conversations are sent to Fireworks AI, and usage is\n   billed to your key.\n   Needs a Fireworks AI API key. Downloads under 1 GB.\n\n3. AMD LLM Gateway\n   Fast on any PC. Conversations are sent to your organisation's AMD LLM\n   Gateway.\n   Needs your gateway key (and its URL). Downloads under 1 GB.\n\n  ──────────────────────────────────────────────────────────────────────────────\n  ↑/↓ move · p all providers · enter choose · esc back to the steps\n```",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › First run",
        "Move with `↑`/`↓` (or press `1`–`3`) and press `Enter`. When Lemonade is already\ninstalled, the Local option names the model setup would download and whether it\nfits this PC's memory, by the same rule the provider panel uses. `esc` goes back\nto the list of steps, where the question is step 1 and `Enter` reopens it. If you\nchose a model on an earlier launch, or started with `--model` or\n`--use-claude`, the question is skipped.\n\nEvery choice still installs Lemonade next: it runs local models, and for a cloud\nprovider it routes the requests and computes the embeddings that document\nsearch and memory use.\n\n- **Local** — step 2 installs Lemonade, step 3 opens **Choose your models**,\n  and nothing downloads until you press `Enter` there.\n- **Fireworks AI** or **AMD LLM Gateway** — step 2 installs Lemonade. Step 3\n  opens that provider's key form; paste the key, pick a model, and setup\n  downloads only the embedding model. No local chat model is downloaded.\n\nWhen the AMD gateway can't be reached (no AMD network or VPN), its option is\ngreyed out and says \"No network available\". Connect, then press **r**.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › First run",
        "```\n  Setting up GAIA                                                    step 2 of 3\n  ──────────────────────────────────────────────────────────────────────────────\n    [ok]  GAIA agent          C:\\Users\\you\\.gaia\\bin\\gaiacpp.exe\n  > [ ]   Lemonade            Step 2 of 3 — install the local model server (~1 min)\n          Lemonade runs AI models on this machine and routes chat to the\n          provider you pick. Setup installs it privately for GAIA — nothing\n          system-wide.\n          enter start step 2\n    [ ]   Language model      Step 3 of 3 — download the models (~6 GB)\n  ──────────────────────────────────────────────────────────────────────────────\n  enter start step 2 · p AI provider · r re-check · d details · esc back\n```\n\nPress `Enter` and the step runs right there. The row it is working on shows it,\nand the line underneath says what is happening in words — never a log line.\nThe Lemonade step installs Lemonade and stops, downloading nothing — and so does\nevery retry of it, and the key on a Lemonade row that is installed but not\nrunning. `p` still opens the full provider panel at any point on the flagship agent, to pick a\nspecific model rather than the default.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Choose your models",
        "`Enter` on the last step opens the plan before anything downloads. The models,\nthe GPU memory, the download and the test are parts of that one step, so the\nheader keeps the checklist's count. Models are grouped by the job they do, and\neach row says its size still to download, whether GAIA verified it, whether it\nfits this PC's memory, and which one is recommended. The free space on the drive\nLemonade stores models on is underneath, and setup asks first when the download\nwould leave less than 10 GB there.\n\n```\n  Choose your models                                 step 3 of 3 · part 1 of 3\n  ────────────────────────────────────────────────────────────────────────────\n  Chat\n  > (•) Qwen4 35B A3B          Verified 37.1 GB   * recommended\n        Answers your chats and reads images. Needs about 41.6 GB of memory;\n        this PC has 48.0 GB for models.\n    ( ) Gemma 4 E4B            Verified 6.0 GB\n    ( ) gpt-oss 20B            Untested 12.1 GB\n    ( ) gpt-oss 120B           Untested 63.4 GB   [!] won't fit\n  Reading images\n  Handled by Qwen4 35B A3B · Nothing more to download\n    Choose a different vision model\n  Documents and memory\n    [x] EmbeddingGemma 300M    Verified 330 MB    * recommended\n  Optional extras (off by default)\n    [ ] Speech to text                  1.6 GB\n    [ ] Text to speech                  330 MB\n    [ ] Creating images                 6.5 GB",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Choose your models",
        "  Default chat: Qwen4 35B A3B\n  [ ] Keep trying if the connection drops (up to 2 minutes)  t\n  Download 37.4 GB · free on C: 200.0 GB · after 162.6 GB\n  Also downloads Model runtime, Python packages. Press v to see everything.\n  ────────────────────────────────────────────────────────────────────────────\n  a recommended · v everything · space choose · enter continue · esc back\n```\n\n**Verified** models passed GAIA's evaluations. **Untested** ones are used at your\nown risk: they may run, but tools, documents or images might not work well.\n**Experimental** marks Qwen4-35B-A3B-Loom. Setup never picks it for you because\nit may crash mid-chat. If chat stops, switch to Qwen4 35B A3B. The model picker\n(`/model`) lists the Loom build under **All models** on compatible machines.\nIf you chose **Use mine** with Lemonade 2026.52 or newer, install Loom on your\nserver first. Check `lemonade backends` for a compatible backend, run\n`lemonade backends install loom:hrx` if it lists that backend, then reopen `/model`.\n\nPicking a chat model updates the rest:\n\n- The model it replaces stops downloading, unless it is already on this PC.\n- A chat model that reads images needs no separate vision model. With any other\n  chat model, Gemma is picked for that job. **Choose a different vision model**\n  opens the others, and **Skip for now** leaves it off until you need it.\n- Gemma can't take image creation, so **Creating images** is unticked and stays\n  off with the reason on screen. Choose a larger chat model to use it.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Choose your models",
        "Optional extras are off by default. Tick one and setup downloads and tests it\nwith the rest.\n\n| Key | What it does |\n|---|---|\n| `space` | Choose the model under the cursor for its job, or tick a box. On a model already in Lemonade, make it the chat model |\n| `v` | List everything coming to this PC, with its size and where it comes from, before anything starts |\n| `c` | Choose the chat model from a list of the ones picked and the ones already in Lemonade (FLM/NPU models included) |\n| `l` | Show or hide the models already in Lemonade |\n| `a` | Back to the recommended set |\n| `t` | Keep trying for up to 2 minutes when the connection drops, instead of failing straight away (off until you turn it on) |\n| `d` | The raw facts behind the screen: memory, model drive, fit reasons |\n| `Enter` | Continue |\n| `Esc` | Back to the steps. Coming back finds the ticks and the chat model as you left them |\n\nUnticking never deletes a model. Every warning is a caveat with numbers, not a\nblock:",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Choose your models",
        "- **Won't fit:** `[!] Needs about 27.1 GB; this PC has 16.0 GB`. `Enter` asks\n  `Needs about 27.1 GB; this PC has 16.0 GB. y download anyway · n pick another`.\n- **Disk:** when the selection needs more than is free, the line says how much to\n  free and the one model to untick that would make it fit, and `Enter` becomes\n  `continue anyway`.\n- **Vision:** with a chat model that can't read images and no vision model, GAIA\n  can't read images or screenshots. It asks before downloading one.\n- **Fit unknown:** `[?] fit unknown` when GAIA can't judge the fit. If the PC's\n  memory is known but the model's need isn't, it says GAIA doesn't know how much\n  memory this model needs. If GAIA couldn't read the PC's memory, it says\n  GAIA couldn't read this PC's memory. It never shows a guessed number.\n\nThe one thing that stops `Enter` is no chat model at all with chat on this PC:\nthe screen says \"Pick at least one chat model, or choose a cloud provider in\nstep 1.\" A cloud provider downloads only the embedding model.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Choose your models",
        "On a PC with an integrated GPU (Strix Halo class), where a bigger GPU share would\nlet a model you ticked fit, or GAIA's default chat model for the PC (unticked\nat first because it doesn't fit yet), the next part is **Give the GPU more memory**: the split\nnow, a target in GB of GPU memory (`←`/`→`), and what it unlocks. It needs administrator rights and\na restart, and asks first (`n` is the default). Where GAIA can't change the\nsetting itself (Windows), `Enter` shows the exact steps in AMD Software and\nthe one value to enter there, as AMD Software shows it (`c` copies it), and\n\"I've done this\" re-reads the split instead of trusting it. `s` skips it.\n\nThen the download: one row per model, then everything else setup fetches, each\nwith its size and where it comes from. Models show real progress. The other\npieces report only their state, so they read Waiting, In progress, Ready, Failed\nor Already here.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Choose your models",
        "```\n  Downloading models                                 step 3 of 3 · part 2 of 3\n  ────────────────────────────────────────────────────────────────────────────\n  > [..] ⣟ Qwen4 35B A3B        ██████▎░░░░░░░░░░░  2.1/37.1 GB  149 MB/s  4 min\n    [ ]    EmbeddingGemma 300M  queued · 330 MB · From huggingface.co/google/…\n  Overall █▉░░░░░░░░░░░░░░░░░░░░░░░░░░░░░ 6% · 2.1/37.4 GB · about 4 min left\n  [ok] GAIA's model server  Ready · 7 MB · From github.com/lemonade-sdk/lemon…\n  [..] Model runtime        In progress · 141 MB · From github.com/ggml-org/l…\n  [ ]  Python packages      Waiting · Size shown when it starts · From pypi.o…\n  [ok] GAIA agent           Already here · Size shown when it starts · From h…\n  [x] Keep trying if the connection drops (up to 2 minutes)  t\n  Leaving this screen cancels the download. Finished models stay.\n  ────────────────────────────────────────────────────────────────────────────\n  t keep trying · d details · c cancel · esc back\n```",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Choose your models",
        "Each row names its state in words — queued, downloading, checking that it\nloads, ready, failed, cancelled, or downloaded but not checked yet (setup\nstopped before its load check; the model is kept, and `R` checks it). Speed and time left appear after 10 seconds of data\n(\"Estimating…\" before), and a download with no data for 15 seconds says so. `c`\nstops it (asking first once over 1 GB is in); finished models and partial files\nstay, and `r` on a stopped row (or `R` for all of them) resumes from where it\nstopped. A failed row says why — the\ndownload server couldn't be reached, the disk filled up (with how much to free), or the model\ndownloaded but didn't load — and `r` retries it. A model that didn't load is\ndeleted and downloaded again only after you confirm. Model names, sizes and\nthese sentences read the same as in the Agent UI. `Esc` leaves, which cancels the download.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Testing everything",
        "A download isn't proof it works, so the last part runs each job for real: the\nmodel server answers, the chat model loads and answers, the vision model names a\ntest image's colour, the embedder makes an embedding, each extra you ticked does\nits job, and GAIA answers one real chat on the model your chat will open on. Each\ntest shows as a row, and setup is ready only when the ones it needs have passed.\n\n```\n  Testing everything                                 step 3 of 3 · part 3 of 3\n  ────────────────────────────────────────────────────────────────────────────\n  Tests done: 2 of 2 ██████████████████████████████ 100%\n  [ok] Model server answers                                   Passed, 3 s\n  [!]  Chat: loads and answers · Qwen4 35B A3B                Failed\n        Lemonade answered 500: llama-server exited while loading the model.\n\n  Something didn't work, so GAIA isn't ready yet. Your downloads are safe.\n  Press x to download Qwen4 35B A3B again.\n  ────────────────────────────────────────────────────────────────────────────\n  m choose another model · x download again · r test again · esc back\n```\n\nA failed test shows its real error and holds the step: `r` tests again, `m` goes\nback to choose another model, and `x` replaces a broken model after you confirm,\nthen tests it. When the PC is short of free memory, the screen says so and offers\nno new copy, because one wouldn't help. An optional extra that fails doesn't hold\nsetup; the summary says which one and why.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Testing everything",
        "Once the tests pass, a summary names the chat, vision and documents models and\nanything left out; `Enter` starts GAIA.\n\nWhen every model is already on the PC, `Enter` reads **test and start**: nothing\ndownloads, and the tests still run before the summary (\"Everything is already on\nthis PC.\"). `m` on the summary reopens the choice.\n\nIf this PC already runs a Lemonade Server (v2026.44.1 or newer) on its default\nport, the Lemonade row offers it instead of step 1: press `f` to use it, or `g`\nto install GAIA's own (saved once GAIA's server is installed and running). Using yours keeps one server and one copy of each model\non the PC. A server that needs an API key shows the `gaia lemonade connect`\ncommand that saves the key. The choice is remembered. GAIA never changes your\nserver's setup: it doesn't register cloud providers or hand it keys, and the\n`/provider` panel uses a provider only if your server already has it. Setup\ndownloads only the models your server lacks. To switch\nback, run `gaia config set lemonade_mode gaia` once GAIA's server is installed.\nTo install it and switch, run `gaia init --gaia-lemonade`. If `LEMONADE_BASE_URL`\nselects a server in the terminal, unset it there first. See\nUse a Lemonade you already run.\n\nWhen setup finishes, the gate checks the models by **loading** them once — the\nchat model, and the embedding model that document search and memory use — and\nonly then says it is ready, naming the chat model and its size:\n\n```\n  Setup finished and the models load. Chat runs on Gemma-4-E4B-it-GGUF (5.6 GB,\n  on this machine). Press enter to start GAIA.\n```",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › When something is actually broken",
        "A real failure is marked `[!]` and says what to do. For example, a model that\ndownloaded but will not load:\n\n```\n  > [!]   Language model      user.embeddinggemma-300m-GGUF will not load\n          It is downloaded, but the model server could not start it, so\n          document search and memory will not work. Chat still does.\n          Restart GAIA's model server, then press r — it starts again with\n          current settings. If it still fails, attach the output of\n          `gaia diagnostics` to a bug report.\n          run:    gaia daemon restart\n          look:   https://github.com/amd/gaia/issues\n```\n\nAn embedding model that will not load does not stop the launch — `Enter` starts\nGAIA without document search and memory. A chat model that will not load does.\n\nIf `gaiacpp` is missing, use the download action when offered or run\n`gaia agent-program download` and restart the terminal UI.\n\nThis row has no `f`: the TUI cannot install its own agent binary, so it names\nthe installer instead of offering a key that would not work.\n\nA daemon-supervised sidecar agent goes through the same three screens, but its\ngate has more rows: background service, sidecar, Lemonade, and model. The\nflagship is one of these once `gaia init` has installed it.\n\nIf the background service does not list the agent at all, the sidecar row names\n`gaia daemon restart`. The service reads its agent list only when it starts, so\none started by an older GAIA does not see an agent installed since — the remedy\nalso names the install command (`gaia init` for the flagship) in case it is missing.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › When something is actually broken",
        "When the background service or the agent is simply not running — the usual\nstate after a reboot — the gate starts it itself and shows `starting…` on that\nrow, so the launch needs no keypress. A start that fails keeps the row's error\nand remedy, and `f` tries again. The gate starts nothing on its own when the\nservice's port answers as something else, or when `LEMONADE_BASE_URL` points at\nanother machine; those rows wait for `f`.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Markers",
        "| Marker | Meaning |\n|---|---|\n| `[ok]` | Checked and working |\n| `[!]` | Checked and failed |\n| `[?]` | Tried, but couldn't establish an answer either way — not a pass |\n| `[ ]` | Not checked yet (waiting on the row above), or a first-run step setup has not done yet |\n| `[..]` | Checking now, or setup is working on this row |\n\nThe marker and the words carry the state on their own, so the screen reads the same\non a monochrome terminal or piped to a file.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 2. The readiness gate › Keys",
        '| Key | What it does |\n|---|---|\n| `f` | Apply the focused row\'s fix — shown only when that row has one (e.g. downloading the models) |\n| `r` | Re-check everything |\n| `d` | Toggle the raw answer the check got — paste this into a bug report |\n| `↑` / `↓` (or `k` / `j`) | Move between rows |\n| `Enter` | On a first-run step, start it. Otherwise continue anyway — offered only when nothing is outright broken |\n| `Esc` | **Quit.** There is no screen behind the gate to go back to — the footer still shows this key as "back" |\n| `Ctrl+C` | Quit |\n\n`Enter` is not offered while a row is failing outright. Press it anyway and the\nscreen names the blocker rather than starting a chat that cannot talk. It *is*\noffered when a row is merely unverified (`[?]`) — nothing there says anything is\nbroken.',
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Getting ready",
        "On a local model, the flagship's first answer used to pay for starting the\nagent, loading the model and reading its ~10K-token instructions while you\nwatched a spinner. That now happens before the chat opens, with each step\nnamed:\n\n```\n  Getting GAIA ready\n\n✓ Starting the agent\n✓ Tidying memory\n✓ Indexing tools\n⣾ Loading Gemma-4-E4B-it-GGUF and reading its instructions  0:05\n\n  This happens once per session, so your first answer starts right away.\n  Type now — it's sent the moment GAIA is ready · Esc to show the chat\n```\n\nAnything you type meanwhile waits and is sent the moment GAIA is ready. `Esc`\nshows the chat without stopping the warm-up. A remote model (Fireworks, the AMD\ngateway, Claude) has nothing to load, so the stage ends as soon as the agent\nhas started. A launch with `--query` skips it, because the question pays for\nthe same work.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 3. Chat",
        "Once the gate clears, GAIA starts the agent and drops you into the conversation:\n\n```\nGAIA │ agent gaia v0.2.0 │ Local · Gemma-4-E4B-it-GGUF\n────────────────────────────────────────────────────────────────────────────────\nWelcome to GAIA\nConnected to: agent gaia v0.2.0 (GAIA core 0.25.0)\n\nTry one: Tab to select, Enter to run\n  1  Today's tech news in brief\n  2  Research a topic, with sources\n  3  What fills up this folder\n  4  Book recommendations\n\nAsk a question, or type /help for what else this can do.\n────────────────────────────────────────────────────────────────────────────────\n┃ Ask anything... (Enter to send, Ctrl+C to quit)\n  ● agent gaia connected                ⏵⏵ accept edits (shift+tab) · Ctrl+C quit\n```\n\nThe first screen suggests up to four things to try, one per skill the agent\nhas that works without further setup (no file, link or connected account needed\nfirst). With an empty composer, press Tab to select a suggestion, then Enter\nto send it. Tab cycles through the list; Esc or typing returns to the composer.\nDigits are always text. On a local model the list moves into the line that says\nthe model is ready and remains selectable until your first message. The list\ncomes from the skills the agent reports when it starts, built-in ones included,\nso it costs no model call.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 3. Chat",
        "The `agent <id>` segment is always the stable id, lowercased — the same string\n`--agent <id>` takes, so you can read it straight off the header and pass it back.\nThe version beside it is the one the running agent reports about itself, and the\nwelcome line adds the GAIA core it runs on. An agent too old to report a\nversion gets no number at all rather than one read from an install record, which\ncan name a different build than the one answering.\nOn a narrow terminal this segment is the first thing to give way, never the model\nchip next to it.\n\nThe model chip says where chat runs, **Local** or **Cloud**, then names the chat\nmodel (a cloud model with its provider, `Cloud · Fireworks AI · glm-5p3-flash`). It\ndoes so from the moment the chat opens, local included: the one the startup check loaded, until the agent reports the model it\nactually runs. The model you last picked is restored on the next launch, and the\nstatus bar says `restoring <model>…` until it is; if it can't be, the chat says\nso in one line and opens the provider picker. See\nYour model is remembered.\n\nOnce setup has installed the flagship as a hub package, the TUI reaches it through\nthe background service. `/model` and `/provider` work the same there: the switch\nis checked against the models Lemonade serves, the header names the new model, and\nyour next message runs on it. It is remembered once that message completes; if the\nagent refuses the model, the previous one comes back. Neither command is ever sent\nto the agent as a question. An agent too old to switch models mid-chat says so and\nnames the update command.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 3. Chat",
        "The first start after an update to a final release opens with a short note in the\nchat:\n\n```\nUpdated to v0.28.0 — here's what's new\n• Choose Local or Cloud instead of a model\n• Ask GAIA how to use GAIA\nFull notes: https://amd-gaia.ai/docs/releases/v0.28.0\n```\n\nIt shows once. An update that skipped releases lists each of them under its version,\nnewest first, up to three, and links the rest. A release candidate, a development\nbuild, a fresh install and going back to an older version show nothing. The note is a\nline in the conversation, not a prompt: it never takes the keyboard, and `/clear`\nremoves it. The terminal app and the desktop app share one\nrecord in `~/.gaia/whats_new.json`, so whichever starts first after an update shows the\nlist and the other doesn't repeat it. If the list built into the binary can't be read,\nthe note still names the version and links its notes, and the reason goes to the TUI's\nlog.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 3. Chat",
        "| Key | What it does |\n|---|---|\n| `Enter` | Send message. Mid-answer it goes to the turn already running — see below |\n| `Alt+Enter`, `Ctrl+J` | New line in the composer |\n| `Ctrl+Backspace`, `Alt+Backspace`, `Ctrl+W` | Delete the word before the cursor. A terminal that sends `^H` for plain Backspace (PuTTY's \"Control-H\" setting, `stty erase ^H`) deletes a word with Backspace too; set it to send `DEL` |\n| `Ctrl+Delete`, `Alt+Delete`, `Alt+D` | Delete the word after the cursor |\n| `Esc` | Idle: clear the composer. Streaming: stop the turn; the agent keeps its session. Press again to stop at once — an agent the TUI runs itself is then restarted without its loaded skills or grants |\n| `Ctrl+C` | Quit |\n| `Shift+Tab` | Change the permission mode: ask → accept edits → workspace → full access — see When the agent asks first |\n| `↑` / `↓`, `PgUp` / `PgDn` | Scroll the conversation one line / one page |\n| `Home` / `End` | Jump to the top / bottom, if the composer is empty |\n| Drag and drop a file or folder | Its path lands in the composer, quoted by your terminal if it has spaces |\n| `Ctrl+V` | Paste — text, or a clipboard **image** (a screenshot), which is saved to a temp file and its path inserted |\n| `Ctrl+Y` | Copy the whole answer |\n| `Ctrl+B` | Copy the last code block in the answer |\n| `Ctrl+O` | Show every step in full — each call's command or code, its timing, its full outcome, the turn's metrics — or fold it back to one bullet per step |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › 3. Chat",
        "| `Ctrl+F` | Open the newest file a turn created: a document (spreadsheets, documents, decks, PDFs, text, images) or a generated image or audio file. Unavailable over SSH; use the displayed path on the remote machine instead |\n| `Ctrl+G` | Reveal the newest generated image or audio file in its folder. Like `Ctrl+F`, this is unavailable over SSH |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Reading a turn",
        "Each thing the agent does is one bullet that says what it did, in plain words.\nThe command or code behind it is one dim line underneath at most, and `Ctrl+O`\nshows all of it. One line at the bottom says what is happening right now, how\nlong the turn has taken, and moves while it works:\n\n```\n  ● I'll read each contract first, then build the register.\n  ● Read 4 files · 17s\n    └ msa_acme.docx, nda_beta.docx, sow_gamma.docx, … 1 more\n  ● Extract clause terms into a table · 4.0s\n    └ Run a 6-line Python script\n    └ error: KeyError: 'Term'\n\n  ⣟ Install the spreadsheet library… (2m 4s)\n```\n\nWhen it finishes, the files it made are listed under the answer, with a look\ninside each one, and one line sums the turn up:\n\n```\n  Eight contracts reviewed. Three carry uncapped liability; …\n\n  Created\n    contract_review.xlsx  18 KB · 3 sheets: Register (9 rows), Clauses (65 rows), Summary\n    summary.md            1 KB · 212 words\n  ✓ Read 4 files · ran 1 Python script · 43s · ↓ 9.8k tokens\n```",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Reading a turn",
        "- **What a bullet says** comes from, best first: a description the model wrote\n  with the call, the goal the agent announced before it, then a summary built\n  from the call itself (`Run a 42-line Python script that reads 3 spreadsheets`,\n  `Search the web for 'FDIC Q2 2026'`). Placeholder text such as a plan's\n  \"Following the plan to …\" headline is never shown.\n- **The dot** is green when a step is done, grey while it is in progress, and red\n  only for a failure that ended the work. The words say the same thing, so\n  nothing depends on colour.\n- **A failed step** keeps its reason under it, remedy included. While the turn\n  is still running it reads `error` and stays calm, since the agent may fix it\n  and try again. Once a later run of the same file or the same command\n  succeeds, it is one calm line that reads `error, retried`. The same command\n  means every command in a `&&`, `||` or `;` chain, in the same folder, with the\n  same arguments; added switches like `--user` and the right side of a pipe\n  don't count. A step with no file or command to match, such as a web fetch or\n  a query, is never marked retried. A failure nothing recovered turns red and\n  reads `✗ failed` when the turn ends.\n- **Writes and edits** show a compact diff: line numbers, `+` and `-`, the code\n  in colour, cut with `… N more lines`.\n- **Paths** are shown relative to the folder you started GAIA in, or under `~`;\n  a path that is still long keeps its end. The agent works in that folder too:\n  a file you name without a full path, such as `note.txt` or `src/app.py`, is",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Reading a turn",
        "  read from and saved to that folder, and the\n  project map is of the project that folder is in.\n- **The folder you started GAIA in is the chat's folder**, the same as\n  `gaia -p`: GAIA looks there first and reads files in it, and in the folders\n  under it, without asking. A file anywhere else asks first, and saying yes\n  lets GAIA use that file for the rest of the chat. Started from your home\n  folder or a drive root, that is everything under it, so start GAIA in the\n  folder you are working in.\n- **A confirmation** asks once, in the prompt pinned above the composer. A plain\n  yes adds nothing to the step; `denied`, a timeout, or an \"always\" grant stays\n  on it.\n- **Work handed to helpers** is one step. When the agent splits a job into\n  several read-only tasks, the status line counts them off as they end:\n  `Handing 4 tasks to helpers · 2 of 4 done`, then `, 1 failed` once one has.\n  When they are all back, the line under the step says how it went:\n  `3 of 4 helpers finished, 1 failed.` That line is amber when some helpers\n  failed or stopped short but others answered, and the step reads `failed` in\n  red only when none did. `Ctrl+O` lists each helper under it — `✓` finished,\n  `~` stopped short, `✗` failed — with its task and the first line of what it\n  found, or why it stopped.\n- **A long turn** folds its middle once it has more than eight steps:\n  `… 23 more actions · Ctrl+O to expand`.\n- **Where the turn ran** is the quiet line under the summary of any turn that\n  used tools: `ran on this PC`, or the cloud provider's name when the model runs",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Reading a turn",
        "  remotely, then what went online — `read 3 pages from nps.gov and 1 more site\n  · 1 document`. An answer that used no tools gets nothing added.\n- **Sources** lists the web pages and documents an answer drew on, each a link\n  your terminal can open. If every web search and page fetch failed, a `[!]`\n  line says the answer could not get live data, so it is not mistaken for a\n  sourced one.\n- **A plan** the agent makes shows as a checklist right above the running step:\n  `✓` done, `▸` running, `○` still to do, with `Plan · 1 of 3 done` on top. It\n  updates in place as the agent moves through it, and a new plan replaces the\n  old one rather than adding a second list. A long plan keeps the running step\n  in view and folds the rest into `… N more`.\n- **Each file in the Created list is a link.** In a terminal that supports them\n  (Windows Terminal, iTerm2, WezTerm, kitty), clicking one opens the file.\n  `Ctrl+F` opens the newest one from the keyboard.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "You can keep typing through an answer — the composer stays live while text\nstreams and while tools run. Press `Enter` and the message goes to the turn\n*already running*: the agent picks it up at its next step and answers it\nalongside what it was doing, instead of you waiting out a five-minute task to\nask a one-line follow-up. Nothing is interrupted and no second turn starts.\n\nThe row under the composer says which of two things `Enter` will do, because\nthey are not the same:\n\n| Row | Meaning |\n|---|---|\n| `⏎ sends to the running turn` | The agent takes it now |\n| `⏎ queues` | It goes out when this turn ends — a slash command, or an agent too old for mid-turn input |\n| `⏎ sending · …` | In flight; it appears in the conversation once the agent has it |\n\nYour message only enters the transcript once the agent actually received it. If\ndelivery fails you are told why, and the text goes back to the queue (or to the\ncomposer, if the turn has already ended) rather than disappearing.\n\nA message can be as long as you like: the composer never cuts it. Text the model\nhas no room for is still limited by the model's context window.\n\nIf the agent stops unexpectedly, what it had written stays in the conversation\nand your next message starts it again, without the earlier messages. The error\nnames a log, `agent-exit.log`, with the last lines the agent wrote;\nattach it to a bug report.\n\nMid-turn messages need agent contract 2.15 or newer. On an older one `Enter`\nqueues as before, and the TUI says so with the command to update.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "By default the mouse belongs to your terminal, so you drag to select text and\ncopy and paste with your terminal's own keys (`Ctrl+Shift+C` / `Ctrl+Shift+V`,\n`Cmd+C` / `Cmd+V`, or right-click). The wheel still scrolls the conversation:\nGAIA turns on your terminal's alternate scroll mode, which sends each wheel tick\nas `↑` / `↓`. Your terminal's selection only covers what is on screen, though:\ndragging past the top or bottom of the conversation doesn't scroll it. To select\nsomething longer, press `Ctrl+T` to hand the mouse to GAIA, or copy without the\nmouse at all with `Ctrl+Y`, `/copy` or `/copy all`. The status bar shows the\n`Ctrl+T` hint either way.\n\nFor a multi-line draft, use a terminal that supports **bracketed paste**, such\nas Windows Terminal. GAIA keeps the lines together until you press `Enter`.\nIf the terminal sends plain keystrokes, each line break can send a message.\nIn that case, remove the terminal's binding for `Ctrl+V` so GAIA can read\nthe clipboard directly.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| Mouse | What it does |\n|---|---|\n| Wheel | Scrolls the conversation |\n| Drag | Selects text, for your terminal's own copy |\n| `Ctrl+T` | Hands the mouse to GAIA (the rows below). `Ctrl+T` again gives it back to your terminal |\n| Drag, after `Ctrl+T` | Selects inside GAIA. Drag past the top or bottom edge and the conversation scrolls, extending the selection. Releasing copies it as plain text: no `▶ You:` label, padding, borders or timings, and a message selected end to end is copied as its original markdown, so code blocks come out exactly. `Enter` copies it again, `Esc` clears it |\n| `Shift`+click, after `Ctrl+T` | Extends the selection to the click and copies it, in terminals that pass `Shift`+click to the app. Some, Windows Terminal among them, keep it for their own selection instead |\n| Click / double-click, after `Ctrl+T` | A printed `http(s)` link opens in your browser; a double-click copies the whole message. Printed links are also real terminal hyperlinks, so terminals that support them (iTerm2, WezTerm, kitty, Windows Terminal, GNOME Terminal, foot, recent Alacritty) open them with their own gesture either way |\n| Hover / click, on a `/` palette row or a question's options | Hover (or click) selects the row; clicking the already-selected row runs or answers it, same as `Enter`. Click outside the palette to close it. The palette takes the mouse only while it is open |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| Command | What it does |\n|---|---|\n| `/help` | Show the shortcut overlay (scrolls with `↑`/`↓`/`PgUp`/`PgDn` if it doesn't fit) |\n| `/clear` | Clear the conversation, and forget every \"always\" you answered in it |\n| `/setup` | Re-run first-time setup for the flagship agent: choose the models, download them, then test them |\n| `/models` | The models on this PC: tick one to download it, untick to stop using it, `x` removes one (it asks first), `c` picks the chat model, `a` applies. Downloads keep going when you close it, and the status line shows `downloading 38%` |\n| `/gpu` | Give the GPU more memory so bigger models fit. Offered only on a PC with an integrated GPU |\n| `/memory` | See what the agent has stored about you — read-only, `Esc` to dismiss |\n| `/mode` | Switch where chat runs: `/mode local` or `/mode cloud`. Each mode remembers its own chat model, and switching runs that model through `/model`. Bare `/mode` lists both modes and the model each uses. Cloud moves chat—and reading images when the selected cloud model can read them: it carries the `vision` label in the model catalog or, for a provider you added, the provider's own model list says it accepts images (unless a local `vision_model` is pinned); other cloud models still read images locally, and speech, image creation and documents stay on this PC. The Agent UI's Local/Cloud switch saves the same choice, so the two stay in step. See Choose where GAIA runs |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| `/sampling` | Show the current local model's settings. Use `/sampling levels` to check the loaded model's thinking options. Try `/sampling temperature 0.7`, `/sampling top_p 0.9`, `/sampling top_k 20`, `/sampling min_p 0.05`, `/sampling repeat_penalty 1.1` or `/sampling thinking off`. Thinking accepts on, off or a level the model supports. Use `auto` for a single default or `/sampling reset` for all six. Choices persist across restarts and are shared with Settings → Models and gaiacpp. |\n| `/model` | Switch the flagship agent's live model with `/model <id>`. Bare `/model` lists what you can switch to; it opens the provider picker, which shows only tested models |\n| `/skills` | List installed skills. `/skills add <link>` shows what a GitHub repo, skills.sh page or `.zip` holds and what each skill may do, with a security warning; `/skills add <link> confirm` adds that version (a `confirm` with no preview previews first) (`--allow-code` to include skills that ship scripts). In the default session, where the agent runs behind GAIA's background service, `/skills` lists the skills the chat can run and cannot add one yet: add it in the Agent UI under Settings › Abilities › Skills, then type `/skills` again to see it |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| `/research <topic>` | Research a topic: GAIA searches the web, reads the sources and writes a report that cites each page it read. `/research-report <topic>` does the same. Bare `/research` switches research mode on, so every message is researched until you type `/research` again or `/clear` (a `/<skill>` command for an installed skill still runs that skill); the header shows `research` while it is on. A message you type while GAIA is still answering steers that answer and is not researched on its own. See Deep research |\n| `/provider` | Choose where chat runs — Local, Fireworks AI, or the AMD LLM Gateway — and set its key. Under Local, **Ctrl+A** adds a model from a Hugging Face link. With Local only on, connecting a cloud provider is refused. See AI providers |\n| `/gateway` | Connect the AMD LLM Gateway and pick which of its models GAIA uses. See LLM gateway |\n| `/slack` | Connect this agent to Slack, or show the connection's status. See Slack |\n| `/automations` | List the reminders, summaries, alerts and triggers GAIA runs on its own, numbered. `/automations pause 2`, `resume 2` or `remove 2` changes one; a name works too. See Automations |\n| `/connectors` | List your connected apps (Gmail, Slack, GitHub…). A connector with several accounts lists each one, marking the default and any whose sign-in expired. Also a clickable entry in the status bar. See Connectors |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| `/connectors personalize <id>` | Optional: let GAIA read a connected app's recent activity, save what it learns to memory, and suggest automations. Told only to read; creates no schedules. GAIA keeps access to the app afterwards |\n| `/connectors revoke <id>` | Turn off GAIA's access to a tool-server connector (Slack, Notion…) or an MCP server you added yourself, such as the access Personalize leaves on. Google and Microsoft access comes with signing in, so use `/connectors remove` for those |\n| `/connectors allow <id>` | Let GAIA use a connected tool server that `/connectors` shows as off for GAIA. It takes effect with your next message |\n| `/connectors remove <id> [address]` | Sign a Google or Microsoft account out of GAIA. With several accounts connected, name the one to remove, or GAIA lists them |\n| `/connectors add <id>` | Sign another Google or Microsoft account in beside the ones already connected. Your browser opens the provider's account picker; GAIA waits up to 15 minutes |\n| `/connectors reconnect <id> <address>` | Sign an account in again after its sign-in expired. `/connectors` marks expired accounts |\n| `/connectors default <id> <address>` | Choose the account GAIA uses when you don't name one |\n| `/full-access` | Explain full access; `/full-access confirm` then turns it on for this session (off by default) |\n| `/full-access off` | Turn full access off for this session |\n| `/full-access always` | Keep it on for every future session (writes `full_access` to `~/.gaia/config.json`) |\n| `/full-access never` | Stop it coming back on future launches |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| `/trust` | Let GAIA use this project's instructions and skills, as with `gaia trust add`. If `ask_mode` is on, GAIA still asks before edits. |\n| `/workspace` | Turn workspace mode on for this session: allow eligible edits in the folder you started GAIA in |\n| `/workspace off` | Turn it off for this session |\n| `/workspace always` | Trust this folder: every launch here starts in workspace mode (saved as `workspace_folders` in `~/.gaia/config.json`). Also turns it on now |\n| `/workspace never` | Stop trusting this folder. This session keeps the mode until `/workspace off` |\n| `/image` | Show the model, size and steps GAIA creates images with, and the image models this Lemonade has, each with its sizes. `/image model Z-Image-Turbo`, `/image size 1280x720` (or `auto`) and `/image steps 12` (or `auto`) change them; saved to `~/.gaia/config.json`, shared with the Agent UI. A created image prints as a link; `/image open` opens the latest in the PC's image viewer. Flagship only |\n| `/read-aloud` | Read the last reply aloud through Lemonade's voice model, played by the PC's own player. Run it again, or `/read-aloud stop`, to stop. Works while the agent is still answering. To turn a whole document into an MP3, type its path and ask (Dictate a Document); the audio card appears here and `Ctrl+F` plays it. Not offered on macOS yet: it says why instead of reading |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| `/voice` | Show the read-aloud voice, speed and auto-read, and list the voices (American or British English, female or male). `/voice bm_george` picks one, `/voice speed 125` sets the speed in percent (50–200), `/voice auto on` reads each finished reply (refused on macOS, where read aloud isn't offered yet). Saved to `~/.gaia/config.json`, shared with the Agent UI |\n| `/cost` | What this session has spent — time, steps, tool calls, tokens, dollars |\n| `/context` | How full the model's context is, split into instructions, tool definitions, conversation, files and pages, and other tool calls and results |\n| `/cost help` | Where the rates come from, and how to set your own |\n| `/copy` | Pick any message with `↑` / `↓` and copy it with `Enter` (`Esc` cancels) |\n| `/copy all` | Copy the whole conversation as markdown |\n| `/agent` | Show the native agent program |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| `/features` | Show how much of GAIA runs, with a line on each part and what turning it off saves. `/features light`, `balanced` or `full` picks a mode, `/features off web` (or `on`) switches one part, `/features reset` goes back to the mode as shipped, and `/features auto` lets GAIA choose for this PC: Light with 16 GB of memory or less, Balanced up to 32 GB and Full above that; Light up to 32 GB when the chat model is Qwen3.5 2B; and never below Balanced while chat runs on a cloud model. When an earlier launch ran Full and Automatic now picks Light or Balanced, the chat shows a one-time notice and names what is off. A first launch on Light or Balanced has no notice; `/features` shows which parts are off. Any `/features` change also counts as seen. With image reading off, a chat model that has a text-only build runs it (about 1 GB less memory), including one you pick with `/model`; any other model keeps its build and only stops reading images. A change restarts the agent, or, when the GAIA daemon runs it, takes effect after `gaia daemon restart`. `/features full` also repairs saved features that cannot be read. Shared with the Agent UI's Settings › Abilities › Features — see Features |\n| `/retention` | Show how long chats are kept. `/retention 30` deletes sessions with no activity in 30 days (1–3650), now and at each start; `/retention off` keeps everything, the default. A session open in another window is kept, and files are overwritten before they are removed. Shared with the Agent UI's Settings › Safety and privacy › Privacy and `gaia config set chat_retention_days` |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › Saying something while the agent is still working",
        "| `/agents` | List agents installed on this machine and switch to one, without quitting |\n| `/developer` | Configure developer mode and restart to apply changes. Engineering tools need Fireworks, web access and a configured Python helper. |\n| `/update` | Check for a newer GAIA. `/update now` installs the newest, `/update v0.28.0` installs and pins that exact one, `/update back` returns to the version before the last update, `/update auto on` installs new releases when you quit (off by default), `/update rc on` offers release candidates too. See Updating GAIA |\n| `/sessions` | Reopen a past session — see Reopening a session |\n| `/sessions all` | The same list with eval and scheduled runs included |\n| `/quit` | Quit, like `Ctrl+C`. `/exit` does the same |\n| `/<skill-name>` | Run an installed skill, as in Claude Code: at the start, on the rest of the line (`/pdf turn notes.md into a report`), or named later in it (`turn notes.md into a report with /pdf`). The palette lists your skills after the commands above. See Skills |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › How full the context is",
        "When the agent reports context use, the status bar shows how full the model's\ncontext window is, for example `ctx 41%`. At 80% or more, the meter adds\n`nearly full` and takes priority over scroll hints. `/context` shows the\nbreakdown.\n\nBy default, GAIA summarizes the oldest turns as the space for chat history\nfills up. This can happen before the meter reaches 100% because GAIA also\nneeds room for the reply. A notice such as “Summarized 6 earlier turns”\nmeans the model now reads a short summary alongside recent messages.\nThe original messages stay in the transcript.\n\nTo turn summaries off, run `gaia config set history_compaction false` in\nyour shell. Use `true` to turn them back on. The environment variable\n`GAIA_HISTORY_COMPACTION` (`on` or `off`) overrides this setting.\n\nIf summaries are off, the window is too small or a summary fails, older\nturns can leave the model's view without a summary. Repeat any details\nthe model still needs.\n\nIf the agent reports which turns are at risk, a warning like this appears\nunder the answer. It repeats only when the list grows.\n\n```\n  [!] Context is nearly full: the next messages push the oldest 2 turns, from \"Review the 8\n  contracts in ./contracts and build…\" out of the model's view. It stays saved, and GAIA can\n  recall it if you ask.\n```",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › How full the context is",
        "Commands the current agent can't run drop out of `/help` and the `/` palette on\ntheir own — `/mode`, `/model`, `/sampling`, `/skills`, `/research`, `/setup`, `/models`, `/gpu`, `/provider` and `/agent` are flagship-only (`/gpu` only on an integrated-GPU PC), and `/memory`\nneeds a peer new enough to serve it (see the memory guide).\n`/agents` is always available.\n\nNative sessions support `/sessions`, `--resume` and `/skills`.\nOn `gaiacpp`, `/context` and the status-bar meter show only what was counted:\nby the provider for an online model, by Lemonade for a local one. They fill\nafter the first counted model call, and stay empty on another local model server.\n\nWith the GAIA agent, a line that starts with `/` and one word is read as a command and is\nnever sent to the model. If it is not a command or an installed skill, the answer\nis `Unknown command /name; /help lists commands`. The word may hold letters,\ndigits, `-` and `_`, in any case, so `/Help` runs `/help`. A path such as\n`/etc/hosts` or `/Users/me/notes.txt summarise this` has a second `/` and is sent\nas a message. A single-folder path on its own (`/tmp`) looks like a command: start\nthe message with another word (`look at /tmp`) to send it.\n\nSelecting a different agent from `/agents` reconnects in place and re-runs the\nreadiness gate for it; the transcript stays on screen with a divider noting the\nswitch, but the new agent never sees the conversation above that line. Backing\nout of the picker (`Esc`) returns to the chat you were already in — it does not\nquit the TUI.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › How full the context is",
        "Typing `/` as the first character of an empty composer opens a palette listing every\ncommand above with a one-line description, so there's no need to already know them or\nopen `/help` first:\n\n```\n         ╭────────────────────────────────────────────────────────────╮\n         │  Slash Commands                                            │\n         │  ────────────────────────────────────────────────────────  │\n         │  /mo▏                                                      │\n         │                                                            │\n         │  ▸ /model   Switch the model this session runs on (gaia …  │\n         ╰────────────────────────────────────────────────────────────╯\n```\n\nInstalled skills follow the commands, one `/<skill-name>` row each; when the list is\ntaller than the window it scrolls to keep the selection in view. Picking a skill row\nruns it with no request, and the agent asks what it needs; to give the request up\nfront, type the name, a space, then the request. The rows are the skills the agent\nitself reports, built-in ones included, on a local or a cloud model alike; `/skills`\nreads the list again.\n\nKeep typing to narrow the list (`/mo` above narrows to `/model`), `↑`/`↓` to move the\nselection, `Enter` to run it, `Esc` to close the palette without touching the composer\nor cancelling a running turn. A `/` typed mid-sentence is just a slash — the palette\nonly opens on an otherwise-empty line.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › How full the context is",
        'The mouse works the same list: hovering a row moves the selection there, and\nclicking the row that is already selected runs it — the common case, since hovering\nalready selects before you click. Clicking outside the box closes the palette, same\nas `Esc`. None of this needs a mouse: every path above is reachable from the keyboard\nalone.\n\nWhen an agent asks a follow-up question mid-turn — "Gmail or Outlook?", say — its\noptions are the same: `↑`/`↓` (or `Tab`) to move between them, a number key to pick\none directly, `Enter` to answer, and the mouse works identically to the palette above.\n`Esc` cancels the turn rather than the question, since abandoning it is the only way\nout once it is up.',
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first",
        "In `accept edits`, GAIA can save ordinary files in your starting folder without\nasking. It still asks about shell commands, Python and protected files. Switch to\n`ask` with `Shift+Tab` to review each write. See Permission modes\nfor when a session starts in `ask`.\n\nThe prompt shows the command once, labelled by what it does:\n\n```\n RUNS CODE  Run this command?\n python -m pytest -q tests/ 2>&1\n in ~/AppData/…/newuser/proj\n Can run any code, with your permissions.\n mode: ask · shift+tab to change · expires in 10 minutes\n y once · a always: pytest (this session) · n/esc deny\n```\n\n| Label | Means |\n|---|---|\n| `READ` | Only looks — `ls`, `git status`, `gh issue list` |\n| `WRITE` | Creates or changes files or repository state — `mkdir`, `git commit`, a file edit |\n| `RUNS CODE` | Runs code GAIA can't see into — tests, scripts, a program it doesn't know |\n| `DESTRUCTIVE` | Deletes or discards, and may not be reversible — `rm`, `git reset --hard`, `git push --force` |\n\nPaths are shown relative to the folder you started GAIA in, a leading `cd` moves\nto its own `in …` line, and a long command keeps its start and its end with the\nmiddle marked as cut. The `in …` line also appears when an earlier `cd` left the\nsession in another folder. A `WRITE` or `RUNS CODE` command gets one plain line\nsaying what it can do.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first",
        "A command GAIA doesn't run unasked — `python script.py`, `git commit`, `npm test`\nwith no skill loaded for it — gets this prompt rather than an error. `a` covers\nthat one command family (`git commit`, `python (any script)`) for the session and\nnothing wider, until `/clear` starts the conversation over or `/sessions`\nreopens another one. If you deny it, the agent is told that this one command is off:\nit must not run it through another tool or script, and it carries on with the\nrest of the task by other means and says what it could not do.\n\nThe native agent asks for one-time approval\n(`y` or `n`) for some commands that expose credentials or make high-impact\nchanges. Examples include `gh auth token`, `git credential`, PowerShell\npassed as text, `$(…)`, `gh alias`, `git -c`,\na Git configuration that runs a program, `gh api` writes and `git push`.\nThe `github-triage` skill blocks unbounded writes and commands such as\n`gh pr merge` and `gh issue close` while loaded. Routine commands such as\n`git fetch`, `git pull` and `gh pr checkout` keep the `a` option.\n\nThe prompt shows the exact line. When GAIA can't check what the command does, a\nline under it says so. The agent also can't wait on a command that is asked about\nevery time, since a wait runs it over and over.\n\n```\n WRITE  Run this command?\n git push\n in ~/work/proj\n Sends your commits to the remote repository.\n y once · n/esc deny\n```",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first",
        "In `ask`, GAIA asks before running a command to delete a file in your\nworking folder. Check the file name, then press `y` to run the command\nonce or `n` to deny it. If you choose `a` for a plain `rm` command, later\n`rm` commands in the same scope can delete other files without asking again\nin this session. A line combining a delete with another command has no `a`\noption.\n\nGAIA handles sensitive files differently.\nIt keeps key and token files closed. In a recognized settings file such as `.env`,\nGAIA can list the setting names without showing the values. Listing names does\nnot require an approval card. You can still ask GAIA to change or add a setting.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first",
        "| Key | What it does |\n|---|---|\n| `y` | Run it this once |\n| `a`, then `Enter` | Run it, and stop asking about that kind of command for the rest of the session. `a` highlights the choice and `Enter` confirms it; `Backspace` takes the highlight back. The prompt names exactly what `a` covers: `pytest (runs the test code it finds)` covers every spelling of a test run (`python -m pytest`, `cd proj && pytest 2>&1 \\| tail`), never a different program. A command that runs code it does not show says so — `make (runs the Makefile's commands)`, `pip install (runs the package's setup code)`, `python -m explore (runs that Python module)`. Choosing `a` for Python code covers later Python code in this session, including `python -c` and scripts in files. Anything that runs code from the agent's own scratch folder never offers `a`: a script there, a shell command run there or naming a path there, or a script handed one. Writing there never asks, so each run is answered on its own. |\n| `c`, then `Enter` | When the prompt offers it, allow changes to files in the named folder for this session. Files outside the chat still need permission to open. |\n| `n` / `Esc` | Don't run it. The agent is told you said no |\n| `Tab`, then `Enter` | Move through the choices and confirm the highlighted one, without a letter |",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first",
        "The prompt never reads an answer out of a message you are typing. Anything typed\nwhile it is up stays in the message box. With text there, `y`, `a`, `c` and `n` are\ntyped like any other letter, and `Tab` then `Enter` (or `Esc` to deny) answers.\nWith the box empty, a `y` or `n` that starts a word is typed too; pressed on its\nown it answers a moment later, or at once with `Enter`. Send the message once\nyou have answered.\n\nA prompt too long for the screen, such as a multi-line script, scrolls with\n`↑`/`↓`/`PgUp`/`PgDn`: it shows which lines are on screen and keeps the answer\nkeys in view. For an email, `y` only works once its last line has been on\nscreen, because you are approving exactly what goes out. `n` and `Esc` work\nthroughout.\n\nA prompt nobody answers expires after 10 minutes. The agent is told it **timed\nout**, not that you refused, so it asks whether you still want it rather than\ngiving up on something you never saw.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first › Permission modes",
        "A new session starts in `accept edits`, so GAIA saves the files you ask for\nwithout a question and still asks before commands and anything risky. It starts in\n`ask` instead when:\n\n- the `ask_mode` setting is on (`gaia config set ask_mode true`)\n- you started it in your home folder or a drive root\n- the folder is a code project you haven't trusted. Type `/trust` to let GAIA use\n  its instructions and skills. If the project was the only reason to ask, GAIA\n  switches to `accept edits` now and starts there next time. If `ask_mode` is on,\n  GAIA keeps asking. Use `gaia trust forget` to remove the saved trust\n- GAIA can't read `project_trust.json`, where your answers about folders are saved. A\n  note names the file: fix it, or delete it to forget every answer\n- GAIA runs through the background service, which has no `accept edits`\n\n`Shift+Tab` cycles the mode, and the status bar shows which one is on. The mode you\npick stays for the session, also when the agent restarts:",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first › Permission modes",
        "| Mode | What asks first |\n|---|---|\n| `ask` | Every shell command except plain reads inside the allowed folders, every Python run and file write |\n| `accept edits` (default) | Shell commands and Python still ask. File edits inside the folder you started GAIA in, and a starter skill's new files such as a deck, run without asking. Hidden files and folders (`.git/`, `.bashrc`, `.github/`), folders on your `PATH`, a project's `mcp_servers.json`, and a file that would stand in for a real program on Windows (`git.bat`) still ask. So do `.py` files and pytest config files while a loaded skill lets GAIA run `python` or `pytest` unasked, unless your message names the file. Started from your home folder or a drive root, nothing is auto-accepted |\n| `workspace` | Allow the same edits as `accept edits` and optionally remember the folder. See Workspace mode |\n| `full access` | A local `gaiacpp` session skips most prompts but still asks about files outside the chat’s folders and commands it cannot check, such as scripts |\n\nFull access is never switched on by a stray keypress. The first time `Shift+Tab`\nreaches it in a session, GAIA explains what it does and stays in `ask`; type\n`/full-access confirm` to turn it on. After that, or in a session launched with\n`--full-access` or with `full_access` saved in your config, `Shift+Tab` switches\nstraight to it. Turning it off is never gated. While it is on, a banner says so\non every frame.\n\nSome actions, such as installing a skill, need your approval even in\nFull access.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first › Workspace mode",
        "Start GAIA in a project folder and use `/workspace` or `Shift+Tab` to allow\nfile writes and edits there for this session. The agent checks where each\nwrite lands after resolving links. Hidden paths such as `.git` and `.env`,\nfolders on `PATH`, and files outside the project still need approval.\nA home folder or drive root cannot be a workspace.\n\nOn Linux, eligible commands can run without prompting when the installed GAIA\nworkspace guard and bubblewrap are available. The guard allows writes in\nthe granted folders and a private temporary directory. It isolates the\nnetwork, masks credential locations and checks for changes to protected\npaths when the command exits. Commands can still read most local files.\nChanges to the shell's directory and environment last only for that command.\n\nThe Python SDK and daemon supply the interpreter for the guard. For a\nstandalone terminal launch, set `GAIA_WORKSPACE_PYTHON` to the absolute\npath of a trusted Python interpreter with amd-gaia installed. Without the\nguard, or on Windows and macOS, commands keep their usual approval checks.\nA failed sandbox command is never retried automatically outside the sandbox.\n\nUse `/workspace always` to remember the folder for future launches.\n`/workspace never` removes that preference. Use `/workspace off` to\nend the grant in this session.\n\nThrough the background service, the TUI checks for workspace support and\nsends the folder with the first message. The grant applies only to this\nchat. On that connection `Shift+Tab` cycles through ask, workspace and\nfull access.",
    ),
    (
        "tui",
        "Terminal UI › The boot sequence › When the agent asks first › Workspace mode",
        "For direct Claude access, launch the TUI with `--use-claude` and set `ANTHROPIC_API_KEY` in its environment.",
    ),
    (
        "tui",
        "Terminal UI › What a session costs",
        '`/cost` answers "what has this conversation spent", which is the question behind\ndeciding whether a task is worth running on a cloud model at all:\n\n```\nSession so far — 12 turns on fireworks.glm-5p3\n\nactive time   14m 22s\nagent steps   84\ntool calls    132\n\ninput tokens  1.2M   (969.7k served from cache, 77%)\noutput tokens 93.0k\n\n  cost          $1.4083 USD  (input $0.3921 + cached $0.2521 + output $0.4092)\n                published rates as of 2026-12-22\n```\n\nTwo things that line is careful about, because a cost readout that gets them wrong\nlooks like a measurement and nobody re-checks it:\n\n- **Every number is measured, never estimated.** They are summed from what the\n  backend reported for each turn. A turn whose backend reported no token counts\n  still counts as a turn, contributes nothing to the token totals, and the view\n  says how many turns went unmeasured rather than quietly averaging over them.\n- **`active time` is the sum of the turns, not the clock.** The minutes you spend\n  reading an answer are not the agent working, so they are not in it.\n\nWhile a **metered** model is running — a cloud provider you are billed by, or Claude\n— the running spend also rides the status bar, so it is in front of you when you\ndecide whether to ask the expensive follow-up. A local model costs nothing to run\nagain and a gateway your organisation already pays for is not your bill, so neither\nshows the line.',
    ),
    (
        "tui",
        "Terminal UI › What a session costs › Rates, and setting your own",
        'Rates for the Fireworks models GAIA prices are built in, and every dollar figure is printed with\nthe date they were read, so a stale card is visible rather than silent. A model with\nno published rate shows tokens and no dollars — an absent figure sends you to look it\nup, where a guessed one quietly prices your month wrong.\n\nTo override one — a negotiated price, a tier that isn\'t listed, or a correction after\na provider moves its prices — write `~/.gaia/model-prices.json`:\n\n```json\n{\n  "fireworks.glm-5p3": {\n    "input_per_mtok": 1.40,\n    "output_per_mtok": 4.40,\n    "cached_per_mtok": 0.26\n  }\n}\n```\n\nDollars per million tokens; your file wins over the built-in rates, and the readout\nsays which of the two it quoted. Keys match exactly first and then by longest prefix,\nso one entry can cover a whole family. Omitting `cached_per_mtok` bills cached input\nat the full input rate, and setting it to `0` means cached input is free — different\noffers, so they are written differently. `GAIA_MODEL_PRICES` overrides the path.\n\nIf that file exists but can\'t be parsed, `/cost` says so and names the problem rather\nthan reporting "no rate configured" — otherwise you would edit a file that is already\nbeing ignored.\n\nTo run a turn somewhere other than this machine — Fireworks AI or your\norganisation\'s AMD LLM Gateway — choose it at the first-run question, press **p**\nat the readiness gate (flagship agent only), or type `/provider`. See AI providers.',
    ),
    (
        "tui",
        "Terminal UI › When GAIA asks permission",
        "Some tools do things that are hard to undo. Those stop and ask:\n\n```\nRUNS CODE  Run this command?\n\n<the command the agent wants to run>\n\nmode: … · expires in …\n\n y once · a always: <command> (this session) · n/esc deny\n```\n\nThe first line is a risk badge — `READ`, `WRITE`, `RUNS CODE` or\n`DESTRUCTIVE` — and the question. A prompt to let GAIA into a file or folder\noutside the chat's folders is headed `ACCESS`. When GAIA saves new files there,\none `WRITE` prompt lists the files from that step. **a** then **Enter** covers\nnew files directly in that folder for this session. When a daemon prompt also\noffers **c**, choose **c** then **Enter** to allow changes in that folder.\nOutside the chat's folders, that covers new files and files you approved for\nchanges. Opening or changing another file already there still asks. **Backspace**\nclears the highlight before you confirm either grant.\n\nTools GAIA knows get a plain question (`Run\nthis command?`, `Write this file?`, `Install this skill?`); any other tool reads\n`Allow <tool>?`. A `DESTRUCTIVE` prompt adds a warning line under the call.",
    ),
    (
        "tui",
        "Terminal UI › When GAIA asks permission",
        "**y** runs it once, **a** then **Enter** runs it and stops asking about that\nkind of call for the session, **n** or **esc** denies. Typing a message while the\nprompt is up never answers it — see\nWhen the agent asks first. Denying is a normal outcome, not an\nerror — the agent is told you said no to that one action, doesn't do the same\nthing through another tool, and carries on with the task by other means. A no\ncovers the command on what it named (`pip install pandas`, not every `pip\ninstall`), and a declined script's own new output files can still be produced\nanother way. The exact call you denied isn't asked about again in that chat,\neven one that changes nothing such as `echo`, until you ask for it again or\n`/clear` the conversation. When nobody can answer — a\nscheduled or background run, or a prompt that expires — the command doesn't run.\nSome commands, such as `gh auth token` and `git push`, offer no `a`: the prompt\nshows the exact line, which runs once if you say yes (see\nWhen the agent asks first).\n\nThe prompt names the tool *and its arguments*, because the argument is usually\nthe part that matters. An \"always allow\" answer, where offered, is scoped to\nthat specific call — approving `gh issue list` once does not hand over your\nshell for the session.\n\n`--full-access` skips most prompts. See Permission modes\nfor the exceptions. The TUI shows a persistent warning while it is on.\n`/full-access off` turns it off mid-session.",
    ),
    (
        "tui",
        "Terminal UI › Reopening a session",
        "Quitting doesn't lose a conversation. `/sessions`, or launching with\n`gaia-cli --resume`, lists your recent sessions with their title, how long ago\nthey were active, and where they stand:\n\n| Status | Means |\n|---|---|\n| `waiting on you` | Paused on a permission prompt in another window. Listed first |\n| `running` | A turn is in progress in another window |\n| `done` | The last turn finished |\n| `failed` | The last turn ended in an error |\n| `stopped mid-turn` | GAIA closed before the last turn finished |\n\nPick one with `Enter` and its conversation is redrawn, the agent restarts on\nthat session, and you carry on where you left off — the model remembers what\nwas said, not just the screen. It starts with no \"always\" answers, neither the\nones from the chat you left nor any given in that session before.\n`gaia-cli --resume=<id>` reopens one directly; a\nunique prefix of the id is enough. A session that is still open in another\nwindow can't be reopened until you close it there. If a turn is still running\nwhen you pick a session, GAIA asks first: `s` stops the turn and switches (the\nnew chat says which turn it stopped), `k` or `Esc` keeps it running. A session\nyou only just left in this window may take a few seconds to finish saving; GAIA\nsays it is still closing and reopens it as soon as it can. If `GAIA_HISTORY_FILE` pins\nGAIA to one transcript, every launch keeps using that file and `--resume`\nrefuses to run until you unset it.",
    ),
    (
        "tui",
        "Terminal UI › Reopening a session",
        "The list shows chats only; `a` in the list (or `/sessions all`) adds eval and\nscheduled runs. Sessions are kept by the GAIA agent the TUI starts itself,\nunder `~/.gaia/tui/history/`. When the agent is an installed binary that runs\nthrough the background service instead, it doesn't keep them yet: `/sessions`\nand `--resume` say so rather than showing an empty list. Native stdio sessions support both commands.",
    ),
    (
        "tui",
        "Terminal UI › Which agent program answers",
        "`gaia-cli` runs the native engine. It can reopen the\nSQLite transcripts and session listings saved by previous versions.",
    ),
    (
        "tui",
        "Terminal UI › Which agent program answers › Choosing one",
        "`--agent-program` takes precedence over `GAIA_TUI_AGENT`, then the saved\n`flagship_agent`. Legacy `gaiapy` and `gaia-agent` names refer to `gaiacpp`.\nA path must point to the native program. Other Hub agents retain their own launchers.",
    ),
    (
        "tui",
        "Terminal UI › Which agent program answers › Getting gaiacpp",
        "Use `gaia init` or `gaia agent-program download`. The terminal checks downloaded\nbinaries against their installation record (`gaiacpp.install.json`). A development checkout can use a local build.",
    ),
    (
        "tui",
        "Terminal UI › Which agent program answers › When the saved gaiacpp can't start",
        "The recovery screen shows the reason and offers a download when available.\nPress `?` for details. An explicitly named program that cannot start stops\nthe launch and identifies the problem. A failed check never selects a Python loop.",
    ),
    (
        "tui",
        "Terminal UI › Running an agent by id",
        'The flagship is the default, and `gaia-cli` can also drive an agent by its id:\n\n```bash\ngaia-cli run gaia\ngaia-cli run gaia --query "summarize my inbox"  # one-shot: answer on stdout\ngaia-cli chat --agent gaia                     # same thing, via `chat`\n```\n\nTo install the agent, or bring it up to this release, run `gaia init`.',
    ),
    (
        "tui",
        "Terminal UI › Colours (light vs dark terminals)",
        'Colours adapt to your terminal automatically. Some terminals never answer that\nquery (SSH, tmux, a CI log) — if the screen comes out hard to read, force a mode:\n\n```bash\nGAIA_TUI_THEME=light gaia-cli    # or dark; unset or "auto" = detect\n```',
    ),
    (
        "tui",
        "Terminal UI › Colours (light vs dark terminals) › Motion",
        "Only what is happening right now moves: the spinner and a soft highlight\nsweeping across the status line, a gentle pulse on a prompt that is waiting for\nyou, and one sweep across the summary line when a turn finishes. To turn all of\nit off:\n\n```bash\ngaia config set reduced_motion true     # every launch\nGAIA_TUI_REDUCED_MOTION=1 gaia-cli      # this launch\n```\n\nMotion is also off when `NO_COLOR` is set or the output is not a terminal.",
    ),
    (
        "tui",
        "Terminal UI › Troubleshooting",
        '**"not downloaded yet" when a chat model already works.** The **Language\nmodel** row covers the embedding model too, and the embedder is what usually\nblocks a machine that can already chat. The row says "Several GB" because that\nis the common case; if chat works, the missing piece is the ~300 MB\n`user.embeddinggemma-300m-GGUF`. `gaia init --check` names the exact model id,\nand **f** fetches just what is missing.\n\n**The gate says Lemonade is fine but chat fails.** The gate checks that the\nserver answers; it does not load a model. Check the server\'s own log —\n`~/.gaia/lemonade/lemond.log` for the embedded instance.\n\n**A turn is taking minutes.** On a local model most of that is prompt\nprocessing rather than generation — the status line\'s `ttft` is the honest\nnumber. A cloud provider trades that for network latency and privacy.\n\n**It quit with no message.** `gaia-cli status` shows the background service and\nwhat is installed.\n\n**Is it running on Vulkan, ROCm or the CPU?** `gaia-cli status` prints a\n**Model server** line, and `/provider` shows the same under **Local**:\n\n```text\nModel server:        Lemonade 2026.41.1 (GAIA\'s own) at localhost:51234 · Qwen4-35B-A3B-GGUF on Vulkan (default), 64K ctx\n```',
    ),
    (
        "tui",
        "Terminal UI › Troubleshooting",
        "`(default)` means Lemonade picked the backend; `unknown` means this Lemonade\ndoes not report it. GAIA offers only the backends it has tested: Vulkan for\nthe GPU (`gaia config set llamacpp_backend vulkan`, or Settings → Advanced →\nModel server in the Agent UI), and FastFlowLM for a chat model on a Ryzen AI\nNPU, chosen by picking that model. It applies the next time the chat model\nloads. With `gaia config set experimental_backends true`, the model pickers also\nlist models on Lemonade engines GAIA hasn't tested, such as gufo and Loom\n(Qwen4-35B-A3B-Loom needs no opt-in and is tagged **Experimental**) and Qwen4 35B A3B NPU, tagged\n**Untested backend**, and `llamacpp_backend` accepts any runnable backend Lemonade reports (such as `rocm`, `metal`, or `cpu`).",
    ),
    (
        "tui",
        "Terminal UI › Next steps",
        "- CLI reference — the non-interactive\n  subcommands (`run`, `chat`, `status`) and their exit codes.\n- Driving the TUI programmatically — the control API, for tests\n  and assistants. Not needed for normal use.",
    ),
)
