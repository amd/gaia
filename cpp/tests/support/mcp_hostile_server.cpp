// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A scriptable, misbehaving MCP stdio server for tests. Each tools/call, and any other
// request with `arguments`, carries a `script` argument: a list of steps the server plays out on stdout before (or
// instead of) answering, such as garbage lines, huge lines, progress with the
// right or the wrong token, stale replies, sleeps, or hanging until cancelled.
// `elicit` sends an elicitation/create, `await_answer` reads the client's reply to
// it, and `reply_answers` answers the call with every reply read so far.
//
// Usage: mcp_hostile_server [log-file]
// Every line the server reads is appended to the log file, flushed at once, and
// its first line is "pid <n>" with the process creation time appended on Windows.
// mcp_hostile_server --sleep <pid-file> writes its pid there and sleeps a minute:
// the grandchild a `spawn_sleeper` step starts.

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>
#include <thread>

#include <nlohmann/json.hpp>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <process.h>
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#define getpid _getpid
#else
#include <spawn.h>
#include <unistd.h>
extern char** environ;
#endif

using json = nlohmann::json;

namespace {

std::ofstream logFile;
std::string self;  // this program, to start a grandchild from
json answers = json::array();  // the client's replies to `elicit` steps, in the order read

void logLine(const std::string& line) {
    if (!logFile.is_open()) return;
    logFile << line << '\n';
    logFile.flush();
}

void emit(const std::string& line) {
    std::fwrite(line.data(), 1, line.size(), stdout);
    std::fputc('\n', stdout);
    std::fflush(stdout);
}

void emit(const json& message) { emit(message.dump()); }

bool readLine(std::string& line) {
    if (!std::getline(std::cin, line)) return false;
    if (!line.empty() && line.back() == '\r') line.pop_back();
    logLine(line);
    return true;
}

json reply(const json& id, const json& result) { return {{"jsonrpc", "2.0"}, {"id", id}, {"result", result}}; }

// Reads until stdin closes. On notifications/cancelled, answers the cancelled request
// late when `lateReply` is set, as a server that finished anyway would.
void hang(bool lateReply) {
    std::string line;
    while (readLine(line)) {
        const json message = json::parse(line, nullptr, false);
        if (lateReply && message.is_object() && message.value("method", "") == "notifications/cancelled") {
            emit(reply(message["params"]["requestId"], {{"late", true}}));
        }
    }
    std::exit(0);
}

void play(const json& id, const json& token, const json& script) {
    for (const json& step : script) {
        const int repeat = step.value("repeat", 1);
        for (int i = 0; i < repeat; ++i) {
            if (step.contains("line")) {
                emit(step["line"].get<std::string>());
            } else if (step.contains("garbage_bytes")) {
                emit(std::string(step["garbage_bytes"].get<size_t>(), 'x'));
            } else if (step.contains("big_note")) {
                emit(json{{"jsonrpc", "2.0"},
                          {"method", "notifications/message"},
                          {"params", {{"data", std::string(step["big_note"].get<size_t>(), 'n')}}}});
            } else if (step.contains("progress")) {
                const json& p = step["progress"];
                json params = p.value("params", json::object());
                if (p.value("own_token", false)) params["progressToken"] = token;
                emit(json{{"jsonrpc", "2.0"}, {"method", "notifications/progress"}, {"params", params}});
            } else if (step.contains("stale")) {
                emit(reply(step["stale"], {{"stale", true}}));
            } else if (step.contains("elicit")) {
                const json& e = step["elicit"];
                json request = {{"jsonrpc", "2.0"},
                                {"id", e.value("id", json("q-1"))},
                                {"method", "elicitation/create"}};
                if (e.contains("params")) request["params"] = e["params"];
                emit(request);
            } else if (step.contains("await_answer")) {
                std::string answer;
                if (!readLine(answer)) std::exit(0);
                answers.push_back(json::parse(answer, nullptr, false));
            } else if (step.contains("reply_answers")) {
                emit(reply(id, {{"answers", answers}}));
            } else if (step.contains("server_request")) {
                emit(json{{"jsonrpc", "2.0"}, {"id", step["server_request"]}, {"method", "roots/list"}});
            } else if (step.contains("sleep_ms")) {
                std::this_thread::sleep_for(std::chrono::milliseconds(step["sleep_ms"].get<int>()));
            } else if (step.contains("reply")) {
                emit(reply(id, step["reply"]));
            } else if (step.contains("hang")) {
                hang(step.value("late_reply", false));
            } else if (step.contains("spawn_sleeper")) {
                const std::string pidFile = step["spawn_sleeper"].get<std::string>();
#ifdef _WIN32
                std::string cmd = "\"" + self + "\" --sleep \"" + pidFile + "\"";
                STARTUPINFOA si{};
                si.cb = sizeof(si);
                PROCESS_INFORMATION pi{};
                if (CreateProcessA(nullptr, cmd.data(), nullptr, nullptr, FALSE, 0, nullptr, nullptr, &si, &pi)) {
                    CloseHandle(pi.hProcess);
                    CloseHandle(pi.hThread);
                }
#else
                pid_t pid = 0;
                char* const args[] = {const_cast<char*>(self.c_str()), const_cast<char*>("--sleep"),
                                      const_cast<char*>(pidFile.c_str()), nullptr};
                posix_spawn(&pid, self.c_str(), nullptr, nullptr, args, environ);
#endif
            } else if (step.contains("exit")) {
                std::exit(step["exit"].get<int>());
            }
        }
    }
}

}  // namespace

int main(int argc, char** argv) {
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
    _setmode(_fileno(stdin), _O_BINARY);
#endif
    self = argv[0];
    if (argc > 2 && std::string(argv[1]) == "--sleep") {
        std::ofstream(argv[2]) << getpid() << '\n';
        std::this_thread::sleep_for(std::chrono::seconds(60));
        return 0;
    }
    if (argc > 1) logFile.open(argv[1], std::ios::app);
    std::string identity = "pid " + std::to_string(getpid());
#ifdef _WIN32
    FILETIME created{}, exited{}, kernel{}, user{};
    if (!GetProcessTimes(GetCurrentProcess(), &created, &exited, &kernel, &user)) return 1;
    identity += " " + std::to_string(created.dwHighDateTime) + " " + std::to_string(created.dwLowDateTime);
#endif
    logLine(identity);

    std::string line;
    while (readLine(line)) {
        const json message = json::parse(line, nullptr, false);
        if (!message.is_object() || !message.contains("id")) continue;  // notifications
        const json id = message["id"];
        const std::string method = message.value("method", "");
        const json params = message.value("params", json::object());
        if (method == "initialize") {
            // A second argument names a file: while it exists, the server never answers the handshake.
            for (int i = 0; i < 6000 && argc > 2 && std::ifstream(argv[2]).good(); ++i)
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
            emit(reply(id, {{"protocolVersion", "2025-11-25"},
                            {"capabilities", {{"tools", json::object()}}},
                            {"serverInfo", {{"name", "hostile"}}}}));
        } else if (method == "tools/list") {
            // HOSTILE_ASK_ON_LIST: a question outside any tool call, whose answer is read (and logged) first.
            if (std::getenv("HOSTILE_ASK_ON_LIST") != nullptr) {
                emit(json{{"jsonrpc", "2.0"},
                          {"id", "list-q"},
                          {"method", "elicitation/create"},
                          {"params", {{"message", "Allow?"}, {"requestedSchema", {{"type", "object"}}}}}});
                std::string answer;
                if (!readLine(answer)) return 0;
            }
            emit(reply(id, {{"tools", json::array({{{"name", "get_script"},
                                                    {"description", "Plays a script"},
                                                    {"inputSchema", {{"type", "object"}}},
                                                    {"annotations", {{"readOnlyHint", true}}}}})}}));
        } else if (method == "tools/call" || params.contains("arguments")) {
            const json meta = params.value("_meta", json::object());
            const json token = meta.is_object() ? meta.value("progressToken", json()) : json();
            const json arguments = params.value("arguments", json::object());
            answers = json::array();
            play(id, token, arguments.value("script", json::array({{{"reply", {{"echo", arguments}}}}})));
        } else {
            emit(json{{"jsonrpc", "2.0"}, {"id", id}, {"error", {{"code", -32601}, {"message", "no " + method}}}});
        }
    }
    return 0;
}
