// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <cstddef>
#include <string>
#include <utility>

#include "gaia/export.h"

namespace gaia {

/// How visible() writes a field. Prose keeps its line breaks; Line codes them.
/// Name (a path, URL, id, program or "always allow" label) codes every character
/// kept in prose and every variation selector too, CR included, as Python's
/// visible_strict does; Command does the same to a command's words but keeps
/// its tabs and line breaks.
enum class Shown { Prose, Line, Name, Command };

/// Characters that hide or reorder text written as [U+XXXX], as the Python agent's
/// approval cards show them, so the card reads as the call. Bytes that aren't
/// UTF-8 pass through unchanged. Both transports' approval prompts and the automation card summary go through it.
GAIA_API std::string visible(const std::string& raw, Shown how = Shown::Prose);

/// Only the hidden or reordering characters (bidi controls, zero-width spaces, and the
/// like) written as [U+XXXX]; everything else, line breaks and joiners included, is kept.
GAIA_API std::string codeHiddenCharacters(const std::string& raw);

/// One code point decoded from s at i, with its byte length. Length 0 when s[i]
/// starts no valid UTF-8: a stray byte, a cut-off sequence, an overlong form, a
/// surrogate, or a value past U+10FFFF.
GAIA_API std::pair<char32_t, size_t> decodeUtf8At(const std::string& s, size_t i);

/// How many bytes at the end of s start a UTF-8 character that could still be
/// completed by more bytes. A start that can never become valid counts 0.
GAIA_API size_t unfinishedUtf8Tail(const std::string& s);

}  // namespace gaia
