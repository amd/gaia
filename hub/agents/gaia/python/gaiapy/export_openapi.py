# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Export the native sidecar's machine-readable contract from the checkout.

Run python -m gaiapy.export_openapi [--check]. FastAPI translates type
declarations to OpenAPI. These signatures have no serving implementation.
The published operations are checked against the C++ HTTP registrations.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import APIRouter, FastAPI, Query
from fastapi.responses import StreamingResponse
from gaiapy import _api_models as models
from gaiapy import caller_auth
from pydantic import Field, field_validator, model_serializer, model_validator
from pydantic.json_schema import SkipJsonSchema

AGENT_ID = "gaia"
ARTIFACT_PATH = Path(__file__).resolve().parents[1] / "openapi.gaia.json"
NATIVE_SOURCE = ARTIFACT_PATH.parents[4] / "cpp/agents/gaiacpp/sidecar.cpp"
OPENAPI_TITLE = "GAIA Agent API"
OPENAPI_DESCRIPTION = (
    "GAIA native agent HTTP API. The version is the minimum complete contract. "
    "Use /version capabilities to discover additional features."
)


_MAX_REVISION = (1 << 63) - 1


class _DocumentReference(models._Strict):
    document_id: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[^\x00]+$",
        description="Library identifier of up to 128 UTF-8 bytes.",
    )
    revision: int = Field(strict=True, gt=0, le=_MAX_REVISION)

    @field_validator("document_id")
    @classmethod
    def _document_id_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 128:
            raise ValueError("document_id exceeds 128 UTF-8 bytes")
        return value


class DocumentRevision(_DocumentReference):
    """A condition on an existing attachment, with no upload lease."""

    path: str = Field(min_length=1, pattern=r"^[^\x00]+$")


class QueryRequest(models.QueryRequest):
    model_config = {
        "json_schema_extra": {
            "dependentRequired": {
                "document_revisions": ["documents", "surface", "session_id"]
            }
        }
    }
    document_revisions: (
        Annotated[List[DocumentRevision], Field(min_length=1, max_length=16)]
        | SkipJsonSchema[None]
    ) = Field(
        default_factory=lambda: None,
        description=(
            "Require document_revisions_v1. For an interactive, non-private agent_ui "
            "chat, list the exact managed paths from documents. Paths, IDs and "
            "revisions must each be distinct. Omit for ordinary requests."
        ),
    )
    model: Optional[str] = Field(
        default=None, description="Model ID on the configured server for this turn."
    )
    provider: Optional[Literal["lemonade", "local"]] = Field(
        default=None, description="Use the configured Lemonade backend."
    )
    vision_model: Optional[str] = Field(
        default=None, min_length=1, description="Model ID for image analysis this turn."
    )
    vision_unavailable: Optional[str] = Field(
        default=None,
        min_length=1,
        description="Reason image analysis is unavailable, in place of vision_model.",
    )
    reasoning_effort: Optional[str] = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_-]{0,31}$",
        description="Model-specific effort such as low or high. Omit or send null to use the launch setting.",
    )
    run_id: str = Field(
        pattern=r"^[A-Za-z0-9_.:-]{1,128}$",
        description="Unique run identifier. Use a UUID for compatibility with older clients.",
    )
    ctx_size: Optional[int] = Field(
        default=None,
        ge=1024,
        le=2147483647,
        description="Model context window for this turn, in tokens.",
    )
    allowed_tools: Optional[List[str]] = Field(
        default=None,
        min_length=1,
        description="Only offer tools matching these globs for this one-shot request. Normal permission checks still apply.",
    )

    @field_validator("run_id")
    @classmethod
    def _run_id_is_uuid(cls, v: str) -> str:
        # Native session IDs also accept short identifiers matching the field pattern.
        return v

    @model_validator(mode="after")
    def _per_turn_constraints(self):
        if self.vision_model and self.vision_unavailable:
            raise ValueError("send vision_model or vision_unavailable, not both")
        if self.allowed_tools and self.session_id:
            raise ValueError("allowed_tools applies only to one-shot requests")
        if "document_revisions" in self.model_fields_set:
            entries = self.document_revisions
            if (
                not entries
                or not self.session_id
                or self.surface != "agent_ui"
                or self.memory == "private"
                or self.can_answer_questions is False
            ):
                raise ValueError("document_revisions requires a regular desktop chat")
            if not {entry.path for entry in entries}.issubset(self.documents or []):
                raise ValueError("Every document revision must name an attachment")
            for field in ("path", "document_id", "revision"):
                if len({getattr(entry, field) for entry in entries}) != len(entries):
                    raise ValueError(f"Duplicate document {field}")
        return self

    @model_serializer(mode="wrap")
    def _omit_unset_revisions(self, handler):
        result = handler(self)
        if self.document_revisions is None:
            result.pop("document_revisions", None)
        return result


class QueryRespondRequest(models._Strict):
    request_id: str = Field(min_length=1)
    value: str = Field(
        min_length=1,
        max_length=8192,
        pattern=r"\S",
        description="Non-sensitive answer to the pending question, up to 8192 UTF-8 bytes.",
    )


class QueryFollowUpResponse(models.QueryFollowUpResponse):
    tracks_taken: Literal[True]


class Capabilities(models._Strict):
    # New capabilities may be advertised independently of the contract version.
    model_config = {
        "extra": "allow",
        "json_schema_extra": {
            "dependentRequired": {
                "document_preparation_v1": ["document_preparation_host"],
                "document_preparation_host": ["document_preparation_v1"],
                "document_revisions_v1": [
                    "document_preparation_v1",
                    "document_preparation_host",
                ],
            }
        },
    }
    one_shot_fields: List[str]
    vision_model: bool
    reasoning_effort: bool
    ctx_size: bool
    workspace_folders: bool
    workspace_commands_ask: Optional[
        Literal["blocked", "not_installed", "unsupported_os"]
    ]
    turns_complete: bool
    end_session: bool
    document_preparation_v1: Literal[True] | SkipJsonSchema[None] = Field(
        default_factory=lambda: None,
        description="This sidecar can prepare a desktop library upload for attached chats.",
    )
    document_revisions_v1: Literal[True] | SkipJsonSchema[None] = Field(
        default_factory=lambda: None,
        description="Queries can require exact library revisions before reading attachments.",
    )
    document_preparation_host: (
        Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")] | SkipJsonSchema[None]
    ) = Field(
        default_factory=lambda: None,
        description="Identifies this process. A different value invalidates existing preparation leases.",
    )

    @model_validator(mode="before")
    @classmethod
    def _check_preparation_host(cls, data):
        # Older hosts can prepare documents without checking revisions on a query.
        if isinstance(data, dict) and "document_revisions_v1" in data:
            if (
                data["document_revisions_v1"] is not True
                or data.get("document_preparation_v1") is not True
            ):
                raise ValueError(
                    "Document revisions require preparation and its host marker"
                )
        # Never coerce 1 to a capability flag.
        if (
            isinstance(data, dict)
            and (
                "document_preparation_v1" in data or "document_preparation_host" in data
            )
            and (
                data.get("document_preparation_v1") is not True
                or not isinstance(data.get("document_preparation_host"), str)
            )
        ):
            raise ValueError(
                "Document preparation requires the host marker and capability together"
            )
        return data

    @model_serializer(mode="wrap")
    def _omit_unadvertised_controls(self, handler):
        # An older or restricted sidecar omits these keys entirely. Other
        # controls such as workspace_commands_ask can legitimately be null.
        result = handler(self)
        if self.document_revisions_v1 is None:
            result.pop("document_revisions_v1", None)
        if self.document_preparation_v1 is None:
            result.pop("document_preparation_v1", None)
            result.pop("document_preparation_host", None)
        return result


class HarnessSettings(models._Strict):
    memory: bool
    web: bool
    skills: bool
    documents: bool
    vision: bool
    media: bool
    file_tools: Optional[bool] = None
    browser: Optional[bool] = None
    scratchpad: Optional[bool] = None
    step_list: Optional[bool] = None
    image_generation: Optional[bool] = None
    image_editing: Optional[bool] = None
    mesh_generation: Optional[bool] = None
    audio_generation: Optional[bool] = None
    max_helpers: Optional[int]
    ctx_size: int


class VersionInfo(models._Strict):
    apiVersion: str
    capabilities: Capabilities
    harness_settings: HarnessSettings


class ServerVersion(VersionInfo):
    agentVersion: str


class AgentVersion(VersionInfo):
    version: str
    agent: Literal["gaia"]


class ToolDecisionRequest(models._Strict):
    decision: Literal["allow", "deny", "always", "always_changes", "timeout"] = Field(
        description=(
            "Use always only for the advertised always_scope. Use always_changes only "
            "for an explicitly selected changes_scope. Send timeout if nobody answered."
        )
    )
    confirm_id: Optional[str] = Field(
        default=None,
        description="Repeat the pending confirmation's id to reject stale answers.",
    )


class MemoryEdit(models._Strict):
    content: str = Field(min_length=1)


class NewMemory(MemoryEdit):
    category: str = "fact"
    entity: Optional[str] = None
    sensitive: bool = False
    due_at: Optional[str] = None


class MemoryChange(models._Strict):
    id: str
    status: Literal["created", "updated", "deleted"]


class DocumentUpload(_DocumentReference):
    """A desktop upload handle. The full JSON request is limited to 1024 bytes."""

    lease: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description="Opaque lease held by the desktop backend. Never send it to a model.",
        json_schema_extra={"writeOnly": True},
    )


class DocumentProgress(models._Strict):
    model_config = {
        "json_schema_extra": {
            "dependentRequired": {"done": ["total"], "total": ["done"]}
        }
    }
    revision: int = Field(gt=0, le=_MAX_REVISION)
    state: Literal[
        "queued", "running", "paused", "ready", "failed", "cancelled", "expired"
    ]
    source_closed: bool = Field(
        description="Whether the host has released this upload's checked copy."
    )
    stage: Optional[
        Literal[
            "checking",
            "reading",
            "chunking",
            "embedding",
            "validating",
            "indexing",
            "finishing",
        ]
    ] = None
    done: Optional[int] = Field(default=None, ge=0)
    total: Optional[int] = Field(default=None, gt=0)


class AgentEvent(models._Strict):
    session_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")
    source: str
    payload: str


class EventReceipt(models._Strict):
    session_id: str
    queued: Literal[True]
    delivery: Literal["running", "next_turn"]


router = APIRouter()


@router.post(
    "/events",
    responses={
        400: {"description": "Invalid event"},
        404: {"description": "Unknown session"},
        409: {"description": "Inbox full"},
    },
)
async def post_event(body: AgentEvent) -> EventReceipt:
    """Queue input for an existing session without starting a turn."""
    raise RuntimeError("Schema only")


_UPLOAD_ERRORS = {
    400: {"description": "Expected a loopback host"},
    401: {"description": "Sidecar authentication required"},
    403: {"description": "Origin or document policy does not allow preparation"},
    404: {"description": "Unknown upload or preparation"},
    413: {"description": "Request exceeds 1024 bytes"},
    422: {"description": "Invalid document ID, revision or lease"},
    503: {"description": "Could not verify the upload or search settings"},
}


@router.post(
    "/document-preparations/prepare",
    responses={
        **_UPLOAD_ERRORS,
        202: {"model": DocumentProgress, "description": "Source still in use"},
        409: {"description": "Requires a running local model server"},
        429: {"description": "Preparation queue full"},
    },
)
async def prepare_document(body: DocumentUpload) -> DocumentProgress:
    """Start or join a desktop upload. A repeated request cannot restart a terminal job."""
    raise RuntimeError("Schema only")


@router.post("/document-preparations/status", responses=_UPLOAD_ERRORS)
async def document_status(body: DocumentUpload) -> DocumentProgress:
    """Read progress without starting work. A missing job does not confirm closure."""
    raise RuntimeError("Schema only")


@router.post(
    "/document-preparations/cancel",
    responses={
        **_UPLOAD_ERRORS,
        429: {"description": "Preparation queue full"},
    },
)
async def cancel_document(body: DocumentUpload) -> DocumentProgress:
    """Cancel an upload for all waiters. Stopping one chat uses the query route."""
    raise RuntimeError("Schema only")


@router.post("/memory")
async def create_memory(body: NewMemory) -> MemoryChange:
    """Remember one item in the local store."""
    raise RuntimeError("Schema only")


@router.put("/memory/{id}", responses={404: {"description": "Unknown memory"}})
async def update_memory(id: str, body: MemoryEdit) -> MemoryChange:
    """Replace the text of a saved memory."""
    raise RuntimeError("Schema only")


@router.delete("/memory/{id}", responses={404: {"description": "Unknown memory"}})
async def forget_memory(id: str) -> MemoryChange:
    """Remove a saved memory."""
    raise RuntimeError("Schema only")


@router.get("/init")
async def init() -> Dict[str, Any]:
    """Readiness preflight — the row data the TUI's preflight screen renders."""
    raise RuntimeError("Schema only")


@router.get("/memory")
async def memory(
    limit: int = Query(300, ge=1, le=1000),
    q: str = Query("", description="Keyword search"),
    category: str = Query("", description="Only include this memory category"),
) -> Dict[str, Any]:
    """The ``/memory`` view's snapshot, for the daemon transport."""
    raise RuntimeError("Schema only")


@router.get("/skills")
async def skills() -> Dict[str, Any]:
    """The skills this agent can load, for the Agent UI's Skills settings."""
    raise RuntimeError("Schema only")


@router.post(
    "/query", response_class=StreamingResponse, responses=models._QUERY_SSE_RESPONSES
)
async def query(request: QueryRequest):
    """Run the flagship agent loop for one request, streaming canonical SSE."""
    raise RuntimeError("Schema only")


@router.post("/query/{run_id}/cancel", response_model=models.QueryCancelResponse)
async def cancel_query(run_id: str) -> models.QueryCancelResponse:
    """Ask a live run to stop."""
    raise RuntimeError("Schema only")


@router.post("/query/{run_id}/respond", response_model=models.QueryRespondResponse)
async def respond_to_query(
    run_id: str, body: QueryRespondRequest
) -> models.QueryRespondResponse:
    """Deliver a user's answer to a mid-run ``needs_input`` question."""
    raise RuntimeError("Schema only")


@router.post("/query/{run_id}/followup", response_model=QueryFollowUpResponse)
async def followup_to_query(
    run_id: str, body: models.QueryFollowUpRequest
) -> QueryFollowUpResponse:
    """Hand a live run something the user typed after it started."""
    raise RuntimeError("Schema only")


@router.post(
    "/query/{run_id}/tool_decision", response_model=models.ToolDecisionResponse
)
async def tool_decision(run_id: str, body: ToolDecisionRequest):
    """Answer a ``needs_confirmation`` while the agent is still parked on it."""
    raise RuntimeError("Schema only")


@router.post("/sessions/{session_id}/bypass", response_model=models.BypassResponse)
async def set_bypass(session_id: str, body: models.BypassRequest):
    """Turn full access on or off for a session."""
    raise RuntimeError("Schema only")


@router.post(
    "/sessions/{session_id}/workspace", response_model=models.WorkspaceResponse
)
async def set_workspace(session_id: str, body: models.WorkspaceRequest):
    """Turn workspace access on or off for a session."""
    raise RuntimeError("Schema only")


@router.post("/sessions/{session_id}/internet", response_model=models.InternetResponse)
async def set_internet(session_id: str, body: models.InternetRequest):
    """Change the session's Internet filter from the next tool call."""
    raise RuntimeError("Schema only")


@router.get("/sessions/{session_id}/grants", response_model=models.GrantsResponse)
async def list_grants(session_id: str) -> models.GrantsResponse:
    """The calls the user answered "always" to in this session, so far."""
    raise RuntimeError("Schema only")


@router.get("/sessions/{session_id}/tools", response_model=models.ToolsResponse)
async def list_tools(session_id: str) -> models.ToolsResponse:
    """The tools the session's agent can call now, skills loaded so far included."""
    raise RuntimeError("Schema only")


@router.delete("/sessions/{session_id}", response_model=models.SessionDeletedResponse)
async def delete_session(session_id: str) -> models.SessionDeletedResponse:
    """End a session and close its agent, stopping its MCP servers."""
    raise RuntimeError("Schema only")


@router.delete("/sessions/{session_id}/grants", response_model=models.GrantsResponse)
async def revoke_grants(
    session_id: str, key: Optional[str] = None
) -> models.GrantsResponse:
    """Revoke one "always" answer (``?key=``), or all of them."""
    raise RuntimeError("Schema only")


def native_version(source: str) -> str:
    found = re.search(r'\bkApiVersion\s*=\s*"([0-9.]+)"', source)
    if not found:
        raise ValueError("Cannot read the native HTTP contract version")
    return found.group(1)


def native_operations(source: str):
    """Turn httplib's literal and regex registrations into comparable paths."""
    registration = re.compile(
        r'^\s*server_\.(Get|Post|Put|Delete|Patch)\(\s*(?:R"\(([^"]+)\)"|"([^"]+)")',
        re.MULTILINE,
    )
    for match in registration.finditer(source):
        method, pattern, literal = match.groups()
        path = pattern or literal
        if pattern:
            # A final group of literal alternatives registers one operation
            # per verb. Leave any more complex pattern to the drift check.
            choices = re.fullmatch(r"(.+/)\(([a-z_]+(?:\|[a-z_]+)+)\)", path)
            if choices:
                for action in choices[2].split("|"):
                    yield choices[1] + action, method.lower()
                continue
            if "/query/" in path:
                key = "run_id"
            elif "/sessions/" in path:
                key = "session_id"
            else:
                key = "id"
            path = path.replace("([^/]+)", "{" + key + "}")
        yield path, method.lower()


def build_app():
    """Build the schema with no daemon, model, credentials or live handlers."""
    api_version = native_version(NATIVE_SOURCE.read_text(encoding="utf-8"))
    app = FastAPI(
        title=OPENAPI_TITLE,
        version=api_version,
        description=OPENAPI_DESCRIPTION,
        docs_url=None,
    )

    @app.get("/health", include_in_schema=True)
    async def health() -> Dict[str, Any]:
        return {"status": "ok", "service": f"gaia-agent-{AGENT_ID}", "active_runs": 0}

    @app.get("/version", include_in_schema=True)
    async def version() -> ServerVersion:
        raise RuntimeError("Schema only")

    @app.get(f"/v1/{AGENT_ID}/version", include_in_schema=True)
    async def agent_version() -> AgentVersion:
        raise RuntimeError("Schema only")

    app.include_router(router, prefix=f"/v1/{AGENT_ID}")

    caller_auth.install_openapi_security(app)
    return app


def build_spec() -> Dict[str, Any]:
    """Return the OpenAPI document for the ``/v1/gaia/*`` routes as a dict."""
    spec = build_app().openapi()
    published = {(p, m) for p, methods in spec["paths"].items() for m in methods}
    native = set(native_operations(NATIVE_SOURCE.read_text(encoding="utf-8")))
    if published != native:
        raise ValueError(
            f"Native API mismatch. Missing operations {sorted(native - published)}, "
            f"obsolete operations {sorted(published - native)}"
        )
    # FastAPI casts numeric bounds to float. Rounding INT64_MAX up would
    # tell clients that the first invalid revision can be submitted.
    schemas = spec["components"]["schemas"]
    # FastAPI represents dependentRequired entries as sets. Keep their order
    # stable across hash seeds so a fresh process produces the same artifact.
    for schema in schemas.values():
        for dependencies in schema.get("dependentRequired", {}).values():
            dependencies.sort()
    for name in ("DocumentUpload", "DocumentProgress", "DocumentRevision"):
        schemas[name]["properties"]["revision"]["maximum"] = _MAX_REVISION
    return spec


def render(spec: Dict[str, Any]) -> str:
    """Serialize a spec to the canonical on-disk form (stable, diff-friendly)."""
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_artifact(path: Path = ARTIFACT_PATH) -> Path:
    """Generate the spec and write it to ``path``. Returns the path written."""
    path.write_text(render(build_spec()), encoding="utf-8")
    return path


def check_artifact(path: Path = ARTIFACT_PATH) -> bool:
    """Return True iff the committed artifact matches a freshly built spec.

    Used by CI and the contract test to detect drift. Reads the committed file
    and compares against the canonical render — never rewrites it.
    """
    if not path.exists():
        return False
    return path.read_text(encoding="utf-8") == render(build_spec())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Export or verify the gaia sidecar REST OpenAPI artifact."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if the committed artifact is stale (no write).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ARTIFACT_PATH,
        help=f"Artifact path (default: {ARTIFACT_PATH}).",
    )
    args = parser.parse_args(argv)

    if args.check:
        if check_artifact(args.output):
            print(f"OpenAPI artifact up to date: {args.output}")
            return 0
        print(
            f"OpenAPI artifact is STALE or missing: {args.output}\n"
            "Regenerate it with:  python -m gaiapy.export_openapi",
            file=sys.stderr,
        )
        return 1

    written = write_artifact(args.output)
    print(f"Wrote OpenAPI artifact: {written}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
