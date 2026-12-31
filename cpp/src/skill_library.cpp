// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_library.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <thread>
#include <vector>

#include "gaia/context_eviction.h"
#include "gaia/http_client.h"
#include "gaia/json_utils.h"
#include "gaia/model_registry.h"
#include "gaia/process.h"
#include "gaia/secure_random.h"
#include "gaia/skill_signing.h"
#include "gaia/types.h"
#include "path_utils.h"
#include "replace_file.h"
#include "sha256.h"
#include "text_util.h"
#include "gaia/secrets.h"
#include "settings.h"

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <sys/locking.h>
#include <sys/stat.h>
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#include <climits>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#endif

namespace fs = std::filesystem;

namespace gaia {

namespace {

// Python's skill_catalog.CATALOG_HEADER; loaded skills follow it as "==== SKILL: <name> ..." blocks.
constexpr const char* kBriefCatalogHeader =
    "==== SKILLS ====\n"
    "Installed skills: instructions for a kind of work, some with a CLI (such as gh) approved. Before work one of "
    "these covers, call load_skill with its name and follow what it returns; never refuse such work without loading it. "
    "A quick question, lookup or small edit needs no skill.";
constexpr const char* kCatalogHeader =
    "==== SKILLS ====\n"
    "Installed skills. Each carries instructions for a kind of work; some "
    "pre-approve a CLI (such as gh). Never refuse its commands as unloaded or "
    "missing: load the skill and check. Skills combine: "
    "call load_skill for EVERY skill whose description matches any part of the "
    "request — what it reads (files, data, logs, notes, the web) and what it "
    "produces (a deck, workbook, document, report). When several match, load "
    "each one before starting, even if they overlap — also when you realise it "
    "partway through. A skill whose instructions follow below is loaded; do not load it again.";

// Same number as Python's CATALOG_DESCRIPTION_CHARS, but counted in bytes: non-ASCII text cuts sooner.
constexpr size_t kCatalogDescriptionChars = 480;

std::string executableDir() {
#ifdef _WIN32
    wchar_t buf[MAX_PATH];
    const DWORD n = GetModuleFileNameW(nullptr, buf, MAX_PATH);
    if (n == 0 || n == MAX_PATH) return "";
    return fs::path(std::wstring(buf, n)).parent_path().u8string();
#elif defined(__APPLE__)
    char buf[PATH_MAX];
    uint32_t size = sizeof(buf);
    if (_NSGetExecutablePath(buf, &size) != 0) return "";
    return fs::path(buf).parent_path().string();
#else
    char buf[PATH_MAX];
    const ssize_t n = readlink("/proc/self/exe", buf, sizeof(buf) - 1);
    if (n <= 0) return "";
    return fs::path(std::string(buf, static_cast<size_t>(n))).parent_path().string();
#endif
}

std::string catalogDescription(const std::string& d) {
    std::string one;
    for (char c : d) one.push_back(c == '\n' || c == '\r' ? ' ' : c);
    if (one.size() <= kCatalogDescriptionChars) return one;
    size_t cut = kCatalogDescriptionChars;
    while (cut > 0 && (static_cast<unsigned char>(one[cut]) & 0xC0) == 0x80) --cut;
    return one.substr(0, cut) + "…";
}

// The first sentence of a description, at most kBriefDescriptionBytes.
std::string firstSentence(const std::string& d) {
    constexpr size_t kBriefDescriptionBytes = 160;
    std::string one = catalogDescription(d);
    for (size_t dot = one.find(". "); dot != std::string::npos; dot = one.find(". ", dot + 1)) {
        // "e.g. a file" goes on; "work. Use when" starts anew.
        if (dot + 2 < one.size() && std::islower(static_cast<unsigned char>(one[dot + 2]))) continue;
        one.resize(dot + 1);
        break;
    }
    if (one.size() <= kBriefDescriptionBytes) return one;
    size_t cut = one.rfind(' ', kBriefDescriptionBytes);
    if (cut == std::string::npos || cut == 0) {
        cut = kBriefDescriptionBytes;
        while (cut > 0 && (static_cast<unsigned char>(one[cut]) & 0xC0) == 0x80) --cut;
    }
    return one.substr(0, cut) + "\xE2\x80\xA6";
}

// Unique per call, so concurrent installs never share a staging folder.
std::string installSuffix() {
    static std::atomic<unsigned> counter{0};
    return secureRandomHex(16) + "-" + std::to_string(counter.fetch_add(1));
}

bool isInstallLeftover(const std::string& leaf) {
    return leaf.size() > 1 && leaf[0] == '.' &&
           (leaf.find(".installing") != std::string::npos ||
            leaf.find(".old") != std::string::npos);
}

// A crashed install leaves its staging copy behind; one this old is no longer in use.
void removeStaleInstallLeftovers(const fs::path& root, const std::string& name) {
    std::error_code ec;
    const auto cutoff = fs::file_time_type::clock::now() - std::chrono::hours(24);
    std::vector<fs::path> stale;
    for (fs::directory_iterator it(root, ec), end; !ec && it != end; it.increment(ec)) {
        const std::string leaf = it->path().filename().u8string();
        if (!isInstallLeftover(leaf) || leaf.rfind("." + name + ".", 0) != 0) continue;
        std::error_code timeEc;
        const auto written = fs::last_write_time(it->path(), timeEc);
        if (!timeEc && written < cutoff) stale.push_back(it->path());
    }
    for (const auto& dir : stale) fs::remove_all(dir, ec);
}

/// .claude/skills of the project or the user: parsed the way Claude Code reads them.
bool isClaudeRoot(const std::string& label) { return label.rfind("claude-", 0) == 0; }

bool isAsciiSpace(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v';
}

bool isSkillNameSegment(const std::string& s) {
    if (s.empty() || s.size() > MAX_NAME_LENGTH) return false;
    bool prevDash = true;
    for (unsigned char c : s) {
        if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) {
            prevDash = false;
        } else if (c == '-') {
            if (prevDash) return false;
            prevDash = true;
        } else {
            return false;
        }
    }
    return !prevDash;
}

bool isValidSkillCommandName(const std::string& s) {
    const size_t colon = s.find(':');
    if (colon == std::string::npos) return isSkillNameSegment(s);
    if (s.find(':', colon + 1) != std::string::npos) return false;
    return isSkillNameSegment(s.substr(0, colon)) && isSkillNameSegment(s.substr(colon + 1));
}

void warnOnce(const std::string& where, const std::string& message) {
    static std::mutex mu;
    static std::set<std::pair<std::string, std::string>> warned;
    std::lock_guard<std::mutex> lock(mu);
    if (warned.emplace(where, message).second) {
        std::cerr << "gaiacpp: " << where << ": " << message << "\n";
    }
}

bool readJsonObjectKey(const fs::path& file, const std::string& key, json& out, std::string& error) {
    std::error_code ec;
    if (!fs::is_regular_file(file, ec)) {
        out = json::object();
        return true;
    }
    std::ifstream in(file, std::ios::binary);
    if (!in) {
        error = "could not open file";
        return false;
    }
    std::stringstream buf;
    buf << in.rdbuf();
    const json doc = parseBoundedJsonOrDiscarded(buf.str(), kMaxConfigJsonDepth);
    if (doc.is_discarded()) {
        error = "invalid JSON";
        return false;
    }
    if (!doc.is_object()) {
        error = "'" + key + "' is not a JSON object";
        return false;
    }
    const auto it = doc.find(key);
    if (it == doc.end() || it->is_null()) {
        out = json::object();
        return true;
    }
    if (!it->is_object()) {
        error = "'" + key + "' is not a JSON object";
        return false;
    }
    out = *it;
    return true;
}

bool jsonTruthy(const json& v) {
    if (v.is_boolean()) return v.get<bool>();
    if (v.is_null()) return false;
    if (v.is_number_integer()) return v.get<long long>() != 0;
    if (v.is_number_unsigned()) return v.get<unsigned long long>() != 0;
    if (v.is_number_float()) return v.get<double>() != 0.0;
    if (v.is_string()) return !v.get<std::string>().empty();
    if (v.is_array() || v.is_object()) return !v.empty();
    return false;
}

bool isPathInside(const fs::path& candidate, const fs::path& base) {
    auto bIt = base.begin();
    auto cIt = candidate.begin();
    for (; bIt != base.end(); ++bIt, ++cIt) {
        if (cIt == candidate.end()) return false;
#ifdef _WIN32
        if (gaia::detail::lowerAscii(bIt->u8string()) != gaia::detail::lowerAscii(cIt->u8string())) return false;
#else
        if (*bIt != *cIt) return false;
#endif
    }
    return true;
}

std::vector<fs::path> pluginSkillFolders(const fs::path& base, const json& manifest) {
    std::error_code ec;
    const fs::path baseCanon = fs::weakly_canonical(fs::absolute(base, ec), ec);
    if (ec || !fs::is_directory(baseCanon, ec)) return {};

    std::vector<std::string> extra;
    if (manifest.is_object() && manifest.contains("skills")) {
        const json& raw = manifest["skills"];
        if (raw.is_string() && !raw.get<std::string>().empty()) {
            extra.push_back(raw.get<std::string>());
        } else if (raw.is_array()) {
            for (const auto& item : raw) {
                if (item.is_string() && !item.get<std::string>().empty()) {
                    extra.push_back(item.get<std::string>());
                }
            }
        }
    }
    if (extra.empty() && !fs::is_directory(baseCanon / "skills", ec) &&
        fs::is_regular_file(baseCanon / SKILL_FILENAME, ec)) {
        extra.push_back(".");
    }

    std::vector<fs::path> candidates;
    candidates.push_back(baseCanon / "skills");
    for (const auto& rel : extra) {
        candidates.push_back(baseCanon / fs::u8path(rel));
    }

    std::vector<fs::path> folders;
    for (const auto& candidate : candidates) {
        ec.clear();
        const fs::path resolved = fs::weakly_canonical(fs::absolute(candidate, ec), ec);
        if (ec || !isPathInside(resolved, baseCanon) || !fs::is_directory(resolved, ec)) continue;
        if (std::find(folders.begin(), folders.end(), resolved) == folders.end()) {
            folders.push_back(resolved);
        }
    }
    return folders;
}

std::string withoutCode(const std::string& text) {
    std::string out = text;
    const size_t n = out.size();
    size_t i = 0;
    while (i < n) {
        // Check for a fenced code block starting at this line.
        size_t p = i;
        while (p < n && (out[p] == ' ' || out[p] == '\t')) ++p;
        if (p < n && (out[p] == '`' || out[p] == '~')) {
            const char fenceChar = out[p];
            size_t fLen = 0;
            while (p + fLen < n && out[p + fLen] == fenceChar) ++fLen;
            if (fLen >= 3) {
                const size_t firstNl = out.find('\n', p + fLen);
                if (firstNl != std::string::npos) {
                    size_t pos = firstNl + 1;
                    size_t blockEnd = n;
                    while (pos < n) {
                        const size_t lineNl = out.find('\n', pos);
                        const size_t lineEnd = lineNl == std::string::npos ? n : lineNl;
                        size_t q = pos;
                        while (q < lineEnd && (out[q] == ' ' || out[q] == '\t')) ++q;
                        size_t closeLen = 0;
                        while (q + closeLen < lineEnd && out[q + closeLen] == fenceChar) ++closeLen;
                        size_t trail = q + closeLen;
                        while (trail < lineEnd && (out[trail] == ' ' || out[trail] == '\t' || out[trail] == '\r')) {
                            ++trail;
                        }
                        if (closeLen == fLen && trail == lineEnd) {
                            blockEnd = lineEnd;
                            break;
                        }
                        if (lineNl == std::string::npos) break;
                        pos = lineNl + 1;
                    }
                    std::fill(out.begin() + static_cast<std::ptrdiff_t>(i),
                              out.begin() + static_cast<std::ptrdiff_t>(blockEnd), ' ');
                    i = blockEnd < n ? blockEnd + 1 : n;
                    continue;
                }
            }
        }
        // Scan inline code spans on this line.
        const size_t lineNl = out.find('\n', i);
        const size_t lineEnd = lineNl == std::string::npos ? n : lineNl;
        for (size_t j = i; j < lineEnd; ++j) {
            if (out[j] == '`') {
                const size_t close = out.find('`', j + 1);
                if (close != std::string::npos && close < lineEnd && close > j + 1) {
                    std::fill(out.begin() + static_cast<std::ptrdiff_t>(j),
                              out.begin() + static_cast<std::ptrdiff_t>(close + 1), ' ');
                    j = close;
                }
            }
        }
        i = lineNl == std::string::npos ? n : lineNl + 1;
    }
    return out;
}

size_t stripTrailingSkillPunct(const std::string& text, size_t start, size_t end) {
    while (end > start) {
        const unsigned char c = static_cast<unsigned char>(text[end - 1]);
        if (c == '.' || c == ',' || c == '!' || c == '?' || c == ';' || c == ':') {
            --end;
            continue;
        }
        // Arabic comma U+060C (D8 8C) and Arabic question mark U+061F (D8 9F).
        if (end >= start + 2 && static_cast<unsigned char>(text[end - 2]) == 0xD8 &&
            (c == 0x8C || c == 0x9F)) {
            end -= 2;
            continue;
        }
        break;
    }
    return end;
}

size_t hostNoteLeadLength(const std::string& text) {
    size_t pos = 0;
    while (pos < text.size() && text[pos] == '[') {
        const size_t nl = text.find('\n', pos);
        if (nl == std::string::npos || nl <= pos + 1 || text[nl - 1] != ']') break;
        if (nl + 1 >= text.size() || text[nl + 1] != '\n') break;
        pos = nl + 2;
    }
    return pos;
}

struct MatchedToken {
    size_t start;
    size_t end;
    std::string name;
};

std::vector<MatchedToken> findSkillCommandTokens(const std::string& typed) {
    const std::string masked = withoutCode(typed);
    std::vector<MatchedToken> matches;
    const size_t n = masked.size();
    size_t i = 0;
    while (i < n) {
        while (i < n && isAsciiSpace(static_cast<unsigned char>(masked[i]))) ++i;
        if (i >= n) break;
        const size_t start = i;
        while (i < n && !isAsciiSpace(static_cast<unsigned char>(masked[i]))) ++i;
        const size_t end = i;
        if (masked[start] != '/' || end - start < 2) continue;
        const size_t nameEnd = stripTrailingSkillPunct(masked, start + 1, end);
        if (nameEnd <= start + 1) continue;
        std::string candidate = gaia::detail::lowerAscii(masked.substr(start + 1, nameEnd - (start + 1)));
        if (!isValidSkillCommandName(candidate)) continue;
        matches.push_back({start, end, std::move(candidate)});
    }
    return matches;
}

} // namespace

namespace {
// Where gaiapy keeps project_trust.json: beside config.json.
fs::path projectTrustStore() {
    const fs::path config = paths::configFile();
    return config.empty() ? config : config.parent_path() / "project_trust.json";
}

// The store already contains the real path at approval time. Resolving
// it again would transfer trust to a directory linked there later.
std::string storedTrustKey(fs::path path) {
    std::string key = path.make_preferred().u8string();
#ifdef _WIN32
    key = gaia::detail::lowerAscii(std::move(key));
    while (key.size() > 1 && key.back() == '\\' && key[key.size() - 2] != ':') key.pop_back();
#else
    while (key.size() > 1 && key.back() == '/') key.pop_back();
#endif
    return key;
}

std::string trustKey(const fs::path& folder) {
    std::error_code ec;
    const auto absolute = fs::absolute(folder, ec);
    if (ec) return {};
    const auto resolved = fs::weakly_canonical(absolute, ec);
    return ec ? std::string() : storedTrustKey(resolved);
}

bool isCodeRepository(const fs::path& dir) {
    static const char* const vcs[] = {".git", ".hg", ".svn"};
    static const char* const manifests[] = {"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
                                            "package.json", "Cargo.toml", "go.mod", "pom.xml", "build.gradle",
                                            "build.gradle.kts", "CMakeLists.txt", "Makefile", "Gemfile",
                                            "composer.json"};
    std::error_code ec;
    for (const char* d : vcs) {
        if (fs::is_directory(dir / d, ec)) return true;
    }
    for (const char* f : manifests) {
        if (fs::is_regular_file(dir / f, ec)) return true;
    }
    return false;
}
}  // namespace

bool SkillLibrary::isRepository(const std::string& folder) {
    return !folder.empty() && isCodeRepository(fs::u8path(folder));
}

std::string SkillLibrary::projectFolder(const std::string& cwd) {
    std::error_code ec;
    const fs::path target = fs::weakly_canonical(fs::absolute(fs::u8path(cwd), ec), ec);
    const std::string home = paths::homeDir();
    const std::string homeKey = home.empty() ? "" : trustKey(fs::u8path(home));
    for (fs::path at = target;; at = at.parent_path()) {
        if (!homeKey.empty() && trustKey(at) == homeKey) break;
        if (at == at.parent_path()) break;
        if (isCodeRepository(at)) return at.u8string();
    }
    return target.u8string();
}

std::string SkillLibrary::projectRoot(const std::string& cwd) {
    const auto selected = paths::trim(getEnvVar(settingName(Setting::ProjectRoot)));
    if (selected.empty()) return projectFolder(cwd);
    const fs::path path = fs::u8path(paths::expandUser(selected));
    std::error_code ec;
    const auto root = fs::canonical(path.is_absolute() ? path : fs::u8path(cwd) / path, ec);
    if (ec || !fs::is_directory(root, ec)) {
        throw std::invalid_argument("GAIA_PROJECT_ROOT must name an existing directory: " + selected);
    }
    return root.u8string();
}

bool SkillLibrary::projectTrusted(const std::string& folder) {
    const fs::path store = projectTrustStore();
    if (store.empty()) return false;
    std::ifstream in(store, std::ios::binary);
    if (!in) return false;
    std::stringstream buf;
    buf << in.rdbuf();
    const json doc = json::parse(buf.str(), nullptr, /*allow_exceptions=*/false);
    if (doc.is_discarded() || !doc.is_object()) {
        std::cerr << "gaiacpp: ignoring " << store.u8string() << ": it is not a JSON object.\n";
        return false;
    }
    const std::string wanted = trustKey(fs::u8path(folder));
    if (wanted.empty()) return false;
    for (auto it = doc.begin(); it != doc.end(); ++it) {
        if (storedTrustKey(fs::u8path(it.key())) != wanted || !it.value().is_object()) continue;
        const auto decision = it.value().find("decision");
        return decision != it.value().end() && decision->is_string() && decision->get<std::string>() == "trusted";
    }
    return false;
}

namespace {
// Check the target of a link as well as the path in the trusted folder.
bool withinProject(const fs::path& root, const fs::path& target) {
    std::error_code ec;
    const auto resolved = fs::canonical(target, ec);
    if (ec || !credentialFileReason(resolved.u8string()).empty()) return false;
    const auto relative = resolved.lexically_relative(root.lexically_normal());
    return !relative.empty() && *relative.begin() != "..";
}
fs::path projectForSkills(const fs::path& skills) {
    const auto parent = skills.parent_path();
    return parent.filename() == ".claude" ? parent.parent_path() : skills;
}

bool withinProjectSkills(const fs::path& skills, const fs::path& target) {
    return withinProject(projectForSkills(skills), target);
}
}  // namespace

std::vector<SkillRoot> SkillLibrary::claudePluginSkillRoots(const std::string& projectDir) {
    const std::string home = paths::homeDir();
    if (home.empty()) return {};
    const fs::path claude = fs::u8path(home) / ".claude";
    const fs::path registry = claude / "plugins" / "installed_plugins.json";

    json installs = json::object();
    std::string err;
    if (!readJsonObjectKey(registry, "plugins", installs, err)) {
        warnOnce("Not listing Claude Code plugin skills: " + registry.u8string(), err);
        return {};
    }
    if (installs.empty()) return {};

    json enabled = json::object();
    std::vector<fs::path> settingsFiles = {claude / "settings.json"};
    if (!projectDir.empty()) {
        std::error_code rootError;
        const auto root = fs::weakly_canonical(fs::u8path(projectDir), rootError);
        if (rootError) {
            warnOnce("Not listing Claude Code plugin skills: " + projectDir, rootError.message());
            return {};
        }
        for (const char* name : {"settings.json", "settings.local.json"}) {
            const fs::path file = root / ".claude" / name;
            std::error_code ec;
            if (!fs::exists(file, ec) && !ec) continue;
            if (!withinProject(root, file)) {
                warnOnce("Not listing Claude Code plugin skills: " + file.u8string(),
                         "cannot resolve a permitted project settings file");
                return {};
            }
            settingsFiles.push_back(file);
        }
    }
    for (const auto& where : settingsFiles) {
        json chunk = json::object();
        if (!readJsonObjectKey(where, "enabledPlugins", chunk, err)) {
            warnOnce("Not listing Claude Code plugin skills: " + where.u8string(), err);
            return {};
        }
        for (auto it = chunk.begin(); it != chunk.end(); ++it) {
            enabled[it.key()] = it.value();
        }
    }

    std::vector<SkillRoot> roots;
    for (auto it = installs.begin(); it != installs.end(); ++it) {
        const std::string& key = it.key();
        if (!it.value().is_array()) continue;
        std::string installPath;
        for (const auto& rec : it.value()) {
            if (!rec.is_object()) continue;
            if (rec.contains("scope") && (!rec["scope"].is_string() || rec["scope"].get<std::string>() != "user")) {
                continue;
            }
            if (rec.contains("installPath") && rec["installPath"].is_string() &&
                !rec["installPath"].get<std::string>().empty()) {
                installPath = rec["installPath"].get<std::string>();
                break;
            }
        }
        if (installPath.empty()) continue;

        const fs::path base = fs::u8path(installPath);
        const fs::path manifestFile = base / ".claude-plugin" / "plugin.json";
        json manifest = json::object();
        std::error_code ec;
        if (fs::is_regular_file(manifestFile, ec)) {
            std::ifstream in(manifestFile, std::ios::binary);
            if (!in) {
                warnOnce("Skipping Claude Code plugin " + key, manifestFile.u8string() + ": could not open file");
                continue;
            }
            std::stringstream buf;
            buf << in.rdbuf();
            const json parsed = parseBoundedJsonOrDiscarded(buf.str(), kMaxConfigJsonDepth);
            if (parsed.is_discarded()) {
                warnOnce("Skipping Claude Code plugin " + key, manifestFile.u8string() + ": invalid JSON");
                continue;
            }
            if (parsed.is_object()) manifest = parsed;
        }

        const bool isEnabled = enabled.contains(key)
                                   ? jsonTruthy(enabled[key])
                                   : (manifest.contains("defaultEnabled") ? jsonTruthy(manifest["defaultEnabled"]) : true);
        if (!isEnabled) continue;

        std::string pluginName;
        const auto nameIt = manifest.find("name");
        if (nameIt != manifest.end() && !nameIt->is_null()) {
            if (!nameIt->is_string()) {
                warnOnce("Skipping Claude Code plugin " + key,
                               "its name " + nameIt->dump() + " is not lowercase letters, digits and hyphens");
                continue;
            }
            pluginName = nameIt->get<std::string>();
        }
        if (pluginName.empty()) {
            const size_t at = key.find('@');
            pluginName = at == std::string::npos ? key : key.substr(0, at);
        }
        if (!isSkillNameSegment(pluginName)) {
            warnOnce("Skipping Claude Code plugin " + key,
                           "its name '" + pluginName + "' is not lowercase letters, digits and hyphens");
            continue;
        }

        for (const auto& folder : pluginSkillFolders(base, manifest)) {
            roots.push_back(SkillRoot{"claude-import", folder.u8string(), false, true, pluginName});
        }
    }
    return roots;
}

std::vector<SkillRoot> SkillLibrary::defaultRoots(std::optional<std::string> sessionProject) {
    std::vector<SkillRoot> roots;
    const std::string exe = executableDir();
    if (!exe.empty()) roots.push_back({"agent-bundled", (fs::u8path(exe) / "skills").u8string(), true, false, ""});
    const std::string home = paths::homeDir();
    const std::string userSkills = paths::userSkills();
    if (!userSkills.empty()) {
        roots.push_back({"user", userSkills, true, false, ""});
    }
    std::error_code ec;
    const fs::path cwd = fs::current_path(ec);
    // Resolve the same root for the skill catalog and the trust decision, even in a subdirectory.
    std::string project = sessionProject ? *sessionProject : (ec ? "" : projectRoot(cwd.u8string()));
    if (sessionProject && !project.empty()) {
        const auto pinned = fs::weakly_canonical(fs::absolute(fs::u8path(project)), ec);
        if (ec) throw SkillError("Cannot resolve project at " + project + ": " + ec.message());
        project = pinned.u8string();
    }
    const fs::path projectSkills = fs::u8path(project) / ".claude" / "skills";
    const bool trustedProject = !project.empty() && projectTrusted(project);
    if (trustedProject) {
        roots.push_back({"claude-project", projectSkills.u8string(), false, true, "", true});
    } else if (!project.empty() && fs::is_directory(projectSkills, ec)) {
        static std::atomic<bool> told{false};
        if (!told.exchange(true)) {
            std::cerr << "gaiacpp: not loading the skills in " << projectSkills.u8string()
                      << ": this project folder isn't trusted. To load them, run: gaia trust add \"" << project
                      << "\"\n";
        }
    }
    if (!home.empty()) {
        roots.push_back({"claude-import", (fs::u8path(home) / ".claude" / "skills").u8string(), false, true, ""});
        for (auto& pluginRoot : claudePluginSkillRoots(trustedProject ? project : "")) {
            roots.push_back(std::move(pluginRoot));
        }
    }
    return roots;
}

SkillLibrary::SkillLibrary(std::vector<SkillRoot> roots) { setRoots(std::move(roots)); }

void SkillLibrary::setRoots(std::vector<SkillRoot> roots) {
    // Pin the project once, before discovery. Its parent may be an alias
    // (macOS /var), but .claude and every child still need containment checks.
    for (auto& root : roots) {
        if (root.label != "claude-project" || root.projectPinned || root.path.empty()) continue;
        auto skills = fs::absolute(fs::u8path(root.path));
        if (!skills.has_filename()) skills = skills.parent_path();
        const auto project = projectForSkills(skills);
        std::error_code ec;
        const auto pinned = fs::weakly_canonical(project, ec);
        if (ec) throw SkillError("Cannot resolve project skills at " + root.path + ": " + ec.message());
        root.path = (skills == project ? pinned : pinned / ".claude" / skills.filename()).u8string();
        root.projectPinned = true;
    }
    roots_ = std::move(roots);
    refresh();
}

void SkillLibrary::refresh() {
    skills_.clear();
    failures_.clear();
    shadowed_.clear();
    for (const auto& root : roots_) {
        std::error_code ec;
        const fs::path rootPath = fs::u8path(root.path);
        if (!fs::is_directory(rootPath, ec)) continue;
        const bool project = root.label == "claude-project";
        if (project && !withinProjectSkills(rootPath, rootPath)) {
            failures_.push_back(root.path + ": project skills must remain inside the trusted folder");
            continue;
        }
        std::vector<fs::path> dirs;
        const bool oneSkill = !root.plugin.empty() && fs::is_regular_file(rootPath / SKILL_FILENAME, ec);
        if (oneSkill) {
            dirs.push_back(rootPath);
        } else {
            for (const auto& entry : fs::directory_iterator(rootPath, ec)) {
                if (isInstallLeftover(entry.path().filename().u8string())) continue;
                if (entry.is_directory(ec) && fs::is_regular_file(entry.path() / "SKILL.md", ec)) {
                    if (project && (!withinProjectSkills(rootPath, entry.path()) ||
                                    !withinProjectSkills(rootPath, entry.path() / SKILL_FILENAME))) {
                        failures_.push_back(entry.path().u8string() + ": project skill source is not permitted");
                        continue;
                    }
                    dirs.push_back(entry.path());
                }
            }
            std::sort(dirs.begin(), dirs.end());
        }
        for (const auto& dir : dirs) {
            try {
                Skill s = !root.plugin.empty()
                              ? parseProjectSkillMetadata(dir.u8string(), root.label, /*readOnly=*/true,
                                                          /*checkDirectoryName=*/false)
                              : (isClaudeRoot(root.label)
                                     ? parseProjectSkillMetadata(dir.u8string(), root.label, root.readOnly)
                                     : parseSkillMetadata(dir.u8string(), root.label, root.readOnly));
                if (!root.plugin.empty()) s.name = root.plugin + ":" + s.name;
                auto it = skills_.find(s.name);
                if (it != skills_.end()) {
                    shadowed_.push_back(s.name + " (" + root.label + ") shadowed by " + it->second.root);
                    continue;
                }
                skills_.emplace(s.name, std::move(s));
            } catch (const std::exception& e) {
                failures_.push_back(dir.u8string() + ": " + e.what());
            }
        }
    }
    std::lock_guard<std::mutex> lock(loadedMutex_);
    for (auto it = loaded_.begin(); it != loaded_.end();) {
        // A different project or a formerly shadowed skill can have
        // the same name. Its predecessor's body and grants must retire.
        const auto current = skills_.find(it->first);
        if (current == skills_.end() || current->second.path != it->second.path ||
            current->second.root != it->second.root) {
            autoLoaded_.erase(it->first);
            deferred_.erase(it->first);
            userPins_.erase(it->first);
            collapsed_.erase(it->first);
            it = loaded_.erase(it);
        } else ++it;
    }
    // A folder no installed skill lives in any more is not read without asking.
    std::set<std::string> installed;
    for (const auto& [name, skill] : skills_) installed.insert(skill.directory());
    for (auto it = opened_.begin(); it != opened_.end();) {
        if (installed.count(*it)) ++it;
        else it = opened_.erase(it);
    }
}

namespace {
// Skills name the Python agent's tools; these do the same job here under another name.
bool renamedHere(const std::string& tool) {
    static const std::set<std::string> kRenamed = {
        "read_file", "write_file", "edit_file", "find_files", "search_file_content", "run_shell_command",
        "run_python", "execute_python_file", "search_web", "fetch_page", "search_code_index"};
    return kRenamed.count(tool) > 0;
}
}  // namespace

std::vector<ToolParameter> declaredParameters(const SkillTool& tool) {
    static const std::map<std::string, ToolParamType> kTypes = {
        {"string", ToolParamType::STRING}, {"integer", ToolParamType::INTEGER}, {"number", ToolParamType::NUMBER},
        {"boolean", ToolParamType::BOOLEAN}, {"array", ToolParamType::ARRAY}, {"object", ToolParamType::OBJECT}};
    std::vector<ToolParameter> out;
    for (const auto& [param, spec] : tool.parameters.items()) {
        // A skill author wrote these, so any field may be missing or of another type.
        const SkillJson& field = spec;
        const auto text = [&field](const char* key) {
            return field.contains(key) && field[key].is_string() ? field[key].get<std::string>() : std::string();
        };
        const auto type = kTypes.find(text("type"));
        out.push_back({param, type == kTypes.end() ? ToolParamType::UNKNOWN : type->second,
                       field.contains("required") && field["required"] == true, text("description")});
    }
    return out;
}

bool SkillLibrary::runsToolsOf(const Skill& skill) const {
    return !skill.isInstructionOnly() && (skill.root == "user" || skill.root == "agent-bundled") && !skill.readOnly &&
           registry_ && registry_->isEnabled("run_skill_tool");
}

std::vector<std::pair<std::string, SkillTool>> SkillLibrary::openTools() const {
    if (toolRunnerCheck_ && !toolRunnerCheck_()) return {};
    return toolsOfOpenSkills();
}

bool SkillLibrary::useCallToolForSkills() const {
    return !registry_->isListed("run_skill_tool") && registry_->isEnabled("call_tool");
}

std::vector<std::pair<std::string, SkillTool>> SkillLibrary::toolsOfOpenSkills() const {
    std::vector<std::pair<std::string, SkillTool>> out;
    const auto open = loadedDirectories();
    std::lock_guard<std::mutex> lock(loadedMutex_);
    for (const auto& [name, skill] : skills_) {
        if (!runsToolsOf(skill) || std::find(open.begin(), open.end(), skill.directory()) == open.end()) continue;
        for (const auto& tool : skill.gaia.tools) out.emplace_back(name, tool);
    }
    return out;
}

std::string SkillLibrary::skillToolHint(const std::string& name) const {
    {
        // A small model often calls the skill itself, as if it were a tool.
        std::string skillName = name;
        std::replace(skillName.begin(), skillName.end(), '_', '-');
        std::lock_guard<std::mutex> lock(loadedMutex_);
        const auto skill = skills_.find(skillName);
        if (skill != skills_.end() && offered(skill->second) && registry_ && registry_->isEnabled("load_skill")) {
            return "It is a skill, not a tool: call load_skill with name=" + skillName + ", then follow what it returns.";
        }
    }
    if (toolRunnerCheck_ && !toolRunnerCheck_()) return "";
    const auto open = loadedDirectories();  // the list run_skill_tool checks
    std::string hint;
    std::lock_guard<std::mutex> lock(loadedMutex_);
    for (const auto& [skillName, skill] : skills_) {
        if (std::find(open.begin(), open.end(), skill.directory()) == open.end() || !runsToolsOf(skill)) continue;
        for (const auto& tool : skill.gaia.tools) {
            if (name != tool.name && name != skillName + "/" + tool.name) continue;
            // Several open skills can declare the same bare name. Never pick one by map order.
            if (!hint.empty()) return "";
            std::string parameters;
            for (const auto& [parameter, spec] : tool.parameters.items()) {
                const bool required = spec.is_object() && spec.contains("required") && spec["required"] == true;
                parameters += (parameters.empty() ? "" : ", ") + (required ? parameter : "[" + parameter + "]");
            }
            hint = "It belongs to the " + skillName + " skill: ";
            hint += useCallToolForSkills() ? "call_tool: name=" + skillName + "/" + tool.name
                                           : "call run_skill_tool with skill=" + skillName + ", tool=" + tool.name;
            hint += ", arguments={" + parameters + "}.";
        }
    }
    return hint;
}

std::string SkillLibrary::toolsNotice(const Skill& skill) const {
    std::string names;
    std::set<std::string> builtIn;
    if (registry_) {
        for (const auto& tool : skill.gaia.tools) {
            if (registry_->hasTool(tool.name) && registry_->isEnabled(tool.name)) builtIn.insert(tool.name);
        }
        for (const auto& tool : skill.gaia.toolsRequired) {
            if (renamedHere(tool) || registry_->hasTool(tool)) continue;
            names += (names.empty() ? "" : ", ") + tool;
        }
    }
    std::string notice = skill.missingToolsNotice(builtIn);
    const bool hasRunner = runsToolsOf(skill);
    if (hasRunner && toolRunnerCheck_ && !toolRunnerCheck_()) {
        notice = "Internet access is off for this chat. This skill's Python tools are unavailable while it is off. "
                 "Do not run tools.py yourself. Use the rest of the instructions with the tools you have.";
    } else if (hasRunner) {
        if (useCallToolForSkills()) {
            notice = "This skill's Python tools are not in your tool list. Run one with call_tool: name=" +
                     skill.name + "/<tool>, arguments=<that tool's own arguments>.";
        } else {
            notice = "For this skill's Python tools call run_skill_tool with skill=" + skill.name +
                     ", tool=<bare name>, arguments=<object>.";
        }
        notice += " GAIA asks the user when a call needs it. "
                  "If refused, do not run tools.py yourself. Declared tools:";
        for (const auto& tool : skill.gaia.tools) notice += "\n" + tool.toJson().dump();
    }
    if (names.empty()) return notice;
    if (!notice.empty()) notice += "\n\n";
    return notice + "IMPORTANT: these instructions name tools that do not exist in this agent: " + names +
           ". If one of your own tools does the same job, use it. Otherwise that step can't run: don't look "
           "on this computer for the tool or for another program to stand in for it, and don't install one. "
           "Do the part you can. If the request itself needs a missing tool, stop there and say in a "
           "sentence or two which tool is missing.";
}

std::string SkillLibrary::cannotOffer(const Skill& skill) const {
    const auto& needed = skill.gaia.toolsRequired;
    if (!registry_ || needed.empty()) return "";
    // Listed, it would only cost a failed load.
    const bool compact = compact_;
    const auto& tierWithheld = compactWithheldTools();
    for (const auto& tool : needed) {
        // Only the PC or the model's tier blocks a skill: one the chat's memory switch turns off doesn't.
        const bool offForTier = compact &&
                                std::find(tierWithheld.begin(), tierWithheld.end(), tool) != tierWithheld.end() &&
                                registry_->hasTool(tool) && !registry_->isEnabled(tool);
        if (registry_->isWithheld(tool) || offForTier) {
            return "it needs " + tool + ", which this model is not offered";
        }
    }
    if (!compact) return "";
    const bool runsAny = std::any_of(needed.begin(), needed.end(), [this](const std::string& tool) {
        return renamedHere(tool) || registry_->hasTool(tool);
    });
    if (runsAny) return "";
    std::string names;
    for (const auto& tool : needed) names += (names.empty() ? "" : ", ") + tool;
    return "it needs " + names + ", and this agent has none of them";
}

std::string SkillLibrary::instructionsFor(const Skill& skill, const std::string& body) const {
    std::string notice = toolsNotice(skill);
    const auto available = [this](const std::string& name, bool listed) {
        const auto* tool = registry_ ? registry_->findTool(name) : nullptr;
        return tool && tool->listed == listed && tool->enabled && tool->policy != ToolPolicy::DENY &&
               !registry_->isWithheld(name);
    };
    if (available("call_tool", true) && available("search_tools", true)) {
        std::set<std::string> held;
        const auto consider = [&](const std::string& name) {
            if (available(name, false)) held.insert(name);
        };
        for (const auto& name : skill.gaia.toolsRequired) consider(name);
        for (const auto& tool : skill.gaia.tools) consider(tool.name);

        // A skill can mention an optional tool without requiring it on every agent.
        // Scan once for exact names. Common words like "remember" need backticks.
        const auto identifier = [](unsigned char c) { return std::isalnum(c) || c == '_' || c == '-'; };
        for (size_t i = 0; i < body.size();) {
            if (!identifier(body[i])) {
                ++i;
                continue;
            }
            const size_t start = i;
            while (i < body.size() && identifier(body[i])) ++i;
            const std::string word = body.substr(start, i - start);
            const bool quoted = start > 0 && body[start - 1] == '`' && i < body.size() && body[i] == '`';
            if (quoted || word.find('_') != std::string::npos) consider(word);
        }
        if (!held.empty()) {
            // A partial argument list can hide a required field. Leave the whole schema to search_tools.
            constexpr size_t kArgumentBytesPerTool = 96;
            constexpr size_t kArgumentBytesPerSkill = 256;
            const auto argumentsFor = [&](const ToolInfo& tool, size_t room) -> std::string {
                std::string args;
                for (const auto& p : tool.parameters) {
                    if (p.type == ToolParamType::UNKNOWN || p.name.empty() || p.name.size() > room ||
                        !std::all_of(p.name.begin(), p.name.end(), identifier)) return {};
                    args += (args.empty() ? "(" : ", ") + p.name + (p.required ? "" : "?");
                    if (args.size() >= room) return {};
                }
                return args.empty() ? "" : args + ")";
            };
            size_t room = kArgumentBytesPerSkill;
            std::vector<std::string> names(held.begin(), held.end());
            for (auto& name : names) {
                const auto args = argumentsFor(*registry_->findTool(name), (std::min)(room, kArgumentBytesPerTool));
                name += args;
                room -= args.size();
            }
            if (!notice.empty()) notice += "\n\n";
            notice += "Additional tools available through call_tool include ";
            const auto calls = detail::join(names, ", ");
            notice += calls;
            if (calls.find('?') != std::string::npos) notice += ". A ? marks an optional argument";
            notice += ". When a step calls for one, use call_tool(name, arguments). Check parameters with search_tools "
                      "as needed. Respect any instructions to avoid a tool. Normal approvals still apply.";
        }
    }
    return notice.empty() ? body : notice + "\n\n" + body;
}

std::string SkillLibrary::renderPrompt() const {
    return renderPromptWithStatus(nullptr);
}

// Collect the status while rendering so overlays, notices and estimates describe
// the same prompt. Instructions returned by load_skill live in history only.
std::string SkillLibrary::renderPromptWithStatus(json* status) const {
    std::ostringstream out;
    bool any = false;
    std::string off;
    std::lock_guard<std::mutex> lock(loadedMutex_);
    // The catalog and its token estimate must agree, even when a run disables loading.
    const auto* loader = registry_ ? registry_->findTool("load_skill") : nullptr;
    const bool catalog = catalogEnabled_ && (!registry_ || (loader && loader->enabled &&
        loader->policy != ToolPolicy::DENY && !registry_->isWithheld("load_skill")));
    for (const auto& [name, skill] : skills_) {
        if (!catalog) break;
        if (!offered(skill)) continue;
        const Standing standing = standingOf(skill);
        if (standing.off) off += (off.empty() ? "" : ", ") + name;
        if (standing.hidden) continue;
        if (!any) out << (briefCatalog_ && !combiningHeader_ ? kBriefCatalogHeader : kCatalogHeader) << "\n";
        any = true;
        out << "- " << name << ": "
            << (briefCatalog_ ? firstSentence(skill.description) : catalogDescription(skill.description));
        if (collapsed_.count(name)) out << " (previously loaded; call load_skill to reopen)";
        if (deferred_.count(name)) out << " (call load_skill for instructions this turn)";
        if (!standing.note.empty()) out << " (" << standing.note << ")";
        out << "\n";
    }
    // Unnamed, the model guesses at another tool, such as GitHub for a tracker's tickets.
    if (!off.empty()) {
        out << "Skills the user turned off, which you can't use: " << off
            << ". When a request is for one of these, use a skill listed above if it covers the same service. If none "
               "does, don't guess at another tool: tell the user the skill is turned off and that they can turn it on "
               "in Skills.\n";
    }
    for (const auto& [name, skill] : loaded_) {
        // Turned off after it was loaded: its instructions leave the prompt too.
        if (standingOf(skill).hidden) continue;
        const bool active = !deferred_.count(name);
        const auto body = active ? instructionsFor(skill, learnedBody(skill, nullptr)) : std::string{};
        if (status) {
            (*status)["loaded"].push_back({{"name", name}, {"description", skill.description},
                                          {"security_tier", skill.securityTier()},
                                          {"prompt_tokens_estimate", active ? estimateTokens(body) : 0},
                                          {"active_this_turn", active}});
        }
        if (!active) continue;
        out << "\n==== SKILL: " << name << " (loaded) ====\n";
        if (!skill.directory().empty()) {
            out << "Skill directory: " << skill.directory()
                << " (resolve relative paths in these instructions against it)\n";
        }
        out << body << "\n";
    }
    if (status) {
        (*status)["loaded_count"] = loaded_.size();
        for (const auto& [name, skill] : skills_) {
            if (loaded_.count(name) || !cannotOffer(skill).empty()) continue;
            const bool opened = opened_.count(skill.directory()) != 0;
            (*status)[opened ? "opened_in_chat" : "installed_not_loaded"].push_back(name);
        }
    }
    return out.str();
}

// ---------------------------------------------------------------------------
// skill-lock.json: what an install recorded, checked again on every load.
// The format, the checks and the wording are gaia.skills.lock / drift / tiers.
// ---------------------------------------------------------------------------

namespace {

constexpr const char* kLockFilename = "skill-lock.json";
constexpr int kLockSchemaVersion = 1;
// AUDIT_ENGINE and LEGACY_DIGEST_ENGINE in gaia/skills/audit/findings.py.
constexpr const char* kAuditEngine = "gaia-skill-audit/0.2.0";
constexpr const char* kLegacyDigestEngine = "gaia-skill-audit/0.1.0";
constexpr const char* kSourceHub = "hub";
constexpr const char* kSourceLocal = "local";
constexpr const char* kUserRoot = "user";
constexpr const char* kLowestTier = "experimental";
const char* const kTierOrder[] = {"experimental", "community", "verified"};

int tierRank(const std::string& tier) {
    for (int i = 0; i < 3; ++i) {
        if (tier == kTierOrder[i]) return i;
    }
    return -1;
}

int requireTierRank(const std::string& tier) {
    const int rank = tierRank(tier);
    if (rank < 0) {
        throw SkillValidationError("Unknown security tier '" + tier +
                                   "'. Valid tiers: community, experimental, verified. See " +
                                   FORMAT_DOCS_URL + "#security-tiers");
    }
    return rank;
}

/// The lower of the tier a skill claims and the tier its signature earned.
std::string effectiveTier(const std::string& claimed, const std::string& attested) {
    return requireTierRank(claimed) <= requireTierRank(attested) ? claimed : attested;
}

/// The `<domain>:<level>` grants a tier may declare; nullptr for no limit (verified).
const std::set<std::string>* tierCeiling(const std::string& tier) {
    static const std::set<std::string> experimental = {"network:read", "scratch:write"};
    static const std::set<std::string> community = {"network:read", "network:write", "mcp:connect",
                                                    "shell:execute", "program:run",  "scratch:write"};
    const int rank = requireTierRank(tier);
    return rank == 0 ? &experimental : rank == 1 ? &community : nullptr;
}

struct Grant {
    std::string pair;  // <domain>:<level>
    std::string text;  // as Python prints it, scope included
    bool grantsNothing = false;
};

Grant parseGrant(const std::string& raw) {
    const std::string whole = gaia::detail::trimAllSpace(raw);
    const size_t first = whole.find(':');
    const size_t second = first == std::string::npos ? std::string::npos : whole.find(':', first + 1);
    const std::string domain = gaia::detail::trimAllSpace(whole.substr(0, first));
    const std::string level = first == std::string::npos
                                  ? ""
                                  : gaia::detail::trimAllSpace(whole.substr(first + 1, second == std::string::npos
                                                                                           ? std::string::npos
                                                                                           : second - first - 1));
    const std::string scope =
        second == std::string::npos ? "" : gaia::detail::trimAllSpace(whole.substr(second + 1));
    Grant grant;
    grant.pair = domain + ":" + level;
    grant.text = scope.empty() ? grant.pair : grant.pair + ":" + scope;
    grant.grantsNothing = level == "none";
    return grant;
}

/// Python's enforce_tier_ceiling: throws when a declared permission is above `tier`'s ceiling.
void enforceTierCeiling(const std::vector<std::string>& permissions, const std::string& tier,
                        const std::string& skillName) {
    const std::set<std::string>* allowed = tierCeiling(tier);
    if (!allowed) return;
    std::vector<Grant> over;
    for (const auto& raw : permissions) {
        Grant grant = parseGrant(raw);
        if (!grant.grantsNothing && allowed->count(grant.pair) == 0) over.push_back(std::move(grant));
    }
    if (over.empty()) return;

    std::vector<std::string> declared;
    for (const auto& grant : over) declared.push_back(grant.text);
    std::string higher = "verified";
    for (const char* candidate : kTierOrder) {
        const std::set<std::string>* ceiling = tierCeiling(candidate);
        if (!ceiling || std::all_of(over.begin(), over.end(),
                                    [&](const Grant& g) { return ceiling->count(g.pair) > 0; })) {
            higher = candidate;
            break;
        }
    }
    throw SkillError("Skill '" + skillName + "' declares permission(s) above the '" + tier +
                     "' ceiling: " + gaia::detail::join(declared, ", ") + ". This tier allows only " +
                     gaia::detail::join(std::vector<std::string>(allowed->begin(), allowed->end()), ", ") +
                     ". Install a published copy signed at '" + higher +
                     "' or higher instead. See " + FORMAT_DOCS_URL + "#security-tiers");
}

/// Python's refuse_unbridged_permissions: a capability nothing here could hold a skill to is refused,
/// not loaded unenforced.
void refuseUnenforcedPermissions(const std::vector<std::string>& permissions, const std::string& skillName) {
    static const std::set<std::string> local = {"database", "desktop", "env", "filesystem"};
    std::vector<std::string> declared;
    bool wholeShell = false;
    for (const auto& raw : permissions) {
        const Grant grant = parseGrant(raw);
        if (grant.grantsNothing) continue;
        const bool bareShell = grant.pair == "shell:execute" && grant.text == grant.pair;
        if (!bareShell && !local.count(grant.pair.substr(0, grant.pair.find(':')))) continue;
        wholeShell = wholeShell || bareShell;
        declared.push_back(grant.text);
    }
    if (declared.empty()) return;
    if (wholeShell) {
        throw SkillError("Skill '" + skillName + "' declares " + gaia::detail::join(declared, ", ") +
                         ", which asks for the whole shell. GAIA grants shell access one binary at a time: scope it to "
                         "the CLI the skill actually runs, e.g. 'shell:execute:gh'. See " + FORMAT_DOCS_URL +
                         "#permission-model");
    }
    throw SkillError("Skill '" + skillName + "' declares local-capability permission(s): " +
                     gaia::detail::join(declared, ", ") +
                     ". GAIA has no sandbox that could hold a skill to them, so it is refused rather than loaded "
                     "without enforcement. To load it now, drop those permissions and use the agent's own tools for "
                     "local access. See " + FORMAT_DOCS_URL + "#permission-model");
}

struct LockEntry {
    std::string name;
    std::string version;
    std::string source = kSourceHub;
    std::string contentDigest;
    std::string installedTier;
    std::string digestEngine;
    std::string path;
    bool captured = false;
};

struct SkillLock {
    fs::path file;
    std::map<std::string, LockEntry> entries;
    SkillJson skills = SkillJson::object();  // every entry as written, for a rewrite
};

/// A lock value as Python's `str(value or "")` reads it.
std::string lockText(const json& entry, const char* key) {
    const auto it = entry.find(key);
    if (it == entry.end() || !jsonTruthy(*it)) return "";
    return it->is_string() ? it->get<std::string>() : it->dump();
}

// The OS lock on <file>.lock that gaia.utils.file_lock takes around every read and write.
class LockFileGuard {
public:
    /// A reader goes on without the lock when its file can't be created (a read-only folder).
    LockFileGuard(const fs::path& target, bool reading) {
        const fs::path lockPath = fs::u8path(target.u8string() + ".lock");
#ifdef _WIN32
        fd_ = _wopen(lockPath.c_str(), _O_RDWR | _O_CREAT, _S_IREAD | _S_IWRITE);
#else
        fd_ = ::open(lockPath.c_str(), O_RDWR | O_CREAT, 0600);
#endif
        if (fd_ < 0) {
            if (reading) return;
            throw SkillError("Can't create " + lockPath.u8string() + ": " + std::strerror(errno) +
                             ". Check that the skills folder is writable.");
        }
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(10);
        while (!tryLock()) {
            if (std::chrono::steady_clock::now() >= deadline) {
                closeFd();
                throw SkillError("Timed out waiting for " + lockPath.u8string() +
                                 ": another GAIA process is changing the installed skills. "
                                 "Try again once it finishes.");
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
        }
    }
    ~LockFileGuard() {
        if (fd_ < 0) return;
#ifdef _WIN32
        _lseek(fd_, 0, SEEK_SET);
        _locking(fd_, _LK_UNLCK, 1);
#else
        ::flock(fd_, LOCK_UN);
#endif
        closeFd();
    }
    LockFileGuard(const LockFileGuard&) = delete;
    LockFileGuard& operator=(const LockFileGuard&) = delete;

private:
    bool tryLock() {
#ifdef _WIN32
        _lseek(fd_, 0, SEEK_SET);
        return _locking(fd_, _LK_NBLCK, 1) == 0;
#else
        return ::flock(fd_, LOCK_EX | LOCK_NB) == 0;
#endif
    }
    void closeFd() {
#ifdef _WIN32
        _close(fd_);
#else
        ::close(fd_);
#endif
        fd_ = -1;
    }
    int fd_ = -1;
};

/// Parse the lock under `root`. A missing file is an empty lock; an unreadable one throws.
SkillLock parseSkillLock(const fs::path& root) {
    SkillLock lock;
    lock.file = root / kLockFilename;
    const std::string where = lock.file.u8string();
    std::error_code ec;
    if (!fs::is_regular_file(lock.file, ec)) return lock;

    const auto unreadable = [&](const std::string& why) {
        return SkillValidationError(
            "Skill lock " + where + " is not readable JSON: " + why +
            ". Fix the file, or delete it and re-run 'gaia skill install' for each skill you want "
            "tracked — GAIA will not silently discard the provenance of skills that are still "
            "installed.");
    };
    std::ifstream in(lock.file, std::ios::binary);
    if (!in) {
        if (!fs::exists(lock.file, ec)) return lock;
        throw unreadable("could not open the file");
    }
    std::stringstream buf;
    buf << in.rdbuf();
    json doc;
    try {
        doc = parseBoundedJson(buf.str(), kMaxConfigJsonDepth);
    } catch (const json::exception& e) {
        throw unreadable(e.what());
    }
    if (!doc.is_object()) {
        throw SkillValidationError("Skill lock " + where + " must contain a JSON object with a 'skills' map.");
    }
    const auto schema = doc.find("schema_version");
    if (schema != doc.end() && !(schema->is_number() && schema->get<double>() == kLockSchemaVersion)) {
        throw SkillValidationError("Skill lock " + where + " is schema v" +
                                   (schema->is_string() ? schema->get<std::string>() : schema->dump()) +
                                   "; this GAIA build reads v" + std::to_string(kLockSchemaVersion) +
                                   ". Upgrade GAIA, or delete the lock and reinstall your skills.");
    }
    const auto skills = doc.find("skills");
    if (skills == doc.end() || !jsonTruthy(*skills)) return lock;
    if (!skills->is_object()) {
        throw SkillValidationError("Skill lock " + where + ": 'skills' must be an object keyed by skill name.");
    }
    for (auto it = skills->begin(); it != skills->end(); ++it) {
        const json& raw = it.value();
        if (!raw.is_object()) {
            throw SkillValidationError(where + ": every entry of 'skills' must be a JSON object.");
        }
        LockEntry entry;
        entry.name = lockText(raw, "name");
        entry.version = lockText(raw, "version");
        if (entry.name.empty() || entry.version.empty()) {
            throw SkillValidationError(where + ": a lock entry is missing 'name' and/or 'version'. Delete " +
                                       kLockFilename + " and reinstall to rebuild it.");
        }
        if (raw.contains("source")) entry.source = lockText(raw, "source");
        entry.contentDigest = lockText(raw, "content_digest");
        entry.installedTier = lockText(raw, "installed_tier");
        entry.digestEngine = lockText(raw, "digest_engine");
        entry.path = lockText(raw, "path");
        entry.captured = raw.contains("captured") && jsonTruthy(raw["captured"]);
        lock.entries.emplace(it.key(), std::move(entry));
    }
    // Parsed a second time in file order, so a rewrite keeps each entry as Python wrote it.
    lock.skills = SkillJson::parse(buf.str()).at("skills");
    return lock;
}

SkillLock readSkillLock(const fs::path& root, bool app = false) {
    std::error_code ec;
    if (!fs::is_regular_file(root / kLockFilename, ec)) {
        SkillLock lock;
        lock.file = root / kLockFilename;
        return lock;
    }
    const LockFileGuard guard(root / kLockFilename, /*reading=*/true);
    try {
        return parseSkillLock(root);
    } catch (const SkillValidationError& e) {
        if (!app) throw;
        warnOnce("Cannot verify installed skills", e.what());
        throw SkillValidationError("GAIA couldn't read the installation record for these skills. "
                                   "Keep the files intact and report the problem before using them.");
    }
}

/// Now in UTC, as Python's datetime.isoformat(timespec="seconds") writes it.
std::string utcNow() {
    const std::time_t now = std::time(nullptr);
    std::tm parts{};
#ifdef _WIN32
    gmtime_s(&parts, &now);
#else
    gmtime_r(&now, &parts);
#endif
    char text[32];
    std::strftime(text, sizeof(text), "%Y-%m-%dT%H:%M:%S+00:00", &parts);
    return text;
}

/// Write `lock.skills` back the way SkillLock.save does. The caller holds the LockFileGuard.
void saveSkillLock(const SkillLock& lock) {
    std::vector<std::string> names;
    for (auto it = lock.skills.begin(); it != lock.skills.end(); ++it) names.push_back(it.key());
    std::sort(names.begin(), names.end());
    SkillJson skills = SkillJson::object();
    for (const auto& name : names) skills[name] = lock.skills.at(name);
    SkillJson document = SkillJson::object();
    document["schema_version"] = kLockSchemaVersion;
    document["generated_at"] = utcNow();
    document["skills"] = std::move(skills);

    const fs::path tmp = fs::u8path(lock.file.u8string() + "." + secureRandomHex(8) + ".tmp");
    {
        std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
        out << document.dump(2, ' ', /*ensure_ascii=*/true) << "\n";
        out.flush();
        if (!out) {
            std::error_code ec;
            fs::remove(tmp, ec);
            throw SkillError("Can't write " + tmp.u8string() + ". Check free space and that the skills folder "
                             "is writable.");
        }
    }
    const std::string why = gaia::detail::replaceFile(tmp, lock.file);
    if (!why.empty()) throw SkillError("Can't replace " + lock.file.u8string() + ": " + why + ".");
}

/// Python's PurePath.suffix of a file name.
std::string fileSuffix(const std::string& name) {
    const size_t dot = name.rfind('.');
    return dot == std::string::npos || dot == 0 || dot + 1 == name.size() ? "" : name.substr(dot);
}

/// Python's content_digest (or legacy_content_digest) of a skill folder.
std::string digestSkillFolder(const fs::path& directory, bool legacyRule) {
    static const std::set<std::string> skippedFolders = {"__pycache__", ".git", ".mypy_cache", ".pytest_cache",
                                                         ".ruff_cache"};
    static const std::set<std::string> legacySkippedSuffixes = {".pyc", ".pyo", ".so", ".zip"};
    std::vector<std::pair<std::string, fs::path>> files;
    std::error_code ec;
    for (fs::recursive_directory_iterator it(directory, ec), end; !ec && it != end; it.increment(ec)) {
        std::error_code statEc;
        // A link is never hashed: its target is outside what the install copied.
        if (!fs::is_regular_file(it->symlink_status(statEc)) || statEc) continue;
        const fs::path relative = it->path().lexically_relative(directory);
        bool skipped = false;
        for (const auto& part : relative) {
            const std::string leaf = part.u8string();
            if (skippedFolders.count(leaf) || (legacyRule && leaf == "node_modules")) skipped = true;
        }
        if (legacyRule && legacySkippedSuffixes.count(fileSuffix(relative.filename().u8string()))) skipped = true;
        if (!skipped) files.emplace_back(relative.generic_u8string(), it->path());
    }
    if (ec) throw SkillError("Can't read the files in " + directory.u8string() + ": " + ec.message());
    std::sort(files.begin(), files.end());

    Sha256 digest;
    for (const auto& [relative, path] : files) {
        std::ifstream in(path, std::ios::binary);
        if (!in) throw SkillError("Can't read " + path.u8string() + " to check it against " + kLockFilename + ".");
        std::stringstream buf;
        buf << in.rdbuf();
        const std::string bytes = buf.str();
        const std::string length = std::to_string(bytes.size());
        digest.update(relative.data(), relative.size());
        digest.update("\0", 1);
        digest.update(length.data(), length.size());
        digest.update("\0", 1);
        digest.update(bytes.data(), bytes.size());
    }
    return "sha256:" + digest.hex();
}

struct Drift {
    bool fatal = false;
    std::string summary;
    std::string remediation;
};

/// Whether the lock says a signature earned this skill more than the lowest tier.
bool isAttested(const LockEntry& entry) {
    if (entry.source != kSourceHub) return false;
    const int rank = tierRank(entry.installedTier.empty() ? kLowestTier : entry.installedTier);
    return rank != 0;
}

std::string driftRemediation(const LockEntry& entry, bool fatal) {
    if (fatal) {
        return "Reinstall the attested copy with 'gaiacpp skills install " + entry.name +
               "'. If you meant to edit it, 'gaiacpp skills remove " + entry.name +
               "' then 'gaia skill import <dir>' re-stamps it '" + kLowestTier +
               "' — a modified skill cannot keep the tier its signature earned.";
    }
    const std::string undo =
        entry.source == kSourceHub
            ? "reinstall with 'gaiacpp skills install " + entry.name + "' or remove it with 'gaiacpp skills remove " +
                  entry.name + "'"
            : "inspect " + (entry.path.empty() ? entry.name : entry.path) + " and restore it from your own copy";
    return "If you made this change, record it with 'gaia skill lock --relock'. If you did not, " + undo + ".";
}

/// Python's check_skill: every difference between a lock entry and the skill on disk.
std::vector<Drift> lockDrifts(const LockEntry& entry, const Skill& skill, const fs::path& directory) {
    std::vector<Drift> found;
    const bool attested = isAttested(entry);

    const std::string version = skill.version.value_or("");
    if (!entry.version.empty() && !version.empty() && version != entry.version) {
        found.push_back({attested,
                         std::string(kLockFilename) + " records version " + entry.version + ", but the installed " +
                             SKILL_FILENAME + " declares " + version + ".",
                         driftRemediation(entry, attested)});
    }

    if (entry.source == kSourceHub && !entry.installedTier.empty() && skill.securityTier() != entry.installedTier) {
        const bool raised = tierRank(skill.securityTier()) > tierRank(entry.installedTier);
        const bool fatal = raised || attested;
        found.push_back({fatal,
                         std::string("The installed ") + SKILL_FILENAME + " now claims security tier '" +
                             skill.securityTier() + "' — " + (raised ? "above" : "below") + " the '" +
                             entry.installedTier + "' that install enforced from its signature.",
                         driftRemediation(entry, fatal)});
    }

    if (entry.contentDigest.empty()) {
        found.push_back(
            {false,
             std::string(kLockFilename) + " has no content digest for '" + entry.name +
                 "', so its files cannot be checked for tampering.",
             attested ? "This entry predates digest recording. Reinstall it with 'gaiacpp skills install " + entry.name +
                            "' to record a digest of the verified download. 'gaia skill lock "
                            "--relock' refuses to stamp one over bytes no signature covered."
                      : std::string("This entry predates digest recording. Record it with 'gaia skill lock "
                                    "--relock'.")});
        return found;
    }
    if (digestSkillFolder(directory, false) == entry.contentDigest) return found;

    const std::string recorded = entry.digestEngine.empty() ? kLegacyDigestEngine : entry.digestEngine;
    if (recorded == kLegacyDigestEngine && digestSkillFolder(directory, true) == entry.contentDigest) {
        const std::string remedy =
            entry.source == kSourceHub
                ? "'gaiacpp skills install " + entry.name + "'"
                : entry.captured ? "'gaia skill lock --relock' then 'gaia skill promote " + entry.name + "'"
                                 : std::string("'gaia skill lock --relock'");
        found.push_back({false,
                         "'" + entry.name + "' was checked by an older GAIA (" + recorded +
                             "). Its files are unchanged, but this GAIA (" + kAuditEngine +
                             ") also checks compiled modules, archives and node_modules, so it needs "
                             "re-auditing. Its code is off until then.",
                         "Run " + remedy + " to re-check it under this version's rules."});
        return found;
    }
    found.push_back({attested,
                     "The files in " + directory.u8string() +
                         " no longer hash to the digest recorded at install — something was added, removed, or "
                         "edited.",
                     driftRemediation(entry, attested)});
    return found;
}

/// Python's assert_no_fatal_drift: refuse a signature-backed skill that changed after install.
void refuseFatalDrift(const SkillLock& lock, const Skill& skill, const fs::path& directory, bool app) {
    const auto entry = lock.entries.find(skill.name);
    if (entry == lock.entries.end()) return;
    std::string detail;
    std::string remediation;
    for (const Drift& drift : lockDrifts(entry->second, skill, directory)) {
        if (!drift.fatal) {
            warnOnce("Skill '" + skill.name + "' drifted from the lock", drift.summary + " " + drift.remediation);
            continue;
        }
        if (remediation.empty()) remediation = drift.remediation;
        detail += (detail.empty() ? "" : " ") + drift.summary;
    }
    if (detail.empty()) return;
    if (app) {
        warnOnce("Refusing to load skill '" + skill.name + "'", detail + " " + remediation);
        throw SkillError("GAIA blocked '" + skill.name + "' because it changed after installation. "
                         "Reinstall it from a trusted source before using it again.");
    }
    throw SkillError("Refusing to load skill '" + skill.name + "': it no longer matches " + kLockFilename + ". " +
                     detail +
                     " It was installed at a signature-backed tier, so these are not the bytes that were "
                     "verified, and the tier badge no longer means anything. " +
                     remediation + " Inspect the full picture with 'gaia skill lock --check'.");
}

/// The tier an install record bounds `skill` to. A skill with no record is taken at its own claim.
std::optional<std::string> heldTierIn(const SkillLock& lock, const Skill& skill) {
    const auto entry = lock.entries.find(skill.name);
    if (entry == lock.entries.end()) return std::nullopt;
    if (entry->second.source == kSourceLocal || entry->second.installedTier.empty()) return std::nullopt;
    return effectiveTier(skill.securityTier(), entry->second.installedTier);
}

/// Whether the tier recorded when the skill was added allows `pair`, whatever its SKILL.md claims now.
/// A skill with no record is taken at its own claim; a record that can't be read allows nothing.
bool recordedTierAllows(const Skill& skill, const std::string& pair) {
    try {
        const SkillLock lock = readSkillLock(fs::u8path(skill.directory()).parent_path());
        const auto entry = lock.entries.find(skill.name);
        if (entry == lock.entries.end() || entry->second.installedTier.empty()) return true;
        const std::set<std::string>* ceiling =
            tierCeiling(effectiveTier(skill.securityTier(), entry->second.installedTier));
        return !ceiling || ceiling->count(pair) > 0;
    } catch (const SkillError&) {
        return false;
    }
}

/// Drift for an installed skill, then the ceiling of the tier it was installed at.
void checkAgainstLock(const Skill& skill, bool app) {
    if (skill.directory().empty()) return;
    const fs::path directory = fs::u8path(skill.directory());
    const SkillLock lock = readSkillLock(directory.parent_path(), app);
    if (skill.root == kUserRoot) refuseFatalDrift(lock, skill, directory, app);
    const std::optional<std::string> tier = heldTierIn(lock, skill);
    if (tier) enforceTierCeiling(skill.gaia.permissions, *tier, skill.name);
}

}  // namespace

std::string skillContentDigest(const std::string& directory) {
    return digestSkillFolder(fs::u8path(directory), /*legacyRule=*/false);
}

std::optional<std::string> SkillLibrary::heldTier(const Skill& skill) {
    if (skill.directory().empty()) return std::nullopt;
    return heldTierIn(readSkillLock(fs::u8path(skill.directory()).parent_path()), skill);
}

Skill SkillLibrary::loadFull(const std::string& name) const {
    auto it = skills_.find(name);
    if (it == skills_.end()) {
        std::string known;
        for (const auto& [n, _] : skills_) known += (known.empty() ? "" : ", ") + n;
        throw SkillError("No installed skill named '" + name + "'. Installed: " +
                         (known.empty() ? "none" : known) + ".");
    }
    const Skill& s = it->second;
    if (s.root == "claude-project") {
        const fs::path dir = fs::u8path(s.directory());
        const auto skills = dir.parent_path();
        if (!withinProjectSkills(skills, dir) || !withinProjectSkills(skills, dir / SKILL_FILENAME)) {
            throw SkillError("Cannot load '" + name + "': project skill source is not permitted.");
        }
    }
    const bool isPlugin = s.name.find(':') != std::string::npos;
    Skill full = isPlugin ? parseProjectSkillFile(s.directory(), s.root, /*readOnly=*/true,
                                                  /*checkDirectoryName=*/false)
                          : (isClaudeRoot(s.root) ? parseProjectSkillFile(s.directory(), s.root, s.readOnly)
                                                  : parseSkillFile(s.directory(), s.root, s.readOnly));
    if (isPlugin) full.name = s.name;
    refuseUnenforcedPermissions(full.gaia.permissions, full.name);
    checkAgainstLock(full, appGuidance_);
    return full;
}

std::string SkillLibrary::learnedBody(const Skill& authored, size_t* applied) const {
    if (applied) *applied = 0;
    if (!resolver_) return authored.body;
    try {
        ResolvedSkill resolved = resolver_(authored);
        if (applied) *applied = resolved.applied.size();
        return resolved.body;
    } catch (const std::exception& e) {
        // The skill still loads as written: losing its instructions would be worse than losing a correction.
        std::cerr << "gaia: learned changes to skill '" << authored.name << "' were not applied: " << e.what()
                  << std::endl;
        return authored.body;
    }
}

Skill SkillLibrary::loadEffective(const std::string& name, size_t* applied) const {
    Skill s = loadFull(name);
    s.body = learnedBody(s, applied);
    return s;
}

void SkillLibrary::registerTools(ToolRegistry& registry) {
    registry_ = &registry;
    registry.setSkillTools([this](const std::string& name) {
        const std::string wanted = detail::lowerAscii(name);
        std::vector<SkillToolRef> found;
        // Keep the canonical name so the settings check explains why a call was refused.
        for (const auto& [skill, tool] : toolsOfOpenSkills()) {
            const bool bare = skills_.at(skill).root == "agent-bundled" && wanted == detail::lowerAscii(tool.name);
            if (bare || wanted == detail::lowerAscii(skill + "/" + tool.name)) {
                found.push_back({skill, tool.name, declaredParameters(tool)});
            }
        }
        return found;
    });
    registry.setMissingToolHint([this](const std::string& name) { return skillToolHint(name); });
    ToolInfo list;
    list.name = "list_skills";
    list.description =
        "List the skills installed on this machine (name, description, where it is installed, "
        "loaded or not), plus any SKILL.md that failed to parse.";
    list.policy = ToolPolicy::ALLOW;
    list.usesWorkingFolder = false;
    list.callback = [this](const json&) -> json {
        std::set<std::string> opened;
        {
            std::lock_guard<std::mutex> lock(loadedMutex_);
            opened = opened_;
        }
        json items = json::array();
        bool anyOpened = false;
        for (const auto& [name, s] : skills_) {
            if (!cannotOffer(s).empty() || !unavailableReason(s).empty()) continue;
            const bool wasOpened = opened.count(s.directory()) > 0;
            anyOpened = anyOpened || wasOpened;
            const Standing standing = standingOf(s);
            if (standing.hidden) continue;
            json item = {{"name", name},
                         {"description", s.description},
                         {"root", s.root},
                         {"version", s.version ? json(*s.version) : json(nullptr)},
                         {"own_tools", s.toolNames()},
                         {"loaded", wasOpened || isLoaded(name)}};
            if (!standing.note.empty()) item["note"] = standing.note;
            items.push_back(std::move(item));
        }
        json out = {{"status", "success"}, {"skills", items}, {"failed", failures_}, {"shadowed", shadowed_}};
        // The instructions are a tool result, which a cleared or trimmed history no longer holds.
        if (anyOpened) {
            out["note"] = "If a loaded skill's instructions are no longer in this conversation, call load_skill "
                          "again before using it.";
        }
        return out;
    };
    registry.registerTool(std::move(list));

    ToolInfo status;
    status.name = "skill_status";
    status.description =
        "Show loaded skills, which are active this turn, their estimated token cost, and which other skills "
        "are open in chat history or available to load. Total includes the list of available skills and "
        "excludes chat history.";
    status.policy = ToolPolicy::ALLOW;
    status.usesWorkingFolder = false;
    status.callback = [this](const json&) -> json {
        json result = {{"status", "success"}, {"loaded", json::array()},
                       {"opened_in_chat", json::array()}, {"installed_not_loaded", json::array()}};
        const auto prompt = renderPromptWithStatus(&result);
        result["total_prompt_tokens_estimate"] = estimateTokens(prompt);
        return result;
    };
    registry.registerTool(std::move(status));

    ToolInfo load;
    load.name = "load_skill";
    load.description =
        "Load an installed skill and return its full instructions. Do this before the work "
        "the skill covers, then follow the instructions.";
    load.parameters = {{"name", ToolParamType::STRING, true, "Skill name, as listed."}};
    load.policy = ToolPolicy::ALLOW;
    load.usesWorkingFolder = false;
    load.callback = [this](const json& args) -> json {
        const std::string name = args.value("name", "");
        const auto listed = skills_.find(name);
        if (listed != skills_.end() && standingOf(listed->second).hidden) {
            return json{{"status", "error"},
                        {"error", "The skill '" + name + "' is turned off, so it can't be used. Tell the user; "
                                  "they can turn it on in Skills."}};
        }
        Skill s;
        size_t learned = 0;
        std::string tier;
        try {
            s = loadEffective(name, &learned);
            tier = heldTier(s).value_or(s.securityTier());
        } catch (const std::exception& e) {
            return json{{"status", "error"}, {"error", e.what()}};
        }
        if (const std::string why = unavailableReason(s); !why.empty()) {
            return json{{"status", "error"}, {"error", why}};
        }
        const std::string why = cannotOffer(s);
        if (!why.empty()) {
            return json{{"status", "error"},
                        {"error", "The " + s.name + " skill can't be used here: " + why +
                                      ". Do the task with the tools you have, and don't call another tool "
                                      "in place of a missing one."}};
        }
        if (!s.directory().empty()) {
            std::lock_guard<std::mutex> lock(loadedMutex_);
            // Reopening a filtered role enables its instructions and permissions
            // for this turn only. A separate open grant would outlive the filter.
            if (!loaded_.count(name)) opened_.insert(s.directory());
            deferred_.erase(name);
        }
        // Ahead of the instructions, so "call X first" is not read as an order to follow.
        json out = {{"status", "success"},
                    {"name", s.name},
                    {"directory", s.directory()},
                    {"tier", tier},
                    {"instructions", instructionsFor(s, s.body)}};
        if (learned) out["learned_changes"] = learned;
        return out;
    };
    registry.registerTool(std::move(load));

    ToolInfo unload;
    unload.name = "unload_skill";
    unload.description =
        "Release access to a skill opened with load_skill. Earlier instructions remain in chat history. "
        "Only the user can unload a skill pinned to this session or required by its role.";
    unload.parameters = {{"name", ToolParamType::STRING, true, "Name of the skill you opened."}};
    unload.policy = ToolPolicy::ALLOW;
    unload.usesWorkingFolder = false;
    unload.callback = [this](const json& args) -> json {
        const std::string name = args.value("name", "");
        std::lock_guard<std::mutex> lock(loadedMutex_);
        if (loaded_.count(name) && !autoLoaded_.count(name))
            return {{"status", "error"}, {"error", "The session or its role requires this skill."}};
        const auto found = skills_.find(name);
        const bool opened = found != skills_.end() && opened_.erase(found->second.directory());
        if (!loaded_.erase(name) && !collapsed_.erase(name) && !opened)
            return {{"status", "error"}, {"error", "This skill is not open."}};
        autoLoaded_.erase(name);
        unloaded_.insert(name);
        return {{"status", "success"}, {"name", name}};
    };
    registry.registerTool(std::move(unload));
}

std::string SkillLibrary::userRoot() {
    const std::string root = paths::userSkills();
    if (root.empty()) throw SkillError("Can't find the user skill folder: HOME is not set");
    return root;
}

namespace {

/// Where a hub install came from: what Python's install_skill records in the lock.
struct HubSource {
    std::string url;
    std::string requested;
    std::string version;
    std::string artifactSha256;
    std::string artifactFilename;
};

/// The lock entry `gaia skill install` writes, field for field (LockEntry in gaia/skills/lock.py).
SkillJson hubLockEntry(const Skill& skill, const HubSource& hub, const SkillSignature& sig,
                       const std::string& installedTier, const std::string& digest, const fs::path& target) {
    SkillJson signature = SkillJson::object();
    signature["signed"] = sig.signedBundle;
    signature["key_id"] = sig.keyId;
    signature["publisher"] = sig.publisher;
    signature["role"] = sig.role;

    SkillJson entry = SkillJson::object();
    entry["name"] = skill.name;
    entry["version"] = hub.version;
    entry["requested"] = hub.requested;
    entry["source"] = kSourceHub;
    entry["hub_url"] = hub.url;
    entry["artifact_sha256"] = hub.artifactSha256;
    entry["artifact_filename"] = hub.artifactFilename;
    entry["content_digest"] = digest;
    entry["claimed_tier"] = skill.securityTier();
    entry["attested_tier"] = sig.tier();
    entry["installed_tier"] = installedTier;
    entry["signature"] = std::move(signature);
    entry["permissions"] = skill.gaia.permissions;
    entry["installed_at"] = utcNow();
    entry["path"] = fs::path(target).make_preferred().u8string();
    entry["origin"] = "";
    entry["captured"] = false;
    entry["code_trusted"] = true;
    entry["code_digest"] = "";
    entry["digest_engine"] = kAuditEngine;
    return entry;
}

// Match gaia.hub.catalog.core_satisfies without converting unbounded SemVer digits to integers.
bool meetsSkillMinimum(const std::string& minimum) {
    std::istringstream core(GAIA_CORE_VERSION);
    std::istringstream floor(minimum.substr(0, minimum.find_first_of("-+")));
    std::string current, required;
    while (std::getline(core, current, '.') && std::getline(floor, required, '.')) {
        if (current.size() != required.size()) return current.size() > required.size();
        if (current != required) return current > required;
    }
#ifdef GAIA_CORE_PRERELEASE
    return minimum.find('-') < minimum.find('+');
#else
    return true;
#endif
}

std::string installBundle(const std::string& source, const std::string& destRoot, bool allowExperimental,
                          std::string* tierOut, const HubSource* hub) {
    std::error_code ec;
    fs::path src = fs::absolute(fs::u8path(source), ec);
    if (fs::is_regular_file(src, ec) && src.filename() == "SKILL.md") src = src.parent_path();
    if (!fs::is_regular_file(src / "SKILL.md", ec)) {
        throw SkillError("No SKILL.md in " + src.u8string() + ". Point at the skill's folder.");
    }
    // Validates the frontmatter and that the folder is named after the skill.
    const Skill skill = parseSkillFile(src.u8string(), "user", false, true);
    validateSkill(skill, (src / "SKILL.md").u8string());
    requirePlainSkillBundle(src.u8string());
    if (hub && skill.version && *skill.version != hub->version) {
        throw SkillError("The downloaded SKILL.md for '" + skill.name + "' " + hub->version +
                         " declares version '" + *skill.version +
                         "'. Refusing to install a version mismatch — report this with the skill name and both "
                         "versions.");
    }
    const SkillSignature sig =
        verifySkillBundle(src.u8string(), skill.name, skill.version.value_or(""), destRoot);
    const auto minimum = skill.gaia.extra.value("min_gaia_version", std::string());
    if (!minimum.empty() && !meetsSkillMinimum(minimum)) {
        std::string running = GAIA_CORE_VERSION;
#ifdef GAIA_CORE_PRERELEASE
        running += " (prerelease)";
#endif
        throw SkillError("Skill '" + skill.name + "' requires GAIA " + minimum +
                         " or later. You're running " + running + ". Update GAIA first, then try again.");
    }
    const std::string tier = hub ? effectiveTier(skill.securityTier(), sig.tier()) : sig.tier();
    if (tierOut) *tierOut = tier;
    if (sig.tier() == "experimental" && !allowExperimental) {
        throw SkillError(
            std::string("'") + skill.name + "' is " +
            (sig.signedBundle ? "signed by a key you haven't trusted (" + sig.keyId + ")"
                              : "unsigned") +
            ", so it is an experimental skill. Install it only if you trust its source: "
            "rerun with --allow-experimental.");
    }
    refuseUnenforcedPermissions(skill.gaia.permissions, skill.name);
    if (hub) enforceTierCeiling(skill.gaia.permissions, tier, skill.name);

    const fs::path root = fs::u8path(destRoot);
    fs::create_directories(root, ec);
    if (ec) throw SkillError("Can't create " + root.u8string() + ": " + ec.message());
    const fs::path target = root / skill.name;
    if (fs::equivalent(src, target, ec)) return target.u8string();  // already in place
    removeStaleInstallLeftovers(root, skill.name);
    const std::string suffix = installSuffix();
    const fs::path staging = root / ("." + skill.name + ".installing-" + suffix);
    fs::copy(src, staging, fs::copy_options::recursive, ec);
    if (ec) {
        std::error_code ignore;
        fs::remove_all(staging, ignore);
        throw SkillError("Copying " + src.u8string() + " failed: " + ec.message());
    }
    const fs::path retired = root / ("." + skill.name + ".old-" + suffix);
    try {
        if (hub && tier != skill.securityTier()) {
            // The installed SKILL.md must name the tier the lock records, or it reads as raised.
            Skill stamped = parseSkillFile(staging.u8string(), "user", false, /*checkDirectoryName=*/false);
            stamped.gaia.securityTier = tier;
            std::ofstream out(staging / SKILL_FILENAME, std::ios::binary | std::ios::trunc);
            out << toMarkdown(stamped);
            out.flush();
            if (!out) throw SkillError("Can't rewrite " + (staging / SKILL_FILENAME).u8string() + ".");
        }
        const std::string digest = hub ? digestSkillFolder(staging, /*legacyRule=*/false) : "";

        // Held across the swap and the record, so files and lock change together.
        const LockFileGuard guard(root / kLockFilename, /*reading=*/false);
        SkillLock lock = parseSkillLock(root);

        // Another install of this skill may put its copy in place between the two renames.
        for (int attempt = 0; attempt < 3; ++attempt) {
            ec.clear();
            if (fs::exists(target, ec)) {
                fs::remove_all(retired, ec);
                fs::rename(target, retired, ec);
            }
            fs::rename(staging, target, ec);
            if (!ec) break;
        }
        if (ec) {
            const std::string why = ec.message();
            std::error_code ignore;
            if (!fs::exists(target, ignore) && fs::exists(retired, ignore)) {
                fs::rename(retired, target, ignore);
            }
            if (fs::exists(target, ignore)) fs::remove_all(retired, ignore);
            throw SkillError("Installing into " + target.u8string() + " failed: " + why +
                             ". Close anything using that folder and install again.");
        }

        // A folder install has no provenance to record, and must not keep a hub copy's.
        bool changed = true;
        if (hub) lock.skills[skill.name] = hubLockEntry(skill, *hub, sig, tier, digest, target);
        else changed = lock.skills.erase(skill.name) > 0;
        if (changed) {
            try {
                saveSkillLock(lock);
            } catch (...) {
                // Put the previous copy back: a skill the lock doesn't describe would be refused.
                std::error_code undo;
                fs::rename(target, staging, undo);
                if (!undo && fs::exists(retired, undo)) fs::rename(retired, target, undo);
                throw;
            }
        }
    } catch (...) {
        std::error_code ignore;
        fs::remove_all(staging, ignore);
        throw;
    }
    fs::remove_all(retired, ec);
    return target.u8string();
}

}  // namespace

std::string SkillLibrary::installFromFolder(const std::string& source, const std::string& destRoot,
                                            bool allowExperimental, std::string* tierOut) {
    return installBundle(source, destRoot, allowExperimental, tierOut, nullptr);
}

std::string SkillLibrary::hubUrl() {
    std::string url = gaia::setting(gaia::Setting::HubUrl);
    while (!url.empty() && url.back() == '/') url.pop_back();
    return url;
}

std::string SkillLibrary::installFromHub(const std::string& name, const std::string& version,
                                         const std::string& destRoot, bool allowExperimental,
                                         std::string* tierOut) {
    // The name reaches the unpack command line, so only plain skill-name characters.
    if (name.empty() || name[0] == '-' ||
        name.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-") !=
            std::string::npos) {
        throw SkillError("Not a skill name: '" + name + "'. A skill name uses letters, digits, - and _.");
    }
    if (version.find_first_of("^~*<>= ,") != std::string::npos) {
        throw SkillError("gaiacpp installs exact versions only (e.g. " + name +
                         "@1.0.3); got the range '" + version + "'.");
    }
    HttpClientConfig hc;
    hc.baseUrl = hubUrl();
    hc.timeoutSec = 120;
    HttpClient http(hc);
    json manifest;
    try {
        manifest = parseBoundedJson(http.get("/skills/" + name + "/manifest.json").body);
    } catch (const HttpError& e) {
        if (e.status() == 404) throw SkillError("No published skill named '" + name + "' was found.");
        throw SkillError("Couldn't reach the skill download server at " + hubUrl() + ": " + e.what() +
                         " Check your network, or set GAIA_HUB_URL.");
    }
    const std::string ver = version.empty() ? manifest.value("latest_version", "") : version;
    const json versions = manifest.value("versions", json::object());
    if (ver.empty() || !versions.contains(ver)) {
        std::string published;
        for (auto& [v, _] : versions.items()) published += (published.empty() ? "" : ", ") + v;
        throw SkillError("Skill '" + name + "' has no published version '" + ver +
                         "'. Published: " + (published.empty() ? "none" : published) + ".");
    }
    json artifact = versions[ver].value("artifact", json());
    if (!artifact.is_object() && versions[ver].contains("artifacts") &&
        !versions[ver]["artifacts"].empty()) {
        artifact = versions[ver]["artifacts"][0];
    }
    const std::string filename = artifact.is_object() ? artifact.value("filename", "") : "";
    const std::string expected = artifact.is_object() ? artifact.value("sha256", "") : "";
    // The name goes into an unpack command line, so only plain file-name characters.
    const bool plainName = filename.find_first_not_of(
                               "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-") == std::string::npos &&
                           filename.rfind('-', 0) != 0 && filename.rfind('.', 0) != 0;
    if (filename.empty() || expected.empty() || !plainName) {
        throw SkillError("The manifest for '" + name + "' " + ver +
                         " has no artifact with a plain filename and a sha256, so it can't be verified. "
                         "Report this with the skill name and version.");
    }
    const std::string bytes = http.get("/skills/" + name + "/" + ver + "/" + filename).body;
    const std::string actual = skillSha256Hex(bytes);
    if (actual != expected) {
        throw SkillError("The downloaded bundle for '" + name + "' " + ver + " hashes to " + actual +
                         ", but the published manifest lists " + expected + ". Refusing to install.");
    }

    std::error_code ec;
    // Its own folder: two installs of one skill would delete each other's files, and a name
    // another user can predict could be filled in ahead of the signature check.
    const fs::path work = fs::temp_directory_path() /
                          ("gaia-skill-" + name + "-" + actual.substr(0, 12) + "-" + secureRandomHex(32));
    fs::remove_all(work, ec);
    fs::create_directories(work / "x");
    const fs::path zip = work / filename;
    std::ofstream(zip, std::ios::binary) << bytes;
#ifdef _WIN32
    // Windows' own tar by full path: it reads zip archives (Git's tar earlier on PATH doesn't), and
    // cmd.exe would run a tar.bat in the working folder first.
    const std::string tar = systemProgramPath("tar.exe");
    // cmd /c drops the first and last quote of a line that starts with one, so the line gets an extra pair.
    const std::string cmd = "\"\"" + tar + "\" -xf \"" + zip.u8string() + "\" -C \"" + (work / "x").u8string() + "\"\"";
#else
    const std::string cmd = "unzip -q -o '" + zip.u8string() + "' -d '" + (work / "x").u8string() + "'";
#endif
    const ProcessResult r = ProcessRunner::run(cmd, 60000);
    if (r.exitCode != 0) {
        fs::remove_all(work, ec);
        throw SkillError("Couldn't unpack " + filename + " (" +
                         (r.exitCode == 127 ? std::string("unzip is not installed")
                                            : r.stderr_output.substr(0, 200)) + ").");
    }
    fs::path skillDir = work / "x" / name;
    if (!fs::is_regular_file(skillDir / "SKILL.md", ec)) skillDir = work / "x";
    try {
        const HubSource hub{hubUrl(), version.empty() ? "*" : version, ver, expected, filename};
        const std::string where = installBundle(skillDir.u8string(), destRoot, allowExperimental, tierOut, &hub);
        fs::remove_all(work, ec);
        return where;
    } catch (...) {
        fs::remove_all(work, ec);
        throw;
    }
}

bool SkillLibrary::removeInstalled(const std::string& name, const std::string& root) {
    if (name.empty() || name.find_first_of("/\\") != std::string::npos || name[0] == '.') {
        throw SkillError("Not a skill name: '" + name + "'");
    }
    const fs::path target = fs::u8path(root) / fs::u8path(name);
    std::error_code ec;
    if (!fs::is_regular_file(target / "SKILL.md", ec)) return false;
    const LockFileGuard guard(fs::u8path(root) / kLockFilename, /*reading=*/false);
    SkillLock lock = parseSkillLock(fs::u8path(root));
    fs::remove_all(target, ec);
    if (ec) throw SkillError("Removing " + target.u8string() + " failed: " + ec.message());
    if (lock.skills.erase(name) > 0) saveSkillLock(lock);
    return true;
}

bool SkillLibrary::offered(const Skill& skill) const {
    const bool listed = std::any_of(roots_.begin(), roots_.end(), [&](const SkillRoot& root) {
        return root.label == skill.root && root.listed;
    });
    return listed && unavailableReason(skill).empty() && cannotOffer(skill).empty();
}

std::set<std::string> SkillLibrary::activeNames() const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    std::set<std::string> names;
    for (const auto& [name, skill] : skills_) {
        if (loaded_.count(name) || opened_.count(skill.directory())) names.insert(name);
    }
    return names;
}

namespace {

std::string grantedPrograms(const Skill& skill) {
    std::string names;
    const std::string prefix = "shell:execute:";
    for (const auto& raw : skill.gaia.permissions) {
        const auto permission = detail::trimAllSpace(raw);
        if (permission.rfind(prefix, 0) == 0)
            names += (names.empty() ? "" : ", ") + permission.substr(prefix.size());
    }
    return names;
}

}  // namespace

bool SkillLibrary::trustedMatch(const Skill& skill) const {
    if (skill.readOnly) return false;
    if (skill.root == "agent-bundled") return verifyBundle_ && verifyBundle_(skill);
    if (skill.root != kUserRoot || skill.directory().empty()) return false;
    const auto lock = readSkillLock(fs::u8path(skill.directory()).parent_path());
    const auto found = lock.entries.find(skill.name);
    if (found == lock.entries.end()) return false;
    const auto& entry = found->second;
    // A locally authored, captured or pre-digest skill can still be
    // suggested. Only a checked hub install can enter the prompt unasked.
    if (entry.source != kSourceHub || entry.captured || entry.contentDigest.empty()) return false;
    const auto tier = heldTierIn(lock, skill);
    return tier && (*tier == "community" || *tier == "verified");
}

std::optional<Skill> SkillLibrary::checkedMatch(const std::string& name, bool fullAccess) const {
    auto meta = skills_.find(name);
    if (meta == skills_.end() || !catalogEnabled_ || !offered(meta->second)) return std::nullopt;
    if (meta->second.root != "agent-bundled" && !trustedMatch(meta->second)) return std::nullopt;
    {
        std::lock_guard<std::mutex> lock(loadedMutex_);
        if (unloaded_.count(name) || loaded_.count(name) || opened_.count(meta->second.directory())) return std::nullopt;
    }
    // Re-open and verify the file and its lock. Never promote cached
    // metadata to instructions or authorize a permission from a preview.
    const Skill skill = checkedPromptSkill(name, meta->second);
    if (skill.name != name || !offered(skill) || !trustedMatch(skill)) return std::nullopt;
    if (!fullAccess && !grantedPrograms(skill).empty()) return std::nullopt;
    return skill;
}

bool SkillLibrary::canRecommend(const std::string& name, bool fullAccess) const {
    return checkedMatch(name, fullAccess).has_value();
}

bool SkillLibrary::loadMatched(const std::string& name, int contextSize, bool fullAccess) {
    const auto candidate = checkedMatch(name, fullAccess);
    if (!candidate) return false;
    const auto& skill = *candidate;
    const auto programs = grantedPrograms(skill);
    const int budget = std::clamp(contextSize / 20, 1000, 6000);
    const auto promptCost = [this](const Skill& s) {
        return estimateTokens(instructionsFor(s, learnedBody(s, nullptr)));
    };
    const auto cost = promptCost(skill);
    std::lock_guard<std::mutex> lock(loadedMutex_);
    if (unloaded_.count(name) || loaded_.count(name) || opened_.count(skill.directory())) return false;
    size_t used = 0;
    for (const auto& [other, current] : loaded_) used += promptCost(current);
    if (used + cost > static_cast<size_t>(budget)) {
        std::cerr << "gaia: leaving " << name << " as a suggestion: " << cost << " tokens, " << used
                  << " in use, skill budget " << budget << " of " << contextSize << ".\n";
        return false;
    }
    if (!programs.empty())
        std::cerr << "gaia: full access auto-loaded " << name << " with program grants: " << programs << '\n';
    loaded_.emplace(name, skill);
    collapsed_.erase(name);
    autoLoaded_[name] = 3;  // same pin duration as Agent.STICKY_SKILL_TURNS
    return true;
}

void SkillLibrary::deferBodies(const std::set<std::string>& names) {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    for (const auto& name : names) {
        const auto it = loaded_.find(name);
        if (it != loaded_.end() && !userPins_.count(name) && !autoLoaded_.count(name) &&
            !opened_.count(it->second.directory())) deferred_.insert(name);
    }
}

void SkillLibrary::beginSkillTurn(bool fullAccess) {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    deferred_.clear();
    for (auto it = autoLoaded_.begin(); it != autoLoaded_.end();) {
        const auto& name = it->first;
        auto current = loaded_.find(name);
        bool valid = false;
        try {
            if (current != loaded_.end()) {
                const auto& skill = current->second;
                const auto found = skills_.find(name);
                valid = found != skills_.end() && skill.directory() == found->second.directory() &&
                        (fullAccess || grantedPrograms(skill).empty()) &&
                        offered(skill) && trustedMatch(skill) &&
                        (skill.root != kUserRoot || checkedPromptSkill(name, found->second) == skill);
            }
        } catch (const std::exception& e) {
            std::cerr << "gaia: could not recheck auto-loaded " << name << ": " << e.what() << '\n';
        }
        if (valid && --it->second > 0) {
            ++it;
            continue;
        }
        if (valid) collapsed_.insert(name);
        else {
            unloaded_.insert(name);
            std::cerr << "gaia: dropped auto-loaded " << name << " after a change in trust or permissions.\n";
        }
        if (current != loaded_.end()) {
            opened_.erase(current->second.directory());
            loaded_.erase(current);
        }
        it = autoLoaded_.erase(it);
    }
}

void SkillLibrary::inheritUnloads(const SkillLibrary& previous, bool fullAccess) {
    if (this == &previous) return;
    std::scoped_lock lock(loadedMutex_, previous.loadedMutex_);
    unloaded_.insert(previous.unloaded_.begin(), previous.unloaded_.end());
    if (fullAccess) return;
    for (const auto& [name, remaining] : previous.autoLoaded_) {
        const auto it = previous.loaded_.find(name);
        if (it != previous.loaded_.end() && !grantedPrograms(it->second).empty()) unloaded_.insert(name);
    }
}

Skill SkillLibrary::checkedPromptSkill(const std::string& name, const Skill& meta) const {
    std::error_code ec;
    const fs::path file = fs::u8path(meta.directory()) / SKILL_FILENAME;
    const auto bytes = fs::file_size(file, ec);
    if (!ec && bytes > kMaxLoadedSkillBytes) {
        throw SkillError("Skill '" + name + "' is " + std::to_string(bytes) + " bytes (" + file.u8string() +
                         "); a skill loaded into every request is at most " + std::to_string(kMaxLoadedSkillBytes) +
                         ". Shorten its SKILL.md and keep reference material in files beside it.");
    }
    return loadFull(name);
}

Skill SkillLibrary::loadIntoPrompt(const std::string& name, const Skill& meta, bool userPin) {
    Skill s = checkedPromptSkill(name, meta);
    std::lock_guard<std::mutex> lock(loadedMutex_);
    collapsed_.erase(name);
    autoLoaded_.erase(name);  // explicitly pinned, no longer releasable by the model
    deferred_.erase(name);
    if (userPin) userPins_.insert(name);
    opened_.erase(s.directory());  // the prompt entry now owns this grant
    loaded_[name] = s;
    return s;
}

Skill SkillLibrary::activateSkill(const std::string& name) {
    const auto found = skills_.find(name);
    if (found == skills_.end()) {
        std::string known;
        for (const auto& [n, _] : skills_) known += (known.empty() ? "" : ", ") + n;
        throw SkillError("No installed skill named '" + name + "'. Installed: " +
                         (known.empty() ? "none" : known) + ".");
    }
    if (standingOf(found->second).hidden) {
        throw SkillError("The skill '" + name + "' is turned off. Turn it on in Skills to use it.");
    }
    return loadIntoPrompt(name, found->second, true);
}

bool SkillLibrary::loadSkill(const std::string& name) {
    const auto found = skills_.find(name);
    // A role's skills come from what was installed, never from a folder that was only opened.
    if (found == skills_.end() || isClaudeRoot(found->second.root) || standingOf(found->second).hidden) return false;
    loadIntoPrompt(name, found->second, false);
    return true;
}

bool SkillLibrary::unloadSkill(const std::string& name) {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    // A prompt skill can also have been opened by the model. Drop both grants.
    const auto found = skills_.find(name);
    const bool opened = found != skills_.end() && opened_.erase(found->second.directory());
    if (!loaded_.erase(name) && !collapsed_.erase(name) && !opened) return false;
    autoLoaded_.erase(name);
    userPins_.erase(name);
    deferred_.erase(name);
    unloaded_.insert(name);
    return true;
}

bool SkillLibrary::isLoaded(const std::string& name) const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    return loaded_.count(name) > 0;
}

std::vector<std::string> SkillLibrary::loadedDirectories() const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    std::vector<std::string> out;
    std::set<std::string> seen;
    for (const auto& [name, skill] : loaded_) {
        if (deferred_.count(name)) continue;
        const std::string dir = skill.directory();
        if (!dir.empty() && seen.insert(dir).second) out.push_back(dir);
    }
    for (const auto& dir : opened_) {
        if (seen.insert(dir).second) out.push_back(dir);
    }
    return out;
}

bool SkillLibrary::grantsBinary(const std::string& binary, bool fullAccess) const {
    const std::string wanted = "shell:execute:" + binary;
    const auto grants = [this, &wanted](const Skill& s) {
        if (s.readOnly || (s.root != "agent-bundled" && s.root != "user") || s.securityTier() == "experimental" ||
            standingOf(s).hidden) {
            return false;
        }
        if (!std::any_of(s.gaia.permissions.begin(), s.gaia.permissions.end(),
                         [&wanted](const std::string& p) { return gaia::detail::trimAllSpace(p) == wanted; })) {
            return false;
        }
        return s.root != kUserRoot || recordedTierAllows(s, "shell:execute");
    };
    std::lock_guard<std::mutex> lock(loadedMutex_);
    for (const auto& [name, skill] : loaded_) {
        if (!deferred_.count(name) && (fullAccess || !autoLoaded_.count(name)) && grants(skill)) return true;
    }
    for (const auto& [name, skill] : skills_) {
        if ((fullAccess || !autoLoaded_.count(name)) && opened_.count(skill.directory()) && grants(skill)) return true;
    }
    return false;
}

std::string SkillLibrary::loadedVersion(const std::string& name) const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    auto it = loaded_.find(name);
    return it == loaded_.end() || !it->second.version ? "" : *it->second.version;
}

bool namesASkill(const std::string& text) {
    return !findSkillCommandTokens(text).empty();
}

std::optional<SkillCommand> parseSkillCommand(const std::string& text,
                                              const std::set<std::string>& installed) {
    const size_t leadLen = hostNoteLeadLength(text);
    const std::string lead = text.substr(0, leadLen);
    const std::string typed = text.substr(leadLen);
    for (const auto& match : findSkillCommandTokens(typed)) {
        if (installed.count(match.name) == 0) continue;
        bool leading = true;
        for (size_t i = 0; i < match.start; ++i) {
            if (!isAsciiSpace(static_cast<unsigned char>(typed[i]))) {
                leading = false;
                break;
            }
        }
        const std::string request = leading ? gaia::detail::trimAllSpace(typed.substr(match.end)) : gaia::detail::trimAllSpace(typed);
        return SkillCommand{match.name, request, lead};
    }
    return std::nullopt;
}

std::string skillCommandMessage(const SkillCommand& command, bool ok, const std::string& directory,
                                const std::string& detail) {
    const std::string& name = command.name;
    if (!ok) {
        const std::string reason = detail.empty() ? "the skill did not load" : detail;
        const std::string note = "[GAIA: the user typed /" + name + " to run the " + name +
                                 " skill, but it could not be turned on: " + reason +
                                 " Tell the user that, with what to do about it. "
                                 "Do not attempt their request without the skill.]";
        if (command.request.empty()) return command.lead + note;
        return command.lead + note + "\n\nTheir request was: " + command.request;
    }

    std::string note = "[GAIA: the user typed /" + name + " to run the " + name +
                       " skill. It is loaded and its instructions are in your system prompt. "
                       "Follow them for this request.";
    if (!directory.empty()) {
        note += " Paths in those instructions are relative to " + directory + ".";
    }
    if (!detail.empty()) {
        note += " " + detail;
    }
    note += "]";

    const std::string request = command.request.empty()
                                    ? std::string("No request was typed after the command. Start the skill; if it "
                                                  "needs something from the user first, ask for it.")
                                    : command.request;
    return command.lead + note + "\n\n" + request;
}

} // namespace gaia
