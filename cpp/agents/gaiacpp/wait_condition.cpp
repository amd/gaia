// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "wait_condition.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <string>
#include <thread>

#include "bash_tools.h"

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

}  // namespace

std::string waitCommandAsRun(const json& args) {
    const std::string command = args.value("command", "");
    const auto dir = args.find("working_directory");
    const std::string directory = dir != args.end() && dir->is_string() ? dir->get<std::string>() : "";
    return directory.empty() ? command : "cd " + singleQuoted(directory) + " && " + command;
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
    info.grantScope = shell.grantScope;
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
        const std::string directory = args.value("working_directory", "");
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

ToolInfo sleepTool(std::function<bool()> cancelled) {
    ToolInfo info;
    info.name = "sleep";
    info.description =
        "Wait before continuing: until a rate limit resets, or because the user asked you to wait. To wait for "
        "something to become ready, use wait_for_condition instead.";
    info.parameters = {
        {"seconds", ToolParamType::NUMBER, true,
         "How long to wait, more than 0 and at most 300. For longer, tell the user when to retry; don't chain "
         "sleeps."},
        {"reason", ToolParamType::STRING, false, "What you are waiting for."},
    };
    info.policy = ToolPolicy::ALLOW;
    info.onDemand = true;
    info.callback = [cancelled = std::move(cancelled)](const json& args) -> json {
        const auto given = args.find("seconds");
        const bool isNumber = given != args.end() && given->is_number();
        const double seconds = isNumber ? given->get<double>() : 0.0;
        const std::string shown = given == args.end() ? std::string("nothing") : given->dump();
        const std::string limit = std::to_string(static_cast<int>(kSleepMaxSeconds));
        if (!isNumber || !std::isfinite(seconds) || seconds <= 0) {
            return refusal("sleep needs seconds greater than 0 and at most " + limit + "; got " + shown +
                           ", so nothing was waited. If what you were waiting for is already due, continue without "
                           "sleeping.");
        }
        if (seconds > kSleepMaxSeconds) {
            return refusal("sleep waits at most " + limit + " seconds; got " + shown +
                           ", so nothing was waited. That is too long to wait in this turn, so do not chain sleep "
                           "calls. Tell the user what you are waiting for and when to retry, then end your turn.");
        }
        const std::string reason = args.value("reason", "");
        const auto start = Clock::now();
        const auto deadline = start + std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double>(seconds));
        bool stopped = false;
        for (;;) {
            if (cancelled && cancelled()) {
                stopped = true;
                break;
            }
            const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - Clock::now()).count();
            if (left <= 0) break;
            // In short steps, so Stop lands within a moment.
            std::this_thread::sleep_for(std::chrono::milliseconds(std::min<long long>(250, left)));
        }
        const double slept = std::chrono::duration<double>(Clock::now() - start).count();
        if (stopped) {
            return {{"status", "cancelled"},
                    {"cancelled", true},
                    {"slept_seconds", slept},
                    {"requested_seconds", seconds},
                    {"reason", reason},
                    {"message", "The wait was stopped early because a stop was requested."}};
        }
        json done = {{"status", "success"}, {"slept_seconds", slept}, {"reason", reason}};
        // The turn's time limit cut the wait: say so, or the model retries as if it had all passed.
        const auto wanted = args.find("requested_seconds");
        if (wanted != args.end() && wanted->is_number() && wanted->get<double>() > seconds) {
            done["requested_seconds"] = wanted->get<double>();
            done["message"] = "Slept less than asked: this turn is almost out of time. What you were waiting for "
                              "may not be ready yet.";
        }
        return done;
    };
    return info;
}

}  // namespace gaia
