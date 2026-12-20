// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/scratchpad_tools.h>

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
