// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_library.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <vector>

#include "gaia/context_eviction.h"
#include "gaia/http_client.h"
#include "gaia/json_utils.h"
#include "gaia/process.h"
#include "gaia/secure_random.h"
#include "gaia/skill_signing.h"
#include "gaia/types.h"
#include "path_utils.h"
#include "text_util.h"
#include "settings.h"

#ifdef _WIN32
#include <windows.h>
#elif defined(__APPLE__)
#include <mach-o/dyld.h>
#include <climits>
#else
#include <unistd.h>
#include <climits>
#endif

namespace fs = std::filesystem;

namespace gaia {

namespace {

// Python's skill_catalog.CATALOG_HEADER; loaded skills follow it as "==== SKILL: <name> ..." blocks.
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

void warnPluginOnce(const std::string& where, const std::string& message) {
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
    const std::string configFile = paths::normalize(paths::envValue("GAIA_CONFIG_FILE"));
    if (!configFile.empty()) return fs::u8path(configFile).parent_path() / "project_trust.json";
    const std::string configDir = paths::normalize(paths::envValue("GAIA_CONFIG_DIR"));
    const std::string dir = configDir.empty() ? paths::gaiaHome() : configDir;
    return dir.empty() ? fs::path() : fs::u8path(dir) / "project_trust.json";
}

// A folder as the store compares it: absolute, links resolved, no trailing separator, and on
// Windows lower case with backslashes (Python's normcase).
std::string trustKey(const fs::path& folder) {
    std::error_code ec;
    fs::path p = fs::weakly_canonical(fs::absolute(folder, ec), ec);
    if (ec) p = fs::absolute(folder, ec).lexically_normal();
    std::string key = p.make_preferred().u8string();
    while (key.size() > 1 && (key.back() == '/' || key.back() == '\\') && key[key.size() - 2] != ':') key.pop_back();
#ifdef _WIN32
    key = gaia::detail::lowerAscii(std::move(key));
#endif
    return key;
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
    for (auto it = doc.begin(); it != doc.end(); ++it) {
        if (trustKey(fs::u8path(it.key())) != wanted || !it.value().is_object()) continue;
        const auto decision = it.value().find("decision");
        return decision != it.value().end() && decision->is_string() && decision->get<std::string>() == "trusted";
    }
    return false;
}

std::vector<SkillRoot> SkillLibrary::claudePluginSkillRoots(const std::string& projectDir) {
    const std::string home = paths::homeDir();
    if (home.empty()) return {};
    const fs::path claude = fs::u8path(home) / ".claude";
    const fs::path registry = claude / "plugins" / "installed_plugins.json";

    json installs = json::object();
    std::string err;
    if (!readJsonObjectKey(registry, "plugins", installs, err)) {
        warnPluginOnce("Not listing Claude Code plugin skills: " + registry.u8string(), err);
        return {};
    }
    if (installs.empty()) return {};

    json enabled = json::object();
    std::vector<fs::path> settingsFiles = {claude / "settings.json"};
    if (!projectDir.empty()) {
        const fs::path projClaude = fs::u8path(projectDir) / ".claude";
        settingsFiles.push_back(projClaude / "settings.json");
        settingsFiles.push_back(projClaude / "settings.local.json");
    }
    for (const auto& where : settingsFiles) {
        json chunk = json::object();
        if (!readJsonObjectKey(where, "enabledPlugins", chunk, err)) {
            warnPluginOnce("Not listing Claude Code plugin skills: " + where.u8string(), err);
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
                warnPluginOnce("Skipping Claude Code plugin " + key, manifestFile.u8string() + ": could not open file");
                continue;
            }
            std::stringstream buf;
            buf << in.rdbuf();
            const json parsed = parseBoundedJsonOrDiscarded(buf.str(), kMaxConfigJsonDepth);
            if (parsed.is_discarded()) {
                warnPluginOnce("Skipping Claude Code plugin " + key, manifestFile.u8string() + ": invalid JSON");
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
                warnPluginOnce("Skipping Claude Code plugin " + key,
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
            warnPluginOnce("Skipping Claude Code plugin " + key,
                           "its name '" + pluginName + "' is not lowercase letters, digits and hyphens");
            continue;
        }

        for (const auto& folder : pluginSkillFolders(base, manifest)) {
            roots.push_back(SkillRoot{"claude-import", folder.u8string(), false, true, pluginName});
        }
    }
    return roots;
}

std::vector<SkillRoot> SkillLibrary::defaultRoots() {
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
    const fs::path projectSkills = cwd / ".claude" / "skills";
    // A cloned repository's skills are its author's instructions: they load once the user trusts it.
    const std::string project = ec ? "" : projectFolder(cwd.u8string());
    const bool trustedProject = !project.empty() && projectTrusted(project);
    if (trustedProject) {
        roots.push_back({"claude-project", projectSkills.u8string(), false, true, ""});
    } else if (fs::is_directory(projectSkills, ec)) {
        static std::atomic<bool> told{false};
        if (!told.exchange(true)) {
            std::cerr << "gaiacpp: not loading the skills in " << projectSkills.u8string()
                      << ": this project folder isn't trusted. To load them, run: gaia trust add \"" << project
                      << "\"\n";
        }
    }
    if (!home.empty()) {
        roots.push_back({"claude-import", (fs::u8path(home) / ".claude" / "skills").u8string(), false, true, ""});
        for (auto& pluginRoot : claudePluginSkillRoots(trustedProject ? cwd.u8string() : "")) {
            roots.push_back(std::move(pluginRoot));
        }
    }
    return roots;
}

SkillLibrary::SkillLibrary(std::vector<SkillRoot> roots) : roots_(std::move(roots)) { refresh(); }

void SkillLibrary::setRoots(std::vector<SkillRoot> roots) {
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
        std::vector<fs::path> dirs;
        const bool oneSkill = !root.plugin.empty() && fs::is_regular_file(rootPath / SKILL_FILENAME, ec);
        if (oneSkill) {
            dirs.push_back(rootPath);
        } else {
            for (const auto& entry : fs::directory_iterator(rootPath, ec)) {
                if (isInstallLeftover(entry.path().filename().u8string())) continue;
                if (entry.is_directory(ec) && fs::is_regular_file(entry.path() / "SKILL.md", ec)) {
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
        if (skills_.find(it->first) == skills_.end()) it = loaded_.erase(it);
        else ++it;
    }
    // A folder no installed skill lives in any more is not read without asking.
    std::set<std::string> installed;
    for (const auto& [name, skill] : skills_) installed.insert(skill.directory());
    for (auto it = opened_.begin(); it != opened_.end();) {
        if (installed.count(*it)) ++it;
        else it = opened_.erase(it);
    }
}

std::map<std::string, Skill> SkillLibrary::listedSkills() const {
    std::map<std::string, Skill> out;
    for (const auto& [name, skill] : skills_) {
        const bool listed = std::any_of(roots_.begin(), roots_.end(), [&](const SkillRoot& r) {
            return r.label == skill.root && r.listed;
        });
        if (listed) out.emplace(name, skill);
    }
    return out;
}

std::string SkillLibrary::renderPrompt() const {
    std::ostringstream out;
    bool any = false;
    for (const auto& [name, skill] : listedSkills()) {
        if (!any) out << kCatalogHeader << "\n";
        any = true;
        out << "- " << name << ": " << catalogDescription(skill.description) << "\n";
    }
    std::lock_guard<std::mutex> lock(loadedMutex_);
    for (const auto& [name, skill] : loaded_) {
        out << "\n==== SKILL: " << name << " (loaded) ====\n";
        if (!skill.directory().empty()) {
            out << "Skill directory: " << skill.directory()
                << " (resolve relative paths in these instructions against it)\n";
        }
        out << learnedBody(skill, nullptr) << "\n";
        if (const auto note = toolNotes_.find(name); note != toolNotes_.end()) {
            out << "Own tools: " << note->second << "\n";
        }
    }
    return out.str();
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
    const bool isPlugin = s.name.find(':') != std::string::npos;
    Skill full = isPlugin ? parseProjectSkillFile(s.directory(), s.root, /*readOnly=*/true,
                                                  /*checkDirectoryName=*/false)
                          : (isClaudeRoot(s.root) ? parseProjectSkillFile(s.directory(), s.root, s.readOnly)
                                                  : parseSkillFile(s.directory(), s.root, s.readOnly));
    if (isPlugin) full.name = s.name;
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

void SkillLibrary::registerTools(ToolRegistry& registry, std::function<void()> onUnloaded) {
    ToolInfo list;
    list.name = "list_skills";
    list.description =
        "List the skills installed on this machine (name, description, where it is installed, "
        "loaded or not), plus any SKILL.md that failed to parse.";
    list.policy = ToolPolicy::ALLOW;
    list.usesWorkingFolder = false;
    list.callback = [this](const json&) -> json {
        json items = json::array();
        for (const auto& [name, s] : skills_) {
            items.push_back({{"name", name},
                             {"description", s.description},
                             {"root", s.root},
                             {"version", s.version ? json(*s.version) : json(nullptr)},
                             {"own_tools", s.toolNames()},
                             {"loaded", isLoaded(name)}});
        }
        json out{{"status", "success"}, {"skills", items}, {"failed", failures_}, {"shadowed", shadowed_}};
        std::string adder;
        {
            std::lock_guard<std::mutex> lock(loadedMutex_);
            adder = addSkillTool_;
        }
        if (!adder.empty()) {
            out["to_add"] = "To add a new skill from pasted SKILL.md text, a link or a skill folder, call " + adder +
                            " (it asks the user first).";
        }
        return out;
    };
    registry.registerTool(std::move(list));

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
        Skill s;
        size_t learned = 0;
        try {
            s = loadEffective(name, &learned);
        } catch (const std::exception& e) {
            return json{{"status", "error"}, {"error", e.what()}};
        }
        if (!s.directory().empty()) {
            std::lock_guard<std::mutex> lock(loadedMutex_);
            opened_.insert(s.directory());
        }
        json out = {{"status", "success"},
                    {"name", s.name},
                    {"directory", s.directory()},
                    {"tier", s.securityTier()},
                    {"instructions", s.body}};
        if (learned) out["learned_changes"] = learned;
        const std::string note = startOwnTools(s);
        if (!note.empty()) out["note"] = note;
        return out;
    };
    registry.registerTool(std::move(load));

    ToolInfo unload;
    unload.name = "unload_skill";
    unload.description =
        "Stop using a loaded skill: its instructions leave the prompt. The skill stays installed, "
        "and load_skill brings it back.";
    unload.parameters = {{"name", ToolParamType::STRING, true, "Skill name, as shown by skill_status."}};
    unload.policy = ToolPolicy::ALLOW;
    unload.onDemand = true;
    unload.callback = [this, onUnloaded](const json& args) -> json {
        const auto given = args.find("name");
        const std::string name = given != args.end() && given->is_string() ? given->get<std::string>() : "";
        if (!unloadEverywhere(name)) {
            const std::vector<std::string> loaded = loadedNames();
            std::string list;
            for (const auto& n : loaded) list += (list.empty() ? "" : ", ") + n;
            return json{{"status", "error"},
                        {"error", "Skill '" + name + "' is not loaded, so there is nothing to unload. Currently "
                                  "loaded: " + (list.empty() ? std::string("(none)") : list) +
                                  ". Call skill_status to see the loaded skills, or list_skills to see what "
                                  "is installed."}};
        }
        if (onUnloaded) onUnloaded();
        return json{{"status", "success"},
                    {"name", name},
                    {"loaded_skills", loadedNames()},
                    {"prompt_tokens_estimate", estimateTokens(renderPrompt())}};
    };
    registry.registerTool(std::move(unload));

    ToolInfo status;
    status.name = "skill_status";
    status.description =
        "Report which skills are loaded right now and what their instructions cost in prompt tokens. Use it "
        "to decide whether to unload one before loading more.";
    status.policy = ToolPolicy::ALLOW;
    status.onDemand = true;
    status.callback = [this](const json&) -> json {
        json loaded = json::array();
        std::set<std::string> held;
        {
            std::lock_guard<std::mutex> lock(loadedMutex_);
            for (const auto& [name, skill] : loaded_) {
                held.insert(name);
                loaded.push_back({{"name", name},
                                  {"description", skill.description},
                                  {"security_tier", skill.securityTier()},
                                  {"in_prompt", true},
                                  {"prompt_tokens_estimate", estimateTokens(learnedBody(skill, nullptr))}});
            }
            for (const auto& [name, skill] : skills_) {
                if (held.count(name) || !opened_.count(skill.directory())) continue;
                held.insert(name);
                // Opened with load_skill: its text is in the chat, not in every request's prompt.
                loaded.push_back({{"name", name},
                                  {"description", skill.description},
                                  {"security_tier", skill.securityTier()},
                                  {"in_prompt", false},
                                  {"prompt_tokens_estimate", 0}});
            }
        }
        json rest = json::array();
        for (const auto& [name, skill] : skills_) {
            if (!held.count(name)) rest.push_back(name);
        }
        return json{{"status", "success"},
                    {"loaded_count", loaded.size()},
                    {"loaded", loaded},
                    {"total_prompt_tokens_estimate", estimateTokens(renderPrompt())},
                    {"installed_not_loaded", rest}};
    };
    registry.registerTool(std::move(status));
}

std::vector<std::string> SkillLibrary::loadedNames() const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    std::set<std::string> names;
    for (const auto& [name, skill] : loaded_) names.insert(name);
    for (const auto& [name, skill] : skills_) {
        if (opened_.count(skill.directory())) names.insert(name);
    }
    return {names.begin(), names.end()};
}

bool SkillLibrary::unloadEverywhere(const std::string& name) {
    bool any = false;
    {
        std::lock_guard<std::mutex> lock(loadedMutex_);
        any = loaded_.erase(name) > 0;
        toolNotes_.erase(name);
        const auto it = skills_.find(name);
        if (it != skills_.end()) any = opened_.erase(it->second.directory()) > 0 || any;
    }
    if (any && toolStop_) toolStop_(name);
    return any;
}

std::string SkillLibrary::startOwnTools(const Skill& s) {
    if (s.isInstructionOnly()) return "";
    std::string note;
    if (!toolStart_) {
        note = "This skill also ships its own tools (" + json(s.toolNames()).dump() +
               "), which this agent cannot run. Follow the instructions with the tools you have.";
    } else {
        try {
            const std::vector<std::string> names = toolStart_(s);
            std::string list;
            for (const auto& n : names) list += (list.empty() ? "" : ", ") + n;
            note = "Its own tools are ready: " + list + ". Call them by these names.";
        } catch (const std::exception& e) {
            note = std::string(e.what()) + " Follow the instructions with the tools you have.";
        }
    }
    std::lock_guard<std::mutex> lock(loadedMutex_);
    if (loaded_.count(s.name)) toolNotes_[s.name] = note;
    return note;
}

std::string SkillLibrary::userRoot() {
    const std::string root = paths::userSkills();
    if (root.empty()) throw SkillError("Can't find the user skill folder: HOME is not set");
    return root;
}

std::string SkillLibrary::installFromFolder(const std::string& source, const std::string& destRoot,
                                            bool allowExperimental, std::string* tierOut,
                                            const InstallGate& beforeInstall) {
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
    const SkillSignature sig =
        verifySkillBundle(src.u8string(), skill.name, skill.version.value_or(""), destRoot);
    if (tierOut) *tierOut = sig.tier();
    if (sig.tier() == "experimental" && !allowExperimental) {
        throw SkillError(
            std::string("'") + skill.name + "' is " +
            (sig.signedBundle ? "signed by a key you haven't trusted (" + sig.keyId + ")"
                              : "unsigned") +
            ", so it is an experimental skill. Install it only if you trust its source: "
            "rerun with --allow-experimental.");
    }
    if (beforeInstall) beforeInstall(skill, sig.tier());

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
        fs::remove_all(staging, ignore);
        throw SkillError("Installing into " + target.u8string() + " failed: " + why +
                         ". Close anything using that folder and install again.");
    }
    fs::remove_all(retired, ec);
    return target.u8string();
}

std::string SkillLibrary::hubUrl() {
    std::string url = gaia::setting(gaia::Setting::HubUrl);
    while (!url.empty() && url.back() == '/') url.pop_back();
    return url;
}

std::string SkillLibrary::installFromHub(const std::string& name, const std::string& version,
                                         const std::string& destRoot, bool allowExperimental,
                                         std::string* tierOut, const InstallGate& beforeInstall) {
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
        if (e.status() == 404) throw SkillError("The skill hub has no skill named '" + name + "'.");
        throw SkillError("Couldn't reach the skill hub at " + hubUrl() + ": " + e.what() +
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
        throw SkillError("The hub manifest for '" + name + "' " + ver +
                         " has no artifact with a plain filename and a sha256, so it can't be verified. "
                         "This is a hub-side problem; report it.");
    }
    const std::string bytes = http.get("/skills/" + name + "/" + ver + "/" + filename).body;
    const std::string actual = skillSha256Hex(bytes);
    if (actual != expected) {
        throw SkillVerificationError("The downloaded bundle for '" + name + "' " + ver + " hashes to " + actual +
                         ", but the hub lists " + expected + ". Refusing to install.");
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
        const std::string where =
            installFromFolder(skillDir.u8string(), destRoot, allowExperimental, tierOut, beforeInstall);
        fs::remove_all(work, ec);
        return where;
    } catch (...) {
        fs::remove_all(work, ec);
        throw;
    }
}

std::string SkillLibrary::hubCatalogCachePath() {
    const std::string home = paths::gaiaHome();
    return home.empty() ? std::string() : (fs::u8path(home) / "catalog-cache.json").u8string();
}

json SkillLibrary::matchHubSkills(const json& agents, const std::string& query) {
    json skills = json::array();
    if (!agents.is_array()) return skills;
    const auto text = [](const json& entry, const char* key) {
        return entry.contains(key) && entry[key].is_string() ? entry[key].get<std::string>() : std::string();
    };
    std::vector<std::string> words;
    std::istringstream typed(detail::lowerAscii(query));
    for (std::string word; typed >> word;) {
        if (std::find(words.begin(), words.end(), word) == words.end()) words.push_back(word);
    }
    // "a" and "of" are in nearly every description: they count only when they are all there is.
    std::vector<std::string> longer;
    for (const auto& word : words) {
        if (word.size() > 2) longer.push_back(word);
    }
    if (!longer.empty()) words = longer;
    // "summarization" and "summarizing" both find "summarize": a short suffix list, not a stemmer.
    const auto stem = [](const std::string& word) -> std::string {
        static const std::pair<const char*, const char*> suffixes[] = {
            {"ization", "iz"}, {"ations", ""}, {"ation", ""}, {"ies", ""}, {"ing", ""}, {"es", ""}, {"s", ""}};
        for (const auto& [suffix, replacement] : suffixes) {
            const std::string end = suffix;
            if (word.size() >= end.size() && word.compare(word.size() - end.size(), end.size(), end) == 0) {
                const std::string cut = word.substr(0, word.size() - end.size()) + replacement;
                if (cut.size() >= 4) return cut;
            }
        }
        return "";
    };
    std::vector<std::pair<int, json>> scored;
    for (const auto& entry : agents) {
        if (!entry.is_object() || text(entry, "id").empty() || text(entry, "type") != "skill") continue;
        if (words.empty()) {
            skills.push_back(entry);
            continue;
        }
        std::string hay = text(entry, "id") + " " + text(entry, "name") + " " + text(entry, "description");
        if (entry.contains("skill_metadata") && entry["skill_metadata"].is_object() &&
            entry["skill_metadata"].contains("tools") && entry["skill_metadata"]["tools"].is_array()) {
            for (const auto& tool : entry["skill_metadata"]["tools"]) {
                if (tool.is_object()) hay += " " + text(tool, "name");
            }
        }
        hay = detail::lowerAscii(hay);
        int hits = 0;
        for (const auto& word : words) {
            const std::string cut = stem(word);
            if (hay.find(word) != std::string::npos || (!cut.empty() && hay.find(cut) != std::string::npos)) ++hits;
        }
        if (hits) scored.emplace_back(hits, entry);
    }
    std::stable_sort(scored.begin(), scored.end(), [](const auto& a, const auto& b) { return a.first > b.first; });
    for (auto& [hits, entry] : scored) skills.push_back(std::move(entry));
    return skills;
}

SkillLibrary::HubSearch SkillLibrary::searchHub(const std::string& query, const std::string& cachePath) {
    const auto validated = [](const json& index) {
        if (!index.is_object() || !index.contains("agents") || !index["agents"].is_array()) {
            throw SkillError("The skill hub's index.json has no 'agents' list.");
        }
    };
    HubSearch found;
    json index;
    std::string unreachable;
    try {
        HttpClientConfig hc;
        hc.baseUrl = hubUrl();
        hc.timeoutSec = 10;
        HttpClient http(hc);
        index = parseBoundedJson(http.get("/index.json").body);
        validated(index);
    } catch (const std::exception& e) {
        unreachable = e.what();
    }
    if (unreachable.empty()) {
        if (!cachePath.empty()) {
            // The same stamped copy the Python side keeps, so each reads the other's.
            json stamped = index;
            const std::time_t now = std::time(nullptr);
            std::tm utc{};
#ifdef _WIN32
            gmtime_s(&utc, &now);
#else
            gmtime_r(&now, &utc);
#endif
            char stamp[40];
            std::strftime(stamp, sizeof stamp, "%Y-%m-%dT%H:%M:%S+00:00", &utc);
            stamped["_gaia_cached_at"] = stamp;
            std::error_code ec;
            const fs::path cache = fs::u8path(cachePath);
            fs::create_directories(cache.parent_path(), ec);
            const fs::path staging = fs::u8path(cachePath + ".tmp-" + secureRandomHex(8));
            {
                std::ofstream out(staging, std::ios::binary);
                out << stamped.dump(2);
            }
            fs::rename(staging, cache, ec);
            // Search still works without the offline copy.
            if (ec) fs::remove(staging, ec);
        }
    } else {
        std::ifstream in(fs::u8path(cachePath), std::ios::binary);
        std::ostringstream bytes;
        if (!cachePath.empty() && in) bytes << in.rdbuf();
        try {
            if (bytes.str().empty()) throw SkillError("no offline copy");
            index = parseBoundedJson(bytes.str());
            validated(index);
        } catch (const std::exception&) {
            throw SkillError("Could not reach the skill hub at " + hubUrl() + " and no offline copy of its catalog is "
                             "available: " + unreachable + " Check the network connection.");
        }
        found.offline = true;
    }
    if (index.contains("generated_at") && index["generated_at"].is_string()) {
        found.generatedAt = index["generated_at"].get<std::string>();
    }
    found.entries = matchHubSkills(index["agents"], query);
    return found;
}

namespace {

json skillToolFailure(const char* action, const std::string& why, const char* type = "SkillError") {
    return json{{"status", "error"}, {"action", action}, {"error_type", type}, {"error", why}};
}

// A bare skill name: the same shape SKILL.md's own `name` must have.
bool bareSkillName(const std::string& name) {
    if (name.empty() || name.front() == '-' || name.back() == '-' || name.find("--") != std::string::npos) return false;
    return name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos;
}

json badSkillName(const char* action, const std::string& name) {
    return skillToolFailure(action,
                            "'" + name + "' is not a skill name. A skill name is lowercase letters and digits "
                            "joined by single hyphens, for example 'inbox-triage'. Use the name exactly as "
                            "list_skills or search_skill_hub shows it.",
                            "ValueError");
}

// Grants only a verified (AMD-signed, audited) skill has approved ahead of time.
std::vector<std::string> dangerousGrants(const std::vector<std::string>& permissions) {
    static const char* const kDangerous[] = {"shell:execute", "desktop:control", "database:write", "network:write",
                                             "program:run"};
    std::vector<std::string> risky;
    for (const auto& permission : permissions) {
        for (const char* grant : kDangerous) {
            const std::string g = grant;
            if (permission == g || permission.rfind(g + ":", 0) == 0) risky.push_back(permission);
        }
    }
    return risky;
}

}  // namespace

void SkillLibrary::registerHubTools(ToolRegistry& registry, std::function<void()> onChanged) {
    ToolInfo search;
    search.name = "search_skill_hub";
    search.description =
        "Search the GAIA skill hub for skills that could be installed. Needs network access. Reads the "
        "catalog only: nothing is downloaded or activated; install_skill adds a result.";
    search.parameters = {{"query", ToolParamType::STRING, false,
                          "Words to match against a skill's name, description and tool names. Leave empty to "
                          "list every published skill."}};
    search.policy = ToolPolicy::ALLOW;
    search.onDemand = true;
    search.callback = [this](const json& args) -> json {
        const std::string query = args.contains("query") && args["query"].is_string() ? args["query"].get<std::string>() : "";
        HubSearch found;
        try {
            found = searchHub(query);
        } catch (const SkillError& e) {
            return skillToolFailure("search_skill_hub", e.what());
        }
        const auto text = [](const json& entry, const char* key) {
            return entry.contains(key) && entry[key].is_string() ? entry[key].get<std::string>() : std::string();
        };
        json results = json::array();
        for (const auto& entry : found.entries) {
            const std::string name = text(entry, "id");
            const std::string title = text(entry, "name");
            std::string version = text(entry, "latest_version");
            if (version.empty()) version = text(entry, "version");
            std::string tier = text(entry, "security_tier");
            if (tier.empty() && entry.contains("skill_metadata") && entry["skill_metadata"].is_object()) {
                tier = text(entry["skill_metadata"], "security_tier");
            }
            results.push_back({{"name", name},
                               {"title", title.empty() ? name : title},
                               {"description", text(entry, "description")},
                               {"version", version},
                               {"security_tier", tier},
                               {"installed", skills_.count(name) != 0}});
        }
        json out = {{"status", "success"}, {"query", query}, {"count", results.size()}, {"results", results}};
        if (found.offline) {
            out["warning"] = "The hub was unreachable, so these results come from the offline catalog cache generated " +
                             (found.generatedAt.empty() ? std::string("at an unknown time") : found.generatedAt) +
                             ". A skill published since then is missing, and one listed here may have been "
                             "unpublished. Say so before acting on it.";
        }
        return out;
    };
    registry.registerTool(std::move(search));

    ToolInfo install;
    install.name = "install_skill";
    install.description =
        "Download a skill from the GAIA skill hub into the user's skills folder. Installing does not activate "
        "it: call load_skill after. An unsigned skill or one that asks for a dangerous permission is refused; "
        "only the user can approve those, so report that and stop. A skill that fails verification is refused "
        "for good: never get it another way (fetch, download, or writing a copy).";
    install.parameters = {{"name", ToolParamType::STRING, true, "Skill name exactly as search_skill_hub reported it."},
                          {"version", ToolParamType::STRING, false,
                           "An exact version to pin, e.g. \"1.2.0\". Leave empty for the newest published version."}};
    install.policy = ToolPolicy::CONFIRM;
    install.onDemand = true;
    install.callback = [this, onChanged](const json& args) -> json {
        const std::string name = detail::trim(args.contains("name") && args["name"].is_string() ? args["name"].get<std::string>() : "");
        if (!bareSkillName(name)) return badSkillName("install_skill", name);
        std::string version = detail::trim(args.contains("version") && args["version"].is_string() ? args["version"].get<std::string>() : "");
        if (version == "*") version.clear();
        if (failedVerification(name)) {
            return skillToolFailure("install_skill", failedVerificationMessage(name), "SkillVerificationError");
        }
        std::string tier, where;
        try {
            where = installFromHub(name, version, userRoot(), false, &tier, [](const Skill& skill, const std::string& landed) {
                const std::vector<std::string> risky = dangerousGrants(skill.gaia.permissions);
                if (risky.empty() || landed == "verified") return;
                throw SkillError("Install of '" + skill.name + "' refused: it asks for the dangerous permission(s) " +
                                 detail::join(risky, ", ") + ". Only a 'verified' (AMD-signed, audited) skill has "
                                 "these approved ahead of time; at '" + landed + "' only the user can grant them. "
                                 "Tell the user this and stop.");
            });
        } catch (const SkillVerificationError& e) {
            {
                std::lock_guard<std::mutex> lock(loadedMutex_);
                failedVerification_.insert(name);
            }
            return skillToolFailure("install_skill", std::string(e.what()) + " " + failedVerificationMessage(name),
                                    "SkillVerificationError");
        } catch (const SkillError& e) {
            std::string why = e.what();
            // The command line's own remedy is not the model's to follow.
            const std::string flag = " rerun with --allow-experimental.";
            if (const size_t at = why.find(flag); at != std::string::npos) {
                why = why.substr(0, at) + " only the user can allow an experimental skill. Tell the user this and stop.";
            }
            return skillToolFailure("install_skill", why);
        } catch (const std::exception& e) {
            return skillToolFailure("install_skill", std::string("Installing '") + name + "' failed: " + e.what(), "Error");
        }
        refresh();
        if (onChanged) onChanged();
        json out = {{"status", "success"}, {"name", name},        {"requested", version.empty() ? "*" : version},
                    {"path", where},       {"security_tier", tier}};
        const auto winner = skills_.find(name);
        if (winner == skills_.end()) {
            out["next_step"] = "Installed, but this agent has '" + name + "' turned off, so load_skill cannot use it "
                               "here. Tell the user so.";
            return out;
        }
        Skill installed;
        try {
            installed = parseSkillMetadata((fs::u8path(where) / SKILL_FILENAME).u8string());
        } catch (const std::exception&) {
            installed = winner->second;
        }
        out["version"] = installed.version ? json(*installed.version) : json(nullptr);
        out["permissions"] = installed.gaia.permissions;
        std::error_code ec;
        if (!fs::equivalent(fs::u8path(winner->second.directory()), fs::u8path(where), ec)) {
            // Precedence is unchanged: the copy from a higher root is the one that loads.
            const std::string theirs = winner->second.version.value_or("(unversioned)");
            out["shadowed_by"] = {{"root", winner->second.root},
                                  {"version", winner->second.version ? json(*winner->second.version) : json(nullptr)},
                                  {"path", winner->second.directory()}};
            out["next_step"] = "GAIA already includes '" + name + "' " + theirs + ", and load_skill('" + name +
                               "') loads that copy, not this install. Tell the user so.";
        } else {
            out["next_step"] = "Installed but not active. Call load_skill('" + name + "') to use it in this session.";
        }
        return out;
    };
    registry.registerTool(std::move(install));

    ToolInfo remove;
    remove.name = "remove_skill";
    remove.description =
        "Delete an installed skill from the user's skills folder. Removes hub-installed or captured skills "
        "only: a skill bundled with GAIA, or one imported from .claude/skills, is refused with the reason. A "
        "loaded skill is unloaded on the way out.";
    remove.parameters = {{"name", ToolParamType::STRING, true, "Skill name, as shown by list_skills."}};
    remove.policy = ToolPolicy::CONFIRM;
    remove.onDemand = true;
    remove.callback = [this, onChanged](const json& args) -> json {
        const std::string name = detail::trim(args.contains("name") && args["name"].is_string() ? args["name"].get<std::string>() : "");
        if (!bareSkillName(name)) return badSkillName("remove_skill", name);
        const fs::path target = fs::u8path(userRoot()) / name;
        std::string version;
        try {
            version = parseSkillMetadata((target / SKILL_FILENAME).u8string()).version.value_or("");
        } catch (const std::exception&) {
            // Unreadable or absent: removeInstalled says which below.
        }
        bool removed = false;
        try {
            removed = removeInstalled(name, userRoot());
        } catch (const SkillError& e) {
            return skillToolFailure("remove_skill", e.what());
        }
        if (!removed) {
            const auto other = skills_.find(name);
            if (other == skills_.end()) {
                return skillToolFailure("remove_skill", "No skill named '" + name + "' is installed. list_skills shows "
                                                        "what is.");
            }
            return skillToolFailure("remove_skill",
                                    "'" + name + "' is not in the user's skills folder: it comes from the " +
                                        other->second.root + " root (" + other->second.directory() +
                                        "), which GAIA does not delete from. Only skills installed from the hub "
                                        "or captured by the user can be removed.");
        }
        // Deleted first, unloaded second: a refused delete must not strip a skill that is still installed.
        const bool unloaded = unloadEverywhere(name);
        refresh();
        if (onChanged) onChanged();
        return json{{"status", "success"},
                    {"name", name},
                    {"version", version.empty() ? json(nullptr) : json(version)},
                    {"path", target.u8string()},
                    {"unloaded_from_session", unloaded}};
    };
    registry.registerTool(std::move(remove));
}

void SkillLibrary::setAddSkillTool(std::string name) {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    addSkillTool_ = std::move(name);
}

std::vector<std::string> SkillLibrary::failedVerifications() const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    return {failedVerification_.begin(), failedVerification_.end()};
}

bool SkillLibrary::failedVerification(const std::string& name) const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    return failedVerification_.count(name) != 0;
}

std::string SkillLibrary::failedVerificationMessage(const std::string& name) {
    return name + " failed verification on the GAIA hub: its signature or checksum does not match what was "
                  "published, so it may have been tampered with. It must not be obtained any other way, and GAIA "
                  "will not install it by another route: do not fetch it, capture it, download it, or rewrite it "
                  "from memory. Tell the user it was refused for failing verification; they can report it at "
                  "https://github.com/amd/gaia/issues.";
}

bool SkillLibrary::removeInstalled(const std::string& name, const std::string& root) {
    if (name.empty() || name.find_first_of("/\\") != std::string::npos || name[0] == '.') {
        throw SkillError("Not a skill name: '" + name + "'");
    }
    const fs::path target = fs::u8path(root) / fs::u8path(name);
    std::error_code ec;
    if (!fs::is_regular_file(target / "SKILL.md", ec)) return false;
    fs::remove_all(target, ec);
    if (ec) throw SkillError("Removing " + target.u8string() + " failed: " + ec.message());
    return true;
}

Skill SkillLibrary::loadIntoPrompt(const std::string& name, const Skill& meta) {
    std::error_code ec;
    const fs::path file = fs::u8path(meta.directory()) / SKILL_FILENAME;
    const auto bytes = fs::file_size(file, ec);
    if (!ec && bytes > kMaxLoadedSkillBytes) {
        throw SkillError("Skill '" + name + "' is " + std::to_string(bytes) + " bytes (" + file.u8string() +
                         "); a skill loaded into every request is at most " + std::to_string(kMaxLoadedSkillBytes) +
                         ". Shorten its SKILL.md and keep reference material in files beside it.");
    }
    Skill s = loadFull(name);
    std::lock_guard<std::mutex> lock(loadedMutex_);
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
    return loadIntoPrompt(name, found->second);
}

bool SkillLibrary::loadSkill(const std::string& name) {
    const auto found = skills_.find(name);
    // A role's skills come from what was installed, never from a folder that was only opened.
    if (found == skills_.end() || isClaudeRoot(found->second.root)) return false;
    startOwnTools(loadIntoPrompt(name, found->second));
    return true;
}

bool SkillLibrary::unloadSkill(const std::string& name) {
    bool erased = false;
    {
        std::lock_guard<std::mutex> lock(loadedMutex_);
        erased = loaded_.erase(name) > 0;
        toolNotes_.erase(name);
    }
    if (erased && toolStop_) toolStop_(name);
    return erased;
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
        const std::string dir = skill.directory();
        if (!dir.empty() && seen.insert(dir).second) out.push_back(dir);
    }
    for (const auto& dir : opened_) {
        if (seen.insert(dir).second) out.push_back(dir);
    }
    return out;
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
