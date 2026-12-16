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

namespace gaia::detail {

/// The text passed the limit given to pdfText.
struct GAIA_API PdfTextTooLong : std::runtime_error {
    PdfTextTooLong() : std::runtime_error("too much text") {}
};

/// The text of every page of the PDF in @p bytes, each page followed by a form feed, laid out
/// line by line as `pdftotext -layout` would. A page with no text layer is an empty page.
/// Throws std::runtime_error naming why the file can't be read (not a PDF, encrypted, ...).
/// Throws PdfTextTooLong once the text passes @p maxBytes.
GAIA_API std::string pdfText(const std::string& bytes, size_t maxBytes);

/// A picture drawn on a PDF page, in a form a vision model takes.
struct PdfImage {
    std::string mime;   // image/jpeg or image/png
    std::string bytes;  // the encoded file
    int width = 0;
    int height = 0;
};

/// What a page shows as pictures. `unreadable` counts pictures stored in a codec this reader
/// has no decoder for (fax, JBIG2, JPEG 2000), and `codec` names the last such one.
struct PdfPageImages {
    std::vector<PdfImage> images;
    int unreadable = 0;
    std::string codec;
};

/// The pictures on the pages numbered in @p pages (0-based), largest first and at most three
/// a page: how a scanned page keeps its content. A JPEG is handed over as it is stored; plain
/// pixel data becomes a PNG, scaled down when it is very large. Pages not asked for come back
/// empty. Throws std::runtime_error when the file itself can't be read.
GAIA_API std::vector<PdfPageImages> pdfPageImages(const std::string& bytes, const std::vector<size_t>& pages);

/// Decompresses a zlib (or raw deflate) stream. Throws std::runtime_error on corrupt data, or
/// when the output would pass @p maxBytes.
GAIA_API std::string inflate(const std::string& data, size_t maxBytes);

/// Decompresses a raw deflate stream, with no zlib header (how a zip stores a part). Throws
/// std::runtime_error on corrupt data, or when the output would pass @p maxBytes.
GAIA_API std::string inflateRaw(const std::string& data, size_t maxBytes);

}  // namespace gaia::detail
