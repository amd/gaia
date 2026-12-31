# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Adding a skill and setting its level from the terminal app.

``/daemon/v1/skills``: the handlers the Agent UI serves under ``/api/skills``, so
both apps do it the same way, whichever agent program runs.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends


def build_skill_router(token: str) -> APIRouter:
    """``/daemon/v1/skills``: add from a link or a file on this PC, and set levels."""
    from gaia.daemon.app import build_require_token
    from gaia.ui.routers import skill_setup as setup
    from gaia.ui.routers import skills as ui

    router = APIRouter(
        prefix="/daemon/v1/skills",
        tags=["skills"],
        dependencies=[Depends(build_require_token(token))],
    )
    router.add_api_route("/link/preview", ui.preview_skill_link, methods=["POST"])
    router.add_api_route("/link/add", ui.add_skill_link, methods=["POST"])
    router.add_api_route("/package/preview", ui.preview_skill_package, methods=["POST"])
    router.add_api_route("/package/add", ui.add_skill_package, methods=["POST"])
    router.add_api_route(
        "/package/checks/{check_id}", ui.get_skill_package_check, methods=["GET"]
    )
    router.add_api_route("/package/reviewer", ui.get_skill_reviewer, methods=["GET"])
    router.add_api_route("/files", ui.get_skill_files, methods=["GET"])
    router.add_api_route("/files", ui.set_skill_files, methods=["PUT"])
    router.add_api_route("/added", setup.list_added_skills, methods=["GET"])
    router.add_api_route(
        "/pasted-token", setup.take_pasted_token_here, methods=["POST"]
    )
    router.add_api_route("/{name}", ui.remove_skill, methods=["DELETE"])
    # The one place setup runs; the Agent UI's server asks here too.
    router.add_api_route("/{name}/setup", setup.see_setup_here, methods=["GET"])
    router.add_api_route("/{name}/setup", setup.run_setup_here, methods=["POST"])
    router.add_api_route("/{name}/activity", setup.get_skill_activity, methods=["GET"])
    router.add_api_route("/{name}/access", ui.get_skill_access, methods=["GET"])
    router.add_api_route("/{name}/access", ui.set_skill_access, methods=["PUT"])
    router.add_api_route("/{name}/use-instead", ui.use_skill_instead, methods=["PUT"])
    router.add_api_route("/{name}/check", ui.check_skill_again, methods=["POST"])
    router.add_api_route(
        "/{name}/commands/{command_id}", ui.sort_skill_command, methods=["PUT"]
    )
    router.add_api_route("/{name}/trust-code", ui.trust_skill_code, methods=["POST"])
    router.add_api_route(
        "/{name}/always-run", ui.keep_skill_always_run, methods=["POST"]
    )
    router.add_api_route(
        "/{name}/always-run", ui.drop_skill_always_run, methods=["DELETE"]
    )
    return router
