// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Ask before text a turn read from a private source leaves through a web tool.
// Mirrors Python's gaia.agents.base.egress; the design note is
// docs/plans/egress-check-and-chat-retention.md.
//
// A turn starts clean. Each private read (memory, past chats, documents, MCP
// servers, files outside the chat's folders) keeps the text it returned. An
// outbound call whose payload holds that text asks first: a 16-character run
// of letters or digits, a distinctive token (address, long number, code), the
// same after percent, base64 or hex decoding, or a run split across calls.

#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <unordered_set>
#include <utility>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {
namespace egress {

/// Letters or digits a copied run must share with a private read to count.
constexpr size_t RUN = 16;
/// Normalized text kept per private read, and for the whole turn.
constexpr size_t SOURCE_MAX = 256 * 1024;
constexpr size_t TURN_MAX = 4 * 1024 * 1024;
/// Normalized characters of earlier calls a split run may reach back over.
constexpr size_t STREAM_TAIL = 4096;
/// Payload characters examined per call; a longer one is cut, never skipped.
constexpr size_t PAYLOAD_MAX = 16 * 1024;
/// Distinctive tokens kept per turn.
constexpr size_t TOKENS_MAX = 50000;

/// Kinds of call that send something out.
constexpr const char* SEARCH = "search";
constexpr const char* FETCH = "fetch";
constexpr const char* FORM = "form";
constexpr const char* MCP = "mcp";

/// ASCII letters and digits lower-cased, bytes of 0x80 and above kept, the rest removed.
GAIA_API std::string normalize(const std::string& text);

/// The distinctive tokens in `text`, normalized: addresses, numbers, codes.
GAIA_API std::vector<std::string> tokensOf(const std::string& text);

/// `fragment`, then what it reads as after percent, base64 or hex decoding.
GAIA_API std::vector<std::string> decodings(const std::string& fragment);

/// The parts of `url` a sender chooses: host labels, user info, path, query and fragment.
GAIA_API std::vector<std::string> urlFragments(const std::string& url);

/// The lower-cased host `url` names, "" when it names none.
GAIA_API std::string urlHost(const std::string& url);

/// What a call sends out: its kind, the payload's fragments, and the URL for a fetch.
struct GAIA_API Outbound {
    std::string kind;
    std::vector<std::string> fragments;
    std::string url;
};

/// The outbound payload of `toolName`, or nullopt for a tool that sends nothing out.
GAIA_API std::optional<Outbound> outbound(const std::string& toolName, const json& args);

/// Everything one call sends out, in order: one payload per sending step for
/// browser_batch, at most one for any other tool.
GAIA_API std::vector<Outbound> outbounds(const std::string& toolName, const json& args);

/// How a prompt names where `toolName`'s result came from, "" when it is not private.
/// File reads are private only outside the chat's folders, which the caller judges.
GAIA_API std::string privateSource(const std::string& toolName);

/// Whether `userText` asks for this kind of call in so many words, not negated.
GAIA_API bool userAskedFor(const std::string& kind, const std::string& url, const std::string& userText,
                           const std::string& toolName = "");

}  // namespace egress

/// Why a call asks: where the text came from and how it was found.
struct GAIA_API EgressHit {
    std::string source;
    std::string how;

    std::string note(const std::string& destination) const;
};

/// One turn's private reads, and the outbound text already sent. Not thread-safe.
class GAIA_API EgressGuard {
public:
    /// Start a new turn: nothing private read, nothing sent.
    void reset();

    /// Keep `text`, which a private read returned, labelled `source`.
    void notePrivate(const std::string& source, const std::string& text);

    /// Why sending `fragments` would carry private text out, or nullopt.
    /// A call that carries none is recorded as sent; one that would ask is not.
    std::optional<EgressHit> check(const std::vector<std::string>& fragments, const std::string& userText,
                                   const std::string& url = "");

    bool privateRead() const { return privateRead_; }

private:
    std::optional<std::string> runSource(const std::string& run) const;
    std::optional<std::string> find(const std::string& norm, const std::string& user, size_t start = 0) const;
    std::optional<std::string> token(const std::string& norm, const std::string& user,
                                     const std::string& sent = "") const;
    bool linksTo(const std::string& url) const;
    void commit(const std::vector<std::string>& fragments);

    std::vector<std::pair<std::string, std::string>> sources_;  // label, normalized text
    std::vector<std::pair<std::string, std::string>> tokens_;   // token, label; first label wins
    std::unordered_set<std::string> tokenSet_;
    std::vector<uint8_t> bloom_;  // allocated on the first kept read; a hit is confirmed by a substring search
    size_t kept_ = 0;
    std::unordered_set<std::string> seenFragments_;
    std::string stream_;
    bool privateRead_ = false;
};

} // namespace gaia
