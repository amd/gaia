// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Words are read the way the shell reads them. Bash itself is the reference: it expands random words
// (no command, substitution or redirection among them) and must agree with the lexer.

#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <random>
#include <set>
#include <sstream>

#include "../src/shell_lexer.h"
#include "gaia/process.h"
#include "gaia/shell_guard.h"
#include "gaia/workspace.h"

namespace fs = std::filesystem;
using namespace gaia;
using namespace gaia::detail::shell;

namespace {

std::string bashOnThisPc() {
#ifdef _WIN32
    for (const char* name : {"ProgramFiles", "ProgramW6432"}) {
        const char* folder = std::getenv(name);
        if (!folder) continue;
        const fs::path bash = fs::path(folder) / "Git" / "bin" / "bash.exe";
        if (fs::exists(bash)) return bash.string();
    }
    return "";
#else
    return fs::exists("/bin/bash") ? "/bin/bash" : "";
#endif
}

// Random words bash can expand without running anything: every operator is quoted or escaped.
class RandomWords {
public:
    explicit RandomWords(unsigned seed) : rng_(seed) {}

    std::string line() {
        std::string s = word();
        for (int more = pick(3); more > 0; --more) s += from({" ", "  ", "\t", " \\\n "}) + word();
        const int end = pick(30);
        if (end == 0) s += "\\";
        if (end == 1) s += " # it's /a \"note";
        return s;
    }

private:
    int pick(int n) { return static_cast<int>(rng_() % static_cast<unsigned>(n)); }
    std::string from(const std::vector<std::string>& of) { return of[rng_() % of.size()]; }
    std::string plain() { return from({"a", "Z", "7", "/", ":", ".", "..", "-", "=", "%", "@", "+", ",", "{", "}", "]", "^", "*", "?", "!", "C:", "\xC3\xA9"}); }
    std::string any() {
        return from({"a", "q", "x", "n", "0", "u", " ", "\n", "\t", "/", "..", ":", "\"", "'", "`", "$", "#", ";", "|", "&",
                     "<", ">", "(", ")", "{", "}", "~", "*"});
    }

    std::string variable() { return from({"$A", "${A}", "${A}", "$U", "$1", "${#A}", "$((1+2))", "$(( (2+3)*4 ))", "$[1+2]"}); }

    std::string operand(int depth, bool quoted) {
        std::string s;
        for (int n = pick(4); n > 0; --n) {
            const int kind = pick(quoted ? 4 : 6);
            if (kind == 0) s += from({"a", "/", ":", "..", "{", "-"});
            else if (kind == 1) s += "\\" + from({"}", "a", "\\", "\"", "$"});
            else if (kind == 2) s += variable();
            else if (kind == 3) s += quoted ? "z" : doubled(depth + 1);
            else if (kind == 4) s += single();
            else s += ansi();
        }
        return s;
    }
    std::string braces(int depth, bool quoted) {
        if (depth > 2) return "${A}";
        return "${" + from(quoted ? std::vector<std::string>{"A:-"} : std::vector<std::string>{"A:-", "U:-"}) + operand(depth, quoted) + "}";
    }

    std::string single() {
        std::string s;
        for (int n = pick(5); n > 0; --n) {
            const std::string c = pick(5) ? any() : "\\";
            if (c != "'") s += c;
        }
        return "'" + s + "'";
    }
    std::string doubled(int depth = 0) {
        std::string s;
        for (int n = pick(6); n > 0; --n) {
            const int kind = pick(8);
            if (kind < 3) {
                const std::string c = any();
                s += c == "\"" || c == "$" || c == "`" ? "\\" + c : c;
            } else if (kind == 3 || kind == 4) {
                s += "\\" + from({"\"", "$", "`", "\\", "\n", "a", "'", " ", "/", "n"});
            } else if (kind == 5) {
                s += "$%";
            } else {
                s += kind == 6 ? variable() + "." : braces(depth + 1, true);
            }
        }
        return "\"" + s + "\"";
    }
    std::string ansi() {
        std::string s;
        for (int n = pick(6); n > 0; --n) {
            const int kind = pick(4);
            if (kind == 0) {
                s += from({"a", "7", "g", " ", "/", "\"", "$", "`", "C:"});
            } else if (kind == 1) {
                s += "\\" + from({"n", "t", "\\", "'", "\"", "?", "e", "a", "v"});
            } else if (kind == 2) {
                s += "\\" + from({"x41", "x2f", "xg", "x4z", "101", "57", "7", "1019"});
            } else {
                s += "\\" + from({"q", "d", "/", " ", "D", "g", "$", "`", "(", ".", "8"});
            }
        }
        return "$'" + s + "'";
    }

    std::string word() {
        std::string s;
        for (int n = 1 + pick(5); n > 0; --n) {
            switch (pick(9)) {
                case 0: case 1: s += plain(); break;
                case 2: s += "\\" + any(); break;
                case 3: s += single(); break;
                case 4: s += doubled(); break;
                case 5: s += ansi(); break;
                case 6: s += variable() + "."; break;
                case 7: s += braces(0, false); break;
                default: s += from({"$%", "$/", "$\"b c\"", "a#b", "\\C:\\Users", "C:\\a\\.b"}); break;
            }
        }
        return s;
    }

    std::mt19937 rng_;
};

// The word's text with A=va and U unset, as bash would hand it over; false when it leaves no word.
bool textOf(const Word& word, std::string& out);

std::string valueOf(const Part& part) {
    const std::string& t = part.text;
    if (part.kind == Part::Lit) return t;
    if (part.kind == Part::Var) return t == "A" ? "va" : "";
    if (t == "#A") return "2";
    if (t == "arith:1+2") return "3";
    if (t == "arith: (2+3)*4 ") return "20";
    if (t.rfind("A:-", 0) == 0) return "va";
    if (t.rfind("U:-", 0) == 0) {
        const std::string rest = t.substr(3);
        std::vector<Token> tokens;
        std::string text;
        if (!Lexer(rest).run(tokens) || tokens.size() > 1) return "<unread>";
        if (tokens.size() == 1) textOf(tokens[0].word, text);
        return text;
    }
    return t == "1" ? "" : "<" + t + ">";
}

bool textOf(const Word& word, std::string& out) {
    bool quoted = false;
    for (const Part& part : word.parts) {
        quoted = quoted || part.quoted || part.text.find_first_of("'\"\\") != std::string::npos;
        out += valueOf(part);
    }
    return quoted || !out.empty();
}

std::vector<std::string> splitAt(const std::string& text, char end) {
    std::vector<std::string> pieces;
    std::istringstream in(text);
    for (std::string piece; std::getline(in, piece, end);) pieces.push_back(piece);
    return pieces;
}

struct Folders {
    // Not under /tmp: commands may always use that.
    fs::path base = fs::current_path() / ("gaia_lexer_" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    std::string work, other;
    Folders() {
        fs::create_directories(base / "work" / "a b");
        fs::create_directories(base / "other" / "a b");
        work = fs::canonical(base / "work").generic_u8string();
        other = fs::canonical(base / "other").generic_u8string();
    }
    ~Folders() {
        std::error_code ec;
        fs::remove_all(base, ec);
    }
};

std::string shown(std::string s) {
    for (size_t at = 0; (at = s.find('\n', at)) != std::string::npos; at += 2) s.replace(at, 1, "\\n");
    return s;
}

}  // namespace

TEST(ShellLexer, ReadsRandomWordsAsBashDoes) {
    const std::string bash = bashOnThisPc();
    if (bash.empty()) {
        ASSERT_EQ(std::getenv("CI"), nullptr) << "no bash to compare with";
        GTEST_SKIP() << "no bash on this PC";
    }
    const char* asked = std::getenv("GAIA_SHELL_WORDS");
    const int count = asked ? std::atoi(asked) : 5000;
    const char* seed = std::getenv("GAIA_SHELL_SEED");
    RandomWords random(seed ? static_cast<unsigned>(std::atoi(seed)) : 20261226u);
    std::vector<std::string> lines;
    for (int i = 0; i < count; ++i) lines.push_back(random.line());

    const Folders d;
    const std::string script = d.base.generic_string() + "/words.sh", in = d.base.generic_string() + "/in", out = d.base.generic_string() + "/out";
    {
        std::ofstream s(script, std::ios::binary), cases(in, std::ios::binary);
        s << "[ \"${BASH_VERSINFO[0]}\" -ge 4 ] || { printf old > \"$2\"; exit 0; }\n"
             "in=$1 out=$2; set --; set -f +B +H; PATH=/none; A=va; unset U\n"
             "while IFS= read -r -d '' c; do eval \"printf '%s\\0' $c\" 2>/dev/null; printf '\\1\\0'; done < \"$in\" > \"$out\"\n";
        for (const auto& line : lines) cases << line << '\0';
    }
    std::string command = "\"" + bash + "\" --noprofile --norc \"" + script + "\" \"" + in + "\" \"" + out + "\"";
#ifdef _WIN32
    command = "\"" + command + "\"";
#endif
    const ProcessResult ran = ProcessRunner::run(command, 300000);
    std::ifstream result(out, std::ios::binary);
    const std::string text((std::istreambuf_iterator<char>(result)), {});
    if (text == "old") GTEST_SKIP() << "bash is older than 4";
    const std::vector<std::string> read = splitAt(text, '\0');
    size_t at = 0;
    int wrong = 0;
    for (const auto& line : lines) {
        std::vector<std::string> theirs, mine;
        while (at < read.size() && read[at] != "\1") theirs.push_back(read[at++]);
        ASSERT_LT(at++, read.size()) << "bash stopped at: " << shown(line) << "\n" << ran.stderr_output;
        std::vector<Token> tokens;
        ASSERT_TRUE(Lexer(line).run(tokens)) << shown(line);
        for (const Token& t : tokens) {
            ASSERT_EQ(t.kind, Token::WordT) << shown(line);
            std::string word;
            if (textOf(t.word, word)) mine.push_back(word);
        }
        // printf runs its format once even when no word is left.
        if (mine.empty()) mine.push_back("");
        // Bash reads a \ that ends the text as itself in one line and as nothing in another; GAIA keeps it.
        if (line.back() == '\\' && mine.back() == theirs.back() + "\\") theirs.back() += '\\';
        EXPECT_EQ(mine, theirs) << shown(line);
        if (mine != theirs && ++wrong == 5) return;
    }
}

TEST(ShellLexer, EveryCharacterSitsWhereItIsWritten) {
    const Folders d;
    Workspace ws({d.work});
    RandomWords random(7);
    std::vector<std::string> lines = {
        "diff <(a) <(b)", "cat <(a)", "tee >(cat)", "cat <(cat <(a))\"b\"", "cat f.txt <(a)", "cat <<E\n$(a `b`)\\\nE\nE\ncat \"x",
        "cat $'\\u00e9\\cx\\0/a' ${A:-<(b)} $((1+(2)) $[3", "x=$(case a in a) b;; esac)", "bash -c \"node -e 'a(`b ${c} d`)'\"",
        "a:\"/b\" 'c:/d'e:f \"g:\\\\h\"", "\\", "C:\\", "$", "a\r\nb\rc\r", "<<\\", "# a\n#", "2>(a", "${", "$'", "\"`", "$(( $(( $((",
    };
    for (int i = 0; i < 400; ++i) lines.push_back(random.line());
    for (const auto& line : lines) {
        for (size_t size = 0; size <= line.size(); ++size) {
            if (size < line.size() && (static_cast<unsigned char>(line[size]) & 0xC0) == 0x80) continue;  // half a character
            const std::string cut = line.substr(0, size);
            for (const bool code : {false, true}) {
                const std::vector<CmdWord> words = bashWords(cut, code);
                for (const CmdWord& w : words) {
                    ASSERT_EQ(w.at.size(), w.text.size()) << shown(cut);
                    ASSERT_EQ(w.quoted.size(), w.text.size()) << shown(cut);
                    for (const size_t at : w.at) ASSERT_LT(at, cut.size()) << shown(cut);
                }
                for (const NamedPath& p : pathsNamed(cut, words, code)) ASSERT_LT(p.at, cut.size()) << shown(cut);
            }
            (void)ws.judgeCommand(cut, true, d.work);
            (void)judgeShellCommand(cut, d.work, {}, &ws);
        }
    }
}

// Where a path may start, read off the characters alone. What the quotes add may lengthen a path, never hide one.
TEST(ShellLexer, NoPathInPlainSightIsMissed) {
    std::mt19937 rng(11);
    const std::vector<std::string> pieces = {
        "/a/b", "C:/d", "~/e", "/", "x", " ", " ", "'", "\"", "`", "\\", "$", "${", "}", "$(", ")", "(", "((", "))", "$'", ":", "=", ",", "\n",
        "#", ";", "|", "<", ">", "<<E", "\nE\n", "<(", "{", "[", "]", "+", "-", "://", "..", " \\ ", "a b",
    };
    const std::string before = " \t\n\r'\"=(:,`";
    for (int i = 0; i < 20000; ++i) {
        std::string line;
        for (size_t n = 2 + rng() % 14; n > 0; --n) line += pieces[rng() % pieces.size()];
        const std::vector<CmdWord> words = bashWords(line);
        std::set<size_t> named;
        for (const NamedPath& p : pathsNamed(line, words)) named.insert(p.at);
        for (size_t at = 0; at < line.size(); ++at) {
            const std::string rest = line.substr(at, 4);
            if (rest != "/a/b" && rest != "C:/d" && rest.rfind("~/e", 0) != 0) continue;
            if (at > 0 && before.find(line[at - 1]) == std::string::npos) continue;
            if (at > 1 && line[at - 1] == '\n' && line[at - 2] == '\\') continue;  // joined to the word before
#ifdef _WIN32
            const size_t start = at;
#else
            const size_t start = rest == "C:/d" ? at + 2 : at;  // no drives here, so the path is /d
#endif
            EXPECT_TRUE(named.count(start)) << "at " << start << " of: " << shown(line);
        }
        if (::testing::Test::HasFailure()) return;
    }
}

TEST(ShellLexer, ReadsAHereDocumentWithWindowsLineEndings) {
    const Folders d;
    Workspace ws({d.work});
    const std::string bash = bashOnThisPc(), script = d.base.generic_string() + "/lines.sh";
    // `@` is the command after the document, or a line of it: bash itself says which.
    for (const char* shape : {"cat <<\"E\"\r\nx\nE\n@\n", "cat <<E\r\nx\nE\n@\n", "cat <<-'E'\r\n\tx\n\tE\n@\n", "cat <<E\nx\nE\n@\n",
                              "cat <<\"E\"\nx\nE\r\n@\nE\n", "bash -c 'cat <<E\r\nx\nE\n@\n'", "echo \"$(cat <<E\nx\nE\r\n@\nE\n)\"",
                              "cat <<A <<B\r\nx\nA\r\ny\nB\n@\n", "cat <<\"E\"\r\nx\r\nE\r\n@\n", "cat <<E\\\r\nF\nx\nEF\n@\n",
                              "cat <<E\nx\\\r\nE\n@\nE\n", "cat <<E\nE\\\nE\n@\nE\n", "cat <<E\nx\n\\\nE\n@\n", "cat <<E\nE \n@\nE\n"}) {
        const auto with = [&](const std::string& command) { return std::string(shape).replace(std::string(shape).find('@'), 1, command); };
        const bool leaves = !judgeShellCommand(with("cat ../other/x"), d.work, {}, &ws).outsideWord.empty();
        if (bash.empty()) continue;
        std::ofstream(script, std::ios::binary) << with("echo ra\"\"n");
        std::string command = "\"" + bash + "\" --noprofile --norc \"" + script + "\"";
#ifdef _WIN32
        command = "\"" + command + "\"";
#endif
        const std::string printed = "\n" + ProcessRunner::run(command, 30000).stdout_output;
        EXPECT_EQ(leaves, printed.find("\nran") != std::string::npos) << shown(with("@")) << "\n" << printed;
    }
    const ShellJudgement plain = judgeShellCommand("cat <<\"E\"\r\nit's x\r\nE\r\necho hi\r\n", d.work, {}, &ws);
    EXPECT_EQ(plain.outsideWord, "");
    EXPECT_EQ(judgeShellCommand("cat <<\"E\"\nx\r\nE\necho hi\n", d.work, {}, &ws).opaque, "");
#ifdef _WIN32
    EXPECT_EQ(plain.opaque, "");
    EXPECT_NE(judgeShellCommand("cat ../oth\rer/x", d.work, {}, &ws).outsideWord, "");
#endif
}

TEST(ShellLexer, APlaceIsFoundHoweverTheCommandWritesIt) {
    const Folders d;
    Workspace ws({d.work});
    const std::string out = d.other + "/a b/x", plain = d.other + "/x";
    std::string escaped = out;
    escaped.replace(escaped.find(' '), 1, "\\ ");
    std::vector<std::string> commands = {
        "diff <(cat '" + out + "') <(b)",
        "tee >(cat > " + plain + ")",
        "cat $'" + out + "'",
        "cat `cat " + escaped + "`",
        "cat \"`cat \\\"" + out + "\\\"`\"",
        "cat ${X:-" + plain + "}",
        "cat ${X:-f.txt} ${Y:-a " + plain + "}",
        "echo $((1 + $(cat " + plain + ")))",
        "echo $(( 2 )) $((cat " + plain + ") | wc -l)",
        "echo \"${X:-a}\" $(echo \")\" # )\ncat " + plain + ")",
        "cat <<E\nx\\\nE\n'\nE\ncat " + plain,
        "cat <<E\r\nhi\r\nE\r\ncat " + plain + "\r\n",
        "echo a\r#b; cat " + plain,
        "tool a:\"" + plain + "\"",
        "tool h:'" + plain + "'",
        "docker run -v \"" + d.work + "/a b:" + plain + "\" image",
        "docker run -v " + d.work + ":" + plain + " image",
        "node -e 'read(`" + out + "`)'",
        "node -e 'read(`${name}:" + plain + "`)'",
        "node -e 'let p = [`a`, `" + plain + "`]'",
        "python -c \"p = '" + d.work + "/f:" + plain + "'.split(':')\"",
        "python -c \"a={'d':'" + plain + "'}; b=['f'+'" + plain + "']\"",
        "python -c \"open('" + plain + " http://a'.split()[0])\"",
        "tool \"http://a/b\"\"" + plain + "\"",
        "python -c \"open('" + plain + std::string(1100, ' ') + "'.strip())\"",
    };
#ifdef _WIN32
    std::string back = plain;
    std::replace(back.begin(), back.end(), '/', '\\');
    std::string twice = back;
    for (size_t at = 0; (at = twice.find('\\', at)) != std::string::npos; at += 2) twice.insert(at, 1, '\\');
    for (const std::string& command : {"cat $'" + twice + "'", "cat `cat '" + back + "'`", "cat `cat " + back + "`", "node -e 'read(`" + back + "`)'",
                                       "rm -rf " + back.substr(0, 3), "ls " + back.substr(0, 3) + " | wc -l"}) {
        commands.push_back(command);
    }
#endif
    const auto named = [](const std::string& line) {
        std::string all;
        for (const NamedPath& p : pathsNamed(line, bashWords(line))) all += "[" + p.path.substr(0, 200) + "] ";
        return all;
    };
    for (const std::string& command : commands) {
        const ShellJudgement judged = judgeShellCommand(command, d.work, {}, &ws);
        EXPECT_TRUE(!ws.judgeCommand(command, true, d.work).refusal.empty() || !judged.outsideWord.empty())
            << shown(command).substr(0, 300) << "\nnamed: " << named(command) << "\nopaque: " << judged.opaque;
        std::string inside = command;
        for (size_t at = 0; (at = inside.find(d.other, at)) != std::string::npos; at += d.work.size()) inside.replace(at, d.other.size(), d.work);
        // A mount names two folders in one word, which is a place of its own to the check.
        if (inside == command || command.rfind("docker", 0) == 0) continue;
#ifndef _WIN32
        // Longer than a file name may be here, so no folder can be told for it.
        if (command.find(std::string(1100, ' ')) != std::string::npos) continue;
#endif
        EXPECT_EQ(ws.judgeCommand(inside, true, d.work).refusal, "") << shown(inside).substr(0, 300) << "\nnamed: " << named(inside);
        const ShellJudgement kept = judgeShellCommand(inside, d.work, {}, &ws);
        EXPECT_EQ(kept.outsideWord, "") << shown(inside).substr(0, 300) << "\nleads to: " << kept.outsidePath << "\nnamed: " << named(inside);
    }
    for (const char* command : {"echo $[ $(cat ../other/x) ]", "echo $((1 + `cat ../other/x`))", "echo $(( $[ $(cat ../other/x) ] ))"}) {
        EXPECT_NE(judgeShellCommand(command, d.work, {}, &ws).outsideWord, "") << command;
    }
    std::string loop;
    for (int i = 0; i < 1000; ++i) loop += "sub/../";
    for (const std::string& path : {d.work + "/" + loop + "../other/x", loop + "../other/x"}) {
        for (const std::string& command : {"python -c \"open('" + path + "')\"", "cat `echo " + path + "`", "cat " + path}) {
            const ShellJudgement judged = judgeShellCommand(command, d.work, {}, &ws);
            // What a relative name printed by another command leads to can't be followed, so that one is asked about.
            const bool asked = command[4] == '`' && path[0] == 's' && !judged.opaque.empty();
            EXPECT_TRUE(asked || !ws.judgeCommand(command, true, d.work).refusal.empty() || !judged.outsideWord.empty()) << command.substr(0, 60);
        }
    }
    std::string many = "python -c \"x = [";
    for (int i = 0; i < 300; ++i) many += "'" + d.work + "/f" + std::to_string(i) + "', ";
    EXPECT_NE(judgeShellCommand(many + "'" + plain + "']\"", d.work, {}, &ws).opaque, "");
}
