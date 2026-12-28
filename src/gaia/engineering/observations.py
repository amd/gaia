# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Convert repeated native observations into optional, bounded local proposals."""

from __future__ import annotations

import time

from gaia import developer_mode
from gaia.engineering.findings import Finding, Findings
from gaia.engineering.repository import repository_lock
from gaia.engineering.store import atomic_json, is_json_integer, read_json

WINDOW = 24 * 60 * 60
MAX_DAILY = 2
THRESHOLD = 2


class Proposals:
    """One proposal per undismissed category and at most two per rolling day across all chats.

    This permission covers a synthetic Fireworks repair only. No builds,
    executable tests, local diagnostics or publication on a background trigger.
    """

    def __init__(self, repairs):
        self.repairs = repairs
        self.root = repairs.service.root
        self.path = self.root / "proposals.json"
        self.lock = self.root / "proposals.lock"

    def _read(self):
        self.repairs.require()
        state = read_json(self.path) if self.path.exists() else {}
        recent = state.get("recent", {})
        if not isinstance(state.get("enabled", False), bool) or not isinstance(
            recent, dict
        ):
            raise ValueError("Invalid proposal settings")
        pending = state.get("pending", list(recent))
        if not isinstance(pending, list):
            raise ValueError("Invalid pending proposals")
        for code in pending:
            Finding.from_code(code)
        now = time.time()
        valid = {}
        for code, when in recent.items():
            Finding.from_code(code)
            if not is_json_integer(when) or when < 0:
                raise ValueError("Invalid proposal budget")
            if now - when < WINDOW:
                valid[code] = when
        return dict(
            enabled=state.get("enabled", False),
            recent=valid,
            pending=sorted(set(pending)),
        )

    def dismiss(self, code: str):
        """Allow a fresh pair of observations without restoring spent daily quota."""
        self.repairs.require()
        with repository_lock(self.lock):
            state = self._read()
            Findings(self.root).dismiss(code)
            if code in state["pending"]:
                state["pending"].remove(code)
                atomic_json(self.path, state)

    def configure(self, enabled: bool):
        self.repairs.require()
        if not isinstance(enabled, bool):
            raise ValueError("Select on or off for automatic repairs")
        if enabled and developer_mode.saved_coder() != developer_mode.CODER_GAIA:
            raise ValueError(
                "Select GAIA as the coder before enabling automatic repairs"
            )
        with repository_lock(self.lock):
            state = self._read()
            state["enabled"] = enabled
            atomic_json(self.path, state)
        return self.status()

    def status(self):
        state = self._read()
        return dict(
            enabled=state["enabled"], remaining=max(0, MAX_DAILY - len(state["recent"]))
        )

    def require(self):
        if (
            not self._read()["enabled"]
            or developer_mode.saved_coder() != developer_mode.CODER_GAIA
        ):
            raise PermissionError("Automatic repairs were disabled")

    def observe(self, events: list[Finding]):
        self.repairs.require()
        findings = Findings(self.root)
        findings.record(events)
        if (
            not events
            or not self._read()["enabled"]
            or developer_mode.saved_coder() != developer_mode.CODER_GAIA
        ):
            return None
        with repository_lock(self.lock):
            state = self._read()
            recent = state["recent"]
            if not state["enabled"] or len(recent) >= MAX_DAILY:
                return None
            counts = {item["code"]: item["count"] for item in findings.list()}
            for finding in events:
                if finding.code == "files/missing":
                    continue
                if (
                    finding.code in recent
                    or finding.code in state["pending"]
                    or counts.get(finding.code, 0) < THRESHOLD
                ):
                    continue
                # Reserve before scheduling. A failed start cannot produce an
                # unbounded retry loop under repeated provider errors.
                recent[finding.code] = int(time.time())
                state["pending"].append(finding.code)
                atomic_json(self.path, state)
                return self.repairs.start(
                    finding,
                    developer_mode.CODER_GAIA,
                    developer_mode.saved_coder_model(),
                    run_tests=False,
                    automatic=True,
                )
        return None
