// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <cctype>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>

namespace gaia {

/// Lets model requests on one model run side by side, and makes a request for another model
/// wait until those finish, so one chat's load never unloads the model another chat is
/// replying from. Once a request for another model waits, new requests on the current
/// model wait behind it, so neither model starves.
class ModelTurns : public std::enable_shared_from_this<ModelTurns> {
public:
    /// A hold on `model` for one request, released when the last copy is destroyed.
    /// Null when `cancelled` turned true before the model was free.
    std::shared_ptr<void> enter(const std::string& model, const std::function<bool()>& cancelled = {}) {
        const std::string key = keyOf(model);
        std::unique_lock<std::mutex> lock(mu_);
        ++waiting_[key];
        ++waitingTotal_;
        const auto mayGo = [&] {
            if (inFlight_ == 0) return true;
            return key == current_ && waitingTotal_ == waiting_[key];
        };
        while (!mayGo()) {
            if (cancelled && cancelled()) {
                unwait(key);
                cv_.notify_all();
                return nullptr;
            }
            cv_.wait_for(lock, std::chrono::milliseconds(100));
        }
        unwait(key);
        current_ = key;
        ++inFlight_;
        auto self = shared_from_this();
        return std::shared_ptr<void>(static_cast<void*>(this), [self](void*) { self->leave(); });
    }

    /// The model the running requests use ("" when none has run yet), and how many are running.
    std::string current() const {
        std::lock_guard<std::mutex> lock(mu_);
        return current_;
    }
    int inFlight() const {
        std::lock_guard<std::mutex> lock(mu_);
        return inFlight_;
    }

private:
    static std::string keyOf(const std::string& model) {
        size_t b = 0, e = model.size();
        while (b < e && std::isspace(static_cast<unsigned char>(model[b]))) ++b;
        while (e > b && std::isspace(static_cast<unsigned char>(model[e - 1]))) --e;
        std::string key = model.substr(b, e - b);
        for (char& c : key) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        return key;
    }

    void unwait(const std::string& key) {
        if (--waiting_[key] == 0) waiting_.erase(key);
        --waitingTotal_;
    }

    void leave() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            --inFlight_;
        }
        cv_.notify_all();
    }

    mutable std::mutex mu_;
    std::condition_variable cv_;
    std::string current_;
    int inFlight_ = 0;
    std::map<std::string, int> waiting_;
    int waitingTotal_ = 0;
};

} // namespace gaia
