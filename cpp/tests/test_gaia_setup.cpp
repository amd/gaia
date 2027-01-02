// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacpp reads what GAIA set up: its own model server, its key, and the chosen
// model, from a GAIA home in a fresh temp folder. And a model that isn't on
// disk is downloaded only after a yes.

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <optional>
#include <sstream>
#include <string>
#include <thread>

#include <httplib.h>

#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif

#include "../agents/gaiacpp/gaia_setup.h"
#include "gaia/keyring.h"
#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/wait_until.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

void setEnv(const std::string& name, const std::optional<std::string>& value) {
#ifdef _WIN32
    _putenv_s(name.c_str(), value ? value->c_str() : "");
#else
    if (value) setenv(name.c_str(), value->c_str(), 1);
    else unsetenv(name.c_str());
#endif
}

// Sets variables for one test and puts every one back afterwards.
class ScopedEnv {
public:
    void set(const std::string& name, const std::optional<std::string>& value) {
        if (!saved_.count(name)) {
            const char* old = std::getenv(name.c_str());
            saved_[name] = old ? std::optional<std::string>(old) : std::nullopt;
        }
        setEnv(name, value);
    }
    ~ScopedEnv() {
        for (const auto& [name, value] : saved_) setEnv(name, value);
    }

private:
    std::map<std::string, std::optional<std::string>> saved_;
};

long long ownPid() {
#ifdef _WIN32
    return _getpid();
#else
    return getpid();
#endif
}

class GaiaSetup : public ::testing::Test {
protected:
    void SetUp() override {
        const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
        home_ = fs::temp_directory_path() / ("gaiacpp-setup-" + std::to_string(stamp));
        fs::create_directories(home_ / "lemonade");
        // Nothing from this machine's own GAIA or shell may leak in.
        env_.set("GAIA_HOME", home_.string());
        for (const char* v : {"GAIA_CONFIG_FILE", "GAIA_CONFIG_DIR", "LEMONADE_BASE_URL", "LEMONADE_API_KEY",
                              "GAIA_LEMONADE_EMBEDDED", "GAIA_BASE_URL", "GAIA_API_KEY", "GAIA_DAEMON_HOME"}) {
            env_.set(v, std::nullopt);
        }
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(home_, ec);
    }

    void writeConfig(const json& j) { std::ofstream(home_ / "config.json") << j.dump(); }
    void writeState(int port, const std::string& key, long long pid) {
        std::ofstream(home_ / "lemonade" / "state.json")
            << json{{"pid", pid}, {"port", port}, {"api_key", key}, {"version", "10.0.0"}}.dump();
    }
    void installStopped(int lastPort) {
        fs::create_directories(home_ / "lemonade" / "dist" / "10.0.0");
        std::ofstream(home_ / "lemonade" / "dist" / "10.0.0" / "lemond") << "";
        std::ofstream(home_ / "lemonade" / "last_port.json") << json{{"port", lastPort}}.dump();
    }

    fs::path home_;
    ScopedEnv env_;
};

TEST_F(GaiaSetup, FindsGaiasRunningServerAndItsKey) {
    writeState(41234, "embedded-key", ownPid());
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(s.baseUrl, "http://localhost:41234/api/v1");
    EXPECT_EQ(s.origin.source, ServerSource::GaiaRunning);
    EXPECT_EQ(embeddedKeyFor(s, s.baseUrl), "embedded-key");
    EXPECT_EQ(embeddedKeyFor(s, "http://127.0.0.1:41234/api/v1"), "embedded-key");
}

TEST_F(GaiaSetup, EmbeddedKeyGoesOnlyToThatServer) {
    writeState(41234, "embedded-key", ownPid());
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(embeddedKeyFor(s, "http://localhost:13305/api/v1"), "") << "another port";
    EXPECT_EQ(embeddedKeyFor(s, "https://localhost:41234/api/v1"), "") << "another scheme";
    EXPECT_EQ(embeddedKeyFor(s, "http://example.com:41234/api/v1"), "") << "another host";
    EXPECT_EQ(embeddedKeyFor(s, "http://u@localhost:41234/api/v1"), "");
}

TEST_F(GaiaSetup, DeadServerRecordIsNoServer) {
    writeState(41234, "embedded-key", 0x7ffffffe);
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(s.origin.source, ServerSource::Default);
    EXPECT_EQ(s.baseUrl, "http://localhost:13305/api/v1");
    EXPECT_EQ(embeddedKeyFor(s, "http://localhost:41234/api/v1"), "");
}

TEST_F(GaiaSetup, StoppedGaiaServerResolvesToItsLastPort) {
    installStopped(41999);
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(s.origin.source, ServerSource::GaiaStopped);
    EXPECT_EQ(s.baseUrl, "http://localhost:41999/api/v1");
}

// A stand-in GAIA daemon: its instance.json in <GAIA_HOME>/host, and the ensure verb answering `status`.
// On 200 it does what the daemon does: GAIA's server runs, on a new port with a new key.
class DaemonStart : public GaiaSetup {
protected:
    void TearDown() override {
        if (srv_.is_running()) srv_.stop();
        if (thread_.joinable()) thread_.join();
        GaiaSetup::TearDown();
    }
    void runDaemon(int status, const std::string& body, long long pid, const std::string& apiVersion = "1.4") {
        srv_.Post("/daemon/v1/lemonade/ensure", [=](const httplib::Request& req, httplib::Response& res) {
            ++calls_;
            if (req.get_header_value("Authorization") != "Bearer daemon-token") {
                res.status = 401;
                return;
            }
            if (status == 200) writeState(42777, "restarted-key", ownPid());
            res.status = status;
            res.set_content(body, "application/json");
        });
        const int port = srv_.bind_to_any_port("127.0.0.1");
        thread_ = std::thread([this] { srv_.listen_after_bind(); });
        ASSERT_TRUE(testsupport::waitListening(srv_));
        writeInstance(port, pid, apiVersion);
    }
    void writeInstance(int port, long long pid, const std::string& apiVersion = "1.4") {
        fs::create_directories(home_ / "host");
        std::ofstream(home_ / "host" / "instance.json")
            << json{{"pid", pid}, {"port", port}, {"token", "daemon-token"}, {"host", "127.0.0.1"},
                    {"api_version", apiVersion}, {"service", "gaia-daemon"}}
                   .dump();
    }
    std::string appMessage;
    std::string failure() {
        try {
            start();
        } catch (const GaiaServerStartFailed& e) {  // the sidecar maps this type to model_server_down
            appMessage = e.appMessage;
            EXPECT_EQ(appMessage.find("gaia daemon"), std::string::npos) << appMessage;
            EXPECT_EQ(appMessage.find("daemon.log"), std::string::npos) << appMessage;
            EXPECT_EQ(appMessage.find("state.json"), std::string::npos) << appMessage;
            EXPECT_EQ(appMessage.find(home_.u8string()), std::string::npos) << appMessage;
            return e.what();
        }
        ADD_FAILURE() << "a daemon that can't start the server must stop the run";
        return "";
    }

    static GaiaServer start() { return startStoppedGaiaServer(resolveGaiaServer()); }

    httplib::Server srv_;
    std::thread thread_;
    std::atomic<int> calls_{0};
};

TEST_F(DaemonStart, AStoppedServerIsStartedThroughTheRunningDaemon) {
    installStopped(41999);
    runDaemon(200, R"({"started": true, "pid": 1})", ownPid());
    EXPECT_EQ(resolveGaiaServer().origin.source, ServerSource::GaiaStopped) << "finding it never starts it";
    EXPECT_EQ(calls_, 0);
    const GaiaServer s = start();
    EXPECT_EQ(calls_, 1);
    EXPECT_EQ(s.origin.source, ServerSource::GaiaRunning);
    EXPECT_EQ(s.baseUrl, "http://localhost:42777/api/v1") << "the port it runs on now, not its last one";
    EXPECT_EQ(embeddedKeyFor(s, s.baseUrl), "restarted-key");
}

TEST_F(DaemonStart, ARunningServerNeverAsksTheDaemon) {
    writeState(41234, "embedded-key", ownPid());
    runDaemon(200, "{}", ownPid());
    EXPECT_EQ(start().origin.source, ServerSource::GaiaRunning);
    EXPECT_EQ(calls_, 0);
}

TEST_F(DaemonStart, ADaemonThatCrashedIsNotAsked) {
    installStopped(41999);
    runDaemon(200, "{}", 0x7ffffffe);
    const GaiaServer s = start();
    EXPECT_EQ(calls_, 0);
    EXPECT_EQ(s.origin.source, ServerSource::GaiaStopped) << "with no daemon, starting GAIA is still the remedy";
}

TEST_F(DaemonStart, AServerThatFailsToStartSaysWhyAndWhereToLook) {
    installStopped(41999);
    runDaemon(503, R"({"detail": "lemond exited with code 3"})", ownPid());
    const std::string e = failure();
    EXPECT_NE(e.find("the GAIA daemon couldn't start it: lemond exited with code 3."), std::string::npos) << e;
    EXPECT_NE(e.find("Try again in a moment"), std::string::npos) << e;
    EXPECT_NE(appMessage.find("exited during startup"), std::string::npos) << appMessage;
    EXPECT_NE(appMessage.find("Press Start the model server below"), std::string::npos) << appMessage;
    EXPECT_NE(e.find((home_ / "host" / "daemon.log").u8string()), std::string::npos) << e;
    EXPECT_EQ(e.find("gaia daemon start"), std::string::npos) << "the daemon is already running: " << e;
}

TEST_F(DaemonStart, ARefusalThatWontPassIsNotToldToRetry) {
    installStopped(41999);
    runDaemon(409, R"({"detail": "GAIA does not run its own Lemonade Server"})", ownPid());
    const std::string e = failure();
    EXPECT_NE(e.find("GAIA does not run its own Lemonade Server."), std::string::npos) << e;
    EXPECT_NE(appMessage.find("separate model server"), std::string::npos) << appMessage;
    EXPECT_EQ(appMessage.find("Press Start"), std::string::npos) << appMessage;
    EXPECT_EQ(e.find("Try again"), std::string::npos) << e;
    EXPECT_NE(e.find("gaia daemon status"), std::string::npos) << e;
}

TEST_F(DaemonStart, StartupLogAndTerminalAdviceStayOutOfTheApp) {
    installStopped(41999);
    const std::string detail = "Embedded Lemonade exited immediately (exit code 3) on port 41999. "
                               "Lemonade said:\nprivate-log-line\nRun gaia init.";
    runDaemon(503, json{{"detail", detail}}.dump(), ownPid());
    EXPECT_NE(failure().find("private-log-line"), std::string::npos);
    EXPECT_NE(appMessage.find("exited during startup"), std::string::npos) << appMessage;
    EXPECT_EQ(appMessage.find("private-log-line"), std::string::npos) << appMessage;
    EXPECT_EQ(appMessage.find("gaia init"), std::string::npos) << appMessage;
}

TEST_F(DaemonStart, AnUnreadableReplyStillNamesTheStatus) {
    installStopped(41999);
    runDaemon(500, "<html>oops</html>", ownPid());
    EXPECT_NE(failure().find("couldn't start it: HTTP 500."), std::string::npos);
    EXPECT_NE(appMessage.find("HTTP 500"), std::string::npos) << appMessage;
    EXPECT_NE(appMessage.find("Settings > Models > Setup"), std::string::npos) << appMessage;
}

TEST_F(DaemonStart, ADaemonTooOldToStartLemonadeIsNamedNotCalled) {
    installStopped(41999);
    runDaemon(200, "{}", ownPid(), "1.1");
    const std::string e = failure();
    EXPECT_EQ(calls_, 0);
    EXPECT_NE(e.find("gaia daemon restart"), std::string::npos) << e;
    EXPECT_NE(appMessage.find("Quit GAIA"), std::string::npos) << appMessage;
}

TEST_F(DaemonStart, ADaemonThatDoesNotAnswerIsReported) {
    installStopped(41999);
    writeInstance(1, ownPid());  // nothing listens on port 1
    const std::string e = failure();
    EXPECT_NE(e.find("didn't answer when asked to start it"), std::string::npos) << e;
    EXPECT_NE(appMessage.find("didn't answer"), std::string::npos) << appMessage;
    EXPECT_NE(e.find("gaia daemon status"), std::string::npos) << e;
}

TEST_F(DaemonStart, AStartThatLeavesNoRunningServerIsAnError) {
    installStopped(41999);
    srv_.Post("/daemon/v1/lemonade/ensure", [this](const httplib::Request&, httplib::Response& res) {
        ++calls_;
        res.set_content(R"({"started": true})", "application/json");  // but writes no state.json
    });
    const int port = srv_.bind_to_any_port("127.0.0.1");
    thread_ = std::thread([this] { srv_.listen_after_bind(); });
    ASSERT_TRUE(testsupport::waitListening(srv_));
    writeInstance(port, ownPid());
    EXPECT_NE(failure().find("names no running server"), std::string::npos);
    EXPECT_NE(appMessage.find("after startup"), std::string::npos) << appMessage;
}

TEST_F(DaemonStart, GaiaDaemonHomeNamesTheDaemon) {
    installStopped(41999);
    runDaemon(200, "{}", ownPid());
    const fs::path elsewhere = home_ / "elsewhere";
    fs::create_directories(elsewhere);
    fs::rename(home_ / "host" / "instance.json", elsewhere / "instance.json");
    EXPECT_EQ(start().origin.source, ServerSource::GaiaStopped) << "no daemon in <GAIA_HOME>/host";
    env_.set("GAIA_DAEMON_HOME", elsewhere.u8string());
    EXPECT_EQ(start().origin.source, ServerSource::GaiaRunning);
    EXPECT_EQ(calls_, 1);
}

TEST_F(GaiaSetup, UsersLemonadeBaseUrlWins) {
    writeState(41234, "embedded-key", ownPid());
    env_.set("LEMONADE_BASE_URL", "http://192.168.1.5:8000/api/v1");
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(s.origin.source, ServerSource::LemonadeEnv);
    EXPECT_EQ(s.baseUrl, "http://192.168.1.5:8000/api/v1");
    EXPECT_FALSE(s.envKeyForeign);
}

TEST_F(GaiaSetup, GaiasOwnExportFollowsTheLiveState) {
    // env.sh from an earlier start: the port and key moved since.
    writeState(41234, "new-key", ownPid());
    env_.set("LEMONADE_BASE_URL", "http://localhost:40000/api/v1");
    env_.set("GAIA_LEMONADE_EMBEDDED", "1");
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(s.origin.source, ServerSource::GaiaRunning);
    EXPECT_EQ(s.baseUrl, "http://localhost:41234/api/v1");
    EXPECT_TRUE(s.envKeyForeign) << "env.sh's key may be stale";
    EXPECT_TRUE(runningGaiaServer().envKeyForeign);
}

TEST_F(GaiaSetup, AnExportFromAnotherGaiaHomeSaysWhyItsUrlWasSetAside) {
    env_.set("LEMONADE_BASE_URL", "http://127.0.0.1:1/api/v1");
    env_.set("GAIA_LEMONADE_EMBEDDED", "1");
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(s.origin.source, ServerSource::Default);
    EXPECT_TRUE(s.origin.envUrlOverridden);
    LemonadeClient client("http://127.0.0.1:1/api/v1");
    const std::string reason = serverDownReason(client, s.origin, Surface::Terminal);
    EXPECT_NE(reason.find("LEMONADE_BASE_URL was not used"), std::string::npos) << reason;
    EXPECT_NE(reason.find("Unset GAIA_LEMONADE_EMBEDDED"), std::string::npos) << reason;
    EXPECT_EQ(reason.find("or set LEMONADE_BASE_URL"), std::string::npos) << "it is already set: " << reason;

    env_.set("GAIA_LEMONADE_EMBEDDED", std::nullopt);
    env_.set("LEMONADE_BASE_URL", std::nullopt);
    const GaiaServer plain = resolveGaiaServer();
    EXPECT_FALSE(plain.origin.envUrlOverridden);
    const std::string generic = serverDownReason(client, plain.origin, Surface::Terminal);
    EXPECT_NE(generic.find("or set LEMONADE_BASE_URL"), std::string::npos) << generic;
}

TEST_F(GaiaSetup, AForeignEnvKeyIsDroppedAndAUsersKeyIsKept) {
    env_.set("LEMONADE_API_KEY", "some-key");
    GaiaServer s = runningGaiaServer();
    dropForeignLemonadeKey(s);
    EXPECT_EQ(getEnvVar("LEMONADE_API_KEY"), "some-key");
    s.envKeyForeign = true;
    dropForeignLemonadeKey(s);
    EXPECT_EQ(getEnvVar("LEMONADE_API_KEY"), "");
}

TEST_F(GaiaSetup, ValueTheAppChoseGaiasOwnOverIsIgnored) {
    writeState(41234, "embedded-key", ownPid());
    writeConfig({{"lemonade_env_url_ignored", "http://localhost:13305"}});
    env_.set("LEMONADE_BASE_URL", "http://localhost:13305/api/v1");
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(s.origin.source, ServerSource::GaiaRunning);
    EXPECT_TRUE(s.envKeyForeign) << "that server's key is not GAIA's server's";
}

TEST_F(GaiaSetup, SavedExternalServer) {
    writeState(41234, "embedded-key", ownPid());
    writeConfig({{"lemonade_mode", "external"}, {"lemonade_base_url", "http://10.0.0.2:8000"},
                 {"lemonade_api_key_stored", true}});
    const GaiaServer s = resolveGaiaServer();
    EXPECT_EQ(s.origin.source, ServerSource::SavedExternal);
    EXPECT_EQ(s.baseUrl, "http://10.0.0.2:8000/api/v1");
    EXPECT_TRUE(s.savedKeyElsewhere);
}

TEST_F(GaiaSetup, OnlyTheSavedExternalServerIsTheUsers) {
    writeConfig({{"lemonade_mode", "external"}, {"lemonade_base_url", "http://localhost:8000"}});
    EXPECT_TRUE(isUsersServer("http://localhost:8000/api/v1"));
    EXPECT_TRUE(isUsersServer("http://127.0.0.1:8000/api/v1/")) << "every loopback name is that machine";
    EXPECT_TRUE(isUsersServer("HTTP://LOCALHOST:8000/api/v1"));
    EXPECT_FALSE(isUsersServer("http://localhost:8001/api/v1")) << "another port is another server";
    EXPECT_FALSE(isUsersServer("http://10.0.0.2:8000/api/v1")) << "another host";
    EXPECT_FALSE(isUsersServer("https://localhost:8000/api/v1")) << "another scheme";
    EXPECT_FALSE(isUsersServer("http://localhost:8000/v1")) << "another path on that host";

    // LEMONADE_BASE_URL picks the server over the saved choice, even when it names the same one.
    env_.set("LEMONADE_BASE_URL", "http://localhost:8000/api/v1");
    EXPECT_FALSE(isUsersServer("http://localhost:8000/api/v1"));
    env_.set("GAIA_LEMONADE_EMBEDDED", "1");
    EXPECT_TRUE(isUsersServer("http://localhost:8000/api/v1")) << "GAIA's own export picks nothing";
    env_.set("GAIA_LEMONADE_EMBEDDED", std::nullopt);
    env_.set("LEMONADE_BASE_URL", std::nullopt);

    // GAIA's own server, saved or not, is never the user's.
    writeConfig({{"lemonade_mode", "gaia"}, {"lemonade_base_url", "http://localhost:8000"}});
    EXPECT_FALSE(isUsersServer("http://localhost:8000/api/v1"));
    writeConfig(json::object());
    EXPECT_FALSE(isUsersServer("http://localhost:13305/api/v1"));
}

TEST_F(GaiaSetup, OnlyGaiasRunningServerIsNotShared) {
    GaiaServer running;
    EXPECT_TRUE(isSharedLemonade("http://localhost:13305/api/v1", running)) << "GAIA runs no server";
    running.runningPort = 41234;
    EXPECT_FALSE(isSharedLemonade("http://127.0.0.1:41234/api/v1", running));
    EXPECT_FALSE(isSharedLemonade("http://localhost:41234/api/v1/", running));
    EXPECT_TRUE(isSharedLemonade("http://localhost:13305/api/v1", running)) << "another port";
    EXPECT_TRUE(isSharedLemonade("http://10.0.0.2:41234/api/v1", running)) << "another host";
    EXPECT_TRUE(isSharedLemonade("http://localhost:13305", running)) << "an address with no path is read as Lemonade's";
    EXPECT_FALSE(isSharedLemonade("http://localhost:11434/v1", GaiaServer{})) << "not a Lemonade API";
}

TEST_F(GaiaSetup, ExternalWithoutUrlFailsLoudly) {
    writeConfig({{"lemonade_mode", "external"}});
    EXPECT_THROW(resolveGaiaServer(), std::runtime_error);
}

TEST_F(GaiaSetup, ConfigDirOverridesHomeForConfigOnly) {
    const fs::path other = home_ / "elsewhere";
    fs::create_directories(other);
    std::ofstream(other / "config.json") << json{{"default_model", "Qwen3.5-4B-GGUF"}}.dump();
    env_.set("GAIA_CONFIG_DIR", other.string());
    EXPECT_EQ(gaiaConfigFile(), other / "config.json");
    EXPECT_EQ(resolveGaiaModel(), "Qwen3.5-4B-GGUF");
    EXPECT_EQ(gaiaLemonadeDir(), home_ / "lemonade");
}

TEST_F(GaiaSetup, EnvValuesExpandVariablesLikePython) {
    const fs::path other = home_ / "expanded-home";
    fs::create_directories(other);
    env_.set("GAIA_CPP_9763_SETUP_HOME", other.string());
    env_.set("GAIA_HOME", "  ${GAIA_CPP_9763_SETUP_HOME}  ");
    EXPECT_EQ(gaiaLemonadeDir(), other / "lemonade");
    EXPECT_EQ(gaiaConfigFile(), other / "config.json");
    env_.set("GAIA_CONFIG_FILE", "  ${GAIA_CPP_9763_SETUP_HOME}/config.json  ");
    EXPECT_EQ(gaiaConfigFile(), other / "config.json");
}

TEST_F(GaiaSetup, EnvValuesExpandTildeLikePython) {
    testsupport::ScopedHome scopedHome;
    const std::string userHome = scopedHome.str();
    env_.set("GAIA_HOME", "  ~/gaia-9763-setup-home  ");
    EXPECT_EQ(gaiaLemonadeDir(), fs::path(userHome) / "gaia-9763-setup-home" / "lemonade");
}

#ifdef _WIN32
TEST_F(GaiaSetup, SiblingPathsReadANonAnsiProfileAndOverrides) {
    const fs::path profilePath = home_ / fs::u8path("perfil-\xD0\x96");
    std::error_code ec;
    fs::create_directories(profilePath, ec);
    testsupport::EnvGuard profile("USERPROFILE");
    testsupport::EnvGuard lemonade("GAIA_HOME");
    testsupport::EnvGuard configDir("GAIA_CONFIG_DIR");
    testsupport::EnvGuard configFile("GAIA_CONFIG_FILE");
    lemonade.clear();
    configDir.clear();
    configFile.clear();
    testsupport::setEnvWide(L"USERPROFILE", profilePath.u8string());
    EXPECT_EQ(gaiaLemonadeDir(), profilePath / ".gaia" / "lemonade");
    EXPECT_EQ(gaiaConfigFile(), profilePath / ".gaia" / "config.json");

    const fs::path gaiaHomePath = home_ / fs::u8path("gaia-home-\xD0\x96");
    testsupport::setEnvWide(L"GAIA_HOME", gaiaHomePath.u8string());
    EXPECT_EQ(gaiaLemonadeDir(), gaiaHomePath / "lemonade");
    EXPECT_EQ(gaiaConfigFile(), gaiaHomePath / "config.json");

    const fs::path configDirPath = home_ / fs::u8path("config-\xD0\x96");
    testsupport::setEnvWide(L"GAIA_CONFIG_DIR", configDirPath.u8string());
    EXPECT_EQ(gaiaConfigFile(), configDirPath / "config.json");
    EXPECT_EQ(gaiaLemonadeDir(), gaiaHomePath / "lemonade");

    const fs::path configFilePath = home_ / fs::u8path("file-\xD0\x96.json");
    testsupport::setEnvWide(L"GAIA_CONFIG_FILE", configFilePath.u8string());
    EXPECT_EQ(gaiaConfigFile(), configFilePath);
}
#endif

TEST_F(GaiaSetup, AutomaticFireworksRoutingKeepsOnlyTheMatchingSavedPreferences) {
    const std::string standard = "fireworks.deepseek-v4p1-flash-1214";
    const std::string router = "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast";
    writeConfig({{"last_model", standard}, {"thinking_levels", {{standard, "none"}, {router, "high"}}},
                 {"reply_token_limits", {{standard, 8192}, {router, 16384}}}});
    const auto pick = resolveGaiaModel();
    AgentConfig cfg;
    cfg.contextSize = 1048576;
    cfg.modelId = fireworksModelId(pick);
    ASSERT_EQ(cfg.modelId, "accounts/fireworks/models/deepseek-v4p1-flash-1214");
    EXPECT_EQ(savedThinkingLevel(modelSettingsKey(cfg.modelId, pick)), "none");
    applySavedEffort(cfg, [] { return true; }, pick);
    EXPECT_EQ(cfg.reasoningEffort, "none");
    EXPECT_FALSE(cfg.reasoningEffortOptional);
    EXPECT_EQ(automaticReplyLimit(cfg, true, pick), 8192);
    EXPECT_EQ(automaticReplyLimit(cfg, false, pick), 65536);
    EXPECT_EQ(automaticReplyLimit(cfg, true, ""), 32768) << "explicit direct model";
    cfg.modelId = router;
    EXPECT_EQ(savedThinkingLevel(modelSettingsKey(cfg.modelId, pick)), "high");
    applySavedEffort(cfg, [] { return true; }, pick);
    EXPECT_EQ(cfg.reasoningEffort, "high");
    EXPECT_EQ(automaticReplyLimit(cfg, true, pick), 16384);
}

TEST_F(GaiaSetup, SavedReplyLimitValidatesSettingsAndMatchesLemonadeNames) {
    EXPECT_EQ(savedReplyLimit("other"), 0);
    writeConfig({{"reply_token_limits", {{"user.Model", 5000}, {"other", 16384}}}});
    EXPECT_EQ(savedReplyLimit("model"), 5000);
    EXPECT_EQ(savedReplyLimit("OTHER"), 16384);
    EXPECT_EQ(savedReplyLimit("new"), 0);
    for (const auto& value : json::array({nullptr, false, 0, -1, "8192", 1.5, 2147483648LL})) {
        writeConfig({{"reply_token_limits", {{"model", value}}}});
        EXPECT_THROW(savedReplyLimit("model"), std::invalid_argument) << value.dump();
    }
    writeConfig({{"reply_token_limits", 32768}});
    EXPECT_THROW(savedReplyLimit("model"), std::invalid_argument);
}

// gaia -p, the TUI and the Agent UI read last_model first (resolve_chat_model).
TEST_F(GaiaSetup, ModelIsLastModelThenDefaultModelThenGemma) {
    EXPECT_EQ(resolveGaiaModel(), kGaiaFallbackModel) << "no config.json";
    writeConfig({{"default_model", "Qwen3.6-35B-A3B-GGUF"}});
    EXPECT_EQ(resolveGaiaModel(), "Qwen3.6-35B-A3B-GGUF");
    writeConfig({{"default_model", "Qwen3.6-35B-A3B-GGUF"}, {"last_model", "Qwen3.5-2B-GGUF"}});
    EXPECT_EQ(resolveGaiaModel(), "Qwen3.5-2B-GGUF") << "the model picked in the app wins over gaia init's";
    EXPECT_EQ(resolveGaiaModel(ModelOrder::SavedDefaultFirst), "Qwen3.6-35B-A3B-GGUF") << "an app's child";
    writeConfig({{"last_model", "Qwen3.5-2B-GGUF"}});
    EXPECT_EQ(resolveGaiaModel(ModelOrder::SavedDefaultFirst), "Qwen3.5-2B-GGUF") << "no default: the last pick";
    writeConfig({{"default_model", "Qwen3.6-35B-A3B-GGUF"}, {"last_model", "fireworks.glm-5p3-flash"}});
    EXPECT_EQ(resolveGaiaModel(), "fireworks.glm-5p3-flash");
}

TEST_F(GaiaSetup, ARetiredSavedModelRunsItsReplacement) {
    for (const char* saved :
         {"fireworks.deepseek-v4p1-flash", "fireworks.accounts/fireworks/models/deepseek-v4p1-flash"}) {
        writeConfig({{"last_model", saved}});
        EXPECT_EQ(resolveGaiaModel(), "fireworks.deepseek-v4p1-flash-1214") << saved;
        EXPECT_EQ(resolveFireworksModel(), "accounts/fireworks/models/deepseek-v4p1-flash-1214") << saved;
    }
    writeConfig({{"last_model", "hybrid"}, {"hybrid_cheap_model", "fireworks.deepseek-v4p1-flash"}});
    EXPECT_EQ(resolveGaiaModel(), "fireworks.deepseek-v4p1-flash-1214");
    writeConfig({{"last_model", "amd.DeepSeek-V4.1-Flash"}});
    EXPECT_EQ(resolveGaiaModel(), "amd.DeepSeek-V4.1-Flash") << "the gateway's own copy stays";
}

TEST_F(GaiaSetup, FireworksIdsMapToFireworksOwn) {
    EXPECT_EQ(fireworksModelId("fireworks.deepseek-v4p1-flash"), "accounts/fireworks/models/deepseek-v4p1-flash");
    EXPECT_EQ(fireworksModelId("fireworks.accounts/fireworks/models/glm-5p3-flash"),
              "accounts/fireworks/models/glm-5p3-flash");
    EXPECT_EQ(fireworksModelId("accounts/fireworks/models/glm-5p3-flash"), "accounts/fireworks/models/glm-5p3-flash");
    for (const char* other : {"Gemma-4-E4B-it-GGUF", "amd.DeepSeek-V4.1-Flash", "fireworks.", "fireworks.a/b",
                              "accounts/fireworks/models/", "claude-opus-5-5", ""}) {
        EXPECT_EQ(fireworksModelId(other), "") << other;
    }
}

TEST_F(GaiaSetup, FireworksWithNoModelNeverAsksForALocalOne) {
    EXPECT_EQ(resolveFireworksModel(), kFireworksDefaultModel) << "no config.json: not Gemma";
    writeConfig({{"default_model", "Qwen3.5-2B-GGUF"}, {"last_model", "Gemma-4-E4B-it-GGUF"}});
    EXPECT_EQ(resolveFireworksModel(), kFireworksDefaultModel) << "a local pick isn't served by Fireworks";
    writeConfig({{"default_model", "Qwen3.5-2B-GGUF"}, {"last_model", "fireworks.glm-5p3-flash"}});
    EXPECT_EQ(resolveFireworksModel(), "accounts/fireworks/models/glm-5p3-flash") << "GAIA's Fireworks pick";
}

TEST_F(GaiaSetup, HybridRunsOnItsCheapModel) {
    EXPECT_TRUE(isHybridModel("hybrid"));
    EXPECT_TRUE(isHybridModel("  Hybrid\n"));
    EXPECT_FALSE(isHybridModel("hybrid-2"));
    EXPECT_FALSE(isHybridModel(""));

    EXPECT_EQ(resolveHybridModel("Gemma-4-E4B-it-GGUF"), "Gemma-4-E4B-it-GGUF");
    EXPECT_EQ(resolveHybridModel("hybrid"), "amd.DeepSeek-V4.1-Flash");

    writeConfig({{"default_model", "hybrid"}});
    EXPECT_EQ(resolveGaiaModel(), "amd.DeepSeek-V4.1-Flash");
    writeConfig({{"default_model", "hybrid"}, {"hybrid_cheap_model", "amd.Other"}});
    EXPECT_EQ(resolveGaiaModel(), "amd.Other");
    EXPECT_EQ(resolveHybridModel(" Hybrid "), "amd.Other");

    writeConfig({{"default_model", "hybrid"}, {"hybrid_cheap_model", "hybrid"}});
    EXPECT_THROW(resolveHybridModel("hybrid"), std::runtime_error);
    EXPECT_THROW(resolveGaiaModel(), std::runtime_error);
}

TEST_F(GaiaSetup, ClaudeDefaultIsNotALemonadeModel) {
    writeConfig({{"default_model", "claude-opus-5-5"}, {"last_model", "Qwen3.5-4B-GGUF"}});
    EXPECT_EQ(resolveGaiaModel(), "Qwen3.5-4B-GGUF");
    writeConfig({{"default_model", "Qwen3.5-4B-GGUF"}, {"last_model", "claude-opus-5-5"}});
    EXPECT_EQ(resolveGaiaModel(), "Qwen3.5-4B-GGUF");
    writeConfig({{"default_model", "claude-opus-5-5"}});
    EXPECT_EQ(resolveGaiaModel(), kGaiaFallbackModel);
}

TEST_F(GaiaSetup, BrokenConfigFailsLoudly) {
    std::ofstream(home_ / "config.json") << "{not json";
    EXPECT_THROW(resolveGaiaModel(), std::runtime_error);
    writeConfig({{"default_model", 7}});
    EXPECT_THROW(resolveGaiaModel(), std::runtime_error);
}

// ---- the Fireworks key saved in GAIA ----------------------------------------

// gaia.connectors.vault's own encoder made this envelope: master key 00 01 .. 1f,
// entries {"secret:fireworks_api_key": "fw-test-key-123", "secret:other": "x"}.
constexpr const char* kVaultMasterKey = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f";
constexpr const char* kVaultHex =
    "474149415631010707070707070707070707077448c3321b7dbe91b5bf29fba22291f8d339f949ee9ef37c89d42c917781536b"
    "4e1b9a1bf862ceb064898c89a764ad0bd02dca64e4933229b1ca92870ecae6847fca845aecba08fb6ea3153dcba166f8fe092f56"
    "b3b90dd8228badedf2286098f51a18";

class SavedKey : public GaiaSetup {
protected:
    void SetUp() override {
        GaiaSetup::SetUp();
        env_.set("GAIA_VAULT_FILE", (home_ / "vault.enc").string());
        setKeyringBackendForTesting([this](const std::string& service, const std::string& user) {
            EXPECT_EQ(service, "gaia.connections");
            const auto it = store_.find(user);
            return it == store_.end() ? std::nullopt : std::optional<std::string>(it->second);
        });
    }
    void TearDown() override {
        setKeyringBackendForTesting({});
        GaiaSetup::TearDown();
    }
    void writeVaultAt(const fs::path& path, const std::string& hex) {
        std::string bytes;
        for (size_t i = 0; i + 1 < hex.size(); i += 2) bytes += static_cast<char>(std::stoi(hex.substr(i, 2), nullptr, 16));
        std::ofstream(path, std::ios::binary) << bytes;
    }
    void writeVault(std::string hex) { writeVaultAt(home_ / "vault.enc", hex); }
    std::map<std::string, std::string> store_;
};

TEST_F(SavedKey, ReadsTheKeyFromGaiasVault) {
    store_["vault-master-key"] = kVaultMasterKey;
    writeVault(kVaultHex);
    EXPECT_EQ(savedFireworksKey(), "fw-test-key-123");
}

#ifdef _WIN32
TEST_F(SavedKey, ReadsTheVaultFromANonAnsiUserProfile) {
    env_.set("GAIA_VAULT_FILE", std::nullopt);
    testsupport::EnvGuard profile("USERPROFILE");
    const fs::path profilePath = fs::temp_directory_path() / fs::u8path("gaia-9924-vault-\xD0\x96");
    std::error_code ec;
    fs::remove_all(profilePath, ec);
    fs::create_directories(profilePath / ".gaia" / "connectors", ec);
    testsupport::setEnvWide(L"USERPROFILE", profilePath.u8string());
    store_["vault-master-key"] = kVaultMasterKey;
    writeVaultAt(profilePath / ".gaia" / "connectors" / "vault.enc", kVaultHex);
    EXPECT_EQ(savedFireworksKey(), "fw-test-key-123");
    fs::remove_all(profilePath, ec);
}
#endif

TEST_F(SavedKey, AKeySavedBeforeTheVaultIsStillRead) {
    store_["secret:fireworks_api_key"] = "fw-legacy\n";
    EXPECT_EQ(savedFireworksKey(), "fw-legacy") << "no vault file yet";
    store_["vault-master-key"] = kVaultMasterKey;
    writeVault(kVaultHex);
    EXPECT_EQ(savedFireworksKey(), "fw-test-key-123") << "the vault wins, as GAIA reads it";
}

TEST_F(SavedKey, NoSavedKeyIsEmpty) {
    EXPECT_EQ(savedFireworksKey(), "");
}

TEST_F(SavedKey, AVaultThatWontOpenFailsLoudly) {
    writeVault(kVaultHex);
    EXPECT_THROW(savedFireworksKey(), std::runtime_error) << "master key missing";
    store_["vault-master-key"] = std::string(64, 'f');
    try {
        savedFireworksKey();
        FAIL() << "a wrong master key must not read as no key";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("FIREWORKS_API_KEY"), std::string::npos) << e.what();
    }
    store_["vault-master-key"] = kVaultMasterKey;
    std::string tampered = kVaultHex;
    tampered[60] = tampered[60] == '0' ? '1' : '0';
    writeVault(tampered);
    EXPECT_THROW(savedFireworksKey(), std::runtime_error) << "tampered ciphertext";
    writeVault("4741494156");
    EXPECT_THROW(savedFireworksKey(), std::runtime_error) << "cut short";
}

TEST_F(SavedKey, AKeySavedInPiecesIsNamedNotMisread) {
    store_["secret:fireworks_api_key"] = "gaia-chunked-v2:2:abcd";
    EXPECT_THROW(savedFireworksKey(), std::runtime_error);
}

// ---- the download check, against a mock Lemonade --------------------------

const char* kCatalog = R"({"data":[
    {"id":"Have-GGUF","downloaded":true,"size":2.5},
    {"id":"Missing-GGUF","downloaded":false,"size":6.2},
    {"id":"Two-Part-GGUF","downloaded":false,"size":2.0},
    {"id":"qwen4-35b-a3b-FLM","downloaded":false,"size":25.0},
    {"id":"amd.Cloud","recipe":"cloud","downloaded":false}]})";

const char* kPullDone = "event: complete\ndata: {\"percent\":100}\n\n";

// Two 1 GB files, each reported in ten steps, then `complete`.
std::string twoFilePull() {
    std::string sse;
    for (int file = 1; file <= 2; ++file) {
        for (int step = 1; step <= 10; ++step) {
            const json e = {{"file", "part" + std::to_string(file) + ".gguf"},
                            {"file_index", file},
                            {"total_files", 2},
                            {"bytes_downloaded", step * 100000000ull},
                            {"bytes_total", 1000000000ull},
                            {"percent", step * 10}};
            sse += "event: progress\ndata: " + e.dump() + "\n\n";
        }
    }
    return sse + kPullDone;
}

class ModelCheck : public ::testing::Test {
protected:
    void SetUp() override { mock_.setModelsList(kCatalog); }

    std::string check(const std::string& model, bool yes, bool tty, const std::string& answer = "") {
        LemonadeClient client(mock_.baseUrl());
        std::istringstream in(answer);
        DownloadPrompt p{tty, &in, &err_};
        try {
            checkServerAndModel(client, model, {ServerSource::GaiaRunning, "/home/.gaia/lemonade"}, yes, p);
        } catch (const std::exception& e) {
            return e.what();
        }
        return "";
    }

    bench::MockLlmServer mock_;
    std::ostringstream err_;
};

TEST_F(ModelCheck, DownloadedModelPasses) { EXPECT_EQ(check("Have-GGUF", false, false), ""); }

TEST_F(ModelCheck, CloudModelIsLeftToTheServer) { EXPECT_EQ(check("amd.Cloud", false, false), ""); }

TEST_F(ModelCheck, NoTerminalRefusesAndNamesYes) {
    const std::string e = check("Missing-GGUF", false, false);
    EXPECT_NE(e.find("Missing-GGUF is not downloaded (6.2 GB)"), std::string::npos) << e;
    EXPECT_NE(e.find("--yes"), std::string::npos) << e;
    EXPECT_EQ(mock_.loadRequestCount(), 0) << "nothing may load a missing model";
}

// Lemonade lists the 25 GB this model loads; the download is 45 GB.
TEST_F(ModelCheck, AModelThatDownloadsMoreThanItLoadsShowsItsDownload) {
    const std::string e = check("qwen4-35b-a3b-FLM", false, false);
    EXPECT_NE(e.find("qwen4-35b-a3b-FLM is not downloaded (45.0 GB)"), std::string::npos) << e;
}

TEST_F(ModelCheck, TerminalAsksAndANoDownloadsNothing) {
    const std::string e = check("Missing-GGUF", false, true, "n\n");
    EXPECT_NE(err_.str().find("Missing-GGUF is not downloaded (6.2 GB). Download it now? [y/N]"),
              std::string::npos) << err_.str();
    EXPECT_NE(e.find("Nothing was downloaded"), std::string::npos) << e;
    EXPECT_EQ(err_.str().find("downloading"), std::string::npos);
}

TEST_F(ModelCheck, EofIsANo) {
    EXPECT_NE(check("Missing-GGUF", false, true, "").find("Nothing was downloaded"), std::string::npos);
}

// Lemonade counts bytes per file; the lines count the whole model, so they never fall back.
TEST_F(ModelCheck, WithNoTerminalProgressIsALineEveryTenPercentAcrossFiles) {
    mock_.setPullStream(twoFilePull());
    EXPECT_EQ(check("Two-Part-GGUF", true, false), "");
    std::vector<int> percents;
    std::istringstream lines(err_.str());
    for (std::string line; std::getline(lines, line);) {
        const std::string lead = "gaiacpp: downloading Two-Part-GGUF: ";
        if (line.rfind(lead, 0) == 0) percents.push_back(std::stoi(line.substr(lead.size())));
    }
    EXPECT_EQ(percents, (std::vector<int>{10, 20, 30, 40, 50, 60, 70, 80, 90, 100})) << err_.str();
    EXPECT_NE(err_.str().find("Two-Part-GGUF: 50% (1.0 / 2.0 GB)"), std::string::npos) << err_.str();
    EXPECT_EQ(err_.str().find('\r'), std::string::npos) << "no bar redrawn where nobody watches";
    EXPECT_NE(err_.str().find("gaiacpp: downloaded Two-Part-GGUF"), std::string::npos) << err_.str();
}

TEST_F(ModelCheck, AtATerminalProgressIsOneBarThatEndsFull) {
    mock_.setPullStream(twoFilePull());
    EXPECT_EQ(check("Two-Part-GGUF", false, true, "y\n"), "");
    const std::string out = err_.str();
    EXPECT_NE(out.find("\r  ["), std::string::npos) << out;
    EXPECT_NE(out.find("] 100%  2.0 / 2.0 GB"), std::string::npos) << out;
    EXPECT_EQ(out.find("gaiacpp: downloading Two-Part-GGUF: "), std::string::npos) << "no 10% lines on a terminal";
    EXPECT_NE(out.find("\ngaiacpp: downloaded Two-Part-GGUF"), std::string::npos) << "the bar's line is ended";
}

TEST_F(ModelCheck, AFailedDownloadIsNeverReportedAsDownloaded) {
    for (const std::string& stream :
         {std::string("event: progress\ndata: {\"file\":\"a\",\"bytes_downloaded\":5,\"bytes_total\":10}\n\n"
                      "event: error\ndata: {\"error\":\"connection reset\"}\n\n"),
          std::string("event: progress\ndata: {\"file\":\"a\",\"bytes_downloaded\":5,\"bytes_total\":10}\n\n")}) {
        mock_.setPullStream(stream);
        err_.str("");
        const std::string e = check("Missing-GGUF", true, false);
        EXPECT_NE(e, "") << stream;
        EXPECT_EQ(err_.str().find("downloaded Missing-GGUF"), std::string::npos) << err_.str();
    }
}

// `gaiacpp models pull` asks the same question a run does.
class PullAsked : public ModelCheck {
protected:
    std::string pull(const std::string& model, bool yes, bool tty, const std::string& answer = "") {
        LemonadeClient client(mock_.baseUrl());
        std::istringstream in(answer);
        try {
            pullModelAsked(client, model, "", "", yes, DownloadPrompt{tty, &in, &err_});
        } catch (const std::exception& e) {
            return e.what();
        }
        return "";
    }
};

TEST_F(PullAsked, NoTerminalAndNoYesDownloadsNothingAndNamesYesAndTheSize) {
    const std::string e = pull("Missing-GGUF", false, false);
    EXPECT_NE(e.find("Missing-GGUF is not downloaded (6.2 GB)"), std::string::npos) << e;
    EXPECT_NE(e.find("Pass --yes to download it."), std::string::npos) << e;
    EXPECT_EQ(e.find("--model"), std::string::npos) << "a run's way out isn't a pull's: " << e;
    EXPECT_TRUE(mock_.receivedPullBodies().empty());
}

TEST_F(PullAsked, ATerminalIsAskedWithTheSizeAndANoDownloadsNothing) {
    const std::string e = pull("Missing-GGUF", false, true, "n\n");
    EXPECT_NE(err_.str().find("Missing-GGUF is not downloaded (6.2 GB). Download it now? [y/N]"), std::string::npos)
        << err_.str();
    EXPECT_NE(e.find("Nothing was downloaded"), std::string::npos) << e;
    EXPECT_TRUE(mock_.receivedPullBodies().empty());
}

TEST_F(PullAsked, YesDownloadsWithoutAsking) {
    EXPECT_EQ(pull("Missing-GGUF", true, true), "");
    EXPECT_EQ(err_.str().find("[y/N]"), std::string::npos) << err_.str();
    ASSERT_EQ(mock_.receivedPullBodies().size(), 1u);
    EXPECT_EQ(json::parse(mock_.receivedPullBodies()[0]), json({{"model_name", "Missing-GGUF"}, {"stream", true}}));
}

TEST_F(PullAsked, AModelOnDiskIsNotAskedAbout) {
    EXPECT_EQ(pull("Have-GGUF", false, false), "");
    EXPECT_EQ(mock_.receivedPullBodies().size(), 1u);
}

// A yes downloads through /pull, never through a load.
TEST(ModelCheckDownload, AYesPullsByNameAndNeverLoads) {
    for (const bool viaFlag : {true, false}) {
        httplib::Server srv;
        std::atomic<int> pulls{0}, loads{0};
        std::string pulled;
        srv.Get("/api/v1/models", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(kCatalog, "application/json");
        });
        srv.Post("/api/v1/pull", [&](const httplib::Request& req, httplib::Response& res) {
            ++pulls;
            pulled = req.body;
            res.set_content(kPullDone, "text/event-stream");
        });
        srv.Post("/api/v1/load", [&](const httplib::Request&, httplib::Response& res) {
            ++loads;
            res.set_content(R"({"status":"ok"})", "application/json");
        });
        const int port = srv.bind_to_any_port("127.0.0.1");
        std::thread t([&srv] { srv.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(srv));

        LemonadeClient client("http://127.0.0.1:" + std::to_string(port) + "/api/v1");
        std::istringstream in(viaFlag ? "" : "y\n");
        std::ostringstream err;
        DownloadPrompt p{!viaFlag, &in, &err};
        EXPECT_NO_THROW(checkServerAndModel(client, "Missing-GGUF", {ServerSource::GaiaRunning, "x"}, viaFlag, p));
        EXPECT_EQ(pulls.load(), 1);
        EXPECT_EQ(json::parse(pulled), json({{"model_name", "Missing-GGUF"}, {"stream", true}}));
        EXPECT_EQ(loads.load(), 0);
        EXPECT_NE(err.str().find("downloading Missing-GGUF (6.2 GB)"), std::string::npos) << err.str();
        EXPECT_EQ(err.str().find("[y/N]") == std::string::npos, viaFlag) << "--yes asks nothing";
        srv.stop();
        t.join();
    }
}

TEST_F(ModelCheck, UnknownModelIsNamed) {
    const std::string e = check("Nope-GGUF", true, true);
    EXPECT_NE(e.find("Nope-GGUF isn't a model the model server"), std::string::npos) << e;
}

TEST_F(ModelCheck, UnreachableGaiaServerSaysHowToStartGaia) {
    LemonadeClient client("http://127.0.0.1:1/api/v1");
    std::istringstream in;
    DownloadPrompt p{false, &in, &err_};
    try {
        checkServerAndModel(client, "Have-GGUF", {ServerSource::GaiaStopped, "/h/.gaia/lemonade"}, false, p);
        FAIL() << "an unreachable server must stop the run";
    } catch (const std::exception& e) {
        const std::string msg = e.what();
        EXPECT_NE(msg.find("GAIA's model server isn't running"), std::string::npos) << msg;
        // The Agent UI swaps this exact sentence for its own (NATIVE_SERVER_START_HINT in surface_hints.py).
        EXPECT_NE(msg.find("Open GAIA, or run `gaia daemon start`, then try again."), std::string::npos) << msg;
    }
}

// A server whose model list is `status` and `body`, for replies Lemonade never sends.
std::string checkAgainstReply(int status, const std::string& body, const ServerOrigin& origin) {
    httplib::Server srv;
    srv.Get("/api/v1/models", [&](const httplib::Request&, httplib::Response& res) {
        res.status = status;
        res.set_content(body, "application/json");
    });
    const int port = srv.bind_to_any_port("127.0.0.1");
    std::thread t([&srv] { srv.listen_after_bind(); });
    EXPECT_TRUE(testsupport::waitListening(srv));
    std::string msg;
    {
        LemonadeClient client("http://127.0.0.1:" + std::to_string(port) + "/api/v1");
        std::istringstream in;
        std::ostringstream err;
        try {
            checkServerAndModel(client, "Have-GGUF", origin, false, DownloadPrompt{false, &in, &err});
        } catch (const std::exception& e) {
            msg = e.what();
        }
    }  // the client's open connection would hold stop() up
    srv.stop();
    t.join();
    return msg;
}

bool has(const std::string& text, const std::string& part) { return text.find(part) != std::string::npos; }

// A server that answers is running: telling the user to start it sends them nowhere.
TEST(ServerAnswersWithAnError, ARefusedKeyOfTheUsersNamesItsVariableNotTheDaemon) {
    ServerOrigin origin{ServerSource::GaiaRunning, "/h/.gaia/lemonade"};
    origin.keyVar = "LEMONADE_API_KEY";
    const std::string e = checkAgainstReply(401, R"({"error":"bad key"})", origin);
    EXPECT_TRUE(has(e, "HTTP 401")) << e;
    EXPECT_TRUE(has(e, "refused the key in LEMONADE_API_KEY")) << e;
    EXPECT_TRUE(has(e, "unset LEMONADE_API_KEY")) << e;
    EXPECT_FALSE(has(e, "did not answer")) << e;
    EXPECT_FALSE(has(e, "gaia daemon start")) << e;
}

TEST(ServerAnswersWithAnError, ARefusedKeyOnANamedServerSaysWhereTheAddressCameFrom) {
    ServerOrigin origin{ServerSource::Flag, "--base-url"};
    origin.keyVar = "MY_KEY";
    const std::string e = checkAgainstReply(403, "", origin);
    EXPECT_TRUE(has(e, "HTTP 403")) << e;
    EXPECT_TRUE(has(e, "Set MY_KEY to the key that server expects")) << e;
    EXPECT_TRUE(has(e, "came from --base-url")) << e;
    EXPECT_FALSE(has(e, "gaia daemon")) << e;
}

TEST(ServerAnswersWithAnError, ARefusalWithNoKeySentSaysHowToSendOne) {
    const std::string e = checkAgainstReply(401, "", {ServerSource::LemonadeEnv, "LEMONADE_BASE_URL"});
    EXPECT_TRUE(has(e, "needs a key and none was sent")) << e;
    EXPECT_TRUE(has(e, "GAIA_API_KEY")) << e;
    EXPECT_TRUE(has(e, "--api-key-env")) << e;
    EXPECT_TRUE(has(e, "came from LEMONADE_BASE_URL")) << e;
}

TEST(ServerAnswersWithAnError, GaiasOwnKeyRefusedMeansItsRecordIsStale) {
    ServerOrigin origin{ServerSource::GaiaRunning, "/h/.gaia/lemonade"};
    origin.gaiaKey = true;
    const std::string e = checkAgainstReply(401, "", origin);
    EXPECT_TRUE(has(e, "refused GAIA's own key")) << e;
    EXPECT_TRUE(has(e, "gaia daemon restart")) << e;
}

TEST(ServerAnswersWithAnError, AServerErrorIsReportedWithItsStatusAndTheAddressesSource) {
    const std::string e =
        checkAgainstReply(500, "boom\nline two", {ServerSource::GaiaBaseUrlEnv, "GAIA_BASE_URL"});
    EXPECT_TRUE(has(e, "answered, but not the way GAIA's model server (Lemonade) does: HTTP 500: boom line two")) << e;
    EXPECT_TRUE(has(e, "came from GAIA_BASE_URL")) << e;
    EXPECT_FALSE(has(e, "did not answer")) << e;
    EXPECT_FALSE(has(e, "gaia daemon start")) << e;
}

TEST(ServerAnswersWithAnError, AReplyThatIsNotJsonOrNotAModelListIsNotAServerThatIsDown) {
    for (const char* body : {"<html>router login</html>", R"({"hello":"world"})"}) {
        const std::string e = checkAgainstReply(200, body, {ServerSource::Default, "/h/.gaia/lemonade"});
        EXPECT_TRUE(has(e, "answered, but not the way GAIA's model server (Lemonade) does")) << e;
        EXPECT_TRUE(has(e, "Lemonade's standard port")) << e;
        EXPECT_TRUE(has(e, "gaia init")) << e;
        EXPECT_FALSE(has(e, "No model server answered")) << e;
    }
}

// Another program on GAIA's last port: GAIA is still the thing to start, and the reply is shown.
TEST(ServerAnswersWithAnError, AnotherProgramOnGaiasLastPortIsNamed) {
    const std::string e = checkAgainstReply(404, "nope", {ServerSource::GaiaStopped, "/h/.gaia/lemonade"});
    EXPECT_TRUE(has(e, "another program answered at its last address")) << e;
    EXPECT_TRUE(has(e, "HTTP 404: nope")) << e;
    EXPECT_TRUE(has(e, "gaia daemon start")) << e;
}

// The sidecar's key, on every platform: nothing local goes to another machine.
TEST_F(GaiaSetup, ANamedServersKey) {
    writeState(8123, "gaia-own-key", ownPid());
    const GaiaServer own = runningGaiaServer();
    const std::string remote = "http://models.example.com/api/v1";
    const std::string local = "http://127.0.0.1:9000/api/v1";
    const std::string gaias = "http://localhost:8123/api/v1";
    ServerOrigin o;

    EXPECT_EQ(keyForNamedServer(own, remote, "local-key", o), "") << "the local Lemonade key left this PC";
    EXPECT_EQ(o.keyVar, "");
    EXPECT_EQ(keyForNamedServer(own, remote, "", o), "") << "GAIA's own key left this PC";
    EXPECT_FALSE(o.gaiaKey);
    EXPECT_EQ(keyForNamedServer(own, local, "local-key", o), "local-key");
    EXPECT_EQ(o.keyVar, "LEMONADE_API_KEY");
    EXPECT_EQ(keyForNamedServer(own, gaias, "", o), "gaia-own-key");
    EXPECT_TRUE(o.gaiaKey);
    EXPECT_EQ(keyForNamedServer(own, local, "", o), "") << "GAIA's key is for GAIA's port only";

    GaiaServer foreign = own;
    foreign.envKeyForeign = true;
    EXPECT_EQ(keyForNamedServer(foreign, gaias, "stale-export", o), "gaia-own-key");

    env_.set("GAIA_API_KEY", "for-that-server");
    EXPECT_EQ(keyForNamedServer(own, remote, "local-key", o), "for-that-server");
    EXPECT_EQ(o.keyVar, "GAIA_API_KEY");
    EXPECT_FALSE(o.gaiaKey);
    EXPECT_EQ(keyForNamedServer(own, local, "local-key", o), "for-that-server") << "the key the user named wins";
}

// LEMONADE_API_KEY is the key for the server LEMONADE_BASE_URL names, even on another machine (#10215).
TEST_F(GaiaSetup, TheLemonadeKeyGoesToTheServerLemonadeBaseUrlNames) {
    const GaiaServer own = runningGaiaServer();
    env_.set("LEMONADE_BASE_URL", "http://192.168.1.50:8000/api/v1");
    ServerOrigin o;
    for (const char* same : {"http://192.168.1.50:8000/api/v1", "http://192.168.1.50:8000/api/v1/",
                             "http://192.168.1.50:8000/api/v0", "HTTP://192.168.1.50:8000",
                             "http://192.168.1.50:08000/x"}) {
        EXPECT_EQ(keyForNamedServer(own, same, "remote-key", o), "remote-key") << same;
        EXPECT_EQ(o.keyVar, "LEMONADE_API_KEY") << same;
    }
    for (const char* other : {"http://192.168.1.51:8000/api/v1", "http://192.168.1.50:8001/api/v1",
                              "https://192.168.1.50:8000/api/v1", "http://models.example.com/api/v1",
                              "http://user@192.168.1.50:8000/api/v1", "http://192.168.1.50.evil.example:8000/api/v1"}) {
        EXPECT_EQ(keyForNamedServer(own, other, "remote-key", o), "") << other << " got LEMONADE_BASE_URL's key";
        EXPECT_EQ(o.keyVar, "") << other;
    }
    EXPECT_EQ(keyForNamedServer(own, "http://127.0.0.1:9000/api/v1", "remote-key", o), "remote-key")
        << "a loopback server still gets the key";

    env_.set("LEMONADE_BASE_URL", "http://Lemon.LAN/api/v1");
    EXPECT_EQ(keyForNamedServer(own, "http://lemon.lan:80/api/v0/", "remote-key", o), "remote-key");
    EXPECT_EQ(keyForNamedServer(own, "http://lemon.lan:8080/api/v1", "remote-key", o), "");

    AgentConfig cfg;
    cfg.baseUrl = "http://lemon.lan/api/v1";
    env_.set("LEMONADE_API_KEY", "remote-key");
    EXPECT_EQ(resolveApiKey(cfg), "remote-key");
    noteKeySource(o, cfg, false);
    EXPECT_EQ(o.keyVar, "LEMONADE_API_KEY");
    cfg.baseUrl = "http://elsewhere.example/api/v1";
    EXPECT_EQ(resolveApiKey(cfg), "") << "a --base-url elsewhere got LEMONADE_BASE_URL's key";
}

TEST_F(GaiaSetup, TheKeySourceIsNamedTheWayTheKeyIsChosen) {
    AgentConfig cfg;
    cfg.baseUrl = "http://127.0.0.1:9/api/v1";
    ServerOrigin o;
    noteKeySource(o, cfg, false);
    EXPECT_EQ(o.keyVar, "") << "no key set";
    env_.set("LEMONADE_API_KEY", "local");
    noteKeySource(o, cfg, false);
    EXPECT_EQ(o.keyVar, "LEMONADE_API_KEY");
    cfg.baseUrl = "http://example.com/api/v1";
    noteKeySource(o, cfg, false);
    EXPECT_EQ(o.keyVar, "") << "the local Lemonade key is never sent to another host";
    env_.set("GAIA_API_KEY", "mine");
    noteKeySource(o, cfg, false);
    EXPECT_EQ(o.keyVar, "GAIA_API_KEY");
    cfg.apiKeyEnv = "MY_KEY";
    noteKeySource(o, cfg, false);
    EXPECT_EQ(o.keyVar, "MY_KEY");
    noteKeySource(o, cfg, true);
    EXPECT_TRUE(o.gaiaKey);
    EXPECT_EQ(o.keyVar, "");
}

TEST_F(ModelCheck, NothingFoundNeverSaysToStartAServerOnTheStandardPort) {
    LemonadeClient client("http://127.0.0.1:1/api/v1");
    std::istringstream in;
    DownloadPrompt p{false, &in, &err_};
    try {
        checkServerAndModel(client, "Have-GGUF", {ServerSource::Default, "/h/.gaia/lemonade"}, false, p);
        FAIL();
    } catch (const std::exception& e) {
        const std::string msg = e.what();
        EXPECT_NE(msg.find("gaia init"), std::string::npos) << msg;
        EXPECT_EQ(msg.find("lemonade-server"), std::string::npos) << msg;
        EXPECT_EQ(msg.find("Check that the service is running"), std::string::npos) << msg;
    }
}

}  // namespace

TEST(GaiaSetupDisplay, AnUnreachableServerIsNamedWithoutItsSignInPart) {
    int closedPort = 0;
    {
        bench::MockLlmServer gone;  // bound, then closed: nothing listens there now
        closedPort = gone.port();
    }
    LemonadeClient client(LemonadeClientConfig{"http://user:pw-example@127.0.0.1:" + std::to_string(closedPort)});
    for (const ServerSource source :
         {ServerSource::GaiaRunning, ServerSource::GaiaStopped, ServerSource::LemonadeEnv, ServerSource::Flag}) {
        for (const Surface surface : {Surface::Terminal, Surface::App}) {
            std::ostringstream log;
            std::streambuf* const saved = std::cerr.rdbuf(log.rdbuf());
            const std::string reason = serverDownReason(client, ServerOrigin{source, "--base-url"}, surface);
            std::cerr.rdbuf(saved);
            // The app's banner for GAIA's own server leaves the address to the log.
            EXPECT_NE((reason + log.str()).find(std::to_string(closedPort)), std::string::npos)
                << "names where it looked";
            EXPECT_EQ(reason.find("pw-example"), std::string::npos) << "the reason shows the sign-in part";
            EXPECT_EQ(log.str().find("pw-example"), std::string::npos) << "the log shows the sign-in part";
        }
    }
}

TEST(GaiaSetupDisplay, AModelCheckNamesTheServerWithoutItsSignInPart) {
    bench::MockLlmServer mock;
    LemonadeClient client(LemonadeClientConfig{"http://user:pw-example@127.0.0.1:" + std::to_string(mock.port())});
    try {
        checkServerAndModel(client, "no-such-model", ServerOrigin{ServerSource::Flag, "--base-url"}, false,
                            DownloadPrompt{});
        FAIL() << "expected an unknown-model error";
    } catch (const std::runtime_error& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("127.0.0.1"), std::string::npos) << "names the server";
        EXPECT_EQ(what.find("pw-example"), std::string::npos) << "the error shows the sign-in part";
    }
}

TEST(GaiaSetupInit, LemonadeVersionParsingMatchesCalVerAndSemVer) {
    EXPECT_EQ(parseLemonadeVersion("2026.50.3"), (std::vector<int>{2026, 50, 3}));
    EXPECT_EQ(parseLemonadeVersion("2026.44.1~12.abc1234"), (std::vector<int>{2026, 44, 1}));
    EXPECT_EQ(parseLemonadeVersion("v2026.48.0+ppa1"), (std::vector<int>{2026, 48, 0}));
    EXPECT_EQ(parseLemonadeVersion("11.9.0"), (std::vector<int>{11, 9, 0}));
    EXPECT_EQ(parseLemonadeVersion(""), std::nullopt);
    EXPECT_EQ(parseLemonadeVersion("not-a-version"), std::nullopt);

    const std::string floor = minLemonadeVersion();
    EXPECT_EQ(lemonadeVersionMeetsMin("2026.50.3", floor), std::optional<bool>(true));
    EXPECT_EQ(lemonadeVersionMeetsMin(floor + "~12.abc1234", floor), std::optional<bool>(true));
    EXPECT_EQ(lemonadeVersionMeetsMin("11.9.0", floor), std::optional<bool>(false));
    EXPECT_EQ(lemonadeVersionMeetsMin("9.1.4", floor), std::optional<bool>(false));
    EXPECT_EQ(lemonadeVersionMeetsMin("2026.40.0", "2026.44.1"), std::optional<bool>(false));
    EXPECT_EQ(lemonadeVersionMeetsMin("", floor), std::nullopt);
    EXPECT_EQ(lemonadeVersionMeetsMin("not-a-version", floor), std::nullopt);
}

TEST(GaiaSetupInit, ProbeInitReadinessChecksModelPresenceCloudModelsAndVersion) {
    bench::MockLlmServer mock;
    LemonadeClient client(LemonadeClientConfig{mock.baseUrl()});
    const ServerOrigin origin{ServerSource::LemonadeEnv, "LEMONADE_BASE_URL"};

    // 1. Empty catalog -> not ready, model.present=false, compatible=true.
    mock.setHealth(R"({"status":"ok","version":"2026.50.3","all_models_loaded":[]})");
    mock.setModelsList(R"({"data":[]})");
    {
        const InitProbeResult r = probeInitReadiness(client, origin, "Qwen4-35B-A3B-GGUF", "2026.44.1");
        EXPECT_FALSE(r.ready);
        EXPECT_TRUE(r.reachable);
        EXPECT_EQ(r.version, std::optional<std::string>("2026.50.3"));
        EXPECT_EQ(r.compatible, std::optional<bool>(true));
        EXPECT_FALSE(r.modelPresent);
        EXPECT_EQ(r.modelLoadable, std::nullopt);
        ASSERT_TRUE(r.hint.has_value());
        EXPECT_NE(r.hint->find("Qwen4-35B-A3B-GGUF"), std::string::npos) << *r.hint;
    }

    // 2. Local model present (matched across user. prefix + case) with context_length.
    mock.setModelsList(R"({"data":[{"id":"Qwen4-35B-A3B-GGUF","downloaded":true,"context_length":65536}]})");
    {
        const InitProbeResult r = probeInitReadiness(client, origin, "user.qwen4-35b-a3b-gguf", "2026.44.1");
        EXPECT_TRUE(r.ready);
        EXPECT_TRUE(r.reachable);
        EXPECT_EQ(r.compatible, std::optional<bool>(true));
        EXPECT_TRUE(r.modelPresent);
        EXPECT_EQ(r.modelLoadable, std::optional<bool>(true));
        EXPECT_EQ(r.ctxSize, std::optional<int>(65536));
        EXPECT_EQ(r.hint, std::nullopt);
    }

    // 3. Local model explicitly marked downloaded:false is treated as absent.
    mock.setModelsList(R"({"data":[{"id":"Qwen4-35B-A3B-GGUF","downloaded":false,"recipe":"llamacpp"}]})");
    {
        const InitProbeResult r = probeInitReadiness(client, origin, "Qwen4-35B-A3B-GGUF", "2026.44.1");
        EXPECT_FALSE(r.ready);
        EXPECT_FALSE(r.modelPresent);
    }

    // 4. Cloud model present in /models (even with downloaded:false) -> ready; absent -> not ready.
    mock.setModelsList(R"({"data":[{"id":"fireworks.deepseek-v4p1-flash","recipe":"cloud","downloaded":false}]})");
    {
        const InitProbeResult present =
            probeInitReadiness(client, origin, "fireworks.deepseek-v4p1-flash", "2026.44.1");
        EXPECT_TRUE(present.ready);
        EXPECT_TRUE(present.modelPresent);
        const InitProbeResult absent = probeInitReadiness(client, origin, "fireworks.other-model", "2026.44.1");
        EXPECT_FALSE(absent.ready);
        EXPECT_FALSE(absent.modelPresent);
    }

    // 5. Outdated Lemonade version takes precedence over missing model.
    mock.setHealth(R"({"status":"ok","version":"2026.40.0","all_models_loaded":[]})");
    mock.setModelsList(R"({"data":[]})");
    {
        const InitProbeResult r = probeInitReadiness(client, origin, "Qwen4-35B-A3B-GGUF", "2026.44.1");
        EXPECT_FALSE(r.ready);
        EXPECT_TRUE(r.reachable);
        EXPECT_EQ(r.version, std::optional<std::string>("2026.40.0"));
        EXPECT_EQ(r.compatible, std::optional<bool>(false));
        EXPECT_FALSE(r.modelPresent);
        ASSERT_TRUE(r.hint.has_value());
        EXPECT_NE(r.hint->find("2026.40.0"), std::string::npos) << *r.hint;
        EXPECT_NE(r.hint->find("2026.44.1"), std::string::npos) << *r.hint;
    }

    // 6. CalVer dev build clearing the floor is compatible; absent version is indeterminate (nullopt) and ready.
    mock.setModelsList(R"({"data":[{"id":"mock-model"}]})");
    mock.setHealth(R"({"status":"ok","version":"2026.44.1~12.abc1234","all_models_loaded":[]})");
    {
        const InitProbeResult r = probeInitReadiness(client, origin, "mock-model", "2026.44.1");
        EXPECT_TRUE(r.ready);
        EXPECT_EQ(r.compatible, std::optional<bool>(true));
    }
    mock.setHealth(R"({"status":"ok","all_models_loaded":[{"model_name":"mock-model","recipe_options":{"ctx_size":16384}}]})");
    {
        const InitProbeResult r = probeInitReadiness(client, origin, "mock-model", "2026.44.1");
        EXPECT_TRUE(r.ready);
        EXPECT_EQ(r.version, std::nullopt);
        EXPECT_EQ(r.compatible, std::nullopt);
        EXPECT_EQ(r.ctxSize, std::optional<int>(16384));
    }
}
