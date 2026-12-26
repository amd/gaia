# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import io
import struct

import pytest

from ._scripts import load

# A ChatML-style template: the generation prompt is exactly what an assistant turn opens with.
GOOD = (
    "{% for m in messages %}<|im_start|>{{ m.role }}\n{{ m.content }}<|im_end|>\n{% endfor %}"
    "{% if add_generation_prompt %}<|im_start|>assistant\n{% endif %}"
)
# Renders the last message differently from history, so the prompt is not a prefix.
BAD = (
    "{% for m in messages %}{% if loop.last and m.role == 'assistant' %}[A]{{ m.content }}"
    "{% else %}<{{ m.role }}>{{ m.content }}{% endif %}{% endfor %}"
    "{% if add_generation_prompt %}<assistant>{% endif %}"
)


def _row(**over):
    row = {
        "messages": [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ],
        "tools": [],
        "enable_thinking": False,
        "scenario": "sc",
        "turn": 1,
    }
    row.update(over)
    return row


def test_check_rows_passes_a_prefix_consistent_template(capsys):
    pytest.importorskip("jinja2")
    ct = load("record/check_template.py")
    assert ct.check_rows(ct.make_template(GOOD), [_row(), _row()])[:2] == (2, 0)
    assert "ok sc t1" in capsys.readouterr().out


def test_check_rows_reports_a_mismatch(capsys):
    pytest.importorskip("jinja2")
    ct = load("record/check_template.py")
    n, bad, _ = ct.check_rows(ct.make_template(BAD), [_row()])
    assert (n, bad) == (1, 1)
    assert "MISMATCH sc t1" in capsys.readouterr().out


def test_first_difference():
    ct = load("record/check_template.py")
    assert ct.first_difference("abcd", "abXd") == 2
    assert ct.first_difference("ab", "abc") == 2


def _gguf(kvs):
    """A GGUF header with the given (key, type, payload bytes) metadata and no tensors."""
    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(kvs))
    for key, typ, payload in kvs:
        k = key.encode()
        out += struct.pack("<Q", len(k)) + k + struct.pack("<I", typ) + payload
    return out


def _str(s):
    b = s.encode()
    return struct.pack("<Q", len(b)) + b


def test_gguf_template_skips_other_metadata_and_reads_the_template():
    gt = load("record/gguf_template.py")
    blob = _gguf(
        [
            ("general.architecture", 8, _str("qwen35")),
            ("qwen35.context_length", 4, struct.pack("<I", 262144)),
            (
                "tokenizer.ggml.scores",
                9,
                struct.pack("<IQ", 6, 2) + struct.pack("<ff", 0, 1),
            ),
            (
                "tokenizer.ggml.tokens",
                9,
                struct.pack("<IQ", 8, 2) + _str("a") + _str("bc"),
            ),
            ("tokenizer.chat_template", 8, _str("{{ messages }}")),
        ]
    )
    assert gt.chat_template(io.BytesIO(blob)) == "{{ messages }}"


def test_gguf_template_errors_without_a_template_or_magic():
    gt = load("record/gguf_template.py")
    with pytest.raises(ValueError, match="no tokenizer.chat_template"):
        gt.chat_template(io.BytesIO(_gguf([("general.name", 8, _str("x"))])))
    with pytest.raises(ValueError, match="not a GGUF"):
        gt.chat_template(io.BytesIO(b"NOPE" + b"\0" * 20))
