# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which ``config.json`` keys belong to a person rather than to the PC.

With accounts, these live in the account's own ``config.json``; every other
key stays in the machine's. The TUI (``tui/internal/accounts``) and gaiacpp
(``cpp/src/accounts.cpp``) carry the same list; a test keeps them equal.
"""

ACCOUNT_CONFIG_KEYS = frozenset(
    {
        "default_model",
        "vision_model",
        "full_access",
        "last_provider",
        "last_model",
        "cloud_reasoning_effort",
        "thinking_levels",
        "undo_retention_days",
        "undo_max_mb",
        "chat_retention_days",
        "project_context",
        "image_model",
        "image_size",
        "image_steps",
        "read_aloud_voice",
        "read_aloud_speed",
        "read_aloud_auto",
        "dynamic_tools",
        "history_compaction",
        "developer_mode",
        "developer_coder",
        "developer_coder_model",
        "feature_tier",
        "flagship_agent",
        "hybrid_cheap_model",
        "hybrid_strong_model",
        "hybrid_classifier_model",
        "hybrid_classifier_timeout",
        "hybrid_policy",
        "run_mode",
        "run_profiles",
        "reduced_motion",
        "harness_mode",
        "harness_parts",
        "features_notice_seen",
        "harness_last_mode",
        "cloud_providers",
    }
)

#: The preferences "Copy preferences from" carries to a new account.
COPYABLE_PREFERENCE_KEYS = (
    "default_model",
    "full_access",
    "last_provider",
    "last_model",
    "run_mode",
    "run_profiles",
)
