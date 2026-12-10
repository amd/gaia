# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The folder the agent under test works in: the corpus documents, no answers.

The scenarios and the corpus manifests in a GAIA checkout hold every expected
answer. An agent whose working folder or document roots reach them can read the
answer instead of finding it, so an eval lane runs the Agent UI backend in a
scratch folder outside the checkout that holds a copy of the corpus documents
and nothing else.

The copy keeps the checkout's layout (``<root>/eval/corpus/documents/...``), so
a scenario's ``eval/corpus/...`` path resolves against the backend's working
folder just as it would against the checkout. :data:`CORPUS_ENV` tells the
runner where the copy is, so the driver indexes the documents the agent may
read rather than the checkout's.

    python -m gaia.eval.agent_corpus --root <empty folder>   # prints the corpus dir
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Optional

#: The staged corpus folder, exported to the backend and the runner.
CORPUS_ENV = "GAIA_EVAL_CORPUS_DIR"
#: The corpus folders scenarios index; generator scripts stay behind.
DOCUMENT_DIRS = ("documents", "adversarial", "real_world")
#: File names that carry expected answers wherever they sit in a corpus.
ANSWER_FILES = frozenset({"manifest.json"})

_REPO_ROOT = Path(__file__).resolve().parents[3]


def corpus_dir(root: Path) -> Path:
    """Where :func:`stage` puts the corpus under agent folder *root*."""
    return root / "eval" / "corpus"


def _ignore_answers(_dir, names):
    return [n for n in names if n in ANSWER_FILES]


def stage(root: Path, repo_root: Path = _REPO_ROOT) -> Path:
    """Copy the corpus documents into *root* and return the staged corpus folder.

    *root* must be absent or empty and must lie outside *repo_root*.

    Raises:
        ValueError: *root* is not empty, or would expose the checkout.
        FileNotFoundError: a corpus folder is missing from *repo_root*.
    """
    root = Path(root).resolve()
    repo_root = Path(repo_root).resolve()
    _require_apart(root, repo_root)
    if root.exists() and any(root.iterdir()):
        raise ValueError(
            f"{root} is not empty. The agent's eval folder must hold only the "
            "corpus documents; pass a new folder, or delete this one first."
        )
    dest = corpus_dir(root)
    for name in DOCUMENT_DIRS:
        src = repo_root / "eval" / "corpus" / name
        if not src.is_dir():
            raise FileNotFoundError(
                f"{src} is missing, so the agent's corpus cannot be staged. "
                f"Restore it with `git checkout -- eval/corpus/{name}`."
            )
        shutil.copytree(src, dest / name, ignore=_ignore_answers)
    check(root, repo_root)
    return dest


def check(path: Path, repo_root: Path = _REPO_ROOT) -> None:
    """Raise unless *path* is apart from *repo_root* and holds no answer file.

    Raises:
        ValueError: *path* is inside or above the checkout, or holds a
            manifest or a scenarios folder.
    """
    path = Path(path).resolve()
    repo_root = Path(repo_root).resolve()
    _require_apart(path, repo_root)
    leaks = sorted(
        str(p)
        for p in path.rglob("*")
        if (p.is_file() and p.name in ANSWER_FILES)
        or (p.is_dir() and p.name == "scenarios")
    )
    if leaks:
        raise ValueError(
            f"The agent's eval folder {path} holds expected answers: "
            f"{', '.join(leaks)}. Re-stage it with "
            "`python -m gaia.eval.agent_corpus --root <empty folder>`."
        )


def _require_apart(path: Path, repo_root: Path) -> None:
    if path == repo_root or repo_root in path.parents or path in repo_root.parents:
        raise ValueError(
            f"The agent's eval folder {path} overlaps the GAIA checkout "
            f"{repo_root}, whose eval/scenarios and corpus manifest hold the "
            "expected answers. Stage it outside the checkout, e.g. under the "
            "system temp folder."
        )


def from_env(environ=None, repo_root: Path = _REPO_ROOT) -> Optional[Path]:
    """The staged corpus folder this run was given, checked, or None.

    Raises:
        ValueError: :data:`CORPUS_ENV` names no absolute folder, or one that
            exposes the expected answers.
    """
    environ = os.environ if environ is None else environ
    raw = environ.get(CORPUS_ENV)
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError(
            f"{CORPUS_ENV}={raw} is not an absolute path to a staged corpus. "
            "Stage one with `python -m gaia.eval.agent_corpus --root <empty "
            f"folder>` (util/run_eval_lane.py does), or unset {CORPUS_ENV}."
        )
    check(path, repo_root)
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        required=True,
        help="Absent or empty folder outside the checkout to stage into",
    )
    args = parser.parse_args(argv)
    try:
        print(stage(args.root))
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
