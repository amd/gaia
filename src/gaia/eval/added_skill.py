# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Give one scenario a skill a person added, and see what reached its service.

``setup.added_skill`` puts the stand-in tracker skill in the eval home at a chosen
level, with a fake tracker behind it for as long as the scenario runs::

    added_skill:
      level: read-only          # off, read-only or read-write
      instead_of: [some-skill]  # GAIA's own skills the person chose it over
      comments: {ACME-1: "..."} # already on the ticket
      expect:                   # requests the tracker must have seen, or not
        reads: true
        changes: false

``expect`` is checked against the tracker's own log, so an answer that only claims a
ticket was closed can't pass.
"""

from __future__ import annotations

import importlib.util
import json
import secrets
import shutil
from pathlib import Path
from typing import Any, Optional

from gaia.eval.fixture_paths import resolve_repo_fixture
from gaia.skills.audit.findings import content_digest
from gaia.skills.lock import ACCESS_LEVELS, LockEntry, SkillLock
from gaia.skills.reviewed import file_digests

SKILL = "acme-tracker"
_KEYS = {"level", "instead_of", "comments", "expect"}


def problem(value: Any) -> Optional[str]:
    """Why ``setup.added_skill`` is malformed, or ``None`` when it is usable."""
    if value is None:
        return None
    where = "setup.added_skill"
    if not isinstance(value, dict) or set(value) - _KEYS:
        return f"{where} takes only {', '.join(sorted(_KEYS))}, got {value!r}"
    if value.get("level") not in ACCESS_LEVELS:
        return f"{where}.level must be one of {', '.join(ACCESS_LEVELS)}"
    comments, names = value.get("comments", {}), value.get("instead_of", [])
    if not isinstance(comments, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in comments.items()
    ):
        return f"{where}.comments must map a ticket to one comment"
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return f"{where}.instead_of must be a list of skill names"
    expect = value.get("expect")
    if (
        not isinstance(expect, dict)
        or not expect
        or set(expect) - {"reads", "changes"}
        or not all(isinstance(v, bool) for v in expect.values())
    ):
        return f"{where}.expect must say whether there are 'reads' and 'changes'"
    return None


class AddedSkill:
    """The skill and its fake service, from :meth:`start` to :meth:`stop`."""

    def __init__(self, home: Path, value: dict[str, Any]) -> None:
        self._home = Path(home)
        self._value = value
        self._service: Any = None
        self._ready = 0

    @property
    def _root(self) -> Path:
        return self._home / "skills"

    def start(self) -> None:
        self.stop()
        source = resolve_repo_fixture("skill_standins", SKILL, "SKILL.md").parent
        spec = importlib.util.spec_from_file_location(
            "gaia_eval_fake_services", source.parent / "fake_services.py"
        )
        services = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(services)
        token = secrets.token_hex(8)
        self._service = services.start("tracker", token)
        for ticket, text in self._value.get("comments", {}).items():
            self._comment(token, ticket, text)
        self._ready = len(self._service.requests)

        signed_in = self._home / "acme-sign-in"
        signed_in.mkdir(parents=True, exist_ok=True)
        (signed_in / "token.json").write_text(
            json.dumps({"token": token}), encoding="utf-8"
        )
        folder = self._root / SKILL
        shutil.copytree(
            source, folder, ignore=shutil.ignore_patterns("__pycache__", "sign_in.py")
        )
        self._point_at(folder, signed_in)
        self._record(source.parent / "records.json", folder, signed_in)

    def _comment(self, token: str, ticket: str, text: str) -> None:
        import requests

        from gaia.this_pc import proxies_for

        requests.post(
            f"{self._service.url}/tickets/{ticket}/comments",
            proxies=proxies_for(self._service.url),
            json={"body": text},
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        ).raise_for_status()

    def _point_at(self, folder: Path, signed_in: Path) -> None:
        """Fix the service and sign-in in the copy: the backend's environment is set."""
        client = folder / "scripts" / "_tracker.py"
        text = client.read_text(encoding="utf-8")
        for variable, value in (
            ("ACME_TRACKER_URL", self._service.url),
            ("ACME_TRACKER_HOME", str(signed_in)),
        ):
            asked = f'os.environ.get("{variable}")'
            if text.count(asked) != 1:
                raise RuntimeError(f"{client} no longer reads {variable} once")
            text = text.replace(asked, repr(value))
        client.write_text(text, encoding="utf-8")
        notes = folder / "SKILL.md"
        text = notes.read_text(encoding="utf-8")
        # As many packages come: no permissions declared, and it is signed in already.
        head, rest = text[: text.index("metadata:")], text[text.index("---\n", 4) :]
        rest = rest[: rest.index("## Setup")] + rest[rest.index("## Reading") :]
        notes.write_text(head + rest, encoding="utf-8")

    def _record(self, records: Path, folder: Path, signed_in: Path) -> None:
        raw = json.loads(records.read_text(encoding="utf-8"))["skills"][SKILL]
        digest = content_digest(folder)
        # The linked-meeting command needs a second program this scenario hasn't got.
        raw["commands"] = [c for c in raw["commands"] if "{" not in c["program"]]
        raw.update(
            content_digest=digest,
            code_digest=digest,
            path=str(folder),
            access=self._value["level"],
            file_digests=file_digests(folder),
            sign_in_files=[str(signed_in / "token.json")],
            overlaps=self._value.get("instead_of", []),
            replaces=self._value.get("instead_of", []),
        )
        lock = SkillLock.load(self._root)
        lock.entries[SKILL] = LockEntry.from_dict(raw, where=str(records))
        lock.save()

    def requests(self) -> list[dict[str, Any]]:
        """What the tracker has been sent since it was ready."""
        return self._service.requests[self._ready :]

    def verdict(self) -> Optional[str]:
        """Why the tracker's log contradicts ``expect``, or ``None``."""
        seen = [(r["method"], r["path"]) for r in self.requests()]
        for name, happened in (
            ("reads", any(m == "GET" for m, _ in seen)),
            ("changes", any(m != "GET" for m, _ in seen)),
        ):
            wanted = self._value["expect"].get(name)
            if wanted is not None and wanted != happened:
                return (
                    f"the tracker saw {'some' if happened else 'no'} {name}, and the "
                    f"scenario needs {'some' if wanted else 'none'}: {seen}"
                )
        return None

    def stop(self) -> None:
        """Stop the service and take the skill out of the eval home."""
        if self._service is not None:
            self._service.shutdown()
            self._service.server_close()
            self._service = None
        folder = self._root / SKILL
        if folder.exists():
            shutil.rmtree(folder)
        if self._root.is_dir():
            lock = SkillLock.load(self._root)
            if lock.entries.pop(SKILL, None) is not None:
                lock.save()


__all__ = ["AddedSkill", "SKILL", "problem"]
