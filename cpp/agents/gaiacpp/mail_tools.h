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

/// Check only the saved grant when choosing tools. The mail service verifies actual access.
bool hasInboxReadGrant();

struct MailTools {
    std::function<void()> clear;
    std::function<bool()> readable;
};

// The callback supplies the current turn and UI surface, or throws if access was disabled.
MailTools registerMailTools(ToolRegistry& registry, std::function<json()> context);

}  // namespace gaia
