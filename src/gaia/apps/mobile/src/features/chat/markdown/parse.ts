// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { PhrasingContent, Root, RootContent } from 'mdast';
import remarkGfm from 'remark-gfm';
import remarkParse from 'remark-parse';
import { unified } from 'unified';

import { cleanToolCallContent } from '@webui/utils/toolCallContent';
import remarkDunderNames from '@webui/utils/remarkDunderNames';
import remarkWindowsPaths from '@webui/utils/remarkWindowsPaths';
import { remarkSoftBreaks } from '@webui/utils/remarkSoftBreaks';

import { holdFormulas, putBackFormulas } from './texSource';

// The web UI's answer plugins that a phone needs, in the same order; `texSource` stands in for its maths.
const processor = unified().use(remarkParse).use(remarkGfm).use(remarkDunderNames).use(remarkWindowsPaths).use(remarkSoftBreaks);

/** The text of a node and what it holds. */
export function plainText(node: object): string {
    const { value, children = [] } = node as { value?: string; children?: object[] };
    return typeof value === 'string' ? value : children.map(plainText).join(' ');
}

/** How a footnote is named at its mark and beside its text, which the phone shows where it was written. */
export function footnoteLabel(node: { label?: string | null; identifier: string }): string {
    return `[${node.label ?? node.identifier}]`;
}

/** Where each reference link or image points, by its identifier; the first definition wins, as in CommonMark. */
export function linkTargets(tree: Root): ReadonlyMap<string, string> {
    const targets = new Map<string, string>();
    const walk = (node: Root | RootContent) => {
        if (node.type === 'definition' && !targets.has(node.identifier)) targets.set(node.identifier, node.url);
        if ('children' in node) node.children.forEach(walk);
    };
    walk(tree);
    return targets;
}

/** The answer's Markdown tree, after the tool-call JSON and think tags are cleaned out. */
export function parseAnswer(text: string, streaming: boolean): Root {
    const { text: source, formulas } = holdFormulas(cleanToolCallContent(text, streaming));
    const tree = processor.runSync(processor.parse(source), { value: source }) as Root;
    putBackFormulas(tree, formulas);
    return tree;
}

function formattingInline(nodes: PhrasingContent[]): PhrasingContent[] {
    return nodes.flatMap((node): PhrasingContent[] => {
        switch (node.type) {
            case 'link':
            case 'linkReference':
            case 'delete':
                return formattingInline(node.children);
            case 'image':
            case 'imageReference':
                return [];
            case 'footnoteReference':
                return [{ type: 'text', value: footnoteLabel(node) }];
            case 'html':
                return [{ type: 'text', value: node.value }];
            case 'strong':
            case 'emphasis':
                return [{ ...node, children: formattingInline(node.children) }];
            case 'text':
            case 'inlineCode':
            case 'break':
                return [node];
            default:
                // Only allowed types pass as they are, so a new mdast type can't slip a link through.
                return [{ type: 'text', value: plainText(node) }];
        }
    });
}

function formattingBlocks(nodes: RootContent[]): RootContent[] {
    return nodes.flatMap((node): RootContent[] => {
        switch (node.type) {
            case 'paragraph':
                return [{ ...node, children: formattingInline(node.children) }];
            case 'heading':
                return [{ type: 'paragraph', children: formattingInline(node.children) }];
            case 'html':
                return [{ type: 'paragraph', children: [{ type: 'text', value: node.value }] }];
            case 'blockquote':
                return formattingBlocks(node.children);
            case 'table':
                return node.children.map((row) => ({
                    type: 'paragraph' as const,
                    children: formattingInline(row.children.flatMap((cell, i) => [...(i > 0 ? [{ type: 'text' as const, value: ' | ' }] : []), ...cell.children])),
                }));
            case 'list':
                return [
                    {
                        ...node,
                        children: node.children.map((item) => ({ ...item, checked: null, children: formattingBlocks(item.children) as typeof item.children })),
                    },
                ];
            case 'code':
                return [node];
            case 'footnoteDefinition': {
                const label = { type: 'paragraph' as const, children: [{ type: 'text' as const, value: footnoteLabel(node) }] };
                return [label, ...formattingBlocks(node.children)];
            }
            case 'thematicBreak':
            case 'definition':
                return [];
            default:
                return [{ type: 'paragraph', children: [{ type: 'text', value: plainText(node) }] }];
        }
    });
}

/** The formatting-only tree: paragraphs, emphasis, strong, inline code, lists and code blocks. Links, images and headings are unwrapped here, and HTML becomes literal text. */
export function parseFormatting(text: string): Root {
    const tree = parseAnswer(text, false);
    return { ...tree, children: formattingBlocks(tree.children) };
}
