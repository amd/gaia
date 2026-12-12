# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Helpers shared by the two Agent Hub publishers.

hub/components/terminal-hub/publish_to_r2.py and
hub/agents/gaia/python/packaging/publish_to_r2.py are different programs (their
artifact keys, summaries and doc handling differ), but they talk to the same
Worker and the same R2 bucket. The parts that must behave identically in both
live here, so a fix to one lane cannot miss the other.

Both scripts put this directory on ``sys.path`` before importing it.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests
import yaml

PUBLISH_PATH = "/publish"
TOKEN_ENV = "AGENT_HUB_PUBLISH_TOKEN"

# Cloudflare caps a Worker request body by plan -- 100 MB on Free/Pro. Anything
# at or above this goes straight to R2 over the S3 API instead, and is published
# by reference. Deliberately below the real cap so an artifact that grows into
# the limit switches lanes before it starts 413ing mid-release.
DIRECT_UPLOAD_THRESHOLD = 90 * 1024 * 1024


def _sha256_file(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def _read_token() -> str:
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        raise SystemExit(
            f"error: {TOKEN_ENV} is not set. Export the Agent Hub Bearer publish "
            "token in the environment (never pass it on the command line or commit "
            "it). See workers/agent-hub/README.md."
        )
    return token


def _load_manifest(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"error: manifest not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise SystemExit(f"error: {path} is not valid YAML: {e}") from e
    if not isinstance(data, dict) or "id" not in data or "version" not in data:
        raise SystemExit(f"error: {path} must define at least 'id' and 'version'.")
    return data


def _download_published(
    base_url: str, agent_id: str, version: str, filename: str
) -> tuple[str, int]:
    """SHA-256 and byte size of what is ALREADY published under this name."""
    url = f"{base_url.rstrip('/')}/agents/{agent_id}/{version}/{filename}"
    resp = requests.get(
        url, headers={"accept": "application/octet-stream"}, timeout=120
    )
    if resp.status_code != 200:
        raise SystemExit(
            f"error: 409 said '{filename}' exists but GET {url} returned "
            f"HTTP {resp.status_code}. Cannot verify idempotency; failing loudly."
        )
    return hashlib.sha256(resp.content).hexdigest(), len(resp.content)


def _listed_sha256(base_url: str, agent_id: str, version: str, filename: str) -> str:
    """SHA-256 the catalog lists for this filename -- what installs verify against."""
    url = f"{base_url.rstrip('/')}/agents/{agent_id}/manifest.json"
    resp = requests.get(url, headers={"accept": "application/json"}, timeout=60)
    if resp.status_code != 200:
        raise SystemExit(
            f"error: 409 said '{filename}' exists but GET {url} returned "
            f"HTTP {resp.status_code}. Cannot confirm the catalog's checksum; "
            "failing loudly."
        )
    try:
        catalog = resp.json()
    except ValueError as e:
        raise SystemExit(f"error: GET {url} did not return JSON: {e}") from e
    for channel in ("versions", "next_versions"):
        entry = (catalog.get(channel) or {}).get(version) or {}
        for art in entry.get("artifacts") or []:
            if art.get("filename") == filename and art.get("sha256"):
                return str(art["sha256"])
    raise SystemExit(
        f"error: 409 said '{filename}' exists but {url} lists no sha256 for it "
        f"under {version}. Cannot confirm what installs verify against; failing loudly."
    )


def _r2_credentials() -> tuple[str, str, str] | None:
    """R2 S3 credentials, or None when direct upload is not configured.

    Stripped: a trailing newline is easy to store (``gh secret set`` keeps
    whatever it is handed, and the GitHub UI does not show it) and it is signed
    as part of the credential, so SigV4 fails and R2 answers ``Unauthorized`` --
    indistinguishable from a wrong key, and unfixable by re-pasting the value.
    """
    key = (os.environ.get("R2_ACCESS_KEY_ID") or "").strip()
    secret = (os.environ.get("R2_SECRET_ACCESS_KEY") or "").strip()
    account = (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    if key and secret and account:
        return key, secret, account
    return None


def _upload_to_r2(artifact_path: Path, key: str, sha_hex: str) -> None:
    """PUT an artifact straight into the hub bucket, bypassing the Worker.

    Single-part on purpose: R2 records a whole-object SHA-256 only for
    non-multipart uploads, and the Worker refuses to publish an object it cannot
    verify. ``put_object`` is always single-part (``upload_file`` would switch to
    multipart above its threshold and silently strip the checksum).
    """
    try:
        import boto3  # imported lazily: only the direct-upload path needs it
        from botocore.config import Config as BotoConfig
    except ImportError as e:  # pragma: no cover - environment problem, not logic
        raise SystemExit(
            "error: boto3 is required to upload artifacts larger than "
            f"{DIRECT_UPLOAD_THRESHOLD} bytes directly to R2. "
            "Install it (pip install boto3) and re-run."
        ) from e

    creds = _r2_credentials()
    if creds is None:
        raise SystemExit(
            f"error: {artifact_path.name} is too large to publish through the "
            "Worker (Cloudflare caps request bodies at 100 MB on Free/Pro), so it "
            "must go directly to R2 — but R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY "
            "and CLOUDFLARE_ACCOUNT_ID are not all set. Create an R2 API token "
            "(Cloudflare dashboard -> R2 -> Manage API Tokens) with Object "
            "Read & Write on the hub bucket and set all three."
        )
    access_key, secret_key, account_id = creds
    bucket = os.environ.get("R2_BUCKET", "gaia-hub")

    # boto3 >= 1.36 adds a CRC32 checksum to every PutObject by default and
    # sends it as an aws-chunked trailer (Content-Encoding: aws-chunked,
    # x-amz-content-sha256: STREAMING-UNSIGNED-PAYLOAD-TRAILER). R2 does not
    # accept that trailer format and rejects the request outright — as
    # `Unauthorized`, which reads like a credentials problem and is not one.
    # `when_required` suppresses the automatic checksum while still sending the
    # explicit ChecksumSHA256 below as a normal header, which is the whole point:
    # the Worker refuses to publish an object R2 recorded no SHA-256 for.
    client = boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=BotoConfig(
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    print(
        f"[publish] uploading {artifact_path.name} -> r2://{bucket}/{key}", flush=True
    )
    with artifact_path.open("rb") as fh:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=fh,
            ContentType="application/octet-stream",
            # Base64, not hex — and this is what makes the object verifiable.
            ChecksumSHA256=base64.b64encode(bytes.fromhex(sha_hex)).decode("ascii"),
        )


@dataclass(frozen=True)
class Artifact:
    """One local artifact bound for ``agents/<agent_id>/<version>/<filename>``."""

    base_url: str
    agent_id: str
    version: str
    path: Path
    sha256: str
    size: int

    @property
    def filename(self) -> str:
        return self.path.name


def send_publish(
    art: Artifact,
    manifest_path: Path,
    token: str,
    doc_parts: dict[str, tuple[str, bytes, str]],
) -> requests.Response:
    """Ship ``art`` to the Worker and return the ``POST /publish`` response.

    ``doc_parts`` maps a multipart field to ``(upload filename, bytes, content
    type)``; the docs ride on every POST so the catalog index always reflects
    the latest published copy, and Workers predating a field ignore it.
    """
    # Oversized artifacts cannot travel through the Worker at all (Cloudflare
    # caps the request body at 100 MB on Free/Pro), so they go straight to R2 and
    # the POST below only carries their coordinates. The Worker verifies the
    # stored object's size and SHA-256 before recording it, so this is a
    # different transport, not a weaker guarantee.
    by_reference = art.size >= DIRECT_UPLOAD_THRESHOLD
    if by_reference:
        # Check BEFORE uploading. The Worker's by-reference immutability guard
        # keys on the agent manifest and therefore fires only AFTER this PUT
        # would already have replaced the published bytes — leaving the catalog
        # describing the old artifact while R2 serves the new one, and the 409
        # handler re-downloading the bytes it just overwrote and happily
        # agreeing with itself. Skipping the upload keeps that 409 meaningful.
        key = f"agents/{art.agent_id}/{art.version}/{art.filename}"
        download_url = f"{art.base_url.rstrip('/')}/{key}"
        head = requests.head(download_url, timeout=60, allow_redirects=True)
        if head.status_code == 200:
            print(
                f"[publish] {art.filename} is already in R2 — not overwriting it; "
                "the POST below verifies the stored bytes against this build.",
                flush=True,
            )
        else:
            _upload_to_r2(art.path, key, art.sha256)

    with contextlib.ExitStack() as stack:
        files = {
            "manifest": (
                "gaia-agent.yaml",
                manifest_path.read_bytes(),
                "application/x-yaml",
            ),
        }
        if by_reference:
            files["artifact_ref_filename"] = (None, art.filename)
            files["artifact_ref_sha256"] = (None, art.sha256)
            files["artifact_ref_size"] = (None, str(art.size))
            files["artifact_ref_content_type"] = (None, "application/octet-stream")
        else:
            fh = stack.enter_context(art.path.open("rb"))
            files["artifact"] = (art.filename, fh, "application/octet-stream")
        files.update(doc_parts)
        return requests.post(
            f"{art.base_url.rstrip('/')}{PUBLISH_PATH}",
            headers={"authorization": f"Bearer {token}"},
            files=files,
            timeout=300,
        )


def read_publish_response(
    resp: requests.Response,
    art: Artifact,
    strict_immutable: bool,
    *,
    download_published: Callable[[str, str, str, str], tuple[str, int]],
    listed_sha256: Callable[[str, str, str, str], str],
) -> tuple[str, int, bool]:
    """Turn the Worker's answer into ``(sha256, size, stored_now)``.

    * 201: stored. The Worker's sha256 must equal ours.
    * 409 ``version_exists``: already published. The stored bytes must match
      the sha256 the catalog lists, and differing bytes are a no-op that
      reports the PUBLISHED sha256/size, unless ``strict_immutable``.
    * Any other status or 409 code fails loudly.

    The two lookups are passed in so each script's own module-level names
    (which its tests patch) are the ones called.
    """
    filename, agent_id, version = art.filename, art.agent_id, art.version
    if resp.status_code == 201:
        body = resp.json()
        server_sha = body.get("published", {}).get("artifact", {}).get("sha256")
        if server_sha != art.sha256:
            raise SystemExit(
                f"error: integrity check FAILED for {filename}: Worker stored "
                f"sha256={server_sha} but local sha256={art.sha256}. The upload was "
                "corrupted in transit; failing loudly."
            )
        n = body.get("published", {}).get("version_artifacts", "?")
        print(
            f"[publish] OK 201 — stored, server sha256 verified. "
            f"{agent_id}@{version} now has {n} artifact(s).",
            flush=True,
        )
        return art.sha256, art.size, True

    if resp.status_code != 409:
        raise SystemExit(
            f"error: publish of {filename} failed: HTTP {resp.status_code} "
            f"{resp.text[:500]}"
        )

    # Only version_exists means "already published". artifact_mismatch /
    # artifact_unverifiable / id_conflict / manifest_mismatch say the catalog
    # was NOT modified, and concurrent_publish_conflict says a racing publish
    # left the stored file disagreeing with the catalog -- reconciling any of
    # those would report success for a release installs cannot use.
    error_code = ""
    try:
        error_code = str(resp.json().get("error", {}).get("code", ""))
    except ValueError:
        pass  # a non-JSON 409 body falls through to the rejection below
    if error_code != "version_exists":
        raise SystemExit(
            f"error: publish of {filename} was rejected with HTTP 409 "
            f"{error_code or '(no error code)'} -- this is NOT 'already "
            f"published' and the Worker did not record it in the catalog. "
            f"{resp.text[:500]}"
        )
    # Already published. A racing publish can still have overwritten the
    # stored bytes, so check them against the checksum installs verify.
    remote_sha, remote_size = download_published(
        art.base_url, agent_id, version, filename
    )
    listed_sha = listed_sha256(art.base_url, agent_id, version, filename)
    if remote_sha != listed_sha:
        raise SystemExit(
            f"error: concurrent_publish_conflict: {filename} at "
            f"{agent_id}@{version} serves sha256={remote_sha} but the catalog "
            f"lists {listed_sha}, so installs fail their checksum check. A "
            "racing publish overwrote the committed file. Release a new "
            "version to replace this one."
        )
    if remote_sha == art.sha256:
        print(
            "[publish] OK 409 — already published with identical bytes "
            "(idempotent no-op).",
            flush=True,
        )
        return art.sha256, art.size, False
    if strict_immutable:
        raise SystemExit(
            f"error: {filename} is already published at {agent_id}@{version} "
            f"with a DIFFERENT sha256 (remote={remote_sha}, local={art.sha256}). "
            "Published artifacts are immutable — bump the version to change it."
        )
    # A rebuild of an already-released version. Neither Go nor PyInstaller is
    # byte-reproducible, so re-running any published version lands here every
    # time -- a no-op to skip, not a failure. The PUBLISHED bytes are
    # authoritative: report their hash and size so the lock describes what the
    # hub actually serves, never this run's throwaway rebuild.
    print(
        f"::warning::{filename} is already published at "
        f"{agent_id}@{version} and this rebuild differs "
        f"(remote={remote_sha[:12]}…, local={art.sha256[:12]}…). Keeping "
        f"the published bytes. If you meant to ship a CHANGE, bump the "
        f"version — a published version can never be replaced.",
        flush=True,
    )
    return remote_sha, remote_size, False
