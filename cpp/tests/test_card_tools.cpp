// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <map>
#include <set>

#include "../agents/gaiacpp/card_tools.h"

using namespace gaia;

namespace {
json call(const std::string& name, const json& args) {
    for (const ToolInfo& tool : skillCardTools()) {
        if (tool.name == name) return tool.callback(args);
    }
    ADD_FAILURE() << "no tool " << name;
    return nullptr;
}
std::string error(const json& result) {
    EXPECT_FALSE(result.value("ok", true)) << result.dump();
    return result.value("error", "");
}
}  // namespace

TEST(CardTools, TheSevenToolsCarryThePythonNamesAndBelongToTheirSkill) {
    std::set<std::string> names;
    for (const ToolInfo& tool : skillCardTools()) {
        names.insert(tool.name);
        EXPECT_EQ(tool.policy, ToolPolicy::ALLOW) << tool.name;
        EXPECT_FALSE(tool.description.empty());
    }
    EXPECT_EQ(names, (std::set<std::string>{"guides_show_recipe", "guides_show_workout", "guides_show_how_to",
                                            "guides_show_checklist", "guides_show_itinerary",
                                            "calculators_show_tip_calculator", "calculators_show_loan_calculator"}));
    EXPECT_EQ(cardToolSkill("guides_show_recipe"), "guides");
    EXPECT_EQ(cardToolSkill("calculators_show_loan_calculator"), "calculators");
    EXPECT_EQ(cardToolSkill("file_read"), "");
    EXPECT_EQ(cardToolSkill("guides_other"), "");
    EXPECT_EQ(cardToolName("guides", "show_recipe"), "guides_show_recipe");
    EXPECT_EQ(cardToolName("guides", "build_deck"), "");
    EXPECT_EQ(cardToolName("slides", "show_recipe"), "");
}

TEST(CardTools, ARecipeBecomesAGuideCardWithThePythonFields) {
    const json out = call("guides_show_recipe", {{"title", "Banana bread"},
                                                 {"servings", 4},
                                                 {"ingredients", {"2 cups flour", "3 bananas"}},
                                                 {"steps", {"Mix", "Bake 50 minutes"}}});
    ASSERT_TRUE(out.value("ok", false)) << out.dump();
    EXPECT_NE(out.value("message", "").find("Do not repeat the list or the steps."), std::string::npos);
    EXPECT_EQ(out["data"], (json{{"kind", "guide"},
                                 {"guideType", "recipe"},
                                 {"title", "Banana bread"},
                                 {"description", ""},
                                 {"notes", ""},
                                 {"servings", 4},
                                 {"items", {"2 cups flour", "3 bananas"}},
                                 {"steps", {"Mix", "Bake 50 minutes"}}}));
    json card;
    EXPECT_EQ(cardFor("guides_show_recipe", out, card), "guide");
    EXPECT_EQ(card, out["data"]);
}

TEST(CardTools, EachGuideMapsItsOwnArgumentsOntoItemsAndSteps) {
    const json workout = call("guides_show_workout", {{"title", "Upper body"}, {"exercises", {"Push-ups: 3 sets"}}});
    EXPECT_EQ(workout["data"]["guideType"], "workout");
    EXPECT_EQ(workout["data"]["items"], json::array());
    EXPECT_EQ(workout["data"]["steps"], json::array({"Push-ups: 3 sets"}));
    EXPECT_TRUE(workout["data"]["servings"].is_null());

    const json howto = call("guides_show_how_to",
                            {{"title", "Fix a tube"}, {"steps", {"Remove the wheel"}}, {"materials", {"Tire levers"}}});
    EXPECT_EQ(howto["data"]["guideType"], "howto");
    EXPECT_EQ(howto["data"]["items"], json::array({"Tire levers"}));

    const json list = call("guides_show_checklist", {{"title", "Camping"}, {"items", {"Tent", "Stove"}}});
    EXPECT_EQ(list["data"]["guideType"], "checklist");
    EXPECT_EQ(list["data"]["steps"], json::array());

    const json trip = call("guides_show_itinerary",
                           {{"title", "Lisbon"}, {"days", {"Day 1 - Alfama"}}, {"packing", nullptr}, {"notes", "Book early"}});
    EXPECT_EQ(trip["data"]["guideType"], "itinerary");
    EXPECT_EQ(trip["data"]["steps"], json::array({"Day 1 - Alfama"}));
    EXPECT_EQ(trip["data"]["notes"], "Book early");
}

TEST(CardTools, ABadGuideIsRefusedWithTheFixAndTheToolsOwnName) {
    const json ok = {{"title", "Soup"}, {"servings", 2}, {"ingredients", {"Water"}}, {"steps", {"Boil"}}};
    const auto with = [&](const char* key, const json& value) {
        json args = ok;
        args[key] = value;
        return error(call("guides_show_recipe", args));
    };
    EXPECT_NE(with("title", "  ").find("guides_show_recipe needs a title of 1 to 120 characters"), std::string::npos);
    EXPECT_NE(with("title", std::string(121, 'x')).find("got 121 characters"), std::string::npos);
    EXPECT_NE(with("servings", 0).find("servings as a whole number from 1 to 99; got 0"), std::string::npos);
    EXPECT_NE(with("servings", 2.5).find("whole number"), std::string::npos);
    EXPECT_NE(with("servings", true).find("whole number"), std::string::npos);
    EXPECT_NE(with("ingredients", "flour").find("ingredients must be a list of strings"), std::string::npos);
    EXPECT_NE(with("steps", json::array()).find("needs at least one entry in steps"), std::string::npos);
    EXPECT_NE(with("steps", json::array({"Boil", ""})).find("steps[1] is empty"), std::string::npos);
    EXPECT_NE(with("steps", json::array({7})).find("steps[0] is a number, not a string"), std::string::npos);
    EXPECT_NE(with("steps", json::array({std::string(501, 'x')})).find("is 501 characters and the limit is 500"),
              std::string::npos);
    EXPECT_NE(with("steps", json(std::vector<std::string>(61, "x"))).find("has 61 lines and the limit is 60"),
              std::string::npos);
    EXPECT_NE(with("notes", 3).find("notes must be text"), std::string::npos);
    EXPECT_NE(error(call("guides_show_checklist", {{"title", "Empty"}, {"items", json::array()}}))
                  .find("needs at least one entry in items"),
              std::string::npos);
    // Characters, not bytes: 120 two-byte letters is a valid title.
    std::string accented;
    for (int i = 0; i < 120; ++i) accented += "\xC3\xA9";
    EXPECT_TRUE(call("guides_show_recipe", [&] { json a = ok; a["title"] = accented; return a; }()).value("ok", false));
}

TEST(CardTools, ATipCalculatorTakesItsDefaultsAndTheWireNames) {
    const json out = call("calculators_show_tip_calculator", {{"bill", 84.5}});
    ASSERT_TRUE(out.value("ok", false)) << out.dump();
    EXPECT_EQ(out["data"], (json{{"kind", "calculator"},
                                 {"calculator", "tip"},
                                 {"title", ""},
                                 {"currency", "USD"},
                                 {"inputs", {{"bill", 84.5}, {"tipPercent", 18.0}, {"people", 1}}}}));
    EXPECT_TRUE(out["data"]["inputs"]["people"].is_number_integer());
    json card;
    EXPECT_EQ(cardFor("calculators_show_tip_calculator", out, card), "calculator");

    const json euro = call("calculators_show_tip_calculator",
                           {{"bill", 60}, {"tip_percent", 20}, {"people", 3.0}, {"currency", "eur"}, {"title", "Dinner"}});
    EXPECT_EQ(euro["data"]["currency"], "EUR");
    EXPECT_EQ(euro["data"]["inputs"]["people"], 3);
}

TEST(CardTools, ALoanCalculatorKeepsTheFullPriceAndChecksTheDownPayment) {
    const json out = call("calculators_show_loan_calculator",
                          {{"price", 300000}, {"annual_rate_percent", 6.5}, {"years", 30}, {"down_payment", 60000}});
    ASSERT_TRUE(out.value("ok", false)) << out.dump();
    EXPECT_EQ(out["data"]["inputs"],
              (json{{"amount", 300000}, {"annualRatePercent", 6.5}, {"years", 30}, {"downPayment", 60000}}));
    EXPECT_NE(error(call("calculators_show_loan_calculator",
                         {{"price", 1000}, {"annual_rate_percent", 5}, {"years", 2}, {"down_payment", 1000}}))
                  .find("needs down_payment less than price (1000); got 1000"),
              std::string::npos);
}

TEST(CardTools, ABadCalculatorArgumentIsRefusedWithAnExample) {
    EXPECT_NE(error(call("calculators_show_tip_calculator", {{"bill", 0}}))
                  .find("needs bill as a number above 0 to 1e+09; got 0. Send e.g. bill=84.5."),
              std::string::npos);
    EXPECT_NE(error(call("calculators_show_tip_calculator", json::object())).find("needs bill as a number"),
              std::string::npos);
    EXPECT_NE(error(call("calculators_show_tip_calculator", {{"bill", "84"}})).find("got \"84\""), std::string::npos);
    EXPECT_NE(error(call("calculators_show_tip_calculator", {{"bill", 10}, {"people", 2.5}}))
                  .find("people as a whole number from 1 to 50"),
              std::string::npos);
    EXPECT_NE(error(call("calculators_show_tip_calculator", {{"bill", 10}, {"tip_percent", 101}})).find("from 0 to 100"),
              std::string::npos);
    EXPECT_NE(error(call("calculators_show_tip_calculator", {{"bill", 10}, {"currency", "dollars"}}))
                  .find("currency must be a 3-letter ISO code"),
              std::string::npos);
    EXPECT_NE(error(call("calculators_show_loan_calculator", {{"price", 1000}, {"years", 2}}))
                  .find("needs annual_rate_percent as a number"),
              std::string::npos);
}

TEST(CardTools, OnlyASuccessfulResultOfACardToolDrawsACard) {
    json card;
    const json good = call("guides_show_checklist", {{"title", "Camping"}, {"items", {"Tent"}}});
    EXPECT_EQ(cardFor("file_read", good, card), "");
    EXPECT_TRUE(card.is_null());
    EXPECT_EQ(cardFor("guides_show_checklist", {{"ok", false}, {"error", "no"}}, card), "");
    EXPECT_EQ(cardFor("guides_show_checklist", {{"ok", true}, {"data", {{"kind", "calculator"}}}}, card), "");
    EXPECT_EQ(cardFor("guides_show_checklist", "text", card), "");
    EXPECT_EQ(cardFor("calculators_show_tip_calculator", good, card), "") << "a guide payload under a calculator tool";
}

TEST(CardTools, AnAppHelpResultDrawsItsCardFromNamesOnly) {
    const json result = {{"status", "success"},
                         {"sections", json::array()},
                         {"app_card",
                          {{"kind", "app_help"},
                           {"items", {{{"setting", "memory"}}, {{"open", "settings.permissions.full_access"}}}},
                           {"label", "not passed on"}}}};
    json card;
    EXPECT_EQ(cardFor("app_help", result, card), "app_help");
    EXPECT_EQ(card, (json{{"kind", "app_help"},
                          {"items", {{{"setting", "memory"}}, {{"open", "settings.permissions.full_access"}}}}}));
}

TEST(CardTools, AnAppHelpCardThatIsNotWellFormedDrawsNothing) {
    json card;
    const auto with = [](json items) {
        return json{{"status", "success"}, {"app_card", {{"kind", "app_help"}, {"items", std::move(items)}}}};
    };
    EXPECT_EQ(cardFor("app_help", {{"status", "success"}}, card), "") << "no card in the result";
    EXPECT_EQ(cardFor("app_help", with(json::array()), card), "") << "nothing to draw";
    EXPECT_EQ(cardFor("app_help", with({{{"setting", "memory"}, {"value", true}}}), card), "") << "a value";
    EXPECT_EQ(cardFor("app_help", with({{{"setting", json::array({"memory"})}}}), card), "") << "not a name";
    EXPECT_EQ(cardFor("app_help", with({{{"url", "https://example.com"}}}), card), "") << "neither kind";
    EXPECT_EQ(cardFor("app_help", with(json::array({{{"open", "a"}}, {{"open", "b"}}, {{"open", "c"}},
                                                    {{"open", "d"}}, {{"open", "e"}}})),
                      card),
              "")
        << "more than four";
    EXPECT_EQ(cardFor("file_read", with({{{"setting", "memory"}}}), card), "") << "another tool's result";
    EXPECT_TRUE(card.is_null());
}
