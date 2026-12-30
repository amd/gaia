// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <csignal>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "pdf_text.h"
#include "support/pdf_with_damaged_pages.h"

using gaia::detail::inflate;
using gaia::detail::pdfReaderError;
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
    try {
        inflate(fixed, 10);
        FAIL() << "The decoder must stop at the size cap";
    } catch (const std::runtime_error& e) {
        EXPECT_STREQ(e.what(), "decompressed data is too large");
    }
    EXPECT_THROW(gaia::detail::inflateRaw(fixed.substr(2), 10), std::runtime_error);
}

TEST(PdfTextTest, ReaderTimeoutAndCancellationExplainWhyReadingStopped) {
    gaia::ProcessResult result;
    result.timedOut = true;
    result.stderr_output = "Syntax Error: file ended early";
    const auto timeout = pdfReaderError("the macOS PDF reader", result);
    EXPECT_NE(timeout.find("macOS PDF reader timed out after 2 minutes"), std::string::npos) << timeout;
    EXPECT_NE(timeout.find("Split"), std::string::npos) << timeout;
    EXPECT_EQ(timeout.find("exit code"), std::string::npos) << timeout;

    result.timedOut = false;
    result.cancelled = true;
    const auto stopped = pdfReaderError("pdftotext", result);
    EXPECT_NE(stopped.find("cancelled"), std::string::npos) << stopped;
    EXPECT_EQ(stopped.find("damaged"), std::string::npos) << stopped;
    EXPECT_EQ(stopped.find("exit code"), std::string::npos) << stopped;
}

TEST(PdfTextTest, AQuietReaderFailureHasAnExitCodeAndNextStep) {
    gaia::ProcessResult result;
    result.exitCode = 17;
    const auto quiet = pdfReaderError("pdftotext", result);
    EXPECT_NE(quiet.find("pdftotext"), std::string::npos) << quiet;
    EXPECT_NE(quiet.find("exit code 17"), std::string::npos) << quiet;
    EXPECT_NE(quiet.find("save a new copy"), std::string::npos) << quiet;
    result.stderr_output = "unrecognized data at /private/report.pdf";
    EXPECT_EQ(pdfReaderError("pdftotext", result), quiet);
}

TEST(PdfTextTest, ACrashNamesTheReaderAndIsNeverBlamedOnThePdf) {
    gaia::ProcessResult result;
    result.stderr_output = "Syntax Error: Couldn't read xref table";  // also printed for files that read fine
    const std::string program = "/opt/tools/pdftotext";
#ifdef _WIN32
    const std::vector<std::pair<int, int>> crashes = {{static_cast<int>(0xC0000374u), 0}, {static_cast<int>(0xC0000005u), 0}};
    const std::string cause = "exit code 0xC0000";
#else
    const std::vector<std::pair<int, int>> crashes = {{-1, 11}, {139, 0}};
    const std::string cause = "signal 11";
#endif
    for (const auto& [exitCode, signal] : crashes) {
        result.exitCode = exitCode;
        result.signal = signal;
        const auto crash = pdfReaderError("pdftotext", result, program);
        for (const std::string& part : {std::string("crashed"), cause, program, std::string("Update or remove")}) {
            EXPECT_NE(crash.find(part), std::string::npos) << part << " in: " << crash;
        }
        for (const char* part : {"damaged", "new copy"}) EXPECT_EQ(crash.find(part), std::string::npos) << crash;
        const auto system = pdfReaderError("the macOS PDF reader", result);
        EXPECT_NE(system.find("crashed"), std::string::npos) << system;
        EXPECT_EQ(system.find("remove"), std::string::npos) << system;
    }
}

TEST(PdfTextTest, AReaderThatCannotStartIsNotCalledACrash) {
    gaia::ProcessResult result;  // exit code -1 and no signal
    result.stderr_output = "Fork failed: Resource temporarily unavailable";
    const auto why = pdfReaderError("pdftotext", result, "/opt/tools/pdftotext");
    EXPECT_NE(why.find("couldn't be started"), std::string::npos) << why;
    EXPECT_EQ(why.find("crashed"), std::string::npos) << why;
}

#ifndef _WIN32
TEST(PdfTextTest, AReaderTheShellCannotRunIsNotADamagedDocument) {
    gaia::ProcessResult result;
    result.exitCode = 126;
    result.stderr_output = "permission denied at /private/file";
    const auto error = pdfReaderError("pdftotext", result, "/opt/tools/pdftotext");
    for (const auto* part : {"/opt/tools/pdftotext", "couldn't be started", "Update or remove"})
        EXPECT_NE(error.find(part), std::string::npos) << error;
    for (const auto* part : {"crashed", "damaged", "new copy", "/private/file"})
        EXPECT_EQ(error.find(part), std::string::npos) << error;
    EXPECT_EQ(pdfReaderError("the macOS PDF reader", result).find("remove"), std::string::npos);
}

TEST(PdfTextTest, AnExternalStopDoesNotImplyTheReaderCrashed) {
    for (int sig : {SIGKILL, SIGTERM, SIGINT, SIGHUP}) {
        for (bool viaShell : {false, true}) {
            gaia::ProcessResult result;
            result.exitCode = viaShell ? 128 + sig : -1;
            result.signal = viaShell ? 0 : sig;
            const auto error = pdfReaderError("pdftotext", result, "/opt/tools/pdftotext");
            EXPECT_NE(error.find("was stopped (signal " + std::to_string(sig)), std::string::npos) << error;
            EXPECT_NE(error.find("split the PDF"), std::string::npos) << error;
            for (const auto* part : {"crashed", "damaged", "remove", "new copy"})
                EXPECT_EQ(error.find(part), std::string::npos) << error;
        }
    }
}
#endif

TEST(PdfTextTest, APasswordAfterLongSyntaxWarningsStillWins) {
    gaia::ProcessResult result;
    result.exitCode = 1;
    for (int i = 0; i < 12; ++i) result.stderr_output += "Syntax Error: Couldn't read xref table\r\n";
    const auto damaged = pdfReaderError("pdftotext", result);
    EXPECT_NE(damaged.find("damaged"), std::string::npos) << damaged;
    EXPECT_NE(damaged.find("fresh copy"), std::string::npos) << damaged;
    EXPECT_EQ(damaged.find("xref"), std::string::npos) << damaged;
    EXPECT_EQ(damaged.find('\n'), std::string::npos) << damaged;
    result.stderr_output += "Command Line Error: Incorrect password";
    EXPECT_EQ(pdfReaderError("pdftotext", result), gaia::detail::pdfPasswordProtectedMessage());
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
        const std::string why = e.what();
        EXPECT_NE(why.find("password-protected"), std::string::npos) << why;
        EXPECT_NE(why.find("save an unlocked copy"), std::string::npos) << why;
        EXPECT_NE(why.find("Never guess or try passwords"), std::string::npos) << why;
    }
}

TEST(PdfTextTest, ADamagedPageIsReportedAndTheOthersAreRead) {
    const std::string pdf = gaia::test::pdfWithDamagedPages(25, {23}, {}, {24});
    std::vector<int> damaged;
    const auto pages = pagesOf(pdfText(pdf, kLimit, &damaged));
    ASSERT_EQ(pages.size(), 25u);
    EXPECT_EQ(damaged, std::vector<int>{23}) << "the blank page 24 is not damaged";
    EXPECT_EQ(pages[22], "");
    EXPECT_NE(pages[21].find("Marker22."), std::string::npos);
    EXPECT_NE(pages[24].find("Marker25."), std::string::npos);
    EXPECT_THROW(pdfText(pdf, kLimit), std::runtime_error) << "a caller that can't report it must not miss it";
}

TEST(PdfTextTest, AnUnreadablePageEntryKeepsTheNumbersOfThePagesAfterIt) {
    std::vector<int> damaged;
    const auto pages = pagesOf(pdfText(gaia::test::pdfWithDamagedPages(6, {5}, {2, 3}), kLimit, &damaged));
    ASSERT_EQ(pages.size(), 6u);
    EXPECT_EQ(damaged, (std::vector<int>{2, 3, 5}));
    EXPECT_NE(pages[3].find("Marker4."), std::string::npos) << pages[3];
    EXPECT_NE(pages[5].find("Marker6."), std::string::npos) << pages[5];
}

TEST(PdfTextTest, ALostGroupOfPagesCountsAsAllItsPagesAndADanglingEntryAsNone) {
    const auto withGroup = [](const std::string& count) {
        return buildPdf({"<< /Type /Catalog /Pages 2 0 R >>",
                         "<< /Type /Pages /Kids [9 0 R 3 0 R] /Count " + count + " >>",
                         "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                         kHelvetica, stream("BT /F1 12 Tf 72 700 Td (Last page) Tj ET")});
    };
    std::vector<int> damaged;
    auto pages = pagesOf(pdfText(withGroup("4"), kLimit, &damaged));
    ASSERT_EQ(pages.size(), 4u);
    EXPECT_EQ(damaged, (std::vector<int>{1, 2, 3}));
    EXPECT_NE(pages[3].find("Last page"), std::string::npos);
    damaged.clear();
    EXPECT_EQ(pagesOf(pdfText(withGroup("1"), kLimit, &damaged)).size(), 1u);
    EXPECT_TRUE(damaged.empty());
    EXPECT_EQ(pagesOf(pdfText(withGroup("-7"), kLimit, &damaged)).size(), 2u);
    EXPECT_EQ(damaged, std::vector<int>{1});
}

TEST(PdfTextTest, BrokenPageEntriesPastTheCountAreDroppedAndTheirNumberIsCapped) {
    const auto withKids = [](const std::string& kids, const std::string& count) {
        const std::string page = "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 5 0 R >> >> /Contents ";
        return buildPdf({"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [" + kids + "]" + count + " >>",
                         page + "6 0 R >>", page + "7 0 R >>", kHelvetica,
                         stream("BT /F1 12 Tf 72 700 Td (First) Tj ET"),
                         stream("BT /F1 12 Tf 72 700 Td (Second) Tj ET")});
    };
    const auto broken = [](size_t n) {
        std::string kids;
        for (size_t i = 0; i < n; ++i) kids += "null ";
        return kids;
    };
    std::vector<int> damaged;
    auto pages = pagesOf(pdfText(withKids("null 3 0 R null 4 0 R null null", " /Count 4"), kLimit, &damaged));
    ASSERT_EQ(pages.size(), 4u);
    EXPECT_EQ(damaged, (std::vector<int>{1, 3}));
    EXPECT_NE(pages[1].find("First"), std::string::npos) << pages[1];
    EXPECT_NE(pages[3].find("Second"), std::string::npos) << pages[3];

    // The same absent object twice, or a font and an empty dictionary instead of pages.
    for (const auto* kids : {"9 0 R 3 0 R 9 0 R 4 0 R", "5 0 R 3 0 R << >> 4 0 R"}) {
        SCOPED_TRACE(kids);
        damaged.clear();
        pages = pagesOf(pdfText(withKids(kids, " /Count 4"), kLimit, &damaged));
        ASSERT_EQ(pages.size(), 4u);
        EXPECT_EQ(damaged, (std::vector<int>{1, 3}));
        EXPECT_NE(pages[1].find("First"), std::string::npos) << pages[1];
        EXPECT_NE(pages[3].find("Second"), std::string::npos) << pages[3];
    }

    damaged.clear();
    const std::string many = broken(20000);
    pages = pagesOf(pdfText(withKids(many + "3 0 R " + many + "4 0 R " + many, " /Count 2"), kLimit, &damaged));
    ASSERT_EQ(pages.size(), 2u);
    EXPECT_TRUE(damaged.empty());
    EXPECT_NE(pages[0].find("First"), std::string::npos) << pages[0];
    EXPECT_NE(pages[1].find("Second"), std::string::npos) << pages[1];

    pdfText(withKids("3 0 R " + broken(150000), ""), kLimit, &damaged);
    EXPECT_EQ(damaged.size(), 100000u);
}

TEST(PdfTextTest, MissingContentIsDamageNotABlankPage) {
    std::string pdf = gaia::test::pdfWithDamagedPages(2, {});
    const std::string ref = "/Contents 5 0 R";
    pdf.replace(pdf.find(ref), ref.size(), "/Contents 9 0 R");
    std::vector<int> damaged;
    pdfText(pdf, kLimit, &damaged);
    EXPECT_EQ(damaged, std::vector<int>{1});
}

// The same table as test_parts_of_a_pages_content in tests/unit/rag/test_damaged_pdf_page.py: both
// readers must agree. 5 is page 1's text, 7 a damaged stream, 8 null, 9 a number, 99 not in the file.
TEST(PdfTextTest, PartsOfAPagesContent) {
    struct Case {
        const char* contents;
        bool textRead, damaged;
    };
    const std::vector<Case> cases = {
        {"[5 0 R null]", true, false},   {"[null 5 0 R]", true, false},  {"[5 0 R 99 0 R]", true, false},
        {"[5 0 R 8 0 R]", true, false},  {"[]", false, false},           {"[null]", false, false},
        {"null", false, false},          {"[99 0 R]", false, true},      {"99 0 R", false, true},
        {"[5 0 R 7 0 R]", true, true},   {"[7 0 R null]", false, true},  {"[5 0 R 9 0 R]", true, true},
    };
    for (const Case& c : cases) {
        SCOPED_TRACE(c.contents);
        const std::string page = "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 10 0 R >> >> /Contents ";
        const std::string pdf = buildPdf({"<< /Type /Catalog /Pages 2 0 R >>",
                                          "<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
                                          page + c.contents + " >>", page + "6 0 R >>",
                                          stream("BT /F1 12 Tf 72 700 Td (First) Tj ET"),
                                          stream("BT /F1 12 Tf 72 700 Td (Second) Tj ET"),
                                          stream("9jqo^{BlbD-BleB1DJ+*~>", " /Filter /ASCII85Decode"), "null", "42",
                                          kHelvetica});
        std::vector<int> damaged, partlyRead;
        const auto pages = pagesOf(pdfText(pdf, kLimit, &damaged, &partlyRead));
        ASSERT_EQ(pages.size(), 2u);
        EXPECT_EQ(pages[0].find("First") != std::string::npos, c.textRead) << pages[0];
        EXPECT_EQ(damaged, c.damaged && !c.textRead ? std::vector<int>{1} : std::vector<int>{});
        EXPECT_EQ(partlyRead, c.damaged && c.textRead ? std::vector<int>{1} : std::vector<int>{});
        EXPECT_NE(pages[1].find("Second"), std::string::npos) << pages[1];
    }
}

// The same file as test_text_lost_inside_a_filter_is_reported in
// tests/unit/rag/test_damaged_pdf_page.py: both readers must agree.
TEST(PdfTextTest, TextLostInsideAFilterIsReported) {
    const auto cases = nlohmann::json::parse(fixture("rag/damaged_page_content.json"))["cases"];
    ASSERT_GT(cases.size(), 30u);
    for (const auto& c : cases) {
        const std::string hex = c["hex"], filter = c["filter"], text = c["text"];
        std::string data;
        for (size_t i = 0; i < hex.size(); i += 2) data += static_cast<char>(std::stoi(hex.substr(i, 2), nullptr, 16));
        const std::string dict = filter.empty() ? "" : " /Filter " + filter;
        for (const bool asForm : {false, true}) {
            SCOPED_TRACE(c["name"].get<std::string>() + (asForm ? " in a form" : ""));
            // Page 2 lists the form too, but does not draw it.
            const std::string page =
                "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 5 0 R >> /XObject << /X1 7 0 R >> >> /Contents ";
            const std::string pdf = buildPdf(
                {"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
                 page + (asForm ? "8 0 R >>" : "7 0 R >>"), page + "6 0 R >>", kHelvetica,
                 stream("BT /F1 12 Tf 72 700 Td (Second page) Tj ET"),
                 stream(data, dict + (asForm ? " /Type /XObject /Subtype /Form" : "")), stream("/X1 Do")});
            std::vector<int> damaged, partlyRead;
            const auto pages = pagesOf(pdfText(pdf, kLimit, &damaged, &partlyRead));
            ASSERT_EQ(pages.size(), 2u);
            EXPECT_EQ(pages[0].find("First") != std::string::npos, text == "all" || text == "part") << pages[0];
            if (text == "all") EXPECT_NE(pages[0].find("Last"), std::string::npos) << pages[0];
            EXPECT_EQ(damaged, text == "none" ? std::vector<int>{1} : std::vector<int>{});
            EXPECT_EQ(partlyRead, text == "part" ? std::vector<int>{1} : std::vector<int>{});
            EXPECT_NE(pages[1].find("Second page"), std::string::npos) << pages[1];
            // A caller that can't tell the two apart, or can't report either, must not miss it.
            std::vector<int> either;
            pdfText(pdf, kLimit, &either);
            EXPECT_EQ(either.empty(), text == "all" || text == "blank");
            if (!either.empty()) EXPECT_THROW(pdfText(pdf, kLimit), std::runtime_error);
        }
    }
}

TEST(PdfTextTest, AFileCutOffInsideAPageReportsThatPage) {
    std::string pdf = gaia::test::pdfWithDamagedPages(3, {});
    pdf.resize(pdf.find("(Marker3.)") + 10);
    pdf += " Tj";
    std::vector<int> damaged, partlyRead;
    const auto pages = pagesOf(pdfText(pdf, kLimit, &damaged, &partlyRead));
    ASSERT_EQ(pages.size(), 3u);
    EXPECT_TRUE(damaged.empty());
    EXPECT_EQ(partlyRead, std::vector<int>{3});
    EXPECT_NE(pages[2].find("Marker3."), std::string::npos) << pages[2];
}

TEST(PdfTextTest, ADamagedCharacterMapIsReportedOnThePagesThatUseIt) {
    const std::string page = "<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 5 0 R /F2 8 0 R >> >> /Contents ";
    const std::string pdf = buildPdf(
        {"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>", page + "6 0 R >>",
         page + "7 0 R >>", kHelvetica, stream("BT /F2 12 Tf 72 700 Td <00010002> Tj ET"),
         stream("BT /F1 12 Tf 72 700 Td (Second page) Tj ET"),
         "<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H /DescendantFonts [9 0 R] /ToUnicode 10 0 R >>",
         "<< /Type /Font /Subtype /CIDFontType2 /BaseFont /X /DW 600 >>",
         stream(std::string(200, '\xff'), " /Filter /FlateDecode")});
    std::vector<int> damaged, partlyRead;
    pdfText(pdf, kLimit, &damaged, &partlyRead);
    EXPECT_EQ(damaged, std::vector<int>{1}) << "none of its letters are known, but it is not blank";
    EXPECT_TRUE(partlyRead.empty());
}

TEST(PdfTextTest, AFormIsStillReadAfterADamagedPageUsedIt) {
    const std::string page = "<< /Type /Page /Parent 2 0 R /Contents 5 0 R /Resources << /Font << /F1 8 0 R >> /XObject << /X1 6 0 R /X2 ";
    const std::string pdf = buildPdf(
        {"<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
         page + "7 0 R >> >> >>", page + "9 0 R >> >> >>", stream("/X1 Do"),
         stream("BT /F1 12 Tf 72 700 Td (Shared form) Tj ET /X2 Do", " /Type /XObject /Subtype /Form"),
         stream("{{{", " /Type /XObject /Subtype /Form /Filter /ASCII85Decode"), kHelvetica, stream("")});
    // The form takes its resources from the page drawing it, so only page 1 reaches the broken /X2.
    std::vector<int> damaged, partlyRead;
    const auto pages = pagesOf(pdfText(pdf, kLimit, &damaged, &partlyRead));
    ASSERT_EQ(pages.size(), 2u);
    EXPECT_TRUE(damaged.empty());
    EXPECT_EQ(partlyRead, std::vector<int>{1});
    EXPECT_NE(pages[0].find("Shared form"), std::string::npos) << pages[0];
    EXPECT_NE(pages[1].find("Shared form"), std::string::npos) << pages[1];
}

TEST(PdfTextTest, AFileWithOnlyDamagedPagesFails) {
    std::vector<int> damaged;
    try {
        pdfText(gaia::test::pdfWithDamagedPages(3, {1, 2}, {3}), kLimit, &damaged);
        FAIL() << "nothing in it could be read";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("every page is damaged"), std::string::npos) << e.what();
    }
}

TEST(PdfTextTest, DamagedPagesAreNamedAsRanges) {
    EXPECT_EQ(gaia::detail::damagedPagesText({23}), "page 23 is damaged and couldn't be read");
    EXPECT_EQ(gaia::detail::damagedPagesText({3, 5, 6, 7}), "pages 3, 5-7 are damaged and couldn't be read");
    EXPECT_EQ(gaia::detail::damagedPagesText({}, {4}), "page 4 is damaged and only partly read");
    EXPECT_EQ(gaia::detail::damagedPagesText({3}, {4, 5}),
              "page 3 is damaged and couldn't be read, and pages 4-5 are damaged and only partly read");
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
