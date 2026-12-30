# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# gaia_core's version is GAIA's release version, read from the one place GAIA keeps
# it (src/gaia/version.py), so the library, the Python package and the tag can't drift.
# Sets GAIA_RELEASE_VERSION to X.Y.Z; a release-candidate stamp (0.27.2rc1) yields
# its base release, since CMake versions are numeric only.

set(_gaia_release_version_py "${CMAKE_CURRENT_LIST_DIR}/../../src/gaia/version.py")
get_filename_component(_gaia_release_version_py "${_gaia_release_version_py}" ABSOLUTE)

if(NOT EXISTS "${_gaia_release_version_py}")
    message(FATAL_ERROR
        "gaia_core takes its version from ${_gaia_release_version_py}, which is missing. "
        "Build cpp/ from inside a GAIA checkout: a FetchContent of the whole repository with "
        "SOURCE_SUBDIR cpp, or a submodule of it. See docs/cpp/integration.mdx.")
endif()

file(STRINGS "${_gaia_release_version_py}" _gaia_release_version_line
     REGEX "^__version__ = \"[0-9]+\\.[0-9]+\\.[0-9]+")
if(NOT _gaia_release_version_line MATCHES "^__version__ = \"([0-9]+\\.[0-9]+\\.[0-9]+)((a|b|rc|\\.dev)[0-9]+)?")
    message(FATAL_ERROR
        "No __version__ = \"X.Y.Z...\" line in ${_gaia_release_version_py}; gaia_core reads "
        "its CMake version from it. Restore that line (util/release_tag.py writes it).")
endif()
set(GAIA_RELEASE_VERSION "${CMAKE_MATCH_1}")
set(GAIA_PRERELEASE_SUFFIX "${CMAKE_MATCH_2}")

# Re-run configure when a release bumps the version.
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${_gaia_release_version_py}")
