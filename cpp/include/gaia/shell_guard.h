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

#include <map>
#include <optional>
#include <set>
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

    /// Why the check cannot tell where the command reads or writes. "" = it can.
    std::string opaque;
    /// `opaque`, leaving out a web request that only prints its answer and a server of a workspace
    /// folder that only this PC can reach.
    std::string unchecked;
    /// Python written on the line is all that `unchecked` is about.
    bool inlineCodeOnly = false;
    /// Ports on this PC where the command serves a workspace folder to this PC alone.
    std::set<std::string> served;
    /// It also starts such a server for a folder outside the workspace, or one holding Python modules.
    bool servesOther = false;
    /// Addresses such a request goes to.
    std::vector<std::string> requested;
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

/// A curl command that prints its answer or drops it: no file read or written, no redirect
/// followed, no proxy. nullopt for any other command.
struct PlainRequest {
    std::vector<std::string> urls;
    bool sends = false;  // it carries a body, a header or a method of its own
};
GAIA_API std::optional<PlainRequest> plainRequest(const std::vector<std::string>& words);

/// What follows a port's name in a grant (`curl localhost:8765`) that also covers requests which send something.
constexpr const char* kAnyRequest = " (any request)";
/// The grant for a server that only this PC can reach.
constexpr const char* kLoopbackServer = "python -m http.server on 127.0.0.1";

/// Where `python -m http.server` listens when only this PC can reach it and it serves the folder it
/// runs in, or one below: its port. "" for any other command. `below` is set to the folder it was given.
GAIA_API std::string loopbackServerPort(const std::vector<std::string>& words, std::string* below = nullptr);

/// The one port on this PC a plain curl reaches, by one of this PC's own names. "" for any other
/// address or command, a second port, and a usual port of GAIA's own services.
GAIA_API std::string loopbackPort(const std::vector<std::string>& words);

/// Tells loopbackPort of a port GAIA itself answers on, chosen when it started. Kept until this process ends.
GAIA_API void noteOwnPort(int port);
GAIA_API void forgetOwnPortsForTests();

/// Whether an environment variable sends curl's requests through somewhere else.
GAIA_API bool reroutesRequests(const std::string& variable);

/// Judge `command` as bash would run it standing in `cwd`, with `env` laid over
/// this process's environment. With no workspace, paths are not judged: only
/// `opaque`, `hidden`, `network`, `writes` and `compound` are filled.
GAIA_API ShellJudgement judgeShellCommand(const std::string& command, const std::string& cwd,
                                          const std::map<std::string, std::string>& env, const Workspace* ws);

/// The working directory at a script invocation (`cd sub && sh ../fix.sh`)
/// or at a Black formatter target (language "black").
struct ShellScriptInvocation {
    std::string language, path, cwd;
};

/// Also report the working directory at each invocation for undo preflight.
/// Keep the original ShellJudgement layout for SDK callers.
GAIA_API ShellJudgement judgeShellCommandWithScripts(
    const std::string& command, const std::string& cwd, const std::map<std::string, std::string>& env,
    const Workspace* ws, std::vector<ShellScriptInvocation>* invocations);

}  // namespace gaia
