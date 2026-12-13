# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The publish path both Agent Hub publishers share (``util/hub_r2_publish.py``).

Two things decide whether a release really shipped:

* **Which lane an artifact takes.** Cloudflare caps a Worker request body at
  100 MB on Free/Pro, so a larger artifact is PUT straight into R2 and the POST
  carries only its coordinates. These tests assert the *shape* of both calls: a
  mock that only records "put_object was invoked" would still pass if the upload
  went multipart, omitted the checksum, or sent hex where base64 belongs, and
  each of those makes the Worker refuse the publish mid-release.
* **How the Worker's answer is read.** Only a 409 ``version_exists`` means
  "already published"; every other 409 says the Worker did NOT record the
  release, so treating it as success ships a green release the hub never saw.

Each script's own tests cover only what differs between them (doc fields,
summary records, pre-flight, ordering).
"""

from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path

import pytest
import requests

UTIL_DIR = Path(__file__).resolve().parents[2] / "util"
if str(UTIL_DIR) not in sys.path:
    sys.path.insert(0, str(UTIL_DIR))

import hub_r2_publish as hrp  # noqa: E402  (path set above)

R2_ENV = ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "CLOUDFLARE_ACCOUNT_ID")
SMALL_BYTES = b"x" * 1024
SMALL_SHA = hashlib.sha256(SMALL_BYTES).hexdigest()


def _artifact(tmp_path: Path, size: int, name: str = "gaia-agent-linux-x64") -> Path:
    p = tmp_path / name
    p.write_bytes(b"x" * size)
    return p


def _art(path: Path) -> hrp.Artifact:
    data = path.read_bytes()
    return hrp.Artifact(
        base_url="https://hub.example",
        agent_id="demo",
        version="1.2.3",
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )


# --- send_publish: the lane and the wire shape --------------------------------


@pytest.fixture
def manifest(tmp_path: Path) -> Path:
    p = tmp_path / "gaia-agent.yaml"
    p.write_text("id: demo\nversion: 1.2.3\n", encoding="utf-8")
    return p


@pytest.fixture
def r2_env(monkeypatch):
    for name in R2_ENV:
        monkeypatch.setenv(name, "acct" if name.endswith("ACCOUNT_ID") else "v")


@pytest.fixture
def captured(monkeypatch):
    """Capture the outgoing POST and any R2 upload, without performing either."""
    seen: dict = {
        "post": None,
        "put": None,
        "head": None,
        "client_kwargs": None,
        "already_published": False,
    }

    def fake_post(url, headers=None, files=None, timeout=None):
        # requests encodes each value as (filename, body[, content_type]); read
        # the file handle now, before the caller's context manager closes it.
        flat = {}
        for k, v in (files or {}).items():
            body = v[1]
            flat[k] = body.read() if hasattr(body, "read") else body
        seen["post"] = {"url": url, "headers": headers, "files": flat, "raw": files}
        return "resp"

    class _S3:
        def put_object(self, **kw):
            seen["put"] = kw

    def fake_client(*a, **kw):
        seen["client_kwargs"] = kw
        return _S3()

    def fake_head(url, timeout=None, allow_redirects=None):
        seen["head"] = url
        return type(
            "H", (), {"status_code": seen["already_published"] and 200 or 404}
        )()

    monkeypatch.setattr(requests, "head", fake_head)
    monkeypatch.setattr(requests, "post", fake_post)

    # Stub boto3 AND botocore.config: neither is installed in the unit env, and
    # the client is constructed with a botocore Config object whose settings are
    # the thing under test.
    class _Config:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    monkeypatch.setitem(
        sys.modules, "boto3", type("m", (), {"client": staticmethod(fake_client)})
    )
    monkeypatch.setitem(sys.modules, "botocore", type("m", (), {}))
    monkeypatch.setitem(
        sys.modules, "botocore.config", type("m", (), {"Config": _Config})
    )
    return seen


def _send(manifest: Path, artifact: Path, doc_parts=None):
    return hrp.send_publish(_art(artifact), manifest, "tok", doc_parts or {})


def test_a_small_artifact_rides_inline(manifest, tmp_path, captured, r2_env):
    assert _send(manifest, _artifact(tmp_path, 1024)) == "resp"

    assert captured["put"] is None, "a small artifact must not touch the S3 API"
    assert captured["head"] is None
    post = captured["post"]
    assert post["url"] == "https://hub.example/publish"
    assert post["headers"] == {"authorization": "Bearer tok"}
    assert post["files"]["artifact"] == SMALL_BYTES
    assert not any(k.startswith("artifact_ref_") for k in post["files"])


def test_doc_parts_ride_after_the_manifest_and_artifact(
    manifest, tmp_path, captured, r2_env
):
    _send(
        manifest,
        _artifact(tmp_path, 1024),
        {"readme": ("README.md", b"# hi", "text/markdown")},
    )

    raw = captured["post"]["raw"]
    assert list(raw) == ["manifest", "artifact", "readme"]
    assert raw["readme"] == ("README.md", b"# hi", "text/markdown")
    assert raw["manifest"][0] == "gaia-agent.yaml"


def test_an_oversized_artifact_goes_to_r2_and_is_published_by_reference(
    manifest, tmp_path, captured, r2_env
):
    size = hrp.DIRECT_UPLOAD_THRESHOLD + 1
    art = _artifact(tmp_path, size)
    sha = hashlib.sha256(art.read_bytes()).hexdigest()

    _send(manifest, art)

    put = captured["put"]
    assert put is not None, "an oversized artifact must be uploaded to R2"
    assert put["Key"] == f"agents/demo/1.2.3/{art.name}"
    # Base64 of the raw digest. Sending hex here is accepted by boto3 and then
    # rejected by R2, which is a failure that only shows up mid-release.
    assert put["ChecksumSHA256"] == base64.b64encode(bytes.fromhex(sha)).decode()

    files = captured["post"]["files"]
    assert "artifact" not in files, "the bytes must not also travel through the Worker"
    assert files["artifact_ref_filename"] == art.name
    assert files["artifact_ref_sha256"] == sha
    assert files["artifact_ref_size"] == str(size)


def test_put_object_is_used_so_the_upload_stays_single_part(
    manifest, tmp_path, captured, r2_env
):
    """R2 records a whole-object SHA-256 only for single-part uploads.

    `upload_file`/`upload_fileobj` switch to multipart above their threshold and
    the checksum is lost, after which the Worker refuses the publish as
    unverifiable. Pinning the call keeps that from regressing quietly.
    """
    _send(manifest, _artifact(tmp_path, hrp.DIRECT_UPLOAD_THRESHOLD + 1))

    assert set(captured["put"]) >= {"Bucket", "Key", "Body", "ChecksumSHA256"}


@pytest.mark.parametrize("missing", R2_ENV)
def test_missing_r2_credentials_fail_loudly(
    manifest, tmp_path, captured, monkeypatch, r2_env, missing
):
    """Never fall back to the Worker — that path 413s and wastes a release."""
    monkeypatch.delenv(missing, raising=False)

    with pytest.raises(SystemExit) as e:
        _send(manifest, _artifact(tmp_path, hrp.DIRECT_UPLOAD_THRESHOLD + 1))

    msg = str(e.value)
    assert "R2_ACCESS_KEY_ID" in msg and "100 MB" in msg
    assert (
        captured["post"] is None
    ), "nothing may be published when the upload cannot run"


def test_the_threshold_sits_below_cloudflares_real_cap():
    """Switch lanes before the cap, not at it, so growth never 413s a release."""
    assert hrp.DIRECT_UPLOAD_THRESHOLD < 100 * 1024 * 1024


def test_an_already_published_object_is_never_overwritten(
    manifest, tmp_path, captured, r2_env
):
    """The failure this guards is silent, which is what makes it dangerous.

    The Worker's by-reference immutability check keys on the agent manifest, so
    it fires only after the PUT. Upload first and a re-publish with different
    bytes replaces the stored artifact, the catalog keeps the OLD hash, and the
    409 handler then re-downloads the bytes it just wrote — agreeing with itself
    and exiting green while install-time verification is broken for everyone.
    """
    captured["already_published"] = True

    art = _artifact(tmp_path, hrp.DIRECT_UPLOAD_THRESHOLD + 1)
    _send(manifest, art)

    assert captured["head"] == f"https://hub.example/agents/demo/1.2.3/{art.name}"
    assert captured["put"] is None, "published bytes must never be overwritten"
    assert captured["post"]["files"]["artifact_ref_filename"] == art.name


def test_the_check_runs_before_the_upload_not_after(
    manifest, tmp_path, captured, r2_env
):
    """A first publish still uploads — the guard must not block the normal path."""
    captured["already_published"] = False

    _send(manifest, _artifact(tmp_path, hrp.DIRECT_UPLOAD_THRESHOLD + 1))

    assert captured["head"] is not None
    assert captured["put"] is not None


def test_r2_client_disables_boto3_automatic_checksums(
    manifest, tmp_path, captured, r2_env
):
    """boto3 >= 1.36 breaks R2 uploads unless the new defaults are turned off.

    It adds a CRC32 checksum to every PutObject and sends it as an aws-chunked
    trailer, which R2 rejects — reported as `Unauthorized`, which reads like a
    credentials problem and sends you looking in the wrong place entirely. This
    cost one real release, so pin the config rather than the symptom.
    """
    _send(manifest, _artifact(tmp_path, hrp.DIRECT_UPLOAD_THRESHOLD + 1))

    cfg = captured["client_kwargs"]["config"]
    assert cfg.request_checksum_calculation == "when_required"
    assert cfg.response_checksum_validation == "when_required"
    # The explicit digest must survive — the Worker refuses an object R2 has no
    # SHA-256 for, so suppressing checksums entirely would break verification.
    assert "ChecksumSHA256" in captured["put"]


def test_the_r2_endpoint_is_account_scoped(manifest, tmp_path, captured, monkeypatch):
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "s")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct123")

    _send(manifest, _artifact(tmp_path, hrp.DIRECT_UPLOAD_THRESHOLD + 1))

    assert (
        captured["client_kwargs"]["endpoint_url"]
        == "https://acct123.r2.cloudflarestorage.com"
    )


# --- read_publish_response: what the Worker's answer means --------------------


class _Resp:
    def __init__(self, status: int, body: dict | None, text: str = "") -> None:
        self.status_code = status
        self._body = body
        self.text = text

    def json(self) -> dict:
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


@pytest.fixture
def hub(tmp_path):
    """Serve `remote` as the published bytes and `listed` as the catalog sha."""
    # `listed` None means the catalog lists whatever is stored.
    state = {"remote": (SMALL_SHA, 1024), "listed": None, "downloads": 0}

    def fake_download(*a):
        state["downloads"] += 1
        return state["remote"]

    def fake_listed(*a):
        return state["listed"] or state["remote"][0]

    art = _art(_artifact(tmp_path, 1024))
    state["read"] = lambda resp, strict=False: hrp.read_publish_response(
        resp,
        art,
        strict,
        download_published=fake_download,
        listed_sha256=fake_listed,
    )
    return state


def _r409(code: str | None) -> _Resp:
    if code is None:
        return _Resp(409, None, "conflict")
    return _Resp(409, {"error": {"code": code}}, f'{{"error": {{"code": "{code}"}}}}')


def test_a_201_with_the_matching_sha_is_stored(hub):
    resp = _Resp(201, {"published": {"artifact": {"sha256": SMALL_SHA}}})
    assert hub["read"](resp) == (SMALL_SHA, 1024, True)


def test_a_201_with_a_different_sha_fails_the_integrity_check(hub):
    resp = _Resp(201, {"published": {"artifact": {"sha256": "0" * 64}}})
    with pytest.raises(SystemExit, match="integrity check FAILED"):
        hub["read"](resp)


@pytest.mark.parametrize("status", [400, 401, 413, 500])
def test_any_other_status_fails(hub, status):
    with pytest.raises(SystemExit, match=f"HTTP {status}"):
        hub["read"](_Resp(status, {}, "nope"))


@pytest.mark.parametrize("strict", [False, True])
def test_version_exists_with_identical_bytes_is_a_no_op(hub, strict):
    assert hub["read"](_r409("version_exists"), strict) == (SMALL_SHA, 1024, False)


def test_version_exists_with_different_bytes_reports_the_published_ones(hub):
    hub["remote"] = ("f" * 64, 2048)
    assert hub["read"](_r409("version_exists")) == ("f" * 64, 2048, False)


def test_strict_immutable_refuses_different_published_bytes(hub):
    hub["remote"] = ("f" * 64, 2048)
    with pytest.raises(SystemExit, match="DIFFERENT sha256"):
        hub["read"](_r409("version_exists"), strict=True)


@pytest.mark.parametrize("strict", [False, True])
def test_stored_bytes_that_differ_from_the_catalog_fail(hub, strict):
    # A re-run of a racing publish's loser: R2 holds its own bytes, but the
    # catalog lists the winner's sha256, so installs fail their checksum check.
    hub["listed"] = "e" * 64
    with pytest.raises(SystemExit, match="concurrent_publish_conflict"):
        hub["read"](_r409("version_exists"), strict)


@pytest.mark.parametrize(
    "code",
    [
        "manifest_mismatch",
        "artifact_mismatch",
        "artifact_unverifiable",
        "id_conflict",
        "concurrent_publish_conflict",
        "",
        None,  # body is not JSON
    ],
)
def test_any_other_409_fails_without_reconciling(hub, code):
    with pytest.raises(SystemExit, match="NOT 'already published'"):
        hub["read"](_r409(code))
    assert hub["downloads"] == 0, "a rejected release must not be reconciled"


# --- _listed_sha256: the checksum installs verify against ---------------------


def test_listed_sha256_reads_either_channel(monkeypatch):
    art = {"filename": "f.exe", "sha256": "a" * 64}
    catalog = {"versions": {}, "next_versions": {"1.2.3-rc1": {"artifacts": [art]}}}
    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append(url)
        return _Resp(200, catalog)

    monkeypatch.setattr(requests, "get", fake_get)
    assert hrp._listed_sha256("https://hub.example/", "demo", "1.2.3-rc1", "f.exe") == (
        "a" * 64
    )
    assert calls == ["https://hub.example/agents/demo/manifest.json"]


@pytest.mark.parametrize(
    "resp",
    [
        _Resp(404, {}),
        _Resp(200, {"versions": {"1.2.3": {"artifacts": []}}}),
    ],
)
def test_listed_sha256_fails_when_the_catalog_cannot_confirm(monkeypatch, resp):
    monkeypatch.setattr(requests, "get", lambda *a, **k: resp)
    with pytest.raises(SystemExit):
        hrp._listed_sha256("https://hub.example", "demo", "1.2.3", "f.exe")
