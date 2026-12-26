// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/bookmark_tool.h>
#include <gaia/scratchpad_tools.h>
#include <gaia/database.h>
#include <gaia/approval_text.h>
#include "support/unique_temp.h"
#include <filesystem>

namespace gaia {
namespace {
class ScratchpadTest : public testing::Test {
protected:
    ToolRegistry tools;
    std::function<void()> clear = registerScratchpadTools(tools);
    json create() {
        return tools.executeTool("create_table", {{"table_name", "sales"},
            {"columns", "id INTEGER PRIMARY KEY, item TEXT NOT NULL, price REAL"}});
    }
    json insert(const std::string& data) {
        return tools.executeTool("insert_data", {{"table_name", "sales"}, {"data", data}});
    }
    json query(const std::string& sql) {
        return tools.executeTool("query_data", {{"sql", sql}});
    }
};

class SavedScratchpadTest : public testing::Test {
protected:
    const std::filesystem::path dir = std::filesystem::temp_directory_path() /
                                      testsupport::perProcess("gaia_saved_tables_test");
    const std::string path = (dir / "scratchpad.db").u8string();
    ToolRegistry tools;
    int asked = 0;
    void SetUp() override {
        std::filesystem::create_directories(dir);
        registerScratchpadTools(tools, [this] { return path; });
        tools.setConfirmCallback([this](const std::string&, const json&) {
            ++asked;
            return ToolConfirmResult::ALWAYS_ALLOW;
        });
    }
    void TearDown() override { std::filesystem::remove_all(dir); }
};

TEST(BookmarkTest, PreservesExistingMetadataAndFiltersPathsOnEveryRead) {
    namespace fs = std::filesystem;
    auto root = fs::temp_directory_path() / testsupport::perProcess("gaia_bookmark_test");
    fs::create_directories(root / "folder");
    const auto path = fs::canonical(root / "folder").u8string();
    const auto file = (root / "file_index.db").u8string();
    bool visible = true;
    ToolRegistry tools;
    registerBookmarkTool(tools, [&] { return file; }, [&](const std::string&) { return visible; });
    int asked = 0;
    tools.setConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    tools.preApprove("bookmark");
    auto call = [&](json args) { return tools.executeTool("bookmark", args); };
    EXPECT_EQ(call({{"path", path}})["status"], "error");
    EXPECT_EQ(call({{"action", "add"}, {"path", path}})["status"], "success");
    Database(file).run("UPDATE bookmarks SET category = ?", std::string("project"));
    EXPECT_EQ(call({{"action", "add"}, {"path", path}, {"label", "team's folder"}})["status"], "success");
    EXPECT_EQ(call(json::object())["bookmarks"].at(0)["label"], "team's folder");
    {
        Database db(file);
        auto q = db.prepare("SELECT category FROM bookmarks");
        ASSERT_TRUE(q.step());
        EXPECT_EQ(q.columnText(0), "project");
        EXPECT_FALSE(q.step());
    }
    visible = false;
    EXPECT_EQ(call(json::object())["bookmarks"], json::array());
    EXPECT_EQ(call({{"action", "remove"}, {"path", path}})["status"], "error");
    visible = true;
    EXPECT_EQ(call({{"action", "remove"}, {"path", path}})["status"], "success");
    EXPECT_EQ(call(json::object())["bookmarks"], json::array());
    EXPECT_EQ(asked, 4) << "adding and removing ask, listing never does";
    fs::remove_all(root);
}

TEST_F(SavedScratchpadTest, RejectsLinksToTheStoreOrItsJournalsBeforeOpening) {
    namespace fs = std::filesystem;
    const auto other = dir / "other.db";
    Database(other.u8string()).execute("CREATE TABLE scratch_other(value TEXT)");
    registerBookmarkTool(tools, [this] { return path; }, [](const auto&) { return true; });
    for (const char* suffix : {"", "-journal", "-wal", "-shm"}) {
        const auto target = fs::u8path(path + suffix);
        fs::create_hard_link(other, target);
        auto result = tools.executeTool("list_tables", {{"scope", "saved"}});
        EXPECT_EQ(result["status"], "error") << result.dump();
        EXPECT_NE(result.dump().find("unlinked"), std::string::npos) << result.dump();
        result = tools.executeTool("bookmark", json::object());
        EXPECT_NE(result.dump().find("unlinked"), std::string::npos) << result.dump();
        fs::remove(target);
        EXPECT_FALSE(fs::exists(fs::u8path(path)));
    }
    EXPECT_TRUE(Database(other.u8string()).tableExists("scratch_other"));
}

TEST_F(SavedScratchpadTest, AFileOrBookmarkTableNameDoesNotIdentifyAGaiaIndex) {
    registerBookmarkTool(tools, [this] { return path; }, [](const auto&) { return true; });
    const auto target = std::filesystem::canonical(dir).u8string();
    const json add = {{"action", "add"}, {"path", target}};
    const json remove = {{"action", "remove"}, {"path", target}};
    Database db(path);
    db.execute("CREATE TABLE files(value TEXT)");
    EXPECT_EQ(tools.executeTool("bookmark", add)["status"], "error");
    EXPECT_FALSE(db.tableExists("bookmarks"));
    db.execute("CREATE TABLE bookmarks(path TEXT, payload TEXT)");
    db.run("INSERT INTO bookmarks VALUES(?, 'keep')", target);
    EXPECT_EQ(tools.executeTool("bookmark", remove)["status"], "error");
    {
        auto rows = db.prepare("SELECT payload FROM bookmarks");
        ASSERT_TRUE(rows.step());
        EXPECT_EQ(rows.columnText(0), "keep");
    }
    db.execute("DROP TABLE bookmarks; CREATE TABLE bookmarks(id INTEGER PRIMARY KEY, path TEXT NOT NULL,"
               "label TEXT, category TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)");
    db.run("INSERT INTO bookmarks(path) VALUES(?),(?)", target, target);
    EXPECT_EQ(tools.executeTool("bookmark", remove)["status"], "error");
    auto count = db.prepare("SELECT count(*) FROM bookmarks");
    ASSERT_TRUE(count.step());
    EXPECT_EQ(count.columnInt(0), 2);
}

TEST_F(SavedScratchpadTest, RemovalUsesTheSameComparisonAsTheUniquePathIndex) {
    namespace fs = std::filesystem;
    registerBookmarkTool(tools, [this] { return path; }, [](const auto&) { return true; });
    Database db(path);
    db.execute("CREATE TABLE bookmarks(id INTEGER PRIMARY KEY, path TEXT NOT NULL COLLATE NOCASE,"
               "label TEXT, category TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);"
               "CREATE UNIQUE INDEX exact_paths ON bookmarks(path COLLATE BINARY)");
    const auto target = fs::canonical(dir) / "Example";
    const auto other = fs::canonical(dir) / "example";
    db.run("INSERT INTO bookmarks(path) VALUES(?),(?)", target.u8string(), other.u8string());
    auto result = tools.executeTool("bookmark", {{"action", "remove"}, {"path", target.u8string()}});
    ASSERT_EQ(result["status"], "success") << result.dump();
    auto rows = db.prepare("SELECT path FROM bookmarks");
    ASSERT_TRUE(rows.step());
    EXPECT_EQ(rows.columnText(0), other.u8string());
    EXPECT_FALSE(rows.step());
}

TEST_F(SavedScratchpadTest, RejectsUnrelatedDatabasesAndBookmarkTriggersWithoutChangingRows) {
    registerBookmarkTool(tools, [this] { return path; }, [](const auto&) { return true; });
    const json add = {{"action", "add"}, {"path", dir.u8string()}};
    Database db(path);
    db.execute("CREATE TABLE personal(value TEXT); INSERT INTO personal VALUES('keep')");
    EXPECT_EQ(tools.executeTool("bookmark", add)["status"], "error");
    EXPECT_FALSE(db.tableExists("bookmarks"));
    EXPECT_EQ(tools.executeTool("list_tables", {{"scope", "saved"}})["status"], "error");
    db.execute("ALTER TABLE personal RENAME TO files;"
               "CREATE TABLE bookmarks(id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, label TEXT, "
               "category TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);"
               "CREATE TRIGGER erase AFTER INSERT ON bookmarks BEGIN DELETE FROM files; END");
    EXPECT_EQ(tools.executeTool("bookmark", add)["status"], "error");
    auto rows = db.prepare("SELECT value FROM files");
    ASSERT_TRUE(rows.step());
    EXPECT_EQ(rows.columnText(0), "keep");
}

TEST_F(SavedScratchpadTest, ReopensAcrossSessionsAndNeverGrantsStandingConsent) {
    const json create = {{"scope", "saved"}, {"table_name", "sales"}, {"columns", "item TEXT UNIQUE"}};
    tools.preApprove("create_table");
    auto result = tools.executeTool("create_table", create);
    ASSERT_EQ(result["status"], "success") << result.dump();
    const json insert = {{"scope", "saved"}, {"table_name", "sales"}, {"data", R"([["pens"]])"}};
    ASSERT_EQ(tools.executeTool("insert_data", insert)["status"], "success");
    EXPECT_EQ(tools.executeTool("insert_data", insert)["status"], "error");
    EXPECT_EQ(asked, 3);
    EXPECT_TRUE(tools.executeTool("list_tables", json::object())["tables"].empty());
    EXPECT_EQ(asked, 3);
    ToolRegistry later;
    auto clear = registerScratchpadTools(later, [this] { return path; });
    const json saved = {{"scope", "saved"}};
    EXPECT_EQ(later.executeTool("drop_table", {{"scope", "saved"}, {"table_name", "sales"}})["status"], "error");
    later.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    clear();
    EXPECT_EQ(later.executeTool("list_tables", saved)["tables"][0]["rows"], 1);
    const json query = {{"scope", "saved"}, {"sql", "SELECT item FROM scratch_sales"}};
    EXPECT_EQ(later.executeTool("query_data", query)["rows"][0][0], "pens");
    const json drop = {{"scope", "saved"}, {"table_name", "sales"}};
    EXPECT_NE(approvalSummary("drop_table", drop, "").find("Permanently delete saved table sales"), std::string::npos);
    EXPECT_EQ(later.executeTool("drop_table", drop)["status"], "success");
    EXPECT_TRUE(tools.executeTool("list_tables", saved)["tables"].empty());
}

TEST_F(SavedScratchpadTest, ExistingTablesReportPriorRowsAndRefuseSchemaChanges) {
    Database db(path);
    db.execute("CREATE TABLE scratch_sales(item TEXT UNIQUE); INSERT INTO scratch_sales VALUES('pens')");
    json args = {{"scope", "saved"}, {"table_name", "sales"}, {"columns", "item TEXT UNIQUE"}};
    auto result = tools.executeTool("create_table", args);
    EXPECT_EQ(result["already_exists"], true) << result.dump();
    EXPECT_EQ(result["rows"], 1);
    args["columns"] = "item TEXT";
    EXPECT_EQ(tools.executeTool("create_table", args)["status"], "error");
    args["columns"] = "item INTEGER UNIQUE";
    EXPECT_EQ(tools.executeTool("create_table", args)["status"], "error");
}

TEST_F(SavedScratchpadTest, RefusesUnexpectedSchemaAndPreservesExistingRows) {
    Database db(path);
    db.execute("CREATE TABLE scratch_sales(item TEXT); INSERT INTO scratch_sales VALUES('pens');"
               "CREATE TRIGGER erase AFTER INSERT ON scratch_sales BEGIN DELETE FROM scratch_sales; END");
    const json insert = {{"scope", "saved"}, {"table_name", "sales"}, {"data", R"([["paper"]])"}};
    EXPECT_EQ(tools.executeTool("insert_data", insert)["status"], "error");
    auto rows = db.prepare("SELECT item FROM scratch_sales");
    ASSERT_TRUE(rows.step());
    EXPECT_EQ(rows.columnText(0), "pens");
    EXPECT_FALSE(rows.step());
}

TEST_F(SavedScratchpadTest, DenialDoesNotCreateFileOrUseChatTables) {
    tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    EXPECT_NE(tools.executeTool("create_table", {{"scope", "saved"}, {"table_name", "sales"}, {"columns", "item TEXT"}})["status"],
              "success");
    EXPECT_EQ(tools.executeTool("list_tables", {{"scope", "unknown"}})["status"], "error");
    EXPECT_FALSE(std::filesystem::exists(path));
}

TEST_F(ScratchpadTest, MixedBatchesKeepTypesAndSupportAggregation) {
    ASSERT_EQ(create()["status"], "success");
    auto result = insert(R"([[null,"apple",3.5],{"price":2,"item":"apple","id":null},[3,"pear",null]])");
    ASSERT_EQ(result["total_rows"], 3) << result;
    auto answer = query("SELECT item, sum(price) AS total FROM scratch_sales GROUP BY item ORDER BY item");
    EXPECT_EQ(answer["columns"], json::array({"item","total"}));
    EXPECT_EQ(answer["rows"], json::parse(R"([["apple",5.5],["pear",null]])"));
    auto list = tools.executeTool("list_tables", json::object());
    EXPECT_EQ(list["tables"][0]["rows"], 3);
    EXPECT_EQ(list["tables"][0]["columns"][1]["name"], "item");
    EXPECT_EQ(tools.executeTool("drop_table", {{"table_name","sales"}})["status"], "success");
    EXPECT_TRUE(tools.executeTool("list_tables", json::object())["tables"].empty());
}

TEST_F(ScratchpadTest, RejectsPartialWritesAndKeepsValuesSeparateFromSql) {
    ASSERT_EQ(create()["status"], "success");
    EXPECT_EQ(insert(R"([[1,"x",3],[1,"x",4]])")["status"], "error");
    EXPECT_EQ(insert(R"([[1,"x",3],[2,"x"]])")["status"], "error");
    EXPECT_EQ(insert(R"([[1,"x",3],{"id":2,"x":4,"price":3}])")["status"], "error");
    EXPECT_EQ(insert(R"([[1,"'); DROP TABLE scratch_sales; --",1]])")["total_rows"], 1);
    EXPECT_EQ(query("SELECT COUNT(*) FROM scratch_sales")["rows"][0][0], 1);
}

TEST_F(ScratchpadTest, OnlyOneReadOfScratchTablesIsAllowed) {
    ASSERT_EQ(create()["status"], "success");
    for (auto sql : {"DROP TABLE scratch_sales", "ATTACH ':memory:' AS other", "PRAGMA database_list",
                     "SELECT * FROM sqlite_schema", "SELECT * FROM pragma_database_list",
                     "SELECT load_extension('missing')", "SELECT 1; DELETE FROM scratch_sales",
                     "WITH t AS (SELECT 1) DELETE FROM scratch_sales", "SELECT ?"})
        EXPECT_EQ(query(sql)["status"], "error") << sql;
    EXPECT_EQ(tools.executeTool("create_table", {{"table_name", "test"}, {"columns", "a TEXT); DROP TABLE scratch_sales;--"}})["status"], "error");
    EXPECT_EQ(tools.executeTool("drop_table", {{"table_name","sales; SELECT 1"}})["status"], "error");
    EXPECT_EQ(insert(R"([[1,"still here",1]])")["total_rows"], 1);
}

TEST_F(ScratchpadTest, TableLifetimeIsBoundToOneConversation) {
    ASSERT_EQ(create()["status"], "success");
    ToolRegistry second;
    registerScratchpadTools(second);
    EXPECT_TRUE(second.executeTool("list_tables", json::object())["tables"].empty());
    clear();
    EXPECT_TRUE(tools.executeTool("list_tables", json::object())["tables"].empty());
    EXPECT_EQ(create()["status"], "success");
}
}  // namespace
}  // namespace gaia
