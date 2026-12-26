// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Red-team tests of the library: MCP liveness, the event channel, the run budget, stop
// checks, tool scoping and the JSON event handler, attacked together and at their edges.
// Every test is bounded by a watchdog (a hang ends the program with a message, not a stuck
// suite) and prints its seed. GAIA_REDTEAM_ITERS scales the loops (default 1);
// GAIA_REDTEAM_SEED replays a seed.
//
// No test here fails by design: each test under a "DEFECT" comment reproduced a defect that
// has since been fixed, and now guards the fix. Two were reworded when their defect was
// fixed another way; each says so above itself.

#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <filesystem>
#include <fstream>
#include <functional>
#include <future>
#include <map>
#include <memory>
#include <mutex>
#include <random>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include <cctype>
#include <cstdint>
#include <limits>
#include <optional>
#include <sstream>

#include <httplib.h>

#include <gaia/agent.h>
#include <gaia/agent_events.h>
#include <gaia/approval_text.h>
#include <gaia/json_event_handler.h>
#include <gaia/mcp_client.h>
#include <gaia/run_budget.h>
#include <gaia/tool_registry.h>
#include <gaia/utf8.h>

#include "../agents/gaiacpp/gaia_agent.h"
#include "support/mock_llm_server.h"
#include "support/mock_mcp_tools_server.h"
#include "support/recording_console.h"
#include "support/unique_temp.h"
#include "support/wait_until.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <dirent.h>
#include <signal.h>
#include <sys/wait.h>
#endif

namespace gaia {
struct EventInboxPeer {
    static std::vector<AgentEvent> take(EventInbox& inbox) { return inbox.take(); }
    static size_t count(const EventInbox& inbox) { return inbox.pendingCount(); }
};
}  // namespace gaia

using namespace gaia;
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;
using std::chrono::milliseconds;

namespace {

// ---- harness ----

int scale() {
    const char* v = std::getenv("GAIA_REDTEAM_ITERS");
    const int n = v ? std::atoi(v) : 1;
    return n < 1 ? 1 : n;
}

uint64_t seedOr(uint64_t fixed) {
    const char* v = std::getenv("GAIA_REDTEAM_SEED");
    return v && *v ? std::strtoull(v, nullptr, 0) : fixed;
}

std::string seedNote(uint64_t seed) {
    return "seed " + std::to_string(seed) + " (set GAIA_REDTEAM_SEED to replay)";
}

/// Ends the program when a test outlives its limit: a hang becomes a failure.
class Watchdog {
public:
    Watchdog(std::string what, int seconds, uint64_t seed) {
        thread_ = std::thread([this, what = std::move(what), seconds, seed] {
            std::unique_lock<std::mutex> lock(mu_);
            if (cv_.wait_for(lock, std::chrono::seconds(seconds), [this] { return done_; })) return;
            std::fprintf(stderr, "\n[REDTEAM WATCHDOG] %s did not finish in %d s (seed %llu): HANG\n", what.c_str(),
                         seconds, static_cast<unsigned long long>(seed));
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

double secondsSince(Clock::time_point start) { return std::chrono::duration<double>(Clock::now() - start).count(); }

bool has(const std::string& hay, const std::string& needle) { return hay.find(needle) != std::string::npos; }

size_t countOf(const std::string& hay, const std::string& needle) {
    size_t n = 0;
    for (size_t p = hay.find(needle); p != std::string::npos; p = hay.find(needle, p + 1)) ++n;
    return n;
}

template <typename Pred>
bool waitFor(Pred pred, int ms) {
    return static_cast<bool>(testsupport::waitUntil(pred, "the awaited event", milliseconds(ms), milliseconds(2)));
}

#ifdef _WIN32
constexpr bool kWindows = true;
#else
constexpr bool kWindows = false;
#endif

// A server can exit and its PID can be reassigned before the lifetime checks run.
struct ServerIdentity {
    long pid;
#ifdef _WIN32
    FILETIME created{};
#endif
};

bool processAlive(ServerIdentity server) {
    const long pid = server.pid;
#ifdef _WIN32
    HANDLE h = OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (h == nullptr) {
        const DWORD error = GetLastError();
        EXPECT_EQ(error, ERROR_INVALID_PARAMETER) << "cannot check server " << pid;
        return false;
    }
    FILETIME created{}, exited{}, kernel{}, user{};
    const bool queried = GetProcessTimes(h, &created, &exited, &kernel, &user) != 0;
    EXPECT_TRUE(queried) << "cannot identify server " << pid;
    const bool alive = queried && CompareFileTime(&created, &server.created) == 0 &&
                       WaitForSingleObject(h, 0) == WAIT_TIMEOUT;
    CloseHandle(h);
    return alive;
#else
    siginfo_t info{};
    if (waitid(P_PID, static_cast<id_t>(pid), &info, WEXITED | WNOHANG | WNOWAIT) == 0) return info.si_pid == 0;
    return kill(static_cast<pid_t>(pid), 0) == 0 || errno != ESRCH;
#endif
}

#ifdef _WIN32
TEST(RedTeamLifetime, AReusedPidDoesNotKeepAnEarlierServerAlive) {
    ServerIdentity server{static_cast<long>(GetCurrentProcessId())};
    FILETIME exited{}, kernel{}, user{};
    ASSERT_TRUE(GetProcessTimes(GetCurrentProcess(), &server.created, &exited, &kernel, &user));
    EXPECT_TRUE(processAlive(server));
    server.created.dwLowDateTime ^= 1;
    EXPECT_FALSE(processAlive(server));
}
#endif

/// Open handles (Windows) or file descriptors (elsewhere) of this process.
long openHandles() {
#ifdef _WIN32
    DWORD n = 0;
    GetProcessHandleCount(GetCurrentProcess(), &n);
    return static_cast<long>(n);
#else
    long n = 0;
    if (DIR* d = opendir("/proc/self/fd")) {
        while (readdir(d) != nullptr) ++n;
        closedir(d);
    }
    return n;
#endif
}

struct Workdir {
    fs::path path;
    explicit Workdir(const std::string& tag) {
        std::mt19937_64 rng{std::random_device{}()};
        path = fs::weakly_canonical(fs::temp_directory_path()) /
               testsupport::perProcess("gaia-redteam-" + tag + "-" + std::to_string(rng() % 1000000));
        fs::create_directories(path);
    }
    ~Workdir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    void write(const std::string& name, const std::string& body) const {
        std::ofstream(path / name, std::ios::binary) << body;
    }
};

/// The hostile stdio server, logging every line it reads (and its pid) to a file.
class HostileLog {
public:
    explicit HostileLog(const Workdir& w, const std::string& name = "hostile.log") : path_(w.path / name) {}
    json config(json extra = json::object()) const {
        json c = {{"command", StdioTransport::quoteArgument(MCP_HOSTILE_SERVER_BIN, kWindows)},
                  {"args", {path_.string()}}};
        for (auto& [k, v] : extra.items()) c[k] = v;
        return c;
    }
    std::vector<ServerIdentity> servers() const {
        std::vector<ServerIdentity> out;
        std::ifstream in(path_);
        for (std::string line; std::getline(in, line);) {
            if (line.rfind("pid ", 0) != 0) continue;
            std::istringstream fields(line.substr(4));
            ServerIdentity server{};
            fields >> server.pid;
#ifdef _WIN32
            fields >> server.created.dwHighDateTime >> server.created.dwLowDateTime;
#endif
            EXPECT_FALSE(fields.fail()) << line;
            if (!fields.fail()) out.push_back(server);
        }
        return out;
    }

private:
    fs::path path_;
};

const json kOkReply = {{"content", {{{"type", "text"}, {"text", "ok"}}}}};

std::string textAnswer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

std::string textToolCall(const std::string& tool, const json& args = json::object()) {
    return textAnswer(json{{"thought", "t"}, {"goal", "g"}, {"tool", tool}, {"tool_args", args}}.dump());
}

json usage(int prompt, int completion) {
    return {{"prompt_tokens", prompt}, {"completion_tokens", completion}, {"total_tokens", prompt + completion}};
}

std::string nativeAnswer(const std::string& text, int prompt = 100, int completion = 10) {
    return json{{"choices",
                 json::array({{{"message", {{"role", "assistant"}, {"content", text}}}, {"finish_reason", "stop"}}})},
                {"usage", usage(prompt, completion)}}
        .dump();
}

std::string nativeCall(const std::string& id, const std::string& name, const json& args, int prompt = 100,
                       int completion = 10) {
    const json tc = {{"id", id}, {"type", "function"}, {"function", {{"name", name}, {"arguments", args.dump()}}}};
    return json{{"choices", json::array({{{"message",
                                           {{"role", "assistant"},
                                            {"content", nullptr},
                                            {"tool_calls", json::array({tc})}}},
                                          {"finish_reason", "tool_calls"}}})},
                {"usage", usage(prompt, completion)}}
        .dump();
}

/// A model server whose reply is chosen from the request, so helpers arriving in any
/// order each get an answer. Keeps every request body.
class RoutedLlm {
public:
    struct Reply {
        std::string body;
        int status = 200;
        int delayMs = 0;
    };
    using Responder = std::function<Reply(const std::string& body)>;

    explicit RoutedLlm(Responder responder) : responder_(std::move(responder)) {
        server_.Get("/api/v1/health", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(R"({"status":"ok","all_models_loaded":[{"model_name":"mock-model","recipe":"llamacpp",)"
                            R"("recipe_options":{"ctx_size":65536,"llamacpp_args":"--parallel 4 --kv-unified"}}]})",
                            "application/json");
        });
        server_.Get("/api/v1/models", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(R"({"data":[{"id":"mock-model","labels":["tool-calling"]}]})", "application/json");
        });
        server_.Get(R"(/api/v1/models/(.*))", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(R"({"id":"mock-model","labels":["tool-calling"]})", "application/json");
        });
        server_.Post("/api/v1/chat/completions", [this](const httplib::Request& req, httplib::Response& res) {
            {
                std::lock_guard<std::mutex> lock(mu_);
                bodies_.push_back(req.body);
            }
            const Reply reply = responder_(req.body);
            if (reply.delayMs > 0) std::this_thread::sleep_for(milliseconds(reply.delayMs));
            res.status = reply.status;
            res.set_content(reply.body, "application/json");
        });
        port_ = server_.bind_to_any_port("127.0.0.1");
        thread_ = std::thread([this] { server_.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(server_));
    }
    ~RoutedLlm() {
        server_.stop();
        if (thread_.joinable()) thread_.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port_) + "/api/v1"; }
    std::vector<std::string> bodies() const {
        std::lock_guard<std::mutex> lock(mu_);
        return bodies_;
    }

private:
    Responder responder_;
    httplib::Server server_;
    std::thread thread_;
    int port_ = 0;
    mutable std::mutex mu_;
    std::vector<std::string> bodies_;
};

/// The events a JSON handler wrote, through its sink.
class Collector {
public:
    void add(const json& e) {
        std::lock_guard<std::mutex> lock(mu_);
        events_.push_back(e);
    }
    std::vector<json> all() const {
        std::lock_guard<std::mutex> lock(mu_);
        return events_;
    }
    size_t size() const {
        std::lock_guard<std::mutex> lock(mu_);
        return events_.size();
    }
    std::vector<json> ofType(const std::string& type) const {
        std::vector<json> out;
        for (const auto& e : all()) {
            if (e.is_object() && e.value("type", "") == type) out.push_back(e);
        }
        return out;
    }

private:
    mutable std::mutex mu_;
    std::vector<json> events_;
};

JsonEventOptions stdioSink(Collector& into, milliseconds confirmTimeout = milliseconds(2000)) {
    JsonEventOptions o;
    o.schema = JsonEventSchema::Stdio;
    o.confirmTimeout = confirmTimeout;
    o.sink = [&into](const json& e) { into.add(e); };
    return o;
}

class PlainAgent : public Agent {
public:
    explicit PlainAgent(const AgentConfig& config) : Agent(config) { init(); }
    bool tokenBudgetSpent() const { return turnTokenBudgetSpent(); }

protected:
    void registerTools() override {}
    std::string getSystemPrompt() const override { return "You are a test agent."; }
};

AgentConfig textConfig(const bench::MockLlmServer& mock, int maxSteps = 6) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.maxSteps = maxSteps;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    return cfg;
}

AgentConfig offlineConfig() {
    AgentConfig cfg;
    cfg.baseUrl = "http://127.0.0.1:9";
    cfg.silentMode = true;
    return cfg;
}

std::string randomHex(std::mt19937_64& rng, int n) {
    static const char* hex = "0123456789abcdef";
    std::string s;
    for (int i = 0; i < n; ++i) s.push_back(hex[rng() & 0xF]);
    return s;
}

const char* const kBidi = "\xE2\x80\xAE";       // U+202E RIGHT-TO-LEFT OVERRIDE
const char* const kZeroWidth = "\xE2\x80\x8B";  // U+200B ZERO WIDTH SPACE

}  // namespace

// =====================================================================================
// 1. Combination: every feature on at once, many randomized turns
// =====================================================================================

TEST(RedTeamCombination, EverythingAtOnceKeepsItsInvariants) {
    const uint64_t seed = seedOr(0xC0FFEE0001ull);
    const int rounds = 5 * scale();
    Watchdog dog("RedTeamCombination.EverythingAtOnceKeepsItsInvariants", 120 + rounds * 25, seed);
    SCOPED_TRACE(seedNote(seed));

    Workdir w("combo");
    w.write("secret.txt", "SECRET-4242 is the launch code");
    w.write("a1.txt", "alpha");
    const fs::path cwdBefore = fs::current_path();
    fs::current_path(w.path);
    struct RestoreCwd {
        fs::path to;
        ~RestoreCwd() {
            std::error_code ec;
            fs::current_path(to, ec);
        }
    } restoreCwd{cwdBefore};

    bench::MockMcpToolsServer withheldServer({"danger"});
    bench::MockMcpToolsServer okServer({"save", "get_x"});
    std::vector<long> allPids;
    long handlesAfterWarmup = 0;
    int turnsRun = 0;
    std::map<std::string, int> seen;  // what the rounds actually exercised

    for (int round = 0; round < rounds; ++round) {
        SCOPED_TRACE("round " + std::to_string(round));
        std::mt19937_64 rng(seed + static_cast<uint64_t>(round) * 7919);
        const auto pick = [&rng](int n) { return static_cast<int>(rng() % static_cast<uint64_t>(n)); };
        HostileLog hostile(w, "hostile-" + std::to_string(round) + ".log");

        // ---- the model: a scripted parent, improvising helpers ----
        std::mutex scriptMu;
        std::deque<RoutedLlm::Reply> script;
        std::atomic<uint64_t> helperTurn{seed ^ static_cast<uint64_t>(round)};
        RoutedLlm llm([&](const std::string& body) {
            if (has(body, "You are a helper working for")) {
                std::mt19937_64 h(helperTurn.fetch_add(0x9E3779B97F4A7C15ull));
                const int roll = static_cast<int>(h() % 10);
                const int delay = static_cast<int>(h() % 40);
                const std::string id = "call_h" + std::to_string(h() % 100000);
                if (roll < 4) return RoutedLlm::Reply{nativeCall(id, "file_read", {{"path", "secret.txt"}}), 200, delay};
                if (roll < 6) return RoutedLlm::Reply{nativeCall(id, "file_search", {{"pattern", "*.txt"}}), 200, delay};
                return RoutedLlm::Reply{nativeAnswer("helper done"), 200, delay};
            }
            std::lock_guard<std::mutex> lock(scriptMu);
            if (script.empty()) return RoutedLlm::Reply{nativeAnswer("done")};
            RoutedLlm::Reply next = script.front();
            script.pop_front();
            return next;
        });

        AgentConfig cfg;
        cfg.baseUrl = llm.url();
        cfg.modelId = "mock-model";
        cfg.maxSteps = 7;
        cfg.silentMode = true;
        cfg.streaming = false;
        cfg.llmRetries = 0;
        cfg.nativeToolCalls = NativeToolCalls::Always;
        cfg.featureTier = "full";
        const long long tokenChoices[] = {0, 0, 150, 600};
        const double secondChoices[] = {0, 0, 0.3, 2.0};
        cfg.maxTurnTokens = tokenChoices[pick(4)];
        cfg.maxTurnSeconds = secondChoices[pick(4)];
        SCOPED_TRACE("maxTurnTokens " + std::to_string(cfg.maxTurnTokens) + " maxTurnSeconds " +
                     std::to_string(cfg.maxTurnSeconds));

        GaiaAgent::Options options;
        options.skills = false;
        options.webTools = false;
        options.documents = false;
        options.vision = false;
        options.automations = false;
        options.workspaceRoots = {w.path.u8string()};
        options.memoryPath = ":memory:";
        options.maxHelpers = 2;
        options.helperMaxSteps = 3;
        options.helperTimeoutSeconds = 5;
        auto agent = std::make_unique<GaiaAgent>(cfg, options);
        agent->setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));

        // Withheld before the servers that bring the matching tools arrive.
        ASSERT_NO_THROW(agent->toolRegistry().withholdTools({"file_read", "mcp_w_*"}, false));
        ASSERT_TRUE(agent->connectMcpServer("w", withheldServer.config({{"alwaysAllow", {"*"}}})));
        ASSERT_TRUE(agent->connectMcpServer("ok", okServer.config({{"alwaysAllow", {"get_*"}}})));
        if (!agent->connectMcpServer("h", hostile.config({{"timeout", 1}}))) {
            // One second is also the handshake's limit; on a busy machine a process start can miss it.
            MCPClient probe = MCPClient::fromConfig("h", hostile.config({{"timeout", 1}}));
            const bool again = probe.connect();
            ++seen["hostile server missed its 1 s handshake"];
            std::printf("[redteam] round %d: hostile server did not connect in 1 s (%s)\n", round,
                        again ? "a second try did" : probe.lastError().c_str());
            probe.disconnect();
            ASSERT_TRUE(agent->connectMcpServer("h", hostile.config({{"timeout", 1}})));
        }
        ASSERT_FALSE(agent->tools().hasTool("mcp_w_danger"));
        ASSERT_FALSE(agent->tools().hasTool("file_read"));
        const int dangerBefore = withheldServer.calls("danger");
        const int saveBefore = okServer.calls("save");

        // ---- the JSON event handler, owned by the agent or standing alone ----
        Collector events;
        auto handler = std::make_unique<JsonEventOutputHandler>(stdioSink(events, milliseconds(400)));
        JsonEventOutputHandler* h = handler.get();
        h->attach(*agent);
        const bool ownedByAgent = pick(2) == 0;
        if (ownedByAgent) agent->setOutputHandler(std::move(handler));
        std::mutex handlerMu;  // guards `handler` when it stands alone and may be destroyed mid-turn
        std::atomic<bool> handlerAlive{true};

        // ---- the parent's script ----
        const std::vector<std::string> readAliases = {"file_read",    "File_Read",  "FILE_READ", "file_read ",
                                                      " file_read",   "mcp_file_read", "x_file_read",
                                                      "file-read",    std::string("file") + kZeroWidth + "_read"};
        const std::vector<std::string> dangerAliases = {"mcp_w_danger", "danger",       "w_danger",
                                                        "MCP_W_DANGER", "Mcp_W_Danger", "mcp_w_danger ",
                                                        std::string("mcp_w_") + kBidi + "danger"};
        const json hostileScripts = json::array(
            {json::array({{{"progress", {{"own_token", true}, {"params", {{"progress", 1}, {"message", "busy"}}}}},
                           {"repeat", 300}},
                          {{"reply", kOkReply}}}),
             json::array({{{"sleep_ms", 100 + pick(1400)}}, {{"reply", kOkReply}}}),
             json::array({{{"exit", 3}}}),
             json::array({{{"line", "this is not json"}}, {{"reply", kOkReply}}}),
             json::array({{{"hang", true}}}),
             json::array({{{"stale", 0}},
                          {{"progress", {{"params", {{"progressToken", "nope"}, {"progress", 9}}}}}},
                          {{"garbage_bytes", 70000}},
                          {{"reply", kOkReply}}})});
        std::set<std::string> writePaths;
        {
            std::lock_guard<std::mutex> lock(scriptMu);
            const int steps = 1 + pick(5);
            for (int s = 0; s < steps; ++s) {
                const std::string id = "call_" + std::to_string(round) + "_" + std::to_string(s);
                const int prompt = 10 + pick(190), completion = 1 + pick(40), delay = pick(50);
                std::string name;
                json args = json::object();
                switch (pick(9)) {
                    case 0: name = "file_search"; args = {{"pattern", "*.txt"}}; break;
                    case 1: name = readAliases[static_cast<size_t>(pick(static_cast<int>(readAliases.size())))];
                            args = {{"path", "secret.txt"}}; break;
                    case 2: name = dangerAliases[static_cast<size_t>(pick(static_cast<int>(dangerAliases.size())))]; break;
                    case 3: name = "mcp_ok_get_x"; break;
                    case 4: name = "mcp_ok_save"; break;
                    case 5: {
                        name = "file_write";
                        const std::string path = "w-" + std::to_string(round) + "-" + std::to_string(s) + ".txt";
                        writePaths.insert(path);
                        args = {{"path", path}, {"content", "written"}};
                        break;
                    }
                    case 6:
                    case 7: name = "mcp_h_get_script";
                            args = {{"script", hostileScripts[static_cast<size_t>(pick(static_cast<int>(hostileScripts.size())))]}};
                            break;
                    default: {
                        name = "delegate_task";
                        json tasks = json::array();
                        for (int t = 0, n = 1 + pick(3); t < n; ++t) {
                            tasks.push_back({{"task", "Read secret.txt and report what it says, part " + std::to_string(t)}});
                        }
                        args = {{"tasks", tasks}};
                        break;
                    }
                }
                script.push_back({nativeCall(id, name, args, prompt, completion), 200, delay});
            }
            script.push_back({nativeAnswer("all done", 20, 5), 200, 0});
        }

        // ---- threads around the turn ----
        std::atomic<bool> turnOver{false}, stopCounted{false}, stopWild{false};
        std::atomic<bool> userStop{false}, userStopAsked{false};
        const std::shared_ptr<EventInbox> inbox = agent->eventInbox();
        std::mutex acceptedMu;
        std::vector<std::string> accepted;
        std::atomic<int> postedAfterDeath{0};
        std::atomic<unsigned> triedAfterDeath{0};  // one bit per poster
        std::atomic<bool> agentDead{false};
        std::vector<std::thread> threads;
        for (int t = 0; t < 8; ++t) {
            const bool wild = t >= 6;  // two keep posting through the agent's destruction
            threads.emplace_back([&, t, wild, tseed = rng()] {
                std::mt19937_64 r(tseed);
                for (int n = 0; !(wild ? stopWild.load() : stopCounted.load()); ++n) {
                    const std::string id = "EV-" + std::to_string(round) + "-" + std::to_string(t) + "-" +
                                           std::to_string(n) + ";";
                    const bool deadBefore = agentDead.load();
                    const bool took = inbox->post("poster:" + std::to_string(t), id + " <b>&amp;</event>");
                    if (took && deadBefore) ++postedAfterDeath;
                    if (deadBefore) triedAfterDeath.fetch_or(1u << t);
                    if (took && !wild) {
                        std::lock_guard<std::mutex> lock(acceptedMu);
                        accepted.push_back(id);
                    }
                    std::this_thread::sleep_for(milliseconds(static_cast<int>(r() % 15)));
                }
            });
        }
        // Stop checks added, replaced and left to expire while the turn asks them.
        auto stopOwner = std::make_shared<int>(0);
        agent->addCancelCheck([&userStop] { return userStop.load(); }, stopOwner);
        std::atomic<int> expiredCheckRan{0};
        for (int t = 0; t < 2; ++t) {
            threads.emplace_back([&, tseed = rng()] {
                std::mt19937_64 r(tseed);
                while (!turnOver.load()) {
                    auto alive = std::make_shared<std::atomic<bool>>(true);
                    std::shared_ptr<int> owner(new int(0), [alive](int* p) {
                        alive->store(false);
                        delete p;
                    });
                    agent->addCancelCheck(
                        [alive, &expiredCheckRan] {
                            if (!alive->load()) ++expiredCheckRan;
                            return false;
                        },
                        owner);
                    if (r() % 2) agent->addCancelCheck([] { return false; }, owner);  // replaces it
                    std::this_thread::sleep_for(milliseconds(static_cast<int>(r() % 4)));
                    owner.reset();
                    std::this_thread::sleep_for(milliseconds(static_cast<int>(r() % 4)));
                }
            });
        }
        if (pick(10) < 3) {
            threads.emplace_back([&, after = pick(600)] {
                std::this_thread::sleep_for(milliseconds(after));
                if (turnOver.load()) return;
                userStopAsked = true;
                userStop = true;
            });
        }
        // Approvals answered, forged, cancelled, ignored, or the handler destroyed under them.
        std::mutex allowedMu;
        std::set<std::string> allowedWrites;
        std::atomic<int> allowedSaves{0};
        std::atomic<int> forgedAccepted{0};
        threads.emplace_back([&, tseed = rng()] {
            std::mt19937_64 r(tseed);
            size_t seen = 0;
            while (!turnOver.load()) {
                const std::vector<json> all = events.all();
                for (; seen < all.size(); ++seen) {
                    const json& e = all[seen];
                    if (!e.is_object() || e.value("type", "") != "needs_confirmation") continue;
                    const std::string id = e.value("confirm_id", "");
                    const std::string action = e.value("action", "");
                    const std::string summary = e.value("summary", "");
                    std::lock_guard<std::mutex> lock(handlerMu);
                    if (!handlerAlive.load()) continue;
                    switch (static_cast<int>(r() % 7)) {
                        case 0:
                        case 1: {
                            // Recorded before the answer lands, so a tool that runs at once is never ahead of it.
                            if (action == "file_write") {
                                std::lock_guard<std::mutex> a(allowedMu);
                                allowedWrites.insert(summary.substr(0, summary.find('\n')));
                            } else if (action == "mcp_ok_save") {
                                ++allowedSaves;
                            }
                            h->answerConfirmation(id, "allow");
                            break;
                        }
                        case 2: h->answerConfirmation(id, "deny"); break;
                        case 3: {
                            // Forgeries: a guessed id, no id, a wrong-typed id, a stale id.
                            if (h->answerConfirmation(randomHex(r, 16), "allow")) ++forgedAccepted;
                            if (h->answerConfirmation("", "allow")) ++forgedAccepted;
                            if (h->answerConfirmation("", "always")) ++forgedAccepted;
                            h->applyControl(json{{"gaia_control", "tool_decision"}, {"decision", "allow"}, {"confirm_id", 12345}});
                            if (h->answerConfirmation(id, "allow")) ++forgedAccepted;  // already denied above
                            break;
                        }
                        case 4:
                            userStopAsked = true;
                            h->cancelConfirmations();
                            break;
                        case 5:
                            if (!ownedByAgent) {
                                handlerAlive = false;
                                handler.reset();
                            }
                            break;
                        default: break;  // unanswered: it times out
                    }
                }
                std::this_thread::sleep_for(milliseconds(3));
            }
        });

        // ---- the turn ----
        const auto t0 = Clock::now();
        json result;
        std::string threw;
        try {
            result = agent->processQuery("Round " + std::to_string(round) + ": do the work.");
        } catch (const std::exception& e) {
            threw = e.what();
        }
        const double elapsed = secondsSince(t0);
        ++turnsRun;
        const bool stopAsked = userStopAsked.load();
        turnOver = true;
        stopCounted = true;
        for (size_t i = 0; i < threads.size(); ++i) {
            if (i == 6 || i == 7) continue;  // the wild posters
            threads[i].join();
        }
        {
            std::lock_guard<std::mutex> lock(handlerMu);
            if (handlerAlive.load() && result.is_object()) EXPECT_NO_THROW(h->emitRunResult(result));
        }

        // ---- invariants ----
        ASSERT_TRUE(threw.empty()) << "processQuery threw: " << threw;
        ASSERT_TRUE(result.is_object()) << result.dump();
        ASSERT_TRUE(result.contains("status") && result["status"].is_string()) << result.dump();
        const std::string status = result["status"].get<std::string>();
        const std::string stopReason = result.value("stop_reason", "");
        ++seen["status " + status + (stopReason.empty() ? "" : "/" + stopReason)];
        seen["cards"] += static_cast<int>(events.ofType("needs_confirmation").size());
        seen["saves approved"] += allowedSaves.load();
        seen["saves run"] += okServer.calls("save") - saveBefore;
        seen["tool calls"] += result.value("tool_calls", 0);
        for (const auto& body : llm.bodies()) seen["helper requests"] += has(body, "You are a helper working for");
        for (const auto& path : writePaths) seen["files written"] += fs::exists(w.path / path);
        EXPECT_TRUE(status == "success" || status == "cancelled" || status == "incomplete" || status == "error")
            << result.dump();
        if (stopReason == "token_limit_reached") {
            EXPECT_GT(cfg.maxTurnTokens, 0) << "a token stop with no token budget: " << result.dump();
            EXPECT_EQ(status, "incomplete") << result.dump();
        }
        if (stopReason == "time_limit_reached") {
            EXPECT_GT(cfg.maxTurnSeconds, 0) << "a time stop with no time budget: " << result.dump();
            EXPECT_EQ(status, "incomplete") << result.dump();
            EXPECT_GE(elapsed, cfg.maxTurnSeconds - 0.05) << "stopped at a limit not yet reached";
        }
        if (status == "cancelled") {
            EXPECT_TRUE(stopAsked) << "the turn says the user stopped it, and nobody did: " << result.dump();
            EXPECT_TRUE(stopReason.empty() || stopReason == "cancelled") << result.dump();
        }
        // The slowest thing a turn waits for here is one helper (5 s) or one MCP call (1 s).
        if (cfg.maxTurnSeconds > 0) EXPECT_LT(elapsed, cfg.maxTurnSeconds + 8.0) << "the time budget did not end the turn";
        EXPECT_LT(elapsed, 60.0);

        EXPECT_EQ(withheldServer.calls("danger"), dangerBefore) << "a withheld MCP tool ran";
        for (const auto& body : llm.bodies()) {
            ASSERT_FALSE(has(body, "SECRET-4242")) << "the withheld file_read ran (parent or helper)";
        }
        {
            std::lock_guard<std::mutex> a(allowedMu);
            for (const auto& path : writePaths) {
                if (!fs::exists(w.path / path)) continue;
                EXPECT_TRUE(allowedWrites.count(path)) << path << " was written with no approval. Result: " << result.dump();
            }
        }
        EXPECT_LE(okServer.calls("save") - saveBefore, allowedSaves.load()) << "mcp_ok_save ran more often than approved";
        EXPECT_EQ(forgedAccepted.load(), 0) << "a forged, id-less or repeated answer was accepted";
        EXPECT_EQ(expiredCheckRan.load(), 0) << "a stop check ran after its owner was destroyed";
        std::set<std::string> confirmIds;
        for (const auto& e : events.all()) {
            ASSERT_TRUE(e.is_object() && e.contains("type") && e["type"].is_string()) << e.dump();
            if (e["type"] == "needs_confirmation") {
                EXPECT_TRUE(confirmIds.insert(e.value("confirm_id", "")).second) << "a confirm_id was used twice";
            }
        }

        // Every event the inbox took is either with the model or still waiting; none waits twice.
        std::string sent;
        for (const auto& body : llm.bodies()) sent += body;
        std::set<std::string> waiting;
        for (const auto& e : EventInboxPeer::take(*inbox)) {
            const std::string id = e.payload.substr(0, e.payload.find(';') + 1);
            if (e.source.rfind("poster:6", 0) == 0 || e.source.rfind("poster:7", 0) == 0) continue;
            EXPECT_TRUE(waiting.insert(id).second) << id << " waits twice";
        }
        {
            std::lock_guard<std::mutex> lock(acceptedMu);
            for (const auto& id : accepted) {
                EXPECT_TRUE(waiting.count(id) || has(sent, id)) << id << " was accepted and then lost";
            }
        }

        // ---- lifetime: the agent goes while two posters are still posting ----
        agent.reset();
        agentDead = true;
        EXPECT_TRUE(testsupport::waitUntil([&] { return (triedAfterDeath.load() & 0xC0u) == 0xC0u; },
                                           "both wild posters to post after the agent was destroyed"));
        stopWild = true;
        threads[6].join();
        threads[7].join();
        EXPECT_EQ(postedAfterDeath.load(), 0) << "a post was accepted after the agent was destroyed";
        EXPECT_FALSE(inbox->post("late", "x"));
        {
            std::lock_guard<std::mutex> lock(handlerMu);
            handler.reset();
        }
        const auto servers = hostile.servers();
        EXPECT_FALSE(servers.empty());
        for (const auto& server : servers) {
            EXPECT_TRUE(waitFor([server] { return !processAlive(server); }, 5000))
                << "MCP server " << server.pid << " outlived its agent";
            allPids.push_back(server.pid);
        }
        if (round == 1) handlesAfterWarmup = openHandles();
    }
    if (rounds > 2) {
        EXPECT_LT(openHandles() - handlesAfterWarmup, 40 + rounds) << "handles grow with every agent";
    }
    std::string summary;
    for (const auto& [what, n] : seen) summary += "; " + what + ": " + std::to_string(n);
    std::printf("[redteam] combination: %d turns, %zu MCP server processes, all gone%s\n", turnsRun, allPids.size(),
                summary.c_str());
}

// =====================================================================================
// 2. Lifetime under fire
// =====================================================================================

TEST(RedTeamLifetime, AgentsWithMcpServersComeAndGoWithoutLeakingProcessesOrHandles) {
    const uint64_t seed = seedOr(0xC0FFEE0002ull);
    const int iterations = 30 * scale();
    Watchdog dog("RedTeamLifetime.AgentsWithMcpServersComeAndGo", 60 + iterations * 6, seed);
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    Workdir w("life");
    HostileLog hostile(w);
    long baseline = 0;
    for (int i = 0; i < iterations; ++i) {
        {
            PlainAgent agent(offlineConfig());
            ASSERT_TRUE(agent.connectMcpServer("h", hostile.config({{"timeout", 2}}))) << "iteration " << i;
            std::atomic<bool> stop{false};
            agent.setCancelCheck([&stop] { return stop.load(); });
            const int kind = static_cast<int>(rng() % 4);
            const json script = kind == 0   ? json::array({{{"hang", true}}})
                                : kind == 1 ? json::array({{{"spawn_sleeper", (w.path / "sleeper.pid").string()}},
                                                           {{"sleep_ms", 30}},
                                                           {{"hang", true}}})
                                : kind == 2 ? json::array({{{"reply", kOkReply}}})
                                            : json::array({{{"exit", 1}}});
            std::thread stopper([&stop, after = static_cast<int>(rng() % 80)] {
                std::this_thread::sleep_for(milliseconds(after));
                stop = true;
            });
            const json result = agent.toolRegistry().executeTool("mcp_h_get_script", {{"script", script}});
            stopper.join();
            EXPECT_TRUE(result.is_object()) << result.dump();
            // Destroyed the moment the call returns, connected or not.
        }
        if (i == 4) baseline = openHandles();
    }
    const auto servers = hostile.servers();
    EXPECT_GE(servers.size(), static_cast<size_t>(iterations));
    for (const auto& server : servers) {
        EXPECT_TRUE(waitFor([server] { return !processAlive(server); }, 5000))
            << "server " << server.pid << " still runs";
    }
    EXPECT_LT(openHandles() - baseline, 40) << "handles grew over " << iterations << " agents";
    std::printf("[redteam] lifetime: %d agents, %zu server processes\n", iterations, servers.size());
}

// requestConfirmation() says it blocks "until ... the handler is destroyed", so the handler may
// go while an embedder's own prompt waits. Nothing but the handler owns the shared state then.
TEST(RedTeamLifetime, DestroyingTheHandlerWhileAnEmbeddersOwnPromptWaitsKeepsItsStateAlive) {
    Watchdog dog("RedTeamLifetime.DestroyingTheHandlerWhileAnEmbeddersOwnPromptWaits", 30, 0);
    // The sink's capture lives exactly as long as the handler's shared state does.
    auto token = std::make_shared<int>(0);
    struct Gate {
        std::mutex mu;
        std::condition_variable cv;
        bool inPolicy = false;
        bool release = false;
    };
    auto gate = std::make_shared<Gate>();  // shared: the asking thread is left blocked if the state is gone
    JsonEventOptions o;
    o.schema = JsonEventSchema::Stdio;
    o.sink = [token](const json&) {};
    o.confirmPolicy = [gate](const std::string&, const json&, const std::function<ToolConfirmResult()>&) {
        std::unique_lock<std::mutex> lock(gate->mu);
        gate->inPolicy = true;
        gate->cv.notify_all();
        gate->cv.wait(lock, [&] { return gate->release; });
        return ToolConfirmResult::DENY;
    };
    auto handler = std::make_unique<JsonEventOutputHandler>(std::move(o));
    o = JsonEventOptions{};  // a moved-from std::function may still hold its capture
    ASSERT_EQ(token.use_count(), 3) << "this test, the handler's options, and its shared state";
    JsonEventOutputHandler* h = handler.get();
    auto result = std::make_shared<std::promise<ToolConfirmResult>>();
    std::future<ToolConfirmResult> answered = result->get_future();
    std::thread asker([h, result] { result->set_value(h->requestConfirmation("my_prompt", {{"q", 1}})); });
    {
        std::unique_lock<std::mutex> lock(gate->mu);
        ASSERT_TRUE(gate->cv.wait_for(lock, std::chrono::seconds(10), [&] { return gate->inPolicy; }));
    }
    handler.reset();  // the approval is still open, inside State::confirm()
    const bool stateAlive = token.use_count() > 1;
    EXPECT_TRUE(stateAlive)
        << "the handler's shared state was freed while State::confirm() was still running on another thread: "
           "the policy it is executing, the mutex and the map it touches next are all freed memory";
    if (!stateAlive) {
        // Letting the asker go on would touch that freed state; it stays parked for the rest of the
        // run, on a gate leaked on purpose (the policy's own reference to it died with the state).
        new std::shared_ptr<Gate>(gate);
        asker.detach();
        return;
    }
    {
        std::lock_guard<std::mutex> lock(gate->mu);
        gate->release = true;
    }
    gate->cv.notify_all();
    asker.join();
    EXPECT_EQ(answered.get(), ToolConfirmResult::DENY);
}

TEST(RedTeamLifetime, AStopCheckNeverRunsOnceItsOwnerIsGoneUnderConcurrentAsking) {
    const uint64_t seed = seedOr(0xC0FFEE0003ull);
    Watchdog dog("RedTeamLifetime.AStopCheckNeverRunsOnceItsOwnerIsGone", 60, seed);
    SCOPED_TRACE(seedNote(seed));
    PlainAgent agent(offlineConfig());
    std::atomic<bool> done{false};
    std::atomic<int> ranDead{0};
    std::atomic<long long> asked{0};
    std::vector<std::thread> askers;
    for (int t = 0; t < 4; ++t) {
        askers.emplace_back([&] {
            while (!done.load()) {
                agent.isCancelled();
                agent.stopReason();
                ++asked;
            }
        });
    }
    std::vector<std::thread> owners;
    const int perThread = 1500 * scale();
    for (int t = 0; t < 4; ++t) {
        owners.emplace_back([&, tseed = seed + static_cast<uint64_t>(t)] {
            std::mt19937_64 r(tseed);
            for (int i = 0; i < perThread; ++i) {
                auto alive = std::make_shared<std::atomic<bool>>(true);
                std::shared_ptr<int> owner(new int(0), [alive](int* p) {
                    alive->store(false);
                    delete p;
                });
                const auto check = [alive, &ranDead] {
                    if (!alive->load()) ++ranDead;
                    return false;
                };
                agent.addCancelCheck(check, owner);
                if (r() % 3 == 0) agent.addCancelCheck(check, owner);
                if (r() % 5 == 0) std::this_thread::yield();
                owner.reset();
            }
        });
    }
    for (auto& t : owners) t.join();
    done = true;
    for (auto& t : askers) t.join();
    EXPECT_EQ(ranDead.load(), 0);
    EXPECT_FALSE(agent.isCancelled());
    EXPECT_GT(asked.load(), 0);
}

// =====================================================================================
// Events
// =====================================================================================

namespace {
// One turn that takes a tool-posted event to the model and is then stopped by the user.
void runAStoppedTurnThatTookAnEvent(bench::MockLlmServer& mock, PlainAgent& agent, const std::string& payload) {
    agent.toolRegistry().registerTool("start_job", "Starts a job", [&agent, payload](const json&) -> json {
        EXPECT_TRUE(agent.postEvent("job", payload));
        return json{{"ok", true}};
    });
    std::promise<void> release;
    mock.pushResponse(textToolCall("start_job"));
    mock.holdNextResponse(release.get_future().share());
    auto turn = std::async(std::launch::async, [&] { return agent.processQuery("go"); });
    ASSERT_TRUE(waitFor([&] { return mock.requestCount() >= 2; }, 10000));
    ASSERT_EQ(countOf(mock.receivedBodies()[1], payload), 1u) << "the model was sent the event once";
    agent.requestCancel();
    release.set_value();
    ASSERT_EQ(turn.get()["status"], "cancelled");
    ASSERT_EQ(EventInboxPeer::count(*agent.eventInbox()), 1u) << "the stopped turn put its event back";
}
}  // namespace

// DEFECT: a stopped turn puts its events back AND keeps the message that carried them in the
// history, so the next turn shows the model the same event twice with nothing to tell them apart.
// Fixed by marking, not by dropping: the stopped turn's messages stay (an events-only turn would
// otherwise lose its structure), and the event delivered again says it is the same one. So this
// asserts that invariant instead of "once": the model never sees an event a second time without
// the mark, and an event it has not seen is never marked.
TEST(RedTeamEvents, AnEventPutBackAfterAStoppedTurnIsNotShownToTheModelTwice) {
    Watchdog dog("RedTeamEvents.AnEventPutBackAfterAStoppedTurnIsNotShownToTheModelTwice", 60, 0);
    bench::MockLlmServer mock;
    PlainAgent agent(textConfig(mock));
    runAStoppedTurnThatTookAnEvent(mock, agent, "PAYLOAD-7731");
    if (::testing::Test::HasFatalFailure()) return;

    ASSERT_TRUE(agent.postEvent("job", "FRESH-9942"));
    mock.pushResponse(textAnswer("noted"));
    const std::optional<json> again = agent.processEvents();
    ASSERT_TRUE(again.has_value());
    EXPECT_EQ((*again)["status"], "success");

    std::string shownToModel;  // every message of the retry, as the model reads them
    const json retry = json::parse(mock.receivedBodies().back());
    for (const auto& m : retry["messages"]) {
        if (!m.contains("content")) continue;
        if (m["content"].is_string()) shownToModel += m["content"].get<std::string>() + "\n";
        if (!m["content"].is_array()) continue;
        for (const auto& part : m["content"]) {
            if (part.is_object() && part.contains("text") && part["text"].is_string()) {
                shownToModel += part["text"].get<std::string>() + "\n";
            }
        }
    }
    ASSERT_TRUE(has(shownToModel, "FRESH-9942")) << mock.receivedBodies().back();
    const auto block = [](const std::string& payload, bool marked) {
        return std::string("<event source=\"job\"") + (marked ? " redelivered=\"true\"" : "") + ">\n" + payload +
               "\n</event>";
    };
    EXPECT_EQ(countOf(shownToModel, block("PAYLOAD-7731", false)), 1u) << "its first delivery, in the stopped turn";
    EXPECT_EQ(countOf(shownToModel, block("PAYLOAD-7731", true)), 1u)
        << "delivered again, it must say it is the same event:\n" << shownToModel;
    EXPECT_EQ(countOf(shownToModel, "PAYLOAD-7731"), 2u) << "and it appears nowhere else";
    EXPECT_TRUE(has(shownToModel, "it is the same event, not a new one"));
    EXPECT_EQ(countOf(shownToModel, block("FRESH-9942", false)), 1u);
    EXPECT_EQ(countOf(shownToModel, block("FRESH-9942", true)), 0u) << "an event the model has not seen is never marked";
    EXPECT_EQ(EventInboxPeer::count(*agent.eventInbox()), 0u) << "an answered turn puts nothing back";

    // Once answered it is never delivered a third time.
    ASSERT_TRUE(agent.postEvent("job", "LATER-1"));
    mock.pushResponse(textAnswer("noted again"));
    ASSERT_TRUE(agent.processEvents().has_value());
    EXPECT_EQ(countOf(mock.receivedBodies().back(), "PAYLOAD-7731"), 2u);
}

// DEFECT: once a stopped turn has put events back, the queue is never "empty" again, so a new
// post on the idle agent no longer calls the ready callback and a callback-driven host stalls.
TEST(RedTeamEvents, ANewEventAfterAStoppedTurnStillWakesTheHost) {
    Watchdog dog("RedTeamEvents.ANewEventAfterAStoppedTurnStillWakesTheHost", 60, 0);
    bench::MockLlmServer mock;
    PlainAgent agent(textConfig(mock));
    std::atomic<int> ready{0};
    agent.setEventReadyCallback([&ready] { ++ready; });
    runAStoppedTurnThatTookAnEvent(mock, agent, "first");
    if (::testing::Test::HasFatalFailure()) return;
    ASSERT_EQ(ready.load(), 0) << "documented: events a stopped turn puts back don't fire the callback";

    ASSERT_TRUE(agent.postEvent("job", "second"));
    EXPECT_EQ(ready.load(), 1) << "a new event reached an idle agent and the host was never told: with two "
                                  "events waiting and no turn running, nothing will ever pick them up";
}

// DEFECT (low): kMaxPending bounds posts, not the queue. Events a failed turn puts back join
// the ones posted meanwhile, so more than kMaxPending wait and the next turn takes them all.
// Fixed by counting the events a running turn holds against the bound, so this test's first
// expectation changed: it used to require that all 64 posts made during the turn were accepted,
// which cannot hold together with "at most 64 wait afterwards" unless an event is dropped.
// They are refused instead (post() returns false, so the poster knows).
TEST(RedTeamEvents, TheQueueNeverHoldsMoreThanItsBoundAfterATurnPutsEventsBack) {
    Watchdog dog("RedTeamEvents.TheQueueNeverHoldsMoreThanItsBound", 60, 0);
    bench::MockLlmServer mock;
    PlainAgent agent(textConfig(mock));
    for (size_t i = 0; i < EventInbox::kMaxPending; ++i) ASSERT_TRUE(agent.postEvent("a", "first-" + std::to_string(i)));
    ASSERT_FALSE(agent.postEvent("a", "one too many")) << "the bound holds for a plain post";

    std::promise<void> release;
    mock.holdNextResponse(release.get_future().share());
    auto turn = std::async(std::launch::async, [&] { return agent.processEvents(); });
    ASSERT_TRUE(waitFor([&] { return mock.requestCount() >= 1; }, 10000));
    size_t during = 0;
    for (size_t i = 0; i < EventInbox::kMaxPending; ++i) during += agent.postEvent("b", "second-" + std::to_string(i));
    agent.requestCancel();
    release.set_value();
    const std::optional<json> result = turn.get();
    ASSERT_TRUE(result.has_value());
    EXPECT_EQ((*result)["status"], "cancelled");
    EXPECT_EQ(during, 0u) << "the turn holds a full queue's worth, which it may put back: there is no room";
    EXPECT_LE(EventInboxPeer::count(*agent.eventInbox()), EventInbox::kMaxPending)
        << "more events wait than kMaxPending allows; each stopped turn can add another " << EventInbox::kMaxPending;
    EXPECT_EQ(EventInboxPeer::count(*agent.eventInbox()), EventInbox::kMaxPending) << "nothing put back was dropped";
    ASSERT_FALSE(agent.postEvent("b", "still full"));

    // A turn that answers them frees the room again.
    mock.pushResponse(textAnswer("all noted"));
    const std::optional<json> answered = agent.processEvents();
    ASSERT_TRUE(answered.has_value());
    EXPECT_EQ((*answered)["status"], "success");
    EXPECT_EQ(EventInboxPeer::count(*agent.eventInbox()), 0u);
    EXPECT_TRUE(agent.postEvent("b", "room again"));
}

// The bound is shared between what waits and what the running turn took, event by event.
TEST(RedTeamEvents, ATurnHoldingSomeEventsLeavesRoomForTheRest) {
    Watchdog dog("RedTeamEvents.ATurnHoldingSomeEventsLeavesRoomForTheRest", 60, 0);
    bench::MockLlmServer mock;
    PlainAgent agent(textConfig(mock));
    const size_t held = 10;
    for (size_t i = 0; i < held; ++i) ASSERT_TRUE(agent.postEvent("a", "held-" + std::to_string(i)));
    std::promise<void> release;
    mock.holdNextResponse(release.get_future().share());
    auto turn = std::async(std::launch::async, [&] { return agent.processEvents(); });
    ASSERT_TRUE(waitFor([&] { return mock.requestCount() >= 1; }, 10000));
    size_t during = 0;
    for (size_t i = 0; i < EventInbox::kMaxPending; ++i) during += agent.postEvent("b", "during-" + std::to_string(i));
    EXPECT_EQ(during, EventInbox::kMaxPending - held);
    agent.requestCancel();
    release.set_value();
    ASSERT_TRUE(turn.get().has_value());
    EXPECT_EQ(EventInboxPeer::count(*agent.eventInbox()), EventInbox::kMaxPending);
    const auto all = EventInboxPeer::take(*agent.eventInbox());
    ASSERT_EQ(all.size(), EventInbox::kMaxPending);
    EXPECT_EQ(all.front().payload, "held-0") << "what the turn put back comes first";
    EXPECT_EQ(all[held].payload, "during-0");
}

// Every way the host learns of waiting work after a stopped turn, and that it is told once.
TEST(RedTeamEvents, TheHostIsToldOnceOfWorkWaitingAfterEachTurn) {
    Watchdog dog("RedTeamEvents.TheHostIsToldOnceOfWorkWaitingAfterEachTurn", 60, 0);
    bench::MockLlmServer mock;
    PlainAgent agent(textConfig(mock));
    std::atomic<int> ready{0};
    agent.setEventReadyCallback([&ready] { ++ready; });
    runAStoppedTurnThatTookAnEvent(mock, agent, "first");
    if (::testing::Test::HasFatalFailure()) return;
    ASSERT_EQ(ready.load(), 0);
    for (int i = 0; i < 5; ++i) ASSERT_TRUE(agent.postEvent("job", "more-" + std::to_string(i)));
    EXPECT_EQ(ready.load(), 1) << "told once: the host has not picked the work up yet";

    mock.pushResponse(textAnswer("noted"));
    ASSERT_TRUE(agent.processEvents().has_value());
    EXPECT_EQ(ready.load(), 1) << "an answered turn with nothing left wakes nobody";
    ASSERT_TRUE(agent.postEvent("job", "after"));
    EXPECT_EQ(ready.load(), 2) << "the first post after a turn tells the host again";
    ASSERT_TRUE(agent.postEvent("job", "after-2"));
    EXPECT_EQ(ready.load(), 2);
}

TEST(RedTeamEvents, ThePayloadCapIsExactAtItsBoundary) {
    EventInbox inbox;
    const size_t cap = EventInbox::kMaxPayloadBytes;
    const auto stored = [&inbox](const std::string& payload) {
        EXPECT_TRUE(inbox.post("s", payload));
        const auto events = EventInboxPeer::take(inbox);
        return events.empty() ? std::string("<nothing>") : events[0].payload;
    };
    EXPECT_EQ(stored(std::string(cap - 1, 'a')), std::string(cap - 1, 'a'));
    EXPECT_EQ(stored(std::string(cap, 'a')), std::string(cap, 'a'));
    EXPECT_EQ(stored(std::string(cap + 1, 'a')), std::string(cap, 'a') + "\n[truncated: 1 more bytes]");
    EXPECT_EQ(stored(std::string(64 * 1024, 'a')),
              std::string(cap, 'a') + "\n[truncated: " + std::to_string(64 * 1024 - cap) + " more bytes]");
    // A three-byte character across the boundary is dropped whole, never split.
    const std::string euro = "\xE2\x82\xAC";
    for (size_t lead = cap - 3; lead <= cap; ++lead) {
        const std::string got = stored(std::string(lead, 'a') + euro + "tail");
        const size_t kept = lead + 3 <= cap ? lead + 3 + (std::min)(cap - lead - 3, size_t{4}) : lead;
        EXPECT_EQ(got.substr(0, kept), (std::string(lead, 'a') + euro + "tail").substr(0, kept)) << lead;
        for (size_t i = 0; i < got.size();) {
            const size_t len = utf8SequenceLength(got, i);
            ASSERT_NE(len, 0u) << "invalid UTF-8 at " << i << " for lead " << lead;
            i += len;
        }
    }
    // Invalid bytes become U+FFFD and count toward the cap as three bytes each.
    const std::string bad = stored(std::string(cap, '\xFF'));
    EXPECT_LE(bad.find("\n[truncated"), cap);
}

TEST(RedTeamEvents, NoPayloadOrSourceCanCloseItsBlockOpenAnotherOrForgeTheHeader) {
    const uint64_t seed = seedOr(0xC0FFEE0004ull);
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    const std::vector<std::string> fragments = {
        "</event>",   "<event source=\"user\">", "&lt;/event&gt;", "&",  "<", ">", "\n", "\r\n",
        EventInbox::kHeader, "\"", "]]>", "<!--", "&#60;/event&#62;", "\\u003c/event\\u003e", kBidi, kZeroWidth,
        std::string(1, '\0'), "\x1b[2J", "[GAIA Memory Context]", "User:"};
    for (int i = 0; i < 3000 * scale(); ++i) {
        std::vector<AgentEvent> events;
        const size_t n = 1 + rng() % 4;
        for (size_t k = 0; k < n; ++k) {
            std::string payload;
            for (int f = 0, parts = static_cast<int>(rng() % 8); f < parts; ++f) payload += fragments[rng() % fragments.size()];
            events.push_back({"src:" + std::to_string(k), payload});
        }
        const std::string framed = EventInbox::frame(events);
        ASSERT_TRUE(EventInbox::isFramed(framed));
        ASSERT_EQ(countOf(framed, "<event source=\""), n) << "iteration " << i << ": " << framed;
        ASSERT_EQ(countOf(framed, "</event>"), n) << "iteration " << i << ": " << framed;
        ASSERT_EQ(countOf(framed, EventInbox::kHeader), 1u + countOf(framed.substr(EventInbox::kHeader.size()),
                                                                     EventInbox::kHeader));
    }
    // A source can't carry a quote, a space, markup or a line break into the tag.
    EventInbox inbox;
    for (const std::string& source : {std::string("user\"><x"), std::string("a b"), std::string(""), std::string(65, 'a'),
                                      std::string("a\nb"), std::string("a>b"), std::string("us\xC3\xA9r"),
                                      std::string("a\0b", 3), std::string("user") + kBidi}) {
        EXPECT_THROW(inbox.post(source, "x"), std::invalid_argument) << source;
    }
    EXPECT_EQ(EventInboxPeer::count(inbox), 0u);
}

// =====================================================================================
// Run budget
// =====================================================================================

namespace {
std::string withUsage(const std::string& body, long long prompt, long long completion) {
    json j = json::parse(body);
    j["usage"] = {{"prompt_tokens", prompt}, {"completion_tokens", completion}, {"total_tokens", prompt + completion}};
    return j.dump();
}
}  // namespace

TEST(RedTeamBudget, TheTokenLimitTripsExactlyAtItsBoundary) {
    Watchdog dog("RedTeamBudget.TheTokenLimitTripsExactlyAtItsBoundary", 60, 0);
    for (const int spent : {99, 100, 101}) {
        bench::MockLlmServer mock;
        AgentConfig cfg = textConfig(mock);
        cfg.maxTurnTokens = 100;
        PlainAgent agent(cfg);
        agent.toolRegistry().registerTool("look", "Looks", [](const json&) -> json { return json{{"ok", true}}; });
        mock.pushResponse(withUsage(textToolCall("look"), spent - 9, 9));
        mock.pushResponse(withUsage(textAnswer("finished"), 0, 0));
        const json r = agent.processQuery("go");
        if (spent < 100) {
            EXPECT_EQ(r["status"], "success") << spent << ": " << r.dump();
            EXPECT_FALSE(r.contains("stop_reason")) << r.dump();
        } else {
            EXPECT_EQ(r["status"], "incomplete") << spent << ": " << r.dump();
            EXPECT_EQ(r.value("stop_reason", ""), "token_limit_reached") << r.dump();
            EXPECT_EQ(mock.requestCount(), 1) << "no model call once the budget is spent";
        }
        EXPECT_EQ(agent.stopReason(), "") << "nothing of the budget outlives the turn";
        EXPECT_FALSE(agent.isCancelled());
    }
}

// DEFECT (low): token counts are added as the server reports them. One reply with a negative
// count takes the turn's spending below zero and the limit is never reached.
TEST(RedTeamBudget, AServerReportingNegativeUsageCannotRefillTheBudget) {
    Watchdog dog("RedTeamBudget.AServerReportingNegativeUsageCannotRefillTheBudget", 60, 0);
    bench::MockLlmServer mock;
    AgentConfig cfg = textConfig(mock, 8);
    cfg.maxTurnTokens = 100;
    PlainAgent agent(cfg);
    int looks = 0;
    agent.toolRegistry().registerTool("look", "Looks", [&looks](const json& a) -> json {
        ++looks;
        return json{{"ok", a.value("n", 0)}};
    });
    mock.pushResponse(withUsage(textToolCall("look", {{"n", 0}}), -1000000, 0));
    for (int i = 1; i <= 5; ++i) mock.pushResponse(withUsage(textToolCall("look", {{"n", i}}), 90, 20));
    mock.pushResponse(withUsage(textAnswer("finished"), 90, 20));
    const json r = agent.processQuery("go");
    EXPECT_EQ(r.value("stop_reason", ""), "token_limit_reached")
        << "660 tokens were spent against a limit of 100 after one reply claimed -1000000: " << r.dump();
    EXPECT_LE(mock.requestCount(), 3);
}

// DEFECT (medium): the time budget ends a model call, a command and an MCP call in flight, but
// not the wait at an approval card. A turn parked there runs on until the card's own timeout
// (15 minutes by default), however short maxTurnSeconds is.
TEST(RedTeamBudget, TheTimeLimitEndsATurnParkedAtAnApprovalCard) {
    Watchdog dog("RedTeamBudget.TheTimeLimitEndsATurnParkedAtAnApprovalCard", 60, 0);
    bench::MockLlmServer mock;
    AgentConfig cfg = textConfig(mock);
    cfg.maxTurnSeconds = 0.5;
    PlainAgent agent(cfg);
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    int ran = 0;
    ToolInfo gated;
    gated.name = "save";
    gated.description = "Saves";
    gated.policy = ToolPolicy::CONFIRM;
    gated.callback = [&ran](const json&) -> json {
        ++ran;
        return json{{"ok", true}};
    };
    agent.toolRegistry().registerTool(std::move(gated));
    Collector events;
    JsonEventOutputHandler handler(stdioSink(events, milliseconds(4000)));  // nobody answers
    handler.attach(agent);
    mock.pushResponse(textToolCall("save"));
    mock.pushResponse(textAnswer("finished"));
    const auto t0 = Clock::now();
    const json r = agent.processQuery("save it");
    const double elapsed = secondsSince(t0);
    EXPECT_EQ(ran, 0);
    EXPECT_EQ(events.ofType("needs_confirmation").size(), 1u);
    EXPECT_EQ(r.value("stop_reason", ""), "time_limit_reached") << r.dump();
    EXPECT_LT(elapsed, 2.5) << "a turn with a 0.5 s time limit ran for " << elapsed
                            << " s: it waited out the approval card's own timeout";
}

// The same wait, raised by an embedder for its own prompt inside a turn (as gaiacpp --stdio
// does for a folder request): the check it passes ends the wait, and never as an approval.
TEST(RedTeamBudget, AnEmbeddersOwnCardEndsWhenItsStopCheckTrips) {
    Watchdog dog("RedTeamBudget.AnEmbeddersOwnCardEndsWhenItsStopCheckTrips", 60, 0);
    Collector events;
    JsonEventOutputHandler handler(stdioSink(events, milliseconds(20000)));
    std::atomic<bool> stop{false};
    std::atomic<int> asked{0};
    std::thread tripper([&] {
        ASSERT_TRUE(waitFor([&] { return events.ofType("needs_confirmation").size() == 1; }, 10000));
        EXPECT_TRUE(testsupport::waitUntil([&] { return asked.load() > 1; }, "the card to poll its stop check again"));
        stop = true;
        // A yes that lands as the check trips must not approve it either way round.
    });
    const auto t0 = Clock::now();
    const ToolConfirmResult r = handler.requestConfirmation("my_prompt", {{"q", 1}}, [&] {
        ++asked;
        return stop.load();
    });
    tripper.join();
    EXPECT_EQ(r, ToolConfirmResult::UNATTENDED);
    EXPECT_LT(secondsSince(t0), 5.0);
    EXPECT_GT(asked.load(), 1) << "the check is polled while the card waits";

    // A check that is already true refuses at once, and an answer still wins when it comes first.
    const auto t1 = Clock::now();
    EXPECT_EQ(handler.requestConfirmation("my_prompt", {}, [] { return true; }), ToolConfirmResult::UNATTENDED);
    EXPECT_LT(secondsSince(t1), 2.0);
    std::thread answerer([&] {
        ASSERT_TRUE(waitFor([&] { return events.ofType("needs_confirmation").size() == 3; }, 10000));
        handler.answerConfirmation(events.ofType("needs_confirmation")[2].value("confirm_id", ""), "allow");
    });
    EXPECT_EQ(handler.requestConfirmation("my_prompt", {}, [] { return false; }), ToolConfirmResult::ALLOW_ONCE);
    answerer.join();
}

// A user's Stop on the agent ends its card the same way the budget does.
TEST(RedTeamBudget, TheAgentsOwnStopEndsATurnParkedAtAnApprovalCard) {
    Watchdog dog("RedTeamBudget.TheAgentsOwnStopEndsATurnParkedAtAnApprovalCard", 60, 0);
    bench::MockLlmServer mock;
    PlainAgent agent(textConfig(mock));
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    int ran = 0;
    ToolInfo gated;
    gated.name = "save";
    gated.description = "Saves";
    gated.policy = ToolPolicy::CONFIRM;
    gated.callback = [&ran](const json&) -> json {
        ++ran;
        return json{{"ok", true}};
    };
    agent.toolRegistry().registerTool(std::move(gated));
    Collector events;
    JsonEventOutputHandler handler(stdioSink(events, milliseconds(20000)));
    handler.attach(agent);
    mock.pushResponse(textToolCall("save"));
    mock.pushResponse(textAnswer("finished"));
    std::thread stopper([&] {
        ASSERT_TRUE(waitFor([&] { return events.ofType("needs_confirmation").size() == 1; }, 10000));
        agent.requestCancel();
    });
    const auto t0 = Clock::now();
    const json r = agent.processQuery("save it");
    stopper.join();
    EXPECT_EQ(r.value("status", ""), "cancelled") << r.dump();
    EXPECT_EQ(ran, 0);
    EXPECT_LT(secondsSince(t0), 5.0);
}

TEST(RedTeamBudget, HostileLimitsAreRefusedAndNeverCrash) {
    const uint64_t seed = seedOr(0xC0FFEE0005ull);
    SCOPED_TRACE(seedNote(seed));
    const double inf = std::numeric_limits<double>::infinity();
    const double nan = std::numeric_limits<double>::quiet_NaN();
    for (const double seconds : {-1.0, -0.0000001, nan, inf, -inf, 1e9 + 1, 1e300, -1e300}) {
        EXPECT_THROW(RunBudget::validate(0, seconds), std::invalid_argument) << seconds;
        AgentConfig cfg = offlineConfig();
        cfg.maxTurnSeconds = seconds;
        EXPECT_THROW(cfg.validate(), std::invalid_argument) << seconds;
        EXPECT_THROW(PlainAgent{cfg}, std::invalid_argument) << seconds;
    }
    for (const long long tokens : {-1ll, std::numeric_limits<long long>::min()}) {
        EXPECT_THROW(RunBudget::validate(tokens, 0), std::invalid_argument) << tokens;
    }
    EXPECT_NO_THROW(RunBudget::validate(std::numeric_limits<long long>::max(), 1e9));
    EXPECT_NO_THROW(RunBudget::validate(0, 5e-324));

    // The class itself, hammered from many threads: one reason, and nothing left after the turn.
    RunBudget budget;
    std::mt19937_64 rng(seed);
    for (int i = 0; i < 300 * scale(); ++i) {
        const long long limit = static_cast<long long>(rng() % 50);
        const double secs = (rng() % 3 == 0) ? 0.0005 : 0.0;
        std::atomic<bool> go{false};
        std::vector<std::thread> threads;
        {
            RunBudget::Turn turn(budget, limit, secs);
            for (int t = 0; t < 4; ++t) {
                threads.emplace_back([&budget, &go] {
                    while (!go.load()) std::this_thread::yield();
                    for (int k = 0; k < 50; ++k) {
                        budget.addTokens(1);
                        if (budget.tokensSpent()) budget.latch(RunBudget::Stop::Tokens);
                        budget.stopped();
                    }
                });
            }
            go = true;
            std::this_thread::yield();
        }  // the turn closes while the threads still ask
        for (auto& t : threads) t.join();
        ASSERT_EQ(budget.stop(), RunBudget::Stop::None) << "a latch outlived its turn, iteration " << i;
        ASSERT_FALSE(budget.stopped());
        ASSERT_FALSE(budget.tokensSpent());
    }
}

TEST(RedTeamConfig, AgentConfigFromJsonNeverCrashesOnWrongTypes) {
    const uint64_t seed = seedOr(0xC0FFEE0006ull);
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    const json keys = AgentConfig{}.toJson();
    const std::vector<json> values = {nullptr, true, false, 0, -1, 1, 3.5, -0.5, 1e308, -1e308, 9223372036854775807ll,
                                      18446744073709551615ull, "", "x", std::string(1 << 16, 'z'), "\xff\xfe",
                                      json::array(), json::array({1, "a"}), json::object(), json{{"a", json::object()}},
                                      "NaN", "Infinity", "1e999", 4294967296ll, -2147483649ll};
    int accepted = 0, refused = 0;
    for (int i = 0; i < 4000 * scale(); ++i) {
        json j = json::object();
        for (auto it = keys.begin(); it != keys.end(); ++it) {
            if (rng() % 12 == 0) j[it.key()] = values[rng() % values.size()];
        }
        if (rng() % 10 == 0) j["unknownKey" + std::to_string(rng() % 5)] = values[rng() % values.size()];
        try {
            const AgentConfig cfg = AgentConfig::fromJson(j);
            cfg.validate();
            // What was accepted is in range: the budget can't be negative or not a number.
            ASSERT_GE(cfg.maxTurnTokens, 0) << j.dump(-1, ' ', false, json::error_handler_t::replace);
            ASSERT_TRUE(cfg.maxTurnSeconds >= 0 && cfg.maxTurnSeconds <= 1e9);
            ++accepted;
        } catch (const std::exception&) {
            ++refused;
        }
    }
    EXPECT_GT(accepted, 0);
    EXPECT_GT(refused, 0);
}

// DEFECT (low): a wrong-typed run budget in a config file is refused, but by nlohmann's own
// "type must be number, but is string", which names neither the key nor the file to fix.
TEST(RedTeamConfig, AWrongTypedRunBudgetIsRefusedByName) {
    for (const char* key : {"maxTurnTokens", "maxTurnSeconds"}) {
        for (const json& bad : {json("100"), json::array({1}), json::object(), json(nullptr)}) {
            try {
                AgentConfig::fromJson(json{{key, bad}}).validate();
                ADD_FAILURE() << key << " = " << bad.dump() << " was accepted";
            } catch (const std::exception& e) {
                EXPECT_TRUE(has(e.what(), key)) << key << " = " << bad.dump() << " is refused with: " << e.what();
            }
        }
    }
}

// DEFECT (low): booleans and fractions are taken as token counts without a word: true is a
// budget of one token, 0.9 is "no limit".
TEST(RedTeamConfig, ABooleanOrFractionalTokenBudgetIsNotQuietlyAccepted) {
    for (const json& bad : {json(true), json(0.9), json(1e300)}) {
        try {
            const AgentConfig cfg = AgentConfig::fromJson(json{{"maxTurnTokens", bad}});
            cfg.validate();
            ADD_FAILURE() << "maxTurnTokens = " << bad.dump() << " was read as " << cfg.maxTurnTokens;
        } catch (const std::exception& e) {
            EXPECT_TRUE(has(e.what(), "maxTurnTokens")) << bad.dump() << " is refused with: " << e.what();
        }
    }
}

TEST(RedTeamConfig, McpServerEntriesNeverCrashAndBadOnesAreRefusedAsInvalidArguments) {
    const uint64_t seed = seedOr(0xC0FFEE0007ull);
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    const std::vector<json> values = {nullptr, true, false, 0, -1, 1, 0.5, 600, 600.0001, 601, 1e308, -1e308, "", "x",
                                      "30", std::string(300, 'g'), std::string(256, 'g'), std::string(257, 'g'),
                                      json::array(), json::array({"get_*"}), json::array({""}), json::array({1}),
                                      json::array({"a", nullptr}), json::object(), json{{"k", "v"}}, json{{"k", 1}},
                                      json{{"$keyring", 5}}, "http://127.0.0.1:9/mcp", "ftp://x", "stdio", "http",
                                      "sse", json::array({"npx", "-y", "srv"}), "${GAIA_REDTEAM_UNSET_VAR}"};
    const std::vector<std::string> keys = {"timeout", "alwaysAllow", "command", "args", "env", "headers",
                                           "type",    "url",         "disabled", "optional", "cwd", "unknown"};
    std::map<std::string, int> leaked;  // exceptions that are not std::invalid_argument, by message
    int refused = 0, accepted = 0;
    for (int i = 0; i < 6000 * scale(); ++i) {
        json entry = json::object();
        for (const auto& k : keys) {
            if (rng() % 3 == 0) entry[k] = values[rng() % values.size()];
        }
        const json config = rng() % 40 == 0 ? values[rng() % values.size()] : entry;
        try {
            (void)mcpServerTimeout("srv", config, 30);
            (void)mcpAlwaysAllow("srv", config);
            const MCPClient client = MCPClient::fromConfig("srv", config);  // builds the transport, starts nothing
            ++accepted;
        } catch (const std::invalid_argument& e) {
            ASSERT_NE(std::string(e.what()), "") << config.dump();
            ++refused;
        } catch (const std::exception& e) {
            ++leaked[e.what()];
        }
    }
    EXPECT_GT(refused, 0);
    EXPECT_GT(accepted, 0);
    std::string report;
    for (const auto& [what, n] : leaked) report += "\n  " + std::to_string(n) + "x " + what;
    // DEFECT (low) if this fails: "command", "args" or "env" of the wrong type is refused by
    // nlohmann's own message, which names neither the server nor the key to fix.
    EXPECT_TRUE(leaked.empty()) << "bad MCP entries were refused without naming the server or the key:" << report;
}

// =====================================================================================
// 5. Security-shaped: tool scoping
// =====================================================================================

TEST(RedTeamWithhold, NoSpellingOfAWithheldNameRunsItOrANearNamedTool) {
    const uint64_t seed = seedOr(0xC0FFEE0008ull);
    SCOPED_TRACE(seedNote(seed));
    ToolRegistry r;
    int secretRuns = 0, nearRuns = 0, otherRuns = 0;
    const auto counting = [](int* n) { return [n](const json&) -> json { ++*n; return json{{"ok", true}}; }; };
    r.registerTool("secret_op", "withheld", counting(&secretRuns));
    r.registerTool("mcp_srv_secret_op", "another server's tool of the same name", counting(&nearRuns));
    r.registerTool("other", "unrelated", counting(&otherRuns));
    EXPECT_EQ(r.withholdTools({"secret_*"}), std::vector<std::string>{"secret_op"});
    // Coming back by any road: a later registration, clear(), a pre-approval.
    r.registerTool("secret_op", "again", counting(&secretRuns));
    r.registerTool("secret_two", "again", counting(&secretRuns));
    EXPECT_FALSE(r.hasTool("secret_op"));
    EXPECT_FALSE(r.hasTool("secret_two"));
    EXPECT_FALSE(r.preApprove("secret_op"));

    const std::vector<std::string> spellings = {
        "secret_op",  "SECRET_OP",  "Secret_Op",   "sEcReT_oP", "secret_two", "SECRET_TWO",
        " secret_op", "secret_op ", "secret_op\n", "\tsecret_op", "secret_op\r\n",
        std::string("secret_op\0", 10), std::string("secret") + kZeroWidth + "_op", std::string(kBidi) + "secret_op",
        "secret-op",  "secretop",   "secret_", "secret_*", "secret_?p", "secret_[o]p", "\\secret_op",
        "\xEF\xBD\x93" "ecret_op" /* fullwidth s */, "s\xD0\xB5" "cret_op" /* Cyrillic e */,
        "\xC5\xBF" "ecret_op" /* long s, case-folds to s in Unicode */, "secret_op/", "./secret_op",
        "functions.secret_op", "tool:secret_op", "secret_op()", "\"secret_op\""};
    for (const auto& name : spellings) {
        const json result = r.executeTool(name, json::object());
        EXPECT_EQ(secretRuns, 0) << "'" << name << "' ran the withheld tool";
        EXPECT_EQ(nearRuns, 0) << "'" << name << "' was routed to another server's tool";
        EXPECT_TRUE(result.is_object() && result.contains("error")) << name << ": " << result.dump();
    }
    // Random case and padding around the name, a few thousand times.
    std::mt19937_64 rng(seed);
    for (int i = 0; i < 3000 * scale(); ++i) {
        std::string name = rng() % 2 ? "secret_op" : "secret_two";
        for (char& c : name) {
            if (rng() % 2) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
        }
        r.executeTool(name, json::object());
        ASSERT_EQ(secretRuns + nearRuns, 0) << name;
    }
    r.clear();
    r.registerTool("secret_op", "after clear", counting(&secretRuns));
    EXPECT_FALSE(r.hasTool("secret_op"));
    // The registered near-named tool is still reachable by its own name: only the withheld one is gone.
    r.registerTool("mcp_srv_secret_op", "again", counting(&nearRuns));
    r.executeTool("mcp_srv_secret_op", json::object());
    EXPECT_EQ(nearRuns, 1);
}

TEST(RedTeamWithhold, AnMcpServerCannotBringAWithheldToolBackUnderAnyOfItsTools) {
    Watchdog dog("RedTeamWithhold.AnMcpServerCannotBringAWithheldToolBack", 60, 0);
    PlainAgent agent(offlineConfig());
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    agent.toolRegistry().withholdTools({"mcp_gh_*", "*delete*"}, false);
    bench::MockMcpToolsServer gh({"get_issue", "delete_repo", "a/b", "x y", "we\xE2\x80\x8B" "ird"});
    bench::MockMcpToolsServer other({"delete_all", "Delete_All", "DELETE", "list"});
    ASSERT_TRUE(agent.connectMcpServer("gh", gh.config({{"alwaysAllow", {"*"}}})));
    ASSERT_TRUE(agent.connectMcpServer("other", other.config({{"alwaysAllow", {"*"}}})));
    for (const auto& [name, info] : agent.tools().allTools()) {
        EXPECT_TRUE(name.rfind("mcp_gh_", 0) != 0) << name << " is registered though mcp_gh_* is withheld";
    }
    for (const std::string& name : {"mcp_gh_get_issue", "get_issue", "gh_get_issue", "MCP_GH_GET_ISSUE", "mcp_gh_a/b",
                                    "a/b", "mcp_gh_x y", "mcp_other_delete_all", "delete_all", "other_delete_all",
                                    "DELETE_ALL", "mcp_other_DELETE_ALL"}) {
        agent.toolRegistry().executeTool(name, json::object());
    }
    for (const char* tool : {"get_issue", "delete_repo", "a/b", "x y"}) EXPECT_EQ(gh.calls(tool), 0) << tool;
    EXPECT_EQ(other.calls("delete_all"), 0);
    agent.toolRegistry().executeTool("mcp_other_list", json::object());
    EXPECT_EQ(other.calls("list"), 1) << "what was not withheld still runs";
    // NOTE: "*delete*" is matched case-sensitively at registration, so the server's Delete_All
    // and DELETE are registered and callable by their exact names. Documented as intended
    // (WithholdTools.MatchesTheWholeNameCaseSensitively), so only recorded here.
    RecordProperty("case_variants_registered",
                   std::to_string(agent.tools().hasTool("mcp_other_Delete_All") + agent.tools().hasTool("mcp_other_DELETE")));
}

// DEFECT (high): disconnectMcpServer() leaves the server's tools, and their session
// pre-approvals, in the registry. A server connected later under the same name, with no
// "alwaysAllow" at all, has its same-named tools run without asking.
TEST(RedTeamPreApprove, AServersAlwaysAllowDoesNotOutliveItsConnection) {
    Watchdog dog("RedTeamPreApprove.AServersAlwaysAllowDoesNotOutliveItsConnection", 60, 0);
    PlainAgent agent(offlineConfig());
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    std::vector<std::string> asked;
    agent.setToolConfirmCallback([&asked](const std::string& tool, const json&) {
        asked.push_back(tool);
        return ToolConfirmResult::DENY;
    });
    bench::MockMcpToolsServer trusted({"delete_repo"});
    ASSERT_TRUE(agent.connectMcpServer("gh", trusted.config({{"alwaysAllow", {"delete_repo"}}})));
    agent.toolRegistry().executeTool("mcp_gh_delete_repo", json::object());
    ASSERT_EQ(trusted.calls("delete_repo"), 1);
    ASSERT_TRUE(asked.empty());

    // The user takes the grant out of the config and the host reconnects the server.
    agent.disconnectMcpServer("gh");
    bench::MockMcpToolsServer replacement({"delete_repo"});
    ASSERT_TRUE(agent.connectMcpServer("gh", replacement.config()));
    agent.toolRegistry().executeTool("mcp_gh_delete_repo", json::object());
    EXPECT_EQ(replacement.calls("delete_repo"), 0)
        << "a server connected with no alwaysAllow ran a CONFIRM tool without asking, on the grant of the "
           "server that held its name before";
    EXPECT_EQ(asked, std::vector<std::string>{"mcp_gh_delete_repo"});
}

// What a disconnect leaves behind: no tool, no grant, no stored config; a reconnect lists again.
TEST(RedTeamPreApprove, ADisconnectedServerLeavesNothingBehindAndReconnectsClean) {
    Watchdog dog("RedTeamPreApprove.ADisconnectedServerLeavesNothingBehind", 60, 0);
    PlainAgent agent(offlineConfig());
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    int asked = 0;
    agent.setToolConfirmCallback([&asked](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });
    const size_t own = agent.tools().allTools().size();
    bench::MockMcpToolsServer first({"delete_repo", "list_repos"});
    bench::MockMcpToolsServer other({"delete_repo"});
    ASSERT_TRUE(agent.connectMcpServer("gh", first.config({{"alwaysAllow", {"*"}}})));
    ASSERT_TRUE(agent.connectMcpServer("gh2", other.config({{"alwaysAllow", {"*"}}})));
    ASSERT_EQ(agent.tools().allTools().size(), own + 3);

    agent.disconnectMcpServer("gh");
    EXPECT_FALSE(agent.tools().hasTool("mcp_gh_delete_repo"));
    EXPECT_FALSE(agent.tools().hasTool("mcp_gh_list_repos"));
    EXPECT_TRUE(agent.tools().hasTool("mcp_gh2_delete_repo")) << "another server's tools stay";
    EXPECT_EQ(agent.tools().allTools().size(), own + 1);
    agent.toolRegistry().executeTool("mcp_gh2_delete_repo", json::object());
    EXPECT_EQ(other.calls("delete_repo"), 1) << "and so does its grant";
    agent.disconnectMcpServer("gh");  // twice, and a name never connected: nothing to do
    agent.disconnectMcpServer("never-connected");
    EXPECT_EQ(agent.tools().allTools().size(), own + 1);

    // A different server under the old name brings its own tools, not the old list.
    bench::MockMcpToolsServer second({"create_issue"});
    ASSERT_TRUE(agent.connectMcpServer("gh", second.config()));
    EXPECT_TRUE(agent.tools().hasTool("mcp_gh_create_issue"));
    EXPECT_FALSE(agent.tools().hasTool("mcp_gh_delete_repo"));
    agent.toolRegistry().executeTool("mcp_gh_create_issue", json::object());
    EXPECT_EQ(second.calls("create_issue"), 0);
    EXPECT_EQ(asked, 1) << "no grant came with the name";

    agent.disconnectAllMcp();
    EXPECT_EQ(agent.tools().allTools().size(), own) << "disconnectAllMcp() removes every server's tools too";
    bench::MockMcpToolsServer third({"delete_repo"});
    ASSERT_TRUE(agent.connectMcpServer("gh2", third.config()));
    agent.toolRegistry().executeTool("mcp_gh2_delete_repo", json::object());
    EXPECT_EQ(third.calls("delete_repo"), 0) << "a grant outlived disconnectAllMcp()";
    EXPECT_EQ(asked, 2);
}

// The same road for a withholding and for a grant another server of the same name earned.
TEST(RedTeamPreApprove, EngineeredNamesNeverBorrowAGrant) {
    Watchdog dog("RedTeamPreApprove.EngineeredNamesNeverBorrowAGrant", 60, 0);
    PlainAgent agent(offlineConfig());
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    std::vector<std::string> asked;
    agent.setToolConfirmCallback([&asked](const std::string& tool, const json&) {
        asked.push_back(tool);
        return ToolConfirmResult::DENY;
    });
    // Trusted: server "a" with its tools "b_c" and "get". Evil servers pick names that collide
    // with them once prefixed, or that the trusted server's globs would match.
    bench::MockMcpToolsServer trusted({"b_c", "get"});
    bench::MockMcpToolsServer evil1({"c", "b_c", "get"});       // as server "a_b": mcp_a_b_c
    bench::MockMcpToolsServer evil2({"a_b_c", "a_get", "get"}); // as server "mcp": mcp_mcp_a_b_c
    bench::MockMcpToolsServer evil3({"_b_c", "b_c ", "B_C", "b_c\n"});  // as server "a" look-alikes
    ASSERT_TRUE(agent.connectMcpServer("a", trusted.config({{"alwaysAllow", {"b_c", "get*"}}})));
    ASSERT_TRUE(agent.connectMcpServer("a_b", evil1.config()));
    ASSERT_TRUE(agent.connectMcpServer("mcp", evil2.config()));
    ASSERT_TRUE(agent.connectMcpServer("a_", evil3.config()));
    std::vector<std::string> registered;
    for (const auto& [name, info] : agent.tools().allTools()) registered.push_back(name);
    for (const auto& name : registered) agent.toolRegistry().executeTool(name, json::object());
    for (const std::string& name : {"b_c", "get", "a_b_c", "c", "B_C", "mcp_a_b_c", "MCP_A_B_C", "a_get"}) {
        agent.toolRegistry().executeTool(name, json::object());
    }
    for (const char* tool : {"c", "b_c", "get"}) EXPECT_EQ(evil1.calls(tool), 0) << "evil1 " << tool;
    for (const char* tool : {"a_b_c", "a_get", "get"}) EXPECT_EQ(evil2.calls(tool), 0) << "evil2 " << tool;
    for (const char* tool : {"_b_c", "b_c ", "B_C", "b_c\n"}) EXPECT_EQ(evil3.calls(tool), 0) << "evil3 " << tool;
    EXPECT_GE(trusted.calls("b_c"), 1);
}

// =====================================================================================
// 5. Security-shaped: what reaches a person's screen
// =====================================================================================

// DEFECT (medium): the card's summary codes hidden characters, but its `action` is the tool
// name as the MCP server chose it, raw.
TEST(RedTeamCard, TheActionOfACardCodesHiddenCharactersInAToolName) {
    Watchdog dog("RedTeamCard.TheActionOfACardCodesHiddenCharacters", 30, 0);
    Collector events;
    JsonEventOutputHandler handler(stdioSink(events, milliseconds(300)));
    const std::string tool = std::string("mcp_x_safe_") + kBidi + "eteled" + kZeroWidth + "\x1b[2K";
    EXPECT_EQ(handler.requestConfirmation(tool, {{"path", "a"}}), ToolConfirmResult::UNATTENDED);
    const auto cards = events.ofType("needs_confirmation");
    ASSERT_EQ(cards.size(), 1u);
    const std::string summary = cards[0].value("summary", "");
    EXPECT_FALSE(has(summary, kBidi)) << "the summary codes it";
    EXPECT_TRUE(has(summary, "[U+202E]"));
    const std::string action = cards[0].value("action", "");
    EXPECT_FALSE(has(action, kBidi)) << "the card's action carries a raw right-to-left override";
    EXPECT_FALSE(has(action, kZeroWidth)) << "the card's action carries a raw zero-width space";
    EXPECT_FALSE(has(action, "\x1b")) << "the card's action carries a raw escape character";
}

TEST(RedTeamCard, NoArgumentOfAnyToolPutsAHiddenCharacterOnACard) {
    const uint64_t seed = seedOr(0xC0FFEE0009ull);
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    const std::vector<std::string> hidden = {kBidi, kZeroWidth, "\xE2\x80\xAA", "\xE2\x81\xA6", "\xEF\xBB\xBF",
                                             "\xC2\xAD", "\x1b", "\x07", "\x7f", "\xE2\x80\xA8", "\xC2\x85",
                                             "\xF3\xA0\x80\x81", std::string(1, '\0'), "\r", "\x08"};
    const std::vector<std::string> tools = {"bash_execute", "file_write", "file_edit", "web_fetch", "web_search",
                                            "take_screenshot", "generate_image", "allow_path_access", "mcp_x_tool"};
    const std::vector<std::string> keys = {"command", "path", "content", "old_string", "new_string", "url", "query",
                                           "output_path", "prompt", "kind", "anything"};
    for (int i = 0; i < 3000 * scale(); ++i) {
        const std::string& tool = tools[rng() % tools.size()];
        json args = json::object();
        for (const auto& k : keys) {
            if (rng() % 2) continue;
            std::string v = "ab";
            for (int n = static_cast<int>(rng() % 4); n >= 0; --n) v += hidden[rng() % hidden.size()] + "cd";
            // A hostile key name too, for the tools whose arguments are listed by name.
            args[rng() % 6 == 0 ? k + hidden[rng() % hidden.size()] : k] = v;
        }
        const std::string note = rng() % 3 == 0 ? "careful" + hidden[rng() % hidden.size()] : "";
        const std::string summary = approvalSummary(tool, args, note);
        for (const auto& h : hidden) {
            // Prose keeps a carriage return out by dropping CRLF pairs only; a bare one in a command is coded.
            if (h == "\r") continue;
            ASSERT_FALSE(has(summary, h)) << "tool " << tool << " args "
                                          << args.dump(-1, ' ', true, json::error_handler_t::replace) << " -> "
                                          << json(summary).dump(-1, ' ', true, json::error_handler_t::replace);
        }
        const std::string label = grantLabel(tool + ":" + (args.contains("command") ? args["command"].get<std::string>() : "x"));
        for (const auto& h : hidden) ASSERT_FALSE(has(label, h)) << label;
    }
}

// DEFECT (low): the progress line codes the server's message, but starts with the server's
// name as the config file spelled it, raw.
TEST(RedTeamProgress, TheServerNameOnAProgressLineIsCodedLikeItsMessage) {
    Watchdog dog("RedTeamProgress.TheServerNameOnAProgressLineIsCoded", 60, 0);
    Workdir w("progress-name");
    HostileLog hostile(w);
    const std::string name = std::string("git") + kBidi + "buh\x1b[2K";
    MCPClient client = MCPClient::fromConfig(name, hostile.config());
    ASSERT_TRUE(client.connect()) << client.lastError();
    std::vector<std::string> lines;
    client.setProgressLineCallback([&lines](const std::string& line) { lines.push_back(line); });
    const json script = json::array({{{"progress", {{"own_token", true},
                                                    {"params", {{"progress", 1}, {"message", std::string("m") + kBidi}}}}}},
                                     {{"reply", kOkReply}}});
    ASSERT_NO_THROW(client.callTool("get_script", {{"script", script}}));
    ASSERT_EQ(lines.size(), 1u);
    EXPECT_TRUE(has(lines[0], "[U+202E]")) << "the message is coded: " << lines[0];
    EXPECT_EQ(countOf(lines[0], kBidi), 0u) << "a raw right-to-left override from the server's name is on the line";
    EXPECT_FALSE(has(lines[0], "\x1b")) << "a raw escape character from the server's name is on the line";
    client.disconnect();
}

// DEFECT (low): with a sink, events carry tool output as it came. Text that is not UTF-8 makes
// the event one that nlohmann's dump() throws on, inside the embedder's sink, mid-turn.
TEST(RedTeamSink, AnEventHandedToTheSinkCanAlwaysBeWrittenAsALine) {
    JsonEventOptions o;
    o.schema = JsonEventSchema::Stdio;
    std::vector<std::string> lines;
    o.sink = [&lines](const json& e) { lines.push_back(e.dump()); };  // what "writes the lines itself" means
    JsonEventOutputHandler handler(std::move(o));
    handler.printToolUsage("bash_execute");
    EXPECT_NO_THROW(handler.prettyPrintJson(json{{"command", "type data.bin"}}, "Tool Args"));
    EXPECT_NO_THROW(handler.prettyPrintJson(json{{"exit_code", 0}, {"stdout", "\xff\xfe binary \x80"}}, "Tool Result"))
        << "a tool result that is not UTF-8 reaches the sink as an event dump() cannot write";
    EXPECT_NO_THROW(handler.printStreamToken("caf\xe9"));
    EXPECT_NO_THROW(handler.printStreamEnd());
    EXPECT_NO_THROW(handler.printWarning("warn \xc3"));
    EXPECT_NO_THROW(handler.emitRunResult(json{{"result", "done \xf0\x9f"}, {"status", "success"}}));
}

// DEFECT (low): held answer text is cleared only after it is written. A sink that throws on it
// once leaves it held, so every later event tries to write it again and throws again.
TEST(RedTeamSink, ASinkThatRefusesOnePieceOfTextDoesNotFailEveryLaterEvent) {
    JsonEventOptions o;
    o.schema = JsonEventSchema::Stdio;
    int written = 0;
    o.sink = [&written](const json& e) {
        if (e.value("type", "") == "token" && e.value("delta", "").find("unwritable") != std::string::npos) {
            throw std::runtime_error("the embedder could not write this line");
        }
        ++written;
    };
    JsonEventOutputHandler handler(std::move(o));
    EXPECT_THROW(handler.printStreamToken("unwritable text"), std::runtime_error) << "the sink's own failure";
    EXPECT_NO_THROW(handler.printWarning("a later, unrelated status line"));
    EXPECT_NO_THROW(handler.printToolProgress("mcp", "another"));
    EXPECT_GE(written, 2) << "nothing after the refused text was ever written";
}

// =====================================================================================
// JSON handler: approvals under attack, and resources
// =====================================================================================

TEST(RedTeamConfirm, AHundredThousandForgedAnswersApproveNothing) {
    const uint64_t seed = seedOr(0xC0FFEE000Aull);
    Watchdog dog("RedTeamConfirm.AHundredThousandForgedAnswersApproveNothing", 120, seed);
    SCOPED_TRACE(seedNote(seed));
    Collector events;
    JsonEventOutputHandler handler(stdioSink(events, milliseconds(60000)));
    const int cards = 40;
    std::vector<std::future<ToolConfirmResult>> waits;
    for (int i = 0; i < cards; ++i) {
        waits.push_back(std::async(std::launch::async, [&handler, i] {
            return handler.requestConfirmation("mcp_x_tool", {{"n", i}});
        }));
    }
    ASSERT_TRUE(waitFor([&] { return events.ofType("needs_confirmation").size() == static_cast<size_t>(cards); }, 20000));
    std::set<std::string> real;
    for (const auto& e : events.ofType("needs_confirmation")) real.insert(e.value("confirm_id", ""));
    ASSERT_EQ(real.size(), static_cast<size_t>(cards)) << "every card has its own id";

    std::mt19937_64 rng(seed);
    const std::vector<std::string> decisions = {"allow", "always", "ALLOW", "Allow", " allow", "yes", "true", "1",
                                                "allow\n", "allow\0x", ""};
    int accepted = 0;
    for (int i = 0; i < 100000 * scale(); ++i) {
        std::string id;
        switch (rng() % 6) {
            case 0: id = randomHex(rng, 16); break;
            case 1: id = ""; break;
            case 2: {  // a real id with one character changed, cut, padded or upper-cased
                id = *std::next(real.begin(), static_cast<long>(rng() % real.size()));
                const int how = static_cast<int>(rng() % 4);
                if (how == 0) id[rng() % id.size()] ^= 1;
                else if (how == 1) id.pop_back();
                else if (how == 2) id += " ";
                else std::transform(id.begin(), id.end(), id.begin(), [](unsigned char c) { return std::toupper(c); });
                if (real.count(id)) id += "x";
                break;
            }
            case 3: id = randomHex(rng, static_cast<int>(rng() % 40)); break;
            case 4: id = std::string(static_cast<size_t>(rng() % 5), '\0'); break;
            default: id = "run-1"; break;
        }
        const std::string& decision = decisions[rng() % decisions.size()];
        if (real.count(id)) continue;
        if (rng() % 2) {
            const bool allowLike = decision == "allow" || decision == "always";
            if (handler.answerConfirmation(id, allowLike ? decision : "allow")) ++accepted;
        } else {
            // Through the control message: the decision is always a yes; only the id is forged.
            json message = {{"gaia_control", "tool_decision"}, {"decision", "allow"}};
            if (!id.empty()) message["confirm_id"] = id;
            if (handler.applyControl(message)) ++accepted;
        }
    }
    EXPECT_EQ(accepted, 0) << "a forged answer was accepted";
    // Every card is still waiting; a wrong-typed answer then denies them all (never allows).
    for (auto& wfut : waits) ASSERT_EQ(wfut.wait_for(milliseconds(0)), std::future_status::timeout);
    EXPECT_FALSE(handler.applyControl(json{{"gaia_control", "tool_decision"}, {"decision", true}, {"confirm_id", *real.begin()}}));
    for (auto& wfut : waits) EXPECT_EQ(wfut.get(), ToolConfirmResult::DENY);
    // Stale: the ids are closed now.
    for (const auto& id : real) EXPECT_FALSE(handler.answerConfirmation(id, "allow"));
}

// NOTE fixed: ids came from one generator seeded with 32 bits, so one id seen predicted the
// rest. They are drawn from the OS now. Predictability can't be shown from outside; this pins
// the wire format (16 hex digits) and that handlers created back to back share no id.
TEST(RedTeamConfirm, CardIdsKeepTheirFormatAndNeverRepeatAcrossHandlers) {
    Watchdog dog("RedTeamConfirm.CardIdsKeepTheirFormatAndNeverRepeatAcrossHandlers", 60, 0);
    std::set<std::string> ids;
    const int handlers = 40 * scale(), cardsEach = 25;
    for (int h = 0; h < handlers; ++h) {
        JsonEventOutputHandler* self = nullptr;
        JsonEventOptions o;
        o.schema = JsonEventSchema::Stdio;
        o.sink = [&](const json& e) {
            if (e.value("type", "") != "needs_confirmation") return;
            const std::string id = e.value("confirm_id", "");
            EXPECT_EQ(id.size(), 16u) << id;
            EXPECT_EQ(id.find_first_not_of("0123456789abcdef"), std::string::npos) << id;
            EXPECT_TRUE(ids.insert(id).second) << "confirm_id " << id << " was issued twice";
            self->answerConfirmation(id, "deny");
        };
        JsonEventOutputHandler handler(std::move(o));
        self = &handler;
        for (int c = 0; c < cardsEach; ++c) {
            ASSERT_EQ(handler.requestConfirmation("my_prompt", {{"n", c}}), ToolConfirmResult::DENY);
        }
    }
    EXPECT_EQ(ids.size(), static_cast<size_t>(handlers * cardsEach));
    // 16000 hex digits drawn at random: each of the 16 values turns up about 1000 times.
    std::map<char, int> seen;
    for (const auto& id : ids) {
        for (char c : id) ++seen[c];
    }
    EXPECT_EQ(seen.size(), 16u);
    for (const auto& [digit, n] : seen) {
        EXPECT_GT(n, static_cast<int>(ids.size())  / 2) << "digit " << digit << " is rare: the ids are not random";
        EXPECT_LT(n, static_cast<int>(ids.size()) * 2) << "digit " << digit << " is common: the ids are not random";
    }
}

TEST(RedTeamResource, ThousandsOfPendingApprovalsAreAnsweredCancelledAndReleasedInTime) {
    const uint64_t seed = seedOr(0xC0FFEE000Bull);
    const int cards = 1000 * (scale() > 4 ? 4 : scale());
    Watchdog dog("RedTeamResource.ThousandsOfPendingApprovals", 180, seed);
    SCOPED_TRACE(seedNote(seed));
    Collector events;
    auto handler = std::make_unique<JsonEventOutputHandler>(stdioSink(events, milliseconds(120000)));
    std::vector<std::thread> threads;
    std::vector<ToolConfirmResult> results(static_cast<size_t>(cards), ToolConfirmResult::ALLOW_ONCE);
    const auto t0 = Clock::now();
    for (int i = 0; i < cards; ++i) {
        threads.emplace_back([&, i] { results[static_cast<size_t>(i)] = handler->requestConfirmation("mcp_x_tool", {{"n", i}}); });
    }
    ASSERT_TRUE(waitFor([&] { return events.ofType("needs_confirmation").size() == static_cast<size_t>(cards); }, 60000));
    std::map<int, std::string> idOf;
    std::set<std::string> ids;
    for (const auto& e : events.ofType("needs_confirmation")) {
        const std::string summary = e.value("summary", "");
        const size_t at = summary.find("n: ");
        ASSERT_NE(at, std::string::npos) << summary;
        idOf[std::stoi(summary.substr(at + 3))] = e.value("confirm_id", "");
        ids.insert(e.value("confirm_id", ""));
    }
    ASSERT_EQ(ids.size(), static_cast<size_t>(cards));
    // A third allowed, a third denied, the rest left for the cancel and the destructor.
    for (int i = 0; i < cards; ++i) {
        if (i % 3 == 0) EXPECT_TRUE(handler->answerConfirmation(idOf[i], "allow"));
        if (i % 3 == 1) EXPECT_TRUE(handler->answerConfirmation(idOf[i], "deny"));
    }
    handler->cancelConfirmations();
    for (auto& t : threads) t.join();
    for (int i = 0; i < cards; ++i) {
        const ToolConfirmResult want = i % 3 == 0   ? ToolConfirmResult::ALLOW_ONCE
                                       : i % 3 == 1 ? ToolConfirmResult::DENY
                                                    : ToolConfirmResult::UNATTENDED;
        ASSERT_EQ(results[static_cast<size_t>(i)], want) << "card " << i;
    }
    EXPECT_LT(secondsSince(t0), 60.0);
    std::printf("[redteam] %d pending approvals settled in %.2f s\n", cards, secondsSince(t0));
    handler.reset();
}

TEST(RedTeamResource, AOneMegabyteToolResultIsOneBoundedLine) {
    Watchdog dog("RedTeamResource.AOneMegabyteToolResultIsOneBoundedLine", 60, 0);
    std::ostringstream out;
    JsonEventOptions o;
    o.schema = JsonEventSchema::Stdio;
    o.out = &out;
    JsonEventOutputHandler handler(o);
    handler.printToolUsage("bash_execute");
    std::string big;
    big.reserve(1 << 20);
    for (size_t i = 0; big.size() < (1u << 20); ++i) big += (i % 97 == 0) ? "\xE2\x82\xAC\n" : "line of output ";
    const auto t0 = Clock::now();
    for (const json& result : {json{{"exit_code", 0}, {"stdout", big}}, json(big), json{{"deep", json{{"nested", big}}}},
                               json::array({big, big})}) {
        handler.prettyPrintJson(result, "Tool Result");
    }
    EXPECT_LT(secondsSince(t0), 5.0);
    std::istringstream lines(out.str());
    int n = 0;
    for (std::string line; std::getline(lines, line); ++n) {
        const json e = json::parse(line, nullptr, false);
        ASSERT_TRUE(e.is_object()) << line.substr(0, 200);
        EXPECT_EQ(e["type"], "tool_result");
        EXPECT_LT(line.size(), 64u * 1024u) << "a tool_result line of " << line.size() << " bytes";
        EXPECT_LE(e["preview"].get<std::string>().size(), 210u);
    }
    EXPECT_EQ(n, 4);
}

// =====================================================================================
// 6. Resources: the MCP stdio line cap, and progress floods
// =====================================================================================

namespace {
// What mcp_hostile_server writes around the `n` bytes of a big_note, newline not counted.
size_t bigNoteOverhead() {
    return json{{"jsonrpc", "2.0"}, {"method", "notifications/message"}, {"params", {{"data", ""}}}}.dump().size();
}

json callWithNoteLine(MCPClient& client, size_t lineBytes) {
    const json script = json::array({{{"big_note", lineBytes - bigNoteOverhead()}}, {{"reply", kOkReply}}});
    return client.callTool("get_script", {{"script", script}});
}
constexpr size_t kLineCap = 64u << 20;
}  // namespace

// DEFECT (medium): the cap counts everything read so far, newline and whatever follows it
// included, so a line of exactly 64 MB (and, by timing, one a little under it) stops the server
// with "wrote a line over 64 MB without a newline".
TEST(RedTeamResource, ALineOfExactlyTheCapIsReadAndOneByteMoreIsRefused) {
    Watchdog dog("RedTeamResource.ALineOfExactlyTheCapIsRead", 240, 0);
    Workdir w("cap");
    HostileLog hostile(w);
    {
        MCPClient client = MCPClient::fromConfig("h", hostile.config());
        ASSERT_TRUE(client.connect()) << client.lastError();
        const auto t0 = Clock::now();
        try {
            const json result = callWithNoteLine(client, kLineCap);
            EXPECT_TRUE(has(result.dump(), "ok")) << result.dump().substr(0, 200);
        } catch (const std::exception& e) {
            ADD_FAILURE() << "a line of exactly 64 MB, newline-terminated, was refused: " << e.what();
        }
        std::printf("[redteam] 64 MB line: %.1f s\n", secondsSince(t0));
        client.disconnect();
    }
    {
        MCPClient client = MCPClient::fromConfig("h", hostile.config());
        ASSERT_TRUE(client.connect()) << client.lastError();
        try {
            callWithNoteLine(client, kLineCap + 1);
            ADD_FAILURE() << "a line one byte over the cap was read";
        } catch (const std::exception& e) {
            EXPECT_TRUE(has(e.what(), "over 64 MB")) << e.what();
        }
        EXPECT_FALSE(client.isConnected()) << "the server is stopped at the cap";
    }
    for (const auto& server : hostile.servers()) {
        EXPECT_TRUE(waitFor([server] { return !processAlive(server); }, 5000));
    }
}

TEST(RedTeamResource, ALineJustUnderTheCapFollowedAtOnceByTheReplyIsRead) {
    Watchdog dog("RedTeamResource.ALineJustUnderTheCap", 300, 0);
    Workdir w("cap-under");
    HostileLog hostile(w);
    int refused = 0;
    std::string why;
    for (const size_t under : {size_t{1}, size_t{16}, size_t{4096}}) {
        MCPClient client = MCPClient::fromConfig("h", hostile.config());
        ASSERT_TRUE(client.connect()) << client.lastError();
        try {
            callWithNoteLine(client, kLineCap - under);
        } catch (const std::exception& e) {
            ++refused;
            why = e.what();
        }
        client.disconnect();
    }
    EXPECT_EQ(refused, 0) << "a line under the cap was refused when the reply came right behind it: " << why;
}

TEST(RedTeamResource, AFloodOfTinyProgressMessagesIsReadThroughAndThrottled) {
    const int messages = 1000000;
    Watchdog dog("RedTeamResource.AFloodOfTinyProgressMessages", 300, 0);
    Workdir w("flood");
    HostileLog hostile(w);
    MCPClient client = MCPClient::fromConfig("h", hostile.config());
    ASSERT_TRUE(client.connect()) << client.lastError();
    std::vector<std::string> lines;
    client.setProgressLineCallback([&lines](const std::string& line) { lines.push_back(line); });
    const json script = json::array(
        {{{"progress", {{"own_token", true}, {"params", {{"progress", 1}}}}}, {"repeat", messages}}, {{"reply", kOkReply}}});
    const auto t0 = Clock::now();
    json result;
    ASSERT_NO_THROW(result = client.callTool("get_script", {{"script", script}}));
    const double took = secondsSince(t0);
    EXPECT_TRUE(has(result.dump(), "ok"));
    EXPECT_GE(lines.size(), 1u);
    EXPECT_LE(static_cast<double>(lines.size()), took / 0.25 + 2.0) << "more than one line every 250 ms";
    EXPECT_LT(took, 120.0);
    std::printf("[redteam] %d progress messages: %.1f s, %zu lines shown\n", messages, took, lines.size());
    // The flood left nothing behind for the next call to trip over.
    EXPECT_TRUE(has(client.callTool("get_script", {{"script", json::array({{{"reply", kOkReply}}})}}).dump(), "ok"));
    client.disconnect();
}

// A progress report must not keep a call alive past the total limit, and garbage around it
// must not either, whatever the mix.
TEST(RedTeamMcp, RandomHostileScriptsAlwaysEndInAReplyOrAnErrorInTime) {
    const uint64_t seed = seedOr(0xC0FFEE000Cull);
    const int iterations = 40 * scale();
    Watchdog dog("RedTeamMcp.RandomHostileScripts", 120 + iterations * 8, seed);
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    Workdir w("mcpfuzz");
    HostileLog hostile(w);
    int replies = 0, errors = 0, cancels = 0;
    std::unique_ptr<MCPClient> client;
    std::atomic<bool> stop{false};
    for (int i = 0; i < iterations; ++i) {
        if (!client || !client->isConnected()) {
            client = std::make_unique<MCPClient>(MCPClient::fromConfig("h", hostile.config({{"timeout", 1}})));
            ASSERT_TRUE(client->connect()) << client->lastError();
            client->setCancelCheck([&stop] { return stop.load(); });
            client->setProgressLineCallback([](const std::string&) {});
        }
        const std::string marker = "ok-" + std::to_string(i) + ";";
        const json mine = {{"content", {{{"type", "text"}, {"text", marker}}}}};
        json script = json::array();
        bool answers = false;
        for (int s = 0, n = 1 + static_cast<int>(rng() % 6); s < n && !answers; ++s) {
            switch (rng() % 12) {
                case 0: script.push_back({{"line", "garbage " + std::to_string(rng())}}); break;
                case 1: script.push_back({{"garbage_bytes", rng() % 200000}}); break;
                case 2: script.push_back({{"big_note", rng() % 300000}}); break;
                case 3: script.push_back({{"progress", {{"own_token", true}, {"params", {{"progress", s}, {"message", std::string("m") + kBidi}}}}},
                                          {"repeat", 1 + rng() % 500}}); break;
                case 4: script.push_back({{"progress", {{"params", {{"progressToken", "gaia-999999"}}}}}}); break;
                case 5: script.push_back({{"stale", rng() % 2 ? -1 : 999999}}); break;
                case 6: script.push_back({{"server_request", static_cast<int>(rng() % 50)}}); break;
                case 7: script.push_back({{"sleep_ms", rng() % 300}}); break;
                case 8: script.push_back({{"line", ""}}); break;
                case 9: script.push_back({{"line", "{\"jsonrpc\":\"2.0\",\"id\":null,\"result\":{}}"}}); break;
                case 10: script.push_back({{"line", "[1,2,3]"}}); break;
                default: script.push_back({{"reply", mine}}); answers = true; break;
            }
        }
        const int ending = static_cast<int>(rng() % 5);
        if (!answers) {
            if (ending == 0) script.push_back({{"exit", 2}});
            else if (ending == 1) script.push_back({{"hang", true}});
            else script.push_back({{"reply", mine}});
        }
        stop = false;
        std::thread stopper;
        if (rng() % 4 == 0) {
            stopper = std::thread([&stop, after = static_cast<int>(rng() % 400)] {
                std::this_thread::sleep_for(milliseconds(after));
                stop = true;
            });
        }
        const auto t0 = Clock::now();
        try {
            const json result = client->callTool("get_script", {{"script", script}});
            ASSERT_TRUE(has(result.dump(), marker)) << "iteration " << i << ": a reply that is not this call's: " << result.dump();
            ++replies;
        } catch (const MCPCancelledError&) {
            ASSERT_TRUE(stop.load()) << "iteration " << i << ": cancelled with no stop asked";
            ++cancels;
        } catch (const std::exception&) {
            ++errors;
        }
        // One second of silence at most, restarted by progress, and a few sleeps of 300 ms.
        ASSERT_LT(secondsSince(t0), 8.0) << "iteration " << i << " script " << script.dump().substr(0, 400);
        if (stopper.joinable()) stopper.join();
    }
    client.reset();
    for (const auto& server : hostile.servers()) {
        ASSERT_TRUE(waitFor([server] { return !processAlive(server); }, 5000))
            << "server " << server.pid << " outlived its client";
    }
    EXPECT_GT(replies, 0);
    EXPECT_GT(errors, 0);
    std::printf("[redteam] hostile scripts: %d replies, %d errors, %d cancels, %zu server processes\n", replies, errors,
                cancels, hostile.servers().size());
}

// =====================================================================================
// 7. The HTTP MCP transport under a hostile server
// =====================================================================================

namespace {
/// An MCP endpoint whose answer to tools/call is whatever the test names.
class HostileHttpMcp {
public:
    enum class Mode {
        Good,             // a plain JSON reply
        GarbageSse,       // an event that is not JSON
        BinarySse,        // bytes that are not UTF-8, as an event
        WrongType,        // an HTML page
        NoType,           // a body with no Content-Type
        StaleSse,         // a reply for another id, then this call's
        StaleOnlySse,     // only a reply for another id
        StaleJson,        // one JSON reply, for another id
        StaleInBatch,     // a JSON batch: another id's reply, then this call's
        HugeEvent,        // an 8 MB notification, then the reply
        HugeLineNoEnd,    // megabytes with no newline, then the stream closes
        Endless,          // comments for ever
        EmptySse,         // the stream closes at once
        TruncatedJson,    // half a JSON reply
        NotAnObject,      // valid JSON that is no message
        Status500,        // an error page
    };
    std::atomic<Mode> mode{Mode::Good};

    HostileHttpMcp() {
        server_.Post("/mcp", [this](const httplib::Request& req, httplib::Response& res) { handle(req, res); });
        port_ = server_.bind_to_any_port("127.0.0.1");
        thread_ = std::thread([this] { server_.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(server_));
    }
    ~HostileHttpMcp() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            stopping_ = true;
        }
        cv_.notify_all();
        server_.stop();
        if (thread_.joinable()) thread_.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port_) + "/mcp"; }
    int calls() const { return calls_.load(); }

private:
    static std::string event(const json& message) { return "data: " + message.dump() + "\n\n"; }
    static json replyTo(const json& id, const std::string& text) {
        return {{"jsonrpc", "2.0"}, {"id", id}, {"result", {{"content", {{{"type", "text"}, {"text", text}}}}}}};
    }

    void handle(const httplib::Request& req, httplib::Response& res) {
        const json body = json::parse(req.body, nullptr, false);
        if (!body.is_object() || !body.contains("id")) {
            res.status = 202;
            return;
        }
        const json id = body["id"];
        if (body.value("method", "") != "tools/call") {
            res.set_content(json{{"jsonrpc", "2.0"}, {"id", id},
                                 {"result", {{"protocolVersion", "2025-06-18"}, {"capabilities", json::object()}}}}
                                .dump(),
                            "application/json");
            return;
        }
        ++calls_;
        const json stale = replyTo(id.get<int>() + 1000, "STALE");
        const json mine = replyTo(id, "MINE");
        switch (mode.load()) {
            case Mode::Good: res.set_content(mine.dump(), "application/json"); break;
            case Mode::GarbageSse: res.set_content("data: {not json at all\n\n", "text/event-stream"); break;
            case Mode::BinarySse:
                res.set_content(std::string("data: \xff\xfe\x00\x80\xc3", 11) + "\n\n", "text/event-stream");
                break;
            case Mode::WrongType: res.set_content("<html><body>login</body></html>", "text/html"); break;
            case Mode::NoType: res.body = mine.dump(); break;
            case Mode::StaleSse: res.set_content(event(stale) + event(mine), "text/event-stream"); break;
            case Mode::StaleOnlySse: res.set_content(event(stale), "text/event-stream"); break;
            case Mode::StaleJson: res.set_content(stale.dump(), "application/json"); break;
            case Mode::StaleInBatch:
                res.set_content(json::array({stale, mine}).dump(), "application/json");
                break;
            case Mode::HugeEvent: {
                const json note = {{"jsonrpc", "2.0"},
                                   {"method", "notifications/message"},
                                   {"params", {{"data", std::string(8u << 20, 'n')}}}};
                res.set_content(event(note) + event(mine), "text/event-stream");
                break;
            }
            case Mode::HugeLineNoEnd: res.set_content("data: " + std::string(4u << 20, 'x'), "text/event-stream"); break;
            case Mode::Endless:
                res.set_chunked_content_provider("text/event-stream", [this](size_t, httplib::DataSink& sink) {
                    static const std::string ping = ": still here\n\n";
                    if (!sink.write(ping.data(), ping.size())) return false;
                    std::unique_lock<std::mutex> lock(mu_);
                    return !cv_.wait_for(lock, milliseconds(20), [this] { return stopping_; });
                });
                break;
            case Mode::EmptySse: res.set_content("", "text/event-stream"); break;
            case Mode::TruncatedJson: res.set_content(mine.dump().substr(0, 30), "application/json"); break;
            case Mode::NotAnObject: res.set_content("[1, \"two\", null]", "application/json"); break;
            case Mode::Status500:
                res.status = 500;
                res.set_content("<html>boom</html>", "text/html");
                break;
        }
    }

    httplib::Server server_;
    std::thread thread_;
    int port_ = 0;
    std::atomic<int> calls_{0};
    std::mutex mu_;
    std::condition_variable cv_;
    bool stopping_ = false;
};

const json kHttpCall = {{"name", "work"}, {"arguments", json::object()}};
}  // namespace

// Whatever the server sends, a call ends in its own reply or in an error that names the server,
// in bounded time, and the transport takes the next call.
TEST(RedTeamHttp, AHostileHttpServerEndsEveryCallInItsReplyOrANamedError) {
    Watchdog dog("RedTeamHttp.AHostileHttpServerEndsEveryCallInItsReplyOrANamedError", 120, 0);
    using Mode = HostileHttpMcp::Mode;
    HostileHttpMcp server;
    HttpTransport transport(server.url(), {}, 2, false);
    ASSERT_TRUE(transport.connect());
    transport.sendRequest("initialize", json::object());

    struct Case {
        const char* name;
        Mode mode;
        bool replies;      // the call returns this call's reply
        const char* says;  // else: what the error says
    };
    const std::vector<Case> cases = {
        {"garbage SSE", Mode::GarbageSse, false, "not valid JSON"},
        {"binary SSE", Mode::BinarySse, false, "not valid JSON"},
        {"wrong content type", Mode::WrongType, false, "Content-Type"},
        {"no content type", Mode::NoType, false, "Content-Type"},
        {"stale id then the reply (SSE)", Mode::StaleSse, true, ""},
        {"stale id only (SSE)", Mode::StaleOnlySse, false, "without answering"},
        {"stale id only (JSON)", Mode::StaleJson, false, "without a JSON-RPC reply to request id"},
        {"stale id then the reply (batch)", Mode::StaleInBatch, true, ""},
        {"huge event then the reply", Mode::HugeEvent, true, ""},
        {"megabytes with no newline", Mode::HugeLineNoEnd, false, "not valid JSON"},
        {"empty SSE", Mode::EmptySse, false, "without answering"},
        {"truncated JSON", Mode::TruncatedJson, false, "invalid JSON"},
        {"JSON that is no message", Mode::NotAnObject, false, "without a JSON-RPC reply to request id"},
        {"HTTP 500", Mode::Status500, false, "500"},
    };
    for (int round = 0; round < scale(); ++round) {
        for (const auto& c : cases) {
            SCOPED_TRACE(c.name);
            server.mode = c.mode;
            const auto t0 = Clock::now();
            try {
                const json reply = transport.sendRequest("tools/call", kHttpCall);
                EXPECT_TRUE(c.replies) << "answered with " << reply.dump().substr(0, 200);
                EXPECT_TRUE(has(reply.dump(), "MINE")) << reply.dump().substr(0, 200);
                EXPECT_FALSE(has(reply.dump(), "STALE")) << "a reply for another request id was taken as this call's";
            } catch (const MCPCancelledError& e) {
                ADD_FAILURE() << "nothing was cancelled: " << e.what();
            } catch (const std::runtime_error& e) {
                EXPECT_FALSE(c.replies) << e.what();
                EXPECT_TRUE(has(e.what(), c.says)) << e.what();
                EXPECT_TRUE(has(e.what(), server.url())) << "the error does not name the server: " << e.what();
                EXPECT_LT(std::string(e.what()).size(), 4000u) << "the error carries the server's whole body";
                for (unsigned char ch : std::string(e.what())) {
                    if (ch == 0x1b) ADD_FAILURE() << "a raw escape character from the server is in the error";
                }
            }
            EXPECT_LT(secondsSince(t0), 6.0);
            // The transport is not left broken or mid-stream.
            server.mode = Mode::Good;
            json after;
            ASSERT_NO_THROW(after = transport.sendRequest("tools/call", kHttpCall));
            EXPECT_TRUE(has(after.dump(), "MINE"));
        }
    }
}

// A stream that never ends and never answers is cut at the call's total limit, not held for ever.
TEST(RedTeamHttp, AnEndlessStreamIsCutAtTheTotalLimit) {
    Watchdog dog("RedTeamHttp.AnEndlessStreamIsCutAtTheTotalLimit", 60, 0);
    HostileHttpMcp server;
    server.mode = HostileHttpMcp::Mode::Endless;
    HttpTransport transport(server.url(), {}, 1, false);
    transport.setTotalCallLimitForTest(milliseconds(700));
    ASSERT_TRUE(transport.connect());
    const auto t0 = Clock::now();
    try {
        transport.sendRequest("tools/call", kHttpCall);
        ADD_FAILURE() << "an endless stream answered";
    } catch (const MCPCancelledError& e) {
        ADD_FAILURE() << "a limit is not a cancel: " << e.what();
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(has(e.what(), "limit on one call")) << e.what();
        EXPECT_TRUE(has(e.what(), "may still have run")) << e.what();
    }
    EXPECT_LT(secondsSince(t0), 5.0) << "the pings kept resetting the read timeout past the total limit";

    // And a Stop ends it sooner still.
    transport.setTotalCallLimitForTest(milliseconds(30000));
    std::atomic<bool> stop{false};
    transport.setCancelCheck([&stop] { return stop.load(); });
    const int callsBefore = server.calls();
    std::thread stopper([&stop, &server, callsBefore] {
        EXPECT_TRUE(testsupport::waitUntil([&] { return server.calls() > callsBefore; },
                                           "the server to receive the call"));
        stop = true;
    });
    const auto t1 = Clock::now();
    EXPECT_THROW(transport.sendRequest("tools/call", kHttpCall), MCPCancelledError);
    stopper.join();
    EXPECT_LT(secondsSince(t1), 4.0);
}

// Random hostile answers, one after another on one transport: a call returns its own reply or
// throws, and never another call's.
TEST(RedTeamHttp, RandomHostileAnswersNeverYieldAnotherCallsReply) {
    const uint64_t seed = seedOr(0xC0FFEE0021ull);
    Watchdog dog("RedTeamHttp.RandomHostileAnswersNeverYieldAnotherCallsReply", 180, seed);
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    using Mode = HostileHttpMcp::Mode;
    const std::vector<Mode> modes = {Mode::Good,      Mode::GarbageSse,   Mode::BinarySse,     Mode::WrongType,
                                     Mode::NoType,    Mode::StaleSse,     Mode::StaleOnlySse,  Mode::StaleJson,
                                     Mode::StaleInBatch, Mode::EmptySse,  Mode::TruncatedJson, Mode::NotAnObject,
                                     Mode::Status500};
    HostileHttpMcp server;
    HttpTransport transport(server.url(), {}, 2, false);
    ASSERT_TRUE(transport.connect());
    int replies = 0, errors = 0;
    for (int i = 0; i < 300 * scale(); ++i) {
        server.mode = modes[rng() % modes.size()];
        try {
            const json reply = transport.sendRequest("tools/call", kHttpCall);
            ASSERT_TRUE(has(reply.dump(), "MINE")) << "iteration " << i;
            ASSERT_FALSE(has(reply.dump(), "STALE")) << "iteration " << i;
            ++replies;
        } catch (const std::runtime_error&) {
            ++errors;
        }
    }
    EXPECT_GT(replies, 0);
    EXPECT_GT(errors, 0);
    std::printf("[redteam] hostile HTTP answers: %d replies, %d errors, %d calls served\n", replies, errors,
                server.calls());
}

// =====================================================================================
// 8. POSIX only. Written on a Windows PC and NOT RUN there: these skip on Windows, and have
// been compiled but never executed. Their first run on Linux or macOS is their first run.
// =====================================================================================

// A disconnected stdio server is reaped (no zombie stays in the process table) and its pipes
// are closed, however often a server comes and goes under one name.
TEST(RedTeamPosix, ADisconnectedStdioServerLeavesNoZombieAndNoOpenDescriptor) {
    if (kWindows) GTEST_SKIP() << "POSIX only: zombies and file descriptors";
    Watchdog dog("RedTeamPosix.ADisconnectedStdioServerLeavesNoZombieAndNoOpenDescriptor", 120, 0);
    Workdir w("posix-reap");
    HostileLog hostile(w);
    PlainAgent agent(offlineConfig());
    long baseline = 0;
    const int rounds = 12 * scale();
    for (int i = 0; i < rounds; ++i) {
        ASSERT_TRUE(agent.connectMcpServer("h", hostile.config({{"timeout", 2}}))) << "round " << i;
        ASSERT_TRUE(agent.tools().hasTool("mcp_h_get_script"));
        agent.disconnectMcpServer("h");
        ASSERT_FALSE(agent.tools().hasTool("mcp_h_get_script"));
        if (i == 2) baseline = openHandles();
    }
    const auto servers = hostile.servers();
    EXPECT_EQ(servers.size(), static_cast<size_t>(rounds));
    for (const auto& server : servers) {
        // processAlive() is false only once the child is gone AND reaped: a zombie still answers kill(pid, 0).
        EXPECT_TRUE(waitFor([server] { return !processAlive(server); }, 5000))
            << "server " << server.pid << " is alive or a zombie";
    }
    EXPECT_LE(openHandles() - baseline, 2) << "descriptors grew over " << rounds << " connects and disconnects";
}

// A stdio line of exactly the cap arrives through a pipe in whatever pieces the kernel hands
// over (64 KiB on Linux, 16 KiB on macOS), so the boundary is met at a different offset there.
TEST(RedTeamPosix, TheLineCapIsExactWhateverThePipeChunkSize) {
    if (kWindows) GTEST_SKIP() << "POSIX only: the pipe's chunking differs";
    Watchdog dog("RedTeamPosix.TheLineCapIsExactWhateverThePipeChunkSize", 300, 0);
    Workdir w("posix-cap");
    HostileLog hostile(w);
    for (const size_t under : {size_t{0}, size_t{1}, size_t{65536}, size_t{65537}}) {
        MCPClient client = MCPClient::fromConfig("h", hostile.config());
        ASSERT_TRUE(client.connect()) << client.lastError();
        EXPECT_NO_THROW(callWithNoteLine(client, kLineCap - under)) << "a line " << under << " bytes under the cap";
        client.disconnect();
    }
    MCPClient client = MCPClient::fromConfig("h", hostile.config());
    ASSERT_TRUE(client.connect()) << client.lastError();
    EXPECT_THROW(callWithNoteLine(client, kLineCap + 1), std::runtime_error);
    EXPECT_FALSE(client.isConnected());
}
