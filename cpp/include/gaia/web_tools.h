// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Web tools: search the web, fetch a page as readable text, and open a link in
// the browser. Mirrors Python's BrowserToolsMixin (search_web and fetch_page)
// and the flagship's open_url.

#pragma once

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

class GAIA_API WebTools {
public:
    /// With a cache, a page is fetched once until the cache is cleared.
    /// `userText` is passed to openUrl.
    static void registerAll(ToolRegistry& registry, std::shared_ptr<WebPageCache> cache = nullptr,
                            std::function<std::string()> userText = nullptr);

    /// web_fetch: GET an http(s) URL and return its text (HTML reduced to text).
    /// Redirects are followed by hand (at most 5), and every hop that resolves
    /// to a loopback, private, link-local or metadata address is refused unless
    /// GAIA_WEB_FETCH_ALLOW_PRIVATE=1. A host named in GAIA_WEB_ALLOWED_HOSTS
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
    static ToolInfo webFetch(std::shared_ptr<WebPageCache> cache = nullptr);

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

    /// web_search: query DuckDuckGo (html endpoint, falling back to lite on
    /// rate-limit/bot-check responses) over a persistent HTTP session with
    /// cookies, jittered exponential backoff, Retry-After support, a
    /// process-wide cooldown gate, a short-TTL result cache, and fallback
    /// providers (Settings > Connectors Tavily / Brave Search, TAVILY_API_KEY,
    /// BRAVE_API_KEY, GAIA_WEB_SEARCH_FALLBACK_URL, SEARXNG_URL). Returns
    /// structured results ({title, url, snippet}). All attempts share one
    /// kTimeLimitSec. Policy: ALLOW (matches Full-featured search_web; still
    /// refused when internet-off or --no-web is active).
    static ToolInfo webSearch();

    /// Starts the default browser on a URL; false when none could be started.
    using UrlOpener = std::function<bool(const std::string& url)>;

    /// open_url: open a public http(s) URL in the default web browser, the
    /// Python agent's tool of the same name. The address gets web_fetch's
    /// screen (GAIA_WEB_FETCH_ALLOW_PRIVATE=1 lifts it, GAIA_WEB_ALLOWED_HOSTS
    /// lets a named host reach loopback). Policy: CONFIRM: the page opens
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
    static constexpr int kTimeLimitSec = 30;

    /// Resilience, pacing, and caching settings for web_search.
    struct SearchPolicy {
        int maxAttempts = 2;
        std::chrono::milliseconds minInterval{1500};
        int burstLimit = 10;
        std::chrono::milliseconds burstWindow{60000};
        std::chrono::milliseconds backoffBase{2000};
        std::chrono::milliseconds backoffCap{20000};
        bool jitter = true;
        std::chrono::milliseconds cacheTtl{300000};
        size_t cacheMaxEntries = 64;
    };

    /// Parse a Retry-After (delta seconds or RFC 7231 HTTP-date) or retry-after-ms header.
    static std::optional<double> parseRetryAfterSeconds(const std::string& retryAfter,
                                                        const std::string& retryAfterMs = "");

    /// Tests: replace kTimeLimitSec; zero restores it.
    static void setTimeLimitForTests(std::chrono::milliseconds limit);

    /// Tests: override web_search pacing/backoff/cache policy (nullopt restores defaults).
    static void setSearchPolicyForTests(std::optional<SearchPolicy> policy);

    /// Tests: clear the process-wide web_search result cache.
    static void clearSearchCacheForTests();

    /// Tests: clear the web_search result cache and reset the process-wide cooldown gate.
    static void resetSearchStateForTests();

    /// The address screen web_fetch, web_search and open_url apply to a host.
    struct HostCheck {
        bool resolved = false;  ///< false: the name could not be looked up, or is a malformed number
        std::string blocked;    ///< the loopback, private, link-local or metadata address found, or ""
        std::string address;    ///< the address to connect to
    };

    /// A host written as an address (IPv6, or IPv4 in decimal, octal, hex or
    /// short form) is read without the system resolver. An IPv6 address that
    /// carries an IPv4 one (mapped, compatible, NAT64, 6to4, Teredo) is judged
    /// by the IPv4 address inside it. A name lookup stops waiting as soon as
    /// `giveUp` returns true (checked every 50 ms) and then returns unresolved.
    /// With `allowLoopback`, 127.0.0.0/8 and ::1 pass; every other local address is still blocked.
    static HostCheck checkHost(const std::string& host, const std::function<bool()>& giveUp = {},
                               bool allowLoopback = false);

    /// Tests: called with each host name handed to the system resolver.
    static void setLookupObserverForTests(std::function<void(const std::string& host)> observer);

private:
    static json doWebFetch(const json& args, const std::shared_ptr<WebPageCache>& cache);
    static json doWebSearch(const json& args);
    static json doOpenUrl(const json& args, const UrlOpener& opener);
};

} // namespace gaia
