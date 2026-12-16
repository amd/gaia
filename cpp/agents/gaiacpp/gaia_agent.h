// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GaiaAgent (C++): the general-purpose desktop agent — files, documents, data,
// code, shell and web — built on gaia_core. The native counterpart of the
// Python flagship, packaged for embedding (e.g. `lemonade agents`).

#pragma once

#include <deque>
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
#include <gaia/document_index.h>
#include <gaia/document_items.h>
#include <gaia/skill_suggester.h>
#include <gaia/egress.h>
#include <gaia/lemonade_client.h>
#include <gaia/memory_store.h>
#include <gaia/process.h>
#include <gaia/shell_guard.h>
#include <gaia/skill_library.h>
#include <gaia/skill_tool_host.h>
#include <gaia/web_tools.h>
#include <gaia/workspace.h>

#include <atomic>
#include <ctime>
#include <filesystem>
#include <functional>

namespace gaia {

/// A question the agent asks the user in the middle of a turn.
struct UserQuestion {
    std::string message;
    std::vector<std::string> choices;  // empty: a free-text question
    int timeoutSeconds = 300;
};

/// What came back. Silence is never an answer.
struct UserAnswer {
    enum Kind { ANSWERED, NO_ANSWER, NO_CHANNEL } kind = NO_CHANNEL;
    std::string text;  // for ANSWERED
};

/// Shows the question to the user and waits for the answer, the timeout or Stop.
using AskUserCallback = std::function<UserAnswer(const UserQuestion&)>;

/// Longest request_user_input waits, in seconds.
/// Options::embeddingModel value that means "GAIA's default embedder, if it is downloaded".
inline constexpr const char* kAutoEmbeddingModel = "auto";
/// The embedder the Python agent uses by default (DEFAULT_EMBEDDING_MODEL in lemonade_client.py).
inline constexpr const char* kDefaultEmbeddingModel = "user.embeddinggemma-300m-GGUF";

inline constexpr int kUserInputMaxWaitSeconds = 600;
inline constexpr int kUserInputMinWaitSeconds = 10;
inline constexpr int kUserInputDefaultWaitSeconds = 300;

class GaiaAgent : public Agent {
public:
    /// How request_user_input reaches the user. Unset: the tool says nobody can be asked here.
    void setAskUser(AskUserCallback ask) { askUser_ = std::move(ask); }
    /// True when no switch may answer this tool's approval card: an install, a sign-in, a change to
    /// what was learned, or any change made after a question this turn went unanswered.
    bool needsPerson(const std::string& tool) const;
    /// needsPerson, and also when the tool says only a person may approve this call (personOnly).
    bool needsPerson(const std::string& tool, const json& args) const;

    struct Options {
        bool webTools = true;  // web_search and web_fetch (refused while the internet is off)
        bool webOff = false;   // the model is told not to use the web, and shell fetches are refused
        bool skills = true;    // SKILL.md catalog, list_skills, load_skill
        // Corrections to skills kept in memory are applied when a skill loads, as on the Python agent.
        bool learnedSkills = true;
        // Name the installed skills that fit each request, when an embedding model is set
        // (embeddingModel). GAIA_SKILL_SUGGEST overrides it.
        bool skillSuggestions = true;
        // Load the clearest match before the turn instead of only naming it. Off unless asked
        // for; GAIA_SKILL_AUTOLOAD overrides it. Only on GAIA's own embedder, which the
        // floors were chosen on.
        bool skillAutoload = false;
        // The tools to review, dismiss and undo skill corrections suggested while idle. Off unless asked for.
        bool learning = false;
        // Folders the tools may touch; empty = the working directory. Ignored
        // with fullAccess, which lets the tools reach anywhere the user can.
        std::vector<std::string> workspaceRoots;
        // Private user-owned scratch folder in temp (gaia-scratch-<hash>); false for no-folder chats.
        bool scratchDir = true;
        // The Agent UI session of a chat open in GAIA desktop: the browser tools drive its pane.
        std::string uiSession;
        bool fullAccess = false;
        // Approvals are answered by a switch, not a person (a headless run, MCP, serve). A shell
        // command GAIA can't check then doesn't run: only fullAccess, the user's own choice, runs it.
        bool unattended = false;
        bool documents = true;       // index_document / query_documents
        bool documentsOff = false;   // the user switched document search off: calls and the prompt say so
        // Empty = keyword-only retrieval. kAutoEmbeddingModel = GAIA's default embedder when
        // the model server already has it downloaded, else keyword-only.
        std::string embeddingModel;
        bool memory = true;          // remember / recall across sessions
        std::string memoryPath;      // empty = MemoryStore::defaultPath()
        bool scratchpad = true;      // create_table / insert_data / query_data and the rest
        std::string scratchpadPath;  // empty = Scratchpad::defaultPath(), opened on first use
        bool automations = true;     // scheduled reminders, summaries, alerts and triggers
        std::string automationsPath; // empty = AutomationStore::defaultPath()
        bool vision = true;          // analyze_image
        bool visionOff = false;      // the user switched image reading off: calls and the prompt say so
        std::string visionModel;     // empty = the agent's own model
        int visionTimeoutSec = 900;  // one analyze_image call, as long as any model request
        std::string transcribeModel; // empty = no transcribe_audio
        std::string audioBaseUrl;    // empty = the agent's endpoint
        bool imageTools = true;      // generate_image / list_sd_models (reads GAIA config.json)
        bool audioGeneration = true; // generate_music / generate_sound_effect, on demand
        bool speech = true;          // text_to_speech, on demand (Windows and Linux)
        std::string imageModel;      // empty = read image_model from config.json (default SDXL-Turbo)
        bool screenshots = false;    // take_screenshot (off unless asked: privacy)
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
        // Instructions from the program that started the run, put after everything else in the
        // system prompt. Empty = the prompt is exactly the agent's own.
        std::string appendSystemPrompt;
        // A JSON Schema the final answer must meet, as JSON text; empty = a free-text answer.
        std::string answerSchema;
    };

    /// Have a host ask the user before a tool is refused a path outside the
    /// folders: `ask` returns true to let that path in for the agent's lifetime.
    /// Never set, such a call is refused with the terminal's --allow-dir advice.
    void setPathAccessPrompt(std::function<bool(const std::string& path)> ask);

    /// GAIA_AUTO_APPROVE_TOOLS, as the Python agent applies it: while `active` returns true, a
    /// gated call runs without the confirm callback, except installs and learned-skill changes
    /// (needsPersonToApprove) and folder requests, which go to the host as before. The shell
    /// runs only read-only commands it can check; any other command is refused, not asked.
    /// `active` returns false while something wider answers this agent's approvals (full
    /// access, --dangerously-skip-permissions). Unset = off.
    void setPreApproval(std::function<bool()> active);

    /// Whether a pre-approved run may run this shell command: read-only, and one GAIA can check.
    bool preApprovableShellCommand(const std::string& command) const;

    /// The folder of GAIA's own or of the system that a shell command would write, make, move
    /// or delete in, by name: the write guard's folders. "" for none, and with full access.
    std::string shellProtectedFolder(const std::string& command) const;

    /// Whether nobody can answer a card on this turn, for a host whose turns differ (the sidecar).
    /// Options::unattended says it for a whole run. Such a turn never changes a protected folder.
    void setUnattendedCheck(std::function<bool()> nobodyAnswers) { unattendedCheck_ = std::move(nobodyAnswers); }

    /// Private scratch folder created for this agent, or "" when disabled, fullAccess, or excluded by GAIA_ALLOWED_PATHS.
    const std::string& scratchDir() const { return scratchDir_; }

    /// Files the user took off this chat; the prompt names them so the model leaves them alone.
    void setRemovedDocuments(std::vector<std::string> paths);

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

    /// The app this agent answers in, set between turns: "agent_ui", "tui", or "" for neither.
    /// app_help searches that app's guide, and only the Agent UI gets controls in the chat.
    void setAppSurface(std::string surface) { appSurface_ = std::move(surface); }
    const std::string& appSurface() const { return appSurface_; }

    /// What the approval card for a shell command must say besides the command: that GAIA can't
    /// check where it reads or writes, and why. "" when the command was checked.
    std::string shellApprovalNote(const std::string& command) const;

    /// Why workspace mode's shell commands still ask on this PC: the Python agent's
    /// "unsupported_os", "not_installed" or "blocked", or "no_toolhost" when no Python tool host
    /// is here to build the sandbox; "" when they run in the workspace sandbox without asking.
    /// Asked of the tool host once per process (it is the PC's answer); later calls reuse it.
    std::string commandsAsk();
    /// commandsAsk() if it is known without asking the tool host, else nullopt.
    std::optional<std::string> commandsAskKnown();
    /// Forgets the process's sandbox answer, for tests that change what the tool host says.
    static void forgetSandboxAnswer();

    /// Whether a bash_execute call runs without asking in workspace mode over `roots`: in the
    /// Python agent's OS sandbox, which can write only those folders and has no network. True
    /// records the call, so it then runs sandboxed or not at all; false means it asks as in Ask.
    bool fenceShellCall(const std::string& tool, const json& args, const std::vector<std::string>& roots);

    /// The approval line for an automation call, naming the automation an id points to; "" for any other tool.
    std::string automationConfirmSummary(const std::string& tool, const json& args) const;

    /// For create_automation while Discord isn't paired, the line that says before
    /// approval that nothing will deliver it; "" otherwise.
    std::string automationDeliveryWarning(const std::string& tool) const;

    /// delegate_task for this agent: runs read-only helpers on stated tasks.
    ToolInfo delegateTaskTool();
    std::string skillsPromptPart() const override;
    std::string memoryPromptPart() const override;
    ToolInfo reasoningEffortTool();
    ToolInfo requestUserInputTool();

    /// What this turn's helpers did and used, for the run's JSON output.
    json helperStats() const;

    DocumentIndex* documents() { return docs_.get(); }

    /// Index a file or folder the user named, and let the reading tools open it from now on,
    /// wherever it is. With `watch`, keep a folder's changes indexed. Returns the line to show
    /// the user; throws std::runtime_error when nothing could be indexed. Between turns only.
    std::string indexForUser(const std::string& path, bool watch = false);

    /// Keeps a finished turn of chat `sessionId` for search_past_conversations, as the Python
    /// agent does. Nothing is kept with memory off, in a private chat, or with no store.
    void rememberTurn(const std::string& sessionId, const std::string& request, const std::string& answer);

    /// Session id stamped on tool_history rows written during turns; empty disables logging
    /// (e.g. for temporary one-shot runs).
    void setMemorySessionId(std::string sessionId) { memorySessionId_ = std::move(sessionId); }
    const std::string& memorySessionId() const { return memorySessionId_; }

    /// What the last turn said and did, for memory upkeep (memory_upkeep.h).
    struct TurnMemoryFacts {
        json toolCalls = json::array();  // its non-memory tool calls, as upkeepToolCall() keeps them
        bool forgot = false;             // a forget or forget_everything of the user's removed something
        std::vector<std::string> savedIds;  // rows remember and update_memory wrote
        std::string saidAt;
        std::optional<std::int64_t> eraseCount;
        json procedures = json::array();  // learned procedures recalled into it: {id, tools}
        json decisions = json::array();   // a person's answers to its approval prompts: [tool, approved]
    };
    TurnMemoryFacts turnMemoryFacts() const;

    /// Recalls the learned procedures for a turn's request: {prompt, procedures}, or nothing.
    using ProcedureRecall =
        std::function<std::optional<json>(const std::string& goal, const std::string& model, bool privateChat)>;
    /// Each turn of a memory-on chat asks it once before the model's first call, when the Python
    /// agent has learned a procedure; the section it returns goes into that turn's message.
    void setProcedureRecall(ProcedureRecall recall) { procedureRecall_ = std::move(recall); }
    /// Whether a turn would recall procedures now: a recall set, memory on, and one learned.
    bool recallsProcedures() const;
    /// A person answered an approval prompt for `tool` this turn: counted on its recalled procedures.
    void notePersonDecision(const std::string& tool, bool approved);
    /// Whether memory may learn from this chat now: a store, memory on, not private, a session.
    bool memoryUpkeepAllowed() const;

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

    /// The warning for tool lists that leave the agent no tool; `where` names the settings file.
    static std::string noToolsLeftWarning(const std::string& where);

    /// run_python as gaiacpp offers it: GAIA's Python tool host runs it, with the checks
    /// the Python agent runs it with.
    static ToolInfo runPythonTool();
    static ToolInfo captureSkillTool();
    /// The live browser's tools, served by the tool host's browser builtin. Each asks first
    /// only when that host says so; gaiacpp asks it before every call.
    static std::vector<ToolInfo> browserTools();
    /// Which chat the browser host serves: a new chat gets a fresh browser and no sign-ins.
    std::string browserChat() const;
    static std::size_t messageHash(const Message& m);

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

    /// True once either file connectUserMcpServers() read has changed since it read them.
    bool mcpSettingsChanged() const;

    explicit GaiaAgent(const AgentConfig& config);
    GaiaAgent(const AgentConfig& config, Options options);
    ~GaiaAgent() override;

    /// Every answer is reviewed before it is accepted.
    bool reviewsAnswers() const override { return true; }

protected:
    void registerTools() override;
    /// Run a loaded skill's own tools.py in GAIA's Python tool host.
    void wireSkillToolHost();
    /// Register run_python, run by GAIA's Python tool host, when this install has one.
    void wirePythonTool();
    /// The browser-pane skill's tools, served by the browser host for a chat open in GAIA desktop.
    std::vector<std::string> startPaneTools(const Skill& skill);
    std::vector<std::string> registerPaneTools(const Skill& skill, const json& listed);
    void stopPaneTools();
    /// Whether a browser call needs the user's OK, by the browser host's answer; asks when it can't tell.
    void gateBrowserTool(ToolInfo& info, const std::string& tool);
    std::string getSystemPrompt() const override;
    std::string getSystemPromptTail() const override { return systemContext(); }

    /// Sends an answer back once when it says a file was saved that doesn't exist.
    std::optional<std::string> reviewFinalAnswer(const std::string& answer) override;
    std::optional<std::string> unresolvedClaims(const std::string& answer) override;
    std::optional<ClaimGap> unconfirmedClaims(const std::string& answer) override;
    std::optional<std::string> partialSuiteNote() override;
    std::string answerAppendix() override;
    std::optional<std::string> announcedStepNote(const std::string& answer) override;
    std::string workSoFar() const override;

    /// Lists the working folder once, so every model call of the turn shows it as it began.
    void onTurnStart() override;
    void onToolCallRecorded(const ToolCallRecord& call) override;
    void noteForMemoryUpkeep(const ToolCallRecord& call);
    void recallProcedures();  // this turn's learned procedures, from procedureRecall_
    /// The current time, sent with the turn's message so the system prompt holds only the date.
    std::string turnContext() const override;
    void prepareTurnMessages(std::vector<Message>& userMessages) override;
    void onTurnEnd() override;
    /// Keeps the result for remember's source check and flags instructions planted in it.
    void onToolResult(const std::string& name, const json& args, json& result) override;
    void noteSeen(const std::string& source, const json& args, const std::string& text);

    UsageStats sideUsage() const override;

public:
    /// Split a `/research` or `/research-report` turn into `{notes, topic}`,
    /// where `notes` are leading bracketed app notes (e.g. working folder).
    /// Returns nullopt for ordinary messages.
    static std::optional<std::pair<std::string, std::string>> splitResearchCommand(const std::string& text);

    /// The user message kept in conversation history for a `/research` turn.
    static std::string researchMessage(const std::string& notes, const std::string& topic);

    /// Installed skills available to `/<name>` and `/<plugin>:<name>` commands, sorted by name.
    /// Empty when skills are off (`--no-skills`).
    std::vector<std::pair<std::string, std::string>> availableSkillCommands() const;
    /// The same list after looking at the skill folders again, so one added since launch shows.
    std::vector<std::pair<std::string, std::string>> rescanSkillCommands();
    /// Answer `/skills add <words>`: preview what a link holds, then on `confirm` add exactly
    /// that version. {"type": "final", "answer", "added"} (added: an add ran) or {"type": "error", "detail"}.
    json addSkillsFromLink(const std::vector<std::string>& words);
    /// Skills whose tools check facts against the chat: their calls get conversationMeta().
    static const std::set<std::string>& skillsReadingTheChat();
    /// gaia/request (this turn's message) and gaia/seen_sources ([source, args, text] for each
    /// user message and tool result this chat, as gaiapy's seen_sources() lists them).
    json conversationMeta() const;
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
    static std::optional<TestClaimGap> unsupportedTestClaim(
        const std::string& answer, const std::vector<CallSeen>& calls,
        const std::string& request = "");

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
                                                          bool forUser);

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
    std::optional<std::string> reviewAnswer(const std::string& answer, bool factsOnly);

    /// OS, working directory and date, appended to the system prompt.
    std::string systemContext() const;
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
    bool memoryPrivate() const { return options_.memoryPrivate && options_.memoryPrivate->load(); }

    Options options_;
    mutable std::mutex turnListingMu_;
    std::string turnFolderNote_;              // what the working folder holds, when the chat doesn't say so yet
    std::time_t turnStartedAt_ = 0;           // the clock time the turn states; 0 until the first turn starts
    std::filesystem::file_time_type turnFileClockAt_ = std::filesystem::file_time_type::min();  // the same moment on the file clock
    std::set<std::string> turnTablesPointedAt_;  // CSVs a command was sent to file_read for, once each
    std::set<std::string> turnIndexedDocsPointedAt_;  // indexed PDFs/.docx a command was sent to query_documents for, once each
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
    static std::string guardTargetKey(const std::filesystem::path& path);
    void noteGuardedRefusal(const std::string& target, const std::filesystem::path& lock);
    std::optional<GuardedRefusal> guardedRefusalFor(const std::string& target) const;
    void notePendingGuardRemoval(const std::string& target, const std::filesystem::path& lock);
    std::vector<std::string> turnHostileNames_;  // file names holding shell syntax, as the turn began
    std::string turnResearchBrief_;              // active per-turn /research instructions, cleared on turn end
    std::unique_ptr<SkillLibrary> skills_;
    std::unique_ptr<SkillToolHost> skillToolHost_;  // after skills_, so it stops first
    std::unique_ptr<SkillToolHost> pythonToolHost_;  // GAIA's own Python tools, and /skills add
    std::vector<std::string> paneTools_;              // the browser-pane skill's tools, while it is loaded
    std::mutex fenceMu_;  // guards fencedCalls_
    // Shell calls workspace mode let through unasked, by their arguments: each runs sandboxed.
    std::map<std::string, std::deque<std::vector<std::string>>> fencedCalls_;
    std::vector<std::string> takeFencedCall(const json& args);
    json runFenced(const json& args, const std::vector<std::string>& roots, const ToolCallback& run,
                   ShellSession& session);
    mutable std::mutex shownCardsMu_;
    mutable std::mutex toolMaterialMu_;
    std::vector<std::string> toolMaterial_;  // this session's latest tool results, whitespace folded
    struct SeenSource {
        std::string source;
        json args;
        std::string text;
    };
    std::deque<SeenSource> seenSources_;  // this chat's user messages and tool results, guarded by toolMaterialMu_
    mutable std::map<std::string, std::string> shownCards_;  // suggestion id -> the approval card last built for it
    mutable std::mutex learnedNotesMu_;
    mutable std::set<std::string> learnedNotesSaid_;  // skipped learned changes already logged
    bool skillToolsRegistered_ = false;
    /// The installed skills changed: offer the skill tools once there is one, and rebuild the prompt.
    void skillsChanged();
    std::unique_ptr<LemonadeClient> embedClient_;
    std::unique_ptr<DocumentIndex> docs_;
    std::mutex userDocumentsMu_;
    std::vector<std::string> userDocuments_;  // files and folders the user named: readable, never writable
    DocumentItems items_;  // this turn's "list every item" inventory
    // Naming, or loading, the skills that fit this turn's request.
    void suggestSkills();
    std::vector<std::string> autoloadSkills(const std::vector<std::string>& names,
                                            const std::map<std::string, Skill>& listed,
                                            std::vector<std::string>& left);
    std::vector<std::vector<float>> embedForSkills(const std::vector<std::string>& texts);
    std::unique_ptr<SkillSuggester> suggester_;
    std::unique_ptr<LemonadeClient> skillEmbedClient_;
    std::string skillEmbedModel_;          // chosen on the first call
    std::set<std::string> skillsSeenLoaded_;  // loaded at some point this session, by anyone
    std::string turnSkillHint_;            // guarded by turnListingMu_
    std::string skillSuggestWarned_;
    bool skillAutoloadWarned_ = false;
    /// The instructions of each loaded skill built on extract_document_items.
    std::string extractionInstructions();
    /// Whether this turn is one the extraction tools are for; shows them to the model when it is.
    bool offerExtraction();
    std::unique_ptr<DocumentIndex> code_;

    void registerCodeTools(std::shared_ptr<const Workspace> ws);
    void registerLoopControlTools();
    void registerLearningTools();
    std::unique_ptr<MemoryStore> memory_;
    std::string memorySessionId_ = "gaiacpp";
    std::optional<std::int64_t> turnEraseCount_;
    mutable std::mutex turnFactsMu_;
    TurnMemoryFacts turnFacts_;
    ProcedureRecall procedureRecall_;
    std::string turnProcedurePrompt_;  // guarded by turnListingMu_: this turn's recalled procedures
    std::unique_ptr<AutomationStore> automations_;
    std::unique_ptr<LemonadeClient> visionClient_;
    mutable std::mutex workingFolderMu_;
    std::string workingFolder_;          // see setWorkingFolder
    std::string appSurface_;             // see setAppSurface
    std::string turnVisionModel_;        // see setVisionReader
    std::string turnVisionUnavailable_;
    AskUserCallback askUser_;
    // A question this turn went unanswered: the model's guess must not become a change nobody agreed to.
    std::atomic<bool> questionUnanswered_{false};
    std::atomic<unsigned> chatsStarted_{0};  // chats begun: empty history, or another chat's at a turn's start
    std::vector<std::size_t> chatTrail_;     // this chat's messages as its last turn left them, hashed
    // Why MCP servers the user set up have no tools, and the copy the user was last shown.
    std::string mcpNotice_;
    std::string mcpNoticeKey_;  // the Agent UI's translation of mcpNotice_, and its fill-ins
    json mcpNoticeParams_;
    std::string mcpNoticeShown_;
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

    json delegateTasks(const json& args);
    std::shared_ptr<Workspace> workspace_;  // null with full access
    std::string scratchDir_;                // private 0700 scratch dir in temp, when active and allowed
    std::shared_ptr<WebPageCache> webPages_ = std::make_shared<WebPageCache>();  // cleared each turn
    std::function<bool(const std::string& path)> askPathAccess_;
    std::function<bool()> goalRunCheck_;
    std::function<bool()> unattendedCheck_;
    std::function<bool()> preApproved_;  // GAIA_AUTO_APPROVE_TOOLS is answering approvals now
    bool preApprovalActive() const { return preApproved_ && preApproved_(); }
    std::vector<std::string> openedFolders_;  // opened by the user since the start; guarded by turnListingMu_
    std::mutex egressMu_;     // guards the two below
    EgressGuard egress_;      // this turn's private reads and what web tools sent; reset each turn
    size_t egressNoted_ = 0;  // turnToolCalls() already given to egress_
    /// Ask before a web or MCP call carries text this turn read from a private source.
    void installEgressGate(std::shared_ptr<const Workspace> startRoots);
    std::vector<std::string> removedDocuments_;  // taken off the chat by the user; guarded by turnListingMu_
    /// The folders the agent started with, then those the user opened since.
    std::vector<std::string> foldersInUse() const;
    struct HelperTotals {
        int runs = 0, ok = 0, partial = 0, failed = 0, width = 0;
        int llmRetries = 0, rateLimited = 0;
        UsageStats usage;
        double wallSeconds = 0.0;
    };
    mutable std::mutex helperMu_;  // the totals, and the step log and console while helpers run
    HelperTotals helperTotals_;

    void registerVisionTool(std::shared_ptr<const Workspace> ws);
    /// One look at an image by the vision model: {"status":"success","model","answer"} or
    /// {"status":"error","error"}. `forTheModel` adds what the agent's model should do next.
    json askVisionModel(const Image& img, const std::string& question, bool forTheModel);
};

} // namespace gaia
