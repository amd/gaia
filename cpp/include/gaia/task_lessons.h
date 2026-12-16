// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A turn's failed tool calls, shown with each later failure: the port of gaiapy's TaskLessons.
//
// Each failed call is a lesson (what failed and why, and what later worked for the same
// program), and every later failed result carries the whole list, so the model stops walking
// into the same wall. The lessons come from the agent's own record of what ran, never from what a
// tool returned beyond its error, and last for the turn.

#pragma once

#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

class GAIA_API TaskLessons {
public:
    /// Most lessons kept; the oldest goes first.
    static constexpr std::size_t kMaxLessons = 8;
    /// The note sent with the lessons.
    static const char* const kNote;

    void beginTurn() { lessons_.clear(); }

    /// Notes what the call to `tool` with `args` taught. Returns the lessons to show when it
    /// failed and there is more to say than its own result: a repeat, or another lesson.
    std::optional<std::vector<std::string>> record(const std::string& tool, const json& args, const json& result);

    std::vector<std::string> lines() const;

    /// What a call is counted under: the tool, or for a shell line the program it runs.
    static std::string streakKey(const std::string& tool, const json& args);
    /// Whether `result` is a refused or broken call; a program exiting non-zero is not one.
    static bool failed(const json& result);

private:
    struct Lesson {
        int failures = 0;
        std::string error;
        std::string failedCall;
        std::string worked;
    };
    std::vector<std::pair<std::string, Lesson>> lessons_;  // oldest first
};

/// `result` with the turn's lessons on it, as `task_lessons: {note, lessons}`.
GAIA_API json withTaskLessons(json result, const std::vector<std::string>& lines);

}  // namespace gaia
