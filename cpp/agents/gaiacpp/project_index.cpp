// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#include "project_index.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <future>
#include <iostream>
#include <stdexcept>

#include <gaia/lemonade_client.h>
#include <gaia/workspace.h>

#include "settings.h"
#include "skill_suggester.h"
#include "text_util.h"

namespace gaia {
namespace {
bool autoIndexEnabled() {
    const auto value = detail::lowerAscii(detail::trimAllSpace(setting(Setting::ProjectMapAutoIndex)));
    if (value.empty() || value == "0" || value == "off" || value == "false" || value == "no") return false;
    if (value == "1" || value == "on" || value == "true" || value == "yes") return true;
    throw std::invalid_argument("GAIA_PROJECT_MAP_AUTO_INDEX must be 1 or 0.");
}
}  // namespace

struct ProjectIndex::Build {
    std::string root, endpoint;
    std::shared_ptr<DocumentIndex> data;
    std::shared_ptr<std::atomic<bool>> stop = std::make_shared<std::atomic<bool>>(false);
    std::shared_future<json> result;

    ~Build() {
        stop->store(true);
        if (result.valid()) result.wait();
    }
};

ProjectIndex::ProjectIndex(EmbedFunction embed, const std::string& model, size_t maxFiles, size_t maxChunks,
                           std::function<bool()> privateChat)
    : eager_(autoIndexEnabled()), maxFiles_(maxFiles), maxChunks_(maxChunks), privateChat_(std::move(privateChat)),
      manual_(std::make_shared<DocumentIndex>(std::move(embed), model, ChunkingConfig{200, 40})) {}

ProjectIndex::~ProjectIndex() = default;

bool ProjectIndex::needed(Trigger trigger) const {
    std::lock_guard<std::mutex> lock(mutex_);
    return build_ || (!cleared_ && (trigger == Trigger::Search || (trigger == Trigger::Turn && eager_)));
}

ProjectIndex::View ProjectIndex::select(Trigger trigger, const std::string& trustedRoot, const AgentConfig& cfg,
                                       const std::shared_ptr<const Workspace>& scope) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (build_ && (build_->root != trustedRoot || build_->endpoint != cfg.baseUrl || privateChat_())) build_.reset();
    if (!build_ && (cleared_ || trustedRoot.empty() || privateChat_() || trigger == Trigger::Inspect ||
                    (trigger == Trigger::Turn && !eager_) || !manual_->files().empty())) return {manual_, {}};
    if (!build_) {
        const auto model = manual_->embeddingModel();
        auto job = std::make_unique<Build>();
        job->root = trustedRoot;
        job->endpoint = cfg.baseUrl;
        // The worker owns everything it can call. In particular the host
        // cancellation callback may have died before the agent is destroyed.
        const auto abort = [stop = job->stop, privacy = privateChat_] { return stop->load() || privacy(); };
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::minutes(2);
        const auto stop = [abort, deadline] { return abort() || std::chrono::steady_clock::now() >= deadline; };
        std::shared_ptr<LemonadeClient> client;
        const auto selected = std::make_shared<std::string>();
        EmbedFunction embed;
        if (!model.empty()) {
            // Never share a mutable client with the agent or the document tools.
            client = std::make_shared<LemonadeClient>();
            client->setBaseUrl(cfg.baseUrl);
            client->setApiKey(resolveApiKey(cfg), cfg.apiKeyHeader);
            client->setAbortCheck(stop);
            embed = [client, selected](const std::vector<std::string>& input) {
                if (selected->empty()) throw std::runtime_error("A local embedding model is required.");
                return client->embeddings(*selected, input);
            };
        }
        job->data = std::make_shared<DocumentIndex>(std::move(embed), model, ChunkingConfig{200, 40});
        job->data->setCapacity(maxFiles_ ? maxFiles_ : 2000, maxChunks_ ? maxChunks_ : 20000);
        auto build = [data = job->data, url = cfg.baseUrl, trustedRoot, scope, client, model, selected,
                      abort, stop]() -> json {
            std::vector<std::string> failures;
            DirectoryIndexReport report;
            try {
                if (client) {
                    if (!isLoopbackUrl(url))
                        throw std::runtime_error("Automatic code embeddings require a local endpoint.");
                    *selected = localEmbeddingModel(*client, url, model);
                    if (selected->empty()) throw std::runtime_error("No installed local embedding model named " + model);
                }
                const auto check = [&scope](const std::string& file) {
                    return scope ? scope->checkPath(file) : std::string{};
                };
                size_t evicted = 0;
                const size_t count = data->indexDirectoryChecked(trustedRoot, &failures, stop, &report, check, &evicted);
                const bool partial = report.stopped || evicted || !failures.empty();
                const char* state = !count ? "error" : partial ? "partial" : "complete";
                json out{{"state", state}, {"files_found", report.filesFound}, {"files_attempted", report.filesAttempted}};
                if (report.stopped) out["error"] = abort() ? "Indexing cancelled." : "Background indexing timed out.";
                else if (!failures.empty()) out["error"] = failures.front();
                else if (!count) out["error"] = "No source files found.";
                else if (evicted) out["error"] = "Index capacity reached. Only the retained files can be searched.";
                if (evicted) out["evicted_files"] = evicted;
                if (!failures.empty()) out["failed_files"] = failures.size();
                if (out.contains("error")) std::cerr << "gaiacpp: code index: " << out.at("error") << std::endl;
                return out;
            } catch (const std::exception& e) {
                std::cerr << "gaiacpp: code index: " << e.what() << std::endl;
                return {{"state", "error"}, {"error", e.what()}};
            }
        };
        job->result = std::async(std::launch::async, std::move(build)).share();
        build_ = std::move(job);
    }
    // A small project can answer the first search. A large one must not
    // keep other tools or cancellation waiting behind a long embedding pass.
    const auto wait = std::chrono::milliseconds(trigger == Trigger::Search ? 500 : 0);
    if (build_->result.wait_for(wait) != std::future_status::ready)
        return {build_->data, {{"state", "indexing"}}};
    return {build_->data, build_->result.get()};
}

std::vector<DocumentHit> ProjectIndex::View::query(const std::string& text, size_t k, const std::string& filter,
                                                   const AgentConfig& cfg,
                                                   const std::function<bool()>& cancelled) const {
    if (!background.is_object() || !index->usesEmbeddings()) return index->query(text, k, filter);
    // Stop and the turn budget apply to this search. The background job
    // must never capture a host cancellation callback or a chat's lifetime.
    return index->queryWithEmbedder(text, k, filter, [&](const std::vector<std::string>& input) {
        LemonadeClient client;
        client.setAbortCheck(cancelled);
        client.setBaseUrl(cfg.baseUrl);
        client.setApiKey(resolveApiKey(cfg), cfg.apiKeyHeader);
        const auto local = localEmbeddingModel(client, cfg.baseUrl, index->embeddingModel());
        if (local.empty()) throw std::runtime_error("A local embedding model is required for code search.");
        return client.embeddings(local, input);
    });
}

void ProjectIndex::cancelBackground() {
    std::lock_guard<std::mutex> lock(mutex_);
    build_.reset();
}

std::shared_ptr<DocumentIndex> ProjectIndex::manual() {
    std::lock_guard<std::mutex> lock(mutex_);
    build_.reset();
    cleared_ = true;
    return manual_;
}

size_t ProjectIndex::clear() {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto data = build_ ? build_->data : manual_;
    build_.reset();
    cleared_ = true;
    const auto count = data->files().size();
    data->clear();
    return count;
}

}  // namespace gaia
