// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "accounts.h"
#include "gaia/local_only.h"

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <set>

#include "gaia/http_client.h"
#include "gaia/types.h"
#include "path_utils.h"

namespace gaia {

const char* const kLocalOnlyHint = "To allow cloud models again, run `gaia config set network_policy cloud_allowed`.";

namespace {

namespace fs = std::filesystem;

// The limits Python's reader and the TUI's apply before parsing, so a file one JSON parser takes
// and another rejects never reads differently: tests/fixtures/local_only_policy_cases.json.
constexpr std::size_t kPolicyMaxBytes = 64 * 1024;
constexpr int kPolicyMaxDepth = 16;
constexpr int kPolicyMaxNumberChars = 20;

bool isNumberChar(char c) { return std::isdigit(static_cast<unsigned char>(c)) || c == '+' || c == '-' || c == '.' || c == 'e' || c == 'E'; }

bool withinLimits(const std::string& raw) {
    if (raw.size() > kPolicyMaxBytes) return false;
    int depth = 0, run = 0;
    char lead = 0;
    bool inString = false, escaped = false;
    for (const char c : raw) {
        if (inString) {
            if (escaped) escaped = false;
            else if (c == '\\') escaped = true;
            else if (c == '"') inString = false;
            continue;
        }
        if (isNumberChar(c)) {
            if (run == 0) lead = c;
            ++run;
            if (run - (lead == '-' ? 1 : 0) > kPolicyMaxNumberChars) return false;
            continue;
        }
        run = 0;
        if (c == '"') {
            inString = true;
        } else if (c == '[' || c == '{') {
            if (++depth > kPolicyMaxDepth) return false;
        } else if (c == ']' || c == '}') {
            --depth;
        }
    }
    return true;
}

bool validUtf8(const std::string& s) {
    std::size_t i = 0;
    while (i < s.size()) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        std::size_t extra = 0;
        unsigned min = 0;
        unsigned cp = 0;
        if (c < 0x80) {
            ++i;
            continue;
        } else if ((c & 0xE0) == 0xC0) {
            extra = 1, min = 0x80, cp = c & 0x1F;
        } else if ((c & 0xF0) == 0xE0) {
            extra = 2, min = 0x800, cp = c & 0x0F;
        } else if ((c & 0xF8) == 0xF0) {
            extra = 3, min = 0x10000, cp = c & 0x07;
        } else {
            return false;
        }
        if (i + extra >= s.size()) return false;
        for (std::size_t k = 1; k <= extra; ++k) {
            const unsigned char d = static_cast<unsigned char>(s[i + k]);
            if ((d & 0xC0) != 0x80) return false;
            cp = (cp << 6) | (d & 0x3F);
        }
        if (cp < min || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return false;
        i += extra + 1;
    }
    return true;
}

// Every JSON number outside a string as 0. Python reads 1e999 as infinity where nlohmann refuses
// it, and no number's value matters to the policy. Anything that isn't one number is left for the
// parser to refuse.
std::string zeroNumbers(const std::string& text) {
    std::string out;
    out.reserve(text.size());
    bool inString = false, escaped = false;
    std::size_t i = 0;
    const auto digit = [&](std::size_t at) { return at < text.size() && std::isdigit(static_cast<unsigned char>(text[at])); };
    while (i < text.size()) {
        const char c = text[i];
        if (inString) {
            if (escaped) escaped = false;
            else if (c == '\\') escaped = true;
            else if (c == '"') inString = false;
            out.push_back(c);
            ++i;
            continue;
        }
        if (c == '"') {
            inString = true;
            out.push_back(c);
            ++i;
            continue;
        }
        if (c != '-' && !digit(i)) {
            out.push_back(c);
            ++i;
            continue;
        }
        std::size_t j = i;
        if (text[j] == '-') ++j;
        if (!digit(j)) return text;
        if (text[j] == '0') {
            ++j;
        } else {
            while (digit(j)) ++j;
        }
        if (j < text.size() && text[j] == '.') {
            if (!digit(j + 1)) return text;
            ++j;
            while (digit(j)) ++j;
        }
        if (j < text.size() && (text[j] == 'e' || text[j] == 'E')) {
            ++j;
            if (j < text.size() && (text[j] == '+' || text[j] == '-')) ++j;
            if (!digit(j)) return text;
            while (digit(j)) ++j;
        }
        if (j < text.size() && isNumberChar(text[j])) return text;  // 01, 1.5.3: not one number
        out.push_back('0');
        i = j;
    }
    return out;
}

bool readsAsLocalOnly(const std::string& raw) {
    if (!withinLimits(raw) || !validUtf8(raw)) return true;
    // Python's json.loads refuses a byte-order mark, which nlohmann would skip.
    if (raw.size() >= 3 && raw.compare(0, 3, "\xEF\xBB\xBF") == 0) return true;
    const json doc = json::parse(zeroNumbers(raw), nullptr, /*allow_exceptions=*/false);
    if (doc.is_discarded() || !doc.is_object()) return true;
    const auto level = doc.find("network_policy");
    if (level == doc.end()) return false;
    // Anything but the string "cloud_allowed" (null, a number, an unknown level) is Local only.
    return !(level->is_string() && level->get<std::string>() == "cloud_allowed");
}

std::string lowered(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

std::string withoutUserPrefix(const std::string& id) {
    const std::string low = lowered(id);
    return low.rfind("user.", 0) == 0 ? low.substr(5) : low;
}

std::string hostOf(const std::string& url) {
    const std::size_t scheme = url.find("://");
    std::string host = scheme == std::string::npos ? url : url.substr(scheme + 3);
    host = host.substr(0, host.find_first_of("/?#"));
    if (const std::size_t at = host.rfind('@'); at != std::string::npos) host = host.substr(at + 1);
    if (!host.empty() && host[0] == '[') return lowered(host.substr(0, host.find(']') + 1));
    return lowered(host.substr(0, host.find(':')));
}

// Servers that only ever run models in the cloud, named so the refusal can say where.
std::string cloudServerName(const std::string& baseUrl) {
    const std::string host = hostOf(baseUrl);
    const auto under = [&](const std::string& domain) {
        return host == domain || (host.size() > domain.size() && host.compare(host.size() - domain.size() - 1, std::string::npos, "." + domain) == 0);
    };
    if (under("fireworks.ai")) return "Fireworks";
    if (under("openai.com")) return "OpenAI";
    if (under("anthropic.com")) return "Anthropic";
    return "";
}

bool endsWith(const std::string& s, const std::string& tail) {
    return s.size() >= tail.size() && s.compare(s.size() - tail.size(), tail.size(), tail) == 0;
}

}  // namespace

std::string policyPath() {
    const std::string file = paths::trim(paths::envValue("GAIA_POLICY_FILE"));
    if (!file.empty()) return paths::expandUser(file);
    const std::string home = accounts::home();
    return home.empty() ? "" : (fs::u8path(home) / "policy.json").u8string();
}

bool localOnlyAt(const std::string& path) {
    // No home folder: the user's policy can't be read, so fail closed.
    if (path.empty()) return true;
    std::error_code ec;
    const fs::path p = fs::u8path(path);
    const fs::file_status st = fs::status(p, ec);
    if (st.type() == fs::file_type::not_found) return false;
    if (ec || !fs::is_regular_file(st)) return true;
    std::ifstream in(p, std::ios::binary);
    if (!in) return true;
    std::string raw;
    raw.resize(kPolicyMaxBytes + 1);
    in.read(&raw[0], static_cast<std::streamsize>(raw.size()));
    if (in.bad()) return true;
    raw.resize(static_cast<std::size_t>(in.gcount()));
    return readsAsLocalOnly(raw);
}

bool localOnly() { return localOnlyAt(policyPath()); }

bool isLocalRecipe(const std::string& recipe) {
    // Python's LOCAL_RECIPES. A new local recipe is refused until it is listed: a loud error, never a leak.
    static const std::set<std::string> local = {
        "llamacpp", "llamacpp-hrx", "flm", "ryzenai-llm", "vllm", "onnxruntime", "sd-cpp", "whispercpp",
        "moonshine", "kokoro", "thenoise", "openmoss", "thinksound", "acestep", "trellis", "ds4"};
    return local.count(recipe) != 0;
}

std::vector<std::string> recipesInCatalog(const std::string& model, const std::string& catalogJson) {
    const json catalog = json::parse(catalogJson);
    const auto data = catalog.find("data");
    if (data == catalog.end() || !data->is_array()) {
        throw std::runtime_error("the model list has no \"data\" array");
    }
    std::vector<std::string> exact, similar;
    const std::string wanted = withoutUserPrefix(model);
    for (const auto& entry : *data) {
        if (!entry.is_object()) continue;
        const auto id = entry.find("id");
        if (id == entry.end() || !id->is_string()) continue;
        const auto recipeAt = entry.find("recipe");
        const std::string recipe = recipeAt != entry.end() && recipeAt->is_string() ? recipeAt->get<std::string>() : "";
        if (id->get<std::string>() == model) exact.push_back(recipe);
        else if (withoutUserPrefix(id->get<std::string>()) == wanted) similar.push_back(recipe);
    }
    return exact.empty() ? similar : exact;
}

std::string localOnlyRefusal(const std::string& model, const std::string& baseUrl,
                             const std::function<std::vector<std::string>(const std::string&)>& recipesOf) {
    if (!localOnly()) return "";
    const std::string hint = kLocalOnlyHint;
    const std::string cloud = cloudServerName(baseUrl);
    if (!cloud.empty()) return "Local only is on, so GAIA won't send this chat to " + cloud + ". Pick a local model. " + hint;
    if (!endsWith(baseUrl, "/api/v1")) {
        if (isLoopbackUrl(baseUrl)) return "";
        return "Local only is on, and the model server at " + redactUrlCredentials(baseUrl) +
               " isn't Lemonade or on this PC, so GAIA can't confirm '" + model +
               "' isn't a cloud model. Pick a local model. " + hint;
    }
    if (model.empty()) {
        return "Local only is on and this request names no model, so GAIA can't confirm it isn't a cloud model. " + hint;
    }
    std::vector<std::string> recipes;
    try {
        recipes = recipesOf(model);
    } catch (const std::exception& e) {
        return "Local only is on and GAIA couldn't read Lemonade's model list to confirm that '" + model +
               "' isn't a cloud model (" + e.what() + "). Start Lemonade and retry. " + hint;
    }
    if (!recipes.empty() && std::all_of(recipes.begin(), recipes.end(), isLocalRecipe)) return "";
    std::string why;
    if (recipes.empty()) {
        why = "Lemonade's model list doesn't include it";
    } else if (std::set<std::string>(recipes.begin(), recipes.end()).size() > 1) {
        why = "its name matches several entries in Lemonade's model list, and not all of them are local models";
    } else if (recipes[0].empty()) {
        why = "Lemonade's model list doesn't say where it runs";
    } else if (recipes[0] == "cloud") {
        why = "it is a cloud model";
    } else if (recipes[0].rfind("collection.", 0) == 0) {
        why = "it is a '" + recipes[0] + "' model, which can forward requests to the cloud";
    } else {
        why = "its recipe '" + recipes[0] + "' isn't one GAIA knows is a local model";
    }
    return "Local only is on, so '" + model + "' was blocked: " + why + ". Pick a local model. " + hint;
}

}  // namespace gaia
