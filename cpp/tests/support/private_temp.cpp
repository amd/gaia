// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Gives each test process, and every gaiacpp it starts, a temp folder of its own.
// Tests kill the agents they start, and a killed agent leaves its scratch folder.

#include <gtest/gtest.h>

#include <filesystem>
#include <memory>
#include <random>
#include <string>
#include <system_error>
#include <vector>

#include "env.h"

namespace {

namespace fs = std::filesystem;

class PrivateTemp : public ::testing::Environment {
public:
    void SetUp() override {
        std::error_code ec;
        const fs::path systemTemp = fs::temp_directory_path(ec);
        // Short: tests put deep trees in it, and Windows limits a path to 260 characters.
        folder_ = systemTemp / ("gaiat" + std::to_string(std::random_device{}()));
        if (ec || !fs::create_directory(folder_, ec)) {
            folder_.clear();
            FAIL() << "no temp folder for this test process in " << systemTemp << ": " << ec.message();
        }
        for (const char* name : {"TEMP", "TMP", "TMPDIR"}) {
            saved_.push_back(std::make_unique<testsupport::EnvGuard>(name));
            testsupport::setEnv(name, folder_.string());
        }
    }

    void TearDown() override {
        saved_.clear();
        std::error_code ec;
        if (!folder_.empty()) fs::remove_all(folder_, ec);
    }

private:
    fs::path folder_;
    std::vector<std::unique_ptr<testsupport::EnvGuard>> saved_;
};

[[maybe_unused]] const auto* const kPrivateTemp = ::testing::AddGlobalTestEnvironment(new PrivateTemp);

}  // namespace
