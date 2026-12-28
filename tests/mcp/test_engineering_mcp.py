# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Real stdio requests, including refusal after an already-connected client loses access."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

import gaia
from gaia.engineering.findings import Finding
from gaia.engineering.service import EngineeringService
from gaia.mcp.servers.engineering_mcp import create_engineering_mcp

SRC = str(Path(gaia.__file__).resolve().parents[1])


def test_mcp_default_is_disabled(tmp_path):
    with pytest.raises(PermissionError, match="developer mode"):
        create_engineering_mcp(tmp_path, "claude", "anything")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["claude", "codex"])
async def test_real_client_roundtrip_and_revocation(tmp_path, backend):
    home = tmp_path / "profile"
    home.mkdir()
    config = home / "config.json"
    config.write_text('{"developer_mode":true}')
    service = EngineeringService(tmp_path, developer_mode=True)
    connection = service.connection(backend)
    raw = json.loads(open(connection["configuration_file"]).read())

    # Connection file follows each application's native schema; token is private.
    def find_token(value):
        if isinstance(value, dict):
            if "GAIA_ENGINEERING_TOKEN" in value:
                return value["GAIA_ENGINEERING_TOKEN"]
            for nested in value.values():
                result = find_token(nested)
                if result:
                    return result
        return None

    token = find_token(raw)
    assert token
    previous = service.share(backend, "Synthetic citation issue", "violet-otter-92")
    job = service.share(backend, *Finding.handoff("Inbox duplicates violet-otter-92"))
    assert job["delivery"]["state"] == "snapshot_available"
    assert job["delivery"]["task_created"] is False
    assert job["delivery"]["connection_verified"] is False
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "gaia.mcp.servers.engineering_mcp",
            "--developer-mode",
            "--root",
            str(tmp_path),
            "--backend",
            backend,
        ],
        env={
            **{k: v for k, v in os.environ.items() if k != "GAIA_DEVELOPER_MODE"},
            "GAIA_HOME": str(home),
            "GAIA_CONFIG_DIR": str(home),
            "GAIA_CONFIG_FILE": str(config),
            "GAIA_ENGINEERING_TOKEN": token,
        },
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            assert "get_context" in names
            assert names.isdisjoint(
                {"share", "approve_code", "publish", "merge", "execute_shell"}
            )
            result = await session.call_tool("get_context", {"job_id": job["id"]})
            assert not result.is_error
            assert "inbox/duplicate" in result.content[0].text
            assert "violet-otter-92" not in result.content[0].text
            # A corrupt permission, revision or sequence must not become an
            # authorization or a valid evidence item by numeric coercion.
            malformed = service.share(backend, *Finding.handoff("Inbox duplicates"))
            key = malformed["id"]
            path = service.store.path(key)
            original = path.read_bytes()
            for field, value in (
                ("code_approved", 1),
                ("revision", True),
                ("seq", True),
            ):
                record = json.loads(original)
                target = record["evidence"][0] if field == "seq" else record
                target[field] = value
                path.write_text(json.dumps(record), encoding="utf-8")
                blocked = await session.call_tool("get_context", {"job_id": key})
                assert (
                    blocked.is_error
                    and "inbox/duplicate" not in blocked.content[0].text
                )
            # Specialized findings use the same closed vocabulary as GAIA's
            # own repair worker, including evidence added after the grant.
            problem = Finding.handoff(
                "The empty email thread message got mangled violet-otter-92"
            )
            thread = service.share(backend, *problem)
            for index, finding in enumerate(
                (
                    Finding("mail-thread", "empty-guidance"),
                    Finding("mail-thread", "read-limit"),
                    Finding("mail-read", "read-limit"),
                ),
                1,
            ):
                if index > 1:
                    service.append(thread["id"], finding.task())
                for name, args in (
                    ("get_context", {"after_seq": index - 1}),
                    ("get_evidence", {"evidence_id": str(index)}),
                ):
                    item = await session.call_tool(
                        name, {"job_id": thread["id"], **args}
                    )
                    assert not item.is_error, item.content[0].text
                    assert "violet-otter-92" not in item.content[0].text
                    payload = json.loads(item.content[0].text)
                    if name == "get_context":
                        assert payload["summary"] == "mail-thread/empty-guidance"
                        assert payload["next_seq"] == index
                        (payload,) = payload["evidence"]
                    assert payload == {
                        "id": str(index),
                        "seq": index,
                        "text": finding.task(),
                    }
            service.append(thread["id"], "violet-otter-92")
            for name, args in (
                ("get_context", {"after_seq": 3}),
                ("get_evidence", {"evidence_id": "4"}),
            ):
                blocked = await session.call_tool(
                    name, {"job_id": thread["id"], **args}
                )
                assert (
                    blocked.is_error
                    and "violet-otter-92" not in blocked.content[0].text
                )
            for name, args in (
                ("get_context", {}),
                ("get_evidence", {"evidence_id": "1"}),
            ):
                old = await session.call_tool(name, {"job_id": previous["id"], **args})
                assert old.is_error and "violet-otter-92" not in old.content[0].text
            config.write_text('{"developer_mode":false}')
            off = await session.call_tool("get_context", {"job_id": job["id"]})
            assert off.is_error and "developer mode" in off.content[0].text
            config.write_text('{"developer_mode":true}')
            result = await session.call_tool(
                "prepare_worktree",
                {"job_id": job["id"], "operation_id": "op1", "expected_revision": 1},
            )
            assert result.is_error
            # The refusal's own reason reaches the app, not a generic tool error.
            assert (
                "Diagnosis and explicit code scope approval" in result.content[0].text
            )
            result = await session.call_tool(
                "report_diagnosis",
                {"job_id": job["id"], "report": "Configuration issue; no patch needed"},
            )
            assert not result.is_error
            # A stale revision says so, so the app knows to re-read it.
            result = await session.call_tool(
                "prepare_worktree",
                {"job_id": job["id"], "operation_id": "op1", "expected_revision": 1},
            )
            assert result.is_error
            assert "Job changed; read its current revision and retry" in (
                result.content[0].text
            )
            second = Finding("mail-thread", "missing").task()
            service.append(job["id"], second)
            result = await session.call_tool(
                "get_context", {"job_id": job["id"], "after_seq": 1}
            )
            assert "three-message thread" in result.content[0].text
            assert "violet-otter-92" not in result.content[0].text
            service.revoke(job["id"])
            result = await session.call_tool("get_context", {"job_id": job["id"]})
            assert result.is_error
            assert "violet-otter-92" not in result.content[0].text
            # The reason reaches the app, not just a generic tool error.
            assert "No active sharing grant" in result.content[0].text

            # The pairing file changing under a live session is refused with
            # its own reason too, on the status tool as on any other.
            auth = service.root / "clients" / f"{backend}.auth.json"
            changed = json.loads(auth.read_text(encoding="utf-8"))
            changed["token_sha256"] = "0" * 64
            auth.write_text(json.dumps(changed), encoding="utf-8")
            result = await session.call_tool("connection_status", {})
            assert result.is_error
            assert "Invalid engineering client credential" in result.content[0].text


def test_gaia_mcp_engineering_refuses_without_developer_mode_and_no_traceback(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "GAIA_DEVELOPER_MODE"}
    env.update(PYTHONPATH=SRC, HOME=str(tmp_path), USERPROFILE=str(tmp_path))

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from gaia.cli import main; sys.exit(main())",
            "mcp",
            "engineering",
            "--backend",
            "claude",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert proc.returncode == 1
    assert "only available in developer mode" in proc.stderr
    assert "Traceback" not in proc.stderr
