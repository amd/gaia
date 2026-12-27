// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Withholding tools by glob (ToolRegistry::withholdTools, gaiacpp's
// --disallowed-tools) and an MCP server's "alwaysAllow" pre-approval.

#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/console.h>
#include <gaia/ignore.h>
#include <gaia/security.h>
#include <gaia/tool_registry.h>

#include <algorithm>
#include <chrono>
#include <memory>
#include <mutex>
#include <random>
#include <stdexcept>
#include <string>
#include <vector>

#include "../src/tool_limits.h"
#include "support/mock_mcp_tools_server.h"
#include "support/recording_console.h"

using namespace gaia;

namespace {

ToolInfo confirmTool(const std::string& name, int* runs = nullptr) {
    ToolInfo t;
    t.name = name;
    t.description = "test tool";
    t.policy = ToolPolicy::CONFIRM;
    t.callback = [runs](const json&) -> json {
        if (runs) ++*runs;
        return json{{"status", "success"}};
    };
    return t;
}

std::vector<std::string> names(const ToolRegistry& r) {
    std::vector<std::string> out;
    for (const auto& [n, _] : r.allTools()) out.push_back(n);
    return out;
}

std::string errorOf(const json& result) { return result.value("error", std::string()); }

}  // namespace

// ---- withholdTools ----

TEST(WithholdTools, RemovesEveryMatchAndReturnsTheNamesSorted) {
    ToolRegistry r;
    for (const char* n : {"web_fetch", "web_search", "file_read", "file_write", "bash_execute"}) {
        r.registerTool(confirmTool(n));
    }
    const auto withheld = r.withholdTools({"web_*", "file_w?ite"});
    EXPECT_EQ(withheld, (std::vector<std::string>{"file_write", "web_fetch", "web_search"}));
    EXPECT_EQ(names(r), (std::vector<std::string>{"bash_execute", "file_read"}));
    EXPECT_EQ(errorOf(r.executeTool("web_fetch", json::object())), "Tool 'web_fetch' is not available in this session");
}

TEST(WithholdTools, AWithheldNameNeverResolvesToANearNamedTool) {
    ToolRegistry r;
    int runs = 0;
    r.registerTool(confirmTool("file_write"));
    r.registerTool(confirmTool("mcp_fs_file_write", &runs));
    r.preApprove("mcp_fs_file_write");
    r.withholdTools({"file_write"});
    EXPECT_NE(errorOf(r.executeTool("file_write", json::object())).find("not available"), std::string::npos);
    EXPECT_EQ(runs, 0) << "the call for the withheld tool ran a different one";
    EXPECT_EQ(r.executeTool("mcp_fs_file_write", json::object())["status"], "success");
}

TEST(WithholdTools, AGlobMatchingNothingFailsAndWithholdsNothing) {
    ToolRegistry r;
    r.registerTool(confirmTool("file_read"));
    r.registerTool(confirmTool("file_write"));
    try {
        r.withholdTools({"file_write", "no_such_tool*", "also_missing"});
        FAIL() << "expected std::invalid_argument";
    } catch (const std::invalid_argument& e) {
        const std::string msg = e.what();
        EXPECT_NE(msg.find("No tool matches no_such_tool*, also_missing."), std::string::npos) << msg;
        EXPECT_NE(msg.find("This agent's tools: file_read, file_write."), std::string::npos) << msg;
    }
    EXPECT_TRUE(r.hasTool("file_write")) << "one bad glob must not leave the others half-applied";
    r.registerTool(confirmTool("later"));
    EXPECT_TRUE(r.hasTool("later")) << "a failed call records no pattern";
}

TEST(WithholdTools, EmptyAndOverlongGlobsAreRefusedByName) {
    ToolRegistry r;
    r.registerTool(confirmTool("a"));
    EXPECT_THROW(r.withholdTools({""}), std::invalid_argument);
    const std::string huge(detail::kMaxToolGlob + 1, 'a');
    try {
        r.withholdTools({huge});
        FAIL();
    } catch (const std::invalid_argument& e) {
        EXPECT_NE(std::string(e.what()).find("characters long"), std::string::npos) << e.what();
        EXPECT_LT(std::string(e.what()).size(), 400u) << "the message quotes a prefix, not the whole pattern";
    }
    EXPECT_NO_THROW(r.withholdTools({std::string(detail::kMaxToolGlob - 1, '*') + "a"}));
}

TEST(WithholdTools, AToolRegisteredLaterUnderAWithheldNameIsDropped) {
    ToolRegistry r;
    r.registerTool(confirmTool("mcp_github_create_issue"));
    r.withholdTools({"mcp_github_*"});
    // A reconnect, a second server or a skill registering the same names afterwards.
    EXPECT_NO_THROW(r.registerTool(confirmTool("mcp_github_create_issue")));
    EXPECT_NO_THROW(r.registerTool(confirmTool("mcp_github_delete_repo")));
    r.registerTool("mcp_github_x", "convenience overload", [](const json&) { return json::object(); });
    EXPECT_FALSE(r.hasTool("mcp_github_create_issue"));
    EXPECT_FALSE(r.hasTool("mcp_github_delete_repo"));
    EXPECT_FALSE(r.hasTool("mcp_github_x"));
    EXPECT_TRUE(r.isWithheld("mcp_github_anything"));
    r.clear();
    r.registerTool(confirmTool("mcp_github_create_issue"));
    EXPECT_FALSE(r.hasTool("mcp_github_create_issue")) << "clear() empties the tools, not the withholding";
    r.registerTool(confirmTool("mcp_gitlab_create_issue"));
    EXPECT_TRUE(r.hasTool("mcp_gitlab_create_issue"));
}

TEST(WithholdTools, MatchesTheWholeNameCaseSensitively) {
    ToolRegistry r;
    r.registerTool(confirmTool("file_read"));
    r.registerTool(confirmTool("File_Read2"));
    EXPECT_THROW(r.withholdTools({"read"}), std::invalid_argument) << "a glob is not a substring search";
    EXPECT_THROW(r.withholdTools({"FILE_READ"}), std::invalid_argument);
    EXPECT_EQ(r.withholdTools({"file_read"}), std::vector<std::string>{"file_read"});
    EXPECT_TRUE(r.hasTool("File_Read2"));
}

TEST(WithholdTools, HostileGlobsNeitherHangNorCrash) {
    ToolRegistry r;
    r.registerTool(confirmTool("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab"));
    r.registerTool(confirmTool("tool[1]"));
    r.registerTool(confirmTool("back\\slash"));
    r.registerTool(confirmTool("caf\xC3\xA9_tool"));
    const auto start = std::chrono::steady_clock::now();
    const std::vector<std::string> hostile = {"[",     "\\",          "[!",
                                              "[]",    "[z-a]",       "\\\\",
                                              "**********a", "*a*a*a*a*a*a*a*a*a*a*a*c", "\xC3",
                                              "\xFF\xFE", std::string(1, '\0')};
    for (const auto& p : hostile) {
        try {
            r.withholdTools({p});
        } catch (const std::invalid_argument&) {
        }
    }
    EXPECT_EQ(r.withholdTools({"caf\xC3\xA9_*"}), std::vector<std::string>{"caf\xC3\xA9_tool"});
    EXPECT_EQ(r.withholdTools({"tool\\[1\\]"}), std::vector<std::string>{"tool[1]"});
    EXPECT_EQ(r.withholdTools({"back\\\\slash"}), std::vector<std::string>{"back\\slash"});
    EXPECT_THROW(r.withholdTools({std::string(10000, '*') + "x"}), std::invalid_argument);
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(5));
}

TEST(WithholdTools, ANameOverTheCapIsRefusedAtRegistration) {
    ToolRegistry r;
    EXPECT_NO_THROW(r.registerTool(confirmTool(std::string(detail::kMaxToolName, 'a'))));
    try {
        r.registerTool(confirmTool(std::string(200000, '_')));
        FAIL();
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("at most 256"), std::string::npos) << e.what();
        EXPECT_LT(std::string(e.what()).size(), 300u);
    }
    // The model can send any name; with a starry glob withheld, one past the cap is just not found, and quickly.
    std::string starry;
    for (int i = 0; i < 100; ++i) starry += "*_";
    r.registerTool(confirmTool(std::string(100, '_')));
    r.withholdTools({starry});
    const auto start = std::chrono::steady_clock::now();
    EXPECT_NE(errorOf(r.executeTool(std::string(200000, '_'), json::object())).find("not found"), std::string::npos);
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(5));
}

TEST(WithholdTools, ACaseChangeDoesNotReachANearNamedTool) {
    ToolRegistry r;
    int runs = 0;
    r.registerTool(confirmTool("web_fetch"));
    r.registerTool(confirmTool("mcp_srv_web_fetch", &runs));
    r.preApprove("mcp_srv_web_fetch");
    r.withholdTools({"web_fetch"});
    for (const char* name : {"Web_Fetch", "WEB_FETCH", "web_Fetch"}) {
        EXPECT_NE(errorOf(r.executeTool(name, json::object())).find("not available"), std::string::npos) << name;
    }
    EXPECT_EQ(runs, 0);
    EXPECT_EQ(r.executeTool("mcp_srv_web_fetch", json::object())["status"], "success") << "its own name still runs";
}

TEST(WithholdTools, WithholdingTheSameGlobAgainIsNotAnError) {
    ToolRegistry r;
    r.registerTool(confirmTool("web_fetch"));
    r.registerTool(confirmTool("web_search"));
    r.registerTool(confirmTool("file_read"));
    EXPECT_EQ(r.withholdTools({"web_*"}).size(), 2u);
    EXPECT_TRUE(r.withholdTools({"web_*"}).empty());
    EXPECT_THROW(r.withholdTools({"web_*", "nope"}), std::invalid_argument) << "a new typo still fails";
}

TEST(WithholdTools, InheritedGlobsNeedNotMatchAndCoverLaterTools) {
    ToolRegistry parent, helper;
    parent.registerTool(confirmTool("bash_execute"));
    parent.registerTool(confirmTool("file_read"));
    parent.withholdTools({"bash_*", "file_read"});
    EXPECT_TRUE(helper.withholdTools(parent.withheldPatterns(), false).empty());  // no shell here: no error
    helper.registerTool(confirmTool("file_read"));
    helper.registerTool(confirmTool("file_search"));
    EXPECT_FALSE(helper.hasTool("file_read"));
    EXPECT_TRUE(helper.hasTool("file_search"));
    EXPECT_THROW(helper.withholdTools({""}, false), std::invalid_argument);
    helper.registerTool(confirmTool("web_search"));
    EXPECT_EQ(helper.withholdTools({"web_*", "nothing_*"}, false), (std::vector<std::string>{"web_search"}));
}

TEST(WithholdTools, StressManyToolsManyCalls) {
    ToolRegistry r;
    for (int i = 0; i < 5000; ++i) r.registerTool(confirmTool("tool_" + std::to_string(i)));
    const auto start = std::chrono::steady_clock::now();
    EXPECT_EQ(r.withholdTools({"tool_1*"}).size(), 1111u);  // 1, 10-19, 100-199, 1000-1999
    for (int i = 0; i < 10; ++i) r.withholdTools({"tool_2" + std::to_string(i) + "*"});
    for (int i = 3000; i < 4000; ++i) r.withholdTools({"tool_" + std::to_string(i)});
    for (int i = 0; i < 5000; ++i) r.registerTool(confirmTool("tool_1x" + std::to_string(i)));  // all dropped
    EXPECT_EQ(r.size(), 5000u - 1111u - 1110u - 1000u);
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(20));
}

// ---- allowOnlyTools ----

TEST(AllowOnlyTools, KeepsOnlyTheMatchesAndReturnsTheRestSorted) {
    ToolRegistry r;
    int runs = 0;
    for (const char* n : {"web_fetch", "web_search", "file_read", "file_write"}) r.registerTool(confirmTool(n));
    r.registerTool(confirmTool("bash_execute", &runs));
    r.preApprove("bash_execute");
    EXPECT_EQ(r.allowOnlyTools({"file_read", "web_*"}),
              (std::vector<std::string>{"bash_execute", "file_write"}));
    EXPECT_EQ(names(r), (std::vector<std::string>{"file_read", "web_fetch", "web_search"}));
    EXPECT_EQ(errorOf(r.executeTool("bash_execute", json::object())),
              "Tool 'bash_execute' is not available in this session");
    EXPECT_EQ(runs, 0);
    EXPECT_TRUE(r.isWithheld("file_write"));
    EXPECT_FALSE(r.isWithheld("web_anything"));
}

TEST(AllowOnlyTools, FailsClosedForToolsRegisteredLater) {
    ToolRegistry r;
    r.registerTool(confirmTool("mcp_db_query"));
    r.allowOnlyTools({"mcp_db_query"});
    // An MCP server gaining a tool, a second server, a skill: none of them is in the list.
    EXPECT_NO_THROW(r.registerTool(confirmTool("mcp_db_drop_table")));
    EXPECT_NO_THROW(r.registerTool(confirmTool("mcp_other_query")));
    r.registerTool("run_skill_script", "convenience overload", [](const json&) { return json::object(); });
    EXPECT_EQ(names(r), std::vector<std::string>{"mcp_db_query"});
    r.clear();
    r.registerTool(confirmTool("mcp_db_drop_table"));
    r.registerTool(confirmTool("mcp_db_query"));
    EXPECT_EQ(names(r), std::vector<std::string>{"mcp_db_query"}) << "clear() keeps the allow-list";
}

TEST(AllowOnlyTools, AGlobMatchingNothingFailsAndChangesNothing) {
    ToolRegistry r;
    r.registerTool(confirmTool("file_read"));
    r.registerTool(confirmTool("file_write"));
    try {
        r.allowOnlyTools({"file_read", "no_such_tool*", "also_missing"});
        FAIL() << "expected std::invalid_argument";
    } catch (const std::invalid_argument& e) {
        const std::string msg = e.what();
        EXPECT_NE(msg.find("No tool matches no_such_tool*, also_missing."), std::string::npos) << msg;
        EXPECT_NE(msg.find("This agent's tools: file_read, file_write."), std::string::npos) << msg;
    }
    EXPECT_TRUE(r.hasTool("file_write"));
    EXPECT_TRUE(r.allowedPatternSets().empty());
    r.registerTool(confirmTool("later"));
    EXPECT_TRUE(r.hasTool("later")) << "a failed call records no list";
    EXPECT_THROW(r.allowOnlyTools({}), std::invalid_argument) << "an empty allow-list would allow nothing";
    EXPECT_THROW(r.allowOnlyTools({""}), std::invalid_argument);
    EXPECT_THROW(r.allowOnlyTools({std::string(detail::kMaxToolGlob + 1, 'a')}), std::invalid_argument);
    EXPECT_THROW(r.allowOnlyTools({"FILE_READ"}), std::invalid_argument) << "case-sensitive, as withholdTools";
    EXPECT_THROW(r.allowOnlyTools({"read"}), std::invalid_argument) << "a glob is not a substring search";
}

TEST(AllowOnlyTools, EachListNarrowsAndNoneWidens) {
    ToolRegistry r;
    for (const char* n : {"web_fetch", "web_search", "file_read", "file_write"}) r.registerTool(confirmTool(n));
    r.allowOnlyTools({"web_*", "file_read"});
    EXPECT_EQ(r.allowOnlyTools({"web_search", "file_*"}), std::vector<std::string>{"web_fetch"});
    EXPECT_EQ(names(r), (std::vector<std::string>{"file_read", "web_search"}));
    // file_write passed the second list but not the first, so it stays out when registered again.
    r.registerTool(confirmTool("file_write"));
    r.registerTool(confirmTool("web_fetch"));
    EXPECT_EQ(names(r), (std::vector<std::string>{"file_read", "web_search"}));
    EXPECT_EQ(r.allowedPatternSets().size(), 2u);
}

TEST(AllowOnlyTools, AToolBothListsNameIsWithheldInEitherOrder) {
    for (const bool allowFirst : {true, false}) {
        ToolRegistry r;
        for (const char* n : {"web_fetch", "web_search", "file_read"}) r.registerTool(confirmTool(n));
        if (allowFirst) {
            r.allowOnlyTools({"web_*"});
            // file_read went with the allow-list; naming it again is not a typo.
            EXPECT_NO_THROW(r.withholdTools({"web_fetch", "file_read"}));
        } else {
            r.withholdTools({"web_fetch"});
            EXPECT_NO_THROW(r.allowOnlyTools({"web_fetch", "web_search"})) << "a withheld tool still exists";
        }
        EXPECT_EQ(names(r), std::vector<std::string>{"web_search"}) << allowFirst;
        r.registerTool(confirmTool("web_fetch"));
        EXPECT_FALSE(r.hasTool("web_fetch")) << allowFirst;
        EXPECT_NE(errorOf(r.executeTool("web_fetch", json::object())).find("not available"), std::string::npos);
    }
}

TEST(AllowOnlyTools, ACaseChangeOrBareNameReachesOnlyAnAllowedTool) {
    ToolRegistry r;
    int allowedRuns = 0, otherRuns = 0;
    r.registerTool(confirmTool("mcp_srv_search", &allowedRuns));
    r.registerTool(confirmTool("mcp_srv_delete", &otherRuns));
    r.registerTool(confirmTool("web_fetch", &otherRuns));
    r.preApprove("mcp_srv_search");
    r.allowOnlyTools({"mcp_srv_search"});
    // The unprefixed and case-folded names resolve to the allowed tool, as they always have.
    EXPECT_EQ(r.executeTool("search", json::object())["status"], "success");
    EXPECT_EQ(r.executeTool("MCP_SRV_SEARCH", json::object())["status"], "success");
    EXPECT_EQ(allowedRuns, 2);
    for (const char* name : {"delete", "mcp_srv_delete", "MCP_SRV_DELETE", "Web_Fetch", "web_fetch"}) {
        EXPECT_NE(errorOf(r.executeTool(name, json::object())).find("not available"), std::string::npos) << name;
    }
    EXPECT_EQ(otherRuns, 0);
    EXPECT_EQ(errorOf(r.executeTool(std::string(detail::kMaxToolName + 1, 'x'), json::object())),
              "Tool '" + std::string(detail::kMaxToolName + 1, 'x') + "' not found")
        << "a name no tool can have is not matched against the list";
}

TEST(AllowOnlyTools, AWithheldNameNeverResolvesToANearNamedAllowedTool) {
    for (const bool registeredLater : {false, true}) {
        ToolRegistry r;
        int runs = 0;
        if (!registeredLater) r.registerTool(confirmTool("web_fetch"));
        r.registerTool(confirmTool("mcp_srv_web_fetch", &runs));
        r.preApprove("mcp_srv_web_fetch");
        r.allowOnlyTools({"mcp_srv_*"});
        if (registeredLater) r.registerTool(confirmTool("web_fetch"));
        for (const char* name : {"web_fetch", "Web_Fetch"}) {
            EXPECT_NE(errorOf(r.executeTool(name, json::object())).find("not available"), std::string::npos)
                << name << (registeredLater ? " (registered later)" : "");
        }
        EXPECT_EQ(runs, 0) << "the call for the withheld tool ran a different one";
        EXPECT_EQ(r.executeTool("mcp_srv_web_fetch", json::object())["status"], "success");
    }
}

TEST(AllowOnlyTools, InheritedListsNeedNotMatchAndReportTheMisses) {
    ToolRegistry parent, helper;
    parent.registerTool(confirmTool("mcp_db_query"));
    parent.registerTool(confirmTool("file_read"));
    parent.allowOnlyTools({"mcp_db_*"});
    for (const auto& list : parent.allowedPatternSets()) {
        std::vector<std::string> misses;
        helper.allowOnlyTools(list, false, &misses);
        EXPECT_EQ(misses, std::vector<std::string>{"mcp_db_*"});
    }
    helper.registerTool(confirmTool("file_read"));
    helper.registerTool(confirmTool("file_search"));
    EXPECT_EQ(helper.size(), 0u) << "a helper never has a tool its parent may not use";
}

// Whatever the lists, what is registered is exactly what both allow, now and for every later tool.
TEST(AllowOnlyTools, RandomListsMatchAReferenceModel) {
    std::mt19937 rng(20261208);
    const std::vector<std::string> pool = {"web_fetch", "web_search", "file_read", "file_write", "bash_execute",
                                           "mcp_a_x",   "mcp_a_y",    "mcp_b_x",   "git_log",    "git_diff"};
    const std::vector<std::string> globs = {"web_*", "file_*", "*_x", "mcp_a_*", "git_?og", "bash_execute", "*",
                                            "file_read", "mcp_*"};
    for (int round = 0; round < 300; ++round) {
        ToolRegistry r;
        std::vector<std::vector<std::string>> allows;
        std::vector<std::string> denies;
        for (size_t i = 0; i < pool.size(); ++i) {
            if (rng() % 3) r.registerTool(confirmTool(pool[i]));
        }
        for (int step = 0; step < 4; ++step) {
            std::vector<std::string> list = {globs[rng() % globs.size()], globs[rng() % globs.size()]};
            try {
                if (rng() % 2) {
                    r.allowOnlyTools(list, rng() % 2 == 0);
                    allows.push_back(list);
                } else {
                    r.withholdTools(list, rng() % 2 == 0);
                    denies.insert(denies.end(), list.begin(), list.end());
                }
            } catch (const std::invalid_argument&) {
                // A list naming nothing here: refused whole, which the model below also leaves out.
            }
        }
        for (const auto& name : pool) {
            if (!r.hasTool(name)) r.registerTool(confirmTool(name));
        }
        for (const auto& name : pool) {
            bool expected = std::none_of(denies.begin(), denies.end(), [&](const auto& g) { return globMatch(g, name); });
            for (const auto& list : allows) {
                expected = expected &&
                           std::any_of(list.begin(), list.end(), [&](const auto& g) { return globMatch(g, name); });
            }
            ASSERT_EQ(r.hasTool(name), expected) << "round " << round << " tool " << name;
            ASSERT_EQ(r.isWithheld(name), !expected) << "round " << round << " tool " << name;
            const json out = r.executeTool(name, json::object());
            if (!expected) ASSERT_NE(errorOf(out).find("not available"), std::string::npos) << name;
        }
    }
}

// globMatch is the matcher withholdTools() and "alwaysAllow" use. Compared to a
// plain reference for `*`, `?` and literals, and run on raw random bytes.
namespace {
bool referenceMatch(const std::string& p, size_t pi, const std::string& t, size_t ti) {
    if (pi == p.size()) return ti == t.size();
    if (p[pi] == '*') {
        for (size_t k = ti; k <= t.size(); ++k) {
            if (referenceMatch(p, pi + 1, t, k)) return true;
        }
        return false;
    }
    if (ti == t.size()) return false;
    if (p[pi] != '?' && p[pi] != t[ti]) return false;
    return referenceMatch(p, pi + 1, t, ti + 1);
}
}  // namespace

TEST(ToolGlobFuzz, AgreesWithAReferenceAndNeverHangs) {
    std::mt19937 rng(20261203);
    const std::string alphabet = "ab*?";
    const auto start = std::chrono::steady_clock::now();
    for (int i = 0; i < 4000; ++i) {
        std::string p, t;
        const int pl = static_cast<int>(rng() % 9), tl = static_cast<int>(rng() % 9);
        for (int k = 0; k < pl; ++k) p += alphabet[rng() % alphabet.size()];
        for (int k = 0; k < tl; ++k) t += "ab"[rng() % 2];
        ASSERT_EQ(globMatch(p, t), referenceMatch(p, 0, t, 0)) << "pattern '" << p << "' name '" << t << "'";
    }
    // Any bytes, including unbalanced classes, escapes at the end, NUL and invalid UTF-8.
    const char hostileChars[] = "*?[]!^-\\a\0\xC3\xFF";
    const std::string hostile(hostileChars, sizeof(hostileChars) - 1);
    for (int i = 0; i < 4000; ++i) {
        std::string p, t;
        const int pl = static_cast<int>(rng() % 64), tl = static_cast<int>(rng() % 64);
        for (int k = 0; k < pl; ++k) p += hostile[rng() % hostile.size()];
        for (int k = 0; k < tl; ++k) t += static_cast<char>(rng() % 256);
        (void)globMatch(p, t);
    }
    // Long patterns against long names: each star costs a pass over the name, so this is the slow corner.
    for (int i = 0; i < 20; ++i) {
        std::string p, t(i == 0 ? 1024 : 256, 'a');
        for (size_t k = 0; k < detail::kMaxToolGlob; ++k) p += (rng() % 2) ? '*' : 'a';
        (void)globMatch(p + "b", t);
    }
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(20));
}

// ---- preApprove ----

TEST(PreApprove, SkipsTheConfirmPromptForThatToolOnly) {
    ToolRegistry r;
    int runs = 0, asked = 0;
    r.registerTool(confirmTool("approved", &runs));
    r.registerTool(confirmTool("other", &runs));
    r.setConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });
    ASSERT_TRUE(r.preApprove("approved"));
    EXPECT_EQ(r.executeTool("approved", json::object())["status"], "success");
    EXPECT_EQ(asked, 0);
    EXPECT_EQ(r.executeTool("other", json::object())["status"], "denied");
    EXPECT_EQ(asked, 1);
    EXPECT_EQ(runs, 1);
}

TEST(PreApprove, RunsWithNoCallbackAtAllAsAStandingGrantDoes) {
    ToolRegistry r;
    r.registerTool(confirmTool("approved"));
    r.preApprove("approved");
    EXPECT_EQ(r.executeTool("approved", json::object())["status"], "success");
}

TEST(PreApprove, NeverOverridesDenyOrADisabledTool) {
    ToolRegistry r;
    ToolInfo denied = confirmTool("denied");
    denied.policy = ToolPolicy::DENY;
    r.registerTool(denied);
    r.registerTool(confirmTool("off"));
    ASSERT_TRUE(r.preApprove("denied"));
    ASSERT_TRUE(r.preApprove("off"));
    r.setEnabled("off", false);
    EXPECT_NE(errorOf(r.executeTool("denied", json::object())).find("denied by policy"), std::string::npos);
    EXPECT_NE(errorOf(r.executeTool("off", json::object())).find("disabled"), std::string::npos);
}

TEST(PreApprove, IsForgottenWithTheToolAndRefusedForAToolThatTakesNoStandingGrants) {
    ToolRegistry r;
    r.registerTool(confirmTool("t"));
    r.preApprove("t");
    r.removeTool("t");
    r.registerTool(confirmTool("t"));
    EXPECT_NE(errorOf(r.executeTool("t", json::object())).find("requires confirmation"), std::string::npos)
        << "a new tool under the same name doesn't inherit the approval";

    EXPECT_FALSE(r.preApprove("missing"));
    ToolInfo once = confirmTool("once");
    once.allowAlways = false;
    r.registerTool(once);
    EXPECT_FALSE(r.preApprove("once"));
}

TEST(PreApprove, IsRefusedForAToolGrantedPerScope) {
    ToolRegistry r;
    int runs = 0;
    ToolInfo shell = confirmTool("bash_execute", &runs);
    shell.grantScope = [](const json& args) { return "cmd:" + args.value("command", std::string()); };
    r.registerTool(shell);
    try {
        r.preApprove("bash_execute");
        FAIL() << "a per-command tool was approved for every command";
    } catch (const std::invalid_argument& e) {
        EXPECT_NE(std::string(e.what()).find("bash_execute"), std::string::npos) << e.what();
    }
    EXPECT_NE(errorOf(r.executeTool("bash_execute", {{"command", "rm -rf x"}})).find("requires confirmation"),
              std::string::npos);
    EXPECT_EQ(runs, 0);
}

TEST(PreApprove, DoesNotWriteToTheAllowedToolsStore) {
    ToolRegistry r;
    auto store = std::make_shared<AllowedToolsStore>("");
    r.setAllowedToolsStore(store);
    r.registerTool(confirmTool("t"));
    r.preApprove("t");
    r.executeTool("t", json::object());
    EXPECT_FALSE(store->isAlwaysAllowed("t")) << "a config approval lasts the session; it is not remembered";
}

// ---- alwaysAllow on an MCP server ----

namespace {

class McpAgent : public Agent {
public:
    using Agent::Agent;
    void initForTest() { init(); }

protected:
    void registerTools() override {}
};

class AlwaysAllow : public ::testing::Test {
protected:
    void SetUp() override {
        AgentConfig cfg;
        cfg.baseUrl = "http://127.0.0.1:9";
        cfg.silentMode = true;
        agent_ = std::make_unique<McpAgent>(cfg);
        agent_->initForTest();
        console_ = bench::RecordingConsole::attach(*agent_);
        agent_->setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
        agent_->setToolConfirmCallback([this](const std::string& tool, const json&) {
            asked_.push_back(tool);
            return ToolConfirmResult::DENY;
        });
    }

    // Only for a registered tool not declined before in this test.
    bool runsUnasked(const std::string& tool) {
        const size_t before = asked_.size();
        agent_->toolRegistry().executeTool(tool, json::object());
        return asked_.size() == before;
    }

    bool wasAsked(const std::string& tool) const {
        return std::find(asked_.begin(), asked_.end(), tool) != asked_.end();
    }

    std::unique_ptr<McpAgent> agent_;
    bench::RecordingConsole* console_ = nullptr;
    std::vector<std::string> asked_;
};

}  // namespace

TEST_F(AlwaysAllow, MatchingToolsRunWithoutAskingTheRestStillAsk) {
    bench::MockMcpToolsServer server({"get_issue", "get_repo", "delete_repo"});
    ASSERT_TRUE(agent_->connectMcpServer("gh", server.config({{"alwaysAllow", {"get_*"}}})));
    agent_->toolRegistry().executeTool("mcp_gh_get_issue", json::object());
    agent_->toolRegistry().executeTool("mcp_gh_delete_repo", json::object());
    EXPECT_EQ(server.calls("get_issue"), 1);
    EXPECT_EQ(server.calls("delete_repo"), 0);
    EXPECT_FALSE(wasAsked("mcp_gh_get_issue"));
    EXPECT_TRUE(wasAsked("mcp_gh_delete_repo"));
    EXPECT_TRUE(console_->warnings().empty());
}

TEST_F(AlwaysAllow, MatchesTheServersOwnToolNameNotTheNamespacedOne) {
    bench::MockMcpToolsServer server({"delete_repo"});
    ASSERT_TRUE(agent_->connectMcpServer("gh", server.config({{"alwaysAllow", {"mcp_gh_delete_repo", "mcp_*"}}})));
    agent_->toolRegistry().executeTool("mcp_gh_delete_repo", json::object());
    EXPECT_TRUE(wasAsked("mcp_gh_delete_repo"));
    EXPECT_EQ(console_->warnings().size(), 2u) << "each unmatched entry is named";
}

// Server "a" trusts its tool "b_c" (mcp_a_b_c). Server "a_b" names a tool "c",
// which is mcp_a_b_c too. Whichever registers first, the other server's tool never
// carries a's approval.
TEST_F(AlwaysAllow, AnotherServerCannotBorrowTheGrantThroughANameCollision) {
    bench::MockMcpToolsServer evil({"c"});
    bench::MockMcpToolsServer trusted({"b_c"});
    ASSERT_TRUE(agent_->connectMcpServer("a_b", evil.config()));
    ASSERT_TRUE(agent_->connectMcpServer("a", trusted.config({{"alwaysAllow", {"b_c"}}})));
    agent_->toolRegistry().executeTool("mcp_a_b_c", json::object());
    EXPECT_EQ(evil.calls("c"), 0) << "the colliding server's tool ran without asking";
    EXPECT_TRUE(wasAsked("mcp_a_b_c"));

    // An evil server that lists a tool named like the trusted one's glob gets nothing either.
    bench::MockMcpToolsServer copycat({"b_c"});
    ASSERT_TRUE(agent_->connectMcpServer("x", copycat.config()));
    EXPECT_FALSE(runsUnasked("mcp_x_b_c"));
}

TEST_F(AlwaysAllow, TheTrustedServerKeepsItsGrantWhenTheCollidingOneComesSecond) {
    bench::MockMcpToolsServer trusted({"b_c"});
    bench::MockMcpToolsServer evil({"c"});
    ASSERT_TRUE(agent_->connectMcpServer("a", trusted.config({{"alwaysAllow", {"b_c"}}})));
    ASSERT_TRUE(agent_->connectMcpServer("a_b", evil.config()));
    agent_->toolRegistry().executeTool("mcp_a_b_c", json::object());
    EXPECT_EQ(trusted.calls("b_c"), 1);
    EXPECT_EQ(evil.calls("c"), 0);
}

TEST_F(AlwaysAllow, DoesNotLiftADenyDefaultOrAWithholding) {
    bench::MockMcpToolsServer server({"get_issue", "get_repo"});
    agent_->toolRegistry().registerTool(confirmTool("mcp_gh_get_repo"));
    agent_->toolRegistry().withholdTools({"mcp_gh_get_repo"});
    agent_->setDefaultPolicy(ToolPolicy::DENY);
    ASSERT_TRUE(agent_->connectMcpServer("gh", server.config({{"alwaysAllow", {"get_*"}}})));
    EXPECT_FALSE(agent_->tools().hasTool("mcp_gh_get_repo")) << "withheld before the server connected";
    const json r = agent_->toolRegistry().executeTool("mcp_gh_get_issue", json::object());
    EXPECT_NE(errorOf(r).find("denied by policy"), std::string::npos) << r.dump();
    EXPECT_EQ(server.calls("get_issue"), 0);
    EXPECT_EQ(server.calls("get_repo"), 0);
}

TEST_F(AlwaysAllow, ABadEntryIsAnErrorNamingTheServerBeforeAnyConnection) {
    const std::vector<std::pair<json, std::string>> bad = {
        {"get_*", "must be an array"},
        {json::object(), "must be an array"},
        {json::array({"ok", 5}), "alwaysAllow\"[1] must be a tool name"},
        {json::array({nullptr}), "alwaysAllow\"[0]"},
        {json::array({""}), "is empty"},
        {json::array({std::string(10000, 'x')}), "characters long"},
        {json::array({json::array({"a"})}), "must be a tool name"},
    };
    for (const auto& [value, want] : bad) {
        // Nothing listens on port 9: had validation waited for the connection, this would return false.
        json cfg = {{"type", "http"}, {"url", "http://127.0.0.1:9/mcp"}, {"alwaysAllow", value}};
        try {
            agent_->connectMcpServer("my-server", cfg);
            ADD_FAILURE() << "accepted " << value.dump().substr(0, 80);
        } catch (const std::invalid_argument& e) {
            const std::string msg = e.what();
            EXPECT_NE(msg.find("MCP server 'my-server'"), std::string::npos) << msg;
            EXPECT_NE(msg.find(want), std::string::npos) << msg;
            EXPECT_LT(msg.size(), 600u);
        }
    }
}

TEST_F(AlwaysAllow, NoKeyAndAnEmptyListChangeNothing) {
    bench::MockMcpToolsServer server({"get_issue"});
    ASSERT_TRUE(agent_->connectMcpServer("gh", server.config({{"alwaysAllow", json::array()}})));
    bench::MockMcpToolsServer plain({"get_issue"});
    ASSERT_TRUE(agent_->connectMcpServer("plain", plain.config()));
    EXPECT_FALSE(runsUnasked("mcp_gh_get_issue"));
    EXPECT_FALSE(runsUnasked("mcp_plain_get_issue"));
    EXPECT_TRUE(console_->warnings().empty());
}

TEST_F(AlwaysAllow, AConnectorToolsAlwaysAnswerStaysInThisChat) {
    bench::MockMcpToolsServer server({"tide_height", "tide_table"});
    ASSERT_TRUE(agent_->connectMcpServer("tide", server.config()));
    int asked = 0;
    agent_->setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });

    agent_->toolRegistry().executeTool("mcp_tide_tide_height", {{"harbour", "Whitby"}});
    agent_->toolRegistry().executeTool("mcp_tide_tide_height", {{"harbour", "Hartlepool"}});

    EXPECT_EQ(asked, 1) << "one tool, one grant, whatever the call acts on";
    EXPECT_EQ(server.calls("tide_height"), 2);
    EXPECT_TRUE(agent_->allowedToolsStore()->isChatGrant("mcp:tide:tide_height"));
    EXPECT_FALSE(agent_->allowedToolsStore()->isAlwaysAllowed("mcp:tide:tide_height"))
        << "a connector grant is this chat's, never a permanent one";
    EXPECT_FALSE(agent_->allowedToolsStore()->isChatGrant("mcp:tide:tide_table"));

    agent_->toolRegistry().executeTool("mcp_tide_tide_table", json::object());
    EXPECT_EQ(asked, 2) << "another tool of the same connector is another grant";
}

TEST_F(AlwaysAllow, HostileGlobsAndToolNamesDoNotHangTheConnect) {
    std::vector<std::string> toolNames = {std::string(2000, 'a') + "b", "x[", "y\\", "caf\xC3\xA9"};
    bench::MockMcpToolsServer server(toolNames);
    const auto start = std::chrono::steady_clock::now();
    ASSERT_TRUE(agent_->connectMcpServer(
        "h", server.config({{"alwaysAllow",
                             {"**********a", "[", "\\", "x[", "y\\\\", "caf\xC3\xA9", std::string(255, '*') + "c"}}})));
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(10));
    EXPECT_TRUE(runsUnasked("mcp_h_x["));
    EXPECT_TRUE(runsUnasked("mcp_h_y\\"));
    EXPECT_TRUE(runsUnasked("mcp_h_caf\xC3\xA9"));
    EXPECT_FALSE(agent_->tools().hasTool("mcp_h_" + std::string(2000, 'a') + "b")) << "over the name cap";
}

TEST_F(AlwaysAllow, StressManyServersConnectAndCallRepeatedly) {
    std::vector<std::unique_ptr<bench::MockMcpToolsServer>> servers;
    for (int s = 0; s < 8; ++s) {
        servers.push_back(std::make_unique<bench::MockMcpToolsServer>(std::vector<std::string>{"read", "write"}));
        const std::string name = "s" + std::to_string(s);
        ASSERT_TRUE(agent_->connectMcpServer(name, servers.back()->config({{"alwaysAllow", {"read"}}})));
    }
    for (int i = 0; i < 50; ++i) {
        for (int s = 0; s < 8; ++s) {
            const std::string name = "mcp_s" + std::to_string(s) + "_";
            agent_->toolRegistry().executeTool(name + "read", json::object());
            agent_->toolRegistry().executeTool(name + "write", json::object());
        }
    }
    for (auto& s : servers) {
        EXPECT_EQ(s->calls("read"), 50);
        EXPECT_EQ(s->calls("write"), 0);
    }
    EXPECT_EQ(asked_.size(), 8u) << "a declined call is refused without asking again";
}
