// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Web tools: search the web, fetch a page as readable text, and open a link in
// the browser. Mirrors Python's BrowserToolsMixin (search_web and fetch_page)
// and the flagship's open_url.

#pragma once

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
    static void registerAll(ToolRegistry& registry, std::shared_ptr<WebPageCache> cache = nullptr);

    /// web_fetch: GET an http(s) URL and return its text (HTML reduced to text).
    /// Redirects are followed by hand (at most 5), and every hop that resolves
    /// to a loopback, private, link-local or metadata address is refused unless
    /// GAIA_WEB_FETCH_ALLOW_PRIVATE=1. Bodies past 8 MB are cut. A long page is
    /// returned a part at a time: `offset` reads on, `find` returns the passages
    /// around a word, and a cut part names the offset of the next one.
    /// Policy: ALLOW, as the Python agent's fetch_page: it runs without a card.
    /// The agent refuses it beforehand when the internet is off.
    static ToolInfo webFetch(std::shared_ptr<WebPageCache> cache = nullptr);

    /// web_search: query DuckDuckGo (html endpoint, falling back to lite on
    /// rate-limit/bot-check responses) and return structured results
    /// ({title, url, snippet}). Policy: ALLOW (matches Full-featured search_web;
    /// still refused when internet-off or --no-web is active).
    static ToolInfo webSearch();

    /// download_file: save an http(s) URL as a file, as Full-featured's download_file does. The
    /// address and redirect rules are web_fetch's; at most 100 MB; an existing file is never
    /// replaced. `checkTarget` answers a refusal for a path the file may not go to ("" when it
    /// may), first for the folder before any request and then for the final file;
    /// `beforeWrite` runs just before the file is created (undo); `defaultFolder` names the
    /// folder used when the call names none (unset: Downloads). Policy: CONFIRM.
    static ToolInfo downloadFile(std::function<std::string(const std::string&)> checkTarget = nullptr,
                                 std::function<void(const std::string&)> beforeWrite = nullptr,
                                 std::function<std::string()> defaultFolder = nullptr);

    /// The name a download is saved under: Content-Disposition's, else the URL's last part,
    /// reduced to one safe file name ("download" when nothing is left).
    static std::string downloadName(const std::string& contentDisposition, const std::string& url);

    /// The folder a download_file call saves in: its save_to with a leading ~ expanded, else
    /// `defaultFolder` (unset: the Downloads folder); "" when neither is known.
    static std::string downloadFolder(const json& args, const std::function<std::string()>& defaultFolder = nullptr);

    /// Where a download goes when no folder is named: the user's Downloads folder.
    static std::string defaultDownloadFolder();

    /// Starts the default browser on a URL; false when none could be started.
    using UrlOpener = std::function<bool(const std::string& url)>;

    /// open_url: open a public http(s) URL in the default web browser, the
    /// Python agent's tool of the same name. The address gets web_fetch's
    /// screen (GAIA_WEB_FETCH_ALLOW_PRIVATE=1 lifts it). Policy: ALLOW, as on
    /// the Python agent. `opener` replaces the browser launch (tests).
    static ToolInfo openUrl(UrlOpener opener = nullptr);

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

private:
    static json doWebFetch(const json& args, const std::shared_ptr<WebPageCache>& cache);
    static json doWebSearch(const json& args);
    static json doOpenUrl(const json& args, const UrlOpener& opener);
};

} // namespace gaia
