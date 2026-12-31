# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The preview service only handles validated, offline app builds."""

import base64
import json
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from gaia import preview_service as preview
from gaia.preview_service import _MAX_ASSET, _ORIGIN, _asset, _chrome, _sheet


@pytest.mark.parametrize(
    "relative",
    (
        "../other.js",
        "%2e%2e/other.js",
        "dist%2f..%2fother.js",
        "C%3a/other.js",
        "foo.html%3astream.js",
        "%5c%5cserver/share.js",
        "NUL.js",
        "nested/.env",
        ".private/key.js",
        "credentials.json",
        "file.exe",
        "notes.txt",
        "bundle.js%00",
        "read%ffme.css",
    ),
)
def test_blocks_non_assets(tmp_path, relative):
    for name in ("credentials.json", "file.exe", "notes.txt"):
        (tmp_path / name).write_text("private")
    with pytest.raises(ValueError):
        _asset(tmp_path, f"{_ORIGIN}/{relative}")


@pytest.mark.parametrize(
    "url",
    (
        "https://preview.invalid.example/app.js",
        "https://user@preview.invalid/app.js",
        "https://preview.invalid:444/app.js",
        "http://localhost/app.js",
        "file:///etc/passwd",
        "data:text/html,hello",
    ),
)
def test_only_exact_preview_origin(tmp_path, url):
    with pytest.raises(ValueError, match="External"):
        _asset(tmp_path, url)


def test_rejects_links_and_oversized_assets(tmp_path):
    entry = tmp_path / "index.html"
    entry.write_text("<p>Hello</p>")
    (tmp_path / "alias.html").hardlink_to(entry)
    with pytest.raises(ValueError, match="hard link"):
        _asset(tmp_path, f"{_ORIGIN}/alias.html")
    with (tmp_path / "big.js").open("wb") as output:
        output.truncate(_MAX_ASSET + 1)
    with pytest.raises(ValueError, match="32 MiB"):
        _asset(tmp_path, f"{_ORIGIN}/big.js")


def test_assets_are_relative_to_the_build(tmp_path):
    root = tmp_path.resolve()
    entry = root / "index.html"
    entry.write_text("ok")
    nested = root / "assets"
    nested.mkdir()
    bundle = nested / "hello world.js"
    bundle.write_text("console.log('ok')")
    assert _asset(root, _ORIGIN + "/")[0] == entry
    path, _, mime = _asset(root, _ORIGIN + "/assets/hello%20world.js?v=2")
    assert path == bundle
    assert mime == "text/javascript"


@pytest.mark.parametrize(
    "bad",
    (
        {"path": "relative.html"},
        {"path": "https://external.invalid"},
        {"path": r"\\untrusted\share\app.html"},
        {"path": None},
        {"script": "1 + 2"},
        {"url": "http://127.0.0.1:443/"},
        {"clicks": "#button"},
        {"clicks": ["Next"], "expect": 2},
        {"clicks": ["Next"], "expect": "Not\none label"},
        {"clicks": ["Next"], "expect": "x" * 201},
        {"expect": "Without actions"},
        {"clicks": ["action"] * 4},
        {"mobile_open": "Menu"},
        {"mobile_open": "Menu", "clicks": ["Done"]},
        {"mobile_open": None, "clicks": ["Done"], "expect": "Saved"},
        {"mobile_open": "   ", "clicks": ["Done"], "expect": "Saved"},
        {"mobile_open": "x" * 201, "clicks": ["Done"], "expect": "Saved"},
        {"mobile_open": "#menu >> text=a", "clicks": ["Done"], "expect": "Saved"},
        {"mobile_open": "Menu", "clicks": ["a", "b", "Done"], "expect": "Saved"},
        {"clicks": [3]},
        {"clicks": ["   "]},
        {"clicks": ["a" * 201]},
        {"clicks": ["ü" * 101]},
        {"clicks": ["#button >> text=private"]},
        {"clicks": ["line\nbreak"]},
    ),
)
def test_rejects_invalid_requests_before_browser_launch(tmp_path, bad):
    with pytest.raises(ValueError):
        preview.verify("verify_app", {"path": str(tmp_path / "index.html"), **bad})


def test_protocol_rejects_unknown_method_and_keeps_serving(tmp_path):
    messages = [
        {"id": 4, "method": "eval", "params": {}},
        {"id": 5, "method": "verify_app", "params": {"path": str(tmp_path / "a.py")}},
    ]
    out = StringIO()
    preview.serve(BytesIO("\n".join(map(json.dumps, messages)).encode()), out)
    first, second = map(json.loads, out.getvalue().splitlines())
    assert first["id"] == 4 and "verify_app" in first["error"]["message"]
    assert second["id"] == 5 and ".html" in second["error"]["message"]


def test_cold_navigation_can_use_spare_launch_time_without_reloading(monkeypatch):
    now = 0.0
    monkeypatch.setattr(preview, "time", SimpleNamespace(monotonic=lambda: now))
    loads = preview._LoadBudget()
    calls = []

    def load(name, seconds, *, timeout):
        nonlocal now
        calls.append((name, timeout))
        now += seconds
        return name

    assert loads.run(load, "launch", 2) == "launch"
    loads.run(load, "desktop", 23)
    now += 4  # Checking the button does not consume the page load allowance.
    loads.run(load, "phone", 7)
    with pytest.raises(RuntimeError, match="out of time"):
        loads.run(load, "extra", 1)
    assert calls == [("launch", 32000), ("desktop", 30000), ("phone", 7000)]


def test_browser_discovery_never_uses_a_project_executable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(preview.sys, "platform", "win32")
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.delenv(key, raising=False)
    Path("chrome.exe").write_bytes(b"not a browser")
    with pytest.raises(RuntimeError, match="Install Chrome"):
        _chrome(SimpleNamespace(executable_path="chrome.exe"))


def test_sheet_is_one_bounded_image_in_desktop_phone_order():
    frames = [
        Image.new("RGB", (1280, 800), "red"),
        Image.new("RGB", (390, 844), "blue"),
    ]
    data = base64.b64decode(_sheet(frames), validate=True)
    with Image.open(BytesIO(data)) as image:
        assert image.format == "JPEG"
        assert image.width * image.height <= 900_000
        assert image.getpixel((80, 80))[0] > 240
        assert image.getpixel((image.width - 80, 80))[2] > 240
