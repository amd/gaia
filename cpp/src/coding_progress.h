// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <string>

namespace gaia::detail {

class CodingProgress {
public:
    void stop() { active_ = false; }
    bool active() const { return active_; }

    void read(int step) {
        if (step != lastRead_) ++steps_;
        lastRead_ = step;
    }

    // A batch of lookups is one step. Never interrupt it between a call and its reply.
    std::string notice(bool hasPlan, bool native) {
        if (!active_ || steps_ < 4) return {};
        if (!planned_) {
            planned_ = true;
            if (!hasPlan) {
                std::string plan = "[Coding plan] Locate the cause in the source, make only the requested change, "
                                   "then check the affected behavior against the user's requirements.";
                if (native) plan += " Give the target, change and check in one short sentence with your next tool call.";
                return plan;
            }
        }
        if (steps_ < 10) return {};
        stop();
        return "[First edit] You have spent ten steps reading. If the requested change is clear and allowed, "
               "make the first edit now. Otherwise check only the missing fact or explain what blocks the edit.";
    }

private:
    int lastRead_ = 0;
    int steps_ = 0;
    bool planned_ = false;
    bool active_ = true;
};

}  // namespace gaia::detail
