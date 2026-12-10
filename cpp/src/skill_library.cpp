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

#include "gaia/http_client.h"
#include "gaia/json_utils.h"
#include "gaia/process.h"
#include "gaia/secure_random.h"
#include "gaia/skill_signing.h"
#include "gaia/types.h"
#include "path_utils.h"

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
constexpr const char* kCatalogHeader =
    "==== SKILLS ====\n"
    "Installed skills. Each carries instructions for a kind of work. Call load_skill "
    "for every skill whose description matches any part of the request before you "
    "start that part, then follow its instructions.";

constexpr size_t kCatalogDescriptionChars = 240;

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
    for (auto& c : key) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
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

std::vector<SkillRoot> SkillLibrary::defaultRoots() {
    std::vector<SkillRoot> roots;
    const std::string exe = executableDir();
    if (!exe.empty()) roots.push_back({"agent-bundled", (fs::u8path(exe) / "skills").u8string(), true, false});
    const std::string home = paths::homeDir();
    const std::string userSkills = paths::userSkills();
    if (!userSkills.empty()) {
        roots.push_back({"user", userSkills, true, false});
    }
    std::error_code ec;
    const fs::path cwd = fs::current_path(ec);
    const fs::path projectSkills = cwd / ".claude" / "skills";
    // A cloned repository's skills are its author's instructions: they load once the user trusts it.
    const std::string project = ec ? "" : projectFolder(cwd.u8string());
    if (!project.empty() && projectTrusted(project)) {
        roots.push_back({"claude-project", projectSkills.u8string(), false, true});
    } else if (fs::is_directory(projectSkills, ec)) {
        static std::atomic<bool> told{false};
        if (!told.exchange(true)) {
            std::cerr << "gaiacpp: not loading the skills in " << projectSkills.u8string()
                      << ": this project folder isn't trusted. To load them, run: gaia trust add \"" << project
                      << "\"\n";
        }
    }
    if (!home.empty()) {
        roots.push_back({"claude-import", (fs::u8path(home) / ".claude" / "skills").u8string(), false, true});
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
        const fs::path rootPath = fs::u8path(root.path);
        if (!fs::is_directory(rootPath, ec)) continue;
        std::vector<fs::path> dirs;
        for (const auto& entry : fs::directory_iterator(rootPath, ec)) {
            if (isInstallLeftover(entry.path().filename().u8string())) continue;
            if (entry.is_directory(ec) && fs::is_regular_file(entry.path() / "SKILL.md", ec)) {
                dirs.push_back(entry.path());
            }
        }
        std::sort(dirs.begin(), dirs.end());
        for (const auto& dir : dirs) {
            try {
                Skill s = isClaudeRoot(root.label)
                              ? parseProjectSkillMetadata(dir.u8string(), root.label, root.readOnly)
                              : parseSkillMetadata(dir.u8string(), root.label, root.readOnly);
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

std::string SkillLibrary::renderPrompt() const {
    std::ostringstream out;
    bool any = false;
    for (const auto& [name, skill] : skills_) {
        const bool listed = std::any_of(roots_.begin(), roots_.end(), [&](const SkillRoot& r) {
            return r.label == skill.root && r.listed;
        });
        if (!listed) continue;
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
        "loaded or not), plus any SKILL.md that failed to parse.";
    list.policy = ToolPolicy::ALLOW;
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
        if (!s.isInstructionOnly()) {
            out["note"] = "This skill also ships Python tools (" +
                          json(s.toolNames()).dump() +
                          "), which need the Python GAIA runtime. Follow the instructions with "
                          "the tools you have.";
        }
        return out;
    };
    registry.registerTool(std::move(load));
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

bool SkillLibrary::loadSkill(const std::string& name) {
    const auto found = skills_.find(name);
    // A role's skills come from what was installed, never from a folder that was only opened.
    if (found == skills_.end() || isClaudeRoot(found->second.root)) return false;
    std::error_code ec;
    const fs::path file = fs::path(found->second.directory()) / "SKILL.md";
    const auto bytes = fs::file_size(file, ec);
    if (!ec && bytes > kMaxLoadedSkillBytes) {
        throw SkillError("Skill '" + name + "' is " + std::to_string(bytes) + " bytes (" + file.string() +
                         "); a skill loaded into every request is at most " + std::to_string(kMaxLoadedSkillBytes) +
                         ". Shorten its SKILL.md and keep reference material in files beside it.");
    }
    Skill s = loadFull(name);
    std::lock_guard<std::mutex> lock(loadedMutex_);
    loaded_[name] = std::move(s);
    return true;
}

bool SkillLibrary::unloadSkill(const std::string& name) {
    std::lock_guard<std::mutex> lock(loadedMutex_);
    return loaded_.erase(name) > 0;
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

} // namespace gaia
