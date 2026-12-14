// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/speech_to_text.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <sstream>
#include <unordered_map>

#include "gaia/json_utils.h"
#include "gaia/secure_random.h"
#include "text_util.h"

namespace fs = std::filesystem;
using nlohmann::json;

namespace gaia::asr {

namespace {

std::u32string codePoints(const std::string& s) {
    std::u32string out;
    for (size_t i = 0; i < s.size();) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        int extra = c >= 0xF0 ? 3 : c >= 0xE0 ? 2 : c >= 0xC0 ? 1 : 0;
        char32_t cp = extra == 3 ? c & 0x07 : extra == 2 ? c & 0x0F : extra == 1 ? c & 0x1F : c;
        size_t j = i + 1;
        for (; extra > 0 && j < s.size() && (static_cast<unsigned char>(s[j]) & 0xC0) == 0x80; --extra, ++j) {
            cp = (cp << 6) | (static_cast<unsigned char>(s[j]) & 0x3F);
        }
        out.push_back(cp);
        i = j;
    }
    return out;
}

void appendUtf8(std::string& out, char32_t cp) {
    if (cp < 0x80) {
        out += static_cast<char>(cp);
    } else if (cp < 0x800) {
        out += static_cast<char>(0xC0 | (cp >> 6));
        out += static_cast<char>(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        out += static_cast<char>(0xE0 | (cp >> 12));
        out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
        out += static_cast<char>(0x80 | (cp & 0x3F));
    } else {
        out += static_cast<char>(0xF0 | (cp >> 18));
        out += static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
        out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
        out += static_cast<char>(0x80 | (cp & 0x3F));
    }
}

// Python's \w, approximated outside ASCII: letters and digits yes; punctuation, symbols,
// arrows, currency, emoji and private use no.
bool wordChar(char32_t c) {
    if (c < 0x80) return std::isalnum(static_cast<int>(c)) || c == '_';
    if (c < 0x100) {
        return c == 0xAA || c == 0xB2 || c == 0xB3 || c == 0xB5 || c == 0xB9 || c == 0xBA ||
               (c >= 0xBC && c <= 0xBE) || (c >= 0xC0 && c != 0xD7 && c != 0xF7);
    }
    if ((c >= 0x2000 && c <= 0x206F) || (c >= 0x20A0 && c <= 0x20CF) || (c >= 0x2190 && c <= 0x2BFF)) return false;
    if (c >= 0x3000 && c <= 0x303F) return c >= 0x3005 && c <= 0x3007;
    if ((c >= 0xFE30 && c <= 0xFE4F) || (c >= 0xFF00 && c <= 0xFF0F) || (c >= 0xFF1A && c <= 0xFF20) ||
        (c >= 0xFF3B && c <= 0xFF40) || (c >= 0xFF5B && c <= 0xFF65)) {
        return false;
    }
    if ((c >= 0xE000 && c <= 0xF8FF) || (c >= 0x1F000 && c <= 0x1FAFF) || c == 0xFEFF) return false;
    return true;
}

// Lower case for ASCII, Latin-1, Greek and Cyrillic: the scripts Whisper's loops are seen in.
char32_t lowerCp(char32_t c) {
    if (c >= 'A' && c <= 'Z') return c + 32;
    if (c >= 0xC0 && c <= 0xDE && c != 0xD7) return c + 32;
    if (c >= 0x391 && c <= 0x3A9 && c != 0x3A2) return c + 32;
    if (c >= 0x410 && c <= 0x42F) return c + 32;
    if (c >= 0x400 && c <= 0x40F) return c + 80;
    return c;
}

std::string minutes(double seconds) {
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%.1fm", seconds / 60);
    return buf;
}

double number(const json& j, const char* key) {
    if (!j.contains(key)) return 0;
    const json& v = j[key];
    if (v.is_number() && std::isfinite(v.get<double>())) return v.get<double>();
    if (v.is_string()) {
        try {
            size_t used = 0;
            const double d = std::stod(v.get<std::string>(), &used);
            if (used == v.get<std::string>().size() && std::isfinite(d)) return d;
        } catch (const std::exception&) {
        }
    }
    throw AsrError(std::string("Lemonade returned an unusable '") + key + "' value (" + v.dump() +
                   "). Check the Lemonade Server version.");
}

std::string text(const json& j, const char* key) {
    if (!j.contains(key) || j[key].is_null()) return "";
    return j[key].is_string() ? j[key].get<std::string>() : j[key].dump();
}

std::string readFile(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    std::ostringstream s;
    s << in.rdbuf();
    return s.str();
}

uint32_t le32(const unsigned char* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) | (static_cast<uint32_t>(p[2]) << 16) |
           (static_cast<uint32_t>(p[3]) << 24);
}

uint16_t le16(const unsigned char* p) { return static_cast<uint16_t>(p[0] | (p[1] << 8)); }

void put32(std::string& s, uint32_t v) {
    for (int i = 0; i < 4; ++i) s += static_cast<char>((v >> (8 * i)) & 0xFF);
}

void put16(std::string& s, uint16_t v) {
    s += static_cast<char>(v & 0xFF);
    s += static_cast<char>(v >> 8);
}

std::string readFrames(const std::string& path, const WavInfo& w, uint64_t first, uint64_t count) {
    first = (std::min)(first, w.frames);
    count = (std::min)(count, w.frames - first);
    const uint64_t frameBytes = static_cast<uint64_t>(w.channels) * w.sampleWidth;
    std::ifstream in(fs::u8path(path), std::ios::binary);
    in.seekg(static_cast<std::streamoff>(w.dataOffset + first * frameBytes));
    std::string bytes(static_cast<size_t>(count * frameBytes), '\0');
    in.read(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    bytes.resize(static_cast<size_t>(in.gcount()));
    return bytes;
}

fs::path spanFile(const TranscribeHooks& hooks) {
    const fs::path dir = hooks.scratchDir.empty() ? fs::temp_directory_path() : fs::u8path(hooks.scratchDir);
    std::error_code ec;
    fs::create_directories(dir, ec);
    if (ec) throw AsrError("Could not make a folder for audio pieces at " + dir.u8string() + ": " + ec.message());
    // Random, so two programs sharing the temp folder never send each other's audio.
    return dir / ("gaia-span-" + secureRandomHex(16) + ".wav");
}

// A time in seconds as a frame index within [0, frames].
uint64_t frameAt(double seconds, const WavInfo& w) {
    const double frame = seconds * w.rate;
    if (!(frame > 0)) return 0;
    if (frame >= static_cast<double>(w.frames)) return w.frames;
    return static_cast<uint64_t>(frame);
}

struct Removed {
    fs::path path;
    ~Removed() {
        std::error_code ec;
        fs::remove(path, ec);
    }
};

Transcript transcribeSpan(const std::string& source, double start, double end, const std::string& model,
                          const TranscribeHooks& hooks) {
    const Removed tmp{spanFile(hooks)};
    writeWavSpan(source, start, end, tmp.path.u8string());
    return parseTranscript(hooks.post(tmp.path.u8string()), model);
}

Segment shifted(Segment s, double offset) {
    s.start += offset;
    s.end += offset;
    for (Word& w : s.words) {
        w.start += offset;
        w.end += offset;
    }
    return s;
}

}  // namespace

std::string Transcript::text() const {
    if (segments.empty()) return detail::trim(rawText);
    std::string all;
    for (const Segment& s : segments) all += s.text;
    return detail::trim(all);
}

std::vector<LowConfidenceSpan> Transcript::lowConfidenceSpans(double threshold, size_t contextWords) const {
    std::vector<LowConfidenceSpan> spans;
    if (segments.empty()) return spans;
    if (std::none_of(segments.begin(), segments.end(), [](const Segment& s) { return !s.words.empty(); })) {
        throw AsrError("Transcript from model '" + model +
                       "' has no word-level confidence, so low-confidence spans cannot be computed. Re-transcribe "
                       "with a whispercpp model such as '" + kDefaultModel + "'.");
    }
    for (const Segment& s : segments) {
        const std::vector<Word>& w = s.words;
        for (size_t i = 0; i < w.size();) {
            if (!(w[i].probability < threshold)) {
                ++i;
                continue;
            }
            size_t end = i;
            while (end < w.size() && w[end].probability < threshold) ++end;
            LowConfidenceSpan span;
            span.start = w[i].start;
            span.end = w[end - 1].end;
            span.minProbability = w[i].probability;
            for (size_t k = i; k < end; ++k) {
                span.text += w[k].word;
                span.minProbability = (std::min)(span.minProbability, w[k].probability);
            }
            for (size_t k = i > contextWords ? i - contextWords : 0; k < (std::min)(w.size(), end + contextWords); ++k) {
                span.context += w[k].word;
            }
            span.text = detail::trim(span.text);
            span.context = detail::trim(span.context);
            spans.push_back(std::move(span));
            i = end;
        }
    }
    return spans;
}

WavInfo readWavInfo(const std::string& path) {
    std::ifstream in(fs::u8path(path), std::ios::binary);
    if (!in) throw AsrError("Audio file not found: " + path + ". Pass an absolute path to a 16 kHz mono WAV file.");
    unsigned char head[12];
    if (!in.read(reinterpret_cast<char*>(head), 12) || std::memcmp(head, "RIFF", 4) != 0 ||
        std::memcmp(head + 8, "WAVE", 4) != 0) {
        throw AsrError(path + " is not a WAV file.");
    }
    WavInfo w;
    bool format = false;
    in.seekg(0, std::ios::end);
    const uint64_t size = static_cast<uint64_t>(in.tellg());
    uint64_t at = 12;
    while (at + 8 <= size) {
        in.seekg(static_cast<std::streamoff>(at));
        unsigned char chunk[8];
        in.read(reinterpret_cast<char*>(chunk), 8);
        const uint64_t length = le32(chunk + 4);
        if (std::memcmp(chunk, "fmt ", 4) == 0) {
            unsigned char f[16];
            if (length < 16 || !in.read(reinterpret_cast<char*>(f), 16)) throw AsrError(path + " has a damaged WAV header.");
            const uint16_t tag = le16(f);
            if (tag != 1 && tag != 0xFFFE) throw AsrError(path + " is not PCM audio (format " + std::to_string(tag) + ").");
            w.channels = le16(f + 2);
            w.rate = static_cast<int>(le32(f + 4));
            w.sampleWidth = (le16(f + 14) + 7) / 8;
            format = w.channels > 0 && w.rate > 0 && w.sampleWidth > 0;
            if (!format) throw AsrError(path + " has a damaged WAV header.");
        } else if (std::memcmp(chunk, "data", 4) == 0) {
            if (!format) throw AsrError(path + " has its audio before its format.");
            w.dataOffset = at + 8;
            const uint64_t available = size - w.dataOffset;
            w.frames = (std::min)(length, available) / (static_cast<uint64_t>(w.channels) * w.sampleWidth);
            return w;
        }
        at += 8 + length + (length & 1);
    }
    throw AsrError(path + " has no audio data.");
}

void writeWavSpan(const std::string& source, double start, double end, const std::string& dest) {
    const WavInfo w = readWavInfo(source);
    const uint64_t first = frameAt(start, w);
    const uint64_t last = frameAt(end, w);
    const std::string frames = readFrames(source, w, first, last > first ? last - first : 0);
    std::string out = "RIFF";
    put32(out, static_cast<uint32_t>(36 + frames.size()));
    out += "WAVEfmt ";
    put32(out, 16);
    put16(out, 1);
    put16(out, static_cast<uint16_t>(w.channels));
    put32(out, static_cast<uint32_t>(w.rate));
    put32(out, static_cast<uint32_t>(static_cast<uint64_t>(w.rate) * w.channels * w.sampleWidth));
    put16(out, static_cast<uint16_t>(w.channels * w.sampleWidth));
    put16(out, static_cast<uint16_t>(w.sampleWidth * 8));
    out += "data";
    put32(out, static_cast<uint32_t>(frames.size()));
    out += frames;
    std::ofstream file(fs::u8path(dest), std::ios::binary | std::ios::trunc);
    file << out;
    file.close();
    if (file.fail()) throw AsrError("Could not write " + dest);
}

std::vector<std::pair<double, double>> loudParts(const std::string& source, double start, double end) {
    const WavInfo w = readWavInfo(source);
    if (w.sampleWidth != 2) return {{start, end}};
    if (!(start >= 0) || !std::isfinite(end)) {
        throw AsrError("The speech model reported a time outside the recording (" + std::to_string(start) + "-" +
                       std::to_string(end) + " s of " + std::to_string(w.seconds()) + " s).");
    }
    const uint64_t first = frameAt(start, w);
    const uint64_t last = frameAt(end, w);
    const std::string bytes = readFrames(source, w, first, last > first ? last - first : 0);
    const size_t samples = bytes.size() / 2;
    const size_t window = static_cast<size_t>(w.rate) * static_cast<size_t>(w.channels);
    const double floor = std::pow(32768 * std::pow(10.0, kSilenceDbfs / 20), 2);
    std::vector<std::pair<double, double>> parts;
    const auto* p = reinterpret_cast<const unsigned char*>(bytes.data());
    size_t second = 0;
    for (size_t offset = 0; offset < samples; offset += window, ++second) {
        const size_t stop = (std::min)(samples, offset + window);
        double sum = 0;
        for (size_t i = offset; i < stop; ++i) {
            const double s = static_cast<int16_t>(le16(p + 2 * i));
            sum += s * s;
        }
        if (sum / static_cast<double>(stop - offset) <= floor) continue;
        const double lo = start + static_cast<double>(second);
        const double hi = (std::min)(start + static_cast<double>(second) + 1, end);
        if (!parts.empty() && lo - parts.back().second < kQuietGapSeconds) {
            parts.back().second = hi;
        } else {
            parts.emplace_back(lo, hi);
        }
    }
    return parts;
}

std::vector<Chunk> chunkPlan(double seconds) {
    const double stride = kMaxChunkSeconds - kChunkOverlapSeconds;
    std::vector<Chunk> chunks;
    double start = 0;
    for (int index = 0;; ++index) {
        const double end = (std::min)(start + kMaxChunkSeconds, seconds);
        chunks.push_back({index, start, end});
        if (end >= seconds) break;
        start += stride;
    }
    return chunks;
}

Transcript mergeChunks(const std::vector<Transcript>& parts, const std::vector<Chunk>& chunks) {
    if (parts.size() == 1) return parts[0];
    std::vector<double> cuts;
    for (size_t i = 0; i + 1 < chunks.size(); ++i) cuts.push_back((chunks[i].end + chunks[i + 1].start) / 2);
    Transcript merged;
    for (size_t i = 0; i < parts.size() && i < chunks.size(); ++i) {
        for (const Segment& s : parts[i].segments) {
            const double start = s.start + chunks[i].start;
            if (i > 0 && start < cuts[i - 1]) continue;
            if (i + 1 < chunks.size() && start >= cuts[i]) continue;
            merged.segments.push_back(shifted(s, chunks[i].start));
        }
    }
    merged.language = parts.empty() ? "" : parts[0].language;
    merged.model = parts.empty() ? "" : parts[0].model;
    merged.duration = chunks.empty() ? 0 : chunks.back().end;
    return merged;
}

std::string loopKey(const std::string& line) {
    std::string out;
    std::string word;
    for (const char32_t c : codePoints(line)) {
        const char32_t lower = lowerCp(c);
        if (wordChar(lower)) {
            appendUtf8(word, lower);
        } else if (!word.empty()) {
            out += (out.empty() ? "" : " ") + word;
            word.clear();
        }
    }
    if (!word.empty()) out += (out.empty() ? "" : " ") + word;
    for (const char* joiner : {"and ", "but ", "so ", "or "}) {
        if (out.rfind(joiner, 0) == 0) return out.substr(std::strlen(joiner));
    }
    return out;
}

double similarity(const std::string& left, const std::string& right) {
    const std::u32string a = codePoints(left), b = codePoints(right);
    if (a.empty() && b.empty()) return 1.0;
    std::unordered_map<char32_t, std::vector<size_t>> b2j;
    for (size_t j = 0; j < b.size(); ++j) b2j[b[j]].push_back(j);
    if (b.size() >= 200) {
        const size_t most = b.size() / 100 + 1;
        for (auto it = b2j.begin(); it != b2j.end();) it = it->second.size() > most ? b2j.erase(it) : std::next(it);
    }
    const auto longest = [&](size_t alo, size_t ahi, size_t blo, size_t bhi) {
        size_t besti = alo, bestj = blo, bestsize = 0;
        std::unordered_map<size_t, size_t> j2len;
        for (size_t i = alo; i < ahi; ++i) {
            std::unordered_map<size_t, size_t> next;
            const auto found = b2j.find(a[i]);
            if (found != b2j.end()) {
                for (const size_t j : found->second) {
                    if (j < blo) continue;
                    if (j >= bhi) break;
                    const auto prev = j > 0 ? j2len.find(j - 1) : j2len.end();
                    const size_t k = next[j] = (prev == j2len.end() ? 0 : prev->second) + 1;
                    if (k > bestsize) {
                        besti = i - k + 1;
                        bestj = j - k + 1;
                        bestsize = k;
                    }
                }
            }
            j2len = std::move(next);
        }
        while (besti > alo && bestj > blo && a[besti - 1] == b[bestj - 1]) {
            --besti;
            --bestj;
            ++bestsize;
        }
        while (besti + bestsize < ahi && bestj + bestsize < bhi && a[besti + bestsize] == b[bestj + bestsize]) ++bestsize;
        return std::array<size_t, 3>{besti, bestj, bestsize};
    };
    size_t matched = 0;
    std::vector<std::array<size_t, 4>> queue = {{0, a.size(), 0, b.size()}};
    while (!queue.empty()) {
        const auto [alo, ahi, blo, bhi] = queue.back();
        queue.pop_back();
        const auto [i, j, k] = longest(alo, ahi, blo, bhi);
        if (!k) continue;
        matched += k;
        if (alo < i && blo < j) queue.push_back({alo, i, blo, j});
        if (i + k < ahi && j + k < bhi) queue.push_back({i + k, ahi, j + k, bhi});
    }
    return 2.0 * static_cast<double>(matched) / static_cast<double>(a.size() + b.size());
}

namespace {

std::optional<std::pair<size_t, size_t>> findLoopFrom(const std::vector<Segment>& segments, double after, size_t index) {
    while (index < segments.size()) {
        std::string key = loopKey(segments[index].text);
        if (key.empty()) {
            ++index;
            continue;
        }
        size_t stop = index + 1;
        int repeats = 1;
        while (stop < segments.size()) {
            const std::string other = loopKey(segments[stop].text);
            if (!other.empty() && !(key == other || similarity(key, other) >= 0.8)) break;
            if (!other.empty()) {
                key = other;
                ++repeats;
            }
            ++stop;
        }
        while (loopKey(segments[stop - 1].text).empty()) --stop;
        if (repeats >= kLoopMinRepeats && segments[index].start >= after) return std::make_pair(index, stop);
        index = stop;
    }
    return std::nullopt;
}

// Where the run of lines ending just before `at` begins, so a search resumed there groups
// lines as a search from the start would.
size_t runStart(const std::vector<Segment>& segments, size_t at) {
    std::string key;
    size_t back = at;
    while (back > 0) {
        const std::string other = loopKey(segments[back - 1].text);
        if (!other.empty()) {
            if (!key.empty() && !(key == other || similarity(other, key) >= 0.8)) break;
            key = other;
        }
        --back;
    }
    return back;
}

}  // namespace

std::optional<std::pair<size_t, size_t>> findLoop(const std::vector<Segment>& segments, double after) {
    return findLoopFrom(segments, after, 0);
}

Transcript parseTranscript(const json& payload, const std::string& model) {
    if (!payload.is_object()) throw AsrError("Lemonade returned a transcription that is not a JSON object.");
    Transcript t;
    const json raw = payload.contains("segments") && !payload["segments"].is_null() ? payload["segments"] : json::array();
    if (!raw.is_array()) {
        throw AsrError("Lemonade returned a non-list 'segments' field. Check the Lemonade Server version.");
    }
    for (const json& r : raw) {
        if (!r.is_object()) throw AsrError("Lemonade returned a segment that is not an object: " + r.dump().substr(0, 200));
        Segment s;
        s.start = number(r, "start");
        s.end = number(r, "end");
        s.text = text(r, "text");
        s.avgLogprob = number(r, "avg_logprob");
        if (r.contains("words") && r["words"].is_array()) {
            for (const json& w : r["words"]) {
                if (!w.is_object()) throw AsrError("Lemonade returned a word that is not an object.");
                s.words.push_back({text(w, "word"), number(w, "start"), number(w, "end"), number(w, "probability")});
            }
        }
        t.segments.push_back(std::move(s));
    }
    t.language = text(payload, "language");
    if (t.language.empty()) t.language = text(payload, "detected_language");
    t.duration = payload.contains("duration") && !payload["duration"].is_null() ? number(payload, "duration") : 0;
    t.model = model;
    t.rawText = text(payload, "text");
    return t;
}

void repairLoops(Transcript& t, const std::string& source, const TranscribeHooks& hooks) {
    double after = 0;
    for (int pass = 0; pass < kLoopRepairPasses; ++pass) {
        const auto found = findLoop(t.segments, after);
        if (!found) break;
        const auto [first, stop] = *found;
        const double start = t.segments[first].start, end = t.segments[stop - 1].end;
        after = start + 0.001;
        const auto parts = loudParts(source, start, end);
        const auto from = t.segments.begin() + static_cast<std::ptrdiff_t>(first);
        const auto to = t.segments.begin() + static_cast<std::ptrdiff_t>(stop);
        if (parts.empty()) {
            t.segments.erase(from, to);
            continue;
        }
        if (hooks.progress) {
            hooks.progress("Re-transcribing " + minutes(start) + "-" + minutes(end) +
                           ", where the speech model repeated itself...");
        }
        std::vector<Segment> replaced;
        for (const auto& [partStart, partEnd] : parts) {
            for (const Segment& s : transcribeSpan(source, partStart, partEnd, t.model, hooks).segments) {
                Segment moved = shifted(s, partStart);
                if (moved.start < partEnd) {
                    moved.end = (std::min)(moved.end, partEnd);
                    replaced.push_back(std::move(moved));
                }
            }
        }
        const auto at = t.segments.erase(t.segments.begin() + static_cast<std::ptrdiff_t>(first),
                                         t.segments.begin() + static_cast<std::ptrdiff_t>(stop));
        t.segments.insert(at, replaced.begin(), replaced.end());
    }
    size_t searched = 0;
    while (const auto found = findLoopFrom(t.segments, 0, searched)) {
        const auto [first, stop] = *found;
        const auto parts = loudParts(source, t.segments[first].start, t.segments[stop - 1].end);
        if (parts.empty()) {
            t.segments.erase(t.segments.begin() + static_cast<std::ptrdiff_t>(first),
                             t.segments.begin() + static_cast<std::ptrdiff_t>(stop));
            searched = runStart(t.segments, first);
            continue;
        }
        t.unclearSpans.emplace_back(parts.front().first, parts.back().second);
        t.segments.erase(t.segments.begin() + static_cast<std::ptrdiff_t>(first + 1),
                         t.segments.begin() + static_cast<std::ptrdiff_t>(stop));
        searched = runStart(t.segments, first + 1);
    }
}

bool isFlmModel(const std::string& model) {
    const std::string lower = detail::lowerAscii(model);
    const auto edge = [](char c) { return c == '-' || c == '_' || c == '.'; };
    for (size_t at = lower.find("flm"); at != std::string::npos; at = lower.find("flm", at + 1)) {
        const bool before = at == 0 || edge(lower[at - 1]);
        const bool after = at + 3 == lower.size() || edge(lower[at + 3]);
        if (before && after) return true;
    }
    return false;
}

Transcript transcribeWav(const std::string& wavPath, const std::string& model, const TranscribeHooks& hooks) {
    if (isFlmModel(model)) {
        throw AsrError("Model '" + model + "' runs on the FLM (NPU) backend, which returns no segment or word "
                       "timestamps, so it cannot produce the timing a transcript needs. Use a whispercpp model such "
                       "as '" + std::string(kDefaultModel) + "'.");
    }
    const auto untimed = [&model](const Transcript& t) {
        if (t.segments.empty() && !detail::trim(t.rawText).empty()) {
            throw AsrError("Model '" + model + "' returned text with no timestamps, so the recording can't be split "
                           "and joined again. Use a whispercpp model such as '" + std::string(kDefaultModel) + "'.");
        }
    };
    const std::vector<Chunk> chunks = chunkPlan(readWavInfo(wavPath).seconds());
    Transcript merged;
    if (chunks.size() == 1) {
        merged = parseTranscript(hooks.post(wavPath), model);
    } else {
        std::vector<Transcript> parts;
        for (const Chunk& c : chunks) {
            char name[32];
            std::snprintf(name, sizeof(name), "chunk-%04d.json", c.index);
            const fs::path saved = hooks.checkpointDir.empty() ? fs::path() : fs::u8path(hooks.checkpointDir) / name;
            std::error_code ec;
            if (!saved.empty() && fs::is_regular_file(saved, ec)) {
                const json kept = parseBoundedJsonOrDiscarded(readFile(saved));
                if (!kept.is_discarded()) {
                    parts.push_back(parseTranscript(kept, model));
                    untimed(parts.back());
                    if (hooks.chunkDone) hooks.chunkDone(c.end / chunks.back().end);
                    continue;
                }
                fs::remove(saved, ec);
                if (hooks.progress) {
                    hooks.progress("The saved copy of chunk " + std::to_string(c.index + 1) +
                                   " was damaged, so it is transcribed again.");
                }
            }
            if (hooks.progress) {
                hooks.progress("Transcribing chunk " + std::to_string(c.index + 1) + " of " +
                               std::to_string(chunks.size()) + " (" + minutes(c.start) + "-" + minutes(c.end) + " of " +
                               minutes(chunks.back().end) + ")...");
            }
            json payload;
            {
                const Removed tmp{spanFile(hooks)};
                writeWavSpan(wavPath, c.start, c.end, tmp.path.u8string());
                payload = hooks.post(tmp.path.u8string());
            }
            parts.push_back(parseTranscript(payload, model));
            untimed(parts.back());
            if (!saved.empty()) {
                const fs::path partial = fs::path(saved).replace_extension(".part");
                fs::create_directories(saved.parent_path(), ec);
                if (!ec) {
                    std::ofstream out(partial, std::ios::binary | std::ios::trunc);
                    out << payload.dump();
                    out.close();
                    if (out.fail()) ec = std::make_error_code(std::errc::io_error);
                }
                if (!ec) fs::rename(partial, saved, ec);
                if (ec) {
                    std::error_code ignored;
                    fs::remove(partial, ignored);
                    if (hooks.progress) {
                        hooks.progress("Could not keep chunk " + std::to_string(c.index + 1) + " on disk (" +
                                       ec.message() + "); if this run stops, that chunk is transcribed again.");
                    }
                }
            }
            if (hooks.chunkDone) hooks.chunkDone(c.end / chunks.back().end);
        }
        merged = mergeChunks(parts, chunks);
    }
    repairLoops(merged, wavPath, hooks);
    return merged;
}

}  // namespace gaia::asr
