// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

const LIST_ITEM = /^(\(?[A-Za-z0-9]{1,3}[.)]|\([A-Za-z0-9]{1,3}\)|[-*•])\s/;
const isHeading = (line: string) => /[A-Z]/.test(line) && line === line.toUpperCase();

/** For display only: license files are hard-wrapped at 80 columns, so joins a paragraph's lines into one that wraps to the screen. A list item or a run of all-caps lines (a heading, a disclaimer) starts a line of its own. */
export function reflowLicense(text: string): string {
    return text
        .replace(/\r\n?/g, '\n')
        .split(/\n[ \t]*\n/)
        .map((paragraph) => {
            const lines: string[] = [];
            let caps = false;
            for (const raw of paragraph.split('\n')) {
                const line = raw.trim();
                if (!line) continue;
                const heading = isHeading(line);
                if (lines.length && !LIST_ITEM.test(line) && heading === caps) lines[lines.length - 1] += ` ${line}`;
                else lines.push(line);
                caps = heading;
            }
            return lines.join('\n');
        })
        .filter(Boolean)
        .join('\n\n');
}
