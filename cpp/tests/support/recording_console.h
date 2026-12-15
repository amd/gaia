// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A silent console that keeps what an agent says on the side: its warnings and
// its info and tool-progress lines. Safe to print to from any thread.

#pragma once

#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include <gaia/agent.h>
#include <gaia/console.h>

namespace bench {

class RecordingConsole : public gaia::SilentConsole {
public:
    /// Make one the output handler of `agent`. The agent owns it; the pointer is for reading.
    static RecordingConsole* attach(gaia::Agent& agent) {
        auto console = std::make_unique<RecordingConsole>();
        RecordingConsole* seen = console.get();
        agent.setOutputHandler(std::move(console));
        return seen;
    }

    void printWarning(const std::string& message) override {
        std::lock_guard<std::mutex> lock(mu_);
        warnings_.push_back(message);
    }
    void printInfo(const std::string& message) override {
        std::lock_guard<std::mutex> lock(mu_);
        infos_.push_back(message);
    }
    void printToolProgress(const std::string& phase, const std::string& message) override {
        std::lock_guard<std::mutex> lock(mu_);
        progress_.push_back(phase + "|" + message);
    }

    std::vector<std::string> warnings() const {
        std::lock_guard<std::mutex> lock(mu_);
        return warnings_;
    }
    std::vector<std::string> infos() const {
        std::lock_guard<std::mutex> lock(mu_);
        return infos_;
    }
    /// Each tool-progress line as "phase|message".
    std::vector<std::string> progress() const {
        std::lock_guard<std::mutex> lock(mu_);
        return progress_;
    }

private:
    mutable std::mutex mu_;
    std::vector<std::string> warnings_;
    std::vector<std::string> infos_;
    std::vector<std::string> progress_;
};

}  // namespace bench
