# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Added skills at a glance: setup checklist, whether each one works, what it did.

GAIA's daemon runs every setup step, so these routes only pass a person's click to
it (``/daemon/v1/skills/{name}/setup``, served by :func:`run_setup_here`). Closing
the app or the phone leaves a sign-in waiting, and any app can pick it up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Dict, List, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from gaia.logger import get_logger
from gaia.ui.models import WireModel
from gaia.ui.routers.skills import (
    _access_errors,
    _require_person,
    _skills_root,
)
from gaia.ui.security import audit_approval

if TYPE_CHECKING:
    from gaia.skills.pasted_token import Taken

logger = get_logger(__name__)

router = APIRouter(tags=["skills"])

SkillStatus = Literal[
    "off",
    "scripts_off",
    "waiting_for_skill",
    "needs_setup",
    "setup_failed",
    "not_checked",
    "working",
    "signed_out",
    "not_working",
]


class AddedSkill(WireModel):
    """One added skill, as a row shows it."""

    name: str
    status: SkillStatus
    #: Why, in one plain line; empty when there is nothing to say.
    detail: str
    level: Literal["", "off", "read-only", "read-write"]
    checked_at: str


class AddedSkills(WireModel):
    skills: List[AddedSkill]
    #: The agent chats run on. Only gaiacpp holds a skill to its level.
    agent: str


class SkillStepLive(WireModel):
    """What is happening on a step right now."""

    phase: Literal["installing", "starting", "waiting", "checking"]
    code: str
    link: str
    note: str
    #: The person must say when they have finished in their browser.
    ask_when_done: bool


class SkillSetupStep(WireModel):
    """One step of the checklist; ``state`` is empty while it is open."""

    id: str
    kind: Literal["runtime", "program", "skill", "sign_in", "token", "test"]
    text: str
    state: Literal["", "done", "skipped", "failed"]
    detail: str
    program: str
    path: str
    variable: str
    url: str
    skill: str
    skill_added: bool
    #: The tool itself says this sign-in can only read.
    read_only: bool
    commands: List[str]
    #: False when its commands need a shell, which GAIA doesn't use.
    can_run: bool
    #: Send it back with ``install``: it stands for exactly ``commands``.
    approval: str
    live: Optional[SkillStepLive]
    shared_with: List[str]


class SkillHealthCheck(WireModel):
    id: Literal["files", "program", "sign_in", "test"]
    ok: bool
    detail: str


class SkillHealth(WireModel):
    state: Literal["", "working", "signed_out", "not_working"]
    checked_at: str
    checks: List[SkillHealthCheck]


class SkillSetup(WireModel):
    """An added skill's checklist and the last look at whether it works."""

    name: str
    status: SkillStatus
    setup_state: Literal["", "needed", "done", "failed"]
    steps: List[SkillSetupStep]
    health: SkillHealth


class SkillSetupRequest(BaseModel):
    """One click on the checklist.

    ``look`` ticks off what is already on this PC, ``test`` checks the skill now, and
    ``disconnect`` forgets its sign-in; the others act on ``step``. ``install`` needs
    the ``approval`` its step showed. ``installed`` takes an optional ``path``.
    """

    action: Literal[
        "look",
        "install",
        "installed",
        "sign_in",
        "finished",
        "cancel",
        "token",
        "skip",
        "test",
        "disconnect",
    ]
    step: str = ""
    approval: str = ""
    path: str = ""
    token: str = ""


class SkillSetupHereRequest(SkillSetupRequest):
    """The daemon's form: ``by`` is the paired phone an app is asking for."""

    by: str = "desktop"


class SkillActivityLine(WireModel):
    """One command a skill ran, or one change a person made to the skill."""

    at: str
    skill: str
    action: str
    kind: Literal["read", "change", "irreversible", "setting"]
    text: str
    outcome: Literal["ran", "failed", "not_approved", "not_done"]
    why: str
    chat: str
    #: Who made a ``setting`` change: ``desktop`` or a paired phone's id.
    by: str
    signed_out: bool


class SkillActivity(WireModel):
    name: str
    #: Newest first.
    lines: List[SkillActivityLine]


_SAID = {
    "install": "Install approved",
    "installed": "Installed by hand",
    "sign_in": "Sign-in started",
    "token": "Token saved",
    "skip": "Setup step skipped",
    "disconnect": "Disconnected",
}


# ----------------------------------------------------------------------
# In the daemon
# ----------------------------------------------------------------------


def see_setup_here(name: str) -> Dict[str, Any]:
    """The checklist of an added skill, with any step under way."""
    from gaia.skills.setup import runs

    with _access_errors():
        return runs.view(_skills_root(), name)


def run_setup_here(name: str, body: SkillSetupHereRequest) -> Dict[str, Any]:
    """Do one step of an added skill's setup, on this PC, in this process."""
    from gaia.connectors.errors import ConnectorsError
    from gaia.skills import activity
    from gaia.skills.package_command import CommandNotRunError
    from gaia.skills.setup import SetupStepError, runs

    with _access_errors():
        try:
            view = runs.act(
                _skills_root(),
                name,
                body.action,
                body.step,
                approval=body.approval,
                path=body.path,
                token=body.token,
            )
        except (SetupStepError, CommandNotRunError) as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except ConnectorsError as e:
            # The keychain refused; its own message says what to do.
            raise HTTPException(status_code=503, detail=str(e)) from e
        if body.action in _SAID:
            step = next((s for s in view["steps"] if s["id"] == body.step), None)
            about = f": {step['text']}" if step else ""
            activity.note(_skills_root(), name, _SAID[body.action] + about, by=body.by)
        return view


class PastedText(BaseModel):
    text: str


class PastedTextTaken(WireModel):
    """The message to send; ``skill`` is empty when it held no token to take."""

    text: str
    skill: str


def take_pasted_token_here(body: PastedText) -> Dict[str, Any]:
    """Give a token in the terminal's next message to the setup waiting for it."""

    def save(name: str, step: str, token: str) -> None:
        run_setup_here(
            name, SkillSetupHereRequest(action="token", step=step, token=token)
        )

    taken = _take(body.text, save)
    return {
        "text": taken.text if taken else body.text,
        "skill": taken.skill if taken else "",
    }


def _take(text: str, save: Callable[[str, str, str], object]) -> Optional["Taken"]:
    from gaia.skills.pasted_token import PastedTokenError, take

    try:
        with _access_errors():
            try:
                return take(_skills_root(), text, save)
            except PastedTokenError as e:
                refused = e
    except HTTPException as e:
        # The message still holds the token, so it goes nowhere.
        raise HTTPException(
            status_code=422,
            detail=(
                "This message was not sent because it looks like it holds a token, "
                f"and setup couldn't take it: {e.detail} Enter it in the skill's "
                "setup, or skip that step to send the message as it is."
            ),
        ) from e
    raise HTTPException(status_code=422, detail=str(refused)) from refused


# ----------------------------------------------------------------------
# In the apps
# ----------------------------------------------------------------------


def token_waited_for(text: str) -> bool:
    """Whether *text* holds a token meant for, or already given to, a skill's setup."""
    from gaia.skills.pasted_token import holds_token

    with _access_errors():
        return holds_token(_skills_root(), text)


def take_pasted_token(text: str, request: Request) -> Optional["Taken"]:
    """Give a token in a chat message to the skill setup waiting for it.

    None when there is nothing to take. A token setup can't take is a 422, so the
    message is neither stored nor sent.
    """

    def save(name: str, step: str, token: str) -> None:
        act_on_skill_setup(
            name, SkillSetupRequest(action="token", step=step, token=token), request
        )

    return _take(text, save)


def _ask_daemon(method: str, name: str, body: Optional[dict] = None) -> Dict[str, Any]:
    import requests

    from gaia.daemon.client import error_detail, start_or_attach
    from gaia.daemon.constants import API_PREFIX, AUTH_SCHEME
    from gaia.daemon.errors import DaemonError
    from gaia.llm.surface_hints import APP_RESTART_HINT

    try:
        daemon = start_or_attach()
    except DaemonError as e:
        raise HTTPException(
            status_code=503,
            detail=f"Setup can't go on because GAIA's service isn't running: {e}",
        ) from e
    try:
        answer = requests.request(
            method,
            f"{daemon.base_url}{API_PREFIX}/skills/{quote(name, safe='')}/setup",
            headers={"Authorization": f"{AUTH_SCHEME} {daemon.token}"},
            json=body,
            timeout=(5.0, 60.0),
        )
    except requests.exceptions.RequestException as e:
        raise HTTPException(
            status_code=503,
            detail=(
                "GAIA's service didn't answer, so setup may not have changed. "
                f"{APP_RESTART_HINT}"
            ),
        ) from e
    if answer.status_code == 200:
        return answer.json()
    detail = error_detail(answer)
    if answer.status_code == 404 and detail == "Not Found":
        # Starlette's own answer: an older service without this route.
        raise HTTPException(
            status_code=503,
            detail=f"GAIA's service is from an older version. {APP_RESTART_HINT}",
        )
    raise HTTPException(status_code=answer.status_code, detail=detail)


@router.get(
    "/api/skills/added",
    response_model=AddedSkills,
    response_model_exclude_unset=True,
)
def list_added_skills(request: Request) -> Dict[str, Any]:
    """Every added skill with whether it works; runs nothing."""
    from gaia.skills import health
    from gaia.skills.access import effective_level
    from gaia.skills.activity import recent
    from gaia.skills.lock import SkillLock
    from gaia.ui.routers.harness import _harness_in_use

    _require_person(request)
    root = _skills_root()
    rows = []
    with _access_errors():
        for entry in SkillLock.load(root).entries.values():
            if not entry.file_digests or not (root / entry.name).is_dir():
                continue
            seen = health.with_evidence(entry, recent(root, entry.name))
            rows.append(
                {
                    "name": entry.name,
                    "status": health.status(entry, seen),
                    "detail": next(
                        (c["detail"] for c in seen.checks if not c["ok"]), ""
                    ),
                    "level": effective_level(entry),
                    "checked_at": seen.checked_at,
                }
            )
    return {
        "skills": sorted(rows, key=lambda r: r["name"]),
        "agent": _harness_in_use(),
    }


@router.get(
    "/api/skills/{name}/setup",
    response_model=SkillSetup,
    response_model_exclude_unset=True,
)
def get_skill_setup(name: str, request: Request) -> Dict[str, Any]:
    """An added skill's setup checklist, with any step under way."""
    _require_person(request)
    return _ask_daemon("GET", name)


@router.post(
    "/api/skills/{name}/setup",
    response_model=SkillSetup,
    response_model_exclude_unset=True,
)
def act_on_skill_setup(
    name: str, body: SkillSetupRequest, request: Request
) -> Dict[str, Any]:
    """Do one thing on an added skill's checklist; 409 says why it can't be done now.

    Installs, sign-ins and checks go on after this answers: read the checklist again
    to follow them.
    """
    via = _require_person(request)
    view = _ask_daemon("POST", name, {**body.model_dump(), "by": via})
    if body.action in _SAID:
        audit_approval(request, f"{_SAID[body.action].lower()} for skill {name}")
    return view


@router.get(
    "/api/skills/{name}/activity",
    response_model=SkillActivity,
    response_model_exclude_unset=True,
)
def get_skill_activity(name: str, request: Request) -> Dict[str, Any]:
    """What an added skill did and who changed it, newest first."""
    from gaia.skills.activity import recent

    _require_person(request)
    with _access_errors():
        return {"name": name, "lines": recent(_skills_root(), name)}
