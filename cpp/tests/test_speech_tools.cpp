// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/speech_tools.h>
#include <gaia/tool_registry.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <thread>

#include "support/mock_llm_server.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

// One MPEG-1 Layer III frame, 128 kbps at 44.1 kHz: 417 bytes, 1152 samples.
std::string mp3Frame() {
    std::string f(417, '\0');
    f[0] = static_cast<char>(0xFF);
    f[1] = static_cast<char>(0xFB);
    f[2] = static_cast<char>(0x90);
    f[3] = static_cast<char>(0x00);
    return f;
}

// A Lemonade with the Kokoro voice: a catalog and /audio/speech that answers with
// one second of silence per request, as PCM or MP3.
struct SpeechServer {
    httplib::Server srv;
    std::thread t;
    int port = 0;
    bool downloaded = true;
    bool listed = true;
    std::atomic<int> speechCalls{0};
    std::vector<json> bodies;
    std::string lastAuth;
    SpeechServer() {
        srv.Get("/api/v1/models", [this](const httplib::Request&, httplib::Response& res) {
            json data = json::array({{{"id", "Gemma-4-E4B-it-GGUF"}, {"labels", {"vision"}}, {"downloaded", true}}});
            if (listed) data.push_back({{"id", "kokoro-v1"}, {"labels", {"tts"}}, {"downloaded", downloaded}, {"size", 0.34}});
            res.set_content(json{{"data", data}}.dump(), "application/json");
        });
        srv.Post("/api/v1/audio/speech", [this](const httplib::Request& req, httplib::Response& res) {
            ++speechCalls;
            lastAuth = req.get_header_value("Authorization");
            const json body = json::parse(req.body);
            bodies.push_back(body);
            if (body.value("response_format", "") == "mp3") {
                std::string frames;
                for (int i = 0; i < 39; ++i) frames += mp3Frame();  // ~1 s
                res.set_content(frames, "audio/mpeg");
            } else {
                res.set_content(std::string(48000, '\0'), "audio/l16;rate=24000");  // 1 s
            }
        });
        port = srv.bind_to_any_port("127.0.0.1");
        t = std::thread([this] { srv.listen_after_bind(); });
        while (!srv.is_running()) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    ~SpeechServer() {
        srv.stop();
        t.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port) + "/api/v1"; }
};

struct Dir {
    fs::path path;
    Dir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / ("gaia-speech-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~Dir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

std::string readFile(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

struct Harness {
    SpeechServer server;
    Dir dir;
    ToolRegistry reg;
    SpeechToolsOptions opts;
    std::vector<std::string> progress;
    Harness() {
        reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
        opts.endpoint = [this] { return MediaEndpoint{server.url(), "k-1"}; };
        opts.audioFolder = [this] { return (dir.path / "gaia" / "cache" / "audio" / "generations").u8string(); };
        opts.savedVoice = [] { return std::make_pair(std::string("bm_george"), 1.25); };
        opts.checkPath = [this](const std::string& p) {
            return p.rfind(dir.path.u8string(), 0) == 0 ? "" : std::string("Refused: outside the folders");
        };
        opts.progress = [this](const std::string& m) { progress.push_back(m); };
    }
    void registerTools() { SpeechTools::registerAll(reg, opts); }
};

}  // namespace

#if defined(_WIN32) || defined(__linux__)

TEST(SpeechToolsTest, TextToSpeechRecordsAWavInGaiasAudioFolderInTheSavedVoice) {
    Harness h;
    h.registerTools();
    ASSERT_TRUE(h.reg.hasTool("text_to_speech"));
    const json r = h.reg.executeTool("text_to_speech", json{{"text", "Hello there."}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    const fs::path audio = fs::u8path(r["audio_path"].get<std::string>());
    EXPECT_EQ(audio.parent_path(), h.dir.path / "gaia" / "cache" / "audio" / "generations");
    EXPECT_EQ(audio.extension(), ".wav");
    const std::string wav = readFile(audio);
    ASSERT_EQ(wav.size(), 44u + 48000u);
    EXPECT_EQ(wav.substr(0, 4), "RIFF");
    EXPECT_EQ(wav.substr(8, 8), "WAVEfmt ");
    EXPECT_EQ(static_cast<unsigned char>(wav[24]) | (static_cast<unsigned char>(wav[25]) << 8), 24000 & 0xFFFF);
    EXPECT_DOUBLE_EQ(r["duration_seconds"].get<double>(), 1.0);
    EXPECT_EQ(r["voice"], "bm_george");
    ASSERT_EQ(h.server.bodies.size(), 1u);
    EXPECT_EQ(h.server.bodies[0]["model"], "kokoro-v1");
    EXPECT_EQ(h.server.bodies[0]["voice"], "bm_george");
    EXPECT_DOUBLE_EQ(h.server.bodies[0]["speed"].get<double>(), 1.25);
    EXPECT_EQ(h.server.bodies[0]["response_format"], "pcm");
    EXPECT_EQ(h.server.lastAuth, "Bearer k-1");
}

TEST(SpeechToolsTest, AnOutputPathGetsACopyAndAsksFirst) {
    Harness h;
    h.registerTools();
    const ToolInfo* tool = h.reg.findTool("text_to_speech");
    ASSERT_NE(tool, nullptr);
    EXPECT_EQ(tool->policy, ToolPolicy::CONFIRM);
    EXPECT_FALSE(tool->needsConfirm(json{{"text", "hi"}}));
    EXPECT_TRUE(tool->needsConfirm(json{{"text", "hi"}, {"output_path", "x.mp3"}}));

    const fs::path out = h.dir.path / "out" / "hello.mp3";
    const json r = h.reg.executeTool("text_to_speech",
                                     json{{"text", "Hello there."}, {"output_path", out.u8string()}, {"voice", "af_sky"}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["saved_to"], out.u8string());
    EXPECT_EQ(r["format"], "mp3");
    EXPECT_EQ(readFile(out), readFile(fs::u8path(r["audio_path"].get<std::string>())));
    EXPECT_EQ(readFile(out).size(), 39u * 417u);
    EXPECT_EQ(h.server.bodies.back()["voice"], "af_sky");

    EXPECT_EQ(h.reg.executeTool("text_to_speech", json{{"text", "x"}, {"output_path", "/etc/x.wav"}})["status"], "error");
    EXPECT_EQ(h.reg.executeTool("text_to_speech",
                                json{{"text", "x"}, {"output_path", (h.dir.path / "x.ogg").u8string()}})["status"],
              "error");
}

TEST(SpeechToolsTest, ABadVoiceSpeedOrEmptyTextIsRefusedBeforeAnyRequest) {
    Harness h;
    h.registerTools();
    EXPECT_NE(h.reg.executeTool("text_to_speech", json{{"text", "hi"}, {"voice", "zz_nobody"}})["error"]
                  .get<std::string>()
                  .find("Unknown Kokoro voice"),
              std::string::npos);
    EXPECT_EQ(h.reg.executeTool("text_to_speech", json{{"text", "hi"}, {"speed", 3.0}})["status"], "error");
    EXPECT_EQ(h.reg.executeTool("text_to_speech", json{{"text", "   "}})["status"], "error");
    EXPECT_EQ(h.server.speechCalls.load(), 0);
}

TEST(SpeechToolsTest, AVoiceNotDownloadedOrNotListedIsNeverPulledMidChat) {
    Harness h;
    h.registerTools();
    h.server.downloaded = false;
    const json r = h.reg.executeTool("text_to_speech", json{{"text", "Hello."}});
    ASSERT_EQ(r["status"], "error");
    EXPECT_NE(r["error"].get<std::string>().find("is not downloaded (~0.34 GB)"), std::string::npos) << r.dump();
    EXPECT_NE(r["error"].get<std::string>().find("Read aloud"), std::string::npos);
    h.server.listed = false;
    EXPECT_NE(h.reg.executeTool("text_to_speech", json{{"text", "Hello."}})["error"].get<std::string>().find(
                  "no TTS model 'kokoro-v1'"),
              std::string::npos);
    EXPECT_EQ(h.server.speechCalls.load(), 0);
}

TEST(SpeechToolsTest, SpeechFarTooShortForItsWordsIsRefused) {
    Harness h;
    h.registerTools();
    std::string text;
    for (int i = 0; i < 40; ++i) text += "word ";
    const json r = h.reg.executeTool("text_to_speech", json{{"text", text}});  // 1 s for 40 words
    ASSERT_EQ(r["status"], "error");
    EXPECT_NE(r["error"].get<std::string>().find("cut off"), std::string::npos);
    EXPECT_TRUE(fs::is_empty(h.dir.path / "gaia" / "cache" / "audio" / "generations"));
}

TEST(SpeechToolsTest, DictateDocumentReadsATextFileAsWrittenIntoOneMp3) {
    Harness h;
    h.registerTools();
    const fs::path doc = h.dir.path / "walk.txt";
    std::ofstream(doc) << "The Long Walk\nIt rained.\n";
    const fs::path outDir = h.dir.path / "audio";
    fs::create_directories(outDir);
    const json r = h.reg.executeTool("dictate_document", json{{"file_path", doc.u8string()}, {"output_path", outDir.u8string()}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["form"], "as_written");
    EXPECT_EQ(r["form_reason"], "read as written; nothing in it needed rewording for the ear");
    EXPECT_EQ(r["format"], "mp3");
    EXPECT_EQ(r["saved_to"], (outDir / "walk.mp3").u8string());
    EXPECT_EQ(r["document"], "walk.txt");
    EXPECT_FALSE(r.contains("script_path"));
    ASSERT_EQ(h.server.bodies.size(), 1u);
    EXPECT_EQ(h.server.bodies[0]["input"], "The Long Walk. It rained.");
    EXPECT_EQ(fs::u8path(r["audio_path"].get<std::string>()).filename().u8string().rfind("dictation_walk_", 0), 0u);
    ASSERT_FALSE(h.progress.empty());
    EXPECT_EQ(h.progress.front(), "Reading walk.txt");
    EXPECT_EQ(h.progress.back(), "Recording about 1 min of audio: part 1 of 1");
}

TEST(SpeechToolsTest, DictateDocumentRewritesForListeningAndKeepsTheScript) {
    Harness h;
    std::vector<std::string> prompts;
    h.opts.ask = [&](const std::string&, const std::string& prompt) {
        prompts.push_back(prompt);
        return std::string("## Orders\n\nWrite to Jane at example dot com.");
    };
    h.registerTools();
    const fs::path doc = h.dir.path / "orders.md";
    std::ofstream(doc) << "# Orders\n\nWrite to jane@example.com.\n";
    const fs::path out = h.dir.path / "orders.wav";
    const json r = h.reg.executeTool("dictate_document", json{{"file_path", doc.u8string()}, {"output_path", out.u8string()}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["form"], "listening");
    EXPECT_EQ(r["form_reason"], "rewritten for listening because it has web or email addresses");
    EXPECT_EQ(r["format"], "wav");
    EXPECT_EQ(r["script_path"], (h.dir.path / "orders.script.md").u8string());
    EXPECT_EQ(readFile(h.dir.path / "orders.script.md"), "## Orders\n\nWrite to Jane at example dot com.\n");
    ASSERT_EQ(prompts.size(), 1u);
    EXPECT_EQ(h.server.bodies.back()["input"], "Orders. Write to Jane at example dot com.");
}

TEST(SpeechToolsTest, ListeningWithoutAChatModelIsRefusedButAsWrittenWorks) {
    Harness h;
    h.registerTools();
    const fs::path doc = h.dir.path / "orders.txt";
    std::ofstream(doc) << "Write to jane@example.com.\n";
    const json r = h.reg.executeTool("dictate_document", json{{"file_path", doc.u8string()}});
    ASSERT_EQ(r["status"], "error");
    EXPECT_NE(r["error"].get<std::string>().find("form='as_written'"), std::string::npos);
    const json w = h.reg.executeTool("dictate_document", json{{"file_path", doc.u8string()}, {"form", "as_written"}});
    ASSERT_EQ(w["status"], "success") << w.dump();
    EXPECT_EQ(w["form_reason"], "read as written, as asked; its web or email addresses are read out literally");
}

TEST(SpeechToolsTest, DictateDocumentRefusesWhatItCannotRead) {
    Harness h;
    h.registerTools();
    const fs::path sheet = h.dir.path / "data.xlsx";
    std::ofstream(sheet) << "PK";
    EXPECT_NE(h.reg.executeTool("dictate_document", json{{"file_path", sheet.u8string()}})["error"].get<std::string>().find(
                  "not a document GAIA can dictate"),
              std::string::npos);
    const fs::path empty = h.dir.path / "empty.txt";
    std::ofstream(empty) << "  \n";
    EXPECT_EQ(h.reg.executeTool("dictate_document", json{{"file_path", empty.u8string()}})["status"], "error");
    EXPECT_EQ(h.reg.executeTool("dictate_document", json{{"file_path", (h.dir.path / "none.txt").u8string()}})["status"],
              "error");
    EXPECT_EQ(h.reg.executeTool("dictate_document", json{{"file_path", "/etc/hostname"}})["status"], "error");
    EXPECT_EQ(h.server.speechCalls.load(), 0);
}

TEST(SpeechToolsTest, StopEndsADictationAndLeavesNoAudio) {
    Harness h;
    std::atomic<bool> stop{false};
    h.opts.cancelled = [&] { return stop.load(); };
    h.opts.progress = [&](const std::string& m) {
        if (m.find("part 1 of 2") != std::string::npos) stop = true;
    };
    h.registerTools();
    const fs::path doc = h.dir.path / "walk.md";
    std::ofstream(doc) << "# One\n\nIt rained.\n\n# Two\n\nIt cleared.\n";
    const json r = h.reg.executeTool("dictate_document", json{{"file_path", doc.u8string()}});
    EXPECT_EQ(r["status"], "cancelled") << r.dump();
    EXPECT_EQ(h.server.speechCalls.load(), 1);
    EXPECT_TRUE(fs::is_empty(h.dir.path / "gaia" / "cache" / "audio" / "generations"));
}

#endif

TEST(SpeechToolsTest, NotRegisteredWithoutAnEndpointOrWhereTheVoiceIsUnproven) {
    ToolRegistry reg;
    SpeechTools::registerAll(reg, SpeechToolsOptions{});
    EXPECT_FALSE(reg.hasTool("text_to_speech"));
    EXPECT_FALSE(reg.hasTool("dictate_document"));
#if defined(_WIN32) || defined(__linux__)
    EXPECT_EQ(SpeechTools::unofferedReason(), "");
#else
    EXPECT_NE(SpeechTools::unofferedReason().find("issues/8831"), std::string::npos);
#endif
}

TEST(SpeechToolsTest, Mp3FramesDropTagsAndAnInfoHeaderSoPiecesJoin) {
    std::string tagged = "ID3";
    tagged += std::string("\x04\x00\x00\x00\x00\x00\x05", 7);
    tagged += "abcde";
    std::string info = mp3Frame();
    info.replace(4 + 32, 4, "Info");
    const std::string body = mp3Frame() + mp3Frame();
    const auto [frames, seconds] = SpeechTools::mp3Frames(tagged + info + body + "TAG" + std::string(125, ' '));
    EXPECT_EQ(frames, body);
    EXPECT_NEAR(seconds, 2 * 1152.0 / 44100, 1e-9);
    EXPECT_THROW(SpeechTools::mp3Frames("not audio"), std::invalid_argument);
    EXPECT_THROW(SpeechTools::mp3Frames(mp3Frame().substr(0, 100)), std::invalid_argument);
}
