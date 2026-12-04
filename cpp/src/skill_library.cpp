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
#include <random>
#include <sstream>
#include <vector>

#include "gaia/http_client.h"
#include "gaia/process.h"
#include "gaia/skill_signing.h"
#include "gaia/types.h"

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

// Mirrors Python's skill_catalog.CATALOG_HEADER in intent.
// The Python agent's catalogue header (skill_catalog.CATALOG_HEADER), with this agent's one grant as the example.
constexpr const char* kCatalogHeader =
    "==== SKILLS ====\n"
    "Installed skills. Each carries instructions for a kind of work; some "
    "pre-approve a program (such as pytest) — until the skill is loaded, each of its "
    "commands waits for the user's approval. Skills combine: "
    "call load_skill for EVERY skill whose description matches any part of the "
    "request — what it reads (files, data, logs, notes, the web) and what it "
    "produces (a deck, workbook, document, report). When several match, load "
    "each one before starting, even if they overlap — also when you realise it "
    "partway through. A skill shown below as (loaded) is loaded; do not load it again.";

// Above every starter skill's description, as in the Python agent.
constexpr size_t kCatalogDescriptionChars = 480;

std::string executableDir() {
#ifdef _WIN32
    wchar_t buf[MAX_PATH];
    const DWORD n = GetModuleFileNameW(nullptr, buf, MAX_PATH);
    if (n == 0 || n == MAX_PATH) return "";
    return fs::path(std::wstring(buf, n)).parent_path().string();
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

std::string homeDir() {
#ifdef _WIN32
    return getEnvVar("USERPROFILE");
#else
    return getEnvVar("HOME");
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
    std::random_device rd;
    std::ostringstream out;
    out << std::hex << rd() << rd() << "-" << counter.fetch_add(1);
    return out.str();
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
        const std::string leaf = it->path().filename().string();
        if (!isInstallLeftover(leaf) || leaf.rfind("." + name + ".", 0) != 0) continue;
        std::error_code timeEc;
        const auto written = fs::last_write_time(it->path(), timeEc);
        if (!timeEc && written < cutoff) stale.push_back(it->path());
    }
    for (const auto& dir : stale) fs::remove_all(dir, ec);
}

/// .claude/skills of the project or the user: parsed the way Claude Code reads them.
bool isClaudeRoot(const std::string& label) { return label.rfind("claude-", 0) == 0; }

} // namespace

std::vector<SkillRoot> SkillLibrary::defaultRoots() {
    std::vector<SkillRoot> roots;
    const std::string exe = executableDir();
    if (!exe.empty()) roots.push_back({"agent-bundled", (fs::path(exe) / "skills").string(), true, false});
    const std::string gaiaHome = getEnvVar("GAIA_HOME");
    const std::string home = homeDir();
    if (!gaiaHome.empty()) {
        roots.push_back({"user", (fs::path(gaiaHome) / "skills").string(), true, false});
    } else if (!home.empty()) {
        roots.push_back({"user", (fs::path(home) / ".gaia" / "skills").string(), true, false});
    }
    std::error_code ec;
    roots.push_back({"claude-project", (fs::current_path(ec) / ".claude" / "skills").string(), false, true});
    if (!home.empty()) {
        roots.push_back({"claude-import", (fs::path(home) / ".claude" / "skills").string(), false, true});
    }
    return roots;
}

SkillLibrary::SkillLibrary(std::vector<SkillRoot> roots) : roots_(std::move(roots)) { refresh(); }

void SkillLibrary::refresh() {
    skills_.clear();
    failures_.clear();
    shadowed_.clear();
    for (const auto& root : roots_) {
        std::error_code ec;
        if (!fs::is_directory(root.path, ec)) continue;
        std::vector<fs::path> dirs;
        for (const auto& entry : fs::directory_iterator(root.path, ec)) {
            if (isInstallLeftover(entry.path().filename().string())) continue;
            if (entry.is_directory(ec) && fs::is_regular_file(entry.path() / "SKILL.md", ec)) {
                dirs.push_back(entry.path());
            }
        }
        std::sort(dirs.begin(), dirs.end());
        for (const auto& dir : dirs) {
            try {
                Skill s = isClaudeRoot(root.label)
                              ? parseProjectSkillMetadata(dir.string(), root.label, root.readOnly)
                              : parseSkillMetadata(dir.string(), root.label, root.readOnly);
                if (excluded_.count(s.name)) continue;
                auto it = skills_.find(s.name);
                if (it != skills_.end()) {
                    shadowed_.push_back(s.name + " (" + root.label + ") shadowed by " + it->second.root);
                    continue;
                }
                skills_.emplace(s.name, std::move(s));
            } catch (const std::exception& e) {
                failures_.push_back(dir.string() + ": " + e.what());
            }
        }
    }
    std::lock_guard<std::mutex> lock(loadedMutex_);
    for (auto it = loaded_.begin(); it != loaded_.end();) {
        if (skills_.find(it->first) == skills_.end()) it = loaded_.erase(it);
        else ++it;
    }
}

std::string SkillLibrary::renderPrompt() const {
    std::ostringstream out;
    bool any = false;
    for (const auto& [name, skill] : skills_) {
        const bool listed = std::any_of(roots_.begin(), roots_.end(), [&](const SkillRoot& r) {
            return r.label == skill.root && r.listed;
        });
        if (!listed || !missingTools(skill).empty()) continue;
        if (!any) out << kCatalogHeader << "\n";
        any = true;
        out << "- " << name << ": " << catalogDescription(skill.description) << "\n";
    }
    // Copied out: the overlay may take a moment (it asks another process), and must not hold the lock.
    std::map<std::string, Skill> loaded;
    {
        std::lock_guard<std::mutex> lock(loadedMutex_);
        loaded = loaded_;
    }
    for (const auto& [name, skill] : loaded) {
        out << "\n==== SKILL: " << name << " (loaded) ====\n";
        if (!skill.directory().empty()) {
            out << "Skill directory: " << skill.directory()
                << " (resolve relative paths in these instructions against it)\n";
        }
        out << withOwnToolNames(learnedBody(skill, nullptr)) << "\n";
    }
    return out.str();
}

void SkillLibrary::setToolView(std::map<std::string, std::string> aliases,
                               std::function<bool(const std::string&)> has) {
    toolAliases_ = std::move(aliases);
    hasTool_ = std::move(has);
}

std::vector<std::string> SkillLibrary::hostedTools(const Skill& skill) const {
    std::vector<std::string> names;
    for (const auto& own : skill.toolNames()) {
        if (!builtInSkillTools_.count(skill.namespacedToolName(own))) names.push_back(own);
    }
    return names;
}

std::string SkillLibrary::missingToolsReason(const std::vector<std::string>& missing) const {
    const bool allWithheld = !missing.empty() && std::all_of(missing.begin(), missing.end(), [this](const auto& t) {
        return withheldTools_.count(t) > 0;
    });
    if (allWithheld) {
        std::string names;
        for (const auto& t : missing) names += (names.empty() ? "" : ", ") + t;
        return "it needs " + names + ", which aren't offered on this PC. " + withheldTools_.at(missing.front());
    }
    return "it needs tools this agent doesn't have (" + json(missing).dump() + "), so it isn't available with this "
           "agent yet.";
}

std::vector<std::string> SkillLibrary::missingTools(const Skill& skill) const {
    std::vector<std::string> missing;
    if (!hasTool_) return missing;
    // A skill's own tools are Python functions: the host built some in, and may run the rest in a tool host.
    if (!(skillToolHost_ && skillToolHost_())) missing = hostedTools(skill);
    for (const auto& required : skill.gaia.toolsRequired) {
        auto alias = toolAliases_.find(required);
        if (hasTool_(alias == toolAliases_.end() ? required : alias->second)) continue;
        if (servedTool_ && !servedTool_(required).empty()) continue;
        missing.push_back(required);
    }
    return missing;
}

std::vector<std::string> SkillLibrary::servedTools(const Skill& skill) const {
    std::vector<std::string> served;
    if (!hasTool_ || !servedTool_) return served;
    for (const auto& required : skill.gaia.toolsRequired) {
        auto alias = toolAliases_.find(required);
        if (hasTool_(alias == toolAliases_.end() ? required : alias->second)) continue;
        if (!servedTool_(required).empty()) served.push_back(required);
    }
    return served;
}

// The name this agent calls a tool a skill names: its own tool where it has one, else the served one.
std::string SkillLibrary::ownName(const std::string& word) const {
    auto alias = toolAliases_.find(word);
    const std::string own = alias == toolAliases_.end() ? word : alias->second;
    if (!servedTool_ || !hasTool_ || hasTool_(own)) return own;
    const std::string served = servedTool_(word);
    return served.empty() ? own : served;
}

std::string SkillLibrary::withOwnToolNames(const std::string& text) const {
    if (toolAliases_.empty()) return text;
    const auto wordChar = [](unsigned char c) { return std::isalnum(c) != 0 || c == '_'; };
    std::string out;
    out.reserve(text.size());
    bool fenced = false;  // inside a ``` block: code, where a tool's name may be someone's identifier
    for (std::size_t lineStart = 0; lineStart < text.size();) {
        std::size_t lineEnd = text.find('\n', lineStart);
        lineEnd = lineEnd == std::string::npos ? text.size() : lineEnd + 1;
        const std::size_t firstChar = text.find_first_not_of(" \t", lineStart);
        const bool fenceLine = firstChar < lineEnd && text.compare(firstChar, 3, "```") == 0;
        if (fenced || fenceLine) {
            out.append(text, lineStart, lineEnd - lineStart);
            if (fenceLine) fenced = !fenced;
            lineStart = lineEnd;
            continue;
        }
        for (std::size_t i = lineStart; i < lineEnd;) {
            if (!wordChar(static_cast<unsigned char>(text[i]))) {
                out += text[i++];
                continue;
            }
            std::size_t end = i;
            while (end < lineEnd && wordChar(static_cast<unsigned char>(text[end]))) ++end;
            const std::string word = text.substr(i, end - i);
            out += ownName(word);
            i = end;
        }
        lineStart = lineEnd;
    }
    return out;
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
    return isClaudeRoot(s.root) ? parseProjectSkillFile(s.directory(), s.root, s.readOnly)
                                : parseSkillFile(s.directory(), s.root, s.readOnly);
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
    ToolInfo list;
    list.name = "list_skills";
    list.description =
        "List the skills installed on this machine (name, description, where it is installed, "
        "loaded or not, and whether its tools exist here), plus any SKILL.md that failed to parse.";
    list.policy = ToolPolicy::ALLOW;
    list.callback = [this](const json&) -> json {
        json items = json::array();
        for (const auto& [name, s] : skills_) {
            items.push_back({{"name", name},
                             {"description", s.description},
                             {"root", s.root},
                             {"version", s.version ? json(*s.version) : json(nullptr)},
                             {"own_tools", s.toolNames()},
                             {"available", missingTools(s).empty()},
                             {"missing_tools", missingTools(s)},
                             {"loaded", isLoaded(name)}});
        }
        return json{{"status", "success"}, {"skills", items}, {"failed", failures_},
                    {"shadowed", shadowed_}};
    };
    registry.registerTool(std::move(list));

    ToolInfo load;
    load.name = "load_skill";
    load.description =
        "Load an installed skill and return its full instructions. Do this before the work "
        "the skill covers, then follow the instructions.";
    load.parameters = {{"name", ToolParamType::STRING, true, "Skill name, as listed."}};
    load.policy = ToolPolicy::ALLOW;
    load.callback = [this](const json& args) -> json {
        const std::string name = args.value("name", "");
        Skill s;
        size_t learned = 0;
        try {
            s = loadEffective(name, &learned);
        } catch (const std::exception& e) {
            return json{{"status", "error"}, {"error", e.what()}};
        }
        const std::vector<std::string> missing = missingTools(s);
        if (!missing.empty()) {
            return json{{"status", "error"},
                        {"missing_tools", missing},
                        {"error", "The '" + s.name + "' skill can't run here: " + missingToolsReason(missing) +
                                  " Tell the user this; don't improvise its steps."}};
        }
        {
            std::lock_guard<std::mutex> lock(loadedMutex_);
            handed_[s.name] = s;
        }
        json out = {{"status", "success"},
                    {"name", s.name},
                    {"directory", s.directory()},
                    {"tier", s.securityTier()},
                    {"instructions", withOwnToolNames(s.body)}};
        if (learned) out["learned_changes"] = learned;
        // Only the tools the host has not built in are out of reach.
        const std::vector<std::string> pythonOnly = hostedTools(s);
        if (!pythonOnly.empty() && !(skillToolHost_ && skillToolHost_())) {
            out["note"] = "This skill also ships Python tools (" +
                          json(pythonOnly).dump() +
                          "), which need the Python GAIA runtime. Follow the instructions with "
                          "the tools you have.";
        }
        return out;
    };
    registry.registerTool(std::move(load));
}

std::string SkillLibrary::userRoot() {
    const std::string gaiaHome = getEnvVar("GAIA_HOME");
    if (!gaiaHome.empty()) return (fs::path(gaiaHome) / "skills").string();
    const std::string home = homeDir();
    if (home.empty()) throw SkillError("Can't find the user skill folder: HOME is not set");
    return (fs::path(home) / ".gaia" / "skills").string();
}

std::string SkillLibrary::installFromFolder(const std::string& source, const std::string& destRoot,
                                            bool allowExperimental, std::string* tierOut) {
    std::error_code ec;
    fs::path src = fs::absolute(source, ec);
    if (fs::is_regular_file(src, ec) && src.filename() == "SKILL.md") src = src.parent_path();
    if (!fs::is_regular_file(src / "SKILL.md", ec)) {
        throw SkillError("No SKILL.md in " + src.string() + ". Point at the skill's folder.");
    }
    // Validates the frontmatter and that the folder is named after the skill.
    const Skill skill = parseSkillFile(src.string(), "user", false, true);
    validateSkill(skill, (src / "SKILL.md").string());
    requirePlainSkillBundle(src.string());
    const SkillSignature sig =
        verifySkillBundle(src.string(), skill.name, skill.version.value_or(""), destRoot);
    if (tierOut) *tierOut = sig.tier();
    if (sig.tier() == "experimental" && !allowExperimental) {
        throw SkillError(
            std::string("'") + skill.name + "' is " +
            (sig.signedBundle ? "signed by a key you haven't trusted (" + sig.keyId + ")"
                              : "unsigned") +
            ", so it is an experimental skill. Install it only if you trust its source: "
            "rerun with --allow-experimental.");
    }

    const fs::path root(destRoot);
    fs::create_directories(root, ec);
    if (ec) throw SkillError("Can't create " + root.string() + ": " + ec.message());
    const fs::path target = root / skill.name;
    if (fs::equivalent(src, target, ec)) return target.string();  // already in place
    removeStaleInstallLeftovers(root, skill.name);
    const std::string suffix = installSuffix();
    const fs::path staging = root / ("." + skill.name + ".installing-" + suffix);
    fs::copy(src, staging, fs::copy_options::recursive, ec);
    if (ec) {
        std::error_code ignore;
        fs::remove_all(staging, ignore);
        throw SkillError("Copying " + src.string() + " failed: " + ec.message());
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
        throw SkillError("Installing into " + target.string() + " failed: " + why +
                         ". Close anything using that folder and install again.");
    }
    fs::remove_all(retired, ec);
    return target.string();
}

std::string SkillLibrary::hubUrl() {
    std::string url = getEnvVar("GAIA_HUB_URL", "https://hub.amd-gaia.ai");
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
        manifest = json::parse(http.get("/skills/" + name + "/manifest.json").body);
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
    std::random_device entropy;
    const fs::path work = fs::temp_directory_path() / ("gaia-skill-" + name + "-" + actual.substr(0, 12) + "-" +
                                                       std::to_string(entropy()) + std::to_string(entropy()));
    fs::remove_all(work, ec);
    fs::create_directories(work / "x");
    const fs::path zip = work / filename;
    std::ofstream(zip, std::ios::binary) << bytes;
#ifdef _WIN32
    // Windows' own tar by full path: it reads zip archives (Git's tar earlier on PATH doesn't), and
    // cmd.exe would run a tar.bat in the working folder first.
    const std::string tar = systemProgramPath("tar.exe");
    // cmd /c drops the first and last quote of a line that starts with one, so the line gets an extra pair.
    const std::string cmd = "\"\"" + tar + "\" -xf \"" + zip.string() + "\" -C \"" + (work / "x").string() + "\"\"";
#else
    const std::string cmd = "unzip -q -o '" + zip.string() + "' -d '" + (work / "x").string() + "'";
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
        const std::string where = installFromFolder(skillDir.string(), destRoot, allowExperimental, tierOut);
        fs::remove_all(work, ec);
        return where;
    } catch (...) {
        fs::remove_all(work, ec);
        throw;
    }
}

json SkillLibrary::searchHub(const std::string& query) {
    HttpClientConfig hc;
    hc.baseUrl = hubUrl();
    hc.timeoutSec = 30;
    HttpClient http(hc);
    json catalog;
    try {
        catalog = json::parse(http.get("/index.json").body);
    } catch (const std::exception& e) {
        throw SkillError("Couldn't read the skill hub's catalog at " + hubUrl() + ": " + e.what() +
                         " Check your network, or set GAIA_HUB_URL.");
    }
    const auto lower = [](std::string s) {
        std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        return s;
    };
    std::vector<std::string> words, shortWords;
    std::istringstream in(lower(query));
    for (std::string word; in >> word;) (word.size() > 2 ? words : shortWords).push_back(word);
    if (words.empty()) words = shortWords;

    std::vector<std::pair<int, json>> found;
    const json entries = catalog.is_object() ? catalog.value("agents", json::array()) : json::array();
    for (const auto& entry : entries) {
        if (!entry.is_object() || entry.value("type", "") != "skill" || entry.value("deprecated", false)) continue;
        const std::string name = entry.value("name", entry.value("id", ""));
        if (name.empty()) continue;
        const std::string haystack = lower(name + " " + entry.value("description", ""));
        int matched = 0;
        for (const auto& word : words) matched += haystack.find(word) != std::string::npos;
        if (!words.empty() && matched == 0) continue;
        found.push_back({matched, json{{"name", name},
                                       {"description", entry.value("description", "")},
                                       {"version", entry.value("latest_version", "")},
                                       {"tier", entry.value("security_tier", "")},
                                       {"own_tools", entry.value("tools_count", 0)}}});
    }
    // Most query words matched first; the catalog's own order breaks ties.
    std::stable_sort(found.begin(), found.end(),
                     [](const auto& a, const auto& b) { return a.first > b.first; });
    json out = json::array();
    for (auto& item : found) out.push_back(std::move(item.second));
    return out;
}

void SkillLibrary::registerHubTools(ToolRegistry& registry, const std::string& destRoot) {
    ToolInfo search;
    search.name = "search_skill_hub";
    search.description =
        "Search GAIA's skill hub for skills that could be installed. Reads the catalog only: nothing is "
        "downloaded. Use install_skill to add a result. Needs the internet.";
    search.parameters = {{"query", ToolParamType::STRING, false,
                          "Words to match against a skill's name and description. Leave empty to list every "
                          "published skill."}};
    search.policy = ToolPolicy::ALLOW;
    search.callback = [this](const json& args) -> json {
        json found;
        try {
            found = searchHub(args.contains("query") && args["query"].is_string() ? args["query"].get<std::string>()
                                                                                  : std::string());
        } catch (const std::exception& e) {
            return json{{"status", "error"}, {"error", e.what()}};
        }
        for (auto& item : found) {
            const auto installed = skills_.find(item.value("name", ""));
            item["installed"] = installed != skills_.end();
            // "Installed" is not "usable": say whether this agent has the tools the skill needs.
            if (installed != skills_.end()) {
                const std::vector<std::string> missing = missingTools(installed->second);
                item["runs_here"] = missing.empty();
                if (!missing.empty()) item["missing_tools"] = missing;
            } else if (hasTool_ && item.value("own_tools", 0) > 0) {
                item["runs_here"] = false;  // it ships tools of its own, which this agent can't run
            }
        }
        return json{{"status", "success"}, {"skills", found}, {"count", found.size()}};
    };
    registry.registerTool(std::move(search));

    ToolInfo install;
    install.name = "install_skill";
    install.description =
        "Download a skill from GAIA's skill hub and install it for this user. The bundle's checksum and "
        "signature are verified first; an unsigned skill is refused. The user is asked before anything is "
        "downloaded.";
    install.parameters = {
        {"name", ToolParamType::STRING, true, "The skill's name, as search_skill_hub lists it."},
        {"version", ToolParamType::STRING, false, "An exact version (default: the latest)."},
    };
    install.policy = ToolPolicy::CONFIRM;
    install.callback = [this, destRoot](const json& args) -> json {
        const std::string name = args.contains("name") && args["name"].is_string() ? args["name"].get<std::string>() : "";
        const std::string version =
            args.contains("version") && args["version"].is_string() ? args["version"].get<std::string>() : "";
        std::string tier, where;
        try {
            where = installFromHub(name, version, destRoot, false, &tier);
        } catch (const std::exception& e) {
            return json{{"status", "error"}, {"error", e.what()}};
        }
        refresh();
        json out = {{"status", "success"}, {"name", name}, {"tier", tier}, {"installed_to", where}};
        const auto now = skills_.find(name);
        if (now != skills_.end()) {
            // An earlier folder's copy of the same name is the one that loads.
            if (now->second.root != "user") {
                out["note"] = "A built-in '" + name + "' skill takes precedence, so the installed copy is not "
                              "the one that loads.";
            }
            const std::vector<std::string> missing = missingTools(now->second);
            if (!missing.empty()) {
                out["missing_tools"] = missing;
                out["note"] = "Installed, but it can't run here yet: " + missingToolsReason(missing);
            }
        }
        return out;
    };
    registry.registerTool(std::move(install));

    ToolInfo remove;
    remove.name = "remove_skill";
    remove.description = "Remove a skill the user installed. Built-in skills can't be removed. The user is asked first.";
    remove.parameters = {{"name", ToolParamType::STRING, true, "The installed skill's name."}};
    remove.policy = ToolPolicy::CONFIRM;
    remove.callback = [this, destRoot](const json& args) -> json {
        const std::string name = args.contains("name") && args["name"].is_string() ? args["name"].get<std::string>() : "";
        bool removed = false;
        try {
            removed = removeInstalled(name, destRoot);
        } catch (const std::exception& e) {
            return json{{"status", "error"}, {"error", e.what()}};
        }
        if (!removed) {
            const bool builtIn = skills_.count(name) > 0;
            return json{{"status", "error"},
                        {"error", builtIn ? "'" + name + "' is a built-in skill, not one the user installed, so it "
                                                         "can't be removed."
                                          : "No installed skill named '" + name + "'."}};
        }
        {
            std::lock_guard<std::mutex> lock(loadedMutex_);
            loaded_.erase(name);
        }
        refresh();
        return json{{"status", "success"}, {"removed", name}};
    };
    registry.registerTool(std::move(remove));
}

bool SkillLibrary::removeInstalled(const std::string& name, const std::string& root) {
    if (name.empty() || name.find_first_of("/\\") != std::string::npos || name[0] == '.') {
        throw SkillError("Not a skill name: '" + name + "'");
    }
    const fs::path target = fs::path(root) / name;
    std::error_code ec;
    if (!fs::is_regular_file(target / "SKILL.md", ec)) return false;
    fs::remove_all(target, ec);
    if (ec) throw SkillError("Removing " + target.string() + " failed: " + ec.message());
    return true;
}

bool SkillLibrary::loadSkill(const std::string& name) {
    if (skills_.find(name) == skills_.end()) return false;
    Skill s = loadFull(name);
    std::lock_guard<std::mutex> lock(loadedMutex_);
    loaded_[name] = std::move(s);
    return true;
}

std::map<std::string, Skill> SkillLibrary::skillsInUse() const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    std::map<std::string, Skill> inUse = handed_;
    for (const auto& [name, skill] : loaded_) inUse[name] = skill;  // the chat's loaded copy is the one rendered
    return inUse;
}

bool SkillLibrary::unloadSkill(const std::string& name) {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    return loaded_.erase(name) > 0;
}

bool SkillLibrary::isLoaded(const std::string& name) const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    return loaded_.count(name) > 0;
}

std::string SkillLibrary::loadedVersion(const std::string& name) const {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    auto it = loaded_.find(name);
    return it == loaded_.end() || !it->second.version ? "" : *it->second.version;
}

} // namespace gaia
