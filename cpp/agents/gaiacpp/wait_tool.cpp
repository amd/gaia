// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "wait_tool.h"

#include <chrono>
#include <cmath>
#include <ctime>
#include <sstream>
#include <string>
#include <thread>

namespace gaia {

namespace {

constexpr double kMaxSleepSeconds = 300.0;
constexpr auto kStopPoll = std::chrono::milliseconds(500);

std::string plain(double value) {
    std::ostringstream out;
    out << value;
    return out.str();
}

// Local time with its UTC offset, as Python's isoformat(timespec="seconds") writes it.
std::string nowLocalIso() {
    const std::time_t now = std::time(nullptr);
    std::tm local{};
#ifdef _WIN32
    localtime_s(&local, &now);
#else
    localtime_r(&now, &local);
#endif
    char text[40];
    std::strftime(text, sizeof text, "%Y-%m-%dT%H:%M:%S%z", &local);
    std::string iso = text;
    if (iso.size() >= 5) iso.insert(iso.size() - 2, ":");  // +0100 -> +01:00
    return iso;
}

}  // namespace

ToolInfo sleepTool(std::function<bool()> stopped) {
    ToolInfo info;
    info.name = "sleep";
    info.description =
        "Wait before continuing: until a rate limit resets, or because the user asked you to wait.";
    info.parameters = {
        {"seconds", ToolParamType::NUMBER, true,
         "How long to wait, more than 0 and at most 300. For longer, tell the user when to retry; don't chain sleeps."},
        {"reason", ToolParamType::STRING, false, "What you are waiting for."},
    };
    info.policy = ToolPolicy::ALLOW;
    info.callback = [stopped = std::move(stopped)](const json& args) -> json {
        const double seconds = args.contains("seconds") && args["seconds"].is_number() ? args["seconds"].get<double>()
                                                                                        : std::nan("");
        const std::string reason = args.contains("reason") && args["reason"].is_string() ? args["reason"].get<std::string>() : "";
        if (!std::isfinite(seconds) || seconds <= 0) {
            return json{{"status", "error"},
                        {"error", "sleep needs seconds greater than 0 and at most " + plain(kMaxSleepSeconds) +
                                      ", so nothing was waited. If what you were waiting for is already due, "
                                      "continue without sleeping."}};
        }
        if (seconds > kMaxSleepSeconds) {
            return json{{"status", "error"},
                        {"error", "sleep waits at most " + plain(kMaxSleepSeconds) + " seconds; got " + plain(seconds) +
                                      ", so nothing was waited. That is too long to wait in this turn, so do not "
                                      "chain sleep calls. Tell the user what you are waiting for and when to retry, "
                                      "then end your turn."}};
        }
        const auto start = std::chrono::steady_clock::now();
        const auto deadline = start + std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                                          std::chrono::duration<double>(seconds));
        bool wasStopped = false;
        while (true) {
            const auto now = std::chrono::steady_clock::now();
            if (now >= deadline) break;
            if (stopped && stopped()) {
                wasStopped = true;
                break;
            }
            std::this_thread::sleep_for(std::min<std::chrono::steady_clock::duration>(kStopPoll, deadline - now));
        }
        const double slept =
            std::round(std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count() * 100) / 100;
        json out = {{"status", wasStopped ? "cancelled" : "success"},
                    {"slept_seconds", slept},
                    {"reason", reason},
                    {"finished_at", nowLocalIso()}};
        if (wasStopped) {
            out["requested_seconds"] = seconds;
            out["message"] = "Stopped after " + plain(slept) + " of " + plain(seconds) +
                             " seconds because a stop was requested.";
        }
        return out;
    };
    return info;
}

} // namespace gaia
