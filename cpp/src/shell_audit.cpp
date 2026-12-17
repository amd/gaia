// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/shell_audit.h"

#include <chrono>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <mutex>
#include <stdexcept>
#include <system_error>
#include <utility>

#include "gaia/secrets.h"
#include "gaia/security.h"
#include "gaia/types.h"

namespace gaia {

namespace {

namespace fs = std::filesystem;

// Python's logging %(asctime)s: local time, "2026-01-31 14:03:22,123".
std::string auditTime() {
    const auto now = std::chrono::system_clock::now();
    const std::time_t seconds = std::chrono::system_clock::to_time_t(now);
    const auto millis =
        std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()).count() % 1000;
    std::tm local{};
#ifdef _WIN32
    localtime_s(&local, &seconds);
#else
    localtime_r(&seconds, &local);
#endif
    char stamp[32];
    std::strftime(stamp, sizeof(stamp), "%Y-%m-%d %H:%M:%S", &local);
    char out[40];
    std::snprintf(out, sizeof(out), "%s,%03d", stamp, static_cast<int>(millis));
    return out;
}

std::runtime_error cannotRecord(const std::string& path, const std::string& why) {
    return std::runtime_error("Not run: Full access records every shell command in " + path +
                              ", and that file could not be written (" + why +
                              "). Make that folder writable, or set GAIA_HOME to a folder that is.");
}

}  // namespace

std::string shellAuditLogPath() {
    const std::string home = gaiaHome();
    if (home.empty()) {
        throw std::runtime_error("Not run: Full access records every shell command in "
                                 "<GAIA home>/cache/file_audit.log, and no home folder was found. "
                                 "Set GAIA_HOME to a folder GAIA can write to.");
    }
    return (fs::u8path(home) / "cache" / "file_audit.log").u8string();
}

void auditShellCommand(const std::string& command, const std::string& cwd, const std::string& mode) {
    static std::mutex writing;
    const std::string path = shellAuditLogPath();
    const std::string line = auditTime() + " | INFO | SHELL | " + mode + " | cwd=" + cwd + " | " +
                             redactCredentials(command) + " | segments=[]\n";
    std::lock_guard<std::mutex> lock(writing);
    std::error_code ec;
    fs::create_directories(fs::u8path(path).parent_path(), ec);
    if (ec) throw cannotRecord(path, ec.message());
    std::ofstream out(fs::u8path(path), std::ios::app);
    if (!out) throw cannotRecord(path, "it could not be opened");
    out << line;
    out.flush();
    if (!out) throw cannotRecord(path, "the write failed");
}

ToolRunObserver shellAuditObserver(std::function<bool()> fullAccess, std::function<std::string()> cwd) {
    return [fullAccess = std::move(fullAccess), cwd = std::move(cwd)](const ToolInfo& tool, const json& args) {
        if (!isShellTool(tool.name) || !fullAccess()) return;
        if (!args.is_object() || !args.contains("command") || !args["command"].is_string()) return;
        try {
            auditShellCommand(args["command"].get<std::string>(), cwd());
        } catch (const std::exception& e) {
            std::cerr << "gaia: " << e.what() << std::endl;
            throw;
        }
    };
}

}  // namespace gaia
