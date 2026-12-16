// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <limits>

#include <gaia/transcript.h>
#include <nlohmann/json.hpp>

using namespace gaia::transcript;
using nlohmann::json;

// tests/fixtures/transcript_parity.json holds gaiapy's answers for the same inputs;
// tests/unit/test_gaiacpp_transcript_parity.py keeps it current.
TEST(TranscriptParity, EveryCaseMatchesGaiapy) {
    std::ifstream in(std::filesystem::path(GAIA_REPO_FIXTURES_DIR) / "transcript_parity.json");
    ASSERT_TRUE(in) << "tests/fixtures/transcript_parity.json is missing";
    const json cases = json::parse(in);
    for (const json& c : cases.at("segments")) {
        const std::vector<Segment> segments = segmentsOf(json{{"segments", c.at("input")}});
        EXPECT_EQ(toSrt(segments), c.at("srt").get<std::string>()) << c.at("input").dump();
        EXPECT_EQ(toVtt(segments), c.at("vtt").get<std::string>()) << c.at("input").dump();
        EXPECT_EQ(json(transcriptLines(segments)), c.at("lines")) << c.at("input").dump();
    }
    for (const json& c : cases.at("parse_timestamp")) {
        const auto got = parseTimestamp(c[0].get<std::string>());
        if (c[1].is_null()) {
            EXPECT_FALSE(got.has_value()) << c[0];
        } else {
            ASSERT_TRUE(got.has_value()) << c[0];
            EXPECT_EQ(*got, c[1].get<double>()) << c[0];
        }
    }
    for (const json& c : cases.at("format_timestamp")) {
        EXPECT_EQ(formatTimestamp(c[0].get<double>()), c[1].get<std::string>()) << c[0];
    }
}

TEST(TranscriptTest, NamesAndTimingsFiles) {
    EXPECT_EQ(recordingName("talk.transcript.md"), "talk");
    EXPECT_EQ(recordingName("talk.txt"), "talk");
    EXPECT_EQ(timingsPathFor("/t/talk.txt"), "/t/talk.txt.timing.json");
    EXPECT_TRUE(segmentsOf(json::object()).empty());
    EXPECT_THROW(segmentsOf(json{{"segments", "x"}}), TranscriptError);
    EXPECT_THROW(segmentsOf(json{{"segments", {{{"text", "no start"}}}}}), TranscriptError);
    EXPECT_EQ(readTimings("/no/such/file.txt"), json::object());
}

TEST(TranscriptParity, RefineMatchesGaiapy) {
    std::ifstream in(std::filesystem::path(GAIA_REPO_FIXTURES_DIR) / "transcript_parity.json");
    ASSERT_TRUE(in);
    const json c = json::parse(in).at("refine");
    const std::vector<Segment> segments = segmentsOf(json{{"segments", c.at("segments")}});
    const std::vector<SpeakerSpan> spans = speakersOf(json{{"speakers", c.at("spans")}});
    const auto sizes = [](const std::vector<Turn>& turns) {
        std::vector<size_t> out;
        for (const Turn& t : turns) out.push_back(t.size());
        return json(out);
    };
    const auto pairs = [](const std::vector<Named>& named) {
        json out = json::array();
        for (const auto& [n, t] : named) out.push_back({n, t});
        return out;
    };
    const auto fromPairs = [](const json& list) {
        std::vector<Named> out;
        for (const json& p : list) out.emplace_back(p[0].get<std::string>(), p[1].get<std::string>());
        return out;
    };
    const std::vector<Turn> turns = turnsFromGaps(segments);
    EXPECT_EQ(sizes(turns), c.at("gap_turns"));
    const auto [speakerTurns, voices] = turnsFromSpeakers(segments, spans);
    EXPECT_EQ(sizes(speakerTurns), c.at("speaker_turns"));
    EXPECT_EQ(json(voices), c.at("voices"));

    std::vector<std::string> known = {"Priya"};
    EXPECT_EQ(nameTurnsPrompt(turns, known), c.at("name_turns_prompt").get<std::string>());
    std::vector<std::string> texts;
    for (const Turn& t : turns) texts.push_back(turnText(t));
    EXPECT_EQ(pairs(cleanTurnLabels(parseTurnLabels("1: Priya\n2: Sam", turns.size()), texts, known)),
              c.at("name_turns_result"));
    EXPECT_EQ(json(known), c.at("known_after"));

    std::vector<Named> byVoice;
    for (size_t i = 0; i < speakerTurns.size(); ++i) {
        std::string joined;
        for (size_t k = 0; k < speakerTurns[i].size(); ++k) joined += (k ? " " : "") + speakerTurns[i][k].text;
        byVoice.emplace_back(voices[i], joined);
    }
    EXPECT_EQ(nameVoicesPrompt(byVoice), c.at("voices_prompt").get<std::string>());
    EXPECT_EQ(pairs(applyAliases(byVoice, parseAliasMap("Speaker 1 -> Priya\nSpeaker 2 -> Priya", speakersIn(byVoice)), true)),
              c.at("voices_result"));

    const std::vector<Named> three = fromPairs(c.at("consolidate_input"));
    EXPECT_EQ(consolidatePrompt(three), c.at("consolidate_prompt").get<std::string>());
    EXPECT_EQ(pairs(applyAliases(three, parseAliasMap("Speaker B -> Speaker A", speakersIn(three)), false)),
              c.at("consolidate_result"));
    EXPECT_EQ(consolidatePrompt({three[0], three[1]}), "") << "two labels are never merged";

    std::vector<Named> alternating;
    for (size_t i = 0; i < turns.size(); ++i) alternating.emplace_back(i % 2 ? "Speaker B" : "Speaker A", texts[i]);
    EXPECT_EQ(json(timedParagraphs(turns, alternating)), c.at("paragraphs"));
    EXPECT_EQ(mergeAdjacent(alternating).size(), c.at("merged_turns").get<size_t>());
    EXPECT_EQ(renderRefined("/m/talk.txt", "talk", {"Priya", "Sam"}, {"[00:00] Priya: Hi."}, true),
              c.at("rendered").get<std::string>());
    EXPECT_EQ(renderRefined("/m/talk.txt", "talk", {}, {}, false), c.at("rendered_none").get<std::string>());
    for (const json& r : c.at("label_replies")) EXPECT_EQ(json(parseTurnLabels(r[0], 4)), r[1]) << r[0];
    for (const json& r : c.at("alias_replies")) {
        auto got = parseAliasMap(r[0], {"Speaker 1", "Speaker 2", "A", "B", "C", "D"});
        std::sort(got.begin(), got.end());
        json list = json::array();
        for (const auto& [k, v] : got) list.push_back({k, v});
        EXPECT_EQ(list, r[1]) << r[0];
    }
}

#include <gaia/transcript_analysis.h>

// gaiapy's analysis run, replayed: each prompt gaiacpp sends must be the one gaiapy sent, and
// it gets gaiapy's reply back, so windows, splitting, merging and the report all have to match.
TEST(TranscriptParity, AnalysisMatchesGaiapy) {
    std::ifstream in(std::filesystem::path(GAIA_REPO_FIXTURES_DIR) / "transcript_parity.json");
    ASSERT_TRUE(in);
    const json c = json::parse(in).at("analysis");
    const std::vector<Segment> segments = segmentsOf(json{{"segments", c.at("segments")}});
    const auto shape = [](const std::vector<Window>& windows) {
        json out = json::array();
        for (const Window& w : windows) out.push_back({w.start, w.end, w.lines.size(), w.lines.front()});
        return out;
    };
    EXPECT_EQ(shape(buildWindows(segments, 900, 200)), c.at("plain_windows"));
    const Embed embed = [](const std::vector<std::string>& texts) {
        static const std::vector<std::string> dishes = {"pasta", "sauce", "bread", "salad", "soup"};
        std::vector<std::vector<float>> out;
        for (const std::string& t : texts) {
            std::vector<float> v;
            for (const std::string& d : dishes) v.push_back(t.find(d) != std::string::npos ? 1.0f : 0.0f);
            v.push_back(static_cast<float>(t.size() % 3));
            out.push_back(v);
        }
        return out;
    };
    EXPECT_EQ(shape(buildWindows(segments, 900, 200, embed)), c.at("topical_windows"));
    const std::vector<Window> plain = buildWindows(segments, 900, 200);
    EXPECT_EQ(windowPrompt(plain[0], 1, plain.size(), "every recipe", {"ingredients", "time"}),
              c.at("first_prompt").get<std::string>());
    for (const json& r : c.at("merge_replies")) EXPECT_EQ(json(parseMergeReply(r[0], 5)), r[1]) << r[0];

    const json& calls = c.at("calls");
    size_t next = 0;
    const Complete replay = [&](const std::string& prompt) -> std::string {
        if (next >= calls.size()) throw std::runtime_error("more model calls than gaiapy made");
        const json& call = calls[next++];
        EXPECT_EQ(prompt, call[0].get<std::string>()) << "call " << next;
        const std::string reply = call[1].get<std::string>();
        // gaiapy's stand-in model refused with prose; gaiacpp's caller turns that into the same split.
        return reply;
    };
    const Analysis a = analyzeSegments(segments, " every recipe ", {"ingredients", " time ", ""}, replay, {}, {}, 2600);
    EXPECT_EQ(next, calls.size());
    EXPECT_EQ(a.items.size(), c.at("items").get<size_t>());
    EXPECT_EQ(renderAnalysis(a, "class", "/m/class.txt"), c.at("rendered").get<std::string>());
}

TEST(TranscriptAnalysisTest, ResumesFromItsCheckpointAndStopsCleanly) {
    const std::filesystem::path dir = std::filesystem::temp_directory_path() / ("gaia-analysis-" + std::to_string(std::rand()));
    std::filesystem::create_directories(dir);
    std::vector<Segment> segments;
    for (int i = 0; i < 40; ++i) segments.push_back({i * 5.0, i * 5.0 + 4, "Line number " + std::to_string(i) + " of the talk.", ""});
    int calls = 0;
    const Complete complete = [&calls](const std::string& prompt) -> std::string {
        ++calls;
        if (prompt.rfind("You are reading", 0) == 0) return R"({"items": [], "summary": "Talk."})";
        return "Overview.";
    };
    AnalysisHooks hooks;
    hooks.checkpoint = (dir / "talk.analysis.md.progress.json").u8string();
    int seen = 0;
    hooks.beforeWindow = [&seen](size_t, size_t, const Window&) {
        if (++seen == 2) throw std::runtime_error("stop");
    };
    EXPECT_THROW(analyzeSegments(segments, "every question", {}, complete, hooks, {}, 600), std::runtime_error);
    EXPECT_EQ(calls, 1) << "the first section was read and kept";
    hooks.beforeWindow = {};
    calls = 0;
    const Analysis a = analyzeSegments(segments, "every question", {}, complete, hooks, {}, 600);
    EXPECT_EQ(a.windowsReused, 1u);
    EXPECT_EQ(static_cast<size_t>(calls), a.windows - 1 + 1) << "every other section, then the overview";
    EXPECT_EQ(a.fields, std::vector<std::string>{"details"});
    EXPECT_THROW(analyzeSegments(segments, "  ", {}, complete), std::invalid_argument);
    EXPECT_THROW(analyzeSegments({}, "x", {}, complete), std::invalid_argument);
    std::error_code ec;
    std::filesystem::remove_all(dir, ec);
}

TEST(TranscriptAnalysisTest, HostileRepliesMergeNothingAndSplitTheWindow) {
    std::string many;
    for (int i = 0; i < 20000; ++i) many += "1 , ";
    EXPECT_EQ(parseMergeReply(many + "2.", 5), (std::vector<size_t>{1, 2}));
    EXPECT_TRUE(parseMergeReply(std::string(50000, '9'), 5).empty());
    EXPECT_TRUE(parseMergeReply("1 2", 5).empty());
    EXPECT_TRUE(parseMergeReply("1,,2", 5).empty());
    EXPECT_TRUE(parseMergeReply(",1", 5).empty());
    EXPECT_TRUE(parseMergeReply("", 5).empty());
    EXPECT_EQ(parseMergeReply(" 3 . . ", 5), std::vector<size_t>{});  // "3 . ." is not only numbers once trimmed
    EXPECT_EQ(parseMergeReply("3...", 5), std::vector<size_t>{3});

    Window w;
    w.start = 0;
    w.end = 10;
    w.lines = {"[00:00] a", "[00:05] b"};
    w.starts = {0, 5};
    w.ends = {4, 9};
    const std::string deep = R"({"items": )" + std::string(100000, '[') + std::string(100000, ']') + "}";
    EXPECT_THROW(parseWindowReply(deep, w, "1", {"details"}), UnreadableReply);
    EXPECT_THROW(parseWindowReply(R"({"items": [{"title": "x", "fields": "nope"}]})", w, "1", {"details"}), UnreadableReply);
    EXPECT_THROW(parseWindowReply(R"({"items": [{"title": "x", "fields": {"other": 1}}]})", w, "1", {"details"}),
                 UnreadableReply);
    EXPECT_THROW(parseWindowReply(R"({"items": [{"title": "  "}]})", w, "1", {"details"}), UnreadableReply);
    EXPECT_THROW(parseWindowReply("}{", w, "1", {"details"}), UnreadableReply);
    const auto [items, summary] = parseWindowReply(
        R"(noise {"items": [{"title": 7, "start": "00:05", "end": "99:99:99", "fields": {"details": false}},
                           {"title": null, "start": "12:00", "fields": {}}], "summary": null} trailing)",
        w, "1", {"details"});
    ASSERT_EQ(items.size(), 2u);
    EXPECT_EQ(items[0].title, "7");
    EXPECT_EQ(items[0].start, 5);
    EXPECT_EQ(items[0].end, 9) << "an end matching no line ends with the start's line";
    EXPECT_EQ(items[0].fields[0].second, "not stated");
    EXPECT_EQ(items[1].title, "None") << "Python's str() of a null title";
    EXPECT_FALSE(items[1].timed);
    EXPECT_EQ(items[1].start, 0);
    EXPECT_EQ(summary, "");
}

TEST(TranscriptAnalysisTest, ADamagedCheckpointIsRemovedAndNamedAndFieldsAreAskedForOnce) {
    const std::filesystem::path dir = std::filesystem::temp_directory_path() / ("gaia-analysis-cp-" + std::to_string(std::rand()));
    std::filesystem::create_directories(dir);
    std::vector<Segment> segments;
    for (int i = 0; i < 4; ++i) segments.push_back({i * 5.0, i * 5.0 + 4, "Line " + std::to_string(i) + ".", ""});
    std::vector<std::string> prompts;
    const Complete complete = [&prompts](const std::string& prompt) -> std::string {
        prompts.push_back(prompt);
        if (prompt.rfind("You are reading", 0) == 0) {
            return R"({"items": [{"title": "A", "start": "00:05", "fields": {"method": "stir"}}], "summary": "s"})";
        }
        return "Overview.";
    };
    AnalysisHooks hooks;
    hooks.checkpoint = (dir / "x.progress.json").u8string();
    for (const std::string& bad : {std::string(R"({"key": 5, "windows": {}})"), std::string("{not json"),
                                   std::string(R"({"key": "other"})") + std::string(5000, ' ')}) {
        std::ofstream(hooks.checkpoint, std::ios::binary) << bad;
        if (bad.find("other") != std::string::npos) {
            EXPECT_NO_THROW(analyzeSegments(segments, "steps", {"method"}, complete, hooks)) << "another run's file is replaced";
            continue;
        }
        try {
            analyzeSegments(segments, "steps", {"method"}, complete, hooks);
            ADD_FAILURE() << "a damaged checkpoint was used: " << bad;
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find(hooks.checkpoint), std::string::npos) << e.what();
        }
        EXPECT_FALSE(std::filesystem::exists(hooks.checkpoint)) << bad;
    }
    prompts.clear();
    const Analysis a = analyzeSegments(segments, "steps", {"method", " method ", "time"}, complete);
    EXPECT_EQ(a.fields, (std::vector<std::string>{"method", "time"}));
    ASSERT_EQ(a.items.size(), 1u);
    EXPECT_EQ(a.items[0].fields.size(), 2u);
    EXPECT_NE(prompts[0].find(R"({"method": "...", "time": "..."})"), std::string::npos) << prompts[0];
    EXPECT_THROW(segmentsOf(json{{"segments", {{{"start", std::numeric_limits<double>::infinity()}, {"text", "hi"}}}}}),
                 TranscriptError);
    EXPECT_THROW(segmentsOf(json{{"segments", {{{"start", 1}, {"end", 2e9}, {"text", "hi"}}}}}), TranscriptError);
    EXPECT_EQ(formatTimestamp(1e300), formatTimestamp(3.2e11));
    EXPECT_THROW(parseWindowReply(R"({"items": []})", Window{}, "1", {"details"}), std::invalid_argument);
    std::error_code ec;
    std::filesystem::remove_all(dir, ec);
}
