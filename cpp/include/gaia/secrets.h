// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Credential-shaped text detection, ported from Python's MemoryMixin
// (_CREDENTIAL_PATTERNS and _card_spans). A backstop, not a guarantee: it
// catches known key prefixes, keyword-adjacent secrets, PINs, card security
// codes, SSNs, and card numbers that pass the issuer, grouping and Luhn checks.
// Only ASCII digits are read as card digits.
//
// Also the masking of tool results, ported from Python's credential_shapes:
// provider tokens, URL userinfo, secret query values and credential-file lines.

#pragma once

#include <cstddef>
#include <filesystem>
#include <functional>
#include <string>
#include <utility>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// Sorted, merged [begin, end) byte ranges of credential-shaped text.
GAIA_API std::vector<std::pair<std::size_t, std::size_t>> credentialSpans(const std::string& text);

/// True when @p text carries anything credentialSpans() finds.
GAIA_API bool looksLikeCredential(const std::string& text);

/// @p text with each credential span replaced by "[secret removed]".
GAIA_API std::string maskCredentials(const std::string& text);

/// True when @p text keeps a secret value @p request states ("my wifi password is X"), even
/// the bare value: Python's MemoryMixin._holds_request_secret.
GAIA_API bool holdsRequestSecret(const std::string& text, const std::string& request);

/// @p text with URL userinfo, secret query values and provider tokens replaced by "[redacted]".
GAIA_API std::string redactCredentials(const std::string& text);

/// redactCredentials() for text read out of a file: a bare login name ("git@"),
/// a placeholder ("?key={api_key}") and a hyphenated name ("sk-learn-...") stay.
GAIA_API std::string redactFileText(const std::string& text);

/// Settings file text with named secret values hidden before chunking and embedding.
GAIA_API std::string redactConfigSecrets(const std::string& text);

/// True when redactFileText() would change @p text.
GAIA_API bool holdsCredentials(const std::string& text);

/// True for a file the agent may not read by name: ".env", "id_rsa", "*.pem" and the like.
/// On Windows the name is judged as Windows opens it, so ".env." and ".env::$DATA" count.
GAIA_API bool isCredentialFileName(const std::string& name);

/// The credential folder @p path is in (~/.ssh, ~/.gnupg, ~/.aws, ~/.azure, ~/.kube, ~/.docker
/// or gcloud's), as written or once links are resolved; "" when it is in none. Every file
/// there is a key or a tool's credentials, whatever it is called (~/.ssh/config, ~/.kube/config).
/// `bySpelling` judges the name as written and leaves the path untouched, for a network share.
GAIA_API std::string credentialFolderOf(const std::string& path, bool bySpelling = false);

/// Why @p path is one of the files that decide what GAIA may do or sign in as, "" when it isn't:
/// the added skills' record (skill-lock.json), the apps' and the daemon's tokens, and each sign-in
/// file an added skill's setup recorded. No approval opens one. `bySpelling` is as in credentialFolderOf().
GAIA_API std::string gaiaPrivateFileReason(const std::string& path, bool bySpelling = false);

/// The same question for a file met while walking a folder: judged as written, links not followed.
GAIA_API bool isGaiaPrivateFile(const std::filesystem::path& file);

/// Why a shell command that names one of those files, in any role, may not run; "" when it names none.
/// A path `outsideShare` is true for (by default, any share but the one `cwd` is on) is judged by its spelling.
GAIA_API std::string shellPrivateFileRefusal(const std::string& command, const std::string& cwd, bool posixShell,
                                             const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// "" when the agent may open @p path; else why a credential file stays closed. Judged by
/// the real file's name, so a link called notes.txt to .env is refused too, and by
/// credentialFolderOf(), which also describes `bySpelling`.
GAIA_API std::string credentialFileReason(const std::string& path, bool bySpelling = false);

/// @p text with each line a search printed from a credential file ("./.env:3:KEY=...")
/// cut after its file-name prefix and ended with "[credential file content hidden]".
GAIA_API std::string maskCredentialFileLines(const std::string& text);

/// Command output: maskCredentialFileLines(), a .netrc line's password and account, then redactCredentials()
/// on every string in @p value.
GAIA_API json redactToolOutput(json value);

/// File content: redactFileText() on every string in @p value; lines are never hidden.
GAIA_API json redactFileContent(json value);

/// @p value as the model may see it from @p tool: redactToolOutput() for a tool
/// that prints what a command wrote (bash_execute, git_*), else redactFileContent().
GAIA_API json redactToolResult(const std::string& tool, json value);

}  // namespace gaia
