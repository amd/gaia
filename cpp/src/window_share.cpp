// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "window_share.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <stdexcept>
#include <thread>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <process.h>
#include <sys/locking.h>
#include <sys/stat.h>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#endif

#include "gaia/lemonade_client.h"
#include "gaia/security.h"
#include "text_util.h"

namespace gaia::detail {
namespace fs = std::filesystem;
namespace {

constexpr const char kGuardName[] = "guard.lock";
constexpr auto kPoll = std::chrono::milliseconds(50);

// Never inherited: a program the agent starts would keep the lock after this process ended.
int openFile(const fs::path& path, bool create) {
#ifdef _WIN32
    return _wopen(path.c_str(), _O_RDWR | _O_BINARY | _O_NOINHERIT | (create ? _O_CREAT : 0), _S_IREAD | _S_IWRITE);
#else
    return ::open(path.c_str(), O_RDWR | O_CLOEXEC | O_NOFOLLOW | (create ? O_CREAT : 0), 0600);
#endif
}

void closeFile(int fd) {
#ifdef _WIN32
    _close(fd);
#else
    ::close(fd);
#endif
}

bool tryLock(int fd) {
#ifdef _WIN32
    _lseek(fd, 0, SEEK_SET);
    return _locking(fd, _LK_NBLCK, 1) == 0;
#else
    return ::flock(fd, LOCK_EX | LOCK_NB) == 0;
#endif
}

int processId() {
#ifdef _WIN32
    return _getpid();
#else
    return static_cast<int>(::getpid());
#endif
}

// One look at the folder, or one change to it, at a time.
class Guard {
public:
    explicit Guard(const fs::path& folder) : fd_(openFile(folder / kGuardName, true)) {
        if (fd_ < 0) {
            throw std::runtime_error("Could not open " + (folder / kGuardName).u8string() + ": " +
                                     std::strerror(errno));
        }
    }
    bool tryEnter() const { return tryLock(fd_); }
    ~Guard() { closeFile(fd_); }  // closing drops the lock
    Guard(const Guard&) = delete;
    Guard& operator=(const Guard&) = delete;

private:
    int fd_;
};

struct Running {
    bool chat = false;         // a chat's request is running, or waits to
    long long largestChat = 0;  // chats take turns on one slot, so only the largest counts
    long long sides = 0;
    bool anySide = false;
};

// Everyone's places but `own`; files whose process has ended are removed.
Running look(const fs::path& folder, const fs::path& own) {
    Running out;
    std::vector<fs::path> names;
    for (const auto& entry : fs::directory_iterator(folder)) names.push_back(entry.path());
    for (const auto& path : names) {
        const std::string name = path.filename().u8string();
        const bool chat = name.rfind("chat-", 0) == 0;
        if ((!chat && name.rfind("side-", 0) != 0) || path == own) continue;
        const int fd = openFile(path, false);
        if (fd < 0 && errno == ENOENT) continue;
        if (fd >= 0) {
            const bool ended = tryLock(fd);
            closeFile(fd);
            if (ended) {
                std::error_code ignored;  // the next look removes it
                fs::remove(path, ignored);
                continue;
            }
        }
        const long long tokens = std::strtoll(name.c_str() + 5, nullptr, 10);
        if (chat) {
            out.chat = true;
            out.largestChat = (std::max)(out.largestChat, tokens);
        } else {
            out.anySide = true;
            out.sides += tokens;
        }
    }
    return out;
}

}  // namespace

long long tokensAtMost(const std::string& text) {
    const auto digits = std::count_if(text.begin(), text.end(), [](char c) { return c >= '0' && c <= '9'; });
    return digits + (static_cast<long long>(text.size()) - digits + 1) / 2;
}

fs::path windowShareFolder(const std::string& baseUrl, const std::string& modelId) {
    // The port alone names the server: "localhost" and "127.0.0.1" are one.
    std::string port = "80";
    const size_t scheme = baseUrl.find("://");
    const size_t host = scheme == std::string::npos ? 0 : scheme + 3;
    const std::string authority = baseUrl.substr(host, baseUrl.find('/', host) - host);
    if (const size_t colon = authority.rfind(':'); colon != std::string::npos && authority.find(']', colon) == std::string::npos) {
        port = authority.substr(colon + 1);
    }
    std::string model = lowerAscii(modelId);
    if (model.rfind("user.", 0) == 0) model.erase(0, 5);
    std::string name = port + "-" + model;
    for (char& c : name) {
        if (!std::isalnum(static_cast<unsigned char>(c)) && c != '-' && c != '.') c = '_';
    }
    return fs::u8path(gaiaHome()) / "run" / "window" / name.substr(0, 120);
}

std::unique_ptr<WindowShare> WindowShare::enter(const fs::path& folder, const WindowRequest& request, int limitSec,
                                                const std::function<bool()>& cancelled,
                                                std::chrono::steady_clock::time_point started) {
    static std::atomic<unsigned long long> count{0};
    fs::create_directories(folder);
    const long long tokens = std::clamp<long long>(request.tokens, 0, request.window);
    const fs::path file = folder / ((request.chat ? "chat-" : "side-") + std::to_string(tokens) + "-" +
                                    std::to_string(processId()) + "-" + std::to_string(++count));
    std::unique_ptr<WindowShare> place;
    const auto take = [&] {
        const int fd = openFile(file, true);
        if (fd < 0) throw std::runtime_error("Could not create " + file.u8string() + ": " + std::strerror(errno));
        place.reset(new WindowShare(file, fd));
        if (!tryLock(fd)) throw std::runtime_error("Could not lock " + file.u8string());
    };
    using Clock = std::chrono::steady_clock;
    const auto until = started + std::chrono::seconds(limitSec);
    bool waited = false;
    // A zero limit is the non-blocking form: try exactly once.
    while (limitSec == 0 || Clock::now() < until) {
        if (cancelled && cancelled()) return nullptr;
        // Competing for the folder uses the same deadline and cancellation as waiting for room.
        if (const Guard guard(folder); guard.tryEnter()) {
            // A chat takes its place before it has room, so no new side request goes ahead of it.
            if (request.chat && !place) take();
            const Running others = look(folder, file);
            if (request.chat ? !others.anySide || tokens + others.sides <= request.window
                             : !others.chat || others.largestChat + others.sides + tokens <= request.window) {
                if (!place) take();
                place->waited_ = waited;
                return place;
            }
        }
        if (limitSec == 0) break;
        waited = true;
        std::this_thread::sleep_until((std::min)(until, Clock::now() + kPoll));
    }
    if (cancelled && cancelled()) return nullptr;
    // Sending an oversized chat when its deadline expires would fail both requests.
    throw WindowBusy("The model's shared window is still busy after " + std::to_string(limitSec) +
                     " s. The request was not sent. Try again when the other request ends.");
}

WindowShare::~WindowShare() {
    closeFile(fd_);
    std::error_code ignored;  // a file left behind is unlocked, so the next look removes it
    fs::remove(file_, ignored);
}

}  // namespace gaia::detail
