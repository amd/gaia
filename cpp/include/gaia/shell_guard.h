// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// What a shell command will touch, worked out before it runs.
//
// The command line is parsed the way bash reads it (quotes, variables, globs,
// redirections, `cd`, wrappers such as env, xargs, find -exec and sh -c), and
// every file it names is resolved against the folder it will run in. The answer
// has three parts, because a check that runs before the command can promise
// only so much:
//
//   outside  a place the command names lies outside the allowed folders
//   opaque   the command runs code or takes its words from somewhere this check
//            cannot read (an interpreter, eval, a program it has no rule for),
//            so nothing about where it reads or writes is known
//   network  a program that reaches another computer
//
// This is a check of the command's text, not a sandbox: an opaque command that
// is approved can reach anything the user can.

#pragma once

#include <cstddef>
#include <functional>
#include <map>
#include <string>
#include <vector>

#include "gaia/export.h"

namespace gaia {

class Workspace;

/// What a command changes by name, for saving copies before it runs.
struct ShellWrites {
    /// Files and folders written, made, moved or deleted, wildcards expanded.
    std::vector<std::string> paths;
    /// What mkdir and touch name. A folder already there is left as it is.
    std::vector<std::string> made;
    /// For cp and mv: the destination, and the names that land in it when it is a folder.
    std::vector<std::pair<std::string, std::vector<std::string>>> into;
    /// Nothing else on the line can change a file.
    bool complete = true;
};

/// One command of a line, as written.
struct ShellPart {
    std::vector<std::string> words;  // quotes removed; a variable reads as $NAME
    std::string text;                // less its redirections and settings
    bool expands = false;            // the shell fills in a variable
    bool redirects = false;          // reads or writes a file by redirection, or sets a variable
    bool quotes = false;             // a word holds quoted or escaped text
    bool fed = false;                // may read a pipe, a here-doc or a file on its standard input
    bool braces = false;             // a word holds a brace list ({a,b}, {1..3}) the shell expands
    bool bracesHide = false;         // ...and may give an option, or a path that isn't plainly inside the folder
    bool appendRedirect = false;     // one >> redirection, with no other redirection or assignment
};

struct ShellJudgement {
    /// Every command on the line, those inside a subshell included.
    std::vector<ShellPart> commands;
    /// `commands` can't be taken as all the line runs: words from a substitution, a function, a changed PATH.
    bool unlisted = false;
    /// The shell may read the line another way than this check does (a carriage return, a here-doc
    /// marker that isn't plain, a line joined after `$`, `$[`, a NUL in `$'...'`). Asked about every time; sets `unlisted` too.
    bool uncertain = false;

    /// A place outside the folders, as the command wrote it. "" = none found.
    std::string outsideWord;
    /// Where that leads, for asking the user: for a wildcard, the folder it is read from.
    /// "" when it is no one place.
    std::string outsidePath;
    /// The whole refusal, when the standard wording would mislead (a hard link). Usually "".
    std::string refusal;
    /// Extra words for the refusal ("cd would leave the folder"). May be "".
    std::string outsideWhy;
    /// A possible path in text still needs its usual folder check, but no scratch suggestion.
    bool outsideMention = false;

    /// Why the check cannot tell where the command reads or writes. "" = it can.
    std::string opaque;
    /// The command on the line that made it opaque, roughly as written. "" = the whole line.
    std::string opaqueAt;
    /// Set when what runs is decided while the command runs (a program name from a
    /// variable, eval, text piped into a shell): nothing can be said about it at all.
    std::string hidden;

    /// The program that reaches another computer ("git fetch", "nc"). "" = none found.
    std::string network;
    /// Script files handed to an interpreter or a shell: {language, path}, with language
    /// "file" for a program run by path. The caller may read them.
    std::vector<std::pair<std::string, std::string>> scripts;
    /// Fetch programs and interpreters as the shell will run them, words quoted, wherever
    /// on the line they sit: inside find -exec, eval, a variable, an AppleScript.
    std::vector<std::string> resolvedLines;

    /// Files the command writes by name (redirection, tee, cp), spelled from the folder it runs in.
    std::vector<std::string> written;
    /// Places the command writes, makes, moves or deletes by name, spelled the same way. A
    /// wildcard is given as the folder it is read from.
    std::vector<std::string> changed;
    ShellWrites writes;

    /// More than one command on the line: a chain, a pipe, a subshell or a substitution.
    bool compound = false;

    bool inside() const { return outsideWord.empty() && opaque.empty(); }
};

/// Judge `command` as bash would run it standing in `cwd`, with `env` laid over
/// this process's environment. With no workspace, paths are not judged: only
/// `opaque`, `hidden`, `network`, `writes` and `compound` are filled.
/// A network share outside the workspace's folders is never looked up. With no workspace,
/// `outsideShare` says which those are; without it, any share the command would leave `cwd` for.
GAIA_API ShellJudgement judgeShellCommand(const std::string& command, const std::string& cwd,
                                          const std::map<std::string, std::string>& env, const Workspace* ws,
                                          const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// The working directory at a script invocation (`cd sub && sh ../fix.sh`)
/// or at a Black formatter target (language "black").
struct ShellScriptInvocation {
    std::string language, path, cwd;
};

/// Also report the working directory at each invocation for undo preflight.
/// Keep the original ShellJudgement layout for SDK callers.
GAIA_API ShellJudgement judgeShellCommandWithScripts(
    const std::string& command, const std::string& cwd, const std::map<std::string, std::string>& env,
    const Workspace* ws, std::vector<ShellScriptInvocation>* invocations,
    const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// One command of a line, in order, and whether the shell waits for it.
struct ShellStep {
    std::vector<std::string> words;  // quotes removed; settings and wrappers kept; an expansion reads as $TEXT
    std::string input;               // the text a here-doc or here-string feeds it
    bool background = false;         // it, or a group around it, ends in `&`
    std::size_t shell = 0;           // commands inside ( ) share a new shell
    std::size_t jobOwner = 0;        // the shell that ran the trailing & can wait for the job
    bool startsJob = false;          // only the first step of that job replaces the owner's $!
    std::size_t pipesTo = 0;         // the step a `|` after it, or after a group around it, feeds; 0 for none
};

struct ShellLine {
    std::vector<ShellStep> steps;
    // Shell 0 is the caller. Each ( opens a subshell that inherits its parent's directory, not its jobs.
    std::vector<std::size_t> parents{0};
};

/// The commands of `command` as bash reads them. What `sh -c`, `$( )` or a here-doc holds is
/// not listed. No steps when the line can't be read.
GAIA_API ShellLine parseShellLine(const std::string& command);

}  // namespace gaia
