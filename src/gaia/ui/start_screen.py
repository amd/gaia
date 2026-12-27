# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What a new chat's empty screen offers: task cards and the working folder.

Cards come from what is installed and set up on this PC — skills, indexed
documents, connected mail accounts — never from a model call, so the screen
costs nothing to open. A card's task runs on the agent's own tools; its skill,
when installed, only sharpens it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional

from gaia.logger import get_logger

logger = get_logger(__name__)

MAX_CARDS = 4

# A work account can be connected in Settings, but chat cannot read its inbox.
MAIL_CONNECTORS = ("google", "microsoft")


@dataclass(frozen=True)
class Card:
    #: The skill that sharpens this task when installed; also the card's id.
    skill: str
    title: str
    note: str
    prompt: str
    #: True when the prompt ends where the user types the subject.
    needs_input: bool = False


@dataclass(frozen=True)
class Context:
    skills: frozenset
    indexed_documents: int
    mail_connected: bool
    folder_name: str
    #: The chat works in GAIA's own documents folder, not a project of the user's.
    gaia_folder: bool = False
    web: bool = True
    memory: bool = True


def _documents(ctx: Context) -> Optional[Card]:
    if not ctx.indexed_documents:
        return None
    n = ctx.indexed_documents
    return Card(
        "document-brief",
        "Ask about your documents",
        f"{n} indexed document{'s' if n != 1 else ''}",
        "Using my indexed documents, give me the key points and anything I should act on.",
    )


def _inbox(ctx: Context) -> Optional[Card]:
    if not ctx.mail_connected:
        return None
    return Card(
        "inbox-triage",
        "Triage my inbox",
        "Your connected mail account",
        "Triage my inbox: what needs a reply today, and what can wait?",
    )


def _research(ctx: Context) -> Optional[Card]:
    if not ctx.web:
        return None
    return Card(
        "research-report",
        "Research a topic",
        "A cited report from the web",
        "Research and write a short cited report on: ",
        needs_input=True,
    )


def _code(ctx: Context) -> Optional[Card]:
    if ctx.gaia_folder:
        return None
    return Card(
        "coding",
        "Work on code",
        f"In {ctx.folder_name}",
        f"Look around {ctx.folder_name} and tell me what this project does.",
    )


def _summarize(_ctx: Context) -> Card:
    return Card(
        "summarize",
        "Summarize something",
        "A document, transcript or email",
        "Summarize this: ",
        needs_input=True,
    )


def _check_in(ctx: Context) -> Optional[Card]:
    # Without its skill, "Let's check in." is a greeting, not a task.
    if not ctx.memory or "check-in" not in ctx.skills:
        return None
    return Card(
        "check-in",
        "Check in",
        "Pick up where you left off",
        "Let's check in.",
    )


# What the user set up comes first; the rest work on a fresh install.
_RULES: List[Callable[[Context], Optional[Card]]] = [
    _documents,
    _inbox,
    _research,
    _code,
    _summarize,
    _check_in,
]


def pick_cards(ctx: Context) -> List[Dict[str, Any]]:
    """Up to :data:`MAX_CARDS` cards for what this PC is set up to do."""
    cards = []
    for rule in _RULES:
        card = rule(ctx)
        if card is not None:
            cards.append(asdict(card))
        if len(cards) == MAX_CARDS:
            break
    return cards


def working_folder(choosable: bool) -> Dict[str, Any]:
    """The folder a new chat's agent works in, as ``_compute_allowed_paths`` grants it.

    *choosable* says whether a new chat can be given another folder
    (:func:`gaia.ui.session_environment.takes_folders`).
    """
    from gaia.ui import _chat_helpers as chat

    try:
        cwd = chat.default_working_dir()
    except chat.WorkingDirEnvError as e:
        # GAIA_WORKING_DIR went bad after startup; a turn names the fix.
        logger.warning("Showing the GAIA folder as the working folder: %s", e)
        cwd = None
    if cwd is None or chat._unsafe_directory_grant_reason(cwd):
        folder, own = chat._managed_documents_dir(), True
    else:
        folder, own = cwd, False
    return {
        "path": str(folder),
        "name": folder.name or str(folder),
        "gaia_folder": own,
        "choosable": choosable,
    }


def _mail_connected() -> bool:
    from gaia.connectors.accounts import list_accounts
    from gaia.connectors.credential_wait import CredentialStoreWaiting, read_within
    from gaia.connectors.errors import ConnectorsError
    from gaia.connectors.registry import REGISTRY

    try:
        for connector_id in MAIL_CONNECTORS:
            spec = REGISTRY.get(connector_id)
            ref = spec.oauth_provider_ref or spec.id
            found = read_within(
                f"connection:{ref}",
                lambda ref=ref: list_accounts(ref),
                f"your {spec.display_name} connection",
            )
            if any(a.status == "ok" for a in found):
                return True
    except (ConnectorsError, CredentialStoreWaiting) as e:
        # The inbox card is a hint; an unreadable keyring must not blank the screen.
        logger.warning("New-chat inbox card skipped: can't read connections: %s", e)
    return False


def start_screen(db, skills: List[Dict[str, Any]], choosable: bool) -> Dict[str, Any]:
    """The cards and working folder for a new chat; *skills* is ``/api/skills``."""
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia import harness_modes

    folder = working_folder(choosable)
    setup = harness_modes.current()
    web = setup.on("web")
    documents = db.list_documents() if setup.on("document_search") else []
    ctx = Context(
        skills=(
            frozenset(s["name"] for s in skills) if setup.on("skills") else frozenset()
        ),
        indexed_documents=sum(
            1 for d in documents if d.get("indexing_status") == "complete"
        ),
        mail_connected=web and setup.on("email") and _mail_connected(),
        web=web,
        memory=setup.on("memory"),
        folder_name=folder["name"],
        gaia_folder=folder["gaia_folder"],
    )
    return {"cards": pick_cards(ctx), "working_folder": folder}
