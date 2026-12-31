// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Apart from security.cpp so a static link pulls in the web tools' address screen only for a
// program that calls shellPrivateFetchNote (gaiacpp), not for every user of the security checks.

#include "gaia/json_utils.h"
#include "gaia/security.h"
#include "gaia/web_tools.h"

#include <algorithm>
#include <cctype>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "long_option.h"
#include "path_utils.h"
#include "settings.h"
#include "text_util.h"

namespace gaia {

using detail::programName;

namespace {

// Words by segment for the private-fetch check: like credentialWords, tolerant
// where isReadOnlyShellCommand is strict, but braces stay in a word so a curl
// URL glob (`http://{a,b}/`) still reads as one word. A redirection's target
// word is dropped.
std::vector<std::vector<std::string>> fetchWords(const std::string& command) {
    std::vector<std::vector<std::string>> segments{{}};
    std::string word;
    bool inWord = false;
    bool dropNext = false;
    char quote = 0;
    const auto endWord = [&] {
        if (inWord && !dropNext) segments.back().push_back(word);
        if (inWord) dropNext = false;
        word.clear();
        inWord = false;
    };
    const auto newSegment = [&] {
        endWord();
        if (!segments.back().empty()) segments.emplace_back();
    };
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        if (quote) {
            if (c == quote) {
                quote = 0;
            } else {
                word += c;
            }
            continue;
        }
        if (c == '\'' || c == '"') {
            quote = c;
            inWord = true;
        } else if (c == ' ' || c == '\t') {
            endWord();
        } else if (c == ';' || c == '|' || c == '&' || c == '(' || c == ')' || c == '`' || c == '\n' ||
                   c == '\r') {
            newSegment();
        } else if (c == '$' && i + 1 < command.size() && command[i + 1] == '(') {
            newSegment();
            ++i;
        } else if (c == '<' || c == '>') {
            // `2>`: the digit is the stream, not a word.
            if (c == '>' && inWord && word.find_first_not_of("0123456789") == std::string::npos) {
                word.clear();
                inWord = false;
            }
            endWord();
            dropNext = true;
            while (i + 1 < command.size() && (command[i + 1] == '>' || command[i + 1] == '&')) ++i;
        } else {
            word += c;
            inWord = true;
        }
    }
    endWord();
    if (segments.back().empty() && segments.size() > 1) segments.pop_back();
    return segments;
}

bool isFetcherProgram(const std::string& program) {
    static const std::set<std::string> fetchers = {"curl", "wget", "wget2", "fetch", "invoke-webrequest", "iwr",
                                                   "invoke-restmethod", "irm"};
    return fetchers.count(program) != 0;
}

std::string normalizedHost(std::string host) {
    host = detail::lowerAscii(std::move(host));
    const size_t zone = host.find('%');
    if (zone != std::string::npos) host.erase(zone);
    while (!host.empty() && host.back() == '.') host.pop_back();
    if (!host.empty() && host.front() == '[' && host.back() == ']') host = host.substr(1, host.size() - 2);
    return host;
}

bool endsWithText(const std::string& text, const std::string& suffix) {
    return text.size() >= suffix.size() && text.compare(text.size() - suffix.size(), suffix.size(), suffix) == 0;
}

// True when `host` (already normalized) is a name that always answers with a
// local address, or one only a local network uses. Names are read as written:
// no name is looked up, mirroring the Python shell guard.
bool localTextualName(const std::string& host, bool& loopbackName) {
    loopbackName = host == "localhost" || endsWithText(host, ".localhost") || host == "localtest.me" ||
                   host == "lvh.me" || host == "vcap.me" || endsWithText(host, ".localtest.me") ||
                   endsWithText(host, ".lvh.me") || endsWithText(host, ".vcap.me");
    // The web tools' opt-in opens this PC and private networks by name too.
    const bool opened = setting(Setting::WebFetchAllowPrivate) == "1";
    if (loopbackName) return !opened;
    // A name carrying its address (127.0.0.1.nip.io, app-10-0-0-1.sslip.io):
    // the last four number groups before the ending are the address. It may also
    // be eight hex digits (7f000001.nip.io) or IPv6 with dashes (--1.sslip.io).
    for (const char* ending : {".nip.io", ".sslip.io", ".xip.io", ".traefik.me"}) {
        if (!endsWithText(host, ending)) continue;
        std::string label = host.substr(0, host.size() - std::strlen(ending));
        std::vector<std::string> groups;
        for (size_t at = label.size(); at > 0 && groups.size() < 4;) {
            size_t begin = at;
            while (begin > 0 && std::isdigit(static_cast<unsigned char>(label[begin - 1]))) --begin;
            if (begin == at) break;
            // A group longer than three digits belongs to the name before it.
            if (at - begin > 3) break;
            groups.push_back(label.substr(begin, at - begin));
            if (groups.size() == 4) {
                std::string dotted;
                for (size_t g = groups.size(); g-- > 0;) dotted += (dotted.empty() ? "" : ".") + groups[g];
                return !WebTools::blockedLiteralAddress(dotted).empty();
            }
            if (begin == 0 || (label[begin - 1] != '.' && label[begin - 1] != '-')) break;
            at = begin - 1;
        }
        const std::string packed = label.substr(label.size() - (std::min)(label.size(), size_t{8}));
        const bool apart = label.size() <= 8 || label[label.size() - 9] == '.' || label[label.size() - 9] == '-';
        if (packed.size() == 8 && apart && packed.find_first_not_of("0123456789abcdef") == std::string::npos) {
            return !WebTools::blockedLiteralAddress("0x" + packed).empty();
        }
        std::string v6 = label.substr(label.rfind('.') + 1);
        std::replace(v6.begin(), v6.end(), '-', ':');
        return v6.find(':') != std::string::npos && !WebTools::blockedLiteralAddress(v6).empty();
    }
    if (host == "metadata.google.internal") return true;  // a link-local address, which no setting opens
    return !opened && (endsWithText(host, ".local") || endsWithText(host, ".lan") || endsWithText(host, ".internal") ||
           endsWithText(host, ".home.arpa"));
}

bool privateFetchHost(const std::string& writtenHost) {
    const std::string host = normalizedHost(writtenHost);
    if (host.empty()) return false;
    if (!WebTools::blockedLiteralAddress(host).empty()) return true;
    bool loopbackName = false;
    if (!localTextualName(host, loopbackName)) return false;
    // A loopback name the user allowlisted for the web tools stays allowed,
    // as a loopback literal does; other local names get no such exemption.
    return !(loopbackName && WebTools::loopbackAllowed(host));
}

// The host in an authority (`user:pw@host:port`, `[::1]:8080`): the last `@`
// ends the user part, brackets keep their colons, one trailing `:port` goes.
std::string authorityHost(std::string authority) {
    const size_t at = authority.rfind('@');
    if (at != std::string::npos) authority.erase(0, at + 1);
    if (!authority.empty() && authority[0] == '[') {
        const size_t end = authority.find(']');
        return end == std::string::npos ? authority.substr(1) : authority.substr(1, end - 1);
    }
    const size_t colon = authority.find(':');
    if (colon != std::string::npos) authority.erase(colon);
    return authority;
}

// curl URL globs written out: `{a,b}` alternatives and a `[start-end]` range's
// two ends, at most 32 authorities (the Python guard's limit).
std::vector<std::string> unglobbedAuthority(const std::string& authority) {
    std::vector<std::string> done, todo{authority};
    while (!todo.empty() && done.size() + todo.size() <= 32) {
        std::string text = todo.back();
        todo.pop_back();
        bool expanded = false;
        const size_t open = text.find('{');
        if (open != std::string::npos) {
            const size_t close = text.find('}', open + 1);
            if (close != std::string::npos && text.find('{', open + 1) >= close) {
                const std::string inside = text.substr(open + 1, close - open - 1);
                for (size_t at = 0;;) {
                    const size_t comma = inside.find(',', at);
                    todo.push_back(text.substr(0, open) +
                                   inside.substr(at, comma == std::string::npos ? std::string::npos : comma - at) +
                                   text.substr(close + 1));
                    if (comma == std::string::npos) break;
                    at = comma + 1;
                }
                expanded = true;
            }
        }
        if (!expanded) {
            const size_t openAt = text.find('[');
            const size_t dash = openAt == std::string::npos ? std::string::npos : text.find('-', openAt + 1);
            const size_t closeAt = dash == std::string::npos ? std::string::npos : text.find(']', dash + 1);
            if (closeAt != std::string::npos && text.find(':', openAt + 1) >= closeAt) {
                const std::string first = text.substr(openAt + 1, dash - openAt - 1);
                const std::string last = text.substr(dash + 1, closeAt - dash - 1);
                const auto endpoint = [](const std::string& part) {
                    return !part.empty() && part.find_first_not_of("0123456789") == std::string::npos ||
                           part.size() == 1;
                };
                if (endpoint(first) && endpoint(last)) {
                    todo.push_back(text.substr(0, openAt) + first + text.substr(closeAt + 1));
                    todo.push_back(text.substr(0, openAt) + last + text.substr(closeAt + 1));
                    expanded = true;
                }
            }
        }
        if (!expanded) done.push_back(std::move(text));
    }
    done.insert(done.end(), todo.begin(), todo.end());
    return done;
}

bool bareNumberIsAddress(const std::string& host) {
    // A bare count (`curl 3`) is not an address; `0` and a decimal address
    // (2130706433) are. Hex counts read the same way.
    uint64_t value = 0;
    size_t i = 0;
    unsigned base = 10;
    if (host.size() > 2 && host[0] == '0' && (host[1] == 'x' || host[1] == 'X')) {
        base = 16;
        i = 2;
    }
    if (i >= host.size()) return false;
    for (; i < host.size(); ++i) {
        const char c = host[i];
        unsigned digit = 99;
        if (c >= '0' && c <= '9') digit = static_cast<unsigned>(c - '0');
        else if (base == 16 && c >= 'a' && c <= 'f') digit = static_cast<unsigned>(c - 'a' + 10);
        else if (base == 16 && c >= 'A' && c <= 'F') digit = static_cast<unsigned>(c - 'A' + 10);
        if (digit >= base) return false;
        value = value * base + digit;
        if (value >= (1ull << 24)) return true;
    }
    return value == 0;
}

// The hosts a fetcher connects to for one operand word: a URL's authority, or
// a bare address (`127.0.0.1:8000/x`, `2130706433`). A `file:` URL opens a
// file. Only the authority counts: an address in a path or query is data.
void wordHosts(const std::string& word, bool curlGlobs, std::vector<std::string>& hosts) {
    std::string rest = word;
    bool schemed = false;
    if (const size_t schemeEnd = word.find("://"); schemeEnd != std::string::npos) {
        const std::string scheme = detail::lowerAscii(word.substr(0, schemeEnd));
        if (scheme == "file") return;
        rest = word.substr(schemeEnd + 3);
        schemed = true;
    } else if (word.rfind("//", 0) == 0) {
        rest = word.substr(2);
        schemed = true;
    }
    const std::string authority = rest.substr(0, rest.find_first_of("/?#"));
    const std::vector<std::string> written =
        curlGlobs ? unglobbedAuthority(authority) : std::vector<std::string>{authority};
    for (const std::string& entry : written) {
        const std::string host = authorityHost(entry);
        if (host.empty()) continue;
        const std::string shown = normalizedHost(host);
        const bool addressLike =
            schemed || host.find(':') != std::string::npos || host.find('.') != std::string::npos ||
            entry.find('@') != std::string::npos || shown == "localhost" || endsWithText(shown, ".localhost") ||
            bareNumberIsAddress(host);
        if (addressLike) hosts.push_back(host);
    }
}

std::vector<std::string> splitSubWords(const std::string& word) {
    std::vector<std::string> out;
    for (size_t at = 0; at < word.size();) {
        while (at < word.size() && (word[at] == ' ' || word[at] == '\t')) ++at;
        const size_t end = word.find_first_of(" \t", at);
        if (at < word.size()) out.push_back(word.substr(at, end == std::string::npos ? std::string::npos : end - at));
        at = end == std::string::npos ? word.size() : end + 1;
    }
    return out;
}

// The address part of a curl --resolve/--connect-to value, written alone so
// wordHosts reads it as a bare operand.
std::string embeddedAddressOf(const std::string& optName, const std::string& value) {
    if (optName == "resolve") {
        const size_t first = value.find(':');
        const size_t second = first == std::string::npos ? first : value.find(':', first + 1);
        return second == std::string::npos ? value : value.substr(second + 1);
    }
    if (optName == "connect-to") {
        const size_t first = value.find(':');
        const size_t second = first == std::string::npos ? first : value.find(':', first + 1);
        if (second == std::string::npos) return value;
        std::string rest = value.substr(second + 1);
        if (!rest.empty() && rest.front() == '[') {
            const size_t close = rest.find(']');
            return close == std::string::npos ? rest : rest.substr(0, close + 1);
        }
        return rest.substr(0, rest.find(':'));
    }
    return value;
}

// The first private host the fetcher `program` connects to among `words`
// (its operands, options read as the fetcher reads them), or "".
std::string privateHostAmong(const std::string& program, const std::vector<std::string>& words) {
    // Options whose value is where the fetcher connects.
    static const std::set<std::string> destinations = {
        "x",        "proxy",       "preproxy", "socks5",        "socks5-hostname", "socks4",   "socks4a",
        "url",      "doh-url",     "resolve",  "connect-to",    "dns-servers",     "uri",      "base"};
    // Long options that take a value the fetcher does not connect to: an
    // output file, data, a header, a timeout. Short spellings for curl,
    // wget and fetch are case-sensitive and read before this set applies.
    static const std::set<std::string> takesValue = {
        "o",       "output",       "output-document", "out",     "outfile",     "d",        "data",
        "data-raw", "data-binary", "data-urlencode", "data-ascii", "json",       "h",        "header",
        "headers", "a",            "user-agent",      "e",        "referer",     "u",        "user",
        "f",       "form",         "b",               "cookie",   "c",            "cookie-jar", "m",
        "max-time", "connect-timeout", "retry",      "retry-delay", "retry-max-time", "t",    "upload-file",
        "k",       "config",       "x-command",      "request",  "method",      "body",     "contenttype",
        "content-type", "interface", "local-port",   "max-filesize", "limit-rate", "speed-limit", "speed-time",
        "tries",   "timeout",      "timeoutsec",     "wait",     "level",       "quota",    "proxy-user",
        "noproxy", "no-proxy",     "write-out",      "output-dir", "directory-prefix", "post-data", "post-file",
        "infile",  "p",            "w",              "curves",   "cert",        "key",      "cacert",   "capath",
        "ciphers", "engine",       "resolve-interface", "connect-to-host"};
    const bool curlGlobs = program == "curl";
    const auto checkWord = [&](const std::string& value, bool embedded) -> std::string {
        std::vector<std::string> hosts;
        wordHosts(value, curlGlobs, hosts);
        (void)embedded;  // an embedded address is read as a bare operand word
        for (const std::string& host : hosts) {
            if (privateFetchHost(host)) return host;
        }
        return "";
    };
    bool afterDashDash = false;
    for (size_t i = 0; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (!afterDashDash && w == "--") {
            afterDashDash = true;
            continue;
        }
        if (!afterDashDash && w.size() > 1 && w[0] == '-') {
            std::string opt = w;
            std::string attached;
            bool hasAttached = false;
            if (const size_t eq = w.find('='); eq != std::string::npos) {
                opt = w.substr(0, eq);
                attached = w.substr(eq + 1);
                hasAttached = true;
            } else if (const size_t colon = w.find(':'); colon > 1 && w[1] != '-') {
                // PowerShell spells a value `-Uri:http://...`.
                const std::string name = detail::lowerAscii(w.substr(1, colon - 1));
                if (destinations.count(name) != 0) {
                    opt = w.substr(0, colon);
                    attached = w.substr(colon + 1);
                    hasAttached = true;
                }
            }
            std::string optName = detail::lowerAscii(opt);
            while (!optName.empty() && optName.front() == '-') optName.erase(optName.begin());
            if (!hasAttached && opt.size() > 1 && opt[1] != '-' &&
                (program == "curl" || program == "wget" || program == "wget2" || program == "fetch")) {
                // Short options are case-sensitive here: curl's `-O` (remote
                // name) takes no value where `-o` (output file) does, and a
                // cluster's last letter decides the next word (`-sf URL`).
                const auto shortTakesValue = [&program](char c) {
                    switch (c) {
                        case 'o': case 'd': case 'H': case 'A': case 'e': case 'u': case 'F': case 'b':
                        case 'c': case 'm': case 'T': case 'K': case 'X': case 'P': case 'E': case 'U':
                        case 'w': case 'D': case 'r': case 'C': case 't': case 'y': case 'z': case 'Y':
                            return true;
                        case 'O':
                            return program == "wget" || program == "wget2";
                        default:
                            return false;
                    }
                };
                const std::string shorts = opt.substr(1);
                if (shorts.size() == 1) {
                    if (shorts[0] == 'x' && i + 1 < words.size()) {
                        const std::string host = checkWord(words[++i], true);
                        if (!host.empty()) return host;
                    } else if (shortTakesValue(shorts[0]) && i + 1 < words.size()) {
                        ++i;
                    }
                    continue;
                }
                if (shorts[0] == 'x') {
                    const std::string host = checkWord(shorts.substr(1), true);
                    if (!host.empty()) return host;
                    continue;
                }
                if (shortTakesValue(shorts[0])) continue;  // attached value, not a destination
                if (shorts.back() == 'x' && i + 1 < words.size()) {
                    const std::string host = checkWord(words[++i], true);
                    if (!host.empty()) return host;
                } else if (shortTakesValue(shorts.back()) && i + 1 < words.size()) {
                    ++i;
                }
                continue;
            }
            if (!hasAttached && optName.size() > 1 && opt.size() > 1 && opt[1] != '-') {
                // A cluster (`-sLo out`) or an attached short value (`-oout`,
                // `-x10.0.0.5:3128`): the second letter decides when a value
                // follows it in the same word, else the last letter does.
                const std::string second(1, optName[0]);
                if (destinations.count(second) != 0 || takesValue.count(second) != 0) {
                    if (optName.size() > 1) {
                        optName = second;
                        attached = w.substr(2);
                        hasAttached = true;
                    }
                } else {
                    const std::string last(1, optName.back());
                    if (destinations.count(last) != 0) {
                        optName = last;
                    } else if (takesValue.count(last) != 0) {
                        if (i + 1 < words.size()) ++i;
                        continue;
                    }
                }
            }
            if (opt.rfind("--", 0) == 0 && destinations.count(optName) == 0 && takesValue.count(optName) == 0) {
                for (const std::string& option : destinations) {
                    if (option.size() > 1 && detail::mayBeLongOption(opt, "--" + option)) {
                        optName = option;
                        break;
                    }
                }
            }
            if (destinations.count(optName) != 0) {
                std::string value;
                if (hasAttached) {
                    value = attached;
                } else if (i + 1 < words.size()) {
                    value = words[++i];
                } else {
                    continue;
                }
                if (optName == "dns-servers") {
                    for (size_t at = 0;;) {
                        const size_t comma = value.find(',', at);
                        const std::string host =
                            checkWord(value.substr(at, comma == std::string::npos ? std::string::npos : comma - at),
                                      true);
                        if (!host.empty()) return host;
                        if (comma == std::string::npos) break;
                        at = comma + 1;
                    }
                    continue;
                }
                const std::string host = checkWord(embeddedAddressOf(optName, value), true);
                if (!host.empty()) return host;
                continue;
            }
            if (hasAttached) continue;
            if (takesValue.count(optName) != 0 && i + 1 < words.size()) ++i;
            continue;
        }
        const std::string host = checkWord(w, false);
        if (!host.empty()) return host;
    }
    return "";
}
}  // namespace

std::string shellPrivateFetchNote(const std::string& command) {
    // The web tools refuse these targets, so the shell asks the user before reaching them.
    for (const auto& segment : fetchWords(command)) {
        for (size_t i = 0; i < segment.size(); ++i) {
            const std::vector<std::string> subs = splitSubWords(segment[i]);
            if (subs.empty()) continue;
            size_t at = subs.size();
            for (size_t s = 0; s < subs.size(); ++s) {
                if (isFetcherProgram(programName(subs[s]))) {
                    at = s;
                    break;
                }
            }
            if (at == subs.size()) continue;
            const std::string program = programName(subs[at]);
            std::vector<std::string> operands(subs.begin() + static_cast<long>(at) + 1, subs.end());
            operands.insert(operands.end(), segment.begin() + static_cast<long>(i) + 1, segment.end());
            const std::string host = privateHostAmong(program, operands);
            if (host.empty()) break;
            return "This command reaches " + host +
                   ", a local or private address GAIA's web tools don't fetch. Allow it only if you meant it "
                   "to reach a service on this PC or your network.";
        }
    }
    return "";
}

std::string shellGaiaPortRefusal(const std::string& command) {
    std::set<int> ports;
    const std::string host = paths::daemonHost();
    if (!host.empty()) {
        std::ifstream in(std::filesystem::u8path(host) / "instance.json", std::ios::binary);
        if (in) {
            const json instance = parseBoundedJsonOrDiscarded(in);
            if (instance.is_object() && instance.contains("port") && instance["port"].is_number_integer()) {
                ports.insert(instance["port"].get<int>());
            }
        }
    }
    constexpr int kAgentUiPort = 4200;  // AGENT_UI_PORT in src/gaia/ports.py
    if (paths::envValue("GAIA_DAEMON_SUPERVISED") == "1") ports.insert(kAgentUiPort);

    // An interpreter's inline code can fetch as well as curl can.
    static const std::set<std::string> interpreters = {"python", "python3", "py",   "node", "deno",       "bun",  "ruby",
                                                       "perl",   "php",     "bash", "sh",   "powershell", "pwsh", "cmd"};
    bool fetches = false;
    for (const auto& segment : fetchWords(command)) {
        for (const auto& word : segment) {
            for (const auto& sub : splitSubWords(word)) {
                const std::string program = programName(sub);
                fetches = fetches || isFetcherProgram(program) || interpreters.count(program) != 0;
            }
        }
    }
    if (!fetches) return "";
    // Any spelling of this PC, web-tool allowlist or not: that list never covers GAIA itself.
    const std::string lowered = detail::lowerAscii(command);
    static const std::vector<std::string> thisPc = {"localhost", "127.", "0.0.0.0", "::", "0x7f", "2130706433", "017700000001"};
    const bool local = std::any_of(thisPc.begin(), thisPc.end(),
                             [&](const std::string& name) { return lowered.find(name) != std::string::npos; });
    for (const int port : ports) {
        const std::string digits = std::to_string(port);
        for (size_t at = command.find(digits); at != std::string::npos; at = command.find(digits, at + 1)) {
            const size_t end = at + digits.size();
            const auto wordy = [&](size_t i) { return std::isalnum(static_cast<unsigned char>(command[i])) != 0; };
            if ((at > 0 && wordy(at - 1)) || (end < command.size() && wordy(end))) continue;
            bool here = local;
            if (!here && at > 0 && command[at - 1] == ':') {
                size_t start = at - 1;
                while (start > 0 && std::strchr(" \t\"'/@=,(", command[start - 1]) == nullptr) --start;
                here = privateFetchHost(command.substr(start, at - 1 - start));
            }
            if (!here) continue;
            return "Not run: this command calls GAIA's own service on this PC (port " + digits +
                   "), which acts for the user's app. No approval allows it. Tell the user what you wanted to change, "
                   "and they can do it in the app.";
        }
    }
    return "";
}

}  // namespace gaia
