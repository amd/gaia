// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/gaia_voice.h"
#include "support/env.h"
#include "support/mock_llm_server.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

std::string readFile(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    EXPECT_TRUE(in) << "can't read " << path.u8string();
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

std::string sourceFile() { return readFile(fs::u8path(GAIA_VOICE_SKILL)); }

std::string withoutCarriageReturns(std::string s) {
    s.erase(std::remove(s.begin(), s.end(), '\r'), s.end());
    return s;
}

std::vector<std::string> lines(const std::string& text) {
    std::vector<std::string> out;
    std::istringstream in(text);
    for (std::string line; std::getline(in, line);) out.push_back(line);
    return out;
}

// The file's body lines, minus the bullet that names `skip` (its first line and continuations).
std::vector<std::string> bodyLinesExcept(const std::string& file, const std::string& skip) {
    const std::string text = withoutCarriageReturns(file);
    const std::string body = text.substr(text.find("\n---\n", 3) + 5);
    std::vector<std::string> out;
    bool skipping = false;
    for (const auto& line : lines(body)) {
        if (line.rfind("- ", 0) == 0) skipping = line.find(skip) != std::string::npos;
        else if (line.rfind("  ", 0) != 0) skipping = false;
        if (!skipping && !line.empty()) out.push_back(line);
    }
    return out;
}

struct Workdir {
    fs::path path;
    Workdir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::current_path() / ("gaia-voice-test-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~Workdir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

AgentConfig cfgFor(const bench::MockLlmServer& mock) {
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    c.streaming = false;
    c.maxSteps = 2;
    return c;
}

GaiaAgent::Options optionsFor(const Workdir& w) {
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.workspaceRoots = {w.path.u8string()};
    o.memoryPath = ":memory:";
    return o;
}

std::string answer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

std::string systemMessage(const std::string& requestBody) {
    const json body = json::parse(requestBody);
    for (const auto& m : body.at("messages")) {
        if (m.value("role", std::string()) == "system") return m.value("content", std::string());
    }
    return "";
}

}  // namespace

TEST(GaiaVoiceTest, TheCompiledInRulesAreTheFileTheyCameFrom) {
    EXPECT_EQ(gaiaVoiceSkillFile(), sourceFile())
        << "gaiacpp carries a stale copy of " << GAIA_VOICE_SKILL << ": rebuild it.";
}

TEST(GaiaVoiceTest, EveryRuleInTheFileReachesThePrompt) {
    const std::string prompt = gaiaVoicePrompt(true);
    for (const auto& line : bodyLinesExcept(sourceFile(), "`document-extract`")) {
        EXPECT_NE(prompt.find(line), std::string::npos) << "missing from gaiacpp's prompt: " << line;
    }
    EXPECT_EQ(prompt.find("name: gaia-voice"), std::string::npos) << "front matter leaked into the prompt";
    EXPECT_EQ(prompt.rfind("# Voice", 0), 0u);
}

TEST(GaiaVoiceTest, ThePythonOnlyRulesAreAdaptedForGaiacpp) {
    const std::string withSkills = gaiaVoicePrompt(true);
    EXPECT_EQ(withSkills.find("document-extract"), std::string::npos) << "gaiacpp has no document-extract skill";
    EXPECT_NE(withSkills.find("When the user requests every item from a document, read the whole document"),
              std::string::npos);
    EXPECT_NE(withSkills.find("a summary is not an exhaustive inventory"), std::string::npos);
    EXPECT_NE(withSkills.find("`list_skills`"), std::string::npos);

    const std::string withoutSkills = gaiaVoicePrompt(false);
    EXPECT_EQ(withoutSkills.find("list_skills"), std::string::npos) << "names a tool this chat does not have";
    EXPECT_EQ(withoutSkills.find("load_skill"), std::string::npos);
    EXPECT_NE(withoutSkills.find("Match length to the question"), std::string::npos);
}

TEST(GaiaVoiceTest, AFileThatChangedShapeFailsLoudly) {
    const std::string file = sourceFile();
    EXPECT_THROW(gaiaVoicePromptFrom("# Voice\n\n- Lead with the answer.\n", true), std::runtime_error);
    EXPECT_THROW(gaiaVoicePromptFrom("---\nname: gaia-voice\n", true), std::runtime_error);
    EXPECT_THROW(gaiaVoicePromptFrom("---\nname: gaia-voice\n---\n\n", true), std::runtime_error);

    std::string noExtract = withoutCarriageReturns(file);
    noExtract.replace(noExtract.find("`document-extract`"), 18, "`some-skill`");
    EXPECT_THROW(gaiaVoicePromptFrom(noExtract, true), std::runtime_error);

    std::string noListSkills = withoutCarriageReturns(file);
    noListSkills.replace(noListSkills.find("`list_skills` →"), 13, "`find_skills`");
    noListSkills.replace(noListSkills.find("`list_skills` first"), 13, "`find_skills`");
    EXPECT_THROW(gaiaVoicePromptFrom(noListSkills, false), std::runtime_error);

    try {
        gaiaVoicePromptFrom(noExtract, true);
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("gaia-voice/SKILL.md"), std::string::npos) << e.what();
        EXPECT_NE(std::string(e.what()).find("document-extract"), std::string::npos) << e.what();
    }
}

TEST(GaiaVoiceTest, TheFlagshipPromptCarriesTheVoiceInEveryRequest) {
    Workdir w;
    bench::MockLlmServer mock;
    mock.pushResponse(answer("The sky is blue because air scatters blue light the most."));
    GaiaAgent agent(cfgFor(mock), optionsFor(w));

    EXPECT_NE(agent.systemPrompt().find(gaiaVoicePrompt(false)), std::string::npos);
    agent.processQuery("why is the sky blue?");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 1u);
    const std::string sent = systemMessage(bodies[0]);
    EXPECT_NE(sent.find(gaiaVoicePrompt(false)), std::string::npos) << sent.substr(0, 600);
    EXPECT_NE(sent.find("An everyday question gets at most three sentences in plain words"), std::string::npos);
    EXPECT_EQ(sent.find("list_skills"), std::string::npos) << "skills are off in this chat";

    // The Python agent's persona rules that keep "what can you do?" short.
    EXPECT_NE(sent.find("Asked what you can do, name a few everyday jobs in two or three sentences: no list"), std::string::npos);
    EXPECT_NE(sent.find("Never list your features or tools, or describe your purpose, unprompted"),
              std::string::npos);
    EXPECT_NE(sent.find("\"How can I assist you today?\""), std::string::npos);
    // The model repeats the words it is given: these are ones people know.
    EXPECT_EQ(bodies[0].find("orking directory"), std::string::npos) << "tool descriptions count too";
    EXPECT_NE(sent.find("Talk in the words they use; jargon only if they do"), std::string::npos);
}

TEST(GaiaVoiceTest, FastModeNamesTheWorkingFolderInPlainWords) {
    Workdir w;
    testsupport::EnvGuard fast("GAIA_FAST");
    fast.set("1");
    bench::MockLlmServer mock;
    mock.pushResponse(answer("Hello."));
    GaiaAgent agent(cfgFor(mock), optionsFor(w));
    agent.processQuery("hello");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 1u);
    const std::string sent = systemMessage(bodies[0]);
    EXPECT_NE(sent.find("\nWorking folder: "), std::string::npos);
    EXPECT_EQ(bodies[0].find("orking directory"), std::string::npos) << "tool descriptions count too";
}

TEST(GaiaVoiceTest, TheSkillRuleAppearsOnceTheSkillToolsDo) {
    Workdir w;
    Workdir home;
    testsupport::EnvGuard gaiaHome("GAIA_HOME");
    gaiaHome.set(home.path.u8string());
    const fs::path skillDir = home.path / "skills" / "voice-probe";
    fs::create_directories(skillDir);
    std::ofstream(skillDir / "SKILL.md") << "---\nname: voice-probe\ndescription: A probe.\n---\n\nReply PROBE.\n";

    bench::MockLlmServer mock;
    mock.pushResponse(answer("Hello."));
    GaiaAgent::Options o = optionsFor(w);
    o.skills = true;
    GaiaAgent agent(cfgFor(mock), o);
    agent.processQuery("hello");

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 1u);
    const std::string sent = systemMessage(bodies[0]);
    EXPECT_NE(sent.find(gaiaVoicePrompt(true)), std::string::npos) << sent.substr(0, 600);
}

// hub/agents/gaia/python/tests/test_skill_suggestions.py checks Python against the same file.
TEST(GaiaVoiceTest, AdviceRequestsMatchTheSharedCases) {
    std::ifstream in(std::string(GAIA_TEST_FIXTURES_DIR) + "/advice_requests.json");
    ASSERT_TRUE(in) << "missing cpp/tests/fixtures/advice_requests.json";
    const json requests = json::parse(in).at("requests");
    ASSERT_FALSE(requests.empty());
    for (auto it = requests.begin(); it != requests.end(); ++it) {
        EXPECT_EQ(GaiaAgent::asksForAdvice(it.key()), it.value().get<bool>()) << "request: \"" << it.key() << "\"";
    }
    std::string brief = "what gift would you recommend";
    for (int i = 0; i < 80; ++i) brief += " word";
    EXPECT_FALSE(GaiaAgent::asksForAdvice(brief)) << "a long brief is a task, not a question";
    std::ifstream again(std::string(GAIA_TEST_FIXTURES_DIR) + "/advice_requests.json");
    const json preferences = json::parse(again).at("preferences");
    ASSERT_FALSE(preferences.empty());
    for (auto it = preferences.begin(); it != preferences.end(); ++it) {
        EXPECT_EQ(GaiaAgent::prefersShortAnswers(it.key()), it.value().get<bool>())
            << "preference: \"" << it.key() << "\"";
    }
}

TEST(GaiaVoiceTest, ASavedPreferenceForShortAnswersWithholdsTheAdviceNote) {
    Workdir w;
    const std::string db = (w.path / "memory.db").u8string();
    MemoryStore(db).remember("User prefers short answers, two sentences at most", "preference");
    bench::MockLlmServer mock;
    mock.pushResponse(answer("A coffee gift card each."));
    GaiaAgent::Options o = optionsFor(w);
    o.memoryPath = db;
    GaiaAgent agent(cfgFor(mock), o);

    agent.processQuery("what gift would you recommend for my son's two coaches?");
    const json messages = json::parse(mock.receivedBodies().back()).at("messages");
    EXPECT_EQ(messages.back().at("content").dump().find("The user is asking for advice."), std::string::npos)
        << messages.back().at("content").dump();
}

TEST(GaiaVoiceTest, AnAdviceRequestIsToldBesideTheQuestionToAnswerInFull) {
    Workdir w;
    bench::MockLlmServer mock;
    mock.pushResponse(answer("A coffee gift card each."));
    mock.pushResponse(answer("Air scatters blue light the most."));
    GaiaAgent agent(cfgFor(mock), optionsFor(w));
    auto lastUserMessage = [&mock] {
        const json messages = json::parse(mock.receivedBodies().back()).at("messages");
        return messages.back().at("content").dump();
    };

    agent.processQuery("what gift would you recommend for my son's two coaches?");
    EXPECT_NE(lastUserMessage().find("The user is asking for advice."), std::string::npos) << lastUserMessage();
    EXPECT_EQ(systemMessage(mock.receivedBodies().back()).find("The user is asking for advice."), std::string::npos)
        << "a line that changes by turn must stay out of the system prompt";

    agent.processQuery("why is the sky blue?");
    EXPECT_EQ(lastUserMessage().find("The user is asking for advice."), std::string::npos) << lastUserMessage();
}
