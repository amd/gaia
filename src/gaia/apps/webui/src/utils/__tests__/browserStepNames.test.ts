// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { runInNewContext } from 'node:vm';
import { afterEach, expect, it } from 'vitest';

// Exercise the script the native browser actually sends to the page. The sidecar
// uses namedByContent to keep field text out of the step while retaining the snapshot.
const source = readFileSync(resolve(__dirname, '../../../../../../../cpp/src/browser_pane.cpp'), 'utf8');
const script = source.split('constexpr const char* kSnapshotJs = R"JS(')[1].split(')JS";')[0];

function snapshot(html: string): { name: string; namedByContent?: boolean }[] {
    document.body.innerHTML = html;
    // jsdom has no layout or rendered text.
    for (const el of document.body.querySelectorAll('*')) {
        Object.defineProperties(el, {
            getBoundingClientRect: { value: () => ({ width: 80, height: 24 }) },
            innerText: { value: el.textContent },
            isContentEditable: { value: el.hasAttribute('contenteditable') },
        });
    }
    const read = runInNewContext(script, { window, document });
    return read({ attr: 'data-ref', gen: 1, maxElements: 20, maxNameChars: 120, maxTextChars: 500 }).elements;
}

afterEach(() => document.body.replaceChildren());

it.each([
    '<label>Comment <span role="textbox" contenteditable="true">private</span></label>',
    '<label>Note <div contenteditable="true">private' + 'x'.repeat(150) + '</div></label>',
    '<label>To <span contenteditable="true"><b>private</b>   note</span> (optional)</label>',
    '<input aria-label="Message: private (draft)" value="private">',
    '<textarea>private</textarea>',
    '<a href="https://example.test/" contenteditable="true">private</a>',
    '<a href="https://example.test/">private</a><a href="https://example.test/" contenteditable="true">private</a>',
])('withholds a name containing field text before clipping it: %s', (html) => {
    const [field] = snapshot(html);
    expect(field.name).toContain('private');
    expect(field.name.length).toBeLessThanOrEqual(120);
    expect(field.namedByContent).toBe(true);
});

it('keeps independent labels and the words on ordinary controls', () => {
    const fields = snapshot(`
        <label>Email address <input value="private"></label>
        <label>Notifications <input type="checkbox"></label>
        <div role="checkbox">Accept terms</div>
        <button role="combobox">Country</button>
        <button>Save</button>
    `);
    expect(fields.map(f => f.name)).toEqual(['Email address', 'Notifications', 'Accept terms', 'Country', 'Save']);
    expect(fields.some(f => f.namedByContent)).toBe(false);
});
