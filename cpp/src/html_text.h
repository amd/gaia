// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The one reader for HTML: saved pages, fetched pages and EPUB chapters.
#pragma once

#include <string>

#include "gaia/export.h"

namespace gaia::detail {

/// Readable text of an HTML page. Ordinary table rows stay together and preformatted
/// cells keep their line breaks. @p xhtml honors XML's `<script/>` and CDATA.
/// Saved documents request @p title separately so it never counts as readable body text.
GAIA_API std::string htmlPageText(const std::string& html, bool xhtml = false, std::string* title = nullptr);

}  // namespace gaia::detail
