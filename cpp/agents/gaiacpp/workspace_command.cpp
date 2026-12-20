// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#include "workspace_command.h"

#ifdef __linux__
#include <gaia/process.h>
#include <array>
#include <chrono>
#include <cstdlib>
#include <fcntl.h>
#include <iostream>
#include <mutex>
#include <signal.h>
#include <poll.h>
#include <spawn.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

namespace gaia {
#ifdef __linux__
namespace {
using Clock = std::chrono::steady_clock;

struct Channel {
    int fd[2] = {-1, -1};
    pid_t pid = -1;
    ~Channel() {
        for (int f : fd) if (f >= 0) close(f);
        if (pid > 0) {
            // EOF tells the guard to cancel, reap the command and settle protected paths.
            while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {}
        }
    }
};

json exchangeWithGuard(const json& request, int timeoutMs) {
    const char* python = std::getenv("GAIA_WORKSPACE_PYTHON");
    if (!python || python[0] != '/') throw std::runtime_error("No installed workspace guard");
    const std::string line = request.dump() + "\n";
    if (line.size() > 1024 * 1024) throw std::runtime_error("Workspace request exceeds 1 MiB");
    Channel channel;
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, channel.fd) < 0)
        throw std::runtime_error("Cannot create workspace channel");
    // The guard needs paths to mask (including token *file* locations), never
    // credentials or application loader configuration. The command gets a
    // smaller environment still, built by the guard.
    std::vector<std::string> env{"GAIA_NO_DOTENV=1"};
    for (const char* key : {"HOME", "GAIA_HOME", "GAIA_CONFIG_DIR", "USER", "PATH", "LANG", "LC_ALL", "TERM", "TMPDIR",
                            "XDG_RUNTIME_DIR", "XAUTHORITY"}) {
        if (const char* value = std::getenv(key)) env.push_back(std::string(key) + "=" + value);
    }
    for (char** entry = environ; *entry; ++entry) {
        const std::string pair = *entry;
        const size_t eq = pair.find('=');
        if (eq != std::string::npos && eq >= 11 && pair.compare(eq - 11, 11, "_TOKEN_FILE") == 0)
            env.push_back(pair);
    }
    std::vector<char*> envp;
    for (auto& entry : env) envp.push_back(entry.data());
    envp.push_back(nullptr);
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) throw std::runtime_error("Cannot prepare workspace guard");
    // No shell or PATH lookup. Never import a Python module from the task directory.
    const char* argv[] = {python, "-I", "-B", "-m", "gaia.workspace_command", nullptr};
    pid_t pid = -1;
    const bool failed = posix_spawn_file_actions_adddup2(&actions, channel.fd[1], 3) ||
                        posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0) ||
                        posix_spawn_file_actions_adddup2(&actions, 2, 1) ||
                        posix_spawn(&pid, python, &actions, nullptr, const_cast<char**>(argv), envp.data());
    posix_spawn_file_actions_destroy(&actions);
    if (failed) throw std::runtime_error("Cannot start workspace guard");
    channel.pid = pid;
    close(channel.fd[1]);
    channel.fd[1] = -1;
    const int fd = channel.fd[0];
    // The daemon allows five seconds for /version, including a cold guard
    // probe. Keep the longer cleanup allowance for actual commands only.
    const bool probe = request.value("probe", false);
    const auto end = Clock::now() + std::chrono::milliseconds(timeoutMs) + std::chrono::seconds(probe ? 3 : 20);
    std::string response;
    size_t sent = 0;
    bool stopped = false;
    for (;;) {
        if (!stopped && (Clock::now() >= end || CommandCancelScope::requested())) {
            // A probe never owns a workspace. A running guard must instead
            // see EOF so it can settle even when its caller cancels.
            if (probe) {
                kill(pid, SIGKILL);
                throw std::runtime_error("Workspace availability probe timed out or was cancelled");
            }
            shutdown(fd, SHUT_WR);
            stopped = true;
        }
        const bool sending = !stopped && sent < line.size();
        pollfd p{fd, static_cast<short>(sending ? POLLOUT : POLLIN), 0};
        int ready = poll(&p, 1, 100);
        if (ready == 0 || (ready < 0 && errno == EINTR)) continue;
        if (ready < 0) throw std::runtime_error("Workspace guard poll failed");
        if (sending) {
            ssize_t n = send(fd, line.data() + sent, line.size() - sent, MSG_NOSIGNAL | MSG_DONTWAIT);
            if (n < 0 && (errno == EAGAIN || errno == EINTR)) continue;
            if (n <= 0) throw std::runtime_error("Workspace guard did not accept the command");
            sent += static_cast<size_t>(n);
            continue;
        }
        std::array<char, 16384> buf;
        ssize_t n = recv(fd, buf.data(), buf.size(), 0);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 || response.size() > 2 * 1024 * 1024) throw std::runtime_error("Invalid workspace response");
        if (!n) break;
        response.append(buf.data(), n);
    }
    if (stopped) return {{"status", "error"}, {"cancelled", true}, {"error", "Workspace command stopped"}};
    return json::parse(response);
}
}  // namespace
#endif

json workspaceCommandsAsk() {
#ifdef __linux__
    if (access("/usr/bin/bwrap", X_OK) != 0) return "not_installed";
    if (!std::getenv("GAIA_WORKSPACE_PYTHON")) return "blocked";
    static std::mutex mu;
    static Clock::time_point until;
    static json reason;
    std::lock_guard<std::mutex> lock(mu);
    if (Clock::now() >= until) {
        try {
            const json reply = exchangeWithGuard({{"probe", true}}, 0);
            reason = reply.at("commands_ask");
        } catch (const std::exception& e) {
            std::cerr << "[gaiacpp] workspace commands require approval: " << e.what() << std::endl;
            reason = "blocked";
        }
        until = Clock::now() + std::chrono::seconds(60);
    }
    return reason;
#else
    return "unsupported_os";
#endif
}

std::optional<json> runWorkspaceCommand(const json& args, const std::string& cwd,
                                        const std::vector<std::string>& roots,
                                        const std::set<std::string>& withheld) {
#ifdef __linux__
    if (roots.empty() || !workspaceCommandsAsk().is_null()) return std::nullopt;
    try {
        int timeout = args.value("timeout_ms", 120000);
        if (timeout <= 0) timeout = 120000;
        auto reply = exchangeWithGuard({{"command", args.at("command")}, {"cwd", cwd}, {"roots", roots},
                                        {"withheld", withheld}, {"timeout_ms", timeout}}, timeout);
        if (reply.value("ask", false)) return std::nullopt;
        return reply;
    } catch (const std::exception& e) {
        return json{{"status", "error"}, {"error", std::string("Workspace guard failed: ") + e.what()}};
    }
#else
    return std::nullopt;
#endif
}
}  // namespace gaia
