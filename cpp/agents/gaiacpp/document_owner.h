// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include "gaia_agent.h"
#include "gaia_setup.h"
#include "skill_suggester.h"
#include "document_grant.h"

namespace gaia::detail {

// One immutable binding, including the effective authentication used by
// GaiaAgent. Only its generation number leaves the owner. Never log the key.
class DocumentProvider {
public:
    // The authenticated host first resolves its running server without
    // starting one. Use the existing catalogue checks, never a model load.
    static DocumentProvider local(const AgentConfig& cfg, const ServerOrigin& origin, bool shared,
                                  const GaiaAgent::Options& options, uint64_t runtime,
                                  const DocumentCoordinator::Stop& stop = {}) {
        DocumentProvider result(cfg, origin, shared, options, runtime);
        LemonadeClient probe(result.url_);
        probe.setApiKey(result.key_, result.header_);
        if (stop) probe.setAbortCheck(stop);
        const auto wanted = options.embeddingModel.empty() ? savedEmbeddingModel() : options.embeddingModel;
        try {
            result.model_ = localEmbeddingModel(probe, result.url_, wanted);
        } catch (const std::exception&) {
            if (stop && stop()) throw std::runtime_error("Document preparation cancelled.");
            throw std::runtime_error("Cannot verify local embedding models. Check the model server and try again.");
        }
        if (result.model_.empty())
            throw std::runtime_error("Document search requires a downloaded local embedding model.");
        return result;
    }

    // Only for a host which selected a keyword index. A failed lookup,
    // unavailable server or rejected local recipe never selects this mode.
    static DocumentProvider keywords(const AgentConfig& cfg, const ServerOrigin& origin, bool shared,
                                     const GaiaAgent::Options& options, uint64_t runtime) {
        if (!options.embeddingModel.empty())
            throw std::invalid_argument("An embedding model was selected for this document index.");
        return DocumentProvider(cfg, origin, shared, options, runtime);
    }

    // The sidecar has already checked this turn's catalogue. Never use a
    // request field for the selected ID or probe a second time during a join.
    static DocumentProvider fromCatalogue(const AgentConfig& cfg, const ServerOrigin& origin, bool shared,
                                           const GaiaAgent::Options& options, uint64_t runtime,
                                           const std::string& wanted) {
        DocumentProvider result(cfg, origin, shared, options, runtime);
        result.model_ = options.embeddingModel;
        result.wanted_ = wanted;
        return result;
    }

    const std::string& embeddingModel() const { return model_; }

    bool matches(const AgentConfig& cfg, const ServerOrigin& origin, bool shared, GaiaAgent::Options options,
                 uint64_t runtime, const std::string& wanted) const {
        options.embeddingModel = model_;
        return *this == fromCatalogue(cfg, origin, shared, options, runtime, wanted);
    }

private:
    friend class DocumentOwner;
    std::string url_, key_, header_, model_, wanted_;
    ServerOrigin origin_;
    bool external_, shared_;
    ChunkingConfig chunks_;
    bool retain_;
    size_t capacity_;
    uint64_t runtime_;

    DocumentProvider(const AgentConfig& cfg, const ServerOrigin& origin, bool shared,
                     const GaiaAgent::Options& options, uint64_t runtime)
        : header_(cfg.apiKeyHeader), origin_(origin), external_(cfg.usersServer), shared_(shared),
          chunks_(options.documentChunks()), retain_(options.retainDocumentText()),
          capacity_(options.maxTotalChunks), runtime_(runtime) {
        if (!options.documents || options.documentsOff || !isLoopbackUrl(cfg.baseUrl) ||
            origin.source == ServerSource::GaiaStopped)
            throw std::invalid_argument("Document preparation needs document access and a running local server.");
        url_ = LemonadeClient(cfg.baseUrl).baseUrl();
        key_ = resolveApiKey(cfg);
    }

    auto identity() const {
        return std::tie(url_, key_, header_, origin_.source, origin_.label, origin_.keyVar, origin_.gaiaKey,
                        origin_.envUrlOverridden, external_, shared_, model_, wanted_, chunks_.chunkSize,
                        chunks_.chunkOverlap, retain_, capacity_, runtime_);
    }

    bool operator==(const DocumentProvider& other) const { return identity() == other.identity(); }

    static EmbedFunction embedder(const std::shared_ptr<const DocumentProvider>& provider) {
        if (provider->model_.empty()) return {};
        return [binding = std::weak_ptr<const DocumentProvider>(provider)](const auto& texts) {
            const auto p = binding.lock();
            if (!p || CommandCancelScope::requested()) throw std::runtime_error("Document preparation cancelled.");
            try {
                // Two lanes may send batches at once. Never borrow a live agent's client.
                LemonadeClient client(p->url_);
                client.setApiKey(p->key_, p->header_);
                client.setAbortCheck([] { return CommandCancelScope::requested(); });
                return client.embeddings(p->model_, texts);
            } catch (const std::exception&) {
                // A server error can include request details or passage text.
                if (CommandCancelScope::requested()) throw std::runtime_error("Document preparation cancelled.");
                throw std::runtime_error("Could not embed the document. Check the selected local embedding model.");
            }
        };
    }
};

// One per authenticated desktop host. Sessions hold generation numbers, not
// providers or upload tickets. The host must outlive its calls and turn guards.
// The worker's permission check must own its state, never prompt or capture a
// live agent, and leave configuration changes to the host thread.
class DocumentOwner {
    using Queue = DocumentCoordinator;
    using Upload = LibraryUpload;
    using State = Queue::State;

public:
    using Reference = Upload::Reference;
    using Status = Upload::Status;
    using Resolve = std::function<DocumentProvider()>;
    enum class Lifetime { Generation, AppLease };
    struct Full : std::runtime_error { using std::runtime_error::runtime_error; };

    explicit DocumentOwner(Queue::Check allowed, Queue::Limits limits = {}, Lifetime lifetime = Lifetime::Generation)
        : allowed_(std::move(allowed)), limits_(limits), lifetime_(lifetime) {
        if (!allowed_) throw std::invalid_argument("Check access before preparing library documents.");
    }
    ~DocumentOwner() { disable(); }

    class Turn {
    public:
        explicit Turn(DocumentOwner& owner) : owner_(owner) {
            std::lock_guard<std::mutex> lock(owner_.mu_);
            if (owner_.active_ && !owner_.turns_) owner_.active_->pause.emplace(owner_.active_->queue);
            ++owner_.turns_;
        }
        ~Turn() {
            std::lock_guard<std::mutex> lock(owner_.mu_);
            if (--owner_.turns_ == 0 && owner_.active_) owner_.active_->pause.reset();
        }
        Turn(const Turn&) = delete;
        Turn& operator=(const Turn&) = delete;

    private:
        DocumentOwner& owner_;
    };

    // Number catalogue reads before I/O. Requests for the same configured
    // alias can observe different installed models and return out of order.
    uint64_t beginProbe() { return ++probeSerial_; }

    // Resolve only on a host refresh, never on a status poll or worker.
    // A failed current refresh retires the previous configuration as well.
    uint64_t configure(const Resolve& resolve, const std::function<bool()>& stillCurrent = {}, uint64_t probe = 0) {
        const Refresh refresh(*this);
        // A slow probe from a superseded request must not retire a newer
        // provider or expire uploads belonging to an unrelated chat.
        if (stillCurrent && !stillCurrent()) throw std::runtime_error("The document provider changed.");
        std::shared_ptr<const DocumentProvider> provider;
        try {
            if (resolve) provider = std::make_shared<const DocumentProvider>(resolve());
        } catch (...) {
            if (!probe || probe >= latestProbe_) {
                latestProbe_ = std::max(latestProbe_, probe);
                retire();
            }
            throw;
        }
        {
            std::lock_guard<std::mutex> lock(mu_);
            const bool same = provider && active_ && *active_->provider == *provider;
            if (probe && probe < latestProbe_ && !same)
                throw std::runtime_error("A newer catalogue selected another document model.");
            latestProbe_ = std::max(latestProbe_, probe);
            if (same) return active_->id;
        }
        retire();
        if (!provider) return 0;
        auto next = std::make_shared<Generation>(++serial_, std::move(provider), limits_);
        std::lock_guard<std::mutex> lock(mu_);
        next->entries.swap(expired_);
        if (turns_) next->pause.emplace(next->queue);
        active_ = std::move(next);
        return active_->id;
    }

    void disable() { configure({}); }

    uint64_t active(bool withEntries = false) {
        std::lock_guard<std::mutex> lock(mu_);
        return active_ && (!withEntries || !active_->entries.empty()) ? active_->id : 0;
    }

    // A provider may have changed without another upload. Check the live
    // endpoint, credentials, process and device without another catalogue call.
    bool matches(uint64_t id, const AgentConfig& cfg, const ServerOrigin& origin, bool shared,
                 GaiaAgent::Options options, uint64_t runtime, const std::string& wanted) {
        std::shared_ptr<const DocumentProvider> current;
        {
            std::lock_guard<std::mutex> lock(mu_);
            if (!active_ || active_->id != id) return false;
            current = active_->provider;
        }
        return current->matches(cfg, origin, shared, std::move(options), runtime, wanted);
    }

    void invalidate(uint64_t id) {
        const Refresh refresh(*this);
        if (id && active() == id) retire();
    }

    // The app addresses the lease even after a provider change. A poll
    // cannot admit work, and an in-progress retirement is never an ACK.
    std::optional<Status> poll(const Reference& ref, bool cancel = false) {
        std::shared_ptr<Generation> generation;
        std::shared_ptr<Entry> entry;
        {
            std::lock_guard<std::mutex> lock(mu_);
            generation = active_;
            if (!generation && refreshing_) throw std::runtime_error("Document preparation is restarting.");
            const auto& records = generation ? generation->entries : expired_;
            for (const auto& candidate : records) if (candidate->ref == ref) entry = candidate;
            if (!entry) return {};
            if (entry->expired) return Status{ref.revision, {State::Expired, ""}, true};
        }
        return inspect(generation, entry, cancel);
    }

    // A valid app cancellation can arrive while prepare is still probing
    // the catalogue. Keep the refusal in the same bounded table as admission.
    Status refusePending(const Reference& ref) {
        library_document::require(lifetime_ == Lifetime::AppLease && ref.valid());
        for (int pass = 0; ; ++pass) {
            std::shared_ptr<Entry> entry;
            std::shared_ptr<Generation> generation;
            {
                const Refresh refresh(*this);
                std::lock_guard<std::mutex> lock(mu_);
                generation = active_;
                auto& records = generation ? generation->entries : expired_;
                for (const auto& candidate : records) if (candidate->ref == ref) entry = candidate;
                if (!entry && records.size() < limits_.jobs) {
                    entry = std::make_shared<Entry>(ref);
                    entry->cancelled = true;
                    entry->starting = false;
                    records.push_back(entry);
                }
            }
            if (entry) return inspect(generation, entry, true);
            if (pass) throw Full("The document preparation queue is full.");
            reclaim(generation);
        }
    }

    Status prepare(uint64_t id, const Reference& ref) {
        const auto generation = get(id);
        return inspect(generation, obtain(generation, ref));
    }

    Status status(uint64_t id, const Reference& ref) {
        const auto generation = get(id);
        return inspect(generation, find(generation, ref));
    }

    // A completed job can exceed the idle cache budget immediately after
    // the guarded install. Only an already installed chat can keep its copy.
    bool mayKeepInstalled(uint64_t id, const Reference& ref) {
        const auto generation = get(id);
        const auto entry = find(generation, ref);
        const auto state = inspect(generation, entry).progress.state;
        std::lock_guard<std::mutex> lock(mu_);
        return active_ == generation && !entry->expired && !entry->cancelled &&
               (state == State::Ready || state == State::Expired);
    }

    Status cancel(uint64_t id, const Reference& ref) {
        const auto generation = get(id);
        return inspect(generation, find(generation, ref), true);
    }

    // Run on a host maintenance tick and under capacity pressure. Keep a
    // terminal record while its lease is valid: a delayed dispatch is never
    // an implicit retry, even if the prepared contents were already evicted.
    void sweep(uint64_t id) { reclaim(get(id)); }

    // An empty optional is the ordinary no-grant path. Once a lease has
    // matched, failures are explicit. The registered tool owns the actual
    // foreground join, with a new waiter for each selected attachment.
    std::optional<json> indexViaTool(uint64_t id, ToolRegistry& tools, DocumentIndex& target,
                                     const std::string& session, const std::string& path,
                                     const Queue::Check& receiving, const Queue::Stop& stop = {},
                                     const library_document::Row* expected = nullptr) {
        const auto generation = get(id);
        if (stop && stop()) throw std::runtime_error(cancelled);
        const auto reader = expected ? expected->reader : std::make_shared<library_document::Reader>();
        const auto ref = Upload::lookup(session, path, reader);
        get(id);  // A refresh during lookup also invalidates the ordinary index.
        if (expected) library_document::require(ref && *ref == expected->ref);
        if (!ref) return {};
        const auto entry = obtain(generation, *ref);
        std::unique_lock<std::mutex> lock(mu_);
        while (entry->starting && !entry->cancelled && generation == active_) {
            lock.unlock();
            if (stop && stop()) throw std::runtime_error(cancelled);
            lock.lock();
            if (entry->starting) changed_.wait_for(lock, std::chrono::milliseconds(25));
        }
        if (generation != active_ || entry->cancelled) throw std::runtime_error(cancelled);
        if (!entry->upload) throw std::runtime_error(library_document::unavailable);
        const auto upload = *entry->upload;
        lock.unlock();
        auto result = upload.indexViaTool(generation->queue, tools, target, session, path, receiving, stop, reader);
        get(id);  // Never return the retired provider's result to a new turn.
        return result;
    }

private:
    static constexpr auto cancelled = "Document preparation cancelled.";

    struct Entry {
        explicit Entry(Reference request) : ref(std::move(request)) {}
        const Reference ref;
        bool starting = true;
        bool expired = false;
        std::atomic<bool> cancelled{false};
        std::optional<Upload> upload;
    };

    struct Generation {
        Generation(uint64_t n, std::shared_ptr<const DocumentProvider> p, const Queue::Limits& limits)
            : id(n), provider(std::move(p)),
              queue(limits, DocumentProvider::embedder(provider), provider->model_, provider->chunks_,
                    provider->retain_, provider->capacity_) {}
        const uint64_t id;
        std::shared_ptr<const DocumentProvider> provider;
        Queue queue;
        std::optional<Queue::Turn> pause;
        std::vector<std::shared_ptr<Entry>> entries;
        std::weak_ptr<library_document::Reader> reader;
    };

    // Serialize refreshes, but hold no host lock over a catalogue request,
    // callback, publication check, waiting reader or worker shutdown.
    struct Refresh {
        DocumentOwner& owner;
        explicit Refresh(DocumentOwner& host) : owner(host) {
            std::unique_lock<std::mutex> lock(owner.mu_);
            owner.changed_.wait(lock, [&] { return !owner.refreshing_; });
            owner.refreshing_ = true;
        }
        ~Refresh() {
            std::lock_guard<std::mutex> lock(owner.mu_);
            owner.refreshing_ = false;
            owner.changed_.notify_all();
        }
    };

    // No host or refresh lock over SQLite. The pre-probe table contains
    // only closed sources. Live entries also need their reader to finish.
    void reclaim(const std::shared_ptr<Generation>& generation) {
        std::vector<std::shared_ptr<Entry>> entries;
        std::shared_ptr<library_document::Reader> reader;
        {
            std::lock_guard<std::mutex> lock(mu_);
            if (active_ != generation) return;
            entries = generation ? generation->entries : expired_;
            if (generation) reader = generation->reader.lock();
        }
        if (!reader) reader = std::make_shared<library_document::Reader>();
        for (const auto& entry : entries) {
            if (library_document::read(&entry->ref, {}, {}, reader)) continue;
            if (generation && !inspect(generation, entry, true).sourceClosed) continue;
            std::lock_guard<std::mutex> lock(mu_);
            if (active_ != generation) return;
            auto& pending = generation ? generation->entries : expired_;
            pending.erase(std::remove(pending.begin(), pending.end(), entry), pending.end());
        }
    }

    std::shared_ptr<Generation> get(uint64_t id) {
        std::lock_guard<std::mutex> lock(mu_);
        if (!active_ || id != active_->id)
            throw std::runtime_error("The document provider changed. Refresh this chat's document index.");
        return active_;
    }

    std::shared_ptr<Entry> find(const std::shared_ptr<Generation>& generation, const Reference& ref) {
        std::lock_guard<std::mutex> lock(mu_);
        for (const auto& entry : generation->entries) if (entry->ref == ref) return entry;
        throw std::runtime_error(library_document::unavailable);
    }

    Status inspect(const std::shared_ptr<Generation>& generation, const std::shared_ptr<Entry>& entry,
                   bool cancel = false) {
        std::optional<Upload> upload;
        {
            std::lock_guard<std::mutex> lock(mu_);
            if (entry->expired) return {entry->ref.revision, {State::Expired, ""}, true};
            if (cancel) {
                entry->cancelled = true;
                changed_.notify_all();
            }
            if (!entry->upload) {
                const auto state = entry->cancelled ? State::Cancelled : entry->starting ? State::Queued : State::Failed;
                return {entry->ref.revision, {state, ""}, !entry->starting};
            }
            upload = entry->upload;
        }
        if (entry->cancelled) upload->cancel(generation->queue);
        return upload->status(generation->queue);
    }

    void retire() {
        std::shared_ptr<Generation> old;
        std::vector<std::shared_ptr<Entry>> entries;
        {
            std::lock_guard<std::mutex> lock(mu_);
            old = std::move(active_);
            if (!old) return;
            entries.swap(old->entries);
            for (const auto& entry : entries) entry->cancelled = true;
            changed_.notify_all();
        }
        for (const auto& entry : entries) inspect(old, entry, true);
        old->queue.shutdown();
        old->provider.reset();
        if (lifetime_ == Lifetime::AppLease) {
            // The app may have discarded a closed source already. Do not
            // start a second reader or acknowledge closure while one is live.
            std::lock_guard<std::mutex> lock(mu_);
            for (const auto& entry : entries) {
                entry->expired = true;
                entry->upload.reset();
            }
            expired_.swap(entries);
        }
    }

    std::shared_ptr<Entry> obtain(const std::shared_ptr<Generation>& generation, const Reference& ref) {
        library_document::require(ref.valid());
        std::shared_ptr<Entry> entry;
        std::shared_ptr<library_document::Reader> reader;
        for (int pass = 0; ; ++pass) {
            std::unique_lock<std::mutex> lock(mu_);
            if (generation != active_) throw std::runtime_error(cancelled);
            for (const auto& other : generation->entries) if (other->ref == ref) return other;
            if (generation->entries.size() < limits_.jobs) {
                reader = generation->reader.lock();
                if (!reader) generation->reader = reader = std::make_shared<library_document::Reader>();
                entry = std::make_shared<Entry>(ref);
                generation->entries.push_back(entry);
                break;
            }
            lock.unlock();
            if (pass)
                throw Full("The document preparation queue is full. Try again after a document expires.");
            sweep(generation->id);
        }

        // Reserve before checking the grant. Foreground selection and dispatch
        // may race, and neither should open a second reader or own the other.
        try {
            // Copying the host's permission callback can also fail after reservation.
            const auto live = [weak = std::weak_ptr<Entry>(entry), allowed = allowed_]
                              (const std::string& file) -> std::string {
                const auto current = weak.lock();
                if (!current || current->cancelled) return cancelled;
                const auto why = allowed(file);
                return current->cancelled ? cancelled : why;
            };
            auto upload = Upload::submit(generation->queue, ref, live, reader);
            std::lock_guard<std::mutex> lock(mu_);
            if (active_ != generation) throw std::runtime_error(cancelled);
            entry->upload.emplace(std::move(upload));
            entry->starting = false;
            changed_.notify_all();
        } catch (...) {
            std::lock_guard<std::mutex> lock(mu_);
            entry->starting = false;
            changed_.notify_all();
            throw;
        }
        return entry;
    }

    const Queue::Check allowed_;
    const Queue::Limits limits_;
    const Lifetime lifetime_;
    std::vector<std::shared_ptr<Entry>> expired_;
    std::mutex mu_;
    std::condition_variable changed_;
    bool refreshing_ = false;
    uint64_t serial_ = 0;
    std::atomic<uint64_t> probeSerial_{0};
    uint64_t latestProbe_ = 0;  // serialized by Refresh, including matching catalogue replies
    size_t turns_ = 0;
    std::shared_ptr<Generation> active_;
};

}  // namespace gaia::detail
