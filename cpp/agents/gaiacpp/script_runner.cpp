// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia_agent.h"

#include <algorithm>
#include <filesystem>
#include <map>

namespace gaia {
namespace {
// The runner never interpolates shell syntax. Use a conservative common
// subset for cmd.exe and POSIX shells. Structured inputs belong in files.
bool scriptWord(const std::string& word) {
    return word.size() <= 512 &&
           word.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-. /:=+,@") == word.npos;
}

bool scriptPath(const std::string& path) {
    if (path.empty() || path.size() > 240 || !scriptWord(path) || path.front() == '/' ||
        path.find(':') != path.npos) return false;
    for (const auto& part : std::filesystem::u8path(path)) {
        const auto s = part.u8string();
        if (s.empty() || s == "." || s == ".." || s.back() == ' ' || s.back() == '.') return false;
    }
    return true;
}
}  // namespace

void GaiaAgent::registerScriptRunner() {
    ToolInfo run;
    run.name = "run_script";
    run.description =
        "Run an existing Python, Node.js, Ruby, Bash or PowerShell script in the active shell folder. "
        "Write or edit the file with the file tools. Check exit_code, test on examples and reuse the file. "
        "Uses ordinary shell permissions. Pass data in files or literal arguments.";
    run.parameters = {
        {"path", ToolParamType::STRING, true, "Relative script path, e.g. tools/reconcile.py."},
        {"args", ToolParamType::ARRAY, false, "Up to 32 literal string arguments. No shell syntax.",
         json{{"type", "array"}, {"items", {{"type", "string"}}}}},
        {"timeout_ms", ToolParamType::INTEGER, false, "Time limit in milliseconds, up to 600000."}
    };
    // There is no second permission implementation here. Like learned read
    // sequences, dispatch through the native tool path including workspace,
    // policy, confirmation, cancellation, output limits and usage receipts.
    run.policy = ToolPolicy::ALLOW;
    run.atomic = true;
    run.usesWorkingFolder = false;
    run.callback = [this](const json& args) -> json {
        if (!featureAvailable("bash_execute") || !featureAvailable("file_read") || isCancelled())
            return {{"error", "Script execution needs both file and shell access."}};
        if (!args.contains("path") || !args["path"].is_string())
            return {{"error", "Supply a script path."}};
        auto path = args["path"].get<std::string>();
        while (path.rfind("./", 0) == 0) path.erase(0, 2);
        if (!scriptPath(path)) return {{"error", "Use a simple relative script path inside the current folder."}};
        namespace fs = std::filesystem;
        static const std::map<std::string, std::string> runners = {
#ifdef _WIN32
            {".py", "python"},
#else
            {".py", "python3"},
#endif
            {".js", "node"}, {".mjs", "node"}, {".cjs", "node"}, {".rb", "ruby"},
            {".sh", "bash"}, {".ps1", "pwsh -NoProfile -NonInteractive -File"}};
        const auto runner = runners.find(fs::u8path(path).extension().u8string());
        if (runner == runners.end()) return {{"error", "Use .py, .js, .mjs, .cjs, .rb, .sh or .ps1."}};
        const auto here = fs::u8path(shellFolderNow());
        if (!here.is_absolute()) return {{"error", "The active shell folder is unknown."}};
        auto file = here;
        for (const auto& part : fs::u8path(path)) {
            file /= part;
            std::error_code ec;
            if ((workspace_ && !workspace_->checkPath(file.u8string()).empty()) ||
                fs::is_symlink(fs::symlink_status(file, ec)) || ec)
                return {{"error", "Script path is absent, linked or outside the workspace."}};
        }
        std::error_code ec;
        if (!fs::is_regular_file(file, ec) || ec) return {{"error", "The script must be a regular file."}};
        std::string command = runner->second + " \"./" + path + "\"";
        if (args.contains("args")) {
            if (!args["args"].is_array() || args["args"].size() > 32)
                return {{"error", "Expected at most 32 arguments."}};
            for (const auto& item : args["args"]) {
                if (!item.is_string() || !scriptWord(item.get_ref<const std::string&>()))
                    return {{"error", "Use plain arguments without shell syntax. Put complex inputs in a data file."}};
                command += " \"" + item.get<std::string>() + "\"";
            }
        }
        if (command.size() > 4096) return {{"error", "Use a data file for longer inputs."}};
        json call = {{"command", command}, {"description", "Run " + path}};
        if (args.contains("timeout_ms")) {
            const auto& ms = args["timeout_ms"];
            if (!ms.is_number_integer() || ms < 1 || ms > 600000)
                return {{"error", "timeout_ms must be an integer from 1 to 600000."}};
            call["timeout_ms"] = ms;
        }
        auto result = runToolForTurn("bash_execute", call);
        if (result.is_object() && result.contains("exit_code") && result["exit_code"] != 0 &&
            !result.contains("error")) {
            result["error"] = "Script failed. Address the reported problem before reusing it.";
        }
        return result;
    };
    toolRegistry().registerTool(std::move(run));
}
}  // namespace gaia
