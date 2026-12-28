// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The one reader for HTML: saved pages, fetched pages and EPUB chapters.
#pragma once

#include <string>

namespace gaia::detail {

/// Readable text of an HTML page: no scripts, styles, comments or attributes, and each
/// table row on one line with its cells apart. @p xhtml honors XML's `<script/>` and CDATA.
/// One pass, so a page of many megabytes, or one that never closes a tag, stays fast.
std::string htmlPageText(const std::string& html, bool xhtml = false);

}  // namespace gaia::detail
