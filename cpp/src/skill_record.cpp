// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_record.h"

#include <algorithm>
#include <chrono>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <set>
#include <sstream>

#include <nlohmann/json.hpp>

#include "gaia/skill.h"

namespace gaia {

namespace fs = std::filesystem;
using json = nlohmann::json;

const char* const kSkillRecordFile = "skill-lock.json";
const char* const kSkillActivityFile = "skill-activity.jsonl";

namespace {

constexpr int kSchemaVersion = 1;

// src/gaia/skills/lock.py reads every field with these same rules, and both
// suites run tests/fixtures/skill_record/cases.json: missing or null means the
// default, and a value of the wrong type is refused, never converted.

[[noreturn]] void fail(const std::string& where, const std::string& what) {
    throw SkillValidationError(where + ": " + what + " Fix the entry in " + kSkillRecordFile +
                               ", or remove and re-add the skill.");
}

[[noreturn]] void failDocument(const std::string& where, const std::string& what) {
    throw SkillValidationError(where + ": " + what +
                               " Fix the file, or delete it and re-add your skills.");
}

std::string str(const json& obj, const char* key, const std::string& where,
                const std::string& label = "") {
    const auto it = obj.find(key);
    if (it == obj.end() || it->is_null()) return "";
    if (!it->is_string()) fail(where, "'" + (label.empty() ? key : label) + "' must be a string.");
    return it->get<std::string>();
}

bool flag(const json& obj, const char* key, bool fallback, const std::string& where,
          const std::string& label = "") {
    const auto it = obj.find(key);
    if (it == obj.end() || it->is_null()) return fallback;
    if (!it->is_boolean()) {
        fail(where, "'" + (label.empty() ? key : label) + "' must be true or false.");
    }
    return it->get<bool>();
}

std::vector<std::string> strList(const json& obj, const char* key, const std::string& where) {
    std::vector<std::string> out;
    const auto it = obj.find(key);
    if (it == obj.end() || it->is_null()) return out;
    if (!it->is_array()) fail(where, std::string("'") + key + "' must be a list of strings.");
    for (const auto& v : *it) {
        if (!v.is_string()) fail(where, std::string("'") + key + "' must be a list of strings.");
        out.push_back(v.get<std::string>());
    }
    return out;
}

template <typename E>
E choice(const std::string& value, const std::vector<std::pair<const char*, E>>& allowed,
         E unset, const std::string& field, const std::string& where) {
    if (value.empty()) return unset;
    std::string names;
    for (const auto& [name, e] : allowed) {
        if (value == name) return e;
        names += (names.empty() ? "" : ", ") + std::string(name);
    }
    fail(where, "'" + field + "' is '" + value + "'; expected one of " + names + ".");
}

SafetyResult safety(const std::string& v, const std::string& field, const std::string& where) {
    return choice<SafetyResult>(v,
                                {{"passed", SafetyResult::Passed},
                                 {"review", SafetyResult::Review},
                                 {"blocked", SafetyResult::Blocked}},
                                SafetyResult::Unset, field, where);
}

bool isAsciiLetter(char c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z'); }

// A ".." segment (Windows also drops trailing dots and spaces, so ".. " and
// "..." count) or a drive-relative path such as "C:x".
bool stepsOutside(const std::string& program) {
    if (program.size() >= 2 && isAsciiLetter(program[0]) && program[1] == ':' &&
        (program.size() == 2 || (program[2] != '/' && program[2] != '\\'))) {
        return true;
    }
    std::string p = program;
    for (auto& c : p) {
        if (c == '\\') c = '/';
    }
    std::stringstream parts(p);
    std::string part;
    while (std::getline(parts, part, '/')) {
        const auto kept = part.find_last_not_of(". ");
        const auto dots = std::count(part.begin(), part.end(), '.');
        if (kept == std::string::npos && dots >= 2) return true;
    }
    return false;
}

ReviewedCommand parseCommand(const json& item, const std::string& where) {
    if (!item.is_object()) fail(where, "every 'commands' item must be an object.");
    ReviewedCommand c;
    c.id = str(item, "id", where);
    c.program = str(item, "program", where);
    if (c.id.empty() || c.program.empty()) {
        fail(where, "a reviewed command needs both 'id' and 'program'.");
    }
    if (stepsOutside(c.program)) {
        fail(where, "command '" + c.id + "' names '" + c.program +
                        "'; a reviewed command may not step outside the skill folder with '..' or "
                        "name a drive-relative path.");
    }
    const std::string kind = str(item, "kind", where);
    c.kind = choice<CommandKind>(kind.empty() ? "change" : kind,
                                 {{"read", CommandKind::Read},
                                  {"change", CommandKind::Change},
                                  {"irreversible", CommandKind::Irreversible}},
                                 CommandKind::Change, "kind", where);
    c.label = str(item, "label", where);
    c.templateText = str(item, "template", where);
    c.programSha256 = str(item, "program_sha256", where);
    c.subcommand = strList(item, "subcommand", where);
    c.flags = strList(item, "flags", where);
    c.switches = strList(item, "switches", where);
    return c;
}

const json* listField(const json& entry, const char* key, const std::string& where) {
    const auto it = entry.find(key);
    if (it == entry.end() || it->is_null()) return nullptr;
    if (!it->is_array()) fail(where, std::string("'") + key + "' must be a list.");
    return &*it;
}

// Capitals, digits and _, ending in what it holds: a record can't set PATH or PYTHONPATH.
bool namesASecret(const std::string& v) {
    const auto plain = [](char c) { return (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_'; };
    if (v.empty() || v[0] < 'A' || v[0] > 'Z' || !std::all_of(v.begin(), v.end(), plain)) return false;
    for (const std::string end : {"TOKEN", "KEY", "SECRET", "PASSWORD"}) {
        if (v.size() > end.size() && v.compare(v.size() - end.size(), end.size(), end) == 0) return true;
    }
    return false;
}

SkillRecord parseEntry(const std::string& key, const json& entry, const std::string& file) {
    if (!entry.is_object()) fail(file, "every entry of 'skills' must be a JSON object.");
    SkillRecord r;
    r.name = str(entry, "name", file);
    r.version = str(entry, "version", file);
    if (r.name.empty() || r.version.empty()) {
        fail(file, "a lock entry is missing 'name' and/or 'version'.");
    }
    (void)key;
    const std::string where = file + " (skill '" + r.name + "')";
    r.source = str(entry, "source", where);
    if (r.source.empty()) r.source = "hub";
    r.installedTier = str(entry, "installed_tier", where);
    r.contentDigest = str(entry, "content_digest", where);
    r.codeDigest = str(entry, "code_digest", where);
    r.captured = flag(entry, "captured", false, where);
    // A captured skill's code stays inert until a promote records true.
    r.codeTrusted = flag(entry, "code_trusted", !r.captured, where);
    r.goesOnline = flag(entry, "goes_online", true, where);
    r.hostedModel = flag(entry, "hosted_model", true, where);
    r.overlaps = strList(entry, "overlaps", where);
    r.replaces = strList(entry, "replaces", where);
    r.secretEnv = strList(entry, "secret_env", where);
    for (const auto& variable : r.secretEnv) {
        if (!namesASecret(variable)) {
            fail(where, "'secret_env' names '" + variable +
                            "'; use a variable such as ACME_TOKEN that ends in TOKEN, KEY, SECRET or PASSWORD.");
        }
    }
    r.access = choice<SkillAccess>(str(entry, "access", where),
                                   {{"off", SkillAccess::Off},
                                    {"read-only", SkillAccess::ReadOnly},
                                    {"read-write", SkillAccess::ReadWrite}},
                                   SkillAccess::Unset, "access", where);
    r.setupState = choice<SetupState>(str(entry, "setup_state", where),
                                      {{"needed", SetupState::Needed},
                                       {"done", SetupState::Done},
                                       {"failed", SetupState::Failed}},
                                      SetupState::Unset, "setup_state", where);

    if (const json* commands = listField(entry, "commands", where)) {
        std::set<std::string> ids;
        for (const auto& item : *commands) {
            ReviewedCommand c = parseCommand(item, where);
            if (!ids.insert(c.id).second) fail(where, "two reviewed commands share an 'id'.");
            r.commands.push_back(std::move(c));
        }
    }

    if (const auto it = entry.find("safety"); it != entry.end() && !it->is_null()) {
        if (!it->is_object()) fail(where, "'safety' must be an object.");
        r.safety.result =
            safety(str(*it, "result", where, "safety.result"), "safety.result", where);
        r.safety.scripted =
            safety(str(*it, "scripted", where, "safety.scripted"), "safety.scripted", where);
        r.safety.review =
            safety(str(*it, "review", where, "safety.review"), "safety.review", where);
        r.safety.model = str(*it, "model", where, "safety.model");
        r.safety.checklist = str(*it, "checklist", where, "safety.checklist");
        r.safety.digest = str(*it, "digest", where, "safety.digest");
        r.safety.checkedAt = str(*it, "checked_at", where, "safety.checked_at");
    }

    if (const json* grants = listField(entry, "always_run", where)) {
        for (const auto& g : *grants) {
            if (!g.is_object()) fail(where, "every 'always_run' item must be an object.");
            AlwaysRunGrant grant;
            grant.action = str(g, "action", where, "always_run.action");
            grant.allChanges = flag(g, "all_changes", false, where, "always_run.all_changes");
            if (grant.action.empty() && !grant.allChanges) {
                fail(where, "an 'always_run' grant names no action and is not for all changes.");
            }
            grant.commandDigest = str(g, "command_digest", where, "always_run.command_digest");
            grant.grantedAt = str(g, "granted_at", where, "always_run.granted_at");
            grant.via = str(g, "via", where, "always_run.via");
            if (!grant.action.empty() && r.command(grant.action) == nullptr) {
                fail(where, "an 'always_run' grant names '" + grant.action +
                                "', which is not one of its reviewed commands.");
            }
            r.alwaysRun.push_back(std::move(grant));
        }
    }

    if (const auto it = entry.find("file_digests"); it != entry.end() && !it->is_null()) {
        if (!it->is_object()) fail(where, "'file_digests' must map file paths to digests.");
        for (const auto& [path, digest] : it->items()) {
            if (!digest.is_string()) fail(where, "'file_digests' must map file paths to digests.");
            r.fileDigests[path] = digest.get<std::string>();
        }
    }
    r.signInFiles = strList(entry, "sign_in_files", where);
    return r;
}

}  // namespace

const ReviewedCommand* SkillRecord::command(const std::string& id) const {
    for (const auto& c : commands) {
        if (c.id == id) return &c;
    }
    return nullptr;
}

SkillRecords parseSkillRecords(const std::string& text, const std::string& where) {
    json doc;
    try {
        doc = json::parse(text);
    } catch (const json::parse_error& e) {
        throw SkillValidationError(where + " is not readable JSON: " + e.what() +
                                   ". Fix the file, or delete it and re-add your skills.");
    }
    if (!doc.is_object()) failDocument(where, "must contain a JSON object with a 'skills' map.");
    const auto version = doc.find("schema_version");
    if (version != doc.end() && !(version->is_number_integer() && *version == kSchemaVersion)) {
        throw SkillValidationError(where + " is schema v" + version->dump() +
                                   "; this gaiacpp reads v" + std::to_string(kSchemaVersion) +
                                   ". Update gaiacpp, or delete the lock and re-add your skills.");
    }
    SkillRecords out;
    const auto skills = doc.find("skills");
    if (skills == doc.end() || skills->is_null()) return out;
    if (!skills->is_object()) failDocument(where, "'skills' must be an object keyed by skill name.");
    for (const auto& [key, entry] : skills->items()) {
        out[key] = parseEntry(key, entry, where);
    }
    return out;
}

SkillRecords loadSkillRecords(const std::string& skillsRoot) {
    const fs::path file = fs::u8path(skillsRoot) / kSkillRecordFile;
    std::error_code ec;
    const fs::file_status status = fs::status(file, ec);
    if (status.type() == fs::file_type::not_found) return {};
    if (ec || status.type() != fs::file_type::regular) {
        throw SkillValidationError(file.u8string() + " is not a readable file" +
                                   (ec ? " (" + ec.message() + ")" : std::string()) +
                                   ". Fix the file, or delete it and re-add your skills.");
    }
    std::ifstream in(file, std::ios::binary);
    if (!in) {
        throw SkillValidationError(file.u8string() +
                                   " exists but cannot be opened. Check its permissions.");
    }
    std::stringstream buffer;
    buffer << in.rdbuf();
    return parseSkillRecords(buffer.str(), file.u8string());
}

void appendSkillActivity(const std::string& skillsRoot, json line) {
    if (skillsRoot.empty()) throw std::runtime_error("the skills folder is not known");
    constexpr std::uintmax_t kMaxBytes = 2u * 1024u * 1024u;
    const fs::path file = fs::u8path(skillsRoot) / kSkillActivityFile;
    std::error_code ec;
    if (const auto size = fs::file_size(file, ec); !ec && size >= kMaxBytes) {
        fs::path old = file;
        old += ".1";
        fs::rename(file, old, ec);  // on failure the list just grows until the next try
    }
    const std::time_t now = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc{};
#ifdef _WIN32
    gmtime_s(&utc, &now);
#else
    gmtime_r(&now, &utc);
#endif
    char at[32];
    std::strftime(at, sizeof at, "%Y-%m-%dT%H:%M:%S+00:00", &utc);
    line["at"] = at;
    // One write, so a line from another chat never lands inside this one.
    const std::string text = line.dump(-1, ' ', false, json::error_handler_t::replace) + "\n";
    std::ofstream out(file, std::ios::binary | std::ios::app);
    out.write(text.data(), static_cast<std::streamsize>(text.size()));
    out.flush();
    if (!out) throw std::runtime_error("cannot write " + file.u8string());
}

}  // namespace gaia
