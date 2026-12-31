// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Pre-built file I/O tool callbacks for GAIA agents.
// Provides read, write, edit, and search tools that any agent can register
// to give the LLM file manipulation capabilities.

#pragma once

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <string>

#include "gaia/export.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

/// What a file's first bytes are: UTF-8 (or ASCII) text, UTF-16 text, text in a legacy
/// single- or double-byte encoding, or binary data.
enum class TextKind { Utf8, Utf16, LegacyEncoding, Binary };
GAIA_API TextKind textKind(const std::string& head);

/// UTF-16 text as UTF-8; the byte order comes from the mark, else from which bytes are NUL.
GAIA_API std::string utf16ToUtf8(const std::string& raw);

/// Text as file_read shows it: UTF-16 and Western Windows-1252 decoded to UTF-8, anything else as is.
GAIA_API std::string decodeLegacyText(const std::string& raw);

/// Rewrites bytes that are not UTF-8 as the Windows-1252 characters they most likely are. Returns how many.
GAIA_API size_t repairLegacyBytes(std::string& text);

/// Where one file_search call looks. A full-path pattern names its own place and overrides
/// `path`: the folders before its first wildcard are walked, and a full path to one file with
/// no wildcard is that file, checked without a walk. The permission gate judges `target`.
struct FileSearchScope {
    std::string target;           ///< The folder walked, or the one file checked.
    std::string pattern;          ///< The glob matched under `target` (empty for one file).
    bool absolutePattern = false; ///< The pattern was a full path, so `path` was not used.
    bool singleFile = false;      ///< `target` is one file named without wildcards.
    std::string error;            ///< Set when the pattern names a folder rather than files.
};
/// A pattern naming a place `outsideShare` is true for is taken as one file, without looking.
GAIA_API FileSearchScope fileSearchScope(const std::string& path, std::string pattern,
                                         const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// A path as a comparable key: the filesystem's own spelling, case-folded on Windows.
GAIA_API std::string pathKey(const std::filesystem::path& p);

/// The folders of a PATH value, in order. Windows drops an empty entry and the quotes around one;
/// elsewhere an empty entry is the working folder.
GAIA_API std::vector<std::string> searchPathFolders(const std::string& pathList);

/// The extensions Windows runs a program by, as PATHEXT lists them (";"-separated).
GAIA_API std::string programExtensions();

/// cmd.exe runs a git.bat in the current folder before the real git: true when `target`'s
/// extension is one of `pathext` (";"-separated) and a program of its name is in a folder
/// on `pathList` (the PATH format of this platform).
GAIA_API bool shadowsAProgram(const std::filesystem::path& target, const std::string& pathList,
                              const std::string& pathext);

/// Whether `path` names a folder's own MCP server list, however Windows may spell the name: GAIA starts the
/// programs it lists.
GAIA_API bool listsMcpServers(const std::filesystem::path& path);

/// Writing `resolved` can change what runs with no approval: a .git part, a folder on PATH, an MCP
/// server list, or on Windows a file that shadows a program on PATH. The one rule for "always" folder
/// grants and for accept-edits.
GAIA_API bool landsWhereCodeRuns(const std::filesystem::path& resolved);

/// Why the agent may never write `path`, or "" when it may: a file that runs on its own later
/// (a shell or PowerShell profile, .gitconfig, crontab, anything in a .git folder, an autostart,
/// systemd user, LaunchAgents or Startup folder), anything in GAIA's home (~/.gaia, GAIA_HOME,
/// GAIA_CONFIG_DIR) outside its documents, chat, screenshots and eval folders, gaiacpp's settings
/// file, or a system folder on the Python agent's list (Windows, Program Files, /etc, /usr/bin,
/// ~/.ssh and the like). Judged as written and once links are resolved. No approval or Full
/// access lifts it. A path `outsideShare` is true for is judged as written only, and never opened.
GAIA_API std::string protectedWriteReason(const std::string& path,
                                          const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// The folder of GAIA's own or of the system that `path` lies in, links followed: the folder
/// part of the write guard above. "" when it is in neither.
GAIA_API std::string protectedFolderOf(const std::string& path,
                                       const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// Tracks the content hash of every file an agent has read, so a later write
/// can tell "the model is editing what it saw" from "the file moved under it".
///
/// No system prompt can prevent a stale write: by the time the model emits an
/// edit, the read that justified it may be many turns old and the file may
/// have been changed by a build step, a formatter, another agent, or the user.
/// The tool has to catch it, so `file_write` and `file_edit` consult this
/// tracker and refuse rather than clobber.
///
/// Semantics:
///   - `file_read` records the SHA-256 of the file's full contents (not the
///     returned slice — a line-range read still anchors the whole file).
///   - `file_write` / `file_edit` reject when a record exists and the current
///     contents hash differently, naming both hashes and the size change.
///   - A file with no record is not blocked. Requiring a prior read would make
///     the tools unusable for creating files, and an agent that never read the
///     file has nothing stale to be wrong about.
///   - A successful write or edit re-records the new contents, so consecutive
///     edits to the same file work without an intervening read.
///
/// Thread-safe: an internal mutex guards the table.
///
/// Extension point: a future `lsp` tool (clangd) applies server-computed
/// `WorkspaceEdit`s to files the model never read. It must call
/// `recordWrite()` for each file it touches; otherwise the next `file_edit`
/// would see the LSP's own change as third-party divergence and reject it.
/// `forget()` is the hook for a file the tool no longer vouches for.
class GAIA_API FileStateTracker {
public:
    /// The result of comparing a file's current contents to what was read.
    struct Divergence {
        bool diverged = false;      ///< True when a read record exists and no longer matches
        std::string hashAtRead;     ///< Short hash captured by the last read/write
        std::string hashNow;        ///< Short hash of the contents on disk right now
        std::uint64_t sizeAtRead = 0;
        std::uint64_t sizeNow = 0;
        std::string reason;         ///< Human-readable description of the divergence
    };

    /// Process-wide tracker used by the FileIOTools callbacks.
    static FileStateTracker& instance();

    /// Record the contents an agent has just seen for `path`.
    void recordRead(const std::string& path, const std::string& contents);

    /// Record contents an agent has just written for `path`. Identical to
    /// recordRead() but named for the call site so intent stays readable.
    void recordWrite(const std::string& path, const std::string& contents);

    /// Record an already-computed hash. Use this when the caller hashed the
    /// same bytes it acted on — re-reading the file to hash it would open a
    /// window in which the anchor describes a version nobody saw.
    void recordHash(const std::string& path,
                    const std::string& hash,
                    std::uint64_t size);

    /// Compare `currentContents` against the recorded read for `path`.
    /// Returns `diverged == false` when there is no record for the path.
    Divergence check(const std::string& path,
                     const std::string& currentContents) const;

    /// Same as check(), reading the current contents from disk. A file that
    /// has a record but no longer exists counts as diverged.
    Divergence checkFile(const std::string& path) const;

    /// True when `path` has a recorded read or write.
    bool hasRecord(const std::string& path) const;

    /// Drop the record for `path` (e.g. the file was deleted or renamed).
    void forget(const std::string& path);

    /// Drop every record. Intended for tests and session resets.
    void clear();

    /// Number of tracked files.
    size_t size() const;

    /// Lowercase hex SHA-256 of `contents`.
    static std::string hashContent(const std::string& contents);

    /// Lowercase hex SHA-256 of the bytes of the file at `path`, streamed.
    /// Returns "" when the file cannot be opened.
    static std::string hashFile(const std::string& path);

private:
    FileStateTracker() = default;

    struct Impl;
    // Storage lives in the translation unit to keep <map>/<mutex> out of the
    // public header.
    static Impl& impl();
};

/// Lets a long tool give back the process's working folder once it no longer reads it. A host that
/// runs tools under one working-folder lock (the multi-chat sidecar) keeps one alive for the call;
/// file_search calls release() once its paths are absolute, so other chats go on while it walks.
/// Scopes nest: an empty one keeps a tool run inside another tool from giving back the outer lock.
class GAIA_API WorkingFolderHandoff {
public:
    explicit WorkingFolderHandoff(std::function<void()> release);
    ~WorkingFolderHandoff();

    /// Runs the release of the scope alive on this thread, at most once. Nothing when there is none.
    static void release();

    WorkingFolderHandoff(const WorkingFolderHandoff&) = delete;
    WorkingFolderHandoff& operator=(const WorkingFolderHandoff&) = delete;

private:
    std::function<void()> release_;
    std::function<void()>* previous_;
};

/// Publish a complete download without replacing an existing file.
GAIA_API void saveDownload(const std::string& path, const std::string& bytes);

/// Pre-built file I/O tool callbacks for agents.
/// Each static method returns a ToolInfo ready for ToolRegistry::registerTool().
///
/// Usage:
///   auto& reg = agent.toolRegistry();
///   reg.registerTool(FileIOTools::fileRead());
///   reg.registerTool(FileIOTools::fileWrite());
///   reg.registerTool(FileIOTools::fileEdit());
///   reg.registerTool(FileIOTools::fileSearch());
///
/// Or register all at once:
///   FileIOTools::registerAll(agent.toolRegistry());
///
/// Design note — room for `lsp`: these tools stay deliberately text-level.
/// Structural edits ("rename this symbol everywhere") are a graph operation
/// that regex cannot do correctly, and the answer is a clangd-backed `lsp`
/// tool in a follow-on milestone, not a smarter `file_edit`. That tool slots
/// in beside these without a rewrite because the two contracts it needs
/// already exist here: FileStateTracker (so LSP-applied edits and model edits
/// share one staleness ledger) and GitignoreMatcher in `gaia/ignore.h` (so
/// both agree on which files are part of the project).
class GAIA_API FileIOTools {
public:
    /// Register all file I/O tools with the given registry.
    static void registerAll(ToolRegistry& registry);

    /// file_read: Read file contents with optional line range.
    /// Args: {"path": string, "start_line"?: int, "end_line"?: int}
    /// Returns: {"content": string, "lines": int, "path": string,
    ///           "content_hash": string}
    /// The returned content_hash anchors later edits; see FileStateTracker.
    /// On error: {"error": string}
    static ToolInfo fileRead();
    /// `otherReader` takes the lower-case extension (".pdf" for a PDF header regardless of name)
    /// and says how the host reads that format. Empty when it has no tool for it.
    static ToolInfo fileRead(std::function<std::string(const std::string& ext)> otherReader);

    /// file_write: Write content to a file (creates parent dirs).
    /// Args: {"path": string, "content": string, "append"?: bool, "new_line"?: bool}
    /// Returns: {"success": true, "path": string, "bytes_written": int,
    ///           "content_hash": string, "line_break_added"?: true}
    /// An append adds the content byte for byte; with new_line it first adds
    /// the line break the file lacks (see breakBeforeAppend).
    /// Rejected with {"error": ..., "stale": true} when the file changed
    /// since it was read.
    /// On error: {"error": string}
    static ToolInfo fileWrite();
    /// The host can require atomic creation even when another process writes during approval.
    static ToolInfo fileWrite(std::function<bool()> createOnly);

    /// file_edit: Surgical string replacement in a file.
    /// Args: {"path": string, "old_string": string, "new_string": string}
    /// Returns: {"success": true, "path": string, "replacements": 1,
    ///           "content_hash": string}
    /// old_string must match exactly one place. Matching several is rejected
    /// with {"error": ..., "ambiguous": true, "match_lines": [int]} — picking
    /// one of them would edit a region the caller never named, and it would
    /// look like a success. Matching nothing is likewise an error rather than
    /// a reported no-op. An identical replacement returns "unchanged": true
    /// and an error without writing. Rejected with {"error": ..., "stale": true}
    /// when the file changed since it was read. A stale rejection carries
    /// "current_content" and its line range so the retry needs no extra read.
    /// On error: {"error": string}
    static ToolInfo fileEdit();

    /// file_search: Search for files by glob pattern and/or content pattern.
    /// Args: {"pattern": string, "path"?: string, "content_pattern"?: string, "max_results"?: int}
    /// Returns: {"matches": [{"path": string, "line"?: int, "context"?: string}],
    ///           "searched": string, "total": int, "ignored_skipped": int, "credential_files_skipped"?: int,
    ///           "incomplete"?: true, "unreadable_folders"?: int, "unreadable_files"?: int,
    ///           "metadata_unavailable"?: int, "note"?: string, "other_case"?: string}
    /// A content search returns only exact matches if it finds any. Otherwise, "other_case" marks
    /// lines that match when case is ignored.
    /// ignored_skipped counts entries excluded by ignore rules. The walk also skips .git itself.
    /// Stop (a CommandCancelScope on the calling thread) or `timeLimit` ends the walk; the
    /// matches found so far come back with "incomplete" and a note saying which ended it.
    /// "searched" names the file or folder targeted, including on a miss or partial result.
    /// Listing, metadata and content read failures also mark the result incomplete.
    /// When the folder contains the user's home, its branch is searched first.
    /// The walk runs on absolute paths after a WorkingFolderHandoff::release().
    /// With "largest": true it adds up sizes instead, for at most kDiskUsageTimeLimit: {"folder", "size",
    /// "files", "largest_folders"/"largest_files": [{"path", "size", "at_least"?}], "note", "incomplete"?}.
    /// On error: {"error": string}
    static ToolInfo fileSearch(std::chrono::milliseconds timeLimit = kFileSearchTimeLimit);

    /// How long one file_search may walk before it returns what it found.
    static constexpr std::chrono::milliseconds kFileSearchTimeLimit{60000};
    static constexpr std::chrono::milliseconds kDiskUsageTimeLimit{20000};

    /// The grant family file_write and file_edit share: "always" on one covers the other.
    static constexpr const char* kFileChangeFamily = "file_change";

    /// The grants over an offerableFolder(): new files put in it, and reading the files in it.
    static constexpr const char* kNewFilesFamily = "new_files";
    static constexpr const char* kFileReadsFamily = "file_reads";

    /// What "always" covers for a write or edit of `path`: "<folder>/*" for the
    /// folder the file sits directly in, or "" when no folder grant is safe (a
    /// home or root folder, a hidden or .git part, a folder on PATH, a link out
    /// of the folder, a file with another name). The Python agent's folder grant.
    static std::string changeScope(const std::string& path);

    /// Whether a write to `path` may share a card with others: false for one that needs its own
    /// question (a hidden or .git part, a folder on PATH, a program, a credential file, a link).
    static bool sharesCard(const std::string& path);

    /// The folder one answer about files may cover for `path`, as changeScope() writes it, or ""
    /// where that would be too broad or too private: changeScope()'s places, a drive root, home,
    /// Documents, Desktop or Downloads themselves, system, program, app-data and credential folders.
    static std::string offerableFolder(const std::string& path);

    /// The line break a new_line append puts before `content` on a file holding
    /// `existing`: "\n" or "\r\n" (the file's own style) when the file has text
    /// and neither it ends nor `content` starts with a line break; "" otherwise.
    static std::string breakBeforeAppend(const std::string& existing, const std::string& content);

    /// Where an append of `content` to `path` lands, for the approval card.
    struct AppendLanding {
        bool fileHasText = false;  ///< the file exists, can be read, and isn't empty
        std::string lastLine;      ///< its last line, without the line break
        bool newLine = false;      ///< the content starts on a line of its own
    };
    static AppendLanding appendLanding(const std::string& path, const std::string& content, bool newLine);

private:
    // Implementation callbacks
    static json doFileRead(const json& args, const std::function<std::string(const std::string&)>& otherReader);
    static json doFileWrite(const json& args, bool createOnly);
    static json doFileEdit(const json& args);
    static json doFileSearch(const json& args, std::chrono::milliseconds timeLimit);
};

} // namespace gaia
