// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactElement } from 'react';
import ReactMarkdown, { type Options } from 'react-markdown';
import { remarkShowHidden, untangle } from '../../utils/tangledMarkdown';

/** *options*' text as Markdown. Text the parser can't get through in good time is shown as it was written. */
export function drawMarkdown(options: Options): ReactElement {
    try {
        const written = options.children ?? '';
        const text = untangle(written);
        if (text === written) return ReactMarkdown(options) as ReactElement;
        return ReactMarkdown({ ...options, children: text, remarkPlugins: [...(options.remarkPlugins ?? []), remarkShowHidden] }) as ReactElement;
    } catch (error) {
        if (!(error instanceof RangeError)) throw error;
        // Nested deeper than the parser's stack.
        return <pre className="md-as-written" dir="auto">{options.children}</pre>;
    }
}
