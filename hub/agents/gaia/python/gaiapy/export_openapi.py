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
from pydantic import ConfigDict, Field, field_validator, model_validator, with_config
from typing_extensions import TypedDict

AGENT_ID = "gaia"
ARTIFACT_PATH = Path(__file__).resolve().parents[1] / "openapi.gaia.json"
NATIVE_SOURCE = ARTIFACT_PATH.parents[4] / "cpp/agents/gaiacpp/sidecar.cpp"
OPENAPI_TITLE = "GAIA Agent API"
OPENAPI_DESCRIPTION = (
    "GAIA native agent HTTP API. The version is the minimum complete contract. "
    "Use /version capabilities to discover additional features."
)


@with_config(ConfigDict(extra="forbid", strict=True, allow_inf_nan=False))
class ChatSampling(TypedDict, total=False):
    """Per-turn overrides. Omit individual fields to retain model defaults."""

    temperature: Annotated[float, Field(ge=0, le=2)]
    top_p: Annotated[float, Field(ge=0, le=1)]
    top_k: Annotated[int, Field(ge=0, le=2147483647)]
    min_p: Annotated[float, Field(ge=0, le=1)]
    repeat_penalty: Annotated[float, Field(ge=0)]
    enable_thinking: Annotated[
        bool,
        Field(
            description="Local Lemonade models only. Replaces the launch or saved effort."
        ),
    ]


SkillLevel = Literal["off", "read-only", "read-write"]


class QueryRequest(models.QueryRequest):
    # Publish the same cross-field constraint the native parser enforces.
    model_config = ConfigDict(
        json_schema_extra={
            "not": {
                "required": ["sampling", "reasoning_effort"],
                "properties": {
                    "sampling": {"required": ["enable_thinking"]},
                    "reasoning_effort": {"type": "string"},
                },
            },
        }
    )
    sampling: ChatSampling = Field(
        default_factory=dict,
        description="Requires capabilities.sampling. A thinking switch cannot accompany a reasoning_effort string.",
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
    browser_pane_file: Optional[str] = Field(
        default=None,
        description=(
            "Absolute path of the browser-pane discovery file of the GAIA desktop "
            "window this turn came from. Needs the browser_pane_file capability."
        ),
    )
    scripted_declines: Optional[List[str]] = Field(
        default=None,
        description=(
            "Eval-only: shell commands the host's scripted user will decline. "
            "Matching calls are put to the host despite pre-approval. A missing "
            "or null field clears the current chat's script. Needs the "
            "scripted_declines capability."
        ),
    )
    skill_levels: Optional[Dict[str, SkillLevel]] = Field(
        default=None,
        description="Levels for added skills in this chat, replacing any set before. Needs the skill_access capability.",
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
        if self.reasoning_effort and "enable_thinking" in self.sampling:
            raise ValueError(
                "send sampling.enable_thinking or reasoning_effort, not both"
            )
        if self.vision_model and self.vision_unavailable:
            raise ValueError("send vision_model or vision_unavailable, not both")
        if self.allowed_tools and self.session_id:
            raise ValueError("allowed_tools applies only to one-shot requests")
        return self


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


SkillLevels = Annotated[
    Dict[str, SkillLevel],
    Field(
        description="A level for each named skill, for this chat only. It can lower a skill's own level, never raise it."
    ),
]


class SkillAccessCapability(models._Strict):
    # New parts may be advertised independently of the contract version.
    model_config = {"extra": "allow"}
    levels: List[SkillLevel]
    chat_levels: bool
    cards: bool
    outcomes: bool


class SkillLevelsRequest(models._Strict):
    skill_levels: SkillLevels


class SkillLevelsResponse(SkillLevelsRequest):
    session_id: str


class Capabilities(models._Strict):
    # New capabilities may be advertised independently of the contract version.
    model_config = {"extra": "allow"}
    one_shot_fields: List[str]
    vision_model: bool
    reasoning_effort: bool
    sampling: bool = False
    ctx_size: bool
    workspace_folders: bool
    workspace_commands_ask: Optional[
        Literal["blocked", "not_installed", "unsupported_os"]
    ]
    turns_complete: bool
    end_session: bool
    unlisted_documents: bool = False
    browser_pane_file: bool = False
    scripted_declines: bool = False
    skill_access: Optional[SkillAccessCapability] = None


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


class AgentEvent(models._Strict):
    session_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")
    source: str
    payload: str


class UnlistedDocumentsRequest(models._Strict):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")
    files: List[Annotated[str, Field(min_length=1)]] = Field(
        min_length=1,
        description="Original paths the indexing tool reported but the library could not attach.",
    )


class NativeError(models._Strict):
    detail: str


class UnlistedDocumentsReceipt(models._Strict):
    ok: Literal[True]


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


@router.post(
    "/sessions/{session_id}/unlisted-documents",
    response_model=UnlistedDocumentsReceipt,
    responses={
        400: {"model": NativeError, "description": "Invalid session ID."},
        404: {"model": NativeError, "description": "Unknown session."},
        409: {
            "model": NativeError,
            "description": "The session is busy or the run is no longer current.",
        },
        422: {"model": NativeError, "description": "Invalid run ID or file list."},
    },
)
async def report_unlisted_documents(session_id: str, body: UnlistedDocumentsRequest):
    """Report failed library additions for the completed run before the next turn.

    Requires the unlisted_documents capability. This does not grant file access.
    """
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


@router.post(
    "/sessions/{session_id}/skill_levels",
    response_model=SkillLevelsResponse,
    responses={422: {"model": NativeError, "description": "Unknown level."}},
)
async def set_skill_levels(session_id: str, body: SkillLevelsRequest):
    """Replace this chat's skill levels from the next command on."""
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
