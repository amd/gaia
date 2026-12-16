// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/repl.h>
#include <gaia/agent.h>
#include <gaia/session.h>

#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

using namespace gaia;
namespace fs = std::filesystem;

// ---------------------------------------------------------------------------
// Mock Agent — minimal subclass for REPL testing (no real LLM calls)
// ---------------------------------------------------------------------------

class ReplMockAgent : public Agent {
public:
    explicit ReplMockAgent(const AgentConfig& config = {}) : Agent(config) {
        init();
    }

    // Track whether clearHistory was called
    bool historyClearCalled = false;

    // Override clearHistory to track calls (clearHistory is non-virtual, so
    // we track via a tool or direct observation). Instead, we verify through
    // the /clear command's behavior.

protected:
    void registerTools() override {
        // Register a simple echo tool for testing
        toolRegistry().registerTool("echo", "Echo the input",
            [](const json& args) -> json {
                return json{{"echoed", args.value("message", "")}};
            },
            {});
    }

    std::string getSystemPrompt() const override {
        return "You are a test agent for REPL testing.";
    }
};

// ---------------------------------------------------------------------------
// Test fixture
// ---------------------------------------------------------------------------

class ReplRunnerTest : public ::testing::Test {
protected:
    AgentConfig config;
    std::unique_ptr<ReplMockAgent> agent;
    std::unique_ptr<ReplRunner> repl;

    void SetUp() override {
        config.silentMode = true;
        agent = std::make_unique<ReplMockAgent>(config);
        repl = std::make_unique<ReplRunner>(*agent);
    }
};

// ---------------------------------------------------------------------------
// 1. Built-in commands are registered on construction
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, BuiltinCommandsRegistered) {
    EXPECT_TRUE(repl->hasCommand("/clear"));
    EXPECT_TRUE(repl->hasCommand("/help"));
    EXPECT_TRUE(repl->hasCommand("/model"));
    EXPECT_TRUE(repl->hasCommand("/history"));
    EXPECT_TRUE(repl->hasCommand("/resume"));
    EXPECT_TRUE(repl->hasCommand("/exit"));
    EXPECT_EQ(repl->commandCount(), 6u);
}

// ---------------------------------------------------------------------------
// 2. addCommand registers a custom command
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, AddCustomCommand) {
    EXPECT_FALSE(repl->hasCommand("/lint"));

    bool called = false;
    repl->addCommand("/lint", "Run linter",
        [&called](const std::string& /*args*/, Agent& /*agent*/) {
            called = true;
        });

    EXPECT_TRUE(repl->hasCommand("/lint"));
    EXPECT_EQ(repl->commandCount(), 7u);  // 6 built-in + 1 custom
}

// ---------------------------------------------------------------------------
// 3. tryDispatchCommand — slash command is dispatched
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, DispatchSlashCommand) {
    bool called = false;
    std::string receivedArgs;

    repl->addCommand("/test", "Test command",
        [&](const std::string& args, Agent& /*agent*/) {
            called = true;
            receivedArgs = args;
        });

    bool dispatched = repl->tryDispatchCommand("/test hello world");
    EXPECT_TRUE(dispatched);
    EXPECT_TRUE(called);
    EXPECT_EQ(receivedArgs, "hello world");
}

// ---------------------------------------------------------------------------
// 4. tryDispatchCommand — non-command returns false
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, DispatchNonCommand) {
    bool dispatched = repl->tryDispatchCommand("What is the weather?");
    EXPECT_FALSE(dispatched);
}

// ---------------------------------------------------------------------------
// 5. tryDispatchCommand — empty input returns false
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, DispatchEmptyInput) {
    bool dispatched = repl->tryDispatchCommand("");
    EXPECT_FALSE(dispatched);
}

// ---------------------------------------------------------------------------
// 6. tryDispatchCommand — unknown command handled gracefully (returns true)
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, DispatchUnknownCommand) {
    // Unknown commands are still recognized as command attempts (starts with /)
    // but print a message. They return true to prevent sending to LLM.
    bool dispatched = repl->tryDispatchCommand("/foobar");
    EXPECT_TRUE(dispatched);
}

// ---------------------------------------------------------------------------
// 7. tryDispatchCommand — /clear calls agent.clearHistory()
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, ClearCommandDispatch) {
    // /clear should not throw and should complete without error
    bool dispatched = repl->tryDispatchCommand("/clear");
    EXPECT_TRUE(dispatched);
}

// ---------------------------------------------------------------------------
// 8. tryDispatchCommand — /model with no args shows current model
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, ModelCommandNoArgs) {
    bool dispatched = repl->tryDispatchCommand("/model");
    EXPECT_TRUE(dispatched);
}

// ---------------------------------------------------------------------------
// 9. tryDispatchCommand — /model with arg changes model
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, ModelCommandWithArgs) {
    bool dispatched = repl->tryDispatchCommand("/model Qwen3-8B-GGUF");
    EXPECT_TRUE(dispatched);

    // Verify the model was changed
    EXPECT_EQ(agent->config().modelId, "Qwen3-8B-GGUF");
}

// ---------------------------------------------------------------------------
// 10. tryDispatchCommand — /help lists commands (smoke test)
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, HelpCommandDispatch) {
    bool dispatched = repl->tryDispatchCommand("/help");
    EXPECT_TRUE(dispatched);
}

// ---------------------------------------------------------------------------
// 11. tryDispatchCommand — /history without store prints message
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, HistoryWithoutStore) {
    // Should not throw even without a session store
    bool dispatched = repl->tryDispatchCommand("/history");
    EXPECT_TRUE(dispatched);
}

// ---------------------------------------------------------------------------
// 12. tryDispatchCommand — /history with store lists sessions
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, HistoryWithStore) {
    fs::path storeDir = fs::temp_directory_path() / testsupport::perProcess("gaia_repl_test_history");
    fs::remove_all(storeDir);

    auto store = std::make_shared<SessionStore>(storeDir.string());
    repl->setSessionStore(store);

    bool dispatched = repl->tryDispatchCommand("/history");
    EXPECT_TRUE(dispatched);

    fs::remove_all(storeDir);
}

// ---------------------------------------------------------------------------
// 13. tryDispatchCommand — /exit sets exit flag
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, ExitCommandDispatch) {
    bool dispatched = repl->tryDispatchCommand("/exit");
    EXPECT_TRUE(dispatched);
    // exitRequested_ is private, but we verify the command was dispatched
}

// ---------------------------------------------------------------------------
// 14. addCommand — overwrite an existing command
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, OverwriteExistingCommand) {
    bool customCalled = false;

    repl->addCommand("/clear", "Custom clear",
        [&customCalled](const std::string& /*args*/, Agent& /*agent*/) {
            customCalled = true;
        });

    repl->tryDispatchCommand("/clear");
    EXPECT_TRUE(customCalled);
    // Command count should not increase (overwrite, not add)
    EXPECT_EQ(repl->commandCount(), 6u);
}

// ---------------------------------------------------------------------------
// 15. Command args are trimmed
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, CommandArgsTrimmed) {
    std::string receivedArgs;

    repl->addCommand("/test", "Test",
        [&receivedArgs](const std::string& args, Agent& /*agent*/) {
            receivedArgs = args;
        });

    repl->tryDispatchCommand("/test   padded args   ");
    EXPECT_EQ(receivedArgs, "padded args");
}

// ---------------------------------------------------------------------------
// 16. Command with no args passes empty string
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, CommandNoArgsPasses) {
    std::string receivedArgs = "NOT_CALLED";

    repl->addCommand("/test", "Test",
        [&receivedArgs](const std::string& args, Agent& /*agent*/) {
            receivedArgs = args;
        });

    repl->tryDispatchCommand("/test");
    // When there's no space after the command name, the callback is still called
    // with an empty string for args.
    EXPECT_EQ(receivedArgs, "");
}

// ---------------------------------------------------------------------------
// 17. setSessionStore and setResumeId — basic setter smoke test
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, SessionStoreSetters) {
    fs::path storeDir = fs::temp_directory_path() / testsupport::perProcess("gaia_repl_test_setters");
    fs::remove_all(storeDir);

    auto store = std::make_shared<SessionStore>(storeDir.string());
    repl->setSessionStore(store);
    repl->setResumeId("test-session-123");

    // No crash — setters work
    SUCCEED();

    fs::remove_all(storeDir);
}

// ---------------------------------------------------------------------------
// 18. setShowBanner — setter works
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, SetShowBanner) {
    repl->setShowBanner(false);
    repl->setShowBanner(true);
    SUCCEED();  // No crash
}

// ---------------------------------------------------------------------------
// 19. Custom prompt in constructor
// ---------------------------------------------------------------------------

TEST(ReplRunnerStandaloneTest, CustomPrompt) {
    AgentConfig config;
    config.silentMode = true;
    ReplMockAgent agent(config);
    ReplRunner repl(agent, ">> ");

    // Verify built-in commands still registered with custom prompt
    EXPECT_TRUE(repl.hasCommand("/clear"));
    EXPECT_EQ(repl.commandCount(), 6u);
}

// ---------------------------------------------------------------------------
// 20. Multiple custom commands
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, MultipleCustomCommands) {
    int lintCalls = 0;
    int reviewCalls = 0;
    int deployCalls = 0;

    repl->addCommand("/lint", "Run linter",
        [&lintCalls](const std::string&, Agent&) { ++lintCalls; });
    repl->addCommand("/review", "Code review",
        [&reviewCalls](const std::string&, Agent&) { ++reviewCalls; });
    repl->addCommand("/deploy", "Deploy",
        [&deployCalls](const std::string&, Agent&) { ++deployCalls; });

    EXPECT_EQ(repl->commandCount(), 9u);  // 6 built-in + 3 custom

    repl->tryDispatchCommand("/lint");
    repl->tryDispatchCommand("/review");
    repl->tryDispatchCommand("/deploy");
    repl->tryDispatchCommand("/lint");

    EXPECT_EQ(lintCalls, 2);
    EXPECT_EQ(reviewCalls, 1);
    EXPECT_EQ(deployCalls, 1);
}

// ---------------------------------------------------------------------------
// 21. Built-in command output is routable — the TUI cannot let commands write
//     to std::cout over the fullscreen screen.
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, BuiltinCommandOutputGoesToTheSink) {
    std::vector<std::string> captured;
    repl->setOutputSink([&captured](const std::string& text) { captured.push_back(text); });

    // Capture std::cout so a regression writing there is visible, not silent.
    std::ostringstream cout_capture;
    std::streambuf* previous = std::cout.rdbuf(cout_capture.rdbuf());

    repl->tryDispatchCommand("/help");
    repl->tryDispatchCommand("/model");
    repl->tryDispatchCommand("/clear");
    repl->tryDispatchCommand("/history");
    repl->tryDispatchCommand("/nope");

    std::cout.rdbuf(previous);

    EXPECT_EQ(captured.size(), 5u);
    EXPECT_EQ(cout_capture.str(), "") << "a built-in command wrote to std::cout";

    const std::string joined = [&captured] {
        std::string all;
        for (const auto& line : captured) all += line + "\n";
        return all;
    }();
    EXPECT_NE(joined.find("/model"), std::string::npos);       // /help lists commands
    EXPECT_NE(joined.find("Current model:"), std::string::npos);
    EXPECT_NE(joined.find("history cleared"), std::string::npos);
    EXPECT_NE(joined.find("No session store"), std::string::npos);
    EXPECT_NE(joined.find("Unknown command: /nope"), std::string::npos);
}

TEST_F(ReplRunnerTest, AnUnreadableSessionIsMarkedInHistoryAndRefusedOnResume) {
    const fs::path storeDir = fs::temp_directory_path() / testsupport::perProcess("gaia_repl_test_unreadable");
    fs::remove_all(storeDir);
    auto store = std::make_shared<SessionStore>(storeDir.string());
    Message hello;
    hello.role = MessageRole::USER;
    hello.content = "hello there";
    store->save("good-one", {hello});
    { std::ofstream(storeDir / "bad-one.json") << "{ not json"; }
    repl->setSessionStore(store);

    std::vector<std::string> captured;
    repl->setOutputSink([&captured](const std::string& text) { captured.push_back(text); });
    repl->tryDispatchCommand("/history");
    repl->setOutputSink(nullptr);
    ASSERT_EQ(captured.size(), 1u);
    EXPECT_NE(captured[0].find("bad-one  (unreadable: "), std::string::npos) << captured[0];
    EXPECT_NE(captured[0].find("good-one  (1 messages"), std::string::npos) << captured[0];

    repl->setResumeId("bad-one");
    repl->setShowBanner(false);
    repl->setUseTui(false);
    std::istringstream noInput;
    std::ostringstream out;
    std::streambuf* previousIn = std::cin.rdbuf(noInput.rdbuf());
    std::streambuf* previousOut = std::cout.rdbuf(out.rdbuf());
    repl->run();
    std::cout.rdbuf(previousOut);
    std::cin.rdbuf(previousIn);
    std::cin.clear();
    EXPECT_NE(out.str().find("Can't resume session bad-one: its file is unreadable"), std::string::npos)
        << out.str();
    EXPECT_EQ(out.str().find("Resumed session"), std::string::npos) << out.str();
    EXPECT_TRUE(agent->history().empty());

    fs::remove_all(storeDir);
}

TEST_F(ReplRunnerTest, ClearingTheSinkRestoresStdout) {
    repl->setOutputSink([](const std::string&) {});
    repl->setOutputSink(nullptr);

    std::ostringstream cout_capture;
    std::streambuf* previous = std::cout.rdbuf(cout_capture.rdbuf());
    repl->tryDispatchCommand("/model");
    std::cout.rdbuf(previous);

    EXPECT_NE(cout_capture.str().find("Current model:"), std::string::npos);
}

// ---------------------------------------------------------------------------
// 22. TUI selection — a piped/redirected stdout never gets a fullscreen screen
// ---------------------------------------------------------------------------

TEST_F(ReplRunnerTest, TuiIsDisabledWhenForcedOff) {
    repl->setUseTui(false);
    EXPECT_FALSE(repl->willUseTui());
}

TEST_F(ReplRunnerTest, TuiIsDisabledWhenStdoutIsNotATerminal) {
    // ctest redirects stdout, so auto-detection must decline the TUI here.
    EXPECT_FALSE(repl->willUseTui());
}

TEST(ReplInterruptDeathTest, ASecondCtrlCBeforeTheNextPromptExits) {
    EXPECT_EXIT(
        {
            gaia::replHandleInterrupt();  // the first asks the turn to stop
            gaia::replHandleInterrupt();
        },
        ::testing::ExitedWithCode(130), "");
}

// ---------------------------------------------------------------------------
// /clear and /resume keep the conversation they leave
// ---------------------------------------------------------------------------

namespace {
std::vector<Message> oneTurn(const std::string& said) {
    Message m;
    m.role = MessageRole::USER;
    m.content = said;
    return {m};
}
}  // namespace

TEST_F(ReplRunnerTest, ClearSavesTheConversationAndStartsAnother) {
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("repl-clear");
    fs::remove_all(dir);
    fs::create_directories(dir);
    auto store = std::make_shared<SessionStore>(dir.string());
    repl->setSessionStore(store);
    std::vector<std::string> out;
    repl->setOutputSink([&out](const std::string& text) { out.push_back(text); });

    agent->setHistory(oneTurn("first chat"));
    repl->tryDispatchCommand("/clear");
    EXPECT_TRUE(agent->history().empty());
    agent->setHistory(oneTurn("second chat"));
    repl->tryDispatchCommand("/clear");
    EXPECT_EQ(store->list().size(), 2u) << "the second chat must not replace the first";
    fs::remove_all(dir);
}

TEST_F(ReplRunnerTest, ResumeSavesThisConversationAndOpensTheOther) {
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("repl-resume");
    fs::remove_all(dir);
    fs::create_directories(dir);
    auto store = std::make_shared<SessionStore>(dir.string());
    store->save("earlier", oneTurn("the earlier chat"));
    repl->setSessionStore(store);
    std::vector<std::string> out;
    repl->setOutputSink([&out](const std::string& text) { out.push_back(text); });

    agent->setHistory(oneTurn("this chat"));
    repl->tryDispatchCommand("/resume earlier");
    ASSERT_EQ(agent->history().size(), 1u);
    EXPECT_EQ(agent->history()[0].content, "the earlier chat");
    EXPECT_EQ(store->list().size(), 2u) << "the chat left behind was not saved";

    repl->tryDispatchCommand("/resume no-such-chat");
    EXPECT_EQ(agent->history()[0].content, "the earlier chat") << "a failed resume must leave the open chat alone";
    EXPECT_NE(out.back().find("no-such-chat"), std::string::npos) << out.back();
    repl->tryDispatchCommand("/resume");
    EXPECT_NE(out.back().find("earlier"), std::string::npos) << "no id lists the saved sessions: " << out.back();
    fs::remove_all(dir);
}

TEST_F(ReplRunnerTest, AConversationThatCannotBeSavedIsNotCleared) {
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("repl-unsaved");
    fs::remove_all(dir);
    fs::create_directories(dir);
    auto store = std::make_shared<SessionStore>((dir / "sessions").string());
    fs::remove_all(dir / "sessions");
    std::ofstream(dir / "sessions") << "a file where the folder should be";
    repl->setSessionStore(store);
    std::vector<std::string> out;
    repl->setOutputSink([&out](const std::string& text) { out.push_back(text); });
    agent->setHistory(oneTurn("keep me"));
    repl->tryDispatchCommand("/clear");
    EXPECT_EQ(agent->history().size(), 1u);
    EXPECT_NE(out.back().find("was not cleared"), std::string::npos) << out.back();
    fs::remove_all(dir);
}
