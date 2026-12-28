# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The gaiacpp client driving the real gaiacpp binary over a stand-in model server.

Needs a built gaiacpp: ``GAIA_TEST_GAIACPP``, or a build under ``cpp/build``.
Nothing about gaiacpp or the client is mocked; only the model is scripted.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from gaia.gaiacpp_client import GaiacppTimeoutError, Session, run
from gaia.utils.document_formats import FOLDER_INDEX_EXTENSIONS
from tests.integration.harness_contract.world import (
    FAKE_SERVER,
    fixture_command,
    gaiacpp_binary,
)

MODEL = "Gemma-4-E4B-it-GGUF"
NOTE = "client-note.txt"

_SKILL = (
    "---\nname: ledger-notes\ndescription: Summarize ledger notes.\n"
    'version: "1.0.0"\n---\n\n# Notes\n\nReport each ledger entry.\n'
)

_OPEN_TIP = {"name": "load_skill", "arguments": {"name": "calculators"}}
_CALL_TIP = {
    "name": "run_skill_tool",
    "arguments": {
        "skill": "calculators",
        "tool": "show_tip_calculator",
        "arguments": {"bill": 174.25, "people": 3},
    },
}

_SCRIPT = [
    {
        "when": "change the meeting in notes.txt",
        "tool_sequence": [
            {"name": "file_read", "arguments": {"path": "notes.txt"}},
            {
                "name": "file_edit",
                "arguments": {
                    "path": "notes.txt",
                    "old_string": "Tuesday",
                    "new_string": "Wednesday",
                },
            },
        ],
        "then": "The meeting is now on Wednesday.",
    },
    {
        "when": "read the two context samples",
        "tool_sequence": [
            {"name": "file_read", "arguments": {"path": "older.txt"}},
            {"name": "file_read", "arguments": {"path": "newer.txt"}},
        ],
        "then": "Both samples read.",
    },
    {
        "when": "transcribe this podcast link",
        "tool_calls": [
            {
                "name": "transcribe_media",
                "arguments": {"file_path": "https://example.org/talk.mp3"},
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "save the video transcript",
        "tool_calls": [
            {"name": "transcribe_media", "arguments": {"file_path": "clip.mkv"}}
        ],
        "then": "Transcribed.",
        "echo_results": True,
    },
    {
        "when": "use installed sample",
        "tool_calls": [
            {"name": "load_skill", "arguments": {"name": "sample-ledger"}},
            {
                "name": "run_skill_tool",
                "arguments": {
                    "skill": "sample-ledger",
                    "tool": "lookup",
                    "arguments": {},
                },
            },
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "calculate bill share",
        "tool_calls": [_OPEN_TIP, _CALL_TIP],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "use a closed calculator",
        "tool_calls": [
            _OPEN_TIP,
            {"name": "unload_skill", "arguments": {"name": "calculators"}},
            _CALL_TIP,
        ],
        "then": "Closed.",
        "echo_results": True,
    },
    {
        "when": "compare all regional reports",
        "tool_calls": [
            {"name": "query_documents", "arguments": {"query": "quarterly revenue"}}
        ],
        "then": "Read reports.",
        "echo_results": True,
    },
    {
        "when": "check the glossary with semantic search",
        "tool_calls": [
            {"name": "query_documents", "arguments": {"query": "What is GPU?"}}
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "find the literal invoice identifier",
        "tool_calls": [
            {
                "name": "query_documents",
                "arguments": {"query": "inv-487", "literal": True, "evaluate": True},
            },
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "inspect the startup code index",
        "tool_calls": [{"name": "get_index_status", "arguments": {}}],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "check the connector documentation",
        "tool_calls": [
            {
                "name": "search_documentation",
                "arguments": {"library": "/org/sample", "query": "session options"},
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "summarize the entire invoice file",
        "tool_calls": [
            {
                "name": "summarize_document",
                "arguments": {"file_path": "invoice.txt", "max_words_per_section": 2},
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {"when": "beginning INV-1", "then": "Opening evidence"},
    {"when": "ending INV-2", "then": "Closing evidence"},
    {"when": "Opening evidence", "then": "Joint invoice findings"},
    {
        "when": "watch the report folder",
        "tool_calls": [
            {"name": "add_watch_directory", "arguments": {"directory": "reports"}}
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "pause for a fraction of a second",
        "tool_calls": [
            {"name": "sleep", "arguments": {"seconds": 0.05, "reason": "allow retry"}}
        ],
        "then": "Wait checked.",
        "echo_results": True,
    },
    {
        "when": "pause until I cancel",
        "tool_calls": [{"name": "sleep", "arguments": {"seconds": 300}}],
        "then": "Wait checked.",
        "echo_results": True,
    },
    {
        "when": "ask for my report color",
        "tool_calls": [
            {
                "name": "request_user_input",
                "arguments": {
                    "message": "Which color?",
                    "choices": ["blue", "red"],
                    "default_if_no_response": "red",
                },
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "inspect the sales table",
        "tool_calls": [
            {"name": "file_read", "arguments": {"path": "sales.csv", "metadata": True}}
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "show the file tree",
        "tool_calls": [
            {
                "name": "list_files",
                "arguments": {"path": "reports", "max_depth": 2, "show_sizes": True},
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "index only direct reports",
        "tool_calls": [
            {
                "name": "index_document",
                "arguments": {"path": "reports", "recursive": False},
            },
        ],
        "then": "Indexed.",
        "echo_results": True,
    },
    {
        "when": "write timed subtitles",
        "tool_calls": [
            {
                "name": "export_transcript",
                "arguments": {"transcript_path": "talk.txt", "format": "vtt"},
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "save the ledger procedure",
        "tool_calls": [{"name": "capture_skill", "arguments": {"source": _SKILL}}],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "open the ledger procedure",
        "tool_calls": [{"name": "load_skill", "arguments": {"name": "ledger-notes"}}],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "delete the ledger procedure",
        "tool_calls": [{"name": "remove_skill", "arguments": {"name": "ledger-notes"}}],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "install the unsigned notes",
        "tool_calls": [
            {"name": "install_skill", "arguments": {"name": "experimental-notes"}}
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "install the date formatter",
        "tool_calls": [{"name": "install_skill", "arguments": {"name": "date-format"}}],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "compute quarterly totals",
        "tool_calls": [
            {
                "name": "analyze_data_file",
                "arguments": {
                    "path": "records2025.xlsx",
                    "sheet": "Sales",
                    "date_range": "2025-Q1",
                    "group_by": "Region",
                    "analysis_type": "full",
                },
            }
        ],
        "then": "Computed.",
        "echo_results": True,
    },
    {
        "when": "inspect restricted totals",
        "tool_calls": [
            {"name": "analyze_data_file", "arguments": {"path": "../outside.csv"}}
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "inspect the test inbox",
        "tool_calls": [{"name": "list_inbox", "arguments": {"limit": 3}}],
        "then": "Inbox inspected.",
        "echo_results": True,
    },
    {
        "when": "append to saved ledger",
        "tool_calls": [
            {
                "name": "insert_data",
                "arguments": {
                    "scope": "saved",
                    "table_name": "ledger",
                    "data": '[[ "pens", 12.50 ]]',
                },
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "read the saved ledger",
        "tool_calls": [
            {
                "name": "query_data",
                "arguments": {
                    "scope": "saved",
                    "sql": "SELECT SUM(amount) FROM scratch_ledger",
                },
            }
        ],
        "then": "Read.",
        "echo_results": True,
    },
    {
        "when": "list browser sign ins",
        "tool_calls": [{"name": "browser_sessions", "arguments": {}}],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "open saved browser session",
        "tool_calls": [
            {
                "name": "browser_open",
                "arguments": {"url": "https://example.org/", "use_saved_login": True},
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "start cli browser sign in",
        "tool_calls": [
            {
                "name": "sign_in_cli",
                "arguments": {
                    "binary": "gh",
                    "command": "gh auth login --web --hostname github.com --git-protocol https --scopes repo,read:org",
                },
            }
        ],
        "then": "Checked.",
        "echo_results": True,
    },
    {
        "when": "show my bookmarks",
        "tool_calls": [{"name": "bookmark", "arguments": {"action": "list"}}],
        "then": "Listed.",
        "echo_results": True,
    },
    {
        "when": "bookmark my notes",
        "tool_calls": [
            {
                "name": "bookmark",
                "arguments": {
                    "action": "add",
                    "path": "notes.txt",
                    "label": "My notes",
                },
            }
        ],
        "then": "Saved.",
        "echo_results": True,
    },
    {
        "when": "scratchpad totals",
        "tool_calls": [
            {
                "name": "create_table",
                "arguments": {
                    "table_name": "expenses",
                    "columns": "item TEXT, amount REAL",
                },
            },
            {
                "name": "insert_data",
                "arguments": {
                    "table_name": "expenses",
                    "data": '[[ "paper", 20.25 ],[ "pens", 12.50 ]]',
                },
            },
            {
                "name": "query_data",
                "arguments": {
                    "sql": "SELECT SUM(amount) AS total FROM scratch_expenses"
                },
            },
        ],
        "then": "Calculated.",
        "echo_results": True,
    },
    {
        "when": "inspect temporary tables",
        "tool_calls": [{"name": "list_tables", "arguments": {}}],
        "then": "Inspected.",
        "echo_results": True,
    },
    {
        "when": "share a test snapshot",
        "tool_calls": [
            {
                "name": "share_engineering_context",
                "arguments": {
                    "backend": "codex",
                    "summary": "Inbox duplicates reported by synthetic-customer-4431",
                    "context": "Only this test snapshot",
                },
            }
        ],
        "then": "Checked handoff.",
        "echo_results": True,
    },
    {"when": "synthetic blank turn 7823", "then": ""},
    {
        "when": "the scripted repair file",
        "tool_calls": [{"name": "file_read", "arguments": {"path": "sample.txt"}}],
        "then": "Checked permission.",
    },
    {
        "when": "try the developer self tests",
        "tool_calls": [
            {
                "name": "start_gaia_self_test",
                "arguments": {"suite": "all", "repair": True},
            }
        ],
        "then": "Checked permission.",
    },
    {
        "when": "repair the previous example",
        "tool_calls": [
            {
                "name": "start_gaia_fix",
                "arguments": {
                    "problem": "fix this for private-customer-4477@example.invalid",
                    "coder": "gaia",
                },
            }
        ],
        "then": "Asked for a repair.",
    },
    {
        "when": "check the engineering service",
        "tool_calls": [{"name": "engineering_status", "arguments": {}}],
        "then": "Checked engineering.",
        "echo_results": True,
    },
    {
        "when": "recent reports",
        "tool_calls": [
            {
                "name": "file_search",
                "arguments": {"pattern": "*.txt", "recent_days": 7, "max_results": 1},
            }
        ],
        "then": "Found reports.",
        "echo_results": True,
    },
    {
        "when": "lighten the sky in sample.png",
        "tool_calls": [
            {
                "name": "edit_image",
                "arguments": {"image_path": "sample.png", "prompt": "lighten the sky"},
            }
        ],
        "then": "Checked the edit.",
        "echo_results": True,
    },
    {
        "when": "upscale sample.png",
        "tool_calls": [
            {"name": "upscale_image", "arguments": {"image_path": "sample.png"}}
        ],
        "then": "Checked the enlargement.",
        "echo_results": True,
    },
    {
        "when": "make a 3D model of sample.png",
        "tool_calls": [
            {"name": "generate_3d_model", "arguments": {"image_path": "sample.png"}}
        ],
        "then": "Checked the mesh.",
        "echo_results": True,
    },
    {
        "when": "narrate a greeting",
        "tool_calls": [
            {"name": "text_to_speech", "arguments": {"text": "Welcome to GAIA."}}
        ],
        "then": "Recorded.",
        "echo_results": True,
    },
    {
        "when": "read my report aloud",
        "tool_calls": [
            {
                "name": "dictate_document",
                "arguments": {"file_path": "report.txt", "audio_format": "wav"},
            }
        ],
        "then": "Recorded the document.",
        "echo_results": True,
    },
    {"when": "RevenueTable", "then": "Private narration for 2026."},
    {"when": "say hello", "then": "Hello from the scripted model."},
    {
        "when": "write the note",
        "tool_calls": [
            {"name": "file_write", "arguments": {"path": NOTE, "content": "noted"}}
        ],
        "then": "The note is written.",
        "echo_results": True,
    },
    {
        "when": "make the build folder",
        "tool_calls": [
            {"name": "bash_execute", "arguments": {"command": "mkdir build-output"}}
        ],
        "then": "Build folder turn finished.",
        "echo_results": True,
    },
    {"when": "take your time", "delay": 120, "then": "Too late."},
]


@pytest.fixture(scope="module")
def binary() -> Path:
    found = gaiacpp_binary()
    if found is None:
        # A run that says it tests gaiacpp must have one; only a run that
        # doesn't may skip.
        wanted = os.environ.get("GAIA_TEST_HARNESSES", "")
        assert "gaiacpp" not in wanted.split(","), (
            "GAIA_TEST_HARNESSES names gaiacpp but no binary was found; set "
            "GAIA_TEST_GAIACPP"
        )
        pytest.skip(
            "no gaiacpp binary: build it (cmake --build cpp/build --target gaiacpp) "
            "or set GAIA_TEST_GAIACPP"
        )
    return found


@pytest.fixture(scope="module")
def export_source(tmp_path_factory):
    source = tmp_path_factory.mktemp("indexed") / "report.txt"
    source.write_text("Sensitive sales report")
    return source


@pytest.fixture(scope="module")
def download_server():
    hits = []
    payload = b"GAIA\x00\xff\r\n"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/source.bin", hits, payload
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture(scope="module")
def model_script(tmp_path_factory):
    return tmp_path_factory.mktemp("model-server") / "script.json"


@pytest.fixture(scope="module")
def model_server(model_script, export_source, download_server):
    folder, script = model_script.parent, model_script
    port_file = folder / "port.txt"
    export = {
        "when": "export the indexed sales report",
        "tool_calls": [
            {
                "name": "file_write",
                "arguments": {"from_document": str(export_source), "path": "copy.md"},
            },
        ],
        "then": "Export checked.",
        "echo_results": True,
    }
    download = {
        "when": "download the sample binary",
        "tool_calls": [
            {
                "name": "download_file",
                "arguments": {"url": download_server[0], "path": "sample.bin"},
            },
        ],
        "then": "Download checked.",
        "echo_results": True,
    }
    script.write_text(json.dumps([*_SCRIPT, export, download]), encoding="utf-8")
    with open(folder / "stderr.txt", "wb") as stderr:
        proc = subprocess.Popen(
            [
                sys.executable,
                str(FAKE_SERVER),
                "--port-file",
                str(port_file),
                "--log",
                str(folder / "requests.jsonl"),
                "--script",
                str(script),
                "--catalog",
                "--model",
                "TRELLIS-3D",
                "--model",
                "Flux-2-Klein-4B",
                "--model",
                "RealESRGAN-x4plus",
                "--model",
                "kokoro-v1",
                "--model",
                "test-embed",
                "--model",
                "Whisper-Large-v3-Turbo",
                "--model",
                "fireworks.deepseek-v4p1-flash-1214",
                "--model",
                MODEL,
            ],
            stdout=subprocess.DEVNULL,
            stderr=stderr,
        )
        try:
            deadline = time.monotonic() + 60
            while not (port_file.exists() and port_file.read_text().strip()):
                assert proc.poll() is None and time.monotonic() < deadline, (
                    "the stand-in model server did not start: "
                    + (folder / "stderr.txt").read_text(errors="replace")[-800:]
                )
                time.sleep(0.05)
            yield f"http://127.0.0.1:{int(port_file.read_text().strip())}/api/v1"
        finally:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    check=False,
                )
            proc.kill()
            proc.wait(timeout=30)


@pytest.fixture
def pc(tmp_path, binary, model_server):
    """A GAIA home and a working folder of the test's own, and how to run gaiacpp in them."""
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    env = {
        "GAIA_HOME": str(home),
        # A running desktop or CI job can export more specific config paths.
        # Keep all native preferences and generated files in the test profile.
        "GAIA_CONFIG_DIR": str(home),
        "GAIA_CONFIG_FILE": str(home / "config.json"),
        "GAIACPP_CONFIG": str(home / "native.json"),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LEMONADE_BASE_URL": model_server,
    }
    common = {
        "binary": binary,
        "model": MODEL,
        "cwd": work,
        "env": env,
        "args": ["--no-memory", "--no-web", "--no-skills"],
    }
    return work, common


def test_sdk_document_library_refresh_and_stop_watching_use_the_same_session(pc):
    import gaiapy

    work, common = pc
    report = work / "monthly résumé-秋.txt"
    report.write_text("Quarterly revenue from orchards.", encoding="utf-8")
    watched = work / "watch"
    watched.mkdir()
    before = watched / "before.txt"
    before.write_text("Quarterly revenue from sales.", encoding="utf-8")

    with gaiapy.GaiaAgent(
        model_id=MODEL,
        working_directory=work,
        binary=common["binary"],
        env=common["env"],
        enable_memory=False,
        enable_web=False,
        enable_skills=False,
        library_documents=[report],
        watch_directories=[watched],
    ) as agent:

        def passages():
            agent.clear_history()
            result = agent.process_query(
                "compare all regional reports", timeout=60, trace=True
            )
            data = next(
                e["data"] for e in result["trace"] if e["type"] == "tool_result"
            )
            return {Path(hit["file"]).name: hit["text"] for hit in data["results"]}

        assert set(passages()) == {before.name}
        agent.stop_watching()
        (watched / "later.txt").write_text("Quarterly revenue later.", encoding="utf-8")
        agent.reindex_file(report.name)
        first = passages()
        assert set(first) == {report.name, before.name}
        assert "orchards" in first[report.name]
        report.write_text("Quarterly revenue from meadows.", encoding="utf-8")
        agent.reindex_file(report)
        assert "meadows" in passages()[report.name]
        report.unlink()
        with pytest.raises(gaiapy.GaiacppError, match="regular file"):
            agent.reindex_file(report)
        with pytest.raises(gaiapy.GaiacppError, match="regular file"):
            agent.reindex_file(watched)
        assert set(passages()) == {before.name}


def test_sdk_cannot_bypass_restricted_indexing_with_a_document_control(pc):
    import gaiapy

    work, common = pc
    note = work / "notes.txt"
    note.write_text("private", encoding="utf-8")
    with gaiapy.GaiaAgent(
        model_id=MODEL,
        working_directory=work,
        binary=common["binary"],
        env=common["env"],
        disallowed_tools=["index_document"],
    ) as agent:
        with pytest.raises(gaiapy.GaiacppError, match="index_document"):
            agent.reindex_file(note)
        assert (
            agent.process_query("please say hello", timeout=60)["status"] == "success"
        )


@pytest.mark.parametrize("extra", [[], ["--accept-edits"], ["--yolo"]])
def test_python_launcher_keeps_native_approval_boundary(pc, monkeypatch, capfd, extra):
    from gaiapy.entry import print_main

    work, common = pc
    for key, value in common["env"].items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(work)
    monkeypatch.setattr("gaia.harness_cli.resolve_gaiacpp", lambda: common["binary"])
    with pytest.raises(SystemExit) as exited:
        print_main(
            [
                "-p",
                "write the note",
                "--model",
                MODEL,
                "--base-url",
                common["env"]["LEMONADE_BASE_URL"],
                "--cwd",
                str(work),
                "--no-media",
                "--output-format",
                "json",
                *common["args"],
                *extra,
            ]
        )
    out, err = capfd.readouterr()
    assert not (work / NOTE).exists()
    if extra:
        assert exited.value.code != 0
        assert "--deny-gated conflicts" in err, (out, err)
    else:
        assert exited.value.code == 1, (out, err)
        assert json.loads(out)["error_kind"] == "refused", (out, err)


def test_run_returns_the_real_result_record(pc):
    _work, common = pc
    result = run("please say hello", timeout=120, **common)
    assert result.ok, result.record
    assert result.answer == "Hello from the scripted model."
    assert result.model == MODEL and result.exit_code == 0
    assert result.record["num_llm_calls"] >= 1
    assert "conversation" not in result.record


@pytest.mark.parametrize("decision", [None, "declined", "trusted"])
def test_native_project_context_requires_trust_and_stays_in_the_project(pc, decision):
    work, common = pc
    project = work / "checkout"
    (project / ".git").mkdir(parents=True)
    child = project / "code"
    child.mkdir()
    env = dict(os.environ, **common["env"], GAIA_PROJECT_CONTEXT="full")
    env.pop("GAIA_PROJECT_ROOT", None)
    (project / "AGENTS.md").write_text("Custom project convention.", encoding="utf-8")
    outside = work / "outside.md"
    outside.write_text("Unrelated sibling content.", encoding="utf-8")
    if os.name != "nt":
        (project / "CLAUDE.md").symlink_to(outside)
    if decision:
        (Path(env["GAIA_HOME"]) / "project_trust.json").write_text(
            json.dumps({str(project.resolve()): {"decision": decision}}),
            encoding="utf-8",
        )
    result = subprocess.run(
        [
            common["binary"],
            "--model",
            MODEL,
            "--base-url",
            env["LEMONADE_BASE_URL"],
            "--allow-dir",
            str(work),
            "--show-prompts",
            *common["args"],
            "--output-format",
            "json",
            "-p",
            "please say hello",
        ],
        env=env,
        cwd=child,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr
    assert "[LLM messages]" in result.stderr
    assert ("Custom project convention." in result.stderr) == (decision == "trusted")
    assert "Unrelated sibling content." not in result.stderr
    assert "Custom project convention." not in result.stdout


@pytest.mark.parametrize("interactive", [False, True])
def test_native_diagnostics_keep_output_and_trace_separate(pc, interactive):
    work, common = pc
    env = dict(os.environ, **common["env"])
    env.pop("GAIA_STEP_LOG", None)
    prompt = "please say hello"
    args = [
        common["binary"],
        "--model",
        MODEL,
        "--base-url",
        env["LEMONADE_BASE_URL"],
        "--stats",
        "--trace",
        "--show-prompts",
        *common["args"],
    ]
    if not interactive:
        args += ["--output-format", "json", "-p", prompt]
    result = subprocess.run(
        args,
        input=f"{prompt}\n/exit\n" if interactive else "",
        text=True,
        capture_output=True,
        timeout=30,
        env=env,
        cwd=work,
    )
    assert result.returncode == 0, result.stderr
    assert "[stats]" in result.stderr and "output tokens" in result.stderr
    assert "[stats]" not in result.stdout
    assert "[LLM messages]" not in result.stdout
    messages = next(
        line.split("] ", 1)[1]
        for line in result.stderr.splitlines()
        if line.startswith("[LLM messages] ")
    )
    assert any(m["role"] == "system" for m in json.loads(messages))
    assert prompt in messages
    if not interactive:
        assert json.loads(result.stdout)["status"] == "success"
    (trace,) = (Path(env["GAIA_HOME"]) / "traces").glob("*-gaiacpp.jsonl")
    assert trace.name in result.stderr
    text = trace.read_text(encoding="utf-8")
    events = [json.loads(line) for line in text.splitlines()]
    assert any(e["kind"] == "llm" and "wall_s" in e for e in events)
    assert prompt not in text and "Hello from the scripted model." not in text


def test_native_diagnostics_trace_drops_tool_arguments(pc, monkeypatch):
    monkeypatch.delenv("GAIA_STEP_LOG", raising=False)
    _, common = pc
    traces = Path(common["env"]["GAIA_HOME"]) / "traces"
    assert run("please say hello", timeout=60, **common).ok
    assert not list(traces.glob("*.jsonl"))
    common["args"].append("--trace")
    assert not run("write the note", timeout=60, **common).ok
    (trace,) = traces.glob("*.jsonl")
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert any(e["kind"] == "tool" for e in events)
    assert all("args" not in e and "error" not in e for e in events)


def test_verbose_history_is_only_in_stdout(pc):
    work, common = pc
    log = work / "turns.jsonl"
    common["env"]["GAIA_TURN_LOG"] = str(log)
    common["args"].append("--verbose")
    result = run("please say hello", timeout=120, **common)
    assert result.ok, result.record
    messages = result.record["conversation"]
    assert messages[-1]["content"] == result.answer
    assert any(m["role"] == "user" and "say hello" in m["content"] for m in messages)
    assert "conversation" not in json.loads(log.read_text(encoding="utf-8"))


@pytest.mark.parametrize("fmt", ["json", "stream-json"])
def test_independent_drafts_and_merge_run_native(
    pc, monkeypatch, capsys, model_server, fmt
):
    from gaia import print_mode

    work, common = pc
    monkeypatch.chdir(work)
    for name, value in common["env"].items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GAIA_GAIACPP_PATH", str(common["binary"]))
    monkeypatch.setattr(print_mode, "_model_on_disk", lambda model, *a, **kw: model)
    monkeypatch.setattr(print_mode, "_start_server", lambda *a, **kw: model_server)
    code = print_mode.run(
        "please say hello",
        model=MODEL,
        attempts=2,
        output_format=fmt,
        quiet=fmt == "stream-json",
        verbose=True,
        no_web=True,
        no_skills=True,
    )
    captured = capsys.readouterr()
    assert code == 0, captured
    *steps, result = [json.loads(line) for line in captured.out.splitlines()]
    if fmt == "stream-json":
        assert steps and all(step["schema"] == "gaiacpp.step/1" for step in steps)
        assert "independent attempts" not in captured.err
    else:
        assert not steps
    assert result["result"] == "Hello from the scripted model."
    assert [a["status"] for a in result["attempts"]] == ["success", "success"]
    assert result["conversation"][-1]["content"] == result["result"]
    assert result["num_steps"] >= 3


def test_run_refuses_a_gated_tool_when_nobody_can_be_asked(pc):
    work, common = pc
    result = run("please write the note", timeout=120, **common)
    assert not (work / NOTE).exists(), result.record
    assert not result.ok and result.error_kind == "refused", result.answer
    assert "nobody to ask" in result.answer


def test_run_names_a_model_server_that_is_down(pc):
    _work, common = pc
    common["env"] = {**common["env"], "LEMONADE_BASE_URL": "http://127.0.0.1:9/api/v1"}
    result = run("please say hello", timeout=120, **common)
    assert not result.ok and result.exit_code == 1
    assert result.error_kind == "model_unreachable", result.record


def test_a_session_reports_its_model_and_answers_two_turns(pc):
    _work, common = pc
    with Session(**common) as agent:
        assert agent.info["type"] == "status"
        assert agent.info["model_id"] == MODEL
        assert agent.info["lemonade_reachable"] is True
        first = agent.ask("please say hello", timeout=120)
        second = agent.ask("say hello once more", timeout=120)
    assert first.ok and first.answer == "Hello from the scripted model."
    assert second.ok and second.answer == "Hello from the scripted model."
    assert first.events[-1]["type"] == "final"


@pytest.mark.parametrize("decision", ["deny", "allow"])
def test_native_transcript_export_checks_approval_and_media_setting(pc, decision):
    work, common = pc
    (work / "talk.txt").write_text("Hello", encoding="utf8")
    (work / "talk.txt.timing.json").write_text(
        json.dumps({"segments": [{"start": 0.5, "end": 2.25, "text": "Hello"}]}),
        encoding="utf8",
    )
    asked = []

    def approve(event):
        asked.append(event)
        return decision

    with Session(on_confirmation=approve, **common) as agent:
        tools = agent.get_tools_info()
        for name in ("analyze_transcript", "refine_transcript", "export_transcript"):
            assert tools[name]["requires_confirmation"]
        turn = agent.ask("write timed subtitles", timeout=120)
        assert (
            len(asked) == 1 and asked[0]["action"] == "export_transcript"
        ), turn.events
        output = work / "talk.vtt"
        if decision == "allow":
            assert (
                output.read_text() == "WEBVTT\n\n00:00:00.500 --> 00:00:02.250\nHello\n"
            )
        else:
            assert not output.exists()
    common["args"].append("--no-media")
    with Session(**common) as agent:
        assert (
            not {
                "transcribe_media",
                "refine_transcript",
                "analyze_transcript",
                "export_transcript",
            }
            & agent.get_tools_info().keys()
        )


def test_sdk_download_cap_is_enforced_by_the_native_transfer(pc, download_server):
    import gaiapy

    work, common = pc
    _, hits, payload = download_server
    common["env"]["GAIA_WEB_ALLOWED_HOSTS"] = "127.0.0.1"
    output = work / "sample.bin"
    for cap in (len(payload) - 1, len(payload)):
        initial = len(hits)
        with gaiapy.GaiaAgentConfig(
            model_id=MODEL,
            binary=common["binary"],
            working_directory=work,
            env=common["env"],
            enable_memory=False,
            enable_skills=False,
            browser_max_download_size=cap,
            browser_timeout=5,
            browser_rate_limit=0.125,
            on_confirmation=lambda event: "allow",
        ).session() as agent:
            turn = agent.ask("download the sample binary", timeout=60)
        assert hits[initial:] == ["/source.bin"], turn.answer
        if cap < len(payload):
            assert not output.exists()
            assert f"{cap} bytes" in turn.answer, turn.answer
        else:
            assert output.read_bytes() == payload


@pytest.mark.parametrize(
    "flag, value",
    [
        ("--browser-timeout", "31"),
        ("--browser-timeout", "0"),
        ("--browser-max-download-size", "104857601"),
        ("--browser-max-download-size", "-1"),
        ("--browser-rate-limit-ms", "30001"),
        ("--browser-rate-limit-ms", "0"),
    ],
)
def test_native_web_limits_reject_out_of_range_values(pc, flag, value):
    work, common = pc
    result = subprocess.run(
        [common["binary"], "--stdio", flag, value],
        input="",
        text=True,
        capture_output=True,
        timeout=30,
        env=dict(os.environ, **common["env"]),
        cwd=work,
    )
    assert result.returncode != 0
    assert flag in result.stderr and "unknown" not in result.stderr.lower()


@pytest.mark.parametrize("decision", ["deny", "allow"])
def test_native_file_download_checks_approval_before_network(
    pc, download_server, decision
):
    work, common = pc
    url, hits, payload = download_server
    initial = len(hits)
    out = work / "sample.bin"
    with Session(**common) as agent:
        assert "download_file" not in agent.get_tools_info()

    common["env"]["GAIA_WEB_ALLOWED_HOSTS"] = "127.0.0.1"
    common["args"] = ["--full-access", "--no-memory", "--no-skills"]
    asked = []

    def approve(event):
        asked.append(event)
        return decision

    with Session(on_confirmation=approve, **common) as agent:
        assert "download_file" in agent.get_tools_info()
        turn = agent.ask("download the sample binary", timeout=60)
    assert len(asked) == 1, turn.answer
    assert asked[0]["action"] == "download_file"
    assert url in asked[0]["summary"] and "sample.bin" in asked[0]["summary"]
    if decision == "deny":
        assert len(hits) == initial
        assert not out.exists()
    else:
        assert hits[initial:] == ["/source.bin"], turn.answer
        assert out.read_bytes() == payload


def test_native_recording_download_needs_fresh_approval_even_with_full_access(pc):
    work, common = pc
    asked = []
    common["args"] = ["--full-access", "--transcribe-model", "Whisper-Large-v3-Turbo"]

    def deny(event):
        asked.append(event)
        return "deny"

    with Session(on_confirmation=deny, **common) as agent:
        agent.ask("transcribe this podcast link", timeout=60)
    assert [event["action"] for event in asked] == ["transcribe_media"]
    assert not (work / "recording.txt").exists()
    common["args"].append("--no-web")
    with Session(on_confirmation=deny, **common) as agent:
        reply = agent.ask("transcribe this podcast link", timeout=60)
    assert "web access" in reply.answer, reply.answer
    assert len(asked) == 1


def test_parallel_native_sessions_keep_shared_scratch_until_last_exit(pc):
    work, common = pc
    temp = work.parent / "temporary"
    temp.mkdir()
    common["env"].update({key: str(temp) for key in ("TEMP", "TMP", "TMPDIR")})
    with Session(**common) as first:
        (scratch,) = [p for p in temp.glob("gaia-scratch-*") if p.is_dir()]
        draft = scratch / "draft.txt"
        draft.write_text("in progress")
        old = time.time() - 48 * 3600
        for path in (draft, scratch):
            os.utime(path, (old, old))
        other = work.parent / "other"
        other.mkdir()
        with Session(**{**common, "cwd": other}):
            assert draft.read_text() == "in progress"
        with Session(**common):
            assert draft.read_text() == "in progress"
        assert draft.read_text() == "in progress"
        # A temp cleaner removes the directory. A second process recreates
        # it before the original chat starts its next turn.
        draft.unlink()
        scratch.rmdir()
        with Session(**common):
            first.ask("please say hello", timeout=60)
            draft.write_text("continued")
        assert draft.read_text() == "continued"
    assert not scratch.exists()


@pytest.mark.parametrize("mode", ["--full-access", "--accept-edits"])
def test_document_export_requires_fresh_approval(pc, export_source, mode):
    work, common = pc
    common["args"].extend(
        [mode, "--allow-dir", str(export_source.parent), "--index", str(export_source)]
    )
    output = work / "copy.md"
    for decision in ("deny", "allow"):
        asked = []
        with Session(
            on_confirmation=lambda event: asked.append(event) or decision, **common
        ) as agent:
            turn = agent.ask("export the indexed sales report", timeout=60)
        assert [e["action"] for e in asked] == ["file_write"], turn.answer
        assert "report.txt" in asked[0]["summary"] and "copy.md" in asked[0]["summary"]
        assert "Sensitive sales report" not in json.dumps(turn.events)
        if decision == "deny":
            assert not output.exists()
        else:
            assert output.read_text() == export_source.read_text()


def test_native_file_tree_and_table_inspection(pc):
    work, common = pc
    (work / "sales.csv").write_bytes(b'Name,Qty\n"one\nline",3\n')
    (work / "reports" / "archive").mkdir(parents=True)
    (work / "reports" / "archive" / "previous.txt").write_bytes(b"prior")
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        table = agent.ask("inspect the sales table", timeout=60)
    assert "data_rows" in table.answer and "Qty" in table.answer, table.answer
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        tree = agent.ask("show the file tree", timeout=60)
    assert "previous.txt" in tree.answer and "5 bytes" in tree.answer, tree.answer


def test_native_index_respects_folder_depth(pc):
    work, common = pc
    reports = work / "reports"
    (reports / "archive").mkdir(parents=True)
    (reports / "current.txt").write_text("Current quarter")
    (reports / "archive" / "previous.txt").write_text("Previous quarter")
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        turn = agent.ask("index only direct reports", timeout=60)
    assert "current.txt" in turn.answer, turn.answer
    assert "previous.txt" not in turn.answer


def test_native_sleep_supports_fractional_delays_and_stop(pc):
    _, common = pc
    with Session(**common) as agent:
        started = time.monotonic()
        turn = agent.ask("pause for a fraction of a second", timeout=30)
        assert time.monotonic() - started >= 0.05
        assert (
            "slept_seconds" in turn.answer and "allow retry" in turn.answer
        ), turn.answer
    with Session(**common) as agent:
        stopped = False
        for event in agent.stream("pause until I cancel", timeout=15):
            if event["type"] == "tool_call" and event["tool"] == "sleep":
                agent.cancel()
                stopped = True
        assert stopped
        assert "sleep" in agent.get_tools_info()


def test_native_question_requires_opt_in_and_accepts_free_text(pc):
    _, common = pc
    with Session(**common) as agent:
        assert "request_user_input" not in agent.get_tools_info()
    questions = []

    def reply(card):
        questions.append(card)
        return "turquoise"

    with Session(on_question=reply, **common) as agent:
        assert "request_user_input" in agent.get_tools_info()
        turn = agent.ask("ask for my report color", timeout=60)
    assert len(questions) == 1
    assert questions[0]["question"] == "Which color?"
    assert questions[0]["options"][0]["value"] == "blue"
    assert "turquoise" in turn.answer, turn.answer


@pytest.mark.parametrize("override, fast", [(None, True), ("0", True), ("1", False)])
def test_gaiapy_fast_surface_is_selected_by_the_engine(pc, monkeypatch, override, fast):
    import gaiapy

    work, common = pc
    if override is None:
        monkeypatch.delenv("GAIA_FAST", raising=False)
    else:
        monkeypatch.setenv("GAIA_FAST", override)
    with gaiapy.GaiaAgent(
        model_id=MODEL,
        working_directory=work,
        binary=common["binary"],
        env=common["env"],
        enable_web=False,
        fast=fast,
        on_question=lambda card: "not requested",
    ) as agent:
        names = set(agent.get_tools_info())
        assert {"bash_execute", "get_shell_state", "read_tool_output"} <= names
        if override == "0":
            assert {"file_read", "file_write", "request_user_input"} <= names
        else:
            assert len(names) <= 8
            assert (
                not {"file_read", "file_write", "request_user_input", "load_skill"}
                & names
            )


def test_native_question_reaches_gaiapy_wrapper(pc):
    import gaiapy

    work, common = pc
    with gaiapy.GaiaAgent(
        model_id=MODEL,
        working_directory=work,
        binary=common["binary"],
        env=common["env"],
        enable_memory=False,
        enable_web=False,
        enable_skills=False,
        on_question=lambda card: card["options"][0]["value"],
    ) as agent:
        result = agent.process_query("ask for my report color", timeout=60)
    assert result["status"] == "success", result
    assert "blue" in result["result"], result


def test_native_question_unavailable_for_messaging(pc):
    from gaia.gaiacpp_client import GaiacppError

    _, common = pc
    common["env"]["GAIA_AGENT_SURFACE"] = "messaging"
    with pytest.raises(GaiacppError, match="messaging"):
        with Session(on_question=lambda _: "blue", **common):
            pytest.fail("Messaging must refuse interactive question mode")


def test_native_question_none_does_not_accept_suggestion(pc):
    _, common = pc
    with Session(on_question=lambda _: None, **common) as agent:
        turn = agent.ask("ask for my report color", timeout=60)
    assert "unanswered" in turn.answer, turn.answer


def test_native_question_callback_error_releases_session(pc):
    _, common = pc
    with Session(on_question=lambda _: "", **common) as agent:
        with pytest.raises(ValueError, match="on_question"):
            agent.ask("ask for my report color", timeout=60)
        assert "request_user_input" in agent.get_tools_info()


@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_native_watch_directory_requires_fresh_approval(pc, decision):
    work, common = pc
    reports = work / "reports"
    reports.mkdir()
    (reports / "first.txt").write_text("Current invoice INV-487")
    common["args"].append("--full-access")
    asked = []

    def confirm(event):
        asked.append(event)
        return decision

    with Session(on_confirmation=confirm, **common) as agent:
        turn = agent.ask("watch the report folder", timeout=60)
        assert len(asked) == 1, turn.answer
        assert asked[0]["action"] == "add_watch_directory"
        assert "reports" in asked[0]["summary"] and "subfolders" in asked[0]["summary"]
        assert ("watching" in turn.answer) == (decision == "allow"), turn.answer
        agent.clear_history()
        after = agent.ask("find the literal invoice identifier", timeout=60)
        assert "Current invoice" not in after.answer, after.answer
    common["args"].append("--no-documents")
    with Session(**common) as agent:
        assert "add_watch_directory" not in agent.get_tools_info()


@pytest.mark.parametrize("full_access", [False, True])
def test_native_document_summary_reads_the_already_indexed_file(pc, full_access):
    work, common = pc
    (work / "invoice.txt").write_text("beginning INV-1 ending INV-2")
    common["args"].extend(["--index", "invoice.txt"])
    if full_access:
        common["args"].append("--full-access")
    asked = []

    with Session(on_confirmation=asked.append, **common) as agent:
        assert not agent.get_tools_info()["summarize_document"]["requires_confirmation"]
        turn = agent.ask("summarize the entire invoice file", timeout=60)
        assert "Joint invoice findings" in turn.answer, turn.answer
        assert not asked
    common["args"] = ["--no-documents"]
    with Session(**common) as agent:
        assert "summarize_document" not in agent.get_tools_info()


@pytest.mark.parametrize("limit", [1, 2])
def test_native_mcp_tool_limit_through_gaiapy(pc, monkeypatch, limit):
    import gaiapy

    from tests.fixtures import toy_mcp_server as mcp

    work, common = pc
    handle = mcp.StrictSession.handle

    def two_tools(session, message):
        replies = handle(session, message)
        if message["method"] == "tools/list":
            replies[-1]["result"]["tools"].append(dict(mcp.TOOL, name="second"))
        return replies

    monkeypatch.setattr(mcp.StrictSession, "handle", two_tools)
    with mcp.make_http_server() as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/mcp"
            config = work / "mcp.json"
            config.write_text(
                json.dumps({"mcpServers": {"toy": {"type": "http", "url": url}}})
            )
            with gaiapy.GaiaAgent(
                binary=common["binary"],
                model_id=MODEL,
                working_directory=work,
                env=common["env"],
                mcp_config=config,
                mcp_tool_limit=limit,
                enable_memory=False,
                enable_skills=False,
                enable_web=False,
            ) as agent:
                tools = agent.get_tools_info()
                assert "file_read" in tools
                expected = {"mcp_toy_echo", "mcp_toy_second"} if limit == 2 else set()
                assert {
                    name for name in tools if name.startswith("mcp_toy_")
                } == expected
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_native_documentation_uses_the_explicit_mcp_server(pc, monkeypatch):
    from tests.fixtures import toy_mcp_server as mcp

    work, common = pc
    tool = {
        "name": "query-docs",
        "description": "Look up a topic",
        "inputSchema": {
            "type": "object",
            "properties": {
                "libraryId": {"type": "string"},
                "query": {"type": "string"},
            },
            "required": ["libraryId", "query"],
        },
    }
    monkeypatch.setattr(mcp, "TOOL", tool)
    handle = mcp.StrictSession.handle
    calls = []

    def answer(session, message):
        replies = handle(session, message)
        if message["method"] == "tools/call":
            calls.append(message["params"])
            replies[-1]["result"]["content"][0]["text"] = "Connector example 729"
        return replies

    monkeypatch.setattr(mcp.StrictSession, "handle", answer)
    with mcp.make_http_server() as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/mcp"
            config = work / "mcp.json"
            config.write_text(
                json.dumps({"mcpServers": {"context7": {"type": "http", "url": url}}})
            )
            common["args"] = ["--no-memory", "--mcp-config", str(config)]
            asked = []

            def confirm(event):
                asked.append(event["action"])
                return "allow"

            with Session(on_confirmation=confirm, **common) as agent:
                assert "search_documentation" in agent.get_tools_info()
                turn = agent.ask("check the connector documentation", timeout=60)
                assert "Connector example 729" in turn.answer, turn.answer
            assert asked == ["mcp_context7_query-docs"]
            [call] = calls
            assert call["name"] == "query-docs"
            assert call["arguments"] == {
                "libraryId": "/org/sample",
                "query": "session options",
            }
            common["args"].append("--no-web")
            with Session(**common) as agent:
                assert "search_documentation" not in agent.get_tools_info()
        finally:
            server.shutdown()
            thread.join()


def test_native_folder_scan_covers_the_library_text_formats(pc):
    work, common = pc
    reports = work / "reports"
    reports.mkdir()
    binary_formats = {".docx", ".epub", ".pdf", ".pptx", ".xlsx"}
    files = {"example" + ext for ext in FOLDER_INDEX_EXTENSIONS - binary_formats}
    for name in files:
        (reports / name).write_text(
            '{"caption": "quarterly figures"}', encoding="utf-8"
        )
    for name in ("private.env", ".env.production.json", "credentials.json"):
        (reports / name).write_text("excluded file", encoding="utf-8")
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        events = list(agent.stream("index only direct reports", timeout=60))
    data = next(e["data"] for e in events if e["type"] == "tool_result")
    assert {Path(f["file"]).name for f in data["indexed"]} == files, data


def test_native_search_keeps_word_identifiers_and_table_rows(pc):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    from gaia.rag.docx_utils import extract_docx_text

    work, common = pc
    path = work / "invoices.docx"
    document = Document()
    run = document.add_paragraph().add_run("INV")
    run._r.append(OxmlElement("w:noBreakHyphen"))
    run.add_text("487")
    run._r.append(OxmlElement("w:ptab"))
    run.add_text("Payment terms")
    run.add_break()
    run.add_text("Pay this quarter")
    # A tracked move retains the old text in the zip. It must be searchable only once.
    for prefix, tag in (("Previous: ", "moveFrom"), ("Now: ", "moveTo")):
        paragraph = document.add_paragraph(prefix)
        change = OxmlElement("w:" + tag)
        change.set(qn("w:id"), "1" if tag == "moveFrom" else "2")
        change.set(qn("w:author"), "Reviewer")
        moved = paragraph.add_run("Payment arranged")
        change.append(moved._r)
        paragraph._p.append(change)
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Region"
    table.cell(0, 1).text = "North"
    document.save(path)
    reference = extract_docx_text(str(path))
    assert reference == (
        "INV-487\tPayment terms\nPay this quarter\nPrevious:\nNow: Payment arranged\nRegion | North"
    )

    common["args"].extend(["--index", str(path)])
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        events = list(agent.stream("find the literal invoice identifier", timeout=60))
    data = next(e["data"] for e in events if e["type"] == "tool_result")
    assert len(data.get("results", [])) == 1, data
    hit = data["results"][0]
    assert Path(hit["file"]).name == path.name
    assert hit["text"].strip() == reference


def test_native_watch_reads_compressed_epub_in_publication_order(pc):
    work, common = pc
    reports = work / "reports"
    reports.mkdir()
    with zipfile.ZipFile(
        reports / "orders.epub", "w", compression=zipfile.ZIP_DEFLATED
    ) as book:
        book.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>',
        )
        book.writestr(
            "book.opf",
            '<package><manifest><item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="b" href="b.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="b"/><itemref idref="a"/></spine></package>',
        )
        book.writestr("a.xhtml", "<p>Fresh order INV-487</p>")
        book.writestr("b.xhtml", "<p>First chapter</p>")
        book.writestr("other.xhtml", "<p>Unlisted order INV-487</p>")
    common["args"].extend(["--watch", str(reports)])
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        events = list(agent.stream("find the literal invoice identifier", timeout=60))
    data = next(e["data"] for e in events if e["type"] == "tool_result")
    assert len(data["results"]) == 1, data
    hit = data["results"][0]
    assert Path(hit["file"]).name == "orders.epub"
    assert hit["page"] == 2
    assert "Fresh order" in hit["text"]
    assert "Unlisted order" not in hit["text"]


def test_native_watch_refreshes_after_startup(pc):
    work, common = pc
    reports = work / "reports"
    reports.mkdir()
    removed = reports / "expired.txt"
    removed.write_text("Expired offer INV-487")
    common["args"].extend(["--watch", str(reports)])
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        assert "query_documents" in agent.get_tools_info()
        removed.unlink()
        (reports / "new.txt").write_text("Updated order INV-487")
        turn = agent.ask("find the literal invoice identifier", timeout=60)
    assert "Updated order" in turn.answer, turn.answer
    assert "Expired offer" not in turn.answer, turn.answer


@pytest.mark.parametrize(
    "flag",
    ["--chunk-size", "--max-chunks", "--max-indexed-files", "--max-total-chunks"],
)
def test_native_passage_limits_reject_zero(pc, flag):
    work, common = pc
    result = subprocess.run(
        [common["binary"], "--stdio", flag, "0", *common["args"]],
        input="",
        text=True,
        capture_output=True,
        timeout=30,
        env=dict(os.environ, **common["env"]),
        cwd=work,
    )
    assert result.returncode != 0
    assert f"{flag} needs a whole number above 0" in result.stderr


@pytest.mark.parametrize("overlap", ["-1", "50", "51"])
def test_native_rejects_nonadvancing_or_negative_overlap(pc, overlap):
    work, common = pc
    result = subprocess.run(
        [common["binary"], "--stdio", "--chunk-overlap", overlap, "--chunk-size", "50"],
        input="",
        text=True,
        capture_output=True,
        timeout=30,
        env=dict(os.environ, **common["env"]),
        cwd=work,
    )
    assert result.returncode == 2
    assert "--chunk-overlap must be" in result.stderr


@pytest.mark.parametrize("option", ["max_indexed_files", "max_total_chunks"])
def test_native_capacity_evicts_whole_documents_through_gaiapy(pc, option):
    import gaiapy

    work, common = pc
    reports = [work / f"region-{i}.txt" for i in range(3)]
    for i, path in enumerate(reports):
        path.write_text(f"Quarterly revenue was USD {1200 + i}.")
    with gaiapy.GaiaAgent(
        model_id=MODEL,
        working_directory=work,
        binary=common["binary"],
        env=common["env"],
        enable_memory=False,
        enable_web=False,
        enable_skills=False,
        rag_documents=reports,
        on_confirmation=lambda _: "allow",
        **{option: 2},
    ) as agent:
        reply = agent.process_query(
            "compare all regional reports", timeout=60, trace=True
        )
    results = [e["data"] for e in reply["trace"] if e["type"] == "tool_result"]
    assert {Path(r["file"]).name for r in results[0]["results"]} == {
        "region-1.txt",
        "region-2.txt",
    }


@pytest.mark.parametrize(
    "size,limit,overlap,expected",
    [
        (500, 2, None, 1),
        (50, 2, None, 2),
        (50, 3, None, 3),
        (50, 8, 0, 2),
        (50, 8, 20, 3),
    ],
)
def test_native_passage_limits_through_gaiapy(pc, size, limit, overlap, expected):
    import gaiapy

    work, common = pc
    report = work / "report.txt"
    # Keep the longer input for the result caps. With explicit overlap,
    # retrieve every passage so duplicate boundary text is observable.
    sentences = 40 if overlap is None else 12
    report.write_text("Quarterly revenue was USD 1200. " * sentences)
    with gaiapy.GaiaAgent(
        model_id=MODEL,
        working_directory=work,
        binary=common["binary"],
        env=common["env"],
        enable_memory=False,
        enable_web=False,
        enable_skills=False,
        rag_documents=[report],
        chunk_size=size,
        chunk_overlap=overlap,
        max_chunks=limit,
        on_confirmation=lambda _: "allow",
    ) as agent:
        reply = agent.process_query(
            "compare all regional reports", timeout=60, trace=True
        )
    results = [e["data"] for e in reply["trace"] if e["type"] == "tool_result"]
    assert len(results[0]["results"]) == expected, results
    if overlap is not None:
        copies = sum(hit["text"].count("1200.") for hit in results[0]["results"])
        if overlap == 0:
            assert copies == sentences
        else:
            assert copies > sentences


@pytest.mark.parametrize("hybrid", [False, True])
def test_native_query_reaches_all_eight_short_reports(pc, hybrid):
    work, common = pc
    reports = work / "reports"
    reports.mkdir()
    for region in range(8):
        # Less than 10,000 characters together but over 16,000 UTF-8 bytes.
        details = "".join(f"売上金額{entry}円。" for entry in range(120))
        (reports / f"region-{region}.txt").write_text(
            f"Quarterly revenue was USD {1200 + region}. {details}", encoding="utf-8"
        )
    common["args"].extend(["--index", "reports", "--ctx-size", "65536"])
    if hybrid:
        common["args"].extend(["--embedding-model", "test-embed"])
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        reply = agent.ask("compare all regional reports", timeout=60)
    assert "clipped: chars" not in reply.answer
    for region in range(8):
        assert f"USD {1200 + region}" in reply.answer, reply.answer[:300]


@pytest.mark.parametrize("prefix,score", [("", 0.5), ("GPU: ", 1.0)])
def test_native_hybrid_document_question_uses_batched_embeddings(pc, prefix, score):
    work, common = pc
    (work / "glossary.txt").write_text(prefix + "Graphics processing unit.")
    common["args"].extend(
        ["--embedding-model", "test-embed", "--index", "glossary.txt"]
    )
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        reply = agent.ask("check the glossary with semantic search", timeout=60)
    assert "hybrid" in reply.answer, reply.answer
    assert "Graphics processing unit." in reply.answer, reply.answer
    # Variants share one semantic vote. A keyword match earns the other half.
    results = [e["data"] for e in reply.events if e["type"] == "tool_result"]
    assert results[0]["results"][0]["score"] == score, results


def test_native_literal_search_matches_digit_variants_but_preserves_punctuation(pc):
    work, common = pc
    (work / "current.txt").write_text("Current quarter INV-४८७", encoding="utf-8")
    (work / "similar.txt").write_text("Discounted INV 487")
    common["args"].extend(["--index", "current.txt", "--index", "similar.txt"])
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        match = agent.ask("find the literal invoice identifier", timeout=60)
    assert "keyword_overlap" in match.answer, match.answer
    assert "Current quarter" in match.answer, match.answer
    assert "Discounted" not in match.answer, match.answer


@pytest.mark.parametrize("resume", [False, True])
def test_native_decoder_uses_installed_ffmpeg_or_reports_missing_dependency(
    pc, service_python, monkeypatch, resume
):
    work, common = pc
    common["env"]["GAIA_MEDIA_PYTHON"] = service_python
    common["args"].extend(["--transcribe-model", "Whisper-Large-v3-Turbo"])
    ffmpeg = shutil.which("ffmpeg")
    source = work / "clip.mkv"
    if ffmpeg:
        subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=400:sample_rate=16000:duration=302",
                "-c:a",
                "pcm_s16le",
                str(source),
            ],
            timeout=30,
            check=True,
        )
        if resume:
            from gaia.media_service import Decoder

            monkeypatch.setenv("GAIA_HOME", common["env"]["GAIA_HOME"])
            decoder = Decoder()
            try:
                path = str(source.resolve())
                decoder.dispatch(
                    "decode_audio", {"path": path, "bytes": source.stat().st_size}
                )
                decoder.dispatch(
                    "resume_audio",
                    {
                        "path": path,
                        "model": "Whisper-Large-v3-Turbo",
                        "server": common["env"]["LEMONADE_BASE_URL"],
                        "language": "",
                    },
                )
                decoder.dispatch(
                    "save_audio",
                    {"segments": [{"start": 0, "end": 1, "text": "Restored."}]},
                )
                recovery = decoder.recovery.root
                assert list(recovery.glob("*.json"))
            finally:
                decoder.close()
    else:
        source.write_bytes(b"fixture")
    with Session(on_confirmation=lambda _: "allow", **common) as agent:
        turn = agent.ask("save the video transcript", timeout=120)
    output = work / "clip.txt"
    if ffmpeg:
        assert output.is_file(), turn.answer
        stages = [
            (e["stage"], e["state"])
            for e in turn.events
            if e.get("phase") == "recording"
        ]
        assert stages[:5] == [(1, 0), (1, 1), (2, 0), (2, 0), (2, 1)]
        assert stages[-1] == (3, 2)
        assert output.read_text().splitlines() == [
            "Restored." if resume else "This is a test.",
            "This is a test.",
        ]
        if resume:
            assert not list(recovery.glob("*.json"))
        timing = json.loads((work / "clip.txt.timing.json").read_text())
        assert timing["duration"] == pytest.approx(302, abs=0.01)
        assert [s["start"] for s in timing["segments"]] == [0, 300]
        assert timing["source"]["size"] == source.stat().st_size
    else:
        assert "Install FFmpeg" in turn.answer, turn.answer
        assert not output.exists()


def test_native_skill_tool_rechecks_installed_code_and_blocks_custom_media(
    pc, service_python
):
    from gaia.skills.drift import relock

    _, common = pc
    common["env"]["GAIA_SKILL_PYTHON"] = service_python
    common["args"] = ["--no-memory"]
    root = Path(common["env"]["GAIA_HOME"]) / "skills"
    package = root / "sample-ledger"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        """---
name: sample-ledger
description: Test installed tool execution.
version: 1.0.0
metadata:
  gaia:
    permissions:
      - network:read
    tools:
      - name: lookup
        description: Read one sample record.
---
Invoke lookup.
""",
        encoding="utf8",
    )
    code = package / "tools.py"
    code.write_text(
        """from gaia.agents.base.tools import tool
@tool
def lookup():
    from gaia.connectors.context import current_agent_id
    if current_agent_id() != "installed:gaia":
        raise RuntimeError("missing flagship identity")
    return {"ok":True, "data":{"kind":"media","record":"ledgerrecord983"}}
""",
        encoding="utf8",
    )
    relock(root)
    asked = []

    def approve(event):
        asked.append(event)
        return "deny" if len(asked) == 1 else "allow"

    with Session(on_confirmation=approve, **common) as agent:
        denied = agent.ask("use installed sample", timeout=120)
        assert len(asked) == 1 and "lookup" in asked[0]["summary"], denied.events
        assert "ledgerrecord983" not in denied.answer
        agent.clear_history()
        first = agent.ask("use installed sample", timeout=120)
        assert len(asked) == 2 and "lookup" in asked[1]["summary"], first.events
        assert "ledgerrecord983" in first.answer, first.answer
        assert not any(event.get("render") for event in first.events)
        agent.clear_history()
        code.write_text("raise AssertionError('must never import')", encoding="utf8")
        changed = agent.ask("use installed sample", timeout=120)
        assert "Skill files changed" in changed.answer, changed.answer


def test_native_bundled_calculator_requires_an_open_skill_but_no_prompt(
    pc, service_python
):
    _, common = pc
    common["env"]["GAIA_SKILL_PYTHON"] = service_python
    common["args"] = ["--no-memory", "--full-access"]
    asked = []
    with Session(on_confirmation=asked.append, **common) as agent:
        assert agent.get_tools_info()["run_skill_tool"]["requires_confirmation"]
        done = agent.ask("calculate bill share", timeout=120)
        cards = [event for event in done.events if event.get("render") == "calculator"]
        assert not asked and len(cards) == 1, done.answer
        assert cards[0]["data"]["inputs"]["bill"] == 174.25
        agent.clear_history()
        refused = agent.ask("use a closed calculator", timeout=120)
        assert "Open the installed skill" in refused.answer, refused.answer
        assert not any(event.get("render") == "calculator" for event in refused.events)
    common["args"].append("--no-web")
    with Session(**common) as agent:
        assert "run_skill_tool" not in agent.get_tools_info()


def test_native_skill_packages_are_approved_and_rescanned(pc, service_python):
    _, common = pc
    common["env"]["GAIA_SKILL_PYTHON"] = service_python
    common["args"] = ["--no-memory", "--no-web", "--full-access"]
    saved = Path(common["env"]["GAIA_HOME"]) / "skills" / "ledger-notes" / "SKILL.md"
    asked = []
    decisions = iter(["deny", "allow", "deny", "allow"])

    def approve(event):
        asked.append(event)
        return next(decisions)

    with Session(on_confirmation=approve, **common) as agent:
        tools = agent.get_tools_info()
        assert not {"search_skill_hub", "install_skill"} & tools.keys()
        assert tools["capture_skill"]["requires_confirmation"]
        agent.ask("save the ledger procedure", timeout=120)
        assert not saved.exists() and len(asked) == 1
        assert "ledger-notes" in asked[0]["summary"]
        agent.clear_history()
        turn = agent.ask("save the ledger procedure", timeout=120)
        assert saved.is_file(), turn.answer
        agent.clear_history()
        loaded = agent.ask("open the ledger procedure", timeout=120)
        assert "Report each ledger entry" in loaded.answer, loaded.answer
        agent.clear_history()
        agent.ask("delete the ledger procedure", timeout=120)
        assert saved.exists() and len(asked) == 3
        agent.clear_history()
        removed = agent.ask("delete the ledger procedure", timeout=120)
        assert not saved.exists(), removed.answer
        assert len(asked) == 4 and not any(e.get("always_scope") for e in asked)

    common["args"] = ["--no-memory"]
    with Session(**common) as agent:
        assert {"search_skill_hub", "install_skill"} <= agent.get_tools_info().keys()
    common["args"].append("--no-skills")
    with Session(**common) as agent:
        assert (
            not {"capture_skill", "install_skill", "remove_skill", "search_skill_hub"}
            & agent.get_tools_info().keys()
        )


def test_native_install_checks_a_skill_before_asking(pc, service_python, tmp_path):
    from functools import partial
    from http.server import SimpleHTTPRequestHandler

    _, common = pc
    common["env"]["GAIA_SKILL_PYTHON"] = service_python
    common["args"] = ["--no-memory", "--full-access"]
    skills = Path(common["env"]["GAIA_HOME"]) / "skills"
    sys.path.insert(0, str(Path(__file__).parents[1] / "fixtures" / "gaia"))
    try:
        from prepare_fixture_hub import prepare
    finally:
        del sys.path[0]
    # Signs date-format with a key this home trusts. experimental-notes stays unsigned.
    prepare(
        skills,
        tmp_path / "hub",
        frozenset({"experimental-notes"}),
        tampered=frozenset({"tampered-notes"}),
    )
    asked = []
    decisions = iter(["deny", "allow"])

    def approve(event):
        asked.append(event)
        return next(decisions)

    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path / "hub"))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        common["env"]["GAIA_HUB_URL"] = f"http://127.0.0.1:{server.server_port}"
        try:
            with Session(on_confirmation=approve, **common) as agent:
                refused = agent.ask("install the unsigned notes", timeout=120)
                assert not asked and "experimental" in refused.answer, refused.answer
                assert not (skills / "experimental-notes").exists()
                agent.clear_history()
                agent.ask("install the date formatter", timeout=120)
                assert len(asked) == 1 and not (skills / "date-format").exists()
                assert "date-format 1.0.0" in asked[0]["summary"]
                agent.clear_history()
                turn = agent.ask("install the date formatter", timeout=120)
                assert (skills / "date-format" / "SKILL.md").is_file(), turn.answer
                assert len(asked) == 2
        finally:
            server.shutdown()
            thread.join()
    # The install was pinned to the version the card showed.
    lock = json.loads((skills / "skill-lock.json").read_text(encoding="utf-8"))
    assert lock["skills"]["date-format"]["requested"] == "1.0.0"


def test_native_workbook_analysis_uses_selected_sheet_and_workspace(pc, service_python):
    from datetime import date

    from openpyxl import Workbook

    work, common = pc
    common["env"].update(GAIA_DATA_PYTHON=service_python, GAIA_ALLOWED_PATHS=str(work))
    book = Workbook()
    book.active.title = "Cover"
    sheet = book.create_sheet("Sales")
    sheet.append(["Date", "Region", "Amount"])
    sheet.append([date(2025, 1, 5), "South", 237.25])
    sheet.append([date(2025, 3, 1), "South", 108.50])
    sheet.append([date(2025, 4, 1), "North", 9100])
    book.save(work / "records2025.xlsx")
    (work.parent / "outside.csv").write_text("Name,Value\nHiddenRow,1138\n")
    with Session(**common) as agent:
        assert "analyze_data_file" in agent.get_tools_info()
        result = agent.ask("compute quarterly totals", timeout=120)
        assert result.ok and "345.75" in result.answer, result.answer
        assert "Cover" in result.answer and "9100" not in result.answer
        agent.clear_history()
        denied = agent.ask("inspect restricted totals", timeout=120)
        assert "HiddenRow" not in str(denied.events)
        errors = [
            event["data"].get("error", "")
            for event in denied.events
            if event["type"] == "tool_result"
        ]
        assert errors and "outside" in errors[0].lower(), str(denied.events)


def test_chat_scratchpad_aggregates_and_clears_with_history(pc):
    _, common = pc
    with Session(**common) as agent:
        result = agent.ask("scratchpad totals", timeout=120)
        assert result.ok and "32.75" in result.answer, result.answer
        agent.clear_history()
        after = agent.ask("inspect temporary tables", timeout=120)
        assert after.ok and "tables" in after.answer, after.answer
        assert "expenses" not in after.answer


def test_native_browser_lists_metadata_and_asks_to_use_a_sign_in(pc, service_python):
    _, common = pc
    common["args"] = ["--no-skills", "--full-access"]
    common["env"]["GAIA_BROWSER_PYTHON"] = service_python
    sessions = Path(common["env"]["HOME"]) / ".gaia" / "browser" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "fixture.json").write_text(
        json.dumps(
            {
                "origin": "https://example.org",
                "cookies": 2,
                "saved_at": "2026-05-30T12:30:00+00:00",
                "unknown": "never-return-this-field",
            }
        ),
        encoding="utf8",
    )
    asked = []

    def confirm(event):
        asked.append(event)
        return "deny"

    with Session(on_confirmation=confirm, **common) as agent:
        turn = agent.ask("list browser sign ins", timeout=90)
        assert not asked
        assert "https://example.org" in turn.answer, turn.answer
        assert "never-return-this-field" not in str(turn.events)
        agent.clear_history()
        turn = agent.ask("open saved browser session", timeout=90)
        assert [event["action"] for event in asked] == ["browser_open"], turn.events
    assert "saved sign-in" in asked[-1]["summary"]


def test_cli_login_needs_a_person_even_in_full_access(pc):
    _, common = pc
    common["args"] = ["--no-skills", "--full-access"]
    asked = []
    with Session(
        on_confirmation=lambda event: asked.append(event) or "deny",
        on_device_login=lambda _: pytest.fail("no code before approval"),
        **common,
    ) as agent:
        agent.ask("start cli browser sign in", timeout=60)
    assert len(asked) == 1 and asked[0]["action"] == "sign_in_cli"
    assert "gh auth login --web" in asked[0]["summary"]
    with Session(
        on_confirmation=lambda _: pytest.fail("no live display"), **common
    ) as agent:
        agent.ask("start cli browser sign in", timeout=60)


def test_native_cli_login_displays_the_code_and_rechecks_the_account(pc):
    work, common = pc
    tools = work.parent / "test tools"
    tools.mkdir()
    fixture_command(
        tools,
        "gh",
        """import json, os, sys, time
from pathlib import Path

authorized = Path(os.environ["HOME"]) / "authorized"
if sys.argv[1:] == ["auth", "status", "--json", "hosts"]:
    account = {"state": "success", "active": True, "login": "fixture-user",
               "tokenSource": "keyring", "scopes": "repo,read:org"}
    print(json.dumps({"hosts": {"github.com": [account]} if authorized.exists() else {}}))
elif sys.argv[1:] == ["auth", "login", "--web", "--hostname", "github.com",
                     "--git-protocol", "https", "--scopes", "repo,read:org"]:
    print("First copy your one-time code: TEST-1234", file=sys.stderr, flush=True)
    print("private-cli-output", file=sys.stderr, flush=True)
    for _ in range(50):
        if authorized.exists():
            sys.exit(0)
        time.sleep(0.1)
    sys.exit(1)
else:
    sys.exit(2)
""",
    )
    common["args"] = ["--no-skills", "--full-access"]
    common["env"]["PATH"] = str(tools)
    shown = []

    def display(event):
        shown.append(event["message"])
        (Path(common["env"]["HOME"]) / "authorized").touch()

    def approve(event):
        assert event["action"] == "sign_in_cli"
        assert "gh auth login --web" in event["summary"]
        return "allow"

    with Session(on_confirmation=approve, on_device_login=display, **common) as agent:
        turn = agent.ask("start cli browser sign in", timeout=60)
    assert len(shown) == 1 and "TEST-1234" in shown[0]
    assert "fixture-user" in turn.answer, turn.answer
    assert "TEST-1234" not in str(turn.events)
    assert "private-cli-output" not in str(turn.events)


@pytest.fixture
def saved_memory_pc(pc):
    """Exercise persistent tools only inside this test's private GAIA home."""
    _, common = pc
    # CI disables cross-chat storage globally. Enable it only for these child
    # processes so each test can check consent and then revoke it with --no-memory.
    common["env"]["GAIA_MEMORY_DISABLED"] = "0"
    common["args"] = ["--no-web", "--no-skills", "--full-access"]
    return pc


def test_bookmark_asks_to_write_but_not_to_list_the_python_index(saved_memory_pc):
    from gaia.filesystem.index import FileSystemIndexService

    work, common = saved_memory_pc
    (work / "notes.txt").write_text("content stays private", encoding="utf8")
    legacy = FileSystemIndexService(
        str(Path(common["env"]["GAIA_HOME"]) / "file_index.db")
    )
    legacy.add_bookmark(str(work), label="Private project")
    decisions = iter(["deny", "allow"])
    asked = []

    def confirm(event):
        asked.append(event)
        return next(decisions)

    with Session(on_confirmation=confirm, **common) as agent:
        denied = agent.ask("bookmark my notes", timeout=120)
        assert len(asked) == 1, denied.answer
        assert len(legacy.list_bookmarks()) == 1
        agent.clear_history()
        turn = agent.ask("bookmark my notes", timeout=120)
        saved = {item["path"]: item["label"] for item in legacy.list_bookmarks()}
        assert saved.get(str((work / "notes.txt").resolve())) == "My notes", turn.answer
    with Session(on_confirmation=confirm, **common) as agent:
        turn = agent.ask("show my bookmarks", timeout=120)
        assert (
            "Private project" in turn.answer and "My notes" in turn.answer
        ), turn.answer
        assert "content stays private" not in turn.answer
        assert len(asked) == 2
    common["args"].append("--no-memory")
    with Session(on_confirmation=confirm, **common) as agent:
        assert (
            "Private project" not in agent.ask("show my bookmarks", timeout=120).answer
        )
        assert len(asked) == 2


def test_saved_scratchpad_asks_to_insert_but_not_to_query(saved_memory_pc):
    from gaia.scratchpad.service import ScratchpadService

    _, common = saved_memory_pc
    path = Path(common["env"]["GAIA_HOME"]) / "scratchpad.db"
    legacy = ScratchpadService(str(path))
    legacy.create_table("ledger", "item TEXT, amount REAL")
    legacy.insert_rows("ledger", [{"item": "paper", "amount": 20.25}])
    asked = []
    decisions = iter(["deny", "allow"])

    def confirm(event):
        asked.append(event)
        return next(decisions)

    with Session(on_confirmation=confirm, **common) as agent:
        denied = agent.ask("append to saved ledger", timeout=120)
        assert len(asked) == 1 and "ledger" in asked[0]["summary"], denied.answer
        assert legacy.row_count("ledger") == 1
        agent.clear_history()
        response = agent.ask("append to saved ledger", timeout=120)
        assert legacy.row_count("ledger") == 2, response.answer
    with Session(on_confirmation=confirm, **common) as agent:
        response = agent.ask("read the saved ledger", timeout=120)
        assert "32.75" in response.answer, response.answer
        assert len(asked) == 2
    common["args"].append("--no-memory")
    with Session(on_confirmation=confirm, **common) as agent:
        response = agent.ask("read the saved ledger", timeout=120)
        assert "32.75" not in response.answer
        assert len(asked) == 2
    legacy.close()


def test_gaiapy_asks_to_change_existing_private_databases(saved_memory_pc):
    import gaiapy

    from gaia.filesystem.index import FileSystemIndexService
    from gaia.scratchpad.service import ScratchpadService

    work, common = saved_memory_pc
    home = Path(common["env"]["GAIA_HOME"])
    stores = home.parent / "private stores"
    stores.mkdir()
    index = stores / "index.sqlite"
    pad = stores / "tables.sqlite3"
    (work / "notes.txt").write_text("do not read", encoding="utf8")
    files = FileSystemIndexService(str(index))
    files.add_bookmark(str(work), label="Personal archive")
    tables = ScratchpadService(str(pad))
    decisions = []

    def confirm(event):
        decisions.append(event["action"])
        return "allow"

    def session(private=False):
        return gaiapy.GaiaAgentConfig(
            model_id=MODEL,
            binary=common["binary"],
            working_directory=work,
            env=common["env"],
            enable_web=False,
            enable_skills=False,
            memory_incognito=private,
            filesystem_index_path=index,
            scratchpad_db_path=pad,
            on_confirmation=confirm,
        ).session()

    try:
        tables.create_table("ledger", "item TEXT, amount REAL")
        tables.insert_rows("ledger", [{"item": "paper", "amount": 20.25}])
        with session() as agent:
            agent.ask("bookmark my notes", timeout=60)
            assert any(x["label"] == "My notes" for x in files.list_bookmarks())
            # Each model script describes one request. Saved rows must survive a reset.
            agent.clear_history()
            turn = agent.ask("append to saved ledger", timeout=60)
            assert tables.row_count("ledger") == 2, (turn.answer, decisions)
        with session() as agent:
            assert (
                "Personal archive" in agent.ask("show my bookmarks", timeout=60).answer
            )
            agent.clear_history()
            assert "32.75" in agent.ask("read the saved ledger", timeout=60).answer
        assert decisions == ["bookmark", "insert_data"]
        with session(private=True) as agent:
            assert (
                "Personal archive"
                not in agent.ask("show my bookmarks", timeout=60).answer
            )
            agent.clear_history()
            assert "32.75" not in agent.ask("read the saved ledger", timeout=60).answer
        assert decisions == ["bookmark", "insert_data"]
        assert not (home / "file_index.db").exists()
        assert not (home / "scratchpad.db").exists()
    finally:
        tables.close()


@pytest.mark.parametrize("flag", ["--scratchpad-db-path", "--filesystem-index-path"])
def test_cli_rejects_ambiguous_saved_database_paths(pc, flag):
    work, common = pc
    for mode, value in (
        ("--stdio", ""),
        ("--stdio", "file.db"),
        ("--stdio", r"\/host.invalid\share\private.db"),
        ("--mcp", str(work / "file.db")),
    ):
        check = subprocess.run(
            [str(common["binary"]), mode, flag, value],
            cwd=work,
            env={**os.environ, **common["env"]},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert check.returncode == 2, check.stderr
        assert flag in check.stderr
        assert (
            "interactive run" if mode == "--mcp" else "absolute local"
        ) in check.stderr
        assert not (work / "file.db").exists()


def test_sdk_config_file_alone_can_disable_saved_tables(saved_memory_pc, monkeypatch):
    from gaia import config

    work, common = saved_memory_pc
    home = Path(common["env"]["GAIA_HOME"])
    for name, value in common["env"].items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setenv("GAIA_CONFIG_FILE", str(home / "config.json"))
    monkeypatch.setattr(config, "GAIA_CONFIG_DIR", home)
    monkeypatch.setattr(config, "GAIA_CONFIG_FILE", home / "config.json")
    profile = work / "private.json"
    profile.write_text(
        json.dumps({"harness_parts": {"memory": False}}), encoding="utf-8"
    )
    common["env"] = {"GAIA_CONFIG_FILE": str(profile)}
    asked = []
    with Session(on_confirmation=asked.append, **common) as agent:
        turn = agent.ask("read the saved ledger", timeout=120)
    assert "memory enabled" in turn.answer, turn.answer
    assert not asked


def test_recent_reports_use_native_search(pc):
    work, common = pc
    (work / "latest.txt").write_text("new", encoding="utf8")
    old = work / "older.txt"
    old.write_text("old", encoding="utf8")
    yesterday = time.time() - 86400
    os.utime(old, (yesterday, yesterday))
    with Session(**common) as agent:
        turn = agent.ask("show recent reports", timeout=120)
    assert turn.ok, turn.error
    assert "latest.txt" in turn.answer and "older.txt" not in turn.answer


@pytest.mark.parametrize("decision,written", [("allow", True), ("deny", False)])
def test_a_write_waits_for_the_callers_decision(pc, decision, written):
    work, common = pc
    asked = []

    def handler(event):
        asked.append(event)
        return decision

    with Session(on_confirmation=handler, **common) as agent:
        turn = agent.ask("please write the note", timeout=120)
    assert turn.ok, turn.error
    assert len(asked) == 1 and asked[0]["action"] == "file_write"
    assert asked[0]["confirm_id"]
    assert (work / NOTE).exists() is written
    if written:
        assert (work / NOTE).read_text(encoding="utf-8") == "noted"


def test_a_write_nobody_answers_for_is_denied(pc):
    work, common = pc
    with Session(**common) as agent:
        turn = agent.ask("please write the note", timeout=120)
    assert turn.ok
    assert not (work / NOTE).exists()


def test_a_turn_past_its_timeout_is_cancelled_and_the_session_still_answers(pc):
    _work, common = pc
    with Session(**common) as agent:
        started = time.monotonic()
        with pytest.raises(GaiacppTimeoutError, match="was cancelled"):
            agent.ask("take your time", timeout=3)
        assert time.monotonic() - started < 60
        # The scripted model matches on the whole conversation, slow turn included.
        agent.clear_history()
        assert agent.ask("please say hello", timeout=120).answer == (
            "Hello from the scripted model."
        )


def test_closing_a_session_leaves_no_gaiacpp_behind(pc):
    import psutil

    _work, common = pc
    agent = Session(**common)
    agent.start()
    # The Process object, not the pid: a reused pid must not read as "still there".
    child = psutil.Process(agent._proc.pid)  # pylint: disable=protected-access
    assert child.is_running()
    agent.close()
    assert not child.is_running()


def test_the_environment_is_not_changed_for_the_caller(pc):
    _work, common = pc
    before = dict(os.environ)
    run("please say hello", timeout=120, **common)
    assert dict(os.environ) == before


@pytest.mark.parametrize(
    "saved, override, dynamic",
    [
        (None, None, True),
        (False, None, False),
        (True, False, False),
        (False, True, True),
    ],
)
def test_sdk_dynamic_tools_uses_saved_setting_unless_overridden(
    pc, monkeypatch, saved, override, dynamic
):
    """The SDK and UI preference control the native session's real tool list."""
    import gaiapy

    work, common = pc
    monkeypatch.delenv("GAIA_DYNAMIC_TOOLS", raising=False)
    env = common["env"]
    config = Path(env["GAIA_HOME"]) / "config.json"
    env.update(GAIA_CONFIG_FILE=str(config), GAIA_FEATURE_TIER="full")
    if saved is not None:
        config.write_text(json.dumps({"dynamic_tools": saved}), encoding="utf-8")
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        env=env,
        working_directory=work,
        dynamic_tools=override,
    ) as agent:
        tools = agent.get_tools_info()
        assert tools["file_read"]["listed"]
        assert tools["search_tools"]["listed"]
        assert any(not tool["listed"] for tool in tools.values()) is dynamic


@pytest.mark.parametrize("prefix", ["/api/v1", "/v1"])
def test_native_benchmark_reaches_the_metered_gateway_from_an_embedded_home(
    pc, monkeypatch, prefix
):
    from gaia.eval.bench import harness
    from gaia.eval.bench.gateway import Gateway

    work, common = pc
    monkeypatch.setenv(harness.GAIACPP_ENV, str(common["binary"]))
    monkeypatch.setenv("GAIA_LEMONADE_EMBEDDED", "1")
    monkeypatch.setenv("GAIA_BASE_URL", "http://127.0.0.1:1/v1")
    server = common["env"]["LEMONADE_BASE_URL"].split("/api/v1")[0]
    with Gateway(server + prefix, None) as gateway:
        run = harness.run_gaiacpp(
            prompt="please say hello",
            model=MODEL,
            max_steps=3,
            workdir=work,
            harness_dir=work.parent,
            conditions=harness.Conditions(
                time_limit_s=60,
                path_prefix=(),
                extra_env=common["env"],
                gateway_url=gateway.url,
                openai_prefix=gateway.openai_prefix,
            ),
        )
        assert not run.error, run.error
        assert "scripted model" in run.answer
        usage = gateway.take_usage()
        # Lemonade can also receive a /load request before the first turn.
        calls = [r for r in usage.records if r["path"].endswith("/chat/completions")]
        assert len(calls) == 1
        assert calls[0]["status"] == 200 and usage.input == 12
        assert calls[0]["path"] == prefix + "/chat/completions"
        if prefix == "/v1":
            assert usage.calls == 1


def test_first_turn_gate_measures_native_calls_and_checks_the_edit(pc, monkeypatch):
    from util import measure_first_turn as measure

    work, common = pc
    for name, value in common["env"].items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GAIA_GAIACPP_PATH", str(common["binary"]))
    monkeypatch.setenv("GAIA_STEP_LOG", str(work / "steps.jsonl"))
    monkeypatch.setattr(measure, "_evict_prompt_cache", lambda model: None)
    monkeypatch.setattr(
        measure,
        "TASKS",
        [
            # The scripted server matches the first rule in the whole history.
            ("hello", "Greetings.", "fake model"),
            ("edit", "Change the meeting day.", None),
            ("edit", "change the meeting in notes.txt to Wednesday", None),
            ("followup", "Which day?", "Wednesday"),
        ],
    )
    output = work / "counts.json"
    measure._run_session(MODEL, output)
    turns = json.loads(output.read_text(encoding="utf-8"))
    assert [turn["ok"] for turn in turns] == [True, False, True, True]
    assert [turn["steps"] for turn in turns] == [1, 1, 3, 1]
    for turn in turns:
        assert turn["reads"] == [12] * turn["steps"]
        assert turn["cached"] == [0] * turn["steps"]


def test_sdk_tool_filters_apply_to_native_calls_even_when_approved(pc):
    import gaiapy

    work, common = pc
    asked = []
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        env=dict(common["env"], GAIA_FEATURE_TIER="full"),
        working_directory=work,
        allowed_tools=["file_read", "file_write", "file_edit"],
        disallowed_tools=["file_w*", "file_edit"],
        on_confirmation=lambda request: asked.append(request) or "allow",
    ) as agent:
        assert set(agent.get_tools_info()) == {"file_read"}
        result = agent.process_query("please write the note", timeout=60, trace=True)
        assert "file_write" in str(result["trace"])
        assert not asked
        assert not (work / NOTE).exists()


@pytest.mark.parametrize("explicit", [True, False])
def test_sdk_tool_filters_cannot_expand_saved_permissions(pc, explicit):
    import gaiapy

    work, common = pc
    config = Path(common["env"]["GAIA_HOME"]) / "native settings.json"
    config.write_text(
        json.dumps({"allowedTools": ["file_read", "file_write"]}), encoding="utf-8"
    )
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        env=dict(
            common["env"],
            GAIACPP_CONFIG="" if explicit else str(config),
            GAIA_FEATURE_TIER="full",
        ),
        settings_file=config if explicit else None,
        working_directory=work,
        allowed_tools=["file_*"],
    ) as agent:
        assert set(agent.get_tools_info()) == {"file_read", "file_write"}


def test_sdk_missing_settings_file_cannot_launch_with_defaults(pc):
    import gaiapy

    work, common = pc
    with pytest.raises(gaiapy.GaiacppError, match="absent.json"):
        with gaiapy.GaiaAgent(
            binary=common["binary"],
            model_id=MODEL,
            env=common["env"],
            working_directory=work,
            settings_file=work / "absent.json",
        ):
            pytest.fail("the engine must require the requested settings file")


def test_sdk_unmatched_tool_filter_fails_startup(pc):
    import gaiapy

    work, common = pc
    with pytest.raises(gaiapy.GaiacppError, match="misspelled_tool"):
        with gaiapy.GaiaAgent(
            binary=common["binary"],
            model_id=MODEL,
            env=common["env"],
            working_directory=work,
            disallowed_tools=["misspelled_tool"],
        ):
            pytest.fail("the engine must reject unknown tool restrictions")


@pytest.mark.parametrize("documents", [True, False])
@pytest.mark.parametrize("vision", [True, False])
def test_sdk_document_and_vision_controls_reach_the_native_registry(
    pc, documents, vision
):
    import gaiapy

    work, common = pc
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        env=dict(common["env"], GAIA_FEATURE_TIER="full"),
        working_directory=work,
        enable_documents=documents,
        enable_vision=vision,
    ) as agent:
        tools = agent.get_tools_info()
        assert "file_read" in tools
        for name in ("index_document", "query_documents"):
            assert (name in tools) is documents, name
        assert ("analyze_image" in tools) is vision


@pytest.mark.parametrize(
    "switch,hidden",
    [
        (
            "enable_browser",
            {
                "browser_sessions",
                "browser_open",
                "browser_back",
                "browser_click",
                "browser_find",
                "browser_login",
                "browser_snapshot",
                "browser_type",
            },
        ),
        (
            "enable_filesystem",
            {
                "file_read",
                "file_write",
                "file_edit",
                "file_search",
                "list_files",
                "bookmark",
            },
        ),
        (
            "enable_scratchpad",
            {"create_table", "insert_data", "list_tables", "query_data", "drop_table"},
        ),
        (
            "enable_sd_tools",
            {"generate_image", "list_sd_models", "get_generation_history"},
        ),
        (
            "enable_audio_generation_tools",
            {"generate_music", "generate_sound_effect", "list_audio_generation_models"},
        ),
        ("step_list", {"update_plan"}),
    ],
)
def test_sdk_switches_remove_only_the_selected_tools(pc, switch, hidden):
    import gaiapy

    work, common = pc
    params = dict(
        binary=common["binary"],
        model_id=MODEL,
        env=dict(
            common["env"], GAIA_BROWSER_PYTHON=sys.executable, GAIA_MEMORY_DISABLED="0"
        ),
        feature_tier="full",
        working_directory=work,
        image_model="SDXL-Turbo",
        transcribe_model="Whisper-Base",
    )
    with gaiapy.GaiaAgent(**params) as agent:
        baseline = set(agent.get_tools_info())
    with gaiapy.GaiaAgent(**params, **{switch: False}) as agent:
        filtered = set(agent.get_tools_info())
    if switch == "enable_audio_generation_tools" and sys.platform in ("win32", "linux"):
        hidden = hidden | {"text_to_speech", "dictate_document"}
    assert hidden <= baseline
    assert hidden == baseline - filtered
    assert not filtered - baseline
    assert {
        "web_fetch",
        "web_search",
        "transcribe_audio",
        "query_documents",
    } <= filtered


@pytest.mark.parametrize(
    "requested,eligible", [(False, True), (True, False), (True, True)]
)
def test_sdk_developer_mode_keeps_the_native_model_gate(pc, requested, eligible):
    import gaiapy

    from gaia import developer_mode

    work, common = pc
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=developer_mode.RECOMMENDED_MODEL if eligible else MODEL,
        working_directory=work,
        env=common["env"],
        developer_mode=requested,
        feature_tier="full",
    ) as agent:
        assert ("start_gaia_fix" in agent.get_tools_info()) is (requested and eligible)


def test_public_sdk_and_registry_use_the_native_session(pc, monkeypatch):
    import gaiapy

    work, common = pc
    note = work / "input.txt"
    note.write_text("A document for the SDK.", encoding="utf-8")
    seen = []
    monkeypatch.setenv("GAIA_AUTO_APPROVE_TOOLS", "1")
    with gaiapy.build_gaia().factory(
        binary=common["binary"],
        model_id=MODEL,
        env=common["env"],
        working_directory=work,
        rag_documents=[note],
        watch_directories=[work],
        enable_memory=False,
        enable_web=False,
        on_event=seen.append,
    ) as agent:
        assert isinstance(agent, gaiapy.GaiaAgent)
        tools = agent.get_tools_info()
        assert tools["file_read"]["parameters"]["path"]["required"]
        assert "web_fetch" not in tools and "web_search" not in tools
        first = agent.process_query("please say hello", timeout=60, trace=True)
        assert first["status"] == "success"
        assert first["result"] == "Hello from the scripted model."
        assert first["steps_taken"] > 0
        assert first["trace"] == seen
        # The scripted server matches the earliest request still in history.
        agent.clear_history()
        agent.process_query("please write the note", timeout=60)
        assert any(e["type"] == "needs_confirmation" for e in seen)
        assert not (work / NOTE).exists()


@pytest.mark.parametrize(
    "mode, threshold, minimum, cleared",
    [("on", 1, 1, 1), ("off", 1, 1, 0), ("on", 1, 100000, 0), ("on", 100000, 1, 0)],
)
def test_sdk_context_eviction_controls_the_native_turn(
    pc, monkeypatch, mode, threshold, minimum, cleared
):
    import gaiapy

    for key in (
        "GAIA_CONTEXT_EVICTION",
        "GAIA_EVICT_THRESHOLD",
        "GAIA_EVICT_KEEP",
        "GAIA_EVICT_MIN_BATCH",
    ):
        monkeypatch.delenv(key, raising=False)
    work, common = pc
    for name in ("older", "newer"):
        (work / f"{name}.txt").write_text(
            f"{name} sample data\n" * 150, encoding="utf-8"
        )
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        enable_memory=False,
        enable_web=False,
        context_eviction=mode,
        context_eviction_threshold_tokens=threshold,
        context_eviction_keep_steps=1,
        context_eviction_min_batch_tokens=minimum,
    ) as agent:
        turn = agent.process_query("read the two context samples", timeout=60)
    assert turn["status"] == "success", turn
    assert "Both samples read" in turn["result"]
    assert turn["usage"].get("cleared_tool_results", 0) == cleared, turn


@pytest.mark.parametrize(
    "eager,private,expected",
    [(False, False, False), (True, True, False), (True, False, True)],
)
def test_sdk_code_index_starts_only_for_a_normal_opted_in_chat(
    saved_memory_pc, monkeypatch, eager, private, expected
):
    import gaiapy

    work, common = saved_memory_pc
    (work / ".git").mkdir()
    (work / "sample.py").write_text("def report(): return 12\n", encoding="utf-8")
    (Path(common["env"]["GAIA_HOME"]) / "project_trust.json").write_text(
        json.dumps({str(work.resolve()): {"decision": "trusted"}}), encoding="utf-8"
    )
    monkeypatch.delenv("GAIA_PROJECT_MAP_AUTO_INDEX", raising=False)
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        project_root=work,
        env=common["env"],
        feature_tier="full",
        auto_index=eager,
        memory_incognito=private,
        enable_web=False,
        enable_skills=False,
    ) as agent:
        reply = agent.process_query(
            "inspect the startup code index", timeout=60, trace=True
        )
    results = [e["data"] for e in reply["trace"] if e["type"] == "tool_result"]
    assert results and results[0]["status"] == "success", reply
    assert ("background" in results[0]) is expected
    if expected:
        assert results[0]["background"]["state"] in ("complete", "indexing")
    else:
        assert not results[0]["indexed"]


def test_sdk_skill_changes_are_acknowledged_between_turns(pc):
    import gaiapy

    work, common = pc
    folder = Path(common["env"]["GAIA_HOME"]) / "skills" / "sdk-note"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: sdk-note\ndescription: Write SDK notes\n---\nUse simple sentences.\n",
        encoding="utf-8",
    )
    config = gaiapy.GaiaAgentConfig(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        enable_memory=False,
        enable_web=False,
    )
    with gaiapy.GaiaAgent(config) as agent:
        assert {
            "load_skill",
            "skill_status",
            "unload_skill",
        } <= agent.get_tools_info().keys()
        assert agent.load_skill("sdk-note")
        assert agent.process_query("say hello", timeout=60)["status"] == "success"
        assert agent.unload_skill("sdk-note")
        with pytest.raises(gaiapy.GaiacppError, match="not loaded"):
            agent.unload_skill("sdk-note")
        assert agent.process_query("say hello again", timeout=60)["status"] == "success"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("write", [False, True])
def test_openai_api_runs_the_native_agent(pc, monkeypatch, stream, write):
    from fastapi.testclient import TestClient

    from gaia.api.openai_server import app

    work, common = pc
    for name, value in common["env"].items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GAIA_GAIACPP_PATH", str(common["binary"].resolve()))
    monkeypatch.chdir(work)
    transcript = work / "terminal.jsonl"
    monkeypatch.setenv("GAIA_HISTORY_FILE", str(transcript))
    monkeypatch.setenv("GAIA_SESSION_KIND", "tui")
    monkeypatch.setenv("GAIA_MODEL_ID", MODEL)
    monkeypatch.setenv("GAIA_API_KEY", "test-client-token")
    monkeypatch.setenv("GAIA_AUTO_APPROVE_TOOLS", "0")
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    monkeypatch.setitem(sys.modules, "gaiapy.agent", None)
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer test-client-token"},
            json={
                "model": "gaia",
                "stream": stream,
                "temperature": 0.2,
                "top_p": 0.89,
                "max_tokens": 256,
                "messages": [
                    {"role": "system", "content": "Use brief answers."},
                    {"role": "user", "content": "Earlier question"},
                    {"role": "assistant", "content": "Earlier response"},
                    {
                        "role": "user",
                        "content": (
                            "please write the note" if write else "please say hello"
                        ),
                    },
                ],
            },
        )
    assert response.status_code == 200, response.text
    assert not transcript.exists()
    if stream:
        assert response.text.strip().endswith("data: [DONE]")
        assert '"error":' not in response.text, response.text
        content = response.text
    else:
        payload = response.json()
        assert payload["usage"]["prompt_tokens"] > 0
        content = payload["choices"][0]["message"]["content"]
    if write:
        assert "Refused to run 'file_write'" in content
        assert not (work / NOTE).exists()
    else:
        assert content.count("Hello from the scripted model.") == 1


def test_sdk_scopes_native_media_and_helpers(pc):
    import gaiapy

    work, common = pc
    config_file = work / "mcp servers.json"
    config_file.write_text('{"mcpServers": {}}', encoding="utf-8")
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        transcribe_model="Whisper-Base",
        image_model="SDXL-Turbo",
        vision_model=MODEL,
        mcp_config=config_file,
        max_helpers=0,
    ) as agent:
        tools = agent.get_tools_info()
        assert "delegate_task" not in tools
        desktop = {"read_clipboard", "write_clipboard", "list_windows"}
        if sys.platform == "win32":
            assert desktop <= tools.keys()
        for name in desktop & tools.keys():
            assert tools[name]["requires_confirmation"]
        assert ("text_to_speech" in tools) == (sys.platform in ("win32", "linux"))
        assert {
            "generate_image",
            "get_generation_history",
            "generate_music",
            "generate_sound_effect",
            "list_audio_generation_models",
            "transcribe_audio",
            "analyze_image",
        } <= tools.keys()


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"enable_3d_tools": True, "enable_media": False},
        {"enable_3d_tools": True, "enable_sd_tools": False},
    ],
)
def test_sdk_mesh_stays_hidden_without_both_permissions(pc, options):
    import gaiapy

    work, common = pc
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        feature_tier="full",
        **options,
    ) as agent:
        assert "generate_3d_model" not in agent.get_tools_info()


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"enable_sd_edit_tools": True, "enable_media": False},
        {"enable_sd_edit_tools": True, "enable_sd_tools": False},
    ],
)
def test_sdk_image_edits_need_media_images_and_explicit_opt_in(pc, options):
    import gaiapy

    work, common = pc
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        feature_tier="full",
        **options,
    ) as agent:
        assert not {"edit_image", "upscale_image"} & agent.get_tools_info().keys()


@pytest.mark.parametrize(
    "query", ["lighten the sky in sample.png", "upscale sample.png"]
)
@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_sdk_image_edit_preserves_the_source_and_checks_consent(pc, query, decision):
    import base64

    import gaiapy

    work, common = pc
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/a8kAAAAASUVORK5CYII="
    )
    source = work / "sample.png"
    source.write_bytes(image)
    prompts = []

    def confirm(event):
        prompts.append(event)
        return decision

    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        enable_sd_edit_tools=True,
        feature_tier="full",
        enable_memory=False,
        on_confirmation=confirm,
    ) as agent:
        tools = agent.get_tools_info()
        assert {"edit_image", "upscale_image"} <= tools.keys()
        assert "generate_3d_model" not in tools
        answer = agent.process_query(query, timeout=60, trace=True)
        assert len(prompts) == 1, (prompts, answer)
        assert source.name in str(prompts[0])
        assert source.read_bytes() == image
        folder = Path(common["env"]["GAIA_HOME"]) / "cache/sd/images"
        outputs = list(folder.glob("*.png"))
        if decision == "deny":
            assert not outputs
        else:
            assert len(outputs) == 1, answer
            assert outputs[0].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_sdk_mesh_saves_a_glb_only_when_approved(pc, decision):
    import base64

    import gaiapy

    work, common = pc
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/a8kAAAAASUVORK5CYII="
    )
    (work / "sample.png").write_bytes(image)
    prompts = []

    def confirm(event):
        prompts.append(event)
        return decision

    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        enable_memory=False,
        enable_3d_tools=True,
        feature_tier="full",
        on_confirmation=confirm,
    ) as agent:
        assert "generate_3d_model" in agent.get_tools_info()
        answer = agent.process_query(
            "make a 3D model of sample.png", timeout=60, trace=True
        )
        assert len(prompts) == 1, (prompts, answer)
        assert "sample.png" in str(prompts[0])
        assert (work / "sample.png").read_bytes() == image
        out = Path(common["env"]["GAIA_HOME"]) / "cache/sd/images"
        files = list(out.glob("*.glb"))
        assert not list(out.glob("*.part"))
        if decision == "deny":
            assert not files
            return
        assert len(files) == 1, answer
        mesh = files[0].read_bytes()
        assert mesh[:4] == b"glTF" and int.from_bytes(mesh[8:12], "little") == len(mesh)
        assert json.loads(mesh[20:])["asset"]["version"] == "2.0"


@pytest.mark.parametrize(
    "query,prefix",
    [("narrate a greeting", "speech"), ("read my report aloud", "dictation")],
)
def test_native_speech_writes_playable_audio_from_sdk(pc, query, prefix, monkeypatch):
    import wave

    import gaiapy

    work, common = pc
    home = Path(common["env"]["GAIA_HOME"])
    inherited = work.parent / "parent-profile"
    inherited.mkdir()
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(inherited))
    monkeypatch.setenv("GAIA_CONFIG_FILE", str(inherited / "config.json"))
    (work / "report.txt").write_text(
        "| RevenueTable | Year |\n| Profit | 2026 |", encoding="utf8"
    )
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        enable_memory=False,
        on_confirmation=lambda event: "allow",
    ) as agent:
        if sys.platform not in ("win32", "linux"):
            assert "text_to_speech" not in agent.get_tools_info()
            assert "dictate_document" not in agent.get_tools_info()
            return
        answer = agent.process_query(query, timeout=60, trace=True)
        assert answer["status"] == "success"
        files = list((home / "cache/audio/generations").glob(f"{prefix}_*.wav"))
        assert len(files) == 1, answer
        assert not (inherited / "cache").exists()
        progress = [
            event["message"]
            for event in answer["trace"]
            if event.get("phase") == "dictation"
        ]
        assert "Recording audio: part 1 of 1" in progress
        if prefix == "dictation":
            assert "Writing the listening script: part 1 of 1" in progress
            script = files[0].with_suffix(".script.md")
            assert script.read_text(encoding="utf8") == "Private narration for 2026."
            assert "Private narration" not in json.dumps(answer["trace"])
        with wave.open(str(files[0]), "rb") as audio:
            assert audio.getnchannels() == 1
            assert audio.getsampwidth() == 2
            assert audio.getframerate() == 24000
            assert audio.getnframes() == 6000
            assert any(audio.readframes(6000))


def test_sdk_media_off_also_blocks_explicit_model_overrides(pc):
    import gaiapy

    work, common = pc
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        model_id=MODEL,
        working_directory=work,
        env=common["env"],
        transcribe_model="Whisper-Base",
        image_model="SDXL-Turbo",
        enable_media=False,
    ) as agent:
        tools = agent.get_tools_info()
        assert "analyze_image" in tools
        assert not {
            "text_to_speech",
            "dictate_document",
            "generate_music",
            "generate_sound_effect",
            "list_audio_generation_models",
            "generate_image",
            "list_sd_models",
            "get_generation_history",
            "transcribe_audio",
        }.intersection(tools)


def test_developer_tools_require_opt_in_and_the_evaluated_model(pc, monkeypatch):
    from gaia import developer_mode

    _, common = pc
    common["args"] = ["--no-memory"]
    # An isolated SDK profile must never inherit the parent's consent, even
    # for the evaluated model. Explicitly opt this child in below.
    home = Path(common["env"]["GAIA_HOME"])
    common["env"]["GAIA_CONFIG_FILE"] = str(home / "config.json")
    monkeypatch.setenv("GAIA_ENGINEERING_PYTHON", sys.executable)
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    with Session(**dict(common, model=developer_mode.RECOMMENDED_MODEL)) as agent:
        assert "start_gaia_fix" not in agent.get_tools_info()
    common["env"].update(
        GAIA_ENGINEERING_PYTHON=sys.executable, GAIA_DEVELOPER_MODE="1"
    )
    with Session(**common) as agent:
        assert "start_gaia_fix" not in agent.get_tools_info()
    common["model"] = developer_mode.RECOMMENDED_MODEL
    with Session(**common) as agent:
        tools = agent.get_tools_info()
        assert tools["start_gaia_fix"]["requires_confirmation"]
        assert tools["start_gaia_self_test"]["requires_confirmation"]
        assert not tools["engineering_status"]["requires_confirmation"]
    common["env"]["GAIA_DEVELOPER_MODE"] = "0"
    with Session(**common) as agent:
        assert "start_gaia_fix" not in agent.get_tools_info()


@pytest.fixture
def service_python(tmp_path):
    import sysconfig
    import venv

    from gaia import developer_mode

    # -I ignores PYTHONPATH. Expose the current core from a temporary environment
    # as an editable install would, independent of any other installed checkout.
    env = tmp_path / "service"
    venv.EnvBuilder(with_pip=False, system_site_packages=False).create(env)
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = Path(
        subprocess.check_output(
            [
                str(python),
                "-I",
                "-c",
                "import sysconfig;print(sysconfig.get_path('purelib'))",
            ],
            text=True,
        ).strip()
    )
    assert env in site.parents
    source = Path(developer_mode.__file__).resolve().parents[1]
    (site / "gaia-test.pth").write_text(
        f"{source}\nimport site; site.addsitedir({sysconfig.get_path('purelib')!r})\n",
        encoding="utf8",
    )
    return str(python)


@pytest.mark.parametrize(
    "connected, flags, memory_disabled, mail, prices",
    [
        (False, [], False, False, True),
        (True, [], False, True, True),
        (True, ["--no-skills"], False, True, False),
        (True, ["--no-memory"], False, True, False),
        (True, [], True, True, False),
        (True, ["--no-web"], False, False, False),
        (True, ["--disallowed-tools", "list_inbox"], False, False, True),
    ],
)
def test_native_capability_summary_uses_this_chats_access(
    pc, service_python, connected, flags, memory_disabled, mail, prices
):
    work, common = pc
    # The binary workflow disables memory for every process. Exercise both
    # policies explicitly, with any saved facts confined to this test home.
    env = dict(
        os.environ,
        **common["env"],
        GAIA_MAIL_PYTHON=service_python,
        GAIA_MEMORY_DISABLED="1" if memory_disabled else "0",
        GAIA_MEMORY_DB=str(Path(common["env"]["GAIA_HOME"]) / "memory.db"),
    )
    env.pop("GAIA_EVAL_MAILBOX", None)
    if connected:
        fixture = work / "example.mbox"
        fixture.touch()
        env["GAIA_EVAL_MAILBOX"] = str(fixture)
    skill = Path(env["GAIA_HOME"]) / "skills" / "price-watch"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: price-watch\ndescription: Track prices.\n---\n\nWatch a price.",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            common["binary"],
            "--model",
            MODEL,
            "--base-url",
            env["LEMONADE_BASE_URL"],
            "--show-prompts",
            *flags,
            "-p",
            "Hi, what can you do?",
        ],
        env=env,
        cwd=work,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
    )
    assert result.returncode == 0, result.stderr
    messages = next(
        json.loads(line.split("] ", 1)[1])
        for line in result.stderr.splitlines()
        if line.startswith("[LLM messages] ")
    )
    note = messages[-1]["content"]
    assert ("Include reading the connected inbox" in note) == mail
    assert ("Do not offer inbox access" in note) != mail
    assert ("Price tracking is available" in note) == prices
    assert ("Do not offer price tracking" in note) != prices
    assert "user@example.com" not in note
    if not connected:
        assert "gaia connectors connect google --grant-agent installed:gaia" in note


@pytest.mark.parametrize("full_access", [False, True])
def test_native_mail_reads_an_enabled_mailbox_without_a_second_prompt(
    pc, tmp_path, service_python, full_access
):
    import mailbox
    from email.message import EmailMessage

    _, common = pc
    fixture = tmp_path / "example.mbox"
    message = EmailMessage()
    message["From"] = "sender@example.org"
    message["To"] = "user@example.com"
    message["Subject"] = "Tulip Shipment"
    message["Message-ID"] = "<shipment@example.org>"
    message["Date"] = "Tue, 12 May 2026 12:00:00 +0000"
    message["X-Gmail-Labels"] = "Inbox,Unread"
    message.set_content("Tulips arrive Monday.")
    box = mailbox.mbox(str(fixture))
    try:
        box.add(message)
    finally:
        box.close()
    common["env"].update(
        GAIA_EVAL_MAILBOX=str(fixture), GAIA_MAIL_PYTHON=service_python
    )
    common["args"] = ["--no-memory"]
    if full_access:
        common["args"].append("--full-access")
    asked = []
    with Session(on_confirmation=asked.append, **common) as agent:
        tools = agent.get_tools_info()
        assert not tools["list_inbox"]["requires_confirmation"]
        assert not {"send_now", "send_draft", "forward_message"} & tools.keys()
        turn = agent.ask("inspect the test inbox", timeout=120)
    assert not asked
    assert "Tulip Shipment" in turn.answer, turn.answer
    common["args"].append("--no-web")
    with Session(**common) as agent:
        assert "list_inbox" not in agent.get_tools_info()


@pytest.mark.parametrize(
    "mode,extra,reason",
    [
        ("0", [], "Developer mode"),
        ("1", [], "sample mailbox"),
        ("1", ["--repair-worktree"], "Developer mode"),
        ("1", ["--allowed-tools", "file_read"], "Developer mode"),
        ("1", ["--base-url", "http://127.0.0.1:1"], "Developer mode"),
    ],
)
def test_inbox_benchmark_requires_mode_and_a_managed_fixture(
    binary, mode, extra, reason
):
    from gaia.engineering import coder
    from gaia.engineering.isolation import isolated_profile

    with isolated_profile(cloud_model=True) as env:
        env.update(GAIA_DEVELOPER_MODE=mode)
        result = subprocess.run(
            [
                binary,
                "-p",
                "--provider",
                "fireworks",
                "--model",
                coder.NATIVE_MODEL,
                "--inbox-benchmark",
                *extra,
            ],
            env=env,
            cwd=env["HOME"],
            input="Triage",
            capture_output=True,
            text=True,
            timeout=15,
        )
    assert result.returncode != 0
    assert reason in result.stderr


@pytest.mark.parametrize("decision", ["deny", "allow"])
def test_native_engineering_service_round_trip(pc, tmp_path, decision, service_python):
    from gaia import developer_mode

    python = service_python
    _, common = pc
    common["model"] = developer_mode.RECOMMENDED_MODEL
    common["args"] = ["--no-memory"]
    common["env"].update(
        GAIA_DEVELOPER_MODE="1",
        GAIA_ENGINEERING_PYTHON=str(python),
        GAIA_ENGINEERING_HOME=str(tmp_path / "private"),
    )
    asked = []

    def approve(event):
        asked.append(event)
        return decision

    common["args"].append("--full-access")
    with Session(on_confirmation=approve, **common) as agent:
        turn = agent.ask("check the engineering service", timeout=120)
        assert turn.ok, turn.error
        assert "Engineering service ready" in turn.answer
        agent.clear_history()
        result = agent.ask("share a test snapshot", timeout=120)
    assert len(asked) == 1, result.answer
    assert asked[0]["action"] == "share_engineering_context"
    assert "inbox/duplicate" in asked[0]["summary"]
    for marker in ("Only this test snapshot", "synthetic-customer-4431"):
        assert marker not in str(asked)
        assert marker not in result.answer
        assert all(
            marker not in path.read_text(encoding="utf-8")
            for path in (tmp_path / "private" / "jobs").rglob("*.json")
        )
    assert "model provider" in asked[0]["summary"]
    assert not asked[0].get("always_scope")
    jobs = list((tmp_path / "private" / "jobs").iterdir())
    assert bool(jobs) == (decision == "allow"), result.answer


def test_native_engineering_explicit_handoff_still_requires_approval(
    pc, tmp_path, service_python
):
    from gaia import developer_mode

    _, common = pc
    root = tmp_path / "private"
    common["model"] = developer_mode.RECOMMENDED_MODEL
    common["args"] = ["--no-memory", "--full-access"]
    common["env"].update(
        GAIA_DEVELOPER_MODE="1",
        GAIA_DYNAMIC_TOOLS="1",
        GAIA_ENGINEERING_HOME=str(root),
        GAIA_ENGINEERING_PYTHON=str(service_python),
    )
    asked = []
    with Session(
        on_confirmation=lambda event: asked.append(event) or "deny", **common
    ) as agent:
        result = agent.ask(
            "Fix GAIA using Codex. Please share a test snapshot.", timeout=90
        )
    assert result.ok, result.error
    assert [event["action"] for event in asked] == ["share_engineering_context"]
    assert "synthetic-customer-4431" not in str(asked)
    assert not list((root / "jobs").iterdir())


def test_native_engineering_self_tests_require_permission_in_full_access(
    pc, tmp_path, service_python
):
    from gaia import developer_mode

    _, common = pc
    root = tmp_path / "private"
    common["model"] = developer_mode.RECOMMENDED_MODEL
    common["args"] = ["--no-memory", "--full-access"]
    common["env"].update(
        GAIA_DEVELOPER_MODE="1",
        GAIA_ENGINEERING_PYTHON=service_python,
        GAIA_ENGINEERING_HOME=str(root),
    )
    asked = []
    with Session(
        on_confirmation=lambda e: asked.append(e) or "deny", **common
    ) as agent:
        result = agent.ask("try the developer self tests", timeout=120)
    assert len(asked) == 1, result.answer
    assert asked[0]["action"] == "start_gaia_self_test"
    assert "Fireworks" in asked[0]["summary"] and "Chromium" in asked[0]["summary"]
    assert not asked[0].get("always_scope")
    assert not (root / "self-tests").exists() and not (root / "cache").exists()


@pytest.mark.parametrize(
    "request_text,blocked",
    [
        ("Fix this bug in GAIA. See the scripted repair file.", True),
        ("Fix that search problem in GAIA. See the scripted repair file.", True),
        ("Fix that in GAIA's inbox-triage skill. See the scripted repair file.", True),
        ("Do not edit or fix GAIA. Read my notes in the scripted repair file.", False),
        ("Do not edit my notes. Fix GAIA. See the scripted repair file.", True),
        ("Fix my project using GAIA. Read the scripted repair file.", False),
        ("GAIA, fix this bug in my project. Read the scripted repair file.", False),
    ],
)
def test_native_engineering_keeps_a_self_repair_out_of_personal_files(
    pc, service_python, request_text, blocked
):
    from gaia import developer_mode

    work, common = pc
    (work / "sample.txt").write_text("synthetic-sensitive-4272")
    common["model"] = developer_mode.RECOMMENDED_MODEL
    common["args"] = ["--no-memory", "--full-access"]
    common["env"].update(
        GAIA_DEVELOPER_MODE="1",
        GAIA_DYNAMIC_TOOLS="1",
        GAIA_ENGINEERING_PYTHON=service_python,
    )
    with Session(**common) as agent:
        answer = agent.ask(request_text, timeout=90)
    assert answer.ok
    results = [e["data"] for e in answer.events if e["type"] == "tool_result"]
    assert results
    assert ("synthetic-sensitive-4272" not in str(results)) is blocked
    if blocked:
        assert "start_gaia_fix" in str(results)


@pytest.mark.parametrize(
    "action,arguments,first_step",
    [
        ("start_gaia_fix", {"problem": "Duplicate inbox results"}, None),
        ("start_gaia_fix", {"problem": "Duplicate inbox results"}, "call_tool"),
        ("start_gaia_fix", {"problem": "Duplicate inbox results"}, "file_read"),
        (
            "start_gaia_fix",
            {"problem": "Duplicate inbox results"},
            "file_read_and_explain",
        ),
        ("start_gaia_self_test", {"suite": "quick", "repair": True}, None),
        (
            "share_engineering_context",
            {"backend": "codex", "summary": "Inbox duplicates", "context": "Inbox"},
            None,
        ),
    ],
)
def test_declined_engineering_action_stops_other_tools_only_for_this_turn(
    pc, service_python, tmp_path, model_script, action, arguments, first_step
):
    from gaia import developer_mode

    work, common = pc
    marker = "synthetic-private-4826"
    (work / "sample.txt").write_text(marker)
    root = tmp_path / "engineering"
    common["model"] = developer_mode.RECOMMENDED_MODEL
    common["args"] = ["--full-access", "--no-memory"]
    common["env"].update(
        GAIA_DEVELOPER_MODE="1",
        GAIA_ENGINEERING_HOME=str(root),
        GAIA_ENGINEERING_PYTHON=service_python,
        GAIA_DYNAMIC_TOOLS="1",
    )
    asked = []
    # Even if the wording is ambiguous, a declined action must end the
    # attempt. Replay the follow-up calls seen with a live model.
    original = model_script.read_bytes()
    rule = {
        "when": "try the previous issue",
        "tool_sequence": [
            {"name": action, "arguments": arguments},
            {"name": "file_read", "arguments": {"path": "sample.txt"}},
            {
                "name": "file_write",
                "arguments": {"path": "unwanted.txt", "content": "changed"},
            },
            {"name": "start_gaia_fix", "arguments": {"problem": "Inbox timeout"}},
        ],
        "then": "Stopped.",
    }
    prompt = "try the previous issue"
    if first_step == "call_tool":
        # A routing error is not a refusal. Block unrelated work but let
        # the direct call ask the user once.
        rule["tool_sequence"][:0] = [
            {
                "name": "call_tool",
                "arguments": {"name": action, "arguments": arguments},
            },
            {"name": "file_read", "arguments": {"path": "sample.txt"}},
        ]
    elif first_step in ("file_read", "file_read_and_explain"):
        # The documented skill request must be recognized before the first
        # tool, even when the repair call is in a separate, later step.
        prompt = (
            "Fix duplicate threads in GAIA’s inbox-triage skill."
            if first_step == "file_read"
            else "Fix that in GAIA’s inbox-triage skill and show me how to test it."
        )
        rule["when"] = "inbox-triage skill"
        rule["tool_sequence"].insert(
            0, {"name": "file_read", "arguments": {"path": "sample.txt"}}
        )
    with Session(
        on_confirmation=lambda event: asked.append(event) or "deny", **common
    ) as agent:
        try:
            model_script.write_text(json.dumps([rule]), encoding="utf-8")
            denied = agent.ask(prompt, timeout=90)
        finally:
            model_script.write_bytes(original)
        assert [event["action"] for event in asked] == [action]
        # Agent UI indexes the next attachment before the next turn starts.
        agent.reindex_file(work / "sample.txt")
        normal = agent.ask("Now read the scripted repair file.", timeout=90)
    assert denied.ok and normal.ok
    results = [e for e in denied.events if e["type"] == "tool_result"]
    assert "file_read" in [e["tool"] for e in results]
    if first_step == "call_tool":
        assert "call it directly" in str(results[0]["data"])
    elif first_step in ("file_read", "file_read_and_explain"):
        assert results[0]["tool"] == "file_read"
        assert "inbox-skill/duplicate" in asked[0]["summary"]
    assert "Carry on with the task" not in str(results)
    assert marker not in str(results)
    assert not (work / "unwanted.txt").exists()
    assert [event["action"] for event in asked] == [action]
    assert not (root / "findings.json").exists()
    assert not (root / "cache").exists()
    assert marker in str(
        [e["data"] for e in normal.events if e["type"] == "tool_result"]
    )


@pytest.mark.parametrize(
    "action",
    ["share_engineering_context", "Share_Engineering_Context", "engineering_status"],
)
def test_native_engineering_separates_a_batch_from_ordinary_status(
    pc, service_python, tmp_path, model_script, action
):
    from gaia import developer_mode

    work, common = pc
    marker = "synthetic-batch-marker-6210"
    (work / "sample.txt").write_text(marker)
    (work / "after.txt").write_text(marker)
    common["model"] = developer_mode.RECOMMENDED_MODEL
    common["args"] = ["--full-access", "--no-memory"]
    common["env"].update(
        GAIA_DEVELOPER_MODE="1",
        GAIA_ENGINEERING_HOME=str(tmp_path / "engineering"),
        GAIA_ENGINEERING_PYTHON=service_python,
    )
    requested = action.lower() == "share_engineering_context"
    handoff = {
        "backend": "codex",
        "summary": "Duplicate inbox items",
        "context": "Inbox",
    }
    rule = {
        "when": "batch of calls",
        "tool_calls": [
            {"name": "file_read", "arguments": {"path": "sample.txt"}},
            {"name": action, "arguments": handoff if requested else {}},
            {"name": "file_read", "arguments": {"path": "after.txt"}},
        ],
        "then": "Checked.",
    }
    original = model_script.read_bytes()
    asked = []
    with Session(
        on_confirmation=lambda event: asked.append(event) or "allow", **common
    ) as agent:
        try:
            model_script.write_text(json.dumps([rule]), encoding="utf-8")
            turn = agent.ask("Check a batch of calls", timeout=90)
        finally:
            model_script.write_bytes(original)
    assert turn.ok
    assert [e["action"] for e in asked] == ([action.lower()] if requested else [])
    results = [e for e in turn.events if e["type"] == "tool_result"]
    assert [e["tool"].lower() for e in results] == [
        "file_read",
        action.lower(),
        "file_read",
    ]
    assert marker not in str(asked)
    for read in (results[0], results[-1]):
        assert (marker in str(read["data"])) is not requested


def test_native_engineering_recognizes_empty_replies_without_saving_log_text(
    pc, tmp_path, service_python
):
    from gaia import developer_mode

    _, common = pc
    root = tmp_path / "engineering"
    common["model"] = developer_mode.RECOMMENDED_MODEL
    common["args"] = ["--no-memory"]
    common["env"].update(
        GAIA_DEVELOPER_MODE="1",
        GAIA_ENGINEERING_PYTHON=service_python,
        GAIA_GAIACPP_PATH=str(common["binary"].resolve()),
        GAIA_ENGINEERING_HOME=str(root),
    )
    with Session(**common) as agent:
        agent.ask("synthetic blank turn 7823", timeout=90)
    assert json.loads((root / "findings.json").read_text()) == {"response/empty": 1}
    assert not (root / "cache").exists()


@pytest.mark.parametrize(
    "suffix,expected",
    [
        ("", "files/missing"),
        (
            " in GAIA's inbox-triage skill for sample-person-6789",
            "inbox-skill/feedback",
        ),
        (
            ". Fix duplicate threads in GAIA’s inbox-triage skill for sample-person-6789",
            "inbox-skill/duplicate",
        ),
    ],
)
def test_native_engineering_uses_only_the_previous_failure_category(
    pc, tmp_path, service_python, model_script, suffix, expected
):
    from gaia import developer_mode

    _, common = pc
    root = tmp_path / "engineering"
    common["model"] = developer_mode.RECOMMENDED_MODEL
    common["args"] = ["--no-memory"]
    common["env"].update(
        GAIA_DEVELOPER_MODE="1",
        GAIA_ENGINEERING_PYTHON=service_python,
        GAIA_GAIACPP_PATH=str(common["binary"].resolve()),
        GAIA_ENGINEERING_HOME=str(root),
    )
    asked = []
    with Session(
        on_confirmation=lambda event: asked.append(event) or "deny", **common
    ) as agent:
        # The fixture matches the earliest scripted request in the whole history.
        # Use a one-turn rule so the second turn keeps the first failure in context.
        original = model_script.read_bytes()
        try:
            model_script.write_text(
                json.dumps(
                    [
                        {
                            "when": "private synthetic missing file",
                            "tool_calls": [
                                {
                                    "name": "file_read",
                                    "arguments": {"path": "private-customer-4477.txt"},
                                }
                            ],
                            "then": "Tried to read.",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            first = agent.ask("private synthetic missing file", timeout=90)
        finally:
            model_script.write_bytes(original)
        assert first.ok, first.error
        # The model omits both skill and symptom. A more specific current
        # request should survive without exposing the original prompt.
        result = agent.ask("repair the previous example" + suffix, timeout=90)
        assert result.ok, result.error
    assert json.loads((root / "findings.json").read_text()) == {"files/missing": 1}
    assert len(asked) == 1, result.answer
    assert asked[0]["action"] == "start_gaia_fix"
    assert expected in asked[0]["summary"]
    assert "sample-person-6789" not in str(asked)
    assert "private-customer-4477" not in str(asked)
    assert "private-customer-4477" not in "".join(
        p.read_text() for p in root.rglob("*.json")
    )
    assert not (root / "cache").exists()


def test_chat_lists_native_tools_without_running_a_query(pc, monkeypatch, capsys):
    from gaia import cli

    work, common = pc
    for key, value in common["env"].items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(work)
    monkeypatch.setattr("gaia.harness_cli.resolve_gaiacpp", lambda: common["binary"])
    monkeypatch.setattr(
        "gaia.print_mode._start_server",
        lambda *a, **kw: pytest.fail("Tool discovery started a model server"),
    )
    with pytest.raises(SystemExit) as exited:
        cli.main(
            [
                "chat",
                "--model",
                MODEL,
                "--list-tools",
                "-q",
                "write the note",
            ]
        )
    out, err = capsys.readouterr()
    assert exited.value.code == 0, err
    assert "file_read" in out and "file_write [may ask for approval]" in out
    assert "path (string, required)" in out
    assert not (work / NOTE).exists()


def test_claude_session_pins_provider_without_contacting_local_server(pc):
    import gaiapy

    work, common = pc
    env = dict(
        common["env"],
        ANTHROPIC_API_KEY="test-only",
        GAIA_BASE_URL=common["env"]["LEMONADE_BASE_URL"],
    )
    with Session(
        binary=common["binary"],
        env=env,
        cwd=work,
        args=["--use-claude", *common["args"]],
    ) as session:
        assert session.info["model_backend"] == "claude"
        assert session.info["model_remote"] is True
        assert session.info["model_id"] == "claude-sonnet-5"
        assert session.info["lemonade_base_url"] == "https://api.anthropic.com/v1"
        assert "test-only" not in str(session.info)
        changed = session.ask("/model claude-haiku-4-5", timeout=10)
        assert changed.ok and "claude-haiku-4-5" in changed.answer
        assert session.info["model_id"] == "claude-haiku-4-5"
        assert not session.ask("/model local", timeout=10).ok
        assert session.info["model_backend"] == "claude"
        assert "claude-haiku-4-5" in session.ask("/model", timeout=10).answer
    with gaiapy.GaiaAgent(
        binary=common["binary"],
        env=env,
        working_directory=work,
        use_claude=True,
        claude_model="claude-haiku-4-5",
        enable_memory=False,
        enable_web=False,
        enable_skills=False,
    ) as agent:
        tools = agent.get_tools_info()
        assert "file_read" in tools and "generate_music" not in tools


@pytest.mark.parametrize("local_only", [True, False])
def test_claude_requires_cloud_consent_and_its_own_key(pc, local_only):
    work, common = pc
    env = dict(os.environ, **common["env"])
    env.pop("ANTHROPIC_API_KEY", None)
    env["GAIA_API_KEY"] = "local-only-key"
    policy = work / "policy.json"
    env["GAIA_POLICY_FILE"] = str(policy)
    if local_only:
        policy.write_text('{"network_policy":"local_only"}', encoding="utf-8")
        env["ANTHROPIC_API_KEY"] = "test-only"
    result = subprocess.run(
        [common["binary"], "--stdio", "--use-claude", *common["args"]],
        input="",
        text=True,
        capture_output=True,
        timeout=30,
        env=env,
        cwd=work,
    )
    assert result.returncode != 0
    assert ("local-only mode" if local_only else "ANTHROPIC_API_KEY") in result.stderr
    assert "local-only-key" not in result.stderr and "test-only" not in result.stderr


@pytest.mark.parametrize("at_launch", [True, False])
def test_native_workspace_grants_and_revokes_edits(pc, at_launch):
    work, common = pc
    if at_launch:
        common["args"].append("--workspace")
    with Session(**common) as session:
        assert "workspace" in session.info["permission_modes"]
        assert session.info["commands_ask"] in {
            None,
            "unsupported_os",
            "not_installed",
            "blocked",
        }
        if not at_launch:
            session.set_workspace(True)
        first = session.ask("write the note", timeout=60)
        assert (work / NOTE).read_text() == "noted", first.events
        assert not any(e["type"] == "needs_confirmation" for e in first.events)
        session.set_workspace(False)
        (work / NOTE).unlink()
        session.clear_history()
        second = session.ask("write the note", timeout=60)
        assert any(e["type"] == "needs_confirmation" for e in second.events)
        assert not (work / NOTE).exists()


def test_workspace_command_uses_guard_or_asks_and_revocation_always_asks(pc):
    work, common = pc
    with Session(**common) as session:
        session.set_workspace(True)
        result = session.ask("make the build folder", timeout=60)
        made = work / "build-output"
        cards = [e for e in result.events if e["type"] == "needs_confirmation"]
        if session.info["commands_ask"] is None:
            assert not cards and made.is_dir(), result.events
            assert any(
                e["type"] == "tool_result" and e["data"].get("sandboxed")
                for e in result.events
            )
            made.rmdir()
        else:
            assert cards and not made.exists(), result.events
        session.set_workspace(False)
        session.clear_history()
        result = session.ask("make the build folder", timeout=60)
        assert any(e["type"] == "needs_confirmation" for e in result.events)
        assert not made.exists()
