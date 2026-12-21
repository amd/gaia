// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Environment variables for tests, with the previous value restored however
// the test leaves.

#pragma once

#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <random>
#include <string>
#include <system_error>
#include <utility>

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
/// Set a wide variable from a wide value.
inline void setEnvWideValue(const wchar_t* name, const std::wstring& wide) {
#ifdef _MSC_VER
    _wputenv_s(name, wide.c_str());
#else
    std::wstring assignment(name);
    assignment += L"=";
    assignment += wide;
    _wputenv(assignment.c_str());
#endif
}

/// Remove a variable from the wide environment.
inline void unsetEnvWide(const wchar_t* name) { setEnvWideValue(name, L""); }

/// Set a variable from UTF-8 through the wide environment, so a value the
/// active ANSI code page cannot hold survives.
inline void setEnvWide(const wchar_t* name, const std::string& utf8) {
    setEnvWideValue(name, std::filesystem::u8path(utf8).wstring());
}
#endif

/// The user's home folder, for tests that expand a leading ~.
inline std::string homeDir() {
#ifdef _WIN32
    const wchar_t* raw = _wgetenv(L"USERPROFILE");
    return raw ? std::filesystem::path(raw).u8string() : "";
#else
    const char* raw = std::getenv("HOME");
    return raw ? raw : "";
#endif
}

/// Restores `name` to its value at construction, including unset. On Windows
/// both the save and the restore use the wide environment, so an original
/// value the ANSI code page cannot hold survives the test.
class EnvGuard {
public:
    explicit EnvGuard(std::string name) : name_(std::move(name)) {
#ifdef _WIN32
        wideName_ = std::filesystem::u8path(name_).wstring();
        const wchar_t* raw = _wgetenv(wideName_.c_str());
        had_ = raw != nullptr;
        if (had_) savedWide_ = raw;
#else
        const char* raw = std::getenv(name_.c_str());
        had_ = raw != nullptr;
        if (had_) saved_ = raw;
#endif
    }

    ~EnvGuard() {
#ifdef _WIN32
        if (had_) {
            setEnvWideValue(wideName_.c_str(), savedWide_);
        } else {
            unsetEnvWide(wideName_.c_str());
        }
#else
        if (had_) {
            setEnv(name_, saved_);
        } else {
            unsetEnv(name_);
        }
#endif
    }

    EnvGuard(const EnvGuard&) = delete;
    EnvGuard& operator=(const EnvGuard&) = delete;

    void set(const std::string& value) {
#ifdef _WIN32
        setEnvWide(wideName_.c_str(), value);
#else
        setEnv(name_, value);
#endif
    }

    void clear() {
#ifdef _WIN32
        unsetEnvWide(wideName_.c_str());
#else
        unsetEnv(name_);
#endif
    }

private:
    std::string name_;
#ifdef _WIN32
    std::wstring wideName_;
    std::wstring savedWide_;
#else
    std::string saved_;
#endif
    bool had_ = false;
};

/// A throwaway home folder for the test's lifetime: HOME and USERPROFILE point at a fresh temp
/// folder, so a test of ~ expansion runs the same on a runner whose own home is unset.
class ScopedHome {
public:
    ScopedHome() {
        const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
        path_ = std::filesystem::temp_directory_path() /
                ("gaia-test-home-" + std::to_string(stamp) + "-" + std::to_string(std::random_device{}()));
        std::filesystem::create_directories(path_);
        home_.set(path_.u8string());
        profile_.set(path_.u8string());
    }
    ~ScopedHome() {
        std::error_code ec;
        std::filesystem::remove_all(path_, ec);
    }
    ScopedHome(const ScopedHome&) = delete;
    ScopedHome& operator=(const ScopedHome&) = delete;

    const std::filesystem::path& path() const { return path_; }
    std::string str() const { return path_.u8string(); }

private:
    std::filesystem::path path_;
    EnvGuard home_{"HOME"};
    EnvGuard profile_{"USERPROFILE"};
};

}  // namespace testsupport
