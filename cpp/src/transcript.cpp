// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/transcript.h"

#include <cmath>
#include <cstdio>
#include <algorithm>
#include <filesystem>
#include <map>
#include <fstream>
#include <regex>
#include <set>
#include <sstream>

#include "text_util.h"

namespace fs = std::filesystem;
using nlohmann::json;

namespace gaia::transcript {

namespace {

bool spoken(const Segment& s) { return !detail::trim(s.text).empty(); }

// gaiapy counts only spoken segments for subtitles but every segment for timestamped lines.
bool speakerLabelsMatter(const std::vector<Segment>& segments, bool spokenOnly = true) {
    std::set<std::string> names;
    for (const Segment& s : segments) {
        if ((!spokenOnly || spoken(s)) && !s.speaker.empty()) names.insert(s.speaker);
    }
    return names.size() > 1;
}

std::string cueTime(double seconds, char separator) {
    long long millis = static_cast<long long>(std::nearbyint((std::max)(seconds, 0.0) * 1000));
    const long long hours = millis / 3600000;
    millis %= 3600000;
    const long long minutes = millis / 60000;
    millis %= 60000;
    const long long secs = millis / 1000;
    millis %= 1000;
    char buf[48];
    std::snprintf(buf, sizeof(buf), "%02lld:%02lld:%02lld%c%03lld", hours, minutes, secs, separator, millis);
    return buf;
}

std::string cueText(const Segment& s, bool named) {
    return (named && !s.speaker.empty() ? s.speaker + ": " : std::string()) + detail::trim(s.text);
}

}  // namespace

const std::vector<std::string>& exportFormats() {
    static const std::vector<std::string> kFormats = {"srt", "vtt", "txt"};
    return kFormats;
}

std::string formatTimestamp(double seconds) {
    // Clamped: a time past ten thousand years can't be cast safely and means nothing.
    long long total = seconds > 0 ? static_cast<long long>((std::min)(seconds, 3.2e11)) : 0;
    const long long secs = total % 60;
    total /= 60;
    const long long minutes = total % 60, hours = total / 60;
    char buf[48];
    if (hours) {
        std::snprintf(buf, sizeof(buf), "%02lld:%02lld:%02lld", hours, minutes, secs);
    } else {
        std::snprintf(buf, sizeof(buf), "%02lld:%02lld", minutes, secs);
    }
    return buf;
}

std::optional<double> parseTimestamp(const std::string& value) {
    static const std::regex kTime(R"(\[?\s{0,20}(?:(\d{1,9}):)?(\d{1,3}):(\d{2})\s{0,20}\]?)");
    std::smatch m;
    const std::string v = detail::trim(value);
    if (v.size() > 64 || !std::regex_match(v, m, kTime)) return std::nullopt;
    const double hours = m[1].matched ? std::stod(m[1].str()) : 0;
    return hours * 3600 + std::stod(m[2].str()) * 60 + std::stod(m[3].str());
}

std::string timingsPathFor(const std::string& transcriptPath) { return transcriptPath + ".timing.json"; }

json readTimings(const std::string& transcriptPath) {
    const fs::path file = fs::u8path(timingsPathFor(transcriptPath));
    std::error_code ec;
    if (!fs::is_regular_file(file, ec)) return json::object();
    std::ifstream in(file, std::ios::binary);
    std::ostringstream text;
    text << in.rdbuf();
    const json parsed = json::parse(text.str(), nullptr, false);
    return parsed.is_object() ? parsed : json::object();
}

std::vector<Segment> segmentsOf(const json& timings) {
    std::vector<Segment> out;
    if (!timings.is_object() || !timings.contains("segments")) return out;
    const json& list = timings["segments"];
    if (!list.is_array()) throw TranscriptError("the timings file's \"segments\" is not a list");
    for (const json& s : list) {
        if (!s.is_object() || !s.contains("start") || !s["start"].is_number() || !s.contains("text") ||
            !s["text"].is_string()) {
            throw TranscriptError("a segment in the timings file has no start time or text");
        }
        Segment seg;
        seg.start = s["start"].get<double>();
        seg.end = s.contains("end") && s["end"].is_number() ? s["end"].get<double>() : seg.start;
        seg.text = s["text"].get<std::string>();
        if (!std::isfinite(seg.start) || !std::isfinite(seg.end) || std::fabs(seg.start) > 1e9 ||
            std::fabs(seg.end) > 1e9) {
            throw TranscriptError("a segment in the timings file has a time out of range");
        }
        if (s.contains("speaker") && s["speaker"].is_string()) seg.speaker = s["speaker"].get<std::string>();
        out.push_back(std::move(seg));
    }
    return out;
}

std::string recordingName(const std::string& name) {
    static const std::string kRefined = ".transcript.md";
    if (name.size() > kRefined.size() && name.compare(name.size() - kRefined.size(), kRefined.size(), kRefined) == 0) {
        return name.substr(0, name.size() - kRefined.size());
    }
    return fs::u8path(name).stem().u8string();
}

std::vector<std::string> transcriptLines(const std::vector<Segment>& segments) {
    const bool named = speakerLabelsMatter(segments, false);
    std::vector<std::string> lines;
    for (const Segment& s : segments) {
        if (spoken(s)) lines.push_back("[" + formatTimestamp(s.start) + "] " + cueText(s, named));
    }
    return lines;
}

std::string toSrt(const std::vector<Segment>& segments) {
    const bool named = speakerLabelsMatter(segments);
    std::string out;
    int number = 0;
    for (const Segment& s : segments) {
        if (!spoken(s)) continue;
        if (number) out += "\n";
        out += std::to_string(++number) + "\n" + cueTime(s.start, ',') + " --> " + cueTime(s.end, ',') + "\n" +
               cueText(s, named) + "\n";
    }
    return out;
}

std::string toVtt(const std::vector<Segment>& segments) {
    const bool named = speakerLabelsMatter(segments);
    std::string out = "WEBVTT\n";
    for (const Segment& s : segments) {
        if (!spoken(s)) continue;
        out += "\n" + cueTime(s.start, '.') + " --> " + cueTime(s.end, '.') + "\n" + cueText(s, named) + "\n";
    }
    return out;
}


// ---- refine_transcript ------------------------------------------------------------------

namespace {

// At most `chars` characters of `s`, cut on a character boundary (Python's s[:chars]).
std::string firstChars(const std::string& s, size_t chars) {
    size_t i = 0, n = 0;
    while (i < s.size() && n < chars) {
        ++i;
        while (i < s.size() && (static_cast<unsigned char>(s[i]) & 0xC0) == 0x80) ++i;
        ++n;
    }
    return s.substr(0, i);
}

std::string stripChars(std::string s, const std::string& chars) {
    const size_t a = s.find_first_not_of(chars);
    if (a == std::string::npos) return "";
    const size_t b = s.find_last_not_of(chars);
    return s.substr(a, b - a + 1);
}

// Each label with its turns' texts, in order of first appearance.
std::vector<std::pair<std::string, std::vector<std::string>>> roster(const std::vector<Named>& named) {
    std::vector<std::pair<std::string, std::vector<std::string>>> out;
    for (const auto& [name, text] : named) {
        auto it = std::find_if(out.begin(), out.end(), [&](const auto& e) { return e.first == name; });
        if (it == out.end()) {
            out.push_back({name, {}});
            it = out.end() - 1;
        }
        it->second.push_back(text);
    }
    return out;
}

std::string rosterSample(const std::vector<Named>& named, size_t texts, size_t chars) {
    std::string sample;
    for (const auto& [name, said] : roster(named)) {
        if (!sample.empty()) sample += "\n";
        sample += name + ": ";
        for (size_t i = 0; i < said.size() && i < texts; ++i) sample += (i ? " / " : "") + firstChars(said[i], chars);
    }
    return sample;
}

std::vector<std::string> lineList(const std::string& s) {
    std::vector<std::string> out;
    std::istringstream in(s);
    for (std::string line; std::getline(in, line);) out.push_back(line);
    return out;
}

}  // namespace

std::vector<SpeakerSpan> speakersOf(const json& timings) {
    std::vector<SpeakerSpan> out;
    if (!timings.is_object() || !timings.contains("speakers") || !timings["speakers"].is_array()) return out;
    for (const json& s : timings["speakers"]) {
        if (!s.is_object() || !s.contains("start") || !s["start"].is_number() || !s.contains("end") ||
            !s["end"].is_number() || !s.contains("speaker") || !s["speaker"].is_string()) {
            throw TranscriptError("a speaker span in the timings file has no start, end or speaker");
        }
        out.push_back({s["start"].get<double>(), s["end"].get<double>(), s["speaker"].get<std::string>()});
    }
    return out;
}

std::vector<Turn> turnsFromGaps(const std::vector<Segment>& segments, double gapSeconds) {
    std::vector<Turn> turns;
    for (const Segment& s : segments) {
        if (!turns.empty() && s.start - turns.back().back().end < gapSeconds) {
            turns.back().push_back(s);
        } else {
            turns.push_back({s});
        }
    }
    return turns;
}

std::pair<std::vector<Turn>, std::vector<std::string>> turnsFromSpeakers(const std::vector<Segment>& segments,
                                                                         const std::vector<SpeakerSpan>& spans) {
    std::vector<Turn> turns;
    std::vector<std::string> labels;
    for (const Segment& s : segments) {
        std::string who;
        double best = 0;
        for (const SpeakerSpan& span : spans) {
            const double overlap = (std::min)(s.end, span.end) - (std::max)(s.start, span.start);
            if (overlap > best) {
                best = overlap;
                who = span.speaker;
            }
        }
        if (who.empty()) who = labels.empty() ? "Speaker 1" : labels.back();
        if (!labels.empty() && who == labels.back()) {
            turns.back().push_back(s);
        } else {
            turns.push_back({s});
            labels.push_back(who);
        }
    }
    return {turns, labels};
}

std::string turnText(const Turn& turn) {
    std::string out;
    for (size_t i = 0; i < turn.size(); ++i) out += (i ? " " : "") + turn[i].text;
    return detail::trim(out);
}

std::string nameTurnsPrompt(const std::vector<Turn>& batch, const std::vector<std::string>& known) {
    std::string listing;
    for (size_t i = 0; i < batch.size(); ++i) {
        if (i) {
            const double gap = (std::max)(batch[i].front().start - batch[i - 1].back().end, 0.0);
            char pause[64];
            std::snprintf(pause, sizeof(pause), "[pause %.1fs] ", gap);
            listing += "\n" + std::to_string(i + 1) + ". " + pause + turnText(batch[i]);
        } else {
            listing += "1. " + turnText(batch[i]);
        }
    }
    std::string knownLine;
    if (!known.empty()) {
        std::string names;
        for (size_t i = 0; i < known.size(); ++i) names += (i ? ", " : "") + known[i];
        knownLine = "\nSpeakers already identified in this meeting: " + names +
                    ". Reuse those exact labels for the same people — do not invent a new label for someone "
                    "already listed.";
    }
    return "Below are consecutive turns from a meeting transcript. The turns are already split correctly — your only "
           "job is to say WHO speaks each one.\n\n"
           "Most meetings have 2 to 5 people. Consecutive turns are often the SAME person continuing — keep the same "
           "label unless there is a reason to change. The `[pause Xs]` before a turn is how long the silence was: "
           "under about 1.5s usually means the same person carried on, and a longer pause makes a new speaker more "
           "likely but does not prove one. Weigh it together with whether the content reads as a reply or a "
           "continuation. Use a real name only if the transcript supports it (a self-introduction, or someone "
           "addressed by name). Otherwise use Speaker A, Speaker B, and so on. Never use more than " +
           std::to_string(kMaxSpeakers) + " distinct labels." + knownLine +
           "\n\nOutput ONLY lines of the form `N: Name`, one per turn, for every turn number below. Example:\n"
           "1: Speaker A\n2: Speaker A\n3: Priya\n\nTurns:\n" + listing;
}

std::vector<std::string> parseTurnLabels(const std::string& reply, size_t count) {
    std::map<size_t, std::string> found;
    for (const std::string& raw : lineList(reply)) {
        const std::string line = detail::trim(raw);
        size_t k = 0;
        while (k < line.size() && k < 9 && std::isdigit(static_cast<unsigned char>(line[k]))) ++k;
        if (k == 0 || k == 9) continue;
        const size_t index = std::stoul(line.substr(0, k));
        while (k < line.size() && (line[k] == ' ' || line[k] == '\t')) ++k;
        if (k >= line.size() || (line[k] != ':' && line[k] != '.')) continue;
        std::string label = detail::trim(line.substr(k + 1));
        while (!label.empty() && label.back() == ':') label.pop_back();
        label = detail::trim(label);
        if (index >= 1 && index <= count && !label.empty()) found.emplace(index, label);
    }
    std::vector<std::string> labels;
    for (size_t i = 1; i <= count; ++i) {
        const auto it = found.find(i);
        labels.push_back(it != found.end() ? it->second : (labels.empty() ? "Speaker A" : labels.back()));
    }
    return labels;
}

std::vector<Named> cleanTurnLabels(const std::vector<std::string>& labels, const std::vector<std::string>& texts,
                                   std::vector<std::string>& known) {
    const auto isKnown = [&known](const std::string& n) { return std::find(known.begin(), known.end(), n) != known.end(); };
    for (const std::string& name : labels) {
        if (!isKnown(name) && known.size() < kMaxSpeakers) known.push_back(name);
    }
    std::vector<Named> cleaned;
    for (size_t i = 0; i < labels.size() && i < texts.size(); ++i) {
        const std::string name = isKnown(labels[i]) ? labels[i] : (cleaned.empty() ? "Speaker A" : cleaned.back().first);
        cleaned.emplace_back(name, texts[i]);
    }
    return cleaned;
}

std::string nameVoicesPrompt(const std::vector<Named>& named) {
    return "Each label below is a distinct voice from a meeting recording, with a few things that voice said.\n\n"
           "Give each one a real name ONLY if the transcript supports it — the person introduces themselves, or "
           "someone addresses them by name. If there is no evidence, keep the label exactly as it is. A confidently "
           "wrong name is worse than an anonymous one.\n\nOutput ONLY lines of the form `Label -> Name`, one per "
           "label, including labels that stay unchanged.\n\nVoices:\n" + rosterSample(named, 4, 150);
}

std::string consolidatePrompt(const std::vector<Named>& named) {
    if (roster(named).size() < 3) return "";
    return "A meeting transcript was labelled in batches, so the same person may have been given more than one "
           "label. Below is each label with a few of its lines.\n\nDecide which labels are the SAME person. Merge "
           "freely — most meetings have 2 to 5 people, and splitting one person across labels is the common error "
           "here.\n\nOutput ONLY lines of the form `OldLabel -> FinalLabel`, one per label, including labels that "
           "stay as they are. Use a real name as the final label when one is evident.\n\nLabels:\n" +
           rosterSample(named, 3, 120);
}

std::vector<std::pair<std::string, std::string>> parseAliasMap(const std::string& reply,
                                                             const std::vector<std::string>& known) {
    std::vector<std::pair<std::string, std::string>> mapping;
    const auto find = [&mapping](const std::string& k) {
        return std::find_if(mapping.begin(), mapping.end(), [&k](const auto& e) { return e.first == k; });
    };
    for (const std::string& raw : lineList(reply)) {
        const size_t arrow = raw.find("->");
        if (arrow == std::string::npos) continue;
        const std::string oldName = stripChars(detail::trim(raw.substr(0, arrow)), "`");
        const std::string newName = stripChars(detail::trim(raw.substr(arrow + 2)), "`");
        if (oldName.empty() || newName.empty() || oldName == newName) continue;
        if (std::find(known.begin(), known.end(), oldName) == known.end()) continue;
        if (auto it = find(oldName); it != mapping.end()) {
            it->second = newName;
        } else {
            mapping.emplace_back(oldName, newName);
        }
    }
    // A chain (A -> B, B -> C) resolves to its end.
    for (auto& entry : mapping) {
        std::set<std::string> seen = {entry.first};
        std::string value = entry.second;
        for (auto it = find(value); it != mapping.end() && !seen.count(value); it = find(value)) {
            seen.insert(value);
            value = it->second;
        }
        entry.second = value;
    }
    return mapping;
}

std::vector<Named> applyAliases(std::vector<Named> named, std::vector<std::pair<std::string, std::string>> mapping,
                                bool keepDistinct) {
    if (keepDistinct) {
        std::map<std::string, int> uses;
        for (const auto& e : mapping) ++uses[e.second];
        mapping.erase(std::remove_if(mapping.begin(), mapping.end(), [&uses](const auto& e) { return uses[e.second] > 1; }),
                      mapping.end());
    }
    for (auto& [name, text] : named) {
        (void)text;
        const auto it = std::find_if(mapping.begin(), mapping.end(), [&name](const auto& e) { return e.first == name; });
        if (it != mapping.end()) name = it->second;
    }
    return named;
}

std::vector<Named> mergeAdjacent(const std::vector<Named>& named) {
    std::vector<Named> merged;
    for (const auto& [name, text] : named) {
        if (!merged.empty() && merged.back().first == name) {
            merged.back().second = detail::trim(merged.back().second + " " + text);
        } else {
            merged.emplace_back(name, text);
        }
    }
    return merged;
}

std::vector<std::string> speakersIn(const std::vector<Named>& named) {
    std::vector<std::string> out;
    for (const auto& [name, text] : named) {
        (void)text;
        if (std::find(out.begin(), out.end(), name) == out.end()) out.push_back(name);
    }
    return out;
}

std::vector<std::string> timedParagraphs(const std::vector<Turn>& turns, const std::vector<Named>& named) {
    struct Paragraph {
        double start;
        std::string name, text;
    };
    std::vector<Paragraph> paragraphs;
    for (size_t t = 0; t < turns.size() && t < named.size(); ++t) {
        const std::string& name = named[t].first;
        for (const Segment& s : turns[t]) {
            const std::string text = detail::trim(s.text);
            if (!paragraphs.empty() && paragraphs.back().name == name &&
                s.start - paragraphs.back().start < kParagraphSeconds) {
                paragraphs.back().text += " " + text;
            } else {
                paragraphs.push_back({s.start, name, text});
            }
        }
    }
    std::vector<std::string> out;
    for (const Paragraph& p : paragraphs) out.push_back("[" + formatTimestamp(p.start) + "] " + p.name + ": " + p.text);
    return out;
}

std::string renderRefined(const std::string& sourcePath, const std::string& sourceStem,
                          const std::vector<std::string>& speakers, const std::vector<std::string>& paragraphs,
                          bool acoustic) {
    std::string key;
    for (const std::string& n : speakers) key += (key.empty() ? "- " : "\n- ") + n;
    if (key.empty()) key = "- (none identified)";
    const std::string how =
        acoustic ? "Voices were separated from the audio itself. Any real names are inferred from what was said, so "
                   "treat the names — not the voice separation — as best-effort."
                 : "Turns were split on pauses in the recording and attributed from the conversation, without voice "
                   "identification, so treat the speaker labels as best-effort.";
    std::string body;
    for (size_t i = 0; i < paragraphs.size(); ++i) body += (i ? "\n\n" : "") + paragraphs[i];
    return "# Transcript — " + sourceStem + "\n\nSource: " + sourcePath + "\n\n" + how + "\n\n## Speakers\n\n" + key +
           "\n\n## Transcript\n\n" + body + "\n";
}

json refinedTimings(json timings, const std::vector<Turn>& turns, const std::vector<Named>& named) {
    json attributed = json::array();
    for (size_t t = 0; t < turns.size() && t < named.size(); ++t) {
        for (const Segment& s : turns[t]) {
            attributed.push_back({{"start", s.start}, {"end", s.end}, {"text", s.text}, {"speaker", named[t].first}});
        }
    }
    if (!timings.is_object()) timings = json::object();
    timings["segments"] = std::move(attributed);
    return timings;
}

}  // namespace gaia::transcript
