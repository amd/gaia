# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The document formats GAIA reads, and those it cannot and what to convert them to."""

#: Plain-text documents, read as text.
TEXT_DOCUMENT_EXTENSIONS = frozenset(
    {".txt", ".md", ".mdx", ".markdown", ".rst", ".log"}
)

#: Source, markup and config files, read as text for Q&A.
CODE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyw",
        ".java",
        ".cpp",
        ".cc",
        ".cxx",
        ".hpp",
        ".h",
        ".c",
        ".cs",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".swift",
        ".kt",
        ".kts",
        ".scala",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
        ".vue",
        ".svelte",
        ".astro",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".styl",
        ".stylus",
        ".html",
        ".htm",
        ".svg",
        ".sh",
        ".bash",
        ".bat",
        ".ps1",
        ".r",
        ".sql",
        ".yaml",
        ".yml",
        ".xml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".env",
        ".properties",
        ".gradle",
        ".cmake",
        ".mk",
        ".make",
    }
)

#: ``name = value`` settings files, which often hold passwords and keys.
SETTINGS_EXTENSIONS = frozenset(
    {".conf", ".properties", ".ini", ".cfg", ".env", ".toml", ".yaml", ".yml"}
)

#: Formats with a dedicated extractor (PDF, Office, CSV/TSV, JSON, EPUB).
STRUCTURED_DOCUMENT_EXTENSIONS = frozenset(
    {".pdf", ".pptx", ".docx", ".xlsx", ".csv", ".tsv", ".json", ".epub"}
)

#: What a folder walk indexes. Images need the vision model, and *.env files
#: hold secrets, so both are indexed only when picked one at a time.
FOLDER_INDEX_EXTENSIONS = (
    STRUCTURED_DOCUMENT_EXTENSIONS | TEXT_DOCUMENT_EXTENSIONS | CODE_EXTENSIONS
) - {".env"}

_LEGACY_OFFICE = "a legacy binary Office format"
_OPEN_DOCUMENT = "an OpenDocument format"

#: Extension -> (what it is, the format to re-save it as).
UNSUPPORTED_DOCUMENTS = {
    ".doc": (_LEGACY_OFFICE, ".docx"),
    ".ppt": (_LEGACY_OFFICE, ".pptx"),
    ".xls": (_LEGACY_OFFICE, ".xlsx"),
    ".odt": (_OPEN_DOCUMENT, ".docx"),
    ".odp": (_OPEN_DOCUMENT, ".pptx"),
    ".ods": (_OPEN_DOCUMENT, ".xlsx"),
}


def unsupported_document_message(path: str, ext: str) -> str:
    """Why *path* cannot be read and how to convert it; *ext* must be unsupported."""
    kind, modern = UNSUPPORTED_DOCUMENTS[ext]
    return (
        f"GAIA cannot read {ext} files: {path} is {kind}. Re-save it as "
        f"{modern} or PDF, then index or read that copy."
    )
