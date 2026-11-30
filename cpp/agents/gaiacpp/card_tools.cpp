// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "card_tools.h"

#include <cmath>
#include <map>
#include <sstream>

namespace gaia {

namespace {

constexpr std::size_t kMaxTitleChars = 120;
constexpr std::size_t kMaxLineChars = 500;
constexpr std::size_t kMaxItems = 100;
constexpr std::size_t kMaxSteps = 60;

const char* const kGuideShown =
    "The card is now on the user's screen with every line. Reply with one or "
    "two short sentences of tips. Do not repeat the list or the steps.";
const char* const kCalculatorShown =
    "The calculator is now on the user's screen and works out the numbers as "
    "they change them. Reply with one or two short sentences. Do not do the "
    "math in text or state the results.";
const char* const kGuideAfter =
    "\n\nThe card shows everything. After calling, reply with one or two short sentences of tips. "
    "Do not repeat the list or steps.";
const char* const kCalculatorAfter =
    "\n\nThe card does the math. After calling, reply with one or two short sentences. Do not do the math in text.";

json refused(const std::string& message) { return {{"ok", false}, {"error", message}}; }

// Characters, not bytes: the limits are the Python tools', which count characters.
std::size_t chars(const std::string& s) {
    std::size_t n = 0;
    for (const unsigned char c : s) n += (c & 0xC0) != 0x80;
    return n;
}

bool blank(const std::string& s) { return s.find_first_not_of(" \t\r\n\v\f") == std::string::npos; }

std::string typeName(const json& v) {
    if (v.is_null()) return "nothing";
    if (v.is_boolean()) return "a true/false value";
    if (v.is_number()) return "a number";
    if (v.is_string()) return "text";
    if (v.is_array()) return "a list";
    return "an object";
}

std::string shown(double v) {
    std::ostringstream out;
    out << v;  // %g: 300000, 6.5
    return out.str();
}

// What is wrong with one list argument, or "" when it is valid.
std::string checkLines(const std::string& tool, const std::string& arg, const json& lines, std::size_t cap) {
    if (!lines.is_array()) {
        return tool + ": " + arg + " must be a list of strings, one line per entry; got " + typeName(lines) + ". Call " +
               tool + " again with " + arg + " as a list.";
    }
    if (lines.size() > cap) {
        return tool + ": " + arg + " has " + std::to_string(lines.size()) + " lines and the limit is " +
               std::to_string(cap) + ". Combine or drop lines so at most " + std::to_string(cap) + " remain.";
    }
    for (std::size_t i = 0; i < lines.size(); ++i) {
        const std::string at = arg + "[" + std::to_string(i) + "]";
        if (!lines[i].is_string()) {
            return tool + ": " + at + " is " + typeName(lines[i]) + ", not a string. Write every entry of " + arg + " as text.";
        }
        const std::string line = lines[i].get<std::string>();
        if (blank(line)) return tool + ": " + at + " is empty. Remove it or write the line out.";
        if (chars(line) > kMaxLineChars) {
            return tool + ": " + at + " is " + std::to_string(chars(line)) + " characters and the limit is " +
                   std::to_string(kMaxLineChars) + ". Split it into shorter lines.";
        }
    }
    return "";
}

struct GuideShape {
    const char* type;
    const char* tool;
    const char* itemsArg;
    const char* stepsArg;  // null for a guide with no steps (a checklist)
};

json guideCard(const GuideShape& shape, const json& args) {
    const std::string tool = shape.tool;
    const json title = args.value("title", json(nullptr));
    if (!title.is_string() || blank(title.get<std::string>()) || chars(title.get<std::string>()) > kMaxTitleChars) {
        const std::string got =
            title.is_string() ? std::to_string(chars(title.get<std::string>())) + " characters" : typeName(title);
        return refused(tool + " needs a title of 1 to " + std::to_string(kMaxTitleChars) + " characters; got " + got +
                       ". Send a short name.");
    }
    json text = json::object();
    for (const char* name : {"description", "notes"}) {
        const json value = args.contains(name) && !args[name].is_null() ? args[name] : json("");
        if (!value.is_string()) {
            return refused(tool + ": " + name + " must be text; got " + typeName(value) + ". Send a string, or \"\" to leave it out.");
        }
        text[name] = value;
    }
    const bool recipe = std::string(shape.type) == "recipe";
    json servings = nullptr;
    if (recipe) {
        servings = args.value("servings", json(nullptr));
        if (!servings.is_number_integer() || servings.get<long long>() < 1 || servings.get<long long>() > 99) {
            return refused(tool + " needs servings as a whole number from 1 to 99; got " + servings.dump() +
                           ". Send e.g. servings=4.");
        }
    }
    const auto listArg = [&](const char* name) {
        return args.contains(name) && !args[name].is_null() ? args[name] : json::array();
    };
    const json items = listArg(shape.itemsArg);
    const json steps = shape.stepsArg ? listArg(shape.stepsArg) : json::array();
    std::string problem = checkLines(tool, shape.itemsArg, items, kMaxItems);
    if (!problem.empty()) return refused(problem);
    if (shape.stepsArg) {
        problem = checkLines(tool, shape.stepsArg, steps, kMaxSteps);
        if (!problem.empty()) return refused(problem);
        if (steps.empty()) {
            return refused(tool + " needs at least one entry in " + shape.stepsArg + ". Send one line per step.");
        }
    } else if (items.empty()) {
        return refused(tool + " needs at least one entry in " + shape.itemsArg + ". Send one line per entry.");
    }
    return {{"ok", true},
            {"message", kGuideShown},
            {"data",
             {{"kind", "guide"},
              {"guideType", shape.type},
              {"title", title},
              {"description", text["description"]},
              {"notes", text["notes"]},
              {"servings", servings},
              {"items", items},
              {"steps", steps}}}};
}

struct Field {
    const char* arg;
    const char* wire;
    double low;
    double high;
    const char* example;
    bool lowOpen;
    bool whole;
    bool required;
    double fallback;
};

json calculatorCard(const std::string& calculator, const std::string& tool, const std::vector<Field>& fields,
                    const json& args) {
    const json currency = args.contains("currency") && !args["currency"].is_null() ? args["currency"] : json("USD");
    std::string code = currency.is_string() ? currency.get<std::string>() : "";
    bool letters = code.size() == 3;
    for (const unsigned char c : code) letters = letters && std::isalpha(c) != 0;
    if (!letters) {
        return refused(tool + ": currency must be a 3-letter ISO code; got " + currency.dump() +
                       ". Send e.g. currency=\"USD\", \"EUR\" or \"GBP\".");
    }
    const json title = args.contains("title") && !args["title"].is_null() ? args["title"] : json("");
    if (!title.is_string() || chars(title.get<std::string>()) > kMaxTitleChars) {
        const std::string got =
            title.is_string() ? std::to_string(chars(title.get<std::string>())) + " characters" : title.dump();
        return refused(tool + ": title must be text of at most " + std::to_string(kMaxTitleChars) + " characters; got " +
                       got + ". Send a short name, or \"\" to leave it out.");
    }
    json inputs = json::object();
    for (const Field& f : fields) {
        const bool given = args.contains(f.arg) && !args[f.arg].is_null();
        const json value = given ? args[f.arg] : (f.required ? json(nullptr) : json(f.fallback));
        bool ok = value.is_number() && std::isfinite(value.get<double>());
        const double number = ok ? value.get<double>() : 0;
        if (ok && f.whole && number != std::floor(number)) ok = false;
        ok = ok && (f.lowOpen ? number > f.low : number >= f.low) && number <= f.high;
        if (!ok) {
            return refused(tool + " needs " + f.arg + " as " + (f.whole ? "a whole number" : "a number") + " " +
                           (f.lowOpen ? "above " : "from ") + shown(f.low) + " to " + shown(f.high) + "; got " +
                           value.dump() + ". Send e.g. " + f.arg + "=" + f.example + ".");
        }
        if (f.whole) inputs[f.wire] = static_cast<long long>(number);
        else inputs[f.wire] = value;
    }
    if (calculator == "loan" && inputs["downPayment"].get<double>() >= inputs["amount"].get<double>()) {
        return refused(tool + " needs down_payment less than price (" + shown(inputs["amount"].get<double>()) +
                       "); got " + shown(inputs["downPayment"].get<double>()) +
                       ". Send the full price as price and the part paid up front as down_payment, or down_payment=0.");
    }
    for (auto& c : code) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
    return {{"ok", true},
            {"message", kCalculatorShown},
            {"data",
             {{"kind", "calculator"}, {"calculator", calculator}, {"title", title}, {"currency", code}, {"inputs", inputs}}}};
}

const json kLines = {{"type", "array"}, {"items", {{"type", "string"}}}};

ToolParameter lines(const char* name, bool required, const char* description) {
    ToolParameter p{name, ToolParamType::ARRAY, required, description};
    p.schema = kLines;
    p.schema["description"] = description;
    return p;
}

ToolInfo guideTool(const GuideShape& shape, const std::string& what, std::vector<ToolParameter> params) {
    ToolInfo t;
    t.name = shape.tool;
    t.description = what + kGuideAfter;
    t.parameters = std::move(params);
    t.policy = ToolPolicy::ALLOW;
    t.callback = [shape](const json& args) { return guideCard(shape, args.is_object() ? args : json::object()); };
    return t;
}

const std::map<std::string, std::string>& renders() {
    static const std::map<std::string, std::string> map = {
        {"guides_show_recipe", "guide"},
        {"guides_show_workout", "guide"},
        {"guides_show_how_to", "guide"},
        {"guides_show_checklist", "guide"},
        {"guides_show_itinerary", "guide"},
        {"calculators_show_tip_calculator", "calculator"},
        {"calculators_show_loan_calculator", "calculator"},
    };
    return map;
}

}  // namespace

std::vector<ToolInfo> skillCardTools() {
    const ToolParameter description{"description", ToolParamType::STRING, false, "Optional one-sentence intro."};
    std::vector<ToolInfo> tools;
    tools.push_back(guideTool(
        {"recipe", "guides_show_recipe", "ingredients", "steps"},
        "Show a recipe card when the user asks for a recipe or how to cook or bake a dish.",
        {{"title", ToolParamType::STRING, true, "The dish, e.g. \"Banana bread\"."},
         {"servings", ToolParamType::INTEGER, true, "How many people it serves, 1 to 99, e.g. 4."},
         lines("ingredients", true,
               "One per line, amount and unit first, e.g. \"2 cups flour\", \"1 whole chicken (4 lb)\". Write the full "
               "recipe yourself; do not ask for ingredients."),
         lines("steps", true,
               "One step per line with durations inline, e.g. \"Simmer 15 minutes\". A step may start with a short "
               "title: \"Make the dough: mix flour and water\"."),
         description,
         {"notes", ToolParamType::STRING, false, "Optional tips, swaps or storage advice."}}));
    tools.push_back(guideTool(
        {"workout", "guides_show_workout", "equipment", "exercises"},
        "Show a workout card when the user asks for a workout, exercise routine or training plan.",
        {{"title", ToolParamType::STRING, true, "The workout, e.g. \"20-minute upper body\"."},
         lines("exercises", true, "One exercise per line, e.g. \"Push-ups: 3 sets of 12, rest 45 seconds\"."),
         lines("equipment", false, "Optional, one item per line, e.g. \"Resistance band\"."),
         description,
         {"notes", ToolParamType::STRING, false, "Optional form cues or safety advice."}}));
    tools.push_back(guideTool(
        {"howto", "guides_show_how_to", "materials", "steps"},
        "Show step-by-step instructions when the user asks how to fix, repair, install or set up something.",
        {{"title", ToolParamType::STRING, true, "The task, e.g. \"Replace a bike inner tube\"."},
         lines("steps", true, "One step per line, e.g. \"Remove the wheel: open the brake and undo the axle nut\"."),
         lines("materials", false, "Optional tools and parts, one per line, e.g. \"Tire levers\"."),
         description,
         {"notes", ToolParamType::STRING, false, "Optional warnings or tips."}}));
    tools.push_back(guideTool(
        {"checklist", "guides_show_checklist", "items", nullptr},
        "Show a checklist card when the user asks for a shopping list, packing list or to-do list.",
        {{"title", ToolParamType::STRING, true, "The list, e.g. \"Weekend camping\"."},
         lines("items", true, "One entry per line, e.g. \"Sleeping bag\"."),
         description}));
    tools.push_back(guideTool(
        {"itinerary", "guides_show_itinerary", "packing", "days"},
        "Show an itinerary card when the user asks for a trip itinerary, travel plan or day-by-day schedule.",
        {{"title", ToolParamType::STRING, true, "The trip, e.g. \"4 days in Lisbon\"."},
         lines("days", true,
               "One line per day, the day and place first, e.g. \"Day 1 - Lisbon: Alfama walk, tram 28, dinner in "
               "Bairro Alto\"."),
         lines("packing", false, "Optional packing list, one item per line, e.g. \"Comfortable walking shoes\"."),
         description,
         {"notes", ToolParamType::STRING, false, "Optional booking, transport or budget tips."}}));

    const ToolParameter currency{"currency", ToolParamType::STRING, false,
                                 "ISO code of the money in THIS request: \"$\" is \"USD\", \"€\" is \"EUR\", \"£\" is \"GBP\"."};
    ToolInfo tip;
    tip.name = "calculators_show_tip_calculator";
    tip.description =
        std::string("Show a tip calculator when the user asks how much to tip, or to split the bill.") + kCalculatorAfter;
    tip.parameters = {{"bill", ToolParamType::NUMBER, true, "The bill before tip, e.g. 84.50."},
                      {"tip_percent", ToolParamType::NUMBER, false, "Tip percentage, 0 to 100, e.g. 20. Default 18."},
                      {"people", ToolParamType::INTEGER, false, "How many people split it, 1 to 50, e.g. 3. Default 1."},
                      currency,
                      {"title", ToolParamType::STRING, false, "Optional name, e.g. \"Dinner at Nopa\"."}};
    tip.callback = [](const json& args) {
        static const std::vector<Field> fields = {{"bill", "bill", 0, 1e9, "84.5", true, false, true, 0},
                                                  {"tip_percent", "tipPercent", 0, 100, "18", false, false, false, 18},
                                                  {"people", "people", 1, 50, "2", false, true, false, 1}};
        return calculatorCard("tip", "calculators_show_tip_calculator", fields, args.is_object() ? args : json::object());
    };
    tools.push_back(std::move(tip));

    ToolInfo loan;
    loan.name = "calculators_show_loan_calculator";
    loan.description =
        std::string("Show a loan calculator when the user asks about a mortgage, car loan, monthly payment or loan "
                    "interest.") + kCalculatorAfter;
    loan.parameters = {
        {"price", ToolParamType::NUMBER, true, "The full price as the user said it, e.g. 300000. Never subtract the down payment."},
        {"annual_rate_percent", ToolParamType::NUMBER, true, "Yearly interest rate in percent, 0 to 50, e.g. 6.5."},
        {"years", ToolParamType::NUMBER, true, "Loan term in years, 1 to 50, e.g. 30."},
        {"down_payment", ToolParamType::NUMBER, false, "Optional amount paid up front, less than price, e.g. 60000."},
        currency,
        {"title", ToolParamType::STRING, false, "Optional name, e.g. \"House on Elm Street\"."}};
    loan.callback = [](const json& args) {
        static const std::vector<Field> fields = {
            {"price", "amount", 0, 1e10, "350000", true, false, true, 0},
            {"annual_rate_percent", "annualRatePercent", 0, 50, "6.5", false, false, true, 0},
            {"years", "years", 1, 50, "30", false, false, true, 0},
            {"down_payment", "downPayment", 0, 1e10, "0", false, false, false, 0}};
        return calculatorCard("loan", "calculators_show_loan_calculator", fields, args.is_object() ? args : json::object());
    };
    tools.push_back(std::move(loan));
    return tools;
}

std::string cardToolSkill(const std::string& tool) {
    if (!renders().count(tool)) return "";
    return tool.substr(0, tool.find('_'));
}

std::string cardToolName(const std::string& skill, const std::string& tool) {
    const std::string name = skill + "_" + tool;
    return renders().count(name) ? name : "";
}

std::string cardFor(const std::string& tool, const json& result, json& payload) {
    payload = nullptr;
    // app_help names its card's controls and places itself; the Agent UI draws only names it knows.
    if (tool == "app_help") {
        if (!result.is_object()) return "";
        const auto card = result.find("app_card");
        if (card == result.end() || !card->is_object() || card->value("kind", "") != "app_help") return "";
        const auto items = card->find("items");
        if (items == card->end() || !items->is_array() || items->empty() || items->size() > 4) return "";
        for (const auto& item : *items) {
            if (!item.is_object() || item.size() != 1) return "";
            const auto entry = item.begin();
            if ((entry.key() != "setting" && entry.key() != "open") || !entry.value().is_string()) return "";
        }
        payload = {{"kind", "app_help"}, {"items", *items}};
        return "app_help";
    }
    const auto found = renders().find(tool);
    if (found == renders().end() || !result.is_object() || !result.value("ok", false)) return "";
    const auto inner = result.find("data");
    if (inner == result.end() || !inner->is_object() || inner->value("kind", "") != found->second) return "";
    payload = *inner;
    return found->second;
}

} // namespace gaia
