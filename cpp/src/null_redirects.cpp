// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Its own file so the command checks can use it without linking the process runner.

#include "gaia/process.h"

#include <algorithm>
#include <cstring>
#include <string>

#include "text_util.h"

namespace gaia {

namespace {
bool isCmdNullName(const std::string& name) {
    const std::string word = detail::lowerAscii(name);
    return word == "nul" || word == "nul:" || word == "\\\\.\\nul";
}
}  // namespace

std::string rewriteCmdNullRedirects(const std::string& written) {
    std::string command = written;
#ifdef _WIN32
    // Git Bash drops these itself. Gone before any check, every check reads the line the way it runs.
    command.erase(std::remove(command.begin(), command.end(), '\r'), command.end());
#endif
    std::string out;
    out.reserve(command.size());
    const size_t n = command.size();
    char quote = 0;
    bool heredoc = false;
    size_t i = 0;
    while (i < n) {
        const char c = command[i];
        // A heredoc body is data (often a .bat being written), so nothing after it is touched.
        if (heredoc) {
            out.append(command, i, std::string::npos);
            break;
        }
        if (quote) {
            out += c;
            if (c == quote) quote = 0;
            else if (quote == '"' && c == '\\' && i + 1 < n) out += command[++i];
            ++i;
            continue;
        }
        if (c == '\'' || c == '"') {
            quote = c;
            out += c;
            ++i;
            continue;
        }
        if (c == '\\' && i + 1 < n) {
            out += c;
            out += command[i + 1];
            i += 2;
            continue;
        }
        if (c == '<' && i + 1 < n && command[i + 1] == '<') {
            const size_t len = (i + 2 < n && command[i + 2] == '<') ? 3 : 2;
            out.append(command, i, len);
            i += len;
            if (len == 2) {
                const size_t eol = command.find('\n', i);
                if (eol == std::string::npos) {
                    out.append(command, i, std::string::npos);
                    break;
                }
                out.append(command, i, eol + 1 - i);
                i = eol + 1;
                heredoc = true;
            }
            continue;
        }
        size_t opEnd = i;
        if (c == '>') {
            opEnd = i + 1;
            if (opEnd < n && (command[opEnd] == '>' || command[opEnd] == '|')) ++opEnd;
        } else if (c == '<') {
            opEnd = i + 1;
        } else if (c == '&' && i + 1 < n && command[i + 1] == '>') {
            opEnd = i + 2;
            if (opEnd < n && command[opEnd] == '>') ++opEnd;
        }
        if (opEnd == i) {
            out += c;
            ++i;
            continue;
        }
        size_t start = opEnd;
        while (start < n && (command[start] == ' ' || command[start] == '\t')) ++start;
        size_t end = start;
        while (end < n && std::strchr(" \t\r\n;&|()<>'\"", command[end]) == nullptr) ++end;
        out.append(command, i, start - i);
        // A quote carries the name on: >nul'x' writes nulx.
        const bool whole = end == n || (command[end] != '\'' && command[end] != '"');
        if (whole && isCmdNullName(command.substr(start, end - start))) {
            out += "/dev/null";
        } else {
            out.append(command, start, end - start);
        }
        i = end;
    }
    return out;
}

}  // namespace gaia
