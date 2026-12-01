// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/hosted_models.h"

#include <set>

#include "lower_ascii.h"

namespace gaia {

namespace {

constexpr const char* kDefaultLocalUrl = "http://localhost:13305/api/v1";

bool startsWith(const std::string& text, const std::string& prefix) { return text.rfind(prefix, 0) == 0; }

std::string displayName(const std::string& provider) {
    if (provider == "fireworks") return "Fireworks AI";
    if (provider == "amd") return "AMD LLM Gateway";
    return provider;
}

// "host:port" of a URL, without scheme, credentials, path or query.
std::string hostAndPort(const std::string& url) {
    size_t start = url.find("://");
    start = start == std::string::npos ? 0 : start + 3;
    size_t end = url.find_first_of("/?#", start);
    std::string authority = url.substr(start, end == std::string::npos ? std::string::npos : end - start);
    const size_t at = authority.rfind('@');
    if (at != std::string::npos) authority = authority.substr(at + 1);
    return authority;
}

}  // namespace

std::string cloudProviderOf(const std::string& modelId) {
    const size_t dot = modelId.find('.');
    if (dot == std::string::npos || dot + 1 >= modelId.size()) return "";
    const std::string provider = modelId.substr(0, dot);
    return provider == "fireworks" || provider == "amd" ? provider : "";
}

bool isHostedModel(const std::string& modelId, const std::string& baseUrl) {
    for (const char* prefix : {"fireworks.", "amd.", "accounts/fireworks/"}) {
        if (startsWith(modelId, prefix)) return true;
    }
    return detail::lowerAscii(baseUrl).find("api.fireworks.ai") != std::string::npos;
}

std::string modelServiceLabel(const std::string& modelId, const std::string& baseUrl) {
    const std::string provider = cloudProviderOf(modelId);
    if (!provider.empty()) return displayName(provider);
    if (isHostedModel(modelId, baseUrl)) return displayName("fireworks");
    if (baseUrl.empty() || baseUrl == kDefaultLocalUrl) return "Lemonade on this machine";
    const std::string where = hostAndPort(baseUrl);
    return where.empty() ? "The configured model server" : "The model server at " + where;
}

std::vector<std::string> switchableChatModels(const json& catalog) {
    static const std::set<std::string> notChat = {"embeddings", "image", "reranker", "reranking", "transcription",
                                                  "realtime-transcription", "tts", "audio-generation",
                                                  "voice-design", "classification", "upscaling", "3d"};
    if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) {
        throw std::runtime_error("its model list had no 'data' array");
    }
    std::vector<std::string> ids;
    for (const auto& m : catalog["data"]) {
        if (!m.is_object() || !m.contains("id") || !m["id"].is_string()) continue;
        const std::string id = m["id"].get<std::string>();
        const bool cloud = !cloudProviderOf(id).empty() || m.value("recipe", "") == "cloud";
        if (!cloud && m.contains("downloaded") && m["downloaded"].is_boolean() && !m["downloaded"].get<bool>()) continue;
        bool chat = true;
        if (m.contains("labels") && m["labels"].is_array()) {
            bool saysChat = false, saysOther = false;
            for (const auto& l : m["labels"]) {
                if (!l.is_string()) continue;
                saysChat = saysChat || l.get<std::string>() == "chat";
                saysOther = saysOther || notChat.count(l.get<std::string>()) > 0;
            }
            chat = saysChat || !saysOther;
        }
        if (chat) ids.push_back(id);
    }
    return ids;
}

void applyProvider(AgentConfig& cfg) {
    const std::string provider = detail::lowerAscii(cfg.provider);
    if (provider.empty()) return;
    const AgentConfig defaults;
    const std::string named = cloudProviderOf(cfg.modelId);

    if (provider == "lemonade") {
        if (!named.empty()) {
            throw std::invalid_argument("provider 'lemonade' is a local model, but modelId '" + cfg.modelId +
                                        "' runs on " + named + ". Set provider to '" + named + "'.");
        }
        return;
    }
    if (provider != "fireworks" && provider != "amd") {
        throw std::invalid_argument("Unknown provider '" + cfg.provider +
                                    "'. Use one of: lemonade, fireworks, amd.");
    }
    if (cfg.modelId.empty() || cfg.modelId == defaults.modelId) {
        throw std::invalid_argument("provider '" + provider + "' needs modelId, the model to run on " +
                                    displayName(provider) + ".");
    }
    if (!named.empty() && named != provider) {
        throw std::invalid_argument("modelId '" + cfg.modelId + "' names provider '" + named + "', but provider '" +
                                    provider + "' was set. Drop one of them.");
    }
    if (cfg.contextSize == defaults.contextSize) cfg.contextSize = kHostedContextSize;

    if (provider == "amd") {
        // Lemonade holds the gateway key; the id prefix is what routes the call.
        if (named.empty()) cfg.modelId = "amd." + cfg.modelId;
        return;
    }

    // Fireworks' own endpoint takes the bare account path, not Lemonade's prefixed id.
    if (!named.empty()) cfg.modelId = cfg.modelId.substr(cfg.modelId.find('.') + 1);
    cfg.baseUrl = kFireworksBaseUrl;
    if (cfg.nativeToolCalls == NativeToolCalls::Auto) cfg.nativeToolCalls = NativeToolCalls::Always;
    if (cfg.apiKey.empty()) {
        if (cfg.apiKeyEnv.empty()) cfg.apiKeyEnv = "FIREWORKS_API_KEY";
        if (getEnvVar(cfg.apiKeyEnv.c_str()).empty()) {
            throw HostedProviderError("Fireworks AI has no key, so '" + cfg.modelId + "' cannot run. Set " +
                                      cfg.apiKeyEnv + " before starting the agent, or set AgentConfig::apiKey.");
        }
    }
}

}  // namespace gaia
