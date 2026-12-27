// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "gaia/types.h"

namespace gaia::detail {

// The registry checks a copy of the request. Keep their identities together only
// for the synchronous callback, so private per-call state never follows a nested
// request with identical arguments. Both users of this scope live in gaia_core.
class ToolInvocation {
public:
    ToolInvocation(const json& request, const json& checked)
        : request_(request), checked_(checked), previous_(current_) { current_ = this; }
    ~ToolInvocation() { current_ = previous_; }
    ToolInvocation(const ToolInvocation&) = delete;
    ToolInvocation& operator=(const ToolInvocation&) = delete;

    static bool requested(const json& input) { return current_ && &current_->request_ == &input; }
    static bool checked(const json& args) { return current_ && &current_->checked_ == &args; }

private:
    const json& request_;
    const json& checked_;
    const ToolInvocation* previous_;
    inline static thread_local const ToolInvocation* current_ = nullptr;
};

}  // namespace gaia::detail
