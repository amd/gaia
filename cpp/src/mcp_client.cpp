// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/mcp_client.h"
#include "gaia/json_utils.h"
#include "gaia/approval_text.h"  // visible()
#include "gaia/keyring.h"
#include "gaia/process.h"
#include "gaia/utf8.h"
#include "mcp_limits.h"
#include "pipe_write.h"
#include "tool_limits.h"
#include "gaia/secrets.h"
#include "process_tree.h"
#include "text_util.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <iterator>
#include <mutex>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <thread>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "win_utf8.h"
#else
#include <cerrno>
#include <fcntl.h>
#include <signal.h>
#include <poll.h>
#include <sys/wait.h>
#include <unistd.h>

extern char** environ;  // not declared by every libc's unistd.h
#endif

namespace gaia {

using detail::kMcpMaxServerTimeoutSec;

std::chrono::milliseconds MCPTransport::totalCallLimit(int timeoutSec) const {
    if (totalLimitForTest_.count() > 0) return totalLimitForTest_;
    return std::chrono::seconds(detail::mcpTotalCallLimit(timeoutSec));
}

namespace {
// "10" for ten seconds, "0.7" for 700 ms.
std::string secondsText(std::chrono::milliseconds t) {
    std::ostringstream out;
    out << t.count() / 1000.0;
    return out.str();
}

// A message as --debug prints it: stderr reaches logs, so every string in it is masked first.
std::string debugDump(const json& message) {
    return redactToolOutput(message).dump(2, ' ', false, json::error_handler_t::replace);
}
}  // namespace

// ---- MCP tool confirmation classifier ----

namespace {

// Verb tokens that indicate a tool changes state (filesystem, git/GitHub,
// process execution, Slack, SQL, containers). A tool whose name contains any
// of these is gated behind confirmation even if the server claims it is
// read-only — a server-supplied `readOnlyHint` is a claim, not a proof.
//
// Sibling gate in the Python SDK: TOOLS_REQUIRING_CONFIRMATION in
// src/gaia/agents/base/agent.py — keep the two vocabularies aligned.
//
// `start` and `interact` are here because desktop-commander's remote-code-
// execution tools are named `start_process` / `interact_with_process`; `bash`,
// `powershell`, `click` and `type` because shell and desktop-driving tools
// often carry no conventional verb at all.
const std::set<std::string>& mutatingVerbs() {
    static const std::set<std::string> kVerbs = {
        "add",        "alter",      "append",    "apply",       "approve",
        "archive",    "assign",     "bash",      "build",       "cancel",
        "checkout",   "chmod",      "chown",     "clear",       "click",
        "clone",      "close",      "cmd",       "commit",      "compress",
        "copy",       "create",     "decrypt",   "delete",      "deploy",
        "destroy",    "disable",    "dismiss",   "downgrade",   "download",
        "drag",       "drop",       "edit",      "enable",      "encrypt",
        "erase",      "eval",       "exec",      "execute",     "export",
        "extract",    "flush",      "fork",      "format",      "forward",
        "goto",       "grant",      "import",    "insert",      "install",
        "interact",   "invite",     "invoke",    "join",        "keystroke",
        "kick",       "kill",       "launch",    "leave",       "merge",
        "migrate",    "mkdir",      "modify",    "mount",       "move",
        "navigate",   "notify",     "open",      "paste",       "patch",
        "pin",        "post",       "powershell", "press",      "prune",
        "publish",    "pull",       "purge",     "push",        "put",
        "reboot",     "rebase",     "remove",    "rename",      "reopen",
        "replace",    "reply",      "reset",     "restart",     "restore",
        "revert",     "revoke",     "rmdir",     "rollback",    "rotate",
        "run",        "save",       "scale",     "scroll",      "send",
        "set",        "share",      "shell",     "shortcut",    "shutdown",
        "spawn",      "start",      "stop",      "submit",      "subscribe",
        "sudo",       "symlink",    "sync",      "terminate",   "touch",
        "transfer",   "trigger",    "truncate",  "type",        "uninstall",
        "unlink",     "unmount",    "unpin",     "unset",       "unsubscribe",
        "update",     "upgrade",    "upload",    "upsert",      "wipe",
        "write",
    };
    return kVerbs;
}

// A verb this long or longer also matches as a *prefix* ("writefile",
// "deletes"). Shorter verbs are exact-match only — "add"/"set"/"run" as
// prefixes would gate read-only names like `get_address` or `get_settings`.
constexpr size_t kMinPrefixVerbLength = 4;

// ASCII-only classification: gaia_core is embeddable and std::is* are
// locale-sensitive, so a host that calls setlocale must not shift tokenization.
bool isAsciiAlnum(char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}
bool isAsciiUpper(char c) { return c >= 'A' && c <= 'Z'; }
bool isAsciiLower(char c) { return c >= 'a' && c <= 'z'; }
bool isAsciiDigit(char c) { return c >= '0' && c <= '9'; }
char toAsciiLower(char c) { return isAsciiUpper(c) ? static_cast<char>(c - 'A' + 'a') : c; }

/// Lowercase candidate substrings of a tool name to match verbs against:
/// each separator-delimited segment AND its camelCase sub-words.
///
/// Both are needed. The sub-words catch `writeFile` / `WRITEFile`; the whole
/// segment catches `WRITEfile` and `write2file`, where no local rule can tell
/// where the verb ends ("WRITEfile" splits as "writ" + "efile").
std::vector<std::string> nameCandidates(const std::string& name) {
    std::vector<std::string> candidates;
    std::string segment;   // separator-delimited, e.g. "writefile"
    std::string subToken;  // camelCase sub-word, e.g. "write"

    auto flushSubToken = [&]() {
        if (!subToken.empty()) {
            candidates.push_back(subToken);
            subToken.clear();
        }
    };
    auto flushSegment = [&]() {
        flushSubToken();
        if (!segment.empty()) {
            candidates.push_back(segment);
            segment.clear();
        }
    };

    for (size_t i = 0; i < name.size(); ++i) {
        const char ch = name[i];

        if (!isAsciiAlnum(ch)) { // separator: _, -, ., /, space, non-ASCII byte …
            flushSegment();
            continue;
        }

        if (!subToken.empty()) {
            const char prev = name[i - 1];
            const bool caseBoundary =
                isAsciiUpper(ch) && (isAsciiLower(prev) ||
                                     (isAsciiUpper(prev) && i + 1 < name.size() &&
                                      isAsciiLower(name[i + 1])));
            // A digit boundary splits too, so "write2file" also yields "write".
            const bool digitBoundary = isAsciiDigit(ch) != isAsciiDigit(prev);
            if (caseBoundary || digitBoundary) {
                flushSubToken();
            }
        }

        subToken.push_back(toAsciiLower(ch));
        segment.push_back(toAsciiLower(ch));
    }
    flushSegment();

    return candidates;
}

bool namePromisesMutation(const std::string& name) {
    const std::vector<std::string> candidates = nameCandidates(name);

    // Nothing classifiable (punctuation-only, or an all-non-ASCII name) —
    // the name can't corroborate the server's read-only claim, so distrust it.
    if (candidates.empty()) {
        return true;
    }

    for (const auto& candidate : candidates) {
        for (const auto& verb : mutatingVerbs()) {
            if (candidate == verb) {
                return true;
            }
            if (verb.size() >= kMinPrefixVerbLength && candidate.size() > verb.size() &&
                candidate.compare(0, verb.size(), verb) == 0) {
                return true;
            }
        }
    }
    return false;
}

} // namespace

bool mcpToolRequiresConfirmation(const std::string& toolName, const json& annotations) {
    // An unnamed tool can't be classified — treat it as unproven.
    if (toolName.empty()) {
        return true;
    }

    // No annotations object at all -> the server proved nothing -> confirm.
    if (!annotations.is_object()) {
        return true;
    }

    const auto it = annotations.find("readOnlyHint");
    // A non-boolean readOnlyHint (e.g. the string "true") is not a proof.
    if (it == annotations.end() || !it->is_boolean() || !it->get<bool>()) {
        return true;
    }

    // Read-only claim present — reject it if the name says otherwise.
    return namePromisesMutation(toolName);
}

// ---- MCPToolSchema ----

bool MCPToolSchema::requiresConfirmation() const {
    return mcpToolRequiresConfirmation(name, annotations);
}

namespace {

// A parameter with a larger schema is sent as its bare type: the model would pay for it on every step.
constexpr int kMaxSchemaParts = 300;
constexpr int kMaxSchemaDepth = 64;

// What "#/$defs/Name" names inside `root`, or null when the reference leads elsewhere.
const json* localRef(const json& root, const std::string& ref) {
    if (ref.rfind("#/", 0) != 0) return nullptr;
    try {
        const json::json_pointer at(ref.substr(1));
        return root.contains(at) ? &root.at(at) : nullptr;
    } catch (const json::exception&) {
        return nullptr;
    }
}

// `schema` with each $ref replaced by what it names. The model is sent a parameter on its own,
// without the server's $defs. A reference back into one being replaced keeps only its type.
// `parts` passes kMaxSchemaParts when the result is too large or too deep to use.
json withoutRefs(const json& schema, const json& root, std::vector<std::string>& open, int& parts, int depth = 0) {
    if (!schema.is_structured()) return schema;
    if (depth > kMaxSchemaDepth) parts = kMaxSchemaParts;
    if (++parts > kMaxSchemaParts) return json::object();
    if (schema.is_array()) {
        json out = json::array();
        for (const auto& item : schema) out.push_back(withoutRefs(item, root, open, parts, depth + 1));
        return out;
    }
    json out = json::object();
    const auto ref = schema.find("$ref");
    const bool refers = ref != schema.end() && ref->is_string();
    if (refers) {
        const std::string name = ref->get<std::string>();
        const json* target = localRef(root, name);
        if (target && target->is_object()) {
            if (std::find(open.begin(), open.end(), name) == open.end()) {
                open.push_back(name);
                out = withoutRefs(*target, root, open, parts, depth + 1);
                open.pop_back();
            } else if (target->contains("type")) {
                out["type"] = (*target)["type"];
            }
        }
    }
    for (const auto& [key, value] : schema.items()) {
        if (refers && key == "$ref") continue;
        out[key] = withoutRefs(value, root, open, parts, depth + 1);
    }
    return out;
}

// Gives each part inside `schema` that accepts anything a type list saying so. Some model servers
// refuse the whole request over a part with no type. A part that is `false` accepts nothing and is
// said another way, since some refuse a bare `false` too.
void typeOpenParts(json& schema) {
    const auto isFalse = [](const json& part) { return part.is_boolean() && !part.get<bool>(); };
    const auto visit = [](json& part) {
        if (part == true) part = json::object();
        if (!part.is_object()) return;
        static const char* const kShapes[] = {"type", "anyOf", "oneOf", "allOf", "enum", "const", "properties", "items"};
        if (std::none_of(std::begin(kShapes), std::end(kShapes), [&](const char* key) { return part.contains(key); })) {
            part["type"] = {"string", "number", "boolean", "object", "null"};
        }
        typeOpenParts(part);
    };
    if (!schema.is_object()) return;
    if (schema.contains("items") && isFalse(schema["items"])) {  // no items past the listed ones
        schema["maxItems"] = schema.contains("prefixItems") ? schema["prefixItems"].size() : 0;
        schema.erase("items");
    }
    if (schema.contains("items")) visit(schema["items"]);
    if (schema.contains("additionalProperties") && schema["additionalProperties"].is_object()) {
        visit(schema["additionalProperties"]);
    }
    for (const char* key : {"anyOf", "oneOf", "allOf", "properties"}) {
        const auto inner = schema.find(key);
        if (inner == schema.end() || !inner->is_structured()) continue;
        // A field that may not be given, or a choice nothing matches, is left out.
        if (inner->is_object()) {
            for (auto it = inner->begin(); it != inner->end();) it = isFalse(*it) ? inner->erase(it) : std::next(it);
        } else if (std::string(key) != "allOf" && !std::all_of(inner->begin(), inner->end(), isFalse)) {
            inner->erase(std::remove_if(inner->begin(), inner->end(), isFalse), inner->end());
        }
        for (auto& part : *inner) visit(part);
    }
}

// The types a value of `schema` may have, "null" among them, or "" where the schema names none.
void namedTypes(const json& schema, std::set<std::string>& types) {
    if (!schema.is_object()) {
        types.insert("");
        return;
    }
    const auto type = schema.find("type");
    if (type != schema.end() && type->is_string()) {
        types.insert(type->get<std::string>());
        return;
    }
    if (type != schema.end() && type->is_array()) {
        for (const auto& one : *type) types.insert(one.is_string() ? one.get<std::string>() : "");
        return;
    }
    for (const char* key : {"anyOf", "oneOf"}) {
        const auto branches = schema.find(key);
        if (branches == schema.end() || !branches->is_array() || branches->empty()) continue;
        for (const auto& branch : *branches) namedTypes(branch, types);
        return;
    }
    const auto all = schema.find("allOf");
    if (all != schema.end() && all->is_array() && all->size() == 1) {
        namedTypes(all->front(), types);
        return;
    }
    const auto choices = schema.find("enum");
    if (choices != schema.end() && choices->is_array() && !choices->empty()) {
        for (const auto& choice : *choices) {
            types.insert(choice.is_string()           ? "string"
                         : choice.is_null()           ? "null"
                         : choice.is_number_integer() ? "integer"
                         : choice.is_number()         ? "number"
                         : choice.is_boolean()        ? "boolean"
                                                      : "");
        }
        return;
    }
    types.insert(schema.contains("properties") ? "object" : schema.contains("items") ? "array" : "");
}

// The one type every value has apart from null; UNKNOWN when there is none, so any value is passed on.
ToolParamType paramTypeOf(const json& schema) {
    std::set<std::string> types;
    namedTypes(schema, types);
    types.erase("null");
    if (types.size() != 1) return ToolParamType::UNKNOWN;
    const std::string& name = *types.begin();
    if (name == "string") return ToolParamType::STRING;
    if (name == "integer") return ToolParamType::INTEGER;
    if (name == "number") return ToolParamType::NUMBER;
    if (name == "boolean") return ToolParamType::BOOLEAN;
    if (name == "array") return ToolParamType::ARRAY;
    if (name == "object") return ToolParamType::OBJECT;
    return ToolParamType::UNKNOWN;
}

// True when `schema` says more than a type and a description.
bool describesShape(const json& schema) {
    if (!schema.is_object()) return false;
    std::set<std::string> types;
    namedTypes(schema, types);
    if (types.count("")) return false;
    for (const auto& [key, value] : schema.items()) {
        if (key == "type" ? !value.is_string() : key != "title") return true;
    }
    return false;
}

// MCP allows dots and more in a tool's name; model servers take ^[a-zA-Z0-9_-]{1,64}$
// and refuse the whole request over one bad name.
std::string modelSafeToolName(const std::string& serverName, const std::string& toolName) {
    const std::string full = "mcp_" + serverName + "_" + toolName;
    const std::string safe = detail::normalizeMcpName(full);
    const bool ascii = std::all_of(full.begin(), full.end(), [](unsigned char c) { return c < 0x80; });
    // An over-long name goes on as it is, for registerTool() to refuse.
    if (full.size() > detail::kMaxToolName || (ascii && safe.size() <= detail::kMaxFunctionName)) return safe;
    // Shortened or non-English names would look alike, so a hash of the full name tells them apart.
    uint32_t hash = 2166136261u;
    for (const char c : full) hash = (hash ^ static_cast<unsigned char>(c)) * 16777619u;
    char suffix[10];
    std::snprintf(suffix, sizeof(suffix), "_%08x", static_cast<unsigned>(hash));
    return safe.substr(0, detail::kMcpNameHead) + suffix;
}

}  // namespace

ToolInfo MCPToolSchema::toToolInfo(const std::string& serverName) const {
    ToolInfo info;
    info.name = modelSafeToolName(serverName, name);
    const auto shorten = [](const std::string& s, size_t limit) {
        return s.size() <= limit ? s : utf8Clip(s, limit - 3) + "...";
    };
    // Keep searchable text intact unless the description alone exceeds the entire
    // connector share. The registry decides how much fits after launch filters.
    info.description = "[MCP:" + shorten(serverName, 96) + "] " +
                       (description.size() > detail::kMcpPromptBytes ? shorten(description, 512) : description);
    info.atomic = true;
    info.mcpServer = serverName;
    info.mcpToolName = name;

    // MCP names are server-chosen, so they can never be gated by a static
    // allowlist. Gate here, at the source, so every consumer of toToolInfo()
    // inherits the fail-closed verdict.
    info.policy = requiresConfirmation() ? ToolPolicy::CONFIRM : ToolPolicy::ALLOW;

    // Convert JSON Schema properties to ToolParameter list
    if (inputSchema.is_object() && inputSchema.contains("properties") && inputSchema["properties"].is_object()) {
        auto required = inputSchema.value("required", json::array());
        for (auto& [paramName, paramSchema] : inputSchema["properties"].items()) {
            if (paramSchema == false) continue;  // an argument that may not be given
            ToolParameter param;
            param.name = paramName;
            // A schema may be `true`, or refer to a part the server keeps under $defs.
            std::vector<std::string> open;
            int parts = 0;
            json schema = withoutRefs(paramSchema, inputSchema, open, parts);
            if (schema.is_object()) {
                const auto description = schema.find("description");
                if (description != schema.end()) {
                    if (description->is_string()) {
                        const auto& text = description->get_ref<const std::string&>();
                        param.description = text.size() > detail::kMcpPromptBytes ? shorten(text, 256) : text;
                    }
                    schema.erase(description);  // sent from param.description
                }
            }
            typeOpenParts(schema);
            param.type = paramTypeOf(schema);
            if (parts <= kMaxSchemaParts && describesShape(schema)) param.schema = std::move(schema);

            // Check if parameter is required
            param.required = false;
            for (const auto& req : required) {
                if (req.is_string() && req.get<std::string>() == paramName) {
                    param.required = true;
                    break;
                }
            }

            info.parameters.push_back(std::move(param));
        }
    }

    return info;
}

// ---- StdioTransport platform impl ----

#ifdef _WIN32

struct StdioTransport::Impl {
    HANDLE childStdinWrite = INVALID_HANDLE_VALUE;
    HANDLE childStdoutRead = INVALID_HANDLE_VALUE;
    PROCESS_INFORMATION procInfo = {};
    HANDLE job = nullptr;  // holds the server and what it starts (npx, uvx children)
    bool running = false;
    std::string pending;  // output read past the last whole line

    ~Impl() {
        cleanup();
    }

    void cleanup() {
        pending.clear();
        if (childStdinWrite != INVALID_HANDLE_VALUE) {
            CloseHandle(childStdinWrite);
            childStdinWrite = INVALID_HANDLE_VALUE;
        }
        if (childStdoutRead != INVALID_HANDLE_VALUE) {
            CloseHandle(childStdoutRead);
            childStdoutRead = INVALID_HANDLE_VALUE;
        }
        if (running) {
            TerminateJobObject(job, 1);
            WaitForSingleObject(procInfo.hProcess, 5000);
            CloseHandle(procInfo.hProcess);
            CloseHandle(procInfo.hThread);
            running = false;
        }
        if (job != nullptr) {
            CloseHandle(job);
            job = nullptr;
        }
    }

    bool launch(const std::string& cmdLine,
                const std::map<std::string, std::string>& envVars) {
        SECURITY_ATTRIBUTES sa;
        sa.nLength = sizeof(SECURITY_ATTRIBUTES);
        sa.bInheritHandle = TRUE;
        sa.lpSecurityDescriptor = nullptr;

        HANDLE childStdinRead, childStdoutWrite;

        if (!CreatePipe(&childStdinRead, &childStdinWrite, &sa, 0)) return false;
        SetHandleInformation(childStdinWrite, HANDLE_FLAG_INHERIT, 0);

        if (!CreatePipe(&childStdoutRead, &childStdoutWrite, &sa, 0)) {
            CloseHandle(childStdinRead);
            return false;
        }
        SetHandleInformation(childStdoutRead, HANDLE_FLAG_INHERIT, 0);

        // The server's stderr is this process's, through a copy that can be inherited; with none
        // (a windowed host) it is the null device.
        HANDLE childStderr = nullptr;
        const HANDLE ownStderr = GetStdHandle(STD_ERROR_HANDLE);
        if (ownStderr == nullptr || ownStderr == INVALID_HANDLE_VALUE ||
            !DuplicateHandle(GetCurrentProcess(), ownStderr, GetCurrentProcess(), &childStderr, 0, TRUE,
                             DUPLICATE_SAME_ACCESS)) {
            childStderr = CreateFileA("NUL", GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING,
                                      FILE_ATTRIBUTE_NORMAL, nullptr);
        }
        if (childStderr == nullptr || childStderr == INVALID_HANDLE_VALUE) {
            CloseHandle(childStdinRead);
            CloseHandle(childStdoutWrite);
            return false;
        }

        STARTUPINFOEXW six;
        ZeroMemory(&six, sizeof(six));
        STARTUPINFOW& si = six.StartupInfo;
        si.cb = sizeof(six);
        si.hStdInput = childStdinRead;
        si.hStdOutput = childStdoutWrite;
        si.hStdError = childStderr;
        si.dwFlags |= STARTF_USESTDHANDLES;

        // These three and no others: any other handle it inherited (another server's pipe, the
        // host's own) would stay open for as long as the server lives.
        HANDLE inherited[3] = {childStdinRead, childStdoutWrite, childStderr};
        SIZE_T attrSize = 0;
        InitializeProcThreadAttributeList(nullptr, 1, 0, &attrSize);
        std::vector<char> attrBuf(attrSize);
        six.lpAttributeList = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(attrBuf.data());
        if (!InitializeProcThreadAttributeList(six.lpAttributeList, 1, 0, &attrSize) ||
            !UpdateProcThreadAttribute(six.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, inherited,
                                       sizeof(inherited), nullptr, nullptr)) {
            CloseHandle(childStdinRead);
            CloseHandle(childStdoutWrite);
            CloseHandle(childStderr);
            return false;
        }

        // This process's variables with the entry's own over them, as wide text: names and values
        // (a home folder, a token) are UTF-8 here and not always in the code page.
        struct NoCase {
            bool operator()(const std::wstring& a, const std::wstring& b) const {
                return _wcsicmp(a.c_str(), b.c_str()) < 0;
            }
        };
        std::map<std::wstring, std::wstring, NoCase> merged;
        if (LPWCH block = GetEnvironmentStringsW()) {
            for (const wchar_t* p = block; *p; p += wcslen(p) + 1) {
                const std::wstring entry(p);
                // From 1: cmd.exe's per-drive folders are kept as "=C:=C:\\dir".
                const size_t eq = entry.find(L'=', 1);
                if (eq != std::wstring::npos) merged[entry.substr(0, eq)] = entry.substr(eq + 1);
            }
            FreeEnvironmentStringsW(block);
        }
        // A server the agent starts is marked as such, unless its entry asks to be left out.
        const std::wstring agentShell = detail::widen(kAgentShellEnv);
        merged[agentShell] = L"1";
        for (const auto& kv : envVars) merged[detail::widen(kv.first)] = detail::widen(kv.second);
        if (auto it = merged.find(agentShell); it != merged.end() && it->second.empty()) merged.erase(it);
        std::wstring envBlock;
        for (const auto& kv : merged) {
            envBlock += kv.first;
            envBlock += L'=';
            envBlock += kv.second;
            envBlock.push_back(L'\0');
        }
        envBlock.push_back(L'\0');
        LPVOID lpEnv = static_cast<LPVOID>(envBlock.data());

        // A bare name is resolved on PATH only: CreateProcess would look in the working folder
        // first, and it only adds .exe while npx, npm and yarn ship as .cmd files.
        std::string mutableCmd(cmdLine);
        {
            const bool quoted = !cmdLine.empty() && cmdLine[0] == '"';
            const size_t end = quoted ? cmdLine.find('"', 1) : cmdLine.find_first_of(" \t");
            const std::string program =
                cmdLine.substr(quoted ? 1 : 0, end == std::string::npos ? std::string::npos : end - (quoted ? 1 : 0));
            const std::string rest =
                end == std::string::npos ? std::string() : cmdLine.substr(quoted ? end + 1 : end);
            const bool bare = !program.empty() && program.find_first_of("\\/:") == std::string::npos;
            if (bare) {
                const std::string found = findProgramOnPath(program);
                if (found.empty()) {
                    DeleteProcThreadAttributeList(six.lpAttributeList);
                    CloseHandle(childStdinRead);
                    CloseHandle(childStdoutWrite);
                    CloseHandle(childStderr);
                    return false;
                }
                mutableCmd = "\"" + found + "\"" + rest;
            }
        }
        // Wide: the command line and a resolved path (npm under C:\Users\Jürgen) are UTF-8, not the code page.
        std::wstring wideCmd = detail::widen(mutableCmd);
        // Killing the server must also end what it started, as process.cpp does for commands.
        job = CreateJobObjectW(nullptr, nullptr);
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
        ZeroMemory(&limits, sizeof(limits));
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        BOOL ok = job != nullptr &&
                  SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits));
        if (ok) {
            // Suspended so it joins the job before it can start anything.
            ok = CreateProcessW(
                nullptr,
                wideCmd.data(),
                nullptr, nullptr,
                TRUE, EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT,
                lpEnv, nullptr,
                &si, &procInfo
            );
        }

        DeleteProcThreadAttributeList(six.lpAttributeList);
        CloseHandle(childStdinRead);
        CloseHandle(childStdoutWrite);
        CloseHandle(childStderr);

        if (ok && !AssignProcessToJobObject(job, procInfo.hProcess)) {
            TerminateProcess(procInfo.hProcess, 1);
            CloseHandle(procInfo.hProcess);
            CloseHandle(procInfo.hThread);
            ok = FALSE;
        }
        if (!ok) {
            if (job != nullptr) CloseHandle(job);
            job = nullptr;
            return false;
        }
        ResumeThread(procInfo.hThread);
        running = true;
        return true;
    }

    void writeLine(const std::string& line) {
        std::string data = line + "\n";
        DWORD written = 0;
        // No FlushFileBuffers: on a pipe it blocks until the server reads, with no timeout.
        if (!WriteFile(childStdinWrite, data.c_str(), static_cast<DWORD>(data.size()), &written, nullptr) ||
            written != data.size()) {
            throw std::runtime_error("Could not send the request to the MCP server: its input is closed (error " +
                                     std::to_string(GetLastError()) + "). The server has probably exited.");
        }
    }

    /// Up to `cap` bytes of the server's output, waiting at most `waitMs` for the first.
    /// `eager` polls without sleeping for the first 2 ms, when data is likely due: a Sleep
    /// lasts a whole timer tick (~15 ms) on Windows.
    /// @return bytes read, 0 when none came in time, -1 once the output is closed.
    long readSome(char* buf, size_t cap, int waitMs, bool eager) {
        int waited = 0;
        const auto spinUntil = std::chrono::steady_clock::now() + std::chrono::milliseconds(eager ? 2 : 0);
        while (true) {
            DWORD available = 0;
            if (!PeekNamedPipe(childStdoutRead, nullptr, 0, nullptr, &available, nullptr)) return -1;
            if (available > 0) {
                DWORD n = 0;
                const DWORD want = static_cast<DWORD>(std::min<size_t>(available, cap));
                if (!ReadFile(childStdoutRead, buf, want, &n, nullptr) || n == 0) return -1;
                return static_cast<long>(n);
            }
            if (std::chrono::steady_clock::now() < spinUntil) {
                SwitchToThread();
                continue;
            }
            if (waited >= waitMs) return 0;
            Sleep(10);
            waited += 10;
        }
    }

    bool isAlive() const {
        if (!running) return false;
        DWORD exitCode;
        GetExitCodeProcess(procInfo.hProcess, &exitCode);
        return exitCode == STILL_ACTIVE;
    }
};

#else // POSIX

struct StdioTransport::Impl {
    pid_t pid = -1;
    int stdinFd = -1;
    int stdoutFd = -1;
    bool running = false;
    mutable bool exited = false;  // the server has exited; left unreaped so its pid and group stay reserved
    mutable bool gone = false;    // someone else reaped it (SIGCHLD ignored): its pid may belong to another process
    std::string pending;  // output read past the last whole line

    ~Impl() {
        cleanup();
    }

    void cleanup() {
        pending.clear();
        // Taken before closing its input: once the server exits, what it started is no longer below it.
        // Only while the pid is still the server's: one that someone else reaped may be another process's.
        std::vector<ProcessId> started;
        if (running && pid > 0) {
            leaderExited();
            if (!gone) started = processDescendants(pid);
        }
        if (stdinFd >= 0) { close(stdinFd); stdinFd = -1; }
        if (stdoutFd >= 0) { close(stdoutFd); stdoutFd = -1; }
        if (running && pid > 0) {
            running = false;
            leaderExited();
            if (gone) return;  // nothing of ours is known to hold this pid any more
            // The whole group: a wrapper (npx, uvx) leaves the real server as a grandchild.
            kill(-pid, SIGTERM);
            kill(pid, SIGTERM);  // backstop if setpgid did not take
            // Reap the leader once it exits. While any member lives the group id stays taken, so
            // probing the group then shows whether a wrapper's real server is still shutting down.
            bool reaped = false;
            bool groupEmpty = false;
            // A deadline, not a count of sleeps: a loaded machine oversleeps each one.
            const auto graceEnd = std::chrono::steady_clock::now() + std::chrono::seconds(5);
            while (!groupEmpty) {
                if (!reaped && leaderExited()) {
                    int status;
                    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
                    reaped = true;
                }
                if (reaped && kill(-pid, 0) != 0) groupEmpty = true;
                else if (std::chrono::steady_clock::now() >= graceEnd) break;
                else std::this_thread::sleep_for(std::chrono::milliseconds(50));
            }
            if (!groupEmpty) {
                kill(-pid, SIGKILL);
                if (!reaped) {
                    kill(pid, SIGKILL);
                    int status;
                    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
                }
            }
            // What the server moved into a session or group of its own outlives the group's signals.
            killProcesses(started);
        }
    }

    /// True once the server has exited, without reaping it.
    bool leaderExited() const {
        if (exited) return true;
        for (;;) {
            siginfo_t info{};
            if (waitid(P_PID, static_cast<id_t>(pid), &info, WEXITED | WNOHANG | WNOWAIT) == 0) {
                if (info.si_pid == 0) return false;
                break;
            }
            if (errno == EINTR) continue;
            gone = true;  // ECHILD: already reaped, so the pid is no longer ours to signal
            break;
        }
        exited = true;
        return true;
    }

    bool launch(const std::string& cmdLine,
                const std::map<std::string, std::string>& envVars) {
        int stdinPipe[2], stdoutPipe[2];
        if (pipe(stdinPipe) != 0) return false;
        if (pipe(stdoutPipe) != 0) {
            close(stdinPipe[0]); close(stdinPipe[1]);
            return false;
        }

        // Built before fork: setenv in the child of a threaded process can wait forever on a lock
        // another thread held when it forked.
        std::map<std::string, std::string> merged;
        for (char** e = environ; e != nullptr && *e != nullptr; ++e) {
            const std::string entry(*e);
            const size_t eq = entry.find('=');
            if (eq != std::string::npos && eq > 0) merged[entry.substr(0, eq)] = entry.substr(eq + 1);
        }
        // A server the agent starts is marked as such, unless its entry asks to be left out.
        merged[kAgentShellEnv] = "1";
        for (const auto& kv : envVars) merged[kv.first] = kv.second;
        if (auto it = merged.find(kAgentShellEnv); it != merged.end() && it->second.empty()) merged.erase(it);
        std::vector<std::string> envStrings;
        for (const auto& kv : merged) envStrings.push_back(kv.first + "=" + kv.second);
        std::vector<char*> envp;
        for (auto& s : envStrings) envp.push_back(&s[0]);
        envp.push_back(nullptr);
        const long maxFd = sysconf(_SC_OPEN_MAX);

        exited = false;
        gone = false;
        pid = fork();
        if (pid < 0) {
            close(stdinPipe[0]); close(stdinPipe[1]);
            close(stdoutPipe[0]); close(stdoutPipe[1]);
            return false;
        }

        if (pid == 0) {
            // Child: its own process group, so stopping the server also stops what it started.
            setpgid(0, 0);
            dup2(stdinPipe[0], STDIN_FILENO);
            dup2(stdoutPipe[1], STDOUT_FILENO);
            // Another server's pipe left open here would keep that server from ever seeing end-of-input.
            for (int fd = 3; fd < (maxFd > 0 && maxFd < 65536 ? static_cast<int>(maxFd) : 1024); ++fd) close(fd);

            char* const argv[] = {const_cast<char*>("sh"), const_cast<char*>("-c"),
                                  const_cast<char*>(cmdLine.c_str()), nullptr};
            execve("/bin/sh", argv, envp.data());
            _exit(127);
        }

        // Parent
        setpgid(pid, pid);  // race-free: whichever call wins, the group exists
        close(stdinPipe[0]);
        close(stdoutPipe[1]);
        stdinFd = stdinPipe[1];
        stdoutFd = stdoutPipe[0];
        running = true;
        return true;
    }

    void writeLine(const std::string& line) {
        const std::string data = line + "\n";
        if (!writeAllNoSigpipe(stdinFd, data.data(), data.size())) {
            const std::string why = std::strerror(errno);
            cleanup();  // a server that stopped reading is stopped, so the next use reconnects
            throw std::runtime_error("Could not send the request to the MCP server: its input is closed (" + why +
                                     "). The server has probably exited.");
        }
    }

    /// Up to `cap` bytes of the server's output, waiting at most `waitMs` for the first.
    /// @return bytes read, 0 when none came in time, -1 once the output is closed.
    long readSome(char* buf, size_t cap, int waitMs, bool /*eager: poll wakes at once*/) {
        if (stdoutFd < 0) return -1;
        struct pollfd pfd = {stdoutFd, POLLIN, 0};
        const int ret = poll(&pfd, 1, waitMs);
        if (ret < 0) return errno == EINTR ? 0 : -1;
        if (ret == 0) return 0;  // POLLHUP with no data falls through to read(), which returns 0
        const ssize_t n = read(stdoutFd, buf, cap);
        if (n < 0) return errno == EINTR || errno == EAGAIN ? 0 : -1;
        return n == 0 ? -1 : static_cast<long>(n);
    }

    bool isAlive() const {
        if (!running || pid <= 0) return false;
        return !leaderExited();
    }
};

#endif

// ---- StdioTransport ----

namespace {
bool isReplyTo(const json& message, int requestId);
std::string snippet(const std::string& s);

/// The token a progress-reporting tools/call carries, or null when none is asked for.
json progressTokenFor(const std::string& method, int requestId, bool wanted) {
    if (!wanted || method != "tools/call") return nullptr;
    return "gaia-" + std::to_string(requestId);
}

/// `params` with `_meta.progressToken` set; anything else in `_meta` is kept.
json withProgressToken(json params, const json& token) {
    if (token.is_null()) return params;
    if (!params.is_object()) params = json::object();
    if (!params.contains("_meta") || !params["_meta"].is_object()) params["_meta"] = json::object();
    params["_meta"]["progressToken"] = token;
    return params;
}

/// True when `message` is a notifications/progress for `token`.
bool isProgressFor(const json& message, const json& token) {
    if (token.is_null() || !message.is_object()) return false;
    const auto method = message.find("method");
    const auto params = message.find("params");
    if (method == message.end() || *method != "notifications/progress" || message.contains("id") ||
        params == message.end() || !params->is_object()) {
        return false;
    }
    const auto got = params->find("progressToken");
    return got != params->end() && *got == token;
}

// The longest one stdio line (one JSON-RPC message) may be before the server is stopped.
constexpr size_t kMaxStdioLineBytes = 64u << 20;

json cancelledNotice(int requestId, const std::string& reason) {
    return {{"requestId", requestId}, {"reason", reason}};
}

/// True for a request of the server's own: a method, and an id to answer under.
bool isServerRequest(const json& message) {
    if (!message.is_object()) return false;
    const auto method = message.find("method");
    const auto id = message.find("id");
    return method != message.end() && method->is_string() && id != message.end() &&
           (id->is_number_integer() || id->is_string());
}

bool isElicitationRequest(const json& message) {
    return isServerRequest(message) && message["method"] == "elicitation/create";
}
}  // namespace

StdioTransport::StdioTransport(const std::string& command, int timeout, bool debug)
    : command_(command), timeout_(timeout), debug_(debug), impl_(std::make_unique<Impl>()) {}

StdioTransport::StdioTransport(const std::string& command, const std::vector<std::string>& args,
                               int timeout, bool debug)
    : command_(command), args_(args), timeout_(timeout), debug_(debug),
      impl_(std::make_unique<Impl>()) {}

StdioTransport::StdioTransport(const std::string& command, const std::vector<std::string>& args,
                               const std::map<std::string, std::string>& env,
                               int timeout, bool debug)
    : command_(command), args_(args), envVars_(env), timeout_(timeout), debug_(debug),
      impl_(std::make_unique<Impl>()) {}

StdioTransport::~StdioTransport() = default;

StdioTransport::StdioTransport(StdioTransport&& other) noexcept = default;
StdioTransport& StdioTransport::operator=(StdioTransport&& other) noexcept = default;

#ifdef _WIN32
namespace {
// The program a command line starts, as launch() reads it: a leading quoted string, else up to the first space.
std::string programOf(const std::string& cmdLine) {
    const bool quoted = !cmdLine.empty() && cmdLine[0] == '"';
    const size_t end = quoted ? cmdLine.find('"', 1) : cmdLine.find(' ');
    return cmdLine.substr(quoted ? 1 : 0, end == std::string::npos ? std::string::npos : end - (quoted ? 1 : 0));
}

// launch() resolves a bare name on PATH only, never in the working folder.
bool isBareProgram(const std::string& program) {
    return !program.empty() && program.find_first_of("\\/:") == std::string::npos;
}

// True when CreateProcess would run `command` through cmd.exe: a .cmd or .bat file, named or found on PATH.
bool runsUnderCmd(const std::string& command) {
    const std::string program = programOf(command);
    // Judged on the file launch() actually starts, found by the same lookup.
    const std::string target = isBareProgram(program) ? findProgramOnPath(program) : program;
    const std::string lower = detail::lowerAscii(target);
    return detail::endsWith(lower, ".cmd") || detail::endsWith(lower, ".bat");
}
}  // namespace
#endif

std::string StdioTransport::quoteArgument(const std::string& arg, bool windows) {
    if (!windows) {
        // /bin/sh: anything but plain characters goes in single quotes, where nothing is special.
        const bool plain = !arg.empty() && arg.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                                                                 "0123456789_@%+=:,./-") == std::string::npos;
        if (plain) return arg;
        std::string out = "'";
        for (const char c : arg) out += c == '\'' ? std::string("'\\''") : std::string(1, c);
        return out + "'";
    }
    // The C runtime's rules: backslashes count only before a quote, where each is doubled.
    if (!arg.empty() && arg.find_first_of(" \t\"") == std::string::npos) return arg;
    std::string out = "\"";
    size_t slashes = 0;
    for (const char c : arg) {
        if (c == '\\') {
            ++slashes;
            continue;
        }
        out.append(c == '"' ? slashes * 2 + 1 : slashes, '\\');
        slashes = 0;
        out += c;
    }
    out.append(slashes * 2, '\\');
    return out + "\"";
}

bool StdioTransport::connect() {
    if (impl_->running) return true;

    const auto quoteArg = [](const std::string& arg) {
#ifdef _WIN32
        return quoteArgument(arg, true);
#else
        return quoteArgument(arg, false);
#endif
    };
    std::string cmdLine = command_;
#ifndef _WIN32
    // /bin/sh would split a program's path at its spaces. Any other command may carry its own arguments.
    std::error_code ec;
    if (std::filesystem::is_regular_file(command_, ec)) {
        // dash keeps a shell parent for an external command. Replace it for an
        // absolute executable so private workers can verify the launching PID.
        cmdLine = (std::filesystem::path(command_).is_absolute() ? "exec " : "") + quoteArg(command_);
    }
#endif
    for (const auto& arg : args_) {
        cmdLine += " " + quoteArg(arg);
    }

#ifdef _WIN32
    const std::string program = programOf(command_);
    if (isBareProgram(program) && findProgramOnPath(program).empty()) {
        throw std::runtime_error("'" + program + "' isn't on PATH, so the server can't start (the working folder "
                                 "is never searched). Install it (npx and npm come with Node.js), or give its full "
                                 "path as the command in mcp.json.");
    }
    // npx and npm ship as .cmd files, so cmd.exe reads the line and acts on these characters itself.
    if (runsUnderCmd(command_)) {
        for (const auto& arg : args_) {
            if (arg.find_first_of("&|<>^%!\"\r\n") == std::string::npos) continue;
            throw std::runtime_error("the argument '" + arg + "' holds a character cmd.exe would act on (& | < > ^ % ! \"), "
                                     "and " + command_ + " is a batch file that runs under cmd.exe. Start the "
                                     "server's .exe or node directly in mcp.json, or move the value to an env entry.");
        }
    }
#endif

    if (debug_) {
        std::cerr << "[MCP] Starting server: " << redactCredentials(cmdLine) << std::endl;
    }

    if (!impl_->launch(cmdLine, envVars_)) {
        return false;
    }

    // Brief pause to catch immediate crashes
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    if (!impl_->isAlive()) {
        impl_->cleanup();
        return false;
    }

    return true;
}

void StdioTransport::disconnect() {
    impl_->cleanup();
}

json StdioTransport::sendRequest(const std::string& method, const json& params) {
    if (!impl_->running) {
        throw std::runtime_error("Transport not connected");
    }

    if (!impl_->isAlive()) {
        impl_->cleanup();  // stops anything the server left running and reaps it
        throw std::runtime_error("MCP server process died");
    }

    // Build JSON-RPC request
    const int id = requestId_++;
    const json token = progressTokenFor(method, id, static_cast<bool>(onProgress_));
    json request = {
        {"jsonrpc", "2.0"},
        {"id", id},
        {"method", method},
        {"params", withProgressToken(params, token)}
    };

    if (debug_) {
        std::cerr << "[MCP] Sending: " << debugDump(request) << std::endl;
    }

    // Send request
    impl_->writeLine(request.dump());

    // A request given up on stops the server: a reply arriving late would be read as the
    // answer to the next request. No notifications/cancelled first: a server that stopped
    // reading its input would block that write, and it is killed at once anyway.
    const auto abandon = [&] { impl_->cleanup(); };

    // Each matching progress report restarts the wait, so the timeout is how long the
    // server may stay silent; the total limit holds however often it reports.
    const auto idle = std::chrono::seconds(timeout_);
    const auto started = std::chrono::steady_clock::now();
    const auto totalLimit = totalCallLimit(timeout_);
    auto totalDeadline = started + totalLimit;
    auto deadline = started + idle;
    bool sawProgress = false;
    std::string& pending = impl_->pending;
    size_t head = 0;     // start of the next unread line in `pending`
    size_t scanned = 0;  // bytes from `head` known to hold no newline
    struct Consumed {    // lines this request read are gone however it ends
        std::string& buffer;
        size_t& upTo;
        ~Consumed() { buffer.erase(0, (std::min)(upTo, buffer.size())); }
    } consumed{pending, head};
    std::vector<char> chunk(64 * 1024);
    bool dataDue = true;  // just after the request, or more output has just arrived
    while (true) {
        if (cancelRequested()) {
            abandon();
            throw MCPCancelledError("Stopped waiting for MCP '" + method + "' (request id " +
                                    std::to_string(id) + "): the call was cancelled. The server was "
                                    "stopped so a late reply cannot be mistaken; it reconnects on next use.");
        }
        const auto now = std::chrono::steady_clock::now();
        if (now >= totalDeadline) {
            abandon();
            throw detail::StdioTimeout(totalLimit,
                "MCP server did not answer '" + method + "' (request id " + std::to_string(id) +
                ") within the " + secondsText(totalLimit) +
                "s limit on one call, though it kept reporting progress. The server was stopped; "
                "reconnect to use it again. The limit is 10x its \"timeout\" in mcp_servers.json, "
                "at most an hour.");
        }
        if (now >= deadline) {
            abandon();
            throw detail::StdioTimeout(idle,
                "MCP server did not answer '" + method + "' (request id " + std::to_string(id) +
                ") within " + std::to_string(timeout_) + "s" +
                (sawProgress ? " of its last progress report" : "") +
                ". The server was stopped so a late reply cannot be mistaken for a later one; "
                "reconnect to use it again. Raise \"timeout\" (seconds, at most 600) in its "
                "mcp_servers.json entry if it needs longer.");
        }

        const size_t nl = pending.find('\n', head + scanned);
        if (nl == std::string::npos) {
            pending.erase(0, head);
            head = 0;
            scanned = pending.size();
            const auto remainingMs =
                std::chrono::duration_cast<std::chrono::milliseconds>(deadline - now).count();
            const int waitMs = static_cast<int>(std::min<long long>(50, std::max<long long>(1, remainingMs)));
            const long n = impl_->readSome(chunk.data(), chunk.size(), waitMs, dataDue);
            dataDue = n > 0;
            if (n < 0) {
                if (!impl_->isAlive()) {
                    impl_->cleanup();  // stops anything the server left running and reaps it
                    throw std::runtime_error("MCP server process died while waiting for response");
                }
                throw std::runtime_error("Server closed connection");
            }
            pending.append(chunk.data(), static_cast<size_t>(n));
            // The cap is on one line: what follows its newline is the next line's.
            const size_t lineEnd = pending.find('\n', scanned);
            if ((lineEnd == std::string::npos ? pending.size() : lineEnd) > kMaxStdioLineBytes) {
                abandon();
                throw std::runtime_error(
                    "MCP server wrote a line over " + std::to_string(kMaxStdioLineBytes >> 20) +
                    " MB without a newline while answering '" + method + "' (request id " +
                    std::to_string(id) + "), so it was stopped. A JSON-RPC message must fit on one line.");
            }
            continue;
        }

        std::string line = pending.substr(head, nl - head);
        head = nl + 1;
        scanned = 0;
        if (line.find_first_not_of(" \t\r") == std::string::npos) continue;

        json response;
        try {
            response = parseBoundedJson(line);
        } catch (const json::parse_error& e) {
            if (jsonNestingDepth(line) > kMaxWireJsonDepth) {
                throw std::runtime_error("MCP server sent a message nested too deep to read while answering '" +
                                         method + "' (" + e.what() + ").");
            }
            throw std::runtime_error("MCP server wrote non-JSON to stdout while answering '" + method +
                                     "' (" + e.what() + "): " + snippet(line) +
                                     ". Servers must log to stderr, never stdout.");
        }
        if (debug_) {
            std::cerr << "[MCP] Received: " << debugDump(response) << std::endl;
        }
        if (isProgressFor(response, token)) {
            sawProgress = true;
            deadline = std::chrono::steady_clock::now() + idle;
            onProgress_(response["params"]);
            continue;
        }
        if (serverRequestHandler_ && isServerRequest(response)) {
            const auto asked = std::chrono::steady_clock::now();
            const json answer = serverRequestHandler_(method, response);
            if (answer.is_null()) continue;  // not one this client answers: skipped, as any other message
            if (debug_) {
                std::cerr << "[MCP] Answering: " << debugDump(answer) << std::endl;
            }
            impl_->writeLine(answer.dump(-1, ' ', false, json::error_handler_t::replace));
            // A person's time to answer is not the server's silence.
            const auto answered = std::chrono::steady_clock::now();
            totalDeadline += answered - asked;
            deadline = answered + idle;
            continue;
        }
        // Notifications, other server requests and replies to abandoned requests are not the answer.
        if (response.is_object() && !response.contains("method") && isReplyTo(response, id)) {
            return response;
        }
    }
}

void StdioTransport::sendNotification(const std::string& method, const json& params) {
    if (!impl_->running) {
        throw std::runtime_error("Transport not connected");
    }
    if (!impl_->isAlive()) {
        impl_->cleanup();  // stops anything the server left running and reaps it
        throw std::runtime_error("MCP server process died");
    }
    json message = {{"jsonrpc", "2.0"}, {"method", method}};
    if (!params.empty()) message["params"] = params;
    if (debug_) {
        std::cerr << "[MCP] Notifying: " << debugDump(message) << std::endl;
    }
    impl_->writeLine(message.dump());
}

bool StdioTransport::isConnected() const {
    return impl_->running && impl_->isAlive();
}

// ---- MCPTransport default ----

void MCPTransport::sendNotification(const std::string& method, const json& /*params*/) {
    throw std::logic_error("This MCP transport cannot send notifications (tried '" + method +
                           "'). Override MCPTransport::sendNotification in the transport.");
}

// ---- Env expansion ----

std::string expandMcpEnvVars(const std::string& value, const std::string& context) {
    std::string out;
    out.reserve(value.size());
    size_t i = 0;
    while (i < value.size()) {
        if (value[i] != '$' || i + 1 >= value.size() || value[i + 1] != '{') {
            out.push_back(value[i++]);
            continue;
        }
        const size_t close = value.find('}', i + 2);
        if (close == std::string::npos) {
            throw std::invalid_argument(context + " has an unterminated '${' in \"" + value +
                                        "\". Write it as ${VAR_NAME}.");
        }
        const std::string var = value.substr(i + 2, close - i - 2);
        if (var.empty()) {
            throw std::invalid_argument(context + " has an empty '${}' reference. "
                                        "Write it as ${VAR_NAME}.");
        }
        std::string resolved;
        if (!readEnvVar(var.c_str(), resolved)) {
            throw std::invalid_argument(
                context + " references the environment variable " + var +
                ", which is not set. Set " + var +
                " before starting GAIA, or replace ${" + var + "} in the MCP config "
                "with the literal value.");
        }
        out += resolved;
        i = close + 1;
    }
    return out;
}

// ---- HttpTransport ----

namespace {

/// Raw JSON-RPC payloads from a server can be large; keep error text readable.
std::string snippet(const std::string& s) {
    constexpr size_t kMax = 300;
    if (s.size() <= kMax) return s;
    return utf8Clip(s, kMax) + "... (truncated)";
}

/// True when `message` is the reply to `requestId`. An error with a null id is
/// the server rejecting the request itself, so it counts as the reply too.
bool isReplyTo(const json& message, int requestId) {
    if (!message.is_object()) return false;
    auto it = message.find("id");
    if (it != message.end() && it->is_number_integer()) {
        return it->get<long long>() == requestId;
    }
    return (it == message.end() || it->is_null()) && message.contains("error") &&
           !message.contains("method");
}

/// An HTTP server's question to the user cannot be answered, so the call fails instead of waiting.
void refuseHttpElicitation(const json& message, const std::string& url) {
    if (!isElicitationRequest(message)) return;
    throw std::runtime_error("MCP server at " + url + " asked the user to confirm something (elicitation/create) "
                             "in the middle of a call. GAIA answers that only for a server it starts itself "
                             "(a \"command\" entry) and did not offer it here, so the call was stopped; the "
                             "server may still be waiting.");
}

/// Incremental SSE reader: collects `data:` lines into events and keeps the
/// first event that is the reply to the request.
class SseReplyReader {
public:
    SseReplyReader(int requestId, std::string url, json progressToken = nullptr,
                   std::function<void(const json&)> onProgress = nullptr)
        : requestId_(requestId), url_(std::move(url)), progressToken_(std::move(progressToken)),
          onProgress_(std::move(onProgress)) {}

    /// @return false once the reply has been found (stop reading).
    bool feed(const char* data, size_t len) {
        buffer_.append(data, len);
        size_t pos;
        while (!reply_ && (pos = buffer_.find('\n')) != std::string::npos) {
            std::string line = buffer_.substr(0, pos);
            buffer_.erase(0, pos + 1);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            processLine(line);
        }
        return !reply_.has_value();
    }

    /// End of stream: an event without its terminating blank line still counts.
    void finish() {
        if (reply_) return;
        if (!buffer_.empty()) {
            std::string line = buffer_;
            buffer_.clear();
            if (!line.empty() && line.back() == '\r') line.pop_back();
            processLine(line);
        }
        dispatch();
    }

    const std::optional<json>& reply() const { return reply_; }

private:
    void processLine(const std::string& line) {
        if (line.empty()) {
            dispatch();
            return;
        }
        if (detail::startsWith(line, "data:")) {
            std::string payload = line.substr(5);
            if (!payload.empty() && payload.front() == ' ') payload.erase(0, 1);
            if (!data_.empty()) data_ += '\n';
            data_ += payload;
        }
        // `event:`, `id:`, `retry:` and `:` comments carry no JSON-RPC message.
    }

    void dispatch() {
        if (data_.empty()) return;
        std::string payload;
        payload.swap(data_);
        json message;
        try {
            message = parseBoundedJson(payload);
        } catch (const json::parse_error& e) {
            throw std::runtime_error("MCP server at " + url_ +
                                     " sent an SSE event that is not valid JSON (" + e.what() +
                                     "): " + snippet(payload) +
                                     ". Check that the URL points at an MCP endpoint.");
        }
        if (onProgress_ && isProgressFor(message, progressToken_)) {
            onProgress_(message["params"]);
            return;
        }
        refuseHttpElicitation(message, url_);
        if (isReplyTo(message, requestId_)) reply_ = std::move(message);
    }

    int requestId_;
    std::string url_;
    json progressToken_;
    std::function<void(const json&)> onProgress_;
    std::string buffer_;
    std::string data_;
    std::optional<json> reply_;
};

} // namespace

HttpTransport::HttpTransport(std::string url, HttpHeaders headers, int timeout, bool debug)
    : url_(std::move(url)),
      displayUrl_(redactCredentials(redactUrlCredentials(url_))),
      timeout_(timeout),
      // A long call timeout must not also mean waiting that long for a server that is not there.
      connectTimeout_((std::min)(timeout, 30)),
      debug_(debug) {
    if (!detail::startsWith(url_, "http://") && !detail::startsWith(url_, "https://")) {
        throw std::invalid_argument("MCP HTTP transport needs an http:// or https:// URL, got \"" +
                                    displayUrl_ + "\".");
    }
    if (timeout_ <= 0) {
        throw std::invalid_argument("MCP HTTP transport timeout must be > 0 seconds, got " +
                                    std::to_string(timeout_) + ".");
    }
    HttpClientConfig cfg;
    cfg.timeoutSec = timeout_;
    cfg.connectTimeoutSec = connectTimeout_;
    cfg.defaultHeaders = std::move(headers);
    cfg.debug = debug_;
    http_ = std::make_unique<HttpClient>(cfg);
}

HttpTransport::~HttpTransport() = default;

void HttpTransport::setCancelCheck(std::function<bool()> check) {
    MCPTransport::setCancelCheck(check);
    http_->setCancelCheck(std::move(check));
}

bool HttpTransport::connect() {
    connected_ = true;
    return true;
}

void HttpTransport::disconnect() {
    connected_ = false;
    sessionId_.clear();
    protocolVersion_.clear();
}

bool HttpTransport::isConnected() const {
    return connected_;
}

HttpHeaders HttpTransport::requestHeaders() const {
    HttpHeaders headers = {
        {"Accept", "application/json, text/event-stream"},
        {"Content-Type", "application/json"},
    };
    if (!sessionId_.empty()) headers["Mcp-Session-Id"] = sessionId_;
    if (!protocolVersion_.empty()) headers["MCP-Protocol-Version"] = protocolVersion_;
    return headers;
}

void HttpTransport::rethrowHttpError(const HttpError& e, const std::string& method,
                                     const std::string& note) {
    const int status = e.status();
    std::string remedy;
    if (status == 404 && !sessionId_.empty()) {
        // Spec: 404 on a session id means the server dropped the session.
        sessionId_.clear();
        protocolVersion_.clear();
        connected_ = false;
        remedy = "The server no longer knows this MCP session; reconnect to start a new one.";
    } else if (status == 401 || status == 403) {
        remedy = "Check the credentials in the server's \"headers\" (e.g. Authorization) "
                 "in the MCP config.";
    } else if (status == 404 || status == 405) {
        remedy = "Check that \"url\" in the MCP config is the server's MCP endpoint.";
    } else if (status >= 500) {
        remedy = "The MCP server failed; check its logs.";
    } else if (status == 0) {
        remedy = "Check that the MCP server is running and that \"url\" in the MCP "
                 "config is correct.";
    } else {
        remedy = "Check the MCP server config for this URL.";
    }
    // e.what() already names the URL and the status; the URL may carry a ?token=.
    throw std::runtime_error("MCP '" + method + "' failed: " + redactCredentials(e.what()) + " " + remedy + note);
}

std::string HttpTransport::cancelOnServer(int id, const std::string& reason) {
    const json message = {{"jsonrpc", "2.0"},
                          {"method", "notifications/cancelled"},
                          {"params", cancelledNotice(id, reason)}};
    if (debug_) {
        std::cerr << "[MCP] POST " << displayUrl_ << ": " << debugDump(message) << std::endl;
    }
    // Sent with the cancel check off: it has already fired and would stop this request too.
    struct Restore {
        HttpTransport& t;
        ~Restore() { t.http_->setCancelCheck(t.cancelCheck_); }
    } restore{*this};
    http_->setCancelCheck(nullptr);
    try {
        http_->post(url_, message.dump(), requestHeaders(), 2, 2);
    } catch (const HttpError& e) {
        return redactCredentials(e.what());  // it names the URL
    }
    return "";
}

json HttpTransport::sendRequest(const std::string& method, const json& params) {
    if (!connected_) {
        throw std::runtime_error("MCP HTTP transport for " + displayUrl_ + " is not connected");
    }
    if (method == "initialize") {
        // A new session starts without the previous one's headers.
        sessionId_.clear();
        protocolVersion_.clear();
    }

    const int id = requestId_++;
    const json token = progressTokenFor(method, id, static_cast<bool>(onProgress_));
    const json request = {{"jsonrpc", "2.0"},
                          {"id", id},
                          {"method", method},
                          {"params", withProgressToken(params, token)}};
    if (debug_) {
        std::cerr << "[MCP] POST " << displayUrl_ << ": " << debugDump(request) << std::endl;
    }

    std::string raw;
    SseReplyReader sse(id, displayUrl_, token, onProgress_);
    HttpResponse response;
    // The read timeout restarts with every chunk, so a server streaming progress needs this too.
    const auto totalDeadline = std::chrono::steady_clock::now() + totalCallLimit(timeout_);
    bool overTotal = false;
    try {
        response = http_->postStreaming(
            url_, request.dump(),
            [&](const char* data, size_t len) {
                if (std::chrono::steady_clock::now() >= totalDeadline) {
                    overTotal = true;
                    return false;
                }
                raw.append(data, len);
                return sse.feed(data, len);
            },
            requestHeaders(), timeout_, connectTimeout_);
    } catch (const HttpError& e) {
        const bool cancelled = cancelRequested();
        if (cancelled && method == "initialize") {
            // The spec forbids cancelling initialize; there is no session to clean up yet.
            throw MCPCancelledError("Stopped waiting for MCP 'initialize' at " + displayUrl_ + ": it was cancelled.");
        }
        if (e.status() != 0 || method == "initialize") rethrowHttpError(e, method);
        // No reply, but the server may have the request and still be running it.
        const std::string failure =
            cancelOnServer(id, cancelled ? "The client cancelled the call." : "The client timed out.");
        const std::string told = failure.empty()
                                     ? " The server was sent notifications/cancelled for request id " +
                                           std::to_string(id) + "."
                                     : " Telling the server to cancel request id " + std::to_string(id) +
                                           " failed too: " + failure;
        if (cancelled) {
            throw MCPCancelledError("Stopped waiting for MCP '" + method + "' at " + displayUrl_ + " (request id " +
                                    std::to_string(id) + "): the call was cancelled. It may still have run." +
                                    told);
        }
        rethrowHttpError(e, method, " (request id " + std::to_string(id) + "; it may still have run)." + told);
    }
    if (overTotal) {
        const std::string failure = cancelOnServer(id, "The client stopped waiting: the call ran too long.");
        throw std::runtime_error(
            "MCP server at " + displayUrl_ + " did not answer '" + method + "' (request id " + std::to_string(id) +
            ") within the " + secondsText(totalCallLimit(timeout_)) +
            "s limit on one call, though it kept the stream open; it may still have run. " +
            (failure.empty() ? "The server was sent notifications/cancelled for it."
                             : "Telling the server to cancel it failed too: " + failure) +
            " The limit is 10x its \"timeout\" in mcp_servers.json, at most an hour.");
    }

    const std::string contentType = detail::lowerAscii(response.header("Content-Type"));
    json reply;
    if (contentType.find("text/event-stream") != std::string::npos) {
        sse.finish();
        if (!sse.reply()) {
            throw std::runtime_error(
                "MCP server at " + displayUrl_ + " closed the SSE stream without answering '" +
                method + "' (request id " + std::to_string(id) +
                "). Resuming a stream with Last-Event-ID is not supported.");
        }
        reply = *sse.reply();
    } else if (contentType.find("application/json") != std::string::npos) {
        json body;
        try {
            body = parseBoundedJson(raw);
        } catch (const json::parse_error& e) {
            throw std::runtime_error("MCP server at " + displayUrl_ + " answered '" + method +
                                     "' with invalid JSON (" + e.what() + "): " + snippet(raw));
        }
        if (body.is_array()) {
            for (auto& message : body) {
                refuseHttpElicitation(message, displayUrl_);
                if (isReplyTo(message, id)) {
                    reply = std::move(message);
                    break;
                }
            }
        } else if (isReplyTo(body, id)) {
            reply = std::move(body);
        }
        if (reply.is_null()) {
            throw std::runtime_error("MCP server at " + displayUrl_ + " answered '" + method +
                                     "' without a JSON-RPC reply to request id " +
                                     std::to_string(id) + ": " + snippet(raw));
        }
    } else {
        throw std::runtime_error(
            "MCP server at " + displayUrl_ + " answered '" + method + "' with HTTP " +
            std::to_string(response.status) + " and Content-Type \"" +
            response.header("Content-Type") +
            "\"; expected application/json or text/event-stream. Check that \"url\" in "
            "the MCP config is the server's MCP endpoint.");
    }

    if (method == "initialize") {
        sessionId_ = response.header("Mcp-Session-Id");
        const json result = reply.value("result", json::object());
        if (result.is_object() && result.contains("protocolVersion") &&
            result["protocolVersion"].is_string()) {
            protocolVersion_ = result["protocolVersion"].get<std::string>();
        }
    }

    if (debug_) {
        std::cerr << "[MCP] Received: " << debugDump(reply) << std::endl;
    }
    return reply;
}

void HttpTransport::sendNotification(const std::string& method, const json& params) {
    if (!connected_) {
        throw std::runtime_error("MCP HTTP transport for " + displayUrl_ + " is not connected");
    }
    json message = {{"jsonrpc", "2.0"}, {"method", method}};
    if (!params.empty()) message["params"] = params;
    if (debug_) {
        std::cerr << "[MCP] POST " << displayUrl_ << ": " << debugDump(message) << std::endl;
    }

    HttpResponse response;
    try {
        response = http_->post(url_, message.dump(), requestHeaders(), timeout_, connectTimeout_);
    } catch (const HttpError& e) {
        rethrowHttpError(e, method);
    }

    // Spec answer is 202 with no body; a JSON-RPC error body is a rejection.
    if (response.body.find_first_not_of(" \t\r\n") == std::string::npos) return;
    json reply = parseBoundedJsonOrDiscarded(response.body);
    if (reply.is_object() && reply.contains("error")) {
        const json& error = reply["error"];
        const std::string detail =
            error.is_object() ? error.value("message", error.dump()) : error.dump();
        throw std::runtime_error("MCP server at " + displayUrl_ + " rejected '" + method +
                                 "' (HTTP " + std::to_string(response.status) + "): " + detail);
    }
}

// ---- MCPClient ----

namespace {
// Writing a request dumps it, which recurses once per level of nesting.
void requireSendable(const std::string& server, const std::string& method, const json& params) {
    if (jsonDepthWithin(params)) return;
    throw std::runtime_error("The '" + method + "' request for MCP server '" + server + "' nests more than " +
                             std::to_string(kMaxWireJsonDepth) + " levels deep, so it was not sent.");
}
}  // namespace

// Same version the Python client requests (src/gaia/mcp/protocol.py).
constexpr const char* kMcpProtocolVersion = "2025-11-25";

MCPClient::MCPClient(const std::string& name, std::unique_ptr<MCPTransport> transport, bool debug)
    : name_(name), transport_(std::move(transport)), debug_(debug) {}

// ---- Elicitation: a server's question to the user ----

namespace {
json rpcReply(const json& id, const json& result) { return {{"jsonrpc", "2.0"}, {"id", id}, {"result", result}}; }

json rpcError(const json& id, int code, const std::string& message) {
    return {{"jsonrpc", "2.0"}, {"id", id}, {"error", {{"code", code}, {"message", message}}}};
}

constexpr int kRpcInvalidRequest = -32600;
constexpr int kRpcMethodNotFound = -32601;
constexpr int kRpcInvalidParams = -32602;
constexpr size_t kMaxElicitationFields = 8;

/// One line of a server's text, bounded, for an error or a note.
std::string quoted(const std::string& text) { return "'" + utf8Clip(visible(text, Shown::Name), 80) + "'"; }

/// The required booleans of a form that asks for nothing but booleans, each described.
/// nullopt, with `why`, for any form a yes or a no cannot fill in faithfully.
std::optional<std::vector<std::string>> yesNoForm(const json& schema, std::string& why) {
    const auto type = schema.find("type");
    if (type != schema.end() && *type != "object") {
        why = "its form is not an object";
        return std::nullopt;
    }
    const json properties = schema.value("properties", json::object());
    if (!properties.is_object()) {
        why = "its form's \"properties\" is not an object";
        return std::nullopt;
    }
    if (properties.size() > kMaxElicitationFields) {
        why = "its form has " + std::to_string(properties.size()) + " fields";
        return std::nullopt;
    }
    for (const auto& [name, field] : properties.items()) {
        if (field.is_object() && field.value("type", json()) == "boolean") continue;
        const json kind = field.is_object() ? field.value("type", json()) : json();
        const std::string typed = kind.is_string() ? " (" + quoted(kind.get<std::string>()) + ")" : "";
        why = "its form asks for " + quoted(name) + typed + ", which is not a yes or no";
        return std::nullopt;
    }
    std::vector<std::string> confirms;
    const json required = schema.value("required", json::array());
    if (!required.is_array()) {
        why = "its form's \"required\" is not a list";
        return std::nullopt;
    }
    for (const auto& name : required) {
        if (!name.is_string() || !properties.contains(name.get<std::string>())) {
            why = "its form requires a field it does not define";
            return std::nullopt;
        }
        const json& field = properties[name.get<std::string>()];
        std::string described;
        // The description first: a generated title is often just the field's name again.
        for (const char* key : {"description", "title"}) {
            const auto text = field.find(key);
            if (text == field.end() || !text->is_string() || text->get<std::string>().empty()) continue;
            described = text->get<std::string>();
            break;
        }
        confirms.push_back(utf8Clip(name.get<std::string>(), 80) +
                           (described.empty() ? "" : ": " + utf8Clip(described, 200)));
    }
    return confirms;
}
}  // namespace

struct MCPClient::Elicitation {
    std::string server;
    MCPElicitationHost host;
    bool offered = false;            // connect() told the server it may ask
    int asked = 0;                   // questions the tools/call in flight has sent
    std::vector<std::string> notes;  // what the model is told about them

    std::string who() const { return "MCP server '" + visible(server, Shown::Name) + "'"; }

    /// Answered no without asking anyone: the person and the model are both told why.
    void refuse(const std::string& why) {
        const std::string line = who() + " asked the user to confirm something, and " + why +
                                 ". The user was not asked, and the server was told no.";
        notes.push_back(line);
        if (host.refused) host.refused(line);
    }

    json answer(const std::string& inFlight, const json& request) {
        if (request["method"] != "elicitation/create") return nullptr;
        const json& id = request["id"];
        if (!offered || !host.ask) {
            return rpcError(id, kRpcMethodNotFound, "This client did not offer elicitation on this connection.");
        }
        if (inFlight != "tools/call") {
            refuse("GAIA takes such a question only while one of the server's tools is running");
            return rpcError(id, kRpcInvalidRequest, "Elicitation is answered only during a tools/call.");
        }
        if (++asked > kMaxMcpElicitationsPerCall) {
            // Said once: a server that keeps asking must not fill the screen either.
            if (asked == kMaxMcpElicitationsPerCall + 1) {
                refuse("it had already asked " + std::to_string(kMaxMcpElicitationsPerCall) +
                       " times in this one call, which is the most GAIA allows");
            }
            return rpcReply(id, {{"action", "decline"}});
        }
        const json params = request.value("params", json());
        const auto invalid = [&](const std::string& why, const std::string& told) {
            refuse(why);
            return rpcError(id, kRpcInvalidParams, told);
        };
        if (!params.is_object()) return invalid("its request was malformed", "params must be an object.");
        const json mode = params.value("mode", json("form"));
        if (mode != "form") {
            return invalid("it asked in a way GAIA does not support (only a form is)",
                           "Only form mode elicitation is supported.");
        }
        const auto message = params.find("message");
        if (message == params.end() || !message->is_string()) {
            return invalid("its request was malformed", "params.message must be a string.");
        }
        const std::string text = message->get<std::string>();
        if (text.size() > kMaxMcpElicitationMessageBytes) {
            return invalid("its question was too long to show (" + std::to_string(text.size()) + " bytes)",
                           "params.message is over " + std::to_string(kMaxMcpElicitationMessageBytes) + " bytes.");
        }
        if (text.find_first_not_of(" \t\r\n") == std::string::npos) {
            return invalid("its question was empty", "params.message is empty.");
        }
        const auto schema = params.find("requestedSchema");
        if (schema == params.end() || !schema->is_object()) {
            return invalid("its request was malformed", "params.requestedSchema must be an object.");
        }
        const size_t schemaBytes = schema->dump(-1, ' ', false, json::error_handler_t::replace).size();
        if (schemaBytes > kMaxMcpElicitationSchemaBytes) {
            return invalid("its form was too large (" + std::to_string(schemaBytes) + " bytes)",
                           "params.requestedSchema is over " + std::to_string(kMaxMcpElicitationSchemaBytes) +
                               " bytes.");
        }
        std::string why;
        const std::optional<std::vector<std::string>> confirms = yesNoForm(*schema, why);
        if (!confirms) {
            refuse(why + ". GAIA can only pass on a yes or a no, so it cannot collect that input");
            return rpcReply(id, {{"action", "decline"}});
        }

        MCPElicitationAnswer answer;
        try {
            answer = host.ask(MCPElicitation{server, text, *confirms});
        } catch (const std::exception& e) {
            refuse(std::string("asking the user failed (") + e.what() + ")");
            return rpcReply(id, {{"action", "decline"}});
        }
        if (!answer.note.empty()) notes.push_back(answer.note);
        if (answer.action == MCPElicitationAction::Cancel) return rpcReply(id, {{"action", "cancel"}});
        if (answer.action == MCPElicitationAction::Decline) return rpcReply(id, {{"action", "decline"}});
        json content = json::object();
        for (const auto& name : schema->value("required", json::array())) content[name.get<std::string>()] = true;
        return rpcReply(id, {{"action", "accept"}, {"content", content}});
    }
};

std::vector<std::string> MCPClient::takeDiscoveryRefusals() {
    std::vector<std::string> lines;
    if (elicitation_) lines.swap(elicitation_->notes);
    return lines;
}

void MCPClient::setElicitationHost(MCPElicitationHost host) {
    if (!elicitation_) elicitation_ = std::make_shared<Elicitation>();
    elicitation_->server = name_;
    elicitation_->host = std::move(host);
    // Held by the handler, not `this`: the client may be moved.
    transport_->setServerRequestHandler(
        [state = elicitation_](const std::string& inFlight, const json& request) {
            return state->answer(inFlight, request);
        });
}

MCPClient MCPClient::fromCommand(const std::string& name, const std::string& command,
                                  int timeout, bool debug) {
    auto transport = std::make_unique<StdioTransport>(command, timeout, debug);
    return MCPClient(name, std::move(transport), debug);
}

int mcpServerTimeout(const std::string& name, const json& config, int fallback) {
    if (!config.is_object()) return fallback;
    const auto it = config.find("timeout");
    if (it == config.end() || it->is_null()) return fallback;
    // A comparison, not isfinite: it refuses NaN and infinity too.
    if (!it->is_number() || !(it->get<double>() > 0 && it->get<double>() <= kMcpMaxServerTimeoutSec)) {
        throw std::invalid_argument("MCP server '" + name + "' has timeout " + it->dump() +
                                    " in its config; it must be a positive number of seconds, at most " +
                                    std::to_string(kMcpMaxServerTimeoutSec) + ". Fix it in mcp_servers.json.");
    }
    return static_cast<int>(std::ceil(it->get<double>()));
}

std::vector<std::string> mcpAlwaysAllow(const std::string& name, const json& config) {
    std::vector<std::string> out;
    if (!config.is_object() || !config.contains("alwaysAllow")) return out;
    const std::string where = "MCP server '" + name + "': \"alwaysAllow\"";
    const json& list = config["alwaysAllow"];
    if (!list.is_array()) {
        throw std::invalid_argument(where + " must be an array of tool names or globs, e.g. [\"get_*\"], got " +
                                    std::string(list.type_name()) + ". Fix the entry in your MCP config.");
    }
    for (size_t i = 0; i < list.size(); ++i) {
        const std::string at = where + "[" + std::to_string(i) + "]";
        if (!list[i].is_string()) {
            throw std::invalid_argument(at + " must be a tool name or glob, got " +
                                        std::string(list[i].type_name()) + ". Fix the entry in your MCP config.");
        }
        const std::string pattern = list[i].get<std::string>();
        if (const std::string why = detail::toolGlobProblem(pattern); !why.empty()) {
            throw std::invalid_argument(at + " " + why + ". Name one of the server's tools, or a glob such as "
                                             "\"get_*\". Fix the entry in your MCP config.");
        }
        out.push_back(pattern);
    }
    return out;
}

MCPClient MCPClient::fromConfig(const std::string& name, const json& config,
                                 int timeout, bool debug) {
    if (!config.is_object()) {
        throw std::invalid_argument("MCP server '" + name + "' config must be a JSON object");
    }
    timeout = mcpServerTimeout(name, config, timeout);

    std::string type;
    if (config.contains("type")) {
        if (!config["type"].is_string()) {
            throw std::invalid_argument("MCP server '" + name + "': \"type\" must be a string");
        }
        type = config["type"].get<std::string>();
        if (type != "stdio" && type != "http" && type != "streamable-http") {
            throw std::invalid_argument(
                "MCP server '" + name + "' uses the '" + type + "' transport, which GAIA's C++ "
                "MCP client does not speak. Use \"stdio\" or \"http\" (Streamable HTTP).");
        }
    } else if (config.contains("url")) {
        if (config.contains("command")) {
            throw std::invalid_argument(
                "MCP server '" + name + "' has both \"command\" and \"url\"; set \"type\" to "
                "\"stdio\" or \"http\" to say which transport to use.");
        }
        type = "http";
    } else {
        type = "stdio";
    }

    if (type == "http" || type == "streamable-http") {
        if (!config.contains("url") || !config["url"].is_string() ||
            config["url"].get<std::string>().empty()) {
            throw std::invalid_argument(
                "MCP server '" + name + "' is an HTTP server but has no \"url\". Add the "
                "server's MCP endpoint, e.g. {\"type\": \"http\", \"url\": "
                "\"http://localhost:8000/mcp\"}.");
        }
        HttpHeaders headers;
        if (config.contains("headers")) {
            if (!config["headers"].is_object()) {
                throw std::invalid_argument("MCP server '" + name +
                                            "': \"headers\" must be an object of strings");
            }
            for (const auto& kv : config["headers"].items()) {
                const json& hv = kv.value();
                if (hv.is_object() && hv.contains("$keyring") && hv["$keyring"].is_string()) {
                    try {
                        headers[kv.key()] = resolveKeyringReference(hv["$keyring"].get<std::string>());
                    } catch (const std::exception& e) {
                        throw std::invalid_argument("MCP server '" + name + "' header \"" +
                                                    kv.key() + "\": " + e.what());
                    }
                    continue;
                }
                if (!kv.value().is_string()) {
                    throw std::invalid_argument("MCP server '" + name + "': headers[\"" +
                                                kv.key() + "\"] must be a string");
                }
                headers[kv.key()] = expandMcpEnvVars(
                    kv.value().get<std::string>(),
                    "MCP server '" + name + "' header \"" + kv.key() + "\"");
            }
        }
        auto transport = std::make_unique<HttpTransport>(config["url"].get<std::string>(),
                                                         std::move(headers), timeout, debug);
        return MCPClient(name, std::move(transport), debug);
    }

    const auto got = [](const json& v) { return std::string(v.type_name()); };
    if (!config.contains("command")) {
        throw std::invalid_argument("MCP server '" + name + "' has no \"command\": name the program that "
                                    "starts it, or give a \"url\" for an HTTP server.");
    }
    if (!config["command"].is_string()) {
        throw std::invalid_argument("MCP server '" + name + "': \"command\" must be a string naming the program "
                                    "to start (its arguments go in \"args\"), got " + got(config["command"]));
    }

    std::string command = config["command"].get<std::string>();
    std::vector<std::string> args;
    if (config.contains("args")) {
        const json& list = config["args"];
        const bool ok = list.is_array() &&
                        std::all_of(list.begin(), list.end(), [](const json& a) { return a.is_string(); });
        if (!ok) {
            throw std::invalid_argument(
                "MCP server '" + name + "': \"args\" must be an array of strings, e.g. [\"-y\", \"server\"], got " +
                snippet(list.dump(-1, ' ', false, json::error_handler_t::replace)));
        }
        for (const auto& arg : list) {
            args.push_back(arg.get<std::string>());
        }
    }

    std::map<std::string, std::string> envVars;
    if (config.contains("env") && !config["env"].is_object() && !config["env"].is_null()) {
        throw std::invalid_argument("MCP server '" + name + "': \"env\" must be an object of variable names "
                                    "and values, got " + got(config["env"]));
    }
    if (config.contains("env") && config["env"].is_object()) {
        for (const auto& kv : config["env"].items()) {
            const json& v = kv.value();
            if (v.is_string()) {
                envVars[kv.key()] = v.get<std::string>();
            } else if (v.is_number() || v.is_boolean()) {
                envVars[kv.key()] = v.dump();
            } else if (v.is_object() && v.contains("$keyring") && v["$keyring"].is_string()) {
                try {
                    envVars[kv.key()] = resolveKeyringReference(v["$keyring"].get<std::string>());
                } catch (const std::exception& e) {
                    throw std::invalid_argument("MCP server '" + name + "' env \"" + kv.key() +
                                                "\": " + e.what());
                }
            } else {
                throw std::invalid_argument("MCP server '" + name + "': env[\"" + kv.key() +
                                            "\"] must be a string or a {\"$keyring\": ...} reference");
            }
        }
    }

    auto transport = std::make_unique<StdioTransport>(command, args, envVars, timeout, debug);

    return MCPClient(name, std::move(transport), debug);
}

MCPClient::~MCPClient() {
    disconnect();
}

MCPClient::MCPClient(MCPClient&&) noexcept = default;
MCPClient& MCPClient::operator=(MCPClient&&) noexcept = default;

bool MCPClient::connect() {
    lastError_.clear();

    try {
        if (!transport_->connect()) {
            lastError_ = "Failed to establish transport connection to '" + name_ + "'";
            return false;
        }
    } catch (const std::exception& e) {
        lastError_ = std::string("Transport error for '") + name_ + "': " + e.what();
        return false;
    }

    // Offered only where a question can be both answered and written back.
    json capabilities = json::object();
    if (elicitation_) {
        elicitation_->offered = elicitation_->host.ask && transport_->answersServerRequests();
        if (elicitation_->offered) capabilities["elicitation"] = {{"form", json::object()}};
    }

    try {
        // Send initialize request
        json response = transport_->sendRequest("initialize", {
            {"protocolVersion", kMcpProtocolVersion},
            {"clientInfo", {
                {"name", "GAIA C++ MCP Client"},
                {"version", "0.1.0"}
            }},
            {"capabilities", capabilities}
        });

        if (response.contains("error")) {
            auto error = response["error"];
            lastError_ = "Initialization failed: " + error.value("message", "Unknown error");
            return false;
        }

        auto result = response.value("result", json::object());
        serverInfo_ = result.value("serverInfo", json::object());
        capabilities_ = result.value("capabilities", json::object());

        transport_->sendNotification("notifications/initialized");

        if (debug_) {
            std::cerr << "[MCP] Connected to '" << name_ << "' - "
                      << serverInfo_.value("name", "Unknown") << std::endl;
        }
        return true;

    } catch (const std::exception& e) {
        lastError_ = std::string("Error during initialization: ") + e.what();
        disconnect();
        return false;
    }
}

void MCPClient::disconnect() {
    if (transport_) {
        transport_->disconnect();
    }
    cachedTools_.reset();
    toolWarnings_.clear();
}

bool MCPClient::isConnected() const {
    return transport_ && transport_->isConnected();
}

namespace {
std::string stringField(const json& o, const char* key) {
    const auto it = o.find(key);
    return it != o.end() && it->is_string() ? it->get<std::string>() : std::string();
}
} // namespace

std::vector<MCPToolSchema> MCPClient::listTools(bool refresh) {
    if (cachedTools_.has_value() && !refresh) {
        return cachedTools_.value();
    }

    // A server that can't list its tools is broken, not tool-less.
    json toolsData = json::array();
    std::string cursor;
    for (int page = 0; page < 100; ++page) {
        json params = json::object();
        if (!cursor.empty()) params["cursor"] = cursor;
        const json result = request("tools/list", params);
        for (auto& item : result.value("tools", json::array())) toolsData.push_back(item);
        const auto next = result.find("nextCursor");
        if (next == result.end() || !next->is_string() || *next == cursor) break;
        cursor = next->get<std::string>();
        if (cursor.empty()) break;
    }

    std::vector<MCPToolSchema> tools;
    toolWarnings_.clear();
    size_t skipped = 0;
    const auto server = visible(utf8Clip(name_, 96), Shown::Name);
    for (const auto& toolJson : toolsData) {
        MCPToolSchema tool;
        tool.name = stringField(toolJson, "name");
        const auto skip = [&](const char* key, const std::string& reason) {
            if (++skipped > 5) return;
            const auto label = visible(utf8Clip(tool.name, 96), Shown::Name);
            toolWarnings_.push_back({"Skipped '" + label + "' from MCP server '" + server + "'. " + reason,
                                     key, {{"tool", label}, {"server", server}}});
        };
        if (tool.name.find_first_not_of(" \t\r\n") == std::string::npos) {
            if (++skipped <= 5) {
                const auto index = std::to_string(tools.size() + skipped);
                toolWarnings_.push_back({"Skipped entry " + index + " from MCP server '" + server +
                                             "'. The tool needs a non-empty name.",
                                         "chat.mcpMissingToolName", {{"index", index}, {"server", server}}});
            }
            continue;
        }
        if (toolJson.contains("description") && !toolJson["description"].is_string()) {
            skip("chat.mcpBadToolDescription", "The tool description must be text.");
            continue;
        }
        tool.description = stringField(toolJson, "description");
        tool.inputSchema = toolJson.value("inputSchema", json::object());
        auto& schema = tool.inputSchema;
        if (schema.is_null()) schema = json::object();
        for (const auto* key : {"properties", "required"}) {
            if (schema.contains(key) && schema[key].is_null()) schema.erase(key);
        }
        if (!schema.is_object() || (schema.contains("properties") && !schema["properties"].is_object()) ||
            (schema.contains("required") && !schema["required"].is_array())) {
            skip("chat.mcpBadToolSchema", "Check the tool's inputSchema, properties and required fields.");
            continue;
        }

        // A missing or non-object `annotations` degrades to {} — which the
        // classifier reads as "unproven", not as "trusted".
        json rawAnnotations = toolJson.value("annotations", json::object());
        if (rawAnnotations.is_object()) {
            tool.annotations = std::move(rawAnnotations);
        }

        tools.push_back(std::move(tool));
    }

    if (skipped > toolWarnings_.size()) {
        const auto count = std::to_string(skipped - toolWarnings_.size());
        toolWarnings_.push_back({"Skipped additional invalid tools from MCP server '" + server + "' (" + count + ").",
                                 "chat.mcpMoreSkippedTools", {{"count", count}, {"server", server}}});
    }
    cachedTools_ = tools;
    return tools;
}

namespace {
std::string contentBlockText(const json& block) {
    if (!block.is_object()) return block.dump(-1, ' ', false, json::error_handler_t::replace);
    const std::string type = stringField(block, "type");
    if (type == "text" && block.contains("text") && block["text"].is_string()) return block["text"].get<std::string>();
    if (type == "image" || type == "audio") {
        const std::string mime = stringField(block, "mimeType");
        return "[" + type + (mime.empty() ? "" : " (" + mime + ")") + " returned by the tool, not shown]";
    }
    if (type == "resource_link") {
        const std::string name = stringField(block, "name");
        return "[link: " + (name.empty() ? "" : name + " ") + stringField(block, "uri") + "]";
    }
    if (type == "resource" && block.contains("resource") && block["resource"].is_object()) {
        const json& r = block["resource"];
        if (r.contains("text") && r["text"].is_string()) return r["text"].get<std::string>();
        return "[binary resource " + stringField(r, "uri") + ", not shown]";
    }
    // A block this client doesn't know is passed on whole, not dropped.
    return block.dump(-1, ' ', false, json::error_handler_t::replace);
}
}  // namespace

json mcpToolResultForModel(const json& result) {
    if (!result.is_object() || !result.contains("content") || !result["content"].is_array()) return result;
    std::string text;
    for (const auto& block : result["content"]) {
        const std::string part = contentBlockText(block);
        if (part.empty()) continue;
        if (!text.empty()) text += "\n";
        text += part;
    }
    json out = json::object();
    const auto isError = result.find("isError");
    if (isError != result.end() && isError->is_boolean() && isError->get<bool>()) {
        out["isError"] = true;
        out["error"] = text.empty() ? "The MCP tool reported an error without a message." : text;
    } else {
        out["content"] = text;
    }
    if (!result.contains("structuredContent")) return out;
    // A server sends structured content again as text, often indented: the model reads it once.
    const json& structured = result["structuredContent"];
    const json said = json::parse(text, nullptr, false);
    const bool wrapped = structured.is_object() && structured.size() == 1 && structured.contains("result");
    if (!said.is_discarded() && said.is_structured() && (said == structured || (wrapped && said == structured["result"]))) {
        out[out.contains("error") ? "error" : "content"] = said.dump(-1, ' ', false, json::error_handler_t::replace);
        return out;
    }
    out["structuredContent"] = structured;
    return out;
}

json MCPClient::callTool(const std::string& toolName, const json& arguments) {
    if (!isConnected()) {
        throw std::runtime_error("Not connected to MCP server '" + name_ + "'");
    }
    requireSendable(name_, "tools/call", arguments);

    if (debug_) {
        std::cerr << "[MCP] Calling tool: " << toolName << std::endl;
        std::cerr << "[MCP] Arguments: " << debugDump(arguments) << std::endl;
    }

    if (elicitation_) {
        elicitation_->asked = 0;
        elicitation_->notes.clear();
    }
    json response = transport_->sendRequest("tools/call", {
        {"name", toolName},
        {"arguments", arguments}
    });
    // The server words its own refusal; this says what GAIA did with its question.
    const auto withNote = [this](json out) {
        if (!elicitation_ || elicitation_->notes.empty() || !out.is_object()) return out;
        std::string note;
        for (const auto& line : elicitation_->notes) note += (note.empty() ? "" : " ") + line;
        out["client_note"] = note;
        return out;
    };

    if (response.contains("error")) {
        auto error = response["error"];
        return withNote(json{{"error", error.value("message", "Unknown error")}});
    }

    json result = response.value("result", json::object());

    if (debug_) {
        std::cerr << "[MCP] Tool " << toolName << " completed." << std::endl;
    }

    return withNote(mcpToolResultForModel(result));
}

void MCPClient::setCancelCheck(std::function<bool()> check) {
    transport_->setCancelCheck(std::move(check));
}

void MCPClient::setProgressCallback(std::function<void(const json&)> onProgress) {
    transport_->setProgressCallback(std::move(onProgress));
}

namespace {
// One line for a server's notifications/progress: "server: message (3/10)". The text is the
// server's, so it is clipped and its hidden characters coded before a console shows it.
std::string describeMcpProgress(const std::string& server, const json& params) {
    constexpr size_t kMax = 200;
    std::string message;
    const auto text = params.find("message");
    // Clipped before coding too, so a huge message costs nothing.
    if (text != params.end() && text->is_string()) message = utf8Clip(text->get<std::string>(), kMax);
    message = utf8Clip(visible(message, Shown::Line), kMax);
    // What the coding leaves as written (a tab) must not move a console's cursor either.
    for (char& c : message) {
        if (static_cast<unsigned char>(c) < 0x20 || c == 0x7f) c = ' ';
    }
    const auto number = [&params](const char* key) -> std::string {
        const auto it = params.find(key);
        if (it == params.end() || !it->is_number()) return "";
        const double v = it->get<double>();
        if (!std::isfinite(v)) return "";
        std::ostringstream out;
        out << v;
        return out.str();
    };
    const std::string progress = number("progress");
    const std::string total = number("total");
    std::string count = progress.empty() ? "" : total.empty() ? progress : progress + "/" + total;
    std::string line = visible(server, Shown::Name) + ":";
    if (!message.empty()) line += " " + message;
    if (!count.empty()) line += message.empty() ? " " + count : " (" + count + ")";
    if (message.empty() && count.empty()) line += " working";
    return line;
}
}  // namespace

void MCPClient::setProgressLineCallback(std::function<void(const std::string&)> show) {
    struct Last {
        std::mutex mu;
        std::optional<std::chrono::steady_clock::time_point> shown;
    };
    auto last = std::make_shared<Last>();
    setProgressCallback([server = name_, show = std::move(show), last](const json& params) {
        {
            std::lock_guard<std::mutex> lock(last->mu);
            const auto now = std::chrono::steady_clock::now();
            if (last->shown && now - *last->shown < std::chrono::milliseconds(250)) return;
            last->shown = now;
        }
        show(describeMcpProgress(server, params));
    });
}

json MCPClient::request(const std::string& method, const json& params) {
    if (!isConnected()) {
        throw std::runtime_error("Not connected to MCP server '" + name_ + "'");
    }
    requireSendable(name_, method, params);
    json response = transport_->sendRequest(method, params);
    if (response.contains("error")) {
        const json& e = response["error"];
        throw std::runtime_error("MCP server '" + name_ + "' refused " + method + ": " +
                                 (e.is_object() ? e.value("message", e.dump()) : e.dump()));
    }
    return response.value("result", json::object());
}

json MCPClient::listResources() {
    json all = json::array();
    std::string cursor;
    for (int page = 0; page < 100; ++page) {
        json params = json::object();
        if (!cursor.empty()) params["cursor"] = cursor;
        json r = request("resources/list", params);
        for (auto& item : r.value("resources", json::array())) all.push_back(item);
        cursor = stringField(r, "nextCursor");
        if (cursor.empty()) break;
    }
    return all;
}

json MCPClient::readResource(const std::string& uri) {
    return request("resources/read", {{"uri", uri}}).value("contents", json::array());
}

json MCPClient::listPrompts() {
    json all = json::array();
    std::string cursor;
    for (int page = 0; page < 100; ++page) {
        json params = json::object();
        if (!cursor.empty()) params["cursor"] = cursor;
        json r = request("prompts/list", params);
        for (auto& item : r.value("prompts", json::array())) all.push_back(item);
        cursor = stringField(r, "nextCursor");
        if (cursor.empty()) break;
    }
    return all;
}

json MCPClient::getPrompt(const std::string& name, const json& arguments) {
    return request("prompts/get", {{"name", name}, {"arguments", arguments}});
}

} // namespace gaia
