// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/automation_store.h"
#include "gaia/json_utils.h"
#include "gaia/process.h"
#include "gaia/visible_text.h"
#include "path_utils.h"
#include "replace_file.h"
#include "text_util.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <map>
#include <random>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <utility>
#include <thread>
#include <type_traits>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <fcntl.h>
#include <io.h>
#include <sys/locking.h>
#include <sys/stat.h>
#include <windows.h>

#include "win_utf8.h"
#else
#include <csignal>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace gaia {

namespace {

constexpr const char* kKindReminder = "reminder";
constexpr const char* kKindSummary = "summary";
constexpr const char* kKindTrigger = "trigger";
constexpr const char* kKindAlert = "alert";
constexpr int kLockTimeoutMs = 10000;
constexpr int kLockPollMs = 20;

double nowSeconds() {
    using namespace std::chrono;
    return duration<double>(system_clock::now().time_since_epoch()).count();
}

std::string randomHex(size_t chars) {
    static thread_local std::mt19937_64 rng(std::random_device{}());
    static constexpr char kHex[] = "0123456789abcdef";
    std::uniform_int_distribution<int> dist(0, 15);
    std::string out;
    out.reserve(chars);
    for (size_t i = 0; i < chars; ++i) out.push_back(kHex[dist(rng)]);
    return out;
}

std::tm toLocalTm(std::time_t t) {
    std::tm out{};
#ifdef _WIN32
    localtime_s(&out, &t);
#else
    localtime_r(&t, &out);
#endif
    return out;
}

std::time_t utcTmToTimeT(std::tm* tm) {
#ifdef _WIN32
    return _mkgmtime(tm);
#else
    return timegm(tm);
#endif
}

// Cross-process advisory lock matching gaia.utils.file_lock (<target>.lock).
class AdvisoryFileLock {
public:
    explicit AdvisoryFileLock(const fs::path& target) {
        const fs::path lockPath = fs::u8path(target.u8string() + ".lock");
        std::error_code ec;
        if (!lockPath.parent_path().empty()) {
            fs::create_directories(lockPath.parent_path(), ec);
        }
#ifdef _WIN32
        fd_ = _wopen(lockPath.c_str(), _O_RDWR | _O_CREAT, _S_IREAD | _S_IWRITE);
#else
        fd_ = ::open(lockPath.c_str(), O_RDWR | O_CREAT, 0600);
#endif
        if (fd_ < 0) {
            throw std::runtime_error("Cannot open lock file " + lockPath.u8string() + ": " + std::strerror(errno));
        }

        const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(kLockTimeoutMs);
        while (true) {
            if (tryLock()) return;
            if (std::chrono::steady_clock::now() >= deadline) {
                closeFd();
                throw std::runtime_error("Timed out waiting for lock on " + target.u8string() +
                                         ". Retry once other GAIA operations finish.");
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(kLockPollMs));
        }
    }

    ~AdvisoryFileLock() {
        if (fd_ >= 0) {
#ifdef _WIN32
            _lseek(fd_, 0, SEEK_SET);
            _locking(fd_, _LK_UNLCK, 1);
#else
            ::flock(fd_, LOCK_UN);
#endif
            closeFd();
        }
    }

    AdvisoryFileLock(const AdvisoryFileLock&) = delete;
    AdvisoryFileLock& operator=(const AdvisoryFileLock&) = delete;

private:
    bool tryLock() {
#ifdef _WIN32
        _lseek(fd_, 0, SEEK_SET);
        return _locking(fd_, _LK_NBLCK, 1) == 0;
#else
        return ::flock(fd_, LOCK_EX | LOCK_NB) == 0;
#endif
    }

    void closeFd() {
        if (fd_ >= 0) {
#ifdef _WIN32
            _close(fd_);
#else
            ::close(fd_);
#endif
            fd_ = -1;
        }
    }

    int fd_ = -1;
};

void writeJsonAtomic(const fs::path& target, const json& data) {
    std::error_code ec;
    if (!target.parent_path().empty()) {
        fs::create_directories(target.parent_path(), ec);
        if (ec) {
            throw std::runtime_error("Cannot create directory " + target.parent_path().u8string() + ": " +
                                     ec.message());
        }
    }
    const fs::path tmp = target.parent_path() / ("." + target.filename().u8string() + "." + randomHex(12));
    const std::string bytes = data.dump(2) + "\n";

#ifdef _WIN32
    const int fd = _wopen(tmp.c_str(), _O_WRONLY | _O_CREAT | _O_EXCL | _O_BINARY, _S_IREAD | _S_IWRITE);
#else
    const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0600);
#endif
    if (fd < 0) {
        throw std::runtime_error("Cannot write " + target.u8string() + ": " + std::strerror(errno));
    }

    bool ok = true;
    size_t written = 0;
    while (written < bytes.size()) {
#ifdef _WIN32
        const int n = _write(fd, bytes.data() + written,
                             static_cast<unsigned int>(std::min<size_t>(bytes.size() - written, 1u << 20)));
#else
        const ssize_t n = ::write(fd, bytes.data() + written, bytes.size() - written);
#endif
        if (n <= 0) {
            ok = false;
            break;
        }
        written += static_cast<size_t>(n);
    }
    if (ok) {
#ifdef _WIN32
        ok = _commit(fd) == 0;
#else
        ok = ::fsync(fd) == 0;
#endif
    }
    const int savedErr = errno;
#ifdef _WIN32
    _close(fd);
#else
    ::close(fd);
#endif
    if (!ok) {
        fs::remove(tmp, ec);
        throw std::runtime_error("Failed writing " + target.u8string() + ": " + std::strerror(savedErr));
    }

    const std::string why = detail::replaceFile(tmp, target);
    if (!why.empty()) throw std::runtime_error("Cannot replace " + target.u8string() + ": " + why + ".");
}

json automationToJson(const Automation& a) {
    return json{
        {"id", a.id},
        {"name", a.name},
        {"kind", a.kind},
        {"prompt", a.prompt},
        {"say", a.say},
        {"every_seconds", a.everySeconds},
        {"next_at", a.nextAt},
        {"check", a.check},
        {"quiet", a.quiet},
        {"days", a.days},
        {"paused", a.paused},
        {"created_at", a.createdAt},
        {"last_run_at", a.lastRunAt},
        {"runs", a.runs},
        {"last_output", a.lastOutput},
        {"checked", a.checked},
        {"failures", a.failures},
        {"last_alert", a.lastAlert},
        {"session_id", a.sessionId},
    };
}

Automation automationFromJson(const json& j, const fs::path& path) {
    if (!j.is_object() || !j.contains("id") || !j.contains("name") || !j.contains("kind") || !j["id"].is_string() ||
        !j["name"].is_string() || !j["kind"].is_string()) {
        throw std::runtime_error(path.u8string() + " is not usable: automation entry is missing id, name, or kind. "
                                                   "Delete it to clear your automations.");
    }
    Automation a;
    a.id = j["id"].get<std::string>();
    a.name = j["name"].get<std::string>();
    a.kind = j["kind"].get<std::string>();
    const auto field = [&](const char* key, auto fallback) {
        const auto it = j.find(key);
        if (it == j.end()) return fallback;
        try {
            return it->template get<decltype(fallback)>();
        } catch (const json::exception&) {
            using T = decltype(fallback);
            const char* want = std::is_same_v<T, std::string> ? "text" : std::is_same_v<T, bool> ? "true or false" : "a number";
            throw std::runtime_error(path.u8string() + " is not usable: automation '" + a.id + "' has a '" + key +
                                     "' that is not " + want +
                                     ". Delete it to clear your automations.");
        }
    };
    a.prompt = field("prompt", std::string());
    a.say = field("say", std::string());
    a.everySeconds = field("every_seconds", static_cast<std::int64_t>(0));
    a.nextAt = field("next_at", 0.0);
    a.check = field("check", std::string());
    a.quiet = field("quiet", std::string());
    a.days = field("days", std::string());
    a.paused = field("paused", false);
    a.createdAt = field("created_at", 0.0);
    a.lastRunAt = field("last_run_at", 0.0);
    a.runs = field("runs", static_cast<std::int64_t>(0));
    a.lastOutput = field("last_output", std::string());
    a.checked = field("checked", false);
    a.failures = field("failures", static_cast<std::int64_t>(0));
    a.lastAlert = field("last_alert", std::string());
    a.sessionId = field("session_id", std::string());
    return a;
}

std::vector<Automation> loadUnlocked(const fs::path& path) {
    std::error_code ec;
    if (!fs::exists(path, ec)) return {};
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        throw std::runtime_error("Cannot read " + path.u8string() + ". Check its permissions.");
    }
    json root;
    try {
        root = parseBoundedJson(in);
    } catch (const std::exception& e) {
        throw std::runtime_error(path.u8string() + " is not valid JSON: " + e.what() +
                                 ". Delete it to clear your automations.");
    }
    if (!root.is_object()) {
        throw std::runtime_error(path.u8string() +
                                 " must hold a JSON object. Delete it to clear your automations.");
    }
    if (!root.contains("automations") || root["automations"].is_null()) return {};
    if (!root["automations"].is_array()) {
        throw std::runtime_error(path.u8string() +
                                 " is not usable: 'automations' must be a list. Delete it to clear your automations.");
    }
    std::vector<Automation> out;
    for (const auto& entry : root["automations"]) out.push_back(automationFromJson(entry, path));
    return out;
}

void saveUnlocked(const fs::path& path, const std::vector<Automation>& items) {
    json arr = json::array();
    for (const auto& item : items) arr.push_back(automationToJson(item));
    writeJsonAtomic(path, json{{"automations", arr}});
}

int findIndex(const std::vector<Automation>& items, const std::string& rawRef) {
    const std::string ref = gaia::detail::trim(rawRef);
    if (ref.empty()) return -1;
    // Exact id wins over name, matching Python's store.find.
    for (size_t i = 0; i < items.size(); ++i) {
        if (items[i].id == ref) return static_cast<int>(i);
    }
    const std::string lowered = gaia::detail::lowerAscii(ref);
    for (size_t i = 0; i < items.size(); ++i) {
        if (gaia::detail::lowerAscii(items[i].name) == lowered) return static_cast<int>(i);
    }
    return -1;
}

std::invalid_argument missingError(const std::string& ref, const std::vector<Automation>& items) {
    std::string names;
    for (const auto& a : items) {
        if (!names.empty()) names += ", ";
        names += "'" + a.name + "'";
    }
    if (names.empty()) names = "none yet";
    return std::invalid_argument("No automation is called or numbered '" + ref +
                                 "'. Its exact name, or its id from the list, is needed. Names: " + names + ".");
}

std::optional<std::int64_t> parseDurationSeconds(const std::string& raw) {
    static const std::regex kDurationRe(
        R"(^(?:in\s+|\+)?((?:\s*\d+\s*(?:m|mins?|minutes?|h|hrs?|hours?|d|days?|w|wks?|weeks?)\s*(?:and\s*)?)+)$)",
        std::regex::icase);
    static const std::regex kPartRe(
        R"((\d+)\s*(m|mins?|minutes?|h|hrs?|hours?|d|days?|w|wks?|weeks?))", std::regex::icase);

    const std::string text = gaia::detail::trim(raw);
    std::smatch m;
    if (!std::regex_match(text, m, kDurationRe)) return std::nullopt;
    const std::string body = m[1].str();

    std::int64_t total = 0;
    for (std::sregex_iterator it(body.begin(), body.end(), kPartRe), end; it != end; ++it) {
        const std::string digits = (*it)[1].str();
        const size_t first = digits.find_first_not_of('0');
        // Past 12 digits the count is far beyond a year in any unit, and past 18 it would not fit.
        if (first != std::string::npos && digits.size() - first > 12) return AutomationStore::kMaxDelaySeconds + 1;
        const std::int64_t n = std::stoll(digits);
        const char unit = static_cast<char>(std::tolower(static_cast<unsigned char>((*it)[2].str()[0])));
        std::int64_t mul = 60;
        if (unit == 'h') mul = 3600;
        else if (unit == 'd') mul = 86400;
        else if (unit == 'w') mul = 7 * 86400;
        if (n > AutomationStore::kMaxDelaySeconds / mul + 1) {
            return AutomationStore::kMaxDelaySeconds + 1;
        }
        total += n * mul;
    }
    return total;
}

bool tokenizeCommand(const std::string& command, std::vector<std::string>& out) {
    out.clear();
    std::string cur;
    bool inSingle = false;
    bool inDouble = false;
    bool tokenStarted = false;
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        if (inSingle) {
            if (c == '\'') inSingle = false;
            else cur.push_back(c);
        } else if (inDouble) {
            if (c == '"') inDouble = false;
            else if (c == '\\' && i + 1 < command.size() && (command[i + 1] == '"' || command[i + 1] == '\\')) {
                cur.push_back(command[++i]);
            } else {
                cur.push_back(c);
            }
        } else if (c == '\'') {
            inSingle = true;
            tokenStarted = true;
        } else if (c == '"') {
            inDouble = true;
            tokenStarted = true;
        } else if (std::isspace(static_cast<unsigned char>(c))) {
            if (tokenStarted) {
                out.push_back(cur);
                cur.clear();
                tokenStarted = false;
            }
        } else {
            cur.push_back(c);
            tokenStarted = true;
        }
    }
    if (inSingle || inDouble) return false;
    if (tokenStarted) out.push_back(cur);
    return !out.empty();
}

// What delivers automations for one data folder.
struct Places {
    bool app;
    bool discord;
    bool slack;
};

std::string deliveryNote(const Automation& item, const Places& places) {
    std::vector<std::string> where;
    if (places.app) where.push_back(item.sessionId.empty() ? "in the GAIA desktop app" : "in this chat");
    if (places.discord) where.push_back("in your Discord DM");
    if (places.slack) where.push_back("in your Slack DM");
    if (where.empty()) {
        return " But nothing here can deliver it yet: the GAIA desktop app, which shows these, has never been "
               "opened with this data folder, and neither Discord nor Slack is connected. Tell the user it is saved "
               "but won't reach them until the GAIA desktop app is opened.";
    }
    std::string note = " It arrives " + where.front();
    for (std::size_t i = 1; i < where.size(); ++i) note += (i + 1 == where.size() ? " and " : ", ") + where[i];
    note += ".";
    if (places.app) {
        note += " If the app is closed when it is due, it shows the next time you open it.";
    } else if (!places.discord) {
        // Unlike Discord's, the Slack bridge does not run what is due itself.
        note += " For that, GAIA's background service has to be running when it is due: `gaia daemon start`.";
    }
    return note;
}

std::string creationMessage(const Automation& item, double nowEpoch, const Places& places) {
    const std::string quiet = item.quiet.empty() ? "" : ", quiet " + item.quiet;
    std::string msg;
    if (item.kind == kKindReminder) {
        msg = "Reminder '" + item.name + "' (id " + item.id + ") set for " +
              AutomationStore::formatShortWhen(item.nextAt, nowEpoch) + ". ";
        msg += item.say.empty() ? "GAIA will do this then: \"" + item.prompt + "\"." : "It will say: \"" + item.say + "\".";
        msg += " Repeat that time and that text to the user.";
    } else if (item.kind == kKindTrigger) {
        msg = "Trigger '" + item.name + "' (id " + item.id + "): every " +
              AutomationStore::formatInterval(item.everySeconds) + quiet + " GAIA runs `" + item.check +
              "` and messages you only when its output changes.";
        if (item.checked) {
            msg += " Right now it prints:\n" + item.lastOutput;
        }
    } else if (item.kind == kKindAlert) {
        msg = "Alert '" + item.name + "' (id " + item.id + "): every " +
              AutomationStore::formatInterval(item.everySeconds) + quiet +
              " GAIA checks and messages you only when something needs your attention.";
    } else {
        msg = "Summary '" + item.name + "' (id " + item.id + "): every " +
              AutomationStore::formatInterval(item.everySeconds) + quiet + ", first at " +
              AutomationStore::formatShortWhen(item.nextAt, nowEpoch) + ".";
    }
    if (places.app) msg += " It also shows under Scheduled in the Agent UI.";
    return msg + deliveryNote(item, places);
}

// Check before approval and again when writing, since the target can change.
void checkReminderOptions(const std::string& quiet, bool editsDays = false) {
    const bool setsQuiet = !gaia::detail::trim(quiet).empty();
    if (setsQuiet || editsDays) {
        const std::string field = setsQuiet ? "quiet" : "days";
        throw std::invalid_argument("Leave out '" + field + "' for a one-time reminder, or create a repeating "
                                    "automation with 'every' and 'prompt'.");
    }
}

}  // namespace

AutomationStore::AutomationStore(std::string path) : path_(std::move(path)) {}

std::string AutomationStore::defaultPath() {
    for (const char* var : {"GAIA_HOME", "GAIA_CONFIG_DIR"}) {
        const std::string resolved = paths::normalize(paths::envValue(var));
        if (!resolved.empty()) {
            return (fs::u8path(resolved) / "automations" / "automations.json").u8string();
        }
    }
    const std::string home = paths::homeDir();
    if (home.empty()) {
        throw std::runtime_error("Can't locate automations store: neither GAIA_HOME nor HOME is set.");
    }
    return (fs::u8path(home) / ".gaia" / "automations" / "automations.json").u8string();
}

std::string AutomationStore::resolvePath() const { return path_.empty() ? defaultPath() : path_; }

std::int64_t AutomationStore::parseInterval(const std::string& text) {
    static const std::regex kEveryPrefix(R"(^every\s+)", std::regex::icase);
    const std::string stripped = std::regex_replace(gaia::detail::trim(text), kEveryPrefix, "");
    const auto secs = parseDurationSeconds(stripped);
    if (!secs.has_value()) {
        throw std::invalid_argument("'" + text +
                                    "' is not an interval. Use a number and a unit, like 30m, 6h or 1d.");
    }
    if (*secs < kMinIntervalSeconds) {
        throw std::invalid_argument("The shortest interval is 5 minutes.");
    }
    if (*secs > kMaxDelaySeconds) {
        throw std::invalid_argument("'" + text + "' is longer than the longest interval, 366 days. Use one like 1d or 7d.");
    }
    return *secs;
}

namespace {

constexpr const char* kWhenExamples = "like 10m, in 2 hours, 17:30, 5pm, tomorrow 9am or 2026-12-01T09:00";

struct LocalClock {
    std::string day;
    int hour;
    int minute;
};

std::optional<LocalClock> parseLocalClock(const std::string& text) {
    static const std::regex kClockRe(
        R"(^(?:at\s+)?(today|tomorrow)?\s*(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$)", std::regex::icase);
    std::smatch clock;
    if (std::regex_match(text, clock, kClockRe)) {
        const std::string day = gaia::detail::lowerAscii(clock[1].str());
        int hour = std::stoi(clock[2].str());
        const int minute = clock[3].matched ? std::stoi(clock[3].str()) : 0;
        const std::string ampm = gaia::detail::lowerAscii(clock[4].str());
        if (!ampm.empty()) {
            if (hour < 1 || hour > 12) {
                throw std::invalid_argument("'" + text + "' is not a time; say it " + kWhenExamples + ".");
            }
            hour = (hour % 12) + (ampm == "pm" ? 12 : 0);
        }
        if (hour > 23 || minute > 59) {
            throw std::invalid_argument("'" + text + "' is not a time; say it " + kWhenExamples + ".");
        }
        return LocalClock{day, hour, minute};
    }
    return std::nullopt;
}

}  // namespace

double AutomationStore::parseWhen(const std::string& raw, double nowEpoch) {
    static const std::regex kDayLast(R"(^(.*\S)\s+(today|tomorrow)$)", std::regex::icase);
    // "6am tomorrow" is "tomorrow 6am".
    const std::string text = std::regex_replace(gaia::detail::trim(raw), kDayLast, "$2 $1");
    if (text.empty()) {
        throw std::invalid_argument(std::string("'' is not a time GAIA can read; say it ") + kWhenExamples + ".");
    }

    if (const auto secs = parseDurationSeconds(text); secs.has_value()) {
        if (*secs <= 0 || *secs > kMaxDelaySeconds) {
            throw std::invalid_argument("'" + text + "' is not within the next year; say it " + kWhenExamples + ".");
        }
        return nowEpoch + static_cast<double>(*secs);
    }

    if (const auto clock = parseLocalClock(text)) {
        const auto& [day, hour, minute] = *clock;
        std::tm wall = toLocalTm(static_cast<std::time_t>(std::floor(nowEpoch)));
        wall.tm_hour = hour;
        wall.tm_min = minute;
        wall.tm_sec = 0;
        wall.tm_isdst = -1;
        if (day == "tomorrow") {
            wall.tm_mday += 1;
            const std::time_t target = std::mktime(&wall);
            return static_cast<double>(target);
        }
        std::time_t target = std::mktime(&wall);
        if (static_cast<double>(target) <= nowEpoch) {
            if (day == "today") {
                throw std::invalid_argument("'" + text + "' has already passed today.");
            }
            wall = toLocalTm(static_cast<std::time_t>(std::floor(nowEpoch)));
            wall.tm_mday += 1;
            wall.tm_hour = hour;
            wall.tm_min = minute;
            wall.tm_sec = 0;
            wall.tm_isdst = -1;
            target = std::mktime(&wall);
        }
        return static_cast<double>(target);
    }

    static const std::regex kIsoRe(
        R"(^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$)",
        std::regex::icase);
    std::smatch iso;
    if (std::regex_match(text, iso, kIsoRe)) {
        const int year = std::stoi(iso[1].str());
        const int month = std::stoi(iso[2].str());
        const int day = std::stoi(iso[3].str());
        const int hour = std::stoi(iso[4].str());
        const int minute = std::stoi(iso[5].str());
        const int second = iso[6].matched ? std::stoi(iso[6].str()) : 0;
        if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || minute > 59 || second > 59) {
            throw std::invalid_argument("'" + text + "' is not a time GAIA can read; say it " + kWhenExamples + ".");
        }

        std::tm tm{};
        tm.tm_year = year - 1900;
        tm.tm_mon = month - 1;
        tm.tm_mday = day;
        tm.tm_hour = hour;
        tm.tm_min = minute;
        tm.tm_sec = second;

        double moment = 0.0;
        if (!iso[7].matched) {
            tm.tm_isdst = -1;
            std::tm check = tm;
            const std::time_t t = std::mktime(&check);
            if (t == static_cast<std::time_t>(-1) || check.tm_year != tm.tm_year || check.tm_mon != tm.tm_mon ||
                check.tm_mday != tm.tm_mday) {
                throw std::invalid_argument("'" + text + "' is not a time GAIA can read; say it " + kWhenExamples + ".");
            }
            moment = static_cast<double>(t);
        } else {
            std::tm check = tm;
            const std::time_t utc = utcTmToTimeT(&check);
            if (utc == static_cast<std::time_t>(-1) || check.tm_year != tm.tm_year || check.tm_mon != tm.tm_mon ||
                check.tm_mday != tm.tm_mday) {
                throw std::invalid_argument("'" + text + "' is not a time GAIA can read; say it " + kWhenExamples + ".");
            }
            const std::string tz = iso[7].str();
            int offsetSeconds = 0;
            if (tz != "Z" && tz != "z") {
                const int sign = tz[0] == '-' ? -1 : 1;
                const int tzH = std::stoi(tz.substr(1, 2));
                const int tzM = std::stoi(tz.substr(tz.size() - 2));
                if (tzH > 23 || tzM > 59) {
                    throw std::invalid_argument("'" + text + "' is not a time GAIA can read; say it " + kWhenExamples +
                                                ".");
                }
                offsetSeconds = sign * (tzH * 3600 + tzM * 60);
            }
            moment = static_cast<double>(utc - offsetSeconds);
        }

        if (moment <= nowEpoch) {
            throw std::invalid_argument("'" + text + "' is in the past.");
        }
        if (moment - nowEpoch > static_cast<double>(kMaxDelaySeconds)) {
            throw std::invalid_argument("'" + text + "' is more than a year away.");
        }
        return moment;
    }

    throw std::invalid_argument("'" + text + "' is not a time GAIA can read; say it " + kWhenExamples + ".");
}

std::string AutomationStore::parseQuiet(const std::string& raw) {
    static const std::regex kQuietRe(R"(^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$)");
    const std::string text = gaia::detail::trim(raw);
    std::smatch m;
    if (!std::regex_match(text, m, kQuietRe)) {
        throw std::invalid_argument("'" + raw + "' is not quiet hours; write it like 22:00-07:00.");
    }
    const int h1 = std::stoi(m[1].str());
    const int m1 = std::stoi(m[2].str());
    const int h2 = std::stoi(m[3].str());
    const int m2 = std::stoi(m[4].str());
    if (h1 > 23 || h2 > 23 || m1 > 59 || m2 > 59) {
        throw std::invalid_argument("'" + raw + "' is not quiet hours; write it like 22:00-07:00.");
    }
    return text;
}

double AutomationStore::onAllowedDay(double slot, std::int64_t every, const std::string& days) {
    if (days.empty() || every <= 0) return slot;
    constexpr std::int64_t kDay = 86400;
    const auto allowed = [&](double at) {
        static const char* const kNames[] = {"sun", "mon", "tue", "wed", "thu", "fri", "sat"};
        const std::tm tm = toLocalTm(static_cast<std::time_t>(std::floor(at)));
        return days.find(kNames[tm.tm_wday]) != std::string::npos;
    };
    // Whole days are counted on the local clock, so 8am stays 8am across a clock change.
    const auto next = [&](double at, std::int64_t step) {
        if (step % kDay != 0) return at + static_cast<double>(step);
        const double whole = std::floor(at);
        std::tm tm = toLocalTm(static_cast<std::time_t>(whole));
        tm.tm_mday += static_cast<int>(step / kDay);
        tm.tm_isdst = -1;
        return static_cast<double>(std::mktime(&tm)) + (at - whole);
    };
    // A repeat that never lands on one of its days (weekly from a Saturday, mon-fri) moves day by day.
    const std::int64_t tries = std::max<std::int64_t>(7, 7 * kDay / every + 1);
    for (const auto& [step, limit] : {std::pair{every, tries}, std::pair{kDay, std::int64_t{7}}}) {
        double at = slot;
        for (std::int64_t i = 0; i < limit; ++i, at = next(at, step)) {
            if (allowed(at)) return at;
        }
    }
    return slot;
}

std::string AutomationStore::parseDays(const std::string& raw) {
    static const std::vector<std::string> kDayNames = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"};
    auto dayIndex = [&](const std::string& token) -> int {
        const std::string key = gaia::detail::lowerAscii(gaia::detail::trim(token)).substr(0, 3);
        for (size_t i = 0; i < kDayNames.size(); ++i) {
            if (kDayNames[i] == key) return static_cast<int>(i);
        }
        return -1;
    };

    std::string words = gaia::detail::lowerAscii(gaia::detail::trim(raw));
    if (words == "weekdays") words = "mon-fri";
    else if (words == "weekends") words = "sat,sun";
    else if (words == "daily") words = "mon-sun";

    std::set<int> days;
    std::stringstream ss(words);
    std::string part;
    while (std::getline(ss, part, ',')) {
        part = gaia::detail::trim(part);
        if (part.empty()) continue;
        const size_t dash = part.find('-');
        if (dash == std::string::npos) {
            const int idx = dayIndex(part);
            if (idx < 0) {
                throw std::invalid_argument("'" + raw +
                                            "' is not a set of days; write it like mon-fri, weekends or mon,wed,fri.");
            }
            days.insert(idx);
        } else {
            if (part.find('-', dash + 1) != std::string::npos) {
                throw std::invalid_argument("'" + raw +
                                            "' is not a set of days; write it like mon-fri, weekends or mon,wed,fri.");
            }
            const int first = dayIndex(part.substr(0, dash));
            const int last = dayIndex(part.substr(dash + 1));
            if (first < 0 || last < 0) {
                throw std::invalid_argument("'" + raw +
                                            "' is not a set of days; write it like mon-fri, weekends or mon,wed,fri.");
            }
            if (first <= last) {
                for (int d = first; d <= last; ++d) days.insert(d);
            } else {
                for (int d = first; d < 7; ++d) days.insert(d);
                for (int d = 0; d <= last; ++d) days.insert(d);
            }
        }
    }
    if (days.empty()) {
        throw std::invalid_argument("'" + raw + "' names no days.");
    }
    std::string out;
    for (int d : days) {
        if (!out.empty()) out.push_back(',');
        out += kDayNames[static_cast<size_t>(d)];
    }
    return out;
}

namespace {

// What a check keeps of each stream; the rest is read and dropped.
constexpr size_t kCheckCaptureBytes = 65536;

// `captured` is the stream before trimming: at the capture limit, how much more there was is unknown.
std::string clipCheckOutput(const std::string& text, const std::string& captured) {
    if (text.size() <= AutomationStore::kMaxCheckOutputChars) return text;
    return text.substr(0, AutomationStore::kMaxCheckOutputChars) + "\n... (" +
           (captured.size() >= kCheckCaptureBytes ? "at least " : "") +
           std::to_string(text.size() - AutomationStore::kMaxCheckOutputChars) + " more chars)";
}

AutomationStore::CheckResult checkTimedOut(const std::string& command, std::chrono::milliseconds timeout) {
    const long long ms = timeout.count();
    const std::string wait = ms % 1000 == 0 ? std::to_string(ms / 1000) + "s" : std::to_string(ms) + "ms";
    return {false, "`" + command + "` did not finish within " + wait + "."};
}

bool flagMatchesDenied(const std::string& token, const std::set<std::string>& denied) {
    if (denied.count(token) > 0) return true;
    const size_t eq = token.find('=');
    if (eq != std::string::npos && denied.count(token.substr(0, eq)) > 0) return true;
    // Short flag clusters like -fw match single-letter denied flags like -w or -F.
    if (token.size() > 2 && token[0] == '-' && token[1] != '-') {
        for (const auto& f : denied) {
            if (f.size() == 2 && f[0] == '-' && token.find(f[1], 1) != std::string::npos) return true;
        }
    }
    return false;
}

std::vector<std::string> parseAndValidateCheckArgv(const std::string& raw) {
    static const std::string kRule =
        "A check runs on its own every few minutes, so it must be one GitHub read: "
        "`gaia automation ci-status --repo OWNER/REPO --branch main`, or a gh read naming the repo, "
        "like `gh pr view 12 --repo OWNER/REPO --json reviewDecision --jq .reviewDecision`.";

    const std::string command = gaia::detail::trim(raw);
    if (command.empty()) throw std::invalid_argument("check is empty. " + kRule);

    if (command.find_first_of(";|&`$()><\n\r") != std::string::npos) {
        throw std::invalid_argument("`" + command + "` is not a single command. " + kRule);
    }

    std::vector<std::string> argv;
    if (!tokenizeCommand(command, argv) || argv.empty()) {
        throw std::invalid_argument("`" + command + "` is not a single command. " + kRule);
    }

    const std::string& bin = argv[0];
    if (bin.find('/') != std::string::npos || bin.find('\\') != std::string::npos) {
        throw std::invalid_argument("`" + command + "` is not a GitHub read. " + kRule);
    }

    if (bin == "gaia") {
        if (argv.size() < 3) {
            throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
        }
        static const std::map<std::string, std::set<std::string>> kGaiaReads = {
            {"automation", {"ci-status", "list"}},
            {"discord", {"always-allowed", "watches"}},
        };
        const auto it = kGaiaReads.find(argv[1]);
        if (it == kGaiaReads.end() || it->second.count(argv[2]) == 0) {
            throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
        }
        return argv;
    }

    if (bin != "gh") {
        throw std::invalid_argument("`" + command + "` is not a GitHub read. " + kRule);
    }
    if (argv.size() < 2) {
        throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
    }
    for (const auto& arg : argv) {
        if (arg == "--paginate") {
            throw std::invalid_argument("`" + command + "` pages through everything. " + kRule);
        }
    }

    struct GhSubRule {
        std::set<std::string> actions;
        std::set<std::string> deniedFlags;
        bool freeForm = false;
    };
    static const std::set<std::string> kWebWatchFlags = {"--watch", "--web", "-w"};
    static const std::set<std::string> kIssuePrFlags = {"--body-file", "--editor", "--watch", "--web",
                                                        "-F",          "-e",       "-w"};
    static const std::map<std::string, GhSubRule> kGhReads = {
        {"issue", {{"list", "status", "view"}, kIssuePrFlags, false}},
        {"pr", {{"checks", "diff", "list", "status", "view"}, kIssuePrFlags, false}},
        {"repo", {{"list", "view"}, kWebWatchFlags, false}},
        {"release", {{"list", "view"}, kWebWatchFlags, false}},
        {"run", {{"list", "view"}, kWebWatchFlags, false}},
        {"label", {{"list"}, kIssuePrFlags, false}},
        {"search", {{"code", "commits", "issues", "prs", "repos"}, kWebWatchFlags, false}},
        {"auth", {{"status"}, {"--show-token", "--watch", "--web", "-t", "-w"}, false}},
        {"api", {{}, {"--field", "--hostname", "--input", "--raw-field", "-F", "-f"}, true}},
    };

    const std::string& sub = argv[1];
    const auto ruleIt = kGhReads.find(sub);
    if (ruleIt == kGhReads.end()) {
        throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
    }
    const GhSubRule& rule = ruleIt->second;

    bool namesRepo = false;
    if (rule.freeForm) {
        if (argv.size() < 3 || gaia::detail::lowerAscii(argv[2]) == "graphql") {
            throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
        }
        if (argv[2].rfind("repos/", 0) == 0) namesRepo = true;
        for (size_t i = 2; i < argv.size(); ++i) {
            const std::string& a = argv[i];
            if (flagMatchesDenied(a, rule.deniedFlags)) {
                throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
            }
            if (a == "-X" || a == "--method") {
                if (i + 1 >= argv.size() || gaia::detail::lowerAscii(argv[i + 1]) != "get") {
                    throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
                }
                ++i;
            } else if (a.rfind("--method=", 0) == 0 && gaia::detail::lowerAscii(a.substr(9)) != "get") {
                throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
            } else if (a.size() > 2 && a.rfind("-X", 0) == 0 && gaia::detail::lowerAscii(a.substr(2)) != "get") {
                throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
            }
        }
    } else {
        // Action-first rule matching BINARY_POLICIES: no leading flags between subcommand and action.
        if (argv.size() < 3 || rule.actions.count(argv[2]) == 0) {
            throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
        }
        for (size_t i = 3; i < argv.size(); ++i) {
            if (flagMatchesDenied(argv[i], rule.deniedFlags)) {
                throw std::invalid_argument("`" + command + "` is not a read. " + kRule);
            }
        }
    }

    for (const auto& a : argv) {
        if (a == "-R" || a == "--repo" || a.rfind("--repo=", 0) == 0) namesRepo = true;
    }
    if (!namesRepo) {
        throw std::invalid_argument("`" + command +
                                    "` does not name the repository, so it would depend on the folder "
                                    "the bridge runs in. " +
                                    kRule);
    }
    return argv;
}

#ifdef _WIN32

std::wstring quoteWindowsArg(const std::wstring& arg) {
    if (!arg.empty() && arg.find_first_of(L" \t\n\v\"") == std::wstring::npos) return arg;
    std::wstring out(1, L'"');
    for (auto it = arg.begin();; ++it) {
        size_t backslashes = 0;
        while (it != arg.end() && *it == L'\\') {
            ++it;
            ++backslashes;
        }
        if (it == arg.end()) {
            out.append(backslashes * 2, L'\\');
            break;
        }
        if (*it == L'"') {
            out.append(backslashes * 2 + 1, L'\\');
            out.push_back(L'"');
        } else {
            out.append(backslashes, L'\\');
            out.push_back(*it);
        }
    }
    out.push_back(L'"');
    return out;
}

std::string readWinPipe(HANDLE h, size_t maxBytes) {
    std::string out;
    char buf[4096];
    DWORD got = 0;
    while (ReadFile(h, buf, sizeof(buf), &got, nullptr) && got > 0) {
        if (out.size() < maxBytes) {
            out.append(buf, (std::min)(static_cast<size_t>(got), maxBytes - out.size()));
        }
    }
    return out;
}

AutomationStore::CheckResult runCheckArgv(const std::string& command, const std::vector<std::string>& argv,
                                          std::chrono::milliseconds timeout) {
    const std::string program = findProgramOnPath(argv[0]);
    const std::string lowered = gaia::detail::lowerAscii(program);
    if (program.empty() || lowered.size() < 4 || lowered.substr(lowered.size() - 4) != ".exe") {
        return {false, "`" + argv[0] + "` is not installed on this PC as a program."};
    }

    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE outR = nullptr, outW = nullptr, errR = nullptr, errW = nullptr;
    if (!CreatePipe(&outR, &outW, &sa, 0) || !CreatePipe(&errR, &errW, &sa, 0)) {
        if (outR) CloseHandle(outR);
        if (outW) CloseHandle(outW);
        if (errR) CloseHandle(errR);
        if (errW) CloseHandle(errW);
        return {false, "`" + command + "` could not start: failed to create pipes"};
    }
    SetHandleInformation(outR, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(errR, HANDLE_FLAG_INHERIT, 0);

    HANDLE nulIn = CreateFileA("NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING,
                               FILE_ATTRIBUTE_NORMAL, nullptr);
    if (nulIn == INVALID_HANDLE_VALUE) {
        CloseHandle(outR);
        CloseHandle(outW);
        CloseHandle(errR);
        CloseHandle(errW);
        return {false, "`" + command + "` could not start: failed to open NUL"};
    }

    HANDLE job = CreateJobObjectW(nullptr, nullptr);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!job || !SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        if (job) CloseHandle(job);
        CloseHandle(nulIn);
        CloseHandle(outR);
        CloseHandle(outW);
        CloseHandle(errR);
        CloseHandle(errW);
        return {false, "`" + command + "` could not start: failed to create job object"};
    }

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = nulIn;
    si.hStdOutput = outW;
    si.hStdError = errW;

    const std::wstring appW = detail::widen(program);
    std::wstring cmdLine = quoteWindowsArg(appW);
    for (size_t i = 1; i < argv.size(); ++i) {
        cmdLine.push_back(L' ');
        cmdLine += quoteWindowsArg(detail::widen(argv[i]));
    }

    PROCESS_INFORMATION pi{};
    const BOOL ok = CreateProcessW(appW.c_str(), cmdLine.data(), nullptr, nullptr, TRUE,
                                   CREATE_SUSPENDED | CREATE_NO_WINDOW, nullptr, nullptr, &si, &pi);
    const DWORD createErr = GetLastError();
    CloseHandle(outW);
    CloseHandle(errW);
    CloseHandle(nulIn);
    if (!ok) {
        CloseHandle(job);
        CloseHandle(outR);
        CloseHandle(errR);
        return {false, "`" + command + "` could not start (Windows error " + std::to_string(createErr) + ")"};
    }

    if (!AssignProcessToJobObject(job, pi.hProcess)) {
        TerminateProcess(pi.hProcess, 1);
        CloseHandle(pi.hProcess);
        CloseHandle(pi.hThread);
        CloseHandle(job);
        CloseHandle(outR);
        CloseHandle(errR);
        return {false, "`" + command + "` could not start: failed to assign job object"};
    }
    ResumeThread(pi.hThread);

    std::string outBuf, errBuf;
    std::thread tOut([&]() { outBuf = readWinPipe(outR, kCheckCaptureBytes); });
    std::thread tErr([&]() { errBuf = readWinPipe(errR, kCheckCaptureBytes); });

    // A wait's millisecond timeout can return a little before the clock the caller
    // measures with, so keep waiting until the deadline has really passed.
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    DWORD waitRes = WAIT_TIMEOUT;
    for (;;) {
        const auto left = deadline - std::chrono::steady_clock::now();
        if (left <= std::chrono::steady_clock::duration::zero()) break;
        const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(left).count() + 1;
        waitRes = WaitForSingleObject(pi.hProcess, static_cast<DWORD>(ms));
        if (waitRes != WAIT_TIMEOUT) break;
    }
    bool timedOut = false;
    int exitCode = -1;
    if (waitRes == WAIT_TIMEOUT) {
        timedOut = true;
        TerminateJobObject(job, 1);
        WaitForSingleObject(pi.hProcess, 5000);
    } else {
        DWORD code = 0;
        GetExitCodeProcess(pi.hProcess, &code);
        exitCode = static_cast<int>(code);
    }
    CloseHandle(job);
    tOut.join();
    tErr.join();
    CloseHandle(outR);
    CloseHandle(errR);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);

    if (timedOut) {
        return checkTimedOut(command, timeout);
    }
    const std::string output = gaia::detail::trim(outBuf);
    if (exitCode != 0 && output.empty()) {
        const std::string detail = gaia::detail::trim(errBuf).substr(0, 500);
        return {false, "`" + command + "` exited with " + std::to_string(exitCode) + ": " + detail};
    }
    return {true, clipCheckOutput(output, outBuf)};
}

#else

std::string findExecutableOnPath(const std::string& bin) {
    const std::string pathEnv = getEnvVar("PATH");
    size_t start = 0;
    while (start <= pathEnv.size()) {
        const size_t colon = pathEnv.find(':', start);
        const std::string dir =
            colon == std::string::npos ? pathEnv.substr(start) : pathEnv.substr(start, colon - start);
        if (!dir.empty()) {
            const fs::path candidate = fs::u8path(dir) / fs::u8path(bin);
            std::error_code ec;
            if (fs::is_regular_file(candidate, ec) && ::access(candidate.c_str(), X_OK) == 0) {
                return candidate.u8string();
            }
        }
        if (colon == std::string::npos) break;
        start = colon + 1;
    }
    return "";
}

AutomationStore::CheckResult runCheckArgv(const std::string& command, const std::vector<std::string>& argv,
                                          std::chrono::milliseconds timeout) {
    const std::string program = findExecutableOnPath(argv[0]);
    if (program.empty()) {
        return {false, "`" + argv[0] + "` is not installed on this PC as a program."};
    }

    int outPipe[2], errPipe[2];
    if (::pipe(outPipe) != 0) {
        return {false, "`" + command + "` could not start: " + std::strerror(errno)};
    }
    if (::pipe(errPipe) != 0) {
        const std::string why = std::strerror(errno);
        ::close(outPipe[0]);
        ::close(outPipe[1]);
        return {false, "`" + command + "` could not start: " + why};
    }
    for (int fd : {outPipe[0], outPipe[1], errPipe[0], errPipe[1]}) ::fcntl(fd, F_SETFD, FD_CLOEXEC);

    long maxFd = ::sysconf(_SC_OPEN_MAX);
    if (maxFd < 0 || maxFd > 65536) maxFd = 65536;

    std::vector<std::string> execArgs = argv;
    execArgs[0] = program;
    std::vector<char*> cargv;
    cargv.reserve(execArgs.size() + 1);
    for (auto& s : execArgs) cargv.push_back(s.data());
    cargv.push_back(nullptr);

    const pid_t pid = ::fork();
    if (pid < 0) {
        const std::string why = std::strerror(errno);
        ::close(outPipe[0]);
        ::close(outPipe[1]);
        ::close(errPipe[0]);
        ::close(errPipe[1]);
        return {false, "`" + command + "` could not start: " + why};
    }
    if (pid == 0) {
        ::setpgid(0, 0);
        ::close(outPipe[0]);
        ::close(errPipe[0]);
        ::dup2(outPipe[1], STDOUT_FILENO);
        ::dup2(errPipe[1], STDERR_FILENO);
        ::close(outPipe[1]);
        ::close(errPipe[1]);
        const int devNull = ::open("/dev/null", O_RDONLY);
        if (devNull < 0) ::_exit(126);
        ::dup2(devNull, STDIN_FILENO);
        if (devNull != STDIN_FILENO) ::close(devNull);
        for (int fd = 3; fd < maxFd; ++fd) ::close(fd);
        ::execv(program.c_str(), cargv.data());
        ::_exit(127);
    }

    ::setpgid(pid, pid);
    ::close(outPipe[1]);
    ::close(errPipe[1]);
    ::fcntl(outPipe[0], F_SETFL, O_NONBLOCK);
    ::fcntl(errPipe[0], F_SETFL, O_NONBLOCK);

    std::string outBuf, errBuf;
    std::array<char, 4096> buf{};
    auto drain = [&](int fd, std::string& dst) {
        bool any = false;
        while (true) {
            const ssize_t n = ::read(fd, buf.data(), buf.size());
            if (n > 0) {
                any = true;
                if (dst.size() < kCheckCaptureBytes) {
                    dst.append(buf.data(), std::min(static_cast<size_t>(n), kCheckCaptureBytes - dst.size()));
                }
            } else {
                break;
            }
        }
        return any;
    };

    const auto deadline = std::chrono::steady_clock::now() + timeout;
    bool finished = false;
    bool timedOut = false;
    int status = 0;
    while (!finished) {
        if (std::chrono::steady_clock::now() >= deadline) {
            timedOut = true;
            ::kill(-pid, SIGKILL);
            ::kill(pid, SIGKILL);
            ::waitpid(pid, &status, 0);
            break;
        }
        const bool gotOut = drain(outPipe[0], outBuf);
        const bool gotErr = drain(errPipe[0], errBuf);
        const pid_t w = ::waitpid(pid, &status, WNOHANG);
        if (w == pid || w < 0) {
            finished = true;
            drain(outPipe[0], outBuf);
            drain(errPipe[0], errBuf);
            break;
        }
        if (!gotOut && !gotErr) std::this_thread::sleep_for(std::chrono::milliseconds(15));
    }

    ::close(outPipe[0]);
    ::close(errPipe[0]);

    if (timedOut) {
        return checkTimedOut(command, timeout);
    }
    const int exitCode = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
    const std::string output = gaia::detail::trim(outBuf);
    if (exitCode != 0 && output.empty()) {
        const std::string detail = gaia::detail::trim(errBuf).substr(0, 500);
        return {false, "`" + command + "` exited with " + std::to_string(exitCode) + ": " + detail};
    }
    return {true, clipCheckOutput(output, outBuf)};
}

#endif

}  // namespace

void AutomationStore::validateCheckCommand(const std::string& raw) { (void)parseAndValidateCheckArgv(raw); }

AutomationStore::CheckResult AutomationStore::runCheck(const std::string& raw, std::chrono::milliseconds timeout) {
    if (timeout.count() <= 0) {
        throw std::invalid_argument("check timeout must be above 0 ms, got " + std::to_string(timeout.count()));
    }
    try {
        const std::vector<std::string> argv = parseAndValidateCheckArgv(raw);
        return runCheckArgv(gaia::detail::trim(raw), argv, timeout);
    } catch (const std::invalid_argument& e) {
        return {false, e.what()};
    }
}

void AutomationStore::setCheckRunner(CheckRunner runner) { checkRunner_ = std::move(runner); }

AutomationStore::CheckResult AutomationStore::executeTrialCheck(const std::string& raw) const {
    const std::vector<std::string> argv = parseAndValidateCheckArgv(raw);
    if (checkRunner_) return checkRunner_(gaia::detail::trim(raw), argv);
    return runCheckArgv(gaia::detail::trim(raw), argv, std::chrono::seconds(kCheckTimeoutSeconds));
}

std::string AutomationStore::formatInterval(std::int64_t seconds) {
    struct Unit {
        const char* word;
        std::int64_t size;
    };
    static constexpr Unit kUnits[] = {{"week", 7 * 86400}, {"day", 86400}, {"hour", 3600}};
    for (const auto& u : kUnits) {
        if (seconds % u.size == 0) {
            const std::int64_t n = seconds / u.size;
            return std::to_string(n) + " " + u.word + (n != 1 ? "s" : "");
        }
    }
    const std::int64_t n = std::max<std::int64_t>(1, seconds / 60);
    return std::to_string(n) + " minute" + (n != 1 ? "s" : "");
}

std::string AutomationStore::formatLocalTime(double epoch) {
    const std::tm tm = toLocalTm(static_cast<std::time_t>(std::floor(epoch)));
    char buf[64];
    std::strftime(buf, sizeof(buf), "%a %d %b %H:%M", &tm);
    return buf;
}

std::string AutomationStore::formatShortWhen(double epoch, double nowEpoch) {
    const std::tm target = toLocalTm(static_cast<std::time_t>(std::floor(epoch)));
    const std::tm today = toLocalTm(static_cast<std::time_t>(std::floor(nowEpoch)));
    char hm[16];
    std::strftime(hm, sizeof(hm), "%H:%M", &target);
    if (target.tm_year == today.tm_year && target.tm_yday == today.tm_yday) return hm;
    char day[32];
    std::strftime(day, sizeof(day), "%a %d %b ", &target);
    return std::string(day) + hm;
}

namespace {

// A model-supplied field as the card shows it: trimmed, cut to `limit` bytes on a character
// boundary, and every hidden or reordering character written as [U+XXXX].
std::string shownArg(const json& args, const char* key, Shown how, size_t limit = std::string::npos) {
    const auto it = args.find(key);
    if (it == args.end() || !it->is_string()) return "";
    std::string text = gaia::detail::trim(it->get<std::string>());
    std::string more;
    if (text.size() > limit) {
        size_t cut = limit;
        while (cut > 0 && (static_cast<unsigned char>(text[cut]) & 0xC0) == 0x80) --cut;
        more = "... [+" + std::to_string(text.size() - cut) + " bytes not shown]";
        text.resize(cut);
    }
    return visible(text, how) + more;
}

// What the automation will run, so the card shows it before it is approved.
std::string runsPart(const json& args) {
    std::string out;
    const std::string prompt = shownArg(args, "prompt", Shown::Line, AutomationStore::kConfirmShownBytes);
    const std::string check = shownArg(args, "check", Shown::Name, AutomationStore::kConfirmShownBytes);
    if (!prompt.empty()) out += "; runs: \"" + prompt + "\"";
    if (!check.empty()) out += "; checks: `" + check + "`";
    return out;
}

}  // namespace

std::string AutomationStore::confirmSummary(const std::string& tool, const json& args) {
    if (!args.is_object()) return "";
    if (tool == "create_automation") {
        const std::string name = shownArg(args, "name", Shown::Name);
        const std::string at = shownArg(args, "at", Shown::Name);
        const std::string every = shownArg(args, "every", Shown::Name);
        const std::string say = shownArg(args, "say", Shown::Line);
        const bool hasCheck = !shownArg(args, "check", Shown::Name).empty();
        const auto alertIt = args.find("alert");
        const bool alert = alertIt != args.end() && alertIt->is_boolean() && alertIt->get<bool>();
        std::string kind = "automation";
        if (every.empty() && !at.empty()) kind = "reminder";
        else if (hasCheck) kind = "trigger";
        else if (alert) kind = "alert";
        else if (!every.empty()) kind = "summary";

        std::string out = "Create " + kind;
        if (!name.empty()) out += " \"" + name + "\"";
        if (!every.empty() && !at.empty()) out += " (every " + every + ", at " + at + ")";
        else if (!every.empty()) out += " (every " + every + ")";
        else if (!at.empty()) out += " (at " + at + ")";
        if (!say.empty()) out += ": " + say;
        return out + runsPart(args);
    }
    const std::string ref = shownArg(args, "ref", Shown::Name);
    const auto named = [&ref](const char* verb) {
        return ref.empty() ? std::string(verb) + " automation" : std::string(verb) + " automation \"" + ref + "\"";
    };
    if (tool == "edit_automation") return named("Edit") + runsPart(args);
    if (tool == "pause_automation") return named("Pause");
    if (tool == "resume_automation") return named("Resume");
    if (tool == "remove_automation") return named("Remove");
    return "";
}

std::string AutomationStore::confirmSummaryNamed(const std::string& tool, const json& args) const {
    if (!args.is_object() || !args.contains("ref") || !args["ref"].is_string()) return confirmSummary(tool, args);
    const std::string ref = gaia::detail::trim(args["ref"].get<std::string>());
    json shown = args;
    try {
        for (const auto& item : list()) {
            if (item.id == ref && !item.name.empty()) shown["ref"] = item.name;
        }
    } catch (const std::exception&) {
        // The card still names the id the model gave; the tool itself reports an unreadable store.
    }
    return confirmSummary(tool, shown);
}

bool AutomationStore::reachesDiscord() const { return bridgeServes(resolvePath(), "discord", "owner_id"); }

bool AutomationStore::reachesSlack() const { return bridgeServes(resolvePath(), "slack", "member_id"); }

bool AutomationStore::reachesDesktopApp() const { return desktopAppUsed(resolvePath()); }

bool AutomationStore::desktopAppUsed(const std::string& storePath) {
    const fs::path home = fs::u8path(storePath).parent_path().parent_path();
    std::error_code ec;
    return fs::exists(home / "chat" / "gaia_chat.db", ec) || fs::exists(home / "electron-install-state.json", ec);
}

bool AutomationStore::bridgeServes(const std::string& storePath, const char* app, const char* userKey) {
    const fs::path bridge = fs::u8path(storePath).parent_path().parent_path() / app / "bridge.json";
    std::error_code ec;
    if (!fs::is_regular_file(bridge, ec)) return false;
    std::ifstream in(bridge, std::ios::binary);
    if (!in) return false;
    const json j = parseBoundedJsonOrDiscarded(in);
    if (!j.is_object() || !j.contains(userKey) || !j[userKey].is_string()) return false;
    return !gaia::detail::trim(j[userKey].get<std::string>()).empty();
}

void AutomationStore::dropWaitingFor(const std::string& storePath, const std::string& automationId) {
    if (automationId.empty()) return;
    const fs::path outboxPath = fs::u8path(storePath).parent_path() / "outbox.json";
    std::error_code ec;
    if (!fs::exists(outboxPath, ec)) return;

    AdvisoryFileLock lock(outboxPath);
    if (!fs::exists(outboxPath, ec)) return;
    json root;
    {
        std::ifstream in(outboxPath, std::ios::binary);
        if (!in) {
            throw std::runtime_error("Cannot read " + outboxPath.u8string() + ". Check its permissions.");
        }
        try {
            root = parseBoundedJson(in);
        } catch (const std::exception& e) {
            throw std::runtime_error(outboxPath.u8string() + " is not valid JSON: " + e.what() +
                                     ". Delete it to drop waiting automation deliveries.");
        }
    }
    if (!root.is_object() || !root.contains("deliveries") || !root["deliveries"].is_array()) {
        throw std::runtime_error(outboxPath.u8string() +
                                 " is not usable: expected a JSON object with a 'deliveries' list.");
    }

    json kept = json::array();
    bool dropped = false;
    for (const auto& entry : root["deliveries"]) {
        if (entry.is_object() && entry.value("automation_id", std::string()) == automationId) {
            dropped = true;
            continue;
        }
        kept.push_back(entry);
    }
    if (dropped) {
        writeJsonAtomic(outboxPath, json{{"deliveries", kept}});
    }
}

std::optional<Automation> AutomationStore::dropWaitingById(const std::string& storePath,
                                                           const std::string& deliveryId) {
    if (deliveryId.empty()) return std::nullopt;
    const fs::path outboxPath = fs::u8path(storePath).parent_path() / "outbox.json";
    std::error_code ec;
    if (!fs::exists(outboxPath, ec)) return std::nullopt;

    AdvisoryFileLock lock(outboxPath);
    if (!fs::exists(outboxPath, ec)) return std::nullopt;
    json root;
    {
        std::ifstream in(outboxPath, std::ios::binary);
        if (!in) {
            throw std::runtime_error("Cannot read " + outboxPath.u8string() + ". Check its permissions.");
        }
        try {
            root = parseBoundedJson(in);
        } catch (const std::exception& e) {
            throw std::runtime_error(outboxPath.u8string() + " is not valid JSON: " + e.what() +
                                     ". Delete it to drop waiting automation deliveries.");
        }
    }
    if (!root.is_object() || !root.contains("deliveries") || !root["deliveries"].is_array()) {
        throw std::runtime_error(outboxPath.u8string() +
                                 " is not usable: expected a JSON object with a 'deliveries' list.");
    }

    json kept = json::array();
    std::optional<Automation> dropped;
    for (const auto& entry : root["deliveries"]) {
        if (!dropped && entry.is_object() && entry.value("id", std::string()) == deliveryId) {
            Automation a;
            a.id = "waiting:" + deliveryId;
            a.name = entry.value("name", deliveryId);
            a.kind = "waiting";
            dropped = a;
            continue;
        }
        kept.push_back(entry);
    }
    if (dropped) {
        writeJsonAtomic(outboxPath, json{{"deliveries", kept}});
    }
    return dropped;
}

std::optional<Automation> AutomationStore::dropWaitingByName(const std::string& storePath, const std::string& name) {
    const std::string lowered = gaia::detail::lowerAscii(gaia::detail::trim(name));
    if (lowered.empty()) return std::nullopt;
    const fs::path outboxPath = fs::u8path(storePath).parent_path() / "outbox.json";
    std::error_code ec;
    if (!fs::exists(outboxPath, ec)) return std::nullopt;

    AdvisoryFileLock lock(outboxPath);
    if (!fs::exists(outboxPath, ec)) return std::nullopt;
    json root;
    {
        std::ifstream in(outboxPath, std::ios::binary);
        if (!in) {
            throw std::runtime_error("Cannot read " + outboxPath.u8string() + ". Check its permissions.");
        }
        try {
            root = parseBoundedJson(in);
        } catch (const std::exception& e) {
            throw std::runtime_error(outboxPath.u8string() + " is not valid JSON: " + e.what() +
                                     ". Delete it to drop waiting automation deliveries.");
        }
    }
    if (!root.is_object() || !root.contains("deliveries") || !root["deliveries"].is_array()) {
        throw std::runtime_error(outboxPath.u8string() +
                                 " is not usable: expected a JSON object with a 'deliveries' list.");
    }

    json kept = json::array();
    std::optional<Automation> firstDropped;
    bool anyDropped = false;
    for (const auto& entry : root["deliveries"]) {
        if (entry.is_object() && !entry.value("automation_id", std::string()).empty() &&
            gaia::detail::lowerAscii(entry.value("name", std::string())) == lowered) {
            if (!firstDropped) {
                Automation a;
                a.id = "waiting:" + entry.value("id", std::string());
                a.name = entry.value("name", gaia::detail::trim(name));
                a.kind = "waiting";
                firstDropped = a;
            }
            anyDropped = true;
            continue;
        }
        kept.push_back(entry);
    }
    if (anyDropped) {
        writeJsonAtomic(outboxPath, json{{"deliveries", kept}});
    }
    return firstDropped;
}

std::vector<Automation> AutomationStore::list() const {
    const fs::path target = fs::u8path(resolvePath());
    AdvisoryFileLock lock(target);
    return loadUnlocked(target);
}

namespace {

// Only suggest a date for one weekday with a clock time. A range of
// days, a duration or an explicit date already has different semantics.
// This is advice for a rejected request, never a schedule or an approval.
std::string nextDateHint(const std::string& days, const std::string& at, double now) {
    static const std::regex single(
        R"(^(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)$)",
        std::regex::icase);
    if (!std::regex_match(days, single)) return {};
    const auto clock = parseLocalClock(at);
    if (!clock || !clock->day.empty()) return {};

    const double next = AutomationStore::onAllowedDay(now, 86400, AutomationStore::parseDays(days));
    auto wall = toLocalTm(static_cast<std::time_t>(std::floor(next)));
    const int weekday = wall.tm_wday;
    // A spring-forward gap has no valid local instant. At a fall-back
    // fold both daylight and standard time can produce this same clock
    // reading. Ask before advancing a week or choosing either instant.
    const auto resolve = [&]() -> std::optional<std::time_t> {
        wall.tm_hour = clock->hour;
        wall.tm_min = clock->minute;
        wall.tm_sec = 0;
        wall.tm_isdst = -1;
        const auto when = std::mktime(&wall);
        if (when == static_cast<std::time_t>(-1) || wall.tm_wday != weekday ||
            wall.tm_hour != clock->hour || wall.tm_min != clock->minute) return {};
        auto other = wall;
        other.tm_isdst = wall.tm_isdst > 0 ? 0 : 1;
        const auto alternative = std::mktime(&other);
        if (alternative != static_cast<std::time_t>(-1) && alternative != when) {
            const auto roundTrip = toLocalTm(alternative);
            if (roundTrip.tm_year == wall.tm_year && roundTrip.tm_yday == wall.tm_yday &&
                roundTrip.tm_hour == wall.tm_hour && roundTrip.tm_min == wall.tm_min) return {};
        }
        return when;
    };
    auto when = resolve();
    if (when && static_cast<double>(*when) <= now) {
        wall.tm_mday += 7;
        when = resolve();
    }
    if (!when || static_cast<double>(*when) <= now) return "Check the local time with the user before choosing a date. ";
    char stamp[32];
    if (!std::strftime(stamp, sizeof(stamp), "%Y-%m-%dT%H:%M", &wall)) {
        throw std::invalid_argument("Cannot format the local date for this reminder.");
    }
    return std::string("If the user means the next occurrence only, use at='") + stamp + "'. ";
}

// A preview may validate the proposed schedule, but only the approved call
// can run a trigger check or write a reminder. Recompute relative times then.
Automation proposedAutomation(const AutomationStore::CreateRequest& req, double now) {
    const std::string name = gaia::detail::trim(req.name);
    const std::string prompt = gaia::detail::trim(req.prompt);
    const std::string say = gaia::detail::trim(req.say);
    const std::string every = gaia::detail::trim(req.every);
    const std::string at = gaia::detail::trim(req.at);
    const std::string check = gaia::detail::trim(req.check);
    const std::string quiet = gaia::detail::trim(req.quiet);
    const std::string days = gaia::detail::trim(req.days);

    if (name.empty()) {
        throw std::invalid_argument("name is empty; give it a short name.");
    }
    // A day name can mean a specific date or a recurring schedule.
    // Dropping the day but keeping a bare clock time can fire too early.
    constexpr const char* oneTimeText =
        "For a one-time reminder, keep 'name', omit 'days' and 'every'. Put the requested local date and time "
        "in 'at' (YYYY-MM-DDTHH:MM) and the message in 'say'. ";
    constexpr const char* repeatText =
        "Leave out 'say' and pass 'prompt'. For a reminder, use 'Reply only: ' followed by the message.";
    if (every.empty() && !days.empty()) {
        const auto date = nextDateHint(days, at, now);
        if (!date.empty()) {
            // A single named day is not a request for a weekly reminder.
            // End with the one-time repair so the retry keeps the date.
            throw std::invalid_argument(
                std::string("'days' requires 'every'. For a repeat, the user must ask for repetition "
                            "(for example, 'every Friday'). Only then keep the days and time, use the "
                            "requested interval ('1d' for once per selected day). ") +
                repeatText + " A day and time alone mean one date. Do not add a repeat. " + oneTimeText + date);
        }
        throw std::invalid_argument(
            std::string("'days' requires 'every'. ") + oneTimeText +
            "For a repeat, keep the days and time. To run once on each selected day, add every='1d'. "
            "For other intervals use the requested interval. " + repeatText);
    }
    if (every.empty() && at.empty()) {
        throw std::invalid_argument(
            "Say when: pass 'at' for once (10m, 17:30, 5pm, tomorrow 9am), 'every' to repeat, "
            "or both for a repeat that starts at a set time (every='1d', at='8am').");
    }
    if (every.empty()) checkReminderOptions(quiet);
    if (!quiet.empty()) AutomationStore::parseQuiet(quiet);

    Automation item;
    item.name = name;
    item.createdAt = now;
    item.sessionId = req.sessionId;
    if (!at.empty() && every.empty()) {
        if (!check.empty() || req.alert) {
            throw std::invalid_argument("A trigger or alert repeats; pass 'every'.");
        }
        if (prompt.empty() && say.empty()) {
            throw std::invalid_argument("A reminder needs its message: put what the user will read in 'say'.");
        }
        item.kind = kKindReminder;
        item.prompt = prompt;
        item.say = say;
        item.everySeconds = 0;
        item.nextAt = AutomationStore::parseWhen(at, now);
    } else {
        const std::int64_t seconds = AutomationStore::parseInterval(every);
        if (!say.empty()) {
            throw std::invalid_argument(std::string("For a repeat, keep 'every'. ") + repeatText);
        }
        if (prompt.empty()) {
            throw std::invalid_argument(std::string("A repeat needs a prompt. ") + repeatText);
        }
        if (!check.empty() && req.alert) {
            throw std::invalid_argument("Use 'check' or 'alert', not both.");
        }
        if (!check.empty()) {
            AutomationStore::validateCheckCommand(check);
            item.kind = kKindTrigger;
        } else {
            item.kind = req.alert ? kKindAlert : kKindSummary;
        }
        item.prompt = prompt;
        item.everySeconds = seconds;
        item.check = check;
        item.quiet = quiet;
        if (!days.empty()) item.days = AutomationStore::parseDays(days);
        if (!at.empty()) {
            item.nextAt = AutomationStore::parseWhen(at, now);
        } else {
            item.nextAt = now + static_cast<double>(item.kind == kKindAlert ? 60 : seconds);
        }
        item.nextAt = AutomationStore::onAllowedDay(item.nextAt, seconds, item.days);
    }
    return item;
}

}  // namespace

Automation AutomationStore::create(const CreateRequest& req, double nowEpoch) const {
    const double now = nowEpoch > 0.0 ? nowEpoch : nowSeconds();
    Automation item = proposedAutomation(req, now);

    // Try the trigger check outside the file lock so broken checks fail on the spot and record a baseline.
    if (!item.check.empty()) {
        const CheckResult trial = executeTrialCheck(item.check);
        if (!trial.ok) {
            throw std::invalid_argument("The check failed when tried: " + trial.output);
        }
        item.lastOutput = trial.output;
        item.checked = true;
    }

    const fs::path target = fs::u8path(resolvePath());
    AdvisoryFileLock lock(target);
    auto items = loadUnlocked(target);
    if (static_cast<int>(items.size()) >= kMaxAutomations) {
        throw std::invalid_argument("You already have " + std::to_string(kMaxAutomations) +
                                    " automations. List them and remove one first.");
    }
    const std::string lowered = gaia::detail::lowerAscii(item.name);
    for (const auto& existing : items) {
        if (gaia::detail::lowerAscii(existing.name) == lowered) {
            throw std::invalid_argument("An automation is already called '" + item.name +
                                        "'. Pick another name, or edit that one.");
        }
    }
    item.id = randomHex(8);
    items.push_back(item);
    saveUnlocked(target, items);
    return item;
}

Automation AutomationStore::edit(const EditRequest& req, double nowEpoch) const {
    const double now = nowEpoch > 0.0 ? nowEpoch : nowSeconds();
    const fs::path target = fs::u8path(resolvePath());

    // Run any replacement trigger check outside the store lock after verifying the target is a trigger.
    std::optional<std::string> newCheck;
    std::string newBaseline;
    if (req.check.has_value()) {
        {
            AdvisoryFileLock lock(target);
            const auto items = loadUnlocked(target);
            const int idx = findIndex(items, req.ref);
            if (idx < 0) throw missingError(req.ref, items);
            if (items[static_cast<size_t>(idx)].kind != kKindTrigger) {
                throw std::invalid_argument("Only a trigger has a 'check'.");
            }
        }
        const std::string c = gaia::detail::trim(*req.check);
        const CheckResult trial = executeTrialCheck(c);
        if (!trial.ok) {
            throw std::invalid_argument("The check failed when tried: " + trial.output);
        }
        newCheck = c;
        newBaseline = trial.output;
    }

    AdvisoryFileLock lock(target);
    auto items = loadUnlocked(target);
    const int idx = findIndex(items, req.ref);
    if (idx < 0) throw missingError(req.ref, items);

    Automation updated = items[static_cast<size_t>(idx)];
    bool changed = false;

    if (req.name.has_value()) {
        const std::string newName = gaia::detail::trim(*req.name);
        if (newName.empty()) throw std::invalid_argument("name is empty; give the new name.");
        const std::string lowered = gaia::detail::lowerAscii(newName);
        for (size_t i = 0; i < items.size(); ++i) {
            if (static_cast<int>(i) != idx && gaia::detail::lowerAscii(items[i].name) == lowered) {
                throw std::invalid_argument("An automation is already called '" + newName + "'.");
            }
        }
        updated.name = newName;
        changed = true;
    }
    if (req.prompt.has_value()) {
        const std::string p = gaia::detail::trim(*req.prompt);
        if (p.empty() && updated.say.empty()) {
            throw std::invalid_argument("prompt is empty; say what GAIA should do.");
        }
        updated.prompt = p;
        changed = true;
    }
    if (req.say.has_value()) {
        const std::string s = gaia::detail::trim(*req.say);
        if (updated.repeats() || (s.empty() && updated.prompt.empty())) {
            throw std::invalid_argument("'say' is a one-time reminder's text.");
        }
        updated.say = s;
        changed = true;
    }
    if (req.every.has_value() && !gaia::detail::trim(*req.every).empty()) {
        if (!updated.repeats()) {
            throw std::invalid_argument("A one-time reminder takes 'at', not 'every'.");
        }
        updated.everySeconds = parseInterval(*req.every);
        if (updated.nextAt <= now) updated.nextAt = now + static_cast<double>(updated.everySeconds);
        changed = true;
    }
    if (req.at.has_value() && !gaia::detail::trim(*req.at).empty()) {
        updated.nextAt = parseWhen(*req.at, now);
        changed = true;
    }
    if (newCheck.has_value()) {
        if (updated.kind != kKindTrigger) {
            throw std::invalid_argument("Only a trigger has a 'check'.");
        }
        updated.check = *newCheck;
        updated.lastOutput = newBaseline;
        updated.checked = true;
        updated.failures = 0;
        changed = true;
    }
    if (!updated.repeats()) checkReminderOptions(req.quiet.value_or(""), req.days.has_value());
    if (req.quiet.has_value()) {
        const std::string q = gaia::detail::trim(*req.quiet);
        if (!q.empty()) parseQuiet(q);
        updated.quiet = q;
        changed = true;
    }
    if (req.days.has_value()) {
        const std::string d = gaia::detail::trim(*req.days);
        updated.days = d.empty() ? "" : parseDays(d);
        changed = true;
    }
    if (!changed) {
        throw std::invalid_argument("Nothing to change; pass at least one field to update.");
    }
    if (updated.repeats() && (req.every.has_value() || req.at.has_value() || req.days.has_value())) {
        updated.nextAt = onAllowedDay(updated.nextAt, updated.everySeconds, updated.days);
    }

    items[static_cast<size_t>(idx)] = updated;
    saveUnlocked(target, items);
    return updated;
}

Automation AutomationStore::setPaused(const std::string& ref, bool paused) const {
    const std::string storePath = resolvePath();
    const fs::path target = fs::u8path(storePath);
    Automation updated;
    {
        AdvisoryFileLock lock(target);
        auto items = loadUnlocked(target);
        const int idx = findIndex(items, ref);
        if (idx < 0) throw missingError(ref, items);
        items[static_cast<size_t>(idx)].paused = paused;
        updated = items[static_cast<size_t>(idx)];
        saveUnlocked(target, items);
    }
    if (paused) dropWaitingFor(storePath, updated.id);
    return updated;
}

Automation AutomationStore::remove(const std::string& ref) const {
    const std::string storePath = resolvePath();
    const std::string trimmedRef = gaia::detail::trim(ref);
    if (trimmedRef.rfind("waiting:", 0) == 0) {
        const auto dropped = dropWaitingById(storePath, trimmedRef.substr(8));
        if (!dropped) {
            throw std::invalid_argument("Nothing is waiting as '" + trimmedRef +
                                        "'; it was delivered or removed. List again to see what is left.");
        }
        return *dropped;
    }
    const fs::path target = fs::u8path(storePath);
    Automation removed;
    std::optional<std::invalid_argument> notFound;
    {
        AdvisoryFileLock lock(target);
        auto items = loadUnlocked(target);
        const int idx = findIndex(items, trimmedRef);
        if (idx < 0) {
            notFound = missingError(trimmedRef, items);
        } else {
            removed = items[static_cast<size_t>(idx)];
            items.erase(items.begin() + idx);
            saveUnlocked(target, items);
        }
    }
    if (notFound) {
        // A reminder that already ran is gone from the store; only its undelivered message waits.
        if (const auto dropped = dropWaitingByName(storePath, trimmedRef)) {
            return *dropped;
        }
        throw *notFound;
    }
    dropWaitingFor(storePath, removed.id);
    return removed;
}

json AutomationStore::describe(const Automation& item) {
    json out = {
        {"id", item.id},
        {"name", item.name},
        {"kind", item.kind},
        {"status", item.paused ? "paused" : "active"},
        {"next", formatLocalTime(item.nextAt)},
    };
    if (item.repeats()) out["every"] = formatInterval(item.everySeconds);
    if (!item.quiet.empty()) out["quiet_hours"] = item.quiet;
    if (!item.days.empty()) out["days"] = item.days;
    if (!item.say.empty()) out["says"] = item.say;
    if (!item.prompt.empty()) out["prompt"] = item.prompt;
    if (!item.check.empty()) out["check"] = item.check;
    if (item.failures > 0) out["failing_checks"] = item.failures;
    return out;
}

namespace {

AutomationStore::CreateRequest createRequestFromArgs(const json& a) {
    AutomationStore::CreateRequest req;
    req.name = a.value("name", std::string());
    req.at = a.value("at", std::string());
    req.every = a.value("every", std::string());
    req.say = a.value("say", std::string());
    req.prompt = a.value("prompt", std::string());
    req.alert = a.value("alert", false);
    req.check = a.value("check", std::string());
    req.quiet = a.value("quiet", std::string());
    req.days = a.value("days", std::string());
    return req;
}

// Reject unknown fields before approval. An edit must not apply only the parts we recognize.
json checkedAutomationArgs(const std::vector<ToolParameter>& params, const json& args) {
    const auto declares = [&params](const std::string& key) {
        return std::any_of(params.begin(), params.end(), [&key](const auto& p) { return p.name == key; });
    };
    if (args.is_object()) {
        for (const auto& [key, value] : args.items()) {
            if (!declares(key)) {
                const char* hint = declares("say") ? "The message the user will read goes in 'say', and instructions for "
                                                     "GAIA go in 'prompt'."
                                                   : "Pass only 'ref'.";
                throw std::invalid_argument("there is no '" + key + "'. " + hint);
            }
        }
    }
    json checked = ToolRegistry::coerceArgsToSchema(params, args);
    const std::string invalid = ToolRegistry::validateArgsAgainstSchema(params, checked);
    if (!invalid.empty()) throw std::invalid_argument(invalid);
    return checked;
}

}  // namespace

void AutomationStore::registerTools(ToolRegistry& registry) {
    // A ref that names no automation fails before the user is asked to approve it.
    const auto knownRef = [this](const std::vector<ToolParameter>& params) -> ToolValidateCallback {
        return [this, params](const std::string&, const json& args) -> json {
            json checked = checkedAutomationArgs(params, args);
            const std::string ref = checked.value("ref", std::string());
            std::vector<Automation> items;
            try {
                items = this->list();
            } catch (const std::exception& e) {
                throw std::invalid_argument(std::string("The automations could not be read: ") + e.what());
            }
            const int idx = findIndex(items, ref);
            if (idx < 0) throw missingError(ref, items);
            if (!items[static_cast<size_t>(idx)].repeats()) {
                checkReminderOptions(checked.value("quiet", std::string()), checked.contains("days"));
            }
            return checked;
        };
    };

    ToolInfo listTool;
    listTool.name = "list_automations";
    listTool.description =
        "List all scheduled reminders, summaries, alerts and triggers currently configured in GAIA.";
    listTool.policy = ToolPolicy::ALLOW;
    listTool.usesWorkingFolder = false;
    listTool.callback = [this](const json&) -> json {
        try {
            const auto items = this->list();
            json arr = json::array();
            for (const auto& item : items) arr.push_back(describe(item));
            return {{"status", "success"}, {"automations", arr}, {"count", arr.size()}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    registry.registerTool(std::move(listTool));

    ToolInfo createTool;
    createTool.name = "create_automation";
    createTool.description =
        "Set a reminder, summary, alert or trigger. One time needs name, at, say. Repeats need name, every, prompt.";
    createTool.parameters = {
        {"name", ToolParamType::STRING, true, "Short name in the user's words, e.g. 'Call Sam'."},
        {"at", ToolParamType::STRING, false,
         "When, e.g. '10m', '5pm', 'tomorrow 9am' or '2026-12-01T09:00'. With every: the time of day."},
        {"every", ToolParamType::STRING, false,
         "Interval of '5m' or more, e.g. '2h'. Use '1d' for once a day."},
        {"say", ToolParamType::STRING, false,
         "One-time message in the user's words. For repeats omit say and use prompt."},
        {"prompt", ToolParamType::STRING, false,
         "Required with every. Self-contained instructions for GAIA."},
        {"alert", ToolParamType::BOOLEAN, false, "With every: true to stay silent unless something needs attention."},
        {"check", ToolParamType::STRING, false,
         "With every: a read-only GitHub/CI command; GAIA acts only when its output changes."},
        {"quiet", ToolParamType::STRING, false, "With every: stay silent '22:00-07:00'."},
        {"days", ToolParamType::STRING, false,
         "Once each weekday uses \"every\":\"1d\", \"days\":\"mon-fri\" and prompt. Also accepts 'mon,wed'."},
    };
    createTool.validateArgs = [params = createTool.parameters](const std::string&, const json& args) -> json {
        json checked = checkedAutomationArgs(params, args);
        (void)proposedAutomation(createRequestFromArgs(checked), nowSeconds());
        return checked;
    };
    createTool.policy = ToolPolicy::CONFIRM;
    createTool.allowAlways = false;
    createTool.callback = [this](const json& a) -> json {
        try {
            CreateRequest req = createRequestFromArgs(a);
            req.sessionId = this->chatSession_;
            const double now = nowSeconds();
            const Automation created = this->create(req, now);
            const Places places{this->reachesDesktopApp(), this->reachesDiscord(), this->reachesSlack()};
            return {
                {"status", "success"},
                {"automation", describe(created)},
                {"message", creationMessage(created, now, places)},
                {"discord", places.discord},
                {"slack", places.slack},
                {"desktop_app", places.app},
            };
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    registry.registerTool(std::move(createTool));

    ToolInfo editTool;
    editTool.name = "edit_automation";
    editTool.description =
        "Edit an existing automation or reminder by its id or exact name. Pass only the fields to change. "
        "It changes automations only, never a file: edit files with the file tools.";
    editTool.parameters = {
        {"ref", ToolParamType::STRING, true, "The automation's id or exact name."},
        {"name", ToolParamType::STRING, false, "New name."},
        {"at", ToolParamType::STRING, false, "New fire time (or next time of day for a repeating automation)."},
        {"every", ToolParamType::STRING, false, "New repeat interval (repeating automations only, min '5m')."},
        {"say", ToolParamType::STRING, false, "New exact reminder text (one-time reminders only)."},
        {"prompt", ToolParamType::STRING, false, "New self-contained prompt."},
        {"check", ToolParamType::STRING, false, "New read-only check command (triggers only)."},
        {"quiet", ToolParamType::STRING, false, "Repeats: '22:00-07:00', or '' to clear."},
        {"days", ToolParamType::STRING, false, "New days like 'mon-fri', or '' to clear (repeating only)."},
    };
    editTool.policy = ToolPolicy::CONFIRM;
    editTool.allowAlways = false;
    editTool.callback = [this](const json& a) -> json {
        try {
            EditRequest req;
            req.ref = a.value("ref", std::string());
            auto optStr = [&](const char* key) -> std::optional<std::string> {
                if (a.contains(key) && a[key].is_string()) return a[key].get<std::string>();
                return std::nullopt;
            };
            req.name = optStr("name");
            req.at = optStr("at");
            req.every = optStr("every");
            req.say = optStr("say");
            req.prompt = optStr("prompt");
            req.check = optStr("check");
            req.quiet = optStr("quiet");
            req.days = optStr("days");
            const Automation updated = this->edit(req);
            return {
                {"status", "success"},
                {"automation", describe(updated)},
                {"message", "Updated '" + updated.name + "'."},
            };
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    editTool.validateArgs = knownRef(editTool.parameters);
    registry.registerTool(std::move(editTool));

    ToolInfo pauseTool;
    pauseTool.name = "pause_automation";
    pauseTool.description = "Pause an active automation or reminder by its id or exact name.";
    pauseTool.parameters = {{"ref", ToolParamType::STRING, true, "The automation's id or exact name."}};
    pauseTool.policy = ToolPolicy::CONFIRM;
    pauseTool.allowAlways = false;
    pauseTool.usesWorkingFolder = false;
    pauseTool.callback = [this](const json& a) -> json {
        try {
            const Automation updated = this->setPaused(a.value("ref", std::string()), true);
            return {
                {"status", "success"},
                {"automation", describe(updated)},
                {"message", "Paused '" + updated.name + "'."},
            };
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    pauseTool.validateArgs = knownRef(pauseTool.parameters);
    registry.registerTool(std::move(pauseTool));

    ToolInfo resumeTool;
    resumeTool.name = "resume_automation";
    resumeTool.description = "Resume a paused automation or reminder by its id or exact name.";
    resumeTool.parameters = {{"ref", ToolParamType::STRING, true, "The automation's id or exact name."}};
    resumeTool.policy = ToolPolicy::CONFIRM;
    resumeTool.allowAlways = false;
    resumeTool.usesWorkingFolder = false;
    resumeTool.callback = [this](const json& a) -> json {
        try {
            const Automation updated = this->setPaused(a.value("ref", std::string()), false);
            return {
                {"status", "success"},
                {"automation", describe(updated)},
                {"message", "Resumed '" + updated.name + "'."},
            };
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    resumeTool.validateArgs = knownRef(resumeTool.parameters);
    registry.registerTool(std::move(resumeTool));

    ToolInfo removeTool;
    removeTool.name = "remove_automation";
    removeTool.description = "Delete an automation or reminder permanently by its id or exact name.";
    removeTool.parameters = {{"ref", ToolParamType::STRING, true, "The automation's id or exact name."}};
    removeTool.policy = ToolPolicy::CONFIRM;
    removeTool.allowAlways = false;
    removeTool.usesWorkingFolder = false;
    removeTool.callback = [this](const json& a) -> json {
        try {
            const Automation removed = this->remove(a.value("ref", std::string()));
            const std::string msg = removed.kind == "waiting"
                                        ? "Dropped the waiting message from '" + removed.name + "'."
                                        : "Removed '" + removed.name + "'.";
            return {
                {"status", "success"},
                {"automation", describe(removed)},
                {"message", msg},
            };
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    // No knownRef here: a reminder that already ran is out of the list, yet its waiting message is removed by name.
    registry.registerTool(std::move(removeTool));
}

}  // namespace gaia
