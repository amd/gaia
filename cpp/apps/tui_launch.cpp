// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "tui_launch.h"

#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <sstream>
#include <stdexcept>

#include <gaia/security.h>
#include <gaia/types.h>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <io.h>
#include <process.h>
#else
#include <sys/wait.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#endif

namespace fs = std::filesystem;

namespace gaia {

std::string ownProgramPath() {
#ifdef _WIN32
    std::wstring buf(32768, L'\0');
    const DWORD n = GetModuleFileNameW(nullptr, buf.data(), static_cast<DWORD>(buf.size()));
    if (n == 0 || n >= buf.size()) return "";
    buf.resize(n);
    return fs::path(buf).u8string();
#elif defined(__APPLE__)
    uint32_t size = 0;
    _NSGetExecutablePath(nullptr, &size);
    std::string buf(size, '\0');
    if (_NSGetExecutablePath(buf.data(), &size) != 0) return "";
    std::error_code ec;
    const fs::path real = fs::canonical(fs::path(buf.c_str()), ec);
    return ec ? std::string(buf.c_str()) : real.u8string();
#else
    std::error_code ec;
    const fs::path real = fs::read_symlink("/proc/self/exe", ec);
    return ec ? std::string() : real.u8string();
#endif
}

bool terminalAttached() {
#ifdef _WIN32
    return _isatty(_fileno(stdin)) != 0 && _isatty(_fileno(stdout)) != 0;
#else
    return isatty(STDIN_FILENO) != 0 && isatty(STDOUT_FILENO) != 0;
#endif
}

std::vector<std::string> terminalUiNames() {
#ifdef _WIN32
    return {"gaia-cli.exe", "gaia-tui.exe"};
#else
    return {"gaia-cli", "gaia-tui"};
#endif
}

namespace {

bool runnableFile(const fs::path& p) {
    std::error_code ec;
    if (!fs::is_regular_file(p, ec) || ec) return false;
#ifdef _WIN32
    return true;
#else
    return access(p.c_str(), X_OK) == 0;
#endif
}

std::string firstIn(const std::string& dir) {
    if (dir.empty()) return "";
    for (const auto& name : terminalUiNames()) {
        const fs::path candidate = fs::u8path(dir) / name;
        if (runnableFile(candidate)) return candidate.u8string();
    }
    return "";
}

}  // namespace

std::string findTerminalUi(const std::string& besideDir, const std::string& gaiaBinDir, const std::string& pathVar) {
    for (const std::string& dir : {besideDir, gaiaBinDir}) {
        const std::string found = firstIn(dir);
        if (!found.empty()) return found;
    }
#ifdef _WIN32
    const char sep = ';';
#else
    const char sep = ':';
#endif
    std::istringstream folders(pathVar);
    for (std::string dir; std::getline(folders, dir, sep);) {
        // A relative PATH entry would run whatever the current folder holds.
        if (dir.empty() || !fs::u8path(dir).is_absolute()) continue;
        const std::string found = firstIn(dir);
        if (!found.empty()) return found;
    }
    return "";
}

TerminalUiPlaces terminalUiPlaces() {
    TerminalUiPlaces places;
    const std::string self = ownProgramPath();
    if (!self.empty()) places.besideDir = fs::u8path(self).parent_path().u8string();
    const std::string home = gaiaHome();
    if (!home.empty()) places.gaiaBinDir = (fs::u8path(home) / "bin").u8string();
#ifdef _WIN32
    if (const wchar_t* path = _wgetenv(L"PATH")) places.pathVar = fs::path(path).u8string();
#else
    places.pathVar = getEnvVar("PATH");
#endif
    return places;
}

int runTerminalUi(const std::string& tui, const std::string& agentProgram, const std::string& model) {
#ifdef _WIN32
    if (!model.empty()) _putenv_s("GAIA_MODEL_ID", model.c_str());
    const std::wstring program = fs::u8path(tui).wstring();
    // Each argument quoted: a path with a space must stay one argument.
    const std::wstring quotedProgram = L"\"" + program + L"\"";
    const std::wstring quotedAgent = L"\"" + fs::u8path(agentProgram).wstring() + L"\"";
    const wchar_t* argv[] = {quotedProgram.c_str(), L"--agent-program", quotedAgent.c_str(), nullptr};
    const intptr_t code = _wspawnv(_P_WAIT, program.c_str(), argv);
    if (code == -1) throw std::runtime_error("Could not start " + tui + ": " + std::strerror(errno));
    return static_cast<int>(code);
#else
    if (!model.empty()) setenv("GAIA_MODEL_ID", model.c_str(), 1);
    std::vector<std::string> args = {tui, "--agent-program", agentProgram};
    std::vector<char*> argv;
    for (auto& a : args) argv.push_back(a.data());
    argv.push_back(nullptr);
    execv(tui.c_str(), argv.data());
    throw std::runtime_error("Could not start " + tui + ": " + std::strerror(errno));
#endif
}

}  // namespace gaia
