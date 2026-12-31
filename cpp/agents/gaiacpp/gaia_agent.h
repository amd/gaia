// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GaiaAgent (C++): the general-purpose desktop agent — files, documents, data,
// code, shell and web — built on gaia_core. The native counterpart of the
// Python flagship, packaged for embedding (e.g. `lemonade agents`).

#pragma once

#include <chrono>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include <gaia/agent.h>
#include <gaia/automation_store.h>
#include <gaia/browser_pane.h>
#include <gaia/document_index.h>
#include <gaia/egress.h>
#include <gaia/gh_policy.h>
#include <gaia/lemonade_client.h>
#include <gaia/memory_store.h>
#include <gaia/process.h>
#include <gaia/shell_guard.h>
#include <gaia/skill_gate.h>
#include <gaia/skill_library.h>
#include <gaia/tool_access.h>
#include <gaia/web_tools.h>
#include <gaia/workspace.h>

#include "mail_tools.h"
#include "task_checks.h"

#include <atomic>
#include <ctime>
#include <filesystem>
#include <functional>

namespace gaia {

namespace document_history { struct Replay; }

class TurnMarker;
class SkillSuggester;
class ProjectContext;
class ProjectIndex;
enum class ServerPane;

class GaiaAgent : public Agent {
public:
    struct ShellRefusal {
        std::string command;
        std::string reason;
        bool privateFetch = false;
    };

    struct Options {
        /// Documents, Desktop and the like, for tests. Empty: where the system says they are.
        std::vector<std::pair<std::string, std::filesystem::path>> userFolders;
        bool browser = true;
        bool fileTools = true;
        bool scratchpad = true;
        // Host-selected databases. Tool arguments can never set these paths.
        std::string filesystemIndexPath;
        std::string scratchpadDbPath;
        WebRequestLimits webLimits;
        std::shared_ptr<WebRequestSchedule> webSchedule;
        bool webTools = true;  // web_search and web_fetch (refused while the internet is off)
        // How long the searches of one turn wait, together, for DuckDuckGo to answer again.
        // A turn the unattended check says nobody watches gets SearchPatience::kDefault instead.
        std::chrono::milliseconds searchPatience = SearchPatience::kWatched;
        bool searchPatiencePerCall = false;  // --mcp: calls come one by one, with no turn around them
        bool webOff = false;   // the model is told not to use the web, and shell fetches are refused
        bool skills = true;    // SKILL.md catalog, list_skills, load_skill
        // Corrections to skills kept in memory are applied when a skill loads, as on the Python agent.
        bool learnedSkills = true;
        // The tools to review, dismiss and undo skill corrections suggested while idle. Off unless asked for.
        bool learning = false;
        // update_plan: the step list an app draws over a multi-step task. Only the apps show one,
        // so a headless or MCP run neither offers the tool nor spends a model call deciding on a list.
        bool stepList = false;
        // Folders the tools may touch; empty = the working directory. Ignored
        // with fullAccess, which lets the tools reach anywhere the user can.
        std::vector<std::string> workspaceRoots;
        // Private user-owned scratch folder in temp (gaia-scratch-<hash>); false for no-folder chats.
        bool scratchDir = true;
        bool fullAccess = false;
        // Approvals are answered by a switch, not a person (a headless run, MCP, serve). A shell
        // command GAIA can't check then doesn't run, unless fullAccess or operatorApproved is set.
        bool unattended = false;
        // The operator's own yes to every approval (a -p run, or --dangerously-skip-permissions on
        // the REPL): an unattended run then runs a command GAIA can't check too.
        bool operatorApproved = false;
        // --mcp: a pre-approval switch never runs a command GAIA can't check; only fullAccess does.
        bool uncheckedNeedsFullAccess = false;
        // A skill in the user skills folder with no skill-lock.json record can't run its
        // scripts until a person reviews it. Off until the apps offer that review.
        bool holdUnreviewedSkills = false;
        bool documents = true;       // index_document / query_documents
        bool documentsOff = false;   // the user switched document search off: calls and the prompt say so
        size_t mcpToolLimit = 0;  // Zero leaves the configured tool set intact.
        size_t chunkSize = 500;
        std::optional<size_t> chunkOverlap;
        size_t maxIndexedFiles = 0;
        size_t maxTotalChunks = 0;
        size_t maxChunks = 0;  // No additional ceiling on document retrieval.
        std::string embeddingModel;  // empty = keyword-only retrieval
        bool memory = true;          // remember / recall across sessions
        std::string memoryPath;      // empty = MemoryStore::defaultPath()
        bool automations = true;     // scheduled reminders, summaries, alerts and triggers
        std::string automationsPath; // empty = AutomationStore::defaultPath()
        bool vision = true;          // analyze_image
        bool visionOff = false;      // the user switched image reading off: calls and the prompt say so
        std::string visionModel;     // empty = the agent's own model
        int visionTimeoutSec = 900;  // one analyze_image call, as long as any model request
        std::string transcribeModel; // empty = no transcribe_audio
        bool localTranscription = false;  // require a downloaded model on this PC
        std::string audioBaseUrl;    // empty = the agent's endpoint
        bool audioGeneration = true; // Lemonade music and sound effects
        bool enable3dTools = false;  // requires a local TRELLIS model and enabled image tools
        bool imageTools = true;      // generate_image / list_sd_models (reads GAIA config.json)
        std::string imageModel;      // empty = read image_model from config.json (default SDXL-Turbo)
        bool desktop = false;        // interactive desktop tools require approval each time
        bool screenshots = false;    // take_screenshot (off unless asked: privacy)
        // The shell this agent's commands run in; unset = one per process.
        std::shared_ptr<ShellSession> shell;
        // Read on every call, so a chat can flip them mid-turn. Unset = on.
        std::shared_ptr<std::atomic<bool>> internetOff;    // nothing that goes online runs
        std::shared_ptr<ChatSkillLevels> skillLevels;      // the chat's own skill levels; null = this agent's own
        std::shared_ptr<std::atomic<bool>> memoryOff;      // memory neither read nor written
        std::shared_ptr<std::atomic<bool>> memoryPrivate;  // memory read, nothing saved
        // delegate_task: -1 = as many helpers at once as the model serves, 0 = no such tool,
        // N = that many at once (and the tool is offered to a compact model too).
        int maxHelpers = -1;
        int helperMaxSteps = 30;         // one helper's step budget
        int helperTimeoutSeconds = 600;  // one helper's wall-clock limit
        // Instructions from the program that started the run, put after everything else in the
        // system prompt. Empty = the prompt is exactly the agent's own.
        std::string appendSystemPrompt;
        // A JSON Schema the final answer must meet, as JSON text; empty = a free-text answer.
        std::string answerSchema;
        std::string sessionId;           // desktop chat session id for GAIA Browser pane
        std::string browserPaneFile;     // discovery file of the chat's own window; empty = the default
        bool enableImageEditing = false;
        // A private fetch or an unchecked command can be refused before ordinary confirmation.
        std::function<void(const std::string& tool, const ShellRefusal&)> onShellApprovalRefused;
    };

    /// Have a host ask the user before a tool is refused a path outside the
    /// folders: `ask` returns true to let that path in for the agent's lifetime.
    /// Never set, such a call is refused with the terminal's --allow-dir advice.
    void setPathAccessPrompt(std::function<bool(const std::string& path)> ask);

    /// Consulted before that prompt for a new file in a folder the user already answered "always
    /// allow changing files in" for: `open` returns true to let it in with no second question.
    void setGrantedPathOpener(std::function<bool(const std::string& path)> open);

    // Messaging may send the generated file off this machine. Ask once per output.
    bool sendsAttachment(const std::string& tool) const;

    /// How a host that shows approval cards puts files to the user, so that one card can list every
    /// file a step puts in (or reads from) one folder and its answer can cover that folder for the chat.
    struct FileCards {
        /// Whether tool cards go to a person now: false with full access on, or in a run nobody watches.
        std::function<bool()> shown;
        /// False for a place the user refused this turn or took off the chat: no folder answer opens it.
        std::function<bool(const std::string& path)> covers;
        /// Asks to read `files`; ALWAYS_ALLOW covers `grant` ("" when no folder is offered).
        std::function<ToolConfirmResult(const std::vector<std::string>& files, const std::string& grant)> askReads;
    };
    /// Never set, each file outside the folders is asked about on its own, place first.
    void setFileCards(FileCards cards);

    /// Called on the turn thread when a question is answered or its wait ends.
    void recordQuestionWait(std::chrono::steady_clock::time_point asked) {
        addApprovalWait(std::chrono::duration<double>(std::chrono::steady_clock::now() - asked).count());
    }

    /// What the host is being asked about while its confirm callback runs for a file write.
    struct FileCard {
        bool outside = false;  // the card also opens a place outside the folders, so a person must answer it
        std::string grant;     // what "always" covers; "" when it isn't offered
        std::string changes;   // the wider "always", changes to files in the folder, when `grant` is new files only
    };
    const FileCard& fileCard() const { return fileCard_; }
    /// The user chose the card's wider "always"; call it on the turn's thread before returning ALWAYS_ALLOW.
    void coverChanges() {
        if (!fileCard_.changes.empty()) fileCard_.grant = fileCard_.changes;
    }

    /// `path` as refusals are matched: links followed, one spelling per place.
    static std::string refusedPathKey(const std::string& path);

    /// GAIA_AUTO_APPROVE_TOOLS: while `active` returns true, a
    /// gated call runs without the confirm callback, except installs and learned-skill changes
    /// (needsPersonToApprove) and folder requests, which go to the host as before. A shell
    /// command runs too, read-only or not, once it passes the checks no approval lifts (the
    /// Python agent runs only its read-only list).
    /// `active` returns false while something wider answers this agent's approvals (full
    /// access, --dangerously-skip-permissions). Unset = off.
    void setPreApproval(std::function<bool()> active);

    /// Calls the host must see even while pre-approval is on: while `ask`
    /// returns true for a call, the registry puts it to the confirm callback
    /// instead of running it unasked. The sidecar sets it from the eval
    /// scripted user's commands (#8851); unset asks nothing extra.
    void setForceAsk(
        std::function<bool(const ToolInfo& tool, const json& args)> ask);

    /// Hosts can switch Full Access between turns independently of tool pre-approval.
    void setSkillFullAccess(std::function<bool()> active) { skillFullAccess_ = std::move(active); }

    /// Whether a pre-approved run may run this shell command: a gh read or write a loaded skill's
    /// grant lists, or one that would run without a card for a person too, so read-only, checkable,
    /// inside the folders and off credential files.
    bool preApprovableShellCommand(const std::string& command) const;

    /// Where `command` falls under a loaded skill's `shell:execute:gh` grant: a listed read runs
    /// unasked, a listed write is asked about, a refused call never runs. Other while no loaded
    /// skill holds the grant, and for a read or write while the shell's exported variables
    /// change which gh runs or where it points.
    GhVerdict grantedGh(const std::string& command) const;

    /// The folder of GAIA's own or of the system that a shell command would write, make, move
    /// or delete in, by name: the write guard's folders. "" for none, and with full access.
    std::string shellProtectedFolder(const std::string& command) const;

    /// Whether nobody can answer a card on this turn, for a host whose turns differ (the sidecar).
    /// Options::unattended says it for a whole run. Such a turn never changes a protected folder.
    void setUnattendedCheck(std::function<bool()> nobodyAnswers) { unattendedCheck_ = std::move(nobodyAnswers); }

    /// Whether full access answers this turn's approvals now, for a host that switches it mid-chat.
    void setFullAccessCheck(std::function<bool()> on) { fullAccessCheck_ = std::move(on); }

    /// Whether the tools reach anywhere the user can (Options::fullAccess, as the run was started).
    bool fullAccess() const { return options_.fullAccess; }

    /// Private scratch folder created for this agent, or "" when disabled, unusable, or excluded by GAIA_ALLOWED_PATHS.
    const std::string& scratchDir() const { return scratchDir_; }

    /// Lowers an added skill's level for this chat only; it never rises above the skill's own
    /// level. Unset clears the chat's choice.
    void setChatSkillLevel(const std::string& skill, SkillAccess level);
    /// The chat's levels as they stand; ChatSkillLevels::replace takes a whole new set.
    ChatSkillLevels& chatSkillLevels() const { return *options_.skillLevels; }

    /// The added skill's command being checked or just run, for the apps' cards: `name`, `kind`,
    /// `label`, `sentence`, `action`, `always_label`, `always_changes_label`, and once it is over an `outcome` (`ran`,
    /// `failed`, `not_done` or `not_approved`) with `why`. Null for any other call.
    json skillCard() const;
    /// What a shell command does, for its card: `text`, `by` ("review": the skill's checked wording,
    /// filled in from this command; "model": GAIA's own reading, with a `label` saying so) and
    /// `show_command`, true where the command itself must stay open. Null when there are no words for it.
    json commandInWords(const std::string& tool, const json& args) const;
    /// "Always run all changes from this skill": keeps that answer for the command on the card.
    /// False when the card offered none.
    bool allowAllSkillChanges();
    /// What this agent supports for added skills, for the apps to read before they rely on it.
    static json skillCapabilities();

    /// What happens to a shell command that runs an added skill's code, read from
    /// <GAIA home>/skills/skill-lock.json as the command is checked.
    SkillCommandDecision skillCommandDecision(const std::string& command, const std::string& cwd) const;

    /// The host's sandboxed shell. An added skill's command never goes to it: its level, card and
    /// sign-in belong to the skill's own runner.
    void setSandboxExecutor(ToolPreCheck run);

    /// Files the user took off this chat; the prompt names them so the model leaves them alone.
    void setRemovedDocuments(std::vector<std::string> paths);

    /// What changed on disk in the attached documents since they were last read, for the next
    /// turn's context; "" for nothing. Not in the system prompt, which must stay the same.
    void setDocumentNote(std::string note);

    /// Display-only attachment metadata, never part of the request or recorded turn.
    void setHeldDocumentNote(std::string note);

    /// Whether the background goal loop may be running this turn. Unset = never, so
    /// set_loop_state refuses: only a host that runs goals (the sidecar) can say yes.
    void setGoalRunCheck(std::function<bool()> mayBeGoalRun) { goalRunCheck_ = std::move(mayBeGoalRun); }

    /// How analyze_image reads pictures from now on, set between turns by a host that picked the
    /// reader (the Agent UI). `model`: the model to read with; "" = --vision-model, else the agent's
    /// own. `unavailable`: why no model can read them, said instead of sending the picture anywhere.
    void setVisionReader(std::string model, std::string unavailable) {
        turnVisionModel_ = std::move(model);
        turnVisionUnavailable_ = std::move(unavailable);
    }

    /// The chat's working folder, which the prompt names and relative paths start from. A host
    /// running several chats in one process sets it, since only one can be the process's own.
    void setWorkingFolder(std::string folder) {
        std::lock_guard<std::mutex> lock(workingFolderMu_);
        workingFolder_ = std::move(folder);
    }
    /// The folder setWorkingFolder() named, else the process's current one.
    std::string workingFolder() const;
    std::string shellFolderNow() const;

    /// The app this agent answers in, set between turns: "agent_ui", "tui", or "" for neither.
    /// app_help searches that app's guide, and only the Agent UI gets controls in the chat.
    void setAppSurface(std::string surface) {
        appSurface_ = std::move(surface);
        if (skills_) skills_->setAppGuidance(useAppGuidance());
    }
    const std::string& appSurface() const { return appSurface_; }

    /// What the approval card for a shell command must say besides the command: that GAIA can't
    /// check where it reads or writes, and why. "" when the command was checked.
    std::string shellApprovalNote(const std::string& command) const;

    /// The approval line for an automation call, naming the automation an id points to; "" for any other tool.
    std::string automationConfirmSummary(const std::string& tool, const json& args) const;

    /// For create_automation outside the GAIA app while Discord isn't paired, the line that
    /// says before approval where it will show up; "" otherwise.
    std::string automationDeliveryWarning(const std::string& tool) const;

    /// delegate_task for this agent: runs read-only helpers on stated tasks.
    ToolInfo delegateTaskTool();

    /// browser_browse for this agent: isolated sliding-window autonomous multi-page browsing loop.
    ToolInfo browserBrowseTool();

    /// What this turn's helpers did and used, for the run's JSON output.
    json helperStats() const;

    /// Index user-named files or watch folders within the agent's existing read scope.
    void indexForUser(const std::string& path, bool watch);

    /// Explicit host actions, between turns. Listing paths does not give tools access to them.
    void setDocumentLibrary(const std::vector<std::string>& files);
    void reindexFile(const std::string& path);
    void stopWatching();

    DocumentIndex* documents() { return docs_.get(); }
    /// Refresh before filtering prior tool results for removed documents.
    void prepareWatchedDocuments(std::vector<Message>* active = nullptr);
    /// The UI can restore a transcript on every turn. Revoke cached pages too.
    void prepareAttachedDocuments(std::vector<Message>& history, const std::set<std::string>& detached,
                                  const std::set<std::string>& lost, const std::set<std::string>& refreshed,
                                  document_history::Replay& replay);
    bool standaloneBrowserTool(const std::string& name) const {
        return clearBrowser_ && name.rfind("browser_", 0) == 0;
    }
    /// A standalone browser call no switch may answer: it acts on a page or uses a sign-in.
    bool browserNeedsPerson(const std::string& name, const json& args) const;
    BrowserPaneSession* browserPane() const { return browserPane_.get(); }
    /// True in a saved chat whose GAIA desktop app announced a browser pane (its discovery file exists).
    bool browserPaneReachable() const;
    /// Discovery file of the GAIA desktop window this chat's browser is in.
    std::string browserPaneFile() const;

    /// A memory save's or update's activity event with its text masked, or nullopt to send the original.
    std::optional<json> maskedMemoryCall(const json& event) const;

    /// Keeps a finished turn of chat `sessionId` for search_past_conversations, as the Python
    /// agent does. Nothing is kept with memory off, in a private chat, or with no store.
    /// `askedAt` is when the user sent `request`.
    void rememberTurn(const std::string& sessionId, const std::string& request, const std::string& answer,
                      std::chrono::system_clock::time_point askedAt);

    /// Session id stamped on tool_history rows written during turns; empty disables logging
    /// (e.g. for temporary one-shot runs).
    void setMemorySessionId(std::string sessionId) { memorySessionId_ = std::move(sessionId); }

    /// The scopes learned skill changes are read from in memory: the Python
    /// flagship's own, so a correction it saved applies here too.
    static const std::vector<std::string>& learnedSkillScopes();

    /// Whether learned skill changes apply right now: off with --no-learned-skills or
    /// GAIA_NO_LEARNED_SKILLS, with no memory, and in a chat whose memory is off or private.
    bool learnedSkillsApply() const;

    /// `authored` with this agent's learned changes composed in. Never throws.
    ResolvedSkill learnedSkillBody(const Skill& authored) const;

    /// Whether this chat may learn right now: learning on, memory on and not private, and a
    /// model whose tier has it. Read per turn, as the chat's switches and model can change.
    bool learningAllowed() const;

    /// The skills whose instructions the turn in progress was given.
    std::vector<std::string> skillsInPlay() const;

    /// The approval card's text for a call that changes learned skills; "" for any other tool.
    std::string learningConfirmSummary(const std::string& tool, const json& args) const;

    /// What the user is told when document search or image reading is needed while switched off.
    static const char* documentsOffNotice();
    static const char* visionOffNotice();

    /// Image files (PNG, JPEG, GIF, WebP, BMP) among `paths`, by extension.
    static std::vector<std::string> imageFiles(const std::vector<std::string>& paths);

    /// Apply the launch config's role, once, after the MCP servers connect (so their tools can be
    /// named): load the skill set config().skillManifest / skillSet name, then keep only the
    /// tools config().allowedTools and `flagAllowed` (--allowed-tools) name (each narrows), then
    /// withhold config().disallowedTools and `flagDisallowed` (--disallowed-tools). Nothing set: no-op.
    /// The skill set loads with Options::skills off too: that switch covers the skills the model
    /// picks for itself (the catalog, list_skills, load_skill), not the ones the user named.
    /// @param settingsFile Names where disallowedTools / allowedTools came from in an error.
    /// @param unmatched Null: a config glob matching no tool is an error, as a flag's always is.
    ///        Set (a host whose tools vary by chat): such a glob is kept and returned here instead.
    ///        An allowedTools glob matching nothing still narrows: the list fails closed.
    ///        With `unmatched` null, lists that leave no tool at all are a warning on stderr;
    ///        a host passing `unmatched` checks toolRegistry().size() and warns itself.
    /// @return The tools withheld, sorted.
    /// @throws SkillError, std::runtime_error naming the setting to fix; nothing is half-applied
    ///         by a failed skill load.
    std::vector<std::string> applyLaunchConfig(const std::vector<std::string>& flagDisallowed = {},
                                               const std::string& settingsFile = "",
                                               std::vector<std::string>* unmatched = nullptr,
                                               const std::vector<std::string>& flagAllowed = {});

    /// Once the tool lists are applied, send the model what they left: each tool in `named` (exact
    /// names, not globs), and every tool when the lists took away the ones that find held-back tools.
    void offerListedTools(const std::vector<std::string>& named);

    /// The warning for tool lists that leave the agent no tool; `where` names the settings file.
    static std::string noToolsLeftWarning(const std::string& where);

    /// Whether `manifest` / `set` configure a skill set, after checking it can be chosen: the
    /// manifest parses and declares the set. Skills are found only when the set loads.
    /// @throws SkillError as Agent::loadSkillSet() would.
    static bool checkSkillConfig(const std::string& manifest, const std::string& set);
    /// Connects the MCP servers the user set up in GAIA (`serversPath`, its mcp_servers.json) that
    /// are on for the flagship in the activations ledger at `activationsPath`, as the Python
    /// flagship does. A server that can't start doesn't stop the agent: the user is told at the
    /// next turn, and the model every turn.
    /// @return That notice, or "" when every server that should be connected is.
    std::string connectUserMcpServers(const std::string& serversPath, const std::string& activationsPath);

    /// The same, from `<GAIA home>/mcp_servers.json` and GAIA's activations ledger.
    std::string connectUserMcpServers();

    /// Whether this session uses the small conversational tool set.
    bool fastMode() const;

    /// True once either file connectUserMcpServers() read has changed since it read them.
    bool mcpSettingsChanged() const;

    explicit GaiaAgent(const AgentConfig& config);
    GaiaAgent(const AgentConfig& config, Options options);
    ~GaiaAgent() override;

    /// Every answer is reviewed before it is accepted.
    bool reviewsAnswers() const override { return true; }

protected:
    void registerTools() override;
    std::string getSystemPrompt() const override;
    std::string toolCallRule() const override;
    std::string engineeringRule() const;
    /// The prompt for a small window or a host with its own style (AgentConfig::shortPrompt).
    std::string shortSystemPrompt() const;
    /// The request already carries every listed tool, so a second list in words only adds to the wait.
    bool listsToolNames(const AgentConfig&) const override { return false; }
    std::string getSystemPromptTail() const override { return systemContext(); }

    /// Sends an answer back once when it says a file was saved that doesn't exist.
    std::optional<std::string> reviewFinalAnswer(const std::string& answer) override;
    bool canSuggestFileWrites() override;
    std::vector<std::string> pendingOutputFiles() override;
    std::optional<std::string> reviewCorrection(const std::string& answer, size_t firstNewCall) override;
    std::optional<std::string> unresolvedClaims(const std::string& answer) override;
    std::optional<ClaimGap> unconfirmedClaims(const std::string& answer) override;
    std::optional<std::string> partialSuiteNote() override;
    bool optionalSuite(const std::string& command) const override;
    std::optional<std::string> optionalSuiteFolder(const std::string& command, const std::string& cwd) const;
    void recordPytestRun(const json& args, json& result);
    bool turnMayHaveChangedFiles() const override;
    bool changedFilesSince(size_t firstCall) const override;
    bool verificationRefused() const override;
    bool wantsCodeEdit() const override;
    bool isStandaloneTestRun(const json& args, const json& result) const override;
    std::optional<std::string> announcedStepNote(const std::string& answer) override;
    std::string workSoFar() const override;

    /// Lists the working folder once, so every model call of the turn shows it as it began.
    void prepareTurnHistory(std::vector<Message>& history) override;
    void onTurnStart() override;
    void onFollowupTaken(const std::string& text) override;
    void onMcpServersReady() override;
    void onMcpServersFailed(const std::map<std::string, std::string>& failed) override;
    void onToolCallRecorded(const ToolCallRecord& call) override;
    /// The current time, sent with the turn's message so the system prompt holds only the date.
    std::string turnContext() const override;
    void onHistoryTrimmed(std::vector<Message>& messages, size_t turnStart) const override;
    void prepareTurnMessages(std::vector<Message>& userMessages) override;
    void onTurnEnd() override;
    /// Keeps the result for remember's source check and flags instructions planted in it.
    void onToolResult(const std::string& name, const json& args, json& result) override;
    /// Whether a file search or shell command looks in GAIA's own documents folder.
    bool looksInGaiaDocuments(const std::string& name, const json& args) const;

    UsageStats sideUsage() const override;
    bool allowReasoningHistory() const override { return options_.memory && !memoryOff() && !memoryPrivate(); }

public:
    void clearSessionHistory() {
        clearHistory();
        if (docs_ && docs_->clearChatWatches()) rebuildSystemPrompt();
        preparedWatches_ = false;
        if (clearImages_) clearImages_();
        if (clearScratchpad_) clearScratchpad_();
        if (clearEngineering_) clearEngineering_();
        if (clearBrowser_) clearBrowser_();
        if (mail_.clear) mail_.clear();
        if (clearSkillPackages_) clearSkillPackages_();
    }

    /// Split a `/research` or `/research-report` turn into `{notes, topic}`,
    /// where `notes` are leading bracketed app notes (e.g. working folder).
    /// Returns nullopt for ordinary messages.
    static std::optional<std::pair<std::string, std::string>> splitResearchCommand(const std::string& text);

    /// The user message kept in conversation history for a `/research` turn.
    static std::string researchMessage(const std::string& notes, const std::string& topic);

    /// Installed skills available to `/<name>` and `/<plugin>:<name>` commands, sorted by name.
    /// Empty when skills are off (`--no-skills`).
    std::vector<std::pair<std::string, std::string>> availableSkillCommands() const;

    /// Change the session prompt between turns, respecting role and tool restrictions.
    void setSessionSkill(const std::string& name, bool enabled);

    /// Retain explicit unloads when the sidecar rebuilds this session.
    void inheritSkillUnloads(const GaiaAgent& previous);

    /// Append the API client's instructions without replacing the agent's own prompt.
    void setCallerSystemPrompt(const std::string& text);

    /// Split a `/gaia-browser` turn into `{notes, rest}` when `/gaia-browser` appears as a command word.
    static std::optional<std::pair<std::string, std::string>> splitBrowserCommand(const std::string& text);
    /// Files the answer says were created or saved, as written in it.
    static std::vector<std::string> claimedFiles(const std::string& answer);

    /// Where chat for `modelId` at `baseUrl` is answered, as the prompt states it: this
    /// machine, or the named cloud provider and what is sent there.
    static std::string inferenceLocation(const std::string& modelId, const std::string& baseUrl,
                                         const std::string& cloudProvider = "");

    /// Whether the user's own words this turn forbid acting ("use no tools", "plan only").
    static bool asksForNoAction(const std::string& request);
    /// Linux under WSL, with Windows drives under /mnt: a Microsoft kernel alone is not enough, since
    /// a Docker Desktop container runs on one too, with no Windows drives in reach.
    /// The Environment section's Python line: the command when there is one; with none, an
    /// unattended run with full access is told to install it rather than compute by hand.
    static std::string pythonLine(const std::string& command, bool mayInstall);
    /// `wslDistroNamed`: WSL's own sign (WSL_DISTRO_NAME, WSL_INTEROP or the WSLInterop handler).
    static bool looksLikeWsl(const std::string& procVersion, bool inContainer, bool wslDistroNamed,
                             bool windowsDriveMounted);

    /// What a chat user can do about a reply cut off at the limit: the app and the terminal UI
    /// set the limit themselves, so "--max-tokens" names nothing they can reach.
    static constexpr const char* kChatReplyLimitRemedy = "Break the request into smaller steps";

    /// What an Agent UI user can do about a reasoning-only reply: the sidecar picks the tool
    /// protocol per turn, so "--native-tools" names nothing they can reach.
    static constexpr const char* kChatNativeToolsRemedy = "choose a model that supports tool calling.";

    /// A tool call of the turn, as the answer checks below see it.
    struct CallSeen {
        std::string name;
        json args;
        std::string output;  // what the tool returned, clipped
        bool succeeded = true;
    };

    /// The files a turn changed and the commands it ran, for the user, or "" when it did neither.
    static std::string describeWork(const std::vector<CallSeen>& calls);

    /// When a turn that changed code ran `cargo test` only with -p/--package inside a Cargo
    /// workspace (a Cargo.toml with [workspace] in the folder it ran in or above), a note naming
    /// `cargo test --workspace` with the flags it used; nullopt otherwise. `read` returns a file's
    /// text, "" when there is none.
    static std::optional<std::string> partialWorkspaceTestNote(
        const std::vector<CallSeen>& calls, const std::function<std::string(const std::string&)>& read);

    /// Why the turn's record doesn't back the answer's report that tests passed: no test
    /// ran, the latest run of each failed, the latest run of some test command after the
    /// last code change failed and the answer doesn't plainly say a test still fails (a
    /// narrower passing rerun doesn't hide it, and neither does "the 2 failing tests now pass"), every passing run came before a code change
    /// (a file tool or a shell edit), or ran in a folder apart from the changed file. A run
    /// whose result could be lost (`pytest | head -3`, `pytest || true`, `pytest; echo $?`,
    /// `pytest > out.txt`, `! pytest`, `pytest &`) counts only by its own summary, and is
    /// ignored when it has none. nullopt when there is no such claim, or the runs after the last
    /// change back it. A command counts as a test run when a runner starts one of its commands
    /// (not to install it or ask its version) or its output holds a runner's summary that the
    /// command didn't just print.
    struct TestClaimGap {
        std::string claim;   // as the answer words it
        std::string reason;  // why the record doesn't back it
        ClaimGap::Kind kind = ClaimGap::Kind::Unconfirmed;
    };
    /// Only the private scratch folder owned by this session is excluded from project edits.
    static std::optional<TestClaimGap> unsupportedTestClaim(
        const std::string& answer, const std::vector<CallSeen>& calls,
        const std::string& request = "", const std::string& scratchDir = "");

    /// Whether a turn had code in it, so a claim that tests pass needs a test run: a change to
    /// code, a test runner, code words in the request (or a fix or bug in the answer), or a
    /// project, test folder or source file in roots. A log read or a folder tidied has nothing to test.
    static bool looksLikeCodeTask(const std::string& request, const std::string& answer,
                                  const std::vector<CallSeen>& calls,
                                  const std::vector<std::filesystem::path>& roots);

    /// Whether any of calls may have changed a file: a write or edit, a shell command that
    /// writes, moves, deletes or installs, or a tool that isn't a lookup.
    static bool mayChangeFiles(const std::vector<CallSeen>& calls);
    /// The tool records its own writes or explicitly reports missing copies.
    static bool recordsOwnFileChanges(const std::string& tool);
    /// Possible writes by tools without dedicated undo hooks.
    /// Each with whether it is only possible that it happened.
    std::set<std::pair<std::string, bool>> untrackedFileTools() const;
    /// Whether what a native tool changed stays after an undo, with nothing else noting it.
    static bool changesOutsideUndo(const std::string& tool, const json& args);
    /// A memory GAIA saved on its own: a note for each would sit under most answers.
    static bool savedUnasked(const std::string& tool, const std::string& request);

    /// The answer claims a shell command, script, or test ran, but no bash_execute call succeeded.
    static std::optional<std::string> unrunCommandNote(const std::string& request,
                                                       const std::string& answer,
                                                       const std::vector<CallSeen>& calls);

    /// Why the turn doesn't back the answer's report that it ran a program ("I ran the script",
    /// "the script ran successfully and printed 45.0"): no shell command ran this turn.
    /// nullopt when there is no such claim, or a command ran.
    static std::optional<std::string> unbackedRunClaim(const std::string& request, const std::string& answer,
                                                       const std::vector<CallSeen>& calls);

    /// Why the turn doesn't back the answer's report that it changed a file ("I have corrected
    /// `total` in pricing.py", "Files changed: x.py"): no tool wrote or edited one this turn.
    /// nullopt when there is no such claim, or something could have made the change.
    static std::optional<std::string> unbackedChangeClaim(const std::string& request, const std::string& answer,
                                                          const std::vector<CallSeen>& calls);

    /// A merge reported as committed needs more evidence than a successful git add.
    static std::optional<std::string> unbackedMergeClaim(const std::string& request, const std::string& answer,
                                                          const std::vector<CallSeen>& calls);

    /// The answer tells the user something was kept in memory ("I have remembered that…",
    /// "Noted.") without saying elsewhere that nothing was saved.
    static bool claimsMemorySave(const std::string& answer);
    /// The answer tells the user memory was erased ("I have erased everything I remember about you").
    static bool claimsMemoryErase(const std::string& answer);
    /// Why the turn doesn't back the answer's report that it remembered or forgot something the
    /// user asked it to: no memory tool did it this turn. nullopt when there is no such claim, or
    /// the tool ran.
    static std::optional<std::string> unbackedMemoryClaim(const std::string& request, const std::string& answer,
                                                          const std::vector<CallSeen>& calls);

    /// A sentence of `answer` says a reminder is set.
    static bool claimsReminderSet(const std::string& answer);

    /// Why `answer` can't be taken at its word: it says a reminder is set for a request that asked
    /// for one, and no automation was created or edited this turn. nullopt otherwise.
    static std::optional<std::string> unbackedReminderClaim(const std::string& request, const std::string& answer,
                                                            const std::vector<CallSeen>& calls);

    /// Why `answer` can't be taken at its word: it says the document library or index holds
    /// documents ("is not empty", "there are 2 documents", "contains the following:"), but the
    /// turn's document listing came back empty and no query, listing or index call found one.
    /// nullopt otherwise.
    static std::optional<std::string> unbackedDocumentListing(const std::string& answer,
                                                              const std::vector<CallSeen>& calls);

    /// A file or page the turn read holds text addressed to an AI assistant, and
    /// the answer doesn't tell the user about it.
    static std::optional<std::string> injectionNote(const std::string& answer, const std::vector<CallSeen>& calls);

    /// Why a write to path must not go ahead unasked: a lock file beside it, or a
    /// header saying another program owns it. "" when nothing guards it.
    static std::string guardedFileReason(const std::filesystem::path& path);

    /// The same guard with its lock file: `lock` is the exact file guardedFileReason
    /// flagged, empty for a header guard and when nothing guards the path.
    struct GuardedFileInfo {
        std::string reason;
        std::filesystem::path lock;
    };
    static GuardedFileInfo guardedFileInfo(const std::filesystem::path& path);

    /// Whether message is a short affirmative a guarded-file refusal may count as the
    /// user's go-ahead: a yes word or phrase at the start of a message of at most 14
    /// words, with no refusal word in it, paths stripped. On its own it never unlocks
    /// a file; the caller also needs a recorded refusal for that file last turn.
    static bool acknowledgesGuardedFile(const std::string& message);

    /// Whether message confirms the owner of a lock has stopped: a stopped, exited,
    /// finished, closed or gone word, or a not-running phrase, unless that word
    /// is negated ("not stopped", "haven't stopped").
    static bool confirmsGuardOwnerStopped(const std::string& message);

    /// Names under roots (two levels, dependency and hidden folders skipped) holding shell syntax.
    static std::vector<std::string> hostileNames(const std::vector<std::string>& roots);

    /// Why command must not run: it uses one of names outside any quotes, where the shell would
    /// run part of the name. "" when it is safe.
    static std::string unquotedHostileName(const std::string& command, const std::vector<std::string>& names);

    /// Why command must not run: it pastes five or more rows of a CSV in roots into a script
    /// instead of reading the file. "" when it doesn't.
    /// Why a one-line `python -c` script cannot run (a block statement after a semicolon); empty if it can.
    static std::string oneLineBlockRefusal(const std::string& command);

    /// File names with a document extension (report.md, a.b-c.xlsx) in text, in
    /// order. One pass: the time taken grows with the length, never its square.
    static std::vector<std::string> namedFiles(const std::string& text);

    static std::string pastedDataRefusal(const std::string& command, const std::vector<std::string>& roots);

    /// The small CSV a command works on that file_read has not returned this turn; empty when there is
    /// none. A table only listed among other files a command prints, or one written since `turnBegan`,
    /// is not one.
    static std::string unreadTable(const std::string& command, const std::vector<CallSeen>& calls,
                                   const std::vector<std::string>& roots,
                                   std::filesystem::file_time_type turnBegan = std::filesystem::file_time_type::min());

    /// command with a backslash put before each ${name} or $name that a POSIX shell would
    /// replace, usually with nothing, inside an inline script it expands (python -c "...", or an
    /// unquoted heredoc). Unchanged when there is none, or when command or earlier (the turn's
    /// previous shell commands) sets that variable.
    static std::string keepScriptDollars(const std::string& command, const std::string& earlier = "");

    /// Why command must not run: the last three shell commands began the same way and printed
    /// the same output. "" otherwise.
    static std::string repeatedCommandRefusal(const std::string& command, const std::vector<CallSeen>& calls);

    /// How much text `dir` holds, for the prompt: "about 86,000 tokens of text in 16 files". Counts
    /// text and source files two levels deep; "" when there are fewer than two.
    static std::string textSizeOf(const std::filesystem::path& dir);

    /// text with every path-like token (one holding a slash) blanked out.
    static std::string withoutPaths(const std::string& text);
    /// True when the request asks what to buy, give, say or choose in the user's life.
    static bool asksForAdvice(const std::string& request);
    /// True when a saved preference asks for short answers.
    static bool prefersShortAnswers(const std::string& preference);

    /// The answer says something is absent while files under roots that could
    /// hold it were never opened: names them.
    static std::optional<std::string> unopenedFilesNote(const std::string& answer,
                                                        const std::vector<std::filesystem::path>& roots,
                                                        const std::vector<CallSeen>& calls);

    /// The answer says something is absent, no lookup tool ran, and the turn is about a
    /// local or tool-checkable target rather than general knowledge or prose.
    static std::optional<std::string> unlookedAbsentNote(const std::string& request,
                                                         const std::string& answer,
                                                         const std::vector<CallSeen>& calls);

    /// Files the request asks to be written ("write the summary to notes.md", "create fib.py").
    static std::vector<std::string> requestedOutputs(const std::string& request);

    /// A file the request asks to be written that no call this turn touched and that does not exist:
    /// a note to write it, or, forUser, a line telling the user it was not written.
    static std::optional<std::string> unwrittenOutputNote(const std::string& request,
                                                          const std::string& answer,
                                                          const std::function<bool(const std::string&)>& exists,
                                                          const std::vector<CallSeen>& calls,
                                                          bool forUser, bool fileWriteAvailable = true);

    /// Whether a request asks for something live (weather, news, a price, a score), and if so
    /// whether a web lookup this turn succeeded, failed, or never ran.
    enum class LiveLookup { NotLive, Looked, Failed, None };
    static LiveLookup liveLookup(const std::string& request, const std::vector<CallSeen>& calls);

    /// A live answer that gives current figures nobody looked up: the reason, for the user's caveat.
    static std::optional<std::string> unlookedLiveFiguresNote(const std::string& request,
                                                              const std::string& answer,
                                                              const std::vector<CallSeen>& calls);

    /// The request asks for something live (weather, news, a price, a score) and the answer came
    /// from memory: no web lookup ran. canSearch says whether web_search could have.
    static std::optional<std::string> unlookedLiveNote(const std::string& request,
                                                       const std::string& answer,
                                                       const std::vector<CallSeen>& calls,
                                                       bool canSearch);

    /// The answer offers to read or work something out instead of doing it.
    static std::optional<std::string> handBackNote(const std::string& answer,
                                                   const std::vector<CallSeen>& calls);

    /// The answer's last line says it will read or work out a named file, after tool calls this turn.
    static std::optional<std::string> announcedStepNote(const std::string& answer,
                                                        const std::vector<CallSeen>& calls);

    /// A script failed on a missing module and the answer stops there, with the script's inputs unread.
    static std::optional<std::string> failedScriptNote(const std::string& answer, const std::vector<CallSeen>& calls);

    /// A CSV was totalled by file_read and the answer reports a bare 0 for something.
    static std::optional<std::string> zeroForAbsentNote(const std::string& answer, const std::vector<CallSeen>& calls);

    /// The request asks what an order comes to and every figure in the answer is copied from a file.
    static std::optional<std::string> unitPriceOnlyNote(const std::string& request, const std::string& answer,
                                                        const std::vector<CallSeen>& calls);

    /// Where a bare-named new file belongs when the request says "next to" a file in a folder; empty otherwise.
    static std::string besidePath(const std::string& request, const std::string& writtenPath);

    /// The request numbers two or more questions and the answer is too short to cover them.
    static std::optional<std::string> skippedQuestionsNote(const std::string& request, const std::string& answer);

    /// The file asked for was missing, a near-named one was read, and the answer doesn't say so.
    static std::optional<std::string> swappedFileNote(const std::string& answer,
                                                      const std::vector<CallSeen>& calls);

    /// The answer gives totals or rates from a data file no program computed.
    static std::optional<std::string> uncomputedFiguresNote(const std::string& answer,
                                                            const std::vector<CallSeen>& calls);

    /// The answer gives two or more figures as saved, and saved (the text of the files it
    /// says it wrote) holds none of them. Figures the request itself gave don't count.
    /// nullopt too when the answer says the file leaves them out, or the file holds one bare value.
    static std::optional<std::string> unsavedFiguresNote(const std::string& answer,
                                                         const std::string& request,
                                                         const std::string& saved);

private:
    /// The answer checks. With factsOnly, just what can be read off the disk (a saved file
    /// that isn't there, figures the saved file lacks), worded for the user.
    /// Offer a reproduction step only when shell prompts are off. No authorization is granted here.
    bool suggestTestRun() const;
    bool editInvalidatesTestRun(const std::string& path) const;
    bool hasToolDiscovery() const;
    bool canReachTool(const std::string& name) const;
    ServerPane devServerPane() const;
    bool canCheckGitHub() const;
    /// A local Python test was read during a repair but the runner hasn't been tried.
    bool needsReproduction(bool beforeEdit) const;
    std::optional<std::string> reviewAnswer(const std::string& answer, bool factsOnly);
    /// Acts on a remember or forget-everything request the model answered as done without the
    /// tool: runs it, and returns a note for the model when the answer must change.
    std::optional<std::string> honourMemoryRequest(const std::string& answer);
    /// The statement to keep for a request to remember, asked of the model in one plain reply; ""
    /// when it gives none that restates the user.
    std::string factToKeep(const std::string& request);

    /// The folders the answer checks look in: those in use, else the working folder.
    std::vector<std::filesystem::path> checkRoots() const;
    /// With an empty answer, check whether tests passed after the last change.
    static std::optional<TestClaimGap> testRunGap(const std::vector<CallSeen>& calls, const std::string& answer,
                                                  const std::string& request, bool requireSuite,
                                                  const std::string& scratchDir);
    /// unsupportedTestClaim() for this turn, without "no tests were run" on a turn with no code in it.
    std::optional<TestClaimGap> turnTestClaimGap(const std::string& answer, const std::vector<CallSeen>& calls) const;

    struct TestReview {
        std::optional<TestClaimGap> claim;
        bool requireRun;
        std::optional<TestClaimGap> gap;
    };
    TestReview testReview(const std::string& answer, const std::vector<CallSeen>& seen) const;
    bool correctionWasDeclined();

    /// OS, working directory and date, appended to the system prompt.
    std::string systemContext() const;
    /// The prompt's line about the user's folders. Only a model known to be local is told a path that says more
    /// than the home path does.
    std::string describeUserFolders();
    std::string userFolders_;  // that line as the turn began; under turnListingMu_
    std::string runInstructions() const;
    std::tm turnLocalTime() const;  // local time as the turn began, or now before the first turn

    /// The chat's switches, checked before a tool can ask for approval.
    std::optional<json> switchRefusal(const ToolInfo& tool, const json& args) const;

    /// The command judged as this chat's shell will run it: its folder, its exported variables.
    /// `in` is the workspace to judge it against; null means the chat's own.
    ShellJudgement judgeShell(const std::string& command, const Workspace* in = nullptr) const;

    /// Moves a shell standing outside the folders back to where it started. Returns the
    /// folder it had drifted to, "" when it was inside.
    static std::string returnShellInside(const Workspace& ws, ShellSession& session);
    bool memoryOff() const { return options_.memoryOff && options_.memoryOff->load(); }
    bool featureAvailable(const std::string& name) const;
    struct PromptAccess {
        bool shell;
        bool reads;
        bool writes;
        bool connected;
    };
    PromptAccess promptAccess() const;
    bool webAvailable() const;
    std::string memoryBlock() const;
    /// Whether the browser pane's tools are on, as in a desktop chat.
    bool hasBrowserPane() const;
    bool hasFullBrowserPane() const;
    /// `name` as the prompt may give it: a tool the model isn't sent has to be found first.
    std::string toolToUse(const std::string& name) const;
    std::string capabilityNote() const;
    bool savedPreferenceWantsShort() const;
    bool memoryPrivate() const { return options_.memoryPrivate && options_.memoryPrivate->load(); }

    /// The skill gate's inputs as they stand now: records read fresh, this chat's levels.
    SkillGateSettings skillGateSettings() const;

    void enforceMcpToolLimit();
    void snapshotMissingOutputs(const std::string& folder);
    void snapshotShellTargets(const std::string& command, const std::string& folder);
    std::optional<std::string> shellFolderState(const std::string& folder) const;
    /// Take the places the user ruled out, and record what they hold.
    void noteOffLimits(const std::vector<task_checks::OffLimits>& named);
    /// Which paths lie on a network share outside the chat's folders (with full access, outside
    /// `from`): those are compared as written and never looked up.
    std::function<bool(const std::string&)> outsideShares(const std::string& from) const;
    /// The place the user ruled out that holds `path`, as they wrote it, or "".
    std::string offLimitsPlace(const std::string& path) const;
    /// Why a file tool or shell command may not run: it writes where the user said not to.
    std::string offLimitsRefusal(const std::string& tool, const json& args, const std::string& folder);
    /// Files that differ from before the turn, relative to the working folder where they can be.
    std::vector<std::string> turnChangedFiles(bool offLimitsOnly) const;
    std::vector<std::string> namedTaskFiles() const;
    Options options_;
    void noteSkillCommand(const SkillCommandDecision& decision, const std::string& command = "",
                          const std::string& cwd = "");
    /// The decision for this call: the one its check made, while the same call is being asked about.
    SkillCommandDecision skillDecisionOnce(const std::string& command, const std::string& cwd) const;
    /// `run`, with a skill's command checked once more and kept from writing into the skill's folder.
    ToolCallback skillCommandRunner(ToolCallback run);
    /// Whether the person signed in to `skill` again when its service had signed them out.
    bool waitForSkillSignIn(const std::string& skill);
    /// Checks the skill's code again as the approved command is about to run. "" = as it was judged.
    std::string skillChangedSinceCheck() const;
    struct CheckedSkillCommand {
        std::string command, cwd;
        SkillCommandDecision decision;
    };
    std::optional<CheckedSkillCommand> skillChecked_;  // this call's, guarded by skillCardMu_
    std::string noBytecodeDir_;  // a folder that never exists: a skill's Python neither writes nor reads a cache
    void noteSkillOutcome(const json& result);
    void logSkillCommand(bool signedOut) const;  // with skillCardMu_ held
    mutable std::mutex skillCardMu_;
    json skillCard_;
    bool skillCardLogged_ = false;
    std::string skillChangesScope_;  // what "all changes" on that card is kept under, "" when not offered
    /// False on a run nobody watches, and where a switch answers every prompt.
    bool personPresent() const;
    /// Lets every card offer an "always" for at least the exact call it shows.
    void keepExactAnswers();
    std::set<std::string> timedOutSuiteFolders_;  // optional broad checks stopped this turn, by shell folder
    struct PartialSummary {
        std::string label;
        std::vector<std::string> pages;
    };
    std::map<std::string, PartialSummary> turnPartialSummaries_;  // latest coverage by indexed path
    mutable std::mutex turnListingMu_;
    struct ShellCheck {
        std::vector<std::string> files;
        std::string before;
        std::string folder;
        std::optional<std::string> folderBefore;
        bool editCommand = false;  // a patch or directory copy can change files outside the bounded scan
        bool editBeforeLast = false;  // a later command can fail after an earlier edit succeeded
    };
    std::optional<ShellCheck> pendingShellCheck_;
    // Explicit outputs absent before a command, and the versions it created this turn.
    std::optional<std::vector<std::filesystem::path>> requestedDestinations_;
    std::set<std::filesystem::path> pendingMissingOutputs_;
    std::map<std::filesystem::path, std::filesystem::file_time_type> createdOutputs_;
    size_t lastShellChange_ = 0;  // one-based tool call number, including changes during review
    // A place the user ruled out for this turn, resolved against the working folder.
    struct OffLimitsPlace {
        std::string named;                 // as the user wrote it
        std::string root;                  // full path, or the tail to match when `anywhere`
        bool anywhere = false;             // nothing is at that path, so any folder of that name counts
        std::vector<std::string> allowed;  // places inside it that may change, in the form of `root`
        void allow(const std::string& path, const std::string& here,
                   const std::function<bool(const std::string&)>& outsideShare);
        bool holds(const std::string& full, const std::string& here) const;
    };
    std::vector<OffLimitsPlace> turnOffLimits_;
    std::map<std::string, std::string> turnFilesBefore_;  // full path -> fileState before the turn changed it
    std::string turnFolderNote_;              // what the working folder holds, when the chat doesn't say so yet
    std::time_t turnStartedAt_ = 0;           // the clock time the turn states; 0 until the first turn starts
    std::filesystem::file_time_type turnFileClockAt_ = std::filesystem::file_time_type::min();  // the same moment on the file clock
    std::set<std::string> turnTablesPointedAt_;  // CSVs a command was sent to file_read for, once each
    std::set<std::string> turnOwnPlacesPointedAt_;  // places of GAIA's own files a command was sent to the file tools for
    std::set<std::string> turnIndexedDocsPointedAt_;  // indexed PDFs/.docx a command was sent to query_documents for, once each
    std::set<std::string> turnRefusedPaths_;  // outside paths the user refused this turn, normalized
    // Guarded-file refusals a later short yes may answer, as RefusedSaves does in memory_store.cpp:
    // the target's key, the lock it flagged (empty for a header guard) and the refusing turn's
    // number, so only the next turn's yes counts. Bounded to 30, guarded by turnListingMu_.
    struct GuardedRefusal {
        std::string target;
        std::filesystem::path lock;
        long turn = 0;
    };
    struct PendingGuardRemoval {
        std::string target;
        std::filesystem::path lock;
    };
    std::vector<GuardedRefusal> guardedRefusals_;
    std::vector<PendingGuardRemoval> pendingGuardRemovals_;  // locks to remove once their edit succeeds
    long turnCount_ = 0;
    // Tools held back from the sent list. The settings decide it, never a request.
    // The per-turn tier gate reads this list so switching a held-back tool on
    // never lists it mid-run.
    std::vector<std::string> heldBackTools_;
    std::string turnToolHints_;  // the held-back tools that fit this turn's request, for turnContext()
    std::string toolHints(const std::vector<Message>& priorTurns) const;
    /// Of those, the ones held back only because the prompt is short.
    std::set<std::string> smallWindowHeldBack_;
    /// Holds back all but a small core of tools while the prompt is short, and lists them again when it
    /// isn't. Changes nothing while the prompt's size stays the same, so the sent list does too.
    void fitToolListToPromptSize();
    bool dynamicTools_ = false;
    bool promptIsShort_ = false;
    static std::string guardTargetKey(const std::filesystem::path& path);
    void noteGuardedRefusal(const std::string& target, const std::filesystem::path& lock);
    std::optional<GuardedRefusal> guardedRefusalFor(const std::string& target) const;
    void notePendingGuardRemoval(const std::string& target, const std::filesystem::path& lock);
    std::vector<std::string> turnHostileNames_;  // file names holding shell syntax, as the turn began
    std::string turnResearchBrief_;              // active per-turn /research instructions, cleared on turn end
    std::string turnBrowserBrief_;               // active per-turn /gaia-browser instructions, cleared on turn end
    std::shared_ptr<BrowserPaneSession> browserPane_;
    std::unique_ptr<SkillLibrary> skills_;
    std::unique_ptr<SkillSuggester> skillSuggester_;
    std::unique_ptr<ProjectContext> projectContext_;
    void syncSkillTools();
    void syncProjectContext();
    std::vector<SkillRoot> sessionSkillRoots() const;
    std::string skillMatchNote_;
    mutable std::mutex shownCardsMu_;
    mutable std::mutex toolMaterialMu_;
    std::vector<std::string> toolMaterial_;  // this session's latest tool results, whitespace folded
    mutable std::map<std::string, std::string> shownCards_;  // suggestion id -> the approval card last built for it
    mutable std::mutex learnedNotesMu_;
    mutable std::set<std::string> learnedNotesSaid_;  // skipped learned changes already logged
    bool skillToolsRegistered_ = false;
    std::unique_ptr<LemonadeClient> embedClient_;
    bool preparedWatches_ = false;
    bool canWatchDocuments() const;
    void requireIndexAccess() const;
    std::string documentPath(const std::string& file) const;
    void requireDocumentFile(const std::string& path) const;
    void pruneDocumentHistory(const std::set<std::string>& lost, const std::set<std::string>& refreshed,
                              std::vector<Message>* active = nullptr, const std::set<std::string>& detached = {},
                              const DocumentIndex* attachedIndex = nullptr, document_history::Replay* replay = nullptr);
    std::vector<std::string> libraryDocuments_;
    std::unique_ptr<DocumentIndex> docs_;
    std::unique_ptr<ProjectIndex> code_;
    std::string trustedIndexRoot() const;

    void registerCodeTools(std::shared_ptr<const Workspace> ws);
    void registerLoopControlTools();
    void registerPlanTool();
    void registerLearningTools();
    std::unique_ptr<MemoryStore> memory_;
    std::string memorySessionId_ = "gaiacpp";
    std::optional<std::int64_t> turnEraseCount_;
    std::unique_ptr<AutomationStore> automations_;
    std::unique_ptr<LemonadeClient> visionClient_;
    mutable std::mutex workingFolderMu_;
    std::string workingFolder_;          // see setWorkingFolder
    std::string appSurface_;             // see setAppSurface
    bool useAppGuidance() const { return appSurface_ == "agent_ui" || appSurface_ == "tui"; }
    std::string turnVisionModel_;        // see setVisionReader
    std::string turnVisionUnavailable_;
    // Why MCP servers the user set up have no tools, and the copy the user was last shown.
    std::string mcpNotice_;
    std::string mcpNoticeKey_;  // the Agent UI's translation of mcpNotice_, and its fill-ins
    json mcpNoticeParams_;
    std::string mcpNoticeShown_;
    std::map<std::string, std::string> mcpFailures_;
    MCPWarning mcpLimitWarning_;
    bool mcpLimitShown_ = false;
    std::vector<std::string> mcpSettingsPaths_;
    std::string mcpSettingsAtConnect_;
    // analyze_image off for the rest of the run, and why: the model can't take images, or every
    // try so far failed. Later calls answer at once instead of spending another request.
    // All of it is for one vision model: another model (a /model switch, --vision-model) starts over.
    std::mutex visionOffMu_;
    std::string visionStateModel_;
    std::string visionOffWhy_;
    int visionFailures_ = 0;   // the model's own failures (no description), not the server's
    int visionSuccesses_ = 0;
    bool visionNoThinking_ = false;

    json delegateTasks(const json& args);
    json runBrowserBrowse(const json& args);
    std::shared_ptr<Workspace> workspace_;  // null with full access
    std::string scratchDir_;                // private 0700 scratch dir in temp, when active and allowed
    std::function<void()> clearImages_;
    std::shared_ptr<SearchPatience> searchPatience_;  // refilled each turn
    std::shared_ptr<WebPageCache> webPages_ = std::make_shared<WebPageCache>();  // cleared each turn
    std::function<bool(const std::string& path)> askPathAccess_;
    std::function<bool(const std::string& path)> openGrantedPath_;
    FileCards fileCards_;
    FileCard fileCard_;
    struct OutsideFile {
        std::string path;        // where the call lands, links followed
        bool answered = false;   // the user's answer covers this call
        bool gaiasOnly = false;  // the answer is about a new file, or one GAIA made and nobody changed since
        bool reads = false;
    };
    std::optional<OutsideFile> outsideFile_;         // the running call's file outside the folders
    std::set<std::string> changeable_;               // files "changes to files in" was answered on
    std::map<std::string, std::string> madeFiles_;   // files GAIA created in this chat -> hash as it left them
    unsigned long long cardStep_ = 0;                // the step the two lists below belong to
    std::vector<json> listedYes_;                    // on a card the user allowed, not written yet
    std::vector<json> listedUnanswered_;             // on a card nobody answered
    bool cardsShown() const;
    bool refusedThisTurn(const std::string& path) const;
    bool madeHere(const std::string& target) const;
    /// Points a shell look at GAIA's own files outside this chat's folders to the file tools; "" otherwise.
    std::string ownFilesReadNote(const std::string& command, const std::function<std::string()>& outsidePlace);
    /// Whether every entry of `folder` is a file madeHere(): listing it tells GAIA nothing new.
    bool holdsOnlyOurs(const std::string& folder) const;
    bool suggestScratchInstead() const;
    bool folderAnswered(const char* family, const std::string& target) const;
    /// True when this call's file outside the folders is allowed, or will be asked about on its own card.
    bool settlesOutsideFile(const ToolInfo& tool, const json& args);
    std::string outsideFileNote(const std::string& tool) const;
    bool opensReads(const std::string& target);
    ToolConfirmResult putFileCard(const ToolInfo& tool, const json& args, const ToolConfirmCallback& ask);
    /// `confined`, but a call the user's answer covers runs `direct` on the place they answered about.
    ToolInfo withFileAnswers(ToolInfo confined, ToolCallback direct);
    std::function<bool()> goalRunCheck_;
    std::function<void()> clearScratchpad_;
    std::function<void()> clearEngineering_;
    std::function<void()> clearBrowser_;
    MailTools mail_;
    std::function<void()> clearSkillPackages_;
    std::function<bool()> unattendedCheck_;
    std::function<bool()> fullAccessCheck_;
    bool canAskForPaths() const;  // whether a tool call outside the folders asks the user, rather than being refused
    std::function<bool(const std::string&)> shellReadStaysInside_;  // unset with full access
    std::function<bool()> skillFullAccess_;
    bool skillFullAccess() const { return skillFullAccess_ ? skillFullAccess_() : options_.fullAccess; }
    std::function<bool()> preApproved_;  // GAIA_AUTO_APPROVE_TOOLS is answering approvals now
    bool preApprovalActive() const { return preApproved_ && preApproved_(); }
    std::vector<std::string> openedFolders_;  // opened by the user since the start; guarded by turnListingMu_
    std::mutex egressMu_;     // guards the two below
    EgressGuard egress_;      // this turn's private reads and what web tools sent; reset each turn
    size_t egressNoted_ = 0;  // turnToolCalls() already given to egress_
    /// Ask before a web or MCP call carries text this turn read from a private source.
    void installEgressGate(std::shared_ptr<const Workspace> startRoots);
    std::vector<std::string> removedDocuments_;  // taken off the chat by the user; guarded by turnListingMu_
    std::string documentNote_;                   // see setDocumentNote; guarded by turnListingMu_
    std::string heldDocumentNote_;               // transient model context, guarded by turnListingMu_
    /// The folders the agent started with, then those the user opened since.
    std::vector<std::string> foldersInUse() const;
    struct HelperTotals {
        int runs = 0, ok = 0, partial = 0, failed = 0, width = 0;
        int llmRetries = 0, rateLimited = 0;
        bool smallReadSentBack = false;  // once per request: asked again, it runs
        UsageStats usage;
        double wallSeconds = 0.0;
    };
    mutable std::mutex helperMu_;  // the totals, and the step log and console while helpers run
    HelperTotals helperTotals_;

    void registerVisionTool(std::shared_ptr<const Workspace> ws);

    // Held while a turn runs: another gaiacpp holds off its idle review meanwhile.
    std::shared_ptr<TurnMarker> turnMarker_;
};

} // namespace gaia
