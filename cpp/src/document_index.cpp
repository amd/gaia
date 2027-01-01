// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/document_index.h"

#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <optional>
#include <random>
#include <regex>
#include <set>
#include <sstream>
#include <string_view>
#include <utility>

#include "gaia/file_changes.h"
#include "gaia/ignore.h"
#include "gaia/process.h"
#include "gaia/secrets.h"
#include "gaia/visible_text.h"
#include "gaia/web_tools.h"
#include "html_text.h"
#include "utf8_encode.h"
#include "path_utils.h"
#include "pdf_text.h"
#include "search_fold.h"
#include "text_util.h"
#include "shell_quote.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

constexpr double kRrfK = 60.0;
constexpr double kBm25K1 = 1.2;
constexpr double kBm25B = 0.75;
constexpr size_t kMaxExtractBytes = 64u * 1024u * 1024u;

std::string lowerExt(const std::string& path) { return detail::lowerAscii(fs::u8path(path).extension().u8string()); }

#ifdef _WIN32
constexpr bool kShellExpandsPercent = true;
#else
constexpr bool kShellExpandsPercent = false;
#endif

// cmd /c expands %NAME% even inside quotes, and a Windows file name may hold a %.
// Such a file is read through a temporary copy whose name has none.
class ShellSafePath {
public:
    explicit ShellSafePath(const std::string& path) : path_(path) {
        if (!kShellExpandsPercent || path.find('%') == std::string::npos) return;
        std::error_code ec;
        const fs::path dir = fs::temp_directory_path(ec);
        if (ec || dir.u8string().find('%') != std::string::npos) {
            throw std::runtime_error("Can't read " + path +
                                     ": its name contains %, and there is no temporary folder without one "
                                     "to copy it to. Rename the file without % and try again.");
        }
        std::mt19937_64 rng(std::random_device{}());
        copy_ = dir / ("gaia-doc-" + std::to_string(rng()) + lowerExt(path));
        fs::copy_file(fs::u8path(path), copy_, fs::copy_options::overwrite_existing, ec);
        if (ec) {
            copy_.clear();
            throw std::runtime_error("Can't read " + path + ": its name contains %, and copying it to " +
                                     dir.u8string() + " failed (" + ec.message() +
                                     "). Rename the file without % and try again.");
        }
        path_ = copy_.u8string();
    }
    ~ShellSafePath() {
        if (copy_.empty()) return;
        std::error_code ec;
        fs::remove(copy_, ec);
    }
    ShellSafePath(const ShellSafePath&) = delete;
    ShellSafePath& operator=(const ShellSafePath&) = delete;
    const std::string& str() const { return path_; }

private:
    std::string path_;
    fs::path copy_;
};

#ifdef __APPLE__
constexpr const char* kPdfKitScript = R"JS(ObjC.import('PDFKit');
function run(argv) {
  var doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
  if (doc.isNil()) throw new Error('not a readable PDF');
  if (doc.isLocked) throw new Error('the PDF is password-protected');
  var out = $.NSFileHandle.fileHandleWithStandardOutput;
  for (var i = 0; i < doc.pageCount; i++) {
    var s = doc.pageAtIndex(i).string;
    out.writeData($((s.isNil() ? '' : s.js) + '\f').dataUsingEncoding($.NSUTF8StringEncoding));
  }
})JS";
#endif

void appendUtf8(std::string& out, unsigned cp) {
    if (cp == 0 || cp > 0x10FFFFu || (cp >= 0xD800u && cp <= 0xDFFFu)) return;
    if (cp < 0x80u) {
        out.push_back(static_cast<char>(cp));
    } else if (cp < 0x800u) {
        out.push_back(static_cast<char>(0xC0u | (cp >> 6)));
        out.push_back(static_cast<char>(0x80u | (cp & 0x3Fu)));
    } else if (cp < 0x10000u) {
        out.push_back(static_cast<char>(0xE0u | (cp >> 12)));
        out.push_back(static_cast<char>(0x80u | ((cp >> 6) & 0x3Fu)));
        out.push_back(static_cast<char>(0x80u | (cp & 0x3Fu)));
    } else {
        out.push_back(static_cast<char>(0xF0u | (cp >> 18)));
        out.push_back(static_cast<char>(0x80u | ((cp >> 12) & 0x3Fu)));
        out.push_back(static_cast<char>(0x80u | ((cp >> 6) & 0x3Fu)));
        out.push_back(static_cast<char>(0x80u | (cp & 0x3Fu)));
    }
}

std::string decodeXmlEntities(std::string_view s) {
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size();) {
        if (s[i] != '&') {
            out.push_back(s[i++]);
            continue;
        }
        const size_t limit = std::min(s.size(), i + 16);
        const size_t semi = s.substr(0, limit).find(';', i + 1);
        if (semi == std::string_view::npos || semi >= limit) {
            out.push_back(s[i++]);
            continue;
        }
        const std::string_view ent = s.substr(i + 1, semi - i - 1);
        if (ent == "lt") {
            out.push_back('<');
        } else if (ent == "gt") {
            out.push_back('>');
        } else if (ent == "quot") {
            out.push_back('"');
        } else if (ent == "apos") {
            out.push_back('\'');
        } else if (ent == "amp") {
            out.push_back('&');
        } else if (ent.size() >= 2 && ent[0] == '#') {
            unsigned cp = 0;
            bool ok = false;
            if (ent.size() >= 3 && (ent[1] == 'x' || ent[1] == 'X')) {
                ok = true;
                for (size_t k = 2; k < ent.size(); ++k) {
                    const char ch = ent[k];
                    unsigned d = 0;
                    if (ch >= '0' && ch <= '9') d = static_cast<unsigned>(ch - '0');
                    else if (ch >= 'a' && ch <= 'f') d = static_cast<unsigned>(10 + ch - 'a');
                    else if (ch >= 'A' && ch <= 'F') d = static_cast<unsigned>(10 + ch - 'A');
                    else { ok = false; break; }
                    if (cp > 0x10FFFFu) { ok = false; break; }
                    cp = (cp << 4) | d;
                }
            } else {
                ok = true;
                for (size_t k = 1; k < ent.size(); ++k) {
                    const char ch = ent[k];
                    if (ch < '0' || ch > '9') { ok = false; break; }
                    if (cp > 0x10FFFFu) { ok = false; break; }
                    cp = cp * 10u + static_cast<unsigned>(ch - '0');
                }
            }
            if (ok && cp > 0 && cp <= 0x10FFFFu && !(cp >= 0xD800u && cp <= 0xDFFFu)) {
                appendUtf8(out, cp);
            } else {
                out.push_back(s[i++]);
                continue;
            }
        } else {
            out.push_back(s[i++]);
            continue;
        }
        i = semi + 1;
    }
    return out;
}

constexpr size_t kMaxZipEntries = 4096;
// Part reads per file: every part of a full-size archive twice at most, so a workbook naming one
// sheet a million times is refused rather than read a million times.
constexpr size_t kMaxZipReads = 2 * kMaxZipEntries;
constexpr size_t kMaxZipCentralDirectoryBytes = 16u * 1024u * 1024u;
constexpr size_t kMaxSpreadsheetColumns = 256;
// Parsed cells and shared strings, counted with their per-string overhead.
constexpr size_t kMaxOfficeParsedBytes = 4 * kMaxExtractBytes;

void checkOfficeZipHeader(const std::string& path, const std::string& format, const std::string& ext) {
    std::ifstream in(fs::u8path(path), std::ios::binary);
    char hdr[8] = {};
    in.read(hdr, sizeof(hdr));
    const std::streamsize n = in.gcount();
    static constexpr unsigned char kOle2[8] = {0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1};
    const std::string name = fs::u8path(path).filename().u8string();
    if (n == 8 && std::memcmp(hdr, kOle2, 8) == 0) {
        throw std::runtime_error("Can't read " + format + " file " + name +
                                 ": it is password-protected or in legacy binary format. Save an unprotected copy as " +
                                 ext + " and try again.");
    }
    const bool zipMagic = n >= 4 && hdr[0] == 'P' && hdr[1] == 'K' &&
                          ((hdr[2] == 0x03 && hdr[3] == 0x04) || (hdr[2] == 0x05 && hdr[3] == 0x06));
    if (!zipMagic) {
        throw std::runtime_error("Can't read " + format + " file " + name + ": it is not a valid " + ext + " file.");
    }
}

// Office files never declare a DTD, so a part that does is refused rather than parsed:
// no entity in it is ever expanded and no external one fetched.
bool declaresDtd(std::string_view xml, bool html = false) {
    static constexpr std::string_view kMarks[] = {"<!DOCTYPE", "<!ENTITY"};
    for (std::string_view mark : kMarks) {
        for (size_t at = xml.find("<!"); at != std::string_view::npos; at = xml.find("<!", at + 2)) {
            if (xml.size() - at < mark.size()) break;
            bool same = true;
            for (size_t k = 2; k < mark.size() && same; ++k) {
                same = std::toupper(static_cast<unsigned char>(xml[at + k])) == mark[k];
            }
            if (!same) continue;
            // A chapter often begins with an HTML doctype. The text reader
            // never resolves it. Still reject every entity and internal subset.
            if (html && mark == "<!DOCTYPE") {
                const auto declaration = xml.substr(at + mark.size(), 1024);
                const auto end = declaration.find_first_of("[>");
                if (end != std::string_view::npos && declaration[end] == '>') {
                    const auto name = detail::lowerAscii(detail::trim(std::string(declaration.substr(0, end))));
                    if (name == "html" || name.rfind("html ", 0) == 0) continue;
                }
            }
            return true;
        }
    }
    return false;
}

std::uint16_t le16(const unsigned char* p) { return static_cast<std::uint16_t>(p[0] | (p[1] << 8)); }
std::uint32_t le32(const unsigned char* p) {
    return static_cast<std::uint32_t>(p[0]) | (static_cast<std::uint32_t>(p[1]) << 8) |
           (static_cast<std::uint32_t>(p[2]) << 16) | (static_cast<std::uint32_t>(p[3]) << 24);
}

std::uint32_t zipCrc32(const std::string& data) {
    static const auto kTable = [] {
        std::array<std::uint32_t, 256> t{};
        for (std::uint32_t i = 0; i < 256; ++i) {
            std::uint32_t c = i;
            for (int k = 0; k < 8; ++k) c = (c & 1u) ? (c >> 1) ^ 0xEDB88320u : (c >> 1);
            t[i] = c;
        }
        return t;
    }();
    std::uint32_t crc = 0xFFFFFFFFu;
    for (unsigned char b : data) crc = kTable[(crc ^ b) & 0xFFu] ^ (crc >> 8);
    return ~crc;
}

// Text the reader may produce or hold for one file; past either limit the file is refused.
class OfficeBudget {
public:
    OfficeBudget(std::string format, std::string name) : format_(std::move(format)), name_(std::move(name)) {}
    void parsed(size_t n) { take(parsedLeft_, n); }
    void text(size_t n) { take(textLeft_, n); }

private:
    void take(size_t& left, size_t n) {
        if (n > left) {
            throw std::runtime_error("Can't read " + format_ + " file " + name_ + ": it holds more than " +
                                     std::to_string(kMaxExtractBytes >> 20) +
                                     " MB of text; split it before indexing.");
        }
        left -= n;
    }
    std::string format_;
    std::string name_;
    size_t parsedLeft_ = kMaxOfficeParsedBytes;
    size_t textLeft_ = kMaxExtractBytes;
};

// An Office file's zip, read here rather than by an unzip program: a part is one seek and an
// inflate, so a 300-slide deck costs no processes, and every size and checksum the archive
// declares is checked against what its parts hold.
class ZipArchive {
public:
    ZipArchive(const std::string& path, std::string format, std::string ext)
        : name_(fs::u8path(path).filename().u8string()),
          format_(std::move(format)),
          ext_(std::move(ext)),
          in_(fs::u8path(path), std::ios::binary) {
        checkOfficeZipHeader(path, format_, ext_);
        if (!in_) fail("it can't be opened.");
        readCentralDirectory(path);
    }

    const std::vector<std::string>& entries() const { return entries_; }

    std::string resolve(const std::string& target) const {
        if (parts_.count(target)) return target;
        auto it = entryLookup_.find(detail::lowerAscii(target));
        return it == entryLookup_.end() ? "" : it->second;
    }

    bool contains(const std::string& entry) const { return parts_.count(entry) != 0; }

    std::string readEntry(const std::string& entry, size_t limit = kMaxExtractBytes, bool html = false) {
        const auto found = parts_.find(entry);
        if (found == parts_.end()) fail("invalid archive entry path.");
        const Part& part = found->second;
        if (limit < kMaxExtractBytes && part.size > limit) {
            fail("decompressed content exceeds the remaining indexing limit of " + std::to_string(limit) + " bytes.");
        }
        if (part.encrypted) fail("it is password-protected. Save an unprotected copy as " + ext_ + " and try again.");
        if (++reads_ > kMaxZipReads) fail("it names more parts than an Office file holds.");
        if (totalExtracted_ >= kMaxExtractBytes || part.size >= kMaxExtractBytes - totalExtracted_) {
            fail("decompressed content exceeds " + std::to_string(kMaxExtractBytes >> 20) + " MB.");
        }
        // Optional parts can fail without stopping the reader, so charge each attempt.
        totalExtracted_ += part.size;
        // Stored or deflated only, and deflate never grows data by more than a few bytes per block.
        const bool stored = part.method == 0;
        if ((!stored && part.method != 8) || (stored && part.packed != part.size) ||
            part.packed > part.size + part.size / 8 + 1024) {
            fail("it is not a valid " + ext_ + " file.");
        }
        unsigned char local[30];
        in_.clear();
        in_.seekg(static_cast<std::streamoff>(part.offset));
        in_.read(reinterpret_cast<char*>(local), sizeof(local));
        if (in_.gcount() != static_cast<std::streamsize>(sizeof(local)) || le32(local) != 0x04034B50u) {
            fail("it is not a valid " + ext_ + " file.");
        }
        const std::uint64_t dataAt = part.offset + 30 + le16(local + 26) + le16(local + 28);
        if (dataAt + part.packed > cdOffset_) fail("it is not a valid " + ext_ + " file.");
        std::string packed(static_cast<size_t>(part.packed), '\0');
        in_.seekg(static_cast<std::streamoff>(dataAt));
        in_.read(packed.data(), static_cast<std::streamsize>(packed.size()));
        if (in_.gcount() != static_cast<std::streamsize>(packed.size())) fail("it is not a valid " + ext_ + " file.");
        std::string data;
        if (stored) {
            data = std::move(packed);
        } else {
            try {
                data = detail::inflateRaw(packed, static_cast<size_t>(part.size));
            } catch (const std::runtime_error&) {
                // Corrupt deflate data, or more of it than the archive declares.
                fail("it is not a valid " + ext_ + " file.");
            }
        }
        if (data.size() != part.size || zipCrc32(data) != part.crc) fail("it is not a valid " + ext_ + " file.");
        if (declaresDtd(data, html) || (ext_ == ".epub" && data.find('\0') != std::string::npos))
            fail("it is not a valid " + ext_ + " file.");
        return data;
    }

private:
    struct Part {
        std::uint64_t size = 0;
        std::uint64_t packed = 0;
        std::uint64_t offset = 0;
        std::uint32_t crc = 0;
        std::uint16_t method = 0;
        bool encrypted = false;
    };

    [[noreturn]] void fail(const std::string& why) const {
        throw std::runtime_error("Can't read " + format_ + " file " + name_ + ": " + why);
    }

    // The entry list comes from the archive's central directory, bounds-checked here.
    void readCentralDirectory(const std::string& path) {
        std::error_code ec;
        const std::uintmax_t fileSize = fs::file_size(fs::u8path(path), ec);
        if (ec || fileSize < 22) fail("it is not a valid " + ext_ + " file.");
        const std::uintmax_t tailSize = std::min<std::uintmax_t>(fileSize, 22 + 0xFFFF);
        std::vector<unsigned char> tail(static_cast<size_t>(tailSize));
        in_.seekg(static_cast<std::streamoff>(fileSize - tailSize));
        in_.read(reinterpret_cast<char*>(tail.data()), static_cast<std::streamsize>(tail.size()));
        if (in_.gcount() != static_cast<std::streamsize>(tail.size())) fail("it is not a valid " + ext_ + " file.");
        size_t eocd = std::string::npos;
        for (size_t i = tail.size() - 22 + 1; i-- > 0;) {
            if (le32(&tail[i]) == 0x06054B50u && i + 22 + le16(&tail[i + 20]) == tail.size()) {
                eocd = i;
                break;
            }
        }
        if (eocd == std::string::npos) fail("it is not a valid " + ext_ + " file.");
        const unsigned char* e = &tail[eocd];
        const std::uint16_t disk = le16(e + 4), cdDisk = le16(e + 6);
        const std::uint16_t onDisk = le16(e + 8), total = le16(e + 10);
        const std::uint32_t cdSize = le32(e + 12), cdOffset = le32(e + 16);
        if (total == 0xFFFFu || cdSize == 0xFFFFFFFFu || cdOffset == 0xFFFFFFFFu) {
            fail("archive is too large or has too many entries.");
        }
        if (total > kMaxZipEntries) {
            fail("archive has too many entries (limit " + std::to_string(kMaxZipEntries) + ").");
        }
        const std::uintmax_t eocdPos = fileSize - tailSize + eocd;
        if (disk != 0 || cdDisk != 0 || onDisk != total || cdSize > kMaxZipCentralDirectoryBytes ||
            std::uintmax_t{cdOffset} + cdSize > eocdPos) {
            fail("it is not a valid " + ext_ + " file.");
        }
        cdOffset_ = cdOffset;
        std::vector<unsigned char> cd(cdSize);
        in_.clear();
        in_.seekg(static_cast<std::streamoff>(cdOffset));
        in_.read(reinterpret_cast<char*>(cd.data()), static_cast<std::streamsize>(cd.size()));
        if (in_.gcount() != static_cast<std::streamsize>(cd.size())) fail("it is not a valid " + ext_ + " file.");
        size_t p = 0;
        for (std::uint16_t n = 0; n < total; ++n) {
            if (cd.size() - p < 46 || le32(&cd[p]) != 0x02014B50u) fail("it is not a valid " + ext_ + " file.");
            Part part;
            const std::uint16_t flags = le16(&cd[p + 8]);
            part.encrypted = (flags & 1u) != 0;
            part.method = le16(&cd[p + 10]);
            part.crc = le32(&cd[p + 16]);
            const std::uint32_t packed = le32(&cd[p + 20]);
            const std::uint32_t size = le32(&cd[p + 24]);
            const std::uint32_t offset = le32(&cd[p + 42]);
            const size_t nameLen = le16(&cd[p + 28]);
            const size_t extra = static_cast<size_t>(le16(&cd[p + 30])) + le16(&cd[p + 32]);
            if (cd.size() - p - 46 < nameLen + extra) fail("it is not a valid " + ext_ + " file.");
            std::string name(reinterpret_cast<const char*>(&cd[p + 46]), nameLen);
            p += 46 + nameLen + extra;
            if (size == 0xFFFFFFFFu || packed == 0xFFFFFFFFu || offset == 0xFFFFFFFFu) {
                fail("archive is too large or has too many entries.");
            }
            if (name.empty() || name.find('\0') != std::string::npos || offset >= cdOffset) {
                fail("it is not a valid " + ext_ + " file.");
            }
            if (name.back() == '/') continue;
            part.size = size;
            part.packed = packed;
            part.offset = offset;
            // One name, one part: a second copy could hold different text.
            if (!parts_.emplace(name, part).second) fail("it is not a valid " + ext_ + " file.");
            entries_.push_back(name);
            entryLookup_.emplace(detail::lowerAscii(name), name);
        }
    }

    std::string name_;
    std::string format_;
    std::string ext_;
    std::ifstream in_;
    std::uint64_t cdOffset_ = 0;
    std::vector<std::string> entries_;
    std::map<std::string, Part> parts_;
    std::map<std::string, std::string> entryLookup_;
    size_t totalExtracted_ = 0;
    size_t reads_ = 0;
};

std::string_view xmlLocalName(std::string_view name) {
    const size_t colon = name.find(':');
    return colon == std::string_view::npos ? name : name.substr(colon + 1);
}

bool isXmlSpace(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

bool isXmlNameChar(char c) {
    const unsigned char u = static_cast<unsigned char>(c);
    return std::isalnum(u) || c == '_' || c == '-' || c == ':' || c == '.';
}

struct XmlTag {
    bool closing = false;
    bool selfClosing = false;
    std::string_view fullName;
    std::string_view local;
    std::string_view attrs;
    size_t start = 0;
    size_t end = 0;  // index after '>'
};

// For a text reader, collect only the text between elements, omitting
// comments, declarations and processing instructions.
bool nextXmlTag(std::string_view xml, size_t pos, XmlTag& out, std::string* text = nullptr) {
    while (pos < xml.size()) {
        const size_t lt = xml.find('<', pos);
        if (text) {
            const auto body = xml.substr(pos, lt - pos);
            if (text->size() > kMaxExtractBytes || body.size() > kMaxExtractBytes - text->size())
                throw std::runtime_error("XML text exceeds the extraction limit");
            text->append(body);
        }
        if (lt == std::string_view::npos) return false;
        if (lt + 1 >= xml.size()) return false;
        if (xml.compare(lt, 4, "<!--") == 0) {
            const size_t end = xml.find("-->", lt + 4);
            if (end == std::string_view::npos) return false;
            pos = end + 3;
            continue;
        }
        if (xml.compare(lt, 9, "<![CDATA[") == 0) {
            const size_t end = xml.find("]]>", lt + 9);
            if (end == std::string_view::npos) return false;
            if (text) {
                // Keep CDATA literal when the text is passed to the HTML reader.
                for (const char c : xml.substr(lt + 9, end - lt - 9)) {
                    if (text->size() > kMaxExtractBytes - 5)
                        throw std::runtime_error("XML text exceeds the extraction limit");
                    if (c == '<') *text += "&lt;";
                    else if (c == '&') *text += "&amp;";
                    else *text += c;
                }
            }
            pos = end + 3;
            continue;
        }
        if (xml[lt + 1] == '?' || xml[lt + 1] == '!') {
            const size_t gt = xml.find('>', lt + 2);
            if (gt == std::string_view::npos) return false;
            pos = gt + 1;
            continue;
        }
        size_t gt = lt + 1;
        char quote = 0;
        while (gt < xml.size()) {
            const char c = xml[gt];
            if (quote != 0) {
                if (c == quote) quote = 0;
            } else if (c == '"' || c == '\'') {
                quote = c;
            } else if (c == '>') {
                break;
            }
            ++gt;
        }
        if (gt >= xml.size()) return false;
        size_t p = lt + 1;
        const bool closing = xml[p] == '/';
        if (closing) ++p;
        while (p < gt && isXmlSpace(xml[p])) ++p;
        const size_t nameStart = p;
        while (p < gt && isXmlNameChar(xml[p])) ++p;
        const std::string_view fullName = xml.substr(nameStart, p - nameStart);
        size_t attrEnd = gt;
        while (attrEnd > p && isXmlSpace(xml[attrEnd - 1])) --attrEnd;
        const bool selfClosing = !closing && attrEnd > p && xml[attrEnd - 1] == '/';
        if (selfClosing) --attrEnd;

        out.closing = closing;
        out.selfClosing = selfClosing;
        out.fullName = fullName;
        out.local = xmlLocalName(fullName);
        out.attrs = xml.substr(p, attrEnd - p);
        out.start = lt;
        out.end = gt + 1;
        return true;
    }
    return false;
}

bool nextXmlAttribute(std::string_view attrs, size_t& i, std::string_view& name, std::string_view& value) {
    while (i < attrs.size()) {
        while (i < attrs.size() && isXmlSpace(attrs[i])) ++i;
        const size_t nameStart = i;
        while (i < attrs.size() && isXmlNameChar(attrs[i])) ++i;
        name = attrs.substr(nameStart, i - nameStart);
        while (i < attrs.size() && isXmlSpace(attrs[i])) ++i;
        if (i >= attrs.size() || attrs[i] != '=') {
            if (i == nameStart) ++i;
            continue;
        }
        ++i;
        while (i < attrs.size() && isXmlSpace(attrs[i])) ++i;
        if (i >= attrs.size() || (attrs[i] != '"' && attrs[i] != '\'')) continue;
        const char q = attrs[i++];
        const size_t valStart = i;
        const size_t valEnd = attrs.find(q, valStart);
        if (valEnd == std::string_view::npos) break;
        i = valEnd + 1;
        value = attrs.substr(valStart, valEnd - valStart);
        return true;
    }
    return false;
}

std::string extractXmlAttr(std::string_view attrs, std::string_view attrName) {
    size_t pos = 0;
    std::string_view name, value;
    while (nextXmlAttribute(attrs, pos, name, value)) {
        if (name == attrName) return decodeXmlEntities(value);
    }
    return "";
}

// Finds the closing tag matching an already-opened element with local name `localName`.
// Returns the byte offset of the matching closing tag's `<`, and sets `afterClose` past `>`.
size_t findMatchingClose(std::string_view xml, size_t bodyStart, std::string_view localName, size_t& afterClose) {
    int depth = 1;
    size_t pos = bodyStart;
    XmlTag tag;
    while (nextXmlTag(xml, pos, tag)) {
        pos = tag.end;
        if (tag.local != localName) continue;
        if (tag.closing) {
            if (--depth == 0) {
                afterClose = tag.end;
                return tag.start;
            }
        } else if (!tag.selfClosing) {
            ++depth;
        }
    }
    afterClose = xml.size();
    return std::string_view::npos;
}

std::string normalizeZipTarget(const std::string& baseDir, std::string target, bool rejectEscape = false) {
    for (char& c : target) {
        if (c == '\\') c = '/';
    }
    std::string combined;
    if (!target.empty() && target[0] == '/') {
        combined = target.substr(1);
    } else {
        combined = baseDir + target;
    }
    std::vector<std::string> segs;
    size_t i = 0;
    while (i <= combined.size()) {
        size_t slash = combined.find('/', i);
        std::string part = combined.substr(i, slash == std::string::npos ? std::string::npos : slash - i);
        if (part == "..") {
            if (segs.empty() && rejectEscape) throw std::runtime_error("Member path leaves the archive.");
            if (!segs.empty()) segs.pop_back();
        } else if (!part.empty() && part != ".") {
            segs.push_back(std::move(part));
        }
        if (slash == std::string::npos) break;
        i = slash + 1;
    }
    std::string out;
    for (size_t k = 0; k < segs.size(); ++k) {
        if (k > 0) out += '/';
        out += segs[k];
    }
    return out;
}

struct OoxmlRel {
    std::string id;
    std::string type;
    std::string target;
};

std::vector<OoxmlRel> parseRelationships(std::string_view xml, const std::string& baseDir) {
    std::vector<OoxmlRel> rels;
    XmlTag tag;
    size_t pos = 0;
    while (nextXmlTag(xml, pos, tag)) {
        pos = tag.end;
        if (tag.closing || tag.local != "Relationship") continue;
        if (detail::lowerAscii(extractXmlAttr(tag.attrs, "TargetMode")) == "external") continue;
        OoxmlRel r;
        r.id = extractXmlAttr(tag.attrs, "Id");
        r.type = extractXmlAttr(tag.attrs, "Type");
        const std::string rawTarget = extractXmlAttr(tag.attrs, "Target");
        if (!rawTarget.empty()) r.target = normalizeZipTarget(baseDir, rawTarget);
        if (!r.id.empty() && !r.target.empty()) rels.push_back(std::move(r));
    }
    return rels;
}

bool parseUnsignedDecimal(std::string_view digits, size_t maxVal, size_t& out) {
    if (digits.empty()) return false;
    size_t val = 0;
    for (char c : digits) {
        if (c < '0' || c > '9') return false;
        const size_t d = static_cast<size_t>(c - '0');
        if (val > (maxVal - d) / 10) return false;
        val = val * 10 + d;
    }
    out = val;
    return true;
}

bool parseNumberedEntry(const std::string& entry, const std::string& prefix, const std::string& suffix, int& number) {
    const std::string low = detail::lowerAscii(entry);
    if (low.size() <= prefix.size() + suffix.size()) return false;
    if (low.compare(0, prefix.size(), prefix) != 0) return false;
    if (low.compare(low.size() - suffix.size(), suffix.size(), suffix) != 0) return false;
    const std::string_view digits =
        std::string_view(low).substr(prefix.size(), low.size() - prefix.size() - suffix.size());
    size_t parsed = 0;
    if (!parseUnsignedDecimal(digits, 1000000u, parsed)) return false;
    number = static_cast<int>(parsed);
    return true;
}

// Whether `c` is a letter an equation uses as a name: x, é, α, ℝ, 𝑥. Not an operator or arrow.
bool equationLetter(char32_t c) {
    if (c < 0x80) return (c >= U'a' && c <= U'z') || (c >= U'A' && c <= U'Z');
    if (c < 0xC0) return c == 0xAA || c == 0xB5 || c == 0xBA;
    return (c < 0x2000 && c != 0xD7 && c != 0xF7 && c != 0x3F6) || (c >= 0x2102 && c <= 0x2139) ||
           (c >= 0x3041 && c <= 0x9FFF) || (c >= 0x1D400 && c <= 0x1D7CB);
}

// Parentheses around `text`, unless it is a single name, number or group.
std::string equationGroup(const std::string& text) {
    const bool number = !text.empty() && text.find_first_not_of("0123456789.") == std::string::npos;
    bool name = true;
    for (size_t i = 0; name && i < text.size();) {
        const unsigned char lead = static_cast<unsigned char>(text[i]);
        const size_t n = lead < 0x80 ? 1 : lead < 0xE0 ? 2 : lead < 0xF0 ? 3 : 4;
        char32_t c = n == 1 ? lead : lead & (0xFF >> (n + 1));
        for (size_t k = 1; k < n && i + k < text.size(); ++k) {
            c = (c << 6) | (static_cast<unsigned char>(text[i + k]) & 0x3F);
        }
        name = equationLetter(c);
        i += n;
    }
    if (number || name) return text;
    int depth = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        depth += text[i] == '(' ? 1 : text[i] == ')' ? -1 : 0;
        if (depth <= 0) {
            if (text[i] == ')' && i + 1 == text.size()) return text;
            break;
        }
    }
    return "(" + text + ")";
}

struct EquationPart {
    std::string name;
    std::string value;                                       // its m:val
    std::map<std::string, std::string> props;                // the values its properties set
    std::vector<std::pair<std::string, std::string>> parts;  // each child's name and text
};

// One finished element as text, with fractions, powers and roots on one line.
std::string equationPartText(const EquationPart& e) {
    const auto part = [&](const char* name) {
        for (const auto& [child, text] : e.parts) {
            if (child == name) return text;
        }
        return std::string();
    };
    const auto prop = [&](const char* name, const char* fallback) {
        const auto found = e.props.find(name);
        return found == e.props.end() ? std::string(fallback) : found->second;
    };
    const auto joined = [&](const std::string& between, bool skipEmpty) {
        std::string out;
        bool first = true;
        for (const auto& [_, text] : e.parts) {
            if (skipEmpty && text.empty()) continue;
            if (!first) {
                if (between.size() > kMaxExtractBytes - out.size())
                    throw std::runtime_error("Office equation exceeds the extraction limit.");
                out += between;
            }
            if (text.size() > kMaxExtractBytes - out.size())
                throw std::runtime_error("Office equation exceeds the extraction limit.");
            out += text;
            first = false;
        }
        return out;
    };
    const auto scripts = [&] {
        const std::string sub = equationGroup(part("sub")), sup = equationGroup(part("sup"));
        return (sub.empty() ? "" : "_" + sub) + (sup.empty() ? "" : "^" + sup);
    };
    if (e.props.count("del")) return joined("", false);  // its bar or sign was deleted, what is left stays
    const std::string& n = e.name;
    if (n == "f") return equationGroup(part("num")) + "/" + equationGroup(part("den"));
    if (n == "sSup" || n == "sSub" || n == "sSubSup") return equationGroup(part("e")) + scripts();
    if (n == "limLow" || n == "limUpp") return part("e") + (n == "limLow" ? "_" : "^") + equationGroup(part("lim"));
    if (n == "rad") {
        const std::string degree = part("deg");
        return (degree.empty() ? "\xE2\x88\x9A" : "root " + degree + " of ") + "(" + part("e") + ")";
    }
    if (n == "nary") return prop("chr", "\xE2\x88\xAB") + scripts() + " " + part("e");
    if (n == "func") return part("fName") + "(" + part("e") + ")";
    if (n == "d") return prop("begChr", "(") + joined(prop("sepChr", "|"), true) + prop("endChr", ")");
    if (n == "m") return "[" + joined("; ", true) + "]";
    if (n == "mr") return joined(", ", false);
    if (n == "eqArr" || n == "oMathPara") return joined("\n", true);
    return joined("", false);
}

// The text of the equation whose opening tag is `tag`, and in `after` where it ends. nullopt
// when it is damaged or too long. Mirrors equation_text in src/gaia/rag/docx_math.py.
std::optional<std::string> equationText(std::string_view xml, XmlTag tag, size_t& after, OfficeBudget& budget) {
    constexpr size_t kMaxDepth = 256;  // deeper parts keep their text and lose their layout
    std::vector<EquationPart> open;
    size_t tooDeep = 0;
    size_t pos = 0;
    do {
        pos = tag.end;
        const std::string name(tag.local);
        if (!tag.closing) {
            if (name == "t" && !tag.selfClosing) {
                const size_t close = findMatchingClose(xml, tag.end, "t", pos);
                if (close == std::string_view::npos || open.empty()) return std::nullopt;
                std::string value = decodeXmlEntities(xml.substr(tag.end, close - tag.end));
                budget.parsed(sizeof(std::pair<std::string, std::string>) + value.size());
                open.back().parts.emplace_back("t", std::move(value));
                continue;
            }
            if (open.size() >= kMaxDepth) {
                if (!tag.selfClosing) ++tooDeep;
                continue;
            }
            std::string value = extractXmlAttr(tag.attrs, "m:val");
            budget.parsed(sizeof(EquationPart) + name.size() + value.size());
            open.push_back({name, std::move(value), {}, {}});
            if (!tag.selfClosing) continue;
        } else if (tooDeep > 0) {
            --tooDeep;
            continue;
        } else if (open.empty() || open.back().name != name) {
            return std::nullopt;
        }
        const EquationPart done = std::move(open.back());
        open.pop_back();
        if (!open.empty()) {
            EquationPart& parent = open.back();
            if (done.name == parent.name + "Pr") {
                parent.props = done.props;
                continue;
            }
            if (detail::endsWith(parent.name, "Pr")) {
                parent.props.emplace(done.name, done.value);
                continue;
            }
        }
        std::string text;
        try {
            text = equationPartText(done);
        } catch (const std::runtime_error&) {
            return std::nullopt;  // too long on one line, so the caller keeps its characters
        }
        budget.parsed(text.size());
        if (open.empty()) {
            after = pos;
            return text;
        }
        open.back().parts.emplace_back(done.name, std::move(text));
    } while (nextXmlTag(xml, pos, tag));
    return std::nullopt;
}

std::string collectTElements(std::string_view xml, bool skipPhonetic, bool skipSlideNumField, bool handleBreaks,
                             OfficeBudget& budget) {
    std::string out;
    bool equations = true;
    XmlTag tag;
    size_t pos = 0;
    while (nextXmlTag(xml, pos, tag)) {
        pos = tag.end;
        if (tag.closing) continue;
        if (skipPhonetic && tag.local == "rPh" && !tag.selfClosing) {
            size_t after = pos;
            findMatchingClose(xml, pos, "rPh", after);
            pos = after;
            continue;
        }
        if (skipSlideNumField && tag.local == "fld" && !tag.selfClosing) {
            if (detail::lowerAscii(extractXmlAttr(tag.attrs, "type")) == "slidenum") {
                size_t after = pos;
                findMatchingClose(xml, pos, "fld", after);
                pos = after;
                continue;
            }
        }
        if (handleBreaks && tag.local == "tab") {
            out.push_back('\t');
            continue;
        }
        if (handleBreaks && tag.local == "br") {
            out.push_back('\n');
            continue;
        }
        if (equations && (tag.local == "oMath" || tag.local == "oMathPara")) {
            if (const auto text = equationText(xml, tag, pos, budget)) {
                out += *text;
            } else {
                // Damaged or too long: read its characters as plain text, and don't rescan from every later equation.
                equations = false;
            }
            continue;
        }
        if (tag.local == "t" && !tag.selfClosing) {
            size_t after = pos;
            const size_t closeStart = findMatchingClose(xml, pos, "t", after);
            if (closeStart == std::string_view::npos) break;
            out += decodeXmlEntities(xml.substr(pos, closeStart - pos));
            pos = after;
        }
    }
    return out;
}

std::vector<std::string> parseSharedStrings(std::string_view xml, OfficeBudget& budget) {
    std::vector<std::string> strings;
    XmlTag tag;
    size_t pos = 0;
    while (nextXmlTag(xml, pos, tag)) {
        pos = tag.end;
        if (tag.closing || tag.local != "si") continue;
        budget.parsed(sizeof(std::string));
        if (tag.selfClosing) {
            strings.emplace_back();
            continue;
        }
        size_t after = pos;
        const size_t closeStart = findMatchingClose(xml, pos, "si", after);
        if (closeStart == std::string_view::npos) break;
        strings.push_back(collectTElements(xml.substr(pos, closeStart - pos), true, false, false, budget));
        budget.parsed(strings.back().size());
        pos = after;
    }
    return strings;
}

int parseCellColumn(const std::string& cellRef) {
    int col = 0;
    bool any = false;
    for (unsigned char c : cellRef) {
        if (c >= 'A' && c <= 'Z') {
            col = col * 26 + (c - 'A' + 1);
            any = true;
        } else if (c >= 'a' && c <= 'z') {
            col = col * 26 + (c - 'a' + 1);
            any = true;
        } else {
            break;
        }
        if (col > 16384) return -1;
    }
    return any ? (col - 1) : -1;
}

std::string extractFirst(std::string_view cellBody, std::string_view name, bool* found = nullptr) {
    XmlTag tag;
    size_t pos = 0;
    while (nextXmlTag(cellBody, pos, tag)) {
        pos = tag.end;
        if (tag.closing || tag.local != name) continue;
        if (found) *found = true;
        if (tag.selfClosing) continue;
        size_t after = pos;
        const size_t closeStart = findMatchingClose(cellBody, pos, name, after);
        if (closeStart == std::string_view::npos) return "";
        return decodeXmlEntities(cellBody.substr(pos, closeStart - pos));
    }
    return "";
}

std::string extractFirstV(std::string_view cellBody) { return extractFirst(cellBody, "v"); }

constexpr std::string_view kNotCalculated = " (not calculated)";

// What a formula with no saved result shows, or "" when the cell holds no formula.
std::string uncalculatedFormula(std::string_view cellBody) {
    bool found = false;
    const std::string formula = detail::trim(extractFirst(cellBody, "f", &found));
    if (!found) return "";
    // Cells that share a formula hold its text only once.
    return (formula.empty() ? "formula" : "=" + formula) + std::string(kNotCalculated);
}

enum class CellNumKind { Plain, Date, Percent };

CellNumKind classifyNumFmt(int numFmtId, const std::string& formatCode) {
    if ((numFmtId >= 14 && numFmtId <= 22) || (numFmtId >= 45 && numFmtId <= 47)) return CellNumKind::Date;
    if (numFmtId == 9 || numFmtId == 10) return CellNumKind::Percent;
    if (formatCode.empty()) return CellNumKind::Plain;
    // Strip quoted literals and bracketed conditions before inspecting custom format tokens.
    std::string cleaned;
    bool inQuote = false;
    bool inBracket = false;
    for (char c : formatCode) {
        if (c == '"') {
            inQuote = !inQuote;
            continue;
        }
        if (inQuote) continue;
        if (c == '[') {
            inBracket = true;
            continue;
        }
        if (c == ']') {
            inBracket = false;
            continue;
        }
        if (!inBracket) cleaned.push_back(static_cast<char>(std::tolower(static_cast<unsigned char>(c))));
    }
    if (cleaned.find('%') != std::string::npos) return CellNumKind::Percent;
    if (cleaned.find("yy") != std::string::npos || cleaned.find("dd") != std::string::npos) {
        return CellNumKind::Date;
    }
    return CellNumKind::Plain;
}

std::vector<CellNumKind> parseCellStyleKinds(std::string_view xml) {
    std::map<int, std::string> customCodes;
    std::vector<CellNumKind> styles;
    XmlTag tag;
    size_t pos = 0;
    while (nextXmlTag(xml, pos, tag)) {
        pos = tag.end;
        if (tag.closing) continue;
        if (tag.local == "numFmt") {
            size_t id = 0;
            if (parseUnsignedDecimal(extractXmlAttr(tag.attrs, "numFmtId"), 100000u, id)) {
                customCodes[static_cast<int>(id)] = extractXmlAttr(tag.attrs, "formatCode");
            }
        } else if (tag.local == "cellXfs" && !tag.selfClosing) {
            size_t afterXfs = pos;
            const size_t closeXfs = findMatchingClose(xml, pos, "cellXfs", afterXfs);
            if (closeXfs == std::string_view::npos) break;
            const std::string_view body = xml.substr(pos, closeXfs - pos);
            pos = afterXfs;
            size_t xPos = 0;
            XmlTag xTag;
            while (nextXmlTag(body, xPos, xTag)) {
                xPos = xTag.end;
                if (xTag.closing || xTag.local != "xf") continue;
                size_t id = 0;
                const std::string idStr = extractXmlAttr(xTag.attrs, "numFmtId");
                const int numFmtId = parseUnsignedDecimal(idStr, 100000u, id) ? static_cast<int>(id) : 0;
                auto it = customCodes.find(numFmtId);
                styles.push_back(classifyNumFmt(numFmtId, it == customCodes.end() ? std::string() : it->second));
            }
        }
    }
    return styles;
}

std::string formatExcelDate(double serial) {
    if (!std::isfinite(serial) || serial < 1.0 || serial >= 2958466.0) return "";
    // Excel's 1900 epoch has a phantom 1900-02-29 at serial 60; 1899-12-30 is Unix day -25569.
    const std::int64_t whole = static_cast<std::int64_t>(std::floor(serial));
    const std::int64_t unixDays = (whole >= 60 ? whole : whole + 1) - 25569;
    // Civil date from Unix days (Howard Hinnant's algorithm, timezone-independent).
    const std::int64_t z = unixDays + 719468;
    const std::int64_t era = (z >= 0 ? z : z - 146096) / 146097;
    const std::int64_t doe = z - era * 146097;
    const std::int64_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    std::int64_t y = yoe + era * 400;
    const std::int64_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    const std::int64_t mp = (5 * doy + 2) / 153;
    const std::int64_t d = doy - (153 * mp + 2) / 5 + 1;
    const std::int64_t m = mp + (mp < 10 ? 3 : -9);
    y += (m <= 2 ? 1 : 0);
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%04lld-%02lld-%02lld", static_cast<long long>(y), static_cast<long long>(m),
                  static_cast<long long>(d));
    return buf;
}

std::string formatExcelPercent(double v) {
    if (!std::isfinite(v)) return "";
    char buf[64];
    std::snprintf(buf, sizeof(buf), "%.4f", v * 100.0);
    std::string s = buf;
    if (s.find('.') != std::string::npos) {
        while (!s.empty() && s.back() == '0') s.pop_back();
        if (!s.empty() && s.back() == '.') s.pop_back();
    }
    return s + "%";
}

std::vector<std::vector<std::string>> parseWorksheetRows(std::string_view xml,
                                                         const std::vector<std::string>& sharedStrings,
                                                         const std::vector<CellNumKind>& styleKinds,
                                                         OfficeBudget& budget, bool& tooWide) {
    std::vector<std::vector<std::string>> rows;
    XmlTag tag;
    size_t pos = 0;
    while (nextXmlTag(xml, pos, tag)) {
        pos = tag.end;
        if (tag.closing || tag.local != "row" || tag.selfClosing) continue;
        size_t afterRow = pos;
        const size_t closeRow = findMatchingClose(xml, pos, "row", afterRow);
        if (closeRow == std::string_view::npos) break;
        const std::string_view rowBody = xml.substr(pos, closeRow - pos);
        pos = afterRow;

        std::vector<std::string> cells;
        bool hasAnyText = false;
        size_t cPos = 0;
        XmlTag cTag;
        while (nextXmlTag(rowBody, cPos, cTag)) {
            cPos = cTag.end;
            if (cTag.closing || cTag.local != "c") continue;
            const int parsedCol = parseCellColumn(extractXmlAttr(cTag.attrs, "r"));
            const std::string cellType = extractXmlAttr(cTag.attrs, "t");
            const std::string styleAttr = extractXmlAttr(cTag.attrs, "s");
            std::string_view cellBody;
            if (!cTag.selfClosing) {
                size_t afterCell = cPos;
                const size_t closeCell = findMatchingClose(rowBody, cPos, "c", afterCell);
                if (closeCell == std::string_view::npos) break;
                cellBody = rowBody.substr(cPos, closeCell - cPos);
                cPos = afterCell;
            }

            std::string value;
            if (cellType == "inlineStr") {
                value = collectTElements(cellBody, true, false, false, budget);
            } else if (cellType == "s") {
                const std::string idxText = detail::trim(extractFirstV(cellBody));
                size_t idx = 0;
                if (parseUnsignedDecimal(idxText, sharedStrings.size(), idx) && idx < sharedStrings.size()) {
                    value = sharedStrings[idx];
                }
            } else if (cellType == "b") {
                const std::string raw = detail::trim(extractFirstV(cellBody));
                if (raw == "1") value = "TRUE";
                else if (raw == "0") value = "FALSE";
                else value = raw;
            } else {
                value = extractFirstV(cellBody);
                if ((cellType.empty() || cellType == "n") && !styleAttr.empty() && !value.empty()) {
                    size_t styleIdx = 0;
                    if (parseUnsignedDecimal(styleAttr, styleKinds.size(), styleIdx) &&
                        styleIdx < styleKinds.size() && styleKinds[styleIdx] != CellNumKind::Plain) {
                        char* endPtr = nullptr;
                        const double num = std::strtod(value.c_str(), &endPtr);
                        if (endPtr && endPtr != value.c_str()) {
                            const std::string formatted = styleKinds[styleIdx] == CellNumKind::Date
                                                              ? formatExcelDate(num)
                                                              : formatExcelPercent(num);
                            if (!formatted.empty()) value = formatted;
                        }
                    }
                }
            }

            // openpyxl saves formulas with an empty <v/>. An empty t="str" is a real empty result.
            if (value.empty() && cellType != "str") value = uncalculatedFormula(cellBody);

            // A cell past the column cap, or with no usable reference past it, is dropped and the sheet says so.
            const size_t col = parsedCol >= 0 ? static_cast<size_t>(parsedCol) : cells.size();
            if (col >= kMaxSpreadsheetColumns) {
                if (!detail::trim(value).empty()) tooWide = true;
                continue;
            }
            if (!detail::trim(value).empty()) hasAnyText = true;
            if (cells.size() <= col) {
                budget.parsed((col + 1 - cells.size()) * sizeof(std::string));
                cells.resize(col + 1);
            }
            budget.parsed(value.size());
            // A line break within a cell is a space. A CRLF pair is a single break.
            if (value.find_first_of("\r\n") != std::string::npos) {
                size_t n = 0;
                for (size_t i = 0; i < value.size(); ++i) {
                    const char c = value[i];
                    if (c == '\r' && i + 1 < value.size() && value[i + 1] == '\n') ++i;
                    value[n++] = c == '\r' || c == '\n' ? ' ' : c;
                }
                value.resize(n);
            }
            cells[col] = std::move(value);
        }
        if (hasAnyText) rows.push_back(std::move(cells));
    }
    return rows;
}

bool isNumericCell(const std::string& cell) {
    const std::string t = detail::trim(cell);
    if (t.empty()) return false;
    // A formula stands where its number would be, so it never makes a row a header.
    if (t.size() > kNotCalculated.size() &&
        t.compare(t.size() - kNotCalculated.size(), kNotCalculated.size(), kNotCalculated) == 0) {
        return true;
    }
    bool digit = false;
    for (unsigned char c : t) {
        if (std::isdigit(c)) {
            digit = true;
        } else if (c != '.' && c != '-' && c != '+' && c != ',' && c != '%' && c != '$') {
            return false;
        }
    }
    return digit;
}

std::string formatSheetText(const std::string& sheetName, std::vector<std::vector<std::string>> rows,
                            OfficeBudget& budget) {
    if (rows.empty()) return "";
    std::vector<std::string> lines;
    lines.push_back("Sheet: " + sheetName);

    auto nonEmptyCount = [](const std::vector<std::string>& row) {
        size_t n = 0;
        for (const auto& c : row) {
            if (!detail::trim(c).empty()) ++n;
        }
        return n;
    };

    size_t firstWide = 0;
    while (firstWide < rows.size() && nonEmptyCount(rows[firstWide]) <= 1) ++firstWide;
    if (firstWide > 0 && firstWide + 1 < rows.size()) {
        bool headerHasNum = false;
        for (const auto& c : rows[firstWide]) {
            if (isNumericCell(c)) headerHasNum = true;
        }
        bool nextHasNum = false;
        for (const auto& c : rows[firstWide + 1]) {
            if (isNumericCell(c)) nextHasNum = true;
        }
        if (!headerHasNum && nextHasNum) {
            for (size_t i = 0; i < firstWide; ++i) {
                std::string title;
                for (const auto& c : rows[i]) {
                    const std::string t = detail::trim(c);
                    if (!t.empty()) title += (title.empty() ? "" : " ") + t;
                }
                if (!title.empty()) lines.push_back(std::move(title));
            }
            rows.erase(rows.begin(), rows.begin() + static_cast<std::ptrdiff_t>(firstWide));
        }
    }

    const auto& header = rows[0];
    bool hasHeader = false;
    for (const auto& c : header) {
        if (!detail::trim(c).empty() && !isNumericCell(c)) {
            hasHeader = true;
            break;
        }
    }

    if (hasHeader && rows.size() > 1) {
        std::string cols;
        for (const auto& c : header) {
            const std::string t = detail::trim(c);
            if (!t.empty()) cols += (cols.empty() ? "" : ", ") + t;
        }
        budget.text(cols.size());
        if (!cols.empty()) lines.push_back("Columns: " + cols);
        for (size_t r = 1; r < rows.size(); ++r) {
            std::string rowLine;
            for (size_t c = 0; c < rows[r].size(); ++c) {
                const std::string val = detail::trim(rows[r][c]);
                if (val.empty()) continue;
                std::string colName = c < header.size() ? detail::trim(header[c]) : "";
                if (colName.empty()) colName = "Col" + std::to_string(c + 1);
                // The column name repeats on every row, so it is charged every time.
                budget.text(colName.size() + val.size() + 5);
                rowLine += (rowLine.empty() ? "" : " | ") + colName + ": " + val;
            }
            if (!rowLine.empty()) lines.push_back(std::move(rowLine));
        }
    } else {
        for (const auto& row : rows) {
            std::string rowLine;
            for (const auto& c : row) {
                const std::string val = detail::trim(c);
                budget.text(val.size() + 3);
                if (!val.empty()) rowLine += (rowLine.empty() ? "" : " | ") + val;
            }
            if (!rowLine.empty()) lines.push_back(std::move(rowLine));
        }
    }

    std::string out;
    for (size_t i = 0; i < lines.size(); ++i) {
        if (i > 0) out += '\n';
        out += lines[i];
    }
    return out;
}

std::vector<std::pair<int, std::string>> extractXlsxPages(const std::string& path) {
    ZipArchive zip(path, "Excel", ".xlsx");
    const std::string fileName = fs::u8path(path).filename().u8string();
    OfficeBudget budget("Excel", fileName);
    std::vector<std::string> sharedStrings;
    const std::string ssEntry = zip.resolve("xl/sharedStrings.xml");
    if (!ssEntry.empty()) sharedStrings = parseSharedStrings(zip.readEntry(ssEntry), budget);

    std::vector<CellNumKind> styleKinds;
    const std::string stylesEntry = zip.resolve("xl/styles.xml");
    if (!stylesEntry.empty()) styleKinds = parseCellStyleKinds(zip.readEntry(stylesEntry));

    struct SheetSpec {
        std::string name;
        std::string entry;
    };
    std::vector<SheetSpec> sheets;
    std::set<std::string> listed;

    const std::string wbEntry = zip.resolve("xl/workbook.xml");
    const std::string wbRelsEntry = zip.resolve("xl/_rels/workbook.xml.rels");
    if (!wbEntry.empty() && !wbRelsEntry.empty()) {
        std::map<std::string, std::string> relMap;
        for (const auto& r : parseRelationships(zip.readEntry(wbRelsEntry), "xl/")) {
            relMap[r.id] = r.target;
        }
        const std::string wbXml = zip.readEntry(wbEntry);
        XmlTag tag;
        size_t pos = 0;
        while (nextXmlTag(wbXml, pos, tag)) {
            pos = tag.end;
            if (tag.closing || tag.local != "sheet") continue;
            const std::string name = extractXmlAttr(tag.attrs, "name");
            std::string rId = extractXmlAttr(tag.attrs, "r:id");
            if (rId.empty()) rId = extractXmlAttr(tag.attrs, "id");
            auto it = relMap.find(rId);
            if (it == relMap.end()) continue;
            const std::string resolved = zip.resolve(it->second);
            if (!resolved.empty() && listed.insert(resolved).second) {
                sheets.push_back({name.empty() ? ("Sheet" + std::to_string(sheets.size() + 1)) : name, resolved});
            }
        }
    }

    if (sheets.empty()) {
        std::vector<std::pair<int, std::string>> numbered;
        for (const auto& entry : zip.entries()) {
            int num = 0;
            if (parseNumberedEntry(entry, "xl/worksheets/sheet", ".xml", num)) {
                numbered.emplace_back(num, entry);
            }
        }
        std::sort(numbered.begin(), numbered.end());
        for (const auto& [num, entry] : numbered) {
            sheets.push_back({"Sheet" + std::to_string(num), entry});
        }
    }

    if (sheets.empty()) {
        throw std::runtime_error("Can't read Excel file " + fileName + ": it is not a valid .xlsx workbook.");
    }

    std::vector<std::pair<int, std::string>> pages;
    for (const auto& sheet : sheets) {
        bool tooWide = false;
        auto rows = parseWorksheetRows(zip.readEntry(sheet.entry), sharedStrings, styleKinds, budget, tooWide);
        std::string text = formatSheetText(sheet.name, std::move(rows), budget);
        if (tooWide && !text.empty()) {
            text += "\nNote: this sheet has values past column " + std::to_string(kMaxSpreadsheetColumns) +
                    "; those columns were not read.";
        }
        if (!text.empty()) pages.emplace_back(0, text);
    }
    if (pages.empty()) {
        throw std::runtime_error("Can't index " + fileName + ": Excel workbook has no cell values.");
    }
    return pages;
}

// A table row is one line of text, so a line break in a cell must not end it.
std::string cellOnOneLine(const std::string& text) {
    std::string out;
    out.reserve(text.size());
    bool space = false;
    for (const char c : text) {
        if (std::isspace(static_cast<unsigned char>(c))) {
            space = !out.empty();
            continue;
        }
        if (space) out += ' ';
        space = false;
        out += c;
    }
    return out;
}

std::string extractPptxXmlText(std::string_view xml, bool skipSlideNumField, OfficeBudget& budget) {
    std::vector<std::string> lines;
    XmlTag tag;
    size_t pos = 0;
    size_t choice = std::string_view::npos;
    bool copies = true;
    while (nextXmlTag(xml, pos, tag)) {
        pos = tag.end;
        if (tag.closing || tag.selfClosing) continue;
        if (tag.local == "Choice") {
            choice = tag.end;
            continue;
        }
        if (tag.local == "Fallback" && choice != std::string_view::npos) {
            // PowerPoint stores a second copy of a shape that holds an equation, for older versions.
            const bool copy = xml.substr(choice, tag.start - choice).find(":oMath") != std::string_view::npos;
            choice = std::string_view::npos;
            size_t after = pos;
            if (copies && copy) {
                // One without a closing tag: read the copies too, and don't rescan from every later one.
                copies = findMatchingClose(xml, pos, "Fallback", after) != std::string_view::npos;
                if (copies) pos = after;
            }
            continue;
        }
        if (tag.local == "tbl") {
            size_t afterTbl = pos;
            const size_t closeTbl = findMatchingClose(xml, pos, "tbl", afterTbl);
            if (closeTbl == std::string_view::npos) break;
            const std::string_view tblBody = xml.substr(pos, closeTbl - pos);
            pos = afterTbl;

            size_t trPos = 0;
            XmlTag trTag;
            while (nextXmlTag(tblBody, trPos, trTag)) {
                trPos = trTag.end;
                if (trTag.closing || trTag.local != "tr" || trTag.selfClosing) continue;
                size_t afterTr = trPos;
                const size_t closeTr = findMatchingClose(tblBody, trPos, "tr", afterTr);
                if (closeTr == std::string_view::npos) break;
                const std::string_view trBody = tblBody.substr(trPos, closeTr - trPos);
                trPos = afterTr;

                std::string rowLine;
                size_t tcPos = 0;
                XmlTag tcTag;
                while (nextXmlTag(trBody, tcPos, tcTag)) {
                    tcPos = tcTag.end;
                    if (tcTag.closing || tcTag.local != "tc" || tcTag.selfClosing) continue;
                    size_t afterTc = tcPos;
                    const size_t closeTc = findMatchingClose(trBody, tcPos, "tc", afterTc);
                    if (closeTc == std::string_view::npos) break;
                    const std::string_view tcBody = trBody.substr(tcPos, closeTc - tcPos);
                    tcPos = afterTc;

                    std::string cellText;
                    size_t pPos = 0;
                    XmlTag pTag;
                    while (nextXmlTag(tcBody, pPos, pTag)) {
                        pPos = pTag.end;
                        if (pTag.closing || pTag.local != "p" || pTag.selfClosing) continue;
                        size_t afterP = pPos;
                        const size_t closeP = findMatchingClose(tcBody, pPos, "p", afterP);
                        if (closeP == std::string_view::npos) break;
                        const std::string para =
                            detail::trim(collectTElements(tcBody.substr(pPos, closeP - pPos), false, skipSlideNumField,
                                                          true, budget));
                        if (!para.empty()) cellText += (cellText.empty() ? "" : " ") + para;
                        pPos = afterP;
                    }
                    cellText = cellOnOneLine(cellText);
                    if (!cellText.empty()) rowLine += (rowLine.empty() ? "" : " | ") + cellText;
                }
                if (!rowLine.empty()) lines.push_back(std::move(rowLine));
            }
            continue;
        }
        if (tag.local == "p") {
            size_t afterP = pos;
            const size_t closeP = findMatchingClose(xml, pos, "p", afterP);
            if (closeP == std::string_view::npos) break;
            const std::string para =
                detail::trim(collectTElements(xml.substr(pos, closeP - pos), false, skipSlideNumField, true, budget));
            if (!para.empty()) lines.push_back(para);
            pos = afterP;
        }
    }
    std::string out;
    for (size_t i = 0; i < lines.size(); ++i) {
        if (i > 0) out += '\n';
        out += lines[i];
    }
    return out;
}

std::vector<std::pair<int, std::string>> extractPptxPages(const std::string& path) {
    ZipArchive zip(path, "PowerPoint", ".pptx");
    std::vector<std::string> slides;
    std::set<std::string> listed;

    const std::string presEntry = zip.resolve("ppt/presentation.xml");
    const std::string presRelsEntry = zip.resolve("ppt/_rels/presentation.xml.rels");
    if (!presEntry.empty() && !presRelsEntry.empty()) {
        std::map<std::string, std::string> relMap;
        for (const auto& r : parseRelationships(zip.readEntry(presRelsEntry), "ppt/")) {
            relMap[r.id] = r.target;
        }
        const std::string presXml = zip.readEntry(presEntry);
        XmlTag tag;
        size_t pos = 0;
        while (nextXmlTag(presXml, pos, tag)) {
            pos = tag.end;
            if (tag.closing || tag.local != "sldId") continue;
            std::string rId = extractXmlAttr(tag.attrs, "r:id");
            if (rId.empty()) rId = extractXmlAttr(tag.attrs, "id");
            auto it = relMap.find(rId);
            if (it == relMap.end()) continue;
            const std::string resolved = zip.resolve(it->second);
            if (!resolved.empty() && listed.insert(resolved).second) slides.push_back(resolved);
        }
    }

    if (slides.empty()) {
        std::vector<std::pair<int, std::string>> numbered;
        for (const auto& entry : zip.entries()) {
            int num = 0;
            if (parseNumberedEntry(entry, "ppt/slides/slide", ".xml", num)) {
                numbered.emplace_back(num, entry);
            }
        }
        std::sort(numbered.begin(), numbered.end());
        for (const auto& [_, entry] : numbered) slides.push_back(entry);
    }

    const std::string fileName = fs::u8path(path).filename().u8string();
    if (slides.empty()) {
        throw std::runtime_error("Can't read PowerPoint file " + fileName +
                                 ": it is not a valid .pptx presentation.");
    }

    OfficeBudget budget("PowerPoint", fileName);
    std::vector<std::pair<int, std::string>> pages;
    for (size_t i = 0; i < slides.size(); ++i) {
        const int slideNum = static_cast<int>(i + 1);
        const std::string& slideEntry = slides[i];
        std::string body = extractPptxXmlText(zip.readEntry(slideEntry), false, budget);

        std::string notesEntry;
        const size_t slash = slideEntry.rfind('/');
        const std::string slideDir = slash == std::string::npos ? "" : slideEntry.substr(0, slash + 1);
        const std::string slideFile = slash == std::string::npos ? slideEntry : slideEntry.substr(slash + 1);
        const std::string slideRels = zip.resolve(slideDir + "_rels/" + slideFile + ".rels");
        if (!slideRels.empty()) {
            for (const auto& r : parseRelationships(zip.readEntry(slideRels), slideDir)) {
                if (detail::lowerAscii(r.type).find("notesslide") != std::string::npos ||
                    detail::lowerAscii(r.target).find("notesslide") != std::string::npos) {
                    notesEntry = zip.resolve(r.target);
                    if (!notesEntry.empty()) break;
                }
            }
        } else {
            // Only fall back to filename numbering when the slide has no .rels file at all.
            int fileNum = 0;
            if (parseNumberedEntry(slideEntry, "ppt/slides/slide", ".xml", fileNum)) {
                notesEntry = zip.resolve("ppt/notesSlides/notesSlide" + std::to_string(fileNum) + ".xml");
            }
        }
        if (!notesEntry.empty()) {
            const std::string notes = extractPptxXmlText(zip.readEntry(notesEntry), true, budget);
            if (!notes.empty()) {
                body += (body.empty() ? "" : "\n\n") + std::string("Speaker Notes:\n") + notes;
            }
        }
        budget.text(body.size());
        if (!body.empty()) {
            pages.emplace_back(slideNum, "Slide " + std::to_string(slideNum) + "\n" + body);
        }
    }

    if (pages.empty()) {
        throw std::runtime_error("Can't index " + fileName +
                                 ": PowerPoint presentation has no extractable text.");
    }
    return pages;
}

// A PDF's pages, read by GAIA itself, in pdftotext's form: a form feed after each page.
std::string builtinPdfText(const std::string& path, std::vector<int>* damaged, std::vector<int>* partlyRead) {
    std::ifstream in(fs::u8path(path), std::ios::binary);
    if (!in) throw std::runtime_error("Can't read PDF " + path + ": the file can't be opened.");
    std::ostringstream bytes;
    bytes << in.rdbuf();
    try {
        return detail::pdfText(bytes.str(), kMaxExtractBytes, damaged, partlyRead);
    } catch (const detail::PdfTextTooLong&) {
        throw std::runtime_error("PDF " + path + " has more than " + std::to_string(kMaxExtractBytes >> 20) +
                                 " MB of text; split it before indexing.");
    } catch (const std::runtime_error& e) {
        std::string why = e.what();
        if (!why.empty() && why.back() == '.') why.pop_back();
        throw std::runtime_error("Can't read PDF " + path + ": " + why + ".");
    }
}

// The document reader owns namespace scope and validates the XML, including closing tags.
// Keep only the open parts of a visible equation. The surrounding paragraph owns its text.
class OfficeEquation {
    std::vector<EquationPart> open_;

public:
    bool active() const { return !open_.empty(); }

    void deleted() {
        if (active() && open_.back().name == "ctrlPr") open_.back().props["del"] = "1";
    }

    void text(std::string value, OfficeBudget& budget) {
        if (!active() || value.empty()) return;
        budget.parsed(sizeof(std::pair<std::string, std::string>) + value.size());
        open_.back().parts.emplace_back("t", std::move(value));
    }

    void consume(const XmlTag& tag, std::string value, OfficeBudget& budget, std::string& out) {
        if (!active() && tag.local != "oMath" && tag.local != "oMathPara") return;
        if (!tag.closing) {
            budget.parsed(sizeof(EquationPart) + tag.local.size() + value.size());
            open_.push_back({std::string(tag.local), std::move(value), {}, {}});
            if (!tag.selfClosing) return;
        }
        if (!active() || open_.back().name != tag.local)
            throw std::runtime_error("Unmatched closing tag in Office equation.");
        EquationPart done = std::move(open_.back());
        open_.pop_back();
        if (active()) {
            EquationPart& parent = open_.back();
            if (done.name == parent.name + "Pr") {
                parent.props = std::move(done.props);
                return;
            }
            if (detail::endsWith(parent.name, "Pr")) {
                parent.props.emplace(done.name, done.value);
                if (done.name == "ctrlPr" && done.props.count("del")) parent.props["del"] = "1";
                return;
            }
        }
        std::string rendered = equationPartText(done);
        budget.parsed(rendered.size());
        if (active()) open_.back().parts.emplace_back(std::move(done.name), std::move(rendered));
        else out += rendered;
    }
};

// Namespace bindings can change in a nested content control. Restore them on close.
enum class WordTag { Other, Word, Math, Relationship, PageReference, DeletedRow, Deletion };

constexpr std::string_view kWordRels = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
constexpr std::string_view kStrictWordRels = "http://purl.oclc.org/ooxml/officeDocument/relationships";

class WordElements {
    struct Element {
        std::string_view name;
        size_t bindings;
        WordTag kind;
        bool hidden;

        bool isWord(std::string_view local) const {
            return kind == WordTag::Word && name.substr(name.find(':') + 1) == local;
        }
    };
    std::vector<Element> open_;
    // Keep support for documents with undeclared conventional prefixes.
    std::vector<std::pair<std::string_view, WordTag>> aliases_{
        {"w", WordTag::Word}, {"m", WordTag::Math}, {"r", WordTag::Relationship}};
    std::string_view root_;
    bool document_ = false;

    WordTag resolve(std::string_view name) const {
        const auto colon = name.find(':');
        const auto prefix = colon == std::string_view::npos ? std::string_view{} : name.substr(0, colon);
        for (auto it = aliases_.rbegin(); it != aliases_.rend(); ++it) {
            if (it->first == prefix) return it->second;
        }
        return WordTag::Other;
    }

    WordTag wordTag(const XmlTag& tag) {
        size_t pos = 0;
        std::string_view name, value;
        while (nextXmlAttribute(tag.attrs, pos, name, value)) {
            if (name != "xmlns" && name.substr(0, 6) != "xmlns:") continue;
            if (aliases_.size() >= 512) throw std::runtime_error("Too many namespace bindings in Word document.");
            const bool word = value == "http://schemas.openxmlformats.org/wordprocessingml/2006/main" ||
                              value == "http://purl.oclc.org/ooxml/wordprocessingml/main";
            const bool math = value == "http://schemas.openxmlformats.org/officeDocument/2006/math" ||
                              value == "http://purl.oclc.org/ooxml/officeDocument/math";
            WordTag kind = WordTag::Other;
            if (word) kind = WordTag::Word;
            else if (math) kind = WordTag::Math;
            else if (value == kWordRels || value == kStrictWordRels) kind = WordTag::Relationship;
            aliases_.emplace_back(name == "xmlns" ? std::string_view{} : name.substr(6), kind);
        }
        return resolve(tag.fullName);
    }

    // Only unwrap live body paragraphs, never historical settings under *PrChange.
    bool inSection() const {
        const size_t depth = open_.size();
        if (root_ != "document" || depth < 3 || !open_[1].isWord("body") || !open_.back().isWord("sectPr"))
            return false;
        if (depth == 3) return true;  // Final section, directly under the body.
        if (depth < 5 || !open_[depth - 3].isWord("p") || !open_[depth - 2].isWord("pPr")) return false;
        size_t i = 2;
        while (i < depth - 3) {
            if (open_[i].isWord("customXml")) ++i;
            else if (open_[i].isWord("sdt") && open_[i + 1].isWord("sdtContent")) i += 2;
            else return false;
        }
        return true;
    }

    // A note and its reference use the Word namespace's decimal id. Other
    // attributes named id may belong to extensions. Separators are not notes.
    std::string noteId(const XmlTag& tag) const {
        size_t pos = 0;
        std::string_view name, value;
        std::string id;
        while (nextXmlAttribute(tag.attrs, pos, name, value)) {
            if (resolve(name) != WordTag::Word) continue;
            if (detail::endsWith(name, ":type") && decodeXmlEntities(value) != "normal") return {};
            if (detail::endsWith(name, ":id")) id = detail::trim(decodeXmlEntities(value));
        }
        if (id.empty()) return {};
        const size_t digits = id.front() == '-' || id.front() == '+' ? 1 : 0;
        if (id.size() == digits || id.find_first_not_of("0123456789", digits) != std::string::npos) return {};
        const size_t first = id.find_first_not_of('0', digits);
        if (first == std::string::npos) return "0";
        return (id.front() == '-' ? "-" : "") + id.substr(first);
    }

public:
    explicit WordElements(std::string_view root) : root_(root) {}

    WordTag read(const XmlTag& tag, std::string* mathValue = nullptr, std::string* id = nullptr) {
        if (tag.closing) {
            if (open_.empty() || open_.back().name != tag.fullName)
                throw std::runtime_error("Unmatched closing tag in Word document.");
            const auto last = open_.back();
            open_.pop_back();
            aliases_.resize(last.bindings);
            return last.hidden ? WordTag::Other : last.kind;
        }
        if (tag.local.empty() || open_.size() >= 256) throw std::runtime_error("Invalid Word document structure.");
        const auto before = aliases_.size();
        const WordTag kind = wordTag(tag);
        const bool word = kind == WordTag::Word;
        if (open_.empty()) {
            if (document_ || !word || tag.local != root_) throw std::runtime_error("Invalid Word document root.");
            document_ = true;
        }
        const bool deletion = word && tag.local == "del" && !open_.empty() && !open_.back().hidden;
        const bool deletedRow = deletion && open_.back().isWord("trPr");
        // Skip fallback shapes, old locations of tracked moves and formatting runs.
        const bool hidden = (!open_.empty() && open_.back().hidden) || tag.local == "Fallback" ||
                            (word && (tag.local == "pPr" || tag.local == "rPr" ||
                                      tag.local == "sdtPr" || tag.local == "del" || tag.local == "moveFrom"));
        WordTag visible = hidden ? WordTag::Other : kind;
        if (word && id && (tag.local == "headerReference" || tag.local == "footerReference") && inSection()) {
            visible = WordTag::PageReference;
            size_t pos = 0;
            std::string_view name, value;
            while (nextXmlAttribute(tag.attrs, pos, name, value)) {
                if (detail::endsWith(name, ":id") && resolve(name) == WordTag::Relationship)
                    *id = decodeXmlEntities(value);
            }
        }
        if (visible == WordTag::Math && mathValue) {
            size_t pos = 0;
            std::string_view name, value;
            while (nextXmlAttribute(tag.attrs, pos, name, value)) {
                if (detail::endsWith(name, ":val") && resolve(name) == WordTag::Math)
                    *mathValue = decodeXmlEntities(value);
            }
        }
        // A self-closing reference can declare its own prefix.
        if (visible == WordTag::Word && id &&
            (tag.local == "footnote" || tag.local == "endnote" ||
             tag.local == "footnoteReference" || tag.local == "endnoteReference")) {
            *id = noteId(tag);
        }
        if (tag.selfClosing) aliases_.resize(before);
        else open_.push_back({tag.fullName, before, kind, hidden});
        if (deletion) return deletedRow ? WordTag::DeletedRow : WordTag::Deletion;
        return visible;
    }

    bool complete() const { return document_ && open_.empty(); }
};

// Word keeps footnotes and endnotes in parts of their own; the text only holds references to them.
struct WordNotes {
    std::map<std::string, std::string> text;     // by kind and id, "footnote 2"; emptied once read
    std::map<std::string, std::string> problem;  // by kind: why a note is not in `text`

    // The line for one reference. Each note is read once, however often a crafted file refers to it.
    std::string take(const std::string& kind, const std::string& id) {
        const std::string label = kind == "footnote" ? "Footnote: " : "Endnote: ";
        const auto found = text.find(kind + " " + id);
        if (found == text.end()) return label + "[not readable: " + problem[kind] + "]";
        const std::string note = std::exchange(found->second, {});
        return note.empty() ? "" : label + note;
    }
};

struct WordPageRef {
    bool header;
    std::string id;
};

// The text of one part of a Word file. A footnotes or endnotes part fills `notes`; the document takes from it.
std::string wordPartText(std::string_view xml, std::string_view root, WordNotes& notes, OfficeBudget& budget,
                         const std::string& name, std::vector<WordPageRef>* pageRefs = nullptr) {
    const auto invalid = [&] { throw std::runtime_error("Can't read Word file " + name + ": invalid document XML."); };
    struct Block {
        std::string_view kind;
        std::string text;
        char separator = '\n';  // Blocks within a table cell stay in its row.
        std::string after{};  // Text boxes and notes follow the sentence in reference order.
        bool hasCell = false;
        bool hasText = false;
        bool deleted = false;
        std::string noteKey{};

        void appendBlock(std::string& out, std::string&& value) const {
            if (value.empty()) return;
            if (out.empty()) {
                out = std::move(value);
            } else {
                out += separator;
                out += value;
            }
        }
    };
    std::vector<Block> blocks(1);
    OfficeEquation equation;
    WordElements elements(root);
    XmlTag tag;
    size_t pos = 0;
    while (nextXmlTag(xml, pos, tag)) {
        pos = tag.end;
        std::string mathValue, id;
        const auto kind = elements.read(tag, &mathValue, &id);
        if (kind == WordTag::PageReference && pageRefs) {
            budget.parsed(sizeof(WordPageRef) + id.size());
            pageRefs->push_back({tag.local == "headerReference", std::move(id)});
            continue;
        }
        if (kind == WordTag::DeletedRow && blocks.back().kind == "tr") blocks.back().deleted = true;
        if (kind == WordTag::Deletion) equation.deleted();
        if (kind == WordTag::Word && (tag.local == "footnoteReference" || tag.local == "endnoteReference")) {
            if (tag.closing || root != "document" || blocks.back().kind != "p") continue;
            // A tracked deletion marks the row, not its contents. Leave the
            // note for its first visible reference, including in a nested cell.
            if (std::any_of(blocks.begin(), blocks.end(), [](const Block& b) { return b.deleted; })) continue;
            std::string line = notes.take(tag.local == "footnoteReference" ? "footnote" : "endnote", id);
            budget.parsed(line.size());
            blocks.back().appendBlock(blocks.back().after, std::move(line));
            continue;
        }
        // Inserted runs can contain ordinary Word text inside an equation.
        if (blocks.back().kind == "p" && (kind == WordTag::Math || (kind == WordTag::Word && equation.active()))) {
            if (tag.local == "t" && !tag.selfClosing && !tag.closing) {
                std::string text;
                XmlTag close;
                if (!nextXmlTag(xml, pos, close, &text) || !close.closing || elements.read(close) != kind) invalid();
                pos = close.end;
                equation.text(decodeXmlEntities(text), budget);
            } else if (kind == WordTag::Math) {
                equation.consume(tag, std::move(mathValue), budget, blocks.back().text);
            }
            continue;
        }
        if (kind != WordTag::Word || equation.active()) continue;
        const bool note = (root == "footnotes" || root == "endnotes") &&
                          (tag.local == "footnote" || tag.local == "endnote");
        if (note || tag.local == "p" || tag.local == "tr" || tag.local == "tc" || tag.local == "txbxContent") {
            if (!tag.closing) {
                if (blocks.size() >= 128) invalid();
                blocks.push_back({tag.local, {}, tag.local == "tc" ? ' ' : blocks.back().separator});
                if (note && !id.empty() && tag.local == root.substr(0, root.size() - 1))
                    blocks.back().noteKey = std::string(tag.local) + " " + id;
                if (!tag.selfClosing) continue;
            }
            if (blocks.size() == 1 || blocks.back().kind != tag.local) invalid();
            auto part = std::move(blocks.back());
            blocks.pop_back();
            auto& parent = blocks.back();
            budget.parsed(part.text.size() + part.after.size());
            if (note) {
                if (part.noteKey.empty()) continue;
                // On one line, so that it stays apart from the text and in its table row.
                std::istringstream words(part.text);
                std::string line;
                for (std::string word; words >> word;) line += (line.empty() ? "" : " ") + word;
                budget.parsed(sizeof(decltype(notes.text)::value_type) + part.noteKey.size());
                const auto inserted = notes.text.emplace(std::move(part.noteKey), std::move(line));
                if (!inserted.second) inserted.first->second = "[not readable: more than one note has this id]";
            } else if (part.kind == "tc") {
                if (parent.kind != "tr") invalid();
                part.text = cellOnOneLine(part.text);
                if (parent.hasCell) parent.text += " | ";
                parent.hasCell = true;
                parent.hasText = parent.hasText || !part.text.empty();
                parent.text += part.text;
            } else {
                if (part.kind == "tr" && (part.deleted || !part.hasText)) continue;
                if (part.kind == "p") {
                    part.text = detail::trim(part.text);
                    part.appendBlock(part.text, std::move(part.after));
                }
                // Keep the runs on either side of a drawing together. A nested
                // paragraph without a text box is still inline content.
                if (parent.kind == "p" && part.kind != "txbxContent") parent.text += part.text;
                else parent.appendBlock(parent.kind == "p" ? parent.after : parent.text, std::move(part.text));
            }
            continue;
        }
        if (tag.closing || blocks.back().kind != "p") continue;
        auto& out = blocks.back().text;
        if (tag.local == "t" && !tag.selfClosing) {
            std::string text;
            XmlTag close;
            if (!nextXmlTag(xml, pos, close, &text) || !close.closing || elements.read(close) != kind) invalid();
            pos = close.end;
            out += decodeXmlEntities(text);
        } else if (tag.local == "tab" || tag.local == "ptab") {
            out += '\t';
        } else if (tag.local == "noBreakHyphen") {
            out += '-';
        } else if (tag.local == "br" || tag.local == "cr") {
            out += '\n';
        }
    }
    if (blocks.size() != 1 || !elements.complete()) invalid();
    return std::move(blocks.front().text);
}

bool wordRelationship(const OoxmlRel& rel, std::string_view kind) {
    const std::string_view type = rel.type;
    const auto slash = type.rfind('/');
    return slash != std::string_view::npos && type.substr(slash + 1) == kind &&
           (type.substr(0, slash) == kWordRels || type.substr(0, slash) == kStrictWordRels);
}

// The notes `document` refers to. A notes part that can't be read costs its notes, never the document:
// each reference to it then says so, beside the sentence the note belongs to.
WordNotes readWordNotes(ZipArchive& zip, std::string_view document, const std::string& name,
                        const std::optional<std::vector<OoxmlRel>>& rels) {
    WordNotes notes;
    for (const std::string kind : {"footnote", "endnote"}) {
        if (document.find(kind + "Reference") == std::string_view::npos) continue;
        const std::string part = "the file's " + kind + "s part ";
        std::string& problem = notes.problem[kind];
        problem = part + (rels ? "is missing" : "is damaged or too large");
        if (!rels) continue;
        try {
            const auto rel = std::find_if(rels->begin(), rels->end(), [&](const OoxmlRel& r) {
                return wordRelationship(r, kind + "s");
            });
            const std::string entry = rel == rels->end() ? "" : zip.resolve(rel->target);
            if (entry.empty()) continue;
            problem = part + "is damaged or too large";
            WordNotes read;
            OfficeBudget budget("Word", name);  // its own: notes never use up the document's
            wordPartText(zip.readEntry(entry), kind + "s", read, budget, name);
            notes.text.merge(read.text);
            problem = part + "doesn't contain it";
        } catch (const std::exception&) {
            problem = part + "is damaged or too large";
        }
    }
    return notes;
}

// A scan with only page numbers still has no readable text.
bool hasWordPageText(const std::string& value) {
    static const std::regex number(R"((?:page )?[0-9]{1,4}(?: ?(?:of|/) ?[0-9]{1,4})?)", std::regex::icase);
    std::istringstream lines(value);
    for (std::string line; std::getline(lines, line);) {
        const auto normalized = cellOnOneLine(line);
        if (!normalized.empty() && !std::regex_match(normalized, number)) return true;
    }
    return false;
}

// Keep paragraphs, their notes and nested table cells in document order, as in docx_utils.py.
std::string docxText(const std::string& path, bool bodyOnly) {
    ZipArchive zip(path, "Word", ".docx");
    const auto name = fs::u8path(path).filename().u8string();
    const std::string entry = zip.resolve("word/document.xml");
    if (entry.empty()) throw std::runtime_error("Can't read Word file " + name + ": it is not a valid .docx file.");
    const std::string xml = zip.readEntry(entry);  // before the notes, which may be larger than the reader allows
    std::optional<std::vector<OoxmlRel>> rels(std::in_place);
    const auto links = zip.resolve("word/_rels/document.xml.rels");
    if (!links.empty() && xml.find("Reference") != std::string::npos) {
        try {
            rels = parseRelationships(zip.readEntry(links), "word/");
        } catch (const std::runtime_error&) {
            rels.reset();  // Warn at each affected reference, as for a damaged part.
        }
    }
    WordNotes notes = readWordNotes(zip, xml, name, rels);
    OfficeBudget budget("Word", name);
    std::vector<WordPageRef> refs;
    std::string text = wordPartText(xml, "document", notes, budget, name, bodyOnly ? nullptr : &refs);
    budget.text(text.size());
    if (refs.empty()) return text;
    bool hasText = !text.empty();

    std::map<std::string_view, const OoxmlRel*> byId;
    if (rels) {
        for (const auto& rel : *rels) byId.emplace(rel.id, &rel);
    }
    std::string result;
    const auto append = [&](std::string_view label, const std::string& value) {
        if (value.empty()) return;
        budget.text(label.size() + (result.empty() ? 0 : 1));
        if (!result.empty()) result += '\n';
        result += label;
        result += value;
    };
    const auto appendPageParts = [&](bool header) {
        const std::string kind = header ? "header" : "footer";
        const std::string warning = "[not readable: the file's " + kind + " part is ";
        std::set<std::string_view> seenIds;
        std::set<std::string> seenParts;
        for (const auto& ref : refs) {
            if (ref.header != header || !seenIds.insert(ref.id).second) continue;
            const auto link = byId.find(ref.id);
            std::string target;
            if (link != byId.end() && wordRelationship(*link->second, kind)) target = link->second->target;
            const auto member = zip.resolve(target);
            // Different relationship IDs can name the same archive member.
            if (!target.empty() && !seenParts.insert(member.empty() ? target : member).second) continue;
            std::string value;
            if (member.empty()) {
                value = warning + (rels ? "missing]" : "damaged or too large]");
            } else {
                try {
                    value = wordPartText(zip.readEntry(member), header ? "hdr" : "ftr", notes, budget, name);
                    if (!hasText) hasText = hasWordPageText(value);
                } catch (const std::runtime_error&) {
                    value = warning + "damaged or too large]";
                }
            }
            budget.text(value.size());
            append(header ? "Header: " : "Footer: ", value);
        }
    };
    appendPageParts(true);
    append("", text);
    appendPageParts(false);
    if (!hasText) return {};
    return result;
}

constexpr std::uintmax_t kMaxTextBytes = std::uintmax_t{1} << 20;

// EPUB stores the order of chapters in its package, not in the order of ZIP
// entries. Only read members of this archive. Never resolve a URI on disk or
// through the network, and never use the Office reader's case-folded lookup.
std::string epubMember(const std::string& base, std::string href) {
    const auto end = href.find_first_of("?#");
    if (end != std::string::npos) href.resize(end);
    const auto invalid = [] { throw std::runtime_error("Invalid EPUB member path."); };
    if (href.empty() || href.size() > 4096) invalid();
    std::string path;
    const auto hex = [](unsigned char c) -> int {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        return -1;
    };
    for (size_t i = 0; i < href.size(); ++i) {
        char c = href[i];
        if (c == '%') {
            if (i + 2 >= href.size()) invalid();
            const int hi = hex(href[i + 1]), lo = hex(href[i + 2]);
            if (hi < 0 || lo < 0) invalid();
            c = static_cast<char>(hi * 16 + lo);
            i += 2;
        }
        if (c == ':' || c == '\\' || static_cast<unsigned char>(c) < 32) invalid();
        path.push_back(c);
    }
    if (path.front() == '/') invalid();
    // Reject too many ".." segments instead of silently clamping to the root.
    const auto member = normalizeZipTarget(base, path, true);
    if (member.empty() || member.size() > 4096) invalid();
    return member;
}

std::vector<std::pair<int, std::string>> extractEpubChapters(const std::string& path) {
    ZipArchive book(path, "EPUB", ".epub");
    const auto metadata = [&](const std::string& member) {
        if (!book.contains(member)) throw std::runtime_error("EPUB package metadata is missing.");
        return book.readEntry(member, 1024u * 1024u);
    };
    const auto container = metadata("META-INF/container.xml");
    XmlTag tag;
    std::string package;
    for (size_t pos = 0; nextXmlTag(container, pos, tag); pos = tag.end) {
        if (!tag.closing && tag.local == "rootfile") {
            package = epubMember("", extractXmlAttr(tag.attrs, "full-path"));
            break;
        }
    }
    const auto opf = metadata(package);
    const std::string base = package.substr(0, package.find_last_of('/') + 1);
    struct Item {
        std::string href;
        bool xhtml;
    };
    std::map<std::string, Item> manifest;
    std::vector<std::string> spine;
    bool inManifest = false, inSpine = false;
    for (size_t pos = 0; nextXmlTag(opf, pos, tag); pos = tag.end) {
        if (tag.local == "manifest") inManifest = !tag.closing && !tag.selfClosing;
        if (tag.local == "spine") inSpine = !tag.closing && !tag.selfClosing;
        if (tag.closing) continue;
        if (inManifest && tag.local == "item") {
            const auto id = extractXmlAttr(tag.attrs, "id");
            const auto type = extractXmlAttr(tag.attrs, "media-type");
            const bool text = type == "application/xhtml+xml" || type == "text/html";
            const auto href = text ? extractXmlAttr(tag.attrs, "href") : "";
            if (id.empty() || (text && href.empty()) ||
                !manifest.emplace(id, Item{href, type == "application/xhtml+xml"}).second)
                throw std::runtime_error("Invalid EPUB manifest entry.");
        }
        if (inSpine && tag.local == "itemref") {
            spine.push_back(extractXmlAttr(tag.attrs, "idref"));
            if (spine.size() > kMaxZipEntries) throw std::runtime_error("Too many EPUB chapters.");
        }
    }

    // Some books mark only a font as encrypted. Refuse encrypted chapters
    // explicitly, without attempting to interpret their bytes as text.
    std::set<std::string> encrypted;
    if (book.contains("META-INF/encryption.xml")) {
        const auto xml = metadata("META-INF/encryption.xml");
        for (size_t pos = 0; nextXmlTag(xml, pos, tag); pos = tag.end) {
            if (tag.closing || tag.local != "CipherReference") continue;
            encrypted.insert(epubMember("", extractXmlAttr(tag.attrs, "URI")));
        }
    }
    std::set<std::string> seen;
    std::vector<std::pair<int, std::string>> chapters;
    size_t left = 16u * 1024u * 1024u;  // Same cumulative chapter markup limit as the Python reader.
    size_t tagsLeft = 400000;
    for (const auto& id : spine) {
        const auto item = manifest.find(id);
        if (item == manifest.end()) throw std::runtime_error("EPUB chapter is missing from the manifest.");
        if (item->second.href.empty()) continue;
        const auto member = epubMember(base, item->second.href);
        if (!seen.insert(member).second) continue;
        if (encrypted.count(member)) throw std::runtime_error("Cannot read encrypted EPUB chapters.");
        if (!book.contains(member)) throw std::runtime_error("A chapter listed in the EPUB is missing.");
        auto markup = book.readEntry(member, left, true);
        left -= markup.size();
        if (markup.rfind("\xEF\xBB\xBF", 0) == 0) markup.erase(0, 3);
        const size_t tags = static_cast<size_t>(std::count(markup.begin(), markup.end(), '<'));
        if (tags > tagsLeft) throw std::runtime_error("Too many tags in the EPUB chapters.");
        tagsLeft -= tags;
        // In HTML a script can contain literal '<' characters. Only the
        // XHTML media type has XML quoting and self-closing element rules.
        auto text = detail::trim(detail::htmlPageText(markup, item->second.xhtml));
        if (!text.empty()) chapters.emplace_back(static_cast<int>(chapters.size()) + 1, std::move(text));
    }
    if (chapters.empty()) throw std::runtime_error("The EPUB contains no readable text chapters.");
    return chapters;
}

struct SkippedFiles {
    size_t ignored = 0;
    size_t inSkippedFolder = 0;
    size_t tooLarge = 0;
    std::set<std::string> folders;

    size_t total() const { return ignored + inSkippedFolder + tooLarge; }

    std::string summary() const {
        std::vector<std::string> parts;
        if (ignored) parts.push_back(std::to_string(ignored) + " ignored by .gitignore");
        if (inSkippedFolder) {
            std::string names;
            for (const auto& f : folders) names += (names.empty() ? "" : ", ") + f;
            parts.push_back(std::to_string(inSkippedFolder) + " in a skipped folder (" + names + ")");
        }
        if (tooLarge) {
            parts.push_back(std::to_string(tooLarge) + " too large (text over 1 MB, documents over " +
                            std::to_string(kMaxExtractBytes >> 20) + " MB)");
        }
        std::string out;
        for (const auto& part : parts) out += (out.empty() ? "" : ", ") + part;
        return out;
    }

    json toJson() const {
        json folderNames = json::array();
        for (const auto& f : folders) folderNames.push_back(f);
        return {{"ignored_by_gitignore", ignored}, {"in_skipped_folder", inSkippedFolder},
                {"too_large", tooLarge}, {"skipped_folders", folderNames}};
    }
};

bool indexableExtension(const fs::path& p, bool withDocuments, bool* document = nullptr) {
    const std::string ext = lowerExt(p.u8string());
    const auto name = detail::lowerAscii(p.filename().u8string());
    if (ext == ".env" || name == ".env" || name.rfind(".env.", 0) == 0) return false;
    const bool doc = withDocuments &&
                     (ext == ".pdf" || ext == ".docx" || ext == ".xlsx" || ext == ".pptx" || ext == ".epub");
    if (document) *document = doc;
    // Keep tables and structured data within the document scope. Code
    // indexing must not start sweeping them up as a side effect.
    return doc || isSupportedExtension(ext) ||
           (withDocuments && (ext == ".mdx" || ext == ".csv" || ext == ".tsv" || ext == ".json"));
}

size_t countIndexableUnder(const fs::path& dir, bool withDocuments) {
    std::error_code ec;
    size_t n = 0;
    fs::recursive_directory_iterator it(dir, fs::directory_options::skip_permission_denied, ec), end;
    for (; it != end && !ec; it.increment(ec)) {
        if (it->is_regular_file(ec) && indexableExtension(it->path(), withDocuments)) ++n;
    }
    return n;
}

// A folder link (a symlink, or a Windows junction) is never walked into, wherever it leads;
// any other folder only when it resolves under @p rootReal.
bool walkInto(const fs::directory_entry& entry, const fs::path& rootReal) {
    std::error_code ec;
    const fs::file_status st = entry.symlink_status(ec);
    if (ec || fs::is_symlink(st)) return false;
#ifdef _MSC_VER
    if (st.type() == fs::file_type::junction) return false;
#endif
    if (rootReal.empty()) return false;
    const fs::path real = fs::canonical(entry.path(), ec);
    if (ec) return false;
    const fs::path rel = real.lexically_relative(rootReal);
    return !rel.empty() && *rel.begin() != fs::path("..");
}

// Files worth indexing under root: skips VCS/build folders, ignored paths, unreadable folders and
// folder links.
std::vector<std::string> indexableFiles(const std::string& root, bool withDocuments,
                                        SkippedFiles* skipped = nullptr, bool recursive = true,
                                        const std::function<bool()>& stopScan = {}) {
    static const std::set<std::string> skipDirs = {
        ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", "build", "dist",
        "target", ".tox", ".mypy_cache", ".pytest_cache", ".next", ".gradle", "out"};
    if (isUndoStore(root)) throw std::runtime_error("GAIA's undo copies are never indexed.");
    const GitignoreMatcher ignore = GitignoreMatcher::forDirectory(root);
    std::error_code ec;
    std::vector<std::string> files;
    std::error_code rootEc;
    fs::path rootReal = fs::canonical(fs::u8path(root), rootEc);
    if (rootEc) rootReal.clear();
    size_t visited = 0;
    fs::recursive_directory_iterator it(fs::u8path(root), fs::directory_options::skip_permission_denied, ec), end;
    for (; it != end && !ec; it.increment(ec)) {
        if (stopScan && ++visited % 256 == 0 && stopScan()) break;
        const fs::path& p = it->path();
        const bool dir = it->is_directory(ec);
        if (dir && (!recursive || !walkInto(*it, rootReal))) {
            it.disable_recursion_pending();
            continue;
        }
        if (dir && p.filename() == "snapshots" && isUndoStore(p.u8string())) {
            it.disable_recursion_pending();
            continue;
        }
        const bool skipDir = dir && skipDirs.count(p.filename().u8string()) != 0;
        if (skipDir || (dir && ignore.isIgnored(p.u8string(), true))) {
            it.disable_recursion_pending();
            if (skipped) {
                const size_t n = countIndexableUnder(p, withDocuments);
                (skipDir ? skipped->inSkippedFolder : skipped->ignored) += n;
                if (skipDir && n != 0) skipped->folders.insert(p.filename().u8string());
            }
            continue;
        }
        if (dir || !it->is_regular_file(ec)) continue;
        // A link can lead out of the folder the user granted.
        if (it->is_symlink(ec)) continue;
        bool document = false;
        if (!indexableExtension(p, withDocuments, &document)) continue;
        if (ignore.isIgnored(p.u8string(), false)) {
            if (skipped) ++skipped->ignored;
            continue;
        }
        if (it->file_size(ec) > (document ? std::uintmax_t{kMaxExtractBytes} : kMaxTextBytes)) {
            if (skipped) ++skipped->tooLarge;
            continue;
        }
        files.push_back(p.u8string());
    }
    return files;
}

const char* unsupportedDocumentFormat(const std::string& ext) {
    static const std::map<std::string, const char*> kFormats = {
        {".xlsm", "Excel"},          {".xlsb", "Excel"},
        {".xls", "Excel"},           {".pptm", "PowerPoint"},
        {".ppt", "PowerPoint"},      {".doc", "legacy Word"},
        {".ods", "OpenDocument spreadsheet"},
        {".odp", "OpenDocument presentation"},
        {".odt", "OpenDocument text"},
        {".pages", "Pages"},
        {".numbers", "Numbers"},     {".key", "Keynote"},
    };
    auto it = kFormats.find(ext);
    return it == kFormats.end() ? nullptr : it->second;
}

}  // namespace

std::string MissingDocumentReader::remedy(const std::string& file, const std::string& program) {
    return "Can't read PDF " + file + ": this agent reads PDFs with " + program +
           ", which is not installed on this PC. Install poppler (it provides " + program +
#ifdef _WIN32
           ") and attach the file again, or switch to "
#else
           "; on Debian or Ubuntu: sudo apt install poppler-utils) and attach the file again, or switch to "
#endif
           "Full-featured (gaiapy), which reads PDFs itself (Settings > Models in the GAIA app, "
           "--agent-program gaiapy in the terminal).";
}

MissingDocumentReader::MissingDocumentReader(const std::string& path, std::string program_)
    : std::runtime_error(remedy(path, program_) +
                         " Tell the user exactly this; other ways of reading the PDF will not work here."),
      program(std::move(program_)) {}

DocumentIndex::DocumentIndex(EmbedFunction embed, std::string embeddingModel,
                             ChunkingConfig chunking, bool retainText)
    : embed_(std::move(embed)), embeddingModel_(std::move(embeddingModel)), chunking_(chunking),
      retainText_(retainText) {
    if (embed_) {
        VectorIndexOptions o;
        o.metric = Metric::InnerProduct;
        o.normalizeOnAdd = true;
        o.embeddingModel = embeddingModel_;
        vectors_ = std::make_unique<VectorIndex>(o);
    }
}

std::vector<std::pair<int, std::string>> DocumentIndex::extractPages(const std::string& path,
                                                                    std::vector<int>* withoutText,
                                                                    bool docxBodyOnly) {
    return extractPages(path, withoutText, docxBodyOnly, nullptr);
}

std::vector<std::pair<int, std::string>> DocumentIndex::extractPages(const std::string& path,
                                                                    std::vector<int>* withoutText,
                                                                    bool docxBodyOnly,
                                                                    std::vector<int>* damaged,
                                                                    std::vector<int>* partlyRead) {
    std::error_code ec;
    if (!fs::is_regular_file(fs::u8path(path), ec)) throw std::runtime_error("No such file: " + path);
    const std::string ext = lowerExt(path);
    std::vector<std::pair<int, std::string>> pages;
    if (ext == ".pdf") {
        const ShellSafePath safe(path);
        constexpr int timeoutMs = detail::kPdfReaderTimeoutMinutes * 60000;
        // Git for Windows ships Xpdf, which defaults to Latin-1.
        const std::string args = " -layout -enc UTF-8 " + detail::shellQuote(safe.str()) + " -";
#ifdef _WIN32
        // By full path: cmd.exe would run a pdftotext.bat in the working folder first.
        const std::string pdftotext = findProgramOnPath("pdftotext");
        ProcessResult r;
        bool noPdftotext = pdftotext.empty();
        if (!noPdftotext) {
            // cmd /c drops the first and last quote of a line that starts with one, so the line gets an extra pair.
            const std::string extract = "\"\"" + pdftotext + "\"" + args + "\"";
            r = ProcessRunner::run(extract, timeoutMs, "", {}, kMaxExtractBytes);
        }
#else
        ProcessResult r = ProcessRunner::run("pdftotext" + args, timeoutMs, "", {}, kMaxExtractBytes);
        bool noPdftotext = r.exitCode == 127;
#endif
        const char* reader = "pdftotext";
#ifdef _WIN32
        const std::string program = pdftotext;
#else
        std::string program;
        if (!noPdftotext && r.exitCode != 0) {
            program = detail::trim(ProcessRunner::run("command -v pdftotext", 5000).stdout_output);
        }
#endif
#ifdef __APPLE__
        // No poppler on a stock Mac: the system's own PDF reader, one form feed after each page.
        if (noPdftotext) {
            r = ProcessRunner::run("/usr/bin/osascript -l JavaScript -e " + detail::shellQuote(kPdfKitScript) + " " +
                                       detail::shellQuote(path),
                                   timeoutMs, "", {}, kMaxExtractBytes);
            reader = "the macOS PDF reader";
            noPdftotext = false;
        }
#endif
        std::vector<int> unread;
        if (noPdftotext) {
            // No reader program on this PC (a clean Windows or Linux): GAIA's own.
            r = ProcessResult{};
            r.stdout_output = builtinPdfText(path, damaged ? &unread : nullptr, partlyRead);
            r.exitCode = 0;
        }
        if (r.cancelled || r.timedOut || r.exitCode != 0) {
            throw std::runtime_error("Can't read PDF " + fs::u8path(path).filename().u8string() + ": " +
                                     detail::pdfReaderError(reader, r, program));
        }
        if (r.stdout_output.size() >= kMaxExtractBytes) {
            throw std::runtime_error("PDF " + path + " has more than " +
                                     std::to_string(kMaxExtractBytes >> 20) +
                                     " MB of text; split it before indexing.");
        }
        size_t start = 0;
        int page = 1;
        const std::string t = tidyPdfText(r.stdout_output);
        while (start <= t.size()) {
            size_t ff = t.find('\f', start);
            const std::string body = t.substr(start, ff == std::string::npos ? std::string::npos : ff - start);
            if (body.find_first_not_of(" \t\r\n") != std::string::npos) {
                pages.emplace_back(page, body);
            } else if (withoutText && ff != std::string::npos && !std::binary_search(unread.begin(), unread.end(), page)) {
                withoutText->push_back(page);  // each page ends in a form feed; what follows the last is no page
            }
            if (ff == std::string::npos) break;
            start = ff + 1;
            ++page;
        }
        if (pages.empty() && !unread.empty()) {
            throw std::runtime_error("Can't read PDF " + path + ": " + detail::damagedPagesText(unread) +
                                     ", and the other pages have no text.");
        }
        if (damaged) *damaged = std::move(unread);
        if (pages.empty()) {
            throw std::runtime_error("PDF " + path +
                                     " has no text layer (scanned pages?). Read it with an OCR "
                                     "or vision tool instead.");
        }
        return pages;
    }
    if (ext == ".docx") {
        pages.emplace_back(0, docxText(path, docxBodyOnly));
        return pages;
    }
    if (ext == ".xlsx") {
        return extractXlsxPages(path);
    }
    if (ext == ".pptx") {
        return extractPptxPages(path);
    }
    if (ext == ".epub" && !isSupportedExtension(ext)) return extractEpubChapters(path);
    // A reader the app registered for one of these formats still wins.
    if (const char* format = isSupportedExtension(ext) ? nullptr : unsupportedDocumentFormat(ext)) {
        const std::string name = fs::u8path(path).filename().u8string();
        throw std::runtime_error(
            "Can't index " + name + ": " + format + " (" + ext +
            ") files aren't supported for automatic indexing. Supported formats are PDF, Word (.docx), "
            "Excel (.xlsx), PowerPoint (.pptx), EPUB, and plain text or code files.");
    }
    try {
        ExtractedText e = isSupportedExtension(ext) ? extractFile(path) : extractPlainTextFile(path);
        // Mask the whole document before splitting a name from its value or
        // handing text to an embedding server. Keep in sync with SETTINGS_EXTENSIONS.
        static const std::set<std::string> settings = {
            ".cfg", ".conf", ".env", ".ini", ".properties", ".toml", ".yaml", ".yml"};
        if (settings.count(ext) || detail::lowerAscii(fs::path(path).filename().string()) == ".env") {
            e.text = redactConfigSecrets(e.text);
        }
        pages.emplace_back(0, std::move(e.text));
        return pages;
    } catch (const std::runtime_error& e) {
        // Chunking's generic binary error names the C++ SDK hook; keep user-facing tool output plain.
        if (std::string(e.what()).find("registerExtractor") != std::string::npos) {
            const std::string name = fs::u8path(path).filename().u8string();
            throw std::runtime_error(
                "Can't index " + name + ": binary files aren't supported for automatic indexing. "
                "Supported formats are PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx), EPUB, "
                "and plain text or code files.");
        }
        throw;
    }
}

namespace {

struct FoldRange { char32_t first, last; int delta; };
struct FoldExpansion { char32_t code; const char* text; };
#include "document_folds.inc"

// Fold a single scalar using the same compatibility mappings and digit/letter
// variants as gaia.rag.normalize. Never rewrite the original cited passage.
template<size_t N, size_t M>
std::string foldText(const std::string& input, const FoldRange (&ranges)[N],
                     const FoldExpansion (&expansions)[M], bool lowercase) {
    std::string out;
    out.reserve(input.size());
    for (size_t i = 0; i < input.size();) {
        const auto c = static_cast<unsigned char>(input[i]);
        if (c < 128) {
            out.push_back(static_cast<char>(lowercase && c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c));
            ++i;
            continue;
        }
        const auto [cp, length] = decodeUtf8At(input, i);
        if (!length) {
            out.push_back(input[i++]);
            continue;
        }
        i += length;
        const auto r = std::lower_bound(ranges, ranges + N, cp,
            [](const FoldRange& row, char32_t code) { return row.last < code; });
        if (r != ranges + N && r->first <= cp) {
            detail::appendUtf8(out, static_cast<uint32_t>(static_cast<int>(cp) + r->delta));
            continue;
        }
        const auto e = std::lower_bound(expansions, expansions + M, cp,
            [](const FoldExpansion& row, char32_t code) { return row.code < code; });
        if (e != expansions + M && e->code == cp) out += e->text;
        else out.append(input, i - length, length);
    }
    return out;
}

std::string searchForm(const std::string& input) {
    return foldText(input, kSearchRanges, kSearchExpansions, false);
}

std::string searchLower(const std::string& input) {
    return foldText(searchForm(input), kLowerRanges, kLowerExpansions, true);
}

}  // namespace

std::string detail::searchFold(const std::string& text) { return searchLower(text); }

namespace {

// Match RAGToolsMixin's search keys. Only the original question contributes
// keyword matches: "definition" and "guide" are hints for semantic retrieval.
std::vector<std::string> documentSearchKeys(const std::string& question) {
    static const std::set<std::string> stop = {
        "what", "how", "when", "where", "who", "why", "is", "are", "was", "were", "the", "a",
        "an", "and", "or", "but", "in", "on", "at", "to", "for", "of", "with", "by", "from",
        "about", "can", "could", "would", "should", "do", "does", "did", "tell", "me", "you"};
    std::vector<std::string> keys{searchForm(question)};
    const auto lower = searchLower(question);
    std::istringstream words(lower);
    std::string keywords;
    for (std::string word; words >> word;) {
        if (stop.count(word)) continue;
        // Count UTF-8 code points, not bytes.
        if (std::count_if(word.begin(), word.end(), [](unsigned char c) { return (c & 0xc0) != 0x80; }) <= 2)
            continue;
        constexpr auto punctuation = "?,.:;!";
        const auto first = word.find_first_not_of(punctuation);
        if (first == std::string::npos) continue;
        if (!keywords.empty()) keywords += ' ';
        keywords += word.substr(first, word.find_last_not_of(punctuation) - first + 1);
    }
    if (!keywords.empty() && keywords != keys.front()) keys.push_back(std::move(keywords));
    const bool definition = lower.rfind("what is ", 0) == 0;
    if (definition || lower.rfind("how to ", 0) == 0) {
        auto topic = detail::trim(keys.front().substr(definition ? 8 : 7));
        const auto first = topic.find_first_not_of('?');
        if (first != std::string::npos) {
            topic = detail::trim(topic.substr(first, topic.find_last_not_of('?') - first + 1));
            if (!topic.empty()) {
                keys.push_back(topic + (definition ? " definition" : " steps"));
                keys.push_back(topic + (definition ? " explanation" : " guide"));
            }
        }
    }
    return keys;
}

// Match the Python retrieval budgets in rag_tools.py. Count only passages in
// scope, so another file cannot change an exact-file query's result limit.
constexpr size_t kPassageCharacters = 2000;
constexpr size_t kLargestPassageLimit = 25;
size_t passageLimit(size_t count) {
    if (count > 200) return kLargestPassageLimit;
    if (count > 100) return 20;
    if (count > 50) return 10;
    return 5;
}

// Keep the strongest passage from each file even when one long document
// dominates the global ranking. A view is valid while the index lock is held.
struct PassageCoverage {
    std::map<std::string_view, std::pair<double, size_t>> leaders;

    void consider(const DocumentChunk& chunk, size_t index, double score) {
        auto [it, inserted] = leaders.try_emplace(chunk.file, score, index);
        if (!inserted && score > it->second.first) it->second = {score, index};
    }

    void append(std::vector<DocumentHit>& hits, const std::vector<DocumentChunk>& chunks,
                size_t limit, size_t depth, double rankOffset) {
        if (hits.empty() || leaders.size() < 2) return;
        for (const auto& hit : hits) leaders.erase(hit.chunk.file);
        std::vector<std::pair<double, size_t>> candidates;
        for (const auto& entry : leaders) candidates.push_back(entry.second);
        const size_t extra = std::min(limit / 2, candidates.size());
        std::partial_sort(candidates.begin(), candidates.begin() + extra, candidates.end(),
                          [](const auto& a, const auto& b) {
                              return a.first != b.first ? a.first > b.first : a.second < b.second;
                          });
        for (size_t i = 0; i < extra; ++i) {
            const double score = std::min(hits.back().score, 1.0 / (rankOffset + depth + i + 1));
            hits.push_back({chunks[candidates[i].second], score});
        }
    }
};

// The old evaluate_retrieval heuristic measures word overlap, not factual accuracy.
// Only use passages actually returned to the caller, without filenames or hidden hits.
constexpr const char* kNoTextNote =
    "The pages in pages_without_text hold no text, so they are blank or scanned images and were not searched. Tell "
    "the user when their question may depend on those pages.";
constexpr const char* kNotInTextNote =
    "All of the indexed text was searched and this exact text is not in it. Don't search for it again. If another "
    "common word for it is missing too, say the documents don't state it.";
constexpr const char* kNotInFileNote =
    "This exact text is not in the file you named. Don't search that file for it again. The other indexed files were "
    "not searched.";
constexpr const char* kDamagedNote =
    "The pages in pages_damaged are damaged in the file, so they could not be read and were not searched. They are not "
    "blank. Tell the user which pages are missing when their question may depend on them.";
constexpr const char* kPartlyReadNote =
    "The pages in pages_partly_read are damaged in the file, so some of their text could not be read and was not "
    "searched. When an answer or a total may depend on one of them, tell the user it may be incomplete.";

void addNote(json& out, const char* note) {
    out["note"] = out.contains("note") ? out.value("note", "") + " " + note : note;
}

// A phrase that wraps onto the next line of a page is still that phrase.
std::string phraseForm(const std::string& text) {
    std::string out;
    bool gap = false;
    for (const char c : searchLower(text)) {
        if (c == ' ' || (c >= '\t' && c <= '\r')) {
            gap = true;
            continue;
        }
        if (gap && !out.empty()) out += ' ';
        gap = false;
        out += c;
    }
    return out;
}

json retrievalResult(const json& args, const std::string& mode, json results) {
    json response = {{"status", "success"}, {"retrieval", mode}};
    if (args.value("evaluate", false)) {
        auto words = [](const std::string& s) {
            std::istringstream stream(searchLower(s));
            std::set<std::string> unique;
            for (std::string word; stream >> word;) unique.insert(word);
            return unique;
        };
        const auto question = words(args.at("query").get_ref<const std::string&>());
        std::string passages;
        for (const auto& item : results) {
            if (!passages.empty()) passages += '\n';
            passages += item.at("text").get_ref<const std::string&>();
        }
        const auto found = words(passages);
        size_t matched = 0;
        for (const auto& word : question) matched += found.count(word);
        const double overlap = question.empty() ? 0.0 : static_cast<double>(matched) / question.size();
        const auto first = passages.find_first_not_of(" \t\n\r\f\v");
        const auto last = passages.find_last_not_of(" \t\n\r\f\v");
        size_t characters = 0;
        for (size_t i = first; i < passages.size() && i <= last && characters <= 50; ++i) {
            if ((passages[i] & 0xc0) != 0x80) ++characters;
        }
        const bool sufficient = characters > 50 && overlap > 0.3;
        response["evaluation"] = {
            {"method", "keyword overlap only, does not verify the answer"},
            {"keyword_overlap", std::round(overlap * 100) / 100},
            {"sufficient", sufficient},
            {"confidence", !sufficient ? "low" : overlap > 0.5 ? "high" : "medium"},
            {"recommendation", sufficient ? "Check the passages for evidence before answering."
                                          : "Try an exact_file filter, a literal search or different terms."}};
    }
    response["results"] = std::move(results);
    return response;
}

bool matchesDocument(const std::string& path, const std::string& filter, bool exact) {
    return exact ? path == filter : filter.empty() || path.find(filter) != std::string::npos;
}

// Turns a name or path as a model writes it into one the index stores: "docs/a.pdf" for "C:\\work\\docs\\a.pdf".
// Returns what to tell the model when it fits no indexed document, or more than one that exact_file could mean.
std::string resolveDocument(const std::map<std::string, size_t>& indexed, std::string& filter, bool& exact) {
    if (filter.empty() || indexed.empty()) return "";
    const auto form = [](std::string s) {
        std::replace(s.begin(), s.end(), '\\', '/');
        s = detail::lowerAscii(std::move(s));
        while (s.rfind("./", 0) == 0) s.erase(0, 2);
        return s;
    };
    const std::string wanted = form(filter);
    std::vector<std::string> fits;
    std::string all;
    size_t listed = 0;
    for (const auto& [path, chunks] : indexed) {
        if (matchesDocument(path, filter, exact)) return "";
        const std::string stored = form(path), tail = "/" + wanted;
        const bool ends = stored.size() > tail.size() && stored.compare(stored.size() - tail.size(), tail.size(), tail) == 0;
        if (stored == wanted || ends || (!exact && stored.find(wanted) != std::string::npos)) fits.push_back(path);
        if (listed++ < 10) all += "\n" + path;
    }
    if (fits.size() == 1) {
        filter = fits.front();
        exact = true;
        return "";
    }
    if (!fits.empty()) {
        std::string which;
        for (size_t i = 0; i < std::min<size_t>(fits.size(), 10); ++i) which += "\n" + fits[i];
        return "Nothing was searched: several indexed documents fit " + filter + ". Use exact_file with one of:" + which;
    }
    if (listed > 10) all += "\n(" + std::to_string(listed - 10) + " more; list_indexed_documents names them all)";
    return "Nothing was searched: no indexed document fits " + filter +
           ". Index it with index_document first, or use one of these:" + all;
}


// Dashes, curly quotes, no-break spaces and the like split words, as their
// ASCII look-alikes do: "Moody’s" and "B–42" must match a typed "Moody's", "B-42".
bool unicodePunctuation(const std::string& s, size_t i) {
    const auto b = [&](size_t k) { return i + k < s.size() ? static_cast<unsigned char>(s[i + k]) : 0u; };
    const unsigned c0 = b(0);
    if (c0 == 0xC2) return b(1) >= 0xA0 && b(1) <= 0xBF;               // U+00A0-00BF
    if (c0 == 0xE2) return b(1) == 0x80 || b(1) == 0x81 ||              // U+2000-207F
                           (b(1) == 0x88 && b(2) == 0x92);              // U+2212 minus
    if (c0 == 0xE3) return b(1) == 0x80;                                // U+3000-303F
    if (c0 == 0xEF) return b(1) == 0xBF && b(2) == 0xBD;                // U+FFFD
    return false;
}

bool numericWord(const std::string& w) {
    bool digit = false;
    for (unsigned char c : w) {
        if (std::isdigit(c)) {
            digit = true;
        } else if (!std::strchr(".,-%()$", c) && c < 0x80) {
            return false;
        }
    }
    return digit;
}

std::vector<std::string> wordsIn(const std::string& line) {
    std::vector<std::string> words;
    std::istringstream in(line);
    for (std::string w; in >> w;) words.push_back(w);
    return words;
}

constexpr size_t kMaxTableHeading = 800;

// A table's title and column names: the lines above its first row of numbers,
// on a page that is mostly numbers. Empty for prose.
std::string tableHeading(const std::string& page) {
    size_t words = 0, numbers = 0;
    for (const auto& w : wordsIn(page)) {
        ++words;
        if (numericWord(w)) ++numbers;
    }
    if (words == 0 || numbers * 2 < words) return "";
    std::istringstream in(page);
    std::string heading;
    for (std::string line; std::getline(in, line);) {
        const auto lineWords = wordsIn(line);
        size_t n = 0;
        for (const auto& w : lineWords) n += numericWord(w) ? 1 : 0;
        if (lineWords.size() >= 3 && n * 5 >= lineWords.size() * 3) break;
        for (const auto& w : lineWords) heading += (heading.empty() ? "" : " ") + w;
        if (heading.size() > kMaxTableHeading) return "";
    }
    return heading;
}

}  // namespace

std::string DocumentIndex::tidyPdfText(const std::string& text) {
    std::string out;
    out.reserve(text.size());
    bool junk = false;
    for (size_t i = 0; i < text.size(); ++i) {
        const unsigned char c = static_cast<unsigned char>(text[i]);
        const bool replacement = text.compare(i, 3, "\xEF\xBF\xBD") == 0;
        const bool control = c < 0x20 && c != '\n' && c != '\t' && c != '\f' && c != '\r';
        if (replacement || control) {
            if (replacement) i += 2;
            if (!junk && !out.empty() && out.back() != ' ' && out.back() != '\n') out.push_back(' ');
            junk = true;
            continue;
        }
        if (junk && c == ' ' && !out.empty() && out.back() == ' ') continue;
        junk = false;
        out.push_back(static_cast<char>(c));
    }
    return out;
}

std::vector<std::string> DocumentIndex::tokens(const std::string& input) const {
    const auto text = searchLower(input);
    std::vector<std::string> out;
    std::string cur;
    for (size_t i = 0; i < text.size(); ++i) {
        const unsigned char c = static_cast<unsigned char>(text[i]);
        const size_t len = c < 0x80 ? 1 : c >= 0xF0 ? 4 : c >= 0xE0 ? 3 : c >= 0xC0 ? 2 : 1;
        if (std::isalnum(c) || (c >= 0x80 && !unicodePunctuation(text, i))) {
            if (c < 0x80) {
                cur.push_back(static_cast<char>(std::tolower(c)));
            } else {
                cur.append(text, i, len);
                i += len - 1;
            }
            continue;
        }
        if (c >= 0x80) i += len - 1;
        if (!cur.empty()) {
            out.push_back(std::move(cur));
            cur.clear();
        }
    }
    if (!cur.empty()) out.push_back(std::move(cur));
    return out;
}

bool DocumentIndex::FileLess::operator()(const std::string& a, const std::string& b) const {
#ifdef _WIN32
    return detail::lowerAscii(a) < detail::lowerAscii(b);
#else
    return a < b;
#endif
}

void DocumentIndex::removeFile(const std::string& path) {
    const std::string file = fs::absolute(fs::u8path(path)).lexically_normal().u8string();
    std::lock_guard<std::mutex> lock(mutex_);
    removeFileLocked(file);
}

void DocumentIndex::clear() {
    std::lock_guard<std::mutex> lock(mutex_);
    chunks_.clear();
    termFreq_.clear();
    lengths_.clear();
    terms_.clear();
    termText_.clear();
    freeTerms_.clear();
    lastUsed_.clear();
    extracts_.clear();
    pagesWithoutText_.clear();
    damagedPages_.clear();
    partlyReadPages_.clear();
    if (vectors_) vectors_->clear();
}

std::vector<DocumentIndex::TermCount> DocumentIndex::countTermsLocked(const std::vector<std::string>& toks) {
    std::unordered_map<std::string_view, uint32_t> counts;
    for (const auto& t : toks) ++counts[t];
    std::vector<TermCount> out;
    out.reserve(counts.size());
    for (const auto& [text, count] : counts) {
        const auto [it, added] = terms_.try_emplace(std::string(text));
        if (added) {
            if (freeTerms_.empty()) {
                it->second.id = static_cast<uint32_t>(termText_.size());
                termText_.push_back(&it->first);
            } else {
                it->second.id = freeTerms_.back();
                freeTerms_.pop_back();
                termText_[it->second.id] = &it->first;
            }
        }
        ++it->second.chunks;
        out.push_back({it->second.id, count});
    }
    std::sort(out.begin(), out.end(), [](const TermCount& a, const TermCount& b) { return a.term < b.term; });
    return out;
}

void DocumentIndex::removeFileLocked(const std::string& path) {
    // A file not yet indexed has nothing to move; scanning would make a fresh index quadratic.
    const auto found = lastUsed_.find(path);
    if (found == lastUsed_.end()) return;
    const std::string file = found->first;
    lastUsed_.erase(found);
    extracts_.erase(file);
    pagesWithoutText_.erase(file);
    damagedPages_.erase(file);
    partlyReadPages_.erase(file);
    std::vector<DocumentChunk> chunks;
    std::vector<std::vector<TermCount>> tf;
    std::vector<size_t> lens;
    for (size_t i = 0; i < chunks_.size(); ++i) {
        if (chunks_[i].file == file) {
            for (const auto& [id, _] : termFreq_[i]) {
                const auto term = terms_.find(*termText_[id]);
                if (--term->second.chunks > 0) continue;
                termText_[id] = nullptr;
                freeTerms_.push_back(id);
                terms_.erase(term);
            }
            if (vectors_) vectors_->remove(std::to_string(i));
            continue;
        }
        chunks.push_back(std::move(chunks_[i]));
        tf.push_back(std::move(termFreq_[i]));
        lens.push_back(lengths_[i]);
    }
    if (vectors_ && chunks.size() != chunks_.size()) {
        // Ids are positions; rebuild them after removal.
        std::vector<std::vector<float>> keep;
        for (size_t i = 0; i < chunks_.size(); ++i) {
            if (vectors_->contains(std::to_string(i))) keep.push_back(vectors_->get(std::to_string(i)));
        }
        vectors_->clear();
        for (size_t i = 0; i < keep.size(); ++i) vectors_->add(std::to_string(i), keep[i]);
    }
    chunks_ = std::move(chunks);
    termFreq_ = std::move(tf);
    lengths_ = std::move(lens);
}

void DocumentIndex::setCapacity(size_t maxFiles, size_t maxTotalChunks) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!chunks_.empty()) throw std::logic_error("Set document capacity before indexing");
    maxFiles_ = maxFiles;
    maxTotalChunks_ = maxTotalChunks;
}

size_t DocumentIndex::indexFile(const std::string& path) {
    std::vector<std::string> evicted;
    return indexFile(path, evicted);
}

size_t DocumentIndex::indexFile(const std::string& path, std::vector<std::string>& evicted) {
    const std::string file = fs::absolute(fs::u8path(path)).lexically_normal().u8string();
    if (isUndoStore(file)) throw std::runtime_error("GAIA's undo copies are never indexed.");
    std::vector<DocumentChunk> fresh;
    Extract extracted{};
    // Other readers number chapters or slides, which are not PDF page numbers.
    const bool trackPages = retainText_ && lowerExt(file) == ".pdf";
    std::vector<int> withoutText, damaged, partlyRead;
    for (const auto& [page, text] :
         extractPages(file, &withoutText, /*docxBodyOnly=*/false, &damaged, &partlyRead)) {
        if (retainText_) {
            if (!extracted.text.empty()) extracted.text += "\n\n";
            extracted.text += text;
            if (trackPages && page > 0) {
                const auto last = text.find_last_not_of(" \t\r\n\f\v");
                if (last != std::string::npos)
                    extracted.pageEnds.emplace_back(page, extracted.text.size() - text.size() + last + 1);
            }
        }
        auto pieces = splitTextIntoChunks(text, chunking_);
        // A row cut off from its column names can't be found by them.
        const std::string heading = pieces.size() > 1 ? tableHeading(text) : "";
        for (size_t j = 0; j < pieces.size(); ++j) {
            std::string c = j == 0 || heading.empty() ? std::move(pieces[j]) : heading + "\n" + pieces[j];
            if (maxTotalChunks_ && fresh.size() >= maxTotalChunks_) {
                throw std::runtime_error("Document exceeds --max-total-chunks " + std::to_string(maxTotalChunks_) +
                                         ". Raise the limit or index a smaller document.");
            }
            fresh.push_back({file, page, std::move(c)});
        }
    }
    std::vector<std::vector<float>> vecs;
    if (embed_ && !fresh.empty()) {
        std::vector<std::string> texts;
        for (const auto& c : fresh) texts.push_back(searchForm(c.text));
        vecs = embed_(texts);
        if (vecs.size() != fresh.size()) {
            throw std::runtime_error("Embedder returned " + std::to_string(vecs.size()) +
                                     " vectors for " + std::to_string(fresh.size()) + " chunks");
        }
    }
    std::lock_guard<std::mutex> lock(mutex_);
    // Refuse a bad embedding while the file's previous chunks are still indexed.
    const size_t dimension =
        vectors_ && vectors_->dimension() != 0 ? vectors_->dimension()
                                               : (vecs.empty() ? 0 : vecs[0].size());
    for (size_t j = 0; j < vecs.size(); ++j) {
        const auto& v = vecs[j];
        const bool finite = std::all_of(v.begin(), v.end(), [](float x) { return std::isfinite(x); });
        const bool zero = std::all_of(v.begin(), v.end(), [](float x) { return x == 0.0f; });
        if (v.empty() || v.size() != dimension || !finite || zero) {
            throw std::runtime_error(
                "Embedder returned an unusable vector for chunk " + std::to_string(j + 1) + " of " +
                file + " (" + std::to_string(v.size()) + " values, expected " +
                std::to_string(dimension) +
                " finite values that are not all zero); the file was not re-indexed. Check that "
                "the embedding model" +
                (embeddingModel_.empty() ? std::string() : " " + embeddingModel_) +
                " is loaded and is the one this index was built with.");
        }
    }
    removeFileLocked(file);
    // Only evict after extraction and embedding validation succeed. Replacing a
    // file frees its own space before competing with other documents.
    while (!fresh.empty() && ((maxFiles_ && lastUsed_.size() >= maxFiles_) ||
                              (maxTotalChunks_ && chunks_.size() > maxTotalChunks_ - fresh.size()))) {
        const auto oldest = std::min_element(lastUsed_.begin(), lastUsed_.end(),
                                             [](const auto& a, const auto& b) { return a.second < b.second; });
        evicted.push_back(oldest->first);
        removeFileLocked(evicted.back());
    }
    for (size_t j = 0; j < fresh.size(); ++j) {
        const auto toks = tokens(fresh[j].text);
        auto tf = countTermsLocked(toks);
        if (vectors_) vectors_->add(std::to_string(chunks_.size()), vecs[j]);
        termFreq_.push_back(std::move(tf));
        lengths_.push_back(toks.size());
        fresh[j].text.shrink_to_fit();
        chunks_.push_back(std::move(fresh[j]));
    }
    if (!fresh.empty()) {
        lastUsed_[file] = ++accessOrder_;
        if (!withoutText.empty()) pagesWithoutText_[file] = std::move(withoutText);
        if (!damaged.empty()) damagedPages_[file] = std::move(damaged);
        if (!partlyRead.empty()) partlyReadPages_[file] = std::move(partlyRead);
        if (retainText_) {
            extracted.revision = ++nextRevision_;
            extracts_[file] = std::move(extracted);
        }
    }
    return fresh.size();
}

uint64_t DocumentIndex::exportRevision(const std::string& file) const {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto it = extracts_.find(file);
    if (it == extracts_.end()) throw std::invalid_argument("Use an exact path from list_indexed_documents");
    return it->second.revision;
}

std::vector<int> DocumentIndex::pagesWithoutText(const std::string& path) const {
    const std::string file = fs::absolute(fs::u8path(path)).lexically_normal().u8string();
    std::lock_guard<std::mutex> lock(mutex_);
    const auto it = pagesWithoutText_.find(file);
    return it == pagesWithoutText_.end() ? std::vector<int>{} : it->second;
}

std::vector<int> DocumentIndex::damagedPages(const std::string& path) const {
    const std::string file = fs::absolute(fs::u8path(path)).lexically_normal().u8string();
    std::lock_guard<std::mutex> lock(mutex_);
    const auto it = damagedPages_.find(file);
    return it == damagedPages_.end() ? std::vector<int>{} : it->second;
}

std::vector<int> DocumentIndex::partlyReadPages(const std::string& path) const {
    const std::string file = fs::absolute(fs::u8path(path)).lexically_normal().u8string();
    std::lock_guard<std::mutex> lock(mutex_);
    const auto it = partlyReadPages_.find(file);
    return it == partlyReadPages_.end() ? std::vector<int>{} : it->second;
}

std::string DocumentIndex::exportText(const std::string& file, uint64_t revision) const {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto it = extracts_.find(file);
    if (it == extracts_.end() || it->second.revision != revision) {
        throw std::invalid_argument("The indexed document changed or was detached. Request a new export.");
    }
    lastUsed_.at(file) = ++accessOrder_;
    return it->second.text;
}

DocumentIndex::PageCoverage DocumentIndex::pageCoverage(const std::string& file, uint64_t revision,
                                                         size_t bytes) const {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto it = extracts_.find(file);
    if (it == extracts_.end() || it->second.revision != revision) {
        throw std::invalid_argument("The indexed document changed or was detached. Request a new summary.");
    }
    std::vector<int> covered, partial, missing;
    size_t previous = 0;
    for (const auto& [page, end] : it->second.pageEnds) {
        if (end <= bytes) covered.push_back(page);
        else if (previous < bytes) partial.push_back(page);
        else missing.push_back(page);
        previous = end;
    }
    const auto blank = pagesWithoutText_.find(file);
    const auto damaged = damagedPages_.find(file);
    const auto partly = partlyReadPages_.find(file);
    return {detail::pageRanges(covered), detail::pageRanges(partial), detail::pageRanges(missing),
            blank == pagesWithoutText_.end() ? "" : detail::pageRanges(blank->second),
            damaged == damagedPages_.end() ? "" : detail::pageRanges(damaged->second),
            partly == partlyReadPages_.end() ? "" : detail::pageRanges(partly->second)};
}

size_t DocumentIndex::indexDirectory(const std::string& root, std::vector<std::string>* failures,
                                     const std::function<bool()>& shouldStop,
                                     DirectoryIndexReport* report) {
    return indexDirectoryChecked(root, failures, shouldStop, report, {});
}

size_t DocumentIndex::indexDirectoryChecked(const std::string& root, std::vector<std::string>* failures,
                                            const std::function<bool()>& shouldStop, DirectoryIndexReport* report,
                                            const std::function<std::string(const std::string&)>& checkPath,
                                            size_t* evictedFiles) {
    if (evictedFiles) *evictedFiles = 0;
    DirectoryIndexReport local;
    DirectoryIndexReport& r = report ? *report : local;
    r = {};
    const auto files = indexableFiles(root, false, nullptr, true, [&] {
        r.stopped = shouldStop && shouldStop();
        return r.stopped;
    });
    r.filesFound = files.size();
    if (r.stopped) return 0;
    size_t total = 0;
    for (const auto& file : files) {
        if (shouldStop && shouldStop()) {
            r.stopped = true;
            break;
        }
        ++r.filesAttempted;
        try {
            std::string reason = checkPath ? checkPath(file) : "";
            if (reason.empty()) reason = credentialFileReason(file);
            if (!reason.empty()) {
                removeFile(file);
                if (failures) failures->push_back(file + ": " + reason);
                continue;
            }
            std::vector<std::string> evicted;
            total += indexFile(file, evicted);
            if (evictedFiles) *evictedFiles += evicted.size();
        } catch (const std::exception& e) {
            if (failures) failures->push_back(file + ": " + e.what());
        }
    }
    return total;
}

std::vector<DocumentHit> DocumentIndex::query(const std::string& q, size_t k,
                                              const std::string& fileFilter, bool exactFile) const {
    return rank(q, k, fileFilter, exactFile, false, 0, embed_);
}

std::vector<DocumentHit> DocumentIndex::queryWithEmbedder(const std::string& q, size_t k,
                                                         const std::string& fileFilter,
                                                         const EmbedFunction& embed) const {
    if (!embed || !embed_) throw std::invalid_argument("This query requires an embedding index and embedder.");
    return rank(q, k, fileFilter, false, false, 0, embed);
}

std::vector<DocumentHit> DocumentIndex::rank(const std::string& q, size_t k,
                                            const std::string& fileFilter, bool exactFile, bool expand,
                                            size_t maxChunks, const EmbedFunction& embed) const {
    std::vector<std::vector<float>> queries;
    if (embed) {
        const auto keys = expand ? documentSearchKeys(q) : std::vector<std::string>{searchForm(q)};
        queries = embed(keys);  // outside the lock: a network call
        if (queries.size() != keys.size())
            throw std::runtime_error("Embedder returned " + std::to_string(queries.size()) +
                                     " vectors for " + std::to_string(keys.size()) + " search keys");
    }

    std::lock_guard<std::mutex> lock(mutex_);
    if (chunks_.empty()) return {};
    auto allowed = [&](size_t i) {
        return matchesDocument(chunks_[i].file, fileFilter, exactFile);
    };

    // BM25 ranking.
    const auto qt = tokens(q);
    double avgLen = 0;
    for (auto l : lengths_) avgLen += static_cast<double>(l);
    avgLen = std::max(1.0, avgLen / static_cast<double>(lengths_.size()));
    const double n = static_cast<double>(chunks_.size());
    std::vector<Term> wanted;
    for (const auto& t : std::set<std::string>(qt.begin(), qt.end())) {
        if (const auto it = terms_.find(t); it != terms_.end()) wanted.push_back(it->second);
    }
    const bool automatic = expand && k == 0;
    constexpr size_t maxCharacters = kLargestPassageLimit * kPassageCharacters;
    size_t eligible = 0, characters = 0;
    std::vector<std::pair<double, size_t>> bm25;
    for (size_t i = 0; i < chunks_.size(); ++i) {
        if (!allowed(i)) continue;
        if (automatic) {
            ++eligible;
            // Once past the largest budget, stop scanning the text.
            if (characters <= maxCharacters) {
                for (unsigned char c : chunks_[i].text) {
                    if ((c & 0xc0) != 0x80 && ++characters > maxCharacters) break;
                }
            }
        }
        double s = 0;
        for (const Term& t : wanted) {
            const auto tf = std::lower_bound(termFreq_[i].begin(), termFreq_[i].end(), t.id,
                                             [](const TermCount& c, uint32_t id) { return c.term < id; });
            if (tf == termFreq_[i].end() || tf->term != t.id) continue;
            const double df = static_cast<double>(t.chunks);
            const double idf = std::log(1.0 + (n - df + 0.5) / (df + 0.5));
            const double f = tf->count;
            s += idf * f * (kBm25K1 + 1) /
                 (f + kBm25K1 * (1 - kBm25B + kBm25B * static_cast<double>(lengths_[i]) / avgLen));
        }
        if (s > 0) bm25.emplace_back(s, i);
    }
    std::sort(bm25.rbegin(), bm25.rend());

    // Match rag_tools._fuse_dense_and_keyword for hybrid document questions.
    // Relative strength keeps weak running headers from crowding out a strong
    // single-channel match. Code and keyword-only searches keep their scale.
    const bool weighted = expand && vectors_;
    const double rankOffset = weighted ? 1.0 : kRrfK;
    const auto contribution = [=](size_t rank, double score, double peak) {
        const double relative = weighted && peak > 0 ? std::max(0.0, score) / peak : 1.0;
        return relative / (rankOffset + rank + 1);
    };
    struct Evidence {
        double score = 0;
        float denseScore = 0;
        size_t keywordRank = SIZE_MAX;
    };
    std::map<size_t, Evidence> fused;
    if (automatic) k = passageLimit(eligible);
    const bool compact = automatic && characters <= k * kPassageCharacters;
    const bool balance = automatic && !compact && !exactFile && eligible > k;
    PassageCoverage coverage;
    if (balance && !vectors_) {
        for (const auto& [score, i] : bm25) coverage.consider(chunks_[i], i, score);
    }
    const size_t depth = compact ? eligible : std::max<size_t>(k * 4, 20);
    for (size_t r = 0; r < bm25.size() && r < depth; ++r) {
        auto& evidence = fused[bm25[r].second];
        evidence.score = contribution(r, bm25[r].first, bm25.front().first);
        if (weighted) evidence.keywordRank = r;
    }
    if (vectors_) {
        // Keep the best cosine score per passage across keys. Fuse a single
        // dense ranking so extra keys cannot outvote the keyword channel.
        std::map<size_t, float> best;
        std::function<bool(const std::string&)> include;
        if (!fileFilter.empty()) include = [&](const auto& id) { return allowed(std::stoul(id)); };
        std::function<void(const std::string&, float)> visit;
        if (balance) {
            visit = [&](const auto& id, float score) {
                const size_t i = std::stoul(id);
                coverage.consider(chunks_[i], i, score);
            };
        }
        for (const auto& query : queries) {
            const auto nearest = vectors_->searchFiltered(query, depth, include, visit);
            visit = {};  // Per-file scores use only the original question.
            for (const auto& [id, score] : nearest) {
                auto it = best.emplace(std::stoul(id), score).first;
                it->second = std::max(it->second, score);
            }
        }
        std::vector<std::pair<size_t, float>> dense(best.begin(), best.end());
        std::stable_sort(dense.begin(), dense.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
        for (size_t r = 0; r < dense.size() && r < depth; ++r) {
            auto& evidence = fused[dense[r].first];
            evidence.score += contribution(r, dense[r].second, dense.front().second);
            if (weighted) evidence.denseScore = std::max(0.0f, dense[r].second);
        }
    }
    std::vector<std::pair<size_t, Evidence>> ranked(fused.begin(), fused.end());
    const size_t take = compact ? ranked.size() : std::min(k, ranked.size());
    std::partial_sort(ranked.begin(), ranked.begin() + take, ranked.end(), [](const auto& a, const auto& b) {
        const auto& x = a.second;
        const auto& y = b.second;
        if (x.score != y.score) return x.score > y.score;
        if (x.denseScore != y.denseScore) return x.denseScore > y.denseScore;
        if (x.keywordRank != y.keywordRank) return x.keywordRank < y.keywordRank;
        return a.first < b.first;
    });
    std::vector<DocumentHit> hits;
    hits.reserve(take);
    for (size_t r = 0; r < take; ++r) hits.push_back({chunks_[ranked[r].first], ranked[r].second.score});
    if (balance) coverage.append(hits, chunks_, k, depth, rankOffset);
    // Only the passages the caller receives count as access. Prefer the best match.
    if (maxChunks && hits.size() > maxChunks) hits.resize(maxChunks);
    if (maxFiles_ || maxTotalChunks_) {
        for (auto it = hits.rbegin(); it != hits.rend(); ++it) lastUsed_.at(it->chunk.file) = ++accessOrder_;
    }
    return hits;
}

std::map<std::string, size_t> DocumentIndex::files() const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::map<std::string, size_t> out;
    for (const auto& c : chunks_) ++out[c.file];
    return out;
}

void DocumentIndex::syncWatched(WatchedFolder& folder, WatchChange& change) {
    decltype(folder.seen) now;
    std::error_code ec;
    const std::string denied = folder.check ? folder.check(folder.dir) : "";
    if (!denied.empty()) {
        change.failed.emplace_back(folder.dir, denied);
    } else if (!fs::is_directory(fs::u8path(folder.dir), ec)) {
        change.failed.emplace_back(folder.dir, "Watched folder is no longer accessible.");
    } else {
        for (const auto& file : indexableFiles(folder.dir, true)) {
            const std::string path = fs::absolute(fs::u8path(file)).lexically_normal().u8string();
            const fs::file_time_type written = fs::last_write_time(fs::u8path(path), ec);
            if (ec) change.failed.emplace_back(path, ec.message());
            else now[path] = written;
        }
    }
    for (const auto& [path, written] : now) {
        const auto before = folder.seen.find(path);
        const bool same = before != folder.seen.end() && before->second == written;
        const bool known = before != folder.seen.end() && folder.indexed[path];
        // A folder inside the watched one can be a link to somewhere else, and a
        // credential file's passages would hand over what file_read refuses to show.
        std::string why = folder.check ? folder.check(path) : "";
        if (why.empty()) why = credentialFileReason(path);
        // Access can change without touching a file. Revocation removes cached passages
        // immediately and a restored grant allows a retry even with the same timestamp.
        if (!why.empty()) {
            if (known) removeFile(path);
            folder.indexed.erase(path);
            folder.seen.erase(path);
            change.failed.emplace_back(path, why);
            continue;
        }
        if (same) continue;
        folder.seen[path] = written;
        if (folder.chatOnly && !folder.preexisting.count(path)) {
            std::lock_guard<std::mutex> lock(mutex_);
            folder.preexisting[path] = lastUsed_.count(path) != 0;
        }
        try {
            indexFile(path, change.evicted);
            folder.indexed[path] = true;
            (known ? change.updated : change.added).push_back(path);
            continue;
        } catch (const std::exception& e) {
            why = e.what();
        }
        if (known) removeFile(path);
        folder.indexed[path] = false;
        change.failed.emplace_back(path, why);
    }
    for (auto it = folder.seen.begin(); it != folder.seen.end();) {
        if (now.count(it->first)) {
            ++it;
            continue;
        }
        if (folder.indexed[it->first]) {
            removeFile(it->first);
            change.removed.push_back(it->first);
        }
        folder.indexed.erase(it->first);
        it = folder.seen.erase(it);
    }
}

DocumentIndex::WatchChange DocumentIndex::watchDirectory(const std::string& dir,
                                                         const std::function<std::string(const std::string&)>& check,
                                                         bool chatOnly) {
    std::error_code ec;
    const fs::path asked = fs::u8path(paths::expandUser(dir));
    if (dir.empty() || !fs::is_directory(asked, ec)) throw std::runtime_error("Directory not found: " + dir);
    const std::string folder = fs::absolute(asked).lexically_normal().u8string();
    if (isUndoStore(folder)) throw std::runtime_error("GAIA's undo copies cannot be watched.");
    if (check) {
        const std::string denied = check(folder);
        if (!denied.empty()) throw std::runtime_error(denied);
    }
    std::lock_guard<std::mutex> lock(watchMutex_);
    WatchChange change;
    for (auto& w : watched_) {
        if (!FileLess{}(w.dir, folder) && !FileLess{}(folder, w.dir)) {
            syncWatched(w, change);
            return change;
        }
    }
    watched_.push_back({folder, {}, {}, check, chatOnly, {}});
    syncWatched(watched_.back(), change);
    return change;
}

std::vector<std::string> DocumentIndex::watchedDirectories() const {
    std::lock_guard<std::mutex> lock(watchMutex_);
    std::vector<std::string> dirs;
    for (const auto& folder : watched_) dirs.push_back(folder.dir);
    return dirs;
}

bool DocumentIndex::clearChatWatches(std::set<std::string>* removed) {
    std::lock_guard<std::mutex> lock(watchMutex_);
    const auto count = watched_.size();
    std::set<std::string, FileLess> keep;
    for (const auto& folder : watched_) {
        if (folder.chatOnly) continue;
        for (const auto& [file, indexed] : folder.indexed) {
            if (indexed) keep.insert(file);
        }
    }
    for (const auto& folder : watched_) {
        if (!folder.chatOnly) continue;
        for (const auto& [file, present] : folder.preexisting) {
            if (!present && !keep.count(file)) {
                if (removed) removed->insert(file);
                removeFile(file);
            }
        }
    }
    watched_.erase(std::remove_if(watched_.begin(), watched_.end(),
                                 [](const WatchedFolder& folder) { return folder.chatOnly; }), watched_.end());
    return watched_.size() != count;
}

void DocumentIndex::stopWatching() {
    std::lock_guard<std::mutex> lock(watchMutex_);
    watched_.clear();
}

DocumentIndex::WatchChange DocumentIndex::refreshWatched() {
    std::lock_guard<std::mutex> lock(watchMutex_);
    WatchChange change;
    for (auto& w : watched_) syncWatched(w, change);
    return change;
}

std::vector<std::string> DocumentIndex::passages(const std::string& path) const {
    const std::string file = fs::absolute(fs::u8path(path)).lexically_normal().u8string();
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<std::string> out;
    const auto found = lastUsed_.find(file);
    if (found == lastUsed_.end()) return out;
    for (const auto& c : chunks_) {
        if (c.file == found->first) out.push_back(c.text);
    }
    return out;
}

void DocumentIndex::registerTools(ToolRegistry& registry,
                                  std::function<std::string(const std::string&)> checkPath) {
    registerTools(registry, std::move(checkPath), 0);
}

void DocumentIndex::registerTools(ToolRegistry& registry,
                                  std::function<std::string(const std::string&)> checkPath,
                                  size_t maxChunks) {
    registerTools(registry, std::move(checkPath), maxChunks, {});
}

void DocumentIndex::registerTools(ToolRegistry& registry,
                                  std::function<std::string(const std::string&)> checkPath,
                                  size_t maxChunks, std::function<bool()> canOpenFile) {
    const std::string mode = usesEmbeddings() ? "hybrid (keyword + " + embeddingModel_ + ")"
                                              : "keyword only (no embedding model configured)";

    ToolInfo index;
    index.name = "index_document";
    index.description =
        "Index a document (PDF, Word, Excel, PowerPoint, EPUB, text, CSV, JSON, code), or every one in a folder, "
        "so query_documents can find passages in it.";
    index.parameters = {
        {"path", ToolParamType::STRING, true, "File or folder to index."},
        {"recursive", ToolParamType::BOOLEAN, false, "Include subfolders (default true)."},
    };
    index.policy = ToolPolicy::ALLOW;
    index.callback = [this, checkPath, mode](const json& args) -> json {
        const std::string path = paths::expandUser(args.value("path", ""));
        if (checkPath) {
            const std::string why = checkPath(path);
            if (!why.empty()) return {{"status", "error"}, {"error", why}};
        }
        std::error_code ec;
        std::vector<std::string> targets;
        SkippedFiles skipped;
        if (isUndoStore(path)) {
            return {{"status", "error"}, {"error", path + " holds GAIA's own copies for undo, which are never indexed."}};
        }
        if (fs::is_directory(fs::u8path(path), ec)) {
            targets = indexableFiles(path, true, &skipped, args.value("recursive", true));
        } else {
            targets.push_back(path);
        }
        json done = json::array(), failed = json::array();
        std::vector<std::string> evicted;
        size_t total = 0;
        bool pagesMissed = false, pagesDamaged = false, pagesPartlyRead = false;
        for (const auto& t : targets) {
            // Each file too: a folder inside the granted one can be a junction to elsewhere.
            std::string why = checkPath && t != path ? checkPath(t) : "";
            // A passage from a credential file would hand over what file_read refuses to show.
            if (why.empty()) why = credentialFileReason(t);
            if (!why.empty()) {
                failed.push_back({{"file", t}, {"error", why}});
                continue;
            }
            try {
                // Use the same absolute path as the index. The UI server can
                // have a different working directory from this agent.
                const auto file = fs::absolute(fs::u8path(t)).lexically_normal().u8string();
                const size_t n = indexFile(t, evicted);
                total += n;
                json entry = {{"file", file}, {"chunks", n}};
                if (const auto blank = pagesWithoutText(t); !blank.empty()) {
                    entry["pages_without_text"] = detail::pageRanges(blank);
                    pagesMissed = true;
                }
                if (const auto damaged = damagedPages(t); !damaged.empty()) {
                    entry["pages_damaged"] = detail::pageRanges(damaged);
                    pagesDamaged = true;
                }
                if (const auto partly = partlyReadPages(t); !partly.empty()) {
                    entry["pages_partly_read"] = detail::pageRanges(partly);
                    pagesPartlyRead = true;
                }
                done.push_back(std::move(entry));
            } catch (const MissingDocumentReader& e) {
                failed.push_back({{"file", t}, {"error", e.what()}, {"missing_program", e.program}});
            } catch (const std::exception& e) {
                failed.push_back({{"file", t}, {"error", e.what()}});
            }
        }
        json out = {{"status", done.empty() ? "error" : "success"}, {"indexed", done},
                    {"chunks", total}, {"retrieval", mode}};
        if (pagesMissed) addNote(out, kNoTextNote);
        if (pagesDamaged) addNote(out, kDamagedNote);
        if (pagesPartlyRead) addNote(out, kPartlyReadNote);
        if (!evicted.empty()) out["evicted"] = evicted;
        if (!failed.empty()) out["failed"] = failed;
        if (skipped.total() != 0) {
            out["skipped_files"] = skipped.total();
            out["skipped"] = skipped.toJson();
        }
        if (done.empty()) {
            // One file: its own reason, which says what the user can do.
            std::string error = targets.empty()      ? "No supported files were indexed at " + path
                                : failed.size() == 1 ? failed[0].value("error", "")
                                                     : "Nothing could be indexed (see failed)";
            while (!error.empty() && error.back() == '.') error.pop_back();
            if (skipped.total() != 0) {
                error += ": " + std::to_string(skipped.total()) + " skipped - " + skipped.summary() +
                         ". To index one of them, call index_document with that file's own path";
            }
            out["error"] = error + ".";
        }
        return out;
    };
    registry.registerTool(std::move(index));

    ToolInfo query;
    query.name = "query_documents";
    query.description =
        "Find the passages in indexed documents that answer a question. Returns text with file "
        "and page. Quote and cite what it returns. If nothing relevant comes back, say "
        "the documents don't contain it.";
    query.parameters = {
        {"query", ToolParamType::STRING, true, "The question or key terms."},
        {"top_k", ToolParamType::INTEGER, false, "Most passages (1-20). Omit to cover every file."},
        {"literal", ToolParamType::BOOLEAN, false,
         "Match the exact phrase or identifier, ignoring case."},
        {"file", ToolParamType::STRING, false, "Only search files whose path contains this."},
        {"exact_file", ToolParamType::STRING, false,
         "Only search this one path."},
        {"evaluate", ToolParamType::BOOLEAN, false,
         "Also report how many query words the passages contain."},
    };
    query.policy = ToolPolicy::ALLOW;
    // Multilingual reports can fit in the context window but exceed the
    // usual byte cutoff. Use the wider limit and keep normal paging beyond it.
    query.wideResult = true;
    query.usesWorkingFolder = false;
    query.callback = [this, mode, maxChunks, canOpenFile = std::move(canOpenFile)](const json& args) -> json {
        if (files().empty()) {
            // A document taken off the chat lands here too: never steer the model back to it.
            std::string note;
            if (!canOpenFile || canOpenFile()) {
                note = "Open a file with index_document only when the user names it in this message. ";
            }
            note += "If they ask about a document that isn't attached, tell them it isn't attached and that they can "
                    "attach it; don't look for a copy on disk.";
            return {{"status", "error"},
                    {"error", "No documents are attached to this chat."},
                    {"note", note}};
        }
        size_t k = static_cast<size_t>(std::clamp<long long>(args.value("top_k", 5LL), 1, 20));
        if (maxChunks) k = std::min(k, maxChunks);
        std::vector<DocumentHit> hits;
        json damaged = json::object(), partlyRead = json::object();
        const auto addDamaged = [&damaged, &partlyRead](json& response) {
            if (!damaged.empty()) {
                response["pages_damaged"] = damaged;
                addNote(response, kDamagedNote);
            }
            if (!partlyRead.empty()) {
                response["pages_partly_read"] = partlyRead;
                addNote(response, kPartlyReadNote);
            }
        };
        try {
            bool exact = args.contains("exact_file");
            auto filter = args.value(exact ? "exact_file" : "file", "");
            if (exact && (filter.empty() || args.contains("file"))) {
                return {{"status", "error"}, {"error", "Supply a nonempty exact_file without file."}};
            }
            if (const auto unmatched = resolveDocument(files(), filter, exact); !unmatched.empty()) {
                return {{"status", "error"}, {"error", unmatched}};
            }
            const auto text = args.value("query", "");
            {
                // Every file searched, not just those with a hit: the answer may be on the damaged page.
                std::lock_guard<std::mutex> lock(mutex_);
                for (const auto& [file, pages] : damagedPages_) {
                    if (matchesDocument(file, filter, exact)) damaged[file] = detail::pageRanges(pages);
                }
                for (const auto& [file, pages] : partlyReadPages_) {
                    if (matchesDocument(file, filter, exact)) partlyRead[file] = detail::pageRanges(pages);
                }
            }
            if (args.value("literal", false)) {
                const auto pattern = phraseForm(text);
                if (pattern.empty()) {
                    return {{"status", "error"}, {"error", "Supply text to match."}};
                }
                json results = json::array();
                size_t count = 0;
                std::set<std::string> searched;
                bool leftOut = false;
                json blank = json::object();
                std::lock_guard<std::mutex> lock(mutex_);
                const auto holds = [&pattern](const std::string& s) { return phraseForm(s).find(pattern) != std::string::npos; };
                const DocumentChunk* before = nullptr;
                for (const auto& chunk : chunks_) {
                    if (!matchesDocument(chunk.file, filter, exact)) {
                        leftOut = true;
                        continue;
                    }
                    searched.insert(chunk.file);
                    const DocumentChunk* last = std::exchange(before, &chunk);
                    if (!holds(chunk.text)) {
                        // A sentence can run over a page break.
                        if (!last || last->file != chunk.file || last->page + 1 != chunk.page || holds(last->text) ||
                            !holds(last->text + "\n" + chunk.text)) {
                            continue;
                        }
                        if (++count > k) continue;
                        if (maxFiles_ || maxTotalChunks_) lastUsed_.at(chunk.file) = ++accessOrder_;
                        results.push_back({{"file", chunk.file}, {"text", last->text + "\n" + chunk.text},
                                           {"page", last->page}, {"to_page", chunk.page}});
                        continue;
                    }
                    if (++count > k) continue;
                    if (maxFiles_ || maxTotalChunks_) lastUsed_.at(chunk.file) = ++accessOrder_;
                    json item = {{"file", chunk.file}, {"text", chunk.text}};
                    if (chunk.page > 0) item["page"] = chunk.page;
                    results.push_back(std::move(item));
                }
                auto response = retrievalResult(args, "literal", std::move(results));
                response["count"] = count;
                if (count == 0) {
                    for (const auto& file : searched) {
                        const auto pages = pagesWithoutText_.find(file);
                        if (pages != pagesWithoutText_.end()) blank[file] = detail::pageRanges(pages->second);
                    }
                    if (!blank.empty()) {
                        response["pages_without_text"] = blank;
                        addNote(response, kNoTextNote);
                    } else if (!searched.empty() && damaged.empty() && partlyRead.empty()) {
                        addNote(response, leftOut ? kNotInFileNote : kNotInTextNote);
                    }
                }
                addDamaged(response);
                return response;
            }
            hits = rank(text, args.contains("top_k") ? k : 0, filter, exact, true, maxChunks, embed_);
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", std::string("Retrieval failed: ") + e.what()}};
        }
        json results = json::array();
        for (const auto& h : hits) {
            json r = {{"file", h.chunk.file}, {"text", h.chunk.text},
                      {"score", std::round(h.score * 10000) / 10000}};
            if (h.chunk.page > 0) r["page"] = h.chunk.page;
            results.push_back(std::move(r));
        }
        std::set<std::string> cited;
        for (const auto& h : hits) cited.insert(h.chunk.file);
        json response = retrievalResult(args, mode, std::move(results));
        json missed = json::object();
        for (const auto& file : cited) {
            if (const auto blank = pagesWithoutText(file); !blank.empty()) missed[file] = detail::pageRanges(blank);
        }
        if (!missed.empty()) {
            response["pages_without_text"] = std::move(missed);
            addNote(response, kNoTextNote);
        }
        addDamaged(response);
        return response;
    };
    registry.registerTool(std::move(query));

    ToolInfo list;
    list.name = "list_indexed_documents";
    list.description = "List the documents indexed so far and how many passages each has.";
    list.policy = ToolPolicy::ALLOW;
    list.usesWorkingFolder = false;
    list.callback = [this, mode](const json&) -> json {
        json items = json::array();
        for (const auto& [f, n] : files()) {
            json item = {{"file", f}, {"chunks", n}};
            if (const auto blank = pagesWithoutText(f); !blank.empty()) item["pages_without_text"] = detail::pageRanges(blank);
            if (const auto damaged = damagedPages(f); !damaged.empty()) item["pages_damaged"] = detail::pageRanges(damaged);
            if (const auto partly = partlyReadPages(f); !partly.empty()) item["pages_partly_read"] = detail::pageRanges(partly);
            items.push_back(std::move(item));
        }
        return {{"status", "success"}, {"documents", items}, {"retrieval", mode},
                {"watched_directories", watchedDirectories()}};
    };
    registry.registerTool(std::move(list));
}

}  // namespace gaia
