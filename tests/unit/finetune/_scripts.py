# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Load util/finetune scripts by path; they are standalone scripts, not a package."""

import importlib.util
from functools import lru_cache
from pathlib import Path

FINETUNE = Path(__file__).resolve().parents[3] / "util" / "finetune"


@lru_cache(maxsize=None)
def load(relpath):
    name = "finetune_" + relpath.replace("/", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, FINETUNE / relpath)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
