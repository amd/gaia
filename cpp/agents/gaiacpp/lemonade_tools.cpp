// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "lemonade_tools.h"

#include <algorithm>
#include <cmath>
#include <set>
#include <stdexcept>

#include "server_url.h"

namespace gaia {

namespace {

constexpr int kLoadTimeoutSec = 1800;
constexpr double kHardwareWaitSec = 4;  // the approval card waits on this

std::string text(const json& entry, const char* key) {
    const auto found = entry.find(key);
    return found != entry.end() && found->is_string() ? found->get<std::string>() : std::string();
}

bool isCollection(const json& model) { return text(model, "recipe").rfind("collection.", 0) == 0; }
bool isDownloaded(const json& model) {
    const auto found = model.find("downloaded");
    return found != model.end() && found->is_boolean() && found->get<bool>();
}

// The pool Lemonade counts a model in, named as /health's max_models names it.
std::string poolOf(const json& model) {
    std::set<std::string> labels;
    if (const auto found = model.find("labels"); found != model.end() && found->is_array()) {
        for (const auto& label : *found) {
            if (label.is_string()) labels.insert(label.get<std::string>());
        }
    }
    if (labels.count("chat")) return "llm";  // an omni model also hears
    for (const auto& [label, pool] : {std::pair<const char*, const char*>{"embeddings", "embedding"},
                                      {"reranking", "reranking"},
                                      {"transcription", "transcription"},
                                      {"image", "image"},
                                      {"tts", "tts"},
                                      {"classification", "classification"}}) {
        if (labels.count(label)) return pool;
    }
    return text(model, "recipe") == "sd-cpp" ? "image" : "llm";  // an upscaler has neither label
}

const json* findModel(const json& models, const std::string& name) {
    for (const auto& model : models) {
        if (model.is_object() && modelIdsMatch(text(model, "id"), name)) return &model;
    }
    return nullptr;
}

std::vector<json> loadedModels(const json& health) {
    std::vector<json> out;
    const auto loaded = health.find("all_models_loaded");
    if (loaded == health.end() || !loaded->is_array()) return out;
    for (const auto& entry : *loaded) {
        if (entry.is_object()) out.push_back(entry);
    }
    return out;
}

bool hasDiscreteGpu(const json& hardware) {
    const auto devices = hardware.find("devices");
    if (devices == hardware.end() || !devices->is_object()) return false;
    for (const char* key : {"amd_dgpu", "amd_gpu", "nvidia_gpu"}) {
        const auto found = devices->find(key);
        if (found == devices->end()) continue;
        for (const auto& gpu : found->is_array() ? *found : json::array({*found})) {
            if (gpu.is_object() && gpu.value("available", true) && !gpu.value("integrated", false)) return true;
        }
    }
    return false;
}

std::string gb(double value) {
    const std::string tenths = std::to_string(std::llround(value * 10));
    return (tenths.size() > 1 ? tenths.substr(0, tenths.size() - 1) : "0") + "." + tenths.back() + " GB";
}

json refused(const std::string& why, const std::string& hint) {
    return {{"status", "error"}, {"error", why}, {"executed", false}, {"hint", hint}};
}

struct Server {
    json health;
    json models;  // the whole catalogue, downloaded or not
};

Server readServer(LemonadeClient& client) {
    const std::string& url = client.baseUrl();
    static const std::string kApi = "/api/v1";
    if (url.size() < kApi.size() || url.compare(url.size() - kApi.size(), kApi.size(), kApi) != 0) {
        throw std::runtime_error("GAIA is not connected to a Lemonade server here (its address would end in /api/v1).");
    }
    LemonadeHealth health = client.healthCheck();
    if (!health.running) throw std::runtime_error("The model server at " + client.displayUrl() + " did not answer: " + health.error);
    Server server{std::move(health.raw), client.listModels(/*showAll=*/true).value("data", json::array())};
    if (!server.health.contains("all_models_loaded") || !server.models.is_array()) {
        throw std::runtime_error("The server at " + client.displayUrl() + " does not say which models it holds, so it "
                                 "is not a Lemonade server GAIA can read.");
    }
    return server;
}

json infoOf(LemonadeClient& client) {
    const Server server = readServer(client);
    json loaded = json::array();
    for (const auto& entry : loadedModels(server.health)) {
        json row = {{"name", text(entry, "model_name")}, {"type", text(entry, "type")}};
        if (text(entry, "recipe") == "cloud") {
            row["runs_in"] = "cloud";
        } else {
            row["device"] = text(entry, "device");
            if (const int window = loadedContextSize(entry); window > 0) row["context_tokens"] = window;
        }
        loaded.push_back(std::move(row));
    }
    json downloaded = json::array(), collections = json::array();
    int cloud = 0;
    for (const auto& model : server.models) {
        if (!model.is_object()) continue;
        if (isCollection(model)) {
            collections.push_back({{"name", text(model, "id")},
                                   {"models", model.value("components", json::array())},
                                   {"downloaded", isDownloaded(model)}});
        } else if (text(model, "recipe") == "cloud") {
            ++cloud;
        } else if (isDownloaded(model)) {
            json row = {{"name", text(model, "id")}, {"type", poolOf(model)}};
            if (const auto size = model.find("size"); size != model.end() && size->is_number()) row["size_gb"] = *size;
            downloaded.push_back(std::move(row));
        }
    }
    return {{"status", "success"},
            {"server_version", text(server.health, "version")},
            {"loaded_models", loaded},
            {"downloaded_models", downloaded},
            {"cloud_models_available", cloud},
            {"collections", collections}};
}

// The model `args` names, or why it can't be used.
const json& usableModel(const Server& server, const std::string& name) {
    const json* model = findModel(server.models, name);
    if (!model) throw std::runtime_error("Lemonade lists no model called '" + name + "'.");
    const std::string id = text(*model, "id");
    if (text(*model, "recipe") == "cloud") throw std::runtime_error(id + " runs in the cloud, so it takes no memory here.");
    if (isCollection(*model)) throw std::runtime_error(id + " is a collection. Name one of its models instead.");
    // Lemonade would download it: gigabytes nobody agreed to.
    if (!isDownloaded(*model)) throw std::runtime_error(id + " is not downloaded. The user has to download it first.");
    return *model;
}

std::optional<json> checkLoad(const LemonadeHost& host, const json& args) {
    LemonadeClient& client = host.client();
    const Server server = readServer(client);
    const json& model = usableModel(server, args.value("model", ""));
    for (const auto& entry : loadedModels(server.health)) {
        if (!modelIdsMatch(text(entry, "model_name"), text(model, "id"))) continue;
        return json{{"status", "success"}, {"message", text(model, "id") + " is already in memory."}, {"executed", false}};
    }
    LemonadeLoadFacts facts{model, server.health, nullptr, isLocalServerUrl(client.baseUrl()), host.freeMemoryGb(),
                            host.chatModel()};
    try {
        facts.hardware = client.getHardwareInfo(kHardwareWaitSec);
    } catch (const std::exception&) {
        facts.hardware = nullptr;  // the refusal says so
    }
    const std::string why = lemonadeLoadRefusal(facts);
    if (why.empty()) return std::nullopt;
    return refused("Not loaded: " + why, "Tell the user why. Don't load it another way; they can switch the chat model "
                                         "or free memory in GAIA's settings.");
}

std::string collectionId(const std::string& name) {
    const std::string bare = name.rfind("user.", 0) == 0 ? name.substr(5) : name;
    const bool plain = std::all_of(bare.begin(), bare.end(), [](unsigned char c) {
        return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '-' || c == '_' || c == '.';
    });
    if (bare.empty() || bare.size() > 64 || !plain) {
        throw std::runtime_error("A collection's name is 1 to 64 letters, digits, dots, dashes or underscores.");
    }
    return "user." + bare;
}

std::vector<std::string> checkCollection(LemonadeClient& client, const json& args) {
    const Server server = readServer(client);
    const std::string id = collectionId(args.value("name", ""));
    // Lemonade would replace the entry of that name.
    if (findModel(server.models, id)) throw std::runtime_error("Lemonade already has a model or collection called " + id + ".");
    std::vector<std::string> models;
    for (const auto& name : args.value("models", json::array())) {
        if (!name.is_string()) throw std::runtime_error("`models` is a list of model names.");
        const std::string found = text(usableModel(server, name.get<std::string>()), "id");
        if (std::find(models.begin(), models.end(), found) == models.end()) models.push_back(found);
    }
    if (models.empty()) throw std::runtime_error("Name at least one downloaded model in `models`.");
    return models;
}

json loadNow(const LemonadeHost& host, const json& args) {
    if (auto stop = checkLoad(host, args)) return *stop;  // things can change while a card waits
    LemonadeClient& client = host.client();
    const std::string own = client.model();
    const json listed = client.listModels(true).value("data", json::array());
    const json* model = findModel(listed, args.value("model", ""));
    if (!model) return {{"status", "error"}, {"error", "Lemonade no longer lists a model called '" + args.value("model", "") + "'."}};
    const std::string id = text(*model, "id");
    try {
        client.loadModel(id, /*ctxSize=*/0, kLoadTimeoutSec);  // no window, so nothing is saved on the server
    } catch (const std::exception& e) {
        return {{"status", "error"},
                {"error", "Lemonade could not load " + id + ": " + e.what()},
                {"note", "Lemonade can clear its memory when a load fails. GAIA loads its own chat model again before "
                         "its next reply."}};
    }
    client.setModel(own);  // loadModel makes the model it loaded the client's own
    return {{"status", "success"}, {"message", id + " is in memory. The chat model did not change."}};
}

}  // namespace

std::string lemonadeLoadRefusal(const LemonadeLoadFacts& facts) {
    // Backends that share the machine; any other may unload everything, or be unloaded.
    static const std::set<std::string> kShares = {"llamacpp", "whispercpp", "sd-cpp", "kokoro", "moonshine"};
    static const std::set<std::string> kNpu = {"flm", "ryzenai-llm"};
    const std::string id = text(facts.model, "id"), recipe = text(facts.model, "recipe"), pool = poolOf(facts.model);
    const auto named = [&](const json& entry) {
        const std::string name = text(entry, "model_name");
        return name + (modelIdsMatch(name, facts.chatModel) ? " (the model answering this chat)" : "");
    };

    int inPool = 0;
    std::string poolNames, held;
    for (const auto& entry : loadedModels(facts.health)) {
        const std::string other = text(entry, "recipe");
        if (other == "cloud") continue;
        held = named(entry);
        const bool onNpu = text(entry, "device").find("npu") != std::string::npos;
        if (!kShares.count(recipe) || (!kShares.count(other) && !kNpu.count(other)) || (onNpu && recipe == "whispercpp")) {
            return id + " (" + recipe + ") may not share this PC with " + held + " (" + other + "), so Lemonade could unload " + held + ".";
        }
        if (text(entry, "type") == pool) {
            ++inPool;
            poolNames += (poolNames.empty() ? "" : ", ") + held;
        }
    }
    int limit = 1;
    if (const auto limits = facts.health.find("max_models"); limits != facts.health.end() && limits->is_object()) {
        if (const auto found = limits->find(pool); found != limits->end() && found->is_number_integer()) limit = found->get<int>();
    }
    if (limit >= 0 && inPool >= limit && inPool > 0) {
        return "Lemonade keeps " + std::to_string(limit) + " model" + (limit == 1 ? "" : "s") + " of this kind (" + pool +
               ") in memory, so it would unload " + poolNames + ".";
    }

    const std::string risk = held.empty() ? "." : ", and Lemonade clears its memory, " + held + " included, when a load fails.";
    if (!held.empty()) {
        if (!facts.thisPc) return "the model server is on another machine, so GAIA can't tell whether it has room" + risk;
        if (!facts.hardware.is_object()) return "GAIA could not read this PC's hardware to tell whether there is room" + risk;
        if (hasDiscreteGpu(facts.hardware)) return "GAIA can't tell how much of the graphics card's memory is free" + risk;
    }
    const auto size = facts.model.find("size");
    if (!facts.thisPc || hasDiscreteGpu(facts.hardware)) return "";
    if (!facts.freeGb || size == facts.model.end() || !size->is_number()) {
        return held.empty() ? "" : "GAIA can't tell whether " + id + " fits in the free memory" + risk;
    }
    // Weights, working buffers and a conversation window.
    const double needed = size->get<double>() * 1.25 + 4;
    if (needed <= *facts.freeGb) return "";
    return id + " needs about " + gb(needed) + " and " + gb(*facts.freeGb) + " is free" + risk;
}

std::optional<json> lemonadePreCheck(const LemonadeHost& host, const std::string& tool, const json& args) {
    if (tool != "lemonade_load" && tool != "lemonade_make_collection") return std::nullopt;
    try {
        if (tool == "lemonade_load") return checkLoad(host, args);
        checkCollection(host.client(), args);
        return std::nullopt;
    } catch (const std::exception& e) {
        return refused(e.what(), "lemonade_models lists the models and collections there are.");
    }
}

std::vector<ToolInfo> lemonadeTools(LemonadeHost host) {
    ToolInfo info;
    info.name = "lemonade_models";
    info.description =
        "Read the local AI model server (Lemonade): its version, which AI models are loaded in memory and with what "
        "context window, which are downloaded, and its model collections. Changes nothing.";
    info.policy = ToolPolicy::ALLOW;
    info.usesWorkingFolder = false;
    info.callback = [host](const json&) -> json {
        try {
            return infoOf(host.client());
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };

    ToolInfo load;
    load.name = "lemonade_load";
    load.description =
        "Load one downloaded AI model into the memory of the local model server (Lemonade), so its first use is fast. "
        "Refused when it could push out a model already in memory. It does not change the chat model.";
    load.parameters = {{"model", ToolParamType::STRING, true, "The model's name, as lemonade_models lists it."}};
    load.policy = ToolPolicy::CONFIRM;
    load.usesWorkingFolder = false;
    load.callback = [host](const json& args) -> json {
        try {
            return loadNow(host, args);
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };

    ToolInfo group;
    group.name = "lemonade_make_collection";
    group.description =
        "Create a model collection in the local model server (Lemonade): a named group of downloaded AI models it "
        "lists as one. Downloads and loads nothing.";
    group.parameters = {{"name", ToolParamType::STRING, true, "A new name: letters, digits, dots, dashes, underscores."},
                        {"models", ToolParamType::ARRAY, true, "The downloaded models in it, as lemonade_models lists them.",
                         json{{"type", "array"}, {"items", {{"type", "string"}}}}}};
    group.policy = ToolPolicy::CONFIRM;
    group.usesWorkingFolder = false;
    group.callback = [host](const json& args) -> json {
        try {
            LemonadeClient& client = host.client();
            const std::vector<std::string> models = checkCollection(client, args);
            const std::string id = collectionId(args.value("name", ""));
            client.registerCollection(id, models);
            return {{"status", "success"}, {"name", id}, {"models", models}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    return {info, load, group};
}

}  // namespace gaia
