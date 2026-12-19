// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Unit tests for gaia::Image and gaia::base64Encode (Ttest2).

#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/types.h>

#include <cstdint>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#ifndef GAIA_TEST_FIXTURES_DIR
#define GAIA_TEST_FIXTURES_DIR "cpp/tests/fixtures"
#endif

using namespace gaia;

static std::string fixturePath(const std::string& name) {
    return std::string(GAIA_TEST_FIXTURES_DIR) + "/" + name;
}

// FastFlowLM 1.0.15 answers 400 to GIF and BMP.
TEST(ImageTest, AnNpuModelIsNotSentAGifOrBmp) {
    EXPECT_NE(npuImageRefusal("gemma4-it-e4b-FLM", "image/gif"), "");
    EXPECT_NE(npuImageRefusal("QWEN4-35B-A3B-flm", "image/bmp"), "");
    for (const char* ok : {"image/png", "image/jpeg", "image/webp"}) {
        EXPECT_EQ(npuImageRefusal("gemma4-it-e4b-FLM", ok), "") << ok;
    }
    EXPECT_EQ(npuImageRefusal("Gemma-4-E4B-it-GGUF", "image/gif"), "");
}

// ---- Base64 (AC-5) ----

// A 24-bit BMP of one colour: the simplest file a decoder reads.
static std::vector<std::uint8_t> solidBmp(int width, int height, std::uint8_t r, std::uint8_t g, std::uint8_t b) {
    const int rowBytes = (width * 3 + 3) & ~3;
    const std::uint32_t pixelBytes = static_cast<std::uint32_t>(rowBytes) * static_cast<std::uint32_t>(height);
    const std::uint32_t fileSize = 54 + pixelBytes;
    std::vector<std::uint8_t> out;
    out.reserve(fileSize);
    auto u16 = [&](std::uint16_t v) { out.push_back(v & 0xFF); out.push_back(v >> 8); };
    auto u32 = [&](std::uint32_t v) { for (int i = 0; i < 4; ++i) out.push_back((v >> (8 * i)) & 0xFF); };
    out.push_back('B'); out.push_back('M');
    u32(fileSize); u32(0); u32(54);
    u32(40); u32(static_cast<std::uint32_t>(width)); u32(static_cast<std::uint32_t>(height));
    u16(1); u16(24); u32(0); u32(pixelBytes); u32(2835); u32(2835); u32(0); u32(0);
    for (int y = 0; y < height; ++y) {
        for (int x = 0; x < width; ++x) { out.push_back(b); out.push_back(g); out.push_back(r); }
        for (int pad = width * 3; pad < rowBytes; ++pad) out.push_back(0);
    }
    return out;
}

// Width and height from a PNG's IHDR chunk.
static std::pair<std::uint32_t, std::uint32_t> pngSize(const std::vector<std::uint8_t>& png) {
    auto be32 = [&](std::size_t at) {
        return (static_cast<std::uint32_t>(png[at]) << 24) | (static_cast<std::uint32_t>(png[at + 1]) << 16) |
               (static_cast<std::uint32_t>(png[at + 2]) << 8) | static_cast<std::uint32_t>(png[at + 3]);
    };
    EXPECT_GE(png.size(), 24u);
    return {be32(16), be32(20)};
}

TEST(ImageTest, FitWithinLeavesAnImageWithinTheCapUntouched) {
    const auto bmp = solidBmp(640, 480, 220, 20, 20);
    const Image img = Image::fromBytes(bmp);
    const Image same = img.fitWithin();
    EXPECT_EQ(same.bytes(), bmp);
    EXPECT_EQ(same.mimeType(), "image/bmp");
}

TEST(ImageTest, FitWithinShrinksAScreenshotToTheCapKeepingItsShape) {
    const Image img = Image::fromBytes(solidBmp(1400, 900, 220, 20, 20));
    const Image small = img.fitWithin();
    EXPECT_EQ(small.mimeType(), "image/png");
    const auto [w, h] = pngSize(small.bytes());
    EXPECT_LE(static_cast<std::size_t>(w) * h, Image::kMaxModelPixels);
    EXPECT_GE(static_cast<std::size_t>(w) * h, Image::kMaxModelPixels * 97 / 100);
    EXPECT_NEAR(static_cast<double>(w) / h, 1400.0 / 900.0, 0.01);
    // Already within the cap: a second pass changes nothing.
    EXPECT_EQ(small.fitWithin().bytes(), small.bytes());
}

TEST(ImageTest, FitWithinHonoursASmallerCap) {
    const Image img = Image::fromBytes(solidBmp(1000, 1000, 10, 200, 10));
    const auto [w, h] = pngSize(img.fitWithin(10000).bytes());
    EXPECT_LE(w * h, 10000u);
    EXPECT_GE(w * h, 9000u);
}

TEST(ImageTest, FitWithinPassesWebPThroughUndecoded) {
    const std::vector<std::uint8_t> webp = {'R', 'I', 'F', 'F', 0, 0, 0, 0, 'W', 'E', 'B', 'P', 'V', 'P', '8', ' '};
    const Image img = Image::fromBytes(webp);
    EXPECT_EQ(img.fitWithin().bytes(), webp);
}

namespace {
std::vector<std::uint8_t> vp8xHeader(int w, int h) {
    std::vector<std::uint8_t> b = {'R', 'I', 'F', 'F', 0, 0, 0, 0, 'W', 'E', 'B', 'P', 'V', 'P', '8', 'X', 10, 0, 0, 0, 0x10, 0, 0, 0};
    for (int v : {w - 1, h - 1}) {
        b.push_back(static_cast<std::uint8_t>(v & 0xff));
        b.push_back(static_cast<std::uint8_t>((v >> 8) & 0xff));
        b.push_back(static_cast<std::uint8_t>((v >> 16) & 0xff));
    }
    return b;
}
}  // namespace

TEST(ImageTest, FitWithinRefusesAWebPOverTheCapAndPassesASmallOne) {
    EXPECT_THROW(Image::fromBytes(vp8xHeader(1400, 900), "image/webp").fitWithin(), std::invalid_argument);
    const auto small = vp8xHeader(800, 600);
    EXPECT_EQ(Image::fromBytes(small, "image/webp").fitWithin().bytes(), small);
    // A lossy VP8 frame header: 1400x900 refused, 1000x600 kept.
    std::vector<std::uint8_t> vp8 = {'R', 'I', 'F', 'F', 0, 0, 0, 0, 'W', 'E', 'B', 'P', 'V', 'P', '8', ' ', 10, 0, 0, 0,
                                     0, 0, 0, 0x9d, 0x01, 0x2a, 0x78, 0x05, 0x84, 0x03};
    EXPECT_THROW(Image::fromBytes(vp8, "image/webp").fitWithin(), std::invalid_argument);
    vp8[26] = 0xe8; vp8[27] = 0x03; vp8[28] = 0x58; vp8[29] = 0x02;
    EXPECT_EQ(Image::fromBytes(vp8, "image/webp").fitWithin().bytes(), vp8);
}

TEST(ImageTest, FitWithinRefusesBytesThatAreNotAnImage) {
    std::vector<std::uint8_t> bytes = {0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n', 0, 0, 0, 0};
    const Image img = Image::fromBytes(bytes, "image/png");
    EXPECT_THROW(img.fitWithin(), std::invalid_argument);
}

TEST(ImageTest, Base64EncodeEmpty) {
    EXPECT_EQ(base64Encode(nullptr, 0), "");
    std::vector<std::uint8_t> empty;
    EXPECT_EQ(base64Encode(empty), "");
}
TEST(ImageTest, Base64EncodeOneByte) {
    std::vector<std::uint8_t> v = {'M'};
    EXPECT_EQ(base64Encode(v), "TQ==");
}
TEST(ImageTest, Base64EncodeTwoBytes) {
    std::vector<std::uint8_t> v = {'M','a'};
    EXPECT_EQ(base64Encode(v), "TWE=");
}
TEST(ImageTest, Base64EncodeThreeBytes) {
    std::vector<std::uint8_t> v = {'M','a','n'};
    EXPECT_EQ(base64Encode(v), "TWFu");
}
TEST(ImageTest, Base64EncodeKnownVectorRfc4648) {
    // RFC 4648 test vector: "foobar" -> "Zm9vYmFy"
    std::vector<std::uint8_t> v = {'f','o','o','b','a','r'};
    EXPECT_EQ(base64Encode(v), "Zm9vYmFy");
    // "foob" -> "Zm9vYg==", "fooba" -> "Zm9vYmE="
    EXPECT_EQ(base64Encode(std::vector<std::uint8_t>{'f','o','o','b'}), "Zm9vYg==");
    EXPECT_EQ(base64Encode(std::vector<std::uint8_t>{'f','o','o','b','a'}), "Zm9vYmE=");
}

// ---- Independent base64 decoder for AC-15h round-trip ----

static std::vector<std::uint8_t> independentBase64Decode(const std::string& s) {
    // Simple standard-alphabet decoder. Padding is optional.
    int table[256];
    for (int i = 0; i < 256; ++i) table[i] = -1;
    const char* alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    for (int i = 0; i < 64; ++i) table[static_cast<unsigned char>(alpha[i])] = i;

    std::vector<std::uint8_t> out;
    unsigned int val = 0;  // unsigned: old bits shift out the top
    int bits = -8;
    for (unsigned char c : s) {
        if (c == '=') break;
        int d = table[c];
        if (d < 0) continue;
        val = (val << 6) | static_cast<unsigned int>(d);
        bits += 6;
        if (bits >= 0) {
            out.push_back(static_cast<std::uint8_t>((val >> bits) & 0xFF));
            bits -= 8;
        }
    }
    return out;
}

TEST(ImageTest, Base64RoundTripAgainstIndependentDecoder) {
    std::vector<std::uint8_t> original;
    for (int i = 0; i < 256; ++i) original.push_back(static_cast<std::uint8_t>(i));
    std::string encoded = base64Encode(original);
    auto decoded = independentBase64Decode(encoded);
    EXPECT_EQ(decoded, original);
}

TEST(ImageTest, Base64EncodeRoundTrip256Bytes) {
    std::vector<std::uint8_t> bytes(256);
    for (std::size_t i = 0; i < bytes.size(); ++i) bytes[i] = static_cast<std::uint8_t>(i);
    std::string enc = base64Encode(bytes);
    // Every 3 bytes → 4 base64 chars; for 256 bytes = 256/3 = 85 remainder 1
    // Expected length: ceil(256/3)*4 = 344
    EXPECT_EQ(enc.size(), 344u);
    EXPECT_EQ(enc.back(), '=');
}

// ---- Image::fromBytes (AC-1, AC-2, AC-15f) ----

TEST(ImageTest, ImageFromBytesDetectsAllFormats) {
    struct Case { std::vector<std::uint8_t> data; std::string expected; };
    std::vector<Case> cases = {
        {{0x89,'P','N','G',0x0D,0x0A,0x1A,0x0A,0,0,0,13}, "image/png"},
        {{0xFF,0xD8,0xFF,0xE0,0,0x10,'J','F','I','F',0,0}, "image/jpeg"},
        {{'G','I','F','8','9','a',0,0,0,0,0,0}, "image/gif"},
        {{'R','I','F','F',0x24,0,0,0,'W','E','B','P'}, "image/webp"},
        {{'B','M',0,0,0,0,0,0,0,0,0,0}, "image/bmp"},
    };
    for (auto& c : cases) {
        Image img = Image::fromBytes(c.data);
        EXPECT_EQ(img.mimeType(), c.expected);
    }
}

TEST(ImageTest, ImageFromBytesExplicitMime) {
    std::vector<std::uint8_t> bytes = {0x00, 0x01, 0x02, 0x03};
    Image img = Image::fromBytes(bytes, "image/jpeg");
    EXPECT_EQ(img.mimeType(), "image/jpeg");
}

TEST(ImageTest, ImageFromBytesEmptyThrows) {
    std::vector<std::uint8_t> empty;
    EXPECT_THROW(Image::fromBytes(empty), std::invalid_argument);
}

TEST(ImageTest, ImageFromBytesRejectsUnknownMime) {
    std::vector<std::uint8_t> bytes = {0x00, 0x01};
    EXPECT_THROW(Image::fromBytes(bytes, "text/html"), std::invalid_argument);
    EXPECT_THROW(Image::fromBytes(bytes, "application/octet-stream"),
                 std::invalid_argument);
}

TEST(ImageTest, ImageFromBytesAutoDetectUnrecognizedThrows) {
    // 12 zero bytes: no known magic pattern. detectImageMimeType returns "".
    // fromBytes (without explicit MIME) must throw std::invalid_argument.
    std::vector<std::uint8_t> bytes(12, 0x00);
    EXPECT_THROW(Image::fromBytes(bytes), std::invalid_argument);
    // 16 bytes of 0xFF: also unrecognized (not a JPEG — FF D8 FF needed)
    std::vector<std::uint8_t> bytes2(16, 0xFF);
    EXPECT_THROW(Image::fromBytes(bytes2), std::invalid_argument);
}

// ---- Image::fromFile (AC-3, AC-4, AC-15g) ----

TEST(ImageTest, ImageFromFileTinyPng) {
    std::string p = fixturePath("tiny.png");
    Image img = Image::fromFile(p);
    EXPECT_EQ(img.mimeType(), "image/png");
    EXPECT_GT(img.size(), 8u);
}

TEST(ImageTest, ImageFromFileTinyJpg) {
    std::string p = fixturePath("tiny.jpg");
    Image img = Image::fromFile(p);
    EXPECT_EQ(img.mimeType(), "image/jpeg");
}

TEST(ImageTest, ImageFromFileMissingThrows) {
    EXPECT_THROW(Image::fromFile("/nonexistent/path/doesnotexist.png"),
                 std::runtime_error);
}

TEST(ImageTest, ImageFromFileEmptyThrows) {
    std::string tmp = (std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_empty.png")).string();
    { std::ofstream f(tmp, std::ios::binary); }
    EXPECT_THROW(Image::fromFile(tmp), std::invalid_argument);
    std::filesystem::remove(tmp);
}

TEST(ImageTest, ImageFromFileExceedsMaxThrows) {
    // Create an oversized file (GAIA_MAX_IMAGE_BYTES+1 bytes).
    std::string tmp = (std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_big.png")).string();
    {
        std::ofstream f(tmp, std::ios::binary);
        std::vector<char> chunk(1024 * 1024, 'x');
        // Default cap 20 MiB — write 21 MiB.
        for (int i = 0; i < 21; ++i) f.write(chunk.data(), static_cast<std::streamsize>(chunk.size()));
    }
    EXPECT_THROW(Image::fromFile(tmp), std::invalid_argument);
    std::filesystem::remove(tmp);
}

TEST(ImageTest, ImageFromFileRejectsDirectory) {
    std::string dir = std::filesystem::temp_directory_path().string();
    EXPECT_THROW(Image::fromFile(dir), std::invalid_argument);
}

#ifndef _WIN32
TEST(ImageTest, ImageFromFileRejectsSymlink) {
    namespace fs = std::filesystem;
    std::string target = (fs::temp_directory_path() / testsupport::perProcess("gaia_target.png")).string();
    std::string link   = (fs::temp_directory_path() / testsupport::perProcess("gaia_link.png")).string();
    { std::ofstream f(target, std::ios::binary); f.put(static_cast<char>(0x89)); }
    fs::remove(link);
    std::error_code ec;
    fs::create_symlink(target, link, ec);
    if (ec) {
        GTEST_SKIP() << "symlink creation not permitted: " << ec.message();
    }
    EXPECT_THROW(Image::fromFile(link), std::invalid_argument);
    fs::remove(link);
    fs::remove(target);
}
#endif

// ---- toContentPart / toDataUri (AC-9 helpers) ----

TEST(ImageTest, ImageToContentPartDataUri) {
    std::vector<std::uint8_t> pngBytes = {0x89,'P','N','G',0x0D,0x0A,0x1A,0x0A,'A','B','C','D'};
    Image img = Image::fromBytes(pngBytes);
    ContentPart p = img.toContentPart();
    EXPECT_EQ(p.kind, ContentPart::Kind::IMAGE_URL);
    EXPECT_EQ(p.imageUrl.rfind("data:image/png;base64,", 0), 0u);
}

TEST(ImageTest, ImageFromFileReadsANonAsciiUtf8Name) {
    namespace fs = std::filesystem;
    const fs::path copy = fs::temp_directory_path() / fs::u8path("gaia-im\xc3\xa1gen-\xe6\x97\xa5.png");
    std::error_code ec;
    fs::remove(copy, ec);
    fs::copy_file(fixturePath("tiny.png"), copy);
    EXPECT_EQ(Image::fromFile(copy.u8string()).mimeType(), "image/png");
    fs::remove(copy, ec);
}
