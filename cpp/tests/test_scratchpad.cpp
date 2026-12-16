// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The scratchpad tables: what is stored, what is refused, and what a query may do.

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <memory>
#include <string>

#include <gaia/database.h>
#include <gaia/scratchpad.h>
#include <gaia/tool_registry.h>

using namespace gaia;
namespace fs = std::filesystem;

namespace {

class ScratchpadTest : public ::testing::Test {
protected:
    void SetUp() override {
        dir_ = fs::temp_directory_path() /
               ("gaia-scratchpad-" + std::to_string(::testing::UnitTest::GetInstance()->random_seed()) + "-" +
                ::testing::UnitTest::GetInstance()->current_test_info()->name());
        fs::remove_all(dir_);
        fs::create_directories(dir_);
        path_ = (dir_ / "scratchpad.db").u8string();
        pad_ = std::make_shared<Scratchpad>(path_);
        Scratchpad::registerTools(reg_, pad_);
    }
    void TearDown() override {
        pad_.reset();
        reg_ = ToolRegistry();
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }
    json call(const std::string& tool, const json& args = json::object()) { return reg_.executeTool(tool, args); }
    std::string refusal(const std::string& tool, const json& args) { return call(tool, args).value("error", ""); }
    void sales() {
        ASSERT_FALSE(call("create_table", {{"table_name", "sales"}, {"columns", "day TEXT, amount REAL, n INTEGER"}})
                         .contains("error"));
        ASSERT_FALSE(call("insert_data",
                          {{"table_name", "sales"},
                           {"data", R"([{"day":"mon","amount":1.5,"n":1},{"day":"tue","amount":2.5,"n":2}])"}})
                         .contains("error"));
    }

    fs::path dir_;
    std::string path_;
    std::shared_ptr<Scratchpad> pad_;
    ToolRegistry reg_;
};

}  // namespace

TEST_F(ScratchpadTest, NothingIsWrittenUntilATableIsAskedFor) {
    EXPECT_FALSE(fs::exists(path_)) << "building the tools must not create the file";
    for (const auto& name : Scratchpad::toolNames()) {
        const ToolInfo* t = reg_.findTool(name);
        ASSERT_NE(t, nullptr) << name;
        EXPECT_TRUE(t->onDemand) << name;
        EXPECT_EQ(t->policy, ToolPolicy::ALLOW) << name;
    }
    const json none = call("list_tables");
    EXPECT_EQ(none["count"], 0) << none.dump();
    EXPECT_NE(none.value("message", "").find("create_table"), std::string::npos);
}

TEST_F(ScratchpadTest, RowsGoInAsObjectsOrArraysAndComeBackFromASelect) {
    sales();
    const json more = call("insert_data", {{"table_name", "sales"}, {"data", json::array({json::array({"wed", 4, 3})})}});
    EXPECT_EQ(more["inserted"], 1) << more.dump();
    EXPECT_EQ(more["rows"], 3);
    EXPECT_NE(more.value("message", "").find("it now holds 3 row(s)"), std::string::npos);

    const json r = call("query_data", {{"sql", "SELECT day, amount, n FROM scratch_sales ORDER BY n;"}});
    ASSERT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(r["columns"], json::array({"day", "amount", "n"}));
    EXPECT_EQ(r["rows"], json::array({{"mon", 1.5, 1}, {"tue", 2.5, 2}, {"wed", 4.0, 3}}));
    EXPECT_EQ(r["row_count"], 3);
    EXPECT_FALSE(r["truncated"].get<bool>());

    const json sum = call("query_data", {{"sql", "select sum(amount) as total, count(*) as n from scratch_sales"}});
    EXPECT_EQ(sum["rows"], json::array({{8.0, 3}})) << sum.dump();

    const json tables = call("list_tables");
    ASSERT_EQ(tables["count"], 1);
    EXPECT_EQ(tables["tables"][0]["name"], "sales");
    EXPECT_EQ(tables["tables"][0]["query_as"], "scratch_sales");
    EXPECT_EQ(tables["tables"][0]["rows"], 3);
    EXPECT_EQ(tables["tables"][0]["columns"][1], (json{{"name", "amount"}, {"type", "REAL"}}));
}

TEST_F(ScratchpadTest, ThePythonAgentsFileIsTheSameFile) {
    // What gaiapy's ScratchpadService leaves: a scratch_ table in a WAL database.
    {
        Database db(path_);
        db.execute("CREATE TABLE scratch_notes (id INTEGER PRIMARY KEY, body TEXT)");
        db.run("INSERT INTO scratch_notes (body) VALUES (?)", "from python");
        db.execute("CREATE TABLE other_thing (x TEXT)");
    }
    const json tables = call("list_tables");
    ASSERT_EQ(tables["count"], 1) << "only scratch_ tables are the scratchpad's: " << tables.dump();
    EXPECT_EQ(tables["tables"][0]["name"], "notes");
    const json added = call("insert_data", {{"table_name", "notes"}, {"data", R"([[null, "from gaiacpp"]])"}});
    EXPECT_EQ(added["rows"], 2) << added.dump();
    EXPECT_EQ(call("query_data", {{"sql", "SELECT body FROM scratch_notes ORDER BY id"}})["rows"],
              json::array({{"from python"}, {"from gaiacpp"}}));
}

TEST_F(ScratchpadTest, AnExistingTableKeepsItsColumnsAndSaysWhatItHolds) {
    sales();
    const std::string same =
        call("create_table", {{"table_name", "sales"}, {"columns", "day text,  amount real, n integer"}})
            .value("message", "");
    EXPECT_NE(same.find("already exists"), std::string::npos) << same;
    EXPECT_NE(same.find("already holds 2 row(s)"), std::string::npos) << same;

    const std::string different = refusal("create_table", {{"table_name", "sales"}, {"columns", "day TEXT, total REAL"}});
    EXPECT_NE(different.find("different columns (day TEXT, amount REAL, n INTEGER)"), std::string::npos) << different;
    EXPECT_NE(different.find("drop_table"), std::string::npos);

    EXPECT_NE(call("drop_table", {{"table_name", "sales"}}).value("message", "").find("dropped"), std::string::npos);
    EXPECT_NE(call("drop_table", {{"table_name", "sales"}}).value("message", "").find("does not exist"),
              std::string::npos);
    EXPECT_EQ(call("list_tables")["count"], 0);
}

TEST_F(ScratchpadTest, BadNamesAndColumnsAreRefusedWithTheRule) {
    const std::string name = refusal("create_table", {{"table_name", "2024 sales!"}, {"columns", "a TEXT"}});
    EXPECT_NE(name.find("For example: 't_2024_sales_'"), std::string::npos) << name;
    EXPECT_NE(refusal("create_table", {{"table_name", std::string(65, 'a')}, {"columns", "a TEXT"}}).find("limit is 64"),
              std::string::npos);
    EXPECT_NE(refusal("create_table", {{"table_name", ""}, {"columns", "a TEXT"}}).find("cannot be empty"),
              std::string::npos);

    for (const char* bad : {"a TEXT); DROP TABLE scratch_x; --", "a TEXT -- note", "a TEXT /* x */", "a TEXT)",
                            "a WIDGET", "a", "1a TEXT", "a TEXT, A INTEGER", ""}) {
        EXPECT_FALSE(refusal("create_table", {{"table_name", "t"}, {"columns", bad}}).empty()) << bad;
    }
    EXPECT_EQ(call("list_tables")["count"], 0) << "a refused definition creates nothing";

    const json ok = call("create_table",
                         {{"table_name", "t"},
                          {"columns", "id INTEGER PRIMARY KEY, name VARCHAR(40) NOT NULL, price DECIMAL(10,2) "
                                      "DEFAULT 0, CHECK (price >= 0), UNIQUE (name)"}});
    EXPECT_FALSE(ok.contains("error")) << ok.dump();
}

TEST_F(ScratchpadTest, AnInsertIsAllOrNothingAndSaysWhichRowWasWrong) {
    sales();
    const std::string wrongWidth = refusal("insert_data", {{"table_name", "sales"}, {"data", "[[\"thu\", 1]]"}});
    EXPECT_NE(wrongWidth.find("has 2 value(s), but table 'sales' has 3 columns: day, amount, n"), std::string::npos)
        << wrongWidth;

    const std::string unknown =
        refusal("insert_data", {{"table_name", "sales"}, {"data", R"([{"day":"thu"},{"dya":"fri"}])"}});
    EXPECT_NE(unknown.find("Row 1 was refused, so nothing was inserted"), std::string::npos) << unknown;
    EXPECT_EQ(pad_->rowCount("sales"), 2) << "the good first row was rolled back";

    EXPECT_NE(refusal("insert_data", {{"table_name", "sales"}, {"data", R"([{"day; DROP":1}])"}})
                  .find("invalid column name"),
              std::string::npos);
    EXPECT_NE(refusal("insert_data", {{"table_name", "sales"}, {"data", R"([{"day":["a","b"]}])"}})
                  .find("holds a list or an object"),
              std::string::npos);
    EXPECT_NE(refusal("insert_data", {{"table_name", "sales"}, {"data", "[1, 2]"}}).find("Item 0 is not"),
              std::string::npos);
    EXPECT_NE(refusal("insert_data", {{"table_name", "sales"}, {"data", "{not json"}}).find("should be array"),
              std::string::npos);
    EXPECT_NE(refusal("insert_data", {{"table_name", "sales"}, {"data", "[]"}}).find("empty"), std::string::npos);
    EXPECT_NE(refusal("insert_data", {{"table_name", "sales"}, {"data", "{}"}}).find("should be array"),
              std::string::npos);
    EXPECT_NE(refusal("insert_data", {{"table_name", "nope"}, {"data", "[[1]]"}}).find("does not exist"),
              std::string::npos);

    json many = json::array();
    for (size_t i = 0; i <= Scratchpad::kMaxInsertRowsPerCall; ++i) many.push_back(json::array({"d", 1, 1}));
    EXPECT_NE(refusal("insert_data", {{"table_name", "sales"}, {"data", many}}).find("Split into batches"),
              std::string::npos);
    EXPECT_EQ(pad_->rowCount("sales"), 2);
}

TEST_F(ScratchpadTest, AQueryCanOnlyRead) {
    sales();
    for (const char* bad :
         {"DELETE FROM scratch_sales", "select 1; drop table scratch_sales", "SELECT * FROM scratch_sales; DELETE FROM scratch_sales",
          "SELECT 1 WHERE (drop)", "PRAGMA journal_mode=DELETE", "select * from pragma_table_info('scratch_sales'); pragma x",
          "ATTACH DATABASE 'x.db' AS x", "SELECT 1 FROM (ATTACH)", "WITH t AS (SELECT 1) DELETE FROM scratch_sales",
          "  update scratch_sales set n = 0", ""}) {
        EXPECT_FALSE(refusal("query_data", {{"sql", bad}}).empty()) << bad;
    }
    EXPECT_EQ(pad_->rowCount("sales"), 2);

    // A keyword inside a string or as part of a longer name is only data.
    const json literal = call(
        "query_data", {{"sql", "SELECT 'DROP; DELETE' AS note, n AS update_count FROM scratch_sales WHERE day <> 'it''s; drop'"}});
    ASSERT_FALSE(literal.contains("error")) << literal.dump();
    EXPECT_EQ(literal["row_count"], 2);

    const std::string missing = refusal("query_data", {{"sql", "SELECT * FROM sales"}});
    EXPECT_NE(missing.find("no such table"), std::string::npos) << missing;
    EXPECT_NE(missing.find("scratch_ prefix"), std::string::npos) << missing;
    EXPECT_EQ(missing.find(dir_.filename().u8string()), std::string::npos) << "no file path in the refusal: " << missing;
}

TEST_F(ScratchpadTest, AWriteThatGetsPastTheWordCheckStillCannotChangeTheFile) {
    sales();
    // The connection a query runs on is read-only, whatever the text check let through.
    Database::Options readOnly;
    readOnly.readOnly = true;
    Database ro(path_, readOnly);
    EXPECT_THROW(ro.execute("DELETE FROM scratch_sales"), DatabaseError);
    EXPECT_EQ(pad_->rowCount("sales"), 2);
}

TEST_F(ScratchpadTest, ALongResultIsCutAndCounted) {
    ASSERT_FALSE(call("create_table", {{"table_name", "n"}, {"columns", "i INTEGER"}}).contains("error"));
    json rows = json::array();
    for (int i = 0; i < 700; ++i) rows.push_back(json::array({i}));
    ASSERT_EQ(call("insert_data", {{"table_name", "n"}, {"data", rows}})["inserted"], 700);
    const json r = call("query_data", {{"sql", "SELECT i FROM scratch_n ORDER BY i"}});
    EXPECT_EQ(r["rows"].size(), Scratchpad::kMaxReturnedRows);
    EXPECT_EQ(r["row_count"], 700);
    EXPECT_TRUE(r["truncated"].get<bool>());
    EXPECT_NE(r.value("note", "").find("first 500 of 700"), std::string::npos) << r.value("note", "");
}

TEST_F(ScratchpadTest, ARunawayQueryIsStoppedAndSaysSo) {
    ASSERT_FALSE(call("create_table", {{"table_name", "n"}, {"columns", "i INTEGER"}}).contains("error"));
    json rows = json::array();
    for (int i = 0; i < 2000; ++i) rows.push_back(json::array({i}));
    ASSERT_EQ(call("insert_data", {{"table_name", "n"}, {"data", rows}})["inserted"], 2000);
    try {
        pad_->query("SELECT count(*) FROM scratch_n a, scratch_n b, scratch_n c, scratch_n d", 300);
        FAIL() << "a join of 16 trillion rows finished";
    } catch (const ScratchpadRefusal& e) {
        EXPECT_NE(std::string(e.what()).find("was stopped"), std::string::npos) << e.what();
    }
    EXPECT_EQ(call("query_data", {{"sql", "SELECT count(*) FROM scratch_n"}})["rows"], json::array({{2000}}))
        << "the scratchpad still answers afterwards";
}

TEST_F(ScratchpadTest, ADamagedFileIsSetAsideAndTheCallSaysSo) {
    std::ofstream(path_, std::ios::binary) << std::string(4096, 'x');
    const json r = call("create_table", {{"table_name", "t"}, {"columns", "a TEXT"}});
    ASSERT_FALSE(r.contains("error")) << r.dump();
    EXPECT_NE(r.value("notice", "").find("was damaged"), std::string::npos) << r.dump();
    EXPECT_TRUE(fs::exists(path_ + ".damaged")) << "the old bytes are kept, not deleted";
    EXPECT_FALSE(call("list_tables").contains("notice")) << "said once";
    EXPECT_EQ(call("list_tables")["count"], 1);
}

TEST_F(ScratchpadTest, TheTableCountIsCapped) {
    {
        Database db(path_);
        for (int i = 0; i < Scratchpad::kMaxTables; ++i) {
            db.execute("CREATE TABLE scratch_t" + std::to_string(i) + " (a TEXT)");
        }
    }
    EXPECT_NE(refusal("create_table", {{"table_name", "one_more"}, {"columns", "a TEXT"}}).find("Table limit reached"),
              std::string::npos);
    EXPECT_FALSE(call("create_table", {{"table_name", "t0"}, {"columns", "a TEXT"}}).contains("error"))
        << "an existing table is not a new one";
}
