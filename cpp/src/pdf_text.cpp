// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "pdf_text.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <map>
#include <memory>
#include <set>
#include <stdexcept>
#include <unordered_map>
#include <vector>

#include "text_util.h"

namespace gaia::detail {

namespace {

// ---------------------------------------------------------------------------
// Deflate (RFC 1950/1951)

struct Huffman {
    std::array<short, 16> count{};
    std::vector<short> symbol;
};

class Inflater {
public:
    Inflater(const unsigned char* in, size_t n, size_t maxOut, std::string& out)
        : in_(in), n_(n), max_(maxOut), out_(out) {}

    void run() {
        int last = 0;
        do {
            last = bits(1);
            const int type = bits(2);
            if (type == 0) stored();
            else if (type == 1) fixed();
            else if (type == 2) dynamic();
            else throw std::runtime_error("bad deflate block type");
        } while (!last);
    }

private:
    int bits(int need) {
        long val = bitbuf_;
        while (bitcnt_ < need) {
            if (pos_ >= n_) throw std::runtime_error("deflate data ends early");
            val |= static_cast<long>(in_[pos_++]) << bitcnt_;
            bitcnt_ += 8;
        }
        bitbuf_ = static_cast<int>(val >> need);
        bitcnt_ -= need;
        return static_cast<int>(val & ((1L << need) - 1));
    }

    void put(char c) {
        if (out_.size() >= max_) throw std::runtime_error("decompressed data is too large");
        out_.push_back(c);
    }

    void stored() {
        bitbuf_ = 0;
        bitcnt_ = 0;
        if (pos_ + 4 > n_) throw std::runtime_error("deflate data ends early");
        const unsigned len = in_[pos_] | (in_[pos_ + 1] << 8);
        const unsigned nlen = in_[pos_ + 2] | (in_[pos_ + 3] << 8);
        pos_ += 4;
        if (len != (~nlen & 0xFFFFu)) throw std::runtime_error("bad stored deflate block");
        if (pos_ + len > n_) throw std::runtime_error("deflate data ends early");
        for (unsigned i = 0; i < len; ++i) put(static_cast<char>(in_[pos_++]));
    }

    int decode(const Huffman& h) {
        int code = 0, first = 0, index = 0;
        for (int len = 1; len < 16; ++len) {
            code |= bits(1);
            const int count = h.count[len];
            if (code - count < first) return h.symbol[index + (code - first)];
            index += count;
            first += count;
            first <<= 1;
            code <<= 1;
        }
        throw std::runtime_error("bad deflate code");
    }

    static void build(Huffman& h, const short* length, int n) {
        h.count.fill(0);
        h.symbol.assign(n, 0);
        for (int s = 0; s < n; ++s) h.count[length[s]]++;
        std::array<short, 16> offs{};
        for (int len = 1; len < 15; ++len) offs[len + 1] = offs[len] + h.count[len];
        for (int s = 0; s < n; ++s) {
            if (length[s] != 0) h.symbol[offs[length[s]]++] = static_cast<short>(s);
        }
    }

    void codes(const Huffman& lencode, const Huffman& distcode) {
        static const short lbase[29] = {3,  4,  5,  6,  7,  8,  9,  10, 11,  13,  15,  17,  19,  23, 27,
                                        31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
        static const short lext[29] = {0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2,
                                       2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
        static const short dbase[30] = {1,    2,    3,    4,    5,    7,     9,     13,    17,  25,
                                        33,   49,   65,   97,   129,  193,   257,   385,   513, 769,
                                        1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577};
        static const short dext[30] = {0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6,
                                       6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};
        for (;;) {
            int symbol = decode(lencode);
            if (symbol < 256) {
                put(static_cast<char>(symbol));
            } else if (symbol == 256) {
                return;
            } else {
                symbol -= 257;
                if (symbol >= 29) throw std::runtime_error("bad deflate length");
                const size_t len = lbase[symbol] + bits(lext[symbol]);
                const int ds = decode(distcode);
                if (ds >= 30) throw std::runtime_error("bad deflate distance");
                const size_t dist = dbase[ds] + bits(dext[ds]);
                if (dist > out_.size()) throw std::runtime_error("deflate distance too far back");
                for (size_t i = 0; i < len; ++i) put(out_[out_.size() - dist]);
            }
        }
    }

    void fixed() {
        static Huffman lencode, distcode;
        static bool built = [] {
            short lengths[288];
            int s = 0;
            for (; s < 144; ++s) lengths[s] = 8;
            for (; s < 256; ++s) lengths[s] = 9;
            for (; s < 280; ++s) lengths[s] = 7;
            for (; s < 288; ++s) lengths[s] = 8;
            build(lencode, lengths, 288);
            for (s = 0; s < 30; ++s) lengths[s] = 5;
            build(distcode, lengths, 30);
            return true;
        }();
        (void)built;
        codes(lencode, distcode);
    }

    void dynamic() {
        static const short order[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};
        const int nlen = bits(5) + 257;
        const int ndist = bits(5) + 1;
        const int ncode = bits(4) + 4;
        if (nlen > 286 || ndist > 30) throw std::runtime_error("bad deflate counts");
        short lengths[320] = {};
        for (int i = 0; i < ncode; ++i) lengths[order[i]] = static_cast<short>(bits(3));
        Huffman lencode, distcode;
        build(lencode, lengths, 19);
        int index = 0;
        while (index < nlen + ndist) {
            int symbol = decode(lencode);
            if (symbol < 16) {
                lengths[index++] = static_cast<short>(symbol);
            } else {
                short len = 0;
                if (symbol == 16) {
                    if (index == 0) throw std::runtime_error("bad deflate repeat");
                    len = lengths[index - 1];
                    symbol = 3 + bits(2);
                } else if (symbol == 17) {
                    symbol = 3 + bits(3);
                } else {
                    symbol = 11 + bits(7);
                }
                if (index + symbol > nlen + ndist) throw std::runtime_error("bad deflate lengths");
                while (symbol--) lengths[index++] = len;
            }
        }
        build(lencode, lengths, nlen);
        build(distcode, lengths + nlen, ndist);
        codes(lencode, distcode);
    }

    const unsigned char* in_;
    size_t n_;
    size_t pos_ = 0;
    int bitbuf_ = 0;
    int bitcnt_ = 0;
    size_t max_;
    std::string& out_;
};

// ---------------------------------------------------------------------------
// Objects

struct Obj;
using ObjArray = std::vector<Obj>;
using ObjDict = std::map<std::string, Obj>;

struct Obj {
    enum class T { Null, Bool, Num, Str, Name, Arr, Dict, Ref, Stream, Op } t = T::Null;
    double num = 0;
    std::string s;  // string bytes, name, or operator
    std::shared_ptr<ObjArray> arr;
    std::shared_ptr<ObjDict> dict;  // a stream's dictionary too
    int ref = 0;
    size_t streamPos = 0;  // where a stream's data starts in the file

    bool isNum() const { return t == T::Num; }
    bool isName(const char* n = nullptr) const { return t == T::Name && (!n || s == n); }
    const Obj* get(const std::string& key) const {
        if (!dict) return nullptr;
        auto it = dict->find(key);
        return it == dict->end() ? nullptr : &it->second;
    }
};

bool isWhite(unsigned char c) { return c == 0 || c == 9 || c == 10 || c == 12 || c == 13 || c == 32; }
bool isDelim(unsigned char c) {
    return c == '(' || c == ')' || c == '<' || c == '>' || c == '[' || c == ']' || c == '{' || c == '}' ||
           c == '/' || c == '%';
}
int hexVal(unsigned char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

// A number from the file as an int or an offset; out-of-range values (NaN, 1e300) clamp instead of overflowing.
int toInt(double v) {
    if (!(v > -2147483647.0)) return v != v ? 0 : -2147483647;
    return v < 2147483647.0 ? static_cast<int>(v) : 2147483647;
}
size_t toOffset(double v) {
    if (!(v >= 0)) return std::string::npos;
    return v < 1e15 ? static_cast<size_t>(v) : std::string::npos;
}

constexpr int kMaxNesting = 64;

class Lexer {
public:
    Lexer(const std::string& d, size_t pos) : d_(d), pos_(pos) {}
    size_t pos() const { return pos_; }
    void seek(size_t p) { pos_ = p; }
    bool atEnd() {
        skipWhite();
        return pos_ >= d_.size();
    }

    void skipWhite() {
        while (pos_ < d_.size()) {
            const unsigned char c = d_[pos_];
            if (isWhite(c)) {
                ++pos_;
            } else if (c == '%') {
                while (pos_ < d_.size() && d_[pos_] != '\n' && d_[pos_] != '\r') ++pos_;
            } else {
                break;
            }
        }
    }

    // One object; in a file, "n g R" is a reference. Keywords come back as T::Op.
    Obj object(bool refs, int depth = 0) {
        if (depth > kMaxNesting) throw std::runtime_error("objects nested too deeply");
        skipWhite();
        if (pos_ >= d_.size()) throw std::runtime_error("unexpected end of data");
        const unsigned char c = d_[pos_];
        Obj o;
        if (c == '/') {
            ++pos_;
            o.t = Obj::T::Name;
            while (pos_ < d_.size() && !isWhite(d_[pos_]) && !isDelim(d_[pos_])) {
                if (d_[pos_] == '#' && pos_ + 2 < d_.size() && hexVal(d_[pos_ + 1]) >= 0 && hexVal(d_[pos_ + 2]) >= 0) {
                    o.s.push_back(static_cast<char>(hexVal(d_[pos_ + 1]) * 16 + hexVal(d_[pos_ + 2])));
                    pos_ += 3;
                } else {
                    o.s.push_back(d_[pos_++]);
                }
            }
            return o;
        }
        if (c == '(') return literal();
        if (c == '<') {
            if (pos_ + 1 < d_.size() && d_[pos_ + 1] == '<') {
                pos_ += 2;
                o.t = Obj::T::Dict;
                o.dict = std::make_shared<ObjDict>();
                for (;;) {
                    skipWhite();
                    if (pos_ >= d_.size()) throw std::runtime_error("dictionary not closed");
                    if (d_.compare(pos_, 2, ">>") == 0) {
                        pos_ += 2;
                        break;
                    }
                    Obj key = object(refs, depth + 1);
                    if (key.t != Obj::T::Name) continue;
                    skipWhite();
                    if (d_.compare(pos_, 2, ">>") == 0) break;
                    (*o.dict)[key.s] = object(refs, depth + 1);
                }
                return o;
            }
            return hexString();
        }
        if (c == '[') {
            ++pos_;
            o.t = Obj::T::Arr;
            o.arr = std::make_shared<ObjArray>();
            for (;;) {
                skipWhite();
                if (pos_ >= d_.size()) throw std::runtime_error("array not closed");
                if (d_[pos_] == ']') {
                    ++pos_;
                    break;
                }
                Obj item = object(refs, depth + 1);
                if (item.t == Obj::T::Op && item.s.empty()) continue;
                o.arr->push_back(std::move(item));
            }
            return o;
        }
        if (c == '+' || c == '-' || c == '.' || (c >= '0' && c <= '9')) {
            o.t = Obj::T::Num;
            o.num = number();
            if (refs && o.num >= 0 && o.num == std::floor(o.num)) {
                const size_t save = pos_;
                skipWhite();
                if (pos_ < d_.size() && d_[pos_] >= '0' && d_[pos_] <= '9') {
                    number();
                    skipWhite();
                    if (pos_ < d_.size() && d_[pos_] == 'R' &&
                        (pos_ + 1 >= d_.size() || isWhite(d_[pos_ + 1]) || isDelim(d_[pos_ + 1]))) {
                        ++pos_;
                        o.t = Obj::T::Ref;
                        o.ref = toInt(o.num);
                        return o;
                    }
                }
                pos_ = save;
            }
            return o;
        }
        o.t = Obj::T::Op;
        while (pos_ < d_.size() && !isWhite(d_[pos_]) && !isDelim(d_[pos_])) o.s.push_back(d_[pos_++]);
        if (o.s.empty()) {
            ++pos_;  // a stray delimiter such as ')' or '}': an empty operator, consumed
            return o;
        }
        if (o.s == "true" || o.s == "false") {
            o.t = Obj::T::Bool;
            o.num = o.s == "true";
        } else if (o.s == "null") {
            o.t = Obj::T::Null;
        }
        return o;
    }

private:
    double number() {
        const size_t start = pos_;
        if (d_[pos_] == '+' || d_[pos_] == '-') ++pos_;
        while (pos_ < d_.size() && ((d_[pos_] >= '0' && d_[pos_] <= '9') || d_[pos_] == '.')) ++pos_;
        // A second sign or stray dots ("--5", "1.2.3") read as far as they parse.
        const std::string text = d_.substr(start, pos_ - start);
        if (pos_ == start) ++pos_;
        return std::strtod(text.c_str(), nullptr);
    }

    Obj literal() {
        Obj o;
        o.t = Obj::T::Str;
        ++pos_;
        int depth = 1;
        while (pos_ < d_.size()) {
            char c = d_[pos_++];
            if (c == '\\') {
                if (pos_ >= d_.size()) break;
                c = d_[pos_++];
                switch (c) {
                    case 'n': o.s.push_back('\n'); break;
                    case 'r': o.s.push_back('\r'); break;
                    case 't': o.s.push_back('\t'); break;
                    case 'b': o.s.push_back('\b'); break;
                    case 'f': o.s.push_back('\f'); break;
                    case '\r':
                        if (pos_ < d_.size() && d_[pos_] == '\n') ++pos_;
                        break;
                    case '\n': break;
                    default:
                        if (c >= '0' && c <= '7') {
                            int v = c - '0';
                            for (int k = 0; k < 2 && pos_ < d_.size() && d_[pos_] >= '0' && d_[pos_] <= '7'; ++k) {
                                v = v * 8 + (d_[pos_++] - '0');
                            }
                            o.s.push_back(static_cast<char>(v & 0xFF));
                        } else {
                            o.s.push_back(c);
                        }
                }
            } else if (c == '(') {
                ++depth;
                o.s.push_back(c);
            } else if (c == ')') {
                if (--depth == 0) break;
                o.s.push_back(c);
            } else {
                o.s.push_back(c);
            }
        }
        return o;
    }

    Obj hexString() {
        Obj o;
        o.t = Obj::T::Str;
        ++pos_;
        int hi = -1;
        while (pos_ < d_.size() && d_[pos_] != '>') {
            const int v = hexVal(d_[pos_++]);
            if (v < 0) continue;
            if (hi < 0) {
                hi = v;
            } else {
                o.s.push_back(static_cast<char>(hi * 16 + v));
                hi = -1;
            }
        }
        if (hi >= 0) o.s.push_back(static_cast<char>(hi * 16));
        ++pos_;
        return o;
    }

    const std::string& d_;
    size_t pos_;
};

// ---------------------------------------------------------------------------
// Stream filters

std::string ascii85(const std::string& in) {
    std::string out;
    uint32_t tuple = 0;
    int count = 0;
    for (size_t i = 0; i < in.size(); ++i) {
        const unsigned char c = in[i];
        if (c == '~') break;
        if (isWhite(c)) continue;
        if (c == 'z' && count == 0) {
            out.append(4, '\0');
            continue;
        }
        if (c < '!' || c > 'u') throw std::runtime_error("bad ASCII85 data");
        tuple = tuple * 85 + (c - '!');
        if (++count == 5) {
            for (int k = 3; k >= 0; --k) out.push_back(static_cast<char>((tuple >> (k * 8)) & 0xFF));
            tuple = 0;
            count = 0;
        }
    }
    if (count > 1) {
        for (int k = count; k < 5; ++k) tuple = tuple * 85 + 84;
        for (int k = 0; k < count - 1; ++k) out.push_back(static_cast<char>((tuple >> ((3 - k) * 8)) & 0xFF));
    }
    return out;
}

std::string asciiHex(const std::string& in) {
    std::string out;
    int hi = -1;
    for (unsigned char c : in) {
        if (c == '>') break;
        const int v = hexVal(c);
        if (v < 0) continue;
        if (hi < 0) {
            hi = v;
        } else {
            out.push_back(static_cast<char>(hi * 16 + v));
            hi = -1;
        }
    }
    if (hi >= 0) out.push_back(static_cast<char>(hi * 16));
    return out;
}

std::string lzw(const std::string& in, bool early, size_t maxOut) {
    std::string out;
    std::vector<std::string> table;
    auto reset = [&] {
        table.assign(258, std::string());
        for (int i = 0; i < 256; ++i) table[i] = std::string(1, static_cast<char>(i));
    };
    reset();
    int width = 9;
    uint32_t buf = 0;
    int bitsIn = 0;
    size_t pos = 0;
    std::string prev;
    for (;;) {
        while (bitsIn < width && pos < in.size()) {
            buf = (buf << 8) | static_cast<unsigned char>(in[pos++]);
            bitsIn += 8;
        }
        if (bitsIn < width) break;
        const uint32_t code = (buf >> (bitsIn - width)) & ((1u << width) - 1);
        bitsIn -= width;
        if (code == 256) {
            reset();
            width = 9;
            prev.clear();
            continue;
        }
        if (code == 257) break;
        std::string entry;
        if (code < table.size()) {
            entry = table[code];
        } else if (code == table.size() && !prev.empty()) {
            entry = prev + prev[0];
        } else {
            throw std::runtime_error("bad LZW data");
        }
        out += entry;
        if (out.size() > maxOut) throw std::runtime_error("decompressed data is too large");
        if (!prev.empty() && table.size() < 4096) table.push_back(prev + entry[0]);
        prev = entry;
        const size_t next = table.size() + (early ? 1 : 0);
        if (next >= 2048) width = 12;
        else if (next >= 1024) width = 11;
        else if (next >= 512) width = 10;
    }
    return out;
}

std::string runLength(const std::string& in) {
    std::string out;
    size_t i = 0;
    while (i < in.size()) {
        const int len = static_cast<unsigned char>(in[i++]);
        if (len == 128) break;
        if (len < 128) {
            out.append(in, i, len + 1);
            i += len + 1;
        } else if (i < in.size()) {
            out.append(257 - len, in[i++]);
        }
    }
    return out;
}

std::string pngPredictor(const std::string& in, int colors, int bpc, int columns) {
    const int bpp = std::max(1, (colors * bpc + 7) / 8);
    const size_t rowLen = (static_cast<size_t>(colors) * bpc * columns + 7) / 8;
    std::string out;
    std::string prior(rowLen, '\0');
    size_t i = 0;
    while (i + 1 + rowLen <= in.size()) {
        const int type = static_cast<unsigned char>(in[i++]);
        std::string row = in.substr(i, rowLen);
        i += rowLen;
        for (size_t x = 0; x < rowLen; ++x) {
            const int a = x >= static_cast<size_t>(bpp) ? static_cast<unsigned char>(row[x - bpp]) : 0;
            const int b = static_cast<unsigned char>(prior[x]);
            const int c = x >= static_cast<size_t>(bpp) ? static_cast<unsigned char>(prior[x - bpp]) : 0;
            int add = 0;
            switch (type) {
                case 1: add = a; break;
                case 2: add = b; break;
                case 3: add = (a + b) / 2; break;
                case 4: {
                    const int p = a + b - c, pa = std::abs(p - a), pb = std::abs(p - b), pc = std::abs(p - c);
                    add = (pa <= pb && pa <= pc) ? a : (pb <= pc ? b : c);
                    break;
                }
                default: break;
            }
            row[x] = static_cast<char>(static_cast<unsigned char>(row[x]) + add);
        }
        out += row;
        prior = row;
    }
    return out;
}

int intOf(const Obj* o, int fallback) { return o && o->isNum() ? toInt(o->num) : fallback; }

// ---------------------------------------------------------------------------
// The document

class Document {
public:
    Document(const std::string& d, size_t maxBytes) : d_(d), max_(maxBytes) {
        if (d_.find("%PDF-") > 1024) throw std::runtime_error("it is not a PDF");
        try {
            readXref();
        } catch (const std::runtime_error&) {
            // A damaged table: rebuilt below from the objects themselves, as pdftotext does.
            xref_.clear();
            trailer_ = Obj();
        }
        if (!rootOk()) {
            rebuildXref();
            if (!rootOk()) throw std::runtime_error("its structure is damaged (no catalog)");
        }
        if (trailer_.get("Encrypt")) {
            throw std::runtime_error("it is encrypted or password-protected");
        }
    }

    Obj resolve(const Obj& o) {
        if (o.t != Obj::T::Ref) return o;
        return object(o.ref);
    }

    const Obj* trailerGet(const char* key) const { return trailer_.get(key); }

    std::string streamData(const Obj& stream) {
        if (stream.t != Obj::T::Stream) return std::string();
        std::string data = rawStream(stream);
        Obj filters = resolve(stream.get("Filter") ? *stream.get("Filter") : Obj());
        Obj parms = resolve(stream.get("DecodeParms") ? *stream.get("DecodeParms") : Obj());
        std::vector<Obj> fl, pa;
        if (filters.t == Obj::T::Name) {
            fl.push_back(filters);
            pa.push_back(parms);
        } else if (filters.t == Obj::T::Arr) {
            fl = *filters.arr;
            for (size_t i = 0; i < fl.size(); ++i) {
                pa.push_back(parms.t == Obj::T::Arr && i < parms.arr->size() ? resolve((*parms.arr)[i]) : Obj());
            }
        }
        for (size_t i = 0; i < fl.size(); ++i) {
            const std::string f = resolve(fl[i]).s;
            if (f == "FlateDecode" || f == "Fl") {
                std::string out;
                try {
                    out = inflate(data, max_);
                } catch (const std::runtime_error&) {
                    // A truncated stream still yields the text before the break.
                    out = partialInflate(data);
                }
                data = std::move(out);
            } else if (f == "LZWDecode" || f == "LZW") {
                const Obj* ec = pa[i].get("EarlyChange");
                data = lzw(data, intOf(ec, 1) != 0, max_);
            } else if (f == "ASCII85Decode" || f == "A85") {
                data = ascii85(data);
            } else if (f == "ASCIIHexDecode" || f == "AHx") {
                data = asciiHex(data);
            } else if (f == "RunLengthDecode" || f == "RL") {
                data = runLength(data);
            } else {
                return std::string();  // an image codec: no text inside
            }
            if ((f == "FlateDecode" || f == "Fl" || f == "LZWDecode" || f == "LZW") && pa[i].dict) {
                const int predictor = intOf(pa[i].get("Predictor"), 1);
                if (predictor >= 10) {
                    data = pngPredictor(data, intOf(pa[i].get("Colors"), 1), intOf(pa[i].get("BitsPerComponent"), 8),
                                        intOf(pa[i].get("Columns"), 1));
                }
            }
        }
        return data;
    }

    /// A picture stream's data with every filter before its image codec undone. `codec` gets
    /// that codec ("DCTDecode", "CCITTFaxDecode", ...) or "" when the data is plain pixels.
    /// False when a filter this reader lacks sits before the end of the chain.
    bool imageData(const Obj& stream, std::string& data, std::string& codec) {
        codec.clear();
        Obj filters = resolve(stream.get("Filter") ? *stream.get("Filter") : Obj());
        if (filters.t == Obj::T::Null) {
            data = rawStream(stream);
            return true;
        }
        std::vector<Obj> fl;
        if (filters.t == Obj::T::Name) fl.push_back(filters);
        else if (filters.t == Obj::T::Arr) fl = *filters.arr;
        size_t generic = fl.size();
        for (size_t i = 0; i < fl.size(); ++i) {
            const std::string f = resolve(fl[i]).s;
            const bool known = f == "FlateDecode" || f == "Fl" || f == "LZWDecode" || f == "LZW" || f == "ASCII85Decode" ||
                               f == "A85" || f == "ASCIIHexDecode" || f == "AHx" || f == "RunLengthDecode" || f == "RL";
            if (known) continue;
            if (i + 1 != fl.size()) return false;
            codec = f == "DCT" ? "DCTDecode" : f == "CCF" ? "CCITTFaxDecode" : f;
            generic = i;
        }
        if (codec.empty()) {
            data = streamData(stream);
            return true;
        }
        // Undo what wraps the codec, by reading the stream as if the codec were not listed.
        Obj wrapped = stream;
        wrapped.dict = std::make_shared<ObjDict>(*stream.dict);
        if (generic == 0) {
            wrapped.dict->erase("Filter");
            wrapped.dict->erase("DecodeParms");
        } else {
            auto head = std::make_shared<ObjArray>(fl.begin(), fl.begin() + static_cast<std::ptrdiff_t>(generic));
            Obj arr;
            arr.t = Obj::T::Arr;
            arr.arr = head;
            (*wrapped.dict)["Filter"] = arr;
        }
        data = generic == 0 ? rawStream(wrapped) : streamData(wrapped);
        return true;
    }

private:
    struct Entry {
        int type = 0;  // 1 in the file, 2 in an object stream
        size_t offset = 0;
        int container = 0;
        int index = 0;
    };

    std::string partialInflate(const std::string& data) const {
        std::string out;
        if (data.size() < 2) return out;
        const auto* p = reinterpret_cast<const unsigned char*>(data.data());
        const bool zlib = (p[0] & 0x0F) == 8 && ((p[0] << 8) | p[1]) % 31 == 0;
        Inflater inf(p + (zlib ? 2 : 0), data.size() - (zlib ? 2 : 0), max_, out);
        try {
            inf.run();
        } catch (const std::runtime_error&) {
            // Keep what decoded before the damage.
        }
        return out;
    }

    bool rootOk() {
        const Obj* root = trailer_.get("Root");
        if (!root) return false;
        try {
            const Obj cat = resolve(*root);
            return cat.dict && cat.get("Pages");
        } catch (const std::runtime_error&) {
            return false;
        }
    }

    void readXref() {
        const size_t sx = d_.rfind("startxref");
        if (sx == std::string::npos) throw std::runtime_error("no startxref");
        Lexer lx(d_, sx + 9);
        Obj off = lx.object(false);
        if (!off.isNum()) throw std::runtime_error("bad startxref");
        size_t at = toOffset(off.num);
        std::set<size_t> seen;
        bool first = true;
        while (at < d_.size() && seen.insert(at).second) {
            Obj section = xrefSection(at);
            if (first) {
                trailer_ = section;
                first = false;
            } else if (section.dict) {
                for (const auto& [k, v] : *section.dict) trailer_.dict->emplace(k, v);
            }
            if (const Obj* stm = section.get("XRefStm"); stm && stm->isNum()) {
                const size_t s = toOffset(stm->num);
                if (seen.insert(s).second) xrefSection(s);
            }
            const Obj* prev = section.get("Prev");
            if (!prev || !prev->isNum()) break;
            at = toOffset(prev->num);
        }
        if (!trailer_.dict) throw std::runtime_error("no trailer");
    }

    // Reads the table at @p at, keeps entries a newer section has not set, returns its trailer.
    Obj xrefSection(size_t at) {
        Lexer lx(d_, at);
        lx.skipWhite();
        if (d_.compare(lx.pos(), 4, "xref") == 0) {
            lx.seek(lx.pos() + 4);
            for (;;) {
                Obj a = lx.object(false);
                if (a.t == Obj::T::Op && a.s == "trailer") break;
                Obj b = lx.object(false);
                if (!a.isNum() || !b.isNum()) throw std::runtime_error("bad xref table");
                const int start = toInt(a.num);
                const int count = toInt(b.num);
                if (start < 0 || count < 0 || count > 10000000 - std::min(start, 10000000)) {
                    throw std::runtime_error("bad xref subsection");
                }
                for (int i = 0; i < count; ++i) {
                    Obj o = lx.object(false), g = lx.object(false), k = lx.object(false);
                    if (!o.isNum() || k.t != Obj::T::Op) throw std::runtime_error("bad xref entry");
                    if (k.s == "n" && !xref_.count(start + i)) {
                        xref_[start + i] = Entry{1, toOffset(o.num), 0, 0};
                    } else if (!xref_.count(start + i)) {
                        xref_[start + i] = Entry{};
                    }
                }
            }
            Obj t = lx.object(true);
            if (!t.dict) throw std::runtime_error("bad trailer");
            return t;
        }
        // A cross-reference stream.
        int num = 0;
        Obj s = parseAt(at, &num);
        if (s.t != Obj::T::Stream || !s.get("Type") || !s.get("Type")->isName("XRef")) {
            throw std::runtime_error("bad xref stream");
        }
        const std::string data = streamData(s);
        const Obj w = resolve(s.get("W") ? *s.get("W") : Obj());
        if (w.t != Obj::T::Arr || w.arr->size() < 3) throw std::runtime_error("bad xref stream widths");
        int widths[3];
        for (int i = 0; i < 3; ++i) widths[i] = std::clamp(intOf(&(*w.arr)[i], 0), 0, 8);
        std::vector<int> index;
        if (const Obj* ix = s.get("Index"); ix && ix->t == Obj::T::Arr) {
            for (const Obj& v : *ix->arr) index.push_back(intOf(&v, 0));
        } else {
            index = {0, intOf(s.get("Size"), 0)};
        }
        const size_t rowLen = static_cast<size_t>(widths[0]) + widths[1] + widths[2];
        size_t p = 0;
        for (size_t k = 0; k + 1 < index.size(); k += 2) {
            if (index[k] < 0 || index[k] > 10000000) continue;
            for (int i = 0; i < index[k + 1] && p + rowLen <= data.size(); ++i) {
                uint64_t f[3] = {widths[0] == 0 ? 1u : 0u, 0, 0};
                for (int c = 0; c < 3; ++c) {
                    if (widths[c] == 0) continue;
                    uint64_t v = 0;
                    for (int b = 0; b < widths[c]; ++b) v = (v << 8) | static_cast<unsigned char>(data[p++]);
                    f[c] = v;
                }
                const int n = index[k] + i;
                if (xref_.count(n)) continue;
                if (f[0] == 1) xref_[n] = Entry{1, static_cast<size_t>(f[1]), 0, 0};
                else if (f[0] == 2) xref_[n] = Entry{2, 0, static_cast<int>(f[1]), static_cast<int>(f[2])};
                else xref_[n] = Entry{};
            }
        }
        Obj t;
        t.t = Obj::T::Dict;
        t.dict = std::make_shared<ObjDict>(*s.dict);
        return t;
    }

    void rebuildXref() {
        xref_.clear();
        trailer_ = Obj();
        trailer_.t = Obj::T::Dict;
        trailer_.dict = std::make_shared<ObjDict>();
        size_t i = 0;
        while ((i = d_.find("obj", i)) != std::string::npos) {
            // Back up over "n g " before "obj".
            size_t j = i;
            while (j > 0 && isWhite(d_[j - 1])) --j;
            size_t genEnd = j;
            while (j > 0 && std::isdigit(static_cast<unsigned char>(d_[j - 1]))) --j;
            const size_t genStart = j;
            while (j > 0 && isWhite(d_[j - 1])) --j;
            const size_t numEnd = j;
            while (j > 0 && std::isdigit(static_cast<unsigned char>(d_[j - 1]))) --j;
            if (genStart < genEnd && j < numEnd && (j == 0 || !std::isalnum(static_cast<unsigned char>(d_[j - 1])))) {
                const int num = std::atoi(d_.substr(j, numEnd - j).c_str());
                if (num > 0) xref_[num] = Entry{1, j, 0, 0};
            }
            i += 3;
        }
        cache_.clear();
        // Objects packed in object streams.
        std::vector<int> nums;
        for (const auto& [n, e] : xref_) nums.push_back(n);
        for (int n : nums) {
            try {
                Obj o = object(n);
                if (o.t == Obj::T::Stream && o.get("Type") && o.get("Type")->isName("ObjStm")) {
                    for (const auto& [k, idx] : objStmIndex(o)) {
                        if (!xref_.count(k)) xref_[k] = Entry{2, 0, n, idx};
                    }
                }
            } catch (const std::runtime_error&) {
                // Not an object after all; the scan matched stray text.
            }
        }
        size_t t = d_.rfind("trailer");
        while (t != std::string::npos) {
            try {
                Lexer lx(d_, t + 7);
                Obj tr = lx.object(true);
                if (tr.get("Root")) {
                    trailer_ = tr;
                    break;
                }
            } catch (const std::runtime_error&) {
                // A damaged trailer: try the one before it.
            }
            t = t == 0 ? std::string::npos : d_.rfind("trailer", t - 1);
        }
        if (!trailer_.get("Root")) {
            for (const auto& [n, e] : xref_) {
                try {
                    Obj o = object(n);
                    if (o.get("Type") && o.get("Type")->isName("Catalog")) {
                        Obj r;
                        r.t = Obj::T::Ref;
                        r.ref = n;
                        (*trailer_.dict)["Root"] = r;
                        break;
                    }
                } catch (const std::runtime_error&) {
                    // Not the catalog; look on.
                }
            }
        }
        cache_.clear();
    }

    // "n g obj ... endobj" at @p at; a stream keeps where its data starts.
    Obj parseAt(size_t at, int* num) {
        Lexer lx(d_, at);
        Obj n = lx.object(false), g = lx.object(false), kw = lx.object(false);
        if (!n.isNum() || !g.isNum() || kw.t != Obj::T::Op || kw.s != "obj") {
            throw std::runtime_error("no object at offset");
        }
        *num = toInt(n.num);
        Obj o = lx.object(true);
        lx.skipWhite();
        if (o.t == Obj::T::Dict && d_.compare(lx.pos(), 6, "stream") == 0) {
            size_t p = lx.pos() + 6;
            if (p < d_.size() && d_[p] == '\r') ++p;
            if (p < d_.size() && d_[p] == '\n') ++p;
            o.t = Obj::T::Stream;
            o.streamPos = p;
        }
        return o;
    }

    std::string rawStream(const Obj& s) {
        const size_t start = s.streamPos;
        size_t len = std::string::npos;
        if (const Obj* l = s.get("Length")) {
            Obj lv;
            try {
                lv = resolve(*l);
            } catch (const std::runtime_error&) {
                // No usable length: the data runs to "endstream" below.
            }
            if (lv.isNum()) len = toOffset(lv.num);
        }
        auto endsAt = [&](size_t end) {
            size_t p = end;
            while (p < d_.size() && isWhite(d_[p])) ++p;
            return d_.compare(p, 9, "endstream") == 0;
        };
        if (len == std::string::npos || start + len > d_.size() || !endsAt(start + len)) {
            const size_t e = d_.find("endstream", start);
            if (e == std::string::npos) {
                len = d_.size() - start;
            } else {
                size_t end = e;
                if (end > start && d_[end - 1] == '\n') --end;
                if (end > start && d_[end - 1] == '\r') --end;
                len = end - start;
            }
        }
        return d_.substr(start, len);
    }

    std::vector<std::pair<int, int>> objStmIndex(const Obj& stm) {
        const std::string data = streamData(stm);
        const int n = intOf(stm.get("N"), 0);
        Lexer lx(data, 0);
        std::vector<std::pair<int, int>> out;
        for (int k = 0; k < n; ++k) {
            Obj a = lx.object(false), b = lx.object(false);
            if (!a.isNum() || !b.isNum()) break;
            out.emplace_back(toInt(a.num), k);
        }
        return out;
    }

    Obj object(int num) {
        if (auto it = cache_.find(num); it != cache_.end()) return it->second;
        auto e = xref_.find(num);
        if (e == xref_.end() || e->second.type == 0) return Obj();
        if (!resolving_.insert(num).second) throw std::runtime_error("object refers to itself");
        struct Done {
            std::set<int>& s;
            int n;
            ~Done() { s.erase(n); }
        } done{resolving_, num};
        Obj o;
        if (e->second.type == 1) {
            int found = 0;
            o = parseAt(e->second.offset, &found);
            if (found != num) throw std::runtime_error("xref points at the wrong object");
        } else {
            const Obj stm = object(e->second.container);
            if (stm.t != Obj::T::Stream) throw std::runtime_error("bad object stream");
            auto& data = objStmData_[e->second.container];
            if (data.empty()) data = streamData(stm);
            const int first = intOf(stm.get("First"), 0);
            Lexer lx(data, 0);
            const int n = intOf(stm.get("N"), 0);
            size_t offset = std::string::npos;
            for (int k = 0; k < n; ++k) {
                Obj a = lx.object(false), b = lx.object(false);
                if (!a.isNum() || !b.isNum()) break;
                if (toInt(a.num) == num) {
                    offset = toOffset(first + b.num);
                    break;
                }
            }
            if (offset == std::string::npos || offset >= data.size()) return Obj();
            Lexer at(data, offset);
            o = at.object(true);
        }
        if (cache_.size() < 200000) cache_[num] = o;
        return o;
    }

    const std::string& d_;
    size_t max_;
    std::map<int, Entry> xref_;
    Obj trailer_;
    std::unordered_map<int, Obj> cache_;
    std::unordered_map<int, std::string> objStmData_;
    std::set<int> resolving_;
};

// ---------------------------------------------------------------------------
// Fonts

struct GlyphName {
    const char* name;
    const char* utf8;
};

#include "pdf_glyphs.inc"
#include "pdf_font_widths.inc"
#include "pdf_presentation_forms.inc"

void appendUtf8(std::string& out, uint32_t cp) {
    if (cp < 0x80) {
        out.push_back(static_cast<char>(cp));
    } else if (cp < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp < 0x110000) {
        out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    }
}

// Ligatures become their letters, so "ﬁnance" is found by a typed "finance".
void appendCodePoint(std::string& out, uint32_t cp) {
    static const char* const kLigatures[] = {"ff", "fi", "fl", "ffi", "ffl", "st", "st"};
    if (cp >= 0xFB00 && cp <= 0xFB06) {
        out += kLigatures[cp - 0xFB00];
        return;
    }
    if ((cp >= 0xFB1D && cp <= 0xFDFF) || (cp >= 0xFE70 && cp <= 0xFEFF)) {
        const auto* end = std::end(kPresentationForms);
        const auto* it = std::lower_bound(std::begin(kPresentationForms), end, cp,
                                          [](const PresentationForm& f, uint32_t c) { return f.codePoint < c; });
        if (it != end && it->codePoint == cp) {
            out += it->letters;
            return;
        }
    }
    appendUtf8(out, cp);
}

std::string utf16beToUtf8(const std::string& s) {
    std::string out;
    for (size_t i = 0; i + 1 < s.size(); i += 2) {
        uint32_t u = (static_cast<unsigned char>(s[i]) << 8) | static_cast<unsigned char>(s[i + 1]);
        if (u >= 0xD800 && u < 0xDC00 && i + 3 < s.size()) {
            const uint32_t lo = (static_cast<unsigned char>(s[i + 2]) << 8) | static_cast<unsigned char>(s[i + 3]);
            if (lo >= 0xDC00 && lo < 0xE000) {
                u = 0x10000 + ((u - 0xD800) << 10) + (lo - 0xDC00);
                i += 2;
            }
        }
        appendCodePoint(out, u);
    }
    if (s.size() == 1) appendCodePoint(out, static_cast<unsigned char>(s[0]));
    return out;
}

std::string glyphNameText(const std::string& raw) {
    std::string name = raw;
    if (const size_t dot = name.find('.'); dot != std::string::npos && dot > 0) name.resize(dot);
    if (name.find('_') != std::string::npos) {
        std::string out;
        size_t start = 0;
        while (start <= name.size()) {
            const size_t u = name.find('_', start);
            out += glyphNameText(name.substr(start, u == std::string::npos ? std::string::npos : u - start));
            if (u == std::string::npos) break;
            start = u + 1;
        }
        return out;
    }
    const auto* end = std::end(kGlyphNames);
    const auto* it =
        std::lower_bound(std::begin(kGlyphNames), end, name,
                         [](const GlyphName& g, const std::string& n) { return std::strcmp(g.name, n.c_str()) < 0; });
    if (it != end && name == it->name) return it->utf8;
    auto hexRun = [](const std::string& h, uint32_t* v) {
        if (h.empty()) return false;
        *v = 0;
        for (char c : h) {
            const int d = hexVal(c);
            if (d < 0) return false;
            *v = *v * 16 + d;
        }
        return true;
    };
    std::string out;
    uint32_t v = 0;
    if (name.size() >= 7 && name.compare(0, 3, "uni") == 0 && (name.size() - 3) % 4 == 0) {
        for (size_t i = 3; i < name.size(); i += 4) {
            if (!hexRun(name.substr(i, 4), &v)) return std::string();
            appendCodePoint(out, v);
        }
        return out;
    }
    if (name.size() >= 5 && name.size() <= 7 && name[0] == 'u' && hexRun(name.substr(1), &v)) {
        appendCodePoint(out, v);
        return out;
    }
    return std::string();
}

struct Font {
    int codeBytes = 1;
    bool hasToUnicode = false;
    std::unordered_map<uint32_t, std::string> toUnicode;
    std::array<std::string, 256> simple;
    std::unordered_map<uint32_t, double> widths;  // glyph space, 1/1000 em
    double defaultWidth = 0;                       // 0: estimate from the character
    double widthScale = 0.001;                     // Type 3 fonts carry their own matrix
    bool symbolic = false;
    int standard = -1;  // index into kStandardWidths for a standard font listing no widths
};

// Which standard font metrics fit @p baseFont: -2 for Courier, -1 for none.
int standardFontFor(std::string base) {
    if (const size_t plus = base.find('+'); plus == 6) base = base.substr(7);
    const std::string lower = lowerAscii(base);
    const bool bold = lower.find("bold") != std::string::npos || lower.find("black") != std::string::npos;
    const bool italic = lower.find("italic") != std::string::npos || lower.find("oblique") != std::string::npos;
    if (lower.find("courier") != std::string::npos || lower.find("mono") != std::string::npos) return -2;
    if (lower.find("symbol") != std::string::npos || lower.find("dingbats") != std::string::npos) return -1;
    if (lower.find("times") != std::string::npos || lower.find("serif") != std::string::npos) {
        return bold ? (italic ? 5 : 3) : (italic ? 4 : 2);
    }
    return bold ? 1 : 0;
}

double standardWidth(int font, const std::string& text) {
    static const auto index = [] {
        std::unordered_map<std::string, size_t> m;
        for (size_t i = 0; i < std::size(kGlyphNames); ++i) m.emplace(kGlyphNames[i].utf8, i);
        return m;
    }();
    auto it = index.find(text);
    return it == index.end() ? 0 : kStandardWidths[font][it->second];
}

// A font maps at most this many codes, so a hostile CMap can't fill memory.
constexpr size_t kMaxFontCodes = size_t{1} << 18;

void parseCMap(const std::string& data, Font& font) {
    Lexer lx(data, 0);
    std::vector<Obj> stack;
    int oneByte = 0, twoByte = 0;
    while (!lx.atEnd()) {
        Obj o;
        const size_t at = lx.pos();
        try {
            o = lx.object(false);
        } catch (const std::runtime_error&) {
            lx.seek(at + 1);  // a syntax error: read on past it
            stack.clear();
            continue;
        }
        if (o.t != Obj::T::Op) {
            stack.push_back(std::move(o));
            if (stack.size() > 4096) stack.erase(stack.begin(), stack.begin() + 2048);
            continue;
        }
        if (o.s == "endcodespacerange") {
            for (size_t i = 0; i + 1 < stack.size(); i += 2) {
                (stack[i].s.size() == 1 ? oneByte : twoByte)++;
            }
        } else if (o.s == "endbfchar") {
            for (size_t i = 0; i + 1 < stack.size(); i += 2) {
                if (stack[i].t != Obj::T::Str) continue;
                uint32_t code = 0;
                for (unsigned char c : stack[i].s) code = (code << 8) | c;
                if (stack[i + 1].t == Obj::T::Str) font.toUnicode[code] = utf16beToUtf8(stack[i + 1].s);
                else if (stack[i + 1].t == Obj::T::Name) font.toUnicode[code] = glyphNameText(stack[i + 1].s);
            }
        } else if (o.s == "endbfrange") {
            for (size_t i = 0; i + 2 < stack.size(); i += 3) {
                if (stack[i].t != Obj::T::Str || stack[i + 1].t != Obj::T::Str) continue;
                uint32_t lo = 0, hi = 0;
                for (unsigned char c : stack[i].s) lo = (lo << 8) | c;
                for (unsigned char c : stack[i + 1].s) hi = (hi << 8) | c;
                if (hi < lo || hi - lo > 0xFFFF) continue;
                const Obj& dst = stack[i + 2];
                for (uint32_t code = lo; code <= hi && font.toUnicode.size() < kMaxFontCodes; ++code) {
                    if (dst.t == Obj::T::Arr) {
                        const size_t k = code - lo;
                        if (k < dst.arr->size() && (*dst.arr)[k].t == Obj::T::Str) {
                            font.toUnicode[code] = utf16beToUtf8((*dst.arr)[k].s);
                        }
                    } else if (dst.t == Obj::T::Str && !dst.s.empty()) {
                        std::string u = dst.s;
                        // The last byte counts up across the range.
                        uint32_t add = code - lo;
                        for (size_t b = u.size(); b-- > 0 && add;) {
                            const uint32_t v = static_cast<unsigned char>(u[b]) + add;
                            u[b] = static_cast<char>(v & 0xFF);
                            add = v >> 8;
                        }
                        font.toUnicode[code] = utf16beToUtf8(u);
                    }
                }
            }
        }
        if (o.s.rfind("end", 0) == 0 || o.s.rfind("begin", 0) == 0) stack.clear();
    }
    if (oneByte && !twoByte) font.codeBytes = 1;
    else if (twoByte && !oneByte) font.codeBytes = 2;
}

// ---------------------------------------------------------------------------
// Page text

struct Glyph {
    double x, y;   // origin, in the line's own frame
    double width;  // advance, same units
    double size;   // font size on the page
    std::string text;
    bool space;
    int dir;  // 0, 90, 180 or 270 degrees
};

using Matrix = std::array<double, 6>;
Matrix mul(const Matrix& a, const Matrix& b) {
    return {a[0] * b[0] + a[1] * b[2],        a[0] * b[1] + a[1] * b[3],        a[2] * b[0] + a[3] * b[2],
            a[2] * b[1] + a[3] * b[3],        a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5]};
}
constexpr Matrix kIdentity = {1, 0, 0, 1, 0, 0};

double estimateWidth(const std::string& text) {
    if (text.size() != 1 || text[0] == '\0') return 600;
    const char c = text[0];
    if (std::strchr("il.,;:'|!jtfI()[]` ", c)) return 280;
    if (std::strchr("mwMW@", c)) return 830;
    if (std::isupper(static_cast<unsigned char>(c))) return 670;
    return 540;
}

class PageReader {
public:
    PageReader(Document& doc, size_t maxBytes) : doc_(doc), max_(maxBytes) {}

    std::string read(const Obj& page, const Obj& resources) {
        glyphs_.clear();
        formRuns_ = 0;
        const Obj contents = doc_.resolve(page.get("Contents") ? *page.get("Contents") : Obj());
        std::string data;
        if (contents.t == Obj::T::Stream) {
            data = doc_.streamData(contents);
        } else if (contents.t == Obj::T::Arr) {
            for (const Obj& part : *contents.arr) {
                data += doc_.streamData(doc_.resolve(part));
                data += '\n';
            }
        }
        State st;
        run(data, resources, st, 0);
        return layout();
    }

private:
    struct State {
        Matrix ctm = kIdentity;
        double tc = 0, tw = 0, th = 1, tl = 0, ts = 0, fs = 0;
        std::shared_ptr<Font> font;
    };

    std::shared_ptr<Font> loadFont(const Obj& resources, const std::string& name) {
        const Obj fonts = doc_.resolve(resources.get("Font") ? *resources.get("Font") : Obj());
        const Obj* ref = fonts.get(name);
        if (!ref) return nullptr;
        const std::string key = ref->t == Obj::T::Ref ? "r" + std::to_string(ref->ref) : "";
        if (!key.empty()) {
            if (auto it = fontCache_.find(key); it != fontCache_.end()) return it->second;
        }
        const Obj fd = doc_.resolve(*ref);
        auto font = std::make_shared<Font>();
        const std::string subtype = fd.get("Subtype") ? fd.get("Subtype")->s : "";
        const Obj enc = doc_.resolve(fd.get("Encoding") ? *fd.get("Encoding") : Obj());
        if (subtype == "Type0") {
            font->codeBytes = 2;
            if (enc.t == Obj::T::Stream) {
                Font cmap;
                parseCMap(doc_.streamData(enc), cmap);
                font->codeBytes = cmap.codeBytes;
            }
            const Obj desc = doc_.resolve(fd.get("DescendantFonts") ? *fd.get("DescendantFonts") : Obj());
            const Obj cid = desc.t == Obj::T::Arr && !desc.arr->empty() ? doc_.resolve((*desc.arr)[0]) : Obj();
            font->defaultWidth = cid.get("DW") ? doc_.resolve(*cid.get("DW")).num : 1000;
            const Obj w = doc_.resolve(cid.get("W") ? *cid.get("W") : Obj());
            if (w.t == Obj::T::Arr) {
                const ObjArray& a = *w.arr;
                for (size_t i = 0; i + 1 < a.size();) {
                    const uint32_t first = static_cast<uint32_t>(toInt(doc_.resolve(a[i]).num));
                    const Obj next = doc_.resolve(a[i + 1]);
                    if (next.t == Obj::T::Arr) {
                        for (size_t k = 0; k < next.arr->size() && font->widths.size() < kMaxFontCodes; ++k) {
                            font->widths[first + static_cast<uint32_t>(k)] = doc_.resolve((*next.arr)[k]).num;
                        }
                        i += 2;
                    } else if (i + 2 < a.size()) {
                        const uint32_t last = static_cast<uint32_t>(toInt(next.num));
                        const double wv = doc_.resolve(a[i + 2]).num;
                        for (uint32_t c = first;
                             c <= last && c - first < 65536 && font->widths.size() < kMaxFontCodes; ++c) {
                            font->widths[c] = wv;
                        }
                        i += 3;
                    } else {
                        break;
                    }
                }
            }
        } else {
            const std::string base = fd.get("BaseFont") ? fd.get("BaseFont")->s : "";
            font->symbolic = base.find("Symbol") != std::string::npos || base.find("Dingbats") != std::string::npos;
            std::string baseEnc = subtype == "TrueType" ? "WinAnsiEncoding" : "StandardEncoding";
            if (enc.isName()) baseEnc = enc.s;
            else if (const Obj* be = enc.get("BaseEncoding"); be && be->isName()) baseEnc = be->s;
            for (int c = 0; c < 256; ++c) {
                if (c >= 32 && c < 127) {
                    font->simple[c] = std::string(1, static_cast<char>(c));
                } else if (c >= 128) {
                    const char* const* table = baseEnc == "MacRomanEncoding" ? kMacRomanHigh
                                               : baseEnc == "StandardEncoding" ? kStandardHigh
                                                                              : kWinAnsiHigh;
                    font->simple[c] = table[c - 128];
                }
            }
            if (baseEnc == "StandardEncoding") {
                font->simple['\''] = "\xE2\x80\x99";
                font->simple['`'] = "\xE2\x80\x98";
            }
            if (const Obj* diff = enc.get("Differences"); diff && diff->t == Obj::T::Arr) {
                int code = 0;
                for (const Obj& d : *diff->arr) {
                    if (d.isNum()) {
                        code = toInt(d.num);
                    } else if (d.isName() && code >= 0 && code < 256) {
                        font->simple[code++] = glyphNameText(d.s);
                    }
                }
            }
            const Obj fc = doc_.resolve(fd.get("FirstChar") ? *fd.get("FirstChar") : Obj());
            const int firstChar = intOf(&fc, 0);
            const Obj widths = doc_.resolve(fd.get("Widths") ? *fd.get("Widths") : Obj());
            if (widths.t == Obj::T::Arr) {
                for (size_t k = 0; k < widths.arr->size(); ++k) {
                    font->widths[firstChar + static_cast<uint32_t>(k)] = doc_.resolve((*widths.arr)[k]).num;
                }
            } else {
                const int standard = standardFontFor(base);
                if (standard == -2) font->defaultWidth = 600;
                font->standard = standard;
            }
            const Obj desc = doc_.resolve(fd.get("FontDescriptor") ? *fd.get("FontDescriptor") : Obj());
            if (const Obj* mw = desc.get("MissingWidth"); mw && mw->isNum() && mw->num > 0) {
                font->defaultWidth = mw->num;
            }
            if (subtype == "Type3") {
                const Obj m = doc_.resolve(fd.get("FontMatrix") ? *fd.get("FontMatrix") : Obj());
                if (m.t == Obj::T::Arr && !m.arr->empty()) font->widthScale = doc_.resolve((*m.arr)[0]).num;
            }
        }
        const Obj tu = doc_.resolve(fd.get("ToUnicode") ? *fd.get("ToUnicode") : Obj());
        if (tu.t == Obj::T::Stream) {
            Font cmap;
            cmap.codeBytes = font->codeBytes;
            parseCMap(doc_.streamData(tu), cmap);
            font->toUnicode = std::move(cmap.toUnicode);
            font->hasToUnicode = !font->toUnicode.empty();
        }
        if (!key.empty()) fontCache_[key] = font;
        return font;
    }

    void show(State& st, Matrix& tm, const std::string& bytes) {
        if (!st.font) {
            static const auto fallback = std::make_shared<Font>();
            st.font = fallback;
        }
        const Font& f = *st.font;
        const int nb = f.codeBytes;
        for (size_t i = 0; i + nb <= bytes.size(); i += nb) {
            uint32_t code = 0;
            for (int b = 0; b < nb; ++b) code = (code << 8) | static_cast<unsigned char>(bytes[i + b]);
            std::string text;
            if (f.hasToUnicode) {
                auto it = f.toUnicode.find(code);
                if (it != f.toUnicode.end()) text = it->second;
                else if (nb == 1 && !f.symbolic) text = f.simple[code];
            } else if (nb == 1 && !f.symbolic) {
                text = f.simple[code];
            }
            double w = 0;
            if (auto it = f.widths.find(code); it != f.widths.end()) w = it->second;
            else if (f.defaultWidth > 0) w = f.defaultWidth;
            else if (f.standard >= 0) w = standardWidth(f.standard, text);
            if (w <= 0) w = estimateWidth(text);
            const double scale = f.widthScale;
            const Matrix trm = mul({st.fs * st.th, 0, 0, st.fs, 0, st.ts}, mul(tm, st.ctm));
            const double adv = (w * scale * st.fs + st.tc + (nb == 1 && code == 32 ? st.tw : 0)) * st.th;
            const Matrix after = mul({1, 0, 0, 1, adv, 0}, mul(tm, st.ctm));
            addGlyph(trm, after, text);
            tm = mul({1, 0, 0, 1, adv, 0}, tm);
        }
    }

    void addGlyph(const Matrix& trm, const Matrix& after, const std::string& text) {
        if (glyphs_.size() >= max_) throw PdfTextTooLong();
        const double dx = trm[0], dy = trm[1];
        int dir = 0;
        if (std::fabs(dx) >= std::fabs(dy)) dir = dx >= 0 ? 0 : 180;
        else dir = dy > 0 ? 90 : 270;
        auto rot = [dir](double x, double y) -> std::pair<double, double> {
            switch (dir) {
                case 90: return {y, -x};
                case 180: return {-x, -y};
                case 270: return {-y, x};
                default: return {x, y};
            }
        };
        const auto [x, y] = rot(trm[4], trm[5]);
        const double x2 = rot(after[4], after[5]).first;
        double size = std::hypot(trm[2], trm[3]);
        if (size < 0.01) size = 1;
        bool space = !text.empty() && text.find_first_not_of(" \t\r\n\xC2\xA0") == std::string::npos;
        if (text == "\xC2\xA0") space = true;
        Glyph g{x, y, x2 - x, size, text, space, dir};
        glyphs_.push_back(std::move(g));
    }

    void run(const std::string& data, const Obj& resources, State& st, int depth) {
        if (depth > 8) return;
        Lexer lx(data, 0);
        std::vector<Obj> args;
        std::vector<State> stack;
        Matrix tm = kIdentity, tlm = kIdentity;
        while (!lx.atEnd()) {
            Obj o;
            const size_t at = lx.pos();
            try {
                o = lx.object(false);
            } catch (const std::runtime_error&) {
                // A syntax error mid-stream: drop the operands and read on, as viewers do.
                lx.seek(at + 1);
                args.clear();
                continue;
            }
            if (o.t != Obj::T::Op) {
                if (args.size() < 64) args.push_back(std::move(o));
                continue;
            }
            if (o.s.empty()) {
                args.clear();
                continue;
            }
            const std::string& op = o.s;
            auto num = [&](size_t i) { return i < args.size() && args[i].isNum() ? args[i].num : 0.0; };
            if (op == "BT") {
                tm = tlm = kIdentity;
            } else if (op == "Tf" && args.size() >= 2) {
                st.font = args[0].isName() ? loadFont(resources, args[0].s) : nullptr;
                st.fs = num(1);
            } else if (op == "Tc") {
                st.tc = num(0);
            } else if (op == "Tw") {
                st.tw = num(0);
            } else if (op == "Tz") {
                st.th = num(0) / 100.0;
            } else if (op == "TL") {
                st.tl = num(0);
            } else if (op == "Ts") {
                st.ts = num(0);
            } else if (op == "Td" || op == "TD") {
                if (op == "TD") st.tl = -num(1);
                tlm = mul({1, 0, 0, 1, num(0), num(1)}, tlm);
                tm = tlm;
            } else if (op == "Tm" && args.size() >= 6) {
                tlm = {num(0), num(1), num(2), num(3), num(4), num(5)};
                tm = tlm;
            } else if (op == "T*") {
                tlm = mul({1, 0, 0, 1, 0, -st.tl}, tlm);
                tm = tlm;
            } else if (op == "Tj" && !args.empty() && args[0].t == Obj::T::Str) {
                show(st, tm, args[0].s);
            } else if ((op == "'" || op == "\"") && !args.empty()) {
                if (op == "\"" && args.size() >= 3) {
                    st.tw = num(0);
                    st.tc = num(1);
                }
                tlm = mul({1, 0, 0, 1, 0, -st.tl}, tlm);
                tm = tlm;
                if (args.back().t == Obj::T::Str) show(st, tm, args.back().s);
            } else if (op == "TJ" && !args.empty() && args[0].t == Obj::T::Arr) {
                for (const Obj& part : *args[0].arr) {
                    if (part.t == Obj::T::Str) {
                        show(st, tm, part.s);
                    } else if (part.isNum()) {
                        tm = mul({1, 0, 0, 1, -part.num / 1000.0 * st.fs * st.th, 0}, tm);
                    }
                }
            } else if (op == "cm" && args.size() >= 6) {
                st.ctm = mul({num(0), num(1), num(2), num(3), num(4), num(5)}, st.ctm);
            } else if (op == "q") {
                if (stack.size() < 256) stack.push_back(st);
            } else if (op == "Q") {
                if (!stack.empty()) {
                    st = stack.back();
                    stack.pop_back();
                }
            } else if (op == "Do" && !args.empty() && args[0].isName()) {
                const Obj xobjs = doc_.resolve(resources.get("XObject") ? *resources.get("XObject") : Obj());
                const Obj* ref = xobjs.get(args[0].s);
                // A form drawing itself, or drawn many times over, can't run forever.
                const bool loop = ref && ref->t == Obj::T::Ref && activeForms_.count(ref->ref);
                if (ref && !loop && ++formRuns_ <= 10000) {
                    const Obj x = doc_.resolve(*ref);
                    if (x.t == Obj::T::Stream && x.get("Subtype") && x.get("Subtype")->isName("Form")) {
                        State inner = st;
                        const Obj m = doc_.resolve(x.get("Matrix") ? *x.get("Matrix") : Obj());
                        if (m.t == Obj::T::Arr && m.arr->size() >= 6) {
                            Matrix fm;
                            for (int k = 0; k < 6; ++k) fm[k] = doc_.resolve((*m.arr)[k]).num;
                            inner.ctm = mul(fm, inner.ctm);
                        }
                        const Obj res = doc_.resolve(x.get("Resources") ? *x.get("Resources") : Obj());
                        if (ref->t == Obj::T::Ref) activeForms_.insert(ref->ref);
                        run(doc_.streamData(x), res.dict ? res : resources, inner, depth + 1);
                        if (ref->t == Obj::T::Ref) activeForms_.erase(ref->ref);
                    }
                }
            } else if (op == "BI") {
                // Inline image: binary data runs from ID to EI.
                const size_t id = data.find("ID", lx.pos());
                size_t p = id == std::string::npos ? data.size() : id + 3;
                for (; p + 2 <= data.size(); ++p) {
                    if (data.compare(p, 2, "EI") == 0 && isWhite(data[p - 1]) &&
                        (p + 2 == data.size() || isWhite(data[p + 2]))) {
                        break;
                    }
                }
                lx.seek(std::min(data.size(), p + 2));
            }
            args.clear();
        }
    }

    std::string layout() {
        if (glyphs_.empty()) return std::string();
        std::map<int, size_t> dirCount;
        for (const Glyph& g : glyphs_) if (!g.space) ++dirCount[g.dir];
        std::vector<int> dirs;
        for (const auto& [d, n] : dirCount) dirs.push_back(d);
        std::sort(dirs.begin(), dirs.end(), [&](int a, int b) { return dirCount[a] > dirCount[b]; });
        std::string out;
        for (int dir : dirs) {
            std::vector<const Glyph*> gs;
            for (const Glyph& g : glyphs_) if (g.dir == dir) gs.push_back(&g);
            out += layoutDirection(gs);
            if (out.size() > max_) throw PdfTextTooLong();
        }
        return out;
    }

    enum class Bidi { Right, Left, Neutral };

    static Bidi bidiClass(const std::string& t) {
        for (size_t i = 0; i < t.size();) {
            const unsigned char c = t[i];
            uint32_t cp = c;
            int len = 1;
            if (c >= 0xF0) { cp = c & 0x07; len = 4; }
            else if (c >= 0xE0) { cp = c & 0x0F; len = 3; }
            else if (c >= 0xC0) { cp = c & 0x1F; len = 2; }
            for (int k = 1; k < len && i + k < t.size(); ++k) cp = (cp << 6) | (t[i + k] & 0x3F);
            i += len;
            if ((cp >= 0x0590 && cp <= 0x08FF && !(cp >= 0x0660 && cp <= 0x066C) && !(cp >= 0x06F0 && cp <= 0x06F9)) ||
                (cp >= 0xFB1D && cp <= 0xFDFF) || (cp >= 0xFE70 && cp <= 0xFEFF)) {
                return Bidi::Right;
            }
            if (cp >= 0x80 || std::isalnum(static_cast<int>(cp))) return Bidi::Left;
        }
        return Bidi::Neutral;
    }

    // Glyphs come left to right; a mostly right-to-left line reads from the right, with its
    // runs of Latin letters and digits kept left to right.
    static std::string logicalOrder(std::vector<std::string> parts) {
        std::vector<Bidi> cls;
        size_t right = 0, left = 0;
        for (const auto& p : parts) {
            cls.push_back(bidiClass(p));
            if (cls.back() == Bidi::Right) ++right;
            else if (cls.back() == Bidi::Left) ++left;
        }
        if (right > left) {
            std::reverse(parts.begin(), parts.end());
            std::reverse(cls.begin(), cls.end());
            for (size_t i = 0; i < parts.size();) {
                if (cls[i] != Bidi::Left) {
                    ++i;
                    continue;
                }
                size_t j = i, lastLeft = i;
                while (j < parts.size() && cls[j] != Bidi::Right) {
                    if (cls[j] == Bidi::Left) lastLeft = j;
                    ++j;
                }
                std::reverse(parts.begin() + static_cast<long>(i), parts.begin() + static_cast<long>(lastLeft) + 1);
                i = j;
            }
        }
        std::string out;
        for (const auto& p : parts) out += p;
        return out;
    }

    static std::string layoutDirection(std::vector<const Glyph*> gs) {
        // Lines top to bottom; a glyph joins a line whose baseline is within half its size.
        std::stable_sort(gs.begin(), gs.end(), [](const Glyph* a, const Glyph* b) { return a->y > b->y; });
        struct Line {
            double y, size;
            std::vector<const Glyph*> glyphs;
        };
        std::vector<Line> lines;
        for (const Glyph* g : gs) {
            if (!lines.empty() && std::fabs(lines.back().y - g->y) < 0.5 * std::min(lines.back().size, g->size)) {
                lines.back().glyphs.push_back(g);
                if (!g->space) lines.back().size = std::max(lines.back().size, g->size);
            } else {
                lines.push_back({g->y, g->size, {g}});
            }
        }
        std::string out;
        double prevY = 0, prevSize = 0;
        bool first = true;
        for (Line& line : lines) {
            std::stable_sort(line.glyphs.begin(), line.glyphs.end(), [](const Glyph* a, const Glyph* b) {
                return a->x < b->x;
            });
            std::vector<std::string> parts;
            double end = -1e300;
            bool pendingSpace = false;
            const Glyph* last = nullptr;
            for (const Glyph* g : line.glyphs) {
                if (g->space || g->text.empty()) {
                    // A space drawn over the glyph before it (as some PDFs do) is not a word break.
                    if (g->x >= end - 0.1 * g->size) {
                        pendingSpace = pendingSpace || g->space;
                        end = std::max(end, g->x + g->width);
                    }
                    continue;
                }
                // Fake bold draws each glyph twice at almost the same spot.
                if (last && last->text == g->text &&
                    std::fabs(last->x - g->x) < std::min(0.3 * g->width, 0.1 * g->size)) {
                    continue;
                }
                const double gap = g->x - end;
                if (!parts.empty()) {
                    if (gap > 2.5 * g->size) parts.emplace_back("    ");
                    else if (pendingSpace || gap > 0.2 * g->size) parts.emplace_back(" ");
                }
                parts.push_back(g->text);
                end = std::max(end, g->x + g->width);
                pendingSpace = false;
                last = g;
            }
            const std::string text = logicalOrder(parts);
            if (text.empty()) continue;
            if (!first && prevY - line.y > 2.0 * std::max(prevSize, line.size)) out += '\n';
            out += text;
            out += '\n';
            prevY = line.y;
            prevSize = line.size;
            first = false;
        }
        return out;
    }

    Document& doc_;
    size_t max_;
    std::vector<Glyph> glyphs_;
    std::unordered_map<std::string, std::shared_ptr<Font>> fontCache_;
    std::set<int> activeForms_;
    size_t formRuns_ = 0;
};

void collectPages(Document& doc, const Obj& node, Obj resources, std::vector<std::pair<Obj, Obj>>& pages,
                  std::set<int>& seen, int depth) {
    if (depth > 64 || pages.size() > 100000) return;
    if (const Obj* r = node.get("Resources")) {
        const Obj res = doc.resolve(*r);
        if (res.dict) resources = res;
    }
    const Obj* kids = node.get("Kids");
    const Obj* type = node.get("Type");
    if (kids && !(type && type->isName("Page"))) {
        const Obj k = doc.resolve(*kids);
        if (k.t != Obj::T::Arr) return;
        for (const Obj& kid : *k.arr) {
            if (kid.t == Obj::T::Ref && !seen.insert(kid.ref).second) continue;
            Obj child;
            try {
                child = doc.resolve(kid);
            } catch (const std::runtime_error&) {
                continue;
            }
            if (child.dict) collectPages(doc, child, resources, pages, seen, depth + 1);
        }
        return;
    }
    pages.emplace_back(node, resources);
}

}  // namespace

namespace {

// ---------------------------------------------------------------------------
// Pictures on a page

constexpr size_t kMaxPixelBytes = 96u * 1024 * 1024;  // decoded pixels of one picture
constexpr size_t kMaxSentBytes = 6u * 1024 * 1024;    // one picture as handed to the model
constexpr int kMinPictureSide = 64;                   // smaller is a logo or a rule, not a page

std::uint32_t crc32Of(const std::string& data, std::uint32_t crc = 0) {
    static const std::array<std::uint32_t, 256> table = [] {
        std::array<std::uint32_t, 256> t{};
        for (std::uint32_t n = 0; n < 256; ++n) {
            std::uint32_t c = n;
            for (int k = 0; k < 8; ++k) c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
            t[n] = c;
        }
        return t;
    }();
    crc = ~crc;
    for (unsigned char b : data) crc = table[(crc ^ b) & 0xFF] ^ (crc >> 8);
    return ~crc;
}

void putBe32(std::string& out, std::uint32_t v) {
    for (int shift = 24; shift >= 0; shift -= 8) out += static_cast<char>((v >> shift) & 0xFF);
}

// An 8-bit gray (channels 1) or RGB (channels 3) picture as a PNG. The pixel data is stored,
// not compressed: a few megabytes at most, and no encoder to get wrong.
std::string pngOf(const std::string& pixels, int width, int height, int channels) {
    const size_t row = static_cast<size_t>(width) * static_cast<size_t>(channels);
    std::string raw;
    raw.reserve((row + 1) * static_cast<size_t>(height));
    for (int y = 0; y < height; ++y) {
        raw += '\0';  // filter: none
        raw.append(pixels, static_cast<size_t>(y) * row, row);
    }
    std::string z = "\x78\x01";
    std::uint32_t a = 1, b = 0;
    for (unsigned char c : raw) {
        a = (a + c) % 65521;
        b = (b + a) % 65521;
    }
    for (size_t at = 0; at < raw.size() || at == 0; at += 65535) {
        const size_t n = (std::min<size_t>)(65535, raw.size() - at);
        z += static_cast<char>(at + n >= raw.size() ? 1 : 0);
        z += static_cast<char>(n & 0xFF);
        z += static_cast<char>(n >> 8);
        z += static_cast<char>(~n & 0xFF);
        z += static_cast<char>((~n >> 8) & 0xFF);
        z.append(raw, at, n);
        if (raw.empty()) break;
    }
    putBe32(z, (b << 16) | a);
    std::string png("\x89PNG\r\n\x1a\n", 8);
    const auto chunk = [&png](const char* type, const std::string& body) {
        putBe32(png, static_cast<std::uint32_t>(body.size()));
        const std::string typed = std::string(type, 4) + body;
        png += typed;
        putBe32(png, crc32Of(typed));
    };
    std::string header;
    putBe32(header, static_cast<std::uint32_t>(width));
    putBe32(header, static_cast<std::uint32_t>(height));
    header += '\x08';
    header += static_cast<char>(channels == 1 ? 0 : 2);
    header.append(3, '\0');
    chunk("IHDR", header);
    chunk("IDAT", z);
    chunk("IEND", "");
    return png;
}

// How a picture's samples map to colour: channels in the stored data, and a palette when indexed.
struct ColorModel {
    int channels = 0;      // samples a pixel, as stored
    int outChannels = 0;   // 1 gray or 3 RGB once decoded
    bool cmyk = false;
    std::string palette;   // indexed: outChannels bytes an entry
    bool ok = false;
};

ColorModel colorModelOf(Document& doc, const Obj& space, int depth = 0) {
    ColorModel m;
    const Obj cs = doc.resolve(space);
    const auto plain = [&m](int channels) {
        m.channels = channels;
        m.outChannels = channels == 1 ? 1 : 3;
        m.cmyk = channels == 4;
        m.ok = true;
    };
    if (cs.t == Obj::T::Name) {
        if (cs.s == "DeviceGray" || cs.s == "G" || cs.s == "CalGray") plain(1);
        else if (cs.s == "DeviceRGB" || cs.s == "RGB" || cs.s == "CalRGB") plain(3);
        else if (cs.s == "DeviceCMYK" || cs.s == "CMYK") plain(4);
        return m;
    }
    if (cs.t != Obj::T::Arr || cs.arr->empty() || depth > 2) return m;
    const Obj kind = doc.resolve((*cs.arr)[0]);
    if (!kind.isName()) return m;
    if (kind.s == "CalGray") plain(1);
    else if (kind.s == "CalRGB" || kind.s == "Lab") plain(3);
    else if (kind.s == "ICCBased" && cs.arr->size() >= 2) {
        const Obj profile = doc.resolve((*cs.arr)[1]);
        const int n = intOf(profile.get("N"), 0);
        if (n == 1 || n == 3 || n == 4) plain(n);
    } else if ((kind.s == "Indexed" || kind.s == "I") && cs.arr->size() >= 4) {
        const ColorModel base = colorModelOf(doc, (*cs.arr)[1], depth + 1);
        if (!base.ok || !base.palette.empty()) return m;
        const Obj lookup = doc.resolve((*cs.arr)[3]);
        const std::string table = lookup.t == Obj::T::Stream ? doc.streamData(lookup) : lookup.s;
        const size_t entries = table.size() / static_cast<size_t>(base.channels);
        if (entries == 0) return m;
        m.channels = 1;
        m.outChannels = base.outChannels;
        for (size_t e = 0; e < entries && e < 256; ++e) {
            const auto at = [&](int c) { return static_cast<unsigned char>(table[e * static_cast<size_t>(base.channels) + static_cast<size_t>(c)]); };
            if (base.channels == 1) {
                m.palette += static_cast<char>(at(0));
            } else if (base.channels == 3) {
                for (int c = 0; c < 3; ++c) m.palette += static_cast<char>(at(c));
            } else {
                for (int c = 0; c < 3; ++c) m.palette += static_cast<char>((255 - at(c)) * (255 - at(3)) / 255);
            }
        }
        m.ok = true;
    }
    return m;
}

// Plain pixel data as an 8-bit gray or RGB PNG, or false when it is not something to decode.
bool pixelsToPng(Document& doc, const Obj& image, const std::string& data, int width, int height, PdfImage& out) {
    const int bits = intOf(image.get("BitsPerComponent"), 8);
    if (bits != 1 && bits != 2 && bits != 4 && bits != 8 && bits != 16) return false;
    const ColorModel model = colorModelOf(doc, image.get("ColorSpace") ? *image.get("ColorSpace") : Obj());
    if (!model.ok) return false;
    const size_t w = static_cast<size_t>(width), h = static_cast<size_t>(height);
    const size_t rowBytes = (w * static_cast<size_t>(model.channels) * static_cast<size_t>(bits) + 7) / 8;
    if (data.size() < rowBytes * h) return false;
    // [1 0] on a gray picture swaps black and white, as a fax scan often does.
    bool invert = false;
    const Obj decode = doc.resolve(image.get("Decode") ? *image.get("Decode") : Obj());
    if (decode.t == Obj::T::Arr && decode.arr->size() >= 2 && model.palette.empty()) {
        invert = doc.resolve((*decode.arr)[0]).num > doc.resolve((*decode.arr)[1]).num;
    }
    const int outCh = model.outChannels;
    std::string pixels(w * h * static_cast<size_t>(outCh), '\0');
    const int maxSample = bits >= 8 ? 255 : (1 << bits) - 1;
    for (size_t y = 0; y < h; ++y) {
        const auto* row = reinterpret_cast<const unsigned char*>(data.data()) + y * rowBytes;
        size_t bit = 0;
        for (size_t x = 0; x < w; ++x) {
            int sample[4] = {0, 0, 0, 0};
            for (int c = 0; c < model.channels; ++c) {
                int v = 0;
                if (bits == 8) {
                    v = row[bit / 8];
                } else if (bits == 16) {
                    v = row[bit / 8];  // the high byte
                } else {
                    v = (row[bit / 8] >> (8 - bits - static_cast<int>(bit % 8))) & maxSample;
                }
                bit += static_cast<size_t>(bits);
                sample[c] = v;
            }
            char* px = &pixels[(y * w + x) * static_cast<size_t>(outCh)];
            if (!model.palette.empty()) {
                const size_t entry = static_cast<size_t>(sample[0]) * static_cast<size_t>(outCh);
                for (int c = 0; c < outCh; ++c) px[c] = entry + static_cast<size_t>(c) < model.palette.size() ? model.palette[entry + static_cast<size_t>(c)] : '\0';
                continue;
            }
            const auto wide = [&](int v) {
                int full = bits >= 8 ? v : v * 255 / maxSample;
                return invert ? 255 - full : full;
            };
            if (model.cmyk) {
                const int k = wide(sample[3]);
                for (int c = 0; c < 3; ++c) px[c] = static_cast<char>((255 - wide(sample[c])) * (255 - k) / 255);
            } else {
                for (int c = 0; c < outCh; ++c) px[c] = static_cast<char>(wide(sample[c]));
            }
        }
    }
    // Scale down by whole steps until it is small enough to send: each output pixel is the mean of a block.
    size_t factor = 1;
    while ((w / factor) * (h / factor) * static_cast<size_t>(outCh) > kMaxSentBytes) ++factor;
    size_t ow = w, oh = h;
    if (factor > 1) {
        ow = w / factor;
        oh = h / factor;
        std::string small(ow * oh * static_cast<size_t>(outCh), '\0');
        for (size_t y = 0; y < oh; ++y) {
            for (size_t x = 0; x < ow; ++x) {
                for (int c = 0; c < outCh; ++c) {
                    unsigned long sum = 0;
                    for (size_t dy = 0; dy < factor; ++dy) {
                        for (size_t dx = 0; dx < factor; ++dx) {
                            sum += static_cast<unsigned char>(
                                pixels[((y * factor + dy) * w + x * factor + dx) * static_cast<size_t>(outCh) + static_cast<size_t>(c)]);
                        }
                    }
                    small[(y * ow + x) * static_cast<size_t>(outCh) + static_cast<size_t>(c)] =
                        static_cast<char>(sum / (factor * factor));
                }
            }
        }
        pixels = std::move(small);
    }
    out.mime = "image/png";
    out.width = static_cast<int>(ow);
    out.height = static_cast<int>(oh);
    out.bytes = pngOf(pixels, out.width, out.height, outCh);
    return true;
}

struct PictureRef {
    Obj stream;
    long long area = 0;
};

void collectPictures(Document& doc, const Obj& resources, std::vector<PictureRef>& found, std::set<int>& seen, int depth) {
    if (depth > 3 || found.size() > 64) return;
    const Obj xobjs = doc.resolve(resources.get("XObject") ? *resources.get("XObject") : Obj());
    if (!xobjs.dict) return;
    for (const auto& [name, ref] : *xobjs.dict) {
        if (ref.t == Obj::T::Ref && !seen.insert(ref.ref).second) continue;
        Obj x;
        try {
            x = doc.resolve(ref);
        } catch (const std::runtime_error&) {
            continue;
        }
        if (x.t != Obj::T::Stream || !x.get("Subtype")) continue;
        if (x.get("Subtype")->isName("Form")) {
            const Obj inner = doc.resolve(x.get("Resources") ? *x.get("Resources") : Obj());
            if (inner.dict) collectPictures(doc, inner, found, seen, depth + 1);
            continue;
        }
        if (!x.get("Subtype")->isName("Image")) continue;
        const Obj mask = doc.resolve(x.get("ImageMask") ? *x.get("ImageMask") : Obj());
        if (mask.t == Obj::T::Bool && mask.num != 0) continue;  // a stencil, not a picture
        const int w = intOf(x.get("Width"), 0), h = intOf(x.get("Height"), 0);
        if (w < kMinPictureSide || h < kMinPictureSide) continue;
        found.push_back({x, static_cast<long long>(w) * h});
    }
}

}  // namespace

std::vector<PdfPageImages> pdfPageImages(const std::string& bytes, const std::vector<size_t>& wanted) {
    Document doc(bytes, kMaxPixelBytes);
    const Obj catalog = doc.resolve(*doc.trailerGet("Root"));
    const Obj root = doc.resolve(*catalog.get("Pages"));
    std::vector<std::pair<Obj, Obj>> pages;
    std::set<int> seenPages;
    if (const Obj* r = catalog.get("Pages"); r->t == Obj::T::Ref) seenPages.insert(r->ref);
    collectPages(doc, root, Obj(), pages, seenPages, 0);
    std::vector<PdfPageImages> out(pages.size());
    for (size_t index : wanted) {
        if (index >= pages.size()) continue;
        PdfPageImages& page = out[index];
        std::vector<PictureRef> found;
        std::set<int> seen;
        try {
            collectPictures(doc, pages[index].second, found, seen, 0);
        } catch (const std::runtime_error&) {
            continue;  // a damaged page has no pictures to offer
        }
        std::stable_sort(found.begin(), found.end(), [](const PictureRef& a, const PictureRef& b) { return a.area > b.area; });
        for (const PictureRef& ref : found) {
            if (page.images.size() >= 3) break;
            const int w = intOf(ref.stream.get("Width"), 0), h = intOf(ref.stream.get("Height"), 0);
            std::string data, codec;
            PdfImage image;
            bool read = false;
            try {
                if (static_cast<unsigned long long>(ref.area) * 4 > kMaxPixelBytes) {
                    codec = "a picture too large to decode";
                } else if (doc.imageData(ref.stream, data, codec)) {
                    if (codec == "DCTDecode") {
                        if (data.size() > 3 && data.compare(0, 2, "\xFF\xD8") == 0 && data.size() <= kMaxSentBytes) {
                            image.mime = "image/jpeg";
                            image.bytes = std::move(data);
                            image.width = w;
                            image.height = h;
                            read = true;
                        }
                    } else if (codec.empty()) {
                        read = pixelsToPng(doc, ref.stream, data, w, h, image);
                        if (!read) codec = "an unsupported colour layout";
                    }
                } else {
                    codec = "an unsupported filter chain";
                }
            } catch (const std::runtime_error&) {
                codec = "damaged picture data";
            }
            if (read) {
                page.images.push_back(std::move(image));
            } else {
                ++page.unreadable;
                page.codec = codec.empty() ? "an unknown format" : codec;
            }
        }
    }
    return out;
}

std::string inflate(const std::string& data, size_t maxBytes) {
    if (data.size() < 2) throw std::runtime_error("deflate data ends early");
    const auto* p = reinterpret_cast<const unsigned char*>(data.data());
    const bool zlib = (p[0] & 0x0F) == 8 && ((p[0] << 8) | p[1]) % 31 == 0;
    std::string out;
    Inflater inf(p + (zlib ? 2 : 0), data.size() - (zlib ? 2 : 0), maxBytes, out);
    inf.run();
    return out;
}

std::string inflateRaw(const std::string& data, size_t maxBytes) {
    std::string out;
    Inflater inf(reinterpret_cast<const unsigned char*>(data.data()), data.size(), maxBytes, out);
    inf.run();
    return out;
}

std::string pdfText(const std::string& bytes, size_t maxBytes) {
    Document doc(bytes, maxBytes);
    const Obj catalog = doc.resolve(*doc.trailerGet("Root"));
    const Obj root = doc.resolve(*catalog.get("Pages"));
    std::vector<std::pair<Obj, Obj>> pages;
    std::set<int> seen;
    if (const Obj* r = catalog.get("Pages"); r->t == Obj::T::Ref) seen.insert(r->ref);
    collectPages(doc, root, Obj(), pages, seen, 0);
    if (pages.empty()) throw std::runtime_error("it has no pages");
    PageReader reader(doc, maxBytes);
    std::string out;
    for (size_t i = 0; i < pages.size(); ++i) {
        try {
            out += reader.read(pages[i].first, pages[i].second);
        } catch (const PdfTextTooLong&) {
            throw;
        } catch (const std::runtime_error& e) {
            throw std::runtime_error("page " + std::to_string(i + 1) + " is damaged (" + e.what() + ")");
        }
        out += '\f';
        if (out.size() > maxBytes) throw PdfTextTooLong();
    }
    return out;
}

}  // namespace gaia::detail
