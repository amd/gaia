// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Reducing a fetched page to text: what entities decode to, and that the work
// grows in step with the page whatever the page holds.

#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <cctype>
#include <cstdint>
#include <initializer_list>
#include <random>
#include <string>
#include <utility>
#include <vector>

#include <gaia/web_tools.h>

#include "html_text.h"

using namespace gaia;
using gaia::detail::htmlPageText;

namespace {

constexpr size_t kKb = 1024;
constexpr size_t kMb = 1024 * 1024;

std::string repeated(const std::string& unit, size_t bytes) {
    std::string page;
    page.reserve(bytes + unit.size());
    while (page.size() < bytes) page += unit;
    return page;
}

template <typename Fn>
long long bestMicros(Fn&& fn, int runs) {
    long long best = -1;
    for (int r = 0; r < runs; ++r) {
        const auto t0 = std::chrono::steady_clock::now();
        fn();
        const long long us =
            std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now() - t0).count();
        if (best < 0 || us < best) best = us;
    }
    return best;
}

// Times `reduce` on a page built by `make` at 256 KB, 1 MB and 8 MB. Each step up must cost
// about as many times more as the page grew; work that grows with the square costs that squared.
// The floors keep a page that costs next to nothing from being judged on timer and allocator noise.
template <typename Make, typename Reduce>
void expectLinear(const std::string& what, Make&& make, Reduce&& reduce) {
    const auto cost = [&](size_t bytes, int runs) {
        const std::string page = make(bytes);
        return bestMicros([&] { reduce(page); }, runs);
    };
    const long long quarter = (std::max)(5000LL, cost(256 * kKb, 3));
    const long long one = cost(kMb, 3);
    ASSERT_LT(one, quarter * 10) << what << ": 256 KB took " << quarter << " us and 1 MB took " << one
                                 << " us; four times the page must not cost ten times the work";
    const long long eight = cost(8 * kMb, 2);
    EXPECT_LT(eight, (std::max)(50000LL, one) * 24)
        << what << ": 1 MB took " << one << " us and 8 MB took " << eight
        << " us; eight times the page must not cost twenty-four times the work";
}

void expectLinearText(const std::string& unit) {
    expectLinear(
        "htmlToText on repeated '" + unit + "'", [&](size_t bytes) { return repeated(unit, bytes); },
        [](const std::string& page) {
            volatile size_t sink = WebTools::htmlToText(page).size();
            (void)sink;
        });
}

void expectLinearSearch(const std::string& what, const std::string& unit, const std::string& tail) {
    expectLinear(
        "parseSearchHtml on " + what, [&](size_t bytes) { return repeated(unit, bytes) + tail; },
        [](const std::string& page) {
            volatile size_t sink = WebTools::parseSearchHtml(page, 10).size();
            (void)sink;
        });
}

// A plain, one-step-at-a-time HTML-to-text reduction the library's must agree with on every input.
namespace reference {

void replaceAll(std::string& s, const std::string& from, const std::string& to) {
    size_t pos = 0;
    while ((pos = s.find(from, pos)) != std::string::npos) {
        s.replace(pos, from.size(), to);
        pos += to.size();
    }
}

void appendUtf8(std::string& out, uint32_t cp) {
    if (cp == 0 || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return;
    if (cp < 0x80) {
        out.push_back(static_cast<char>(cp));
    } else if (cp < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    }
}

std::string decodeEntities(std::string s) {
    for (const auto& [ent, rep] : std::initializer_list<std::pair<const char*, const char*>>{
             {"&nbsp;", " "},
             {"&lt;", "<"},
             {"&gt;", ">"},
             {"&quot;", "\""},
             {"&#39;", "'"},
             {"&apos;", "'"},
             {"&mdash;", "\xE2\x80\x94"},
             {"&ndash;", "\xE2\x80\x93"},
             {"&hellip;", "\xE2\x80\xA6"},
             {"&lsquo;", "\xE2\x80\x98"},
             {"&rsquo;", "\xE2\x80\x99"},
             {"&ldquo;", "\xE2\x80\x9C"},
             {"&rdquo;", "\xE2\x80\x9D"}}) {
        replaceAll(s, ent, rep);
    }
    std::string out;
    for (size_t i = 0; i < s.size();) {
        if (s[i] == '&' && i + 3 < s.size() && s[i + 1] == '#') {
            const size_t semi = s.find(';', i + 2);
            if (semi != std::string::npos && semi - i <= 10) {
                const bool hex = s[i + 2] == 'x' || s[i + 2] == 'X';
                const size_t start = i + (hex ? 3 : 2);
                bool ok = start < semi;
                uint32_t cp = 0;
                for (size_t k = start; k < semi && ok; ++k) {
                    const unsigned char c = static_cast<unsigned char>(s[k]);
                    uint32_t d = 0;
                    if (c >= '0' && c <= '9') d = c - '0';
                    else if (hex && c >= 'a' && c <= 'f') d = 10 + (c - 'a');
                    else if (hex && c >= 'A' && c <= 'F') d = 10 + (c - 'A');
                    else ok = false;
                    cp = cp * (hex ? 16u : 10u) + d;
                    if (cp > 0x10FFFF) ok = false;
                }
                if (ok && cp > 0) {
                    appendUtf8(out, cp);
                    i = semi + 1;
                    continue;
                }
            }
        }
        out.push_back(s[i++]);
    }
    replaceAll(out, "&amp;", "&");
    return out;
}

std::string htmlToText(const std::string& html) {
    std::string low = html;
    for (char& c : low) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    std::string out;
    size_t i = 0;
    while (i < html.size()) {
        if (html[i] != '<') {
            out.push_back(html[i++]);
            continue;
        }
        bool skipped = false;
        for (const char* tag : {"script", "style", "head", "noscript", "svg"}) {
            const std::string open = std::string("<") + tag;
            if (low.compare(i, open.size(), open) == 0) {
                const char next = i + open.size() < low.size() ? low[i + open.size()] : '>';
                if (next != '>' && !std::isspace(static_cast<unsigned char>(next))) continue;
                const std::string closing = std::string("</") + tag;
                size_t close = low.find(closing, i);
                while (close != std::string::npos && close + closing.size() < low.size() &&
                       std::string("> \t\n\v\f\r/").find(low[close + closing.size()]) == std::string::npos) {
                    close = low.find(closing, close + 1);
                }
                if (close == std::string::npos && std::string(tag) == "head") break;
                const size_t end = close == std::string::npos ? std::string::npos : low.find('>', close);
                i = end == std::string::npos ? html.size() : end + 1;
                skipped = true;
                break;
            }
        }
        if (skipped) continue;
        const size_t end = html.find('>', i);
        if (end == std::string::npos) break;
        std::string tag = low.substr(i + 1, end - i - 1);
        if (!tag.empty() && tag[0] == '/') tag.erase(0, 1);
        const std::string name = tag.substr(0, tag.find_first_of(" \t\r\n/"));
        for (const char* block : {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table",
                                  "section", "article", "ul", "ol", "pre"}) {
            if (name == block) {
                out.push_back('\n');
                break;
            }
        }
        if (name == "td" || name == "th") out.push_back('\t');
        i = end + 1;
    }
    out = decodeEntities(std::move(out));
    std::string clean;
    int newlines = 0;
    for (char c : out) {
        if (c == '\r') continue;
        if (c == '\n') {
            while (!clean.empty() && (clean.back() == ' ' || clean.back() == '\t')) clean.pop_back();
            if (++newlines <= 2) clean.push_back('\n');
            continue;
        }
        if ((c == ' ' || c == '\t') && newlines > 0) continue;
        if (c == ' ' && !clean.empty() && clean.back() == ' ') continue;
        newlines = 0;
        clean.push_back(c);
    }
    const size_t first = clean.find_first_not_of(" \n\t");
    return first == std::string::npos ? std::string() : clean.substr(first);
}

} // namespace reference

} // namespace

TEST(WebText, APageWithoutAClosingHeadTagKeepsItsText) {
    const std::string open = "<html><head><title>T</title><style>p{}</style><body><header>Top</header><p>Body text</p>";
    const std::string text = WebTools::htmlToText(open);
    EXPECT_NE(text.find("Body text"), std::string::npos) << text;
    EXPECT_NE(text.find("Top"), std::string::npos) << text;
    EXPECT_EQ(text.find("p{}"), std::string::npos) << text;
    EXPECT_EQ(WebTools::htmlToText("<head><title>T</title></head ><body><header>Top</header>Body"), "TopBody");
    EXPECT_EQ(WebTools::htmlToText("<svg><svgx></svgx>shape</svg>after"), "after");
}

TEST(WebText, DecodesTheLongestNumericEntities) {
    const std::string top = "\xF4\x8F\xBF\xBF";  // U+10FFFF
    EXPECT_EQ(WebTools::htmlToText("a&#x10FFFF;b"), "a" + top + "b");
    EXPECT_EQ(WebTools::htmlToText("a&#X10ffff;b"), "a" + top + "b");
    EXPECT_EQ(WebTools::htmlToText("a&#1114111;b"), "a" + top + "b");
    // One leading zero is the longest form that still decodes.
    EXPECT_EQ(WebTools::htmlToText("a&#x010FFFF;b"), "a" + top + "b");
    EXPECT_EQ(WebTools::htmlToText("a&#01114111;b"), "a" + top + "b");
    EXPECT_EQ(WebTools::htmlToText("a&#00000065;b"), "aAb");
}

TEST(WebText, LeavesNumericEntitiesPastTheLongestFormAsWritten) {
    for (const std::string& raw : {std::string("&#x0010FFFF;"), std::string("&#001114111;"),
                                   std::string("&#000000065;"), std::string("&#x110000;"), std::string("&#1114112;"),
                                   std::string("&#") + std::string(1000, '0') + "65;",
                                   std::string("&#x") + std::string(100000, '0') + "41;"}) {
        EXPECT_EQ(WebTools::htmlToText("a" + raw + "b"), "a" + raw + "b") << raw.substr(0, 40);
    }
}

TEST(WebText, LeavesMalformedNumericEntitiesAsWritten) {
    for (const char* raw : {"&#;", "&#x;", "&#", "&#x", "&#6", "&#65", "&#x41", "&#12a;", "&#xZZ;", "&#0;", "&# 65;",
                            "&#-65;", "&#65 ;"}) {
        EXPECT_EQ(WebTools::htmlToText(std::string("a") + raw), std::string("a") + raw) << raw;
        EXPECT_EQ(WebTools::htmlToText(std::string("a") + raw + " b"), std::string("a") + raw + " b") << raw;
    }
    // The first ';' ends the candidate, so a later valid entity still decodes.
    EXPECT_EQ(WebTools::htmlToText("a&#&#65;b"), "a&#Ab");
    EXPECT_EQ(WebTools::htmlToText("a&#x;&#x41;b"), "a&#x;Ab");
    EXPECT_EQ(WebTools::htmlToText("a&#65;"), "aA");
    EXPECT_EQ(WebTools::htmlToText("&#65;&#66;&#67;"), "ABC");
}

TEST(WebText, DecodesNamedEntitiesOnlyWhenComplete) {
    EXPECT_EQ(WebTools::htmlToText("a&hellip;b"), "a\xE2\x80\xA6" "b");
    EXPECT_EQ(WebTools::htmlToText("a&mdash;b&ndash;c"), "a\xE2\x80\x94" "b\xE2\x80\x93" "c");
    EXPECT_EQ(WebTools::htmlToText("&lsquo;a&rsquo; &ldquo;b&rdquo;"),
              "\xE2\x80\x98" "a\xE2\x80\x99 \xE2\x80\x9C" "b\xE2\x80\x9D");
    EXPECT_EQ(WebTools::htmlToText("1 &lt; 2 &gt; 0 &quot;q&quot; &apos;s&#39; a&nbsp;b &amp; c"),
              "1 < 2 > 0 \"q\" 's' a b & c");
    for (const char* raw : {"&hellip", "&hellipx;", "&hellip ;", "&HELLIP;", "&lt", "&nbsp", "&amp", "&unknown;", "&;",
                            "&"}) {
        EXPECT_EQ(WebTools::htmlToText(std::string("a") + raw + " b"), std::string("a") + raw + " b") << raw;
    }
    // '&amp;' decodes last and only once.
    EXPECT_EQ(WebTools::htmlToText("a&amp;lt;b"), "a&lt;b");
    EXPECT_EQ(WebTools::htmlToText("a&amp;#65;b"), "a&#65;b");
    EXPECT_EQ(WebTools::htmlToText("a&amp;amp;b"), "a&amp;b");
}

TEST(WebText, DecodesAPageOfNothingButEntities) {
    const size_t count = 200000;
    EXPECT_EQ(WebTools::htmlToText(repeated("&lt;", 4 * count)), std::string(count, '<'));
    EXPECT_EQ(WebTools::htmlToText(repeated("&amp;", 5 * count)), std::string(count, '&'));
    EXPECT_EQ(WebTools::htmlToText(repeated("&#65;", 5 * count)), std::string(count, 'A'));
    EXPECT_EQ(WebTools::htmlToText(repeated("&#", 2 * count)), repeated("&#", 2 * count));
}

TEST(WebText, ATableRowStaysOnOneLineAndLayoutCellsKeepTheirParagraphs) {
    EXPECT_EQ(htmlPageText("<table>\n<tr>\n<td>a<br>b</td>\n<td></td>\n<td><b>c</b>d\n</td>\n</tr>\n<tr><td>e<td>f</table>g"),
              "a b\t\tcd\n\ne\tf\ng");
    const std::string paragraph(600, 'x');
    EXPECT_EQ(htmlPageText("<table><tr><td><p>" + paragraph + "</p><p>" + paragraph + "</p></td></tr></table>"),
              paragraph + "\n\n" + paragraph + "\n\n");
}

TEST(WebText, CodeInAShortTableCellKeepsItsLineBreaks) {
    const auto page = htmlPageText("<table><tr><td class='lines'><pre>1\n2</pre></td>"
                                   "<td><PRE class='code'><code>npm install foo\nnpm run build</code></PRE></td>"
                                   "</tr></table>");
    EXPECT_NE(page.find("npm install foo\nnpm run build"), std::string::npos) << page;
}

TEST(WebText, SectionsAndWordsAfterAnUnclosedTableStayApart) {
    EXPECT_EQ(htmlPageText("<header>Acme Bank</header><nav>Home</nav><main>Fees</main>"
                           "<details><summary>Opening hours</summary>Monday</details>"),
              "Acme Bank\n\nHome\n\nFees\n\nOpening hours\nMonday\n");
    EXPECT_EQ(htmlPageText("<table><tr><td>a</td><p>hello big world</p>"), "a\nhello big world\n");
}

TEST(WebText, SavedPagesCanRequestTheTitleSeparatelyEvenWithoutHeadTags) {
    std::string title;
    EXPECT_EQ(htmlPageText("<meta content='<title>ignored</title>'><title>News &amp; notes</title><body>Story</body>",
                           false, &title), "Story");
    EXPECT_EQ(title, "News & notes");
    EXPECT_EQ(htmlPageText("<body>More</body>", false, &title), "More");
    EXPECT_TRUE(title.empty());
    EXPECT_EQ(htmlPageText("<head><title>News</title></head><body>Story</body>"), "Story");
}

TEST(WebText, BrokenMarkupKeepsThePagesText) {
    EXPECT_EQ(htmlPageText("if a < b & c > d <b>then</b>"), "if a < b & c > d then");
    EXPECT_EQ(htmlPageText("<p title='it never closes>text</p>more"), "text\nmore");
    EXPECT_EQ(htmlPageText("a<!-- never closed <p>text"), "atext");
    EXPECT_EQ(htmlPageText("a<svg width=1 />b<svg><path>c<p>d"), "abc\nd");
    EXPECT_EQ(htmlPageText("a<script src='x'/>b</script>c"), "ac");
    EXPECT_EQ(htmlPageText("a<script src='x'/>b<h:p>c</h:p><![CDATA[1 < 2 &amp;]]>", true), "ab\nc\n1 < 2 &amp;");
    EXPECT_EQ(htmlPageText("<h:script>init()</h:script><h:style>p { color: red }</h:style><h:p>Fees</h:p>", true),
              "Fees\n");
    EXPECT_EQ(htmlPageText("Caf&eacute; &pound;5 &deg;C co&shy;op &bogus; &amp;eacute;"),
              "Caf\xC3\xA9 \xC2\xA3" "5 \xC2\xB0" "C coop &bogus; &eacute;");
}

TEST(WebText, PrefixedContainersCloseOnlyWithTheirOwnNameAndOnlyOnce) {
    EXPECT_EQ(htmlPageText("a<x:svg>hidden</y:svg>still hidden</X:SVG>b<x:svg>visible", true), "abvisible");
    const std::string partial = htmlPageText("<x:svg>keep</x:svgTitle><y:svg>hidden</y:svg >tail", true);
    EXPECT_NE(partial.find("keep"), std::string::npos);
    EXPECT_EQ(partial.find("hidden"), std::string::npos);
    EXPECT_NE(partial.find("tail"), std::string::npos);
}

TEST(WebText, PageWorkGrowsInStepWithThePage) {
    expectLinear(
        "XHTML with different namespace prefixes",
        [](size_t bytes) {
            std::string page;
            page.reserve(bytes + 32);
            for (size_t n = 0; page.size() < bytes; ++n) page += "<p" + std::to_string(n) + ":svg>";
            return page;
        },
        [](const std::string& page) {
            volatile size_t sink = htmlPageText(page, true).size();
            (void)sink;
        });
    if (HasFatalFailure()) return;
    for (const char* unit : {"<", "<a ", "<!--", "<script></scripty", "<svg></svgx", "<template></temp", "<p class=\"",
                             "<a b='\"", "a='", "<td>", "<td>x<p>", "<table><tr><td>", "<![CDATA[", "&eacute;",
                             "<title>"}) {
        for (const bool xhtml : {false, true}) {
            expectLinear(
                "htmlPageText on repeated '" + std::string(unit) + "'",
                [&](size_t bytes) { return repeated(unit, bytes); },
                [xhtml](const std::string& page) {
                    std::string title;
                    volatile size_t sink = htmlPageText(page, xhtml, &title).size();
                    (void)sink;
                });
            if (HasFatalFailure()) return;
        }
    }
}

TEST(WebText, EntityWorkGrowsInStepWithThePage) {
    for (const char* unit : {"&#", "&#x", "&#1234567", "&#x10FFFF", "&#65;", "&lt;", "&amp;", "&hellip;", "&nbsp",
                             "&hellip", "&", "&amp;lt;", "&;"}) {
        expectLinearText(unit);
        if (HasFatalFailure()) return;
    }
}

TEST(WebText, TagWorkGrowsInStepWithThePage) {
    for (const char* unit : {"<", "<a ", "</", "<!--", "<!-- x -->", "<script", "<script>", "<script>x</script",
                             "<style>x", "<svg ", "<head></head", "<p class=\"", "<p class='x>", "<td>", "<br>",
                             "<scripty>", "< >"}) {
        expectLinearText(unit);
        if (HasFatalFailure()) return;
    }
}

TEST(WebText, WhitespaceWorkGrowsInStepWithThePage) {
    for (const char* unit : {" ", "\n", " \n", "\t\n ", "x \t", "\r\n", "<p> ", " <br>"}) {
        expectLinearText(unit);
        if (HasFatalFailure()) return;
    }
}

TEST(WebText, SearchResultWorkGrowsInStepWithThePage) {
    const std::string link = "<a class=\"result__a\" href=\"https://example.com/x\">";
    expectLinearSearch("links that never close", link, "");
    if (HasFatalFailure()) return;
    expectLinearSearch("links that close once, at the end", link, "t</a>");
    if (HasFatalFailure()) return;
    expectLinearSearch("complete links", link + "t</a>", "");
    if (HasFatalFailure()) return;
    expectLinearSearch("lite links that never close", "<a class=\"result-link\" href=\"https://example.com/x\">", "");
    if (HasFatalFailure()) return;
    expectLinearSearch("results with a snippet that never closes",
                       "<div class=\"result\">" + link + "t</a><div class=\"result__snippet\">s", "");
    if (HasFatalFailure()) return;
    expectLinearSearch("a link whose quote never closes", "<a class=\"result__a\" href=\"x ", "");
    if (HasFatalFailure()) return;
    expectLinearSearch("attribute names with no value", "<a class class class>", "");
}

TEST(WebText, ASearchTitleEndsWhereTheNextLinkOpens) {
    const std::string html =
        "<a class=\"result__a\" href=\"https://example.com/one\">One"
        "<a class=\"result__a\" href=\"https://example.com/two\">Two <b>bold</b></a>"
        "<a href=\"https://example.com/other\">Other</a>"
        "<a class=\"result__a\" href=\"https://example.com/three\">Three</a>"
        "<a class=\"result__a\" href=\"https://example.com/four\">Four";
    const auto hits = WebTools::parseSearchHtml(html, 10);
    ASSERT_EQ(hits.size(), 2u);
    EXPECT_EQ(hits[0].title, "Two bold");
    EXPECT_EQ(hits[0].url, "https://example.com/two");
    EXPECT_EQ(hits[1].title, "Three");
    EXPECT_EQ(hits[1].url, "https://example.com/three");
}

TEST(WebText, RandomMarkupReducesTheSameAsThePlainReduction) {
    const std::vector<std::string> pieces = {
        "&",        "#",        ";",         "x",          "X",        "<",        ">",         "/",        "\"",
        "'",        " ",        "\n",        "\t",         "\r",       "0",        "1",        "9",         "a",
        "F",        "g",        "&#",        "&#x",        "&#65;",    "&#x41;",   "&#x10FFFF;", "&#1114111;",
        "&#x010FFFF;", "&#x0010FFFF;", "&#0;", "&#xD800;", "&#39;",    "&amp;",    "&lt;",      "&gt;",     "&quot;",
        "&apos;",   "&nbsp;",   "&mdash;",   "&ndash;",    "&hellip;", "&lsquo;",  "&rsquo;",   "&ldquo;",  "&rdquo;",
        "&hellip",  "&amp",     "&bogus;",   "<p>",        "</p>",     "<div class=\"a b\">", "</div>",     "<br>",
        "<br/>",    "<li>",     "<td>",      "<th>",       "<tr>",     "<h1>",     "<TABLE>",   "<a href='x'>",
        "</a>",     "<b>",      "<script>",  "</script>",  "<SCRIPT ", "</script", "<style>",   "</style>",
        "<head>",   "</head>",  "<noscript>", "</noscript>", "<svg>",  "</svg>",   "<scripts>", "<header>", "</header>", "<!--",     "-->",
        "<!DOCTYPE html>", "<p class=\"", "word", "Two words", "\xC3\xA9", "\xE2\x82\xAC"};
    std::mt19937 rng(20251203);
    std::uniform_int_distribution<size_t> pick(0, pieces.size() - 1);
    std::uniform_int_distribution<int> length(0, 120);
    for (int iter = 0; iter < 4000; ++iter) {
        std::string page;
        for (int n = length(rng); n > 0; --n) page += pieces[pick(rng)];
        ASSERT_EQ(WebTools::htmlToText(page), reference::htmlToText(page)) << "iteration " << iter << ": " << page;
    }
}

TEST(WebText, RandomEntityRunsReduceTheSameAsThePlainReduction) {
    const std::string alphabet = "&&&###;;;xX0123456789aAfFgG lt";
    std::mt19937 rng(7);
    std::uniform_int_distribution<size_t> pick(0, alphabet.size() - 1);
    std::uniform_int_distribution<int> length(0, 64);
    for (int iter = 0; iter < 20000; ++iter) {
        std::string page;
        for (int n = length(rng); n > 0; --n) page.push_back(alphabet[pick(rng)]);
        ASSERT_EQ(WebTools::htmlToText(page), reference::htmlToText(page)) << "iteration " << iter << ": " << page;
    }
}
