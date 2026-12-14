// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The settings table in cpp/src/settings.cpp: unset, empty, malformed and
// non-ASCII values, the read-once snapshot, and secrets kept out of it; and
// gaia::readEnvVar, the UTF-8 reader beneath it.

#include <gtest/gtest.h>

#include <set>
#include <stdexcept>
#include <string>

#include "gaia/types.h"
#include "settings.h"
#include "support/env.h"

#ifdef _WIN32
#include <windows.h>
#endif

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

// On Windows this is a value the ANSI code page cannot hold; it must still arrive as UTF-8.
TEST(Settings, NonAsciiValuesPassThroughVerbatim) {
    EnvGuard url("GAIA_BASE_URL");
    EnvGuard home("GAIACPP_CONFIG");
    url.set("http://h\xC3\xA9st/\xD0\x96");
    home.set("C:/Users/J\xC3\xA9r\xC3\xB4me/\xE6\x96\x87\xE6\xA1\xA3/config.json");
    EXPECT_EQ(setting(Setting::BaseUrl), "http://h\xC3\xA9st/\xD0\x96");
    EXPECT_EQ(EnvSettings::read()[Setting::BaseUrl], "http://h\xC3\xA9st/\xD0\x96");
    EXPECT_EQ(EnvSettings::read()[Setting::GaiacppConfig],
              "C:/Users/J\xC3\xA9r\xC3\xB4me/\xE6\x96\x87\xE6\xA1\xA3/config.json");
}

#ifdef _WIN32
// Set the way a parent process hands it over: wide, with no CRT in between.
TEST(Settings, NonAsciiValueSetByAnotherProcessArrivesAsUtf8) {
    EnvGuard url("GAIA_BASE_URL");
    testsupport::setEnvWideValue(L"GAIA_BASE_URL", L"http://\u00e9\u4e2d/\U0001F600");
    EXPECT_EQ(setting(Setting::BaseUrl), "http://\xC3\xA9\xE4\xB8\xAD/\xF0\x9F\x98\x80");
}
#endif

// ---- gaia::readEnvVar, the one reader every setting goes through ----

TEST(EnvRead, AMissingVariableIsUnsetNotEmpty) {
    EnvGuard v("GAIA_TEST_ENV_READ");
    v.clear();
    std::string value = "untouched";
    EXPECT_FALSE(gaia::readEnvVar("GAIA_TEST_ENV_READ", value));
    EXPECT_EQ(value, "untouched");
    EXPECT_EQ(gaia::getEnvVar("GAIA_TEST_ENV_READ", "fallback"), "fallback");
}

TEST(EnvRead, AnEmptyOrNullNameIsUnset) {
    std::string value;
    EXPECT_FALSE(gaia::readEnvVar("", value));
    EXPECT_FALSE(gaia::readEnvVar(nullptr, value));
    EXPECT_EQ(gaia::getEnvVar("", "fallback"), "fallback");
}

TEST(EnvRead, SetButEmptyIsEmptyNotTheFallback) {
    EnvGuard v("GAIA_TEST_ENV_READ");
#ifdef _WIN32
    // The CRT removes a variable set to "", but a parent process can still pass one empty.
    ASSERT_TRUE(SetEnvironmentVariableW(L"GAIA_TEST_ENV_READ", L""));
#else
    v.set("");
#endif
    std::string value = "untouched";
    EXPECT_TRUE(gaia::readEnvVar("GAIA_TEST_ENV_READ", value));
    EXPECT_EQ(value, "");
    EXPECT_EQ(gaia::getEnvVar("GAIA_TEST_ENV_READ", "fallback"), "");
}

TEST(EnvRead, AVeryLongNonAsciiValueSurvivesWhole) {
    EnvGuard v("GAIA_TEST_ENV_READ");
    // Near Windows' 32,767-character limit: 16,000 two-byte characters and 300 CJK ones.
    std::string expected;
    for (int i = 0; i < 16000; ++i) expected += "\xC3\xA9";
    for (int i = 0; i < 300; ++i) expected += "\xE4\xB8\xAD";
    v.set(expected);
    std::string value;
    ASSERT_TRUE(gaia::readEnvVar("GAIA_TEST_ENV_READ", value));
    EXPECT_EQ(value.size(), expected.size());
    EXPECT_EQ(value, expected);
}

#ifdef _WIN32
TEST(EnvRead, UnpairedSurrogatesBecomeReplacementCharacters) {
    EnvGuard v("GAIA_TEST_ENV_READ");
    // A lone high surrogate, a lone low one, and a reversed pair: none is valid UTF-16.
    testsupport::setEnvWideValue(L"GAIA_TEST_ENV_READ", L"a\xD800" L"b\xDC00" L"c\xDC00\xD800" L"d");
    std::string value;
    ASSERT_TRUE(gaia::readEnvVar("GAIA_TEST_ENV_READ", value));
    const std::string bad = "\xEF\xBF\xBD";
    EXPECT_EQ(value, "a" + bad + "b" + bad + "c" + bad + bad + "d");
}

TEST(EnvRead, AValidSurrogatePairIsOneCharacter) {
    EnvGuard v("GAIA_TEST_ENV_READ");
    testsupport::setEnvWideValue(L"GAIA_TEST_ENV_READ", L"\xD83D\xDE00");
    EXPECT_EQ(gaia::getEnvVar("GAIA_TEST_ENV_READ"), "\xF0\x9F\x98\x80");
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
