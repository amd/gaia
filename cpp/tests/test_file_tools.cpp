// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/env.h"
#include "support/pdf_with_blank_pages.h"
#include "support/unique_temp.h"
#include <array>
#include <gtest/gtest.h>
#include <gaia/approval_text.h>
#include <gaia/file_tools.h>
#include <gaia/secrets.h>
#include <gaia/process.h>
#include <gaia/tool_registry.h>
#include "disk_usage.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <map>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "support/pdf_with_damaged_pages.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <unistd.h>
#endif

namespace fs = std::filesystem;
using namespace gaia;

class FileToolsTest : public ::testing::Test {
protected:
    fs::path tempDir_;

    void SetUp() override {
        tempDir_ = fs::temp_directory_path() / testsupport::perProcess("gaia_file_tools_test");
        fs::create_directories(tempDir_);
        // The read/write anchor table is process-wide; clear it so these
        // cases are independent of each other and of run order.
        FileStateTracker::instance().clear();
    }

    void TearDown() override {
        FileStateTracker::instance().clear();
        std::error_code ec;
        fs::remove_all(tempDir_, ec);
    }

    /// Write a helper file and return its path.
    std::string writeFile(const std::string& name, const std::string& content) {
        fs::path p = tempDir_ / name;
        if (p.has_parent_path()) {
            fs::create_directories(p.parent_path());
        }
        std::ofstream f(p, std::ios::binary);
        f << content;
        f.close();
        return p.string();
    }

    /// Read a file back for verification.
    std::string readFile(const std::string& path) {
        std::ifstream f(path, std::ios::binary);
        std::ostringstream buf;
        buf << f.rdbuf();
        return buf.str();
    }
};

// ---------------------------------------------------------------------------
// file_read tests
// ---------------------------------------------------------------------------

TEST_F(FileToolsTest, FileRead_LogMetadataCountsTheWholeFileAndKeepsTimestampOutOfComponents) {
    const auto inspect = FileIOTools::fileRead().callback;
    std::string text;
    for (int i = 0; i < 1250; ++i) text += "2026-06-02 04:11:32 INFO  api: no ERROR here\r\n";
    text += "2026-06-02 04:11:33 ERROR queue: timeout\r\n";
    text += "2026-06-02T04:11:34Z [ERROR] [queue] timeout\n";
    text += "at worker.py:42\nERROR no label\nWARN api: overload\nERROR mail: failure";
    const auto file = writeFile("service.LOG", text);
    const auto result = inspect({{"path", file}, {"metadata", true}});
    ASSERT_TRUE(result.contains("log_summary")) << result;
    EXPECT_EQ(result.at("preview_truncated"), true);
    const auto summary = result.at("log_summary");
    EXPECT_EQ(summary.at("unparsed_lines"), 1);
    const auto& levels = summary.at("levels");
    EXPECT_EQ(levels.at("INFO").at("lines"), 1250);
    EXPECT_EQ(levels.at("ERROR").at("lines"), 4);
    EXPECT_EQ(levels.at("ERROR").at("components"), (json{{"queue", 2}, {"mail", 1}}));
    EXPECT_EQ(levels.at("ERROR").at("unlabeled"), 1);
    EXPECT_EQ(levels.at("WARN").at("components").at("api"), 1);
    EXPECT_FALSE(inspect({{"path", file}, {"end_line", 3}}).contains("log_summary"));
}

TEST_F(FileToolsTest, FileRead_LogMetadataOmitsPartialAndUnboundedComponentCounts) {
    const auto inspect = FileIOTools::fileRead().callback;
    std::string text;
    for (int i = 0; i < 100; ++i) text += "WARN task-" + std::to_string(i) + ": slow\n";
    auto report = inspect({{"path", writeFile("many.log", text)}, {"metadata", true}}).at("log_summary");
    EXPECT_EQ(report.at("levels").at("WARN").at("lines"), 100);
    EXPECT_FALSE(report.at("levels").at("WARN").contains("components"));
    EXPECT_TRUE(report.contains("notice"));
    const auto huge = writeFile("huge.log", text + std::string(8 * 1024 * 1024, 'a'));
    const auto result = inspect({{"path", huge}, {"metadata", true}});
    EXPECT_TRUE(result.contains("notice"));
    EXPECT_FALSE(result.contains("log_summary"));
    EXPECT_FALSE(inspect({{"path", writeFile("plain.log", "no ERROR field")}, {"metadata", true}})
                     .contains("log_summary"));
}

TEST_F(FileToolsTest, FileRead_MetadataCountsQuotedRecordsAndRespectsAccess) {
    const auto inspect = FileIOTools::fileRead().callback;
    const std::string csv = "\"Name, full\",Qty\r\n\"one\r\nline\",3\r\nX,4\r\n";
    auto path = writeFile("sales.CSV", csv);
    auto result = inspect({{"path", path}, {"metadata", true}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["mime_type"], "text/csv");
    EXPECT_EQ(result["size_bytes"], csv.size());
    EXPECT_TRUE(result["modified_unix"].is_number());
    EXPECT_EQ(result["lines"], 4);
    EXPECT_EQ(result["data_rows"], 2);
    EXPECT_EQ(result["columns"], json::array({"Name, full", "Qty"}));
    EXPECT_EQ(result["preview"], csv);
    EXPECT_FALSE(result.contains("content"));
    const auto pdf = inspect({{"path", writeFile("damaged.pdf", gaia::test::pdfWithDamagedPages(4, {3}, {}, {}, {2}))}, {"metadata", true}});
    EXPECT_EQ(pdf.value("pages", 0), 4) << pdf.dump();
    EXPECT_EQ(pdf.value("pages_damaged", ""), "3") << pdf.dump();
    EXPECT_EQ(pdf.value("pages_partly_read", ""), "2") << pdf.dump();
    EXPECT_TRUE(inspect({{"path", path}, {"metadata", true}, {"start_line", 1}}).contains("error"));
    EXPECT_TRUE(inspect({{"path", writeFile(".env", "secret")}, {"metadata", true}}).contains("error"));
    EXPECT_TRUE(inspect({{"path", writeFile("bad.csv", "\"open")}, {"metadata", true}}).contains("table_notice"));
}

TEST_F(FileToolsTest, FileRead_MetadataBoundsAndBinaryHeaders) {
    auto inspect = [&](const std::string& path) {
        return FileIOTools::fileRead().callback({{"path", path}, {"metadata", true}});
    };
    auto png = inspect(writeFile("image.bin", std::string("\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x20\0\0\0\x10", 24)));
    EXPECT_EQ(png["width"], 32);
    EXPECT_EQ(png["height"], 16);
    EXPECT_EQ(png["mime_type"], "image/png");
    EXPECT_FALSE(png.contains("preview"));
    EXPECT_TRUE(inspect(writeFile("bad.jpg", "\xff\xd8\xff\xc0\xff\xff")).contains("image_notice"));
    auto wide = inspect(writeFile("wide.txt", std::string("\xff\xfeX\0", 4)));
    EXPECT_EQ(wide["preview"], "X");
    auto large = writeFile("large.tsv", std::string(8192, 'z'));
    fs::resize_file(large, 8 * 1024 * 1024 + 1);
    auto info = inspect(large);
    EXPECT_TRUE(info.contains("notice"));
    EXPECT_EQ(info["preview"].get<std::string>().size(), 1024u);
    EXPECT_FALSE(info.contains("lines"));
    EXPECT_FALSE(info.contains("data_rows"));
}

TEST_F(FileToolsTest, FileRead_BasicContent) {
    std::string path = writeFile("hello.txt", "line1\nline2\nline3\n");

    ToolInfo tool = FileIOTools::fileRead();
    ASSERT_TRUE(tool.callback);

    json result = tool.callback({{"path", path}});
    EXPECT_FALSE(result.contains("error"));
    EXPECT_EQ(result["path"], path);
    EXPECT_EQ(result["lines"], 3);
    // Content should contain all three lines
    std::string content = result["content"].get<std::string>();
    EXPECT_TRUE(content.find("line1") != std::string::npos);
    EXPECT_TRUE(content.find("line2") != std::string::npos);
    EXPECT_TRUE(content.find("line3") != std::string::npos);
}

TEST_F(FileToolsTest, FileRead_PdfHeaderWinsOverEncodingAndFilename) {
    const auto pdf = test::pdfWithBlankPages();
    ASSERT_EQ(textKind(pdf), TextKind::Utf8);
    const auto read = FileIOTools::fileRead([](const std::string& ext) { return "Reader for " + ext; }).callback;
    for (const auto& path : {writeFile("ledger.pdf", pdf), writeFile("renamed.xlsx", "\xef\xbb\xbf \r\n" + pdf),
                             writeFile("padded", std::string(1023, ' ') + pdf),
                             writeFile("binary.pdf", pdf + std::string(512, '\0'))}) {
        SCOPED_TRACE(path);
        const auto result = read({{"path", path}, {"start_line", 2}});
        EXPECT_NE(result.value("error", "").find("Reader for .pdf"), std::string::npos) << result.dump();
        EXPECT_EQ(result.value("error", "").find("needs a .pdf extension"), std::string::npos) << result.dump();
        EXPECT_FALSE(result.contains("content"));
        const auto info = read({{"path", path}, {"metadata", true}});
        EXPECT_EQ(info.at("mime_type"), "application/pdf");
        EXPECT_FALSE(info.contains("preview"));
    }
}

TEST_F(FileToolsTest, FileRead_EmptyPdfKeepsItsDeclaredType) {
    const auto path = writeFile("empty.pdf", "");
    const auto info = FileIOTools::fileRead().callback({{"path", path}, {"metadata", true}});
    EXPECT_EQ(info.value("mime_type", ""), "application/pdf") << info.dump();
    EXPECT_EQ(info.value("size_bytes", 1u), 0u);
}

TEST_F(FileToolsTest, FileRead_QuotingAPdfHeaderIsStillText) {
    const auto read = FileIOTools::fileRead().callback;
    const std::string note = "The first line of a PDF looks like this:\n%PDF-1.4";
    for (const auto& name : {"notes.txt", "notes.pdf"}) {
        const auto path = writeFile(name, note);
        EXPECT_EQ(read({{"path", path}}).value("content", ""), note);
        const auto info = read({{"path", path}, {"metadata", true}});
        EXPECT_EQ(info.value("preview", ""), note);
        EXPECT_EQ(info.value("mime_type", ""), "text/plain");
    }
}

TEST_F(FileToolsTest, FileRead_OneRepeatedCharacterIsDescribedNotReturned) {
    ToolInfo tool = FileIOTools::fileRead();
    json result = tool.callback({{"path", writeFile("report.txt", std::string(4000, 'D'))}});
    EXPECT_FALSE(result.contains("error"));
    EXPECT_LT(result["content"].get<std::string>().size(), 40u);
    EXPECT_NE(result["note"].get<std::string>().find("no real content"), std::string::npos);

    json large = tool.callback({{"path", writeFile("big.txt", std::string(40000, 'D'))}});
    EXPECT_NE(large.value("note", "").find("first 32 KB"), std::string::npos) << large.dump().substr(0, 300);
    std::string column;
    for (int i = 0; i < 1500; ++i) column += "0\n";
    EXPECT_FALSE(tool.callback({{"path", writeFile("column.txt", column)}}).contains("note"));

    // Real text, a short run, and a ranged read come back as they are.
    json prose = tool.callback({{"path", writeFile("prose.txt", std::string(3000, 'a') + " then a sentence.")}});
    EXPECT_FALSE(prose.contains("note"));
    json brief = tool.callback({{"path", writeFile("rule.txt", std::string(200, '-'))}});
    EXPECT_EQ(brief["content"].get<std::string>().size(), 200u);
    std::string rows;
    for (int i = 0; i < 600; ++i) rows += "0,0\n";
    json ranged = tool.callback({{"path", writeFile("zeros.csv", rows)}, {"start_line", 1}, {"end_line", 5}});
    EXPECT_EQ(ranged.value("note", "").find("no real content"), std::string::npos);
}

TEST_F(FileToolsTest, FileRead_AMissingFileNamesTheNearMatchBesideIt) {
    ToolInfo tool = FileIOTools::fileRead();
    const std::string real = writeFile("q3_summary.md", "Revenue: 412,000\n");
    const std::string typo = real.substr(0, real.size() - std::string("q3_summary.md").size()) + "q3_sumary.md";
    const std::string error = tool.callback({{"path", typo}}).value("error", "");
    EXPECT_NE(error.find("q3_summary.md"), std::string::npos) << error;
    EXPECT_NE(error.find("tell the user"), std::string::npos) << error;
    const std::string other = real.substr(0, real.size() - std::string("q3_summary.md").size()) + "budget.md";
    const std::string unlike = tool.callback({{"path", other}}).value("error", "");
    EXPECT_EQ(unlike.find("nearly the same name"), std::string::npos) << "no near match is claimed" << unlike;
}

TEST_F(FileToolsTest, FileRead_ALaterVersionBesideTheFileIsPointedOut) {
    ToolInfo tool = FileIOTools::fileRead();
    const std::string v1 = writeFile("pricing_policy_v1.md", "Discount limit: 15%\n");
    writeFile("pricing_policy_v2.md", "Discount limit: 12%\n");
    const std::string old = writeFile("terms_2024.md", "Net 30\n");
    const std::string current = writeFile("terms_2026.txt", "Net 45\n");
    EXPECT_NE(tool.callback({{"path", v1}}).value("note", "").find("pricing_policy_v2.md"), std::string::npos);
    EXPECT_NE(tool.callback({{"path", old}}).value("note", "").find("terms_2026.txt"), std::string::npos);
    const std::string newest = tool.callback({{"path", current}}).value("note", "");
    EXPECT_NE(newest.find("terms_2024.md"), std::string::npos) << newest;
    EXPECT_NE(newest.find("earlier version"), std::string::npos) << newest;

    // Dated notes, data files and unrelated names are not versions of one document.
    const std::string roundup = writeFile("news_2026-09.md", "a\n");
    writeFile("news_2026-10.md", "b\n");
    const std::string data = writeFile("sales_2024.csv", "a,b\n1,2\n");
    writeFile("sales_2025.csv", "a,b\n3,4\n");
    const std::string lone = writeFile("v1.md", "x\n");
    writeFile("v2.md", "y\n");
    for (const std::string& p : {roundup, data, lone}) {
        EXPECT_FALSE(tool.callback({{"path", p}}).contains("note")) << p;
    }
}

TEST_F(FileToolsTest, FileRead_Utf16TextIsDecoded) {
    ToolInfo tool = FileIOTools::fileRead();
    std::string raw = "\xFF\xFE";
    for (char c : std::string("team,score\r\nSync,4\r\nCore,9\r\nSync,6\r\n")) {
        raw.push_back(c);
        raw.push_back('\0');
    }
    raw += std::string("\xE9\x00\n\x00", 4);  // e-acute, then a line end
    const std::string path = writeFile("survey_utf16.csv", raw);
    const json read = tool.callback({{"path", path}});
    EXPECT_EQ(read.value("content", ""), "team,score\nSync,4\nCore,9\nSync,6\n\xC3\xA9") << read.dump();
    EXPECT_NE(read.value("note", "").find("UTF-16"), std::string::npos);
    EXPECT_NE(read.value("summary", "").find("score by team: Sync 10"), std::string::npos) << read.dump();
    EXPECT_EQ(tool.callback({{"path", path}, {"start_line", 2}, {"end_line", 2}}).value("content", ""), "Sync,4");
}

TEST_F(FileToolsTest, FileRead_AStrayWindows1252ByteIsShownAsItsCharacter) {
    ToolInfo tool = FileIOTools::fileRead();
    const std::string menu = writeFile("menu.txt", "Tasting menu for ten: \x80" "1,250\nCaf\xE9 terrace, na\xC3\xAFve art\n");
    const json read = tool.callback({{"path", menu}});
    const std::string content = read.value("content", "");
    EXPECT_NE(content.find("\xE2\x82\xAC" "1,250"), std::string::npos) << content;
    EXPECT_NE(content.find("Caf\xC3\xA9 terrace, na\xC3\xAFve"), std::string::npos) << content;
    EXPECT_NE(read.value("note", "").find("2 bytes are not UTF-8"), std::string::npos) << read.dump();
    const std::string plain = writeFile("plain.txt", "na\xC3\xAFve\n");
    EXPECT_FALSE(tool.callback({{"path", plain}}).contains("note"));
}

TEST_F(FileToolsTest, FileRead_AWindows1252FileIsDecoded) {
    ToolInfo tool = FileIOTools::fileRead();
    const std::string menu = writeFile("menu_ansi.txt", "Caf\xE9 cr\xE8me br\xFBl\xE9" "e \x97 \x80" "12, \xE0 la carte\n");
    const json read = tool.callback({{"path", menu}});
    EXPECT_EQ(read.value("content", ""),
              "Caf\xC3\xA9 cr\xC3\xA8me br\xC3\xBBl\xC3\xA9" "e \xE2\x80\x94 \xE2\x82\xAC" "12, \xC3\xA0 la carte")
        << read.dump();
    EXPECT_NE(read.value("note", "").find("Windows-1252"), std::string::npos) << read.dump();

    // Russian in CP1251 is valid Windows-1252 too, but would decode to gibberish.
    const std::string russian = writeFile("notes_1251.txt", "\xcf\xf0\xe8\xe2\xe5\xf2 \xec\xe8\xf0 \xef\xf0\xe8\xe2\xe5\xf2\n");
    EXPECT_NE(tool.callback({{"path", russian}}).value("error", "").find("legacy encoding"), std::string::npos);
    // A byte Windows-1252 leaves undefined rules it out.
    const std::string undefined = writeFile("undefined.txt", "Caf\xE9 cr\xE8me br\xFBl\xE9" "e \x81\x9D\n");
    EXPECT_NE(tool.callback({{"path", undefined}}).value("error", "").find("legacy encoding"), std::string::npos);
}

// file_edit adds ASCII to a Windows-1252 file but refuses text that would land as UTF-8 inside it.
TEST_F(FileToolsTest, FileEdit_AWindows1252FileTakesOnlyAsciiText) {
    const std::string raw = "Caf\xE9 cr\xE8me, price 12\n";
    const std::string menu = writeFile("menu_edit.txt", raw);
    ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", menu}}).contains("error"));
    const json refused =
        FileIOTools::fileEdit().callback({{"path", menu}, {"old_string", "price"}, {"new_string", "prix \xC3\xA0"}});
    EXPECT_NE(refused.value("error", "").find("legacy encoding"), std::string::npos) << refused.dump();
    EXPECT_EQ(readFile(menu), raw) << "a refused edit leaves the file as it was";
    const json edited =
        FileIOTools::fileEdit().callback({{"path", menu}, {"old_string", "price"}, {"new_string", "cost"}});
    EXPECT_FALSE(edited.contains("error")) << edited.dump();
    EXPECT_EQ(readFile(menu), "Caf\xE9 cr\xE8me, cost 12\n");
}

// The text a helper's quotes are checked against is decoded the way file_read shows it.
TEST(DecodeLegacyText, DecodesWhatFileReadDecodes) {
    EXPECT_EQ(decodeLegacyText("Caf\xE9 cr\xE8me\n"), "Caf\xC3\xA9 cr\xC3\xA8me\n");
    EXPECT_EQ(decodeLegacyText(std::string("\xFF\xFE" "A\0", 4)), "A");
    EXPECT_EQ(decodeLegacyText("plain text\n"), "plain text\n");
    const std::string russian = "\xcf\xf0\xe8\xe2\xe5\xf2 \xec\xe8\xf0\n";
    EXPECT_EQ(decodeLegacyText(russian), russian) << "other code pages are left as they are";
}

TEST_F(FileToolsTest, FileRead_PaidAmountsAndIdentifiersAreDistinct) {
    const auto file = writeFile(
        "paid.csv", "OrderID;Amount Paid;Paid Id;Unpaid;SepaID;SpaId;SEPAId\n"
                    "200;100.75;700;12;810;901;411\n201;-25.50;710;15;811;902;412\n202;80.00;720;7;812;903;413\n");
    const auto read = FileIOTools::fileRead().callback({{"path", file}});
    const auto summary = read.value("summary", "");
    EXPECT_NE(summary.find("Amount Paid: total 155.25 over 3 rows"), std::string::npos) << summary;
    EXPECT_NE(summary.find("Unpaid: total 34 over 3 rows"), std::string::npos) << summary;
    for (const std::string id : {"OrderID", "Paid Id", "SepaID", "SpaId", "SEPAId"}) {
        EXPECT_EQ(summary.find(id + ": total"), std::string::npos) << summary;
    }
}

TEST_F(FileToolsTest, FileRead_BidAmountsDoNotMakeJobIdsNumeric) {
    const auto file = writeFile(
        "bids.csv", "JobID;Bid;Highest BID;winningBid;ClubId\n"
                    "101;12;30;15;401\n102;10;20;13;402\n103;20;25;21;403\n");
    const auto read = FileIOTools::fileRead().callback({{"path", file}});
    const auto summary = read.value("summary", "");
    for (const std::string total : {"Bid: total 42 over", "Highest BID: total 75 over", "winningBid: total 49 over"}) {
        EXPECT_NE(summary.find(total), std::string::npos) << summary;
    }
    EXPECT_EQ(summary.find("JobID: total"), std::string::npos) << summary;
    EXPECT_EQ(summary.find("ClubId: total"), std::string::npos) << summary;
}

TEST_F(FileToolsTest, FileRead_ACsvComesWithItsTotals) {
    ToolInfo tool = FileIOTools::fileRead();
    const std::string messy = writeFile(
        "sales_messy.csv",
        "Date,Region,Rep,Amount\n2026-01-04,North,Priya,\"$1,204.50\"\n2026-01-06,south,Marco,880.00\n"
        "2026-01-09,North ,Priya,\"$2,310.00\"\n\nDate,Region,Rep,Amount\n2026-02-22,NORTH,Lena,\"$1,480.00\"\n"
        "TOTAL,,,\"$5,874.50\"\n");
    const json read = tool.callback({{"path", messy}});
    const std::string summary = read.value("summary", "");
    EXPECT_NE(summary.find("all 4 data rows"), std::string::npos) << summary;
    EXPECT_NE(summary.find("Amount: total 5874.50 over 4 rows (average 1468.6"), std::string::npos) << summary;
    EXPECT_NE(summary.find("Amount by Region: North 4994.50 (85.0%), south 880.00 (15.0%)"), std::string::npos)
        << summary;
    EXPECT_NE(summary.find("Amount by Date: 2026-01 4394.50"), std::string::npos) << summary;
    EXPECT_NE(summary.find("W-SUN starts Monday, W-MON starts Tuesday"), std::string::npos) << summary;
    EXPECT_NE(summary.find("rows by Rep: Lena 1, Marco 1, Priya 2"), std::string::npos) << summary;
    EXPECT_NE(read.value("note", "").find("summary field"), std::string::npos);

    // Semicolons, whole numbers, and a cell that is not a number.
    const std::string ledger = writeFile("ledger.csv", "team;units\nA;3\nB;n/a\nA;4\nB;5\nA;1\n");
    const std::string units = tool.callback({{"path", ledger}}).value("summary", "");
    EXPECT_EQ(units.find("W-SUN"), std::string::npos);
    EXPECT_NE(units.find("units: total 13 over 4 rows"), std::string::npos) << units;
    EXPECT_NE(units.find("1 cells are not numbers"), std::string::npos) << units;
    EXPECT_NE(units.find("units by team: A 8 (61.5%), B 5 (38.5%)"), std::string::npos) << units;
    EXPECT_NE(units.find("average units by team: B 5.00, A 2.67"), std::string::npos) << units;

    // A header with no rows points at the log beside it.
    const std::string empty = writeFile("orders_2026-09.csv", "order_id,amount\n");
    writeFile("export_run.txt", "ERROR could not connect\n");
    EXPECT_NE(tool.callback({{"path", empty}}).value("note", "").find("export_run.txt"), std::string::npos);

    const std::string euro = writeFile("konto.csv", "posten;betrag\nMiete;1.200,50\nStrom;80,25\nMiete;1200,50\n");
    const std::string betrag = tool.callback({{"path", euro}}).value("summary", "");
    EXPECT_NE(betrag.find("betrag: total 2481.25 over 3 rows"), std::string::npos) << betrag;

    // Nothing to total: no summary.
    const std::string words = writeFile("words.csv", "term,meaning\nalpha,the first one of a long series of them\n"
                                                     "beta,the second one of a long series of things\n");
    EXPECT_FALSE(tool.callback({{"path", words}}).contains("summary"));
}

// Python runs the same table in tests/unit/test_data_service.py.
TEST_F(FileToolsTest, FileRead_ACsvsNumberAndDateStylesAreReadAsThePythonToolDoes) {
    std::ifstream in(fs::u8path(GAIA_REPO_FIXTURES_DIR) / "csv_locale_cases.json");
    ASSERT_TRUE(in) << "tests/fixtures/csv_locale_cases.json is missing";
    const json fixture = json::parse(in);
    ToolInfo tool = FileIOTools::fileRead();
    const auto summarize = [&](const std::string& text) {
        return tool.callback({{"path", writeFile("ledger.csv", text)}}).value("summary", "");
    };
    const auto table = [](const json& cells) {
        std::string text = "Item;Amount\n";
        for (const auto& cell : cells) text += "A;" + cell.get<std::string>() + "\n";
        return text;
    };

    ASSERT_GE(fixture["amounts"].size(), 30u);
    for (const auto& c : fixture["amounts"]) {
        const std::string summary = summarize(table(c[0]));
        const std::string label = "Amount: total ";
        const size_t at = summary.find(label);
        ASSERT_NE(at, std::string::npos) << c.dump() << summary;
        EXPECT_NEAR(std::strtod(summary.c_str() + at + label.size(), nullptr), c[1].get<double>(), 0.0051) << c.dump();
        EXPECT_NE(summary.find(" over " + std::to_string(c[0].size()) + " rows"), std::string::npos)
            << c.dump() << summary;
    }
    ASSERT_GE(fixture["notes"].size(), 8u);
    for (const auto& c : fixture["notes"]) {
        const std::string summary = summarize(table(c[0]));
        ASSERT_NE(summary.find("Amount: total "), std::string::npos) << c.dump() << summary;
        if (c[1].is_null()) {
            EXPECT_EQ(summary.find("decimal"), std::string::npos) << c.dump() << summary;
        } else {
            EXPECT_NE(summary.find(c[1].get<std::string>()), std::string::npos) << c.dump() << summary;
        }
    }
    ASSERT_GE(fixture["dates"].size(), 7u);
    for (const auto& c : fixture["dates"]) {
        std::string text = "Date;Amount\n";
        for (const auto& date : c[0]) text += date.get<std::string>() + ";5\n";
        const std::string summary = summarize(text);
        ASSERT_EQ(c[1].size(), 1u);
        const std::string want = "Amount by Date: " + c[1][0].get<std::string>() + " " +
                                 std::to_string(5 * c[0].size()) + " (100.0%)";
        EXPECT_NE(summary.find(want), std::string::npos) << c.dump() << summary;
    }
    ASSERT_GE(fixture["unreadable"].size(), 5u);
    for (const auto& c : fixture["unreadable"]) {
        const std::string summary = summarize(table({"45,000", "12,5", c, "10", "20"}));
        EXPECT_NE(summary.find("Amount: total 45042.50 over 4 rows"), std::string::npos) << c << summary;
        EXPECT_NE(summary.find("1 cells are not numbers"), std::string::npos) << c << summary;
    }
}

TEST_F(FileToolsTest, FileRead_AGermanCsvIsTotalledByMonth) {
    ToolInfo tool = FileIOTools::fileRead();
    const auto summarize = [&](const std::string& text) {
        return tool.callback({{"path", writeFile("umsatz.csv", text)}}).value("summary", "");
    };
    const std::string german = summarize(
        "Datum;Posten;Betrag\n13.02.2026;Miete;1.234\n01.03.2026;Strom;89,90\n03.02.2026;Miete;1.234,50 \xE2\x82\xAC\n");
    EXPECT_NE(german.find("Betrag: total 2558.40 over 3 rows"), std::string::npos) << german;
    EXPECT_NE(german.find("rows by Datum (dates read day first): 2026-02 2, 2026-03 1"), std::string::npos) << german;
    EXPECT_NE(german.find("Betrag by Datum: 2026-02 2468.50 (96.5%), 2026-03 89.90 (3.5%)"), std::string::npos)
        << german;
    EXPECT_NE(german.find("Betrag by Posten: Miete 2468.50"), std::string::npos) << german;

    // A date that doesn't exist moves no other row.
    const std::string invalid = summarize("Datum;Betrag\n13.02.2026;1\n01.02.2026, 10:15;2\n02.30.2026;4\n");
    EXPECT_NE(invalid.find("2026-02 3 "), std::string::npos) << invalid;
    EXPECT_NE(invalid.find("02.30.2026 4 "), std::string::npos) << invalid;
    EXPECT_NE(summarize("Date;Amount\n01/02/2026;1\n01/03/2026;2\n").find("rules out day first"), std::string::npos);
    EXPECT_NE(summarize("Date;Amount\n01/02/2026;1\n01/13/2026;2\n").find("(dates read month first):"),
              std::string::npos);

    // Proof of both orders is reported, whichever comes first. A date that doesn't exist proves nothing.
    for (const char* dates : {"01.03.2026;1\n13.02.2026;2\n02.14.2026;4\n", "02.14.2026;4\n13.02.2026;2\n01.03.2026;1\n"}) {
        const std::string both = summarize(std::string("Datum;Betrag\n") + dates);
        EXPECT_NE(both.find("(mixed day-first and month-first dates."), std::string::npos) << both;
        EXPECT_NE(both.find("Tell the user to check them): 2026-01 1, 2026-02 2"), std::string::npos) << both;
        EXPECT_NE(both.find("Betrag by Datum: 2026-01 1 (14.3%), 2026-02 6 (85.7%)"), std::string::npos) << both;
    }
    for (const char* dates : {"02.14.2026;1\n01.03.2026;2\n", "02.14.2026;1\n31.04.2026;2\n"}) {
        const std::string clean = summarize(std::string("Datum;Betrag\n") + dates);
        EXPECT_NE(clean.find("rows by Datum (dates read month first):"), std::string::npos) << clean;
    }

    // An impossible time is not evidence for the order of 01/02.
    for (const std::string bad : {" 29:90", " 25:00", "T11:12:60Z", " 01:23+24:00", " 00:13 PM",
                                  " 11:29:10+01:70", " 23:60", "T09:20:07.", "T13:10+02:", "T09:30-",
                                  " 13:30 PM UTC", " 00:30 AM -0500", " 10:15 junk",
                                  " 29:90 Uhr", " 13:00 a.m.", " 00:13 p.m.", " 12:60 P.M.",
                                  " 24:01", "T24:00:01", "T24:00:00.01Z", " 24:00 PM", " 10.60", " 25h00",
                                  " 13:00\xE2\x80\xAFPM", "T10:15+01:60[UTC]", "T10:15+01:00[]",
                                  " 1", " 0 AM", " 13 PM", " 25 Uhr", " 25h", " 10:", " 14h7", " 14h60",
                                  " (foo)", " Friday junk", " (Fri) 25:10", " 29:00 (Fri)", " 1 PM +26:00"}) {
        for (const std::string prefix : {"13/02/2026", "2026-02-13"}) {
            const auto date = prefix + bad;
            const auto result = summarize("Date;Amount\n01/02/2026;1\n" + date + ";2\n2026-03-17;4\n");
            EXPECT_NE(result.find("2026-01 1 "), std::string::npos) << date << result;
            EXPECT_NE(result.find(date + " 2 "), std::string::npos) << date << result;
        }
    }
    for (const std::string tail : {" 1:30 PM", "T00:00:00.123Z", ", 10:15", " 01:23+01:30", " 12:00 am",
                                   " 1:30 PM UTC", " 1:30 PM -0500", " 10:15 CET", " 10:15 CEST",
                                   " 10:15 Uhr", " 1:30 p.m.", " 12:00 a.m.", " 9:30 A.M. UTC",
                                   " 10.15", " 14h30", " 24:00", "T24:00:00.000Z", " 1:30\xC2\xA0PM",
                                   " 1:30\xE2\x80\xAFPM", "T10:15+01:00[Europe/Berlin]", " 1 PM", " 10 Uhr",
                                   " 14h", " 14 h 30", " 9am", " 12 p.m. UTC", " 1\xE2\x80\xAFPM", " (Fri)",
                                   " Friday", ", Fri.", " (Fri) 1 PM", " 1 PM (Friday)"}) {
        const auto result = summarize("Date;Amount\n01/02/2026;1\n13/02/2026" + tail + ";2\n2026-03-17;4\n");
        EXPECT_NE(result.find("Amount by Date: 2026-02 3 (42.9%)"), std::string::npos) << tail << result;
    }

    // A time zone after an ISO date doesn't matter, in every cell or only one.
    for (const std::string zoned : {"2026-02-01 10:00:00+00", "2026-02-01 10:00:00 UTC", "2026-02-01 10:00:00 -0500",
                                    "2026-02-01 10:00 Uhr", "2026-02-01 1:30 p.m.", "2026-02-01 10.15",
                                    "2026-02-01 14h30", "2026-02-28T24:00", "2026-02-01 1:30\xE2\x80\xAFPM",
                                    "2026-02-01T00:15+01:00[Europe/Berlin]", "2026-02-13 1 PM",
                                    "2026-02-13 10 Uhr", "2026-02-13 14h", "2026-02-13 (Fri)"}) {
        for (const std::string& other : {zoned, std::string("2026-02-03"), std::string("13.02.2026")}) {
            const std::string summary = summarize("Date;Amount\n" + other + ";1\n" + zoned + ";2\n2026-03-05;4\n");
            EXPECT_NE(summary.find("Amount by Date: 2026-02 3 (42.9%), 2026-03 4 (57.1%)"), std::string::npos)
                << other << " " << zoned << "\n" << summary;
        }
    }

    for (const std::string bad : {"2026-02-29", "1900-02-29", "2100/02/29", "2026-04-31", "2026-13-01",
                                  "2026-00-10", "2026-07-00", "0000-02-10", "2026-31-01", "2026-02-30T24:00"}) {
        const auto result = summarize("Date;Amount\n2026-01-13;1\n" + bad + ";2\n2026-03-17;4\n");
        EXPECT_NE(result.find(bad + " 2 "), std::string::npos) << result;
        EXPECT_NE(result.find("2026-01 1 "), std::string::npos) << result;
        EXPECT_NE(result.find("2026-03 4 "), std::string::npos) << result;
    }
    for (const std::string valid : {"2000-02-29", "2024/02/29", "2028-02-29T24:00"}) {
        const auto result = summarize("Date;Amount\n" + valid + ";2\n2026-03-17;4\n");
        EXPECT_NE(result.find(valid.substr(0, 4) + "-02 2 "), std::string::npos) << result;
    }
    for (const std::string bad : {"2026-02-13T00:99[Europe/Berlin]", "13/02/2026T10:15+25:00[America/New_York]",
                                  "2026-02-30T10:15+01:00[Europe/Berlin]"}) {
        const auto result = summarize("Date;Amount\n01/02/2026;1\n" + bad + ";2\n2026-03-17;4\n");
        EXPECT_NE(result.find("2026-01 1 "), std::string::npos) << result;
        EXPECT_NE(result.find("2026-03 4 "), std::string::npos) << result;
        EXPECT_NE(result.find("unrecognized date 2 "), std::string::npos) << result;
        EXPECT_NE(result.find("Amount: total 7 over 3 rows"), std::string::npos) << result;
    }

    // A two-digit year may stand first or last, and part codes and versions look the same, so the whole column
    // stays as written. Python groups these, so they are not in the shared table.
    for (const auto& dates : std::vector<std::vector<std::string>>{
             {"26-01-15", "26-01-16", "26-02-03"}, {"26/01/15", "26/01/16", "26/02/03"},
             {"26.01.15", "26.01.16", "26.02.03"}, {"21-12-31", "22-12-31"},
             {"24-02-28", "25-02-28", "26-02-28"}, {"22-01-25", "23-01-25", "24-01-25", "25-01-25", "26-01-25"},
             {"13.02.26", "14.02.26", "01.03.26"}, {"13.02.26", "14.02.2026", "15.02.2026"},
             {"1/15/26", "1/16/26"}, {"99-02-01", "13.02.2026"}, {"14-02-20", "15-02-20", "16-02-20"},
             {"10-20-30", "10-25-30"}, {"10-02-15", "10-03-15"}, {"10.12.24", "12.12.24"}, {"1.2.10", "1.3.11"}}) {
        std::string text = "Date;Amount\n";
        for (size_t i = 0; i < dates.size(); ++i) text += dates[i] + ";" + std::to_string(i + 1) + "\n";
        const std::string summary = summarize(text);
        EXPECT_NE(summary.find("rows by Date: "), std::string::npos) << summary;
        for (size_t i = 0; i < dates.size(); ++i) {
            EXPECT_NE(summary.find(" " + dates[i] + " " + std::to_string(i + 1) + " ("), std::string::npos) << summary;
        }
    }

    const std::string totals = summarize("Posten;Betrag\nA;1.000,00\nB;2.000,00\nSumme;3.000,00\nGesamt;3.000,00\n");
    EXPECT_NE(totals.find("Betrag: total 3000 over 2 rows"), std::string::npos) << totals;

    // Addresses are not amounts.
    const std::string hosts = summarize("Host;Address\na;192.168.100.200\nb;192.168.100.201\n");
    EXPECT_EQ(hosts.find("Address: total"), std::string::npos) << hosts;
    // Check the same rules when the other cells make this an amount column.
    for (const std::string invalidCell : {"192.168.100.200", "1.000.000.255", "255.255.255.255", "10 20",
                                          "1  234", "12 34,55", "2 345 67", "10.00 20"}) {
        const std::string mixed = summarize("Item;Amount\nA;12,50\nB;" + invalidCell + "\nC;20\nD;10\nE;5\n");
        EXPECT_NE(mixed.find("Amount: total 47.50 over 4 rows"), std::string::npos) << invalidCell << mixed;
        EXPECT_NE(mixed.find("1 cells are not numbers"), std::string::npos) << invalidCell << mixed;
    }
    const auto repeated = summarize("Item;Amount\nA;1.234\nB;42\nC;15\nD;10\nE;--90,50\n");
    EXPECT_NE(repeated.find("Amount: total 68.23 over 4 rows"), std::string::npos) << repeated;
    const auto bare = summarize("Item;Amount\nA;1 234.\nB;10\n");
    EXPECT_NE(bare.find("Amount: total 1244 over 2 rows"), std::string::npos) << bare;
    const auto grouped = summarize("Item;Amount\nA;1 234,50\nB;1 234.50\nC;( 1 234 )\nD;1 234 567\n");
    EXPECT_NE(grouped.find("Amount: total 1235802.00 over 4 rows"), std::string::npos) << grouped;
    const auto large = summarize("Item;Amount\nA;123.256.100.200\nB;1.000.000.256\n");
    EXPECT_NE(large.find("Amount: total 124256100456 over 2 rows"), std::string::npos) << large;
    for (const std::string header : {"IP Address", "Address", "IP", "source_ipv4", "IPv4Address",
                                     "Host", "Subnet", "ClientIP", "serverIPv4", "remoteip"}) {
        const auto hosts = summarize("Item;" + header + ";Amount;Tip\na;192.168.100.000;1.200.000.000;3\n"
                                     "b;192.168.101.000;1.000.000.000;2\n");
        EXPECT_EQ(hosts.find(header + ": total"), std::string::npos) << hosts;
        EXPECT_NE(hosts.find("Amount: total 2200000000 over 2 rows"), std::string::npos) << hosts;
        EXPECT_NE(hosts.find("Tip: total 5 over 2 rows"), std::string::npos) << hosts;
    }
    // A line break inside a cell never groups thousands.
    const std::string split = summarize("Item;Amount\nA;12,50\nB;\"1\n234\"\nC;20\nD;10\nE;5\n");
    EXPECT_NE(split.find("Amount: total 47.50 over 4 rows"), std::string::npos) << split;
}

TEST_F(FileToolsTest, FileRead_ADecimalPointCsvIsTotalledAsBefore) {
    ToolInfo tool = FileIOTools::fileRead();
    const std::string path = writeFile(
        "us.csv", "Date,Item,Amount,Share\n2026-01-04,Desk,\"$1,204.50\",10%\n2026-01-06,Lamp,(80.50),12.5%\n"
                  "2026-02-09,Desk,\"45,000\",7.5%\n2026-02-10,Lamp,1 250,5%\n");
    const std::string summary = tool.callback({{"path", path}}).value("summary", "");
    EXPECT_EQ(summary.rfind("Computed from all 4 data rows:\n"
                            "Amount: total 47374.00 over 4 rows (average 11843.50, lowest -80.50, highest 45000.00)\n"
                            "Share: total 35.00 over 4 rows (average 8.75, lowest 5.00, highest 12.50)\n"
                            "rows by Date: 2026-01 2, 2026-02 2\n"
                            "Amount by Date: 2026-01 1124.00, 2026-02 46250.00\n",
                            0),
              0u)
        << summary;
}

TEST_F(FileToolsTest, FileRead_AvoidsCountingLocalizedTotalsTwice) {
    const auto read = FileIOTools::fileRead();
    for (const std::string label : {"Zwischensumme", "TOTAL GENERAL", "Summe :", "Total:", "Suma", "Totale"}) {
        const auto csv = writeFile("shops.csv", "Shop;Betrag\nA;10,50\nB;20,25\n" + label + ";30,75\n\n");
        const auto result = read.callback({{"path", csv}});
        EXPECT_NE(result.value("summary", "").find("Betrag: total 30.75 over 2 rows"), std::string::npos)
            << label << result;
        EXPECT_NE(result.value("note", "").find("line 4 is a totals row"), std::string::npos) << label << result;
    }

    for (const std::string label : {"Totale", "Summe", "Total"}) {
        const auto csv = writeFile("groups.csv", "Shop;Amount\nA;1.234\nB;2.345\n" + label + ";3.579,00\n");
        const auto result = read.callback({{"path", csv}});
        EXPECT_NE(result.value("summary", "").find("Amount: total 3579 over 2 rows"), std::string::npos)
            << label << result;
    }

    const auto rounded = writeFile(
        "rounded.csv", "Shop;Amount\nA;1000000000,10\nB;1000000000,20\nTotale;2000000000,30\n");
    const auto large = read.callback({{"path", rounded}});
    EXPECT_NE(large.value("summary", "").find("Amount: total 2000000000.30 over 2 rows"), std::string::npos)
        << large;

    const auto net = writeFile("net.csv",
                               "Shop;Amount\nA;0.10\nB;0.20\nZwischensumme;0.30\nC;-0.30\nTotale;0\n");
    const auto zero = read.callback({{"path", net}});
    EXPECT_NE(zero.value("summary", "").find("Amount: total 0.00 over 3 rows"), std::string::npos) << zero;
    for (const std::string body : {"A;600000000\nB;400000000\nSuma;1000000000.05\n",
                                   "A;50000000000\nB;50000000000\nSuma;100000000001\n"}) {
        const auto csv = writeFile("large.csv", "Shop;Amount\n" + body);
        const auto result = read.callback({{"path", csv}});
        EXPECT_NE(result.value("summary", "").find("over 3 rows"), std::string::npos) << body << result;
    }

    // A normal shop can share a name with a total. Check the position and all columns.
    for (const std::string last : {"Suma;17;30\n", "Totale;3;90\n", "Suma;3;30\nC;4;40\n", "Suma Cafe;3;30\n"}) {
        const auto csv = writeFile("other.csv", "Shop;Units;Amount\nA;1;10\nB;2;20\n" + last);
        const auto result = read.callback({{"path", csv}});
        EXPECT_EQ(result.value("note", "").find("is a totals row"), std::string::npos) << last << result;
    }
}

TEST_F(FileToolsTest, FileRead_ACsvsRowsThatAreNotDataAreNamed) {
    ToolInfo tool = FileIOTools::fileRead();
    const std::string messy = writeFile(
        "sales_messy.csv",
        "Date,Region,Rep,Amount\n2026-01-04,North,Priya,\"$1,204.50\"\n2026-01-06,south,Marco,880.00\n"
        "2026-01-09,North ,Priya,\"$2,310.00\"\n\nDate,Region,Rep,Amount\n2026-01-22,NORTH,Lena,\"$1,480.00\"\n"
        "TOTAL,,,\"$5,874.50\"\n");
    const std::string note = tool.callback({{"path", messy}}).value("note", "");
    EXPECT_NE(note.find("line 6 repeats the header"), std::string::npos) << note;
    EXPECT_NE(note.find("line 8 is a totals row"), std::string::npos) << note;
    EXPECT_NE(note.find("1 blank line"), std::string::npos) << note;
    EXPECT_NE(note.find("column region spells one value several ways"), std::string::npos) << note;

    const std::string headerOnly = writeFile("orders_2026-09.csv", "order_id,customer,amount,placed_at\n");
    EXPECT_NE(tool.callback({{"path", headerOnly}}).value("note", "").find("no data rows"), std::string::npos);
    const std::string ledger = writeFile("ledger.csv", "datum;posten;betrag\n2026-01-01;Miete;1200,00\n");
    EXPECT_NE(tool.callback({{"path", ledger}}).value("note", "").find("semicolons"), std::string::npos);

    // A tidy file gets no such note.
    const std::string tidy = writeFile("tidy.csv", "region,amount\nNorth,1200\nSouth,340\nNorth,2150\n");
    EXPECT_EQ(tool.callback({{"path", tidy}}).value("note", "").find("Before totalling"), std::string::npos);
}

TEST_F(FileToolsTest, FileRead_ACsvWithOldMacLineEndsHasItsRows) {
    ToolInfo tool = FileIOTools::fileRead();
    writeFile("notes.txt", "unrelated\n");
    const json cr = tool.callback({{"path", writeFile("inventory.csv", "sku,count,bin\rTX-9,412,desk 17C\rTX-10,58,shelf 4B\r")}});
    EXPECT_EQ(cr.value("note", "").find("no data rows"), std::string::npos) << cr.dump();
    EXPECT_NE(cr.value("summary", "").find("all 2 data rows"), std::string::npos) << cr.dump();

    const json mixed = tool.callback(
        {{"path", writeFile("mixed.csv", "sku,count\r\nTX-9,412\rTX-10,58\nTX-11,7\r\nsku,count\r")}});
    EXPECT_EQ(mixed.value("note", "").find("no data rows"), std::string::npos) << mixed.dump();
    EXPECT_NE(mixed.value("summary", "").find("all 3 data rows"), std::string::npos) << mixed.dump();
    EXPECT_NE(mixed.value("note", "").find("line 5 repeats the header"), std::string::npos) << mixed.dump();

    // A line end inside a quoted cell stays in that cell, and later rows keep their line numbers.
    const json quoted = tool.callback({{"path", writeFile("quoted.csv",
        "sku,count,bin\r\"TX-9\rspare\",412,desk\rTX-10,58,shelf\rsku,count,bin\r")}});
    EXPECT_NE(quoted.value("summary", "").find("all 2 data rows"), std::string::npos) << quoted.dump();
    EXPECT_NE(quoted.value("note", "").find("line 5 repeats the header"), std::string::npos) << quoted.dump();

    const json headerOnly = tool.callback({{"path", writeFile("empty_cr.csv", "sku,count,bin\r")}});
    EXPECT_NE(headerOnly.value("note", "").find("no data rows"), std::string::npos) << headerOnly.dump();
}

TEST_F(FileToolsTest, FileRead_ALoneCrEndsALine) {
    ToolInfo tool = FileIOTools::fileRead();
    const std::string cr = writeFile("old_mac.txt", "alpha\rbeta\rgamma\r");
    const json whole = tool.callback({{"path", cr}});
    EXPECT_EQ(whole.value("lines", 0), 3) << whole.dump();
    EXPECT_EQ(whole.value("content", ""), "alpha\rbeta\rgamma\r") << "a full read keeps the file's bytes";
    EXPECT_EQ(tool.callback({{"path", cr}, {"start_line", 2}, {"end_line", 2}}).value("content", ""), "beta");
    EXPECT_EQ(tool.callback({{"path", cr}, {"start_line", 2}, {"end_line", 3}}).value("content", ""), "beta\ngamma");
    EXPECT_EQ(tool.callback({{"path", writeFile("no_end.txt", "alpha\rbeta")}}).value("lines", 0), 2);

    const std::string mixed = writeFile("mixed_ends.txt", "one\r\ntwo\rthree\nfour");
    EXPECT_EQ(tool.callback({{"path", mixed}}).value("lines", 0), 4);
    EXPECT_EQ(tool.callback({{"path", mixed}, {"start_line", 2}, {"end_line", 3}}).value("content", ""), "two\nthree");

    // The note's line numbers are ones start_line can read back.
    const std::string table = writeFile("repeat.csv", "sku,count\r\nTX-9,412\rTX-10,58\nTX-11,7\r\nsku,count\r");
    EXPECT_NE(tool.callback({{"path", table}}).value("note", "").find("line 5 repeats the header"), std::string::npos);
    EXPECT_EQ(tool.callback({{"path", table}, {"start_line", 5}, {"end_line", 5}}).value("content", ""), "sku,count");

    std::string rows = "sku,count";
    for (int i = 0; i < 25; ++i) rows += "\rTX-" + std::to_string(i) + "," + std::to_string(i * 3);
    const json big = tool.callback({{"path", writeFile("big_cr.csv", rows + "\r")}});
    EXPECT_EQ(big.value("lines", 0), 26) << big.dump();
    EXPECT_NE(big.value("note", "").find("read the file by its path in a script"), std::string::npos) << big.dump();
}

TEST_F(FileToolsTest, FileRead_WithLineRange) {
    std::string path = writeFile("lines.txt", "AAA\nBBB\nCCC\nDDD\nEEE\n");

    ToolInfo tool = FileIOTools::fileRead();
    json result = tool.callback({{"path", path}, {"start_line", 2}, {"end_line", 4}});

    EXPECT_FALSE(result.contains("error"));
    EXPECT_EQ(result["lines"], 5);

    std::string content = result["content"].get<std::string>();
    EXPECT_TRUE(content.find("BBB") != std::string::npos);
    EXPECT_TRUE(content.find("CCC") != std::string::npos);
    EXPECT_TRUE(content.find("DDD") != std::string::npos);
    EXPECT_TRUE(content.find("AAA") == std::string::npos);
    EXPECT_TRUE(content.find("EEE") == std::string::npos);
}

TEST_F(FileToolsTest, FileRead_AMissingFileSaysWhatItsFolderHolds) {
    ToolInfo tool = FileIOTools::fileRead();
    fs::create_directories(tempDir_ / "contracts");
    for (int i = 0; i < 12; ++i) {
        std::ofstream(tempDir_ / "contracts" / ("vendor" + std::string(1, static_cast<char>('a' + i)) + ".md")) << "Fee";
    }
    std::ofstream(tempDir_ / "contracts" / "index.txt") << "list";
    std::ofstream(tempDir_ / "contracts" / ".draft.md") << "hidden";

    const std::string error = tool.callback({{"path", (tempDir_ / "contracts" / "sellers.md").string()}}).value("error", "");
    EXPECT_EQ(error.rfind("Cannot open file: ", 0), 0u) << error;
    EXPECT_NE(error.find("Its folder holds 12 .md files: vendora.md, vendorb.md"), std::string::npos) << error;
    EXPECT_NE(error.find("vendorj.md, and 2 more."), std::string::npos) << "ten listed, sorted" << error;
    EXPECT_EQ(error.find(".draft.md"), std::string::npos) << error;
    EXPECT_NE(error.find("file_search"), std::string::npos) << error;

    const std::string csv = tool.callback({{"path", (tempDir_ / "contracts" / "sellers.csv").string()}}).value("error", "");
    EXPECT_NE(csv.find("Its folder holds 13 files, none of them .csv."), std::string::npos) << csv;
    const std::string noFolder =
        tool.callback({{"path", (tempDir_ / "nowhere" / "sellers.md").string()}}).value("error", "");
    EXPECT_NE(noFolder.find("neither does its folder"), std::string::npos) << noFolder;
}

TEST_F(FileToolsTest, FileRead_MissingFile) {
    ToolInfo tool = FileIOTools::fileRead();
    json result = tool.callback({{"path", (tempDir_ / "nonexistent.txt").string()}});

    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].get<std::string>().find("Cannot open") != std::string::npos);
}

TEST_F(FileToolsTest, FileRead_EmptyPath) {
    ToolInfo tool = FileIOTools::fileRead();
    json result = tool.callback({{"path", ""}});

    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].get<std::string>().find("required") != std::string::npos);
}

// ---------------------------------------------------------------------------
// file_write tests
// ---------------------------------------------------------------------------

TEST_F(FileToolsTest, PythonEditsReportUnboundModulesWithoutRunningTheFile) {
    const std::string path = (tempDir_ / "settings.py").string();
    const auto write = FileIOTools::fileWrite().callback;
    const auto edit = FileIOTools::fileEdit().callback;
    const auto initial = write({{"path", path}, {"content", "import sys\nvalue = sys.argv[1]\n"}});
    ASSERT_TRUE(initial.value("success", false));
    EXPECT_FALSE(initial.contains("check_imports"));
    const auto changed = edit({{"path", path}, {"old_string", "sys.argv[1]"}, {"new_string", "os.getenv('COLOR')"}});
    ASSERT_TRUE(changed.value("success", false));
    EXPECT_EQ(changed.value("check_imports", ""), "os");
    EXPECT_NE(changed.value("note", "").find("NameError"), std::string::npos);
    EXPECT_EQ(readFile(path), "import sys\nvalue = os.getenv('COLOR')\n");
    const auto fixed = edit({{"path", path}, {"old_string", "import sys"}, {"new_string", "import os"}});
    EXPECT_TRUE(fixed.value("success", false));
    EXPECT_FALSE(fixed.contains("check_imports"));
    EXPECT_EQ(write({{"path", path}, {"content", "print(json.dumps({}))"}}).value("check_imports", ""), "json");
}

TEST_F(FileToolsTest, PythonImportHintSkipsCommentsStringsOtherFilesAndBindings) {
    const auto write = FileIOTools::fileWrite().callback;
    const std::string code = "import urllib.request\nimport pathlib as os\n# sys.exit()\n"
                             "msg = '''use json.dumps()'''\nvalue = os.Path('.')\n"
                             "def parse(re): return re.match('x')\nprint(ctx.time.now())\n";
    const auto written = write({{"path", (tempDir_ / "demo.py").string()}, {"content", code}});
    ASSERT_TRUE(written.value("success", false));
    EXPECT_FALSE(written.contains("check_imports")) << written.dump();
    EXPECT_FALSE(write({{"path", (tempDir_ / "notes.md").string()}, {"content", "Try os.name"}})
                     .contains("check_imports"));
}

TEST_F(FileToolsTest, FileWrite_BasicWrite) {
    std::string path = (tempDir_ / "output.txt").string();

    ToolInfo tool = FileIOTools::fileWrite();
    ASSERT_TRUE(tool.callback);

    json result = tool.callback({{"path", path}, {"content", "Hello, world!"}});
    EXPECT_FALSE(result.contains("error"));
    EXPECT_EQ(result["success"], true);
    EXPECT_EQ(result["path"], path);
    EXPECT_EQ(result["bytes_written"], 13);

    // Verify on disk
    EXPECT_EQ(readFile(path), "Hello, world!");
}

TEST_F(FileToolsTest, FileWrite_AppendWritesALongFileInParts) {
    std::string path = (tempDir_ / "sub" / "parts.py").string();
    ToolInfo tool = FileIOTools::fileWrite();

    json first = tool.callback({{"path", path}, {"content", "a = 1\n"}, {"append", true}});
    ASSERT_FALSE(first.contains("error")) << first.dump();
    EXPECT_EQ(first["file_bytes"], 6) << "append creates a missing file";
    json second = tool.callback({{"path", path}, {"content", "b = 2\n"}, {"append", true}});
    ASSERT_FALSE(second.contains("error")) << second.dump();
    EXPECT_EQ(second["bytes_written"], 6);
    EXPECT_EQ(second["file_bytes"], 12);
    EXPECT_EQ(readFile(path), "a = 1\nb = 2\n");

    json replaced = tool.callback({{"path", path}, {"content", "c = 3\n"}});
    ASSERT_FALSE(replaced.contains("error")) << replaced.dump();
    EXPECT_EQ(readFile(path), "c = 3\n") << "without append the file is replaced";
    EXPECT_FALSE(replaced.contains("file_bytes"));

    // A change made by someone else since is refused, as an overwrite is.
    { std::ofstream(path, std::ios::binary) << "changed elsewhere\n"; }
    json stale = tool.callback({{"path", path}, {"content", "d = 4\n"}, {"append", true}});
    EXPECT_TRUE(stale.contains("error")) << stale.dump();
    EXPECT_EQ(readFile(path), "changed elsewhere\n");
}

namespace {
std::string readBytes(const std::string& path) {
    std::ifstream f(fs::u8path(path), std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(f), {});
}
}  // namespace

TEST_F(FileToolsTest, FileWrite_NewLineStartsTheAppendOnANewLine) {
    ToolInfo tool = FileIOTools::fileWrite();
    const auto appendLine = [&](const std::string& path, const std::string& content) {
        return tool.callback({{"path", path}, {"content", content}, {"append", true}, {"new_line", true}});
    };

    const std::string bare = writeFile("bare.txt", "alpha");
    json added = appendLine(bare, "gamma");
    ASSERT_FALSE(added.contains("error")) << added.dump();
    EXPECT_EQ(readBytes(bare), "alpha\ngamma");
    EXPECT_EQ(added["line_break_added"], true);
    EXPECT_EQ(added["bytes_written"], 6);

    const std::string ended = writeFile("ended.txt", "alpha\n");
    json plain = appendLine(ended, "gamma\n");
    ASSERT_FALSE(plain.contains("error")) << plain.dump();
    EXPECT_EQ(readBytes(ended), "alpha\ngamma\n") << "a file that ends in a line break gets no blank line";
    EXPECT_FALSE(plain.contains("line_break_added"));

    const std::string empty = writeFile("empty.txt", "");
    ASSERT_FALSE(appendLine(empty, "gamma").contains("error"));
    EXPECT_EQ(readBytes(empty), "gamma") << "an empty file gets no leading line break";

    const std::string crlf = writeFile("crlf.txt", "one\r\ntwo");
    ASSERT_FALSE(appendLine(crlf, "three").contains("error"));
    EXPECT_EQ(readBytes(crlf), "one\r\ntwo\r\nthree") << "the break follows the file's own style";

    const std::string led = writeFile("led.txt", "alpha");
    ASSERT_FALSE(appendLine(led, "\ngamma").contains("error"));
    EXPECT_EQ(readBytes(led), "alpha\ngamma") << "content that starts with a break gets no second one";

    const std::string joined = writeFile("joined.txt", "alpha");
    json exact = tool.callback({{"path", joined}, {"content", "gamma"}, {"append", true}});
    ASSERT_FALSE(exact.contains("error")) << exact.dump();
    EXPECT_EQ(readBytes(joined), "alphagamma") << "without new_line an append is byte for byte";
    EXPECT_FALSE(exact.contains("line_break_added"));
}

TEST_F(FileToolsTest, FileWrite_AppendedPartsOfALongFileJoinByteForByte) {
    ToolInfo tool = FileIOTools::fileWrite();
    const auto writeInParts = [&](const std::string& name, const std::string& wanted, const std::vector<size_t>& cuts) {
        const std::string path = (tempDir_ / name).string();
        for (size_t i = 0; i + 1 < cuts.size(); ++i) {
            const std::string part = wanted.substr(cuts[i], cuts[i + 1] - cuts[i]);
            json r = tool.callback({{"path", path}, {"content", part}, {"append", i > 0}});
            ASSERT_FALSE(r.contains("error")) << r.dump();
            EXPECT_FALSE(r.contains("line_break_added")) << name << " part " << i;
        }
        EXPECT_EQ(readBytes(path), wanted) << name;
    };

    // No line break anywhere (minified JSON, base64), split mid-token into four parts.
    std::string minified = "{\"rows\":[";
    for (int i = 0; i < 500; ++i) minified += "{\"id\":" + std::to_string(i) + ",\"v\":\"abc\"},";
    minified += "{}]}";
    writeInParts("min.json", minified, {0, 3001, 7777, 9876, minified.size()});

    // Lines split mid-line, ending in a part that is a single line with no break.
    std::string code;
    for (int i = 0; i < 400; ++i) code += "def f" + std::to_string(i) + "(x):\n    return x * " + std::to_string(i) + "\n";
    code += "print(f1(2))";
    writeInParts("long.py", code, {0, 1000, 1500, 4321, code.size() - 6, code.size()});
}

TEST_F(FileToolsTest, FileWrite_TheAppendCardShowsWhereTheTextLands) {
    const std::string bare = writeFile("card.txt", "first\nalpha");
    EXPECT_EQ(approvalSummary("file_write",
                              {{"path", bare}, {"content", "gamma"}, {"append", true}, {"new_line", true}}),
              bare + "\n\nThe file ends with:\n    alpha\n\nWhat will be added on a new line:\n    gamma");
    EXPECT_EQ(approvalSummary("file_write", {{"path", bare}, {"content", "gamma"}, {"append", true}}),
              bare + "\n\nThe file ends with:\n    alpha\n\nWhat will be added to the end of that line:\n    gamma")
        << "without new_line the join is shown before it is approved";

    const std::string crlf = writeFile("card_crlf.txt", "first\r\nalpha\r\n");
    EXPECT_EQ(approvalSummary("file_write", {{"path", crlf}, {"content", "gamma"}, {"append", true}}),
              crlf + "\n\nThe file ends with:\n    alpha\n\nWhat will be added on a new line:\n    gamma");

    const std::string missing = (tempDir_ / "missing.txt").string();
    EXPECT_EQ(approvalSummary("file_write", {{"path", missing}, {"content", "gamma"}, {"append", true}}),
              missing + "\n\nWhat will be added to the end:\n    gamma");
}

TEST_F(FileToolsTest, FileWrite_CreatesParentDirs) {
    std::string path = (tempDir_ / "sub" / "dir" / "nested.txt").string();

    ToolInfo tool = FileIOTools::fileWrite();
    json result = tool.callback({{"path", path}, {"content", "nested content"}});

    EXPECT_FALSE(result.contains("error"));
    EXPECT_EQ(result["success"], true);
    EXPECT_TRUE(fs::exists(path));
    EXPECT_EQ(readFile(path), "nested content");
}

TEST_F(FileToolsTest, FileWriteAndEdit_RelativePathReturnsAbsolutePath) {
    struct CwdGuard {
        fs::path prev = fs::current_path();
        explicit CwdGuard(const fs::path& dir) { fs::current_path(dir); }
        ~CwdGuard() {
            std::error_code ec;
            fs::current_path(prev, ec);
        }
    } cwd(tempDir_);

    json written = FileIOTools::fileWrite().callback({{"path", "rel_notes.md"}, {"content", "hello world\n"}});
    ASSERT_FALSE(written.contains("error")) << written.dump();
    ASSERT_EQ(written["success"], true);
    const fs::path writtenPath = fs::u8path(written["path"].get<std::string>());
    EXPECT_TRUE(writtenPath.is_absolute()) << written.dump();
    EXPECT_EQ(fs::weakly_canonical(writtenPath), fs::weakly_canonical(tempDir_ / "rel_notes.md"));

    json edited = FileIOTools::fileEdit().callback(
        {{"path", "rel_notes.md"}, {"old_string", "world"}, {"new_string", "gaia"}});
    ASSERT_FALSE(edited.contains("error")) << edited.dump();
    ASSERT_EQ(edited["success"], true);
    const fs::path editedPath = fs::u8path(edited["path"].get<std::string>());
    EXPECT_TRUE(editedPath.is_absolute()) << edited.dump();
    EXPECT_EQ(fs::weakly_canonical(editedPath), fs::weakly_canonical(tempDir_ / "rel_notes.md"));
    EXPECT_EQ(readFile((tempDir_ / "rel_notes.md").string()), "hello gaia\n");
}

TEST_F(FileToolsTest, FileWrite_RefusesARelativePathThatRepeatsTheWorkingFolder) {
    const fs::path work = tempDir_ / "todo-3" / "work";
    fs::create_directories(work);
    struct CwdGuard {
        fs::path prev = fs::current_path();
        explicit CwdGuard(const fs::path& dir) { fs::current_path(dir); }
        ~CwdGuard() {
            std::error_code ec;
            fs::current_path(prev, ec);
        }
    } cwd(work);

    for (const std::string path : {"todo-3/work/summary.md", "work/summary.md"}) {
        json result = FileIOTools::fileWrite().callback({{"path", path}, {"content", "notes\n"}});
        ASSERT_TRUE(result.contains("error")) << path << ": " << result.dump();
        const std::string error = result["error"].get<std::string>();
        EXPECT_NE(error.find("Nothing was written"), std::string::npos) << error;
        EXPECT_NE(error.find((fs::current_path() / "summary.md").u8string()), std::string::npos) << error;
        EXPECT_FALSE(fs::exists(work / "todo-3")) << path;
        EXPECT_FALSE(fs::exists(work / "work")) << path;
        EXPECT_NE(error.find("absolute path"), std::string::npos) << "a wanted subfolder stays reachable: " << error;
    }

    // A same-named subfolder the model does want (mysite/mysite/) is written by its absolute path.
    json nested =
        FileIOTools::fileWrite().callback({{"path", (work / "work" / "settings.py").u8string()}, {"content", "x"}});
    ASSERT_FALSE(nested.contains("error")) << nested.dump();
    EXPECT_TRUE(fs::exists(work / "work" / "settings.py"));
    fs::remove_all(work / "work");

    json plain = FileIOTools::fileWrite().callback({{"path", "summary.md"}, {"content", "notes\n"}});
    ASSERT_FALSE(plain.contains("error")) << plain.dump();
    EXPECT_TRUE(fs::exists(work / "summary.md"));

    json other = FileIOTools::fileWrite().callback({{"path", "drafts/work/a.md"}, {"content", "x"}});
    ASSERT_FALSE(other.contains("error")) << other.dump();

    fs::create_directories(work / "work");
    json existing = FileIOTools::fileWrite().callback({{"path", "work/b.md"}, {"content", "x"}});
    ASSERT_FALSE(existing.contains("error")) << existing.dump();
    EXPECT_TRUE(fs::exists(work / "work" / "b.md"));
}

TEST_F(FileToolsTest, FileWrite_EmptyPath) {
    ToolInfo tool = FileIOTools::fileWrite();
    json result = tool.callback({{"path", ""}, {"content", "data"}});

    EXPECT_TRUE(result.contains("error"));
}

TEST_F(FileToolsTest, FileWrite_MissingContent) {
    std::string path = (tempDir_ / "no_content.txt").string();

    ToolInfo tool = FileIOTools::fileWrite();
    json result = tool.callback({{"path", path}});

    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].get<std::string>().find("content") != std::string::npos);
}

// The Python agent's folder grant: the folder the file sits in, shared by writes and edits.
TEST_F(FileToolsTest, FileWriteAndEdit_AlwaysCoversTheFilesFolderOnlyWhereThatIsSafe) {
    const auto key = [](const ToolInfo& tool, const fs::path& p) { return grantKeyOf(tool, {{"path", p.string()}}); };
    const ToolInfo write = FileIOTools::fileWrite(), edit = FileIOTools::fileEdit();
    const fs::path notes = fs::path(writeFile("notes/a.txt", "a"));
    const std::string folderKey = "file_change:" + (tempDir_ / "notes").lexically_normal().generic_string() + "/*";
    EXPECT_EQ(key(write, notes), folderKey);
    EXPECT_EQ(key(edit, notes), folderKey) << "an edit shares the write's grant";
    EXPECT_EQ(key(write, tempDir_ / "notes" / "new.txt"), folderKey) << "a file not written yet";
    EXPECT_NE(key(write, tempDir_ / "notes" / "sub" / "b.txt"), folderKey) << "a subfolder is another grant";

    EXPECT_EQ(key(write, tempDir_ / ".config" / "a.txt"), "") << "a hidden folder";
    EXPECT_EQ(key(write, tempDir_ / ".env"), "") << "a hidden file";
    EXPECT_EQ(key(write, tempDir_ / "repo" / ".git" / "hooks" / "pre-commit"), "");
    EXPECT_EQ(key(write, tempDir_.root_path() / "a.txt"), "") << "a drive root";
    EXPECT_EQ(key(write, fs::path()), "");
#ifndef _WIN32
    if (const char* home = std::getenv("HOME")) EXPECT_EQ(key(write, fs::path(home) / "a.txt"), "") << "the home folder";

    // A link that leads out of the folder.
    const fs::path outside = fs::path(writeFile("elsewhere/real.txt", "r"));
    fs::create_directories(tempDir_ / "inside");
    fs::create_symlink(outside, tempDir_ / "inside" / "link.txt");
    EXPECT_EQ(key(write, tempDir_ / "inside" / "link.txt"), "");

    // Another name for the same file.
    const fs::path original = fs::path(writeFile("linked/a.txt", "a"));
    fs::create_hard_link(original, tempDir_ / "linked" / "b.txt");
    EXPECT_EQ(key(write, original), "");

    // A folder on PATH runs what is written there.
    const fs::path bin = tempDir_ / "bin";
    fs::create_directories(bin);
    const char* oldPath = std::getenv("PATH");
    const std::string saved = oldPath ? oldPath : "";
    setenv("PATH", (bin.string() + ":" + saved).c_str(), 1);
    EXPECT_EQ(key(write, bin / "tool"), "");
    setenv("PATH", saved.c_str(), 1);
    EXPECT_EQ(key(write, bin / "tool"), "file_change:" + bin.lexically_normal().generic_string() + "/*");
#else
    // A script cmd.exe runs in place of a program on PATH, and any program file.
    const fs::path bin = tempDir_ / "bin";
    writeFile("bin/gaiatool.exe", "");
    writeFile("work/notes.txt", "n");
    const std::string savedPath = getEnvVar("PATH"), savedExt = getEnvVar("PATHEXT");
    _putenv_s("PATH", (bin.string() + ";" + savedPath).c_str());
    _putenv_s("PATHEXT", ".COM;.EXE;.BAT;.CMD;.VBS");
    EXPECT_EQ(key(write, tempDir_ / "work" / "gaiatool.vbs"), "");
    EXPECT_EQ(key(edit, tempDir_ / "work" / "gaiatool.vbs"), "");
    EXPECT_EQ(key(write, tempDir_ / "work" / "setup.exe"), "");
    EXPECT_EQ(key(write, tempDir_ / "work" / "notes.txt"),
              "file_change:" + (tempDir_ / "work").lexically_normal().generic_string() + "/*");
    _putenv_s("PATH", savedPath.c_str());
    _putenv_s("PATHEXT", savedExt.c_str());
#endif
}

// One answer may cover a folder outside the chat's only where the folder is neither broad nor private.
TEST_F(FileToolsTest, OnlyANarrowFolderIsOfferedAndRiskyFilesNeverShareACard) {
    const fs::path home = fs::canonical(tempDir_) / "home";
    for (const char* name : {"Documents/tabs", "Desktop", "Downloads", ".ssh"}) fs::create_directories(home / name);
    testsupport::EnvGuard homeVar("HOME"), profile("USERPROFILE");
    homeVar.set(home.string());
    profile.set(home.string());
    const auto offered = [](const fs::path& p) { return FileIOTools::offerableFolder(p.string()); };
    EXPECT_EQ(offered(home / "Documents" / "tabs" / "a.md"), (home / "Documents" / "tabs").generic_u8string() + "/*");
    for (const char* file : {"a.md", "Documents/a.md", "Desktop/a.md", "Downloads/a.md", ".ssh/config"}) {
        EXPECT_EQ(offered(home / file), "") << file;
    }
    EXPECT_EQ(offered(home.root_path() / "a.md"), "") << "a drive root";
    EXPECT_EQ(offered(home / "Documents" / "tabs" / ".." / "a.md"), "") << "`..` climbs back to Documents";

    const auto shares = [&](const char* name) {
        return FileIOTools::sharesCard((home / "Documents" / "tabs" / name).string());
    };
    EXPECT_TRUE(shares("a.md"));
    EXPECT_FALSE(shares(".env"));
    EXPECT_FALSE(shares("id_rsa"));
    EXPECT_FALSE(shares(".git/config"));
#ifdef _WIN32
    EXPECT_FALSE(shares("setup.exe"));
#endif
}

// Chats save in ~/.gaia/documents by default, so its hidden parent must not split every save into its own card.
TEST_F(FileToolsTest, FilesInGaiasDocumentsFolderShareACard) {
    const fs::path home = fs::canonical(tempDir_) / "home";
    const fs::path moved = fs::canonical(tempDir_) / ".moved-gaia";
    for (const fs::path& gaia : {home / ".gaia", moved}) {
        for (const char* name : {"documents/icons", "documents/.git", "chat", "skills"}) fs::create_directories(gaia / name);
    }
    testsupport::EnvGuard homeVar("HOME"), profile("USERPROFILE"), gaiaHome("GAIA_HOME"), configDir("GAIA_CONFIG_DIR");
    homeVar.set(home.string());
    profile.set(home.string());
    gaiaHome.set(moved.string());
    configDir.clear();
    for (const fs::path& gaia : {home / ".gaia", moved}) {
        const auto shares = [&](const char* name) { return FileIOTools::sharesCard((gaia / name).string()); };
        EXPECT_TRUE(shares("documents/a.svg")) << gaia;
        EXPECT_TRUE(shares("documents/icons/a.svg")) << gaia;
        EXPECT_EQ(FileIOTools::offerableFolder((gaia / "documents/icons/a.svg").string()),
                  (gaia / "documents/icons").generic_u8string() + "/*");
        for (const char* name : {"documents/.env", "documents/.hidden/a.md", "documents/.git/config", "chat/a.md",
                                 "documents/../config.json", "skills/a.md", "documentsx/a.md"}) {
            EXPECT_FALSE(shares(name)) << gaia << " " << name;
        }
    }
    EXPECT_FALSE(FileIOTools::sharesCard((home / ".other" / "documents" / "a.md").string()));
}

// The shell check and the file tools read one PATH: an entry means the same folder to both.
TEST_F(FileToolsTest, AFolderOnPathIsFoundHoweverPathSpellsIt) {
    const fs::path bin = fs::path(writeFile("bin/notes.txt", "n")).parent_path();
    const fs::path work = fs::path(writeFile("work/notes.txt", "n")).parent_path();
    testsupport::EnvGuard path("PATH");
#ifdef _WIN32
    path.set(";;\"" + bin.string() + "\";");
    EXPECT_EQ(searchPathFolders(getEnvVar("PATH")), std::vector<std::string>{bin.string()});
    EXPECT_TRUE(shadowsAProgram(work / "tool.bat", "\"" + fs::path(writeFile("bin/tool.exe", "")).parent_path().string() + "\"",
                                ".EXE;.BAT"));
#else
    path.set(bin.string() + "::/usr/bin");
    EXPECT_EQ(searchPathFolders(getEnvVar("PATH")), (std::vector<std::string>{bin.string(), "", "/usr/bin"}));
    const fs::path before = fs::current_path();
    fs::current_path(work);
    const bool here = landsWhereCodeRuns(work / "tool");
    fs::current_path(before);
    EXPECT_TRUE(here) << "an empty entry is the working folder";
#endif
    EXPECT_TRUE(landsWhereCodeRuns(bin / "new.txt"));
    EXPECT_FALSE(landsWhereCodeRuns(work / "sub" / "new.txt"));
}

TEST_F(FileToolsTest, AnAlwaysForAFolderLeavesOutItsMcpServerList) {
    const fs::path work = fs::path(writeFile("work/notes.txt", "n")).parent_path();
    for (const char* name : {"mcp_servers.json", "MCP_SERVERS.json"}) {
        EXPECT_TRUE(landsWhereCodeRuns(work / name)) << name;
        EXPECT_EQ(FileIOTools::changeScope((work / name).string()), "") << name;
        EXPECT_FALSE(FileIOTools::sharesCard((work / name).string())) << name;
    }
    EXPECT_FALSE(landsWhereCodeRuns(work / "settings.json"));
    EXPECT_NE(FileIOTools::changeScope((work / "settings.json").string()), "");
}

// The check that rule runs on Windows, testable anywhere: every PATHEXT extension counts.
TEST_F(FileToolsTest, AScriptNamedAfterAProgramOnPathShadowsIt) {
    const fs::path bin = fs::path(writeFile("bin/gaiatool.exe", "")).parent_path();
    const std::string pathext = ".COM;.EXE;.BAT;.CMD;.VBS;.JS;.WSF;.PS1";
    const fs::path work = tempDir_ / "work";
    for (const char* name : {"gaiatool.bat", "gaiatool.cmd", "gaiatool.vbs", "gaiatool.JS", "gaiatool.wsf", "gaiatool.ps1"}) {
        EXPECT_TRUE(shadowsAProgram(work / name, bin.string(), pathext)) << name;
    }
    EXPECT_FALSE(shadowsAProgram(work / "gaiatool.txt", bin.string(), pathext)) << "not a program extension";
    EXPECT_FALSE(shadowsAProgram(work / "other.vbs", bin.string(), pathext)) << "no program of that name";
    EXPECT_FALSE(shadowsAProgram(work / "gaiatool.vbs", bin.string(), ".COM;.EXE;.BAT;.CMD")) << "PATHEXT leaves it out";
}

// ---------------------------------------------------------------------------
// file_edit tests
// ---------------------------------------------------------------------------

TEST_F(FileToolsTest, FileEdit_BasicReplacement) {
    std::string path = writeFile("edit_me.txt", "foo bar baz");

    ToolInfo tool = FileIOTools::fileEdit();
    ASSERT_TRUE(tool.callback);

    json result = tool.callback({{"path", path}, {"old_string", "foo"}, {"new_string", "qux"}});
    EXPECT_FALSE(result.contains("error"));
    EXPECT_EQ(result["success"], true);
    EXPECT_EQ(result["replacements"], 1);
    EXPECT_EQ(result["path"], path);

    EXPECT_EQ(readFile(path), "qux bar baz");
}

TEST_F(FileToolsTest, FileEdit_AmbiguousOldStringIsRejected) {
    // Two matches: neither "edit the first" nor "edit both" is what the caller
    // asked for, and both report success. Refuse instead (#3377).
    std::string path = writeFile("ambiguous.txt", "foo bar baz foo");

    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "foo"}, {"new_string", "qux"}});

    ASSERT_TRUE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["ambiguous"], true);
    EXPECT_EQ(result["replacements"], 0);
    EXPECT_NE(result["error"].get<std::string>().find("2 locations"), std::string::npos);

    // Untouched — an ambiguous edit must not be a partial edit.
    EXPECT_EQ(readFile(path), "foo bar baz foo");
}

TEST_F(FileToolsTest, FileEdit_AmbiguityNamesEveryMatchingLine) {
    std::string path = writeFile("ambiguous_lines.txt", "alpha\nvalue\nbeta\nvalue\ngamma\n");

    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "value"}, {"new_string", "other"}});

    ASSERT_TRUE(result.contains("match_lines")) << result.dump();
    EXPECT_EQ(result["match_lines"], (json::array({2, 4})));
}

TEST_F(FileToolsTest, FileEdit_UniqueMatchStillWorksWithContext) {
    // The documented recovery from an ambiguity error: add surrounding lines.
    std::string path = writeFile("recover.txt", "alpha\nvalue\nbeta\nvalue\ngamma\n");

    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "alpha\nvalue"}, {"new_string", "alpha\nother"}});

    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["replacements"], 1);
    EXPECT_EQ(readFile(path), "alpha\nother\nbeta\nvalue\ngamma\n");
}

TEST_F(FileToolsTest, FileEdit_StaleRejectionIsNotADeadEnd) {
    // Rejecting forever is as broken as clobbering: the rejection hands the
    // current content back, so it counts as a read and the retry goes through.
    std::string path = writeFile("relock.txt", "alpha\nbeta\n");
    FileStateTracker::instance().recordRead(path, "something older");

    json rejected = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "alpha"}, {"new_string", "gamma"}});
    ASSERT_TRUE(rejected.contains("error")) << rejected.dump();
    EXPECT_EQ(rejected["stale"], true);
    EXPECT_TRUE(rejected.contains("current_content"));

    json retry = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "alpha"}, {"new_string", "gamma"}});
    ASSERT_FALSE(retry.contains("error")) << retry.dump();
    EXPECT_EQ(readFile(path), "gamma\nbeta\n");
}

TEST_F(FileToolsTest, FileEdit_RejectionCarriesCurrentContent) {
    // A rejected edit must hand back the text, or the retry costs a re-read.
    std::string path = writeFile("carry.txt", "alpha\nbeta\ngamma\n");

    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "nowhere"}, {"new_string", "x"}});

    ASSERT_TRUE(result.contains("current_content")) << result.dump();
    EXPECT_NE(result["current_content"].get<std::string>().find("alpha"),
              std::string::npos);
    EXPECT_EQ(result["current_content_total_lines"], 3);
}

TEST_F(FileToolsTest, FileEdit_ExcerptFollowsTheIntendedRegion) {
    // Getting a later line's indentation wrong is the commonest miss. The
    // excerpt must land where the caller was aiming, not on line 1 of a long
    // file — the anchor is the first line of old_string, matched without its
    // own indentation.
    std::string body;
    for (int i = 1; i <= 200; ++i) body += "filler line " + std::to_string(i) + "\n";
    body += "def target_function():\n    inner = 1\n";
    std::string path = writeFile("long.py", body);

    json result = FileIOTools::fileEdit().callback(
        {{"path", path},
         {"old_string", "def target_function():\n        inner = 1"},  // wrong indent
         {"new_string", "def target_function():\n    inner = 2"}});

    ASSERT_TRUE(result.contains("error")) << result.dump();
    EXPECT_NE(result["current_content"].get<std::string>().find("target_function"),
              std::string::npos);
    EXPECT_GT(result["current_content_start_line"].get<int>(), 150);
}

TEST_F(FileToolsTest, FileEdit_StringNotFound) {
    std::string path = writeFile("no_match.txt", "hello world");

    ToolInfo tool = FileIOTools::fileEdit();
    json result = tool.callback({{"path", path}, {"old_string", "xyz"}, {"new_string", "abc"}});

    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].get<std::string>().find("not found") != std::string::npos);
}

TEST_F(FileToolsTest, FileEdit_MissingFile) {
    ToolInfo tool = FileIOTools::fileEdit();
    json result = tool.callback({
        {"path", (tempDir_ / "gone.txt").string()},
        {"old_string", "a"},
        {"new_string", "b"},
    });

    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].get<std::string>().find("Cannot open") != std::string::npos);
}

TEST_F(FileToolsTest, FileEdit_EmptyOldString) {
    std::string path = writeFile("empty_old.txt", "data");

    ToolInfo tool = FileIOTools::fileEdit();
    json result = tool.callback({{"path", path}, {"old_string", ""}, {"new_string", "x"}});

    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].get<std::string>().find("old_string") != std::string::npos);
}

// ---------------------------------------------------------------------------
// file_search tests
// ---------------------------------------------------------------------------

TEST_F(FileToolsTest, FileSearch_RecentSortsBeforeLimitingAndHonorsIgnoreRules) {
    writeFile(".gitignore", "ignored.txt\n");
    writeFile("ignored.txt", "ignored");
    const auto now = fs::file_time_type::clock::now();
    const std::map<std::string, int> ages = {{"a.txt", 23}, {"b.txt", 1}, {"c.txt", 1}, {"d.txt", 25}, {"future.txt", -1}};
    for (const auto& [name, hours] : ages) {
        writeFile(name, "abc");
        fs::last_write_time(tempDir_ / name, now - std::chrono::hours(hours));
    }
    ToolInfo tool = FileIOTools::fileSearch();
    json args = {{"path", tempDir_.string()}, {"pattern", "*.txt"}, {"recent_days", 1}, {"max_results", 2}};
    auto result = tool.callback(args);
    ASSERT_EQ(result["total"], 3) << result.dump();
    ASSERT_EQ(result["matches"].size(), 2u);
    const auto& first = result["matches"][0];
    EXPECT_EQ(fs::u8path(first.at("path").get<std::string>()).filename(), "b.txt");
    EXPECT_EQ(first["size_bytes"], 3);
    EXPECT_NEAR(first["age_seconds"].get<double>(), 3600, 5);
    args["pattern"] = (tempDir_ / "d.txt").string();
    EXPECT_EQ(tool.callback(args)["total"], 0);
    args["content_pattern"] = "abc";
    EXPECT_TRUE(tool.callback(args).contains("error"));
    args.erase("content_pattern");
    args["recent_days"] = 0;
    EXPECT_TRUE(tool.callback(args).contains("error"));
    args["recent_days"] = 30;
    args["max_results"] = 201;
    EXPECT_TRUE(tool.callback(args).contains("error"));
}

TEST_F(FileToolsTest, FileSearch_ByNamePattern) {
    writeFile("alpha.cpp", "int main() {}");
    writeFile("beta.cpp", "void foo() {}");
    writeFile("gamma.h", "#pragma once");

    ToolInfo tool = FileIOTools::fileSearch();
    ASSERT_TRUE(tool.callback);

    json result = tool.callback({{"pattern", "*.cpp"}, {"path", tempDir_.string()}});
    EXPECT_FALSE(result.contains("error"));
    EXPECT_EQ(result["total"], 2);
    EXPECT_EQ(result["matches"].size(), 2u);
}

TEST_F(FileToolsTest, FileSearch_MissNamesOnlyTheFolderSearched) {
    writeFile("Desktop/invoice-outside.pdf", "outside");
    writeFile("Documents/other.pdf", "other");
    const fs::path documents = tempDir_ / "Documents";
    const auto search = FileIOTools::fileSearch().callback;
    const auto result = search({{"path", documents.u8string()}, {"pattern", "*invoice*.pdf"}});
    ASSERT_EQ(result.at("total"), 0) << result;
    EXPECT_EQ(result.at("searched"), documents.generic_u8string());
    EXPECT_FALSE(result.contains("incomplete"));
    EXPECT_EQ(result.dump().find("invoice-outside.pdf"), std::string::npos);

    // A full-path pattern replaces the path argument, even on a miss.
    const auto other = search({{"path", tempDir_.u8string()}, {"pattern", (documents / "*.csv").u8string()}});
    EXPECT_EQ(other.at("searched"), documents.generic_u8string());
    EXPECT_EQ(other.at("total"), 0);
}

TEST_F(FileToolsTest, FileSearch_AnAllowedTreeVisitsHomeFirstAndOnlyOnce) {
    const auto system = fs::u8path(writeFile("System/Library/invoice-system.pdf", "system"));
    const auto user = fs::u8path(writeFile("Users/me/Desktop/invoice-home.pdf", "home"));
    writeFile("Users/.gitignore", "me/ignored/\n");
    writeFile("Users/me/ignored/invoice-ignored.pdf", "ignored");
    testsupport::EnvGuard home("HOME"), profile("USERPROFILE");
    home.set((tempDir_ / "Users/me").u8string());
    profile.set((tempDir_ / "Users/me").u8string());
    const auto search = FileIOTools::fileSearch().callback;
    const auto result = search({{"path", tempDir_.u8string()}, {"pattern", "*invoice*.pdf"}});
    ASSERT_EQ(result.at("total"), 2) << result;
    EXPECT_EQ(result.at("matches").at(0).at("path"), user.generic_u8string());
    EXPECT_EQ(result.at("matches").at(1).at("path"), system.generic_u8string());
    EXPECT_EQ(result.at("searched"), tempDir_.generic_u8string());

    const auto relative = search({{"path", tempDir_.u8string()}, {"pattern", "Users/me/Desktop/*.pdf"}});
    EXPECT_EQ(relative.at("total"), 1) << relative;
    const auto narrower = search({{"path", (tempDir_ / "System").u8string()}, {"pattern", "*.pdf"}});
    ASSERT_EQ(narrower.at("total"), 1) << narrower;
    EXPECT_EQ(narrower.at("matches").at(0).at("path"), system.generic_u8string());

    for (int i = 0; i < 40; ++i) writeFile("System/Library/cache" + std::to_string(i), "x");
    {
        int checks = 0;
        const CommandCancelScope stop([&checks] { return ++checks > 20; });
        const auto partial = search({{"path", tempDir_.u8string()}, {"pattern", "*invoice*.pdf"}});
        ASSERT_TRUE(partial.value("incomplete", false)) << partial;
        ASSERT_FALSE(partial.at("matches").empty()) << partial;
        EXPECT_EQ(partial.at("matches").at(0).at("path"), user.generic_u8string());
    }

    writeFile(".gitignore", "Users/\n");
    const auto excluded = search({{"path", tempDir_.u8string()}, {"pattern", "*invoice*.pdf"}});
    ASSERT_EQ(excluded.at("total"), 1) << excluded;
    EXPECT_EQ(excluded.at("ignored_skipped"), 1);
    EXPECT_EQ(excluded.at("matches").at(0).at("path"), system.generic_u8string());
}

#ifdef _WIN32
TEST_F(FileToolsTest, FileSearch_WindowsHomeFirstIgnoresDriveAndFolderCase) {
    writeFile("SearchRoot/System/invoice-system.pdf", "system");
    writeFile("SearchRoot/Users/Me/invoice-user.pdf", "home");
    std::string home = (tempDir_ / "sEaRcHrOoT/uSeRs/mE").generic_u8string();
    if (home.size() > 1 && home[1] == ':') {
        const auto drive = static_cast<unsigned char>(home[0]);
        home[0] = static_cast<char>(std::islower(drive) ? std::toupper(drive) : std::tolower(drive));
    }
    testsupport::EnvGuard profile("USERPROFILE");
    profile.set(home);
    const auto result = FileIOTools::fileSearch().callback(
        {{"path", (tempDir_ / "SearchRoot").u8string()}, {"pattern", "*.pdf"}, {"max_results", 1}});
    ASSERT_EQ(result.at("total"), 2) << result;
    ASSERT_EQ(result.at("matches").size(), 1u) << result;
    EXPECT_EQ(fs::u8path(result.at("matches").at(0).at("path").get<std::string>()).filename(), "invoice-user.pdf");
}
#endif

TEST_F(FileToolsTest, FileSearch_AFileThatCannotBeOpenedMakesOnlyTheContentSearchPartial) {
    const auto file = fs::u8path(writeFile("invoice.txt", "payment-42"));
    writeFile("other.txt", "another");
#ifdef _WIN32
    const HANDLE held = CreateFileW(file.c_str(), GENERIC_READ, 0, nullptr, OPEN_EXISTING, 0, nullptr);
    ASSERT_NE(held, INVALID_HANDLE_VALUE);
    const bool unreadable = true;
#else
    fs::permissions(file, fs::perms::none);
    const bool unreadable = !std::ifstream(file).is_open();
#endif
    const auto search = FileIOTools::fileSearch().callback;
    const auto byName = search({{"path", tempDir_.u8string()}, {"pattern", "*.txt"}});
    const auto other = search(
        {{"path", tempDir_.u8string()}, {"pattern", "other.txt"}, {"content_pattern", "another"}});
    const auto byContent = search(
        {{"path", tempDir_.u8string()}, {"pattern", "*.txt"}, {"content_pattern", "payment-42"}});
#ifdef _WIN32
    CloseHandle(held);
#else
    fs::permissions(file, fs::perms::owner_all);
#endif
    EXPECT_EQ(byName.at("total"), 2);
    EXPECT_FALSE(byName.contains("incomplete"));
    EXPECT_EQ(other.at("total"), 1);
    EXPECT_FALSE(other.contains("incomplete"));
    EXPECT_EQ(byContent.at("total"), unreadable ? 0 : 1) << byContent;
    EXPECT_EQ(byContent.value("incomplete", false), unreadable) << byContent;
    EXPECT_EQ(byContent.value("unreadable_files", 0) + byContent.value("metadata_unavailable", 0),
              unreadable ? 1 : 0) << byContent;
}

TEST_F(FileToolsTest, FileSearch_StatFailureDuringAContentSearchIsNotAMiss) {
    const auto file = fs::u8path(writeFile("invoice.txt", "payment-42"));
    // The walk has listed the entry but has yet to check its type and size.
    const CommandCancelScope removeDuringWalk([&] {
        fs::remove(file);
        return false;
    });
    const auto result = FileIOTools::fileSearch().callback(
        {{"path", tempDir_.u8string()}, {"pattern", "*.txt"}, {"content_pattern", "payment-42"}});
    EXPECT_EQ(result.at("total"), 0) << result;
    EXPECT_TRUE(result.value("incomplete", false)) << result;
    EXPECT_EQ(result.value("metadata_unavailable", 0) + result.value("unreadable_files", 0), 1) << result;
}

TEST_F(FileToolsTest, FileSearch_UnlistableRootDoesNotReportZeroMatches) {
    const auto folder = tempDir_ / "Documents";
    fs::create_directory(folder);
    const WorkingFolderHandoff handoff([&] { fs::remove(folder); });
    const auto result = FileIOTools::fileSearch().callback({{"path", folder.u8string()}, {"pattern", "*.pdf"}});
    EXPECT_FALSE(result.contains("total")) << result;
    EXPECT_NE(result.value("error", "").find("Cannot list"), std::string::npos) << result;
}

#ifndef _WIN32
TEST_F(FileToolsTest, FileSearch_AFolderThatCannotBeListedMakesTheSearchPartial) {
    writeFile("invoice-visible.pdf", "open");
    writeFile("private/invoice-private.pdf", "private");
    const auto restricted = tempDir_ / "private";
    fs::permissions(restricted, fs::perms::none);
    std::error_code accessError;
    // A privileged test process can still list a folder without owner permissions.
    const fs::directory_iterator probe(restricted, accessError);
    const auto search = FileIOTools::fileSearch().callback;
    const auto result = search({{"path", tempDir_.u8string()}, {"pattern", "*.pdf"}});
    const auto file = search({{"pattern", (restricted / "invoice-private.pdf").u8string()}});
    fs::permissions(restricted, fs::perms::owner_all);
    EXPECT_EQ(result.at("total"), accessError ? 1 : 2) << result;
    EXPECT_EQ(result.value("incomplete", false), bool(accessError)) << result;
    EXPECT_EQ(result.value("unreadable_folders", 0), accessError ? 1 : 0) << result;
    EXPECT_EQ(file.contains("error"), bool(accessError)) << file;
}
#endif

// The model writes the pattern as the user named the file: a full path, on
// Windows with backslashes. That names its own search root (#10920).
TEST_F(FileToolsTest, FileSearch_AbsolutePathToAFileFindsExactlyIt) {
    writeFile("notes.txt", "9:30 standup\n");
    writeFile("a.txt", "a\n");
    writeFile("sub/notes.txt", "another\n");

    ToolInfo tool = FileIOTools::fileSearch();
    const std::string generic = (tempDir_ / "notes.txt").generic_string();
    json result = tool.callback({{"pattern", generic}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["total"], 1) << result.dump();
    ASSERT_EQ(result["matches"].size(), 1u);
    EXPECT_EQ(result["matches"][0]["path"].get<std::string>(), generic);
    EXPECT_EQ(result.at("searched"), generic);

#ifdef _WIN32
    std::string native = (tempDir_ / "notes.txt").string();
    std::replace(native.begin(), native.end(), '/', '\\');
    ASSERT_NE(native.find('\\'), std::string::npos);
    result = tool.callback({{"pattern", native}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["total"], 1) << result.dump();
    ASSERT_EQ(result["matches"].size(), 1u);
    EXPECT_EQ(result["matches"][0]["path"].get<std::string>(), generic);
#endif
}

// A full path to one file is checked directly: no walk of the folder it sits in, which on a
// drive root or home folder could run out of time before reaching it.
TEST_F(FileToolsTest, FileSearch_AbsolutePathToAFileChecksItWithoutAWalk) {
    writeFile("notes.txt", "9:30 standup\n");
    const std::string file = (tempDir_ / "notes.txt").generic_string();

    // No time at all: any walk would end before reading a folder and come back incomplete.
    ToolInfo noTime = FileIOTools::fileSearch(std::chrono::milliseconds(0));
    json result = noTime.callback({{"pattern", file}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_FALSE(result.contains("incomplete")) << result.dump();
    EXPECT_EQ(result["total"], 1) << result.dump();
    ASSERT_EQ(result["matches"].size(), 1u);
    EXPECT_EQ(result["matches"][0]["path"].get<std::string>(), file);

    result = noTime.callback({{"pattern", file}, {"content_pattern", "standup"}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["total"], 1) << result.dump();
    EXPECT_EQ(result["matches"][0]["line"], 1) << result.dump();

    const std::string missing = (tempDir_ / "gone.txt").generic_string();
    result = noTime.callback({{"pattern", missing}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_FALSE(result.contains("incomplete")) << result.dump();
    EXPECT_EQ(result["total"], 0) << result.dump();
    EXPECT_NE(result.value("note", "").find("No file at"), std::string::npos) << result.dump();
}

TEST_F(FileToolsTest, FileSearchScope_NamesThePlaceSearched) {
    writeFile("notes.txt", "n\n");
    const std::string dir = tempDir_.generic_string();

    FileSearchScope scope = fileSearchScope("src", "*.cpp");
    EXPECT_FALSE(scope.absolutePattern);
    EXPECT_EQ(scope.target, "src");
    EXPECT_EQ(scope.pattern, "*.cpp");

    scope = fileSearchScope("elsewhere", dir + "/*.txt");
    EXPECT_TRUE(scope.absolutePattern);
    EXPECT_FALSE(scope.singleFile);
    EXPECT_EQ(fs::path(scope.target), fs::path(dir)) << "the pattern's folder, not path";
    EXPECT_EQ(scope.pattern, "*.txt");

    scope = fileSearchScope(".", dir + "/notes.txt");
    EXPECT_TRUE(scope.singleFile);
    EXPECT_EQ(fs::path(scope.target), fs::path(dir + "/notes.txt"));

    scope = fileSearchScope(".", dir);
    EXPECT_FALSE(scope.error.empty()) << "a folder is not a file pattern";
}

TEST_F(FileToolsTest, FileSearch_AbsoluteFolderWithAWildcardSearchesThatFolder) {
    writeFile("a.txt", "a\n");
    writeFile("b.txt", "b\n");
    writeFile("notes.txt", "n\n");
    writeFile("c.cpp", "c\n");
    writeFile("sub/d.txt", "d\n"); // a full path means that folder, not its subfolders
    fs::create_directories(tempDir_ / "elsewhere");

    ToolInfo tool = FileIOTools::fileSearch();
    std::string pattern = (tempDir_ / "*.txt").string();
#ifdef _WIN32
    std::replace(pattern.begin(), pattern.end(), '/', '\\');
#endif
    json result = tool.callback({{"pattern", pattern}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["total"], 3) << result.dump();

    // An absolute pattern wins over an explicit path.
    result = tool.callback({{"pattern", pattern}, {"path", (tempDir_ / "elsewhere").string()}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["total"], 3) << result.dump();
}

#ifdef _WIN32
TEST_F(FileToolsTest, FileSearch_RelativeBackslashPatternIsAPath) {
    writeFile("src/x.cpp", "x\n");
    writeFile("src/y.cpp", "y\n");
    writeFile("z.cpp", "z\n");

    json result = FileIOTools::fileSearch().callback(
        {{"pattern", "src\\*.cpp"}, {"path", tempDir_.string()}});
    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(result["total"], 2) << result.dump();
}
#endif

TEST_F(FileToolsTest, FileSearch_AbsolutePatternInAMissingFolderSaysSo) {
    std::string pattern = (tempDir_ / "nope" / "*.txt").string();
#ifdef _WIN32
    std::replace(pattern.begin(), pattern.end(), '/', '\\');
#endif
    json result = FileIOTools::fileSearch().callback({{"pattern", pattern}});
    ASSERT_TRUE(result.contains("error")) << result.dump();
    EXPECT_NE(result["error"].get<std::string>().find("does not exist"), std::string::npos)
        << result.dump();
}

TEST_F(FileToolsTest, FileSearch_WithContentPattern) {
    writeFile("a.txt", "hello world\ngoodbye world\n");
    writeFile("b.txt", "nothing here\n");
    writeFile("c.txt", "hello again\n");

    ToolInfo tool = FileIOTools::fileSearch();
    json result = tool.callback({
        {"pattern", "*.txt"},
        {"path", tempDir_.string()},
        {"content_pattern", "hello"},
    });

    EXPECT_FALSE(result.contains("error"));
    // a.txt has "hello" on line 1, c.txt has "hello" on line 1 => 2 matches
    EXPECT_EQ(result["total"], 2);

    // Each match should have line and context
    for (const auto& m : result["matches"]) {
        EXPECT_TRUE(m.contains("line"));
        EXPECT_TRUE(m.contains("context"));
        std::string ctx = m["context"].get<std::string>();
        EXPECT_TRUE(ctx.find("hello") != std::string::npos);
    }
}

TEST_F(FileToolsTest, FileSearch_StopsWhenTheTurnIsStopped) {
    for (int i = 0; i < 50; ++i) writeFile("f" + std::to_string(i) + ".txt", "hello\n");
    int checks = 0;
    CommandCancelScope stop([&checks] { return ++checks > 5; });
    const json result = FileIOTools::fileSearch().callback({{"pattern", "*.txt"}, {"path", tempDir_.string()}});
    EXPECT_TRUE(result.value("incomplete", false)) << result.dump();
    EXPECT_EQ(result.at("searched"), tempDir_.generic_u8string());
    EXPECT_GT(result.value("total", 0), 0) << "what was found so far is returned";
    EXPECT_LT(result.value("total", 0), 50);
}

TEST_F(FileToolsTest, FileSearch_StopsInsideALongFile) {
    std::string lines;
    for (int i = 0; i < 100000; ++i) lines += "hello\n";
    writeFile("long.txt", lines);
    int checks = 0;
    CommandCancelScope stop([&checks] { return ++checks > 3; });
    const json result = FileIOTools::fileSearch().callback(
        {{"pattern", "*.txt"}, {"path", tempDir_.string()}, {"content_pattern", "hello"}});
    EXPECT_TRUE(result.value("incomplete", false)) << result.dump();
    EXPECT_LT(result.value("total", 0), 100000);
}

TEST_F(FileToolsTest, FileSearch_PastItsTimeLimitReturnsWhatItFoundAndSaysSo) {
    for (int i = 0; i < 50; ++i) writeFile("slow/f" + std::to_string(i) + ".txt", "x\n");
    const json args = {{"pattern", "*.txt"}, {"path", (tempDir_ / "slow").string()}};
    json cut;
    {
        // Each look at Stop takes 20 ms, as a slow disk would.
        const CommandCancelScope slow([] {
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            return false;
        });
        cut = FileIOTools::fileSearch(std::chrono::milliseconds(200)).callback(args);
    }
    ASSERT_FALSE(cut.contains("error")) << cut.dump();
    EXPECT_TRUE(cut.value("incomplete", false)) << cut.dump();
    EXPECT_NE(cut.value("note", "").find("time limit"), std::string::npos) << cut.dump();
    EXPECT_GT(cut.value("total", 0), 0) << "what was found so far is returned";
    EXPECT_LT(cut.value("total", 0), 50);

    const json whole = FileIOTools::fileSearch().callback(args);
    EXPECT_EQ(whole.value("total", 0), 50);
    EXPECT_FALSE(whole.contains("incomplete")) << "a finished search says nothing about limits";
}

// A person writes "passport" and the file says "Passport".
TEST_F(FileToolsTest, FileSearch_AContentSearchFallsBackToOtherUpperAndLowerCase) {
    writeFile("case/a.txt", "nothing\nPassport number\n");
    writeFile("case/b.txt", "PASSPORT office\n");
    writeFile("case/c.txt", u8"\u00C9cole et \u00DCbung\n\u041C\u043E\u0441\u043A\u0432\u0430, \u0391\u03B8\u03AE\u03BD\u03B1\nsize 3\u00D74\n");
    writeFile("case/d.txt", "Total.*Due (net)\nTotal amount due net\n");
    writeFile("case/e.txt", u8"\u039A\u039F\u03A3\u039C\u039F\u03A3\n");
    const auto search = [&](const std::string& text, int most = 50) {
        return FileIOTools::fileSearch().callback(
            {{"pattern", "*"}, {"path", (tempDir_ / "case").string()}, {"content_pattern", text}, {"max_results", most}});
    };
    json found = search("passport", 1);
    EXPECT_EQ(found["total"], 2) << found.dump();
    EXPECT_EQ(found["matches"].size(), 1u) << found.dump();
    EXPECT_TRUE(found.contains("other_case")) << found.dump();

    for (const char* exact : {"Passport", "PASSPORT"}) {
        found = search(exact);
        EXPECT_EQ(found["total"], 1) << exact << ": the exact letters come first: " << found.dump();
        EXPECT_FALSE(found.contains("other_case")) << found.dump();
    }
    for (const std::string text : {u8"\u00E9COLE", u8"\u00FCbung", u8"\u041C\u041E\u0421\u041A\u0412\u0410",
                                   u8"\u03B1\u03B8\u03AE\u03BD\u03B1", u8"\u03BA\u03BF\u03C3\u03BC\u03BF\u03C2"}) {
        found = search(text);
        EXPECT_EQ(found["total"], 1) << text;
        EXPECT_TRUE(found.contains("other_case")) << text;
    }
    // An accent, or a sign that only looks like a letter, is not a matter of case.
    for (const std::string text : {std::string("ecole"), std::string(u8"3\u00F74"), std::string("passport office number")}) {
        EXPECT_EQ(search(text)["total"], 0) << text;
    }
    // The text is searched as written, never as a regular expression.
    EXPECT_EQ(search("total.*due (net)")["total"], 1);
    for (const char* expression : {"p.ssport", "^passport", "(passport|office)", "total.*net", "["}) {
        EXPECT_EQ(search(expression)["total"], 0) << expression;
    }
}

TEST_F(FileToolsTest, FileSearch_CaseMatchesKeepTheOriginalTextAndClipAtACharacterBoundary) {
    const std::string prefix = "Passport" + std::string(191, 'x');
    const auto file = writeFile("travel.txt", prefix + u8"\u00C9cole\n");
    for (const char* query : {"passport", "Passport"}) {
        const auto found = FileIOTools::fileSearch().callback({{"pattern", file}, {"content_pattern", query}});
        ASSERT_EQ(found.at("matches").size(), 1u);
        EXPECT_EQ(found.at("matches").at(0).at("context"), prefix + "...");
        EXPECT_NO_THROW(found.dump());
    }
}

TEST_F(FileToolsTest, FileSearch_AnExactMatchAfterTheLimitReplacesOtherCaseMatches) {
    const auto file = writeFile("travel.txt", "Passport\nPASSPORT\npassport\npassport again\n");
    const auto found = FileIOTools::fileSearch().callback(
        {{"pattern", file}, {"content_pattern", "passport"}, {"max_results", 1}});
    EXPECT_EQ(found.at("total"), 2);
    ASSERT_EQ(found.at("matches").size(), 1u);
    EXPECT_EQ(found.at("matches").at(0).at("line"), 3);
    EXPECT_FALSE(found.contains("other_case"));
}

// A `**` search for text in every file of a large tree, as a model searches a cloned repository,
// keeps the same time limit as a name search.
TEST_F(FileToolsTest, FileSearch_AContentSearchOfALargeTreeStopsAtItsTimeLimit) {
    const std::string body = std::string(9000, 'x') + "\n";
    std::string lines;
    for (int i = 0; i < 5000; ++i) lines += "line " + std::to_string(i) + "\n";
    for (int d = 0; d < 20; ++d) {
        for (int f = 0; f < 20; ++f) {
            writeFile("repo/d" + std::to_string(d) + "/f" + std::to_string(f) + ".py", f % 2 ? body : lines);
        }
    }
    const json args = {{"pattern", "**"}, {"path", (tempDir_ / "repo").string()}, {"content_pattern", "def x"}};
    json cut;
    const auto start = std::chrono::steady_clock::now();
    {
        const CommandCancelScope slow([] {
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            return false;
        });
        cut = FileIOTools::fileSearch(std::chrono::milliseconds(200)).callback(args);
    }
    const auto took = std::chrono::steady_clock::now() - start;
    ASSERT_FALSE(cut.contains("error")) << cut.dump();
    EXPECT_TRUE(cut.value("incomplete", false)) << cut.dump();
    EXPECT_NE(cut.value("note", "").find("time limit"), std::string::npos) << cut.dump();
    EXPECT_LT(took, std::chrono::seconds(3)) << "the 200 ms limit held only after every file was read";
}

TEST_F(FileToolsTest, FileSearch_GivesBackTheWorkingFolderAndWalksWhereItStarted) {
    writeFile("proj/src/a.txt", "x\n");
    writeFile("proj/src/deep/b.txt", "x\n");
    fs::create_directories(tempDir_ / "elsewhere");
    const fs::path before = fs::current_path();
    fs::current_path(tempDir_ / "proj");
    int released = 0;
    json found;
    {
        // Another chat moves the process as soon as the folder is given back.
        const WorkingFolderHandoff handoff([&] {
            ++released;
            fs::current_path(tempDir_ / "elsewhere");
        });
        found = FileIOTools::fileSearch().callback({{"pattern", "*.txt"}, {"path", "src"}});
    }
    fs::current_path(before);
    EXPECT_EQ(released, 1) << "a search holds the working folder only while it resolves its path";
    ASSERT_EQ(found.value("total", 0), 2) << found.dump();
    EXPECT_TRUE(fs::equivalent(fs::u8path(found.at("searched").get<std::string>()), tempDir_ / "proj/src"));
    for (const auto& m : found["matches"]) {
        EXPECT_EQ(m["path"].get<std::string>().rfind("src/", 0), 0u) << "shown as the path was written: " << m;
    }
}

TEST(WorkingFolderHandoffTest, AnInnerScopeKeepsAToolFromGivingBackItsCallersFolder) {
    int released = 0;
    const WorkingFolderHandoff outer([&] { ++released; });
    {
        const WorkingFolderHandoff inner(nullptr);
        WorkingFolderHandoff::release();
    }
    EXPECT_EQ(released, 0);
    WorkingFolderHandoff::release();
    WorkingFolderHandoff::release();
    EXPECT_EQ(released, 1) << "given back once";
}

TEST_F(FileToolsTest, ATildePathIsTheHomeFolderInEveryFileTool) {
    const testsupport::ScopedHome home;
    const fs::path before = fs::current_path();
    fs::current_path(tempDir_);
    const json wrote = FileIOTools::fileWrite().callback({{"path", "~/notes/a.txt"}, {"content", "one"}});
    const json read = FileIOTools::fileRead().callback({{"path", "~/notes/a.txt"}});
    const json edited = FileIOTools::fileEdit().callback(
        {{"path", "~/notes/a.txt"}, {"old_string", "one"}, {"new_string", "two"}});
    const json found = FileIOTools::fileSearch().callback({{"pattern", "*.txt"}, {"path", "~/notes"}});
    const std::string target = FileIOTools::fileWrite().draftTarget({{"path", "~/notes/a.txt"}});
    const bool literal = fs::exists(tempDir_ / "~");
    fs::current_path(before);
    EXPECT_FALSE(wrote.contains("error")) << wrote.dump();
    EXPECT_FALSE(read.contains("error")) << read.dump();
    EXPECT_FALSE(edited.contains("error")) << edited.dump();
    EXPECT_EQ(found.value("total", 0), 1) << found.dump();
    EXPECT_EQ(readFile((home.path() / "notes" / "a.txt").string()), "two");
    EXPECT_TRUE(fs::equivalent(fs::u8path(target), home.path() / "notes" / "a.txt")) << target;
    EXPECT_FALSE(literal) << "a folder named ~ was made in the working folder";
}

TEST_F(FileToolsTest, FileSearch_NonexistentPath) {
    ToolInfo tool = FileIOTools::fileSearch();
    json result = tool.callback({{"pattern", "*"}, {"path", (tempDir_ / "nope").string()}});

    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].get<std::string>().find("does not exist") != std::string::npos);
}

TEST_F(FileToolsTest, FileSearch_EmptyPattern) {
    ToolInfo tool = FileIOTools::fileSearch();
    json result = tool.callback({{"pattern", ""}, {"path", tempDir_.string()}});

    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].get<std::string>().find("required") != std::string::npos);
}

TEST_F(FileToolsTest, FileSearch_MaxResults) {
    // Create more files than max_results
    for (int i = 0; i < 10; ++i) {
        writeFile("file" + std::to_string(i) + ".txt", "content");
    }

    ToolInfo tool = FileIOTools::fileSearch();
    json result = tool.callback({
        {"pattern", "*.txt"},
        {"path", tempDir_.string()},
        {"max_results", 3},
    });

    EXPECT_FALSE(result.contains("error"));
    EXPECT_EQ(result["total"], 10);
    EXPECT_EQ(result["matches"].size(), 3u);
}

// ---------------------------------------------------------------------------
// registerAll
// ---------------------------------------------------------------------------

TEST_F(FileToolsTest, RegisterAll_RegistersAllTools) {
    ToolRegistry registry;
    FileIOTools::registerAll(registry);

    EXPECT_EQ(registry.size(), 4u);
    EXPECT_TRUE(registry.hasTool("file_read"));
    EXPECT_TRUE(registry.hasTool("file_write"));
    EXPECT_TRUE(registry.hasTool("file_edit"));
    EXPECT_TRUE(registry.hasTool("file_search"));
}

// ---------------------------------------------------------------------------
// ToolInfo structure validation
// ---------------------------------------------------------------------------

TEST_F(FileToolsTest, ToolInfo_FileReadParams) {
    ToolInfo info = FileIOTools::fileRead();
    EXPECT_EQ(info.name, "file_read");
    EXPECT_EQ(info.policy, ToolPolicy::ALLOW);
    ASSERT_EQ(info.parameters.size(), 4u);
    // First param: path (required)
    EXPECT_EQ(info.parameters[0].name, "path");
    EXPECT_TRUE(info.parameters[0].required);
    // Existing line parameters keep their positions.
    EXPECT_EQ(info.parameters[1].name, "start_line");
    EXPECT_FALSE(info.parameters[1].required);
    EXPECT_EQ(info.parameters[2].name, "end_line");
    EXPECT_FALSE(info.parameters[2].required);
    EXPECT_EQ(info.parameters[3].name, "metadata");
    EXPECT_FALSE(info.parameters[3].required);
}

TEST_F(FileToolsTest, ToolInfo_FileWriteParams) {
    ToolInfo info = FileIOTools::fileWrite();
    EXPECT_EQ(info.name, "file_write");
    EXPECT_EQ(info.policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(info.parameters.size(), 4u);
    EXPECT_EQ(info.parameters[0].name, "path");
    EXPECT_TRUE(info.parameters[0].required);
    EXPECT_EQ(info.parameters[1].name, "content");
    EXPECT_TRUE(info.parameters[1].required);
    EXPECT_EQ(info.parameters[2].name, "append");
    EXPECT_FALSE(info.parameters[2].required);
    EXPECT_EQ(info.parameters[3].name, "new_line");
    EXPECT_EQ(info.parameters[3].type, ToolParamType::BOOLEAN);
    EXPECT_FALSE(info.parameters[3].required);
}

TEST_F(FileToolsTest, ToolInfo_FileEditParams) {
    ToolInfo info = FileIOTools::fileEdit();
    EXPECT_EQ(info.name, "file_edit");
    EXPECT_EQ(info.policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(info.parameters.size(), 3u);
    EXPECT_EQ(info.parameters[0].name, "path");
    EXPECT_EQ(info.parameters[1].name, "old_string");
    EXPECT_EQ(info.parameters[2].name, "new_string");
    for (const auto& p : info.parameters) {
        EXPECT_TRUE(p.required);
    }
}

TEST_F(FileToolsTest, ToolInfo_FileSearchParams) {
    ToolInfo info = FileIOTools::fileSearch();
    EXPECT_EQ(info.name, "file_search");
    EXPECT_EQ(info.policy, ToolPolicy::ALLOW);
    ASSERT_EQ(info.parameters.size(), 6u);
    EXPECT_EQ(info.parameters[0].name, "pattern");
    EXPECT_TRUE(info.parameters[0].required);
    EXPECT_EQ(info.parameters[1].name, "path");
    EXPECT_FALSE(info.parameters[1].required);
    EXPECT_EQ(info.parameters[2].name, "content_pattern");
    EXPECT_FALSE(info.parameters[2].required);
    EXPECT_EQ(info.parameters[3].name, "max_results");
    EXPECT_FALSE(info.parameters[3].required);
    EXPECT_EQ(info.parameters[4].name, "recent_days");
    EXPECT_FALSE(info.parameters[4].required);
    EXPECT_EQ(info.parameters[5].name, "largest");
    EXPECT_FALSE(info.parameters[5].required);
}

// ---------------------------------------------------------------------------
// Hardening: stale-write rejection and ignore-aware search
//
// Separate fixture (and separate temp directory) so the process-wide
// FileStateTracker can be cleared without touching the cases above.
// ---------------------------------------------------------------------------

class FileToolsHardeningTest : public ::testing::Test {
protected:
    fs::path tempDir_;

    void SetUp() override {
        tempDir_ = fs::temp_directory_path() / testsupport::perProcess("gaia_file_tools_hardening");
        std::error_code ec;
        fs::remove_all(tempDir_, ec);
        fs::create_directories(tempDir_);
        FileStateTracker::instance().clear();
    }

    void TearDown() override {
        FileStateTracker::instance().clear();
        std::error_code ec;
        fs::remove_all(tempDir_, ec);
    }

    std::string writeFile(const std::string& name, const std::string& content) {
        fs::path p = tempDir_ / name;
        if (p.has_parent_path()) {
            fs::create_directories(p.parent_path());
        }
        std::ofstream f(p, std::ios::binary);
        f << content;
        f.close();
        return p.string();
    }

    std::string readFile(const std::string& path) {
        std::ifstream f(path, std::ios::binary);
        std::ostringstream buf;
        buf << f.rdbuf();
        return buf.str();
    }
};

// --- SHA-256 -----------------------------------------------------------------

TEST_F(FileToolsHardeningTest, HashContent_MatchesKnownVectors) {
    EXPECT_EQ(FileStateTracker::hashContent(""),
              "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    EXPECT_EQ(FileStateTracker::hashContent("abc"),
              "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    // Spans multiple 64-byte blocks and exercises the length-padding path.
    EXPECT_EQ(FileStateTracker::hashContent(std::string(1000, 'a')),
              "41edece42d63e8d9bf515a9ba6932e1c20cbc9f5a5d134645adb5db1b9737ea3");
}

TEST_F(FileToolsHardeningTest, HashFile_MatchesHashContent) {
    const std::string body(200000, 'x');  // larger than the streaming buffer
    std::string path = writeFile("big.bin", body);
    EXPECT_EQ(FileStateTracker::hashFile(path),
              FileStateTracker::hashContent(body));
    EXPECT_EQ(FileStateTracker::hashFile((tempDir_ / "absent.bin").string()), "");
}

// --- Stale-write rejection ---------------------------------------------------

TEST_F(FileToolsHardeningTest, FileRead_ReturnsContentHashAndTracksFile) {
    std::string path = writeFile("tracked.txt", "original\n");

    json read = FileIOTools::fileRead().callback({{"path", path}});
    ASSERT_FALSE(read.contains("error"));
    ASSERT_TRUE(read.contains("content_hash"));
    EXPECT_FALSE(read["content_hash"].get<std::string>().empty());
    EXPECT_TRUE(FileStateTracker::instance().hasRecord(path));

    // The hash anchors the whole file, not just the returned slice.
    json ranged = FileIOTools::fileRead().callback(
        {{"path", path}, {"start_line", 1}, {"end_line", 1}});
    EXPECT_EQ(ranged["content_hash"], read["content_hash"]);
}

TEST_F(FileToolsHardeningTest, FileEdit_RejectsEditAgainstDivergedFile) {
    std::string path = writeFile("race.txt", "alpha beta\n");

    json read = FileIOTools::fileRead().callback({{"path", path}});
    ASSERT_FALSE(read.contains("error"));

    // Something else changes the file between the read and the edit.
    writeFile("race.txt", "alpha beta gamma delta\n");

    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "alpha"}, {"new_string", "ALPHA"}});

    ASSERT_TRUE(result.contains("error"));
    EXPECT_TRUE(result.value("stale", false));
    const std::string message = result["error"].get<std::string>();
    EXPECT_NE(message.find("changed on disk"), std::string::npos);
    EXPECT_NE(message.find("Nothing was written"), std::string::npos);
    EXPECT_NE(message.find("file_read"), std::string::npos);

    // The divergence is named: both hashes are reported and differ.
    ASSERT_TRUE(result.contains("hash_at_read"));
    ASSERT_TRUE(result.contains("hash_now"));
    EXPECT_NE(result["hash_at_read"], result["hash_now"]);
    EXPECT_NE(message.find(result["hash_at_read"].get<std::string>()),
              std::string::npos);
    EXPECT_NE(message.find(result["hash_now"].get<std::string>()),
              std::string::npos);

    // Rejected means rejected — the file is untouched.
    EXPECT_EQ(readFile(path), "alpha beta gamma delta\n");
}

TEST_F(FileToolsHardeningTest, FileWrite_RejectsWriteAgainstDivergedFile) {
    std::string path = writeFile("doc.txt", "v1\n");

    ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", path}}).contains("error"));
    writeFile("doc.txt", "v2 from someone else\n");

    json result = FileIOTools::fileWrite().callback(
        {{"path", path}, {"content", "v3 from the model\n"}});

    ASSERT_TRUE(result.contains("error"));
    EXPECT_TRUE(result.value("stale", false));
    EXPECT_NE(result["error"].get<std::string>().find("changed on disk"),
              std::string::npos);
    EXPECT_EQ(readFile(path), "v2 from someone else\n");
}

TEST_F(FileToolsHardeningTest, FileEdit_SucceedsAfterReReading) {
    std::string path = writeFile("recover.txt", "alpha\n");
    FileIOTools::fileRead().callback({{"path", path}});
    writeFile("recover.txt", "alpha beta\n");

    ASSERT_TRUE(FileIOTools::fileEdit()
                    .callback({{"path", path},
                               {"old_string", "alpha"},
                               {"new_string", "ALPHA"}})
                    .contains("error"));

    // Re-read, then the same edit lands.
    FileIOTools::fileRead().callback({{"path", path}});
    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "alpha"}, {"new_string", "ALPHA"}});

    ASSERT_FALSE(result.contains("error"));
    EXPECT_EQ(result["replacements"], 1);
    EXPECT_EQ(readFile(path), "ALPHA beta\n");
}

TEST_F(FileToolsHardeningTest, FileEdit_ConsecutiveEditsNeedNoReRead) {
    std::string path = writeFile("chain.txt", "one two three\n");
    FileIOTools::fileRead().callback({{"path", path}});

    ASSERT_FALSE(FileIOTools::fileEdit()
                     .callback({{"path", path},
                                {"old_string", "one"},
                                {"new_string", "1"}})
                     .contains("error"));
    json second = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "two"}, {"new_string", "2"}});

    ASSERT_FALSE(second.contains("error"));
    EXPECT_EQ(readFile(path), "1 2 three\n");
}

TEST_F(FileToolsHardeningTest, FileWrite_AfterWriteFollowUpEditIsAllowed) {
    std::string path = (tempDir_ / "fresh.txt").string();

    ASSERT_FALSE(FileIOTools::fileWrite()
                     .callback({{"path", path}, {"content", "hello world\n"}})
                     .contains("error"));
    json edit = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "world"}, {"new_string", "there"}});

    ASSERT_FALSE(edit.contains("error"));
    EXPECT_EQ(readFile(path), "hello there\n");
}

TEST_F(FileToolsHardeningTest, FileEdit_NonMatchingOldStringIsActionable) {
    std::string path = writeFile("nomatch.txt", "the quick brown fox\n");
    const std::string before = readFile(path);

    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "lazy dog"}, {"new_string", "cat"}});

    ASSERT_TRUE(result.contains("error"));
    const std::string message = result["error"].get<std::string>();
    EXPECT_NE(message.find("not found"), std::string::npos);
    EXPECT_NE(message.find("no replacement was made"), std::string::npos);
    // The error hands the text back rather than sending the model to re-read.
    EXPECT_NE(message.find("current_content"), std::string::npos);
    EXPECT_NE(result["current_content"].get<std::string>().find("quick brown"),
              std::string::npos);
    EXPECT_EQ(result["replacements"], 0);
    EXPECT_EQ(readFile(path), before);
}

TEST_F(FileToolsHardeningTest, FileEdit_DiagnosesDoubleEscapingWithoutChangingTheFile) {
    const auto path = writeFile("quoted.py", "if ready:\n    print(\"hi\")\n");
    const auto before = readFile(path);
    const auto edit = FileIOTools::fileEdit();
    const auto result = edit.callback({{"path", path},
                                       {"old_string", R"edited(if ready:\n    print(\"hi\"))edited"},
                                       {"new_string", "pass"}});
    EXPECT_NE(result.at("error").get<std::string>().find("double-escaped"), std::string::npos);
    EXPECT_EQ(result.at("replacements"), 0);
    EXPECT_EQ(readFile(path), before);
    const auto missing = edit.callback({{"path", path}, {"old_string", R"(other\nline)"}, {"new_string", "x"}});
    EXPECT_EQ(missing.at("error").get<std::string>().find("double-escaped"), std::string::npos);
}

TEST_F(FileToolsHardeningTest, FileEdit_WhitespaceMismatchIsNamed) {
    std::string path = writeFile("indent.py", "def main():\n    return 1\n");

    json result = FileIOTools::fileEdit().callback(
        {{"path", path},
         {"old_string", "def main():\n        return 1"},  // wrong indentation
         {"new_string", "def main():\n    return 2"}});

    ASSERT_TRUE(result.contains("error"));
    EXPECT_NE(result["error"].get<std::string>().find("whitespace-insensitive"),
              std::string::npos);
}

TEST_F(FileToolsHardeningTest, FileEdit_IdentifiesWrongBlankLineCountsWithoutFuzzyWriting) {
    const auto edit = FileIOTools::fileEdit();
    const std::string before = "start\r\n\r\n\r\nmiddle\r\nend\r\n";
    const auto path = writeFile("parts.txt", before);
    const auto attempt = [&](const std::string& old) {
        return edit.callback({{"path", path}, {"old_string", old}, {"new_string", "updated"}});
    };
    const auto missed = attempt("start\n\nmiddle\n\nend");
    const auto message = missed.at("error").get<std::string>();
    EXPECT_NE(message.find("line 3 of old_string use 3 consecutive line breaks"), std::string::npos);
    EXPECT_NE(message.find("line 5 of old_string use 1 line break"), std::string::npos);
    EXPECT_EQ(missed.at("replacements"), 0);
    EXPECT_EQ(readFile(path), before);
    EXPECT_EQ(attempt("start\n    middle\nend").dump().find("blank line counts"), std::string::npos);
    EXPECT_EQ(attempt("start\n\n\nmiddle\nend").at("replacements"), 1);
    EXPECT_EQ(readFile(path), "updated\r\n");
}

TEST_F(FileToolsHardeningTest, FileEdit_DoesNotGuessBlankLinesFromAnAmbiguousAnchor) {
    const std::string before = "start\n\nend\nstart\n\n\nend\n";
    const auto path = writeFile("blocks.txt", before);
    const auto missed = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "start\nend"}, {"new_string", "updated"}});
    EXPECT_TRUE(missed.contains("error"));
    EXPECT_EQ(missed.dump().find("blank line counts"), std::string::npos);
    EXPECT_EQ(readFile(path), before);
}

TEST_F(FileToolsHardeningTest, FileWrite_RecreatesADeletedFile) {
    // Read, then the file goes away (git checkout, rm, a build clean). Writing
    // it again is a create, not a conflict — a leftover anchor must not block
    // it forever.
    std::string path = writeFile("gone.txt", "v1\n");
    FileIOTools::fileRead().callback({{"path", path}});
    std::error_code ec;
    fs::remove(path, ec);

    json result = FileIOTools::fileWrite().callback(
        {{"path", path}, {"content", "recreated\n"}});

    ASSERT_FALSE(result.contains("error")) << result.dump();
    EXPECT_EQ(readFile(path), "recreated\n");
}

TEST_F(FileToolsHardeningTest, FileEdit_ReportsAFileThatVanishedAfterRead) {
    std::string path = writeFile("vanished.txt", "v1\n");
    FileIOTools::fileRead().callback({{"path", path}});
    std::error_code ec;
    fs::remove(path, ec);

    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "v1"}, {"new_string", "v2"}});

    ASSERT_TRUE(result.contains("error"));
    EXPECT_NE(result["error"].get<std::string>().find("Cannot open"),
              std::string::npos);
}

TEST_F(FileToolsHardeningTest, FileStateTracker_ForgetDropsTheAnchor) {
    std::string path = writeFile("forget.txt", "v1\n");
    FileIOTools::fileRead().callback({{"path", path}});
    writeFile("forget.txt", "v2\n");

    FileStateTracker::instance().forget(path);
    EXPECT_FALSE(FileStateTracker::instance().hasRecord(path));

    // With no anchor there is nothing to be stale about.
    json result = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "v2"}, {"new_string", "v3"}});
    EXPECT_FALSE(result.contains("error"));
}

TEST_F(FileToolsHardeningTest, FileStateTracker_RecordsAreKeyedCanonically) {
    std::string path = writeFile("canon.txt", "data\n");
    FileIOTools::fileRead().callback({{"path", path}});

    // The same file reached through a redundant "." segment is one record.
    const std::string viaDot = (tempDir_ / "." / "canon.txt").string();
    EXPECT_TRUE(FileStateTracker::instance().hasRecord(viaDot));
    EXPECT_EQ(FileStateTracker::instance().size(), 1u);
}

// --- Ignore-aware search -----------------------------------------------------

TEST_F(FileToolsHardeningTest, FileSearch_SkipsGitignoredPaths) {
    // A realistic repo: .git, a .gitignore, vendored deps and build output.
    fs::create_directories(tempDir_ / ".git");
    writeFile(".gitignore", "node_modules/\nbuild/\n*.log\n");
    writeFile("src/index.js", "export const answer = 42;\n");
    writeFile("src/util.js", "export const noop = () => {};\n");
    writeFile("node_modules/left-pad/index.js", "module.exports = 1;\n");
    writeFile("node_modules/react/react.js", "module.exports = 2;\n");
    writeFile("build/bundle.js", "/* generated */\n");
    writeFile("debug.log", "noise\n");
    writeFile(".git/hooks/pre-commit.js", "#!/bin/sh\n");

    json result = FileIOTools::fileSearch().callback(
        {{"pattern", "*.js"}, {"path", tempDir_.string()}});

    ASSERT_FALSE(result.contains("error"));
    EXPECT_EQ(result["total"], 2);
    for (const auto& match : result["matches"]) {
        const std::string path = match["path"].get<std::string>();
        EXPECT_EQ(path.find("node_modules"), std::string::npos) << path;
        EXPECT_EQ(path.find("/build/"), std::string::npos) << path;
        EXPECT_EQ(path.find("/.git/"), std::string::npos) << path;
    }
    // The skips are reported, so a thin result set is explained.
    EXPECT_GT(result["ignored_skipped"].get<int>(), 0);
}

TEST_F(FileToolsHardeningTest, FileSearch_ContentSearchSkipsIgnoredFiles) {
    fs::create_directories(tempDir_ / ".git");
    writeFile(".gitignore", "vendor/\n");
    writeFile("src/app.ts", "const needle = 1;\n");
    writeFile("vendor/lib.ts", "const needle = 2;\n");

    json result = FileIOTools::fileSearch().callback({
        {"pattern", "*.ts"},
        {"path", tempDir_.string()},
        {"content_pattern", "needle"},
    });

    ASSERT_FALSE(result.contains("error"));
    EXPECT_EQ(result["total"], 1);
    EXPECT_NE(result["matches"][0]["path"].get<std::string>().find("src/app.ts"),
              std::string::npos);
}

TEST_F(FileToolsHardeningTest, FileSearch_NegatedGitignoreRuleIsHonored) {
    fs::create_directories(tempDir_ / ".git");
    writeFile(".gitignore", "*.log\n!keep.log\n");
    writeFile("drop.log", "x\n");
    writeFile("keep.log", "y\n");

    json result = FileIOTools::fileSearch().callback(
        {{"pattern", "*.log"}, {"path", tempDir_.string()}});

    ASSERT_FALSE(result.contains("error"));
    EXPECT_EQ(result["total"], 1);
    EXPECT_NE(result["matches"][0]["path"].get<std::string>().find("keep.log"),
              std::string::npos);
}

TEST_F(FileToolsHardeningTest, FileSearch_PathPatternsAndCharacterClasses) {
    writeFile("src/core/agent.h", "#pragma once\n");
    writeFile("src/core/agent.cpp", "// impl\n");
    writeFile("include/agent.h", "#pragma once\n");
    writeFile("test_1.cpp", "// one\n");
    writeFile("test_x.cpp", "// x\n");

    json byPath = FileIOTools::fileSearch().callback(
        {{"pattern", "src/**/*.h"}, {"path", tempDir_.string()}});
    ASSERT_FALSE(byPath.contains("error"));
    EXPECT_EQ(byPath["total"], 1);
    EXPECT_NE(byPath["matches"][0]["path"].get<std::string>().find("src/core/agent.h"),
              std::string::npos);

    json byClass = FileIOTools::fileSearch().callback(
        {{"pattern", "test_[0-9].cpp"}, {"path", tempDir_.string()}});
    ASSERT_FALSE(byClass.contains("error"));
    EXPECT_EQ(byClass["total"], 1);
}

// --- Regressions found in review --------------------------------------------

TEST_F(FileToolsHardeningTest, CrlfFile_ReadShowsLfAndAnLfEditKeepsCrlf) {
    const std::string original = "[server]\r\nhost = local\r\nport = 8080\r\n";
    std::string path = writeFile("crlf.ini", original);

    json read = FileIOTools::fileRead().callback({{"path", path}});
    ASSERT_FALSE(read.contains("error")) << read.dump();
    EXPECT_EQ(read.value("content", ""), "[server]\nhost = local\nport = 8080");
    EXPECT_EQ(read.value("line_endings", ""), "crlf");
    EXPECT_EQ(read["lines"], 3);
    EXPECT_EQ(read["content_hash"], FileStateTracker::hashContent(original).substr(0, 12));

    json ranged = FileIOTools::fileRead().callback({{"path", path}, {"start_line", 2}, {"end_line", 2}});
    EXPECT_EQ(ranged.value("content", ""), "host = local") << ranged.dump();

    json edit = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "host = local\nport = 8080"}, {"new_string", "host = remote\nport = 9090\ntls = on"}});
    ASSERT_FALSE(edit.contains("error")) << edit.dump();
    EXPECT_EQ(edit.value("line_endings", ""), "crlf");
    const std::string after = readFile(path);
    EXPECT_EQ(after, "[server]\r\nhost = remote\r\nport = 9090\r\ntls = on\r\n");
    EXPECT_EQ(after.find("\r\r"), std::string::npos);
    EXPECT_EQ(edit["content_hash"], FileStateTracker::hashContent(after).substr(0, 12));

    json again = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", "tls = on"}, {"new_string", "tls = off"}});
    ASSERT_FALSE(again.contains("error")) << "an edit after an edit is not stale: " << again.dump();
    EXPECT_EQ(readFile(path), "[server]\r\nhost = remote\r\nport = 9090\r\ntls = off\r\n");
}

TEST_F(FileToolsHardeningTest, CrlfFile_AnEditGivenInCrlfWritesTheSameBytes) {
    const std::string original = "alpha\r\nbeta\r\ngamma";
    std::string lfPath = writeFile("lf_args.txt", original);
    std::string crlfPath = writeFile("crlf_args.txt", original);

    json lf = FileIOTools::fileEdit().callback(
        {{"path", lfPath}, {"old_string", "alpha\nbeta"}, {"new_string", "one\ntwo"}});
    json crlf = FileIOTools::fileEdit().callback(
        {{"path", crlfPath}, {"old_string", "alpha\r\nbeta"}, {"new_string", "one\r\ntwo"}});
    ASSERT_FALSE(lf.contains("error")) << lf.dump();
    ASSERT_FALSE(crlf.contains("error")) << crlf.dump();
    EXPECT_EQ(readFile(lfPath), "one\r\ntwo\r\ngamma") << "no final newline before, none after";
    EXPECT_EQ(readFile(crlfPath), readFile(lfPath));
}

TEST_F(FileToolsHardeningTest, CrlfFile_EditErrorsShowLfText) {
    std::string path = writeFile("hints.txt", "one\r\ntwo\r\none\r\n");

    json missing = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", "three"}, {"new_string", "x"}});
    ASSERT_TRUE(missing.contains("error"));
    EXPECT_EQ(missing.value("current_content", ""), "one\ntwo\none") << missing.dump();

    json ambiguous = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", "one\n"}, {"new_string", "x\n"}});
    ASSERT_TRUE(ambiguous.value("ambiguous", false)) << ambiguous.dump();
    EXPECT_EQ(ambiguous["match_lines"], (json::array({1, 3})));
    EXPECT_EQ(ambiguous.value("current_content", ""), "one\ntwo\none");
    EXPECT_EQ(readFile(path), "one\r\ntwo\r\none\r\n");
}

TEST_F(FileToolsHardeningTest, CrlfFile_WriteKeepsCrlfAndNeverDoublesIt) {
    std::string path = writeFile("notes.txt", "old\r\ntext\r\n");

    json lf = FileIOTools::fileWrite().callback({{"path", path}, {"content", "new\ntext\nhere\n"}});
    ASSERT_FALSE(lf.contains("error")) << lf.dump();
    EXPECT_EQ(lf.value("line_endings", ""), "crlf");
    std::string after = readFile(path);
    EXPECT_EQ(after, "new\r\ntext\r\nhere\r\n");
    EXPECT_EQ(lf["bytes_written"], static_cast<int>(after.size()));
    EXPECT_EQ(lf["content_hash"], FileStateTracker::hashContent(after).substr(0, 12));

    const std::string given = "a\r\nb\r\nno newline at the end";
    json crlf = FileIOTools::fileWrite().callback({{"path", path}, {"content", given}});
    ASSERT_FALSE(crlf.contains("error")) << "a write after a write is not stale: " << crlf.dump();
    EXPECT_FALSE(crlf.contains("line_endings"));
    after = readFile(path);
    EXPECT_EQ(after, given);
    EXPECT_EQ(after.find("\r\r\n"), std::string::npos);

    std::string fresh = (tempDir_ / "fresh.txt").string();
    ASSERT_FALSE(FileIOTools::fileWrite().callback({{"path", fresh}, {"content", "a\nb\n"}}).contains("error"));
    EXPECT_EQ(readFile(fresh), "a\nb\n");
}

TEST_F(FileToolsHardeningTest, LfFile_IsLeftByteForByteAlone) {
    std::string path = writeFile("unix.txt", "alpha\nbeta\ngamma\n");

    json read = FileIOTools::fileRead().callback({{"path", path}});
    ASSERT_FALSE(read.contains("error"));
    EXPECT_EQ(read.value("content", ""), "alpha\nbeta\ngamma");
    EXPECT_FALSE(read.contains("line_endings"));

    json edit = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "alpha\r\nbeta"}, {"new_string", "one\r\ntwo"}});
    ASSERT_FALSE(edit.contains("error")) << edit.dump();
    EXPECT_FALSE(edit.contains("line_endings"));
    EXPECT_EQ(readFile(path), "one\ntwo\ngamma\n");

    json write = FileIOTools::fileWrite().callback({{"path", path}, {"content", "x\ny\n"}});
    ASSERT_FALSE(write.contains("error")) << write.dump();
    EXPECT_FALSE(write.contains("line_endings"));
    EXPECT_EQ(readFile(path), "x\ny\n");
}

TEST_F(FileToolsHardeningTest, MixedEndings_AnExactEditTouchesNothingElse) {
    std::string path = writeFile("mixed.txt", "one\r\ntwo\nthree\r\nfour\rfive\n");

    json edit = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", "two\nthree\r\n"}, {"new_string", "2\n3\r\n"}});
    ASSERT_FALSE(edit.contains("error")) << edit.dump();
    EXPECT_EQ(readFile(path), "one\r\n2\n3\r\nfour\rfive\n");

    json word = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", "one"}, {"new_string", "uno"}});
    ASSERT_FALSE(word.contains("error")) << word.dump();
    EXPECT_EQ(readFile(path), "uno\r\n2\n3\r\nfour\rfive\n");
}

TEST_F(FileToolsHardeningTest, FileRead_HashAnchorsTheBytesItShowed) {
    // One pass over the file: the hash must be of exactly the content
    // returned, never of a second, later read.
    const std::string body = "alpha\nbeta\ngamma\n";
    std::string path = writeFile("anchor.txt", body);

    json read = FileIOTools::fileRead().callback({{"path", path}});
    ASSERT_FALSE(read.contains("error"));
    EXPECT_EQ(read["content_hash"].get<std::string>(),
              FileStateTracker::hashContent(body).substr(0, 12));
}

TEST_F(FileToolsHardeningTest, FileRead_LineCountsAndRanges) {
    EXPECT_EQ(FileIOTools::fileRead()
                  .callback({{"path", writeFile("nl.txt", "a\nb\n")}})["lines"],
              2);
    EXPECT_EQ(FileIOTools::fileRead()
                  .callback({{"path", writeFile("nonl.txt", "a\nb")}})["lines"],
              2);
    EXPECT_EQ(FileIOTools::fileRead()
                  .callback({{"path", writeFile("empty.txt", "")}})["lines"],
              0);

    json blanks = FileIOTools::fileRead().callback(
        {{"path", writeFile("blanks.txt", "AAA\n\nBBB\n")}});
    EXPECT_EQ(blanks["content"].get<std::string>(), "AAA\n\nBBB");
}

TEST_F(FileToolsHardeningTest, FileWrite_RecreationIsReported) {
    std::string path = writeFile("resurrect.txt", "v1\n");
    FileIOTools::fileRead().callback({{"path", path}});
    std::error_code ec;
    fs::remove(path, ec);

    json result = FileIOTools::fileWrite().callback(
        {{"path", path}, {"content", "back\n"}});

    ASSERT_FALSE(result.contains("error"));
    EXPECT_TRUE(result.value("recreated", false));

    // An ordinary create says nothing about recreation.
    json plain = FileIOTools::fileWrite().callback(
        {{"path", (tempDir_ / "brand_new.txt").string()}, {"content", "x\n"}});
    EXPECT_FALSE(plain.contains("recreated"));
}

TEST_F(FileToolsHardeningTest, FileSearch_HonorsNestedGitignoreFiles) {
    // .gitignore files below the search root govern their own subtree only.
    fs::create_directories(tempDir_ / ".git");
    writeFile(".gitignore", "*.log\n");
    writeFile("pkg/.gitignore", "generated/\n");
    writeFile("pkg/src/main.ts", "export {};\n");
    writeFile("pkg/generated/api.ts", "// generated\n");
    writeFile("other/generated/keep.ts", "// a sibling, not governed\n");

    json result = FileIOTools::fileSearch().callback(
        {{"pattern", "*.ts"}, {"path", tempDir_.string()}});

    ASSERT_FALSE(result.contains("error"));
    EXPECT_EQ(result["total"], 2);
    for (const auto& match : result["matches"]) {
        EXPECT_EQ(match["path"].get<std::string>().find("pkg/generated"),
                  std::string::npos);
    }
}

TEST_F(FileToolsHardeningTest, FileSearch_GitDirectoryIsNotCountedAsAnIgnoreSkip) {
    // The counter exists to explain a thin result set; counting the always
    // pruned .git would make it non-zero on every repository.
    fs::create_directories(tempDir_ / ".git");
    writeFile("src/a.ts", "x\n");

    json result = FileIOTools::fileSearch().callback(
        {{"pattern", "*.ts"}, {"path", tempDir_.string()}});

    EXPECT_EQ(result["total"], 1);
    EXPECT_EQ(result["ignored_skipped"], 0);
}

TEST_F(FileToolsHardeningTest, FileSearch_OversizedPatternIsRejected) {
    json result = FileIOTools::fileSearch().callback(
        {{"pattern", std::string(600, '*')}, {"path", tempDir_.string()}});

    ASSERT_TRUE(result.contains("error"));
    EXPECT_NE(result["error"].get<std::string>().find("limit is 512"),
              std::string::npos);
}

// ---------------------------------------------------------------------------
// Non-ASCII names: a model writes paths in UTF-8, whatever the code page
// ---------------------------------------------------------------------------

TEST_F(FileToolsTest, NonAsciiNamesAreReadAndWrittenAsUtf8) {
    const std::string name = "r\xc3\xa9sum\xc3\xa9-\xe6\x97\xa5\xe6\x9c\xac.txt";
    const fs::path onDisk = tempDir_ / fs::u8path("docs \xc3\xb1") / fs::u8path(name);
    const std::string path = onDisk.u8string();
    const std::string cafe = "caf\xc3\xa9";

    json written = FileIOTools::fileWrite().callback({{"path", path}, {"content", cafe + " au lait\n"}});
    ASSERT_FALSE(written.contains("error")) << written.dump();
    ASSERT_TRUE(fs::exists(onDisk)) << "the file carries the name the model gave";
    size_t entries = 0;
    for (const auto& e : fs::directory_iterator(onDisk.parent_path())) {
        ++entries;
        EXPECT_EQ(e.path().filename().u8string(), name);
    }
    EXPECT_EQ(entries, 1u) << "and no second, mis-spelled copy";

    json read = FileIOTools::fileRead().callback({{"path", path}});
    ASSERT_FALSE(read.contains("error")) << read.dump();
    EXPECT_NE(read["content"].get<std::string>().find(cafe), std::string::npos);
    EXPECT_EQ(read["path"], path);

    json edited = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", cafe}, {"new_string", "tea"}});
    ASSERT_FALSE(edited.contains("error")) << edited.dump();
    std::ifstream in(onDisk, std::ios::binary);
    std::ostringstream now;
    now << in.rdbuf();
    EXPECT_EQ(now.str(), "tea au lait\n");

    for (const json& args : {json{{"pattern", "*.txt"}, {"path", tempDir_.u8string()}},
                             json{{"pattern", "*.txt"}, {"path", tempDir_.u8string()}, {"content_pattern", "tea"}}}) {
        json found = FileIOTools::fileSearch().callback(args);
        ASSERT_FALSE(found.contains("error")) << found.dump();
        ASSERT_EQ(found["matches"].size(), 1u) << found.dump();
        const std::string match = found["matches"][0]["path"];
        EXPECT_EQ(fs::u8path(match).filename().u8string(), name);
        EXPECT_NO_THROW(found.dump()) << "the result is valid UTF-8 JSON";
    }
}

TEST_F(FileToolsTest, FileSearch_DoesNotLeaveTheFolderThroughALink) {
    const fs::path outside = fs::temp_directory_path() / testsupport::perProcess("gaia_file_tools_outside");
    std::error_code ec;
    fs::remove_all(outside, ec);
    fs::create_directories(outside);
    {
        std::ofstream secret(outside / "private.txt", std::ios::binary);
        secret << "ORCHID\n";
    }
    writeFile("inside.txt", "ORCHID\n");
    const fs::path link = tempDir_ / "linked";
#ifdef _WIN32
    // A junction, which needs no privilege and is not reported as a symlink.
    const std::string make = "cmd /c mklink /J \"" + link.string() + "\" \"" + outside.string() + "\" >nul";
    ASSERT_EQ(std::system(make.c_str()), 0) << make;
#else
    fs::create_directory_symlink(outside, link);
    fs::create_symlink(outside / "private.txt", tempDir_ / "alias.txt");
#endif

    for (const json& args : {json{{"pattern", "*"}, {"path", tempDir_.u8string()}},
                             json{{"pattern", "*"}, {"path", tempDir_.u8string()}, {"content_pattern", "ORCHID"}}}) {
        json found = FileIOTools::fileSearch().callback(args);
        ASSERT_FALSE(found.contains("error")) << found.dump();
        ASSERT_EQ(found["matches"].size(), 1u) << found.dump();
        const std::string match = found["matches"][0]["path"];
        EXPECT_EQ(fs::u8path(match).filename().u8string(), "inside.txt");
    }

    // The link first, so cleaning up cannot reach through it.
    fs::remove(link, ec);
    fs::remove_all(outside, ec);
}

// Junctions need no privilege, so on Windows this runs everywhere rather than skipping.
TEST_F(FileToolsTest, FileSearch_DoesNotWalkIntoAFolderLinkOutOrBackIn) {
    const fs::path outside = fs::temp_directory_path() / testsupport::perProcess("gaia_file_tools_far");
    std::error_code ec;
    fs::remove_all(outside, ec);
    fs::create_directories(outside / "deeper");
    std::ofstream(outside / "deeper" / "beyond.txt", std::ios::binary) << "ORCHID\n";
    writeFile("inside.txt", "ORCHID\n");
    fs::create_directories(tempDir_ / "sub");
    const fs::path out = tempDir_ / "sub" / "far";
    const fs::path back = tempDir_ / "sub" / "circular";
    for (const auto& [link, target] : {std::pair{out, outside}, std::pair{back, tempDir_}}) {
#ifdef _WIN32
        const std::string make = "cmd /c mklink /J \"" + link.string() + "\" \"" + target.string() + "\" >nul";
        ASSERT_EQ(std::system(make.c_str()), 0) << make;
#else
        fs::create_directory_symlink(target, link, ec);
        ASSERT_FALSE(ec) << ec.message();
#endif
    }
    testsupport::EnvGuard home("HOME"), profile("USERPROFILE");
    home.set((out / "deeper").u8string());
    profile.set((out / "deeper").u8string());
    for (const json& args : {json{{"pattern", "*.txt"}, {"path", tempDir_.u8string()}},
                             json{{"pattern", "**/*.txt"}, {"path", tempDir_.u8string()}},
                             json{{"pattern", "*"}, {"path", tempDir_.u8string()}, {"content_pattern", "ORCHID"}}}) {
        json found = FileIOTools::fileSearch().callback(args);
        ASSERT_FALSE(found.contains("error")) << found.dump();
        ASSERT_EQ(found["matches"].size(), 1u) << found.dump();
        EXPECT_EQ(fs::u8path(found["matches"][0]["path"].get<std::string>()).filename().u8string(), "inside.txt");
        EXPECT_EQ(found.dump().find("beyond"), std::string::npos) << found.dump();
        EXPECT_EQ(found.dump().find("circular"), std::string::npos) << found.dump();
    }
    // The links first, so cleaning up cannot reach through them.
    fs::remove(out, ec);
    fs::remove(back, ec);
    fs::remove_all(outside, ec);
}

namespace {
json largestIn(const fs::path& dir, const std::string& pattern = "*") {
    return FileIOTools::fileSearch().callback({{"pattern", pattern}, {"path", dir.u8string()}, {"largest", true}});
}

// The names of a result's rows, largest first.
std::vector<std::string> rowNames(const json& rows) {
    std::vector<std::string> names;
    for (const auto& row : rows) names.push_back(fs::u8path(row["path"].get<std::string>()).filename().u8string());
    return names;
}
}  // namespace

TEST_F(FileToolsTest, Largest_AddsUpEveryFolderIgnoredOnesIncluded) {
    writeFile(".gitignore", "node_modules/\n");
    writeFile("app/node_modules/dep/big.bin", std::string(3000000, 'x'));
    writeFile("app/src/main.cpp", std::string(500000, 'x'));
    writeFile("app/src/deep/more.cpp", std::string(400000, 'x'));
    std::ofstream(tempDir_ / fs::u8path("\xE5\x86\x99\xE7\x9C\x9F.mp4"), std::ios::binary) << std::string(2000000, 'x');

    const json all = largestIn(tempDir_);
    ASSERT_FALSE(all.contains("error")) << all.dump();
    EXPECT_EQ(all["files"], 5) << all.dump();
    EXPECT_FALSE(all.contains("incomplete")) << all.dump();
    EXPECT_EQ(rowNames(all["largest_files"]),
              (std::vector<std::string>{"big.bin", "\xE5\x86\x99\xE7\x9C\x9F.mp4", "main.cpp", "more.cpp", ".gitignore"}));
    // node_modules is all "dep", so only "dep" is listed.
    EXPECT_EQ(rowNames(all["largest_folders"]), (std::vector<std::string>{"app", "dep", "src", "deep"})) << all.dump();
    EXPECT_EQ(all["largest_folders"][0]["size"], "3.72 MB") << "a folder counts what is below it";
    EXPECT_EQ(all["largest_folders"][0]["files"], 3) << all.dump();
    // Else the model asks the shell how full the drive is, which costs the user a card.
    const std::string drive = all.value("drive", "");
    EXPECT_NE(drive.find(" used, "), std::string::npos) << all.dump();
    EXPECT_NE(drive.find(" free of "), std::string::npos) << all.dump();
    EXPECT_EQ(all["note"].get<std::string>().rfind("Largest first.", 0), 0u) << all.dump();
    // Else the model lists the folder again to look for them.
    EXPECT_NE(all["note"].get<std::string>().find("Hidden files are counted."), std::string::npos) << all.dump();
    EXPECT_EQ(all["largest_folders"][1]["files"], 1) << all.dump();
    EXPECT_FALSE(all["largest_files"][0].contains("files")) << all.dump();
    EXPECT_EQ(toolResultPreview("file_search", all).rfind("Added up 5 files: ", 0), 0u);

    const json videos = largestIn(tempDir_, "**/*.mp4");
    EXPECT_EQ(videos["files"], 1) << videos.dump();
    EXPECT_TRUE(largestIn(tempDir_, "app/*.cpp").contains("error")) << "a folder in the pattern would be ignored silently";
    EXPECT_TRUE(FileIOTools::fileSearch()
                    .callback({{"pattern", "*"}, {"path", tempDir_.u8string()}, {"largest", true}, {"recent_days", 7}})
                    .contains("error")) << "recent_days would be ignored silently";
}

TEST_F(FileToolsTest, Largest_RejectsASingleFileBeforeSearchingItsContents) {
    const std::string file = writeFile("notes.txt", "line that should not be read");
    const auto search = FileIOTools::fileSearch().callback;
    for (const auto& pattern : {file, std::string("*")}) {
        const auto found = search({{"pattern", pattern}, {"path", tempDir_.u8string()}, {"largest", true},
                                   {"content_pattern", "line"}});
        EXPECT_TRUE(found.contains("error")) << found;
        EXPECT_FALSE(found.contains("matches")) << found;
    }
    EXPECT_TRUE(search({{"pattern", file}, {"largest", true}}).contains("error"));
    EXPECT_EQ(search({{"pattern", file}, {"content_pattern", "line"}}).at("total"), 1);
}

TEST_F(FileToolsTest, Largest_NeverFollowsAFolderLinkOutOrBackIn) {
    const fs::path outside = fs::temp_directory_path() / testsupport::perProcess("gaia_file_tools_far");
    std::error_code ec;
    fs::create_directories(outside);
    std::ofstream(outside / "beyond.bin", std::ios::binary) << std::string(900000, 'x');
    writeFile("sub/inside.bin", std::string(1000, 'x'));
    const fs::path out = tempDir_ / "sub" / "far", back = tempDir_ / "sub" / "circular";
    for (const auto& [link, target] : {std::pair{out, outside}, std::pair{back, tempDir_}}) {
#ifdef _WIN32
        const std::string make = "cmd /c mklink /J \"" + link.string() + "\" \"" + target.string() + "\" >nul";
        ASSERT_EQ(std::system(make.c_str()), 0) << make;
#else
        fs::create_directory_symlink(target, link, ec);
        ASSERT_FALSE(ec) << ec.message();
#endif
    }
    const json found = largestIn(tempDir_);
    EXPECT_EQ(found["files"], 1) << found.dump();
    EXPECT_EQ(rowNames(found["largest_files"]), std::vector<std::string>{"inside.bin"}) << found.dump();
    EXPECT_NE(found.value("note", "").find("Symbolic links, junctions and other drives are skipped"), std::string::npos);
    EXPECT_FALSE(found.contains("incomplete")) << found.dump();
    fs::remove(out, ec);
    fs::remove(back, ec);
    fs::remove_all(outside, ec);
}

TEST_F(FileToolsTest, Largest_ReadsFoldersPastTheUsualPathLength) {
#ifdef _WIN32
    const fs::path top = L"\\\\?\\" + fs::canonical(tempDir_).make_preferred().wstring();
#else
    const fs::path top = tempDir_;
#endif
    // One at a time: MinGW's create_directories and remove_all misread a \\?\ path.
    std::vector<fs::path> made = {top / "nested"};
    for (int i = 0; i < 60; ++i) made.push_back(made.back() / ("folder" + std::to_string(i)));
    for (const auto& dir : made) ASSERT_TRUE(fs::create_directory(dir));
    std::ofstream(made.back() / "bottom.bin", std::ios::binary) << std::string(5000, 'x');
    const json found = largestIn(tempDir_);
    EXPECT_EQ(found["files"], 1) << found.dump();
    ASSERT_EQ(rowNames(found["largest_folders"]), std::vector<std::string>{"folder59"}) << found.dump();
    EXPECT_EQ(found["largest_folders"][0]["path"].get<std::string>().find("\\\\?"), std::string::npos) << found.dump();
    fs::remove(made.back() / "bottom.bin");
    for (auto dir = made.rbegin(); dir != made.rend(); ++dir) fs::remove(*dir);
}

TEST_F(FileToolsTest, Largest_AFolderItCannotOpenIsNamedNotSkippedSilently) {
    writeFile("project/open.txt", std::string(32768, 'x'));
    writeFile("project/locked/hidden.txt", "x");
    const fs::path locked = tempDir_ / "project" / "locked";
#ifdef _WIN32
    const std::string acl = "icacls \"" + locked.string() + "\" ";
    ASSERT_EQ(std::system((acl + "/deny *S-1-1-0:(RD) >nul").c_str()), 0);
#else
    if (geteuid() == 0) GTEST_SKIP() << "root opens every folder";
    fs::permissions(locked, fs::perms::none);
#endif
    const json found = largestIn(tempDir_);
#ifdef _WIN32
    ASSERT_EQ(std::system((acl + "/remove:d *S-1-1-0 >nul").c_str()), 0);
#else
    fs::permissions(locked, fs::perms::owner_all);
#endif
    EXPECT_EQ(found["files"], 1) << found.dump();
    EXPECT_TRUE(found.value("incomplete", false)) << found;
    EXPECT_EQ(found.value("unreadable_folders", 0), 1) << found;
    EXPECT_EQ(rowNames(found["not_fully_read"]), std::vector<std::string>{"project"}) << found;
    ASSERT_EQ(found["largest_folders"].size(), 1u) << found;
    EXPECT_TRUE(found["largest_folders"][0].value("at_least", false)) << found;
    EXPECT_EQ(found.value("note", "").find("ran out of time"), std::string::npos) << found;
    EXPECT_NE(toolResultPreview("file_search", found).find("so far"), std::string::npos);
    EXPECT_NE(found["note"].get<std::string>().find("1 folder(s) could not be opened: "), std::string::npos) << found.dump();
    EXPECT_NE(found["note"].get<std::string>().find("locked"), std::string::npos) << found.dump();
}

#ifndef _WIN32
TEST_F(FileToolsTest, Largest_ReadingNamesWithoutTheirSizesIsIncomplete) {
    if (geteuid() == 0) GTEST_SKIP() << "root can inspect files without directory search permission";
    writeFile("names/hidden.txt", "x");
    const fs::path names = tempDir_ / "names";
    fs::permissions(names, fs::perms::owner_read);
    const json found = largestIn(tempDir_);
    fs::permissions(names, fs::perms::owner_all);
    EXPECT_TRUE(found.value("incomplete", false)) << found;
    EXPECT_EQ(found.value("metadata_unavailable", 0), 1) << found;
    EXPECT_EQ(rowNames(found["not_fully_read"]), std::vector<std::string>{"names"}) << found;
    EXPECT_EQ(found.value("note", "").find("ran out of time"), std::string::npos) << found;
}
#endif

TEST_F(FileToolsTest, Largest_StoppedOrOutOfTimeSaysWhatItDidNotReach) {
    for (int i = 0; i < 3000; ++i) writeFile("flat/f" + std::to_string(i), "xxxxxxxxxx");
    writeFile("small/a.bin", std::string(200000, 'x'));
    json cut;
    {
        int checks = 0;
        const CommandCancelScope stop([&checks] { return ++checks > 5; });
        cut = largestIn(tempDir_);
    }
    EXPECT_TRUE(cut.value("incomplete", false)) << cut.dump();
    EXPECT_LT(cut.value("files", 0), 3001) << cut.dump();
    const std::string note = cut.value("note", "");
    EXPECT_NE(note.find("PARTIAL: the scan was stopped"), std::string::npos) << note;
    EXPECT_NE(cut["not_fully_read"].dump().find("flat"), std::string::npos) << cut.dump();
    for (const auto& row : cut["largest_folders"]) {
        if (fs::u8path(row["path"].get<std::string>()).filename() == "flat") EXPECT_TRUE(row.value("at_least", false));
    }
    const json noTime = FileIOTools::fileSearch(std::chrono::milliseconds(0))
                            .callback({{"pattern", "*"}, {"path", tempDir_.u8string()}, {"largest", true}});
    EXPECT_NE(noTime.value("note", "").find("ran out of time"), std::string::npos) << noTime.dump();
    EXPECT_EQ(largestIn(tempDir_)["files"], 3001);
}

// A real drive's largest folder went unmentioned: a neighbour's many small files used up the time.
TEST_F(FileToolsTest, Largest_ManySmallFilesDoNotHideALargerNeighbour) {
    for (int a = 0; a < 20; ++a) {
        for (int b = 0; b < 20; ++b) {
            writeFile("many/m" + std::to_string(a) + "/n" + std::to_string(b) + "/d/e/f.txt", "xxxxxxxxxx");
        }
    }
    writeFile("home/me/apps/data/models/large.bin", std::string(300000, 'x'));
    const auto cutAfter = [&](int most) {
        int checks = 0;
        const CommandCancelScope stop([&] { return ++checks > most; });
        return largestIn(tempDir_);
    };
    const json cut = cutAfter(100);
    EXPECT_TRUE(cut.value("incomplete", false)) << cut.dump();
    ASSERT_FALSE(cut["largest_files"].empty()) << cut.dump();
    EXPECT_EQ(rowNames(cut["largest_files"]).front(), "large.bin") << cut.dump();
    EXPECT_EQ(rowNames(cut["not_fully_read"]), std::vector<std::string>{"many"}) << cut.dump();
    // Cut before it got that far, it still names the folder that may be the largest.
    const json early = cutAfter(5);
    const auto unread = rowNames(early["not_fully_read"]);
    EXPECT_NE(std::find(unread.begin(), unread.end(), "home"), unread.end()) << early.dump();
    EXPECT_NE(early.value("note", "").find("never the largest"), std::string::npos) << early.dump();
}

TEST_F(FileToolsTest, Largest_AnotherDriveIsNamedNotCounted) {
    writeFile("mnt/backup/big.bin", std::string(300000, 'x'));
    writeFile("mnt/notes.txt", std::string(2 * 1024 * 1024, 'x'));
    const auto scan = [&](const std::function<bool(const fs::path&)>& otherDrive) {
        return gaia::diskUsage(fs::canonical(tempDir_), "*", FileIOTools::kDiskUsageTimeLimit, 5, otherDrive);
    };
    const json found = scan([](const fs::path& folder) { return folder.filename() == "backup"; });
    EXPECT_EQ(found["size"], "2.00 MB") << found.dump();
    EXPECT_EQ(rowNames(found["largest_files"]), std::vector<std::string>{"notes.txt"});
    const std::string note = found["note"], named = (fs::canonical(tempDir_) / "mnt" / "backup").u8string();
    EXPECT_NE(note.find("Folders on other drives, to scan by themselves: " + named + "."), std::string::npos) << note;
    EXPECT_FALSE(found.contains("incomplete")) << found.dump();
    // Asked for by itself, it is counted.
    EXPECT_EQ(scan({})["files"], 2);
    EXPECT_EQ(scan({})["note"].get<std::string>().find("Folders on other drives"), std::string::npos);
}

TEST_F(FileToolsTest, Largest_DrivesPastTheNamedOnesAreCounted) {
    for (int i = 0; i < 11; ++i) writeFile("mnt/disk" + std::to_string(i) + "/a.bin", "x");
    const json found = gaia::diskUsage(fs::canonical(tempDir_), "*", FileIOTools::kDiskUsageTimeLimit, 5,
                                       [](const fs::path& folder) { return folder.filename().u8string().rfind("disk", 0) == 0; });
    EXPECT_NE(found["note"].get<std::string>().find(", and 3 more."), std::string::npos) << found.dump();
}

// Cameras write .MP4: leaving those out would be a wrong answer that looks complete.
TEST_F(FileToolsTest, Largest_ANamePatternIgnoresCase) {
    writeFile("dcim/GX010042.MP4", std::string(2 * 1024 * 1024, 'x'));
    writeFile("small.mp4", "x");
    writeFile("notes.txt", "x");
    const json found = gaia::diskUsage(fs::canonical(tempDir_), "*.mp4", FileIOTools::kDiskUsageTimeLimit, 5);
    EXPECT_EQ(found["files"], 2) << found.dump();
    EXPECT_EQ(rowNames(found["largest_files"]), (std::vector<std::string>{"GX010042.MP4", "small.mp4"})) << found.dump();
}

#ifdef __linux__
// A real one, which holds nothing on a disk.
TEST_F(FileToolsTest, Largest_ProcIsNeitherCountedNorNamed) {
    const json found = gaia::diskUsage("/", "*", std::chrono::seconds(2), 15);
    EXPECT_EQ(found.dump().find("\"/proc"), std::string::npos) << found.dump();
    EXPECT_EQ(found["note"].get<std::string>().find(" /proc"), std::string::npos) << found.dump();
}
#endif

TEST_F(FileToolsTest, Largest_AFileWithTwoNamesIsCountedOnce) {
    const std::string first = writeFile("a/model.bin", std::string(1024 * 1024, 'x'));
    fs::create_directories(tempDir_ / "b");
    fs::create_hard_link(fs::u8path(first), tempDir_ / "b" / "same.bin");
    writeFile("c/copy.bin", std::string(1024 * 1024, 'x'));
    const json found = largestIn(tempDir_);
    EXPECT_EQ(found["size"], "2.00 MB") << found.dump();
    EXPECT_EQ(found["files"], 3) << found.dump();
    EXPECT_EQ(found["largest_files"].size(), 2u) << found.dump();
    EXPECT_NE(found.value("note", "").find("Each hard link counts as a file"), std::string::npos);
    EXPECT_NE(found.value("note", "").find("the size of a hard-linked file is counted once"), std::string::npos);
}

TEST_F(FileToolsTest, Largest_HardLinksBelowAndAt64KiBAreAlsoCountedOnce) {
    for (const auto bytes : {32768, 65535, 65536}) {
        SCOPED_TRACE(bytes);
        const auto dir = tempDir_ / std::to_string(bytes);
        fs::create_directories(dir);
        std::ofstream(dir / "a.bin", std::ios::binary) << std::string(bytes, 'x');
        fs::create_hard_link(dir / "a.bin", dir / "b.bin");
        const auto found = largestIn(dir);
        EXPECT_EQ(found["size"], bytes == 32768 ? "0.03 MB" : "0.06 MB") << found;
        EXPECT_EQ(found["files"], 2) << found;
        EXPECT_EQ(found["largest_files"].size(), 1u) << found;
    }
}

TEST_F(FileToolsTest, Largest_ZeroRowsStillReturnsTheTotal) {
    writeFile("sample.bin", std::string(32768, 'x'));
    const auto total = gaia::diskUsage(fs::canonical(tempDir_), "*", FileIOTools::kDiskUsageTimeLimit, 0);
    EXPECT_EQ(total["size"], "0.03 MB") << total;
    EXPECT_TRUE(total["largest_files"].empty()) << total;
    EXPECT_TRUE(total["largest_folders"].empty()) << total;
}

// Past a few thousand entries several readers share the work: nothing is missed or counted twice.
TEST_F(FileToolsTest, Largest_ManyReadersCountEveryFileOnce) {
    std::vector<size_t> expected(12);
    size_t files = 0;
    for (size_t a = 0; a < expected.size(); ++a) {
        for (size_t b = 0; b < 10; ++b) {
            for (size_t c = 0; c < 60; ++c, ++files) {
                const size_t bytes = 100 * (a + 1) + c;
                writeFile("d" + std::to_string(a) + "/s" + std::to_string(b) + "/t" + std::to_string(c % 7) + "/f" +
                              std::to_string(c), std::string(bytes, 'x'));
                expected[a] += bytes;
            }
        }
    }
    writeFile("d3/s4/t2/models/large.bin", std::string(5000000, 'x'));
    const json found = largestIn(tempDir_);
    EXPECT_FALSE(found.contains("incomplete")) << found.dump();
    EXPECT_EQ(found["files"], files + 1) << found.dump();
    size_t total = 5000000;
    for (const size_t bytes : expected) total += bytes;
    char size[40];
    std::snprintf(size, sizeof size, "%.2f MB", static_cast<double>(total) / (1024.0 * 1024.0));
    EXPECT_EQ(found["size"], size);
    EXPECT_EQ(rowNames(found["largest_files"]).front(), "large.bin");
    // All of its branch, from d3 down, is that one file.
    std::snprintf(size, sizeof size, "%.2f MB", static_cast<double>(expected[11]) / (1024.0 * 1024.0));
    const auto d11 = std::find_if(found["largest_folders"].begin(), found["largest_folders"].end(), [](const json& row) {
        return fs::u8path(row["path"].get<std::string>()).filename() == "d11";
    });
    ASSERT_NE(d11, found["largest_folders"].end()) << found.dump();
    EXPECT_EQ((*d11)["size"], size);
}

#ifdef _WIN32
// What OneDrive leaves in place of a file it keeps only in the cloud.
TEST_F(FileToolsTest, Largest_AFileOnlyTheCloudHoldsTakesNoSpaceHere) {
    const std::string cloud = writeFile("cloud.mp4", std::string(700000, 'x'));
    writeFile("local.bin", std::string(32768, 'x'));
    ASSERT_TRUE(SetFileAttributesA(cloud.c_str(), FILE_ATTRIBUTE_OFFLINE));
    const json found = largestIn(tempDir_);
    EXPECT_EQ(found["files"], 2) << found;
    EXPECT_EQ(found["size"], "0.03 MB") << found;
    EXPECT_NE(found.value("note", "").find("offline files count toward the file total but add no bytes"), std::string::npos);
    EXPECT_EQ(rowNames(found["largest_files"]), std::vector<std::string>{"local.bin"}) << found.dump();
}
#endif

TEST_F(FileToolsTest, FileWrite_ReplacesTheFileWholeAndLeavesNoTemporaryFile) {
    const std::string path = writeFile("keep.sh", "old\n");
#ifndef _WIN32
    fs::permissions(path, fs::perms::owner_all);
#endif
    ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", path}}).contains("error"));

    json written = FileIOTools::fileWrite().callback({{"path", path}, {"content", "new\n"}});
    ASSERT_FALSE(written.contains("error")) << written.dump();
    json edited = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", "new"}, {"new_string", "newer"}});
    ASSERT_FALSE(edited.contains("error")) << edited.dump();

    EXPECT_EQ(readFile(path), "newer\n");
    size_t entries = 0;
    for (const auto& e : fs::directory_iterator(tempDir_)) {
        ++entries;
        EXPECT_EQ(e.path().filename().string(), "keep.sh");
    }
    EXPECT_EQ(entries, 1u);
#ifndef _WIN32
    EXPECT_NE(fs::status(path).permissions() & fs::perms::owner_exec, fs::perms::none)
        << "an edited script stays executable";
#endif
}

TEST_F(FileToolsTest, FileRead_RefusesFoldersAndDeviceNames) {
    json folder = FileIOTools::fileRead().callback({{"path", tempDir_.string()}});
    ASSERT_TRUE(folder.contains("error")) << folder.dump();
    EXPECT_NE(folder["error"].get<std::string>().find("is a folder"), std::string::npos) << folder.dump();
#ifdef _WIN32
    for (const char* name : {"NUL", "con", "COM1.txt", "aux.log", "lpt9"}) {
        json device = FileIOTools::fileRead().callback({{"path", (tempDir_ / name).string()}});
        ASSERT_TRUE(device.contains("error")) << name;
        EXPECT_NE(device["error"].get<std::string>().find("Windows device"), std::string::npos) << device.dump();
    }
#endif
}

// ---------------------------------------------------------------------------
// credential files and masked secrets
// ---------------------------------------------------------------------------

TEST_F(FileToolsTest, FileRead_ACredentialFileIsRefusedByName) {
    const auto read = FileIOTools::fileRead().callback;
    const auto edit = FileIOTools::fileEdit().callback;
    for (const std::string name : {"server.KEY", "sub/id_rsa", ".git-credentials", ".vault-token", ".htpasswd"}) {
        const std::string path = writeFile(name, "DB_PASSWORD=hunter2\n");
        const json shown = read({{"path", path}});
        ASSERT_TRUE(shown.contains("error")) << name;
        EXPECT_NE(shown["error"].get<std::string>().find("holds credentials"), std::string::npos) << name;
        EXPECT_EQ(shown.dump().find("hunter2"), std::string::npos) << name;
        const json edited = edit({{"path", path}, {"old_string", "absent"}, {"new_string", "x"}});
        ASSERT_TRUE(edited.contains("error")) << name;
        EXPECT_EQ(edited.dump().find("hunter2"), std::string::npos) << name;
    }
    const std::string example = writeFile(".env.example", "DB_PASSWORD=\n");
    EXPECT_FALSE(read({{"path", example}}).contains("error"));
}

// The names answer most questions about such a file; the values never leave the PC.
TEST_F(FileToolsTest, FileRead_ASettingsFileWithSecretsShowsItsNamesOnly) {
    const auto read = FileIOTools::fileRead().callback;
    for (const std::string name : {".env", ".env.staging", ".env.backup", "secrets.yaml", "credentials", "kubeconfig",
                                   "prod.tfstate", "prod.tfstate.backup", ".dockercfg", "credentials.json"}) {
        const bool equals = name[0] == '.' && name != ".dockercfg";
        const std::string path = writeFile("s/" + name, equals ? "# note hunter2\nexport DB_PASSWORD=hunter2\nPORT=80\n"
                                                              : "# note hunter2\nDB_PASSWORD: hunter2\nPORT: 80\n");
        const json shown = read({{"path", path}});
        ASSERT_FALSE(shown.contains("error")) << name << shown.dump();
        const std::string text = shown["content"];
        EXPECT_NE(text.find("DB_PASSWORD"), std::string::npos) << name;
        EXPECT_NE(text.find("PORT"), std::string::npos) << name;
        EXPECT_EQ(shown.dump().find("hunter2"), std::string::npos) << name;
        EXPECT_EQ(text.find("80"), std::string::npos) << name;
        EXPECT_TRUE(shown.value("values_hidden", false)) << name;
        EXPECT_NE(shown["note"].get<std::string>().find("Tell the user"), std::string::npos) << name;
        EXPECT_TRUE(read({{"path", path}, {"metadata", true}}).contains("error")) << name;
        const json second = read({{"path", path}, {"start_line", 3}, {"end_line", 3}});
        EXPECT_EQ(second["content"].get<std::string>().rfind("PORT", 0), 0u) << name;
    }
    fs::create_directories(tempDir_ / "credentials");
    EXPECT_EQ(credentialFileReason((tempDir_ / "credentials").u8string()), "") << "a folder by that name";
    const std::string binary = writeFile("b/.env", std::string("A=\0hunter2\0", 11));
    const json refused = read({{"path", binary}});
    EXPECT_TRUE(refused.contains("error"));
    EXPECT_EQ(refused.dump().find("hunter2"), std::string::npos);
}

TEST_F(FileToolsTest, FileEdit_ASettingsFileWithSecretsKeepsTheValuesItHides) {
    const auto read = FileIOTools::fileRead().callback;
    const auto edit = FileIOTools::fileEdit().callback;
    const auto write = FileIOTools::fileWrite().callback;
    const std::string original = "# live\r\nDB_PASSWORD=hunter2\r\nPORT=80\r\nTOKEN=abc";
    const std::string path = writeFile(".env.staging", original);
    ASSERT_FALSE(read({{"path", path}}).contains("error"));

    // One value changed, its neighbour kept as shown.
    json r = edit({{"path", path},
                   {"old_string", "DB_PASSWORD=[hidden]\nPORT=[hidden]"},
                   {"new_string", "DB_PASSWORD=[hidden]\nPORT=8080\nDEBUG=1"}});
    ASSERT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(readFile(path), "# live\r\nDB_PASSWORD=hunter2\r\nPORT=8080\r\nDEBUG=1\r\nTOKEN=abc");

    // An added setting gets its own line though the file has no line break at its end.
    r = write({{"path", path}, {"content", "REGION=eu\n"}, {"append", true}});
    ASSERT_FALSE(r.contains("error")) << r.dump();
    const std::string after = readFile(path);
    EXPECT_NE(after.find("TOKEN=abc\r\nREGION=eu"), std::string::npos) << after;

    const auto refused = [&](const json& result) {
        EXPECT_TRUE(result.contains("error")) << result.dump();
        EXPECT_EQ(result.dump().find("hunter2"), std::string::npos) << result.dump();
        EXPECT_EQ(readFile(path), after);
    };
    refused(edit({{"path", path}, {"old_string", "PORT=[hidden]"}, {"new_string", "OTHER=[hidden]"}}));
    refused(edit({{"path", path}, {"old_string", "ABSENT=[hidden]"}, {"new_string", "X=1"}}));
    // A guess at a value can't be confirmed.
    refused(edit({{"path", path}, {"old_string", "DB_PASSWORD=hunter"}, {"new_string", "X=1"}}));
    refused(edit({{"path", path}, {"old_string", "TOKEN=abc"}, {"new_string", "X=1"}}));
    refused(write({{"path", path}, {"content", "PORT=1\n"}}));
    refused(write({{"path", path}, {"content", "X=[hidden]\n"}, {"append", true}}));

    r = edit({{"path", path}, {"old_string", "DEBUG=[hidden]\n"}, {"new_string", ""}});
    ASSERT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(readFile(path).find("DEBUG"), std::string::npos);

    std::ofstream(fs::u8path(path), std::ios::app) << "\nADDED=secret9";
    const json stale = edit({{"path", path}, {"old_string", "PORT=[hidden]"}, {"new_string", "PORT=1"}});
    EXPECT_TRUE(stale.contains("error"));
    EXPECT_EQ(stale.dump().find("secret9"), std::string::npos) << stale.dump();
}

TEST_F(FileToolsTest, FileEdit_AHiddenValueNeverMovesToAnotherEntry) {
    const auto edit = FileIOTools::fileEdit().callback;
    struct Case { const char* oldText; const char* newText; const char* onDisk; };  // onDisk null: refused
    const std::string env = "[staging]\npassword=AAA\n[prod]\npassword=BBB\nport=1\n";
    const Case cases[] = {
        {"[staging]\npassword=[hidden]\n[prod]\npassword=[hidden]", "[staging]\npassword=NEW\n[prod]\npassword=[hidden]",
         "[staging]\npassword=NEW\n[prod]\npassword=BBB\nport=1\n"},
        {"[staging]\npassword=[hidden]\n[prod]\npassword=[hidden]", "[staging]\npassword=[hidden]\n[prod]\npassword=NEW",
         "[staging]\npassword=AAA\n[prod]\npassword=NEW\nport=1\n"},
        {"[staging]\npassword=[hidden]\n[prod]\npassword=[hidden]", "[prod]\npassword=[hidden]",
         "[prod]\npassword=BBB\nport=1\n"},
        {"[staging]\npassword=[hidden]\n[prod]\npassword=[hidden]",
         "[staging]\npassword=[hidden]\n\n[prod]\nuser=x\npassword=[hidden]",
         "[staging]\npassword=AAA\n\n[prod]\nuser=x\npassword=BBB\nport=1\n"},
        // Another order: a value whose name is there once is still its own.
        {"password=[hidden]\nport=[hidden]", "port=[hidden]\npassword=[hidden]",
         "[staging]\npassword=AAA\n[prod]\nport=1\npassword=BBB\n"},
        // Either password could be meant.
        {"[staging]\npassword=[hidden]\n[prod]\npassword=[hidden]", "[all]\npassword=[hidden]", nullptr},
        {"[staging]\npassword=[hidden]\n[prod]\npassword=[hidden]", "[prod]\npassword=[hidden]\n[staging]\npassword=[hidden]", nullptr},
        {"[prod]\npassword=[hidden]", "[prod]\npassword=[hidden]\n[dev]\npassword=[hidden]", nullptr},
    };
    for (const Case& c : cases) {
        const std::string path = writeFile(".env", env);
        ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", path}}).contains("error"));
        const json r = edit({{"path", path}, {"old_string", c.oldText}, {"new_string", c.newText}});
        EXPECT_EQ(r.contains("error"), c.onDisk == nullptr) << c.newText << "\n" << r.dump();
        EXPECT_EQ(readFile(path), c.onDisk ? c.onDisk : env) << c.newText;
        EXPECT_EQ(r.dump().find("AAA"), std::string::npos);
        EXPECT_EQ(r.dump().find("BBB"), std::string::npos);
    }
    const std::string list = "- name: a\n  token: AAA\n- name: b\n  token: BBB\n";
    const std::string yaml = writeFile("secrets.yaml", list);
    ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", yaml}}).contains("error"));
    const json r = edit({{"path", yaml},
                         {"old_string", "- name: [hidden]\n  token: [hidden]\n- name: [hidden]\n  token: [hidden]"},
                         {"new_string", "- name: [hidden]\n  token: [hidden]"}});
    EXPECT_TRUE(r.contains("error")) << r.dump();
    EXPECT_EQ(readFile(yaml), list);
}

TEST_F(FileToolsTest, FileWrite_NoMaskMarkersInNewOrChangedSettings) {
    const auto write = FileIOTools::fileWrite().callback;
    const auto edit = FileIOTools::fileEdit().callback;
    for (const char* name : {"app.yaml", "app.env", ".env", ".env.stage"}) {
        const std::string path = (tempDir_ / name).string();
        for (const char* marker : {"[redacted]", "[redacted private key]", "[hidden]", "[line hidden]", "[rest of value hidden]"}) {
            const std::string text = std::string("LABEL=") + marker + "\n";
            for (bool append : {false, true}) {
                const auto result = write({{"path", path}, {"content", text}, {"append", append}});
                EXPECT_EQ(result.value("error_type", ""), "redacted_secret") << name << result.dump();
                EXPECT_FALSE(fs::exists(path));
            }
        }
        const std::string original = "LABEL=summer\n";
        writeFile(name, original);
        for (bool append : {false, true}) {
            EXPECT_TRUE(write({{"path", path}, {"content", "MODE=[redacted]\n"}, {"append", append}}).contains("error"));
            EXPECT_EQ(readFile(path), original);
        }
    }
    const auto path = writeFile("visible.ini", "label=[redacted]\r\nsize=1\r\n");
    const auto good = write({{"path", path}, {"content", "label=[redacted]\nsize=2\n"}});
    ASSERT_FALSE(good.contains("error")) << good.dump();
    EXPECT_TRUE(write({{"path", path}, {"content", "other=[redacted]\nsize=2\n"}}).contains("error"));
    EXPECT_TRUE(write({{"path", path}, {"content", "[rest of value hidden]"}, {"append", true}}).contains("error"));
    EXPECT_TRUE(edit({{"path", path}, {"old_string", "size=2"}, {"new_string", "size=[redacted]"}}).contains("error"));
    EXPECT_EQ(readFile(path), "label=[redacted]\r\nsize=2\r\n");
    const auto plain = writeFile("public.cfg", "mode=spring\n");
    const auto bad = edit({{"path", plain}, {"old_string", "mode=spring"}, {"new_string", "mode=[hidden]"}});
    EXPECT_EQ(bad.value("error_type", ""), "redacted_secret") << bad.dump();
    EXPECT_EQ(readFile(plain), "mode=spring\n");
}

TEST_F(FileToolsTest, FileWrite_NeverSavesTheLabelShownForAKeyOnOneLine) {
    const std::string original =
        "server:\n  tls: \"-----BEGIN PRIVATE KEY-----\\nsampleonly\\n-----END PRIVATE KEY-----\"\n  port: 80\n";
    const auto path = writeFile("app.yaml", original);
    std::string shown = FileIOTools::fileRead().callback({{"path", path}}).value("content", "");
    ASSERT_EQ(shown.find("sampleonly"), std::string::npos) << shown;
    const size_t port = shown.find("port: 80");
    ASSERT_NE(port, std::string::npos) << shown;
    shown.replace(port, 8, "port: 81");
    const auto whole = FileIOTools::fileWrite().callback({{"path", path}, {"content", shown}});
    EXPECT_EQ(whole.value("error_type", ""), "redacted_secret") << whole.dump();
    EXPECT_EQ(readFile(path), original);
    const auto line = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", "port: 80"}, {"new_string", "port: 81"}});
    ASSERT_FALSE(line.contains("error")) << line.dump();
    EXPECT_NE(readFile(path).find("sampleonly\\n-----END PRIVATE KEY-----\"\n  port: 81"), std::string::npos);
}

TEST_F(FileToolsTest, AHiddenValueIsNotLostOnItsWayIntoAnotherFile) {
    const auto write = FileIOTools::fileWrite().callback;
    const std::string made = (tempDir_ / "config.json").string();
    const auto created = write({{"path", made}, {"content", "{\"password\": \"[redacted]\"}\n"}});
    EXPECT_EQ(created.value("error_type", ""), "redacted_secret") << created.dump();
    EXPECT_FALSE(fs::exists(made));
    const auto old = writeFile("old.json", "{\"password\": \"\"}\n");
    const auto edited = FileIOTools::fileEdit().callback(
        {{"path", old}, {"old_string", "\"password\": \"\""}, {"new_string", "\"password\": \"[redacted]\""}});
    EXPECT_EQ(edited.value("error_type", ""), "redacted_secret") << edited.dump();
    EXPECT_EQ(readFile(old), "{\"password\": \"\"}\n");
    // In prose or code the marker can be what the user wants to say.
    for (const char* name : {"notes.md", "mask.py"}) {
        EXPECT_FALSE(write({{"path", (tempDir_ / name).string()}, {"content", "prints [redacted]\n"}}).contains("error"));
    }
}

TEST_F(FileToolsTest, FileEdit_AnExistingMarkerDoesNotPermitAnotherOneInJson) {
    const auto edit = FileIOTools::fileEdit().callback;
    const auto example = [](const std::string& label) {
        return "{\n  \"example\": \"[redacted]\",\n  \"label\": \"" + label + "\"\n}\n";
    };
    const auto original = example("summer");
    const auto path = writeFile("labels.json", original);
    ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", path}}).contains("error"));
    for (const char* marker : {"[redacted]", "[hidden]", "[redacted private key]"}) {
        const auto changed = edit({{"path", path}, {"old_string", original}, {"new_string", example(marker)}});
        EXPECT_EQ(changed.value("error_type", ""), "redacted_secret") << changed.dump();
        EXPECT_EQ(readFile(path), original);
    }
    const auto good = edit({{"path", path}, {"old_string", original}, {"new_string", example("autumn")}});
    ASSERT_FALSE(good.contains("error")) << good.dump();
    EXPECT_EQ(readFile(path), example("autumn"));
}

TEST_F(FileToolsTest, FileEdit_ANewKeyWithABlankLineReplacesAHiddenOne) {
    const auto body = [](const std::string& text) {
        return "tls: |\n  -----BEGIN RSA PRIVATE KEY-----\n  Proc-Type: 4,ENCRYPTED\n\n  " + text + "\n  -----END RSA PRIVATE KEY-----\n";
    };
    const auto path = writeFile("app.yaml", body("sampleold") + "port: 80\n");
    const std::string shown = FileIOTools::fileRead().callback({{"path", path}}).value("content", "");
    ASSERT_EQ(shown.find("sampleold"), std::string::npos) << shown;
    const std::string block = shown.substr(0, shown.find("port: 80"));
    const auto done = FileIOTools::fileEdit().callback({{"path", path}, {"old_string", block}, {"new_string", body("samplenew")}});
    ASSERT_FALSE(done.contains("error")) << done.dump() << "\n" << shown;
    EXPECT_EQ(readFile(path), body("samplenew") + "port: 80\n");
}

TEST_F(FileToolsTest, SettingsWritesRespectTheOriginalEncoding) {
    const auto write = FileIOTools::fileWrite().callback;
    const auto edit = FileIOTools::fileEdit().callback;
    const auto read = FileIOTools::fileRead().callback;
    std::string wide = "\xFF\xFE";
    for (const char c : std::string("password=sample-before\n")) wide += {c, '\0'};
    const auto path = writeFile("wide.ini", wide);
    const auto shown = read({{"path", path}});
    ASSERT_TRUE(shown.value("secrets_hidden", false)) << shown.dump();
    EXPECT_NE(shown.value("note", "").find("[redacted]"), std::string::npos);
    EXPECT_NE(shown.value("note", "").find("UTF-16"), std::string::npos);
    const auto result = write({{"path", path}, {"content", shown.at("content")}});
    EXPECT_EQ(result.value("error_type", ""), "redacted_secret") << result.dump();
    EXPECT_TRUE(write({{"path", path}, {"content", "port=3"}, {"append", true}}).contains("error"));
    EXPECT_EQ(readFile(path), wide);

    const std::string original = "NAME=caf\xE9\nPORT=1\n";
    for (const char* name : {".env.local", "app.cfg"}) {
        const auto legacy = writeFile(name, original);
        ASSERT_FALSE(read({{"path", legacy}}).contains("error"));
        const std::string port = name[0] == '.' ? "PORT=[hidden]" : "PORT=1";
        const std::string utf8 = "LABEL=ros\xC3\xA9";
        EXPECT_TRUE(edit({{"path", legacy}, {"old_string", port}, {"new_string", utf8}}).contains("error"));
        EXPECT_TRUE(write({{"path", legacy}, {"content", utf8}, {"append", true}}).contains("error"));
        EXPECT_EQ(readFile(legacy), original);
        const auto ascii = edit({{"path", legacy}, {"old_string", port}, {"new_string", "PORT=2"}});
        ASSERT_FALSE(ascii.contains("error")) << ascii.dump();
        EXPECT_EQ(readFile(legacy), "NAME=caf\xE9\nPORT=2\n");
    }
}

TEST_F(FileToolsTest, FileEdit_BlankLinesDoNotSplitAHiddenSetting) {
    const auto edit = FileIOTools::fileEdit().callback;
    const std::string original = "NAME=\"summer\n\n  \nfield\"\nPORT=1\n";
    const auto path = writeFile(".env.test", original);
    const auto shown = FileIOTools::fileRead().callback({{"path", path}});
    const std::string head = "NAME=[hidden]";
    const std::string block = head + "\n\n  \n[rest of value hidden]";
    ASSERT_NE(shown.value("content", "").find(block), std::string::npos) << shown.dump();
    const auto part = edit({{"path", path}, {"old_string", head}, {"new_string", "NAME=fall"}});
    EXPECT_EQ(part.value("error_type", ""), "redacted_secret") << part.dump();
    EXPECT_EQ(readFile(path), original);
    const auto all = edit({{"path", path}, {"old_string", block}, {"new_string", "NAME=fall"}});
    ASSERT_FALSE(all.contains("error")) << all.dump();
    EXPECT_EQ(readFile(path), "NAME=fall\nPORT=1\n");
}

TEST_F(FileToolsTest, FileEdit_AHiddenValueOverSeveralLinesIsKeptOrReplacedWhole) {
    const auto read = FileIOTools::fileRead().callback;
    const auto edit = FileIOTools::fileEdit().callback;
    const std::string rest = "[rest of value hidden]";
    const std::string env = "KEY=\"-----BEGIN\nabc\ndef\nEND\"\nPORT=1\n";
    const std::string app = "name: demo\npassword: |\n  abc\n  def\nport: 1\n";
    for (const auto& [name, original, head, tail] : std::vector<std::array<std::string, 4>>{
             {".env", env, "KEY=[hidden]", "PORT=[hidden]"}, {"app.yaml", app, "password: [redacted]", "port: 1"}}) {
        const std::string path = writeFile(name, original);
        const json shown = read({{"path", path}});
        const std::string text = shown.value("content", "");
        ASSERT_NE(text.find(head + "\n" + rest + "\n" + rest), std::string::npos) << text;
        EXPECT_EQ(std::count(text.begin(), text.end(), '\n') + 1, std::count(original.begin(), original.end(), '\n')) << text;
        const std::string value = text.substr(text.find(head), text.find(tail) - text.find(head));
        const std::string key = head.substr(0, head.find('['));

        EXPECT_TRUE(edit({{"path", path}, {"old_string", head}, {"new_string", key + "new"}}).contains("error")) << name;
        EXPECT_TRUE(edit({{"path", path}, {"old_string", head + "\n" + rest}, {"new_string", key + "new\n" + rest}}).contains("error"));
        EXPECT_TRUE(edit({{"path", path}, {"old_string", value + tail}, {"new_string", key + "new\n" + rest + "\n" + tail}}).contains("error"));
        EXPECT_TRUE(edit({{"path", path}, {"old_string", rest}, {"new_string", ""}}).contains("error"));
        EXPECT_EQ(readFile(path), original) << name;

        json r = edit({{"path", path}, {"old_string", value + tail}, {"new_string", value + "extra: 2\n" + tail}});
        ASSERT_FALSE(r.contains("error")) << r.dump();
        const std::string body = original.substr(original.find(key), original.find("\n" + tail.substr(0, 4)) + 1 - original.find(key));
        EXPECT_NE(readFile(path).find(body + "extra: 2\n"), std::string::npos) << readFile(path);
        read({{"path", path}});
        r = edit({{"path", path}, {"old_string", value}, {"new_string", key + "new\n"}});
        ASSERT_FALSE(r.contains("error")) << r.dump();
        EXPECT_NE(readFile(path).find(key + "new\nextra: 2\n"), std::string::npos) << readFile(path);
        EXPECT_EQ(readFile(path).find("abc"), std::string::npos) << readFile(path);
    }
}

TEST_F(FileToolsTest, FileEdit_APasswordInAnOrdinarySettingsFileCanBeChanged) {
    const std::string path = writeFile("app.yaml", "db:\n  user: ann\n  password: hunter2-x\nport: 80\n");
    const auto edit = FileIOTools::fileEdit().callback;
    ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", path}}).contains("error"));
    // The indent of the first line is often left out.
    json r = edit({{"path", path}, {"old_string", "password: [redacted]"}, {"new_string", "password: s3cret-new"}});
    ASSERT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(readFile(path), "db:\n  user: ann\n  password: s3cret-new\nport: 80\n");
    FileIOTools::fileRead().callback({{"path", path}});
    r = edit({{"path", path},
              {"old_string", "  user: ann\n  password: [redacted]\nport: 80"},
              {"new_string", "  user: bo\n  password: [redacted]\nport: 81"}});
    ASSERT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(r.value("hidden_values_kept", 0), 1);
    EXPECT_EQ(readFile(path), "db:\n  user: bo\n  password: s3cret-new\nport: 81\n");
}

TEST_F(FileToolsTest, SettingsRangesUseTheWholeFileBeforeSelectingLines) {
    const auto read = FileIOTools::fileRead().callback;
    const std::string path = writeFile("service.yaml", "#" + std::string(1100 * 1024, 'x') +
                                                         "\nenv:\n  - name: DB_PASSWORD\n    value: sample-only\nport: 80\n");
    const json line = read({{"path", path}, {"start_line", 4}, {"end_line", 4}});
    ASSERT_FALSE(line.contains("error")) << line.dump();
    EXPECT_TRUE(line.value("secrets_hidden", false));
    EXPECT_EQ(line.value("lines", 0), 5);
    EXPECT_NE(line.value("content", "").find("value: [redacted]"), std::string::npos);
    EXPECT_EQ(line.dump().find("sample-only"), std::string::npos);

    const std::string large = writeFile("too-large.yaml", std::string(4 * 1024 * 1024 + 1, 'x'));
    const json limit = read({{"path", large}, {"start_line", 1}, {"end_line", 1}});
    EXPECT_TRUE(limit.contains("error"));
    EXPECT_FALSE(limit.contains("content"));
}

TEST_F(FileToolsTest, AHiddenBlockKeepsLaterSettingsAtTheirOriginalLines) {
    const std::string block = "data: |\n  -----BEGIN PRIVATE KEY-----\n  sample-only\n  -----END PRIVATE KEY-----\n";
    const std::string path = writeFile("settings/app.yaml", block + "port: 80\npassword: sample-before\n");
    const auto read = FileIOTools::fileRead().callback;
    const json line = read({{"path", path}, {"start_line", 5}, {"end_line", 5}});
    ASSERT_FALSE(line.contains("error")) << line.dump();
    EXPECT_EQ(line.value("lines", 0), 6);
    EXPECT_NE(line.value("content", "").find("port: 80"), std::string::npos);
    const json found = FileIOTools::fileSearch().callback(
        {{"pattern", "app.yaml"}, {"path", (tempDir_ / "settings").string()}, {"content_pattern", "port"}});
    ASSERT_EQ(found["total"], 1) << found.dump();
    EXPECT_NE(found.dump().find("port: 80"), std::string::npos);
    EXPECT_EQ(found.dump().find("sample-only"), std::string::npos);
    const json edit = FileIOTools::fileEdit().callback(
        {{"path", path}, {"old_string", "password: [redacted]"}, {"new_string", "password: sample-after"}});
    ASSERT_FALSE(edit.contains("error")) << edit.dump();
    EXPECT_EQ(readFile(path), block + "port: 80\npassword: sample-after\n");
}

TEST_F(FileToolsTest, AnOrdinarySettingsFileIsMaskedInEveryFormAndInSearch) {
    const auto read = FileIOTools::fileRead().callback;
    const std::string text = "env:\n  - name: DB_PASSWORD\n    value: hunter2-x\nport: 80\n";
    const std::string utf8 = writeFile("a/deploy.yaml", text);
    std::string wide = "\xFF\xFE";
    for (const char c : text) wide += {c, '\0'};
    const std::string utf16 = writeFile("a/wide.yaml", wide);
    const std::string large = writeFile("a/large.yaml", text + std::string(1100 * 1024, '#') + "\n" + text);
    const std::string legacy = writeFile("a/legacy.yaml", "caf\xE9: 1\n" + text);
    for (const std::string& path : {utf8, utf16, large, legacy}) {
        const json shown = read({{"path", path}, {"end_line", 5}});
        ASSERT_FALSE(shown.contains("error")) << shown.dump();
        EXPECT_NE(shown.dump().find("DB_PASSWORD"), std::string::npos) << path;
        EXPECT_EQ(shown.dump().find("hunter2-x"), std::string::npos) << path;
        EXPECT_TRUE(shown.value("secrets_hidden", false)) << path;
    }
    const json found = FileIOTools::fileSearch().callback(
        {{"pattern", "deploy.yaml"}, {"path", (tempDir_ / "a").string()}, {"content_pattern", "value"}});
    EXPECT_EQ(found["total"], 1);
    EXPECT_NE(found.dump().find("value: "), std::string::npos) << found.dump();
    EXPECT_EQ(found.dump().find("hunter2-x"), std::string::npos) << found.dump();
}

TEST_F(FileToolsTest, FileRead_AnOrdinarySettingsFileHidesOnlyItsSecrets) {
    const std::string path = writeFile("app.yaml", "name: demo\npassword: hunter2-x\nport: 80\n");
    const auto edit = FileIOTools::fileEdit().callback;
    json shown = FileIOTools::fileRead().callback({{"path", path}});
    ASSERT_FALSE(shown.contains("error")) << shown.dump();
    EXPECT_EQ(shown["content"].get<std::string>().find("hunter2-x"), std::string::npos);
    EXPECT_NE(shown["content"].get<std::string>().find("name: demo"), std::string::npos);
    EXPECT_NE(shown["content"].get<std::string>().find("port: 80"), std::string::npos);
    EXPECT_TRUE(shown.value("secrets_hidden", false));
    EXPECT_EQ(FileIOTools::fileRead().callback({{"path", path}, {"metadata", true}}).dump().find("hunter2-x"),
              std::string::npos);

    json r = edit({{"path", path}, {"old_string", "port: 80"}, {"new_string", "port: 81"}});
    EXPECT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(readFile(path), "name: demo\npassword: hunter2-x\nport: 81\n");
    r = edit({{"path", path}, {"old_string", "nothing like this"}, {"new_string", "x"}});
    EXPECT_EQ(r.dump().find("hunter2-x"), std::string::npos) << r.dump();
    r = FileIOTools::fileWrite().callback({{"path", path}, {"content", "name: demo\npassword: [redacted]\n"}});
    EXPECT_EQ(r.value("error_type", ""), "redacted_secret") << r.dump();
    const json found = FileIOTools::fileSearch().callback(
        {{"pattern", "app.yaml"}, {"path", tempDir_.string()}, {"content_pattern", "password"}});
    EXPECT_EQ(found["total"], 1);
    EXPECT_EQ(found.dump().find("hunter2-x"), std::string::npos) << found.dump();

    const std::string plain = writeFile("plain.yaml", "name: demo\nport: 80\n");
    shown = FileIOTools::fileRead().callback({{"path", plain}});
    EXPECT_EQ(shown["content"], "name: demo\nport: 80");
    EXPECT_FALSE(shown.contains("secrets_hidden"));
}

TEST_F(FileToolsTest, FileSearch_AContentSearchSkipsCredentialFiles) {
    writeFile("proj/.env", "DB_PASSWORD=hunter2\n");
    const json found = FileIOTools::fileSearch().callback(
        {{"pattern", ".env"}, {"path", (tempDir_ / "proj").string()}, {"content_pattern", "DB_PASSWORD"}});
    ASSERT_FALSE(found.contains("error")) << found.dump();
    EXPECT_EQ(found["total"], 0);
    EXPECT_EQ(found.value("credential_files_skipped", 0), 1);
    EXPECT_EQ(found.dump().find("hunter2"), std::string::npos);
}

TEST_F(FileToolsTest, FileEdit_TheRedactedMarkerIsNotWrittenOverASecret) {
    const std::string token = std::string("ghp_") + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4";
    const std::string masked = "\turl = https://[redacted]@github.com/amd/gaia.git";
    const std::string config =
        "[core]\n\turl = https://user:" + token + "@github.com/amd/gaia.git\n\tremote = origin\n";
    const std::string path = writeFile("remotes.cfg", config);
    const auto edit = FileIOTools::fileEdit().callback;
    ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", path}}).contains("error"));

    json r = edit({{"path", path}, {"old_string", masked}, {"new_string", masked + "\n" + masked}});
    EXPECT_EQ(r.value("error_type", ""), "redacted_secret") << r.dump();
    r = edit({{"path", path}, {"old_string", "[core]"}, {"new_string", "[core]\n" + masked}});
    EXPECT_EQ(r.value("error_type", ""), "redacted_secret") << r.dump();
    r = FileIOTools::fileWrite().callback({{"path", path}, {"content", "[core]\n" + masked + "\n"}});
    EXPECT_EQ(r.value("error_type", ""), "redacted_secret") << r.dump();
    EXPECT_EQ(readFile(path), config);

    r = edit({{"path", path},
              {"old_string", "\tremote = origin\n"},
              {"new_string", "\tremote = origin\n\tmerge = refs/heads/main\n"}});
    EXPECT_FALSE(r.contains("error")) << r.dump();
    EXPECT_NE(readFile(path).find(token), std::string::npos);
    EXPECT_NE(readFile(path).find("merge = refs/heads/main"), std::string::npos);
}

TEST_F(FileToolsTest, FileEdit_AFileThatHoldsTheMarkerItselfStaysEditable) {
    const std::string path = writeFile("check_masking.py", "MARKER = \"[redacted]\"\n");
    ASSERT_FALSE(FileIOTools::fileRead().callback({{"path", path}}).contains("error"));
    json r = FileIOTools::fileEdit().callback({{"path", path},
                                               {"old_string", "MARKER = \"[redacted]\""},
                                               {"new_string", "MARKER = \"[redacted]\"\nOTHER = \"[redacted]\""}});
    EXPECT_FALSE(r.contains("error")) << r.dump();
    EXPECT_NE(readFile(path).find("OTHER = \"[redacted]\""), std::string::npos);

    const std::string notes = (tempDir_ / "notes.md").string();
    r = FileIOTools::fileWrite().callback({{"path", notes}, {"content", "Tokens show as [redacted].\n"}});
    EXPECT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(readFile(notes), "Tokens show as [redacted].\n");
}

TEST_F(FileToolsHardeningTest, FileWrite_ACredentialFileIsRefusedAsAnEditIs) {
    const fs::path key = tempDir_ / "server.key";
    json result = FileIOTools::fileWrite().callback({{"path", key.string()}, {"content", "KEY=1\n"}});
    ASSERT_TRUE(result.contains("error")) << result.dump();
    EXPECT_NE(result["error"].get<std::string>().find("credentials"), std::string::npos) << result.dump();
    EXPECT_FALSE(fs::exists(key));

    // A new settings file is the user's to ask for; an existing one is never replaced unseen.
    const fs::path env = tempDir_ / ".env";
    result = FileIOTools::fileWrite().callback({{"path", env.string()}, {"content", "KEY=1\n"}});
    EXPECT_FALSE(result.contains("error")) << result.dump();
    result = FileIOTools::fileWrite().callback({{"path", env.string()}, {"content", "KEY=2\n"}});
    EXPECT_TRUE(result.contains("error")) << result.dump();
}
