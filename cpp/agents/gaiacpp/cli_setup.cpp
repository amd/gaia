// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "cli_setup.h"
#include "text_util.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <fstream>
#include <mutex>
#include <random>
#include <thread>
#include <cstdlib>
#include <filesystem>
#include <regex>
#include <sstream>
#include <stdexcept>

#include <gaia/file_snapshots.h>
#include <gaia/json_utils.h>
#include <gaia/security.h>

#ifdef _WIN32
#include <windows.h>

#include "win_utf8.h"
#endif

namespace gaia {

namespace {

constexpr int kDetectTimeoutMs = 30000;
// Package managers are slow, and a first winget run refreshes its source index before it does anything.
constexpr int kInstallTimeoutMs = 600000;
// What host.run keeps of each stream: its start, and its end, where an installer says why it failed.
constexpr size_t kCapturedBytes = 65536;
constexpr size_t kCapturedTailBytes = 8192;

const std::vector<CliPolicy>& policies() {
    static const std::vector<CliPolicy> table = {[] {
        CliPolicy gh;
        gh.binary = "gh";
        gh.summary = "GitHub CLI \xE2\x80\x94 reads issues, pull requests, releases, and runs; comments, pull requests, "
                     "and labels only with your per-command approval.";
        gh.installHint = "Install the GitHub CLI from https://cli.github.com (winget install GitHub.cli / brew install "
                         "gh / apt install gh), then authenticate with 'gh auth login'. Verify with 'gh auth status'.";
        gh.installDocsUrl = "https://cli.github.com";
        // Non-interactive flags are required: the child has no terminal, so winget's prompts would block forever.
        gh.installCommands = {{"win32",
                               {"winget", "install", "--id", "GitHub.cli", "--exact", "--source", "winget",
                                "--accept-package-agreements", "--accept-source-agreements"}},
                              {"darwin", {"brew", "install", "gh"}}};
        // Linux is deliberately absent: gh is not in the default Debian or Fedora repositories, and the real path
        // adds a root-level apt/dnf repository, which is the user's call.
        gh.authStatusArgv = {"auth", "status", "--json", "hosts"};
        gh.authLoginArgv = {"auth", "login", "--web", "--hostname", "github.com", "--git-protocol", "https",
                            "--scopes", "repo,read:org"};
        gh.requiredScopes = {"repo", "read:org"};
        return gh;
    }()};
    return table;
}

std::string joined(const std::vector<std::string>& argv, size_t from = 0) {
    std::string out;
    for (size_t i = from; i < argv.size(); ++i) out += (out.empty() ? "" : " ") + argv[i];
    return out;
}

std::string collapsed(const std::string& s) {
    std::istringstream in(s);
    std::string out;
    for (std::string w; in >> w;) out += (out.empty() ? "" : " ") + w;
    return out;
}

// A token shape off a setup subprocess is stripped before it is returned to the model.
std::string scrubSecrets(const std::string& text) {
    static const std::regex secret(R"(\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})\b)");
    return std::regex_replace(text, secret, "[redacted]");
}

// The one-time code a browser sign-in prints, and the page it is entered on.
const std::regex& deviceCodePattern() {
    static const std::regex re(R"(one-time code:\s*([A-Za-z0-9]{4,8}-[A-Za-z0-9]{4,8}))");
    return re;
}

// `text` with the code removed: it goes to the user and stops there, never into the model's context.
std::string withoutCode(std::string text, const std::string& code) {
    if (code.empty()) return text;
    for (size_t at = text.find(code); at != std::string::npos; at = text.find(code, at)) {
        text.replace(at, code.size(), "[one-time code]");
        at += 15;
    }
    return text;
}

// For output whose code could not be parsed: whatever follows the label is taken to be it.
std::string redactCodeLines(const std::string& text) {
    static const std::regex label(R"((one-time code:?)[^\n]*)", std::regex::icase);
    return std::regex_replace(text, label, "$1 [one-time code]");
}

std::string noSetupPolicy(const std::string& binary) {
    std::string names;
    for (const auto& p : policies()) names += (names.empty() ? "" : ", ") + p.binary;
    return "GAIA has no setup policy for '" + binary + "', so it will not install or sign in to it. Tools GAIA can "
           "set up: " + names + ".";
}

json errorResult(const std::string& error) { return {{"status", "error"}, {"error", error}, {"has_errors", true}}; }

struct Status {
    std::string binary, state, detail, account, tokenSource;
    std::set<std::string> scopes, missingScopes;
    json asDict() const {
        return {{"binary", binary},          {"state", state},
                {"detail", detail},          {"account", account},
                {"scopes", scopes},          {"missing_scopes", missingScopes},
                {"token_source", tokenSource}};
    }
};

const char* const kMissing = "missing";
const char* const kUnauthenticated = "unauthenticated";
const char* const kEnvToken = "env_token";
const char* const kInsufficientScopes = "insufficient_scopes";
const char* const kReady = "ready";

// The variable names are upper case (GH_TOKEN); the credential stores are not (keyring).
bool isEnvToken(const std::string& source) {
    const std::string s = detail::trim(source);
    if (s.empty()) return false;
    return std::none_of(s.begin(), s.end(), [](unsigned char c) { return std::islower(c); }) &&
           std::any_of(s.begin(), s.end(), [](unsigned char c) { return std::isupper(c); });
}

std::string commandLine(const std::string& binary, const std::vector<std::string>& argv) {
    return binary + (argv.empty() ? "" : " " + joined(argv));
}

Status classify(const CliPolicy& p, const ProcessResult& result) {
    json payload;
    try {
        payload = parseBoundedJson(detail::trim(result.stdout_output));
    } catch (const std::exception& e) {
        const std::string said = scrubSecrets(detail::trim(result.stderr_output));
        // Not "logged out": nothing was learned, and the user must not be sent to sign in again for it.
        throw std::runtime_error("Could not read '" + p.binary + "' sign-in state: '" +
                                 commandLine(p.binary, p.authStatusArgv) + "' returned output GAIA could not parse (" +
                                 e.what() + "). This usually means the installed '" + p.binary +
                                 "' is too old for the flag. Upgrade it, then try again." +
                                 (said.empty() ? "" : " It said: " + said));
    }
    std::vector<json> accounts;
    if (payload.is_object() && payload.contains("hosts") && payload["hosts"].is_object()) {
        for (const auto& host : payload["hosts"]) {
            if (!host.is_array()) continue;
            for (const auto& a : host) {
                if (a.is_object()) accounts.push_back(a);
            }
        }
    }
    Status s;
    s.binary = p.binary;
    if (accounts.empty()) {
        s.state = kUnauthenticated;
        s.detail = "'" + p.binary + "' is installed but not signed in to any account, so every command it runs will "
                   "be rejected.";
        return s;
    }
    // The active account is the one commands will use; judging another would report scopes that are not in play.
    json account = accounts.front();
    for (const auto& a : accounts) {
        if (a.value("active", false)) {
            account = a;
            break;
        }
    }
    const auto text = [&account](const char* key) {
        return account.contains(key) && account[key].is_string() ? account[key].get<std::string>() : std::string();
    };
    const std::string login = text("login");
    const std::string who = login.empty() ? "an account" : login;
    s.account = login;
    s.tokenSource = text("tokenSource");
    std::istringstream scopeList(text("scopes"));
    for (std::string part; std::getline(scopeList, part, ',');) {
        part = detail::trim(part);
        if (!part.empty()) s.scopes.insert(part);
    }
    const bool working = text("state") == "success";

    // Source before health: a dead env token is still an env token, and while the variable is set the CLI
    // refuses to store a credential, so signing in is not the remedy for either.
    if (isEnvToken(s.tokenSource)) {
        s.state = kEnvToken;
        s.detail = (working ? "'" + p.binary + "' is signed in as " + who + " using the " + s.tokenSource +
                                  " environment variable. That works, and GAIA will not change it. "
                            : "'" + p.binary + "' is using the " + s.tokenSource +
                                  " environment variable, and that token is not working \xE2\x80\x94 it was most "
                                  "likely revoked or has expired. Replacing the variable's value is what fixes it. ") +
                   "While " + s.tokenSource + " is set, '" + p.binary + "' refuses to store its own credentials, so "
                   "signing in would fail. To use a browser sign-in instead, clear " + s.tokenSource +
                   " from the environment and ask again.";
        return s;
    }
    if (!working) {
        s.state = kUnauthenticated;
        s.detail = "'" + p.binary + "' has credentials for " + who + " but they are not working \xE2\x80\x94 the token "
                   "was most likely revoked or has expired. Signing in again replaces it.";
        s.scopes.clear();
        return s;
    }
    for (const auto& need : p.requiredScopes) {
        if (!s.scopes.count(need)) s.missingScopes.insert(need);
    }
    if (!s.missingScopes.empty()) {
        std::string list;
        for (const auto& m : s.missingScopes) list += (list.empty() ? "" : ", ") + m;
        s.state = kInsufficientScopes;
        s.detail = "'" + p.binary + "' is signed in as " + who + ", but the account is missing the permission" +
                   (s.missingScopes.size() > 1 ? "s " : " ") + list + ", which this skill needs. Signing in again "
                   "asks GitHub for them.";
        return s;
    }
    s.state = kReady;
    s.detail = "'" + p.binary + "' is installed and signed in as " + who + ". Nothing to set up.";
    return s;
}

Status detect(const CliPolicy& p, const CliSetupHost& host) {
    Status s;
    s.binary = p.binary;
    if (!host.which(p.binary)) {
        s.state = kMissing;
        s.detail = "'" + p.binary + "' is not installed on this machine (nothing by that name on PATH). " + p.summary;
        return s;
    }
    if (p.authStatusArgv.empty()) {
        s.state = kReady;
        s.detail = "'" + p.binary + "' is installed and needs no sign-in.";
        return s;
    }
    ProcessResult result;
    try {
        result = host.run(commandLine(p.binary, p.authStatusArgv), kDetectTimeoutMs);
    } catch (const std::exception& e) {
        throw std::runtime_error("Could not read '" + p.binary + "' sign-in state: running '" +
                                 commandLine(p.binary, p.authStatusArgv) + "' failed with " + e.what() +
                                 ". Run that command yourself to see what it says.");
    }
    return classify(p, result);
}

const std::vector<std::string>* installArgv(const CliPolicy& p, const std::string& platform) {
    for (const auto& [prefix, argv] : p.installCommands) {
        if (platform.rfind(prefix, 0) == 0) return &argv;
    }
    return nullptr;
}

std::string signInCommand(const CliPolicy& p) { return p.authLoginArgv.empty() ? "" : commandLine(p.binary, p.authLoginArgv); }

// winget reports failure as a bare number; this is its own published list of what they mean.
std::string explainWinget(long long code) {
    static const std::vector<std::pair<unsigned, const char*>> table = {
        {0x8A150006, "The installer could not be started."},
        {0x8A150008, "The download failed. Check the internet connection and try again."},
        {0x8A150010, "This package has no installer for this PC."},
        {0x8A150011, "The downloaded installer did not match its published checksum, so it was not run. Try again later."},
        {0x8A150014, "No package matched that name or id."},
        {0x8A150015, "winget has no package sources configured."},
        {0x8A150016, "More than one package matched. Name one exactly with --id and --exact."},
        {0x8A150019, "This needs administrator rights."},
        {0x8A15001B, "The Microsoft Store is blocked by this PC's policy."},
        {0x8A15002B, "It is already up to date."},
        {0x8A15003A, "This PC's Group Policy blocks the operation."},
        {0x8A150045, "winget could not open its package source."},
        {0x8A150046, "The package source's terms were not accepted."},
        {0x8A15005E, "winget could not verify the Microsoft Store source's certificate, often because of a proxy or "
                     "security software. Add '--source winget' to use the community source instead."},
        {0x8A150061, "It is already installed."},
        {0x8A150101, "The program is running. Close it, then try again."},
        {0x8A150102, "Another installation is in progress. Try again when it finishes."},
        {0x8A150103, "A file it needs is in use. Close the program, then try again."},
        {0x8A150105, "The disk is full."},
        {0x8A150106, "There is not enough free memory to install it."},
        {0x8A150107, "The installer needs an internet connection."},
        {0x8A150109, "Restart the PC to finish the installation."},
        {0x8A15010A, "The installation failed. Restart the PC, then try again."},
        {0x8A15010C, "The installation was cancelled in the installer's own window."},
        {0x8A15010D, "Another version is already installed."},
        {0x8A15010E, "A newer version is already installed."},
        {0x8A15010F, "This organisation's policy blocks the installation."},
        {0x8A150113, "This package does not support this PC."}};
    const unsigned wanted = static_cast<unsigned>(code & 0xFFFFFFFFLL);
    for (const auto& [c, text] : table) {
        if (c == wanted) return text;
    }
    return "";
}

// What detect() found, as the tool result, with the commands that would act on it.
json statusPayload(const Status& s, const CliPolicy& p, const CliSetupHost& host) {
    json out = s.asDict();
    const auto* install = installArgv(p, host.platform);
    out["status"] = "success";
    out["install_command"] = install ? joined(*install) : "";
    out["sign_in_command"] = signInCommand(p);
    out["can_install_here"] = install != nullptr;
    if (s.state == kMissing && !install) {
        out["detail"] = s.detail + " GAIA has no packaged install for this operating system, so it cannot install it "
                        "for you" + (p.installDocsUrl.empty() ? "." : " \xE2\x80\x94 install it from " + p.installDocsUrl + ".");
    }
    return out;
}

// Installed during this request but still not found: running the install again would change nothing.
std::set<std::string>& unreachableInstalls(const CliSetupHost& host) {
    const std::string request = host.request ? host.request() : "";
    if (host.ledger->request != request) {
        host.ledger->request = request;
        host.ledger->unreachable.clear();
    }
    return host.ledger->unreachable;
}

}  // namespace

const CliPolicy* cliPolicy(const std::string& binary) {
    const std::string name = detail::lowerAscii(detail::trim(binary));
    for (const auto& p : policies()) {
        if (p.binary == name) return &p;
    }
    return nullptr;
}

std::string cliInstallCommand(const std::string& binary, const std::string& platform) {
    const CliPolicy* p = cliPolicy(binary);
    const auto* argv = p ? installArgv(*p, platform) : nullptr;
    return argv ? joined(*argv) : "";
}

namespace {

// The real sign-in child: run on its own thread, its output read from a private file as it grows.
class FileBackedLogin : public CliLogin {
public:
    explicit FileBackedLogin(const std::string& commandLine) {
        std::random_device rd;
        std::mt19937_64 rng((static_cast<std::uint64_t>(rd()) << 32) ^ rd());
        dir_ = std::filesystem::temp_directory_path() / ("gaia-signin-" + std::to_string(rng()));
        // The file holds a live one-time code for a moment, so the folder must be new and this user's alone.
        if (std::filesystem::exists(dir_)) throw std::runtime_error("the sign-in's work folder already exists");
        makePrivateDir(dir_.u8string());
        file_ = dir_ / "output.txt";
#ifdef _WIN32
        const std::string line = "(" + commandLine + ") > \"" + file_.u8string() + "\" 2>&1";
#else
        const std::string line = "{ " + commandLine + "; } > \"" + file_.u8string() + "\" 2>&1";
#endif
        try {
            worker_ = std::thread([this, line] {
                try {
                    CommandCancelScope stop([this] { return cancel_.load(); });
                    // Empty, so no browser-launch hook from the environment runs under the sign-in.
                    const ProcessResult r =
                        ProcessRunner::run(line, 0, "", {{"GH_BROWSER", ""}, {"BROWSER", ""}}, 4096);
                    if (r.exitCode != 0 && !r.cancelled) setStartError(r.stderr_output);
                    exitCode_.store(r.cancelled ? -1 : r.exitCode);
                } catch (const std::exception& e) {
                    setStartError(e.what());
                }
                running_.store(false);
            });
        } catch (...) {
            std::error_code ec;
            std::filesystem::remove_all(dir_, ec);
            throw;
        }
    }
    ~FileBackedLogin() override {
        cancel();
        std::error_code ec;
        std::filesystem::remove_all(dir_, ec);
    }
    std::string output() override {
        std::ifstream in(file_, std::ios::binary);
        std::stringstream text;
        text << in.rdbuf();
        std::string out = text.str();
        // A child that never ran printed nothing: what stopped it is the only account there is.
        if (detail::trim(out).empty()) {
            std::lock_guard<std::mutex> lock(errorMutex_);
            out = startError_;
        }
        return out;
    }
    bool running() override { return running_.load(); }
    int exitCode() override { return exitCode_.load(); }
    void cancel() override {
        cancel_.store(true);
        if (worker_.joinable()) worker_.join();
    }

private:
    std::filesystem::path dir_, file_;
    std::atomic<bool> cancel_{false};
    std::atomic<bool> running_{true};
    std::atomic<int> exitCode_{-1};
    std::mutex errorMutex_;
    std::string startError_;
    void setStartError(const std::string& text) {
        std::lock_guard<std::mutex> lock(errorMutex_);
        startError_ = detail::trim(text);
    }
    std::thread worker_;
};

}  // namespace

CliSetupHost realCliSetupHost() {
    CliSetupHost host;
#ifdef _WIN32
    host.platform = "win32";
    host.which = [](const std::string& program) { return !findProgramOnPath(program).empty(); };
#else
#ifdef __APPLE__
    host.platform = "darwin";
#else
    host.platform = "linux";
#endif
    host.which = [](const std::string& program) {
        return ProcessRunner::run("command -v '" + program + "' >/dev/null 2>&1", 5000).exitCode == 0;
    };
#endif
    host.startLogin = [](const std::string& line) -> std::unique_ptr<CliLogin> {
        return std::make_unique<FileBackedLogin>(line);
    };
    host.run = [](const std::string& line, int timeoutMs) {
        return ProcessRunner::run(line, timeoutMs, "", {}, kCapturedBytes, kCapturedTailBytes);
    };
    host.refreshPath = [] {
        // An installer adds its folder to PATH for new processes only, so read what a new terminal would get.
        std::vector<std::string> candidates;
#ifdef _WIN32
        for (const auto& [root, key] : std::vector<std::pair<HKEY, const char*>>{
                 {HKEY_LOCAL_MACHINE, "SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment"},
                 {HKEY_CURRENT_USER, "Environment"}}) {
            char buffer[32768];
            DWORD size = sizeof(buffer);
            if (RegGetValueA(root, key, "Path", RRF_RT_REG_SZ | RRF_RT_REG_EXPAND_SZ, nullptr, buffer, &size) !=
                ERROR_SUCCESS) {
                continue;
            }
            std::istringstream in(buffer);
            for (std::string part; std::getline(in, part, ';');) candidates.push_back(part);
        }
        const char sep = ';';
#else
        const ProcessResult r = ProcessRunner::run("\"${SHELL:-/bin/sh}\" -l -c 'printf %s \"$PATH\"'", 15000);
        if (r.exitCode == 0) {
            std::istringstream in(r.stdout_output);
            for (std::string part; std::getline(in, part, ':');) candidates.push_back(part);
        }
        const char sep = ':';
#endif
        std::string path = getEnvVar("PATH");
        std::set<std::string> seen;
        std::istringstream have(path);
        for (std::string part; std::getline(have, part, sep);) seen.insert(part);
        for (const auto& c : candidates) {
            const std::string entry = detail::trim(c);
            // Absolute folders that exist only: a relative one would resolve against wherever a command runs.
            if (entry.empty() || seen.count(entry) || entry.find('%') != std::string::npos) continue;
            std::error_code ec;
            const std::filesystem::path folder = std::filesystem::u8path(entry);
            if (!folder.is_absolute() || !std::filesystem::is_directory(folder, ec)) continue;
            seen.insert(entry);
            path += (path.empty() ? "" : std::string(1, sep)) + entry;
        }
#ifdef _WIN32
        _wputenv_s(L"PATH", detail::widen(path).c_str());
#else
        setenv("PATH", path.c_str(), 1);
#endif
    };
    return host;
}

json checkCliSetup(const std::string& binary, const CliSetupHost& host) {
    const CliPolicy* p = cliPolicy(binary);
    if (!p) return errorResult(noSetupPolicy(binary));
    try {
        return statusPayload(detect(*p, host), *p, host);
    } catch (const std::exception& e) {
        return errorResult(e.what());
    }
}

json installCli(const std::string& binary, const std::string& command, const CliSetupHost& host) {
    const CliPolicy* p = cliPolicy(binary);
    if (!p) return errorResult(noSetupPolicy(binary));
    const auto* argv = installArgv(*p, host.platform);
    if (!argv) {
        return errorResult("GAIA has no packaged install for '" + p->binary + "' on this operating system. Ask the "
                           "user to install it from " + (p->installDocsUrl.empty() ? p->installHint : p->installDocsUrl) + ".");
    }
    const std::string expected = joined(*argv);
    // What the user approved has to be what runs, so this comes before anything that depends on the machine.
    if (collapsed(command) != collapsed(expected)) {
        return errorResult("Refusing to install: the command shown to the user for approval was '" + command +
                           "', which is not the command GAIA would run ('" + expected +
                           "'). Call check_cli_setup and copy 'install_command' exactly.");
    }
    try {
        const Status before = detect(*p, host);
        // Approval was for installing something absent; installing over a working copy is a different action.
        if (before.state != kMissing) {
            json out = statusPayload(before, *p, host);
            out["installed"] = false;
            out["detail"] = "'" + p->binary + "' is already installed \xE2\x80\x94 nothing to do. " + before.detail;
            return out;
        }
        if (unreachableInstalls(host).count(p->binary)) {
            json out = errorResult("Not run: the install of '" + p->binary + "' already finished during this "
                                   "request and GAIA still cannot find it, so running it again would change nothing. "
                                   "Tell the user that, and that '" + p->binary + " --version' in a new terminal "
                                   "window shows whether it is there.");
            out["installed"] = false;
            return out;
        }
        ProcessResult result;
        noteUntracked("install_cli", expected);
        try {
            result = host.run(expected, kInstallTimeoutMs);
        } catch (const std::exception& e) {
            throw std::runtime_error("Cannot install '" + p->binary + "': could not run '" + (*argv)[0] +
                                     "' on this machine (" + e.what() + "). Install " + p->binary + " by hand from " +
                                     p->installDocsUrl + ".");
        }
        if (result.timedOut) {
            throw std::runtime_error("Installing '" + p->binary + "' did not finish within 600s. It may still be "
                                     "running in the background \xE2\x80\x94 check with '" + p->binary +
                                     " --version', or install by hand from " + p->installDocsUrl + ".");
        }
        // stdoutText() says where output was cut, counted before Windows folds its line endings.
        const std::string output = scrubSecrets(detail::trim(result.stdoutText() + "\n" + result.stderrText()));
        if (result.exitCode != 0) {
            const std::string meaning = (*argv)[0] == "winget" ? explainWinget(result.exitCode) : "";
            throw std::runtime_error("Installing '" + p->binary + "' failed (exit " + std::to_string(result.exitCode) +
                                     "). " + (meaning.empty() ? "" : meaning + " ") + "It ran '" + expected +
                                     "'. Install by hand from " + p->installDocsUrl + ". It said: " +
                                     (output.empty() ? "(no output)" : output));
        }
        if (host.refreshPath) host.refreshPath();
        const Status after = detect(*p, host);
        if (after.state == kMissing) {
            // The package manager said it worked and the CLI is still not there: say so, not a success the next
            // command will contradict.
            unreachableInstalls(host).insert(p->binary);
            json out = errorResult("'" + expected + "' reported success, but GAIA still cannot find '" + p->binary +
                                   "'. Do not install it again. Tell the user the install finished but the program is "
                                   "not reachable, and that '" + p->binary +
                                   " --version' in a new terminal window shows whether it is there.");
            out["command_output"] = output;
            return out;
        }
        json out = statusPayload(after, *p, host);
        out["installed"] = true;
        out["detail"] = "Installed '" + p->binary + "'. " + after.detail;
        out["command_output"] = output;
        return out;
    } catch (const std::exception& e) {
        return errorResult(e.what());
    }
}

json signInCli(const std::string& binary, const std::string& command, const CliSetupHost& host) {
    const CliPolicy* p = cliPolicy(binary);
    if (!p) return errorResult(noSetupPolicy(binary));
    const std::string expected = signInCommand(*p);
    if (expected.empty()) {
        return errorResult("GAIA cannot sign in to '" + p->binary + "' for you: it has no sign-in command. " +
                           p->installHint);
    }
    // What the user approved has to be what runs, so this comes before anything that depends on the machine.
    if (collapsed(command) != collapsed(expected)) {
        return errorResult("Refusing to sign in: the command shown to the user for approval was '" + command +
                           "', which is not the command GAIA would run ('" + expected +
                           "'). Call check_cli_setup and copy 'sign_in_command' exactly.");
    }
    const std::string byHand = "To do it by hand, run '" + expected + "' in a terminal.";
    try {
        const Status before = detect(*p, host);
        if (before.state == kMissing) {
            return errorResult("'" + p->binary + "' is not installed, so there is nothing to sign in. Install it first.");
        }
        // A sign-in cannot fix this one: the CLI takes its credential from the environment and stores no other.
        if (before.state == kEnvToken) {
            json out = before.asDict();
            out.update(errorResult(before.detail));
            return out;
        }
        if (before.state == kReady) {
            json out = statusPayload(before, *p, host);
            out["signed_in"] = true;
            out["detail"] = "Already signed in \xE2\x80\x94 nothing to do. " + before.detail;
            return out;
        }
        if (!host.startLogin || !host.tellUser) {
            return errorResult("GAIA has no way to show a sign-in code here. " + byHand);
        }
        const auto pause = [&host](int ms) {
            if (host.pause) host.pause(ms);
            else std::this_thread::sleep_for(std::chrono::milliseconds(ms));
        };
        const auto stopped = [&host] { return host.cancelled && host.cancelled(); };
        std::unique_ptr<CliLogin> login;
        try {
            login = host.startLogin(expected);
        } catch (const std::exception&) {
            // The reason can name a private folder, so it is not passed on.
            return errorResult("GAIA could not start the sign-in on this PC, so nothing was changed. " + byHand);
        }
        // Whatever happens next, the child that is polling for the grant is ended here, not left behind.
        struct Reap {
            CliLogin* login;
            ~Reap() { login->cancel(); }
        } reap{login.get()};

        // The code arrives while the CLI keeps running.
        std::string code, url;
        for (int waited = 0; waited <= host.codeWaitMs; waited += 200) {
            const std::string text = login->output();
            std::smatch found;
            if (std::regex_search(text, found, deviceCodePattern())) {
                static const std::regex address(R"((https://[^\s'"]+))");
                std::smatch page;
                const std::string rest = found.suffix().str();
                if (!std::regex_search(rest, page, address)) {
                    if (login->running() && !stopped() && waited + 200 <= host.codeWaitMs) {
                        pause(200);
                        continue;  // the page's line has not been printed yet
                    }
                    if (stopped()) return errorResult("The sign-in was stopped before it began. Nothing was changed.");
                    return errorResult("'" + p->binary + "' printed a sign-in code but no page to enter it on, so "
                                       "GAIA cannot hand the sign-in over. " + byHand);
                }
                code = found[1].str();
                url = page[1].str();
                break;
            }
            if (!login->running() || stopped()) break;
            pause(200);
        }
        if (code.empty()) {
            if (stopped()) return errorResult("The sign-in was stopped before it began. Nothing was changed.");
            login->cancel();
            const std::string said = redactCodeLines(scrubSecrets(detail::trim(login->output())));
            return errorResult("'" + p->binary + "' did not produce a browser sign-in code, so there is nothing to "
                               "hand over and nothing was changed. " + byHand +
                               (said.empty() ? "" : " It said: " + said));
        }

        // To the user only: the code is a live credential for as long as it lasts.
        host.tellUser("To finish signing in to " + p->binary + ": open " + url + " and enter the one-time code " +
                      code + ". Waiting for you to approve it in your browser\xE2\x80\xA6");

        // The wait is on the CLI's own exit: it sees the grant complete, which the user saying so would not prove.
        const long long limitMs = static_cast<long long>(p->authLoginTimeoutSeconds) * 1000;
        for (long long waited = 0; login->running(); waited += 200) {
            if (stopped()) {
                return errorResult("The sign-in was stopped before it finished, and the one-time code no longer "
                                   "works. Nothing was changed.");
            }
            if (waited >= limitMs) {
                return errorResult("Signing in to '" + p->binary + "' timed out after " +
                                   std::to_string(p->authLoginTimeoutSeconds) +
                                   " seconds with no completed browser sign-in, and the one-time code has expired. "
                                   "Nothing was changed. " + byHand);
            }
            pause(200);
        }
        if (login->exitCode() != 0) {
            const std::string said = withoutCode(scrubSecrets(detail::trim(login->output())), code);
            return errorResult("Signing in to '" + p->binary + "' failed (exit " + std::to_string(login->exitCode()) +
                               "). " + byHand + " It said: " + (said.empty() ? "(no output)" : said));
        }
        // Trust the check, not the exit code: a sign-in without the permissions the skill needs still can't run it.
        const Status after = detect(*p, host);
        if (after.state != kReady) {
            json out = after.asDict();
            out.update(errorResult("Signing in to '" + p->binary + "' finished, but it is still not usable: " +
                                   after.detail));
            return out;
        }
        json out = statusPayload(after, *p, host);
        out["signed_in"] = true;
        out["detail"] = "Signed in to '" + p->binary + "'. " + after.detail;
        return out;
    } catch (const std::exception& e) {
        return errorResult(e.what());
    }
}

ToolInfo signInCliTool(CliSetupHost host) {
    ToolInfo info;
    info.name = "sign_in_cli";
    info.description =
        "Sign a CLI in to the user's account through their browser. Only call this after check_cli_setup reports "
        "'unauthenticated' or 'insufficient_scopes'; it is NOT the fix for 'env_token'. GAIA shows the user a "
        "one-time code to enter in their browser and waits. The user must approve the command first. Copy "
        "check_cli_setup's sign_in_command verbatim into command; a mismatch is refused.";
    info.parameters = {{"binary", ToolParamType::STRING, true, "The CLI to sign in, e.g. 'gh'."},
                       {"command", ToolParamType::STRING, true, "The exact sign_in_command from check_cli_setup."}};
    info.atomic = true;
    info.policy = ToolPolicy::CONFIRM;
    info.allowAlways = false;
    info.onDemand = true;
    info.callback = [host = std::move(host)](const json& args) {
        return signInCli(args.value("binary", ""), args.value("command", ""), host);
    };
    return info;
}

ToolInfo checkCliSetupTool(CliSetupHost host) {
    ToolInfo info;
    info.name = "check_cli_setup";
    info.description =
        "Check whether a skill's CLI is installed and signed in. Call this BEFORE install_cli or telling the user "
        "anything is missing. State is ready, missing (not installed), unauthenticated, insufficient_scopes (signed "
        "in, lacking a permission), or env_token (signed in via an env var, which signing in will NOT fix). "
        "Read-only. For unauthenticated or insufficient_scopes, find sign_in_cli with search_tools and call it with "
        "the sign_in_command.";
    info.parameters = {{"binary", ToolParamType::STRING, true, "The CLI to check, e.g. 'gh'."}};
    info.atomic = true;
    info.policy = ToolPolicy::ALLOW;
    info.callback = [host = std::move(host)](const json& args) { return checkCliSetup(args.value("binary", ""), host); };
    return info;
}

ToolInfo installCliTool(CliSetupHost host) {
    ToolInfo info;
    info.name = "install_cli";
    info.description =
        "Install a skill's CLI using this machine's package manager. Only call this after check_cli_setup reports "
        "state 'missing'. The user must approve the exact command before anything runs. Copy check_cli_setup's "
        "install_command verbatim into command: it is shown in the approval prompt, and a mismatch is refused.";
    info.parameters = {{"binary", ToolParamType::STRING, true, "The CLI to install, e.g. 'gh'."},
                       {"command", ToolParamType::STRING, true, "The exact install_command from check_cli_setup."}};
    info.atomic = true;
    info.policy = ToolPolicy::CONFIRM;
    info.allowAlways = false;
    info.callback = [host = std::move(host)](const json& args) {
        return installCli(args.value("binary", ""), args.value("command", ""), host);
    };
    return info;
}

}  // namespace gaia
