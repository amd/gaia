// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Image loading, MIME detection, and RFC 4648 base64 encoding for VLM support.

#include "gaia/types.h"

#include "text_util.h"

#include "stb_image.h"
#include "stb_image_write.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <cstdio>
#include <memory>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <sys/stat.h>
#include <system_error>

#if defined(_WIN32)
  #include <io.h>
#else
  #include <fcntl.h>
  #include <unistd.h>
#endif

namespace gaia {

// ---- RFC 4648 base64 (standard alphabet, padded) ----

static const char kB64Alphabet[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

std::string base64Encode(const std::uint8_t* data, std::size_t size) {
    if (size == 0 || data == nullptr) {
        return {};
    }
    std::string out;
    out.reserve(((size + 2) / 3) * 4);

    std::size_t i = 0;
    while (i + 3 <= size) {
        std::uint32_t n = (static_cast<std::uint32_t>(data[i]) << 16) |
                          (static_cast<std::uint32_t>(data[i + 1]) << 8) |
                          static_cast<std::uint32_t>(data[i + 2]);
        out.push_back(kB64Alphabet[(n >> 18) & 0x3F]);
        out.push_back(kB64Alphabet[(n >> 12) & 0x3F]);
        out.push_back(kB64Alphabet[(n >> 6)  & 0x3F]);
        out.push_back(kB64Alphabet[ n        & 0x3F]);
        i += 3;
    }
    std::size_t rem = size - i;
    if (rem == 1) {
        std::uint32_t n = static_cast<std::uint32_t>(data[i]) << 16;
        out.push_back(kB64Alphabet[(n >> 18) & 0x3F]);
        out.push_back(kB64Alphabet[(n >> 12) & 0x3F]);
        out.push_back('=');
        out.push_back('=');
    } else if (rem == 2) {
        std::uint32_t n = (static_cast<std::uint32_t>(data[i]) << 16) |
                          (static_cast<std::uint32_t>(data[i + 1]) << 8);
        out.push_back(kB64Alphabet[(n >> 18) & 0x3F]);
        out.push_back(kB64Alphabet[(n >> 12) & 0x3F]);
        out.push_back(kB64Alphabet[(n >> 6)  & 0x3F]);
        out.push_back('=');
    }
    return out;
}

// ---- MIME whitelist ----

static bool isAllowedMime(const std::string& m) {
    return m == "image/png"  || m == "image/jpeg" || m == "image/gif" ||
           m == "image/webp" || m == "image/bmp";
}

std::string npuImageRefusal(const std::string& modelId, const std::string& mimeType) {
    const bool npu = detail::endsWith(detail::lowerAscii(modelId), "-flm");
    if (!npu || mimeType == "image/png" || mimeType == "image/jpeg" || mimeType == "image/webp") return {};
    return "The NPU model reads PNG, JPEG and WebP images only, and this one is " + mimeType +
           ". Ask the user for a PNG or JPEG copy.";
}

// ---- Image factories ----

Image Image::fromBytes(std::vector<std::uint8_t> bytes, const std::string& mimeType) {
    if (bytes.empty()) {
        throw std::invalid_argument("Image::fromBytes: empty bytes");
    }
    std::string mime;
    if (!mimeType.empty()) {
        if (!isAllowedMime(mimeType)) {
            throw std::invalid_argument(
                "Image::fromBytes: mimeType not in whitelist (png/jpeg/gif/webp/bmp)");
        }
        mime = mimeType;
    } else {
        mime = detectImageMimeType(bytes.data(), bytes.size());
        if (mime.empty()) {
            throw std::invalid_argument(
                "Image::fromBytes: unrecognized image format — "
                "pass an explicit mimeType (png/jpeg/gif/webp/bmp)");
        }
    }
    Image img;
    img.bytes_ = std::move(bytes);
    img.mimeType_ = std::move(mime);
    return img;
}

static std::vector<std::uint8_t> readFileBytesSecure(const std::string& path) {
    namespace fs = std::filesystem;
    std::error_code ec;
    const fs::path filePath = fs::u8path(path);  // UTF-8, or a non-ASCII name fails on Windows
    fs::file_status st = fs::symlink_status(filePath, ec);
    if (ec) {
        throw std::runtime_error("Image::fromFile: cannot stat path");
    }
    if (!fs::exists(st)) {
        throw std::runtime_error("Image::fromFile: file does not exist");
    }
    // Reject symlinks, directories, FIFOs, devices — regular files only.
    if (!fs::is_regular_file(st)) {
        throw std::invalid_argument("Image::fromFile: not a regular file");
    }

    // Open with no-follow where supported (POSIX); on Windows plain fstream.
#if defined(O_NOFOLLOW) && !defined(_WIN32)
    int fd = ::open(path.c_str(), O_RDONLY | O_NOFOLLOW);
    if (fd < 0) {
        // ELOOP means the path is (or became) a symlink — surface as security rejection.
        throw std::runtime_error("Image::fromFile: cannot open file");
    }
    // RAII guard — closes fd on any early-exit (exception or return).
    struct FdGuard {
        int fd;
        ~FdGuard() noexcept { if (fd >= 0) ::close(fd); }
    } fdGuard{fd};

    struct stat sb;
    if (::fstat(fd, &sb) != 0) {
        throw std::runtime_error("Image::fromFile: fstat failed");
    }
    if (!S_ISREG(sb.st_mode)) {
        throw std::invalid_argument("Image::fromFile: not a regular file (post-open)");
    }
    auto sz = static_cast<std::uintmax_t>(sb.st_size);
    if (sz == 0) {
        throw std::invalid_argument("Image::fromFile: empty file");
    }
    if (sz > static_cast<std::uintmax_t>(GAIA_MAX_IMAGE_BYTES)) {
        throw std::invalid_argument("Image::fromFile: file exceeds GAIA_MAX_IMAGE_BYTES");
    }
    // Allocation after the cap check (≤ 20 MiB): vector ctor may throw
    // std::bad_alloc; FdGuard ensures fd is closed even in that case.
    std::vector<std::uint8_t> bytes(static_cast<std::size_t>(sz));
    std::size_t total = 0;
    while (total < bytes.size()) {
        ssize_t n = ::read(fd, bytes.data() + total, bytes.size() - total);
        if (n <= 0) {
            throw std::runtime_error("Image::fromFile: read failed");
        }
        total += static_cast<std::size_t>(n);
    }
    return bytes;
#else
    std::uintmax_t sz = fs::file_size(filePath, ec);
    if (ec) throw std::runtime_error("Image::fromFile: file_size failed");
    if (sz == 0) throw std::invalid_argument("Image::fromFile: empty file");
    if (sz > static_cast<std::uintmax_t>(GAIA_MAX_IMAGE_BYTES)) {
        throw std::invalid_argument("Image::fromFile: file exceeds GAIA_MAX_IMAGE_BYTES");
    }
    std::ifstream f(filePath, std::ios::binary);
    if (!f.is_open()) {
        throw std::runtime_error("Image::fromFile: cannot open file");
    }
    std::vector<std::uint8_t> bytes(static_cast<std::size_t>(sz));
    f.read(reinterpret_cast<char*>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
    if (!f) throw std::runtime_error("Image::fromFile: read failed");
    return bytes;
#endif
}

Image Image::fromFile(const std::string& path) {
    auto bytes = readFileBytesSecure(path);
    std::string mime = detectImageMimeType(bytes.data(), bytes.size());
    if (mime.empty()) {
        throw std::invalid_argument(
            "Image::fromFile: unrecognized image format — "
            "supported: png, jpeg, gif, webp, bmp");
    }
    Image img;
    img.bytes_ = std::move(bytes);
    img.mimeType_ = std::move(mime);
    return img;
}

std::string Image::toDataUri() const {
    std::string uri = "data:";
    uri += mimeType_;
    uri += ";base64,";
    uri += base64Encode(bytes_.data(), bytes_.size());
    return uri;
}

ContentPart Image::toContentPart() const {
    return ContentPart::makeImageUrl(toDataUri());
}

namespace {
// Width and height from a WebP header (VP8, VP8L or VP8X), when the bytes hold one.
std::optional<std::pair<int, int>> webpDimensions(const std::vector<std::uint8_t>& b) {
    if (b.size() < 30 || std::memcmp(b.data(), "RIFF", 4) != 0 || std::memcmp(b.data() + 8, "WEBP", 4) != 0) {
        return std::nullopt;
    }
    const auto le24 = [&b](std::size_t at) {
        return static_cast<int>(b[at]) | (static_cast<int>(b[at + 1]) << 8) | (static_cast<int>(b[at + 2]) << 16);
    };
    if (std::memcmp(b.data() + 12, "VP8X", 4) == 0) return std::make_pair(le24(24) + 1, le24(27) + 1);
    if (std::memcmp(b.data() + 12, "VP8 ", 4) == 0) {
        if (b[23] != 0x9d || b[24] != 0x01 || b[25] != 0x2a) return std::nullopt;
        const int w = (static_cast<int>(b[26]) | (static_cast<int>(b[27]) << 8)) & 0x3fff;
        const int h = (static_cast<int>(b[28]) | (static_cast<int>(b[29]) << 8)) & 0x3fff;
        return std::make_pair(w, h);
    }
    if (std::memcmp(b.data() + 12, "VP8L", 4) == 0) {
        if (b[20] != 0x2f) return std::nullopt;
        const std::uint32_t bits = static_cast<std::uint32_t>(b[21]) | (static_cast<std::uint32_t>(b[22]) << 8) |
                                   (static_cast<std::uint32_t>(b[23]) << 16) | (static_cast<std::uint32_t>(b[24]) << 24);
        return std::make_pair(static_cast<int>(bits & 0x3fff) + 1, static_cast<int>((bits >> 14) & 0x3fff) + 1);
    }
    return std::nullopt;
}
}  // namespace

Image Image::fitWithin(std::size_t maxPixels) const {
    if (maxPixels == 0) throw std::invalid_argument("Image::fitWithin: maxPixels must be positive");
    if (mimeType_ == "image/webp") {  // stb has no WebP decoder: the header still says how big it is
        if (const auto dims = webpDimensions(bytes_)) {
            const std::size_t pixels = static_cast<std::size_t>(dims->first) * static_cast<std::size_t>(dims->second);
            if (pixels > maxPixels) {
                throw std::invalid_argument("Image::fitWithin: this WebP is " + std::to_string(dims->first) + "x" +
                                            std::to_string(dims->second) + ", over the " + std::to_string(maxPixels) +
                                            " pixels a model is sent, and a WebP can't be shrunk here. Convert it to "
                                            "PNG or JPEG and try again.");
            }
        }
        return *this;
    }
    const int inSize = static_cast<int>((std::min)(bytes_.size(), static_cast<std::size_t>(INT32_MAX)));
    int w = 0, h = 0, comp = 0;
    if (!stbi_info_from_memory(bytes_.data(), inSize, &w, &h, &comp) || w <= 0 || h <= 0) {
        throw std::invalid_argument(std::string("Image::fitWithin: can't read the image: ") +
                                    stbi_failure_reason());
    }
    const std::size_t pixels = static_cast<std::size_t>(w) * static_cast<std::size_t>(h);
    if (pixels <= maxPixels) return *this;

    // floor(w*s) * floor(h*s) <= w*h*s*s = maxPixels, so the result always fits.
    const double scale = std::sqrt(static_cast<double>(maxPixels) / static_cast<double>(pixels));
    const int nw = (std::max)(1, static_cast<int>(std::floor(w * scale)));
    const int nh = (std::max)(1, static_cast<int>(std::floor(h * scale)));

    int n = 0;
    std::unique_ptr<stbi_uc, void (*)(void*)> px(stbi_load_from_memory(bytes_.data(), inSize, &w, &h, &n, 4),
                                                 stbi_image_free);
    if (!px) {
        throw std::invalid_argument(std::string("Image::fitWithin: can't decode the image: ") +
                                    stbi_failure_reason());
    }

    // Area average: each output pixel is the mean of the source block it covers,
    // with transparency flattened onto white, as the Python path does.
    std::vector<std::uint8_t> out(static_cast<std::size_t>(nw) * static_cast<std::size_t>(nh) * 3);
    for (int y = 0; y < nh; ++y) {
        const int y0 = static_cast<int>(static_cast<std::int64_t>(y) * h / nh);
        const int y1 = (std::max)(y0 + 1, static_cast<int>(static_cast<std::int64_t>(y + 1) * h / nh));
        for (int x = 0; x < nw; ++x) {
            const int x0 = static_cast<int>(static_cast<std::int64_t>(x) * w / nw);
            const int x1 = (std::max)(x0 + 1, static_cast<int>(static_cast<std::int64_t>(x + 1) * w / nw));
            std::uint64_t sum[3] = {0, 0, 0};
            for (int sy = y0; sy < y1; ++sy) {
                const stbi_uc* p = px.get() + (static_cast<std::size_t>(sy) * static_cast<std::size_t>(w) +
                                               static_cast<std::size_t>(x0)) * 4;
                for (int sx = x0; sx < x1; ++sx, p += 4) {
                    const unsigned a = p[3];
                    for (int c = 0; c < 3; ++c) sum[c] += (p[c] * a + 255u * (255u - a)) / 255u;
                }
            }
            const std::uint64_t count = static_cast<std::uint64_t>(y1 - y0) * static_cast<std::uint64_t>(x1 - x0);
            std::uint8_t* o = &out[(static_cast<std::size_t>(y) * static_cast<std::size_t>(nw) +
                                    static_cast<std::size_t>(x)) * 3];
            for (int c = 0; c < 3; ++c) o[c] = static_cast<std::uint8_t>((sum[c] + count / 2) / count);
        }
    }

    std::vector<std::uint8_t> png;
    const auto sink = [](void* ctx, void* data, int size) {
        auto* v = static_cast<std::vector<std::uint8_t>*>(ctx);
        const auto* b = static_cast<const std::uint8_t*>(data);
        v->insert(v->end(), b, b + size);
    };
    if (!stbi_write_png_to_func(sink, &png, nw, nh, 3, out.data(), nw * 3) || png.empty()) {
        throw std::runtime_error("Image::fitWithin: PNG encoding failed");
    }
    Image img;
    img.bytes_ = std::move(png);
    img.mimeType_ = "image/png";
    return img;
}

} // namespace gaia
