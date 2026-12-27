// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// This PC's hardware as Lemonade reports it, without waiting on the internet.
// Mirrors gaia/llm/hardware_facts.py and shares its file, so either harness can
// use the facts the other kept.
//
// Lemonade looks up release files online inside GET /system-info. With no
// working internet each call takes up to a minute, and calls are answered one
// at a time. read() makes one request per server at a time and gives it a few
// seconds; after that it answers with the hardware this PC's Lemonade last
// reported, as long as the PC still has the same memory and GPUs. Free memory
// is never kept.

#pragma once

#include <filesystem>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia::hardware_facts {

using json = nlohmann::json;

/// How long a caller waits for a live answer when kept facts can stand in.
constexpr double kLiveWaitSec = 3.0;
/// How long a caller waits when this PC has no kept facts yet.
constexpr double kFirstReadWaitSec = 90.0;
/// The same for a server on another PC, which never has kept facts.
constexpr double kRemoteReadWaitSec = 15.0;
/// The request itself outlives its callers, so its answer serves the next one.
constexpr int kRequestTimeoutSec = 180;
/// Lemonade finishes requests nobody waits for, so an unanswered one is not
/// repeated sooner than this.
constexpr double kRetryAfterSec = 60.0;

/// Lemonade is up but has not answered /system-info, and nothing is kept for it.
struct GAIA_API HardwareFactsUnavailable : std::runtime_error {
    HardwareFactsUnavailable();
};

/// Makes GET /system-info with this read timeout and returns its body. It runs
/// on a thread of its own that can outlive the caller, so it must own
/// everything it uses.
using Fetch = std::function<json(int timeoutSec)>;

struct Reading {
    json info;
    bool live = false;  // false: the kept facts, with no download, disk or cloud state
};

/// The hardware of the Lemonade at `url`. fetch's errors are thrown as they
/// are, except "no answer" (an HttpError timeout), which kept facts replace.
/// With none kept, waits up to `firstWaitSec` (kFirstReadWaitSec, or
/// kRemoteReadWaitSec for a server on another PC) and then throws
/// HardwareFactsUnavailable.
GAIA_API Reading read(const std::string& url, const Fetch& fetch,
                      std::optional<double> firstWaitSec = std::nullopt);

/// The hardware the Lemonade at `url` last reported, or nullopt: for a server
/// on another PC, and once this PC's memory or GPUs changed.
GAIA_API std::optional<json> keptFacts(const std::string& url);

/// Save `info`'s hardware facts for a time Lemonade can't answer.
GAIA_API void keep(const std::string& url, const json& info);

/// What must be unchanged for kept facts to still describe this PC:
/// {"ram_gb": total RAM to 0.1 GB, "gpus": the PCI GPUs plugged in, sorted}.
/// @throws std::runtime_error when the OS can't list them.
GAIA_API json thisPc();

namespace testing {
/// Keep facts in `file` instead of <GAIA home>/cache/lemonade-hardware.json.
GAIA_API void setFactsFile(const std::filesystem::path& file);
/// Replace what thisPc() reports; an empty function restores it.
GAIA_API void setThisPc(std::function<json()> pc);
}  // namespace testing

}  // namespace gaia::hardware_facts
