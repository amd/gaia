# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

cmake_minimum_required(VERSION 3.14)

# Select the MSVC runtime library via CMAKE_MSVC_RUNTIME_LIBRARY (the static-CRT
# logic below). Must be set before project() to govern the runtime abstraction.
if(POLICY CMP0091)
    cmake_policy(SET CMP0091 NEW)
endif()

# Auto-detect or bootstrap vcpkg for optional OpenSSL support.
# Must be included before project() so the toolchain is set in time.
include(${CMAKE_CURRENT_LIST_DIR}/cmake/vcpkg-auto-setup.cmake)

include(${CMAKE_CURRENT_LIST_DIR}/cmake/gaia_version.cmake)

# C is required for the vendored SQLite amalgamation (third_party/sqlite).
project(gaia-cpp VERSION ${GAIA_RELEASE_VERSION} LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# Enable C++ exception handling on MSVC (required for try/catch/throw)
if(MSVC)
    add_compile_options(/EHsc)
endif()

# ---------------------------------------------------------------------------
# Static-binary packaging (issue #1094)
# ---------------------------------------------------------------------------
# When building against a vcpkg *-static triplet (e.g. x64-windows-static), the
# produced binaries must link the C runtime statically too — otherwise the .exe
# still depends on the MSVC runtime DLLs and is not self-contained. Detect the
# static triplet and switch the MSVC runtime to the static (/MT) variant.
if(MSVC AND DEFINED VCPKG_TARGET_TRIPLET AND VCPKG_TARGET_TRIPLET MATCHES "-static$")
    set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
    message(STATUS "GAIA packaging: static MSVC runtime (/MT) for ${VCPKG_TARGET_TRIPLET}")
endif()

# ---------------------------------------------------------------------------
# Options -- default ON when this is the top-level project, OFF as a sub-
# project so consumers only get the library.
# ---------------------------------------------------------------------------
if(CMAKE_PROJECT_NAME STREQUAL PROJECT_NAME)
    option(GAIA_BUILD_TESTS    "Build gaia_core tests"   ON)
    option(GAIA_BUILD_EXAMPLES "Build gaia_core examples" ON)
    option(GAIA_BUILD_GAIA_AGENT "Build the gaiacpp agent" ON)
else()
    option(GAIA_BUILD_TESTS    "Build gaia_core tests"   OFF)
    option(GAIA_BUILD_EXAMPLES "Build gaia_core examples" OFF)
    option(GAIA_BUILD_GAIA_AGENT "Build the gaiacpp agent" OFF)
endif()

# Integration tests require a running Lemonade server -- always OFF by default.
option(GAIA_BUILD_INTEGRATION_TESTS
    "Build LLM integration tests (requires Qwen and Gemma models available in Lemonade)" OFF)

# Performance benchmarks -- always OFF by default.
option(GAIA_BUILD_BENCHMARKS "Build performance benchmarks" OFF)

# ---------------------------------------------------------------------------
# Dependencies -- prefer system packages, fall back to FetchContent
#
# Fetched as pinned release tarballs, NOT git clones. CI caches build/_deps
# wholesale, so anything git leaves behind is copied to every C++ job.
#
# Cloning cost 510 MB, 413 MB of it .git that no build step ever reads. Shallow
# does not fix it: CMake pairs --depth 1 with --no-single-branch so the tag
# stays reachable, which re-fetches every branch, and a depth-1 clone of
# nlohmann/json still weighed 188 MB -- 57 tags, each dragging in its own tree,
# including 53 MB and 23 MB blobs reachable from no ref we use. The five
# tarballs extract to 38 MB with no .git at all.
#
# URL_HASH pins each archive by content, so a changed upstream artifact fails
# configure loudly instead of silently building something else.
# ---------------------------------------------------------------------------
# Extracted-file timestamps: without this, CMake 3.24+ warns on every URL fetch.
if(POLICY CMP0135)
    cmake_policy(SET CMP0135 NEW)
endif()
include(FetchContent)

# nlohmann/json (public dependency -- json types in the API)
find_package(nlohmann_json 3.11 QUIET)
if(NOT nlohmann_json_FOUND)
    message(STATUS "nlohmann_json not found -- fetching via FetchContent")
    FetchContent_Declare(
        json
        URL      https://github.com/nlohmann/json/archive/refs/tags/v3.11.3.tar.gz
        URL_HASH SHA256=0d8ef5af7f9794e3263480193c491549b2ba6cc74bb018906202ada498a79406
    )
    # Only populate the headers; do not create install rules for the fetched target
    set(JSON_Install OFF CACHE BOOL "" FORCE)
    FetchContent_MakeAvailable(json)
    set(GAIA_JSON_FETCHED TRUE)
    # Retrieve the include directory from the fetched target for manual use
    get_target_property(GAIA_JSON_INCLUDE_DIR nlohmann_json::nlohmann_json INTERFACE_INCLUDE_DIRECTORIES)
else()
    set(GAIA_JSON_FETCHED FALSE)
endif()

# cpp-httplib (private dependency -- implementation detail)
# The version is required: the servers rely on this release applying the request
# size limit to chunked bodies and bounding request headers. An installed copy of
# any other release is passed over for the pinned one.
find_package(httplib 0.67 QUIET)
if(NOT httplib_FOUND)
    message(STATUS "cpp-httplib 0.67 not found -- fetching via FetchContent")
    FetchContent_Declare(
        httplib
        URL      https://github.com/yhirose/cpp-httplib/archive/refs/tags/v0.67.0.tar.gz
        URL_HASH SHA256=be711ddaf7a3655d8f23aa5655709250b24d247aedd4b2629989d18b6164e5be
    )
    FetchContent_MakeAvailable(httplib)
endif()
# Set for every target so each translation unit sees the same httplib classes.
# A request or response may carry at most 100 header lines of 8 KiB each.
# EXPECT_100_THRESHOLD=0: the client sends a request body at once, with no
# "Expect: 100-continue" round trip (and up to a second's wait) before each model call.
# HTTPS trust uses cpp-httplib's platform defaults (macOS Keychain via Security +
# CoreFoundation; Windows Schannel via crypt32; OpenSSL default verify paths on Linux)
# so static OpenSSL builds trust the same roots as the host OS.
add_compile_definitions(
    CPPHTTPLIB_LISTEN_BACKLOG=128
    CPPHTTPLIB_HEADER_MAX_LENGTH=8192
    CPPHTTPLIB_HEADER_MAX_COUNT=100
    CPPHTTPLIB_EXPECT_100_THRESHOLD=0
)
# cpp-httplib needs the Windows 10 API; MSVC's SDK headers default to it, MinGW's do not.
if(WIN32 AND NOT CMAKE_CXX_FLAGS MATCHES "_WIN32_WINNT" AND NOT CMAKE_C_FLAGS MATCHES "_WIN32_WINNT")
    add_compile_definitions(_WIN32_WINNT=0x0A00 WINVER=0x0A00)
endif()

# yaml-cpp (private dependency -- SKILL.md frontmatter parsing).
# Kept out of the public headers: skill.h exposes nlohmann::json blobs, never
# YAML::Node, so consumers never need yaml-cpp on their include path.
find_package(yaml-cpp 0.8 QUIET)
if(NOT yaml-cpp_FOUND)
    message(STATUS "yaml-cpp not found -- fetching via FetchContent")
    set(_GAIA_SAVE_BSL_YAML ${BUILD_SHARED_LIBS})
    set(BUILD_SHARED_LIBS OFF)
    set(YAML_CPP_BUILD_TESTS OFF CACHE BOOL "" FORCE)
    set(YAML_CPP_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
    set(YAML_CPP_BUILD_CONTRIB OFF CACHE BOOL "" FORCE)
    # Installed alongside gaia_core: it is linked into the static library, so
    # the install prefix must carry it (and its config package) for a consumer
    # to link the result.
    set(YAML_CPP_INSTALL ON CACHE BOOL "" FORCE)
    set(YAML_CPP_FORMAT_SOURCE OFF CACHE BOOL "" FORCE)
    # yaml-cpp 0.8.0 asks for cmake_minimum_required(3.4), which CMake 4.x
    # rejects outright. Floor it for this subproject only.
    set(_GAIA_SAVE_POLICY_MIN ${CMAKE_POLICY_VERSION_MINIMUM})
    set(CMAKE_POLICY_VERSION_MINIMUM 3.5)
    FetchContent_Declare(
        yaml-cpp
        URL      https://github.com/jbeder/yaml-cpp/archive/refs/tags/0.8.0.tar.gz
        URL_HASH SHA256=fbe74bbdcee21d656715688706da3c8becfd946d92cd44705cc6098bb23b3a16
    )
    FetchContent_MakeAvailable(yaml-cpp)
    set(CMAKE_POLICY_VERSION_MINIMUM ${_GAIA_SAVE_POLICY_MIN})
    set(BUILD_SHARED_LIBS ${_GAIA_SAVE_BSL_YAML})

    # yaml-cpp 0.8.0 predates the libstdc++ 13 header cleanup: its
    # emitterutils.cpp uses uint16_t without including <cstdint>, so it fails to
    # compile on GCC 13+ (the STX runner ships GCC 15). Upstream fixed this after
    # the tag; force the include rather than drift off the pinned 0.8.0.
    if(TARGET yaml-cpp AND NOT MSVC)
        target_compile_options(yaml-cpp PRIVATE -include cstdint)
    endif()
endif()

# FTXUI — reactive TUI framework (optional, gated behind GAIA_BUILD_TUI)
# FTXUI must always be built static — it doesn't export symbols for DLL builds,
# so BUILD_SHARED_LIBS=ON causes LNK1181 on Windows.
option(GAIA_BUILD_TUI "Build FTXUI-based TUI console" ON)
if(GAIA_BUILD_TUI)
    find_package(ftxui QUIET)
    if(NOT ftxui_FOUND)
        message(STATUS "FTXUI not found -- fetching via FetchContent")
        # Save and override BUILD_SHARED_LIBS so FTXUI always builds static
        set(_GAIA_SAVE_BSL ${BUILD_SHARED_LIBS})
        set(BUILD_SHARED_LIBS OFF)
        FetchContent_Declare(
            ftxui
            URL      https://github.com/ArthurSonzogni/FTXUI/archive/refs/tags/v6.1.9.tar.gz
            URL_HASH SHA256=45819c1e54914783d4a1ca5633885035d74146778a1f74e1213cdb7b76340e71
        )
        FetchContent_MakeAvailable(ftxui)
        set(BUILD_SHARED_LIBS ${_GAIA_SAVE_BSL})
    endif()
endif()

# ---------------------------------------------------------------------------
# SQLite — vendored amalgamation (third_party/sqlite), NOT find_package
# ---------------------------------------------------------------------------
# Deliberately no system-SQLite fallback: a distro build may lack FTS5 or use
# different compile-time defaults, and that only surfaces at query time on one
# platform. Compiling the amalgamation gives all three platforms identical
# semantics. See cpp/third_party/sqlite/README.md.
#
# An OBJECT library keeps SQLite's own warnings out of gaia_core's -Wall/-W4
# without loosening them for our code, and its objects are baked straight into
# gaia_core, so nothing extra ends up in the install export set.
add_library(gaia_sqlite3 OBJECT third_party/sqlite/sqlite3.c)

set(GAIA_SQLITE_INCLUDE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/third_party/sqlite)

target_include_directories(gaia_sqlite3 PRIVATE ${GAIA_SQLITE_INCLUDE_DIR})

set_target_properties(gaia_sqlite3 PROPERTIES
    POSITION_INDEPENDENT_CODE ON
    C_STANDARD 99
)

# Applied to both the amalgamation and to src/database.cpp, which includes
# sqlite3.h — the two must agree or the header describes a different build than
# the one linked in.
set(GAIA_SQLITE_DEFINITIONS
    # Full-text search. A missing flag fails at *query* time, not build time —
    # tests/test_database.cpp has an FTS5 smoke test that catches a silent drop.
    SQLITE_ENABLE_FTS5
    # Serialized mode: a gaia::Database may be shared across threads.
    SQLITE_THREADSAFE=1
    # Reject double-quoted string literals, so a typo'd column name is an error
    # instead of silently becoming a string constant.
    SQLITE_DQS=0
    # Foreign-key constraints enforced unless a caller opts out.
    SQLITE_DEFAULT_FOREIGN_KEYS=1
    # Reject LIKE against BLOBs rather than coercing.
    SQLITE_LIKE_DOESNT_MATCH_BLOBS
    # WAL commits sync the WAL, not the whole database — the standard WAL default.
    SQLITE_DEFAULT_WAL_SYNCHRONOUS=1
    # Views/triggers/indexes can't invoke non-SQLITE_INNOCUOUS functions.
    SQLITE_TRUSTED_SCHEMA=0
    # Drop the global allocation counters we never read.
    SQLITE_DEFAULT_MEMSTATUS=0
    # Depth of the expression tree is bounded by SQLITE_MAX_SQL_LENGTH instead
    # of a separate, lower limit that rejects legitimate generated SQL.
    SQLITE_MAX_EXPR_DEPTH=0
)
# Note: no SQLITE_OMIT_* flags — upstream documents those as unsupported with
# the amalgamation. Loadable extensions are instead disabled per-connection via
# sqlite3_db_config() in src/database.cpp, which is a runtime guarantee.

target_compile_definitions(gaia_sqlite3 PRIVATE ${GAIA_SQLITE_DEFINITIONS})

# Third-party source: never our warnings to fix.
target_compile_options(gaia_sqlite3 PRIVATE
    $<$<C_COMPILER_ID:MSVC>:/W0>
    $<$<NOT:$<C_COMPILER_ID:MSVC>>:-w>
)

# stb — vendored image decode/encode (third_party/stb), an OBJECT library for
# the same reasons as SQLite. See cpp/third_party/stb/README.md.
add_library(gaia_stb OBJECT third_party/stb/stb_impl.c)
set(GAIA_STB_INCLUDE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/third_party/stb)
target_include_directories(gaia_stb PRIVATE ${GAIA_STB_INCLUDE_DIR})
set_target_properties(gaia_stb PROPERTIES
    POSITION_INDEPENDENT_CODE ON
    C_STANDARD 99
)
target_compile_options(gaia_stb PRIVATE
    $<$<C_COMPILER_ID:MSVC>:/W0>
    $<$<NOT:$<C_COMPILER_ID:MSVC>>:-w>
)

# Google Test (unit tests and/or integration tests)
if(GAIA_BUILD_TESTS OR GAIA_BUILD_INTEGRATION_TESTS)
    find_package(GTest QUIET)
    if(NOT GTest_FOUND)
        message(STATUS "GTest not found -- fetching via FetchContent")
        FetchContent_Declare(
            googletest
            URL      https://github.com/google/googletest/archive/refs/tags/v1.14.0.tar.gz
            URL_HASH SHA256=8ad598c73ad796e0d8280b082cebd82a630d73e73cd3c70057938a6501bba5d7
        )
        set(gtest_force_shared_crt ON CACHE BOOL "" FORCE)
        FetchContent_MakeAvailable(googletest)
    endif()
endif()

# ---------------------------------------------------------------------------
# Library
# ---------------------------------------------------------------------------
add_library(gaia_core
    src/types.cpp
    src/env_var.cpp
    src/settings.cpp
    src/model_registry.cpp
    src/image.cpp
    src/tool_registry.cpp
    src/tool_draft.cpp
    src/console.cpp
    src/clean_console.cpp
    src/json_bounds.cpp
    src/visible_text.cpp
    src/json_utils.cpp
    src/http_client.cpp
    src/hardware_facts.cpp
    src/lemonade_client.cpp
    src/local_only.cpp
    src/planted_instructions.cpp
    src/agent.cpp
    src/visible_file_reads.cpp
    src/context_eviction.cpp
    src/context_load.cpp
    src/history_summary.cpp
    src/tool_result_summary.cpp
    src/agent_events.cpp
    src/run_budget.cpp
    src/secure_random.cpp
    src/mcp_client.cpp
    src/mcp_registry.cpp
    src/security.cpp
    src/shell_grant.cpp
    src/shell_private_fetch.cpp
    src/gh_policy.cpp
    src/one_time_commands.cpp
    src/internet_refusal.cpp
    src/sse_parser.cpp
    src/null_redirects.cpp
    src/process.cpp
    src/child_env.cpp
    src/file_change_scope.cpp
    src/file_changes.cpp
    src/file_tools.cpp
    src/ignore.cpp
    src/git_tools.cpp
    src/session.cpp
    src/vector_index.cpp
    src/repl.cpp
    src/json_event_handler.cpp
    src/approval_text.cpp
    src/tool_access.cpp
    src/chunking.cpp
    src/skill.cpp
    src/skill_yaml.cpp
    src/skill_sets.cpp
    src/skill_library.cpp
    src/skill_overlay.cpp
    src/skill_signing.cpp
    src/database.cpp
    src/bookmark_tool.cpp
    src/scratchpad_tools.cpp
    src/api_server.cpp
    src/egress.cpp
    src/browser_pane.cpp
    src/web_tools.cpp
    src/workspace.cpp
    src/shell_guard.cpp
    src/document_index.cpp
    src/pdf_text.cpp
    src/html_text.cpp
    src/memory_store.cpp
    src/automation_store.cpp
    src/replace_file.cpp
    src/user_folders.cpp
    src/media_tools.cpp
    src/transcript_tools.cpp
    src/keyring.cpp
    src/mcp_stdio_server.cpp
    src/secrets.cpp
    src/shell_audit.cpp
)

# SQLite is compiled straight into gaia_core. Consuming the OBJECT library via
# $<TARGET_OBJECTS:> rather than target_link_libraries keeps gaia_sqlite3 out of
# gaia_core's link interface, so install(EXPORT) has nothing extra to resolve —
# the same approach this file already takes for the fetched httplib/json.
target_sources(gaia_core PRIVATE $<TARGET_OBJECTS:gaia_sqlite3> $<TARGET_OBJECTS:gaia_stb>)
target_include_directories(gaia_core PRIVATE ${GAIA_SQLITE_INCLUDE_DIR} ${GAIA_STB_INCLUDE_DIR})
target_compile_definitions(gaia_core PRIVATE ${GAIA_SQLITE_DEFINITIONS})

# GCC on MinGW runs thread_local destructors on freed memory; see the file.
if(MINGW AND CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
    target_sources(gaia_core PRIVATE src/mingw_thread_exit.cpp)
endif()

# TUI sources (conditional on FTXUI availability)
if(GAIA_BUILD_TUI)
    target_sources(gaia_core PRIVATE
        src/tui_markdown.cpp
        src/tui_transcript.cpp
        src/tui_app.cpp
    )
    target_compile_definitions(gaia_core PUBLIC GAIA_HAS_TUI=1)
endif()

add_library(gaia::gaia_core ALIAS gaia_core)
target_compile_definitions(gaia_core PRIVATE GAIA_CORE_VERSION="${PROJECT_VERSION}")

include(GenerateExportHeader)
generate_export_header(gaia_core
    EXPORT_MACRO_NAME GAIA_API
    EXPORT_FILE_NAME  ${CMAKE_CURRENT_BINARY_DIR}/include/gaia/export.h
)

target_include_directories(gaia_core PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>
    $<INSTALL_INTERFACE:include>
)

set_target_properties(gaia_core PROPERTIES
    POSITION_INDEPENDENT_CODE ON
)

# Compiler warnings (PRIVATE -- consumers pick their own warning level)
target_compile_options(gaia_core PRIVATE
    $<$<CXX_COMPILER_ID:MSVC>:/W4>
    $<$<NOT:$<CXX_COMPILER_ID:MSVC>>:-Wall -Wextra -Wpedantic>
)

# Link libraries.
# When nlohmann_json is fetched via FetchContent it cannot be part of an
# install export set.  We add only the include directory (not the CMake
# target) so that install(EXPORT) does not see a non-installable dependency.
if(GAIA_JSON_FETCHED)
    # Add include path only -- no CMake target dependency recorded.
    target_include_directories(gaia_core
        PUBLIC  $<BUILD_INTERFACE:${GAIA_JSON_INCLUDE_DIR}>
    )
else()
    # System install: safe to export the dependency.
    target_link_libraries(gaia_core PUBLIC nlohmann_json::nlohmann_json)
endif()

# httplib is PRIVATE (implementation detail, header-only).
# When fetched via FetchContent, use include directories only so the
# FetchContent target is not recorded in the install export set (which would
# force consumers to find httplib even though it's compiled into gaia_core).
if(httplib_FOUND)
    target_link_libraries(gaia_core PRIVATE httplib::httplib)
else()
    target_include_directories(gaia_core SYSTEM PRIVATE
        $<TARGET_PROPERTY:httplib::httplib,INTERFACE_INCLUDE_DIRECTORIES>
    )
endif()

# yaml-cpp is PRIVATE (SKILL.md parsing detail — never in a public header), but
# gaia_core is static, so it still reaches the exported link interface and a
# consumer of the installed package must resolve it. Whether it came from the
# system or from FetchContent, it installs its own config package into the same
# prefix, so find_dependency() finds it either way.
target_link_libraries(gaia_core PRIVATE yaml-cpp::yaml-cpp)

# Platform-specific libraries
if(UNIX)
    target_link_libraries(gaia_core PUBLIC pthread)
    # SQLite references dlopen/dlsym on Unix even with extension loading
    # disabled at runtime; the symbols must resolve at link time.
    target_link_libraries(gaia_core PRIVATE ${CMAKE_DL_LIBS})
endif()
if(WIN32)
    target_link_libraries(gaia_core PRIVATE ws2_32 advapi32 bcrypt shell32 cfgmgr32)
endif()

# FTXUI (TUI console — optional)
if(GAIA_BUILD_TUI)
    target_link_libraries(gaia_core PRIVATE
        ftxui::component ftxui::dom ftxui::screen
    )
    message(STATUS "GAIA TUI: enabled (FTXUI)")
else()
    message(STATUS "GAIA TUI: disabled")
endif()

# HTTPS support — auto-detected. No flags required; OpenSSL is used when available.
find_package(OpenSSL QUIET)
if(OpenSSL_FOUND AND OPENSSL_VERSION VERSION_LESS 3.0)
    message(FATAL_ERROR
        "GAIA's HTTPS support needs OpenSSL 3.0 or newer; CMake found ${OPENSSL_VERSION}. "
        "Install OpenSSL 3 and point OPENSSL_ROOT_DIR at it, or build without HTTPS: "
        "-DCMAKE_DISABLE_FIND_PACKAGE_OpenSSL=ON.")
endif()
if(OpenSSL_FOUND)
    # Platform trust-store libraries used by cpp-httplib's OpenSSL client
    # (Keychain on macOS, CryptoAPI/Schannel on Windows).
    set(GAIA_SSL_PLATFORM_LIBS)
    if(APPLE)
        list(APPEND GAIA_SSL_PLATFORM_LIBS "-framework CoreFoundation" "-framework Security")
    elseif(WIN32)
        list(APPEND GAIA_SSL_PLATFORM_LIBS crypt32)
    endif()
    target_compile_definitions(gaia_core PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
    target_link_libraries(gaia_core PRIVATE OpenSSL::SSL OpenSSL::Crypto ${GAIA_SSL_PLATFORM_LIBS})
    set(GAIA_REQUIRE_FIND_OPENSSL TRUE)
    message(STATUS "GAIA SSL: enabled")
else()
    set(GAIA_REQUIRE_FIND_OPENSSL FALSE)
    message(STATUS "GAIA SSL: not available (HTTP only)")
endif()

# gzip Content-Encoding support — auto-detected so web_fetch can decode compressed pages.
find_package(ZLIB QUIET)
if(ZLIB_FOUND)
    target_compile_definitions(gaia_core PRIVATE CPPHTTPLIB_ZLIB_SUPPORT)
    target_link_libraries(gaia_core PRIVATE ZLIB::ZLIB)
    set(GAIA_REQUIRE_FIND_ZLIB TRUE)
    message(STATUS "GAIA ZLIB: enabled")
else()
    set(GAIA_REQUIRE_FIND_ZLIB FALSE)
    message(STATUS "GAIA ZLIB: not available (gzip responses unsupported)")
endif()

# ---------------------------------------------------------------------------
# gaia_testing: the mock LLM server tests use, packaged for embedders. Its
# header hides httplib, so a consumer never includes it.
# ---------------------------------------------------------------------------
if(CMAKE_PROJECT_NAME STREQUAL PROJECT_NAME)
    option(GAIA_BUILD_TESTING_LIB "Build and install gaia::gaia_testing (mock LLM server)" ON)
else()
    # The tests link it, so a sub-project that turns them on gets it too.
    option(GAIA_BUILD_TESTING_LIB "Build and install gaia::gaia_testing (mock LLM server)" ${GAIA_BUILD_TESTS})
endif()
if(GAIA_BUILD_TESTING_LIB)
    add_library(gaia_testing STATIC tests/support/mock_llm_server.cpp)
    add_library(gaia::gaia_testing ALIAS gaia_testing)
    target_include_directories(gaia_testing PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/tests/support/include>
        $<INSTALL_INTERFACE:include>
    )
    set_target_properties(gaia_testing PROPERTIES POSITION_INDEPENDENT_CODE ON)
    if(GAIA_JSON_FETCHED)
        target_include_directories(gaia_testing PRIVATE $<BUILD_INTERFACE:${GAIA_JSON_INCLUDE_DIR}>)
    else()
        target_link_libraries(gaia_testing PRIVATE nlohmann_json::nlohmann_json)
    endif()
    if(httplib_FOUND)
        target_link_libraries(gaia_testing PRIVATE httplib::httplib)
    else()
        target_include_directories(gaia_testing SYSTEM PRIVATE
            $<TARGET_PROPERTY:httplib::httplib,INTERFACE_INCLUDE_DIRECTORIES>)
    endif()
    # httplib's classes must match gaia_core's build of them (ODR).
    if(OpenSSL_FOUND)
        target_compile_definitions(gaia_testing PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
        target_link_libraries(gaia_testing PRIVATE OpenSSL::SSL OpenSSL::Crypto)
    endif()
    if(UNIX)
        target_link_libraries(gaia_testing PUBLIC pthread)
    endif()
    if(WIN32)
        target_link_libraries(gaia_testing PRIVATE ws2_32)
    endif()
endif()

# ---------------------------------------------------------------------------
# gaiacpp: the general-purpose GAIA agent (headless, serve, interactive)
# ---------------------------------------------------------------------------
if(GAIA_BUILD_GAIA_AGENT OR GAIA_BUILD_TESTS)
    # MSVC otherwise decodes a BOM-less UTF-8 source using the local
    # code page. That changes literal bullet markers and even the measured
    # lengths of the multilingual passages used to test document retrieval.
    if(MSVC)
        set_property(SOURCE agents/gaiacpp/prompt_learning.cpp
                            tests/test_prompt_learning.cpp tests/test_document_index.cpp
                            tests/test_memory_store.cpp
                     APPEND PROPERTY COMPILE_OPTIONS /utf-8)
    endif()

    # Private, text-only interpreter for learned transforms. No package loader,
    # OS, I/O or debug library. Compile as C++ so protected Lua errors unwind
    # C++ guards. Nothing from Lua is exposed by the installed SDK.
    FetchContent_Declare(gaia_lua
        URL https://www.lua.org/ftp/lua-5.4.9.tar.gz
        URL_HASH SHA256=2335b6c582a52654f94612bf10d2f4672805d05329aa6568b1d8cd9e5c6fb8e6
    )
    FetchContent_MakeAvailable(gaia_lua)
    set(_transform_sources)
    foreach(_unit lapi lcode lctype ldebug ldo ldump lfunc lgc llex lmem lobject
                  lopcodes lparser lstate lstring ltable ltm lundump lvm lzio
                  lauxlib lbaselib lmathlib lstrlib ltablib)
        list(APPEND _transform_sources "${gaia_lua_SOURCE_DIR}/src/${_unit}.c")
    endforeach()
    set_source_files_properties(${_transform_sources} PROPERTIES LANGUAGE CXX)
    add_library(gaiacpp_transform STATIC ${_transform_sources} agents/gaiacpp/transform.cpp)
    target_compile_features(gaiacpp_transform PRIVATE cxx_std_17)
    target_include_directories(gaiacpp_transform PRIVATE "${gaia_lua_SOURCE_DIR}/src")
    target_link_libraries(gaiacpp_transform PRIVATE nlohmann_json::nlohmann_json)

    # GAIA's voice rules: the Python agent's always-on gaia-voice skill, compiled in.
    set(GAIA_VOICE_SKILL "${CMAKE_CURRENT_SOURCE_DIR}/../hub/agents/gaia/python/gaiapy/skills/gaia-voice/SKILL.md")
    if(NOT EXISTS "${GAIA_VOICE_SKILL}")
        message(FATAL_ERROR "gaiacpp's system prompt is built from ${GAIA_VOICE_SKILL}, which is missing. "
                            "Build from a full GAIA checkout.")
    endif()
    set(_gaia_voice_source "${CMAKE_CURRENT_BINARY_DIR}/gaia_voice_skill.cpp")
    add_custom_command(
        OUTPUT "${_gaia_voice_source}"
        COMMAND ${CMAKE_COMMAND} "-DIN=${GAIA_VOICE_SKILL}" "-DOUT=${_gaia_voice_source}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/EmbedGaiaVoice.cmake"
        DEPENDS "${GAIA_VOICE_SKILL}" "${CMAKE_CURRENT_SOURCE_DIR}/cmake/EmbedGaiaVoice.cmake"
        COMMENT "Embedding GAIA's voice rules"
        VERBATIM)
    add_library(gaiacpp_voice STATIC agents/gaiacpp/gaia_voice.cpp "${_gaia_voice_source}")
    target_include_directories(gaiacpp_voice PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/agents/gaiacpp")
endif()
if(GAIA_BUILD_GAIA_AGENT)
    add_executable(gaiacpp
        agents/gaiacpp/main.cpp
        agents/gaiacpp/gaia_agent.cpp
        agents/gaiacpp/file_answers.cpp
        agents/gaiacpp/project_context.cpp
        agents/gaiacpp/project_index.cpp
        agents/gaiacpp/task_checks.cpp
        agents/gaiacpp/document_history.cpp
        agents/gaiacpp/skill_suggester.cpp
        agents/gaiacpp/delegation.cpp
        agents/gaiacpp/learning.cpp
        agents/gaiacpp/prompt_learning.cpp
        agents/gaiacpp/learned_table.cpp
        agents/gaiacpp/learned_program.cpp
        agents/gaiacpp/routine.cpp
        agents/gaiacpp/script_runner.cpp
        agents/gaiacpp/user_practice.cpp
        agents/gaiacpp/prompt_agent.cpp
        agents/gaiacpp/sidecar.cpp
        agents/gaiacpp/stdio_server.cpp
        agents/gaiacpp/acp_server.cpp
        agents/gaiacpp/bash_tools.cpp
        agents/gaiacpp/dev_servers.cpp
        agents/gaiacpp/tool_search.cpp
        agents/gaiacpp/app_help.cpp
        agents/gaiacpp/wait_condition.cpp
        agents/gaiacpp/cli_setup.cpp
        agents/gaiacpp/desktop_tools.cpp
        agents/gaiacpp/engineering_tools.cpp
        agents/gaiacpp/data_tool.cpp
        agents/gaiacpp/mail_tools.cpp
        agents/gaiacpp/skill_packages.cpp
        agents/gaiacpp/workspace_command.cpp
        agents/gaiacpp/session_files.cpp
        agents/gaiacpp/daemon_watch.cpp
        agents/gaiacpp/gaia_setup.cpp
        agents/gaiacpp/result_schema.cpp
        agents/gaiacpp/embedded_skills.cpp
    )
    # The starter skills ride inside the binary, so every install has them.
    option(GAIACPP_EMBED_SKILLS "Carry the starter skills (hub/skills) inside gaiacpp" ON)
    if(GAIACPP_EMBED_SKILLS)
        set(GAIACPP_SKILLS_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../hub/skills" CACHE PATH
            "The starter skills gaiacpp carries")
        set(_embedded_skills "${CMAKE_CURRENT_BINARY_DIR}/embedded_skills_data.cpp")
        file(GLOB_RECURSE _starter_skill_files CONFIGURE_DEPENDS "${GAIACPP_SKILLS_DIR}/*")
        add_custom_command(
            OUTPUT "${_embedded_skills}"
            COMMAND ${CMAKE_COMMAND} "-DSKILLS_DIR=${GAIACPP_SKILLS_DIR}" "-DOUT=${_embedded_skills}"
                    -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/EmbedSkills.cmake"
            DEPENDS ${_starter_skill_files} "${CMAKE_CURRENT_SOURCE_DIR}/cmake/EmbedSkills.cmake"
            COMMENT "Embedding the starter skills"
            VERBATIM)
        target_sources(gaiacpp PRIVATE "${_embedded_skills}")
        target_include_directories(gaiacpp PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/agents/gaiacpp")
        target_compile_definitions(gaiacpp PRIVATE GAIACPP_EMBED_SKILLS)
    endif()
    # The environment-path helper is shared with gaia_core but stays internal.
    target_include_directories(gaiacpp PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
    # A GAIA release stamps its own version (0.25.4, 0.25.4-rc.1); the daemon
    # and the release checks read it back from `gaiacpp --version`.
    # Left alone it follows PROJECT_VERSION on every configure, so a build directory
    # made before a version bump doesn't go on reporting the old one; a value set with
    # -DGAIACPP_VERSION=... (or in ccmake) stays. The last clause adopts a directory an
    # older CMakeLists configured, which cached its default under that help text.
    get_property(_gaiacpp_version_help CACHE GAIACPP_VERSION PROPERTY HELPSTRING)
    if(NOT DEFINED CACHE{GAIACPP_VERSION}
       OR "$CACHE{GAIACPP_VERSION}" STREQUAL "$CACHE{GAIACPP_VERSION_DEFAULTED_TO}"
       OR (NOT DEFINED CACHE{GAIACPP_VERSION_DEFAULTED_TO}
           AND _gaiacpp_version_help STREQUAL "Version gaiacpp reports"))
        set(GAIACPP_VERSION "${PROJECT_VERSION}" CACHE STRING
            "Version gaiacpp reports; follows the project's version unless set" FORCE)
        set(GAIACPP_VERSION_DEFAULTED_TO "${PROJECT_VERSION}" CACHE INTERNAL
            "The default GAIACPP_VERSION was last given; a different value was set by hand")
    endif()
    target_compile_definitions(gaiacpp PRIVATE GAIACPP_VERSION="${GAIACPP_VERSION}")
    # The minimum Lemonade Server version lives in src/gaia/version.py so gaiacpp
    # and Python enforce the same floor on /v1/gaia/init.
    set(_gaia_version_py "${CMAKE_CURRENT_SOURCE_DIR}/../src/gaia/version.py")
    if(EXISTS "${_gaia_version_py}")
        file(STRINGS "${_gaia_version_py}" _gaia_min_lemonade_line REGEX "^LEMONADE_MIN_VERSION = \"[^\"]+\"")
        if(NOT _gaia_min_lemonade_line MATCHES "\"([^\"]+)\"")
            message(FATAL_ERROR "LEMONADE_MIN_VERSION not found in ${_gaia_version_py}; "
                                "gaiacpp pins its minimum Lemonade version from that line.")
        endif()
        set(GAIA_MIN_LEMONADE_VERSION "${CMAKE_MATCH_1}")
    else()
        set(GAIA_MIN_LEMONADE_VERSION "2026.44.1" CACHE STRING "Minimum Lemonade Server version gaiacpp requires")
    endif()
    target_compile_definitions(gaiacpp PRIVATE GAIA_MIN_LEMONADE_VERSION="${GAIA_MIN_LEMONADE_VERSION}")
    target_link_libraries(gaiacpp PRIVATE gaia::gaia_core gaiacpp_voice gaiacpp_transform)
    if(httplib_FOUND)
        target_link_libraries(gaiacpp PRIVATE httplib::httplib)
    else()
        target_include_directories(gaiacpp SYSTEM PRIVATE
            $<TARGET_PROPERTY:httplib::httplib,INTERFACE_INCLUDE_DIRECTORIES>)
    endif()
    # httplib's classes must match gaia_core's build of them (ODR).
    if(OpenSSL_FOUND)
        target_compile_definitions(gaiacpp PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
        target_link_libraries(gaiacpp PRIVATE OpenSSL::SSL OpenSSL::Crypto ${GAIA_SSL_PLATFORM_LIBS})
    endif()
    if(ZLIB_FOUND)
        target_compile_definitions(gaiacpp PRIVATE CPPHTTPLIB_ZLIB_SUPPORT)
        target_link_libraries(gaiacpp PRIVATE ZLIB::ZLIB)
    endif()
    if(WIN32)
        target_link_libraries(gaiacpp PRIVATE psapi ws2_32 advapi32 wtsapi32)
        # The manifest makes UTF-8 the process code page, so a path outside the
        # PC's legacy code page survives every narrow string and file call.
        if(MSVC)
            target_sources(gaiacpp PRIVATE agents/gaiacpp/gaiacpp.manifest)
        else()
            enable_language(RC)
            target_sources(gaiacpp PRIVATE agents/gaiacpp/gaiacpp.rc)
        endif()
    endif()
    # Release archives must run on older distros than the build host (Lemonade
    # ships to Ubuntu 24.04, Debian 13, Fedora): carry the C++ runtime inside.
    option(GAIA_STATIC_CXX_RUNTIME "Link libstdc++/libgcc statically into gaiacpp" OFF)
    if(GAIA_STATIC_CXX_RUNTIME AND CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
        target_link_options(gaiacpp PRIVATE -static-libstdc++ -static-libgcc)
    endif()
endif()

# ---------------------------------------------------------------------------
# Examples
# ---------------------------------------------------------------------------
if(GAIA_BUILD_EXAMPLES AND WIN32)
    add_executable(health_agent examples/health_agent.cpp)
    target_link_libraries(health_agent PRIVATE gaia::gaia_core)

    add_executable(wifi_agent examples/wifi_agent.cpp)
    target_link_libraries(wifi_agent PRIVATE gaia::gaia_core)

    add_executable(process_agent examples/process_agent.cpp)
    target_link_libraries(process_agent PRIVATE gaia::gaia_core psapi advapi32 version shell32 ole32)
endif()

if(GAIA_BUILD_EXAMPLES)
    add_executable(security_demo examples/security_demo.cpp)
    target_link_libraries(security_demo PRIVATE gaia::gaia_core)

    add_executable(vlm_agent examples/vlm_agent.cpp)
    target_link_libraries(vlm_agent PRIVATE gaia::gaia_core)

    add_executable(plan_review_agents examples/plan_review_agents.cpp)
    target_link_libraries(plan_review_agents PRIVATE gaia::gaia_core)
endif()

# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
if(GAIA_BUILD_TESTS)
    enable_testing()

    add_executable(tests_mock
        tests/support/private_temp.cpp
        tests/test_types.cpp
        tests/test_image.cpp
        tests/test_tool_registry.cpp
        tests/test_scratchpad_tools.cpp
        tests/test_tool_approval.cpp
        tests/test_tool_draft.cpp
        tests/test_json_utils.cpp
        tests/test_agent.cpp
        tests/test_agent_vlm.cpp
        tests/test_agent_events.cpp
        tests/test_utf8.cpp
        tests/test_retry_after.cpp
        tests/test_think_tags.cpp
        tests/test_mcp_client.cpp
        tests/test_mcp_registry.cpp
        tests/test_mcp_stdio_server.cpp
        tests/test_secrets.cpp
        tests/test_shell_audit.cpp
        tests/test_windows_file_names.cpp
        tests/test_mcp_http.cpp
        tests/test_mcp_liveness.cpp
        tests/test_agent_resilience.cpp
        tests/test_context_eviction.cpp
        tests/test_context_eviction_adversarial.cpp
        tests/test_context_load.cpp
        tests/test_history_summary.cpp
        tests/test_tool_result_summary.cpp
        tests/test_run_budget.cpp
        tests/test_secure_random.cpp
        tests/test_web_text.cpp
        tests/test_egress.cpp
        tests/test_declined_calls.cpp
        tests/test_skill_library.cpp
        tests/test_skill_overlay.cpp
        tests/test_learned_skills.cpp
        tests/test_skill_learning.cpp
        tests/test_prompt_learning.cpp
        tests/test_workspace.cpp
        tests/test_read_guards.cpp
        tests/test_credential_read_guards.cpp
        tests/test_document_index.cpp
        tests/test_pdf_text.cpp
        tests/test_gaia_agent.cpp
        agents/gaiacpp/gaia_setup.cpp
        tests/test_gaia_voice.cpp
        tests/test_launch_role.cpp
        tests/test_browser_pane.cpp
        tests/test_delegation.cpp
        tests/test_memory_store.cpp
        tests/test_automation_store.cpp
        tests/test_skill_signing.cpp
        tests/test_embedded_skills.cpp
        tests/test_media_tools.cpp
        tests/test_text_util.cpp
        tests/test_settings.cpp
        tests/test_narrowed_catches.cpp
        agents/gaiacpp/gaia_agent.cpp
        agents/gaiacpp/file_answers.cpp
        agents/gaiacpp/project_context.cpp
        agents/gaiacpp/project_index.cpp
        agents/gaiacpp/task_checks.cpp
        agents/gaiacpp/document_history.cpp
        agents/gaiacpp/skill_suggester.cpp
        agents/gaiacpp/delegation.cpp
        agents/gaiacpp/learning.cpp
        agents/gaiacpp/prompt_learning.cpp
        agents/gaiacpp/learned_table.cpp
        agents/gaiacpp/learned_program.cpp
        agents/gaiacpp/routine.cpp
        agents/gaiacpp/script_runner.cpp
        agents/gaiacpp/user_practice.cpp
        agents/gaiacpp/prompt_agent.cpp
        agents/gaiacpp/embedded_skills.cpp
        agents/gaiacpp/bash_tools.cpp
        agents/gaiacpp/dev_servers.cpp
        agents/gaiacpp/tool_search.cpp
        tests/test_tool_search.cpp
        tests/test_skill_tool_calls.cpp
        agents/gaiacpp/app_help.cpp
        tests/test_app_help.cpp
        agents/gaiacpp/wait_condition.cpp
        tests/test_wait_condition.cpp
        agents/gaiacpp/cli_setup.cpp
        agents/gaiacpp/desktop_tools.cpp
        agents/gaiacpp/engineering_tools.cpp
        agents/gaiacpp/data_tool.cpp
        agents/gaiacpp/mail_tools.cpp
        agents/gaiacpp/skill_packages.cpp
        agents/gaiacpp/workspace_command.cpp
        tests/test_cli_setup.cpp
        tests/test_desktop_tools.cpp
        tests/test_engineering_tools.cpp
        agents/gaiacpp/session_files.cpp
        tests/test_session_files.cpp
        agents/gaiacpp/result_schema.cpp
        tests/test_result_schema.cpp
        tests/test_console.cpp
        tests/test_console_and_card_text.cpp
        tests/test_http_client.cpp
        tests/test_hardware_facts.cpp
        tests/test_lemonade_client.cpp
        tests/test_clean_console.cpp
        tests/test_tool_integration.cpp
        tests/test_native_tool_calls.cpp
        tests/test_decision.cpp
        tests/test_security.cpp
        tests/test_null_redirect_checks.cpp
        tests/test_gh_policy.cpp
        tests/test_one_time_commands.cpp
        tests/test_sse_parser.cpp
        tests/test_process.cpp
        tests/test_process_posix.cpp
        tests/test_file_changes.cpp
        tests/test_file_tools.cpp
        tests/test_ignore.cpp
        tests/test_git_tools.cpp
        tests/test_session.cpp
        tests/test_vector_index.cpp
        tests/test_repl.cpp
        tests/test_json_event_handler.cpp
        tests/test_chunking.cpp
        tests/test_skill.cpp
        tests/test_skill_sets.cpp
        tests/test_database.cpp
        tests/test_api_server.cpp
        tests/test_plan_review_example.cpp
        tests/test_testing_lib.cpp
        tests/test_redteam_library.cpp
        tests/test_redteam_binary.cpp
        tests/test_redteam2.cpp
        tests/test_redteam3.cpp
        tests/test_redteam4.cpp
        tests/test_web_fetch_limits.cpp
        tests/test_parity_guards.cpp
        tests/test_dev_servers.cpp
        tests/test_thread_exit.cpp
    )

    if(GAIA_BUILD_BENCHMARKS)
        target_sources(tests_mock PRIVATE benchmarks/learning_matrix.cpp)
    endif()
    if(NOT TARGET gaia_testing)
        message(FATAL_ERROR "GAIA_BUILD_TESTS needs GAIA_BUILD_TESTING_LIB=ON: the tests use gaia::gaia_testing.")
    endif()
    target_link_libraries(tests_mock PRIVATE
        gaia::gaia_core
        gaiacpp_voice
        gaiacpp_transform
        gaia::gaia_testing
        GTest::gtest_main
        GTest::gmock
    )
    if(WIN32)
        target_link_libraries(tests_mock PRIVATE advapi32 wtsapi32)
    endif()
    # The larger test files exceed COFF's default section limit in a Debug build.
    if(MSVC)
        target_compile_options(tests_mock PRIVATE /bigobj)
    endif()

    # VLM tests need httplib (mock LLM server) and the fixtures directory.
    if(httplib_FOUND)
        target_link_libraries(tests_mock PRIVATE httplib::httplib)
    else()
        target_include_directories(tests_mock SYSTEM PRIVATE
            $<TARGET_PROPERTY:httplib::httplib,INTERFACE_INCLUDE_DIRECTORIES>)
    endif()
    if(OpenSSL_FOUND)
        target_compile_definitions(tests_mock PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
        target_link_libraries(tests_mock PRIVATE OpenSSL::SSL OpenSSL::Crypto ${GAIA_SSL_PLATFORM_LIBS})
    endif()
    if(ZLIB_FOUND)
        target_compile_definitions(tests_mock PRIVATE CPPHTTPLIB_ZLIB_SUPPORT)
        target_link_libraries(tests_mock PRIVATE ZLIB::ZLIB)
    endif()

    target_compile_definitions(tests_mock PRIVATE
        GAIA_TEST_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures"
        # The SKILL.md corpora are shared with the Python runtime and live at
        # the repo root. test_skill.cpp discovers them from disk: skills/ must
        # conform, <vendor>_skills/ are third-party inputs that need not.
        GAIA_REPO_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/../tests/fixtures"
        # test_skill_sets.cpp parses cpp/agents/vlm/gaia-agent.yaml to prove a
        # real shipped manifest that declares no skills stays empty and falsy.
        GAIA_CPP_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}"
        # test_gaia_voice.cpp proves the compiled-in voice rules still match the file.
        GAIA_VOICE_SKILL="${GAIA_VOICE_SKILL}"
    )
    target_include_directories(tests_mock PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/tests
        ${CMAKE_CURRENT_SOURCE_DIR}/src)

    # A scriptable, misbehaving MCP stdio server the transport tests drive.
    add_executable(mcp_hostile_server tests/support/mcp_hostile_server.cpp)
    target_link_libraries(mcp_hostile_server PRIVATE nlohmann_json::nlohmann_json)
    add_dependencies(tests_mock mcp_hostile_server)
    target_compile_definitions(tests_mock PRIVATE
        MCP_HOSTILE_SERVER_BIN="$<TARGET_FILE:mcp_hostile_server>")

    # The repo's own MCP stdio server as a program, for the client round trip.
    add_executable(mcp_roundtrip_server tests/support/mcp_roundtrip_server.cpp)
    target_link_libraries(mcp_roundtrip_server PRIVATE gaia_core nlohmann_json::nlohmann_json)
    add_dependencies(tests_mock mcp_roundtrip_server)
    target_compile_definitions(tests_mock PRIVATE
        MCP_ROUNDTRIP_SERVER_BIN="$<TARGET_FILE:mcp_roundtrip_server>")

    # A program that runs until killed, for the automation check runner's deadline.
    add_executable(check_sleeper tests/support/check_sleeper.cpp)
    add_dependencies(tests_mock check_sleeper)
    target_compile_definitions(tests_mock PRIVATE CHECK_SLEEPER_BIN="$<TARGET_FILE:check_sleeper>")

    # Runs the built gaiacpp program end to end against the mock model server:
    # the CLI, and the sidecar HTTP + SSE API the Agent UI and the TUI use.
    if(GAIA_BUILD_GAIA_AGENT)
        target_sources(tests_mock PRIVATE tests/test_gaiacpp_cli.cpp tests/test_gaiacpp_sidecar.cpp)
        target_sources(tests_mock PRIVATE tests/test_long_input.cpp tests/test_shell_confinement.cpp
                       tests/test_shell_confinement_windows.cpp)
        target_sources(tests_mock PRIVATE tests/test_gaia_setup.cpp)
        target_sources(tests_mock PRIVATE tests/test_gaiacpp_stdio.cpp agents/gaiacpp/stdio_server.cpp)
        target_sources(tests_mock PRIVATE tests/test_gaiacpp_acp.cpp agents/gaiacpp/acp_server.cpp)
        target_compile_definitions(tests_mock PRIVATE
            GAIACPP_BIN="$<TARGET_FILE:gaiacpp>"
            GAIA_MIN_LEMONADE_VERSION="${GAIA_MIN_LEMONADE_VERSION}")
        if(GAIACPP_EMBED_SKILLS)
            target_compile_definitions(tests_mock PRIVATE GAIACPP_BIN_HAS_EMBEDDED_SKILLS=1)
        endif()
        add_dependencies(tests_mock gaiacpp)
    endif()

    # TUI tests (conditional -- requires FTXUI)
    if(GAIA_BUILD_TUI)
        target_sources(tests_mock PRIVATE
            tests/test_tui_markdown.cpp
            tests/test_tui_transcript.cpp
            tests/test_tui_app.cpp
        )
        target_link_libraries(tests_mock PRIVATE
            ftxui::component ftxui::dom ftxui::screen
        )
    endif()

    include(GoogleTest)
    gtest_discover_tests(tests_mock)
    if(WIN32)
        set_property(DIRECTORY APPEND PROPERTY TEST_INCLUDE_FILES
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/support/windows_shell_tests.cmake")
    endif()

    # A build without the voice rules must stop, never ship a gaiacpp without them.
    add_test(NAME GaiaVoiceEmbed.AMissingFileStopsTheBuild
        COMMAND ${CMAKE_COMMAND} "-DIN=${CMAKE_CURRENT_BINARY_DIR}/no-such-dir/SKILL.md"
                "-DOUT=${CMAKE_CURRENT_BINARY_DIR}/gaia_voice_missing.cpp"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/EmbedGaiaVoice.cmake")
    set_tests_properties(GaiaVoiceEmbed.AMissingFileStopsTheBuild PROPERTIES
        PASS_REGULAR_EXPRESSION "CMake Error.*no GAIA voice rules at")
endif()

# ---------------------------------------------------------------------------
# Integration tests require a running Lemonade server with both models available:
#   Qwen3-4B-Instruct-2507-GGUF and Gemma-4-E4B-it-GGUF
# Enable with:  cmake ... -DGAIA_BUILD_INTEGRATION_TESTS=ON
# ---------------------------------------------------------------------------
if(GAIA_BUILD_INTEGRATION_TESTS)
    enable_testing()

    add_executable(tests_integration
        tests/integration/test_main.cpp
        tests/integration/test_integration_llm.cpp
        tests/integration/test_integration_mcp.cpp
        tests/integration/test_integration_wifi.cpp
        tests/integration/test_integration_health.cpp
        tests/integration/test_integration_vlm.cpp
        tests/integration/test_integration_tool_calls.cpp
    )

    target_link_libraries(tests_integration PRIVATE
        gaia::gaia_core
        GTest::gtest
    )

    # The version pin is read from the one place GAIA keeps it, so the two can't drift.
    set(_gaia_version_py "${CMAKE_CURRENT_SOURCE_DIR}/../src/gaia/version.py")
    file(STRINGS "${_gaia_version_py}" _gaia_lemonade_line REGEX "^LEMONADE_VERSION = \"[^\"]+\"")
    if(NOT _gaia_lemonade_line MATCHES "\"([^\"]+)\"")
        message(FATAL_ERROR "LEMONADE_VERSION not found in ${_gaia_version_py}; "
                            "the integration tests pin the Lemonade version from that line.")
    endif()
    set(GAIA_PINNED_LEMONADE_VERSION "${CMAKE_MATCH_1}")

    target_compile_definitions(tests_integration PRIVATE
        GAIA_TEST_FIXTURES_DIR="${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures"
        GAIA_PINNED_LEMONADE_VERSION="${GAIA_PINNED_LEMONADE_VERSION}"
    )

    include(GoogleTest)
    # Listed when the tests run: a just-linked binary can fail to start while the build is still going.
    gtest_discover_tests(tests_integration
        DISCOVERY_MODE PRE_TEST
        DISCOVERY_TIMEOUT 60
        PROPERTIES TIMEOUT 300
    )
endif()

# ---------------------------------------------------------------------------
# Benchmarks
# ---------------------------------------------------------------------------
if(GAIA_BUILD_BENCHMARKS)
    add_executable(gaia_benchmarks benchmarks/bench_main.cpp)
    target_link_libraries(gaia_benchmarks PRIVATE gaia::gaia_core)

    target_include_directories(gaia_benchmarks PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/benchmarks
    )

    # httplib is PRIVATE to gaia_core; benchmarks need it for the mock server
    if(httplib_FOUND)
        target_link_libraries(gaia_benchmarks PRIVATE httplib::httplib)
    else()
        target_include_directories(gaia_benchmarks SYSTEM PRIVATE
            $<TARGET_PROPERTY:httplib::httplib,INTERFACE_INCLUDE_DIRECTORIES>)
    endif()

    # OpenSSL / ZLIB defines must match gaia_core for httplib header consistency
    if(OpenSSL_FOUND)
        target_compile_definitions(gaia_benchmarks PRIVATE CPPHTTPLIB_OPENSSL_SUPPORT)
        target_link_libraries(gaia_benchmarks PRIVATE OpenSSL::SSL OpenSSL::Crypto ${GAIA_SSL_PLATFORM_LIBS})
    endif()
    if(ZLIB_FOUND)
        target_compile_definitions(gaia_benchmarks PRIVATE CPPHTTPLIB_ZLIB_SUPPORT)
        target_link_libraries(gaia_benchmarks PRIVATE ZLIB::ZLIB)
    endif()

    # Windows: psapi for GetProcessMemoryInfo
    if(WIN32)
        target_link_libraries(gaia_benchmarks PRIVATE psapi)
    endif()
endif()

# ---------------------------------------------------------------------------
# Install + package config
# ---------------------------------------------------------------------------
include(GNUInstallDirs)
include(CMakePackageConfigHelpers)

install(TARGETS gaia_core
    EXPORT  gaia_coreTargets
    LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
    ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
    RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
    INCLUDES DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}
)

install(DIRECTORY include/gaia DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})

install(FILES ${CMAKE_CURRENT_BINARY_DIR}/include/gaia/export.h
    DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}/gaia
)

install(EXPORT gaia_coreTargets
    FILE      gaia_coreTargets.cmake
    NAMESPACE gaia::
    DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/gaia_core
)

# When nlohmann_json was fetched via FetchContent, bundle its headers in
# the install prefix so consumers don't need a separate json install.
if(GAIA_JSON_FETCHED)
    install(DIRECTORY ${json_SOURCE_DIR}/include/nlohmann
            DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})
    set(GAIA_REQUIRE_FIND_JSON FALSE)
else()
    set(GAIA_REQUIRE_FIND_JSON TRUE)
endif()

# A system cpp-httplib is linked as a target, which a static gaia_core and
# gaia_testing carry into their exported link interface; a fetched one is not.
if(httplib_FOUND)
    set(GAIA_REQUIRE_FIND_HTTPLIB TRUE)
else()
    set(GAIA_REQUIRE_FIND_HTTPLIB FALSE)
endif()

configure_package_config_file(
    cmake/gaia_coreConfig.cmake.in
    ${CMAKE_CURRENT_BINARY_DIR}/gaia_coreConfig.cmake
    INSTALL_DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/gaia_core
)

# GAIA is 0.x: a minor release may break the API, a patch release must not (a
# breaking change forces a minor). So find_package(gaia_core 0.27) accepts any 0.27.x.
write_basic_package_version_file(
    ${CMAKE_CURRENT_BINARY_DIR}/gaia_coreConfigVersion.cmake
    VERSION     ${PROJECT_VERSION}
    COMPATIBILITY SameMinorVersion
)

install(FILES
    ${CMAKE_CURRENT_BINARY_DIR}/gaia_coreConfig.cmake
    ${CMAKE_CURRENT_BINARY_DIR}/gaia_coreConfigVersion.cmake
    DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/gaia_core
)

# The mock LLM server, for embedders' own tests: find_package(gaia_core COMPONENTS testing).
if(GAIA_BUILD_TESTING_LIB)
    install(TARGETS gaia_testing
        EXPORT  gaia_testingTargets
        ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
        INCLUDES DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}
    )
    install(DIRECTORY tests/support/include/gaia/testing
        DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}/gaia
    )
    install(EXPORT gaia_testingTargets
        FILE      gaia_testingTargets.cmake
        NAMESPACE gaia::
        DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/gaia_core
    )
endif()
