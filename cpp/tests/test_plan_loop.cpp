// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The plan in the agent loop: read out of the model's reply, kept off the screen,
// ticked from tool results, and never paid for with extra model calls.
// Mirrors tests/unit/agents/test_plan_loop.py. Runs against the mock server.

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/plan_tracker.h>

#include <nlohmann/json.hpp>

#include <string>
#include <vector>

#include "support/mock_llm_server.h"

using namespace gaia;

namespace {

constexpr const char* kModel = "Gemma-4-E4B-it-GGUF";  // takes native tool calls

const std::string kPlan = "Plan:\n1. Read notes.txt\n2. Merge the action items\n3. Write the list to actions.md\n\n";

/// What reached the screen and the wire.
struct Seen {
    std::vector<json> lists;
    std::string streamed;
    std::vector<std::string> thoughts;
    int retractions = 0;
};

class RecordingConsole : public SilentConsole {
public:
    explicit RecordingConsole(Seen& seen) : SilentConsole(true), seen_(seen) {}
    void printTaskList(const json& state) override { seen_.lists.push_back(state); }
    void printStreamToken(const std::string& token) override { seen_.streamed += token; }
    void printThought(const std::string& thought) override { seen_.thoughts.push_back(thought); }
    void printAnswerRetracted(const std::string&) override { ++seen_.retractions; }

private:
    Seen& seen_;
};

class PlanAgent : public Agent {
public:
    using Agent::Agent;
    std::vector<std::string> ran;

    void initForTest(Seen& seen) {
        init();
        setOutputHandler(std::make_unique<RecordingConsole>(seen));
    }

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "file_read", "Read a file",
            [this](const json& args) -> json {
                ran.push_back("file_read");
                const std::string path = args.value("path", "");
                if (path.rfind("missing", 0) == 0) return json{{"status", "error"}, {"error", "File not found: " + path}};
                return json{{"content", "text of " + path}};
            },
            {{"path", ToolParamType::STRING, true, "File to read"}});
        toolRegistry().registerTool(
            "file_write", "Write a file",
            [this](const json& args) -> json {
                ran.push_back("file_write");
                const std::string path = args.value("path", "");
                if (path.rfind("locked/", 0) == 0) return json{{"status", "error"}, {"error", "permission denied: " + path}};
                return json{{"path", path}};
            },
            {{"path", ToolParamType::STRING, true, "File to write"},
             {"content", ToolParamType::STRING, true, "What to write"}});
    }
    std::string getSystemPrompt() const override { return "You are a test agent."; }
};

AgentConfig cfgFor(const bench::MockLlmServer& mock, bool plans = true) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = kModel;
    cfg.maxSteps = 10;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.plans = plans;
    cfg.planChangeTools = {"file_write"};
    return cfg;
}

json callOf(const std::string& name, const json& args) {
    return {{"id", "call_" + name}, {"type", "function"}, {"function", {{"name", name}, {"arguments", args.dump()}}}};
}

/// A reply that calls tools, with optional text beside the calls.
std::string calls(const json& toolCalls, const json& content = nullptr) {
    return json{{"choices",
                 json::array({{{"message", {{"role", "assistant"}, {"content", content}, {"tool_calls", toolCalls}}}}})}}
        .dump();
}

std::string answer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

const json kRead = callOf("file_read", {{"path", "Documents/notes.txt"}});
const json kWrite = callOf("file_write", {{"path", "Documents/actions.md"}, {"content", "- one"}});

std::vector<std::string> statuses(const json& list) {
    std::vector<std::string> out;
    for (const auto& item : list.at("items")) out.push_back(item.at("status").get<std::string>());
    return out;
}

/// Every message of request `n`, as text.
std::string sent(const bench::MockLlmServer& mock, size_t n) {
    const auto bodies = mock.receivedBodies();
    return n < bodies.size() ? json::parse(bodies[n]).at("messages").dump() : std::string();
}

std::string sse(std::initializer_list<json> events) {
    std::string out;
    for (const auto& event : events) out += "data: " + event.dump() + "\n\n";
    return out + "data: [DONE]\n\n";
}

json delta(const json& fields, const json& finish = nullptr) {
    return {{"choices", json::array({{{"index", 0}, {"delta", fields}, {"finish_reason", finish}}})}};
}

/// `text` streamed a few characters at a time, then the tool calls (if any).
std::string streamOf(const std::string& text, const json& toolCalls = nullptr) {
    std::string out;
    for (size_t i = 0; i < text.size(); i += 5) out += "data: " + delta({{"content", text.substr(i, 5)}}).dump() + "\n\n";
    if (toolCalls.is_array()) {
        json indexed = toolCalls;
        for (size_t i = 0; i < indexed.size(); ++i) indexed[i]["index"] = i;
        out += "data: " + delta({{"tool_calls", indexed}}, "tool_calls").dump() + "\n\n";
    } else {
        out += "data: " + delta(json::object(), "stop").dump() + "\n\n";
    }
    return out + "data: [DONE]\n\n";
}

} // namespace

TEST(PlanLoopTest, APlanIsAdoptedTickedAndCostsNoExtraModelCalls) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead}), kPlan + "Reading the notes."));
    mock.pushResponse(calls(json::array({kWrite})));
    mock.pushResponse(answer("The merged list is in actions.md."));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    const json r = agent.processQuery("merge the action items into actions.md");

    EXPECT_EQ(r["result"], "The merged list is in actions.md.");
    EXPECT_EQ(r["llm_calls"], 3);
    ASSERT_GE(seen.lists.size(), 2u);
    EXPECT_EQ(seen.lists.front()["source"], "plan");
    EXPECT_EQ(statuses(seen.lists.front()), (std::vector<std::string>{"in_progress", "pending", "pending"}));
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "completed", "completed"}));
    EXPECT_EQ(seen.retractions, 0);
    // The request says how to plan: once in the system prompt, once beside the user's words.
    const json first = json::parse(mock.receivedBodies().at(0));
    EXPECT_NE(first["messages"][0]["content"].get<std::string>().find("==== PLANS ===="), std::string::npos);
    const std::string asked = first["messages"].back()["content"].get<std::string>();
    EXPECT_EQ(asked, std::string("merge the action items into actions.md") + kPlanHint);
    // The thought shown beside the tool call has no plan in it.
    ASSERT_FALSE(seen.thoughts.empty());
    EXPECT_EQ(seen.thoughts.front().find("1. Read notes.txt"), std::string::npos);
    EXPECT_NE(seen.thoughts.front().find("Reading the notes."), std::string::npos);
}

TEST(PlanLoopTest, ASimpleRequestGetsNoListAndNoExtraCalls) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead})));
    mock.pushResponse(answer("It says hello."));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    const json r = agent.processQuery("what is in notes.txt?");

    EXPECT_EQ(r["result"], "It says hello.");
    EXPECT_EQ(r["llm_calls"], 2);
    EXPECT_TRUE(seen.lists.empty());
    EXPECT_EQ(sent(mock, 1).find("[Agent note]"), std::string::npos);
}

TEST(PlanLoopTest, PlansOffLeavesThePromptAndTheRequestAlone) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead}), kPlan));
    mock.pushResponse(answer("Done."));
    Seen seen;
    PlanAgent agent(cfgFor(mock, false));
    agent.initForTest(seen);

    agent.processQuery("merge the action items into actions.md");

    EXPECT_TRUE(seen.lists.empty());
    const json first = json::parse(mock.receivedBodies().at(0));
    EXPECT_EQ(first["messages"][0]["content"].get<std::string>().find("PLANS"), std::string::npos);
    EXPECT_EQ(first["messages"].back()["content"], "merge the action items into actions.md");
}

TEST(PlanLoopTest, AnAnswerWithAStepStillToDoIsSentBackOnce) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead}), kPlan));
    mock.pushResponse(answer("All merged."));  // the write never happened
    mock.pushResponse(calls(json::array({kWrite})));
    mock.pushResponse(answer("The merged list is in actions.md."));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    const json r = agent.processQuery("merge the action items into actions.md");

    EXPECT_EQ(r["result"], "The merged list is in actions.md.");
    EXPECT_EQ(r["llm_calls"], 4);
    EXPECT_EQ(seen.retractions, 1);
    EXPECT_NE(sent(mock, 2).find("- Write the list to actions.md"), std::string::npos);
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "completed", "completed"}));
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"file_read", "file_write"}));
}

TEST(PlanLoopTest, TheSendBackHappensOnlyOnce) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead}), kPlan));
    mock.pushResponse(answer("All merged."));
    mock.pushResponse(answer("Saving is not needed: the list is above."));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    const json r = agent.processQuery("merge the action items into actions.md");

    EXPECT_EQ(r["result"], "Saving is not needed: the list is above.");
    EXPECT_EQ(r["llm_calls"], 3);
    // The step nothing was done about stays to do: the model cannot tick it by saying so.
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "in_progress", "pending"}));
}

TEST(PlanLoopTest, NoSendBackAfterAToolCallFailedOrForAQuestion) {
    {
        bench::MockLlmServer mock;
        mock.pushResponse(calls(json::array({callOf("file_read", {{"path", "missing.txt"}})}), kPlan));
        mock.pushResponse(answer("I could not find the files you named."));
        Seen seen;
        PlanAgent agent(cfgFor(mock));
        agent.initForTest(seen);
        const json r = agent.processQuery("merge the action items into actions.md");
        EXPECT_EQ(r["llm_calls"], 2);
        EXPECT_EQ(seen.retractions, 0);
    }
    {
        bench::MockLlmServer mock;
        mock.pushResponse(calls(json::array({kRead}), kPlan));
        mock.pushResponse(answer("Should the list replace actions.md or be added to it?"));
        Seen seen;
        PlanAgent agent(cfgFor(mock));
        agent.initForTest(seen);
        const json r = agent.processQuery("merge the action items into actions.md");
        EXPECT_EQ(r["llm_calls"], 2);
        EXPECT_EQ(seen.retractions, 0);
    }
}

TEST(PlanLoopTest, AFailedWriteShowsAsFailed) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead}), kPlan));
    mock.pushResponse(calls(json::array({callOf("file_write", {{"path", "locked/actions.md"}, {"content", "x"}})})));
    mock.pushResponse(answer("I could not save actions.md: permission denied."));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    agent.processQuery("merge the action items into locked/actions.md");

    ASSERT_FALSE(seen.lists.empty());
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "completed", "failed"}));
    EXPECT_EQ(seen.retractions, 0);
}

TEST(PlanLoopTest, TheReminderRidesOnAToolResultOnceAndIsSavedWithIt) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead})));
    mock.pushResponse(calls(json::array({callOf("file_read", {{"path", "Documents/meeting.txt"}})})));
    mock.pushResponse(calls(json::array({kWrite}), kPlan));
    mock.pushResponse(answer("The merged list is in actions.md."));
    mock.pushResponse(answer("Yes."));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    const json r = agent.processQuery("merge the action items into actions.md");

    EXPECT_EQ(r["llm_calls"], 4);
    const json third = json::parse(mock.receivedBodies().at(2))["messages"];
    int reminders = 0;
    for (const auto& m : third) {
        if (m.value("role", "") == "tool" && m["content"].get<std::string>().find(kPlanReminder) != std::string::npos) {
            ++reminders;
        }
    }
    EXPECT_EQ(reminders, 1);
    // It rides inside the result, which is still the JSON object the tool returned.
    const json noted = json::parse(third.back()["content"].get<std::string>(), nullptr, false);
    ASSERT_TRUE(noted.is_object()) << third.back().dump();
    EXPECT_EQ(noted["agent_note"], kPlanReminder);
    EXPECT_EQ(noted["content"], "text of Documents/meeting.txt");
    // The late plan is credited with the reads that came before it.
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "completed", "completed"}));

    // The next request resends the first exactly, so the server's prompt cache holds.
    agent.processQuery("is it saved?");
    const json later = json::parse(mock.receivedBodies().at(4))["messages"];
    const json last = json::parse(mock.receivedBodies().at(3))["messages"];
    ASSERT_GT(later.size(), last.size());
    for (size_t i = 0; i < last.size(); ++i) EXPECT_EQ(later[i], last[i]) << "message " << i;
}

TEST(PlanLoopTest, ANewRequestStartsItsOwnPlanFromNothing) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead}), kPlan));
    mock.pushResponse(calls(json::array({kWrite})));
    mock.pushResponse(answer("The merged list is in actions.md."));
    mock.pushResponse(calls(json::array({kRead}), kPlan));
    mock.pushResponse(answer("Should I overwrite actions.md?"));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    agent.processQuery("merge the action items into actions.md");
    const size_t before = seen.lists.size();
    agent.processQuery("do the same again");

    ASSERT_GT(seen.lists.size(), before);
    // The earlier request wrote actions.md; this one has not.
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "in_progress", "pending"}));
}

TEST(PlanLoopTest, AStreamedPlanNeverReachesTheScreen) {
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(streamOf(kPlan + "Reading the notes.", json::array({kRead})));
    mock.pushSseStream(streamOf("", json::array({kWrite})));
    mock.pushSseStream(streamOf("The merged list is in actions.md."));
    Seen seen;
    AgentConfig cfg = cfgFor(mock);
    cfg.streaming = true;
    PlanAgent agent(cfg);
    agent.initForTest(seen);

    const json r = agent.processQuery("merge the action items into actions.md");

    EXPECT_EQ(r["result"], "The merged list is in actions.md.");
    EXPECT_EQ(seen.streamed.find("Plan:"), std::string::npos) << seen.streamed;
    EXPECT_EQ(seen.streamed.find("1. Read notes.txt"), std::string::npos);
    EXPECT_NE(seen.streamed.find("Reading the notes."), std::string::npos);
    EXPECT_NE(seen.streamed.find("The merged list is in actions.md."), std::string::npos);
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "completed", "completed"}));
}

TEST(PlanLoopTest, APlanWrittenInTheThinkingIsRead) {
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    std::string first = "data: " +
                        delta({{"reasoning_content",
                                "The user wants a merge.\n1. Read notes.txt\n2. Merge the action items\n"
                                "3. Write the list to actions.md\n"}})
                            .dump() +
                        "\n\n";
    json indexed = json::array({kRead});
    indexed[0]["index"] = 0;
    first += "data: " + delta({{"tool_calls", indexed}}, "tool_calls").dump() + "\n\ndata: [DONE]\n\n";
    mock.pushSseStream(first);
    mock.pushSseStream(streamOf("", json::array({kWrite})));
    mock.pushSseStream(streamOf("The merged list is in actions.md."));
    Seen seen;
    AgentConfig cfg = cfgFor(mock);
    cfg.streaming = true;
    PlanAgent agent(cfg);
    agent.initForTest(seen);

    agent.processQuery("merge the action items into actions.md");

    ASSERT_FALSE(seen.lists.empty());
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "completed", "completed"}));
}

TEST(PlanLoopTest, APlanThatOpensTheAnswerAfterTheWorkBecomesTheList) {
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(streamOf("", json::array({kRead})));
    mock.pushSseStream(streamOf("", json::array({kWrite})));
    mock.pushSseStream(streamOf(kPlan + "The merged list is in actions.md."));
    Seen seen;
    AgentConfig cfg = cfgFor(mock);
    cfg.streaming = true;
    PlanAgent agent(cfg);
    agent.initForTest(seen);

    const json r = agent.processQuery("merge the action items into actions.md");

    EXPECT_EQ(r["llm_calls"], 3);
    EXPECT_EQ(r["result"], "The merged list is in actions.md.");
    EXPECT_EQ(seen.streamed.find("1. Read notes.txt"), std::string::npos) << seen.streamed;
    ASSERT_FALSE(seen.lists.empty());
    EXPECT_EQ(statuses(seen.lists.back()), (std::vector<std::string>{"completed", "completed", "completed"}));
}

TEST(PlanLoopTest, APlanTheUserAskedForStaysInTheAnswer) {
    bench::MockLlmServer mock;
    const std::string week = "Plan:\n1. Monday: review the notes\n2. Tuesday: write the draft\n3. Wednesday: ship it\n";
    mock.enableSseStreaming(true);
    mock.pushSseStream(streamOf("", json::array({kRead})));
    mock.pushSseStream(streamOf(week));
    Seen seen;
    AgentConfig cfg = cfgFor(mock);
    cfg.streaming = true;
    PlanAgent agent(cfg);
    agent.initForTest(seen);

    const json r = agent.processQuery("read notes.txt and make me a plan for the week");

    EXPECT_NE(r["result"].get<std::string>().find("Monday: review the notes"), std::string::npos);
    EXPECT_NE(seen.streamed.find("Monday: review the notes"), std::string::npos);
    EXPECT_TRUE(seen.lists.empty());
}

// ---- the plan is revised as the work turns things up ----

TEST(PlanLoopTest, ARevisedPlanReplacesWhatIsLeftAndKeepsWhatIsDone) {
    bench::MockLlmServer mock;
    mock.pushResponse(calls(json::array({kRead}), kPlan));
    mock.pushResponse(calls(json::array({callOf("file_read", {{"path", "Documents/meeting.txt"}})}),
                            "Plan:\n1. Read notes.txt\n2. Read meeting.txt, which notes.txt points to\n"
                            "3. Merge the action items\n4. Write the list to actions.md\n\n"));
    mock.pushResponse(calls(json::array({kWrite})));
    mock.pushResponse(answer("The merged list is in actions.md."));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    const json r = agent.processQuery("merge the action items into actions.md");

    EXPECT_EQ(r["llm_calls"], 4) << "revising costs no model call of its own";
    ASSERT_FALSE(seen.lists.empty());
    const json& last = seen.lists.back();
    ASSERT_EQ(last["items"].size(), 4u) << last.dump();
    EXPECT_EQ(last["items"][1]["content"], "Read meeting.txt, which notes.txt points to");
    EXPECT_EQ(statuses(last), (std::vector<std::string>(4, "completed")));
    EXPECT_EQ(r["result"].get<std::string>().find("Plan:"), std::string::npos);
}

TEST(PlanLoopTest, AFailedStepGetsOneNoteThatThePlanMayBeRevised) {
    bench::MockLlmServer mock;
    const std::string locked = "Plan:\n1. Read notes.txt\n2. Merge the action items\n3. Write the list to locked/actions.md\n\n";
    mock.pushResponse(calls(json::array({kRead}), locked));
    mock.pushResponse(calls(json::array({callOf("file_write", {{"path", "locked/actions.md"}, {"content", "x"}})})));
    mock.pushResponse(calls(json::array({callOf("file_write", {{"path", "locked/other.md"}, {"content", "x"}})})));
    mock.pushResponse(calls(json::array({kWrite}),
                            "Plan:\n1. Read notes.txt\n2. Merge the action items\n"
                            "3. Write the list to Documents/actions.md instead\n\n"));
    mock.pushResponse(answer("locked/ is read-only, so the list is in Documents/actions.md."));
    Seen seen;
    PlanAgent agent(cfgFor(mock));
    agent.initForTest(seen);

    agent.processQuery("merge the action items into locked/actions.md");

    const std::string note = "This step of your plan failed: Write the list to locked/actions.md";
    EXPECT_EQ(sent(mock, 1).find(note), std::string::npos);
    EXPECT_NE(sent(mock, 2).find(note), std::string::npos);
    const std::string all = sent(mock, 4);
    size_t count = 0;
    for (size_t at = all.find("This step of your plan failed"); at != std::string::npos;
         at = all.find("This step of your plan failed", at + 1)) {
        ++count;
    }
    EXPECT_EQ(count, 1u);
    ASSERT_FALSE(seen.lists.empty());
    const json& last = seen.lists.back();
    EXPECT_EQ(last["items"].back()["content"], "Write the list to Documents/actions.md instead");
    EXPECT_EQ(statuses(last), (std::vector<std::string>{"completed", "completed", "completed"}));
}

TEST(PlanLoopTest, ARevisionListingOnlyTheStepLeftIsAdoptedAndHidden) {
    for (const bool streaming : {false, true}) {
        bench::MockLlmServer mock;
        const std::string locked =
            "Plan:\n1. Read notes.txt\n2. Merge the action items\n3. Write the list to locked/actions.md\n\n";
        const json lockedWrite = json::array({callOf("file_write", {{"path", "locked/actions.md"}, {"content", "x"}})});
        const std::string revision = "Plan:\n1. Write the list to Documents/actions.md instead\n\nSaving it there.";
        if (streaming) {
            mock.enableSseStreaming(true);
            mock.pushSseStream(streamOf(locked, json::array({kRead})));
            mock.pushSseStream(streamOf("", lockedWrite));
            mock.pushSseStream(streamOf(revision, json::array({kWrite})));
            mock.pushSseStream(streamOf("locked/ is read-only, so the list is in Documents/actions.md."));
        } else {
            mock.pushResponse(calls(json::array({kRead}), locked));
            mock.pushResponse(calls(lockedWrite));
            mock.pushResponse(calls(json::array({kWrite}), revision));
            mock.pushResponse(answer("locked/ is read-only, so the list is in Documents/actions.md."));
        }
        Seen seen;
        AgentConfig cfg = cfgFor(mock);
        cfg.streaming = streaming;
        PlanAgent agent(cfg);
        agent.initForTest(seen);

        const json r = agent.processQuery("merge the action items into locked/actions.md");

        std::string shown = seen.streamed;
        for (const std::string& thought : seen.thoughts) shown += thought;
        EXPECT_EQ(shown.find("Plan:"), std::string::npos) << streaming << ": " << shown;
        EXPECT_EQ(shown.find("1. Write the list"), std::string::npos) << streaming;
        EXPECT_NE(shown.find("Saving it there."), std::string::npos) << streaming << ": " << shown;
        ASSERT_FALSE(seen.lists.empty());
        const json& last = seen.lists.back();
        ASSERT_EQ(last["items"].size(), 3u) << last.dump();
        EXPECT_EQ(last["items"][2]["content"], "Write the list to Documents/actions.md instead");
        EXPECT_EQ(statuses(last), (std::vector<std::string>{"completed", "completed", "completed"})) << streaming;
        EXPECT_EQ(r["result"].get<std::string>().find("Plan:"), std::string::npos);
    }
}
