// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/model_registry.h"

#include <algorithm>
#include <cctype>
#include <utility>

namespace gaia {

namespace {

// Python's _model_ids_match: trimmed, a leading "user." dropped, case ignored.
std::string normalizedModelId(const std::string& modelId) {
    const auto first = modelId.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return {};
    std::string id = modelId.substr(first, modelId.find_last_not_of(" \t\r\n") - first + 1);
    std::transform(id.begin(), id.end(), id.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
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
    // Mirrors MODELS in src/gaia/llm/lemonade_client.py (see header note).
    // The embedders are false because they never chat. The text-only twins are
    // rows because MODELS lists them; visionOriginal answers every lookup for them.
    static const std::vector<ModelCapability> kModels = {
        {"kokoro-v1",                  true},
        {"Gemma-4-E4B-it-GGUF",        true},
        {"Qwen3.5-4B-GGUF",            true},
        {"Qwen3.5-2B-GGUF",            true},
        {"user.Qwen3.5-4B-Text-GGUF",  true},
        {"user.Qwen3.5-2B-Text-GGUF",  true},
        {"user.Qwen3.8-Flash-Next-GGUF", true},
        {"Qwen3.6-35B-A3B-GGUF",       true},
        {"Muse-Glimmer-30B-GGUF",      true},
        {"user.ggml-gpt-oss-20b-MXFP4-GGUF", true},
        {"gpt-oss-20b-GGUF",           true},
        {"gpt-oss-120b-mxfp-GGUF",     true},
        {"gpt-oss-120b-GGUF",          true},
        {"gemma4-it-e2b-FLM",          true},
        {"gemma4-it-e4b-FLM",          true},
        {"Qwen3.5-35B-A3B-GGUF",       true},
        {"Qwen3-0.6B-GGUF",            true},
        {"Qwen3-VL-4B-Instruct-GGUF",  true},
        {"Qwen3-8B-GGUF",              true},
        {"user.embeddinggemma-300m-GGUF", false},
        {"embed-gemma-300m-FLM",       false},
    };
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

std::optional<nlohmann::json> knownSampling(const std::string& modelId) {
    // Mirrors MODEL_SAMPLING_PROFILES in Python: {id, thinks by default, thinking, non-thinking}.
    // A reasoning model sampled near greedy loops in its reasoning until the reply limit.
    struct Row {
        const char* id;
        bool thinksByDefault;
        const char* thinking;
        const char* nonThinking;
    };
    static const std::vector<Row> kSampling = {
        {"Qwen3-30B-A3B-Instruct-2507-GGUF", false, nullptr, R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.0})"},
        {"user.ggml-gpt-oss-20b-MXFP4-GGUF", true, R"({"temperature":1.0,"top_p":1.0,"min_p":0.0})", nullptr},
        {"gpt-oss-20b-GGUF", true, R"({"temperature":1.0,"top_p":1.0,"min_p":0.0})", nullptr},
        {"gpt-oss-120b-mxfp-GGUF", true, R"({"temperature":1.0,"top_p":1.0,"min_p":0.0})", nullptr},
        {"gpt-oss-120b-GGUF", true, R"({"temperature":1.0,"top_p":1.0,"min_p":0.0})", nullptr},
        {"Qwen3.5-4B-GGUF", true, R"({"temperature":1.0,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})"},
        {"Qwen3.5-2B-GGUF", false, R"({"temperature":1.0,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})"},
        {"Qwen3.6-35B-A3B-GGUF", true, R"({"temperature":0.6,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":0.0,"repeat_penalty":1.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})"},
        {"Qwen3.6-35B-A3B-MTP-GGUF", true, R"({"temperature":0.6,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":0.0,"repeat_penalty":1.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})"},
        {"user.Qwen3.8-Flash-Next-GGUF", true, R"({"temperature":1.0,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":0.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5})"},
        {"Muse-Glimmer-30B-GGUF", true, R"({"temperature":1.0,"top_p":0.95,"top_k":64,"min_p":0.0})", nullptr},
    };
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& row : kSampling) {
        if (normalizedModelId(row.id) != wanted) continue;
        const bool thinks = knownThinking(modelId).value_or(row.thinksByDefault);
        const char* chosen = thinks ? row.thinking : row.nonThinking;
        if (!chosen) chosen = row.thinking ? row.thinking : row.nonThinking;
        return nlohmann::json::parse(chosen);
    }
    return std::nullopt;
}

std::optional<bool> knownThinking(const std::string& modelId) {
    // Mirrors ``thinking`` in Python's MODELS. Qwen3.5's template thinks unless told
    // not to, and the small ones then spend the whole reply budget reasoning.
    static const std::vector<std::pair<std::string, bool>> kThinking = {
        {"Qwen3.5-4B-GGUF",              false},
        {"Qwen3.5-2B-GGUF",              false},
        {"user.Qwen3.5-4B-Text-GGUF",    false},
        {"user.Qwen3.5-2B-Text-GGUF",    false},
        {"user.Qwen3.8-Flash-Next-GGUF", true},
        {"Qwen3.6-35B-A3B-GGUF",         true},
    };
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& [id, thinking] : kThinking) {
        if (normalizedModelId(id) == wanted) return thinking;
    }
    return std::nullopt;
}

std::optional<std::string> cloudLowestReasoningEffort(const std::string& modelId) {
    static const std::vector<std::pair<std::string, std::string>> kLowest = {
        {"claude-opus-5", "none"},
        {"deepseek-v4", "none"},
        {"qwen3.8-flash-next", "low"},
    };
    const size_t dot = modelId.find('.');
    if (dot == std::string::npos || dot + 1 >= modelId.size()) return std::nullopt;
    const std::string provider = modelId.substr(0, dot);
    if (provider != "fireworks" && provider != "amd") return std::nullopt;
    std::string upstream = modelId.substr(dot + 1);
    std::transform(upstream.begin(), upstream.end(), upstream.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    for (const auto& [prefix, effort] : kLowest) {
        if (upstream.rfind(prefix, 0) == 0) return effort;
    }
    return std::nullopt;
}

std::optional<std::string> knownReasoningEffort(const std::string& modelId) {
    // Mirrors ``reasoning_effort`` in Python's MODELS: gpt-oss always reasons and its template
    // grades how much; "medium" is the template's own default.
    static const std::vector<std::string> kGraded = {
        "user.ggml-gpt-oss-20b-MXFP4-GGUF", "gpt-oss-20b-GGUF", "gpt-oss-120b-mxfp-GGUF", "gpt-oss-120b-GGUF",
    };
    const std::string wanted = normalizedModelId(modelId);
    for (const auto& id : kGraded) {
        if (normalizedModelId(id) == wanted) return std::string("medium");
    }
    return std::nullopt;
}

bool isReasoningEffort(const std::string& level) { return level == "low" || level == "medium" || level == "high"; }

bool isCompactModel(const std::string& modelId) {
    static const std::vector<std::string> kCompact = {
        // feature_tier="compact" in Python's MODELS
        "Gemma-4-E4B-it-GGUF", "gemma4-it-e2b-FLM", "gemma4-it-e4b-FLM",
        "Qwen3.5-4B-GGUF", "Qwen3.5-2B-GGUF",
        // measured with gaiacpp on the 30-task suite
        "Gemma-4-E2B-it-GGUF", "Qwen3-0.6B-GGUF", "Qwen3-4B-Instruct-2507-GGUF", "qwen3-it-4b-FLM",
        "qwen3.5-2b-FLM", "qwen3.5-4b-FLM", "user.Qwen3.5-2B-GGUF", "user.Qwen3.5-4B-GGUF",
        "LFM2.5-8B-A1B", "user.Nemotron-3-Nano-4B-GGUF", "user.Granite-4.1-3B-GGUF",
        "user.LFM3-1.7B-GGUF",
    };
    return std::find(kCompact.begin(), kCompact.end(), visionOriginal(modelId)) != kCompact.end();
}

const std::vector<std::string>& compactWithheldTools() {
    static const std::vector<std::string> kWithheld = {
        "git_status", "git_diff", "git_log", "git_show",  // bash runs git
        "index_codebase", "search_code", "get_index_status", "clear_code_index",  // grep and file_search find code
        "update_memory", "forget",                        // remember and recall stay
        "env_inspect",                                    // the prompt names the shell and Python
        "search_skill_hub", "install_skill", "remove_skill",  // as the Python agent's compact tier
        "create_table", "insert_data", "query_data", "list_tables", "drop_table",  // the scratchpad, likewise
    };
    return kWithheld;
}

bool isToolCallingModel(const std::string& modelId) {
    // Unknown model — conservative. See header for the rationale.
    return knownToolCalling(modelId).value_or(false);
}

} // namespace gaia
