// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The settings table in cpp/src/settings.cpp: unset, empty and malformed values,
// the read-once snapshot, and secrets kept out of it.

#include <gtest/gtest.h>

#include <set>
#include <stdexcept>
#include <string>

#include "settings.h"
#include "support/env.h"

using gaia::EnvSettings;
using gaia::Setting;
using gaia::setting;
using gaia::settingInfo;
using gaia::settingName;
using testsupport::EnvGuard;

TEST(Settings, TableNamesAreUniqueAndEveryRowSaysWhatItMeans) {
    std::set<std::string> names;
    for (std::size_t i = 0; i < gaia::kSettingCount; ++i) {
        const auto& info = settingInfo(static_cast<Setting>(i));
        EXPECT_EQ(static_cast<std::size_t>(info.id), i);
        EXPECT_TRUE(names.insert(info.name).second) << "duplicate " << info.name;
        EXPECT_NE(std::string(info.meaning), "") << info.name;
    }
}

TEST(Settings, AnIdOutsideTheTableThrows) {
    EXPECT_THROW(settingInfo(Setting::Count_), std::out_of_range);
    EXPECT_THROW(setting(static_cast<Setting>(1000)), std::out_of_range);
}

TEST(Settings, NamesAreTheVariablesGaiaAlwaysRead) {
    EXPECT_STREQ(settingName(Setting::ModelId), "GAIA_MODEL_ID");
    EXPECT_STREQ(settingName(Setting::MaxSteps), "GAIA_MAX_STEPS");
    EXPECT_STREQ(settingName(Setting::LemonadeBaseUrl), "LEMONADE_BASE_URL");
    EXPECT_STREQ(settingName(Setting::SidecarToken), "GAIA_GAIA_SIDECAR_TOKEN");
}

TEST(Settings, UnsetReadsAsTheFallback) {
    EnvGuard model("GAIA_MODEL_ID");
    EnvGuard hub("GAIA_HUB_URL");
    model.clear();
    hub.clear();
    EXPECT_EQ(setting(Setting::ModelId), "");
    EXPECT_EQ(setting(Setting::HubUrl), "https://hub.amd-gaia.ai");
    const EnvSettings env = EnvSettings::read();
    EXPECT_EQ(env[Setting::ModelId], "");
    EXPECT_EQ(env[Setting::HubUrl], "https://hub.amd-gaia.ai");
}

#ifndef _WIN32
// Windows has no set-but-empty variable: _putenv_s(name, "") removes it.
TEST(Settings, SetButEmptyReadsAsEmptyNotTheFallback) {
    EnvGuard hub("GAIA_HUB_URL");
    hub.set("");
    EXPECT_EQ(setting(Setting::HubUrl), "");
    EXPECT_EQ(EnvSettings::read()[Setting::HubUrl], "");
}
#endif

TEST(Settings, MalformedValuesPassThroughVerbatim) {
    // The table reads; the caller judges. Nothing is trimmed, lowered or parsed here.
    EnvGuard steps("GAIA_MAX_STEPS");
    EnvGuard ctx("GAIA_CONTEXT_SIZE");
    EnvGuard url("GAIA_BASE_URL");
    steps.set("abc");
    ctx.set("  -12 ");
    url.set("http://host:99999/\x7F");
    EXPECT_EQ(setting(Setting::MaxSteps), "abc");
    EXPECT_EQ(setting(Setting::ContextSize), "  -12 ");
    EXPECT_EQ(setting(Setting::BaseUrl), "http://host:99999/\x7F");
    const EnvSettings env = EnvSettings::read();
    EXPECT_EQ(env[Setting::MaxSteps], "abc");
    EXPECT_EQ(env[Setting::ContextSize], "  -12 ");
}

#ifndef _WIN32
// Windows reads through getEnvVar's narrow _dupenv_s, which converts to the ANSI code page.
TEST(Settings, NonAsciiValuesPassThroughVerbatim) {
    EnvGuard url("GAIA_BASE_URL");
    url.set("http://h\xC3\xA9st/\xD0\x96");
    EXPECT_EQ(setting(Setting::BaseUrl), "http://h\xC3\xA9st/\xD0\x96");
    EXPECT_EQ(EnvSettings::read()[Setting::BaseUrl], "http://h\xC3\xA9st/\xD0\x96");
}
#endif

TEST(Settings, ASnapshotDoesNotFollowLaterChanges) {
    EnvGuard model("GAIA_MODEL_ID");
    model.set("first");
    const EnvSettings env = EnvSettings::read();
    model.set("second");
    EXPECT_EQ(env[Setting::ModelId], "first");
    EXPECT_EQ(setting(Setting::ModelId), "second");
    model.clear();
    EXPECT_EQ(env[Setting::ModelId], "first");
}

TEST(Settings, SecretsAreNeverKeptInASnapshot) {
    EnvGuard key("GAIA_API_KEY");
    key.set("sk-test");
    const EnvSettings env = EnvSettings::read();
    for (std::size_t i = 0; i < gaia::kSettingCount; ++i) {
        const auto& info = settingInfo(static_cast<Setting>(i));
        if (info.secret) {
            EXPECT_THROW((void)env[info.id], std::logic_error) << info.name;
        } else {
            EXPECT_NO_THROW((void)env[info.id]) << info.name;
        }
    }
    // Read live, so clearing a key after use is seen at once.
    EXPECT_EQ(setting(Setting::ApiKey), "sk-test");
    key.clear();
    EXPECT_EQ(setting(Setting::ApiKey), "");
}
