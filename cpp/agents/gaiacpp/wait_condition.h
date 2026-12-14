// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// wait_for_condition: poll a shell command until it exits 0. The native counterpart of the
// Python flagship's tool of the same name: same arguments, limits and result.
// sleep: wait a set time, with the same Stop handling.

#pragma once

#include <functional>

#include <gaia/types.h>

namespace gaia {

/// Limits, as in the Python tool: a wait is capped so it can't become the spinning it replaces.
inline constexpr int kWaitDefaultTimeout = 120;
inline constexpr int kWaitMaxTimeout = 600;
inline constexpr int kWaitDefaultPollInterval = 5;
inline constexpr int kWaitMinPollInterval = 5;
inline constexpr int kWaitMaxPollInterval = 60;
/// One probe is a quick check, not the work.
inline constexpr int kWaitProbeTimeoutSeconds = 30;

/// wait_for_condition, built on `shell` (the agent's bash_execute as registered, so every
/// approval rule, confinement and grant that covers a shell command covers the probes).
/// `cancelled` is polled while waiting so Stop ends the wait within a moment.
ToolInfo waitForConditionTool(const ToolInfo& shell, std::function<bool()> cancelled);

/// Longest sleep, as in the Python tool: a longer wait goes back to the user.
inline constexpr double kSleepMaxSeconds = 300.0;

/// sleep: wait `seconds` (more than 0, at most kSleepMaxSeconds), ending early when
/// `cancelled` turns true. On-demand: the model finds it through search_tools.
ToolInfo sleepTool(std::function<bool()> cancelled);

/// The probe's command as the folder checks must judge it: a relative path in it is read
/// from `working_directory` when one is given, not from the shell's folder.
std::string waitCommandAsRun(const json& args);

}  // namespace gaia
