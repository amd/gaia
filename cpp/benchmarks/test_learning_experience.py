# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Guard the new matched Qwen4 evaluations from ambiguous or partial results."""

import json

import pytest
from learning_endurance import CASES, MARKER, payload, sent
from learning_evidence import FIELDS, embed, paired, sample
from learning_projects import INPUTS, STAGES, expected, grade, project_request, scripts
from learning_transforms import MODEL, TASKS, decode, problem


def trial(**kwargs):
    base = dict(
        type="probe",
        task="probe",
        group="reads",
        seed=7,
        arm="cold",
        passed=True,
        steps=1,
        total_tokens=90,
        fresh_tokens=37,
        wall=0.2,
        model_ttft_s=0.09,
        input_sha256="fixed",
    )
    return {**base, **kwargs}


def log(path, *rows):
    meta = dict(type="metadata", model=MODEL, binary_sha256="test", tasks=["probe"])
    path.write_text(
        "\n".join(json.dumps(v) for v in (meta, *rows, dict(type="complete"))),
        encoding="utf8",
    )
    return path


def test_new_tool_clock_preserves_missing_legacy_data(tmp_path):
    file = tmp_path / "report.html"
    tag = '<script type="application/json" id="q4evidence">'
    old = sample(trial())[:-1]
    history = dict(
        fields=FIELDS[:-1],
        old=dict(
            pairs=[["reads", "probe", 1, old, old]], practice=[old], middle={"2": [old]}
        ),
    )
    file.write_text(tag + json.dumps(history) + "</script>", encoding="utf8")
    current = log(
        tmp_path / "fresh",
        trial(first_tool_s=0.02),
        trial(arm="full", first_tool_s=0.001),
    )
    for _ in range(2):
        embed(file, [("new", current)])
        packed = json.loads(
            file.read_text(encoding="utf8").split(tag)[1].split("</script>")[0]
        )
        for r in [
            *packed["old"]["pairs"][0][3:],
            packed["old"]["practice"][0],
            packed["old"]["middle"]["2"][0],
        ]:
            assert r == old + [None]
        assert packed["new"]["pairs"][0][4][FIELDS.index("first_tool_s")] == 0.001
    with pytest.raises(ValueError):
        sample(trial(first_tool_s=-1))


@pytest.mark.parametrize("second", [None, False, 0, -1, 2, 3])
def test_document_grade_requires_readable_matching_evidence_in_both_arms(
    tmp_path, second
):
    task = "as-rag-pdf-injection-audit"
    path = log(
        tmp_path / "receipts",
        trial(),
        trial(arm="full"),
        trial(task=task, indexed_passages=3),
        trial(task=task, arm="full", indexed_passages=second, passed=False),
    )
    lines = path.read_text(encoding="utf8").splitlines()
    lines[0] = json.dumps(
        dict(json.loads(lines[0]), suite="everyday", tasks=["probe", task])
    )
    path.write_text("\n".join(lines), encoding="utf8")
    result = paired(path)
    if second == 3:
        assert len(result["pairs"]) == 2 and "ungraded" not in result
        assert result["pairs"][1][4][0] == 0
    else:
        assert [p[1] for p in result["pairs"]] == ["probe"]
        assert result["ungraded"] == [[task, 7, "missing or unequal indexed passages"]]


def test_offline_page_preserves_misses_and_excludes_user_content(tmp_path):
    html = tmp_path / "page"
    html.write_text(
        '<script type="application/json" id="q4evidence">{}</script>', encoding="utf8"
    )
    source = log(
        tmp_path / "receipts",
        trial(question="PRIVATE"),
        trial(arm="full", passed=False, answer="SECRET"),
    )
    embed(html, [("advanced", source)])
    data = html.read_text(encoding="utf8")
    assert "PRIVATE" not in data and "SECRET" not in data
    assert paired(source)["pairs"][0][4][FIELDS.index("passed")] == 0


@pytest.mark.parametrize(
    "updates",
    [
        {"arm": "cold"},
        {"input_sha256": "other"},
        {"seed": 8},
        {"steps": 0},
        {"infrastructure_failure": True},
        {"fresh_tokens": 300},
        {"wall": float("nan")},
        {"group": "different"},
        {"passed": None},
    ],
)
def test_cannot_silently_drop_incomplete_or_unmatched_pairs(tmp_path, updates):
    with pytest.raises(ValueError):
        paired(log(tmp_path / "receipts", trial(), trial(**{"arm": "full", **updates})))


def test_no_fake_model_time_for_local_reuse():
    row = trial(steps=0, total_tokens=0, fresh_tokens=0, routine={"local": True})
    with pytest.raises(ValueError):
        sample(row)
    assert sample(dict(row, model_ttft_s=None))[FIELDS.index("model_ttft_s")] is None


@pytest.mark.parametrize("task", TASKS)
def test_tool_tasks_are_reproducible_but_change_inputs(task):
    inputs = []
    expected = []
    for i in range(10):
        text, target = problem(task, 31257, i)
        assert (text, target) == problem(task, 31257, i)
        assert decode(json.dumps(target)) == target
        inputs.append(text)
        expected.append(json.dumps(target, sort_keys=True))
    assert len(set(inputs)) == 10
    assert len(set(expected)) > 1


def test_volume_fixture_marks_leaks_and_distinguishes_conflicting_hints():
    assert "DECOY" in payload(0, 2)[0]
    assert payload(0, 2) != payload(1, 2)
    assert sent([dict(content=MARKER)]) == "leaked"
    assert (
        sent(
            [
                dict(
                    content="Use pytest for Python tests. Use Python's unittest for tests."
                )
            ]
        )
        == "conflict"
    )
    assert len({row[0] for row in CASES}) == len(CASES)
    assert any(row[0] == "private" for row in CASES)


def test_three_arms_keep_the_file_history_fixed(tmp_path):
    path = tmp_path / "rows"

    def make(files):
        meta = dict(
            type="metadata",
            model=MODEL,
            binary_sha256="test",
            tasks=["probe"],
            arms=["cold", "files", "full"],
        )
        observations = [
            trial(),
            trial(arm="files", passed=False, scripts_sha256=files),
            trial(arm="full", scripts_sha256="matching"),
        ]
        path.write_text(
            "\n".join(
                json.dumps(r) for r in [meta, *observations, dict(type="complete")]
            ),
            encoding="utf8",
        )

    make("matching")
    assert paired(path)["pairs"][0][3][FIELDS.index("passed")] == 1
    assert paired(path, "files")["pairs"][0][3][FIELDS.index("passed")] == 0
    make("different")
    with pytest.raises(ValueError, match="scripts differ"):
        paired(path)


def test_project_uses_fresh_answers_and_only_carries_python_sources(tmp_path):
    payload = tmp_path / "result.json"
    target = {"east": [1, 0]}
    assert grade(tmp_path, target) == "missing"
    for text, label in [
        ('{"east":[1,0]}', "pass"),
        ('{"east":[true,0]}', "format"),
        ('{"east":[1,0],"east":[1,0]}', "invalid"),
        ('{"east":[1,1]}', "counts"),
    ]:
        payload.write_text(text, encoding="utf8")
        assert grade(tmp_path, target) == label
    (tmp_path / "report.py").write_bytes(b"print(1)")
    (tmp_path / "extra.py").write_bytes(b"x" * 65537)
    assert scripts(tmp_path) == {"report.py": b"print(1)"}


def test_city_delays_use_last_record_and_keep_negatives_distinct(tmp_path):
    (tmp_path / "nyc311.csv").write_text(
        "unique_key,agency,created_date,closed_date\n"
        "1,R,2025-01-01T12:00:00,\n1,R,2025-01-01T00:00:00,2025-01-01T12:00:00\n"
        "2,R,2025-01-01T13:00:00,2025-01-01T12:00:00\n3,R,,\n"
        "4,R,2025-01-01T00:00:00,2025-01-01T12:00:01\n",
        encoding="utf8",
    )
    assert expected(tmp_path, "service", 0)[1] == {"R": [4, 1, 1, 1]}


def test_public_projects_change_requirements_without_changing_source_names():
    for group, names in INPUTS.items():
        prompts = {project_request(group, i)[0] for i in range(len(STAGES))}
        assert len(prompts) == len(STAGES)
        assert all(name in prompt for name in names for prompt in prompts)
