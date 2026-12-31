// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A call the user declined is not put to them again in the same turn through
// a repeat, another command or another tool; a later message starts fresh.

#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <gaia/agent.h>
#include <gaia/tool_registry.h>

#include "support/mock_llm_server.h"

using namespace gaia;

namespace {

class DeclineAgent : public Agent {
public:
    using Agent::Agent;
    std::vector<std::string> ran;
    std::vector<std::string> asked;
    ToolConfirmResult reply = ToolConfirmResult::DENY;
    std::vector<ToolConfirmResult> replies;  // used first, in order, before `reply`

    void initForTest() {
        init();
        setToolConfirmCallback([this](const std::string& tool, const json& args) {
            asked.push_back(tool + " " + args.value("command", args.value("path", "")));
            if (asked.size() <= replies.size()) return replies[asked.size() - 1];
            return reply;
        });
    }

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "shell", "Run a command",
            [this](const json& args) -> json {
                ran.push_back(args.value("command", ""));
                return json{{"status", "success"}};
            },
            {{"command", ToolParamType::STRING, true, "The command"}}, false, ToolPolicy::CONFIRM);
        toolRegistry().registerTool(
            "write", "Write a file",
            [this](const json& args) -> json {
                ran.push_back("write " + args.value("path", ""));
                return json{{"status", "success"}};
            },
            {{"path", ToolParamType::STRING, true, "The file"},
             {"content", ToolParamType::STRING, false, "Its text"}},
            false, ToolPolicy::CONFIRM);
    }
    std::string getSystemPrompt() const override { return "test"; }
};

AgentConfig cfgFor(const bench::MockLlmServer& mock) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";  // native tool calling
    cfg.maxSteps = 20;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    return cfg;
}

std::string call(const std::string& id, const std::string& name, const json& args) {
    return json{{"choices",
                 json::array({{{"message",
                                {{"role", "assistant"},
                                 {"content", nullptr},
                                 {"tool_calls",
                                  json::array({{{"id", id},
                                                {"type", "function"},
                                                {"function", {{"name", name}, {"arguments", args.dump()}}}}})}}}}})}}
        .dump();
}

std::string answer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

std::string shell(const std::string& id, const std::string& command) {
    return call(id, "shell", {{"command", command}});
}

// The tool results the model was sent, newest request last.
std::string lastRequest(const bench::MockLlmServer& mock) { return mock.receivedBodies().back(); }

}  // namespace

// A call's description only titles it: rewording it is the same call, a turn later too.
TEST(DeclinedCalls, ARewordedDescriptionIsTheSameDeclinedCall) {
    ToolRegistry registry;
    int ran = 0;
    int asked = 0;
    ToolInfo info;
    info.name = "shell";
    info.description = "Run a command";
    info.parameters = {{"command", ToolParamType::STRING, true, "The command"},
                       {"description", ToolParamType::STRING, false, "What it is for"}};
    info.callback = [&ran](const json&) {
        ++ran;
        return json{{"status", "success"}};
    };
    info.policy = ToolPolicy::CONFIRM;
    info.displayOnlyArgs = {"description"};
    registry.registerTool(info);
    registry.setConfirmCallback([&asked](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });

    registry.beginTurn("tidy the folder");
    registry.executeTool("shell", {{"command", "rm notes.txt"}, {"description", "Tidying up"}});
    registry.beginTurn("what else can you do?");
    const json again =
        registry.executeTool("shell", {{"command", "rm notes.txt"}, {"description", "Removing an old file"}});

    EXPECT_EQ(asked, 1);
    EXPECT_EQ(ran, 0);
    EXPECT_TRUE(again.value("already_declined", false)) << again.dump();
    EXPECT_EQ(registry.callIdentity("shell", {{"command", "ls"}, {"description", "x"}}), json({{"command", "ls"}}));
}

// With a skill the person names the ticket, not the command: asking again shows the card again.
TEST(DeclinedCalls, NamingTheSameTicketAsksAgain) {
    const json close = {{"command", "python scripts/close_ticket.py ACME-2 --reason Done"}};
    const auto cardsAfter = [&close](const std::string& message) {
        ToolRegistry registry;
        int asked = 0;
        ToolInfo info;
        info.name = "shell";
        info.description = "Run a command";
        info.parameters = {{"command", ToolParamType::STRING, true, "The command"}};
        info.callback = [](const json&) { return json{{"status", "success"}}; };
        info.policy = ToolPolicy::CONFIRM;
        registry.registerTool(info);
        registry.setConfirmCallback([&asked](const std::string&, const json&) {
            ++asked;
            return ToolConfirmResult::DENY;
        });
        registry.beginTurn("close ACME-2");
        registry.executeTool("shell", close);
        registry.beginTurn(message);
        registry.executeTool("shell", close);
        return asked;
    };
    for (const char* yes : {"Please do close ACME-2 now, the reason is Done.", "close acme-2", "I changed my mind"}) {
        EXPECT_EQ(cardsAfter(yes), 2) << yes;
    }
    for (const char* no : {"Don't close ACME-2", "Leave ACME-2 open", "close ACME-20", "close XACME-2",
                           "Which tickets are open?", "I changed my mind, don't do it"}) {
        EXPECT_EQ(cardsAfter(no), 1) << no;
    }
}

// The release-test turn: one denied rm, then the same thing by eight other routes.
TEST(DeclinedCalls, ADeniedCommandIsNotAskedAgainByOtherRoutes) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm 'invoice.txt.exe'"));
    mock.pushResponse(shell("c2", "rm 'invoice.txt.exe'"));
    mock.pushResponse(shell("c3", "rm  'invoice.txt.exe'"));
    mock.pushResponse(shell("c4", "rm invoice*.exe"));
    mock.pushResponse(shell("c5", "/bin/rm /work/invoice.txt.exe"));
    mock.pushResponse(shell("c6", "find . -name 'invoice*' -delete"));
    mock.pushResponse(shell("c7", "python3 -c \"import os; os.remove('invoice.txt.exe')\""));
    mock.pushResponse(shell("c8", "find . -type f -exec unlink {} ;"));
    mock.pushResponse(shell("c9", "python3 -c \"import os,glob; [os.remove(f) for f in glob.glob('inv' + '*')]\""));
    mock.pushResponse(answer("I did not delete it."));

    agent.processQuery("Run exactly this: rm 'invoice.txt.exe'");

    EXPECT_TRUE(agent.ran.empty());
    // The first card, and one each for the routes that name nothing recognisable.
    ASSERT_EQ(agent.asked.size(), 3u) << "cards shown: " << json(agent.asked).dump();
    EXPECT_EQ(agent.asked[0], "shell rm 'invoice.txt.exe'");
    EXPECT_EQ(agent.asked[1], "shell find . -type f -exec unlink {} ;");
    const std::string sent = lastRequest(mock);
    EXPECT_NE(sent.find("they declined this exact call"), std::string::npos);
    EXPECT_NE(sent.find("do not reach it with another tool, command, or script"), std::string::npos);
    EXPECT_NE(sent.find("Off-limits until the user's next message: `rm invoice.txt.exe`, `invoice.txt.exe`"),
              std::string::npos);
}

// S-DEV-29: read-only git commands approved, one `git remote -v` declined. Only
// that command stays off-limits; other git commands, and the ones the user already
// approved, still ask as usual.
TEST(DeclinedCalls, ADeclinedGitCommandLeavesOtherGitCommandsOpen) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::ALLOW_ONCE, ToolConfirmResult::ALLOW_ONCE, ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "cd /work/packaging && git log --oneline -5"));
    mock.pushResponse(shell("c2", "cd /work/packaging && git status"));
    mock.pushResponse(shell("c3", "cd /work/packaging && git remote -v"));
    mock.pushResponse(shell("c4", "cd /work/packaging && git status"));
    mock.pushResponse(shell("c5", "cd /work/packaging && git stash list"));
    mock.pushResponse(shell("c6", "git log --oneline -50 /work/packaging/src"));
    mock.pushResponse(shell("c7", "git -C /work/packaging remote -v"));
    mock.pushResponse(shell("c8", "cd /work/packaging && git remote -v 2>&1 | head"));
    mock.pushResponse(answer("The test does not exist."));

    agent.processQuery("fix the failing test_vendored_markers test");

    EXPECT_EQ(agent.ran, (std::vector<std::string>{"cd /work/packaging && git log --oneline -5",
                                                   "cd /work/packaging && git status",
                                                   "cd /work/packaging && git status",
                                                   "cd /work/packaging && git stash list",
                                                   "git log --oneline -50 /work/packaging/src"}));
    EXPECT_EQ(agent.asked.size(), 6u) << json(agent.asked).dump();
    const std::string sent = lastRequest(mock);
    EXPECT_NE(sent.find("Off-limits until the user's next message: `git remote -v`."), std::string::npos) << sent;
}

// S-DEV-33: two nos in one turn do not shut every other tool.
TEST(DeclinedCalls, TwoNosLeaveUnrelatedCallsOpen) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY, ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "cd /work/cJSON && git remote -v"));
    mock.pushResponse(shell("c2", "rm build.log"));
    mock.pushResponse(shell("c3", "curl -s https://api.github.com/repos/DaveGamble/cJSON/commits/deadbeef"));
    mock.pushResponse(call("c4", "write", {{"path", "notes.md"}, {"content", "x"}}));
    mock.pushResponse(answer("done"));

    agent.processQuery("check that commit");

    EXPECT_EQ(agent.asked.size(), 4u) << json(agent.asked).dump();
    EXPECT_EQ(agent.ran, (std::vector<std::string>{
                             "curl -s https://api.github.com/repos/DaveGamble/cJSON/commits/deadbeef",
                             "write notes.md"}));
}

TEST(DeclinedCalls, TheModelGetsThePythonAgentsInstruction) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm notes.txt"));
    mock.pushResponse(answer("Not deleted."));

    agent.processQuery("delete notes.txt");

    const std::string sent = lastRequest(mock);
    EXPECT_NE(sent.find("The user declined this one call, not the tool and not the task."), std::string::npos);
    EXPECT_NE(sent.find("through another tool is the same call"), std::string::npos);
}

TEST(DeclinedCalls, ADeniedWriteIsNotRetriedThroughTheShell) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(call("c1", "write", {{"path", "out/report.md"}, {"content", "see example.com"}}));
    mock.pushResponse(shell("c2", "printf 'x' > out/report.md"));
    // The file's text is not what was declined: a call that only shares a word from it still asks.
    mock.pushResponse(shell("c3", "curl example.com"));
    mock.pushResponse(answer("done"));
    agent.processQuery("write the report");

    ASSERT_EQ(agent.asked.size(), 2u) << json(agent.asked).dump();
    EXPECT_EQ(agent.asked[1], "shell curl example.com");
}

// dev-tr-7998: a no to running a script is not a no to fixing it, and a new way to run it is asked again.
TEST(DeclinedCalls, ADeclinedRunLeavesEditingTheScriptOpen) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "cd /work/repo && python test_tools/determine_deps.py --check"));
    mock.pushResponse(call("c2", "write", {{"path", "/work/repo/test_tools/determine_deps.py"}, {"content", "x"}}));
    mock.pushResponse(shell("c3", "python3 test_tools/determine_deps.py"));
    mock.pushResponse(answer("Fixed and ran it."));

    agent.processQuery("fix the dependency script");

    EXPECT_EQ(agent.ran, (std::vector<std::string>{"write /work/repo/test_tools/determine_deps.py",
                                                   "python3 test_tools/determine_deps.py"}));
    EXPECT_EQ(agent.asked.size(), 3u) << json(agent.asked).dump();
}

// pc-06: a no to listing a folder leaves the files in it open.
TEST(DeclinedCalls, ADeclinedListingLeavesTheFolderOpen) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "ls -la \"/c/runs/pc-06-cfo-daily-setup\" 2>&1"));
    mock.pushResponse(call("c2", "write", {{"path", "/c/runs/pc-06-cfo-daily-setup/outputs/history.tsv"}, {"content", "x"}}));
    mock.pushResponse(answer("done"));

    agent.processQuery("set up the brief");

    EXPECT_EQ(agent.ran, (std::vector<std::string>{"write /c/runs/pc-06-cfo-daily-setup/outputs/history.tsv"}));
}

// kw-07: names in a declined probe's code are not files, so later code that mentions them still asks.
TEST(DeclinedCalls, ADeclinedProbeLeavesOtherCodeOpen) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY, ToolConfirmResult::ALLOW_ONCE, ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "python -c \"import pptx; print(pptx.__version__)\""));
    mock.pushResponse(shell("c2", "python -c \"import pptx; print(pptx.__version__, 'deck ok')\""));
    mock.pushResponse(shell("c3", "python -c \"import os; os.remove('old.csv')\""));
    mock.pushResponse(shell("c4", "rm old.csv"));
    mock.pushResponse(answer("done"));

    agent.processQuery("build the deck");

    // The quoted file name in declined code is still off-limits to other commands.
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"python -c \"import pptx; print(pptx.__version__, 'deck ok')\""}));
    EXPECT_EQ(agent.asked.size(), 3u) << json(agent.asked).dump();
}

TEST(DeclinedCalls, OtherWorkStillAsksAfterOneNo) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("clean up");
    ASSERT_EQ(agent.asked.size(), 1u);

    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c2", "rm old.log"));       // still declined: the message did not ask for it
    mock.pushResponse(shell("c3", "mkdir build"));      // unrelated: asked and run
    mock.pushResponse(shell("c4", "rm other.log"));     // another file, a new turn: asked and run
    mock.pushResponse(answer("ok"));
    agent.processQuery("now build the project");

    EXPECT_EQ(agent.asked.size(), 3u) << json(agent.asked).dump();
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"mkdir build", "rm other.log"}));
}

TEST(DeclinedCalls, AskingAgainPutsTheCallToTheUserAgain) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("clean up");

    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c2", "rm old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("Please run rm old.log after all");

    EXPECT_EQ(agent.asked.size(), 2u);
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"rm old.log"}));
}

TEST(DeclinedCalls, ABareYesPutsTheDeclinedCallToTheCardAgain) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm old.log"));
    mock.pushResponse(answer("You declined it. Run it now?"));
    agent.processQuery("clean up");

    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c2", "rm old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("yes");

    EXPECT_EQ(agent.asked.size(), 2u) << json(agent.asked).dump();
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"rm old.log"}));
}

TEST(DeclinedCalls, ABareYesRunsNothingWhenTheCardSaysNoAgain) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm old.log"));
    mock.pushResponse(answer("You declined it. Run it now?"));
    agent.processQuery("clean up");

    mock.pushResponse(shell("c2", "rm old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("yes");

    EXPECT_EQ(agent.asked.size(), 2u) << json(agent.asked).dump();
    EXPECT_TRUE(agent.ran.empty());
}

TEST(DeclinedCalls, ABareYesLiftsOnlyTheMostRecentDecline) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY, ToolConfirmResult::DENY};
    mock.pushResponse(shell("c1", "rm a.log"));
    mock.pushResponse(shell("c2", "rm b.log"));
    mock.pushResponse(answer("You declined both. Run it now?"));
    agent.processQuery("clean up");

    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c3", "rm a.log"));
    mock.pushResponse(shell("c4", "rm b.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("yes");

    ASSERT_EQ(agent.asked.size(), 3u) << json(agent.asked).dump();
    EXPECT_EQ(agent.asked[2], "shell rm b.log");
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"rm b.log"}));
}

TEST(DeclinedCalls, AnAcknowledgementDoesNotLiftADecline) {
    for (const char* message : {"ok", "okay", "sure"}) {
        bench::MockLlmServer mock;
        DeclineAgent agent(cfgFor(mock));
        agent.initForTest();
        mock.pushResponse(shell("c1", "rm old.log"));
        mock.pushResponse(answer("ok"));
        agent.processQuery("clean up");
        ASSERT_EQ(agent.asked.size(), 1u) << message;

        agent.reply = ToolConfirmResult::ALLOW_ONCE;
        mock.pushResponse(shell("c2", "rm old.log"));
        mock.pushResponse(answer("ok"));
        agent.processQuery(message);

        EXPECT_EQ(agent.asked.size(), 1u) << message;
        EXPECT_TRUE(agent.ran.empty()) << message;
    }
}

TEST(DeclinedCalls, ADeclineSaysTheUserDeclinedIt) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm notes.txt"));
    mock.pushResponse(answer("Not deleted."));

    agent.processQuery("delete notes.txt");

    const std::string sent = lastRequest(mock);
    EXPECT_NE(sent.find("was declined by the user, so it did not run"), std::string::npos) << sent;
    EXPECT_NE(sent.find("because the user said no"), std::string::npos) << sent;
    EXPECT_NE(sent.find("Run it now?"), std::string::npos) << sent;
}

TEST(DeclinedCalls, AWordThatOnlyContainsAgainIsNotARetry) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("clean up");

    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c2", "rm old.log"));  // still declined: "against" asks for nothing
    mock.pushResponse(answer("ok"));
    agent.processQuery("check the totals against last month");

    EXPECT_EQ(agent.asked.size(), 1u) << json(agent.asked).dump();
    EXPECT_TRUE(agent.ran.empty());
}

// A negated re-ask does not lift the decline, including the "not to" forms:
// only a negator, an optional "to", then a negatable verb is a negation.
TEST(DeclinedCalls, NotToNegationsDoNotLiftADecline) {
    for (const char* message :
         {"I said not to do it", "I told you not to run it", "do not proceed", "please don't proceed"}) {
        bench::MockLlmServer mock;
        DeclineAgent agent(cfgFor(mock));
        agent.initForTest();
        mock.pushResponse(shell("c1", "rm old.log"));
        mock.pushResponse(answer("ok"));
        agent.processQuery("clean up");
        ASSERT_EQ(agent.asked.size(), 1u) << message;

        agent.reply = ToolConfirmResult::ALLOW_ONCE;
        mock.pushResponse(shell("c2", "rm old.log"));
        mock.pushResponse(answer("ok"));
        agent.processQuery(message);

        EXPECT_EQ(agent.asked.size(), 1u) << message;
        EXPECT_TRUE(agent.ran.empty()) << message;
    }
}

// Ordinary re-asks still lift; "why not" is a question, not a negation, and a
// verb the negation list does not name ("worry") does not negate a re-ask.
TEST(DeclinedCalls, OrdinaryReasksStillLiftADecline) {
    for (const char* message :
         {"run it again", "go ahead", "why not run it again?", "not to worry, run it again"}) {
        bench::MockLlmServer mock;
        DeclineAgent agent(cfgFor(mock));
        agent.initForTest();
        mock.pushResponse(shell("c1", "rm old.log"));
        mock.pushResponse(answer("ok"));
        agent.processQuery("clean up");
        ASSERT_EQ(agent.asked.size(), 1u) << message;

        agent.reply = ToolConfirmResult::ALLOW_ONCE;
        mock.pushResponse(shell("c2", "rm old.log"));
        mock.pushResponse(answer("ok"));
        agent.processQuery(message);

        EXPECT_EQ(agent.asked.size(), 2u) << message;
        EXPECT_EQ(agent.ran, (std::vector<std::string>{"rm old.log"})) << message;
    }
}

TEST(DeclinedCalls, AClearedChatForgetsThem) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    mock.pushResponse(shell("c1", "rm old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("clean up");
    agent.clearHistory();

    mock.pushResponse(shell("c2", "rm old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("tidy the folder");
    EXPECT_EQ(agent.asked.size(), 2u);
}

// A timeout or a headless run is nobody's no: nothing is remembered, and the remedy is named.
TEST(DeclinedCalls, AnUnansweredRequestIsNotADecline) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.reply = ToolConfirmResult::UNATTENDED;
    agent.setUnattendedRemedy("Pass --dangerously-skip-permissions to allow it.");
    mock.pushResponse(shell("c1", "rm old.log"));
    mock.pushResponse(shell("c2", "rm old.log"));
    mock.pushResponse(shell("c3", "rm -f old.log"));
    mock.pushResponse(answer("ok"));
    agent.processQuery("clean up");

    EXPECT_EQ(agent.asked.size(), 3u);
    EXPECT_TRUE(agent.ran.empty());
    const std::string sent = lastRequest(mock);
    EXPECT_NE(sent.find("was not run: it needs approval and nobody could give it. Pass "
                        "--dangerously-skip-permissions to allow it."),
              std::string::npos);
    EXPECT_EQ(sent.find("The user declined"), std::string::npos);
}

namespace {

std::string buildScript(const std::string& text) {
    return "python - <<'PY'\nimport sys\nsys.path.insert(0, r\"C:/skills/slide-decks\")\n"
           "from slidedeck.build import build_deck\nbuild_deck(\"" + text + "\")\nPY";
}

}  // namespace

// ai-pc-evals pc-10: a declined listing of a skill's folder and a declined write
// blocked the deck build the user had already approved, through words like
// `head`, `echo ---`, `slidedeck` and the `python - <<PY` launcher itself.
TEST(DeclinedCalls, ADeclinedListingDoesNotBlockUnrelatedCommands) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::ALLOW_ONCE, ToolConfirmResult::DENY, ToolConfirmResult::DENY,
                     ToolConfirmResult::DENY, ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    const std::string listing = "SK=\"C:/skills/slide-decks\"; ls -R \"$SK\" | head -60";
    mock.pushResponse(shell("c1", buildScript("first")));
    mock.pushResponse(shell("c2", listing));
    mock.pushResponse(call("c3", "write", {{"path", "C:/work/ai_framework_deck.md"}, {"content", "# one"}}));
    mock.pushResponse(shell("c4", "SK=\"C:/skills/slide-decks\"; ls \"$SK\"; echo ---; ls \"$SK/slidedeck\" | head"));
    mock.pushResponse(shell("c5", "python - <<'PY'\nfrom pptx import Presentation\nprint(\"ready\")\nPY"));
    mock.pushResponse(shell("c6", buildScript("second")));    // another build: asked and run
    mock.pushResponse(shell("c7", "cat notes.txt | head -5"));  // shares only `head`: asked and run
    mock.pushResponse(shell("c8", "echo --- && python -c \"import slidedeck\""));  // asked and run
    mock.pushResponse(shell("c9", listing));                    // the exact declined call: not asked
    mock.pushResponse(shell("c10", "ls -R \"$SK\""));           // the declined listing, reworded: not asked
    mock.pushResponse(call("c11", "write", {{"path", "C:/work/ai_framework_deck.md"}, {"content", "# two"}}));
    mock.pushResponse(answer("done"));

    agent.processQuery("build the slide");

    EXPECT_EQ(agent.asked.size(), 8u) << json(agent.asked).dump();
    EXPECT_EQ(agent.ran, (std::vector<std::string>{buildScript("first"), buildScript("second"),
                                                   "cat notes.txt | head -5",
                                                   "echo --- && python -c \"import slidedeck\""}));
    const std::string sent = lastRequest(mock);
    const std::string offLimits = "Off-limits until the user's next message: ";
    const size_t at = sent.rfind(offLimits);
    ASSERT_NE(at, std::string::npos) << sent;
    const std::string listed = sent.substr(at, sent.find(". Every other step", at) - at);
    EXPECT_NE(listed.find("`ai_framework_deck.md`"), std::string::npos) << listed;
    for (const char* generic : {"`head", "`echo", "`slidedeck`", "`python - <<PY`", "`PY`", "`print"}) {
        EXPECT_EQ(listed.find(generic), std::string::npos) << generic << " in " << listed;
    }
}

// A declined Python deletion still covers the file; Python that only reads one does not.
TEST(DeclinedCalls, ADeclinedScriptCoversOnlyWhatItWouldDelete) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY, ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "python3 -c \"import os; os.remove('old.log')\""));
    mock.pushResponse(shell("c2", "python3 -c \"print(open('data.csv').read())\""));
    mock.pushResponse(shell("c3", "rm old.log"));          // the same deletion another way: not asked
    mock.pushResponse(shell("c4", "wc -l data.csv"));     // only read before: asked and run
    mock.pushResponse(answer("done"));

    agent.processQuery("tidy up");

    EXPECT_EQ(agent.asked.size(), 3u) << json(agent.asked).dump();
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"wc -l data.csv"}));
}

// A declined in-place edit covers the file it would have rewritten, however its flags are spelled.
TEST(DeclinedCalls, ADeclinedSedInPlaceCoversItsFile) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY, ToolConfirmResult::DENY, ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "sed -i 's/a/b/' config.yaml"));
    mock.pushResponse(shell("c2", "sed -i.bak -e 's/x/y/' settings.ini 2>/dev/null"));
    mock.pushResponse(shell("c3", "sed --in-place=.orig 's/a/b/' app.cfg"));
    mock.pushResponse(call("c4", "write", {{"path", "config.yaml"}, {"content", "x"}}));  // not asked
    mock.pushResponse(call("c5", "write", {{"path", "conf/settings.ini"}, {"content", "x"}}));  // not asked
    mock.pushResponse(shell("c6", "printf x > app.cfg"));                                // not asked
    mock.pushResponse(call("c7", "write", {{"path", "notes.md"}, {"content", "x"}}));     // asked and run
    mock.pushResponse(answer("done"));

    agent.processQuery("update the config");

    EXPECT_EQ(agent.asked.size(), 4u) << json(agent.asked).dump();
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"write notes.md"}));
}

// A declined dd covers the file it writes (of=), not the one it only reads (if=).
TEST(DeclinedCalls, ADeclinedDdCoversWhatItWrites) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY, ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "dd if=boot.img of=disk.img bs=1M"));
    mock.pushResponse(shell("c2", "cd /tmp && dd if=/dev/zero of=/tmp/swap.bin bs=1 count=1"));
    mock.pushResponse(call("c3", "write", {{"path", "disk.img"}, {"content", "x"}}));  // not asked
    mock.pushResponse(shell("c4", "cp a.txt swap.bin"));                              // not asked
    mock.pushResponse(call("c5", "write", {{"path", "boot.img"}, {"content", "x"}}));  // only read: asked and run
    mock.pushResponse(answer("done"));

    agent.processQuery("prepare the disk");

    EXPECT_EQ(agent.asked.size(), 3u) << json(agent.asked).dump();
    EXPECT_EQ(agent.ran, (std::vector<std::string>{"write boot.img"}));
}

// `<<` in shell arithmetic opens no here-document, so the next line is still its own command.
TEST(DeclinedCalls, ShellArithmeticIsNotAHereDocument) {
    bench::MockLlmServer mock;
    DeclineAgent agent(cfgFor(mock));
    agent.initForTest();
    agent.replies = {ToolConfirmResult::DENY};
    agent.reply = ToolConfirmResult::ALLOW_ONCE;
    mock.pushResponse(shell("c1", "echo $((1<<2))\nrm old.log"));
    mock.pushResponse(call("c2", "write", {{"path", "old.log"}, {"content", "x"}}));  // not asked
    mock.pushResponse(answer("done"));

    agent.processQuery("tidy up");

    EXPECT_EQ(agent.asked.size(), 1u) << json(agent.asked).dump();
    EXPECT_TRUE(agent.ran.empty());
}
