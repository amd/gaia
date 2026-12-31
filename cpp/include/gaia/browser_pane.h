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
/// `path` names one window's discovery file; empty reads browserPaneDiscoveryPath().
/// Throws std::runtime_error on malformed JSON or unsupported protocol version.
GAIA_API std::optional<BrowserPaneDiscovery> discoverBrowserPane(const std::string& path = "");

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

/// True when a label names, in any of the UI's languages, an action that can't be undone (e.g. "Delete account",
/// "Place order", "Jetzt kaufen"). Precise enough for links, whose text can be any headline.
GAIA_API bool isIrreversibleBrowserLabel(const std::string& label);

/// The same for a control that acts when pressed, where a bare "Submit", "Send" or "Confirm" counts too.
GAIA_API bool isDestructiveBrowserLabel(const std::string& label);

/// Keep only the most recent browser snapshot tool result in full and compact earlier ones
/// to URL + Title + a short compaction note. Returns the number of compacted messages.
GAIA_API size_t compactBrowserSnapshots(std::vector<Message>& messages);

/// Per-chat session state for driving GAIA desktop's side browser pane.
class GAIA_API BrowserPaneSession {
public:
    static constexpr const char* kBrowserSiteGrantFamily = "browser_site";

    explicit BrowserPaneSession(std::string sessionId,
                                std::shared_ptr<std::atomic<bool>> internetOff = nullptr,
                                std::function<bool()> cancelCheck = nullptr,
                                std::string discoveryPath = "");

    /// Injected JS scripts (exposed for testing and inspection).
    static const char* snapshotScript();
    static const char* findScript();

    const std::string& sessionId() const { return sessionId_; }

    /// Record an origin approved for this session (e.g. after confirmation).
    void allowOrigin(const std::string& origin);
    bool isOriginAllowed(const std::string& origin) const;
    std::vector<std::string> allowedOrigins() const;

    /// Record a site the user let GAIA read inside another page. It is not approval to act there.
    void allowReading(const std::string& origin);
    bool mayRead(const std::string& origin) const;
    std::vector<std::string> readOnlyOrigins() const;

    /// Reveal the chat's browser pane without navigating anywhere yet.
    json showPane();

    /// Open or navigate to `url` in the browser pane and return a compact snapshot.
    json openUrl(const std::string& url);

    /// Why the pane would refuse `url` whoever approves it, or "". Ask before the user is asked.
    std::string openRefusal(const std::string& url) const;

    /// How to get at an embedded page that was not read, for a model that has browser_snapshot.
    static constexpr const char* kFrameSiteHint =
        " If the task needs it, call browser_snapshot with frame_site set to that address, which asks the user first.";

    /// Why browser_snapshot can't read an embedded page from `site`, or "" when the page embeds one.
    std::string frameRefusal(const std::string& site) const;

    /// The web or file address the link `ref` leads to, or "" when it isn't such a link.
    std::string linkTarget(const std::string& ref) const;

    /// Read a compact ref-addressable snapshot of the active tab in the browser pane.
    json snapshot(const std::string& cursorLabel = "");

    /// Let the chat read embedded pages from `site`, and read the active tab with them. Ask the user first.
    json snapshotWithFrame(const std::string& site);

    /// Click an element by snapshot ref ("g1e3") or picked ref ("p1").
    json click(const std::string& ref, const std::string& cursorLabel = "");

    /// Fill text into an element by ref, optionally pressing Enter.
    json type(const std::string& ref, const std::string& text, bool pressEnter = false,
              const std::string& cursorLabel = "");

    /// Upload 1..10 local files to a file input or upload button by ref and return a fresh snapshot.
    json upload(const std::string& ref, const std::vector<std::string>& paths,
                const std::string& cursorLabel = "");

    /// Scroll the active page down or up by `pages` viewports and return a fresh snapshot.
    json scroll(const std::string& direction = "down", double pages = 0.8,
                const std::string& cursorLabel = "");

    /// Run a sequence of browser steps on already-approved origins, stopping cleanly
    /// before any unapproved origin or destructive button label.
    json batch(const json& steps, std::function<bool(const std::string& origin)> isOriginApproved = nullptr);

    /// Search readable text on the active tab.
    json find(const std::string& text);

    /// Go back one entry in the active tab's history and return a snapshot.
    json back();

    /// List open tabs in the browser pane, or switch to `switchTo` tab id.
    json tabs(const std::string& switchTo = "");

    /// Hand the active tab (optionally opening `url` first) to the user for sign-in.
    /// Returns immediately by default (`wait = false`), or polls until Resume/close/cancel/timeout when `wait = true`.
    json waitForLogin(const std::string& reason = "", const std::string& url = "", bool wait = false,
                      int timeoutSec = 180, int pollIntervalMs = 1000);
    json waitForLogin(const std::string& reason, int timeoutSec, int pollIntervalMs = 1000);

    /// True when `(url, title)` and the matching cached snapshot look like an already-signed-in page rather than a login prompt.
    bool isLikelyAlreadySignedInPage(const std::string& url, const std::string& title) const;

    /// Query the active tab's current origin (empty if blank or no page).
    std::string currentOrigin();

    /// The page and its elements as last seen, for telling whether a ref still names the same thing.
    std::string pageState() const;

    /// Accessible label for a ref from the latest snapshot (empty if unknown).
    std::string labelForRef(const std::string& ref) const;

    /// Role for a ref from the latest snapshot (lowercased, empty if unknown).
    std::string roleForRef(const std::string& ref) const;

    /// The words around a ref that shares its label with others on the page, or "".
    std::string contextForRef(const std::string& ref) const;

    /// True if clicking `ref` needs the user's yes every time, whatever they allowed for the site.
    bool isDestructiveRef(const std::string& ref) const;

    /// True if `ref` is in an embedded page from a site other than `site` with no standing grant of its own.
    bool inUngrantedFrame(const std::string& ref, const std::string& site) const;

    /// Why pressing Enter in `ref` needs the user's yes every time, as a sentence for the card, or "".
    std::string enterRisk(const std::string& ref) const;

    /// The approval card's sentence for a browser_click or browser_type call: the element as the latest
    /// snapshot named it, quoted and capped, on the site the desktop app says is open.
    std::string actSummary(const std::string& tool, const json& args);

    /// What this turn's presses sent from the page's site, in words, as the pane last told it.
    json pressed() const { std::lock_guard<std::mutex> lock(mu_); return pressed_; }

    /// Whether the last snapshot showed something its address had not shown before.
    bool pageIsNew() const { std::lock_guard<std::mutex> lock(mu_); return pageIsNew_; }

    /// Why a click or typing can't work until the user opens the GAIA window, or "" when it can.
    std::string windowRefusal() const;

    /// Fast summary for the next turn. A tab the chat may not read shows at most its site.
    std::string activeTabSummary() const noexcept;

    /// Enforce the chat's internet-off policy for a normalized URL.
    void checkInternetPolicy(const std::string& url) const;

    /// Release any unanswered page dialog opened during this turn.
    void releaseDialogsIfTouched();

    /// Run one tool call on the page. A failure says whether the page got it, in "acted" and "uncertain".
    json runStep(const std::function<json()>& step);

    /// Register browser-pane tools on `registry`.
    static void registerTools(ToolRegistry& registry,
                              std::shared_ptr<BrowserPaneSession> session,
                              std::function<bool(const std::string& origin)> isOriginApproved = nullptr,
                              std::function<std::string(const std::string& path)> checkFilePath = nullptr);

    void setOriginGrantCheck(std::function<bool(const std::string& origin)> check);
    void setFilePathCheck(std::function<std::string(const std::string& path)> check);

private:
    struct RefMeta {
        std::string frameId;
        std::string label;
        std::string role;
        std::string href;
        std::string frameOrigin;  // the site the desktop app says it acts as; "" in the main frame or when it has none
        std::string shown;        // the visible text, when `label` says something else
        bool leads = false;       // an <a> with an address, not a script
        std::string whole;        // all its words, when `label` or `shown` had to be cut
        bool field = false;       // holds what the user typed, so Enter can't press it
        std::string context;      // the words around it, when others on the page have its label
    };
    static bool isDestructive(const RefMeta& meta);

    json loginHandoff(const std::string& reason, const std::string& url, bool wait, int timeoutSec,
                      int pollIntervalMs, std::string& lastUrl, std::string& note);
    json postBridge(const std::string& op, const json& body, int timeoutSec = 45, int connectTimeoutSec = 5,
                    bool cancellable = true) const;
    /// Send one step to the page. Throws only when the page was sent nothing.
    json postStep(const std::string& op, const json& body) const;
    json postAct(const json& action, const json& target, const std::vector<std::string>& origins) const;
    /// Answer the "leave this page?" box GAIA's own step opened with "stay". False when there is none.
    bool stayOnUnsavedPage() const;

    /// The page after a step it already got. Never throws: a failure would make the model repeat the step.
    json readAfterStep(const json& reply, const std::string& did);
    std::string requireSessionId() const;
    /// What to show instead of the tab's title and address, or "" if this chat may read them.
    std::string unapprovedTab(const json& tab, const json& listing) const;
    json takeSnapshot(const std::string& cursorLabel = "");
    std::string formatSnapshot(const json& merged) const;
    std::optional<RefMeta> lookupRefMetaLocked(const std::string& ref) const;
    std::vector<std::string> originsToReadLocked() const;
    /// The approved sites, and the site of the frame `target` is in: its step has been approved by now.
    std::vector<std::string> originsToActOnLocked(const std::optional<RefMeta>& target) const;
    std::string findMatchingRefLocked(const RefMeta& target, bool wasDestructive, bool forTyping) const;

    std::string sessionId_;
    std::string discoveryPath_;  // this chat's window; empty = the default
    std::shared_ptr<std::atomic<bool>> internetOff_;
    std::function<bool()> cancelCheck_;
    std::function<bool(const std::string& origin)> isOriginAlwaysAllowed_;
    std::function<std::string(const std::string& path)> checkFilePath_;

    enum class Sent { Nothing, Maybe, All };
    mutable std::atomic<Sent> sent_{Sent::Nothing};
    mutable std::mutex mu_;
    int generation_ = 0;
    std::map<std::string, RefMeta> refMeta_;      // ref -> metadata from latest snapshot
    std::map<std::string, RefMeta> prevRefMeta_;  // ref -> metadata from previous snapshot
    std::string lastSnapshotUrl_;
    std::vector<std::string> unlistedLabels_;  // controls the latest snapshot had no room for
    bool unlistedFull_ = false;                // there were too many of those to name
    std::string lastClickUrl_;
    std::string lastClickSlot_;
    int sameSlotClickStreak_ = 0;
    std::set<size_t> pagesSeen_;  // what lastSnapshotUrl_ has shown, so "+" isn't taken for a toggle
    bool pageIsNew_ = false;
    bool lastClickDestructive_ = false;
    json pressed_ = json::array();
    std::set<std::string> approvedOrigins_;
    std::set<std::string> readOnlyOrigins_;
    bool touched_ = false;
};

} // namespace gaia
