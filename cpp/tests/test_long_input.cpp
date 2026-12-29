// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A request holding a very long unbroken run (letters, hex, a slash-joined path) must cost time
// in step with its length: checked on the functions that read it, through `gaiacpp -p`, and
// through `gaiacpp serve`, which must also stay stoppable.

#include <gtest/gtest.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <sstream>
#include <string>
#include <thread>

#include <httplib.h>

#ifndef _WIN32
#include <csignal>
#include <unistd.h>
#endif

#include "gaia/agent.h"
#include "gaia/api_server.h"
#include "gaia/process.h"
#include "gaia/shell_guard.h"
#include "gaia/types.h"
#include "../agents/gaiacpp/bash_tools.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include "support/child_process.h"
#include "support/mock_llm_server.h"
#include "support/wait_until.h"

using gaia::json;

namespace {

namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;

double secondsSince(Clock::time_point start) {
    return std::chrono::duration<double>(Clock::now() - start).count();
}

std::string repeated(const std::string& unit, size_t bytes) {
    std::string out;
    out.reserve(bytes + unit.size());
    while (out.size() < bytes) out += unit;
    out.resize(bytes);
    return out;
}

// Long unbroken runs of several kinds, and ones built to defeat a cut at a fixed run length.
std::map<std::string, std::string> pathologicalShapes(size_t bytes) {
    return {{"letters", std::string(bytes, 'A')},
            {"hex", repeated("0123456789abcdef", bytes)},
            {"path segments", repeated("seg/", bytes)},
            {"dotted name", repeated("a.b-c~d&e", bytes)},
            {"runs of 255", repeated(std::string(255, 'A') + " ", bytes)},
            {"figures", repeated("12,345.67;", bytes)},
            {"words", repeated("lorem ipsum dolor ", bytes)},
            {"spaces", "a" + std::string(bytes - 2, ' ') + "b"},
            {"blank lines", "a" + std::string(bytes - 2, '\n') + "b"},
            {"multibyte", repeated("\xC3\xA9", bytes)}};
}

std::string finalAnswer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})},
                {"usage", {{"prompt_tokens", 10}, {"completion_tokens", 2}, {"total_tokens", 12}}}}
        .dump();
}

TEST(LongInput, TextForChecksBoundsLengthAndRuns) {
    for (const auto& [name, text] : pathologicalShapes(1 << 20)) {
        const auto start = Clock::now();
        const std::string out = gaia::textForChecks(text);
        EXPECT_LT(secondsSince(start), 0.5) << name;
        EXPECT_LE(out.size(), 64u * 1024 + 1024) << name;
        size_t run = 0, longest = 0, spaces = 0, longestSpaces = 0;
        for (const char c : out) {
            const bool space = c == ' ' || c == '\n';
            run = space ? 0 : run + 1;
            spaces = space ? spaces + 1 : 0;
            longest = (std::max)(longest, run);
            longestSpaces = (std::max)(longestSpaces, spaces);
        }
        // A cut waits for a character boundary, so a run may pass the limit by one character.
        EXPECT_LE(longest, 256u + 4) << name;
        EXPECT_LE(longestSpaces, 256u + 5) << name;
    }
}

TEST(LongInput, TextForChecksLeavesOrdinaryTextAlone) {
    const std::string request = "Summarise report.md and the totals in data/q3-sales.csv, then write notes.txt.\n\n"
                                "Keep it under 200 words. Caf\xC3\xA9 names stay as written.";
    EXPECT_EQ(gaia::textForChecks(request), request);
    EXPECT_EQ(gaia::textForChecks(""), "");
}

TEST(LongInput, TextForChecksKeepsTheStartAndTheEndOfALongRequest) {
    const std::string text = "FIRST words " + repeated("filler text ", 300000) + " LAST words";
    const std::string out = gaia::textForChecks(text);
    EXPECT_EQ(out.rfind("FIRST words", 0), 0u);
    EXPECT_NE(out.find("LAST words"), std::string::npos);
    EXPECT_LT(out.size(), text.size());
}

TEST(LongInput, TextForChecksNeverSplitsACharacter) {
    for (const size_t limit : {7u, 8u, 9u, 255u, 256u, 257u}) {
        const std::string out = gaia::textForChecks(repeated("\xE2\x82\xAC", 3000), 64 * 1024, limit);
        for (size_t i = 0; i < out.size();) {
            if (out[i] == ' ') {
                ++i;
                continue;
            }
            ASSERT_EQ(out.compare(i, 3, "\xE2\x82\xAC"), 0) << "broken character at " << i << ", limit " << limit;
            i += 3;
        }
    }
}

TEST(LongInput, NamedFilesMatchesThePatternItReplaced) {
    static const std::regex namedFile(
        R"([\w.&~-]+\.(?:md|txt|csv|tsv|xlsx?|docx?|pdf|pptx?|json|ya?ml|log|html?|xml|ini|toml|eml|zip)\b)",
        std::regex::icase);
    for (const std::string text :
         {"open report.md and Q3.Sales-final.XLSX please", "a.b.c.txt.bak notes.txt, data.csv; x.yaml.",
          "no files here", ".md alone", "R&D~plan-v2.docx", "archive.tar.zip.old and b.zipper c.htm d.html",
          "trailing.json", "v1.2.3 then file.toml_x and file.toml-x", "see a.md.b.md.c", "..md ...txt a..md",
          "x.MD y.Yml z.yaml w.ya", "name.log.", "p.pptx q.ppt r.doc s.xls t.eml u.ini v.xml w.tsv x.pdf"}) {
        std::vector<std::string> expected;
        for (auto it = std::sregex_iterator(text.begin(), text.end(), namedFile); it != std::sregex_iterator(); ++it) {
            expected.push_back(it->str());
        }
        EXPECT_EQ(gaia::GaiaAgent::namedFiles(text), expected) << text;
    }
}

TEST(LongInput, NamedFilesIsLinear) {
    for (const auto& [name, text] : pathologicalShapes(1 << 20)) {
        const auto start = Clock::now();
        gaia::GaiaAgent::namedFiles(text);
        EXPECT_LT(secondsSince(start), 0.5) << name;
    }
    const std::string many = repeated("a.md.", 1 << 20);
    const auto start = Clock::now();
    EXPECT_EQ(gaia::GaiaAgent::namedFiles(many).size(), 1u);
    EXPECT_LT(secondsSince(start), 0.5);
}

// A long inline script or heredoc still has its dollars kept and its syntax checked, in one pass.
TEST(LongInput, ScriptChecksReadALongCommandInOnePass) {
    const size_t bytes = 1 << 16;
    const std::string script = "python -c \"print('$fmt')\"", kept = "python -c \"print('\\$fmt')\"";
    for (const std::string unit : {"a", "word ", "-a ", "read x ", "python x ", "$HOME ", "; x "}) {
        const std::string filler = repeated(unit, bytes) + "\n";
        const auto start = Clock::now();
        EXPECT_EQ(gaia::GaiaAgent::keepScriptDollars(filler + script), filler + kept) << unit;
        EXPECT_EQ(gaia::GaiaAgent::keepScriptDollars(script, "read " + filler), kept) << unit;
        EXPECT_LT(secondsSince(start), 1.0) << unit;
    }
    const std::string words = repeated("word ", bytes);
    EXPECT_NE(gaia::GaiaAgent::oneLineBlockRefusal("python -c \"import os; for " + words + ": pass\""), "");
    EXPECT_EQ(gaia::GaiaAgent::oneLineBlockRefusal("python -c \"import os; for " + words + "\""), "");
    EXPECT_EQ(gaia::GaiaAgent::oneLineBlockRefusal("python" + std::string(bytes, ' ') + "-c 'print(1)'"), "");
    EXPECT_EQ(gaia::GaiaAgent::oneLineBlockRefusal("echo python" + std::string(bytes, '3')), "");
}

TEST(LongInput, APowerShellScriptIsReadInOnePass) {
    const size_t bytes = 1 << 16;
    for (const std::string unit : {"$x ", "$(", "$((", "`n", "`", "$? ", "$1 ", "\\", "powershell ", "powershell -ep ",
                                   "(", "'", "<<E ", "pwsh -c \"$(", "$(a;", "\"$(\" "}) {
        const std::string many = repeated(unit, bytes);
        for (const std::string& text : {"powershell -c \"" + many + "\"", many + "; powershell -c \"$_\"",
                                        "powershell -Command - <<EOF\n" + many + "\nEOF\n"}) {
            const auto start = Clock::now();
            const std::string runs = gaia::GaiaAgent::keepScriptDollars(text, many);
            EXPECT_LT(secondsSince(start), 1.0) << unit << " in " << text.substr(0, 30);
            const auto judging = Clock::now();
            gaia::judgeShellCommand(runs, "", {}, nullptr);
            EXPECT_LT(secondsSince(judging), 2.0) << unit << " in " << text.substr(0, 30);
        }
    }
}

TEST(LongInput, ScriptDollarsTheShellSetsAreLeftAlone) {
    const std::string script = "python3 -u -c \"print('$x')\"", kept = "python3 -u -c \"print('\\$x')\"";
    for (const std::string sets : {"x=1; ", "export x=1 && ", "for x in a b; do ", "read x; ", "read -r -s y x; ",
                                   "read y x z; ", "(x=1; "}) {
        EXPECT_EQ(gaia::GaiaAgent::keepScriptDollars(sets + script), sets + script) << sets;
    }
    for (const std::string other : {"xx=1; ", "echo x; ", "for y in x; do ", "thread x; ", "read -r; echo x; ", "a.x=1; "}) {
        EXPECT_EQ(gaia::GaiaAgent::keepScriptDollars(other + script), other + kept) << other;
    }
    EXPECT_EQ(gaia::GaiaAgent::keepScriptDollars("python - <<-EOF\nprint('$x')\n\tEOF\necho $x"),
              "python - <<-EOF\nprint('\\$x')\n\tEOF\necho $x");
    EXPECT_EQ(gaia::GaiaAgent::keepScriptDollars("python - <<'EOF'\nprint('$x')\nEOF\n"),
              "python - <<'EOF'\nprint('$x')\nEOF\n");
    EXPECT_EQ(gaia::GaiaAgent::keepScriptDollars("cat <<EOF\n$x\nEOF\n"), "cat <<EOF\n$x\nEOF\n");
}

class UnreadTable : public ::testing::Test {
protected:
    void SetUp() override {
        dir_ = fs::temp_directory_path() / ("gaiacpp-tables-" + std::to_string(Clock::now().time_since_epoch().count()));
        fs::create_directories(dir_ / "data");
        for (const char* name : {"sales.csv", "Q3.CSV", "a.b.tsv", "x-1.csv", "data/in.csv"}) {
            std::ofstream(dir_ / name) << "region,amount\nNorth,5\n";
        }
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }
    std::string unread(const std::string& command) const {
        return gaia::GaiaAgent::unreadTable(command, {}, {dir_.u8string()});
    }

    fs::path dir_;
};

TEST_F(UnreadTable, MatchesThePatternsItReplaced) {
    static const std::regex table(R"([\w.&~:/\\-]+\.(?:csv|tsv)\b)", std::regex::icase);
    static const std::regex otherFile(R"([\w.*~/\\-]+\.(?!(?:csv|tsv)\b)[A-Za-z]\w{0,4}\b)", std::regex::icase);
    int named = 0, others = 0;
    for (const std::string text :
         {"head -5 sales.csv", "cat Q3.CSV", "cat ./data/in.csv", "wc -l 'a.b.tsv'", "cat README.md sales.csv",
          "cat *.py sales.csv", "cat sales.csv.bak", "cat missing.csv x-1.csv", "cat sales.csvx", "cat sales.csv_old",
          "cat .csv sales.csv", "cat .md sales.csv", "cat +.md sales.csv", "cat a.parquet sales.csv",
          "cat a.1 sales.csv", "cat a.c sales.csv", "cat sales.csv,x-1.csv", "cat sales.csv.", "cat a.csv.md",
          "cat missing.csv.sales.csv", "cat ~/sales.csv", "cat \"sales.csv\"", "cut -d, -f1 sales.csv | sort", "ls",
          "cat caf\xC3\xA9.csv sales.csv", "cat a.tar.gz sales.csv", "cat ..md sales.csv", "cat v1.2.3 sales.csv"}) {
        std::string expected;
        if (std::regex_search(text, otherFile)) {
            ++others;
        } else {
            for (auto it = std::sregex_iterator(text.begin(), text.end(), table);
                 it != std::sregex_iterator() && expected.empty(); ++it) {
                if (fs::is_regular_file(dir_ / fs::u8path(it->str()))) expected = it->str();
            }
        }
        named += !expected.empty();
        EXPECT_EQ(unread(text), expected) << text;
    }
    EXPECT_GT(named, 8);
    EXPECT_GT(others, 5);
}

// Beside another file, a table is named only when the command starts a program that works on it.
TEST_F(UnreadTable, AProgramThatWorksOnTablesIsKnownAsBefore) {
    static const std::regex script(
        R"((?:^|[\s;&|(`'"])(?:python[\d.]*|py|node|perl|ruby|Rscript|g?awk|sqlite3|duckdb|mlr|csv\w+)(?:\.exe)?(?=[\s;&|)'"]|$))",
        std::regex::icase);
    int programs = 0, others = 0;
    for (const std::string word :
         {"python", "python3", "Python3.12", "python3.12.exe", "python.", "python.exe", "pythonw", "python3x", "py",
          "PY.EXE", "pyx", "py.test", "node", "nodes", "perl", "ruby", "Rscript", "rscript.exe", "awk", "gawk", "mawk",
          "awk.exe.exe", "sqlite3", "sqlite", "duckdb", "mlr", "csvcut", "csvstat.exe", "csv", "csv.exe", "csv_x1",
          "csv-cut", "csvcut.py", ".py", "./python", "a=python", "'python'", "`awk", "(awk)", "{awk}", "[awk", "awk;",
          "awk,", "awk>x", "a|mlr", "a&&py", "\"node\"", "$py"}) {
        for (const std::string text : {word, "x " + word, word + " -f y", "x\t" + word + "\ny"}) {
            const std::string command = text + " README.md sales.csv";
            const bool expected = std::regex_search(command, script);
            ++(expected ? programs : others);
            EXPECT_EQ(unread(command), expected ? "sales.csv" : "") << command;
        }
    }
    EXPECT_GT(programs, 60);
    EXPECT_GT(others, 60);
}

// The script of `python -c` is found as before.
TEST(LongInput, AnInlinePythonScriptIsFoundAsBefore) {
    static const std::regex inlineScript(R"(\bpython[\d.]*(?:\.exe)?\s{1,99}-c\s{1,99}(["']))", std::regex::icase);
    int found = 0, others = 0;
    for (const std::string start :
         {"python -c '", "python3.12 -c \"", "PYTHON.EXE -C '", "python3..exe -c '", "/usr/bin/python3\t-c  '",
          "python  -c\n'", "pythonw -c '", "xpython -c '", "_python -c '", "python -u -c '", "python-c '", "python -c'",
          "python -c x'", "python.exe.exe -c '", "python python -c '", "python -c", "python", "pythonpython -c '"}) {
        const bool expected = std::regex_search(start, inlineScript);
        ++(expected ? found : others);
        EXPECT_EQ(!gaia::GaiaAgent::oneLineBlockRefusal(start + "import os; for x in y: pass").empty(), expected) << start;
    }
    EXPECT_GT(found, 6);
    EXPECT_GT(others, 6);
}

TEST_F(UnreadTable, IsLinear) {
    const size_t bytes = 1 << 16;  // a longer command is cut to this before the check
    auto shapes = pathologicalShapes(bytes);
    shapes["stars"] = repeated("a*", bytes);
    shapes["drives"] = repeated("a:", bytes);
    shapes["csv word"] = "csv" + std::string(bytes, 'a');
    shapes["python word"] = "python" + std::string(bytes, '3');
    for (const auto& [name, text] : shapes) {
        const auto start = Clock::now();
        EXPECT_EQ(unread("echo " + text), "") << name;
        EXPECT_LT(secondsSince(start), 1.0) << name;
    }
}

class LongInputCli : public ::testing::Test {
protected:
    void SetUp() override {
        const auto stamp = Clock::now().time_since_epoch().count();
        dir_ = fs::temp_directory_path() / ("gaiacpp-long-" + std::to_string(stamp));
        fs::create_directories(dir_ / "work");
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }

    std::map<std::string, std::string> isolated() const {
        return {{"GAIACPP_CONFIG", (dir_ / "no-config.json").string()},
                {"GAIA_HOME", (dir_ / "gaia-home").string()},
                {"GAIA_CONFIG_FILE", ""}, {"GAIA_CONFIG_DIR", ""},
                {"LEMONADE_BASE_URL", ""}, {"LEMONADE_API_KEY", ""}, {"GAIA_LEMONADE_EMBEDDED", ""},
                {"GAIA_BASE_URL", ""}, {"GAIA_API_KEY", ""}, {"GAIA_MODEL_ID", ""}};
    }

    gaia::ProcessResult run(const bench::MockLlmServer& mock, const std::string& prompt,
                            const std::string& flags = " --no-web") {
        std::ofstream(dir_ / "work" / "prompt.txt", std::ios::binary) << prompt;
        std::string bin = GAIACPP_BIN;
        if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
        const std::string cmd = bin + " --prompt-file prompt.txt -m mock-model --base-url " + mock.baseUrl() +
                                " --output-format json --no-memory --no-skills" + flags;
        return gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), isolated(), 4u << 20);
    }

    fs::path dir_;
};

// Each check finishes in time in step with the input's length.
TEST_F(LongInputCli, AHeadlessRunAnswersEveryPathologicalShapeQuickly) {
    for (const size_t bytes : {40000u, 200000u}) {
        for (const auto& [name, body] : pathologicalShapes(bytes)) {
            bench::MockLlmServer mock;
            mock.pushResponse(finalAnswer("big-ok"));
            const auto start = Clock::now();
            const gaia::ProcessResult r = run(mock, body + " Reply with exactly: big-ok");
            const double took = secondsSince(start);
            EXPECT_FALSE(r.timedOut) << name << ", " << bytes << " bytes";
            EXPECT_LT(took, 10.0) << name << ", " << bytes << " bytes";
            ASSERT_FALSE(r.stdout_output.empty()) << name << ": " << r.stderr_output;
            const json out = json::parse(r.stdout_output, nullptr, false);
            ASSERT_TRUE(out.is_object()) << name << ": " << r.stdout_output.substr(0, 300);
            ASSERT_FALSE(out.value("is_error", false)) << name << ": " << out.value("result", "").substr(0, 300);
            EXPECT_LT(out.value("cpu_s", 99.0), 2.0) << name << ", " << bytes << " bytes";
        }
    }
}

// The answer is read by the same checks as the request.
TEST_F(LongInputCli, ALongRunInTheModelsAnswerIsAsCheap) {
    for (const auto& [name, body] : pathologicalShapes(200000)) {
        bench::MockLlmServer mock;
        mock.pushResponses(finalAnswer(body), 4);
        const auto start = Clock::now();
        const gaia::ProcessResult r = run(mock, "Print the test pattern.");
        EXPECT_FALSE(r.timedOut) << name;
        EXPECT_LT(secondsSince(start), 10.0) << name;
        const json out = json::parse(r.stdout_output, nullptr, false);
        ASSERT_TRUE(out.is_object()) << name << ": " << r.stderr_output.substr(0, 300);
        ASSERT_FALSE(out.value("is_error", false)) << name << ": " << out.value("result", "").substr(0, 300);
        EXPECT_LT(out.value("cpu_s", 99.0), 2.0) << name;
    }
}

// A command holding a very long word is run, not refused by one of the checks that read it first.
TEST_F(LongInputCli, ACommandWithAVeryLongWordRuns) {
    if (gaia::BashTools::detectShell().empty()) GTEST_SKIP() << "these commands need a POSIX shell";
    for (const size_t letters : {700u, 2000u, 40000u}) {
        const std::string word(letters, 'a');
        const std::map<std::string, std::string> commands = {
            {"echo", "echo " + word},
            {"csv word", "echo csv" + word},
            {"python word", "echo python" + std::string(letters, '3')},
            {"path", "ls " + repeated("src/pkg/", letters)},
            {"quoted word", "echo \"" + word + "\""},
            {"heredoc", "cat <<'EOF'\n" + word + "\nEOF"},
        };
        for (const auto& [name, command] : commands) {
            bench::MockLlmServer mock;
            const json call = {{"id", "c1"},
                               {"type", "function"},
                               {"function",
                                {{"name", "bash_execute"},
                                 {"arguments", json{{"command", command + "\necho it-ran"}}.dump()}}}};
            const json message = {{"role", "assistant"}, {"content", nullptr}, {"tool_calls", json::array({call})}};
            mock.pushResponse(
                json{{"choices", json::array({{{"message", message}, {"finish_reason", "tool_calls"}}})}}.dump());
            mock.pushResponses(finalAnswer("done"), 4);
            const gaia::ProcessResult r = run(mock, "Run it.",
                                               " --native-tools always --no-final-check --dangerously-skip-permissions");
            EXPECT_FALSE(r.timedOut) << name << ", " << letters;
            std::string result;
            for (const std::string& body : mock.receivedBodies()) {
                const json sent = json::parse(body, nullptr, false);
                if (!sent.is_object() || !sent.contains("messages")) continue;
                for (const auto& m : sent["messages"]) {
                    if (m.value("role", "") == "tool") result = m["content"].dump();
                }
            }
            // A path longer than the system can resolve may be outside the folder, so it is refused.
            const bool unresolvable = name == "path" && result.find("Refused: src/pkg/") != std::string::npos;
            EXPECT_TRUE(unresolvable || result.find("it-ran") != std::string::npos)
                << name << ", " << letters << ": " << result.substr(0, 400) << r.stderr_output.substr(0, 400);
        }
    }
}

#ifndef _WIN32
// A request held up in a check must not leave `serve` busy or deaf to SIGTERM.
TEST_F(LongInputCli, ServeStaysResponsiveAndStopsOnSigterm) {
    bench::MockLlmServer mock;
    mock.pushResponse(finalAnswer("big-ok"));
    const fs::path out = dir_ / "serve.stdout", err = dir_ / "serve.stderr", steps = dir_ / "steps.jsonl";
    testsupport::EnvOverrides env = {{"SERVE_KEY", std::string("test-key")}, {"GAIA_STEP_LOG", steps.string()}};
    for (const auto& [k, v] : isolated()) env[k] = v;
    testsupport::ChildProcess serve({GAIACPP_BIN, "serve", "--port", "0", "--server-key-env", "SERVE_KEY", "-m",
                                     "mock-model", "--base-url", mock.baseUrl(), "--no-memory", "--no-skills"},
                                    env, (dir_ / "work").string(), out.string(), err.string());
    int port = 0;
    ASSERT_TRUE(testsupport::waitUntil(
        [&] {
            std::ifstream in(out);
            std::string line;
            if (std::getline(in, line)) {
                const json ready = json::parse(line, nullptr, false);
                if (ready.is_object() && ready.contains("url")) {
                    const std::string url = ready["url"].get<std::string>();
                    port = std::stoi(url.substr(url.rfind(':') + 1));
                }
            }
            return port > 0 || !serve.running();
        },
        "serve to announce its port or exit"));
    ASSERT_GT(port, 0) << "serve never announced its port";

    httplib::Client client("127.0.0.1", port);
    client.set_read_timeout(30);
    const httplib::Headers auth = {{"Authorization", "Bearer test-key"}};
    const std::string body =
        json{{"model", "gaia"},
             {"messages", json::array({{{"role", "user"},
                                        {"content", std::string(200000, 'A') + " Reply with exactly: big-ok"}}})}}
            .dump();
    const auto start = Clock::now();
    const auto res = client.Post("/v1/chat/completions", auth, body, "application/json");
    ASSERT_TRUE(res) << "no reply to the long request";
    EXPECT_EQ(res->status, 200) << res->body.substr(0, 300);
    EXPECT_LT(secondsSince(start), 10.0);

    EXPECT_TRUE(testsupport::waitUntil(
        [&] {
            const auto health = client.Get("/health", auth);
            return health && json::parse(health->body, nullptr, false).value("busy", true) == false;
        },
        "the server to go idle after it answered", std::chrono::milliseconds(5000), std::chrono::milliseconds(50)));

    ASSERT_TRUE(serve.terminate());
    EXPECT_TRUE(serve.waitExit(5000)) << "serve ignored SIGTERM";
    std::ifstream log(steps);
    std::string step;
    ASSERT_TRUE(static_cast<bool>(std::getline(log, step))) << "serve wrote no step log";
    // The deliberately oversized turn must record the warning before the
    // server sends it. The mock accepts it, so the call must still be logged.
    const auto warning = json::parse(step);
    EXPECT_EQ(warning["kind"], "context_over_cap") << step;
    EXPECT_EQ(warning["step"], 1);
    EXPECT_GT(warning.at("request_tokens_est").get<long>(), warning.at("room").get<long>());
    ASSERT_TRUE(static_cast<bool>(std::getline(log, step))) << "serve omitted the call after the warning";
    EXPECT_EQ(json::parse(step)["kind"], "llm") << step;
}
#endif

TEST(LongInput, AnOversizedServeRequestGets413WithAReason) {
    class Plain : public gaia::Agent {
    public:
        explicit Plain(const gaia::AgentConfig& cfg) : Agent(cfg) { init(); }

    protected:
        void registerTools() override {}
        std::string getSystemPrompt() const override { return "test"; }
    };
    bench::MockLlmServer mock;
    gaia::AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.silentMode = true;
    Plain agent(cfg);
    gaia::ServerOptions opts;
    opts.port = 0;
    opts.maxRequestBytes = 4096;
    gaia::ApiServer server(agent, opts);
    std::thread thread([&server] { server.run(); });
    EXPECT_TRUE(testsupport::waitUntil([&] { return server.isRunning(); }, "the API server to start"));

    httplib::Client client("127.0.0.1", server.port());
    const std::string body =
        json{{"model", "gaia"},
             {"messages", json::array({{{"role", "user"}, {"content", std::string(64 * 1024, 'A')}}})}}
            .dump();
    const auto res = client.Post("/v1/chat/completions", body, "application/json");
    server.stop();
    thread.join();
    ASSERT_TRUE(res) << "the connection dropped instead of answering 413";
    EXPECT_EQ(res->status, 413);
    const json reply = json::parse(res->body, nullptr, false);
    ASSERT_TRUE(reply.is_object()) << "413 with no reason: '" << res->body << "'";
    EXPECT_NE(reply["error"].value("message", "").find("4096 bytes"), std::string::npos) << res->body;
    EXPECT_EQ(mock.requestCount(), 0) << "an oversized request reached the model";
}

}  // namespace
