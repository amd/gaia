// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/approval_text.h>
#include <gaia/file_changes.h>
#include <gaia/media_tools.h>
#include <gaia/tool_registry.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <random>
#include <set>
#include <thread>

#include "../src/sha256.h"
#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/pdf_with_damaged_pages.h"
#include "support/stored_zip.h"
#include "support/wait_until.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

std::string meshFixture() {
    // A GLB 2.0 header followed by one aligned JSON chunk.
    std::string body = R"({"asset":{"version":"2.0"}})";
    while (body.size() % 4) body.push_back(' ');
    const auto word = [](size_t v) { return std::string(1, static_cast<char>(v)) + std::string(3, '\0'); };
    return "glTF" + word(2) + word(20 + body.size()) + word(body.size()) + "JSON" + body;
}

struct MediaServer {
    httplib::Server srv;
    std::thread t;
    int port = 0;
    std::string lastModel, lastFileName, lastFileType, lastAuth, lastFormat;
    size_t lastFileSize = 0;
    std::atomic<int> meshPosts{0};
    std::atomic<bool> releaseMesh{false};
    MediaServer(std::string catalog = "", std::string response = R"({"text":"hello from the meeting"})",
                std::string mesh = "") {
        srv.Get("/api/v1/models", [catalog](const httplib::Request&, httplib::Response& res) {
            res.set_content(catalog, "application/json");
        });
        srv.Post("/api/v1/audio/transcriptions", [this, response](const httplib::Request& req, httplib::Response& res) {
            lastAuth = req.get_header_value("Authorization");
            lastModel = req.form.get_field("model");
            lastFormat = req.form.get_field("response_format");
            const auto f = req.form.get_file("file");
            lastFileName = f.filename;
            lastFileType = f.content_type;
            lastFileSize = f.content.size();
            res.set_content(response, "application/json");
        });
        srv.Post("/api/v1/3d/generations", [this, mesh](const httplib::Request& req, httplib::Response& res) {
            ++meshPosts;
            EXPECT_EQ(req.get_header_value("Authorization"), "Bearer test-key");
            const auto request = json::parse(req.body);
            EXPECT_EQ(request["model"], "TRELLIS-3D");
            EXPECT_EQ(request["resolution"], 512);
            EXPECT_EQ(request["bg_removal"], "threshold");
            EXPECT_EQ(request["seed"], 42);
            EXPECT_EQ(request["image"], "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/a8kAAAAASUVORK5CYII=");
            if (mesh == "interrupted") {
                EXPECT_TRUE(testsupport::waitUntil([this] { return releaseMesh.load(); }, "mesh cancellation"));
            }
            if (mesh == "unauthorized") {
                res.status = 401;
                res.set_content("reflected test-key", "text/plain");
                return;
            }
            auto reply = meshFixture();
            if (mesh == "truncated") reply.pop_back();
            if (mesh == "corrupt") reply[20] = 'x';
            if (mesh == "old") reply[reply.find("2.0")] = '1';
            res.set_content(reply, "model/gltf-binary");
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

struct MediaUndo {
    std::shared_ptr<TurnRecorder> turn;

    MediaUndo(ToolRegistry& tools, const fs::path& home)
        : turn(std::make_shared<TurnRecorder>("chat", "20260102030405-0123abcd", (home / "undo").u8string())) {
        tools.setChangeRecorder(turn);
    }

    static std::string bytes(const fs::path& path) {
        std::ifstream input(path, std::ios::binary);
        return std::string(std::istreambuf_iterator<char>(input), {});
    }

    static std::string checksum(const std::string& data) {
        Sha256 sha;
        sha.update(data.data(), data.size());
        return sha.hex();
    }

    void expectFiles(const std::map<fs::path, std::string>& expected) const {
        turn->finish();
        const auto folder = fs::u8path(turn->directory());
        if (expected.empty()) {
            EXPECT_FALSE(fs::exists(folder));
            return;
        }
        std::ifstream input(folder / "manifest.json");
        ASSERT_TRUE(input);
        const auto manifest = json::parse(input);
        EXPECT_TRUE(manifest.at("untracked").empty()) << manifest;
        std::map<fs::path, std::string> actual;
        for (const auto& entry : manifest.at("files")) {
            const auto path = fs::u8path(entry.at("path").get<std::string>());
            EXPECT_FALSE(entry.at("existed").get<bool>());
            EXPECT_TRUE(entry.at("after_exists").get<bool>());
            const auto data = bytes(path);
            EXPECT_EQ(entry.at("after_size"), data.size());
            EXPECT_EQ(entry.at("after_sha256"), checksum(data));
            const auto blob = folder / "blobs" / entry.at("after_blob").get<std::string>();
            EXPECT_EQ(bytes(blob), data);
            EXPECT_TRUE(actual.emplace(path, entry.at("tool").get<std::string>()).second);
        }
        ASSERT_EQ(actual.size(), expected.size());
        for (const auto& [path, tool] : expected) EXPECT_EQ(actual.at(fs::canonical(path)), tool);
    }
};

}  // namespace

TEST(MediaToolsTest, RegisteredOnlyWhenConfigured) {
    ToolRegistry reg;
    MediaTools::registerAll(reg, MediaToolsOptions{});
    EXPECT_FALSE(reg.hasTool("transcribe_audio"));
    EXPECT_FALSE(reg.hasTool("generate_image"));
    EXPECT_FALSE(reg.hasTool("get_generation_history"));
    EXPECT_FALSE(reg.hasTool("generate_music"));
    EXPECT_FALSE(reg.hasTool("text_to_speech"));
    EXPECT_FALSE(reg.hasTool("generate_sound_effect"));
    EXPECT_FALSE(reg.hasTool("list_audio_generation_models"));
}

TEST(MediaToolsTest, OnlyApprovedInstalledLocalMeshModelsReceiveTheImage) {
    testsupport::ScopedHome home;
    const auto source = home.path() / "sample.png";
    const auto out = home.path() / "models";
    const auto png = MediaTools::base64Decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/a8kAAAAASUVORK5CYII=");
    std::ofstream(source, std::ios::binary) << png;
    const auto args = json{{"image_path", "~/sample.png"}};
    for (const std::string mode : {"off", "no-images", "deny", "blocked", "missing", "unknown", "remote", "hosted",
                                   "wrong-type", "provider", "ambiguous", "cancelled", "cancel-on-acquire", "unauthorized",
                                   "truncated", "corrupt", "old", "interrupted", "local"}) {
        SCOPED_TRACE(mode);
        const json entry = {{"id", mode == "unknown" ? "other" : "TRELLIS-3D"}, {"downloaded", mode != "missing"},
                            {"labels", mode == "wrong-type" ? json::array({"chat"}) : json::array({"3d"})},
                            {"recipe", mode == "hosted" ? "cloud" : mode == "wrong-type" ? "llamacpp" : "trellis"}};
        auto catalog = json::array({entry});
        if (mode == "provider") catalog[0]["cloud_provider"] = "hosted";
        if (mode == "ambiguous") {
            catalog.push_back({{"id", "TRELLIS-3D"}, {"downloaded", true}, {"recipe", "cloud"}, {"labels", {"3d"}}});
        }
        MediaServer server(json{{"data", catalog}}.dump(), "{}", mode);
        ToolRegistry tools;
        MediaToolsOptions o;
        o.enable3dTools = mode != "off";
        o.enableImageTools = mode != "no-images";
        o.chatEndpoint = [&] {
            return MediaEndpoint{mode == "remote" ? "https://example.invalid" : server.url(), "test-key"};
        };
        o.imageOutputDir = [&] { return out.u8string(); };
        o.checkDocument = [&](const std::string& file) -> std::string {
            EXPECT_EQ(fs::u8path(file), source);
            return mode == "blocked" ? "not granted" : "";
        };
        auto slot = std::make_shared<int>(0);
        bool cancelled = false;
        o.cancelled = [&] {
            if (cancelled) return true;
            if (mode != "interrupted" || !server.meshPosts.load()) return false;
            EXPECT_GT(slot.use_count(), 1);
            return true;
        };
        o.holdModel = [&](const std::string& id) -> std::shared_ptr<void> {
            EXPECT_EQ(id, "TRELLIS-3D");
            cancelled = mode == "cancel-on-acquire";
            return mode == "cancelled" ? nullptr : slot;
        };
        MediaTools::registerAll(tools, o);
        MediaUndo undo(tools, home.path());
        if (mode == "off" || mode == "no-images") {
            EXPECT_FALSE(tools.hasTool("generate_3d_model"));
            continue;
        }
        int approvals = 0;
        tools.setConfirmCallback([&](const std::string& name, const json& input) {
            ++approvals;
            EXPECT_EQ(name, "generate_3d_model");
            EXPECT_EQ(input.at("image_path"), "~/sample.png");
            return mode == "deny" ? ToolConfirmResult::DENY : ToolConfirmResult::ALLOW_ONCE;
        });
        const auto result = tools.executeTool("generate_3d_model", args);
        server.releaseMesh = true;
        EXPECT_TRUE(testsupport::waitUntil([&] { return slot.use_count() == 1; }, "mesh model release"));
        EXPECT_EQ(approvals, 1);
        EXPECT_EQ(result.dump().find("test-key"), std::string::npos);
        const bool sent = mode == "local" || mode == "unauthorized" || mode == "truncated" ||
                          mode == "corrupt" || mode == "old" || mode == "interrupted";
        EXPECT_EQ(server.meshPosts.load(), sent ? 1 : 0);
        if (mode != "local") {
            EXPECT_EQ(result["status"], mode == "deny" ? "denied" : "error") << result;
            EXPECT_FALSE(fs::exists(out));
            undo.expectFiles({});
            if (mode == "unauthorized") EXPECT_NE(result.dump().find("LEMONADE_API_KEY"), std::string::npos);
            continue;
        }
        ASSERT_EQ(result["status"], "success") << result;
        EXPECT_EQ(result["format"], "glb");
        const auto target = fs::u8path(result.at("model_path").get<std::string>());
        EXPECT_EQ(target.parent_path(), fs::canonical(out));
        EXPECT_EQ(target.extension(), ".glb");
        std::ifstream input(target, std::ios::binary);
        const std::string saved{std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>()};
        EXPECT_EQ(saved, meshFixture());
        EXPECT_EQ(result["bytes"], saved.size());
        // The reported path is canonical. macOS can spell its parent
        // /private/var even when the temporary directory starts with /var.
        size_t entries = 0;
        for (const auto& file : fs::directory_iterator(fs::canonical(out))) {
            EXPECT_EQ(file.path(), target);
            ++entries;
        }
        EXPECT_EQ(entries, 1u);
        for (const auto& bad : {json{{"resolution", 513}}, json{{"seed", 1.5}}, json{{"bg_removal", "anything"}}}) {
            auto changed = args;
            changed.update(bad);
            EXPECT_EQ(tools.executeTool("generate_3d_model", changed)["status"], "error");
        }
        EXPECT_EQ(server.meshPosts.load(), 1);
        undo.expectFiles({{target, "generate_3d_model"}});
    }
}

TEST(MediaToolsTest, LocalTranscriptionChecksTheModelBeforeSendingAnyRecording) {
    Dir d;
    std::ofstream(d.path / "speech.wav", std::ios::binary) << "recording";
    const std::string model = "Whisper-Large-v3-Turbo";
    for (const std::string mode : {"remote", "hosted", "missing", "cancelled", "local"}) {
        const json entry = {{"id", model}, {"downloaded", mode != "missing"}, {"labels", {"transcription"}},
                            {"recipe", mode == "hosted" ? "cloud" : "whispercpp"}};
        MediaServer server(json{{"data", json::array({entry})}}.dump());
        ToolRegistry reg;
        MediaToolsOptions o;
        o.transcribeModel = model;
        o.localTranscription = true;
        o.chatEndpoint = [&] { return MediaEndpoint{mode == "remote" ? "https://example.invalid" : server.url(), ""}; };
        o.holdModel = [&](const std::string& requested) -> std::shared_ptr<void> {
            EXPECT_EQ(requested, model);
            return mode == "cancelled" ? nullptr : std::make_shared<int>(0);
        };
        MediaTools::registerAll(reg, o);
        json r = reg.executeTool("transcribe_audio", json{{"path", (d.path / "speech.wav").string()}});
        EXPECT_EQ(r["status"], mode == "local" ? "success" : "error") << mode << r.dump();
        EXPECT_EQ(server.lastFileSize, mode == "local" ? 9u : 0u) << mode;
        if (mode == "remote") EXPECT_NE(r.dump().find("local Lemonade"), std::string::npos);
    }
}

TEST(MediaToolsTest, MissingTranscriptIsNotReportedAsSuccess) {
    MediaServer server("", "{}");
    Dir d;
    std::ofstream(d.path / "speech.wav", std::ios::binary) << "recording";
    ToolRegistry reg;
    MediaToolsOptions o;
    o.transcribeModel = "Whisper-Base";
    o.chatEndpoint = [&] { return MediaEndpoint{server.url(), ""}; };
    MediaTools::registerAll(reg, o);
    auto result = reg.executeTool("transcribe_audio", json{{"path", (d.path / "speech.wav").string()}});
    EXPECT_EQ(result["status"], "error") << result.dump();
    EXPECT_NE(result.dump().find("text"), std::string::npos);
}

TEST(MediaToolsTest, LongRecordingsUseDecodedWindowsAndPreserveSourceTimes) {
    MediaServer server("", R"({"segments":[{"start":0.125,"end":0.75,"text":"Speech."}]})");
    Dir d;
    const auto source = d.path / "long.wav";
    std::ofstream(source, std::ios::binary).put('a');
    fs::resize_file(source, 101u * 1024 * 1024);
    MediaToolsOptions opts;
    opts.transcribeModel = "Whisper-Base";
    opts.chatEndpoint = [&] { return MediaEndpoint{server.url(), ""}; };
    int reads = 0;
    opts.decodeAudio = [&](const std::string& path, uint64_t size, int count, bool required) {
        EXPECT_EQ(count, 2);
        EXPECT_TRUE(required);
        EXPECT_TRUE(fs::equivalent(fs::u8path(path), source));
        EXPECT_EQ(size, fs::file_size(source));
        MediaToolsOptions::AudioStream stream;
        stream.read = [&] { return ++reads <= 2 ? std::string(32000, '\0') : std::string(); };
        stream.speakerSpans = [&] {
            EXPECT_EQ(reads, 3);
            return json::array({{{"start", 0}, {"end", 1}, {"speaker", "A"}},
                                {{"start", 1}, {"end", 2}, {"speaker", "B"}}});
        };
        return stream;
    };
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const auto result = reg.executeTool("transcribe_media", {{"file_path", source.u8string()}, {"speakers", 2}});
    ASSERT_EQ(result.at("status"), "success") << result;
    EXPECT_EQ(reads, 3);
    EXPECT_EQ(server.lastFileSize, 32044u);
    EXPECT_EQ(server.lastFileType, "audio/wav");
    EXPECT_EQ(server.lastFileName, "chunk.wav");
    std::ifstream timing(d.path / "long.txt.timing.json");
    auto recorded = json::parse(timing);
    EXPECT_EQ(recorded["duration"], 2);
    EXPECT_EQ(result["speaker_spans"], 2);
    EXPECT_EQ(recorded["segments"][0]["speaker"], "A");
    EXPECT_EQ(recorded["segments"][1]["speaker"], "B");
    EXPECT_EQ(recorded["segments"][1]["start"], 1.125);
    EXPECT_EQ(recorded["segments"][1]["end"], 1.75);
}

TEST(MediaToolsTest, RetryReusesValidatedSpeechUntilBothFilesArePublished) {
    MediaServer server("", R"({"segments":[{"start":0,"end":0.5,"text":"Spoken."}]})");
    Dir d;
    const auto source = d.path / "meeting.mkv";
    std::ofstream(source) << "fixture";
    MediaToolsOptions opts;
    opts.transcribeModel = "Whisper-Base";
    opts.chatEndpoint = [&] { return MediaEndpoint{server.url(), ""}; };
    int part = 0, writes = 0;
    bool stop = true, cleared = false;
    json recovered;
    opts.decodeAudio = [&](const std::string&, uint64_t, int, bool) {
        part = 0;
        MediaToolsOptions::AudioStream stream;
        stream.read = [&] {
            if (++part == 2 && stop) throw std::runtime_error("interrupted");
            return part <= 2 ? std::string(32000, 'a') : std::string();
        };
        stream.checkpoint = [&](const std::string& method, const json& params) -> json {
            if (method == "resume_audio") {
                EXPECT_EQ(params.at("model"), "Whisper-Base");
                EXPECT_EQ(params.at("language"), "es");
                return part == 1 ? recovered : json(nullptr);
            }
            if (method == "save_audio") {
                ++writes;
                if (part == 1) recovered = params;
            } else {
                EXPECT_EQ(method, "clear_audio");
                EXPECT_TRUE(fs::exists(d.path / "meeting.txt"));
                EXPECT_TRUE(fs::exists(d.path / "meeting.txt.timing.json"));
                cleared = true;
            }
            return nullptr;
        };
        return stream;
    };
    ToolRegistry registry;
    MediaTools::registerAll(registry, opts);
    registry.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const json args = {{"file_path", source.u8string()}, {"language", "es"}};
    EXPECT_EQ(registry.executeTool("transcribe_media", args)["status"], "error");
    EXPECT_FALSE(fs::exists(d.path / "meeting.txt"));
    EXPECT_FALSE(cleared);
    ASSERT_EQ(writes, 1);
    stop = false;
    const auto result = registry.executeTool("transcribe_media", args);
    ASSERT_EQ(result.at("status"), "success") << result;
    EXPECT_EQ(result.at("reused_chunks"), 1);
    EXPECT_EQ(writes, 2);
    EXPECT_TRUE(cleared);
    std::ifstream timing(d.path / "meeting.txt.timing.json");
    const auto saved = json::parse(timing);
    EXPECT_EQ(saved.at("segments").at(1).at("start"), 1);
}

TEST(MediaToolsTest, DecoderFailureAndWorkspaceRefusalDoNotPublishPartialTranscripts) {
    MediaServer server("", R"({"segments":[{"start":0,"end":0.75,"text":"Speech."}]})");
    Dir d;
    const auto source = d.path / "movie.mkv";
    std::ofstream(source) << "recording";
    MediaToolsOptions opts;
    opts.transcribeModel = "Whisper-Base";
    opts.chatEndpoint = [&] { return MediaEndpoint{server.url(), ""}; };
    int reads = 0;
    bool denied = true;
    opts.checkDocument = [&](const std::string&) { return denied ? "outside workspace" : ""; };
    opts.decodeAudio = [&](const std::string&, uint64_t, int, bool) {
        MediaToolsOptions::AudioStream stream;
        stream.read = [&] {
            if (++reads > 1) throw std::runtime_error("bad recording");
            return std::string(32000, '\0');
        };
        return stream;
    };
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    auto run = [&] { return reg.executeTool("transcribe_media", {{"file_path", source.u8string()}}); };
    EXPECT_EQ(run()["status"], "error");
    EXPECT_EQ(reads, 0);
    denied = false;
    const auto failed = run();
    EXPECT_NE(failed.dump().find("bad recording"), std::string::npos) << failed;
    EXPECT_EQ(reads, 2);
    EXPECT_FALSE(fs::exists(d.path / "movie.txt"));
    EXPECT_FALSE(fs::exists(d.path / "movie.txt.timing.json"));
}

TEST(MediaToolsTest, PublicRecordingNeedsApprovalAndOnlyWritesTheLocalDestination) {
    MediaServer server("", R"({"segments":[{"start":0,"end":0.75,"text":"Speech."}]})");
    Dir d;
    const std::string link = "https://example.org/track.mp3?q=private";
    MediaToolsOptions opts;
    opts.transcribeModel = "Whisper-Base";
    opts.chatEndpoint = [&] { return MediaEndpoint{server.url(), ""}; };
    int downloads = 0;
    opts.decodeAudio = [&](const std::string& url, uint64_t, int, bool required) {
        EXPECT_TRUE(required);
        EXPECT_EQ(url, link);
        ++downloads;
        MediaToolsOptions::AudioStream stream;
        stream.downloadedBytes = 12345;
        stream.read = [first = true]() mutable {
            if (!first) return std::string();
            first = false;
            return std::string(32000, '\0');
        };
        return stream;
    };
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    auto run = [&] {
        return reg.executeTool("transcribe_media", {{"file_path", link}, {"output_path", (d.path / "talk.txt").u8string()}});
    };
    ToolRegistry declined;
    MediaTools::registerAll(declined, opts);
    declined.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    EXPECT_EQ(declined.executeTool("transcribe_media", {{"file_path", link}})["status"], "denied");
    EXPECT_EQ(downloads, 0);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const auto result = run();
    ASSERT_EQ(result.at("status"), "success") << result;
    EXPECT_EQ(downloads, 1);
    std::ifstream input(d.path / "talk.txt.timing.json");
    const auto timing = json::parse(input);
    EXPECT_EQ(timing["source"]["size"], 12345);
    EXPECT_EQ(timing.dump().find("private"), std::string::npos);
    EXPECT_EQ(server.lastFileName, "chunk.wav");
    EXPECT_EQ(run()["status"], "error");
    EXPECT_EQ(downloads, 1);
}

TEST(MediaToolsTest, SpeakerCountControlsSeparationAndDoesNotSilentlyIgnoreMissingModels) {
    MediaServer server("", R"({"segments":[{"start":0,"end":1,"text":"Speech."}]})");
    Dir d;
    const auto source = d.path / "talk.wav";
    std::ofstream(source) << "recording";
    MediaToolsOptions opts;
    opts.transcribeModel = "Whisper-Base";
    opts.chatEndpoint = [&] { return MediaEndpoint{server.url(), ""}; };
    int calls = 0;
    opts.decodeAudio = [&](const std::string&, uint64_t, int, bool required) {
        EXPECT_FALSE(required);
        ++calls;
        MediaToolsOptions::AudioStream stream;
        stream.notice = "Missing speaker models";
        return stream;
    };
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    auto run = [&](int n) {
        return reg.executeTool("transcribe_media", {{"file_path", source.u8string()}, {"speakers", n},
            {"output_path", (d.path / (std::to_string(n) + ".txt")).u8string()}});
    };
    EXPECT_EQ(run(-1)["status"], "error");
    EXPECT_EQ(run(1)["status"], "success");
    EXPECT_EQ(calls, 0);
    EXPECT_EQ(run(2)["status"], "error");
    EXPECT_FALSE(fs::exists(d.path / "2.txt"));
    EXPECT_EQ(run(0)["speaker_notice"], "Missing speaker models");
    EXPECT_EQ(calls, 2);
}

TEST(MediaToolsTest, TimedRecordingRefinesExportsAndAnalyzesUsingOriginalTimestamps) {
    MediaServer server("", R"({"segments":[{"start":0.125,"end":2.5,"text":"First."},{"start":3601,"end":3603,"text":"Next."}]})");
    Dir d;
    std::ofstream(d.path / "speech.mp4") << "recording";
    MediaToolsOptions opts;
    opts.transcribeModel = "Whisper-Base";
    opts.chatEndpoint = [&] { return MediaEndpoint{server.url(), ""}; };
    std::vector<json> progress;
    opts.recordingProgress = [&](const std::string& phase, const std::string&, const json& fields) {
        progress.push_back(fields);
        progress.back()["phase"] = phase;
    };
    opts.transcriptReply = [](const std::string&, const std::string& input) {
        const auto request = json::parse(input);
        EXPECT_EQ(request["segments"].size(), 2u);
        if (request.contains("request")) {
            EXPECT_EQ(request["fields"][0], "owner");
            return R"({"items":[{"first":1,"last":1,"title":"Next step","fields":{"owner":"Jo"}}]})";
        }
        return R"({"segments":[{"speaker":"Lee","text":"First."},{"speaker":"Jo","text":"Next!"}]})";
    };
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    MediaUndo undo(reg, d.path);
    int confirmations = 0;
    reg.setConfirmCallback([&](const std::string&, const json&) {
        ++confirmations;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    auto read = [&](const std::string& name) {
        std::ifstream file(d.path / name, std::ios::binary);
        return std::string(std::istreambuf_iterator<char>(file), {});
    };
    const auto raw = reg.executeTool("transcribe_media", {{"file_path", (d.path / "speech.mp4").u8string()}});
    ASSERT_EQ(raw["status"], "success") << raw;
    EXPECT_EQ(server.lastFormat, "verbose_json");
    EXPECT_EQ(read("speech.txt"), "First.\nNext.\n");
    EXPECT_EQ(json::parse(read("speech.txt.timing.json"))["source"]["name"], "speech.mp4");
    const auto refined = reg.executeTool("refine_transcript", {{"transcript_path", raw["transcript_path"]}});
    ASSERT_EQ(refined["status"], "success") << refined;
    EXPECT_EQ(read("speech.transcript.md"), "[00:00] Lee: First.\n[01:00:01] Jo: Next!\n");
    const json path = {{"transcript_path", refined["refined_path"]}};
    for (const auto* format : {"srt", "vtt", "txt"}) {
        auto args = path;
        args["format"] = format;
        const auto result = reg.executeTool("export_transcript", args);
        EXPECT_EQ(result["cues"], 2) << result;
    }
    EXPECT_EQ(read("speech.srt"), "1\n00:00:00,125 --> 00:00:02,500\nLee: First.\n\n2\n01:00:01,000 --> 01:00:03,000\nJo: Next!\n");
    EXPECT_EQ(read("speech.vtt"), "WEBVTT\n\n00:00:00.125 --> 00:00:02.500\nLee: First.\n\n01:00:01.000 --> 01:00:03.000\nJo: Next!\n");
    EXPECT_EQ(read("speech.timestamped.txt"), read("speech.transcript.md"));
    auto args = path;
    args["request"] = "Find every next step";
    args["fields"] = {"owner"};
    const auto report = reg.executeTool("analyze_transcript", args);
    ASSERT_EQ(report["item_count"], 1) << report;
    EXPECT_NE(read("speech.analysis.md").find("01:00:01 - 01:00:03"), std::string::npos);
    EXPECT_NE(read("speech.analysis.md").find("**owner:** Jo"), std::string::npos);
    EXPECT_EQ(confirmations, 6);
    ASSERT_GE(progress.size(), 5u);
    const auto& found = progress.at(progress.size() - 2);
    EXPECT_EQ(found.at("phase"), "recording_found");
    EXPECT_EQ(found.at("section"), 1);
    EXPECT_EQ(found.at("sections"), 1);
    EXPECT_EQ(found.at("items")[0]["title"], "Next step");
    EXPECT_EQ(found.at("items")[0]["seconds"], 3601);
    EXPECT_EQ(found.at("items")[0]["start"], "01:00:01");
    EXPECT_EQ(progress.back()["stage"], 5);
    EXPECT_EQ(progress.back()["percent"], 100);
    EXPECT_EQ(progress.back()["state"], 1);
    undo.expectFiles({{d.path / "speech.txt", "transcribe_media"},
                      {d.path / "speech.txt.timing.json", "transcribe_media"},
                      {d.path / "speech.transcript.md", "refine_transcript"},
                      {d.path / "speech.transcript.md.timing.json", "refine_transcript"},
                      {d.path / "speech.srt", "export_transcript"},
                      {d.path / "speech.vtt", "export_transcript"},
                      {d.path / "speech.timestamped.txt", "export_transcript"},
                      {d.path / "speech.analysis.md", "analyze_transcript"}});
}

TEST(MediaToolsTest, TimedTranscriptRejectsBadTimingsAndChecksInputSidecarAndDestination) {
    Dir d;
    const auto src = d.path / "old.txt";
    const auto side = d.path / "old.txt.timing.json";
    const auto dest = d.path / "old.srt";
    std::ofstream(src) << "Speech";
    const json path = {{"transcript_path", src.u8string()}};
    MediaToolsOptions opts;
    opts.enableAudioGeneration = true;
    fs::path refused;
    opts.checkPath = [&](const std::string& p) { return fs::u8path(p) == refused ? "Blocked" : ""; };
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    MediaUndo undo(reg, d.path);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    EXPECT_EQ(reg.executeTool("export_transcript", path)["status"], "error");
    std::ofstream(side) << R"({"segments":[{"start":12,"end":4,"text":"Speech"}]})";
    EXPECT_EQ(reg.executeTool("export_transcript", path)["status"], "error");
    std::ofstream(side) << R"({"segments":[{"start":0,"end":4,"text":"Speech"}]})";
    for (const auto& p : {src, side, dest}) {
        refused = p;
        EXPECT_EQ(reg.executeTool("export_transcript", path)["error"], "Blocked");
        EXPECT_FALSE(fs::exists(dest));
    }
    refused.clear();
    std::ofstream(dest) << "keep";
    EXPECT_EQ(reg.executeTool("export_transcript", path)["status"], "error");
    EXPECT_EQ(fs::file_size(dest), 4u);
    undo.expectFiles({});
}

TEST(MediaToolsTest, FailedUndoSnapshotWarnsAndDoesNotAdoptALaterEdit) {
    Dir d;
    const auto src = d.path / "speech.txt";
    std::ofstream(src) << "Speech";
    std::ofstream(d.path / "speech.txt.timing.json") << R"({"segments":[{"start":0,"end":4,"text":"Speech"}]})";
    MediaToolsOptions opts;
    opts.enableAudioGeneration = true;
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    MediaUndo undo(reg, d.path);
    undo.turn->noteUntracked("shell", "earlier command");
    const auto history = fs::u8path(undo.turn->directory());
    std::ofstream(history / "blobs") << "block the snapshot folder";
    const auto result = reg.executeTool("export_transcript", {{"transcript_path", src.u8string()}});
    ASSERT_EQ(result.at("status"), "success") << result;
    EXPECT_TRUE(result.contains("undo_warning")) << result;
    const auto dest = d.path / "speech.srt";
    ASSERT_TRUE(fs::is_regular_file(dest));
    std::ofstream(dest) << "User edit";
    ASSERT_TRUE(fs::remove(history / "blobs"));
    undo.turn->finish();
    std::ifstream input(history / "manifest.json");
    const auto manifest = json::parse(input);
    EXPECT_TRUE(manifest.at("files").empty()) << manifest;
    EXPECT_EQ(manifest.at("untracked").back().at("kind"), "export_transcript");
}

TEST(MediaToolsTest, ExportRecreatesAFileDeletedEarlierInTheTurnKeepingItsOriginal) {
    Dir d;
    const auto src = d.path / "speech.txt";
    const auto dest = d.path / "speech.srt";
    std::ofstream(src) << "Speech";
    std::ofstream(d.path / "speech.txt.timing.json") << R"({"segments":[{"start":0,"end":4,"text":"Speech"}]})";
    std::ofstream(dest) << "Original";
    MediaToolsOptions opts;
    opts.enableAudioGeneration = true;
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    MediaUndo undo(reg, d.path);
    std::set<std::string> watched;
    ASSERT_TRUE(undo.turn->captureShellFiles({dest.u8string()}, "bash_execute", watched, true));
    ASSERT_TRUE(fs::remove(dest));
    undo.turn->reconcileShellChanges(watched);

    const auto result = reg.executeTool("export_transcript", {{"transcript_path", src.u8string()}});
    ASSERT_EQ(result.at("status"), "success") << result;
    EXPECT_FALSE(result.contains("undo_warning")) << result;
    undo.turn->finish();
    const auto history = fs::u8path(undo.turn->directory());
    const auto manifest = json::parse(MediaUndo::bytes(history / "manifest.json"));
    EXPECT_TRUE(manifest.at("untracked").empty()) << manifest;
    ASSERT_EQ(manifest.at("files").size(), 1u);
    const auto& entry = manifest.at("files").front();
    EXPECT_EQ(entry.at("existed"), true);
    EXPECT_EQ(entry.at("after_exists"), true);
    const auto blobs = history / "blobs";
    EXPECT_EQ(MediaUndo::bytes(blobs / entry.at("before_blob").get<std::string>()), "Original");
    const auto published = MediaUndo::bytes(dest);
    EXPECT_EQ(MediaUndo::bytes(blobs / entry.at("after_blob").get<std::string>()), published);
    EXPECT_EQ(entry.at("after_sha256"), MediaUndo::checksum(published));
}

TEST(MediaToolsTest, UndoListsPublishedCopiesAndTranscriptsEvenWithoutNamesInTheAnswer) {
    Dir d;
    ToolRegistry tools;
    MediaUndo undo(tools, d.path);
    const auto scratch = d.path / "scratch";
    fs::create_directories(scratch);
    undo.turn->setOwnFolder(scratch.u8string());
    const auto save = [&](const fs::path& path, const std::string& tool, const std::string& bytes) {
        std::ofstream(path, std::ios::binary) << bytes;
        undo.turn->notePublished(path.u8string(), tool, {bytes.size(), MediaUndo::checksum(bytes), ""});
    };
    save(d.path / "cached.wav", "generate_music", "clip");
    save(scratch / "intro.wav", "generate_music", "clip");
    save(scratch / "talk.srt", "export_transcript", "subtitles");
    undo.turn->finish("Your music and subtitles are ready.");
    const auto folder = fs::u8path(undo.turn->directory());
    const auto manifest = json::parse(MediaUndo::bytes(folder / "manifest.json"));
    ASSERT_EQ(manifest.at("files").size(), 3u);
    for (const auto& file : manifest.at("files"))
        EXPECT_FALSE(file.value("temporary", false)) << file;
}

TEST(MediaToolsTest, UndoChecksTheFinalizedHeaderAndTheStreamedPayload) {
    Dir d;
    ToolRegistry tools;
    MediaUndo undo(tools, d.path);
    const auto path = d.path / "output.bin";
    const TurnRecorder::PublishedBytes expected{7, MediaUndo::checksum("data"), "hdr"};
    for (const char* changed : {"newdata", "hdredit"}) {
        std::ofstream(path, std::ios::binary) << changed;
        EXPECT_THROW(undo.turn->notePublished(path.u8string(), "text_to_speech", expected), FileChangeError);
    }
    std::ofstream(path, std::ios::binary) << "hdrdata";
    undo.turn->notePublished(path.u8string(), "text_to_speech", expected);
    undo.expectFiles({{path, "text_to_speech"}});
}

TEST(MediaToolsTest, RefinementPreservesAcousticLabelsAndRefusesPartialResults) {
    Dir d;
    std::ofstream(d.path / "talk.txt") << "One. Two.";
    std::ofstream(d.path / "talk.txt.timing.json")
        << R"({"segments":[{"start":0,"end":4,"text":"One."},{"start":4,"end":8,"text":"Two."}],)"
        << R"("speakers":[{"start":0,"end":3,"speaker":"A"},{"start":3,"end":8,"speaker":"B"}]})";
    MediaToolsOptions opts;
    opts.enableAudioGeneration = true;
    bool partial = true;
    opts.transcriptReply = [&](const std::string&, const std::string& request) {
        auto segments = json::parse(request).at("segments");
        EXPECT_EQ(segments[0]["speaker"], "A");
        EXPECT_EQ(segments[1]["speaker"], "B");
        if (partial) return std::string(R"({"segments":[]})");
        segments[0]["speaker"] = "Unexpected";
        return json{{"segments", segments}}.dump();
    };
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    json args = {{"transcript_path", (d.path / "talk.txt").u8string()}};
    EXPECT_EQ(reg.executeTool("refine_transcript", args)["status"], "error");
    EXPECT_FALSE(fs::exists(d.path / "talk.transcript.md"));
    partial = false;
    const auto result = reg.executeTool("refine_transcript", args);
    EXPECT_EQ(result["speakers"], json::array({"A", "B"})) << result;
    args["output_path"] = (d.path / "AGENTS.md").u8string();
    EXPECT_EQ(reg.executeTool("refine_transcript", args)["status"], "error");
    EXPECT_FALSE(fs::exists(d.path / "AGENTS.md"));
}

TEST(MediaToolsTest, AnalysisVisitsAllWindowsAndRejectsInvalidModelPositions) {
    Dir d;
    std::ofstream(d.path / "talk.txt") << "Talk";
    json rows = json::array();
    for (int i = 0; i < 70; ++i) rows.push_back({{"start", i}, {"end", i + 1}, {"text", "Words"}});
    std::ofstream(d.path / "talk.txt.timing.json") << json{{"segments", rows}};
    int seen = 0;
    bool invalid = true;
    MediaToolsOptions opts;
    opts.enableAudioGeneration = true;
    opts.transcriptReply = [&](const std::string&, const std::string& request) {
        seen += static_cast<int>(json::parse(request)["segments"].size());
        return invalid ? R"({"items":[{"first":0,"last":998,"title":"Bad"}]})" : R"({"items":[]})";
    };
    ToolRegistry reg;
    MediaTools::registerAll(reg, opts);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const json args = {{"transcript_path", (d.path / "talk.txt").u8string()}, {"request", "Topics"}};
    EXPECT_EQ(reg.executeTool("analyze_transcript", args)["status"], "error");
    EXPECT_FALSE(fs::exists(d.path / "talk.analysis.md"));
    invalid = false;
    seen = 0;
    EXPECT_EQ(reg.executeTool("analyze_transcript", args)["status"], "success");
    EXPECT_EQ(seen, 70);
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

TEST(MediaToolsTest, APathInTheHomeFolderIsJudgedAndOpenedThere) {
    MediaServer s;
    testsupport::ScopedHome home;
    std::ofstream(home.path() / "standup.wav", std::ios::binary) << std::string(64, '\1');
    std::vector<std::string> judged;
    MediaToolsOptions o;
    o.transcribeModel = "Whisper-Base";
    o.imageModel = "SDXL-Turbo";
    o.chatEndpoint = [&s] { return MediaEndpoint{s.url(), ""}; };
    o.checkPath = [&judged](const std::string& p) {
        judged.push_back(p);
        return std::string();
    };
    ToolRegistry reg;
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    MediaTools::registerAll(reg, o);
    const json heard = reg.executeTool("transcribe_audio", json{{"path", "~/standup.wav"}});
    EXPECT_EQ(heard["status"], "success") << heard.dump();
    const json drawn = reg.executeTool("generate_image", json{{"prompt", "a cat"}, {"output_path", "~/cat.png"}});
    EXPECT_EQ(drawn["status"], "success") << drawn.dump();
    EXPECT_TRUE(fs::is_regular_file(home.path() / "cat.png"));
    // Refused before a capture starts, so only the judged path is read here.
    const ToolInfo shot = MediaTools::screenshotTool([&judged](const std::string& p) {
        judged.push_back(p);
        return std::string("Refused");
    });
    shot.callback(json{{"output_path", "~/shot.png"}});
    // On macOS the temporary home often starts at /var, a symlink to
    // /private/var. The reader must also check a distinct resolved target.
    const auto audio = home.path() / "standup.wav";
    const auto resolved = fs::canonical(audio);
    std::vector<fs::path> expected{audio};
    if (resolved != audio) expected.push_back(resolved);
    expected.push_back(home.path() / "cat.png");
    expected.push_back(home.path() / "shot.png");
    ASSERT_EQ(judged.size(), expected.size());
    for (size_t i = 0; i < expected.size(); ++i) EXPECT_EQ(fs::u8path(judged[i]), expected[i]);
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
    std::atomic<int> transformCalls{0};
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
        srv.Post("/api/v1/images/edits", [this](const httplib::Request& req, httplib::Response& res) {
            const auto file = req.form.get_file("image");
            lastAuth = req.get_header_value("Authorization");
            lastRequest = {{"filename", file.filename}, {"type", file.content_type},
                           {"image", file.content == MediaTools::base64Decode(kTinyPngB64)}};
            for (const auto* key : {"model", "prompt", "response_format", "size", "n"})
                lastRequest[key] = req.form.get_field(key);
            ++transformCalls;
            res.status = generateStatus;
            res.set_content(generateBody, "application/json");
        });
        srv.Post("/api/v1/images/upscale", [this](const httplib::Request& req, httplib::Response& res) {
            lastAuth = req.get_header_value("Authorization");
            lastRequest = json::parse(req.body, nullptr, false);
            ++transformCalls;
            res.status = generateStatus;
            res.set_content(generateBody, "application/json");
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

namespace {

class AudioGenerationTest : public ::testing::Test {
protected:
    Dir home;
    ScopedEnvVar root{"GAIA_HOME", home.path.u8string()};
    ScopedEnvVar config{"GAIA_CONFIG_DIR", ""};
    ScopedEnvVar configFile{"GAIA_CONFIG_FILE", ""};
    httplib::Server server;
    std::thread worker;
    ToolRegistry tools;
    std::string wav = std::string("RIFF") + std::string(4, '\0') + "WAVE" + std::string(40, '\0');
    std::string contentType = "audio/wav";
    json sent;
    std::string passage;
    bool voiceInstalled = true;
    bool changeRate = false;
    int speechStatus = 200;
    std::string speechBytes = std::string(48000, 'A');
    std::string speechType = "audio/l16;rate=24000";
    std::string auth;
    bool cancel = false;
    std::atomic<int> requests{0};
    fs::path competing;
    std::shared_ptr<int> slot = std::make_shared<int>(0);

    void SetUp() override {
        server.Get("/api/v1/models", [this](const httplib::Request& req, httplib::Response& res) {
            if (req.get_param_value("show_all") == "true") {
                const json voice = {{"id", "kokoro-v1"}, {"labels", {"tts"}}, {"downloaded", voiceInstalled}};
                res.set_content(json{{"data", json::array({voice})}}.dump(), "application/json");
                return;
            }
            res.set_content(R"({"data":[
                {"id":"ACE-Step-Music","recipe":"acestep","labels":["audio-generation"]},
                {"id":"ThinkSound-SFX","recipe":"thinksound","labels":["audio-generation"]},
                {"id":"other","recipe":"openmoss","labels":["audio-generation"]},
                {"id":"missing","recipe":"acestep","labels":["audio-generation"],"downloaded":false},
                {"id":"text","recipe":"llamacpp","labels":["llm"]}]})", "application/json");
        });
        server.Post("/api/v1/audio/speech", [this](const httplib::Request& req, httplib::Response& res) {
            ++requests;
            sent = json::parse(req.body);
            auth = req.get_header_value("Authorization");
            EXPECT_GT(slot.use_count(), 1);
            res.status = speechStatus;
            res.set_content(speechBytes, changeRate && requests > 1 ? "audio/l16;rate=16000" : speechType);
        });
        server.Post("/api/v1/audio/generations", [this](const httplib::Request& req, httplib::Response& res) {
            ++requests;
            sent = json::parse(req.body);
            auth = req.get_header_value("Authorization");
            EXPECT_GT(slot.use_count(), 1);
            for (const auto& entry : fs::directory_iterator(home.path / "cache" / "audio" / "generations")) {
                if (entry.path().extension() == ".wav") EXPECT_GT(entry.file_size(), 0u);
            }
            if (!competing.empty()) std::ofstream(competing) << "other";
            res.set_content(wav, contentType);
        });
        const int port = server.bind_to_any_port("127.0.0.1");
        ASSERT_GT(port, 0);
        worker = std::thread([this] { server.listen_after_bind(); });
        server.wait_until_ready();
        MediaToolsOptions opts;
        opts.enableAudioGeneration = true;
        opts.chatEndpoint = [port] { return MediaEndpoint{"http://127.0.0.1:" + std::to_string(port) + "/api/v1", "key"}; };
        opts.checkPath = [this](const std::string& p) {
            return fs::u8path(p).parent_path() == home.path ? "" : "Outside allowed folders";
        };
        opts.holdModel = [this](const std::string&) { return cancel ? nullptr : slot; };
        opts.rewriteForListening = [this](const std::string& text) {
            passage = text;
            return "The total is 42.";
        };
        MediaTools::registerAll(tools, opts);
    }

    void TearDown() override {
        server.stop();
        if (worker.joinable()) worker.join();
    }

    void approve() {
        tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    }
};

#if defined(_WIN32) || defined(__linux__)
TEST_F(AudioGenerationTest, DictatesWordBodyWithoutLetterheadOrPageNumber) {
    const auto source = home.path / "letter.docx";
    std::ofstream(source, std::ios::binary) << testsupport::buildStoredZip({
        {"word/document.xml", R"(<w:document><w:body><w:p><w:r><w:t>Header: Welcome.</w:t></w:r></w:p>
            <w:p><w:r><w:t>Footer: Goodbye.</w:t></w:r></w:p><w:sectPr>
            <w:headerReference w:type="default" r:id="h"/>
            <w:footerReference w:type="default" r:id="f"/></w:sectPr></w:body></w:document>)"},
        {"word/_rels/document.xml.rels", R"(<Relationships>
            <Relationship Id="h" Target="h.xml"
                Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header"/>
            <Relationship Id="f" Target="f.xml"
                Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer"/>
            </Relationships>)"},
        {"word/h.xml", "<w:hdr><w:p><w:r><w:t>https://example.org INV-487</w:t></w:r></w:p></w:hdr>"},
        {"word/f.xml", "<w:ftr><w:p><w:r><w:t>1</w:t></w:r></w:p></w:ftr>"}});
    approve();
    auto result = tools.executeTool("dictate_document", {{"file_path", source.u8string()}, {"audio_format", "wav"}});
    ASSERT_EQ(result.value("status", ""), "success") << result;
    EXPECT_EQ(result["form"], "as_written");
    EXPECT_TRUE(passage.empty());
    EXPECT_EQ(sent["input"], "Header: Welcome.\nFooter: Goodbye.");
}

TEST_F(AudioGenerationTest, DictatesAsWrittenOnlyAfterApprovalAndRejectsBadSelections) {
    const auto source = home.path / "report.txt";
    std::ofstream(source) << "The total is 42.";
    json args = {{"file_path", source.u8string()}, {"audio_format", "wav"}};
    tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    EXPECT_EQ(tools.executeTool("dictate_document", args)["status"], "denied");
    EXPECT_EQ(requests, 0);
    tools.forgetDeclinedCalls();
    approve();
    auto result = tools.executeTool("dictate_document", args);
    ASSERT_EQ(result.value("status", ""), "success") << result;
    EXPECT_EQ(result["form"], "as_written");
    EXPECT_EQ(result["size_bytes"], 48044);
    EXPECT_EQ(sent["input"], "The total is 42.");
    EXPECT_TRUE(passage.empty());
    args["pages"] = "2-4";
    EXPECT_EQ(tools.executeTool("dictate_document", args)["status"], "error");
    args.erase("pages");
    args["file_path"] = (home.path.parent_path() / "private.txt").u8string();
    EXPECT_NE(tools.executeTool("dictate_document", args).value("error", "").find("Outside"), std::string::npos);
    args["file_path"] = source.u8string();
    std::ofstream(source) << std::string(120001, 'a');
    EXPECT_EQ(tools.executeTool("dictate_document", args)["status"], "error");
    EXPECT_EQ(requests, 1);
}

#ifdef __linux__
TEST_F(AudioGenerationTest, DictationSaysWhichDamagedPagesAreNotInTheRecording) {
    testsupport::EnvGuard path("PATH");
    path.set("/nonexistent-gaia-test");
    approve();
    const auto source = home.path / "report.pdf";
    std::ofstream(source, std::ios::binary) << gaia::test::pdfWithDamagedPages(4, {3}, {}, {}, {2});
    json args = {{"file_path", source.u8string()}, {"audio_format", "wav"}, {"form", "as_written"}};
    auto result = tools.executeTool("dictate_document", args);
    ASSERT_EQ(result.value("status", ""), "success") << result;
    EXPECT_NE(result.value("pages_left_out", "").find("page 3 is damaged"), std::string::npos) << result;
    EXPECT_NE(result.value("pages_partly_read", "").find("page 2 is damaged"), std::string::npos) << result;
    args["pages"] = "1-2";
    EXPECT_FALSE(tools.executeTool("dictate_document", args).contains("pages_left_out"));
    args["pages"] = "4";
    EXPECT_FALSE(tools.executeTool("dictate_document", args).contains("pages_partly_read"));
    args["pages"] = "3";
    result = tools.executeTool("dictate_document", args);
    EXPECT_NE(result.value("error", "").find("page 3 is damaged"), std::string::npos) << result;
}
#endif

TEST_F(AudioGenerationTest, DictationRewritesTablesAndReportsOmittedFigures) {
    MediaUndo undo(tools, home.path);
    approve();
    const auto source = home.path / "report.md";
    const auto script = home.path / "report.script.md";
    std::ofstream(source) << "|Year|Total|\n|2025|42|";
    json args = {{"file_path", source.u8string()}, {"audio_format", "wav"}, {"output_path", home.path.u8string()}};
    voiceInstalled = false;
    EXPECT_EQ(tools.executeTool("dictate_document", args)["status"], "error");
    EXPECT_TRUE(passage.empty());
    voiceInstalled = true;
    auto result = tools.executeTool("dictate_document", args);
    ASSERT_EQ(result.value("status", ""), "success") << result;
    EXPECT_EQ(result["form"], "listening");
    EXPECT_NE(passage.find("2025"), std::string::npos);
    EXPECT_EQ(sent["input"], "The total is 42.");
    EXPECT_EQ(result["saved_to"], (home.path / "report.wav").u8string());
    EXPECT_EQ(result["script_path"], script.u8string());
    EXPECT_NE(result.value("figures_left_out", "").find("2025"), std::string::npos);
    EXPECT_EQ(result.value("figures_left_out", "").find("42"), std::string::npos);
    std::ifstream input(script);
    EXPECT_EQ(std::string((std::istreambuf_iterator<char>(input)), {}), "The total is 42.");
    args["output_path"] = (home.path / "report.mp3").u8string();
    EXPECT_EQ(tools.executeTool("dictate_document", args)["status"], "error");
    EXPECT_EQ(requests, 1);
    const auto audio = fs::u8path(result.at("audio_path").get<std::string>());
    auto cachedScript = audio;
    cachedScript.replace_extension(".script.md");
    undo.expectFiles({{audio, "dictate_document"}, {home.path / "report.wav", "dictate_document"},
                      {cachedScript, "dictate_document"}, {script, "dictate_document"}});
}

TEST_F(AudioGenerationTest, SpeechJoinsUtf8ChunksWithSavedSettingsInOnePlayableWave) {
    std::ofstream(home.path / "config.json") << R"({"read_aloud_voice":"bf_emma","read_aloud_speed":125})";
    const auto first = std::string(1799, 'a') + "\xe2\x82\xac";
    auto result = tools.executeTool("text_to_speech", {{"text", first + " last."}});
    ASSERT_EQ(result.value("status", ""), "success") << result;
    EXPECT_EQ(result["chunks"], 2);
    EXPECT_EQ(requests, 2);
    EXPECT_EQ(auth, "Bearer key");
    EXPECT_EQ(sent, (json{{"input", "last."}, {"model", "kokoro-v1"}, {"response_format", "pcm"},
                          {"voice", "bf_emma"}, {"speed", 1.25}}));
    EXPECT_EQ(result["duration_seconds"], 2);
    std::ifstream input(fs::u8path(result.at("audio_path").get<std::string>()), std::ios::binary);
    std::string bytes((std::istreambuf_iterator<char>(input)), {});
    ASSERT_EQ(bytes.size(), 96044u);
    EXPECT_EQ(bytes.substr(0, 4), "RIFF");
    EXPECT_EQ(bytes.substr(8, 8), "WAVEfmt ");
    EXPECT_EQ(bytes.substr(24, 4), std::string("\xc0\x5d\x00\x00", 4));
    EXPECT_EQ(bytes.substr(40, 4), std::string("\x00\x77\x01\x00", 4));
    EXPECT_EQ(bytes.substr(44), speechBytes + speechBytes);
}

TEST_F(AudioGenerationTest, SpeechMp3CopyNeedsApprovalAndPreservesExistingFiles) {
    MediaUndo undo(tools, home.path);
    const auto out = home.path / "voice.mp3";
    json args = {{"text", "Hello"}, {"output_path", out.u8string()}, {"voice", "am_michael"}, {"speed", 0.75}};
    tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    EXPECT_EQ(tools.executeTool("text_to_speech", args)["status"], "denied");
    EXPECT_EQ(requests, 0);
    approve();
    args["text"] = std::string(1801, 'b');
    const std::string frame = std::string("\xff\xfb\x90\x00", 4) + std::string(413, 'm');
    speechBytes = std::string("ID3") + std::string(7, '\0') + frame + "TAG" + std::string(125, '\0');
    speechType = "audio/mpeg";
    auto result = tools.executeTool("text_to_speech", args);
    ASSERT_EQ(result.value("status", ""), "success") << result;
    EXPECT_EQ(result["saved_to"], out.u8string());
    EXPECT_EQ(result["format"], "mp3");
    EXPECT_EQ(sent["response_format"], "mp3");
    EXPECT_EQ(sent["voice"], "am_michael");
    std::ifstream input(out, std::ios::binary);
    EXPECT_EQ(std::string((std::istreambuf_iterator<char>(input)), {}), frame + frame);
    EXPECT_EQ(tools.executeTool("text_to_speech", args)["status"], "error");
    EXPECT_EQ(requests, 2);
    undo.expectFiles({{fs::u8path(result.at("audio_path").get<std::string>()), "text_to_speech"},
                      {out, "text_to_speech"}});
}

TEST_F(AudioGenerationTest, SpeechRefusesMissingModelsInvalidSettingsAndRemoteEndpoints) {
    approve();
    for (const json& args : std::vector<json>{{{"text", " "}}, {{"text", "ok"}, {"voice", "bogus"}},
             {{"text", "ok"}, {"speed", 2.01}}, {{"text", "ok"}, {"output_path", "test.exe"}},
             {{"text", "ok"}, {"output_path", (home.path.parent_path() / "outside.wav").u8string()}}})
        EXPECT_EQ(tools.executeTool("text_to_speech", args)["status"], "error") << args;
    cancel = true;
    EXPECT_EQ(tools.executeTool("text_to_speech", {{"text", "cancel"}})["status"], "error");
    cancel = false;
    voiceInstalled = false;
    EXPECT_EQ(tools.executeTool("text_to_speech", {{"text", "missing"}})["status"], "error");
    EXPECT_EQ(requests, 0);
    ToolRegistry other;
    MediaToolsOptions opts;
    opts.enableAudioGeneration = true;
    opts.chatEndpoint = [] { return MediaEndpoint{"https://example.invalid/api/v1", "secret"}; };
    MediaTools::registerAll(other, opts);
    auto refused = other.executeTool("text_to_speech", {{"text", "private"}});
    EXPECT_NE(refused.value("error", "").find("local Lemonade"), std::string::npos);
}

TEST_F(AudioGenerationTest, InvalidSpeechNeverPublishesPartialFilesOrLeaksServerErrors) {
    approve();
    auto fails = [&](const std::string& text, const std::string& ext) {
        auto result = tools.executeTool("text_to_speech", {{"text", text},
            {"output_path", (home.path / ("copy." + ext)).u8string()}});
        EXPECT_EQ(result.value("status", ""), "error") << result;
        EXPECT_EQ(result.dump().find("secret"), std::string::npos);
        EXPECT_TRUE(fs::is_empty(home.path / "cache" / "audio" / "generations"));
        EXPECT_FALSE(fs::exists(home.path / ("copy." + ext)));
    };
    changeRate = true;
    fails(std::string(1801, 'x'), "wav");
    changeRate = false;
    speechBytes = "odd";
    fails("hello", "wav");
    speechBytes = "xx";
    fails("one two three four five six seven eight nine ten", "wav");
    speechType = "audio/mpeg";
    speechBytes = std::string("\xff\xfb\x90\x00", 4);
    fails("hello", "mp3");
    speechStatus = 401;
    speechBytes = "secret";
    fails("private", "wav");
}
#endif

TEST_F(AudioGenerationTest, FiltersModelsAndGeneratesMusicWithoutDownloading) {
    auto list = tools.executeTool("list_audio_generation_models", json::object());
    ASSERT_EQ(list.at("models").size(), 3u);
    const auto result = tools.executeTool("generate_music",
        {{"prompt", "strings"}, {"duration", 4.5}, {"steps", 5}, {"lyrics", "hello"}, {"vocal_language", "en"}});
    ASSERT_EQ(result.at("status"), "success") << result;
    EXPECT_EQ(sent.at("model"), "ACE-Step-Music");
    EXPECT_EQ(sent.at("lyrics"), "hello");
    EXPECT_EQ(sent.at("vocal_language"), "en");
    EXPECT_EQ(sent.at("duration"), 4.5);
    EXPECT_EQ(sent.at("response_format"), "wav");
    EXPECT_EQ(auth, "Bearer key");
    EXPECT_EQ(slot.use_count(), 1);
    const auto path = fs::u8path(result.at("audio_path").get<std::string>());
    EXPECT_EQ(path.parent_path(), fs::canonical(home.path / "cache" / "audio" / "generations"));
    EXPECT_EQ(fs::file_size(path), wav.size());
}

TEST_F(AudioGenerationTest, RefusesUnsupportedRecipesArgumentsAndCancelledCallsBeforeGeneration) {
    for (const auto& args : {json{{"model", "missing"}}, json{{"model", "other"}}, json{{"duration", -1}},
                             json{{"cfg", 1}}, json{{"steps", 0}}}) {
        auto a = args;
        a["prompt"] = "music";
        EXPECT_EQ(tools.executeTool("generate_music", a)["status"], "error");
    }
    EXPECT_EQ(tools.executeTool("generate_sound_effect", {{"model", "other"}, {"cfg", 2}, {"prompt", "thud"}})["status"], "error");
    cancel = true;
    EXPECT_EQ(tools.executeTool("generate_music", {{"prompt", "stop"}})["status"], "error");
    EXPECT_EQ(requests.load(), 0);
}

TEST_F(AudioGenerationTest, ConfinesAndExclusivelyCreatesApprovedCopies) {
    MediaUndo undo(tools, home.path);
    const auto path = home.path / "note.wav";
    const json args = {{"prompt", "rain"}, {"save_to", path.u8string()}, {"cfg", 2.1}, {"seed", 5}};
    tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    EXPECT_EQ(tools.executeTool("generate_sound_effect", args)["status"], "denied");
    EXPECT_EQ(requests.load(), 0);
    approve();
    EXPECT_TRUE(tools.executeTool("generate_sound_effect", args).value("already_declined", false));
    tools.forgetDeclinedCalls();  // new conversation
    for (const std::string& bad : {std::string("relative.wav"), (home.path.parent_path() / "outside.wav").u8string()}) {
        EXPECT_EQ(tools.executeTool("generate_sound_effect", {{"prompt", "rain"}, {"save_to", bad}})["status"], "error");
    }
    EXPECT_EQ(requests.load(), 0);
    const auto result = tools.executeTool("generate_sound_effect", args);
    ASSERT_EQ(result.at("status"), "success") << result;
    EXPECT_EQ(result.at("saved_to"), path.u8string());
    EXPECT_EQ(sent.at("model"), "ThinkSound-SFX");
    EXPECT_EQ(sent.at("cfg"), 2.1);
    EXPECT_EQ(sent.at("seed"), 5);
    EXPECT_FALSE(sent.contains("save_to"));
    EXPECT_EQ(fs::file_size(path), wav.size());
    EXPECT_EQ(tools.executeTool("generate_sound_effect", args)["status"], "error");
    EXPECT_EQ(requests.load(), 1);
    competing = home.path / "race.wav";
    auto raced = tools.executeTool("generate_music", {{"prompt", "harp"}, {"save_to", competing.u8string()}});
    EXPECT_TRUE(raced.contains("copy_not_saved")) << raced;
    EXPECT_TRUE(fs::is_regular_file(fs::u8path(raced.at("audio_path").get<std::string>())));
    EXPECT_EQ(fs::file_size(competing), 5u);
    undo.expectFiles({{fs::u8path(result.at("audio_path").get<std::string>()), "generate_sound_effect"},
                      {path, "generate_sound_effect"},
                      {fs::u8path(raced.at("audio_path").get<std::string>()), "generate_music"}});
}

TEST_F(AudioGenerationTest, RejectsBrokenResponsesAndCleansTheCache) {
    MediaUndo undo(tools, home.path);
    contentType = "application/json";
    EXPECT_EQ(tools.executeTool("generate_music", {{"prompt", "test"}})["status"], "error");
    contentType = "audio/wav";
    wav.resize(18);
    EXPECT_EQ(tools.executeTool("generate_music", {{"prompt", "test"}})["status"], "error");
    wav.assign(50, 'x');
    EXPECT_EQ(tools.executeTool("generate_music", {{"prompt", "test"}})["status"], "error");
    EXPECT_TRUE(fs::is_empty(home.path / "cache" / "audio" / "generations"));
    undo.expectFiles({});
}

}  // namespace

TEST(MediaToolsTest, ImageSettingsComeFromAnExpandedConfigFile) {
    Dir home;
    ScopedEnvVar envBase("GAIA_TEST_MEDIA_BASE", home.path.u8string());
    ScopedEnvVar envHome("GAIA_HOME", "");
    ScopedEnvVar envCfgDir("GAIA_CONFIG_DIR", "$GAIA_TEST_MEDIA_BASE/cfg");
    ScopedEnvVar envCfgFile("GAIA_CONFIG_FILE", "${GAIA_TEST_MEDIA_BASE}/mine.json");
    std::ofstream(home.path / "mine.json") << json{{"image_model", "Z-Image-Turbo"}}.dump();

    EXPECT_EQ(MediaTools::loadImageSettingsFromConfig().model, "Z-Image-Turbo");
    EXPECT_EQ(fs::u8path(MediaTools::defaultImageOutputDir()), home.path / "cfg" / "cache" / "sd" / "images");
}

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
    std::function<void()> clearImages;
    MediaTools::registerAll(reg, o, clearImages);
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

    EXPECT_EQ(reg.executeTool("generate_image", json{{"prompt", ""}})["status"], "error");
    const auto all = reg.executeTool("get_generation_history", json::object());
    EXPECT_EQ(all.at("total_generations"), 2);
    EXPECT_EQ(all.at("showing"), 2);
    EXPECT_EQ(all.at("generations").at(0).at("image_path"), saved);
    const auto last = reg.executeTool("get_generation_history", json{{"limit", 1}});
    EXPECT_EQ(last.at("total_generations"), 2);
    EXPECT_EQ(last.at("showing"), 1);
    EXPECT_EQ(last.at("generations").at(0).at("seed"), 42);
    EXPECT_TRUE(last.at("generations").at(0).contains("created_at"));
    EXPECT_TRUE(reg.executeTool("get_generation_history", json{{"limit", -1}}).contains("error"));

    ToolRegistry other;
    MediaTools::registerAll(other, o);
    EXPECT_EQ(other.executeTool("get_generation_history", json::object())["total_generations"], 0);
    ASSERT_TRUE(clearImages);
    clearImages();
    EXPECT_EQ(reg.executeTool("get_generation_history", json::object())["total_generations"], 0);
    EXPECT_TRUE(fs::is_regular_file(savedPath));
}

TEST(MediaToolsTest, ImageEditingRespectsLocalModelsPermissionsAndBatchIntegrity) {
    testsupport::ScopedHome home;
    const auto source = home.path() / "photo.png";
    const auto out = home.path() / "outputs";
    const auto png = MediaTools::base64Decode(kTinyPngB64);
    std::ofstream(source, std::ios::binary) << png;
    const auto read = [](const fs::path& file) {
        std::ifstream stream(file, std::ios::binary);
        return std::string(std::istreambuf_iterator<char>(stream), {});
    };
    ImageMockServer server;
    auto& models = server.modelsBody["data"];
    models.at(1)["downloaded"] = true;
    auto& editor = models.back();
    editor["downloaded"] = true;
    bool remote = false, blocked = true, approved = false, cancel = false;
    MediaToolsOptions options;
    options.chatEndpoint = [&] {
        return MediaEndpoint{remote ? "https://example.invalid/api/v1" : server.url(), "test-key"};
    };
    options.imageOutputDir = [&] { return out.u8string(); };
    options.checkDocument = [&](const std::string& path) {
        EXPECT_EQ(fs::u8path(path), source);
        return blocked ? "read scope denied" : "";
    };
    options.enableImageTools = true;
    ToolRegistry defaults;
    MediaTools::registerAll(defaults, options);
    EXPECT_FALSE(defaults.hasTool("edit_image"));
    EXPECT_FALSE(defaults.hasTool("upscale_image"));
    options.enableImageEditing = true;
    options.enableImageTools = false;
    ToolRegistry disabled;
    MediaTools::registerAll(disabled, options);
    EXPECT_FALSE(disabled.hasTool("edit_image"));
    EXPECT_FALSE(disabled.hasTool("upscale_image"));

    options.enableImageTools = true;
    options.cancelled = [&] { return cancel; };
    ToolRegistry tools;
    std::function<void()> clear;
    MediaTools::registerAll(tools, options, clear);
    int approvals = 0;
    tools.setConfirmCallback([&](const std::string& name, const json&) {
        ++approvals;
        EXPECT_TRUE(name == "edit_image" || name == "upscale_image");
        return approved ? ToolConfirmResult::ALLOW_ONCE : ToolConfirmResult::DENY;
    });
    const json upscale = {{"image_path", "~/photo.png"}};
    const json edit = {{"image_path", "~/photo.png"}, {"prompt", "lighten the sky"}, {"size", "512x512"}, {"n", 2}};
    const auto summary = approvalSummary("edit_image", edit);
    for (const auto* piece : {"photo.png", "Flux-2-Klein-4B", "2 edited images", "lighten the sky"})
        EXPECT_NE(summary.find(piece), std::string::npos) << summary;
    EXPECT_NE(approvalSummary("upscale_image", upscale).find("RealESRGAN-x4plus"), std::string::npos);
    const auto rejected = [&](const json& args) {
        const auto result = tools.executeTool("edit_image", args);
        EXPECT_TRUE(result.contains("error")) << result;
        EXPECT_EQ(server.transformCalls.load(), 0);
    };
    rejected(edit);
    EXPECT_EQ(approvals, 1);
    approved = true;
    tools.forgetDeclinedCalls();
    rejected(edit);
    blocked = false;
    for (const json& change : std::vector<json>{{{"n", 0}}, {{"n", true}}, {{"n", 11}}, {{"size", "-1x2"}},
                                                {{"size", "8192x8192"}}, {{"prompt", " "}}, {{"model", "RealESRGAN-x4plus"}},
                                                {{"model", "not-installed"}}}) {
        auto args = edit;
        args.update(change);
        rejected(args);
    }
    remote = true;
    rejected(edit);
    remote = false;
    editor["cloud_provider"] = "hosted";
    rejected(edit);
    editor["cloud_provider"] = nullptr;
    models.at(1)["cloud_provider"] = "hosted";
    EXPECT_TRUE(tools.executeTool("upscale_image", upscale).contains("error"));
    EXPECT_EQ(server.transformCalls.load(), 0);
    models.at(1)["cloud_provider"] = "";
    editor["recipe"] = "cloud";
    rejected(edit);
    editor["recipe"] = "sd-cpp";
    editor["downloaded"] = false;
    rejected(edit);
    editor["downloaded"] = true;
    cancel = true;
    rejected(edit);
    cancel = false;
    EXPECT_FALSE(fs::exists(out));

    const auto callsBefore = approvals;
    MediaUndo undo(tools, home.path());
    const auto upscaled = tools.executeTool("upscale_image", upscale);
    ASSERT_EQ(upscaled.at("status"), "success") << upscaled;
    EXPECT_EQ(server.transformCalls.load(), 1);
    EXPECT_EQ(server.lastRequest, (json{{"image", kTinyPngB64}, {"model", "RealESRGAN-x4plus"}}));
    EXPECT_EQ(server.lastAuth, "Bearer test-key");
    const auto first = fs::u8path(upscaled.at("image_path").get<std::string>());
    EXPECT_EQ(read(first), png);
    EXPECT_NE(first, source);

    json reply = {{"data", json::array({{{"b64_json", kTinyPngB64}}, {{"b64_json", "bm90IGFuIGltYWdl"}}})}};
    server.generateBody = reply.dump();
    const auto broken = tools.executeTool("edit_image", edit);
    EXPECT_TRUE(broken.contains("error")) << broken;
    EXPECT_EQ(std::distance(fs::directory_iterator(out), fs::directory_iterator{}), 1);
    EXPECT_EQ(tools.executeTool("get_generation_history", json::object())["total_generations"], 1);
    reply["data"][1]["b64_json"] = kTinyPngB64;
    server.generateBody = reply.dump();
    const auto edited = tools.executeTool("edit_image", edit);
    ASSERT_EQ(edited.at("status"), "success") << edited;
    EXPECT_EQ(approvals, callsBefore + 3);
    EXPECT_EQ(server.transformCalls.load(), 3);
    EXPECT_EQ(server.lastAuth, "Bearer test-key");
    EXPECT_EQ(server.lastRequest, (json{{"model", "Flux-2-Klein-4B"}, {"prompt", "lighten the sky"},
                                        {"image", true}, {"filename", "image.png"}, {"type", "image/png"},
                                        {"size", "512x512"}, {"n", "2"}, {"response_format", "b64_json"}}));
    ASSERT_EQ(edited.at("count"), 2);
    ASSERT_EQ(edited.at("image_paths").size(), 2u);
    EXPECT_NE(edited.at("image_paths")[0], edited.at("image_paths")[1]);
    for (const auto& name : edited.at("image_paths")) {
        const auto file = fs::u8path(name.get<std::string>());
        EXPECT_EQ(file.parent_path(), fs::canonical(out));
        EXPECT_EQ(read(file), png);
    }
    EXPECT_EQ(read(source), png);
    undo.expectFiles({{first, "upscale_image"},
                      {fs::u8path(edited.at("image_paths")[0].get<std::string>()), "edit_image"},
                      {fs::u8path(edited.at("image_paths")[1].get<std::string>()), "edit_image"}});
    EXPECT_EQ(tools.executeTool("get_generation_history", json::object())["total_generations"], 2);
    clear();
    EXPECT_EQ(tools.executeTool("get_generation_history", json::object())["total_generations"], 0);
    EXPECT_EQ(read(first), png);
}

TEST(MediaToolsTest, UndoDoesNotClaimAnImageEditedWhileTheNextResultIsSaved) {
    Dir d;
    const auto source = d.path / "photo.png";
    const auto out = d.path / "outputs";
    const auto png = MediaTools::base64Decode(kTinyPngB64);
    std::ofstream(source, std::ios::binary) << png;
    ImageMockServer server;
    server.modelsBody["data"].back()["downloaded"] = true;
    server.generateBody = json{{"data", json::array({{{"b64_json", kTinyPngB64}}, {{"b64_json", kTinyPngB64}}})}}.dump();
    MediaToolsOptions opts;
    opts.enableImageTools = opts.enableImageEditing = true;
    opts.chatEndpoint = [&] { return MediaEndpoint{server.url(), "test-key"}; };
    opts.imageOutputDir = [&] { return out.u8string(); };
    const auto caller = std::this_thread::get_id();
    const std::string edited(png.size(), 'u');  // Same size, different bytes.
    fs::path changed;
    opts.cancelled = [&] {
        if (std::this_thread::get_id() == caller && changed.empty() && fs::is_directory(out) && !fs::is_empty(out)) {
            changed = fs::directory_iterator(out)->path();
            std::ofstream(changed, std::ios::binary) << edited;
        }
        return false;
    };
    ToolRegistry tools;
    MediaTools::registerAll(tools, opts);
    tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    MediaUndo undo(tools, d.path);
    const auto result = tools.executeTool("edit_image", {{"image_path", source.u8string()}, {"prompt", "test"},
                                                         {"size", "512x512"}, {"n", 2}});
    ASSERT_EQ(result.at("status"), "success") << result;
    ASSERT_TRUE(result.contains("undo_warning")) << result;
    ASSERT_EQ(fs::canonical(changed).u8string(), result.at("image_paths")[0]);
    EXPECT_EQ(MediaUndo::bytes(changed), edited);
    undo.turn->finish();
    const auto history = fs::u8path(undo.turn->directory());
    const auto manifest = json::parse(MediaUndo::bytes(history / "manifest.json"));
    EXPECT_EQ(manifest.at("untracked").at(0).at("kind"), "edit_image");
    ASSERT_EQ(manifest.at("files").size(), 1u);
    const auto& kept = manifest.at("files").front();
    EXPECT_EQ(kept.at("path"), result.at("image_paths")[1]);
    EXPECT_EQ(kept.at("after_sha256"), MediaUndo::checksum(png));
    EXPECT_EQ(std::distance(fs::directory_iterator(history / "blobs"), fs::directory_iterator{}), 1);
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
