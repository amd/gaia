// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A shell line read loosely, for the checks that must also see what a strict split gives up on.

#pragma once

#include <cstddef>
#include <string>
#include <vector>

namespace gaia::detail {

struct ShellWords {
    std::vector<std::vector<std::string>> segments{{}};
    std::vector<std::string> inputs;  // words after `<`
};

/// Words by segment: any shell's operators end a command, `$(` and backquotes open one, and a
/// redirection's target is set aside. Quotes are removed and nothing is expanded.
ShellWords shellWords(const std::string& command);

/// `word` as a program name: lower case, no folder, no .exe/.com/.cmd/.bat.
std::string programName(std::string word);

/// Where the program of `segment` is, past variable settings, wrappers (sudo, env, xargs) and
/// their options; segment.size() when it names none.
size_t programIndex(const std::vector<std::string>& segment);

/// What a read of many files at once takes in.
struct FolderWideRead {
    std::string file;       // the credential file it reaches, "" for none
    std::string folder;     // the folder that could not be checked to its end, "" when it could
    bool search = false;    // a recursive search, not a wildcard
    explicit operator bool() const { return !file.empty() || !folder.empty(); }
};

/// The credential file `words` (program first, spelled as programName() gives it) reaches from
/// `cwd`: through a wildcard given to a program that prints or searches file contents, or
/// through a search down a folder (grep -r, rg, find -exec).
FolderWideRead folderWideCredentialRead(const std::vector<std::string>& words, const std::string& cwd);

}  // namespace gaia::detail
