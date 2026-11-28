// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>
#include <string>

#include "../agents/gaiacpp/scratchpad_tools.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct TempDb {
    fs::path dir;
    TempDb() {
        std::mt19937_64 rng(std::random_device{}());
        dir = fs::temp_directory_path() / testsupport::perProcess("gaia-scratchpad-" + std::to_string(rng()));
        fs::create_directories(dir);
    }
    ~TempDb() {
        std::error_code ec;
        fs::remove_all(dir, ec);
    }
    std::string path() const { return (dir / "scratchpad.db").u8string(); }
};

std::string refusal(const std::function<void()>& call) {
    try {
        call();
    } catch (const std::invalid_argument& e) {
        return e.what();
    }
    return "";
}

}  // namespace

TEST(Scratchpad, TablesAreFilledQueriedListedAndDropped) {
    TempDb db;
    Scratchpad pad(db.path());

    EXPECT_EQ(pad.createTable("sales", "day TEXT, amount REAL, units INTEGER"),
              "Table 'sales' created with columns: day TEXT, amount REAL, units INTEGER");
    EXPECT_EQ(pad.insertRows("sales", json::array({{{"day", "mon"}, {"amount", 10.5}, {"units", 2}},
                                                   {{"day", "tue"}, {"amount", 4.25}, {"units", 1}},
                                                   {{"day", "tue"}, {"amount", nullptr}, {"units", 3}}})),
              "Inserted 3 row(s) into 'sales'; it now holds 3 row(s).");

    const std::string totals =
        pad.query("SELECT day, SUM(amount) AS total, SUM(units) AS units FROM scratch_sales GROUP BY day ORDER BY day");
    EXPECT_NE(totals.find("day | total | units"), std::string::npos) << totals;
    EXPECT_NE(totals.find("mon | 10.5  | 2"), std::string::npos) << totals;
    EXPECT_NE(totals.find("tue | 4.25  | 4"), std::string::npos) << totals;
    EXPECT_NE(totals.find("(2 rows returned)"), std::string::npos) << totals;

    EXPECT_NE(pad.query("SELECT amount FROM scratch_sales WHERE units = 3").find("None"), std::string::npos)
        << "a NULL reads as None, as in the Python agent";
    EXPECT_EQ(pad.query("SELECT * FROM scratch_sales WHERE units > 99"), "Query returned no results.");

    const std::string listed = pad.listTables();
    EXPECT_NE(listed.find("sales (3 rows)"), std::string::npos) << listed;
    EXPECT_NE(listed.find("Columns: day (TEXT), amount (REAL), units (INTEGER)"), std::string::npos) << listed;

    EXPECT_EQ(pad.dropTable("sales"), "Table 'sales' dropped.");
    EXPECT_EQ(pad.dropTable("sales"), "Table 'sales' does not exist.");
    EXPECT_EQ(pad.listTables(), "No scratchpad tables exist yet. Use create_table to create one.");
}

// Totals come out too large when rows land on top of a table an earlier chat left behind.
TEST(Scratchpad, ATableFromEarlierWorkSaysWhatItAlreadyHolds) {
    TempDb db;
    {
        Scratchpad first(db.path());
        first.createTable("ledger", "amount REAL");
        first.insertRows("ledger", json::array({{{"amount", 1}}, {{"amount", 2}}}));
    }
    Scratchpad later(db.path());
    const std::string again = later.createTable("ledger", "amount REAL");
    EXPECT_NE(again.find("already exists"), std::string::npos) << again;
    EXPECT_NE(again.find("It already holds 2 row(s) from earlier work"), std::string::npos) << again;

    const std::string different = refusal([&] { later.createTable("ledger", "amount TEXT, note TEXT"); });
    EXPECT_NE(different.find("already exists with different columns (amount REAL)"), std::string::npos) << different;
}

TEST(Scratchpad, AQueryCanOnlyRead) {
    TempDb db;
    Scratchpad pad(db.path());
    pad.createTable("t", "n INTEGER");
    pad.insertRows("t", json::array({{{"n", 1}}}));
    std::ofstream(db.dir / "other.db") << "";

    for (const std::string& sql :
         {std::string("DELETE FROM scratch_t"), std::string("DROP TABLE scratch_t"),
          std::string("SELECT 1; DROP TABLE scratch_t"), std::string("INSERT INTO scratch_t VALUES (2)"),
          std::string("WITH x AS (SELECT 1) DELETE FROM scratch_t"), std::string("PRAGMA writable_schema = 1"),
          "ATTACH DATABASE '" + (db.dir / "other.db").u8string() + "' AS other",
          std::string("SELECT load_extension('x')")}) {
        EXPECT_FALSE(refusal([&] { pad.query(sql); }).empty()) << "ran: " << sql;
    }
    EXPECT_NE(pad.query("SELECT COUNT(*) AS n FROM scratch_t").find("1"), std::string::npos)
        << "the table is untouched";
    // A column or a text value that merely looks like a keyword is still a read.
    pad.createTable("log", "update_note TEXT");
    pad.insertRows("log", json::array({{{"update_note", "DROP everything"}}}));
    EXPECT_NE(pad.query("SELECT update_note FROM scratch_log WHERE update_note = 'DROP everything'")
                  .find("DROP everything"),
              std::string::npos);
}

TEST(Scratchpad, ColumnDefinitionsCannotCarryASecondStatement) {
    TempDb db;
    Scratchpad pad(db.path());
    for (const char* columns : {"id INTEGER); DROP TABLE scratch_x; --", "id INTEGER -- note", "id INTEGER /* x */",
                                "id INTEGER (", "id", "1st TEXT", "id NOTATYPE", "id INTEGER, ID TEXT", "", "  "}) {
        EXPECT_FALSE(refusal([&] { pad.createTable("x", columns); }).empty()) << "accepted: " << columns;
    }
    EXPECT_NO_THROW(pad.createTable("ok", "id INTEGER PRIMARY KEY, price DECIMAL(10,2) DEFAULT 0, name VARCHAR(40), "
                                          "CHECK (price >= 0)"));
}

TEST(Scratchpad, NamesRowsAndBatchesAreChecked) {
    TempDb db;
    Scratchpad pad(db.path());
    pad.createTable("t", "n INTEGER");

    for (const char* name : {"", "1table", "my table", "t;DROP", "scratch-t", "naïve"}) {
        EXPECT_FALSE(refusal([&] { pad.createTable(name, "n INTEGER"); }).empty()) << "accepted: " << name;
    }
    EXPECT_NE(refusal([&] { pad.createTable(std::string(65, 'a'), "n INTEGER"); }).find("65 characters"),
              std::string::npos);
    EXPECT_NE(refusal([&] { pad.insertRows("missing", json::array({{{"n", 1}}})); }).find("does not exist"),
              std::string::npos);
    EXPECT_FALSE(refusal([&] { pad.insertRows("t", json::object()); }).empty());
    EXPECT_FALSE(refusal([&] { pad.insertRows("t", json::array()); }).empty());
    EXPECT_FALSE(refusal([&] { pad.insertRows("t", json::array({1, 2})); }).empty());
    EXPECT_FALSE(refusal([&] { pad.insertRows("t", json::array({{{"n; DROP", 1}}})); }).empty());

    // One bad row keeps the whole batch out.
    const std::string unknown = refusal([&] { pad.insertRows("t", json::array({{{"n", 1}}, {{"nope", 2}}})); });
    EXPECT_NE(unknown.find("No rows were inserted"), std::string::npos) << unknown;
    EXPECT_EQ(pad.query("SELECT * FROM scratch_t"), "Query returned no results.");

    json many = json::array();
    for (std::size_t i = 0; i <= Scratchpad::kMaxInsertRowsPerCall; ++i) many.push_back({{"n", 1}});
    EXPECT_NE(refusal([&] { pad.insertRows("t", many); }).find("Split into batches"), std::string::npos);
}

TEST(Scratchpad, ALongResultIsCountedInFullAndShownInPart) {
    TempDb db;
    Scratchpad pad(db.path());
    pad.createTable("n", "v INTEGER");
    json rows = json::array();
    for (int i = 0; i < 1500; ++i) rows.push_back({{"v", i}});
    pad.insertRows("n", rows);
    const std::string out = pad.query("SELECT v FROM scratch_n ORDER BY v");
    EXPECT_NE(out.find("(1500 rows returned; the first 1000 are shown"), std::string::npos) << out.substr(out.size() - 160);
    EXPECT_EQ(out.find("\n1000 "), std::string::npos) << "row 1000 is past what is shown";
}

// A recursion with no end would otherwise hold the turn until the process is killed.
TEST(Scratchpad, AQueryThatNeverEndsIsStoppedWhenTheTurnIs) {
    TempDb db;
    bool stop = false;
    Scratchpad pad(db.path(), [&stop] { return stop; });
    pad.createTable("t", "n INTEGER");
    stop = true;
    const std::string why = refusal(
        [&] { pad.query("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT x FROM c"); });
    EXPECT_NE(why.find("The query was stopped"), std::string::npos) << why;
    stop = false;
    EXPECT_NE(pad.query("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 5) SELECT SUM(x) AS s FROM c")
                  .find("15"),
              std::string::npos)
        << "a recursion that ends still runs";
}

TEST(ScratchpadTools, TheFiveToolsRunWithoutAskingAndReportRefusalsAsErrors) {
    TempDb db;
    ToolRegistry reg;
    registerScratchpadTools(reg, db.path());
    for (const char* name : {"create_table", "insert_data", "query_data", "list_tables", "drop_table"}) {
        ASSERT_NE(reg.findTool(name), nullptr) << name;
        EXPECT_EQ(reg.findTool(name)->policy, ToolPolicy::ALLOW) << name;
    }
    EXPECT_EQ(reg.executeTool("create_table", json{{"table_name", "t"}, {"columns", "n INTEGER, label TEXT"}})["status"],
              "success");
    // `data` arrives as a JSON string from most models, and as an array from some.
    EXPECT_EQ(reg.executeTool("insert_data", json{{"table_name", "t"}, {"data", R"([{"n": 1, "label": "a"}])"}})["status"],
              "success");
    EXPECT_EQ(reg.executeTool("insert_data", json{{"table_name", "t"}, {"data", json::array({{{"n", 2}}})}})["status"],
              "success");
    const json bad = reg.executeTool("insert_data", json{{"table_name", "t"}, {"data", "not json"}});
    EXPECT_EQ(bad["status"], "error");
    EXPECT_NE(bad["error"].get<std::string>().find("Invalid JSON"), std::string::npos);

    const json sum = reg.executeTool("query_data", json{{"sql", "SELECT SUM(n) AS total FROM scratch_t"}});
    EXPECT_EQ(sum["status"], "success");
    EXPECT_NE(sum["result"].get<std::string>().find("3"), std::string::npos);
    EXPECT_EQ(reg.executeTool("query_data", json{{"sql", "DROP TABLE scratch_t"}})["status"], "error");
    EXPECT_NE(reg.executeTool("list_tables", json::object())["result"].get<std::string>().find("t (2 rows)"),
              std::string::npos);
}

TEST(ScratchpadTools, ADatabaseThatCantBeOpenedIsThatCallsErrorNamingTheFile) {
    TempDb db;
    const fs::path blocked = db.dir / "not-a-folder";
    std::ofstream(blocked) << "a file where a folder should be";
    ToolRegistry reg;
    registerScratchpadTools(reg, (blocked / "scratchpad.db").u8string());

    const json r = reg.executeTool("list_tables", json::object());
    EXPECT_EQ(r["status"], "error");
    EXPECT_NE(r["error"].get<std::string>().find("could not be opened"), std::string::npos) << r.dump();
    EXPECT_NE(r["error"].get<std::string>().find("not-a-folder"), std::string::npos) << r.dump();
}
