// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_library.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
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

namespace {
// Skills name the Python agent's tools; these do the same job here under another name.
bool renamedHere(const std::string& tool) {
    static const std::set<std::string> kRenamed = {
        "read_file", "write_file", "edit_file", "find_files", "search_file_content", "run_shell_command",
        "run_python", "search_web", "fetch_page", "search_code_index"};
    return kRenamed.count(tool) > 0;
}
}  // namespace

std::string SkillLibrary::toolsNotice(const Skill& skill) const {
    std::string names;
    if (registry_) {
        for (const auto& tool : skill.gaia.toolsRequired) {
            if (renamedHere(tool) || registry_->hasTool(tool)) continue;
            names += (names.empty() ? "" : ", ") + tool;
        }
    }
    std::string notice = skill.missingToolsNotice();
    if (!skill.isInstructionOnly() && (skill.root == "user" || skill.root == "agent-bundled") && !skill.readOnly &&
        registry_ && registry_->isEnabled("run_skill_tool")) {
        notice = "For this skill's Python tools call run_skill_tool with skill=" + skill.name +
                 ", tool=<bare name>, arguments=<object>. Each call needs verified code and user approval. "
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

std::string SkillLibrary::renderPrompt() const {
    return renderPromptWithStatus(nullptr);
}

// Collect the status while rendering so overlays, notices and estimates describe
// the same prompt. Instructions returned by load_skill live in history only.
std::string SkillLibrary::renderPromptWithStatus(json* status) const {
    std::ostringstream out;
    bool any = false;
    for (const auto& [name, skill] : skills_) {
        const bool listed = std::any_of(roots_.begin(), roots_.end(), [&](const SkillRoot& r) {
            return r.label == skill.root && r.listed;
        });
        // A skill this setup can't load is left out, as gaiapy's catalogue does: listed, the model offers it.
        if (!listed || !unavailableReason(skill).empty()) continue;
        if (!cannotOffer(skill).empty()) continue;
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
        const std::string notice = toolsNotice(skill);
        if (!notice.empty()) out << notice << "\n\n";
        const auto body = learnedBody(skill, nullptr);
        out << body << "\n";
        if (status) {
            (*status)["loaded"].push_back({{"name", name}, {"description", skill.description},
                                          {"security_tier", skill.securityTier()},
                                          {"prompt_tokens_estimate", estimateTokens(body)},
                                          {"active_this_turn", true}});
        }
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

void SkillLibrary::registerTools(ToolRegistry& registry) {
    registry_ = &registry;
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
            if (!cannotOffer(s).empty() || !unavailableReason(s).empty()) continue;
            items.push_back({{"name", name},
                             {"description", s.description},
                             {"root", s.root},
                             {"version", s.version ? json(*s.version) : json(nullptr)},
                             {"own_tools", s.toolNames()},
                             {"loaded", isLoaded(name)}});
        }
        return json{{"status", "success"}, {"skills", items}, {"failed", failures_},
                    {"shadowed", shadowed_}};
    };
    registry.registerTool(std::move(list));

    ToolInfo status;
    status.name = "skill_status";
    status.description =
        "Show skills pinned in the system prompt, their estimated token cost, and which other skills "
        "are open in chat history or available to load. Total includes the catalog, excluding chat history.";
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
        Skill s;
        size_t learned = 0;
        try {
            s = loadEffective(name, &learned);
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
            opened_.insert(s.directory());
        }
        // Ahead of the instructions, so "call X first" is not read as an order to follow.
        const std::string notice = toolsNotice(s);
        json out = {{"status", "success"},
                    {"name", s.name},
                    {"directory", s.directory()},
                    {"tier", s.securityTier()},
                    {"instructions", notice.empty() ? s.body : notice + "\n\n" + s.body}};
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
        if (loaded_.count(name))
            return {{"status", "error"}, {"error", "The session or its role requires this skill."}};
        const auto found = skills_.find(name);
        if (found == skills_.end() || !opened_.erase(found->second.directory()))
            return {{"status", "error"}, {"error", "This skill is not open."}};
        return {{"status", "success"}, {"name", name}};
    };
    registry.registerTool(std::move(unload));
}

std::string SkillLibrary::userRoot() {
    const std::string root = paths::userSkills();
    if (root.empty()) throw SkillError("Can't find the user skill folder: HOME is not set");
    return root;
}

std::string SkillLibrary::installFromFolder(const std::string& source, const std::string& destRoot,
                                            bool allowExperimental, std::string* tierOut) {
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
        throw SkillError("The downloaded bundle for '" + name + "' " + ver + " hashes to " + actual +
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
        const std::string where = installFromFolder(skillDir.u8string(), destRoot, allowExperimental, tierOut);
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
    loadIntoPrompt(name, found->second);
    return true;
}

bool SkillLibrary::unloadSkill(const std::string& name) {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    // A prompt skill can also have been opened by the model. Drop both grants.
    const auto found = skills_.find(name);
    const bool opened = found != skills_.end() && opened_.erase(found->second.directory());
    return loaded_.erase(name) > 0 || opened;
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

bool SkillLibrary::grantsBinary(const std::string& binary) const {
    const std::string wanted = "shell:execute:" + binary;
    const auto grants = [&wanted](const Skill& s) {
        if (s.readOnly || (s.root != "agent-bundled" && s.root != "user") || s.securityTier() == "experimental") {
            return false;
        }
        return std::any_of(s.gaia.permissions.begin(), s.gaia.permissions.end(),
                           [&wanted](const std::string& p) { return gaia::detail::trimAllSpace(p) == wanted; });
    };
    std::lock_guard<std::mutex> lock(loadedMutex_);
    for (const auto& [name, skill] : loaded_) {
        if (grants(skill)) return true;
    }
    for (const auto& [name, skill] : skills_) {
        if (opened_.count(skill.directory()) && grants(skill)) return true;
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
