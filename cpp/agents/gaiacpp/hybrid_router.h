// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The "hybrid" model: each user turn runs on a cheap model or a strong one.
// A classifier model labels the request (what kind of work, how hard, how costly
// a wrong answer is) and a fixed policy turns the label into a model, once per
// turn before any step. Anything that stops the classifier from giving a valid
// label sends the turn to the strong model, with the reason. A session the
// classifier once sent to the strong model stays there ("sticky"). Mirrors
// Python's gaia.llm.hybrid, which the parity tests hold it to.

#pragma once

#include <filesystem>
#include <functional>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>

#include <gaia/types.h>

namespace gaia {

constexpr const char* kHybridDefaultCheapModel = "amd.DeepSeek-V4.1-Flash";
constexpr const char* kHybridDefaultStrongModel = "amd.Claude-Opus-5-5";
constexpr int kHybridDefaultClassifierTimeoutSec = 15;
constexpr int kHybridMaxClassifierTimeoutSec = 120;
constexpr size_t kHybridMaxRequestChars = 9000;
constexpr int kHybridClassifierMaxTokens = 200;
/// Consecutive failed classifications in this process before users are told.
constexpr int kHybridDegradedAfter = 3;

/// The classifier's instructions, word for word Python's CLASSIFIER_SYSTEM_PROMPT.
extern const char* const kHybridClassifierSystemPrompt;

/// The hybrid settings in GAIA's config.json cannot be used.
class HybridConfigError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// The classifier gave no usable label; the turn goes to the strong model.
class ClassifierError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// A model hybrid routed a turn to failed; names the setting that chose it.
class HybridModelError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// Which models the router uses, from GAIA's config.json.
struct HybridSettings {
    std::string cheapModel = kHybridDefaultCheapModel;
    std::string strongModel = kHybridDefaultStrongModel;
    std::string classifierModel = kHybridDefaultCheapModel;
    double classifierTimeoutSec = kHybridDefaultClassifierTimeoutSec;
    std::string policy = "quality";

    /// Throws HybridConfigError naming the setting and its fix.
    void validate() const;
    /// The settings in `cfg`, read from `path`; validated.
    static HybridSettings fromConfig(const json& cfg, const std::filesystem::path& path);
    /// The settings in GAIA's config.json; validated.
    static HybridSettings load();
};

/// The model a turn runs on, and why. toJson() is the `route` record the apps read.
struct RouteDecision {
    std::string model;
    std::string kind;
    std::optional<int> difficulty;
    std::string stakes;
    std::string reason;
    bool classified = false;  // false: no valid label, the turn went strong by default
    double seconds = 0;
    bool sticky = false;      // an earlier strong turn in the session decided it
    std::string policy;
    std::string fix;          // what to change so the classifier works again
    bool degraded = false;    // the classifier failed kHybridDegradedAfter turns in a row
    std::string notice;       // the line to show the user while degraded
    std::string classifierFormat;  // "json_object" or "plain"

    json toJson() const;
};

/// True when `modelId` selects the router ("hybrid", ignoring case and outer whitespace).
bool isHybridModelId(const std::string& modelId);

/// The user-message body the classifier reads: GAIA's leading context blocks stripped, cut at
/// kHybridMaxRequestChars.
std::string hybridClassifierRequest(const std::string& text);

/// The label in the classifier's reply ({kind, difficulty, stakes, reason}), or ClassifierError.
/// Strict: exactly one JSON object, every field valid. A plain-text reply may wrap it in one ```json fence.
json parseHybridLabel(const std::string& reply, bool plain);

/// The policy: whether a validated label may run on the cheap model.
bool hybridRunsCheap(const std::string& kind, int difficulty, const std::string& stakes, const std::string& policy);

/// The HTTP status an error carries (HttpError, or "status NNN" / "HTTP NNN" in its text), else 0.
int hybridHttpStatus(const std::exception& e);

/// What to change when `model`, set by config `key`, failed with `e`.
std::string hybridModelFix(const std::string& key, const std::string& model, const std::exception& e);

/// `error` from the model a route picked, restated with the setting that chose it; "" when the
/// error carries no HTTP status (it is not about the model).
std::string explainHybridRouteFailure(const HybridSettings& s, const std::string& model, const std::exception& error);

/// `text` with the apps' advice (edit config.json) swapped for `gaia config` commands, for a
/// command-line run. Text without that advice comes back unchanged.
std::string hybridCliWording(std::string text);

/// Forget this process's classifier failures and formats (tests).
void resetHybridClassifierHealth();

/// Routes one session's turns; holds that session's sticky state. Never shared between sessions.
class HybridRouter {
public:
    /// Sends one classifier request (`body`, an OpenAI chat request) within `timeoutSec` and
    /// returns the raw response body. Throws on an HTTP or connection error.
    using Send = std::function<std::string(const json& body, int timeoutSec)>;
    /// Throws (CloudDisabledError) when Local only refuses `model`; returns otherwise.
    using LocalOnlyCheck = std::function<void(const std::string& model)>;

    HybridRouter(HybridSettings settings, Send send, LocalOnlyCheck localOnly = nullptr);

    const HybridSettings& settings() const { return settings_; }

    /// Where the router's own lines go (the sidecar's log); none when unset.
    std::function<void(const std::string&)> log;
    /// True once the user stopped the turn: a classifier call that ends then is the stop, not a
    /// classifier failure, so it is rethrown and never counted toward the degraded notice.
    std::function<bool()> stopped;

    /// The model this turn runs on. Never throws for a classifier failure: the turn goes strong.
    /// Throws when Local only refuses one of the hybrid models. Call ran() once the turn is on it.
    RouteDecision decide(const std::string& text);
    /// A turn ran on `d`'s model: one the classifier judged strong makes the session sticky.
    void ran(const RouteDecision& d);
    /// A new conversation: forget the sticky escalation.
    void reset();

    /// The validated label for `text` plus "format"; ClassifierError (or the request's error) otherwise.
    json classify(const std::string& text);

private:
    RouteDecision failed(const std::exception& e, double seconds);

    HybridSettings settings_;
    Send send_;
    LocalOnlyCheck localOnly_;
    std::mutex mu_;
    bool escalated_ = false;
};

}  // namespace gaia
