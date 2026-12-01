// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Native client for GAIA desktop's browser-pane bridge (bridge-server.cjs).
// Speaks loopback HTTP + JSON with the bearer token from the discovery file.

#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

struct BrowserPaneDiscovery {
    int port = 0;
    std::string token;
    int64_t pid = 0;
    int protocol = 0;
};

/// Discovery file path: GAIA_BROWSER_PANE_DISCOVERY if set, else <gaiaHome>/run/browser-pane.json.
GAIA_API std::string browserPaneDiscoveryPath();

/// Read the running desktop app's browser-pane bridge info, or nullopt when absent or dead PID.
/// Throws std::runtime_error on malformed JSON or unsupported protocol version.
GAIA_API std::optional<BrowserPaneDiscovery> discoverBrowserPane();

/// Normalize a user/model URL for the browser pane.
/// Prepends http:// for loopback host:port, https:// for bare public hostnames.
/// Throws std::invalid_argument on empty, file://, or non-http(s) URLs.
GAIA_API std::string normalizeBrowserUrl(const std::string& rawUrl);

/// Canonical origin ("scheme://host[:port]", omitting default 80/443), or "" if invalid.
GAIA_API std::string browserOriginOf(const std::string& url);

/// True when the URL targets localhost, 127.0.0.1, or [::1].
GAIA_API bool isLoopbackBrowserUrl(const std::string& url);

/// Wrap untrusted page text so injected instructions cannot masquerade as system prompts.
GAIA_API std::string fenceBrowserPage(const std::string& url, const std::string& title, const std::string& body);

/// Per-chat session state for driving GAIA desktop's side browser pane.
class GAIA_API BrowserPaneSession {
public:
    explicit BrowserPaneSession(std::string sessionId,
                                std::shared_ptr<std::atomic<bool>> internetOff = nullptr,
                                std::function<bool()> cancelCheck = nullptr);

    const std::string& sessionId() const { return sessionId_; }

    /// Record an origin approved for this session (e.g. after confirmation).
    void allowOrigin(const std::string& origin);
    bool isOriginAllowed(const std::string& origin) const;
    std::vector<std::string> allowedOrigins() const;

    /// Reveal the chat's browser pane without navigating anywhere yet.
    json showPane();

    /// Open or navigate to `url` in the browser pane and return a compact snapshot.
    json openUrl(const std::string& url);

    /// Read a compact ref-addressable snapshot of the active tab in the browser pane.
    json snapshot();

    /// Click an element by snapshot ref ("g1e3") or picked ref ("p1").
    json click(const std::string& ref);

    /// Fill text into an element by ref, optionally pressing Enter.
    json type(const std::string& ref, const std::string& text, bool pressEnter = false);

    /// Search readable text on the active tab.
    json find(const std::string& text);

    /// Go back one entry in the active tab's history and return a snapshot.
    json back();

    /// List open tabs in the browser pane, or switch to `switchTo` tab id.
    json tabs(const std::string& switchTo = "");

    /// Query the active tab's current origin (empty if blank or no page).
    std::string currentOrigin();

    /// Release any unanswered page dialog opened during this turn.
    void releaseDialogsIfTouched();

    /// Register all 7 browser-pane tools on `registry`.
    static void registerTools(ToolRegistry& registry, std::shared_ptr<BrowserPaneSession> session);

private:
    json postBridge(const std::string& op, const json& body);
    std::string requireSessionId() const;
    void checkInternetPolicy(const std::string& url) const;
    json takeSnapshotUnlocked();
    std::string formatSnapshot(const json& merged) const;

    std::string sessionId_;
    std::shared_ptr<std::atomic<bool>> internetOff_;
    std::function<bool()> cancelCheck_;

    mutable std::mutex mu_;
    int generation_ = 0;
    std::map<std::string, std::string> frameByRef_;  // ref -> frameId ("" for main frame)
    std::set<std::string> approvedOrigins_;
    bool touched_ = false;
};

} // namespace gaia
