// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A built-in PDF text reader, so document search needs no outside program on a PC without
// poppler. It reads the text layer only: no OCR, no encrypted files.

#pragma once

#include <cstddef>
#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/process.h"

namespace gaia::detail {

/// The text passed the limit given to pdfText.
struct GAIA_API PdfTextTooLong : std::runtime_error {
    PdfTextTooLong() : std::runtime_error("too much text") {}
};

/// The text of every page of the PDF in @p bytes, each page followed by a form feed, laid out
/// line by line as `pdftotext -layout` would. A page with no text layer is an empty page.
/// Throws std::runtime_error naming why the file can't be read (not a PDF, encrypted, ...).
/// Throws PdfTextTooLong once the text passes @p maxBytes.
/// A damaged page also throws, unless @p damaged is given: it then collects the numbers of those
/// pages, each left empty in the text, and only a file with no readable page throws.
/// A page that lost only some of its text keeps the rest and goes in @p partlyRead, or in
/// @p damaged when that is not given.
GAIA_API std::string pdfText(const std::string& bytes, size_t maxBytes, std::vector<int>* damaged = nullptr,
                             std::vector<int>* partlyRead = nullptr);

/// Ascending page numbers as ranges: "3, 5-9".
GAIA_API std::string pageRanges(const std::vector<int>& pages);

/// "page 23 is damaged and couldn't be read, and page 4 is damaged and only partly read", for the
/// pages pdfText reported.
GAIA_API std::string damagedPagesText(const std::vector<int>& pages, const std::vector<int>& partlyRead = {});

/// What every PDF reader says when the file needs a password: ask the user, never guess.
/// It follows a file name, as in "Can't read PDF <path>: it is password-protected. ...".
GAIA_API const char* pdfPasswordProtectedMessage();

inline constexpr int kPdfReaderTimeoutMinutes = 2;

/// Why an external reader failed. The first line is safe to show with the file name.
/// @p program is the reader's full path, named when it crashed; empty for the system's own reader.
GAIA_API std::string pdfReaderError(const std::string& reader, const ProcessResult& result,
                                    const std::string& program = "");

/// Decompresses a zlib (or raw deflate) stream. Throws std::runtime_error on corrupt data, or
/// when the output would pass @p maxBytes.
GAIA_API std::string inflate(const std::string& data, size_t maxBytes);

/// Decompresses a raw deflate stream, with no zlib header (how a zip stores a part). Throws
/// std::runtime_error on corrupt data, or when the output would pass @p maxBytes.
GAIA_API std::string inflateRaw(const std::string& data, size_t maxBytes);

}  // namespace gaia::detail
