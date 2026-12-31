# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The skills the GAIA agent can load, for the Agent UI's Skills settings.

Discovered with the same roots the flagship agent uses (its bundled skills,
``~/.gaia/skills``, Claude Code skill folders), so the list matches what
``list_skills`` shows the model. When the agent is the Hub binary rather than a
package installed beside the UI, its bundled skills are inside that binary, so
the running agent is asked instead.
"""

from __future__ import annotations

import logging
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Literal, Optional, Tuple, Union

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from pydantic import BaseModel

from gaia.skills.format import SECURITY_TIERS
from gaia.skills.listing import SKILL_SOURCES

from ..models import WireModel
from ..security import (
    allowed_device,
    audit_approval,
    refuse_on_device_listener,
    require_local_pc,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["skills"])

SkillTier = Literal[SECURITY_TIERS]  # type: ignore[valid-type]
SkillSource = Literal[SKILL_SOURCES]  # type: ignore[valid-type]


class SkillListEntry(WireModel):
    """One installed skill in the Skills settings list."""

    name: str
    description: str
    version: Optional[str]
    tier: SkillTier
    tools: List[str]
    path: str
    #: Absent from an agent binary that predates them.
    always_on: Optional[bool] = None
    source: Optional[SkillSource] = None


class SkillsListResponse(WireModel):
    """Installed skills, and any folder that failed to parse (path to message)."""

    skills: List[SkillListEntry]
    invalid: Dict[str, str]


@router.get(
    "/api/skills",
    response_model=SkillsListResponse,
    response_model_exclude_unset=True,
)
def list_skills() -> Dict[str, Any]:
    """Read installed skills and discovery errors from the running native agent."""
    return _skills_from_agent()


def _skills_from_agent() -> Dict[str, Any]:
    """Ask the installed GAIA agent, through the daemon, which skills it has."""
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.sidecar import daemon_client
    from gaia.ui.sidecar.profiles import GAIA_PROFILE, skills_supported

    try:
        handle = daemon_client.acquire_handle(GAIA_PROFILE.agent_id)
    except SidecarError as e:
        raise HTTPException(
            status_code=503,
            detail=f"The GAIA agent could not be started to list its skills: {e}",
        ) from e
    if not skills_supported(GAIA_PROFILE, handle.api_version):
        logger.warning(
            "GAIA agent at contract %s can't list skills (needs %s)",
            handle.api_version,
            GAIA_PROFILE.min_skills_api_version,
        )
        raise HTTPException(status_code=503, detail=GAIA_PROFILE.skills_upgrade_message)
    try:
        return handle.proxy().skills()
    except SidecarError as e:
        raise HTTPException(
            status_code=502,
            detail=f"The GAIA agent could not list its skills: {e}",
        ) from e


class SkillLinkRequest(BaseModel):
    url: str


class SkillLinkAddRequest(SkillLinkRequest):
    #: The preview's pin, so the add installs exactly what was reviewed.
    #: Required: an add that skipped the preview is refused.
    pin: str
    #: Skill names to add; omitted adds every addable skill behind the link.
    names: Optional[List[str]] = None
    #: Add skills that ship code (tools.py or scripts/).
    allow_code: bool = False
    force: bool = False


class SkillFeaturedLibrary(WireModel):
    """A skills library offered as a one-click add."""

    id: str
    name: str
    url: str
    description: str


class SkillFeaturedResponse(WireModel):
    """Result of ``GET /api/skills/featured``."""

    libraries: List[SkillFeaturedLibrary]


class SkillLinkPermission(WireModel):
    """One permission a linked skill declares, raw grant plus a sentence."""

    grant: str
    text: str


class SkillSafetyNote(WireModel):
    """One thing the scripted check noticed."""

    file: str
    line: int
    message: str
    severity: str


class SkillSafetyConcern(WireModel):
    """One question of the review whose answer wasn't "ok"."""

    check: str
    result: str
    file: str
    line: int
    why: str


class SkillCommandEntry(WireModel):
    """One command of the skill, and whether it reads or changes something."""

    id: str
    command: str
    kind: Literal["read", "change", "irreversible"]
    label: str
    template: str
    #: Why GAIA counts it as a change though the list called it a read.
    flagged: str


class SkillSafety(WireModel):
    """The two-tier safety check: the stricter of the scripted check and the review.

    ``why`` is a code from :mod:`gaia.skills.safety` when ``result`` isn't
    ``passed``; ``detail`` is its plain-text reason. ``model`` read the package's
    files, outside this PC when ``hosted``.
    """

    result: Literal["passed", "review", "blocked"]
    why: str
    detail: str
    scripted: Literal["passed", "review", "blocked"]
    scripted_notes: List[SkillSafetyNote]
    review: str
    model: str
    hosted: bool
    concerns: List[SkillSafetyConcern]
    commands: List[SkillCommandEntry]
    #: Commands GAIA couldn't sort; they count as changes.
    unsorted: List[str]
    drafted_by: Literal["", "author", "gaia"]
    setup: List[Dict[str, str]]


class SkillCheckState(WireModel):
    """A review's progress; ``safety`` is what is known so far."""

    check_id: str
    done: bool
    safety: SkillSafety


class SkillLinkEntry(WireModel):
    """One skill found behind a pasted link, and what its audit said."""

    name: str
    description: str
    path: str
    has_code: bool
    version: str
    permissions: List[SkillLinkPermission]
    permissions_unreadable: bool
    verdict: str
    findings: List[str]
    installed: bool
    #: The copy installed now under this name, and where it came from.
    installed_version: str
    installed_from: str
    update: bool
    error: Optional[str]
    #: For a dropped package: the safety check so far, and what to poll while its
    #: review runs (``GET /api/skills/package/checks/{check_id}``).
    safety: Optional[SkillSafety] = None
    check_id: str = ""
    #: ``tools``, ``native`` or ``other_scripts``: what GAIA hasn't tested about it.
    untested: Optional[List[str]] = None


class SkillLinkPreviewResponse(WireModel):
    """Result of ``POST /api/skills/link/preview``; ``pin`` goes back on add."""

    link: str
    source: str
    skills: List[SkillLinkEntry]
    pin: str
    warning: str


class SkillLinkAdded(WireModel):
    """One skill the add wrote to ``~/.gaia/skills``."""

    name: str
    updated: bool
    path: str
    verdict: str
    has_code: bool
    code_trusted: bool
    findings: List[str]
    safety: Optional[SkillSafety] = None


class SkillLinkAddResponse(WireModel):
    """Result of ``POST /api/skills/link/add``; ``failed`` maps name to reason."""

    added: List[SkillLinkAdded]
    failed: Dict[str, str]


@router.get(
    "/api/skills/featured",
    response_model=SkillFeaturedResponse,
    response_model_exclude_unset=True,
)
def featured_skill_libraries() -> Dict[str, Any]:
    """Libraries the Skills panel offers as one-click adds."""
    from gaia.skills.link import FEATURED_LIBRARIES

    return {"libraries": FEATURED_LIBRARIES}


@router.post(
    "/api/skills/link/preview",
    response_model=SkillLinkPreviewResponse,
    response_model_exclude_unset=True,
)
def preview_skill_link(body: SkillLinkRequest) -> Dict[str, Any]:
    """List and audit the skills behind a pasted link. Writes nothing."""
    from gaia.skills.errors import SkillError
    from gaia.skills.link import SkillLinkError, preview_link

    try:
        return preview_link(body.url).to_dict()
    except SkillLinkError as e:
        raise HTTPException(status_code=400, detail=_link_error(e)) from e
    except SkillError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post(
    "/api/skills/link/add",
    dependencies=[Depends(refuse_on_device_listener)],
    response_model=SkillLinkAddResponse,
    response_model_exclude_unset=True,
)
def add_skill_link(request: Request, body: SkillLinkAddRequest) -> Dict[str, Any]:
    """Add the chosen skills behind a pasted link to ``~/.gaia/skills``.

    409 when the link no longer serves the version the preview pinned; 403
    for skills that ship code unless the request comes from this PC.
    """
    from gaia.skills.errors import SkillError
    from gaia.skills.link import SkillLinkChangedError, SkillLinkError, add_from_link

    if body.allow_code:
        # Their code runs with this user's permissions.
        require_local_pc(request)
    try:
        return add_from_link(
            body.url,
            body.names,
            allow_code=body.allow_code,
            force=body.force,
            pin=body.pin,
        ).to_dict()
    except SkillLinkChangedError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except SkillLinkError as e:
        raise HTTPException(status_code=400, detail=_link_error(e)) from e
    except SkillError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post(
    "/api/skills/package/preview",
    response_model=SkillLinkPreviewResponse,
    response_model_exclude_unset=True,
)
def preview_skill_package(
    request: Request,
    file: Optional[UploadFile] = File(None),
    path: Optional[str] = Form(None),
) -> Dict[str, Any]:
    """List and check the skills in a dropped zip, or a folder on this PC. Writes nothing.

    Send the zip as ``file``. ``path`` names a zip or folder on the PC running
    GAIA, so only that PC may send it. 422 ``not_a_skill`` when it holds none.
    The chat's model then reviews each skill in the background: poll its ``check_id``.
    """
    from gaia.skills.package import preview_package
    from gaia.skills.safety import chat_judge

    _require_person(request)
    _require_skill_files()
    with (
        _lemonade_errors(),
        _package_errors(),
        _package(request, file, path) as (where, name),
    ):
        return preview_package(where, name=name, judge=chat_judge()).to_dict()


@router.get(
    "/api/skills/package/checks/{check_id}",
    response_model=SkillCheckState,
    response_model_exclude_unset=True,
)
def get_skill_package_check(check_id: str, request: Request) -> Dict[str, Any]:
    """How the review of a previewed package is going. 404 once GAIA forgot it."""
    from gaia.skills.safety import board

    _require_person(request)
    state = board.get(check_id)
    if state is None:
        raise HTTPException(
            status_code=404,
            detail="GAIA no longer has this check. Add the file again to run it.",
        )
    done, checked = state
    return {"check_id": check_id, "done": done, "safety": checked.to_dict()}


class SkillReviewModel(WireModel):
    """The model that reads a dropped skill's files; ``hosted`` means off this PC."""

    model: str
    hosted: bool


@router.get(
    "/api/skills/package/reviewer",
    response_model=SkillReviewModel,
    response_model_exclude_unset=True,
)
def get_skill_reviewer(request: Request) -> Dict[str, Any]:
    """Which model will read a skill's files if one is dropped now."""
    from gaia.skills.safety import review_model

    _require_person(request)
    with _lemonade_errors():
        model, hosted = review_model()
    return {"model": model, "hosted": hosted}


@router.post(
    "/api/skills/package/add",
    response_model=SkillLinkAddResponse,
    response_model_exclude_unset=True,
)
def add_skill_package(
    request: Request,
    pin: str = Form(...),
    file: Optional[UploadFile] = File(None),
    path: Optional[str] = Form(None),
    names: Optional[List[str]] = Form(None),
    replace: Optional[List[str]] = Form(None),
    allow_code: bool = Form(False),
) -> Dict[str, Any]:
    """Add the chosen skills from a dropped zip, or a folder on this PC.

    ``allow_code`` turns on the code of a skill that passed the safety check. A
    skill that ships code and didn't pass is added with its code off.

    Send the same ``file`` or ``path`` as the preview, with its ``pin``: 409 when
    it holds something else now. ``replace`` names the skills whose installed copy
    from another source may be replaced; without it they are kept and listed in
    ``failed``.
    """
    from gaia.skills.package import add_package
    from gaia.skills.reviewed import finish_owed_checks

    _require_person(request)
    _require_skill_files()
    with _package_errors(), _package(request, file, path) as (where, name):
        result = add_package(
            where,
            names,
            pin=pin,
            allow_code=allow_code,
            replace=replace or (),
            name=name,
        ).to_dict()
    for skill in result["added"]:
        audit_approval(request, f"add skill {skill['name']} from {name}")
        _keep(request, skill["name"], f"Added from {name}")
        if skill["safety"]["why"] == "running":
            finish_owed_checks()
    return result


class SkillFilesSetting(WireModel):
    """Whether a person may add a skill from a file on this PC."""

    enabled: bool


class SkillFilesRequest(BaseModel):
    enabled: bool


@router.get(
    "/api/skills/files",
    response_model=SkillFilesSetting,
    response_model_exclude_unset=True,
)
def get_skill_files(request: Request) -> Dict[str, Any]:
    """Whether adding a skill from a file is on."""
    from gaia.config import GaiaConfig

    _require_person(request)
    return {"enabled": GaiaConfig.load().skill_files}


@router.put(
    "/api/skills/files",
    response_model=SkillFilesSetting,
    response_model_exclude_unset=True,
)
def set_skill_files(change: SkillFilesRequest, request: Request) -> Dict[str, Any]:
    """Turn adding a skill from a file on or off."""
    from gaia.config import GaiaConfig

    _require_person(request)
    GaiaConfig.save_key("skill_files", change.enabled)
    audit_approval(
        request, f"turn adding skills from files {'on' if change.enabled else 'off'}"
    )
    return {"enabled": change.enabled}


def _require_skill_files() -> None:
    """403 while adding a skill from a file is off."""
    from gaia.config import GaiaConfig

    if not GaiaConfig.load().skill_files:
        raise HTTPException(
            status_code=403,
            detail={
                "status": "skill_files_off",
                "message": (
                    "Adding a skill from a file is off. Turn it on in "
                    "Settings > Abilities > Skills."
                ),
            },
        )


@contextmanager
def _package(
    request: Request, file: Optional[UploadFile], path: Optional[str]
) -> Iterator[Tuple[Path, str]]:
    """The package a request names, as a path on this PC and what the person calls it."""
    from gaia.skills.link import MAX_DOWNLOAD_BYTES

    if (file is None) == (not path):
        raise HTTPException(
            status_code=422, detail="Send either a file or a path to add a skill from."
        )
    if file is None:
        require_local_pc(request)
        where = Path(path).expanduser()
        if not where.is_absolute():
            raise HTTPException(status_code=422, detail="Send the full path.")
        yield where, where.name
        return
    name = Path((file.filename or "package.zip").replace("\\", "/")).name
    with tempfile.TemporaryDirectory(prefix="gaia-skill-upload-") as tmp:
        where = Path(tmp) / "upload"
        size = 0
        with open(where, "wb") as out:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise HTTPException(
                        status_code=413, detail=f"{name} is too large to be a skill."
                    )
                out.write(chunk)
        yield where, name


@contextmanager
def _lemonade_errors() -> Iterator[None]:
    """503 when Lemonade can't say whether the reviewing model is hosted."""
    from gaia.llm.lemonade_client import LemonadeClientError

    try:
        yield
    except LemonadeClientError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@contextmanager
def _package_errors() -> Iterator[None]:
    from gaia.skills.errors import SkillError
    from gaia.skills.link import SkillLinkChangedError, SkillLinkError
    from gaia.skills.package import NotASkillError

    try:
        yield
    except NotASkillError as e:
        # The app checks a dropped file here first, then treats it as a document.
        raise HTTPException(
            status_code=422, detail={"status": "not_a_skill", "message": str(e)}
        ) from e
    except SkillLinkChangedError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except SkillLinkError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except SkillError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


def _link_error(e: Exception) -> Union[str, Dict[str, str]]:
    """*e* as the desktop app shows it: a missing link gets a remedy without a terminal.

    The app words a missing link itself, in the user's language, from ``link``.
    """
    from gaia.skills.link import APP_LOCAL_COPY_REMEDY, SkillLinkNotFoundError

    if isinstance(e, SkillLinkNotFoundError):
        detail = {
            "status": "link_not_found",
            "link": e.link,
            "message": f"{e} {APP_LOCAL_COPY_REMEDY}",
        }
        if e.hint:
            detail["hint"] = e.hint
        return detail
    return str(e)


class SkillAlwaysRun(WireModel):
    """One "Always run" kept for every chat; an empty ``action`` covers every change."""

    action: str
    all_changes: bool
    label: str
    granted_at: str
    via: str


class SkillSortedCommand(WireModel):
    """One command of an added skill, as it is sorted now."""

    id: str
    command: str
    kind: Literal["read", "change", "irreversible"]
    label: str
    template: str
    sorted_by_person: bool


class SkillLastCheck(WireModel):
    """The last safety check of an added skill; ``result`` is empty with none."""

    result: Literal["", "passed", "review", "blocked"]
    why: str
    detail: str
    model: str
    checked_at: str


class SkillAccess(WireModel):
    """What an added skill may do; ``level`` is empty for one nobody reviewed."""

    name: str
    level: Literal["", "off", "read-only", "read-write"]
    always_run: List[SkillAlwaysRun]
    commands: List[SkillSortedCommand]
    #: Whether the skill's own scripts may run.
    code_on: bool
    #: GAIA's own skills for the same service, and whether this one is used instead.
    overlaps: List[str]
    used_instead: bool
    safety: SkillLastCheck


class SkillUseInsteadRequest(BaseModel):
    """``chosen`` uses the added skill instead of GAIA's own for the same service."""

    chosen: bool


class SkillKindRequest(BaseModel):
    """``confirmed`` is the person's second yes, needed to call a command a read."""

    kind: Literal["read", "change", "irreversible"]
    confirmed: bool = False


class SkillLevelRequest(BaseModel):
    """``confirmed`` is the person's second yes, needed to raise to read-write."""

    level: Literal["off", "read-only", "read-write"]
    confirmed: bool = False


class SkillAlwaysRunRequest(BaseModel):
    """One reviewed ``action`` with the ``command_digest`` its card showed, or
    ``all_changes``."""

    action: str = ""
    command_digest: str = ""
    all_changes: bool = False


@contextmanager
def _access_errors() -> Iterator[None]:
    from gaia.skills.access import SkillAccessConfirmError, SkillChangedError
    from gaia.skills.errors import SkillError, SkillNotFoundError, SkillValidationError

    try:
        yield
    except SkillNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except SkillAccessConfirmError as e:
        raise HTTPException(
            status_code=409, detail={"status": "confirm", "message": str(e)}
        ) from e
    except SkillChangedError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except SkillValidationError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except SkillError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


def _skills_root() -> Path:
    from gaia.skills.manager import user_skills_dir

    return user_skills_dir()


def _require_person(request: Request) -> str:
    """This PC or an allowed paired device; who it was, for the record."""
    device = allowed_device(request)
    if device is None:
        require_local_pc(request)
        return "desktop"
    return device.device_id


def _keep(request: Request, name: str, text: str) -> None:
    """Add a person's change to the skill's activity list, with who made it."""
    from gaia.skills.activity import note

    note(_skills_root(), name, text, by=_require_person(request))


def _label(view: Dict[str, Any], action: Optional[str]) -> str:
    """What the person knows a command as; every change when *action* is empty."""
    if not action:
        return "all changes"
    return next((c["label"] for c in view["commands"] if c["id"] == action), action)


def deny_waiting_for_skill(name: str) -> None:
    """Close every approval card now waiting on a command of skill *name*."""
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui._chat_helpers import _active_sse_handlers

    for session_id, handler in list(_active_sse_handlers.items()):
        try:
            handler.deny_relay_for_skill(name)
        except SidecarError as e:
            # The agent re-reads the level before it runs anything, so it still refuses.
            logger.warning(
                "Couldn't close the waiting card in chat %s: %s", session_id[:8], e
            )


@router.get(
    "/api/skills/{name}/access",
    response_model=SkillAccess,
    response_model_exclude_unset=True,
)
def get_skill_access(name: str, request: Request) -> Dict[str, Any]:
    """An added skill's level and the "Always run"s kept for it."""
    from gaia.skills.access import get_access

    _require_person(request)
    with _access_errors():
        return get_access(_skills_root(), name)


@router.put(
    "/api/skills/{name}/access",
    response_model=SkillAccess,
    response_model_exclude_unset=True,
)
def set_skill_access(
    name: str, change: SkillLevelRequest, request: Request
) -> Dict[str, Any]:
    """Set an added skill's level for every chat, from its next command.

    Raising to read-write without ``confirmed`` is a 409 whose ``status`` is
    ``confirm``. Any other level also closes approvals waiting for the skill.
    """
    from gaia.skills.access import set_level

    _require_person(request)
    with _access_errors():
        view = set_level(_skills_root(), name, change.level, confirmed=change.confirmed)
    audit_approval(request, f"set skill {name} to {change.level}")
    _keep(request, name, f"Set to {change.level}")
    if change.level != "read-write":
        deny_waiting_for_skill(name)
    return view


@router.post(
    "/api/skills/{name}/always-run",
    response_model=SkillAccess,
    response_model_exclude_unset=True,
)
def keep_skill_always_run(
    name: str, grant: SkillAlwaysRunRequest, request: Request
) -> Dict[str, Any]:
    """Keep one "Always run" of an added skill for every chat."""
    from gaia.skills.access import keep_always_run

    via = _require_person(request)
    with _access_errors():
        view = keep_always_run(
            _skills_root(),
            name,
            action=grant.action,
            command_digest=grant.command_digest,
            all_changes=grant.all_changes,
            via=via,
        )
    audit_approval(
        request, f"always run {grant.action or 'every change'} of skill {name}"
    )
    _keep(request, name, f"Always run: {_label(view, grant.action)}")
    return view


@router.delete(
    "/api/skills/{name}/always-run",
    response_model=SkillAccess,
    response_model_exclude_unset=True,
)
def drop_skill_always_run(
    name: str,
    request: Request,
    action: Optional[str] = None,
    all_changes: bool = False,
) -> Dict[str, Any]:
    """Remove one kept "Always run" (``?action=`` or ``?all_changes=true``), or all."""
    from gaia.skills.access import drop_always_run

    _require_person(request)
    with _access_errors():
        view = drop_always_run(
            _skills_root(), name, action=action, all_changes=all_changes
        )
    what = _label(view, action) if action or all_changes else "everything"
    _keep(request, name, f"Ask again: {what}")
    return view


@router.put(
    "/api/skills/{name}/commands/{command_id}",
    response_model=SkillAccess,
    response_model_exclude_unset=True,
)
def sort_skill_command(
    name: str, command_id: str, change: SkillKindRequest, request: Request
) -> Dict[str, Any]:
    """Move one command of an added skill between its reads and its changes.

    Calling it a read without ``confirmed`` is a 409 whose ``status`` is ``confirm``.
    """
    from gaia.skills.access import describe
    from gaia.skills.reviewed import set_command_kind

    _require_person(request)
    with _access_errors():
        entry = set_command_kind(
            _skills_root(), name, command_id, change.kind, confirmed=change.confirmed
        )
    audit_approval(request, f"sort {command_id} of skill {name} as {change.kind}")
    view = describe(entry)
    _keep(request, name, f"{_label(view, command_id)}: sorted as {change.kind}")
    return view


@router.put(
    "/api/skills/{name}/use-instead",
    response_model=SkillAccess,
    response_model_exclude_unset=True,
)
def use_skill_instead(
    name: str, choice: SkillUseInsteadRequest, request: Request
) -> Dict[str, Any]:
    """Use an added skill instead of GAIA's own for the same service, or go back."""
    from gaia.skills.access import describe
    from gaia.skills.overlap import use_instead

    _require_person(request)
    with _access_errors():
        entry = use_instead(_skills_root(), name, choice.chosen)
    audit_approval(
        request, f"use {'skill ' + name if choice.chosen else 'the built-in'} instead"
    )
    own = " and ".join(entry.overlaps)
    _keep(
        request,
        name,
        f"Used instead of {own}" if choice.chosen else f"{own} used again",
    )
    return describe(entry)


@router.post(
    "/api/skills/{name}/check",
    response_model=SkillAccess,
    response_model_exclude_unset=True,
)
def check_skill_again(name: str, request: Request) -> Dict[str, Any]:
    """Run an added skill's safety check again now; answers when it is done."""
    from gaia.skills.access import get_access
    from gaia.skills.reviewed import recheck
    from gaia.skills.safety import chat_judge

    _require_person(request)
    with _lemonade_errors(), _access_errors():
        recheck(_skills_root(), name, chat_judge())
        return get_access(_skills_root(), name)


class SkillCodeTrust(WireModel):
    """Whether the skill's own scripts may run now, and what the check said if not."""

    name: str
    trusted: bool
    verdict: str
    reason: str
    findings: List[str]


@router.post(
    "/api/skills/{name}/trust-code",
    response_model=SkillCodeTrust,
    response_model_exclude_unset=True,
)
def trust_skill_code(name: str, request: Request) -> Dict[str, Any]:
    """Let an added skill's scripts run, once its safety check passed.

    Any other result leaves the skill installed without its scripts and says why.
    For a skill added from a file the yes is kept, so a later pass turns them on. When
    its check is still owed, it starts now and ``verdict`` is ``CHECKING``: read
    ``GET /api/skills/{name}/access`` until its ``safety.why`` is no longer ``running``.
    """
    from gaia.skills.errors import SkillError, SkillNotFoundError
    from gaia.skills.reviewed import trust_code
    from gaia.skills.safety import chat_judge

    _require_person(request)
    try:
        with _lemonade_errors():
            result = trust_code(name, judge=chat_judge)
    except SkillNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except SkillError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if result.verdict == "CHECKING":
        said, kept = "check", "Code checked again"
    elif result.promoted:
        said, kept = "trust", "Code turned on"
    else:
        said, kept = "refuse to trust", "Code left off"
    audit_approval(request, f"{said} the code of skill {name}")
    _keep(request, name, kept)
    return {
        "name": result.name,
        "trusted": result.promoted,
        "verdict": result.verdict,
        "reason": result.reason,
        "findings": list(result.findings),
    }


class SkillRemoved(WireModel):
    removed: str


@router.delete(
    "/api/skills/{name}",
    response_model=SkillRemoved,
    response_model_exclude_unset=True,
)
def remove_skill(name: str, request: Request) -> Dict[str, Any]:
    """Remove a skill from ``~/.gaia/skills``; bundled skills are refused."""
    from gaia.skills.errors import SkillError, SkillNotFoundError
    from gaia.skills.install import remove_skill as remove

    _require_person(request)
    try:
        removed = remove(name)
    except SkillNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except SkillError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    audit_approval(request, f"remove skill {removed.name}")
    deny_waiting_for_skill(removed.name)
    return {"removed": removed.name}


# ---------------------------------------------------------------------------
# Per-skill preferences (gaia.skills.preferences) — local to this machine.
# ---------------------------------------------------------------------------


def _preference_store():
    from gaia.skills.preferences import SkillPreferenceStore

    return SkillPreferenceStore()


def _preference_schema(name: str) -> Any:
    """The skill's ``preferences.schema.json``, or None when it ships none.

    Writes are validated against it, so the skill has to be found here: the
    UI does not save a preference it cannot check.
    """
    from gaia.skills.errors import SkillError
    from gaia.skills.manager import SkillManager
    from gaia.skills.preferences import load_schema

    try:
        return load_schema(SkillManager().load(name).directory)
    except SkillError as local_error:
        bundled = {s.get("name") for s in _skills_from_agent().get("skills", [])}
        if name not in bundled:
            raise HTTPException(status_code=404, detail=str(local_error)) from (
                local_error
            )
        return None


class SkillPreferences(WireModel):
    """A skill's saved preferences, keyed as its preferences schema names them."""

    skill: str
    preferences: Dict[str, Any]


class SkillPreferencesList(WireModel):
    """Every skill with saved preferences."""

    skills: List[SkillPreferences]


class SkillPreferencesReset(WireModel):
    """``reset`` is false when the skill had nothing saved."""

    skill: str
    reset: bool


@router.get(
    "/api/skills/preferences",
    response_model=SkillPreferencesList,
    response_model_exclude_unset=True,
)
def list_skill_preferences() -> Dict[str, Any]:
    """Every skill with saved preferences."""
    from gaia.skills.errors import SkillError

    try:
        return {"skills": _preference_store().list()}
    except SkillError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get(
    "/api/skills/{name}/preferences",
    response_model=SkillPreferences,
    response_model_exclude_unset=True,
)
def get_skill_preferences(name: str) -> Dict[str, Any]:
    """One skill's saved preferences (``{}`` when none)."""
    from gaia.skills.errors import SkillError

    try:
        return {"skill": name, "preferences": _preference_store().get(name)}
    except SkillError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.put(
    "/api/skills/{name}/preferences",
    response_model=SkillPreferences,
    response_model_exclude_unset=True,
)
def update_skill_preferences(name: str, changes: Dict[str, Any]) -> Dict[str, Any]:
    """Merge *changes* into a skill's preferences; a ``null`` value removes a key."""
    from gaia.skills.errors import SkillError

    schema = _preference_schema(name)
    try:
        saved = _preference_store().update(name, changes, schema=schema)
    except SkillError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"skill": name, "preferences": saved}


@router.delete(
    "/api/skills/{name}/preferences",
    response_model=SkillPreferencesReset,
    response_model_exclude_unset=True,
)
def reset_skill_preferences(name: str) -> Dict[str, Any]:
    """Forget every saved preference of a skill."""
    from gaia.skills.errors import SkillError

    try:
        removed = _preference_store().reset(name)
    except SkillError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"skill": name, "reset": removed}
