# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""scripts/testing/upload-evidence.sh, run against a stub rclone that records calls."""

import base64
import gzip
import importlib.util
import io
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path
from urllib.parse import quote

import pytest
from PIL import Image

SCRIPT = (
    Path(__file__).resolve().parents[2] / "scripts" / "testing" / "upload-evidence.sh"
)
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

# Assembled at runtime so no token-shaped literal sits in the repo.
FAKE_SECRETS = {
    "github": "ghp_" + "NOTAREALTOKEN" + "0" * 8,
    "openai": "sk-" + "FAKE" * 6,
    "assignment": "ANTHROPIC_API_KEY=" + "not-a-real-key",
    "pem": "-----BEGIN "
    + "PRIVATE KEY-----\n"
    + "NOTAREALKEY" * 3
    + "\n-----END PRIVATE KEY-----",
}
URL_RE = re.compile(
    r"^https://assets\.amd-gaia\.ai/testing/pr-1/\d{8}T\d{6}Z-[0-9a-f]{4}/(\S+)$"
)


@pytest.fixture
def run(tmp_path):
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    log = tmp_path / "rclone.log"
    stub = stub_dir / "rclone"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$*" >> "$RCLONE_LOG"\n'
        'if [ "$1" = listremotes ] && [ -n "$STUB_REMOTES" ]; then '
        'echo "$STUB_REMOTES"; fi\n'
        'if [ -n "$STUB_FAIL" ]; then '
        'case "$*" in *"$STUB_FAIL"*) exit 1 ;; esac; fi\n',
        newline="\n",
    )
    stub.chmod(0o755)

    def _run(*files, remotes="gaia:", with_rclone=True, fail_on="", ref="pr-1"):
        path = [os.path.dirname(sys.executable), os.environ["PATH"]]
        if with_rclone:
            path.insert(0, str(stub_dir))
        env = dict(
            os.environ,
            PATH=os.pathsep.join(path),
            RCLONE_LOG=str(log),
            STUB_REMOTES=remotes,
            STUB_FAIL=fail_on,
        )
        env.pop("R2_REMOTE", None)
        proc = subprocess.run(
            [BASH, str(SCRIPT), ref, *[str(f) for f in files]],
            capture_output=True,
            text=True,
            env=env,
            timeout=600,
            check=False,
        )
        calls = log.read_text().splitlines() if log.exists() else []
        return proc, calls

    return _run


def _file(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _uploads(calls):
    return [c for c in calls if c.startswith(("copy", "copyto", "sync", "move"))]


def _blocked(proc):
    return [line for line in proc.stderr.splitlines() if line.startswith("blocked")]


def test_a_file_with_a_fake_key_blocks_the_batch_and_nothing_uploads(run, tmp_path):
    clean = _file(tmp_path, "clean.txt", "agent answered in 3.2s\n")
    leaky = [
        _file(tmp_path, f"{kind}.log", f"env dump\n{secret}\n")
        for kind, secret in FAKE_SECRETS.items()
    ]

    proc, calls = run(clean, *leaky)

    assert proc.returncode != 0
    blocked = _blocked(proc)
    for kind in FAKE_SECRETS:
        assert any(f"{kind}.log contains a " in b for b in blocked), kind
    assert "clean.txt" not in proc.stderr
    assert "nothing was uploaded" in proc.stderr
    for secret in FAKE_SECRETS.values():
        for line in secret.splitlines():
            assert line not in proc.stderr
    assert _uploads(calls) == []
    assert "assets.amd-gaia.ai" not in proc.stdout


def test_files_that_cannot_be_read_as_text_are_refused(run, tmp_path):
    leak = f"env dump\n{FAKE_SECRETS['github']}\n"
    clean = _file(tmp_path, "clean.md", "café answered ✓\n")
    zipped = tmp_path / "trace.zip"
    with zipfile.ZipFile(zipped, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("trace.log", leak)
    gzipped = tmp_path / "run.log.gz"
    gzipped.write_bytes(gzip.compress(leak.encode()))
    utf16 = tmp_path / "ps51.log"
    utf16.write_bytes(leak.encode("utf-16"))
    utf16le = tmp_path / "nobom.log"
    utf16le.write_bytes(leak.encode("utf-16-le"))
    renamed = _file(tmp_path, "notes.png", leak)

    proc, calls = run(clean, zipped, gzipped, utf16, utf16le, renamed)

    assert proc.returncode != 0
    blocked = _blocked(proc)
    for name in ("trace.zip", "run.log.gz", "ps51.log", "nobom.log"):
        assert any(name in b and "not UTF-8 text" in b for b in blocked), name
    assert any("notes.png contains a " in b for b in blocked)
    assert "clean.md" not in proc.stderr
    assert "review by eye" not in proc.stderr
    assert _uploads(calls) == []


def test_clean_files_upload_and_print_one_public_url_each(run, tmp_path):
    log = _file(tmp_path, "run.log", "loaded model, answered ✓, exited 0\n")
    shot = tmp_path / "chat.png"
    shot.write_bytes(_png())

    proc, calls = run(log, shot)

    assert proc.returncode == 0, proc.stderr
    urls = proc.stdout.split()
    assert [URL_RE.match(u).group(1) for u in urls] == ["run.log", "chat.png"]
    prefix = urls[0].rsplit("/", 1)[0].replace("https://assets.amd-gaia.ai/", "")
    assert urls[1].startswith(urls[0].rsplit("/", 1)[0])
    uploads = _uploads(calls)
    assert len(uploads) == 2
    for upload, name in zip(uploads, ["run.log", "chat.png"]):
        assert upload.startswith("copyto --s3-no-check-bucket -- ")
        assert upload.endswith(f"{name} gaia:amd-gaia/{prefix}/{name}")
    assert "review by eye before sharing" in proc.stderr and "chat.png" in proc.stderr


def test_a_failed_upload_still_shows_the_urls_already_uploaded(run, tmp_path):
    first = _file(tmp_path, "first.log", "ok\n")
    second = _file(tmp_path, "second.log", "ok\n")

    proc, calls = run(first, second, fail_on="second.log")

    assert proc.returncode != 0
    assert [URL_RE.match(u).group(1) for u in proc.stdout.split()] == ["first.log"]
    assert len(_uploads(calls)) == 2


def test_missing_remote_is_an_actionable_error_and_nothing_uploads(run, tmp_path):
    proc, calls = run(_file(tmp_path, "run.log", "ok\n"), remotes="other:")

    assert proc.returncode != 0
    assert "remote 'gaia:' is not configured" in proc.stderr
    assert "scripts/video-demo/R2-SETUP.md" in proc.stderr
    assert _uploads(calls) == []


def test_missing_rclone_is_an_actionable_error(run, tmp_path):
    if shutil.which("rclone"):
        pytest.skip("a real rclone is on PATH")
    proc, _ = run(_file(tmp_path, "run.log", "ok\n"), with_rclone=False)

    assert proc.returncode != 0
    assert "rclone not found" in proc.stderr
    assert "scripts/video-demo/R2-SETUP.md" in proc.stderr


def test_duplicate_names_are_refused_before_anything_uploads(run, tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    proc, calls = run(_file(a, "run.log", "ok\n"), _file(b, "run.log", "ok\n"))

    assert proc.returncode != 0
    assert "two files are named 'run.log'" in proc.stderr
    assert _uploads(calls) == []


@pytest.fixture
def run_ref(run):
    return lambda ref, *files: run(*files, ref=ref)


# ── Scan classification, called in-process ─────────────────────────────────


def _load_scanner():
    spec = importlib.util.spec_from_file_location(
        "scan_evidence", SCRIPT.parent / "scan_evidence.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCANNER = _load_scanner()
LEAK = FAKE_SECRETS["github"]


def _chunk(kind, body):
    crc = struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    return struct.pack(">I", len(body)) + kind + body + crc


def _png(*extra_chunks, trailer=b""):
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + b"".join(extra_chunks)
        + _chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
        + _chunk(b"IEND", b"")
        + trailer
    )


def _scan(capsys, *paths, ref=None):
    args = (["--ref", ref] if ref is not None else []) + [str(p) for p in paths]
    code = SCANNER.main(args)
    return code, capsys.readouterr().err


def _write(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_a_real_png_is_cleared_for_review_by_eye(tmp_path, capsys):
    shot = _write(tmp_path, "shot.png", _png(_chunk(b"tEXt", b"Software\x00gaia")))
    code, err = _scan(capsys, shot)
    assert code == 0, err
    assert "review by eye" in err and "blocked" not in err


@pytest.mark.parametrize(
    "chunk",
    [
        _chunk(b"tEXt", b"Comment\x00" + LEAK.encode()),
        _chunk(b"iTXt", b"XML\x00\x00\x00\x00\x00" + LEAK.encode()),
        _chunk(b"eXIf", b"MM\x00*" + LEAK.encode("utf-16-le")),
        _chunk(b"tEXt", b"Comment\x00" + base64.b64encode(LEAK.encode())),
    ],
    ids=["tEXt", "iTXt-plain", "eXIf-utf16", "tEXt-base64"],
)
def test_a_key_in_png_metadata_is_refused(tmp_path, capsys, chunk):
    shot = _write(tmp_path, "shot.png", _png(chunk))
    code, err = _scan(capsys, shot)
    assert code == 1
    assert "shot.png has a provider key prefix" in err
    assert LEAK not in err and "review by eye" not in err


@pytest.mark.parametrize(
    "name, data",
    [
        ("shot.jpg", b"\xff\xd8\xff\xe1\x00\x40Exif\x00\x00" + LEAK.encode()),
        ("shot.jpeg", b"\xff\xd8\xff\xe1\x00\x40" + LEAK.encode("utf-16-le")),
        ("shot.jpg", b"\xff\xd8\xff\x01" + LEAK.encode("utf-16-le")),
        ("anim.gif", b"GIF89a" + b"\x00" * 7 + b"!\xfe" + LEAK.encode()),
        ("clip.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 8 + LEAK.encode()),
        ("clip.webm", b"\x1a\x45\xdf\xa3" + LEAK.encode()),
    ],
    ids=["jpg-exif", "jpg-utf16", "jpg-utf16-odd", "gif-comment", "mp4", "webm"],
)
def test_a_key_in_other_media_metadata_is_refused(tmp_path, capsys, name, data):
    path = _write(tmp_path, name, data)
    code, err = _scan(capsys, path)
    assert code == 1
    assert f"{name} has a provider key prefix" in err
    assert LEAK not in err


@pytest.mark.parametrize(
    "data, reason",
    [
        (
            _png(trailer=b"PK\x03\x04" + zlib.compress(LEAK.encode())),
            "data after its end",
        ),
        (_png()[:-6], "truncated"),
        (b"\x89PNG\r\n\x1a\n" + LEAK.encode(), "truncated"),
        (_png(_chunk(b"zTXt", b"c\x00\x00not-deflate")), "re-save it without"),
        (_png(_chunk(b"zTXt", b"c\x00\x00" + zlib.compress(b"hi"))), "compressed text"),
        (
            _png(_chunk(b"iTXt", b"XML\x00\x01\x00en\x00\x00" + zlib.compress(b"hi"))),
            "compressed text chunk",
        ),
        (_png(_chunk(b"prVt", b"\x01\x02")), "private chunk"),
        (_png(_chunk(b"prVt", LEAK.encode("utf-16-le"))), "private chunk"),
    ],
    ids=[
        "trailing-zip",
        "truncated",
        "polyglot-text",
        "bad-ztxt",
        "ztxt",
        "itxt-compressed",
        "private",
        "private-with-key",
    ],
)
def test_a_png_that_cannot_be_fully_read_is_refused(tmp_path, capsys, data, reason):
    shot = _write(tmp_path, "shot.png", data)
    code, err = _scan(capsys, shot)
    assert code == 1
    assert "shot.png can't be scanned" in err and reason in err
    assert "review by eye" not in err


@pytest.mark.parametrize(
    "name, data",
    [
        ("notes.png", LEAK.encode()),
        ("notes.jpg", b"\xff\xd8" + LEAK.encode()),
        ("notes.gif", b"GIF8 " + LEAK.encode()),
        ("notes.webp", b"RIFF\x00\x00\x00\x00WEBX" + LEAK.encode()),
        ("notes.mp4", b"\x00\x00\x00\x18ftyX" + LEAK.encode()),
    ],
)
def test_a_file_with_a_media_extension_but_not_media_content_is_not_waved_through(
    tmp_path, capsys, name, data
):
    path = _write(tmp_path, name, data)
    code, err = _scan(capsys, path)
    assert code == 1
    assert "review by eye" not in err
    if 0 not in data and data.isascii():
        assert f"{name} contains a provider key prefix" in err


@pytest.mark.parametrize(
    "data",
    [
        b"PK\x03\x04" + zlib.compress(LEAK.encode()),
        gzip.compress(LEAK.encode()),
        LEAK.encode("utf-16"),
        LEAK.encode("utf-16-le"),
        LEAK.encode("utf-32"),
        "clé ".encode("latin-1") + LEAK.encode(),
        b"%PDF-1.7\n" + zlib.compress(LEAK.encode()),
        b"text\x00" + LEAK.encode(),
    ],
    ids=["zip", "gzip", "utf16-bom", "utf16-le", "utf32", "latin1", "pdf", "nul"],
)
def test_non_media_files_that_are_not_utf8_text_are_refused(tmp_path, capsys, data):
    path = _write(tmp_path, "evidence.bin", data)
    code, err = _scan(capsys, path)
    assert code == 1 and "not UTF-8 text" in err


def test_a_key_in_a_file_name_or_ref_is_refused_without_echoing_it(tmp_path, capsys):
    path = _write(tmp_path, f"{LEAK}.log", b"clean\n")
    code, err = _scan(capsys, path, ref="pr-1")
    assert (
        code == 1
        and "file 1 of 1 has a provider key prefix" in err
        and "in its name" in err
    )
    assert LEAK not in err

    clean = _write(tmp_path, "run.log", b"clean\n")
    code, err = _scan(capsys, clean, ref=LEAK)
    assert code == 1 and "the ref contains a provider key prefix" in err
    assert LEAK not in err


def test_a_symlink_is_refused(tmp_path, capsys):
    target = _write(tmp_path, "credentials", b"clean\n")
    link = tmp_path / "shot.log"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("this machine can't create symlinks")
    code, err = _scan(capsys, link)
    assert code == 1 and "is a symlink" in err


def test_an_empty_or_unreadable_list_never_clears(tmp_path, capsys):
    assert SCANNER.main([]) == 2
    assert SCANNER.main(["--ref"]) == 2
    assert SCANNER.main(["--ref", "pr-1"]) == 2
    assert SCANNER.main([str(tmp_path / "missing.log")]) == 2
    assert SCANNER.main([str(tmp_path)]) == 2
    capsys.readouterr()


def test_an_empty_text_file_is_clean(tmp_path, capsys):
    code, _ = _scan(capsys, _write(tmp_path, "empty.log", b""))
    assert code == 0


# ── The helper end to end ───────────────────────────────────────────────────


def test_a_key_in_image_metadata_blocks_the_upload(run, tmp_path):
    chunk = _chunk(b"tEXt", b"c\x00" + LEAK.encode())
    shot = _write(tmp_path, "shot.png", _png(chunk))
    proc, calls = run(shot)
    assert proc.returncode != 0
    assert "shot.png has a provider key prefix" in proc.stderr
    assert LEAK not in proc.stderr + proc.stdout
    assert _uploads(calls) == []


def test_the_scanned_copy_is_what_uploads_even_if_the_file_changes(tmp_path):
    """The stub rclone writes a key into the original at upload time (TOCTOU)."""
    original = _file(tmp_path, "run.log", "clean\n")
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    sent = tmp_path / "sent.log"
    stub = stub_dir / "rclone"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = listremotes ]; then echo gaia:; exit 0; fi\n'
        f'echo "{LEAK}" >> "$ORIGINAL"\n'
        'cat "$4" >> "$SENT"\n',
        newline="\n",
    )
    stub.chmod(0o755)
    path = [str(stub_dir), os.path.dirname(sys.executable), os.environ["PATH"]]
    env = dict(
        os.environ, PATH=os.pathsep.join(path), ORIGINAL=str(original), SENT=str(sent)
    )
    env.pop("R2_REMOTE", None)
    proc = subprocess.run(
        [BASH, str(SCRIPT), "pr-1", str(original)],
        capture_output=True,
        text=True,
        env=env,
        timeout=600,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert LEAK in original.read_text()
    assert sent.read_text() == "clean\n"


def test_a_symlink_is_refused_before_anything_uploads(run, tmp_path):
    target = _file(tmp_path, "credentials", "clean\n")
    link = tmp_path / "run.log"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("this machine can't create symlinks")
    proc, calls = run(link)
    assert proc.returncode != 0 and "is a symlink" in proc.stderr
    assert _uploads(calls) == []


@pytest.mark.parametrize(
    "ref", ["../etc", "pr-1/../../x", ".hidden", "pr..1", "--skip-scan", "", "pr 1"]
)
def test_a_ref_that_could_escape_the_prefix_or_pose_as_a_flag_is_refused(
    run_ref, tmp_path, ref
):
    proc, calls = run_ref(ref, _file(tmp_path, "run.log", "clean\n"))
    assert proc.returncode != 0 and "must be letters, digits" in proc.stderr
    assert _uploads(calls) == []


def test_a_parent_dir_path_is_refused(run, tmp_path):
    (tmp_path / "sub").mkdir()
    proc, calls = run(tmp_path / "sub" / "..")
    assert proc.returncode != 0 and "not a file" in proc.stderr
    assert _uploads(calls) == []


@pytest.mark.parametrize("name", [".env", "a b.log", "x;rm.log", "-rf.log"])
def test_a_name_that_needs_escaping_or_poses_as_a_flag_is_refused(run, tmp_path, name):
    path = tmp_path / name
    try:
        path.write_text("clean\n", encoding="utf-8")
    except OSError:
        pytest.skip(f"this filesystem can't hold the name {name!r}")
    proc, calls = run(path)
    assert proc.returncode != 0 and "rename" in proc.stderr
    assert _uploads(calls) == []


def test_a_key_in_the_ref_blocks_the_upload_without_echoing_it(run_ref, tmp_path):
    proc, calls = run_ref(LEAK, _file(tmp_path, "run.log", "clean\n"))
    assert proc.returncode != 0 and "the ref contains a" in proc.stderr
    assert LEAK not in proc.stderr + proc.stdout
    assert _uploads(calls) == []


def test_no_files_is_a_usage_error(run_ref):
    proc, calls = run_ref("pr-1")
    assert proc.returncode != 0 and "usage:" in proc.stderr
    assert _uploads(calls) == []


# ── Media structure: nothing may hide after the image ───────────────────────

TRAILER = gzip.compress(f"env dump\n{LEAK}\n".encode())


def _pillow(fmt, mode="RGB", frames=1, **kw):
    img = Image.effect_noise((37, 23), 64).convert(mode)
    out = io.BytesIO()
    if frames > 1:
        more = [img.rotate(90 * i) for i in range(1, frames)]
        img.save(out, fmt, save_all=True, append_images=more, **kw)
    else:
        img.save(out, fmt, **kw)
    return out.getvalue()


def _box(kind, body=b""):
    return struct.pack(">I", 8 + len(body)) + kind + body


def _mp4(*boxes):
    return _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41") + b"".join(
        boxes or (_box(b"free"), _box(b"mdat", b"\x00\x01" * 64), _box(b"moov"))
    )


GIF_1X1 = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00"
    b"\x21\xf9\x04\x01\x00\x00\x00\x00"
    b"\x2c\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02\x44\x01\x00\x3b"
)


def _gif_with_comment(comment):
    blocks = b"".join(
        bytes([len(comment[i : i + 255])]) + comment[i : i + 255]
        for i in range(0, len(comment), 255)
    )
    return GIF_1X1[: 13 + 6] + b"\x21\xfe" + blocks + b"\x00" + GIF_1X1[13 + 6 :]


def _ebml(element_id, body, unknown_size=False):
    if unknown_size:
        return element_id + b"\x01" + b"\xff" * 7 + body
    return element_id + b"\x01" + len(body).to_bytes(7, "big") + body


EBML_HEADER = _ebml(b"\x1a\x45\xdf\xa3", _ebml(b"\x42\x82", b"webm"))
SEGMENT, CLUSTER = b"\x18\x53\x80\x67", b"\x1f\x43\xb6\x75"
INFO = _ebml(b"\x15\x49\xa9\x66", _ebml(b"\x2a\xd7\xb1", b"\x0f\x42\x40"))
BLOCKS = _ebml(b"\xe7", b"\x00") + _ebml(b"\xa3", b"\x81\x00\x00\x80" + b"\x11" * 40)


def _webm(live=False, extra=b""):
    if live:
        clusters = _ebml(CLUSTER, BLOCKS, unknown_size=True) * 2
        return EBML_HEADER + _ebml(SEGMENT, INFO + clusters + extra, unknown_size=True)
    return EBML_HEADER + _ebml(SEGMENT, INFO + _ebml(CLUSTER, BLOCKS) + extra)


REAL_MEDIA = {
    "png": ("shot.png", lambda: _pillow("PNG")),
    "jpeg": ("shot.jpg", lambda: _pillow("JPEG")),
    "jpeg-progressive-exif": (
        "shot.jpeg",
        lambda: _pillow("JPEG", progressive=True, exif=b"Exif\x00\x00MM\x00*"),
    ),
    "gif": ("anim.gif", lambda: _pillow("GIF", frames=3, comment=b"gaia test run")),
    "gif-1x1": ("dot.gif", lambda: GIF_1X1),
    "webp-lossy": ("shot.webp", lambda: _pillow("WEBP", quality=80)),
    "webp-lossless": ("shot.webp", lambda: _pillow("WEBP", lossless=True)),
    "webp-animated": ("anim.webp", lambda: _pillow("WEBP", frames=2)),
    "bmp-rgb": ("shot.bmp", lambda: _pillow("BMP")),
    "bmp-palette": ("shot.bmp", lambda: _pillow("BMP", mode="P")),
    "bmp-mono": ("shot.bmp", lambda: _pillow("BMP", mode="1")),
    "bmp-rgba": ("shot.bmp", lambda: _pillow("BMP", mode="RGBA")),
    "mp4": ("clip.mp4", lambda: _mp4()),
    "webm": ("clip.webm", lambda: _webm()),
    "webm-live-unknown-sizes": ("clip.webm", lambda: _webm(live=True)),
    "png-animated": ("anim.png", lambda: _pillow("PNG", frames=2)),
    "mov-open-ended-mdat": (
        "clip.mov",
        lambda: _mp4(_box(b"moov"), struct.pack(">I4s", 0, b"mdat") + b"\x00" * 99),
    ),
    "mp4-64bit-box": (
        "clip.mp4",
        lambda: _mp4(struct.pack(">I4sQ", 1, b"mdat", 16 + 40) + b"\x01" * 40),
    ),
}


@pytest.mark.parametrize("case", sorted(REAL_MEDIA))
def test_real_encoder_output_is_cleared_for_review_by_eye(tmp_path, capsys, case):
    name, build = REAL_MEDIA[case]
    code, err = _scan(capsys, _write(tmp_path, name, build()))
    assert code == 0, err
    assert "review by eye" in err and "blocked" not in err


@pytest.mark.parametrize(
    "case",
    ["png", "jpeg", "jpeg-progressive-exif", "gif", "gif-1x1", "webp-lossy", "webm"],
)
def test_data_after_an_image_ends_is_refused(tmp_path, capsys, case):
    name, build = REAL_MEDIA[case]
    code, err = _scan(capsys, _write(tmp_path, name, build() + TRAILER))
    assert code == 1
    assert "can't be scanned" in err and "data after its end" in err
    assert "review by eye" not in err


@pytest.mark.parametrize("case", ["webp-lossless", "webp-animated"])
def test_a_webp_whose_riff_size_is_stretched_over_a_trailer_is_refused(
    tmp_path, capsys, case
):
    name, build = REAL_MEDIA[case]
    data = bytearray(build() + TRAILER)
    data[4:8] = struct.pack("<I", len(data) - 8)
    code, err = _scan(capsys, _write(tmp_path, name, bytes(data)))
    assert code == 1 and "the WebP is truncated" in err


def _bmp_with(data, **fields):
    data = bytearray(data)
    offsets = {"declared": 2, "offset": 10}
    for field, value in fields.items():
        data[offsets[field] : offsets[field] + 4] = struct.pack("<I", value)
    return bytes(data)


def _bmp_cases():
    bmp = REAL_MEDIA["bmp-rgb"][1]()
    offset = struct.unpack("<I", bmp[10:14])[0]
    gap = bmp[:offset] + TRAILER + bmp[offset:]
    rle = bytearray(_pillow("BMP", mode="P"))
    rle[30:34] = struct.pack("<I", 1)
    return {
        "appended": (bmp + TRAILER, "declared size doesn't match"),
        "appended-size-patched": (
            _bmp_with(bmp + TRAILER, declared=len(bmp) + len(TRAILER)),
            "declared sizes don't cover the file exactly",
        ),
        "gap-before-pixels": (
            _bmp_with(gap, declared=len(gap), offset=offset + len(TRAILER)),
            "declared sizes don't cover the file exactly",
        ),
        "truncated": (_bmp_with(bmp[:-7], declared=len(bmp) - 7), "don't cover"),
        "rle-compressed": (bytes(rle), "compressed BMP"),
        "core-header": (
            b"BM" + struct.pack("<I4xII", 60, 26, 12) + b"\x00" * 42,
            "header kind",
        ),
        "magic-only": (b"BM" + TRAILER, "truncated"),
    }


@pytest.mark.parametrize("case", sorted(_bmp_cases()))
def test_a_bmp_whose_declared_sizes_do_not_cover_the_file_is_refused(
    tmp_path, capsys, case
):
    data, reason = _bmp_cases()[case]
    code, err = _scan(capsys, _write(tmp_path, "shot.bmp", data))
    assert code == 1
    assert "can't be scanned" in err and reason in err
    assert "review by eye" not in err


@pytest.mark.parametrize(
    "name, data",
    [
        ("clip.mp4", _mp4() + TRAILER),
        ("clip.mov", _mp4() + TRAILER),
        ("clip.mp4", _mp4()[:-3]),
        ("clip.mp4", _mp4(struct.pack(">I4s", 4, b"mdat"))),
        ("clip.mp4", _mp4(struct.pack(">I4sQ", 1, b"mdat", 9))),
        ("clip.mp4", _mp4(struct.pack(">I4s", 1, b"mdat"))),
    ],
    ids=[
        "mp4-trailer",
        "mov-trailer",
        "truncated",
        "tiny-box",
        "tiny-64bit",
        "cut-64bit",
    ],
)
def test_a_video_whose_box_sizes_do_not_cover_the_file_is_refused(
    tmp_path, capsys, name, data
):
    code, err = _scan(capsys, _write(tmp_path, name, data))
    assert code == 1
    assert "can't be scanned" in err and "the video" in err
    assert "review by eye" not in err


@pytest.mark.parametrize(
    "name, data, reason",
    [
        ("shot.jpg", b"\xff\xd8\xff\xd9" + TRAILER, "data after its end"),
        ("shot.jpg", b"\xff\xd8\xff\xda\x00\x02\x12\x34", "truncated"),
        ("shot.jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF", "truncated"),
        ("shot.jpg", b"\xff\xd8\xff\xe0\x00\x02\x00\x00\xff\xd9", "malformed"),
        ("anim.gif", GIF_1X1[:-1], "truncated"),
        ("anim.gif", GIF_1X1[:-1] + b"\x99\x3b", "malformed"),
        ("shot.webp", b"RIFF\x04\x00\x00\x00WEBP" + TRAILER, "data after its end"),
        ("shot.webp", b"RIFF\xff\x00\x00\x00WEBP", "truncated"),
    ],
    ids=[
        "jpeg-eoi-then-gzip",
        "jpeg-scan-cut",
        "jpeg-segment-cut",
        "jpeg-junk-between-segments",
        "gif-no-trailer",
        "gif-unknown-block",
        "webp-trailer",
        "webp-cut",
    ],
)
def test_a_malformed_image_is_refused(tmp_path, capsys, name, data, reason):
    code, err = _scan(capsys, _write(tmp_path, name, data))
    assert code == 1
    assert "can't be scanned" in err and reason in err


@pytest.mark.parametrize(
    "data, reason",
    [
        (_webm(live=True) + TRAILER, "the WebM"),
        (_webm(live=True, extra=TRAILER), "the WebM"),
        (_webm(extra=_ebml(b"\x19\x41\xa4\x69", TRAILER)), "attached files"),
        (_webm()[:-5], "truncated"),
        (EBML_HEADER + _ebml(b"\x1f\x43\xb6\x75", BLOCKS), "malformed"),
        (b"\x1a\x45\xdf\xa3" + TRAILER, "the WebM"),
        (_webm(live=True, extra=_ebml(b"\x1f\x8b\x08\x00", b"x")), "can't account for"),
    ],
    ids=[
        "live-trailer",
        "live-trailer-inside-segment",
        "attachment",
        "truncated",
        "no-segment",
        "magic-only",
        "live-unknown-element",
    ],
)
def test_a_webm_that_cannot_be_accounted_for_is_refused(tmp_path, capsys, data, reason):
    code, err = _scan(capsys, _write(tmp_path, "clip.webm", data))
    assert code == 1
    assert "can't be scanned" in err and reason in err
    assert "review by eye" not in err


def test_an_encoded_key_in_a_file_name_or_ref_is_refused(tmp_path, capsys):
    hidden = base64.urlsafe_b64encode(LEAK.encode()).decode().rstrip("=")
    code, err = _scan(capsys, _write(tmp_path, f"{hidden}.log", b"clean\n"))
    assert code == 1 and "in its name" in err and hidden not in err
    clean = _write(tmp_path, "run.log", b"clean\n")
    code, err = _scan(capsys, clean, ref=hidden)
    assert code == 1 and "the ref contains a" in err


def test_a_key_split_across_gif_comment_sub_blocks_is_caught(tmp_path, capsys):
    """The block-size byte (',' here) lands inside the key in the raw bytes."""
    head = b"x" * 249 + b" "
    comment = head + LEAK.encode() + b"y" * (255 + ord(",") - 250 - len(LEAK))
    data = _gif_with_comment(comment)
    assert LEAK.encode() not in data
    code, err = _scan(capsys, _write(tmp_path, "anim.gif", data))
    assert code == 1 and "anim.gif has a provider key prefix" in err


@pytest.mark.parametrize(
    "encode",
    [
        lambda s: base64.b64encode(s.encode()),
        lambda s: base64.urlsafe_b64encode(s.encode()),
        lambda s: quote(s, safe="").encode(),
    ],
    ids=["base64", "base64-urlsafe", "url-encoded"],
)
def test_an_encoded_key_in_jpeg_metadata_is_caught(tmp_path, capsys, encode):
    jpeg = REAL_MEDIA["jpeg"][1]()
    body = b"note=" + encode(LEAK)
    com = b"\xff\xfe" + struct.pack(">H", len(body) + 2) + body
    data = jpeg[:2] + com + jpeg[2:]
    code, err = _scan(capsys, _write(tmp_path, "shot.jpg", data))
    assert code == 1 and "shot.jpg has a provider key prefix" in err
    assert "can't be scanned" not in err


def test_an_image_trailer_blocks_the_upload(run, tmp_path):
    shot = _write(tmp_path, "shot.jpg", REAL_MEDIA["jpeg"][1]() + TRAILER)
    proc, calls = run(shot)
    assert proc.returncode != 0
    assert "data after its end" in proc.stderr
    assert _uploads(calls) == []


# ── Text normalisation: encoded or broken-up keys ───────────────────────────


def _percent_all(text):
    return "".join(f"%{ord(c):02X}" for c in text)


ENCODED_LEAKS = {
    "ansi-colour-inside": lambda k: k[:6] + "\x1b[1;31m" + k[6:] + "\x1b[0m",
    "ansi-osc-hyperlink": lambda k: k[:8]
    + "\x1b]8;;https://x\x07"
    + k[8:]
    + "\x1b]8;;\x07",
    "ansi-cursor-moves": lambda k: k[:5] + "\x1b[2K\x1b[1G" + k[5:],
    "url-encoded": lambda k: _percent_all(k),
    "url-encoded-twice": lambda k: quote(_percent_all(k), safe=""),
    "url-in-query": lambda k: "https://x.test/cb?state=" + _percent_all(f"t {k}"),
    "base64": lambda k: base64.b64encode(f"token {k}".encode()).decode(),
    "base64-urlsafe": lambda k: base64.urlsafe_b64encode(k.encode()).decode(),
    "base64-unpadded": lambda k: base64.b64encode(k.encode()).decode().rstrip("="),
    "base64-glued-to-a-word": lambda k: "Auth" + base64.b64encode(k.encode()).decode(),
    "base64-in-json": lambda k: '{"blob": "%s"}'
    % base64.b64encode(k.encode()).decode(),
    "split-lf": lambda k: k[:10] + "\n" + k[10:],
    "split-crlf": lambda k: k[:10] + "\r\n" + k[10:],
    "split-indented": lambda k: k[:12] + "\n        " + k[12:],
    "split-three-lines": lambda k: k[:6] + "\n" + k[6:14] + "\n" + k[14:],
    "split-after-ansi": lambda k: k[:9] + "\x1b[0m\n" + k[9:],
    "split-ci-log-lines": lambda k: (
        f"2026-12-12T17:04:31.8812345Z {k[:11]}\n2026-12-12T17:04:31.8813001Z {k[11:]}"
    ),
    "split-gh-run-view-lines": lambda k: (
        f"test\tRun pytest\t2026-12-12T17:04:31.8812345Z {k[:7]}\n"
        f"test\tRun pytest\t2026-12-12T17:04:31.8813001Z {k[7:]}"
    ),
}


@pytest.mark.parametrize("case", sorted(ENCODED_LEAKS))
def test_an_encoded_or_broken_up_key_in_a_log_is_refused(tmp_path, capsys, case):
    hidden = ENCODED_LEAKS[case](LEAK)
    assert LEAK not in hidden
    log = _write(tmp_path, "run.log", f"step 3 ok\n{hidden}\nstep 4 ok\n".encode())
    code, err = _scan(capsys, log)
    assert code == 1, case
    assert "run.log contains a provider key prefix" in err
    assert LEAK not in err


def test_a_jwt_split_across_lines_at_a_dot_is_caught(tmp_path, capsys):
    head, body, sig = (
        "eyJ" + "hbGciOiJIUzI1NiJ9",
        "eyJ" + "zdWIiOiJ0ZXN0In0",
        "c2lnbmF0dXJl",
    )
    log = _write(tmp_path, "run.log", f"cookie set: {head}.\n{body}.{sig}\n".encode())
    code, err = _scan(capsys, log)
    assert code == 1 and "run.log contains a JSON web token" in err


@pytest.mark.parametrize("kind", sorted(FAKE_SECRETS))
def test_every_secret_kind_is_caught_base64_encoded(tmp_path, capsys, kind):
    blob = base64.b64encode(FAKE_SECRETS[kind].encode()).decode()
    log = _write(tmp_path, "trace.json", f'{{"payload": "{blob}"}}\n'.encode())
    code, err = _scan(capsys, log)
    assert code == 1 and "trace.json contains a " in err


def test_a_pem_key_wrapped_and_base64_encoded_is_caught(tmp_path, capsys):
    wrapped = base64.encodebytes(FAKE_SECRETS["pem"].encode()).decode()
    assert "\n" in wrapped.strip()
    code, err = _scan(capsys, _write(tmp_path, "env.txt", wrapped.encode()))
    assert code == 1 and "PEM private key" in err


# ── Unlabelled keys: entropy ────────────────────────────────────────────────

B62 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _random_b62(length, seed):
    rng = random.Random(seed)
    return "".join(rng.choice(B62) for _ in range(length))


def _random_keys(count, seed=7):
    rng = random.Random(seed)
    keys = []
    for i in range(count):
        shape = i % 4
        if shape == 0:
            keys.append("".join(rng.choice(B62) for _ in range(40)))
        elif shape == 1:
            keys.append("".join(rng.choice(B62) for _ in range(64)))
        elif shape == 2:
            keys.append(base64.b64encode(rng.randbytes(30)).decode())
        else:
            keys.append(
                base64.urlsafe_b64encode(rng.randbytes(32)).decode().rstrip("=")
            )
    return keys


def test_unlabelled_random_keys_are_almost_all_caught():
    keys = _random_keys(400)
    caught = sum(SCANNER.looks_like_a_key(k) for k in keys)
    assert caught >= 0.95 * len(keys), f"caught {caught} of {len(keys)}"


@pytest.mark.parametrize("key", _random_keys(8, seed=11))
def test_an_unlabelled_key_in_a_log_is_refused(tmp_path, capsys, key):
    assert SCANNER.looks_like_a_key(key)
    log = _write(tmp_path, "run.log", f"connected with {key} to the gateway\n".encode())
    code, err = _scan(capsys, log)
    assert code == 1 and "run.log contains a random-looking string" in err
    assert key not in err


@pytest.mark.parametrize(
    "wrap",
    [
        lambda k: f'"{k}"',
        lambda k: f"https://hooks.example.test/services/{k}",
        lambda k: f"?sig_v2={k}&ok=1",
        lambda k: f"\x1b[33m{k[:20]}\x1b[0m{k[20:]}",
        lambda k: quote(f"value: {k}", safe=""),
        lambda k: base64.b64encode(f"user:{k}".encode()).decode(),
    ],
    ids=["quoted", "url-path", "query", "ansi-split", "url-encoded", "base64"],
)
def test_an_unlabelled_key_is_caught_however_it_is_wrapped(tmp_path, capsys, wrap):
    key = _random_b62(48, seed=3)
    assert SCANNER.looks_like_a_key(key)
    code, err = _scan(capsys, _write(tmp_path, "run.log", f"{wrap(key)}\n".encode()))
    assert code == 1 and "random-looking string" in err


@pytest.mark.parametrize(
    "text",
    [
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "4f3c2a1b9e8d7c6b5a4f3e2d1c0b9a8f7e6d5c4b",
        "7c9e6679-7425-40de-944b-e07fc1f90ae7",
        "sha512-v2kDEe57lecTulaDIuNTPy3Ry4gLGJ6Z1O3vE1krgXZNrsQ+LFTGHVxVjcXPs17LhbZVGedAJv8XZ1tvj5FvSg==",
        "h1:Fwy7G4x0HTaTvEo8tRvh3BVd4Wzd4x5Hjd8Kd9iw3hY=",
        "sha256=Fwy7G4x0HTaTvEo8tRvh3BVd4Wzd4x5Hjd8Kd9iw3hY",
        "msg_01XFDUDYJgAACzvnptvVoYEL",
        "toolu_01A09q90qw90lq917835lq9",
        "req_011CQZb7kE3mT9vWzHn4rP2x",
        "CreateToolhelp32Snapshot",
        "TestHistoryCompactionKeepsLast4TurnsAndSummarizesTheRest123",
        "0.6.41/Security/CWE-367/UntrustedCheckoutTOCTOUHigh.qlx",
        "quarterly_report_Q3_FY2026.pdf",
        "aGVsbG8gd29ybGQsIHRoaXMgaXMgYSBub3JtYWwgbG9nIGxpbmU=",
        "x" * 23 + "Ab1",
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "abcdefghijklmnopqrstuvwxyz012345",
    ],
)
def test_hashes_ids_names_and_encoded_text_are_not_keys(tmp_path, capsys, text):
    log = _write(tmp_path, "run.log", f"line: {text} done\n".encode())
    code, err = _scan(capsys, log)
    assert code == 0, err


def test_a_key_shorter_or_longer_than_a_key_is_not_flagged():
    rng = random.Random(5)
    assert not SCANNER.looks_like_a_key("".join(rng.choice(B62) for _ in range(23)))
    blob = base64.b64encode(rng.randbytes(200)).decode()
    assert len(blob) > SCANNER.MAX_KEY_CHARS
    assert not SCANNER.looks_like_a_key(blob)


# ── False positives: real CI logs and screenshot OCR stay clean ────────────

CI_LOG = r"""2026-12-12T17:04:31.8812345Z ##[group]Run actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683
2026-12-12T17:04:31.8813001Z with:
2026-12-12T17:04:31.8813312Z   repository: amd/gaia
2026-12-12T17:04:32.1022211Z Syncing repository: amd/gaia
2026-12-12T17:04:33.4410012Z [command]/usr/bin/git -c protocol.version=2 fetch --no-tags --prune --depth=1 origin +4f3c2a1b9e8d7c6b5a4f3e2d1c0b9a8f7e6d5c4b:refs/remotes/pull/10512/merge
2026-12-12T17:04:34.0021100Z HEAD is now at 4f3c2a1 Merge 9a8f7e6d5c4b3a2f1e0d9c8b7a6f5e4d3c2b1a0f into e1d2c3b4a5f6e7d8c9b0a1f2e3d4c5b6a7f8e9d0
2026-12-12T17:05:02.7732210Z Cache restored from key: Linux-uv-py3.12-0f9c1e7a3b2d4c5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e
2026-12-12T17:05:03.1112000Z Received 218103808 of 412789123 (52.8%), 207.9 MBs/sec
2026-12-12T17:05:04.0000000Z [36;1mpython -m pytest tests/unit -q --timeout=600[0m
Downloading torch-2.9.1+cpu-cp312-cp312-manylinux_2_28_x86_64.whl (184.5 MB)
Collecting pydantic==2.14.1 --hash=sha256:7d2f0a9e1c3b5d7f9a1c3e5b7d9f1a3c5e7b9d1f3a5c7e9b1d3f5a7c9e1b3d5f
Successfully installed amd-gaia-0.28.1 fastapi-0.118.0 uvicorn-0.38.0 tiktoken-0.12.0
npm warn deprecated inflight@1.0.6: This module is not supported, and leaks memory.
"integrity": "sha512-v2kDEe57lecTulaDIuNTPy3Ry4gLGJ6Z1O3vE1krgXZNrsQ+LFTGHVxVjcXPs17LhbZVGedAJv8XZ1tvj5FvSg==",
"resolved": "https://registry.npmjs.org/react-dom/-/react-dom-19.2.0.tgz",
#12 [build 4/9] COPY --from=ghcr.io/astral-sh/uv:0.9.2 /uv /uvx /bin/
#12 sha256:3e2f7a1b9c8d7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f 4.19MB / 18.7MB 0.6s
Digest: sha256:9b1c7a2e3f4d5c6b7a8e9f0d1c2b3a4f5e6d7c8b9a0f1e2d3c4b5a6f7e8d9c0b
tests/unit/test_upload_evidence.py::test_a_real_png_is_cleared_for_review_by_eye PASSED [ 12%]
tests/unit/test_lemonade_client_http.py::TestPullModel::test_pull_model_sends_user_prefix_with_recipe PASSED
FAILED tests/unit/mcp/client/test_npx_first_start.py::test_early_death_reports_exit_code - TimeoutError
E       AssertionError: assert 'Qwen3.5-4B-GGUF' == 'Gemma-4-E4B-it-GGUF'
  File "C:\Users\runneradmin\AppData\Local\Temp\tmpk3j9x_2a\site-packages\gaia\llm\lemonade_client.py", line 1842, in _ensure_model_loaded
<gaia.agents.base.agent.Agent object at 0x7f3a9c2e1d50>
session_id=7c9e6679-7425-40de-944b-e07fc1f90ae7 run_id=GF-20261104-192233-3f2a
INFO:     127.0.0.1:53122 - "POST /api/chat/send HTTP/1.1" 200 OK
[2026-12-12 09:14:22,118] INFO gaia.ui.server: model=Qwen4-35B-A3B-GGUF ctx=65536 kv_bytes_per_token=25600
load_tensors: offloaded 49/49 layers to GPU, Vulkan0 model buffer size = 17562.31 MiB
msg_01XFDUDYJgAACzvnptvVoYEL stop_reason=end_turn input_tokens=1842 output_tokens=311
request-id: req_011CQZb7kE3mT9vWzHn4rP2x
tool_use id=toolu_01A09q90qw90lq917835lq9 name=read_file
x-request-id: 8f2c1d3e-4b5a-6c7d-8e9f-0a1b2c3d4e5f
Run ID: 12418823311 attempt 2 job 34722199810
[ 87%] Building CXX object agents/gaiacpp/CMakeFiles/gaiacpp_core.dir/src/HistorySummaryCompactor.cpp.o
D:\a\gaia\gaia\cpp\agents\gaiacpp\src\ToolRegistryWithPermissionGate.cpp(214): warning C4267
HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
go: downloading github.com/charmbracelet/bubbletea v1.3.10
golang.org/x/sys v0.38.0 h1:Fwy7G4x0HTaTvEo8tRvh3BVd4Wzd4x5Hjd8Kd9iw3hY=
github.com/charmbracelet/lipgloss v1.1.1-0.20250404203927-76690c660834 h1:ZR7e0ro+SZZiIZD7msJyA+NjkCNNavuiQBLqv6GHU0g=
Analyze (actions) codeql/actions-queries/0.6.41/Security/CWE-367/UntrustedCheckoutTOCTOUHigh.qlx
TestHistoryCompactionKeepsLast4TurnsAndSummarizesTheRest123 PASSED
https://github.com/amd/gaia/actions/runs/12418823311/job/34722199810#step:7:118
https://assets.amd-gaia.ai/testing/pr-10512/20261212T170431Z-3f2a/chat.png
data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==
base64 hello: aGVsbG8gd29ybGQsIHRoaXMgaXMgYSBub3JtYWwgbG9nIGxpbmU=
Progress: 100%|##########| 412/412 [00:03<00:00, 128.44it/s] url=/v1/models%3Fshow_all%3Dtrue
pytest-of-runner/pytest-12/test_a_png_that_cannot_be_full0/shot.png
/home/runner/work/_temp/_runner_file_commands/save_state_7c9e6679-7425-40de-944b-e07fc1f90ae7
Installing gaia-tui v0.28.1 (windows-amd64) from https://hub.amd-gaia.ai/tui/v0.28.1/gaia-tui_0.28.1_windows_amd64.zip
""".replace(
    "[", "\x1b[", 1
)

SCREENSHOT_OCR = """Settings > Agent & model   Context window 65,536 tokens   Model Gemma-4-E4B-it-GGUF
Chat with GAIA   New chat   Documents (3)   quarterly_report_Q3_FY2026.pdf  9.7 MB
Lemonade Server running on http://localhost:13305  Backend: llama.cpp (Vulkan)  GPU: AMD Radeon 8060S
Thinking... read_file(path="C:\\Users\\demo\\Documents\\Notes2026\\MeetingNotesDecember.txt")
Downloading Qwen3.5-2B-GGUF  1.21 GB / 3.80 GB  32%  ETA 00:01:12
Paired phone  iPhone 16 Pro  Last seen 2 minutes ago   Pairing code 482 913
Error: Lemonade Server not reachable at http://localhost:13305. Run gaia init to install it.
Tool call  run_shell_command  git log --oneline -3   a1b2c3d fix(ui): wrap long model names
Permission  Allow GAIA to read C:\\Users\\demo\\Work\\gaia\\src\\gaia\\llm\\lemonade_client.py?
Memory  Remembered: prefers metric units; works on the Strix Halo dev box
# Basic query
gaia llm What is the capital of France
```bash
gaia chat --ui --ui-port 8080
"""


@pytest.mark.parametrize(
    "name, text",
    [
        ("ci.log", CI_LOG),
        ("ocr.txt", SCREENSHOT_OCR),
        ("both.log", CI_LOG + SCREENSHOT_OCR),
    ],
)
def test_realistic_ci_logs_and_screenshot_text_are_not_refused(
    tmp_path, capsys, name, text
):
    code, err = _scan(capsys, _write(tmp_path, name, text.encode()))
    assert code == 0, err


def test_the_false_positive_corpus_line_by_line(tmp_path, capsys):
    """Each line alone too, so one noisy line can't hide behind another's verdict."""
    for i, line in enumerate((CI_LOG + SCREENSHOT_OCR).splitlines()):
        path = _write(tmp_path, f"line{i}.log", line.encode())
        code, err = _scan(capsys, path)
        assert code == 0, (line, err)


def test_the_corpus_still_catches_a_key_dropped_into_it(tmp_path, capsys):
    key = _random_b62(40, seed=9)
    lines = CI_LOG.splitlines()
    lines.insert(len(lines) // 2, f"2026-12-12T17:05:09.0000000Z connecting {key}")
    code, err = _scan(capsys, _write(tmp_path, "ci.log", "\n".join(lines).encode()))
    assert code == 1 and "random-looking string" in err
