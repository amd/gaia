// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react-native';
import { Platform } from 'react-native';

import { useLocaleStore } from '@/state/locale';
import { ThemeProvider } from '@/ui';

import { CalculatorCard, readNumber } from './CalculatorCard';

jest.mock('expo-clipboard', () => ({ setStringAsync: jest.fn(() => Promise.resolve(true)) }));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

describe('readNumber', () => {
    it.each([
        ['5,5', 'de', 5.5],
        ['1.250,5', 'de', 1250.5],
        ['1.250.000', 'pt-BR', 1_250_000],
        ['5.5', 'de', 5.5],
        ['3.125', 'de', 3.125],
        ['5,', 'de', 5],
        ['5.5', 'en-US', 5.5],
        ['5,5', 'en-US', NaN],
        ['1,2,3', 'de', NaN],
    ])('reads %s in %s as %d', (text, locale, value) => {
        expect(readNumber(text, locale)).toBe(value);
    });
});

describeNative('the calculator card', () => {
    afterEach(() => useLocaleStore.setState({ locale: null }));

    it('takes a decimal comma where the language writes one, and shows the value that way for editing', async () => {
        useLocaleStore.setState({ locale: 'de' });
        const data = { kind: 'calculator', calculator: 'tip', title: 'Tip', currency: 'EUR', inputs: { bill: 100, tipPercent: 10, people: 1 } };
        await render(<CalculatorCard data={data} />, { wrapper: ThemeProvider });
        const tip = screen.getByTestId('calc-input-tipPercent');
        await fireEvent(tip, 'focus');
        await fireEvent.changeText(tip, '5,5');
        expect(screen.getAllByText(/105,50/).length).toBeGreaterThan(0);
        await fireEvent(tip, 'blur');
        expect(screen.getByTestId('calc-input-tipPercent').props.value).toBe('5,5');
        await fireEvent(screen.getByTestId('calc-input-tipPercent'), 'focus');
        expect(screen.getByTestId('calc-input-tipPercent').props.value).toBe('5,5');
    });
});
