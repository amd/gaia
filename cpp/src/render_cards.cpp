// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/render_cards.h"

#include <filesystem>
#include <map>
#include <set>
#include <system_error>

#include "gaia/json_utils.h"
#include "text_util.h"

namespace gaia {

namespace {

namespace fs = std::filesystem;

// Keyed by the name the model calls; a skill's tools carry their skill's name.
const std::map<std::string, std::string>& cardTools() {
    static const std::map<std::string, std::string> kinds = {
        {"guides/show_recipe", "guide"},
        {"guides/show_workout", "guide"},
        {"guides/show_how_to", "guide"},
        {"guides/show_checklist", "guide"},
        {"guides/show_itinerary", "guide"},
        {"calculators/show_tip_calculator", "calculator"},
        {"calculators/show_loan_calculator", "calculator"},
        // A media card opens a file, so the path comes from the tool, never from the model's prose.
        {"generate_image", "media"},
        {"generate_music", "media"},
        {"generate_sound_effect", "media"},
        {"text_to_speech", "media"},
        {"dictate_document", "media"},
    };
    return kinds;
}

// A UNC, device or NT-namespace spelling, judged without touching the disk (a stat would reach the share).
// A string field equal to `want`; any other type is a mismatch, never an exception.
bool stringIs(const json& object, const char* key, const std::string& want) {
    const auto it = object.find(key);
    return it != object.end() && it->is_string() && it->get<std::string>() == want;
}

bool remoteOrDevice(const std::string& raw) {
    if (raw.find('\0') != std::string::npos) return true;
    std::string lead = raw.substr(0, 4);
    for (char& c : lead) {
        if (c == '/') c = '\\';
    }
    if (lead.rfind("\\\\", 0) == 0 || lead == "\\??\\") return true;
    return false;
}

std::optional<RenderCard> mediaCard(const json& envelope) {
    if (!stringIs(envelope, "status", "success")) return std::nullopt;
    std::string pathKey;
    for (const char* key : {"image_path", "audio_path", "file_path"}) {
        const auto it = envelope.find(key);
        if (it != envelope.end() && it->is_string() && !detail::trim(it->get<std::string>()).empty()) {
            pathKey = key;
            break;
        }
    }
    if (pathKey.empty()) return std::nullopt;
    const std::string raw = envelope[pathKey].get<std::string>();
    if (remoteOrDevice(raw)) return std::nullopt;
    static const std::set<std::string> kImage = {".png", ".jpg", ".jpeg", ".webp"};
    static const std::set<std::string> kAudio = {".wav", ".mp3", ".ogg", ".flac"};
    fs::path path = fs::u8path(raw);
    path.make_preferred();  // one separator throughout, as the Python agent prints a path
    const std::string ext = detail::lowerAscii(path.extension().u8string());
    if (!path.is_absolute() || (!kImage.count(ext) && !kAudio.count(ext))) return std::nullopt;
    std::error_code ec;
    if (!fs::is_regular_file(path, ec) || ec) return std::nullopt;
    const auto size = fs::file_size(path, ec);
    if (ec) return std::nullopt;
    json card = {{"kind", "media"},
                 {"path", path.u8string()},
                 {"media_type", kImage.count(ext) ? "image" : "audio"},
                 {"size_bytes", size},
                 {"status", "success"},
                 {pathKey, path.u8string()}};
    for (const char* key : {"model", "size", "steps", "voice", "format", "duration_seconds", "duration_requested",
                            "generation_time_s", "saved_to", "script_path", "form"}) {
        const auto it = envelope.find(key);
        if (it != envelope.end() && !it->is_null()) card[key] = *it;
    }
    return RenderCard{"media", card};
}

}  // namespace

std::optional<RenderCard> renderCardFor(const std::string& tool, const json& result) {
    const auto found = cardTools().find(tool);
    if (found == cardTools().end()) return std::nullopt;
    json envelope = result;
    if (envelope.is_string()) {
        envelope = json::parse(envelope.get<std::string>(), nullptr, false);
        if (envelope.is_discarded()) return std::nullopt;
    }
    if (!envelope.is_object()) return std::nullopt;
    if (found->second == "media") return mediaCard(envelope);
    const auto ok = envelope.find("ok");
    if (ok == envelope.end() || !ok->is_boolean() || !ok->get<bool>()) return std::nullopt;
    const auto inner = envelope.find("data");
    if (inner == envelope.end() || !inner->is_object() || !stringIs(*inner, "kind", found->second)) {
        return std::nullopt;
    }
    return RenderCard{found->second, *inner};
}

}  // namespace gaia
