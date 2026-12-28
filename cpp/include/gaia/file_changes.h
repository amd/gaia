// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The record of the files one turn changes, so a host can undo the turn.
//
// Written in the format of the Python agent's file_snapshots module
// (<GAIA home>/snapshots/<session>/<turn>/manifest.json, with the copies under
// blobs/). The host lists, diffs and restores turns from those files, so this
// side only records. Nothing is recorded unless a host asked for the turn.

#pragma once

#include <cstdint>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// A copy or the record could not be saved. A tool that gets one must not make its change.
class GAIA_API FileChangeError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

class GAIA_API TurnRecorder {
public:
    /// A turn's end state is copied only up to this size; a larger file keeps its checksum.
    static constexpr std::uintmax_t kMaxAfterCopyBytes = 8 * 1024 * 1024;

    /// <GAIA home>/snapshots, or "" when no home is known.
    static std::string defaultRoot();
    /// True for 1-128 of [A-Za-z0-9_.-], other than "." and "..".
    static bool validId(const std::string& id);
    /// True for an id file_snapshots.new_turn_id() makes: 14 digits, "-", 8 hex digits.
    static bool validTurnId(const std::string& id);

    /// Throws FileChangeError for a bad id or a missing or relative root.
    TurnRecorder(const std::string& sessionId, const std::string& turnId, const std::string& root = defaultRoot());
    virtual ~TurnRecorder() = default;

    /// Save `path` as it is now, or note that it doesn't exist yet, unless this turn already did.
    void capture(const std::string& path, const std::string& tool);

    /// Record the exact bytes GAIA writes. A nonempty error or an exception
    /// from the filesystem operation drops the proposed edit from the record.
    std::string write(const std::string& path, const std::string& tool, const std::string& bytes,
                      const std::function<std::string()>& apply);

    /// Record a successful file_read or a deletion observed by file_write
    /// (empty hash) as a possible new base for the next direct or shell edit.
    /// Reading alone never changes what the user can undo.
    void noteRead(const std::string& path, const std::string& hash);

    /// Did this turn's command replace exactly the version the file tool saw?
    bool shellRewrote(const std::string& path, const std::string& prior, const std::string& current);

    /// Compare a reported formatter output to the checked target set.
    static std::string fileKey(const std::string& path);

    /// Refuse a shell write to a direct edit or its parent if the saved
    /// version has changed. Returns true if the file itself is already saved.
    bool checkShellTarget(const std::string& path, bool directory, std::set<std::string>& priorWrites,
                          bool pythonOnly = false);

    /// Batch snapshots for one command. Failure blocks an explicit target.
    /// A best-effort folder watch instead reports incomplete coverage (false).
    bool captureShellFiles(const std::vector<std::string>& paths, const std::string& tool,
                           std::set<std::string>& priorWrites, bool explicitTargets);

    /// Stage re-read versions only after all command targets pass preflight.
    struct ReviewedFile {
        std::string hash, blob;
        json entry;
    };
    using ShellReviews = std::map<std::string, ReviewedFile>;
    ShellReviews prepareShell(const std::set<std::string>& targets);

    /// Save the command's results before a later user edit can affect undo.
    void reconcileShellChanges(const std::set<std::string>& watchedKeys, const ShellReviews& reviews = {});

    /// Record each {path, folders made for it} as new since a command ran.
    void noteCreated(const std::vector<std::pair<std::string, std::vector<std::string>>>& created,
                     const std::string& tool);

    /// Expected bytes of an exclusively published file. A header finalized
    /// after streaming (e.g. WAV) is checked separately from the payload.
    struct PublishedBytes {
        std::uintmax_t size;
        std::string payloadSha256, header;
    };
    void notePublished(const std::string& path, const std::string& tool, const PublishedBytes& expected);

    /// Work no copy was kept for: the turn is shown as "undo may be incomplete".
    /// Virtual so an agent that never records doesn't link the recorder.
    virtual void noteUntracked(const std::string& kind, const std::string& detail, bool uncertain = false);

    /// Compare names, write times and sizes before and after an untracked command. Never copy
    /// the working folder for Undo: a script may have moved the person's only copy there.
    using OutputStamps = std::map<std::string, std::pair<std::filesystem::file_time_type, std::uintmax_t>>;
    static OutputStamps recentOutputs(const std::vector<std::string>& folders, std::filesystem::file_time_type start);
    void noteUntrackedOutputs(const std::string& kind, const std::string& detail,
                              const OutputStamps& before, const OutputStamps& after);

    /// Hide working files in GAIA's temporary folder from the change count.
    /// Keep published and named outputs, and the only copy of a result. Undo covers every file.
    void setOwnFolder(const std::string& folder);
    std::string ownFolder();

    /// Save the state the turn left each file in. A turn that changed nothing leaves no record.
    /// Without an answer, nothing says which temporary files matter, so none is marked.
    void finish(const std::string& answer = "");

    /// The turn's folder: <root>/<session>/<turn>.
    const std::string& directory() const { return dir_; }

private:
    void start();
    bool captureLocked(const std::string& path, const std::string& tool, bool watched);
    void reviewedBase(json& entry, const std::string& hash, const std::string& blob);
    void saveOrThrow(const std::string& target);
    void save();
    void saveNote();
    void saveResult(json& entry, const std::string& name, const PublishedBytes* expected = nullptr);
    void dropUnchangedWatched();
    void markTemporary(const std::string& answer);
    std::string remedy() const;

    std::string dir_;
    std::set<std::string> published_;  // paths recorded by notePublished, even when the answer omits them
    std::string ownFolder_;  // normalized, with a trailing separator; "" for none
    std::string ownFolderPath_;  // as given
    std::mutex mutex_;
    json manifest_;
    std::map<std::string, std::size_t> known_;  // normalized path to manifest index until finish()
    std::map<std::string, std::string> rereads_;  // external versions actually read in this turn
    std::map<std::string, std::string> shellFrom_;  // last direct write before a series of shell changes
    std::size_t revision_ = 0;
    bool started_ = false;
    bool closed_ = false;
};

/// Makes `recorder` the one this thread's tools report to, for the scope's life. Null changes nothing.
class GAIA_API FileChangeScope {
public:
    explicit FileChangeScope(std::shared_ptr<TurnRecorder> recorder);
    ~FileChangeScope();
    static TurnRecorder* current();

    FileChangeScope(const FileChangeScope&) = delete;
    FileChangeScope& operator=(const FileChangeScope&) = delete;

private:
    std::shared_ptr<TurnRecorder> recorder_;
    TurnRecorder* previous_;
};

/// Call before writing, replacing, creating or deleting `path`. Outside a recorded turn this does
/// nothing; inside one it throws FileChangeError when the copy can't be saved.
GAIA_API void beforeFileChange(const std::string& path, const std::string& tool);

/// Run an atomic write, using the active host's undo recorder when present.
GAIA_API std::string recordedWrite(const std::string& path, const std::string& tool, const std::string& bytes,
                                   const std::function<std::string()>& apply);

/// Record work in the current turn that no copy was kept for.
GAIA_API void noteUntrackedWork(const std::string& kind, const std::string& detail, bool uncertain = false);

/// The files a folder held before a command ran.
struct FolderWatch {
    std::string folder;
    std::set<std::string> files, dirs;  // as keys
    std::set<std::string> priorWrites;  // files still unmodified when the watch began
    std::string tool;
};

/// Bounds on the folders copied before one command; past them its changes there stay untracked.
struct FolderWatchLimits {
    std::size_t files = 1000;
    std::uintmax_t bytes = 128 * 1024 * 1024;
};

/// Copy the files in `folder` so a command that moves, renames or deletes them can be undone.
/// nullopt outside a recorded turn, when the folder doesn't fit in `left` (which is reduced by
/// what was taken), or when a file in it can't be copied. `partial` is set when it holds a link or
/// an empty folder, which undo doesn't bring back.
GAIA_API std::optional<FolderWatch> watchFolder(const std::string& folder, const std::string& tool,
                                                FolderWatchLimits& left, bool* partial = nullptr);

/// Record the files that appeared in the folder since.
GAIA_API void noteFolderChanges(const FolderWatch& watch);

/// Record the files in a folder that wasn't there before. False when it holds no file, a link or
/// more than one watch allows, so undo can't account for it.
GAIA_API bool noteNewFolder(const std::string& folder, const std::vector<std::string>& missingBefore,
                            const std::string& tool);

/// Folders the text of a script names by full path, as themselves or as the parent of what it names,
/// that exist and are neither a drive's root nor the home folder.
GAIA_API std::vector<std::string> foldersNamedIn(const std::string& source);

/// Ancestors of `path` that don't exist yet, outermost first.
GAIA_API std::vector<std::string> missingParents(const std::string& path);

/// True for the undo store and everything in it: never searched or indexed.
GAIA_API bool isUndoStore(const std::string& path);

/// True for a symbolic link, and on Windows a junction.
GAIA_API bool isFileLink(const std::string& path);

}  // namespace gaia
