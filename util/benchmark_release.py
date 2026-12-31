#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What the release benchmarks need from GitHub releases.

- ``resolve``: what to measure, and whether to. Publish Release starts the
  benchmarks when it finishes; a person can name any release or commit on main.
- ``download``: its gaiacpp, from the release (checksum checked) or from CI's
  build of that commit.
- ``change``: add what moved since the last comparable release to a results file.
- ``attach``: put a results file on its release.

The benchmarks report and never gate, so nothing here can hold up a release.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import benchmark_results as results  # noqa: E402
import eval_tag_gate  # noqa: E402
from release_tag import parse_tag  # noqa: E402

SUMS = "gaiacpp-SHA256SUMS.txt"
BUILD_WORKFLOW = "build_agents.yml"
MAX_LOOKBACK = 30


class ReleaseError(RuntimeError):
    """A step cannot go on; the message says what to do."""


def gh(*args: str) -> str:
    try:
        done = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=600,
        )
    except subprocess.TimeoutExpired as e:
        raise ReleaseError(
            f"`gh {' '.join(args[:3])}` did not finish within 600 s. Re-run the job."
        ) from e
    if done.returncode != 0:
        raise ReleaseError(
            f"`gh {' '.join(args[:3])}` failed (exit {done.returncode}): {done.stderr.strip()}"
        )
    return done.stdout


def version_key(tag: str) -> tuple[Any, ...]:
    """Release order: 1.2.0-rc1 < 1.2.0-rc2 < 1.2.0 < 1.2.1-rc1."""
    t = parse_tag(tag)
    base = tuple(int(n) for n in t.base_version.split("."))
    return (base, 0 if t.is_rc else 1, t.rc_number or 0)


def releases(repo: str, run: Callable[..., str] = gh) -> list[dict[str, Any]]:
    """Published version releases, newest version first, with their asset names."""
    out, listed = [], []
    for page in range(1, 11):
        path = f"repos/{repo}/releases?per_page=100&page={page}"
        found = json.loads(run("api", path))
        listed += found
        if len(found) < 100:
            break
    for r in listed:
        try:
            key = version_key(r["tag_name"])
        except ValueError:
            continue
        if not r["draft"]:
            names = {a["name"] for a in r["assets"]}
            out.append({"tag": r["tag_name"], "key": key, "assets": names})
    return sorted(out, key=lambda r: r["key"], reverse=True)


def tag_object(
    repo: str, tag: str, run: Callable[..., str] = gh
) -> tuple[str, str, str]:
    """(commit, tag object type, annotation) of *tag*."""
    ref = json.loads(run("api", f"repos/{repo}/git/ref/tags/{tag}"))["object"]
    if ref["type"] != "tag":
        return ref["sha"], ref["type"], ""
    note = json.loads(run("api", f"repos/{repo}/git/tags/{ref['sha']}"))
    return note["object"]["sha"], "tag", note["message"]


def ci_build(repo: str, ref: str, run: Callable[..., str] = gh) -> tuple[str, str]:
    """(the commit *ref* names, the commit CI built its gaiacpp from).

    build_agents.yml runs only when gaiacpp's inputs change, so the last commit
    that started a build is the one whose gaiacpp *ref* has.
    """
    named = json.loads(run("api", f"repos/{repo}/commits/{ref}"))
    sha = named["sha"]
    # Runs are listed newest first, so start at this commit and not at today.
    when = dt.datetime.fromisoformat(
        named["commit"]["committer"]["date"].replace("Z", "+00:00")
    ) + dt.timedelta(days=1)
    where = json.loads(run("api", f"repos/{repo}/compare/main...{sha}?per_page=1"))
    if where["status"] not in ("identical", "behind"):
        raise ReleaseError(
            f"{ref} is not on main. Pass a release tag or a commit on main."
        )
    ended: dict[str, set[str | None]] = {}
    for page in (1, 2, 3):
        query = f"branch=main&event=push&created=<={when:%Y-%m-%d}"
        query = query.replace("<", "%3C") + f"&per_page=100&page={page}"
        path = f"repos/{repo}/actions/workflows/{BUILD_WORKFLOW}/runs?{query}"
        for r in json.loads(run("api", path))["workflow_runs"]:
            ended.setdefault(r["head_sha"], set()).add(r["conclusion"])
    log = json.loads(run("api", f"repos/{repo}/commits?sha={sha}&per_page=100"))
    built = [c["sha"] for c in log if c["sha"] in ended]
    if built and "success" in ended[built[0]]:
        return sha, built[0]
    good = next((c for c in built if "success" in ended[c]), None)
    raise ReleaseError(
        f"CI has no finished gaiacpp build for {sha[:12]}. "
        + (f"The newest earlier commit that has one is {good}." if good else "")
        + f" A build that is still running can be used once it ends ({BUILD_WORKFLOW})."
    )


def resolve(
    *,
    repo: str,
    benchmark: str,
    binary: str,
    automatic: bool,
    version: str,
    run: Callable[..., str] = gh,
) -> dict[str, str]:
    """What to measure, or ``run=false`` with the reason.

    *version* is a release tag, a commit on main, or blank for the newest
    release. *automatic* is a run Publish Release started: it skips what cannot
    or need not be measured. A person who starts a run gets an error instead.
    """

    def skip(reason: str) -> dict[str, str]:
        if not automatic:
            raise ReleaseError(reason)
        return {"run": "false", "reason": reason}

    known = releases(repo, run)
    if not version and not automatic:
        usable = [r for r in known if binary in r["assets"]]
        if not usable:
            raise ReleaseError(f"No release of {repo} carries {binary}.")
        version = usable[0]["tag"]
    try:
        parsed = parse_tag(version)
    except ValueError:
        if automatic:
            return skip(f"{version or 'A branch'} is not a release tag.")
        if not re.fullmatch(r"main|[0-9a-f]{7,40}", version):
            raise ReleaseError(
                f"version: {version!r} is not a release tag (v0.28.3), a commit id or main."
            ) from None
        sha, built = ci_build(repo, version, run)
        name = f"main-{sha[:12]}"
        return {
            "run": "true",
            "reason": "",
            "tag": name,
            "version": name,
            "kind": "commit",
            "commit": sha,
            "build": built,
            "set": "small",
        }
    found = next((r for r in known if r["tag"] == version), None)
    if found is None or binary not in found["assets"]:
        return skip(f"{version} has no published release carrying {binary}.")
    done = [a for a in found["assets"] if a.startswith(results.BENCHMARKS[benchmark][1])]
    if automatic and done:
        return skip(f"{version} already has {done[0]}.")
    commit, kind, message = tag_object(repo, version, run)
    if automatic:
        decision = eval_tag_gate.decide("push", "tag", version, kind, message)
        if not decision.run:
            return skip(decision.notice)
        # It costs money per run, and there can be several candidates a day.
        if benchmark == "terminal-bench" and parsed.is_rc:
            return skip(
                f"{version} is a release candidate. Start the workflow by hand to measure it."
            )
    minor = not parsed.is_rc and version.endswith(".0")
    return {
        "run": "true",
        "reason": "",
        "tag": version,
        "version": parsed.base_version
        + (f"-rc.{parsed.rc_number}" if parsed.is_rc else ""),
        "kind": "rc" if parsed.is_rc else "final",
        "commit": commit,
        "build": "",
        # Terminal-Bench measures everything on a minor release, 12 tasks on a patch.
        "set": "full" if minor and benchmark == "terminal-bench" else "small",
    }


def download(
    repo: str,
    tag: str,
    binary: str,
    dest: Path,
    build: str = "",
    run: Callable[..., str] = gh,
) -> Path:
    """The release's own *binary*, refused unless its checksum matches.

    With *build*, the one CI built from that commit instead.
    """
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / binary
    if build:
        import fetch_ci_gaiacpp as ci  # pylint: disable=import-outside-toplevel

        platform = "win-x64" if "windows" in binary else "linux-x64"
        try:
            ci.fetch(dest, platform, repo, sha=build).replace(path)
        except ci.FetchError as e:
            raise ReleaseError(str(e)) from e
        return path
    run(
        *("release", "download", tag, "-R", repo, "-D", str(dest), "--clobber"),
        *("-p", binary, "-p", SUMS),
    )
    want = ""
    for line in (dest / SUMS).read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition(" ")
        if name.strip().lstrip("*") == binary:
            want = digest.lower()
    got = hashlib.sha256(path.read_bytes()).hexdigest()
    if got != want:
        raise ReleaseError(
            f"{binary} from {tag} fails its checksum (got {got}, {SUMS} says {want or 'nothing'})."
        )
    path.chmod(0o755)
    return path


def add_change(
    data: dict[str, Any], repo: str, run: Callable[..., str] = gh
) -> dict[str, Any]:
    """*data* compared with the last release that measured the same thing.

    A final compares with the last final, a candidate with whatever came before
    it, and a commit with the newest release.
    """
    if data["status"] != "complete":
        return data
    asset = results.asset(data["benchmark"]["id"], data["model"]["id"])
    now = data["release"]
    here = version_key(now["tag"]) if now["kind"] != "commit" else None
    looked = 0
    for r in releases(repo, run):
        if asset not in r["assets"] or (here and r["key"] >= here):
            continue
        if now["kind"] == "final" and parse_tag(r["tag"]).is_rc:
            continue
        looked += 1
        if looked > MAX_LOOKBACK:
            break
        with tempfile.TemporaryDirectory() as tmp:
            run("release", "download", r["tag"], "-R", repo, "-p", asset, "-D", tmp)
            before = results.load(Path(tmp) / asset)
        if results.comparable(data, before):
            return results.with_change(data, before)
    return data


def attach(path: Path, repo: str, run: Callable[..., str] = gh) -> str:
    """Upload a results file to the release it names."""
    data = results.load(path)
    asset = results.asset(data["benchmark"]["id"], data["model"]["id"])
    if path.name != asset:
        raise ReleaseError(f"{path.name} must be named {asset}.")
    if "same-user-isolation" in data["caveats"]:
        raise ReleaseError(
            "This run did not keep the agent under its own user, which ai-pc-evals requires for "
            "published numbers (docs/ISOLATION.md there). It stays an artifact."
        )
    if data["release"]["kind"] == "commit":
        raise ReleaseError("A commit has no release to attach to. It stays an artifact.")
    if (
        data["benchmark"]["id"] == "terminal-bench"
        and data["model"]["runs_on"] == "local"
    ):
        raise ReleaseError(
            "A release carries one Terminal-Bench result, the cloud model's. A local "
            "model's stays an artifact."
        )
    if data["run"]["set"] == "custom":
        raise ReleaseError("A run of hand-picked tasks is not a release result.")
    tag = data["release"]["tag"]
    there = next((r["assets"] for r in releases(repo, run) if r["tag"] == tag), set())
    if asset in there:
        with tempfile.TemporaryDirectory() as tmp:
            run("release", "download", tag, "-R", repo, "-p", asset, "-D", tmp)
            before = results.load(Path(tmp) / asset)
        if before["status"] == "complete" and (
            data["status"] == "partial"
            or data["totals"]["attempts"] < before["totals"]["attempts"]
        ):
            raise ReleaseError(
                f"{tag} already carries a fuller result. This one stays an artifact."
            )
    run("release", "upload", tag, str(path), "-R", repo, "--clobber")
    return tag


def _output(values: dict[str, str]) -> None:
    lines = "".join(f"{k}={v}\n" for k, v in values.items())
    print(lines, end="")
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(lines)


def _summary(text: str) -> None:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repo", default=os.environ.get("RELEASE_REPO", "amd/gaia"))
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("resolve")
    p.add_argument("--benchmark", choices=sorted(results.BENCHMARKS), required=True)
    p.add_argument("--binary", required=True)
    p.add_argument("--version", default="")
    p.add_argument("--automatic", action="store_true")
    p = sub.add_parser("download")
    p.add_argument("--tag", required=True)
    p.add_argument("--binary", required=True)
    p.add_argument("--build", default="")
    p.add_argument("--dest", type=Path, required=True)
    for name in ("change", "attach"):
        sub.add_parser(name).add_argument("files", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "resolve":
            out = resolve(
                repo=args.repo,
                benchmark=args.benchmark,
                binary=args.binary,
                automatic=args.automatic,
                version=args.version.strip(),
            )
            _output(out)
            if out["run"] == "false":
                print(f"::notice title=Benchmark not run::{out['reason']}")
                _summary(f"Not run: {out['reason']}")
        elif args.command == "download":
            print(download(args.repo, args.tag, args.binary, args.dest, args.build))
        elif args.command == "change":
            for file in args.files:
                data = add_change(results.load(file), args.repo)
                results.save(data, file)
                _summary(results.markdown(data))
        else:
            for file in args.files:
                print(f"Attached {file.name} to {attach(file, args.repo)}.")
    except (ReleaseError, results.ResultsError) as e:
        print(f"::error title=Benchmark {args.command}::{e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
