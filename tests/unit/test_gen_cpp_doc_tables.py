# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The C++ docs' generated tables match the code, and the generator can't be fooled."""

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import gen_cpp_doc_tables as gen  # noqa: E402  pylint: disable=wrong-import-position


def test_committed_tables_match_the_code():
    stale = gen.stale_docs()
    assert not stale, (
        f"C++ docs tables are out of date in {sorted(stale)}. "
        f"Run `{gen.FIX_COMMAND}` and commit the result."
    )


def test_the_headless_reasoning_budget_is_read_from_the_code(tmp_path):
    main = "cpp/agents/gaiacpp/main.cpp"
    root = _tree(tmp_path, {main: 'if (print) merged["reasoningBudget"] = 4321;'})
    assert gen.headless_reasoning_budget(root) == 4321
    _tree(tmp_path, {main: "// moved"})
    with pytest.raises(gen.TableError, match="reasoning budget"):
        gen.headless_reasoning_budget(root)


def test_check_names_the_command_to_run(monkeypatch, capsys):
    monkeypatch.setattr(gen, "stale_docs", lambda: {"cpp/README.md": "x"})
    assert gen.run_check() == 1
    out = capsys.readouterr().out
    assert "cpp/README.md" in out
    assert gen.FIX_COMMAND in out


def _tree(tmp_path, files):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _all_known_vars():
    return "\n".join(f'getEnvVar("{name}");' for name in gen.ENV_VARS)


def test_finds_a_variable_whatever_the_call_shape(tmp_path):
    root = _tree(
        tmp_path,
        {
            "cpp/src/names.cpp": 'const Name kNames[] = {{"GAIA_A_TABLE_ENTRY", 1}};',
            "cpp/agents/gaiacpp/x.h": 'constexpr const char* kVar = "LEMONADE_SOMETHING";',
            "cpp/src/plain.cpp": 'std::getenv("GAIACPP_OTHER");',
        },
    )
    found = gen.scan_env_vars(root)
    assert found == {
        "GAIACPP_OTHER": ["library"],
        "GAIA_A_TABLE_ENTRY": ["library"],
        "LEMONADE_SOMETHING": ["gaiacpp"],
    }


def test_a_settings_table_read_is_credited_where_its_id_is_used(tmp_path):
    root = _tree(
        tmp_path,
        {
            gen.SETTINGS_TABLE: (
                '{Setting::TurnLog, "GAIA_TURN_LOG", "", false, "x"},\n'
                '{Setting::ModelId, "GAIA_MODEL_ID", "", false, "x"},\n'
                '{Setting::Unused, "GAIA_UNUSED", "", false, "x"},\n'
            ),
            "cpp/agents/gaiacpp/main.cpp": "auto p = startupEnv()[gaia::Setting::TurnLog];",
            "cpp/src/agent.cpp": "auto m = setting(Setting::ModelId);",
            "cpp/examples/e.cpp": "auto m = gaia::setting(gaia::Setting::ModelId);",
            "cpp/src/other.cpp": "auto x = Setting::NotInTheTable;",
        },
    )
    assert gen.scan_env_vars(root) == {
        "GAIA_MODEL_ID": ["library", "examples"],
        "GAIA_TURN_LOG": ["gaiacpp"],
    }


def test_a_settings_table_the_generator_cannot_read_fails(tmp_path):
    root = _tree(tmp_path, {gen.SETTINGS_TABLE: "constexpr int kNothing = 0;"})
    with pytest.raises(gen.TableError, match="SETTING_ROW"):
        gen.scan_env_vars(root)


def test_ignores_tests_benchmarks_and_text_that_is_not_a_literal(tmp_path):
    root = _tree(
        tmp_path,
        {
            "cpp/tests/test_x.cpp": 'setenv("GAIA_ONLY_IN_TESTS", "1", 1);',
            "cpp/benchmarks/b.cpp": 'unsetenv("GAIA_ONLY_IN_BENCH");',
            "cpp/src/a.cpp": '// GAIA_IN_A_COMMENT\nauto s = "set GAIA_IN_PROSE first";',
            "cpp/src/b.txt": '"GAIA_NOT_A_SOURCE_FILE"',
        },
    )
    assert not gen.scan_env_vars(root)


def test_a_new_variable_fails_until_it_is_described(tmp_path):
    root = _tree(
        tmp_path,
        {"cpp/src/a.cpp": _all_known_vars() + '\ngetEnvVar("GAIA_BRAND_NEW");'},
    )
    with pytest.raises(gen.TableError, match="GAIA_BRAND_NEW.*ENV_VARS"):
        gen.env_table(gen.scan_env_vars(root))


def test_a_removed_variable_fails_until_its_entry_goes(tmp_path):
    known = [n for n in gen.ENV_VARS if n != "GAIA_HUB_URL"]
    root = _tree(
        tmp_path,
        {"cpp/src/a.cpp": "\n".join(f'getEnvVar("{n}");' for n in known)},
    )
    with pytest.raises(
        gen.TableError, match="no longer in the C\\+\\+ code: GAIA_HUB_URL"
    ):
        gen.env_table(gen.scan_env_vars(root))


def test_deprecated_names_say_what_replaced_them():
    table = gen.env_table(gen.scan_env_vars())
    for name, var in gen.ENV_VARS.items():
        if var.replaced_by:
            row = next(r for r in table.splitlines() if r.startswith(f"| `{name}` |"))
            assert f"**Deprecated:** the old name of `{var.replaced_by}`" in row
            assert var.replaced_by in gen.ENV_VARS


def test_every_table_row_has_four_cells():
    for row in gen.env_table(gen.scan_env_vars()).splitlines():
        cells = row.replace("\\|", "").strip("|").split("|")
        assert len(cells) == 4, row


def test_header_summary_skips_the_license_and_stops_at_the_first_sentence(tmp_path):
    header = tmp_path / "x.h"
    header.write_text(
        "// Copyright(C) 2026 AMD\n// SPDX-License-Identifier: MIT\n\n"
        "// Widget store for <T> and {things} | pipes. More detail here.\n"
        "// Still more.\n#pragma once\n",
        encoding="utf-8",
    )
    assert gen.header_summary(header) == (
        "Widget store for &lt;T&gt; and \\{things\\} \\| pipes"
    )


def test_header_summary_escapes_only_pipes_inside_code(tmp_path):
    header = tmp_path / "x.h"
    header.write_text("// Reads `{a|b}` files.\n#pragma once\n", encoding="utf-8")
    assert gen.header_summary(header) == "Reads `{a\\|b}` files"


def test_a_header_without_an_opening_comment_fails(tmp_path):
    header = tmp_path / "bare.h"
    header.write_text("// Copyright(C) 2026 AMD\n\n#pragma once\n", encoding="utf-8")
    with pytest.raises(gen.TableError, match="no opening comment"):
        gen.header_summary(header)


def test_a_header_override_for_a_deleted_header_fails(tmp_path):
    for name in gen.STABLE_HEADERS:
        (tmp_path / name).write_text("// A header.\n", encoding="utf-8")
    with pytest.raises(gen.TableError, match="HEADER_SUMMARIES"):
        gen.header_table(tmp_path)


def test_render_refuses_a_doc_without_its_markers():
    with pytest.raises(gen.TableError, match="exactly one"):
        gen.render(
            "no markers here", "cpp/README.md", {"cpp-env-vars": "", "cpp-headers": ""}
        )


def test_render_refuses_a_doc_with_two_copies_of_a_block():
    begin, end = gen._markers("cpp-headers", "docs/cpp/integration.mdx")
    block = f"{begin}\nold\n{end}\n"
    with pytest.raises(gen.TableError, match="exactly one"):
        gen.render(block * 2, "docs/cpp/integration.mdx", {"cpp-headers": "new"})


def test_render_replaces_only_the_block_and_is_idempotent():
    begin, end = gen._markers("cpp-headers", "docs/cpp/integration.mdx")
    doc = f"before\n{begin}\nold\n{end}\nafter\n"
    once = gen.render(doc, "docs/cpp/integration.mdx", {"cpp-headers": "new \\1 row"})
    assert once == f"before\n{begin}\nnew \\1 row\n{end}\nafter\n"
    assert (
        gen.render(once, "docs/cpp/integration.mdx", {"cpp-headers": "new \\1 row"})
        == once
    )


def test_mdx_markers_are_mdx_comments():
    begin, end = gen._markers("cpp-env-vars", "docs/cpp/gaiacpp-reference.mdx")
    assert begin.startswith("{/*") and begin.endswith("*/}")
    assert end.startswith("{/*") and end.endswith("*/}")
