// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Optional Playwright tools for clients without a desktop pane. Print runs cannot use a saved login.

#pragma once

#include "python_service.h"
#include <gaia/secrets.h>
#include <gaia/tool_registry.h>
#include <filesystem>

namespace gaia {

inline std::function<void()> registerStandaloneBrowser(ToolRegistry& registry,
                                                       std::function<bool()> unavailable,
                                                       std::function<bool()> privateChat,
                                                       bool anonymousOnly) {
    const auto python = getEnvVar("GAIA_BROWSER_PYTHON");
    if (!std::filesystem::u8path(python).is_absolute()) return {};
    auto host = std::make_shared<PythonService>(python, "gaia.browser_service", 360, unavailable);
    const auto add = [&](const std::string& name, const std::string& description, std::vector<ToolParameter> params) {
        ToolInfo tool;
        tool.name = name;
        tool.description = description;
        tool.parameters = std::move(params);
        tool.usesWorkingFolder = false;
        tool.policy = ToolPolicy::CONFIRM;
        tool.allowAlways = false;
        tool.callback = [name, host, unavailable, privateChat, anonymousOnly](const json& args) -> json {
            if (unavailable()) return {{"status", "error"}, {"error", "An interactive online chat is required"}};
            if (privateChat()) {
                host->clear();
                return {{"status", "error"}, {"error", "Standalone browsing is unavailable in private chats"}};
            }
            // Validate the request even when a model invents arguments
            // which are absent from the public tool schema.
            if (anonymousOnly && args.contains("use_saved_login") && args["use_saved_login"] != false)
                return {{"status", "error"}, {"error", "Saved sign-ins are unavailable in this run"}};
            if (name == "browser_type" && looksLikeCredential(args.value("text", "")))
                return {{"status", "error"}, {"error", anonymousOnly ? "Sign-in requires an interactive chat"
                                                                    : "Sign in by hand with browser_login"}};
            try {
                auto out = host->request(name, args);
                out["status"] = "success";
                return out;
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", e.what()}};
            }
        };
        registry.registerTool(std::move(tool));
    };
    const auto text = ToolParamType::STRING;
    const ToolParameter url{"url", text, true, "Public URL"};
    const ToolParameter site{"site", text, true, "Exact site returned by the previous page operation"};
    const ToolParameter ref{"ref", text, true, "Element reference from the latest snapshot"};
    std::vector<ToolParameter> open{url};
    if (!anonymousOnly) {
        add("browser_sessions", "List saved browser sign-in sites, dates and cookie counts.", {});
        add("browser_login", "Open a visible browser for the user to sign in and save the session encrypted. "
                             "Never ask for passwords or codes.", {url});
        open.push_back({"use_saved_login", ToolParamType::BOOLEAN, false, "Use this site's saved sign-in. Default false."});
    }
    add("browser_open", "Open a page in a fresh browser and return its contents and element refs.", std::move(open));
    add("browser_snapshot", "Read the current page and refresh element references.", {site});
    add("browser_find", "Find text on the current page.", {site, {"text", text, true, "Search terms"}});
    add("browser_click", "Click an element on the current site.", {site, ref});
    add("browser_type", "Fill a non-sensitive field. Never enter credentials.",
        {site, ref, {"text", text, true, "Text to enter"}, {"press_enter", ToolParamType::BOOLEAN, false, "Submit"}});
    add("browser_back", "Go back a page in this browser.", {site});
    return [host] { host->clear(); };
}

}  // namespace gaia
