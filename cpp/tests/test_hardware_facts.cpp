// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// With no internet Lemonade takes a minute to answer /system-info. gaiacpp answers with the
// hardware this PC's Lemonade reported last, like gaiapy's hardware_facts.py, and still raises
// every error that is not "no answer".

#include <gtest/gtest.h>
#include <gaia/http_client.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <string>

#include "hardware_facts.h"
#include "support/unique_temp.h"
#include "support/wait_until.h"

using namespace gaia;
namespace hf = gaia::hardware_facts;
using json = nlohmann::json;

namespace {

const json kPc = {{"ram_gb", 64.0}, {"gpus", json::array({"PCI\\VEN_1002&DEV_1586"})}};

const json kInfo = {
    {"OS Version", "Windows 11"},
    {"Physical Memory", "64.0 GB"},
    {"devices", {{"amd_igpu", {{"name", "Radeon 8060S"}, {"available", true}}}}},
    {"model_storage", {{"free_gb", 120}}},
    {"recipes",
     {{"llamacpp",
       {{"default_backend", "vulkan"},
        {"backends", {{"vulkan", {{"state", "installed"}, {"version", "b1234"}, {"download", "x"}}}}}}}}},
};

// Each test keeps its facts in a file of its own, on a URL of its own (requests are shared per URL).
struct Scope {
    std::filesystem::path dir;
    std::string url;

    Scope() {
        static std::atomic<int> n{0};
        const int id = ++n;
        dir = std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_facts_" + std::to_string(id));
        std::filesystem::remove_all(dir);
        hf::testing::setFactsFile(dir / "lemonade-hardware.json");
        hf::testing::setThisPc([] { return kPc; });
        url = "http://localhost:" + std::to_string(41000 + id) + "/api/v1";
    }

    ~Scope() {
        hf::testing::setThisPc({});
        hf::testing::setFactsFile(std::filesystem::temp_directory_path() /
                                  testsupport::perProcess("gaia_hardware_facts") / "lemonade-hardware.json");
        std::error_code ec;
        std::filesystem::remove_all(dir, ec);
    }
};

HttpError noAnswer(const std::string& url) {
    return HttpError("GET " + url + "/system-info timed out", url, 0, "", false, "", TransportFailure::Timeout);
}

hf::Fetch unanswered(const std::string& url, std::atomic<int>* calls = nullptr) {
    return [url, calls](int) -> json {
        if (calls) ++*calls;
        throw noAnswer(url);
    };
}

}  // namespace

TEST(HardwareFacts, KeepsOnlyWhatChangesWithTheHardware) {
    Scope scope;
    const hf::Reading live = hf::read(scope.url, [](int) { return kInfo; });
    EXPECT_TRUE(live.live);
    EXPECT_EQ(live.info, kInfo);
    ASSERT_TRUE(testsupport::waitUntil([&] { return hf::keptFacts(scope.url).has_value(); }, "facts to be kept"));

    const json kept = *hf::keptFacts(scope.url);
    // Disk space, backend versions and downloads change without the hardware, so they are not kept.
    EXPECT_FALSE(kept.contains("model_storage"));
    EXPECT_EQ(kept["devices"], kInfo["devices"]);
    EXPECT_EQ(kept["recipes"], json({{"llamacpp",
                                      {{"default_backend", "vulkan"},
                                       {"backends", {{"vulkan", {{"state", "installed"}}}}}}}}));
}

TEST(HardwareFacts, UnansweredReadUsesKeptFactsAndIsNotRepeatedForAMinute) {
    Scope scope;
    hf::keep(scope.url, kInfo);
    std::atomic<int> calls{0};

    const auto started = std::chrono::steady_clock::now();
    const hf::Reading first = hf::read(scope.url, unanswered(scope.url, &calls));
    const hf::Reading second = hf::read(scope.url, unanswered(scope.url, &calls));
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(2));

    EXPECT_FALSE(first.live);
    EXPECT_FALSE(second.live);
    EXPECT_EQ(first.info["devices"], kInfo["devices"]);
    EXPECT_EQ(calls.load(), 1);
}

TEST(HardwareFacts, KeptFactsAreDroppedWhenMemoryOrGpusChange) {
    for (const json& changed : {json{{"ram_gb", 32.0}, {"gpus", kPc["gpus"]}},
                                json{{"ram_gb", 64.0}, {"gpus", json::array({"PCI\\VEN_10DE&DEV_2684"})}}}) {
        Scope scope;
        hf::keep(scope.url, kInfo);
        ASSERT_TRUE(hf::keptFacts(scope.url).has_value());
        hf::testing::setThisPc([changed] { return changed; });
        EXPECT_FALSE(hf::keptFacts(scope.url).has_value()) << changed.dump();
        EXPECT_THROW(hf::read(scope.url, unanswered(scope.url), 0.5), hf::HardwareFactsUnavailable);
    }
}

TEST(HardwareFacts, NothingKeptGivesAnActionableError) {
    Scope scope;
    try {
        hf::read(scope.url, unanswered(scope.url), 0.5);
        FAIL() << "expected HardwareFactsUnavailable";
    } catch (const hf::HardwareFactsUnavailable& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("has not said what hardware this PC has"), std::string::npos) << what;
        EXPECT_NE(what.find("reconnect to the internet"), std::string::npos) << what;
    }
}

TEST(HardwareFacts, ErrorsOtherThanNoAnswerAreRaisedOverKeptFacts) {
    Scope scope;
    hf::keep(scope.url, kInfo);
    const auto refused = [url = scope.url](int) -> json {
        throw HttpError("connection refused", url, 0, "", false, "", TransportFailure::ConnectFailed);
    };
    EXPECT_THROW(hf::read(scope.url, refused), HttpError);
    const auto badKey = [url = scope.url](int) -> json { throw HttpError("401", url, 401); };
    EXPECT_THROW(hf::read(scope.url, badKey), HttpError);
}

TEST(HardwareFacts, ServerOnAnotherPcIsNeverKept) {
    Scope scope;
    const std::string remote = "http://192.168.1.20:13305/api/v1";
    hf::keep(remote, kInfo);
    EXPECT_FALSE(hf::keptFacts(remote).has_value());
    EXPECT_FALSE(std::filesystem::exists(scope.dir / "lemonade-hardware.json"));
}

// gaiapy writes the same file; its entry for the same server under another spelling is used.
TEST(HardwareFacts, ReadsFactsGaiapyKept) {
    Scope scope;
    std::filesystem::create_directories(scope.dir);
    const std::string pyUrl = "http://127.0.0.1:" + scope.url.substr(scope.url.rfind(':') + 1);
    std::ofstream(scope.dir / "lemonade-hardware.json")
        << json{{pyUrl, {{"gaia", true}, {"pc", kPc}, {"info", {{"devices", kInfo["devices"]}}}}}}.dump();

    const hf::Reading reading = hf::read(scope.url, unanswered(scope.url));
    EXPECT_FALSE(reading.live);
    EXPECT_EQ(reading.info["devices"], kInfo["devices"]);
}

// The real fingerprint reads this PC's memory and GPUs without Lemonade.
TEST(HardwareFacts, ThisPcNamesMemoryAndGpus) {
    const json pc = hf::thisPc();
    ASSERT_TRUE(pc["ram_gb"].is_number());
    EXPECT_GT(pc["ram_gb"].get<double>(), 0.0);
    ASSERT_TRUE(pc["gpus"].is_array());
    for (const auto& gpu : pc["gpus"]) EXPECT_TRUE(gpu.is_string());
}
