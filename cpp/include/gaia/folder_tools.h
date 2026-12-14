// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Tools that look at folders without reading file contents: list one folder,
// draw a folder tree, and describe one file or folder.

#pragma once

#include "gaia/export.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

/// Read-only folder tools. Each takes `path` and reads names, sizes and dates only,
/// so a host confines them with Workspace::confineRead on {"path"}.
class GAIA_API FolderTools {
public:
    /// Most entries one tree may draw; the rest are counted, not shown.
    static constexpr int kTreeMaxEntries = 400;
    /// Most entries a folder's totals are added up over before it says they are partial.
    static constexpr int kInfoMaxEntries = 20000;

    static void registerAll(ToolRegistry& registry);

    /// browse_directory: one folder's entries, folders first.
    /// Returns {"path", "items": [{"name", "type": "folder"|"file", "size"?, "modified"}],
    ///          "total", "folders", "files"}.
    static ToolInfo browseDirectory();

    /// tree: a folder drawn as text, to `max_depth` levels. Folder links are named, never entered.
    /// Returns {"path", "tree", "folders", "files", "truncated"}.
    static ToolInfo tree();

    /// file_info: size, date and kind of one file (line count for text, width and height for
    /// PNG, GIF and JPEG), or a folder's entry count, total size and commonest extensions.
    static ToolInfo fileInfo();
};

} // namespace gaia
