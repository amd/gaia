# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Skill package operations for one native chat. Activation stays in gaiacpp."""

import base64
import json
import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

from gaia.agents.tools.skill_library_tools import SkillLibraryToolsMixin
from gaia.connectors.activations import FLAGSHIP_AGENT_ID
from gaia.connectors.context import _agent_context
from gaia.native_service import run_service, serve_requests
from gaia.security import PathValidator
from gaia.skills.manager import SkillManager

_OPERATIONS = {
    "search_skill_hub": {"query"},
    "install_skill": {"name", "version"},
    "capture_skill": {"source", "name"},
    "remove_skill": {"name"},
}


def _copy_installed_tool(params, target):
    from gaia.skills.audit.findings import auditable_files, content_digest
    from gaia.skills.capture import code_is_deferred
    from gaia.skills.lock import SkillLock
    from gaia.skills.manager import ROOT_USER

    args = params["args"]
    manager = SkillManager(include_claude_roots=False)
    skill = manager.load(args["skill"])
    folder = skill.directory
    if (
        skill.root != ROOT_USER
        or folder is None
        or folder.is_symlink()
        or folder.resolve() != manager.user_root.resolve() / skill.name
        or folder.resolve() != Path(params["directory"]).resolve()
    ):
        raise PermissionError(
            "Only the active installed user skill can supply Python tools"
        )
    if args["tool"] not in skill.tool_names:
        raise ValueError("Tool is not declared by this skill")
    entry = SkillLock.load(manager.user_root).get(skill.name)
    if not entry or not entry.code_trusted or code_is_deferred(skill):
        raise PermissionError(
            "Skill code is not trusted. Install through GAIA or promote a captured skill first."
        )
    expected = entry.code_digest if entry.captured else entry.content_digest
    if not expected:
        raise PermissionError(
            "No recorded skill digest. Reinstall or promote the skill."
        )
    # Import only bytes covered by the lock, without stale bytecode or links.
    # Rehash the private copy so an edit between the check and import is refused.
    for source in auditable_files(folder):
        destination = target / source.relative_to(folder)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    if content_digest(target) != expected:
        raise PermissionError(
            "Skill files changed. Reinstall or promote the skill again."
        )

    # The loader looks beside the skill for its installed tier. Carry that
    # record with the verified bytes so a temporary folder cannot lose it.
    snapshot = SkillLock.load(target.parent)
    snapshot.record(entry)
    snapshot.save()


def _check_connectors(permissions, name):
    from gaia.connectors.activations import is_agent_active
    from gaia.connectors.grants import check_agent_grant
    from gaia.skills.permissions import NETWORK_CONNECTOR_ID, connector_requirements

    for requirement in connector_requirements(permissions, skill_name=name):
        connector = requirement.connector_id
        if connector == NETWORK_CONNECTOR_ID:
            # Ordinary web access has no account. The online switch, explicit
            # call approval and installed tier still apply.
            continue
        if requirement.required_scopes:
            if not check_agent_grant(
                connector, FLAGSHIP_AGENT_ID, list(requirement.required_scopes)
            ):
                raise PermissionError(
                    f"Skill {name} requires a grant for {connector} with scopes {', '.join(requirement.required_scopes)}"
                )
        elif not is_agent_active(connector, FLAGSHIP_AGENT_ID):
            # mcp:connect requires an activation. An empty scope list would
            # pass a grant check even when this agent has no grants at all.
            raise PermissionError(
                f"Activate {connector} for {FLAGSHIP_AGENT_ID} before using {name}"
            )


def _copy_starter(bundle, target):
    # Only the native host supplies starter bytes, outside the model arguments.
    for relative, encoded in bundle.items():
        path = Path(relative)
        if path.anchor or ".." in path.parts or ":" in relative or "\\" in relative:
            raise ValueError("Invalid starter file path")
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(base64.b64decode(encoded, validate=True))


def _run_skill_tool(params):
    """One approved call in a fresh interpreter. Never import the live folder."""
    from gaia.skills.binaries import resolve_binary_policies
    from gaia.skills.context import bind, path_argument_refusal
    from gaia.skills.format import parse_skill_file
    from gaia.skills.loader import register_skill_tools, unregister_skill_tools
    from gaia.skills.manager import ROOT_AGENT_BUNDLED, ROOT_USER

    if not params["online"]:
        raise PermissionError(
            "Python skill tools are unavailable with internet access off"
        )
    args = params["args"]
    if set(args) != {"skill", "tool", "arguments"} or not isinstance(
        args["arguments"], dict
    ):
        raise ValueError("Expected a skill, a declared tool and an arguments object")
    name = args["skill"]
    if (
        not isinstance(name, str)
        or not name
        or name in (".", "..")
        or any(c in name for c in "/\\:")
    ):
        raise ValueError("Invalid skill name")
    with tempfile.TemporaryDirectory(prefix="gaia-skill-call-") as scratch:
        target = Path(scratch) / name
        target.mkdir()
        if "starter" in params:
            _copy_starter(params["starter"], target)
            checked = parse_skill_file(target, root=ROOT_AGENT_BUNDLED)
        else:
            _copy_installed_tool(params, target)
            checked = parse_skill_file(target, root=ROOT_USER)
        if checked.name != name or args["tool"] not in checked.tool_names:
            raise PermissionError("Skill declaration changed before execution")
        permissions = checked.parsed_permissions()
        _check_connectors(permissions, checked.name)
        resolve_binary_policies(permissions, skill_name=checked.name)
        host = SimpleNamespace(
            path_validator=PathValidator(
                allowed_paths=params["roots"], interactive_check=lambda: False
            )
        )
        os.chdir(params["cwd"])
        kwargs = args["arguments"]
        refusal = path_argument_refusal(host, kwargs)
        if refusal:
            raise PermissionError(refusal["error"])
        qualified = checked.namespaced_tool_name(args["tool"])
        tools = register_skill_tools(checked)
        try:
            with bind(host, checked) as call:
                result = call.wrap(tools[qualified]["function"])(**kwargs)
            # Materialize before replying so invalid tool results become RPC errors.
            json.dumps(result, allow_nan=False)
            failed = isinstance(result, dict) and (
                bool(result.get("error"))
                or result.get("ok") is False
                or result.get("success") is False
                or result.get("status") in ("error", "denied")
            )
            reply = {
                "status": "error" if failed else "success",
                "skill_tool": qualified,
                "result": result,
            }
            if failed:
                reply["error"] = str(
                    result.get("error") or result.get("message") or "Skill tool failed"
                )
            return reply
        finally:
            unregister_skill_tools(checked.name)


class SkillService(SkillLibraryToolsMixin):
    def __init__(self):
        self.skill_manager = SkillManager(include_claude_roots=False)
        self.path_validator = PathValidator(allowed_paths=[])
        self._tools = {}
        self.register_skill_library_tools(registry=self._tools)

    def dispatch(self, method, params):
        if method == "run_skill_tool":
            # Bind before importing any package code, including decorators.
            with _agent_context(FLAGSHIP_AGENT_ID):
                return _run_skill_tool(params)
        if method not in _OPERATIONS:
            raise ValueError("Unsupported skill package operation")
        args = params["args"]
        if not isinstance(args, dict) or set(args) - _OPERATIONS[method]:
            raise ValueError("Unexpected skill arguments")
        if not all(
            isinstance(value, str) and "\x00" not in value for value in args.values()
        ):
            raise ValueError("Expected text arguments")
        if "name" in args and args["name"] != args["name"].strip():
            raise ValueError("Skill names must not contain surrounding whitespace")
        if not params["online"] and (
            method in {"search_skill_hub", "install_skill"}
            or args.get("source", "").strip().startswith(("http://", "https://"))
        ):
            raise PermissionError("Internet access is off")
        if method == "remove_skill":
            from gaia.skills.install import remove_skill

            removed = remove_skill(args["name"], manager=self.skill_manager)
            return {
                "status": "success",
                "name": removed.name,
                "version": removed.version,
                "path": str(removed.path),
            }
        if method == "capture_skill":
            if not args.get("source", "").strip():
                raise ValueError("A skill source is required")
            # A sidecar can switch chat folders between calls. The child has
            # its own cwd and processes exactly one request at a time.
            os.chdir(params["cwd"])
        result = self._tools[method]["function"](**args)
        if result["status"] == "success" and method in {
            "install_skill",
            "capture_skill",
        }:
            result["next_step"] = (
                "Installed. Check list_skills next turn before loading instructions. "
                "Declared Python tools require trusted code and approval on each call."
            )
        return result


def serve(reader, writer):
    serve_requests(reader, writer, SkillService().dispatch)


if __name__ == "__main__":
    run_service(serve)
