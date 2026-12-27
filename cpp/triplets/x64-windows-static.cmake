# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Overlay triplet: static x64 Windows. Same linkage as vcpkg's built-in
# x64-windows-static (static libraries, static MSVC runtime), which this
# overlay replaces when passed via --overlay-triplets / VCPKG_OVERLAY_TRIPLETS.
set(VCPKG_TARGET_ARCHITECTURE x64)
set(VCPKG_CRT_LINKAGE static)
set(VCPKG_LIBRARY_LINKAGE static)
# gaiacpp ships Release only; the built-in triplet also compiles a debug OpenSSL.
set(VCPKG_BUILD_TYPE release)
