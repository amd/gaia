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
/// @p keepLines puts kHiddenRest on each further line of a value, so line numbers stay right.
GAIA_API std::string redactConfigSecrets(const std::string& text, bool keepLines = false);

/// True when redactFileText() would change @p text.
GAIA_API bool holdsCredentials(const std::string& text);

/// True for a file the agent may not read by name: ".env", "id_rsa", "*.pem" and the like.
/// On Windows the name is judged as Windows opens it, so ".env." and ".env::$DATA" count.
GAIA_API bool isCredentialFileName(const std::string& name);

/// True for a credential file made of named settings (".env", ".env.staging", "secrets.yaml",
/// "terraform.tfstate"), which can be shown by name; false for one that is a secret itself.
GAIA_API bool isCredentialSettingsName(const std::string& name);

/// True when @p path is such a file outside the credential folders, judged by the real file's name.
GAIA_API bool isCredentialSettingsFile(const std::string& path);

/// What stands in for a value credentialSettingNames() leaves out.
GAIA_API extern const char* const kHiddenValue;

/// What stands in for each further line of a hidden value that runs over several lines.
GAIA_API extern const char* const kHiddenRest;

/// @p text with its setting names and section headings kept and every value and every line it
/// doesn't recognize hidden. One line out for each line in; line breaks come back as "\n".
GAIA_API std::string credentialSettingNames(const std::string& text);

/// The credential folder @p path is in (~/.ssh, ~/.gnupg, ~/.aws, ~/.azure, ~/.kube, ~/.docker
/// or gcloud's), as written or once links are resolved; "" when it is in none. Every file
/// there is a key or a tool's credentials, whatever it is called (~/.ssh/config, ~/.kube/config).
/// `bySpelling` judges the name as written and leaves the path untouched, for a network share.
GAIA_API std::string credentialFolderOf(const std::string& path, bool bySpelling = false);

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
