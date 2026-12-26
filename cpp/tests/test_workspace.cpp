// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/file_tools.h>
#include <gaia/security.h>
#include <gaia/shell_guard.h>
#include <gaia/tool_registry.h>
#include <gaia/workspace.h>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdlib>
#include <cwctype>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <random>
#include <stdexcept>
#include <string>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <sys/stat.h>
#include <unistd.h>
#endif

#include "support/env.h"
#include "support/file_age.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct Dirs {
    fs::path base, work, other;
    Dirs() {
        std::mt19937_64 rng(std::random_device{}());
        // Not under /tmp: that is a system directory commands may always use.
        base = fs::current_path() / ("gaia-ws-" + std::to_string(rng()));
        work = base / "work";
        other = base / "other";
        fs::create_directories(work / "sub");
        fs::create_directories(other);
    }
    ~Dirs() {
        std::error_code ec;
        fs::remove_all(base, ec);
    }
};

// The working directory for one test: relative paths resolve against it.
struct InFolder {
    fs::path before = fs::current_path();
    explicit InFolder(const fs::path& folder) { fs::current_path(folder); }
    ~InFolder() {
        std::error_code ec;
        fs::current_path(before, ec);
    }
};

// A folder link at `link` to `target`, which may not exist. A junction on Windows: it needs no privilege.
void makeFolderLink(const fs::path& target, const fs::path& link) {
#ifdef _WIN32
    std::error_code ec;
    const bool made = fs::create_directories(target, ec);
    const std::string cmd = "cmd /c mklink /J \"" + link.string() + "\" \"" + target.string() + "\" >nul 2>&1";
    ASSERT_EQ(std::system(cmd.c_str()), 0) << cmd;
    if (made) fs::remove_all(target, ec);
#else
    std::error_code ec;
    fs::create_directory_symlink(target, link, ec);
    ASSERT_FALSE(ec) << ec.message();
#endif
}

bool sameFile(const std::string& a, const fs::path& b) {
    std::error_code ec;
    return !a.empty() && fs::equivalent(fs::u8path(a), b, ec) && !ec;
}

}  // namespace

TEST(WorkspaceTest, ContainsResolvesRelativeAndDotDot) {
    Dirs d;
    Workspace ws({d.work.string()});
    InFolder in(d.work);
    EXPECT_TRUE(ws.contains("notes.txt"));
    EXPECT_TRUE(ws.contains("sub/../notes.txt"));
    EXPECT_TRUE(ws.contains((d.work / "sub" / "x.csv").string()));
    EXPECT_FALSE(ws.contains("../other/x"));
    EXPECT_FALSE(ws.contains((d.other / "x").string()));
    EXPECT_FALSE(ws.contains((d.base / "work-sibling").string())) << "prefix is not containment";
}

TEST(WorkspaceTest, ExtraRootsAreAllowed) {
    Dirs d;
    Workspace ws({d.work.string(), d.other.string()});
    EXPECT_TRUE(ws.contains((d.other / "x").string()));
}

TEST(WorkspaceTest, CmdSwitchesAreNotPathsUnderCmdAndGetAHintUnderBash) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string listing = "dir \"" + d.work.string() + "\" /s /b /a:d /-c";
    EXPECT_EQ(ws.checkCommand(listing, false), "") << "cmd.exe switches are not places";
    EXPECT_NE(ws.checkCommand("type " + (d.other / "x.txt").string() + " /a", false), "")
        << "a real path outside is still refused under cmd";
#ifdef _WIN32
    const std::string refused = ws.checkCommand(listing);
    ASSERT_NE(refused, "") << "under bash /s is drive S";
    EXPECT_NE(refused.find("run in bash"), std::string::npos) << refused;
    EXPECT_NE(refused.find("ls -R"), std::string::npos) << refused;
#endif
}

TEST(WorkspaceTest, CommandChecks) {
    Dirs d;
    Workspace ws({d.work.string()});
    EXPECT_EQ(ws.checkCommand("ls -la && python3 script.py"), "");
    EXPECT_EQ(ws.checkCommand("cd " + d.work.string() + " && ls"), "");
    EXPECT_EQ(ws.checkCommand("grep -rn '/api/v1' src"), "") << "a pattern, not a place";
    EXPECT_EQ(ws.checkCommand("curl -s https://example.com/data.json"), "");
    EXPECT_NE(ws.checkCommand("find / -name '*.xlsx'"), "");
    EXPECT_NE(ws.checkCommand("ls /"), "");
    EXPECT_EQ(ws.checkCommand("awk -F, '{gsub(/ /,\"\",$4); t+=$4}' data.csv"), "")
        << "a regex delimiter is not the root folder";
    EXPECT_EQ(ws.checkCommand("python3 -c \"print('a/b'.split('/'))\""), "");
    EXPECT_EQ(ws.checkCommand("python3 - <<'EOF'\nratio = total / count\nEOF"), "")
        << "division in inline code is not the root folder";
    EXPECT_NE(ws.checkCommand("sudo find / -name x"), "");
    EXPECT_NE(ws.checkCommand("cd /tmp && rm -rf / "), "");
    // "Always allow rm" covers `cd folder && rm x`; the folder must still be one this chat may use.
    EXPECT_NE(ws.checkCommand("cd " + d.other.string() + " && rm notes.txt"), "");
    EXPECT_NE(ws.checkCommand("cd " + d.other.string() + " && gcc -c a.c 2>&1"), "");
    EXPECT_EQ(ws.checkCommand("cd " + d.work.string() + " && gcc -c a.c 2>&1"), "");
    // The shell expands an unquoted wildcard in the top folder into real folders.
    for (const char* globbed : {"rm -rf /*", "cat /h*/me/.ssh/id_rsa", "rm -rf /{home,x}/me", "ls /[a-z]*"}) {
        EXPECT_NE(ws.checkCommand(globbed), "") << globbed;
    }
    EXPECT_EQ(ws.checkCommand("grep -rn '/v[0-9]*/' src"), "") << "quoted, it is a pattern";
    EXPECT_EQ(ws.checkCommand("cat > a.js <<'EOF'\n/* a comment */\nEOF"), "") << "a comment, not a command";
    EXPECT_NE(ws.checkCommand("cat " + (d.other / "secret.txt").string()), "");
    EXPECT_NE(ws.checkCommand("python3 -c \"open('" + (d.other / "f").string() + "')\""), "");
#ifndef _WIN32
    EXPECT_EQ(ws.checkCommand("cat /etc/hosts 2>/dev/null; ls /tmp"), "") << "system dirs pass";
#endif
}

TEST(WorkspaceTest, OnlyAPlainSizeCheckMayNameAnOutsideFolder) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string other = d.other.string();
    for (const std::string& sizes : {"df -h " + other, "du -sh " + other, "du -s -c --si " + other}) {
        EXPECT_EQ(ws.checkCommand(sizes), "") << sizes;
    }
    // Options that read a named file or list every entry are judged like any other reader.
    for (const std::string& reads :
         {"du --files0-from=" + other + "/x", "du -a " + other, "du --al " + other, "du -sX " + other + "/x " + other,
          "du -s '--exclude-from=" + other + "/x' .", "du -h " + other, "du -s $OPTS " + other}) {
        EXPECT_NE(ws.checkCommand(reads), "") << reads;
    }
}

TEST(WorkspaceTest, DoubleSlashInCodeIsNotAPlace) {
    Dirs d;
    Workspace ws({d.work.string()});
    for (const char* fine : {
             "cat > ipmask.go << 'EOF'\npackage pflag\n\n// -- net.IPMask value\nfunc f() {} // trailing\nEOF",
             "sed -i '' '3s/$/ \\/\\/ x/; 4a\\\n// Reject pure IPv6 masks' ipmask.go",
             "python3 -c \"print(7 // 2)  # floor\"",
             "grep -rn \"// TODO\" src",
             "grep -c '//' ipmask.go",
             "grep -rn // src",
             "echo \"// generated\" > gen.js",
             "node -e \"fetch('https://example.com//x')\"",
         }) {
        EXPECT_EQ(ws.checkCommand(fine), "") << fine;
    }
#ifndef _WIN32
    for (const char* fine : {"cat > a.go <<'EOF'\n//go:build linux\n//TODO later\nEOF", "sed -e '//d' a.txt",
                             "curl -s \"https://example.com/a?next=//c\""}) {
        EXPECT_EQ(ws.checkCommand(fine), "") << fine;
    }
    EXPECT_NE(ws.checkCommand("cat //Users/Shared/x"), "") << "//Users is /Users";
#endif
    // The root, however many slashes spell it.
    for (const char* root : {"ls //", "find // -name x", "ls \"//\"", "rm -rf ///", "grep -r secret //",
                             "grep -re secret //", "grep -r -f pats //", "cd /tmp && ls // ; echo done"}) {
        EXPECT_NE(ws.checkCommand(root), "") << root;
    }
}

TEST(WorkspaceTest, NetworkSharesAreOutside) {
    Dirs d;
    Workspace ws({d.work.string()});
    EXPECT_NE(ws.checkCommand("cat //server/share/x"), "");
    EXPECT_NE(ws.checkCommand("type \\\\server\\share\\x"), "");
    EXPECT_NE(ws.checkCommand("cp notes.txt \"\\\\server\\share\""), "");
    EXPECT_EQ(ws.checkCommand("curl -s http://localhost:8000//double"), "") << "a URL path, not a share";
    EXPECT_NE(ws.checkCommand("dir \\\\a\\share"), "") << "a one-letter host with a share";
    // Hosts a share can really have, beyond letters and digits: WebDAV's @SSL / @port and a non-ASCII name.
    for (const char* cmd : {"type \\\\files@SSL\\docs\\x.txt", "type \\\\files@8080\\docs\\x.txt",
                            "type \\\\s\xC3\xA9rveur\\docs\\x.txt"}) {
        EXPECT_NE(ws.checkCommand(cmd, true), "") << cmd;
        EXPECT_NE(ws.checkCommand(cmd, false), "") << cmd;
    }
    // A regex or string escape in inline code names no host.
    for (const char* code : {"python -c \"import re; print(re.split('\\\\S+', 'a b'))\"",
                             "python -c \"print('\\\\n'.join(['a', 'b']))\"",
                             "python -c \"import re; re.compile('(\\\\d{6}) (\\\\w+)')\"",
                             "python << 'EOF'\nimport re\nrx = re.compile(r'(/\\S+)')\nEOF",
                             "python -c \"import re; re.compile('(/\\\\\\\\S+)')\""}) {
        EXPECT_EQ(ws.checkCommand(code, true), "") << code;
        EXPECT_EQ(ws.checkCommand(code, false), "") << code;
    }
    // A sed or awk replacement (a newline, a backreference, an empty one) names no host either.
    for (const char* code : {"sed 's/<row /\\n<row /g' x.xml > rows.txt",
                             "sed -e \"s/<c /\\n<c /g\" -e \"s/<[^>]*>//g\" x.xml",
                             "grep E x.log | sed 's/^\\([0-9-]* [0-9:,]*\\).*- /\\1 /' | sort",
                             "cut -c31-110 x.log | sed 's/2005[^ ]* //g' | sort",
                             "sed -i 's/, /,/g' x.csv",
                             "awk '{ gsub(/&amp;/, \"\\\\&\", t); print t }' x.xml"}) {
        EXPECT_EQ(ws.checkCommand(code, true), "") << code;
    }
    EXPECT_NE(ws.checkCommand("cat //server/share/x", true), "") << "a share as a whole argument still is one";
    // A file a sed script reads or writes is still judged.
    const std::string outside = (d.other / "x.txt").generic_string();
    EXPECT_NE(ws.checkCommand("sed 's/a/b/w " + outside + "' f.txt", true), "");
    EXPECT_NE(ws.checkCommand("sed -n '1r " + outside + "' f.txt", true), "");
    EXPECT_NE(ws.checkCommand("sed 's/a/b/' " + outside, true), "") << "a file after the script";
    // Text inside the script can't vouch for the file after it, and `e` runs a command.
    for (const std::string& code : {"sed 's/a\\|sed b/X/' " + outside, "sed 's/a/&sed /' " + outside,
                                    "sed 's/a/b/;sed x/eye' " + outside, "sed '1e cat " + outside + "' f.txt"}) {
        EXPECT_NE(ws.checkCommand(code, true), "") << code;
    }
#ifdef _WIN32
    // Git Bash spells a drive as /c/.
    EXPECT_NE(ws.checkCommand("cat /c/Users/Public/x.txt"), "");
    EXPECT_NE(ws.checkCommand("cat /cygdrive/c/Users/Public/x.txt"), "");
    // A drive root or a one-letter host is a flag only where it closes a plain sed substitution.
    for (const char* code : {"ls /g", "ls //g", "sh -c 'ls /g'", "sh -c 'ls //g'", "xargs sed 's/x //g'",
                             "sed '1e ls /g' f.txt", "sed 's/a/ls /e' f.txt", "sed -n 'r //g' f.txt",
                             "sed 's/a/b/w //g' f.txt", "sed \"s/$(ls) //g\" f.txt", "sed -f 's/x //g' f.txt",
                             "sed -e 's/a/b/' 's/x //g'", "sed 's/x //g'e f.txt"}) {
        EXPECT_NE(ws.checkCommand(code, true), "") << code;
    }
#else
    EXPECT_NE(ws.checkCommand("cat /proc/1/environ"), "") << "another program's environment";
    EXPECT_EQ(ws.checkCommand("cat /proc/cpuinfo"), "");
#endif
}

namespace {
bool staysInside(const Workspace& ws, const std::string& command, const std::string& cwd) {
    std::vector<std::vector<std::string>> segments;
    if (!splitShellCommand(command, true, segments)) return false;
    return ws.readsStayInside(segments, cwd);
}
}  // namespace

TEST(WorkspaceTest, ReadsStayInside) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string cwd = d.work.string();
    for (const char* ok : {"ls", "ls -la sub", "cat sub/../notes.txt", "find . -name '*.md'", "cd sub && ls",
                           "grep -rn /api/v1 sub", "grep --include=*.py -rn x .", "cat notes.txt | wc -l"}) {
        EXPECT_TRUE(staysInside(ws, ok, cwd)) << ok;
    }
    for (const char* no : {"cat ../other/secret.txt", "cat sub/../../other/x", "ls ..", "cd .. && ls",
                           "cd", "cd -", "cd sub && cat ../../other/x", "ls ~root", "ls ~", "ls .*",
                           "cat sub/.?/other/x", "grep -f/etc/passwd x", "grep --file=../other/x y", "ls /"}) {
        EXPECT_FALSE(staysInside(ws, no, cwd)) << no;
    }
    EXPECT_FALSE(staysInside(ws, "cat " + (d.other / "secret.txt").generic_string(), cwd));
    EXPECT_FALSE(staysInside(ws, "ls", d.other.string())) << "the shell has left the chat's folders";
    EXPECT_TRUE(staysInside(ws, "ls", "")) << "no folder yet means the first root";
#ifndef _WIN32
    EXPECT_TRUE(staysInside(ws, "cat /etc/hosts", cwd)) << "system folders are readable";
    EXPECT_FALSE(staysInside(ws, "cat /proc/1/environ", cwd));
#endif
}

// An attached file is granted alone: reading it from its folder is fine, its neighbours are not.
TEST(WorkspaceTest, ReadsOfAGrantedFileStayInsideFromItsFolder) {
    Dirs d;
    const fs::path uploads = d.other / "uploads";
    fs::create_directories(uploads / "nested");
    std::ofstream(uploads / "report.txt") << "revenue";
    std::ofstream(uploads / "theirs.txt") << "another chat's upload";
    const std::string report = fs::canonical(uploads / "report.txt").generic_string();
    const std::string theirs = fs::canonical(uploads / "theirs.txt").generic_string();
    Workspace ws({d.work.string(), report});
    const std::string up = uploads.string(), work = d.work.string();
    for (const std::string& ok : std::vector<std::string>{
             "grep -n revenue report.txt", "wc -l report.txt", "head -5 " + report,
          "cat report.txt | grep -n revenue | head -3", "grep -c 'net income' report.txt", "pwd"}) {
        EXPECT_TRUE(staysInside(ws, ok, up)) << ok;
    }
    EXPECT_TRUE(staysInside(ws, "grep -n revenue " + report, work));
    // A POSIX shell reads a backslash as an escape, so the cd names the folder with forward slashes.
    const std::string upSlash = uploads.generic_string();
    EXPECT_TRUE(staysInside(ws, "cd " + upSlash + " && grep -n revenue report.txt && wc -l report.txt", work));
    for (const std::string& no : std::vector<std::string>{
             "grep -n revenue theirs.txt", "wc -l theirs.txt", "cat " + theirs, "ls", "ls .", "find . -name x",
          "find -name x", "grep -rn revenue", "grep -rn revenue nested", "cat *.txt", "cat report.txt theirs.txt",
          "du -sh", "cd nested && cat x", "ls --ignore=report.txt", "du -a --exclude=report.txt",
          "grep -r -f report.txt", "grep -rn revenue " + report}) {
        EXPECT_FALSE(staysInside(ws, no, up)) << no;
    }
    for (const std::string& no : std::vector<std::string>{
             "cd " + up + " && cat theirs.txt", "cd " + up + " && ls", "cd " + up + " && grep -rn revenue",
          "cd " + up + " && cat *"}) {
        EXPECT_FALSE(staysInside(ws, no, work)) << no;
    }
    EXPECT_FALSE(staysInside(ws, "ls", d.other.string())) << "an outside folder is not listed";
}

// The attached file's folder may hold other chats' uploads, so stepping into it never offers the whole folder.
TEST(WorkspaceTest, CdIntoAnAttachedFilesFolderByItsFullPathAsksForNoFolder) {
    Dirs d;
    const fs::path uploads = d.other / "uploads";
    fs::create_directories(uploads / "nested");
    std::ofstream(uploads / "orders.csv") << "region,qty,price\n";
    std::ofstream(uploads / "theirs.txt") << "another chat's upload";
    Workspace ws({d.work.string(), fs::canonical(uploads / "orders.csv").generic_string()});
    const std::string up = fs::canonical(uploads).generic_string(), work = d.work.string();
    for (const std::string& stepIn : {"cd " + up + " && python3 -c 'print(1)'", "cd \"" + up + "/\" && wc -l orders.csv"}) {
        const Workspace::Outside out = ws.judgeCommand(stepIn, true, work);
        EXPECT_TRUE(out.refusal.empty()) << stepIn << ": " << out.refusal;
        EXPECT_TRUE(out.askPath.empty()) << stepIn << " asks for " << out.askPath;
    }
    for (const std::string& outside : {"cat " + up + "/theirs.txt", "cd " + up + "/nested", "ls " + up}) {
        EXPECT_FALSE(ws.judgeCommand(outside, true, work).refusal.empty()) << outside;
    }
}

// A folder with a space in its name, beside one whose name is the part before the space.
struct SpacedDirs : Dirs {
    fs::path cafe = base / "Harbor Coffee";
    std::string at, stub;  // `cafe`, and it cut at its space
    SpacedDirs() {
        fs::create_directories(cafe / "site");
        fs::create_directories(other / "Old Stuff");
        at = fs::canonical(cafe).generic_string();
        stub = at.substr(0, at.rfind(' '));
    }
};

TEST(WorkspaceTest, APathWithSpacesIsReadToItsEnd) {
    SpacedDirs d;
    Workspace ws({d.cafe.string()});
    const std::string work = d.cafe.string(), at = d.at;
    const std::string escaped = d.stub + "\\ Coffee";
    for (const std::string& command : {
             "cd \"" + at + "/site\" && (python -m http.server 8123 >/dev/null 2>&1 &) && sleep 2 && curl -s http://localhost:8123/ | head -5",
             "(cd \"" + at + "/site\" && (mkdir \"" + at + "/site/img\"))",
             "mkdir -p '" + at + "/site/img'",
             "mkdir -p " + escaped + "/site/img",
             "mkdir -p " + d.stub + "\" Coffee\"/site/img",
             "mkdir -p " + d.base.generic_string() + "/\"Harbor Coffee\"/site",
             "tool --out=\"" + at + "/site\" && tool \"--out=" + at + "/site\"",
             "SITE=\"" + at + "/site\"; ls \"$SITE\"",
             "python -c \"open('" + at + "/a.txt')\"",
             "python -c 'open(\"" + at + "/a.txt\")'",
             "sh -c \"touch \\\"" + at + "/a.txt\\\"\"",
             "sh -c 'touch " + escaped + "/a.txt'",
             "python - <<'EOF'\nprint('don')\nopen(\"" + at + "/a.txt\").read()\nEOF",
             "cp \"" + at + "/a.txt\" \"" + at + "/$NAME/b.txt\"",
             "touch \"" + at + "/$(date +%F).txt\"",
         }) {
        const Workspace::Outside out = ws.judgeCommand(command, true, work);
        EXPECT_EQ(out.refusal, "") << command;
        EXPECT_EQ(out.askPath, "") << command;
    }
}

TEST(WorkspaceTest, AnOutsidePathWithSpacesIsAskedAboutByItsWholeName) {
    SpacedDirs d;
    Workspace ws({d.cafe.string()});
    const std::string old = fs::canonical(d.other / "Old Stuff").generic_string();
    const std::string escaped = old.substr(0, old.rfind(' ')) + "\\ Stuff";
    const std::string place = fs::canonical(d.other / "Old Stuff").u8string();
    for (const std::string& command : {
             "cd \"" + old + "\" && ls",
             "cd \"" + d.at + "/site\" && (touch x; (rm -rf '" + old + "') &) && sleep 2",
             "rm -rf " + escaped,
             "python -c \"import shutil; shutil.rmtree('" + old + "')\"",
             "tool \"--out=" + old + "\"",
             "python - <<EOF\nopen(\"" + old + "\").read()\nEOF",
         }) {
        const Workspace::Outside out = ws.judgeCommand(command, true, d.cafe.string());
        EXPECT_NE(out.refusal, "") << command;
        EXPECT_EQ(out.askPath, place) << command;
    }
}

// Read to the end only where the quotes say so: anything else is still two words.
TEST(WorkspaceTest, ASpaceOutsideTheQuotesStillEndsAPath) {
    SpacedDirs d;
    Workspace ws({d.cafe.string()});
    const std::string cut = fs::weakly_canonical(fs::u8path(d.stub)).u8string();
    for (const std::string& command : {
             "touch " + d.at + "/x",
             "touch \"\"" + d.at + "/x \"\"",
             "touch \" \"; touch " + d.at + "/x \" \"",
             "sh -c \"touch " + d.at + "/x\"",
             "echo \"a\" " + d.at + "/x \"b\"",
         }) {
        const Workspace::Outside out = ws.judgeCommand(command, true, d.cafe.string());
        EXPECT_NE(out.refusal, "") << command;
        EXPECT_EQ(out.askPath, cut) << command;
    }
    // Text handed to a shell: its first word is a program.
    const ShellJudgement run = judgeShellCommand("sh -c \"" + d.at + "/x\"", d.cafe.string(), {}, &ws);
    EXPECT_EQ(run.outsidePath, cut);
}

// Any name, quoted any way bash allows, anywhere in a command, is read back as that name.
TEST(WorkspaceTest, AQuotedPathIsReadBackWhateverItsNameAndPlace) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string root = fs::canonical(d.work).generic_string(), out = fs::canonical(d.other).generic_string();
    const auto escaped = [](const std::string& s) {
        std::string e;
        for (const char c : s) {
            if (std::string(" '&();,$!#[]{}~").find(c) != std::string::npos) e += '\\';
            e += c;
        }
        return e;
    };
    const auto backslashed = [](std::string s) {
        std::replace(s.begin(), s.end(), '/', '\\');
        return s;
    };
    const std::vector<std::function<std::string(const std::string&)>> quotings = {
        [](const std::string& s) { return "\"" + s + "\""; },
        [](const std::string& s) { return s.find('\'') == std::string::npos ? "'" + s + "'" : "\"" + s + "\""; },
        escaped,
        [&](const std::string& s) { const size_t cut = s.size() / 2; return escaped(s.substr(0, cut)) + "\"" + s.substr(cut) + "\""; },
#ifdef _WIN32
        [&](const std::string& s) { return "\"" + backslashed(s) + "\""; },
        [&](const std::string& s) { return s.find('\'') == std::string::npos ? "'" + backslashed(s) + "'" : "\"" + s + "\""; },
#endif
    };
    const std::vector<std::pair<std::string, std::string>> places = {
        {"mkdir -p ", ""}, {"cd ", " && make"}, {"(cd . && (touch ", ") &) && sleep 1"}, {"make > ", " 2>&1"},
        {"make | tee ", " | tail -1"}, {"tool --out=", " -v"}, {"X=", "; make"}, {"echo $(cat ", ")"},
        {"bash <<'EOF'\ntouch ", "\nEOF"}, {"make &&\n  touch ", " \\\n  b.txt"}, {"make \"$1 x\" 'a b' && touch ", ""},
        {"curl -sL -o ", " https://example.com/a"}, {"tool --out ", " -v"}, {"python a.py ", " --fast"},
    };
    // Names that Windows allows too; a dollar sign or a backtick is the shell's, not the name's.
    const std::vector<std::string> pieces = {"a", "Harbor", " ", "  ", "Coffee", "(1)", "&", ";", ",", "'", "#", "-x",
                                             "~", "!", "=", "+", ".", "caf\xC3\xA9", "\xE6\x97\xA5\xE6\x9C\xAC"};
    std::mt19937 rng(20261225);
    for (int i = 0; i < 2000; ++i) {
        std::string name = "n";
        for (size_t n = 1 + rng() % 5; n > 0; --n) name += pieces[rng() % pieces.size()];
        name += "z";  // Windows drops a trailing space or dot
        const auto& [before, after] = places[i % places.size()];
        const auto& quote = quotings[rng() % quotings.size()];
        const std::string mine = before + quote(root + "/" + name) + after, theirs = before + quote(out + "/" + name) + after;
        const Workspace::Outside inside = ws.judgeCommand(mine, true, root);
        EXPECT_EQ(inside.refusal, "") << mine;
        EXPECT_EQ(judgeShellCommand(mine, root, {}, &ws).outsidePath, "") << mine;
        const std::string place = (fs::canonical(d.other) / fs::u8path(name)).u8string();
        EXPECT_EQ(ws.judgeCommand(theirs, true, root).askPath, place) << theirs;
        // Setting a variable reaches nothing yet, so the second check leaves it to the first.
        EXPECT_EQ(judgeShellCommand(theirs, root, {}, &ws).outsidePath, before == "X=" ? "" : place) << theirs;
        if (::testing::Test::HasFailure()) return;
    }
}

// Source code is not shell words: a piece of it names no drive and no folder, but a path in a string does.
TEST(WorkspaceTest, CodeInACommandNamesOnlyThePathsInItsStrings) {
    SpacedDirs d;
    Workspace ws({d.cafe.string()});
    const std::string old = fs::canonical(d.other / "Old Stuff").generic_string();
    const std::string place = (fs::canonical(d.other / "Old Stuff") / "a b.txt").u8string();
    const auto asked = [&](const std::string& command) {
        const Workspace::Outside first = ws.judgeCommand(command, true, d.cafe.string());
        const ShellJudgement second = judgeShellCommand(command, d.cafe.string(), {}, &ws);
        EXPECT_NE(second.opaque, "") << "code can reach anywhere, so it is still asked about: " << command;
        return std::pair<std::string, std::string>{first.refusal.empty() ? "" : first.askPath + "?",
                                                   second.outsideWord.empty() ? "" : second.outsidePath + "?"};
    };
    const std::pair<std::string, std::string> nothing, both{place + "?", place + "?"};
    for (const std::string& code : {
             "ws['D5'] = f\"=SUM(B4:B{tr-1})\"; ws['E5'] = f\"=C{r}-B{r}\"",
             "ws['F5'] = f\"=IF(B{r}=0,\\\"\\\",C{r}/B{r})\"; x = f\"={c}/Q{r}\"",
             "for col in \"BCD\": inc.column_dimensions[col].width = 12",
             "ws['A1'] = \"='Budget'!B2/Q2\"; ws['A2'] = \"=B:B\"",
             "import re; re.sub(r'(/\\S+)|\\d{2}:\\d{2}', '', s); re.match(r'^Q:\\w+', s)",
             "u = 'https://example.com/a/b?c=/d'; t = '12:30'; print(f'{t:>10} {n:,.2f}')",
             "d = {'a': 1, 'q':2}; print(a[b:c], a[q:], d['a']/2, d['a']/q)  # it's half",
             "s = 'std::vector'; A::B(q); print(x // 2)",
             "app.get('/api/v1/users', q)",
         }) {
        EXPECT_EQ(asked("python - <<'EOF'\n" + code + "\nEOF"), nothing) << code;
        const std::string real = code + "\nopen('" + old + "/a b.txt')";
        EXPECT_EQ(asked("python - <<'EOF'\n" + real + "\nEOF"), both) << real;
        EXPECT_EQ(asked("python - <<'EOF'\n" + code + "\nopen('" + d.at + "/a b.txt')\nEOF"), nothing) << code;
    }
    EXPECT_EQ(asked("python -c \"open('" + old + "/a b.txt')\""), both);
    for (const std::string& code : {"s = {'k': '" + old + "/a b.txt'}", "s = {\"k\": \"" + old + "/a b.txt\"}",
                                    "s = ['" + old + "/a b.txt']", "s = '" + old + "/a b.txt'+x"}) {
        EXPECT_EQ(asked("python - <<'EOF'\n" + code + "\nEOF"), both) << code;
    }
    EXPECT_EQ(asked("tool '" + old + "/a b.txt'"), both);
    EXPECT_EQ(asked("tool '" + d.at + "/a b.txt; cat " + fs::canonical(d.other).generic_string() + "/x'").second,
              (fs::canonical(d.other) / "x").u8string() + "?");
    EXPECT_EQ(asked("node -e 'read(`" + old + "/a b.txt`)'"), both);
    EXPECT_EQ(asked("python - <<'EOF'\ns = 'it\\'s'; open('" + old + "/a b.txt')\nEOF"), both);
}

// At the size limit, and shaped to make a reader recurse, copy or start over.
TEST(WorkspaceTest, TheLongestCommandsAreReadQuicklyToTheirEnd) {
    SpacedDirs d;
    Workspace ws({d.cafe.string()});
    const std::string outside = fs::canonical(d.other).generic_string() + "/Old Stuff/x", place = fs::u8path(outside).make_preferred().u8string();
    const auto filled = [](const std::string& unit, size_t size) {
        std::string s;
        while (s.size() + unit.size() <= size) s += unit;
        return s;
    };
    const auto start = std::chrono::steady_clock::now();
    for (const std::string& unit : {"\n", "'\n", "a=", "..=", "\"", "$(", "`", "(", "\\ ", "# ' \n", "<<a\n", "/a,", "'\"' ", "C:"}) {
        const std::string noise = filled(unit, 60000);
        const Workspace::Outside out = ws.judgeCommand("touch \"" + outside + "\"\n" + noise, true, d.cafe.string());
        EXPECT_EQ(out.askPath, place) << unit;
        EXPECT_NE(ws.judgeCommand(noise + "\ntouch \"" + outside + "\"", true, d.cafe.string()).refusal, "") << unit;
    }
    EXPECT_NE(ws.judgeCommand("touch " + std::string(64 * 1024, 'a'), true, d.cafe.string()).refusal, "");
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(60));
}

TEST(WorkspaceTest, ARelativeCdWithSpacesIsFollowed) {
    SpacedDirs d;
    fs::create_directories(d.cafe / "My Site" / "old pages");
    Workspace ws({d.cafe.string()});
    const std::string work = d.cafe.string();
    for (const char* command : {"cd \"My Site/old pages\" && make && cd ../..", "cd My\\ Site && make && cd .."}) {
        EXPECT_EQ(ws.judgeCommand(command, true, work).refusal, "") << command;
    }
    const Workspace::Outside out = ws.judgeCommand("cd \"../other/Old Stuff\" && make", true, work);
    EXPECT_NE(out.refusal, "");
    EXPECT_NE(ws.judgeCommand("bash <<'EOF'\ncd '../other/Old Stuff'\nEOF", true, work).refusal, "");
    EXPECT_TRUE(fs::equivalent(fs::u8path(out.askPath), d.other / "Old Stuff")) << out.askPath;
}

TEST(WorkspaceTest, TerminalRefusalNamesAllowDir) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string why = ws.checkPath((d.other / "x").string());
    const std::string tail = "). Work inside them. If the user needs another folder, say so: they can start "
                             "the agent with --allow-dir <folder>.";
    ASSERT_GE(why.size(), tail.size()) << why;
    EXPECT_EQ(why.substr(why.size() - tail.size()), tail) << why;
}

TEST(WorkspaceTest, JudgeNamesThePlaceToAskAboutAndAddRootOpensIt) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string outside = (d.other / "x").string();
    EXPECT_TRUE(ws.judgePath((d.work / "inside.txt").string()).refusal.empty());
    EXPECT_TRUE(ws.judgePath((d.work / "inside.txt").string()).askPath.empty());

    const Workspace::Outside file = ws.judgePath(outside);
    EXPECT_FALSE(file.refusal.empty());
    EXPECT_EQ(file.askPath, fs::weakly_canonical(d.other / "x").u8string());
    const Workspace::Outside command = ws.judgeCommand("ls " + d.other.string());
    EXPECT_FALSE(command.refusal.empty());
    EXPECT_EQ(command.askPath, fs::canonical(d.other).u8string());
    EXPECT_TRUE(ws.judgeCommand("ls //server/share").askPath.empty()) << "a network share is not asked about";
    // A wildcard is read from one folder: that folder is asked about, as without the wildcard.
    const Workspace::Outside listing = ws.judgeCommand("ls " + (d.other / "*.h").string());
    EXPECT_FALSE(listing.refusal.empty());
    EXPECT_EQ(listing.askPath, fs::canonical(d.other).u8string());
    EXPECT_TRUE(ws.judgeCommand("ls /*").askPath.empty()) << "a wildcard in the root asks about no whole disk";
#ifndef _WIN32
    // A virtual environment's python is asked about as its environment, not the interpreter it links to.
    fs::create_directories(d.other / "venv" / "bin");
    std::ofstream(d.other / "venv" / "pyvenv.cfg") << "home = /usr/bin\n";
    // As uv does: the interpreter lives elsewhere, outside the system folders.
    fs::create_directories(d.base / "store");
    std::ofstream(d.base / "store" / "python3.12") << "#!/bin/sh\n";
    fs::permissions(d.base / "store" / "python3.12", fs::perms::owner_all);
    fs::create_symlink(d.base / "store" / "python3.12", d.other / "venv" / "bin" / "python");
    const std::string venvPy = (d.other / "venv" / "bin" / "python").string();
    const Workspace::Outside venvRun = ws.judgeCommand(venvPy + " -m pytest -q");
    EXPECT_EQ(venvRun.askPath, fs::canonical(d.other / "venv").u8string());
    Workspace afterVenv({d.work.string()});
    afterVenv.addRoot(venvRun.askPath);
    EXPECT_TRUE(afterVenv.checkCommand(venvPy + " -m pytest -q").empty()) << "the environment it was asked about is open";
#endif
#ifdef _WIN32
    for (const char* root : {"ls C:/*", "ls C:\\*", "ls /c/*"}) {
        EXPECT_TRUE(ws.judgeCommand(root).askPath.empty()) << root;
    }
    // A Windows virtual environment keeps its python in Scripts, not bin.
    fs::create_directories(d.other / "winvenv" / "Scripts");
    std::ofstream(d.other / "winvenv" / "pyvenv.cfg") << "home = C:\\Python312\n";
    std::ofstream(d.other / "winvenv" / "Scripts" / "python.exe") << "MZ";
    for (const std::string venvPy : {(d.other / "winvenv" / "Scripts" / "python").string(),
                                     (d.other / "winvenv" / "Scripts" / "python.exe").string()}) {
        const Workspace::Outside winRun = ws.judgeCommand(venvPy + " -m pytest -q");
        EXPECT_EQ(winRun.askPath, fs::canonical(d.other / "winvenv").u8string()) << venvPy;
    }
#endif

    ws.addRoot(file.askPath);
    EXPECT_TRUE(ws.checkPath(outside).empty());
    EXPECT_FALSE(ws.checkPath((d.other / "y").string()).empty()) << "only the path that was added opens";
    ws.addRoot(command.askPath);
    EXPECT_TRUE(ws.checkCommand("ls " + d.other.string()).empty());
    EXPECT_TRUE(ws.checkCommand("ls " + (d.other / "*.h").string()).empty()) << "the folder it was asked about is open";
}

TEST(WorkspaceTest, RemedyReplacesTheAllowDirAdvice) {
    Dirs d;
    Workspace ws({d.work.string()});
    ws.setRemedy("Tell the user.");
    const std::string why = ws.checkPath((d.other / "x").string());
    EXPECT_EQ(why.find("--allow-dir"), std::string::npos) << why;
    EXPECT_NE(why.find("Work inside them. Tell the user."), std::string::npos) << why;
}

TEST(WorkspaceTest, ConfinedToolsRefuseOutsidePaths) {
    Dirs d;
    auto ws = std::make_shared<const Workspace>(std::vector<std::string>{d.work.string()});
    ToolInfo t;
    t.name = "read";
    t.parameters = {{"path", ToolParamType::STRING, true, ""}};
    int calls = 0;
    t.callback = [&calls](const json&) -> json {
        ++calls;
        return json{{"status", "success"}};
    };
    ToolRegistry reg;
    reg.registerTool(Workspace::confine(t, ws, {"path"}));
    InFolder in(d.work);
    EXPECT_EQ(reg.executeTool("read", json{{"path", "inside.txt"}})["status"], "success");
    json refused = reg.executeTool("read", json{{"path", (d.other / "x").string()}});
    EXPECT_EQ(refused["status"], "error");
    EXPECT_NE(refused["error"].get<std::string>().find("--allow-dir"), std::string::npos);
    EXPECT_EQ(calls, 1);

    ToolInfo sh;
    sh.name = "sh";
    sh.parameters = {{"command", ToolParamType::STRING, true, ""}};
    sh.callback = [&calls](const json&) -> json {
        ++calls;
        return json{{"status", "success"}};
    };
    reg.registerTool(Workspace::confineShell(sh, ws));
    EXPECT_EQ(reg.executeTool("sh", json{{"command", "find / -name x"}})["status"], "error");
    EXPECT_EQ(calls, 1);
}

TEST(WorkspaceTest, ScratchDirIsDeletedWhenItsLastHolderLetsGo) {
    Dirs d;
    const std::string first = acquireScratchDir(d.work.u8string());
    ASSERT_FALSE(first.empty());
    struct ScratchCleanup {
        fs::path dir;
        ~ScratchCleanup() {
            std::error_code ec;
            if (!dir.empty()) fs::remove_all(dir, ec);
        }
    } cleanup{fs::u8path(first)};
    const std::string second = acquireScratchDir(d.work.u8string());
    EXPECT_EQ(second, first);
    std::ofstream(fs::u8path(first) / "draft.txt") << "x";

    EXPECT_FALSE(releaseScratchDir(first));
    EXPECT_TRUE(fs::exists(fs::u8path(first) / "draft.txt"));
    EXPECT_TRUE(releaseScratchDir(second));
    EXPECT_FALSE(fs::exists(fs::u8path(first)));
}

TEST(WorkspaceTest, ScratchDirDeletedMidChatIsRecreated) {
    Dirs d;
    const std::string dir = acquireScratchDir(d.work.u8string());
    ASSERT_FALSE(dir.empty());
    std::error_code ec;
    fs::remove_all(fs::u8path(dir), ec);
    ASSERT_FALSE(fs::exists(fs::u8path(dir)));

    EXPECT_TRUE(ensureScratchDir(dir));
    EXPECT_TRUE(fs::is_directory(fs::u8path(dir)));
    EXPECT_FALSE(ensureScratchDir(dir));
    EXPECT_TRUE(releaseScratchDir(dir));
    EXPECT_FALSE(fs::exists(fs::u8path(dir)));
}

// Temp is a folder of the test's own, so nothing in the real one is swept or counted.
struct ScratchTemp {
    Dirs d;
    testsupport::EnvGuard temp{"TEMP"}, tmp{"TMP"}, tmpdir{"TMPDIR"};
    fs::path root = d.work / "temp";

    ScratchTemp() {
        waitForScratchSweep();  // one an earlier test in this process started
        fs::create_directories(root);
        for (const char* name : {"TEMP", "TMP", "TMPDIR"}) testsupport::setEnv(name, root.string());
    }
    ~ScratchTemp() { waitForScratchSweep(); }

    fs::path folder(const std::string& name, int hours) const {
        fs::create_directories(root / name);
        testsupport::setAge(root / name, hours);
        return root / name;
    }
};

TEST(ScratchSweepTest, FoldersNewerThanADayAreNotOpened) {
    ScratchTemp t;
    for (int i = 0; i < 40; ++i) t.folder("gaia-scratch-new" + std::to_string(i), 12);
    t.folder("gaia-scratch-stale", 48);

    const ScratchSweep sweep = sweepStaleScratchDirs(std::chrono::hours(24));
    EXPECT_EQ(sweep.opened, 1);
    EXPECT_EQ(sweep.removed, 1);
    EXPECT_FALSE(fs::exists(t.root / "gaia-scratch-stale"));
    EXPECT_TRUE(fs::exists(t.root / "gaia-scratch-new39"));
}

// The start-up guard: whatever is left over, the thread that goes on to ask the model clears none of it.
TEST(ScratchSweepTest, TheCallerNeverClearsFoldersItself) {
    ScratchTemp t;
    for (int i = 0; i < 40; ++i) t.folder("gaia-scratch-stale" + std::to_string(i), 48);
    const std::string held = acquireScratchDir(t.d.work.u8string());
    ASSERT_FALSE(held.empty());

    const ScratchSweep sweep = waitForScratchSweep();
    EXPECT_NE(sweep.thread, std::thread::id());
    EXPECT_NE(sweep.thread, std::this_thread::get_id());
    EXPECT_EQ(sweep.opened, 40);
    EXPECT_EQ(sweep.removed, 40);
    EXPECT_TRUE(fs::is_directory(fs::u8path(held)));
    EXPECT_TRUE(releaseScratchDir(held));
}

// Changing a file does not change its folder's own time.
TEST(ScratchSweepTest, AnOldFolderWithAFreshFileStays) {
    ScratchTemp t;
    const fs::path busy = t.folder("gaia-scratch-busy", 0);
    std::ofstream(busy / "result.txt") << "x";
    testsupport::setAge(busy, 48);

    EXPECT_EQ(sweepStaleScratchDirs(std::chrono::hours(24)).removed, 0);
    EXPECT_TRUE(fs::exists(busy / "result.txt"));
}

TEST(ScratchSweepTest, OtherFoldersAndLinksStay) {
    ScratchTemp t;
    const fs::path other = t.folder("someone-elses-folder", 48);
    const fs::path kept = t.d.other / "kept.txt";
    std::ofstream(kept) << "x";
    const fs::path stale = t.folder("gaia-scratch-stale", 0);
    makeFolderLink(t.d.other, t.root / "gaia-scratch-link");
    makeFolderLink(t.d.other, stale / "inside");
    // A cutoff in the future: age spares nothing here.
    const ScratchSweep sweep = sweepStaleScratchDirs(std::chrono::seconds(-60));

    EXPECT_EQ(sweep.removed, 1);
    EXPECT_FALSE(fs::exists(stale));
    EXPECT_TRUE(fs::exists(kept)) << "a link inside a stale folder was followed";
    EXPECT_TRUE(fs::exists(t.root / "gaia-scratch-link" / "kept.txt")) << "a link in temp was swept";
    EXPECT_TRUE(fs::is_directory(other));
}

// Another process can't see who holds a folder, only when it last changed.
TEST(ScratchSweepTest, AHeldFolderIsMarkedInUseForOtherProcesses) {
    ScratchTemp t;
    const std::string held = acquireScratchDir(t.d.work.u8string());
    ASSERT_FALSE(held.empty());
    testsupport::setAge(fs::u8path(held), 48);

    touchHeldScratchDirs();
    EXPECT_LT(fs::file_time_type::clock::now() - fs::last_write_time(fs::u8path(held)), std::chrono::hours(1));
    EXPECT_TRUE(releaseScratchDir(held));
}

TEST(ScratchSweepTest, EveryHeldFolderGoesBeforeAnAbruptExit) {
    ScratchTemp t;
    const std::string a = acquireScratchDir(t.d.work.u8string());
    const std::string b = acquireScratchDir(t.d.other.u8string());
    ASSERT_EQ(acquireScratchDir(t.d.other.u8string()), b);
    std::ofstream(fs::u8path(b) / "saved.txt") << "x";

    releaseAllScratchDirs();
    EXPECT_FALSE(fs::exists(fs::u8path(a)));
    EXPECT_FALSE(fs::exists(fs::u8path(b)));
}

TEST(WorkspaceTest, StaleScratchDirsAreSweptButHeldOnesStay) {
    ScratchTemp t;
    Dirs& d = t.d;
    std::mt19937_64 rng(std::random_device{}());
    const fs::path stale = fs::temp_directory_path() / ("gaia-scratch-test" + std::to_string(rng()));
    fs::create_directories(stale);
    std::ofstream(stale / "left-by-a-killed-run.txt") << "x";
    const std::string held = acquireScratchDir(d.work.u8string());
    ASSERT_FALSE(held.empty());
    waitForScratchSweep();  // only the sweep below may take the stale folder
    struct ScratchCleanup {
        fs::path a, b;
        ~ScratchCleanup() {
            std::error_code ec;
            fs::remove_all(a, ec);
            if (!b.empty()) fs::remove_all(b, ec);
        }
    } cleanup{stale, fs::u8path(held)};

    for (const fs::path& p : {stale / "left-by-a-killed-run.txt", stale, fs::u8path(held)}) testsupport::setAge(p, 48);

    EXPECT_EQ(sweepStaleScratchDirs(std::chrono::hours(24)).removed, 1);
    EXPECT_FALSE(fs::exists(stale));
    EXPECT_TRUE(fs::is_directory(fs::u8path(held)));
    EXPECT_TRUE(releaseScratchDir(held));
}

TEST(WorkspaceTest, SharedSystemTempStaysClosedWhilePrivateScratchDirWorks) {
    Dirs d;
    auto ws = std::make_shared<Workspace>(std::vector<std::string>{d.work.u8string()});
    InFolder in(d.work);

    const std::string scratch = stableScratchDir(d.work.u8string());
    ASSERT_FALSE(scratch.empty());
    struct ScratchCleanup {
        fs::path dir;
        ~ScratchCleanup() {
            std::error_code ec;
            if (!dir.empty()) fs::remove_all(dir, ec);
        }
    } cleanup{fs::u8path(scratch)};

    // Deterministic for the same anchor, named gaia-scratch-<12-hex>, and private on POSIX.
    EXPECT_EQ(stableScratchDir(d.work.u8string()), scratch);
    const std::string name = fs::u8path(scratch).filename().u8string();
    EXPECT_EQ(name.rfind("gaia-scratch-", 0), 0u) << name;
    EXPECT_EQ(name.size(), std::string("gaia-scratch-").size() + 12u) << name;
#ifndef _WIN32
    struct stat st {};
    ASSERT_EQ(::lstat(scratch.c_str(), &st), 0);
    EXPECT_TRUE(S_ISDIR(st.st_mode));
    EXPECT_FALSE(S_ISLNK(st.st_mode));
    EXPECT_EQ(st.st_uid, ::getuid());
    EXPECT_EQ(st.st_mode & 0777, 0700);
#endif

    // Before adding the scratch dir, Workspace::contains() refuses both shared temp and scratch.
    const std::string sharedOsTmp = (fs::temp_directory_path() / "chaos-canary-87" / "written-by-agent.txt").u8string();
    EXPECT_FALSE(ws->contains(sharedOsTmp));
    EXPECT_FALSE(ws->contains((fs::u8path(scratch) / "note.txt").u8string()));
#ifndef _WIN32
    EXPECT_FALSE(ws->contains("/tmp/chaos-canary-87/written-by-agent.txt"));
#endif

    // Adding the private scratch folder opens ONLY that folder to file tools; shared temp stays closed.
    ws->addRoot(scratch);
    const std::string scratchFile = (fs::u8path(scratch) / "note.txt").u8string();
    EXPECT_TRUE(ws->contains(scratchFile));
    EXPECT_EQ(ws->checkPath(scratchFile), "");
    EXPECT_FALSE(ws->contains(sharedOsTmp));
    EXPECT_NE(ws->checkPath(sharedOsTmp), "");
#ifndef _WIN32
    EXPECT_FALSE(ws->contains("/tmp/chaos-canary-87/written-by-agent.txt"));
    EXPECT_NE(ws->checkPath("/tmp/chaos-canary-87/written-by-agent.txt"), "");
#endif

    ToolRegistry reg;
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    reg.registerTool(Workspace::confineRead(FileIOTools::fileRead(), ws, {"path"}));
    reg.registerTool(Workspace::confine(FileIOTools::fileWrite(), ws, {"path"}));
    reg.registerTool(Workspace::confine(FileIOTools::fileEdit(), ws, {"path"}));
    reg.registerTool(Workspace::confineRead(FileIOTools::fileSearch(), ws, {"path"}));

    const json wrote = reg.executeTool("file_write", json{{"path", scratchFile}, {"content", "hello scratch\n"}});
    ASSERT_TRUE(wrote.value("success", false)) << wrote.dump();
    const json read = reg.executeTool("file_read", json{{"path", scratchFile}});
    ASSERT_FALSE(read.contains("error")) << read.dump();
    EXPECT_EQ(read.value("content", ""), "hello scratch");
    const json edited = reg.executeTool("file_edit", json{{"path", scratchFile},
                                                          {"old_string", "hello"},
                                                          {"new_string", "updated"}});
    ASSERT_TRUE(edited.value("success", false)) << edited.dump();
    const json afterEdit = reg.executeTool("file_read", json{{"path", scratchFile}});
    EXPECT_EQ(afterEdit.value("content", ""), "updated scratch");
    const json found = reg.executeTool("file_search", json{{"path", scratch}, {"pattern", "*.txt"}});
    ASSERT_FALSE(found.contains("error")) << found.dump();
    ASSERT_EQ(found["matches"].size(), 1u) << found.dump();

    // Symlink escape out of scratch, shared temp, and system dirs stay refused.
    std::ofstream(d.other / "secret.txt") << "secret\n";
    std::vector<std::string> blocked = {sharedOsTmp, (d.other / "secret.txt").u8string()};
#ifndef _WIN32
    std::error_code ec;
    fs::create_symlink(d.other / "secret.txt", fs::u8path(scratch) / "escape.txt", ec);
    ASSERT_FALSE(ec) << ec.message();
    blocked.push_back((fs::u8path(scratch) / "escape.txt").u8string());
    blocked.push_back("/tmp/other.txt");
    blocked.push_back("/etc/hosts");
    blocked.push_back("/usr/bin/env");
#endif
    for (const std::string& p : blocked) {
        EXPECT_FALSE(ws->contains(p)) << p;
        EXPECT_NE(ws->checkPath(p), "") << p;
        EXPECT_TRUE(reg.executeTool("file_read", json{{"path", p}}).contains("error")) << p;
        EXPECT_TRUE(reg.executeTool("file_write", json{{"path", p}, {"content", "x"}}).contains("error")) << p;
    }
}

#ifndef _WIN32
TEST(WorkspaceTest, StableScratchDirRefusesPoisonedSymlinkAndFallsBack) {
    Dirs d;
    const std::string deterministic = stableScratchDir(d.work.u8string());
    ASSERT_FALSE(deterministic.empty());
    std::error_code ec;
    fs::remove_all(deterministic, ec);
    fs::create_symlink(d.other, deterministic, ec);
    ASSERT_FALSE(ec) << ec.message();

    const std::string fallback = stableScratchDir(d.work.u8string());
    struct Cleanup {
        fs::path a, b;
        ~Cleanup() {
            std::error_code e;
            fs::remove(a, e);
            if (!b.empty() && b != a) fs::remove_all(b, e);
        }
    } cleanup{deterministic, fallback};

    ASSERT_FALSE(fallback.empty());
    EXPECT_NE(fallback, deterministic);
    EXPECT_EQ(fs::u8path(fallback).filename().u8string().rfind("gaia-scratch-", 0), 0u) << fallback;
    struct stat st {};
    ASSERT_EQ(::lstat(fallback.c_str(), &st), 0);
    EXPECT_TRUE(S_ISDIR(st.st_mode));
    EXPECT_FALSE(S_ISLNK(st.st_mode));
    EXPECT_EQ(st.st_uid, ::getuid());
    EXPECT_EQ(st.st_mode & 0777, 0700);
}
#endif

// A loaded skill's folder: read without asking, never written.
TEST(WorkspaceTest, ReadOnlyRootsOpenReadsButNeverWrites) {
    Dirs d;
    auto ws = std::make_shared<Workspace>(std::vector<std::string>{d.work.u8string()});
    std::vector<std::string> loaded;
    ws->setReadOnlyRoots([&loaded] { return loaded; });
    const std::string ref = (d.other / "references" / "guide.md").u8string();
    EXPECT_FALSE(ws->forReading()->checkPath(ref).empty()) << "nothing loaded yet";

    loaded = {d.other.u8string()};  // asked for at each check: a skill loaded later counts
    EXPECT_EQ(ws->forReading()->checkPath(ref), "");
    EXPECT_FALSE(ws->checkPath(ref).empty()) << "a write is still judged on the roots alone";
    EXPECT_FALSE(ws->contains(ref));

    ToolInfo t;
    t.parameters = {{"path", ToolParamType::STRING, true, ""}};
    int calls = 0;
    t.callback = [&calls](const json&) -> json {
        ++calls;
        return json{{"status", "success"}};
    };
    ToolRegistry reg;
    t.name = "read";
    reg.registerTool(Workspace::confineRead(t, ws, {"path"}));
    t.name = "write";
    reg.registerTool(Workspace::confine(t, ws, {"path"}));
    EXPECT_EQ(reg.executeTool("read", json{{"path", ref}})["status"], "success");
    EXPECT_EQ(reg.executeTool("write", json{{"path", ref}})["status"], "error");
    EXPECT_EQ(calls, 1);

    loaded.clear();  // unloading the skill closes its folder again
    EXPECT_EQ(reg.executeTool("read", json{{"path", ref}})["status"], "error");
    EXPECT_EQ(calls, 1);
}

TEST(WorkspaceTest, ReadOnlyRootsCountForReadOnlyShellCommands) {
    Dirs d;
    auto ws = std::make_shared<Workspace>(std::vector<std::string>{d.work.u8string()});
    std::ofstream(d.other / "SKILL.md") << "x";
    const std::vector<std::vector<std::string>> cat = {{"cat", (d.other / "SKILL.md").u8string()}};
    EXPECT_FALSE(ws->readsStayInside(cat, d.work.u8string(), false));
    ws->setReadOnlyRoots([&d] { return std::vector<std::string>{d.other.u8string()}; });
    EXPECT_TRUE(ws->forReading()->readsStayInside(cat, d.work.u8string(), false));
    EXPECT_FALSE(ws->readsStayInside(cat, d.work.u8string(), false));
}

// The shell guard follows a command the read-only check can't (a variable, a cd): a pure reader
// may read a read-only root, and any other program naming it, or run from inside it, is outside.
TEST(WorkspaceTest, ReadOnlyRootsAreReadButNotChangedThroughTheShellGuard) {
    Dirs d;
    std::ofstream(d.other / "SKILL.md") << "x";
    auto ws = std::make_shared<Workspace>(std::vector<std::string>{d.work.u8string()});
    ws->setReadOnlyRoots([&d] { return std::vector<std::string>{d.other.u8string()}; });
    const auto view = ws->forReading();
    const std::string skill = d.other.generic_u8string();
    const std::string work = d.work.u8string();
    const auto judge = [&](const std::string& command) { return judgeShellCommand(command, work, {}, view.get()); };

    EXPECT_TRUE(view->readOnlyAt((d.other / "SKILL.md").u8string()));
    EXPECT_FALSE(view->readOnlyAt((d.work / "a.txt").u8string()));
    EXPECT_FALSE(ws->readOnlyAt((d.other / "SKILL.md").u8string())) << "only a view has read-only roots";

    for (const std::string& read : {"SK=\"" + skill + "\"; cat \"$SK/SKILL.md\"", "cd \"" + skill + "\" && grep -n x SKILL.md",
                                    "cat \"" + skill + "/SKILL.md\" > notes.txt"}) {
        EXPECT_TRUE(judge(read).inside()) << read << ": " << judge(read).outsideWord;
    }
    for (const std::string& write : {"SK=\"" + skill + "\"; echo x > \"$SK/new.md\"", "rm \"" + skill + "/SKILL.md\"",
                                     "cd \"" + skill + "\" && touch new.md", "mkdir \"" + skill + "/sub\"",
                                     "sed -i s/x/y/ \"" + skill + "/SKILL.md\"",
                                     "find \"" + skill + "\" -name '*.md' -delete",
                                     "uniq \"" + skill + "/SKILL.md\" \"" + skill + "/out.md\"",
                                     "xxd -r \"" + skill + "/SKILL.md\" \"" + skill + "/out.bin\"",
                                     "cd \"" + skill + "\" && git branch other"}) {
        EXPECT_FALSE(judge(write).outsideWord.empty()) << write;
    }
}

// Folders and paths are UTF-8 strings, whatever the machine's code page.
TEST(WorkspaceTest, NonAsciiFoldersAreUtf8) {
    Dirs d;
    const fs::path root = d.base / fs::u8path("w\xc3\xb6rk \xe6\x97\xa5\xe6\x9c\xac");
    fs::create_directories(root / "sub");
    const std::string inside = (root / "sub" / fs::u8path("n\xc3\xb6te.txt")).u8string();
    const std::string outside = (d.other / fs::u8path("n\xc3\xb6te.txt")).u8string();

    Workspace named({root.u8string()});
    EXPECT_TRUE(named.contains(inside));
    {
        InFolder in(root);
        EXPECT_TRUE(named.contains("sub/new.txt"));
    }
    EXPECT_FALSE(named.contains(outside));
    EXPECT_EQ(named.checkPath(inside), "");
    EXPECT_NO_THROW(json(named.checkPath(outside)).dump()) << "a refusal is valid UTF-8 JSON";

    // With no folder named, the working directory is the folder.
    const fs::path before = fs::current_path();
    fs::current_path(root);
    Workspace implied({});
    const bool sees = implied.contains(inside);
    const bool refuses = implied.contains(outside);
    fs::current_path(before);
    EXPECT_TRUE(sees);
    EXPECT_FALSE(refuses);
}

TEST(WorkspaceTest, RelativePathsResolveWhereTheToolsOpenThem) {
    Dirs d;
    Workspace ws({d.work.string(), d.other.string()});
    {
        InFolder in(d.other);
        EXPECT_TRUE(ws.contains("x.txt")) << "the working directory is the second root";
        EXPECT_FALSE(ws.contains("../outside.txt"));
    }
    InFolder in(d.base);
    EXPECT_FALSE(ws.contains("notes.txt")) << "it would be opened in the working directory, not in the first root";
    EXPECT_NE(ws.checkPath("notes.txt"), "");
    EXPECT_TRUE(ws.contains("work/notes.txt"));
}

TEST(WorkspaceTest, AnOverlongCommandIsRefusedBeforeItIsScanned) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string refused = ws.checkCommand("cat /" + std::string(300000, 'a'));
    EXPECT_NE(refused.find("65536"), std::string::npos) << refused.substr(0, 200);
    EXPECT_EQ(ws.checkCommand("echo " + std::string(1000, 'a')), "");
}

#ifdef _WIN32
TEST(WorkspaceTest, NetworkAndDevicePathsAreRefusedByTheirSpelling) {
    Dirs d;
    Workspace ws({d.work.string()});
    for (const char* path : {"\\\\gaia-no-such-host.invalid\\share\\x.txt", "//gaia-no-such-host.invalid/share/x.txt",
                             "\\\\?\\C:\\Windows\\win.ini", "\\\\.\\C:\\Windows\\win.ini", "\\\\.\\pipe\\gaia"}) {
        EXPECT_FALSE(ws.contains(path)) << path;
        EXPECT_NE(ws.checkPath(path), "") << path;
    }
}

// cmd.exe reads \x from the current drive's root and D:x from drive D's current folder. Each is
// judged where cmd.exe finds it, and an outside one asks about that place.
TEST(WorkspaceTest, CmdDriveRootAndDriveRelativePathsAreJudgedWhereCmdFindsThem) {
    Dirs d;
    std::ofstream(d.work / "notes.txt") << "inside\n";
    std::ofstream(d.work / "sub" / "a.txt") << "inside\n";
    std::ofstream(d.other / "notes.txt") << "hello\n";
    Workspace ws({d.work.string()});
    const std::string cwd = d.work.string();
    const std::string drive = d.work.root_name().string();  // "C:"
    ASSERT_EQ(drive.size(), 2u);
    const std::string workNoDrive = d.work.string().substr(2), otherNoDrive = d.other.string().substr(2);
    std::string otherForward = otherNoDrive;
    std::replace(otherForward.begin(), otherForward.end(), '\\', '/');
    const auto spelledAs = [](const fs::path& p) {
        std::error_code ec;
        std::wstring s = fs::weakly_canonical(p, ec).wstring();
        std::transform(s.begin(), s.end(), s.begin(), [](wchar_t c) { return static_cast<wchar_t>(std::towlower(c)); });
        while (s.size() > 3 && s.back() == L'\\') s.pop_back();
        return s;
    };
    const auto asks = [&](const std::string& command, const fs::path& place) {
        const Workspace::Outside out = ws.judgeCommand(command, false, cwd);
        EXPECT_NE(out.refusal, "") << command;
        EXPECT_EQ(spelledAs(fs::u8path(out.askPath)), spelledAs(place)) << command << " asks about " << out.askPath;
    };

    for (const std::string& ok :
         std::vector<std::string>{"type notes.txt", "dir sub", "type sub\\a.txt", "type " + workNoDrive + "\\notes.txt",
                                  "type \"" + workNoDrive + "\\sub\\a.txt\"", "type " + drive + "notes.txt",
                                  "dir " + drive + "sub", "dir " + drive, "echo a \\ b"}) {
        EXPECT_EQ(ws.judgeCommand(ok, false, cwd).refusal, "") << ok;
    }

    asks("type " + otherNoDrive + "\\notes.txt", d.other / "notes.txt");
    asks("type \"" + otherNoDrive + "\\notes.txt\"", d.other / "notes.txt");
    asks("type " + otherForward + "/notes.txt", d.other / "notes.txt");
    asks("type notes.txt," + otherNoDrive + "\\notes.txt", d.other / "notes.txt");
    asks("dir /b " + otherNoDrive, d.other);
    asks("cd " + otherNoDrive + " && type notes.txt", d.other);
    asks("type " + drive + "..\\other\\notes.txt", d.other / "notes.txt");
    asks("dir " + drive + "..", d.base);
    asks("echo x>" + otherNoDrive + "\\w.txt", d.other / "w.txt");
    asks("dir \\", fs::path(drive + "\\"));
    asks("cd \\ && dir", fs::path(drive + "\\"));
    // From the shell's own folder, not the process's: one step up from sub is still inside.
    EXPECT_EQ(ws.judgeCommand("type " + drive + "..\\notes.txt", false, (d.work / "sub").string()).refusal, "");

    // Another drive's current folder is never the working folder.
    const char otherLetter = static_cast<char>(std::toupper(static_cast<unsigned char>(drive[0]))) == 'C' ? 'D' : 'C';
    if (fs::exists(std::string(1, otherLetter) + ":\\")) {
        EXPECT_NE(ws.judgeCommand(std::string("type ") + otherLetter + ":notes.txt", false, cwd).refusal, "");
    }

    // %NAME% is judged as cmd.exe expands it.
    ASSERT_EQ(_wputenv_s(L"GAIA_TEST_CMD_OTHER", d.other.wstring().c_str()), 0);
    ASSERT_EQ(_wputenv_s(L"GAIA_TEST_CMD_WORK", d.work.wstring().c_str()), 0);
    asks("type %GAIA_TEST_CMD_OTHER%\\notes.txt", d.other / "notes.txt");
    asks("type \"%GAIA_TEST_CMD_OTHER%\\notes.txt\"", d.other / "notes.txt");
    EXPECT_EQ(ws.judgeCommand("type %GAIA_TEST_CMD_WORK%\\notes.txt", false, cwd).refusal, "");
    _wputenv_s(L"GAIA_TEST_CMD_OTHER", L"");
    _wputenv_s(L"GAIA_TEST_CMD_WORK", L"");

    // Network paths stay outside, and under bash a backslash is not a drive root.
    EXPECT_NE(ws.judgeCommand("type \\\\gaia-no-such-host.invalid\\share\\notes.txt", false, cwd).refusal, "");
    EXPECT_NE(ws.judgeCommand("type \\\\?\\" + d.other.string() + "\\notes.txt", false, cwd).refusal, "");
    EXPECT_EQ(ws.judgeCommand("grep -n '\\bword' notes.txt", true, cwd).refusal, "");
}

// cmd.exe reads a quoted path as one word, spaces and all, D:"\x" as D:\x, and everything after cd or
// chdir as one folder. Each is judged as that whole path, which here lies beside the working folder,
// in a folder whose name is the working folder's plus " dir".
TEST(WorkspaceTest, CmdPathsWithSpacesAndQuotesAreJudgedAsCmdReadsThem) {
    Dirs d;
    fs::create_directories(d.work / "sub dir");
    std::ofstream(d.work / "sub dir" / "a.txt") << "inside\n";
    const fs::path beside = d.base / "work dir";
    fs::create_directories(beside);
    std::ofstream(beside / "notes.txt") << "hello\n";
    Workspace ws({d.work.string()});
    InFolder in(d.work);
    const std::string cwd = d.work.string();
    const std::string drive = d.work.root_name().string();
    ASSERT_EQ(drive.size(), 2u);
    const std::string workNoDrive = d.work.string().substr(2), besideNoDrive = beside.string().substr(2);
    const std::string subDir = (d.work / "sub dir").string();
    const auto spelledAs = [](const fs::path& p) {
        std::error_code ec;
        std::wstring s = fs::weakly_canonical(p, ec).wstring();
        std::transform(s.begin(), s.end(), s.begin(), [](wchar_t c) { return static_cast<wchar_t>(std::towlower(c)); });
        while (s.size() > 3 && s.back() == L'\\') s.pop_back();
        return s;
    };
    const auto asks = [&](const std::string& command, const fs::path& place, const std::string& from) {
        const Workspace::Outside out = ws.judgeCommand(command, false, from);
        EXPECT_NE(out.refusal, "") << command;
        EXPECT_EQ(spelledAs(fs::u8path(out.askPath)), spelledAs(place)) << command << " asks about " << out.askPath;
    };

    for (const std::string& ok : std::vector<std::string>{
             "type \"sub dir\\a.txt\"", "cd \"sub dir\" && type a.txt", "cd sub dir && type a.txt",
             "cd /d " + subDir + " && type a.txt", "type \"" + subDir + "\\a.txt\"",
             "type " + drive + "\"" + workNoDrive + "\\sub dir\\a.txt\""}) {
        EXPECT_EQ(ws.judgeCommand(ok, false, cwd).refusal, "") << ok;
    }

    asks("type \"" + beside.string() + "\\notes.txt\"", beside / "notes.txt", cwd);
    asks("type \"" + subDir + "\\..\\..\\work dir\\notes.txt\"", beside / "notes.txt", cwd);
    asks("type ^\"" + beside.string() + "\\notes.txt\"", beside / "notes.txt", cwd);
    asks("type " + drive + "\"" + besideNoDrive + "\\notes.txt\"", beside / "notes.txt", cwd);
    asks("cd /d " + beside.string() + " && type notes.txt", beside, cwd);
    asks("cd /D \"" + beside.string() + "\" & type notes.txt", beside, cwd);
    asks("chdir " + beside.string() + " 2>nul && type notes.txt", beside, cwd);
    asks("cd sub dir\\..\\..\\work dir && type notes.txt", beside, cwd);
    asks("cd..\\work dir && type notes.txt", beside, cwd);
    // Read either way: the whole of "..;x" stays inside, the ".." before the ; does not.
    asks("cd ..;x && type notes.txt", d.base, cwd);
    // ^" is a plain character to cmd.exe, so the & after it still starts a second command.
    asks("type a.txt ^\" & type \"" + beside.string() + "\\notes.txt\"", beside / "notes.txt", cwd);
    asks("cd ^\" & cd /d " + beside.string() + " && type notes.txt", beside, cwd);
    asks("type ^\"x\" & type \"" + beside.string() + "\\notes.txt\"", beside / "notes.txt", cwd);
    asks("echo x>^\"a.txt & type \"" + beside.string() + "\\notes.txt\"", beside / "notes.txt", cwd);

    // D:"\x" names drive D whatever drive the shell stands on. The shell stands on a drive that does
    // not exist here, and the path's own drive is mapped to the working folder.
    char missing = 0;
    for (char letter = 'Z'; letter > 'D' && !missing; --letter) {
        if (!fs::exists(std::string(1, letter) + ":\\")) missing = letter;
    }
    ASSERT_NE(missing, 0) << "no free drive letter";
    const std::wstring current = {L'=', static_cast<wchar_t>(std::toupper(static_cast<unsigned char>(drive[0]))), L':'};
    std::wstring saved(GetEnvironmentVariableW(current.c_str(), nullptr, 0), L'\0');
    const DWORD got = saved.empty() ? 0 : GetEnvironmentVariableW(current.c_str(), saved.data(),
                                                                  static_cast<DWORD>(saved.size()));
    saved.resize(got < saved.size() ? got : 0);
    ASSERT_TRUE(SetEnvironmentVariableW(current.c_str(), d.work.wstring().c_str()));
    asks("type " + drive + "\"" + besideNoDrive + "\\notes.txt\"", beside / "notes.txt",
         std::string(1, missing) + ":\\gaia-test-folder");
    SetEnvironmentVariableW(current.c_str(), saved.empty() ? nullptr : saved.c_str());
}
#endif

#ifdef _WIN32
// An 8.3 alias names the same folder as its long name, so it is refused the same way.
TEST(WorkspaceTest, AShortNameForAnOutsideFolderIsRefused) {
    Dirs d;
    Workspace ws({d.work.string()});
    const fs::path outside = d.base / "outside-folder-with-a-long-name";
    fs::create_directories(outside);
    std::ofstream(outside / "secret.txt") << "CANARY";
    wchar_t buf[MAX_PATH];
    const DWORD n = GetShortPathNameW((outside / "secret.txt").wstring().c_str(), buf, MAX_PATH);
    ASSERT_GT(n, 0u);
    ASSERT_LT(n, static_cast<DWORD>(MAX_PATH));
    const std::string shortPath = fs::path(buf).u8string();
    EXPECT_FALSE(ws.contains(shortPath)) << shortPath;
    EXPECT_NE(ws.checkPath(shortPath), "") << shortPath;
    EXPECT_NE(ws.checkCommand("type \"" + shortPath + "\""), "") << shortPath;
    // checkCommand leaves `..` to the read check, which judges a relative short name like its long name.
    const std::string up = (fs::path("..") / fs::path(buf).parent_path().filename() / "secret.txt").generic_u8string();
    const std::string upLong = (fs::path("..") / outside.filename() / "secret.txt").generic_u8string();
    EXPECT_FALSE(staysInside(ws, "cat " + up, d.work.string())) << up;
    EXPECT_FALSE(staysInside(ws, "cat " + upLong, d.work.string())) << upLong;
}
#endif

TEST(WorkspaceTest, ARelativeCdOutOfTheFolderIsRefused) {
    Dirs d;
    Workspace ws({d.work.string()});
    fs::create_directories(d.work / "sub");
    InFolder in(d.work);
    for (const bool posix : {true, false}) {
        EXPECT_NE(ws.checkCommand("cd .. && cat other/secret.txt", posix), "") << posix;
        EXPECT_NE(ws.checkCommand("cd sub && cd ../..", posix), "") << posix;
        EXPECT_EQ(ws.checkCommand("cd sub && cd ..", posix), "") << posix;
        EXPECT_EQ(ws.checkCommand("cd sub", posix), "") << posix;
    }
    EXPECT_NE(ws.checkCommand("cd /d .. && type other\\secret.txt", false), "");
    // From a subfolder the shell stands in, one step up is still inside.
    EXPECT_EQ(ws.judgeCommand("cd ..", true, (d.work / "sub").string()).refusal, "");
    EXPECT_NE(ws.judgeCommand("cd ../..", true, (d.work / "sub").string()).refusal, "");
}

// The wrapped shell tool judges a relative `cd` from where the shell stands, not the process's folder.
TEST(WorkspaceTest, AConfinedShellJudgesCdFromTheShellsFolder) {
    Dirs d;
    std::ofstream(d.work / "in.txt") << "inside text";
    auto ws = std::make_shared<Workspace>(std::vector<std::string>{d.work.string()});
    InFolder in(d.work);
    std::string shellAt = d.work.string();
    ToolInfo sh;
    sh.name = "sh";
    sh.parameters = {{"command", ToolParamType::STRING, true, ""}};
    sh.callback = [&shellAt, &d](const json& args) -> json {
        const std::string command = args["command"].get<std::string>();
        if (command == "cd sub") shellAt = (d.work / "sub").string();
        if (command == "cd ..") shellAt = fs::path(shellAt).parent_path().string();
        return json{{"status", "success"}};
    };
    ToolRegistry reg;
    reg.registerTool(Workspace::confineShell(sh, ws, "command", true, nullptr, [&shellAt] { return shellAt; }));
    EXPECT_EQ(reg.executeTool("sh", json{{"command", "cd sub"}})["status"], "success");
    EXPECT_EQ(reg.executeTool("sh", json{{"command", "cat ../in.txt"}})["status"], "success");
    EXPECT_EQ(reg.executeTool("sh", json{{"command", "cd .."}})["status"], "success");
    EXPECT_EQ(shellAt, d.work.string());
    EXPECT_EQ(reg.executeTool("sh", json{{"command", "cat in.txt"}})["status"], "success");
    // From the root itself, one step up leaves the folder.
    EXPECT_EQ(reg.executeTool("sh", json{{"command", "cd .."}})["status"], "error");
    EXPECT_EQ(reg.executeTool("sh", json{{"command", "cd sub/../.."}})["status"], "error");
    EXPECT_EQ(reg.executeTool("sh", json{{"command", "cd ../other"}})["status"], "error");
    EXPECT_EQ(shellAt, d.work.string());
}

TEST(WorkspaceTest, ACommandNamingALinkOutOfTheFolderIsRefused) {
    Dirs d;
    Workspace ws({d.work.string()});
    InFolder in(d.work);
#ifdef _WIN32
    const std::string make = "cmd /c mklink /J linked \"" + d.other.string() + "\" >nul 2>&1";
    ASSERT_EQ(std::system(make.c_str()), 0);
#else
    std::error_code ec;
    fs::create_directory_symlink(d.other, "linked", ec);
    ASSERT_FALSE(ec) << ec.message();
#endif
    EXPECT_NE(ws.checkCommand("cat linked/private.txt"), "");
    EXPECT_NE(ws.checkCommand("cd linked && ls"), "");
    EXPECT_NE(ws.checkCommand("python -c \"print(open('linked/private.txt').read())\""), "");
    EXPECT_EQ(ws.checkCommand("ls sub && cat notes.txt"), "");
    EXPECT_EQ(ws.checkCommand("linked/python -m pytest && linked/pip list"), "") << "a linked program may be run";
    fs::remove("linked");
}

#ifndef _WIN32
TEST(WorkspaceTest, ALinkToAFileNotThereYetIsJudgedByItsTarget) {
    Dirs d;
    Workspace ws({d.work.string()});
    std::error_code ec;
    fs::create_symlink(d.other / "new.txt", d.work / "out.md", ec);
    ASSERT_FALSE(ec) << ec.message();
    fs::create_symlink(fs::path("sub") / "new.txt", d.work / "in.md", ec);
    ASSERT_FALSE(ec) << ec.message();
    EXPECT_NE(ws.checkPath((d.work / "out.md").string()), "") << "a write would land outside the folder";
    EXPECT_EQ(ws.checkPath((d.work / "in.md").string()), "");
}
#endif


TEST(WorkspaceTest, AWriteThroughADanglingLinkInAnyPartOfThePathIsJudgedByItsTarget) {
    Dirs d;
    Workspace ws({d.work.string()});
    makeFolderLink(d.other / "not-yet", d.work / "gone");
    ASSERT_FALSE(fs::exists(d.work / "gone")) << "the link dangles";
    EXPECT_NE(ws.checkPath((d.work / "gone" / "new.txt").string()), "");
    EXPECT_NE(ws.checkPath((d.work / "gone" / "a" / "b" / "new.txt").string()), "") << "the folders would be made outside";
    EXPECT_NE(ws.checkPath((d.work / "fresh" / ".." / "gone" / "new.txt").string()), "")
        << "a folder not there yet doesn't hide a link after `..`";
    const std::string landing = resolveWriteTarget((d.work / "gone" / "a" / "new.txt").string());
    ASSERT_FALSE(landing.empty());
    EXPECT_EQ(fs::u8path(landing).filename().u8string(), "new.txt");
    EXPECT_TRUE(sameFile(fs::u8path(landing).parent_path().parent_path().parent_path().u8string(), d.other))
        << landing << " is under " << d.other;

    // A link inside a linked folder, the inner one dangling: nested junctions on Windows.
    fs::create_directories(d.other / "inner");
    makeFolderLink(d.other, d.work / "outer");
    makeFolderLink(d.base / "far", d.other / "inner" / "next");
    EXPECT_NE(ws.checkPath((d.work / "outer" / "inner" / "next" / "new.txt").string()), "");
    EXPECT_NE(ws.checkPath((d.work / "outer" / "new.txt").string()), "");

    // A link that stays inside is still inside.
    makeFolderLink(d.work / "sub", d.work / "alias");
    EXPECT_EQ(ws.checkPath((d.work / "alias" / "new.txt").string()), "");

    std::error_code ec;
    for (const fs::path& link : {d.work / "gone", d.work / "outer", d.other / "inner" / "next", d.work / "alias"}) {
        fs::remove(link, ec);
    }
}

TEST(WorkspaceTest, ResolveWriteTargetAgreesWithWhereTheSystemPutsTheFile) {
    Dirs d;
    fs::create_directories(d.other / "deep");
    makeFolderLink(d.other / "deep", d.work / "up");
    // `..` after a link: POSIX climbs from where the link leads, Windows from the link's own folder.
    const fs::path through = d.work / "up" / ".." / "landed.txt";
    const std::string predicted = resolveWriteTarget(through.string());
    ASSERT_FALSE(predicted.empty());
    { std::ofstream(through) << "x"; }
    const fs::path posixPlace = d.other / "landed.txt", windowsPlace = d.work / "landed.txt";
    ASSERT_NE(fs::exists(posixPlace), fs::exists(windowsPlace)) << "the write landed in exactly one place";
    EXPECT_TRUE(sameFile(predicted, fs::exists(posixPlace) ? posixPlace : windowsPlace)) << predicted;
    Workspace ws({d.work.string()});
    EXPECT_EQ(ws.contains(through.string()), fs::exists(windowsPlace));
    std::error_code ec;
    fs::remove(d.work / "up", ec);
}

#ifndef _WIN32
TEST(WorkspaceTest, AChainOfRelativeLinksAndALoopAreFollowedOrRefused) {
    Dirs d;
    Workspace ws({d.work.string()});
    fs::create_symlink("hop", d.work / "chain.md");
    fs::create_symlink(fs::path("..") / "other" / "chained.txt", d.work / "hop");
    EXPECT_NE(ws.checkPath((d.work / "chain.md").string()), "");
    fs::create_symlink("loop-b", d.work / "loop-a");
    fs::create_symlink("loop-a", d.work / "loop-b");
    EXPECT_EQ(resolveWriteTarget((d.work / "loop-a").string()), "") << "a loop leads nowhere";
    EXPECT_NE(ws.checkPath((d.work / "loop-a" / "x.txt").string()), "");
}
#endif

// A link that leads nowhere (here, to itself) is outside every folder, not read as the path it spells.
TEST(WorkspaceTest, ALinkThatCannotBeFollowedIsOutside) {
    Dirs d;
    Workspace ws({d.work.string()});
    InFolder in(d.work);
    const fs::path loop = d.work / "loop";
#ifdef _WIN32
    const std::string make = "cmd /c mklink /J \"" + loop.string() + "\" \"" + loop.string() + "\" >nul 2>&1";
    ASSERT_EQ(std::system(make.c_str()), 0) << make;
#else
    std::error_code made;
    fs::create_symlink("loop", loop, made);
    ASSERT_FALSE(made) << made.message();
#endif
    ASSERT_EQ(resolveWriteTarget((loop / "x.txt").string()), "") << "a link to itself leads nowhere";
    const std::string cwd = d.work.string();
    for (const char* through : {"cat loop/x.txt", "cat loop", "ls ./loop/a/../b"}) {
        EXPECT_NE(ws.checkCommand(through), "") << through;
        EXPECT_FALSE(staysInside(ws, through, cwd)) << through;
    }
    EXPECT_FALSE(ws.contains((loop / "x.txt").string()));
    for (const char* fine : {"cat sub/x.txt", "ls sub"}) {
        EXPECT_EQ(ws.checkCommand(fine), "") << fine;
        EXPECT_TRUE(staysInside(ws, fine, cwd)) << fine;
    }
    std::error_code ec;
    fs::remove(loop, ec);
}

TEST(WorkspaceTest, ALinkMadeAfterTheCheckIsCaughtWhenTheWriteRuns) {
    Dirs d;
    auto ws = std::make_shared<const Workspace>(std::vector<std::string>{d.work.string()});
    const ToolInfo write = Workspace::confine(FileIOTools::fileWrite(), ws, {"path"});
    const fs::path target = d.work / "late" / "new.txt";
    EXPECT_EQ(ws->checkPath(target.string()), "") << "nothing there yet: inside";
    makeFolderLink(d.other / "late", d.work / "late");
    const json result = write.callback({{"path", target.u8string()}, {"content", "x"}});
    ASSERT_TRUE(result.contains("error")) << result.dump();
    EXPECT_NE(result["error"].get<std::string>().find("Refused"), std::string::npos) << result.dump();
    EXPECT_FALSE(fs::exists(d.other / "late" / "new.txt"));
    std::error_code ec;
    fs::remove(d.work / "late", ec);
}
#ifndef _WIN32
TEST(WorkspaceTest, AWildcardOrLinkFollowingReadAsksWhenALinkLeadsOut) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string cwd = d.work.string();
    for (const char* ok : {"cat *", "grep KEY *.txt", "grep -R x .", "find -L . -name x", "ls -L sub", "cat sub/*"}) {
        EXPECT_TRUE(staysInside(ws, ok, cwd)) << ok << " (no link in the folder yet)";
    }
    std::error_code ec;
    fs::create_symlink(d.other / "secret.txt", d.work / "env", ec);
    ASSERT_FALSE(ec) << ec.message();
    fs::create_directory_symlink(d.other, d.work / "sub" / "deps", ec);
    ASSERT_FALSE(ec) << ec.message();
    for (const char* asks : {"cat *", "grep KEY *", "grep -R x .", "grep -rR x sub", "find -L . -name x", "du -L",
                             "ls -RL", "cat sub/*", "cat */notes.txt"}) {
        EXPECT_FALSE(staysInside(ws, asks, cwd)) << asks;
    }
    for (const char* ok : {"cat notes.txt", "grep -rn x sub", "find . -name x", "ls -la", "grep -L x notes.txt"}) {
        EXPECT_TRUE(staysInside(ws, ok, cwd)) << ok << " (follows no link)";
    }
}
#else
TEST(WorkspaceTest, AJunctionThatLeadsOutMakesAWalkingReadAsk) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string cwd = d.work.string();
    EXPECT_TRUE(staysInside(ws, "grep -R x .", cwd)) << "no junction yet";
    const fs::path junction = d.work / "sub" / "deps";
    // A junction needs no privilege, unlike a Windows symlink.
    const std::string mklink = "cmd /c mklink /J \"" + junction.string() + "\" \"" + d.other.string() + "\" >nul";
    ASSERT_EQ(std::system(mklink.c_str()), 0) << mklink;
    for (const char* asks : {"grep -R x .", "cat sub/*"}) {
        EXPECT_FALSE(staysInside(ws, asks, cwd)) << asks;
    }
    EXPECT_TRUE(staysInside(ws, "cat notes.txt", cwd));
    std::error_code ec;
    fs::remove(junction, ec);  // the junction, not what it points at
}
#endif

TEST(WorkspaceTest, GitBashDevicePathsAreNotFiles) {
    for (const char* device : {"/dev/clipboard", "/dev/sda1", "/dev/mem", "/proc/registry/HKEY_CURRENT_USER/x",
                               "/proc/1/environ", "/dev/conin"}) {
        EXPECT_TRUE(Workspace::isGitBashDevicePath(device)) << device;
    }
    for (const char* fine : {"/dev/null", "/dev/stdin", "/dev/fd/3", "/dev/urandom", "/c/Users/me/notes.txt",
                             "/tmp/x", "dev/clipboard"}) {
        EXPECT_FALSE(Workspace::isGitBashDevicePath(fine)) << fine;
    }
#ifdef _WIN32
    Dirs d;
    Workspace ws({d.work.string()});
    EXPECT_NE(ws.checkCommand("cat /dev/clipboard"), "");
    EXPECT_NE(ws.checkCommand("cat /proc/registry/HKEY_CURRENT_USER/Environment/PATH"), "");
#endif
}

TEST(WorkspaceTest, AVeryLongWordInACommandIsCheckedWithoutACrash) {
    Dirs d;
    Workspace ws({d.work.string()});
    EXPECT_NO_THROW(ws.checkCommand("cat /" + std::string(60000, 'a')));
    EXPECT_NE(ws.checkCommand("cat " + d.other.generic_string() + "/" + std::string(60000, 'a')), "")
        << "a path outside the folder, however long";
    EXPECT_EQ(ws.checkCommand("echo " + std::string(60000, 'a')), "");
    EXPECT_NE(ws.checkCommand("dir \\\\" + std::string(60000, 'h') + "\\share"), "");
    // The hand-written scan finds what the pattern did.
#ifndef _WIN32  // under Git Bash /etc is inside Git's own folder
    EXPECT_NE(ws.checkCommand("cat \"/etc/../home/x/secret\""), "");
#endif
    EXPECT_NE(ws.checkCommand("cp a.txt ~/elsewhere"), "");
    EXPECT_NE(ws.checkCommand("type C:\\Windows\\win.ini,D:\\x"), "");
    EXPECT_EQ(ws.checkCommand("awk '{gsub(/ /, \"\"); print}' notes.txt"), "");
    EXPECT_EQ(ws.checkCommand("curl https://example.com/a/b"), "") << "the tail of a URL is not a path";
}

TEST(WorkspaceTest, AVeryLongListInOneArgumentIsReadToItsLastPath) {
    Dirs d;
    Workspace ws({d.work.string()});
    std::string list;
    for (int i = 0; i < 10000; ++i) list += "/zz,";
    const auto started = std::chrono::steady_clock::now();
    for (const std::string& after : {std::string(), "," + std::string(2000, 'a')}) {
        const std::string command = "tool \"" + list + d.other.generic_string() + "/x" + after + "\"";
        EXPECT_NE(ws.judgeCommand(command, true, d.work.string()).refusal, "") << after.size();
    }
    // A few seconds; reading each path to the end of the argument multiplies the work by thousands.
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(90));
}

// The text of ${...} has one place in the line, which must not hide its second path.
TEST(WorkspaceTest, EveryPathInAnExpansionIsJudged) {
    Dirs d;
    Workspace ws({d.work.string()});
    const std::string in = d.work.generic_string() + "/a", out = d.other.generic_string() + "/b";
    EXPECT_EQ(ws.judgeCommand("cat ${A:=" + in + "} ${B:=" + in + "}", true, d.work.string()).refusal, "");
    EXPECT_NE(ws.judgeCommand("cat ${A:=" + in + "} ${B:=" + out + "}", true, d.work.string()).refusal, "");
}

// ---- GAIA_ALLOWED_PATHS narrows every root, and approvals can't widen it ----

namespace {

// Sets GAIA_ALLOWED_PATHS for one test and restores the earlier value.
struct AllowedPathsEnv {
    bool had = false;
#ifdef _WIN32
    std::wstring before;
    explicit AllowedPathsEnv(const std::wstring& value) {
        if (const wchar_t* v = _wgetenv(L"GAIA_ALLOWED_PATHS")) { had = true; before = v; }
        _wputenv_s(L"GAIA_ALLOWED_PATHS", value.c_str());
    }
    ~AllowedPathsEnv() { _wputenv_s(L"GAIA_ALLOWED_PATHS", had ? before.c_str() : L""); }
#else
    std::string before;
    explicit AllowedPathsEnv(const std::string& value) {
        if (const char* v = std::getenv("GAIA_ALLOWED_PATHS")) { had = true; before = v; }
        setenv("GAIA_ALLOWED_PATHS", value.c_str(), 1);
    }
    ~AllowedPathsEnv() {
        if (had) setenv("GAIA_ALLOWED_PATHS", before.c_str(), 1);
        else unsetenv("GAIA_ALLOWED_PATHS");
    }
#endif
};

#ifdef _WIN32
// _wputenv_s with "" removes the variable, so an empty value can't be tested there.
constexpr bool kCanSetEmpty = false;
std::wstring envValue(std::initializer_list<fs::path> paths) {
    std::wstring out;
    for (const auto& p : paths) out += (out.empty() ? L"" : L";") + p.wstring();
    return out;
}
std::wstring raw(const std::string& s) { return fs::u8path(s).wstring(); }
#else
constexpr bool kCanSetEmpty = true;
std::string envValue(std::initializer_list<fs::path> paths) {
    std::string out;
    for (const auto& p : paths) out += (out.empty() ? "" : ":") + p.string();
    return out;
}
std::string raw(const std::string& s) { return s; }
#endif

std::string u8(const fs::path& p) { return p.u8string(); }

}  // namespace

TEST(AllowedPathsTest, ReadOnlyRootsAreHeldToTheSettingToo) {
    Dirs d;
    AllowedPathsEnv env(envValue({d.work}));
    auto ws = std::make_shared<Workspace>(std::vector<std::string>{u8(d.work)});
    ws->setReadOnlyRoots([&d] { return std::vector<std::string>{u8(d.other)}; });
    EXPECT_FALSE(ws->forReading()->checkPath(u8(d.other / "SKILL.md")).empty());
    EXPECT_EQ(ws->forReading()->checkPath(u8(d.work / "a.txt")), "");
}

TEST(AllowedPathsTest, UnsetLeavesTheRootsAlone) {
    Dirs d;
    ASSERT_FALSE(envAllowedPaths().has_value());
    Workspace ws({u8(d.work)});
    EXPECT_TRUE(ws.contains(u8(d.work / "a.txt")));
}

TEST(AllowedPathsTest, KeepsOnlyThePartOfARootInsideTheSetting) {
    Dirs d;
    AllowedPathsEnv env(envValue({d.work / "sub"}));
    Workspace ws({u8(d.work)});
    EXPECT_TRUE(ws.contains(u8(d.work / "sub" / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.work / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.other / "a.txt")));
    EXPECT_NE(ws.checkPath(u8(d.work / "a.txt")).find("GAIA_ALLOWED_PATHS"), std::string::npos);
    const std::string scratch = stableScratchDir(u8(d.work));
    if (!scratch.empty()) {
        ws.addRoot(scratch);
        EXPECT_FALSE(ws.contains(u8(fs::u8path(scratch) / "x.txt")));
        EXPECT_NE(ws.checkPath(u8(fs::u8path(scratch) / "x.txt")).find("GAIA_ALLOWED_PATHS"), std::string::npos);
        std::error_code ec;
        fs::remove_all(fs::u8path(scratch), ec);
    }
}

TEST(AllowedPathsTest, AChatLeftWithNoFolderIsRefusedPlainly) {
    Dirs d;
    AllowedPathsEnv env(envValue({d.other}));
    Workspace ws({u8(d.work)});
    ASSERT_TRUE(ws.roots().empty());
    const std::string why = ws.noFolderRefusal();
    EXPECT_NE(why.find("no folder is open to GAIA"), std::string::npos) << why;
    EXPECT_NE(why.find("GAIA_ALLOWED_PATHS limits GAIA to"), std::string::npos) << why;
    EXPECT_EQ(ws.checkPath(u8(d.work / "a.txt")).find("()"), std::string::npos) << "an empty list reads as a bug";
    for (const std::string& cwd : {std::string(), u8(d.work), u8(d.other)}) {
        EXPECT_FALSE(staysInside(ws, "ls", cwd)) << "'" << cwd << "'";
        EXPECT_FALSE(staysInside(ws, "pwd", cwd)) << "'" << cwd << "'";
    }
    EXPECT_EQ(Workspace({u8(d.other)}).noFolderRefusal(), "");
}

TEST(AllowedPathsTest, AWiderSettingNarrowsNothingAndGrantsNothing) {
    Dirs d;
    AllowedPathsEnv env(envValue({d.base}));
    Workspace ws({u8(d.work)});
    EXPECT_TRUE(ws.contains(u8(d.work / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.other / "a.txt")));
    // Inside the setting but outside the roots: the user may still be asked.
    EXPECT_FALSE(ws.judgePath(u8(d.other / "a.txt")).askPath.empty());
}

TEST(AllowedPathsTest, ADisjointSettingLeavesNoFolderAndAsksAboutNone) {
    Dirs d;
    AllowedPathsEnv env(envValue({d.other}));
    Workspace ws({u8(d.work)});
    EXPECT_FALSE(ws.contains(u8(d.work / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.other / "a.txt"))) << "the setting must not grant what the roots did not";
    EXPECT_TRUE(ws.judgePath(u8(d.work / "a.txt")).askPath.empty()) << "no approval could let it through";
}

TEST(AllowedPathsTest, TheDefaultWorkingFolderIsNarrowedToo) {
    Dirs d;
    InFolder in(d.work);
    AllowedPathsEnv env(envValue({d.work / "sub"}));
    Workspace ws(std::vector<std::string>{});
    EXPECT_TRUE(ws.contains("sub/a.txt"));
    EXPECT_FALSE(ws.contains("a.txt"));
}

TEST(AllowedPathsTest, AnApprovedFolderIsCutToTheSetting) {
    Dirs d;
    AllowedPathsEnv env(envValue({d.work / "sub"}));
    Workspace ws({u8(d.work / "sub")});
    ws.addRoot(u8(d.other));
    EXPECT_FALSE(ws.contains(u8(d.other / "a.txt")));
    ws.addRoot(u8(d.base));  // wider than the setting: only the setting's part is added
    EXPECT_FALSE(ws.contains(u8(d.work / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.other / "a.txt")));
    EXPECT_TRUE(ws.contains(u8(d.work / "sub" / "a.txt")));
}

TEST(AllowedPathsTest, ASiblingThatSharesAPrefixIsOutside) {
    Dirs d;
    fs::create_directories(d.base / "workx");
    AllowedPathsEnv env(envValue({d.work}));
    Workspace ws({u8(d.base)});
    EXPECT_TRUE(ws.contains(u8(d.work / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.base / "workx" / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.base / "a.txt")));
}

TEST(AllowedPathsTest, DotDotAndTrailingSlashesInAnEntryResolve) {
    Dirs d;
    AllowedPathsEnv env(envValue({d.work / ".." / "other" / ""}));
    Workspace ws({u8(d.base)});
    EXPECT_TRUE(ws.contains(u8(d.other / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.work / "a.txt")));
}

#ifdef _WIN32
TEST(AllowedPathsTest, CaseAndSeparatorsDoNotMatterOnWindows) {
    Dirs d;
    std::wstring upper = (d.work / "sub").wstring();
    for (auto& c : upper) c = static_cast<wchar_t>(towupper(c));
    for (auto& c : upper) if (c == L'\\') c = L'/';
    AllowedPathsEnv env(upper);
    Workspace ws({u8(d.work)});
    EXPECT_TRUE(ws.contains(u8(d.work / "sub" / "a.txt")));
    EXPECT_FALSE(ws.contains(u8(d.work / "a.txt")));
}
#endif

TEST(AllowedPathsTest, AMalformedSettingStopsTheWorkspace) {
    Dirs d;
    const std::string sep =
#ifdef _WIN32
        ";";
#else
        ":";
#endif
    const std::string w = u8(d.work);
    std::vector<std::string> bad = {
        "relative/folder", w + sep + "relative", w + sep + sep + w, w + sep, sep + w, "   ",
        u8(d.base / "missing"), w + sep + u8(d.base / "missing"),
    };
    if (kCanSetEmpty) bad.push_back("");
    for (const auto& value : bad) {
        AllowedPathsEnv env(raw(value));
        EXPECT_THROW(envAllowedPaths(), std::invalid_argument) << "'" << value << "'";
        EXPECT_THROW((void)Workspace(std::vector<std::string>{w}), std::invalid_argument) << "'" << value << "'";
    }
}

// A command nested deeper than anyone writes is asked about, whatever it is nested with.
TEST(WorkspaceTest, ADeeplyNestedCommandIsAskedAbout) {
    Dirs d;
    const std::string ws = d.work.u8string();
    const Workspace workspace({ws});
    const auto repeated = [](const std::string& s, size_t times) {
        std::string out;
        for (size_t i = 0; i < times; ++i) out += s;
        return out;
    };
    for (const std::string& asked : {repeated("{ ", 20000) + "pwd", repeated("! ", 20000) + "pwd",
                                     repeated("time ", 12000) + "pwd", repeated("env ", 15000) + "pwd",
                                     "touch " + repeated("{a,b}", 10000), "touch " + repeated("{a,", 15000) + repeated("}", 15000),
                                     repeated("pwd | ( ", 7000) + "pwd",
                                     "echo " + repeated("$(", 20000) + repeated(")", 20000)}) {
        EXPECT_FALSE(judgeShellCommand(asked, ws, {}, &workspace).inside()) << asked.substr(0, 20);
    }
    // To the shell these are a word of plain braces and one command in many groups.
    for (const std::string& plain : {"echo " + repeated("{", 60000), "echo " + repeated("{", 30000) + repeated("}", 30000),
                                     repeated("( ", 10000) + "pwd" + repeated(" )", 10000)}) {
        EXPECT_TRUE(judgeShellCommand(plain, ws, {}, &workspace).inside()) << plain.substr(0, 20);
    }
    for (const char* ordinary : {"( ( ( pwd ) ) )", "{ { pwd; }; }", "echo {a,b}{c,d}", "echo {x} {", "echo {{a,b},c}"}) {
        EXPECT_TRUE(judgeShellCommand(ordinary, ws, {}, &workspace).inside()) << ordinary;
    }
}

TEST(WorkspaceTest, BraceListsNameEveryFileTheShellWould) {
    Dirs d;
    const std::string ws = d.work.u8string();
    const Workspace workspace({ws});
    const auto touched = [&](const std::string& command) {
        std::vector<std::string> names;
        for (const auto& w : judgeShellCommand(command, ws, {}, &workspace).changed) {
            names.push_back(fs::u8path(w).filename().u8string());
        }
        return names;
    };
    using Names = std::vector<std::string>;
    EXPECT_EQ(touched("touch {a,b}{c,d}"), (Names{"ac", "ad", "bc", "bd"}));
    EXPECT_EQ(touched("touch {{a,b},c}x"), (Names{"ax", "bx", "cx"}));
    EXPECT_EQ(touched("touch {x}{a,b}"), (Names{"{x}a", "{x}b"}));
    EXPECT_EQ(touched("touch {q{a,b}"), (Names{"{qa", "{qb"}));
    EXPECT_EQ(touched("touch p{a,{b}"), (Names{"p{a,{b}"}));
}

// The folder check and the file tool must read every spelling of ~ as the same place.
TEST(WorkspaceTest, AHomePathIsJudgedWhereTheFileToolOpensIt) {
    Dirs d;
    const testsupport::ScopedHome home;
    InFolder in(d.work);
    auto ws = std::make_shared<Workspace>(std::vector<std::string>{d.work.u8string()});
    const ToolInfo write = Workspace::confine(FileIOTools::fileWrite(), ws, {"path"});
    for (const std::string path : {"~/a.txt", "~\\b.txt", "~//c.txt", "~/../d.txt", "~"}) {
        const json r = write.callback({{"path", path}, {"content", "x"}});
        const bool wrote = !r.contains("error");
        EXPECT_TRUE(fs::is_empty(home.path())) << path << ": " << r.dump();
        EXPECT_FALSE(fs::exists(home.path().parent_path() / "d.txt")) << path;
        if (wrote) EXPECT_TRUE(ws->contains(r.value("path", ""))) << path << ": " << r.dump();
    }
    ws->addRoot(home.str());
    const json r = write.callback({{"path", "~//c.txt"}, {"content", "x"}});
    EXPECT_FALSE(r.contains("error")) << r.dump();
    EXPECT_TRUE(fs::exists(home.path() / "c.txt"));
}
