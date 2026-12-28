// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "html_text.h"

#include "gaia/web_tools.h"
#include "text_util.h"

#include <algorithm>
#include <set>
#include <string_view>
#include <unordered_map>

namespace gaia::detail {
namespace {

constexpr size_t kNone = std::string::npos;
// A longer cell is page layout, not a table's: its paragraphs keep their own lines.
constexpr size_t kMaxCellChars = 1000;

bool isSpace(char c) { return c == ' ' || (c >= '\t' && c <= '\r'); }
bool isAlpha(char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }

class Markup {
public:
    Markup(const std::string& html, bool xhtml) : html_(html), low_(lowerAscii(html)), xhtml_(xhtml) {
        out_.reserve(html.size() / 2);
    }

    // The page as bare tags and text, which WebTools::htmlToText turns into lines.
    std::string reduce() {
        size_t i = 0;
        while (i < html_.size()) {
            if (html_[i] != '<') {
                text(html_[i++]);
            } else if (html_.compare(i, 4, "<!--") == 0) {
                const size_t end = find("-->", i + 2);
                i = end == kNone ? after('>', i) : end + 3;
            } else if (xhtml_ && html_.compare(i, 9, "<![CDATA[") == 0) {
                const size_t end = std::min(find("]]>", i + 9), html_.size());
                for (i += 9; i < end; ++i) text(html_[i], true);
                i = std::min(end + 3, html_.size());
            } else if (i + 1 < html_.size() && (html_[i + 1] == '!' || html_[i + 1] == '?')) {
                i = after('>', i);
            } else if (i + 1 < html_.size() &&
                       (isAlpha(html_[i + 1]) || (html_[i + 1] == '/' && i + 2 < html_.size() && isAlpha(html_[i + 2])))) {
                i = tag(i);
            } else {
                text(html_[i++], true);  // "a < b"
            }
        }
        endCell();
        return std::move(out_);
    }

private:
    // Like string::find, but a search that failed once is not run again.
    size_t find(const std::string& what, size_t from) {
        if (missing_.count(what)) return kNone;
        const size_t at = low_.find(what, from);
        if (at == kNone) missing_.insert(what);
        return at;
    }

    size_t after(char c, size_t from) {
        const size_t at = find(std::string(1, c), from);
        return at == kNone ? html_.size() : at + 1;
    }

    void text(char c, bool escape = false) {
        // The line breaks between a row's cells are the page's source layout.
        if (inRow_ && cell_ == kNone) {
            if (isSpace(c)) return;
            inRow_ = false;  // prose resumed without a closing row tag
        }
        if (escape && c == '<') out_ += "&lt;";
        else if (escape && c == '&') out_ += "&amp;";
        else out_ += c;
    }

    // Past the '>' that ends the tag at `from`; one inside a quoted value does not.
    size_t tagEnd(size_t from) {
        bool value = false;  // the last character but spaces was '='
        for (size_t i = from; i < html_.size(); ++i) {
            const char c = html_[i];
            if (c == '>') return i + 1;
            if (value && (c == '"' || c == '\'')) {
                const size_t close = find(std::string(1, c), i + 1);
                if (close != kNone) i = close;
            }
            if (!isSpace(c)) value = c == '=';
        }
        return html_.size();
    }

    static bool unread(std::string_view name) {
        return name == "script" || name == "style" || name == "noscript" || name == "svg" ||
               name == "template" || name == "iframe";
    }

    size_t nameEnd(size_t start) const {
        while (start < low_.size() && !isSpace(low_[start]) && low_[start] != '>' && low_[start] != '/') ++start;
        return start;
    }

    // XHTML can use a different namespace prefix on every element. Scan once for the
    // last closing tag of each qualified name, so an absent one costs a lookup.
    bool hasClosingTag(std::string_view name, size_t from) {
        if (!indexed_) {
            const std::string_view page(low_);
            for (size_t at = page.find("</", from); at != kNone; at = page.find("</", at + 2)) {
                const size_t start = at + 2;
                const auto key = page.substr(start, nameEnd(start) - start);
                const size_t colon = key.find(':');
                if (colon != kNone && unread(key.substr(colon + 1))) lastClose_[key] = at;
            }
            indexed_ = true;
        }
        const auto it = lastClose_.find(name);
        return it != lastClose_.end() && it->second >= from;
    }

    // Past the end tag of `name`, or none. "</head" is not found in "</header>".
    size_t pastElement(const std::string& name, size_t from) {
        const std::string open = "</" + name;
        for (size_t at = find(open, from); at != kNone; at = find(open, at + open.size())) {
            const size_t next = at + open.size();
            if (next >= low_.size() || low_[next] == '>' || low_[next] == '/' || isSpace(low_[next])) {
                return after('>', next);
            }
        }
        return kNone;
    }

    size_t tag(size_t at) {
        const bool closing = html_[at + 1] == '/';
        const size_t start = at + (closing ? 2 : 1);
        const size_t stop = nameEnd(start);
        std::string name = low_.substr(start, stop - start);
        if (xhtml_) name.erase(0, name.find(':') + 1);  // no prefix: npos + 1 is 0
        const size_t end = tagEnd(stop);
        const bool selfClosing = html_[end - 1] == '>' && html_[end - 2] == '/';

        if (unread(name)) {
            if (closing || (selfClosing && (xhtml_ || name == "svg"))) return end;
            // XHTML compares the entire tag name, including its namespace prefix.
            const std::string qualified = low_.substr(start, stop - start);
            const bool prefixed = qualified != name;
            const bool possible = prefixed ? hasClosingTag(qualified, end) : !unclosed_.count(name);
            if (possible) {
                // When a match exists we skip past it, so these searches never overlap.
                const size_t past = pastElement(qualified, end);
                if (past != kNone) return past;
                if (!prefixed) unclosed_.insert(name);
            }
            // Never closed: what follows a script is still script, but the rest can be page.
            return name == "script" || name == "style" ? html_.size() : end;
        }
        if (name == "td" || name == "th") {
            endCell();
            if (closing) return end;
            inRow_ = true;
            out_ += "<td>";
            cell_ = out_.size();
            return end;
        }
        if (name == "tr" || name == "table" || name == "thead" || name == "tbody" || name == "tfoot") {
            endCell();
            inRow_ = false;
            name = "tr";
        }
        static const std::set<std::string> blocks = {"dt", "dd", "blockquote", "caption", "figcaption", "hr", "option",
                                                     "header", "footer", "nav", "main", "aside", "form", "address",
                                                     "details", "summary", "figure"};
        if (blocks.count(name)) name = "div";
        out_ += closing ? "</" : "<";
        out_ += name;
        out_ += '>';
        if (xhtml_ && selfClosing) out_ += "</" + name + ">";
        return end;
    }

    // Keep ordinary rows together without flattening preformatted code in layout tables.
    void endCell() {
        const size_t start = cell_;
        cell_ = kNone;
        if (start == kNone || out_.size() - start > kMaxCellChars || out_.find("<pre>", start) != kNone) return;
        static const std::set<std::string> inlineTags = {"a", "abbr", "b", "bdi", "cite", "code", "em", "font", "i",
                                                         "kbd", "mark", "q", "s", "small", "span", "strong", "sub",
                                                         "sup", "time", "u", "var", "wbr"};
        const std::string cell = out_.substr(start);
        out_.resize(start);
        for (size_t i = 0; i < cell.size(); ++i) {
            if (cell[i] != '<') {
                if (!isSpace(cell[i])) out_ += cell[i];
                else if (out_.size() > start) out_ += ' ';
                continue;
            }
            const size_t name = i + (cell[i + 1] == '/' ? 2 : 1);
            i = cell.find('>', i);
            if (!inlineTags.count(cell.substr(name, i - name)) && out_.size() > start) out_ += ' ';
        }
        while (out_.size() > start && out_.back() == ' ') out_.pop_back();
    }

    const std::string& html_;
    const std::string low_;
    const bool xhtml_;
    std::string out_;
    std::set<std::string> missing_;
    std::set<std::string> unclosed_;
    bool indexed_ = false;
    std::unordered_map<std::string_view, size_t> lastClose_;  // keys refer to the immutable low_
    size_t cell_ = kNone;  // where the open cell's text starts in out_
    bool inRow_ = false;
};

}  // namespace

std::string htmlPageText(const std::string& html, bool xhtml, std::string* title) {
    auto markup = Markup(html, xhtml).reduce();
    if (title) {
        title->clear();
        // Bare tags exclude lookalikes in comments, attributes and scripts. Both head tags are optional.
        const size_t start = markup.find("<title>");
        const size_t body = markup.find("<body>");
        if (start < body) {
            const size_t end = markup.find("</title>", start + 7);
            if (end < body) {
                *title = WebTools::htmlToText(markup.substr(start + 7, end - start - 7));
                std::replace(title->begin(), title->end(), '\n', ' ');
                markup.erase(start, end + 8 - start);
            }
        }
    }
    return WebTools::htmlToText(markup);
}

}  // namespace gaia::detail
