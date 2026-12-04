// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GaiaAgent (C++): the general-purpose desktop agent — files, documents, data,
// code, shell and web — built on gaia_core. The native counterpart of the
// Python flagship, packaged for embedding (e.g. `lemonade agents`).

#pragma once

#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include <gaia/agent.h>
#include <gaia/automation_store.h>
#include <gaia/document_index.h>
#include <gaia/file_tools.h>
#include <gaia/lemonade_client.h>
#include <gaia/memory_store.h>
#include <gaia/process.h>
#include <gaia/shell_guard.h>
#include <gaia/skill_library.h>
#include <gaia/web_tools.h>
#include <gaia/workspace.h>

#include "skill_suggester.h"
#include "turn_changes.h"

#include <atomic>
#include <ctime>
#include <filesystem>
#include <functional>

namespace gaia {

class GaiaAgent : public Agent {
public:
    struct Options {
        bool webTools = true;  // web_search and web_fetch (refused while the internet is off)
        bool webOff = false;   // the model is told not to use the web, and shell fetches are refused
        bool skills = true;    // SKILL.md catalog, list_skills, load_skill
        // Corrections to skills kept in memory are applied when a skill loads, as on the Python agent.
        bool learnedSkills = true;
        // Folders the tools may touch; empty = the working directory. Ignored
        // with fullAccess, which lets the tools reach anywhere the user can.
        std::vector<std::string> workspaceRoots;
        bool fullAccess = false;
        // Approvals are answered by a switch, not a person (a headless run, MCP, serve). A shell
        // command GAIA can't check then doesn't run: only fullAccess, the user's own choice, runs it.
        bool unattended = false;
        bool documents = true;       // index_document / query_documents
        bool documentsOff = false;   // the user switched document search off: calls and the prompt say so
        std::string embeddingModel;  // empty = keyword-only retrieval
        // Name the skill that clearly fits a request, in the user's message (needs the hint embedder).
        bool skillHints = false;
        // Run a skill's own Python tools through `gaia skill tool-host` when that command is found.
        bool skillToolHost = false;
        std::string skillHostCommand;  // empty = the `gaia` on PATH (or GAIA_SKILL_HOST)
        // The tool sets the host serves, by set name; empty = ask the command (tests name them).
        std::map<std::string, std::vector<std::string>> skillToolSets;
        bool memory = true;          // remember / recall across sessions
        std::string memoryPath;      // empty = MemoryStore::defaultPath()
        // The chat this agent serves: its turns are kept under this id for search_past_conversations
        // and removed with it. Empty = nothing is kept (a one-shot run has no chat to delete later).
        std::string sessionId;
        bool automations = true;     // scheduled reminders, summaries, alerts and triggers
        std::string automationsPath; // empty = AutomationStore::defaultPath()
        bool vision = true;          // analyze_image
        bool visionOff = false;      // the user switched image reading off: calls and the prompt say so
        std::string visionModel;     // empty = the agent's own model
        int visionTimeoutSec = 900;  // one analyze_image call, as long as any model request
        std::string transcribeModel; // empty = no transcribe_audio
        std::string audioBaseUrl;    // empty = the agent's endpoint
        std::string imageModel;      // empty = no generate_image
        bool screenshots = false;    // take_screenshot (off unless asked: privacy)
        bool desktopTools = false;   // clipboard, a desktop notification, the list of open apps
        // The shell this agent's commands run in; unset = one per process.
        std::shared_ptr<ShellSession> shell;
        // Read on every call, so a chat can flip them mid-turn. Unset = on.
        std::shared_ptr<std::atomic<bool>> internetOff;    // nothing that goes online runs
        std::shared_ptr<std::atomic<bool>> memoryOff;      // memory neither read nor written
        std::shared_ptr<std::atomic<bool>> memoryPrivate;  // memory read, nothing saved
        // delegate_task: -1 = as many helpers at once as the model serves, 0 = no such tool,
        // N = that many at once (and the tool is offered to a compact model too).
        int maxHelpers = -1;
        int helperMaxSteps = 30;         // one helper's step budget
        int helperTimeoutSeconds = 600;  // one helper's wall-clock limit
    };

    /// `/name request` as typed, with any host notes that came before it.
    struct SkillCommand {
        std::string name;
        std::string request;
        std::string lead;
    };
    /// The skill command `text` starts with, by shape alone; whether `name` is an installed
    /// skill is the caller's question.
    static std::optional<SkillCommand> parseSkillCommand(const std::string& text);

    /// The skills typing `/<name>` can run now: [{"name", "description"}].
    json skillCommands() const;

    /// The Python agent's tool names, mapped to this agent's name for the same
    /// tool. Skills are written with the Python names.
    static const std::map<std::string, std::string>& skillToolAliases();

    /// The skill tools this agent has built in, as skills name them ("guides/show_recipe").
    static std::set<std::string> builtInSkillTools();
    /// Whether a skill that ships tools of its own can run them here: every one is built in,
    /// or `hostAvailable` and the skill does not come from a .claude/skills folder.
    static bool canRunOwnTools(const SkillLibrary& library, const Skill& skill, bool hostAvailable);
    /// The name a tool is registered under when one of `sets` serves it ("mcp_gaia-email_list_inbox"), or "".
    static std::string servedToolName(const std::map<std::string, std::vector<std::string>>& sets,
                                      const std::string& tool, bool webOff = false, bool compact = false);

    /// Have a host ask the user before a tool is refused a path outside the
    /// folders: `ask` returns true to let that path in for the agent's lifetime.
    /// Never set, such a call is refused with the terminal's --allow-dir advice.
    void setPathAccessPrompt(std::function<bool(const std::string& path)> ask);

    /// Where download_file saves when the call names no folder.
    std::string downloadDefaultFolder() const;

    /// Record the files this turn changes, so a host can undo it; nullptr once the turn is over.
    /// While set, a file is copied before file_write or file_edit touches it (and left alone if the
    /// copy fails), and a shell command or Python run that may write is noted as work the record
    /// can't list.
    void setTurnRecorder(std::shared_ptr<TurnRecorder> recorder);

    /// A question the agent puts to the user mid-turn, and what came back.
    struct UserQuestion {
        std::string message;
        std::vector<std::string> choices;  // offered answers; free text is always allowed too
        int timeoutSeconds = 300;
    };
    struct UserAnswer {
        enum class Kind { Answered, NoAnswer, NoChannel } kind = Kind::NoChannel;
        std::string text;  // the answer, when Answered
    };
    /// Have a host show the user the agent's question and wait for the answer. Never set,
    /// request_user_input tells the model to ask in its reply instead.
    void setUserQuestionPrompt(std::function<UserAnswer(const UserQuestion&)> ask);

    /// Forgets what this chat said so far, for a conversation the user cleared, and starts a new one.
    void forgetConversation();

    /// A question this turn got no answer. Until the next turn, a change must not ride on the
    /// model's guess at it: a host that pre-approves tools asks a person for those calls.
    bool hasUnansweredQuestion() const { return unansweredQuestion_.load(); }

    /// Tool-name globs this run may not see or call. The caller removes the tools present now;
    /// this keeps out the ones that arrive later (a skill's hosted tools, a served tool set).
    void setDisallowedTools(std::vector<std::string> patterns) { disallowedTools_ = std::move(patterns); }

    /// The front-end this turn comes from ("agent_ui", "tui", "cli", "messaging" or ""), so
    /// app_help answers from that app's guide and draws its card only in the Agent UI.
    void setSurface(std::string surface) { surface_ = std::move(surface); }

    /// The next turn carries text the user did not type (a caller pushed earlier turns), so
    /// nothing in it may become a standing skill correction. Mirrors Agent.mark_external_content.
    void markExternalContent() { pendingOutsideContent_ = true; }

    /// Files the user took off this chat; the prompt names them so the model leaves them alone.
    void setRemovedDocuments(std::vector<std::string> paths);

    /// Whether the background goal loop may be running this turn. Unset = never, so
    /// set_loop_state refuses: only a host that runs goals (the sidecar) can say yes.
    void setGoalRunCheck(std::function<bool()> mayBeGoalRun) { goalRunCheck_ = std::move(mayBeGoalRun); }

    /// What the approval card for a shell command must say besides the command: that GAIA can't
    /// check where it reads or writes, and why. "" when the command was checked.
    std::string shellApprovalNote(const std::string& command) const;

    /// The approval line for an automation call, naming the automation an id points to; "" for any other tool.
    std::string automationConfirmSummary(const std::string& tool, const json& args) const;

    /// For create_automation while Discord isn't paired, the line that says before
    /// approval that nothing will deliver it; "" otherwise.
    std::string automationDeliveryWarning(const std::string& tool) const;

    /// delegate_task for this agent: runs read-only helpers on stated tasks.
    ToolInfo delegateTaskTool();

    /// What this turn's helpers did and used, for the run's JSON output.
    json helperStats() const;

    DocumentIndex* documents() { return docs_.get(); }

    /// The scopes learned skill changes are read from in memory: the Python
    /// flagship's own, so a correction it saved applies here too.
    static const std::vector<std::string>& learnedSkillScopes();

    /// Whether learned skill changes apply right now: off with --no-learned-skills or
    /// GAIA_NO_LEARNED_SKILLS, with no memory, and in a chat whose memory is off or private.
    bool learnedSkillsApply() const;

    /// `authored` with this agent's learned changes composed in. Never throws.
    ResolvedSkill learnedSkillBody(const Skill& authored) const;

    /// What the user is told when document search or image reading is needed while switched off.
    static const char* documentsOffNotice();
    static const char* visionOffNotice();

    /// Image files (PNG, JPEG, GIF, WebP, BMP) among `paths`, by extension.
    static std::vector<std::string> imageFiles(const std::vector<std::string>& paths);

    explicit GaiaAgent(const AgentConfig& config);
    GaiaAgent(const AgentConfig& config, Options options);
    ~GaiaAgent() override;

protected:
    void registerTools() override;
    std::string getSystemPrompt() const override;

    /// Sends an answer back once when it says a file was saved that doesn't exist.
    std::optional<std::string> reviewFinalAnswer(const std::string& answer) override;
    std::optional<std::string> unresolvedClaims(const std::string& answer) override;
    std::optional<std::string> unconfirmedClaims(const std::string& answer) override;
    std::optional<std::string> announcedStepNote(const std::string& answer) override;
    std::string workSoFar() const override;

    /// Lists the working folder once, so every model call of the turn shows it as it began.
    void onTurnStart() override;
    void onTurnEnd(const std::string& typed, const json& result) override;
    std::optional<std::string> rewriteUserInput(const std::string& typed) override;
    /// The current time, sent with the turn's message so the system prompt holds only the date.
    std::string turnContext() const override;
    void prepareTurnMessages(std::vector<Message>& userMessages) override;
    void onTurnEnd() override;

    UsageStats sideUsage() const override;

public:
    /// Split a `/research` or `/research-report` turn into `{notes, topic}`,
    /// where `notes` are leading bracketed app notes (e.g. working folder).
    /// Returns nullopt for ordinary messages.
    static std::optional<std::pair<std::string, std::string>> splitResearchCommand(const std::string& text);

    /// The user message kept in conversation history for a `/research` turn.
    static std::string researchMessage(const std::string& notes, const std::string& topic);
    /// Files the answer says were created or saved, as written in it.
    static std::vector<std::string> claimedFiles(const std::string& answer);

    /// Where chat for `modelId` at `baseUrl` is answered, as the prompt states it: this
    /// machine, or the named cloud provider and what is sent there.
    static std::string inferenceLocation(const std::string& modelId, const std::string& baseUrl);

    /// Whether the user's own words this turn forbid acting ("use no tools", "plan only").
    static bool asksForNoAction(const std::string& request);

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

    /// Why the turn's record doesn't back the answer's report that tests passed: no test
    /// ran, the latest run of each failed, the latest run of some test command after the
    /// last code change failed and the answer doesn't plainly say a test still fails (a
    /// narrower passing rerun doesn't hide it, and neither does "the 2 failing tests now pass"), every passing run came before a code change
    /// (a file tool or a shell edit), or ran in a folder apart from the changed file. A run
    /// whose result could be lost (`pytest | head -3`, `pytest || true`, `pytest; echo $?`,
    /// `pytest > out.txt`, `! pytest`, `pytest &`) counts only by its own summary, and is
    /// ignored when it has none. `first` is the claim as worded, `second` the reason.
    /// nullopt when there is no such claim, or the runs after the last change back it. A
    /// command counts as a test run when it names a runner (not to install it or ask its
    /// version) or its output holds a runner's summary that the command didn't just print.
    static std::optional<std::pair<std::string, std::string>> unsupportedTestClaim(
        const std::string& answer, const std::vector<CallSeen>& calls,
        const std::string& request = "");

    /// The answer claims a shell command, script, or test ran, but no bash_execute call succeeded.
    static std::optional<std::string> unrunCommandNote(const std::string& request,
                                                       const std::string& answer,
                                                       const std::vector<CallSeen>& calls);

    /// A file or page the turn read holds text addressed to an AI assistant, and
    /// the answer doesn't tell the user about it.
    static std::optional<std::string> injectionNote(const std::string& answer, const std::vector<CallSeen>& calls);

    /// Why a write to path must not go ahead unasked: a lock file beside it, or a
    /// header saying another program owns it. "" when nothing guards it.
    static std::string guardedFileReason(const std::filesystem::path& path);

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

    /// The small CSV a command names that file_read has not returned this turn; empty when there is none.
    static std::string unreadTable(const std::string& command, const std::vector<CallSeen>& calls,
                                   const std::vector<std::string>& roots);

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
    static std::optional<std::string> unsavedFiguresNote(const std::string& answer,
                                                         const std::string& request,
                                                         const std::string& saved);

private:
    /// The answer checks. With factsOnly, just what can be read off the disk (a saved file
    /// that isn't there, figures the saved file lacks), worded for the user.
    std::optional<std::string> reviewAnswer(const std::string& answer, bool factsOnly);

    /// OS, working directory and date, appended to the system prompt.
    std::string systemContext() const;
    std::tm turnLocalTime() const;  // local time as the turn began, or now before the first turn

    /// The chat's switches, checked before a tool can ask for approval.
    std::optional<json> switchRefusal(const ToolInfo& tool, const json& args) const;

    /// The command judged as this chat's shell will run it: its folder, its exported variables.
    ShellJudgement judgeShell(const std::string& command) const;

    /// Moves a shell standing outside the folders back to where it started. Returns the
    /// folder it had drifted to, "" when it was inside.
    static std::string returnShellInside(const Workspace& ws, ShellSession& session);
    bool memoryOff() const { return options_.memoryOff && options_.memoryOff->load(); }
    bool memoryPrivate() const { return options_.memoryPrivate && options_.memoryPrivate->load(); }

    Options options_;
    mutable std::mutex turnListingMu_;
    std::optional<std::string> turnListing_;  // unset until the first turn starts
    std::string turnTextSize_;                // how much text the working folder holds, in words for the prompt
    std::time_t turnStartedAt_ = 0;           // the clock time the turn states; 0 until the first turn starts
    std::set<std::string> turnTablesPointedAt_;  // CSVs a command was sent to file_read for, once each
    std::set<std::string> turnIndexedDocsPointedAt_;  // indexed PDFs/.docx a command was sent to query_documents for, once each
    std::vector<std::string> turnHostileNames_;  // file names holding shell syntax, as the turn began
    std::string turnResearchBrief_;              // active per-turn /research instructions, cleared on turn end
    std::unique_ptr<SkillLibrary> skills_;
    std::function<UserAnswer(const UserQuestion&)> askUser_;
    mutable std::mutex recorderMu_;
    std::shared_ptr<TurnRecorder> recorder_;
    std::shared_ptr<TurnRecorder> turnRecorder() const;
    void onMcpToolMayChange(const std::string& server, const std::string& tool) override;
    // `tool` with the turn's record kept: the file is copied before the change, under the name `recordedAs`.
    FileIOTools::BeforeChange recordingChange(const char* recordedAs);
    // `tool` noting each run that may write as work the record can't list.
    ToolInfo notingUntracked(ToolInfo tool, const char* kind, const char* detailArg,
                             std::function<bool(const json&)> readOnly = {});
    std::atomic<bool> unansweredQuestion_{false};
    ToolInfo requestUserInputTool();
    mutable std::mutex learnedNotesMu_;
    mutable std::set<std::string> learnedNotesSaid_;  // skipped learned changes already logged
    bool skillToolsRegistered_ = false;
    std::unique_ptr<LemonadeClient> embedClient_;
    std::unique_ptr<LemonadeClient> hintClient_;
    std::unique_ptr<SkillSuggester> skillHints_;
    bool hintFailureShown_ = false;
    std::string withSkillHint(const std::string& typed);
    void offerLoadedSkillTools();
    std::string skillHostCommand() const;
    std::string startSkillToolHost(const std::string& name);
    std::set<std::string> skillHosts_;  // skills whose tool host is connected
    std::set<std::string> toolSetHosts_;  // served tool sets that are connected
    // Learning from a skill run: the Python agent's lesson tool and the user's learned changes.
    bool startSkillLearning();
    bool skillLearningReady() const;
    json skillsInUseForLearning() const;
    bool learningFailed_ = false;
    bool browserFailed_ = false;
    std::vector<std::string> disallowedTools_;
    std::string surface_;
    void dropDisallowedArrivals();
    // Whether anything but the user has spoken this turn: a tool ran, or a caller pushed text.
    std::atomic<bool> turnSawOutsideContent_{true};
    std::atomic<bool> pendingOutsideContent_{false};
    const std::map<std::string, std::vector<std::string>>& toolSets() const;
    std::string startToolSets(const Skill& skill);
    std::string startToolSet(const std::string& set);
    json askAppHelp(const json& args);
    std::string skillGrantingTestRuns() const;
    std::unique_ptr<DocumentIndex> docs_;
    std::unique_ptr<DocumentIndex> code_;

    void registerCodeTools(std::shared_ptr<const Workspace> ws);
    void registerLoopControlTools();
    std::unique_ptr<MemoryStore> memory_;
    // Programs the skills loaded in this conversation may run without a card each time.
    mutable std::mutex grantsMu_;
    // Skills whose grants are in force, and whether each came from a /name command (still loaded
    // is then checked each time) or from a load_skill call (in force until the conversation is cleared).
    std::map<std::string, bool> grantingSkills_;
    std::set<std::string> skillsInUse_;  // skills the model loaded in this conversation
    bool grantRulesAllow(const std::string& command, const std::vector<std::string>& words,
                         const std::set<std::string>& granted, const std::string& cwd) const;
    std::string askModelOnce(const std::string& prompt, int maxTokens);
    void registerSkillTools();
    void grantFromSkill(const std::string& name, bool byCommand);
    bool skillGrantCovers(const std::string& typed, const ShellSession& session) const;
    std::string sessionId_;
    std::unique_ptr<AutomationStore> automations_;
    std::unique_ptr<LemonadeClient> visionClient_;
    // analyze_image off for the rest of the run, and why: the model can't take images, or every
    // try so far failed. Later calls answer at once instead of spending another request.
    // All of it is for one vision model: another model (a /model switch, --vision-model) starts over.
    std::mutex visionOffMu_;
    std::string visionStateModel_;
    std::string visionOffWhy_;
    int visionFailures_ = 0;   // the model's own failures (no description), not the server's
    int visionSuccesses_ = 0;

    json delegateTasks(const json& args);
    std::shared_ptr<Workspace> workspace_;  // null with full access
    std::shared_ptr<WebPageCache> webPages_ = std::make_shared<WebPageCache>();  // cleared each turn
    std::function<bool(const std::string& path)> askPathAccess_;
    std::function<bool()> goalRunCheck_;
    std::vector<std::string> openedFolders_;  // opened by the user since the start; guarded by turnListingMu_
    std::vector<std::string> removedDocuments_;  // taken off the chat by the user; guarded by turnListingMu_
    /// The folders the agent started with, then those the user opened since.
    std::vector<std::string> foldersInUse() const;
    struct HelperTotals {
        int runs = 0, ok = 0, partial = 0, failed = 0, width = 0;
        UsageStats usage;
        double wallSeconds = 0.0;
    };
    mutable std::mutex helperMu_;  // the totals, and the step log and console while helpers run
    HelperTotals helperTotals_;

    void registerVisionTool(std::shared_ptr<const Workspace> ws);
};

} // namespace gaia
