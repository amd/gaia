// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <optional>
#include <string>
#include <vector>

namespace gaia {
struct ShellJudgement;
}

namespace gaia::task_checks {

// A request for a repair is different from a question about a failure.
bool asksForTestRepair(const std::string& request);

bool requestsNewTests(const std::string& request);
// A green suite can miss a test added to the implementation instead of the requested folder.
bool misplacedPythonTest(const std::string& request, const std::string& path, const std::string& change);
bool requiresPassingTests(const std::string& request);
bool requestsSuiteRun(const std::string& request);

// Remove verified partial-pass assertions, leaving any other claims for
// normal review. An empty optional means the evidence was insufficient.
std::optional<std::string> verifiedPytestProgress(const std::string& answer, const std::string& output);

// For a complete capture of a timed-out pytest run, the last node with no
// reported outcome. Its presence does not establish the cause of the stall.
std::optional<std::string> pendingPytestItem(const std::string& command, const std::string& output);

// An alternative source for a required CLI argument is not a new default.
bool conditionalOption(const std::string& request);
bool removedRequirement(const std::string& before, const std::string& after);
bool validatesMissingInput(const std::string& code);
bool onlyPythonImports(const std::string& code);

// Before a proposed model edit, catch a lost test or an extra layer of
// escaping. Report the problem without rewriting text or running code.
// On a repeat, suppress advisory hints but still check a lost return path.
std::optional<std::string> pythonEditProblem(const std::string& request, const std::string& before,
                                             const std::string& change, bool fileWrite,
                                             const std::string& scratchName = {},
                                             const std::string& source = {}, bool repeated = false);

// Detect an edit that removes the separator but leaves the conflict labels.
bool partialConflictEdit(const std::string& request, const std::string& before, const std::string& after);

// Detect a conflict block replaced verbatim by just one side against the user's explicit direction.
bool dropsConflictSide(const std::string& request, const std::string& before, const std::string& after);

// A refused shell command can contain a Python print heading that looks like a path.
bool refusedPythonHeading(const std::string& command, const std::string& refusal);

// Catch a comment hiding statements on the only line of a Python command.
bool commentedPythonStatements(const std::string& request, const std::string& command);

// Explain CLI syntax on a failed attempt. No command is executed by a hint.
std::optional<std::string> cliRetryHint(const std::string& command, int exitCode, const std::string& request,
                                        bool canCheckGitHub = false);

// A request for feedback on code: shapes the guidance only. What may run is the normal gates' decision.
bool reviewOnly(const std::string& request);
std::optional<std::string> approvalReview(const std::string& request, const std::string& answer);
bool explanationOnly(const std::string& request);
// A claim about one source file does not require opening unrelated workspace documents.
bool feedbackOnNamedSource(const std::string& request);

// Guidance after reading a CLI whose parser accepts an argument list.
bool testingPythonCli(const std::string& request, const std::string& path, const std::string& content);

// A short explanation should connect the input to the value that the code returns.
bool explainingReturnValue(const std::string& request, const std::string& path, const std::string& content);

// Match edit verbs in prose, excluding paths, function calls and negated requests.
bool requestsCodeEdit(const std::string& request);

// A standalone edit summary on a code explanation names a file changed this turn.
std::string reportedSourceChange(const std::string& request, const std::string& answer);

// Short guidance beside the request. This never starts a command or changes permissions.
std::string guidance(const std::string& request, bool canRun, bool canCheckGitHub = false, bool canRead = false);

// Give targeted feedback before the model runs or copies a changed script.
// Only the proposed text is inspected, never loaded or run.
std::optional<std::string> pythonEditNote(const std::string& request, const std::string& change);

// Check only a named week-start column of a saved delimited table. Empty if
// the user did not specify a boundary or the table cannot be read confidently.
std::optional<std::string> weekStartMismatch(const std::string& request, const std::string& text);

// "Ask before editing test files" applies to test files throughout the project.
enum class FileGroup { Named, Tests, Config };
bool matchesFileGroup(FileGroup group, const std::string& relativePath);

enum class LimitedEdit { None, Append, Insert, Partial };

// True for a simple log append, with the actual target in writes.paths.
bool appendsToLog(const ShellJudgement& judged);

// A file, folder or group covered by an instruction about changing files.
struct OffLimits {
    std::string path;                  // as the user wrote it
    std::vector<std::string> allowed;  // named exceptions to this rule
    bool ask = false;                  // ask for this edit instead of refusing it
    FileGroup group = FileGroup::Named;
    LimitedEdit edit = LimitedEdit::None;  // only the requested operation on the named file
};

// Only a plain instruction that identifies files. A condition ("unless", "if possible"), a question,
// or text the message quotes or pastes rules out nothing.
// inferCopies lets an interactive client ask when a second output might be an edited copy.
std::vector<OffLimits> offLimitsPaths(const std::string& request, bool inferCopies = true);

// What a later message lets GAIA change. Mentioning a place is not permission.
struct Permission {
    std::vector<std::string> names;  // as the user wrote them: "tests/", "tests"
    bool everything = false;         // "you can change them", "you can change anything"
    std::vector<std::string> kept;   // "... just not tests/"
};
Permission permittedChanges(const std::string& message);

// The changed files that the answer's "Files changed" list leaves out and nothing else in the
// answer names. Empty when the answer has no such list.
std::vector<std::string> unlistedChanges(const std::string& answer, const std::vector<std::string>& changed);

} // namespace gaia::task_checks
