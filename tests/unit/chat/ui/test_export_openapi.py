# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The committed Agent UI schema snapshot must match the live backend models.

``api.schemas.json`` is what the Agent UI's generated TypeScript types are
built from; if it lags the pydantic models, the frontend's compile-time drift
guard (``src/types/apiContract.ts``) checks against a stale backend.
"""

from gaia.ui import export_openapi
from gaia.version import __version__


def test_committed_schemas_match_the_backend_models():
    committed = export_openapi.ARTIFACT_PATH.read_text(encoding="utf-8")
    assert committed == export_openapi.render(export_openapi.build_schemas()), (
        f"{export_openapi.ARTIFACT_PATH} is out of date with the Agent UI backend "
        f"models. Regenerate from the repo root: {export_openapi.REGENERATE_HINT}"
    )


def test_snapshot_does_not_embed_the_package_version():
    # Release-candidate builds restamp the version before running this suite.
    rendered = export_openapi.render(export_openapi.build_schemas())
    assert f'"{__version__}"' not in rendered


def test_check_fails_on_a_stale_snapshot(tmp_path, monkeypatch, capsys):
    stale = tmp_path / "api.schemas.json"
    stale.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(export_openapi, "ARTIFACT_PATH", stale)

    assert export_openapi.main(["--check"]) == 1
    assert export_openapi.REGENERATE_HINT in capsys.readouterr().err


def test_write_then_check_round_trips(tmp_path, monkeypatch):
    target = tmp_path / "api.schemas.json"
    monkeypatch.setattr(export_openapi, "ARTIFACT_PATH", target)

    assert export_openapi.main([]) == 0
    assert export_openapi.main(["--check"]) == 0


def test_upload_fields_drop_binary_format_beside_content_media_type():
    # FastAPI 0.165.1 adds format: binary to upload fields; 0.165.0 does not.
    schemas = {
        "Upload": {
            "properties": {
                "file": {
                    "type": "string",
                    "format": "binary",
                    "contentMediaType": "application/octet-stream",
                },
                "files": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "format": "binary",
                        "contentMediaType": "application/octet-stream",
                    },
                },
                "other": {"type": "string", "format": "binary"},
            }
        }
    }
    export_openapi._drop_binary_format(schemas)
    props = schemas["Upload"]["properties"]
    assert "format" not in props["file"]
    assert "format" not in props["files"]["items"]
    assert props["other"]["format"] == "binary"
