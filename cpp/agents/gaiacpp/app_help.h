// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// app_help: the native counterpart of the Python flagship's tool of the same name
// (src/gaia/agents/tools/app_help_tools.py). Answers questions about the GAIA app
// from its own guides, compiled in, and in the Agent UI names the controls and
// Settings buttons the chat may show. It changes nothing.

#pragma once

#include <functional>
#include <string>

#include <gaia/types.h>

namespace gaia {

/// The result of app_help for `topic` (the tool's argument, any JSON value) on
/// `surface`: "agent_ui" and "tui" search their own guide, anything else both.
/// Same shape as the Python tool: {status, sections[{app, title, where, text}],
/// note}, plus "app_card" on the Agent UI when there is a control or place to show.
json appHelp(const json& topic, const std::string& surface);

/// The app_help tool. `surface` is read at call time.
ToolInfo appHelpTool(std::function<std::string()> surface);

}  // namespace gaia
