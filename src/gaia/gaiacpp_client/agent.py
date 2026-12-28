# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Stateful SDK and Hub registry adapter to the native flagship."""

from __future__ import annotations

import math
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from gaia.gaiacpp_client._binary import PathLike
from gaia.gaiacpp_client.errors import GaiacppProtocolError
from gaia.gaiacpp_client.session import ConfirmationHandler, Session


def _validate_tool_patterns(name: str, patterns: Optional[List[str]]) -> None:
    # Native flags split on commas and whitespace. An empty allow-list must not grant access.
    if patterns is None:
        return
    if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
        raise TypeError(f"{name} must be a list of tool names or patterns")
    if not patterns or any(
        not p
        or p.startswith("-")
        or "," in p
        or "\0" in p
        or any(c.isspace() for c in p)
        for p in patterns
    ):
        raise ValueError(f"{name} needs one nonempty tool name or pattern per item")


@dataclass
class GaiaAgentConfig:
    """Native launch options. Unset limits use the engine's settings."""

    model_id: Optional[str] = None
    base_url: Optional[str] = None
    use_claude: bool = False
    claude_model: Optional[str] = None
    working_directory: Optional[PathLike] = None
    project_root: Optional[PathLike] = None
    max_steps: Optional[int] = None
    max_output_tokens: Optional[int] = None
    min_context_size: Optional[int] = None
    temperature: Optional[float] = None
    vision_model: Optional[str] = None
    transcribe_model: Optional[str] = None
    image_model: Optional[str] = None
    embedding_model: Optional[str] = None
    mcp_config: Optional[PathLike] = None
    max_helpers: Optional[int] = None
    skill_set: Optional[str] = None
    skill_manifest: Optional[PathLike] = None
    allowed_paths: Optional[List[PathLike]] = None
    rag_documents: List[PathLike] = field(default_factory=list)
    watch_directories: List[PathLike] = field(default_factory=list)
    history_file: Optional[PathLike] = None
    workspace_access: bool = False
    enable_memory: bool = True
    enable_web: bool = True
    enable_media: bool = True
    enable_skills: bool = True
    debug: bool = False
    binary: Optional[PathLike] = None
    env: Dict[str, str] = field(default_factory=dict, repr=False)
    on_confirmation: Optional[ConfirmationHandler] = None
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None
    on_question: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None

    chunk_size: Optional[int] = None
    max_chunks: Optional[int] = None
    max_indexed_files: Optional[int] = None
    max_total_chunks: Optional[int] = None
    mcp_tool_limit: Optional[int] = None

    context_eviction: Optional[str] = None
    context_eviction_threshold_tokens: Optional[int] = None
    context_eviction_keep_steps: Optional[int] = None
    context_eviction_min_batch_tokens: Optional[int] = None

    memory_incognito: bool = False
    chunk_overlap: Optional[int] = None
    dynamic_tools: Optional[bool] = None
    skill_discovery: Optional[bool] = None
    skill_suggestions: Optional[bool] = None
    skill_autoload: Optional[bool] = None
    skill_suggestion_threshold: Optional[float] = None
    skill_autoload_threshold: Optional[float] = None
    skill_autoload_margin: Optional[float] = None
    fast: bool = False
    settings_file: Optional[PathLike] = None
    allowed_tools: Optional[List[str]] = None
    disallowed_tools: Optional[List[str]] = None
    enable_documents: bool = True
    enable_vision: bool = True
    resend_reasoning_within_turn: Optional[bool] = None
    project_context: Optional[str] = None
    feature_tier: Optional[str] = None
    enable_browser: bool = True
    enable_filesystem: bool = True
    enable_scratchpad: bool = True
    enable_sd_tools: bool = True
    enable_3d_tools: bool = False
    enable_audio_generation_tools: bool = True
    step_list: bool = True
    developer_mode: Optional[bool] = None
    dynamic_skills: Optional[bool] = None
    dynamic_skills_threshold: Optional[float] = None
    auto_index: Optional[bool] = None
    resend_reasoning_across_requests: bool = False
    enable_sd_edit_tools: bool = False
    library_documents: List[PathLike] = field(default_factory=list)
    filesystem_index_path: Optional[PathLike] = None
    scratchpad_db_path: Optional[PathLike] = None
    browser_timeout: Optional[int] = None
    browser_max_download_size: Optional[int] = None
    browser_rate_limit: Optional[float] = None
    all_features: bool = False

    def __post_init__(self) -> None:
        self._validate_options()

    def _validate_options(self) -> None:
        for name in (
            "use_claude",
            "all_features",
            "workspace_access",
            "enable_memory",
            "enable_web",
            "enable_media",
            "enable_documents",
            "enable_vision",
            "enable_browser",
            "enable_filesystem",
            "enable_scratchpad",
            "enable_sd_tools",
            "enable_3d_tools",
            "enable_sd_edit_tools",
            "enable_audio_generation_tools",
            "step_list",
            "enable_skills",
            "debug",
            "memory_incognito",
            "fast",
            "developer_mode",
            "dynamic_tools",
            "dynamic_skills",
            "auto_index",
            "skill_discovery",
            "skill_suggestions",
            "skill_autoload",
            "resend_reasoning_within_turn",
            "resend_reasoning_across_requests",
        ):
            value = getattr(self, name)
            if value is None and name in (
                "developer_mode",
                "dynamic_tools",
                "dynamic_skills",
                "auto_index",
                "skill_discovery",
                "skill_suggestions",
                "skill_autoload",
                "resend_reasoning_within_turn",
            ):
                continue
            if not isinstance(value, bool):
                raise TypeError(f"{name} must be a boolean")
        for name, maximum in (
            ("browser_timeout", 30),
            ("browser_max_download_size", 100 * 1024 * 1024),
        ):
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
            if not 1 <= value <= maximum:
                raise ValueError(f"{name} must be between 1 and {maximum}")
        rate = self.browser_rate_limit
        if rate is not None:
            if isinstance(rate, bool) or not isinstance(rate, (int, float)):
                raise TypeError("browser_rate_limit must be a number")
            if not 0.001 <= rate <= 30:
                raise ValueError(
                    "browser_rate_limit must be between 0.001 and 30 seconds"
                )
        stores = set()
        for name in ("filesystem_index_path", "scratchpad_db_path"):
            value = getattr(self, name)
            if value is None:
                continue
            raw = os.fspath(value)
            if not isinstance(raw, str):
                raise TypeError(f"{name} requires a text path")
            path = Path(raw)
            if (
                not path.is_absolute()
                or raw[:2].replace("\\", "/") == "//"
                or any(c in raw[len(path.anchor) :] for c in "\r\n\0:")
                or ".." in path.parts
                or path.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}
            ):
                raise ValueError(
                    f"{name} needs an absolute local .db, .sqlite or .sqlite3 file"
                )
            if path in stores:
                raise ValueError(
                    "filesystem_index_path and scratchpad_db_path must be different"
                )
            stores.add(path)
        if self.settings_file is not None and not os.fspath(self.settings_file).strip():
            raise ValueError("settings_file needs a nonempty path")
        if not self.enable_documents and (
            self.rag_documents or self.watch_directories or self.library_documents
        ):
            raise ValueError("Document paths require enable_documents=True")
        if self.project_context is not None:
            if not isinstance(self.project_context, str):
                raise TypeError("project_context must be a string")
            from gaia.project_context import normalize_project_context

            normalize_project_context(
                self.project_context, "project_context", "Pass auto, full or off."
            )
        if self.resend_reasoning_across_requests:
            if self.fast:
                raise ValueError(
                    "resend_reasoning_across_requests is unavailable in fast mode"
                )
            if self.memory_incognito or not self.enable_memory:
                raise ValueError(
                    "resend_reasoning_across_requests is unavailable in private sessions"
                )
            if self.resend_reasoning_within_turn is False:
                raise ValueError(
                    "resend_reasoning_across_requests requires within-turn reasoning"
                )
        if self.project_root is not None and not os.fspath(self.project_root).strip():
            raise ValueError("project_root needs a nonempty path")
        if self.feature_tier is not None:
            raise ValueError(
                "feature_tier was removed. Omit it for Automatic, use all_features=True "
                "to bypass model limits or disable individual features."
            )
        _validate_tool_patterns("allowed_tools", self.allowed_tools)
        _validate_tool_patterns("disallowed_tools", self.disallowed_tools)

    def session(self) -> Session:
        """Build the client without starting a process during registry discovery."""
        # A caller can edit this mutable config between sessions.
        self._validate_options()
        args = []
        if self.claude_model is not None and not self.use_claude:
            raise ValueError("claude_model requires use_claude=True")
        if self.use_claude:
            if self.base_url:
                raise ValueError(
                    "use_claude uses Anthropic directly and cannot override base_url"
                )
            args.append("--use-claude")
        for flag, value in (
            ("--config", self.settings_file),
            ("--filesystem-index-path", self.filesystem_index_path),
            ("--scratchpad-db-path", self.scratchpad_db_path),
            ("--browser-timeout", self.browser_timeout),
            ("--browser-max-download-size", self.browser_max_download_size),
            (
                "--browser-rate-limit-ms",
                (
                    math.ceil(self.browser_rate_limit * 1000)
                    if self.browser_rate_limit is not None
                    else None
                ),
            ),
            ("--claude-model", self.claude_model),
            ("--max-steps", self.max_steps),
            ("--max-tokens", self.max_output_tokens),
            ("--ctx-size", self.min_context_size),
            ("--temperature", self.temperature),
            ("--vision-model", self.vision_model),
            ("--transcribe-model", self.transcribe_model),
            ("--image-model", self.image_model),
            ("--embedding-model", self.embedding_model),
            ("--chunk-size", self.chunk_size),
            ("--chunk-overlap", self.chunk_overlap),
            ("--max-chunks", self.max_chunks),
            ("--max-indexed-files", self.max_indexed_files),
            ("--max-total-chunks", self.max_total_chunks),
            ("--mcp-config", self.mcp_config),
            ("--mcp-tool-limit", self.mcp_tool_limit),
            ("--max-helpers", self.max_helpers),
            ("--skill-manifest", self.skill_manifest),
            ("--skill-set", self.skill_set),
            ("--history-file", self.history_file),
        ):
            if value is not None:
                args.extend(
                    [
                        flag,
                        (
                            os.fspath(value)
                            if isinstance(value, os.PathLike)
                            else str(value)
                        ),
                    ]
                )
        for flag, enabled in (
            ("--workspace", self.workspace_access),
            ("--all-features", self.all_features),
            ("--no-memory", self.memory_incognito or not self.enable_memory),
            (
                "--resend-reasoning-across-requests",
                self.resend_reasoning_across_requests,
            ),
            ("--no-web", not self.enable_web),
            ("--no-media", not self.enable_media),
            ("--no-browser", not self.enable_browser),
            ("--no-file-tools", not self.enable_filesystem),
            ("--no-scratchpad", not self.enable_scratchpad),
            ("--no-step-list", not self.step_list),
            ("--no-image-generation", not self.enable_sd_tools),
            ("--enable-3d-tools", self.enable_3d_tools),
            ("--enable-sd-edit-tools", self.enable_sd_edit_tools),
            ("--no-audio-generation", not self.enable_audio_generation_tools),
            ("--no-documents", not self.enable_documents),
            ("--no-vision", not self.enable_vision),
            ("--no-skills", not self.enable_skills),
            ("--dev", self.debug),
        ):
            if enabled:
                args.append(flag)
        if self.allowed_tools is not None:
            args.extend(["--allowed-tools", ",".join(self.allowed_tools)])
        if self.disallowed_tools is not None:
            args.extend(["--disallowed-tools", ",".join(self.disallowed_tools)])
        env = self.env.copy()
        if self.developer_mode is not None:
            env["GAIA_DEVELOPER_MODE"] = "1" if self.developer_mode else "0"
            if self.developer_mode and "GAIA_ENGINEERING_PYTHON" not in env:
                # Use the SDK interpreter, never a helper inherited from a
                # different profile. The engine still checks model and surface.
                if getattr(sys, "frozen", False) or not sys.executable:
                    raise ValueError("developer_mode needs GAIA_ENGINEERING_PYTHON")
                env["GAIA_ENGINEERING_PYTHON"] = sys.executable
        cwd = self.working_directory
        if self.project_context is not None:
            env["GAIA_PROJECT_CONTEXT"] = self.project_context.strip().lower() or "auto"
        if self.project_root is not None:
            root = Path(self.project_root).expanduser().resolve(strict=True)
            if not root.is_dir():
                raise ValueError("project_root must be a directory")
            env["GAIA_PROJECT_ROOT"] = str(root)
            cwd = cwd or root
        if self.resend_reasoning_within_turn is not None:
            value = "1" if self.resend_reasoning_within_turn else "0"
            if env.setdefault("GAIA_RESEND_REASONING", value) != value:
                raise ValueError(
                    "resend_reasoning_within_turn conflicts with GAIA_RESEND_REASONING"
                )
        if self.dynamic_tools is not None:
            env.setdefault("GAIA_DYNAMIC_TOOLS", "1" if self.dynamic_tools else "0")
        # Keep the SDK's historical precedence. Per-session env overrides the
        # inherited environment, and both override the configuration fields.
        for key, value in (
            ("GAIA_FAST", self.fast or None),
            ("GAIA_PROJECT_MAP_AUTO_INDEX", self.auto_index),
            ("GAIA_DYNAMIC_SKILLS", self.dynamic_skills),
            ("GAIA_DYNAMIC_SKILLS_TAU", self.dynamic_skills_threshold),
            ("GAIA_SKILL_DISCOVERY", self.skill_discovery),
            ("GAIA_SKILL_SUGGEST", self.skill_suggestions),
            ("GAIA_SKILL_AUTOLOAD", self.skill_autoload),
            ("GAIA_SKILL_SUGGEST_TAU", self.skill_suggestion_threshold),
            ("GAIA_SKILL_AUTOLOAD_TAU", self.skill_autoload_threshold),
            ("GAIA_SKILL_AUTOLOAD_MARGIN", self.skill_autoload_margin),
            ("GAIA_CONTEXT_EVICTION", self.context_eviction),
            ("GAIA_EVICT_THRESHOLD", self.context_eviction_threshold_tokens),
            ("GAIA_EVICT_KEEP", self.context_eviction_keep_steps),
            ("GAIA_EVICT_MIN_BATCH", self.context_eviction_min_batch_tokens),
        ):
            if value is None or key in env or key in os.environ:
                continue
            if key in (
                "GAIA_FAST",
                "GAIA_PROJECT_MAP_AUTO_INDEX",
                "GAIA_DYNAMIC_SKILLS",
                "GAIA_SKILL_DISCOVERY",
                "GAIA_SKILL_SUGGEST",
                "GAIA_SKILL_AUTOLOAD",
            ):
                env[key] = "1" if value else "0"
                continue
            if key.startswith("GAIA_SKILL_") or key == "GAIA_DYNAMIC_SKILLS_TAU":
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not 0 <= value <= 1
                ):
                    raise ValueError(f"{key} must be a finite number between 0 and 1")
            elif key == "GAIA_CONTEXT_EVICTION":
                if not isinstance(value, str) or value.strip().lower() not in (
                    "auto",
                    "on",
                    "off",
                ):
                    raise ValueError("context_eviction must be auto, on or off")
            elif isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{key} must be a positive integer")
            env[key] = str(value)
        if self.allowed_paths is not None:
            roots = [str(Path(p).resolve(strict=True)) for p in self.allowed_paths]
            if not roots or any(os.pathsep in p or not Path(p).is_dir() for p in roots):
                raise ValueError(
                    "allowed_paths needs directories without path separators"
                )
            if "GAIA_ALLOWED_PATHS" in env or "GAIA_ALLOWED_PATHS" in os.environ:
                raise ValueError("use either allowed_paths or GAIA_ALLOWED_PATHS")
            env["GAIA_ALLOWED_PATHS"] = os.pathsep.join(roots)
            for root in roots:
                args.extend(["--allow-dir", root])
        for path in self.library_documents:
            args.extend(["--library-document", os.fspath(path)])
        for path in self.rag_documents:
            args.extend(["--index", os.fspath(path)])
        for path in self.watch_directories:
            args.extend(["--watch", os.fspath(path)])
        return Session(
            binary=self.binary,
            model=self.model_id,
            base_url=self.base_url,
            cwd=cwd,
            env=env,
            args=args,
            on_confirmation=self.on_confirmation,
            on_question=self.on_question,
            on_device_login=self.on_event,
        )


class GaiaAgent:
    """Keep one gaiacpp session across process_query calls. Close it after use."""

    def __init_subclass__(cls, **kwargs):
        # gaiacpp runs its own prompt and tools, so a subclass's would silently never be used.
        raise TypeError(
            f"{cls.__name__} can't extend GaiaAgent (also imported as ChatAgent): GaiaAgent "
            "drives the native gaiacpp program, which doesn't run a subclass's tools or "
            "system prompt. Extend gaia.agents.base.agent.Agent instead and add the tool "
            "mixins you need, or give GAIA the tools through a skill or an MCP server. "
            "See https://amd-gaia.ai/docs/guides/custom-agent"
        )

    def __init__(self, config: Optional[GaiaAgentConfig] = None, **kwargs):
        if config is not None and kwargs:
            raise TypeError("pass either config or keyword options")
        self.config = config if config is not None else GaiaAgentConfig(**kwargs)
        self._session = self.config.session()
        self._started = False

    def __enter__(self) -> GaiaAgent:
        self._start()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _start(self) -> Session:
        if not self._started:
            self._session.start()
            self._started = True
        return self._session

    def process_query(
        self, user_input: str, *, timeout: Optional[float] = None, trace: bool = False
    ) -> dict:
        """Return an SDK result. Launch and protocol failures raise GaiacppError."""
        start = time.monotonic()
        events = []
        terminal = None
        stream = self._start().stream(user_input, timeout=timeout)
        try:
            for event in stream:
                if event.get("type") in ("final", "error"):
                    terminal = event
                if trace:
                    events.append(event)
                if self.config.on_event:
                    self.config.on_event(event)
        finally:
            stream.close()
        if terminal is None:
            raise GaiacppProtocolError(
                "agent stream closed without a final or error event"
            )
        usage = terminal.get("usage", {})
        detail = terminal.get("detail") if terminal["type"] == "error" else None
        result = {
            "status": (
                "error"
                if terminal["type"] == "error"
                else terminal.get("status", "success")
            ),
            "result": detail or terminal.get("answer", ""),
            "steps_taken": usage.get("steps", 0),
            "usage": usage,
            "duration": time.monotonic() - start,
        }
        if terminal.get("stop_reason"):
            result["stop_reason"] = terminal["stop_reason"]
        if detail:
            result["error"] = detail
        if trace:
            result["trace"] = events
        return result

    def reindex_file(self, file_path: PathLike) -> None:
        """Refresh a single permitted file in the native session between turns."""
        self._start().reindex_file(file_path)

    def stop_watching(self) -> None:
        """End automatic folder updates for this session."""
        self._start().stop_watching()

    def set_workspace(self, enabled: bool) -> None:
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean")
        self._start().set_workspace(enabled)

    def get_tools_info(self) -> Dict[str, Dict[str, Any]]:
        """Return metadata for the current session's enabled native tools."""
        return self._start().get_tools_info()

    def list_tools(self, verbose: bool = True) -> None:
        self._start().list_tools(verbose)

    def load_skill(self, name: str) -> bool:
        self._start().set_skill(name, True)
        return True

    def unload_skill(self, name: str) -> bool:
        self._start().set_skill(name, False)
        return True

    def clear_history(self) -> None:
        self._start().clear_history()

    def cancel(self) -> None:
        if self._started:
            self._session.cancel()

    def close(self) -> None:
        self._session.close()
