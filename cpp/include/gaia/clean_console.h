// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Clean console output handler for agent examples.
// Provides polished terminal UI with ANSI colors, word-wrapping, tool output
// previews, and bordered final-answer sections.
//
// Usage:
//   agent.setOutputHandler(std::make_unique<gaia::CleanConsole>());
//
// Extend for domain-specific formatting:
//   class MyConsole : public gaia::CleanConsole {
//       void printThought(const std::string& t) override { ... }
//   };

#pragma once

#include <string>

#include "gaia/console.h"
#include "gaia/export.h"

namespace gaia {

// ---------------------------------------------------------------------------
// ANSI color constants — shared by CleanConsole and TUI helpers
// ---------------------------------------------------------------------------
namespace color {
    constexpr ansi::Style RESET   {"\033[0m"};
    constexpr ansi::Style BOLD    {"\033[1m"};
    constexpr ansi::Style DIM     {"\033[2m"};
    constexpr ansi::Style ITALIC  {"\033[3m"};
    constexpr ansi::Style UNDERLN {"\033[4m"};
    constexpr ansi::Style GRAY    {"\033[90m"};
    constexpr ansi::Style RED     {"\033[91m"};
    constexpr ansi::Style GREEN   {"\033[92m"};
    constexpr ansi::Style YELLOW  {"\033[93m"};
    constexpr ansi::Style BLUE    {"\033[94m"};
    constexpr ansi::Style MAGENTA {"\033[95m"};
    constexpr ansi::Style CYAN    {"\033[96m"};
    constexpr ansi::Style WHITE   {"\033[97m"};
    // Background
    constexpr ansi::Style BG_BLUE {"\033[44m"};
} // namespace color

// ---------------------------------------------------------------------------
// CleanConsole — nicely formatted progress with tool output summaries
// ---------------------------------------------------------------------------
class GAIA_API CleanConsole : public OutputHandler {
public:
    void printProcessingStart(const std::string& query, int maxSteps,
                              const std::string& modelId) override;
    void printStepHeader(int stepNum, int stepLimit) override;
    void printStateInfo(const std::string& message) override;
    void printThought(const std::string& thought) override;
    void printGoal(const std::string& goal) override;
    void printPlan(const json& plan, int currentStep) override;
    void printToolUsage(const std::string& toolName) override;
    void printToolComplete() override;
    void prettyPrintJson(const json& data, const std::string& title) override;
    void printError(const std::string& message) override;
    void printWarning(const std::string& message) override;
    void printInfo(const std::string& message) override;
    void printToolProgress(const std::string& phase, const std::string& message) override;
    void printPrompt(const std::string& prompt, const std::string& title) override;
    void startProgress(const std::string& message) override;
    void stopProgress() override;
    void printFinalAnswer(const std::string& answer,
                          const UsageStats& usage = {}) override;
    void printCompletion(int stepsTaken, int stepsLimit) override;
    void printDecisionMenu(const std::vector<Decision>& decisions) override;
    void printStreamToken(const std::string& token) override;
    void printStreamEnd() override;

protected:
    /// Render **bold** markers as ANSI bold+white, then restore prevColor.
    static void printStyledWord(const std::string& word, const char* prevColor);

    /// Print text with word-wrapping at the given width, indented by indent spaces.
    static void printWrapped(const std::string& text, size_t width, size_t indent,
                             const char* prevColor = color::RESET);

    /// Print a compact preview of command output (up to 10 lines).
    void printOutputPreview(const std::string& output);

    int stepNum_ = 0;
    int stepLimit_ = 0;
    int toolsRun_ = 0;
    bool planShown_ = false;
    std::string lastToolName_;
    std::string lastGoal_;
    StreamText stream_;
};

} // namespace gaia
