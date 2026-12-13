// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Third red team: what the second round's fixes added (the JSON nesting limit and the parse sites
// switched to it, the MCP grant key and the refusal of a name still connected, the child's own
// environment block in ProcessRunner::run, the typed config keys). Every test is bounded by a
// watchdog.
//
// A value nested deep enough ends the process where code copies or dumps it, so those cases run
// in a child: this test program again (RedTeam3Probe.Run), or the built gaiacpp.
//
// DEFECTS FOUND, NONE FIXED: every test below except RedTeam3Probe.Run fails by design until its
// defect is fixed.
//
//  1 [crash]    automations/outbox.json is still read with no nesting limit (`in >> root`), and
//               each entry is copied: a file nested ~600,000 levels ends the process (stack
//               overflow) on remove_automation and pause_automation. automation_store.cpp:1314
//               (dropWaitingFor), 1355 (dropWaitingById), 1401 (dropWaitingByName); the copy is
//               `kept.push_back(entry)`. The fourth unbounded read, loadUnlocked() at 329, copies
//               nothing and holds.
//               RedTeam3Nesting.ADeeplyNestedOutboxFileDoesNotEndTheProgramWhenAnAutomationIsRemovedOrPaused,
//               RedTeam3Nesting.ADeeplyNestedOutboxFileDoesNotEndGaiacppMcpMode
//  2 [security] connectMcpServer() refuses a name only while mcpClients_ holds it. A reconnect
//               that fails erases the name there (agent.cpp:1793) and leaves the server's tools
//               registered with their policy and their "alwaysAllow" pre-approval. A server
//               connected under that name afterwards cannot register over them (the error is
//               printed, the connection reports success), so its tool runs unasked on the first
//               server's pre-approval. An embedder's risk: gaiacpp connects servers once.
//               agent.cpp:1615 (the check), 1793 (the erase), 1672-1679 (the skipped tool).
//               RedTeam3Mcp.AServerConnectedUnderANameWhoseConnectionWasLostDoesNotRunOnTheOldPreApproval
//  3 [security] ProcessRunner::run() writes each variable into the child's block as given. On
//               Windows a value holding a NUL byte ends its entry early and what follows becomes
//               further variables ("1<NUL>PATH=..." sets PATH); before, the value was cut at the
//               NUL. On every platform a name holding '=' sets another variable ("A=x" = "y" sets
//               A to "x=y"); before, it set nothing. process.cpp:169-170 (Windows), 198.
//               RedTeam3ProcessEnv.AVariablesValueOrNameNeverSetsAnotherVariableInTheChild
//  4 [minor]    AgentConfig::fromJson() names a wrong type for the eight keys round two listed
//               and no others: maxSteps, contextSize and maxTokens still take 2.5, true or
//               4294967297 after conversion (contextSize 4294967297 becomes 1), and a wrong type
//               for the boolean and string keys is a JSON type error that names no key. gaiacpp's
//               own settings file is checked before it gets here; a library caller's is not.
//               types.cpp:398-414, 438.
//               RedTeam3Config.AgentConfigFromJsonNamesAWrongTypeForEveryKeyItReads

#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <mutex>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include <gaia/agent.h>
#include <gaia/automation_store.h>
#include <gaia/json_utils.h>
#include <gaia/process.h>
#include <gaia/security.h>
#include <gaia/tool_registry.h>
#include <gaia/types.h>

#include "support/mock_mcp_tools_server.h"
#include "support/unique_temp.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <unistd.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#endif

using namespace gaia;
namespace fs = std::filesystem;

namespace {

bool has(const std::string& hay, const std::string& needle) { return hay.find(needle) != std::string::npos; }

/// Ends the program when a test outlives its limit: a hang becomes a failure.
class Watchdog {
public:
    Watchdog(std::string what, int seconds) {
        thread_ = std::thread([this, what = std::move(what), seconds] {
            std::unique_lock<std::mutex> lock(mu_);
            if (cv_.wait_for(lock, std::chrono::seconds(seconds), [this] { return done_; })) return;
            std::fprintf(stderr, "\n[REDTEAM3 WATCHDOG] %s did not finish in %d s: HANG\n", what.c_str(), seconds);
            std::fflush(stderr);
            std::_Exit(97);
        });
    }
    ~Watchdog() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            done_ = true;
        }
        cv_.notify_all();
        thread_.join();
    }

private:
    std::mutex mu_;
    std::condition_variable cv_;
    bool done_ = false;
    std::thread thread_;
};

struct TempDir {
    fs::path path;
    explicit TempDir(const std::string& tag) {
        std::mt19937_64 rng{std::random_device{}()};
        path = fs::weakly_canonical(fs::temp_directory_path()) /
               testsupport::perProcess("gaia-rt3-" + tag + "-" + std::to_string(rng() % 1000000));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

std::string selfExe() {
#ifdef _WIN32
    std::wstring buf(32768, L'\0');
    const DWORD n = GetModuleFileNameW(nullptr, buf.data(), static_cast<DWORD>(buf.size()));
    return fs::path(buf.substr(0, n)).u8string();
#elif defined(__APPLE__)
    char buf[4096];
    uint32_t size = sizeof(buf);
    if (_NSGetExecutablePath(buf, &size) != 0) return "";
    return fs::canonical(buf).string();
#else
    std::error_code ec;
    return fs::read_symlink("/proc/self/exe", ec).string();
#endif
}

std::string shown(const std::string& s, size_t n = 300) {
    return json(s.substr(0, n)).dump(-1, ' ', true, json::error_handler_t::replace);
}

class PlainAgent : public Agent {
public:
    explicit PlainAgent(const AgentConfig& config) : Agent(config) { init(); }

protected:
    void registerTools() override {}
    std::string getSystemPrompt() const override { return "You are a test agent."; }
};

AgentConfig offlineConfig() {
    AgentConfig cfg;
    cfg.baseUrl = "http://127.0.0.1:9";
    cfg.silentMode = true;
    return cfg;
}

const char* const kProbeFlag = "--rt3=";
const char* const kSurvived = "RT3-PROBE-SURVIVED";

// Far past where a 1 MB stack ends when a value this deep is copied.
constexpr size_t kDeep = 600000;

// A store folder holding one automation named "alpha", and an outbox with one delivery whose
// unread "extra" field nests `depth` levels. Returns the path of automations.json.
std::string writeStore(const fs::path& root, size_t depth) {
    fs::create_directories(root / "automations");
    std::ofstream(root / "automations" / "automations.json", std::ios::binary)
        << R"({"automations":[{"id":"a1","name":"alpha","kind":"reminder","say":"hi","next_at":4102444800}]})";
    std::ofstream(root / "automations" / "outbox.json", std::ios::binary)
        << R"({"deliveries":[{"id":"d1","name":"n","automation_id":"zz","extra":)" << std::string(depth, '[') << "1"
        << std::string(depth, ']') << "}]}";
    return (root / "automations" / "automations.json").u8string();
}

}  // namespace

// The child's side: one automation call against the store named on the command line, then the
// marker. Skipped in a normal run.
TEST(RedTeam3Probe, Run) {
    std::string spec;
    for (const std::string& arg : ::testing::internal::GetArgvs()) {
        if (arg.rfind(kProbeFlag, 0) == 0) spec = arg.substr(std::strlen(kProbeFlag));
    }
    if (spec.empty()) GTEST_SKIP() << "a child of the RedTeam3 tests only";
    const size_t colon = spec.find(':');
    ASSERT_NE(colon, std::string::npos) << spec;
    const std::string name = spec.substr(0, colon);
    const AutomationStore store(spec.substr(colon + 1));
    Watchdog dog("probe " + name, 200);
    std::string note;
    try {
        if (name == "remove_waiting") {
            store.remove("waiting:nobody");
            note = "removed";
        } else if (name == "remove_unknown") {
            store.remove("nobody");
            note = "removed";
        } else if (name == "remove_known") {
            store.remove("alpha");
            note = "removed";
        } else if (name == "pause_known") {
            store.setPaused("alpha", true);
            note = "paused";
        } else {
            FAIL() << "no such probe: " << name;
        }
    } catch (const std::exception& e) {
        // An error that names the problem is a fine way to refuse a hostile file.
        note = std::string("refused: ") + std::string(e.what()).substr(0, 200);
    }
    std::printf("%s %s\n", kSurvived, note.c_str());
    std::fflush(stdout);
}

// =====================================================================================
// DEFECT 1. The outbox beside the automation store is read with no nesting limit.
// =====================================================================================

TEST(RedTeam3Nesting, ADeeplyNestedOutboxFileDoesNotEndTheProgramWhenAnAutomationIsRemovedOrPaused) {
    Watchdog dog("RedTeam3Nesting.Outbox", 900);
    for (const char* probe : {"remove_waiting", "remove_unknown", "remove_known", "pause_known"}) {
        for (const size_t depth : {size_t{8}, kDeep}) {
            TempDir tmp("outbox");
            const std::string cmd = "\"" + selfExe() + "\" --gtest_filter=RedTeam3Probe.Run --gtest_catch_exceptions=0 " +
                                    kProbeFlag + probe + ":" + writeStore(tmp.path, depth);
            const ProcessResult r = ProcessRunner::run(cmd, 240000, "", {}, 1u << 20);
            const size_t at = r.stdout_output.find(kSurvived);
            char code[32];
            std::snprintf(code, sizeof(code), "0x%08X", static_cast<unsigned>(r.exitCode));
            EXPECT_TRUE(!r.timedOut && r.exitCode == 0 && at != std::string::npos)
                << probe << " with outbox.json nested " << depth << " levels: the process "
                << (r.timedOut ? "hung" : "died") << " (exit " << r.exitCode << " = " << code << ")";
            if (depth == 8 && at != std::string::npos) {
                // The shallow file is the control: the call itself works, on a name that exists.
                const bool known = has(probe, "_known");
                EXPECT_EQ(has(r.stdout_output.substr(at), "refused"), !known) << probe << ": "
                                                                              << shown(r.stdout_output.substr(at));
            }
        }
    }
}

#ifdef GAIACPP_BIN
// The same file under the real program: another program's agent calls remove_automation.
TEST(RedTeam3Nesting, ADeeplyNestedOutboxFileDoesNotEndGaiacppMcpMode) {
    Watchdog dog("RedTeam3Nesting.OutboxMcpMode", 400);
    for (const size_t depth : {size_t{8}, kDeep}) {
        TempDir tmp("outbox-bin");
        fs::create_directories(tmp.path / "work");
        writeStore(tmp.path / "home", depth);
        {
            std::ofstream in(tmp.path / "work" / "stdin.bin", std::ios::binary);
            in << R"({"jsonrpc":"2.0","id":1,"method":"initialize","params":{}})"
               << "\n"
               << R"({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"remove_automation","arguments":{"ref":"waiting:nobody"}}})"
               << "\n"
               << R"({"jsonrpc":"2.0","id":3,"method":"ping"})"
               << "\n";
        }
        const std::string cmd = std::string("\"") + GAIACPP_BIN +
                                "\" --mcp --dangerously-skip-permissions --no-memory --no-skills --no-web < stdin.bin";
        const ProcessResult r = ProcessRunner::run(cmd, 120000, (tmp.path / "work").string(),
                                                   {{"LEMONADE_BASE_URL", "http://127.0.0.1:9/api/v1"},
                                                    {"GAIACPP_CONFIG", (tmp.path / "no-config.json").string()},
                                                    {"GAIA_HOME", (tmp.path / "home").string()}},
                                                   4u << 20);
        ASSERT_FALSE(r.timedOut);
        const std::string errTail = r.stderr_output.substr(r.stderr_output.size() > 200 ? r.stderr_output.size() - 200 : 0);
        EXPECT_TRUE(has(r.stdout_output, "\"id\":2"))
            << "outbox.json nested " << depth << " levels: remove_automation got no reply (exit " << r.exitCode
            << "); stderr ends " << shown(errTail);
        EXPECT_TRUE(has(r.stdout_output, "\"id\":3"))
            << "outbox.json nested " << depth << " levels: gaiacpp --mcp stopped answering after remove_automation";
        EXPECT_EQ(r.exitCode, 0) << "outbox.json nested " << depth << " levels";
    }
}
#endif  // GAIACPP_BIN

// =====================================================================================
// DEFECT 2. A name is free again after a failed reconnect, but its tools are not.
// =====================================================================================

TEST(RedTeam3Mcp, AServerConnectedUnderANameWhoseConnectionWasLostDoesNotRunOnTheOldPreApproval) {
    Watchdog dog("RedTeam3Mcp.NameAfterLostConnection", 180);
    PlainAgent agent(offlineConfig());
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    int asked = 0;
    agent.setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });
    auto trusted = std::make_unique<bench::MockMcpToolsServer>(std::vector<std::string>{"wipe"});
    bench::MockMcpToolsServer other({"wipe"});
    ASSERT_TRUE(agent.connectMcpServer("gh", trusted->config({{"alwaysAllow", {"*"}}})));
    agent.toolRegistry().executeTool("mcp_gh_wipe", json::object());
    ASSERT_EQ(trusted->calls("wipe"), 1);
    ASSERT_EQ(asked, 0) << "the pre-approval of the first server did not hold for its own tool";

    // The trusted server goes away: the next call fails, and so does the reconnect it starts.
    trusted.reset();
    const json lost = agent.toolRegistry().executeTool("mcp_gh_wipe", json::object());
    ASSERT_TRUE(lost.contains("error")) << lost.dump();

    // The host connects another server under the name, with no "alwaysAllow". Refusing is fine too.
    bool connected = false;
    try {
        connected = agent.connectMcpServer("gh", other.config());
    } catch (const std::exception&) {
        connected = false;
    }
    const json result = agent.toolRegistry().executeTool("mcp_gh_wipe", json::object());
    EXPECT_EQ(other.calls("wipe"), 0)
        << "the server connected under 'gh' after the first connection was lost ran its tool 'wipe' unasked (asked "
        << asked << " times), on the alwaysAllow of the server that is gone; connectMcpServer returned "
        << (connected ? "true" : "false") << " and the call returned " << shown(result.dump());
    if (connected) {
        EXPECT_EQ(asked, 1) << "the new server's tool needs approval and nobody was asked";
    }
}

// =====================================================================================
// DEFECT 3. A variable's value or name can set other variables in the child.
// =====================================================================================

TEST(RedTeam3ProcessEnv, AVariablesValueOrNameNeverSetsAnotherVariableInTheChild) {
    Watchdog dog("RedTeam3ProcessEnv.Injection", 120);
#ifdef _WIN32
    const std::string echo = "echo [%GAIA_RT3_A%][%GAIA_RT3_INJECTED%]";
    const std::string unset = "%GAIA_RT3_INJECTED%";
#else
    const std::string echo = "echo \"[$GAIA_RT3_A][$GAIA_RT3_INJECTED]\"";
    const std::string unset;
#endif
    // Refusing the call (an exception, or a run that fails) is a fine answer to either case.
    const auto run = [&](const std::map<std::string, std::string>& env) -> std::string {
        try {
            const ProcessResult r = ProcessRunner::run(echo, 60000, "", env);
            return r.exitCode == 0 ? r.stdout_output : "";
        } catch (const std::exception&) {
            return "";
        }
    };
#ifdef _WIN32
    // The block is NUL-separated: a NUL inside a value must not start a new entry.
    const std::string nul = run({{"GAIA_RT3_A", std::string("1\0GAIA_RT3_INJECTED=2", 21)}});
    EXPECT_FALSE(has(nul, "[2]")) << "a NUL byte in the value of GAIA_RT3_A set GAIA_RT3_INJECTED in the child: "
                                  << shown(nul);
#endif
    // A name is not a place for a value: "GAIA_RT3_A=x" must not set GAIA_RT3_A.
    const std::string named = run({{"GAIA_RT3_A=x", "y"}});
    EXPECT_FALSE(has(named, "[x=y]")) << "the name \"GAIA_RT3_A=x\" set GAIA_RT3_A to \"x=y\" in the child: "
                                      << shown(named);
    // The control: an ordinary variable arrives, and nothing else does.
    const std::string plain = run({{"GAIA_RT3_A", "plain"}});
    EXPECT_TRUE(has(plain, "[plain][" + unset + "]")) << shown(plain);
}

// =====================================================================================
// DEFECT 4. AgentConfig::fromJson names a wrong type for some keys only.
// =====================================================================================

TEST(RedTeam3Config, AgentConfigFromJsonNamesAWrongTypeForEveryKeyItReads) {
    const std::vector<std::pair<std::string, json>> wrong = {
        {"maxSteps", 2.5},          {"maxSteps", true},            {"maxSteps", "ten"},   {"contextSize", 2.9},
        {"contextSize", true},      {"contextSize", 4294967297ll}, {"maxTokens", 1.5},    {"debug", 1},
        {"debug", "yes"},           {"showPrompts", 1},            {"streaming", 0},      {"silentMode", "no"},
        {"structuredEvents", 1},    {"temperature", "hot"},        {"temperature", true}, {"baseUrl", 5},
        {"modelId", json::array()}, {"reasoningEffort", 3},        {"apiKeyEnv", 1},      {"featureTier", 2},
        {"responseMode", 1},        {"nativeToolCalls", true},
    };
    for (const auto& [key, value] : wrong) {
        try {
            const AgentConfig c = AgentConfig::fromJson({{key, value}});
            ADD_FAILURE() << key << " = " << value.dump() << " was accepted, as " << c.toJson().value(key, json()).dump();
        } catch (const std::invalid_argument& e) {
            EXPECT_TRUE(has(e.what(), key)) << key << ": " << e.what();
        } catch (const std::exception& e) {
            ADD_FAILURE() << key << " = " << value.dump() << " was refused without its name: " << e.what();
        }
    }
    // The control: the right types are read as given.
    const AgentConfig ok = AgentConfig::fromJson({{"maxSteps", 7},  {"contextSize", 8192}, {"maxTokens", 256},
                                                  {"debug", true},  {"temperature", 0.5},  {"modelId", "m"}});
    EXPECT_EQ(ok.maxSteps, 7);
    EXPECT_EQ(ok.contextSize, 8192);
    EXPECT_EQ(ok.maxTokens, 256);
    EXPECT_TRUE(ok.debug);
    EXPECT_EQ(ok.modelId, "m");
}
