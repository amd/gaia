// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// One answer to "who serves this model", and AgentConfig::provider.

#include <gtest/gtest.h>

#include <gaia/hosted_models.h>
#include <gaia/types.h>

#include <cstdlib>
#include <string>

using namespace gaia;

namespace {

void setEnv(const char* name, const char* value) {
#ifdef _WIN32
    _putenv_s(name, value ? value : "");
#else
    if (value) setenv(name, value, 1);
    else unsetenv(name);
#endif
}

struct EnvGuard {
    std::string name, saved;
    bool had;
    EnvGuard(const char* n, const char* value) : name(n) {
        const char* old = std::getenv(n);
        had = old != nullptr;
        if (had) saved = old;
        setEnv(n, value);
    }
    ~EnvGuard() { setEnv(name.c_str(), had ? saved.c_str() : nullptr); }
};

AgentConfig hosted(const std::string& provider, const std::string& model) {
    AgentConfig cfg;
    cfg.provider = provider;
    cfg.modelId = model;
    return cfg;
}

}  // namespace

TEST(HostedModels, CloudProviderIsReadOffTheLemonadePrefix) {
    EXPECT_EQ(cloudProviderOf("fireworks.accounts/fireworks/models/glm-4p6"), "fireworks");
    EXPECT_EQ(cloudProviderOf("amd.Llama-3.3-70B"), "amd");
    EXPECT_EQ(cloudProviderOf("Gemma-4-E4B-it-GGUF"), "");
    EXPECT_EQ(cloudProviderOf("user.my-finetune-GGUF"), "");
    EXPECT_EQ(cloudProviderOf("Qwen3-4B-v0.2-GGUF"), "");
    EXPECT_EQ(cloudProviderOf("fireworks."), "");
}

TEST(HostedModels, ADirectFireworksEndpointIsHostedToo) {
    EXPECT_TRUE(isHostedModel("accounts/fireworks/models/glm-4p6", "http://localhost:13305/api/v1"));
    EXPECT_TRUE(isHostedModel("anything", "https://API.fireworks.ai/inference/v1"));
    EXPECT_TRUE(isHostedModel("amd.Llama-3.3-70B", "http://localhost:13305/api/v1"));
    EXPECT_FALSE(isHostedModel("Gemma-4-E4B-it-GGUF", "http://localhost:13305/api/v1"));
}

TEST(HostedModels, TheServiceLabelNamesTheProviderOrTheServer) {
    EXPECT_EQ(modelServiceLabel("fireworks.glm-4p6", "http://localhost:13305/api/v1"), "Fireworks AI");
    EXPECT_EQ(modelServiceLabel("amd.Llama-3.3-70B", "http://localhost:13305/api/v1"), "AMD LLM Gateway");
    EXPECT_EQ(modelServiceLabel("accounts/fireworks/models/x", kFireworksBaseUrl), "Fireworks AI");
    EXPECT_EQ(modelServiceLabel("Gemma-4-E4B-it-GGUF", "http://localhost:13305/api/v1"), "Lemonade on this machine");
}

TEST(HostedModels, AServerTheCallerChoseIsNamedWithoutItsCredentials) {
    EXPECT_EQ(modelServiceLabel("gpt-oss-20b", "http://user:secret@192.168.1.20:8080/v1?key=k"),
              "The model server at 192.168.1.20:8080");
    EXPECT_EQ(modelServiceLabel("gpt-oss-20b", "http://127.0.0.1:9000/api/v1"), "The model server at 127.0.0.1:9000");
}

TEST(HostedModels, SwitchableModelsAreDownloadedChatModelsAndCloudOnes) {
    const json catalog = json::parse(R"({"data":[
        {"id":"Gemma-4-E4B-it-GGUF","downloaded":true,"labels":["chat","vision"]},
        {"id":"Qwen3.5-4B-GGUF","downloaded":false,"labels":["chat"]},
        {"id":"embeddinggemma-300m-GGUF","downloaded":true,"labels":["embeddings"]},
        {"id":"Whisper-Large-v3-Turbo","downloaded":true,"labels":["transcription"]},
        {"id":"omni","downloaded":true,"labels":["chat","transcription"]},
        {"id":"unlabelled-GGUF","downloaded":true},
        {"id":"fireworks.glm-4p6","downloaded":false,"labels":["chat"]},
        {"id":"custom.x","recipe":"cloud","downloaded":false},
        {"not":"a model"}
    ]})");
    const std::vector<std::string> expected = {"Gemma-4-E4B-it-GGUF", "omni", "unlabelled-GGUF", "fireworks.glm-4p6",
                                               "custom.x"};
    EXPECT_EQ(switchableChatModels(catalog), expected);
}

TEST(HostedModels, ACatalogWithoutDataIsAnError) {
    EXPECT_THROW(switchableChatModels(json::object()), std::runtime_error);
    EXPECT_THROW(switchableChatModels(json::array()), std::runtime_error);
}

TEST(ApplyProvider, NoProviderChangesNothing) {
    AgentConfig cfg;
    const std::string before = cfg.toJson().dump();
    applyProvider(cfg);
    EXPECT_EQ(cfg.toJson().dump(), before);
}

TEST(ApplyProvider, FireworksSetsTheEndpointKeyVariableWindowAndToolProtocol) {
    EnvGuard key("FIREWORKS_API_KEY", "fw_test");
    AgentConfig cfg = hosted("fireworks", "accounts/fireworks/models/glm-4p6");
    applyProvider(cfg);
    EXPECT_EQ(cfg.baseUrl, kFireworksBaseUrl);
    EXPECT_EQ(cfg.apiKeyEnv, "FIREWORKS_API_KEY");
    EXPECT_EQ(cfg.contextSize, kHostedContextSize);
    EXPECT_EQ(cfg.nativeToolCalls, NativeToolCalls::Always);
    EXPECT_EQ(cfg.modelId, "accounts/fireworks/models/glm-4p6");
}

TEST(ApplyProvider, FireworksTakesTheBarePathNotLemonadesPrefixedId) {
    EnvGuard key("FIREWORKS_API_KEY", "fw_test");
    AgentConfig cfg = hosted("Fireworks", "fireworks.accounts/fireworks/models/glm-4p6");
    applyProvider(cfg);
    EXPECT_EQ(cfg.modelId, "accounts/fireworks/models/glm-4p6");
}

TEST(ApplyProvider, FireworksWithoutAKeyThrowsNamingTheVariable) {
    EnvGuard key("FIREWORKS_API_KEY", nullptr);
    AgentConfig cfg = hosted("fireworks", "accounts/fireworks/models/glm-4p6");
    try {
        applyProvider(cfg);
        FAIL() << "expected HostedProviderError";
    } catch (const HostedProviderError& e) {
        EXPECT_NE(std::string(e.what()).find("FIREWORKS_API_KEY"), std::string::npos) << e.what();
        EXPECT_NE(std::string(e.what()).find("accounts/fireworks/models/glm-4p6"), std::string::npos) << e.what();
    }
}

TEST(ApplyProvider, AConfiguredKeyOrWindowIsKept) {
    EnvGuard key("FIREWORKS_API_KEY", nullptr);
    AgentConfig cfg = hosted("fireworks", "accounts/fireworks/models/glm-4p6");
    cfg.apiKey = "fw_inline";
    cfg.contextSize = 32768;
    cfg.nativeToolCalls = NativeToolCalls::Never;
    applyProvider(cfg);
    EXPECT_TRUE(cfg.apiKeyEnv.empty());
    EXPECT_EQ(cfg.contextSize, 32768);
    EXPECT_EQ(cfg.nativeToolCalls, NativeToolCalls::Never);
}

TEST(ApplyProvider, AmdRoutesThroughLemonadeByIdPrefix) {
    AgentConfig cfg = hosted("amd", "Llama-3.3-70B");
    const std::string url = cfg.baseUrl;
    applyProvider(cfg);
    EXPECT_EQ(cfg.modelId, "amd.Llama-3.3-70B");
    EXPECT_EQ(cfg.baseUrl, url);
    EXPECT_EQ(cfg.contextSize, kHostedContextSize);

    AgentConfig prefixed = hosted("amd", "amd.Llama-3.3-70B");
    applyProvider(prefixed);
    EXPECT_EQ(prefixed.modelId, "amd.Llama-3.3-70B");
}

TEST(ApplyProvider, BadChoicesFailBeforeAnythingRuns) {
    AgentConfig unknown = hosted("mystery", "m");
    EXPECT_THROW(applyProvider(unknown), std::invalid_argument);

    AgentConfig noModel;
    noModel.provider = "fireworks";
    EXPECT_THROW(applyProvider(noModel), std::invalid_argument);

    AgentConfig crossed = hosted("fireworks", "amd.Llama-3.3-70B");
    EXPECT_THROW(applyProvider(crossed), std::invalid_argument);

    AgentConfig localWithCloudId = hosted("lemonade", "fireworks.glm-4p6");
    EXPECT_THROW(applyProvider(localWithCloudId), std::invalid_argument);
}

TEST(ApplyProvider, LemonadeWithALocalModelIsLeftAlone) {
    AgentConfig cfg = hosted("lemonade", "Qwen3.5-4B-GGUF");
    const std::string url = cfg.baseUrl;
    applyProvider(cfg);
    EXPECT_EQ(cfg.modelId, "Qwen3.5-4B-GGUF");
    EXPECT_EQ(cfg.baseUrl, url);
}

TEST(AgentConfigProvider, RoundTripsThroughJson) {
    AgentConfig cfg = hosted("amd", "amd.Llama-3.3-70B");
    EXPECT_EQ(AgentConfig::fromJson(cfg.toJson()).provider, "amd");
    EXPECT_TRUE(AgentConfig::fromJson(json::object()).provider.empty());
}

TEST(AgentConfigDefaults, TheDefaultModelIsTheOneGaiaInstalls) {
    EXPECT_EQ(AgentConfig().modelId, std::string(kDefaultChatModel));
    EXPECT_EQ(std::string(kDefaultChatModel), "Gemma-4-E4B-it-GGUF");
}
