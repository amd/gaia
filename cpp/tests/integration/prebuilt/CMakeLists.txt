# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Register the hosted Windows build on the hardware runner without compiling.
# Discover again here so no paths or test lists from the build machine leak in.
cmake_minimum_required(VERSION 3.20)
project(GaiaIntegrationTests LANGUAGES NONE)
enable_testing()
include(GoogleTest)

set(binary "${CMAKE_CURRENT_BINARY_DIR}/tests_integration.exe")
if(NOT EXISTS "${binary}")
    message(FATAL_ERROR "Missing the integration executable at ${binary}")
endif()
add_executable(tests_integration IMPORTED)
set_target_properties(tests_integration PROPERTIES IMPORTED_LOCATION "${binary}")
get_filename_component(fixtures "${CMAKE_CURRENT_SOURCE_DIR}/../../fixtures" ABSOLUTE)
gtest_discover_tests(tests_integration
    DISCOVERY_MODE PRE_TEST
    DISCOVERY_TIMEOUT 60
    PROPERTIES TIMEOUT 300 ENVIRONMENT "GAIA_CPP_FIXTURES_DIR=${fixtures}"
)
