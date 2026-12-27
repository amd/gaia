// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <chrono>
#include <filesystem>
#include <functional>
#include <memory>
#include <string>

#include "gaia/export.h"

namespace gaia::detail {

/// How long a side request waits for a chat's reply before it is given up on.
inline constexpr int kSideWaitLimitSec = 120;

/// More tokens than `text` is likely to be: two bytes each, and one for a digit, which many
/// models count singly. Too high only makes a request wait; too low makes a chat fail.
GAIA_API long long tokensAtMost(const std::string& text);

struct WindowRequest {
    bool chat = false;     ///< The chat's own turn; false for a check, title, summary or helper.
    long long tokens = 0;  ///< Prompt and longest reply together.
    int window = 0;        ///< The window every slot shares.
};

/// One request's place in a window that all of a model's slots share. Two running requests that
/// outgrow it both fail, so a side request runs beside a chat only when both fit at their
/// longest; otherwise it waits for the reply to end. A chat never waits behind a waiting side
/// request, only for one already running that it would not fit beside.
///
/// Each request is an empty file, `<chat|side>-<tokens>-<pid>-<n>`, held under an OS lock while
/// the request runs, so every GAIA process on this PC sees it and a crash frees it.
/// gaia.llm.window_share keeps the same files.
class GAIA_API WindowShare {
public:
    /// Take a place under `folder`, waiting for room. Null when `cancelled` turned true.
    /// @throws WindowBusy when the request has waited `limitSec`
    /// @throws std::runtime_error when the folder can't be used
    static std::unique_ptr<WindowShare> enter(const std::filesystem::path& folder, const WindowRequest& request,
                                              int limitSec, const std::function<bool()>& cancelled = {},
                                              std::chrono::steady_clock::time_point started = std::chrono::steady_clock::now());
    ~WindowShare();
    bool waited() const { return waited_; }
    WindowShare(const WindowShare&) = delete;
    WindowShare& operator=(const WindowShare&) = delete;

private:
    WindowShare(std::filesystem::path file, int fd) : file_(std::move(file)), fd_(fd) {}
    std::filesystem::path file_;
    int fd_;
    bool waited_ = false;
};

/// `<gaia home>/run/window/<port>-<model>`: requests for one model on one server share it.
GAIA_API std::filesystem::path windowShareFolder(const std::string& baseUrl, const std::string& modelId);

}  // namespace gaia::detail
