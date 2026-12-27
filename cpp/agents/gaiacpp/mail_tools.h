// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/tool_registry.h>

namespace gaia {

inline bool isMailRead(const std::string& name) {
    return name == "check_mailbox_access" || name == "list_connected_mailboxes" ||
           name == "list_inbox" || name == "search_email" || name == "read_email" ||
           name == "get_thread" || name == "list_mail_folders" || name == "list_waiting_on_you";
}

/// Whether GAIA may read a Google or Microsoft mailbox, from the grants the Connectors settings
/// save (<GAIA_HOME>/connectors/grants.json). Disconnecting an account removes its grant.
bool mailboxConnected();

// The callback supplies the current turn and UI surface, or throws if access was disabled.
std::function<void()> registerMailTools(ToolRegistry& registry, std::function<json()> context);

}  // namespace gaia
