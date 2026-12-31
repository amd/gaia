// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/process.h"
#include "gaia/types.h"
#include "gaia/utf8.h"
#include "text_util.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cctype>
#include <cstdint>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <memory>
#include <mutex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#ifdef _WIN32
#   ifndef WIN32_LEAN_AND_MEAN
#       define WIN32_LEAN_AND_MEAN
#   endif
#   ifndef NOMINMAX
#       define NOMINMAX
#   endif
#   include <windows.h>
#   include <winioctl.h>
#   include <direct.h>
#   include <fcntl.h>
#   include <io.h>
#else
#   include <cerrno>
#   include <csignal>
#   include <cstdlib>
#   include <fcntl.h>
#   include <signal.h>
#   include <sys/file.h>
#   include <sys/stat.h>
#   include <sys/types.h>
#   include <sys/wait.h>
#   include <unistd.h>
#   include <dirent.h>
#   include <sys/resource.h>
#   ifdef __linux__
#       include <sys/prctl.h>
#   endif
#   ifdef __APPLE__
#       include <crt_externs.h>
#   else
extern char** environ;
#   endif
#endif

#include "pipe_write.h"
#include "process_tree.h"
#include "win_utf8.h"

namespace gaia {

// ---------------------------------------------------------------------------
// Internal helpers
// ---------------------------------------------------------------------------

namespace {

// The cancel check of the CommandCancelScope alive on this thread, if any.
thread_local const std::function<bool()>* t_cancelled = nullptr;

bool cancelRequestedHere() { return t_cancelled && *t_cancelled && (*t_cancelled)(); }

using OutputObserver = std::function<void(const std::string&)>;

// The output observer of the CommandOutputScope alive on this thread, if any.
thread_local const OutputObserver* t_output = nullptr;

constexpr auto kOutputTick = std::chrono::milliseconds(100);

void observe(const OutputObserver* observer, const char* data, size_t size) {
    if (observer && *observer) (*observer)(std::string(data, size));
}

#ifdef _WIN32
// Commands, folders and file names are UTF-8 strings; Windows takes them wide.
using detail::narrow;
using detail::widen;
#endif

#ifdef _WIN32
/// `command` for cmd.exe with each `python3` it starts written as `python` (a command) instead.
/// cmd.exe has no functions, and a python3.bat would end the line it is on. It stops at the first program that could change PATH, such as a
/// virtual environment's activate.bat: what comes after may mean another Python.
std::string withPython3As(const std::string& command, const std::string& python) {
    static const std::string kName = "python3";
    std::string out;
    bool starts = true, quoted = false;  // whether a program's name can stand here
    for (size_t i = 0; i < command.size();) {
        const char c = command[i];
        if (starts && !std::strchr(" \t\r\n&|@(", c) && detail::lowerAscii(command.substr(i, kName.size())) != kName) {
            const std::string word = detail::lowerAscii(command.substr(i, command.find_first_of(" \t\r\n&|<>()", i) - i));
            static const std::set<std::string> kLeavePath = {"cd", "chdir", "echo", "dir", "type", "mkdir", "python", "py"};
            if (!kLeavePath.count(word)) return out + command.substr(i);
        }
        if (starts && detail::lowerAscii(command.substr(i, kName.size())) == kName) {
            size_t end = i + kName.size();
            if (detail::lowerAscii(command.substr(end, 4)) == ".exe") end += 4;
            if (end == command.size() || std::strchr(" \t\r\n&|<>)", command[end])) {
                out += python;
                i = end;
                starts = false;
                continue;
            }
        }
        if (c == '\n') starts = true, quoted = false;
        else if (c == '"') quoted = !quoted, starts = false;
        else if (quoted) starts = false;
        else if (c == '|' || (c == '&' && (i == 0 || command[i - 1] != '>'))) starts = true;  // not 2>&1
        else if (c == '^' && i + 1 < command.size()) out += command[i++], starts = false;
        else if (c != ' ' && c != '\t' && c != '@' && c != '(') starts = false;
        out += command[i++];
    }
    return out;
}
#endif

/// Up to `size` bytes from `stream`; 0 at its end or on a failed or cancelled read.
size_t readSome(FILE* stream, char* data, size_t size) {
#ifdef _WIN32
    // Whatever the pipe holds now, where fread would wait for all `size` bytes.
    const int got = _read(_fileno(stream), data, static_cast<unsigned>(size));
    return got > 0 ? static_cast<size_t>(got) : 0;
#else
    return std::fread(data, 1, size, stream);
#endif
}

/// One stream as it is captured: its first `headCap` bytes, the last `tailCap` of the rest, and how many came
/// after the head. Memory stays under headCap + 2 * tailCap however much the command writes.
struct Capture {
    Capture(size_t head, size_t tail) : headCap(head), tailCap(tail) {}

    void add(const char* data, size_t n) {
        const size_t toHead = std::min(n, headCap - std::min(headCap, head.size()));
        head.append(data, toHead);
        data += toHead;
        n -= toHead;
        if (n == 0) return;
        dropped += n;
        if (tailCap == 0) return;
        if (n >= tailCap) {
            tail.assign(data + (n - tailCap), tailCap);
            return;
        }
        tail.append(data, n);
        // Trimmed at twice the cap, so a long stream is copied once per cap, not once per read.
        if (tail.size() >= 2 * tailCap) tail.erase(0, tail.size() - tailCap);
    }

    /// Moves the capture into a result's fields for one stream.
    void store(std::string& out, std::string& outTail, std::uint64_t& outDropped) {
        if (tail.size() > tailCap) tail.erase(0, tail.size() - tailCap);
        out = std::move(head);
        outTail = std::move(tail);
        outDropped = dropped;
    }

    size_t headCap;
    size_t tailCap;
    std::string head;
    std::string tail;
    std::uint64_t dropped = 0;
};

/// Read a FILE* to its end into `capture`. Each piece read, kept or not, goes to `observer` as it arrives.
void readStream(FILE* stream, Capture& capture, const OutputObserver* observer = nullptr) {
    if (!stream) return;
    std::array<char, 4096> buffer;
    // Read to the end even past the caps, or the process would block on a full pipe. Never again
    // after a read returned nothing: one more could wait for good on a pipe a background process holds.
    for (;;) {
        const size_t bytesRead = readSome(stream, buffer.data(), buffer.size());
        if (bytesRead == 0) break;
        observe(observer, buffer.data(), bytesRead);
        capture.add(buffer.data(), bytesRead);
    }
}

/// `head`, then when `dropped` bytes followed it a line saying how many are missing, then `tail`.
std::string joinCapture(const std::string& head, const std::string& tail, std::uint64_t dropped) {
    // Nothing is missing when the tail holds every byte past the head.
    if (dropped == tail.size()) return head + tail;
    // Whole characters on both sides of the cut.
    size_t headEnd = head.size();
    if (!head.empty()) {
        const size_t last = utf8Boundary(head, head.size() - 1);
        if (static_cast<unsigned char>(head[last]) >= 0xC0 && utf8SequenceLength(head, last) == 0) headEnd = last;
    }
    size_t tailStart = 0;
    while (tailStart < tail.size() && tailStart < 3 && (static_cast<unsigned char>(tail[tailStart]) & 0xC0) == 0x80) {
        ++tailStart;
    }
    const std::uint64_t total = head.size() + dropped;
    const std::uint64_t omitted = dropped - tail.size() + (head.size() - headEnd) + tailStart;
    std::string out = head.substr(0, headEnd);
    if (tail.empty()) {
        return out + "\n... [output cut here: " + std::to_string(omitted) + " more bytes were not kept, of " +
               std::to_string(total) + " in all]";
    }
    return out + "\n... [" + std::to_string(omitted) + " bytes of output left out here: this is the first " +
           std::to_string(headEnd) + " and the last " + std::to_string(tail.size() - tailStart) + " of " +
           std::to_string(total) + " bytes] ...\n" + tail.substr(tailStart);
}

#ifdef _WIN32

// Pipes are read binary, because text mode ends a stream at a 0x1A byte; CRLF is folded here instead.
std::string foldCrLf(std::string text) {
    size_t out = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] == '\r' && i + 1 < text.size() && text[i + 1] == '\n') continue;
        text[out++] = text[i];
    }
    text.resize(out);
    return text;
}

/// Save current working directory (Windows).
std::string saveCwd() {
    wchar_t buf[32768];
    if (_wgetcwd(buf, static_cast<int>(sizeof(buf) / sizeof(buf[0])))) {
        return narrow(buf);
    }
    return "";
}

/// Change working directory (Windows). Returns true on success.
bool changeCwd(const std::string& dir) {
    return _wchdir(widen(dir).c_str()) == 0;
}

#else

/// Save current working directory (POSIX).
std::string saveCwd() {
    char buf[4096];
    if (getcwd(buf, sizeof(buf))) {
        return std::string(buf);
    }
    return "";
}

/// Change working directory (POSIX). Returns true on success.
bool changeCwd(const std::string& dir) {
    return chdir(dir.c_str()) == 0;
}

#endif

#ifdef _WIN32
/// The environment block CreateProcessW takes: this process's variables with `env` over them.
/// Built for the one child, so commands started from several threads never see each other's.
/// An empty value removes the variable, as on this platform it always has.
std::wstring childEnvironment(const std::map<std::string, std::string>& env) {
    struct NoCase {
        bool operator()(const std::wstring& a, const std::wstring& b) const { return _wcsicmp(a.c_str(), b.c_str()) < 0; }
    };
    std::map<std::wstring, std::wstring, NoCase> vars;
    if (LPWCH block = GetEnvironmentStringsW()) {
        for (const wchar_t* p = block; *p; p += wcslen(p) + 1) {
            const std::wstring entry(p);
            // From 1: cmd.exe's per-drive folders are kept as "=C:=C:\\dir".
            const size_t eq = entry.find(L'=', 1);
            if (eq != std::wstring::npos) vars[entry.substr(0, eq)] = entry.substr(eq + 1);
        }
        FreeEnvironmentStringsW(block);
    }
    for (const auto& kv : env) {
        if (kv.second.empty()) vars.erase(widen(kv.first));
        else vars[widen(kv.first)] = widen(kv.second);
    }
    std::wstring out;
    for (const auto& kv : vars) {
        out += kv.first;
        out += L'=';
        out += kv.second;
        out.push_back(L'\0');
    }
    if (vars.empty()) out.push_back(L'\0');
    out.push_back(L'\0');
    return out;
}
#else
/// "NAME=value" for execve: this process's variables with `env` over them. Built before the
/// fork, for the one child, so commands started from several threads never see each other's.
std::vector<std::string> childEnvironment(const std::map<std::string, std::string>& env) {
    std::map<std::string, std::string> vars;
#   ifdef __APPLE__
    char** current = *_NSGetEnviron();
#   else
    char** current = environ;
#   endif
    for (; current && *current; ++current) {
        const std::string entry(*current);
        const size_t eq = entry.find('=');
        if (eq != std::string::npos && eq > 0) vars[entry.substr(0, eq)] = entry.substr(eq + 1);
    }
    for (const auto& kv : env) vars[kv.first] = kv.second;
    std::vector<std::string> out;
    out.reserve(vars.size());
    for (const auto& kv : vars) out.push_back(kv.first + "=" + kv.second);
    return out;
}
#endif

// ---------------------------------------------------------------------------
// Simple (no-timeout) execution via popen
// ---------------------------------------------------------------------------

[[maybe_unused]] ProcessResult runSimple(const std::string& command, size_t maxOutputBytes, size_t maxTailBytes) {
    ProcessResult result;

    // Build command that captures stderr to a temp file so we can read it
    // separately. stdout comes through the pipe.
    std::string stderrFile;
    std::string fullCmd;

#ifdef _WIN32
    // Use a temp file for stderr capture
    char tmpPath[MAX_PATH];
    char tmpFile[MAX_PATH];
    GetTempPathA(MAX_PATH, tmpPath);
    GetTempFileNameA(tmpPath, "gaia", 0, tmpFile);
    stderrFile = tmpFile;
    fullCmd = command + " 2>\"" + stderrFile + "\"";
#else
    // mkstemp for safe temp file creation
    char tmpTemplate[] = "/tmp/gaia_stderr_XXXXXX";
    int fd = mkstemp(tmpTemplate);
    if (fd >= 0) {
        close(fd);
        stderrFile = tmpTemplate;
    }
    // Never this process's stdin: it may be a host's control pipe.
    fullCmd = "exec </dev/null; " + command + " 2>\"" + stderrFile + "\"";
#endif

    struct PipeCloser {
        void operator()(FILE* f) const {
#ifdef _WIN32
            if (f) _pclose(f);
#else
            if (f) pclose(f);
#endif
        }
    };

    std::unique_ptr<FILE, PipeCloser> pipe(
#ifdef _WIN32
        _popen(fullCmd.c_str(), "r")
#else
        popen(fullCmd.c_str(), "r")
#endif
    );

    if (!pipe) {
        result.exitCode = -1;
        result.stderr_output = "Failed to execute command: " + command;
        // Clean up temp file
        if (!stderrFile.empty()) std::remove(stderrFile.c_str());
        return result;
    }

    // Read stdout
    Capture out(maxOutputBytes, maxTailBytes);
    readStream(pipe.get(), out);
    out.store(result.stdout_output, result.stdoutTail, result.stdoutDropped);

    // Get exit code
    int status;
#ifdef _WIN32
    status = _pclose(pipe.release());
    result.exitCode = status;
#else
    status = pclose(pipe.release());
    if (WIFEXITED(status)) {
        result.exitCode = WEXITSTATUS(status);
    } else {
        result.exitCode = -1;
    }
#endif

    // Read stderr from temp file
    if (!stderrFile.empty()) {
        FILE* errFile = std::fopen(stderrFile.c_str(), "r");
        if (errFile) {
            Capture err(maxOutputBytes, maxTailBytes);
            readStream(errFile, err);
            err.store(result.stderr_output, result.stderrTail, result.stderrDropped);
            std::fclose(errFile);
        }
        std::remove(stderrFile.c_str());
    }

    return result;
}

// ---------------------------------------------------------------------------
// Timeout execution via CreateProcess (Windows) / fork+exec (POSIX)
// ---------------------------------------------------------------------------

#ifdef _WIN32

ProcessResult runWithTimeout(const std::string& command,
                             int timeoutMs,
                             size_t maxOutputBytes,
                             size_t maxTailBytes,
                             const std::map<std::string, std::string>& env) {
    ProcessResult result;

    // Create pipes for stdout and stderr
    SECURITY_ATTRIBUTES sa;
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    sa.lpSecurityDescriptor = nullptr;

    HANDLE stdoutReadH = nullptr, stdoutWriteH = nullptr;
    HANDLE stderrReadH = nullptr, stderrWriteH = nullptr;

    if (!CreatePipe(&stdoutReadH, &stdoutWriteH, &sa, 0) ||
        !CreatePipe(&stderrReadH, &stderrWriteH, &sa, 0)) {
        result.exitCode = -1;
        result.stderr_output = "Failed to create pipes";
        return result;
    }

    // Ensure read handles are not inherited
    SetHandleInformation(stdoutReadH, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(stderrReadH, HANDLE_FLAG_INHERIT, 0);

    auto failed = [&](const std::string& what, DWORD code) {
        CloseHandle(stdoutReadH); CloseHandle(stdoutWriteH);
        CloseHandle(stderrReadH); CloseHandle(stderrWriteH);
        result.exitCode = -1;
        result.stderr_output = what + " (Windows error " + std::to_string(code) + ")";
        return result;
    };

    STARTUPINFOEXW six;
    ZeroMemory(&six, sizeof(six));
    STARTUPINFOW& si = six.StartupInfo;
    si.cb = sizeof(six);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdOutput = stdoutWriteH;
    si.hStdError = stderrWriteH;
    // Never this process's stdin: it may be a host's control pipe, and a child
    // that reads it would swallow lines meant for us.
    HANDLE nulIn = CreateFileA("NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                               OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (nulIn == INVALID_HANDLE_VALUE) {
        return failed("Failed to open NUL as the command's stdin", GetLastError());
    }
    si.hStdInput = nulIn;

    // The command gets these three handles and no others: anything else it
    // inherited (a host's pipes, sockets, another command's output) would stay
    // open for as long as any process it started lives.
    HANDLE inherited[3] = {nulIn, stdoutWriteH, stderrWriteH};
    SIZE_T attrSize = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &attrSize);
    std::vector<char> attrBuf(attrSize);
    six.lpAttributeList = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(attrBuf.data());
    if (!InitializeProcThreadAttributeList(six.lpAttributeList, 1, 0, &attrSize) ||
        !UpdateProcThreadAttribute(six.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, inherited,
                                   sizeof(inherited), nullptr, nullptr)) {
        const DWORD code = GetLastError();
        CloseHandle(nulIn);
        return failed("Failed to limit the handles the command inherits", code);
    }

    // A job holds the command and everything it starts, so a timeout ends the
    // whole tree, and so does this process dying while the command runs.
    HANDLE job = CreateJobObjectW(nullptr, nullptr);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
    ZeroMemory(&limits, sizeof(limits));
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!job || !SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        const DWORD code = GetLastError();
        if (job) CloseHandle(job);
        DeleteProcThreadAttributeList(six.lpAttributeList);
        CloseHandle(nulIn);
        return failed("Failed to create a job for the command", code);
    }

    PROCESS_INFORMATION pi;
    ZeroMemory(&pi, sizeof(pi));

    // The system's cmd.exe by full path: a bare "cmd" is looked up in the working folder first.
    wchar_t systemDir[MAX_PATH];
    const UINT systemDirLen = GetSystemDirectoryW(systemDir, MAX_PATH);
    if (systemDirLen == 0 || systemDirLen >= MAX_PATH) {
        const DWORD code = GetLastError();
        CloseHandle(job);
        DeleteProcThreadAttributeList(six.lpAttributeList);
        CloseHandle(nulIn);
        return failed("Failed to find the Windows system folder for cmd.exe", code);
    }
    const std::wstring cmdExe = std::wstring(systemDir, systemDirLen) + L"\\cmd.exe";

    // Build command line: cmd /c <command>. CreateProcessW needs a mutable buffer.
    std::wstring cmdLine = L"cmd /c " + widen(command);
    std::wstring environment = env.empty() ? std::wstring() : childEnvironment(env);

    BOOL created = CreateProcessW(
        cmdExe.c_str(),
        cmdLine.data(),
        nullptr,
        nullptr,
        TRUE,          // inherit handles: only the three listed above
        // Suspended so it joins the job before it runs. Its own hidden console:
        // a command must not draw on, read from or re-encode the user's terminal.
        CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
        env.empty() ? nullptr : environment.data(),  // nullptr: this process's own
        nullptr,       // use parent working directory
        &si,
        &pi
    );
    const DWORD createError = GetLastError();
    DeleteProcThreadAttributeList(six.lpAttributeList);

    // Close the write ends of the pipes — the child owns them now
    CloseHandle(stdoutWriteH);
    CloseHandle(stderrWriteH);
    CloseHandle(nulIn);

    if (!created) {
        CloseHandle(job);
        CloseHandle(stdoutReadH);
        CloseHandle(stderrReadH);
        result.exitCode = -1;
        result.stderr_output = "CreateProcess failed for: " + command + " (Windows error " +
                               std::to_string(createError) + ")";
        return result;
    }

    // Nested jobs work from Windows 8 on. A refusal is reported, never worked
    // around: without the job a timeout could only end the shell, not its tree.
    if (!AssignProcessToJobObject(job, pi.hProcess)) {
        const DWORD code = GetLastError();
        TerminateProcess(pi.hProcess, 1);
        CloseHandle(pi.hProcess);
        CloseHandle(pi.hThread);
        CloseHandle(job);
        CloseHandle(stdoutReadH);
        CloseHandle(stderrReadH);
        result.exitCode = -1;
        result.stderr_output = "Not run: the command could not be placed in a job, so a timeout could not stop "
                               "what it starts (AssignProcessToJobObject, Windows error " +
                               std::to_string(code) + ")";
        return result;
    }
    ResumeThread(pi.hThread);

    // Read stdout and stderr from pipes using file descriptors
    // Convert HANDLEs to FILE* for readStream()
    int stdoutFd = _open_osfhandle(reinterpret_cast<intptr_t>(stdoutReadH), _O_RDONLY | _O_BINARY);
    int stderrFd = _open_osfhandle(reinterpret_cast<intptr_t>(stderrReadH), _O_RDONLY | _O_BINARY);

    FILE* stdoutFile = nullptr;
    FILE* stderrFile = nullptr;

    if (stdoutFd >= 0) stdoutFile = _fdopen(stdoutFd, "rb");
    if (stderrFd >= 0) stderrFile = _fdopen(stderrFd, "rb");

    // Read pipes in background threads while waiting for process with timeout.
    // This avoids deadlock: reading before waiting blocks if child keeps stdout
    // open; waiting before reading loses output if pipe buffer fills.
    Capture capturedStdout(maxOutputBytes, maxTailBytes), capturedStderr(maxOutputBytes, maxTailBytes);
    std::atomic<int> readersDone{0};
    // The readers are other threads, so they are handed this thread's observer.
    const OutputObserver* observer = t_output;

    std::thread convergentStdout([&]() {
        readStream(stdoutFile, capturedStdout, observer);
        ++readersDone;
    });
    std::thread convergentStderr([&]() {
        readStream(stderrFile, capturedStderr, observer);
        ++readersDone;
    });

    // Wait for the process in short slices, so a cancel is seen while it runs.
    const bool limited = timeoutMs >= 0;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(limited ? timeoutMs : 0);
    auto lastTick = std::chrono::steady_clock::now();
    DWORD waitResult = WAIT_TIMEOUT;
    for (;;) {
        waitResult = WaitForSingleObject(pi.hProcess, 25);
        if (waitResult != WAIT_TIMEOUT) break;
        if (std::chrono::steady_clock::now() - lastTick >= kOutputTick) {
            lastTick = std::chrono::steady_clock::now();
            observe(observer, "", 0);
        }
        if (cancelRequestedHere()) {
            result.cancelled = true;
            break;
        }
        if (limited && std::chrono::steady_clock::now() >= deadline) {
            result.timedOut = true;
            break;
        }
    }

    if (waitResult == WAIT_TIMEOUT) {
        TerminateJobObject(job, 1);  // the shell and everything it started
        WaitForSingleObject(pi.hProcess, 5000);  // wait for termination
        result.exitCode = -1;
    } else {
        DWORD exitCodeDw = 0;
        GetExitCodeProcess(pi.hProcess, &exitCodeDw);
        result.exitCode = static_cast<int>(exitCodeDw);
        // The command ended on its own: what it left running in the background stays.
        limits.BasicLimitInformation.LimitFlags = 0;
        SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits));
    }
    CloseHandle(job);

    // The pipes end when the last writer closes them. A background process the
    // command left behind may still hold them, so the wait for it is bounded.
    for (int waited = 0; readersDone.load() < 2 && waited < 2000; waited += 10) Sleep(10);
    // Again until both readers are out: a cancel only ends the read in flight at that moment.
    while (readersDone.load() < 2) {
        CancelIoEx(stdoutReadH, nullptr);
        CancelIoEx(stderrReadH, nullptr);
        Sleep(10);
    }
    convergentStdout.join();
    convergentStderr.join();

    capturedStdout.store(result.stdout_output, result.stdoutTail, result.stdoutDropped);
    capturedStderr.store(result.stderr_output, result.stderrTail, result.stderrDropped);
    result.stdout_output = foldCrLf(std::move(result.stdout_output));
    result.stderr_output = foldCrLf(std::move(result.stderr_output));
    // The count of dropped bytes includes the tail, so it shrinks with it.
    const auto foldTail = [](std::string& tail, std::uint64_t& dropped) {
        const size_t before = tail.size();
        tail = foldCrLf(std::move(tail));
        dropped -= before - tail.size();
    };
    foldTail(result.stdoutTail, result.stdoutDropped);
    foldTail(result.stderrTail, result.stderrDropped);

    if (stdoutFile) std::fclose(stdoutFile);
    else CloseHandle(stdoutReadH);

    if (stderrFile) std::fclose(stderrFile);
    else CloseHandle(stderrReadH);

    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);

    return result;
}

#else  // POSIX

ProcessResult runWithTimeout(const std::string& command,
                             int timeoutMs,
                             size_t maxOutputBytes,
                             size_t maxTailBytes,
                             const std::map<std::string, std::string>& env) {
    ProcessResult result;

    // Create pipes for stdout and stderr
    int stdoutPipe[2];
    int stderrPipe[2];

    if (pipe(stdoutPipe) != 0) {
        result.exitCode = -1;
        result.stderr_output = "Failed to create pipes: " + std::string(strerror(errno));
        return result;
    }
    if (pipe(stderrPipe) != 0) {
        const std::string why = strerror(errno);
        close(stdoutPipe[0]); close(stdoutPipe[1]);
        result.exitCode = -1;
        result.stderr_output = "Failed to create pipes: " + why;
        return result;
    }
    // A command another thread starts meanwhile must not hold these open.
    for (int fd : {stdoutPipe[0], stdoutPipe[1], stderrPipe[0], stderrPipe[1]}) fcntl(fd, F_SETFD, FD_CLOEXEC);

    // Read before the fork: the child may only make async-signal-safe calls.
    long maxFd = sysconf(_SC_OPEN_MAX);
    if (maxFd < 0 || maxFd > 65536) maxFd = 65536;
    std::vector<std::string> environment;
    std::vector<char*> envp;
    if (!env.empty()) {
        environment = childEnvironment(env);
        for (auto& entry : environment) envp.push_back(entry.data());
        envp.push_back(nullptr);
    }

    pid_t pid = fork();

    if (pid < 0) {
        // Fork failed
        close(stdoutPipe[0]); close(stdoutPipe[1]);
        close(stderrPipe[0]); close(stderrPipe[1]);
        result.exitCode = -1;
        result.stderr_output = "Fork failed: " + std::string(strerror(errno));
        return result;
    }

    if (pid == 0) {
        // Child process.
        // Its own process group, so a timeout can kill the whole tree. A
        // build or test command spawns children; killing only the shell
        // leaves them running and holding the output pipes open.
        setpgid(0, 0);

        close(stdoutPipe[0]);  // close read end
        close(stderrPipe[0]);  // close read end

        dup2(stdoutPipe[1], STDOUT_FILENO);
        dup2(stderrPipe[1], STDERR_FILENO);

        close(stdoutPipe[1]);
        close(stderrPipe[1]);

        // Never this process's stdin: it may be a host's control pipe.
        const int devNull = open("/dev/null", O_RDONLY);
        if (devNull < 0) _exit(126);
        dup2(devNull, STDIN_FILENO);
        if (devNull != STDIN_FILENO) close(devNull);

        // The command gets stdin, stdout and stderr and nothing else this process has open.
        for (int fd = 3; fd < maxFd; ++fd) close(fd);

#ifdef __linux__
        // Stay as the shell's parent and adopt whatever it orphans, so a timeout can still find a
        // program the command moved into a session or group of its own.
        if (prctl(PR_SET_CHILD_SUBREAPER, 1) != 0) _exit(126);
        const pid_t shell = fork();
        if (shell < 0) _exit(126);
        if (shell == 0) {
            if (envp.empty()) {
                execl("/bin/sh", "sh", "-c", command.c_str(), static_cast<char*>(nullptr));
            } else {
                execle("/bin/sh", "sh", "-c", command.c_str(), static_cast<char*>(nullptr), envp.data());
            }
            _exit(127);
        }
        for (;;) {
            int status = 0;
            const pid_t w = waitpid(-1, &status, 0);
            if (w < 0 && errno == EINTR) continue;
            if (w < 0) _exit(126);
            if (w != shell) continue;
            if (WIFEXITED(status)) _exit(WEXITSTATUS(status));
            const int sig = WTERMSIG(status);
            const struct rlimit noCore = {0, 0};
            setrlimit(RLIMIT_CORE, &noCore);
            signal(sig, SIG_DFL);
            kill(getpid(), sig);
            _exit(128 + sig);
        }
#else
        if (envp.empty()) {
            execl("/bin/sh", "sh", "-c", command.c_str(), static_cast<char*>(nullptr));
        } else {
            execle("/bin/sh", "sh", "-c", command.c_str(), static_cast<char*>(nullptr), envp.data());
        }
        _exit(127);  // exec failed
#endif
    }

    // Parent process
    setpgid(pid, pid);  // race-free: whichever call wins, the group exists
    close(stdoutPipe[1]);  // close write end
    close(stderrPipe[1]);  // close write end

    // Set read ends to non-blocking for timeout-aware reading
    fcntl(stdoutPipe[0], F_SETFL, O_NONBLOCK);
    fcntl(stderrPipe[0], F_SETFL, O_NONBLOCK);

    // Poll for output and timeout
    auto startTime = std::chrono::steady_clock::now();
    bool processFinished = false;

    Capture stdoutBuf(maxOutputBytes, maxTailBytes);
    Capture stderrBuf(maxOutputBytes, maxTailBytes);
    std::array<char, 4096> readBuf;
    const OutputObserver* observer = t_output;
    auto lastTick = startTime;

    while (!processFinished) {
        // Check timeout
        auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - startTime).count();

        const bool cancelled = cancelRequestedHere();
        // No limit at 0 or below: a command with its own variables and no timeout runs here too.
        if (cancelled || (timeoutMs > 0 && elapsed >= timeoutMs)) {
            result.cancelled = cancelled;
            result.timedOut = !cancelled;
            result.exitCode = -1;
            killProcessTree(pid);
            waitpid(pid, nullptr, 0);
            break;
        }

        // Past the cap the pipes are still read and the bytes dropped, or the child would block on a full pipe.
        bool readAny = false;
        {
            ssize_t n = read(stdoutPipe[0], readBuf.data(), readBuf.size());
            if (n > 0) {
                readAny = true;
                observe(observer, readBuf.data(), static_cast<size_t>(n));
                stdoutBuf.add(readBuf.data(), static_cast<size_t>(n));
            }
        }
        {
            ssize_t n = read(stderrPipe[0], readBuf.data(), readBuf.size());
            if (n > 0) {
                readAny = true;
                observe(observer, readBuf.data(), static_cast<size_t>(n));
                stderrBuf.add(readBuf.data(), static_cast<size_t>(n));
            }
        }

        // Check if child has exited
        int status = 0;
        pid_t w = waitpid(pid, &status, WNOHANG);
        if (w == pid) {
            processFinished = true;
            if (WIFEXITED(status)) {
                result.exitCode = WEXITSTATUS(status);
            } else if (WIFSIGNALED(status)) {
                result.exitCode = -1;
                result.signal = WTERMSIG(status);
            }
        } else if (!readAny) {
            // Brief sleep to avoid busy-waiting
            usleep(1000);  // 1ms
        }
        if (!processFinished && std::chrono::steady_clock::now() - lastTick >= kOutputTick) {
            lastTick = std::chrono::steady_clock::now();
            observe(observer, "", 0);
        }
    }

    // The child may exit between the nonblocking reads and waitpid.
    // Observers (including the GitHub device-code prompt) need the last
    // bytes of both pipes just as much as the captured result does.
    while (true) {
        ssize_t n = read(stdoutPipe[0], readBuf.data(), readBuf.size());
        if (n <= 0) break;
        observe(observer, readBuf.data(), static_cast<size_t>(n));
        stdoutBuf.add(readBuf.data(), static_cast<size_t>(n));
    }
    while (true) {
        ssize_t n = read(stderrPipe[0], readBuf.data(), readBuf.size());
        if (n <= 0) break;
        observe(observer, readBuf.data(), static_cast<size_t>(n));
        stderrBuf.add(readBuf.data(), static_cast<size_t>(n));
    }

    close(stdoutPipe[0]);
    close(stderrPipe[0]);

    stdoutBuf.store(result.stdout_output, result.stdoutTail, result.stdoutDropped);
    stderrBuf.store(result.stderr_output, result.stderrTail, result.stderrDropped);

    return result;
}

#endif  // _WIN32

}  // anonymous namespace

CommandCancelScope::CommandCancelScope(std::function<bool()> cancelled)
    : check_(std::move(cancelled)), previous_(t_cancelled) {
    t_cancelled = &check_;
}

CommandCancelScope::~CommandCancelScope() { t_cancelled = previous_; }

CommandOutputScope::CommandOutputScope(std::function<void(const std::string&)> onOutput)
    : onOutput_(std::move(onOutput)), previous_(t_output) {
    t_output = &onOutput_;
}

CommandOutputScope::~CommandOutputScope() { t_output = previous_; }

std::vector<std::string> lastOutputLines(const std::string& text, size_t maxLines) {
    std::vector<std::string> lines;
    if (maxLines == 0) return lines;
    std::string line;
    const auto endLine = [&] {
        if (line.find_first_not_of(" \t") != std::string::npos) lines.push_back(line);
        line.clear();
    };
    for (size_t i = 0; i < text.size(); ++i) {
        const unsigned char c = static_cast<unsigned char>(text[i]);
        if (c == '\n') {
            endLine();
        } else if (c == '\r') {
            if (i + 1 < text.size() && text[i + 1] == '\n') continue;
            line.clear();  // a progress bar redrawing its line
        } else if (c == 0x1b) {
            // CSI (ESC [ ... final byte) or OSC (ESC ] ... BEL or ESC \); else ESC and one byte.
            if (i + 1 < text.size() && text[i + 1] == '[') {
                i += 2;
                while (i < text.size() && !(text[i] >= 0x40 && text[i] <= 0x7e)) ++i;
            } else if (i + 1 < text.size() && text[i + 1] == ']') {
                i += 2;
                while (i < text.size() && text[i] != '\a' && !(text[i] == 0x1b && i + 1 < text.size() && text[i + 1] == '\\')) ++i;
                if (i < text.size() && text[i] == 0x1b) ++i;
            } else {
                ++i;
            }
        } else if (c == '\t') {
            line += "    ";
        } else if (c >= 0x20 && c != 0x7f) {
            line += static_cast<char>(c);
        }
    }
    endLine();
    if (lines.size() > maxLines) lines.erase(lines.begin(), lines.end() - static_cast<std::ptrdiff_t>(maxLines));
    return lines;
}

bool CommandCancelScope::requested() { return cancelRequestedHere(); }

std::string ProcessResult::stdoutText() const { return joinCapture(stdout_output, stdoutTail, stdoutDropped); }

std::string ProcessResult::stderrText() const { return joinCapture(stderr_output, stderrTail, stderrDropped); }

// ---------------------------------------------------------------------------
// ProcessRunner public API
// ---------------------------------------------------------------------------

ProcessResult ProcessRunner::run(
        const std::string& command,
        int timeoutMs,
        const std::string& cwd,
        const std::map<std::string, std::string>& callEnv,
        size_t maxOutputBytes,
        size_t maxTailBytes) {

    // A ChildEnvScope's variables win: the call's own can't clear one.
    std::map<std::string, std::string> env = ChildEnvScope::current();
    env.insert(callEnv.begin(), callEnv.end());

    // A name holding '=' or a NUL anywhere would set some other variable in the child.
    for (const auto& kv : env) {
        if (kv.first.empty() || kv.first.find('=') != std::string::npos ||
            kv.first.find('\0') != std::string::npos || kv.second.find('\0') != std::string::npos) {
            throw std::invalid_argument("ProcessRunner::run: environment variable '" +
                                        kv.first.substr(0, kv.first.find('\0')) +
                                        "' needs a name with no '=' and no NUL byte in its name or value.");
        }
    }

    // Handle empty command
    if (command.empty()) {
        ProcessResult result;
        result.exitCode = -1;
        result.stderr_output = "Empty command";
        return result;
    }

    // Save and change working directory if requested
    std::string originalCwd;
    if (!cwd.empty()) {
        originalCwd = saveCwd();
        if (!changeCwd(cwd)) {
            ProcessResult result;
            result.exitCode = -1;
            result.stderr_output = "Failed to change to directory: " + cwd;
            return result;
        }
    }

    // Run the command. `env` goes to the child alone: this process's own variables are not touched.
    ProcessResult result;
    if (timeoutMs > 0) {
        result = runWithTimeout(command, timeoutMs, maxOutputBytes, maxTailBytes, env);
    } else {
#ifdef _WIN32
        // _popen would hand the command this process's stdin; -1 waits without a limit.
        result = runWithTimeout(command, -1, maxOutputBytes, maxTailBytes, env);
#else
        // popen can't give the child variables of its own.
        result = env.empty() ? runSimple(command, maxOutputBytes, maxTailBytes)
                             : runWithTimeout(command, 0, maxOutputBytes, maxTailBytes, env);
#endif
    }

    // Restore working directory
    if (!originalCwd.empty()) {
        changeCwd(originalCwd);
    }

    return result;
}

std::string ProcessRunner::runOrThrow(
        const std::string& command,
        int timeoutMs,
        const std::string& cwd) {
    ProcessResult result = run(command, timeoutMs, cwd);

    if (result.timedOut) {
        throw std::runtime_error(
            "Command timed out after " + std::to_string(timeoutMs) +
            "ms: " + command);
    }

    if (result.exitCode != 0) {
        std::string msg = "Command failed with exit code " +
                          std::to_string(result.exitCode) + ": " + command;
        if (!result.stderr_output.empty()) {
            msg += "\nstderr: " + result.stderr_output;
        }
        throw std::runtime_error(msg);
    }

    return result.stdout_output;
}

// ---------------------------------------------------------------------------
// ShellSession
// ---------------------------------------------------------------------------

namespace {

namespace sfs = std::filesystem;

/// Variables that every shell rewrites on its own. Replaying them would make
/// the session drift a little further from the parent on every command.
const std::set<std::string>& volatileEnvNames() {
    static const std::set<std::string> names = {
        "_", "PWD", "OLDPWD", "SHLVL", "PS1", "PS2", "RANDOM", "SECONDS",
        "LINENO", "PROMPT", "CD", "ERRORLEVEL", "CMDCMDLINE", "CMDEXTVERSION",
        "__GAIA_RC", "GAIA_SHELL_STATE",
    };
    return names;
}

bool isValidEnvName(const std::string& name) {
    if (name.empty()) return false;
    if (std::isdigit(static_cast<unsigned char>(name[0]))) return false;
    for (char c : name) {
        if (!(std::isalnum(static_cast<unsigned char>(c)) || c == '_')) {
            return false;
        }
    }
    return true;
}

/// Snapshot the calling process's environment — the baseline a session's
/// overrides are measured against.
std::map<std::string, std::string> captureProcessEnv() {
    std::map<std::string, std::string> out;
#ifdef _WIN32
    LPWCH block = GetEnvironmentStringsW();
    if (!block) return out;
    for (LPWCH entry = block; *entry != L'\0';) {
        const std::wstring wide(entry);
        entry += wide.size() + 1;
        const std::string item = narrow(wide);
        const size_t eq = item.find('=');
        if (eq == std::string::npos || eq == 0) continue;  // "=C:" style entries
        out[item.substr(0, eq)] = item.substr(eq + 1);
    }
    FreeEnvironmentStringsW(block);
#else
#   ifdef __APPLE__
    char** env = *_NSGetEnviron();
#   else
    char** env = environ;
#   endif
    for (; env && *env; ++env) {
        const std::string item(*env);
        const size_t eq = item.find('=');
        if (eq == std::string::npos || eq == 0) continue;
        out[item.substr(0, eq)] = item.substr(eq + 1);
    }
#endif
    return out;
}

/// Split one `NAME=VALUE` record. Returns false when the record has no name.
/// Names are not validated here: `ProgramFiles(x86)` is a real Windows
/// variable, and mis-parsing it would corrupt the neighbour it sorts next to.
bool splitEnvRecord(const std::string& record,
                    std::map<std::string, std::string>& out) {
    const size_t eq = record.find('=');
    if (eq == std::string::npos || eq == 0) return false;
    out[record.substr(0, eq)] = record.substr(eq + 1);
    return true;
}

/// Parse the NUL-delimited environment dump the POSIX script emits.
///
/// NUL is the one byte an environment value cannot contain, so the record
/// boundary is unambiguous. Line-delimited `env` output is not: a value
/// containing a newline followed by `SOMETHING=x` is indistinguishable from a
/// second variable, which would let a command's *data* become the session's
/// *configuration*.
std::map<std::string, std::string> parseEnvRecordsNul(const std::string& text) {
    std::map<std::string, std::string> out;
    size_t start = 0;
    while (start < text.size()) {
        const size_t end = text.find('\0', start);
        const size_t stop = (end == std::string::npos) ? text.size() : end;
        splitEnvRecord(text.substr(start, stop - start), out);
        if (end == std::string::npos) break;
        start = end + 1;
    }
    return out;
}

/// Parse cmd.exe `set` output. Windows environment values cannot contain a
/// newline, so one line is exactly one variable and an unparseable line is
/// dropped rather than glued onto its predecessor.
std::map<std::string, std::string> parseEnvLines(const std::string& text) {
    std::map<std::string, std::string> out;
    std::istringstream stream(text);
    std::string line;

    while (std::getline(stream, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        // cmd.exe lists internal "=C:" / "=ExitCode" entries; not variables.
        if (line[0] == '=') continue;
        splitEnvRecord(line, out);
    }
    return out;
}

const char* const kTempPrefix = "gaia_shell_";

void removeFile(const std::string& path) {
    std::error_code ec;
    sfs::remove(sfs::u8path(path), ec);
}

/// Create a uniquely-named temp file and write `contents` to it.
/// Exclusive creation on both platforms so a pre-planted symlink or file in a
/// shared temp directory cannot be written through.
bool writeTempFile(const std::string& extension,
                   const std::string& contents,
                   std::string& outPath) {
#ifdef _WIN32
    static std::atomic<unsigned> counter{0};

    wchar_t tmpDir[MAX_PATH + 1];
    if (GetTempPathW(MAX_PATH + 1, tmpDir) == 0) return false;

    for (int attempt = 0; attempt < 64; ++attempt) {
        std::ostringstream name;
        name << kTempPrefix << GetCurrentProcessId() << "_" << counter.fetch_add(1) << extension;
        const std::wstring candidate = std::wstring(tmpDir) + widen(name.str());

        HANDLE handle = CreateFileW(candidate.c_str(), GENERIC_WRITE, 0,
                                    nullptr, CREATE_NEW,
                                    FILE_ATTRIBUTE_NORMAL, nullptr);
        if (handle == INVALID_HANDLE_VALUE) continue;

        DWORD written = 0;
        BOOL ok = TRUE;
        if (!contents.empty()) {
            ok = WriteFile(handle, contents.data(),
                           static_cast<DWORD>(contents.size()), &written,
                           nullptr);
        }
        CloseHandle(handle);
        if (!ok) {
            DeleteFileW(candidate.c_str());
            return false;
        }
        outPath = narrow(candidate);
        return true;
    }
    return false;
#else
    (void)extension;
    std::error_code ec;
    sfs::path dir = sfs::temp_directory_path(ec);
    if (ec) dir = sfs::path("/tmp");

    // The pid is in the name so a later run can tell whose leftovers these are.
    std::string tmpl = (dir / (std::string(kTempPrefix) + std::to_string(getpid()) + "_XXXXXX")).string();
    std::vector<char> buf(tmpl.begin(), tmpl.end());
    buf.push_back('\0');

    const int fd = mkstemp(buf.data());
    if (fd < 0) return false;

    size_t offset = 0;
    while (offset < contents.size()) {
        const ssize_t n = write(fd, contents.data() + offset,
                                contents.size() - offset);
        if (n <= 0) {
            close(fd);
            std::remove(buf.data());
            return false;
        }
        offset += static_cast<size_t>(n);
    }
    close(fd);
    outPath = std::string(buf.data());
    return true;
#endif
}

/// Removes the temp files a command needed, however the call unwinds.
class TempFileSet {
public:
    void add(const std::string& path) { paths_.push_back(path); }
    ~TempFileSet() {
        for (const auto& path : paths_) removeFile(path);
    }

private:
    std::vector<std::string> paths_;
};

std::string readFileContents(const std::string& path) {
    std::ifstream file(sfs::u8path(path), std::ios::binary);
    if (!file.is_open()) return "";
    std::ostringstream buffer;
    buffer << file.rdbuf();
    return buffer.str();
}

/// Wrap a value in single quotes for POSIX sh.
std::string posixQuote(const std::string& value) {
    std::string out = "'";
    for (char c : value) {
        if (c == '\'') {
            out += "'\\''";
        } else {
            out += c;
        }
    }
    out += "'";
    return out;
}

/// Escape a value for use inside a batch file.
///
/// Only `%` needs escaping. `"` must be left alone: `set "K=V"` takes
/// everything up to the *last* quote on the line, so doubling a quote is not
/// undone — and because the session re-captures and re-emits the value, each
/// command would double it again until the line broke.
std::string batchQuote(const std::string& value) {
    std::string out;
    for (char c : value) {
        if (c == '%') {
            out += "%%";
        } else {
            out += c;
        }
    }
    return out;
}

/// Forward-slash form, which every POSIX shell — including a Git Bash or MSYS
/// shell running on Windows — accepts.
std::string genericPath(const std::string& path) {
    return sfs::u8path(path).generic_u8string();
}

const char* kEnvMarker = "---GAIA-ENV---";

#ifdef _WIN32
/// The Windows form of a session folder, or "" for a Git Bash path with none (/tmp, /home).
std::wstring nativeSessionDir(const std::string& cwd) {
    std::string native = cwd;
    if (!native.empty() && native[0] == '/') {
        if (native.size() < 3 || !std::isalpha(static_cast<unsigned char>(native[1])) || native[2] != '/') return L"";
        native = std::string(1, native[1]) + ":" + native.substr(2);
    }
    std::error_code ec;
    const sfs::path abs = sfs::absolute(sfs::u8path(native), ec);
    if (ec || abs.empty()) return L"";
    std::wstring dir = abs.lexically_normal().wstring();
    for (wchar_t& ch : dir) {
        if (ch == L'/') ch = L'\\';
    }
    if (dir.rfind(L"\\\\?\\", 0) == 0) dir = dir.substr(4);
    if (dir.rfind(L"\\\\", 0) == 0) return L"\\\\?\\UNC\\" + dir.substr(2);
    return L"\\\\?\\" + dir;
}

/// A real file named `nul` in `dir`, which only the \\?\ path form can see or remove.
std::wstring reservedNulFile(const std::wstring& dir) {
    if (dir.empty()) return L"";
    std::wstring file = dir;
    if (file.back() != L'\\') file += L'\\';
    file += L"nul";
    const DWORD attrs = GetFileAttributesW(file.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & FILE_ATTRIBUTE_DIRECTORY)) return L"";
    return file;
}
#endif

} // namespace

struct ShellSession::Impl {
    mutable std::mutex mutex;
    std::string startCwd;
    std::string cwd;
    std::string shell;
    /// True when commands run through a POSIX shell (always on POSIX; on
    /// Windows when a bash/sh was detected). False means a cmd.exe batch file.
    bool posixScript = true;
    std::map<std::string, std::string> baselineEnv;
    std::map<std::string, std::string> overrides;   ///< set or changed by the session
    std::set<std::string> unset;                    ///< removed by the session
    /// Generate the per-command script that restores state, invokes the
    /// command file, and reports the resulting cwd + environment to
    /// `stateFile`.
    ///
    /// The command lives in its own file and is sourced (`.` / `call`) rather
    /// than pasted in here. Pasting lets a command ending in a line
    /// continuation, or an unterminated heredoc, swallow the framework's own
    /// bookkeeping lines — which both corrupts the reported exit code and
    /// leaks internals into what the model reads back.
    ///
    /// stdin is `/dev/null`: an interactive command (`git commit` opening an
    /// editor, `sudo`, `npm login`) would otherwise sit until the timeout.
    std::string buildScript(const std::string& commandFile, const std::string& stateFile,
                            const std::string& baselineFile) const {
        // What a ChildEnvScope gives the shell is the scope's to set, not the session's.
        const std::map<std::string, std::string>& scoped = ChildEnvScope::current();
        std::ostringstream s;
        if (posixScript) {
            // bash lists its own exported variables; another sh needs awk, whose ENVIRON gives
            // NUL-delimited records (`env` output cannot be parsed unambiguously, see parseEnvRecordsNul).
            // The command ran in this shell, so the loop reads lines and never relies on IFS.
            // The names go through the file, not $(...): a fork takes seconds where antivirus scans each
            // process, and after the command it counts against the command's own time limit.
            s << "__gaia_names() {\n"
                 "  [ -z \"${BASH_VERSION:-}\" ] || eval 'compgen -e >| \"$1\"; __gaia_ks=(); "
                 "while IFS= read -r __gaia_k; do __gaia_ks+=(\"$__gaia_k\"); done < \"$1\"'\n"
                 "}\n"
                 "__gaia_env() {\n"
                 "  if [ -n \"${BASH_VERSION:-}\" ]; then\n"
                 "    eval 'for __gaia_k in \"${__gaia_ks[@]}\"; do printf \"%s=%s\\0\" \"$__gaia_k\" "
                 "\"${!__gaia_k}\"; done'\n"
                 "  else\n"
                 "    awk 'BEGIN { for (k in ENVIRON) printf \"%s=%s%c\", k, ENVIRON[k], 0 }'\n"
                 "  fi\n"
                 "}\n";
            // Given to the shell, so `~` is the folder judgeShellCommand checked. PWD is the shell's own spelling of it.
            if (const std::string home = shellHomeFallback(); !home.empty()) {
                s << "export HOME=" << posixQuote(home) << "; cd \"$HOME\" 2>/dev/null && HOME=$PWD && cd \"$OLDPWD\"\n";
            }
            s << "cd " << posixQuote(genericPath(cwd)) << " || exit 127\n";
            if (!baselineFile.empty()) {
                const std::string file = posixQuote(genericPath(baselineFile));
                s << "{ __gaia_names " << file << "; __gaia_env >| " << file << "; } 2>/dev/null\n";
            }
            if (const std::string python = pythonForStoreStub(); !python.empty()) {
                // The session may have turned on a virtual environment, or put a python3 of its own on PATH.
                s << "__gaia_path=$PATH\n"
                     "python3() {\n"
                     "  if [ \"$PATH\" != \"$__gaia_path\" ]; then\n"
                     "    local IFS=: __gaia_d= __gaia_p= __gaia_store=\n"
                     "    for __gaia_d in $PATH; do\n"
                     "      case \"$__gaia_d\" in */[Ww]indows[Aa]pps | */[Ww]indows[Aa]pps/) __gaia_store=1; continue ;; esac\n"
                     "      if [ -z \"$__gaia_store\" ] && [ -f \"$__gaia_d/python3\" ] && [ -x \"$__gaia_d/python3\" ]; then\n"
                     "        command python3 \"$@\"; return\n"
                     "      fi\n"
                     "      if [ -z \"$__gaia_p\" ] && [ -f \"$__gaia_d/python\" ] && [ -x \"$__gaia_d/python\" ]; then\n"
                     "        __gaia_p=$__gaia_d/python\n"
                     "      fi\n"
                     "    done\n"
                     "    unset IFS\n"
                     "    if [ -n \"$__gaia_p\" ]; then \"$__gaia_p\" \"$@\"; return; fi\n"
                     "  fi\n"
                     "  command " << python << " \"$@\"\n"
                     "}\n";
            }
            for (const auto& name : unset) {
                if (!isValidEnvName(name) || scoped.count(name)) continue;
                s << "unset " << name << "\n";
            }
            for (const auto& kv : overrides) {
                if (!isValidEnvName(kv.first) || scoped.count(kv.first)) continue;
                s << kv.first << "=" << posixQuote(kv.second) << "; export "
                  << kv.first << "\n";
            }
            s << ". " << posixQuote(genericPath(commandFile))
              << " < /dev/null\n";
            s << "__gaia_rc=$?\n";
#ifdef _WIN32
            // Git Bash names some folders its own way (%TEMP% is /tmp); -W gives the Windows path.
            const char* where = "{ pwd -W 2>/dev/null || pwd; }";
#else
            const char* where = "pwd";
#endif
            const std::string file = posixQuote(genericPath(stateFile));
            s << "__gaia_names " << file << " 2>/dev/null\n";
            s << "{ " << where << "; printf '%s\\n' " << posixQuote(kEnvMarker)
              << "; __gaia_env; } >| " << file << " 2>/dev/null\n";
            s << "exit $__gaia_rc\n";
        } else {
            s << "@echo off\r\n";
            // The lines below, and what cd and set report, are UTF-8.
            s << "chcp 65001 >nul\r\n";
            s << "cd /d \"" << batchQuote(cwd) << "\"\r\n";
            s << "if errorlevel 1 exit /b 127\r\n";
            if (!baselineFile.empty()) s << "> \"" << batchQuote(baselineFile) << "\" set\r\n";
            for (const auto& name : unset) {
                if (!isValidEnvName(name) || scoped.count(name)) continue;
                s << "set \"" << name << "=\"\r\n";
            }
            for (const auto& kv : overrides) {
                if (!isValidEnvName(kv.first) || scoped.count(kv.first)) continue;
                s << "set \"" << kv.first << "=" << batchQuote(kv.second)
                  << "\"\r\n";
            }
            // `call` doubles every ^ in a path it is given, so the command file is called as
            // .\name from the folder this script is in; its own first line (popd) steps back into
            // the session's folder before the command runs. A bare name is not enough: cmd.exe can
            // be set to leave the current folder out of its search.
            s << "pushd \"%~dp0\"\r\n";
            s << "call .\\" << sfs::u8path(commandFile).filename().u8string() << " <nul\r\n";
            s << "set __GAIA_RC=%ERRORLEVEL%\r\n";
            s << "> \"" << batchQuote(stateFile) << "\" (\r\n";
            s << "  cd\r\n";
            s << "  echo " << kEnvMarker << "\r\n";
            s << "  set\r\n";
            s << ")\r\n";
            s << "exit /b %__GAIA_RC%\r\n";
        }
        return s.str();
    }

#ifdef _WIN32
    /// `command` with its `python3` naming one that runs.
    std::string forCmd(const std::string& command) const {
        std::string path = getEnvVar("PATH");
        for (const auto& kv : overrides) {
            if (_stricmp(kv.first.c_str(), "PATH") == 0) path = kv.second;
        }
        // By full path: cmd.exe would run a python.bat in the working folder first.
        const std::string python = pythonForStoreStub(true, path);
        return python.empty() ? command : withPython3As(command, python);
    }
#endif

    /// Forget variables a batch script cannot carry: after a quote or a line
    /// break, the rest of the value in `set "K=V"` would run as a command.
    /// Returns the names dropped.
    std::string dropUnsafeBatchValues() {
        std::string dropped;
        if (posixScript) return dropped;
        for (auto it = overrides.begin(); it != overrides.end();) {
            if (it->second.find_first_of("\"\r\n") == std::string::npos) {
                ++it;
                continue;
            }
            dropped += (dropped.empty() ? "" : ", ") + it->first;
            it = overrides.erase(it);
        }
        return dropped;
    }

    /// Absorb the cwd and environment the command left behind.
    void absorbState(const std::string& stateText) {
        const size_t markerPos = stateText.find(kEnvMarker);
        if (markerPos == std::string::npos) return;

        std::string cwdLine = stateText.substr(0, markerPos);
        while (!cwdLine.empty() &&
               (cwdLine.back() == '\n' || cwdLine.back() == '\r')) {
            cwdLine.pop_back();
        }
        // The shell is the authority on where it ended up. On Windows with a
        // Git Bash shell this is an MSYS path (`/c/...`) that the Win32 API
        // does not recognise but the next script — run by the same shell —
        // does, so it is taken as reported rather than validated away.
        if (!cwdLine.empty()) cwd = cwdLine;

        size_t envStart = markerPos + std::strlen(kEnvMarker);
        while (envStart < stateText.size() &&
               (stateText[envStart] == '\n' || stateText[envStart] == '\r')) {
            ++envStart;
        }
        const std::string envText = stateText.substr(envStart);
        const auto captured = posixScript ? parseEnvRecordsNul(envText)
                                          : parseEnvLines(envText);
        if (captured.empty()) return;

        const std::map<std::string, std::string>& scoped = ChildEnvScope::current();
        overrides.clear();
        unset.clear();
        for (const auto& kv : captured) {
            if (volatileEnvNames().count(kv.first) || scoped.count(kv.first)) continue;
            auto base = baselineEnv.find(kv.first);
            if (base == baselineEnv.end() || base->second != kv.second) {
                overrides[kv.first] = kv.second;
            }
        }
        for (const auto& kv : baselineEnv) {
            if (volatileEnvNames().count(kv.first) || scoped.count(kv.first)) continue;
            if (captured.find(kv.first) == captured.end()) {
                unset.insert(kv.first);
            }
        }
    }
};

ShellSession::ShellSession(const std::string& startCwd, const std::string& shell)
    : impl_(new Impl()) {
    std::error_code ec;
    static std::once_flag swept;
    std::call_once(swept, [] { removeStaleTempFiles(); });
    sfs::path start = startCwd.empty() ? sfs::current_path(ec)
                                       : sfs::u8path(startCwd);
    if (!startCwd.empty()) {
        sfs::path resolved = sfs::weakly_canonical(start, ec);
        if (!ec) start = resolved;
    }
    if (start.empty()) start = sfs::path(".");
    impl_->cwd = start.u8string();
    impl_->startCwd = impl_->cwd;
    impl_->baselineEnv = captureProcessEnv();

#ifdef _WIN32
    // A POSIX shell is used when one was named (gaiacpp detects Git
    // Bash / MSYS / WSL); otherwise commands run as a cmd.exe batch script.
    impl_->shell = shell;
    impl_->posixScript = !shell.empty();
#else
    impl_->shell = shell.empty() ? std::string("/bin/sh") : shell;
    impl_->posixScript = true;
#endif
}

ShellSession::~ShellSession() = default;
ShellSession::ShellSession(ShellSession&&) noexcept = default;
ShellSession& ShellSession::operator=(ShellSession&&) noexcept = default;

ShellSession& ShellSession::shared() {
    static ShellSession session;
    return session;
}

namespace {

/// Run `command` as one session script. `stateOut` receives what the script
/// reported about the folder and environment it ended in.
ProcessResult runSessionScript(
    const std::function<std::string(const std::string&, const std::string&, const std::string&)>& buildScript,
    bool posixScript, const std::string& shell, const std::string& command, int timeoutMs, size_t maxOutputBytes,
    size_t maxTailBytes, std::string& stateOut, std::string* baselineOut) {
    ProcessResult result;
    // Removed however this function exits, including on a throw.
    TempFileSet temps;

    const char* scriptExt = posixScript ? ".sh" : ".cmd";
    const std::string tempError =
        "ShellSession: could not create a temporary file in the system temp "
        "directory. Check that it exists and is writable.";

    std::string stateFile;
    if (!writeTempFile(".state", "", stateFile)) {
        result.exitCode = -1;
        result.stderr_output = tempError;
        return result;
    }
    temps.add(stateFile);

    // The command gets its own file so it cannot splice into the script's
    // bookkeeping; on Windows it must be a .cmd for `call` to accept it.
    std::string commandFile;
    // Under cmd.exe the script calls this file from the temp folder: see buildScript.
    if (!writeTempFile(scriptExt, (posixScript ? std::string() : std::string("@popd\r\n")) + command + "\n",
                       commandFile)) {
        result.exitCode = -1;
        result.stderr_output = tempError;
        return result;
    }
    temps.add(commandFile);

    // The environment the shell starts with, before the session's own changes are applied.
    std::string baselineFile;
    if (baselineOut) {
        if (!writeTempFile(".state", "", baselineFile)) {
            result.exitCode = -1;
            result.stderr_output = tempError;
            return result;
        }
        temps.add(baselineFile);
    }

    std::string scriptFile;
    if (!writeTempFile(scriptExt, buildScript(commandFile, stateFile, baselineFile), scriptFile)) {
        result.exitCode = -1;
        result.stderr_output = tempError;
        return result;
    }
    temps.add(scriptFile);

#ifdef _WIN32
    // The line goes through cmd /c, which drops the first and last quote of a line holding & or ^
    // and then splits it there. An outer pair of quotes is the pair it drops, and the path stays whole.
    const std::string invocation =
        "\"" + (posixScript ? shell + " \"" + genericPath(scriptFile) + "\"" : "\"" + scriptFile + "\"") + "\"";
#else
    const std::string invocation = shell + " " + posixQuote(genericPath(scriptFile));
#endif

    // No cwd/env arguments: the script applies both inside the child, so the
    // calling process is never mutated and concurrent sessions cannot collide.
    result = ProcessRunner::run(invocation, timeoutMs, "", {}, maxOutputBytes, maxTailBytes);
    stateOut = readFileContents(stateFile);
    if (baselineOut) *baselineOut = readFileContents(baselineFile);
    return result;
}

}  // namespace

ProcessResult ShellSession::run(const std::string& command,
                                int timeoutMs,
                                size_t maxOutputBytes,
                                size_t maxTailBytes) {
    ProcessResult result;

    if (command.empty()) {
        result.exitCode = -1;
        result.stderr_output = "Empty command";
        return result;
    }

    std::lock_guard<std::mutex> lock(impl_->mutex);
    std::string droppedVars = impl_->dropUnsafeBatchValues();
    const auto build = [this](const std::string& commandFile, const std::string& stateFile,
                              const std::string& baselineFile) {
        return impl_->buildScript(commandFile, stateFile, baselineFile);
    };

    // The folder the session stands in can be deleted under it; every later command would fail before it starts.
    std::string movedNote;
    {
        std::error_code goneEc;
        std::string native = impl_->cwd;
        bool checkable = true;
#ifdef _WIN32
        // Git Bash reports /c/Users/...; other /paths (its /tmp, /home) have no Windows form to test.
        if (!native.empty() && native[0] == '/') {
            checkable = native.size() >= 3 && std::isalpha(static_cast<unsigned char>(native[1])) && native[2] == '/';
            if (checkable) native = std::string(1, native[1]) + ":" + native.substr(2);
        }
#endif
        if (checkable && impl_->cwd != impl_->startCwd && !sfs::is_directory(sfs::u8path(native), goneEc)) {
            movedNote = "ShellSession: the folder this session was in (" + impl_->cwd +
                        ") no longer exists, so this command ran from " + impl_->startCwd + ".";
            impl_->cwd = impl_->startCwd;
        }
    }

    // The first command also reports the shell's own environment, read before the session's changes go on.
    std::string state;
    std::string baseline;
    std::string script = command;
#ifdef _WIN32
    // To bash `2>nul` names a file, and Windows won't let anyone delete one called nul.
    const std::wstring dirBefore = impl_->posixScript ? nativeSessionDir(impl_->cwd) : std::wstring();
    const bool nulBefore = !reservedNulFile(dirBefore).empty();
    script = impl_->posixScript ? rewriteCmdNullRedirects(command) : impl_->forCmd(command);
#endif
    result = runSessionScript(build, impl_->posixScript, impl_->shell, script, timeoutMs, maxOutputBytes,
                              maxTailBytes, state, &baseline);
    // Each command starts a new shell. Compare its final environment with its
    // own startup values, including Git Bash's rewrites of PATH and TMPDIR.
    if (!baseline.empty()) {
        auto own = impl_->posixScript ? parseEnvRecordsNul(baseline) : parseEnvLines(baseline);
        for (const auto& kv : ChildEnvScope::current()) own.erase(kv.first);
        if (!own.empty()) {
            impl_->baselineEnv = std::move(own);
        }
    }
    impl_->absorbState(state);

#ifdef _WIN32
    if (impl_->posixScript) {
        const std::wstring dirAfter = nativeSessionDir(impl_->cwd);
        for (const std::wstring& dir : {dirBefore, dirAfter}) {
            if (dir == dirBefore && nulBefore) continue;
            const std::wstring stray = reservedNulFile(dir);
            if (stray.empty() || DeleteFileW(stray.c_str())) continue;
            const DWORD err = GetLastError();
            result.stderr_output += std::string(result.stderr_output.empty() ? "" : "\n") +
                                    "ShellSession: the command left a file named nul that could not be removed "
                                    "(error " + std::to_string(err) + "). Delete it with: del \"" +
                                    sfs::path(stray).u8string() + "\"";
        }
    }
#endif

    if (!movedNote.empty()) {
        result.stderr_output += std::string(result.stderr_output.empty() ? "" : "\n") + movedNote;
    }

    const std::string droppedAfter = impl_->dropUnsafeBatchValues();
    if (!droppedAfter.empty()) droppedVars += (droppedVars.empty() ? "" : ", ") + droppedAfter;
    if (!droppedVars.empty()) {
        result.stderr_output += std::string(result.stderr_output.empty() ? "" : "\n") +
                                "ShellSession: not kept for later commands: " + droppedVars +
                                ". A value holding a double quote or a line break cannot be passed to a "
                                "cmd.exe script; set it inside the command that needs it.";
    }

    return result;
}

size_t ShellSession::removeStaleTempFiles() {
    std::error_code ec;
    const sfs::path dir = sfs::temp_directory_path(ec);
    if (ec) return 0;
    size_t removed = 0;
    for (auto it = sfs::directory_iterator(dir, sfs::directory_options::skip_permission_denied, ec);
         !ec && it != sfs::directory_iterator(); it.increment(ec)) {
        // Only this class's own names: gaia_shell_<pid>_<suffix>[.ext].
        const std::string name = it->path().filename().u8string();
        const size_t prefix = std::strlen(kTempPrefix);
        if (name.compare(0, prefix, kTempPrefix) != 0) continue;
        const size_t pidEnd = name.find('_', prefix);
        if (pidEnd == std::string::npos || pidEnd == prefix || pidEnd - prefix > 10) continue;
        const std::string digits = name.substr(prefix, pidEnd - prefix);
        if (!std::all_of(digits.begin(), digits.end(), [](unsigned char c) { return std::isdigit(c) != 0; })) continue;
        const std::string rest = name.substr(pidEnd + 1);
        const size_t dot = rest.find('.');
        const std::string suffix = rest.substr(0, dot);
        const std::string ext = dot == std::string::npos ? "" : rest.substr(dot);
        if (suffix.empty() ||
            !std::all_of(suffix.begin(), suffix.end(), [](unsigned char c) { return std::isalnum(c) != 0; })) {
            continue;
        }
        if (!ext.empty() && ext != ".state" && ext != ".sh" && ext != ".cmd") continue;

        const unsigned long long pid = std::stoull(digits);
        if (pid == 0 || pid > 0x7fffffffULL) continue;  // not a process id
        bool alive = true;
#ifdef _WIN32
        if (pid == GetCurrentProcessId()) continue;
        HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
        if (!process) {
            // Access denied means it exists and belongs to someone else.
            alive = GetLastError() != ERROR_INVALID_PARAMETER;
        } else {
            DWORD code = 0;
            alive = !GetExitCodeProcess(process, &code) || code == STILL_ACTIVE;
            CloseHandle(process);
        }
#else
        if (pid == static_cast<unsigned long long>(getpid())) continue;
        alive = !(kill(static_cast<pid_t>(pid), 0) != 0 && errno == ESRCH);
#endif
        if (alive) continue;
        std::error_code removeEc;
        if (sfs::remove(it->path(), removeEc) && !removeEc) ++removed;
    }
    return removed;
}

std::string ShellSession::cwd() const {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    return impl_->cwd;
}

std::string ShellSession::startCwd() const {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    return impl_->startCwd;
}

bool ShellSession::setCwd(const std::string& dir) {
    std::error_code ec;
    sfs::path resolved = sfs::weakly_canonical(sfs::u8path(dir), ec);
    if (ec) resolved = sfs::u8path(dir);
    if (!sfs::is_directory(resolved, ec)) return false;

    std::lock_guard<std::mutex> lock(impl_->mutex);
    impl_->cwd = resolved.u8string();
    return true;
}

std::map<std::string, std::string> ShellSession::environment() const {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    return impl_->overrides;
}

void ShellSession::setEnv(const std::string& name, const std::string& value) {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    impl_->overrides[name] = value;
    impl_->unset.erase(name);
}

void ShellSession::reset() {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    impl_->cwd = impl_->startCwd;
    impl_->overrides.clear();
    impl_->unset.clear();
}

#ifdef _WIN32
std::string shellHomeFallback() {
    if (!getEnvVar("HOME").empty()) return "";
    const std::string drive = getEnvVar("HOMEDRIVE");
    const std::string path = getEnvVar("HOMEPATH");
    for (const std::string& home : {drive.empty() || path.empty() ? std::string() : drive + path,
                                    getEnvVar("USERPROFILE")}) {
        std::error_code ec;
        const sfs::path folder = sfs::u8path(home);
        if (!home.empty() && folder.is_absolute() && sfs::is_directory(folder, ec)) return folder.generic_u8string();
    }
    return "";
}

std::string findProgramOnPath(const std::string& program) {
    const std::vector<std::string> all = findProgramsOnPath(program);
    return all.empty() ? std::string() : all.front();
}

namespace {
std::vector<std::string> findProgramsIn(const std::string& program, const std::wstring& path) {
    std::vector<std::string> found;
    if (path.empty() || program.empty() || program.find_first_of("\\/:\"") != std::string::npos) return found;
    std::vector<std::wstring> names;
    if (program.find('.') != std::string::npos) {
        names.push_back(widen(program));
    } else {
        for (const wchar_t* ext : {L".com", L".exe", L".bat", L".cmd"}) names.push_back(widen(program) + ext);
    }
    size_t start = 0;
    while (start <= path.size()) {
        size_t end = path.find(L';', start);
        if (end == std::wstring::npos) end = path.size();
        std::wstring dir = path.substr(start, end - start);
        start = end + 1;
        if (dir.size() >= 2 && dir.front() == L'"' && dir.back() == L'"') dir = dir.substr(1, dir.size() - 2);
        const std::filesystem::path folder(dir);
        if (dir.empty() || !folder.is_absolute()) continue;  // "." or a relative entry means the working folder
        for (const auto& name : names) {
            // Attributes, not is_regular_file: app execution aliases (WindowsApps\python.exe) are reparse points.
            const std::filesystem::path candidate = folder / name;
            const DWORD attrs = GetFileAttributesW(candidate.c_str());
            if (attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY)) {
                found.push_back(candidate.u8string());
                break;
            }
        }
    }
    return found;
}
}  // namespace

std::vector<std::string> findProgramsOnPath(const std::string& program) {
    const DWORD size = GetEnvironmentVariableW(L"PATH", nullptr, 0);
    if (size == 0) return {};
    std::wstring path(size, L'\0');
    path.resize(GetEnvironmentVariableW(L"PATH", path.data(), size));
    return findProgramsIn(program, path);
}

namespace {
// Whether `path` is the Windows shortcut that only opens the Store; a Python installed from the Store
// has a shortcut of the same kind that names the real program.
bool opensTheStore(const std::string& path) {
    HANDLE file = CreateFileW(widen(path).c_str(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                              OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    std::vector<char> data(MAXIMUM_REPARSE_DATA_BUFFER_SIZE);
    DWORD got = 0;
    const BOOL read = DeviceIoControl(file, FSCTL_GET_REPARSE_POINT, nullptr, 0, data.data(),
                                      static_cast<DWORD>(data.size()), &got, nullptr);
    CloseHandle(file);
    if (!read) return false;
    const std::wstring name = L"AppInstallerPythonRedirector.exe";
    const char* wanted = reinterpret_cast<const char*>(name.data());
    const auto end = data.begin() + got;
    return std::search(data.begin(), end, wanted, wanted + name.size() * sizeof(wchar_t)) != end;
}
}  // namespace

std::string pythonForStoreStub(bool fullPath, const std::string& path) {
    const std::wstring folders = widen(path.empty() ? getEnvVar("PATH") : path);
    const auto first = [&folders](const char* program) {
        const auto all = findProgramsIn(program, folders);
        return all.empty() ? std::string() : all.front();
    };
    const auto quoted = [](std::string program) {
        for (size_t at = 0; (at = program.find('%', at)) != std::string::npos; at += 2) program.insert(at, "%");
        return "\"" + program + "\"";
    };
    const std::string python3 = first("python3");
    if (python3.empty() || !opensTheStore(python3)) return "";
    // By name, so a virtual environment the session turned on is the one that runs.
    const std::string python = first("python");
    if (!python.empty() && !opensTheStore(python)) {
        if (!fullPath) return "python";
        // A batch file in Python's place (pyenv has one) would end the line it is on.
        const std::string ext = detail::lowerAscii(python.substr(python.size() - 4));
        return ext == ".exe" || ext == ".com" ? quoted(python) : "";
    }
    const std::string launcher = first("py");
    if (launcher.empty()) return "";
    return (fullPath ? quoted(launcher) : "py") + " -3";
}

std::string systemProgramPath(const std::string& relative) {
    wchar_t systemDir[MAX_PATH];
    const UINT len = GetSystemDirectoryW(systemDir, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) {
        throw std::runtime_error("Windows didn't report its system folder (error " +
                                 std::to_string(GetLastError()) + "), so " + relative + " can't be started.");
    }
    return (std::filesystem::path(std::wstring(systemDir, len)) / widen(relative)).u8string();
}
#else
std::string shellHomeFallback() { return ""; }
std::string pythonForStoreStub(bool, const std::string&) { return ""; }
std::string findProgramOnPath(const std::string&) { return ""; }
std::vector<std::string> findProgramsOnPath(const std::string&) { return {}; }
std::string systemProgramPath(const std::string&) { return ""; }
#endif

bool isAppleToolStub(const std::string& path, bool developerToolsPresent) {
    static const std::set<std::string> stubs = {"git",   "python3", "pip3", "make",    "cc",    "c++",    "gcc",
                                                "g++",   "clang",   "clang++", "swift", "swiftc", "lldb"};
    const std::string prefix = "/usr/bin/";
    return !developerToolsPresent && path.size() > prefix.size() && path.compare(0, prefix.size(), prefix) == 0 &&
           stubs.count(path.substr(prefix.size())) > 0;
}

bool appleToolStub(const std::string& path) {
#ifdef __APPLE__
    // Only a yes is kept, so tools installed while GAIA runs are seen.
    static std::atomic<bool> present{false};
    if (isAppleToolStub(path, false) && !present) {
        try {
            // xcode-select -p only prints the tools' folder; it never opens the dialog.
            present = ProcessRunner::run("/usr/bin/xcode-select -p", 10000).exitCode == 0;
        } catch (const std::exception&) {
        }
    }
    return isAppleToolStub(path, present);
#else
    (void)path;
    return false;
#endif
}

} // namespace gaia

namespace gaia {

MachineLock::MachineLock(const std::string& name) {
    for (char c : name) {
        if (!std::isalnum(static_cast<unsigned char>(c)) && c != '-' && c != '_') {
            throw std::invalid_argument("MachineLock name must use letters, digits, - and _: " + name);
        }
    }
#ifdef _WIN32
    const std::string full = "Local\\gaia-" + name;
    HANDLE h = CreateMutexA(nullptr, FALSE, full.c_str());
    if (!h) {
        throw std::runtime_error("Could not create the machine lock " + full + " (error " +
                                 std::to_string(GetLastError()) + ")");
    }
    handle_ = h;
#else
    // Shared temp, not a per-user folder: another user's agent must wait on the same NPU.
    const std::string path = (std::filesystem::temp_directory_path() / ("gaia-" + name + ".lock")).string();
    const std::string fix = " Remove " + path + " (it holds no data) and try again.";
    int fd = -1;
    for (int attempt = 0; fd < 0 && attempt < 5; ++attempt) {
        fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0666);
        if (fd >= 0) {
            // Ours: open it to every user, or a second user's agent could not lock it.
            if (::fchmod(fd, 0666) != 0) {
                const std::string why = std::strerror(errno);
                ::close(fd);
                throw std::runtime_error("Could not share the machine lock file " + path + ": " + why);
            }
            break;
        }
        if (errno != EEXIST) {
            throw std::runtime_error("Could not create the machine lock file " + path + ": " +
                                     std::strerror(errno));
        }
        fd = ::open(path.c_str(), O_RDWR | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0 && errno == ENOENT) continue;  // removed between the two opens
        if (fd < 0) {
            const bool link = errno == ELOOP || errno == EMLINK;
            throw std::runtime_error(std::string("Could not open the machine lock file ") + path + ": " +
                                     (link ? "it is a link, and a lock is never opened through one."
                                           : std::strerror(errno)) + fix);
        }
        struct stat st {};
        if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_nlink != 1) {
            ::close(fd);
            throw std::runtime_error("The machine lock file " + path +
                                     " is not a plain file with a single name, so it was not used." + fix);
        }
    }
    if (fd < 0) {
        throw std::runtime_error("The machine lock file " + path + " kept disappearing while it was opened." + fix);
    }
    handle_ = reinterpret_cast<void*>(static_cast<intptr_t>(fd) + 1);
#endif
}

bool MachineLock::acquire(int timeoutMs) {
    if (held_) return true;
#ifdef _WIN32
    const DWORD r = WaitForSingleObject(static_cast<HANDLE>(handle_), static_cast<DWORD>(std::max(0, timeoutMs)));
    held_ = r == WAIT_OBJECT_0 || r == WAIT_ABANDONED;  // abandoned: the last holder died
#else
    const int fd = static_cast<int>(reinterpret_cast<intptr_t>(handle_) - 1);
    const auto until = std::chrono::steady_clock::now() + std::chrono::milliseconds(std::max(0, timeoutMs));
    for (;;) {
        // flock, not fcntl: it also keeps out another agent in this same process.
        if (::flock(fd, LOCK_EX | LOCK_NB) == 0) {
            held_ = true;
            break;
        }
        if (std::chrono::steady_clock::now() >= until) break;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
#endif
    return held_;
}

MachineLock::~MachineLock() {
#ifdef _WIN32
    if (held_) ReleaseMutex(static_cast<HANDLE>(handle_));
    if (handle_) CloseHandle(static_cast<HANDLE>(handle_));
#else
    // Closing the descriptor drops the lock.
    if (handle_) ::close(static_cast<int>(reinterpret_cast<intptr_t>(handle_) - 1));
#endif
}

} // namespace gaia

#ifndef _WIN32
namespace gaia {

namespace {

struct ProcStat {
    pid_t pid = 0;
    pid_t ppid = 0;
    unsigned long long startTime = 0;
};

bool readProcStat(pid_t pid, ProcStat& out) {
    std::ifstream in("/proc/" + std::to_string(pid) + "/stat");
    std::string line;
    if (!std::getline(in, line)) return false;
    const size_t close = line.rfind(')');
    if (close == std::string::npos) return false;
    std::istringstream rest(line.substr(close + 1));
    std::string field;
    long ppid = 0;
    rest >> field >> ppid;  // state, ppid
    for (int i = 0; i < 17 && (rest >> field); ++i) {}
    unsigned long long start = 0;
    if (!(rest >> start)) return false;
    out = {pid, static_cast<pid_t>(ppid), start};
    return true;
}

}  // namespace

std::vector<ProcessId> processDescendants(pid_t root) {
    std::vector<ProcStat> all;
    if (DIR* dir = ::opendir("/proc")) {
        while (const dirent* entry = ::readdir(dir)) {
            char* end = nullptr;
            const long pid = std::strtol(entry->d_name, &end, 10);
            ProcStat ps;
            if (pid > 0 && end && *end == '\0' && readProcStat(static_cast<pid_t>(pid), ps)) all.push_back(ps);
        }
        ::closedir(dir);
    }
    std::vector<ProcessId> found;
    std::vector<pid_t> frontier{root};
    while (!frontier.empty()) {
        const pid_t parent = frontier.back();
        frontier.pop_back();
        for (const auto& ps : all) {
            if (ps.ppid != parent || ps.pid == root) continue;
            if (std::any_of(found.begin(), found.end(), [&](const ProcessId& p) { return p.pid == ps.pid; })) continue;
            found.push_back({ps.pid, ps.startTime});
            frontier.push_back(ps.pid);
        }
    }
    return found;
}

void killProcesses(const std::vector<ProcessId>& processes) {
    for (const auto& p : processes) {
        ProcStat now;
        if (readProcStat(p.pid, now) && now.startTime == p.startTime) ::kill(p.pid, SIGKILL);
    }
}

void killProcessTree(pid_t root) {
    // Stopped processes cannot fork, so repeat until a pass finds nothing new.
    std::vector<ProcessId> seen;
    for (int pass = 0; pass < 100; ++pass) {
        bool grew = false;
        for (const auto& p : processDescendants(root)) {
            if (std::any_of(seen.begin(), seen.end(), [&](const ProcessId& s) { return s.pid == p.pid; })) continue;
            ::kill(p.pid, SIGSTOP);
            seen.push_back(p);
            grew = true;
        }
        if (!grew) break;
    }
    killProcesses(seen);
    ::kill(-root, SIGKILL);  // the whole group; all there is where /proc is missing
    ::kill(root, SIGKILL);
}

bool writeAllNoSigpipe(int fd, const char* data, size_t size) {
#ifdef F_SETNOSIGPIPE
    // macOS has no sigtimedwait, but can turn the signal off per descriptor.
    if (::fcntl(fd, F_SETNOSIGPIPE, 1) != 0) return false;
    while (size > 0) {
        const ssize_t n = ::write(fd, data, size);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        data += n;
        size -= static_cast<size_t>(n);
    }
    return true;
#else
    // SIGPIPE from write() goes to the writing thread: block it here, then take back the one we raised.
    sigset_t pipeOnly;
    sigemptyset(&pipeOnly);
    sigaddset(&pipeOnly, SIGPIPE);
    sigset_t oldMask;
    if (::pthread_sigmask(SIG_BLOCK, &pipeOnly, &oldMask) != 0) return false;
    sigset_t pendingBefore;
    sigemptyset(&pendingBefore);
    ::sigpending(&pendingBefore);
    const bool wasPending = sigismember(&pendingBefore, SIGPIPE) == 1;
    int err = 0;
    while (size > 0) {
        const ssize_t n = ::write(fd, data, size);
        if (n < 0) {
            if (errno == EINTR) continue;
            err = errno;
            break;
        }
        data += n;
        size -= static_cast<size_t>(n);
    }
    if (err == EPIPE && !wasPending) {
        const timespec now{0, 0};
        while (::sigtimedwait(&pipeOnly, nullptr, &now) < 0 && errno == EINTR) {}
    }
    ::pthread_sigmask(SIG_SETMASK, &oldMask, nullptr);
    errno = err;
    return err == 0;
#endif
}

}  // namespace gaia
#endif
