// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/memory_store.h>

namespace gaia {

// The templates below belong to the application. A preference changes how an
// authorized task is approached. It can never authorize another task or tool.
struct UserPractice {
    static std::string codingTask(const std::string& request);
    static std::string codingSubject(const std::string& request);
    static std::vector<UserSignal> extract(const std::string& request);
    static std::vector<UserSignal> withdraw(const std::string& request, const std::vector<UserSignal>& history,
                                            const std::vector<std::string>& pending = {});
    static std::string context(const std::string& request, const std::vector<UserSignal>& newestFirst,
                               bool inspect = false);
    static bool reviewStored(UserSignal& saved, const std::string& source);
    static bool inspecting(const std::string& request);
};

}  // namespace gaia
