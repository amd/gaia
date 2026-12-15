// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A skill's own Python tools (its tools.py), run by GAIA's tool host: one
// `python -m gaia.toolhost` per loaded skill, spoken to over MCP on stdio
// (docs/plans/harness-convergence.mdx, section 4.3). The same host serves
// GAIA's own Python tools, such as run_python, as builtins.

#pragma once

#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"
#include "gaia/skill.h"
#include "gaia/tool_registry.h"

namespace gaia {

struct SkillToolHostOptions {
    /// The Python that runs `-m gaia.toolhost`; "" when this install has none.
    std::string python;
    /// The folders a call may touch, read at each call. Unset means full access: no folder check.
    std::function<std::vector<std::string>()> folders;
    /// Seconds a call (or a host's start) may take before its host is stopped.
    int timeoutSec = 600;
    /// True once the user pressed Stop: the call in flight ends and its host is stopped.
    std::function<bool()> cancelled;
    /// More _meta for each call of the named skill's tools, read at the call; it can't
    /// replace the folders, full access or undo fields.
    std::function<nlohmann::json(const std::string& skillName)> skillMeta;
    /// Variables set over this process's environment for each host it starts; an empty
    /// value clears one.
    std::map<std::string, std::string> env;
};

class GAIA_API SkillToolHost {
public:
    SkillToolHost(ToolRegistry& registry, SkillToolHostOptions options);
    ~SkillToolHost();
    SkillToolHost(const SkillToolHost&) = delete;
    SkillToolHost& operator=(const SkillToolHost&) = delete;

    /// GAIA_TOOLHOST_PYTHON, the interpreter the apps install the tool host with; "" when unset.
    static std::string pythonFromEnv();

    /// Start `skill`'s host and register its declared tools as `<skill>/<tool>`. Returns
    /// their names; a skill already started returns them again.
    /// @throws std::runtime_error saying why its tools could not start.
    std::vector<std::string> start(const Skill& skill);

    /// Unregister `skillName`'s tools and stop its host. False when it was not started.
    bool stop(const std::string& skillName);

    /// Names of the skills whose hosts are running or ready to restart.
    std::vector<std::string> started() const;

    /// Register `info` to run in `python -m gaia.toolhost --builtin <builtin>`, which serves a
    /// tool of that name; the host starts on the first call. `meta` adds fields to each call's
    /// _meta, read at the call; `after` sees each result before the model does.
    /// @throws std::runtime_error when this install has no tool-host Python, the builtin is
    ///         already added, or `info` can't be registered.
    void addBuiltin(const std::string& builtin, ToolInfo info, std::function<nlohmann::json()> meta = {},
                    std::function<void(const nlohmann::json&)> after = {});

    /// addBuiltin() for a host that serves several tools; they share one host and its state.
    void addBuiltinTools(const std::string& builtin, std::vector<ToolInfo> infos,
                         std::function<nlohmann::json()> meta = {});

    /// Ask the builtin's host whether a call of `tool` needs the user's OK before it runs
    /// (gaia/confirmation): {"needed": bool, "note": "..."}, with the call's _meta.
    /// @throws std::runtime_error when the host can't be reached or gives no such answer.
    nlohmann::json confirmation(const std::string& builtin, const std::string& tool, const nlohmann::json& args);

    /// Call `tool` of `python -m gaia.toolhost --builtin <builtin>` for GAIA itself, never the
    /// model: nothing is registered. The host starts on the first call and keeps its state
    /// between calls. Returns the tool's value, or {"status": "error", ...}.
    /// @throws std::runtime_error when this install has no tool-host Python.
    nlohmann::json callBuiltin(const std::string& builtin, const std::string& tool, const nlohmann::json& args);

    /// How a builtin host answers requestBuiltin(); fixed by the request that starts it.
    struct BuiltinRequest {
        int timeoutSec = 0;      // 0 = the options' timeoutSec
        bool cancellable = true;  // false: Stop doesn't end a request (one that must finish, like a cleanup)
        // Sent again, with its last params, whenever the host restarts: state the host must keep.
        bool resendOnRestart = false;
    };

    /// Send `method` to `python -m gaia.toolhost --builtin <builtin>` for GAIA itself and return
    /// its result. The host starts on the first request and keeps its state between them.
    /// @throws std::runtime_error when this install has no tool-host Python, the host can't be
    ///         reached, or it refuses the request.
    nlohmann::json requestBuiltin(const std::string& builtin, const std::string& method, const nlohmann::json& params,
                                  const BuiltinRequest& how);
    nlohmann::json requestBuiltin(const std::string& builtin, const std::string& method, const nlohmann::json& params) {
        return requestBuiltin(builtin, method, params, BuiltinRequest{});
    }
    /// Stop sending `method` again when the builtin's host restarts (see resendOnRestart).
    void forgetRequest(const std::string& builtin, const std::string& method);

private:
    struct Host;
    nlohmann::json call(const std::shared_ptr<Host>& host, const std::string& tool, const nlohmann::json& args);
    nlohmann::json metaFor(const Host& host) const;
    void connect(Host& host);

    ToolRegistry& registry_;
    SkillToolHostOptions options_;
    mutable std::mutex mu_;
    std::map<std::string, std::shared_ptr<Host>> hosts_;
    std::map<std::string, std::shared_ptr<Host>> builtins_;
};

}  // namespace gaia
