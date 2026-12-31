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

/// True when `path` names a place on another computer, as Windows reads it. Decided from the
/// spelling alone, without looking the path up.
inline bool namesShare(const std::string& path) {
#ifdef _WIN32
    const auto slash = [](char c) { return c == '/' || c == '\\'; };
    if (path.size() < 2 || !slash(path[0])) return false;
    const bool device = path.size() > 3 && slash(path[3]) &&
                        ((slash(path[1]) && (path[2] == '?' || path[2] == '.')) || (path[1] == '?' && path[2] == '?'));
    if (!device) return slash(path[1]);
    int depth = 0;  // names below the prefix; the first is a drive, a volume or a device
    for (std::string::size_type at = 4; at < path.size();) {
        std::string::size_type end = path.find_first_of("/\\", at);
        if (end == std::string::npos) end = path.size();
        const std::string part = path.substr(at, end - at);
        at = end + 1;
        if (part.empty() || part == ".") continue;
        if (part.find_first_not_of(". ") == std::string::npos) {
            if (--depth < 1) return true;
            continue;
        }
        const bool local = (part.size() == 2 && std::isalpha(static_cast<unsigned char>(part[0])) && part[1] == ':') ||
                           detail::lowerAscii(part).rfind("volume{", 0) == 0;
        if (depth == 0 && !local) return true;
        ++depth;
    }
    return depth == 0;
#else
    (void)path;
    return false;
#endif
}

/// Expand $VAR and ${VAR}, plus %VAR% on Windows, in one pass, by the rules of
/// os.path.expandvars: a variable that is not set keeps its original text. On
/// Windows a name may hold '-', "$$" and "%%" are one character, and
/// single-quoted text is left alone. Held to tests/fixtures/gaia_home_expand_cases.json.
inline std::string expandEnv(const std::string& value) {
#ifdef _WIN32
    static constexpr bool windows = true;
#else
    static constexpr bool windows = false;
#endif
    const auto inName = [](char ch) {
        return std::isalnum(static_cast<unsigned char>(ch)) || ch == '_' || (windows && ch == '-');
    };
    std::string out;
    out.reserve(value.size());
    std::string::size_type i = 0;
    while (i < value.size()) {
        const char c = value[i];
        const char next = i + 1 < value.size() ? value[i + 1] : '\0';
        if (windows && (c == '$' || c == '%') && next == c) {
            out.push_back(c);
            i += 2;
            continue;
        }
        const bool quoted = windows && c == '\'';
        const bool percent = windows && c == '%';
        const bool braced = c == '$' && next == '{';
        if (quoted || percent || braced) {
            const std::string::size_type start = i + (braced ? 2 : 1);
            const std::string::size_type end = value.find(braced ? '}' : c, start);
            // Never closed: the rest stays as written.
            if (end == std::string::npos) return out.append(value, i, std::string::npos);
            std::string found;
            if (!quoted && readEnv(value.substr(start, end - start), found)) {
                out += found;
            } else {
                out.append(value, i, end + 1 - i);
            }
            i = end + 1;
            continue;
        }
        if (c == '$' && inName(next)) {
            std::string::size_type end = i + 1;
            while (end < value.size() && inName(value[end])) ++end;
            std::string found;
            if (readEnv(value.substr(i + 1, end - i - 1), found)) {
                out += found;
            } else {
                out.append(value, i, end - i);
            }
            i = end;
            continue;
        }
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

/// GAIA's settings folder: $GAIA_CONFIG_DIR, then $GAIA_HOME, then ~/.gaia, as
/// Python's gaia.config resolves it. Empty when no home can be found.
inline std::filesystem::path configDir() {
    for (const char* var : {"GAIA_CONFIG_DIR", "GAIA_HOME"}) {
        const std::string chosen = normalize(envValue(var));
        if (!chosen.empty()) return std::filesystem::u8path(chosen);
    }
    return std::filesystem::u8path(defaultGaiaHome());
}

/// GAIA's config.json: $GAIA_CONFIG_FILE when set and non-blank, else in configDir().
/// Empty when no home can be found.
inline std::filesystem::path configFile() {
    const std::string file = normalize(envValue("GAIA_CONFIG_FILE"));
    if (!file.empty()) return std::filesystem::u8path(file);
    const std::filesystem::path dir = configDir();
    return dir.empty() ? dir : dir / "config.json";
}

/// The user skill root: <gaiaHome()>/skills. Empty when no home can be found.
inline std::string userSkills() {
    const std::string home = gaiaHome();
    return home.empty() ? "" : (std::filesystem::u8path(home) / "skills").u8string();
}

/// The GAIA daemon's folder (instance.json, daemon.log), as gaia.daemon.paths.host_dir() finds it:
/// $GAIA_DAEMON_HOME, then $GAIA_HOME/host, then ~/.gaia/host. Empty when no home can be found.
inline std::string daemonHost() {
    const std::string own = normalize(envValue("GAIA_DAEMON_HOME"));
    if (!own.empty()) return own;
    std::string home = normalize(envValue("GAIA_HOME"));
    if (home.empty()) home = defaultGaiaHome();
    return home.empty() ? "" : (std::filesystem::u8path(home) / "host").u8string();
}

}  // namespace paths
}  // namespace gaia
