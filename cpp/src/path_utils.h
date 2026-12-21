// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Path values from the environment, resolved the way Python's gaia.home and
// memory_store.resolve_memory_db_path resolve them: strip surrounding
// whitespace, expand a leading ~, then expand $VAR / ${VAR} (and %VAR% on
// Windows). Keeping this in one place is what makes gaiacpp and gaiapy put
// memory, approvals, sessions and skills in the same folder.

#pragma once

#include <cctype>
#include <cstdlib>
#include <filesystem>
#include <string>

#include "gaia/types.h"
#include "text_util.h"

namespace gaia {
namespace paths {

/// Python's str.strip() for the ASCII whitespace environment values carry.
inline std::string trim(const std::string& value) { return detail::trimAllSpace(value); }

/// The environment variable as UTF-8, with no way to tell an unset variable
/// from an empty one other than the return value.
inline bool readEnv(const std::string& name, std::string& value) { return readEnvVar(name.c_str(), value); }

/// The variable as UTF-8, or empty when it is unset.
inline std::string envValue(const std::string& name) {
    std::string value;
    return readEnv(name, value) ? value : std::string();
}

/// True when the variable exists, even if its value is empty. Callers that must
/// tell an unset variable from a blank one use this before normalize(), which
/// maps both to "".
inline bool isSet(const std::string& name) {
    std::string value;
    return readEnv(name, value);
}

/// The user's home folder: USERPROFILE on Windows, HOME elsewhere.
inline std::string homeDir() {
#ifdef _WIN32
    return trim(getEnvVar("USERPROFILE"));
#else
    return trim(getEnvVar("HOME"));
#endif
}

/// Expand a leading ~ or ~/ (and ~\ on Windows) to the home folder. Other ~user
/// forms are left alone, as Python's expanduser leaves unknown users alone.
inline std::string expandUser(const std::string& value) {
    if (value.empty() || value[0] != '~') return value;
#ifdef _WIN32
    const char* const separators = "/\\";
#else
    const char* const separators = "/";
#endif
    if (value.size() > 1 && value.find_first_of(separators, 1) != 1) return value;
    const std::string home = homeDir();
    if (home.empty()) return value;
    // "~//x" is x below home: joined as written, "/x" would replace home.
    const std::string::size_type rest = value.find_first_not_of(separators, 1);
    if (rest == std::string::npos) return home;
    return (std::filesystem::u8path(home) / "").u8string() + value.substr(rest);
}

/// Git Bash spells C:\Users as /c/Users or /cygdrive/c/Users; this gives the Windows path.
inline std::string fromShellPath(std::string p) {
#ifdef _WIN32
    if (p.rfind("/cygdrive/", 0) == 0) p.erase(0, 9);
    if (p.size() >= 2 && p[0] == '/' && std::isalpha(static_cast<unsigned char>(p[1])) &&
        (p.size() == 2 || p[2] == '/')) {
        p = std::string(1, p[1]) + ":" + (p.size() == 2 ? "/" : p.substr(2));
    }
#endif
    return p;
}

/// Expand $VAR and ${VAR}, plus %VAR% on Windows, in one pass. A variable that
/// is not set keeps its original text, the way os.path.expandvars does.
inline std::string expandEnv(const std::string& value) {
    std::string out;
    out.reserve(value.size());
    std::string::size_type i = 0;
    while (i < value.size()) {
        const char c = value[i];
        if (c == '$') {
            std::string::size_type start = i + 1;
            const bool braced = start < value.size() && value[start] == '{';
            if (braced) ++start;
            std::string::size_type end = start;
            if (braced) {
                while (end < value.size() && value[end] != '}') ++end;
                if (end == value.size()) {
                    out.push_back(c);
                    ++i;
                    continue;
                }
            } else {
                while (end < value.size() &&
                       (std::isalnum(static_cast<unsigned char>(value[end])) || value[end] == '_')) {
                    ++end;
                }
            }
            const std::string::size_type after = braced ? end + 1 : end;
            if (end == start) {
                out.push_back(c);
                ++i;
                continue;
            }
            std::string found;
            if (readEnv(value.substr(start, end - start), found)) {
                out += found;
            } else {
                out.append(value, i, after - i);
            }
            i = after;
            continue;
        }
#ifdef _WIN32
        if (c == '%') {
            const std::string::size_type end = value.find('%', i + 1);
            if (end != std::string::npos && end > i + 1) {
                std::string found;
                if (readEnv(value.substr(i + 1, end - i - 1), found)) {
                    out += found;
                } else {
                    out.append(value, i, end - i + 1);
                }
                i = end + 1;
                continue;
            }
        }
#endif
        out.push_back(c);
        ++i;
    }
    return out;
}

/// A path read from the environment, as Python resolves it: strip, expand ~,
/// then expand variables.
inline std::string normalize(const std::string& raw) { return expandEnv(expandUser(trim(raw))); }

/// ~/.gaia, the home of a process with neither override: Python's
/// default_gaia_home(). Empty when the home folder is not set.
inline std::string defaultGaiaHome() {
    const std::string home = homeDir();
    return home.empty() ? "" : (std::filesystem::u8path(home) / ".gaia").u8string();
}

/// $GAIA_HOME when set and non-blank, else $GAIA_CONFIG_DIR, else ~/.gaia.
/// Python's gaia_home() precedence; empty when no home can be found.
inline std::string gaiaHome() {
    for (const char* var : {"GAIA_HOME", "GAIA_CONFIG_DIR"}) {
        const std::string chosen = normalize(envValue(var));
        if (!chosen.empty()) return chosen;
    }
    return defaultGaiaHome();
}

/// The user skill root: <gaiaHome()>/skills. Empty when no home can be found.
inline std::string userSkills() {
    const std::string home = gaiaHome();
    return home.empty() ? "" : (std::filesystem::u8path(home) / "skills").u8string();
}

}  // namespace paths
}  // namespace gaia
