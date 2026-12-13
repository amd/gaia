// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "result_schema.h"

#include <algorithm>
#include <cmath>
#include <regex>
#include <set>
#include <string_view>

namespace gaia {

namespace {

const std::set<std::string>& checkedKeywords() {
    static const std::set<std::string> k = {
        "type",     "properties", "required",  "additionalProperties", "items",
        "minItems", "maxItems",   "uniqueItems", "enum",               "const",
        "minimum",  "maximum",    "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
        "minLength", "maxLength", "pattern",   "minProperties",        "maxProperties",
        "anyOf",    "oneOf",      "allOf",     "not",                  "$ref",
        "$defs",    "definitions"};
    return k;
}

// Read as notes: they change nothing about which values are valid.
const std::set<std::string>& noteKeywords() {
    static const std::set<std::string> k = {"$schema", "$id",      "$comment", "title",    "description",
                                            "default", "examples", "format",   "readOnly", "writeOnly",
                                            "deprecated"};
    return k;
}

const std::set<std::string>& typeNames() {
    static const std::set<std::string> k = {"object", "array", "string", "number", "integer", "boolean", "null"};
    return k;
}

constexpr int kMaxDepth = 64;

// "#" (the whole schema), "#/$defs/name" or "#/definitions/name": only places that hold a schema
// the keyword check has already read, so a ref can never reach a list, a string or a map of schemas.
const json* resolveRef(const json& root, const std::string& ref) {
    if (ref == "#") return &root;
    for (const std::string_view home : {"#/$defs/", "#/definitions/"}) {
        if (ref.size() <= home.size() || ref.compare(0, home.size(), home) != 0) continue;
        if (ref.find('/', home.size()) != std::string::npos) return nullptr;
        try {
            const json& target = root.at(json::json_pointer(ref.substr(1)));
            return target.is_object() || target.is_boolean() ? &target : nullptr;
        } catch (const std::exception&) {
            return nullptr;
        }
    }
    return nullptr;
}

bool isWholeNumber(const json& v) {
    if (v.is_number_integer() || v.is_number_unsigned()) return true;
    if (!v.is_number_float()) return false;
    const double d = v.get<double>();
    return std::isfinite(d) && std::floor(d) == d;
}

std::string kindOf(const json& v) {
    if (v.is_null()) return "null";
    if (v.is_boolean()) return "boolean";
    if (v.is_number_integer() || v.is_number_unsigned()) return "integer";
    if (v.is_number()) return "number";
    if (v.is_string()) return "string";
    if (v.is_array()) return "array";
    return "object";
}

bool isType(const json& v, const std::string& type) {
    if (type == "integer") {
        if (v.is_number_integer() || v.is_number_unsigned()) return true;
        if (!v.is_number_float()) return false;
        const double d = v.get<double>();
        return std::isfinite(d) && std::floor(d) == d;
    }
    if (type == "number") return v.is_number();
    return kindOf(v) == type || (type == "object" && v.is_object());
}

size_t codePoints(const std::string& s) {
    size_t n = 0;
    for (unsigned char c : s) n += (c & 0xC0) != 0x80;
    return n;
}

std::string shown(const json& v) {
    std::string s = v.dump(-1, ' ', false, json::error_handler_t::replace);
    if (s.size() > 60) s = s.substr(0, 57) + "...";
    return s;
}

std::string child(const std::string& path, const std::string& key) {
    static const std::regex plain("^[A-Za-z_][A-Za-z0-9_]*$");
    return std::regex_match(key, plain) ? path + "." + key : path + "[" + json(key).dump() + "]";
}

std::string problemIn(const json& root, const json& s, const std::string& where, int depth) {
    if (depth > kMaxDepth) return where + ": nested too deeply";
    if (s.is_boolean()) return "";
    if (!s.is_object()) return where + ": a schema must be an object or true/false";
    for (const auto& [key, value] : s.items()) {
        if (noteKeywords().count(key)) continue;
        if (!checkedKeywords().count(key)) {
            return where + ": \"" + key + "\" is not a keyword gaiacpp checks";
        }
        const std::string at = where + "/" + key;
        if (key == "type") {
            const json list = value.is_array() ? value : json::array({value});
            if (list.empty()) return at + ": needs at least one type";
            for (const auto& t : list) {
                if (!t.is_string() || !typeNames().count(t.get<std::string>())) {
                    return at + ": " + shown(t) + " is not a JSON type";
                }
            }
        } else if (key == "properties" || key == "$defs" || key == "definitions") {
            if (!value.is_object()) return at + ": must be an object of schemas";
            for (const auto& [name, sub] : value.items()) {
                if (auto p = problemIn(root, sub, at + "/" + name, depth + 1); !p.empty()) return p;
            }
        } else if (key == "required") {
            if (!value.is_array()) return at + ": must be a list of property names";
            for (const auto& n : value) {
                if (!n.is_string()) return at + ": must be a list of property names";
            }
        } else if (key == "additionalProperties" || key == "items" || key == "not") {
            if (key == "items" && value.is_array()) return at + ": a list of item schemas is not checked; give one schema";
            if (auto p = problemIn(root, value, at, depth + 1); !p.empty()) return p;
        } else if (key == "anyOf" || key == "oneOf" || key == "allOf") {
            if (!value.is_array() || value.empty()) return at + ": must be a non-empty list of schemas";
            for (size_t i = 0; i < value.size(); ++i) {
                if (auto p = problemIn(root, value[i], at + "/" + std::to_string(i), depth + 1); !p.empty()) return p;
            }
        } else if (key == "enum") {
            if (!value.is_array() || value.empty()) return at + ": must be a non-empty list";
        } else if (key == "minItems" || key == "maxItems" || key == "minLength" || key == "maxLength" ||
                   key == "minProperties" || key == "maxProperties") {
            if (!isWholeNumber(value)) return at + ": must be a whole number";
            if (value.get<double>() < 0) return at + ": must be 0 or more";
        } else if (key == "minimum" || key == "maximum" || key == "exclusiveMinimum" || key == "exclusiveMaximum") {
            if (!value.is_number()) return at + ": must be a number";
        } else if (key == "multipleOf") {
            if (!value.is_number() || value.get<double>() <= 0) return at + ": must be a number above 0";
        } else if (key == "uniqueItems") {
            if (!value.is_boolean()) return at + ": must be true or false";
        } else if (key == "pattern") {
            if (!value.is_string()) return at + ": must be a regular expression";
            try {
                std::regex re(value.get<std::string>(), std::regex::ECMAScript);
            } catch (const std::regex_error& e) {
                return at + ": not a regular expression gaiacpp can read (" + e.what() + ")";
            }
        } else if (key == "$ref") {
            if (!value.is_string() || !resolveRef(root, value.get<std::string>())) {
                return at + ": " + shown(value) +
                       " is not a schema gaiacpp can follow (use \"#\", \"#/$defs/name\" or \"#/definitions/name\")";
            }
        }
    }
    return "";
}

void check(const json& root, const json& v, const json& s, const std::string& path, int depth,
           std::vector<std::string>& out) {
    if (depth > kMaxDepth) {
        out.push_back(path + ": the schema refers to itself too deeply to check");
        return;
    }
    if (s.is_boolean()) {
        if (!s.get<bool>()) out.push_back(path + ": no value is allowed here");
        return;
    }
    if (s.contains("$ref")) {
        if (const json* target = resolveRef(root, s["$ref"].get<std::string>())) {
            check(root, v, *target, path, depth + 1, out);
        }
    }
    if (s.contains("type")) {
        const json list = s["type"].is_array() ? s["type"] : json::array({s["type"]});
        const bool ok = std::any_of(list.begin(), list.end(),
                                    [&](const json& t) { return isType(v, t.get<std::string>()); });
        if (!ok) {
            std::string want;
            for (const auto& t : list) want += (want.empty() ? "" : " or ") + t.get<std::string>();
            out.push_back(path + ": expected " + want + ", got " + kindOf(v));
            return;  // the rest of this schema describes another kind of value
        }
    }
    if (s.contains("const") && v != s["const"]) out.push_back(path + ": must be " + shown(s["const"]));
    if (s.contains("enum")) {
        const json& e = s["enum"];
        if (std::find(e.begin(), e.end(), v) == e.end()) out.push_back(path + ": must be one of " + shown(e));
    }
    if (v.is_number()) {
        const double d = v.get<double>();
        if (s.contains("minimum") && d < s["minimum"].get<double>()) out.push_back(path + ": below the minimum " + shown(s["minimum"]));
        if (s.contains("maximum") && d > s["maximum"].get<double>()) out.push_back(path + ": above the maximum " + shown(s["maximum"]));
        if (s.contains("exclusiveMinimum") && d <= s["exclusiveMinimum"].get<double>()) {
            out.push_back(path + ": must be above " + shown(s["exclusiveMinimum"]));
        }
        if (s.contains("exclusiveMaximum") && d >= s["exclusiveMaximum"].get<double>()) {
            out.push_back(path + ": must be below " + shown(s["exclusiveMaximum"]));
        }
        if (s.contains("multipleOf")) {
            const double q = d / s["multipleOf"].get<double>();
            if (std::fabs(q - std::round(q)) > 1e-9) out.push_back(path + ": must be a multiple of " + shown(s["multipleOf"]));
        }
    }
    if (v.is_string()) {
        const std::string& str = v.get_ref<const std::string&>();
        const size_t n = codePoints(str);
        if (s.contains("minLength") && n < s["minLength"].get<double>()) {
            out.push_back(path + ": shorter than " + shown(s["minLength"]) + " characters");
        }
        if (s.contains("maxLength") && n > s["maxLength"].get<double>()) {
            out.push_back(path + ": longer than " + shown(s["maxLength"]) + " characters");
        }
        if (s.contains("pattern") &&
            !std::regex_search(str, std::regex(s["pattern"].get<std::string>(), std::regex::ECMAScript))) {
            out.push_back(path + ": does not match the pattern " + shown(s["pattern"]));
        }
    }
    if (v.is_array()) {
        if (s.contains("minItems") && v.size() < s["minItems"].get<double>()) {
            out.push_back(path + ": fewer than " + shown(s["minItems"]) + " items");
        }
        if (s.contains("maxItems") && v.size() > s["maxItems"].get<double>()) {
            out.push_back(path + ": more than " + shown(s["maxItems"]) + " items");
        }
        if (s.value("uniqueItems", false)) {
            for (size_t i = 0; i < v.size(); ++i) {
                for (size_t j = i + 1; j < v.size(); ++j) {
                    if (v[i] == v[j]) out.push_back(path + ": items " + std::to_string(i) + " and " + std::to_string(j) + " are the same");
                }
            }
        }
        if (s.contains("items")) {
            for (size_t i = 0; i < v.size(); ++i) {
                check(root, v[i], s["items"], path + "[" + std::to_string(i) + "]", depth + 1, out);
            }
        }
    }
    if (v.is_object()) {
        if (s.contains("minProperties") && v.size() < s["minProperties"].get<double>()) {
            out.push_back(path + ": fewer than " + shown(s["minProperties"]) + " properties");
        }
        if (s.contains("maxProperties") && v.size() > s["maxProperties"].get<double>()) {
            out.push_back(path + ": more than " + shown(s["maxProperties"]) + " properties");
        }
        if (s.contains("required")) {
            for (const auto& name : s["required"]) {
                if (!v.contains(name.get<std::string>())) {
                    out.push_back(child(path, name.get<std::string>()) + ": required, but missing");
                }
            }
        }
        const json props = s.value("properties", json::object());
        for (const auto& [name, value] : v.items()) {
            if (props.contains(name)) {
                check(root, value, props[name], child(path, name), depth + 1, out);
            } else if (s.contains("additionalProperties")) {
                const json& extra = s["additionalProperties"];
                if (extra.is_boolean() && !extra.get<bool>()) {
                    out.push_back(child(path, name) + ": not a property this schema allows");
                } else {
                    check(root, value, extra, child(path, name), depth + 1, out);
                }
            }
        }
    }
    const auto passes = [&](const json& sub) {
        std::vector<std::string> none;
        check(root, v, sub, path, depth + 1, none);
        return none.empty();
    };
    if (s.contains("allOf")) {
        for (const auto& sub : s["allOf"]) check(root, v, sub, path, depth + 1, out);
    }
    if (s.contains("anyOf") && std::none_of(s["anyOf"].begin(), s["anyOf"].end(), passes)) {
        out.push_back(path + ": matches none of the anyOf choices");
    }
    if (s.contains("oneOf")) {
        const auto n = std::count_if(s["oneOf"].begin(), s["oneOf"].end(), passes);
        if (n != 1) out.push_back(path + ": must match exactly one of the oneOf choices, matches " + std::to_string(n));
    }
    if (s.contains("not") && passes(s["not"])) out.push_back(path + ": matches a schema it must not match");
}

}  // namespace

const std::vector<std::string>& resultSchemaKeywords() {
    static const std::vector<std::string> all = [] {
        std::vector<std::string> v(checkedKeywords().begin(), checkedKeywords().end());
        v.insert(v.end(), noteKeywords().begin(), noteKeywords().end());
        return v;
    }();
    return all;
}

std::string resultSchemaProblem(const json& schema) {
    if (!schema.is_object() && !schema.is_boolean()) return "the schema must be a JSON object";
    return problemIn(schema, schema, "#", 0);
}

std::vector<std::string> resultSchemaErrors(const json& value, const json& schema) {
    std::vector<std::string> out;
    check(schema, value, schema, "$", 0, out);
    return out;
}

std::optional<json> answerAsJson(const std::string& answer) {
    const auto parse = [](const std::string& text) -> std::optional<json> {
        json j = json::parse(text, nullptr, false);
        if (j.is_discarded()) return std::nullopt;
        return j;
    };
    if (auto whole = parse(answer)) return whole;
    // A model that wraps its answer in one ```json fence and nothing else. A plain scan, not a
    // regex: a regex over a long answer can run out of stack.
    const auto blank = [](char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; };
    size_t begin = 0, end = answer.size();
    while (begin < end && blank(answer[begin])) ++begin;
    while (end > begin && blank(answer[end - 1])) --end;
    const std::string_view text(answer.data() + begin, end - begin);
    if (text.size() < 6 || text.substr(0, 3) != "```" || text.substr(text.size() - 3) != "```") return std::nullopt;
    const size_t lineEnd = text.find('\n');
    if (lineEnd == std::string_view::npos || lineEnd + 3 > text.size() - 3) return std::nullopt;
    std::string_view tag = text.substr(3, lineEnd - 3);
    while (!tag.empty() && blank(tag.back())) tag.remove_suffix(1);
    if (!tag.empty() && tag != "json" && tag != "JSON") return std::nullopt;
    const std::string_view body = text.substr(lineEnd + 1, text.size() - 3 - (lineEnd + 1));
    if (body.find("```") != std::string_view::npos) return std::nullopt;  // more than one fence
    return parse(std::string(body));
}

}  // namespace gaia
