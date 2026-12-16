// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// analyze_data_file. The expected figures are the ones the Python agent's tool gives for the
// same files, so the two harnesses report the same totals.

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>
#include <string>

#include <gaia/data_analysis.h>
#include <gaia/tool_registry.h>

using namespace gaia;
namespace fs = std::filesystem;

namespace {

const char* const kTransactions =
    "Date,Description,Amount,Category\n"
    "2025-01-03,Coffee,-4.50,Food\n"
    "2025-01-15,Salary,\"3,000.00\",Income\n"
    "01/20/2025,Rent,($1200.00),Housing\n"
    "2025-02-02,Coffee,-5.25,Food\n"
    "Feb 14 2025,Gift,-60,Other\n"
    "2025-03-01,Salary,3000,Income\n"
    "3/9/2025,Groceries,-82.10,Food\n"
    ",Mystery,-1,Other\n"
    "not a date,Odd,-2,Other\n";

class DataAnalysisTest : public ::testing::Test {
protected:
    void SetUp() override {
        dir_ = fs::temp_directory_path() / ("gaia-data-" + std::to_string(std::random_device{}()));
        fs::create_directories(dir_);
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }
    std::string file(const std::string& name, const std::string& bytes) {
        std::ofstream(dir_ / name, std::ios::binary) << bytes;
        return (dir_ / name).u8string();
    }
    static json run(const std::string& path, const std::string& type = "", const std::string& groupBy = "",
                    const std::string& dateRange = "", const std::string& columns = "", const std::string& sheet = "") {
        DataAnalysis::Request r;
        r.filePath = path;
        r.analysisType = type;
        r.groupBy = groupBy;
        r.dateRange = dateRange;
        r.columns = columns;
        r.sheet = sheet;
        return DataAnalysis::analyze(r);
    }
    static std::string workbook(const char* name) {
        return (fs::path(GAIA_CPP_SOURCE_DIR) / ".." / "eval" / "corpus" / "real_world" / "spreadsheets" / name)
            .lexically_normal()
            .u8string();
    }
    fs::path dir_;
};

}  // namespace

TEST_F(DataAnalysisTest, ASummaryCountsEveryColumnAndReadsMoneyAsNumbers) {
    const json r = run(file("tx.csv", kTransactions));
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r["row_count"], 9);
    EXPECT_EQ(r["columns"], json::array({"Date", "Description", "Amount", "Category"}));
    EXPECT_EQ(r["column_types"], (json{{"Amount", "numeric"}, {"Category", "text"}, {"Date", "date"}, {"Description", "text"}}));
    const json& amount = r["summary"]["Amount"];
    EXPECT_EQ(amount["count"], 9);
    EXPECT_DOUBLE_EQ(amount["sum"].get<double>(), 4645.15) << "3,000.00 and ($1200.00) are numbers";
    EXPECT_DOUBLE_EQ(amount["min"].get<double>(), -1200.0);
    EXPECT_DOUBLE_EQ(amount["max"].get<double>(), 3000.0);
    EXPECT_DOUBLE_EQ(amount["mean"].get<double>(), 516.13);
    EXPECT_DOUBLE_EQ(amount["median"].get<double>(), -4.5);
    const json& category = r["summary"]["Category"];
    EXPECT_EQ(category["unique_values"], 4);
    EXPECT_EQ(category["top_values"][0], (json{{"value", "Food"}, {"count", 3}})) << "ties keep file order";
    EXPECT_EQ(category["top_values"][1], (json{{"value", "Other"}, {"count", 3}}));
    EXPECT_EQ(r["sample_rows"].size(), 5u);
    EXPECT_EQ(r["sample_rows"][2]["Amount"], "($1200.00)") << "a CSV cell is shown as written";
    EXPECT_NE(r.value("per_group_totals", "").find("group_by"), std::string::npos) << "the totals per group are offered, not guessed";
    EXPECT_FALSE(r.contains("spending_analysis"));
}

TEST_F(DataAnalysisTest, GroupsSumEveryNumericColumnLargestFirst) {
    const std::string path = file("tx.csv", kTransactions);
    const json r = run(path, "", "category");
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r["group_by"], "Category") << "a column is found whatever its case";
    EXPECT_EQ(r["group_by_sort_column"], "Amount");
    EXPECT_EQ(r["group_by_results"],
              json::array({{{"Category", "Income"}, {"row_count", 2}, {"Amount_total", 6000.0}},
                           {{"Category", "Other"}, {"row_count", 3}, {"Amount_total", -63.0}},
                           {{"Category", "Food"}, {"row_count", 3}, {"Amount_total", -91.85}},
                           {{"Category", "Housing"}, {"row_count", 1}, {"Amount_total", -1200.0}}}));
    EXPECT_EQ(r["top_1"]["Category"], "Income");

    const json missing = run(path, "", "nope");
    EXPECT_EQ(missing.value("status", ""), "success");
    EXPECT_NE(missing.value("group_by_error", "").find("Available: Date, Description, Amount, Category"), std::string::npos);
    EXPECT_NE(run(path, "", "", "", "nope").value("error", "").find("None of the requested columns"), std::string::npos);
}

TEST_F(DataAnalysisTest, SpendingAndTrendsPlaceEachRowInItsMonth) {
    const json r = run(file("tx.csv", kTransactions), "full");
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    const json& s = r["spending_analysis"];
    EXPECT_EQ(s["primary_amount_column"], "Amount");
    EXPECT_EQ(s["total_transactions"], 9);
    EXPECT_DOUBLE_EQ(s["total_spending"].get<double>(), 1354.85);
    EXPECT_DOUBLE_EQ(s["total_income"].get<double>(), 6000.0);
    EXPECT_DOUBLE_EQ(s["net"].get<double>(), 4645.15);
    EXPECT_DOUBLE_EQ(s["largest_expense"].get<double>(), -1200.0);
    EXPECT_EQ(s["spending_by_category"][0], (json{{"category", "Rent"}, {"total", 1200.0}}));
    EXPECT_EQ(s["spending_by_category"][3], (json{{"category", "Coffee"}, {"total", 9.75}}));
    // 01/20/2025, Feb 14 2025 and 3/9/2025 land in their months beside the ISO dates.
    EXPECT_EQ(s["monthly_breakdown"],
              json::array({{{"month", "2025-01"}, {"net", 1795.5}, {"spending", 1204.5}, {"income", 3000.0}},
                           {{"month", "2025-02"}, {"net", -65.25}, {"spending", 65.25}, {"income", 0.0}},
                           {{"month", "2025-03"}, {"net", 2917.9}, {"spending", 82.1}, {"income", 3000.0}}}));
    EXPECT_EQ(s["date_rows_unplaced"], 2) << "a blank date and 'not a date' are counted, not filed under a month";

    const json& t = r["trends_analysis"];
    EXPECT_EQ(t["monthly"][0], (json{{"period", "2025-01"}, {"total", 1795.5}, {"count", 3}, {"average", 598.5}}));
    EXPECT_EQ(t["lowest_period"]["period"], "2025-02");
    EXPECT_EQ(t["highest_period"]["period"], "2025-03");
    EXPECT_EQ(t["weekly"][0], (json{{"period", "2025-W00"}, {"total", -4.5}, {"count", 1}}));
    EXPECT_EQ(t["weekly"][1]["period"], "2025-W02");
    EXPECT_EQ(t["date_rows_unplaced"], 2);
}

TEST_F(DataAnalysisTest, ADateRangeKeepsOnlyRowsInsideIt) {
    const std::string path = file("tx.csv", kTransactions);
    const json quarter = run(path, "", "Category", "2025-Q1");
    EXPECT_EQ(quarter["row_count"], 7) << quarter.dump();
    EXPECT_EQ(quarter["date_filter_parsed"], (json{{"start", "2025-01"}, {"end", "2025-03"}}));
    EXPECT_EQ(quarter["date_column"], "Date");
    EXPECT_EQ(quarter["date_rows_unreadable"], 1);
    EXPECT_EQ(run(path, "", "", "2025-02")["row_count"], 2);
    EXPECT_EQ(run(path, "", "", "2025-01 to 2025-02", "amount")["row_count"], 5);

    const json none = run(path, "", "", "2030");
    EXPECT_EQ(none.value("status", ""), "success");
    EXPECT_EQ(none["row_count"], 0);
    EXPECT_NE(none.value("message", "").find("between 2030-01 and 2030-12"), std::string::npos) << none.dump();

    const json bad = run(path, "", "", "soon");
    EXPECT_EQ(bad.value("status", ""), "error");
    EXPECT_NE(bad.value("error", "").find("Unsupported date_range: 'soon'"), std::string::npos) << bad.dump();

    const json noDates = run(file("plain.csv", "Name,Score\na,1\nb,2\n"), "", "", "2025");
    EXPECT_NE(noDates.value("error", "").find("no date column was found"), std::string::npos) << noDates.dump();
    const json unreadable = run(file("words.csv", "Period,Spend\nsoon,1\nlater,2\n"), "", "", "2025");
    EXPECT_NE(unreadable.value("error", "").find("no value in column 'Period' reads as a date (e.g. 'soon', 'later')"),
              std::string::npos)
        << unreadable.dump();
}

TEST_F(DataAnalysisTest, QuartersAreTheirOwnBreakdownAndOddOnesAreNotGuessed) {
    const std::string path = file("q.tsv", "Date\tDept\tSpend\n2025-Q1\tEng\t100\nQ2 2025\tEng\t150\n2025-Q1\tOps\t70\n"
                                           "Q3 FY25\tOps\t5\n2025\tAll\t9\n");
    const json r = run(path, "full");
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r["row_count"], 5);
    EXPECT_EQ(r["trends_analysis"]["quarterly"],
              json::array({{{"period", "2025-Q1"}, {"total", 170.0}, {"count", 2}, {"average", 85.0}},
                           {{"period", "2025-Q2"}, {"total", 150.0}, {"count", 1}, {"average", 150.0}}}));
    EXPECT_EQ(r["trends_analysis"]["date_rows_unplaced"], 2) << "'Q3 FY25' and a bare year name no quarter";
    EXPECT_FALSE(r["trends_analysis"].contains("monthly"));
    EXPECT_EQ(run(path, "", "", "2025-Q1")["row_count"], 2);
    const json range = run(path, "", "Dept", "Q1'25 to Q2'25");
    EXPECT_EQ(range["row_count"], 3) << range.dump();
    EXPECT_EQ(range["group_by_results"][0], (json{{"Dept", "Eng"}, {"row_count", 2}, {"Spend_total", 250.0}}));
}

TEST_F(DataAnalysisTest, DatesAndRangesReadTheFormsPeopleType) {
    const auto span = [](const std::string& text) {
        const auto r = DataAnalysis::parseDateRange(text);
        return r ? r->first + ".." + r->second : std::string("none");
    };
    EXPECT_EQ(span("2025-Q1"), "2025-01..2025-03");
    EXPECT_EQ(span("q3 2024"), "2024-07..2024-09");
    EXPECT_EQ(span("Q4-2024"), "2024-10..2024-12");
    EXPECT_EQ(span("2025 Qtr. 2"), "2025-04..2025-06");
    EXPECT_EQ(span("Q1'25"), "2025-01..2025-03");
    EXPECT_EQ(span("Q1\xE2\x80\x99" "99"), "1999-01..1999-03");
    EXPECT_EQ(span("3Q24"), "2024-07..2024-09");
    EXPECT_EQ(span("first quarter of 2025"), "2025-01..2025-03");
    EXPECT_EQ(span("2025"), "2025-01..2025-12");
    EXPECT_EQ(span("2025-03-15"), "2025-03..2025-03");
    EXPECT_EQ(span("2025-01 to 2025-06"), "2025-01..2025-06");
    EXPECT_EQ(span("2024:2025"), "2024-01..2025-12");
    for (const char* bad : {"", "soon", "2025-13", "2025-02-30", "Q5 2025", "2025-06 to 2025-01", "a to b to c"}) {
        EXPECT_EQ(span(bad), "none") << bad;
    }

    const auto day = [](const std::string& cell) {
        const auto d = DataAnalysis::readCellDate(cell);
        return d ? (d->day.empty() ? d->first + "/" + d->last : d->day) : std::string("none");
    };
    EXPECT_EQ(day("2025-03-15"), "2025-03-15");
    EXPECT_EQ(day("2025-03-15 14:30:00"), "2025-03-15");
    EXPECT_EQ(day("2025/03/15"), "2025-03-15");
    EXPECT_EQ(day("3/15/2025"), "2025-03-15");
    EXPECT_EQ(day("15/03/2025"), "2025-03-15") << "a first number over 12 can only be the day";
    EXPECT_EQ(day("3/15/25"), "2025-03-15");
    EXPECT_EQ(day("15 Mar 2025"), "2025-03-15");
    EXPECT_EQ(day("March 15, 2025"), "2025-03-15");
    EXPECT_EQ(day("15-Sep-24"), "2024-09-15");
    EXPECT_EQ(day("20250315"), "2025-03-15");
    EXPECT_EQ(day("Mar 2025"), "2025-03/2025-03");
    EXPECT_EQ(day("2025"), "2025-01/2025-12");
    for (const char* bad : {"Q1", "Q3 FY25", "2 qtrs", "not a date", "Mar 15", "2025-02-30", "13/13/2025", "hello 5"}) {
        EXPECT_EQ(day(bad), "none") << bad;
    }
}

TEST_F(DataAnalysisTest, NumbersAreReadAsASpreadsheetShowsThem) {
    EXPECT_DOUBLE_EQ(DataAnalysis::parseNumber("1,234.50"), 1234.5);
    EXPECT_DOUBLE_EQ(DataAnalysis::parseNumber("$1,200"), 1200.0);
    EXPECT_DOUBLE_EQ(DataAnalysis::parseNumber("(45.10)"), -45.1);
    EXPECT_DOUBLE_EQ(DataAnalysis::parseNumber("-$3"), -3.0);
    EXPECT_DOUBLE_EQ(DataAnalysis::parseNumber("\xE2\x82\xAC" "9.99"), 9.99);
    EXPECT_DOUBLE_EQ(DataAnalysis::parseNumber("\xC2\xA3 7"), 7.0);
    EXPECT_DOUBLE_EQ(DataAnalysis::parseNumber("1e3"), 1000.0);
    for (const char* text : {"", "n/a", "12 apples", "0x10", "1.2.3", "4-"}) {
        EXPECT_DOUBLE_EQ(DataAnalysis::parseNumber(text), 0.0) << text;
    }
}

TEST_F(DataAnalysisTest, TheDelimiterAndTheHeaderAreWorkedOutFromTheFile) {
    const json semi = run(file("semi.csv", "Region;Product;Revenue;Units\nNorth;A;100.5;3\nSouth;A;200;4\nNorth;B;50;1\n"
                                           "East;B;;2\nSouth;B;75.25;5\n"),
                          "", "Region");
    ASSERT_EQ(semi.value("status", ""), "success") << semi.dump();
    EXPECT_EQ(semi["columns"], json::array({"Region", "Product", "Revenue", "Units"}));
    EXPECT_EQ(semi["group_by_sort_column"], "Revenue");
    EXPECT_EQ(semi["group_by_results"][0], (json{{"Region", "South"}, {"row_count", 2}, {"Revenue_total", 275.25}, {"Units_total", 9.0}}));
    EXPECT_EQ(semi["summary"]["Revenue"]["count"], 4) << "a blank cell is not a zero";

    // No header: every row is data, or the totals would silently lose the first one.
    const json bare = run(file("nohdr.csv", "10,20,alpha\n30,40,beta\n50,60,gamma\n70,80,delta\n"));
    EXPECT_EQ(bare["row_count"], 4) << bare.dump();
    EXPECT_EQ(bare["columns"], json::array({"1", "2", "3"}));
    EXPECT_DOUBLE_EQ(bare["summary"]["1"]["sum"].get<double>(), 160.0);
    EXPECT_NE(bare.value("header_note", "").find("no header row"), std::string::npos);

    // Years across the top are column names, and the result says they might not be.
    const json years = run(file("years.csv", "Region,2024,2025\nNorth,10,20\nSouth,30,40\n"));
    EXPECT_EQ(years["row_count"], 2) << years.dump();
    EXPECT_EQ(years["columns"], json::array({"Region", "2024", "2025"}));
    EXPECT_NE(years.value("header_note", "").find("First row: ['Region', '2024', '2025']"), std::string::npos) << years.dump();

    const json quoted = run(file("quoted.csv", "Name,Note,Total\n\"Smith, J\",\"said \"\"hi\"\"\nthen left\",5\nLee,ok,7\n"));
    EXPECT_EQ(quoted["row_count"], 2) << quoted.dump();
    EXPECT_EQ(quoted["sample_rows"][0]["Name"], "Smith, J");
    EXPECT_EQ(quoted["sample_rows"][0]["Note"], "said \"hi\"\nthen left");
    EXPECT_DOUBLE_EQ(quoted["summary"]["Total"]["sum"].get<double>(), 12.0);

    EXPECT_EQ(run(file("empty.csv", "A,B\n"))["row_count"], 0);
    EXPECT_NE(run(file("empty.csv", "A,B\n")).value("message", "").find("only headers"), std::string::npos);
}

TEST_F(DataAnalysisTest, OlderEncodingsAreReadAndBinaryIsRefused) {
    const json latin = run(file("latin.csv", "Nom,Montant\nCaf\xE9,3.5\nTh\xE9,2\n"));
    ASSERT_EQ(latin.value("status", ""), "success") << latin.dump();
    EXPECT_EQ(latin["sample_rows"][0]["Nom"], "Caf\xC3\xA9");
    const json bom = run(file("bom.csv", "\xEF\xBB\xBFName,N\nx,1\n"));
    EXPECT_EQ(bom["columns"], json::array({"Name", "N"})) << "the byte-order mark is not part of the first name";
    const std::string utf16("\xFF\xFE" "A\0,\0" "B\0\n\0" "1\0,\0" "2\0\n\0", 18);
    EXPECT_EQ(run(file("wide.csv", utf16))["columns"], json::array({"A", "B"}));

    const json binary = run(file("blob.csv", std::string("\x89PNG\x01\x02\x00\xff\xfe junk", 15)));
    EXPECT_EQ(binary.value("status", ""), "error") << binary.dump();
    EXPECT_NE(binary.value("error", "").find("Could not decode blob.csv"), std::string::npos) << binary.dump();
}

TEST_F(DataAnalysisTest, AWorkbookIsReadOneSheetAtATimeBelowItsTitleRows) {
    const std::string path = workbook("department_budget_2024.xlsx");
    ASSERT_TRUE(fs::exists(fs::u8path(path))) << path;
    const json r = run(path);
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r["sheet"], "Budget vs Actual");
    EXPECT_EQ(r["sheets"], json::array({"Budget vs Actual", "Headcount", "Summary"}));
    EXPECT_NE(r.value("other_sheets_note", "").find("also has 'Headcount', 'Summary'; pass sheet=<name>"), std::string::npos);
    EXPECT_EQ(r["columns"], json::array({"Department", "FY2024 Budget", "FY2024 Actual", "Variance ($)", "Variance (%)"}))
        << "the header is found below the sheet's title";
    EXPECT_EQ(r["row_count"], 10);
    EXPECT_DOUBLE_EQ(r["summary"]["FY2024 Budget"]["sum"].get<double>(), 55000000.0);
    EXPECT_DOUBLE_EQ(r["summary"]["FY2024 Actual"]["mean"].get<double>(), 9261166.67);
    EXPECT_EQ(r["sample_rows"][0]["Department"], "Engineering");
    EXPECT_TRUE(r["sample_rows"][0]["FY2024 Actual"].is_number()) << "a workbook's numbers stay numbers";

    const json other = run(path, "", "", "", "", " headcount ");
    EXPECT_EQ(other["sheet"], "Headcount") << other.dump();
    EXPECT_DOUBLE_EQ(other["summary"]["Q1 2024"]["sum"].get<double>(), 644.0);

    const json missing = run(path, "", "", "", "", "Payroll");
    EXPECT_EQ(missing.value("error", ""), "No sheet named 'Payroll'. Sheets: Budget vs Actual, Headcount, Summary");

    const json grouped = run(workbook("product_inventory.xlsx"), "", "Category");
    EXPECT_EQ(grouped["row_count"], 30) << grouped.dump();
    EXPECT_EQ(grouped["group_by_sort_column"], "Stock");
    EXPECT_EQ(grouped["top_1"]["Category"], "Accessory");
    EXPECT_DOUBLE_EQ(grouped["top_1"]["Price_total"].get<double>(), 811.99);
}

TEST_F(DataAnalysisTest, WhatItCannotReadIsNamedWithTheNextStep) {
    EXPECT_NE(run((dir_ / "nowhere.csv").u8string()).value("error", "").find("File not found"), std::string::npos);
    EXPECT_NE(run(dir_.u8string()).value("error", "").find("File not found"), std::string::npos) << "a folder is not a file";
    EXPECT_NE(run(file("photo.PNG", "x")).value("error", "").find("is an image, not a spreadsheet"), std::string::npos);
    EXPECT_NE(run(file("old.xls", "x")).value("error", "").find("Save it as .xlsx or CSV"), std::string::npos);
    EXPECT_NE(run(file("notes.txt", "a,b\n1,2\n")).value("error", "").find("Unsupported file type: .txt"), std::string::npos);
    EXPECT_NE(run(file("broken.xlsx", "not a zip")).value("error", "").find("Error reading Excel file"), std::string::npos);
    const json type = run(file("t.csv", "a,b\n1,2\n"), "everything");
    EXPECT_NE(type.value("error", "").find("Unknown analysis_type 'everything'"), std::string::npos) << type.dump();
    for (const json& r : {run((dir_ / "nowhere.csv").u8string()), type}) {
        EXPECT_EQ(r.value("status", ""), "error");
        EXPECT_EQ(r.value("operation", ""), "analyze_data_file");
    }
}

TEST_F(DataAnalysisTest, TheToolReadsOnlyAndIsOnDemand) {
    ToolRegistry reg;
    reg.registerTool(DataAnalysis::analyzeDataFile());
    const ToolInfo* tool = reg.findTool("analyze_data_file");
    ASSERT_NE(tool, nullptr);
    EXPECT_TRUE(tool->onDemand);
    EXPECT_EQ(tool->policy, ToolPolicy::ALLOW);
    const std::string path = file("tx.csv", kTransactions);
    const std::string before = kTransactions;
    const json r = reg.executeTool("analyze_data_file", {{"file_path", path}, {"analysis_type", "spending"}, {"group_by", "Category"}});
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_TRUE(r.contains("spending_analysis"));
    EXPECT_FALSE(r.contains("summary"));
    std::ifstream in(path, std::ios::binary);
    EXPECT_EQ(std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>()), before);
    EXPECT_EQ(reg.executeTool("analyze_data_file", json::object()).value("status", ""), "error") << "file_path is required";
}
