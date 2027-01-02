// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia_setup.h"

#include "gaia/agent.h"
#include "gaia/history_summary.h"
#include "gaia/http_client.h"
#include "gaia/json_utils.h"
#include "gaia/keyring.h"
#include "gaia/model_registry.h"
#include "path_utils.h"
#include "text_util.h"
#include "settings.h"

#include <algorithm>
#include <array>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <tuple>
#include <iostream>
#include <limits>
#include <optional>
#include <sstream>
#include <stdexcept>

#ifdef _WIN32
#include <io.h>
#include <windows.h>
#else
#include <signal.h>
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace gaia {

namespace {

constexpr const char* kStandardUrl = "http://localhost:13305/api/v1";
// Hybrid's cheap model when hybrid_cheap_model is unset (gaia.llm.hybrid.DEFAULT_CHEAP_MODEL).
constexpr const char* kHybridCheapModel = "amd.DeepSeek-V4.1-Flash";
// In the app GAIA is already open, so "Open GAIA" would send the user nowhere.
std::string startGaia(Surface surface) {
    return surface == Surface::App
               ? "Press Start the model server below, then send your message again."
               : "Open GAIA, or run `gaia daemon start`, then try again.";
}

fs::path userHome() {
    const std::string home = paths::homeDir();
    return home.empty() ? fs::path() : fs::u8path(home);
}

bool pidAlive(long long pid) {
    if (pid <= 0 || pid > 0x7fffffffLL) return false;
#ifdef _WIN32
    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (!process) return GetLastError() != ERROR_INVALID_PARAMETER;  // denied: it exists
    DWORD code = 0;
    const bool alive = !GetExitCodeProcess(process, &code) || code == STILL_ACTIVE;
    CloseHandle(process);
    return alive;
#else
    return !(kill(static_cast<pid_t>(pid), 0) != 0 && errno == ESRCH);
#endif
}

// A JSON object file, or an empty object when absent. Unreadable or
// malformed files are named, never skipped: a quiet skip would run another model.
json readJsonObject(const fs::path& path) {
    std::error_code ec;
    if (path.empty() || !fs::is_regular_file(path, ec)) return json::object();
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("Cannot read GAIA's settings at " + path.u8string() + ".");
    json j;
    try {
        j = parseBoundedJson(in);
    } catch (const std::exception& e) {
        throw std::runtime_error("GAIA's settings at " + path.u8string() + " are not valid JSON (" + e.what() +
                                 "). Fix or remove the file, or pass --model and --base-url.");
    }
    if (!j.is_object()) {
        throw std::runtime_error("GAIA's settings at " + path.u8string() +
                                 " must hold a JSON object. Fix or remove the file, or pass --model and --base-url.");
    }
    return j;
}

std::string stringSetting(const json& cfg, const char* key, const fs::path& path) {
    if (!cfg.contains(key) || cfg[key].is_null()) return "";
    if (!cfg[key].is_string()) {
        throw std::runtime_error("GAIA's settings at " + path.u8string() + ": \"" + key + "\" must be a string, got " +
                                 cfg[key].dump() + ". Fix it with `gaia config set " + key + " <value>`.");
    }
    return gaia::detail::trim(cfg[key].get<std::string>());
}

// Cloud models their provider is removing, and what takes over: RETIRED_MODELS in
// src/gaia/llm/retired_models.py, pinned by tests/unit/test_retired_models.py.
constexpr std::pair<const char*, const char*> kRetiredModels[] = {
    {"fireworks.deepseek-v4p1-flash", "fireworks.deepseek-v4p1-flash-1214"},
};

std::string replacementModel(const std::string& model) {
    const std::string path = "fireworks.accounts/fireworks/models/";
    const std::string key = model.rfind(path, 0) == 0 ? "fireworks." + model.substr(path.size()) : model;
    for (const auto& [old, next] : kRetiredModels) {
        if (key == old) return next;
    }
    return model;
}

// A bare origin gains /api/v1; an explicit path is kept (normalize_external_url).
std::string withApiPath(std::string url) {
    url = gaia::detail::trim(url);
    while (!url.empty() && url.back() == '/') url.pop_back();
    const size_t scheme = url.find("://");
    const size_t path = scheme == std::string::npos ? std::string::npos : url.find('/', scheme + 3);
    return path == std::string::npos ? url + "/api/v1" : url;
}

std::string portUrl(int port) { return "http://localhost:" + std::to_string(port) + "/api/v1"; }

// The smallest window GAIA offers for a model it has no entry for (context_choice.UNREGISTERED_MIN_CTX).
constexpr int kUnlistedMinWindow = 32768;

// `value` as a positive int, or 0.
int positiveInt(const json& j, const char* key) {
    const auto it = j.find(key);
    if (it == j.end() || !it->is_number_integer()) return 0;
    const long long n = it->get<long long>();
    return n > 0 && n <= (std::numeric_limits<int>::max)() ? static_cast<int>(n) : 0;
}

// GAIA_CTX_SIZE, or 0 when unset.
int pinnedWindow() {
    const std::string text = gaia::detail::trim(gaia::setting(Setting::GaiaCtxSize));
    if (text.empty()) return 0;
    size_t used = 0;
    int n = 0;
    try {
        n = std::stoi(text, &used);
    } catch (const std::exception&) {
        used = 0;  // not a number, or one too large
    }
    if (used != text.size() || n <= 0) {
        throw std::invalid_argument("GAIA_CTX_SIZE must be a positive whole number of tokens, got '" + text +
                                    "'. Fix or unset it.");
    }
    return n;
}

// The size saved for `modelId` in config.json's context_sizes, or 0.
int savedWindow(const std::string& modelId) {
    const fs::path path = gaiaConfigFile();
    const json cfg = readJsonObject(path);
    const auto sizes = cfg.find("context_sizes");
    if (sizes == cfg.end()) return 0;
    if (sizes->is_object()) {
        for (const auto& [name, size] : sizes->items()) {
            if (!modelIdsMatch(name, modelId)) continue;
            if (const int n = positiveInt(*sizes, name.c_str())) return n;
            throw std::invalid_argument("GAIA's settings at " + path.u8string() + ": the size for " + name +
                                        " in \"context_sizes\" must be a positive whole number of tokens, got " +
                                        size.dump() + ". Choose a size for it under Settings > Models.");
        }
        return 0;
    }
    throw std::invalid_argument("GAIA's settings at " + path.u8string() + ": \"context_sizes\" must map model ids to "
                                "a number of tokens. Fix it by hand, or delete the key to go back to automatic sizes.");
}

// What GAIA's probes learned about hosted models, where gaia.llm.gateway keeps it.
fs::path gatewayFile() {
    const std::string file = paths::normalize(paths::envValue("GAIA_GATEWAY_FILE"));
    if (!file.empty()) return fs::u8path(file);
    for (const char* var : {"GAIA_CONFIG_DIR", "GAIA_HOME"}) {
        const std::string dir = paths::normalize(paths::envValue(var));
        if (!dir.empty()) return fs::u8path(dir) / "gateway.json";
    }
    const fs::path user = userHome();
    return user.empty() ? fs::path() : user / ".gaia" / "gateway.json";
}

int portSetting(const json& j) {
    if (!j.is_object() || !j.contains("port") || !j["port"].is_number_integer()) return 0;
    const long long port = j["port"].get<long long>();
    return port >= 1 && port <= 65535 ? static_cast<int>(port) : 0;
}

bool gaiaServerInstalled(const fs::path& dir) {
    std::error_code ec;
    const fs::path dist = dir / "dist";
    if (!fs::is_directory(dist, ec)) return false;
    for (const auto& version : fs::directory_iterator(dist, ec)) {
        for (const char* name : {"lemond", "lemond.exe"}) {
            if (fs::is_regular_file(version.path() / name, ec)) return true;
        }
    }
    return false;
}

bool readsTerminal() {
#ifdef _WIN32
    return _isatty(_fileno(stdin)) && _isatty(_fileno(stderr));
#else
    return isatty(fileno(stdin)) && isatty(fileno(stderr));
#endif
}

// Nothing answered at `url`: the only case where starting GAIA is the remedy.
std::string unreachable(const std::string& url, const ServerOrigin& origin, std::string why,
                        Surface surface = Surface::Terminal) {
    // The transport's generic remedy would contradict the one given here.
    const size_t generic = why.find(". Check that the service is running");
    if (generic != std::string::npos) why.erase(generic);
    switch (origin.source) {
        case ServerSource::GaiaRunning:
            if (surface == Surface::App) {
                // The app's banner already names the problem; the address and socket error are for the log.
                std::cerr << "[gaiacpp] model server at " << url << " did not answer: " << why << std::endl;
                return kServerStoppedUnanswered + startGaia(surface);
            }
            return "GAIA's model server at " + url + " did not answer (" + why + "). " + startGaia(surface);
        case ServerSource::GaiaStopped:
            return "GAIA's model server isn't running (it last ran at " + url + "). " + startGaia(surface);
        case ServerSource::Default:
            return "No model server answered at " + url + " (" + why +
                   "), and GAIA's own model server isn't set up for this user (nothing in " + origin.label +
                   (origin.envUrlOverridden
                        ? "). LEMONADE_BASE_URL was not used: GAIA_LEMONADE_EMBEDDED=1 marks it as GAIA's own "
                          "export, which follows the server recorded under GAIA_HOME. Unset "
                          "GAIA_LEMONADE_EMBEDDED to use LEMONADE_BASE_URL, or set GAIA_HOME to the one that "
                          "started that server."
                        : "). Run `gaia init` to set GAIA up, or pass --base-url (or set LEMONADE_BASE_URL) to a "
                          "model server that is running.");
        default:
            return "The model server at " + url + ", set by " + origin.label + ", did not answer (" + why +
                   "). Check that it is running and that the address is right.";
    }
}

// Other OpenAI-compatible servers have no Lemonade catalog or health check to read.
bool isLemonadeUrl(const std::string& url) {
    const std::string suffix = "/api/v1";
    return url.size() >= suffix.size() && url.compare(url.size() - suffix.size(), suffix.size(), suffix) == 0;
}

std::string addressFrom(const ServerOrigin& origin) {
    switch (origin.source) {
        case ServerSource::GaiaRunning:
            return "GAIA's record of its running model server in " + origin.label;
        case ServerSource::Default:
            return "Lemonade's standard port, used because nothing names a model server and GAIA's own "
                   "isn't set up in " + origin.label;
        default:
            return origin.label;
    }
}

// One line of a reply body, short enough for an error.
std::string bodyText(const std::string& body) {
    std::string out;
    for (const char c : gaia::detail::trim(body)) {
        if (out.size() >= 200) return out + "...";
        out += (c == '\n' || c == '\r' || c == '\t') ? ' ' : c;
    }
    return out;
}

// Something answered at `url`, so it is running: the key or the address is what to fix.
// `status` is 0 for a 2xx reply that isn't Lemonade's; `detail` is then what was wrong with it.
std::string answeredWrong(const std::string& url, const ServerOrigin& origin, int status,
                          const std::string& detail, Surface surface = Surface::Terminal) {
    const std::string body = bodyText(detail);
    const std::string said = status ? "HTTP " + std::to_string(status) + (body.empty() ? "" : ": " + body)
                                    : "a reply that is " + body;
    if (origin.source == ServerSource::GaiaStopped) {
        return "GAIA's model server isn't running, and another program answered at its last address " + url +
               " (" + said + "). " + startGaia(surface);
    }
    if (status == 401 || status == 403) {
        const std::string head = "The model server at " + url + " is running but answered " + said + ". ";
        if (origin.gaiaKey) {
            return head + "It refused GAIA's own key, so GAIA's record of its running server is out of date. "
                          "Run `gaia daemon restart`, then try again.";
        }
        if (origin.keyVar.empty()) {
            return head + "It needs a key and none was sent. Export GAIA_API_KEY with that server's key, or name "
                          "the variable that holds it with --api-key-env. The address came from " +
                   addressFrom(origin) + ".";
        }
        if (origin.source == ServerSource::GaiaRunning) {
            return head + "It refused the key in " + origin.keyVar +
                   ". That address is GAIA's own model server, and gaiacpp uses GAIA's key for it when no key "
                   "of yours is set: unset " + origin.keyVar +
                   ", or stop naming it with --api-key-env or apiKeyEnv, and try again.";
        }
        return head + "It refused the key in " + origin.keyVar + ". Set " + origin.keyVar +
               " to the key that server expects, or name another variable with --api-key-env. The address "
               "came from " + addressFrom(origin) + ".";
    }
    std::string fix;
    switch (origin.source) {
        case ServerSource::GaiaRunning:
            fix = "Run `gaia daemon restart` to restart GAIA's model server, then try again.";
            break;
        case ServerSource::Default:
            fix = "Run `gaia init` to set GAIA up, or pass --base-url with a Lemonade server's /api/v1 address.";
            break;
        default:
            fix = "Check that " + origin.label + " holds a Lemonade server's /api/v1 address.";
    }
    return "The address " + url + " answered, but not the way GAIA's model server (Lemonade) does: " + said +
           ". It came from " + addressFrom(origin) + ". " + fix;
}

// A failed request to the model server, told apart by whether anything answered.
std::string serverFailure(const std::string& url, const ServerOrigin& origin, const std::exception& e) {
    if (const auto* http = dynamic_cast<const HttpError*>(&e); http && http->status() != 0) {
        return answeredWrong(url, origin, http->status(), http->body());
    }
    if (dynamic_cast<const json::exception*>(&e)) return answeredWrong(url, origin, 0, "not JSON");
    return unreachable(url, origin, e.what());
}

// GB `model` downloads: GAIA's figure where Lemonade lists only what it loads.
double downloadGb(const std::string& model, const json* entry) {
    if (const double known = knownDownloadGb(model); known > 0) return known;
    if (!entry || !entry->contains("size") || !(*entry)["size"].is_number()) return 0;
    return (*entry)["size"].get<double>();
}

std::string sizeText(const std::string& model, const json* entry) {
    const double gb = downloadGb(model, entry);
    if (gb <= 0) return "";
    std::ostringstream s;
    s << " (" << std::fixed << std::setprecision(1) << gb << " GB)";
    return s.str();
}

uint64_t plannedBytes(const std::string& model, const json* entry) {
    const double gb = downloadGb(model, entry);
    return gb > 0 ? static_cast<uint64_t>(gb * 1e9) : 0;
}

// Draws a pull's progress on `out`: one bar redrawn in place on a terminal, else a line
// every 10%. Lemonade counts bytes per file, so the model's bytes are the files already
// finished plus the one in flight.
class DownloadProgress {
public:
    DownloadProgress(std::ostream& out, bool live, std::string model, uint64_t planned)
        : out_(out), live_(live), model_(std::move(model)), planned_(planned), total_(planned) {}
    ~DownloadProgress() { endLine(); }

    void operator()(const PullProgress& e) {
        const auto now = Clock::now();
        const bool first = !seen_;
        if (first) {
            seen_ = true;
            startedAt_ = now;
        } else if (e.file != file_) {
            finished_ += fileTotal_;
            fileTotal_ = 0;
        }
        file_ = e.file;
        fileTotal_ = (std::max)({fileTotal_, e.bytesTotal, e.bytesDownloaded});
        done_ = finished_ + e.bytesDownloaded;
        if (first) doneAtStart_ = done_;  // a resumed download starts part way
        const uint64_t whole = e.totalDownloadSize ? e.totalDownloadSize : planned_ ? planned_ : finished_ + fileTotal_;
        total_ = (std::max)(whole, done_);
        if (total_ == 0) return;
        const int percent = static_cast<int>(std::min<uint64_t>(100, done_ * 100 / total_));
        if (!live_) {
            if (percent < nextLog_) return;
            nextLog_ = (percent / kLogStep + 1) * kLogStep;
            out_ << "gaiacpp: downloading " << model_ << ": " << percent << "% (" << sizes() << ")\n" << std::flush;
            return;
        }
        if (lineOpen_ && now - drawnAt_ < kRedraw) return;
        drawnAt_ = now;
        draw(percent, now);
    }

    // The pull completed: show the full bar and end its line.
    void finish() {
        if (!lineOpen_) return;
        done_ = total_;
        draw(100, Clock::now());
        endLine();
    }

private:
    using Clock = std::chrono::steady_clock;
    static constexpr int kLogStep = 10;
    static constexpr int kBarWidth = 24;
    static constexpr auto kRedraw = std::chrono::milliseconds(200);

    std::string sizes() const {
        const bool gb = total_ >= 1000000000ull;
        const double unit = gb ? 1e9 : 1e6;
        std::ostringstream s;
        s << std::fixed << std::setprecision(1) << done_ / unit << " / " << total_ / unit << (gb ? " GB" : " MB");
        return s.str();
    }

    void draw(int percent, Clock::time_point now) {
        const int filled = kBarWidth * percent / 100;
        std::ostringstream s;
        s << "\r  [" << std::string(filled, '#') << std::string(kBarWidth - filled, '-') << "] " << std::setw(3)
          << percent << "%  " << sizes();
        const double secs = std::chrono::duration<double>(now - startedAt_).count();
        if (secs >= 1 && done_ > doneAtStart_) {
            s << "  " << std::fixed << std::setprecision(1) << (done_ - doneAtStart_) / secs / 1e6 << " MB/s";
        }
        std::string text = s.str();
        if (text.size() < 72) text.append(72 - text.size(), ' ');
        out_ << text << std::flush;
        lineOpen_ = true;
    }

    void endLine() {
        if (!lineOpen_) return;
        lineOpen_ = false;
        out_ << "\n" << std::flush;
    }

    std::ostream& out_;
    const bool live_;
    const std::string model_;
    const uint64_t planned_;
    uint64_t total_;
    uint64_t done_ = 0, doneAtStart_ = 0, finished_ = 0, fileTotal_ = 0;
    std::string file_;
    bool seen_ = false, lineOpen_ = false;
    int nextLog_ = kLogStep;
    Clock::time_point startedAt_, drawnAt_;
};

const json* catalogEntry(const json& catalog, const std::string& model) {
    if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) return nullptr;
    for (const auto& m : catalog["data"]) {
        if (m.is_object() && m.value("id", "") == model) return &m;
    }
    return nullptr;
}

// A server that ignores show_all lists only what is on disk.
bool onDisk(const json& entry) {
    return !entry.contains("downloaded") || entry.value("downloaded", false) == true;
}

// Downloads `model` once a person agreed: `yes`, or y to a question that gives its size.
// Otherwise throws and nothing is downloaded. `instead` is the other way out a refusal
// names ("--model with a model you have"), or "".
void downloadAfterYes(LemonadeClient& client, const std::string& model, const json* entry, bool yes,
                      const DownloadPrompt& prompt, const std::string& instead,
                      const std::string& checkpoint = "", const std::string& recipe = "") {
    const std::string size = sizeText(model, entry);
    if (!yes) {
        const std::string missing = model + " is not downloaded" + size;
        if (!prompt.interactive || !prompt.in || !prompt.err) {
            throw std::runtime_error(missing +
                                     ", and there is no terminal to ask whether to download it, so nothing "
                                     "was downloaded. Pass --yes to download it" +
                                     (instead.empty() ? "" : ", or " + instead) + ".");
        }
        *prompt.err << "gaiacpp: " << missing << ". Download it now? [y/N] " << std::flush;
        std::string answer;
        if (!std::getline(*prompt.in, answer)) *prompt.err << "\n";
        answer = gaia::detail::lowerAscii(gaia::detail::trim(answer));
        if (answer != "y" && answer != "yes") {
            throw std::runtime_error("Nothing was downloaded. Run the command again and answer y to download " +
                                     model +
                                     (instead.empty() ? ", or pass --yes to download without being asked."
                                                      : ", pass --yes to download without being asked, or pass " +
                                                            instead + "."));
        }
    }
    std::ostream& err = prompt.err ? *prompt.err : std::cerr;
    err << "gaiacpp: downloading " << model << size << ". Ctrl+C stops the download.\n" << std::flush;
    DownloadProgress progress(err, prompt.interactive, model, plannedBytes(model, entry));
    client.pullModel(model, checkpoint, recipe, [&progress](const PullProgress& e) { progress(e); });
    progress.finish();
}

}  // namespace

fs::path gaiaLemonadeDir() {
    const std::string home = paths::normalize(paths::envValue("GAIA_HOME"));
    if (!home.empty()) return fs::u8path(home) / "lemonade";
    const fs::path user = userHome();
    return user.empty() ? fs::path() : user / ".gaia" / "lemonade";
}

fs::path gaiaConfigFile() { return paths::configFile(); }

std::string modelSettingsKey(const std::string& model, const std::string& routedPick) {
    if (!routedPick.empty() && !model.empty() && fireworksModelId(routedPick) == model) return routedPick;
    return model;
}

int automaticReplyLimit(const AgentConfig& cfg, bool readSaved, const std::string& routedPick) {
    const auto key = modelSettingsKey(cfg.modelId, routedPick);
    if (readSaved) {
        if (const int chosen = savedReplyLimit(key)) return chosen;
    }
    const int window = cfg.servedWindow();
    if (window > 131072 && qualifiedFlashRoute(key)) return (std::min)(65536, window / 4);
    return localMaxOutputTokens(window);
}

int savedReplyLimit(const std::string& modelId) {
    const auto path = gaiaConfigFile();
    const auto doc = readJsonObject(path);
    const auto limits = doc.find("reply_token_limits");
    if (limits == doc.end()) return 0;
    if (!limits->is_object()) {
        throw std::invalid_argument("GAIA's settings at " + path.u8string() +
                                    " need a map of model IDs to token counts in reply_token_limits.");
    }
    for (const auto& [name, value] : limits->items()) {
        if (!modelIdsMatch(name, modelId)) continue;
        if (const int n = positiveInt(*limits, name.c_str())) return n;
        throw std::invalid_argument("Invalid reply_token_limits value for " + name + " in " + path.u8string() +
                                    ". Set a positive whole number of tokens or remove the entry.");
    }
    return 0;
}

bool historyCompactionEnabled() {
    if (const std::optional<bool> forced = history_summary::envOverride()) return *forced;
    const fs::path path = gaiaConfigFile();
    const json cfg = readJsonObject(path);
    const auto value = cfg.find("history_compaction");
    if (value == cfg.end() || value->is_null()) return true;
    if (!value->is_boolean()) {
        throw std::runtime_error("GAIA's settings at " + path.u8string() + ": \"history_compaction\" must be true or "
                                 "false, got " + value->dump() + ". Fix it with `gaia config set history_compaction "
                                 "true`, or turn Summarize long chats on or off under Settings > Memory.");
    }
    return value->get<bool>();
}

// Match machine_embedding_model() in gaia.agents.registry, including saved NPU installations.
std::string savedEmbeddingModel() {
    const fs::path path = gaiaConfigFile();
    const auto device = detail::lowerAscii(stringSetting(readJsonObject(path), "embedding_device", path));
    if (device == "npu") return "embed-gemma-300m-FLM";
    if (device.empty() || device == "auto" || device == "gpu") return "user.embeddinggemma-300m-GGUF";
    throw std::runtime_error("Unknown embedding_device in " + path.u8string() + ". Choose gpu, npu or auto.");
}

static std::string choiceKey(std::string id) {
    // Lemonade lists a user-added model with and without its "user." prefix.
    id = detail::lowerAscii(detail::trim(id));
    return id.rfind("user.", 0) == 0 ? id.substr(5) : id;
}

ChatSampling parseChatSampling(const json& sampling) {
    ChatSampling result;
    if (!sampling.is_object()) throw std::invalid_argument("sampling must be an object");
    for (const auto& item : sampling.items()) {
        const auto& key = item.key();
        const auto& value = item.value();
        if (key == "enable_thinking") {
            if (!value.is_boolean()) throw std::invalid_argument("sampling.enable_thinking must be true or false");
            result.enableThinking = value.get<bool>();
        } else if (key == "top_k") {
            if (!value.is_number_integer() || value.get<double>() < 0 ||
                value.get<double>() > (std::numeric_limits<int>::max)()) {
                throw std::invalid_argument("sampling.top_k must be a whole number from 0 to 2147483647");
            }
            result.topK = value.get<int>();
        } else {
            const auto number = [&](int limit = 0) {
                const double n = value.is_number() ? value.get<double>() : -1;
                if (!std::isfinite(n) || n < 0 || (limit && n > limit)) {
                    const std::string range = limit ? "from 0 to " + std::to_string(limit) : "at least 0";
                    throw std::invalid_argument("sampling." + key + " must be a number " + range);
                }
                return n;
            };
            if (key == "temperature") result.temperature = number(2);
            else if (key == "top_p") result.topP = number(1);
            else if (key == "min_p") result.minP = number(1);
            else if (key == "repeat_penalty") result.repeatPenalty = number();
            else throw std::invalid_argument("unknown sampling field: " + key);
        }
    }
    return result;
}

static std::string thinkingLevel(const json& cfg, const fs::path& path, const std::string& modelId) {
    const auto levels = cfg.find("thinking_levels");
    if (levels == cfg.end() || levels->is_null() || modelId.empty()) return "";
    const std::string fix = " Choose a thinking level under Settings > Models, or remove \"thinking_levels\" "
                            "from the file.";
    if (!levels->is_object()) {
        throw std::runtime_error("GAIA's settings at " + path.u8string() +
                                 ": \"thinking_levels\" must map model ids to a level." + fix);
    }
    for (const auto& [name, level] : levels->items()) {
        if (choiceKey(name) != choiceKey(modelId)) continue;
        if (!level.is_string() || gaia::detail::trim(level.get<std::string>()).empty() ||
            !validReasoningEffort(gaia::detail::trim(level.get<std::string>()))) {
            throw std::runtime_error("GAIA's settings at " + path.u8string() + ": the thinking level for " + name +
                                     " must be one word such as low or high, got " + level.dump() + "." + fix);
        }
        const std::string chosen = gaia::detail::trim(level.get<std::string>());
        const auto& taken = knownThinkingLevels(modelId);
        if (std::find(taken.begin(), taken.end(), chosen) == taken.end()) {
            std::string list;
            for (const auto& l : taken) list += (list.empty() ? "" : ", ") + l;
            throw std::runtime_error("The thinking level saved for " + name + " (\"" + chosen +
                                     "\") is not one it takes (" + (list.empty() ? "it offers no choice" : list) +
                                     "). Reset it, or choose another level, in Settings > Models.");
        }
        return chosen;
    }
    return "";
}

std::string savedThinkingLevel(const std::string& modelId) {
    const fs::path path = gaiaConfigFile();
    return thinkingLevel(readJsonObject(path), path, modelId);
}

std::string savedCloudEffort(const std::string& modelId) {
    const fs::path path = gaiaConfigFile();
    const json cfg = readJsonObject(path);
    const auto value = cfg.find("cloud_reasoning_effort");
    if (value == cfg.end()) return "";
    const std::string effort =
        value->is_string() ? gaia::detail::lowerAscii(gaia::detail::trim(value->get<std::string>())) : "";
    if (effort == "off") return "";
    if (effort != "low" && effort != "medium" && effort != "high") {
        throw std::invalid_argument("GAIA's settings at " + path.u8string() +
                                    ": \"cloud_reasoning_effort\" must be one of off, low, medium, high, got " +
                                    value->dump() + ". Run `gaia config set cloud_reasoning_effort off` to restore "
                                    "the default.");
    }
    const json gateway = readJsonObject(gatewayFile());
    const auto plain = gateway.find("no_reasoning_models");
    if (plain != gateway.end() && plain->is_array() &&
        std::find(plain->begin(), plain->end(), json(modelId)) != plain->end()) {
        return "";
    }
    return effort;
}

void applySavedEffort(AgentConfig& cfg, const std::function<bool()>& hosted, const std::string& routedPick) {
    const auto key = modelSettingsKey(cfg.modelId, routedPick);
    cfg.reasoningEffort = savedThinkingLevel(key);
    cfg.reasoningEffortOptional = false;
    if (!cfg.reasoningEffort.empty()) return;
    const std::string effort = savedCloudEffort(key);
    if (effort.empty() || !hosted()) return;
    cfg.reasoningEffort = effort;
    cfg.reasoningEffortOptional = true;
}

bool applyChatChoices(AgentConfig& cfg, const ChatLaunch& launch, const std::function<bool()>& hosted,
                      bool explicitTarget) {
    const fs::path path = gaiaConfigFile();
    const auto key = modelSettingsKey(cfg.modelId, launch.routedPick);
    json doc = json::object();
    try {
        doc = readJsonObject(path);
    } catch (const std::runtime_error& e) {
        // Naming both model and server is the documented way around an unreadable file.
        if (!explicitTarget) throw;
        std::cerr << "gaiacpp: cannot read saved chat settings: " << e.what() << '\n';
    }
    json choices = json::object();
    if (auto rows = doc.find("chat_sampling"); rows != doc.end()) {
        if (!rows->is_object()) throw std::invalid_argument(path.u8string() + ": chat_sampling must map model IDs to settings");
        for (const auto& [name, row] : rows->items()) {
            if (choiceKey(name) != choiceKey(key)) continue;
            if (!row.is_object()) throw std::invalid_argument(path.u8string() + ": chat_sampling for " + name + " must be an object");
            if (!hosted()) choices = row;
            break;
        }
    }
    const std::string before = cfg.reasoningEffort;
    const bool optional = cfg.reasoningEffortOptional;
    cfg.reasoningEffort = launch.effort;
    cfg.reasoningEffortOptional = false;
    if (launch.automaticThinking || !launch.effort.empty() || launch.sampling.contains("enable_thinking")) {
        choices.erase("enable_thinking");
        choices.erase("reasoning_effort");
    } else {
        cfg.reasoningEffort = thinkingLevel(doc, path, key);
        if (auto effort = choices.find("reasoning_effort"); effort != choices.end()) {
            const std::string level = effort->is_string() ? effort->get<std::string>() : "";
            if (!cfg.reasoningEffort.empty() || level.empty() || level == "auto" || !validReasoningEffort(level)) {
                throw std::invalid_argument("Invalid or conflicting thinking level for " + cfg.modelId +
                                            ". Reset it in Settings > Models.");
            }
            cfg.reasoningEffort = level;
            choices.erase(effort);
        }
        if (choices.contains("enable_thinking") && !cfg.reasoningEffort.empty()) {
            throw std::invalid_argument("Conflicting thinking settings for " + cfg.modelId + ". Reset them in Settings > Models.");
        }
        if (cfg.reasoningEffort.empty() && !choices.contains("enable_thinking") && doc.contains("cloud_reasoning_effort")) {
            const std::string effort = savedCloudEffort(key);
            if (!effort.empty() && hosted()) {
                cfg.reasoningEffort = effort;
                cfg.reasoningEffortOptional = true;
            }
        }
    }
    choices.update(launch.sampling);
    const auto previous = cfg.chatSampling;
    try {
        cfg.chatSampling = parseChatSampling(choices);
    } catch (const std::invalid_argument& e) {
        throw std::invalid_argument(path.u8string() + ": chat_sampling for " + cfg.modelId + ": " + e.what());
    }
    const auto fields = [](const ChatSampling& c) {
        return std::tie(c.temperature, c.topP, c.topK, c.minP, c.repeatPenalty, c.enableThinking);
    };
    return fields(previous) != fields(cfg.chatSampling) || before != cfg.reasoningEffort || optional != cfg.reasoningEffortOptional;
}

int localWindowFor(LemonadeClient& client, const std::string& modelId, int automatic) {
    const int listedFloor = knownMinContext(modelId);
    const int floor = listedFloor > 0 ? listedFloor : kUnlistedMinWindow;
    int chosen = pinnedWindow();
    const bool pinned = chosen > 0;
    if (!pinned) {
        chosen = savedWindow(modelId);
        if (chosen == 0) {
            const int cap = savedContextCap();
            return cap > 0 ? (std::min)(automatic, (std::max)(cap, floor)) : automatic;
        }
    }
    const std::optional<json> entry = catalogEntry(client, modelId);
    const bool listed = entry && entry->is_object();
    if (listed && entry->value("recipe", "") == "cloud") return automatic;
    if (!pinned && chosen < floor) {
        throw std::invalid_argument("The context size chosen for " + modelId + " (" + std::to_string(chosen) +
                                    " tokens) is below its " + std::to_string(floor) +
                                    "-token minimum. Choose another size, or Automatic, in Settings > Models.");
    }
    const int trained = listed ? positiveInt(*entry, "max_context_window") : 0;
    if (trained > 0 && chosen > trained) {
        std::cerr << "gaiacpp: " << modelId << " was trained for a window of " << trained << " tokens, so it runs at "
                  << "that instead of the " << chosen << (pinned ? " GAIA_CTX_SIZE asks for" : " chosen in Settings")
                  << ".\n";
        return trained;
    }
    return chosen;
}

GaiaServer runningGaiaServer() {
    GaiaServer s;
    s.lemonadeDir = gaiaLemonadeDir();
    std::error_code ec;
    if (!s.lemonadeDir.empty() && fs::is_regular_file(s.lemonadeDir / "state.json", ec)) {
        std::ifstream in(s.lemonadeDir / "state.json", std::ios::binary);
        const json state = parseBoundedJsonOrDiscarded(in);
        const int port = portSetting(state);
        // A server killed without `stop` leaves its record behind; that record is no server.
        const bool alive = !state.contains("pid") || !state["pid"].is_number_integer() ||
                           pidAlive(state["pid"].get<long long>());
        if (port && alive) {
            s.runningPort = port;
            if (state.contains("api_key") && state["api_key"].is_string()) {
                s.runningKey = gaia::detail::trim(state["api_key"].get<std::string>());
            }
        }
    }
    // GAIA's own export (env.sh) describes a server whose port and key move: follow the state.
    s.envKeyForeign = gaia::detail::trim(gaia::setting(gaia::Setting::LemonadeEmbedded)) == "1";
    return s;
}

namespace {

// The daemon's directory (instance.json, daemon.log), as src/gaia/daemon/paths.py finds it.
fs::path daemonHostDir() {
    const std::string override = paths::normalize(paths::envValue("GAIA_DAEMON_HOME"));
    if (!override.empty()) return fs::u8path(override);
    const std::string home = paths::normalize(paths::envValue("GAIA_HOME"));
    if (!home.empty()) return fs::u8path(home) / "host";
    const fs::path user = userHome();
    return user.empty() ? fs::path() : user / ".gaia" / "host";
}

// "1.4" -> 4; 0 when unreadable.
int apiMinor(const std::string& version) {
    const size_t dot = version.find('.');
    if (dot == std::string::npos) return 0;
    try {
        return std::stoi(version.substr(dot + 1));
    } catch (const std::exception&) {
        return 0;
    }
}

// The daemon detail can include a URL, terminal commands and the tail of a
// server log. Recognize its startup failures without copying that text to chat.
std::string appStartFailure(int status, const std::string& why) {
    const auto starts = [&](const char* prefix) { return why.rfind(prefix, 0) == 0; };
    const std::string setup = " Check Settings > Models > Setup.";
    if (starts("GAIA does not run its own Lemonade Server") || starts("LEMONADE_BASE_URL is set to") ||
        starts("GAIA is set to use your Lemonade Server at")) {
        return "GAIA is set to use a separate model server. Start that server or check Settings > Models > Setup.";
    }
    if (starts("GAIA's Lemonade Server is not installed") || starts("GAIA's Lemonade Server install is incomplete")) {
        return "The model server installation is missing or incomplete." + setup;
    }
    if (starts("Embedded Lemonade could not bind port")) {
        return "Another program is using the model server's port." + setup;
    }
    const std::string retry = " Wait a moment. " + startGaia(Surface::App);
    if (starts("lemond exited with code ") || starts("Embedded Lemonade exited immediately")) {
        return "The model server exited during startup." + retry;
    }
    if (starts("Embedded Lemonade did not answer") || starts("GAIA's Lemonade Server (pid ")) {
        return "The model server didn't respond during startup." + retry;
    }
    return "GAIA's background service couldn't start the model server (HTTP " + std::to_string(status) + ")." +
           (status == 503 ? retry : setup);
}

// Asks GAIA's running daemon to start GAIA's stopped server, as the TUI and
// gaiapy do. False when no daemon runs; throws when one runs and can't start it.
bool daemonStartedServer() {
    const fs::path host = daemonHostDir();
    std::error_code ec;
    if (host.empty() || !fs::is_regular_file(host / "instance.json", ec)) return false;
    std::ifstream in(host / "instance.json", std::ios::binary);
    const json inst = parseBoundedJsonOrDiscarded(in);
    const int port = portSetting(inst);
    if (!port || !inst.contains("pid") || !inst["pid"].is_number_integer() ||
        !pidAlive(inst["pid"].get<long long>()) || !inst.contains("token") || !inst["token"].is_string()) {
        return false;  // a daemon that crashed leaves its record behind
    }
    const std::string log = (host / "daemon.log").u8string();
    const std::string version = inst.value("api_version", std::string());
    if (apiMinor(version) < 2) {
        throw GaiaServerStartFailed(
            "GAIA's model server isn't running, and the GAIA daemon (host API v" + version +
                ") is too old to start it. Run `gaia daemon restart`, then try again.",
            "GAIA's background service is too old to start the model server. "
            "Choose Quit GAIA in Settings, then open GAIA again.");
    }
    const std::string addr = inst.contains("host") && inst["host"].is_string() ? inst["host"].get<std::string>()
                                                                               : std::string("127.0.0.1");
    const std::string url = "http://" + addr + ":" + std::to_string(port);
    const auto detail = [](const HttpError& e) {
        try {
            const json body = json::parse(e.body());
            if (body.is_object() && body.contains("detail") && body["detail"].is_string()) {
                return body["detail"].get<std::string>();
            }
        } catch (const json::exception&) {
        }
        return std::string("HTTP ") + std::to_string(e.status());
    };
    std::cerr << "[gaiacpp] GAIA's model server is stopped; asking the GAIA daemon to start it" << std::endl;
    try {
        HttpClient http(url);
        // Starting Lemonade can take a minute; the daemon answers once it is healthy.
        http.post("/daemon/v1/lemonade/ensure", "", {{"Authorization", "Bearer " + inst["token"].get<std::string>()}},
                  80, 5);
    } catch (const HttpError& e) {
        if (e.status() != 0) {
            std::string why = gaia::detail::trim(detail(e));
            if (!why.empty() && why.back() != '.') why += '.';
            // 503 is a start that failed or hasn't finished; anything else won't change on its own.
            const std::string next = e.status() == 503 ? " Try again in a moment; if this persists, run "
                                                         "`gaia daemon status`"
                                                       : " Run `gaia daemon status`";
            throw GaiaServerStartFailed(
                "GAIA's model server isn't running, and the GAIA daemon couldn't start it: " +
                    why + next + " and check the daemon log at " + log + ".",
                appStartFailure(e.status(), why));
        }
        throw GaiaServerStartFailed(
            "GAIA's model server isn't running, and the GAIA daemon at " + url +
                " didn't answer when asked to start it (" + e.what() +
                "). Run `gaia daemon status` and check the daemon log at " + log + ".",
            "GAIA's background service didn't answer the start request. " + startGaia(Surface::App));
    }
    return true;
}

}  // namespace

GaiaServer resolveGaiaServer() {
    GaiaServer s = runningGaiaServer();
    const bool exported = s.envKeyForeign;
    s.configFile = gaiaConfigFile();
    const json cfg = readJsonObject(s.configFile);

    const std::string envUrl = s.envKeyForeign ? "" : gaia::detail::trim(gaia::setting(gaia::Setting::LemonadeBaseUrl));
    const std::string ignored = stringSetting(cfg, "lemonade_env_url_ignored", s.configFile);
    if (!envUrl.empty()) {
        if (ignored.empty() || withApiPath(ignored) != withApiPath(envUrl)) {
            s.baseUrl = envUrl;
            s.origin = {ServerSource::LemonadeEnv, "LEMONADE_BASE_URL"};
            return s;
        }
        s.envKeyForeign = true;  // its key belongs to the server the app chose against
    }

    if (stringSetting(cfg, "lemonade_mode", s.configFile) == "external") {
        const std::string url = stringSetting(cfg, "lemonade_base_url", s.configFile);
        if (url.empty()) {
            throw std::runtime_error("GAIA's settings at " + s.configFile.u8string() +
                                     " set lemonade_mode to 'external' without lemonade_base_url. Run "
                                     "`gaia lemonade connect <url>`, or pass --base-url.");
        }
        s.baseUrl = withApiPath(url);
        s.origin = {ServerSource::SavedExternal, "lemonade_base_url in " + s.configFile.u8string()};
        const auto stored = cfg.find("lemonade_api_key_stored");
        s.savedKeyElsewhere = stored != cfg.end() && stored->is_boolean() && stored->get<bool>();
        return s;
    }

    if (s.runningPort) {
        s.baseUrl = portUrl(s.runningPort);
        s.origin = {ServerSource::GaiaRunning, s.lemonadeDir.u8string()};
        return s;
    }

    // Stopped, GAIA's server comes back on its last port; another Lemonade may own the standard one.
    if (!s.lemonadeDir.empty() && gaiaServerInstalled(s.lemonadeDir)) {
        std::ifstream in(s.lemonadeDir / "last_port.json", std::ios::binary);
        const int port = in ? portSetting(parseBoundedJsonOrDiscarded(in)) : 0;
        if (port) {
            s.baseUrl = portUrl(port);
            s.origin = {ServerSource::GaiaStopped, s.lemonadeDir.u8string()};
            return s;
        }
    }

    s.baseUrl = kStandardUrl;
    s.origin = {ServerSource::Default, s.lemonadeDir.empty() ? std::string("~/.gaia/lemonade") : s.lemonadeDir.u8string()};
    s.origin.envUrlOverridden =
        exported && !gaia::detail::trim(gaia::setting(gaia::Setting::LemonadeBaseUrl)).empty();
    return s;
}

GaiaServer startStoppedGaiaServer(GaiaServer s) {
    if (s.origin.source != ServerSource::GaiaStopped || !daemonStartedServer()) return s;
    const GaiaServer running = runningGaiaServer();
    if (!running.runningPort) {
        throw GaiaServerStartFailed(
            "The GAIA daemon said it started GAIA's model server, but " +
                (s.lemonadeDir / "state.json").u8string() +
                " names no running server. Run `gaia daemon status` and check the daemon log at " +
                (daemonHostDir() / "daemon.log").u8string() + ".",
            "GAIA couldn't find a running model server after startup. " + startGaia(Surface::App));
    }
    s.runningPort = running.runningPort;
    s.runningKey = running.runningKey;
    s.baseUrl = portUrl(s.runningPort);
    s.origin = {ServerSource::GaiaRunning, s.lemonadeDir.u8string()};
    return s;
}

namespace {

// scheme, host (every loopback name as localhost), port and path of `url`, as
// _server_identity in gaia.llm.lemonade_choice reads them; nullopt for no server.
std::optional<std::array<std::string, 4>> serverIdentity(const std::string& raw) {
    const std::string url = gaia::detail::trim(raw);
    const size_t sep = url.find("://");
    if (sep == std::string::npos) return std::nullopt;
    const std::string scheme = gaia::detail::lowerAscii(url.substr(0, sep));
    const size_t end = url.find_first_of("/?#", sep + 3);
    std::string authority = url.substr(sep + 3, end == std::string::npos ? std::string::npos : end - sep - 3);
    const size_t at = authority.rfind('@');
    if (at != std::string::npos) authority = authority.substr(at + 1);
    std::string host, port;
    if (!authority.empty() && authority[0] == '[') {
        const size_t close = authority.find(']');
        if (close == std::string::npos) return std::nullopt;
        host = authority.substr(1, close - 1);
        const std::string rest = authority.substr(close + 1);
        if (!rest.empty() && rest[0] != ':') return std::nullopt;
        if (!rest.empty()) port = rest.substr(1);
    } else {
        const size_t colon = authority.find(':');
        host = authority.substr(0, colon);
        if (colon != std::string::npos) port = authority.substr(colon + 1);
    }
    host = gaia::detail::lowerAscii(host);
    if (host.empty()) return std::nullopt;
    if (host == "localhost" || host == "127.0.0.1" || host == "::1") host = "localhost";
    if (port.empty()) port = scheme == "https" ? "443" : "80";
    if (port.size() > 5 || port.find_first_not_of("0123456789") != std::string::npos) return std::nullopt;
    port = std::to_string(std::stoi(port));
    std::string path = end == std::string::npos ? std::string() : url.substr(end);
    path = path.substr(0, path.find_first_of("?#"));
    while (!path.empty() && path.back() == '/') path.pop_back();
    return std::array<std::string, 4>{scheme, host, port, path};
}

}  // namespace

bool isUsersServer(const std::string& url) {
    const fs::path file = gaiaConfigFile();
    const json cfg = readJsonObject(file);
    if (stringSetting(cfg, "lemonade_mode", file) != "external") return false;
    // LEMONADE_BASE_URL picks the server over the saved choice, as resolveGaiaServer() reads it.
    const bool gaiasExport = gaia::detail::trim(gaia::setting(gaia::Setting::LemonadeEmbedded)) == "1";
    const std::string envUrl = gaiasExport ? "" : gaia::detail::trim(gaia::setting(gaia::Setting::LemonadeBaseUrl));
    const std::string ignored = stringSetting(cfg, "lemonade_env_url_ignored", file);
    if (!envUrl.empty() && (ignored.empty() || withApiPath(ignored) != withApiPath(envUrl))) return false;
    // Without a saved address no URL is that server; resolveGaiaServer() reports the gap where it picks one.
    const std::string saved = stringSetting(cfg, "lemonade_base_url", file);
    if (saved.empty()) return false;
    const auto mine = serverIdentity(withApiPath(saved));
    const auto theirs = serverIdentity(withApiPath(url));
    if (!mine || !theirs) return false;
    for (size_t i = 0; i < 3; ++i) {
        if ((*mine)[i] != (*theirs)[i]) return false;
    }
    const std::string& path = (*theirs)[3];
    return path == (*mine)[3] || path.rfind((*mine)[3] + "/", 0) == 0;
}

bool isSharedLemonade(const std::string& url, const GaiaServer& running) {
    // As the client reads it: an address with no path is Lemonade's too.
    if (!isLemonadeUrl(LemonadeClient(LemonadeClientConfig{url}).baseUrl())) return false;
    if (running.runningPort <= 0) return true;
    const auto server = serverIdentity(url);
    return !server || (*server)[1] != "localhost" || (*server)[2] != std::to_string(running.runningPort);
}

namespace {

std::string resolveHybridInConfig(const json& cfg, const fs::path& path) {
    const std::string cheap = gaia::detail::trim(stringSetting(cfg, "hybrid_cheap_model", path));
    if (isHybridModel(cheap)) {
        throw std::runtime_error("GAIA's settings at " + path.u8string() +
                                 ": \"hybrid_cheap_model\" is 'hybrid', which would route to itself. "
                                 "Set it to another model id.");
    }
    return cheap.empty() ? std::string(kHybridCheapModel) : replacementModel(cheap);
}

}  // namespace

bool isHybridModel(const std::string& modelId) { return gaia::detail::lowerAscii(gaia::detail::trim(modelId)) == "hybrid"; }

std::string resolveHybridModel(const std::string& modelId) {
    if (!isHybridModel(modelId)) return modelId;
    const fs::path path = gaiaConfigFile();
    return resolveHybridInConfig(readJsonObject(path), path);
}

std::string resolveGaiaModel(ModelOrder order) {
    const fs::path path = gaiaConfigFile();
    const json cfg = readJsonObject(path);
    const bool lastFirst = order == ModelOrder::LastPickFirst;
    for (const char* key : {lastFirst ? "last_model" : "default_model", lastFirst ? "default_model" : "last_model"}) {
        std::string model = stringSetting(cfg, key, path);
        if (isHybridModel(model)) model = resolveHybridInConfig(cfg, path);
        // Lemonade can't run a Claude id (resolve_local_chat_model skips it too).
        if (model.empty() || model.rfind("claude-", 0) == 0) continue;
        return replacementModel(model);
    }
    return kGaiaFallbackModel;
}

std::string fireworksModelId(const std::string& model) {
    const std::string native = "accounts/fireworks/models/";
    if (model.rfind(native, 0) == 0) return model.size() > native.size() ? model : "";
    const std::string prefix = "fireworks.";
    if (model.rfind(prefix, 0) != 0 || model.size() == prefix.size()) return "";
    const std::string name = model.substr(prefix.size());
    if (name.rfind(native, 0) == 0) return name.size() > native.size() ? name : "";
    return name.find('/') == std::string::npos ? native + name : "";
}

std::string resolveFireworksModel(ModelOrder order, std::string* routedPick) {
    const auto chosen = resolveGaiaModel(order);
    const auto own = fireworksModelId(chosen);
    if (routedPick) *routedPick = own.empty() ? "" : chosen;
    return own.empty() ? kFireworksDefaultModel : own;
}

std::string savedFireworksKey() {
    std::optional<std::string> key;
    try {
        key = readGaiaSecret("secret:fireworks_api_key");
    } catch (const std::exception& e) {
        throw std::runtime_error(std::string("Couldn't read the Fireworks key saved in GAIA: ") + e.what() +
                                 " Or set FIREWORKS_API_KEY to your key.");
    }
    return key ? gaia::detail::trim(*key) : "";
}

std::string embeddedKeyFor(const GaiaServer& server, const std::string& url) {
    if (!server.runningPort || server.runningKey.empty()) return "";
    const std::string prefix = "http://";
    if (url.rfind(prefix, 0) != 0) return "";
    std::string authority = url.substr(prefix.size());
    authority = authority.substr(0, authority.find_first_of("/?#"));
    if (authority.find('@') != std::string::npos) return "";
    std::string host, port;
    if (!authority.empty() && authority[0] == '[') {
        const size_t close = authority.find(']');
        if (close == std::string::npos) return "";
        host = authority.substr(0, close + 1);
        if (close + 1 < authority.size() && authority[close + 1] == ':') port = authority.substr(close + 2);
    } else {
        const size_t colon = authority.find(':');
        host = authority.substr(0, colon);
        if (colon != std::string::npos) port = authority.substr(colon + 1);
    }
    host = gaia::detail::lowerAscii(host);
    if (host != "localhost" && host != "127.0.0.1" && host != "[::1]") return "";
    if (port != std::to_string(server.runningPort)) return "";
    return server.runningKey;
}

void dropForeignLemonadeKey(const GaiaServer& server) {
    if (!server.envKeyForeign) return;
#ifdef _WIN32
    _putenv_s("LEMONADE_API_KEY", "");
#else
    unsetenv("LEMONADE_API_KEY");
#endif
}

std::string keyForNamedServer(const GaiaServer& own, const std::string& url, const std::string& lemonadeKey,
                              ServerOrigin& origin) {
    origin.keyVar.clear();
    origin.gaiaKey = false;
    const std::string usersKey = gaia::setting(gaia::Setting::ApiKey);
    if (!usersKey.empty()) {
        origin.keyVar = "GAIA_API_KEY";
        return usersKey;
    }
    if (!lemonadeKey.empty() && !own.envKeyForeign) {
        if (!lemonadeKeyGoesTo(url)) return "";
        origin.keyVar = "LEMONADE_API_KEY";
        return lemonadeKey;
    }
    const std::string key = embeddedKeyFor(own, url);
    origin.gaiaKey = !key.empty();
    return key;
}

std::string serverDownReason(LemonadeClient& client, const ServerOrigin& origin, Surface surface,
                             bool* nothingAnswered) {
    if (nothingAnswered) *nothingAnswered = false;
    if (!isLemonadeUrl(client.baseUrl())) return "";
    LemonadeHealth h = client.healthCheck();
    // A server busy with a load can miss one health check; one that answered has not.
    for (int attempt = 1; attempt < 3 && !h.error.empty() && !h.errorStatus; ++attempt) h = client.healthCheck();
    if (h.running) return "";
    if (h.errorStatus) return answeredWrong(client.displayUrl(), origin, h.errorStatus, h.errorBody, surface);
    if (h.error.empty()) return answeredWrong(client.displayUrl(), origin, 0, "not JSON", surface);
    if (nothingAnswered) *nothingAnswered = true;
    return unreachable(client.displayUrl(), origin, h.error, surface);
}

void noteKeySource(ServerOrigin& origin, const AgentConfig& cfg, bool gaiaKey) {
    origin.gaiaKey = gaiaKey;
    origin.keyVar.clear();
    if (gaiaKey || !cfg.apiKey.empty()) return;
    if (!cfg.apiKeyEnv.empty()) origin.keyVar = cfg.apiKeyEnv;
    else if (!gaia::setting(gaia::Setting::ApiKey).empty()) origin.keyVar = "GAIA_API_KEY";
    // resolveApiKey sends LEMONADE_API_KEY only where lemonadeKeyGoesTo allows.
    else if (!resolveApiKey(cfg).empty()) origin.keyVar = "LEMONADE_API_KEY";
}

DownloadPrompt terminalPrompt() { return {readsTerminal(), &std::cin, &std::cerr}; }

void checkServerAndModel(LemonadeClient& client, const std::string& model, const ServerOrigin& origin,
                         bool yes, const DownloadPrompt& prompt) {
    const std::string url = client.displayUrl();
    if (!isLemonadeUrl(url)) return;

    json catalog;
    try {
        // Without show_all, the catalog leaves out every model that isn't downloaded.
        catalog = client.listModels(true);
    } catch (const std::exception& e) {
        const std::string kind = errorKindOf(e);
        throw SetupError(kind == "auth" || kind == "limit" ? kind : "model_unreachable", serverFailure(url, origin, e));
    }
    if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) {
        throw SetupError("model_unreachable", answeredWrong(url, origin, 0, "not a model list"));
    }
    if (model.empty() || model.rfind("fireworks.", 0) == 0 || model.rfind("amd.", 0) == 0) return;

    const json* entry = catalogEntry(catalog, model);
    if (!entry) {
        throw SetupError("model_missing", model + " isn't a model the model server at " + url +
                                              " knows, so gaiacpp can't run it. Run `gaiacpp models list` to see "
                                              "the models it has, and pass one with --model.");
    }
    if (entry->value("recipe", "") == "cloud") return;
    if (onDisk(*entry)) return;

    try {
        downloadAfterYes(client, model, entry, yes, prompt, "--model with a model you have");
    } catch (const std::exception& e) {
        throw SetupError("model_missing", e.what());
    }
    std::ostream& err = prompt.err ? *prompt.err : std::cerr;
    err << "gaiacpp: downloaded " << model << "\n" << std::flush;
}

void pullModelAsked(LemonadeClient& client, const std::string& model, const std::string& checkpoint,
                    const std::string& recipe, bool yes, const DownloadPrompt& prompt) {
    const json catalog = client.listModels(true);
    const json* entry = catalogEntry(catalog, model);
    // Nothing new to agree to when the model is already on disk.
    downloadAfterYes(client, model, entry, yes || (entry && onDisk(*entry)), prompt, "", checkpoint, recipe);
}

const char* minLemonadeVersion() {
#ifdef GAIA_MIN_LEMONADE_VERSION
    return GAIA_MIN_LEMONADE_VERSION;
#else
    return "2026.44.1";
#endif
}

std::optional<std::vector<int>> parseLemonadeVersion(const std::string& version) {
    std::string s = gaia::detail::trim(version);
    while (!s.empty() && (s.front() == 'v' || s.front() == 'V')) s.erase(s.begin());
    const size_t suffix = s.find_first_of("~+");
    if (suffix != std::string::npos) s.resize(suffix);
    s = gaia::detail::trim(s);
    if (s.empty()) return std::nullopt;

    std::vector<int> parts;
    size_t start = 0;
    while (start <= s.size() && parts.size() < 3) {
        const size_t dot = s.find('.', start);
        std::string seg = dot == std::string::npos ? s.substr(start) : s.substr(start, dot - start);
        const size_t first = seg.find_first_not_of(" \t\r\n");
        if (first == std::string::npos) return std::nullopt;
        size_t pos = first;
        long long value = 0;
        bool hasDigit = false;
        while (pos < seg.size() && std::isdigit(static_cast<unsigned char>(seg[pos]))) {
            hasDigit = true;
            value = value * 10 + (seg[pos] - '0');
            if (value > (std::numeric_limits<int>::max)()) return std::nullopt;
            ++pos;
        }
        if (!hasDigit) return std::nullopt;
        parts.push_back(static_cast<int>(value));
        if (dot == std::string::npos) break;
        start = dot + 1;
    }
    return parts.empty() ? std::nullopt : std::optional<std::vector<int>>(std::move(parts));
}

std::optional<bool> lemonadeVersionMeetsMin(const std::string& found, const std::string& minimum) {
    const auto foundTuple = parseLemonadeVersion(found);
    const auto minTuple = parseLemonadeVersion(minimum);
    if (!foundTuple || !minTuple) return std::nullopt;
    return *foundTuple >= *minTuple;
}

InitProbeResult probeInitReadiness(LemonadeClient& client, const ServerOrigin& origin,
                                   const std::string& modelId, const std::string& minVersion) {
    InitProbeResult out;
    out.baseUrl = client.displayUrl();
    out.modelId = modelId;
    out.minVersion = minVersion;

    if (!isLemonadeUrl(client.baseUrl())) {
        out.ready = true;
        out.reachable = true;
        out.compatible = true;
        out.modelPresent = true;
        out.modelLoadable = true;
        return out;
    }

    LemonadeHealth h = client.healthCheck();
    for (int attempt = 1; attempt < 3 && !h.error.empty() && !h.errorStatus; ++attempt) h = client.healthCheck();
    if (!h.running) {
        if (h.errorStatus) out.hint = answeredWrong(out.baseUrl, origin, h.errorStatus, h.errorBody, Surface::Terminal);
        else if (h.error.empty()) out.hint = answeredWrong(out.baseUrl, origin, 0, "not JSON", Surface::Terminal);
        else out.hint = unreachable(out.baseUrl, origin, h.error, Surface::Terminal);
        return out;
    }

    out.reachable = true;
    if (h.raw.is_object()) {
        for (const char* key : {"version", "server_version"}) {
            if (h.raw.contains(key) && h.raw[key].is_string()) {
                const std::string v = gaia::detail::trim(h.raw[key].get<std::string>());
                if (!v.empty()) {
                    out.version = v;
                    break;
                }
            }
        }
    }
    if (out.version) out.compatible = lemonadeVersionMeetsMin(*out.version, minVersion);

    json catalog;
    try {
        catalog = client.listModels(false);
    } catch (const std::exception& e) {
        if (out.compatible && !*out.compatible) {
            out.hint = "Lemonade " + *out.version + " is older than the required " + minVersion +
                       ". Upgrade Lemonade Server (see https://lemonade-server.ai or run `gaia init`), then re-check.";
            return out;
        }
        out.reachable = false;
        out.compatible = std::nullopt;
        out.hint = serverFailure(out.baseUrl, origin, e);
        return out;
    }
    if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) {
        if (out.compatible && !*out.compatible) {
            out.hint = "Lemonade " + *out.version + " is older than the required " + minVersion +
                       ". Upgrade Lemonade Server (see https://lemonade-server.ai or run `gaia init`), then re-check.";
            return out;
        }
        out.reachable = false;
        out.compatible = std::nullopt;
        out.hint = answeredWrong(out.baseUrl, origin, 0, "not a model list", Surface::Terminal);
        return out;
    }

    for (const auto& entry : catalog["data"]) {
        if (!entry.is_object()) continue;
        const std::string entryId =
            entry.contains("id") && entry["id"].is_string() ? entry["id"].get<std::string>() : "";
        const std::string checkpoint =
            entry.contains("checkpoint") && entry["checkpoint"].is_string() ? entry["checkpoint"].get<std::string>() : "";
        const bool matched = modelIdsMatch(entryId, modelId) ||
                             (!modelId.empty() && !checkpoint.empty() && checkpoint.find(modelId) != std::string::npos);
        if (!matched) continue;
        const bool isCloud = entry.contains("recipe") && entry["recipe"].is_string() &&
                             entry["recipe"].get<std::string>() == "cloud";
        const bool downloaded = isCloud || !entry.contains("downloaded") ||
                                (entry["downloaded"].is_boolean() && entry["downloaded"].get<bool>());
        if (!downloaded) continue;
        out.modelPresent = true;
        out.modelLoadable = true;
        for (const char* ctxKey : {"ctx_size", "context_length"}) {
            if (entry.contains(ctxKey) && entry[ctxKey].is_number_integer()) {
                const int ctx = entry[ctxKey].get<int>();
                if (ctx > 0) {
                    out.ctxSize = ctx;
                    break;
                }
            }
        }
        break;
    }

    if (!out.ctxSize && h.raw.is_object() && h.raw.contains("all_models_loaded") && h.raw["all_models_loaded"].is_array()) {
        for (const auto& entry : h.raw["all_models_loaded"]) {
            if (!entry.is_object()) continue;
            const std::string name =
                entry.contains("model_name") && entry["model_name"].is_string() ? entry["model_name"].get<std::string>() : "";
            const std::string cp =
                entry.contains("checkpoint") && entry["checkpoint"].is_string() ? entry["checkpoint"].get<std::string>() : "";
            if (!modelIdsMatch(name, modelId) && !modelIdsMatch(cp, modelId)) continue;
            if (const int ctx = loadedContextSize(entry); ctx > 0) {
                out.ctxSize = ctx;
                break;
            }
        }
    }

    if (out.compatible && !*out.compatible) {
        out.ready = false;
        out.hint = "Lemonade " + *out.version + " is older than the required " + minVersion +
                   ". Upgrade Lemonade Server (see https://lemonade-server.ai or run `gaia init`), then re-check.";
        return out;
    }
    if (!out.modelPresent) {
        out.ready = false;
        out.modelLoadable = std::nullopt;
        out.hint = "The model " + modelId + " is not downloaded. Run `gaiacpp models pull " + modelId +
                   "` or `gaia init`, then re-check.";
        return out;
    }

    out.ready = true;
    return out;
}

}  // namespace gaia
