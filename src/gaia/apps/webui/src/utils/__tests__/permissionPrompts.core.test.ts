// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { translateBare } from '../../i18n/registry';
import { alwaysCommandScopeRef } from '../permissionPrompts.core';

function display(scope: string, locale: string) {
    const message = alwaysCommandScopeRef(scope);
    if (!message) throw new Error('Missing scope label');
    return translateBare(locale, message.ref, message.params).replace(/[\u2066-\u2069]/g, '');
}

describe('local preview command labels', () => {
    it.each([
        ['de', 'auf', 'alle Anfragen'],
        ['es-419', 'en', 'cualquier solicitud'],
        ['pt-BR', 'em', 'qualquer solicitação'],
        ['ar', 'على', 'أي طلب'],
    ])('explains the address and request type in %s', (locale, on, any) => {
        const scope = 'bash_execute:chat:python -m http.server on 127.0.0.1, curl localhost:8123 (any request)';
        const shown = display(scope, locale);
        expect(shown).toContain('python -m http.server ' + on + ' 127.0.0.1');
        expect(shown).toContain('curl localhost:8123 (' + any + ')');
        expect(display('wait_for_condition:chat:curl localhost:8123', locale)).not.toContain(any);
    });

    it('leaves literal commands and other programs unchanged', () => {
        const text = 'echo curl localhost:8123 (any request)';
        expect(display('bash_execute:exact:' + text, 'de')).toContain(text);
        expect(display('bash_execute:chat:ls, curl localhost:8123 (any request), mkdir', 'de'))
            .toContain('ls, curl localhost:8123 (alle Anfragen), mkdir');
    });
});
