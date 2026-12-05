// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Environment variables for tests, with the previous value restored however
// the test leaves.

#pragma once

#include <cstdlib>
#include <string>
#include <utility>

#ifdef _WIN32
#include <filesystem>
#endif

namespace testsupport {

/// Set an environment variable, or remove it when `value` is nullptr.
inline void setEnv(const char* name, const char* value) {
#ifdef _WIN32
    _putenv_s(name, value ? value : "");
#else
    if (value) {
        setenv(name, value, 1);  // NOLINT(concurrency-mt-unsafe)
    } else {
        unsetenv(name);  // NOLINT(concurrency-mt-unsafe)
    }
#endif
}

inline void setEnv(const std::string& name, const std::string& value) {
    setEnv(name.c_str(), value.c_str());
}

inline void unsetEnv(const std::string& name) { setEnv(name.c_str(), nullptr); }

#ifdef _WIN32
/// Set a variable from UTF-8 through the wide environment, so a value the
/// active ANSI code page cannot hold survives.
inline void setEnvWide(const wchar_t* name, const std::string& utf8) {
    const std::wstring wide = std::filesystem::u8path(utf8).wstring();
#ifdef _MSC_VER
    _wputenv_s(name, wide.c_str());
#else
    std::wstring assignment(name);
    assignment += L"=";
    assignment += wide;
    _wputenv(assignment.c_str());
#endif
}
#endif

/// The user's home folder, for tests that expand a leading ~.
inline std::string homeDir() {
#ifdef _WIN32
    const char* raw = std::getenv("USERPROFILE");
#else
    const char* raw = std::getenv("HOME");
#endif
    return raw ? raw : "";
}

/// Restores `name` to its value at construction, including unset.
class EnvGuard {
public:
    explicit EnvGuard(std::string name) : name_(std::move(name)) {
        const char* raw = std::getenv(name_.c_str());
        had_ = raw != nullptr;
        if (had_) saved_ = raw;
    }

    ~EnvGuard() {
        if (had_) {
            setEnv(name_, saved_);
        } else {
            unsetEnv(name_);
        }
    }

    EnvGuard(const EnvGuard&) = delete;
    EnvGuard& operator=(const EnvGuard&) = delete;

    void set(const std::string& value) { setEnv(name_, value); }
    void clear() { unsetEnv(name_); }

private:
    std::string name_;
    std::string saved_;
    bool had_ = false;
};

}  // namespace testsupport
