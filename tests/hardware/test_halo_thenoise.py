# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A TheNoise image model on a real Strix Halo, as an installed GAIA.

The path of a user whose Lemonade already has a TheNoise model: setup offers it
beside SDXL-Turbo, the choice is saved as Settings saves it, and GAIA's image
tool makes a real picture with it. TheNoise runs only where Lemonade has its
ROCm build, which is Linux; on Windows setup and Settings hide it.

Opt-in like the rest of tests/hardware: ``GAIA_HW_RUN=1``, or
``GAIA_HW_REQUIRE=1`` in CI, which fails instead of skipping.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from halo_harness import GEMMA, Scenario, evidence  # noqa: E402
from test_halo_harness_surfaces import _MISSING, Installed, _section  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.real_model]
if _MISSING:
    pytestmark.append(pytest.mark.skip(reason=_MISSING))


@pytest.fixture(scope="module")
def installed():
    """GAIA installed for a new user, its own Lemonade and the Agent UI backend running."""
    scenario = Scenario("thenoise")
    app = Installed(scenario)
    try:
        scenario.gaia("config", "set", "default_model", GEMMA)
        scenario.gaia(
            "init", "--profile", "minimal", "--gaia-lemonade", "--yes", timeout=3600
        )
        app.start_backend()
        yield app
    finally:
        app.stop()
        killed = scenario.cleanup()
        evidence(f"- thenoise cleanup: force-killed {killed or 'nothing'}")


#: Lemonade's TheNoise engine and the GPU build it ships for this machine.
THENOISE_BACKEND = "thenoise:rocm"
#: Long enough for a first TheNoise model download on the pool's network.
THENOISE_PULL_S = 7200
PNG_MAGIC = bytes([0x89]) + b"PNG" + bytes([0x0D, 0x0A, 0x1A, 0x0A])

_IMAGE_TOOL = """
import json, sys
from gaia.sd.mixin import SDToolsMixin

host = SDToolsMixin()
host.init_sd(follow_user_settings=True)
print("RESULT " + json.dumps(host._generate_image(sys.argv[1])))
"""


def test_a_thenoise_model_on_the_server_creates_an_image(installed):
    """A TheNoise model already on the user's server is offered, saved and used.

    The path of a user who has one: setup lists it beside SDXL-Turbo, the choice
    is saved like Settings saves it, and GAIA's image tool makes a real picture
    with it. TheNoise runs only where Lemonade has its ROCm build, as here.
    """
    from gaia.llm.lemonade_client import LemonadeClient
    from gaia.sd.settings import image_defaults

    _section("A TheNoise image model on the server")
    scenario = installed.scenario
    _, port, key = scenario.server()
    client = LemonadeClient(
        base_url=f"http://localhost:{port}/api/v1", api_key=key, verbose=False
    )
    recipe = (client.get_system_info().get("recipes") or {}).get("thenoise")
    assert recipe, "this Lemonade lists no TheNoise engine; update Lemonade"
    states = {b: v.get("state") for b, v in (recipe.get("backends") or {}).items()}
    evidence(f"- TheNoise backends here: {states}")
    if states.get("rocm") != "installed":
        client.install_backend(THENOISE_BACKEND, timeout=1800)

    listed = client.list_models(show_all=True)["data"]
    # An image creator, as setup counts one (gaia.sd.settings): TheNoise's
    # upscalers are its smallest models, and setup rightly never offers them.
    noise = sorted(
        (
            m
            for m in listed
            if m.get("recipe") == "thenoise"
            and "image" in (m.get("labels") or [])
            and "upscaling" not in (m.get("labels") or [])
            and image_defaults(m)
        ),
        key=lambda m: m.get("size") or float("inf"),
    )
    assert noise, "Lemonade's catalog has no TheNoise model that creates images"
    model = noise[0]["id"]
    if not noise[0].get("downloaded"):
        client.pull_model(model, timeout=THENOISE_PULL_S)
    evidence(f"- TheNoise model: `{model}` ({noise[0].get('size')} GB)")

    plan = installed.api("GET", "/api/setup/plan")
    assert plan.status_code == 200, plan.text
    row = next((e for e in plan.json()["catalog"] if e["id"] == model), None)
    assert row and row["image_choice"], f"setup does not offer {model}: {row}"

    saved = installed.api("PUT", "/api/images/settings", json={"model": model})
    assert saved.status_code == 200, saved.text

    prompt = "a red lighthouse on a cliff at sunset"
    ran = scenario.run(
        [sys.executable, "-c", _IMAGE_TOOL, prompt], timeout=1800, check=False
    )
    result = next(
        (
            line[len("RESULT ") :]
            for line in ran.output.splitlines()
            if line.startswith("RESULT ")
        ),
        None,
    )
    assert result, f"the image tool printed no result: {ran.output[-3000:]}"
    image = json.loads(result)
    assert image.get("status") != "error", image
    assert image.get("model") == model, image
    path = Path(image["image_path"])
    assert path.is_file() and path.read_bytes()[:8] == PNG_MAGIC, path
    evidence(f"- PASS: GAIA's image tool made {path.name} with `{model}`")
