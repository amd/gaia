// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/media_tools.h"
#include "gaia/document_index.h"
#include "gaia/file_changes.h"
#include "gaia/json_utils.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <climits>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <map>
#include <mutex>
#include <optional>
#include <random>
#include <regex>
#include <sstream>
#include <set>
#include <stdexcept>
#include <vector>

#include "gaia/http_client.h"
#include "gaia/local_only.h"
#include "gaia/process.h"
#include "gaia/security.h"
#include "gaia/types.h"
#include "path_utils.h"
#include "pdf_text.h"
#include "sha256.h"
#include "text_util.h"
#include "speech_audio.h"
#include "transcript_tools.h"
#include "gaia/secrets.h"
#include "stb_image.h"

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

std::string timestampTag(bool iso = false) {
    const std::time_t now = std::time(nullptr);
    std::tm tmBuf{};
#ifdef _WIN32
    localtime_s(&tmBuf, &now);
#else
    localtime_r(&now, &tmBuf);
#endif
    char buf[32];
    std::strftime(buf, sizeof(buf), iso ? "%Y-%m-%dT%H:%M:%S" : "%Y%m%d_%H%M%S", &tmBuf);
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
               ". Confirm the model is downloaded in Settings > Models > Model provider or choose another in Settings > Models > Image creation.";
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

// Normalize each Whisper window to the source clock. Silence is still elapsed audio.
json transcribeChunks(const MediaToolsOptions& opts, const MediaToolsOptions::AudioStream& stream,
                      const std::function<json(std::string, size_t)>& submit, const json& identity) {
    json segments = json::array();
    uint64_t samples = 0;
    size_t reused = 0, index = 0;
    for (;;) {
        if (opts.cancelled && opts.cancelled()) throw std::runtime_error("Transcription cancelled");
        const auto pcm = stream.read();
        if (pcm.empty()) break;
        if (pcm.size() % 2 || pcm.size() > kMaxAudioBytes) throw std::runtime_error("Invalid decoded audio chunk");
        const double offset = samples / 16000.0;
        samples += pcm.size() / 2;
        const double duration = samples / 16000.0 - offset;
        if (opts.cancelled && opts.cancelled()) throw std::runtime_error("Transcription cancelled");
        ++index;
        json reply;
        if (stream.checkpoint) reply = stream.checkpoint("resume_audio", identity);
        const bool cached = !reply.is_null();
        if (cached) {
            ++reused;
            if (index == 1) transcript::progress(opts, transcript::Stage::Decode, transcript::State::Done, "Audio ready");
            transcript::progress(opts, transcript::Stage::Transcribe, transcript::State::Running,
                                 "Reusing completed transcription, part " + std::to_string(index));
        } else {
            reply = submit(speech::wavHeader(static_cast<uint32_t>(pcm.size()), 16000) + pcm, index);
        }
        const auto& rows = reply.at("segments");
        if (!rows.is_array()) throw std::runtime_error("Whisper returned no segment timings");
        double previous = 0;
        json clean = json::array();
        for (const auto& row : rows) {
            const double start = row.at("start").get<double>(), end = row.at("end").get<double>();
            if (start < previous || end < start || start > duration || end > duration + 1 ||
                !row.at("text").is_string() ||
                (row.contains("speaker") && !row["speaker"].is_null() && !row["speaker"].is_string()))
                throw std::runtime_error("Whisper returned invalid chunk timings");
            previous = start;
            json part = {{"start", offset + start}, {"end", offset + (std::min)(duration, end)},
                         {"text", row.at("text")}};
            if (row.contains("speaker")) part["speaker"] = row.at("speaker");
            if (!cached && stream.checkpoint) {
                json local = {{"start", start}, {"end", end}, {"text", row.at("text")}};
                if (row.contains("speaker")) local["speaker"] = row.at("speaker");
                clean.push_back(std::move(local));
            }
            segments.push_back(std::move(part));
        }
        if (!cached && stream.checkpoint) stream.checkpoint("save_audio", {{"segments", std::move(clean)}});
    }
    return {{"segments", std::move(segments)}, {"duration", samples / 16000.0}, {"reused_chunks", reused}};
}

json mediaSettings(const fs::path& path) {
    std::error_code ec;
    if (path.empty() || !fs::is_regular_file(path, ec)) return json::object();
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
    return cfg;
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

// Lemonade's /audio/generations extension. Keep the recipe checks, WAV
// validation and optional exclusive copy in sync with audio_generation_tools.py.
json audioModels(const MediaEndpoint& ep) {
    const json catalog = parseBoundedJson(clientFor(ep, 30).get("/models").body);
    if (!catalog.contains("data") || !catalog["data"].is_array())
        throw std::runtime_error("Unexpected Lemonade /models response");
    json models = json::array();
    for (const auto& entry : catalog["data"]) {
        if (!entry.is_object() || !entry.value("downloaded", true) || entry.value("id", "").empty()) continue;
        const auto labels = entry.find("labels");
        if (labels == entry.end() || !labels->is_array() ||
            std::find(labels->begin(), labels->end(), "audio-generation") == labels->end()) continue;
        const std::string recipe = entry.value("recipe", "");
        if (localOnly() && !isLocalRecipe(recipe)) continue;
        models.push_back({{"name", entry["id"]}, {"recipe", recipe}, {"labels", *labels}});
    }
    return models;
}

// The HTTP reader can outlive a cancelled call. It owns the partial file
// until the last chunk callback returns. No partial file is ever advertised.
class MediaFile {
public:
    explicit MediaFile(const fs::path& path) : path_(path) {
        // The HTTP reader can run on a different thread from the tool.
        if (FileChangeScope::current()) digest_.emplace();
#ifdef _WIN32
        file_ = _wfopen(path.c_str(), L"wbx");
#else
        file_ = std::fopen(path.c_str(), "wbx");
#endif
        if (!file_) throw std::runtime_error("Could not create a new file at " + path.u8string());
    }
    MediaFile(const MediaFile&) = delete;
    MediaFile& operator=(const MediaFile&) = delete;
    ~MediaFile() {
        if (file_) std::fclose(file_);
        if (!complete_) {
            std::error_code ec;
            fs::remove(path_, ec);
        }
    }
    bool write(const char* data, size_t n) {
        if (header_.size() < 12) header_.append(data, std::min(n, 12 - header_.size()));
        if (std::fwrite(data, 1, n, file_) != n) {
            failed_ = true;
            return false;
        }
        if (digest_) digest_->update(data, n);
        size_ += n;
        return true;
    }
    void writeSpeech(const std::string& bytes) {
        if (!write(bytes.data(), bytes.size())) throw std::runtime_error("Cannot save speech");
    }
    void reserveSpeechHeader() {
        writeSpeech(std::string(44, '\0'));
        if (digest_) digest_->reset();  // Hash just the PCM. The final header is known only at the end.
    }
    void finishSpeech(const fs::path& path, int rate) {
        if (rate) {
            if (size_ < 44 || size_ - 44 > UINT32_MAX - 36 || std::fseek(file_, 0, SEEK_SET) != 0)
                throw std::runtime_error("Cannot finalize speech WAV");
            speechHeader_ = speech::wavHeader(static_cast<uint32_t>(size_ - 44), rate);
            if (std::fwrite(speechHeader_.data(), 1, speechHeader_.size(), file_) != speechHeader_.size())
                throw std::runtime_error("Cannot save speech WAV header");
            header_ = speechHeader_.substr(0, 12);
        }
        finish(path, rate == 0);
    }
    void commit() { complete_ = true; }
    // Only record final names after successful exclusive publication. A
    // failed batch, a .part file or a competing writer's file isn't ours.
    void record(json& result, const std::string& tool, const fs::path& published = {}) {
        auto* turn = FileChangeScope::current();
        if (!turn) return;
        try {
            const auto& target = published.empty() ? path_ : published;
            turn->notePublished(target.u8string(), tool, {size_, digest_.value().hex(), speechHeader_});
        } catch (const std::exception& e) {
            // Keep the completed output and notify both the caller and the
            // Undo UI, even if the history store itself is unavailable.
            const auto warning = "Undo may not cover the files saved by " + tool + ": " + e.what();
            result["undo_warning"] = warning;
            try {
                turn->noteUntracked(tool, warning);
            } catch (const std::exception& error) {
                result["undo_warning"] = warning + ". Could not save the warning: " + error.what();
            }
        }
    }
    void finishScript() {
        closeChecked();
        commit();
    }
    void closeChecked() {
        const int closed = std::fclose(file_);
        file_ = nullptr;
        if (closed != 0 || failed_) throw std::runtime_error("Could not write the media file");
    }
    // Link after validation and close. An existing file is never replaced,
    // and the destructor removes only our private staging name.
    void publishNew(const fs::path& target) const { fs::create_hard_link(path_, target); }
    void finish(const fs::path& publishTo = {}, bool mp3 = false) {
        closeChecked();
        if (!mp3 && (size_ < 44 || (header_.substr(0, 4) != "RIFF" && header_.substr(0, 4) != "RF64") ||
            header_.substr(8) != "WAVE")) throw std::runtime_error("Lemonade returned invalid WAV data");
        if (!publishTo.empty()) {
            publishNew(publishTo);
            return;
        }
        complete_ = true;
    }

private:
    fs::path path_;
    std::FILE* file_ = nullptr;
    std::string header_;
    std::optional<Sha256> digest_;
    std::string speechHeader_;
    size_t size_ = 0;
    bool failed_ = false;
    bool complete_ = false;
};

// These tools send a user's image. Both the endpoint and the selected
// model have to be local, and a lookup must not trigger a download.
json installedLocalImageModel(const MediaEndpoint& ep, const std::string& model) {
    if (!isLoopbackUrl(ep.baseUrl)) throw std::runtime_error("Use local Lemonade for image input");
    const auto catalog = parseBoundedJson(clientFor(ep, 30).get("/models?show_all=true").body);
    const auto& entries = catalog.at("data");
    if (!entries.is_array()) throw std::runtime_error("Unexpected Lemonade model list");
    const json* match = nullptr;
    for (const auto& entry : entries) {
        if (!entry.is_object() || entry.value("id", "") != model) continue;
        if (match) throw std::runtime_error("The model ID is ambiguous in Lemonade");
        match = &entry;
    }
    if (!match || !match->value("downloaded", false))
        throw std::runtime_error("Register and download the selected model in Lemonade first");
    const auto provider = match->find("cloud_provider");
    if (!isLocalRecipe(match->value("recipe", "")) ||
        (provider != match->end() && !provider->is_null() && *provider != ""))
        throw std::runtime_error("Choose a local model without a cloud provider");
    return *match;
}

bool hasModelLabel(const json& entry, const std::string& label) {
    const auto labels = entry.find("labels");
    return labels != entry.end() && labels->is_array() &&
           std::find(labels->begin(), labels->end(), label) != labels->end();
}

// A GLB 2.0 file has a little-endian header and a JSON chunk before
// any binary chunks. Reject truncated bodies and HTML error pages.
bool validGlb(const std::string& mesh) {
    if (mesh.size() < 24 || mesh.compare(0, 4, "glTF") != 0 || mesh.compare(16, 4, "JSON") != 0) return false;
    const auto word = [&](size_t offset) {
        const auto* p = reinterpret_cast<const uint8_t*>(mesh.data() + offset);
        return uint32_t(p[0]) | (uint32_t(p[1]) << 8) | (uint32_t(p[2]) << 16) | (uint32_t(p[3]) << 24);
    };
    if (word(4) != 2 || word(8) != mesh.size() || word(12) == 0) return false;
    for (size_t at = 12; at < mesh.size();) {
        if (mesh.size() - at < 8) return false;
        const size_t size = word(at);
        if (size % 4 || size > mesh.size() - at - 8) return false;
        at += 8 + size;
    }
    // Keep the metadata parse bounded independently of the binary mesh.
    constexpr size_t maxMetadata = 8 * 1024 * 1024;
    if (word(12) > maxMetadata) return false;
    try {
        const auto metadata = parseBoundedJson(mesh.substr(20, word(12)));
        return metadata.at("asset").at("version") == "2.0";
    } catch (const json::exception&) {
        return false;
    }
}

std::string checkedImagePath(const MediaToolsOptions& opts, const std::string& raw) {
    if (raw.empty() || raw.find('\0') != std::string::npos) throw std::runtime_error("A local image path is required");
    const auto path = fs::absolute(fs::u8path(paths::expandUser(raw))).u8string();
    const auto& check = opts.checkDocument ? opts.checkDocument : opts.checkPath;
    if (check) {
        const auto why = check(path);
        if (!why.empty()) throw std::runtime_error(why);
    }
    const auto refusal = credentialFileReason(path);
    if (!refusal.empty()) throw std::runtime_error(refusal);
    return path;
}

struct ImageHistory {
    std::mutex mutex;
    std::vector<json> records;

    void add(json record) {
        record["created_at"] = timestampTag(true);
        std::lock_guard<std::mutex> lock(mutex);
        records.push_back(std::move(record));
    }
};

// Check dimensions before allocating pixels. A signature alone accepts e.g.
// a truncated reply or a text file with a PNG header.
constexpr uint64_t kImageEditPixels = 32u * 1024 * 1024;
void validateImageBytes(const std::uint8_t* bytes, size_t size, bool png) {
    const auto type = detectImageMimeType(bytes, size);
    if (size < 12 || size > GAIA_MAX_IMAGE_BYTES || type != (png ? "image/png" : "image/jpeg"))
        throw std::runtime_error(png ? "Expected a PNG image within GAIA_MAX_IMAGE_BYTES" : "Expected a JPEG image");
    int w = 0, h = 0, channels = 0;
    const int length = static_cast<int>(size);
    if (!stbi_info_from_memory(bytes, length, &w, &h, &channels) || w <= 0 || h <= 0 ||
        uint64_t(w) * uint64_t(h) > kImageEditPixels)
        throw std::runtime_error("Invalid image header or dimensions above 32 megapixels");
    std::unique_ptr<stbi_uc, decltype(&stbi_image_free)> pixels(
        stbi_load_from_memory(bytes, length, &w, &h, &channels, 4), stbi_image_free);
    if (!pixels) throw std::runtime_error("Cannot decode the image");
}

json transformImage(const MediaToolsOptions& opts, const json& args, bool edit) {
    const auto model = trim(args.value("model", edit ? "Flux-2-Klein-4B" : "RealESRGAN-x4plus"));
    if (model.empty() || model.find('\0') != std::string::npos)
        throw std::runtime_error("An image model ID is required");
    const auto prompt = edit ? trim(args.at("prompt").get<std::string>()) : "";
    const auto size = edit ? trim(args.value("size", "")) : "";
    const auto n = edit ? args.value("n", json(1)) : json(1);
    if (edit && prompt.empty()) throw std::runtime_error("Image editing requires a prompt");
    if (!n.is_number_integer() || n < 1 || n > 10) throw std::runtime_error("n must be an integer from 1 to 10");
    static const std::regex dimensions(R"(^[1-9][0-9]{0,3}x[1-9][0-9]{0,3}$)");
    if (!size.empty()) {
        if (!std::regex_match(size, dimensions)) throw std::runtime_error("Expected size WIDTHxHEIGHT");
        const auto split = size.find('x');
        if (std::stoul(size.substr(0, split)) * std::stoul(size.substr(split + 1)) > kImageEditPixels)
            throw std::runtime_error("Requested size exceeds 32 megapixels");
    }
    const auto count = n.get<size_t>();
    const auto ensureActive = [&] {
        if (opts.cancelled && opts.cancelled()) throw std::runtime_error("Image request cancelled");
    };
    ensureActive();
    const auto path = checkedImagePath(opts, args.at("image_path").get<std::string>());
    const auto ext = lowerExt(path);
    const bool png = ext == ".png";
    if (!png && !(edit && (ext == ".jpg" || ext == ".jpeg")))
        throw std::runtime_error(edit ? "Choose a local PNG or JPEG file" : "Upscaling requires a PNG file");
    const auto source = Image::fromFile(path);
    validateImageBytes(source.bytes().data(), source.size(), png);
    const auto directory = opts.imageOutputDir ? opts.imageOutputDir() : MediaTools::defaultImageOutputDir();
    if (directory.empty()) throw std::runtime_error("Set GAIA_HOME to save edited images");
    const auto ep = opts.chatEndpoint();
    const auto entry = installedLocalImageModel(ep, model);
    const auto recipe = entry.value("recipe", "");
    if ((recipe != "sd-cpp" && recipe != "thenoise") ||
        (edit ? !isImageCatalogEntry(entry) : !hasModelLabel(entry, "upscaling")))
        throw std::runtime_error(edit ? "Choose a local image editing model" : "Choose a local upscaling model");
    ensureActive();
    const auto hold = opts.holdModel ? opts.holdModel(model) : nullptr;
    if (opts.holdModel && !hold) throw std::runtime_error("Cancelled while waiting for the image model");
    auto http = clientFor(ep, 900);
    if (opts.cancelled) {
        http.setCancelCheck([cancelled = opts.cancelled, hold] {
            (void)hold;  // A cancelled HTTP worker may outlive the calling thread.
            return cancelled();
        });
    }
    const HttpReplyLimits limits{900, 96u * 1024 * 1024};
    const auto response = [&] {
        if (!edit) {
            const auto body = json{{"image", base64Encode(source.bytes())}, {"model", model}}.dump();
            ensureActive();
            return http.postWithLimits("/images/upscale", body, limits);
        }
        const auto& bytes = source.bytes();
        std::vector<HttpMultipartPart> parts = {
            {"model", model, "", ""}, {"prompt", prompt, "", ""}, {"n", std::to_string(count), "", ""},
            {"response_format", "b64_json", "", ""},
            {"image", std::string(bytes.begin(), bytes.end()), png ? "image.png" : "image.jpg", source.mimeType()}};
        if (!size.empty()) parts.push_back({"size", size, "", ""});
        ensureActive();
        return http.postMultipartWithLimits("/images/edits", parts, limits);
    }();
    ensureActive();
    const auto reply = parseBoundedJson(response.body);
    const auto& data = reply.at("data");
    if (!data.is_array() || data.size() != count)
        throw std::runtime_error("Lemonade did not return the requested number of images");

    // Each file is exclusively created. Until every result is valid and
    // closed, the owners remove all outputs of this call on failure.
    fs::create_directories(fs::u8path(directory));
    const auto root = fs::canonical(fs::u8path(directory));
    std::vector<std::unique_ptr<MediaFile>> files;
    std::vector<std::string> outputs;
    const auto stem = std::string(edit ? "edited_" : "upscaled_") + timestampTag() + "_" +
                      std::to_string(std::random_device{}());
    for (const auto& item : data) {
        ensureActive();
        const auto image = MediaTools::base64Decode(item.at("b64_json").get_ref<const std::string&>());
        validateImageBytes(reinterpret_cast<const std::uint8_t*>(image.data()), image.size(), true);
        const auto target = root / (stem + "_" + std::to_string(outputs.size() + 1) + ".png");
        auto file = std::make_unique<MediaFile>(target);
        if (!file->write(image.data(), image.size())) throw std::runtime_error("Cannot save image");
        file->closeChecked();
        outputs.push_back(target.u8string());
        files.push_back(std::move(file));
    }
    json result = {{"status", "success"}, {"source_image", path}, {"image_path", outputs.front()},
                   {"image_paths", outputs}, {"count", count}, {"model", model},
                   {"display_message", "Saved " + outputs.front()}};
    if (edit) result["prompt"] = prompt;
    ensureActive();
    for (const auto& file : files) file->commit();
    for (const auto& file : files) file->record(result, edit ? "edit_image" : "upscale_image");
    return result;
}

void registerImageEdits(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts,
                        const std::shared_ptr<ImageHistory>& history) {
    for (bool edit : {true, false}) {
        ToolInfo tool;
        tool.name = edit ? "edit_image" : "upscale_image";
        tool.description = edit ? "Edit a local PNG or JPEG using Lemonade and save new PNG copies."
                                : "Upscale a local PNG with Lemonade and save a new PNG.";
        tool.parameters = {{"image_path", ToolParamType::STRING, true, "Local source image path."},
                           {"model", ToolParamType::STRING, false, edit ? "Installed model, default Flux-2-Klein-4B."
                                                                        : "Installed model, default RealESRGAN-x4plus."}};
        if (edit) {
            tool.parameters.push_back({"prompt", ToolParamType::STRING, true, "The requested changes."});
            tool.parameters.push_back({"size", ToolParamType::STRING, false, "Output WIDTHxHEIGHT."});
            tool.parameters.push_back({"n", ToolParamType::INTEGER, false, "Number of images, 1 to 10 (default 1)."});
        }
        tool.policy = ToolPolicy::CONFIRM;
        tool.allowAlways = false;
        tool.atomic = true;
        tool.callback = [opts, history, edit](const json& args) -> json {
            try {
                auto result = transformImage(*opts, args, edit);
                history->add(result);
                return result;
            } catch (const HttpError& error) {
                return {{"status", "error"}, {"error", "Local image request failed (HTTP " +
                        std::to_string(error.status()) + "). Check Lemonade and the selected model."}};
            } catch (const json::exception&) {
                return {{"status", "error"}, {"error", "Invalid image arguments, model catalog or image reply"}};
            } catch (const std::exception& error) {
                return {{"status", "error"}, {"error", std::string("Image request failed: ") + error.what()}};
            }
        };
        registry.registerTool(std::move(tool));
    }
}

json generateMesh(const MediaToolsOptions& opts, const json& args) {
    const auto raw = args.at("image_path").get<std::string>();
    const std::string model = trim(args.value("model", "TRELLIS-3D"));
    const std::string background = args.value("bg_removal", "threshold");
    const json resolution = args.value("resolution", json(512));
    const json seed = args.value("seed", json(42));
    if (model.empty()) throw std::runtime_error("A 3D model ID is required");
    if (!resolution.is_number_integer() || (resolution != 512 && resolution != 1024 && resolution != 1536))
        throw std::runtime_error("3D resolution must be 512, 1024 or 1536");
    if (!seed.is_number_integer()) throw std::runtime_error("3D seed must be an integer");
    if (background != "threshold" && background != "rembg" && background != "none")
        throw std::runtime_error("3D background removal must be threshold, rembg or none");
    const auto path = checkedImagePath(opts, raw);
    const auto source = Image::fromFile(path);
    if (source.size() < 12) throw std::runtime_error("The image is incomplete");
    const auto directory = opts.imageOutputDir ? opts.imageOutputDir() : MediaTools::defaultImageOutputDir();
    if (directory.empty()) throw std::runtime_error("Set GAIA_HOME to save generated models");
    const auto ensureActive = [&] {
        if (opts.cancelled && opts.cancelled()) throw std::runtime_error("3D generation cancelled");
    };
    ensureActive();
    const MediaEndpoint ep = opts.chatEndpoint();
    const auto entry = installedLocalImageModel(ep, model);
    if (entry.value("recipe", "") != "trellis" && !hasModelLabel(entry, "3d"))
        throw std::runtime_error("Choose a local TRELLIS 3D model in Lemonade");
    const auto hold = opts.holdModel ? opts.holdModel(model) : nullptr;
    if (opts.holdModel && !hold) throw std::runtime_error("Cancelled while waiting for the 3D model");
    const json body = {{"model", model}, {"image", base64Encode(source.bytes())},
                       {"resolution", resolution}, {"seed", seed}, {"bg_removal", background}};
    auto http = clientFor(ep, 1800);
    // The HTTP worker keeps the client (and its cancel check) alive when
    // cancelling a blocked read. Reserve the model until that worker exits.
    if (opts.cancelled) {
        http.setCancelCheck([cancelled = opts.cancelled, hold] {
            (void)hold;
            return cancelled();
        });
    }
    const HttpReplyLimits limits{1800, 256u * 1024 * 1024};
    const auto payload = body.dump();
    ensureActive();
    const auto reply = http.postWithLimits("/3d/generations", payload, limits, {}, 1800, 10);
    ensureActive();
    if (!validGlb(reply.body)) throw std::runtime_error("Lemonade returned an invalid GLB model");

    fs::create_directories(fs::u8path(directory));
    const auto root = fs::canonical(fs::u8path(directory));
    const auto target = root / ("mesh_" + timestampTag() + "_" + std::to_string(std::random_device{}()) + ".glb");
    auto staging = target;
    staging += ".part";
    MediaFile file(staging);
    if (!file.write(reply.body.data(), reply.body.size())) throw std::runtime_error("Cannot save the GLB file");
    file.closeChecked();
    ensureActive();
    file.publishNew(target);
    json result = {{"status", "success"}, {"model_path", target.u8string()}, {"model", model},
                   {"format", "glb"}, {"bytes", reply.body.size()}};
    file.record(result, "generate_3d_model", target);
    return result;
}

void registerMesh(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo tool;
    tool.name = "generate_3d_model";
    tool.description = "Create a GLB 3D model from a local image using installed TRELLIS. "
                       "Saves to GAIA's generated images folder.";
    tool.parameters = {{"image_path", ToolParamType::STRING, true, "Path of a readable local image."},
                       {"model", ToolParamType::STRING, false, "Installed local model ID. Defaults to TRELLIS-3D."},
                       {"resolution", ToolParamType::INTEGER, false, "512 (default), 1024 or 1536."},
                       {"seed", ToolParamType::INTEGER, false, "Random seed. Defaults to 42."},
                       {"bg_removal", ToolParamType::STRING, false, "threshold (default), rembg or none."}};
    tool.policy = ToolPolicy::CONFIRM;
    tool.allowAlways = false;
    tool.atomic = true;
    tool.callback = [opts](const json& args) -> json {
        try {
            return generateMesh(*opts, args);
        } catch (const HttpError& e) {
            return {{"status", "error"}, {"error", "Local 3D request failed (HTTP " + std::to_string(e.status()) +
                (e.status() == 401 || e.status() == 403 ? "). Check LEMONADE_API_KEY." : "). Check Lemonade.")}};
        } catch (const json::exception&) {
            return {{"status", "error"}, {"error", "Invalid 3D arguments or Lemonade model catalog"}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", std::string("3D generation failed: ") + e.what()}};
        }
    };
    registry.registerTool(std::move(tool));
}

fs::path audioTarget(const MediaToolsOptions& opts, const json& args, const std::string& name) {
    if (!args.contains("save_to") || args["save_to"].is_null()) return {};
    const auto raw = trim(args.at("save_to").get<std::string>());
    auto target = fs::u8path(paths::expandUser(raw));
    if (raw.find('\0') != std::string::npos || !target.is_absolute())
        throw std::runtime_error("save_to must be an absolute folder or a new .wav path");
    if (lowerExt(target.u8string()) != lowerExt(name)) target /= name;
    if (opts.checkPath) {
        const std::string why = opts.checkPath(target.u8string());
        if (!why.empty()) throw std::runtime_error(why);
    }
    if (!fs::is_directory(target.parent_path())) throw std::runtime_error("The save_to folder does not exist");
    if (fs::exists(fs::symlink_status(target))) throw std::runtime_error("save_to already exists. Choose a new name");
    return target;
}

void copyAudio(const MediaToolsOptions& opts, const json& args, const std::string& name,
               const fs::path& path, json& result, const std::string& tool) {
    if (args.contains("save_to") && !args["save_to"].is_null()) {
        try {
            // Recheck after inference. Another process may have changed the folder.
            const auto checked = audioTarget(opts, args, name);
            std::ifstream input(path, std::ios::binary);
            MediaFile copy(checked);
            char buffer[32768];
            while (input.read(buffer, sizeof(buffer)) || input.gcount()) {
                if (!copy.write(buffer, input.gcount())) throw std::runtime_error("Failed to copy the audio");
            }
            if (!input.eof() || input.bad()) throw std::runtime_error("Could not read generated audio");
            copy.finish({}, lowerExt(name) == ".mp3");
            result["saved_to"] = checked.u8string();
            copy.record(result, tool);
        } catch (const std::exception& e) {
            result["copy_not_saved"] = std::string(e.what()) + ". Original saved at " + path.u8string();
        }
    }
}

json generateAudio(const MediaToolsOptions& opts, const json& args, bool music) {
    const auto prompt = trim(args.value("prompt", ""));
    if (prompt.empty()) throw std::runtime_error("A nonempty prompt is required");
    const auto model = args.value("model", music ? "ACE-Step-Music" : "ThinkSound-SFX");
    json body = {{"model", model}, {"prompt", prompt}, {"response_format", "wav"}};
    for (const char* key : {"lyrics", "vocal_language", "duration", "steps", "cfg", "seed"}) {
        if (args.contains(key) && !args[key].is_null()) body[key] = args[key];
    }
    if (body.contains("duration") && (!body["duration"].is_number() || body["duration"] <= 0))
        throw std::runtime_error("Duration must be positive");
    if (body.contains("steps") && (!body["steps"].is_number_integer() || body["steps"] <= 0))
        throw std::runtime_error("Steps must be a positive integer");
    if (body.contains("seed") && !body["seed"].is_number_integer()) throw std::runtime_error("Seed must be an integer");
    if (!music && (body.contains("lyrics") || body.contains("vocal_language")))
        throw std::runtime_error("Only music accepts vocals");
    const MediaEndpoint ep = opts.chatEndpoint();
    const std::string blocked = localOnlyRefusal(model, ep.baseUrl, [&ep](const std::string& id) {
        return recipesInCatalog(id, clientFor(ep, 10).get("/models?show_all=true").body);
    });
    if (!blocked.empty()) throw std::runtime_error(blocked);
    const json models = audioModels(ep);
    auto found = std::find_if(models.begin(), models.end(), [&](const json& m) { return m.at("name") == model; });
    if (found == models.end()) throw std::runtime_error("No downloaded audio generator named " + model +
                                                       ". Call list_audio_generation_models.");
    const std::string recipe = found->at("recipe");
    if (music && recipe != "acestep") throw std::runtime_error("Music requires an ACE-Step model");
    if (!music && recipe != "thinksound" && recipe != "openmoss")
        throw std::runtime_error("Sound effects require ThinkSound or OpenMOSS");
    if (body.contains("cfg") && (recipe != "thinksound" || !body["cfg"].is_number()))
        throw std::runtime_error("Only ThinkSound accepts numeric cfg");

    const auto dir = paths::configDir();
    if (dir.empty()) throw std::runtime_error("Set GAIA_HOME to save generated audio");
    const auto cache = dir / "cache" / "audio" / "generations";
    const std::string kind = music ? "music" : "sfx";
    const std::string name = kind + "_" + timestampTag() + "_" + std::to_string(std::random_device{}()) + ".wav";
    const auto target = audioTarget(opts, args, name);
    makePrivateDir(cache.u8string());
    const auto path = fs::canonical(cache) / name;
    const std::string tool = music ? "generate_music" : "generate_sound_effect";
    json result = {{"status", "success"}, {"audio_path", path.u8string()}, {"model", model},
                   {"type", kind}, {"format", "wav"}, {"duration_requested", body.contains("duration") ? body["duration"] : json(nullptr)}};
    {
        auto hold = opts.holdModel ? opts.holdModel(model) : nullptr;
        if (opts.holdModel && !hold) throw std::runtime_error("Cancelled while waiting for the audio model");
        auto http = clientFor(ep, 1800);
        http.setCancelCheck(opts.cancelled);
        auto wav = std::make_shared<MediaFile>(cache / (name + ".part"));
        auto reply = http.postStreaming("/audio/generations", body.dump(),
            [wav, hold](const char* data, size_t len) {
                (void)hold;  // Keep the model reserved until the last chunk, even on cancellation.
                return wav->write(data, len);
            });
        if (detail::lowerAscii(reply.header("Content-Type")).find("json") != std::string::npos)
            throw std::runtime_error("Lemonade returned JSON instead of WAV audio");
        wav->finish(path);
        wav->record(result, tool, path);
    }
    if (!target.empty()) copyAudio(opts, args, name, path, result, tool);
    return result;
}

constexpr const char* kSpeechModel = "kokoro-v1";

void requireSpeechModel(const MediaEndpoint& ep, const std::string& model = kSpeechModel) {
    const bool transcription = model != kSpeechModel;
    if (!isLoopbackUrl(ep.baseUrl)) throw std::runtime_error("Speech requires a local Lemonade server");
    const json catalog = parseBoundedJson(clientFor(ep, 30).get("/models?show_all=true").body);
    for (const auto& entry : catalog.at("data")) {
        if (!entry.is_object() || entry.value("id", "") != model) continue;
        const auto labels = entry.find("labels");
        if (labels == entry.end() || !labels->is_array() ||
            std::find(labels->begin(), labels->end(), transcription ? "transcription" : "tts") == labels->end() ||
            !isLocalRecipe(entry.value("recipe", transcription ? "" : "kokoro")))
            throw std::runtime_error(model + " is not a local speech model");
        if (entry.value("downloaded", false)) return;
    }
    throw std::runtime_error("Download " + model + " in Settings before " +
                             (transcription ? "transcribing audio" : "recording speech"));
}

#if defined(_WIN32) || defined(__linux__)
double pcmSeconds(const std::string& type, const std::string& bytes, int& rate) {
    static const std::regex rateField(R"((?:^|;)\s*rate=([0-9]{1,6})\s*(?:;|$))");
    std::smatch match;
    if (trim(type.substr(0, type.find(';'))) != "audio/l16" || !std::regex_search(type, match, rateField) ||
        bytes.empty() || bytes.size() % 2 != 0)
        throw std::runtime_error("Expected complete 16-bit PCM speech with a sample rate");
    const int hz = std::stoi(match[1].str());
    if (!hz || (rate && rate != hz)) throw std::runtime_error("Invalid or changing speech sample rate");
    rate = hz;
    return static_cast<double>(bytes.size()) / (2 * hz);
}

json recordSpeech(const MediaToolsOptions& opts, const json& args, const std::string& prefix = "speech") {
    const auto pieces = speech::split(trim(args.at("text").get<std::string>()));
    if (pieces.empty()) throw std::runtime_error("Text to speak must not be empty");
    const auto cfg = mediaSettings(paths::configFile());
    auto voice = args.value("voice", "");
    if (voice.empty() && cfg.contains("read_aloud_voice") && !cfg["read_aloud_voice"].is_null())
        voice = cfg.at("read_aloud_voice").get<std::string>();
    if (voice.empty()) voice = "af_bella";
    // gaia.audio.lemonade_tts.KOKORO_VOICES
    static const std::vector<std::string> voices = {
        "af_alloy", "af_aoede", "af_bella", "af_jessica", "af_kore", "af_nicole", "af_nova", "af_river",
        "af_sarah", "af_sky", "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam", "am_michael",
        "am_onyx", "am_puck", "bf_alice", "bf_emma", "bf_isabella", "bf_lily", "bm_daniel", "bm_fable",
        "bm_george", "bm_lewis"};
    if (std::find(voices.begin(), voices.end(), voice) == voices.end())
        throw std::runtime_error("Unknown Kokoro voice. Omit voice to use the saved voice");
    if (args.contains("speed") && !args["speed"].is_null() && !args["speed"].is_number())
        throw std::runtime_error("Speech speed must be a number");
    const double speed = args.contains("speed") && !args["speed"].is_null()
        ? args.at("speed").get<double>() : cfg.value("read_aloud_speed", 100.0) / 100;
    if (!(speed >= 0.5 && speed <= 2.0)) throw std::runtime_error("Speech speed must be between 0.5 and 2");

    const auto output = trim(args.value("output_path", ""));
    const std::string defaultExt = prefix == "speech" ? ".wav" : "." + args.value("audio_format", "mp3");
    const auto ext = output.empty() ? defaultExt : lowerExt(output);
    if (ext != ".wav" && ext != ".mp3") throw std::runtime_error("Use a new .wav or .mp3 file");
    const bool mp3 = ext == ".mp3";
    const auto name = prefix + "_" + timestampTag() + "_" + std::to_string(std::random_device{}()) + ext;
    json copy = json::object();
    if (!output.empty()) {
        copy["save_to"] = output;
        audioTarget(opts, copy, name);
    }
    const auto dir = paths::configDir();
    if (dir.empty()) throw std::runtime_error("Set GAIA_HOME to save speech");
    const auto cache = dir / "cache" / "audio" / "generations";
    const auto path = cache / name;
    const auto ep = opts.chatEndpoint();
    requireSpeechModel(ep);
    auto hold = opts.holdModel ? opts.holdModel(kSpeechModel) : nullptr;
    if (opts.holdModel && !hold) throw std::runtime_error("Cancelled while waiting for the speech model");
    fs::create_directories(cache);
    MediaFile file(cache / (name + ".part"));
    if (!mp3) file.reserveSpeechHeader();
    int shape = 0;
    double duration = 0;
    auto http = clientFor(ep, 120);
    http.setCancelCheck(opts.cancelled);
    size_t index = 0;
    for (const auto& piece : pieces) {
        if (opts.speechProgress)
            opts.speechProgress("Recording audio: part " + std::to_string(++index) + " of " + std::to_string(pieces.size()));
        if (opts.cancelled && opts.cancelled()) throw std::runtime_error("Speech cancelled");
        const json body = {{"model", kSpeechModel}, {"input", piece}, {"voice", voice},
                           {"speed", speed}, {"response_format", mp3 ? "mp3" : "pcm"}};
        auto data = std::make_shared<std::string>();
        auto tooLarge = std::make_shared<bool>(false);
        const auto reply = http.postStreaming("/audio/speech", body.dump(),
            [data, hold, tooLarge](const char* p, size_t n) {
                (void)hold;
                if (n > kMaxAudioBytes - data->size()) {
                    *tooLarge = true;
                    return false;
                }
                data->append(p, n);
                return true;
            });
        if (opts.cancelled && opts.cancelled()) throw std::runtime_error("Speech cancelled");
        if (*tooLarge || reply.truncated) throw std::runtime_error("Speech response too large");
        const auto type = detail::lowerAscii(reply.header("Content-Type"));
        if (mp3 && trim(type.substr(0, type.find(';'))) != "audio/mpeg")
            throw std::runtime_error("Expected MPEG speech");
        const double seconds = mp3 ? speech::mp3Frames(*data, shape) : pcmSeconds(type, *data, shape);
        std::istringstream words(piece);
        size_t count = 0;
        for (std::string word; words >> word;) ++count;
        if (count >= 10 && seconds < count / (12.0 * speed))
            throw std::runtime_error("Speech was cut short");
        file.writeSpeech(*data);
        duration += seconds;
    }
    file.finishSpeech(path, mp3 ? 0 : shape);
    json result = {{"status", "success"}, {"audio_path", path.u8string()}, {"voice", voice},
                   {"duration_seconds", std::round(duration * 100) / 100}, {"format", ext.substr(1)},
                   {"model", kSpeechModel}, {"chunks", pieces.size()}};
    const std::string tool = prefix == "speech" ? "text_to_speech" : "dictate_document";
    file.record(result, tool, path);
    copyAudio(opts, copy, name, path, result, tool);
    if (result.contains("copy_not_saved")) {
        result["status"] = "error";
        result["error"] = result["copy_not_saved"];
        result["kept_at"] = path.u8string();
    }
    result["output_path"] = result["file_path"] = result.value("saved_to", path.u8string());
    return result;
}

// The same three reading modes as gaia.audio.dictation. Page selection
// precedes both the size limit and the optional model call.
std::string documentPassage(const fs::path& source, const std::string& pages, json& result) {
    int first = 0, last = INT_MAX;
    if (!pages.empty()) {
        static const std::regex range(R"(([1-9][0-9]{0,7})(?:\s*-\s*([1-9][0-9]{0,7}))?)");
        std::smatch m;
        if (lowerExt(source.u8string()) != ".pdf" || !std::regex_match(pages, m, range))
            throw std::runtime_error("Use a PDF page number or range such as 2-4");
        first = std::stoi(m[1].str());
        last = m[2].matched ? std::stoi(m[2].str()) : first;
        if (last < first) throw std::runtime_error("Page range is reversed");
    }
    std::string text;
    size_t chars = 0;
    int from = 0, to = 0;
    std::vector<int> damaged, partlyRead;
    const auto read =
        DocumentIndex::extractPages(source.u8string(), nullptr, /*docxBodyOnly=*/true, &damaged, &partlyRead);
    for (auto* list : {&damaged, &partlyRead}) {
        list->erase(std::remove_if(list->begin(), list->end(), [&](int p) { return p < first || p > last; }),
                    list->end());
    }
    for (const auto& [page, body] : read) {
        if (page < first || page > last || trim(body).empty()) continue;
        if (!text.empty()) text += "\n\n";
        for (unsigned char c : body) {
            if ((c & 0xc0) != 0x80 && ++chars > 120000)
                throw std::runtime_error("Dictation exceeds 120000 characters. Select fewer pages or a shorter file");
        }
        text += body;
        if (page && lowerExt(source.u8string()) == ".pdf") {
            if (!from) from = page;
            to = page;
        }
    }
    if (text.empty() && !damaged.empty())
        throw std::runtime_error("Nothing to read aloud: " + detail::damagedPagesText(damaged));
    if (text.empty()) throw std::runtime_error("No text in the selected document or pages");
    if (!damaged.empty()) result["pages_left_out"] = "Not in the recording: " + detail::damagedPagesText(damaged);
    if (!partlyRead.empty()) {
        result["pages_partly_read"] = "Not fully in the recording: " + detail::damagedPagesText({}, partlyRead);
    }
    if (from) result["pages"] = std::to_string(from) + "-" + std::to_string(to);
    return text;
}

std::string listeningReason(const std::string& text) {
    static const std::regex markers(
        R"(https?://|www\.|[a-z0-9]@[a-z0-9]|\b(?:fig(?:ure)?|chart|table)\.?\s{0,4}[0-9]|\[\^?[0-9]{1,3}\]|\b[A-Z]{1,20}-[0-9]{3})",
        std::regex::icase);
    if (std::regex_search(text, markers)) return "links, notes, figures or reference codes";
    std::istringstream lines(text);
    int rows = 0;
    for (std::string line; std::getline(lines, line);) {
        if ((std::count(line.begin(), line.end(), '|') >= 2 || line.find('\t') != std::string::npos ||
             line.find("    ", line.find_first_not_of(' ')) != std::string::npos) && ++rows >= 2)
            return "tables";
    }
    return "";
}

std::set<std::string> documentFigures(const std::string& text) {
    static const std::regex number(R"(\b[0-9]{1,18}(?:\.[0-9]{1,8})?\b)");
    std::set<std::string> figures;
    for (std::sregex_iterator i(text.begin(), text.end(), number), end; i != end; ++i)
        figures.insert(i->str());
    return figures;
}

json dictateDocument(const MediaToolsOptions& opts, const json& args) {
    const auto raw = trim(args.at("file_path").get<std::string>());
    if (raw.empty() || raw.find('\0') != std::string::npos) throw std::runtime_error("Invalid document path");
    const auto source = fs::absolute(fs::u8path(paths::expandUser(raw))).lexically_normal();
    const auto check = opts.checkDocument ? opts.checkDocument : opts.checkPath;
    if (check) {
        const auto why = check(source.u8string());
        if (!why.empty()) throw std::runtime_error(why);
    }
    const auto form = args.value("form", "auto");
    if (form != "auto" && form != "listening" && form != "as_written")
        throw std::runtime_error("Use auto, listening or as_written");
    const auto format = args.value("audio_format", "mp3");
    if (format != "wav" && format != "mp3") throw std::runtime_error("Use wav or mp3");
    const auto output = trim(args.value("output_path", ""));
    fs::path destination;
    if (!output.empty()) {
        if (output.find('\0') != std::string::npos) throw std::runtime_error("Invalid destination");
        destination = fs::absolute(fs::u8path(paths::expandUser(output))).lexically_normal();
        if (fs::is_directory(destination) || !destination.has_extension())
            destination /= source.stem().u8string() + "." + format;
        const auto ext = lowerExt(destination.u8string());
        if (ext != ".wav" && ext != ".mp3") throw std::runtime_error("Use a WAV or MP3 destination");
        audioTarget(opts, {{"save_to", destination.u8string()}}, destination.filename().u8string());
    }
    json result = {{"document", source.filename().u8string()}};
    if (opts.speechProgress) opts.speechProgress("Reading the document");
    auto text = documentPassage(source, trim(args.value("pages", "")), result);
    const std::string reason = form == "auto" ? listeningReason(text) : "";
    const bool listening = form == "listening" || !reason.empty();
    result["form"] = listening ? "listening" : "as_written";
    result["form_reason"] = !reason.empty() ? "Rewritten for listening because of " + reason :
        (listening ? "Listening script requested" : "Read as written");
    fs::path userScript;
    if (listening) {
        if (!opts.rewriteForListening) throw std::runtime_error("Listening mode needs a chat model");
        if (!destination.empty()) {
            userScript = destination;
            userScript.replace_extension(".script.md");
            audioTarget(opts, {{"save_to", userScript.u8string()}}, userScript.filename().u8string());
        }
        requireSpeechModel(opts.chatEndpoint());
        std::string script;
        const auto passages = speech::split(text);
        size_t index = 0;
        for (const auto& part : passages) {
            if (opts.speechProgress)
                opts.speechProgress("Writing the listening script: part " + std::to_string(++index) +
                                    " of " + std::to_string(passages.size()));
            if (opts.cancelled && opts.cancelled()) throw std::runtime_error("Dictation cancelled");
            const std::string reply = trim(opts.rewriteForListening(part));
            if (reply.empty()) throw std::runtime_error("The chat model returned an empty listening script");
            if (!script.empty()) script += "\n\n";
            script += reply;
            if (script.size() > 1024 * 1024) throw std::runtime_error("Listening script is too long");
        }
        const auto spoken = documentFigures(script);
        std::string missing;
        for (const auto& figure : documentFigures(text)) {
            if (spoken.count(figure)) continue;
            if (!missing.empty()) missing += ", ";
            missing += figure;
            if (missing.size() > 120) break;
        }
        if (!missing.empty()) result["figures_left_out"] = "Check these figures against the script: " + missing;
        text = std::move(script);
    }
    json request = args;
    request["output_path"] = destination.u8string();
    request["text"] = text;
    result.update(recordSpeech(opts, request, "dictation"));
    const auto audio = fs::u8path(result.at("audio_path").get<std::string>());
    result["size_bytes"] = fs::file_size(audio);
    if (listening) {
        auto script = audio;
        script.replace_extension(".script.md");
        auto save = [&text, &result](const fs::path& target) {
            MediaFile out(target);
            out.writeSpeech(text);
            out.finishScript();
            out.record(result, "dictate_document");
        };
        try {
            save(script);
            result["script_path"] = script.u8string();
            if (!userScript.empty() && result.contains("saved_to")) {
                audioTarget(opts, {{"save_to", userScript.u8string()}}, userScript.filename().u8string());
                save(userScript);
                result["script_path"] = userScript.u8string();
            }
        } catch (const std::exception& e) {
            result["script_not_copied"] = e.what();
            if (!result.contains("script_path")) {
                result["status"] = "error";
                result["error"] = "Could not save the listening script";
                result["kept_at"] = audio.u8string();
            }
        }
    }
    return result;
}

void registerSpeech(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
    ToolInfo tool;
    tool.name = "text_to_speech";
    tool.description = "Narrate text with installed local Kokoro. Joins long text into one playable recording.";
    tool.parameters = {{"text", ToolParamType::STRING, true, "Text to speak."},
                       {"output_path", ToolParamType::STRING, false, "Optional absolute new .mp3 or .wav copy."},
                       {"voice", ToolParamType::STRING, false, "Kokoro voice such as af_bella. Defaults to saved voice."},
                       {"speed", ToolParamType::NUMBER, false, "0.5 to 2. Defaults to saved speed."}};
    tool.policy = ToolPolicy::CONFIRM;
    tool.allowAlways = false;
    tool.needsConfirm = [](const json& a) { return a.contains("output_path") && a["output_path"] != ""; };
    auto speak = [opts](const json& args, bool document) -> json {
        try {
            return document ? dictateDocument(*opts, args) : recordSpeech(*opts, args);
        } catch (const HttpError& e) {
            return {{"status", "error"}, {"error", "Local speech request failed (HTTP " + std::to_string(e.status()) +
                (e.status() == 401 || e.status() == 403 ? "). Check LEMONADE_API_KEY." : "). Check Lemonade.")}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", std::string("Speech failed: ") + e.what()}};
        }
    };
    tool.callback = [speak](const json& args) { return speak(args, false); };
    registry.registerTool(std::move(tool));
    ToolInfo doc;
    doc.name = "dictate_document";
    doc.description = "Read a document aloud with Kokoro. Reads PDF, Office or text itself. Returns audio and any listening script.";
    doc.parameters = {{"file_path", ToolParamType::STRING, true, "Document path."},
                      {"form", ToolParamType::STRING, false, "auto, as_written or listening (rewrite with chat model)."},
                      {"pages", ToolParamType::STRING, false, "PDF page number or range, e.g. 2-4."},
                      {"output_path", ToolParamType::STRING, false, "Optional folder or new WAV or MP3 file."},
                      {"audio_format", ToolParamType::STRING, false, "mp3 (default) or wav."},
                      {"voice", ToolParamType::STRING, false, "Kokoro voice."},
                      {"speed", ToolParamType::NUMBER, false, "Speech speed from 0.5 to 2."}};
    doc.policy = ToolPolicy::CONFIRM;
    doc.allowAlways = false;
    doc.callback = [speak](const json& args) { return speak(args, true); };
    registry.registerTool(std::move(doc));
}
#endif

void registerAudioGeneration(ToolRegistry& registry, const std::shared_ptr<MediaToolsOptions>& opts) {
#if defined(_WIN32) || defined(__linux__)
    registerSpeech(registry, opts);
#endif
    ToolInfo list;
    list.name = "list_audio_generation_models";
    list.description = "List downloaded Lemonade music and sound effect models.";
    list.policy = ToolPolicy::ALLOW;
    list.callback = [opts](const json&) -> json {
        try {
            return {{"status", "success"}, {"models", audioModels(opts->chatEndpoint())}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    registry.registerTool(std::move(list));
    for (bool music : {true, false}) {
        ToolInfo tool;
        tool.name = music ? "generate_music" : "generate_sound_effect";
        tool.description = music ? "Create WAV music with ACE-Step. Omit lyrics for instrumental music."
                                 : "Create a WAV sound effect with ThinkSound or OpenMOSS.";
        tool.parameters = {
            {"prompt", ToolParamType::STRING, true, "Describe the sound or music."},
            {"model", ToolParamType::STRING, false, music ? "Default ACE-Step-Music." : "Default ThinkSound-SFX."},
            {"duration", ToolParamType::NUMBER, false, "Duration in seconds."},
            {"steps", ToolParamType::INTEGER, false, "Generation steps."},
            {"seed", ToolParamType::INTEGER, false, "Reproducibility seed."},
            {"save_to", ToolParamType::STRING, false, "Optional absolute directory or new .wav path for a copy."},
        };
        if (music) {
            tool.parameters.push_back({"lyrics", ToolParamType::STRING, false, "Lyrics with optional verse tags."});
            tool.parameters.push_back({"vocal_language", ToolParamType::STRING, false, "BCP-47 language tag."});
        } else {
            tool.parameters.push_back({"cfg", ToolParamType::NUMBER, false, "Guidance for ThinkSound only."});
        }
        tool.policy = ToolPolicy::CONFIRM;
        tool.allowAlways = false;
        tool.needsConfirm = [](const json& args) { return args.contains("save_to") && !args["save_to"].is_null(); };
        tool.callback = [opts, music](const json& args) -> json {
            try {
                return generateAudio(*opts, args, music);
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", std::string("Audio generation failed: ") + e.what()}};
            }
        };
        registry.registerTool(std::move(tool));
    }
}

}  // namespace

ImageSettings MediaTools::loadImageSettingsFromConfig() {
    ImageSettings out;
    const fs::path path = paths::configFile();
    const json cfg = mediaSettings(path);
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

std::string MediaTools::defaultImageOutputDir() {
    const fs::path dir = paths::configDir();
    return dir.empty() ? std::string() : (dir / "cache" / "sd" / "images").u8string();
}

bool MediaTools::onlineRecording(const std::string& path) {
    const auto prefix = detail::lowerAscii(path.substr(0, 8));
    return prefix.rfind("https://", 0) == 0 || prefix.rfind("http://", 0) == 0;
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
        std::string out = paths::expandUser(a.value("output_path", ""));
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
        beforeFileChange(abs, "take_screenshot");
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

// Publish neither file on a failed write. MediaFile opens exclusively, and
// rolls back its own new file unless both closes succeeded.
void transcript::saveNew(const std::string& path, const std::string& body, const json& timings,
                         const std::string& tool, json& result) {
    MediaFile text(fs::u8path(path));
    text.writeSpeech(body);
    text.closeChecked();
    std::optional<MediaFile> sidecar;
    if (!timings.is_null()) {
        sidecar.emplace(fs::u8path(path + ".timing.json"));
        sidecar->writeSpeech(timings.dump());
        sidecar->finishScript();
    }
    text.commit();
    text.record(result, tool);
    if (sidecar) sidecar->record(result, tool);
}

void MediaTools::registerAll(ToolRegistry& registry, MediaToolsOptions options) {
    std::function<void()> clearImages;
    registerAll(registry, std::move(options), clearImages);
}

void MediaTools::registerAll(ToolRegistry& registry, MediaToolsOptions options, std::function<void()>& clearImages) {
    clearImages = {};
    auto opts = std::make_shared<MediaToolsOptions>(std::move(options));

    if (opts->enableAudioGeneration) registerAudioGeneration(registry, opts);
    if (opts->enable3dTools && opts->enableImageTools) registerMesh(registry, opts);
    transcript::Transcribe timed;
    if (!opts->transcribeModel.empty()) {
        ToolInfo t;
        t.name = "transcribe_audio";
        t.description =
            "Transcribe a speech recording (wav, mp3, m4a, ogg, flac, webm) to text with Whisper.";
        t.parameters = {{"path", ToolParamType::STRING, true, "Audio file."},
                        {"language", ToolParamType::STRING, false, "ISO code, e.g. en (optional)."}};
        t.policy = ToolPolicy::ALLOW;
        auto transcribe = [opts](const json& a, bool segments, std::function<void()>* published) -> json {
            const std::string path = paths::expandUser(a.value("path", ""));
            if (path.empty() || path.find('\0') != std::string::npos)
                return {{"status", "error"}, {"error", "Invalid audio path"}};
            const bool remote = segments && MediaTools::onlineRecording(path);
            uint64_t size = 0;
            std::string mime;
            fs::path file;
            if (!remote) {
                const auto& check = opts->checkDocument ? opts->checkDocument : opts->checkPath;
                if (check) {
                    const std::string why = check(path);
                    if (!why.empty()) return {{"status", "error"}, {"error", why}};
                }
                const auto refusal = credentialFileReason(path);
                if (!refusal.empty()) return {{"status", "error"}, {"error", refusal}};
                const auto ext = lowerExt(path);
                mime = audioMime(ext);
                static const std::set<std::string> containers = {
                    ".3g2", ".3gp", ".asf", ".avi", ".divx", ".f4v", ".flv", ".m2ts", ".m2v", ".m4v",
                    ".mkv", ".mov", ".mpeg", ".mpg", ".mts", ".mxf", ".ogv", ".rm", ".rmvb", ".ts", ".vob", ".wmv",
                    ".aac", ".ac3", ".aif", ".aiff", ".amr", ".ape", ".au", ".caf", ".dts", ".eac3", ".m4b",
                    ".mka", ".mp2", ".oga", ".spx", ".wma", ".wv"};
                if (mime.empty() && (!segments || !containers.count(ext))) {
                    return {{"status", "error"}, {"error", "Not an audio file this tool reads: " + path}};
                }
                std::error_code ec;
                file = fs::canonical(fs::u8path(path), ec);
                if (ec || !fs::is_regular_file(file, ec))
                    return {{"status", "error"}, {"error", "Can't read regular audio file: " + path}};
                if (check && file != fs::u8path(path)) {
                    const auto denied = check(file.u8string());
                    if (!denied.empty()) return {{"status", "error"}, {"error", denied}};
                }
                const auto denied = credentialFileReason(file.u8string());
                if (!denied.empty()) return {{"status", "error"}, {"error", denied}};
                size = fs::file_size(file, ec);
                if (ec) return {{"status", "error"}, {"error", "Can't read " + path + ": " + ec.message()}};
            }
            const bool required = segments && (remote || size > kMaxAudioBytes || mime.empty());
            const int count = segments ? a.value("speakers", 0) : 1;
            using transcript::progress;
            using transcript::Stage;
            using transcript::State;
            if (remote) progress(*opts, Stage::Download, State::Running, "Downloading recording");
            MediaToolsOptions::AudioStream stream;
            if (opts->decodeAudio && (required || count != 1))
                stream = opts->decodeAudio(remote ? path : file.u8string(), size, count, required);
            else if (count == 0)
                stream.notice = "Local speaker separation requires the GAIA media helper.";
            if (remote) size = stream.downloadedBytes;
            const bool decode = static_cast<bool>(stream.read);
            if (count > 1 && !stream.speakerSpans)
                return {{"status", "error"}, {"error", "Speaker separation requires the GAIA media helper and local models."}};
            if (required && !decode)
                return {{"status", "error"}, {"error", "Set GAIA_MEDIA_PYTHON to an installed GAIA interpreter and install FFmpeg for this recording."}};
            if (!decode && size > kMaxAudioBytes)
                return {{"status", "error"}, {"error", path + " is over 100 MB; use transcribe_media."}};
            if (remote) progress(*opts, Stage::Download, State::Done, "Recording downloaded");
            if (segments) progress(*opts, Stage::Decode, State::Running, "Reading audio");
            std::string data;
            if (!decode) {
                std::ifstream in(file, std::ios::binary);
                if (!in.is_open()) return {{"status", "error"}, {"error", "Can't open " + path + " for reading."}};
                data.resize(static_cast<size_t>(size));
                if (!in.read(data.data(), static_cast<std::streamsize>(size)) || in.peek() != std::ifstream::traits_type::eof())
                    return {{"status", "error"}, {"error", "Could not read a consistent audio snapshot"}};
            }
            const MediaEndpoint ep = opts->audioEndpoint ? opts->audioEndpoint() : opts->chatEndpoint();
            try {
                if (opts->localTranscription) requireSpeechModel(ep, opts->transcribeModel);
                auto hold = opts->holdModel ? opts->holdModel(opts->transcribeModel) : nullptr;
                if (opts->holdModel && !hold) throw std::runtime_error("Cancelled while waiting for transcription");
                HttpClient http = clientFor(ep, 600);
                auto submit = [&](std::string bytes, size_t part = 1) {
                    if (segments) {
                        if (part == 1) progress(*opts, Stage::Decode, State::Done, "Audio ready");
                        progress(*opts, Stage::Transcribe, State::Running,
                                 "Transcribing audio, part " + std::to_string(part));
                    }
                    std::vector<HttpMultipartPart> parts = {
                        {"file", std::move(bytes), decode ? "chunk.wav" : fs::u8path(path).filename().u8string(),
                         decode ? "audio/wav" : mime},
                        {"model", opts->transcribeModel, "", ""},
                        {"response_format", segments ? "verbose_json" : "json", "", ""}};
                    if (!a.value("language", "").empty()) parts.push_back({"language", a.value("language", ""), "", ""});
                    return parseBoundedJson(http.postMultipart("/audio/transcriptions", parts).body);
                };
                json r;
                if (decode) {
                    const json identity = {{"path", path}, {"model", opts->transcribeModel},
                                           {"language", a.value("language", "")}, {"server", redactUrlCredentials(ep.baseUrl)}};
                    r = transcribeChunks(*opts, stream, submit, identity);
                    if (published && stream.checkpoint) {
                        *published = [checkpoint = stream.checkpoint] { checkpoint("clear_audio", json::object()); };
                    }
                } else {
                    r = submit(std::move(data));
                }
                hold.reset();
                if (segments) progress(*opts, Stage::Transcribe, State::Done, "Speech transcribed");
                if (stream.speakerSpans) {
                    progress(*opts, Stage::Voices, State::Running, "Separating voices");
                    r["speakers"] = stream.speakerSpans();
                    if (r["speakers"].empty()) stream.notice = "No voices were identified in the recording.";
                }
                if (segments) {
                    const bool separated = r.contains("speakers") && !r.at("speakers").empty();
                    progress(*opts, Stage::Voices, separated ? State::Done : State::Skipped,
                             separated ? "Voices separated" : "Voice separation skipped");
                }
                if (!stream.notice.empty() && (!r.contains("speakers") || r.at("speakers").empty()))
                    r["speaker_notice"] = stream.notice;
                if (segments) return {{"status", "success"}, {"response", r}, {"bytes", size}};
                return {{"status", "success"}, {"model", opts->transcribeModel},
                        {"text", r.at("text").get<std::string>()}};
            } catch (const HttpError& e) {
                return {{"status", "error"},
                        {"error", "Transcription with " + opts->transcribeModel + " at " +
                                      redactUrlCredentials(ep.baseUrl) + " failed: " + serverMessage(e)}};
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", std::string("Transcription failed: ") + e.what()}};
            }
        };
        t.callback = [transcribe](const json& args) { return transcribe(args, false, nullptr); };
        timed = [transcribe](const json& args, std::function<void()>& published) {
            return transcribe(args, true, &published);
        };
        registry.registerTool(std::move(t));
    }
    if (opts->enableAudioGeneration || timed) transcript::registerTools(registry, opts, std::move(timed));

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

        // Each registry owns its results. Never enumerate the shared image cache.
        auto history = std::make_shared<ImageHistory>();
        if (opts->enableImageEditing && opts->enableImageTools) registerImageEdits(registry, opts, history);
        clearImages = [history] {
            std::lock_guard<std::mutex> lock(history->mutex);
            history->records.clear();
        };
        ToolInfo recent;
        recent.name = "get_generation_history";
        recent.description = "Get recent successful image generations in this session, oldest first.";
        recent.parameters = {{"limit", ToolParamType::INTEGER, false, "Number of recent images (default 10)."}};
        recent.policy = ToolPolicy::ALLOW;
        recent.callback = [history](const json& a) -> json {
            const json limit = a.contains("limit") ? a.at("limit") : json(10);
            if (!limit.is_number_integer() || limit < 1)
                return {{"status", "error"}, {"error", "limit must be a positive integer."}};
            std::lock_guard<std::mutex> lock(history->mutex);
            const auto& records = history->records;
            const auto count = std::min(records.size(), limit.get<std::size_t>());
            return {{"total_generations", records.size()}, {"showing", count},
                    {"generations", std::vector<json>(records.end() - count, records.end())}};
        };
        registry.registerTool(std::move(recent));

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
        g.callback = [opts, readSavedSettings, history](const json& a) -> json {
            const std::string prompt = trim(a.value("prompt", ""));
            if (prompt.empty()) {
                return {{"status", "error"}, {"error", "prompt must not be empty."}};
            }

            const std::string explicitOut =
                a.contains("output_path") && a["output_path"].is_string()
                    ? paths::expandUser(trim(a["output_path"].get<std::string>()))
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
                                                  "on this Lemonade. Choose another model in Settings > Models > Image creation, "
                                                  "or download " +
                                                  model + " in Settings > Models > Model provider."}};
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
                    beforeFileChange(targetPath.u8string(), "generate_image");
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

                if (explicitOut.empty()) beforeFileChange(targetPath.u8string(), "generate_image");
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
                history->add(result);
                return result;
            } catch (const HttpError& e) {
                return {{"status", "error"}, {"error", formatImageHttpError(model, ep, e, serverMessage(e))}};
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", std::string("Image generation failed: ") + e.what()}};
            }
        };
        registry.registerTool(std::move(g));
    }
}

} // namespace gaia
