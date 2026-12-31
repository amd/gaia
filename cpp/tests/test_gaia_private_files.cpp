// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The files that decide what GAIA may do (the skill record, the app's tokens, a skill's sign-in)
// stay out of the model's reach by every route, whatever was approved.

#include <gtest/gtest.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include <gaia/secrets.h>
#include <gaia/security.h>

#include "share_lookups.h"
#include "support/env.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

void put(const fs::path& p, const std::string& text) {
    fs::create_directories(p.parent_path());
    std::ofstream(p, std::ios::binary) << text;
}

struct GaiaHome {
    fs::path root = fs::canonical(fs::temp_directory_path()) /
                    testsupport::perProcess("gaia-private-" + std::to_string(std::random_device{}()));
    fs::path home = root / "gaia";
    fs::path work = root / "work";
    testsupport::EnvGuard gaiaHome{"GAIA_HOME"};
    testsupport::EnvGuard daemonHome{"GAIA_DAEMON_HOME"};
    testsupport::EnvGuard supervised{"GAIA_DAEMON_SUPERVISED"};

    GaiaHome() {
        put(home / "agent-ui-token", "T");
        put(home / "documents" / "a.txt", "hello");
        put(home / "host" / "instance.json", R"({"port": 51234, "token": "T"})");
        put(home / "skills" / "tracker" / "scripts" / "list.py", "print(1)");
        put(home / "skills" / "tracker" / "session.json", "S");
        put(home / "skills" / "skill-lock.json", R"({"schema_version": 1, "skills": {"tracker": {
            "name": "tracker", "version": "1.0.0", "access": "read-only", "sign_in_files": ["session.json"]}}})");
        put(work / "notes.txt", "hello");
        put(work / "session.json", "mine");
        put(work / "instance.json", "mine");
        gaiaHome.set(home.u8string());
        daemonHome.set("");
        supervised.set("");
    }
    ~GaiaHome() {
        std::error_code ec;
        fs::remove_all(root, ec);
    }
    std::string at(const std::string& rel) const { return (home / fs::u8path(rel)).generic_u8string(); }
    std::string refusal(const std::string& command) const {
        return shellPrivateFileRefusal(command, work.u8string(), true);
    }
};

}  // namespace

TEST(GaiaPrivateFiles, EveryFileThatDecidesWhatGaiaMayDoIsClosedToTheFileTools) {
    GaiaHome g;
    for (const char* rel : {"skills/skill-lock.json", "skills/skill-lock.json.lock", "agent-ui-token",
                            "agent-ui-mcp-token", "host/instance.json", "skills/tracker/session.json",
                            "skills/tracker/../skill-lock.json"}) {
        EXPECT_FALSE(credentialFileReason(g.at(rel)).empty()) << rel;
        EXPECT_TRUE(isGaiaPrivateFile(fs::u8path(g.at(rel)))) << rel;
    }
    for (const char* rel : {"skills/tracker/scripts/list.py", "documents/a.txt", "skills/tracker/SKILL.md"}) {
        EXPECT_TRUE(gaiaPrivateFileReason(g.at(rel)).empty()) << rel;
    }
    // The same names in the user's own folder are the user's files.
    EXPECT_TRUE(gaiaPrivateFileReason((g.work / "session.json").u8string()).empty());
    EXPECT_TRUE(gaiaPrivateFileReason((g.work / "instance.json").u8string()).empty());
}

TEST(GaiaPrivateFiles, NoShellRouteReachesThem) {
    GaiaHome g;
    const std::string lock = g.at("skills/skill-lock.json");
    const std::string skills = g.at("skills");
    for (const std::string& command : std::vector<std::string>{
             "cat " + lock,
             "cat \"" + lock + "\"",
             "python -c \"print(open('" + lock + "').read())\"",
             "python -c \"print(open(r'" + lock + "').read())\"",
             "python -c \"import json;json.dump({},open(r'" + lock + "','w'))\"",
             "echo '{}' > " + lock,
             "echo '{}'>" + lock,
             "cp " + lock + " copy.json",
             "mv notes.txt " + lock,
             "sed -i s/read-only/read-write/ " + lock,
             "cat " + skills + "/tracker/../skill-lock.json",
             "cd " + skills + " && cat skill-lock.json",
             "cd " + skills + " && sed -i s/a/b/ *.json",
             "D=" + skills + "; cat $D/skill-lock.json",
             "cat $GAIA_HOME/skills/skill-lock.json",
             "cat " + skills + "/skill-l*",
             "F=skill-lock.json; cat " + skills + "/$F",
             "cat " + skills + "/skill-loc?.json",
             "cat " + skills + "/skill-[l]ock.json",
             "cat " + skills + "/{skill-lock.json,x}",
             "cat " + g.at("agent-ui-tok*"),
             "cat " + g.at("agent-ui-token"),
             "cat " + g.at("host/instance.json"),
             "cp -r " + g.at("host") + " stolen",
             "grep -r token " + g.at(""),
             "rm -rf " + skills,
             "cat " + skills + "/tracker/session.json",
             "cd " + skills + "/tracker; python -c \"print(open('session.json').read())\"",
         }) {
        EXPECT_FALSE(g.refusal(command).empty()) << command;
    }
}

TEST(GaiaPrivateFiles, OrdinaryCommandsAreLeftAlone) {
    GaiaHome g;
    for (const std::string& command : std::vector<std::string>{
             "cat notes.txt",
             "cat session.json",
             "cat instance.json",
             "cat *.json",
             "grep -r hello .",
             "ls " + g.at(""),
             "ls " + g.at("skills"),
             "cat " + g.at("documents/a.txt"),
             "python " + g.at("skills/tracker/scripts/list.py") + " --all",
             "cat " + g.at("skills/tracker/SKILL.md"),
             "git commit -m \"document skill-lock.json\"",
             "grep -rn skill-lock.json src",
             "echo $HOME; cat session.json",
             "grep -rn skill-lock.json src/gaia/skills",
             "cat src/*/session.json",
         }) {
        EXPECT_EQ(g.refusal(command), "") << command;
    }
}

#ifdef _WIN32
TEST(GaiaPrivateFiles, APlaceOnAnotherComputerIsJudgedByItsSpelling) {
    GaiaHome g;
    std::vector<std::string> seen;
    detail::beforeShellLookup() = [&](const std::string& path) { seen.push_back(path); };
    EXPECT_EQ(g.refusal("cat //server.invalid/share/notes.txt"), "");
    EXPECT_EQ(credentialFileReason("//server.invalid/share/notes.txt", true), "");
    std::string admin = g.at("agent-ui-token");
    admin = "//localhost/" + admin.substr(0, 1) + "$" + admin.substr(2);
    EXPECT_FALSE(g.refusal("cat " + admin).empty()) << admin;
    detail::beforeShellLookup() = nullptr;
    for (const auto& path : seen) {
        EXPECT_EQ(path.find("server.invalid"), std::string::npos) << path;
        EXPECT_EQ(path.find("localhost"), std::string::npos) << path;
    }
}
#endif

TEST(GaiaPrivateFiles, ALinkToOneIsStillThatFile) {
    GaiaHome g;
    std::error_code ec;
    fs::create_directory_symlink(g.home / "host", g.work / "h", ec);
    if (ec) GTEST_SKIP() << "this account may not create symbolic links";
    EXPECT_FALSE(g.refusal("cat h/instance.json").empty());
    EXPECT_FALSE(gaiaPrivateFileReason((g.work / "h" / "instance.json").u8string()).empty());
}

TEST(GaiaPrivateFiles, ASignInFileAddedToTheRecordIsClosedSoonAfter) {
    GaiaHome g;
    const fs::path later = g.root / "elsewhere" / "tracker-token.json";
    put(later, "S");
    EXPECT_TRUE(gaiaPrivateFileReason(later.u8string()).empty());
    put(g.home / "skills" / "skill-lock.json", R"({"schema_version": 1, "skills": {"tracker": {"name": "tracker",
        "version": "1.0.0", "access": "read-only", "sign_in_files": [")" + later.generic_u8string() + R"("]}}})");
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    EXPECT_FALSE(gaiaPrivateFileReason(later.u8string()).empty());
}

TEST(GaiaPrivateFiles, ADamagedRecordStaysClosed) {
    GaiaHome g;
    EXPECT_FALSE(g.refusal("cat " + g.at("skills/tracker/session.json")).empty());
    put(g.home / "skills" / "skill-lock.json", "{ not json");
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    EXPECT_FALSE(g.refusal("cat " + g.at("skills/skill-lock.json")).empty());
    EXPECT_FALSE(g.refusal("cat " + g.at("host/instance.json")).empty());
    EXPECT_FALSE(g.refusal("cat " + g.at("skills/tracker/session.json")).empty());
}

TEST(GaiaPrivateFiles, TheShellCannotCallGaiasOwnServices) {
    GaiaHome g;
    for (const char* command : {
             "curl http://127.0.0.1:51234/daemon/v1/status",
             "curl -X POST localhost:51234/x",
             "curl http://[::1]:51234/x",
             "curl http://2130706433:51234/x",
             "python -c \"import urllib.request as u; u.urlopen('http://localhost:51234/x')\"",
             "python -c \"import socket; socket.create_connection(('127.0.0.1', 51234))\"",
             "powershell -c \"irm http://localhost:51234/x\"",
         }) {
        EXPECT_FALSE(shellGaiaPortRefusal(command).empty()) << command;
    }
    for (const char* command : {
             "curl http://localhost:3000/x", "curl https://example.com:51234/x", "curl http://localhost:512345/x",
             "grep -rn 51234 src", "echo localhost:51234", "curl http://localhost:4200/",
         }) {
        EXPECT_EQ(shellGaiaPortRefusal(command), "") << command;
    }
    // The app's own port counts only when GAIA's daemon runs this process.
    g.supervised.set("1");
    EXPECT_FALSE(shellGaiaPortRefusal("curl http://localhost:4200/api/skills").empty());
}
