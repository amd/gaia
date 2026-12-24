// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/context_eviction.h"
#include "text_util.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace gaia {

namespace {

const char* const kResultPrefix = "[Result from ";

// cached / uncached input price, by bare model id; mirrors gaia.llm.cache_pricing,
// pinned by tests/unit/test_price_copies.py.
double cachedInputPriceRatio(const std::string& modelId) {
    std::string bare = modelId;
    if (bare.rfind("fireworks.", 0) == 0) bare = bare.substr(10);
    static const std::pair<const char*, double> kRatios[] = {
        {"deepseek-v4p1-flash-1214", 0.02},
        {"deepseek-v4p1-flash", 0.02},
        {"deepseek-v4-flash-0731", 0.02},
        {"glm-5p3-flash", 0.2},
        {"glm-5p3", 0.1857},
        {"minimax-m3", 0.2},
        {"nemotron-3-ultra-nvfp4", 0.2},
        {"kimi-k3", 0.1},
        {"qwen3p8-max", 0.125},
        {"hy4-flash", 0.0429},
        {"glm-5p3-fast", 0.1857},
        {"kimi-k3-fast", 0.1},
        {"accounts/fireworks/routers/glm-5p3-fast", 0.1857},
        {"accounts/fireworks/routers/kimi-k3-fast", 0.1},
        {"qwen3p8-2p4t-a95b", 0.125},
    };
    for (const auto& [id, ratio] : kRatios) {
        if (bare == id) return ratio;
    }
    return -1.0;
}

constexpr double kAutoEvictionMinRatio = 0.1;

// What a stub costs at most: its key lines, the call and the output id.
constexpr long kStubTokens = 200;

// Set-but-empty is malformed, as in Python; only an unset variable means "use the default".
long positiveFromEnv(const char* name, long long most) {
    const std::string unset(1, '\0');
    const std::string raw = getEnvVar(name, unset);
    if (raw == unset) return 0;
    std::string v = raw;
    v.erase(0, v.find_first_not_of(" \t\r\n"));
    v.erase(v.find_last_not_of(" \t\r\n") + 1);
    size_t used = 0;
    long long value = 0;
    try {
        value = std::stoll(v, &used);
    } catch (const std::exception&) {
        used = 0;
    }
    if (v.empty() || used != v.size() || value < 1 || value > most) {
        throw std::invalid_argument(std::string(name) + " must be a whole number from 1 to " + std::to_string(most) +
                                    ", got '" + raw + "'. Fix or unset it.");
    }
    return static_cast<long>(value);
}

// A worker's answer is the parent's only view of it. A read_tool_output page ages out
// like any result, so a model that re-reads every evicted output still fits.
bool neverEvicted(const Message& m) {
    // History replays a prompt-JSON result as text naming its tool.
    return m.name.value_or("") == "delegate_task" || m.content.rfind("[Result from delegate_task]", 0) == 0;
}

}  // namespace

EvictionLimits evictionLimits(int window, long thresholdTokens, long minBatchTokens) {
    if (window < 1) {
        throw std::invalid_argument(
            "Context eviction needs the model's loaded context window in tokens, got " + std::to_string(window) +
            ". Set GAIA_EVICT_THRESHOLD and GAIA_EVICT_MIN_BATCH, or GAIA_CONTEXT_EVICTION=off.");
    }
    EvictionLimits limits;
    limits.threshold = thresholdTokens > 0 ? thresholdTokens : static_cast<long>(window * kEvictThresholdFraction);
    limits.minBatch = minBatchTokens > 0 ? minBatchTokens : static_cast<long>(window * kEvictMinBatchFraction);
    limits.keepBudget = static_cast<long>(limits.threshold * kEvictKeepBudgetOfThreshold);
    return limits;
}

long estimateTokens(const std::string& text) {
    return static_cast<long>(std::ceil(static_cast<double>(text.size()) / 3.6));
}

std::string parseContextEvictionMode(const std::string& value, const std::string& source) {
    const std::string v = detail::trim(detail::lowerAscii(value));
    if (v == "off" || v == "on" || v == "auto") return v;
    throw std::invalid_argument(source + " must be off, on or auto, got '" + value + "'.");
}

bool resolveContextEviction(const std::string& mode, const std::string& modelId, bool hosted) {
    const std::string m = parseContextEvictionMode(mode, "contextEviction");
    if (m != "auto") return m == "on";
    if (!hosted) return true;
    return cachedInputPriceRatio(modelId) >= kAutoEvictionMinRatio;
}

long requestRoom(int window, int replyTokens) {
    return window - (std::min)((std::max)(replyTokens, 0), window / 2);
}

void applyContextEvictionEnv(AgentConfig& cfg) {
    const std::string unset(1, '\0');
    const std::string mode = getEnvVar("GAIA_CONTEXT_EVICTION", unset);
    if (mode != unset) cfg.contextEviction = parseContextEvictionMode(mode, "GAIA_CONTEXT_EVICTION");
    constexpr long long kMostTokens = (std::numeric_limits<long>::max)();
    if (const long v = positiveFromEnv("GAIA_EVICT_THRESHOLD", kMostTokens)) cfg.evictThresholdTokens = v;
    if (const long v = positiveFromEnv("GAIA_EVICT_KEEP", (std::numeric_limits<int>::max)())) {
        cfg.evictKeepSteps = static_cast<int>(v);
    }
    if (const long v = positiveFromEnv("GAIA_EVICT_MIN_BATCH", kMostTokens)) cfg.evictMinBatchTokens = v;
}

size_t resultBodyOffset(const Message& m) {
    if (m.role != MessageRole::USER || m.content.rfind(kResultPrefix, 0) != 0) return 0;
    const size_t close = m.content.find("]: ");
    return close == std::string::npos ? 0 : close + 3;
}

bool isToolResultMessage(const Message& m) {
    if (m.parts.has_value()) return false;
    if (m.role == MessageRole::TOOL) return true;
    return m.role == MessageRole::USER && m.content.rfind(kResultPrefix, 0) == 0;
}

std::string resultDigest(const std::string& body, size_t maxChars) {
    std::string text = body;
    if (!body.empty() && body.front() == '{') {
        const json parsed = json::parse(body, nullptr, false);
        if (parsed.is_object()) {
            for (const char* key : {"content", "text", "output", "stdout", "result"}) {
                const auto it = parsed.find(key);
                if (it != parsed.end() && it->is_string() && it->get_ref<const std::string&>().size() > 200) {
                    text = it->get<std::string>();
                    break;
                }
            }
        }
    }
    constexpr size_t kLineMost = 160;
    std::string out;
    bool first = true, cut = false;
    size_t at = 0;
    while (at < text.size()) {
        size_t end = text.find('\n', at);
        if (end == std::string::npos) end = text.size();
        std::string line = text.substr(at, end - at);
        at = end + 1;
        line.erase(0, line.find_first_not_of(" \t\r"));
        line.erase(line.find_last_not_of(" \t\r") + 1);
        if (line.empty()) continue;
        bool keep = first || line.front() == '#';
        for (const char* word : {"def ", "class ", "function ", "func ", "fn ", "struct "}) {
            keep = keep || line.rfind(word, 0) == 0;
        }
        for (size_t i = 0; i < line.size() && !keep; ++i) {
            keep = std::isdigit(static_cast<unsigned char>(line[i])) != 0;
        }
        first = false;
        if (!keep) continue;
        if (line.size() > kLineMost) {
            size_t n = kLineMost;
            while (n > 0 && (static_cast<unsigned char>(line[n]) & 0xC0) == 0x80) --n;
            line = line.substr(0, n) + "...";
        }
        if (out.size() + line.size() + 1 > maxChars) {
            cut = true;
            break;
        }
        out += (out.empty() ? "" : "\n") + line;
    }
    if (cut) out += "\n...";
    return out;
}

bool isEvictedStub(const std::string& body) {
    return body.rfind("[evicted: ", 0) == 0 || body.rfind("[earlier output of ", 0) == 0;
}

ContextEvictor::ContextEvictor(int keepSteps, long thresholdTokens, long minBatchTokens)
    : keepSteps_(keepSteps), thresholdTokens_(thresholdTokens), minBatchTokens_(minBatchTokens) {
    if (keepSteps_ < 1) {
        throw std::invalid_argument("evictKeepSteps (GAIA_EVICT_KEEP) must be at least 1, got " +
                                    std::to_string(keepSteps_) + "; 1 keeps only the latest step's results.");
    }
    if (thresholdTokens_ < 0 || minBatchTokens_ < 0) {
        throw std::invalid_argument("evictThresholdTokens and evictMinBatchTokens (GAIA_EVICT_THRESHOLD, "
                                    "GAIA_EVICT_MIN_BATCH) must be 0 for the window's share or a positive token "
                                    "count, got " + std::to_string(thresholdTokens_) + " and " +
                                    std::to_string(minBatchTokens_) + ".");
    }
}

std::vector<ContextEvictor::Live> ContextEvictor::evictable(const std::vector<Message>& messages, int step) {
    std::vector<Live> live;
    for (size_t i = 0; i < messages.size(); ++i) {
        const Message& m = messages[i];
        if (!isToolResultMessage(m)) continue;
        // Position too: some backends reuse call ids across responses.
        const std::string key = m.toolCallId.value_or("") + "#" + std::to_string(i);
        const auto [it, added] = resultStep_.emplace(key, step - 1);
        (void)added;
        const std::string body = m.content.substr(resultBodyOffset(m));
        // A stub would be longer than a short result.
        if (neverEvicted(m) || isEvictedStub(body) || body.size() <= 400) continue;
        live.push_back({i, step - it->second, estimateTokens(body)});
    }
    return live;
}

std::vector<size_t> ContextEvictor::select(const std::vector<Message>& messages, int step, long liveTokens,
                                           int window) {
    const EvictionLimits limits = evictionLimits(window, thresholdTokens_, minBatchTokens_);
    const std::vector<Live> live = evictable(messages, step);
    if (liveTokens <= limits.threshold || live.empty()) return {};
    // Newest first, so recent steps claim the keep budget before older ones.
    std::vector<size_t> chosen;
    long kept = 0, batch = 0;
    for (auto r = live.rbegin(); r != live.rend(); ++r) {
        if (r->age <= 1 || (r->age <= keepSteps_ && kept + r->tokens <= limits.keepBudget)) {
            kept += r->tokens;
            continue;
        }
        chosen.push_back(r->index);
        batch += r->tokens;
    }
    if (chosen.empty() || batch < limits.minBatch) return {};
    std::reverse(chosen.begin(), chosen.end());
    return chosen;
}

std::vector<size_t> ContextEvictor::selectToFit(const std::vector<Message>& messages, int step, long requestTokens,
                                                long roomTokens) {
    const std::vector<Live> live = evictable(messages, step);
    std::vector<size_t> chosen;
    if (requestTokens <= roomTokens) return chosen;
    const auto take = [&](const Live& r) {
        if (r.tokens <= kStubTokens) return;
        chosen.push_back(r.index);
        requestTokens -= r.tokens - kStubTokens;
    };
    for (const Live& r : live) {
        if (r.age > 1 && requestTokens > roomTokens / 2) take(r);
    }
    for (size_t i = 0; i + 1 < live.size(); ++i) {
        if (live[i].age <= 1 && requestTokens > roomTokens) take(live[i]);
    }
    return chosen;
}

}  // namespace gaia
