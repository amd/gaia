// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <exception>
#include <mutex>
#include <system_error>
#include <thread>
#include <utility>

#include "document_preparation.h"
#include "gaia/process.h"

namespace gaia::detail {

// One queue per authenticated reader generation. Replace it when the server, provider or
// settings change. Its embedder must be independent of live agents and safe for concurrent calls.
class DocumentCoordinator {
    using Clock = std::chrono::steady_clock;
    using Preparation = DocumentPreparation;
    struct Job;
    struct Grant;

public:
    using Check = Preparation::Check;
    using Stop = std::function<bool()>;
    using Snapshot = Preparation::Snapshot;
    enum class State { Queued, Running, Paused, Ready, Failed, Cancelled, Expired };
    struct Status {
        State state;
        std::string stage;
        size_t done = 0;
        size_t total = 0;
    };
    struct Limits {
        size_t jobs = 16;
        size_t bytes = 64 * 1024 * 1024;
        std::chrono::milliseconds lifetime = std::chrono::minutes(5);
    };

    // A ticket belongs to one attachment. Never pass one chat's ticket to another.
    class Ticket {
        friend class DocumentCoordinator;
        std::shared_ptr<Grant> grant_;
        std::weak_ptr<Job> job_;
    };

    // Keep this guard from admission to the end of a chat, including its attachment reads.
    class Turn {
    public:
        explicit Turn(DocumentCoordinator& owner) : owner_(owner) {
            std::lock_guard<std::mutex> lock(owner_.mu_);
            ++owner_.turns_;
        }
        ~Turn() {
            std::lock_guard<std::mutex> lock(owner_.mu_);
            --owner_.turns_;
            owner_.changed_.notify_all();
        }
        Turn(const Turn&) = delete;
        Turn& operator=(const Turn&) = delete;

    private:
        DocumentCoordinator& owner_;
    };

    DocumentCoordinator(Limits limits, EmbedFunction embed = {}, std::string model = {},
                        ChunkingConfig chunks = {}, bool retainText = true, size_t maxChunks = 0)
        : limits_(limits), reader_(std::move(embed), std::move(model), chunks, retainText) {
        if (!limits_.jobs || limits_.lifetime.count() <= 0)
            throw std::invalid_argument("Set a positive document queue capacity and lifetime.");
        if (reader_.usesEmbeddings() && reader_.embeddingModel().empty())
            throw std::invalid_argument("Name the embedding model before sharing prepared documents.");
        reader_.setCapacity(0, maxChunks);
        background_ = std::thread([this] { run(false); });
        try {
            priority_ = std::thread([this] { run(true); });
        } catch (...) {
            shutdown();
            throw;
        }
    }

    ~DocumentCoordinator() { shutdown(); }

    // generation is the owner's file revision, captured before the read. The check must be safe
    // off-thread and report revoked grants, superseded revisions and embedding source changes.
    // Own its captured state: cancellation does not join a callback already in progress.
    // Keep the queue alive through every Turn and install, and cancel before detaching a grant.
    Ticket submit(const std::string& path, uint64_t generation, Check check,
                  std::optional<Snapshot> snapshot = {}) {
        const auto file = Preparation::checkedPath(path, check);
        const auto revision = Revision::of(file, generation);
        std::lock_guard<std::mutex> lock(mu_);
        if (stopping_) throw std::runtime_error("Document preparation cancelled.");
        prune();
        for (const auto& job : jobs_) {
            if (job->status.state == State::Failed || !(job->revision == revision)) continue;
            if (job->snapshot.has_value() != snapshot.has_value() ||
                (snapshot && (snapshot->path != job->snapshot->path || snapshot->sha256 != job->snapshot->sha256)))
                throw std::invalid_argument("Request a new document revision for a different copy.");
            return admit(job, std::move(check));
        }
        if (jobs_.size() >= limits_.jobs && !evictOldest())
            throw std::runtime_error("The document preparation queue is full. Try again after a document finishes.");
        auto job = std::make_shared<Job>(revision, std::move(snapshot));
        auto ticket = admit(job, std::move(check));
        jobs_.push_back(std::move(job));
        changed_.notify_all();
        return ticket;
    }

    // Join exactly the work the app accepted, including its original failure. A retry for
    // the same file must never stand in for a cancelled, failed or expired request.
    // A waiter needs both grants. Its Stop leaves the upload intact, but withdrawing
    // the library grant revokes every waiter using it.
    Ticket join(Ticket source, const std::string& path, uint64_t generation, Check check) {
        auto& origin = own(source);
        if (stopping_ || origin.cancelled()) throw std::runtime_error("Document preparation cancelled.");
        if (origin.source) throw std::invalid_argument("Join the original document preparation.");
        const auto job = source.job_.lock();
        if (!job) throw std::runtime_error("Document preparation expired. Request it again.");
        const auto file = Preparation::checkedPath(path, check);
        if (origin.cancelled()) throw std::runtime_error("Document preparation cancelled.");
        job->revision.verify(file, generation);
        if (const auto why = origin.check(file); !why.empty()) {
            cancel(source);
            throw std::runtime_error(why);
        }
        // Recheck after both callbacks, either of which can revoke the source.
        std::lock_guard<std::mutex> publication(origin.publication());
        std::lock_guard<std::mutex> lock(mu_);
        prune();
        if (stopping_ || origin.cancelled()) throw std::runtime_error("Document preparation cancelled.");
        if (job->expired) throw std::runtime_error("Document preparation expired. Request it again.");
        return admit(job, std::move(check), source.grant_);
    }

    Status status(Ticket ticket) {
        const auto& grant = own(ticket);
        const auto job = ticket.job_.lock();
        if (grant.cancelled()) return {State::Cancelled, ""};
        if (!job) return {State::Expired, ""};
        if (!grant.check(job->revision.file).empty()) {
            cancel(ticket);
            return {State::Cancelled, ""};
        }
        Status snapshot;
        {
            std::lock_guard<std::mutex> lock(mu_);
            prune();
            if (grant.cancelled()) return {State::Cancelled, ""};
            if (job->expired) return {State::Expired, ""};
            snapshot = job->status;
        }
        // A previously ready document may have been replaced between status polls.
        if (snapshot.state == State::Ready && !job->revision.current()) {
            std::lock_guard<std::mutex> lock(mu_);
            job->expired = true;
            prune();
            return {State::Expired, ""};
        }
        return snapshot;
    }

    // Cancellation alone does not establish that a running reader has closed
    // its source. A worker holds the job across the whole read, including an
    // interrupted read. A yielded job can still reopen the copy on its retry.
    bool sourceClosed(const Ticket& ticket) {
        own(ticket);
        const auto job = ticket.job_.lock();
        if (!job) return true;
        std::lock_guard<std::mutex> lock(mu_);
        return !job->snapshot || job->complete();
    }

    // Serialize detach or a changed grant with publication into that consumer's index.
    // Neither a shared job nor another agent's ability to use it is an authorization.
    void cancel(const Ticket& ticket) {
        auto& grant = own(ticket);
        grant.revoke();
        std::lock_guard<std::mutex> lock(mu_);
        prune();
        changed_.notify_all();
    }

    // The upload keeps its own ticket. Only the winning index_document callback
    // can join it for this turn. Its workspace and live agent checks stay here on
    // the calling thread. Only the independently owned lease can run on workers.
    json indexViaTool(ToolRegistry& tools, DocumentIndex& target, Ticket upload, std::string path,
                      uint64_t generation, Check lease, const Check& current, const Stop& stop = {}) {
        const Admission admission(*this, upload);
        return Preparation::indexViaTool(tools, target, path, [&](const Check& workspace, auto& evicted) {
            if (!current) throw std::invalid_argument("Check the receiving chat before reuse.");
            if (stop && stop()) throw std::runtime_error("Document preparation cancelled.");
            const auto receiving = [&](const std::string& file) {
                if (const auto why = workspace(file); !why.empty()) return why;
                return current(file);
            };
            auto waiter = join(upload, path, generation, std::move(lease));
            return install(std::move(waiter), target, path, generation, receiving, evicted, stop);
        });
    }

    // The synchronous check belongs to the receiving agent's guarded index_document call.
    // Check its current provider generation (including endpoint), not just the model name.
    // No agent, folder or model lock may be held while waiting for the worker.
    size_t install(Ticket ticket, DocumentIndex& target, const std::string& path, uint64_t generation,
                   const Check& current, std::vector<std::string>& evicted, const Stop& stop = {}) {
        auto& grant = own(ticket);
        if (grant.cancelled()) throw std::runtime_error("Document preparation cancelled.");
        const auto file = Preparation::checkedPath(path, current);
        const auto job = ticket.job_.lock();
        if (!job) throw std::runtime_error("Document preparation expired. Request it again.");
        const auto verify = [&] {
            if (stop && stop()) cancel(ticket);
            if (grant.cancelled()) throw std::runtime_error("Document preparation cancelled.");
            job->revision.verify(file, generation);
            if (const auto why = grant.check(file); !why.empty()) {
                cancel(ticket);
                throw std::runtime_error(why);
            }
        };
        verify();
        const auto prepared = wait(job, ticket, stop);
        verify();
        // A callback can revoke this ticket. Run it before taking the publication lock.
        Preparation::checkedPath(file, current);
        // The ready job no longer needs its staging file. Check the actual authorized
        // attachment, including an edit that preserved the size and timestamp.
        if (job->snapshot) {
            verify();
            if (FileStateTracker::hashFile(file) != job->snapshot->sha256)
                throw std::runtime_error("The document changed during preparation. Request the new version.");
            Preparation::checkedPath(file, current);
            // A chat can detach this document while the receiving check runs.
            // Re-read both grants after the last callback, outside the lock.
            verify();
        }
        // Stop can arrive during the last owner or attachment check.
        if (stop && stop()) cancel(ticket);
        std::lock_guard<std::mutex> lock(grant.publication());
        return Preparation::install(target, file, prepared, [&](const std::string& name) {
            if (stopping_ || grant.cancelled()) return std::string("Document preparation cancelled.");
            job->revision.verify(name, generation);
            return std::string();
        }, evicted);
    }

    // The owner retires one provider's workers before publishing the next.
    // In-flight callers may still own the retired queue until their wait ends.
    void shutdown() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            if (stopping_) return;
            stopping_ = true;
            changed_.notify_all();
        }
        background_.join();
        if (priority_.joinable()) priority_.join();
    }

private:
    struct Revision {
        std::string file;
        uint64_t generation;
        std::filesystem::path resolved;
        std::uintmax_t size;
        std::filesystem::file_time_type modified;

        static Revision of(const std::string& file, uint64_t generation) {
            namespace fs = std::filesystem;
            const auto path = fs::canonical(fs::u8path(file));
            if (!fs::is_regular_file(path))
                throw fs::filesystem_error("Prepare one regular document at a time", path,
                                           std::make_error_code(std::errc::invalid_argument));
            return {file, generation, path, fs::file_size(path), fs::last_write_time(path)};
        }

        bool operator==(const Revision& other) const {
            return generation == other.generation && file == other.file && resolved == other.resolved &&
                   size == other.size && modified == other.modified;
        }
        bool current() const {
            try {
                return *this == of(file, generation);
            } catch (const std::filesystem::filesystem_error&) {
                return false;  // Unreadable or deleted files must never be reported as ready.
            }
        }
        void verify(const std::string& name, uint64_t version) const {
            if (name != file || version != generation || !current())
                throw std::runtime_error("The document changed during preparation. Request the new version.");
        }
    };

    struct Grant {
        const DocumentCoordinator* owner;
        const Check authorized;
        const std::shared_ptr<Grant> source;
        std::mutex publish;
        std::atomic<bool> revoked{false};

        Grant(const DocumentCoordinator* queue, Check check, std::shared_ptr<Grant> upload)
            : owner(queue), authorized(std::move(check)), source(std::move(upload)) {}

        std::string check(const std::string& file) const {
            if (source) {
                if (const auto why = source->authorized(file); !why.empty()) return why;
            }
            return authorized(file);
        }

        bool cancelled() const { return revoked || (source && source->revoked); }
        std::mutex& publication() { return source ? source->publish : publish; }

        void revoke() {
            std::lock_guard<std::mutex> lock(publication());
            revoked = true;
        }
    };

    struct Job {
        Job(Revision r, std::optional<Snapshot> source)
            : revision(std::move(r)), snapshot(std::move(source)) {}
        const Revision revision;
        const std::optional<Snapshot> snapshot;
        std::vector<std::weak_ptr<Grant>> grants;
        Status status{State::Queued, ""};
        size_t waiting = 0;
        size_t admitting = 0;
        bool expired = false;
        Preparation::File prepared;
        std::exception_ptr error;
        size_t bytes = 0;
        Clock::time_point finished;

        bool complete() const { return prepared || error; }
        bool idle() const { return !admitting && !waiting; }
        bool active() const {
            return std::any_of(grants.begin(), grants.end(), [](const auto& ref) {
                const auto grant = ref.lock();
                return grant && !grant->cancelled();
            });
        }
    };

    // A job can finish during a policy or workspace check. Reserve it against
    // idle eviction only. Leave every error, grant check and promotion to the
    // guarded callback, so even a stale ticket cannot preempt a refusal.
    struct Admission {
        DocumentCoordinator& queue;
        std::shared_ptr<Job> job;

        Admission(DocumentCoordinator& owner, const Ticket& upload) : queue(owner) {
            const auto& grant = upload.grant_;
            if (!grant || grant->owner != &queue || grant->source || grant->cancelled()) return;
            std::lock_guard<std::mutex> lock(queue.mu_);
            queue.prune();
            if (auto selected = upload.job_.lock(); selected && !selected->expired) {
                job = std::move(selected);
                ++job->admitting;
            }
        }
        ~Admission() {
            if (!job) return;
            std::lock_guard<std::mutex> lock(queue.mu_);
            --job->admitting;
            queue.prune();
        }
        Admission(const Admission&) = delete;
        Admission& operator=(const Admission&) = delete;
    };

    Grant& own(const Ticket& ticket) const {
        if (!ticket.grant_ || ticket.grant_->owner != this)
            throw std::invalid_argument("The document belongs to a different preparation source.");
        return *ticket.grant_;
    }

    // Called under mu_ after pruning revoked and released grants.
    Ticket admit(const std::shared_ptr<Job>& job, Check check, std::shared_ptr<Grant> source = {}) {
        if (job->grants.size() >= 64) throw std::runtime_error("Too many requests for this document.");
        Ticket ticket;
        ticket.grant_ = std::make_shared<Grant>(this, std::move(check), std::move(source));
        ticket.job_ = job;
        job->grants.push_back(ticket.grant_);
        return ticket;
    }

    // Called under mu_. A completed entry with active readers lives until they have taken it.
    bool evictOldest() {
        auto victim = jobs_.end();
        for (auto i = jobs_.begin(); i != jobs_.end(); ++i) {
            if (!(*i)->complete() || !(*i)->idle()) continue;
            if (victim == jobs_.end() || (*i)->finished < (*victim)->finished) victim = i;
        }
        if (victim == jobs_.end()) return false;
        (*victim)->expired = true;
        jobs_.erase(victim);
        return true;
    }

    void prune() {
        const auto now = Clock::now();
        size_t bytes = 0;
        for (auto it = jobs_.begin(); it != jobs_.end();) {
            auto& j = **it;
            j.grants.erase(std::remove_if(j.grants.begin(), j.grants.end(), [](const auto& ref) {
                const auto grant = ref.lock();
                return !grant || grant->cancelled();
            }), j.grants.end());
            if (j.expired || j.grants.empty() ||
                (j.idle() && j.complete() && (j.bytes > limits_.bytes || now - j.finished >= limits_.lifetime))) {
                j.expired = true;
                it = jobs_.erase(it);
            } else {
                if (j.idle()) bytes += j.bytes;
                ++it;
            }
        }
        while (bytes > limits_.bytes) {
            if (!evictOldest()) break;
            bytes = 0;
            for (const auto& j : jobs_) if (j->idle()) bytes += j->bytes;
        }
    }

    void run(bool priority) {
        std::unique_lock<std::mutex> lock(mu_);
        while (!stopping_) {
            prune();
            const auto next = std::find_if(jobs_.begin(), jobs_.end(), [&](const auto& job) {
                return job->status.state == State::Queued &&
                       (priority ? job->waiting != 0 : !turns_ && !job->waiting);
            });
            if (next == jobs_.end()) {
                changed_.wait_for(lock, std::chrono::seconds(1));
                continue;
            }
            auto job = *next;
            job->status.state = State::Running;
            lock.unlock();
            prepare(job, priority);
            lock.lock();
        }
    }

    // A running task yields between page, embedding and keyword batches. A chat
    // waiting for this exact file keeps it moving while unrelated work stays paused.
    struct Yield {};

    void checkpoint(Job& job, const char* stage, size_t done, size_t total, bool priority) {
        std::vector<std::weak_ptr<Grant>> grants;
        {
            std::unique_lock<std::mutex> lock(mu_);
            job.status = {State::Running, stage, done, total};
            while (!stopping_ && job.active() && turns_ && !job.waiting) {
                // A stopped chat can leave another grant still requesting this file
                // in the background. Keep the priority lane free for the next chat.
                if (priority) throw Yield{};
                job.status.state = State::Paused;
                changed_.wait_for(lock, std::chrono::milliseconds(100));
            }
            if (stopping_ || !job.active()) throw std::runtime_error("Document preparation cancelled.");
            job.status.state = State::Running;
            grants = job.grants;
        }
        // These may consult the caller. Never run a grant check under the queue lock.
        const auto& revision = job.revision;
        std::exception_ptr denied;
        for (;;) {
            for (const auto& ref : grants) {
                const auto grant = ref.lock();
                if (!grant || grant->cancelled()) continue;
                try {
                    if (!grant->check(revision.file).empty()) grant->revoke();
                } catch (...) {
                    // A consumer that cannot check its access must not disrupt a different chat.
                    denied = std::current_exception();
                    grant->revoke();
                }
                if (grant->cancelled()) continue;
                revision.verify(revision.file, revision.generation);
                return;
            }
            // A new, authorized consumer could have joined during the last grant check.
            std::lock_guard<std::mutex> lock(mu_);
            if (stopping_ || !job.active()) break;
            grants = job.grants;
        }
        if (denied) std::rethrow_exception(denied);
        throw std::runtime_error("The document is no longer attached or authorized.");
    }

    void prepare(const std::shared_ptr<Job>& job, bool priority) {
        Preparation::File prepared;
        size_t bytes = 0;
        std::exception_ptr error;
        try {
            const CommandCancelScope commands([&] {
                if (stopping_) return true;
                std::lock_guard<std::mutex> lock(mu_);
                return !job->active();
            });
            const auto step = [&](const char* stage, size_t done, size_t total) {
                checkpoint(*job, stage, done, total, priority);
            };
            const auto check = [&](const std::string&) {
                step("checking", 0, 0);
                return std::string();
            };
            prepared = Preparation::prepare(reader_, job->revision.file, check, step, job->snapshot);
            step("finishing", 0, 0);
            bytes = Preparation::bytes(prepared);
        } catch (const Yield&) {
            std::lock_guard<std::mutex> lock(mu_);
            job->status = {State::Queued, ""};
            changed_.notify_all();
            return;
        } catch (...) {
            prepared.reset();  // A failed final revision check must not retain an uncharged file.
            error = std::current_exception();
        }
        std::lock_guard<std::mutex> lock(mu_);
        job->finished = Clock::now();
        job->status = {error ? State::Failed : State::Ready, "", 0, 0};
        job->prepared = std::move(prepared);
        job->error = error;
        job->bytes = bytes;
        prune();
        changed_.notify_all();
    }

    Preparation::File wait(const std::shared_ptr<Job>& job, const Ticket& ticket, const Stop& stop) {
        std::unique_lock<std::mutex> lock(mu_);
        prune();
        if (job->expired) throw std::runtime_error("Document preparation expired. Request it again.");
        ++job->waiting;
        changed_.notify_all();
        try {
            while (!job->complete()) {
                if (stopping_) throw std::runtime_error("Document preparation cancelled.");
                lock.unlock();
                if (stop && stop()) cancel(ticket);
                if (ticket.grant_->cancelled()) throw std::runtime_error("Document preparation cancelled.");
                lock.lock();
                if (!job->complete()) changed_.wait_for(lock, std::chrono::milliseconds(25));
            }
            if (job->error) std::rethrow_exception(job->error);
        } catch (...) {
            if (!lock.owns_lock()) lock.lock();
            --job->waiting;
            prune();
            changed_.notify_all();
            throw;
        }
        --job->waiting;
        prune();
        return job->prepared;
    }

    const Limits limits_;
    DocumentIndex reader_;
    std::mutex mu_;
    std::condition_variable changed_;
    size_t turns_ = 0;
    std::vector<std::shared_ptr<Job>> jobs_;
    std::atomic<bool> stopping_{false};
    std::thread background_;
    std::thread priority_;
};

}  // namespace gaia::detail
