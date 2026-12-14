// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A start hint's command reads left to right inside any sentence, so an Arabic colon stays on its own side. */

import { describe, expect, it } from 'vitest';
import { translator } from '../../i18n/useT';
import { startHintText } from '../startHint.core';

const COMMAND = 'systemctl --user start lemond';
const LTR = (text: string) => `⁦${text}⁩`;

describe('startHintText', () => {
    it('keeps a run command left to right in Arabic', () => {
        const text = startHintText(translator('ar'), { start_instruction: `Run: ${COMMAND}`, start_hint_key: 'run_command', start_hint_params: { command: COMMAND } });
        expect(text).toContain(LTR(COMMAND));
    });

    it('keeps both Windows commands left to right', () => {
        const text = startHintText(translator('ar'), {
            start_instruction: 'x',
            start_hint_key: 'windows_shells',
            start_hint_params: { command: 'lemonade-server.exe', powershell_command: '& lemonade-server.exe' },
        });
        expect(text).toContain(LTR('lemonade-server.exe'));
        expect(text).toContain(LTR('& lemonade-server.exe'));
    });
});
