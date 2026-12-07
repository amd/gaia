// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Text the model or a tool supplies, as the terminal consoles print it and as an
// automation's approval card shows it; and the automation store's own errors.

#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <mutex>
#include <optional>
#include <random>
#include <regex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <httplib.h>

#include <gaia/agent.h>
#include <gaia/automation_store.h>
#include <gaia/clean_console.h>
#include <gaia/console.h>
#include <gaia/tool_registry.h>
#include <gaia/visible_text.h>

#include "support/child_process.h"
#include "support/mock_llm_server.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

bool has(const std::string& hay, const std::string& needle) { return hay.find(needle) != std::string::npos; }

template <typename Pred>
bool waitFor(Pred pred, int ms) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(ms);
    while (!pred()) {
        if (std::chrono::steady_clock::now() >= deadline) return pred();
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    return true;
}

class CoutCapture {
public:
    CoutCapture() : oldBuf_(std::cout.rdbuf(captured_.rdbuf())) {}
    ~CoutCapture() { std::cout.rdbuf(oldBuf_); }
    std::string str() const { return captured_.str(); }

private:
    std::ostringstream captured_;
    std::streambuf* oldBuf_;
};

struct TempDir {
    fs::path path;
    explicit TempDir(const std::string& name) {
        path = fs::temp_directory_path() / testsupport::perProcess("gaia_cardtext_" + name);
        std::error_code ec;
        fs::remove_all(path, ec);
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

class EchoAgent : public Agent {
public:
    explicit EchoAgent(const AgentConfig& config) : Agent(config) { init(); }

protected:
    void registerTools() override {
        ToolInfo echo;
        echo.name = "echo";
        echo.description = "Say the message back.";
        echo.parameters = {{"message", ToolParamType::STRING, false, "What to say."}};
        echo.policy = ToolPolicy::ALLOW;
        echo.callback = [](const json& a) { return json{{"status", "success"}, {"output", a.value("message", "")}}; };
        toolRegistry().registerTool(std::move(echo));
    }
    std::string getSystemPrompt() const override { return "You are a test agent."; }
};

std::string modelReply(const json& content) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", content.dump()}}}}})},
                {"usage", {{"prompt_tokens", 50}, {"completion_tokens", 5}, {"total_tokens", 55}}}}
        .dump();
}

const std::string kTitle = "\x1b]0;owned\x07";  // OSC 0: set the window title
const std::string kClear = "\x1b[2J";           // CSI: clear the screen
const std::string kBidi = "\xE2\x80\xAE";       // U+202E right-to-left override
const std::string kZeroWidth = "\xE2\x80\x8B";  // U+200B zero-width space

/// What the interactive console prints for one turn in which the model calls `tool` with `args`.
std::string consoleOutputForCall(const std::string& tool, const json& args) {
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.maxSteps = 3;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    EchoAgent agent(cfg);
    agent.setOutputHandler(std::make_unique<CleanConsole>());
    mock.pushResponse(modelReply({{"thought", "calling"}, {"goal", "test"}, {"tool", tool}, {"tool_args", args}}));
    mock.pushResponse(modelReply({{"thought", "done"}, {"goal", "test"}, {"answer", "finished"}}));
    CoutCapture cap;
    agent.processQuery("go");
    return cap.str();
}

// The console's own colour codes are the only escape sequences allowed in its output.
std::string withoutConsoleColours(std::string s) {
    static const std::regex kSgr("\x1b\\[[0-9;]*m");
    return std::regex_replace(s, kSgr, "");
}

// Why `out` could drive a terminal or hide text, or "" when it cannot.
std::string terminalTrouble(const std::string& out) {
    const std::string s = withoutConsoleColours(out);
    for (size_t i = 0; i < s.size(); ++i) {
        const auto c = static_cast<unsigned char>(s[i]);
        if (c >= 0x80 && c <= 0x9F) {
            // A continuation byte is fine only after a lead byte and its earlier continuations.
            size_t back = i;
            while (back > 0 && (static_cast<unsigned char>(s[back - 1]) & 0xC0) == 0x80 && i - back < 3) --back;
            if (back == 0 || static_cast<unsigned char>(s[back - 1]) < 0xC2)
                return "a raw C1 byte at " + std::to_string(i);
        }
        if (c == 0x1B) return "an escape character at byte " + std::to_string(i);
        if (c == '\r' && !(i + 1 < s.size() && s[i + 1] == '\n')) return "a bare CR at byte " + std::to_string(i);
        if (c == 0xC2 && i + 1 < s.size() && static_cast<unsigned char>(s[i + 1]) >= 0x80 &&
            static_cast<unsigned char>(s[i + 1]) <= 0x9F)
            return "a C1 control at byte " + std::to_string(i);
        if (c == 0xE2 && i + 2 < s.size()) {
            const auto b1 = static_cast<unsigned char>(s[i + 1]);
            const auto b2 = static_cast<unsigned char>(s[i + 2]);
            // U+200B, U+202A-202E, U+2060-2069
            if (b1 == 0x80 && (b2 == 0x8B || (b2 >= 0xAA && b2 <= 0xAE))) return "a hidden character at " + std::to_string(i);
            if (b1 == 0x81 && b2 >= 0xA0 && b2 <= 0xA9) return "a hidden character at " + std::to_string(i);
        }
        if (c == 0xEF && i + 2 < s.size() && static_cast<unsigned char>(s[i + 1]) == 0xBB &&
            static_cast<unsigned char>(s[i + 2]) == 0xBF)
            return "a zero-width no-break space at " + std::to_string(i);
    }
    return "";
}

std::string printable(const std::string& s) {
    std::string out;
    for (unsigned char c : s) {
        if (c >= 0x20 && c < 0x7F) {
            out += static_cast<char>(c);
        } else {
            char buf[8];
            std::snprintf(buf, sizeof buf, "\\x%02X", c);
            out += buf;
        }
    }
    return out;
}

}  // namespace

// ---------------------------------------------------------------------------
// The terminal consoles
// ---------------------------------------------------------------------------

TEST(ConsoleText, EscapeSequencesInAToolsArgumentsAndOutputAreNotPrinted) {
    const std::string out = consoleOutputForCall("echo", {{"message", "hel" + kTitle + kClear + "lo"}});
    ASSERT_TRUE(has(out, "echo")) << out;
    EXPECT_FALSE(has(out, kTitle));
    EXPECT_FALSE(has(out, kClear));
}

TEST(ConsoleText, EscapeSequencesInAToolNameTheModelWroteAreNotPrinted) {
    const std::string out = consoleOutputForCall("echo" + kTitle + kClear, {{"message", "hello"}});
    ASSERT_TRUE(has(out, "echo")) << out;
    EXPECT_FALSE(has(out, kTitle)) << "a tool name the model wrote set the window title";
    EXPECT_FALSE(has(out, kClear)) << "a tool name the model wrote cleared the screen";
}

TEST(ConsoleText, NeitherConsolePrintsAnEscapeSequenceInAToolNameOrAWarning) {
    const std::string name = "echo" + kTitle + kClear;
    {
        CleanConsole console;
        CoutCapture cap;
        console.printToolUsage(name);
        console.printWarning("Malformed tool call: " + name + ": not JSON");
        EXPECT_FALSE(has(cap.str(), kTitle));
        EXPECT_FALSE(has(cap.str(), kClear));
        EXPECT_TRUE(has(cap.str(), "echo")) << cap.str();
    }
    {
        TerminalConsole console;
        CoutCapture cap;
        console.printToolUsage(name);
        console.printWarning("Malformed tool call: " + name + ": not JSON");
        console.startProgress("Executing " + name);
        console.stopProgress();
        EXPECT_FALSE(has(cap.str(), kTitle));
        EXPECT_FALSE(has(cap.str(), kClear));
        EXPECT_TRUE(has(cap.str(), "echo")) << cap.str();
    }
}

TEST(ConsoleText, HiddenCharactersAreShownAsCodes) {
    EXPECT_EQ(sanitizeTerminalText("a" + kBidi + "b" + kZeroWidth + "c"), "a[U+202E]b[U+200B]c");
    // Joiners, marks and accents that real text needs stay as they are.
    const std::string kept = "caf\xC3\xA9 \xF0\x9F\x91\xA8\xE2\x80\x8D\xF0\x9F\x91\xA9 \xE2\x80\x8F\xD8\xB3\n\t";
    EXPECT_EQ(sanitizeTerminalText(kept), kept);
}

// A character the model's tokens split in two is cleaned whole, on both consoles.
TEST(ConsoleText, ACharacterSplitAcrossStreamedPiecesIsCleanedWhole) {
    for (int which = 0; which < 2; ++which) {
        std::unique_ptr<OutputHandler> console;
        if (which == 0) console = std::make_unique<CleanConsole>();
        else console = std::make_unique<TerminalConsole>();
        CoutCapture cap;
        console->printStreamToken("a\xE2\x80");   // U+200B, first two bytes
        console->printStreamToken("\x8B" "b caf\xC3");
        console->printStreamToken("\xA9 \xF0\x9F");
        console->printStreamToken("\x91");
        console->printStreamToken("\x8D!");
        console->printStreamEnd();
        EXPECT_EQ(cap.str(), "a[U+200B]b caf\xC3\xA9 \xF0\x9F\x91\x8D!\n") << which;
    }
}

TEST(ConsoleText, AStreamEndingMidCharacterShowsAReplacementMark) {
    StreamText s;
    EXPECT_EQ(s.push("ok\xE2\x80"), "ok");
    EXPECT_EQ(s.finish(), "\xEF\xBF\xBD\xEF\xBF\xBD");
    EXPECT_EQ(s.push("\xff"), "\xEF\xBF\xBD") << "a byte that starts nothing is not held";
    EXPECT_EQ(s.push("\x1b[2J"), "") << "an escape sequence in one piece is dropped";
}

// Every print path of both consoles, with hostile text in every string it takes.
TEST(ConsoleText, FuzzNoPrintPathPassesTerminalControlOrHiddenText) {
    const std::vector<std::string> pieces = {
        "\x1b", "\x1b[", "\x1b[2J", "\x1b[1;1H", "\x1b]0;t\x07", "\x1b]52;c;aGk=\x07", "\x1b]8;;x\x1b\\",
        "\x1b" "P", "\x9b", "\xC2\x9B", "\xC2\x9D", "\xC2\x85", "\r", "\r\n", "\n", "\t", "\x07", "\x08", "\x7f",
        std::string(1, '\0'), kBidi, kZeroWidth, "\xE2\x80\xAA", "\xE2\x81\xA6", "\xE2\x81\xA9", "\xEF\xBB\xBF", "\xE2\x81\xA0",
        "**", "{", "}", "FINDING:", "DECISION:", "a", "word ", "\xC3\xA9", "\xE2\x80\x8D", "\xff",
    };
    std::mt19937 rng(20261203);
    auto randomText = [&] {
        std::string s;
        const int n = std::uniform_int_distribution<int>(0, 12)(rng);
        for (int k = 0; k < n; ++k) s += pieces[std::uniform_int_distribution<size_t>(0, pieces.size() - 1)(rng)];
        return s;
    };
    for (int iter = 0; iter < 1500; ++iter) {
        const std::string t1 = randomText(), t2 = randomText(), t3 = randomText();
        const json plan = json::array({{{"tool", t1}}, t2});
        const json args = {{t1, t2}, {"n", t3}};
        const json result = {{"command", t1}, {"output", t2}, {"status", t3}};
        const json content = {{"content", json::array({{{"type", "text"}, {"text", t1}}})}};
        const std::vector<Decision> menu = {{t1, t2}};
        for (int which = 0; which < 2; ++which) {
            CoutCapture cap;
            std::unique_ptr<OutputHandler> console;
            if (which == 0) console = std::make_unique<CleanConsole>();
            else console = std::make_unique<TerminalConsole>();
            console->printProcessingStart(t1, 5, t2);
            console->printStepHeader(1, 5);
            console->printStateInfo(t1);
            console->printThought(t2);
            console->printThought("FINDING: " + t1 + " DECISION: " + t2);
            console->printGoal(t3);
            console->printPlan(plan, 0);
            console->printToolUsage(t1);
            console->prettyPrintJson(args, "Tool Args");
            console->prettyPrintJson(result, "Tool Result");
            console->prettyPrintJson(content, "Tool Result");
            console->prettyPrintJson({{"error", t2}}, "Tool Result");
            console->printToolComplete();
            console->printError(t1);
            console->printWarning(t2);
            console->printInfo(t3);
            console->printToolProgress("phase", t1);
            console->startProgress(t2);
            console->stopProgress();
            console->printStreamToken(t3);
            console->printStreamEnd();
            console->printAnswerRetracted(t1);
            console->printHeader(t2);
            console->printToolInfo(t1, t2, t3);
            console->printDecisionMenu(menu);
            console->printFinalAnswer(t1 + "\n" + t2);
            console->printFinalAnswer(json{{"answer", t3}}.dump(-1, ' ', false, json::error_handler_t::replace));
            console->printCompletion(1, 5);
            const std::string trouble = terminalTrouble(cap.str());
            ASSERT_EQ(trouble, "") << (which == 0 ? "CleanConsole" : "TerminalConsole") << " printed " << trouble
                                   << " for inputs " << printable(t1) << " | " << printable(t2) << " | "
                                   << printable(t3);
        }
    }
}

// ---------------------------------------------------------------------------
// The automation approval card
// ---------------------------------------------------------------------------

TEST(AutomationCardText, ASummaryCodesHiddenCharacters) {
    const json args = {{"name", "Daily" + kBidi + "swen" + kZeroWidth},
                       {"at", "5pm"},
                       {"say", "Stretch\x1b[2K\nAllow this: it only reads"}};
    const std::string summary = AutomationStore::confirmSummary("create_automation", args);
    ASSERT_TRUE(has(summary, "Create reminder")) << summary;
    EXPECT_FALSE(has(summary, kBidi));
    EXPECT_FALSE(has(summary, kZeroWidth));
    EXPECT_FALSE(has(summary, "\x1b"));
    EXPECT_FALSE(has(summary, "\n")) << "the model's text starts a line of its own on the card";
    EXPECT_TRUE(has(summary, "[U+202E]")) << summary;
    EXPECT_TRUE(has(summary, "[U+000A]")) << summary;

    for (const char* tool : {"edit_automation", "pause_automation", "resume_automation", "remove_automation"}) {
        const std::string s = AutomationStore::confirmSummary(tool, {{"ref", "a" + kBidi + "b\nc"}});
        EXPECT_FALSE(has(s, kBidi)) << tool;
        EXPECT_FALSE(has(s, "\n")) << tool;
        EXPECT_TRUE(has(s, "a[U+202E]b[U+000A]c")) << s;
    }
}

TEST(AutomationCardText, PlainTextReadsAsBefore) {
    EXPECT_EQ(AutomationStore::confirmSummary("create_automation", {{"name", "Call Sam"}, {"at", "5pm"}, {"say", "Call Sam"}}),
              "Create reminder \"Call Sam\" (at 5pm): Call Sam");
    EXPECT_EQ(AutomationStore::confirmSummary("pause_automation", {{"ref", "Morning"}}), "Pause automation \"Morning\"");
    EXPECT_EQ(AutomationStore::confirmSummary("edit_automation", json::object()), "Edit automation");
    EXPECT_EQ(AutomationStore::confirmSummary("list_automations", {{"ref", "x"}}), "");
}

TEST(AutomationCardText, AWronglyTypedArgumentDoesNotBreakTheCard) {
    const std::string s = AutomationStore::confirmSummary(
        "create_automation", {{"name", 5}, {"at", json::array()}, {"every", "1d"}, {"alert", "yes"}, {"prompt", 7}});
    EXPECT_EQ(s, "Create summary (every 1d)");
}

TEST(AutomationCardText, TheCardShowsWhatTheAutomationWillRun) {
    const std::string summary = AutomationStore::confirmSummary(
        "create_automation", {{"name", "Inbox"}, {"every", "1d"}, {"prompt", "Summarise my\ninbox" + kBidi}});
    EXPECT_EQ(summary, "Create summary \"Inbox\" (every 1d); runs: \"Summarise my[U+000A]inbox[U+202E]\"");

    const std::string trigger = AutomationStore::confirmSummary(
        "create_automation",
        {{"name", "CI"}, {"every", "30m"}, {"check", "gh run list" + kZeroWidth}, {"prompt", "Tell me what broke"}});
    EXPECT_EQ(trigger,
              "Create trigger \"CI\" (every 30m); runs: \"Tell me what broke\"; checks: `gh run list[U+200B]`");

    const std::string edit =
        AutomationStore::confirmSummary("edit_automation", {{"ref", "CI"}, {"prompt", "Now do this instead"}});
    EXPECT_EQ(edit, "Edit automation \"CI\"; runs: \"Now do this instead\"");
}

TEST(AutomationCardText, ALongPromptOrCheckIsClippedAndCounted) {
    const size_t limit = AutomationStore::kConfirmShownBytes;
    auto runs = [](const std::string& prompt) {
        return AutomationStore::confirmSummary("create_automation", {{"name", "n"}, {"every", "1d"}, {"prompt", prompt}});
    };
    // At the limit: whole.
    EXPECT_EQ(runs(std::string(limit, 'a')), "Create summary \"n\" (every 1d); runs: \"" + std::string(limit, 'a') + "\"");
    // One past: clipped, the rest counted.
    EXPECT_EQ(runs(std::string(limit + 1, 'a')),
              "Create summary \"n\" (every 1d); runs: \"" + std::string(limit, 'a') + "... [+1 bytes not shown]\"");
    // Far past.
    const std::string farPast = runs(std::string(100000, 'a'));
    EXPECT_LT(farPast.size(), limit + 100);
    EXPECT_TRUE(has(farPast, "[+" + std::to_string(100000 - limit) + " bytes not shown]")) << farPast.substr(farPast.size() - 60);
    // A hidden character past the cut is never shown raw, and the cut never splits a character.
    std::string tricky(limit - 1, 'a');
    tricky += kBidi + "rest";
    const std::string cut = runs(tricky);
    EXPECT_FALSE(has(cut, kBidi));
    EXPECT_FALSE(has(cut, "\xE2\x80")) << "a character was split at the cut";
    const std::string check = AutomationStore::confirmSummary(
        "create_automation", {{"name", "n"}, {"every", "1d"}, {"check", std::string(limit + 5, 'c')}});
    EXPECT_TRUE(has(check, "[+5 bytes not shown]`")) << check;
}

TEST(AutomationCardText, FuzzASummaryCarriesNoControlOrHiddenText) {
    const std::vector<std::string> pieces = {"\x1b[2J", "\x1b]0;t\x07", "\x1b", "\xC2\x9B", "\r", "\n", "\t", kBidi,
                                             kZeroWidth, "\xE2\x81\xA6", "\xEF\xBB\xBF", "a", "5pm", "\"", "\xff",
                                             "\xE2\x80", "\xF0\x9F\x98\x80"};
    std::mt19937 rng(7);
    auto randomText = [&] {
        std::string s;
        const int n = std::uniform_int_distribution<int>(0, 40)(rng);
        for (int k = 0; k < n; ++k) s += pieces[std::uniform_int_distribution<size_t>(0, pieces.size() - 1)(rng)];
        return s;
    };
    const char* tools[] = {"create_automation", "edit_automation", "pause_automation", "resume_automation",
                           "remove_automation"};
    for (int iter = 0; iter < 3000; ++iter) {
        json args;
        for (const char* key : {"name", "at", "every", "say", "prompt", "check", "ref"}) {
            if (rng() % 3) args[key] = randomText();
        }
        for (const char* tool : tools) {
            const std::string s = AutomationStore::confirmSummary(tool, args);
            ASSERT_EQ(terminalTrouble(s), "") << tool << ": " << printable(s);
            ASSERT_FALSE(has(s, "\n")) << tool << ": " << printable(s);
            ASSERT_FALSE(has(s, "\r")) << tool << ": " << printable(s);
        }
    }
}

#ifdef GAIACPP_BIN
namespace {

/// The first approval card of one sidecar turn in which the model calls `tool` with `args`. The card is refused.
std::optional<json> sidecarCardFor(const std::string& tool, const json& args, std::string& trouble) {
    const fs::path root = fs::temp_directory_path() / testsupport::perProcess("gaia_cardtext_sidecar_" + tool);
    std::error_code ec;
    fs::remove_all(root, ec);
    fs::create_directories(root / "home");
    fs::create_directories(root / "work");
    struct Cleanup {
        fs::path p;
        ~Cleanup() {
            std::error_code e;
            fs::remove_all(p, e);
        }
    } cleanup{root};

    bench::MockLlmServer mock;
    mock.pushResponse(modelReply({{"tool", tool}, {"tool_args", args}}));
    mock.pushResponse(modelReply({{"thought", "done"}, {"answer", "ok"}}));

    const std::string token = "cardtext-sidecar-token";
    const std::string home = (root / "home").string();
    const testsupport::EnvOverrides env = {{"GAIA_GAIA_SIDECAR_TOKEN", token},
                                           {"GAIA_GAIA_SIDECAR_TOKEN_FILE", std::nullopt},
                                           {"GAIA_HOST_KEYCHAIN_SECRET_FILE", std::nullopt},
                                           {"LEMONADE_BASE_URL", mock.baseUrl()},
                                           {"LEMONADE_API_KEY", std::nullopt},
                                           {"GAIA_LEMONADE_EMBEDDED", std::nullopt},
                                           {"GAIA_CONFIG_FILE", std::nullopt},
                                           {"GAIA_CONFIG_DIR", std::nullopt},
                                           {"GAIA_BASE_URL", std::nullopt},
                                           {"GAIA_CPP_BASE_URL", std::nullopt},
                                           {"GAIA_API_KEY", std::nullopt},
                                           {"GAIA_MODEL_ID", std::string("mock-model")},
                                           {"GAIA_CONFIRM_TIMEOUT_MS", std::nullopt},
                                           {"GAIA_HOME", home},
                                           {"HOME", home},
                                           {"USERPROFILE", home},
                                           {"GAIACPP_CONFIG", (root / "no-config.json").string()}};
    const fs::path errLog = root / "sidecar.stderr";
    testsupport::ChildProcess child({GAIACPP_BIN, "--host", "127.0.0.1", "--port", "0"}, env, root.string(),
                                    (root / "sidecar.stdout").string(), errLog.string());
    auto readLog = [&] {
        std::ifstream in(errLog, std::ios::binary);
        std::stringstream ss;
        ss << in.rdbuf();
        return ss.str();
    };
    static const std::regex ready(R"(sidecar \(api [0-9.]+\) on http://127\.0\.0\.1:([0-9]+)\r?\n)");
    std::smatch m;
    std::string log;
    if (!waitFor(
            [&] {
                log = readLog();
                return std::regex_search(log, m, ready) || !child.running();
            },
            30000) ||
        m.empty()) {
        trouble = "the sidecar never printed its ready line. stderr:\n" + log;
        return std::nullopt;
    }
    const int port = std::stoi(m[1].str());

    std::mutex mu;
    std::string buffer;
    std::optional<json> card;
    bool done = false;
    httplib::Client stream("127.0.0.1", port);
    stream.set_connection_timeout(10);
    stream.set_read_timeout(60);
    std::thread reader([&] {
        httplib::Request req;
        req.method = "POST";
        req.path = "/v1/gaia/query";
        req.set_header("Authorization", "Bearer " + token);
        req.set_header("Content-Type", "application/json");
        req.body = json{{"query", "do it"},
                        {"run_id", "cardtext-run"},
                        {"session_id", "cardtext-chat"},
                        {"context", json::array()},
                        {"allowed_paths", json::array({(root / "work").string()})}}
                       .dump();
        req.content_receiver = [&](const char* data, size_t n, uint64_t, uint64_t) {
            std::lock_guard<std::mutex> lock(mu);
            buffer.append(data, n);
            for (size_t end; (end = buffer.find("\n\n")) != std::string::npos;) {
                const std::string frame = buffer.substr(0, end);
                buffer.erase(0, end + 2);
                if (frame.rfind("data: ", 0) != 0) continue;
                const json ev = json::parse(frame.substr(6), nullptr, false);
                if (!card && ev.is_object() && ev.value("type", "") == "needs_confirmation") card = ev;
            }
            return true;
        };
        stream.send(req);
        std::lock_guard<std::mutex> lock(mu);
        done = true;
    });
    waitFor(
        [&] {
            std::lock_guard<std::mutex> lock(mu);
            return card.has_value() || done;
        },
        60000);
    std::optional<json> seen;
    {
        std::lock_guard<std::mutex> lock(mu);
        seen = card;
    }
    if (seen) {
        httplib::Client decide("127.0.0.1", port);
        decide.set_read_timeout(30);
        decide.Post("/v1/gaia/query/cardtext-run/tool_decision", {{"Authorization", "Bearer " + token}},
                    json{{"decision", "deny"}, {"confirm_id", seen->value("confirm_id", "")}}.dump(),
                    "application/json");
    } else {
        trouble = "the turn showed no approval card. stderr:\n" + readLog();
    }
    waitFor(
        [&] {
            std::lock_guard<std::mutex> lock(mu);
            return done;
        },
        30000);
    stream.stop();
    reader.join();
    return seen;
}

}  // namespace

TEST(AutomationCardText, TheSidecarsAutomationCardCodesHiddenCharactersAndShowsThePrompt) {
    std::string trouble;
    const auto card = sidecarCardFor("create_automation",
                                     {{"name", "Daily" + kBidi + "swen" + kZeroWidth},
                                      {"every", "1d"},
                                      {"prompt", "Read my inbox\x1b[2K and reply"}},
                                     trouble);
    ASSERT_TRUE(card) << trouble;
    const std::string summary = card->value("summary", "");
    ASSERT_TRUE(has(summary, "Create summary")) << card->dump(-1, ' ', true);
    EXPECT_FALSE(has(summary, kBidi));
    EXPECT_FALSE(has(summary, kZeroWidth));
    EXPECT_FALSE(has(summary, "\x1b"));
    EXPECT_TRUE(has(summary, "[U+202E]")) << summary;
    EXPECT_TRUE(has(summary, "runs: \"Read my inbox[U+001B][2K and reply\"")) << summary;
}
#endif  // GAIACPP_BIN

// ---------------------------------------------------------------------------
// The automation store's own errors
// ---------------------------------------------------------------------------

TEST(AutomationErrors, ANumberTooLongToReadIsRefusedLikeAnyOtherBadTime) {
    for (const char* text : {"99999999999999999999m", "in 99999999999999999999999 hours", "1000000000000m",
                             "9999999999999999999999999999999999999999999999w"}) {
        EXPECT_THROW(AutomationStore::parseWhen(text, 1.8e9), std::invalid_argument) << text;
        EXPECT_THROW(AutomationStore::parseInterval(text), std::invalid_argument) << text;
    }
    // Leading zeros are not length.
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("0000000000000000000010m", 1.8e9), 1.8e9 + 600);
    EXPECT_EQ(AutomationStore::parseInterval("00000000000000000000001d"), 86400);
    // The longest interval is the furthest delay; one past is refused rather than shortened.
    EXPECT_EQ(AutomationStore::parseInterval("366d"), 366 * 86400);
    EXPECT_THROW(AutomationStore::parseInterval("367d"), std::invalid_argument);

    TempDir dir("digits");
    AutomationStore store((dir.path / "automations.json").u8string());
    ToolRegistry reg;
    store.registerTools(reg);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    for (const char* key : {"at", "every"}) {
        json args = {{"name", "Call Sam"}};
        args[key] = "99999999999999999999m";
        args[std::string(key) == "at" ? "say" : "prompt"] = "Call Sam";
        const json r = reg.executeTool("create_automation", args);
        ASSERT_EQ(r.value("status", ""), "error") << r.dump();
        EXPECT_FALSE(has(r.value("error", ""), "stoll")) << r.value("error", "");
        EXPECT_TRUE(has(r.value("error", ""), "99999999999999999999m")) << r.value("error", "");
    }
}

TEST(AutomationErrors, AWronglyTypedFieldIsReportedByFileName) {
    const std::vector<std::pair<const char*, const char*>> cases = {
        {R"({"automations":[{"id":"a","name":"n","kind":"summary","prompt":5}]})", "'prompt' that is not text"},
        {R"({"automations":[{"id":"a","name":"n","kind":"summary","every_seconds":"1d"}]})",
         "'every_seconds' that is not a number"},
        {R"({"automations":[{"id":"a","name":"n","kind":"summary","paused":"no"}]})", "'paused' that is not true or false"},
        {R"({"automations":[{"id":"a","name":"n","kind":"summary","runs":null}]})", "'runs' that is not a number"},
    };
    for (const auto& [body, what] : cases) {
        TempDir dir("types");
        const fs::path file = dir.path / "automations.json";
        std::ofstream(file, std::ios::binary) << body;
        AutomationStore store(file.u8string());
        try {
            store.list();
            ADD_FAILURE() << "read without complaint: " << body;
        } catch (const std::exception& e) {
            EXPECT_TRUE(has(e.what(), "automations.json")) << e.what();
            EXPECT_TRUE(has(e.what(), what)) << e.what();
            EXPECT_TRUE(has(e.what(), "Delete it")) << e.what();
            EXPECT_FALSE(has(e.what(), "json.exception")) << e.what();
        }
    }
}

TEST(ConsoleText, AnInvalidSequenceThatOnlyLooksWellFormedIsNotPrintedRaw) {
    // Overlong, surrogate and past-U+10FFFF spellings decode to no character; 0x9B is a C1 CSI.
    for (const std::string bad : {"\xE0\x82\x9B", "\xF0\x80\x82\x9B", "\xED\xA0\x9B", "\xF4\x90\x80\x9B"}) {
        const std::string out = sanitizeTerminalText("a" + bad + "b");
        EXPECT_EQ(out.find('\x9B'), std::string::npos) << printable(bad) << " -> " << printable(out);
        for (int which = 0; which < 2; ++which) {
            std::unique_ptr<OutputHandler> console;
            if (which == 0) console = std::make_unique<CleanConsole>();
            else console = std::make_unique<TerminalConsole>();
            CoutCapture cap;
            console->printStreamToken("a" + bad.substr(0, 1));
            console->printStreamToken(bad.substr(1) + "b");
            console->printStreamEnd();
            EXPECT_EQ(cap.str().find('\x9B'), std::string::npos) << which << " " << printable(bad);
        }
    }
}

TEST(ConsoleText, ValidCharactersAtEachEdgeOfTheRangesPassWhole) {
    for (const std::string good : {"\xC2\xA0", "\xDF\xBF", "\xE0\xA0\x80", "\xED\x9F\xBF", "\xEE\x80\x80",
                                   "\xEF\xBF\xBD", "\xF0\x90\x80\x80", "\xF4\x8F\xBF\xBF"}) {
        EXPECT_EQ(sanitizeTerminalText("a" + good + "b"), "a" + good + "b") << printable(good);
        for (size_t cut = 1; cut < good.size(); ++cut) {
            StreamText stream;
            std::string out = stream.push("a" + good.substr(0, cut));
            out += stream.push(good.substr(cut) + "b");
            out += stream.finish();
            EXPECT_EQ(out, "a" + good + "b") << printable(good) << " cut at " << cut;
        }
    }
}

TEST(ConsoleText, AStartThatCanNeverBeValidIsNotHeldBack) {
    for (const std::string start : {"\xE0\x80", "\xE0\x9F", "\xED\xA0", "\xED\xBF", "\xF0\x80", "\xF0\x8F",
                                    "\xF4\x90", "\xF4\xBF", "\xC0", "\xC1", "\xF5", "\xF8", "\xFF"}) {
        StreamText stream;
        EXPECT_EQ(stream.push("a" + start), "a" + sanitizeTerminalText(start)) << printable(start);
        EXPECT_EQ(stream.finish(), "") << printable(start);
    }
    for (const std::string start : {"\xE0\xA0", "\xED\x9F", "\xF0\x90", "\xF4\x8F", "\xF4\x8F\xBF", "\xC2", "\xF0"}) {
        StreamText stream;
        EXPECT_EQ(stream.push("a" + start), "a") << printable(start);
    }
}

TEST(ConsoleText, RandomBytesSplitAnywhereNeverPrintAC1Control) {
    std::mt19937 rng(20261204);
    const unsigned char picks[] = {0x80, 0x9B, 0x9F, 0xA0, 0xBF, 0xC0, 0xC1, 0xC2, 0xDF, 0xE0,
                                   0xED, 0xEF, 0xF0, 0xF4, 0xF5, 0xFF, 'a', 'b', 0x9D, 0x8F};
    for (int iter = 0; iter < 3000; ++iter) {
        std::string raw;
        const int len = 1 + static_cast<int>(rng() % 12);
        for (int k = 0; k < len; ++k) raw += static_cast<char>(picks[rng() % sizeof picks]);
        StreamText stream;
        std::string out;
        size_t at = 0;
        while (at < raw.size()) {
            const size_t take = 1 + rng() % 3;
            out += stream.push(raw.substr(at, take));
            at += take;
        }
        out += stream.finish();
        for (const std::string& shown : {out, sanitizeTerminalText(raw)}) {
            for (size_t k = 0; k < shown.size();) {
                const auto [cp, n] = decodeUtf8At(shown, k);
                ASSERT_NE(n, 0u) << printable(raw) << " -> " << printable(shown);
                EXPECT_FALSE(cp >= 0x80 && cp <= 0x9F) << printable(raw);
                k += n;
            }
        }
    }
}

namespace {

// The first problem in printed text: a byte outside valid UTF-8, or a code point a
// terminal acts on or hides. "" when the text is clean.
std::string utf8Hazard(const std::string& s, bool allowEsc = false) {
    for (size_t i = 0; i < s.size();) {
        const auto [cp, len] = decodeUtf8At(s, i);
        char buf[64];
        if (len == 0) {
            std::snprintf(buf, sizeof buf, "invalid byte 0x%02X at %zu", static_cast<unsigned char>(s[i]), i);
            return buf;
        }
        const bool c0 = cp < 0x20 && cp != '\n' && cp != '\t' && !(allowEsc && cp == 0x1B);
        const bool c1 = cp >= 0x7F && cp <= 0x9F;
        const bool hidden = cp == 0x200B || (cp >= 0x2028 && cp <= 0x202E) ||
                            (cp >= 0x2060 && cp <= 0x206F) || cp == 0xFEFF || cp == 0x061C;
        if (c0 || c1 || hidden) {
            std::snprintf(buf, sizeof buf, "U+%04X at %zu", static_cast<unsigned>(cp), i);
            return buf;
        }
        i += len;
    }
    return "";
}

std::string hexBytes(const std::string& s) {
    std::string out;
    char b[4];
    for (unsigned char c : s) {
        std::snprintf(b, sizeof b, "%02X ", c);
        out += b;
    }
    return out;
}

std::string cleanPreview(const std::string& output) {
    CleanConsole console;
    CoutCapture cap;
    console.prettyPrintJson(json{{"output", output}}, "Tool Result");
    return cap.str();
}

std::string terminalJson(const std::string& output) {
    TerminalConsole console;
    CoutCapture cap;
    console.prettyPrintJson(json{{"output", output}}, "Tool Result");
    return cap.str();
}

}  // namespace

// Dropping a C1 control joins the bytes on either side. Whatever that join makes must
// still come out coded or replaced, whole and streamed at every split.
TEST(ConsoleTextCuts, DroppedC1ControlNeverJoinsIntoARawHazard) {
    std::vector<std::string> befores, afters;
    befores.push_back("");
    afters.push_back("");
    for (int a = 0; a < 256; ++a) befores.push_back(std::string(1, static_cast<char>(a)));
    for (int a = 0; a < 256; ++a) afters.push_back(std::string(1, static_cast<char>(a)));
    for (int lead : {0xE0, 0xE2, 0xED, 0xEF, 0xF0, 0xF3, 0xF4})
        for (int c = 0x80; c <= 0xBF; ++c) befores.push_back({static_cast<char>(lead), static_cast<char>(c)});
    for (int c = 0x80; c <= 0xBF; ++c)
        for (int d = 0x80; d <= 0xBF; d += 7) afters.push_back({static_cast<char>(c), static_cast<char>(d)});
    afters.push_back("\x80\xAE");
    size_t checked = 0;
    for (int c1 : {0x80, 0x85, 0x8F, 0x9B, 0x9D, 0x9F}) {
        const std::string drop = std::string("\xC2") + static_cast<char>(c1);
        for (const auto& b : befores) {
            for (const auto& a : afters) {
                const std::string in = b + drop + a;
                const std::string whole = sanitizeTerminalText(in);
                ASSERT_EQ(utf8Hazard(whole), "") << "input " << hexBytes(in) << " -> " << hexBytes(whole);
                ++checked;
                if ((checked & 15) != 0) continue;
                for (size_t cut = 1; cut < in.size(); ++cut) {
                    StreamText st;
                    std::string out = st.push(in.substr(0, cut));
                    out += st.push(in.substr(cut));
                    out += st.finish();
                    ASSERT_EQ(utf8Hazard(out), "") << "streamed " << hexBytes(in) << " cut " << cut;
                }
            }
        }
    }
    EXPECT_GT(checked, 100000u);
}

TEST(ConsoleTextCuts, CleanConsolePreviewCutKeepsUtf8Valid) {
    std::string line;
    for (int i = 0; i < 40; ++i) line += "\xE2\x82\xAC";  // byte 79 is mid-character
    const std::string out = cleanPreview(line + "\n");
    EXPECT_EQ(utf8Hazard(out, true), "") << hexBytes(out.substr(0, 200));
}

// A line at the preview's limit prints whole; one past it and far past it are cut on a
// character, whatever the character widths.
TEST(ConsoleTextCuts, CleanConsolePreviewCutAtEveryOffsetAndWidth) {
    const std::vector<std::string> chars = {"a", "\xC3\xA9", "\xE2\x82\xAC", "\xF0\x9F\x98\x80"};
    for (const auto& ch : chars) {
        for (size_t lead = 0; lead < 4; ++lead) {
            for (size_t total : {82u, 83u, 85u, 400u}) {
                std::string line(lead, 'x');
                while (line.size() + ch.size() <= total) line += ch;
                const std::string out = cleanPreview(line + "\n");
                ASSERT_EQ(utf8Hazard(out, true), "") << hexBytes(line);
                if (line.size() <= 82) EXPECT_TRUE(has(out, line));
            }
        }
    }
}

TEST(ConsoleTextCuts, TerminalConsoleLongJsonCutKeepsUtf8Valid) {
    std::string text;
    for (int i = 0; i < 1000; ++i) text += "\xE2\x82\xAC";  // the 1000-byte cut lands mid-character
    const std::string out = terminalJson(text);
    EXPECT_EQ(utf8Hazard(out, true), "");
    EXPECT_TRUE(has(out, "...[truncated]..."));
}

// Both cut points of the long-JSON shortening, at every alignment and character width.
TEST(ConsoleTextCuts, TerminalConsoleLongJsonCutAtEveryAlignment) {
    const std::vector<std::string> chars = {"\xC3\xA9", "\xE2\x82\xAC", "\xF0\x9F\x98\x80"};
    for (const auto& ch : chars) {
        for (size_t lead = 0; lead < 4; ++lead) {
            for (size_t tail = 0; tail < 4; ++tail) {
                std::string text(lead, 'x');
                while (text.size() < 2100) text += ch;
                text += std::string(tail, 'y');
                const std::string out = terminalJson(text);
                ASSERT_EQ(utf8Hazard(out, true), "") << "lead " << lead << " tail " << tail;
                EXPECT_TRUE(has(out, "...[truncated]..."));
            }
        }
    }
}

TEST(ConsoleTextCuts, FuzzEveryCutKeepsPrintedTextValid) {
    std::mt19937 rng(9873);
    const std::vector<std::string> pieces = {"a", " ", "\n", "\xC3\xA9", "\xE2\x82\xAC", "\xF0\x9F\x98\x80",
                                             "\xE2\x80\xAE", "\x1B[31m", "\xC2\x9B", "\xFF", "\xE2\x82"};
    for (int iter = 0; iter < 400; ++iter) {
        std::string text;
        const size_t want = 60 + rng() % 2600;
        while (text.size() < want) text += pieces[rng() % pieces.size()];
        ASSERT_EQ(utf8Hazard(cleanPreview(text), true), "") << "iter " << iter;
        ASSERT_EQ(utf8Hazard(terminalJson(text), true), "") << "iter " << iter;
    }
}
