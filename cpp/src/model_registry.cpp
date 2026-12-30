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
        {"Qwen4-35B-A3B-GGUF",         true},
        {"Qwen4-35B-A3B-Loom",         true},
        {"Qwen3.6-35B-A3B-GGUF",       true},
        {"Muse-Glimmer-30B-GGUF",      true},
        {"user.ggml-gpt-oss-20b-MXFP4-GGUF", true},
        {"gpt-oss-20b-GGUF",           true},
        {"gpt-oss-120b-mxfp-GGUF",     true},
        {"gpt-oss-120b-GGUF",          true},
        {"gemma4-it-e2b-FLM",          true},
        {"gemma4-it-e4b-FLM",          true},
        {"qwen4-35b-a3b-FLM",          true},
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

std::optional<nlohmann::json> knownSampling(const std::string& modelId, std::optional<bool> enableThinking) {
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
        {"Qwen4-35B-A3B-GGUF", true, R"({"temperature":1.0,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":0.0,"repeat_penalty":1.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})"},
        {"Qwen4-35B-A3B-Loom", true, R"({"temperature":1.0,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":0.0,"repeat_penalty":1.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})"},
        {"Qwen3.6-35B-A3B-GGUF", true, R"({"temperature":0.6,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":0.0,"repeat_penalty":1.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})"},
        {"Qwen3.6-35B-A3B-MTP-GGUF", true, R"({"temperature":0.6,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":0.0,"repeat_penalty":1.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5,"repeat_penalty":1.0})"},
        {"user.Qwen3.8-Flash-Next-GGUF", true, R"({"temperature":1.0,"top_p":0.95,"top_k":20,"min_p":0.0,"presence_penalty":0.0})", R"({"temperature":0.7,"top_p":0.8,"top_k":20,"min_p":0.0,"presence_penalty":1.5})"},
        {"Muse-Glimmer-30B-GGUF", true, R"({"temperature":1.0,"top_p":0.95,"top_k":64,"min_p":0.0})", nullptr},
    };
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& row : kSampling) {
        if (normalizedModelId(row.id) != wanted) continue;
        const bool thinks = enableThinking.value_or(knownThinking(modelId).value_or(row.thinksByDefault));
        const char* chosen = thinks ? row.thinking : row.nonThinking;
        if (!chosen) chosen = row.thinking ? row.thinking : row.nonThinking;
        return parseBoundedJson(chosen);
    }
    return std::nullopt;
}

double knownDownloadGb(const std::string& modelId) {
    static const std::vector<std::pair<std::string, double>> kDownloadGb = {
        {"qwen4-35b-a3b-FLM", 45.0},
    };
    const std::string wanted = normalizedModelId(modelId);
    for (const auto& [id, gb] : kDownloadGb) {
        if (normalizedModelId(id) == wanted) return gb;
    }
    return 0;
}

int knownMinContext(const std::string& modelId) {
    static const std::vector<std::pair<std::string, int>> kMinContext = {
        {"kokoro-v1",                        4096},
        {"Gemma-4-E4B-it-GGUF",              65536},
        {"Qwen3.5-4B-GGUF",                  65536},
        {"Qwen3.5-2B-GGUF",                  65536},
        {"user.Qwen3.5-4B-Text-GGUF",        65536},
        {"user.Qwen3.5-2B-Text-GGUF",        65536},
        {"user.Qwen3.8-Flash-Next-GGUF",     65536},
        {"Qwen4-35B-A3B-GGUF",               65536},
        {"Qwen4-35B-A3B-Loom",               65536},
        {"Qwen3.6-35B-A3B-GGUF",             65536},
        {"Muse-Glimmer-30B-GGUF",            65536},
        {"user.ggml-gpt-oss-20b-MXFP4-GGUF", 65536},
        {"gpt-oss-20b-GGUF",                 65536},
        {"gpt-oss-120b-mxfp-GGUF",           65536},
        {"gpt-oss-120b-GGUF",                65536},
        {"gemma4-it-e2b-FLM",                32768},
        {"gemma4-it-e4b-FLM",                65536},
        {"qwen4-35b-a3b-FLM",                65536},
        {"Qwen3.5-35B-A3B-GGUF",             32768},
        {"Qwen3-0.6B-GGUF",                  4096},
        {"Qwen3-VL-4B-Instruct-GGUF",        8192},
        {"Qwen3-8B-GGUF",                    16384},
        {"user.embeddinggemma-300m-GGUF",    2048},
        {"embed-gemma-300m-FLM",             2048},
    };
    const std::string wanted = normalizedModelId(modelId);
    for (const auto& [id, tokens] : kMinContext) {
        if (normalizedModelId(id) == wanted) return tokens;
    }
    return 0;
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
        {"Qwen4-35B-A3B-GGUF",           true},
        {"Qwen4-35B-A3B-Loom",           true},
        {"qwen4-35b-a3b-FLM",            true},
        {"Qwen3.6-35B-A3B-GGUF",         true},
    };
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& [id, thinking] : kThinking) {
        if (normalizedModelId(id) == wanted) return thinking;
    }
    return std::nullopt;
}

bool knownThinkFirstReply(const std::string& modelId) {
    // Mirrors ``think_first_reply`` in Python's MODELS.
    static const std::vector<std::string> kThinkFirstReply = {
        "Qwen3.5-2B-GGUF",
        "user.Qwen3.5-2B-Text-GGUF",
    };
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& id : kThinkFirstReply) {
        if (normalizedModelId(id) == wanted) return true;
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
    return effort != "off" && effort != "none";
}

bool qualifiedFlashRoute(const std::string& modelId) {
    const auto id = normalizedModelId(modelId);
    return id == "fireworks.deepseek-v4p1-flash-1214" ||
           id == "fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214" ||
           id == "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast";
}

const std::vector<std::string>& knownThinkingLevels(const std::string& modelId) {
    // Provider effort and a local chat template's enable_thinking are
    // independent. Never send that template switch to a cloud model.
    static const std::vector<std::string> flash = {"none", "low", "high"};
    if (qualifiedFlashRoute(modelId)) return flash;
    static const std::vector<std::pair<std::string, std::vector<std::string>>> kThinkingLevels = {
        {"Qwen4-35B-A3B-GGUF", {"low", "high", "xhigh"}},
        {"Qwen4-35B-A3B-Loom", {"low", "high", "xhigh"}},
        // The quantized Loom preset is served under its full ID. Only
        // opt-in effort levels are shared. Keep its sampling defaults.
        {"Qwen4-35B-A3B-UD-Q4_K_XL-Loom", {"low", "high", "xhigh"}},
    };
    static const std::vector<std::string> kNoChoice;
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& [id, levels] : kThinkingLevels) {
        if (normalizedModelId(id) == wanted) return levels;
    }
    return kNoChoice;
}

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
        // remember, recall, forget and forget_everything stay: a deletion request has no other way
        // to be honoured, and forget + remember covers a correction.
        "update_memory",
        "env_inspect",                                    // the prompt names the shell and Python
        "generate_music", "generate_sound_effect", "list_audio_generation_models",
        "generate_image", "list_sd_models", "get_generation_history",  // mirrors Python COMPACT image_generation=False
    };
    return kWithheld;
}

namespace {
// Names used by distributed skills. Other requirements can be supplied by
// skill packages or use older aliases, so absence alone cannot rule them out.
const std::vector<std::pair<std::string, std::string>> features = {
    {"transcribe_media", "transcribe recordings"}, {"refine_transcript", "refine transcripts"},
    {"dictate_document", "turn documents into speech"}, {"text_to_speech", "save speech to a file"},
    {"generate_music", "make music"}, {"generate_sound_effect", "make sound effects"},
    {"browser_open", "open pages in GAIA's own browser"}, {"list_inbox", "list inbox messages"},
    {"search_email", "search email"}, {"read_email", "read email"},
    {"search_skill_hub", "search the skill library"}, {"install_skill", "install skills"},
};
} // namespace

std::string skillUnavailableReason(const std::string& skillName, const std::vector<std::string>& toolsRequired,
                                   const std::string& modelId, bool compact, bool imageModelSet, const ToolAvailable& available) {
    const auto has = [](const std::vector<std::string>& list, const std::string& name) {
        return std::find(list.begin(), list.end(), name) != list.end();
    };
    std::vector<std::string> missing;
    for (const auto& feature : features) {
        if (available && has(toolsRequired, feature.first) && !available(feature.first))
            missing.push_back(feature.first);
    }
    if (!missing.empty()) {
        return "Skill '" + skillName + "' needs " + detail::join(missing, ", ") +
               ". These tools are unavailable in this session. Explain the limitation and stop.";
    }
    if (!compact) return "";
    // Only image creation is a feature a compact model lacks; the rest of compactWithheldTools has a stand-in.
    for (const auto& tool : toolsRequired) {
        const bool imageTool = tool == "generate_image" || tool == "list_sd_models";
        if (imageTool && !imageModelSet && !has(missing, tool)) missing.push_back(tool);
    }
    if (missing.empty()) return "";
    return "Skill '" + skillName + "' needs " + detail::join(missing, ", ") + ", which isn't offered on " +
           modelId + ". Tell the user this needs a larger model; they can pick one in the model "
           "list. Don't do the task another way.";
}

std::string unavailableFeaturesPrompt(const std::string& modelId, bool compact, bool imageModelSet,
                                      const ToolAvailable& available) {
    std::vector<std::string> missing;
    for (const auto& [name, action] : features) {
        if (!available(name) && !(name == "transcribe_media" && available("transcribe_audio")))
            missing.push_back(action);
    }
    std::string block;
    if (!missing.empty()) {
        block = "In this session you can't " + detail::join(missing, ", ") + ".";
    }
    if (compact && !imageModelSet) {
        block += std::string(block.empty() ? "" : " ") + "The model in use, " + modelId +
                 ", isn't offered creating pictures: that needs a larger model, which the user picks in the "
                 "model list.";
    }
    if (block.empty()) return "";
    return "\n\n## Only if asked for one of these\n" + block + " Never bring these up yourself. If asked, say so in a sentence and stop: don't work around it with the shell, "
                   "scripts or connector setup, and never make up a result.";
}

bool isToolCallingModel(const std::string& modelId) {
    // Unknown model — conservative. See header for the rationale.
    return knownToolCalling(modelId).value_or(false);
}

} // namespace gaia
