// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/media_tools.h"
#include "gaia/json_utils.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iomanip>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <vector>

#include "gaia/dictation.h"
#include "gaia/document_index.h"
#include "gaia/file_snapshots.h"
#include "gaia/http_client.h"
#include "gaia/lemonade_client.h"
#include "gaia/local_only.h"
#include "gaia/process.h"
#include "gaia/secure_random.h"
#include "gaia/security.h"
#include "gaia/speech.h"
#include "gaia/speech_to_text.h"
#include "gaia/transcript.h"
#include "gaia/transcript_analysis.h"
#include "gaia/types.h"
#include "gaia/web_tools.h"
#include "settings.h"
#include "shell_quote.h"
#include "text_util.h"

#include <cerrno>
#include <cstring>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <sys/stat.h>
#else
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace gaia {

namespace {

constexpr size_t kMaxAudioBytes = 100u * 1024u * 1024u;
constexpr const char* kDefaultImageModel = "SDXL-Turbo";
constexpr int kImageMaxSteps = 100;

struct LegacySdDefaults {
    const char* size;
    int steps;
    double cfgScale;
};

const std::map<std::string, LegacySdDefaults>& legacySdModels() {
    static const std::map<std::string, LegacySdDefaults> kModels = {
        {"SD-1.5", {"512x512", 20, 7.5}},
        {"SD-Turbo", {"512x512", 4, 1.0}},
        {"SDXL-Base-1.0", {"1024x1024", 20, 7.5}},
        {"SDXL-Turbo", {"512x512", 4, 1.0}},
    };
    return kModels;
}

bool isValidLegacySdSize(const std::string& size) {
    return size == "512x512" || size == "768x768" || size == "1024x1024";
}

bool isValidImageSize(const std::string& size) {
    static const std::regex kPattern(R"(^[1-9][0-9]{1,4}x[1-9][0-9]{1,4}$)");
    return std::regex_match(size, kPattern);
}

using detail::trim;

fs::path expandUserPath(const std::string& raw) {
    if (raw == "~" || raw.rfind("~/", 0) == 0 || raw.rfind("~\\", 0) == 0) {
#ifdef _WIN32
        const std::string home = getEnvVar("USERPROFILE");
#else
        const std::string home = getEnvVar("HOME");
#endif
        if (!home.empty()) {
            const fs::path base = fs::u8path(home);
            return raw.size() <= 2 ? base : base / fs::u8path(raw.substr(2));
        }
    }
    return fs::u8path(raw);
}

fs::path gaiaConfigDirPath() {
    const std::string explicitDir = trim(getEnvVar("GAIA_CONFIG_DIR"));
    if (!explicitDir.empty()) return expandUserPath(explicitDir);
    const std::string home = trim(gaiaHome());
    return home.empty() ? fs::path() : expandUserPath(home);
}

fs::path gaiaConfigFilePath() {
    const std::string file = trim(getEnvVar("GAIA_CONFIG_FILE"));
    if (!file.empty()) return expandUserPath(file);
    const fs::path dir = gaiaConfigDirPath();
    return dir.empty() ? fs::path() : dir / "config.json";
}

std::string sanitizeFilenameSegment(const std::string& raw, size_t maxLen, const std::string& fallback) {
    std::string out;
    bool lastUnderscore = false;
    for (unsigned char c : raw) {
        if (out.size() >= maxLen) break;
        if (std::isalnum(c) || c == '-') {
            out.push_back(static_cast<char>(c));
            lastUnderscore = false;
        } else if (c == '_' || std::isspace(c)) {
            if (!out.empty() && !lastUnderscore) {
                out.push_back('_');
                lastUnderscore = true;
            }
        }
    }
    while (!out.empty() && out.back() == '_') out.pop_back();
    return out.empty() ? fallback : out;
}

std::string shortBytesHashHex(const std::string& data) {
    uint64_t h = 14695981039346656037ULL;
    for (unsigned char c : data) {
        h ^= static_cast<uint64_t>(c);
        h *= 1099511628211ULL;
    }
    std::ostringstream os;
    os << std::hex << std::setfill('0') << std::setw(8) << static_cast<uint32_t>(h ^ (h >> 32));
    return os.str();
}

std::string timestampTag() {
    const std::time_t now = std::time(nullptr);
    std::tm tmBuf{};
#ifdef _WIN32
    localtime_s(&tmBuf, &now);
#else
    localtime_r(&now, &tmBuf);
#endif
    char buf[32];
    std::strftime(buf, sizeof(buf), "%Y%m%d_%H%M%S", &tmBuf);
    return buf;
}

bool isImageCatalogEntry(const json& entry) {
    if (!entry.is_object()) return false;
    const std::string id = entry.value("id", "");
    if (id.empty()) return false;
    bool hasImageLabel = false;
    bool isUpscaler = false;
    if (entry.contains("labels") && entry["labels"].is_array()) {
        for (const auto& lbl : entry["labels"]) {
            if (!lbl.is_string()) continue;
            const std::string s = lbl.get<std::string>();
            if (s == "image") hasImageLabel = true;
            if (s == "upscaling") isUpscaler = true;
        }
    }
    if (isUpscaler) return false;
    if (legacySdModels().count(id)) return true;
    const std::string recipe = entry.value("recipe", "");
    return hasImageLabel || recipe == "sd-cpp" || recipe == "thenoise";
}

std::string formatImageHttpError(const std::string& model, const MediaEndpoint& ep, const HttpError& e,
                                 const std::string& serverMsg) {
    if (e.status() == 0) {
        return "Image generation with " + model + " failed: could not reach Lemonade at " +
               redactUrlCredentials(ep.baseUrl) + " (" + e.what() + "). Check that Lemonade is running.";
    }
    if (e.status() == 401 || e.status() == 403) {
        return "Image generation with " + model + " failed (HTTP " + std::to_string(e.status()) +
               "): authentication rejected by " + redactUrlCredentials(ep.baseUrl) + ". Check LEMONADE_API_KEY.";
    }
    if (e.status() == 404) {
        return "Image generation with " + model + " failed (HTTP 404): " + serverMsg +
               ". Confirm the model is downloaded in Settings > Agent & model or choose another in Settings > Image "
               "creation.";
    }
    return "Image generation with " + model + " failed (HTTP " + std::to_string(e.status()) + "): " + serverMsg;
}

std::string lowerExt(const std::string& p) {
    std::string e = fs::u8path(p).extension().u8string();
    e = gaia::detail::lowerAscii(std::move(e));
    return e;
}

std::string audioMime(const std::string& ext) {
    if (ext == ".wav") return "audio/wav";
    if (ext == ".mp3") return "audio/mpeg";
    if (ext == ".m4a" || ext == ".mp4") return "audio/mp4";
    if (ext == ".ogg" || ext == ".opus") return "audio/ogg";
    if (ext == ".flac") return "audio/flac";
    if (ext == ".webm") return "audio/webm";
    return "";
}

HttpClient clientFor(const MediaEndpoint& ep, int timeoutSec) {
    HttpClientConfig cfg;
    cfg.baseUrl = ep.baseUrl;
    cfg.timeoutSec = timeoutSec;
    if (!ep.apiKey.empty()) cfg.defaultHeaders.insert(apiKeyHeaderFor(ep.apiKey, ep.apiKeyHeader));
    cfg.urlSignIn = ep.apiKey.empty() || ep.apiKeyHeader.empty();
    return HttpClient(cfg);
}

std::string serverMessage(const HttpError& e) {
    try {
        const json body = parseBoundedJson(e.body());
        if (body.contains("error")) {
            const json& err = body["error"];
            return err.is_object() ? err.value("message", err.dump()) : err.dump();
        }
    } catch (const std::exception&) {
    }
    return e.what();
}

}  // namespace

ImageSettings MediaTools::loadImageSettingsFromConfig() {
    ImageSettings out;
    const fs::path path = gaiaConfigFilePath();
    std::error_code ec;
    if (path.empty() || !fs::is_regular_file(path, ec)) return out;
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("Cannot read GAIA's settings at " + path.u8string() + ".");
    json cfg;
    try {
        in >> cfg;
    } catch (const std::exception& e) {
        throw std::runtime_error("GAIA's settings at " + path.u8string() + " are not valid JSON (" + e.what() + ").");
    }
    if (!cfg.is_object()) {
        throw std::runtime_error("GAIA's settings at " + path.u8string() + " must hold a JSON object.");
    }
    auto readOptStr = [&](const char* key) -> std::string {
        if (!cfg.contains(key) || cfg[key].is_null()) return "";
        if (!cfg[key].is_string()) {
            throw std::runtime_error("GAIA's settings at " + path.u8string() + ": \"" + key +
                                     "\" must be a string, got " + cfg[key].dump() + ".");
        }
        return trim(cfg[key].get<std::string>());
    };
    out.model = readOptStr("image_model");
    out.size = readOptStr("image_size");
    if (cfg.contains("image_steps") && !cfg["image_steps"].is_null()) {
        if (!cfg["image_steps"].is_number_integer() || cfg["image_steps"].is_boolean()) {
            throw std::runtime_error("GAIA's settings at " + path.u8string() +
                                     ": \"image_steps\" must be a whole number, got " + cfg["image_steps"].dump() + ".");
        }
        const long long steps = cfg["image_steps"].get<long long>();
        if (steps < 1 || steps > kImageMaxSteps) {
            throw std::runtime_error("GAIA's settings at " + path.u8string() + ": \"image_steps\" must be from 1 to " +
                                     std::to_string(kImageMaxSteps) + ", got " + std::to_string(steps) + ".");
        }
        out.steps = static_cast<int>(steps);
    }
    return out;
}

namespace {

const char* const kSaveToHelp =
    "Pass an absolute folder (the file gets a generated name) or a new .wav file path, e.g. the user's project "
    "folder.";

// The downloaded models Lemonade labels "audio-generation". Throws HttpError or std::runtime_error.
std::vector<json> audioGenerationModels(const MediaEndpoint& ep) {
    HttpClient http = clientFor(ep, 30);
    const json catalog = parseBoundedJson(http.get("/models").body);
    if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) {
        throw std::runtime_error("Lemonade at " + redactUrlCredentials(ep.baseUrl) +
                                 " returned an unexpected /models response.");
    }
    std::vector<json> out;
    for (const auto& entry : catalog["data"]) {
        if (!entry.is_object() || entry.value("id", "").empty()) continue;
        if (entry.contains("downloaded") && !entry.value("downloaded", false)) continue;
        const json labels = entry.value("labels", json::array());
        if (!labels.is_array() || std::find(labels.begin(), labels.end(), "audio-generation") == labels.end()) continue;
        out.push_back(entry);
    }
    return out;
}

// A positive number argument, or nullopt when absent. Sets `why` when present but not usable.
std::optional<double> positiveNumber(const json& a, const char* key, std::string& why) {
    if (!a.contains(key) || a[key].is_null()) return std::nullopt;
    if (!a[key].is_number() || a[key].is_boolean()) {
        why = std::string(key) + " must be a number.";
        return std::nullopt;
    }
    const double v = a[key].get<double>();
    if (!(v > 0) || !std::isfinite(v)) why = std::string(key) == "duration" ? "Duration must be positive." : "Steps must be positive.";
    return v;
}

// Where a copy goes, or a refusal. The policy is asked before anything about the path is said.
// `name` is the file name inside a folder given as save_to; "" when `raw` must name the file itself.
std::pair<fs::path, std::string> audioSaveTarget(const MediaToolsOptions& o, const json& raw, const std::string& name,
                                                 const std::string& field = "save_to") {
    const std::string help = name.empty() ? "Pass an absolute path to a new .wav or .mp3 file." : kSaveToHelp;
    if (!raw.is_string()) return {{}, "Invalid " + field + ". " + help};
    const std::string text = detail::trim(raw.get<std::string>());
    if (text.empty() || text.find('\0') != std::string::npos) return {{}, "Invalid " + field + ". " + help};
    fs::path target = expandUserPath(text);
    if (!target.is_absolute()) {
        return {{}, field + " must be an absolute path, got '" + raw.get<std::string>() + "'. " + help};
    }
    std::error_code ec;
    const fs::path resolved = fs::weakly_canonical(target, ec);
    if (!ec) target = resolved;
    if (!name.empty() && lowerExt(target.u8string()) != ".wav") target /= name;
    if (!o.checkPath) {
        return {{}, "This agent has no write policy, so it cannot save outside GAIA's audio folder. Omit " + field +
                        " to keep the file there."};
    }
    const std::string refused = o.checkPath(target.u8string());
    if (!refused.empty()) return {{}, refused};
    if (!fs::is_directory(target.parent_path(), ec)) {
        return {{}, "Folder " + target.parent_path().u8string() + " does not exist. Create it first or pick an existing folder."};
    }
    if (fs::exists(target, ec)) {
        return {{}, target.u8string() + " already exists; choose a new file name so the existing audio is not replaced."};
    }
    return {target, ""};
}

// Why a new file at `to` could not be written from `from`, or "" once it is. The file is created
// exclusively, so a file already there (even one saved a moment ago) is never touched, and only a
// file this call made is removed when the copy fails.
std::string copyExclusive(const fs::path& from, const fs::path& to) {
#ifdef _WIN32
    const int fd = _wopen(to.c_str(), _O_WRONLY | _O_CREAT | _O_EXCL | _O_BINARY, _S_IREAD | _S_IWRITE);
#else
    const int fd = ::open(to.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644);
#endif
    if (fd < 0) {
        const int err = errno;
        return err == EEXIST ? to.u8string() + " appeared while the audio was generating; it was kept"
                             : "the copy to " + to.u8string() + " could not be saved: " + std::strerror(err);
    }
    std::ifstream in(from, std::ios::binary);
    std::string failure = in ? "" : "can't read " + from.u8string();
    char buf[1 << 16];
    while (failure.empty() && in) {
        in.read(buf, sizeof(buf));
        size_t left = static_cast<size_t>(in.gcount());
        const char* p = buf;
        while (left > 0) {
#ifdef _WIN32
            const int n = _write(fd, p, static_cast<unsigned int>(left));
#else
            const ssize_t n = ::write(fd, p, left);
#endif
            if (n <= 0) {
                failure = std::strerror(errno);
                break;
            }
            p += n;
            left -= static_cast<size_t>(n);
        }
    }
    if (failure.empty() && in.bad()) failure = "reading " + from.u8string() + " failed";
#ifdef _WIN32
    if (_close(fd) != 0 && failure.empty()) failure = std::strerror(errno);
#else
    if (::close(fd) != 0 && failure.empty()) failure = std::strerror(errno);
#endif
    if (failure.empty()) return "";
    std::error_code ec;
    fs::remove(to, ec);  // this call created it
    return "the copy to " + to.u8string() + " could not be saved: " + failure;
}

// Copy the finished audio to `to`, which must not exist yet. "" on success, else why the copy is missing.
// The write policy is asked again: generation can take many minutes, and a folder may have changed.
// Keeps `path` for the turn's undo before a tool writes it; "" when kept or no turn is recorded.
std::string keepForUndo(const fs::path& path, const std::string& tool) {
    try {
        beforeChange(path.u8string(), tool);
        return "";
    } catch (const SnapshotError& e) {
        return e.what();
    }
}

std::string copyForUser(const MediaToolsOptions& o, const fs::path& from, const fs::path& to) {
    std::string reason;
    std::error_code ec;
    const fs::path resolved = fs::weakly_canonical(to, ec);
    const std::string refused = !o.checkPath ? std::string("no write policy allows it")
                                             : o.checkPath((ec ? to : resolved).u8string());
    if (!refused.empty() || (!ec && resolved != to)) {
        reason = "the copy to " + to.u8string() + " is no longer allowed" + (refused.empty() ? "" : ": " + refused);
    } else if (const std::string notKept = keepForUndo(to, "save_to"); !notKept.empty()) {
        reason = notKept;
    } else {
        reason = copyExclusive(from, to);
        if (reason.empty()) return "";
    }
    return "The audio was made and is kept at " + from.u8string() + ", but " + reason +
           ". Tell the user where it is and ask for a new file name or folder for the copy.";
}

json generateAudio(const MediaToolsOptions& o, const std::string& kind, const json& a) {
    const std::string prompt = a.value("prompt", "");
    if (detail::trim(prompt).empty()) return {{"status", "error"}, {"error", "A nonempty prompt is required."}};
    std::string why;
    const std::optional<double> duration = positiveNumber(a, "duration", why);
    if (!why.empty()) return {{"status", "error"}, {"error", why}};
    std::optional<long long> steps;
    if (a.contains("steps") && !a["steps"].is_null()) {
        if (!a["steps"].is_number_integer() || a["steps"].is_boolean()) {
            return {{"status", "error"}, {"error", "steps must be a whole number."}};
        }
        steps = a["steps"].get<long long>();
        if (*steps <= 0) return {{"status", "error"}, {"error", "Steps must be positive."}};
    }
    const std::string model = a.value("model", kind == "music" ? "ACE-Step-Music" : "ThinkSound-SFX");
    const MediaEndpoint ep = o.chatEndpoint();
    json selected;
    try {
        for (const json& m : audioGenerationModels(ep)) {
            if (m.value("id", "") == model) selected = m;
        }
    } catch (const HttpError& e) {
        return {{"status", "error"}, {"error", "Could not list Lemonade's audio models at " +
                                                   redactUrlCredentials(ep.baseUrl) + ": " + serverMessage(e)}};
    } catch (const std::exception& e) {
        return {{"status", "error"}, {"error", e.what()}};
    }
    if (selected.is_null()) {
        return {{"status", "error"},
                {"error", "'" + model + "' is not a downloaded audio-generation model. Call "
                          "list_audio_generation_models() to see available models."}};
    }
    const std::string recipe = selected.value("recipe", "");
    // Each recipe does one job: no lyrics to a sound-effect engine, no ThinkSound guidance to ACE-Step.
    if (kind == "music" && recipe != "acestep") return {{"status", "error"}, {"error", "Music requires an ACE-Step model."}};
    if (kind == "sfx" && recipe != "thinksound" && recipe != "openmoss") {
        return {{"status", "error"}, {"error", "SFX requires a ThinkSound or OpenMOSS model."}};
    }
    const bool hasCfg = a.contains("cfg") && !a["cfg"].is_null();
    if (hasCfg && recipe != "thinksound") return {{"status", "error"}, {"error", "CFG is only supported by ThinkSound."}};

    json payload = {{"model", model}, {"prompt", prompt}, {"response_format", "wav"}};
    for (const char* key : {"lyrics", "vocal_language", "cfg", "seed"}) {
        if (a.contains(key) && !a[key].is_null()) payload[key] = a[key];
    }
    if (duration) payload["duration"] = *duration;
    if (steps) payload["steps"] = *steps;

    const std::string name = kind + "_" + timestampTag() + "_" + secureRandomHex(10) + ".wav";
    fs::path copyTo;
    if (a.contains("save_to") && !a["save_to"].is_null()) {
        auto [target, refused] = audioSaveTarget(o, a["save_to"], name);
        if (!refused.empty()) return {{"status", "error"}, {"error", refused}};
        copyTo = target;
    }
    const std::string dirText = o.audioOutputDir ? o.audioOutputDir() : MediaTools::defaultAudioOutputDir();
    if (dirText.empty()) {
        return {{"status", "error"}, {"error", "GAIA's audio folder could not be found: neither GAIA_HOME nor the home folder is set."}};
    }
    std::error_code ec;
    const fs::path dir = fs::u8path(dirText);
    fs::create_directories(dir, ec);
    const fs::path destination = dir / fs::u8path(name);
    const fs::path staging = dir / fs::u8path(name + ".part");
    struct Cleanup {
        fs::path path;
        ~Cleanup() {
            std::error_code ignored;
            if (!path.empty()) fs::remove(path, ignored);
        }
    } cleanup{staging};
    if (const std::string notKept = keepForUndo(destination, "generate_" + kind); !notKept.empty()) {
        return {{"status", "error"}, {"error", notKept}};
    }
    try {
        std::ofstream out(staging, std::ios::binary);
        if (!out) return {{"status", "error"}, {"error", "Audio generation failed: can't write " + staging.u8string()}};
        bool written = true;
        HttpClient http = clientFor(ep, 1800);
        const HttpResponse r = http.postStreaming("/audio/generations", payload.dump(), [&](const char* data, size_t len) {
            out.write(data, static_cast<std::streamsize>(len));
            written = static_cast<bool>(out);
            return written;
        });
        out.close();
        if (!written || out.fail()) {
            return {{"status", "error"}, {"error", "Audio generation failed: writing " + staging.u8string() + " failed."}};
        }
        if (detail::lowerAscii(r.header("Content-Type")).find("json") != std::string::npos) {
            return {{"status", "error"}, {"error", "Expected WAV audio but received a JSON response from Lemonade."}};
        }
        std::string head(12, '\0');
        std::ifstream check(staging, std::ios::binary);
        check.read(&head[0], 12);
        head.resize(static_cast<size_t>(check.gcount()));
        check.close();
        // A 200 with an empty, cut-off or JSON body is still not a file to tell the user about.
        if (!MediaTools::looksLikeWav(head, fs::file_size(staging, ec))) {
            return {{"status", "error"}, {"error", "Lemonade returned invalid WAV data."}};
        }
        fs::rename(staging, destination, ec);
        if (ec) return {{"status", "error"}, {"error", "Audio generation failed: " + ec.message()}};
        cleanup.path.clear();
    } catch (const HttpError& e) {
        return {{"status", "error"}, {"error", "Audio generation failed: " + serverMessage(e)}};
    } catch (const std::exception& e) {
        return {{"status", "error"}, {"error", std::string("Audio generation failed: ") + e.what()}};
    }
    json result = {{"status", "success"},
                   {"audio_path", destination.u8string()},
                   {"model", model},
                   {"type", kind},
                   {"format", "wav"},
                   {"duration_requested", duration ? json(*duration) : json(nullptr)}};
    if (!copyTo.empty()) {
        const std::string notSaved = copyForUser(o, destination, copyTo);
        // Still a success: the track exists and plays from audio_path.
        if (notSaved.empty()) result["saved_to"] = copyTo.u8string();
        else result["copy_not_saved"] = notSaved;
    }
    return result;
}

void registerAudioGenerationTools(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo list;
    list.name = "list_audio_generation_models";
    list.description = "List downloaded Lemonade music and sound-effect generators.";
    list.policy = ToolPolicy::ALLOW;
    list.onDemand = true;
    list.callback = [opts](const json&) -> json {
        const MediaEndpoint ep = opts->chatEndpoint();
        try {
            json models = json::array();
            for (const json& m : audioGenerationModels(ep)) {
                models.push_back({{"name", m.value("id", "")},
                                  {"recipe", m.contains("recipe") ? m["recipe"] : json(nullptr)},
                                  {"labels", m.value("labels", json::array())}});
            }
            return {{"status", "success"}, {"models", models}};
        } catch (const HttpError& e) {
            return {{"status", "error"}, {"error", "Could not list Lemonade's audio models at " +
                                                       redactUrlCredentials(ep.baseUrl) + ": " + serverMessage(e)}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    registry.registerTool(std::move(list));

    const std::vector<ToolParameter> shared = {
        {"duration", ToolParamType::NUMBER, false, "Desired seconds."},
        {"steps", ToolParamType::INTEGER, false, "Optional generation steps; omit for backend defaults."},
        {"seed", ToolParamType::INTEGER, false, "Optional reproducibility seed."},
        {"save_to", ToolParamType::STRING, false, "Absolute folder or new .wav path for a copy of the file."}};

    ToolInfo music;
    music.name = "generate_music";
    music.description = "Generate and save WAV music. Empty lyrics mean instrumental music.";
    music.parameters = {
        {"prompt", ToolParamType::STRING, true, "Genre, instruments, mood, tempo and optional vocal style."},
        {"model", ToolParamType::STRING, false, "Exact downloaded ACE-Step model ID (default ACE-Step-Music)."},
        {"lyrics", ToolParamType::STRING, false, "Song lyrics, optionally with [verse]/[chorus] tags."},
        {"vocal_language", ToolParamType::STRING, false, "Optional BCP-47 lyrics language, e.g. 'de'."}};
    music.parameters.insert(music.parameters.end(), shared.begin(), shared.end());
    music.policy = ToolPolicy::CONFIRM;
    music.atomic = true;
    music.onDemand = true;
    music.callback = [opts](const json& a) { return generateAudio(*opts, "music", a); };
    registry.registerTool(std::move(music));

    ToolInfo sfx;
    sfx.name = "generate_sound_effect";
    sfx.description = "Generate and save a WAV sound effect using ThinkSound or OpenMOSS.";
    sfx.parameters = {
        {"prompt", ToolParamType::STRING, true, "Description of the sound and scene."},
        {"model", ToolParamType::STRING, false, "Exact downloaded sound-effect model ID (default ThinkSound-SFX)."},
        {"cfg", ToolParamType::NUMBER, false, "Optional guidance for ThinkSound; omit for other recipes."}};
    sfx.parameters.insert(sfx.parameters.end(), shared.begin(), shared.end());
    sfx.policy = ToolPolicy::CONFIRM;
    sfx.atomic = true;
    sfx.onDemand = true;
    sfx.callback = [opts](const json& a) { return generateAudio(*opts, "sfx", a); };
    registry.registerTool(std::move(sfx));
}

// The voice and speed to speak in: the caller's, else the read-aloud ones saved in GAIA's settings.
std::pair<std::string, double> speechSettings(const json& a) {
    std::string voice = a.contains("voice") && a["voice"].is_string() ? trim(a["voice"].get<std::string>()) : "";
    std::optional<double> speed;
    if (a.contains("speed") && !a["speed"].is_null()) {
        if (!a["speed"].is_number() || a["speed"].is_boolean()) throw std::invalid_argument("speed must be a number.");
        speed = a["speed"].get<double>();
    }
    if (voice.empty() || !speed) {
        const fs::path path = gaiaConfigFilePath();
        std::error_code ec;
        if (!path.empty() && fs::is_regular_file(path, ec)) {
            std::ifstream in(path, std::ios::binary);
            json cfg;
            try {
                in >> cfg;
            } catch (const std::exception& e) {
                throw std::invalid_argument("GAIA's settings at " + path.u8string() + " are not valid JSON (" + e.what() + ").");
            }
            if (voice.empty() && cfg.is_object() && cfg.contains("read_aloud_voice") && !cfg["read_aloud_voice"].is_null()) {
                if (!cfg["read_aloud_voice"].is_string()) {
                    throw std::invalid_argument("GAIA's settings at " + path.u8string() +
                                                ": \"read_aloud_voice\" must be a Kokoro voice, got " +
                                                cfg["read_aloud_voice"].dump() + ".");
                }
                voice = cfg["read_aloud_voice"].get<std::string>();
            }
            if (!speed && cfg.is_object() && cfg.contains("read_aloud_speed") && !cfg["read_aloud_speed"].is_null()) {
                const json& saved = cfg["read_aloud_speed"];
                if (!saved.is_number_integer() || saved.is_boolean()) {
                    throw std::invalid_argument("GAIA's settings at " + path.u8string() +
                                                ": \"read_aloud_speed\" must be a whole percentage from " +
                                                std::to_string(speech::kMinSpeedPercent) + " to " +
                                                std::to_string(speech::kMaxSpeedPercent) + ", got " + saved.dump() + ".");
                }
                speed = saved.get<long long>() / 100.0;
            }
        }
    }
    if (voice.empty()) voice = speech::kDefaultVoice;
    if (!speech::isVoice(voice)) {
        std::string names;
        for (const speech::Voice& v : speech::voices()) names += std::string(names.empty() ? "" : ", ") + v.id;
        throw std::invalid_argument("Unknown Kokoro voice '" + voice + "'. Choose one of: " + names + ".");
    }
    const double low = speech::kMinSpeedPercent / 100.0, high = speech::kMaxSpeedPercent / 100.0;
    const double chosen = speed.value_or(1.0);
    if (!(chosen >= low && chosen <= high)) {
        throw std::invalid_argument("speed must be between " + json(low).dump() + " and " + json(high).dump() + ".");
    }
    return {voice, chosen};
}

// Fails unless Lemonade has kokoro-v1 downloaded: a chat never downloads a speech model.
void checkSpeechModel(const MediaEndpoint& ep) {
    HttpClient http = clientFor(ep, 30);
    const json catalog = parseBoundedJson(http.get("/models?show_all=true").body);
    const json* entry = nullptr;
    if (catalog.is_object() && catalog.contains("data") && catalog["data"].is_array()) {
        for (const json& m : catalog["data"]) {
            if (m.is_object() && m.value("id", "") == speech::kModel) entry = &m;
        }
    }
    if (!entry) {
        throw std::runtime_error(std::string("Lemonade has no TTS model '") + speech::kModel +
                                 "' in its catalog, so it cannot record speech yet. Turn on Reading aloud in GAIA's "
                                 "settings to set up its voice.");
    }
    const json labels = entry->value("labels", json::array());
    if (!labels.is_array() || std::find(labels.begin(), labels.end(), "tts") == labels.end()) {
        throw std::runtime_error(std::string("Lemonade model '") + speech::kModel + "' is not a TTS model.");
    }
    if (!entry->value("downloaded", false)) {
        throw std::runtime_error(std::string("TTS model '") + speech::kModel +
                                 "' is not downloaded, and GAIA will not download speech models during a chat. "
                                 "Download the voice in GAIA's settings under Reading aloud, then try again.");
    }
    const std::string blocked = localOnlyRefusal(speech::kModel, ep.baseUrl, [&catalog](const std::string& m) {
        return recipesInCatalog(m, catalog.dump());
    });
    if (!blocked.empty()) throw std::runtime_error(blocked);
}

// One /audio/speech reply for `text`, checked as audio of the asked-for format.
HttpResponse speechReply(const MediaEndpoint& ep, const std::string& text, const std::string& voice, double speed,
                         const std::string& format) {
    HttpClient http = clientFor(ep, 120);
    HttpReplyLimits limits;
    limits.maxBytes = kMaxAudioBytes;
    limits.totalTimeoutSec = 600;
    const json body = {{"model", speech::kModel}, {"input", text}, {"voice", voice}, {"speed", speed}, {"response_format", format}};
    return http.postWithLimits("/audio/speech", body.dump(), limits);
}

// Speak `pieces` in order into one WAV or MP3 at `target`; returns its seconds. Leaves no file on failure.
double synthesizeFile(const MediaEndpoint& ep, const std::vector<std::string>& pieces, const fs::path& target,
                      const std::string& voice, double speed, const std::string& format,
                      const std::function<void(size_t, size_t)>& onPiece = {}) {
    struct Cleanup {
        fs::path path;
        ~Cleanup() {
            std::error_code ignored;
            if (!path.empty()) fs::remove(path, ignored);
        }
    } cleanup{target};
    std::ofstream out(target, std::ios::binary);
    if (!out) throw std::runtime_error("can't write " + target.u8string());
    double seconds = 0;
    int rate = 0;
    std::optional<std::array<int, 3>> shape;
    uint64_t pcmBytes = 0;
    if (format == "wav") out << speech::wavHeader(24000, 0);  // rewritten once the length is known
    for (size_t i = 0; i < pieces.size(); ++i) {
        if (onPiece) onPiece(i + 1, pieces.size());
        const HttpResponse r = speechReply(ep, pieces[i], voice, speed, format == "wav" ? "pcm" : "mp3");
        const std::string type = detail::lowerAscii(r.header("Content-Type"));
        double length = 0;
        if (format == "mp3") {
            if (type.rfind("audio/mpeg", 0) != 0) {
                throw std::runtime_error("Lemonade returned '" + (type.empty() ? std::string("no content type") : type) +
                                         "' for an mp3 speech request; expected 'audio/mpeg'. Check the Lemonade Server "
                                         "version, or save the speech as WAV.");
            }
            speech::Mp3 mp3;
            try {
                mp3 = speech::mp3Frames(r.body);
            } catch (const std::invalid_argument& e) {
                throw std::runtime_error(std::string("Lemonade returned MP3 speech that cannot be read: ") + e.what() +
                                         ". Save the speech as WAV instead.");
            }
            const auto pieceShape = speech::mp3Shape(mp3.frames);
            if (shape && *shape != pieceShape) {
                throw std::runtime_error("Lemonade changed the speech format part-way through (piece " +
                                         std::to_string(i + 1) + " of " + std::to_string(pieces.size()) +
                                         "), so the pieces cannot be joined into one file. Try again.");
            }
            shape = pieceShape;
            out.write(mp3.frames.data(), static_cast<std::streamsize>(mp3.frames.size()));
            length = mp3.seconds;
        } else {
            static const std::regex kL16(R"(^audio/l16\b.*\brate=(\d+))", std::regex::icase);
            std::smatch m;
            const std::string rawType = r.header("Content-Type");
            if (!std::regex_search(rawType, m, kL16) || m[1].length() > 6) {
                throw std::runtime_error("Lemonade returned '" + (rawType.empty() ? std::string("no content type") : rawType) +
                                         "' for a pcm speech request; expected 'audio/l16;rate=<hz>'. Check the Lemonade "
                                         "Server version.");
            }
            const int pieceRate = std::stoi(m[1].str());
            if (pieceRate <= 0) throw std::runtime_error("Lemonade returned an unusable sample rate in '" + rawType + "'.");
            if (r.body.size() % 2) {
                throw std::runtime_error("Lemonade returned " + std::to_string(r.body.size()) +
                                         " bytes of 16-bit PCM, an odd count, so the audio is truncated.");
            }
            if (rate && rate != pieceRate) {
                throw std::runtime_error("Lemonade changed the speech format part-way through (piece " +
                                         std::to_string(i + 1) + " of " + std::to_string(pieces.size()) +
                                         "), so the pieces cannot be joined into one file. Try again.");
            }
            rate = pieceRate;
            out.write(r.body.data(), static_cast<std::streamsize>(r.body.size()));
            pcmBytes += r.body.size();
            length = static_cast<double>(r.body.size() / 2) / pieceRate;
        }
        const std::string cut = speech::tooShort(pieces[i], length, speed);
        if (!cut.empty()) throw std::runtime_error(cut);
        if (!out) throw std::runtime_error("writing " + target.u8string() + " failed");
        seconds += length;
    }
    if (format == "wav") {
        if (pcmBytes > 0xFFFFFFFFull - 36) throw std::runtime_error("the speech is too long for one WAV file; save it as MP3");
        out.seekp(0);
        out << speech::wavHeader(rate, static_cast<uint32_t>(pcmBytes));
    }
    out.close();
    if (out.fail()) throw std::runtime_error("writing " + target.u8string() + " failed");
    cleanup.path.clear();
    return seconds;
}

json textToSpeech(const MediaToolsOptions& o, const json& a) {
    const std::string unoffered = speech::unofferedReason();
    if (!unoffered.empty()) return {{"status", "error"}, {"error", unoffered}};
    std::string voice;
    double speed = 1.0;
    try {
        std::tie(voice, speed) = speechSettings(a);
    } catch (const std::invalid_argument& e) {
        return {{"status", "error"}, {"error", e.what()}};
    }
    const std::string text = a.contains("text") && a["text"].is_string() ? trim(a["text"].get<std::string>()) : "";
    if (text.empty()) return {{"status", "error"}, {"error", "text to speak must not be empty."}};
    std::string format = "wav";
    fs::path copyTo;
    const std::string asked = a.contains("output_path") && a["output_path"].is_string() ? trim(a["output_path"].get<std::string>()) : "";
    if (!asked.empty()) {
        const std::string ext = lowerExt(asked);
        if (ext != ".wav" && ext != ".mp3") {
            return {{"status", "error"}, {"error", "output_path must end in .wav or .mp3 for local speech output."}};
        }
        format = ext.substr(1);
        auto [target, refused] = audioSaveTarget(o, json(fs::absolute(expandUserPath(asked)).u8string()), "", "output_path");
        if (!refused.empty()) return {{"status", "error"}, {"error", refused}};
        copyTo = target;
    }
    const std::string dirText = o.audioOutputDir ? o.audioOutputDir() : MediaTools::defaultAudioOutputDir();
    if (dirText.empty()) {
        return {{"status", "error"}, {"error", "GAIA's audio folder could not be found: neither GAIA_HOME nor the home folder is set."}};
    }
    std::error_code ec;
    fs::create_directories(fs::u8path(dirText), ec);
    const fs::path audio = fs::u8path(dirText) / fs::u8path("speech_" + timestampTag() + "_" + secureRandomHex(6) + "." + format);
    const std::vector<std::string> pieces = speech::splitText(text);
    const MediaEndpoint ep = o.chatEndpoint();
    double seconds = 0;
    try {
        checkSpeechModel(ep);
        beforeChange(audio.u8string(), "text_to_speech");
        seconds = synthesizeFile(ep, pieces, audio, voice, speed, format);
    } catch (const HttpError& e) {
        return {{"status", "error"}, {"error", "Speech synthesis failed: " + serverMessage(e)}};
    } catch (const std::exception& e) {
        return {{"status", "error"}, {"error", e.what()}};
    }
    json result = {{"status", "success"},
                   {"audio_path", audio.u8string()},
                   {"output_path", audio.u8string()},
                   {"duration_seconds", std::round(seconds * 100) / 100},
                   {"format", format},
                   {"voice", voice},
                   {"model", speech::kModel},
                   {"chunks", pieces.size()}};
    if (!copyTo.empty()) {
        const std::string notSaved = copyForUser(o, audio, copyTo);
        if (!notSaved.empty()) return {{"status", "error"}, {"error", notSaved}, {"kept_at", audio.u8string()}};
        result["saved_to"] = copyTo.u8string();
        result["output_path"] = copyTo.u8string();
    }
    return result;
}

void registerSpeechTool(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo t;
    t.name = "text_to_speech";
    t.description =
        "Turn text into one audio file with GAIA's local voice, for when the user asks to hear, narrate or save text as "
        "audio. Never downloads a model. The file is kept in GAIA's audio folder, where the app plays it; output_path "
        "adds a copy where the user asked. Long text is split at sentences and joined into one file.";
    t.parameters = {
        {"text", ToolParamType::STRING, true, "Text to speak."},
        {"output_path", ToolParamType::STRING, false,
         "Optional new file ending in .wav or .mp3 (mp3 is smaller) for a copy. Empty keeps a WAV in GAIA's audio folder only."},
        {"voice", ToolParamType::STRING, false,
         "Kokoro voice, such as af_bella, am_michael, bf_emma or bm_george. Omit for the user's read-aloud voice."},
        {"speed", ToolParamType::NUMBER, false, "Speech rate from 0.5 to 2.0; 1.0 is normal. Omit for the user's speed."}};
    t.policy = ToolPolicy::ALLOW;
    t.atomic = true;
    t.onDemand = true;
    t.callback = [opts](const json& a) { return textToSpeech(*opts, a); };
    registry.registerTool(std::move(t));
}

struct DictationStopped {};

// Unicode spaces made plain spaces and Unicode line breaks made "\n", so the rules (written for
// gaiapy's str.split/strip/splitlines) see a Word or PDF document's lines as gaiapy does.
std::string pythonWhitespace(const std::string& s) {
    static const std::vector<std::pair<std::string, char>> kMap = {
        {"\xC2\xA0", ' '},     {"\xE2\x80\xAF", ' '}, {"\xE2\x81\x9F", ' '}, {"\xE3\x80\x80", ' '},
        {"\xC2\x85", '\n'},    {"\xE2\x80\xA8", '\n'}, {"\xE2\x80\xA9", '\n'}};
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size();) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        if (c == '\f' || c == '\v' || (c >= 0x1C && c <= 0x1E)) {
            out.push_back('\n');
            ++i;
            continue;
        }
        // U+2000..U+200A
        if (c == 0xE2 && i + 2 < s.size() && static_cast<unsigned char>(s[i + 1]) == 0x80 &&
            static_cast<unsigned char>(s[i + 2]) <= 0x8A) {
            out.push_back(' ');
            i += 3;
            continue;
        }
        bool mapped = false;
        for (const auto& [from, to] : kMap) {
            if (s.compare(i, from.size(), from) == 0) {
                out.push_back(to);
                i += from.size();
                mapped = true;
                break;
            }
        }
        if (!mapped) out.push_back(s[i++]);
    }
    return out;
}

// A chat attachment's stored copy, "chat/uploads/<12 hex>_<name>", is named for its original.
std::string displayFileName(const fs::path& p) {
    const std::string name = p.filename().u8string();
    if (p.parent_path().filename() != "uploads" || p.parent_path().parent_path().filename() != "chat") return name;
    if (name.size() < 14 || name[12] != '_') return name;
    for (size_t i = 0; i < 12; ++i) {
        if (!std::isxdigit(static_cast<unsigned char>(name[i])) || std::isupper(static_cast<unsigned char>(name[i]))) return name;
    }
    return name.substr(13);
}

// The document's text with [Page N] lines, and whether it is Markdown.
std::pair<std::string, bool> documentText(const fs::path& path, const std::string& name) {
    const std::string ext = lowerExt(path.u8string());
    static const std::set<std::string> kText = {".txt", ".text", ".md", ".markdown"};
    static const std::set<std::string> kDocs = {".docx", ".pdf", ".xlsx", ".pptx"};
    std::string text;
    if (kText.count(ext)) {
        try {
            text = extractPlainTextFile(path.u8string()).text;
        } catch (const std::exception&) {
            throw dictation::DictationError(name + " is not readable text, so there is nothing to dictate.");
        }
    } else if (kDocs.count(ext)) {
        try {
            for (const auto& [page, body] : DocumentIndex::extractPages(path.u8string())) {
                if (trim(body).empty()) continue;
                text += (text.empty() ? "" : "\n\n") + (page > 0 ? "[Page " + std::to_string(page) + "]\n" : std::string()) + body;
            }
        } catch (const std::exception& e) {
            throw dictation::DictationError(e.what());
        }
    } else {
        throw dictation::DictationError(name + " is not a document GAIA can dictate. It reads .docx, .markdown, .md, .pdf, "
                                               ".pptx, .text, .txt and .xlsx files. For another format, read its text and "
                                               "pass that to text_to_speech.");
    }
    text = pythonWhitespace(text);
    if (trim(text).empty()) throw dictation::DictationError(name + " has no text to dictate.");
    return {text, ext == ".md" || ext == ".markdown"};
}

std::string joinAnd(const std::vector<std::string>& items) {
    if (items.size() <= 1) return items.empty() ? "" : items[0];
    std::string out;
    for (size_t i = 0; i + 1 < items.size(); ++i) out += (i ? ", " : "") + items[i];
    return out + " and " + items.back();
}

json dictateDocument(const MediaToolsOptions& o, const json& a) {
    const auto str = [&a](const char* key) {
        return a.contains(key) && a[key].is_string() ? trim(a[key].get<std::string>()) : std::string();
    };
    const std::string unoffered = speech::unofferedReason();
    if (!unoffered.empty()) return {{"status", "error"}, {"error", unoffered}};
    const std::string asked = str("file_path");
    if (asked.empty()) return {{"status", "error"}, {"error", "file_path names no document."}};
    std::error_code ec;
    fs::path source = fs::absolute(expandUserPath(asked), ec);
    if (o.checkRead) {
        const std::string refused = o.checkRead(source.u8string());
        if (!refused.empty()) return {{"status", "error"}, {"error", refused}};
    }
    if (!fs::is_regular_file(source, ec)) {
        return {{"status", "error"}, {"error", source.u8string() + " is not a file. Check the path, or ask the user where the document is."}};
    }
    std::string voice;
    double speed = 1.0;
    try {
        std::tie(voice, speed) = speechSettings(a);
    } catch (const std::invalid_argument& e) {
        return {{"status", "error"}, {"error", e.what()}};
    }
    const std::string form = str("form").empty() ? "auto" : str("form");
    std::string format = str("audio_format").empty() ? "mp3" : detail::lowerAscii(str("audio_format"));
    if (format != "mp3" && format != "wav") {
        return {{"status", "error"}, {"error", "audio_format must be one of wav, mp3; got '" + format + "'."}};
    }
    const std::string name = displayFileName(source);
    const std::string stem = fs::u8path(name).stem().u8string();

    // Where the user asked for the audio: a folder (named by a trailing separator, or one that exists,
    // or a name with no extension) gets <stem>.<format>; a file name must end in .mp3 or .wav.
    fs::path userAudio, userScript;
    std::string outText = str("output_path");
    if (!outText.empty()) {
        const bool namesFolder = outText.back() == '/' || outText.back() == '\\';
        // Not past a root: "D:\\" is the drive, "D:" its current folder.
        while (outText.size() > 1 && (outText.back() == '/' || outText.back() == '\\') &&
               !(outText.size() == 3 && outText[1] == ':')) {
            outText.pop_back();
        }
        fs::path dest = fs::absolute(expandUserPath(outText), ec);
        if (namesFolder || fs::is_directory(dest, ec) || dest.extension().empty()) {
            dest /= fs::u8path(stem + "." + format);
        } else {
            const std::string ext = lowerExt(dest.u8string());
            if (ext != ".mp3" && ext != ".wav") {
                return {{"status", "error"},
                        {"error", "output_path must be a folder or a file ending in .mp3 or .wav; got '" +
                                      dest.filename().u8string() + "'."}};
            }
            format = ext.substr(1);
        }
        auto [target, refused] = audioSaveTarget(o, json(dest.u8string()), "", "output_path");
        if (!refused.empty()) return {{"status", "error"}, {"error", refused}};
        userAudio = target;
    }
    const auto check = [&o] {
        if (o.cancelled && o.cancelled()) throw DictationStopped{};
    };
    const auto say = [&o](const std::string& line) {
        if (o.progress) o.progress(line);
    };
    const auto started = std::chrono::steady_clock::now();
    fs::path audio, scriptFile;
    std::string chosen;
    std::vector<std::string> reasons, leftOut, pieces, spokenPages;
    std::optional<std::string> script;
    double seconds = 0;
    const MediaEndpoint ep = o.chatEndpoint();
    try {
        say("Reading " + name);
        auto [text, isMarkdown] = documentText(source, name);
        const std::string pages = str("pages");
        if (!pages.empty()) text = dictation::selectPages(text, pages, name);
        if (text.size() > dictation::kMaxChars) throw dictation::tooLongError(text, name);
        for (const auto& [n, body] : dictation::splitPages(text)) {
            (void)body;
            if (n && *n) spokenPages.push_back(std::to_string(*n));
        }
        std::tie(chosen, reasons) = dictation::chooseForm(text, form);
        // Before the rewrite: a missing voice must not cost its model calls.
        checkSpeechModel(ep);
        std::vector<dictation::Block> blocks;
        if (chosen == dictation::kListening) {
            if (!userAudio.empty()) {
                // Asked before the work, not after it: the script is a second file in the user's folder.
                userScript = fs::path(userAudio).replace_extension(".script.md");
                auto [target, refused] = audioSaveTarget(o, json(userScript.u8string()), "", "output_path");
                if (!refused.empty()) return {{"status", "error"}, {"error", refused}};
            }
            script = dictation::rewriteForListening(
                text, stem,
                [&](const std::string& system, const std::string& prompt) {
                    check();
                    try {
                        const MediaToolsOptions::ModelReply r = o.askModel(system, prompt, dictation::kRewriteMaxTokens);
                        if (r.cutOff) {
                            throw dictation::DictationError(
                                "The model ran out of room part-way through the listening script, so it would be "
                                "cut short. Dictate the document as written, or in smaller page ranges.");
                        }
                        return r.text;
                    } catch (const HttpError& e) {
                        throw dictation::DictationError("The chat model failed while writing the listening script: " +
                                                        serverMessage(e));
                    }
                },
                [&](size_t index, size_t total) {
                    check();
                    say("Writing the listening script: part " + std::to_string(index) + " of " + std::to_string(total));
                },
                &leftOut);
            blocks = dictation::markdownBlocks(*script);
        } else {
            blocks = isMarkdown ? dictation::markdownBlocks(text) : dictation::plainBlocks(text);
        }
        pieces = dictation::speechPieces(blocks);
        if (pieces.empty()) throw dictation::DictationError(name + " left nothing to say once page marks were removed.");
        check();
        const long minutes = std::max(1L, std::lround(dictation::spokenMinutes(pieces)));
        const std::string dirText = o.audioOutputDir ? o.audioOutputDir() : MediaTools::defaultAudioOutputDir();
        if (dirText.empty()) throw std::runtime_error("GAIA's audio folder could not be found: neither GAIA_HOME nor the home folder is set.");
        fs::create_directories(fs::u8path(dirText), ec);
        std::string hint;
        for (char c : stem) hint.push_back(std::isalnum(static_cast<unsigned char>(c)) ? c : '_');
        hint = hint.substr(0, 24);
        while (!hint.empty() && hint.front() == '_') hint.erase(0, 1);
        while (!hint.empty() && hint.back() == '_') hint.pop_back();
        audio = fs::u8path(dirText) /
                fs::u8path("dictation_" + (hint.empty() ? "" : hint + "_") + timestampTag() + "_" + secureRandomHex(6) + "." + format);
        beforeChange(audio.u8string(), "dictate_document");
        seconds = synthesizeFile(ep, pieces, audio, voice, speed, format, [&](size_t index, size_t total) {
            check();
            say("Recording about " + std::to_string(minutes) + " min of audio: part " + std::to_string(index) + " of " +
                std::to_string(total));
        });
        if (script) {
            scriptFile = fs::path(audio).replace_extension(".script.md");
            beforeChange(scriptFile.u8string(), "dictate_document");
            std::ofstream out(scriptFile, std::ios::binary);
            out << *script;
            out.close();
            if (out.fail()) {
                return {{"status", "error"},
                        {"error", "The audio was recorded but its listening script could not be saved to " + scriptFile.u8string()},
                        {"kept_at", audio.u8string()}};
            }
        }
    } catch (const DictationStopped&) {
        if (!audio.empty()) fs::remove(audio, ec);
        return {{"status", "cancelled"}, {"message", "Stopped before " + name + " was fully recorded; no audio was saved."}};
    } catch (const HttpError& e) {
        return {{"status", "error"}, {"error", "Speech synthesis failed: " + serverMessage(e)}};
    } catch (const std::exception& e) {
        return {{"status", "error"}, {"error", e.what()}};
    }
    std::string scriptNotCopied;
    if (!userAudio.empty()) {
        const std::string notSaved = copyForUser(o, audio, userAudio);
        if (!notSaved.empty()) return {{"status", "error"}, {"error", notSaved}, {"kept_at", audio.u8string()}};
        if (!scriptFile.empty() && !userScript.empty()) {
            scriptNotCopied = copyForUser(o, scriptFile, userScript);
            if (!scriptNotCopied.empty()) userScript.clear();
        }
    }
    std::string why;
    if (chosen == dictation::kListening) {
        why = !reasons.empty() && form == "auto" ? "rewritten for listening because it has " + joinAnd(reasons)
                                                 : "rewritten for listening, as asked";
    } else {
        why = form == "auto" ? "read as written; nothing in it needed rewording for the ear"
                             : "read as written, as asked" + (reasons.empty() ? std::string() : "; its " + joinAnd(reasons) + " are read out literally");
    }
    size_t wordCount = 0;
    for (const std::string& p : pieces) {
        std::istringstream in(p);
        for (std::string w; in >> w;) ++wordCount;
    }
    json result = {{"status", "success"},
                   {"document", name},
                   {"form", chosen},
                   {"form_reason", why},
                   {"audio_path", audio.u8string()},
                   {"file_path", (userAudio.empty() ? audio : userAudio).u8string()},
                   {"duration_seconds", std::round(seconds * 100) / 100},
                   {"format", format},
                   {"size_bytes", fs::file_size(audio, ec)},
                   {"voice", voice},
                   {"model", speech::kModel},
                   {"words", wordCount},
                   {"chunks", pieces.size()},
                   {"generation_time_s", std::round(std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count() * 10) / 10}};
    if (!spokenPages.empty()) result["pages"] = spokenPages.front() + "-" + spokenPages.back();
    if (!userAudio.empty()) result["saved_to"] = userAudio.u8string();
    if (!scriptFile.empty()) result["script_path"] = (userScript.empty() ? scriptFile : userScript).u8string();
    if (!scriptNotCopied.empty()) result["script_not_copied"] = scriptNotCopied;
    if (!leftOut.empty()) {
        std::set<std::string, bool (*)(const std::string&, const std::string&)> unique(
            leftOut.begin(), leftOut.end(), [](const std::string& x, const std::string& y) {
                return x.size() != y.size() ? x.size() < y.size() : x < y;
            });
        std::string listed;
        size_t shown = 0;
        for (const std::string& n : unique) {
            if (shown++ == 12) break;
            listed += (listed.empty() ? "" : ", ") + dictation::withCommas(n);
        }
        result["figures_left_out"] = "The listening script does not say these figures from the document: " + listed +
                                     ". They may be page or reference numbers dropped on purpose; tell the user so they "
                                     "can check the script.";
    }
    return result;
}

void registerDictationTool(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo t;
    t.name = "dictate_document";
    t.description =
        "Read a document aloud into one audio file the user can play. Use for \"dictate this\" or \"turn this PDF into "
        "audio\". Reads the whole PDF, Word, Excel, PowerPoint, text or Markdown file itself: do not read or index it "
        "first.";
    t.parameters = {
        {"file_path", ToolParamType::STRING, true, "The document; for an attachment, the path in its link."},
        {"form", ToolParamType::STRING, false,
         "\"auto\" rewrites tables, charts, footnotes and links for listening; \"as_written\" keeps exact words; "
         "\"listening\" always rewrites."},
        {"output_path", ToolParamType::STRING, false,
         "A folder or new .mp3/.wav file the user asked for. Empty keeps it in GAIA's audio folder."},
        {"pages", ToolParamType::STRING, false, "PDF pages to read, such as \"3-10\". Empty reads all."},
        {"voice", ToolParamType::STRING, false, "Kokoro voice. Omit to use the user's read-aloud voice."},
        {"speed", ToolParamType::NUMBER, false, "Rate from 0.5 to 2.0. Omit to use the user's speed."},
        {"audio_format", ToolParamType::STRING, false, "\"mp3\" (smaller) or \"wav\"."}};
    t.policy = ToolPolicy::ALLOW;
    t.atomic = true;
    t.onDemand = true;
    t.callback = [opts](const json& a) { return dictateDocument(*opts, a); };
    registry.registerTool(std::move(t));
}

// The error for a transcript path that isn't there, naming the newest ones that are.
std::string missingTranscript(const fs::path& source) {
    std::string error = "No transcript at " + source.u8string() +
                        ". Pass the transcript_path that transcribe_media returned, copied exactly, or run "
                        "transcribe_media first.";
    std::vector<std::pair<fs::file_time_type, fs::path>> found;
    std::error_code ec;
    const fs::path dir = fs::u8path(gaiaHome()) / "transcripts";
    for (fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
        if (it->path().extension() == ".txt" && it->is_regular_file(ec)) found.emplace_back(it->last_write_time(ec), it->path());
    }
    std::sort(found.begin(), found.end(), [](const auto& x, const auto& y) { return x.first > y.first; });
    for (size_t i = 0; i < found.size() && i < 5; ++i) {
        error += (i ? "; " : " Transcripts that do exist: ") + found[i].second.u8string();
    }
    return error;
}

// GAIA's own transcript folder is exempt from the folder checks: the transcript tools write there,
// and the next call must be able to read back what the last one wrote.
std::string transcriptAccess(const MediaToolsOptions& o, const fs::path& path, bool write) {
    std::error_code ec;
    const fs::path dir = fs::weakly_canonical(fs::u8path(gaiaHome()) / "transcripts", ec);
    const fs::path real = fs::weakly_canonical(path, ec);
    if (!ec && !dir.empty()) {
        const auto rel = real.lexically_relative(dir);
        if (!rel.empty() && *rel.begin() != ".." && rel != ".") return "";
    }
    const auto& check = write ? o.checkPath : o.checkRead;
    return check ? check(path.u8string()) : "";
}

json exportTranscript(const MediaToolsOptions& o, const json& a) {
    const auto str = [&a](const char* key) {
        return a.contains(key) && a[key].is_string() ? trim(a[key].get<std::string>()) : std::string();
    };
    std::string chosen = detail::lowerAscii(str("format").empty() ? "srt" : str("format"));
    if (!chosen.empty() && chosen.front() == '.') chosen.erase(0, 1);
    const auto& formats = transcript::exportFormats();
    if (std::find(formats.begin(), formats.end(), chosen) == formats.end()) {
        return {{"status", "error"}, {"error", "Unknown format '" + str("format") + "'. Use one of: srt, vtt, txt."}};
    }
    const std::string asked = str("transcript_path");
    if (asked.empty()) return {{"status", "error"}, {"error", "transcript_path names no transcript."}};
    std::error_code ec;
    const fs::path source = fs::absolute(expandUserPath(asked), ec);
    if (const std::string refused = transcriptAccess(o, source, false); !refused.empty()) {
        return {{"status", "error"}, {"error", refused}};
    }
    if (!fs::is_regular_file(source, ec)) return {{"status", "error"}, {"error", missingTranscript(source)}};
    std::vector<transcript::Segment> segments;
    try {
        segments = transcript::segmentsOf(transcript::readTimings(source.u8string()));
    } catch (const transcript::TranscriptError& e) {
        return {{"status", "error"},
                {"error", "The timings beside " + source.u8string() + " can't be read: " + e.what() +
                              ". Re-run transcribe_media on the original recording to regenerate them."}};
    }
    if (segments.empty()) {
        return {{"status", "error"},
                {"error", "No segment timings found next to " + source.u8string() + " (expected " +
                              fs::u8path(transcript::timingsPathFor(source.u8string())).filename().u8string() +
                              "), so times cannot be reported. Re-run transcribe_media on the original recording to "
                              "regenerate them."}};
    }
    const std::string out = str("output_path");
    const fs::path destination =
        out.empty() ? source.parent_path() / fs::u8path(transcript::recordingName(source.filename().u8string()) + "." +
                                                       (chosen == "txt" ? "timestamped.txt" : chosen))
                    : fs::absolute(expandUserPath(out), ec);
    if (const std::string refused = transcriptAccess(o, destination, true); !refused.empty()) {
        return {{"status", "error"}, {"error", refused}};
    }
    std::string rendered;
    if (chosen == "srt") {
        rendered = transcript::toSrt(segments);
    } else if (chosen == "vtt") {
        rendered = transcript::toVtt(segments);
    } else {
        for (const std::string& line : transcript::transcriptLines(segments)) rendered += line + "\n";
    }
    if (const std::string notKept = keepForUndo(destination, "export_transcript"); !notKept.empty()) {
        return {{"status", "error"}, {"error", notKept}};
    }
    fs::create_directories(destination.parent_path(), ec);
    std::ofstream file(destination, std::ios::binary | std::ios::trunc);
    file << rendered;
    file.close();
    if (file.fail()) return {{"status", "error"}, {"error", "Could not write " + destination.u8string()}};
    return {{"status", "success"}, {"export_path", destination.u8string()}, {"format", chosen}, {"cues", segments.size()}};
}

struct RefineStopped {};

// Who speaks each turn of `batch`, halving the batch when a thinking model spends its whole
// reply on reasoning.
std::vector<transcript::Named> nameTurns(const MediaToolsOptions& o, const std::vector<transcript::Turn>& batch,
                                         std::vector<std::string>& known) {
    if (o.cancelled && o.cancelled()) throw RefineStopped{};
    const MediaToolsOptions::ModelReply r = o.askModel("", transcript::nameTurnsPrompt(batch, known), transcript::kRefineMaxTokens);
    if (trim(r.text).empty()) {
        if (r.cutOff && batch.size() > static_cast<size_t>(transcript::kMinTurnsPerCall)) {
            const auto mid = batch.begin() + static_cast<std::ptrdiff_t>(batch.size() / 2);
            std::vector<transcript::Named> named = nameTurns(o, {batch.begin(), mid}, known);
            std::vector<transcript::Named> rest = nameTurns(o, {mid, batch.end()}, known);
            named.insert(named.end(), rest.begin(), rest.end());
            return named;
        }
        throw std::runtime_error(std::string("the language model returned no names for this part of the transcript") +
                                 (r.cutOff ? " (it ran out of reply room)" : ""));
    }
    std::vector<std::string> texts;
    for (const transcript::Turn& t : batch) texts.push_back(transcript::turnText(t));
    return transcript::cleanTurnLabels(transcript::parseTurnLabels(r.text, batch.size()), texts, known);
}

std::string askText(const MediaToolsOptions& o, const std::string& prompt) {
    if (o.cancelled && o.cancelled()) throw RefineStopped{};
    const MediaToolsOptions::ModelReply r = o.askModel("", prompt, transcript::kRefineMaxTokens);
    if (trim(r.text).empty()) throw std::runtime_error("the language model returned no reply");
    return r.text;
}

json refineTranscript(const MediaToolsOptions& o, const json& a) {
    const auto str = [&a](const char* key) {
        return a.contains(key) && a[key].is_string() ? trim(a[key].get<std::string>()) : std::string();
    };
    const auto say = [&o](const std::string& line) {
        if (o.progress) o.progress(line);
    };
    const std::string asked = str("transcript_path");
    if (asked.empty()) return {{"status", "error"}, {"error", "transcript_path names no transcript."}};
    std::error_code ec;
    const fs::path source = fs::absolute(expandUserPath(asked), ec);
    const std::string out = str("output_path");
    const fs::path destination =
        out.empty() ? fs::path(source).replace_extension(".transcript.md") : fs::absolute(expandUserPath(out), ec);
    for (const auto& [path, write] : {std::pair<fs::path, bool>{source, false}, {destination, true}}) {
        if (const std::string refused = transcriptAccess(o, path, write); !refused.empty()) {
            return {{"status", "error"}, {"error", refused}};
        }
    }
    if (!fs::is_regular_file(source, ec)) return {{"status", "error"}, {"error", missingTranscript(source)}};
    std::ifstream in(source, std::ios::binary);
    std::ostringstream raw;
    raw << in.rdbuf();
    if (trim(raw.str()).empty()) return {{"status", "error"}, {"error", source.u8string() + " is empty."}};

    say("Preparing the transcript");
    json timings = transcript::readTimings(source.u8string());
    std::vector<transcript::Segment> segments;
    std::vector<transcript::SpeakerSpan> spans;
    try {
        segments = transcript::segmentsOf(timings);
        spans = transcript::speakersOf(timings);
    } catch (const transcript::TranscriptError& e) {
        return {{"status", "error"},
                {"error", "The timings beside " + source.u8string() + " can't be read: " + e.what() +
                              ". Re-run transcribe_media on the original media file to regenerate both files."}};
    }
    if (segments.empty()) {
        return {{"status", "error"},
                {"error", "No segment timings found next to " + source.u8string() + " (expected " +
                              fs::u8path(transcript::timingsPathFor(source.u8string())).filename().u8string() +
                              "). Speaker turns are derived from pauses in the recording; without them the result "
                              "would be invented. Re-run transcribe_media on the original media file to regenerate "
                              "both files."}};
    }
    const bool acoustic = !spans.empty();
    std::vector<transcript::Turn> turns;
    std::vector<transcript::Named> named;
    try {
        if (acoustic) {
            // The voices are separated already; only their names are unknown.
            std::vector<std::string> labels;
            std::tie(turns, labels) = transcript::turnsFromSpeakers(segments, spans);
            for (size_t i = 0; i < turns.size(); ++i) named.emplace_back(labels[i], transcript::turnText(turns[i]));
            say("Matching names to voices...");
            std::vector<std::string> voices = transcript::speakersIn(named);
            named = transcript::applyAliases(
                named, transcript::parseAliasMap(askText(o, transcript::nameVoicesPrompt(named)), voices), true);
        } else {
            turns = transcript::turnsFromGaps(segments);
            std::vector<std::string> known;
            const size_t per = transcript::kRefineTurnsPerCall;
            const size_t batches = (turns.size() + per - 1) / per;
            for (size_t b = 0; b < batches; ++b) {
                say("Identifying speakers — batch " + std::to_string(b + 1) + " of " + std::to_string(batches));
                const auto from = turns.begin() + static_cast<std::ptrdiff_t>(b * per);
                const auto to = turns.begin() + static_cast<std::ptrdiff_t>((std::min)(turns.size(), (b + 1) * per));
                const std::vector<transcript::Named> part = nameTurns(o, {from, to}, known);
                named.insert(named.end(), part.begin(), part.end());
            }
            // Only pause-split turns over-split; voices separated from the audio are never merged.
            say("Consolidating speakers...");
            if (const std::string prompt = transcript::consolidatePrompt(named); !prompt.empty()) {
                named = transcript::applyAliases(
                    named, transcript::parseAliasMap(askText(o, prompt), transcript::speakersIn(named)), false);
            }
        }
    } catch (const RefineStopped&) {
        return {{"status", "cancelled"}, {"message", "Stopped before the speakers were named; " + source.u8string() + " is unchanged."}};
    } catch (const std::exception& e) {
        return {{"status", "error"},
                {"error", std::string("Speaker identification failed: ") + e.what() + ". The raw transcript at " +
                              source.u8string() + " and its timings are unchanged; fix the cause and call "
                              "refine_transcript on it again."},
                {"source_transcript", source.u8string()}};
    }
    const std::vector<std::string> speakers = transcript::speakersIn(named);
    const std::string document = transcript::renderRefined(source.u8string(), source.stem().u8string(), speakers,
                                                           transcript::timedParagraphs(turns, named), acoustic);
    for (const fs::path& written : {destination, fs::u8path(transcript::timingsPathFor(destination.u8string()))}) {
        if (const std::string notKept = keepForUndo(written, "refine_transcript"); !notKept.empty()) {
            return {{"status", "error"}, {"error", notKept}};
        }
    }
    fs::create_directories(destination.parent_path(), ec);
    {
        std::ofstream file(destination, std::ios::binary | std::ios::trunc);
        file << document;
        file.close();
        if (file.fail()) return {{"status", "error"}, {"error", "Could not write " + destination.u8string()}};
    }
    {
        // Subtitles and analysis read these; this is where each segment's speaker becomes known.
        std::ofstream file(fs::u8path(transcript::timingsPathFor(destination.u8string())), std::ios::binary | std::ios::trunc);
        file << transcript::refinedTimings(timings, turns, named).dump();
    }
    say("Indexing transcript for questions...");
    const std::string notIndexed = o.indexDocument ? o.indexDocument(destination.u8string()) : "indexing is unavailable";
    const std::string where = destination.u8string();
    json result = {{"status", "success"},
                   {"refined_path", where},
                   {"speakers", speakers},
                   {"turns", transcript::mergeAdjacent(named).size()},
                   {"indexed", notIndexed.empty()},
                   {"source_transcript", source.u8string()},
                   {"next_step",
                    "Timestamped, speaker-labelled transcript saved to " + where +
                        (notIndexed.empty() ? " and indexed, so questions about this recording can now be answered "
                                              "from it, with the time each thing was said."
                                            : ".") +
                        "\n\nDo these two things, in this order:\n1. If the user wants every item of some kind, "
                        "timestamps or a structured list, call analyze_transcript('" + where +
                        "', request=<what they asked for>, fields=<what to report per item>). Otherwise call "
                        "summarize_document('" + where +
                        "', summary_type='detailed') and build the brief and action items from what it returns. Both "
                        "read the whole transcript. Do NOT use query_documents for this — it returns only the top "
                        "few matching chunks, so the result would silently miss most of what was said.\n2. Tell the "
                        "user where the files are, and that they can now ask questions about specific details of the "
                        "recording.\n\nAnswering with a question instead of a result is not acceptable here: the user "
                        "already asked for one."}};
    if (!notIndexed.empty()) result["not_indexed"] = notIndexed;
    return result;
}

void registerRefineTranscriptTool(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo t;
    t.name = "refine_transcript";
    t.description =
        "Label the speakers and add timestamps to a raw transcript. Call on the file transcribe_media produced, "
        "BEFORE summarizing: a summary off the raw transcript has no speakers. Writes a new file; summarize that one.";
    t.parameters = {
        {"transcript_path", ToolParamType::STRING, true, "The raw transcript from transcribe_media."},
        {"output_path", ToolParamType::STRING, false, "Where to write it. Empty writes alongside as <name>.transcript.md"}};
    t.policy = ToolPolicy::ALLOW;
    t.atomic = true;
    t.onDemand = true;
    t.callback = [opts](const json& a) { return refineTranscript(*opts, a); };
    registry.registerTool(std::move(t));
}

// ---- transcribe_media: the port of gaiapy's AudioToolsMixin._transcribe_media ----

constexpr double kRealtimeFactor = 9.0;
constexpr size_t kPreviewChars = 1200;
constexpr size_t kMaxReportedSpans = 25;
constexpr double kMinSpeechCharsPerMinute = 60;
constexpr double kMinSpeechCheckSeconds = 15;
constexpr double kMediaCacheDays = 14;
constexpr int kTranscribeRequestSeconds = 1800;

struct TranscribeStopped {};

fs::path transcriptsDir() { return fs::u8path(gaiaHome()) / "transcripts"; }

}  // namespace

bool isMediaLink(const std::string& text) {
    static const std::regex scheme(R"(^[a-zA-Z][a-zA-Z0-9+.-]{0,30}://)");
    static const std::regex bare(R"(^(?:[\w-]{1,63}\.)?(?:youtube\.com|youtu\.be)/)", std::regex::icase);
    const std::string t = detail::trim(text);
    return std::regex_search(t, scheme) || std::regex_search(t, bare);
}

namespace {

// A new folder only this user can read: decoded meeting audio sits in it.
fs::path privateScratchDir() {
    const fs::path base = fs::temp_directory_path();
    for (int attempt = 0; attempt < 8; ++attempt) {
        const fs::path dir = base / ("gaia-media-" + secureRandomHex(16));
#ifdef _WIN32
        std::error_code ec;
        if (fs::create_directory(dir, ec)) return dir;
#else
        if (::mkdir(dir.c_str(), 0700) == 0) return dir;
        if (errno != EEXIST) break;
#endif
    }
    throw std::runtime_error("Could not make a private folder for decoded audio in " + base.u8string() +
                             ". Check that the temp folder exists and has free space.");
}

// A duration as a person says it: 45s, 12m 05s, 1h 02m.
std::string clockText(double seconds) {
    const long long s = seconds > 0 ? static_cast<long long>((std::min)(seconds, 3.2e11)) : 0;
    char buf[48];
    if (s < 60) {
        std::snprintf(buf, sizeof(buf), "%llds", s);
    } else if (s < 3600) {
        std::snprintf(buf, sizeof(buf), "%lldm %02llds", s / 60, s % 60);
    } else {
        std::snprintf(buf, sizeof(buf), "%lldh %02lldm", s / 3600, (s / 60) % 60);
    }
    return buf;
}

// The recording's name as letters and digits joined by hyphens: small models retype paths,
// and a quote, bracket or doubled space in a video title came back changed.
std::string plainStem(const fs::path& source) {
    const std::string stem = source.stem().u8string();
    std::vector<std::string> words(1);
    for (size_t i = 0; i < stem.size();) {
        const unsigned char c = static_cast<unsigned char>(stem[i]);
        const size_t len = c >= 0xF0 ? 4 : c >= 0xE0 ? 3 : c >= 0xC0 ? 2 : 1;
        const std::string ch = stem.substr(i, len);
        char32_t cp = c;
        if (len > 1) {
            cp = c & (0xFF >> (len + 1));
            for (size_t k = 1; k < ch.size(); ++k) cp = (cp << 6) | (static_cast<unsigned char>(ch[k]) & 0x3F);
        }
        i += len;
        const bool mark = cp >= 0x300 && cp <= 0x36F;
        const bool letter = cp < 0x80 ? std::isalnum(static_cast<int>(cp)) != 0
                                       : !mark && !(cp >= 0x80 && cp <= 0xBF && cp != 0xAA && cp != 0xB2 && cp != 0xB3 &&
                                                    cp != 0xB5 && cp != 0xB9 && cp != 0xBA && !(cp >= 0xBC)) &&
                                             cp != 0xD7 && cp != 0xF7 && !(cp >= 0x2000 && cp <= 0x2BFF) &&
                                             !(cp >= 0x3000 && cp <= 0x303F) && !(cp >= 0xFE30 && cp <= 0xFE4F) &&
                                             !(cp >= 0xFF00 && cp <= 0xFF20) && !(cp >= 0xFF3B && cp <= 0xFF40) &&
                                             !(cp >= 0xFF5B && cp <= 0xFF65) && !(cp >= 0xE000 && cp <= 0xF8FF) &&
                                             !(cp >= 0x1F000 && cp <= 0x1FAFF);
        if (mark) continue;
        if (letter) {
            words.back() += ch;
        } else if (!words.back().empty()) {
            words.emplace_back();
        }
    }
    std::string joined;
    for (const std::string& w : words) {
        if (!w.empty()) joined += (joined.empty() ? "" : "-") + w;
    }
    // At most 120 characters, as gaiapy cuts it.
    size_t at = 0, chars = 0;
    while (at < joined.size() && chars < 120) {
        ++at;
        while (at < joined.size() && (static_cast<unsigned char>(joined[at]) & 0xC0) == 0x80) ++at;
        ++chars;
    }
    joined.resize(at);
    return joined.empty() ? "recording" : joined;
}

// Characters, not bytes, as gaiapy's len() counts them.
size_t charCount(const std::string& s) {
    size_t n = 0;
    for (const char c : s) n += (static_cast<unsigned char>(c) & 0xC0) != 0x80;
    return n;
}

json sourceRecord(const fs::path& source) {
    std::error_code ec;
    return {{"name", source.filename().u8string()}, {"size", fs::file_size(source, ec)}};
}

// The timings beside a transcript: empty when there are none, nothing when they are damaged.
std::optional<json> readTimingsIfReadable(const fs::path& transcriptPath) {
    std::error_code ec;
    if (!fs::is_regular_file(fs::u8path(transcript::timingsPathFor(transcriptPath.u8string())), ec)) return json::object();
    try {
        return transcript::readTimings(transcriptPath.u8string());
    } catch (const std::exception&) {
        return std::nullopt;
    }
}

// talk.mp4 in two folders, or talk.mp4 and talk.m4a, map to one transcript name.
bool belongsToOtherRecording(const fs::path& transcriptPath, const fs::path& source) {
    const std::optional<json> read = readTimingsIfReadable(transcriptPath);
    // Damaged timings: the file can't be shown to be this recording's, so it isn't overwritten.
    if (!read) return true;
    const json& t = *read;
    if (!t.is_object() || !t.contains("source")) return false;
    const json& recorded = t["source"];
    const bool empty = recorded.is_null() || (recorded.is_object() && recorded.empty()) ||
                       (recorded.is_string() && recorded.get<std::string>().empty());
    return !empty && recorded != sourceRecord(source);
}

uint64_t fnv64(const std::string& text) {
    uint64_t h = 1469598103934665603ULL;
    for (const unsigned char c : text) {
        h ^= c;
        h *= 1099511628211ULL;
    }
    return h;
}

std::string shortTag(const std::string& text) {
    char buf[20];
    std::snprintf(buf, sizeof(buf), "%08llx", static_cast<unsigned long long>(fnv64(text) & 0xFFFFFFFFULL));
    return buf;
}

fs::path transcriptDestination(const fs::path& source, const std::string& outputPath) {
    std::error_code ec;
    if (!outputPath.empty()) return fs::absolute(expandUserPath(outputPath), ec);
    const std::string stem = plainStem(source);
    const fs::path plain = transcriptsDir() / fs::u8path(stem + ".txt");
    if (belongsToOtherRecording(plain, source)) return transcriptsDir() / fs::u8path(stem + "-" + shortTag(source.u8string()) + ".txt");
    return plain;
}

std::string speechWarning(const std::string& text, double seconds) {
    const double minutes = (std::max)(seconds, kMinSpeechCheckSeconds) / 60;
    const size_t chars = charCount(trim(text));
    if (static_cast<double>(chars) / minutes >= kMinSpeechCharsPerMinute) return "";
    return "This recording has almost no speech: " + std::to_string(chars) + " characters in " + clockText(seconds) +
           ". What the transcript shows may not have been said at all. Tell the user that, and do not summarize it "
           "or analyze it.";
}

std::string transcriptNextStep(const fs::path& destination, size_t chars) {
    const std::string d = destination.u8string();
    return "Raw transcript saved to " + d + " (" + std::to_string(chars) +
           " chars). Tell the user this path. Then, in order:\n1. Call refine_transcript('" + d +
           "') — it labels the speakers and adds timestamps, and returns the path of a better transcript.\n2. Call "
           "summarize_document on the file refine_transcript returns, for the summary and action items. If the user "
           "wants every item of some kind, timestamps, or a structured list, call analyze_transcript on that file "
           "instead.\nDo NOT summarise this raw file, do NOT summarise from `preview` (it is the first 1200 "
           "characters only), and do NOT use query_documents for a summary — it returns only the top few matching "
           "chunks and would miss most of the meeting.";
}

std::string firstCharsOf(const std::string& s, size_t chars) {
    size_t i = 0, n = 0;
    while (i < s.size() && n < chars) {
        ++i;
        while (i < s.size() && (static_cast<unsigned char>(s[i]) & 0xC0) == 0x80) ++i;
        ++n;
    }
    return s.substr(0, i);
}

std::optional<json> existingTranscript(const fs::path& source, const std::string& outputPath) {
    const fs::path destination = transcriptDestination(source, outputPath);
    std::error_code ec;
    if (!fs::is_regular_file(destination, ec) ||
        !fs::is_regular_file(fs::u8path(transcript::timingsPathFor(destination.u8string())), ec)) {
        return std::nullopt;
    }
    if (belongsToOtherRecording(destination, source)) return std::nullopt;
    const std::optional<json> timings = readTimingsIfReadable(destination);
    if (!timings) return std::nullopt;
    const auto sourceTime = fs::last_write_time(source, ec);
    if (ec) return std::nullopt;
    const auto transcriptTime = fs::last_write_time(destination, ec);
    if (ec || sourceTime > transcriptTime) return std::nullopt;
    std::ifstream in(destination, std::ios::binary);
    std::ostringstream body;
    body << in.rdbuf();
    const std::string text = body.str();
    if (trim(text).empty()) return std::nullopt;
    const double duration = timings->is_object() && timings->contains("duration") && (*timings)["duration"].is_number()
                                ? (*timings)["duration"].get<double>()
                                : 0;
    const std::string d = destination.u8string();
    json r = {{"status", "success"},
              {"transcript_path", d},
              {"reused", true},
              {"language", ""},
              {"character_count", charCount(text)},
              {"preview", firstCharsOf(text, kPreviewChars)},
              {"low_confidence_spans", json::array()},
              {"low_confidence_span_count", 0},
              {"next_step", "This recording was already transcribed; " + d +
                                " is the existing transcript and nothing was re-run.\n\nIf you are answering a question "
                                "about the meeting, the transcript is already indexed — use query_documents rather "
                                "than calling this tool again. If you still need the speaker-labelled version, call "
                                "refine_transcript('" + d +
                                "'). For every item of some kind, with timestamps, call analyze_transcript on the "
                                "refined file."}};
    if (duration > 0) {
        if (const std::string w = speechWarning(text, duration); !w.empty()) r["speech_warning"] = w;
    }
    return r;
}

// Clears what has sat in a cache past `days`; says what it could not clear.
void pruneOlderThan(const fs::path& folder, double days, const std::function<void(const std::string&)>& say) {
    std::error_code ec;
    if (!fs::is_directory(folder, ec)) return;
    const auto cutoff = fs::file_time_type::clock::now() -
                        std::chrono::duration_cast<fs::file_time_type::duration>(std::chrono::duration<double>(days * 86400));
    fs::directory_iterator it(folder, ec), end;
    for (; !ec && it != end; it.increment(ec)) {
        std::error_code entryEc;
        const auto when = fs::last_write_time(it->path(), entryEc);
        if (entryEc || when >= cutoff) continue;
        fs::remove_all(it->path(), entryEc);
        if (entryEc && say) say("Could not clear an old copy at " + it->path().u8string() + ": " + entryEc.message());
    }
}

std::string findMediaProgram(const std::string& name) {
#ifdef _WIN32
    std::string found = findProgramOnPath(name);
    if (!found.empty()) return found;
#else
    if (const char* path = std::getenv("PATH")) {
        std::stringstream dirs(path);
        std::string dir;
        while (std::getline(dirs, dir, ':')) {
            if (dir.empty() || dir.front() != '/') continue;  // a relative entry means the working folder
            const fs::path candidate = fs::path(dir) / name;
            std::error_code ec;
            if (fs::is_regular_file(candidate, ec) && ::access(candidate.c_str(), X_OK) == 0) return candidate.string();
        }
    }
#endif
    // Where a package manager installs without changing this process's PATH.
    std::vector<fs::path> extra;
#ifdef _WIN32
    if (const char* local = std::getenv("LOCALAPPDATA")) extra.push_back(fs::u8path(local) / "Microsoft" / "WinGet" / "Links");
    const std::string exe = name + ".exe";
#else
    extra = {"/usr/local/bin", "/opt/homebrew/bin", "/usr/bin"};
    const std::string exe = name;
#endif
    for (const fs::path& dir : extra) {
        std::error_code ec;
        if (fs::is_regular_file(dir / exe, ec)) return (dir / exe).u8string();
    }
    return "";
}

std::string manualFfmpegHint() {
#ifdef _WIN32
    return "Install it with: winget install Gyan.FFmpeg";
#elif defined(__APPLE__)
    return "Install it with: brew install ffmpeg";
#else
    return "Install it with: sudo apt-get install ffmpeg or sudo dnf install ffmpeg or sudo pacman -S ffmpeg";
#endif
}

// ffmpeg's path, installed with the platform's package manager when it is missing, as gaiapy does.
// A command line for ProcessRunner. cmd /c drops the first and last quote of a line that
// starts with one, so on Windows such a line gets an extra pair.
std::string commandLine(const std::string& line) {
#ifdef _WIN32
    // cmd.exe expands %NAME% even inside quotes.
    if (line.find('%') != std::string::npos) {
        throw std::runtime_error("A path in this command contains %, which Windows' command line would change: " + line +
                                 ". Move ffmpeg or the temp folder to a path without %.");
    }
    if (!line.empty() && line.front() == '"') return "\"" + line + "\"";
#endif
    return line;
}

// A media program's path, installed with the platform's package manager when it is missing,
// as gaiapy installs ffmpeg and yt-dlp.
std::string ensureMediaProgram(const MediaToolsOptions& o, const std::string& program, const std::string& purpose,
                               const std::string& wingetId, const std::string& manualHint) {
    if (std::string found = findMediaProgram(program); !found.empty()) return found;
    std::string install;
#ifdef _WIN32
    if (!findProgramOnPath("winget").empty()) {
        install = "winget install --id " + wingetId +
                  " --exact --source winget --accept-package-agreements --accept-source-agreements";
    }
#elif defined(__APPLE__)
    if (const std::string brew = findMediaProgram("brew"); !brew.empty()) {
        install = detail::shellQuote(brew) + " install " + program;
    }
#else
    (void)wingetId;
#endif
    if (install.empty()) {
        throw std::runtime_error(program + " is required to " + purpose + " but is not installed. " + manualHint +
                                 " Then run this again.");
    }
    if (o.progress) o.progress("Installing " + program + ", one time");
    const ProcessResult r = ProcessRunner::run(install, 900000);
    if (r.cancelled) throw TranscribeStopped{};
    if (r.timedOut) throw std::runtime_error(program + " install timed out after 900s. " + manualHint);
    if (r.exitCode != 0) {
        throw std::runtime_error(program + " install failed (exit " + std::to_string(r.exitCode) + "): " +
                                 trim(r.stderr_output.empty() ? r.stdout_output : r.stderr_output).substr(0, 500) +
                                 "\n" + manualHint);
    }
    std::string found = findMediaProgram(program);
    if (found.empty()) {
        throw std::runtime_error(program + " install reported success but the program is still not found. Restart "
                                 "GAIA so it sees the new PATH. " + manualHint);
    }
    return found;
}

std::string ensureFfmpeg(const MediaToolsOptions& o) {
    return ensureMediaProgram(o, "ffmpeg", "decode audio and video", "Gyan.FFmpeg", manualFfmpegHint());
}

std::string manualYtDlpHint() {
#ifdef _WIN32
    return "Install it with: winget install yt-dlp.yt-dlp";
#elif defined(__APPLE__)
    return "Install it with: brew install yt-dlp";
#else
    return "Install it with: sudo dnf install yt-dlp or sudo apt-get install yt-dlp or pipx install yt-dlp";
#endif
}

constexpr uint64_t kMaxMediaDownloadBytes = 8ULL * 1024 * 1024 * 1024;  // about 150 hours of podcast audio
constexpr int kMediaDownloadSeconds = 6 * 3600;
constexpr int kStoppedByFilter = 101;  // yt-dlp's exit code once --break-match-filters fires
constexpr int kDownloadStallSeconds = 300;  // a downloader that writes nothing this long is stuck
constexpr const char* kTranscriptionDocs = "https://amd-gaia.ai/docs/guides/transcription";
constexpr const char* kFinishedMarker = "download.json";

// `text` with https:// added to a video link pasted without it.
std::string withScheme(const std::string& text) {
    static const std::regex bare(R"(^(?:[\w-]{1,63}\.)?(?:youtube\.com|youtu\.be)/)", std::regex::icase);
    const std::string t = trim(text);
    return std::regex_search(t, bare) ? "https://" + t : t;
}

bool hasMediaExtension(const std::string& path) {
    static const std::set<std::string> kMedia = {
        ".3g2", ".3gp", ".asf", ".avi", ".divx", ".f4v", ".flv", ".m2ts", ".m2v", ".m4v", ".mkv", ".mov",
        ".mp4", ".mpeg", ".mpg", ".mts", ".mxf", ".ogv", ".rm", ".rmvb", ".vob", ".webm", ".wmv", ".aac",
        ".ac3", ".aif", ".aiff", ".amr", ".ape", ".au", ".caf", ".dts", ".eac3", ".flac", ".m4a", ".m4b",
        ".mka", ".mp2", ".mp3", ".oga", ".ogg", ".opus", ".spx", ".wav", ".wma", ".wv"};
    return kMedia.count(detail::lowerAscii(fs::u8path(path).extension().u8string())) > 0;
}

// The path part of an http(s) URL, without query or fragment.
std::string urlPath(const std::string& url) {
    const size_t scheme = url.find("://");
    if (scheme == std::string::npos) return "";
    const size_t slash = url.find('/', scheme + 3);
    if (slash == std::string::npos) return "";
    return url.substr(slash, url.find_first_of("?#", slash) - slash);
}

// Refuses a link that is not public http(s): this PC, its network, or another scheme.
std::string screenedLink(const std::string& given) {
    const std::string url = withScheme(given);
    // yt-dlp reads its link file a line at a time, so a line break would smuggle in a second, unchecked link.
    for (const unsigned char c : url) {
        if (c <= 0x20 || c == 0x7F) {
            throw std::runtime_error("Cannot fetch " + given.substr(0, 200) + ": a link has no spaces, line breaks "
                                     "or control characters. Give one link to one video, or a path to a file on "
                                     "this machine.");
        }
    }
    static const std::regex form(R"(^https?://([^/?#@\s]{1,253})(?:[/?#]|$))", std::regex::icase);
    std::smatch m;
    const auto refuse = [&given](const std::string& why) {
        return std::runtime_error("Cannot fetch " + given + ": " + why + " Give a public http or https link to the "
                                  "video, or a path to a file on this machine. See " + kTranscriptionDocs);
    };
    if (!std::regex_search(url, m, form)) throw refuse("only public http and https links without a sign-in part work.");
    std::string host = m[1].str();
    if (!host.empty() && host.front() == '[') {
        host = host.substr(1, host.find(']') - 1);
    } else if (const size_t colon = host.rfind(':'); colon != std::string::npos) {
        host.erase(colon);
    }
    if (gaia::setting(gaia::Setting::WebFetchAllowPrivate) == "1") return url;
    const WebTools::HostCheck c = WebTools::checkHost(host, [] { return CommandCancelScope::requested(); });
    if (!c.resolved) throw refuse("could not look up " + host + ". Check the address and the network connection.");
    if (!c.blocked.empty()) throw refuse(host + " is on this PC or its local network (" + c.blocked + ").");
    return url;
}

struct FetchedMedia {
    fs::path path;
    std::string url;
    bool reused = false;
};

std::optional<fs::path> finishedDownload(const fs::path& dir) {
    std::error_code ec;
    const fs::path marker = dir / kFinishedMarker;
    if (!fs::is_regular_file(marker, ec)) return std::nullopt;
    std::ifstream in(marker, std::ios::binary);
    const json record = parseBoundedJsonOrDiscarded(in);
    if (!record.is_object() || !record.contains("file") || !record["file"].is_string()) return std::nullopt;
    const fs::path file = dir / fs::u8path(record["file"].get<std::string>());
    if (file.parent_path() != dir || !fs::is_regular_file(file, ec)) return std::nullopt;
    return file;
}

uintmax_t folderBytes(const fs::path& dir) {
    uintmax_t total = 0;
    std::error_code ec;
    for (auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
        std::error_code sizeEc;
        if (it->is_regular_file(sizeEc)) {
            const uintmax_t size = it->file_size(sizeEc);
            if (!sizeEc) total += size;
        }
    }
    return total;
}

// A piece a stopped yt-dlp leaves: X.part, X.part-Frag3, X.ytdl, X.temp.m4a. Matched at the end only,
// since the video's title is part of every name ("Friday.party [id].m4a" is a real download).
bool isDownloadLeftover(const std::string& name) {
    static const std::regex leftover(R"((\.part(-Frag\d+)?|\.ytdl|\.temp(\.[^.]+)?)$)", std::regex::icase);
    return std::regex_search(name, leftover);
}

// A request's own download folder that a crash or a kill left behind, past the longest a download may run.
void removeAbandonedFetches(const fs::path& dir) {
    std::error_code ec;
    const auto oldest = fs::file_time_type::clock::now() - std::chrono::seconds(kMediaDownloadSeconds);
    for (auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
        std::error_code entryEc;
        if (it->path().filename().u8string().rfind(".fetch-", 0) != 0 || !it->is_directory(entryEc)) continue;
        if (it->last_write_time(entryEc) < oldest && !entryEc) fs::remove_all(it->path(), entryEc);
    }
}

void runYtDlp(const MediaToolsOptions& o, const std::string& url, const fs::path& dir) {
    const std::string ytdlp = ensureMediaProgram(o, "yt-dlp", "fetch a video or podcast link", "yt-dlp.yt-dlp",
                                                 manualYtDlpHint());
    // The template and the link go in files: cmd.exe would change a % in them on the command line.
    const fs::path config = dir / "yt-dlp.conf";
    const fs::path links = dir / "link.txt";
    // A user's yt-dlp config can run commands and rewrite the output path, so only this one is read.
    const std::string command = commandLine(detail::shellQuote(ytdlp) + " --ignore-config --config-locations " +
                                            detail::shellQuote(config.u8string()) + " -P " +
                                            detail::shellQuote(dir.u8string()) + " -a " +
                                            detail::shellQuote(links.u8string()));
    {
        std::ofstream c(config, std::ios::binary | std::ios::trunc);
        c << "--no-playlist\n"
             // The catch-all extractor follows links GAIA has not checked; direct files use GAIA's downloader.
             "--ies default,-generic\n"
             "--no-warnings\n"
             "--match-filter !is_live\n"
             "--max-filesize " << kMaxMediaDownloadBytes << "\n"
             // Audio alone is enough, and far smaller than the video.
             "-f bestaudio/best\n"
             "--windows-filenames\n"
             // --no-playlist only covers a video link; a playlist link has no one video.
             "--break-match-filters !playlist_id\n"
             "-o \"%(title).80B [%(id)s].%(ext)s\"\n";
        std::ofstream l(links, std::ios::binary | std::ios::trunc);
        l << url << "\n";
        c.close();
        l.close();
        if (c.fail() || l.fail()) throw std::runtime_error("Could not write the downloader's settings in " + dir.u8string());
    }
    // --max-filesize holds only when the site states a size, so the folder is watched while it runs.
    enum class Ended { No, TooLarge, Stalled };
    Ended ended = Ended::No;
    uintmax_t lastSize = 0;
    auto lastLook = std::chrono::steady_clock::now();
    auto lastGrowth = lastLook;
    const auto stallLimit = std::chrono::seconds(kDownloadStallSeconds);
    ProcessResult r;
    {
        // The innermost scope is the one checked, so it carries Stop too.
        const CommandCancelScope watch([&] {
            if (o.cancelled && o.cancelled()) return true;
            const auto now = std::chrono::steady_clock::now();
            if (now - lastLook < std::chrono::seconds(2)) return false;
            lastLook = now;
            const uintmax_t size = folderBytes(dir);
            if (size > kMaxMediaDownloadBytes) {
                ended = Ended::TooLarge;
            } else if (size != lastSize) {
                lastSize = size;
                lastGrowth = now;
            } else if (now - lastGrowth >= stallLimit) {
                ended = Ended::Stalled;
            }
            return ended != Ended::No;
        });
        r = ProcessRunner::run(command, kMediaDownloadSeconds * 1000, "", {}, 16384, 16384);
    }
    std::error_code ec;
    fs::remove(config, ec);
    fs::remove(links, ec);
    if (ended == Ended::TooLarge) {
        throw std::runtime_error("The download of " + url + " passed the 8 GB limit, so it was stopped. Download it "
                                 "yourself and give GAIA the file.");
    }
    if (ended == Ended::Stalled) {
        throw std::runtime_error("The download of " + url + " received nothing for " +
                                 std::to_string(kDownloadStallSeconds / 60) +
                                 " minutes, so it was stopped. Check the connection and try again, or download it "
                                 "yourself and give GAIA the file.");
    }
    if (r.cancelled) throw TranscribeStopped{};
    if (r.timedOut) {
        throw std::runtime_error("The download of " + url + " was still running after " +
                                 std::to_string(kMediaDownloadSeconds / 3600) +
                                 " hours, so it was stopped. Check the connection, or download it yourself and give "
                                 "GAIA the file.");
    }
    if (r.exitCode == kStoppedByFilter) {
        throw std::runtime_error(url + " is a playlist, channel or search page, not one video, so nothing was "
                                 "downloaded. Use the link to the video you want. See " + kTranscriptionDocs);
    }
    if (r.exitCode != 0) {
        const std::string output = r.stdoutText() + "\n" + r.stderrText();
        std::string reason;
        std::istringstream lines(output);
        for (std::string line; std::getline(lines, line);) {
            if (line.rfind("ERROR", 0) == 0) reason += (reason.empty() ? "" : " ") + trim(line);
        }
        if (reason.empty()) reason = trim(output).substr(trim(output).size() > 300 ? trim(output).size() - 300 : 0);
        throw std::runtime_error("Could not download " + url + " (exit " + std::to_string(r.exitCode) + "): " +
                                 reason.substr(0, 500) +
                                 "\nIf the video is private, age-restricted or needs a login, download it yourself "
                                 "and give GAIA the file. If it plays fine in a browser, the downloader may need "
                                 "updating. See " + std::string(kTranscriptionDocs));
    }
}

// Records `file` (already in `dir`) as the finished download of `dir`, written whole or not at all.
void recordFinished(const fs::path& dir, const fs::path& file) {
    const fs::path pending = dir / (std::string(kFinishedMarker) + "." + secureRandomHex(6));
    std::ofstream marker(pending, std::ios::binary | std::ios::trunc);
    marker << json{{"file", file.filename().u8string()}}.dump();
    marker.close();
    std::error_code ec;
    if (!marker.fail()) fs::rename(pending, dir / kFinishedMarker, ec);
    if (marker.fail() || ec) {
        fs::remove(pending, ec);
        throw std::runtime_error("Could not record the finished download in " + dir.u8string());
    }
}

// The audio of a link, downloaded under GAIA's transcript folder or reused from an earlier request.
FetchedMedia fetchMediaLink(const MediaToolsOptions& o, const std::string& given) {
    const std::string url = screenedLink(given);
    char name[20];
    std::snprintf(name, sizeof(name), "%016llx", static_cast<unsigned long long>(fnv64(trim(url))));
    const fs::path dir = transcriptsDir() / ".downloads" / name;
    if (const auto done = finishedDownload(dir)) return {*done, url, true};
    removeAbandonedFetches(dir);
    // Each request downloads into a folder of its own, so two at once never write the same file.
    const fs::path work = dir / (".fetch-" + secureRandomHex(6));
    std::error_code ec;
    fs::create_directories(work, ec);
    if (ec) throw std::runtime_error("Could not make a folder for the download at " + work.u8string() + ": " + ec.message());
    struct Cleanup {
        fs::path path;
        ~Cleanup() {
            std::error_code ignored;
            fs::remove_all(path, ignored);
        }
    } cleanup{work};
    if (o.progress) o.progress("Downloading " + url);
    fs::path saved;
    if (hasMediaExtension(urlPath(url))) {
        saved = work / fs::u8path(WebTools::safeFileName(fs::u8path(urlPath(url)).filename().u8string()));
        uint64_t shown = 0;
        try {
            WebTools::downloadPublicFile(url, saved.u8string(), kMaxMediaDownloadBytes, kMediaDownloadSeconds,
                                         [&o, &shown](uint64_t bytes) {
                                             if (bytes - shown < 50ULL * 1024 * 1024 || !o.progress) return;
                                             shown = bytes;
                                             o.progress("Downloading — " + std::to_string(bytes / (1024 * 1024)) + " MB");
                                         });
        } catch (const std::exception& e) {
            if (o.cancelled && o.cancelled()) throw TranscribeStopped{};
            throw std::runtime_error(std::string("Could not download ") + url + ": " + e.what() +
                                     " Check that the link opens in a browser, or download the file yourself and "
                                     "give GAIA the file. See " + kTranscriptionDocs);
        }
    } else {
        runYtDlp(o, url, work);
        uintmax_t biggest = 0;
        for (auto it = fs::directory_iterator(work, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
            std::error_code sizeEc;
            if (!it->is_regular_file(sizeEc) || isDownloadLeftover(it->path().filename().u8string())) continue;
            const uintmax_t size = it->file_size(sizeEc);
            if (!sizeEc && size >= biggest) {
                biggest = size;
                saved = it->path();
            }
        }
        if (saved.empty()) {
            throw std::runtime_error("The download of " + url + " produced no file. A playlist, a channel, a live "
                                     "stream, or a page with no video on it does this: use the link to one video. "
                                     "See " + std::string(kTranscriptionDocs));
        }
        if (biggest > kMaxMediaDownloadBytes) {
            throw std::runtime_error("The download of " + url + " passed the 8 GB limit, so it was removed. Download "
                                     "it yourself and give GAIA the file.");
        }
    }
    // Another request for the same link may have finished first; its copy is the one kept.
    if (const auto done = finishedDownload(dir)) return {*done, url, true};
    const fs::path kept = dir / saved.filename();
    fs::rename(saved, kept, ec);
    if (ec) {
        if (const auto done = finishedDownload(dir)) return {*done, url, true};
        throw std::runtime_error("Could not move the download into " + dir.u8string() + ": " + ec.message());
    }
    recordFinished(dir, kept);
    return {kept, url, false};
}

// cmd.exe expands %NAME% even inside quotes; a source whose path holds one is read through a link or copy.
class PercentFreePath {
public:
    PercentFreePath(const fs::path& path, const fs::path& scratch) : path_(path) {
#ifdef _WIN32
        if (path.u8string().find('%') == std::string::npos) return;
        std::string ext = path.extension().u8string();
        ext.erase(std::remove(ext.begin(), ext.end(), '%'), ext.end());
        copy_ = scratch / ("source" + ext);
        std::error_code ec;
        fs::create_hard_link(path, copy_, ec);
        if (ec) fs::copy_file(path, copy_, fs::copy_options::overwrite_existing, ec);
        if (ec) throw std::runtime_error("Can't read " + path.u8string() + ": its name contains %, and copying it failed (" +
                                         ec.message() + "). Rename the file without % and try again.");
        path_ = copy_;
#else
        (void)scratch;
#endif
    }
    ~PercentFreePath() {
        if (copy_.empty()) return;
        std::error_code ec;
        fs::remove(copy_, ec);
    }
    PercentFreePath(const PercentFreePath&) = delete;
    PercentFreePath& operator=(const PercentFreePath&) = delete;
    std::string str() const { return path_.u8string(); }

private:
    fs::path path_, copy_;
};


double probeDuration(const std::string& ffmpeg, const std::string& source) {
    fs::path ffprobe = fs::u8path(ffmpeg).parent_path() / fs::u8path(std::string("ffprobe") + fs::u8path(ffmpeg).extension().u8string());
    std::error_code ec;
    std::string probe = fs::is_regular_file(ffprobe, ec) ? ffprobe.u8string() : findMediaProgram("ffprobe");
    if (probe.empty()) throw std::runtime_error("ffprobe was not found alongside ffmpeg. " + manualFfmpegHint());
    const ProcessResult r = ProcessRunner::run(commandLine(detail::shellQuote(probe) +
                                                           " -v error -show_entries format=duration -of "
                                                           "default=noprint_wrappers=1:nokey=1 " + detail::shellQuote(source)),
                                               60000);
    if (r.cancelled) throw TranscribeStopped{};
    if (r.timedOut) {
        throw std::runtime_error("ffprobe timed out after 60s reading " + source +
                                 ". The file may be corrupt or on an unresponsive drive.");
    }
    if (r.exitCode != 0) {
        throw std::runtime_error("ffprobe could not read " + source + " (exit " + std::to_string(r.exitCode) +
                                 "): " + trim(r.stderr_output).substr(0, 500));
    }
    const std::string raw = trim(r.stdout_output);
    try {
        size_t used = 0;
        const double d = std::stod(raw, &used);
        if (used == raw.size() && std::isfinite(d)) return d;
    } catch (const std::exception&) {
    }
    throw std::runtime_error("ffprobe reported no usable duration for " + source + " (got '" + raw.substr(0, 80) +
                             "'). The file may contain no decodable audio or video stream.");
}

void decodeToWav(const std::string& ffmpeg, const std::string& source, const fs::path& wav, const std::string& name) {
    const ProcessResult r = ProcessRunner::run(commandLine(detail::shellQuote(ffmpeg) + " -y -nostdin -loglevel error -i " +
                                                           detail::shellQuote(source) + " -vn -ar 16000 -ac 1 -c:a pcm_s16le " +
                                                           detail::shellQuote(wav.u8string())),
                                               0, "", {}, 16384);
    if (r.cancelled) throw TranscribeStopped{};
    if (r.exitCode != 0) {
        const std::string err = r.stderr_output;
        if (err.find("does not contain any stream") != std::string::npos || err.find("matches no streams") != std::string::npos) {
            throw std::runtime_error(name + " has no audio track, so there is nothing to transcribe. Check that this is "
                                     "the recording you meant, or export it again with its sound.");
        }
        throw std::runtime_error("ffmpeg failed to decode " + source + " (exit " + std::to_string(r.exitCode) + "): " +
                                 trim(err).substr(0, 500) + "\nVerify the file plays locally and contains an audio stream.");
    }
    std::error_code ec;
    if (!fs::is_regular_file(wav, ec) || fs::file_size(wav, ec) == 0) {
        throw std::runtime_error("ffmpeg exited successfully but produced no audio from " + source +
                                 ". It may have no audio stream.");
    }
}

// The transcription models Lemonade has downloaded.
std::vector<std::string> downloadedSpeechModels(const MediaEndpoint& ep, json* catalogOut = nullptr) {
    HttpClient http = clientFor(ep, 30);
    const json catalog = parseBoundedJson(http.get("/models?show_all=true").body);
    if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) {
        throw std::runtime_error("Unexpected model list from " + ep.baseUrl + ": expected a 'data' list. Check the "
                                 "Lemonade Server version.");
    }
    if (catalogOut) *catalogOut = catalog;
    std::vector<std::string> out;
    for (const json& m : catalog["data"]) {
        if (!m.is_object() || !m.contains("id") || !m["id"].is_string()) continue;
        const json labels = m.value("labels", json::array());
        const bool speech = labels.is_array() && std::find(labels.begin(), labels.end(), "transcription") != labels.end();
        if (speech && m.value("downloaded", true)) out.push_back(m["id"].get<std::string>());
    }
    std::sort(out.begin(), out.end());
    return out;
}

// Downloads and loads the speech model as their own steps, so the user sees them.
void prepareSpeechModel(const MediaToolsOptions& o, const MediaEndpoint& ep, const std::string& model) {
    json catalog;
    (void)downloadedSpeechModels(ep, &catalog);
    const json* entry = nullptr;
    for (const json& m : catalog["data"]) {
        if (m.is_object() && m.value("id", "") == model) entry = &m;
    }
    if (!entry) throw std::runtime_error("Lemonade has no speech model '" + model + "' in its catalog.");
    const json labels = entry->value("labels", json::array());
    if (!labels.is_array() || std::find(labels.begin(), labels.end(), "transcription") == labels.end()) {
        throw std::runtime_error("Lemonade model '" + model + "' is not a speech-to-text model.");
    }
    const std::string blocked =
        localOnlyRefusal(model, ep.baseUrl, [&catalog](const std::string& m) { return recipesInCatalog(m, catalog.dump()); });
    if (!blocked.empty()) throw std::runtime_error(blocked);
    const auto say = [&o](const std::string& line) {
        if (o.progress) o.progress(line);
    };
    if (!entry->value("downloaded", true)) {
        LemonadeClient client(ep.baseUrl);
        client.setApiKey(ep.apiKey, ep.apiKeyHeader);
        client.setAbortCheck([&o] { return o.cancelled && o.cancelled(); });
        say("Downloading the speech model, one time");
        int shown = -1;
        client.pullModel(model, "", "", [&](const PullProgress& p) {
            const uint64_t total = p.totalDownloadSize ? p.totalDownloadSize : p.bytesTotal;
            if (!total) return;
            const int percent = static_cast<int>((std::min)(100.0, 100.0 * static_cast<double>(p.bytesDownloaded) / total));
            if (percent / 5 == shown / 5) return;
            shown = percent;
            say("Downloading the speech model, one time — " + std::to_string(percent) + "%");
        });
        if (o.cancelled && o.cancelled()) throw TranscribeStopped{};
        say("Downloaded the speech model");
    }
    HttpClient http = clientFor(ep, 30);
    const json health = parseBoundedJson(http.get("/health").body);
    bool loaded = false;
    if (health.is_object() && health.contains("all_models_loaded") && health["all_models_loaded"].is_array()) {
        for (const json& m : health["all_models_loaded"]) loaded = loaded || (m.is_object() && m.value("model_name", "") == model);
    }
    if (!loaded) {
        say("Loading the speech model");
        clientFor(ep, 1800).post("/load", json{{"model_name", model}}.dump());
    }
}

json transcribeRequest(const MediaEndpoint& ep, const std::string& wavPath, const std::string& model,
                       const std::string& language) {
    std::ifstream in(fs::u8path(wavPath), std::ios::binary);
    std::ostringstream data;
    data << in.rdbuf();
    std::vector<HttpMultipartPart> parts = {{"file", data.str(), "audio.wav", "audio/wav"},
                                            {"model", model, "", ""},
                                            {"response_format", "verbose_json", "", ""}};
    if (!language.empty()) parts.push_back({"language", language, "", ""});
    try {
        return parseBoundedJson(clientFor(ep, kTranscribeRequestSeconds).postMultipart("/audio/transcriptions", parts).body);
    } catch (const HttpError& e) {
        if (e.status() == 0) {
            throw asr::AsrError("Lemonade Server is not reachable at " + ep.baseUrl + " for transcription: " + e.what());
        }
        throw asr::AsrError("Transcription with " + model + " failed (HTTP " + std::to_string(e.status()) +
                            "): " + serverMessage(e));
    }
}

void writeTimings(const fs::path& destination, const asr::Transcript& t, const json& speakerSpans, const fs::path& source) {
    const auto r3 = [](double v) { return std::round(v * 1000) / 1000; };
    json segments = json::array();
    for (const asr::Segment& s : t.segments) {
        const std::string text = trim(s.text);
        if (!text.empty()) segments.push_back({{"start", r3(s.start)}, {"end", r3(s.end)}, {"text", text}});
    }
    const json payload = {{"source", sourceRecord(source)}, {"duration", t.duration}, {"speakers", speakerSpans}, {"segments", segments}};
    const fs::path path = fs::u8path(transcript::timingsPathFor(destination.u8string()));
    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    out << payload.dump();
    out.close();
    if (out.fail()) throw std::runtime_error("Could not write the timings beside the transcript at " + path.u8string());
}

fs::path chunkCheckpointDir(const fs::path& source, const std::string& model, const std::string& language) {
    std::error_code ec;
    const auto size = fs::file_size(source, ec);
    const auto when = fs::last_write_time(source, ec).time_since_epoch().count();
    const std::string identity = source.u8string() + "|" + std::to_string(static_cast<unsigned long long>(size)) + "|" +
                                 std::to_string(static_cast<long long>(when)) + "|" + model + "|" + language;
    char name[20];
    std::snprintf(name, sizeof(name), "%016llx", static_cast<unsigned long long>(fnv64(identity)));
    return transcriptsDir() / ".partial" / name;
}

json transcribeMedia(const MediaToolsOptions& o, const json& a) {
    const auto str = [&a](const char* key) {
        return a.contains(key) && a[key].is_string() ? trim(a[key].get<std::string>()) : std::string();
    };
    const auto say = [&o](const std::string& line) {
        if (o.progress) o.progress(line);
    };
    pruneOlderThan(transcriptsDir() / ".partial", kMediaCacheDays, say);
    pruneOlderThan(transcriptsDir() / ".downloads", kMediaCacheDays, say);
    const std::string given = str("file_path");
    if (given.empty()) return {{"status", "error"}, {"error", "file_path names no recording."}};
    std::error_code ec;
    std::string sourceUrl;
    fs::path source;
    if (isMediaLink(given)) {
        const CommandCancelScope fetchStop([&o] { return o.cancelled && o.cancelled(); });
        try {
            const FetchedMedia fetched = fetchMediaLink(o, given);
            source = fetched.path;
            sourceUrl = fetched.url;
            say("Downloaded");
        } catch (const TranscribeStopped&) {
            return {{"status", "cancelled"}, {"message", "The download was stopped before it finished."}};
        } catch (const std::exception& e) {
            if (o.cancelled && o.cancelled()) {
                return {{"status", "cancelled"}, {"message", "The download was stopped before it finished."}};
            }
            return {{"status", "error"}, {"error", e.what()}};
        }
    } else {
        source = fs::absolute(expandUserPath(given), ec);
    }
    if (const std::string refused = transcriptAccess(o, source, false); !refused.empty()) {
        return {{"status", "error"}, {"error", refused}};
    }
    int speakers = 0;
    if (a.contains("speakers") && !a["speakers"].is_null()) {
        const json& n = a["speakers"];
        const double v = n.is_number() ? n.get<double>() : -1;
        if (!(v >= 0 && v <= 100 && v == std::floor(v))) {
            return {{"status", "error"},
                    {"error", "speakers must be 0 to detect it, or the number of people who speak (up to 100); got " +
                                  n.dump() + "."}};
        }
        speakers = static_cast<int>(v);
    }
    const std::string outputPath = str("output_path");
    if (!outputPath.empty()) {
        if (const std::string refused = transcriptAccess(o, transcriptDestination(source, outputPath), true); !refused.empty()) {
            return {{"status", "error"}, {"error", refused}};
        }
    }
    if (!fs::is_regular_file(source, ec)) {
        return {{"status", "error"},
                {"error", "No such file: " + source.u8string() + ". Give the full path to an audio or video file."}};
    }
    const MediaEndpoint ep = o.audioEndpoint ? o.audioEndpoint() : o.chatEndpoint();
    const std::string asked = str("model");
    const std::string model = asked.empty() ? std::string(asr::kDefaultModel) : asked;
    const std::string language = str("language");
    if (asr::isFlmModel(model)) {
        return {{"status", "error"},
                {"error", "Model '" + model + "' runs on the NPU, which returns no timestamps, so it can't make a "
                              "transcript with timings. Leave model empty to use " + asr::kDefaultModel + "."}};
    }
    if (model != asr::kDefaultModel) {
        try {
            const std::vector<std::string> speech = downloadedSpeechModels(ep);
            if (std::find(speech.begin(), speech.end(), model) == speech.end()) {
                std::string list;
                for (const std::string& m : speech) list += (list.empty() ? "" : ", ") + m;
                return {{"status", "error"},
                        {"error", "'" + model + "' is not a downloaded speech-to-text model. Leave model empty to use " +
                                      asr::kDefaultModel + (list.empty() ? "" : ", or use one of: " + list) + "."}};
            }
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    }
    if (const std::optional<json> cached = existingTranscript(source, outputPath)) return *cached;

    const CommandCancelScope stopScope([&o] { return o.cancelled && o.cancelled(); });
    std::optional<fs::path> saved;
    fs::path scratch;
    struct ScratchGone {
        fs::path& dir;
        ~ScratchGone() {
            if (dir.empty()) return;
            std::error_code e;
            fs::remove_all(dir, e);
        }
    } scratchGone{scratch};
    try {
        const std::string ffmpeg = ensureFfmpeg(o);
        scratch = privateScratchDir();
        const PercentFreePath input(source, scratch);
        const double seconds = probeDuration(ffmpeg, input.str());
        say("Decoding " + source.filename().u8string() + " (" + clockText(seconds) + ")");
        const fs::path wav = scratch / "audio.16k.wav";
        decodeToWav(ffmpeg, input.str(), wav, source.filename().u8string());
        if (o.cancelled && o.cancelled()) throw TranscribeStopped{};
        prepareSpeechModel(o, ep, model);
        say("Transcribing " + clockText(seconds) + " of audio with " + model + " — around " +
            clockText(seconds / kRealtimeFactor) + " to go");
        const fs::path chunks = chunkCheckpointDir(source, model, language);
        asr::TranscribeHooks hooks;
        hooks.checkpointDir = chunks.u8string();
        hooks.scratchDir = (scratch / "spans").u8string();
        hooks.post = [&](const std::string& path) {
            if (o.cancelled && o.cancelled()) throw TranscribeStopped{};
            return transcribeRequest(ep, path, model, language);
        };
        hooks.progress = [&](const std::string& line) {
            if (o.cancelled && o.cancelled()) throw TranscribeStopped{};
            say(line);
        };
        asr::Transcript t = asr::transcribeWav(wav.u8string(), model, hooks);
        if (t.duration <= 0) t.duration = seconds;

        const fs::path destination = transcriptDestination(source, outputPath);
        beforeChange(destination.u8string(), "transcribe");
        beforeChange(transcript::timingsPathFor(destination.u8string()), "transcribe");
        fs::create_directories(destination.parent_path(), ec);
        const std::string full = t.text();
        {
            std::ofstream out(destination, std::ios::binary | std::ios::trunc);
            out << full;
            out.close();
            if (out.fail()) throw std::runtime_error("Could not write the transcript to " + destination.u8string());
        }
        saved = destination;
        // Voice separation isn't in gaiacpp yet: one speaker when the user said so, else none.
        json spans = json::array();
        std::string voices;
        if (speakers == 1) {
            spans.push_back({{"start", 0.0}, {"end", std::round(seconds * 1000) / 1000}, {"speaker", "Speaker 1"}});
        } else {
            voices = "Speaker identification did not run, so this transcript has no speaker labels. Reason: gaiacpp "
                     "does not separate voices yet. Say this plainly in your reply rather than presenting the summary "
                     "as if speakers were identified.";
        }
        writeTimings(destination, t, spans, source);
        fs::remove_all(chunks, ec);

        json low = json::array();
        const auto found = t.lowConfidenceSpans();
        const size_t lowCount = found.size();
        const auto r = [](double v, double scale) { return std::round(v * scale) / scale; };
        for (size_t i = 0; i < found.size() && i < kMaxReportedSpans; ++i) {
            low.push_back({{"text", found[i].text}, {"context", found[i].context}, {"start", r(found[i].start, 100)},
                           {"end", r(found[i].end, 100)}, {"min_probability", r(found[i].minProbability, 1000)}});
        }
        json result = {{"status", "success"},
                       {"transcript_path", destination.u8string()},
                       {"audio_duration", clockText(seconds)},
                       {"language", t.language},
                       {"model", t.model},
                       {"segment_count", t.segments.size()},
                       {"character_count", charCount(full)},
                       {"preview", firstCharsOf(full, kPreviewChars)},
                       {"next_step", transcriptNextStep(destination, charCount(full))},
                       {"low_confidence_spans", low},
                       {"low_confidence_span_count", lowCount}};
        if (!sourceUrl.empty()) result["source_url"] = sourceUrl;
        if (!voices.empty()) result["speaker_identification"] = voices;
        if (const std::string w = speechWarning(full, seconds); !w.empty()) result["speech_warning"] = w;
        if (!t.unclearSpans.empty()) {
            json unclear = json::array();
            for (const auto& [from, to] : t.unclearSpans) unclear.push_back(clockText(from) + "-" + clockText(to));
            result["unclear_audio"] = unclear;
            result["unclear_audio_note"] =
                "The speech model kept repeating one line at these times even after a second try, so what was said "
                "there is missing. Tell the user which parts are missing; do not guess what was said.";
        }
        return result;
    } catch (const TranscribeStopped&) {
        return {{"status", "cancelled"},
                {"message", "Transcription was stopped before it finished. The finished parts are saved: call "
                            "transcribe_media again with the same file to continue from where it stopped."}};
    } catch (const std::exception& e) {
        if (o.cancelled && o.cancelled()) {
            return {{"status", "cancelled"},
                    {"message", "Transcription was stopped before it finished. The finished parts are saved: call "
                                "transcribe_media again with the same file to continue from where it stopped."}};
        }
        json failure = {{"status", "error"}, {"error", e.what()}};
        if (saved) {
            failure["transcript_path"] = saved->u8string();
            failure["note"] = "The transcript itself was saved and is complete; the failure happened after it was written.";
        }
        return failure;
    }
}

void registerTranscribeMediaTool(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo t;
    t.name = "transcribe_media";
    t.description =
        "Transcribe an audio or video file (any format ffmpeg decodes, any length), or a link to a video or podcast, "
        "and SAVE it to a text file. "
        "Returns a path and a 1200-character preview, never the transcript: next call refine_transcript on that path.";
    t.parameters = {
        {"file_path", ToolParamType::STRING, true,
         "Path to the audio or video file, or a public link to one video or podcast episode (YouTube and many other "
         "sites)."},
        {"language", ToolParamType::STRING, false,
         "ISO 639-1 code such as \"en\". Leave empty unless the user said what language the recording is in."},
        {"model", ToolParamType::STRING, false, "Lemonade transcription model. Empty uses the default."},
        {"output_path", ToolParamType::STRING, false, "Where to write the transcript. Empty writes to ~/.gaia/transcripts/<name>.txt"},
        {"speakers", ToolParamType::INTEGER, false,
         "How many people speak, if the user said. 1 for a lecture or solo video. 0 detects it."}};
    t.policy = ToolPolicy::ALLOW;
    t.atomic = true;
    t.onDemand = true;
    t.callback = [opts](const json& a) { return transcribeMedia(*opts, a); };
    registry.registerTool(std::move(t));
}

struct AnalysisStopped {};

json analyzeTranscript(const MediaToolsOptions& o, const json& a) {
    const auto str = [&a](const char* key) {
        return a.contains(key) && a[key].is_string() ? trim(a[key].get<std::string>()) : std::string();
    };
    const auto say = [&o](const std::string& line) {
        if (o.progress) o.progress(line);
    };
    const std::string asked = str("transcript_path");
    if (asked.empty()) return {{"status", "error"}, {"error", "transcript_path names no transcript."}};
    std::error_code ec;
    const fs::path source = fs::absolute(expandUserPath(asked), ec);
    const std::string out = str("output_path");
    const fs::path destination =
        out.empty() ? source.parent_path() / fs::u8path(transcript::recordingName(source.filename().u8string()) + ".analysis.md")
                    : fs::absolute(expandUserPath(out), ec);
    for (const auto& [path, write] : {std::pair<fs::path, bool>{source, false}, {destination, true}}) {
        if (const std::string refused = transcriptAccess(o, path, write); !refused.empty()) {
            return {{"status", "error"}, {"error", refused}};
        }
    }
    if (!fs::is_regular_file(source, ec)) return {{"status", "error"}, {"error", missingTranscript(source)}};
    std::vector<transcript::Segment> segments;
    try {
        segments = transcript::segmentsOf(transcript::readTimings(source.u8string()));
    } catch (const transcript::TranscriptError& e) {
        return {{"status", "error"},
                {"error", "The timings beside " + source.u8string() + " can't be read: " + e.what() +
                              ". Re-run transcribe_media on the original recording to regenerate them."}};
    }
    if (segments.empty()) {
        return {{"status", "error"},
                {"error", "No segment timings found next to " + source.u8string() + " (expected " +
                              fs::u8path(transcript::timingsPathFor(source.u8string())).filename().u8string() +
                              "), so times cannot be reported. Re-run transcribe_media on the original recording to "
                              "regenerate them."}};
    }
    const std::string request = str("request");
    if (request.empty()) return {{"status", "error"}, {"error", "Say what to find in the recording, in `request`."}};
    std::vector<std::string> fields;
    if (a.contains("fields") && !a["fields"].is_null()) {
        const json& given = a["fields"];
        if (given.is_array() && std::all_of(given.begin(), given.end(), [](const json& f) { return f.is_string(); })) {
            for (const json& f : given) fields.push_back(f.get<std::string>());
        } else {
            return {{"status", "error"}, {"error", "fields must be a list of names, such as [\"ingredients\", \"method\"]."}};
        }
    }
    // Topic changes need the embedder; with none set up, sections end at pauses and sentence ends, and the
    // result says so. One that is set up and fails ends the call: other cuts would discard saved progress.
    transcript::Embed embed;
    std::string noTopics;
    if (o.embed) {
        embed = [&o](const std::vector<std::string>& texts) {
            if (o.cancelled && o.cancelled()) throw AnalysisStopped{};
            return o.embed(texts);
        };
        try {
            embed({"a"});
        } catch (const EmbedderMissing& e) {
            noTopics = e.what();
            embed = {};
        } catch (const AnalysisStopped&) {
            return {{"status", "cancelled"}, {"message", "Stopped before any section was read."}};
        } catch (const std::exception& e) {
            if (o.cancelled && o.cancelled()) {
                return {{"status", "cancelled"}, {"message", "Stopped before any section was read."}};
            }
            return {{"status", "error"},
                    {"error", std::string("The embedding model failed, so the transcript can't be cut where topics "
                                          "change: ") + e.what() + ". Call analyze_transcript again once it is reachable."}};
        }
    } else {
        noTopics = "no embedding model is set up";
    }
    const auto complete = [&o](const std::string& prompt) {
        if (o.cancelled && o.cancelled()) throw AnalysisStopped{};
        const MediaToolsOptions::ModelReply r = o.askModel("", prompt, transcript::kAnalyzeMaxTokens);
        if (trim(r.text).empty() || r.cutOff) {
            throw transcript::UnreadableReply("reply cut off at " + std::to_string(transcript::kAnalyzeMaxTokens) + " tokens");
        }
        return r.text;
    };
    transcript::AnalysisHooks hooks;
    hooks.checkpoint = destination.u8string() + ".progress.json";
    hooks.beforeWindow = [&](size_t index, size_t total, const transcript::Window& w) {
        if (o.cancelled && o.cancelled()) throw AnalysisStopped{};
        say("Reading section " + std::to_string(index) + " of " + std::to_string(total) + " (" +
            transcript::formatTimestamp(w.start) + "-" + transcript::formatTimestamp(w.end) + ")");
    };
    say("Reading the recording");
    transcript::Analysis analysis;
    try {
        analysis = transcript::analyzeSegments(segments, request, fields, complete, hooks, embed);
    } catch (const AnalysisStopped&) {
        return {{"status", "cancelled"},
                {"message", "Stopped. Finished sections are saved; call analyze_transcript with the same arguments to "
                            "continue from where it stopped."}};
    } catch (const std::invalid_argument& e) {
        return {{"status", "error"}, {"error", e.what()}};
    } catch (const std::exception& e) {
        if (o.cancelled && o.cancelled()) {
            return {{"status", "cancelled"},
                    {"message", "Stopped. Finished sections are saved; call analyze_transcript with the same arguments "
                                "to continue from where it stopped."}};
        }
        return {{"status", "error"},
                {"error", "Could not finish analyzing " + source.u8string() + ": " + e.what() +
                              ". Finished sections are saved, so fix the cause and call analyze_transcript with the "
                              "same arguments to continue from where it stopped."}};
    }
    if (const std::string notKept = keepForUndo(destination, "analyze_transcript"); !notKept.empty()) {
        return {{"status", "error"}, {"error", notKept}};
    }
    fs::create_directories(destination.parent_path(), ec);
    {
        std::ofstream file(destination, std::ios::binary | std::ios::trunc);
        file << transcript::renderAnalysis(analysis, transcript::recordingName(source.filename().u8string()), source.u8string());
        file.close();
        if (file.fail()) return {{"status", "error"}, {"error", "Could not write " + destination.u8string()}};
    }
    fs::remove(fs::u8path(hooks.checkpoint), ec);
    const std::string where = destination.u8string();
    json result = {{"status", "success"},
                   {"analysis_path", where},
                   {"overview", analysis.overview},
                   {"item_count", analysis.items.size()},
                   {"sections", analysis.windows},
                   {"sections_reused", analysis.windowsReused},
                   {"approximate_timestamps", analysis.approximateTimestamps()},
                   {"next_step", "The full report is saved at " + where + ". Tell the user that path, the overview and that " +
                                     std::to_string(analysis.items.size()) +
                                     " items were found. To show the items, read that file: do not write them out "
                                     "from memory."}};
    if (!noTopics.empty()) result["sections_end_at_pauses"] = "Sections end at pauses and sentence ends, not topic changes: " + noTopics + ".";
    return result;
}

void registerAnalyzeTranscriptTool(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo t;
    t.name = "analyze_transcript";
    t.description =
        "Find EVERY matching item across a whole recording, with timestamps: every topic, recipe, question or "
        "chapter. Reads the whole transcript in sections and saves a Markdown report.";
    t.parameters = {
        {"transcript_path", ToolParamType::STRING, true, "The file from refine_transcript or transcribe_media."},
        {"request", ToolParamType::STRING, true,
         "What to find, in the language spoken in the recording, e.g. \"every recipe taught in the class\"."},
        {"fields", ToolParamType::ARRAY, false, "What to report per item, e.g. [\"ingredients\", \"method\"].",
         json{{"type", "array"}, {"items", {{"type", "string"}}}}},
        {"output_path", ToolParamType::STRING, false, "Where to write the report. Empty writes alongside as <name>.analysis.md"}};
    t.policy = ToolPolicy::ALLOW;
    t.atomic = true;
    t.onDemand = true;
    t.callback = [opts](const json& a) { return analyzeTranscript(*opts, a); };
    registry.registerTool(std::move(t));
}

void registerExportTranscriptTool(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo t;
    t.name = "export_transcript";
    t.description = "Write a transcript as subtitles or as text with timestamps.";
    t.parameters = {
        {"transcript_path", ToolParamType::STRING, true, "The file from refine_transcript or transcribe_media."},
        {"format", ToolParamType::STRING, false, "\"srt\" or \"vtt\" for subtitles, \"txt\" for timestamped text."},
        {"output_path", ToolParamType::STRING, false, "Where to write it. Empty writes alongside the transcript."}};
    t.policy = ToolPolicy::ALLOW;
    t.onDemand = true;
    t.callback = [opts](const json& a) { return exportTranscript(*opts, a); };
    registry.registerTool(std::move(t));
}

}  // namespace

std::string MediaTools::defaultAudioOutputDir() {
    const fs::path dir = gaiaConfigDirPath();
    return dir.empty() ? std::string() : (dir / "cache" / "audio" / "generations").u8string();
}

bool MediaTools::looksLikeWav(const std::string& head, std::uintmax_t size) {
    if (size < 44 || head.size() < 12) return false;
    const std::string riff = head.substr(0, 4);
    return (riff == "RIFF" || riff == "RF64") && head.substr(8, 4) == "WAVE";
}

std::string MediaTools::defaultImageOutputDir() {
    const fs::path dir = gaiaConfigDirPath();
    return dir.empty() ? std::string() : (dir / "cache" / "sd" / "images").u8string();
}

std::string MediaTools::base64Decode(const std::string& in) {
    static const std::string chars =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    // Unsigned: the accumulator keeps shifting old bits out the top, which is
    // undefined for a signed int once an image is more than a few characters.
    unsigned int val = 0;
    int bits = -8;
    for (unsigned char c : in) {
        if (c == '=' ) break;
        if (std::isspace(c)) continue;
        const size_t pos = chars.find(static_cast<char>(c));
        if (pos == std::string::npos) throw std::invalid_argument("invalid base64 character");
        val = (val << 6) + static_cast<unsigned int>(pos);
        bits += 6;
        if (bits >= 0) {
            out.push_back(static_cast<char>((val >> bits) & 0xFF));
            bits -= 8;
        }
    }
    return out;
}

ToolInfo MediaTools::screenshotTool(std::function<std::string(const std::string&)> checkPath) {
    ToolInfo t;
    t.name = "take_screenshot";
    t.description =
        "Capture the whole screen to a PNG file. Use analyze_image on the file to read it.";
    t.parameters = {{"output_path", ToolParamType::STRING, false,
                     "Where to save the .png (default: screenshot-<time>.png here)."}};
    t.policy = ToolPolicy::CONFIRM;
    t.callback = [checkPath](const json& a) -> json {
        std::string out = a.value("output_path", "");
        if (out.empty()) out = "screenshot-" + std::to_string(std::time(nullptr)) + ".png";
        if (checkPath) {
            const std::string why = checkPath(out);
            if (!why.empty()) return {{"status", "error"}, {"error", why}};
        }
        if (lowerExt(out) != ".png") return {{"status", "error"}, {"error", "output_path must end in .png"}};
        std::error_code absEc;
        const fs::path absPath = fs::absolute(fs::u8path(out), absEc);
        if (absEc) return {{"status", "error"}, {"error", "Can't resolve output_path " + out + ": " + absEc.message()}};
        const std::string abs = absPath.u8string();
        // The capture program is started through a shell, where these would end the quoted path.
#ifdef _WIN32
        const std::string unsafe = "\"`$%;&|<>";  // a ' is doubled for PowerShell below
#else
        const std::string unsafe = "'\"`$%;&|<>";
#endif
        for (const unsigned char c : abs) {
            if (c < 0x20 || c == 0x7F || unsafe.find(static_cast<char>(c)) != std::string::npos) {
                return {{"status", "error"},
                        {"error", "The full path of output_path (" + abs + ") holds a quote, a control character "
                                  "or one of ` $ % ; & | < >, which a screenshot path may not contain. Save to a "
                                  "path without them."}};
            }
        }
        if (const std::string notKept = keepForUndo(absPath, "take_screenshot"); !notKept.empty()) {
            return {{"status", "error"}, {"error", notKept}};
        }
        std::vector<std::string> attempts;
#ifdef _WIN32
        std::string ps = abs;
        for (size_t i = 0; (i = ps.find('\'', i)) != std::string::npos; i += 2) ps.insert(i, "'");
        // Windows' own PowerShell by full path: cmd.exe would run a powershell.bat in the working folder first.
        std::string powershell;
        try {
            powershell = systemProgramPath("WindowsPowerShell\\v1.0\\powershell.exe");
        } catch (const std::runtime_error& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
        if (powershell.find(' ') != std::string::npos) {
            return {{"status", "error"}, {"error", "Windows is installed in a folder with a space (" + powershell +
                                                       "), which the screenshot command can't start PowerShell from."}};
        }
        attempts.push_back(
            powershell + " -NoProfile -Command \"Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
            "$g=[System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size); $bmp.Save('" + ps + "')\"");
#elif defined(__APPLE__)
        attempts.push_back("screencapture -x '" + abs + "'");
#else
        attempts = {"grim '" + abs + "'", "gnome-screenshot -f '" + abs + "'", "scrot -o '" + abs + "'",
                    "import -window root '" + abs + "'"};
#endif
        std::string why;
        for (const auto& cmd : attempts) {
            const ProcessResult r = ProcessRunner::run(cmd, 30000);
            std::error_code ec;
            if (r.exitCode == 0 && fs::exists(absPath, ec) && fs::file_size(absPath, ec) > 0) {
                return {{"status", "success"}, {"path", out}, {"bytes", fs::file_size(absPath, ec)}};
            }
            if (r.exitCode != 127) why += (why.empty() ? "" : "; ") + cmd.substr(0, cmd.find(' ')) + ": " +
                                          r.stderr_output.substr(0, 160);
        }
        return {{"status", "error"},
                {"error", why.empty() ? "No screenshot tool is installed (grim, gnome-screenshot, scrot "
                                        "or ImageMagick), or there is no display."
                                      : "Screenshot failed: " + why}};
    };
    return t;
}

void MediaTools::registerAll(ToolRegistry& registry, MediaToolsOptions options) {
    auto opts = std::make_shared<MediaToolsOptions>(std::move(options));

    if (!opts->transcribeModel.empty()) {
        ToolInfo t;
        t.name = "transcribe_audio";
        t.description =
            "Transcribe a speech recording (wav, mp3, m4a, ogg, flac, webm) to text with Whisper.";
        t.parameters = {{"path", ToolParamType::STRING, true, "Audio file."},
                        {"language", ToolParamType::STRING, false, "ISO code, e.g. en (optional)."}};
        t.policy = ToolPolicy::ALLOW;
        t.callback = [opts](const json& a) -> json {
            const std::string path = a.value("path", "");
            if (opts->checkPath) {
                const std::string why = opts->checkPath(path);
                if (!why.empty()) return {{"status", "error"}, {"error", why}};
            }
            const std::string mime = audioMime(lowerExt(path));
            if (mime.empty()) {
                return {{"status", "error"},
                        {"error", "Not an audio file this tool reads (wav, mp3, m4a, ogg, flac, webm): " + path}};
            }
            std::error_code ec;
            const auto size = fs::file_size(fs::u8path(path), ec);
            if (ec) return {{"status", "error"}, {"error", "Can't read " + path + ": " + ec.message()}};
            if (size > kMaxAudioBytes) {
                return {{"status", "error"}, {"error", path + " is over 100 MB; split it first."}};
            }
            std::ifstream in(fs::u8path(path), std::ios::binary);
            if (!in.is_open()) return {{"status", "error"}, {"error", "Can't open " + path + " for reading."}};
            std::ostringstream data;
            data << in.rdbuf();
            std::vector<HttpMultipartPart> parts = {
                {"file", data.str(), fs::u8path(path).filename().u8string(), mime},
                {"model", opts->transcribeModel, "", ""},
                {"response_format", "json", "", ""}};
            if (!a.value("language", "").empty()) parts.push_back({"language", a.value("language", ""), "", ""});
            const MediaEndpoint ep = opts->audioEndpoint ? opts->audioEndpoint() : opts->chatEndpoint();
            try {
                HttpClient http = clientFor(ep, 600);
                const json r = parseBoundedJson(http.postMultipart("/audio/transcriptions", parts).body);
                return {{"status", "success"}, {"model", opts->transcribeModel},
                        {"text", r.value("text", "")}};
            } catch (const HttpError& e) {
                return {{"status", "error"},
                        {"error", "Transcription with " + opts->transcribeModel + " at " +
                                      redactUrlCredentials(ep.baseUrl) + " failed: " + serverMessage(e)}};
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", std::string("Transcription failed: ") + e.what()}};
            }
        };
        registry.registerTool(std::move(t));
    }

    if (opts->enableImageTools || !opts->imageModel.empty()) {
        auto readSavedSettings = [opts]() -> ImageSettings {
            if (opts->imageSettings) return opts->imageSettings();
            if (opts->enableImageTools) return MediaTools::loadImageSettingsFromConfig();
            return ImageSettings{};
        };

        ToolInfo listTool;
        listTool.name = "list_sd_models";
        listTool.description =
            "List downloaded image generation models (SD.cpp and TheNoise) available on Lemonade, "
            "along with the configured default image model.";
        listTool.policy = ToolPolicy::ALLOW;
        listTool.callback = [opts, readSavedSettings](const json&) -> json {
            ImageSettings saved;
            try {
                saved = readSavedSettings();
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", e.what()}};
            }
            const std::string defaultModel =
                !opts->imageModel.empty() ? opts->imageModel : (!saved.model.empty() ? saved.model : kDefaultImageModel);
            const MediaEndpoint ep = opts->chatEndpoint();
            try {
                HttpClient http = clientFor(ep, 30);
                const json catalog = parseBoundedJson(http.get("/models").body);
                if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) {
                    return {{"status", "error"},
                            {"error", "Lemonade at " + redactUrlCredentials(ep.baseUrl) +
                                          " returned an unexpected /models response."}};
                }
                const bool localOnlyNow = localOnly();
                json models = json::array();
                for (const auto& entry : catalog["data"]) {
                    if (!isImageCatalogEntry(entry)) continue;
                    if (entry.contains("downloaded") && !entry.value("downloaded", false)) continue;
                    if (localOnlyNow && !(entry.contains("recipe") && entry["recipe"].is_string() &&
                                          isLocalRecipe(entry["recipe"].get<std::string>()))) {
                        continue;
                    }
                    const std::string id = entry.value("id", "");
                    json item = {{"name", id}};
                    if (entry.contains("recipe") && entry["recipe"].is_string()) {
                        item["recipe"] = entry["recipe"];
                    }
                    if (entry.contains("image_defaults") && entry["image_defaults"].is_object()) {
                        item["image_defaults"] = entry["image_defaults"];
                    }
                    if (const auto it = legacySdModels().find(id); it != legacySdModels().end()) {
                        item["recommended_size"] = it->second.size;
                        item["recommended_steps"] = it->second.steps;
                    }
                    models.push_back(std::move(item));
                }
                return {{"status", "success"}, {"models", std::move(models)}, {"default_model", defaultModel}};
            } catch (const HttpError& e) {
                return {{"status", "error"}, {"error", formatImageHttpError("image models", ep, e, serverMessage(e))}};
            } catch (const std::exception& e) {
                return {{"status", "error"},
                        {"error", std::string("Could not list image models from Lemonade: ") + e.what()}};
            }
        };
        registry.registerTool(std::move(listTool));

        ToolInfo g;
        g.name = "generate_image";
        g.description =
            "Generate an image from a text description with a Lemonade image model and save it as a PNG file. "
            "Only for pictures; never for slides, presentations, documents or charts.";
        g.parameters = {
            {"prompt", ToolParamType::STRING, true, "Text description of the image to generate."},
            {"model", ToolParamType::STRING, false,
             "Exact image model ID from list_sd_models(). Omit to use the configured image model."},
            {"size", ToolParamType::STRING, false,
             "Optional WIDTHxHEIGHT (e.g. 512x512, 1024x1024); omit for model or configured default."},
            {"steps", ToolParamType::INTEGER, false,
             "Optional generation steps (1-100); omit for model or configured default."},
            {"cfg_scale", ToolParamType::NUMBER, false, "Optional guidance scale; omit for model default."},
            {"seed", ToolParamType::INTEGER, false, "Optional integer seed for reproducibility."},
            {"output_path", ToolParamType::STRING, false,
             "Optional .png path to save to; omit to save into GAIA's generated images folder for inline preview."},
        };
        g.policy = ToolPolicy::CONFIRM;
        // Each image is its own prompt and file, so one yes never stands for the next.
        g.allowAlways = false;
        // Saving into GAIA's own generated-images cache needs no approval; an explicit workspace path does.
        g.needsConfirm = [](const json& a) {
            return a.contains("output_path") && a["output_path"].is_string() &&
                   !trim(a["output_path"].get<std::string>()).empty();
        };
        g.callback = [opts, readSavedSettings](const json& a) -> json {
            const std::string prompt = trim(a.value("prompt", ""));
            if (prompt.empty()) {
                return {{"status", "error"}, {"error", "prompt must not be empty."}};
            }

            const std::string explicitOut =
                a.contains("output_path") && a["output_path"].is_string() ? trim(a["output_path"].get<std::string>())
                                                                          : std::string();
            fs::path explicitOutPath;
            if (!explicitOut.empty()) {
                if (explicitOut.find('\0') != std::string::npos) {
                    return {{"status", "error"}, {"error", "output_path contains a NUL byte."}};
                }
                if (opts->checkPath) {
                    const std::string why = opts->checkPath(explicitOut);
                    if (!why.empty()) return {{"status", "error"}, {"error", why}};
                }
                if (lowerExt(explicitOut) != ".png") {
                    return {{"status", "error"}, {"error", "output_path must end in .png"}};
                }
                std::error_code absEc;
                explicitOutPath = fs::absolute(fs::u8path(explicitOut), absEc);
                if (absEc) {
                    return {{"status", "error"},
                            {"error", "Can't resolve output_path " + explicitOut + ": " + absEc.message()}};
                }
            }

            ImageSettings saved;
            try {
                saved = readSavedSettings();
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", e.what()}};
            }

            const std::string requestedModel =
                a.contains("model") && a["model"].is_string() ? trim(a["model"].get<std::string>()) : std::string();
            const std::string configuredDefault =
                !opts->imageModel.empty() ? opts->imageModel : (!saved.model.empty() ? saved.model : kDefaultImageModel);
            const std::string model = !requestedModel.empty() ? requestedModel : configuredDefault;

            const bool useSavedParams =
                opts->imageModel.empty() && (requestedModel.empty() || requestedModel == configuredDefault);

            std::string size =
                a.contains("size") && a["size"].is_string() ? trim(a["size"].get<std::string>()) : std::string();
            if (size.empty() && useSavedParams) size = saved.size;

            std::optional<int> steps;
            if (a.contains("steps") && !a["steps"].is_null()) {
                if (!a["steps"].is_number_integer() || a["steps"].is_boolean()) {
                    return {{"status", "error"}, {"error", "steps must be an integer from 1 to 100."}};
                }
                const long long rawSteps = a["steps"].get<long long>();
                if (rawSteps < 1 || rawSteps > kImageMaxSteps) {
                    return {{"status", "error"},
                            {"error", "steps must be from 1 to " + std::to_string(kImageMaxSteps) + ", got " +
                                          std::to_string(rawSteps) + "."}};
                }
                steps = static_cast<int>(rawSteps);
            } else if (useSavedParams && saved.steps > 0) {
                steps = saved.steps;
            }

            std::optional<double> cfgScale;
            if (a.contains("cfg_scale") && !a["cfg_scale"].is_null()) {
                if (!a["cfg_scale"].is_number() || a["cfg_scale"].is_boolean()) {
                    return {{"status", "error"}, {"error", "cfg_scale must be a number."}};
                }
                cfgScale = a["cfg_scale"].get<double>();
            }

            std::optional<int64_t> seed;
            if (a.contains("seed") && !a["seed"].is_null()) {
                if (!a["seed"].is_number_integer() || a["seed"].is_boolean()) {
                    return {{"status", "error"}, {"error", "seed must be an integer."}};
                }
                seed = a["seed"].get<int64_t>();
            }

            const auto legacyIt = legacySdModels().find(model);
            const bool isLegacySd = legacyIt != legacySdModels().end();
            if (isLegacySd) {
                if (size.empty()) size = legacyIt->second.size;
                if (!steps.has_value()) steps = legacyIt->second.steps;
                if (!cfgScale.has_value()) cfgScale = legacyIt->second.cfgScale;
                if (!isValidLegacySdSize(size)) {
                    return {{"status", "error"},
                            {"error", "Invalid size '" + size + "' for " + model +
                                          ". Choose from: 512x512, 768x768, 1024x1024."}};
                }
            } else if (!size.empty() && !isValidImageSize(size)) {
                return {{"status", "error"}, {"error", "Invalid size '" + size + "'. Expected WIDTHxHEIGHT."}};
            }

            const MediaEndpoint ep = opts->chatEndpoint();
            // Local only: every catalog entry the model names must run on this PC, as Python's guard_inference checks.
            const std::string blocked = localOnlyRefusal(model, ep.baseUrl, [&ep](const std::string& m) {
                HttpClient http = clientFor(ep, 10);
                return recipesInCatalog(m, http.get("/models?show_all=true").body);
            });
            if (!blocked.empty()) return {{"status", "error"}, {"error", blocked}};

            fs::path outputDir;
            if (explicitOut.empty()) {
                const std::string dirStr =
                    opts->imageOutputDir ? opts->imageOutputDir() : MediaTools::defaultImageOutputDir();
                if (dirStr.empty()) {
                    return {{"status", "error"},
                            {"error",
                             "Cannot determine generated images folder. Set GAIA_HOME or pass an explicit output_path."}};
                }
                outputDir = fs::u8path(dirStr);
                std::error_code dirEc;
                fs::create_directories(outputDir, dirEc);
                if (dirEc) {
                    return {{"status", "error"},
                            {"error", "Cannot create generated images folder " + dirStr + ": " + dirEc.message()}};
                }
            }

            // For non-legacy models, verify download status up front so we never trigger an unintended download.
            if (!isLegacySd) {
                try {
                    HttpClient probe = clientFor(ep, 30);
                    const json catalog = parseBoundedJson(probe.get("/models").body);
                    bool found = false;
                    if (catalog.is_object() && catalog.contains("data") && catalog["data"].is_array()) {
                        for (const auto& entry : catalog["data"]) {
                            if (isImageCatalogEntry(entry) && entry.value("id", "") == model &&
                                (!entry.contains("downloaded") || entry.value("downloaded", false))) {
                                found = true;
                                break;
                            }
                        }
                    }
                    if (!found) {
                        if (!saved.model.empty() && model == saved.model) {
                            return {{"status", "error"},
                                    {"error", model +
                                                  ", the image model chosen in GAIA's image settings, is not downloaded "
                                                  "on this Lemonade. Choose another model in Settings > Image creation, "
                                                  "or download " +
                                                  model + " in Settings > Agent & model."}};
                        }
                        return {{"status", "error"},
                                {"error", "Image model '" + model +
                                              "' is not downloaded on this Lemonade. Call list_sd_models() to pick a "
                                              "downloaded model."}};
                    }
                } catch (const HttpError& e) {
                    return {{"status", "error"}, {"error", formatImageHttpError(model, ep, e, serverMessage(e))}};
                } catch (const std::exception& e) {
                    return {{"status", "error"},
                            {"error", "Could not verify image model '" + model + "' on Lemonade: " + e.what()}};
                }
            }

            json body = {
                {"model", model},
                {"prompt", prompt},
                {"n", 1},
                {"response_format", "b64_json"},
            };
            if (!size.empty()) body["size"] = size;
            if (steps.has_value()) body["steps"] = *steps;
            if (cfgScale.has_value()) body["cfg_scale"] = *cfgScale;
            if (seed.has_value()) body["seed"] = *seed;

            const auto start = std::chrono::steady_clock::now();
            try {
                HttpClient http = clientFor(ep, 900);
                const json r = parseBoundedJson(http.post("/images/generations", body.dump()).body);
                if (!r.is_object() || !r.contains("data") || !r["data"].is_array() || r["data"].empty() ||
                    !r["data"][0].is_object()) {
                    return {{"status", "error"}, {"error", "The server reply had no image data."}};
                }
                const std::string b64 = r["data"][0].value("b64_json", "");
                if (b64.empty()) {
                    return {{"status", "error"}, {"error", "The server returned no image data."}};
                }
                std::string png;
                try {
                    png = base64Decode(b64);
                } catch (const std::exception& e) {
                    return {{"status", "error"},
                            {"error", std::string("The server returned invalid base64 image data: ") + e.what()}};
                }
                if (png.empty()) {
                    return {{"status", "error"}, {"error", "The server returned empty image data."}};
                }

                fs::path targetPath;
                if (!explicitOut.empty()) {
                    targetPath = explicitOutPath;
                    std::error_code parentEc;
                    if (targetPath.has_parent_path()) fs::create_directories(targetPath.parent_path(), parentEc);
                } else {
                    const std::string safePrompt = sanitizeFilenameSegment(prompt, 40, "image");
                    const std::string safeModel = sanitizeFilenameSegment(model, 60, "model");
                    const std::string filename =
                        safePrompt + "_" + safeModel + "_" + timestampTag() + "_" + shortBytesHashHex(png) + ".png";
                    std::error_code canonEc;
                    const fs::path canonDir = fs::canonical(outputDir, canonEc);
                    const fs::path baseDir = canonEc ? fs::absolute(outputDir) : canonDir;
                    targetPath = fs::weakly_canonical(baseDir / filename, canonEc);
                    if (canonEc || targetPath.parent_path() != baseDir) {
                        return {{"status", "error"}, {"error", "Unsafe generated image output path."}};
                    }
                }

                if (const std::string notKept = keepForUndo(targetPath, "generate_image"); !notKept.empty()) {
                    return {{"status", "error"}, {"error", notKept}};
                }
                std::ofstream f(targetPath, std::ios::binary);
                if (!f) {
                    return {{"status", "error"}, {"error", "Can't write " + targetPath.u8string()}};
                }
                f.write(png.data(), static_cast<std::streamsize>(png.size()));
                f.close();
                std::error_code sizeEc;
                if (f.fail() || !fs::is_regular_file(targetPath, sizeEc) || fs::file_size(targetPath, sizeEc) != png.size()) {
                    fs::remove(targetPath, sizeEc);
                    return {{"status", "error"},
                            {"error", "Writing " + targetPath.u8string() +
                                          " failed (the disk may be full); no image was saved."}};
                }

                const double elapsed =
                    std::round(std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count() * 10.0) /
                    10.0;
                const std::string absStr = targetPath.u8string();
                json result = {
                    {"status", "success"},
                    {"image_path", absStr},
                    {"path", absStr},
                    {"file_path", absStr},
                    {"prompt", prompt},
                    {"model", model},
                    {"bytes", png.size()},
                    {"generation_time_s", elapsed},
                    {"display_message", "Saved " + absStr},
                };
                if (!size.empty()) result["size"] = size;
                if (steps.has_value()) result["steps"] = *steps;
                if (seed.has_value()) result["seed"] = *seed;
                return result;
            } catch (const HttpError& e) {
                return {{"status", "error"}, {"error", formatImageHttpError(model, ep, e, serverMessage(e))}};
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", std::string("Image generation failed: ") + e.what()}};
            }
        };
        registry.registerTool(std::move(g));
    }
    if (opts->enableAudioGeneration) registerAudioGenerationTools(registry, opts);
    if (opts->enableSpeech) registerSpeechTool(registry, opts);
    if (opts->enableDictation && opts->askModel) registerDictationTool(registry, opts);
    if (opts->enableTranscripts) {
        if (opts->chatEndpoint || opts->audioEndpoint) registerTranscribeMediaTool(registry, opts);
        if (opts->askModel) {
            registerRefineTranscriptTool(registry, opts);
            registerAnalyzeTranscriptTool(registry, opts);
        }
        registerExportTranscriptTool(registry, opts);
    }
}

} // namespace gaia
