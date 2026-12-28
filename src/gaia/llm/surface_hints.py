# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Where a user fixes a model-provider failure, worded for the front-end they use.

The agent loop can't tell which front-end it serves (the flagship sidecar
answers the TUI, the Agent UI and headless service callers alike), so LLM
errors carry the TUI's advice and each other front-end swaps those exact
sentences for its own with :func:`surface_wording`. Keep every TUI string here
a whole sentence or a phrase that reads correctly after the swap.

``gaia init`` speaks to a terminal, so its lines carry ``CLI_*`` advice that
the Agent UI's setup log swaps for the app's own.
"""

import re

from gaia.llm.hybrid import CLI_HYBRID_SWAPS
from gaia.llm.local_only import SETTINGS_HINT as CLI_LOCAL_ONLY_HINT

#: How a TUI user picks another model.
TUI_MODEL_SWITCH_HINT = "Pick another model with /model in the TUI."
AGENT_UI_MODEL_SWITCH_HINT = (
    "Pick another model from the model menu next to the Send button. If you "
    "typed this model ID yourself, clear it under Settings > Advanced > "
    "Custom model ID."
)
CLI_MODEL_SWITCH_HINT = (
    "Pick another model with --model, or change the default with "
    "`gaia config set default_model <model-id>`."
)
SERVICE_MODEL_SWITCH_HINT = (
    "Pick another model with the request's `model` field, or change the GAIA "
    "host's default with `gaia config set default_model <model-id>`."
)

#: How GAIA's own model server gets started. The app starts it itself, so the
#: Agent UI drops the command.
CLI_OWN_SERVER_START_HINT = (
    "GAIA starts its Lemonade Server when it needs it. To start it now, run: "
    "gaia lemonade embedded start"
)
AGENT_UI_OWN_SERVER_START_HINT = "GAIA starts its model server when it needs it"

#: What an Agent UI user does about a model that isn't downloaded, or one that
#: failed to load; a terminal gets the client or restart command instead.
AGENT_UI_MODEL_DOWNLOAD_HINT = (
    "Download it under Settings > Models > Model provider, or open Settings > Models > Setup and press Run "
    "setup again, then try again."
)
AGENT_UI_PRELOAD_RETRY_HINT = (
    "Send your message again. If it fails the same way, pick another model "
    "from the model menu next to the Send button."
)

#: What a TUI user does when the provider rejects the key (HTTP 401/403). The
#: trailing LEMONADE_API_KEY sentence is what the error classifier anchors on.
TUI_PROVIDER_AUTH_HINT = (
    "Run /provider in the TUI to reconnect the provider, and check your "
    "account's model access. If Lemonade itself requires authentication, "
    "verify LEMONADE_API_KEY."
)
AGENT_UI_PROVIDER_AUTH_HINT = (
    "Open Settings > Models > Model provider, paste the provider's API key and press Reconnect, "
    "then send your message again. If the key is right, check that your "
    "account has access to this model."
)
CLI_PROVIDER_AUTH_HINT = (
    "Reconnect the provider with /provider in the TUI or under Settings > "
    "Models > Model provider in the Agent UI, then run the command again, and check your "
    "account's model access. If Lemonade itself requires authentication, "
    "verify LEMONADE_API_KEY."
)
SERVICE_PROVIDER_AUTH_HINT = (
    "Check the provider's key and your account's model access on the model "
    "server this GAIA host uses (LEMONADE_BASE_URL). If that server itself "
    "requires authentication, verify LEMONADE_API_KEY."
)

#: Where the TUI keeps provider connections, as the tail of a sentence.
TUI_PROVIDER_SETTINGS = "in the TUI provider settings"
AGENT_UI_PROVIDER_SETTINGS = "under Settings > Models > Model provider"
CLI_PROVIDER_SETTINGS = "with /provider in the TUI or under Settings > Models > Model provider in the Agent UI"
SERVICE_PROVIDER_SETTINGS = (
    "on the model server this GAIA host uses (LEMONADE_BASE_URL)"
)

#: What to do about a cloud model the provider answers 404 for. A terminal run
#: picks its model on the command line, so it gets no app screens.
TUI_CLOUD_MODEL_CHOICE_HINT = (
    f"Choose a deployed model or router {TUI_PROVIDER_SETTINGS}."
)
CLI_CLOUD_MODEL_CHOICE_HINT = "Choose a deployed model or router with --model."

#: What to do when GAIA's own model server stopped and did not come back. The
#: next request asks the daemon to start it again, on every front-end.
TUI_SERVER_RESTART_HINT = (
    "Send your message again and GAIA will try to start the model server once more."
)
AGENT_UI_SERVER_RESTART_HINT = (
    "Press Start the model server below, then send your message again."
)
#: gaiacpp's remedy for the same thing, as its readiness check (`/init`) words
#: it: that check can't be told which front-end asks. gaiacpp's own test
#: (ModelCheck.UnreachableGaiaServerSaysHowToStartGaia) pins the same sentence.
NATIVE_SERVER_START_HINT = "Open GAIA, or run `gaia daemon start`, then try again."

#: Python's readiness check appends this machine's launch command here.
CLI_START_ADVICE_PREFIX = (
    "GAIA starts it automatically — run `gaia daemon start` if the "
    "background service is not running. Otherwise: "
)

#: How a user repairs GAIA's install (a missing or broken Lemonade Server).
TUI_SETUP_HINT = "Run /setup in the TUI to repair GAIA's setup, then try again."
AGENT_UI_SETUP_HINT = (
    "Open Settings > Models > Setup and press Run setup again, then try again."
)
CLI_SETUP_HINT = "Run `gaia init` to repair GAIA's setup, then try again."
SERVICE_SETUP_HINT = (
    "Run `gaia init` on the GAIA host to repair its setup, then try again."
)

#: How to download a model past the low-disk warning.
TUI_LOW_DISK_HINT = (
    "To download it anyway, run /setup in the TUI and confirm its disk warning."
)
AGENT_UI_LOW_DISK_HINT = (
    "To download it anyway, use Settings > Models > Model provider > Manage "
    "downloads and disk space, and confirm its disk warning."
)
CLI_LOW_DISK_HINT = (
    "To download it anyway, run `gaia init --allow-low-disk --download-model <model>`."
)
SERVICE_LOW_DISK_HINT = (
    "To download it anyway, run `gaia init --allow-low-disk --download-model "
    "<model>` on the GAIA host."
)

#: What a user does about a damaged ``memory.db``. gaiacpp words it the same.
MEMORY_REPAIR_HINT = (
    "Close GAIA, then run `gaia repair memory` to set it aside and keep the "
    "memories that can still be read."
)
AGENT_UI_MEMORY_REPAIR_HINT = (
    "Open Memory and press Repair memory to set it aside and keep the memories "
    "that can still be read."
)

#: What a user does when the AMD LLM gateway rejects GAIA's key.
TUI_GATEWAY_KEY_HINT = (
    "Run /gateway in the TUI and enter a current AMD LLM gateway key."
)
AGENT_UI_GATEWAY_KEY_HINT = (
    "Enter a current AMD LLM gateway key under Settings > Models > Model provider."
)
CLI_GATEWAY_KEY_HINT = "Run `gaia gateway auth` with a current AMD LLM gateway key."
SERVICE_GATEWAY_KEY_HINT = (
    "Run `gaia gateway auth` on the GAIA host with a current AMD LLM gateway key."
)

#: What a user does when Lemonade has no cloud provider registered yet, so it
#: refuses a token (#8186). The installer is a terminal command, so the apps
#: name their own screens instead.
TUI_GATEWAY_INSTALL_HINT = (
    "Open /gateway in the TUI to register the gateway, then try again."
)
AGENT_UI_GATEWAY_INSTALL_HINT = "Open Settings > Models > Model provider and connect the AMD gateway, then try again."
CLI_GATEWAY_INSTALL_HINT = (
    "Run `gaia gateway install` to register it, then run `gaia gateway auth` again."
)
SERVICE_GATEWAY_INSTALL_HINT = (
    "Run `gaia gateway install` on the GAIA host, then try again."
)

#: When GAIA's background service misbehaves. Both apps read it as written.
APP_RESTART_HINT = "If it keeps happening, close GAIA and open it again."
CLI_RESTART_HINT = (
    "If it keeps happening, run `gaia daemon status` and check the daemon log."
)

#: What an app user does when GAIA's model server was down for a chat: the
#: next message has the daemon start it.
APP_SERVER_DOWN_HINT = (
    f"Send your message again and GAIA will start its model server. {APP_RESTART_HINT}"
)

#: The same for a model server GAIA doesn't run: only its owner can start it.
#: No command: the apps can't know how a server they didn't start is started.
APP_OTHER_SERVER_START_HINT = (
    "GAIA doesn't run this model server, so it can't start it. Start it the "
    "way you usually do"
)
APP_OTHER_SERVER_DOWN_HINT = (
    f"{APP_OTHER_SERVER_START_HINT}, then send your message again."
)

#: When GAIA's background service is not running at all, so the CLI must start
#: it: `gaia daemon status` (the restart hint) would only report it is down.
APP_SERVICE_DOWN_HINT = "Close GAIA and open it again so its background service starts."
CLI_SERVICE_DOWN_HINT = "Run `gaia daemon start`, then try again."
SERVICE_SERVICE_DOWN_HINT = "Run `gaia daemon start` on the GAIA host, then try again."

#: A model server whose model call keeps timing out.
APP_WEDGED_SERVER_HINT = "If it keeps timing out, close GAIA and open it again."
# `gaia kill`, not `gaia daemon restart`: the daemon reaps only a server it started.
CLI_WEDGED_SERVER_HINT = (
    "If it keeps timing out, clear the wedged server with `gaia kill`; GAIA "
    "restarts it on the next query."
)

#: How a user who skipped the default vision model gets it later. Printed by
#: ``gaia init``; the Agent UI's setup log shows the app's version.
CLI_VISION_DOWNLOAD_HINT = (
    "To ask about images, download it (~6 GB) with `gaia download --agent vlm`."
)
AGENT_UI_VISION_DOWNLOAD_HINT = "To ask about images later, tick it under Settings > Models > Model provider (a ~6 GB download)."

#: How to download a vision model the image tools found missing.
VISION_DOWNLOAD_HINT = (
    "Download it under Settings > Models > Model provider in the Agent UI, or with /setup in the "
    "TUI, then ask again."
)
AGENT_UI_VISION_DOWNLOAD_STEP = (
    "Download it under Settings > Models > Model provider > Manage downloads and disk space, then "
    "ask again."
)

#: How to download the voice a speech tool found missing: reading a reply aloud
#: downloads it in both apps.
SPEECH_DOWNLOAD_HINT = (
    "To download it, read any reply aloud once: press Read aloud under a reply "
    "in the Agent UI, or type /read-aloud in the TUI. Then ask again."
)
#: What to do when the model server does not list the voice at all.
SPEECH_SETUP_HINT = (
    "Open Settings > Models > Setup in the Agent UI and press Run setup again, or run "
    "/setup in the TUI, then ask again."
)

#: How an Agent UI user lets cloud models back in; the CLI's command is
#: ``local_only.SETTINGS_HINT``.
AGENT_UI_LOCAL_ONLY_HINT = "To allow cloud models again, turn off Local only under Settings > Safety and privacy."

# Terminal remedies built around a command only known at run time.
_AGENT_UI_COMMAND_REMEDIES = (
    (
        re.compile(
            r"(isn't installed on the local LLM server\.) .*? Or: "
            + re.escape(TUI_SETUP_HINT),
            re.DOTALL,
        ),
        r"\1 " + AGENT_UI_MODEL_DOWNLOAD_HINT,
    ),
    (
        re.compile(
            r"To recover manually: stop the running server, then restart it "
            r"\(.*?\) and re-run your GAIA command\.",
            re.DOTALL,
        ),
        AGENT_UI_PRELOAD_RETRY_HINT,
    ),
)

# The shared /init endpoint and the native agent's server checks can also
# return these terminal remedies. Match the whole advice, never user commands.
CLI_SERVER_REMEDIES = (
    (
        "Run `gaia init` to set GAIA up, or pass --base-url (or set LEMONADE_BASE_URL) "
        "to a model server that is running.",
        AGENT_UI_SETUP_HINT,
    ),
    (
        "Run `gaia init` to set GAIA up, or pass --base-url with a Lemonade server's /api/v1 address.",
        AGENT_UI_SETUP_HINT,
    ),
    (
        "Run `gaia daemon restart`, then try again.",
        "Choose Quit GAIA in Settings, then open GAIA again.",
    ),
    (
        "Run `gaia daemon restart` to restart GAIA's model server, then try again.",
        "Choose Quit GAIA in Settings, then open GAIA again.",
    ),
    (
        "(see https://lemonade-server.ai or run `gaia init`)",
        "(see https://lemonade-server.ai)",
    ),
)


_SWAPS = {
    "agent_ui": (
        *CLI_SERVER_REMEDIES,
        (CLI_LOCAL_ONLY_HINT, AGENT_UI_LOCAL_ONLY_HINT),
        (CLI_OWN_SERVER_START_HINT, AGENT_UI_OWN_SERVER_START_HINT),
        (CLI_VISION_DOWNLOAD_HINT, AGENT_UI_VISION_DOWNLOAD_HINT),
        (VISION_DOWNLOAD_HINT, AGENT_UI_VISION_DOWNLOAD_STEP),
        (TUI_SERVER_RESTART_HINT, AGENT_UI_SERVER_RESTART_HINT),
        (NATIVE_SERVER_START_HINT, AGENT_UI_SERVER_RESTART_HINT),
        (TUI_MODEL_SWITCH_HINT, AGENT_UI_MODEL_SWITCH_HINT),
        (TUI_PROVIDER_AUTH_HINT, AGENT_UI_PROVIDER_AUTH_HINT),
        (TUI_PROVIDER_SETTINGS, AGENT_UI_PROVIDER_SETTINGS),
        (TUI_SETUP_HINT, AGENT_UI_SETUP_HINT),
        (TUI_LOW_DISK_HINT, AGENT_UI_LOW_DISK_HINT),
        (MEMORY_REPAIR_HINT, AGENT_UI_MEMORY_REPAIR_HINT),
        (TUI_GATEWAY_KEY_HINT, AGENT_UI_GATEWAY_KEY_HINT),
        (TUI_GATEWAY_INSTALL_HINT, AGENT_UI_GATEWAY_INSTALL_HINT),
    ),
    "cli": (
        (TUI_MODEL_SWITCH_HINT, CLI_MODEL_SWITCH_HINT),
        (TUI_PROVIDER_AUTH_HINT, CLI_PROVIDER_AUTH_HINT),
        (TUI_CLOUD_MODEL_CHOICE_HINT, CLI_CLOUD_MODEL_CHOICE_HINT),
        (TUI_PROVIDER_SETTINGS, CLI_PROVIDER_SETTINGS),
        (TUI_SETUP_HINT, CLI_SETUP_HINT),
        (TUI_LOW_DISK_HINT, CLI_LOW_DISK_HINT),
        (TUI_GATEWAY_KEY_HINT, CLI_GATEWAY_KEY_HINT),
        (TUI_GATEWAY_INSTALL_HINT, CLI_GATEWAY_INSTALL_HINT),
        (APP_RESTART_HINT, CLI_RESTART_HINT),
        (APP_SERVICE_DOWN_HINT, CLI_SERVICE_DOWN_HINT),
        (APP_WEDGED_SERVER_HINT, CLI_WEDGED_SERVER_HINT),
        *CLI_HYBRID_SWAPS,
    ),
    "service": (
        (TUI_MODEL_SWITCH_HINT, SERVICE_MODEL_SWITCH_HINT),
        (TUI_PROVIDER_AUTH_HINT, SERVICE_PROVIDER_AUTH_HINT),
        (TUI_PROVIDER_SETTINGS, SERVICE_PROVIDER_SETTINGS),
        (TUI_SETUP_HINT, SERVICE_SETUP_HINT),
        (TUI_LOW_DISK_HINT, SERVICE_LOW_DISK_HINT),
        (TUI_GATEWAY_KEY_HINT, SERVICE_GATEWAY_KEY_HINT),
        (TUI_GATEWAY_INSTALL_HINT, SERVICE_GATEWAY_INSTALL_HINT),
        (APP_RESTART_HINT, CLI_RESTART_HINT),
        (APP_SERVICE_DOWN_HINT, SERVICE_SERVICE_DOWN_HINT),
        (APP_WEDGED_SERVER_HINT, CLI_WEDGED_SERVER_HINT),
        *CLI_HYBRID_SWAPS,
    ),
    "tui": (),
}

#: Every front-end :func:`surface_wording` knows. ``service`` is a headless
#: caller of the agent's HTTP API, which has no settings screen of its own.
SURFACES = tuple(sorted(_SWAPS))


def surface_wording(text: str, surface: str) -> str:
    """*text* with the TUI's provider advice reworded for *surface*.

    *surface* is one of :data:`SURFACES`. Text without TUI
    advice comes back unchanged, so rewording twice is harmless.
    """
    if surface not in _SWAPS:
        raise ValueError(
            f"Unknown front-end {surface!r} for provider advice; expected one "
            f"of {sorted(_SWAPS)}."
        )
    if not text:
        return text
    if surface == "agent_ui":
        for pattern, own in _AGENT_UI_COMMAND_REMEDIES:
            text = pattern.sub(own, text)
    for tui, own in _SWAPS[surface]:
        text = text.replace(tui, own)
    return text
