// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// list_files and get_file_info: the two small file tools skills name that
// file_search doesn't cover. Names, arguments and result fields follow the
// Python agent's tools of the same names.

#pragma once

#include "gaia/tool_registry.h"

namespace gaia {

/// list_files {"path"?: "."} -> {"status", "path", "files", "directories", "total"}.
ToolInfo listFilesTool();

/// get_file_info {"file_path"} -> name, size, extension, modified time and,
/// for a text file, its line count and first 20 lines (through `readFile`,
/// the file_read callback, so the same files are refused).
ToolInfo getFileInfoTool(ToolCallback readFile);

} // namespace gaia
