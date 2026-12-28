# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Local Developer controls. Publication, execution and preview are never chat tools."""

from __future__ import annotations

import logging
from concurrent.futures import Future
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from gaia import developer_mode
from gaia.engineering import candidate, checks, preflight, publication, visual
from gaia.engineering.findings import Finding, Findings
from gaia.engineering.observations import Proposals
from gaia.engineering.repairs import Repairs, can_correct, failure_reason
from gaia.engineering.self_test import SelfTests
from gaia.engineering.service import EngineeringService
from gaia.ui import security


class _DeveloperRoute(APIRoute):
    """Refuse before reading a body. Never reflect feedback or subprocess errors to the UI."""

    def get_route_handler(self):
        run = super().get_route_handler()

        async def local(request: Request):
            security.require_local_pc(request)
            security.require_ui_header(request)
            try:
                developer_mode.require()
                response = await run(request)
            except HTTPException:
                raise
            except PermissionError:
                raise HTTPException(
                    403, "Developer action is disabled or permission changed"
                ) from None
            except (RequestValidationError, ValueError):
                raise HTTPException(
                    422, "Invalid developer request or changed repair"
                ) from None
            except (OSError, RuntimeError):
                raise HTTPException(
                    409, "Developer action failed. Check prerequisites and retry."
                ) from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return local


router = APIRouter(
    prefix="/api/developer", tags=["developer"], route_class=_DeveloperRoute
)


def _repairs(request: Request):
    developer_mode.require()
    return Repairs(
        EngineeringService(developer_mode=True),
        workers=request.app.state.developer_workers,
    )


class _Form(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DeveloperFeedback(_Form):
    text: str = Field(min_length=1, max_length=4096)
    previous: str | None = Field(default=None, max_length=64)


class DeveloperFinding(_Form):
    code: str = Field(max_length=64)


class DeveloperRepair(DeveloperFinding):
    allow_code: StrictBool


class DeveloperProposals(_Form):
    enabled: StrictBool


class _Execute(_Form):
    allow_code: Literal[True]

    @field_validator("allow_code", mode="before")
    @classmethod
    def require_explicit_grant(cls, value):
        if value is not True:
            raise ValueError("Confirm local execution")
        return value


class DeveloperSuite(_Execute):
    suite: Literal["quick", "ui", "all"]
    repair: StrictBool = False


class DeveloperRevision(_Execute):
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")


class DeveloperCorrection(DeveloperRevision):
    confirmation: Literal["CORRECT"]


class DeveloperPublish(_Form):
    approval: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmation: Literal["PUBLISH"]


def _public_status(record):
    # Do not expose authorization material or a local path to the panel.
    fields = (
        "fix_id",
        "finding",
        "status",
        "coder",
        "automatic",
        "revision",
        "attempts",
        "duration_s",
        "changed",
        "checks",
        "check_seconds",
        "scenes",
        "pr",
    )
    result = {key: record[key] for key in fields if key in record}
    if reason := failure_reason(record):
        result["reason"] = reason
    if can_correct(record):
        result["can_correct"] = True
    if publication.needs_reconciliation(record):
        result.update(needs_reconciliation=True, checks=[], scenes=[])
    return result


@router.get("/status")
def status(request: Request, repairs=Depends(_repairs)):
    return dict(
        readiness=preflight.readiness(),
        proposals=Proposals(repairs).status(),
        findings=Findings(repairs.service.root).list(),
        self_tests=SelfTests(repairs).list(),
        repairs=[_public_status(item) for item in repairs.list()],
        preview=request.app.state.developer_preview.status(),
    )


@router.post("/doctor")
def doctor():
    return preflight.readiness(check_github=True)


@router.post("/proposals")
def proposals(form: DeveloperProposals, repairs=Depends(_repairs)):
    return Proposals(repairs).configure(form.enabled)


@router.post("/feedback")
def feedback(form: DeveloperFeedback, repairs=Depends(_repairs)):
    previous = Finding.from_code(form.previous) if form.previous else None
    event = Finding.feedback(form.text, previous)
    Findings(repairs.service.root).record([event])
    return event.summary()


@router.post("/dismiss")
def dismiss(form: DeveloperFinding, repairs=Depends(_repairs)):
    Proposals(repairs).dismiss(form.code)
    return {"dismissed": True}


@router.post("/self-test")
def self_test(form: DeveloperSuite, repairs=Depends(_repairs)):
    if form.repair and developer_mode.saved_coder() != developer_mode.CODER_GAIA:
        raise ValueError("Select GAIA to run repairs")
    return SelfTests(repairs).start(form.suite, repair=form.repair)


@router.post("/repair")
def repair(form: DeveloperRepair, repairs=Depends(_repairs)):
    finding = Finding.from_code(form.code)
    if developer_mode.saved_coder() != developer_mode.CODER_GAIA:
        raise ValueError("Select GAIA to run repairs")
    if form.code not in {
        item["code"] for item in Findings(repairs.service.root).list()
    }:
        raise ValueError("Review a current finding first")
    return repairs.start(
        finding,
        developer_mode.CODER_GAIA,
        developer_mode.saved_coder_model(),
        run_tests=form.allow_code,
    )


@router.get("/repairs/{key}/review")
def review(key: str, repairs=Depends(_repairs)):
    return candidate.current(repairs, key).review()


def _start_reviewed(repairs, action, *args):
    """Wait only for revision validation and the durable job claim, not a full build."""
    accepted = Future()

    def started(record):
        accepted.set_result(_public_status(record))

    def work():
        try:
            action(*args, started=started)
            if not accepted.done():
                raise RuntimeError("Developer action did not start")
        except Exception as exc:
            if not accepted.done():
                # Stale diffs and missing grants still fail this HTTP request.
                accepted.set_exception(exc)
            else:
                # The action has recorded its failure. Do not log a provider
                # response, local path or any part of the test output.
                logging.getLogger(__name__).warning(
                    "Developer action stopped. Check the repair status."
                )

    repairs.workers.start("gaia-reviewed-repair", work)
    return accepted.result()


@router.post("/repairs/{key}/verify", status_code=202)
def verify(key: str, form: DeveloperRevision, repairs=Depends(_repairs)):
    return _start_reviewed(repairs, checks.verify, repairs, key, form.revision)


@router.post("/repairs/{key}/correct", status_code=202)
def correct(key: str, form: DeveloperCorrection, repairs=Depends(_repairs)):
    return _start_reviewed(repairs, repairs.correct, key, form.revision)


@router.post("/repairs/{key}/preview")
def preview(
    key: str, form: DeveloperRevision, request: Request, repairs=Depends(_repairs)
):
    return request.app.state.developer_preview.start(repairs, key, form.revision)


@router.post("/repairs/{key}/open")
def open_preview(key: str, request: Request, repairs=Depends(_repairs)):
    return {"url": request.app.state.developer_preview.open(repairs, key)}


@router.post("/preview/stop")
def stop_preview(request: Request):
    request.app.state.developer_preview.stop()
    return {"stopped": True}


@router.post("/repairs/{key}/submission")
def submission(key: str, repairs=Depends(_repairs)):
    """Contact GitHub to check the account and show the exact proposed submission."""
    return publication.preview(repairs, key)


@router.post("/repairs/{key}/reconcile")
def reconcile(key: str, repairs=Depends(_repairs)):
    return _public_status(publication.reconcile(repairs, key))


@router.post("/repairs/{key}/publish")
def publish(key: str, form: DeveloperPublish, repairs=Depends(_repairs)):
    return _public_status(publication.publish(repairs, key, form.approval))


@router.get("/screens/{kind}/{key}/{scene}", response_class=FileResponse)
def screen(
    kind: Literal["repairs", "tests"], key: str, scene: str, repairs=Depends(_repairs)
):
    records = repairs if kind == "repairs" else SelfTests(repairs)
    record = records.get(key)
    if scene not in {item["scene"] for item in record.get("scenes", [])}:
        raise HTTPException(404, "Screenshot unavailable")
    folder = records.root / key
    if kind == "repairs":
        revision = record.get("revision")
        if not isinstance(revision, str) or not candidate.SHA.fullmatch(revision):
            raise HTTPException(404, "Screenshot unavailable")
        folder /= revision
    return FileResponse(visual.screenshot(folder, scene), media_type="image/png")
