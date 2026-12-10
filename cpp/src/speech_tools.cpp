// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/speech_tools.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <memory>
#include <optional>
#include <random>
#include <regex>
#include <set>
#include <sstream>

#include "gaia/document_index.h"
#include "gaia/http_client.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

namespace dict = dictation;

constexpr int kSynthTimeoutSec = 120;
constexpr double kMinSpeed = 0.5;
constexpr double kMaxSpeed = 2.0;

// Faster than any voice speaks, so speech much shorter than this is cut off.
constexpr double kMaxWordsPerSecond = 3.0;
constexpr double kTruncatedFraction = 0.25;
constexpr size_t kMinWordsToCheck = 10;

const char* const kSpeechDownloadHint =
    "To download it, read any reply aloud once: press Read aloud under a reply in the Agent UI, or type /read-aloud "
    "in the TUI. Then ask again.";
const char* const kSpeechSetupHint =
    "Open Settings > Setup in the Agent UI and press Run setup again, or run /setup in the TUI, then ask again.";

/// Kokoro voices Lemonade's kokoro-v1 accepts; an unknown one is a 500.
const std::set<std::string>& kokoroVoices() {
    static const std::set<std::string> voices = {
        "af_alloy", "af_aoede", "af_bella",   "af_jessica", "af_kore",  "af_nicole", "af_nova",  "af_river",
        "af_sarah", "af_sky",   "am_adam",    "am_echo",    "am_eric",  "am_fenrir", "am_liam",  "am_michael",
        "am_onyx",  "am_puck",  "bf_alice",   "bf_emma",    "bf_isabella", "bf_lily", "bm_daniel", "bm_fable",
        "bm_george", "bm_lewis"};
    return voices;
}

/// A tool call the user stopped.
struct Stopped {};

/// A tool's refusal, returned to the model as {"status":"error","error":...}.
struct Refusal : std::runtime_error {
    using std::runtime_error::runtime_error;
};

json errorResult(const std::string& why) { return {{"status", "error"}, {"error", why}}; }

std::string lowerExt(const fs::path& p) {
    std::string e = p.extension().u8string();
    std::transform(e.begin(), e.end(), e.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return e;
}

/// "wav" or "mp3" for a speech file name, else "".
std::string formatOf(const fs::path& p) {
    const std::string ext = lowerExt(p);
    if (ext == ".wav") return "wav";
    if (ext == ".mp3") return "mp3";
    return "";
}

size_t wordCount(const std::string& s) {
    std::istringstream in(s);
    std::string w;
    size_t n = 0;
    while (in >> w) ++n;
    return n;
}

std::string fixed(double v, int places) {
    char buf[64];
    std::snprintf(buf, sizeof buf, "%.*f", places, v);
    return buf;
}

double rounded(double v, int places) {
    const double scale = std::pow(10.0, places);
    return std::round(v * scale) / scale;
}

std::string joinWords(const std::vector<std::string>& items) {
    if (items.size() <= 1) return items.empty() ? "" : items[0];
    std::string out;
    for (size_t i = 0; i + 1 < items.size(); ++i) out += (i ? ", " : "") + items[i];
    return out + " and " + items.back();
}

std::string serverMessage(const HttpError& e) {
    try {
        const json body = json::parse(e.body());
        if (body.contains("error")) {
            const json& err = body["error"];
            return err.is_object() ? err.value("message", err.dump()) : err.dump();
        }
    } catch (const std::exception&) {
    }
    return e.body().empty() ? e.what() : e.body().substr(0, 300);
}

HttpClient clientFor(const MediaEndpoint& ep, int timeoutSec) {
    HttpClientConfig cfg;
    cfg.baseUrl = ep.baseUrl;
    cfg.timeoutSec = timeoutSec;
    if (!ep.apiKey.empty()) cfg.defaultHeaders["Authorization"] = "Bearer " + ep.apiKey;
    return HttpClient(cfg);
}

/// A Lemonade failure in words: what failed and what to do.
std::runtime_error lemonadeError(const HttpError& e, const MediaEndpoint& ep, const std::string& what) {
    const std::string where = redactUrlCredentials(ep.baseUrl);
    if (e.status() == 401) {
        return std::runtime_error("Lemonade rejected the API key (401 Unauthorized) on " + what +
                                  ". Verify LEMONADE_API_KEY is correct.");
    }
    if (e.status() == 0) {
        return std::runtime_error("Lemonade Server is not reachable at " + where + " (" + e.what() +
                                  "). Start GAIA's model server (open the GAIA app, or run gaia daemon start), then "
                                  "try again.");
    }
    return std::runtime_error("Lemonade returned " + std::to_string(e.status()) + " for " + what + " at " + where +
                              ": " + serverMessage(e));
}

/// The speech model is in Lemonade's catalog, is a TTS model, and is downloaded. Never pulls it:
/// a download is the user's choice in the apps, not something a chat turn starts.
void checkModelAvailable(const MediaEndpoint& ep, const std::string& model) {
    json catalog;
    try {
        HttpClient http = clientFor(ep, 30);
        catalog = json::parse(http.get("/models?show_all=true").body);
    } catch (const HttpError& e) {
        throw lemonadeError(e, ep, "the model catalog");
    } catch (const json::exception& e) {
        throw std::runtime_error("Lemonade's model catalog is not JSON (" + std::string(e.what()) +
                                 "). Check the Lemonade Server version.");
    }
    if (!catalog.contains("data") || !catalog["data"].is_array()) {
        throw std::runtime_error("Unexpected model catalog from Lemonade: expected a 'data' list. Check the Lemonade "
                                 "Server version.");
    }
    for (const auto& entry : catalog["data"]) {
        if (!entry.is_object() || entry.value("id", "") != model) continue;
        std::vector<std::string> labels;
        if (entry.contains("labels") && entry["labels"].is_array()) {
            for (const auto& l : entry["labels"]) {
                if (l.is_string()) labels.push_back(l.get<std::string>());
            }
        }
        if (std::find(labels.begin(), labels.end(), "tts") == labels.end()) {
            std::string listed;
            for (const auto& l : labels) listed += (listed.empty() ? "" : ", ") + l;
            throw std::runtime_error("Lemonade model '" + model + "' is not a TTS model (labels: " +
                                     (listed.empty() ? "none" : listed) + ").");
        }
        if (!(entry.contains("downloaded") && entry["downloaded"].is_boolean() && entry["downloaded"].get<bool>())) {
            std::string size;
            if (entry.contains("size") && entry["size"].is_number()) {
                size = " (~" + fixed(entry["size"].get<double>(), 2) + " GB)";
            }
            throw std::runtime_error("TTS model '" + model + "' is not downloaded" + size +
                                     ", and GAIA will not download speech models during a chat. " +
                                     kSpeechDownloadHint);
        }
        return;
    }
    throw std::runtime_error("Lemonade has no TTS model '" + model + "' in its catalog, so it cannot record speech "
                             "yet. " + std::string(kSpeechSetupHint));
}

/// Refuse speech far too short to have said `text`: a runtime that answers every request
/// with a fraction of a second would otherwise be saved as if whole.
void checkSpeechLength(const std::string& text, double seconds, double speed) {
    const size_t words = wordCount(text);
    if (words < kMinWordsToCheck) return;
    const double fastest = static_cast<double>(words) / (kMaxWordsPerSecond * (std::max)(speed, 0.01));
    if (seconds >= fastest * kTruncatedFraction) return;
    throw std::runtime_error(
        "Lemonade's speech model returned " + fixed(seconds, 1) + " s of audio for " + std::to_string(words) +
        " words, which take at least " + fixed(fastest, 0) +
        " s to say, so the speech is cut off and GAIA did not use it. This is a fault in Lemonade's text-to-speech "
        "runtime: update Lemonade Server and try again, and check its log for the speech request. Known issue: "
        "https://github.com/amd/gaia/issues/8831");
}

/// One /audio/speech reply for `text`.
HttpResponse speechResponse(const MediaEndpoint& ep, const std::string& model, const std::string& text,
                            const std::string& voice, double speed, const std::string& format) {
    const json body = {{"model", model}, {"input", text}, {"voice", voice}, {"speed", speed},
                       {"response_format", format}};
    try {
        HttpClient http = clientFor(ep, kSynthTimeoutSec);
        return http.post("/audio/speech", body.dump());
    } catch (const HttpError& e) {
        if (e.status() == 0 && std::string(e.what()).find("timeout") != std::string::npos) {
            throw std::runtime_error("Speech synthesis timed out after " + std::to_string(kSynthTimeoutSec) +
                                     "s for " + std::to_string(text.size()) +
                                     " characters. Try again with shorter text.");
        }
        throw lemonadeError(e, ep, "speech");
    }
}

struct Piece {
    std::string data;  // bare MP3 frames, or 16-bit little-endian PCM
    double seconds = 0;
    std::vector<int> shape;  // what two pieces must share to join into one file
};

Piece speakMp3(const MediaEndpoint& ep, const std::string& model, const std::string& text, const std::string& voice,
               double speed) {
    const HttpResponse r = speechResponse(ep, model, text, voice, speed, "mp3");
    std::string type = r.header("Content-Type");
    std::transform(type.begin(), type.end(), type.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    if (type.rfind("audio/mpeg", 0) != 0) {
        throw std::runtime_error("Lemonade returned '" + (type.empty() ? std::string("no content type") : type) +
                                 "' for an mp3 speech request; expected 'audio/mpeg'. Check the Lemonade Server "
                                 "version, or save the speech as WAV.");
    }
    Piece p;
    try {
        std::tie(p.data, p.seconds) = SpeechTools::mp3Frames(r.body);
    } catch (const std::invalid_argument& e) {
        throw std::runtime_error(std::string("Lemonade returned MP3 speech that cannot be read: ") + e.what() +
                                 ". Save the speech as WAV instead.");
    }
    const auto b = [&](size_t i) { return static_cast<unsigned char>(p.data[i]); };
    p.shape = {(b(1) >> 3) & 0x03, (b(2) >> 2) & 0x03, b(3) >> 6};
    checkSpeechLength(text, p.seconds, speed);
    return p;
}

Piece speakPcm(const MediaEndpoint& ep, const std::string& model, const std::string& text, const std::string& voice,
               double speed) {
    const HttpResponse r = speechResponse(ep, model, text, voice, speed, "pcm");
    const std::string type = r.header("Content-Type");
    static const std::regex l16(R"(^audio/l16\b)", std::regex::icase);
    static const std::regex rateRe(R"(\brate=(\d{1,7}))", std::regex::icase);
    std::smatch m;
    if (!std::regex_search(type, l16) || !std::regex_search(type, m, rateRe)) {
        throw std::runtime_error("Lemonade returned '" + (type.empty() ? std::string("no content type") : type) +
                                 "' for a pcm speech request; expected 'audio/l16;rate=<hz>'. Check the Lemonade "
                                 "Server version.");
    }
    const int rate = std::stoi(m.str(1));
    if (rate <= 0) {
        throw std::runtime_error("Lemonade returned an unusable sample rate in '" + type +
                                 "'. Check the Lemonade Server version.");
    }
    if (r.body.size() % 2) {
        throw std::runtime_error("Lemonade returned " + std::to_string(r.body.size()) +
                                 " bytes of 16-bit PCM, an odd count, so the audio is truncated.");
    }
    Piece p;
    p.data = r.body;
    p.seconds = static_cast<double>(r.body.size() / 2) / rate;
    p.shape = {rate};
    checkSpeechLength(text, p.seconds, speed);
    return p;
}

void putLE(std::string& out, uint32_t v, int bytes) {
    for (int i = 0; i < bytes; ++i) out.push_back(static_cast<char>((v >> (8 * i)) & 0xFF));
}

std::string wavHeader(uint32_t rate, uint32_t dataBytes) {
    std::string h = "RIFF";
    putLE(h, 36 + dataBytes, 4);
    h += "WAVEfmt ";
    putLE(h, 16, 4);
    putLE(h, 1, 2);  // PCM
    putLE(h, 1, 2);  // mono
    putLE(h, rate, 4);
    putLE(h, rate * 2, 4);
    putLE(h, 2, 2);
    putLE(h, 16, 2);
    h += "data";
    putLE(h, dataBytes, 4);
    return h;
}

/// Speak `pieces` in order into one WAV or MP3 at `target`; return its seconds. Audio goes to
/// disk piece by piece. `onPiece(index, total)` runs before each piece and may throw to stop.
/// A failed or stopped run leaves no file behind.
double synthesizeFile(const MediaEndpoint& ep, const std::string& model, const std::vector<std::string>& pieces,
                      const fs::path& target, const std::string& voice, double speed, const std::string& format,
                      const std::function<void(size_t, size_t)>& onPiece) {
    if (pieces.empty()) throw std::invalid_argument("text to speak must not be empty.");
    std::ofstream out;
    std::vector<int> shape;
    uint64_t dataBytes = 0;
    double seconds = 0;
    try {
        for (size_t i = 0; i < pieces.size(); ++i) {
            if (onPiece) onPiece(i + 1, pieces.size());
            const Piece p = format == "mp3" ? speakMp3(ep, model, pieces[i], voice, speed)
                                            : speakPcm(ep, model, pieces[i], voice, speed);
            if (shape.empty()) {
                shape = p.shape;
                out.open(target, std::ios::binary | std::ios::trunc);
                if (!out) throw std::runtime_error("Can't write " + target.u8string());
                if (format == "wav") out << wavHeader(static_cast<uint32_t>(shape[0]), 0);
            } else if (p.shape != shape) {
                throw std::runtime_error("Lemonade changed the speech format part-way through (piece " +
                                         std::to_string(i + 1) + " of " + std::to_string(pieces.size()) +
                                         "), so the pieces cannot be joined into one file. Try again.");
            }
            out.write(p.data.data(), static_cast<std::streamsize>(p.data.size()));
            dataBytes += p.data.size();
            seconds += p.seconds;
        }
        if (format == "wav") {
            if (dataBytes > 0xFFFFFFFFull - 36) throw std::runtime_error("The recording is too long for one WAV file.");
            out.seekp(0);
            out << wavHeader(static_cast<uint32_t>(shape[0]), static_cast<uint32_t>(dataBytes));
        }
        out.close();
        if (out.fail()) throw std::runtime_error("Writing " + target.u8string() + " failed (the disk may be full).");
        return seconds;
    } catch (...) {
        if (out.is_open()) out.close();
        std::error_code ec;
        fs::remove(target, ec);
        throw;
    }
}

/// The voice and speed to speak in: the caller's, else the user's saved read-aloud ones.
std::pair<std::string, double> speechSettings(const SpeechToolsOptions& o, const json& args) {
    std::string voice = args.contains("voice") && args["voice"].is_string() ? args["voice"].get<std::string>() : "";
    std::optional<double> speed;
    if (args.contains("speed") && args["speed"].is_number()) speed = args["speed"].get<double>();
    if (voice.empty() || !speed) {
        std::pair<std::string, double> saved{"", 1.0};
        if (o.savedVoice) {
            try {
                saved = o.savedVoice();
            } catch (const std::exception& e) {
                throw Refusal(e.what());
            }
        }
        if (voice.empty()) voice = saved.first.empty() ? SpeechTools::kDefaultVoice : saved.first;
        if (!speed) speed = saved.second;
    }
    if (!kokoroVoices().count(voice)) {
        std::string all;
        for (const auto& v : kokoroVoices()) all += (all.empty() ? "" : ", ") + v;
        throw Refusal("Unknown Kokoro voice '" + voice + "'. Choose one of: " + all + ".");
    }
    if (!(*speed >= kMinSpeed && *speed <= kMaxSpeed)) {
        throw Refusal("speed must be between " + fixed(kMinSpeed, 1) + " and " + fixed(kMaxSpeed, 1) + ".");
    }
    return {voice, *speed};
}

/// A fresh path in GAIA's audio folder for one recording.
fs::path newSpeechFile(const SpeechToolsOptions& o, const std::string& prefix, const std::string& format,
                       const std::string& nameHint = "") {
    const std::string folder = o.audioFolder ? o.audioFolder() : "";
    if (folder.empty()) {
        throw std::runtime_error("GAIA's audio folder is not known: set HOME (USERPROFILE on Windows) or GAIA_HOME.");
    }
    const fs::path dir = fs::u8path(folder);
    std::error_code ec;
    fs::create_directories(dir, ec);
    if (ec) throw std::runtime_error("Can't create GAIA's audio folder " + dir.u8string() + ": " + ec.message());
    std::string hint;
    for (const char c : nameHint) {
        const bool keep = std::isalnum(static_cast<unsigned char>(c)) && static_cast<unsigned char>(c) < 0x80;
        if (keep) {
            hint += c;
        } else if (!hint.empty() && hint.back() != '_') {
            hint += '_';
        }
    }
    if (hint.size() > 24) hint.resize(24);
    while (!hint.empty() && hint.back() == '_') hint.pop_back();
    const std::time_t now = std::time(nullptr);
    std::tm tm{};
#ifdef _WIN32
    localtime_s(&tm, &now);
#else
    localtime_r(&now, &tm);
#endif
    char stamp[32];
    std::strftime(stamp, sizeof stamp, "%Y%m%d_%H%M%S", &tm);
    static std::atomic<unsigned> counter{0};
    std::mt19937 rng(static_cast<unsigned>(std::chrono::steady_clock::now().time_since_epoch().count()) + counter++);
    char id[8];
    std::snprintf(id, sizeof id, "%06x", static_cast<unsigned>(rng() & 0xFFFFFF));
    std::string stem = prefix;
    if (!hint.empty()) stem += "_" + hint;
    stem += std::string("_") + stamp + "_" + id;
    return dir / fs::u8path(stem + "." + format);
}

/// Copy a finished recording or script to where the user asked, through a ".part" file so a
/// failed copy never leaves half a file under the name the user asked for.
void copyForUser(const fs::path& source, const fs::path& destination) {
    const fs::path partial = destination.parent_path() / fs::u8path(destination.filename().u8string() + ".part");
    std::error_code ec;
    if (destination.has_parent_path()) fs::create_directories(destination.parent_path(), ec);
    if (!ec) fs::copy_file(source, partial, fs::copy_options::overwrite_existing, ec);
    if (!ec) fs::rename(partial, destination, ec);
    if (ec) {
        std::error_code ignored;
        fs::remove(partial, ignored);
        throw Refusal(source.filename().u8string() + " was made, but the copy to " + destination.u8string() +
                      " could not be saved: " + ec.message() + ". The original is kept at " + source.u8string() +
                      ". Ask the user for another place to save it, then copy it there.");
    }
}

/// The name an Agent UI attachment's copy stands for (".../chat/uploads/<12 hex>_<name>"), else the file's own.
std::string displayFileName(const fs::path& path) {
    const std::string name = path.filename().u8string();
    const fs::path parent = path.parent_path();
    if (parent.filename() == "uploads" && parent.parent_path().filename() == "chat") {
        static const std::regex copy("^[0-9a-f]{12}_(.+)$");
        std::smatch m;
        if (std::regex_match(name, m, copy)) return m.str(1);
    }
    return name;
}

std::string checked(const SpeechToolsOptions& o, const fs::path& path) {
    return o.checkPath ? o.checkPath(path.u8string()) : "";
}

void progress(const SpeechToolsOptions& o, const std::string& message) {
    if (o.progress) o.progress(message);
}

void stopIfCancelled(const SpeechToolsOptions& o) {
    if (o.cancelled && o.cancelled()) throw Stopped{};
}

/// Document text with "[Page N]" lines, and whether it is Markdown. Throws DictationError.
std::pair<std::string, bool> documentText(const fs::path& source, const std::string& name) {
    const std::string ext = lowerExt(source);
    static const std::set<std::string> kText = {".txt", ".text", ".md", ".markdown"};
    if (ext != ".pdf" && ext != ".docx" && !kText.count(ext)) {
        throw dict::DictationError(name + " is not a document GAIA can dictate. It reads .docx, .md, .markdown, "
                                   ".pdf, .text and .txt files. For another format, read its text and pass that to "
                                   "text_to_speech.");
    }
    std::string text;
    try {
        for (const auto& [page, body] : DocumentIndex::extractPages(source.u8string())) {
            if (page > 0) text += "[Page " + std::to_string(page) + "]\n";
            text += body;
            text += "\n\n";
        }
    } catch (const MissingDocumentReader&) {
        throw;
    } catch (const std::runtime_error& e) {
        throw dict::DictationError(e.what());
    }
    if (text.find_first_not_of(" \t\r\n\f") == std::string::npos) {
        throw dict::DictationError(name + " has no text to dictate.");
    }
    return {text, ext == ".md" || ext == ".markdown"};
}

json textToSpeech(const SpeechToolsOptions& o, const json& a) {
    const std::string text = a.value("text", "");
    const auto [voice, speed] = speechSettings(o, a);
    if (text.find_first_not_of(" \t\r\n") == std::string::npos) return errorResult("text to speak must not be empty.");
    std::optional<fs::path> destination;
    std::string format = "wav";
    const std::string outputPath = a.value("output_path", "");
    if (!outputPath.empty()) {
        destination = fs::u8path(outputPath);
        if (const std::string why = checked(o, *destination); !why.empty()) return errorResult(why);
        format = formatOf(*destination);
        if (format.empty()) return errorResult("output_path must end in .wav or .mp3 for local speech output.");
    }
    const MediaEndpoint ep = o.endpoint();
    checkModelAvailable(ep, o.model);
    std::string trimmed = text;
    trimmed.erase(0, trimmed.find_first_not_of(" \t\r\n"));
    trimmed.erase(trimmed.find_last_not_of(" \t\r\n") + 1);
    const auto pieces = dict::splitText(trimmed, dict::kSpeechChunkChars);
    const fs::path audio = newSpeechFile(o, "speech", format);
    const double duration = synthesizeFile(ep, o.model, pieces, audio, voice, speed, format,
                                           [&](size_t, size_t) { stopIfCancelled(o); });
    try {
        if (destination) copyForUser(audio, *destination);
    } catch (const Refusal& e) {
        return {{"status", "error"}, {"error", e.what()}, {"kept_at", audio.u8string()}};
    }
    const fs::path saved = destination ? *destination : audio;
    std::error_code ec;
    if (!fs::is_regular_file(saved, ec) || fs::file_size(saved, ec) == 0) {
        return errorResult("Speech synthesis did not create a non-empty file at " + saved.u8string() + ".");
    }
    json result = {{"status", "success"},
                   {"output_path", saved.u8string()},
                   {"file_path", saved.u8string()},
                   {"audio_path", audio.u8string()},
                   {"duration_seconds", rounded(duration, 2)},
                   {"format", format},
                   {"voice", voice},
                   {"model", o.model},
                   {"chunks", pieces.size()}};
    if (destination) result["saved_to"] = destination->u8string();
    return result;
}

/// (user's audio path or none, format). Throws Refusal.
std::pair<std::optional<fs::path>, std::string> dictationDestination(const SpeechToolsOptions& o,
                                                                     const std::string& stem, std::string outputPath,
                                                                     std::string format) {
    if (format != "mp3" && format != "wav") {
        throw Refusal("audio_format must be one of wav, mp3; got '" + format + "'.");
    }
    if (outputPath.empty()) return {std::nullopt, format};
    // A trailing separator names a folder even when the name has a dot.
    while (!outputPath.empty() && std::isspace(static_cast<unsigned char>(outputPath.back()))) outputPath.pop_back();
    const bool namesFolder = !outputPath.empty() && (outputPath.back() == '/' || outputPath.back() == '\\');
    if (namesFolder) {
        while (outputPath.size() > 1 && (outputPath.back() == '/' || outputPath.back() == '\\')) outputPath.pop_back();
    }
    fs::path destination = fs::u8path(outputPath);
    std::error_code ec;
    if (namesFolder || fs::is_directory(destination, ec) || !destination.has_extension()) {
        destination /= fs::u8path(stem + "." + format);
    } else {
        const std::string named = formatOf(destination);
        if (named.empty()) {
            throw Refusal("output_path must be a folder or a file ending in .mp3 or .wav; got '" +
                          destination.filename().u8string() + "'.");
        }
        format = named;
    }
    if (const std::string why = checked(o, destination); !why.empty()) throw Refusal(why);
    return {destination, format};
}

json dictateDocument(const SpeechToolsOptions& o, const json& a) {
    const std::string filePath = a.value("file_path", "");
    if (filePath.find_first_not_of(" \t\r\n") == std::string::npos) return errorResult("file_path names no document.");
    std::string trimmedPath = filePath;
    trimmedPath.erase(0, trimmedPath.find_first_not_of(" \t\r\n"));
    trimmedPath.erase(trimmedPath.find_last_not_of(" \t\r\n") + 1);
    const fs::path source = fs::u8path(trimmedPath);
    if (const std::string why = checked(o, source); !why.empty()) return errorResult(why);
    std::error_code ec;
    if (!fs::is_regular_file(source, ec)) {
        return errorResult(source.u8string() + " is not a file. Check the path, or ask the user where the document is.");
    }
    const std::string form = a.value("form", "auto");
    const std::string pages = a.value("pages", "");
    const auto [voice, speed] = speechSettings(o, a);
    // An attachment's stored copy carries an id; speak of it by its own name.
    const std::string name = displayFileName(source);
    const std::string stem = fs::u8path(name).stem().u8string();
    auto [userAudio, format] = dictationDestination(o, stem, a.value("output_path", ""), a.value("audio_format", "mp3"));

    const auto started = std::chrono::steady_clock::now();
    std::optional<fs::path> audio;
    std::string chosen;
    std::vector<std::string> reasons;
    std::vector<long long> leftOut;
    std::optional<fs::path> scriptFile, userScript;
    std::string scriptNotCopied;
    std::vector<int> spokenPages;
    std::vector<std::string> pieces;
    double duration = 0;
    try {
        progress(o, "Reading " + name);
        auto [text, isMarkdown] = documentText(source, name);
        if (!pages.empty()) text = dict::selectPages(text, pages, name);
        if (dict::charLength(text) > dict::kMaxDictationChars) throw dict::tooLongError(text, name);
        for (const auto& [n, body] : dict::splitPages(text)) {
            (void)body;
            if (n) spokenPages.push_back(n);
        }
        std::tie(chosen, reasons) = dict::chooseForm(text, form);
        if (chosen == dict::kListening && !o.ask) {
            throw dict::DictationError("This agent has no chat model to rewrite " + name +
                                       " for listening. Dictate it with form='as_written'.");
        }
        // Before the rewrite: a missing voice must not cost its model calls.
        const MediaEndpoint ep = o.endpoint();
        checkModelAvailable(ep, o.model);

        std::optional<std::string> script;
        std::vector<dict::Block> blocks;
        if (chosen == dict::kListening) {
            if (userAudio) {
                // Asked for before the work: the script is a second file in the user's folder.
                userScript = userAudio->parent_path() / fs::u8path(userAudio->stem().u8string() + ".script.md");
                if (const std::string why = checked(o, *userScript); !why.empty()) return errorResult(why);
            }
            script = dict::rewriteForListening(
                text, stem, o.ask,
                [&](size_t index, size_t total) {
                    stopIfCancelled(o);
                    progress(o, "Writing the listening script: part " + std::to_string(index) + " of " +
                                    std::to_string(total));
                },
                &leftOut);
            blocks = dict::markdownBlocks(*script);
        } else if (isMarkdown) {
            blocks = dict::markdownBlocks(text);
        } else {
            blocks = dict::plainBlocks(text);
        }
        pieces = dict::speechPieces(blocks);
        if (pieces.empty()) throw dict::DictationError(name + " left nothing to say once page marks were removed.");
        stopIfCancelled(o);

        const long minutes = (std::max)(1L, std::lround(dict::spokenMinutes(pieces)));
        audio = newSpeechFile(o, "dictation", format, stem);
        duration = synthesizeFile(ep, o.model, pieces, *audio, voice, speed, format, [&](size_t index, size_t total) {
            stopIfCancelled(o);
            progress(o, "Recording about " + std::to_string(minutes) + " min of audio: part " + std::to_string(index) +
                            " of " + std::to_string(total));
        });
        if (script) {
            scriptFile = audio->parent_path() / fs::u8path(audio->stem().u8string() + ".script.md");
            std::ofstream out(*scriptFile, std::ios::binary);
            out << *script;
            out.close();
            if (out.fail()) {
                return {{"status", "error"},
                        {"error", "The audio was recorded but its listening script could not be saved to " +
                                      scriptFile->u8string() + "."},
                        {"kept_at", audio->u8string()}};
            }
        }
        if (userAudio) {
            copyForUser(*audio, *userAudio);
            if (scriptFile && userScript) {
                try {
                    copyForUser(*scriptFile, *userScript);
                } catch (const Refusal& e) {
                    // The audio is where the user asked; say only what is missing.
                    scriptNotCopied = e.what();
                    userScript.reset();
                }
            }
        }
    } catch (const Stopped&) {
        if (audio) fs::remove(*audio, ec);
        return {{"status", "cancelled"},
                {"message", "Stopped before " + name + " was fully recorded; no audio was saved."}};
    } catch (const Refusal& e) {
        json r = errorResult(e.what());
        if (audio) r["kept_at"] = audio->u8string();
        return r;
    }

    std::string why;
    if (chosen == dict::kListening) {
        why = !reasons.empty() && form == "auto" ? "rewritten for listening because it has " + joinWords(reasons)
                                                 : "rewritten for listening, as asked";
    } else {
        why = form == "auto" ? "read as written; nothing in it needed rewording for the ear"
                             : "read as written, as asked" +
                                   (reasons.empty() ? std::string()
                                                    : "; its " + joinWords(reasons) + " are read out literally");
    }
    size_t words = 0;
    for (const auto& p : pieces) words += wordCount(p);
    const double took =
        std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    json result = {{"status", "success"},
                   {"document", name},
                   {"form", chosen},
                   {"form_reason", why},
                   {"audio_path", audio->u8string()},
                   {"file_path", (userAudio ? *userAudio : *audio).u8string()},
                   {"duration_seconds", rounded(duration, 2)},
                   {"format", format},
                   {"size_bytes", fs::file_size(*audio, ec)},
                   {"voice", voice},
                   {"model", o.model},
                   {"words", words},
                   {"chunks", pieces.size()},
                   {"generation_time_s", rounded(took, 1)}};
    if (!spokenPages.empty()) {
        result["pages"] = std::to_string(spokenPages.front()) + "-" + std::to_string(spokenPages.back());
    }
    if (userAudio) result["saved_to"] = userAudio->u8string();
    if (scriptFile) result["script_path"] = (userScript ? *userScript : *scriptFile).u8string();
    if (!scriptNotCopied.empty()) result["script_not_copied"] = scriptNotCopied;
    if (!leftOut.empty()) {
        std::set<long long> unique(leftOut.begin(), leftOut.end());
        std::string listed;
        size_t shown = 0;
        for (const long long n : unique) {
            if (shown++ == 12) break;
            std::string digits = std::to_string(n), grouped;
            for (size_t i = 0; i < digits.size(); ++i) {
                if (i && (digits.size() - i) % 3 == 0) grouped += ',';
                grouped += digits[i];
            }
            listed += (listed.empty() ? "" : ", ") + grouped;
        }
        result["figures_left_out"] = "The listening script does not say these figures from the document: " + listed +
                                     ". They may be page or reference numbers dropped on purpose; tell the user so "
                                     "they can check the script.";
    }
    return result;
}

/// Runs a tool body, turning a failure into the error result the model reads.
json guarded(const std::function<json()>& body) {
    try {
        return body();
    } catch (const Stopped&) {
        return {{"status", "cancelled"}, {"message", "Stopped before the speech was recorded; no audio was saved."}};
    } catch (const std::exception& e) {
        return errorResult(e.what());
    }
}

bool writesForUser(const json& args) {
    return args.contains("output_path") && args["output_path"].is_string() &&
           args["output_path"].get<std::string>().find_first_not_of(" \t\r\n") != std::string::npos;
}

}  // namespace

std::string SpeechTools::unofferedReason() {
#if defined(_WIN32) || defined(__linux__)
    return "";
#else
#ifdef __APPLE__
    const std::string name = "macOS";
#else
    const std::string name = "this platform";
#endif
    return "Reading aloud and dictation aren't offered on " + name +
           " yet, because GAIA hasn't verified its local voice there. They work on Windows and Linux; follow "
           "https://github.com/amd/gaia/issues/8831 for " + name + ".";
#endif
}

std::pair<std::string, double> SpeechTools::mp3Frames(const std::string& data) {
    static const int kBitrates[2][15] = {
        {0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160},       // MPEG-2 / 2.5
        {0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320}};  // MPEG-1
    auto rates = [](int version) -> const int* {
        static const int mpeg1[3] = {44100, 48000, 32000}, mpeg2[3] = {22050, 24000, 16000},
                         mpeg25[3] = {11025, 12000, 8000};
        return version == 3 ? mpeg1 : version == 2 ? mpeg2 : mpeg25;
    };
    const auto b = [&](size_t i) { return static_cast<unsigned char>(data[i]); };
    size_t start = 0, end = data.size();
    if (data.size() >= 10 && data.compare(0, 3, "ID3") == 0) {
        const size_t size = (static_cast<size_t>(b(6)) << 21) | (static_cast<size_t>(b(7)) << 14) |
                            (static_cast<size_t>(b(8)) << 7) | b(9);
        start = 10 + size + ((b(5) & 0x10) ? 10 : 0);
    }
    if (end >= start + 128 && data.compare(end - 128, 3, "TAG") == 0) end -= 128;
    size_t position = start;
    double seconds = 0;
    while (position < end) {
        if (position + 4 > end || b(position) != 0xFF || (b(position + 1) & 0xE0) != 0xE0) {
            throw std::invalid_argument("no MPEG frame at byte " + std::to_string(position));
        }
        const int version = (b(position + 1) >> 3) & 0x03;
        const int layer = (b(position + 1) >> 1) & 0x03;
        const int bitrateIndex = b(position + 2) >> 4;
        const int rateIndex = (b(position + 2) >> 2) & 0x03;
        if (version == 1 || layer != 1 || bitrateIndex == 0 || bitrateIndex == 15 || rateIndex == 3) {
            throw std::invalid_argument("unsupported MPEG frame header at byte " + std::to_string(position));
        }
        const bool mpeg1 = version == 3;
        const int rate = rates(version)[rateIndex];
        const long bitrate = static_cast<long>(kBitrates[mpeg1 ? 1 : 0][bitrateIndex]) * 1000;
        const int samples = mpeg1 ? 1152 : 576;
        const size_t length = static_cast<size_t>(samples / 8 * bitrate / rate + ((b(position + 2) >> 1) & 0x01));
        if (position + length > end) throw std::invalid_argument("the last MPEG frame is cut short");
        if (position == start) {
            // A Xing/Info or VBRI header's frame count describes this piece alone.
            const bool mono = (b(position + 3) >> 6) == 0x03;
            const size_t sideInfo = mpeg1 ? (mono ? 17 : 32) : (mono ? 9 : 17);
            const size_t tag = position + 4 + sideInfo;
            const bool info = (tag + 4 <= end && (data.compare(tag, 4, "Xing") == 0 || data.compare(tag, 4, "Info") == 0)) ||
                              (position + 40 <= end && data.compare(position + 36, 4, "VBRI") == 0);
            if (info) {
                start = position = position + length;
                continue;
            }
        }
        position += length;
        seconds += static_cast<double>(samples) / rate;
    }
    if (position == start) throw std::invalid_argument("no MPEG frames");
    return {data.substr(start, end - start), seconds};
}

void SpeechTools::registerAll(ToolRegistry& registry, SpeechToolsOptions options) {
    if (!unofferedReason().empty() || !options.endpoint) return;
    auto opts = std::make_shared<SpeechToolsOptions>(std::move(options));

    ToolInfo t;
    t.name = "text_to_speech";
    t.description =
        "Turn text into one audio file with the installed local voice. Use when the user asks to hear, narrate or "
        "save text as audio; to read a whole document aloud use dictate_document. Never downloads a model. The audio "
        "is kept in GAIA's audio folder, where the app plays it; output_path adds a copy where the user asked.";
    t.parameters = {
        {"text", ToolParamType::STRING, true, "Text to speak."},
        {"output_path", ToolParamType::STRING, false,
         "Optional destination ending in .wav or .mp3 (mp3 is smaller). Empty saves a WAV in GAIA's audio folder "
         "only."},
        {"voice", ToolParamType::STRING, false,
         "Kokoro voice, such as af_bella, am_michael, bf_emma or bm_george. Omit to use the user's read-aloud voice."},
        {"speed", ToolParamType::NUMBER, false, "Speech rate from 0.5 to 2.0; 1.0 is normal. Omit for the user's."}};
    t.policy = ToolPolicy::CONFIRM;
    t.needsConfirm = writesForUser;  // only a copy into the user's folders asks
    t.callback = [opts](const json& a) -> json { return guarded([&] { return textToSpeech(*opts, a); }); };
    registry.registerTool(std::move(t));

    ToolInfo d;
    d.name = "dictate_document";
    d.description =
        "Read a document aloud into one audio file the user can play. Use for \"dictate this\" or \"turn this PDF "
        "into audio\". Reads the whole PDF, Word (.docx), text or Markdown file itself: do not read or index it "
        "first.";
    d.parameters = {
        {"file_path", ToolParamType::STRING, true, "The document; for an attachment, the path in its link."},
        {"form", ToolParamType::STRING, false,
         "\"auto\" rewrites tables, charts, footnotes and links for listening; \"as_written\" keeps exact words; "
         "\"listening\" always rewrites."},
        {"output_path", ToolParamType::STRING, false,
         "A folder or .mp3/.wav file the user asked for. Empty keeps it in GAIA's audio folder."},
        {"pages", ToolParamType::STRING, false, "PDF pages to read, such as \"3-10\". Empty reads all."},
        {"voice", ToolParamType::STRING, false, "Kokoro voice. Omit to use the user's read-aloud voice."},
        {"speed", ToolParamType::NUMBER, false, "Rate from 0.5 to 2.0. Omit to use the user's speed."},
        {"audio_format", ToolParamType::STRING, false, "\"mp3\" (smaller, the default) or \"wav\"."}};
    d.policy = ToolPolicy::CONFIRM;
    d.needsConfirm = writesForUser;
    d.callback = [opts](const json& a) -> json { return guarded([&] { return dictateDocument(*opts, a); }); };
    registry.registerTool(std::move(d));
}

}  // namespace gaia
