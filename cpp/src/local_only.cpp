// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/local_only.h"

#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <mutex>
#include <stdexcept>
#include <string>

#include <nlohmann/json.hpp>

#include "gaia/security.h"
#include "gaia/types.h"

namespace gaia {

namespace fs = std::filesystem;
using json = nlohmann::json;

namespace {

// The limits gaia.llm.local_only and the TUI apply before parsing, so all three readers agree.
constexpr size_t kMaxBytes = 64 * 1024;
constexpr int kMaxDepth = 16;
constexpr int kMaxNumberChars = 20;

// Checks the limits and returns the text to parse. Python reads 1e999 as infinity where
// nlohmann refuses it, so an out-of-range exponent's digits become zeros: same shape, same validity.
std::string checkLimits(const std::string& text) {
    if (text.size() > kMaxBytes) throw std::invalid_argument("it is larger than 65536 bytes");
    if (text.rfind("\xEF\xBB\xBF", 0) == 0) throw std::invalid_argument("it starts with a byte order mark");
    std::string out = text;
    auto tameExponent = [&out](size_t end, int run) {
        const std::string token = out.substr(end - run, run);
        const size_t e = token.find_first_of("eE");
        if (e == std::string::npos || !std::isinf(std::strtod(token.c_str(), nullptr))) return;
        for (size_t i = end - run + e + 1; i < end; ++i) {
            if (out[i] >= '0' && out[i] <= '9') out[i] = '0';
        }
    };
    int depth = 0, run = 0;
    char lead = 0;
    bool inString = false, escaped = false;
    for (size_t i = 0; i < text.size(); ++i) {
        const char ch = text[i];
        if (inString) {
            if (escaped) escaped = false;
            else if (ch == '\\') escaped = true;
            else if (ch == '"') inString = false;
            continue;
        }
        if ((ch >= '0' && ch <= '9') || ch == '+' || ch == '-' || ch == '.' || ch == 'e' || ch == 'E') {
            lead = run ? lead : ch;
            ++run;
            if (run - (lead == '-' ? 1 : 0) > kMaxNumberChars) {
                throw std::invalid_argument("it has a number longer than 20 characters");
            }
            continue;
        }
        if (run) tameExponent(i, run);
        run = 0;
        if (ch == '"') {
            inString = true;
        } else if (ch == '[' || ch == '{') {
            if (++depth > kMaxDepth) throw std::invalid_argument("it nests deeper than 16 levels");
        } else if (ch == ']' || ch == '}') {
            --depth;
        }
    }
    if (run) tameExponent(text.size(), run);
    return out;
}

bool failClosed(const std::string& path, const std::string& why) {
    static std::mutex mu;
    static std::string last;
    const std::string message = "Could not read the network policy in " + path + " (" + why +
                                "). Treating it as Local only until the file is fixed or rewritten with "
                                "`gaia config set network_policy <level>`.";
    std::lock_guard<std::mutex> lock(mu);
    if (message != last) {
        last = message;
        std::cerr << message << std::endl;
    }
    return true;
}

}  // namespace

std::string networkPolicyPath() {
    std::string chosen = getEnvVar("GAIA_POLICY_FILE");
    const size_t a = chosen.find_first_not_of(" \t\r\n");
    chosen = a == std::string::npos ? "" : chosen.substr(a, chosen.find_last_not_of(" \t\r\n") - a + 1);
    if (!chosen.empty()) {
        if (chosen[0] == '~' && (chosen.size() == 1 || chosen[1] == '/' || chosen[1] == '\\')) {
            const std::string home = getEnvVar("HOME", getEnvVar("USERPROFILE"));
            if (!home.empty()) chosen = home + chosen.substr(1);
        }
        return chosen;
    }
    const std::string home = gaiaHome();
    return home.empty() ? "" : (fs::u8path(home) / "policy.json").u8string();
}

bool localOnly() {
    const std::string path = networkPolicyPath();
    if (path.empty()) return failClosed("(no home folder)", "neither GAIA_HOME nor a home folder is set");
    return localOnlyAt(path);
}

bool localOnlyAt(const std::string& path) {
    std::error_code ec;
    const fs::path p = fs::u8path(path);
    if (!fs::exists(p, ec) && !ec) return false;
    std::ifstream in(p, std::ios::binary);
    if (!in) return failClosed(path, "it can't be opened");
    std::string text(kMaxBytes + 1, '\0');
    in.read(&text[0], static_cast<std::streamsize>(text.size()));
    text.resize(static_cast<size_t>(in.gcount()));
    try {
        const json data = json::parse(checkLimits(text));
        if (!data.is_object()) throw std::invalid_argument("it is not a JSON object");
        const auto it = data.find("network_policy");
        if (it == data.end()) return false;
        if (it->is_string() && it->get<std::string>() == "cloud_allowed") return false;
        if (it->is_string() && (it->get<std::string>() == "local_ai_only" || it->get<std::string>() == "offline")) {
            return true;
        }
        throw std::invalid_argument("network_policy is not a known level");
    } catch (const std::exception& e) {
        return failClosed(path, e.what());
    }
}

}  // namespace gaia
