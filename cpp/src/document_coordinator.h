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
    Ticket submit(const std::string& path, uint64_t generation, Check check) {
        const auto file = Preparation::checkedPath(path, check);
        const auto revision = Revision::of(file, generation);
        Ticket ticket;
        ticket.grant_ = std::make_shared<Grant>(this, std::move(check));
        std::lock_guard<std::mutex> lock(mu_);
        prune();
        for (const auto& job : jobs_) {
            if (job->status.state != State::Failed && job->revision == revision) {
                if (job->grants.size() >= 64) throw std::runtime_error("Too many requests for this document.");
                job->grants.push_back(ticket.grant_);
                ticket.job_ = job;
                return ticket;
            }
        }
        if (jobs_.size() >= limits_.jobs && !evictOldest())
            throw std::runtime_error("The document preparation queue is full. Try again after a document finishes.");
        auto job = std::make_shared<Job>(revision);
        job->grants.push_back(ticket.grant_);
        ticket.job_ = job;
        jobs_.push_back(std::move(job));
        changed_.notify_all();
        return ticket;
    }

    Status status(Ticket ticket) {
        const auto& grant = own(ticket);
        const auto job = ticket.job_.lock();
        if (grant.cancelled) return {State::Cancelled, ""};
        if (!job) return {State::Expired, ""};
        if (!grant.check(job->revision.file).empty()) {
            cancel(ticket);
            return {State::Cancelled, ""};
        }
        Status snapshot;
        {
            std::lock_guard<std::mutex> lock(mu_);
            prune();
            if (grant.cancelled) return {State::Cancelled, ""};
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

    // Serialize detach or a changed grant with publication into that consumer's index.
    // Neither a shared job nor another agent's ability to use it is an authorization.
    void cancel(const Ticket& ticket) {
        auto& grant = own(ticket);
        grant.revoke();
        std::lock_guard<std::mutex> lock(mu_);
        prune();
        changed_.notify_all();
    }

    // The synchronous check belongs to the receiving agent's guarded index_document call.
    // Check its current provider generation (including endpoint), not just the model name.
    // No agent, folder or model lock may be held while waiting for the worker.
    size_t install(Ticket ticket, DocumentIndex& target, const std::string& path, uint64_t generation,
                   const Check& current, std::vector<std::string>& evicted, const Stop& stop = {}) {
        auto& grant = own(ticket);
        const auto file = Preparation::checkedPath(path, current);
        const auto job = ticket.job_.lock();
        if (!job) throw std::runtime_error("Document preparation expired. Request it again.");
        const auto verify = [&] {
            if (stop && stop()) cancel(ticket);
            if (grant.cancelled) throw std::runtime_error("Document preparation cancelled.");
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
        if (stop && stop()) cancel(ticket);
        std::lock_guard<std::mutex> lock(grant.publish);
        return Preparation::install(target, file, prepared, [&](const std::string& name) {
            if (grant.cancelled) return std::string("Document preparation cancelled.");
            job->revision.verify(name, generation);
            return std::string();
        }, evicted);
    }

private:
    void shutdown() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            stopping_ = true;
            changed_.notify_all();
        }
        background_.join();
        if (priority_.joinable()) priority_.join();
    }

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
        Check check;
        std::mutex publish;
        std::atomic<bool> cancelled{false};

        Grant(const DocumentCoordinator* queue, Check authorized) : owner(queue), check(std::move(authorized)) {}

        void revoke() {
            std::lock_guard<std::mutex> lock(publish);
            cancelled = true;
        }
    };

    struct Job {
        explicit Job(Revision r) : revision(std::move(r)) {}
        const Revision revision;
        std::vector<std::weak_ptr<Grant>> grants;
        Status status{State::Queued, ""};
        size_t waiting = 0;
        bool expired = false;
        Preparation::File prepared;
        std::exception_ptr error;
        size_t bytes = 0;
        Clock::time_point finished;

        bool complete() const { return prepared || error; }
        bool active() const {
            return std::any_of(grants.begin(), grants.end(), [](const auto& ref) {
                const auto grant = ref.lock();
                return grant && !grant->cancelled;
            });
        }
    };

    Grant& own(const Ticket& ticket) const {
        if (!ticket.grant_ || ticket.grant_->owner != this)
            throw std::invalid_argument("The document belongs to a different preparation source.");
        return *ticket.grant_;
    }

    // Called under mu_. A completed entry with active readers lives until they have taken it.
    bool evictOldest() {
        auto victim = jobs_.end();
        for (auto i = jobs_.begin(); i != jobs_.end(); ++i) {
            if (!(*i)->complete() || (*i)->waiting) continue;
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
                return !grant || grant->cancelled;
            }), j.grants.end());
            if (j.expired || j.grants.empty() ||
                (!j.waiting && j.complete() && (j.bytes > limits_.bytes || now - j.finished >= limits_.lifetime))) {
                j.expired = true;
                it = jobs_.erase(it);
            } else {
                if (!j.waiting) bytes += j.bytes;
                ++it;
            }
        }
        while (bytes > limits_.bytes) {
            if (!evictOldest()) break;
            bytes = 0;
            for (const auto& j : jobs_) if (!j->waiting) bytes += j->bytes;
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
                if (!grant || grant->cancelled) continue;
                try {
                    if (!grant->check(revision.file).empty()) grant->revoke();
                } catch (...) {
                    // A consumer that cannot check its access must not disrupt a different chat.
                    denied = std::current_exception();
                    grant->revoke();
                }
                if (grant->cancelled) continue;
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
            prepared = Preparation::prepare(reader_, job->revision.file, check, step);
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
                lock.unlock();
                if (stop && stop()) cancel(ticket);
                if (ticket.grant_->cancelled) throw std::runtime_error("Document preparation cancelled.");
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
