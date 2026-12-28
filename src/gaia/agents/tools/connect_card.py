# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""How a tool tells a person to connect an account, for the front-end they use.

In the Agent UI a tool that finds no usable account puts :func:`connect_card`
in its result under :data:`CONNECT_CARD_KEY`. The stream handler lifts it into
a typed ``connect_account`` card, so the Connect button appears whatever the
model writes, and the model is told the button is there. Other front-ends have
no button, so they get the remedy in words they can act on.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from gaia.agents.base import surfaces
from gaia.agents.base.tool_outcome import tool_result_dict
from gaia.agents.base.verification import NOT_EXECUTED

# Existing connector skills import all three from here.
AGENT_UI = surfaces.AGENT_UI
agent_surface = surfaces.agent_surface
in_app = surfaces.in_app

#: The card's render key, and its payload's ``kind``.
CONNECT_CARD_KIND = "connect_account"

#: Where a tool result carries the card.
CONNECT_CARD_KEY = "connect_card"

#: The accounts a card may offer. Any tool result can carry a card, so one
#: naming anything else is dropped rather than drawn as a sign-in button.
CONNECT_CARD_PROVIDERS = frozenset({"google", "microsoft", "microsoft_work"})

#: GAIA's mail tools, which may show the Connect button. So may a skill's tools,
#: run through ``run_skill_tool`` or registered as ``<skill>/<tool>``.
MAIL_TOOLS = frozenset(
    {
        "check_mailbox_access",
        "get_thread",
        "list_connected_mailboxes",
        "list_inbox",
        "list_mail_folders",
        "list_waiting_on_you",
        "read_email",
        "search_email",
    }
)

#: Where a person connects an account, by the name they see on screen.
CONNECTORS_PLACE = "Connectors in the sidebar"

#: What the model is told in the Agent UI. The same chat can be read on a phone,
#: which draws no button, so the note places it in the desktop app.
CONNECT_BUTTON_NOTE = (
    "Don't check the account again. Tell the user what is missing, to use the "
    "Connect button under this answer in the GAIA desktop app, and to ask again "
    "once they have signed in. Accounts connect only there or under "
    f"{CONNECTORS_PLACE}: never give or run a terminal command for it."
)

#: What the model is told in the terminal UI, which has no button of its own.
CONNECT_IN_APP_NOTE = (
    f"Accounts are connected in the GAIA desktop app, under {CONNECTORS_PLACE}. "
    "Tell the user what is missing and to connect it there, then "
    "ask again. Never give or run a terminal command for it."
)

#: The tool row's one-line summary when the tool gave no error of its own.
CONNECT_CARD_SUMMARY = "Needs a connected account"

#: The name the calendar skill imports.
CONNECTORS_SETTINGS = CONNECTORS_PLACE


def connect_note(
    providers: Iterable[str], *, agent_id: str, surface: Optional[str]
) -> str:
    """What to tell the model about connecting *providers* on *surface*."""
    if surface == AGENT_UI:
        return CONNECT_BUTTON_NOTE
    if surface == "tui":
        return CONNECT_IN_APP_NOTE
    # A headless caller is already in a terminal, so the command is its remedy.
    commands = " or ".join(
        f"`gaia connectors connect {p} --grant-agent {agent_id}`" for p in providers
    )
    return (
        f"Connect it with {commands}, or in the GAIA desktop app under "
        f"{CONNECTORS_SETTINGS}, then ask again."
    )


def connect_card(
    providers: Iterable[str],
    *,
    agent_id: str,
    reconnect: Iterable[str] = (),
    scopes: Optional[Mapping[str, Iterable[str]]] = None,
    account: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """The card payload offering *providers*, granting *agent_id* on sign-in.

    *reconnect* names those connected already, so the card does not read their
    being connected as the fix. *scopes* maps a provider to the access the
    failed call needs, so sign-in asks for that and no more; a provider it
    leaves out asks for everything the agent declares. *account* maps a
    provider to the account the failed call used (stable id or address), so
    the app offers that one instead of guessing among several.
    """
    names = list(dict.fromkeys(providers))
    if not names:
        raise ValueError("a connect card needs at least one provider")
    unknown = [p for p in names if p not in CONNECT_CARD_PROVIDERS]
    if unknown:
        raise ValueError(
            f"a connect card can offer only {sorted(CONNECT_CARD_PROVIDERS)}, "
            f"not {unknown}"
        )
    card = {"kind": CONNECT_CARD_KIND, "providers": names, "agent_id": agent_id}
    again = [p for p in names if p in set(reconnect)]
    if again:
        card["reconnect"] = again
    asked = {p: list(dict.fromkeys((scopes or {}).get(p) or ())) for p in names}
    asked = {p: s for p, s in asked.items() if s}
    if asked:
        card["scopes"] = asked
    used = {p: a for p, a in (account or {}).items() if p in names and a}
    if used:
        card["account"] = used
    return card


def token_fault(name: str, error: Exception) -> Tuple[str, bool]:
    """``(message, needs_reconnect)`` for a token the connectors refused.

    Worded for the apps: the connectors' own text ends in a terminal command.
    """
    from gaia.connectors.errors import ConnectionBusyError

    if isinstance(error, ConnectionBusyError):
        return (
            f"The {name} connection is being saved by another GAIA operation "
            "right now. Retry in a moment.",
            False,
        )
    return (
        f"GAIA could not use the {name} connection ({type(error).__name__}), "
        "so it needs reconnecting.",
        True,
    )


def with_connect_remedy(
    payload: Dict[str, Any],
    providers: Iterable[str],
    *,
    agent_id: str,
    surface: Optional[str],
    field: str = "error",
    reconnect: Iterable[str] = (),
    scopes: Optional[Mapping[str, Iterable[str]]] = None,
    account: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """*payload* with how to connect *providers* added to its ``field``.

    Unchanged when there is nothing to connect. The card rides along only in
    the Agent UI, the one front-end that draws it.
    """
    names = list(dict.fromkeys(providers))
    if not names:
        return payload
    note = connect_note(names, agent_id=agent_id, surface=surface)
    payload[field] = f"{payload[field]} {note}" if payload.get(field) else note
    if surface == AGENT_UI:
        payload[CONNECT_CARD_KEY] = connect_card(
            names,
            agent_id=agent_id,
            reconnect=reconnect,
            scopes=scopes,
            account=account,
        )
    return payload


def with_connect_card(
    payload: Dict[str, Any],
    error: Any,
    *,
    agent_id: str,
    surface: Optional[str],
    scopes: Optional[Mapping[str, Iterable[str]]] = None,
) -> Dict[str, Any]:
    """A failed result, plus the remedy when *error* names connectors to connect.

    *scopes* is what this kind of call needs; an error that names its own
    (a write on a read-only connection) overrides it for that provider.
    A call stopped by account setup is marked as never run, so memory does not
    keep its remedy, which is worded for this front-end, for the next one.
    """
    if getattr(error, "setup", False):
        payload.update(NOT_EXECUTED)
    return with_connect_remedy(
        payload,
        getattr(error, "connect", ()),
        agent_id=agent_id,
        surface=surface,
        reconnect=getattr(error, "reconnect", ()),
        scopes={**(scopes or {}), **(getattr(error, "scopes", None) or {})},
        account=getattr(error, "account", None),
    )


def _may_show_card(tool: Any) -> bool:
    if not isinstance(tool, str):
        return False
    if tool in MAIL_TOOLS or tool == "run_skill_tool":
        return True
    return "/" in tool and not tool.startswith("mcp_")


def chat_connect_card(
    tool: Optional[str], result: Any, success: bool
) -> Optional[Dict[str, Any]]:
    """The connect card in *tool*'s result, as the chat draws and saves it.

    Only a mail tool or a skill's tool shows one. *tool* is the registered name of
    the tool that ran, never the call's own spelling: "List_Inbox" can run an MCP
    server's ``mcp_notes_list_inbox``.
    """
    card = connect_card_in(result) if _may_show_card(tool) else None
    if card is None:
        return None
    fault = str((tool_result_dict(result) or {}).get("error") or "")
    # Keep the tool's directions to the model out of the saved activity row.
    fault = fault.removesuffix(CONNECT_BUTTON_NOTE).strip()
    return {
        **card,
        "success": success,
        "status": "ok" if success else "error",
        "display_message": (
            fault.splitlines()[0][:200] if fault else CONNECT_CARD_SUMMARY
        ),
    }


def connect_card_in(result: Any) -> Optional[Dict[str, Any]]:
    """The well-formed connect card a tool result carries, else ``None``."""
    data = tool_result_dict(result)
    card = data.get(CONNECT_CARD_KEY) if data else None
    if not isinstance(card, dict) or card.get("kind") != CONNECT_CARD_KIND:
        return None
    providers = card.get("providers")
    if not isinstance(providers, list) or not providers:
        return None
    if not all(isinstance(p, str) and p in CONNECT_CARD_PROVIDERS for p in providers):
        return None
    if not isinstance(card.get("agent_id", ""), str):
        return None
    scopes = card.get("scopes", {})
    if not isinstance(scopes, dict) or not all(
        p in providers
        and isinstance(asked, list)
        and asked
        and all(isinstance(s, str) and s for s in asked)
        for p, asked in scopes.items()
    ):
        return None
    account = card.get("account", {})
    if not isinstance(account, dict) or not all(
        p in providers and isinstance(a, str) and a for p, a in account.items()
    ):
        return None
    return card
