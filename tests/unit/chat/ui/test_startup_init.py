# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Integration tests for boot-time initialization and system status init_state."""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gaia.ui.server import create_app
from gaia.version import LEMONADE_VERSION

logger = logging.getLogger(__name__)


@pytest.fixture
def app():
    """Create FastAPI app with in-memory database."""
    return create_app(db_path=":memory:")


@pytest.fixture
def client(app):
    """Create test client that triggers lifespan (startup/shutdown)."""
    with TestClient(app) as c:
        yield c


# ── App Wiring ────────────────────────────────────────────────────────────


def test_create_app_has_dispatch_queue(app):
    """Lifespan wires up a DispatchQueue on app.state."""
    from gaia.ui.dispatch import DispatchQueue

    # Must enter TestClient context to trigger lifespan
    with TestClient(app):
        queue = getattr(app.state, "dispatch_queue", None)
        assert queue is not None
        assert isinstance(queue, DispatchQueue)


# ── /api/system/status init_state ─────────────────────────────────────────


def test_system_status_includes_init_state(client):
    """GET /api/system/status returns init_state field."""
    resp = client.get("/api/system/status")
    assert resp.status_code == 200
    data = resp.json()
    assert "init_state" in data
    assert data["init_state"] in ("initializing", "ready", "degraded")


def test_system_status_includes_init_tasks(client):
    """GET /api/system/status returns init_tasks list."""
    resp = client.get("/api/system/status")
    assert resp.status_code == 200
    data = resp.json()
    assert "init_tasks" in data
    assert isinstance(data["init_tasks"], list)


def test_system_status_defaults_without_queue():
    """SystemStatus defaults to init_state='ready' when constructed directly."""
    from gaia.ui.models import SystemStatus

    status = SystemStatus()
    assert status.init_state == "ready"
    assert status.init_tasks == []


def test_status_init_tasks_has_no_error_field(client):
    """init_tasks in /api/system/status should never contain error strings."""
    resp = client.get("/api/system/status")
    data = resp.json()
    for task in data.get("init_tasks", []):
        # InitTaskInfo has only name + step + status — no error field
        assert "error" not in task


# ── Startup Tasks ─────────────────────────────────────────────────────────

_EN_LOCALE = (
    Path(__file__).resolve().parents[4] / "src/gaia/apps/webui/src/i18n/locales/en.ts"
)


def test_startup_dispatches_visible_tasks(app):
    """The lifespan dispatches the visible startup steps, and none loads a model."""
    with TestClient(app):
        queue = app.state.dispatch_queue
        steps = {j.step for j in queue.get_visible_jobs()}
        assert "check_server" in steps
        assert "load_model" not in steps


def test_status_names_each_startup_step(client):
    """The status payload carries each task's step, which the UI translates."""
    tasks = client.get("/api/system/status").json()["init_tasks"]
    assert "check_server" in {t["step"] for t in tasks}


def test_every_visible_startup_step_has_a_ui_string(app):
    """A visible step without banner.boot.<step> would read as the generic line."""
    english = _EN_LOCALE.read_text(encoding="utf-8")
    with TestClient(app):
        for job in app.state.dispatch_queue.get_visible_jobs():
            assert job.step, f"visible startup job {job.name!r} has no step id"
            assert f"'banner.boot.{job.step}':" in english, (
                f"add 'banner.boot.{job.step}' to every locale in "
                "src/gaia/apps/webui/src/i18n/locales/"
            )


# ── Boot never seeds a local model for a cloud selection ──────────────────


def _run_boot_check(app):
    """Run the lifespan until the "Checking LLM server" job finishes."""
    import time

    from gaia.ui.dispatch import JobStatus

    with TestClient(app):
        queue = app.state.dispatch_queue
        job = next(
            j for j in queue.get_visible_jobs() if j.name == "Checking LLM server"
        )
        deadline = time.monotonic() + 10
        while job.status not in (JobStatus.DONE, JobStatus.FAILED):
            assert time.monotonic() < deadline, "boot check never finished"
            time.sleep(0.05)
        return job


@pytest.mark.parametrize(
    "selected", ["fireworks.deepseek-v4p1-flash", "Gemma-4-E4B-it-GGUF"]
)
def test_boot_check_never_loads_a_model(app, selected):
    """The boot reachability check loads nothing on an idle Lemonade, local or
    cloud selection: seeding there downloaded the model before setup ran."""
    from unittest.mock import MagicMock, patch

    from gaia.llm.lemonade_client import LemonadeStatus
    from gaia.llm.lemonade_manager import LemonadeManager
    from gaia.ui.dispatch import JobStatus

    app.state.db.set_setting("custom_model", selected)
    client = MagicMock()
    client.base_url = "http://localhost:13305/api/v1"
    client.get_model_max_context_window.return_value = None
    client.get_status.return_value = LemonadeStatus(
        version=LEMONADE_VERSION, running=True, context_size=0, loaded_models=[]
    )

    LemonadeManager.reset()
    try:
        with patch("gaia.llm.lemonade_manager.LemonadeClient", return_value=client):
            job = _run_boot_check(app)
    finally:
        LemonadeManager.reset()

    assert job.status == JobStatus.DONE
    client.load_model.assert_not_called()
    client.pull_model.assert_not_called()


def _run_startup(app, model="Gemma-4-E4B-it-GGUF"):
    """Run every startup job against an idle, mocked Lemonade."""
    import time
    from unittest.mock import MagicMock, patch

    from gaia.ui.dispatch import JobStatus

    app.state.db.set_setting("custom_model", model)
    lemonade = MagicMock()
    lemonade.get_model_info.return_value = {"id": model, "downloaded": True}
    idle = MagicMock(status_code=200)
    idle.json.return_value = {"all_models_loaded": []}
    warm_ups = []

    with (
        patch("gaia.llm.lemonade_manager.LemonadeManager.ensure_ready"),
        patch("httpx.get", return_value=idle),
        patch("gaia.llm.lemonade_client.LemonadeClient", return_value=lemonade),
        patch(
            "gaia.ui.warmup.request_warm_up",
            side_effect=lambda *a, **k: warm_ups.append((a, k)),
        ),
    ):
        with TestClient(app):
            queue = app.state.dispatch_queue
            deadline = time.monotonic() + 10
            while any(
                queue.get_job(j.id).status not in (JobStatus.DONE, JobStatus.FAILED)
                for j in queue.get_visible_jobs()
            ):
                assert time.monotonic() < deadline, "startup never finished"
                time.sleep(0.05)
            restore = next(
                j
                for j in queue._jobs.values()  # pylint: disable=protected-access
                if j.name == "Restoring the last model"
            )
            while restore.status not in (JobStatus.DONE, JobStatus.FAILED):
                assert time.monotonic() < deadline, "model restore never finished"
                time.sleep(0.05)
            while not warm_ups:
                assert time.monotonic() < deadline, "no warm-up was asked for"
                time.sleep(0.05)
    return lemonade, warm_ups


@pytest.mark.parametrize(
    "model", ["Gemma-4-E4B-it-GGUF", "gemma4-it-e4b-FLM", "amd.DeepSeek-V4.1-Flash"]
)
def test_startup_leaves_loading_to_a_background_warm_up(app, model):
    """Nothing loads outside the warm-up, which checks this PC has room first."""
    from gaia.ui import warmup

    lemonade, warm_ups = _run_startup(app, model)

    lemonade.load_model.assert_not_called()
    lemonade.pull_model.assert_not_called()
    assert warm_ups == [((warmup.APP_START,), {})]
    assert warmup.APP_START in warmup.BACKGROUND_REASONS


def test_the_first_message_imports_no_agent_code():
    """Those imports take seconds and ran on the event loop, with the message."""
    import subprocess
    import sys

    code = (
        "import sys, gaia.ui.server\n"
        "from gaia.ui._chat_helpers import preload_turn_modules\n"
        "preload_turn_modules()\n"
        "before = set(sys.modules)\n"
        "from gaia.ui import _chat_helpers as chat\n"
        "chat._mask_title_secrets('a title', 'a question')\n"
        "from gaia.agents.base.agent import TurnCancel\n"
        "from gaia.ui.sidecar.relay import relay_query\n"
        "late = sorted(m for m in set(sys.modules) - before if m.startswith('gaia'))\n"
        "assert not late, late\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_startup_does_not_wait_on_saved_sign_in_check(monkeypatch):
    """A keychain read stuck on a macOS prompt must not stop the server answering."""
    import threading

    import gaia.connectors.api as connectors_api

    answered = threading.Event()
    gave_up = threading.Event()

    def _stuck_on_keychain_prompt():
        if not answered.wait(timeout=10):
            gave_up.set()

    monkeypatch.setattr(connectors_api, "tripwire_check", _stuck_on_keychain_prompt)

    with TestClient(create_app(db_path=":memory:")) as c:
        assert c.get("/api/health").status_code == 200
        answered.set()

    assert not gave_up.is_set()


# ── An idle backend stays light ───────────────────────────────────────────

_IDLE_PROBE = """
import sys, time

class Block:  # The packaged backend ships without the Python agent.
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("gaiapy", "gaia_agent"):
            raise ModuleNotFoundError(name, name=name)

sys.meta_path.insert(0, Block())
from fastapi.testclient import TestClient
from gaia.ui.dispatch import JobStatus
from gaia.ui.server import create_app

app = create_app(db_path=":memory:")
with TestClient(app) as client:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        jobs = app.state.dispatch_queue.get_visible_jobs()
        if jobs and all(j.status not in (JobStatus.PENDING, JobStatus.RUNNING) for j in jobs):
            break
        time.sleep(0.1)
    else:
        raise SystemExit("startup jobs never finished")
    client.get("/api/system/status")
    print("LOADED", [m for m in ("numpy", "pypdf", "gaia.rag.sdk") if m in sys.modules])
"""


def test_starting_the_backend_loads_no_document_libraries(tmp_path):
    """Chat runs in the agent program, so an idle backend never needs numpy."""
    env = {
        **os.environ,
        "GAIA_HOME": str(tmp_path),
        "GAIA_NO_DAEMON": "1",
        "LEMONADE_BASE_URL": "http://127.0.0.1:1/api/v1",
    }
    out = subprocess.run(
        [sys.executable, "-c", _IDLE_PROBE],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
        check=False,
    )
    assert "LOADED []" in out.stdout, out.stdout[-500:] + out.stderr[-2000:]
