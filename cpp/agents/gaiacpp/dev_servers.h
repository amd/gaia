// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Commands that start a server and wait for it, which bash_execute would sit on until its time
// limit. The Python agent's rule is in src/gaia/browser/dev_servers.py; both run
// tests/fixtures/dev_server_commands.json.

#pragma once

#include <string>

namespace gaia {

/// A server a command line would wait for.
struct ServerMatch {
    std::string what;    // "Vite"; "" for none
    std::string folder;  // the folder it serves, "" when the line doesn't say
    std::string start{};  // how to start it on 127.0.0.1 only; "" for its command with --host added
    bool open = false;        // known to listen on every network interface
    bool background = false;  // an open one the line leaves running, rather than waits for
    explicit operator bool() const { return !what.empty(); }
};

/// The never-ending server `command` waits for, standing in `cwd`. One left in the background or
/// held by `timeout` ends the command, so it is none. `posix` false reads the line for cmd.exe.
ServerMatch serverInCommand(const std::string& command, const std::string& cwd, bool posix = true);

/// The name of the call in this Python source that serves until it is stopped, or "".
std::string serverInPython(const std::string& source);

/// True when the output says something is listening at an address ("Listening on port 3000").
bool announcesServer(const std::string& output);

/// Whether the browser-pane skill can serve a page in this chat.
enum class ServerPane { Unavailable, CanLoad, Open };

/// Why the command was not run and how this chat can serve the page.
std::string serverRefusal(const ServerMatch& server, ServerPane pane, bool posix = true);

/// How to start a server without waiting for it.
std::string backgroundServerHint(const ServerMatch& server, bool posix = true);

}  // namespace gaia
