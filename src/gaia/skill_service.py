# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Skill package operations for one native chat. Activation stays in gaiacpp."""

import os

from gaia.agents.tools.skill_library_tools import SkillLibraryToolsMixin
from gaia.native_service import run_service, serve_requests
from gaia.security import PathValidator
from gaia.skills.manager import SkillManager

_OPERATIONS = {
    "search_skill_hub": {"query"},
    "install_skill": {"name", "version"},
    "capture_skill": {"source", "name"},
    "remove_skill": {"name"},
}


class SkillService(SkillLibraryToolsMixin):
    def __init__(self):
        self.skill_manager = SkillManager(include_claude_roots=False)
        self.path_validator = PathValidator(allowed_paths=[])
        self._tools = {}
        self.register_skill_library_tools(registry=self._tools)

    def dispatch(self, method, params):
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
                "Python skill tools are not activated by gaiacpp."
            )
        return result


def serve(reader, writer):
    serve_requests(reader, writer, SkillService().dispatch)


if __name__ == "__main__":
    run_service(serve)
