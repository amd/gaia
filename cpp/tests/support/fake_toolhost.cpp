// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Stands in for `python -m gaia.toolhost` in tests: started as
// `fake_toolhost -m gaia.toolhost --skill <dir> --root <label>`, it speaks MCP on
// stdio like the real host. Its tools:
//   show_recipe  a guide card envelope titled after the `title` argument
//   where        echoes the call's _meta, its own argv and its pid
//   hang         never answers (a test presses Stop)
//   crash        exits without answering
// A skill folder named "refuse-me" is refused at initialize, as the real host
// refuses a skill it can't serve.

#include <cstdlib>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include <nlohmann/json.hpp>

#ifdef _WIN32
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
                                             tool("number")})}};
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
            } else if (name == "number") {
                reply["result"] = {{"content", json::array({{{"type", "text"}, {"text", "123"}}})}};
            } else if (name == "where") {
                reply["result"] =
                    textResult({{"meta", params.value("_meta", json())}, {"argv", args}, {"pid", getpid()}});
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
