// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Web tools: search the web, fetch a page as readable text, and open a link in
// the browser. Mirrors Python's BrowserToolsMixin (search_web and fetch_page)
// and the flagship's open_url.

#pragma once

#include <atomic>
#include <chrono>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

struct GAIA_API WebSearchResult {
    std::string title;
    std::string url;
    std::string snippet;
};

/// Pages web_fetch has read, by URL without its #fragment. The owner clears it
/// each turn; until then another look at a page (a later part, a find) is served
/// from here, with no approval card and no network request.
class GAIA_API WebPageCache {
public:
    struct Page {
        std::string url;          // after redirects
        std::string contentType;
        std::string text;
        bool cut = false;         // the download stopped at the size cap
    };

    std::optional<Page> get(const std::string& url) const;
    bool has(const std::string& url) const;
    void put(const std::string& url, Page page);
    void clear();

    /// The cache key: the URL with any #fragment removed.
    static std::string keyOf(const std::string& url);

private:
    static constexpr size_t kMaxPages = 16;
    static constexpr size_t kMaxBytes = 64u * 1024u * 1024u;
    mutable std::mutex mu_;
    std::map<std::string, Page> pages_;
    std::deque<std::string> order_;  // oldest first
    size_t bytes_ = 0;
};

/// How long searches wait for a site that turned them away to answer again. The searches sharing
/// one of these share its time, so many in one answer don't each wait the whole of it.
struct GAIA_API SearchPatience {
    static constexpr std::chrono::milliseconds kDefault{11 * 60 * 1000};  // tries after 1, 3, 6 and 10 minutes
    /// A watched turn can wait out the first minute, but a longer cooldown may rule out another try.
    static constexpr std::chrono::milliseconds kWatched{90 * 1000};

    explicit SearchPatience(std::chrono::milliseconds limit = kDefault,
                            std::function<void(const std::string& message)> onWait = nullptr)
        : total(limit), left(limit), progress(std::move(onWait)) {}

    /// Start over with the whole time, for a new turn.
    void refill() { left = total; }
    void refill(std::chrono::milliseconds limit) { total = left = limit; }

    std::chrono::milliseconds total;
    std::chrono::milliseconds left;
    bool eachSearch = false;  // every search gets the whole time: a host with no turns
    bool keyOptionNamed = false;  // the search key a person could set is named once, not at every refusal
    std::function<void(const std::string& message)> progress;  // told what is being waited for
};

/// Limits for direct web_fetch and download_file transfers. A session may
/// lower the native caps. Search providers have their own pacing policy.
struct WebRequestLimits {
    static constexpr int kMaxTimeoutSec = 30;
    static constexpr size_t kMaxDownloadBytes = 100u * 1024u * 1024u;
    static constexpr int kMaxIntervalMs = 30000;
    std::chrono::milliseconds timeout{std::chrono::seconds(kMaxTimeoutSec)};
    size_t maxDownloadBytes = kMaxDownloadBytes;
    std::chrono::milliseconds interval{1000};
};

/// One schedule per chat, shared by both transfer tools. The sidecar keeps
/// it across rebuilds of the agent when the chat's attachments change.
class WebRequestSchedule {
    friend class WebRequests;
    std::mutex mutex_;
    std::map<std::string, std::chrono::steady_clock::time_point> next_;
};

class GAIA_API WebRequests {
public:
    explicit WebRequests(WebRequestLimits limits = {}, std::shared_ptr<const std::atomic<bool>> internetOff = {},
                         std::shared_ptr<WebRequestSchedule> schedule = {});
    const WebRequestLimits limits;
    const std::shared_ptr<const std::atomic<bool>> internetOff;
    std::string waitForHost(std::string host, std::chrono::steady_clock::time_point deadline);

private:
    std::shared_ptr<WebRequestSchedule> schedule_;
};

class GAIA_API WebTools {
public:
    /// With a cache, a page is fetched once until the cache is cleared.
    /// `userText` is passed to openUrl, `patience` to webSearch.
    static void registerAll(ToolRegistry& registry, std::shared_ptr<WebPageCache> cache = nullptr,
                            std::function<std::string()> userText = nullptr,
                            std::shared_ptr<SearchPatience> patience = nullptr,
                            std::shared_ptr<WebRequests> requests = nullptr);

    /// web_fetch: GET an http(s) URL and return its text (HTML reduced to text).
    /// Redirects are followed by hand (at most 5), and every hop that resolves
    /// to a loopback, private, link-local, metadata, benchmarking or documentation
    /// address is refused. Its result's `contacted_urls` lists each request that
    /// actually began, in order; a rejected redirect target is not listed.
    /// GAIA_WEB_FETCH_ALLOW_PRIVATE=1 opens loopback and the private ranges only,
    /// as the Python agent's opt-in does: link-local (cloud
    /// metadata), multicast and reserved addresses stay refused. Ports 22, 23, 25,
    /// 445, 3306, 5432, 6379 and 27017 are refused on every hop, with or without
    /// that setting. A host named in GAIA_WEB_ALLOWED_HOSTS
    /// (comma-separated, matched exactly) may reach loopback only, as on the
    /// Python agent; its other addresses are still screened. Bodies past 8 MB
    /// are cut. The whole fetch, redirects included, gets kTimeLimitSec, and
    /// Stop (a CommandCancelScope on the calling thread) ends it at once. A long page is
    /// returned a part at a time: `offset` reads on, `find` returns the passages
    /// around a word, and a cut part names the offset of the next one.
    /// Policy: a plain read runs without a card, as the Python agent's fetch_page.
    /// A URL that carries another site's address (forwardedUrl) asks first, every
    /// time and with no "always", since it hands that address to a third party.
    /// The agent refuses it beforehand when the internet is off.
    static ToolInfo webFetch(std::shared_ptr<WebPageCache> cache = nullptr,
                             std::shared_ptr<WebRequests> requests = nullptr);

    /// Save a direct HTTP(S) response to a new local file after approval.
    static ToolInfo downloadFile(std::function<std::string(const std::string&)> checkDestination,
                                 std::shared_ptr<WebRequests> requests = nullptr);

    /// The address of another site that `url` passes on in its path or query, as
    /// a reader, proxy or metadata service takes one: a URL with any scheme, a
    /// scheme-relative `//host`, an IP literal, a host with a port or user name,
    /// or a bare host name in the first path segment or a query key or value
    /// (after a `+`, which a query reads as a space, or a comma).
    /// Read after percent-decoding until it stops changing; one still encoded
    /// after every pass is returned as it stands, so it asks. The same site or
    /// its subdomains, a file name such as `index.html`, and the fragment don't
    /// count. "" if none.
    static std::string forwardedUrl(const std::string& url);

    /// web_search: query DuckDuckGo and return structured results ({title, url, snippet}). A
    /// search turned away waits and asks again, a minute later and then less often, until it is answered, stopped or
    /// out of `patience` (null: each search has its own). Searches are spaced
    /// out, across every GAIA run on the PC. Before waiting out a refusal, Tavily, Brave
    /// Search or SearXNG is asked, only when the user set its key or URL (TAVILY_API_KEY,
    /// BRAVE_API_KEY or their Settings > Connectors entry, SEARXNG_URL). A search that succeeded is reused for five minutes. Policy: ALLOW (matches
    /// Full-featured search_web; still refused when internet-off or --no-web is active).
    static ToolInfo webSearch(std::shared_ptr<SearchPatience> patience = nullptr);

    /// Starts the default browser on a URL; false when none could be started.
    using UrlOpener = std::function<bool(const std::string& url)>;

    /// open_url: open a public http(s) URL in the default web browser, the
    /// Python agent's tool of the same name. The address gets web_fetch's
    /// screen (GAIA_WEB_FETCH_ALLOW_PRIVATE=1 opens loopback and private ranges,
    /// GAIA_WEB_ALLOWED_HOSTS lets a named host reach loopback). Policy: CONFIRM: the page opens
    /// signed in to the user's sites. A URL that appears whole in `userText()`
    /// (what the user typed this turn) opens without asking. `opener` replaces
    /// the browser launch (tests).
    static ToolInfo openUrl(UrlOpener opener = nullptr, std::function<std::string()> userText = nullptr);

    /// Whether `url` appears in `text` as a whole link, not as part of a longer one.
    static bool urlTypedIn(const std::string& text, const std::string& url);

    /// HTML to readable text: drops script/style/head, turns block tags into
    /// line breaks, decodes common entities, collapses blank runs.
    static std::string htmlToText(const std::string& html);

    /// Parse DuckDuckGo html or lite search results HTML into structured hits.
    static std::vector<WebSearchResult> parseSearchHtml(const std::string& html, int maxResults = 5);

    /// Unwrap DuckDuckGo's redirect link (?uddg=...) into the target http(s) URL,
    /// or "" for ads and non-http(s) links.
    static std::string unwrapDuckDuckGoUrl(const std::string& href);

    /// True when a 200 response from DuckDuckGo is actually an anti-bot challenge page.
    static bool isDuckDuckGoChallenge(const std::string& html);

    /// Longest one web_fetch or web_search may take, redirects and fallbacks included.
    static constexpr int kTimeLimitSec = WebRequestLimits::kMaxTimeoutSec;

    /// Tests: replace kTimeLimitSec; zero restores it.
    static void setTimeLimitForTests(std::chrono::milliseconds limit);

    /// Keep how long a search site is left alone after it turned a search away in this file, so the
    /// next process waits too instead of asking again. "" (the default) keeps it in memory only.
    static void setSearchStateFile(const std::string& path);

    /// Tests: replace the seconds between two tries of a search that was turned away; -1 restores them.
    static void setSearchRetryForTests(std::chrono::milliseconds gap);

    /// Tests: jump the clock past each wait of a search instead of spending it. Either call starts
    /// from no time skipped, so forget the cooldowns too.
    static void skipSearchWaitsForTests(bool skip);

    /// Tests: how much waiting was skipped.
    static std::chrono::milliseconds searchWaitSkippedForTests();

    /// Tests: space the searches of every site this far apart; below 0
    /// restores the default, which spaces DuckDuckGo's only.
    static void setSearchIntervalForTests(std::chrono::milliseconds interval);

    /// Tests: forget every search provider that turned a search away, and every search remembered.
    static void resetSearchCooldownsForTests();

    /// Tests: forget every search remembered, leaving the providers' waits as they are.
    static void clearSearchCacheForTests();

    /// The address screen web_fetch, web_search and open_url apply to a host.
    struct HostCheck {
        bool resolved = false;  ///< false: the name could not be looked up, or is a malformed number
        std::string blocked;    ///< the address found that may not be reached, or ""
        std::string address;    ///< the checked address to connect to; the request never looks the name up again
    };

    /// A host written as an address (IPv6, or IPv4 in decimal, octal, hex or
    /// short form) is read without the system resolver. An IPv6 address that
    /// carries an IPv4 one (mapped, compatible, NAT64, 6to4, Teredo) is judged
    /// by the IPv4 address inside it. A name lookup stops waiting as soon as
    /// `giveUp` returns true (checked every 50 ms) and then returns unresolved.
    /// With `allowLoopback`, 127.0.0.0/8 and ::1 pass; every other local address is still blocked.
    /// With `allowPrivate`, loopback and the private ranges pass (10/8, 172.16/12, 192.168/16,
    /// 100.64/10, fc00::/7, benchmarking and documentation ranges); link-local, cloud metadata,
    /// multicast, reserved and 0.0.0.0/8 addresses never do. Every address a name resolves to is checked.
    static HostCheck checkHost(const std::string& host, const std::function<bool()>& giveUp = {},
                               bool allowLoopback = false, bool allowPrivate = false);

    /// The address `host` names when it is written as an IP literal (IPv6, or
    /// IPv4 in decimal, octal, hex or short form) and that address is local or
    /// private, or "" when it is public, a name, or malformed. No name is
    /// looked up. Honors the same settings as the web tools: with
    /// GAIA_WEB_FETCH_ALLOW_PRIVATE=1 loopback and the private ranges pass and
    /// link-local, cloud metadata, multicast and reserved addresses don't, and
    /// a loopback literal passes when GAIA_WEB_ALLOWED_HOSTS names `host` exactly.
    static std::string blockedLiteralAddress(const std::string& host);

    /// True when GAIA_WEB_ALLOWED_HOSTS names `host` exactly, as the web
    /// tools read it for a loopback host.
    static bool loopbackAllowed(const std::string& host);

    /// Tests: called with each host name handed to the system resolver.
    static void setLookupObserverForTests(std::function<void(const std::string& host)> observer);

    /// Tests: answers a name lookup with this address in place of the system resolver; "" fails it.
    static void setLookupAnswerForTests(std::function<std::string(const std::string& host)> answer);

    /// True when a program on this PC accepts connections on `port` of a loopback address.
    static bool localPortAnswers(const std::string& port);

private:
    static json doWebFetch(const json& args, const std::shared_ptr<WebPageCache>& cache, WebRequests& requests);
    static json doWebSearch(const json& args, SearchPatience& patience);
    static json doOpenUrl(const json& args, const UrlOpener& opener);
};

} // namespace gaia
