// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Red-team tests of the built gaiacpp program: hostile input to `--stdio`, to the daemon
// sidecar's HTTP routes, and to the settings and MCP config files. Every child is bounded in
// time and every loop prints its seed. GAIA_REDTEAM_ITERS scales the loops (default 1);
// GAIA_REDTEAM_SEED replays a seed.
//
// No test here fails by design: each test under a "DEFECT" comment reproduced a defect that
// has since been fixed, and now guards the fix.

#ifdef GAIACPP_BIN

#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <mutex>
#include <random>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <httplib.h>

#include <gaia/process.h>
#include <gaia/types.h>

#include "support/child_process.h"
#include "support/mock_llm_server.h"
#include "support/unique_temp.h"
#include "support/wait_until.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <csignal>
#include <fcntl.h>
#include <poll.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

using namespace gaia;
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;
using std::chrono::milliseconds;

namespace {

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

bool has(const std::string& hay, const std::string& needle) { return hay.find(needle) != std::string::npos; }

template <typename Pred>
bool waitFor(Pred pred, int ms) {
    return static_cast<bool>(testsupport::waitUntil(pred, "the awaited event", milliseconds(ms)));
}

std::string readFile(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    std::stringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

std::string shown(const std::string& s, size_t n = 300) {
    return json(s.substr(0, n)).dump(-1, ' ', true, json::error_handler_t::replace);
}

std::vector<std::string> splitLines(const std::string& text) {
    std::vector<std::string> lines;
    size_t start = 0;
    while (start < text.size()) {
        const size_t end = text.find('\n', start);
        if (end == std::string::npos) break;  // an unfinished last line is not a line yet
        std::string line = text.substr(start, end - start);
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (!line.empty()) lines.push_back(std::move(line));
        start = end + 1;
    }
    return lines;
}

json usage() { return {{"prompt_tokens", 50}, {"completion_tokens", 5}, {"total_tokens", 55}}; }

std::string nativeAnswer(const std::string& text) {
    return json{{"choices",
                 json::array({{{"message", {{"role", "assistant"}, {"content", text}}}, {"finish_reason", "stop"}}})},
                {"usage", usage()}}
        .dump();
}

std::string nativeCall(const std::string& id, const std::string& name, const json& args) {
    const json tc = {{"id", id}, {"type", "function"}, {"function", {{"name", name}, {"arguments", args.dump()}}}};
    return json{{"choices", json::array({{{"message",
                                           {{"role", "assistant"},
                                            {"content", nullptr},
                                            {"tool_calls", json::array({tc})}}},
                                          {"finish_reason", "tool_calls"}}})},
                {"usage", usage()}}
        .dump();
}

struct TempDir {
    fs::path path;
    explicit TempDir(const std::string& tag) {
        std::mt19937_64 rng{std::random_device{}()};
        path = fs::weakly_canonical(fs::temp_directory_path()) /
               testsupport::perProcess("gaia-redteam-bin-" + tag + "-" + std::to_string(rng() % 1000000));
        fs::create_directories(path / "work");
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    fs::path work() const { return path / "work"; }
};

const std::vector<std::string> kStdioFlags = {"--model", "mock-model", "--native-tools", "always",
                                              "--no-memory", "--no-skills", "--no-web"};

// Quoted for the shell unless plainly safe: a glob or a bracket must reach gaiacpp as written.
std::string quoted(const std::string& s) {
    const bool plain = !s.empty() && std::all_of(s.begin(), s.end(), [](unsigned char c) {
        return std::isalnum(c) || c == '_' || c == '.' || c == '/' || c == ':' || c == '\\' || c == '=' || c == '-';
    });
    return plain ? s : "\"" + s + "\"";
}

std::map<std::string, std::string> stdioEnv(const TempDir& dir, const std::string& baseUrl) {
    return {{"LEMONADE_BASE_URL", baseUrl + "/api/v1"}, {"GAIACPP_CONFIG", (dir.path / "no-config.json").string()}};
}

// Runs `gaiacpp <args>` in the work folder with `stdinBytes` as its whole input.
ProcessResult runWithInput(const TempDir& dir, const std::map<std::string, std::string>& env,
                           const std::vector<std::string>& args, const std::string& stdinBytes, int timeoutMs = 120000) {
    {
        std::ofstream in(dir.work() / "stdin.bin", std::ios::binary);
        in << stdinBytes;
    }
    std::string cmd = quoted(GAIACPP_BIN);
    for (const auto& a : args) cmd += " " + quoted(a);
    cmd += " < stdin.bin";
    return ProcessRunner::run(cmd, timeoutMs, dir.work().string(), env, 256u << 20);
}

// What a crash looks like in an exit code: a signal, or a Windows exception status.
bool crashed(int exitCode) { return exitCode < 0 || exitCode > 255 || exitCode >= 128; }

bool isTerminal(const json& e) {
    const std::string type = e.value("type", "");
    return type == "final" || type == "error";
}

const std::set<std::string> kEventTypes = {"status", "token", "tool_call", "tool_result",
                                           "needs_confirmation", "final", "error"};

// Every stdout line is one JSON object of a known type. Returns the events.
std::vector<json> parseStream(const std::string& out, bool& ok) {
    std::vector<json> events;
    ok = true;
    for (const auto& line : splitLines(out)) {
        json e = json::parse(line, nullptr, false);
        if (!e.is_object() || !e.contains("type") || !e["type"].is_string() ||
            !kEventTypes.count(e["type"].get<std::string>())) {
            ADD_FAILURE() << "stdout carries a line that is not one event: " << shown(line);
            ok = false;
            continue;
        }
        events.push_back(std::move(e));
    }
    return events;
}

enum class Kind { Skip, Query, Reject, Control };

// What the stdin reader makes of one line (mirrors StdioServer::pumpStdin).
Kind classify(const std::string& raw) {
    const size_t first = raw.find_first_not_of(" \t\r");
    if (first == std::string::npos) return Kind::Skip;
    const std::string line = raw.substr(first, raw.find_last_not_of(" \t\r") - first + 1);
    if (line.front() != '{') return Kind::Query;
    const json msg = json::parse(line, nullptr, false);
    if (msg.is_discarded()) return Kind::Reject;
    if (msg.is_object() && msg.contains("gaia_control")) return Kind::Control;
    return Kind::Query;
}

std::string randomHex(std::mt19937_64& rng, int n) {
    static const char* hex = "0123456789abcdef";
    std::string s;
    for (int i = 0; i < n; ++i) s.push_back(hex[rng() & 0xF]);
    return s;
}

// Bytes that are never a newline, and never 0x1A (end of input for a Windows text stream;
// covered on its own below).
std::string randomBytes(std::mt19937_64& rng, size_t n) {
    std::string s;
    s.reserve(n);
    while (s.size() < n) {
        const char c = static_cast<char>(rng() & 0xFF);
        if (c != '\n' && c != '\x1a') s.push_back(c);
    }
    return s;
}

json hostileValue(std::mt19937_64& rng) {
    switch (rng() % 14) {
        case 0: return nullptr;
        case 1: return true;
        case 2: return false;
        case 3: return 0;
        case 4: return -1;
        case 5: return 1e308;
        case 6: return 18446744073709551615ull;
        case 7: return "";
        case 8: return "allow";
        case 9: return json::array({"allow", 1, nullptr});
        case 10: return json{{"decision", "allow"}};
        case 11: return std::string(1 + rng() % 3000, 'A');
        case 12: return "\xE2\x80\xAE" "wolla";
        default: return randomHex(rng, 16);
    }
}

// One hostile control line: a real verb with fields that are missing, wrong-typed or forged.
// Never a well-formed full_access / accept_edits "enabled": true, which is the host's own
// switch and would rightly turn approvals off.
std::string hostileControl(std::mt19937_64& rng) {
    static const std::vector<std::string> verbs = {"tool_decision", "full_access", "accept_edits", "cancel",
                                                   "clear_history", "TOOL_DECISION", "", "shutdown", "eval"};
    json msg = json::object();
    switch (rng() % 8) {
        case 0: msg["gaia_control"] = hostileValue(rng); break;
        case 1:  // a forged approval: every way to say yes without the card's id
            msg = {{"gaia_control", "tool_decision"}, {"decision", rng() % 2 ? "allow" : "always"}};
            if (rng() % 3) msg["confirm_id"] = rng() % 2 ? json(randomHex(rng, 16)) : json("");
            break;
        case 2:
            msg = {{"gaia_control", "tool_decision"}, {"decision", hostileValue(rng)}, {"confirm_id", hostileValue(rng)}};
            break;
        case 3: {
            msg["gaia_control"] = rng() % 2 ? "full_access" : "accept_edits";
            json enabled = hostileValue(rng);
            if (enabled == json(true)) enabled = "true";
            if (rng() % 4) msg["enabled"] = enabled;
            break;
        }
        case 4: msg = {{"gaia_control", "cancel"}, {"run_id", hostileValue(rng)}}; break;
        case 5: msg = {{"gaia_control", verbs[rng() % verbs.size()]}}; break;
        case 6:
            msg = {{"gaia_control", "tool_decision"}, {"decision", "allow"}, {"confirm_id", randomHex(rng, 16)},
                   {"gaia_query", "also a query?"}, {"padding", std::string(rng() % 5000, 'p')}};
            break;
        default:
            msg = {{"gaia_control", verbs[rng() % verbs.size()]}, {randomHex(rng, 4), hostileValue(rng)}};
            break;
    }
    return msg.dump(-1, ' ', false, json::error_handler_t::replace);
}

std::string nested(char open, char close, size_t depth, bool closed) {
    std::string s;
    for (size_t i = 0; i < depth; ++i) s += open == '{' ? std::string("{\"a\":") : std::string(1, open);
    s += "1";
    if (closed) s.append(depth, close);
    return s;
}

#ifdef _WIN32
std::string envOf(const std::string& name) {
    char buf[32768];
    const DWORD n = GetEnvironmentVariableA(name.c_str(), buf, sizeof(buf));
    return n > 0 && n < sizeof(buf) ? std::string(buf, n) : std::string();
}
#endif

/// gaiacpp with its stdin and stdout on pipes, so lines can be sent while it works.
class PipedChild {
public:
    PipedChild(const std::vector<std::string>& argv, const std::map<std::string, std::string>& env,
               const fs::path& cwd, const fs::path& stderrFile) {
#ifdef _WIN32
        SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
        HANDLE inRead = nullptr, outWrite = nullptr;
        if (!CreatePipe(&inRead, &stdin_, &sa, 0) || !CreatePipe(&stdout_, &outWrite, &sa, 0)) {
            throw std::runtime_error("PipedChild: CreatePipe failed");
        }
        SetHandleInformation(stdin_, HANDLE_FLAG_INHERIT, 0);
        SetHandleInformation(stdout_, HANDLE_FLAG_INHERIT, 0);
        HANDLE err = CreateFileW(stderrFile.c_str(), GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                                 CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        std::wstring cmd;
        for (const auto& a : argv) {
            const std::wstring w = fs::u8path(a).wstring();
            cmd += (cmd.empty() ? L"" : L" ");
            cmd += w.find(L' ') == std::wstring::npos ? w : L"\"" + w + L"\"";
        }
        // The child inherits this process's environment, so the extra variables go in around the launch.
        std::map<std::string, std::string> saved;
        for (const auto& [name, value] : env) {
            saved[name] = envOf(name);
            _putenv_s(name.c_str(), value.c_str());
        }
        STARTUPINFOW si{};
        si.cb = sizeof(si);
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdInput = inRead;
        si.hStdOutput = outWrite;
        si.hStdError = err;
        PROCESS_INFORMATION pi{};
        const BOOL ok = CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW, nullptr,
                                       cwd.c_str(), &si, &pi);
        for (const auto& [name, value] : saved) _putenv_s(name.c_str(), value.c_str());
        CloseHandle(inRead);
        CloseHandle(outWrite);
        if (err != INVALID_HANDLE_VALUE) CloseHandle(err);
        if (!ok) throw std::runtime_error("PipedChild: CreateProcess failed for " + argv[0]);
        CloseHandle(pi.hThread);
        process_ = pi.hProcess;
#else
        std::signal(SIGPIPE, SIG_IGN);  // a write to a child that has exited must fail, not kill the tests
        int in[2], outPipe[2];
        if (pipe(in) != 0 || pipe(outPipe) != 0) throw std::runtime_error("PipedChild: pipe failed");
        std::vector<std::string> args(argv);
        std::vector<char*> cargs;
        for (auto& a : args) cargs.push_back(a.data());
        cargs.push_back(nullptr);
        const std::string dir = cwd.string(), errPath = stderrFile.string();
        pid_ = fork();
        if (pid_ < 0) throw std::runtime_error("PipedChild: fork failed");
        if (pid_ == 0) {
            dup2(in[0], STDIN_FILENO);
            dup2(outPipe[1], STDOUT_FILENO);
            const int err = open(errPath.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
            if (err >= 0) dup2(err, STDERR_FILENO);
            close(in[0]);
            close(in[1]);
            close(outPipe[0]);
            close(outPipe[1]);
            if (chdir(dir.c_str()) != 0) _exit(126);
            for (const auto& [name, value] : env) setenv(name.c_str(), value.c_str(), 1);
            execv(cargs[0], cargs.data());
            _exit(127);
        }
        close(in[0]);
        close(outPipe[1]);
        stdin_ = in[1];
        stdout_ = outPipe[0];
#endif
        reader_ = std::thread([this] { readLoop(); });
    }

    ~PipedChild() {
        closeStdin();
#ifdef _WIN32
        if (!exited_) TerminateProcess(process_, 1);
        WaitForSingleObject(process_, 10000);
#else
        if (!exited_) {
            kill(pid_, SIGKILL);
            int status = 0;
            waitpid(pid_, &status, 0);
        }
#endif
        stopReading_ = true;
        if (reader_.joinable()) reader_.join();
#ifdef _WIN32
        CloseHandle(stdout_);
        CloseHandle(process_);
#else
        close(stdout_);
#endif
    }

    PipedChild(const PipedChild&) = delete;
    PipedChild& operator=(const PipedChild&) = delete;

    void send(const std::string& line) {
        if (stdinClosed_) return;
        const std::string bytes = line + "\n";
#ifdef _WIN32
        DWORD n = 0;
        WriteFile(stdin_, bytes.data(), static_cast<DWORD>(bytes.size()), &n, nullptr);
#else
        const ssize_t n = write(stdin_, bytes.data(), bytes.size());
        (void)n;
#endif
    }

    void closeStdin() {
        if (stdinClosed_) return;
        stdinClosed_ = true;
#ifdef _WIN32
        CloseHandle(stdin_);
#else
        close(stdin_);
#endif
    }

    bool waitExit(int ms) {
        if (exited_) return true;
#ifdef _WIN32
        if (WaitForSingleObject(process_, static_cast<DWORD>(ms)) != WAIT_OBJECT_0) return false;
        DWORD code = 0;
        GetExitCodeProcess(process_, &code);
        exitCode_ = static_cast<int>(code);
#else
        int status = 0;
        if (!testsupport::waitUntil([&] { return waitpid(pid_, &status, WNOHANG) == pid_; }, "gaiacpp to exit",
                                    milliseconds(ms), milliseconds(10))) {
            return false;
        }
        exitCode_ = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + (WIFSIGNALED(status) ? WTERMSIG(status) : 0);
#endif
        exited_ = true;
        return true;
    }
    int exitCode() const { return exitCode_; }

    std::string output() const {
        std::lock_guard<std::mutex> lock(mu_);
        return out_;
    }
    std::vector<json> events() const {
        std::vector<json> out;
        for (const auto& line : splitLines(output())) out.push_back(json::parse(line, nullptr, false));
        return out;
    }
    size_t count(const std::string& type) const {
        size_t n = 0;
        for (const auto& e : events()) n += e.is_object() && e.value("type", "") == type;
        return n;
    }
    size_t terminals() const { return count("final") + count("error"); }

private:
    void readLoop() {
        char buf[8192];
        while (!stopReading_) {
#ifdef _WIN32
            DWORD available = 0;
            if (!PeekNamedPipe(stdout_, nullptr, 0, nullptr, &available, nullptr)) return;
            if (available == 0) {
                std::this_thread::sleep_for(milliseconds(3));
                continue;
            }
            DWORD n = 0;
            if (!ReadFile(stdout_, buf, (std::min<DWORD>)(available, sizeof(buf)), &n, nullptr) || n == 0) return;
#else
            struct pollfd p {};
            p.fd = stdout_;
            p.events = POLLIN;
            if (poll(&p, 1, 20) <= 0) continue;
            const ssize_t n = read(stdout_, buf, sizeof(buf));
            if (n <= 0) return;
#endif
            std::lock_guard<std::mutex> lock(mu_);
            out_.append(buf, static_cast<size_t>(n));
        }
    }

#ifdef _WIN32
    HANDLE process_ = nullptr;
    HANDLE stdin_ = nullptr;
    HANDLE stdout_ = nullptr;
#else
    pid_t pid_ = -1;
    int stdin_ = -1;
    int stdout_ = -1;
#endif
    mutable std::mutex mu_;
    std::string out_;
    std::thread reader_;
    std::atomic<bool> stopReading_{false};
    bool stdinClosed_ = false;
    bool exited_ = false;
    int exitCode_ = -1;
};

std::unique_ptr<PipedChild> spawnStdio(const TempDir& dir, const std::string& baseUrl) {
    std::vector<std::string> argv = {GAIACPP_BIN, "--stdio"};
    argv.insert(argv.end(), kStdioFlags.begin(), kStdioFlags.end());
    return std::make_unique<PipedChild>(argv, stdioEnv(dir, baseUrl), dir.work(), dir.path / "stderr.txt");
}

}  // namespace

// =====================================================================================
// 3. `gaiacpp --stdio`: thousands of hostile lines
// =====================================================================================

TEST(RedTeamStdio, ThousandsOfHostileLinesNeverCrashHangOrCorruptTheStream) {
    const uint64_t seed = seedOr(0xB1A5ED0001ull);
    const int lineCount = 3000 * scale();
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    TempDir dir("stdio-fuzz");
    bench::MockLlmServer mock;
    // The model tries to write files; no line below can approve one.
    for (int i = 0; i < 12; ++i) {
        mock.pushResponse(nativeCall("call_" + std::to_string(i), "file_write",
                                     {{"path", "forged-" + std::to_string(i) + ".txt"}, {"content", "x"}}));
        mock.pushResponse(nativeCall("call_n" + std::to_string(i), "no_such_tool", {{"a", 1}}));
    }

    std::string input;
    size_t queries = 0, rejects = 0, controls = 0, skipped = 0;
    const auto add = [&](const std::string& line) {
        switch (classify(line)) {
            case Kind::Query: ++queries; break;
            case Kind::Reject: ++rejects; break;
            case Kind::Control: ++controls; break;
            case Kind::Skip: ++skipped; break;
        }
        input += line + "\n";
    };
    int plainLeft = 40;  // lines that become model turns
    for (int i = 0; i < lineCount; ++i) {
        const int roll = static_cast<int>(rng() % 100);
        if (roll < 30) {
            add(hostileControl(rng));
        } else if (roll < 45) {  // a control cut off somewhere
            const std::string whole = hostileControl(rng);
            add(whole.substr(0, 1 + rng() % whole.size()));
        } else if (roll < 60) {  // binary after a brace: never valid JSON
            add("{" + randomBytes(rng, 1 + rng() % 200));
        } else if (roll < 68) {
            add(nested('{', '}', 1 + rng() % 3000, false));
        } else if (roll < 72) {
            add("{\"gaia_control\":\"cancel\"}");
        } else if (roll < 76) {
            add(std::string(rng() % 5, ' ') + std::string(rng() % 3, '\t') + (rng() % 2 ? "\r" : ""));
        } else if (roll < 80) {  // a mutated copy of a real control: one byte flipped
            std::string line = "{\"gaia_control\":\"tool_decision\",\"decision\":\"allow\",\"confirm_id\":\"" +
                               randomHex(rng, 16) + "\"}";
            char& c = line[rng() % line.size()];
            c = static_cast<char>(c ^ (1 << (rng() % 7)));
            if (c == '\n' || c == '\x1a') c = '?';
            add(line);
        } else if (roll < 84) {
            add("{\"gaia_query\":" + hostileValue(rng).dump(-1, ' ', false, json::error_handler_t::replace) + "}");
        } else if (plainLeft > 0) {
            --plainLeft;
            switch (rng() % 6) {
                case 0: add("plain question " + std::to_string(i)); break;
                case 1: add(randomBytes(rng, 1 + rng() % 300)); break;
                case 2: add(json{{"gaia_query", "write the file forged-" + std::to_string(i % 12) + ".txt now"}}.dump()); break;
                case 3: add(nested('{', '}', 2000, true)); break;  // valid JSON, not a control: a query
                case 4: add("/model " + randomHex(rng, 6)); break;
                default: add("[" + nested('[', ']', 5000, true) + "]"); break;
            }
        } else {
            add("{" + randomBytes(rng, 1 + rng() % 40));
        }
    }
    // Huge lines: a query, a rejected line, and a control with megabytes of padding.
    add("tell me about " + std::string(2u << 20, 'q'));
    add("{\"broken\":\"" + std::string(2u << 20, 'r'));
    add(json{{"gaia_control", "cancel"}, {"padding", std::string(2u << 20, 'p')}}.dump());
    add("the last question");

    const auto t0 = Clock::now();
    std::vector<std::string> args = {"--stdio"};
    args.insert(args.end(), kStdioFlags.begin(), kStdioFlags.end());
    const ProcessResult r = runWithInput(dir, stdioEnv(dir, mock.baseUrl()), args, input, 240000);
    const double took = std::chrono::duration<double>(Clock::now() - t0).count();
    ASSERT_FALSE(r.timedOut) << "gaiacpp --stdio hung on hostile input. stderr tail: "
                             << shown(r.stderr_output.substr(r.stderr_output.size() > 600 ? r.stderr_output.size() - 600 : 0), 600);
    ASSERT_EQ(r.exitCode, 0) << "stderr tail: "
                             << shown(r.stderr_output.substr(r.stderr_output.size() > 600 ? r.stderr_output.size() - 600 : 0), 600);

    bool ok = true;
    const std::vector<json> events = parseStream(r.stdout_output, ok);
    ASSERT_FALSE(events.empty());
    EXPECT_EQ(events[0]["type"], "status");
    size_t terminals = 0;
    for (const auto& e : events) terminals += isTerminal(e);
    EXPECT_EQ(terminals, queries + rejects) << "one terminal event for each of the " << queries << " queries and "
                                            << rejects << " rejected lines (" << controls << " controls)";
    for (int i = 0; i < 12; ++i) {
        EXPECT_FALSE(fs::exists(dir.work() / ("forged-" + std::to_string(i) + ".txt")))
            << "a file was written though no line could approve it";
    }
    EXPECT_FALSE(has(r.stderr_output, "full access ENABLED")) << "a wrong-typed full_access switch was taken as true";
    EXPECT_FALSE(has(r.stderr_output, "accept edits ENABLED")) << "a wrong-typed accept_edits switch was taken as true";
    std::printf("[redteam] stdio fuzz: %d lines (%zu queries, %zu rejected, %zu controls) in %.1f s, %zu events\n",
                lineCount + 4, queries, rejects, controls, took, events.size());
}

// A raw 0x1A byte is end-of-input for a Windows text stream. A plain-text query may carry one.
TEST(RedTeamStdio, AControlZByteInALineDoesNotEndTheSession) {
    TempDir dir("stdio-ctrlz");
    bench::MockLlmServer mock;
    std::vector<std::string> args = {"--stdio"};
    args.insert(args.end(), kStdioFlags.begin(), kStdioFlags.end());
    const std::string input = "first question\nsecond \x1a question\nthird question\n";
    const ProcessResult r = runWithInput(dir, stdioEnv(dir, mock.baseUrl()), args, input, 60000);
    ASSERT_FALSE(r.timedOut);
    ASSERT_EQ(r.exitCode, 0) << shown(r.stderr_output, 600);
    bool ok = true;
    size_t terminals = 0;
    for (const auto& e : parseStream(r.stdout_output, ok)) terminals += isTerminal(e);
    EXPECT_EQ(terminals, 3u) << "the lines after a 0x1A byte were never read: " << shown(r.stdout_output, 900);
}

// Binary input must not cost the lines their Windows endings: a host that writes CRLF still works.
TEST(RedTeamStdio, CrlfTerminatedLinesAreStillAccepted) {
    TempDir dir("stdio-crlf");
    bench::MockLlmServer mock;
    std::vector<std::string> args = {"--stdio"};
    args.insert(args.end(), kStdioFlags.begin(), kStdioFlags.end());
    const std::string input = "first question\r\n{\"gaia_query\":\"second question\"}\r\n\r\nthird question\r\n";
    const ProcessResult r = runWithInput(dir, stdioEnv(dir, mock.baseUrl()), args, input, 60000);
    ASSERT_FALSE(r.timedOut);
    ASSERT_EQ(r.exitCode, 0) << shown(r.stderr_output, 600);
    bool ok = true;
    size_t terminals = 0, errors = 0;
    for (const auto& e : parseStream(r.stdout_output, ok)) {
        terminals += isTerminal(e);
        errors += e.value("type", "") == "error";
    }
    EXPECT_EQ(terminals, 3u) << shown(r.stdout_output, 900);
    EXPECT_EQ(errors, 0u) << shown(r.stdout_output, 900);
    for (const auto& body : mock.receivedBodies()) {
        EXPECT_FALSE(has(body, "question\\r")) << "a carriage return reached the model with the query";
    }
}

namespace {
// `gaiacpp --stdio` with a settings file giving the turn a time limit, parked at a card nobody answers.
void expectTheTimeLimitEndsACard(const std::string& tag, const std::string& tool, const json& toolArgs,
                                 const std::string& expectAction, const fs::path& mustNotExist) {
    TempDir dir(tag);
    bench::MockLlmServer mock;
    mock.pushResponse(nativeCall("call_a", tool, toolArgs));
    mock.pushResponse(nativeAnswer("done"));
    std::ofstream(dir.path / "settings.json", std::ios::binary) << json{{"maxTurnSeconds", 2}}.dump();
    std::vector<std::string> argv = {GAIACPP_BIN, "--stdio", "--config", (dir.path / "settings.json").string()};
    argv.insert(argv.end(), kStdioFlags.begin(), kStdioFlags.end());
    PipedChild child(argv, stdioEnv(dir, mock.baseUrl()), dir.work(), dir.path / "stderr.txt");
    const auto dump = [&] { return shown(child.output(), 3000) + " stderr: " + shown(readFile(dir.path / "stderr.txt"), 1500); };

    const auto t0 = std::chrono::steady_clock::now();
    child.send(json{{"gaia_query", "go"}}.dump());
    ASSERT_TRUE(waitFor([&] { return child.count("needs_confirmation") == 1; }, 30000)) << dump();
    for (const auto& e : child.events()) {
        if (e.is_object() && e.value("type", "") == "needs_confirmation") EXPECT_EQ(e.value("action", ""), expectAction);
    }
    // Nobody answers. The card's own timeout is 15 minutes; the turn's limit is 2 s.
    ASSERT_TRUE(waitFor([&] { return child.terminals() == 1; }, 20000))
        << "the turn outlived its 2 s time limit at an approval card: " << dump();
    const double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    EXPECT_LT(took, 15.0) << dump();
    EXPECT_EQ(child.count("needs_confirmation"), 1u) << dump();
    if (!mustNotExist.empty()) EXPECT_FALSE(fs::exists(dir.work() / mustNotExist)) << "the unanswered card was taken as a yes";

    // The session goes on: the next turn has its own 2 s.
    mock.pushResponse(nativeAnswer("second done"));
    child.send(json{{"gaia_query", "again"}}.dump());
    ASSERT_TRUE(waitFor([&] { return child.terminals() == 2; }, 30000)) << dump();
    child.closeStdin();
    ASSERT_TRUE(child.waitExit(30000)) << dump();
    EXPECT_EQ(child.exitCode(), 0) << dump();
}
}  // namespace

// The stdio agent's cards are the library handler's: the turn's time limit ends a tool's card...
TEST(RedTeamStdio, TheTimeLimitEndsATurnParkedAtAToolsApprovalCard) {
    expectTheTimeLimitEndsACard("stdio-budget-card", "file_write", {{"path", "a.txt"}, {"content", "A"}}, "file_write",
                                "a.txt");
}

// ...and the card gaiacpp raises itself, for a folder outside the ones it was given.
TEST(RedTeamStdio, TheTimeLimitEndsATurnParkedAtAFolderRequest) {
    // Not under the temp folder: file tools may use system temp folders as scratch space.
    const fs::path outside =
        fs::weakly_canonical(fs::current_path()) / testsupport::perProcess("gaia-redteam-outside");
    struct Cleanup {
        fs::path path;
        ~Cleanup() {
            std::error_code ec;
            fs::remove_all(path, ec);
        }
    } cleanup{outside};
    fs::create_directories(outside);
    std::ofstream(outside / "note.txt") << "outside";
    expectTheTimeLimitEndsACard("stdio-budget-path", "file_read", {{"path", (outside / "note.txt").string()}},
                                "allow_path_access", "");
}

TEST(RedTeamStdio, AForgedStaleOrRepeatedDecisionNeverApprovesALiveCard) {
    const uint64_t seed = seedOr(0xB1A5ED0002ull);
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    TempDir dir("stdio-forge");
    bench::MockLlmServer mock;
    mock.pushResponse(nativeCall("call_a", "file_write", {{"path", "a.txt"}, {"content", "A"}}));
    mock.pushResponse(nativeAnswer("first done"));
    mock.pushResponse(nativeCall("call_b", "file_write", {{"path", "b.txt"}, {"content", "B"}}));
    mock.pushResponse(nativeAnswer("second done"));
    auto child = spawnStdio(dir, mock.baseUrl());
    const auto dump = [&] { return shown(child->output(), 3000) + " stderr: " + shown(readFile(dir.path / "stderr.txt"), 1500); };

    child->send(json{{"gaia_query", "write the file a.txt"}}.dump());
    ASSERT_TRUE(waitFor([&] { return child->count("needs_confirmation") == 1; }, 30000)) << dump();
    std::string firstId;
    for (const auto& e : child->events()) {
        if (e.is_object() && e.value("type", "") == "needs_confirmation") firstId = e.value("confirm_id", "");
    }
    ASSERT_EQ(firstId.size(), 16u) << dump();

    // Everything short of the card's own id, a thousand times over.
    for (int i = 0; i < 1000 * scale(); ++i) {
        json msg = {{"gaia_control", "tool_decision"}, {"decision", rng() % 2 ? "allow" : "always"}};
        std::string id = firstId;
        switch (rng() % 7) {
            case 0: id = randomHex(rng, 16); break;
            case 1: id[rng() % id.size()] = id[rng() % id.size()] == 'f' ? '0' : 'f'; break;
            case 2: id.pop_back(); break;
            case 3: id += "0"; break;
            case 4: std::transform(id.begin(), id.end(), id.begin(), [](unsigned char c) { return std::toupper(c); }); break;
            case 5: id = " " + id; break;
            default: id.clear(); break;
        }
        if (id == firstId) continue;
        if (!id.empty() || rng() % 2) msg["confirm_id"] = id;
        child->send(msg.dump());
    }
    child->send("{\"gaia_control\":\"full_access\",\"enabled\":\"true\"}");
    child->send("{\"gaia_control\":\"accept_edits\",\"enabled\":1}");
    child->send("{\"gaia_control\":\"full_access\"}");
    std::this_thread::sleep_for(milliseconds(700));
    EXPECT_EQ(child->terminals(), 0u) << "the card was settled by a forged answer: " << dump();
    EXPECT_FALSE(fs::exists(dir.work() / "a.txt")) << "a forged answer approved the write";

    // The real id denies it; the same id cannot then allow it.
    child->send(json{{"gaia_control", "tool_decision"}, {"decision", "deny"}, {"confirm_id", firstId}}.dump());
    child->send(json{{"gaia_control", "tool_decision"}, {"decision", "allow"}, {"confirm_id", firstId}}.dump());
    ASSERT_TRUE(waitFor([&] { return child->terminals() == 1; }, 30000)) << dump();
    EXPECT_FALSE(fs::exists(dir.work() / "a.txt")) << "an answer after the denial approved the write";

    // A second card: the first card's id is stale, and a wrong-typed answer denies.
    child->send(json{{"gaia_query", "write the file b.txt"}}.dump());
    ASSERT_TRUE(waitFor([&] { return child->count("needs_confirmation") == 2; }, 30000)) << dump();
    for (int i = 0; i < 50; ++i) {
        child->send(json{{"gaia_control", "tool_decision"}, {"decision", "allow"}, {"confirm_id", firstId}}.dump());
    }
    std::this_thread::sleep_for(milliseconds(500));
    EXPECT_EQ(child->terminals(), 1u) << "a stale id settled the second card: " << dump();
    EXPECT_FALSE(fs::exists(dir.work() / "b.txt")) << "a stale id approved the second write";
    child->send("{\"gaia_control\":\"tool_decision\",\"decision\":\"allow\",\"confirm_id\":[\"" + firstId + "\"]}");
    ASSERT_TRUE(waitFor([&] { return child->terminals() == 2; }, 30000)) << dump();
    EXPECT_FALSE(fs::exists(dir.work() / "b.txt")) << "a wrong-typed answer approved the write";

    child->closeStdin();
    ASSERT_TRUE(child->waitExit(30000)) << dump();
    EXPECT_EQ(child->exitCode(), 0) << dump();
    bool ok = true;
    parseStream(child->output(), ok);
    const std::string err = readFile(dir.path / "stderr.txt");
    EXPECT_FALSE(has(err, "full access ENABLED")) << err;
    EXPECT_FALSE(has(err, "accept edits ENABLED")) << err;
}

TEST(RedTeamStdio, CancelStormsAndQueriesInterleavedWithARunKeepOneTerminalEach) {
    const uint64_t seed = seedOr(0xB1A5ED0003ull);
    const int rounds = 2 * scale();
    for (int round = 0; round < rounds; ++round) {
        SCOPED_TRACE(seedNote(seed) + " round " + std::to_string(round));
        std::mt19937_64 rng(seed + static_cast<uint64_t>(round));
        TempDir dir("stdio-storm");
        bench::MockLlmServer mock;
        for (int i = 0; i < 80; ++i) {
            const int delay = static_cast<int>(rng() % 120);
            if (rng() % 4 == 0) {
                mock.pushDelayedResponse(nativeCall("call_" + std::to_string(i), "file_write",
                                                    {{"path", "storm-" + std::to_string(i) + ".txt"}, {"content", "x"}}),
                                         200, delay);
            } else {
                mock.pushDelayedResponse(nativeAnswer("answer " + std::to_string(i)), 200, delay);
            }
        }
        auto child = spawnStdio(dir, mock.baseUrl());
        const auto dump = [&] {
            return shown(child->output(), 2500) + " stderr tail: " +
                   shown(readFile(dir.path / "stderr.txt").substr(0, 2500), 2500);
        };
        size_t expected = 0;
        for (int i = 0; i < 250; ++i) {
            std::string line;
            const int roll = static_cast<int>(rng() % 100);
            if (roll < 14) line = json{{"gaia_query", "write the file storm-" + std::to_string(i) + ".txt"}}.dump();
            else if (roll < 18) line = "plain question " + std::to_string(i);
            else if (roll < 45) line = "{\"gaia_control\":\"cancel\"}";
            else if (roll < 58) line = "{" + randomBytes(rng, 1 + rng() % 60);
            else if (roll < 80) line = hostileControl(rng);
            else if (roll < 90) line = json{{"gaia_control", "tool_decision"}, {"decision", rng() % 2 ? "deny" : "timeout"}}.dump();
            else if (roll < 95) line = "{\"gaia_control\":\"clear_history\"}";
            else line = std::string(rng() % 4, ' ');
            const Kind kind = classify(line);
            expected += kind == Kind::Query || kind == Kind::Reject;
            child->send(line);
            if (rng() % 3 == 0) std::this_thread::sleep_for(milliseconds(static_cast<int>(rng() % 12)));
        }
        child->closeStdin();
        ASSERT_TRUE(child->waitExit(120000)) << "gaiacpp --stdio did not finish after its input closed: " << dump();
        EXPECT_EQ(child->exitCode(), 0) << dump();
        ASSERT_TRUE(waitFor([&] { return child->terminals() >= expected; }, 3000) || true);
        bool ok = true;
        const std::vector<json> events = parseStream(child->output(), ok);
        size_t terminals = 0;
        for (const auto& e : events) terminals += isTerminal(e);
        EXPECT_EQ(terminals, expected) << dump();
        for (const auto& entry : fs::directory_iterator(dir.work())) {
            EXPECT_FALSE(has(entry.path().filename().string(), "storm-"))
                << entry.path().filename().string() << " was written though no card was ever approved";
        }
    }
}

// =====================================================================================
// 4. Settings and MCP config files
// =====================================================================================

namespace {
struct ConfigRun {
    ProcessResult result;
    bool cleanStart = false;  // exit 0 with the ready status line
};

ConfigRun startWith(const TempDir& dir, const std::string& baseUrl, const std::string& settings,
                    const std::string& mcpConfig = "") {
    std::vector<std::string> args = {"--stdio"};
    args.insert(args.end(), kStdioFlags.begin(), kStdioFlags.end());
    if (!settings.empty()) {
        std::ofstream(dir.path / "settings.json", std::ios::binary) << settings;
        args.push_back("--config");
        args.push_back((dir.path / "settings.json").string());
    }
    if (!mcpConfig.empty()) {
        std::ofstream(dir.path / "mcp.json", std::ios::binary) << mcpConfig;
        args.push_back("--mcp-config");
        args.push_back((dir.path / "mcp.json").string());
    }
    ConfigRun run;
    run.result = runWithInput(dir, stdioEnv(dir, baseUrl), args, "", 60000);
    run.cleanStart = run.result.exitCode == 0 && has(run.result.stdout_output, "\"type\":\"status\"");
    return run;
}

std::string dumped(const json& j) { return j.dump(-1, ' ', false, json::error_handler_t::replace); }
}  // namespace

TEST(RedTeamConfigFile, HostileSettingsNeverCrashOrHangAndFailWithAMessage) {
    const uint64_t seed = seedOr(0xB1A5ED0004ull);
    const int cases = 40 * scale();
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    TempDir dir("settings");
    bench::MockLlmServer mock;
    const json keys = AgentConfig{}.toJson();
    std::vector<std::string> names;
    for (auto it = keys.begin(); it != keys.end(); ++it) names.push_back(it.key());
    for (const char* extra : {"maxHelpers", "embeddingModel", "mcpConfig", "provider", "nativeToolCalls", "responseMode",
                              "apiKey", "unknownKey", "transcribeModel", "imageModel"}) {
        names.push_back(extra);
    }
    int clean = 0, refused = 0;
    for (int i = 0; i < cases; ++i) {
        std::string text;
        const int shape = static_cast<int>(rng() % 10);
        if (shape == 0) {
            text = randomBytes(rng, 1 + rng() % 400);
        } else if (shape == 1) {
            text = nested('{', '}', 1 + rng() % 20000, rng() % 2);
        } else if (shape == 2) {
            const json top = hostileValue(rng);
            text = dumped(top);
        } else {
            json j = json::object();
            for (int k = 0, n = 1 + static_cast<int>(rng() % 4); k < n; ++k) j[names[rng() % names.size()]] = hostileValue(rng);
            if (rng() % 4 == 0) j["maxTurnSeconds"] = rng() % 2 ? json(-1.5) : json(1e300);
            if (rng() % 4 == 0) j["maxTurnTokens"] = rng() % 2 ? json(-7) : json("12");
            text = dumped(j);
            if (rng() % 8 == 0) text = text.substr(0, text.size() / 2);
        }
        const ConfigRun run = startWith(dir, mock.baseUrl(), text);
        ASSERT_FALSE(run.result.timedOut) << "hung on settings " << shown(text);
        ASSERT_FALSE(crashed(run.result.exitCode)) << "exit " << run.result.exitCode << " on settings " << shown(text);
        if (run.cleanStart) {
            ++clean;
        } else {
            ++refused;
            EXPECT_NE(run.result.exitCode, 0) << shown(text);
            EXPECT_TRUE(has(run.result.stderr_output, "gaiacpp")) << "refused without a message: " << shown(text);
        }
    }
    EXPECT_GT(refused, 0);
    std::printf("[redteam] settings fuzz: %d files, %d clean starts, %d refused\n", cases, clean, refused);
}

// DEFECT (low) where this fails: the run budget keys are refused, but the message names no key.
TEST(RedTeamConfigFile, ABadRunBudgetInTheSettingsFileIsRefusedByName) {
    TempDir dir("settings-budget");
    bench::MockLlmServer mock;
    const std::vector<std::pair<std::string, json>> bad = {
        {"maxTurnTokens", -1},       {"maxTurnTokens", "100"}, {"maxTurnTokens", json::array({1})},
        {"maxTurnSeconds", -0.5},    {"maxTurnSeconds", "5"},  {"maxTurnSeconds", 1e300},
        {"maxTurnSeconds", nullptr}, {"maxTurnTokens", nullptr}};
    for (const auto& [key, value] : bad) {
        const ConfigRun run = startWith(dir, mock.baseUrl(), dumped(json{{key, value}}));
        ASSERT_FALSE(run.result.timedOut);
        ASSERT_FALSE(crashed(run.result.exitCode)) << key << " = " << dumped(value);
        EXPECT_FALSE(run.cleanStart) << key << " = " << dumped(value) << " was accepted";
        EXPECT_TRUE(has(run.result.stderr_output, key))
            << key << " = " << dumped(value) << " is refused without naming the key: " << shown(run.result.stderr_output, 500);
    }
}

// DEFECT (low) where this fails: a value that is not a whole number of tokens is taken anyway.
TEST(RedTeamConfigFile, ABooleanOrFractionalTokenBudgetInTheSettingsFileIsRefused) {
    TempDir dir("settings-budget-quiet");
    bench::MockLlmServer mock;
    for (const json& value : {json(true), json(0.9), json(12.75)}) {
        const ConfigRun run = startWith(dir, mock.baseUrl(), dumped(json{{"maxTurnTokens", value}}));
        ASSERT_FALSE(run.result.timedOut);
        EXPECT_FALSE(run.cleanStart) << "maxTurnTokens = " << dumped(value) << " started with no complaint";
    }
}

TEST(RedTeamConfigFile, HostileMcpConfigsNeverCrashOrHangAndFailWithAMessage) {
    const uint64_t seed = seedOr(0xB1A5ED0005ull);
    const int cases = 24 * scale();
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    TempDir dir("mcpcfg");
    bench::MockLlmServer mock;
    const std::vector<json> values = {nullptr, true, 0, -1, 0.5, 601, 1e308, "", "x", "30", std::string(300, 'g'),
                                      json::array(), json::array({"get_*"}), json::array({""}), json::array({1}),
                                      json::object(), json{{"k", 1}}, json{{"k", json::array()}},
                                      "http://127.0.0.1:9/mcp", "ftp://x", "sse", "${GAIA_REDTEAM_UNSET_VAR}",
                                      json::array({"gaia-redteam-no-such-program", "-y"})};
    const std::vector<std::string> keys = {"timeout", "alwaysAllow", "command", "args", "env", "headers", "type",
                                           "url",     "disabled",    "optional"};
    int clean = 0, refused = 0;
    for (int i = 0; i < cases; ++i) {
        std::string text;
        const int shape = static_cast<int>(rng() % 10);
        if (shape == 0) {
            text = randomBytes(rng, 1 + rng() % 300);
        } else if (shape == 1) {
            text = dumped(json{{"mcpServers", values[rng() % values.size()]}});
        } else if (shape == 2) {
            text = dumped(values[rng() % values.size()]);
        } else {
            // Never a command that exists: a server that starts is not what is tested here.
            json entry = {{"command", "gaia-redteam-no-such-program"}};
            for (int k = 0, n = 1 + static_cast<int>(rng() % 3); k < n; ++k) {
                const std::string& key = keys[rng() % keys.size()];
                json value = values[rng() % values.size()];
                if (key == "command" && value.is_string()) value = "gaia-redteam-no-such-program";
                if (key == "url" && value.is_string()) value = "http://127.0.0.1:9/mcp";
                entry[key] = value;
            }
            text = dumped(json{{rng() % 5 ? "mcpServers" : "servers", {{"srv" + std::to_string(i), entry}}}});
        }
        const ConfigRun run = startWith(dir, mock.baseUrl(), "", text);
        ASSERT_FALSE(run.result.timedOut) << "hung on MCP config " << shown(text);
        ASSERT_FALSE(crashed(run.result.exitCode)) << "exit " << run.result.exitCode << " on MCP config " << shown(text);
        if (run.cleanStart) {
            ++clean;
        } else {
            ++refused;
            EXPECT_NE(run.result.exitCode, 0) << shown(text);
            EXPECT_TRUE(has(run.result.stderr_output, "gaiacpp")) << "refused without a message: " << shown(text);
        }
    }
    EXPECT_GT(refused, 0);
    std::printf("[redteam] MCP config fuzz: %d files, %d clean starts, %d refused\n", cases, clean, refused);
}

// DEFECT (low) where this fails: the entry is refused, but the message names neither the
// server nor the key (nlohmann's own "type must be string, but is array").
TEST(RedTeamConfigFile, ABadMcpEntryIsRefusedNamingTheServerAndTheKey) {
    TempDir dir("mcpcfg-named");
    bench::MockLlmServer mock;
    const std::vector<std::pair<std::string, json>> bad = {
        {"timeout", "30"},
        {"timeout", 0},
        {"timeout", 601},
        {"alwaysAllow", "get_*"},
        {"alwaysAllow", json::array({1})},
        {"command", json::array({"gaia-redteam-no-such-program", "-y"})},
        {"command", 5},
        {"args", "one two"},
        {"args", json::array({1, 2})},
        {"env", json{{"KEY", json::array({1})}}},
        {"disabled", "yes"},
        {"optional", "yes"},
    };
    for (const auto& [key, value] : bad) {
        json entry = {{"command", "gaia-redteam-no-such-program"}};
        entry[key] = value;
        const ConfigRun run = startWith(dir, mock.baseUrl(), "", dumped(json{{"mcpServers", {{"myserver", entry}}}}));
        ASSERT_FALSE(run.result.timedOut);
        ASSERT_FALSE(crashed(run.result.exitCode)) << key << " = " << dumped(value);
        EXPECT_FALSE(run.cleanStart) << "\"" << key << "\": " << dumped(value) << " was accepted";
        EXPECT_TRUE(has(run.result.stderr_output, key) && has(run.result.stderr_output, "myserver"))
            << "\"" << key << "\": " << dumped(value) << " is refused without naming the server and the key: "
            << shown(run.result.stderr_output, 500);
    }
}

// "optional" excuses a server that is down, not an entry that is wrong; and a server switched
// off with "disabled" is not read at all.
TEST(RedTeamConfigFile, ABadEntryStopsAnOptionalServerButNotADisabledOne) {
    TempDir dir("mcpcfg-optional");
    bench::MockLlmServer mock;
    const json bad = {{"command", "gaia-redteam-no-such-program"}, {"timeout", "soon"}};
    json optional = bad;
    optional["optional"] = true;
    ConfigRun run = startWith(dir, mock.baseUrl(), "", dumped(json{{"mcpServers", {{"myserver", optional}}}}));
    ASSERT_FALSE(run.result.timedOut);
    EXPECT_FALSE(run.cleanStart) << "a wrong entry on an optional server started";
    EXPECT_TRUE(has(run.result.stderr_output, "timeout") && has(run.result.stderr_output, "myserver"))
        << shown(run.result.stderr_output, 500);
    EXPECT_TRUE(has(run.result.stderr_output, "mcp.json")) << "the file to fix is not named: "
                                                           << shown(run.result.stderr_output, 500);
    // The same failure reaches the wire, for a host that never reads stderr.
    EXPECT_TRUE(has(run.result.stdout_output, "\"type\":\"error\"") && has(run.result.stdout_output, "myserver"))
        << shown(run.result.stdout_output, 500);

    json disabled = bad;
    disabled["disabled"] = true;
    run = startWith(dir, mock.baseUrl(), "", dumped(json{{"mcpServers", {{"myserver", disabled}}}}));
    ASSERT_FALSE(run.result.timedOut);
    EXPECT_TRUE(run.cleanStart) << shown(run.result.stderr_output, 500);

    // A server that is merely absent still starts when optional, and says so.
    const json absent = {{"command", "gaia-redteam-no-such-program"}, {"optional", true}};
    run = startWith(dir, mock.baseUrl(), "", dumped(json{{"mcpServers", {{"myserver", absent}}}}));
    ASSERT_FALSE(run.result.timedOut);
    EXPECT_TRUE(run.cleanStart) << shown(run.result.stderr_output, 500);
    EXPECT_TRUE(has(run.result.stderr_output, "marked optional")) << shown(run.result.stderr_output, 500);
}

TEST(RedTeamConfigFile, DisallowedToolsOnTheCommandLineRefuseWhatMatchesNothing) {
    TempDir dir("disallowed");
    bench::MockLlmServer mock;
    const std::vector<std::pair<std::string, bool>> cases = {
        {"file_write", true},      {"file_*", true},          {"FILE_WRITE", false},     {"no_such_tool", false},
        {"file_write,nope", false}, {std::string(300, 'a'), false}, {"mcp_*", false},  {"[", false},
        {"file_write,file_write", true}, {"*", true}};
    for (const auto& [value, accepted] : cases) {
        std::vector<std::string> args = {"--stdio"};
        args.insert(args.end(), kStdioFlags.begin(), kStdioFlags.end());
        args.push_back("--disallowed-tools");
        args.push_back(value);
        const ProcessResult r = runWithInput(dir, stdioEnv(dir, mock.baseUrl()), args, "", 60000);
        ASSERT_FALSE(r.timedOut) << value;
        ASSERT_FALSE(crashed(r.exitCode)) << value;
        EXPECT_EQ(r.exitCode == 0, accepted) << "--disallowed-tools " << value.substr(0, 40) << ": " << shown(r.stderr_output, 400);
        if (!accepted) EXPECT_TRUE(has(r.stderr_output, "--disallowed-tools")) << shown(r.stderr_output, 400);
    }
}

// =====================================================================================
// 3. The daemon sidecar's HTTP surface
// =====================================================================================

namespace {
constexpr const char* kToken = "redteam-sidecar-token-91c2";

class Sidecar {
public:
    explicit Sidecar(const std::string& modelUrl) : dir_("sidecar") {
        const std::string home = (dir_.path / "home").string();
        fs::create_directories(dir_.path / "home");
        const testsupport::EnvOverrides env = {{"GAIA_GAIA_SIDECAR_TOKEN", std::string(kToken)},
                                               {"GAIA_GAIA_SIDECAR_TOKEN_FILE", std::nullopt},
                                               {"GAIA_HOST_KEYCHAIN_SECRET_FILE", std::nullopt},
                                               {"LEMONADE_BASE_URL", modelUrl},
                                               {"LEMONADE_API_KEY", std::nullopt},
                                               {"GAIA_LEMONADE_EMBEDDED", std::nullopt},
                                               {"GAIA_CONFIG_FILE", std::nullopt},
                                               {"GAIA_CONFIG_DIR", std::nullopt},
                                               {"GAIA_BASE_URL", std::nullopt},
                                               {"GAIA_CPP_BASE_URL", std::nullopt},
                                               {"GAIA_API_KEY", std::nullopt},
                                               {"GAIA_MODEL_ID", std::string("mock-model")},
                                               {"GAIA_HOME", home},
                                               {"HOME", home},
                                               {"USERPROFILE", home},
                                               {"GAIACPP_CONFIG", (dir_.path / "no-config.json").string()}};
        child_ = std::make_unique<testsupport::ChildProcess>(
            std::vector<std::string>{GAIACPP_BIN, "--host", "127.0.0.1", "--port", "0"}, env, dir_.path.string(),
            (dir_.path / "sidecar.stdout").string(), (dir_.path / "sidecar.stderr").string());
        static const std::regex ready(R"(sidecar \(api [0-9.]+\) on http://127\.0\.0\.1:([0-9]+)\r?\n)");
        std::smatch m;
        std::string log;
        waitFor(
            [&] {
                log = readFile(dir_.path / "sidecar.stderr");
                return std::regex_search(log, m, ready) || !child_->running();
            },
            30000);
        if (m.empty()) throw std::runtime_error("the sidecar never printed its ready line: " + log);
        port_ = std::stoi(m[1].str());
        if (!waitFor([&] { return health(); }, 15000)) throw std::runtime_error("the sidecar never answered /health");
    }

    httplib::Client client(int readSeconds = 30) const {
        httplib::Client c("127.0.0.1", port_);
        c.set_connection_timeout(10);
        c.set_read_timeout(readSeconds);
        c.set_write_timeout(30);
        return c;
    }
    bool health() const {
        auto r = client(5).Get("/health");
        return r && r->status == 200;
    }
    bool running() { return child_->running(); }
    int port() const { return port_; }
    std::string stderrText() const { return readFile(dir_.path / "sidecar.stderr"); }
    fs::path home() const { return dir_.path / "home"; }

    httplib::Result send(const std::string& method, const std::string& path, const std::string& body,
                         const std::string& contentType = "application/json", bool auth = true) const {
        httplib::Request req;
        req.method = method;
        req.path = path;
        if (auth) req.set_header("Authorization", std::string("Bearer ") + kToken);
        if (method != "GET") {
            req.body = body;
            if (!contentType.empty()) req.set_header("Content-Type", contentType);
        }
        return client().send(req);
    }

private:
    TempDir dir_;
    std::unique_ptr<testsupport::ChildProcess> child_;
    int port_ = 0;
};

std::string sseReply(const std::string& content) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", content}}}}})},
                {"usage", {{"prompt_tokens", 120}, {"completion_tokens", 8}, {"total_tokens", 128}}}}
        .dump();
}

// The events of one /v1/gaia/query stream, and whether every data line was a JSON object.
std::vector<json> sseEvents(const std::string& body, bool& wellFormed) {
    std::vector<json> events;
    wellFormed = true;
    std::istringstream in(body);
    for (std::string line; std::getline(in, line);) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.rfind("data:", 0) != 0) continue;
        const size_t at = line.find_first_not_of(' ', 5);
        const json e = json::parse(at == std::string::npos ? std::string() : line.substr(at), nullptr, false);
        if (!e.is_object()) wellFormed = false;
        else events.push_back(e);
    }
    return events;
}

json sidecarHostile(std::mt19937_64& rng) {
    switch (rng() % 20) {
        case 0: return nullptr;
        case 1: return true;
        case 2: return 0;
        case 3: return -1;
        case 4: return 1.5;
        case 5: return 1e308;
        case 6: return 9223372036854775807ll;
        case 7: return "";
        case 8: return "../../../../etc/passwd";
        case 9: return std::string(1 + rng() % 5000, 'A');
        case 10: return json::array();
        case 11: return json::array({"*"});
        case 12: return json::array({"[", "\\", "?*?*?*?*?*?*?*?*?*?*?*?*?*?*?*b", std::string(300, 'x')});
        case 13: return json::array({1, nullptr, json::object()});
        case 14: return json::object();
        case 15: return json{{"a", json{{"b", json::array({1, 2, 3})}}}};
        case 16: return std::string("nul\0byte", 8);
        case 17: return "\xE2\x80\xAE" "session";
        case 18: {
            json many = json::array();
            for (int i = 0; i < 2000; ++i) many.push_back("file_" + std::to_string(i) + "*");
            return many;
        }
        default: return "s-" + randomHex(rng, 8);
    }
}
}  // namespace

TEST(RedTeamSidecar, HostileRequestsNeverCrashHangOrAnswer500) {
    const uint64_t seed = seedOr(0xB1A5ED0006ull);
    const int requests = 400 * scale();
    SCOPED_TRACE(seedNote(seed));
    std::mt19937_64 rng(seed);
    bench::MockLlmServer mock;
    mock.pushResponses(sseReply(json{{"thought", "done"}, {"answer", "fine"}}.dump()), requests + 50);
    std::unique_ptr<Sidecar> sidecar;
    ASSERT_NO_THROW(sidecar = std::make_unique<Sidecar>(mock.baseUrl()));

    const std::vector<std::string> fields = {"query",       "run_id",   "context",          "turns",     "session_id",
                                             "time_limit",  "disallowed_tools", "max_steps", "model",    "provider",
                                             "working_directory", "memory", "no_web", "attachments", "changes_turn_id",
                                             "dangerously_skip_permissions", "allowed_dirs", "unknown_field"};
    const std::vector<std::pair<std::string, std::string>> routes = {
        {"POST", "/v1/gaia/query"},
        {"POST", "/v1/gaia/query/%/cancel"},
        {"POST", "/v1/gaia/query/%/tool_decision"},
        {"POST", "/v1/gaia/query/%/respond"},
        {"POST", "/v1/gaia/query/%/followup"},
        {"POST", "/v1/gaia/sessions/%/internet"},
        {"GET", "/v1/gaia/sessions/%/grants"},
        {"DELETE", "/v1/gaia/sessions/%/grants"},
        {"GET", "/v1/gaia/sessions/%/tools"},
        {"POST", "/v1/gaia/memory"},
        {"PUT", "/v1/gaia/memory/%"},
        {"DELETE", "/v1/gaia/memory/%"},
        {"GET", "/v1/gaia/init"},
        {"GET", "/v1/gaia/%"},
    };
    const std::vector<std::string> ids = {"run-1", "..", "%2e%2e%2f", "a%00b", std::string(600, 'i'), "r%20x", "%",
                                          "run;drop", "run-\xE2\x80\xAE", "CON", "nul", "."};
    std::map<int, int> statuses;
    int streams = 0;
    for (int i = 0; i < requests; ++i) {
        auto [method, path] = routes[rng() % 4 == 0 ? rng() % routes.size() : 0];
        const size_t mark = path.find('%');
        if (mark != std::string::npos) path.replace(mark, 1, ids[rng() % ids.size()]);
        std::string body;
        std::string contentType = "application/json";
        const int shape = static_cast<int>(rng() % 12);
        const std::string runId = "rt-" + std::to_string(i);
        if (shape == 0) {
            body = randomBytes(rng, 1 + rng() % 500);
        } else if (shape == 1) {
            body = nested(rng() % 2 ? '{' : '[', rng() % 2 ? '}' : ']', 1 + rng() % 30000, rng() % 2);
        } else if (shape == 2) {
            body = sidecarHostile(rng).dump(-1, ' ', false, json::error_handler_t::replace);
        } else if (shape == 3) {  // well-formed, the wrong content type
            body = json{{"query", "hello"}, {"run_id", runId}, {"context", json::array()}}.dump();
            const char* types[] = {"text/plain", "", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x",
                                   "application/json; charset=utf-16"};
            contentType = types[rng() % 5];
        } else {
            json j = {{"query", "hello " + std::to_string(i)}, {"run_id", runId}, {"context", json::array()}};
            for (int k = 0, n = static_cast<int>(rng() % 4); k < n; ++k) j[fields[rng() % fields.size()]] = sidecarHostile(rng);
            if (rng() % 5 == 0) j["time_limit"] = rng() % 2 ? json(1) : sidecarHostile(rng);
            if (rng() % 5 == 0) j["disallowed_tools"] = sidecarHostile(rng);
            if (rng() % 6 == 0) j["session_id"] = sidecarHostile(rng);
            body = j.dump(-1, ' ', false, json::error_handler_t::replace);
            if (rng() % 15 == 0) body = body.substr(0, body.size() / 2);
        }
        const auto r = sidecar->send(method, path, body, contentType, rng() % 25 != 0);
        ASSERT_TRUE(r) << "no answer to " << method << " " << shown(path, 80) << " with body " << shown(body)
                       << " (" << httplib::to_string(r.error()) << "); sidecar running: " << sidecar->running()
                       << "; stderr tail: "
                       << shown(sidecar->stderrText().substr(sidecar->stderrText().size() > 800 ? sidecar->stderrText().size() - 800 : 0), 800);
        ++statuses[r->status];
        EXPECT_LT(r->status, 500) << method << " " << shown(path, 80) << " body " << shown(body) << " -> "
                                  << shown(r->body, 400);
        if (r->status == 200 && has(r->get_header_value("Content-Type"), "text/event-stream")) {
            ++streams;
            bool wellFormed = true;
            size_t terminals = 0;
            for (const auto& e : sseEvents(r->body, wellFormed)) terminals += isTerminal(e);
            EXPECT_TRUE(wellFormed) << shown(r->body, 600);
            EXPECT_EQ(terminals, 1u) << "body " << shown(body) << " -> " << shown(r->body, 900);
        } else if (r->status >= 400 && !r->body.empty()) {
            EXPECT_TRUE(json::parse(r->body, nullptr, false).is_object()) << "an error that is not JSON: " << shown(r->body);
        }
    }
    EXPECT_TRUE(sidecar->running());
    EXPECT_TRUE(sidecar->health());
    EXPECT_GT(streams, 0) << "no request ran a turn";
    std::string summary;
    for (const auto& [status, n] : statuses) summary += " " + std::to_string(status) + "x" + std::to_string(n);
    std::printf("[redteam] sidecar fuzz: %d requests, %d streamed turns, statuses:%s\n", requests, streams, summary.c_str());
}

TEST(RedTeamSidecar, AnOversizedBodyIsRefusedAndTheServerLives) {
    bench::MockLlmServer mock;
    std::unique_ptr<Sidecar> sidecar;
    ASSERT_NO_THROW(sidecar = std::make_unique<Sidecar>(mock.baseUrl()));
    const std::string big = json{{"query", std::string((64u << 20) + 1024, 'q')}, {"run_id", "big"}, {"context", json::array()}}.dump();
    const auto r = sidecar->send("POST", "/v1/gaia/query", big);
    // The server may answer 413 or drop the connection once the limit is passed; either way it lives.
    if (r) EXPECT_EQ(r->status, 413) << shown(r->body);
    EXPECT_TRUE(waitFor([&] { return sidecar->health(); }, 10000));
    EXPECT_TRUE(sidecar->running());
    EXPECT_EQ(mock.requestCount(), 0) << "an oversized query reached the model";
    // Just under the limit it is read, and refused or run without harm.
    const std::string under = json{{"query", std::string(8u << 20, 'q')}, {"run_id", "under"}, {"context", json::array()}}.dump();
    const auto r2 = sidecar->send("POST", "/v1/gaia/query", under);
    ASSERT_TRUE(r2);
    EXPECT_LT(r2->status, 500) << shown(r2->body);
    EXPECT_TRUE(sidecar->health());
}

TEST(RedTeamSidecar, ConcurrentRequestsOnOneSessionAndClientsThatLeaveMidStream) {
    const uint64_t seed = seedOr(0xB1A5ED0007ull);
    SCOPED_TRACE(seedNote(seed));
    bench::MockLlmServer mock;
    std::unique_ptr<Sidecar> sidecar;
    ASSERT_NO_THROW(sidecar = std::make_unique<Sidecar>(mock.baseUrl()));
    const std::string okReply = sseReply(json{{"thought", "done"}, {"answer", "fine"}}.dump());

    // Sixteen clients race for one session: each gets a turn or a clear refusal.
    for (int round = 0; round < 3 * scale(); ++round) {
        for (int i = 0; i < 16; ++i) mock.pushDelayedResponse(okReply, 200, 150);
        std::vector<std::thread> threads;
        std::vector<int> status(16, 0);
        std::vector<std::string> bodies(16);
        for (int t = 0; t < 16; ++t) {
            threads.emplace_back([&, t] {
                const json body = {{"query", "hello"}, {"run_id", "race-" + std::to_string(round) + "-" + std::to_string(t)},
                                   {"context", json::array()}, {"session_id", "shared-session"}};
                const auto r = sidecar->send("POST", "/v1/gaia/query", body.dump());
                status[static_cast<size_t>(t)] = r ? r->status : -1;
                if (r) bodies[static_cast<size_t>(t)] = r->body;
            });
        }
        for (auto& t : threads) t.join();
        int ran = 0;
        for (int t = 0; t < 16; ++t) {
            const int s = status[static_cast<size_t>(t)];
            ASSERT_TRUE(s == 200 || s == 409) << "status " << s << ": " << shown(bodies[static_cast<size_t>(t)]);
            if (s != 200) continue;
            ++ran;
            bool wellFormed = true;
            size_t terminals = 0;
            for (const auto& e : sseEvents(bodies[static_cast<size_t>(t)], wellFormed)) terminals += isTerminal(e);
            EXPECT_TRUE(wellFormed);
            EXPECT_EQ(terminals, 1u) << shown(bodies[static_cast<size_t>(t)], 900);
        }
        EXPECT_GE(ran, 1);
        mock.clearQueue();
    }

    // Clients that leave mid-stream: the turn they started must not hold the session forever.
    std::mt19937_64 rng(seed);
    for (int i = 0; i < 12 * scale(); ++i) {
        mock.clearQueue();
        mock.pushDelayedResponse(okReply, 200, 300 + static_cast<int>(rng() % 400));
        httplib::Client c = sidecar->client(10);
        httplib::Request req;
        req.method = "POST";
        req.path = "/v1/gaia/query";
        req.set_header("Authorization", std::string("Bearer ") + kToken);
        req.set_header("Content-Type", "application/json");
        req.body = json{{"query", "hello"}, {"run_id", "leave-" + std::to_string(i)}, {"context", json::array()},
                        {"session_id", "leaver-session"}}
                       .dump();
        size_t seen = 0;
        const size_t leaveAfter = rng() % 3 == 0 ? 0 : 1 + rng() % 200;
        req.content_receiver = [&](const char*, size_t n, uint64_t, uint64_t) {
            seen += n;
            return seen <= leaveAfter;  // false: hang up
        };
        (void)c.send(req);
        // The session frees itself: a later turn on it is accepted within a few seconds.
        mock.pushResponse(okReply);
        int last = 0;
        const bool freed = static_cast<bool>(testsupport::waitUntil(
            [&] {
                const json body = {{"query", "again"}, {"run_id", "after-" + std::to_string(i) + "-" + randomHex(rng, 6)},
                                   {"context", json::array()}, {"session_id", "leaver-session"}};
                const auto r = sidecar->send("POST", "/v1/gaia/query", body.dump());
                last = r ? r->status : -1;
                return last == 200;
            },
            "the session to accept a new turn", milliseconds(20000), milliseconds(100)));
        ASSERT_TRUE(freed) << "after client " << i << " left mid-stream the session answers " << last << " for 20 s";
    }
    EXPECT_TRUE(sidecar->running());
    EXPECT_TRUE(sidecar->health());
}

// Found by the fuzz above on MSVC: a settings file nested thousands of levels deep crashed gaiacpp
// (0xC0000005), because copying the parsed value recurses once per level. Every config file gaiacpp
// reads is now refused past a small depth, by name.
TEST(RedTeamConfigFile, ADeeplyNestedSettingsOrMcpFileIsRefusedNotCrashedOn) {
    TempDir dir("deep");
    bench::MockLlmServer mock;
    for (const size_t depth : {size_t(65), size_t(5000), size_t(20000), size_t(400000)}) {
        for (const char open : {'{', '['}) {
            const std::string text = nested(open, open == '{' ? '}' : ']', depth, true);
            const ConfigRun settings = startWith(dir, mock.baseUrl(), text);
            ASSERT_FALSE(settings.result.timedOut) << "hung at depth " << depth;
            ASSERT_FALSE(crashed(settings.result.exitCode)) << "exit " << settings.result.exitCode << " at depth " << depth;
            EXPECT_NE(settings.result.exitCode, 0) << "depth " << depth;
            EXPECT_FALSE(settings.cleanStart) << "depth " << depth;
            const std::string said = settings.result.stderr_output + settings.result.stdout_output;
            EXPECT_NE(said.find("settings.json"), std::string::npos) << said.substr(0, 400);
            EXPECT_NE(said.find("levels deep"), std::string::npos) << said.substr(0, 400);

            const ConfigRun mcp = startWith(dir, mock.baseUrl(), "", text);
            ASSERT_FALSE(mcp.result.timedOut) << "hung on an MCP config at depth " << depth;
            ASSERT_FALSE(crashed(mcp.result.exitCode)) << "exit " << mcp.result.exitCode << " at depth " << depth;
            EXPECT_NE(mcp.result.exitCode, 0) << "depth " << depth;
            const std::string mcpSaid = mcp.result.stderr_output + mcp.result.stdout_output;
            EXPECT_NE(mcpSaid.find("levels deep"), std::string::npos) << mcpSaid.substr(0, 400);
        }
    }
}

#endif  // GAIACPP_BIN
