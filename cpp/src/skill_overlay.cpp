// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_overlay.h"

#include <algorithm>
#include <map>

#include "sha256.h"

namespace gaia {

namespace {

constexpr const char* kPreambleSlug = "_preamble";
constexpr size_t kMaxSlugLength = 64;

// One code point of UTF-8 at `i`, and how many bytes it took. A broken byte reads as U+FFFD.
char32_t codePointAt(const std::string& s, size_t i, size_t& len) {
    const unsigned char c = static_cast<unsigned char>(s[i]);
    len = 1;
    if (c < 0x80) return c;
    const int extra = (c >> 5) == 0x6 ? 1 : (c >> 4) == 0xE ? 2 : (c >> 3) == 0x1E ? 3 : 0;
    if (extra == 0 || i + static_cast<size_t>(extra) >= s.size()) return 0xFFFD;
    char32_t cp = c & (0xFF >> (extra + 2));
    for (int k = 1; k <= extra; ++k) {
        const unsigned char n = static_cast<unsigned char>(s[i + static_cast<size_t>(k)]);
        if ((n & 0xC0) != 0x80) return 0xFFFD;
        cp = (cp << 6) | (n & 0x3F);
    }
    len = static_cast<size_t>(extra) + 1;
    return cp;
}

// What Python's str.isspace() and the regex \s call whitespace.
bool isSpace(char32_t c) {
    return (c >= 0x09 && c <= 0x0D) || (c >= 0x1C && c <= 0x20) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F ||
           c == 0x3000;
}

// The whitespace run starting at byte `i`: its length in bytes, 0 when there is none.
size_t spaceRun(const std::string& s, size_t i) {
    size_t at = i;
    while (at < s.size()) {
        size_t len = 0;
        if (!isSpace(codePointAt(s, at, len))) break;
        at += len;
    }
    return at - i;
}

bool blank(const std::string& s) { return spaceRun(s, 0) == s.size(); }

size_t countChars(const std::string& s) {
    size_t n = 0;
    for (unsigned char c : s) n += (c & 0xC0) != 0x80;
    return n;
}

struct Heading {
    int level = 0;
    std::string text;
};

// ^(#{1,6})[ \t]+(.+?)[ \t]*$ on one line, as the Python parser matches it.
bool matchHeading(const std::string& line, Heading& out) {
    size_t hashes = 0;
    while (hashes < line.size() && line[hashes] == '#') ++hashes;
    if (hashes < 1 || hashes > 6) return false;
    size_t at = hashes;
    while (at < line.size() && (line[at] == ' ' || line[at] == '\t')) ++at;
    const size_t gap = at - hashes;
    if (gap == 0) return false;
    size_t end = line.size();
    while (end > at && (line[end - 1] == ' ' || line[end - 1] == '\t')) --end;
    out.level = static_cast<int>(hashes);
    if (end > at) {
        out.text = line.substr(at, end - at);
        return true;
    }
    // Only blanks follow the hashes: the pattern gives the last one to the heading text.
    if (gap < 2) return false;
    out.text = line.substr(at - 1, 1);
    return true;
}

// The fence still open after `line`; "" outside a code block.
std::string nextFence(const std::string& line, const std::string& fence) {
    size_t at = 0;
    while (at < line.size() && at < 3 && line[at] == ' ') ++at;
    if (at >= line.size() || (line[at] != '`' && line[at] != '~')) return fence;
    const char mark = line[at];
    size_t end = at;
    while (end < line.size() && line[end] == mark) ++end;
    if (end - at < 3) return fence;
    const std::string marker = line.substr(at, end - at);
    const std::string info = line.substr(end);
    if (fence.empty()) {
        if (mark == '`' && info.find('`') != std::string::npos) return "";
        return marker;
    }
    if (mark == fence[0] && marker.size() >= fence.size() && blank(info)) return "";
    return fence;
}

std::vector<std::string> splitLines(const std::string& body) {
    std::vector<std::string> lines;
    size_t start = 0;
    for (;;) {
        const size_t nl = body.find('\n', start);
        if (nl == std::string::npos) {
            lines.push_back(body.substr(start));
            return lines;
        }
        lines.push_back(body.substr(start, nl - start));
        start = nl + 1;
    }
}

std::string joinLines(const std::vector<std::string>& lines) {
    std::string out;
    for (size_t i = 0; i < lines.size(); ++i) {
        if (i) out += '\n';
        out += lines[i];
    }
    return out;
}

// A payload value as text. false when it is anything but text; a missing key is empty text.
bool payloadText(const json& payload, const char* key, std::string& out) {
    out.clear();
    if (!payload.contains(key)) return true;
    const json& v = payload[key];
    if (!v.is_string()) return false;
    out = v.get<std::string>();
    return true;
}

bool knownKind(const std::string& kind) {
    return kind == SkillDelta::kReplaceSection || kind == SkillDelta::kReplaceSnippet ||
           kind == SkillDelta::kDropSection;
}

// One section's deltas, oldest first. Returns false when the section is removed.
bool applyBucket(const SkillSection& section, const std::vector<const SkillDelta*>& bucket, std::string& text,
                 std::vector<OverlayNote>& notes, std::vector<std::string>& applied) {
    const std::string live = section.digest();
    text = section.text;

    const SkillDelta* drop = nullptr;
    for (const SkillDelta* d : bucket) {
        if (d->kind == SkillDelta::kDropSection) drop = d;
    }
    if (drop) {
        if (drop->anchorDigest != live) {
            notes.push_back({drop->id, section.slug, "stale",
                             "the section changed since this removal was recorded; authored text kept"});
            return true;
        }
        notes.push_back({drop->id, section.slug, "applied", "section removed"});
        applied.push_back(drop->id);
        return false;
    }

    const SkillDelta* winner = nullptr;
    for (const SkillDelta* d : bucket) {
        if (d->kind == SkillDelta::kReplaceSection) winner = d;
    }
    if (winner) {
        for (const SkillDelta* d : bucket) {
            if (d->kind == SkillDelta::kReplaceSection && d != winner) {
                notes.push_back({d->id, section.slug, "superseded",
                                 "a later replacement (" + winner->id + ") covers this section"});
            }
        }
        std::string body;
        if (winner->anchorDigest != live) {
            notes.push_back({winner->id, section.slug, "stale",
                             "the authored section changed since this was recorded; authored text kept"});
        } else if (!payloadText(winner->payload, "body", body)) {
            notes.push_back({winner->id, section.slug, "malformed_payload", "the replacement is not text; skipped"});
        } else {
            text = body;
            notes.push_back({winner->id, section.slug, "applied", "section replaced"});
            applied.push_back(winner->id);
        }
    }

    for (const SkillDelta* d : bucket) {
        if (d->kind != SkillDelta::kReplaceSnippet) continue;
        std::string oldText, newText;
        if (!payloadText(d->payload, "old", oldText) || !payloadText(d->payload, "new", newText)) {
            notes.push_back({d->id, section.slug, "malformed_payload", "the replacement is not text; skipped"});
            continue;
        }
        if (oldText.empty() || findSnippetSpans(text, oldText).empty()) {
            notes.push_back({d->id, section.slug, "snippet_not_found",
                             "the text this replaced is no longer present; nothing changed"});
            continue;
        }
        text = replaceSnippet(text, oldText, newText);
        notes.push_back({d->id, section.slug, "applied", "snippet replaced"});
        applied.push_back(d->id);
    }
    return true;
}

SkillDelta asActive(SkillDelta d) {
    d.status = SkillDelta::kActive;
    d.supersededBy.clear();
    return d;
}

}  // namespace

std::string SkillSection::digest() const { return sectionDigest(text); }
bool SkillSection::isPreamble() const { return slug == kPreambleSlug; }

std::string slugifyHeading(const std::string& heading) {
    // [text](url) -> text, then drop the inline markers, as the Python slugger does.
    std::string cleaned;
    for (size_t i = 0; i < heading.size();) {
        if (heading[i] == '[') {
            const size_t close = heading.find(']', i + 1);
            if (close != std::string::npos && close + 1 < heading.size() && heading[close + 1] == '(') {
                const size_t paren = heading.find(')', close + 2);
                if (paren != std::string::npos) {
                    cleaned += heading.substr(i + 1, close - i - 1);
                    i = paren + 1;
                    continue;
                }
            }
        }
        cleaned += heading[i++];
    }
    std::string slug;
    bool dash = false;
    for (size_t i = 0; i < cleaned.size();) {
        size_t len = 0;
        char32_t c = codePointAt(cleaned, i, len);
        i += len;
        if (c == '`' || c == '*' || c == '_') continue;
        // The two letters Python's lower() turns into ASCII: KELVIN SIGN, and
        // I WITH DOT ABOVE, which becomes i followed by a combining dot.
        const bool dotted = c == 0x0130;
        if (c == 0x212A) c = 'k';
        if (dotted) c = 'i';
        if (c >= 'A' && c <= 'Z') c = c - 'A' + 'a';
        if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) {
            if (dash && !slug.empty()) slug += '-';
            dash = dotted;
            slug += static_cast<char>(c);
        } else {
            dash = true;
        }
    }
    if (slug.size() > kMaxSlugLength) slug.resize(kMaxSlugLength);
    while (!slug.empty() && slug.back() == '-') slug.pop_back();
    return slug;
}

std::string sectionDigest(const std::string& text) {
    std::string normalized;
    normalized.reserve(text.size());
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] == '\r') {
            normalized += '\n';
            if (i + 1 < text.size() && text[i + 1] == '\n') ++i;
        } else {
            normalized += text[i];
        }
    }
    Sha256 sha;
    sha.update(normalized.data(), normalized.size());
    return "sha256:" + sha.hex();
}

std::vector<SkillSection> parseSkillSections(const std::string& body) {
    std::vector<SkillSection> sections;
    std::map<std::string, int> seen;
    std::string slug = kPreambleSlug, heading;
    int level = 0;
    std::vector<std::string> buf;

    auto flush = [&] {
        const std::string text = joinLines(buf);
        if (slug == kPreambleSlug && blank(text)) return;
        std::string unique = slug;
        auto it = seen.find(slug);
        if (it != seen.end()) {
            unique = slug + "-" + std::to_string(++it->second);
        } else {
            seen[slug] = 1;
        }
        sections.push_back({unique, level, heading, text});
    };

    std::string fence;
    for (const std::string& line : splitLines(body)) {
        Heading h;
        if (fence.empty() && matchHeading(line, h)) {
            flush();
            level = h.level;
            heading = h.text;
            slug = slugifyHeading(heading);
            if (slug.empty()) slug = "section";
            buf.assign(1, line);
        } else {
            buf.push_back(line);
            fence = nextFence(line, fence);
        }
    }
    flush();
    return sections;
}

std::string renderSkillSections(const std::vector<SkillSection>& sections) {
    std::string out;
    for (size_t i = 0; i < sections.size(); ++i) {
        if (i) out += '\n';
        out += sections[i].text;
    }
    return out;
}

const SkillSection* findSkillSection(const std::vector<SkillSection>& sections, const std::string& slugOrHeading) {
    for (const auto& s : sections) {
        if (s.slug == slugOrHeading) return &s;
    }
    const std::string wanted = slugifyHeading(slugOrHeading);
    for (const auto& s : sections) {
        if (s.slug == wanted) return &s;
    }
    return nullptr;
}

std::vector<std::pair<size_t, size_t>> findSnippetSpans(const std::string& text, const std::string& snippet) {
    std::vector<std::pair<size_t, size_t>> spans;
    if (snippet.empty()) return spans;
    for (size_t at = text.find(snippet); at != std::string::npos; at = text.find(snippet, at + snippet.size())) {
        spans.emplace_back(at, at + snippet.size());
    }
    if (!spans.empty()) return spans;

    // The snippet's words, with every run of whitespace between them interchangeable.
    std::vector<std::string> parts;
    std::string word;
    for (size_t i = 0; i < snippet.size();) {
        size_t len = 0;
        const char32_t c = codePointAt(snippet, i, len);
        if (isSpace(c)) {
            if (!word.empty()) parts.push_back(std::move(word));
            word.clear();
        } else {
            word.append(snippet, i, len);
        }
        i += len;
    }
    if (!word.empty()) parts.push_back(std::move(word));
    if (parts.empty()) return spans;

    for (size_t start = text.find(parts[0]); start != std::string::npos;) {
        size_t at = start + parts[0].size();
        bool matched = true;
        for (size_t p = 1; p < parts.size() && matched; ++p) {
            const size_t gap = spaceRun(text, at);
            matched = gap > 0 && text.compare(at + gap, parts[p].size(), parts[p]) == 0;
            if (matched) at += gap + parts[p].size();
        }
        if (matched) {
            spans.emplace_back(start, at);
            start = text.find(parts[0], at);
        } else {
            start = text.find(parts[0], start + 1);
        }
    }
    return spans;
}

std::string replaceSnippet(const std::string& text, const std::string& snippet, const std::string& replacement) {
    std::string out = text;
    const auto spans = findSnippetSpans(text, snippet);
    for (auto it = spans.rbegin(); it != spans.rend(); ++it) {
        out.replace(it->first, it->second - it->first, replacement);
    }
    return out;
}

int estimateSkillTokens(const std::string& text) { return static_cast<int>(countChars(text) / 4); }

ResolvedSkill resolveSkillBody(const std::string& base, std::vector<SkillDelta> deltas) {
    ResolvedSkill out;
    out.body = base;
    deltas.erase(std::remove_if(deltas.begin(), deltas.end(), [](const SkillDelta& d) { return !d.resolvable(); }),
                 deltas.end());
    if (deltas.empty()) return out;
    std::stable_sort(deltas.begin(), deltas.end(), [](const SkillDelta& a, const SkillDelta& b) {
        return a.createdAt != b.createdAt ? a.createdAt < b.createdAt : a.id < b.id;
    });

    const std::vector<SkillSection> sections = parseSkillSections(base);
    std::map<std::string, std::vector<const SkillDelta*>> buckets;
    for (const SkillDelta& d : deltas) {
        if (!knownKind(d.kind)) {
            out.notes.push_back({d.id, d.anchorSection, "unknown_kind", "unknown delta kind '" + d.kind + "'; skipped"});
            continue;
        }
        if (!d.payload.is_object()) {
            out.notes.push_back({d.id, d.anchorSection, "malformed_payload", "payload is not an object; skipped"});
            continue;
        }
        const bool anchored = std::any_of(sections.begin(), sections.end(),
                                          [&](const SkillSection& s) { return s.slug == d.anchorSection; });
        if (!anchored) {
            out.notes.push_back({d.id, d.anchorSection, "orphaned",
                                 "the section it was attached to is not in the current base"});
            continue;
        }
        buckets[d.anchorSection].push_back(&d);
    }

    std::vector<SkillSection> kept;
    for (const SkillSection& section : sections) {
        auto it = buckets.find(section.slug);
        if (it == buckets.end()) {
            kept.push_back(section);
            continue;
        }
        std::string text;
        if (applyBucket(section, it->second, text, out.notes, out.applied)) {
            kept.push_back({section.slug, section.level, section.heading, text});
        }
    }
    out.body = renderSkillSections(kept);
    return out;
}

std::string skillDeltaRefusal(const std::string& base, const SkillDelta& delta,
                              const std::vector<SkillDelta>& existing) {
    if (!knownKind(delta.kind)) {
        return "Unknown kind of change '" + delta.kind + "'. Use replace_section or replace_snippet.";
    }
    if (!delta.payload.is_object()) return "The change has no readable content.";
    size_t payloadChars = 0;
    for (const auto& [key, value] : delta.payload.items()) {
        (void)key;
        payloadChars += countChars(value.is_string() ? value.get<std::string>() : value.dump());
    }
    if (payloadChars > kMaxDeltaPayloadChars) {
        return "The change is " + std::to_string(payloadChars) + " characters, over the " +
               std::to_string(kMaxDeltaPayloadChars) +
               "-character limit. Change a smaller section, or replace only the part that is wrong.";
    }

    const std::vector<SkillSection> sections = parseSkillSections(base);
    const SkillSection* section = nullptr;
    std::string slugs;
    for (const auto& s : sections) {
        if (s.slug == delta.anchorSection) section = &s;
        slugs += (slugs.empty() ? "" : ", ") + s.slug;
    }
    if (!section) {
        return "This skill has no section '" + delta.anchorSection + "'. Its sections: " +
               (slugs.empty() ? "(none)" : slugs) + ".";
    }

    std::string oldText, newText, bodyText;
    if (!payloadText(delta.payload, "old", oldText) || !payloadText(delta.payload, "new", newText) ||
        !payloadText(delta.payload, "body", bodyText)) {
        return "The change has no readable content.";
    }
    if (delta.kind == SkillDelta::kReplaceSnippet) {
        if (oldText.empty()) return "A snippet change needs the exact text to replace.";
        if (findSnippetSpans(section->text, oldText).empty()) {
            return "The text to replace is not in section '" + delta.anchorSection +
                   "'. Line breaks do not have to match, but the words do.";
        }
    }
    if (delta.kind != SkillDelta::kDropSection) {
        const std::string produced = delta.kind == SkillDelta::kReplaceSection
                                         ? bodyText
                                         : replaceSnippet(section->text, oldText, newText);
        // An emptied section reads as corrected while the rule it held is gone.
        if (blank(produced)) return "The change would leave section '" + delta.anchorSection + "' empty.";
        if (!section->heading.empty()) {
            const std::vector<SkillSection> parsed = parseSkillSections(produced);
            if (parsed.empty() || parsed[0].isPreamble()) {
                return "The change would delete the '" + std::string(static_cast<size_t>(section->level), '#') +
                       " " + section->heading + "' line, merging this section into the one above it. Keep the heading.";
            }
        }
    }

    std::vector<SkillDelta> candidate;
    for (const SkillDelta& d : existing) candidate.push_back(asActive(d));
    candidate.push_back(asActive(delta));
    const int grown = estimateSkillTokens(resolveSkillBody(base, candidate).body) - estimateSkillTokens(base);
    if (grown > kMaxOverlayTokens) {
        return "The change would make the skill " + std::to_string(grown) +
               " tokens larger than the authored version, over the " + std::to_string(kMaxOverlayTokens) +
               "-token ceiling for learned changes. Replace a section instead of adding to one.";
    }
    return "";
}

std::string supersessionKey(const SkillDelta& delta) {
    json key = json::array({delta.baseName, delta.scope, delta.anchorSection, delta.kind});
    if (delta.kind == SkillDelta::kReplaceSnippet) {
        std::string oldText;
        if (delta.payload.is_object()) payloadText(delta.payload, "old", oldText);
        key.push_back(oldText);
    }
    return key.dump();
}

}  // namespace gaia
