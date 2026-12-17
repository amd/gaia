// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/model_registry.h"
#include "gaia/json_utils.h"
#include "text_util.h"

#include <algorithm>
#include <cctype>
#include <utility>

namespace gaia {

namespace {

enum class Thinking { Unset, Off, On };

// One row of Python's MODELS, as util/gen_model_tables.py writes it.
struct ModelRow {
    const char* id;
    bool toolCalling;
    int minContext;
    Thinking thinking;
    bool thinkFirstReply;
    bool compact;
    std::vector<std::string> thinkingLevels;
};

// One row of Python's MODEL_SAMPLING_PROFILES. A mode the model lacks is null.
struct SamplingRow {
    const char* id;
    bool thinksByDefault;
    const char* thinking;
    const char* nonThinking;
};

#include "model_registry_data.inc"

// Python's _model_ids_match: trimmed, a leading "user." dropped, case ignored.
std::string normalizedModelId(const std::string& modelId) {
    const auto first = modelId.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return {};
    std::string id = modelId.substr(first, modelId.find_last_not_of(" \t\r\n") - first + 1);
    id = detail::lowerAscii(std::move(id));
    if (id.rfind("user.", 0) == 0) id.erase(0, 5);
    return id;
}

// Python's vision_original: a text-only twin (the same weights registered without
// the vision projector) reads as the model it shares weights with, so no lookup
// here can answer differently for the two. Any other id comes back unchanged.
std::string visionOriginal(const std::string& modelId) {
    // Mirrors text_twins in src/gaia/harness_modes.json: {twin, original}.
    static const std::vector<std::pair<std::string, std::string>> kTextTwins = {
        {"user.Qwen3.5-2B-Text-GGUF", "Qwen3.5-2B-GGUF"},
        {"user.Qwen3.5-4B-Text-GGUF", "Qwen3.5-4B-GGUF"},
    };
    const std::string wanted = normalizedModelId(modelId);
    for (const auto& [twin, original] : kTextTwins) {
        if (normalizedModelId(twin) == wanted) return original;
    }
    return modelId;
}

} // namespace

const std::vector<ModelCapability>& knownModels() {
    // The embedders are false because they never chat. The text-only twins are
    // rows because MODELS lists them; visionOriginal answers every lookup for them.
    static const std::vector<ModelCapability> kModels = [] {
        std::vector<ModelCapability> models;
        for (const auto& row : generatedModelRows()) models.push_back({row.id, row.toolCalling});
        return models;
    }();
    return kModels;
}

std::optional<bool> knownToolCalling(const std::string& modelId) {
    const std::string id = visionOriginal(modelId);
    for (const auto& m : knownModels()) {
        if (m.modelId == id) return m.toolCalling;
    }
    return std::nullopt;
}

std::optional<bool> propsToolCalling(const nlohmann::json& props) {
    if (!props.is_object()) return std::nullopt;
    if (const auto caps = props.find("chat_template_caps"); caps != props.end() && caps->is_object()) {
        if (const auto tools = caps->find("supports_tools"); tools != caps->end() && tools->is_boolean()) {
            return tools->get<bool>();
        }
    }
    const auto tmpl = props.find("chat_template");
    if (tmpl == props.end() || !tmpl->is_string()) return std::nullopt;
    const std::string& text = tmpl->get_ref<const std::string&>();
    if (text.find_first_not_of(" \t\r\n") == std::string::npos) return std::nullopt;
    const auto identifier = [](char c) {
        return std::isalnum(static_cast<unsigned char>(c)) != 0 || c == '_';
    };
    // "tools" as a whole template identifier, not "tools_in_user_message" or "toolset".
    for (size_t at = text.find("tools"); at != std::string::npos; at = text.find("tools", at + 1)) {
        const bool startsWord = at == 0 || !identifier(text[at - 1]);
        const bool endsWord = at + 5 >= text.size() || !identifier(text[at + 5]);
        if (startsWord && endsWord) return true;
    }
    return false;
}

std::optional<nlohmann::json> knownSampling(const std::string& modelId, std::optional<bool> enableThinking) {
    // A reasoning model sampled near greedy loops in its reasoning until the reply limit.
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& row : generatedSamplingRows()) {
        if (normalizedModelId(row.id) != wanted) continue;
        const bool thinks = enableThinking.value_or(knownThinking(modelId).value_or(row.thinksByDefault));
        const char* chosen = thinks ? row.thinking : row.nonThinking;
        if (!chosen) chosen = row.thinking ? row.thinking : row.nonThinking;
        return parseBoundedJson(chosen);
    }
    return std::nullopt;
}

int knownMinContext(const std::string& modelId) {
    const std::string wanted = normalizedModelId(modelId);
    for (const auto& row : generatedModelRows()) {
        if (normalizedModelId(row.id) == wanted) return row.minContext;
    }
    return 0;
}

std::optional<bool> knownThinking(const std::string& modelId) {
    // Qwen3.5's template thinks unless told not to, and the small ones then spend
    // the whole reply budget reasoning.
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& row : generatedModelRows()) {
        if (row.thinking == Thinking::Unset || normalizedModelId(row.id) != wanted) continue;
        return row.thinking == Thinking::On;
    }
    return std::nullopt;
}

bool knownThinkFirstReply(const std::string& modelId) {
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& row : generatedModelRows()) {
        if (row.thinkFirstReply && normalizedModelId(row.id) == wanted) return true;
    }
    return false;
}

std::optional<bool> knownThinking(const std::string& modelId, const std::string& reasoningEffort) {
    const auto base = knownThinking(modelId);
    if (!base.has_value()) return std::nullopt;
    const auto first = reasoningEffort.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return base;
    std::string effort = reasoningEffort.substr(first, reasoningEffort.find_last_not_of(" \t\r\n") - first + 1);
    effort = detail::lowerAscii(std::move(effort));
    return effort != "off";
}

const std::vector<std::string>& knownThinkingLevels(const std::string& modelId) {
    static const std::vector<std::string> kNoChoice;
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& row : generatedModelRows()) {
        if (!row.thinkingLevels.empty() && normalizedModelId(row.id) == wanted) return row.thinkingLevels;
    }
    return kNoChoice;
}

bool isCompactModel(const std::string& modelId) {
    // Hand-written, not generated: compact for gaiacpp alone, measured with it on
    // the 30-task suite. Most have no MODELS entry in Python, and it gives the
    // one that does (Qwen3-0.6B) its full tier, so no Python row can carry these.
    static const std::vector<std::string> kMeasuredCompact = {
        "Gemma-4-E2B-it-GGUF", "Qwen3-0.6B-GGUF", "Qwen3-4B-Instruct-2507-GGUF", "qwen3-it-4b-FLM",
        "qwen3.5-2b-FLM", "qwen3.5-4b-FLM", "user.Qwen3.5-2B-GGUF", "user.Qwen3.5-4B-GGUF",
        "LFM2.5-8B-A1B", "user.Nemotron-3-Nano-4B-GGUF", "user.Granite-4.1-3B-GGUF",
        "user.LFM3-1.7B-GGUF",
    };
    const std::string id = visionOriginal(modelId);
    // feature_tier="compact" in Python's MODELS
    for (const auto& row : generatedModelRows()) {
        if (row.compact && id == row.id) return true;
    }
    return std::find(kMeasuredCompact.begin(), kMeasuredCompact.end(), id) != kMeasuredCompact.end();
}

const std::vector<std::string>& compactWithheldTools() {
    static const std::vector<std::string> kWithheld = {
        "git_status", "git_diff", "git_log", "git_show",  // bash runs git
        "index_codebase", "search_code", "get_index_status", "clear_code_index",  // grep and file_search find code
        "update_memory", "forget", "forget_everything",  // remember and recall stay
        "env_inspect",                                    // the prompt names the shell and Python
        "generate_image", "list_sd_models",               // mirrors Python COMPACT image_generation=False
    };
    return kWithheld;
}

bool isToolCallingModel(const std::string& modelId) {
    // Unknown model — conservative. See header for the rationale.
    return knownToolCalling(modelId).value_or(false);
}

} // namespace gaia
