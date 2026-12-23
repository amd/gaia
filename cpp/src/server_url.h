// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Which server a Lemonade URL names, compared the way Python's lemonade_client does.

#pragma once

#include <string>

#include "text_util.h"

namespace gaia {

struct ServerIdentity {
    std::string scheme;
    std::string host;
    int         port = 0;
    std::string path;
    bool        valid = false;
};

inline ServerIdentity parseServerIdentity(const std::string& rawUrl) {
    ServerIdentity id;
    std::string s = detail::trim(rawUrl);
    const auto sep = s.find("://");
    if (sep == std::string::npos) return id;
    id.scheme = detail::lowerAscii(s.substr(0, sep));
    if (id.scheme != "http" && id.scheme != "https") return id;
    std::string rest = s.substr(sep + 3);
    const auto slash = rest.find('/');
    std::string authority = slash == std::string::npos ? rest : rest.substr(0, slash);
    id.path = slash == std::string::npos ? "" : rest.substr(slash);
    while (!id.path.empty() && id.path.back() == '/') id.path.pop_back();
    if (const auto at = authority.rfind('@'); at != std::string::npos) authority = authority.substr(at + 1);
    const auto bracketEnd = authority.rfind(']');
    const auto colon = authority.find(':', bracketEnd == std::string::npos ? 0 : bracketEnd);
    id.port = id.scheme == "https" ? 443 : 80;
    if (colon != std::string::npos) {
        id.host = authority.substr(0, colon);
        try {
            id.port = std::stoi(authority.substr(colon + 1));
        } catch (...) {
            return id;
        }
    } else {
        id.host = authority;
    }
    if (id.host.size() >= 2 && id.host.front() == '[' && id.host.back() == ']') {
        id.host = id.host.substr(1, id.host.size() - 2);
    }
    id.host = detail::lowerAscii(id.host);
    if (id.host.empty()) return id;
    if (id.host == "127.0.0.1" || id.host == "::1") id.host = "localhost";
    id.valid = true;
    return id;
}

// Mirrors Python _is_local_url(): a Lemonade on this machine.
inline bool isLocalServerUrl(const std::string& baseUrl) {
    const ServerIdentity id = parseServerIdentity(baseUrl);
    return id.valid && (id.host == "localhost" || id.host == "0.0.0.0" || id.host.rfind("127.", 0) == 0);
}

}  // namespace gaia
