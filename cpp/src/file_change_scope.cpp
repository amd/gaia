// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Apart from file_changes.cpp: every agent links this, and only one that records needs the recorder.

#include "gaia/file_changes.h"

namespace gaia {

namespace {
thread_local TurnRecorder* t_recorder = nullptr;
}

FileChangeScope::FileChangeScope(std::shared_ptr<TurnRecorder> recorder)
    : recorder_(std::move(recorder)), previous_(t_recorder) {
    if (recorder_) t_recorder = recorder_.get();
}

FileChangeScope::~FileChangeScope() { t_recorder = previous_; }

TurnRecorder* FileChangeScope::current() { return t_recorder; }

void noteUntrackedWork(const std::string& kind, const std::string& detail, bool uncertain) {
    if (t_recorder) t_recorder->noteUntracked(kind, detail, uncertain);
}

}  // namespace gaia
