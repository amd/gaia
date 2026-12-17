// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Reads that run without an approval card: index_document keeps to the files file_read may
// open, and on Windows a shell read of a path Git Bash serves itself asks first.

#include <gtest/gtest.h>

#include <cctype>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <memory>
#include <random>
#include <string>
#include <vector>

#include <gaia/document_index.h>
#include <gaia/file_tools.h>
#include <gaia/security.h>
#include <gaia/shell_guard.h>
#include <gaia/tool_registry.h>
#include <gaia/workspace.h>
#include "support/env.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

fs::path freshDir(const std::string& tag) {
    static std::mt19937 rng{std::random_device{}()};
    const fs::path dir = fs::temp_directory_path() / ("gaia_readguard_" + tag + "_" + std::to_string(rng()));
    fs::remove_all(dir);
    fs::create_directories(dir);
    return fs::canonical(dir);
}

void put(const fs::path& p, const std::string& text) {
    fs::create_directories(p.parent_path());
    std::ofstream(p, std::ios::binary) << text;
}

// The gate gaiacpp runs a shell command through before it skips the approval card, with a clean
// shell environment. True means the command would run without asking.
bool runsWithoutAsking(const std::string& command, const std::string& cwd, const Workspace& ws, bool posix = true) {
    std::string padded = " " + command + " ";
    if (!isReadOnlyShellCommand(padded, posix)) return false;
    if (posix && !judgeShellCommand(command, cwd, {}, &ws).inside()) return false;
    for (const char* q : {" 2>/dev/null ", " >/dev/null ", " 2>nul ", " >nul ", " 2>&1 "}) {
        for (size_t at; (at = padded.find(q)) != std::string::npos;) padded.replace(at, std::strlen(q), " ");
    }
    std::vector<std::vector<std::string>> segments;
    if (!splitShellCommand(padded, posix, segments)) return false;
    return ws.readsStayInside(segments, cwd, posix);
}

fs::path project(const std::string& tag) {
    const fs::path dir = freshDir(tag);
    put(dir / "notes.txt", "hello\n");
    put(dir / "src" / "main.cpp", "int main() {}\n");
    put(dir / "docs" / "readme.md", "readme\n");
    return dir;
}

}  // namespace

TEST(ReadGuards, IndexDocumentRefusesACredentialFile) {
    const fs::path dir = freshDir("docs");
    put(dir / ".env", "DB_PASSWORD=hunter2-secret\n");
    put(dir / "notes.txt", "ordinary text about revenue\n");
    auto ws = std::make_shared<Workspace>(std::vector<std::string>{dir.u8string()});
    ToolRegistry reg;
    reg.registerTool(Workspace::confine(FileIOTools::fileRead(), ws, {"path"}));
    DocumentIndex docs;
    docs.registerTools(reg, [ws](const std::string& p) { return ws->checkPath(p); });

    const std::string env = (dir / ".env").u8string();
    const json read = reg.executeTool("file_read", {{"path", env}});
    ASSERT_TRUE(read.contains("error")) << read.dump();
    EXPECT_NE(read["error"].get<std::string>().find("credentials"), std::string::npos);

    const json indexed = reg.executeTool("index_document", {{"path", env}});
    EXPECT_EQ(indexed.value("status", ""), "error") << indexed.dump();
    EXPECT_NE(indexed.value("error", "").find("credentials"), std::string::npos) << indexed.dump();
    EXPECT_TRUE(docs.files().empty());

    const json out = reg.executeTool("query_documents", {{"query", "DB_PASSWORD"}});
    EXPECT_EQ(out.dump().find("hunter2-secret"), std::string::npos) << out.dump();

    // An ordinary file beside it is still indexed and found.
    const json notes = reg.executeTool("index_document", {{"path", (dir / "notes.txt").u8string()}});
    EXPECT_EQ(notes.value("status", ""), "success") << notes.dump();
    const json found = reg.executeTool("query_documents", {{"query", "revenue"}});
    EXPECT_NE(found.dump().find("ordinary text"), std::string::npos) << found.dump();
    fs::remove_all(dir);
}

// Every credential file name, with or without a workspace check, by any spelling of its path.
TEST(ReadGuards, IndexDocumentRefusesEachCredentialFileName) {
    const fs::path dir = freshDir("docs_names");
    put(dir / "notes.txt", "ordinary text about a token budget\n");
    DocumentIndex docs;
    ToolRegistry reg;
    docs.registerTools(reg);

    for (const char* name : {".env", ".env.local", "credentials.json", "secrets.json", "service_account.json",
                             "id_rsa", "server.key", "deploy.pem", ".npmrc", ".netrc", "SERVER2.KEY"}) {
        put(dir / "keys" / name, "token tok-hunter2-secret\n");
        for (const std::string& path : {(dir / "keys" / name).u8string(), (dir / "keys" / "." / name).u8string(),
                                        (dir / "src" / ".." / "keys" / name).u8string()}) {
            const json indexed = reg.executeTool("index_document", {{"path", path}});
            EXPECT_EQ(indexed.value("status", ""), "error") << indexed.dump();
            EXPECT_NE(indexed.value("error", "").find("credentials"), std::string::npos) << indexed.dump();
        }
    }
    EXPECT_TRUE(docs.files().empty());
    // A folder is indexed without them.
    const json indexed = reg.executeTool("index_document", {{"path", dir.u8string()}});
    EXPECT_EQ(indexed.value("status", ""), "success") << indexed.dump();
    ASSERT_EQ(indexed["indexed"].size(), 1u) << indexed.dump();
    const json out = reg.executeTool("query_documents", {{"query", "token"}});
    EXPECT_EQ(out.value("status", ""), "success") << out.dump();
    EXPECT_EQ(out.dump().find("tok-hunter2-secret"), std::string::npos) << out.dump();
    fs::remove_all(dir);
}

#ifndef _WIN32
TEST(ReadGuards, IndexDocumentRefusesALinkToACredentialFile) {
    const fs::path dir = freshDir("docs_link");
    put(dir / ".env", "DB_PASSWORD=hunter2-secret\n");
    fs::create_symlink(dir / ".env", dir / "settings.txt");
    DocumentIndex docs;
    ToolRegistry reg;
    docs.registerTools(reg);

    const json indexed = reg.executeTool("index_document", {{"path", (dir / "settings.txt").u8string()}});
    EXPECT_EQ(indexed.value("status", ""), "error") << indexed.dump();
    EXPECT_NE(indexed.value("error", "").find("credentials"), std::string::npos) << indexed.dump();
    EXPECT_TRUE(docs.files().empty());
    fs::remove_all(dir);
}
#endif

TEST(ReadGuards, OrdinaryReadsStillRunWithoutAsking) {
    const fs::path dir = project("ordinary");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();

    const std::vector<std::string> commands = {
        "cat notes.txt", "cat ./notes.txt", "head -5 notes.txt", "tail -n 3 notes.txt", "cat *.txt", "cat n*",
        "cat notes.tx?", "head -1 *.txt", "wc -l *", "wc -c notes.txt", "ls", "ls -la", "ls *", "ls src", "ls -R",
        "find . -name '*.cpp'", "grep -n hello notes.txt", "grep hello *.txt", "grep -rn main src",
        "grep -r main src docs", "grep -rn --include=*.cpp main .", "grep -ri readme docs",
        "grep -A 2 hello notes.txt", "grep -e hello notes.txt", "grep -c hello notes.txt", "grep '/api/v1' notes.txt",
        "grep -rn '/api/v1' .", "grep -i -m 3 /api/v1 notes.txt", "grep --color=auto /api/v1 notes.txt",
        "cat src/main.cpp", "cat src/*", "cat docs/readme.md", "head -1 src/* docs/*", "cat notes.txt | head -2",
        "ls | grep notes", "grep -c hello notes.txt 2>/dev/null", "echo hello", "echo /api/v1", "pwd",
        "stat notes.txt", "du -sh .", "basename /zz-app/x.py", "dirname /zz-app/x.py", "cat notes.txt && ls src",
        "cd src; cat main.cpp", "grep -rn main . | head -5",
    };
    for (const std::string& cmd : commands) {
        EXPECT_TRUE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }
    fs::remove_all(dir);
}

#ifdef _WIN32
// The command check refuses these outright, so the check that skips the card must not pass them.
TEST(ReadGuards, AGitBashDevicePathAsksLikeTheCommandCheckRefusesIt) {
    const fs::path dir = project("device");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();

    EXPECT_TRUE(runsWithoutAsking("cat notes.txt", cwd, ws));
    EXPECT_TRUE(ws.judgeCommand("cat notes.txt", true, cwd).refusal.empty());

    for (const char* cmd : {"cat /proc/self/environ", "cat /proc/registry/HKEY_CURRENT_USER/Environment/TEMP",
                            "cat /dev/clipboard"}) {
        ASSERT_FALSE(ws.judgeCommand(cmd, true, cwd).refusal.empty()) << cmd;
        EXPECT_FALSE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }
    fs::remove_all(dir);
}

// Git Bash reads /proc and /dev from the registry and the clipboard, and /etc, /tmp and /usr from
// its own folders, wherever the chat's folder is.
TEST(ReadGuards, EverySpellingOfAGitBashPathAsks) {
    const fs::path dir = project("spellings");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();

    const std::vector<std::string> commands = {
        // Devices, by each program that reads.
        "cat /proc/self/environ", "cat /proc/registry/HKEY_CURRENT_USER/Environment/TEMP", "cat /dev/clipboard",
        "head -1 /proc/self/environ", "tail /proc/self/cmdline", "grep PATH /proc/self/environ",
        "grep -r x /proc/registry", "ls /proc/registry", "stat /dev/clipboard", "wc -c /proc/self/environ",
        "find /proc/registry -name x", "du /proc", "cat /dev/conin", "cat /dev/sda", "cat /dev/stdin", "cat /dev/fd/3",
        // Quotes, case, doubled slashes and wildcards.
        "cat '/proc/self/environ'", "cat \"/dev/clipboard\"", "cat /PROC/self/environ", "cat /Dev/Clipboard",
        "cat /proc//self/environ", "cat //proc/self/environ", "cat /proc/self/../self/environ",
        "cat /proc/*/environ", "cat /proc/self/envir?n", "cat /proc/self/[e]nviron", "cat /pro?/self/environ",
        "cat /dev/clipboar?", "cat /dev/*", "cat /cygdrive/proc/self/environ",
        // Beside an ordinary read, and in a chain or a pipe.
        "cat notes.txt /dev/clipboard", "cat /proc/self/environ notes.txt", "cat notes.txt; cat /proc/self/environ",
        "cat notes.txt && cat /dev/clipboard", "cat notes.txt || cat /dev/clipboard",
        "cat notes.txt | cat /proc/self/environ", "ls | head /proc/self/environ",
        "cat /proc/self/environ 2>/dev/null", "cat /proc/self/environ 2>&1", "cd /proc/self; cat environ",
        "cd /proc && cat self/environ", "cd /dev; cat clipboard",
        // Words the shell fills in or runs.
        "cat $(echo /proc/self/environ)", "cat `echo /dev/clipboard`", "cat ${P}/self/environ",
        "cat $PROCDIR/environ", "cat /proc/sel\\f/environ", "cat < /proc/self/environ",
        "cat {/proc/self/environ,notes.txt}", "(cat /proc/self/environ)", "cat /proc/self/environ &",
        "find . -name notes.txt -exec cat /proc/self/environ ;", "cat ~/../../proc/self/environ",
        // Git Bash's own folders.
        "cat /etc/hosts", "cat /tmp/x.txt", "head -1 /etc/profile", "cat /usr/share/x", "ls /etc", "ls /tmp",
        "cat /mingw64/etc/gitconfig", "cat /etc/host?", "grep x /etc/hosts", "grep -r x /etc", "grep -r x /tmp",
        // What grep opens rather than searches for.
        "grep -e x /etc/hosts", "grep --regexp=x /tmp/a", "grep --reg=x /tmp/a", "grep -f /etc/hosts notes.txt",
        "grep --file=/tmp/p notes.txt", "grep --file /tmp/p notes.txt", "grep /etc/* notes.txt",
        "grep -m 1 x /etc/hosts", "grep -A 1 x /etc/hosts", "grep -- x /etc/hosts",
        "grep -i /tmp/[a-z]* notes.txt",
    };
    ASSERT_GE(commands.size(), 40u);
    for (const std::string& cmd : commands) {
        EXPECT_FALSE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }
    // cmd.exe has no such paths; there a leading slash is a switch, and a path with one is unchecked.
    for (const char* cmd : {"type /proc/self/environ", "type /dev/clipboard", "type \\proc\\self\\environ",
                            "dir /etc/hosts"}) {
        EXPECT_FALSE(runsWithoutAsking(cmd, cwd, ws, false)) << cmd;
    }
    for (const char* cmd : {"type notes.txt", "type src\\main.cpp", "dir", "dir src", "echo hello", "cd src"}) {
        EXPECT_TRUE(runsWithoutAsking(cmd, cwd, ws, false)) << cmd;
    }
    fs::remove_all(dir);
}

// Random spellings of a device path never skip the card; random names inside the folder still do.
TEST(ReadGuards, FuzzedGitBashPathsAsk) {
    const fs::path dir = project("fuzz");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();

    std::mt19937 rng(20261203);
    const auto pick = [&rng](const std::vector<std::string>& from) { return from[rng() % from.size()]; };
    const std::vector<std::string> programs = {"cat", "head -2", "tail -n 1", "grep -n x", "grep -rn x", "ls", "stat",
                                               "wc -l", "find", "du"};
    const std::vector<std::string> tops = {"proc", "dev", "etc", "tmp", "usr", "var", "bin", "mingw64", "home"};
    const std::vector<std::string> parts = {"self", "environ", "registry", "clipboard", "hosts", "x", "sda", "1",
                                            "HKEY_CURRENT_USER", "cmdline", "passwd.txt", "a b"};
    const std::vector<std::string> inside = {"notes.txt", "src/main.cpp", "docs/readme.md", "./notes.txt", "src",
                                             "docs", "."};
    for (int round = 0; round < 2000; ++round) {
        std::string path = "/";
        std::string top = pick(tops);
        if (rng() % 5 == 0) top[0] = static_cast<char>(std::toupper(static_cast<unsigned char>(top[0])));
        if (rng() % 6 == 0) top[rng() % top.size()] = '?';
        path += top;
        for (size_t depth = rng() % 4; depth > 0; --depth) {
            path += rng() % 9 == 0 ? "//" : "/";
            std::string part = pick(parts);
            if (rng() % 7 == 0) part = "*";
            if (rng() % 7 == 0) part[rng() % part.size()] = '?';
            path += part;
        }
        const bool spaced = path.find(' ') != std::string::npos;
        const char quote = spaced || rng() % 4 == 0 ? (rng() % 2 ? '\'' : '"') : '\0';
        const std::string word = quote ? quote + path + quote : path;
        std::string command = pick(programs) + " ";
        command += rng() % 3 == 0 ? pick(inside) + " " + word : word;
        if (rng() % 5 == 0) command = "cat notes.txt; " + command;
        if (rng() % 5 == 0) command += " | head -3";
        ASSERT_FALSE(runsWithoutAsking(command, cwd, ws)) << command;

        const std::string plain = pick({"cat", "head -2", "tail -n 1", "grep -n x", "ls", "stat", "wc -l"}) + " " +
                                  pick(inside) + (rng() % 3 == 0 ? " " + pick(inside) : "");
        ASSERT_TRUE(runsWithoutAsking(plain, cwd, ws)) << plain;
    }
    fs::remove_all(dir);
}

// GNU grep reorders its options: with -e or -f anywhere, the first plain word is a file, not the pattern.
TEST(ReadGuards, AGitBashPathBeforeALaterPatternOptionAsks) {
    const fs::path dir = project("permuted");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();

    for (const char* cmd : {"grep /etc/hosts -e x", "grep /tmp/x.txt -e x", "grep /etc/profile -f notes.txt",
                            "grep -n /etc/hosts -e x", "grep /tmp/a -i -e x", "grep /etc/hosts --regexp=x",
                            "grep /etc/hosts -ex", "grep /etc/hosts --file=notes.txt", "grep /etc/hosts -ie x",
                            "grep x /etc/hosts -e y", "grep x -- /etc/hosts"}) {
        EXPECT_FALSE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }
    for (const char* cmd : {"grep -e x notes.txt", "grep --regexp=x notes.txt", "grep -ex notes.txt",
                            "grep -- /api/v1 notes.txt", "grep /api/v1 notes.txt -n"}) {
        EXPECT_TRUE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }
    fs::remove_all(dir);
}

// Windows sets no HOME, and Git Bash then works `~` out itself. The check reads it the same way.
TEST(ReadGuards, TheHomeFolderIsKnownWhenHomeIsNotSet) {
    const fs::path home = freshDir("userhome");
    const fs::path work = home / "work";
    put(work / "a" / "b" / "note.txt", "x\n");
    put(home / "private.txt", "x\n");
    testsupport::EnvGuard homeVar{"HOME"}, drive{"HOMEDRIVE"}, path{"HOMEPATH"}, profile{"USERPROFILE"};
    homeVar.clear();
    drive.clear();
    path.clear();
    profile.set(home.u8string());
    const Workspace ws(std::vector<std::string>{work.u8string()});
    const std::string cwd = work.u8string();

    for (const char* cmd : {"cd ~/work/a/b && ls -la", "ls -la ~/work/a/b", "cat ~/work/a/b/note.txt"}) {
        EXPECT_TRUE(runsWithoutAsking(cmd, cwd, ws)) << cmd << ": " << judgeShellCommand(cmd, cwd, {}, &ws).opaque;
    }
    for (const char* cmd : {"cat ~/private.txt", "ls ~", "cd ~ && cat private.txt", "cat \"$HOME/private.txt\""}) {
        EXPECT_FALSE(judgeShellCommand(cmd, cwd, {}, &ws).outsideWord.empty()) << cmd;
        EXPECT_FALSE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }

    // With no home folder to be found, nothing is assumed.
    profile.set((home / "missing").u8string());
    EXPECT_FALSE(judgeShellCommand("ls ~/work", cwd, {}, &ws).opaque.empty());
    fs::remove_all(home);
}
#endif

namespace {

// Runs `command` through the command check alone, in `cwd`.
ShellJudgement judged(const std::string& command, const std::string& cwd, const Workspace& ws) {
    return judgeShellCommand(command, cwd, {}, &ws);
}

}  // namespace

// GNU tools take any start of a long option, so each spelling is judged as the option it means.
TEST(ReadGuards, AShortenedLongOptionIsReadAsTheWholeOne) {
    const fs::path dir = project("shortened");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();
    for (const std::string& cmd : std::vector<std::string>{
             "sort --outp=sorted.txt notes.txt", "sort --outp sorted.txt notes.txt",
             "sort --compress-p=cat notes.txt", "sort --files0-f=notes.txt", "wc --files0=notes.txt",
             "wc --file=notes.txt", "du --files0=notes.txt", "diff --from=notes.txt notes.txt",
             "sort --compress=cat notes.txt"}) {
        EXPECT_FALSE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }
    for (const std::string& cmd : std::vector<std::string>{
             "wc --files0=notes.txt", "wc --file=notes.txt", "du --files0=notes.txt", "sort --files0=notes.txt",
             "sort --compress=cat notes.txt", "diff --to-f=notes.txt notes.txt", "diff --to=notes.txt notes.txt",
             "split --filt=cat notes.txt", "env --chdi=src ls", "env --spl='ls src'", "env '-Sls src'", "env -Csrc ls",
             "env -iC src ls", "sudo --chdi=src ls", "sudo --login ls", "awk --source='BEGIN{print 1}'",
             "gawk --sourc='BEGIN{print 1}'", "awk --exec=prog.awk", "awk --dump-variables=out.txt 1 notes.txt",
             "awk -dout.txt 1 notes.txt", "awk -fprog.awk notes.txt", "awk -bf prog.awk notes.txt",
             "sed --fil=prog.sed notes.txt", "sed -fprog.sed notes.txt", "sed --expr='1e ls' notes.txt",
             "sed '-e1e ls' notes.txt", "sed -n --expressio '1e ls' notes.txt", "sed -l 9 '1e ls' notes.txt",
             "tar -tf a.tar --to-com=cat", "tar -cf a.tar --info-script=run.sh src", "tar -cf a.tar --checkpoint-act=exec=ls src",
             "tar -cf a.tar --use-comp=cat src", "tar --extr --file=a.tar && cat notes.txt", "git branch --edit-desc",
             "git rev-list --show-sig HEAD", "git rev-list --pat HEAD", "zip --names-stdin a.zip",
             "xz --files=notes.txt"}) {
        EXPECT_FALSE(judged(cmd, cwd, ws).inside()) << cmd;
    }
    fs::remove_all(dir);
}

TEST(ReadGuards, AShortenedLongOptionStillHasItsFileChecked) {
    const fs::path dir = project("shortfile");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();
#ifdef _WIN32
    const std::string elsewhere = "C:/Users/zz-app/y";
#else
    const std::string elsewhere = "/home/zz-app/y";
#endif
    for (std::string cmd : std::vector<std::string>{
             "sort --outp=@ notes.txt", "sort --outp @ notes.txt",
             "xargs --arg-file=@ echo", "xargs --arg-f @ echo", "xargs -a@ echo",
             "xargs --replace cat @", "env --unse HOME cat @",
             "timeout --sig KILL 5 cat @", "sed --expr=p @"}) {
        cmd.replace(cmd.find('@'), 1, elsewhere);
        EXPECT_FALSE(judged(cmd, cwd, ws).outsideWord.empty()) << cmd;
    }
    EXPECT_FALSE(runsWithoutAsking("grep --reg=hello " + elsewhere, cwd, ws));
    EXPECT_FALSE(runsWithoutAsking("grep -r --reg=hello " + elsewhere, cwd, ws));
    fs::remove_all(dir);
}

TEST(ReadGuards, OrdinaryLongOptionsStillRunWithoutAsking) {
    const fs::path dir = project("longoptions");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();
    for (const std::string& cmd : std::vector<std::string>{
             "grep -r --include=*.cpp main .", "grep -r --exclude=*.md main .", "grep -rn --exclude-dir=docs main .",
             "grep --files-with-matches hello notes.txt", "grep --regexp=hello notes.txt", "grep --ignore-case hello notes.txt",
             "grep --line-number --max-count=2 hello notes.txt", "ls --color=never", "ls --file-type", "ls --all src",
             "du --dereference-args src", "du --summarize --human-readable .", "du --exclude=*.md .", "wc --lines notes.txt", "head --lines=3 notes.txt",
             "cat --number notes.txt", "tail --lines=2 notes.txt"}) {
        EXPECT_TRUE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }
    for (const std::string& cmd : std::vector<std::string>{
             "git rev-parse --short HEAD", "git rev-parse --short=7 HEAD", "git rev-list --count HEAD", "git branch --list",
             "tar --create --file=a.tar --exclude=docs src", "tar --list --file=a.tar", "sort --output=sorted.txt notes.txt",
             "sort --reverse notes.txt", "sort --unique --field-separator=, notes.txt", "stat --format=%s notes.txt",
             "sed --quiet --expression=1p notes.txt", "sed -ne 1p notes.txt", "sed --in-place=.bak s/a/b/ notes.txt",
             "awk --field-separator=, '{print $2}' notes.txt", "awk -F: '{print $1}' notes.txt", "awk -vx=1 '{print x}' notes.txt",
             "gawk --csv '{print $2}' notes.txt", "touch --reference=notes.txt new.txt", "env -i ls src", "env -u HOME ls src",
             "timeout --signal=KILL 5 ls src", "cp --recursive src copy", "diff --unified=3 notes.txt docs/readme.md",
             "rg --files src"}) {
        const ShellJudgement j = judged(cmd, cwd, ws);
        EXPECT_TRUE(j.inside()) << cmd << ": outside '" << j.outsideWord << "', opaque '" << j.opaque << "'";
    }
    fs::remove_all(dir);
}

#ifndef _WIN32
TEST(ReadGuards, ASearchToldToFollowLinksUnderAnySpellingAsks) {
    const fs::path dir = project("followed");
    const fs::path outside = freshDir("followedoutside");
    put(outside / "other.txt", "hello\n");
    fs::create_directory_symlink(outside, dir / "src" / "away");
    const Workspace ws(std::vector<std::string>{dir.u8string()});
    const std::string cwd = dir.u8string();
    for (const char* cmd : {"grep -R hello .", "grep --dereference-recursive hello .", "grep --dereference-rec hello .",
                            "grep --deref hello src", "du --deref src", "ls -R --deref src"}) {
        EXPECT_FALSE(runsWithoutAsking(cmd, cwd, ws)) << cmd;
    }
    EXPECT_TRUE(runsWithoutAsking("grep -r hello .", cwd, ws));
    fs::remove_all(dir);
    fs::remove_all(outside);
}
#endif
