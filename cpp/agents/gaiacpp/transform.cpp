// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "transform.h"

#include <chrono>
#include <cmath>
#include <cstdlib>
#include <limits>
#include <memory>
#include <set>
#include <string_view>

#include <lua.h>
#include <lauxlib.h>
#include <lualib.h>

namespace gaia {
namespace {
using Json = nlohmann::json;

struct Budget {
    size_t available = 4 * 1024 * 1024;
    size_t growth = 16 * 1024 * 1024;
    int ticks = 2000;
    int inputs = 16384;
    int outputs = 4096;
    size_t bytes = 32768;
    const std::string& source;
    const Json& data;
    TransformResult& result;

    const std::function<bool()>& cancelled;
    const std::chrono::steady_clock::time_point deadline =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(75);

    Budget(const std::string& code, const Json& input, TransformResult& out,
           const std::function<bool()>& stop) : source(code), data(input), result(out), cancelled(stop) {}
    bool exhausted() const {
        return ticks <= 0 || std::chrono::steady_clock::now() >= deadline || (cancelled && cancelled());
    }
};

void* allocate(void* context, void* ptr, size_t oldSize, size_t size) {
    auto& b = *static_cast<Budget*>(context);
    if (!ptr) oldSize = 0;  // Lua passes a type tag for new objects.
    if (size == 0) {
        std::free(ptr);
        b.available += oldSize;
        return nullptr;
    }
    if (size > oldSize && (size - oldSize > b.available || size - oldSize > b.growth)) return nullptr;
    void* next = std::realloc(ptr, size);
    if (!next) return size <= oldSize ? ptr : nullptr;
    b.available = b.available + oldSize - size;
    if (size > oldSize) b.growth -= size - oldSize;
    return next;
}

Budget& budget(lua_State* state) {
    void* context = nullptr;
    lua_getallocf(state, &context);
    return *static_cast<Budget*>(context);
}

void limit(lua_State* state, lua_Debug*) {
    auto& b = budget(state);
    --b.ticks;
    if (b.exhausted()) luaL_error(state, "Transform limit");
}

// Lua's VM instruction hook cannot see work done by C library calls.
// Bound a single large table operation and charge repeated native work.
int metered(lua_State* state) {
    auto& b = budget(state);
    const auto n = lua_rawlen(state, 1);
    if ((lua_istable(state, 1) && n > 16384) || n > 65536)
        return luaL_error(state, "Operation too large");
    b.ticks -= static_cast<int>(n / 128);
    if (b.exhausted()) return luaL_error(state, "Transform limit");
    const int args = lua_gettop(state);
    lua_pushvalue(state, lua_upvalueindex(1));
    lua_insert(state, 1);
    lua_call(state, args, LUA_MULTRET);
    return lua_gettop(state);
}

int split(lua_State* state) {
    size_t n, m;
    const char* s = luaL_checklstring(state, 1, &n);
    const char* sep = luaL_checklstring(state, 2, &m);
    if (n > 65536 || m == 0 || m > 16) return luaL_error(state, "Invalid split");
    auto& b = budget(state);
    b.ticks -= static_cast<int>(n / 100) + 1;
    if (b.ticks <= 0) return luaL_error(state, "Instruction limit");
    const std::string_view text(s, n);
    lua_newtable(state);
    size_t pos = 0;
    for (int i = 1; i <= 4096; ++i) {
        const size_t end = text.find(std::string_view(sep, m), pos);
        lua_pushlstring(state, s + pos, (end == text.npos ? n : end) - pos);
        lua_rawseti(state, -2, i);
        if (end == text.npos) return 1;
        pos = end + m;
    }
    return luaL_error(state, "Too many fields");
}

int scalarString(lua_State* state) {
    if (!lua_isstring(state, 1) && !lua_isboolean(state, 1) && !lua_isnil(state, 1))
        return luaL_error(state, "Expected scalar");
    luaL_tolstring(state, 1, nullptr);
    return 1;
}

bool push(lua_State* state, const Json& v, int depth) {
    if (depth > 16 || --budget(state).inputs < 0 || !lua_checkstack(state, 6)) return false;
    if (v.is_string()) {
        const auto& s = v.get_ref<const std::string&>();
        lua_pushlstring(state, s.data(), s.size());
    } else if (v.is_boolean()) {
        lua_pushboolean(state, v.get<bool>());
    } else if (v.is_number_integer()) {
        if (v.is_number_unsigned() && v.get<uint64_t>() > static_cast<uint64_t>(LUA_MAXINTEGER)) return false;
        lua_pushinteger(state, v.get<lua_Integer>());
    } else if (v.is_number_float() && std::isfinite(v.get<double>())) {
        lua_pushnumber(state, v.get<double>());
    } else if (v.is_array() || v.is_object()) {
        const bool array = v.is_array();
        lua_createtable(state, array ? static_cast<int>(v.size()) : 0, array ? 0 : static_cast<int>(v.size()));
        int i = 0;
        for (auto it = v.begin(); it != v.end(); ++it) {
            if (array) lua_pushinteger(state, ++i);
            else lua_pushlstring(state, it.key().data(), it.key().size());
            if (!push(state, *it, depth + 1)) return false;
            lua_rawset(state, -3);
        }
    } else {
        return false; // A JSON null must not quietly delete a field or truncate a list.
    }
    return true;
}

bool copyString(lua_State* state, int slot, std::string& out) {
    size_t len;
    auto& b = budget(state);
    const char* p = lua_tolstring(state, slot, &len);
    if (len > b.bytes) return false;
    b.bytes -= len;
    out.assign(p, len);
    return true;
}

bool receive(lua_State* state, Json& v, std::set<const void*>& seen) {
    if (--budget(state).outputs < 0 || !lua_checkstack(state, 6)) return false;
    switch (lua_type(state, -1)) {
    case LUA_TBOOLEAN:
        v = lua_toboolean(state, -1) != 0;
        return true;
    case LUA_TNUMBER:
        if (lua_isinteger(state, -1)) v = lua_tointeger(state, -1);
        else if (std::isfinite(lua_tonumber(state, -1))) v = lua_tonumber(state, -1);
        else return false;
        return true;
    case LUA_TSTRING: {
        std::string s;
        if (!copyString(state, -1, s)) return false;
        v = std::move(s);
        return true;
    }
    case LUA_TTABLE: {
        const auto id = lua_topointer(state, -1);
        if (seen.size() >= 16 || !seen.insert(id).second) return false;
        const size_t n = lua_rawlen(state, -1);
        if (n > 4096) return false;
        v = Json::array();
        size_t count = 0;
        lua_pushnil(state);
        while (lua_next(state, -2)) {
            ++count;
            if (n) {
                if (!lua_isinteger(state, -2)) return false;
                const auto key = lua_tointeger(state, -2);
                if (key < 1 || key > static_cast<lua_Integer>(n) ||
                    !receive(state, v[static_cast<size_t>(key - 1)], seen)) return false;
            } else {
                std::string key;
                if (lua_type(state, -2) != LUA_TSTRING || !copyString(state, -2, key)) return false;
                if (count == 1) v = Json::object();
                if (!receive(state, v[key], seen)) return false;
            }
            lua_pop(state, 1);
        }
        seen.erase(id);
        return !n || count == n;
    }
    default:
        return false;
    }
}

// Build a closed environment. In particular, never expose the string
// metatable (which would make the entire string library reachable), the
// standard globals, loaders, exception handlers or coroutine machinery.
void library(lua_State* state, const char* name, lua_CFunction open,
             std::initializer_list<const char*> names) {
    const int env = lua_gettop(state);
    lua_pushcfunction(state, open);
    lua_call(state, 0, 1);
    const int original = lua_gettop(state);
    lua_newtable(state);
    for (const char* field : names) {
        lua_getfield(state, original, field);
        lua_pushcclosure(state, metered, 1);
        lua_setfield(state, -2, field);
    }
    lua_setfield(state, env, name);
    lua_pop(state, 1);
}

int evaluate(lua_State* state) {
    auto& b = budget(state);
    if (luaL_loadbufferx(state, b.source.data(), b.source.size(), "transform", "t") != LUA_OK) {
        b.result.error = "Invalid Lua syntax. Return a JSON-compatible value.";
        return 0;
    }
    lua_newtable(state);
    lua_pushcfunction(state, luaopen_base);
    lua_call(state, 0, 0);
    for (const char* field : {"ipairs", "pairs", "next", "tonumber", "type", "assert"}) {
        lua_getglobal(state, field);
        lua_setfield(state, -2, field);
    }
    lua_pushcfunction(state, scalarString);
    lua_setfield(state, -2, "tostring");
    lua_pushcfunction(state, split);
    lua_setfield(state, -2, "split");
    library(state, "math", luaopen_math, {"abs", "ceil", "floor", "max", "min", "sqrt"});
    library(state, "table", luaopen_table, {"concat", "sort", "insert", "remove"});
    library(state, "string", luaopen_string, {"len", "lower", "upper", "sub", "byte", "char"});
    lua_pushliteral(state, "");
    lua_pushnil(state);
    lua_setmetatable(state, -2);
    lua_pop(state, 1);
    if (!push(state, b.data, 0)) {
        b.result.error = "Input exceeds transform limits or contains null.";
        return 0;
    }
    lua_setfield(state, -2, "input");
    lua_setupvalue(state, -2, 1);
    lua_sethook(state, limit, LUA_MASKCOUNT, 100);
    lua_call(state, 0, 1);
    std::set<const void*> seen;
    if (!receive(state, b.result.value, seen)) b.result.error = "Invalid or oversized JSON result.";
    return 0;
}
}  // namespace

TransformResult runTransform(const std::string& source, const Json& input,
                             const std::function<bool()>& cancelled) {
    TransformResult result;
    if (source.empty() || source.size() > 4096 || source.find('\0') != source.npos || input.dump().size() > 65536)
        return {{}, "Transform source or input exceeds limits."};
    Budget b(source, input, result, cancelled);
    if (b.exhausted()) return {{}, "Cancelled transform."};
    std::unique_ptr<lua_State, decltype(&lua_close)> state(lua_newstate(allocate, &b), lua_close);
    if (!state) return {{}, "Cannot allocate transform."};
    lua_pushcfunction(state.get(), evaluate);
    // Do not reflect exception text. Both authored code and data are untrusted.
    if (lua_pcall(state.get(), 0, 0, 0) != LUA_OK)
        return {{}, "Transform failed or exceeded its budget. Check fields, types and available functions."};
    try {
        if (b.ticks <= 0 || (cancelled && cancelled())) return {{}, "Expired transform."};
        if (result.value.dump().size() > 32768) return {{}, "Transform output exceeds limits."};
        if (std::chrono::steady_clock::now() >= b.deadline)
            return {{}, "Expired transform.", result.error.empty() && !result.value.is_null()};
    } catch (const Json::exception&) {
        return {{}, "Transform output is not valid UTF-8."};
    }
    return result;
}

}  // namespace gaia
