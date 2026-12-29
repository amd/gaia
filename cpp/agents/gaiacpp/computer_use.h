// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Computer use in gaiacpp: the tools come from GAIA's own MCP server (`gaia mcp computer`,
// src/gaia/mcp/servers/computer_mcp.py), which gaiacpp starts itself when run with
// --computer-use. gaiacpp never reads the saved level: the server refuses to start while
// computer use is off, and says so.

#pragma once

#include <functional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace gaia {

using json = nlohmann::json;

inline constexpr char kBlankAppWindow[] =
    "The app window shows only a blank frame. Wait for its content to load before trying again.";
inline constexpr char kWindowsPromptBlocked[] =
    "A Windows prompt needs your attention. Dismiss it first.";
inline constexpr char kCalculatorCheckpointMismatch[] =
    "Cannot verify the paused Calculator state. No buttons clicked.";
bool desktopInputError(const json& error);

// A plan is eligible only when the model's expression matches the user's
// explicit arithmetic request. Each step uses the normal desktop worker.
std::string calculatorExpression(const std::string& request);
// An explicit document window in a user request, never inferred from app output.
std::string desktopWindowTitle(const std::string& request);
// A money question has a literal starting amount but needs the model to plan the operations.
std::string calculatorAmount(const std::string& request);
bool validCalculatorPlan(const std::string& expression);
std::string calculatorMoneyAnswer(const std::string& expression, const std::string& display);
json clickCalculatorButtons(const std::string& expression, bool launch, bool clear,
                            const std::function<json(const json&)>& dispatch,
                            const json& priorClicks = nullptr);

/// The server's name: its tools are `mcp_gaia-computer_<tool>`.
inline constexpr char kComputerUseServer[] = "gaia-computer";

/// Names the `gaia` program to start in place of the one found beside gaiacpp or on PATH.
inline constexpr char kComputerUseCliEnv[] = "GAIA_COMPUTER_USE_CLI";

/// Where gaiacpp looks for the `gaia` program. Tests replace these.
struct ComputerUseHost {
    std::function<std::string(const char* name)> env;
    std::function<std::string()> ownFolder;                            // where this program is
    std::function<bool(const std::string& path)> isFile;
    std::function<std::string(const std::string& program)> onPath;    // "" when PATH has none
    bool windows = false;
};
ComputerUseHost realComputerUseHost();

/// The `gaia` program that serves computer use: the one kComputerUseCliEnv names, else the one
/// beside this program, else the one on PATH. "" when there is none.
std::string computerUseCli(const ComputerUseHost& host = realComputerUseHost());

/// The built-in server entry, as mcp_servers.json would hold it, for the program at `cli`.
/// pc_save and request_app_access carry no card of gaiacpp's own: the first only records, and
/// the second does nothing but put the server's own question to the user.
json computerUseServerConfig(const std::string& cli, bool windows);

/// True for a tool list entry that names one of the built-in server's tools (or all of them with
/// `mcp_gaia-computer_*`), whether or not the server is connected.
bool isComputerUseToolName(const std::string& pattern);

/// The one tool offered while `--computer-use` was asked for and its tools are missing.
inline constexpr char kComputerUseStatusTool[] = "computer_use_status";
const char* computerUseStatusDescription();

/// True for the built-in server's tools that only look (`mcp_gaia-computer_pc_find` ...).
bool isComputerUseReadTool(const std::string& name);

/// Why the server gave for not starting means computer use is switched off, not broken.
bool computerUseIsOff(const std::string& why);

/// One line for the user and the model when --computer-use was asked for and there are no tools.
std::string computerUseNotice(const std::string& why);

/// The line for the user and the model while the chat's model is too small for computer use.
const char* computerUseNeedsLargerModel();

/// The system prompt's section while the tools are connected.
const char* computerUsePrompt();

/// Select the context only. The model chooses every read and change.
bool desktopSettingsRequest(const std::string& request);
/// Compact native app context for explicit Windows Settings requests.
bool settingsAppRequest(const std::string& request);

/// One reversible selection. The worker still revalidates the screenshot at the pointer.
std::string openClockSection(const std::string& request);
json navigateClock(const std::string& section, const std::function<json(const json&)>& dispatch,
                   bool openFirst = false, const std::string& visible = {});

json searchWindowsSettings(const std::string& topic, const std::function<json(const json&)>& dispatch);

struct NavigationStep {
    std::string app, tab, expected;
};
json navigateTabs(const std::vector<NavigationStep>& steps, const std::function<json(const json&)>& dispatch,
                  const json& verified = nullptr);

json clickNamedTab(const std::string& app, const std::string& tab,
                   const std::function<json(const json&)>& dispatch,
                   const std::string& expectedLabel = {}, bool verifyOnly = false);
json clickWindowLabel(const std::string& app, const std::string& label,
                      const std::function<json(const json&)>& dispatch, bool icon = false);

/// Whether this control reference was issued on a specific app's result page.
bool listedDesktopControl(const json& page, const std::string& control);
/// Resolve an ID-first reference against one clickable result on the named app.
std::string issuedClickReference(const json& page, const std::string& app, const std::string& control);

/// A single quantified command. Rebuilt only from this turn's observations of
/// one app. A matching row can still need other checks and live verification.
class DesktopRowScope {
public:
    explicit DesktopRowScope(const std::string& request);
    bool active() const { return !verb_.empty(); }
    void observe(const json& rows);
    void invalidate();
    json exclusions() const;
    std::string conflict(const json& cells) const;

private:
    std::string verb_, terms_, compare_, unit_;
    int bound_ = 0;
    size_t quantity_ = 0;
    std::vector<std::string> required_;
    json rows_;
    json excluded_;
    bool hasCandidate_ = false;
    bool examined_ = false;
};

}  // namespace gaia
