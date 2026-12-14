// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/media_tools.h>
#include <gaia/transcript.h>
#include <gaia/transcript_analysis.h>
#include <gaia/security.h>
#include <gaia/tool_registry.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <sstream>
#include <thread>

#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/wait_until.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct MediaServer {
    httplib::Server srv;
    std::thread t;
    int port = 0;
    std::string lastModel, lastFileName, lastFileType, lastAuth;
    size_t lastFileSize = 0;
    MediaServer() {
        srv.Post("/api/v1/audio/transcriptions", [this](const httplib::Request& req, httplib::Response& res) {
            lastAuth = req.get_header_value("Authorization");
            lastModel = req.form.get_field("model");
            const auto f = req.form.get_file("file");
            lastFileName = f.filename;
            lastFileType = f.content_type;
            lastFileSize = f.content.size();
            res.set_content(R"({"text":"hello from the meeting"})", "application/json");
        });
        srv.Post("/api/v1/images/generations", [this](const httplib::Request& req, httplib::Response& res) {
            lastModel = json::parse(req.body).value("model", "");
            // "PNGDATA" base64-encoded
            res.set_content(R"({"data":[{"b64_json":"UE5HREFUQQ=="}]})", "application/json");
        });
        port = srv.bind_to_any_port("127.0.0.1");
        t = std::thread([this] { srv.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(srv));
    }
    ~MediaServer() {
        srv.stop();
        t.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port) + "/api/v1"; }
};

struct Dir {
    fs::path path;
    Dir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / ("gaia-media-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~Dir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

}  // namespace

TEST(MediaToolsTest, RegisteredOnlyWhenConfigured) {
    ToolRegistry reg;
    MediaTools::registerAll(reg, MediaToolsOptions{});
    EXPECT_FALSE(reg.hasTool("transcribe_audio"));
    EXPECT_FALSE(reg.hasTool("generate_image"));
}

TEST(MediaToolsTest, TranscribeUploadsTheFileAsMultipart) {
    MediaServer s;
    Dir d;
    std::ofstream(d.path / "standup.wav", std::ios::binary) << std::string(2048, '\1');
    ToolRegistry reg;
    MediaToolsOptions o;
    o.transcribeModel = "Whisper-Base";
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), "k-123"}; };
    MediaTools::registerAll(reg, o);
    json r = reg.executeTool("transcribe_audio", json{{"path", (d.path / "standup.wav").string()}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["text"], "hello from the meeting");
    EXPECT_EQ(s.lastModel, "Whisper-Base");
    EXPECT_EQ(s.lastFileName, "standup.wav");
    EXPECT_EQ(s.lastFileType, "audio/wav");
    EXPECT_EQ(s.lastFileSize, 2048u);
    EXPECT_EQ(s.lastAuth, "Bearer k-123");

    json bad = reg.executeTool("transcribe_audio", json{{"path", (d.path / "notes.txt").string()}});
    EXPECT_EQ(bad["status"], "error");
}

TEST(MediaToolsTest, GenerateImageWritesTheDecodedPng) {
    MediaServer s;
    Dir d;
    ToolRegistry reg;
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    MediaToolsOptions o;
    o.imageModel = "SDXL-Turbo";
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), ""}; };
    o.checkPath = [&d](const std::string& p) {
        return p.rfind(d.path.string(), 0) == 0 ? "" : std::string("Refused: outside");
    };
    MediaTools::registerAll(reg, o);
    const std::string out = (d.path / "art" / "cat.png").string();
    json r = reg.executeTool("generate_image", json{{"prompt", "a cat"}, {"output_path", out}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    std::ifstream in(out, std::ios::binary);
    std::string content((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    EXPECT_EQ(content, "PNGDATA");
    EXPECT_EQ(s.lastModel, "SDXL-Turbo");
    EXPECT_EQ(reg.executeTool("generate_image", json{{"prompt", "x"}, {"output_path", "/etc/x.png"}})["status"],
              "error");
}

TEST(MediaToolsTest, Base64Decode) {
    EXPECT_EQ(MediaTools::base64Decode("aGVsbG8="), "hello");
    EXPECT_EQ(MediaTools::base64Decode("aGVs\nbG8h"), "hello!");
    EXPECT_THROW(MediaTools::base64Decode("not*valid"), std::invalid_argument);
}

TEST(MediaToolsTest, ScreenshotIsConfirmGatedAndConfined) {
    ToolInfo t = MediaTools::screenshotTool(
        [](const std::string& p) { return p.rfind("/etc", 0) == 0 ? std::string("Refused") : ""; });
    EXPECT_EQ(t.policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(t.callback(json{{"output_path", "/etc/shot.png"}})["status"], "error");
    EXPECT_EQ(t.callback(json{{"output_path", "shot.jpg"}})["status"], "error");
}

TEST(MediaToolsTest, ScreenshotRefusesAPathThatWouldEndTheShellQuote) {
    Dir d;
    ToolInfo t = MediaTools::screenshotTool();
    for (const char* name : {"a'; echo pwned > pwned.txt; '.png", "a\"b.png", "a`id`.png", "a$(id).png",
                             "a%PATH%.png", "a&b.png", "a|b.png", "a\nb.png"}) {
        const json r = t.callback(json{{"output_path", (d.path / name).string()}});
        ASSERT_EQ(r["status"], "error") << name;
        EXPECT_NE(r["error"].get<std::string>().find("may not contain"), std::string::npos) << r.dump();
    }
    EXPECT_TRUE(fs::is_empty(d.path)) << "nothing ran and nothing was written";
}

TEST(MediaToolsTest, NonAsciiFileNamesAreUtf8) {
    MediaServer s;
    Dir d;
    const fs::path folder = d.path / fs::u8path("caf\xc3\xa9 \xe6\x97\xa5\xe6\x9c\xac");
    fs::create_directories(folder);
    const fs::path audio = folder / fs::u8path("r\xc3\xa9union.wav");
    std::ofstream(audio, std::ios::binary) << std::string(512, '\1');
    ToolRegistry reg;
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    MediaToolsOptions o;
    o.transcribeModel = "Whisper-Base";
    o.imageModel = "SDXL-Turbo";
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), ""}; };
    MediaTools::registerAll(reg, o);

    json heard = reg.executeTool("transcribe_audio", json{{"path", audio.u8string()}});
    ASSERT_EQ(heard["status"], "success") << heard.dump();
    EXPECT_EQ(s.lastFileSize, 512u);

    const fs::path image = folder / fs::u8path("dess\xc3\xadn.png");
    json drawn = reg.executeTool("generate_image", json{{"prompt", "a cat"}, {"output_path", image.u8string()}});
    ASSERT_EQ(drawn["status"], "success") << drawn.dump();
    EXPECT_EQ(fs::file_size(image), 7u);
}

namespace {

// Minimal valid 1x1 PNG, base64-encoded.
constexpr const char* kTinyPngB64 =
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";

struct ScopedEnvVar {
    std::string name;
    std::string prev;
    bool hadPrev = false;
    ScopedEnvVar(const std::string& n, const std::string& val) : name(n) {
        if (const char* cur = std::getenv(n.c_str())) {
            hadPrev = true;
            prev = cur;
        }
        set(val);
    }
    ~ScopedEnvVar() {
        if (hadPrev) set(prev);
        else unset();
    }
    void set(const std::string& v) {
#ifdef _WIN32
        _putenv_s(name.c_str(), v.c_str());
#else
        setenv(name.c_str(), v.c_str(), 1);
#endif
    }
    void unset() {
#ifdef _WIN32
        _putenv_s(name.c_str(), "");
#else
        unsetenv(name.c_str());
#endif
    }
};

struct ImageMockServer {
    httplib::Server srv;
    std::thread t;
    int port = 0;
    std::string lastAuth;
    json lastRequest;
    int generateCalls = 0;
    int generateStatus = 200;
    std::string generateBody = std::string(R"({"data":[{"b64_json":")") + kTinyPngB64 + R"("}]})";
    json modelsBody = {
        {"data",
         json::array({
             {{"id", "Qwen3.6-35B-A3B-GGUF"}, {"recipe", "llamacpp"}, {"labels", json::array({"llm"})}},
             {{"id", "RealESRGAN-x4plus"}, {"recipe", "sd-cpp"}, {"labels", json::array({"image", "upscaling"})}},
             {{"id", "SDXL-Turbo"}, {"recipe", "sd-cpp"}, {"labels", json::array({"image"})}, {"downloaded", true}},
             {{"id", "Z-Image-Turbo"},
              {"recipe", "thenoise"},
              {"labels", json::array({"image"})},
              {"downloaded", true},
              {"image_defaults", {{"width", 1024}, {"height", 1024}, {"steps", 9}}}},
             {{"id", "Flux-2-Klein-4B"},
              {"recipe", "sd-cpp"},
              {"labels", json::array({"image"})},
              {"downloaded", false}},
         })}};

    ImageMockServer() {
        srv.Get("/api/v1/models", [this](const httplib::Request& req, httplib::Response& res) {
            lastAuth = req.get_header_value("Authorization");
            res.set_content(modelsBody.dump(), "application/json");
        });
        srv.Post("/api/v1/images/generations", [this](const httplib::Request& req, httplib::Response& res) {
            ++generateCalls;
            lastAuth = req.get_header_value("Authorization");
            lastRequest = json::parse(req.body, nullptr, false);
            res.status = generateStatus;
            res.set_content(generateBody, "application/json");
        });
        port = srv.bind_to_any_port("127.0.0.1");
        t = std::thread([this] { srv.listen_after_bind(); });
        while (!srv.is_running()) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    ~ImageMockServer() {
        srv.stop();
        t.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port) + "/api/v1"; }
};

}  // namespace

TEST(MediaToolsTest, GenerateImageReadsConfigDefaultsSavesPngAndSupportsOverrides) {
    ImageMockServer s;
    Dir home;
    ScopedEnvVar envHome("GAIA_HOME", home.path.u8string());
    ScopedEnvVar envCfgDir("GAIA_CONFIG_DIR", "");
    ScopedEnvVar envCfgFile("GAIA_CONFIG_FILE", "");
    std::ofstream(home.path / "config.json")
        << json{{"image_model", "Z-Image-Turbo"}, {"image_size", "1024x1024"}, {"image_steps", 9}}.dump();

    ToolRegistry reg;
    // No confirm callback: default cache-folder generation must not require confirmation.
    MediaToolsOptions o;
    o.enableImageTools = true;
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), "lemon-secret"}; };
    MediaTools::registerAll(reg, o);
    ASSERT_TRUE(reg.hasTool("generate_image"));
    ASSERT_TRUE(reg.hasTool("list_sd_models"));

    json r = reg.executeTool("generate_image", json{{"prompt", "a sunset over mountains"}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(s.lastAuth, "Bearer lemon-secret");
    EXPECT_EQ(s.lastRequest["model"], "Z-Image-Turbo");
    EXPECT_EQ(s.lastRequest["size"], "1024x1024");
    EXPECT_EQ(s.lastRequest["steps"], 9);
    EXPECT_EQ(s.lastRequest["response_format"], "b64_json");

    const std::string saved = r.at("image_path").get<std::string>();
    EXPECT_EQ(r.at("path").get<std::string>(), saved);
    EXPECT_EQ(r.at("file_path").get<std::string>(), saved);
    const fs::path savedPath = fs::u8path(saved);
    EXPECT_TRUE(savedPath.is_absolute());
    EXPECT_EQ(savedPath.parent_path(), fs::canonical(home.path / "cache" / "sd" / "images"));
    ASSERT_TRUE(fs::is_regular_file(savedPath));
    std::ifstream in(savedPath, std::ios::binary);
    std::string bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    ASSERT_GE(bytes.size(), 8u);
    EXPECT_EQ(bytes.substr(0, 4), "\x89PNG");

    // Explicit args override saved config; switching to a different model uses that model's defaults.
    json r2 = reg.executeTool(
        "generate_image",
        json{{"prompt", "a lighthouse"}, {"model", "SDXL-Turbo"}, {"size", "768x768"}, {"steps", 6}, {"seed", 42}});
    ASSERT_EQ(r2["status"], "success") << r2.dump();
    EXPECT_EQ(s.lastRequest["model"], "SDXL-Turbo");
    EXPECT_EQ(s.lastRequest["size"], "768x768");
    EXPECT_EQ(s.lastRequest["steps"], 6);
    EXPECT_EQ(s.lastRequest["seed"], 42);
}

TEST(MediaToolsTest, GenerateImageFailsLoudlyOnMissingModelHttpErrorsBadBase64AndTraversal) {
    ImageMockServer s;
    Dir home;
    ScopedEnvVar envHome("GAIA_HOME", home.path.u8string());
    ScopedEnvVar envCfgDir("GAIA_CONFIG_DIR", "");
    ScopedEnvVar envCfgFile("GAIA_CONFIG_FILE", "");

    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableImageTools = true;
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), "k"}; };
    o.checkPath = [&home](const std::string& p) {
        return p.rfind(home.path.u8string(), 0) == 0 && p.find("..") == std::string::npos
                   ? ""
                   : std::string("Refused: outside allowed folders");
    };
    MediaTools::registerAll(reg, o);

    // Non-downloaded non-legacy model fails loudly before calling /images/generations.
    json missing = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "Flux-2-Klein-4B"}});
    EXPECT_EQ(missing["status"], "error");
    EXPECT_NE(missing["error"].get<std::string>().find("not downloaded"), std::string::npos);
    EXPECT_EQ(s.generateCalls, 0);

    // Path traversal / outside path refused (and requires confirmation when explicit output_path is set).
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    json trav = reg.executeTool("generate_image",
                                json{{"prompt", "cat"}, {"output_path", (home.path / ".." / "escape.png").u8string()}});
    EXPECT_EQ(trav["status"], "error");
    EXPECT_EQ(s.generateCalls, 0);

    // HTTP 404 fails loudly.
    s.generateStatus = 404;
    s.generateBody = R"({"error":{"message":"model not found"}})";
    json notFound = reg.executeTool("generate_image", json{{"prompt", "cat"}});
    EXPECT_EQ(notFound["status"], "error");
    EXPECT_NE(notFound["error"].get<std::string>().find("404"), std::string::npos);

    // HTTP 500 fails loudly.
    s.generateStatus = 500;
    s.generateBody = R"({"error":{"message":"backend crashed"}})";
    json err500 = reg.executeTool("generate_image", json{{"prompt", "cat"}});
    EXPECT_EQ(err500["status"], "error");
    EXPECT_NE(err500["error"].get<std::string>().find("500"), std::string::npos);
    EXPECT_NE(err500["error"].get<std::string>().find("backend crashed"), std::string::npos);

    // Invalid base64 fails loudly and writes nothing.
    s.generateStatus = 200;
    s.generateBody = R"({"data":[{"b64_json":"not*valid*base64"}]})";
    json badB64 = reg.executeTool("generate_image", json{{"prompt", "cat"}});
    EXPECT_EQ(badB64["status"], "error");
    EXPECT_NE(badB64["error"].get<std::string>().find("base64"), std::string::npos);

    // Unreachable endpoint fails loudly.
    ToolRegistry regDown;
    MediaToolsOptions down;
    down.enableImageTools = true;
    down.chatEndpoint = [] { return MediaEndpoint{"http://127.0.0.1:1/api/v1", ""}; };
    MediaTools::registerAll(regDown, down);
    json unreachable = regDown.executeTool("generate_image", json{{"prompt", "cat"}});
    EXPECT_EQ(unreachable["status"], "error");
    EXPECT_NE(unreachable["error"].get<std::string>().find("could not reach Lemonade"), std::string::npos);

    // Malformed config.json fails loudly instead of silently falling back.
    std::ofstream(home.path / "config.json") << "{bad json";
    json badCfg = reg.executeTool("generate_image", json{{"prompt", "cat"}});
    EXPECT_EQ(badCfg["status"], "error");
    EXPECT_NE(badCfg["error"].get<std::string>().find("not valid JSON"), std::string::npos);
}

TEST(MediaToolsTest, ListSdModelsFiltersImageModelsAndReportsSavedDefault) {
    ImageMockServer s;
    Dir home;
    ScopedEnvVar envHome("GAIA_HOME", home.path.u8string());
    ScopedEnvVar envCfgDir("GAIA_CONFIG_DIR", "");
    ScopedEnvVar envCfgFile("GAIA_CONFIG_FILE", "");
    std::ofstream(home.path / "config.json") << json{{"image_model", "Z-Image-Turbo"}}.dump();

    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableImageTools = true;
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), "tok"}; };
    MediaTools::registerAll(reg, o);

    json r = reg.executeTool("list_sd_models", json::object());
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["default_model"], "Z-Image-Turbo");
    std::vector<std::string> names;
    for (const auto& m : r["models"]) names.push_back(m["name"].get<std::string>());
    EXPECT_NE(std::find(names.begin(), names.end(), "SDXL-Turbo"), names.end());
    EXPECT_NE(std::find(names.begin(), names.end(), "Z-Image-Turbo"), names.end());
    EXPECT_EQ(std::find(names.begin(), names.end(), "Flux-2-Klein-4B"), names.end());
    EXPECT_EQ(std::find(names.begin(), names.end(), "Qwen3.6-35B-A3B-GGUF"), names.end());
    EXPECT_EQ(std::find(names.begin(), names.end(), "RealESRGAN-x4plus"), names.end());
}

namespace {

void writePolicy(const fs::path& file, const char* policy) {
    std::ofstream(file, std::ios::trunc) << json{{"network_policy", policy}}.dump();
}

json withCloudImageModel(json models) {
    models["data"].push_back({{"id", "cloud.Flux-Pro"},
                              {"recipe", "cloud"},
                              {"labels", json::array({"image"})},
                              {"downloaded", true}});
    return models;
}

}  // namespace

// Local only stops cloud models only: a cloud image model is refused before any request, a local one still works.
TEST(MediaToolsTest, LocalOnlyRefusesACloudImageModelAndKeepsLocalGeneration) {
    ImageMockServer s;
    s.modelsBody = withCloudImageModel(s.modelsBody);
    Dir home;
    ScopedEnvVar envHome("GAIA_HOME", home.path.u8string());
    ScopedEnvVar envCfgDir("GAIA_CONFIG_DIR", "");
    ScopedEnvVar envCfgFile("GAIA_CONFIG_FILE", "");
    const fs::path policy = home.path / "policy.json";
    writePolicy(policy, "local_ai_only");
    ScopedEnvVar envPolicy("GAIA_POLICY_FILE", policy.u8string());

    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableImageTools = true;
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), ""}; };
    MediaTools::registerAll(reg, o);

    // Named by the model.
    json named = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "cloud.Flux-Pro"}});
    ASSERT_EQ(named["status"], "error") << named.dump();
    EXPECT_NE(named["error"].get<std::string>().find("Local only is on"), std::string::npos) << named.dump();
    EXPECT_NE(named["error"].get<std::string>().find("cloud model"), std::string::npos) << named.dump();
    EXPECT_NE(named["error"].get<std::string>().find("network_policy cloud_allowed"), std::string::npos);

    // Saved as the image model in settings, with no model argument.
    std::ofstream(home.path / "config.json") << json{{"image_model", "cloud.Flux-Pro"}}.dump();
    json saved = reg.executeTool("generate_image", json{{"prompt", "cat"}});
    ASSERT_EQ(saved["status"], "error") << saved.dump();
    EXPECT_NE(saved["error"].get<std::string>().find("Local only is on"), std::string::npos) << saved.dump();

    // A name that differs only by case or a "user." prefix still resolves to the cloud entry.
    json alias = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "user.CLOUD.flux-pro"}});
    ASSERT_EQ(alias["status"], "error") << alias.dump();
    EXPECT_NE(alias["error"].get<std::string>().find("Local only is on"), std::string::npos) << alias.dump();

    // A model Lemonade doesn't list can't be confirmed local, so it is refused too.
    json unknown = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "Mystery-Image"}});
    ASSERT_EQ(unknown["status"], "error") << unknown.dump();
    EXPECT_NE(unknown["error"].get<std::string>().find("Local only is on"), std::string::npos) << unknown.dump();
    EXPECT_EQ(s.generateCalls, 0) << "no refused call may reach /images/generations";

    // Local recipes still generate under Local only.
    json local = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "SDXL-Turbo"}});
    ASSERT_EQ(local["status"], "success") << local.dump();
    json local2 = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "Z-Image-Turbo"}});
    ASSERT_EQ(local2["status"], "success") << local2.dump();
    EXPECT_EQ(s.generateCalls, 2);

    // The model is never offered a cloud image model to pick under Local only.
    json listed = reg.executeTool("list_sd_models", json::object());
    ASSERT_EQ(listed["status"], "success") << listed.dump();
    for (const auto& m : listed["models"]) EXPECT_NE(m["name"], "cloud.Flux-Pro") << listed.dump();
    EXPECT_FALSE(listed["models"].empty());
}

// The policy is read on every call, so switching Local only mid-session applies to the next image.
TEST(MediaToolsTest, LocalOnlyToggledMidSessionAppliesToTheNextCall) {
    ImageMockServer s;
    s.modelsBody = withCloudImageModel(s.modelsBody);
    Dir home;
    ScopedEnvVar envHome("GAIA_HOME", home.path.u8string());
    ScopedEnvVar envCfgDir("GAIA_CONFIG_DIR", "");
    ScopedEnvVar envCfgFile("GAIA_CONFIG_FILE", "");
    const fs::path policy = home.path / "policy.json";
    writePolicy(policy, "cloud_allowed");
    ScopedEnvVar envPolicy("GAIA_POLICY_FILE", policy.u8string());

    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableImageTools = true;
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), ""}; };
    MediaTools::registerAll(reg, o);
    const json cloudCall = {{"prompt", "cat"}, {"model", "cloud.Flux-Pro"}};

    ASSERT_EQ(reg.executeTool("generate_image", cloudCall)["status"], "success");
    EXPECT_EQ(s.generateCalls, 1);

    writePolicy(policy, "local_ai_only");
    json blocked = reg.executeTool("generate_image", cloudCall);
    ASSERT_EQ(blocked["status"], "error") << blocked.dump();
    EXPECT_NE(blocked["error"].get<std::string>().find("Local only is on"), std::string::npos);
    EXPECT_EQ(s.generateCalls, 1);

    // An unreadable policy file fails closed.
    std::ofstream(policy, std::ios::trunc) << "{not json";
    json broken = reg.executeTool("generate_image", cloudCall);
    ASSERT_EQ(broken["status"], "error") << broken.dump();
    EXPECT_EQ(s.generateCalls, 1);

    writePolicy(policy, "cloud_allowed");
    ASSERT_EQ(reg.executeTool("generate_image", cloudCall)["status"], "success");
    EXPECT_EQ(s.generateCalls, 2);
}

// The agent's model server can come from the environment (GAIA_BASE_URL); a cloud server there is refused
// under Local only without a request, while a Lemonade on this PC keeps working.
TEST(MediaToolsTest, LocalOnlyRefusesACloudServerSetThroughTheEnvironment) {
    ImageMockServer s;
    Dir home;
    ScopedEnvVar envHome("GAIA_HOME", home.path.u8string());
    ScopedEnvVar envCfgDir("GAIA_CONFIG_DIR", "");
    ScopedEnvVar envCfgFile("GAIA_CONFIG_FILE", "");
    const fs::path policy = home.path / "policy.json";
    writePolicy(policy, "local_ai_only");
    ScopedEnvVar envPolicy("GAIA_POLICY_FILE", policy.u8string());

    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableImageTools = true;
    o.chatEndpoint = [] {
        const char* url = std::getenv("GAIA_BASE_URL");
        return MediaEndpoint{url ? url : "", ""};
    };
    MediaTools::registerAll(reg, o);

    {
        ScopedEnvVar base("GAIA_BASE_URL", "https://api.fireworks.ai/inference/v1");
        json r = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "SDXL-Turbo"}});
        ASSERT_EQ(r["status"], "error") << r.dump();
        EXPECT_NE(r["error"].get<std::string>().find("Fireworks"), std::string::npos) << r.dump();
    }
    {
        // Not Lemonade and not on this PC: can't be confirmed local.
        ScopedEnvVar base("GAIA_BASE_URL", "http://203.0.113.7:8080/v1");
        json r = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "SDXL-Turbo"}});
        ASSERT_EQ(r["status"], "error") << r.dump();
        EXPECT_NE(r["error"].get<std::string>().find("Local only is on"), std::string::npos) << r.dump();
    }
    EXPECT_EQ(s.generateCalls, 0);
    {
        ScopedEnvVar base("GAIA_BASE_URL", s.url());
        json r = reg.executeTool("generate_image", json{{"prompt", "cat"}, {"model", "SDXL-Turbo"}});
        ASSERT_EQ(r["status"], "success") << r.dump();
    }
    EXPECT_EQ(s.generateCalls, 1);
}

namespace {

// A WAV header and a little silence: what Lemonade sends back for a short clip.
std::string tinyWav() {
    std::string wav = "RIFF";
    wav += std::string("\x24\x00\x00\x00", 4);
    wav += "WAVEfmt ";
    wav += std::string(36, '\0');
    return wav;
}

const char* const kAudioModels =
    R"({"data":[{"id":"ACE-Step-Music","recipe":"acestep","labels":["audio-generation"]},)"
    R"({"id":"ThinkSound-SFX","recipe":"thinksound","labels":["audio-generation"]},)"
    R"({"id":"OpenMOSS-SFX","recipe":"openmoss","labels":["audio-generation"]},)"
    R"({"id":"Gemma-4-E4B-it-GGUF","recipe":"llamacpp","labels":["vision"]}]})";

struct AudioRig {
    bench::MockLlmServer mock;
    Dir d;
    ToolRegistry reg;
    fs::path cache() const { return d.path / "cache"; }
    fs::path user() const { return d.path / "user"; }
    AudioRig() {
        mock.setModelsList(kAudioModels);
        fs::create_directories(user());
        reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
        MediaToolsOptions o;
        o.enableAudioGeneration = true;
        o.chatEndpoint = [this] { return MediaEndpoint{mock.baseUrl() + "/api/v1", ""}; };
        o.audioOutputDir = [this] { return cache().u8string(); };
        o.checkPath = [this](const std::string& p) {
            return p.rfind(user().u8string(), 0) == 0 ? "" : std::string("Refused: outside the folder");
        };
        MediaTools::registerAll(reg, o);
    }
    size_t filesInCache() const {
        std::error_code ec;
        size_t n = 0;
        for (auto it = fs::directory_iterator(cache(), ec); !ec && it != fs::directory_iterator(); ++it) ++n;
        return n;
    }
};

std::string readAll(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

}  // namespace

TEST(MediaToolsTest, AudioToolsAreOnDemandAndTheGeneratorsAsk) {
    AudioRig rig;
    for (const char* name : {"generate_music", "generate_sound_effect", "list_audio_generation_models"}) {
        const ToolInfo* t = rig.reg.findTool(name);
        ASSERT_NE(t, nullptr) << name;
        EXPECT_TRUE(t->onDemand) << name;
    }
    EXPECT_EQ(rig.reg.findTool("generate_music")->policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(rig.reg.findTool("generate_sound_effect")->policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(rig.reg.findTool("list_audio_generation_models")->policy, ToolPolicy::ALLOW);
    ToolRegistry none;
    MediaTools::registerAll(none, MediaToolsOptions{});
    EXPECT_FALSE(none.hasTool("generate_music"));

    const json listed = rig.reg.executeTool("list_audio_generation_models", json::object());
    ASSERT_EQ(listed["status"], "success") << listed.dump();
    ASSERT_EQ(listed["models"].size(), 3u) << "only models labelled audio-generation";
    EXPECT_EQ(listed["models"][0]["name"], "ACE-Step-Music");
    EXPECT_EQ(listed["models"][0]["recipe"], "acestep");
}

TEST(MediaToolsTest, MusicIsSavedAsAWavAndCopiedWhereTheUserAsked) {
    AudioRig rig;
    rig.mock.setAudioGeneration(tinyWav());
    const json r = rig.reg.executeTool(
        "generate_music", {{"prompt", "slow piano"}, {"lyrics", "[verse] la la"}, {"duration", 30}, {"seed", 7},
                           {"save_to", rig.user().u8string()}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    const fs::path kept = fs::u8path(r["audio_path"].get<std::string>());
    EXPECT_EQ(kept.parent_path(), rig.cache());
    EXPECT_EQ(kept.extension(), ".wav");
    EXPECT_EQ(readAll(kept), tinyWav());
    const fs::path copy = fs::u8path(r["saved_to"].get<std::string>());
    EXPECT_EQ(copy.parent_path(), fs::weakly_canonical(rig.user()));
    EXPECT_EQ(readAll(copy), tinyWav());
    EXPECT_EQ(rig.filesInCache(), 1u) << "no .part file is left behind";
    EXPECT_EQ(r["type"], "music");
    EXPECT_EQ(r["duration_requested"], 30);

    const json sent = json::parse(rig.mock.audioGenerationBodies().at(0));
    EXPECT_EQ(sent["model"], "ACE-Step-Music");
    EXPECT_EQ(sent["response_format"], "wav");
    EXPECT_EQ(sent["lyrics"], "[verse] la la");
    EXPECT_EQ(sent["seed"], 7);
    EXPECT_FALSE(sent.contains("cfg"));

    // A named file that already exists is never replaced.
    const json again = rig.reg.executeTool("generate_music", {{"prompt", "x"}, {"save_to", copy.u8string()}});
    EXPECT_EQ(again["status"], "error");
    EXPECT_NE(again["error"].get<std::string>().find("already exists"), std::string::npos) << again.dump();
}

TEST(MediaToolsTest, EachGeneratorTakesOnlyTheModelsAndSettingsItsEngineUnderstands) {
    AudioRig rig;
    rig.mock.setAudioGeneration(tinyWav());
    const auto errorOf = [&](const char* tool, const json& args) {
        const json r = rig.reg.executeTool(tool, args);
        EXPECT_EQ(r["status"], "error") << r.dump();
        return r.value("error", "");
    };
    EXPECT_EQ(errorOf("generate_music", {{"prompt", "x"}, {"model", "ThinkSound-SFX"}}), "Music requires an ACE-Step model.");
    EXPECT_EQ(errorOf("generate_sound_effect", {{"prompt", "x"}, {"model", "ACE-Step-Music"}}),
              "SFX requires a ThinkSound or OpenMOSS model.");
    EXPECT_EQ(errorOf("generate_sound_effect", {{"prompt", "x"}, {"model", "OpenMOSS-SFX"}, {"cfg", 3.5}}),
              "CFG is only supported by ThinkSound.");
    EXPECT_NE(errorOf("generate_music", {{"prompt", "x"}, {"model", "Not-Downloaded"}}).find("list_audio_generation_models"),
              std::string::npos);
    EXPECT_EQ(errorOf("generate_music", {{"prompt", "  "}}), "A nonempty prompt is required.");
    EXPECT_EQ(errorOf("generate_music", {{"prompt", "x"}, {"duration", -1}}), "Duration must be positive.");
    EXPECT_EQ(errorOf("generate_music", {{"prompt", "x"}, {"steps", 0}}), "Steps must be positive.");
    EXPECT_EQ(errorOf("generate_music", {{"prompt", "x"}, {"save_to", "relative/song.wav"}}).rfind("save_to must be an absolute path", 0), 0u);
    EXPECT_EQ(errorOf("generate_music", {{"prompt", "x"}, {"save_to", (rig.d.path / "elsewhere").u8string()}}),
              "Refused: outside the folder");
    EXPECT_TRUE(rig.mock.audioGenerationBodies().empty()) << "nothing was sent for a call that was refused";

    const json sfx = rig.reg.executeTool("generate_sound_effect", {{"prompt", "door creak"}, {"cfg", 3.5}});
    ASSERT_EQ(sfx["status"], "success") << sfx.dump();
    EXPECT_EQ(json::parse(rig.mock.audioGenerationBodies().at(0))["cfg"], 3.5);
}

TEST(MediaToolsTest, AReplyThatIsNotAWavIsAnErrorAndLeavesNoFile) {
    AudioRig rig;
    rig.mock.setAudioGeneration(R"({"status":"queued"})", "application/json");
    const json asJson = rig.reg.executeTool("generate_music", {{"prompt", "x"}});
    EXPECT_EQ(asJson["status"], "error");
    EXPECT_EQ(asJson["error"], "Expected WAV audio but received a JSON response from Lemonade.");
    rig.mock.setAudioGeneration("RIFF", "audio/wav");
    EXPECT_EQ(rig.reg.executeTool("generate_music", {{"prompt", "x"}})["error"], "Lemonade returned invalid WAV data.");
    rig.mock.setAudioGeneration(R"({"error":{"message":"model failed to load"}})", "application/json", 500);
    const json failed = rig.reg.executeTool("generate_music", {{"prompt", "x"}});
    EXPECT_NE(failed["error"].get<std::string>().find("model failed to load"), std::string::npos) << failed.dump();
    EXPECT_EQ(rig.filesInCache(), 0u);
}

TEST(MediaToolsTest, OnlyAWavHeaderLooksLikeAWav) {
    EXPECT_TRUE(MediaTools::looksLikeWav(tinyWav().substr(0, 12), 44));
    EXPECT_TRUE(MediaTools::looksLikeWav("RF64\0\0\0\0WAVE", 100) == false);  // 12 bytes needed; this literal stops at the NUL
    EXPECT_TRUE(MediaTools::looksLikeWav(std::string("RF64\0\0\0\0WAVE", 12), 100));
    EXPECT_FALSE(MediaTools::looksLikeWav(tinyWav().substr(0, 12), 43));
    EXPECT_FALSE(MediaTools::looksLikeWav(std::string("RIFF\0\0\0\0AVI ", 12), 1000));
}

namespace {

const char* const kSpeechModels =
    R"({"data":[{"id":"kokoro-v1","recipe":"kokoro","labels":["tts"],"downloaded":true}]})";

// 16-bit PCM silence long enough for the words in `text` (a word a third of a second at 24 kHz).
std::pair<std::string, std::string> pcmFor(const nlohmann::json& req) {
    size_t words = 0;
    std::istringstream in(req.value("input", ""));
    for (std::string w; in >> w;) ++words;
    return {std::string(words * 16000, '\0'), "audio/l16;rate=22050"};
}

struct SpeechRig {
    bench::MockLlmServer mock;
    Dir d;
    testsupport::EnvGuard home{"GAIA_HOME"}, configDir{"GAIA_CONFIG_DIR"}, configFile{"GAIA_CONFIG_FILE"};
    ToolRegistry reg;
    fs::path cache() const { return d.path / "cache"; }
    fs::path user() const { return d.path / "user"; }
    SpeechRig() {
        testsupport::setEnv("GAIA_HOME", (d.path / "home").u8string());
        testsupport::unsetEnv("GAIA_CONFIG_DIR");
        testsupport::unsetEnv("GAIA_CONFIG_FILE");
        fs::create_directories(d.path / "home");
        mock.setModelsList(kSpeechModels);
        mock.setSpeech(pcmFor);
        fs::create_directories(user());
        MediaToolsOptions o;
        o.enableSpeech = true;
        o.chatEndpoint = [this] { return MediaEndpoint{mock.baseUrl() + "/api/v1", ""}; };
        o.audioOutputDir = [this] { return cache().u8string(); };
        o.checkPath = [this](const std::string& p) {
            return p.rfind(user().u8string(), 0) == 0 ? "" : std::string("Refused: outside the folder");
        };
        MediaTools::registerAll(reg, o);
    }
};

}  // namespace

#if defined(_WIN32) || defined(__linux__)

TEST(MediaToolsTest, TextToSpeechJoinsEveryPieceIntoOneWav) {
    SpeechRig rig;
    const ToolInfo* t = rig.reg.findTool("text_to_speech");
    ASSERT_NE(t, nullptr);
    EXPECT_TRUE(t->onDemand);
    EXPECT_EQ(t->policy, ToolPolicy::ALLOW);

    std::string text;
    for (int i = 0; i < 200; ++i) text += "This sentence has five words. ";
    const json r = rig.reg.executeTool("text_to_speech", {{"text", text}, {"voice", "bm_george"}, {"speed", 1.25}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_GT(r["chunks"].get<int>(), 1);
    const std::string wav = readAll(fs::u8path(r["audio_path"].get<std::string>()));
    ASSERT_GT(wav.size(), 44u);
    EXPECT_EQ(wav.substr(0, 4), "RIFF");
    EXPECT_EQ(wav.size() - 44, 1000u * 16000u) << "every piece's audio is in the one file";
    const auto u32 = [&wav](size_t at) {
        uint32_t v = 0;
        for (int i = 3; i >= 0; --i) v = (v << 8) | static_cast<unsigned char>(wav[at + static_cast<size_t>(i)]);
        return v;
    };
    EXPECT_EQ(u32(4), 36u + 1000u * 16000u) << "the header was rewritten with the real length";
    EXPECT_EQ(u32(24), 22050u) << "and Lemonade's sample rate";
    EXPECT_EQ(u32(40), 1000u * 16000u);
    EXPECT_NEAR(r["duration_seconds"].get<double>(), 1000.0 * 16000 / 2 / 22050, 0.01);
    const json sent = json::parse(rig.mock.speechBodies().at(0));
    EXPECT_EQ(sent["model"], "kokoro-v1");
    EXPECT_EQ(sent["voice"], "bm_george");
    EXPECT_EQ(sent["speed"], 1.25);
    EXPECT_EQ(sent["response_format"], "pcm");
    EXPECT_FALSE(r.contains("saved_to"));
}

TEST(MediaToolsTest, TextToSpeechCopiesAnMp3WhereTheUserAskedAndNeverReplacesAFile) {
    SpeechRig rig;
    std::string frame(417, '\0');
    frame[0] = static_cast<char>(0xFF), frame[1] = static_cast<char>(0xFB), frame[2] = static_cast<char>(0x90);
    rig.mock.setSpeech([&frame](const nlohmann::json&) { return std::make_pair(frame + frame, std::string("audio/mpeg")); });
    const std::string to = (rig.user() / "note.mp3").u8string();
    const json r = rig.reg.executeTool("text_to_speech", {{"text", "Hello there."}, {"output_path", to}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["format"], "mp3");
    EXPECT_EQ(readAll(fs::u8path(r["saved_to"].get<std::string>())), frame + frame);
    EXPECT_EQ(json::parse(rig.mock.speechBodies().at(0))["response_format"], "mp3");

    const json again = rig.reg.executeTool("text_to_speech", {{"text", "Hello again."}, {"output_path", to}});
    EXPECT_EQ(again["status"], "error");
    EXPECT_NE(again["error"].get<std::string>().find("already exists"), std::string::npos) << again.dump();
    EXPECT_EQ(rig.reg.executeTool("text_to_speech", {{"text", "x"}, {"output_path", (rig.user() / "a.ogg").u8string()}})["error"],
              "output_path must end in .wav or .mp3 for local speech output.");
    EXPECT_EQ(rig.reg.executeTool("text_to_speech", {{"text", "x"}, {"output_path", (rig.d.path / "b.wav").u8string()}})["error"],
              "Refused: outside the folder");
}

TEST(MediaToolsTest, TextToSpeechRefusesWhatItCannotSayWhole) {
    SpeechRig rig;
    const auto errorOf = [&](const json& args) {
        const json r = rig.reg.executeTool("text_to_speech", args);
        EXPECT_EQ(r["status"], "error") << r.dump();
        return r.value("error", "");
    };
    EXPECT_EQ(errorOf({{"text", "  "}}), "text to speak must not be empty.");
    EXPECT_EQ(errorOf({{"text", "x"}, {"voice", "robot"}}).rfind("Unknown Kokoro voice 'robot'", 0), 0u);
    EXPECT_EQ(errorOf({{"text", "x"}, {"speed", 3}}).rfind("speed must be between 0.5 and 2", 0), 0u);
    EXPECT_TRUE(rig.mock.speechBodies().empty());

    // A runtime that answers with a blip of audio is caught, and leaves no file.
    rig.mock.setSpeech([](const nlohmann::json&) { return std::make_pair(std::string(480, '\0'), std::string("audio/l16;rate=24000")); });
    EXPECT_NE(errorOf({{"text", "one two three four five six seven eight nine ten eleven twelve"}}).find("cut off"),
              std::string::npos);
    rig.mock.setSpeech([](const nlohmann::json&) { return std::make_pair(std::string("{}"), std::string("application/json")); });
    EXPECT_NE(errorOf({{"text", "Hello."}}).find("expected 'audio/l16;rate=<hz>'"), std::string::npos);
    std::error_code ec;
    EXPECT_TRUE(!fs::exists(rig.cache(), ec) || fs::is_empty(rig.cache(), ec));

    // A voice that isn't downloaded is never downloaded mid-chat.
    rig.mock.setModelsList(R"({"data":[{"id":"kokoro-v1","labels":["tts"],"downloaded":false}]})");
    EXPECT_NE(errorOf({{"text", "Hello."}}).find("is not downloaded"), std::string::npos);
}

TEST(MediaToolsTest, TextToSpeechUsesTheSavedReadAloudVoiceAndRefusesABrokenSetting) {
    SpeechRig rig;
    const fs::path config = rig.d.path / "home" / "config.json";
    std::ofstream(config) << R"({"read_aloud_voice": "bf_emma", "read_aloud_speed": 150})";
    const json r = rig.reg.executeTool("text_to_speech", {{"text", "Hello."}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    const json sent = json::parse(rig.mock.speechBodies().at(0));
    EXPECT_EQ(sent["voice"], "bf_emma");
    EXPECT_EQ(sent["speed"], 1.5);

    std::ofstream(config) << R"({"read_aloud_speed": 125.5})";
    const json bad = rig.reg.executeTool("text_to_speech", {{"text", "Hello."}});
    EXPECT_EQ(bad["status"], "error");
    EXPECT_NE(bad["error"].get<std::string>().find("read_aloud_speed"), std::string::npos) << bad.dump();
}

TEST(MediaToolsTest, AFileSavedAtTheTargetWhileSpeechIsMadeIsKept) {
    SpeechRig rig;
    const fs::path to = rig.user() / "note.wav";
    rig.mock.setSpeech([&to](const nlohmann::json& req) {
        std::ofstream(to, std::ios::binary) << "the user's own recording";
        return pcmFor(req);
    });
    const json r = rig.reg.executeTool("text_to_speech", {{"text", "Hello there."}, {"output_path", to.u8string()}});
    EXPECT_EQ(r["status"], "error") << r.dump();
    EXPECT_NE(r.value("error", "").find("appeared while the audio was generating; it was kept"), std::string::npos)
        << r.dump();
    EXPECT_EQ(readAll(to), "the user's own recording");
    EXPECT_TRUE(fs::exists(fs::u8path(r.value("kept_at", ""))));
}

namespace {

struct DictationRig : SpeechRig {
    std::vector<std::string> prompts;
    std::function<std::string(const std::string&)> reply = [](const std::string&) { return std::string(); };
    bool stop = false;
    std::vector<std::string> said;
    DictationRig() {
        reg = ToolRegistry();
        MediaToolsOptions o;
        o.enableSpeech = true;
        o.enableDictation = true;
        o.chatEndpoint = [this] { return MediaEndpoint{mock.baseUrl() + "/api/v1", ""}; };
        o.audioOutputDir = [this] { return cache().u8string(); };
        o.checkPath = [this](const std::string& p) {
            return p.rfind(user().u8string(), 0) == 0 ? "" : std::string("Refused: outside the folder");
        };
        o.checkRead = o.checkPath;
        o.askModel = [this](const std::string&, const std::string& prompt, int) {
            prompts.push_back(prompt);
            return MediaToolsOptions::ModelReply{reply(prompt), false};
        };
        o.cancelled = [this] { return stop; };
        o.progress = [this](const std::string& line) { said.push_back(line); };
        MediaTools::registerAll(reg, o);
    }
    std::string write(const std::string& name, const std::string& text) {
        const fs::path p = user() / name;
        std::ofstream(p, std::ios::binary) << text;
        return p.u8string();
    }
};

}  // namespace

TEST(MediaToolsTest, DictationReadsProseAsWrittenWithoutAskingTheModel) {
    DictationRig rig;
    const std::string doc = rig.write("memo.txt", "Quarterly Review\n\nThe team shipped the new build on time. Growth was 3.5 percent.\n");
    const json r = rig.reg.executeTool("dictate_document", {{"file_path", doc}, {"audio_format", "wav"}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["form"], "as_written");
    EXPECT_EQ(r["form_reason"], "read as written; nothing in it needed rewording for the ear");
    EXPECT_TRUE(rig.prompts.empty());
    const json sent = json::parse(rig.mock.speechBodies().at(0));
    EXPECT_EQ(sent["input"], "Quarterly Review. The team shipped the new build on time. Growth was 3 point 5 percent.");
    EXPECT_TRUE(fs::exists(fs::u8path(r["audio_path"].get<std::string>())));
    EXPECT_FALSE(r.contains("script_path"));
    EXPECT_FALSE(rig.said.empty());
}

TEST(MediaToolsTest, DictationRewritesATableForListeningAndSavesTheScriptBesideTheAudio) {
    DictationRig rig;
    const std::string doc =
        rig.write("sales.md", "# Sales\n\nRegion | Q1 | Q2 | Q3\nNorth | 120 | 130 | 145\nSouth | 98 | 101 | 110\n");
    rig.reply = [](const std::string&) {
        return std::string("## Sales\n\nNorth sold 120, 130 and 145. South sold 98, 101 and 110.");
    };
    const json r = rig.reg.executeTool("dictate_document",
                                       {{"file_path", doc}, {"output_path", rig.user().u8string() + "/"}, {"audio_format", "wav"}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["form"], "listening");
    EXPECT_EQ(r["form_reason"], "rewritten for listening because it has tables");
    ASSERT_EQ(rig.prompts.size(), 1u);
    EXPECT_NE(rig.prompts[0].find("This is the whole document, \"sales\"."), std::string::npos);
    EXPECT_EQ(fs::u8path(r["saved_to"].get<std::string>()), fs::weakly_canonical(rig.user()) / "sales.wav");
    EXPECT_EQ(fs::u8path(r["script_path"].get<std::string>()), fs::weakly_canonical(rig.user()) / "sales.script.md");
    EXPECT_NE(readAll(fs::u8path(r["script_path"].get<std::string>())).find("North sold 120"), std::string::npos);
    EXPECT_EQ(json::parse(rig.mock.speechBodies().at(0))["input"],
              "Sales. North sold 120, 130 and 145. South sold 98, 101 and 110.");
}

TEST(MediaToolsTest, DictationTreatsUnicodeSpacesAsGaiapyDoesAndNamesAnAttachmentForItsOriginal) {
    DictationRig rig;
    const fs::path uploads = rig.user() / "chat" / "uploads";
    fs::create_directories(uploads);
    const fs::path doc = uploads / "0123456789ab_memo.txt";
    std::ofstream(doc, std::ios::binary) << "Introduction\n\xC2\xA0\nThis paper studies the plan.\nPage\xC2\xA0" "3 of 10";
    const json r = rig.reg.executeTool("dictate_document", {{"file_path", doc.u8string()}, {"audio_format", "wav"},
                                                            {"output_path", rig.user().u8string() + "/"}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["document"], "memo.txt");
    EXPECT_EQ(fs::u8path(r["saved_to"].get<std::string>()).filename(), "memo.wav");
    EXPECT_EQ(json::parse(rig.mock.speechBodies().at(0))["input"], "Introduction. This paper studies the plan.");
}

TEST(MediaToolsTest, DictationRefusesWhatItCannotDoAndStopsWhenAsked) {
    DictationRig rig;
    const auto errorOf = [&](const json& args) {
        const json r = rig.reg.executeTool("dictate_document", args);
        EXPECT_EQ(r["status"], "error") << r.dump();
        return r.value("error", "");
    };
    EXPECT_EQ(errorOf({{"file_path", ""}}), "file_path names no document.");
    EXPECT_EQ(errorOf({{"file_path", (rig.d.path / "secret.txt").u8string()}}), "Refused: outside the folder");
    EXPECT_NE(errorOf({{"file_path", rig.write("song.mp4", "x")}}).find("is not a document GAIA can dictate"), std::string::npos);
    EXPECT_EQ(errorOf({{"file_path", rig.write("empty.txt", "  \n")}}), "empty.txt has no text to dictate.");
    const std::string memo = rig.write("memo.txt", "Plain words here.");
    EXPECT_EQ(errorOf({{"file_path", memo}, {"output_path", (rig.user() / "memo.ogg").u8string()}}),
              "output_path must be a folder or a file ending in .mp3 or .wav; got 'memo.ogg'.");
    EXPECT_EQ(errorOf({{"file_path", memo}, {"form", "summary"}}),
              "form must be one of auto, as_written, listening; got 'summary'.");
    EXPECT_EQ(errorOf({{"file_path", memo}, {"pages", "2"}}).rfind("memo.txt has no page numbers", 0), 0u);
    // A rewrite that invents a figure records nothing.
    rig.reply = [](const std::string&) { return std::string("North sold 999."); };
    EXPECT_NE(errorOf({{"file_path", rig.write("t.txt", "North | 120 | 130 | 145\nSouth | 98 | 101 | 110")}}).find("999"),
              std::string::npos);
    EXPECT_TRUE(rig.mock.speechBodies().empty());

    rig.stop = true;
    const json stopped = rig.reg.executeTool("dictate_document", {{"file_path", memo}});
    EXPECT_EQ(stopped["status"], "cancelled") << stopped.dump();
    std::error_code ec;
    EXPECT_TRUE(!fs::exists(rig.cache(), ec) || fs::is_empty(rig.cache(), ec)) << "no audio is left behind";
}

#endif

TEST(MediaToolsTest, ExportTranscriptWritesSubtitlesBesideTheTranscript) {
    Dir d;
    testsupport::EnvGuard home{"GAIA_HOME"};
    testsupport::setEnv("GAIA_HOME", d.path.u8string());
    const fs::path folder = d.path / "work";
    fs::create_directories(folder);
    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableTranscripts = true;
    o.checkPath = [folder](const std::string& p) {
        return p.rfind(folder.u8string(), 0) == 0 ? "" : std::string("Refused: outside the folder");
    };
    o.checkRead = o.checkPath;
    MediaTools::registerAll(reg, o);
    const fs::path transcript = folder / "talk.transcript.md";
    std::ofstream(transcript) << "text";
    std::ofstream(transcript.u8string() + ".timing.json")
        << R"({"segments":[{"start":0,"end":1.5,"text":"Hi.","speaker":"Ana"},{"start":1.5,"end":3,"text":"Hello.","speaker":"Ben"}]})";

    const json srt = reg.executeTool("export_transcript", {{"transcript_path", transcript.u8string()}});
    ASSERT_EQ(srt["status"], "success") << srt.dump();
    EXPECT_EQ(fs::u8path(srt["export_path"].get<std::string>()), folder / "talk.srt");
    EXPECT_EQ(srt["cues"], 2);
    EXPECT_EQ(readAll(folder / "talk.srt"), "1\n00:00:00,000 --> 00:00:01,500\nAna: Hi.\n\n2\n00:00:01,500 --> 00:00:03,000\nBen: Hello.\n");
    const json txt = reg.executeTool("export_transcript", {{"transcript_path", transcript.u8string()}, {"format", ".TXT"}});
    ASSERT_EQ(txt["status"], "success") << txt.dump();
    EXPECT_EQ(readAll(folder / "talk.timestamped.txt"), "[00:00] Ana: Hi.\n[00:01] Ben: Hello.\n");

    EXPECT_EQ(reg.executeTool("export_transcript", {{"transcript_path", transcript.u8string()}, {"format", "docx"}})["error"],
              "Unknown format 'docx'. Use one of: srt, vtt, txt.");
    EXPECT_EQ(reg.executeTool("export_transcript", {{"transcript_path", transcript.u8string()},
                                                    {"output_path", (d.path / "out.srt").u8string()}})["error"],
              "Refused: outside the folder");
    const json missing = reg.executeTool("export_transcript", {{"transcript_path", (folder / "nope.txt").u8string()}});
    EXPECT_EQ(missing["error"].get<std::string>().rfind("No transcript at ", 0), 0u) << missing.dump();
    const fs::path bare = folder / "bare.txt";
    std::ofstream(bare) << "text";
    EXPECT_NE(reg.executeTool("export_transcript", {{"transcript_path", bare.u8string()}})["error"].get<std::string>().find(
                  "No segment timings found next to"),
              std::string::npos);
}

TEST(MediaToolsTest, RefineTranscriptNamesSpeakersWritesTimingsAndIndexesTheResult) {
    Dir d;
    testsupport::EnvGuard home{"GAIA_HOME"};
    testsupport::setEnv("GAIA_HOME", (d.path / "home").u8string());
    const fs::path transcripts = d.path / "home" / "transcripts";
    fs::create_directories(transcripts);
    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableTranscripts = true;
    o.checkPath = [](const std::string&) { return std::string("Refused: outside the folder"); };
    o.checkRead = o.checkPath;
    std::vector<std::string> prompts, indexed;
    std::vector<MediaToolsOptions::ModelReply> replies = {{"", true}, {"1: Priya\n2: Sam", false},
                                                          {"1: Sam\n2: Priya\n3: Sam", false}, {"", false}};
    o.askModel = [&](const std::string&, const std::string& prompt, int maxTokens) {
        EXPECT_EQ(maxTokens, gaia::transcript::kRefineMaxTokens);
        prompts.push_back(prompt);
        const auto r = replies.front();
        replies.erase(replies.begin());
        return r;
    };
    o.indexDocument = [&](const std::string& p) {
        indexed.push_back(p);
        return std::string();
    };
    MediaTools::registerAll(reg, o);
    // Five turns split on pauses: a reasoning reply that runs out of room halves the batch.
    const fs::path raw = transcripts / "talk.txt";
    std::ofstream(raw) << "text";
    json segs = json::array();
    for (int i = 0; i < 5; ++i) segs.push_back({{"start", i * 10.0}, {"end", i * 10.0 + 2}, {"text", "Turn " + std::to_string(i + 1) + "."}});
    std::ofstream(raw.u8string() + ".timing.json") << json{{"duration", 50}, {"segments", segs}}.dump();

    const json r = reg.executeTool("refine_transcript", {{"transcript_path", raw.u8string()}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(prompts.size(), 3u) << "one call, then the two halves; three labels can't be merged";
    EXPECT_EQ(r["speakers"], json({"Priya", "Sam"}));
    EXPECT_EQ(r["indexed"], true);
    const fs::path refined = transcripts / "talk.transcript.md";
    EXPECT_EQ(fs::u8path(r["refined_path"].get<std::string>()), refined);
    EXPECT_EQ(indexed, std::vector<std::string>{refined.u8string()});
    const std::string doc = readAll(refined);
    EXPECT_NE(doc.find("[00:00] Priya: Turn 1.\n\n[00:10] Sam: Turn 2. Turn 3.\n\n[00:30] Priya: Turn 4."), std::string::npos) << doc;
    const json timings = json::parse(readAll(fs::u8path(refined.u8string() + ".timing.json")));
    EXPECT_EQ(timings["segments"][3]["speaker"], "Priya");
    EXPECT_EQ(timings["duration"], 50);
    // Then subtitles off the refined file carry the names, from GAIA's own folder.
    const json srt = reg.executeTool("export_transcript", {{"transcript_path", refined.u8string()}});
    ASSERT_EQ(srt["status"], "success") << srt.dump();
    EXPECT_NE(readAll(transcripts / "talk.srt").find("Priya: Turn 1."), std::string::npos);

    // A model that answers nothing leaves the raw transcript as it was, and says so.
    replies = {{"", false}};
    const json failed = reg.executeTool("refine_transcript", {{"transcript_path", raw.u8string()},
                                                             {"output_path", (transcripts / "again.md").u8string()}});
    EXPECT_EQ(failed["status"], "error");
    EXPECT_EQ(failed["error"].get<std::string>().rfind("Speaker identification failed:", 0), 0u) << failed.dump();
    EXPECT_FALSE(fs::exists(transcripts / "again.md"));
    // Outside GAIA's transcript folder the folder checks apply.
    EXPECT_EQ(reg.executeTool("refine_transcript", {{"transcript_path", (d.path / "x.txt").u8string()}})["error"],
              "Refused: outside the folder");
}

TEST(MediaToolsTest, AnalyzeTranscriptSavesAReportAndSaysWhenSectionsCanOnlyEndAtPauses) {
    Dir d;
    testsupport::EnvGuard home{"GAIA_HOME"};
    testsupport::setEnv("GAIA_HOME", (d.path / "home").u8string());
    const fs::path transcripts = d.path / "home" / "transcripts";
    fs::create_directories(transcripts);
    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableTranscripts = true;
    o.checkPath = [](const std::string&) { return std::string("Refused: outside the folder"); };
    o.checkRead = o.checkPath;
    bool stop = false;
    o.cancelled = [&stop] { return stop; };
    o.embed = [](const std::vector<std::string>&) -> std::vector<std::vector<float>> {
        throw EmbedderMissing("the embedding model nomic is not downloaded");
    };
    o.askModel = [](const std::string&, const std::string& prompt, int maxTokens) {
        EXPECT_EQ(maxTokens, gaia::transcript::kAnalyzeMaxTokens);
        if (prompt.rfind("You are reading", 0) == 0) {
            return MediaToolsOptions::ModelReply{
                R"({"items": [{"title": "Pesto", "start": "00:05", "end": "00:10", "fields": {"ingredients": "basil"}}], "summary": "A class."})",
                false};
        }
        return MediaToolsOptions::ModelReply{"A cooking class.", false};
    };
    MediaTools::registerAll(reg, o);
    const fs::path t = transcripts / "class.transcript.md";
    std::ofstream(t) << "text";
    json segs = json::array();
    for (int i = 0; i < 6; ++i) segs.push_back({{"start", i * 5.0}, {"end", i * 5.0 + 4}, {"text", "Line " + std::to_string(i) + "."}});
    std::ofstream(t.u8string() + ".timing.json") << json{{"segments", segs}}.dump();

    EXPECT_EQ(reg.executeTool("analyze_transcript", {{"transcript_path", t.u8string()}, {"request", " "}})["error"],
              "Say what to find in the recording, in `request`.");
    stop = true;
    EXPECT_EQ(reg.executeTool("analyze_transcript", {{"transcript_path", t.u8string()}, {"request", "every recipe"}})["status"],
              "cancelled");
    stop = false;
    const json r = reg.executeTool("analyze_transcript", {{"transcript_path", t.u8string()},
                                                        {"request", "every recipe"},
                                                        {"fields", {"ingredients"}}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(fs::u8path(r["analysis_path"].get<std::string>()), transcripts / "class.analysis.md");
    EXPECT_EQ(r["item_count"], 1);
    EXPECT_EQ(r["overview"], "A cooking class.");
    EXPECT_EQ(r["sections_end_at_pauses"],
              "Sections end at pauses and sentence ends, not topic changes: the embedding model nomic is not downloaded.");
    const std::string report = readAll(transcripts / "class.analysis.md");
    EXPECT_NE(report.find("1. **Pesto** (00:05 → 00:14)\n   - **ingredients:** basil"), std::string::npos) << report;
    EXPECT_FALSE(fs::exists(transcripts / "class.analysis.md.progress.json"));
}

TEST(MediaToolsTest, AnalyzeTranscriptStopsWhenTheEmbedderFailsAndRefusesFieldsThatAreNotNames) {
    Dir d;
    testsupport::EnvGuard home{"GAIA_HOME"};
    testsupport::setEnv("GAIA_HOME", (d.path / "home").u8string());
    const fs::path transcripts = d.path / "home" / "transcripts";
    fs::create_directories(transcripts);
    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableTranscripts = true;
    o.checkPath = [](const std::string&) { return std::string("Refused"); };
    o.checkRead = o.checkPath;
    bool down = true;
    o.embed = [&down](const std::vector<std::string>& texts) -> std::vector<std::vector<float>> {
        if (down) throw std::runtime_error("connection refused");
        return std::vector<std::vector<float>>(texts.size(), std::vector<float>{1, 0});
    };
    std::string firstPrompt;
    o.askModel = [&firstPrompt](const std::string&, const std::string& prompt, int) {
        if (prompt.rfind("You are reading", 0) == 0) {
            if (firstPrompt.empty()) firstPrompt = prompt;
            return MediaToolsOptions::ModelReply{R"({"items": [], "summary": "s"})", false};
        }
        return MediaToolsOptions::ModelReply{"Overview.", false};
    };
    MediaTools::registerAll(reg, o);
    const fs::path t = transcripts / "talk.txt";
    std::ofstream(t) << "text";
    std::ofstream(t.u8string() + ".timing.json") << R"({"segments": [{"start": 0, "end": 2, "text": "Hi."}]})";
    const json failed = reg.executeTool("analyze_transcript", {{"transcript_path", t.u8string()}, {"request", "topics"}});
    EXPECT_EQ(failed["status"], "error");
    EXPECT_NE(failed["error"].get<std::string>().find("connection refused"), std::string::npos) << failed.dump();
    EXPECT_EQ(reg.executeTool("analyze_transcript",
                              {{"transcript_path", t.u8string()}, {"request", "topics"}, {"fields", {"a", 1}}})["status"],
              "error");
    down = false;
    const json r = reg.executeTool("analyze_transcript",
                                   {{"transcript_path", t.u8string()}, {"request", "topics"}, {"fields", {"speaker"}}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_FALSE(r.contains("sections_end_at_pauses"));
    EXPECT_NE(firstPrompt.find(R"({"speaker": "..."})"), std::string::npos);
}

namespace {

// Lemonade's speech side: a catalog, a pull, a load and verbose_json transcription.
struct SpeechServer {
    httplib::Server srv;
    std::thread t;
    int port = 0;
    std::atomic<int> transcriptions{0}, pulls{0}, loads{0};
    std::atomic<bool> downloaded{false}, noWords{false};
    std::string lastFormat, lastModel;
    SpeechServer() {
        srv.Get("/api/v1/models", [this](const httplib::Request&, httplib::Response& res) {
            const json data = {{{"id", "Whisper-Large-v3-Turbo"}, {"labels", {"audio", "transcription"}},
                                {"downloaded", downloaded.load()}, {"recipe", "whispercpp"}},
                               {{"id", "Whisper-Base"}, {"labels", {"transcription"}}, {"downloaded", true}, {"recipe", "whispercpp"}},
                               {{"id", "Gemma-4-E4B-it-GGUF"}, {"labels", {"vision"}}, {"downloaded", true}, {"recipe", "llamacpp"}}};
            res.set_content(json{{"data", data}}.dump(), "application/json");
        });
        srv.Post("/api/v1/pull", [this](const httplib::Request&, httplib::Response& res) {
            ++pulls;
            downloaded = true;
            res.set_content("event: progress\ndata: {\"bytes_downloaded\": 50, \"bytes_total\": 100}\n\n"
                            "event: complete\ndata: {\"model_name\": \"Whisper-Large-v3-Turbo\"}\n\n",
                            "text/event-stream");
        });
        srv.Get("/api/v1/health", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(R"({"status": "ok", "all_models_loaded": []})", "application/json");
        });
        srv.Post("/api/v1/load", [this](const httplib::Request&, httplib::Response& res) {
            ++loads;
            res.set_content(R"({"status": "success"})", "application/json");
        });
        srv.Post("/api/v1/audio/transcriptions", [this](const httplib::Request& req, httplib::Response& res) {
            ++transcriptions;
            lastFormat = req.form.get_field("response_format");
            lastModel = req.form.get_field("model");
            if (noWords) {
                res.set_content(R"({"language": "english", "duration": 3.0, "text": "unused",
                    "segments": [{"start": 0.0, "end": 3.0, "text": " Words without confidence.", "words": []}]})",
                                "application/json");
                return;
            }
            res.set_content(R"({"language": "english", "duration": 3.0, "text": "unused",
                "segments": [{"start": 0.0, "end": 1.5, "text": " Welcome to the sync.",
                              "words": [{"word": " Welcome", "start": 0, "end": 0.5, "probability": 0.95},
                                        {"word": " to", "start": 0.5, "end": 0.7, "probability": 0.2},
                                        {"word": " the", "start": 0.7, "end": 0.9, "probability": 0.9},
                                        {"word": " sync.", "start": 0.9, "end": 1.5, "probability": 0.9}]},
                             {"start": 1.6, "end": 3.0, "text": " Let's start with the budget, please, now.", "words": []}]})",
                            "application/json");
        });
        port = srv.bind_to_any_port("127.0.0.1");
        t = std::thread([this] { srv.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(srv));
    }
    ~SpeechServer() {
        srv.stop();
        t.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port) + "/api/v1"; }
};

// A stand-in ffmpeg that copies GAIA_TEST_WAV to its last argument, and an ffprobe that reports 3 s.
void fakeFfmpeg(const fs::path& bin) {
    fs::create_directories(bin);
#ifdef _WIN32
    std::ofstream(bin / "ffmpeg.bat") << "@echo off\r\n:loop\r\nif \"%~2\"==\"\" goto done\r\nshift\r\ngoto loop\r\n"
                                         ":done\r\ncopy /y \"%GAIA_TEST_WAV%\" \"%~1\" >nul\r\n";
    std::ofstream(bin / "ffprobe.bat") << "@echo off\r\necho 3.0\r\n";
#else
    std::ofstream(bin / "ffmpeg") << "#!/bin/sh\nfor last; do :; done\ncp \"$GAIA_TEST_WAV\" \"$last\"\n";
    std::ofstream(bin / "ffprobe") << "#!/bin/sh\necho 3.0\n";
    fs::permissions(bin / "ffmpeg", fs::perms::owner_all);
    fs::permissions(bin / "ffprobe", fs::perms::owner_all);
#endif
}

void writeSilentWav(const fs::path& path, double seconds) {
    const uint32_t frames = static_cast<uint32_t>(seconds * 16000);
    std::string head = "RIFF";
    const auto put32 = [&head](uint32_t v) {
        for (int i = 0; i < 4; ++i) head += static_cast<char>((v >> (8 * i)) & 0xFF);
    };
    const auto put16 = [&head](uint16_t v) {
        head += static_cast<char>(v & 0xFF);
        head += static_cast<char>(v >> 8);
    };
    put32(36 + frames * 2);
    head += "WAVEfmt ";
    put32(16);
    put16(1);
    put16(1);
    put32(16000);
    put32(32000);
    put16(2);
    put16(16);
    head += "data";
    put32(frames * 2);
    std::ofstream(path, std::ios::binary) << head << std::string(frames * 2, '\0');
}

}  // namespace

TEST(MediaToolsTest, TranscribeMediaDownloadsTheSpeechModelOnceSavesTheTranscriptAndReusesIt) {
    SpeechServer s;
    Dir d;
    testsupport::EnvGuard home{"GAIA_HOME"}, path{"PATH"}, wavVar{"GAIA_TEST_WAV"};
    testsupport::setEnv("GAIA_HOME", (d.path / "home").u8string());
    fakeFfmpeg(d.path / "bin");
    const char* oldPath = std::getenv("PATH");
#ifdef _WIN32
    const char sep = ';';
#else
    const char sep = ':';
#endif
    testsupport::setEnv("PATH", (d.path / "bin").u8string() + sep + (oldPath ? oldPath : ""));
    writeSilentWav(d.path / "decoded.wav", 3.0);
    testsupport::setEnv("GAIA_TEST_WAV", (d.path / "decoded.wav").u8string());
    const fs::path video = d.path / "rec" / fs::u8path("Team sync [Q3] — 2026.mp4");
    fs::create_directories(video.parent_path());
    std::ofstream(video, std::ios::binary) << "not really a video";

    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableTranscripts = true;
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), ""}; };
    o.checkPath = [&d](const std::string& p) { return p.rfind(d.path.u8string(), 0) == 0 ? "" : std::string("Refused"); };
    o.checkRead = o.checkPath;
    std::vector<std::string> said;
    o.progress = [&said](const std::string& line) { said.push_back(line); };
    std::vector<std::string> indexed;
    o.indexDocument = [&indexed](const std::string& p) {
        indexed.push_back(p);
        return std::string();
    };
    MediaTools::registerAll(reg, o);
    ASSERT_TRUE(reg.hasTool("transcribe_media"));

    EXPECT_EQ(reg.executeTool("transcribe_media", {{"file_path", video.u8string()}, {"speakers", -1}})["status"], "error");
    const json link = reg.executeTool("transcribe_media", {{"file_path", "http://127.0.0.1:9/talk.mp4"}});
    EXPECT_EQ(link["status"], "error") << link.dump();
    for (const json& bad : {json(1.5), json(-1), json(4294967297.0)}) {
        EXPECT_EQ(reg.executeTool("transcribe_media", {{"file_path", video.u8string()}, {"speakers", bad}})["status"], "error")
            << bad.dump();
    }
    const json npu = reg.executeTool("transcribe_media", {{"file_path", video.u8string()}, {"model", "whisper-v3-turbo-FLM"}});
    EXPECT_NE(npu["error"].get<std::string>().find("no timestamps"), std::string::npos) << npu.dump();
    const json chat = reg.executeTool("transcribe_media", {{"file_path", video.u8string()}, {"model", "Gemma-4-E4B-it-GGUF"}});
    EXPECT_NE(chat["error"].get<std::string>().find("Whisper-Base"), std::string::npos) << chat.dump();
    EXPECT_EQ(s.transcriptions, 0);

    const json r = reg.executeTool("transcribe_media", {{"file_path", video.u8string()}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    const fs::path saved = d.path / "home" / "transcripts" / "Team-sync-Q3-2026.txt";
    EXPECT_EQ(fs::u8path(r["transcript_path"].get<std::string>()), saved);
    EXPECT_EQ(s.pulls, 1);
    EXPECT_EQ(s.loads, 1);
    EXPECT_EQ(s.transcriptions, 1);
    EXPECT_EQ(s.lastFormat, "verbose_json");
    EXPECT_EQ(s.lastModel, "Whisper-Large-v3-Turbo");
    EXPECT_EQ(readAll(saved), "Welcome to the sync. Let's start with the budget, please, now.");
    const json timings = json::parse(readAll(fs::u8path(saved.u8string() + ".timing.json")));
    EXPECT_EQ(timings["source"]["name"], video.filename().u8string());
    ASSERT_EQ(timings["segments"].size(), 2u);
    EXPECT_EQ(timings["segments"][1]["text"], "Let's start with the budget, please, now.");
    EXPECT_EQ(r["low_confidence_span_count"], 1);
    EXPECT_EQ(r["low_confidence_spans"][0]["text"], "to");
    EXPECT_EQ(r["audio_duration"], "3s");
    EXPECT_TRUE(r.contains("speaker_identification"));
    EXPECT_TRUE(indexed.empty()) << "the raw transcript is not indexed; refine_transcript indexes the refined one";
    EXPECT_NE(std::find(said.begin(), said.end(), "Downloading the speech model, one time — 50%"), said.end());
    EXPECT_FALSE(fs::exists(d.path / "home" / "transcripts" / ".partial") &&
                 !fs::is_empty(d.path / "home" / "transcripts" / ".partial"));

    const json again = reg.executeTool("transcribe_media", {{"file_path", video.u8string()}, {"speakers", 1}});
    ASSERT_EQ(again["status"], "success") << again.dump();
    EXPECT_EQ(again["reused"], true);
    EXPECT_EQ(s.transcriptions, 1) << "a second call on the same recording runs nothing again";

    // A different recording with the same name gets its own transcript.
    const fs::path other = d.path / "elsewhere" / fs::u8path("Team sync [Q3] — 2026.mp4");
    fs::create_directories(other.parent_path());
    std::ofstream(other, std::ios::binary) << "a different, longer recording";
    const json second = reg.executeTool("transcribe_media", {{"file_path", other.u8string()}, {"speakers", 1}});
    ASSERT_EQ(second["status"], "success") << second.dump();
    EXPECT_NE(second["transcript_path"], r["transcript_path"]);
    EXPECT_FALSE(second.contains("speaker_identification"));
    EXPECT_EQ(json::parse(readAll(fs::u8path(second["transcript_path"].get<std::string>() + ".timing.json")))["speakers"][0]["speaker"],
              "Speaker 1");
}

TEST(MediaToolsTest, TranscribeMediaSaysWhenTheModelGaveNoWordConfidence) {
    SpeechServer s;
    s.downloaded = true;
    s.noWords = true;
    Dir d;
    testsupport::EnvGuard home{"GAIA_HOME"}, path{"PATH"}, wavVar{"GAIA_TEST_WAV"};
    testsupport::setEnv("GAIA_HOME", (d.path / "home").u8string());
    fakeFfmpeg(d.path / "bin");
    const char* oldPath = std::getenv("PATH");
#ifdef _WIN32
    const char sep = ';';
#else
    const char sep = ':';
#endif
    testsupport::setEnv("PATH", (d.path / "bin").u8string() + sep + (oldPath ? oldPath : ""));
    writeSilentWav(d.path / "decoded.wav", 3.0);
    testsupport::setEnv("GAIA_TEST_WAV", (d.path / "decoded.wav").u8string());
    std::ofstream(d.path / "call.wav", std::ios::binary) << "x";
    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableTranscripts = true;
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), ""}; };
    o.checkPath = [&d](const std::string& p) { return p.rfind(d.path.u8string(), 0) == 0 ? "" : std::string("Refused"); };
    o.checkRead = o.checkPath;
    MediaTools::registerAll(reg, o);
    const json r = reg.executeTool("transcribe_media", {{"file_path", (d.path / "call.wav").u8string()}});
    ASSERT_EQ(r["status"], "error") << r.dump();
    EXPECT_NE(r["error"].get<std::string>().find("no word-level confidence"), std::string::npos) << r.dump();
    ASSERT_TRUE(r.contains("transcript_path")) << "the transcript was saved before the check, so its path is given";
    EXPECT_EQ(readAll(fs::u8path(r["transcript_path"].get<std::string>())), "Words without confidence.");
}

namespace {

// A stand-in yt-dlp: copies GAIA_TEST_WAV into the -P folder, or exits 101 for a playlist link.
void fakeYtDlp(const fs::path& bin) {
    fs::create_directories(bin);
#ifdef _WIN32
    std::ofstream(bin / "yt-dlp.bat")
        << "@echo off\r\nset dest=\r\nset links=\r\n:loop\r\nif \"%~1\"==\"\" goto done\r\n"
           "if \"%~1\"==\"-P\" set \"dest=%~2\"\r\nif \"%~1\"==\"-a\" set \"links=%~2\"\r\nshift\r\ngoto loop\r\n"
           ":done\r\nfindstr /c:\"playlist\" \"%links%\" >nul && exit /b 101\r\n"
           "copy /y \"%GAIA_TEST_WAV%\" \"%dest%\\Friday.party talk [abc123].m4a\" >nul\r\n"
           "copy /y /b \"%GAIA_TEST_WAV%\"+\"%GAIA_TEST_WAV%\" \"%dest%\\Friday.party talk [abc123].m4a.part-Frag2\" >nul\r\n";
#else
    std::ofstream(bin / "yt-dlp")
        << "#!/bin/sh\ndest=\nlinks=\nwhile [ $# -gt 0 ]; do case \"$1\" in -P) dest=$2;; -a) links=$2;; esac; shift; done\n"
           "grep -q playlist \"$links\" && exit 101\ncp \"$GAIA_TEST_WAV\" \"$dest/Friday.party talk [abc123].m4a\"\n"
           "cat \"$GAIA_TEST_WAV\" \"$GAIA_TEST_WAV\" > \"$dest/Friday.party talk [abc123].m4a.part-Frag2\"\n";
    fs::permissions(bin / "yt-dlp", fs::perms::owner_all);
#endif
}

}  // namespace

TEST(MediaToolsTest, LinksAreToldApartFromPaths) {
    EXPECT_TRUE(isMediaLink("https://www.youtube.com/watch?v=abc"));
    EXPECT_TRUE(isMediaLink("  youtu.be/abc"));
    EXPECT_TRUE(isMediaLink("www.youtube.com/watch?v=abc"));
    EXPECT_TRUE(isMediaLink("ftp://example.com/a.mp3"));
    EXPECT_FALSE(isMediaLink("C:\\Users\\me\\talk.mp4"));
    EXPECT_FALSE(isMediaLink("recordings/youtube.com/talk.mp4"));
    EXPECT_FALSE(isMediaLink("/home/me/talk.mp4"));
}

TEST(MediaToolsTest, TranscribeMediaFetchesALinkOnceAndRefusesPrivateAddressesAndPlaylists) {
    SpeechServer s;
    s.downloaded = true;
    Dir d;
    testsupport::EnvGuard home{"GAIA_HOME"}, path{"PATH"}, wavVar{"GAIA_TEST_WAV"}, priv{"GAIA_WEB_FETCH_ALLOW_PRIVATE"};
    testsupport::setEnv("GAIA_HOME", (d.path / "home").u8string());
    testsupport::unsetEnv("GAIA_WEB_FETCH_ALLOW_PRIVATE");
    fakeFfmpeg(d.path / "bin");
    fakeYtDlp(d.path / "bin");
    const char* oldPath = std::getenv("PATH");
#ifdef _WIN32
    const char sep = ';';
#else
    const char sep = ':';
#endif
    testsupport::setEnv("PATH", (d.path / "bin").u8string() + sep + (oldPath ? oldPath : ""));
    writeSilentWav(d.path / "decoded.wav", 3.0);
    testsupport::setEnv("GAIA_TEST_WAV", (d.path / "decoded.wav").u8string());

    // A file server on this PC: one hop of redirect, then the recording in pieces.
    httplib::Server files;
    std::atomic<int> served{0};
    const std::string body(3 * 1024 * 1024 + 17, 'r');
    files.Get("/go/talk.mp3", [](const httplib::Request&, httplib::Response& res) {
        res.status = 302;
        res.set_header("Location", "/media/talk%20one.mp3");
    });
    files.Get("/media/talk one.mp3", [&served, &body](const httplib::Request&, httplib::Response& res) {
        ++served;
        res.set_content(body, "audio/mpeg");
    });
    const int filePort = files.bind_to_any_port("127.0.0.1");
    std::thread filesThread([&files] { files.listen_after_bind(); });
    ASSERT_TRUE(testsupport::waitListening(files));
    const std::string direct = "http://127.0.0.1:" + std::to_string(filePort) + "/go/talk.mp3";

    ToolRegistry reg;
    MediaToolsOptions o;
    o.enableTranscripts = true;
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), ""}; };
    o.checkPath = [&d](const std::string& p) { return p.rfind(d.path.u8string(), 0) == 0 ? "" : std::string("Refused"); };
    o.checkRead = o.checkPath;
    MediaTools::registerAll(reg, o);

    const json local = reg.executeTool("transcribe_media", {{"file_path", direct}});
    ASSERT_EQ(local["status"], "error") << local.dump();
    EXPECT_NE(local["error"].get<std::string>().find("local network"), std::string::npos) << local.dump();
    EXPECT_EQ(served, 0);

    for (const std::string& smuggled : std::vector<std::string>{direct + "\npeertube:10.0.0.5:abc", "https://youtu.be/x\rhttp://10.0.0.5/a",
                                        "https://youtu.be/x y"}) {
        const json refused = reg.executeTool("transcribe_media", {{"file_path", smuggled}});
        ASSERT_EQ(refused["status"], "error") << refused.dump();
        EXPECT_NE(refused["error"].get<std::string>().find("line breaks"), std::string::npos) << refused.dump();
    }
    EXPECT_EQ(served, 0);

    testsupport::setEnv("GAIA_WEB_FETCH_ALLOW_PRIVATE", "1");
    const json r = reg.executeTool("transcribe_media", {{"file_path", direct}, {"speakers", 1}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["source_url"], direct);
    EXPECT_EQ(served, 1);
    bool kept = false;
    for (const auto& e : fs::recursive_directory_iterator(d.path / "home" / "transcripts" / ".downloads")) {
        if (e.path().filename() == "talk.mp3") kept = fs::file_size(e.path()) == body.size();
    }
    EXPECT_TRUE(kept) << "the whole file was streamed to disk under GAIA's transcript folder";
    for (const auto& e : fs::recursive_directory_iterator(d.path / "home" / "transcripts" / ".downloads")) {
        EXPECT_EQ(e.path().filename().u8string().rfind(".fetch-", 0), std::string::npos)
            << "a request's own download folder is removed: " << e.path().u8string();
    }
    const json again = reg.executeTool("transcribe_media", {{"file_path", direct}, {"speakers", 1}});
    ASSERT_EQ(again["status"], "success") << again.dump();
    EXPECT_EQ(served, 1) << "a second request reuses the download";

    const json page = reg.executeTool("transcribe_media", {{"file_path", "youtu.be/abc123"}, {"speakers", 1}});
    if (page["status"] == "error" &&
        page["error"].get<std::string>().find("could not look up") != std::string::npos) {
        GTEST_LOG_(INFO) << "no DNS on this machine; the page-link half is not checked";
    } else {
        ASSERT_EQ(page["status"], "success") << page.dump();
        EXPECT_EQ(page["source_url"], "https://youtu.be/abc123");
        // The title holds ".party"; the larger fragment beside it is a leftover and is not what is transcribed.
        const std::string transcribed = page["transcript_path"].get<std::string>();
        EXPECT_NE(transcribed.find("party"), std::string::npos) << page.dump();
        EXPECT_NE(transcribed.find("abc123"), std::string::npos) << page.dump();
        EXPECT_EQ(transcribed.find("Frag"), std::string::npos) << page.dump();
        const json list = reg.executeTool("transcribe_media", {{"file_path", "https://www.youtube.com/playlist?list=PL1"}});
        ASSERT_EQ(list["status"], "error") << list.dump();
        EXPECT_NE(list["error"].get<std::string>().find("playlist"), std::string::npos) << list.dump();
    }
    files.stop();
    filesThread.join();
}

TEST(MediaToolsTest, ALinkIsNotFetchedWhileTheInternetIsOff) {
    ToolInfo t;
    t.name = "transcribe_media";
    EXPECT_FALSE(internetRefusal(t, {{"file_path", "https://youtu.be/abc"}}, {}, "").empty());
    EXPECT_FALSE(webFetchRefusal(t, {{"file_path", "youtu.be/abc"}}, {}, "").empty());
    EXPECT_TRUE(internetRefusal(t, {{"file_path", "C:/talks/a.mp4"}}, {}, "").empty());
    EXPECT_TRUE(webFetchRefusal(t, {{"file_path", "/home/me/a.mp4"}}, {}, "").empty());
    EXPECT_TRUE(internetRefusal(t, {{"file_path", 7}}, {}, "").empty());
    EXPECT_TRUE(webFetchRefusal(t, {{"file_path", nullptr}}, {}, "").empty());
}
