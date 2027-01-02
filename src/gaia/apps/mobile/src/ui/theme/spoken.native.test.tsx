// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react-native';
import { Platform } from 'react-native';

import { Pressable, Text, ThemeProvider } from '@/ui';

import { spoken } from './a11y';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

describeNative('screen-reader labels', () => {
    it('drop bidi isolates', () => {
        expect(spoken('⁦/Users/Shared/demo⁩ and ⁨Ana⁩')).toBe('/Users/Shared/demo and Ana');
        expect(spoken(undefined)).toBeUndefined();
    });

    it('reach a Pressable and a Text without isolates, while visible text keeps them', async () => {
        await render(
            <ThemeProvider>
                <Pressable accessibilityLabel={'Open ⁦/Users/Shared/demo⁩'} accessibilityHint={'⁦Rename⁩'}>
                    <Text accessibilityLabel={'Size ⁦64K⁩'}>{'⁦64K⁩'}</Text>
                </Pressable>
            </ThemeProvider>,
        );
        expect(screen.getByRole('button', { name: 'Open /Users/Shared/demo' }).props.accessibilityHint).toBe('Rename');
        expect(screen.getByLabelText('Size 64K')).toBeTruthy();
        expect(screen.getByText('⁦64K⁩')).toBeTruthy();
    });
});
