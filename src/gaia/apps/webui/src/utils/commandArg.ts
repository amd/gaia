// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The shell tool's arguments, as a step shows them: `key: value` joined by
 * ", " for one or two, by newlines for more, in whatever order the model sent.
 */
const COMMAND_ARG = /(?:^|,[ \t]*|\n)[ \t]*command:[ \t]?/;
/** Where the command's value ends: the next argument (the model's short reason is one). A timeout (Fast and light's is in ms) is a number, so a script line about one is not it. */
const NEXT_ARG = /(?:,[ \t]*|\n)[ \t]*(?:working_directory:[ \t]|description:[ \t]|timeout(?:_ms)?:[ \t]?\d+[ \t]*(?:,|\n|$))/;

/**
 * The `command` argument of a shell step's flattened arguments, or null when it has none.
 * It ends only at an argument the shell tool takes, so `-H "Accept: json, Authorization: x"` stays whole.
 */
export function commandArg(detail: string): string | null {
    const start = COMMAND_ARG.exec(detail);
    if (!start) return null;
    const value = detail.slice(start.index + start[0].length);
    const end = NEXT_ARG.exec(value);
    return (end ? value.slice(0, end.index) : value).trim() || null;
}
