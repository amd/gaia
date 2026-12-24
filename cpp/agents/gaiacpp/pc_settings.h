// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The `section` argument of get_system_info: this PC's settings and its installed programs, read-only.

#pragma once

#include <gaia/types.h>

namespace gaia {

/// A fixed list of settings (system version, displays, dark mode, power plan, default browser, time
/// zone, language, network type, Wi-Fi, Bluetooth). Never a network's name, a serial number or an
/// account. "note" names what this machine did not report.
json pcSettings();

/// The names of the installed programs, sorted; "more" counts those left out.
json installedPrograms();

/// get_system_info with an optional `section` that answers from the two above.
ToolInfo withPcSettings(ToolInfo systemInfo);

}  // namespace gaia
