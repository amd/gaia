// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/hosted_models.h"

#include <set>
#include <utility>

#include "gaia/local_only.h"
#include "catalog_cloud.h"
#include "text_util.h"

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
    return !cloudServerName(baseUrl).empty();
}

std::string modelServiceLabel(const std::string& modelId, const std::string& baseUrl) {
    const std::string server = cloudServerName(baseUrl);
    if (!server.empty()) return server == "Fireworks" ? displayName("fireworks") : server;
    const std::string provider = cloudProviderOf(modelId);
    if (!provider.empty()) return displayName(provider);
    if (isHostedModel(modelId, baseUrl)) return displayName("fireworks");
    if (baseUrl.empty() || baseUrl == kDefaultLocalUrl) return "Lemonade on this machine";
    const std::string where = hostAndPort(baseUrl);
    return where.empty() ? "The configured model server" : "The model server at " + where;
}

std::vector<std::string> switchableChatModels(const json& catalog) {
    // The same labels as NON_CHAT_LABELS in src/gaia/installer/model_choice.py, pinned by a test.
    static const std::set<std::string> notChat = {"embeddings", "embedding", "image", "reranker", "reranking",
                                                  "audio", "transcription", "realtime-transcription", "tts", "stt",
                                                  "audio-generation", "voice-design", "classification", "upscaling",
                                                  "3d", "video", "image-to-video"};
    if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) {
        throw std::runtime_error("its model list had no 'data' array");
    }
    std::vector<std::string> ids;
    for (const auto& m : catalog["data"]) {
        if (!m.is_object() || !m.contains("id") || !m["id"].is_string()) continue;
        const std::string id = m["id"].get<std::string>();
        if (id.empty()) continue;
        const bool cloud = isHostedModel(id, "") || detail::catalogCloud(m);
        if (!cloud && m.contains("downloaded") && m["downloaded"].is_boolean() && !m["downloaded"].get<bool>()) continue;
        bool chat = true;
        if (m.contains("labels") && m["labels"].is_array()) {
            bool saysChat = false, saysOther = false, oneMessageOnly = false;
            for (const auto& l : m["labels"]) {
                if (!l.is_string()) continue;
                saysChat = saysChat || l.get<std::string>() == "chat";
                saysOther = saysOther || notChat.count(l.get<std::string>()) > 0;
                oneMessageOnly = oneMessageOnly || l.get<std::string>() == "single-turn";
            }
            chat = !oneMessageOnly && (saysChat || !saysOther);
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
    const std::string server = cloudServerName(cfg.baseUrl);
    if (provider == "fireworks" && !cfg.baseUrl.empty() && server != "Fireworks" &&
        (!server.empty() || (!isLoopbackUrl(cfg.baseUrl) && (!cfg.apiKey.empty() || !cfg.apiKeyEnv.empty())))) {
        throw std::invalid_argument("provider 'fireworks' conflicts with the configured endpoint. "
                                    "Use the Fireworks endpoint and a key for that service.");
    }
    if (isHostedModel(cfg.modelId, cfg.baseUrl) && provider == "lemonade") {
        throw std::invalid_argument("provider 'lemonade' needs a local model and endpoint.");
    }
    if (provider == "amd" && (!server.empty() || startsWith(cfg.modelId, "accounts/fireworks/"))) {
        throw std::invalid_argument("provider 'amd' needs a Lemonade endpoint and an AMD model.");
    }

    if (provider == "lemonade") return;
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
    std::string keyEnv = cfg.apiKeyEnv;
    if (provider == "fireworks" && cfg.apiKey.empty()) {
        if (keyEnv.empty()) keyEnv = "FIREWORKS_API_KEY";
        if (getEnvVar(keyEnv.c_str()).empty()) {
            throw HostedProviderError("Fireworks AI has no key, so '" + cfg.modelId + "' cannot run. Set " +
                                      keyEnv + " before starting the agent, or set AgentConfig::apiKey.");
        }
    }
    if (!cfg.contextSizeChosen && cfg.contextSize == defaults.contextSize) cfg.contextSize = kHostedContextSize;

    if (provider == "amd") {
        // Lemonade holds the gateway key; the id prefix is what routes the call.
        if (named.empty()) cfg.modelId = "amd." + cfg.modelId;
        return;
    }

    // Fireworks' own endpoint takes the bare account path, not Lemonade's prefixed id.
    if (!named.empty()) cfg.modelId = cfg.modelId.substr(cfg.modelId.find('.') + 1);
    cfg.baseUrl = kFireworksBaseUrl;
    if (cfg.nativeToolCalls == NativeToolCalls::Auto) cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.apiKeyEnv = std::move(keyEnv);
}

}  // namespace gaia
