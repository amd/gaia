# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI translates the model-server outage sentences in chat (#9806).

The app matches the backend's sentences by text to show them in the user's
language; a reworded sentence would go back to English-only in Arabic.
"""

from pathlib import Path

import pytest

from gaia.llm.surface_hints import APP_OTHER_SERVER_DOWN_HINT, APP_SERVER_DOWN_HINT
from gaia.ui.sidecar.relay import ENGINE_START_FAILED_MESSAGE, SERVER_DOWN_MESSAGE

WEBUI = Path(__file__).resolve().parents[2] / "src/gaia/apps/webui/src"

SENTENCES = {
    "server.engineStartFailed": ENGINE_START_FAILED_MESSAGE,
    "server.serverDown": SERVER_DOWN_MESSAGE,
    "server.serverDownHint": APP_SERVER_DOWN_HINT,
    "server.otherServerDownHint": APP_OTHER_SERVER_DOWN_HINT,
}


@pytest.mark.parametrize("key,sentence", SENTENCES.items())
def test_the_app_matches_the_sentence_the_backend_sends(key, sentence):
    matcher = (WEBUI / "utils/failedTurn.ts").read_text(encoding="utf-8")
    assert f"[\"{sentence}\", '{key}']" in matcher


@pytest.mark.parametrize("locale", ["en", "ar", "de", "es-419", "pt-BR"])
def test_every_language_words_them(locale):
    text = (WEBUI / f"i18n/locales/{locale}.ts").read_text(encoding="utf-8")
    for key in SENTENCES:
        assert f"'{key}':" in text, (locale, key)
