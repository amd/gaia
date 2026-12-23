// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Platform, useWindowDimensions } from 'react-native';

export interface A11yVisibility {
    accessible?: boolean;
    accessibilityElementsHidden?: boolean;
    importantForAccessibility?: 'auto' | 'yes' | 'no' | 'no-hide-descendants';
}

/** The screen-reader visibility props for native; on web they would reach the DOM as unknown attributes, so `aria-hidden` stands in and `accessible` is dropped (the SVG glyph would pass `accessible={true}` to the DOM). */
export function a11yVisibility(props: A11yVisibility): A11yVisibility & { 'aria-hidden'?: boolean } {
    if (Platform.OS !== 'web') return props;
    const hidden = props.accessibilityElementsHidden || props.importantForAccessibility === 'no-hide-descendants';
    return hidden ? { 'aria-hidden': true } : {};
}

/** From here the person has chosen a larger text size (Dynamic Type's Large and up), so single-line rows give way to wrapping. */
export const LARGE_TEXT_SCALE = 1.35;

/** Compact controls (chips, tabs, badges) stop growing here; their full label is in `accessibilityLabel`. */
export const COMPACT_MAX_FONT_SCALE = 1.3;

/** Titles and display text (screen and card titles, the greeting) stop growing here, as Apple's large titles do; body text scales fully. */
export const TITLE_MAX_FONT_SCALE = 2;

/** Typed text in the message box stops here, so a short draft can't cover the screen above the keyboard. */
export const INPUT_MAX_FONT_SCALE = 2;

export function useLargeText(): boolean {
    return useWindowDimensions().fontScale >= LARGE_TEXT_SCALE;
}

/** iOS's first accessibility size (AX1) reports about 1.65; Android's two largest steps (1.8, 2.0) also pass, its 1.3 and 1.5 do not. */
export const ACCESSIBILITY_TEXT_SCALE = 1.6;

export function useAccessibilityText(): boolean {
    return useWindowDimensions().fontScale >= ACCESSIBILITY_TEXT_SCALE;
}

/** A label as a screen reader should speak it: without the invisible bidi isolates that keep the visible text in order. */
export function spoken(label: string): string;
export function spoken(label: string | undefined): string | undefined;
export function spoken(label: string | undefined): string | undefined {
    return label?.replace(/[\u2066-\u2069]/g, '');
}
