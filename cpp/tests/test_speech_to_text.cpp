// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <cmath>
#include <filesystem>
#include <fstream>

#include <gaia/speech_to_text.h>
#include <nlohmann/json.hpp>

using namespace gaia::asr;
using nlohmann::json;
namespace fs = std::filesystem;

namespace {

json fixture() {
    std::ifstream in(fs::path(GAIA_REPO_FIXTURES_DIR) / "speech_to_text_parity.json");
    if (!in) throw std::runtime_error("tests/fixtures/speech_to_text_parity.json is missing");
    return json::parse(in);
}

std::vector<Segment> segmentsFrom(const json& list) {
    return parseTranscript(json{{"segments", list}}, "m").segments;
}

json asJson(const std::vector<Segment>& segments) {
    json out = json::array();
    for (const Segment& s : segments) {
        json words = json::array();
        for (const Word& w : s.words) {
            words.push_back({{"word", w.word}, {"start", w.start}, {"end", w.end}, {"probability", w.probability}});
        }
        out.push_back({{"start", s.start}, {"end", s.end}, {"text", s.text}, {"words", words}});
    }
    return out;
}

// The same square wave gaiapy's fixture generator writes.
fs::path toneWav(const json& tone, const fs::path& dir) {
    std::string samples;
    for (const json& piece : tone) {
        const int seconds = piece[0].get<int>();
        const int amplitude = piece[1].get<int>();
        for (int i = 0; i < seconds * 16000; ++i) {
            const int16_t s = static_cast<int16_t>(i % 2 == 0 ? amplitude : -amplitude);
            samples += static_cast<char>(s & 0xFF);
            samples += static_cast<char>((s >> 8) & 0xFF);
        }
    }
    const fs::path raw = dir / "tone.raw";
    const fs::path wav = dir / "tone.wav";
    std::string head = "RIFF";
    const auto put32 = [&head](uint32_t v) {
        for (int i = 0; i < 4; ++i) head += static_cast<char>((v >> (8 * i)) & 0xFF);
    };
    const auto put16 = [&head](uint16_t v) {
        head += static_cast<char>(v & 0xFF);
        head += static_cast<char>(v >> 8);
    };
    put32(static_cast<uint32_t>(36 + samples.size()));
    head += "WAVEfmt ";
    put32(16);
    put16(1);
    put16(1);
    put32(16000);
    put32(32000);
    put16(2);
    put16(16);
    head += "data";
    put32(static_cast<uint32_t>(samples.size()));
    std::ofstream(wav, std::ios::binary) << head << samples;
    return wav;
}

struct TempDir {
    fs::path path;
    TempDir() {
        path = fs::temp_directory_path() / ("gaia-stt-" + std::to_string(std::rand()) + std::to_string(std::rand()));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

}  // namespace

TEST(SpeechToTextParity, LinesLoopsChunksAndConfidenceMatchGaiapy) {
    const json c = fixture();
    for (const json& s : c.at("similar")) {
        EXPECT_NEAR(similarity(s[0], s[1]), s[2].get<double>(), 1e-12) << s[0] << " / " << s[1];
    }
    for (const json& k : c.at("loop_keys")) EXPECT_EQ(loopKey(k[0]), k[1].get<std::string>()) << k[0];
    for (const json& l : c.at("loops")) {
        const std::vector<Segment> segments = segmentsFrom(l.at("segments"));
        const auto found = findLoop(segments);
        const auto later = findLoop(segments, 3.0);
        EXPECT_EQ(found ? json({found->first, found->second}) : json::array(), l.at("found")) << l.dump();
        EXPECT_EQ(later ? json({later->first, later->second}) : json::array(), l.at("after_3")) << l.dump();
    }
    for (const auto& [seconds, plan] : c.at("plans").items()) {
        json got = json::array();
        for (const Chunk& ch : chunkPlan(std::stod(seconds))) got.push_back({ch.index, ch.start, ch.end});
        EXPECT_EQ(got, plan) << seconds;
    }
    const json& m = c.at("merge");
    std::vector<Transcript> parts;
    for (size_t i = 0; i < m.at("parts").size(); ++i) {
        Transcript t;
        t.segments = segmentsFrom(m["parts"][i]);
        t.language = i == 0 ? "en" : "fr";
        t.model = "m";
        parts.push_back(t);
    }
    std::vector<Chunk> chunks;
    for (const json& ch : m.at("chunks")) chunks.push_back({ch[0].get<int>(), ch[1].get<double>(), ch[2].get<double>()});
    const Transcript merged = mergeChunks(parts, chunks);
    EXPECT_EQ(asJson(merged.segments), m.at("segments"));
    EXPECT_EQ(merged.language, m.at("language").get<std::string>());
    EXPECT_EQ(merged.duration, m.at("duration").get<double>());

    Transcript t;
    t.segments = segmentsFrom(c.at("confidence").at("segments"));
    t.model = "m";
    EXPECT_EQ(t.text(), c["confidence"]["text"].get<std::string>());
    json spans = json::array();
    for (const LowConfidenceSpan& s : t.lowConfidenceSpans(kConfidenceThreshold, 1)) {
        spans.push_back({s.text, s.context, s.start, s.end, s.minProbability});
    }
    EXPECT_EQ(spans, c["confidence"]["spans"]);
}

TEST(SpeechToTextParity, SilenceAndLoopRepairMatchGaiapy) {
    const json c = fixture();
    TempDir dir;
    const fs::path wav = toneWav(c.at("tone"), dir.path);
    for (const json& l : c.at("loud")) {
        json got = json::array();
        for (const auto& [a, b] : loudParts(wav.u8string(), l[0], l[1])) got.push_back({a, b});
        EXPECT_EQ(got, l[2]) << l[0] << "-" << l[1];
    }
    const json& r = c.at("repair");
    Transcript t;
    t.segments = segmentsFrom(r.at("input"));
    t.model = "Whisper-Test";
    json sent = json::array();
    std::vector<std::string> progress;
    TranscribeHooks hooks;
    hooks.scratchDir = (dir.path / "spans").u8string();
    hooks.progress = [&progress](const std::string& line) { progress.push_back(line); };
    hooks.post = [&sent](const std::string& path) {
        const WavInfo w = readWavInfo(path);
        sent.push_back(w.seconds());
        json segs = json::array();
        if (sent.size() == 1) {
            segs = {{{"start", 0.2}, {"end", 1.5}, {"text", " Fixed words."}},
                    {{"start", 1.0}, {"end", 99}, {"text", " Past the end."}}};
        } else {
            for (int i = 0; i < 6; ++i) segs.push_back({{"start", 0}, {"end", 1}, {"text", " Still looping."}});
        }
        return json{{"segments", segs}};
    };
    repairLoops(t, wav.u8string(), hooks);
    json expectedLengths = json::array();
    for (const json& span : r.at("sent")) expectedLengths.push_back(span[1].get<double>() - span[0].get<double>());
    EXPECT_EQ(sent, expectedLengths) << "each re-decoded span is the sound gaiapy sent";
    EXPECT_EQ(json(progress), r.at("progress"));
    json got = json::array();
    for (const Segment& s : t.segments) got.push_back(s.text);
    json want = json::array();
    for (const json& s : r.at("segments")) want.push_back(s.at("text"));
    EXPECT_EQ(got, want);
    EXPECT_EQ(asJson(t.segments), r.at("segments"));
    json unclear = json::array();
    for (const auto& [a, b] : t.unclearSpans) unclear.push_back({a, b});
    EXPECT_EQ(unclear, r.at("unclear"));
}

TEST(SpeechToTextTest, ChunksALongRecordingKeepsEachChunkAndReusesIt) {
    TempDir dir;
    // 2410 s of 8 kHz silence: two chunks.
    const fs::path wav = dir.path / "long.wav";
    {
        const uint32_t rate = 8000, frames = 2410 * rate;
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
        put32(rate);
        put32(rate * 2);
        put16(2);
        put16(16);
        head += "data";
        put32(frames * 2);
        std::ofstream out(wav, std::ios::binary);
        out << head << std::string(frames * 2, '\0');
    }
    int posts = 0;
    std::vector<double> done;
    TranscribeHooks hooks;
    hooks.checkpointDir = (dir.path / "chunks").u8string();
    hooks.scratchDir = (dir.path / "scratch").u8string();
    hooks.chunkDone = [&done](double f) { done.push_back(f); };
    hooks.post = [&posts](const std::string& path) {
        ++posts;
        const double seconds = readWavInfo(path).seconds();
        return json{{"language", "en"},
                    {"segments", {{{"start", seconds < 100 ? 20 : 1}, {"end", 30}, {"text", " Start of " + std::to_string(static_cast<int>(seconds)) + "."}}}}};
    };
    hooks.progress = [&posts](const std::string&) {
        if (posts == 1) throw std::runtime_error("stopped");
    };
    EXPECT_THROW(transcribeWav(wav.u8string(), "Whisper-Test", hooks), std::runtime_error);
    EXPECT_EQ(posts, 1);
    EXPECT_TRUE(fs::exists(dir.path / "chunks" / "chunk-0000.json"));
    hooks.progress = {};
    const Transcript t = transcribeWav(wav.u8string(), "Whisper-Test", hooks);
    EXPECT_EQ(posts, 2) << "the kept chunk is not sent again";
    ASSERT_EQ(t.segments.size(), 2u);
    EXPECT_EQ(t.segments[0].text, " Start of 2400.");
    EXPECT_EQ(t.segments[1].start, 2390) << "past the overlap's midpoint, so the second chunk's";
    EXPECT_EQ(t.segments[1].text, " Start of 40.");
    EXPECT_EQ(t.duration, 2410);
    EXPECT_TRUE(fs::is_empty(dir.path / "scratch")) << "span files are removed";
}

TEST(SpeechToTextTest, RefusesWhatItCannotRead) {
    TempDir dir;
    std::ofstream(dir.path / "x.wav", std::ios::binary) << "not a wav";
    EXPECT_THROW(readWavInfo((dir.path / "x.wav").u8string()), AsrError);
    EXPECT_THROW(readWavInfo((dir.path / "missing.wav").u8string()), AsrError);
    EXPECT_THROW(parseTranscript(json{{"segments", "nope"}}, "m"), AsrError);
    EXPECT_THROW(parseTranscript(json{{"segments", {{{"start", "soon"}}}}}, "m"), AsrError);
    EXPECT_THROW(parseTranscript(json::array(), "m"), AsrError);
    const Transcript plain = parseTranscript(json{{"text", " Just text. "}, {"detected_language", "de"}}, "m");
    EXPECT_EQ(plain.text(), "Just text.");
    EXPECT_EQ(plain.language, "de");
    Transcript noWords;
    noWords.segments = segmentsFrom(json::array({{{"start", 0}, {"end", 1}, {"text", "x"}}}));
    EXPECT_THROW(noWords.lowConfidenceSpans(), AsrError);
    std::string many;
    for (int i = 0; i < 400; ++i) many += "ab";
    EXPECT_GT(similarity(many, many + "c"), 0.99);
    std::vector<Segment> loops(5000);
    for (size_t i = 0; i < loops.size(); ++i) loops[i].text = i % 2 ? "." : " Again and again.";
    const auto found = findLoop(loops);
    ASSERT_TRUE(found.has_value());
    EXPECT_EQ(found->second, loops.size() - 1);
}

TEST(SpeechToTextTest, RefusesNpuModelsAndRepliesWithoutTimestamps) {
    EXPECT_TRUE(gaia::asr::isFlmModel("whisper-v3-turbo-FLM"));
    EXPECT_TRUE(gaia::asr::isFlmModel("flm.whisper"));
    EXPECT_FALSE(gaia::asr::isFlmModel("Whisper-Large-v3-Turbo"));
    EXPECT_FALSE(gaia::asr::isFlmModel("flmx-whisper"));
    gaia::asr::TranscribeHooks hooks;
    hooks.post = [](const std::string&) { return nlohmann::json{{"text", "a whole hour of text"}}; };
    EXPECT_THROW(gaia::asr::transcribeWav("unused.wav", "whisper-v3-turbo-FLM", hooks), gaia::asr::AsrError);
}
