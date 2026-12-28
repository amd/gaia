// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "wait_condition.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <string>
#include <thread>

#include <gaia/security.h>
#include <gaia/utf8.h>

#include "bash_tools.h"
#include "path_utils.h"

namespace gaia {

namespace {

using Clock = std::chrono::steady_clock;

json refusal(const std::string& error) {
    return {{"status", "error"}, {"error", error}, {"executed", false}, {"has_errors", true}};
}

std::string singleQuoted(const std::string& s) {
    std::string out = "'";
    for (char c : s) out += c == '\'' ? std::string("'\\''") : std::string(1, c);
    return out + "'";
}

bool intArg(const json& args, const char* key, int fallback, int* out) {
    if (!args.contains(key) || args[key].is_null()) {
        *out = fallback;
        return true;
    }
    if (args[key].is_number_integer()) {
        *out = args[key].get<int>();
        return true;
    }
    if (args[key].is_string()) {
        try {
            size_t used = 0;
            const std::string text = args[key].get<std::string>();
            *out = std::stoi(text, &used);
            return used == text.size();
        } catch (const std::exception&) {
            return false;
        }
    }
    return false;
}

std::string waitDirectory(const json& args) {
    const auto dir = args.find("working_directory");
    return dir != args.end() && dir->is_string() ? paths::expandUser(dir->get<std::string>()) : "";
}

}  // namespace

std::string waitPromptFolder(const json& args, const std::string& cwd) {
    namespace fs = std::filesystem;
    const std::string directory = waitDirectory(args);
    if (directory.empty()) return cwd;
    const auto target = fs::u8path(paths::fromShellPath(directory));
    return (fs::u8path(cwd) / target).make_preferred().u8string();
}

std::string waitCommandAsRun(const json& args) {
    const std::string command = args.value("command", "");
    const std::string directory = waitDirectory(args);
    return directory.empty() ? command : "cd " + singleQuoted(directory) + " && " + command;
}

ToolInfo sleepTool(std::function<bool()> cancelled) {
    ToolInfo info;
    info.name = "sleep";
    info.description = "Wait for a requested delay or a rate limit reset. Do not chain waits. "
                       "Use wait_for_condition to poll a command.";
    info.parameters = {
        {"seconds", ToolParamType::NUMBER, true, "Seconds to wait, greater than zero and at most 300."},
        {"reason", ToolParamType::STRING, false, "Why the pause is necessary."},
    };
    info.policy = ToolPolicy::ALLOW;
    info.usesWorkingFolder = false;
    info.callback = [cancelled = std::move(cancelled)](const json& args) -> json {
        if (!cancelled) return refusal("Cannot wait without a cancellation check.");
        const double seconds = args.value("seconds", 0.0);
        if (!std::isfinite(seconds) || seconds <= 0 || seconds > 300)
            return refusal("Wait more than 0 and at most 300 seconds. For longer delays, tell the user when to retry.");
        const auto start = Clock::now();
        const auto until = start + std::chrono::ceil<Clock::duration>(std::chrono::duration<double>(seconds));
        bool stopped = false;
        for (;;) {
            if (cancelled()) {
                stopped = true;
                break;
            }
            const auto now = Clock::now();
            if (now >= until) break;
            std::this_thread::sleep_until(std::min(until, now + std::chrono::milliseconds(100)));
        }
        const auto elapsed = std::chrono::duration<double>(Clock::now() - start).count();
        const std::time_t finished = std::time(nullptr);
        std::tm local{};
#ifdef _WIN32
        localtime_s(&local, &finished);
#else
        localtime_r(&finished, &local);
#endif
        char stamp[48]{};
        std::strftime(stamp, sizeof stamp, "%Y-%m-%dT%H:%M:%S%z", &local);
        json result = {{"status", stopped ? "cancelled" : "success"}, {"slept_seconds", std::round(elapsed * 100) / 100},
                       {"reason", args.value("reason", "")}, {"finished_at", stamp}};
        if (stopped) {
            result["requested_seconds"] = seconds;
            result["message"] = "Wait interrupted by cancellation or the turn limit.";
        }
        return result;
    };
    return info;
}

std::string onceOnlyWaitRefusal(const json& args) {
    const auto command = args.find("command");
    if (command == args.end() || !command->is_string()) return "";
    const std::string text = command->get<std::string>();
    if (!approvedOneTimeOnly(text, !BashTools::detectShell().empty())) return "";
    return "Not run: `" + utf8Clip(text, 200) + "` needs the user's approval each time it runs, so it "
           "can't be polled. Run it once with bash_execute instead, or wait on a plain check such as "
           "`test -f <file>` or `curl -sf <url>`.";
}

ToolInfo waitForConditionTool(const ToolInfo& shell, std::function<bool()> cancelled) {
    ToolInfo info;
    info.name = "wait_for_condition";
    info.description =
        "Wait until a shell command succeeds instead of sleeping and re-checking: give it a command that exits 0 "
        "once the thing is ready, and it polls every 5s, giving up at 120s by default, 600s at most. One agent "
        "step covers the whole wait: don't re-poll in the loop. Returns 'condition_met', the probe count, and "
        "the last probe's output. Deadline expiry is an error, not a quiet False.";
    info.parameters = {
        {"command", ToolParamType::STRING, true,
         "The predicate: exits 0 once the condition holds, non-zero until then. Runs like bash_execute."},
        {"working_directory", ToolParamType::STRING, false, "Directory to run the predicate in"},
        {"timeout", ToolParamType::INTEGER, false, "Give up after this many seconds (max 600)"},
        {"poll_interval", ToolParamType::INTEGER, false, "Seconds between checks (5-60)"},
    };
    info.policy = shell.policy;
    if (shell.grantScope) {
        // A standing approval must cover the same working folder that the
        // confirmation check sees, including on each subsequent wait.
        info.grantScope = [scope = shell.grantScope](const json& args) {
            return scope(json{{"command", waitCommandAsRun(args)}});
        };
    }
    if (shell.needsConfirm) {
        info.needsConfirm = [needs = shell.needsConfirm](const json& args) {
            return needs(json{{"command", waitCommandAsRun(args)}});
        };
    }
    info.callback = [probe = shell.callback, cancelled = std::move(cancelled)](
                        const json& args) -> json {
        const std::string command = args.value("command", "");
        if (command.empty()) return refusal("command parameter is required");
        int timeout = 0;
        int pollInterval = 0;
        if (!intArg(args, "timeout", kWaitDefaultTimeout, &timeout) ||
            !intArg(args, "poll_interval", kWaitDefaultPollInterval, &pollInterval)) {
            return refusal("timeout and poll_interval must be whole seconds, got timeout=" +
                           (args.contains("timeout") ? args["timeout"].dump() : std::string("null")) +
                           ", poll_interval=" +
                           (args.contains("poll_interval") ? args["poll_interval"].dump() : std::string("null")) +
                           ".");
        }
        if (timeout <= 0 || timeout > kWaitMaxTimeout) {
            return refusal("timeout must be between 1 and " + std::to_string(kWaitMaxTimeout) + " seconds, got " +
                           std::to_string(timeout) + ". A longer wait than " + std::to_string(kWaitMaxTimeout) +
                           "s is the agent hanging, not waiting: report progress to the user and wait again if the "
                           "condition is still worth waiting for.");
        }
        if (pollInterval < kWaitMinPollInterval || pollInterval > kWaitMaxPollInterval) {
            return refusal("poll_interval must be between " + std::to_string(kWaitMinPollInterval) + " and " +
                           std::to_string(kWaitMaxPollInterval) + " seconds, got " + std::to_string(pollInterval) +
                           ". The floor keeps a wait from hammering the machine with probes.");
        }
        std::string wrapped = command;
        const std::string directory = paths::expandUser(args.value("working_directory", ""));
        if (!directory.empty()) {
            if (BashTools::detectShell().empty()) {
                return refusal("working_directory needs bash, and this PC runs commands in cmd.exe. Put a cd in "
                               "the command, or install Git for Windows.");
            }
            wrapped = "(cd " + singleQuoted(directory) + " && " + command + ")";
        }

        const auto start = Clock::now();
        const auto deadline = start + std::chrono::seconds(timeout);
        const auto elapsed = [&] { return std::chrono::duration<double>(Clock::now() - start).count(); };
        const auto stopped = [&](int polls, bool probeRan) {
            json out = {{"status", "error"},
                        {"error", "Wait for '" + command + "' was stopped after " + std::to_string(polls) +
                                      " check(s); the condition was never met."},
                        {"condition_met", false},
                        {"cancelled", true},
                        {"command", command},
                        {"polls", polls},
                        {"timeout", timeout},
                        {"elapsed_seconds", elapsed()},
                        {"has_errors", true}};
            if (!probeRan) out["executed"] = false;
            return out;
        };

        int polls = 0;
        json last = json::object();
        for (;;) {
            if (cancelled && cancelled()) return stopped(polls, polls > 0);
            const auto remaining =
                std::chrono::duration_cast<std::chrono::seconds>(deadline - Clock::now()).count();
            const int probeSeconds = static_cast<int>(std::max<long long>(1, std::min<long long>(remaining, kWaitProbeTimeoutSeconds)));
            last = probe(json{{"command", wrapped}, {"timeout_ms", probeSeconds * 1000}});
            ++polls;
            if (!last.is_object()) last = json::object();
            if (last.value("cancelled", false)) return stopped(polls, true);

            // No exit code means the predicate never ran (refused, bad folder): polling it only burns the deadline.
            if (!last.contains("exit_code") && !last.value("timed_out", false)) {
                last["condition_met"] = false;
                last["command"] = command;
                last["polls"] = polls;
                last["hint"] = "The predicate itself could not run, so the wait stopped immediately. Fix the command "
                               "above, then wait again.";
                return last;
            }
            if (last.value("exit_code", -1) == 0 && !last.value("timed_out", false)) {
                return {{"status", "success"},
                        {"condition_met", true},
                        {"command", command},
                        {"elapsed_seconds", elapsed()},
                        {"polls", polls},
                        {"poll_interval_seconds", pollInterval},
                        {"timeout", timeout},
                        {"stdout", last.value("stdout", "")},
                        {"stderr", last.value("stderr", "")},
                        {"cwd", last.value("cwd", "")},
                        {"has_errors", false}};
            }
            const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - Clock::now()).count();
            if (left <= 0) break;
            // In short steps, so Stop lands within a moment instead of at the next probe.
            for (long long waited = 0, total = std::min<long long>(left, pollInterval * 1000LL); waited < total;) {
                if (cancelled && cancelled()) return stopped(polls, true);
                const int step = static_cast<int>(std::min<long long>(250, total - waited));
                std::this_thread::sleep_for(std::chrono::milliseconds(step));
                waited += step;
            }
        }

        const double took = elapsed();
        json out = {{"status", "error"},
                    {"error", "Condition '" + command + "' was still not true " + std::to_string(static_cast<int>(took)) +
                                  "s later (deadline " + std::to_string(timeout) + "s, checked " +
                                  std::to_string(polls) + " time(s) every " + std::to_string(pollInterval) +
                                  "s). Last exit code: " +
                                  (last.contains("exit_code") ? last["exit_code"].dump() : std::string("none")) + "."},
                    {"condition_met", false},
                    {"timed_out", true},
                    {"has_errors", true},
                    {"command", command},
                    {"elapsed_seconds", took},
                    {"polls", polls},
                    {"poll_interval_seconds", pollInterval},
                    {"timeout", timeout},
                    {"last_return_code", last.contains("exit_code") ? last["exit_code"] : json(nullptr)},
                    {"stdout", last.value("stdout", "")},
                    {"stderr", last.value("stderr", "")},
                    {"cwd", last.value("cwd", "")},
                    {"hint", "The last check's output is above: read it before waiting again. Whatever you are "
                             "waiting for is slow, stuck, or never going to happen; tell the user which. A single "
                             "wait is capped at " + std::to_string(kWaitMaxTimeout) + "s."}};
        return out;
    };
    return info;
}

}  // namespace gaia
