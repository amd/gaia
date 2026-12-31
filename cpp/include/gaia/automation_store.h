// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// AutomationStore: scheduled reminders, summaries, alerts and triggers stored in
// $GAIA_HOME/automations/automations.json. Shares the exact JSON store, locking
// protocol and schema used by Python's gaia.automations.store, the daemon
// scheduler and Settings > Abilities > Automations.

#pragma once

#include <chrono>
#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/tool_registry.h"

namespace gaia {

struct GAIA_API Automation {
    std::string id;
    std::string name;
    std::string kind;  // reminder | summary | trigger | alert
    std::string prompt;
    std::string say;
    std::int64_t everySeconds = 0;
    double nextAt = 0.0;
    std::string check;
    std::string quiet;
    std::string days;
    bool paused = false;
    double createdAt = 0.0;
    double lastRunAt = 0.0;
    std::int64_t runs = 0;
    std::string lastOutput;
    bool checked = false;
    std::int64_t failures = 0;
    std::string lastAlert;
    std::string sessionId;  // the GAIA app chat it was asked for in; its messages land there

    bool repeats() const { return everySeconds > 0; }
};

/// The approval card's note on an automation asked for in a terminal while no chat bridge is connected.
inline constexpr const char* kDesktopAppOnlyNote =
    "This shows up in the GAIA desktop app, not in this terminal. If the app is closed, it shows the next time you open it.";

/// The same card's note when nothing here can deliver it: no GAIA app has used this data folder.
inline constexpr const char* kNothingDeliversNote =
    "Nothing here can deliver this yet: the GAIA desktop app has never been opened with this data folder, and "
    "neither Discord nor Slack is connected. It is saved, and waits until the GAIA desktop app is opened.";

class GAIA_API AutomationStore {
public:
    static constexpr int kMaxAutomations = 25;
    static constexpr std::int64_t kMinIntervalSeconds = 5 * 60;
    static constexpr std::int64_t kMaxDelaySeconds = 366LL * 86400LL;
    /// The most of a `prompt` or `check` an approval card shows; the rest is counted.
    static constexpr size_t kConfirmShownBytes = 300;
    static constexpr int kCheckTimeoutSeconds = 60;
    static constexpr size_t kMaxCheckOutputChars = 4000;

    struct CheckResult {
        bool ok = false;
        std::string output;
    };

    using CheckRunner = std::function<CheckResult(const std::string& command, const std::vector<std::string>& argv)>;

    struct CreateRequest {
        std::string name;
        std::string prompt;
        std::string say;
        std::string every;
        std::string at;
        std::string check;
        bool alert = false;
        std::string quiet;
        std::string days;
        std::string sessionId;
    };

    struct EditRequest {
        std::string ref;
        std::optional<std::string> name;
        std::optional<std::string> prompt;
        std::optional<std::string> say;
        std::optional<std::string> every;
        std::optional<std::string> at;
        std::optional<std::string> check;
        std::optional<std::string> quiet;
        std::optional<std::string> days;
    };

    /// Empty path resolves defaultPath() dynamically on each operation.
    explicit AutomationStore(std::string path = "");

    /// <gaia_home>/automations/automations.json honoring GAIA_HOME, GAIA_CONFIG_DIR, then ~/.gaia.
    static std::string defaultPath();

    // ---- Pure timing and command validation helpers (tested directly) ----

    /// Parses "30m", "every 6h", "1d", "1h30m" into seconds (>= 300).
    static std::int64_t parseInterval(const std::string& text);

    /// Parses relative delays ("10m", "in 2 hours"), clock times ("5pm", "17:30",
    /// "tomorrow 9am"), or ISO-8601 datetimes into Unix epoch seconds.
    static double parseWhen(const std::string& text, double nowEpoch);

    /// Validates "HH:MM-HH:MM" quiet hours and returns the trimmed string.
    static std::string parseQuiet(const std::string& text);

    /// Parses "weekdays", "weekends", "mon-fri", "mon,wed,fri" into canonical "mon,tue,...".
    static std::string parseDays(const std::string& text);

    /// The first slot from `slot` on that falls on one of `days` (canonical; empty means every day).
    static double onAllowedDay(double slot, std::int64_t every, const std::string& days);

    /// Validates a trigger's read-only check command; throws std::invalid_argument on refusal.
    static void validateCheckCommand(const std::string& command);

    /// Validates and runs a trigger's check command once (argv only, no shell). Past `timeout`
    /// (60 s by default) its whole process group is killed and the check fails, naming the wait.
    static CheckResult runCheck(const std::string& command,
                                std::chrono::milliseconds timeout = std::chrono::seconds(kCheckTimeoutSeconds));

    /// Override how trigger trial checks run (used in unit tests).
    void setCheckRunner(CheckRunner runner);

    /// The GAIA app chat the tools run in, saved with each automation they create; "" outside the app.
    void setChatSession(std::string sessionId) { chatSession_ = std::move(sessionId); }

    static std::string formatInterval(std::int64_t seconds);
    static std::string formatLocalTime(double epoch);
    static std::string formatShortWhen(double epoch, double nowEpoch);

    /// Plain-language approval summary for sidecar confirmation cards; empty for non-automation tools.
    /// It shows what the automation will run (`prompt`, `check`, clipped to kConfirmShownBytes), and
    /// every model-supplied part goes through visible(), so hidden characters read as [U+XXXX].
    static std::string confirmSummary(const std::string& tool, const json& args);

    /// confirmSummary, with an automation id in `ref` shown as that automation's name.
    std::string confirmSummaryNamed(const std::string& tool, const json& args) const;

    // ---- Store operations (cross-process locked + atomic write) ----

    std::vector<Automation> list() const;
    Automation create(const CreateRequest& req, double nowEpoch = 0.0) const;
    Automation edit(const EditRequest& req, double nowEpoch = 0.0) const;
    Automation setPaused(const std::string& ref, bool paused) const;
    Automation remove(const std::string& ref) const;

    /// Plain-words view matching Python's store.describe(item).
    static json describe(const Automation& item);

    /// Registers list_automations, create_automation, edit_automation,
    /// pause_automation, resume_automation, remove_automation.
    void registerTools(ToolRegistry& registry);

    /// Whether automations also reach the user's Discord DM: Discord is paired.
    bool reachesDiscord() const;

    /// Whether automations also reach the user's Slack DM: the Slack bridge has connected here.
    bool reachesSlack() const;

    /// Whether GAIA's desktop app is installed for, or has ever used, this data folder.
    bool reachesDesktopApp() const;

private:
    std::string resolvePath() const;
    /// Whether `<app>/bridge.json` names, under `userKey`, the person that chat bridge serves.
    static bool bridgeServes(const std::string& storePath, const char* app, const char* userKey);
    static bool desktopAppUsed(const std::string& storePath);
    CheckResult executeTrialCheck(const std::string& command) const;
    static void dropWaitingFor(const std::string& storePath, const std::string& automationId);
    static std::optional<Automation> dropWaitingById(const std::string& storePath, const std::string& deliveryId);
    static std::optional<Automation> dropWaitingByName(const std::string& storePath, const std::string& name);

    std::string path_;
    CheckRunner checkRunner_;
    std::string chatSession_;
};

}  // namespace gaia
