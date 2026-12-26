// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Console output system for agent display.
// Ported from Python: src/gaia/agents/base/console.py
//
// Python uses an abstract OutputHandler with AgentConsole (Rich) and SilentConsole.
// C++ uses an abstract OutputHandler with TerminalConsole (ANSI) and SilentConsole.

#pragma once

#include <iosfwd>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>
#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

using json = nlohmann::json;

namespace ansi {

/// Whether styles written to @p os are kept: never while NO_COLOR is set and not
/// empty (https://no-color.org) or after setColourOff(true), otherwise only when
/// @p os writes to this process's stdout or stderr and that is a terminal. Asked
/// at each write, so std::cout pointed at stderr follows stderr.
GAIA_API bool enabledFor(const std::ostream& os);

/// Turn styles off for every stream, terminal or not, until called with false.
/// gaiacpp -p does so when another program reads its output.
GAIA_API void setColourOff(bool off);

/// One ANSI style. Streamed, it is dropped unless enabledFor() that stream. As
/// text it is decided for std::cout, where the consoles write.
struct Style {
    const char* seq;
    GAIA_API operator const char*() const;
};

GAIA_API std::ostream& operator<<(std::ostream& os, const Style& style);

} // namespace ansi

/// Model or tool text made safe to print: drops C0 controls other than \n and
/// \t, ESC/CSI/OSC sequences, DEL and UTF-8 C1 controls, writes each byte of
/// anything that is not valid UTF-8 (overlong forms and surrogates included) as
/// U+FFFD, and shows hidden or reordering characters (bidi controls,
/// zero-width spaces) as [U+XXXX]. Never pass text that already carries the
/// console's own colour codes.
GAIA_API std::string sanitizeTerminalText(const std::string& text);

/// A headless answer as written to stdout: cleaned as above for a terminal,
/// byte for byte for a pipe or file, which scripts read as is.
GAIA_API std::string answerForStdout(const std::string& answer, bool toTerminal);

/// Streamed text cleaned piece by piece. A character split across two pieces is
/// held until its last byte arrives, so it is cleaned whole; a start that can
/// never become a valid character is not held.
class GAIA_API StreamText {
public:
    std::string push(const std::string& piece);
    std::string finish();

private:
    std::string pending_;
};

/// Abstract output handler interface.
/// Mirrors Python OutputHandler ABC with 15+ required methods.
class GAIA_API OutputHandler {
public:
    virtual ~OutputHandler() = default;

    // === Core Progress/State Methods ===
    virtual void printProcessingStart(const std::string& query, int maxSteps,
                                      const std::string& modelId = "") = 0;
    virtual void printStepHeader(int stepNum, int stepLimit) = 0;
    virtual void printStateInfo(const std::string& message) = 0;
    virtual void printThought(const std::string& thought) = 0;
    virtual void printGoal(const std::string& goal) = 0;
    virtual void printPlan(const json& plan, int currentStep = -1) = 0;

    // === Tool Execution Methods ===
    virtual void printToolUsage(const std::string& toolName) = 0;
    virtual void printToolComplete() = 0;
    virtual void prettyPrintJson(const json& data, const std::string& title = "") = 0;

    // === Status Messages ===
    virtual void printError(const std::string& message) = 0;
    virtual void printWarning(const std::string& message) = 0;
    virtual void printInfo(const std::string& message) = 0;

    /// A warning the Agent UI shows in the reader's language: `key` names its translation and
    /// `params` fill it, while `message` stays the English text. Default: printWarning(message).
    virtual void printKeyedWarning(const std::string& message, const std::string& /*key*/,
                                   const json& /*params*/) {
        printWarning(message);
    }

    // === Progress Indicators ===
    virtual void startProgress(const std::string& message) = 0;
    virtual void stopProgress() = 0;

    /// How far the running tool has got ("2 of 4 helpers done"). `phase` names the kind of
    /// progress so a UI can show it on that tool's row. Default: an info line.
    virtual void printToolProgress(const std::string& /*phase*/, const std::string& message) {
        printInfo(message);
    }

    /// The last few lines the running tool's command has printed, masked as its result is,
    /// at most four times a second while it runs. Default: nothing.
    virtual void printToolOutput(const std::vector<std::string>& /*lines*/) {}

    /// The oldest `turns` turns, about `tokens` tokens, left the model's view: folded into a
    /// summary, or `lost`. A UI keeps the line in the chat. Default: a warning when lost, else info.
    virtual void printHistoryCut(const std::string& message, int /*turns*/, long /*tokens*/, bool lost) {
        if (lost) {
            printWarning(message);
        } else {
            printInfo(message);
        }
    }

    /// The model is still reasoning and has written `words` words of it so far. Sent every
    /// few seconds, so a long think is not silence. Default: nothing.
    virtual void printReasoningProgress(size_t /*words*/) {}

    /// One streamed piece of the model's reasoning, as it arrives. Default: nothing.
    virtual void printReasoningDelta(const std::string& /*piece*/) {}

    /// The text a tool call will save, as written so far while the model is still writing
    /// the call. `target` is the file it is for, "" while that is not known. `append` is true
    /// when the write adds to the end of that file, so `text` is only the new part.
    /// Default: nothing.
    virtual void printToolDraft(const std::string& /*tool*/, const std::string& /*text*/,
                                const std::string& /*target*/, bool /*append*/ = false) {}

    // === Completion Methods ===
    virtual void printFinalAnswer(const std::string& answer,
                                  const UsageStats& usage = {}) = 0;
    virtual void printCompletion(int stepsTaken, int stepsLimit) = 0;

    // === Optional Methods (default no-op) ===
    virtual void printPrompt(const std::string& /*prompt*/, const std::string& /*title*/ = "Prompt") {}
    virtual void printResponse(const std::string& /*response*/, const std::string& /*title*/ = "Response") {}
    virtual void printHeader(const std::string& /*text*/) {}
    virtual void printSeparator(int /*length*/ = 50) {}
    virtual void printToolInfo(const std::string& /*name*/, const std::string& /*params*/,
                               const std::string& /*description*/) {}
    virtual void printDecisionMenu(const std::vector<Decision>& /*decisions*/) {}

    // === Streaming Methods (default no-op) ===

    /// Called for each token as it arrives during streaming inference.
    /// TerminalConsole prints immediately; SilentConsole is a no-op.
    virtual void printStreamToken(const std::string& /*token*/) {}

    /// Called once after the streaming response completes.
    /// TerminalConsole prints a trailing newline.
    virtual void printStreamEnd() {}

    /// Called when an end-of-turn check sends a draft answer back to be rewritten.
    /// Wire consoles emit the canonical `answer_check` retraction instead of
    /// leaking the internal review prompt; terminal consoles print `detail`.
    virtual void printAnswerRetracted(const std::string& detail) { printWarning(detail); }

    /// Structured fields for progress cards. Plain terminals still see the current operation.
    virtual void printStructuredProgress(const std::string& phase, const std::string& message,
                                         const json& /*fields*/) {
        printToolProgress(phase, message);
    }
};

/// Terminal console with ANSI color output.
/// Simplified version of Python's AgentConsole (without Rich dependency).
class GAIA_API TerminalConsole : public OutputHandler {
public:
    void printProcessingStart(const std::string& query, int maxSteps,
                              const std::string& modelId = "") override;
    void printStepHeader(int stepNum, int stepLimit) override;
    void printStateInfo(const std::string& message) override;
    void printThought(const std::string& thought) override;
    void printGoal(const std::string& goal) override;
    void printPlan(const json& plan, int currentStep = -1) override;
    void printToolUsage(const std::string& toolName) override;
    void printToolComplete() override;
    void prettyPrintJson(const json& data, const std::string& title = "") override;
    void printError(const std::string& message) override;
    void printWarning(const std::string& message) override;
    void printInfo(const std::string& message) override;
    void startProgress(const std::string& message) override;
    void stopProgress() override;
    void printFinalAnswer(const std::string& answer,
                          const UsageStats& usage = {}) override;
    void printCompletion(int stepsTaken, int stepsLimit) override;
    void printHeader(const std::string& text) override;
    void printSeparator(int length = 50) override;
    void printToolInfo(const std::string& name, const std::string& params,
                       const std::string& description) override;
    void printStreamToken(const std::string& token) override;
    void printStreamEnd() override;

private:
    StreamText stream_;
    static constexpr ansi::Style RESET   {"\033[0m"};
    static constexpr ansi::Style BOLD    {"\033[1m"};
    static constexpr ansi::Style DIM     {"\033[90m"};
    static constexpr ansi::Style RED     {"\033[91m"};
    static constexpr ansi::Style GREEN   {"\033[92m"};
    static constexpr ansi::Style YELLOW  {"\033[93m"};
    static constexpr ansi::Style BLUE    {"\033[94m"};
    static constexpr ansi::Style MAGENTA {"\033[95m"};
    static constexpr ansi::Style CYAN    {"\033[96m"};
};

/// Silent console that suppresses all output.
/// Used for testing and JSON-only operation.
/// Mirrors Python SilentConsole.
class GAIA_API SilentConsole : public OutputHandler {
public:
    explicit SilentConsole(bool silenceFinalAnswer = false)
        : silenceFinalAnswer_(silenceFinalAnswer) {}

    void printProcessingStart(const std::string&, int, const std::string&) override {}
    void printStepHeader(int, int) override {}
    void printStateInfo(const std::string&) override {}
    void printThought(const std::string&) override {}
    void printGoal(const std::string&) override {}
    void printPlan(const json&, int) override {}
    void printToolUsage(const std::string&) override {}
    void printToolComplete() override {}
    void prettyPrintJson(const json&, const std::string&) override {}
    void printError(const std::string&) override {}
    void printWarning(const std::string&) override {}
    void printInfo(const std::string&) override {}
    void startProgress(const std::string&) override {}
    void stopProgress() override {}
    void printFinalAnswer(const std::string& answer,
                          const UsageStats& usage = {}) override;
    void printCompletion(int, int) override {}

private:
    bool silenceFinalAnswer_;
};

} // namespace gaia
