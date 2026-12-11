// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Raw tool-call JSON a model emitted as text: `{"tool": "x", "tool_args": {...}}`,
 * with objects nested up to three deep in the arguments.
 *
 * The backend strips these first; this is the Agent UI's safety net. The pattern
 * is _TOOL_CALL_JSON_SUB_RE in src/gaia/ui/sse_handler.py, character for
 * character, and tests/unit/test_webui_constant_drift.py fails if they differ.
 */
export const TOOL_CALL_JSON_SUB_RE = /\s*\{\s*"?tool"?\s*:\s*"[^"]+"\s*,\s*"?tool_args"?\s*:\s*\{[^{}]*(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}[^{}]*)*\}\s*\}/g;

/** `text` without the tool-call JSON in it. */
export function stripToolCallJson(text: string): string {
    return text.replace(TOOL_CALL_JSON_SUB_RE, '');
}
