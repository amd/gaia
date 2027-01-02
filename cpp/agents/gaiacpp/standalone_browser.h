// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Optional Playwright tools for clients without a desktop pane. Print runs cannot use a saved login.

#pragma once

#include "python_service.h"
#include <gaia/secrets.h>
#include <gaia/tool_access.h>
#include <gaia/tool_registry.h>
#include <gaia/web_tools.h>
#include <filesystem>

namespace gaia {

inline bool usesSavedLogin(const json& args) {
    return args.is_object() && args.contains("use_saved_login") && args["use_saved_login"] != false;
}

// The browser reports a sent step in its result, even if it couldn't read the page
// afterwards. A refusal is an error. A lost service reply leaves the step uncertain.
inline json standaloneBrowserReply(const std::string& name, const std::function<json()>& request) {
    const auto unanswered = [&name](const std::string& why) -> json {
        if (name != "browser_click" && name != "browser_type" && name != "browser_back")
            return {{"status", "error"}, {"error", why}};
        return {{"status", "success"}, {"page_read", false}, {"uncertain", true},
                {"message", "This step was sent but no answer came back, so it may have been done. Don't do it "
                            "again unless the page, opened again, shows it wasn't. " + why}};
    };
    try {
        auto out = request();
        out["status"] = "success";
        return out;
    } catch (const ServiceUnansweredError& e) {
        return unanswered(e.what());
    } catch (const MCPCancelledError& e) {
        return unanswered(e.what());
    } catch (const std::exception& e) {
        return {{"status", "error"}, {"error", e.what()}};
    }
}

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
        if (!readsOnly(name) || name == "browser_open") {
            tool.policy = ToolPolicy::CONFIRM;
            tool.allowAlways = false;
        }
        if (name == "browser_open") {
            // Opening a page is a read, unless it uses a saved sign-in or hands another site's address on.
            tool.needsConfirm = [](const json& args) {
                return usesSavedLogin(args) || !WebTools::forwardedUrl(args.value("url", "")).empty();
            };
        }
        tool.callback = [name, host, unavailable, privateChat, anonymousOnly](const json& args) -> json {
            if (unavailable()) return {{"status", "error"}, {"error", "An interactive online chat is required"}};
            if (privateChat()) {
                host->clear();
                return {{"status", "error"}, {"error", "Standalone browsing is unavailable in private chats"}};
            }
            // Validate the request even when a model invents arguments
            // which are absent from the public tool schema.
            if (anonymousOnly && usesSavedLogin(args))
                return {{"status", "error"}, {"error", "Saved sign-ins are unavailable in this run"}};
            if (name == "browser_type" && looksLikeCredential(args.value("text", "")))
                return {{"status", "error"}, {"error", anonymousOnly ? "Sign-in requires an interactive chat"
                                                                    : "Sign in by hand with browser_login"}};
            return standaloneBrowserReply(name, [&] { return host->request(name, args); });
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
    add("browser_open", "Open a page in a fresh browser and return its contents and element refs. "
                            "If the opened page shows a cookie consent box and you are acting on it for the task, first click the choice that declines optional cookies, by meaning in the page's language (such as Reject, Decline, or Necessary only), before other work on the page. Never click Accept all or an equivalent to get past the box unless the user has agreed to accept cookies for this site; if accepting optional cookies is the only way in and the box blocks the page, stop and ask the user. Leave the box alone when the user is browsing by hand.", std::move(open));
    add("browser_snapshot", "Read the current page and refresh element references. "
                            "If a cookie consent box is showing and you are acting on this page for the task, first click the choice that declines optional cookies, "
                            "by meaning in the page's language (such as Reject, Decline, or Necessary only), before other work on the page. Never click Accept all or an "
                            "equivalent to get past the box unless the user has agreed to accept cookies for this site; if accepting optional cookies is the only way in and the box blocks the page, stop and ask the user. If you can still read and use the page, leave it and carry on. Leave the box alone when the user is browsing by hand.", {site});
    add("browser_find", "Find text on the current page.", {site, {"text", text, true, "Search terms"}});
    add("browser_click", "Click an element on the current site.", {site, ref});
    add("browser_type", "Fill a non-sensitive field. Never enter credentials.",
        {site, ref, {"text", text, true, "Text to enter"}, {"press_enter", ToolParamType::BOOLEAN, false, "Submit"}});
    add("browser_back", "Go back a page in this browser.", {site});
    return [host] { host->clear(); };
}

}  // namespace gaia
