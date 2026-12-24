# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every scope GAIA can ask for has a plain-language line on the consent screen."""

import pytest

from gaia.agents.tools._calendar.scopes import CALENDAR_SCOPES
from gaia.agents.tools._email.scopes import DECLARED_SCOPES
from gaia.connectors.catalog.google import GOOGLE_SPEC
from gaia.connectors.catalog.microsoft import MICROSOFT_SPEC
from gaia.connectors.providers import google, microsoft


@pytest.mark.parametrize(
    "spec, descriptions",
    [
        (GOOGLE_SPEC, google.SCOPE_DESCRIPTIONS),
        (MICROSOFT_SPEC, microsoft.SCOPE_DESCRIPTIONS),
    ],
    ids=["google", "microsoft"],
)
def test_every_scope_has_a_description(spec, descriptions):
    asked = {
        *spec.available_scopes,
        *DECLARED_SCOPES[spec.id],
        CALENDAR_SCOPES[spec.id],
    }
    missing = sorted(asked - set(descriptions))
    assert not missing, f"the consent screen would show these raw: {missing}"
