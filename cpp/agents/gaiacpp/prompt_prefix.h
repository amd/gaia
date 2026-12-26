// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Says whether a new chat's first request opens as the prompt its model last read for a new chat, and
// if not, where it differs. Never quotes the prompt, which can name the user's files and folders.

#pragma once

#include <algorithm>
#include <map>
#include <mutex>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>

#include "gaia/types.h"

namespace gaia {

/// Ends a warm-up whose prompt its model has already read.
struct PromptAlreadyRead : std::runtime_error {
    PromptAlreadyRead() : std::runtime_error("the model has already read this prompt") {}
};

class PromptPrefixLog {
public:
    /// Remember the opening of `request`, a warm-up the model is about to read.
    void warmedUp(const json& request) {
        std::lock_guard<std::mutex> lock(mu_);
        read_[request.value("model", "")] = openingOf(request);
    }

    /// Whether `request` opens as the last one remembered for its model.
    bool alreadyRead(const json& request) const {
        std::lock_guard<std::mutex> lock(mu_);
        const auto last = read_.find(request.value("model", ""));
        return last != read_.end() && difference(last->second, openingOf(request)).empty();
    }

    /// Remember a new chat's first request, and return its log line: "" when nothing came before it.
    std::string firstRequest(const json& request) {
        const std::string model = request.value("model", "");
        Opening now = openingOf(request);
        std::lock_guard<std::mutex> lock(mu_);
        std::string line;
        const auto last = read_.find(model);
        if (last != read_.end()) {
            const std::string why = difference(last->second, now);
            line = "PROMPT_PREFIX " + model +
                   (why.empty() ? ": the first message opens as the prompt the model last read"
                                : ": the first message does not open as the prompt the model last read, so it "
                                  "reads that part again: " + why);
        }
        read_[model] = std::move(now);
        return line;
    }

private:
    struct Opening {
        std::string system;
        json tools = json::array();
        json settings = json::object();
    };

    static Opening openingOf(const json& request) {
        Opening o;
        const auto messages = request.find("messages");
        if (messages != request.end() && !messages->empty() && messages->front().value("role", "") == "system") {
            o.system = messages->front().value("content", "");
        }
        if (request.contains("tools")) o.tools = request["tools"];
        // Templates write these ahead of the tools.
        for (const char* key : {"reasoning_effort", "chat_template_kwargs"}) {
            if (request.contains(key)) o.settings[key] = request[key];
        }
        return o;
    }

    static std::string headingBefore(const std::string& text, size_t at) {
        std::string heading = "its opening";
        for (size_t line = 0; line < text.size() && line <= at;) {
            size_t end = text.find('\n', line);
            if (end == std::string::npos) end = text.size();
            // GAIA's own headings are short; anything longer is more likely the user's text.
            if ((text.compare(line, 3, "## ") == 0 || text.compare(line, 5, "==== ") == 0) && end - line <= 60) {
                heading = "'" + text.substr(line, end - line) + "'";
            }
            line = end + 1;
        }
        return heading;
    }

    static std::set<std::string> names(const json& tools) {
        std::set<std::string> out;
        for (const auto& tool : tools) out.insert(tool.value("function", json::object()).value("name", "?"));
        return out;
    }

    static std::string missingFrom(const std::set<std::string>& all, const std::set<std::string>& other) {
        std::string list;
        for (const auto& n : all) {
            if (!other.count(n)) list += (list.empty() ? "" : ", ") + n;
        }
        return list.empty() ? "none" : list;
    }

    static std::string difference(const Opening& warm, const Opening& now) {
        std::string why;
        const auto add = [&why](const std::string& part) { why += (why.empty() ? "" : "; ") + part; };
        if (warm.settings != now.settings) add("the thinking setting changed");
        if (warm.tools != now.tools) {
            const auto before = names(warm.tools), after = names(now.tools);
            add(before == after ? std::string("a tool's description or parameters changed")
                                : "the tool list changed (added: " + missingFrom(after, before) +
                                      "; removed: " + missingFrom(before, after) + ")");
        }
        if (warm.system != now.system) {
            const size_t shorter = (std::min)(warm.system.size(), now.system.size());
            size_t at = 0;
            while (at < shorter && warm.system[at] == now.system[at]) ++at;
            add("the system prompt differs from byte " + std::to_string(at) + " of " +
                std::to_string(warm.system.size()) + ", under " + headingBefore(now.system, at));
        }
        return why;
    }

    mutable std::mutex mu_;
    std::map<std::string, Opening> read_;  // by model id
};

}  // namespace gaia
