# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Git Bash shares the first live MSYS process's /tmp mount. If another
# test exits and PrivateTemp removes that directory, a later shell can
# inherit a missing /tmp and write a startup warning to stderr. Keep the
# shell tool tests independent even under ctest -j, with stderr checked.
foreach(test_name IN LISTS tests_mock_TESTS)
    if(test_name MATCHES "^BashToolsTest[.]")
        set_tests_properties("${test_name}" PROPERTIES RUN_SERIAL TRUE)
    endif()
endforeach()
