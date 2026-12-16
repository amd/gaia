// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include "pdf_text.h"

using gaia::detail::inflate;
using gaia::detail::pdfText;
namespace fs = std::filesystem;

namespace {

constexpr size_t kLimit = 64u << 20;

std::string fixture(const std::string& rel) {
    std::ifstream in(fs::path(GAIA_REPO_FIXTURES_DIR) / rel, std::ios::binary);
    EXPECT_TRUE(in) << rel;
    std::ostringstream s;
    s << in.rdbuf();
    return s.str();
}

std::vector<std::string> pagesOf(const std::string& text) {
    std::vector<std::string> pages;
    size_t start = 0;
    for (size_t ff; (ff = text.find('\f', start)) != std::string::npos; start = ff + 1) {
        pages.push_back(text.substr(start, ff - start));
    }
    return pages;
}

std::string stream(const std::string& data, const std::string& dict = "") {
    return "<< /Length " + std::to_string(data.size()) + dict + " >>\nstream\n" + data + "\nendstream";
}

// A PDF of @p objects (numbered from 1; object 1 is the catalog) with a classic xref table.
std::string buildPdf(const std::vector<std::string>& objects, const std::string& trailer = "") {
    std::string pdf = "%PDF-1.4\n";
    std::vector<size_t> offsets;
    for (size_t i = 0; i < objects.size(); ++i) {
        offsets.push_back(pdf.size());
        pdf += std::to_string(i + 1) + " 0 obj\n" + objects[i] + "\nendobj\n";
    }
    const size_t xref = pdf.size();
    pdf += "xref\n0 " + std::to_string(objects.size() + 1) + "\n0000000000 65535 f \n";
    for (size_t off : offsets) {
        char line[24];
        std::snprintf(line, sizeof line, "%010zu 00000 n \n", off);
        pdf += line;
    }
    pdf += "trailer\n<< /Size " + std::to_string(objects.size() + 1) + " /Root 1 0 R" + trailer + " >>\nstartxref\n" +
           std::to_string(xref) + "\n%%EOF\n";
    return pdf;
}

// One page drawing @p content with /F1 = @p font.
constexpr const char* kHelvetica = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>";

std::string onePage(const std::string& content, const std::string& font = kHelvetica) {
    return buildPdf({"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                     "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> "
                     "/Contents 5 0 R >>",
                     font, stream(content)});
}

}  // namespace

TEST(InflateTest, ReadsStoredAndCompressedBlocks) {
    // A stored block: final bit set, type 0, then LEN and its complement.
    const std::string text = "stored block";
    std::string stored = std::string("\x78\x01\x01", 3) + static_cast<char>(text.size()) + '\0' +
                         static_cast<char>(~text.size() & 0xFF) + '\xFF' + text;
    EXPECT_EQ(inflate(stored, kLimit), text);
    // zlib level 9 of "BT /F1 12 Tf 72 700 Td (Compressed stream text) Tj ET".
    const std::string fixed(
        "\x78\xda\x73\x0a\x51\xd0\x77\x33\x54\x30\x34\x52\x08\x49\x53\x30\x37\x52\x30\x37\x30\x50\x08\x49\x51\xd0"
        "\x70\xce\xcf\x2d\x28\x4a\x2d\x2e\x4e\x4d\x51\x28\x2e\x29\x4a\x4d\xcc\x55\x28\x49\xad\x28\xd1\x54\x08\xc9"
        "\x52\x70\x0d\x01\x00\x7a\xae\x0f\x80",
        63);
    EXPECT_EQ(inflate(fixed, kLimit), "BT /F1 12 Tf 72 700 Td (Compressed stream text) Tj ET");
}

TEST(InflateTest, CorruptOrOversizedDataFailsLoudly) {
    EXPECT_THROW(inflate(std::string("\x78\xda\xff\xff\xff", 5), kLimit), std::runtime_error);
    EXPECT_THROW(inflate("", kLimit), std::runtime_error);
    const std::string fixed(
        "\x78\xda\x73\x0a\x51\xd0\x77\x33\x54\x30\x34\x52\x08\x49\x53\x30\x37\x52\x30\x37\x30\x50\x08\x49\x51\xd0"
        "\x70\xce\xcf\x2d\x28\x4a\x2d\x2e\x4e\x4d\x51\x28\x2e\x29\x4a\x4d\xcc\x55\x28\x49\xad\x28\xd1\x54\x08\xc9"
        "\x52\x70\x0d\x01\x00\x7a\xae\x0f\x80",
        63);
    EXPECT_THROW(inflate(fixed, 10), std::runtime_error) << "a size cap stops a decompression bomb";
}

TEST(PdfTextTest, ReadsEveryPageOfAGeneratedReport) {
    const auto pages = pagesOf(pdfText(fixture("gaia/tiers_documents/northwind_annual_report.pdf"), kLimit));
    ASSERT_EQ(pages.size(), 60u);
    EXPECT_NE(pages[6].find("18.4"), std::string::npos) << pages[6].substr(0, 400);
    EXPECT_NE(pages[6].find("Reservoir B"), std::string::npos) << pages[6].substr(0, 400);
}

TEST(PdfTextTest, ArabicReadsInLogicalOrderWithItsNumbers) {
    const std::string text = pdfText(fixture("rag/arabic_lines_chrome.pdf"), kLimit);
    const std::string firstLine = "بلغ عدد المحطات في نهاية السجل ٢١٦ محطة";
    EXPECT_NE(text.find(firstLine), std::string::npos) << text;
    EXPECT_NE(text.find("٤٧٫٨"), std::string::npos) << text;
    EXPECT_NE(text.find("15-02-2027"), std::string::npos) << text;
}

TEST(PdfTextTest, AScanHasEmptyPagesAndGarbageIsNotAPdf) {
    const std::string scan = pdfText(fixture("gaia/tiers_documents/scanned_invoice.pdf"), kLimit);
    EXPECT_EQ(scan.find_first_not_of(" \n\f"), std::string::npos) << scan;
    try {
        pdfText(fixture("gaia/tiers_documents/malformed/board_minutes_corrupt.pdf"), kLimit);
        FAIL() << "garbage was read";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("damaged"), std::string::npos) << e.what();
    }
    EXPECT_THROW(pdfText("not a pdf at all", kLimit), std::runtime_error);
}

TEST(PdfTextTest, KerningGapsAndCellsBecomeSpacesWhileKerningInsideAWordDoesNot) {
    const std::string text = pdfText(
        onePage("BT /F1 12 Tf 72 700 Td [(W)80(ell)-20(ing)-300(ton)] TJ ET\n"
                "BT /F1 12 Tf 72 680 Td (2023) Tj ET BT /F1 12 Tf 140 680 Td (5.08) Tj ET"),
        kLimit);
    EXPECT_NE(text.find("Welling ton"), std::string::npos) << text;
    EXPECT_NE(text.find("2023"), std::string::npos) << text;
    EXPECT_NE(text.find("5.08"), std::string::npos) << text;
    EXPECT_LT(text.find("Welling"), text.find("2023")) << "lines run top to bottom";
}

TEST(PdfTextTest, FakeBoldAndOverlaidSpacesAreNotDoubled) {
    // The same word drawn twice, a hair apart, as fake bold does; and a doubled letter that is real.
    const std::string text = pdfText(
        onePage("BT /F1 12 Tf 72 700 Td (Drilling) Tj ET BT /F1 12 Tf 72.3 700 Td (Drilling) Tj ET"), kLimit);
    EXPECT_NE(text.find("Drilling"), std::string::npos) << text;
    EXPECT_EQ(text.find("DDr"), std::string::npos) << text;
    EXPECT_EQ(text.find("Drilling Drilling"), std::string::npos) << text;
}

TEST(PdfTextTest, DifferencesAndToUnicodeMapCodesToLetters) {
    const std::string differences = pdfText(
        onePage("BT /F1 12 Tf 72 700 Td (\x01\x02nance \x03) Tj ET",
                "<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman /Encoding << /Type /Encoding "
                "/BaseEncoding /WinAnsiEncoding /Differences [1 /f_i /uni00E9 /Euro] >> >>"),
        kLimit);
    EXPECT_NE(differences.find("fi\xC3\xA9nance \xE2\x82\xAC"), std::string::npos) << differences;

    const std::string cmap =
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        "1 beginbfchar <0001> <0048> endbfchar\n"
        "1 beginbfrange <0002> <0003> <0069> endbfrange\n"
        "1 beginbfrange <0010> <0010> [<FB01>] endbfrange\n"
        "endcmap CMapName currentdict /CMap defineresource pop end end";
    const std::string cid = buildPdf(
        {"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
         "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
         "<< /Type /Font /Subtype /Type0 /BaseFont /ABCDEF+Noto /Encoding /Identity-H "
         "/DescendantFonts [6 0 R] /ToUnicode 7 0 R >>",
         stream("BT /F1 12 Tf 72 700 Td <000100020003> Tj ( ) Tj <0010> Tj ET"),
         "<< /Type /Font /Subtype /CIDFontType2 /BaseFont /ABCDEF+Noto /DW 500 /W [1 [700 300 500]] >>",
         stream(cmap)});
    const std::string text = pdfText(cid, kLimit);
    EXPECT_NE(text.find("Hij"), std::string::npos) << text;
    EXPECT_NE(text.find("fi"), std::string::npos) << "a ligature reads as its letters: " << text;
}

TEST(PdfTextTest, RotatedPagesStillReadAlongTheirLines) {
    const std::string text =
        pdfText(onePage("q 0 1 -1 0 612 0 cm BT /F1 12 Tf 72 500 Td (Landscape table heading) Tj ET Q"), kLimit);
    EXPECT_NE(text.find("Landscape table heading"), std::string::npos) << text;
}

TEST(PdfTextTest, FormsAndContentArraysAreRead) {
    const std::string pdf = buildPdf(
        {"<< /Type /Catalog /Pages 2 0 R >>",
         "<< /Type /Pages /Kids [3 0 R] /Count 1 /Resources << /Font << /F1 4 0 R >> >> >>",
         "<< /Type /Page /Parent 2 0 R /Contents [5 0 R 6 0 R] "
         "/Resources << /Font << /F1 4 0 R >> /XObject << /X1 7 0 R >> >> >>",
         "<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>", stream("BT /F1 10 Tf 72 700 Td (first part)"),
         stream("Tj ET /X1 Do"),
         stream("BT /F1 10 Tf 72 600 Td (inside a form) Tj ET",
                " /Type /XObject /Subtype /Form /BBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >>")});
    const std::string text = pdfText(pdf, kLimit);
    EXPECT_NE(text.find("first part"), std::string::npos) << text;
    EXPECT_NE(text.find("inside a form"), std::string::npos) << text;
}

TEST(PdfTextTest, XrefStreamsObjectStreamsAndUpdatesAreFollowed) {
    // Objects 1-3 in an object stream, found through a cross-reference stream.
    const std::string font = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>";
    const std::string packed[] = {
        "<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>"};
    std::string header, body;
    for (int i = 0; i < 3; ++i) {
        header += std::to_string(i + 1) + " " + std::to_string(body.size()) + " ";
        body += packed[i] + "\n";
    }
    std::string pdf = "%PDF-1.5\n";
    const size_t at4 = pdf.size();
    pdf += "4 0 obj\n" +
           stream(header + body, " /Type /ObjStm /N 3 /First " + std::to_string(header.size())) + "\nendobj\n";
    const size_t at5 = pdf.size();
    pdf += "5 0 obj\n" + font + "\nendobj\n";
    const size_t at6 = pdf.size();
    pdf += "6 0 obj\n" + stream("BT /F1 12 Tf 72 700 Td (Packed objects) Tj ET") + "\nendobj\n";
    auto row = [](int type, size_t a, int b) {
        return std::string{static_cast<char>(type), static_cast<char>((a >> 8) & 0xFF), static_cast<char>(a & 0xFF),
                           static_cast<char>(b)};
    };
    const size_t at7 = pdf.size();
    const std::string rows = row(0, 0, 0) + row(2, 4, 0) + row(2, 4, 1) + row(2, 4, 2) + row(1, at4, 0) +
                             row(1, at5, 0) + row(1, at6, 0) + row(1, at7, 0);
    pdf += "7 0 obj\n" + stream(rows, " /Type /XRef /Size 8 /W [1 2 1] /Root 1 0 R") + "\nendobj\n";
    pdf += "startxref\n" + std::to_string(at7) + "\n%%EOF\n";
    EXPECT_NE(pdfText(pdf, kLimit).find("Packed objects"), std::string::npos);

    // An incremental update replaces the page's content; the newer one wins.
    const size_t at8 = pdf.size();
    pdf += "6 0 obj\n" + stream("BT /F1 12 Tf 72 700 Td (Revised content) Tj ET") + "\nendobj\n";
    const size_t xref = pdf.size();
    char line[24];
    std::snprintf(line, sizeof line, "%010zu 00000 n \n", at8);
    pdf += std::string("xref\n6 1\n") + line + "trailer\n<< /Size 8 /Root 1 0 R /Prev " + std::to_string(at7) +
           " >>\nstartxref\n" + std::to_string(xref) + "\n%%EOF\n";
    const std::string text = pdfText(pdf, kLimit);
    EXPECT_NE(text.find("Revised content"), std::string::npos) << text;
    EXPECT_EQ(text.find("Packed objects"), std::string::npos) << text;
}

TEST(PdfTextTest, ABrokenXrefIsRebuiltFromTheObjects) {
    std::string pdf = onePage("BT /F1 12 Tf 72 700 Td (Still readable) Tj ET");
    const size_t sx = pdf.rfind("startxref\n");
    pdf = pdf.substr(0, sx) + "startxref\n999999\n%%EOF\n";
    EXPECT_NE(pdfText(pdf, kLimit).find("Still readable"), std::string::npos);
    // Offsets that point at the wrong bytes, as after an editor rewrote line endings.
    std::string shifted = onePage("BT /F1 12 Tf 72 700 Td (Shifted offsets) Tj ET");
    shifted.insert(shifted.find("1 0 obj"), "\n\n\n");
    EXPECT_NE(pdfText(shifted, kLimit).find("Shifted offsets"), std::string::npos);
}

TEST(PdfTextTest, EncryptedPdfsFailLoudly) {
    std::string pdf = onePage("BT /F1 12 Tf 72 700 Td (Secret) Tj ET");
    pdf.insert(pdf.rfind("/Root 1 0 R"), "/Encrypt << /Filter /Standard /V 2 /R 3 /Length 128 >> ");
    try {
        pdfText(pdf, kLimit);
        FAIL() << "an encrypted PDF was read as plain";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("encrypted"), std::string::npos) << e.what();
    }
}

TEST(PdfTextTest, TextPastTheLimitStops) {
    std::string content;
    for (int i = 0; i < 200; ++i) {
        content += "BT /F1 12 Tf 72 " + std::to_string(700 - i * 3) + " Td (line of text) Tj ET\n";
    }
    EXPECT_THROW(pdfText(onePage(content), 100), gaia::detail::PdfTextTooLong);
}

TEST(PdfTextTest, StrayDelimitersInACMapOrPageDoNotHang) {
    const std::string pdf = buildPdf(
        {"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
         "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
         "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 6 0 R >>",
         stream("BT /F1 12 Tf 72 700 Td ) } (Hi) Tj ET"),
         stream("begincmap ) } > 1 beginbfchar <48> <0048> endbfchar <69> ) endcmap")});
    EXPECT_NE(pdfText(pdf, kLimit).find("Hi"), std::string::npos);
}

TEST(PdfTextTest, SelfReferencesAndDeepNestingDoNotHang) {
    const std::string loop =
        buildPdf({"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [2 0 R] /Count 1 >>"});
    EXPECT_THROW(pdfText(loop, kLimit), std::runtime_error);
    // A form that draws itself.
    const std::string form = buildPdf(
        {"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
         "<< /Type /Page /Parent 2 0 R /Contents 5 0 R /Resources << /XObject << /X1 4 0 R >> >> >>",
         stream("BT /F1 12 Tf 72 700 Td (Looped form) Tj ET /X1 Do /X1 Do",
                " /Type /XObject /Subtype /Form /Resources << /Font << /F1 6 0 R >> /XObject << /X1 4 0 R >> >>"),
         stream("/X1 Do"), kHelvetica});
    EXPECT_NE(pdfText(form, kLimit).find("Looped form"), std::string::npos);
    const std::string deep = std::string(5000, '[') + std::string(5000, ']');
    const std::string text = pdfText(onePage("BT /F1 12 Tf " + deep + " TJ (after) Tj ET"), kLimit);
    EXPECT_NE(text.find("after"), std::string::npos) << "a syntax error skips, it doesn't end the page";
}

namespace {

using gaia::detail::pdfPageImages;
using gaia::detail::PdfPageImages;

// One page showing the picture streams in @p pictures as /Im0, /Im1, ...
std::string pictureDoc(const std::vector<std::string>& pictures, const std::string& extraObject = "") {
    std::string names;
    for (size_t i = 0; i < pictures.size(); ++i) {
        names += "/Im" + std::to_string(i) + " " + std::to_string(4 + i) + " 0 R ";
    }
    std::vector<std::string> objects = {"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                                        "<< /Type /Page /Parent 2 0 R /Resources << /XObject << " + names + ">> >> >>"};
    for (const auto& p : pictures) objects.push_back(p);
    if (!extraObject.empty()) objects.push_back(extraObject);
    return buildPdf(objects);
}

std::string picture(const std::string& data, int w, int h, const std::string& rest) {
    return stream(data, " /Type /XObject /Subtype /Image /Width " + std::to_string(w) + " /Height " + std::to_string(h) +
                            " " + rest);
}

// The pixel rows of a PNG this reader wrote: each row without its filter byte.
std::string pngPixels(const std::string& png, int& width, int& height, int& colorType) {
    EXPECT_EQ(png.compare(0, 8, std::string("\x89PNG\r\n\x1a\n", 8)), 0);
    const auto be32 = [&png](size_t at) {
        return (static_cast<unsigned>(static_cast<unsigned char>(png[at])) << 24) |
               (static_cast<unsigned>(static_cast<unsigned char>(png[at + 1])) << 16) |
               (static_cast<unsigned>(static_cast<unsigned char>(png[at + 2])) << 8) |
               static_cast<unsigned>(static_cast<unsigned char>(png[at + 3]));
    };
    std::string idat;
    for (size_t at = 8; at + 12 <= png.size();) {
        const size_t len = be32(at);
        const std::string type = png.substr(at + 4, 4);
        if (type == "IHDR") {
            width = static_cast<int>(be32(at + 8));
            height = static_cast<int>(be32(at + 12));
            EXPECT_EQ(png[at + 16], 8);
            colorType = png[at + 17];
        } else if (type == "IDAT") {
            idat += png.substr(at + 8, len);
        }
        at += 12 + len;
    }
    const std::string raw = inflate(idat, kLimit);
    const size_t row = static_cast<size_t>(width) * (colorType == 2 ? 3 : 1);
    EXPECT_EQ(raw.size(), (row + 1) * static_cast<size_t>(height));
    std::string pixels;
    for (int y = 0; y < height; ++y) {
        EXPECT_EQ(raw[static_cast<size_t>(y) * (row + 1)], 0);
        pixels += raw.substr(static_cast<size_t>(y) * (row + 1) + 1, row);
    }
    return pixels;
}

}  // namespace

TEST(PdfImagesTest, AScannedPageGivesItsPictureAsAPng) {
    const auto pages = pdfPageImages(fixture("gaia/tiers_documents/scanned_invoice.pdf"), {0});
    ASSERT_EQ(pages.size(), 1u);
    ASSERT_EQ(pages[0].images.size(), 1u) << pages[0].codec;
    EXPECT_EQ(pages[0].unreadable, 0);
    const auto& image = pages[0].images[0];
    EXPECT_EQ(image.mime, "image/png");
    int w = 0, h = 0, type = -1;
    const std::string pixels = pngPixels(image.bytes, w, h, type);
    EXPECT_EQ(w, 1700);
    EXPECT_EQ(h, 2200);
    EXPECT_EQ(type, 0) << "a gray scan stays gray";
    // Mostly white paper with some dark ink: the pixels are the page, not noise.
    size_t white = 0, dark = 0;
    for (unsigned char c : pixels) {
        white += c > 200;
        dark += c < 80;
    }
    EXPECT_GT(white, pixels.size() * 8 / 10);
    EXPECT_GT(dark, pixels.size() / 1000);
}

TEST(PdfImagesTest, PixelLayoutsBecomeGrayOrColourPngs) {
    const int n = 64;
    // RGB: left half red, right half blue.
    std::string rgb;
    for (int y = 0; y < n; ++y) {
        for (int x = 0; x < n; ++x) rgb += x < n / 2 ? std::string("\xFF\x00\x00", 3) : std::string("\x00\x00\xFF", 3);
    }
    // One bit a pixel, top half 0 and bottom half 1, shown inverted by /Decode [1 0].
    std::string bits;
    for (int y = 0; y < n; ++y) bits += std::string(n / 8, y < n / 2 ? '\x00' : '\xFF');
    const std::string pdf = pictureDoc({
        picture(rgb, n, n, "/ColorSpace /DeviceRGB /BitsPerComponent 8"),
        picture(bits, n, n, "/ColorSpace /DeviceGray /BitsPerComponent 1 /Decode [1 0]"),
    });
    const auto pages = pdfPageImages(pdf, {0});
    ASSERT_EQ(pages.size(), 1u);
    ASSERT_EQ(pages[0].images.size(), 2u) << pages[0].codec;
    EXPECT_EQ(pages[0].unreadable, 0);

    const auto find = [&](int wantType, unsigned char first) -> std::string {
        for (const auto& image : pages[0].images) {
            int w = 0, h = 0, type = -1;
            const std::string px = pngPixels(image.bytes, w, h, type);
            if (type == wantType && static_cast<unsigned char>(px[0]) == first) return px;
        }
        return {};
    };
    const std::string red = find(2, 0xFF);
    ASSERT_FALSE(red.empty());
    EXPECT_EQ(red.substr(0, 3), std::string("\xFF\x00\x00", 3));
    EXPECT_EQ(red.substr(red.size() - 3), std::string("\x00\x00\xFF", 3));
    const std::string gray = find(0, 0xFF);
    ASSERT_FALSE(gray.empty()) << "bit 0 under /Decode [1 0] is white";
    EXPECT_EQ(static_cast<unsigned char>(gray.back()), 0x00);
}

TEST(PdfImagesTest, IndexedAndCmykPicturesBecomeRgb) {
    const int n = 64;
    const std::string indexed(static_cast<size_t>(n) * n, '\x01');
    std::string cmyk;
    for (int i = 0; i < n * n; ++i) cmyk += std::string("\xFF\x00\x00\x00", 4);
    const auto pages = pdfPageImages(pictureDoc({
        picture(indexed, n, n, "/ColorSpace [/Indexed /DeviceRGB 1 <000000 00FF00>] /BitsPerComponent 8"),
        picture(cmyk, n + 1, n, "/ColorSpace /DeviceCMYK /BitsPerComponent 8"),
    }), {0});
    ASSERT_EQ(pages[0].images.size(), 1u);
    EXPECT_EQ(pages[0].unreadable, 1) << "the second has fewer bytes than its size needs";
    int w = 0, h = 0, type = -1;
    EXPECT_EQ(pngPixels(pages[0].images[0].bytes, w, h, type).substr(0, 3), std::string("\x00\xFF\x00", 3));

    const auto cyan = pdfPageImages(pictureDoc({picture(cmyk, n, n, "/ColorSpace /DeviceCMYK /BitsPerComponent 8")}), {0});
    ASSERT_EQ(cyan[0].images.size(), 1u);
    EXPECT_EQ(pngPixels(cyan[0].images[0].bytes, w, h, type).substr(0, 3), std::string("\x00\xFF\xFF", 3));
}

TEST(PdfImagesTest, AJpegIsHandedOverAsStoredAndOtherCodecsAreCounted) {
    const std::string jpeg = std::string("\xFF\xD8\xFF\xE0", 4) + std::string(200, 'j') + std::string("\xFF\xD9", 2);
    const std::string pdf = pictureDoc({
        picture(jpeg, 800, 600, "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode"),
        picture(std::string(300, 'x'), 700, 500, "/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /JBIG2Decode"),
        picture(std::string(16, '\xFF'), 16, 16, "/ColorSpace /DeviceGray /BitsPerComponent 1"),
        picture(std::string(8 * 512, '\xFF'), 512, 512, "/ImageMask true /BitsPerComponent 1"),
    });
    const auto pages = pdfPageImages(pdf, {0, 7});
    ASSERT_EQ(pages.size(), 1u);
    ASSERT_EQ(pages[0].images.size(), 1u);
    EXPECT_EQ(pages[0].images[0].mime, "image/jpeg");
    EXPECT_EQ(pages[0].images[0].bytes, jpeg);
    EXPECT_EQ(pages[0].images[0].width, 800);
    EXPECT_EQ(pages[0].unreadable, 1) << "the icon and the stencil are not pictures of the page";
    EXPECT_EQ(pages[0].codec, "JBIG2Decode");

    // A page nobody asked about is left alone.
    const auto none = pdfPageImages(pdf, {});
    ASSERT_EQ(none.size(), 1u);
    EXPECT_TRUE(none[0].images.empty());
    EXPECT_EQ(none[0].unreadable, 0);
    EXPECT_THROW(pdfPageImages("not a pdf", {0}), std::runtime_error);
}

TEST(PdfImagesTest, AVeryLargePictureIsScaledDownToSend) {
    const int w = 4000, h = 3000;  // 12 MB of gray pixels
    std::string gray(static_cast<size_t>(w) * h, '\xF0');
    const auto pages = pdfPageImages(pictureDoc({picture(gray, w, h, "/ColorSpace /DeviceGray /BitsPerComponent 8")}), {0});
    ASSERT_EQ(pages[0].images.size(), 1u);
    EXPECT_EQ(pages[0].images[0].width, 2000);
    EXPECT_EQ(pages[0].images[0].height, 1500);
    int pw = 0, ph = 0, type = -1;
    const std::string px = pngPixels(pages[0].images[0].bytes, pw, ph, type);
    EXPECT_EQ(static_cast<unsigned char>(px[px.size() / 2]), 0xF0);
}
