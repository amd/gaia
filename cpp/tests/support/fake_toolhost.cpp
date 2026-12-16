// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Stands in for `python -m gaia.toolhost` in tests: started as
// `fake_toolhost -m gaia.toolhost --skill <dir> --root <label>`, it speaks MCP on
// stdio like the real host. Its tools:
//   show_recipe  a guide card envelope titled after the `title` argument
//   where        echoes the call's _meta, its own argv, its pid and $FAKE_ECHO_ENV (as UTF-8)
//   hang         never answers (a test presses Stop)
//   crash        exits without answering
//   skills_add   `/skills add`: previews, and on a confirm after a preview writes
//                $GAIA_HOME/skills/linked-notes/SKILL.md; answers with its pid
//   browser_*    echoes the tool and the call's _meta
// gaia/confirmation answers by the call's `ref`: e1 runs unasked, e2 asks, e9 asks with a
// note, and "bad" gets an error; browser_eval asks, and only a person may answer it, and
// browser_screenshot runs unasked.
// gaia/pane_tools lists browser_screenshot and browser_eval, the browser-pane skill's, and
// only a host that was sent it serves them, as the real one; $FAKE_REFUSE_PANE refuses it.
// gaia/fence/* plays the workspace sandbox: status says $FAKE_FENCE_ASK (unset = sandboxed),
// folder is the first root the cwd starts with, begin's argv runs the command under
// `sh -c` after printing "fenced:", and settle sets aside <root>/.envrc for a command
// naming "plant" and leaves <root>/.git/hooks unverified for one naming "unverified".
// A skill folder named "refuse-me" is refused at initialize, as the real host
// refuses a skill it can't serve.

#include <cstdlib>
#include <filesystem>
#include <map>
#include <fstream>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include <nlohmann/json.hpp>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <process.h>
#define getpid _getpid
#else
#include <unistd.h>
#endif

using json = nlohmann::json;

namespace {

json tool(const std::string& name, json properties = json::object(), json required = json::array()) {
    return {{"name", name},
            {"description", "Fake " + name + "."},
            {"inputSchema", {{"type", "object"}, {"properties", properties}, {"required", required}}},
            {"annotations", {{"readOnlyHint", false}, {"gaia/asksFirst", name == "run_python"}}}};
}

// The variable as UTF-8, read as Windows keeps it (UTF-16), so a test sees what the parent set.
std::string envUtf8(const char* name) {
#ifdef _WIN32
    std::wstring wname(name, name + std::char_traits<char>::length(name));
    const DWORD n = GetEnvironmentVariableW(wname.c_str(), nullptr, 0);
    if (n == 0) return {};
    std::wstring value(n, L'\0');
    value.resize(GetEnvironmentVariableW(wname.c_str(), &value[0], n));
    const int bytes = WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()), nullptr, 0,
                                          nullptr, nullptr);
    std::string out(static_cast<size_t>(bytes), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()), &out[0], bytes, nullptr, nullptr);
    return out;
#else
    const char* v = std::getenv(name);
    return v ? v : "";
#endif
}

json textResult(const json& value) {
    return {{"content", json::array({{{"type", "text"}, {"text", value.dump()}}})}, {"structuredContent", value}};
}

}  // namespace

int main(int argc, char** argv) {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    std::vector<std::string> args(argv + 1, argv + argc);
    std::string skill;
    for (size_t i = 0; i + 1 < args.size(); ++i) {
        if (args[i] == "--skill") skill = args[i + 1];
    }
    const bool refuse = skill.size() >= 9 && skill.compare(skill.size() - 9, 9, "refuse-me") == 0;

    bool previewed = false;
    bool paneListed = false;
    std::map<std::string, json> fenced;  // begun runs by token: their command and roots
    std::string line;
    while (std::getline(std::cin, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        const json msg = json::parse(line, nullptr, false);
        if (!msg.is_object() || !msg.contains("id")) continue;
        const std::string method = msg.value("method", "");
        const json params = msg.value("params", json::object());
        json reply = {{"jsonrpc", "2.0"}, {"id", msg["id"]}};
        if (method == "initialize") {
            if (refuse) {
                reply["error"] = {{"code", -32603}, {"message", "Skill 'refuse-me' needs a connected mailbox."}};
            } else {
                reply["result"] = {{"protocolVersion", params.value("protocolVersion", "2025-06-18")},
                                   {"capabilities", {{"tools", json::object()}}},
                                   {"serverInfo", {{"name", "fake-toolhost"}}}};
            }
        } else if (method == "tools/list") {
            reply["result"] = {{"tools",
                                json::array({tool("show_recipe", {{"title", {{"type", "string"}}}}, {"title"}),
                                             tool("where"), tool("hang"), tool("crash"), tool("run_python"),
                                             tool("number"), tool("skills_add")})}};
        } else if (method == "gaia/pane_tools" && std::getenv("FAKE_REFUSE_PANE")) {
            reply["error"] = {{"code", -32603}, {"message", "the browser-pane skill changed on disk"}};
        } else if (method == "gaia/pane_tools") {
            paneListed = true;
            reply["result"] = {
                {"tools", json::array({tool("browser_screenshot", {{"ref", {{"type", "string"}}}}),
                                       tool("browser_eval", {{"expression", {{"type", "string"}}}}, {"expression"})})}};
        } else if (method == "gaia/confirmation" && params.value("name", "") == "browser_eval") {
            reply["result"] = {{"needed", true}, {"note", ""}, {"person", true}};
        } else if (method == "gaia/confirmation" && params.value("name", "") == "browser_screenshot") {
            reply["result"] = {{"needed", false}, {"note", ""}, {"person", false}};
        } else if (method == "gaia/confirmation") {
            const std::string ref = params.value("arguments", json::object()).value("ref", "");
            if (ref == "bad") {
                reply["error"] = {{"code", -32603}, {"message", "the browser is gone"}};
            } else {
                reply["result"] = {{"needed", ref != "e1"}, {"note", ref == "e9" ? "This clicks \"Place order\"." : ""}};
            }
        } else if (method == "gaia/fence/status") {
            const char* ask = std::getenv("FAKE_FENCE_ASK");
            reply["result"] = {{"commands_ask", ask && *ask ? json(ask) : json(nullptr)}, {"reason", nullptr}};
        } else if (method == "gaia/fence/folder") {
            const std::string cwd = params.value("cwd", "");
            json folder = nullptr;
            for (const auto& root : params.value("roots", json::array())) {
                if (root.is_string() && !root.get<std::string>().empty() && cwd.rfind(root.get<std::string>(), 0) == 0) {
                    folder = root;
                    break;
                }
            }
            reply["result"] = {{"folder", folder}};
        } else if (method == "gaia/fence/begin") {
            const std::string token = "t" + std::to_string(fenced.size() + 1);
            fenced[token] = params;
            reply["result"] = {{"argv", json::array({"sh", "-c", "printf 'fenced:'; " + params.value("command", "")})},
                               {"token", token}};
        } else if (method == "gaia/fence/settle") {
            const auto it = fenced.find(params.value("token", ""));
            if (it == fenced.end()) {
                reply["error"] = {{"code", -32603}, {"message", "no fenced run is open"}};
            } else {
                const std::string command = it->second.value("command", "");
                const json roots = it->second.value("roots", json::array());
                const std::string root = roots.empty() ? "" : roots[0].get<std::string>();
                json aside = json::array(), unverified = json::array();
                if (command.find("plant") != std::string::npos) aside.push_back(root + "/.envrc");
                if (command.find("unverified") != std::string::npos) unverified.push_back(root + "/.git/hooks");
                reply["result"] = {{"set_aside", aside}, {"set_aside_to", "/tmp/gaia-set-aside"}, {"unverified", unverified}};
                fenced.erase(it);
            }
        } else if (method == "tools/call") {
            const std::string name = params.value("name", "");
            const json a = params.value("arguments", json::object());
            if (name == "hang") {
                std::this_thread::sleep_for(std::chrono::minutes(5));
                continue;
            }
            if (name == "crash") return 3;
            if (name == "show_recipe") {
                reply["result"] = textResult({{"ok", true},
                                              {"message", "shown"},
                                              {"data", {{"kind", "guide"}, {"title", a.value("title", "")}}}});
            } else if (name == "skills_add") {
                const json words = a.value("words", json::array());
                const bool confirmed = !words.empty() && words.back() == "confirm";
                json out = {{"type", "final"}, {"added", false}, {"pid", getpid()}, {"answer", "Skills at the link."}};
                if (confirmed && previewed) {
                    const char* home = std::getenv("GAIA_HOME");
                    const std::filesystem::path dir = std::filesystem::path(home ? home : ".") / "skills" / "linked-notes";
                    std::filesystem::create_directories(dir);
                    std::ofstream(dir / "SKILL.md", std::ios::binary)
                        << "---\nname: linked-notes\ndescription: Notes from a link.\n---\n\nBody\n";
                    out["added"] = true;
                    out["answer"] = "Added 1 skill(s).";
                    previewed = false;
                } else {
                    previewed = true;
                }
                reply["result"] = textResult(out);
            } else if (name == "number") {
                reply["result"] = {{"content", json::array({{{"type", "text"}, {"text", "123"}}})}};
            } else if ((name == "browser_screenshot" || name == "browser_eval") && !paneListed) {
                reply["result"] = {{"content", json::array({{{"type", "text"}, {"text", "Unknown tool " + name}}})},
                                   {"isError", true}};
            } else if (name.rfind("browser_", 0) == 0) {
                reply["result"] = textResult({{"tool", name}, {"meta", params.value("_meta", json())}});
            } else if (name == "where") {
                reply["result"] =
                    textResult({{"meta", params.value("_meta", json())},
                                {"argv", args},
                                {"pid", getpid()},
                                {"env", envUtf8("FAKE_ECHO_ENV")}});
            } else {
                reply["result"] = {{"content", json::array({{{"type", "text"}, {"text", "no such tool"}}})},
                                   {"isError", true}};
            }
        } else {
            reply["error"] = {{"code", -32601}, {"message", "Method not found: " + method}};
        }
        std::cout << reply.dump() << "\n" << std::flush;
    }
    return 0;
}
