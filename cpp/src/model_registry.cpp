// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/model_registry.h"
#include "gaia/json_utils.h"
#include "text_util.h"

#include <algorithm>
#include <cctype>
#include <map>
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
    return effort != "off";
}

const std::vector<std::string>& knownThinkingLevels(const std::string& modelId) {
    static const std::vector<std::pair<std::string, std::vector<std::string>>> kThinkingLevels = {
        {"Qwen4-35B-A3B-GGUF", {"low", "high", "xhigh"}},
        {"Qwen4-35B-A3B-Loom", {"low", "high", "xhigh"}},
    };
    static const std::vector<std::string> kNoChoice;
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& [id, levels] : kThinkingLevels) {
        if (normalizedModelId(id) == wanted) return levels;
    }
    return kNoChoice;
}

namespace {

// One row of model_limits.inc: a chat model, whether it is small, and the parts automatic leaves out.
struct ModelLimit {
    std::string modelId;
    bool isSmall;
    std::vector<std::string> notOffered;
};

const ModelLimit* modelLimit(const std::string& modelId) {
    static const std::vector<ModelLimit> kLimits = {
#include "model_limits.inc"
    };
    const std::string wanted = normalizedModelId(visionOriginal(modelId));
    for (const auto& row : kLimits) {
        if (normalizedModelId(row.modelId) == wanted) return &row;
    }
    return nullptr;
}

} // namespace

bool isCompactModel(const std::string& modelId) {
    const ModelLimit* limit = modelLimit(modelId);
    return limit != nullptr && limit->isSmall;
}

const std::vector<std::string>& partsNotOffered(const std::string& modelId) {
    static const std::vector<std::string> kNone;
    const ModelLimit* limit = modelLimit(modelId);
    return limit != nullptr ? limit->notOffered : kNone;
}

bool modelOffersPart(const std::string& modelId, const std::string& part) {
    const auto& missing = partsNotOffered(modelId);
    return std::find(missing.begin(), missing.end(), part) == missing.end();
}

const std::map<std::string, std::vector<std::string>>& partTools() {
    // Part ids are those of src/gaia/harness_modes.json. forget and forget_everything are no part's:
    // a deletion request has no other way to be honoured.
    static const std::map<std::string, std::vector<std::string>> kPartTools = {
        {"memory", {"remember", "recall", "search_past_conversations", "update_memory"}},
        {"document_search", {"index_document", "list_indexed_documents", "query_documents", "summarize_document"}},
        {"image_reading", {"analyze_image"}},
        {"web", {"web_search", "web_fetch", "open_url"}},
        {"skills", {"list_skills", "skill_status", "load_skill", "unload_skill", "run_skill_tool",
                    "search_skill_hub", "install_skill", "capture_skill", "remove_skill"}},
        {"pictures", {"generate_image", "list_sd_models", "get_generation_history",
                      "edit_image", "upscale_image", "generate_3d_model"}},
        {"media", {"generate_music", "generate_sound_effect", "list_audio_generation_models", "text_to_speech",
                   "dictate_document", "transcribe_audio", "transcribe_media", "refine_transcript",
                   "analyze_transcript", "export_transcript"}},
        {"email", {"list_connected_mailboxes", "check_mailbox_access", "list_inbox", "list_mail_folders",
                   "search_email", "read_email", "get_thread", "list_waiting_on_you"}},
        {"helpers", {"delegate_task"}},
    };
    return kPartTools;
}

const std::vector<std::string>& compactWithheldTools() {
    static const std::vector<std::string> kWithheld = {
        "git_status", "git_diff", "git_log", "git_show",  // bash runs git
        "index_codebase", "search_code", "get_index_status", "clear_code_index",  // grep and file_search find code
        // remember, recall, forget and forget_everything stay: a deletion request has no other way
        // to be honoured, and forget + remember covers a correction.
        "update_memory",
        "env_inspect",                                    // the prompt names the shell and Python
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
    {"browser_open", "open pages in the browser pane"}, {"list_inbox", "list inbox messages"},
    {"search_email", "search email"}, {"read_email", "read email"},
    {"search_skill_hub", "search the skill library"}, {"install_skill", "install skills"},
};
} // namespace

std::string skillUnavailableReason(const std::string& skillName, const std::vector<std::string>& toolsRequired,
                                   const std::string& modelId, bool picturesLimited, bool imageModelSet,
                                   const ToolAvailable& available) {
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
    if (imageModelSet || !picturesLimited) return "";
    for (const auto& tool : toolsRequired) {
        if (has(partTools().at("pictures"), tool) && !has(missing, tool)) missing.push_back(tool);
    }
    if (missing.empty()) return "";
    return "Skill '" + skillName + "' needs " + detail::join(missing, ", ") + ", which isn't offered on " +
           modelId + ". Tell the user this needs a larger model; they can pick one in the model "
           "list. Don't do the task another way.";
}

std::string skillUnavailableReason(const std::string& skillName, const std::vector<std::string>& toolsRequired,
                                   const std::string& modelId, bool imageModelSet) {
    return skillUnavailableReason(skillName, toolsRequired, modelId, !modelOffersPart(modelId, "pictures"), imageModelSet);
}

std::string unavailableFeaturesPrompt(const std::string& modelId, const std::vector<std::string>& notOffered,
                                      const ToolAvailable& available, bool picturesOff, bool helpersOff) {
    std::vector<std::string> missing;
    for (const auto& [name, action] : features) {
        if (!available(name) && !(name == "transcribe_media" && available("transcribe_audio")))
            missing.push_back(action);
    }
    std::string block;
    if (!missing.empty()) {
        block = " In this session the built-in tools cannot " + detail::join(missing, ", ") + ".";
    }
    static const std::vector<std::pair<std::string, std::string>> kPartLabels = {
        {"memory", "remembering things across chats"},
        {"document_search", "searching the document library"},
        {"image_reading", "reading pictures"},
        {"web", "looking things up on the web"},
        {"skills", "skills"},
        {"pictures", "creating pictures"},
        {"media", "working with audio"},
        {"email", "reading email"},
    };
    std::vector<std::string> limited;
    for (const auto& [part, label] : kPartLabels) {
        if (std::find(notOffered.begin(), notOffered.end(), part) != notOffered.end()) limited.push_back(label);
    }
    if (!limited.empty()) {
        block += " The model in use, " + modelId + ", isn't offered " + detail::join(limited, ", ") +
                 ": that needs a larger model, which the user picks in the model list.";
    }
    const auto isLimited = [&notOffered](const char* part) {
        return std::find(notOffered.begin(), notOffered.end(), part) != notOffered.end();
    };
    const auto turnOn = [](const std::string& part) {
        return " on in Settings > Abilities > Features in the app, or with /features on " + part + " in the terminal app.";
    };
    if (picturesOff && !isLimited("pictures")) {
        block += " Creating pictures is turned off: the user turns it" + turnOn("pictures");
    }
    // Work asked of helpers can still be done, so this one is no reason to stop.
    std::string helpers;
    if (isLimited("helpers")) {
        helpers = " You have no helper agents on this model. A larger model has them.";
    } else if (helpersOff) {
        helpers = " Helper agents are turned off: the user turns them" + turnOn("helpers");
    }
    if (!helpers.empty()) helpers += " Asked to use them, do the work yourself and say in your answer that you had no helpers.";
    if (!block.empty()) {
        block += " Asked for one of these, say so in a sentence and stop. Don't work around it with the shell, "
                 "scripts or connector setup, and never make up a result.";
    }
    if (block.empty() && helpers.empty()) return "";
    return "\n\n## Not available here\n" + block + helpers;
}

std::string unavailableFeaturesPrompt(const std::string& modelId, bool compact, bool imageModelSet,
                                      const ToolAvailable& available) {
    std::vector<std::string> limited;
    if (compact && !imageModelSet) limited.push_back("pictures");
    return unavailableFeaturesPrompt(modelId, limited, available, false, false);
}

bool isToolCallingModel(const std::string& modelId) {
    // Unknown model — conservative. See header for the rationale.
    return knownToolCalling(modelId).value_or(false);
}

} // namespace gaia
