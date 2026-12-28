// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "dev_servers.h"

#include <algorithm>
#include <cctype>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <sstream>
#include <vector>

#include <gaia/shell_guard.h>
#include <nlohmann/json.hpp>

#include "path_utils.h"
#include "text_util.h"

namespace gaia {

namespace {

namespace fs = std::filesystem;
using Names = std::set<std::string>;
using Words = std::vector<std::string>;

const char* const kHttpServer = "Python's http.server";
const char* const kPackageScript = "a package dev script";
constexpr int kMaxDepth = 4;  // sh -c inside sh -c
constexpr std::uintmax_t kMaxScriptBytes = 256 * 1024;

bool isFlag(const std::string& w) { return w.size() > 1 && w[0] == '-'; }
bool isNameChar(char c) { return std::isalnum(static_cast<unsigned char>(c)) || c == '_'; }

Words from(const Words& words, size_t at) {
    return {words.begin() + static_cast<std::ptrdiff_t>((std::min)(at, words.size())), words.end()};
}

std::string joined(const Words& words) {
    std::string out;
    for (const auto& w : words) out += (out.empty() ? "" : " ") + w;
    return out;
}

// Whether a package script of this name usually serves: dev, or dev:web, whose every later part is one
// a server's name has. dev:seed may well finish, and nothing could lift its refusal, so it runs.
bool isDevScript(const std::string& script) {
    static const Names scripts = {"dev", "start", "serve", "preview"};
    static const Names variants = {  // SERVER_SCRIPT_PARTS in dev_servers.py
        "admin", "all", "api", "app", "apps", "back", "backend", "client", "debug", "desktop", "dev",
        "development", "docs", "electron", "front", "frontend", "host", "hot", "http", "https", "live",
        "local", "mobile", "mock", "next", "open", "preview", "prod", "production", "proxy", "serve", "server",
        "site", "ssr", "staging", "start", "static", "storybook", "ui", "vite", "watch", "web", "website",
        "www"};
    std::string name = detail::lowerAscii(script);
    std::replace_if(name.begin(), name.end(), [](char c) { return c == ':' || c == '.' || c == '-' || c == '_'; }, ' ');
    std::istringstream parts(name);
    std::string part;
    if (!(parts >> part) || !scripts.count(part)) return false;
    while (parts >> part) {
        if (!variants.count(part)) return false;
    }
    return true;
}

bool isPython(const std::string& name) {
    return name == "py" || (name.rfind("python", 0) == 0 && name.find_first_not_of("0123456789.", 6) == std::string::npos);
}

// The index after the options at `at`, the value of each one in `valued` included.
size_t pastOptions(const Words& words, size_t at, const Names& valued) {
    while (at < words.size() && isFlag(words[at])) {
        if (words[at] == "--") return at + 1;
        at += valued.count(words[at]) ? 2 : 1;
    }
    return at;
}

// `words` without the settings and the programs that only run the rest of the line.
Words unwrapped(Words words) {
    static const std::map<std::string, Names> wrappers = {
        {"sudo", {"-u", "-g", "-h", "-p", "-C", "-D", "--user", "--group", "--chdir"}},
        {"doas", {"-u", "-C"}},
        {"env", {"-u", "-C", "--unset", "--chdir"}},
        {"exec", {"-a"}},
        {"nice", {"-n", "--adjustment"}},
        {"ionice", {"-c", "-n"}},
        {"stdbuf", {"-i", "-o", "-e"}},
        {"time", {"-f", "-o"}},
        {"nohup", {}}, {"command", {}}, {"caffeinate", {}}, {"winpty", {}}, {"cross-env", {}}};
    static const std::map<std::string, Names> runners = {
        {"uv", {"--with", "--with-requirements", "--python", "-p", "--package", "--directory", "--project", "--extra", "--group"}},
        {"poetry", {"-C", "--directory", "-P", "--project"}},
        {"pipenv", {}}, {"pdm", {"-p", "--project"}}, {"conda", {"-n", "--name", "-p", "--prefix"}}};
    for (;;) {
        if (words.empty()) return words;
        const size_t eq = words[0].find('=');
        if (eq != std::string::npos && eq > 0 && !std::isdigit(static_cast<unsigned char>(words[0][0])) &&
            std::all_of(words[0].begin(), words[0].begin() + static_cast<std::ptrdiff_t>(eq), isNameChar)) {
            words = from(words, 1);
            continue;
        }
        const std::string name = detail::programName(words[0]);
        if (const auto w = wrappers.find(name); w != wrappers.end()) {
            // `command -v vite` looks a program up.
            if (name == "command" && words.size() > 1 && (words[1] == "-v" || words[1] == "-V")) return {};
            words = from(words, pastOptions(words, 1, w->second));
        } else if (const auto r = runners.find(name); r != runners.end()) {
            const size_t run = pastOptions(words, 1, r->second);
            if (run >= words.size() || words[run] != "run") return words;
            words = from(words, pastOptions(words, run + 1, r->second));
        } else {
            return words;
        }
    }
}

// What the program `words` runs is, when it serves until stopped; "" otherwise.
std::string serverNamed(const Words& words) {
    static const Names serveWords = {"serve", "server", "s"};
    static const Names staticServers = {"serve", "http-server", "live-server", "browser-sync", "webpack-dev-server", "json-server"};
    static const Names appServers = {"uvicorn", "gunicorn", "hypercorn", "daphne", "waitress-serve"};
    // Options that make a server print something and exit, or leave it running behind.
    static const Names returns = {"--help", "-h", "--version", "--daemon", "--detach", "--check-config"};
    if (words.empty()) return "";
    std::string name = detail::programName(words[0]);
    if (const size_t version = name.find('@', 1); version != std::string::npos) name.resize(version);  // vite@latest
    const Words args = from(words, 1);
    const std::string first = args.empty() ? "" : args[0];
    const auto has = [&](const char* w) { return std::find(args.begin(), args.end(), w) != args.end(); };
    if (std::any_of(args.begin(), args.end(), [&](const std::string& a) { return returns.count(a) > 0; })) return "";
    if ((name == "vite" || name == "gunicorn") && has("-v")) return "";
    if (name == "http.server" || name == "simplehttpserver") return kHttpServer;
    if (name == "vite" && !has("build") && !has("optimize") && (first.empty() || isFlag(first) || first == "dev" || first == "serve" || first == "preview")) return "Vite";
    if (name == "next" && (first == "dev" || first == "start")) return "Next.js";
    if (staticServers.count(name)) return "a static file server";
    if (name == "webpack" && (first == "serve" || first == "s")) return "webpack's dev server";
    if (name == "parcel" && !first.empty() && first != "build" && first != "help") return "Parcel";
    if (name == "flask") {
        const size_t command = pastOptions(args, 0, {"-A", "--app", "-e", "--env-file"});
        return command < args.size() && args[command] == "run" ? "Flask" : "";
    }
    if (appServers.count(name) && !args.empty() && !(name == "gunicorn" && has("-D"))) return "an ASGI/WSGI server";
    if ((name == "manage.py" || name == "django-admin") && first == "runserver") return "Django's runserver";
    if (name == "php" && has("-S")) return "PHP's built-in server";
    if ((name == "jekyll" || name == "hugo" || name == "rails") && serveWords.count(first)) return "a site server";
    if ((name == "streamlit" && first == "run") || (name == "fastapi" && (first == "dev" || first == "run")) ||
        ((name == "astro" || name == "nuxt" || name == "nuxi") && first == "dev") ||
        ((name == "ng" || name == "mkdocs") && first == "serve")) {
        return "a " + name + " server";
    }
    return "";
}

// How a server that listens on every interface by default is told where to listen.
struct AddressOption {
    Names flags;
    std::string start;  // ServerMatch::start
};

const std::map<std::string, AddressOption>& openByDefault() {
    static const std::map<std::string, AddressOption> servers = {
        {"http.server", {{"--bind", "-b"}, "python -m http.server PORT --bind 127.0.0.1"}},
        {"simplehttpserver", {{}, "python -m http.server PORT --bind 127.0.0.1"}},
        {"php", {{"-S"}, "php -S 127.0.0.1:PORT"}},
        {"serve", {{"--listen", "-l"}, "COMMAND --listen tcp://127.0.0.1:PORT"}},
        {"http-server", {{"-a"}, "COMMAND -a 127.0.0.1"}},
        {"live-server", {{"--host"}, "COMMAND --host=127.0.0.1"}},
        {"next", {{"--hostname", "-H"}, "COMMAND --hostname 127.0.0.1"}},
        {"waitress-serve", {{"--listen", "--host"}, "COMMAND --host=127.0.0.1"}},
    };
    return servers;
}

// Whether an argument tells a server to listen on every interface, as --host 0.0.0.0 and Vite's bare --host do.
bool asksForEveryInterface(const Words& words) {
    for (size_t i = 0; i < words.size(); ++i) {
        const std::string value = isFlag(words[i]) && words[i].find('=') != std::string::npos
                                      ? words[i].substr(words[i].find('=') + 1) : words[i];
        if (value.rfind("0.0.0.0", 0) == 0 || value.rfind("[::]", 0) == 0 || value == "::" ||
            value.rfind("tcp://0.0.0.0", 0) == 0) {
            return true;
        }
        if (words[i] == "--host" && (i + 1 == words.size() || isFlag(words[i + 1]))) return true;
    }
    return false;
}

// The server `words` runs, and what is known of who can reach it.
ServerMatch namedServer(const Words& words, const std::string& folder) {
    ServerMatch found{serverNamed(words), folder};
    if (!found) return found;
    found.open = asksForEveryInterface(words);
    std::string name = detail::programName(words[0]);
    if (const size_t version = name.find('@', 1); version != std::string::npos) name.resize(version);
    const auto known = openByDefault().find(name);
    if (known == openByDefault().end()) return found;
    found.start = known->second.start;
    std::string address;
    for (size_t i = 1; i < words.size(); ++i) {
        const auto eq = words[i].find('=');
        if (!known->second.flags.count(words[i].substr(0, eq))) continue;
        address = eq != std::string::npos ? words[i].substr(eq + 1) : i + 1 < words.size() ? words[i + 1] : "";
    }
    if (const auto scheme = address.find("://"); scheme != std::string::npos) address.erase(0, scheme + 3);
    const bool local = address.rfind("127.", 0) == 0 || address.rfind("localhost", 0) == 0 ||
                       address.rfind("::1", 0) == 0 || address.rfind("[::1]", 0) == 0;
    // An address only the shell knows is not known to be open.
    found.open = found.open || (!local && address.find('$') == std::string::npos && address.rfind("unix:", 0) != 0);
    return found;
}

std::string option(const Words& words, const Names& names) {
    for (size_t i = 0; i + 1 < words.size(); ++i) {
        if (names.count(words[i])) return words[i + 1];
    }
    return "";
}

// `then` as reached from `base`; "" when the shell works it out while it runs.
std::string folderFrom(const std::string& base, const std::string& then) {
    if (then.empty()) return base;
    if (base.empty() || then.find_first_of("$`") != std::string::npos || then == "-") return "";
    const fs::path to = fs::u8path(paths::fromShellPath(paths::expandUser(then)));
    const std::string folder = (fs::u8path(paths::fromShellPath(base)) / to).lexically_normal().u8string();
#ifdef _WIN32
    // Git Bash's own /tmp and /usr have no drive letter.
    const char drive = folder.size() > 1 && folder[1] == ':' ? folder[0] : '\0';
    if (!((drive >= 'A' && drive <= 'Z') || (drive >= 'a' && drive <= 'z'))) return "";
#endif
    return folder;
}

ServerMatch inLine(const std::string& command, const std::string& cwd, bool posix, int depth);

ServerMatch inPython(const Words& words, const std::string& input, const std::string& cwd) {
    static const Names valued = {"-X", "-W", "--check-hash-based-pycs"};
    const auto code = [&](const std::string& source) { return ServerMatch{serverInPython(source), ""}; };
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w == "-") return code(input);
        if (isFlag(w)) {
            if (valued.count(w)) {
                ++i;
            } else if (w[1] != '-' && w.back() == 'c') {
                return i + 1 < words.size() ? code(words[i + 1]) : ServerMatch{};
            } else if (w[1] != '-' && w.back() == 'm') {
                const Words module = from(words, i + 1);
                return namedServer(module, option(module, {"--directory", "-d"}));
            }
            continue;
        }
        const Words script = from(words, i);
        if (const ServerMatch server = namedServer(script, "")) return server;
        // Given anything but a port, a script may do something else than serve.
        if (std::any_of(script.begin() + 1, script.end(), [](const std::string& a) {
                return a.empty() || a.find_first_not_of("0123456789") != std::string::npos;
            })) {
            return {};
        }
        const std::string path = folderFrom(cwd, w);
        std::error_code ec;
        const auto size = path.empty() ? 0 : fs::file_size(fs::u8path(path), ec);
        if (path.empty() || ec || size > kMaxScriptBytes) return {};
        std::ifstream in(fs::u8path(path), std::ios::binary);
        const std::string scriptText(std::istreambuf_iterator<char>(in), {});
        // A script may serve only under a flag such as --serve. Let the timeout
        // check its output if the command line chooses what the script does.
        if (scriptText.find("sys.argv") != std::string::npos || scriptText.find("argparse") != std::string::npos) {
            return {};
        }
        return code(scriptText);
    }
    return code(input);
}

ServerMatch inStep(const Words& given, const std::string& input, const std::string& cwd, bool posix, int depth) {
    static const Names shells = {"sh", "bash", "zsh", "dash", "ksh"};
    static const Names packageRunners = {"npm", "pnpm", "yarn", "bun"};
    static const Names binRunners = {"npx", "pnpx", "bunx", "uvx"};
    static const Names projectOptions = {"--prefix", "-C", "--cwd", "--dir", "--filter", "-F", "-w", "--workspace"};
    Words words = unwrapped(given);
    if (words.empty() || depth > kMaxDepth) return {};
    const std::string name = detail::programName(words[0]);
    if (isPython(name)) {
        ServerMatch found = inPython(words, input, cwd);
        if (found.what == kHttpServer) {
            // As the command wrote it: python3, or the one in a virtual environment.
            const bool plain = words[0].find_first_of(" $`'\"\\") == std::string::npos;
            found.start = (plain ? words[0] : name) + " -m http.server PORT --bind 127.0.0.1";
        }
        return found;
    }
    if (shells.count(name)) {
        for (size_t i = 1; i < words.size(); ++i) {
            if (!isFlag(words[i])) return {};  // a script file
            if (words[i][1] != '-' && words[i].find('c') != std::string::npos) {
                return i + 1 < words.size() ? inLine(words[i + 1], cwd, true, depth + 1) : ServerMatch{};
            }
        }
        return inLine(input, cwd, true, depth + 1);
    }
    if (name == "cmd" || name == "powershell" || name == "pwsh") {
        for (size_t i = 1; i + 1 < words.size(); ++i) {
            const std::string flag = detail::lowerAscii(words[i]);
            const bool runs = name == "cmd" ? flag == "/c" || flag == "//c" : flag == "-c" || flag == "-command";
            if (runs) return inLine(joined(from(words, i + 1)), cwd, posix && name != "cmd", depth + 1);
        }
        return {};
    }
    if (binRunners.count(name)) {
        return inStep(from(words, pastOptions(words, 1, {"-p", "--package"})), input, cwd, posix, depth + 1);
    }
    if (name == "bundle" && words.size() > 1 && words[1] == "exec") return inStep(from(words, 2), input, cwd, posix, depth + 1);
    if (packageRunners.count(name)) {
        const std::string folder = option(words, {"--prefix", "-C", "--cwd", "--dir"});
        // npm keeps an option to itself unless -- comes first, and passes on a second --.
        const bool separated = std::find(words.begin(), words.end(), "--") != words.end();
        const std::string hostOption = name == "npm" && !separated ? "COMMAND -- --host 127.0.0.1" : "";
        size_t at = pastOptions(words, 1, projectOptions);
        if (at < words.size() && (words[at] == "exec" || words[at] == "dlx" || words[at] == "x")) {
            ServerMatch found = inStep(from(words, pastOptions(words, at + 1, {"-p", "--package"})), input, cwd, posix, depth + 1);
            if (found && found.start.empty()) found.start = hostOption;
            if (!hostOption.empty() && found.start.rfind("COMMAND -", 0) == 0 && found.start != hostOption) {
                found.start.insert(8, "-- ");
            }
            return found;
        }
        const bool run = at < words.size() && (words[at] == "run" || words[at] == "run-script");
        if (run) at = pastOptions(words, at + 1, projectOptions);
        if (at < words.size() && isDevScript(words[at])) return {kPackageScript, folder, hostOption, asksForEveryInterface(words)};
        // `yarn vite` runs the program when no script has its name.
        if (!run && name != "npm" && at < words.size()) return namedServer(from(words, at), folder);
        return {};
    }
    return namedServer(words, option(words, {"--directory"}));
}

ServerMatch inLine(const std::string& command, const std::string& cwd, bool posix, int depth) {
    std::string line = command;
    // cmd.exe's \ is no escape, and its & runs one command after the other.
    if (!posix) std::replace(line.begin(), line.end(), '\\', '/');
    struct Shell {
        std::string folder;
        ServerMatch behind;
        Names serverPids;
    };
    std::vector<Shell> shells{{cwd, {}, {}}};
    ServerMatch exposed;  // left running where the network can reach it
    const auto parsed = parseShellLine(line);
    for (const auto& step : parsed.steps) {
        // Opening parentheses number parents before children, even in ( (command) & ).
        while (shells.size() <= step.shell) {
            const auto parent = parsed.parents.at(shells.size());
            shells.push_back({shells.at(parent).folder, {}, {}});
        }
        auto& [folder, behind, serverPids] = shells.at(step.shell);
        const std::string program = step.words[0];
        const bool waits = !step.background || !posix;
        if (posix && step.startsJob) shells.at(step.jobOwner).serverPids.erase("$!");
        if (program == "cd" || program == "pushd") {
            const size_t at = !posix && step.words.size() > 2 && detail::lowerAscii(step.words[1]) == "/d" ? 2 : 1;
            folder = folderFrom(folder, at < step.words.size() ? step.words[at] : "~");
            continue;
        }
        // A targeted wait can be for a different job. Follow $! and saved
        // server PIDs, and leave ambiguous waits to the normal time limit.
        ServerMatch found;
        // In (server & wait) & the inner wait keeps the outer job alive.
        if (behind && (waits || step.jobOwner != step.shell)) {
            if (program == "fg" || (program == "wait" && step.words.size() == 1)) found = behind;
            if (program == "wait") {
                for (const auto& word : step.words) if (serverPids.count(word)) found = behind;
            }
            if (const auto eq = program.find('='); eq != std::string::npos && step.words.size() == 1) {
                const auto variable = "$" + program.substr(0, eq);
                if (serverPids.count(program.substr(eq + 1))) serverPids.insert(variable);
                else serverPids.erase(variable);
            }
            if (program == "kill" || program == "pkill" || program == "killall" || program == "taskkill") {
                behind = {};
                serverPids.clear();
            }
        }
        if (!found) {
            found = inStep(step.words, step.input, folder, posix, depth);
            if (!found) continue;
            found.folder = folderFrom(folder, found.folder);
        }
        if (found.background) {  // sh -c 'server &'
            if (!exposed) exposed = found;
            continue;
        }
        // (server) & starts a job in the outer shell. (server &) does not.
        if (waits) return found;
        if (found.open && !exposed) {
            exposed = found;
            exposed.background = true;
        }
        auto& owner = shells.at(step.jobOwner);
        owner.behind = found;
        owner.serverPids.insert("$!");
    }
    return exposed;
}

// Python source with its comments gone and its strings blanked, and where each string's text is.
struct PythonCode {
    std::string text;
    std::vector<std::pair<size_t, std::string>> strings;  // {where its quote is, text}
    bool complete = true;                                  // quotes and brackets close: it can run
};

PythonCode readPython(const std::string& source) {
    PythonCode out{source, {}, true};
    std::string open;
    const size_t n = source.size();
    for (size_t i = 0; i < n; ++i) {
        const char c = source[i];
        if (c == '#') {
            while (i < n && source[i] != '\n') out.text[i++] = ' ';
        } else if (c == '\'' || c == '"') {
            const size_t start = i;
            const std::string quote = source.compare(i, 3, std::string(3, c)) == 0 ? std::string(3, c) : std::string(1, c);
            std::string text;
            for (i += quote.size(); i < n && source.compare(i, quote.size(), quote) != 0; ++i) {
                if (quote.size() == 1 && source[i] == '\n') break;
                if (source[i] == '\\' && i + 1 < n) text += source[i++];
                text += source[i];
            }
            if (i >= n || source[i] == '\n') {
                out.complete = false;
                return out;
            }
            i += quote.size() - 1;
            std::fill(out.text.begin() + static_cast<std::ptrdiff_t>(start), out.text.begin() + static_cast<std::ptrdiff_t>(i + 1), ' ');
            out.strings.emplace_back(start, text);
        } else if (c == '(' || c == '[' || c == '{') {
            open += c == '(' ? ')' : c == '[' ? ']' : '}';
        } else if (c == ')' || c == ']' || c == '}') {
            if (open.empty() || open.back() != c) {
                out.complete = false;
                return out;
            }
            open.pop_back();
        }
    }
    out.complete = open.empty();
    return out;
}

// A local class can have a run() method too. Require an actual framework
// import in the code, after removing strings and comments.
bool importsWebApp(const std::string& code) {
    std::istringstream words(code);
    for (std::string word; words >> word;) {
        if (word != "from" && word != "import") continue;
        if (!(words >> word)) break;
        const std::string module = word.substr(0, word.find_first_of(".,;"));
        if (module == "flask" || module == "quart" || module == "dash" || module == "bottle") return true;
    }
    return false;
}

// The dotted name written up to `end` ("http.server.test"); it starts with a dot after a call.
std::string dottedName(const std::string& code, size_t end) {
    size_t at = end;
    while (at > 0 && (isNameChar(code[at - 1]) || code[at - 1] == '.')) --at;
    return code.substr(at, end - at);
}

}  // namespace

std::string serverInPython(const std::string& source) {
    static const std::map<std::string, std::string> calls = {
        {"uvicorn.run", "uvicorn.run()"}, {"waitress.serve", "waitress.serve()"},
        {"web.run_app", "aiohttp's run_app()"}, {"aiohttp.web.run_app", "aiohttp's run_app()"},
        {"http.server.test", kHttpServer}};
    static const Names waitingCalls = {"subprocess.run", "subprocess.call", "subprocess.check_call",
                                       "subprocess.check_output", "os.system"};
    // A server beside other work, or one that something stops, may end by itself.
    static const Names alongside = {"Thread", "Process", "Timer", "shutdown", "alarm", "create_task", "wait_for"};
    const PythonCode code = readPython(source);
    if (!code.complete) return "";
    const bool webApp = code.text.find("app.run") != std::string::npos && importsWebApp(code.text);
    std::string found;
    for (size_t at = code.text.find('('); at != std::string::npos; at = code.text.find('(', at + 1)) {
        size_t end = at;
        while (end > 0 && (code.text[end - 1] == ' ' || code.text[end - 1] == '\t')) --end;
        const std::string name = dottedName(code.text, end);
        if (name.empty()) continue;
        const std::string last = name.substr(name.rfind('.') + 1);
        if (alongside.count(last)) return "";
        if (!found.empty() || name.find('.') == std::string::npos) continue;
        if (last == "serve_forever") {
            found = "serve_forever()";
        } else if (name == "app.run") {
            if (webApp) found = "app.run()";
        } else if (const auto call = calls.find(name); call != calls.end()) {
            found = call->second;
        } else if (waitingCalls.count(name)) {
            size_t close = at;
            for (int depth = 0; close < code.text.size(); ++close) {
                if (code.text[close] == '(') ++depth;
                if (code.text[close] == ')' && --depth == 0) break;
            }
            if (code.text.substr(at, close - at).find("timeout") != std::string::npos) continue;
            Words argv;
            for (const auto& [where, text] : code.strings) {
                if (where > at && where < close) argv.push_back(text);
            }
            if (argv.empty()) continue;
            // [sys.executable, "-m", "http.server"]: the program isn't written as text.
            if (isFlag(argv[0])) argv.insert(argv.begin(), "python");
            const bool line = argv[0].find(' ') != std::string::npos;
            found = (line ? inLine(argv[0], "", true, 1) : inStep(argv, "", "", true, 1)).what;
        }
    }
    return found;
}

ServerMatch serverInCommand(const std::string& command, const std::string& cwd, bool posix) {
    return inLine(command, cwd, posix, 0);
}

bool announcesServer(const std::string& output) {
    // A URL can be a download and "port" can be the end of "import".
    // Require a startup phrase and a local address or numbered port on one line.
    static const std::regex linePattern(
        R"(\b(listening\b|serving\b|running (on|at)\b|server (started|ready)\b|started server\b|ready (on|at)\b|local:)[^\r\n]{0,96})"
        R"((\bport[ \t]{1,8}|\b(localhost|127\.0\.0\.1|0\.0\.0\.0):|\[::1?\]:)[0-9]{1,5}\b)");
    std::istringstream lines(detail::lowerAscii(output));
    for (std::string line; std::getline(lines, line);) {
        if (std::regex_search(line, linePattern)) return true;
    }
    return false;
}

std::string backgroundServerHint(const ServerMatch& server, bool posix) {
    if (!posix) return "Please ask the user to run the server in their own terminal bound to 127.0.0.1 "
                       "and stop it when done.";
    const std::string start = server.start.empty() ? "COMMAND --host 127.0.0.1" : server.start;
    const bool launcher = start.rfind("COMMAND", 0) == 0;  // npm and the like start the server as a child, slowly
#ifdef _WIN32
    // Git Bash's kill ends the launcher and leaves its children listening.
    const std::string stop = launcher ? "taskkill //F //T //PID $(cat /proc/$pid/winpid) >/dev/null" : "kill $pid";
#else
    const std::string stop = "kill $pid";
#endif
    return "For a quick check, start it, test it and stop it in one command: " + start +
           " >/dev/null 2>&1 & pid=$!; sleep " + (launcher ? "10" : "2") + "; CHECK; status=$?; " + stop +
           "; (exit $status) . " +
           (start.find("--host 127.0.0.1") != std::string::npos
                ? "If the server has no --host, use its own option for listening on 127.0.0.1 only, in the same place. "
                : "") +
           "To keep it running, ask the user to run it in their own terminal.";
}

std::string serverRefusal(const ServerMatch& server, ServerPane pane, bool posix) {
    std::string out = "Not run: this starts " + server.what;
    if (server.background) {
        out = "Not run: this leaves " + server.what +
              " running in the background where other computers on the network can reach it. Listen on 127.0.0.1 "
              "only, in place of any address the command gives. ";
    } else if (server.what != kPackageScript) {
        out += ", a server that never exits. Waiting for it would time out even on another port. ";
    } else {
        out += ", which usually keeps running. Waiting for a server would time out even on another port. ";
#if !defined(__APPLE__)
        if (posix) {
            out += "If this script ends by itself and GNU timeout is available, "
                   "put `timeout 120` in front of the command. ";
        }
#endif
    }
    if (pane == ServerPane::Unavailable) return out + backgroundServerHint(server, posix);
    const nlohmann::json start = {{"action", "start"},
                                  {"project", server.folder.empty() ? "<the folder holding index.html>" : server.folder}};
    out += "Use browser-pane/dev_server to show the page. ";
    if (pane == ServerPane::CanLoad) out += "First call load_skill(\"browser-pane\"). ";
    return out + "Before starting, check for .gaia/launch.json. If present, add the intended configuration's "
                 "\"name\" to the arguments. Plain HTML needs no setup. For an app with a dev command, follow the "
                 "skill's launch instructions and bind to 127.0.0.1. Call run_skill_tool(skill=\"browser-pane\", "
                 "tool=\"dev_server\", arguments=" + start.dump() + ").";
}

}  // namespace gaia
