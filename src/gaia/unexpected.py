# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which failures are worth offering Send feedback for.

A failure that names its own remedy (Local only, no model, no memory, no credit,
a rate limit, a wrong key, a stop) is expected. A bug in GAIA, or a model failure
nothing here can explain, is not.
"""

from __future__ import annotations

import sqlite3

#: What a bug raises. GAIA's own refusals are ValueError, RuntimeError, OSError or
#: its own types, so those count only when the model layer can't explain them.
_BUGS = (
    ArithmeticError,
    AssertionError,
    AttributeError,
    ImportError,
    LookupError,
    NameError,
    NotImplementedError,
    RecursionError,
    TypeError,
    UnicodeError,
    sqlite3.DatabaseError,
)


def is_unexpected(exc: BaseException) -> bool:
    """Whether *exc* is a fault in GAIA, not a refusal that names its remedy."""
    from gaia.disk_full import is_disk_full

    if is_disk_full(exc):
        return False
    from gaia.llm.providers.lemonade import classify_lemonade_exception

    if classify_lemonade_exception(exc) is not None:
        return is_unexplained_reply(exc)
    return isinstance(exc, _BUGS) and not type(exc).__module__.startswith("gaia.")


def is_unexplained_reply(failure: BaseException) -> bool:
    """Whether a turn that ended with *failure* has no cause GAIA can name."""
    from gaia.llm.failure_record import is_recordable
    from gaia.llm.providers.lemonade import (
        LemonadeOutputCorruptedError,
        LemonadeServerError,
        LemonadeToolCallFloodError,
        classify_lemonade_exception,
    )

    known = classify_lemonade_exception(failure)
    if known is None:
        return is_recordable(failure)
    return isinstance(
        known,
        (LemonadeServerError, LemonadeOutputCorruptedError, LemonadeToolCallFloodError),
    )
