// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/http_client.h"
#include "gaia/secrets.h"
#include "gaia/types.h"
#include "text_util.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <exception>
#include <functional>
#include <iostream>
#include <iterator>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <thread>
#include <utility>

#include <httplib.h>

namespace gaia {
namespace {

constexpr std::size_t kMaxErrorBodyChars = 512;

/// Cut at a UTF-8 codepoint boundary — error text ends up in JSON payloads,
/// and nlohmann::json::dump() throws on invalid UTF-8.
std::size_t utf8SafeCut(const std::string& s, std::size_t limit) {
    std::size_t cut = std::min(limit, s.size());
    while (cut > 0 && (static_cast<unsigned char>(s[cut]) & 0xC0) == 0x80) --cut;
    return cut;
}

/// Whether an error body opens as HTML, as a proxy's error page does.
bool isWebPage(const std::string& body) {
    const size_t at = body.find_first_not_of(" \t\r\n", body.rfind("\xEF\xBB\xBF", 0) == 0 ? 3 : 0);
    if (at == std::string::npos) return false;
    const std::string opening = detail::lowerAscii(body.substr(at, 14));
    return opening == "<!doctype html" || opening.rfind("<html", 0) == 0;
}

/// Names a web page for a message, by its title or first heading: `a web page ("502 Bad Gateway")`.
std::string describeWebPage(const std::string& body) {
    const std::string lower = detail::lowerAscii(body);
    for (const std::string tag : {"title", "h1"}) {
        const size_t open = lower.find("<" + tag);
        const size_t from = open == std::string::npos ? open : lower.find('>', open);
        const size_t to = from == std::string::npos ? from : lower.find("</" + tag, from);
        if (to == std::string::npos) continue;
        std::string name;
        bool inTag = false, gap = false;
        for (size_t i = from + 1; i < to; ++i) {
            const char c = body[i];
            if (c == '<' || c == '>') inTag = c == '<';
            else if (static_cast<unsigned char>(c) <= ' ') gap = !name.empty();
            else if (!inTag) {
                if (gap) name += ' ';
                gap = false;
                name += c;
            }
        }
        if (!name.empty() && name.size() <= 120) return "a web page (\"" + name + "\")";
    }
    return "a web page";
}

std::string truncateForError(const std::string& body) {
    if (isWebPage(body)) return describeWebPage(body);
    if (body.size() <= kMaxErrorBodyChars) return body;
    return body.substr(0, utf8SafeCut(body, kMaxErrorBodyChars)) + "… (truncated)";
}

int hexValue(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

std::string percentDecode(const std::string& s) {
    std::string out;
    for (std::size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '%' && i + 2 < s.size() && hexValue(s[i + 1]) >= 0 && hexValue(s[i + 2]) >= 0) {
            out += static_cast<char>(hexValue(s[i + 1]) * 16 + hexValue(s[i + 2]));
            i += 2;
        } else {
            out += s[i];
        }
    }
    return out;
}

/// Reject header fields that would let a caller inject extra request lines.
void validateHeaderField(const std::string& name, const std::string& value,
                         const std::string& url) {
    const bool badName =
        name.empty() || name.find_first_of("\r\n:\0 \t", 0, 6) != std::string::npos;
    const bool badValue = value.find_first_of("\r\n\0", 0, 3) != std::string::npos;
    if (badName || badValue) {
        throw HttpError("Illegal HTTP header '" + name +
                            "' for " + url +
                            ": header names must be non-empty and free of ':', "
                            "whitespace and control characters, and values must not "
                            "contain CR, LF or NUL.",
                        url);
    }
}

/// Parse a port, rejecting anything that is not a full number in range —
/// std::stoi alone would silently accept "8080abc" as 8080.
int parsePort(const std::string& token, const std::string& url) {
    const bool allDigits =
        !token.empty() && token.find_first_not_of("0123456789") == std::string::npos;
    long port = 0;
    if (allDigits) {
        try {
            port = std::stol(token);
        } catch (const std::exception&) {
            port = 0;
        }
    }
    if (!allDigits || port < 1 || port > 65535) {
        throw HttpError("Invalid port '" + token + "' in URL: " + url +
                            ". Expected a number in 1-65535.",
                        url, 0, "", false, "", TransportFailure::BadAddress);
    }
    return static_cast<int>(port);
}

/// The connection was closed well before the read timeout, so the timeout isn't the cause.
bool closedEarly(httplib::Error err, int readTimeoutSec, double elapsedSec) {
    return err == httplib::Error::Read && elapsedSec >= 0 && elapsedSec + 2 < readTimeoutSec;
}

/// Human-readable failure mode for a transport-level error. `elapsedSec`, when known, is how long
/// the request had been waiting: a connection dropped long before the read timeout says so,
/// rather than blaming a timeout that never ran out. `silentSec` is the part of it since the last byte.
std::string describeError(httplib::Error err, int connectTimeoutSec, int readTimeoutSec, double elapsedSec = -1,
                          bool streaming = false, std::optional<double> silentSec = std::nullopt) {
    switch (err) {
        case httplib::Error::Connection:
        case httplib::Error::ConnectionTimeout:
            return "could not connect (connection refused, host unreachable, or no "
                   "response within the " +
                   std::to_string(connectTimeoutSec) + "s connect timeout)";
        case httplib::Error::Read: {
            const std::string waited =
                elapsedSec >= 0 ? " after " + std::to_string(static_cast<long>(elapsedSec + 0.5)) + "s" : std::string();
            if (closedEarly(err, readTimeoutSec, silentSec.value_or(elapsedSec))) {
                return "the connection was closed" + waited + ", before a complete response and well inside the " +
                       std::to_string(readTimeoutSec) + "s read timeout: a proxy or the server dropped it";
            }
            return std::string(streaming ? "no data for " : "no complete response within the ") +
                   std::to_string(readTimeoutSec) + "s read timeout" + waited +
                   " (server too slow or connection dropped)";
        }
        case httplib::Error::Write:
            return "the request could not be sent (connection closed while writing)";
        case httplib::Error::SSLConnection:
            return "TLS handshake failed";
        case httplib::Error::SSLLoadingCerts:
            return "TLS root certificates could not be loaded from the trust store";
        case httplib::Error::SSLServerVerification:
            return "TLS server certificate verification failed — the site's "
                   "certificate is untrusted, expired, or self-signed";
        case httplib::Error::SSLServerHostnameVerification:
            return "TLS certificate verification failed — the certificate does "
                   "not match the hostname";
        case httplib::Error::Canceled:
            return "the transfer was canceled";
        case httplib::Error::UnsupportedContentEncoding:
            return "the server sent a Content-Encoding this client cannot decode";
        default:
            return std::string("transport error: ") + httplib::to_string(err);
    }
}

bool isTlsError(httplib::Error err) {
    return err == httplib::Error::SSLConnection ||
           err == httplib::Error::SSLLoadingCerts ||
           err == httplib::Error::SSLServerVerification ||
           err == httplib::Error::SSLServerHostnameVerification;
}

bool isCertificateRejection(httplib::Error err) {
    return err == httplib::Error::SSLServerVerification ||
           err == httplib::Error::SSLServerHostnameVerification;
}

template <typename ClientT>
void applyTimeouts(ClientT& cli, int connectTimeoutSec, int readTimeoutSec) {
    cli.set_connection_timeout(connectTimeoutSec);
    cli.set_read_timeout(readTimeoutSec);
    cli.set_max_timeout(0);  // a pooled client may still have the last request's
}

/// Case-insensitive key lookup in an HttpHeaders map.
HttpHeaders::iterator findHeader(HttpHeaders& headers, const std::string& name) {
    const std::string wanted = detail::lowerAscii(name);
    for (auto it = headers.begin(); it != headers.end(); ++it) {
        if (detail::lowerAscii(it->first) == wanted) return it;
    }
    return headers.end();
}

HttpHeaders convertHeaders(const httplib::Headers& in) {
    HttpHeaders out;
    for (const auto& kv : in) {
        auto it = findHeader(out, kv.first);
        if (it == out.end()) {
            out.emplace(kv.first, kv.second);
        } else {
            // Repeated field lines collapse to a comma-separated list (RFC 9110 §5.3).
            it->second += ", " + kv.second;
        }
    }
    return out;
}

} // namespace

// ---------------------------------------------------------------------------
// HttpResponse / HttpError
// ---------------------------------------------------------------------------

std::string HttpResponse::header(const std::string& name, const std::string& fallback) const {
    const std::string wanted = detail::lowerAscii(name);
    for (const auto& kv : headers) {
        if (detail::lowerAscii(kv.first) == wanted) return kv.second;
    }
    return fallback;
}

std::string redactUrlCredentials(const std::string& url) {
    const auto scheme = url.find("://");
    const std::size_t start = scheme == std::string::npos ? 0 : scheme + 3;
    const auto end = std::min(url.find_first_of("/?#", start), url.size());
    const auto at = url.substr(start, end - start).rfind('@');
    if (at == std::string::npos) return url;
    return url.substr(0, start) + "***" + url.substr(start + at);
}

HttpError::HttpError(const std::string& message, std::string url, int status, std::string body,
                     bool certificateRejected, std::string retryAfter,
                     TransportFailure transport)
    : std::runtime_error(message),
      url_(std::move(url)),
      status_(status),
      body_(std::move(body)),
      certificateRejected_(certificateRejected),
      retryAfter_(std::move(retryAfter)),
      transport_(transport) {}

// ---------------------------------------------------------------------------
// Impl
// ---------------------------------------------------------------------------

namespace {
// Shared by a caller that may stop waiting and the helper thread running its request.
struct CancelState {
    std::mutex              mu;
    std::mutex              stopMu;                // held while the connection is being closed
    std::condition_variable cv;
    bool                    done      = false;
    bool                    abandoned = false;     // the caller has gone: touch nothing of its
    httplib::ClientImpl*    client    = nullptr;   // the request's connection while it is in flight
    HttpResponse            response;
    std::exception_ptr      error;
};
thread_local CancelState* tlsCancel = nullptr;
}  // namespace

struct HttpClient::Impl {
    HttpClientConfig config;

    /// A resolved request target: which server to open and what to ask for.
    struct Target {
        std::string host;
        int         port = 80;
        bool        useSSL = false;
        std::string path;   // path sent on the wire
        std::string url;    // full URL without its sign-in part, for error messages and logging
        std::string basicAuth;  // "Basic ..." from the URL's user:password@, or empty
    };

    explicit Impl(HttpClientConfig cfg) : config(std::move(cfg)) {}

    /// A kept-open connection to one server (scheme, host and port).
    struct Pooled {
        std::unique_ptr<httplib::ClientImpl> cli;
        bool busy = false;
        std::chrono::steady_clock::time_point lastUsed{};
    };

    /// Hands out the server's kept connection for one request. While another
    /// thread holds it, the request gets a connection of its own instead.
    class Lease {
    public:
        Lease(Impl& impl, const Target& t) : impl_(impl) {
            acquire(t);
            if (tlsCancel != nullptr) {
                std::lock_guard<std::mutex> lock(tlsCancel->mu);
                tlsCancel->client = &client();
            }
        }
        ~Lease() {
            if (tlsCancel != nullptr) {
                // Waits out a close in progress: it is using this connection.
                std::lock_guard<std::mutex> stopping(tlsCancel->stopMu);
                std::lock_guard<std::mutex> lock(tlsCancel->mu);
                tlsCancel->client = nullptr;
            }
            if (pooled_ == nullptr) return;
            // A request that ended in an error may leave the server's side closed or half-read.
            if (std::uncaught_exceptions() > exceptionsAtStart_) pooled_->cli->stop();
            std::lock_guard<std::mutex> lock(impl_.poolMutex);
            pooled_->busy     = false;
            pooled_->lastUsed = std::chrono::steady_clock::now();
        }
        Lease(const Lease&)            = delete;
        Lease& operator=(const Lease&) = delete;

        httplib::ClientImpl& client() { return pooled_ != nullptr ? *pooled_->cli : *own_; }

    private:
        void acquire(const Target& t) {
            const std::string key = (t.useSSL ? "https://" : "http://") + t.host + ":" +
                                    std::to_string(t.port);
            std::lock_guard<std::mutex> lock(impl_.poolMutex);
            auto it = impl_.pool.find(key);
            if (it != impl_.pool.end() && it->second.busy) {
                own_ = impl_.makeClient(t);
                return;
            }
            if (it == impl_.pool.end()) {
                if (impl_.pool.size() >= kMaxPooledServers) impl_.dropIdle();
                it = impl_.pool.emplace(key, Pooled{impl_.makeClient(t), false}).first;
            }
            pooled_ = &it->second;
            const auto idle = std::chrono::steady_clock::now() - pooled_->lastUsed;
            if (idle > std::chrono::seconds(impl_.config.keepAliveIdleSec)) pooled_->cli->stop();
            pooled_->busy = true;
        }

        Impl&                                impl_;
        const int                            exceptionsAtStart_ = std::uncaught_exceptions();
        Pooled*                              pooled_ = nullptr;
        std::unique_ptr<httplib::ClientImpl> own_;
    };

    // Caps open sockets when one client fetches from many different servers.
    static constexpr std::size_t kMaxPooledServers = 8;

    std::mutex                    poolMutex;
    std::map<std::string, Pooled> pool; // node-based: a Lease's pointer stays valid

    std::unique_ptr<httplib::ClientImpl> makeClient(const Target& t) const {
        std::unique_ptr<httplib::ClientImpl> cli;
        if (t.useSSL) {
#ifdef CPPHTTPLIB_OPENSSL_SUPPORT
            cli = std::make_unique<httplib::SSLClient>(t.host, t.port);
            cli->enable_server_certificate_verification(config.verifyTls);
            if (!config.caCertPath.empty()) cli->set_ca_cert_path(config.caCertPath);
#else
            throwTlsUnavailable(t);
#endif
        } else {
            cli = std::make_unique<httplib::ClientImpl>(t.host, t.port);
        }
        cli->set_keep_alive(true);
        // Responses are capped by HttpClientConfig::maxResponseBytes, not by httplib's default.
        cli->set_payload_max_length(0);
        if (!config.hostAddresses.empty()) cli->set_direct_hostname_addr_map(config.hostAddresses);
        return cli;
    }

    void dropIdle() {
        for (auto it = pool.begin(); it != pool.end();) {
            it = it->second.busy ? std::next(it) : pool.erase(it);
        }
    }

    Target resolve(const std::string& path) const {
        const bool absolute = path.compare(0, 7, "http://") == 0 ||
                              path.compare(0, 8, "https://") == 0;
        const std::string& full = absolute ? path : config.baseUrl;
        const std::string source = redactUrlCredentials(full);

        Target t;
        std::string rest = full;
        std::string scheme = "http://";
        if (rest.compare(0, 8, "https://") == 0) {
            t.useSSL = true;
            t.port   = 443;
            scheme   = "https://";
            rest     = rest.substr(8);
        } else if (rest.compare(0, 7, "http://") == 0) {
            rest = rest.substr(7);
        }

        std::string basePath;
        const auto slashPos = rest.find('/');
        std::string authority;
        if (slashPos != std::string::npos) {
            authority = rest.substr(0, slashPos);
            basePath  = rest.substr(slashPos);
        } else {
            authority = rest;
        }
        if (const auto at = authority.rfind('@'); at != std::string::npos) {
            const std::string userinfo = percentDecode(authority.substr(0, at));
            t.basicAuth = "Basic " + base64Encode(reinterpret_cast<const std::uint8_t*>(userinfo.data()),
                                                  userinfo.size());
            authority = authority.substr(at + 1);
        }

        // An IPv6 literal is bracketed, so only a colon after ']' is the port.
        const auto hostEnd  = authority.rfind(']');
        const auto colonPos = authority.find(':', hostEnd == std::string::npos ? 0 : hostEnd);
        if (colonPos != std::string::npos) {
            t.host = authority.substr(0, colonPos);
            t.port = parsePort(authority.substr(colonPos + 1), source);
        } else {
            t.host = authority;
        }
        if (t.host.size() >= 2 && t.host.front() == '[' && t.host.back() == ']') {
            t.host = t.host.substr(1, t.host.size() - 2);
        }

        if (t.host.empty()) {
            throw HttpError(
                "No host in URL: '" + source +
                    "'. Set a base URL such as \"http://localhost:13305\" "
                    "(HttpClientConfig::baseUrl, or LEMONADE_BASE_URL / "
                    "LemonadeClientConfig::baseUrl for LemonadeClient), or pass an "
                    "absolute URL as the request path.",
                source);
        }

        if (absolute) {
            t.path = basePath;
        } else {
            // Join base path and request path with exactly one separator.
            while (!basePath.empty() && basePath.back() == '/') basePath.pop_back();
            std::string suffix = path;
            if (!suffix.empty() && suffix.front() != '/') suffix.insert(suffix.begin(), '/');
            t.path = basePath + suffix;
        }
        if (t.path.empty()) t.path = "/";

        // A control character or space in the target would split the request line.
        for (const char c : t.path) {
            if (static_cast<unsigned char>(c) <= 0x20 || static_cast<unsigned char>(c) == 0x7F) {
                throw HttpError("Illegal character in request path '" + t.path +
                                    "': spaces and control characters must be "
                                    "percent-encoded.",
                                source);
            }
        }

        const std::string displayHost =
            t.host.find(':') != std::string::npos ? "[" + t.host + "]" : t.host;
        t.url = scheme + displayHost + ":" + std::to_string(t.port) + t.path;
        return t;
    }

    /// Merge default headers with per-request headers (request wins) and pull
    /// out Content-Type, which httplib takes as a separate argument.
    httplib::Headers mergeHeaders(const HttpHeaders& requestHeaders, const Target& t,
                                  std::string* contentTypeOut) const {
        const std::string& url = t.url;
        // Header names are case-insensitive, so a request "Authorization" must
        // replace a default "authorization" instead of joining it on the wire.
        HttpHeaders merged = config.defaultHeaders;
        for (const auto& kv : requestHeaders) {
            auto existing = findHeader(merged, kv.first);
            if (existing != merged.end()) merged.erase(existing);
            merged.emplace(kv.first, kv.second);
        }
        // An explicit Authorization header (an API key) wins over the URL's sign-in part.
        if (config.urlSignIn && !t.basicAuth.empty() && findHeader(merged, "authorization") == merged.end()) {
            merged.emplace("Authorization", t.basicAuth);
        }
        // Advertise only the encodings this build can decode so servers don't reply with br/zstd.
        if (findHeader(merged, "accept-encoding") == merged.end()) {
#ifdef CPPHTTPLIB_ZLIB_SUPPORT
            merged.emplace("Accept-Encoding", "gzip, identity");
#else
            merged.emplace("Accept-Encoding", "identity");
#endif
        }

        if (contentTypeOut != nullptr) {
            auto ct = findHeader(merged, "content-type");
            if (ct != merged.end()) {
                validateHeaderField(ct->first, ct->second, url);
                *contentTypeOut = ct->second;
                merged.erase(ct); // httplib takes Content-Type as its own argument
            }
        }

        httplib::Headers out;
        for (const auto& kv : merged) {
            validateHeaderField(kv.first, kv.second, url);
            out.emplace(kv.first, kv.second);
        }
        return out;
    }

    int readTimeout(int override) const {
        return override > 0 ? override : config.timeoutSec;
    }
    int connectTimeout(int override) const {
        return override > 0 ? override : config.connectTimeoutSec;
    }

    void logRequest(const char* method, const Target& t) const {
        if (config.debug) {
            std::cerr << "[HttpClient] " << method << " " << redactCredentials(t.url) << std::endl;
        }
    }

    /// Turn an httplib Result into an HttpResponse, or throw HttpError.
    HttpResponse finish(const char* method, const Target& t, httplib::Result& result,
                        int connectTimeoutSec, int readTimeoutSec, double elapsedSec = -1) const {
        if (!result) {
            const char* tail = isTlsError(result.error())
                                   ? "."
                                   : ". Check that the service is running and that the URL is correct.";
            TransportFailure transport = TransportFailure::None;
            switch (result.error()) {
                case httplib::Error::Connection:
                case httplib::Error::ConnectionTimeout:
                    transport = TransportFailure::ConnectFailed;
                    break;
                case httplib::Error::Timeout:
                case httplib::Error::Read:
                case httplib::Error::Write:
                    transport = TransportFailure::Timeout;
                    break;
                case httplib::Error::UnsupportedAddressFamily:
                    transport = TransportFailure::BadAddress;
                    break;
                default:
                    break;
            }
            throw HttpError(std::string(method) + " " + t.url + " failed: " +
                                describeError(result.error(), connectTimeoutSec,
                                              readTimeoutSec, elapsedSec) +
                                tail,
                            t.url, 0, "", isCertificateRejection(result.error()), "",
                            transport);
        }

        HttpResponse response;
        response.status  = result->status;
        response.body    = result->body;
        response.headers = convertHeaders(result->headers);

        const bool redirect = response.status >= 300 && response.status < 400;
        if (!response.ok() && !(redirect && config.returnRedirects)) {
            throw HttpError(std::string(method) + " " + t.url + " returned HTTP " +
                                std::to_string(response.status) +
                                (response.body.empty()
                                     ? std::string(" with an empty body")
                                     : ": " + truncateForError(response.body)),
                            t.url, response.status, response.body, false,
                            response.header("Retry-After"));
        }
        return response;
    }

    [[noreturn]] void throwTlsUnavailable(const Target& t) const {
        throw HttpError("Cannot request " + t.url +
                            ": this build has no TLS support. Rebuild gaia_core with "
                            "OpenSSL available (CMake auto-detects it) or use an "
                            "http:// URL.",
                        t.url);
    }

    HttpResponse doGet(const std::string& path, const HttpHeaders& headers, int timeoutSec, int connectTimeoutSec);
    HttpResponse doPost(const std::string& path, const std::string& body, const HttpHeaders& headers,
                        int timeoutSec, int connectTimeoutSec, const HttpReplyLimits& limits = {});
    HttpResponse doPostMultipart(const std::string& path, const std::vector<HttpMultipartPart>& parts,
                                 const HttpHeaders& headers, int timeoutSec, int connectTimeoutSec);
    HttpResponse doPostStreaming(const std::string& path, const std::string& body, HttpChunkCallback onChunk,
                                 const HttpHeaders& headers, int timeoutSec, int connectTimeoutSec);

    /// Runs `request` and returns its response. With a cancel check set it runs on a helper thread
    /// while this one watches the check, and leaves that thread behind when the check fires.
    static HttpResponse cancellable(const std::shared_ptr<Impl>& impl, const char* method,
                                    const std::string& path, std::function<HttpResponse(Impl&)> request);
};

// ---------------------------------------------------------------------------
// Construction
// ---------------------------------------------------------------------------

HttpClient::HttpClient(const HttpClientConfig& config)
    : impl_(std::make_shared<Impl>(config)) {
    if (config.timeoutSec <= 0 || config.connectTimeoutSec <= 0) {
        throw std::invalid_argument(
            "HttpClientConfig timeouts must be > 0 seconds (got timeoutSec=" +
            std::to_string(config.timeoutSec) + ", connectTimeoutSec=" +
            std::to_string(config.connectTimeoutSec) + ")");
    }
}

HttpClient::HttpClient(const std::string& baseUrl)
    : HttpClient([&] {
          HttpClientConfig cfg;
          cfg.baseUrl = baseUrl;
          return cfg;
      }()) {}

HttpClient::~HttpClient() = default;
// Re-arm the moved-from client: every method dereferences impl_, and
// LemonadeClient's defaulted move would otherwise leave a live null.
HttpClient::HttpClient(HttpClient&& other) noexcept
    : impl_(std::move(other.impl_)) {
    other.impl_ = std::make_shared<Impl>(HttpClientConfig{});
}

HttpClient& HttpClient::operator=(HttpClient&& other) noexcept {
    if (this != &other) {
        impl_       = std::move(other.impl_);
        other.impl_ = std::make_shared<Impl>(HttpClientConfig{});
    }
    return *this;
}

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------

const std::string& HttpClient::baseUrl() const { return impl_->config.baseUrl; }

void HttpClient::setBaseUrl(const std::string& url) { impl_->config.baseUrl = url; }

void HttpClient::setDefaultHeader(const std::string& name, const std::string& value) {
    auto& headers = impl_->config.defaultHeaders;
    auto existing = findHeader(headers, name);
    if (existing != headers.end()) headers.erase(existing);
    headers.emplace(name, value);
}

void HttpClient::removeDefaultHeader(const std::string& name) {
    auto& headers = impl_->config.defaultHeaders;
    auto existing = findHeader(headers, name);
    if (existing != headers.end()) headers.erase(existing);
}

void HttpClient::setUrlSignIn(bool enabled) { impl_->config.urlSignIn = enabled; }

bool HttpClient::debug() const { return impl_->config.debug; }

void HttpClient::setDebug(bool enabled) { impl_->config.debug = enabled; }
void HttpClient::setCancelCheck(std::function<bool()> check) { impl_->config.cancelCheck = std::move(check); }

// ---------------------------------------------------------------------------
// Requests
// ---------------------------------------------------------------------------

HttpResponse HttpClient::Impl::doGet(const std::string& path, const HttpHeaders& headers,
                             int timeoutSec, int connectTimeoutSec) {
    const Target t = resolve(path);
    const int readSec    = readTimeout(timeoutSec);
    const int connectSec = connectTimeout(connectTimeoutSec);
    const httplib::Headers hdrs = mergeHeaders(headers, t, nullptr);
    logRequest("GET", t);

    Lease lease(*this, t);
    httplib::ClientImpl& cli = lease.client();
    applyTimeouts(cli, connectSec, readSec);
    cli.set_follow_location(config.followRedirects);
    const std::size_t cap = config.maxResponseBytes;
    if (cap > 0) {
        HttpResponse capped;
        bool over = false;
        httplib::Result result = cli.Get(
            t.path, hdrs,
            [&](const httplib::Response& r) {
                capped.status  = r.status;
                capped.headers = convertHeaders(r.headers);
                return true;
            },
            [&](const char* data, size_t n) {
                const std::size_t room = cap - capped.body.size();
                capped.body.append(data, std::min<std::size_t>(n, room));
                over = n > room;
                return !over;
            });
        if (over) {
            cli.stop();  // the rest of the body is still on this connection
            capped.truncated = true;
            // A long error page is still an error, not the content that was asked for.
            const bool redirect = capped.status >= 300 && capped.status < 400;
            if (!capped.ok() && !(redirect && config.returnRedirects)) {
                throw HttpError("GET " + t.url + " returned HTTP " + std::to_string(capped.status) + ": " +
                                    truncateForError(capped.body),
                                t.url, capped.status, capped.body, false,
                                capped.header("Retry-After"));
            }
            return capped;
        }
        if (result) result->body = std::move(capped.body);
        return finish("GET", t, result, connectSec, readSec);
    }
    httplib::Result result = cli.Get(t.path, hdrs);
    return finish("GET", t, result, connectSec, readSec);
}

HttpResponse HttpClient::Impl::doPost(const std::string& path, const std::string& body,
                              const HttpHeaders& headers, int timeoutSec,
                              int connectTimeoutSec, const HttpReplyLimits& limits) {
    const Target t = resolve(path);
    const int readSec    = readTimeout(timeoutSec);
    const int connectSec = connectTimeout(connectTimeoutSec);
    std::string contentType = "application/json";
    const httplib::Headers hdrs = mergeHeaders(headers, t, &contentType);
    logRequest("POST", t);

    Lease lease(*this, t);
    httplib::ClientImpl& cli = lease.client();
    applyTimeouts(cli, connectSec, readSec);
    cli.set_follow_location(false); // only GET follows redirects
    const auto started = std::chrono::steady_clock::now();
    const auto elapsedSec = [&] {
        return std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    };
    if (limits.totalTimeoutSec <= 0 && limits.maxBytes == 0) {
        httplib::Result result = cli.Post(t.path, hdrs, body, contentType);
        return finish("POST", t, result, connectSec, readSec, elapsedSec());
    }

    const auto deadline = started + std::chrono::seconds(limits.totalTimeoutSec);
    // The check below runs only when bytes arrive; this ends a reply that goes quiet, just after it.
    if (limits.totalTimeoutSec > 0) {
        cli.set_max_timeout(static_cast<time_t>(limits.totalTimeoutSec) * 1000 + 50);
    }
    std::string received;
    bool replyBegan = false;
    bool late = false;
    bool over = false;
    httplib::Result result = cli.Post(t.path, hdrs, body, contentType, [&](const char* data, std::size_t n) {
        replyBegan = true;
        late = limits.totalTimeoutSec > 0 && std::chrono::steady_clock::now() >= deadline;
        over = !late && limits.maxBytes > 0 && n > limits.maxBytes - received.size();
        if (late || over) return false;
        received.append(data, n);
        return true;
    });
    // Either timer may notice first, so what arrived decides what is said, not which one did.
    if (limits.totalTimeoutSec > 0 && !result && replyBegan && !over && std::chrono::steady_clock::now() >= deadline) {
        throw HttpError("POST " + t.url + " failed: the reply had started but was not finished " +
                            std::to_string(limits.totalTimeoutSec) +
                            "s after the request was sent, so it was given up on. Try again; if it keeps "
                            "happening, check the service at this URL.",
                        t.url, 0, "", false, "", TransportFailure::Timeout);
    }
    if (over) {
        throw HttpError("POST " + t.url + " stopped: the reply is larger than the " +
                            std::to_string(limits.maxBytes) +
                            "-byte limit set for one reply, so the rest was not read. Check "
                            "that the URL is the service you meant; if replies this large are "
                            "expected, raise the limit (HttpReplyLimits::maxBytes, or "
                            "LemonadeClient::setMaxReplyBytes for a model reply).",
                        t.url);
    }
    if (result) result->body = std::move(received);
    const int waitSec = limits.totalTimeoutSec > 0 ? std::min(readSec, limits.totalTimeoutSec) : readSec;
    return finish("POST", t, result, connectSec, waitSec, elapsedSec());
}

HttpResponse HttpClient::Impl::doPostMultipart(const std::string& path,
                                       const std::vector<HttpMultipartPart>& parts,
                                       const HttpHeaders& headers, int timeoutSec,
                                       int connectTimeoutSec) {
    const Target t = resolve(path);
    const int readSec    = readTimeout(timeoutSec);
    const int connectSec = connectTimeout(connectTimeoutSec);
    std::string ignoredType;
    const httplib::Headers hdrs = mergeHeaders(headers, t, &ignoredType);
    logRequest("POST", t);
    httplib::UploadFormDataItems items;
    for (const auto& p : parts) items.push_back({p.name, p.content, p.filename, p.contentType});

    Lease lease(*this, t);
    httplib::ClientImpl& cli = lease.client();
    applyTimeouts(cli, connectSec, readSec);
    cli.set_follow_location(false); // only GET follows redirects
    httplib::Result result = cli.Post(t.path, hdrs, items);
    return finish("POST", t, result, connectSec, readSec);
}

HttpResponse HttpClient::Impl::doPostStreaming(const std::string& path, const std::string& body,
                                       HttpChunkCallback onChunk,
                                       const HttpHeaders& headers, int timeoutSec,
                                       int connectTimeoutSec) {
    const Target t = resolve(path);
    if (!onChunk) {
        throw HttpError("postStreaming to " + t.url +
                            " requires a chunk callback (got an empty std::function).",
                        t.url);
    }

    const int readSec    = readTimeout(timeoutSec);
    const int connectSec = connectTimeout(connectTimeoutSec);
    std::string contentType = "application/json";
    const httplib::Headers hdrs = mergeHeaders(headers, t, &contentType);
    logRequest("POST (stream)", t);

    int         status       = 0;
    bool        stoppedByCb  = false;
    std::string errorBody;                 // buffered only for non-2xx responses
    HttpHeaders responseHeaders;
    auto        lastByte = std::chrono::steady_clock::now();  // the read timeout counts from here

    // Fires once headers are in, before any body byte reaches the receiver.
    auto responseHandler = [&](const httplib::Response& res) -> bool {
        lastByte        = std::chrono::steady_clock::now();
        status          = res.status;
        responseHeaders = convertHeaders(res.headers);
        return true; // always read the body — needed for error messages
    };

    auto contentReceiver = [&](const char* data, std::size_t len, uint64_t /*offset*/,
                               uint64_t /*total*/) -> bool {
        lastByte = std::chrono::steady_clock::now();
        if (status < 200 || status >= 300) {
            if (errorBody.size() < kMaxErrorBodyChars) {
                errorBody.append(data, std::min(len, kMaxErrorBodyChars - errorBody.size()));
            }
            return true; // drain the error body rather than hand it to the caller
        }
        CancelState* cancel = tlsCancel;
        if (cancel == nullptr) {
            const bool keepGoing = onChunk(data, len);
            if (!keepGoing) stoppedByCb = true;
            return keepGoing;
        }
        // Held across the call, so the caller can't leave while its callback is running.
        std::lock_guard<std::mutex> lock(cancel->mu);
        if (cancel->abandoned) return false;
        const bool keepGoing = onChunk(data, len);
        if (!keepGoing) stoppedByCb = true;
        return keepGoing;
    };

    Lease lease(*this, t);
    httplib::ClientImpl& cli = lease.client();
    applyTimeouts(cli, connectSec, readSec);
    cli.set_follow_location(false); // only GET follows redirects

    httplib::Request req;
    req.method  = "POST";
    req.path    = t.path;
    req.headers = hdrs;
    req.set_header("Content-Type", contentType);
    req.body             = body;
    req.response_handler = responseHandler;
    req.content_receiver = contentReceiver;

    const auto started = std::chrono::steady_clock::now();
    lastByte = started;
    httplib::Result result = cli.send(req);
    const auto ended = std::chrono::steady_clock::now();
    const double elapsed = std::chrono::duration<double>(ended - started).count();
    const double silent = std::chrono::duration<double>(ended - lastByte).count();

    // A callback-requested stop surfaces as Error::Canceled — that is normal
    // completion (e.g. an SSE [DONE] sentinel), not a transport failure.
    const bool canceledByUs =
        !result && result.error() == httplib::Error::Canceled && stoppedByCb;

    if (!result && !canceledByUs) {
        const char* tail = isTlsError(result.error())
                               ? "."
                               : ". Check that the service is running and that the URL is correct.";
        throw HttpError("POST " + t.url + " streaming failed: " +
                            describeError(result.error(), connectSec, readSec, elapsed, true, silent) +
                            tail,
                        t.url, 0, "", isCertificateRejection(result.error()), "",
                        closedEarly(result.error(), readSec, silent)    ? TransportFailure::Dropped
                        : result.error() == httplib::Error::Read ? TransportFailure::Timeout
                                                                 : TransportFailure::None);
    }

    if (status < 200 || status >= 300) {
        std::string retryAfter;
        if (const auto it = findHeader(responseHeaders, "Retry-After"); it != responseHeaders.end()) {
            retryAfter = it->second;
        }
        throw HttpError("POST " + t.url + " returned HTTP " + std::to_string(status) +
                            (errorBody.empty() ? std::string(" with an empty body")
                                               : ": " + truncateForError(errorBody)),
                        t.url, status, errorBody, false, retryAfter);
    }

    HttpResponse response;
    response.status  = status;
    response.headers = std::move(responseHeaders);
    return response; // body stayed with the callback
}

HttpResponse HttpClient::Impl::cancellable(const std::shared_ptr<Impl>& impl, const char* method,
                                           const std::string& path,
                                           std::function<HttpResponse(Impl&)> request) {
    const std::function<bool()> check = impl->config.cancelCheck;
    if (!check) return request(*impl);
    // Preparing a large upload can take time. Never start its worker if
    // cancellation was already requested while assembling the body.
    if (check()) {
        const auto url = impl->resolve(path).url;
        throw HttpCancelledBeforeSend(std::string(method) + " " + url + " was cancelled before sending.", url);
    }

    auto state = std::make_shared<CancelState>();
    std::thread worker([impl, state, request] {
        tlsCancel = state.get();
        HttpResponse       response;
        std::exception_ptr error;
        try {
            response = request(*impl);
        } catch (...) {
            error = std::current_exception();
        }
        tlsCancel = nullptr;
        std::lock_guard<std::mutex> lock(state->mu);
        state->response = std::move(response);
        state->error    = error;
        state->done     = true;
        state->cv.notify_all();
    });

    std::unique_lock<std::mutex> lock(state->mu);
    while (!state->cv.wait_for(lock, std::chrono::milliseconds(100), [&] { return state->done; })) {
        lock.unlock();
        const bool stop = check();
        lock.lock();
        if (!stop || state->done) continue;
        state->abandoned = true;
        // On a thread of its own: closing waits for a connection attempt in progress to finish.
        std::thread([state] {
            std::lock_guard<std::mutex> stopping(state->stopMu);
            httplib::ClientImpl* client = nullptr;
            {
                std::lock_guard<std::mutex> held(state->mu);
                client = state->client;
            }
            if (client != nullptr) client->stop();
        }).detach();
        // Closing the socket ends a blocked read on Linux and macOS, and the helper is back at once.
        // On Windows it does not, so the helper is left to end with the server's reply or the timeout.
        const bool back = state->cv.wait_for(lock, std::chrono::milliseconds(300), [&] { return state->done; });
        lock.unlock();
        if (back) worker.join();
        else worker.detach();
        const auto url = impl->resolve(path).url;
        throw HttpCancelledError(std::string(method) + " " + url + " was cancelled before the server answered.", url);
    }
    lock.unlock();
    worker.join();
    if (state->error) std::rethrow_exception(state->error);
    return std::move(state->response);
}

HttpResponse HttpClient::get(const std::string& path, const HttpHeaders& headers,
                             int timeoutSec, int connectTimeoutSec) {
    return Impl::cancellable(impl_, "GET", path, [=](Impl& impl) {
        return impl.doGet(path, headers, timeoutSec, connectTimeoutSec);
    });
}

HttpResponse HttpClient::post(const std::string& path, const std::string& body,
                              const HttpHeaders& headers, int timeoutSec,
                              int connectTimeoutSec) {
    return Impl::cancellable(impl_, "POST", path, [=](Impl& impl) {
        return impl.doPost(path, body, headers, timeoutSec, connectTimeoutSec);
    });
}

HttpResponse HttpClient::postWithLimits(const std::string& path, const std::string& body,
                                        const HttpReplyLimits& limits, const HttpHeaders& headers,
                                        int timeoutSec, int connectTimeoutSec) {
    return Impl::cancellable(impl_, "POST", path, [=](Impl& impl) {
        return impl.doPost(path, body, headers, timeoutSec, connectTimeoutSec, limits);
    });
}

HttpResponse HttpClient::postMultipart(const std::string& path,
                                       const std::vector<HttpMultipartPart>& parts,
                                       const HttpHeaders& headers, int timeoutSec,
                                       int connectTimeoutSec) {
    return Impl::cancellable(impl_, "POST", path, [=](Impl& impl) {
        return impl.doPostMultipart(path, parts, headers, timeoutSec, connectTimeoutSec);
    });
}

HttpResponse HttpClient::postMultipartWithLimits(const std::string& path,
                                                  const std::vector<HttpMultipartPart>& parts,
                                                  const HttpReplyLimits& limits) {
    httplib::UploadFormDataItems items;
    for (const auto& part : parts) items.push_back({part.name, part.content, part.filename, part.contentType});
    const httplib::MultipartFormDataWriter writer;
    return postWithLimits(path, writer.serialize(items), limits, {{"Content-Type", writer.content_type()}});
}

HttpResponse HttpClient::postStreaming(const std::string& path, const std::string& body,
                                       HttpChunkCallback onChunk,
                                       const HttpHeaders& headers, int timeoutSec,
                                       int connectTimeoutSec) {
    return Impl::cancellable(impl_, "POST", path, [=](Impl& impl) {
        return impl.doPostStreaming(path, body, onChunk, headers, timeoutSec, connectTimeoutSec);
    });
}

} // namespace gaia
