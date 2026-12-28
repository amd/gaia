// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace testsupport {

inline std::uint32_t zipCrc32(const std::string& data) {
    std::uint32_t crc = 0xFFFFFFFFu;
    for (unsigned char b : data) {
        crc ^= b;
        for (int i = 0; i < 8; ++i) crc = (crc & 1u) ? (crc >> 1) ^ 0xEDB88320u : (crc >> 1);
    }
    return ~crc;
}

inline std::string buildStoredZip(const std::vector<std::pair<std::string, std::string>>& entries) {
    auto put16 = [](std::string& out, std::uint16_t v) {
        out.push_back(static_cast<char>(v & 0xFFu));
        out.push_back(static_cast<char>((v >> 8) & 0xFFu));
    };
    auto put32 = [](std::string& out, std::uint32_t v) {
        for (int i = 0; i < 4; ++i) out.push_back(static_cast<char>((v >> (i * 8)) & 0xFFu));
    };

    std::string body;
    std::string central;
    for (const auto& [name, data] : entries) {
        const std::uint32_t offset = static_cast<std::uint32_t>(body.size());
        const std::uint32_t crc = zipCrc32(data);
        const std::uint32_t size = static_cast<std::uint32_t>(data.size());
        const std::uint16_t nameLen = static_cast<std::uint16_t>(name.size());

        put32(body, 0x04034B50u);
        put16(body, 20);
        put16(body, 0);
        put16(body, 0);
        put16(body, 0);
        put16(body, 0x5C21);
        put32(body, crc);
        put32(body, size);
        put32(body, size);
        put16(body, nameLen);
        put16(body, 0);
        body += name;
        body += data;

        put32(central, 0x02014B50u);
        put16(central, 20);
        put16(central, 20);
        put16(central, 0);
        put16(central, 0);
        put16(central, 0);
        put16(central, 0x5C21);
        put32(central, crc);
        put32(central, size);
        put32(central, size);
        put16(central, nameLen);
        put16(central, 0);
        put16(central, 0);
        put16(central, 0);
        put16(central, 0);
        put32(central, 0);
        put32(central, offset);
        central += name;
    }

    const std::uint32_t cdOffset = static_cast<std::uint32_t>(body.size());
    const std::uint32_t cdSize = static_cast<std::uint32_t>(central.size());
    const std::uint16_t count = static_cast<std::uint16_t>(entries.size());

    std::string eocd;
    put32(eocd, 0x06054B50u);
    put16(eocd, 0);
    put16(eocd, 0);
    put16(eocd, count);
    put16(eocd, count);
    put32(eocd, cdSize);
    put32(eocd, cdOffset);
    put16(eocd, 0);

    return body + central + eocd;
}

}  // namespace testsupport
