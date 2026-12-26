// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "hardware_facts.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <exception>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <sstream>
#include <thread>
#include <vector>

#include "gaia/http_client.h"
#include "gaia/secure_random.h"
#include "path_utils.h"
#include "replace_file.h"
#include "server_url.h"

#ifdef _WIN32
#include "win_utf8.h"
#include <cfgmgr32.h>
#elif defined(__APPLE__)
#include <sys/sysctl.h>
#include <sys/types.h>
#endif

namespace gaia::hardware_facts {

namespace {

using Clock = std::chrono::steady_clock;

/// The parts of /system-info that only change with the hardware or Lemonade.
constexpr const char* kKeptKeys[] = {"OS Version", "Processor", "Physical Memory", "devices", "unavailable_recipes"};
/// Kept per backend: whether this PC can run it. Not its version or download.
constexpr const char* kKeptBackendKeys[] = {"state", "message"};

struct Request {
    Clock::time_point started = Clock::now();
    std::mutex mu;
    std::condition_variable cv;
    bool done = false;
    Clock::time_point ended;
    json info;
    std::exception_ptr error;
    bool unanswered = false;  // Lemonade took the request and sent nothing back
};

struct State {
    std::mutex mu;
    std::map<std::string, std::shared_ptr<Request>> requests;
    std::mutex fileMu;  // held across a read-modify-write of the facts file
    std::filesystem::path factsFileOverride;
    std::function<json()> pcOverride;
};

// Never destroyed: a request's thread can still be running when the process exits.
State& state() {
    static State* s = new State;
    return *s;
}

bool isUnanswered(const std::exception_ptr& error) {
    try {
        std::rethrow_exception(error);
    } catch (const HttpError& e) {
        return e.transport() == TransportFailure::Timeout;
    } catch (...) {
        return false;
    }
}

Clock::time_point after(Clock::time_point start, double seconds) {
    return start + std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double>(seconds));
}

bool waitUntil(Request& request, Clock::time_point deadline) {
    std::unique_lock<std::mutex> lock(request.mu);
    return request.cv.wait_until(lock, deadline, [&] { return request.done; });
}

void run(const std::shared_ptr<Request>& request, const std::string& url, const Fetch& fetch) {
    json info;
    std::exception_ptr error;
    try {
        info = fetch(kRequestTimeoutSec);
    } catch (...) {
        // Handed to every waiting caller, which throws it.
        error = std::current_exception();
    }
    const bool unanswered = error && isUnanswered(error);
    {
        std::lock_guard<std::mutex> lock(request->mu);
        request->info = info;
        request->error = error;
        request->unanswered = unanswered;
        request->ended = Clock::now();
        request->done = true;
    }
    request->cv.notify_all();
    if (!error) keep(url, info);
}

/// The request in flight for `url`, one that just went unanswered, or a new one.
std::shared_ptr<Request> joinOrStart(const std::string& url, const Fetch& fetch) {
    State& st = state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (const auto it = st.requests.find(url); it != st.requests.end()) {
        const std::shared_ptr<Request>& request = it->second;
        std::lock_guard<std::mutex> requestLock(request->mu);
        if (!request->done) return request;
        if (request->unanswered && Clock::now() < after(request->ended, kRetryAfterSec)) return request;
    }
    auto request = std::make_shared<Request>();
    st.requests[url] = request;
    std::thread([request, url, fetch] { run(request, url, fetch); }).detach();
    return request;
}

/// The settled answer, or nullopt when there is none to give and kept facts may stand in.
std::optional<Reading> settled(Request& request) {
    if (!request.error) return Reading{request.info, true};
    if (!request.unanswered) std::rethrow_exception(request.error);
    return std::nullopt;
}

// -- the kept facts -------------------------------------------------------------

std::filesystem::path factsPath() {
    State& st = state();
    {
        std::lock_guard<std::mutex> lock(st.mu);
        if (!st.factsFileOverride.empty()) return st.factsFileOverride;
    }
    const std::string home = paths::gaiaHome();
    if (home.empty()) throw std::runtime_error("no home folder is set, so there is no GAIA folder");
    return std::filesystem::u8path(home) / "cache" / "lemonade-hardware.json";
}

json readFile(const std::filesystem::path& path) {
    std::error_code ec;
    if (!std::filesystem::exists(path, ec)) return json::object();
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        std::cerr << "[Lemonade] Ignoring unreadable " << path.u8string() << std::endl;
        return json::object();
    }
    json data = json::parse(in, nullptr, false);
    if (data.is_discarded()) {
        std::cerr << "[Lemonade] Ignoring unreadable " << path.u8string() << ": not JSON" << std::endl;
        return json::object();
    }
    return data.is_object() ? data : json::object();
}

void writeFile(const std::filesystem::path& path, const json& entries) {
    std::filesystem::create_directories(path.parent_path());
    std::filesystem::path tmp = path;
    tmp += ".tmp" + secureRandomHex(16);
    {
        std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
        out << entries.dump(2);
        if (!out) throw std::runtime_error("could not write " + tmp.u8string());
    }
    if (const std::string why = detail::replaceFile(tmp, path); !why.empty()) {
        throw std::runtime_error("could not replace " + path.u8string() + ": " + why);
    }
}

double ramTotalBytes() {
#ifdef _WIN32
    MEMORYSTATUSEX status{};
    status.dwLength = sizeof status;
    if (!GlobalMemoryStatusEx(&status)) throw std::runtime_error("Windows could not report the installed memory");
    return static_cast<double>(status.ullTotalPhys);
#elif defined(__APPLE__)
    uint64_t total = 0;
    size_t size = sizeof total;
    if (sysctlbyname("hw.memsize", &total, &size, nullptr, 0) != 0) {
        throw std::runtime_error("macOS could not report the installed memory");
    }
    return static_cast<double>(total);
#else
    std::ifstream meminfo("/proc/meminfo");
    for (std::string line; std::getline(meminfo, line);) {
        std::istringstream fields(line);
        std::string key;
        double kb = 0;
        if (fields >> key >> kb && key == "MemTotal:") return kb * 1024.0;
    }
    throw std::runtime_error("/proc/meminfo names no MemTotal");
#endif
}

/// The GPUs plugged in now, read without Lemonade. Empty on macOS.
std::vector<std::string> osGpus() {
    std::vector<std::string> found;
#ifdef _WIN32
    static const wchar_t kDisplayClass[] = L"{4d36e968-e325-11ce-bfc1-08002be10318}";
    constexpr ULONG kPresentInClass = CM_GETIDLIST_FILTER_PRESENT | CM_GETIDLIST_FILTER_CLASS;
    ULONG size = 0;
    CONFIGRET error = CM_Get_Device_ID_List_SizeW(&size, kDisplayClass, kPresentInClass);
    std::wstring ids(std::max<ULONG>(1, size), L'\0');
    if (error == CR_SUCCESS) error = CM_Get_Device_ID_ListW(kDisplayClass, &ids[0], size, kPresentInClass);
    if (error != CR_SUCCESS) {
        throw std::runtime_error("Windows could not list the display adapters (error " + std::to_string(error) + ")");
    }
    for (size_t start = 0; start < ids.size();) {
        const size_t end = ids.find(L'\0', start);
        const size_t stop = end == std::wstring::npos ? ids.size() : end;
        if (stop > start) {
            const std::string id = detail::narrow(ids.data() + start, stop - start);
            // PCI only: a USB monitor or remote desktop adds an adapter that is no GPU.
            if (id.size() >= 4 && detail::lowerAscii(id.substr(0, 4)) == "pci\\") found.push_back(id);
        }
        start = stop + 1;
    }
#else
    std::error_code ec;
    for (std::filesystem::directory_iterator it("/sys/class/drm", ec), end; !ec && it != end; it.increment(ec)) {
        const std::string name = it->path().filename().string();
        if (name.size() < 5 || name.rfind("card", 0) != 0 || !std::isdigit(static_cast<unsigned char>(name[4]))) {
            continue;
        }
        std::ifstream vendor(it->path() / "device" / "vendor"), device(it->path() / "device" / "device");
        std::string v, d;
        // A connector or a virtual card names no PCI device.
        if (!(vendor >> v) || !(device >> d)) continue;
        found.push_back(v + ":" + d);
    }
#endif
    std::sort(found.begin(), found.end());
    return found;
}

bool samePc(const json& kept, const json& now) {
    if (!kept.is_object() || !now.is_object()) return false;
    const auto keptRam = kept.find("ram_gb");
    if (keptRam == kept.end() || !keptRam->is_number()) return false;
    return std::fabs(keptRam->get<double>() - now.at("ram_gb").get<double>()) < 0.01 &&
           kept.value("gpus", json()) == now.at("gpus");
}

/// The entry kept for `url`: its own, else one for the same server written under another spelling.
const json* entryFor(const json& entries, const std::string& url) {
    if (const auto it = entries.find(url); it != entries.end()) return &*it;
    const ServerIdentity wanted = parseServerIdentity(url);
    for (const auto& [key, entry] : entries.items()) {
        const ServerIdentity id = parseServerIdentity(key);
        if (id.valid && wanted.valid && id.scheme == wanted.scheme && id.host == wanted.host &&
            id.port == wanted.port && id.path == wanted.path) {
            return &entry;
        }
    }
    return nullptr;
}

/// Which engines run on this PC, without what an install or update changes.
json keptRecipes(const json& recipes) {
    json kept = json::object();
    if (!recipes.is_object()) return kept;
    for (const auto& [name, entry] : recipes.items()) {
        if (!entry.is_object()) continue;
        json out = json::object();
        for (const char* key : {"default_backend", "display_name"}) {
            const auto it = entry.find(key);
            if (it == entry.end() || it->is_null() || (it->is_string() && it->get<std::string>().empty()) ||
                (it->is_boolean() && !it->get<bool>())) {
                continue;
            }
            out[key] = *it;
        }
        if (const auto backends = entry.find("backends"); backends != entry.end() && backends->is_object()) {
            json kb = json::object();
            for (const auto& [backend, b] : backends->items()) {
                if (!b.is_object()) continue;
                json one = json::object();
                for (const char* key : kKeptBackendKeys) {
                    if (b.contains(key)) one[key] = b[key];
                }
                kb[backend] = one;
            }
            out["backends"] = kb;
        }
        kept[name] = out;
    }
    return kept;
}

}  // namespace

HardwareFactsUnavailable::HardwareFactsUnavailable()
    : std::runtime_error(
          "The model server is running but has not said what hardware this PC has. It looks up files online "
          "first, which is slow when the internet is not working. Try again in a minute, or reconnect to the "
          "internet once.") {}

Reading read(const std::string& url, const Fetch& fetch, std::optional<double> firstWaitSec) {
    const std::shared_ptr<Request> request = joinOrStart(url, fetch);
    if (waitUntil(*request, after(request->started, kLiveWaitSec))) {
        if (auto answer = settled(*request)) return *answer;
    }
    if (std::optional<json> kept = keptFacts(url)) {
        std::cerr << "[Lemonade] Lemonade has not answered /system-info; using the hardware it last reported "
                     "for this PC"
                  << std::endl;
        return Reading{*kept, false};
    }
    const double firstWait = firstWaitSec ? *firstWaitSec
                                          : (isLocalServerUrl(url) ? kFirstReadWaitSec : kRemoteReadWaitSec);
    if (waitUntil(*request, after(request->started, firstWait))) {
        if (auto answer = settled(*request)) return *answer;
    }
    throw HardwareFactsUnavailable();
}

json thisPc() {
    std::function<json()> pcOverride;
    {
        State& st = state();
        std::lock_guard<std::mutex> lock(st.mu);
        pcOverride = st.pcOverride;
    }
    if (pcOverride) return pcOverride();
    return {{"ram_gb", std::round(ramTotalBytes() / 1e8) / 10.0}, {"gpus", osGpus()}};
}

std::optional<json> keptFacts(const std::string& url) {
    if (!isLocalServerUrl(url)) return std::nullopt;
    json entries;
    json pc;
    try {
        std::lock_guard<std::mutex> lock(state().fileMu);
        entries = readFile(factsPath());
    } catch (const std::exception& e) {
        std::cerr << "[Lemonade] Not using the kept hardware facts: " << e.what() << std::endl;
        return std::nullopt;
    }
    const json* entry = entryFor(entries, url);
    if (!entry || !entry->is_object() || !entry->contains("info") || !(*entry)["info"].is_object()) {
        return std::nullopt;
    }
    try {
        pc = thisPc();
    } catch (const std::exception& e) {
        std::cerr << "[Lemonade] Not using the kept hardware facts: " << e.what() << std::endl;
        return std::nullopt;
    }
    if (!samePc(entry->value("pc", json()), pc)) {
        std::cerr << "[Lemonade] This PC's memory or GPUs changed; not using its kept hardware facts" << std::endl;
        return std::nullopt;
    }
    return (*entry)["info"];
}

void keep(const std::string& url, const json& info) {
    if (!isLocalServerUrl(url) || !info.is_object()) return;
    json facts = json::object();
    for (const char* key : kKeptKeys) {
        if (info.contains(key)) facts[key] = info[key];
    }
    if (facts.empty()) return;
    if (const auto recipes = info.find("recipes"); recipes != info.end()) {
        json kept = keptRecipes(*recipes);
        if (!kept.empty()) facts["recipes"] = std::move(kept);
    }
    try {
        json entry = {{"gaia", false}, {"pc", thisPc()}, {"info", std::move(facts)}};
        const std::filesystem::path path = factsPath();
        std::lock_guard<std::mutex> lock(state().fileMu);
        json entries = readFile(path);
        if (const auto it = entries.find(url); it != entries.end() && it->is_object()) {
            // gaiapy marks GAIA's own server, which it finds again on a new port.
            entry["gaia"] = it->value("gaia", false);
            if (*it == entry) return;
        }
        entries[url] = std::move(entry);
        writeFile(path, entries);
    } catch (const std::exception& e) {
        std::cerr << "[Lemonade] Could not save this PC's hardware facts: " << e.what() << std::endl;
    }
}

namespace testing {

void setFactsFile(const std::filesystem::path& file) {
    State& st = state();
    std::lock_guard<std::mutex> lock(st.mu);
    st.factsFileOverride = file;
}

void setThisPc(std::function<json()> pc) {
    State& st = state();
    std::lock_guard<std::mutex> lock(st.mu);
    st.pcOverride = std::move(pc);
}

}  // namespace testing

}  // namespace gaia::hardware_facts
