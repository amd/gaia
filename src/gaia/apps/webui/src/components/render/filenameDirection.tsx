// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { cloneElement, Fragment, isValidElement, type ReactNode } from 'react';
import { isUploadUrl } from '../../utils/markdown';
import { fileExtension, getUnsupportedCategory, isExtensionSupported } from '../../utils/uploadErrors.core';

const RTL_SCRIPT = /[\p{Script=Arabic}\p{Script=Hebrew}]/u;
// Only quoted names can include spaces. Do not match pieces of paths or email addresses.
const FILENAME = /(?<![\p{L}\p{M}\p{N}_.@\\/-])(?:(?<=["“«])[^"“”«»\\/\r\n]+\.[a-z0-9]+(?=["”»])|[\p{L}\p{M}\p{N}_.-]+\.[a-z0-9]+)(?![\p{L}\p{M}\p{N}_@\\/-]|\.[\p{L}\p{N}])/giu;
const FILE_SIZE = /(?<![\p{L}\p{N}])\p{Nd}+(?:[.,٫]\p{Nd}+)?\s*(?:[kmgt]i?)?b\b/giu;

type InlineProps = { href?: string; children?: ReactNode; node?: { tagName?: string } };

/**
 * Let the caption set dir="auto" across inline formatting. A filename alone
 * sets the line direction so an Arabic list keeps its bullets on the right.
 */
export function isolateFilenames(children: ReactNode): ReactNode {
    let hasName = false;
    let hasWords = false;
    let inlineOnly = true;

    function prose(text: string): string {
        if (!hasWords && /\p{L}/u.test(text.replace(FILE_SIZE, ''))) hasWords = true;
        return text;
    }

    function visit(child: ReactNode): ReactNode {
        if (typeof child === 'string') {
            if (!child.includes('.') || !RTL_SCRIPT.test(child)) return prose(child);
            // Only cut at a known name. A decimal size or a server address needs to stay whole.
            const parts: ReactNode[] = [];
            let start = 0;
            for (const match of child.matchAll(FILENAME)) {
                const name = match[0];
                if (!RTL_SCRIPT.test(name)) continue;
                const ext = fileExtension(name);
                if (!isExtensionSupported(ext) && !getUnsupportedCategory(ext)) continue;
                hasName = true;
                if (start < match.index) parts.push(prose(child.slice(start, match.index)));
                parts.push(<bdi key={match.index} dir="ltr">{name}</bdi>);
                start = match.index + name.length;
            }
            if (!start) return prose(child);
            if (start < child.length) parts.push(prose(child.slice(start)));
            return parts;
        }
        if (Array.isArray(child)) {
            const next = child.map(visit);
            return next.some((part, i) => part !== child[i]) ? next : child;
        }
        if (isValidElement<InlineProps>(child)) {
            // react-markdown supplies the original tag on a custom link renderer.
            const tag = typeof child.type === 'string' ? child.type : child.props.node?.tagName;
            if (child.type === Fragment || tag === 'strong' || tag === 'em' || tag === 'del' || tag === 'a') {
                const next = visit(child.props.children);
                if (next === child.props.children) return child;
                // AttachmentLink needs the original label for truncation and its preview title.
                if (tag === 'a' && isUploadUrl(child.props.href)) return <bdi key={child.key} dir="ltr">{child}</bdi>;
                return cloneElement(child, {}, next);
            }
            inlineOnly = false;
        }
        return child;
    }

    const isolated = visit(children);
    if (!hasName) return children;
    if (hasWords) return isolated;
    // A filename with a size needs its extension beside the name, even in an RTL list.
    return inlineOnly ? <span className="md-filename-line">{children}</span> : children;
}
