# Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for RAG dependency-import guards.

RAG embeds via Lemonade, so **sentence-transformers is NOT a RAG dependency** and
no GAIA extra installs it. RAG must import and run even when sentence-transformers
is absent or broken.

Regression this file protects against (the EmbeddingGemma embedder switch, #1952):
a broken ``torchcodec``/FFmpeg under sentence-transformers made ``import
sentence_transformers`` raise, which — because the old dependency guard *required*
sentence-transformers — made every RAG indexing call fail with 0 chunks even though
the Lemonade embedder was loaded and ready.

Vector search is plain numpy (``gaia.utils.vector_index``), so faiss is not a
RAG dependency either; pypdf is the one the guard still checks.
"""

import builtins
import importlib

import pytest

# Importing the module must NOT raise even when an optional native dep is broken
# in the environment — that is the regression this guard protects against.
sdk = importlib.import_module("gaia.rag.sdk")


def _bare_sdk():
    """An RAGSDK instance without running __init__ (it only needs the method)."""
    return sdk.RAGSDK.__new__(sdk.RAGSDK)


def test_module_imports_without_optional_deps():
    """The module is importable regardless of optional-dependency health."""
    assert hasattr(sdk, "RAGSDK")


def test_rag_does_not_import_faiss():
    """Search runs on numpy; a faiss import would bring its LGPL/GPL runtimes back."""
    from gaia.utils.vector_index import FlatIndex

    assert not hasattr(sdk, "faiss")
    assert sdk.FlatIndex is FlatIndex


def test_rag_does_not_import_sentence_transformers():
    """RAG must not even import sentence-transformers — it embeds via Lemonade.

    If this fails, someone re-added a sentence-transformers import to the RAG SDK,
    reintroducing a heavy dep (torch/torchcodec) whose broken native libs would
    take down all RAG indexing.
    """
    assert not hasattr(sdk, "SentenceTransformer")


def test_check_dependencies_passes_when_sentence_transformers_is_broken(monkeypatch):
    """A broken/absent sentence-transformers must NOT fail the RAG dependency check.

    This is the core regression: RAG indexing worked in production only because
    sentence-transformers happened to import; on a box with broken torchcodec it
    failed with 0 chunks. RAG does not use sentence-transformers, so the guard must
    never list it — regardless of how broken it is.
    """
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sentence_transformers" or name.startswith("sentence_transformers."):
            raise RuntimeError("Could not load libtorchcodec (FFmpeg not found)")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    try:
        _bare_sdk()._check_dependencies()
    except ImportError as exc:
        # If the check raises at all (e.g. pypdf genuinely missing in this env),
        # it must never be because of sentence-transformers.
        assert "sentence-transformers" not in str(exc).lower()


def test_missing_pypdf_is_named(monkeypatch):
    monkeypatch.setattr(sdk, "PdfReader", None)

    with pytest.raises(ImportError) as excinfo:
        _bare_sdk()._check_dependencies()
    msg = str(excinfo.value)
    assert "pypdf" in msg
    assert "faiss" not in msg


def test_check_dependencies_passes_with_pypdf_present(monkeypatch):
    monkeypatch.setattr(sdk, "PdfReader", object)

    _bare_sdk()._check_dependencies()
