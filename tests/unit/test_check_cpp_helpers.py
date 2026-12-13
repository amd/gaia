# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for util/check_cpp_helpers.py: copies it must catch, code it must leave."""

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import check_cpp_helpers as chk  # noqa: E402

NAMES = {"GAIA_MODEL_ID", "GAIA_MAX_STEPS"}


def _helpers(src: str) -> list[str]:
    return [f.what for f in chk.scan_helpers("cpp/src/x.cpp", src)]


@pytest.mark.parametrize(
    "src",
    [
        "static std::string lower(std::string s) {\n    return s;\n}\n",
        "std::string programName(std::string word) {\n    return word;\n}\n",
        "inline bool endsWith(const std::string& a, const std::string& b) { return a.size() >= b.size(); }\n",
        "std::vector<std::string> splitLines(const std::string& s)\n{\n    return {};\n}\n",
        "    auto trim = [](std::string s) { return s; };\n",
        "std::string strip(const std::string& s) {\n    return s;\n}\n",
        "std::transform(s.begin(), s.end(), s.begin(), ::tolower);\n",
        "std::transform(\n    name.begin(),\n    name.end(),\n    name.begin(),\n"
        "    [](unsigned char c) { return static_cast<char>(std::tolower(c)); });\n",
        "for (auto& c : out) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));\n",
        "for (char c : s) r.push_back(std::tolower(c));\n",
    ],
)
def test_flags_a_local_copy(src):
    assert _helpers(src), src


@pytest.mark.parametrize(
    "src",
    [
        # One character inside a tokenizer.
        "char c = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));\n",
        # A declaration, and a member that forwards to the shared helper.
        "static std::string toLower(const std::string& s);\n",
        "std::string toLower(const std::string& s) { return detail::lowerAscii(s); }\n",
        "inline std::string trim(std::string_view v) { return gaia::detail::trimAllSpace(v); }\n",
        # Calls and qualified members are not definitions.
        "const std::string t = detail::trim(raw);\n",
        "std::string ToolRegistry::toLower(const std::string& s) { return s; }\n",
        # A name that only starts like a helper.
        "static std::string lowerBound(int x) { return {}; }\n",
        "std::string rstrip(std::string s) {\n    return s;\n}\n",
        "std::string stripUnicode(const std::string& s) {\n    return s;\n}\n",
        # Transform into a different string: not an in-place whole-string lower.
        "std::transform(a.begin(), a.end(), b.begin(), ::tolower);\n",
        "",
    ],
)
def test_leaves_legitimate_code(src):
    assert not _helpers(src), src


def test_flags_a_setting_read_by_name():
    src = 'auto m = getEnvVar("GAIA_MODEL_ID", "");\nauto s = std::getenv("GAIA_MAX_STEPS");\n'
    found = chk.scan_settings("cpp/src/x.cpp", src, NAMES)
    assert [f.line for f in found] == [1, 2]


@pytest.mark.parametrize(
    "read",
    [
        'getEnvVar("GAIA_MODEL_ID")',
        'readEnvVar("GAIA_MODEL_ID", value)',
        'std::getenv("GAIA_MODEL_ID")',
        '_wgetenv(L"GAIA_MODEL_ID")',
        'paths::readEnv("GAIA_MODEL_ID", value)',
        'paths::envValue("GAIA_MODEL_ID")',
        'paths::isSet("GAIA_MODEL_ID")',
    ],
)
def test_every_way_to_read_a_variable_by_name_is_flagged(read):
    src = f"const auto v = {read};\n"
    assert [f.line for f in chk.scan_settings("cpp/src/x.cpp", src, NAMES)] == [1]
    other = src.replace("MODEL_ID", "HOME")
    assert not chk.scan_settings("cpp/src/x.cpp", other, NAMES)


def test_ignores_variables_outside_the_table():
    src = (
        'getEnvVar("HOME", ""); std::getenv("PATH"); getEnvVar("GAIA_MODEL_IDX", "");\n'
    )
    assert not chk.scan_settings("cpp/src/x.cpp", src, NAMES)


def test_setting_names_parses_the_table_and_fails_loudly_when_it_cannot():
    table = '{Setting::ModelId, "GAIA_MODEL_ID", "", false, "Model id"},\n'
    assert chk.setting_names(table) == {"GAIA_MODEL_ID"}
    with pytest.raises(ValueError, match="_TABLE_ROW"):
        chk.setting_names("no table here")


def _tree(tmp_path: Path) -> Path:
    for d in chk.SCAN_DIRS:
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / chk.SETTINGS_HOME).write_text(
        '{Setting::ModelId, "GAIA_MODEL_ID", "", false, "Model id"},\n'
        'std::string setting(Setting s) { return getEnvVar("GAIA_MODEL_ID", ""); }\n',
        encoding="utf-8",
    )
    (tmp_path / chk.HELPERS_HOME).write_text(
        "inline std::string lowerAscii(std::string s) {\n    return s;\n}\n",
        encoding="utf-8",
    )
    return tmp_path


def test_homes_allowlist_and_public_headers_are_exempt(tmp_path, monkeypatch):
    root = _tree(tmp_path)
    monkeypatch.setattr(chk, "ALLOWLIST", {"cpp/src/allowed.cpp"})
    copy = "static std::string trim(std::string s) {\n    return s;\n}\n"
    (root / "cpp/src/allowed.cpp").write_text(
        copy + 'getEnvVar("GAIA_MODEL_ID", "");\n', encoding="utf-8"
    )
    (root / "cpp/include/gaia_pub.h").write_text(
        'inline auto m = getEnvVar("GAIA_MODEL_ID", "");\n', encoding="utf-8"
    )
    assert chk.scan(root) == ([], [])
    assert chk.run_check(root) == 0


def test_a_new_copy_fails_the_check(tmp_path, capsys):
    root = _tree(tmp_path)
    (root / "cpp/agents/gaiacpp/new.cpp").write_text(
        "static std::string trimmed(std::string s) {\n    return s;\n}\n"
        'auto m = getEnvVar("GAIA_MODEL_ID", "");\n',
        encoding="utf-8",
    )
    helpers, settings = chk.scan(root)
    assert [f.path for f in helpers] == ["cpp/agents/gaiacpp/new.cpp"]
    assert [f.line for f in settings] == [4]
    assert chk.run_check(root) == 1
    out = capsys.readouterr().out
    assert "text_util.h" in out and "settings.h" in out


def test_a_missing_scan_dir_fails_loudly(tmp_path):
    root = _tree(tmp_path)
    (root / "cpp/include").rmdir()
    with pytest.raises(FileNotFoundError, match="SCAN_DIRS"):
        chk.scan(root)


def test_the_repo_is_clean():
    helpers, settings = chk.scan()
    assert not helpers, "\n".join(map(str, helpers))
    assert not settings, "\n".join(map(str, settings))


def test_gaiacpp_manifest_carries_the_release_version():
    import yaml

    version_py = (REPO_ROOT / "src/gaia/version.py").read_text(encoding="utf-8")
    manifest = yaml.safe_load(
        (REPO_ROOT / "cpp/agents/gaiacpp/gaia-agent.yaml").read_text(encoding="utf-8")
    )
    assert f'"{manifest["version"]}"' in version_py
    # gaiacpp serves MCP with --mcp, so the manifest must say so.
    assert manifest["interfaces"]["mcp_server"] is True
