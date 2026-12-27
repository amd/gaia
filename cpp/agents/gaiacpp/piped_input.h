// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <functional>
#include <stdexcept>
#include <string>
#include <system_error>
#include <thread>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <poll.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#include "gaia/file_tools.h"

namespace gaia {

/// Text piped or redirected into a run that already has its prompt. Construct it before anything
/// else is opened: a closed stdin's number can be taken by the next file.
class PipedInput {
public:
    static constexpr size_t kMaxBytes = 64u * 1024 * 1024;
    /// How long a pipe nobody has written to may hold the run up, counted from construction.
    static constexpr std::chrono::seconds kFirstByteWait{3};

    PipedInput() : kind_(kindOfStdin()), started_(std::chrono::steady_clock::now()) {}

    struct Result {
        std::string bytes;
        std::string unread;    ///< why nothing was read from an open stdin; empty when that is normal
        bool stopped = false;  ///< `stop` returned true first
    };

    /// Reads to the end once the first bytes are there. Never blocks in a read of a pipe, so `stop` is
    /// always seen and, on Windows, a child process started meanwhile can't hang on it.
    Result read(const std::function<bool()>& stop) const {
        Result r;
        if (kind_ == Kind::None) return r;
        try {
            readAll(r, stop);
        } catch (const std::system_error& e) {
            const std::string why = "it could not be read (" + e.code().message() + ")";
            if (!r.bytes.empty()) throw std::runtime_error("The piped text was cut short: " + why + ".");
            r.unread = why;
        }
        return r;
    }

private:
    enum class Kind { None, File, Pipe };

    void readAll(Result& r, const std::function<bool()>& stop) const {
        std::string chunk(65536, '\0');
        for (;;) {
            if (stop()) {
                r.stopped = true;
                return;
            }
            if (kind_ == Kind::Pipe && !ready()) {
                if (r.bytes.empty() && std::chrono::steady_clock::now() - started_ >= kFirstByteWait) {
                    r.unread = "nothing arrived on it within " + std::to_string(kFirstByteWait.count()) + " seconds";
                    return;
                }
                continue;
            }
            const size_t got = readSome(chunk);
            if (got == 0) return;
            r.bytes.append(chunk, 0, got);
            if (r.bytes.size() > kMaxBytes) {
                throw std::runtime_error("The piped text is over " + std::to_string(kMaxBytes >> 20) +
                                         " MB. Save it to a file and name the file in the prompt instead.");
            }
        }
    }

#ifdef _WIN32
    static Kind kindOfStdin() {
        const HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
        if (in == nullptr || in == INVALID_HANDLE_VALUE) return Kind::None;
        switch (GetFileType(in)) {
            case FILE_TYPE_DISK: return Kind::File;
            case FILE_TYPE_PIPE: return isMsysTerminal(in) ? Kind::None : Kind::Pipe;
            default: return Kind::None;  // a console or NUL
        }
    }

    // Git Bash's own window hands a program its terminal as a pipe named "\msys-<id>-pty0-from-master".
    static bool isMsysTerminal(HANDLE in) {
        alignas(FILE_NAME_INFO) char buffer[sizeof(FILE_NAME_INFO) + MAX_PATH * sizeof(wchar_t)] = {};
        if (!GetFileInformationByHandleEx(in, FileNameInfo, buffer, sizeof(buffer))) return false;
        const auto* info = reinterpret_cast<const FILE_NAME_INFO*>(buffer);
        const std::wstring name(info->FileName, info->FileNameLength / sizeof(wchar_t));
        return (name.find(L"msys-") != std::wstring::npos || name.find(L"cygwin-") != std::wstring::npos) &&
               name.find(L"-pty") != std::wstring::npos;
    }

    // True when a read returns at once: bytes are waiting, or the other end is closed.
    static bool ready() {
        DWORD waiting = 0;
        if (!PeekNamedPipe(GetStdHandle(STD_INPUT_HANDLE), nullptr, 0, nullptr, &waiting, nullptr)) {
            const DWORD error = GetLastError();
            if (error == ERROR_BROKEN_PIPE || error == ERROR_PIPE_NOT_CONNECTED) return true;
            throw readError(static_cast<int>(error));
        }
        if (waiting > 0) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
        return false;
    }

    static size_t readSome(std::string& into) {
        DWORD got = 0;
        if (ReadFile(GetStdHandle(STD_INPUT_HANDLE), into.data(), static_cast<DWORD>(into.size()), &got, nullptr)) {
            return got;
        }
        const DWORD error = GetLastError();
        if (error == ERROR_BROKEN_PIPE || error == ERROR_PIPE_NOT_CONNECTED || error == ERROR_HANDLE_EOF) return 0;
        throw readError(static_cast<int>(error));
    }
#else
    static Kind kindOfStdin() {
        struct stat st {};
        if (fstat(STDIN_FILENO, &st) != 0) return Kind::None;
        if (S_ISREG(st.st_mode)) return Kind::File;
        // Node gives a child a socket where others give it a pipe.
        return S_ISFIFO(st.st_mode) || S_ISSOCK(st.st_mode) ? Kind::Pipe : Kind::None;
    }

    static bool ready() {
        struct pollfd p {};
        p.fd = STDIN_FILENO;
        p.events = POLLIN;
        return poll(&p, 1, 50) > 0;
    }

    static size_t readSome(std::string& into) {
        for (;;) {
            const ssize_t got = ::read(STDIN_FILENO, into.data(), into.size());
            if (got >= 0) return static_cast<size_t>(got);
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
            } else if (errno == ECONNRESET) {
                return 0;
            } else if (errno != EINTR) {
                throw readError(errno);
            }
        }
    }
#endif

    static std::system_error readError(int code) { return {code, std::system_category()}; }

    Kind kind_;
    std::chrono::steady_clock::time_point started_;
};

/// Piped bytes as UTF-8 text with \n line ends: byte-order marks dropped, UTF-16 and Windows-1252
/// decoded. `repaired` counts the bytes that were not UTF-8. Throws for binary data.
inline std::string pipedText(std::string bytes, size_t& repaired) {
    repaired = 0;
    const std::string head = bytes.substr(0, 8192);
    if (textKind(head) == TextKind::Utf16) {
        bytes = utf16ToUtf8(bytes);
    } else if (bytes.find('\0') != std::string::npos) {
        throw std::runtime_error("The piped input is binary data, not text. Save it to a file and name the file "
                                 "in the prompt instead.");
    } else {
        repaired = repairLegacyBytes(bytes);
    }
    if (bytes.compare(0, 3, "\xEF\xBB\xBF") == 0) bytes.erase(0, 3);
    std::string text;
    text.reserve(bytes.size());
    for (size_t i = 0; i < bytes.size(); ++i) {
        if (bytes[i] != '\r' || i + 1 == bytes.size() || bytes[i + 1] != '\n') text += bytes[i];
    }
    return text;
}

}  // namespace gaia
