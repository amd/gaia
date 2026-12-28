# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Exercise the release timer on the app and engine built for this PR.

A scripted model supplies the replies. Only the measurements' presence is
tested on hosted runners. Hardware limits belong to the release comparison.
"""

import json

import pytest

from gaia.harness_modes import text_twin
from tests.integration.harness_contract.surfaces import shell_call
from tests.integration.harness_contract.world import (
    _TITLE_PROMPT,
    SAVED_MODEL,
    gaiacpp_binary,
)
from util import compare_app_speed as speed


class ScriptedApp(speed.App):
    def send(self, session, text):
        # The fake matches the first user message in a chat. Update its reply
        # on each turn so it can answer the three different one-word requests.
        if text.startswith("Reply with only the word"):
            reply = {"when": "Reply with only the word", "then": text.split()[-1]}
        elif text.startswith("Read the file"):
            reply = {
                "when": "the launch code word",
                "tool_calls": [
                    {
                        "name": "file_read",
                        "arguments": {"path": (self.work / "launch.txt").as_posix()},
                    }
                ],
                "then": "marigold",
            }
        elif text.startswith("Run this command"):
            reply = {
                "when": "Run this command",
                "tool_calls": [shell_call("gaiacpp", text.split(": ", 1)[1])],
                "then": "done",
            }
        else:
            assert text == speed.COUNT
            reply = {
                "when": "Count from 1 to 150",
                "then": " ".join(map(str, range(1, 151))),
            }
        self.play([{"when": _TITLE_PROMPT, "then": "Speed trial"}, reply])
        return super().send(session, text)


@pytest.mark.parametrize("size", ["balanced", "light"])
def test_app_speed_measurement_reaches_every_wait(tmp_path, monkeypatch, size):
    binary = gaiacpp_binary()
    if binary is None:
        pytest.fail(
            "Build gaiacpp and set GAIA_TEST_GAIACPP to run the app measurement."
        )
    app = ScriptedApp(tmp_path / "app with spaces", speed.REPO, binary)
    monkeypatch.setattr(speed, "READING_S", 0.25)
    try:
        text_only = text_twin(SAVED_MODEL)
        assert text_only
        app.start_model_server(
            models=[SAVED_MODEL, text_only], FAKE_LEMONADE_TOKEN_SECONDS="0.025"
        )
        state = json.loads(app.state_file.read_text(encoding="utf-8"))
        leg = speed.measure(app, state, SAVED_MODEL, size)
        assert app.config()["last_model"] == (
            text_only if size == "light" else SAVED_MODEL
        )
        assert leg.selected == app.config()["last_model"]
        assert not leg.missing, leg.missing
        assert set(leg.numbers) == speed.EXPECTED
        assert all(value > 0 for value in leg.numbers.values())
    finally:
        app.stop()
