// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <cmath>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <utility>

#include "document_coordinator.h"
#include "gaia/database.h"
#include "path_utils.h"

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace gaia::detail {
namespace library_document {
namespace fs = std::filesystem;

inline constexpr auto unavailable = "Cannot verify this library document. Check its attachment and add it again.";

inline void require(bool valid) {
    if (!valid) throw std::runtime_error(unavailable);
}

inline bool hex(const std::string& text, size_t length) {
    return text.size() == length && text.find_first_not_of("0123456789abcdef") == std::string::npos;
}

// The app records resolved local paths. Never follow a link to another profile
// or let a directory junction redirect a copy between two readers.
inline void checkPath(const fs::path& file) {
    require(file.is_absolute() && file == file.lexically_normal() && file.u8string().find('\0') == std::string::npos);
#ifdef _WIN32
    require(file.root_name().native().size() == 2 && file.relative_path().native().find(L':') == std::wstring::npos);
    for (auto path = file; path != path.root_path(); path = path.parent_path()) {
        const auto attributes = GetFileAttributesW(path.c_str());
        require(attributes != INVALID_FILE_ATTRIBUTES && !(attributes & FILE_ATTRIBUTE_REPARSE_POINT));
    }
#else
    std::error_code error;
    require(fs::canonical(file, error) == file && !error);
#endif
}

// Match Python's decimal st_dev:st_ino exactly. Keep any pin on the worker's
// stack, through the second digest check. The app owns all cleanup.
struct File {
    std::string identity;
    uint64_t size = 0;
    double mtime = 0;

    File() = default;
    File(const File&) = delete;
    File& operator=(const File&) = delete;
#ifdef _WIN32
    HANDLE handle = INVALID_HANDLE_VALUE;
    ~File() {
        if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle);
    }

    // FILE_ID_INFO includes the full volume serial and a little-endian
    // 128-bit index. Neither fits the legacy BY_HANDLE_FILE_INFORMATION.
    static std::string index(const FILE_ID_128& id) {
        std::string digits = "0";
        for (size_t i = sizeof(id.Identifier); i > 0; --i) {
            unsigned carry = id.Identifier[i - 1];
            for (auto& digit : digits) {
                carry += 256u * static_cast<unsigned>(digit - '0');
                digit = static_cast<char>('0' + carry % 10u);
                carry /= 10u;
            }
            while (carry) {
                digits += static_cast<char>('0' + carry % 10u);
                carry /= 10u;
            }
        }
        require(digits != "0");
        return {digits.rbegin(), digits.rend()};
    }

    void open(const fs::path& file, bool pin = false, uint64_t* change = nullptr) {
        checkPath(file);
        handle = CreateFileW(file.c_str(), pin ? GENERIC_READ : FILE_READ_ATTRIBUTES,
                             pin ? FILE_SHARE_READ : FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                             nullptr, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        BY_HANDLE_FILE_INFORMATION info{};
        FILE_ID_INFO id{};
        require(handle != INVALID_HANDLE_VALUE && GetFileType(handle) == FILE_TYPE_DISK &&
                GetFileInformationByHandle(handle, &info) && info.nNumberOfLinks == 1 &&
                !(info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)) &&
                GetFileInformationByHandleEx(handle, FileIdInfo, &id, sizeof(id)));
        identity = std::to_string(id.VolumeSerialNumber) + ":" + index(id.FileId);
        if (change) {
            FILE_BASIC_INFO times{};
            require(GetFileInformationByHandleEx(handle, FileBasicInfo, &times, sizeof(times)));
            *change = static_cast<uint64_t>(times.ChangeTime.QuadPart);
        }
        size = (uint64_t{info.nFileSizeHigh} << 32) | info.nFileSizeLow;
        const auto& time = info.ftLastWriteTime;
        const auto ticks = (uint64_t{time.dwHighDateTime} << 32) | time.dwLowDateTime;
        mtime = static_cast<double>(static_cast<int64_t>(ticks / 10000000) - 11644473600LL) +
                static_cast<double>(ticks % 10000000) / 1e7;
    }
#else
    int handle = -1;
    ~File() {
        if (handle >= 0) ::close(handle);
    }

    void open(const fs::path& file, bool pin = false, uint64_t* change = nullptr) {
        checkPath(file);
        struct stat info {};
        if (pin) {
            handle = ::open(file.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
            require(handle >= 0 && ::flock(handle, LOCK_SH | LOCK_NB) == 0 && ::fstat(handle, &info) == 0);
        } else {
            require(::lstat(file.c_str(), &info) == 0);
        }
        require(S_ISREG(info.st_mode) && info.st_nlink == 1 && info.st_ino != 0 && info.st_size >= 0);
        identity = std::to_string(info.st_dev) + ":" + std::to_string(info.st_ino);
        size = static_cast<uint64_t>(info.st_size);
#ifdef __APPLE__
        const auto& time = info.st_mtimespec;
        const auto& modified = info.st_ctimespec;
#else
        const auto& time = info.st_mtim;
        const auto& modified = info.st_ctim;
#endif
        if (change)
            *change = static_cast<uint64_t>(modified.tv_sec) * 1000000000u + static_cast<uint64_t>(modified.tv_nsec);
        mtime = static_cast<double>(time.tv_sec) + static_cast<double>(time.tv_nsec) / 1e9;
    }
#endif
};

struct Reference {
    std::string documentId;
    int64_t revision;
    std::string lease;  // Private to the authenticated host. Never part of status or a tool call.

    bool valid() const {
        return !documentId.empty() && documentId.size() <= 128 && documentId.find('\0') == std::string::npos &&
               revision > 0 && hex(lease, 64);
    }

    bool operator==(const Reference& other) const {
        return documentId == other.documentId && revision == other.revision && lease == other.lease;
    }
};

// A generation can reuse one read-only connection for its many worker
// checkpoints. A concurrent check uses a private connection instead of
// waiting for another query's busy timeout or sharing its read transaction.
struct Reader {
    std::mutex mutex;
    fs::path path;
    std::string identity;
    std::optional<Database> connection;

    Database& open(const fs::path& file, const std::string& id) {
        if (!connection || path != file || identity != id) {
            Database::Options options;
            options.readOnly = true;
            options.busyTimeoutMs = 50;
            path = file;
            identity = id;
            connection.emplace(file.u8string(), options);
        }
        return *connection;
    }
};

struct Row {
    Reference ref;
    fs::path home;
    std::string databaseId, file, sha256, originalId, copy, copyId;
    uint64_t bytes;
    double mtime;
    int64_t expires;
    std::shared_ptr<Reader> reader;

    fs::path source() const { return home / "document-preparations" / fs::u8path(copy); }

    void validate() const {
        const auto path = fs::u8path(file);
        const auto ext = path.extension().u8string();
        const auto lower = lowerAscii(ext);
        // The app issues copies only for its text and structured document formats.
        static const std::set<std::string> formats = {".txt", ".md", ".mdx", ".markdown", ".rst", ".log",
                                                     ".pdf", ".pptx", ".docx", ".xlsx", ".csv", ".tsv", ".json", ".epub"};
        require(ref.valid() &&
                path.is_absolute() && path == path.lexically_normal() && file.find('\0') == std::string::npos &&
                formats.count(lower) && hex(sha256, 64) && bytes && bytes <= 128 * 1024 * 1024 &&
                !originalId.empty() && std::isfinite(mtime) && expires > 0);
        const auto relative = path.lexically_relative(home);
        require((relative.empty() || *relative.begin() == "..") && (copy.empty() == copyId.empty()));
        if (!copy.empty()) require(hex(copy.substr(0, 32), 32) && copy.substr(32) == ext && originalId != copyId);
    }
};

// One projection per check. No statement or read transaction may cross a
// wait, or a second app's cancellation can be hidden by an old WAL snapshot.
inline std::optional<Row> read(const Reference* grant, const std::string& session = {},
                               const std::string& selected = {}, const std::shared_ptr<Reader>& reader = {}) {
    try {
        require(!paths::isSet("GAIA_ALLOWED_PATHS"));
        const auto home = fs::u8path(paths::gaiaHome());
        const auto runtime = paths::normalize(paths::envValue("GAIA_HOME"));
        require(!home.empty() && home != home.root_path() &&
                home == fs::u8path(runtime.empty() ? paths::defaultGaiaHome() : runtime));
        const auto user = fs::u8path(paths::homeDir()).lexically_relative(home);
        require(user.empty() || *user.begin() == "..");
        const auto path = home / "chat" / "gaia_chat.db";
        File database;
        database.open(path);
        Reader local;
        std::unique_lock<std::mutex> exclusive;
        if (reader) exclusive = std::unique_lock<std::mutex>(reader->mutex, std::try_to_lock);
        auto& db = (exclusive.owns_lock() ? *reader : local).open(path, database.identity);
        // Neither view exists before the first eligible upload. A partial
        // contract is an error, as is an explicit request without a grant.
        if (!db.tableExists("native_document_sessions_v1")) {
            require(!grant && !db.tableExists("native_document_grants_v1"));
            return {};
        }
        std::string sql =
            "SELECT g.document_id, g.revision, g.lease, g.filepath, g.file_hash, g.file_size, g.file_mtime, "
            "g.original_id, g.expires_at, g.snapshot, g.snapshot_id FROM native_document_grants_v1 g ";
        if (grant) {
            sql += "WHERE g.document_id = ? AND g.revision = ? AND g.lease = ? ";
        } else {
            require(!session.empty() && !selected.empty());
            sql += "JOIN native_document_sessions_v1 s ON s.document_id = g.document_id "
                   "AND s.revision = g.revision AND s.filepath = g.filepath "
                   "WHERE s.session_id = ? AND s.filepath = ? ";
        }
        auto statement = db.prepare(sql + "AND g.expires_at > CAST(strftime('%s','now') AS INTEGER) LIMIT 2");
        if (grant) {
            statement.bindAll(grant->documentId, grant->revision, grant->lease);
        } else {
            statement.bindAll(session, selected);
        }
        if (!statement.step()) return {};
        require(statement.columnType(1) == ColumnType::Integer && statement.columnType(5) == ColumnType::Integer &&
                statement.columnType(6) == ColumnType::Float && statement.columnType(8) == ColumnType::Integer &&
                statement.isNull(9) == statement.isNull(10));
        Row row{{statement.columnText(0), statement.columnInt64(1), statement.columnText(2)},
                home, database.identity, statement.columnText(3), statement.columnText(4),
                statement.columnText(7), statement.columnText(9), statement.columnText(10),
                static_cast<uint64_t>(statement.columnInt64(5)), statement.columnDouble(6), statement.columnInt64(8),
                reader};
        require(!statement.step() && (grant ? row.ref == *grant : row.file == selected));
        row.validate();
        return row;
    } catch (const std::exception&) {
        // SQLite and filesystem diagnostics can include the private profile.
        throw std::runtime_error(unavailable);
    }
}

inline bool current(const Row& row, bool reading) {
    const auto next = read(&row.ref, {}, {}, row.reader);
    if (!next || next->home != row.home || next->databaseId != row.databaseId || next->file != row.file ||
        next->originalId != row.originalId || next->sha256 != row.sha256 || next->mtime != row.mtime ||
        next->bytes != row.bytes || next->expires != row.expires)
        return false;
    // After acknowledged source closure, a ready job is still usable. Its
    // original attachment and digest are verified separately at installation.
    if (next->copy.empty()) return !reading;
    return next->copy == row.copy && next->copyId == row.copyId;
}

inline bool matches(const Row& row, const File& file, bool copy) {
    return file.size == row.bytes && (copy ? file.identity == row.copyId
                                          : file.identity == row.originalId && file.mtime == row.mtime);
}

inline DocumentCoordinator::Snapshot snapshot(std::shared_ptr<const Row> row) {
    const auto check = [row](const std::string& name) -> std::string {
        if (name != row->source().u8string() || !current(*row, true)) return unavailable;
        File source;
        source.open(row->source());
        return matches(*row, source, true) ? "" : unavailable;
    };
    const auto pin = [row]() -> std::shared_ptr<const void> {
        try {
            const auto path = row->source();
#ifndef _WIN32
            struct stat folder {};
            require(::lstat(path.parent_path().c_str(), &folder) == 0 && S_ISDIR(folder.st_mode) &&
                    folder.st_uid == ::geteuid() && !(folder.st_mode & 0077));
#endif
            auto held = std::make_shared<File>();
            held->open(path, true);
            require(matches(*row, *held, true));
            return held;
        } catch (const std::exception&) {
            throw std::runtime_error(unavailable);
        }
    };
    return {row->source().u8string(), row->sha256, check, pin};
}

}  // namespace library_document

// Private to an authenticated host. Keep a single upload per reference and
// provider generation. Both an early foreground lookup and a late dispatch
// can find that upload. Neither an agent nor a client supplies a copy path.
class LibraryUpload {
    using Queue = DocumentCoordinator;
    using Check = Queue::Check;

public:
    using Reference = library_document::Reference;
    struct Status {
        int64_t revision;
        Queue::Status progress;
        bool sourceClosed;
    };

    static std::optional<Reference> lookup(const std::string& session, const std::string& selected,
                                           const std::shared_ptr<library_document::Reader>& reader = {}) {
        const auto row = library_document::read(nullptr, session, selected, reader);
        if (!row) return {};
        return row->ref;
    }

    // The host owns policy and provider checks. This callback may outlive a
    // cancellation and must never capture a live agent or prompt for access.
    static LibraryUpload submit(Queue& queue, const Reference& ref, Check owner,
                                const std::shared_ptr<library_document::Reader>& reader = {}) {
        using namespace library_document;
        require(owner && ref.valid());
        auto found = read(&ref, {}, {}, reader);
        require(found && !found->copy.empty());
        const auto row = std::make_shared<const Row>(std::move(*found));
        const auto check = [row, owner = std::move(owner)](const std::string& file) -> std::string {
            if (file != row->file) return unavailable;
            try {
                if (const auto why = owner(file); !why.empty()) return why;
                if (!current(*row, false)) return unavailable;
                File original;
                original.open(std::filesystem::u8path(file));
                return matches(*row, original, false) ? "" : unavailable;
            } catch (const std::exception&) {
                return unavailable;
            }
        };
        return LibraryUpload(ref, queue.submit(row->file, ref.revision, check, snapshot(row)));
    }

    Status status(Queue& queue) const {
        return {ref_.revision, queue.status(ticket_), queue.sourceClosed(ticket_)};
    }

    void cancel(Queue& queue) const { queue.cancel(ticket_); }

    // Each call joins with its own ticket only inside the authorized tool.
    // Stop detaches that waiter. A library withdrawal revokes the source.
    json indexViaTool(Queue& queue, ToolRegistry& tools, DocumentIndex& target, const std::string& session,
                      const std::string& selected, const Check& receiving, const Queue::Stop& stop = {},
                      std::shared_ptr<library_document::Reader> reader = {}) const {
        if (!reader) reader = std::make_shared<library_document::Reader>();
        const auto attached = [ref = ref_, session, selected, reader](const std::string& file) -> std::string {
            if (session.empty() || selected != file) return library_document::unavailable;
            const auto grant = LibraryUpload::lookup(session, selected, reader);
            return grant && *grant == ref ? "" : library_document::unavailable;
        };
        return queue.indexViaTool(tools, target, ticket_, selected, ref_.revision, attached, receiving, stop);
    }

private:
    LibraryUpload(Reference ref, Queue::Ticket ticket) : ref_(std::move(ref)), ticket_(std::move(ticket)) {}

    Reference ref_;
    Queue::Ticket ticket_;
};

}  // namespace gaia::detail
