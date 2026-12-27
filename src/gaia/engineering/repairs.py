# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Host-owned repair records shared by the native agent, UI and CLI."""

from __future__ import annotations

import re
import threading
import uuid
from pathlib import Path

from gaia import developer_mode
from gaia.engineering import coder
from gaia.engineering.findings import Finding
from gaia.engineering.service import EngineeringService
from gaia.engineering.store import atomic_json, private_directory, read_json

ID = re.compile("[a-f0-9]{32}")


class Repairs:
    """Only opaque IDs cross chat boundaries. Never persist prompts or model responses."""

    def __init__(self, service: EngineeringService, *, explicit: bool = False):
        self.service = service
        self.explicit = explicit
        self.require()
        self.root = private_directory(service.root / "repairs")

    def require(self):
        developer_mode.require(explicit=self.explicit)

    def path(self, key: str) -> Path:
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise ValueError("Invalid fix ID")
        return self.root / f"{key}.json"

    def get(self, key: str) -> dict:
        self.require()
        path = self.path(key)
        if not path.exists():
            raise ValueError("No such repair")
        record = read_json(path)
        if record.get("fix_id") != key:
            raise ValueError("Invalid repair record")
        return record

    def list(self) -> list[dict]:
        self.require()
        files = sorted(
            self.root.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
        )
        return [self.get(p.stem) for p in files[:25] if ID.fullmatch(p.stem)]

    def create(self, finding: Finding | None, chosen: str) -> dict:
        self.require()
        key = uuid.uuid4().hex
        record = dict(
            fix_id=key,
            status="running",
            coder=developer_mode.check_coder(chosen),
            finding=finding.code if finding else "source",
        )
        atomic_json(self.path(key), record)
        return record

    def save(self, record: dict, **updates) -> dict:
        record.update(updates)
        atomic_json(self.path(record["fix_id"]), record)
        return record

    def edit(
        self,
        record: dict,
        task: str,
        *,
        model=None,
        time_limit_s=coder.DEFAULT_TIME_LIMIT_S,
    ) -> coder.FixResult:
        """Use only a locally constructed task or an explicitly public CLI source brief."""
        self.require()
        result = coder.start_fix(
            task,
            coder=record["coder"],
            model=model,
            fix_id=record["fix_id"],
            service=self.service,
            time_limit_s=time_limit_s,
            explicit=self.explicit,
        )
        self.save(
            record,
            status="edited" if not result.exit_code else "failed",
            base=result.base_commit,
            changed=len(result.changed_files),
            duration_s=result.duration_s,
            steps=result.steps,
            timed_out=result.timed_out,
            committed=result.committed,
        )
        return result

    def start(self, finding: Finding, chosen: str, model: str) -> dict:
        record = self.create(finding, chosen)

        def work():
            try:
                self.edit(record, finding.task(), model=model)
            except Exception:
                # Provider and Git exceptions can contain personal data, e.g. a checkout path.
                self.save(
                    record,
                    status="failed",
                    error="Cannot run the repair. Check Developer prerequisites.",
                )

        threading.Thread(target=work, name="gaia-repair", daemon=True).start()
        return dict(fix_id=record["fix_id"], status="running")
