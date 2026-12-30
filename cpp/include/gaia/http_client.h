// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// General-purpose HTTP client for GAIA C++ tools and agents.
//
// The transport (cpp-httplib) is a PRIVATE dependency compiled into gaia_core:
// this header must never include it, so consumers do not pay for a 10k-line
// header in every translation unit. All transport state lives behind a pimpl.

#pragma once

#include <cstddef>
#include <functional>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/export.h"

namespace gaia {

/// Request or response header map. Keys are matched case-insensitively when
/// merging and when reading (see HttpResponse::header()), and are sent with the
/// casing you supplied. Repeated response fields are comma-joined, so a
/// multi-value `Set-Cookie` is not round-trippable through this type.
using HttpHeaders = std::map<std::string, std::string>;

/// Streaming body callback. Return false to stop reading — that is treated as
/// normal completion, not an error (e.g. an SSE `[DONE]` sentinel).
/// One part of a multipart/form-data body (a field, or a file when filename is set).
struct HttpMultipartPart {
    std::string name;
    std::string content;
    std::string filename;
    std::string contentType;
};

using HttpChunkCallback = std::function<bool(const char* data, std::size_t len)>;

// ---- Response ----

struct GAIA_API HttpResponse {
    int         status = 0;
    std::string body;
    HttpHeaders headers;

    /// True when the body stopped at HttpClientConfig::maxResponseBytes and the rest was not read.
    bool truncated = false;

    bool ok() const { return status >= 200 && status < 300; }

    /// Case-insensitive header lookup. Returns `fallback` when absent.
    std::string header(const std::string& name, const std::string& fallback = "") const;
};

/// Limits on one reply read whole (HttpClient::postWithLimits). 0 leaves a limit off.
struct GAIA_API HttpReplyLimits {
    /// Seconds for the whole reply, measured from the start of the request.
    /// Incoming bytes restart the read timeout. They do not extend this limit,
    /// which also applies when the server stops sending.
    int totalTimeoutSec = 0;

    /// Largest reply body kept, in bytes. A larger one is an error, not a shortened reply.
    std::size_t maxBytes = 0;
};

/// `url` with its `user:password@` sign-in part shown as `***@`, for messages and logs.
/// Requests keep the full address: HttpClient sends that part as Basic authorization.
GAIA_API std::string redactUrlCredentials(const std::string& url);

// ---- Error ----

/// Why a request never got a response, when the transport can say.
///
/// Typed so a caller (a status ping, say) can tell a failed connection from a
/// wrong address or a slow one without parsing what().
enum class TransportFailure {
    None,           // a response arrived, or the cause is not a transport one
    BadAddress,     // the URL could not be parsed, or its address family is unsupported
    ConnectFailed,  // no connection: refused, unresolved host, no route, or connect timeout
    Timeout,        // no complete response: a read/write timeout or a mid-request reset
    Dropped,        // a streamed reply whose connection closed before it was complete
    EndedEarly,     // a streamed reply that ended cleanly, but before the model said it was finished
};

/// Thrown for every HTTP failure: connection refused, timeout, TLS
/// unavailable, or a non-2xx status. There is no silent fallback — the client
/// never returns an empty or default response when a request fails.
///
/// what() names the method, the full URL, and the failure mode.
class GAIA_API HttpError : public std::runtime_error {
public:
    HttpError(const std::string& message, std::string url, int status = 0,
              std::string body = "", bool certificateRejected = false,
              std::string retryAfter = "",
              TransportFailure transport = TransportFailure::None);

    /// Full URL of the failed request (scheme, host, port, path).
    const std::string& url() const noexcept { return url_; }

    /// HTTP status, or 0 when the request failed before a response arrived.
    int status() const noexcept { return status_; }

    /// Response body for a non-2xx status; empty otherwise. Streamed responses
    /// buffer at most 512 bytes of it.
    const std::string& body() const noexcept { return body_; }

    /// True when the server's TLS certificate failed verification (untrusted,
    /// expired, self-signed, or for another host name). Sending the request
    /// again can't change that.
    bool certificateRejected() const noexcept { return certificateRejected_; }

    /// The Retry-After header of the answer, when the server sent one (429,
    /// 503); empty otherwise. Unparsed: it is seconds or an HTTP-date.
    const std::string& retryAfter() const noexcept { return retryAfter_; }

    /// Why no response arrived, typed. None when one did, or when the cause is
    /// not a transport one (TLS, a non-2xx status, cancellation).
    TransportFailure transport() const noexcept { return transport_; }

private:
    std::string url_;
    int         status_;
    std::string body_;
    bool        certificateRejected_;
    std::string retryAfter_;
    TransportFailure transport_;
};

/// The caller's cancel check stopped this request before it started or
/// while waiting for a response. Server and transport failures stay HttpError.
class GAIA_API HttpCancelledError : public HttpError {
public:
    using HttpError::HttpError;
};

/// The cancel check fired before the HTTP worker started. There is no provider call to price.
class GAIA_API HttpCancelledBeforeSend : public HttpCancelledError {
public:
    using HttpCancelledError::HttpCancelledError;
};

// ---- Config ----

struct GAIA_API HttpClientConfig {
    /// Base URL prepended to relative request paths, e.g.
    /// "http://localhost:13305/api/v1". Joined to the path with exactly one
    /// '/'; otherwise used verbatim (no /api/v1-style normalization).
    std::string baseUrl;

    /// Read timeout in seconds, must be > 0 (per-request override available).
    int timeoutSec = 30;

    /// Connection timeout in seconds, must be > 0 (per-request override available).
    int connectTimeoutSec = 30;

    /// Sent on every request; per-request headers of the same name win
    /// (matched case-insensitively).
    HttpHeaders defaultHeaders;

    /// Send a base URL's user:password@ as `Authorization: Basic`, unless an
    /// Authorization header is set. Off when the endpoint key travels in a named
    /// header, so a request never carries two credentials.
    bool urlSignIn = true;

    /// https only: verify the server certificate.
    bool verifyTls = true;

    /// GET only: follow 3xx redirects (across hosts too). Off by default so an
    /// API client never sends its headers somewhere it did not name.
    bool followRedirects = false;

    /// Return 3xx responses (Location in headers) instead of throwing, so a
    /// caller can vet each redirect target itself.
    bool returnRedirects = false;

    /// https only: custom CA bundle path (empty → system trust store).
    std::string caCertPath;

    /// A kept connection idle for longer than this is reopened rather than
    /// reused, since a server may have dropped it without saying so. Shorter
    /// than the 5 seconds many servers keep an idle connection for.
    int keepAliveIdleSec = 4;

    /// Log method and URL to stderr.
    bool debug = false;

    /// Host name to address: connect to this address for that name instead of
    /// looking the name up, so a check made on an address still holds for the
    /// request. The name is still sent as Host and used for TLS.
    std::map<std::string, std::string> hostAddresses;

    /// GET only: stop reading a response body at this many bytes and return what
    /// arrived with HttpResponse::truncated set, so a huge or endless page can't
    /// fill memory. 0 reads it all.
    std::size_t maxResponseBytes = 0;

    /// Asked about ten times a second while a request is in flight. Once it
    /// returns true the caller gets HttpCancelledError without waiting for a
    /// whole read timeout; the request itself is closed, or left to end alone
    /// where a blocked read can't be interrupted (Windows).
    std::function<bool()> cancelCheck;
};

// ---- Client ----

/// Blocking HTTP/HTTPS client.
///
///   HttpClient http({"https://api.example.com"});
///   HttpResponse r = http.get("/v1/models", {{"Authorization", "Bearer …"}});
///
/// A request `path` may also be an absolute URL ("http://…" / "https://…"),
/// in which case the configured base URL is ignored.
///
/// HTTPS requires an OpenSSL-enabled build (auto-detected by CMake); an https
/// URL on an HTTP-only build throws HttpError rather than downgrading.
///
/// The connection to each server is kept open and reused by later requests,
/// so an https server costs one TLS set-up per client, not one per request.
/// Reuse only happens within one HttpClient: keep the instance, don't
/// rebuild it per call.
///
/// Requests may run on several threads at once (one that finds the kept
/// connection busy opens its own); changing configuration may not.
class GAIA_API HttpClient {
public:
    /// @throws std::invalid_argument if a configured timeout is not positive
    explicit HttpClient(const HttpClientConfig& config = {});

    /// Convenience constructor — base URL with default timeouts.
    explicit HttpClient(const std::string& baseUrl);

    ~HttpClient();

    HttpClient(const HttpClient&)            = delete;
    HttpClient& operator=(const HttpClient&) = delete;
    HttpClient(HttpClient&&) noexcept;
    HttpClient& operator=(HttpClient&&) noexcept;

    /// GET `path`.
    /// @param timeoutSec         Read timeout override (0 → config value)
    /// @param connectTimeoutSec  Connect timeout override (0 → config value)
    /// @throws HttpError on connection failure, timeout, or non-2xx status
    HttpResponse get(const std::string& path, const HttpHeaders& headers = {},
                     int timeoutSec = 0, int connectTimeoutSec = 0);

    /// POST `body` to `path`. Content-Type defaults to "application/json"
    /// unless `headers` supplies one.
    /// @throws HttpError on connection failure, timeout, or non-2xx status
    HttpResponse post(const std::string& path, const std::string& body,
                      const HttpHeaders& headers = {}, int timeoutSec = 0,
                      int connectTimeoutSec = 0);

    /// Like post(), but stops when the reply takes longer than `limits.totalTimeoutSec`
    /// or grows larger than `limits.maxBytes`.
    /// @throws HttpError as post() does, and when a limit is passed (status() is 0)
    HttpResponse postWithLimits(const std::string& path, const std::string& body,
                                const HttpReplyLimits& limits, const HttpHeaders& headers = {},
                                int timeoutSec = 0, int connectTimeoutSec = 0);

    /// POST `body` to `path` and hand each response chunk to `onChunk` as it
    /// arrives (SSE and other streamed responses).
    ///
    /// The returned HttpResponse carries the status and headers; its body is
    /// empty because the payload went to the callback. `onChunk` returning
    /// false stops the read and completes normally. On a non-2xx status the
    /// error body is buffered and reported through HttpError instead of being
    /// passed to `onChunk`.
    ///
    /// @throws HttpError on connection failure, timeout, or non-2xx status
    /// POST multipart/form-data (file uploads such as /audio/transcriptions).
    HttpResponse postMultipart(const std::string& path, const std::vector<HttpMultipartPart>& parts,
                               const HttpHeaders& headers = {}, int timeoutSec = 0,
                               int connectTimeoutSec = 0);

    /// Upload a file and bound both the time and size of the response, as in postWithLimits().
    HttpResponse postMultipartWithLimits(const std::string& path, const std::vector<HttpMultipartPart>& parts,
                                         const HttpReplyLimits& limits);

    HttpResponse postStreaming(const std::string& path, const std::string& body,
                               HttpChunkCallback onChunk,
                               const HttpHeaders& headers = {}, int timeoutSec = 0,
                               int connectTimeoutSec = 0);

    const std::string& baseUrl() const;
    void setBaseUrl(const std::string& url);

    /// Add or replace a header sent on every request.
    void setDefaultHeader(const std::string& name, const std::string& value);
    void removeDefaultHeader(const std::string& name);
    /// See HttpClientConfig::urlSignIn.
    void setUrlSignIn(bool enabled);

    bool debug() const;
    void setDebug(bool enabled);
    /// See HttpClientConfig::cancelCheck. Set before a request starts, not during one.
    void setCancelCheck(std::function<bool()> check);

private:
    struct Impl;
    std::shared_ptr<Impl> impl_;  // shared with a request left to finish alone after a cancel
};

} // namespace gaia
