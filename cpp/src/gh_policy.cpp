// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/gh_policy.h"

#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "gaia/security.h"
#include "text_util.h"

namespace gaia {
namespace {

using Names = std::set<std::string>;

const char* const kClosesIssue = "closing an issue ends someone else's thread";
const char* const kClosesPr = "closing a pull request ends someone else's contribution";
const char* const kMergesPr = "merging a pull request lands code on someone else's branch";
const char* const kDeletes = "deleting on GitHub ends someone else's work and can't be undone";
const char* const kApiWrite =
    "a gh api write can change any resource with any method, which no one-line approval can describe";
const char* const kOtherHost = "it sends the request to a server other than GitHub";

struct Sub {
    Names reads;
    Names writes;
    std::map<std::string, std::string> refused;
    Names valueFlags;
    Names deniedFlags;
    bool flagAllowlist = false;  // a read-only subcommand takes reviewed flags only
};

const Names& commonValueFlags() {
    static const Names names = {"-R",       "--repo",   "-L",         "--limit",    "-s",       "--state",
                                "-l",       "--label",  "-a",         "--assignee", "-A",       "--author",
                                "-S",       "--search", "-q",         "--jq",       "-t",       "--template",
                                "--json",   "--milestone", "--owner", "--branch",   "--workflow", "--user",
                                "--sort",   "--order",  "--status",   "--visibility"};
    return names;
}

const Names& readAllowedFlags() {
    static const Names names = {"--log",       "--log-failed",  "--exit-status", "--verbose", "--comments",
                                "--source",    "--fork",        "--no-archived", "--archived", "--paginate"};
    return names;
}

const std::map<std::string, Sub>& table() {
    static const std::map<std::string, Sub> subs = [] {
        const Names readDenied = {"-w", "--web", "--watch"};
        const Names writeDenied = {"-F", "--body-file", "-e", "--editor", "-w", "--web", "--watch"};
        const auto readOnly = [&](Names reads) {
            Sub s;
            s.reads = std::move(reads);
            s.valueFlags = commonValueFlags();
            s.deniedFlags = readDenied;
            s.flagAllowlist = true;
            return s;
        };
        const auto mixed = [&](Names reads, Names writes, std::map<std::string, std::string> refused) {
            Sub s;
            s.reads = std::move(reads);
            s.writes = std::move(writes);
            s.refused = std::move(refused);
            s.deniedFlags = writeDenied;
            return s;
        };
        std::map<std::string, Sub> m;
        m["issue"] = mixed({"list", "view", "status"}, {"create", "comment", "edit"}, {{"close", kClosesIssue}});
        m["pr"] = mixed({"list", "view", "diff", "checks", "status"}, {"create", "comment"},
                        {{"merge", kMergesPr}, {"close", kClosesPr}});
        m["label"] = mixed({"list"}, {"create", "edit"}, {});
        m["repo"] = readOnly({"list", "view"});
        m["release"] = readOnly({"list", "view"});
        m["run"] = readOnly({"list", "view"});
        m["search"] = readOnly({"issues", "prs", "repos", "code", "commits"});
        // -t is --show-token here: it prints the credential `gh auth token` is kept from.
        Sub auth = readOnly({"status"});
        auth.valueFlags = {"-h", "--hostname", "--json", "-q", "--jq", "--template"};
        auth.deniedFlags = {"-w", "--web", "--watch", "-t", "--show-token"};
        m["auth"] = auth;
        return m;
    }();
    return subs;
}

// The flag a word spells (--repo=x is --repo), or "" when it can't be told: -Lw, -L5, --.
std::string flagName(const std::string& word) {
    if (word == "--") return "";
    if (word.rfind("--", 0) == 0) return word.substr(0, word.find('='));
    if (word.size() == 2 || (word.size() > 2 && word[2] == '=')) return word.substr(0, 2);
    return "";
}

bool isFlag(const std::string& word) { return word.size() > 1 && word[0] == '-'; }

GhVerdict refused(const char* why) { return {GhAccess::Refused, why}; }

GhVerdict classifyApi(const std::vector<std::string>& argv) {
    static const Names bodyFlags = {"-f", "--field", "-F", "--raw-field", "--input"};
    static const Names valueFlags = {"-H", "--header", "-q", "--jq", "-t", "--template", "--cache", "-p",
                                     "--preview"};
    static const Names plainFlags = {"--paginate", "--slurp", "--verbose", "-i", "--include", "--silent"};
    bool endpoint = false;
    bool uncertain = false;
    for (size_t i = 2; i < argv.size(); ++i) {
        const std::string& t = argv[i];
        if (!isFlag(t)) {
            if (endpoint) {
                uncertain = true;  // gh api takes one endpoint
            } else {
                endpoint = true;
                if (detail::lowerAscii(t) == "graphql") return refused(kApiWrite);
                if (t.find("://") != std::string::npos) uncertain = true;
            }
            continue;
        }
        // -fkey=v and -XPOST carry their value in the same word.
        if (t[1] == 'f' || t[1] == 'F') return refused(kApiWrite);
        if (t[1] == 'X' && t.size() > 2) {
            if (detail::lowerAscii(t.substr(t[2] == '=' ? 3 : 2)) != "get") return refused(kApiWrite);
            continue;
        }
        const std::string name = flagName(t);
        if (bodyFlags.count(name)) return refused(kApiWrite);
        if (name == "--hostname") return refused(kOtherHost);
        if (name == "-X" || name == "--method") {
            const size_t eq = t.find('=');
            if (eq == std::string::npos && i + 1 >= argv.size()) return {};
            const std::string method = eq != std::string::npos ? t.substr(eq + 1) : argv[++i];
            if (detail::lowerAscii(method) != "get") return refused(kApiWrite);
            continue;
        }
        if (valueFlags.count(name)) {
            if (t.find('=') == std::string::npos) ++i;
            continue;
        }
        if (!plainFlags.count(name)) uncertain = true;
    }
    if (!endpoint || uncertain) return {};
    return {GhAccess::Read, ""};
}

GhVerdict classifyArgs(const std::vector<std::string>& argv) {
    // A flag ahead of the subcommand (gh -R x issue list) is left to the shell's usual rules.
    if (argv.size() < 3 || isFlag(argv[1])) return {};
    if (argv[1] == "api") return classifyApi(argv);
    const std::string& action = argv[2];
    if (action == "delete") return refused(kDeletes);
    const auto sub = table().find(argv[1]);
    if (sub == table().end()) return {};
    const Sub& rule = sub->second;
    if (const auto why = rule.refused.find(action); why != rule.refused.end()) return refused(why->second.c_str());
    const bool read = rule.reads.count(action) > 0;
    if (!read && !rule.writes.count(action)) return {};
    for (size_t i = 3; i < argv.size(); ++i) {
        if (!isFlag(argv[i])) continue;
        const std::string name = flagName(argv[i]);
        if (name.empty() || rule.deniedFlags.count(name)) return {};
        if (rule.flagAllowlist && !rule.valueFlags.count(name) && !readAllowedFlags().count(name)) return {};
    }
    return {read ? GhAccess::Read : GhAccess::Write, ""};
}

bool isGh(const std::string& program, bool posixShell) {
    if (posixShell) return program == "gh";
    const std::string lower = detail::lowerAscii(program);
    return lower == "gh" || lower == "gh.exe";
}

// bash turns an unquoted * ? [ into file names and {a,b} into words, so the words checked are not the ones run.
bool expands(const std::string& command) {
    char quote = 0;
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        if (quote) {
            if (c == quote) quote = 0;
        } else if (c == '"' || c == '\'') {
            quote = c;
        } else if (c == '*' || c == '?' || c == '[') {
            return true;
        } else if (c == '{') {
            const std::string inside = command.substr(i, command.find('}', i) - i);
            if (inside.find(',') != std::string::npos || inside.find("..") != std::string::npos) return true;
        }
    }
    return false;
}

}  // namespace

GhVerdict classifyGhCommand(const std::string& command, bool posixShell) {
    std::vector<std::vector<std::string>> segments;
    if (!splitShellCommand(dropQuietRedirects(command, posixShell), posixShell, segments)) return {};
    for (const auto& argv : segments) {
        if (argv.empty() || !isGh(argv[0], posixShell)) continue;
        const GhVerdict v = classifyArgs(argv);
        if (v.access == GhAccess::Refused) return v;
    }
    // cmd.exe runs a gh.bat in the current folder before the real gh, so there the grant only refuses.
    if (!posixShell) return {};
    if (segments.size() != 1 || segments[0].empty() || !isGh(segments[0][0], posixShell)) return {};
    if (expands(command)) return {};
    return classifyArgs(segments[0]);
}

}  // namespace gaia
