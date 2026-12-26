// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useCallback, useContext, useEffect, useId, useMemo, useRef, useSyncExternalStore, type ComponentRef, type ReactNode } from 'react';
import { AccessibilityInfo, BackHandler, findNodeHandle, Platform, Pressable as RNPressable, ScrollView, Text as RNText, StyleSheet, useWindowDimensions, View } from 'react-native';
import { KeyboardAvoidingView, useKeyboardState } from 'react-native-keyboard-controller';
import { GestureDetector, usePanGesture } from 'react-native-gesture-handler';
import Animated, { Easing, runOnJS, useAnimatedStyle, useReducedMotion, useSharedValue, withTiming } from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useT } from '@/i18n/useT';
import { IconButton } from '../controls/IconButton';
import { X } from '../icons';
import { Row } from '../layout/layout';
import { useTheme } from '../theme/ThemeProvider';
import { Text } from '../text/Text';
import { motion } from '../tokens/generated';
import { sheetMaxWidth } from '../tokens/space';
import { a11yVisibility } from '../theme/a11y';
import { sheetStore, type SheetEntry } from './sheetStore';

export const WIDE_BREAKPOINT = 600;
const DISMISS_DISTANCE = 100;
const DISMISS_VELOCITY = 900;

const SheetScopeContext = createContext<string | undefined>(undefined);
/** What a sheet's content can scroll into view: a measured child, its top edge brought to the top of the sheet's body. */
export interface SheetScrollHandle {
    scrollTo(target: ComponentRef<typeof View> | null): void;
}

export const SheetScrollContext = createContext<SheetScrollHandle | null>(null);

/** The scroll handle of the sheet this content is shown in; null outside a sheet. */
export function useSheetScroll(): SheetScrollHandle | null {
    return useContext(SheetScrollContext);
}

const ParentSheetContext = createContext<string | undefined>(undefined);

/** The sheet whose content renders here, if any. */
export function useParentSheet() {
    return useContext(ParentSheetContext);
}

/** The scope a `Sheet` rendered here belongs to; undefined under the app's own host. */
export function useSheetScope() {
    return useContext(SheetScopeContext);
}

/** Hosts the sheets of everything inside it, so they render under this subtree's providers (a subtree whose client differs from the app's). */
export function SheetScope({ children }: { children: ReactNode }) {
    const scope = useId();
    return (
        <SheetScopeContext.Provider value={scope}>
            <SheetHost scope={scope}>{children}</SheetHost>
        </SheetScopeContext.Provider>
    );
}

/** Wraps the app: hides it from screen readers while a sheet is open and draws the sheet over it. */
export function SheetHost({ children, scope }: { children: ReactNode; scope?: string }) {
    const state = useSyncExternalStore(sheetStore.subscribe, sheetStore.getState);
    const shown = state.active ? state.entries[state.active] : undefined;
    const active = shown && shown.scope === scope ? shown : undefined;
    const layers = active ? [active, ...state.stacked.flatMap((id) => state.entries[id] ?? [])] : [];
    // A host that goes away mid-sheet can't finish the exit, and the store would hold every later sheet behind it.
    useEffect(
        () => () => {
            const { active: id, entries } = sheetStore.getState();
            if (id && entries[id]?.scope === scope) sheetStore.finished(id);
        },
        [scope],
    );
    return (
        <View style={{ flex: 1 }}>
            <View
                style={{ flex: 1 }}
                {...a11yVisibility({ accessibilityElementsHidden: !!active, importantForAccessibility: active ? 'no-hide-descendants' : 'auto' })}
            >
                {children}
            </View>
            {layers.map((entry, i) => (
                <ActiveSheet key={entry.id} entry={entry} covered={i < layers.length - 1} />
            ))}
        </View>
    );
}

/**
 * Android back over a sheet: closes it and stops there, so the screen beneath doesn't also pop. A sheet that must be
 * answered keeps back; one already closing lets it through, so a second press is the next step back.
 */
export function backFromSheet(entry: Pick<SheetEntry, 'open' | 'dismissible' | 'onClose'>): boolean {
    if (!entry.open) return false;
    if (entry.dismissible) entry.onClose();
    return true;
}

function ActiveSheet({ entry, covered }: { entry: SheetEntry; covered: boolean }) {
    const t = useT();
    const { colors, radius, space, shadows } = useTheme();
    const { width, height } = useWindowDimensions();
    const insets = useSafeAreaInsets();
    const scrollRef = useRef<ComponentRef<typeof ScrollView>>(null);
    const keyboardHeight = useKeyboardState((k) => (k.isVisible ? k.height : 0));
    // The keyboard pads the panel upward; cap it so its header stays below the status bar and the body scrolls.
    const maxHeight = Math.min(height * 0.9, height - keyboardHeight - insets.top - space.sm);
    const reduced = useReducedMotion();
    const content = useRef<ComponentRef<typeof View>>(null);
    const scrollHandle = useMemo<SheetScrollHandle>(
        () => ({
            scrollTo(target) {
                const inner = content.current;
                if (!target || !inner) return;
                target.measureLayout(
                    inner,
                    (_x, y) => scrollRef.current?.scrollTo({ y: Math.max(0, y), animated: !reduced }),
                    () => undefined,
                );
            },
        }),
        [reduced],
    );
    const wide = width >= WIDE_BREAKPOINT;
    const progress = useSharedValue(0);
    const drag = useSharedValue(0);
    const latest = useRef(entry);
    const isCovered = useRef(covered);
    useEffect(() => {
        latest.current = entry;
        isCovered.current = covered;
    });
    const titleRef = useRef<ComponentRef<typeof RNText>>(null);
    // The screen reader moves to the title (else the body) once the open animation has ended and it is laid out, whichever is last.
    const focus = useRef({ arrived: false, placed: false, done: false });
    const focusFirst = useCallback(() => {
        // The web has no screen-reader focus to move here, and react-native-web's findNodeHandle throws.
        if (Platform.OS === 'web') return;
        const f = focus.current;
        if (f.done || !f.arrived || !f.placed || isCovered.current || !latest.current.open) return;
        const node = findNodeHandle((latest.current.title ? titleRef : content).current);
        if (node == null) return;
        f.done = true;
        AccessibilityInfo.setAccessibilityFocus(node);
    }, []);
    const onPlaced = useCallback(() => {
        focus.current.placed = true;
        focusFirst();
    }, [focusFirst]);
    const onArrived = useCallback(() => {
        focus.current.arrived = true;
        focusFirst();
    }, [focusFirst]);

    const dismiss = () => {
        if (latest.current.dismissible && latest.current.open) latest.current.onClose();
    };

    // A sheet opened over this one registers later, so Android asks it first.
    useEffect(() => {
        const sub = BackHandler.addEventListener('hardwareBackPress', () => backFromSheet(latest.current));
        return () => sub.remove();
    }, []);

    useEffect(() => {
        const ms = reduced ? 0 : entry.open ? motion.duration.standard : motion.duration.Fast;
        const config = { duration: ms, easing: Easing.bezier(...motion.easing.standard) };
        const opening = entry.open;
        focus.current.arrived = false;
        if (!opening) focus.current.done = false;
        progress.value = withTiming(opening ? 1 : 0, config, (finished) => {
            if (finished && opening) runOnJS(onArrived)();
        });
        if (entry.open) return;
        const timer = setTimeout(() => sheetStore.finished(entry.id), ms);
        return () => clearTimeout(timer);
    }, [entry.open, entry.id, reduced, progress, onArrived]);

    const pan = usePanGesture({
        runOnJS: true,
        enabled: entry.dismissible && !wide,
        activeOffsetY: 8,
        onUpdate: (e) => {
            drag.value = Math.max(0, e.translationY);
        },
        onDeactivate: (e) => {
            if (drag.value > DISMISS_DISTANCE || e.velocityY > DISMISS_VELOCITY) dismiss();
            // The sheet slides back unless the parent closed it.
            setTimeout(() => {
                if (latest.current.open) drag.value = withTiming(0, { duration: reduced ? 0 : motion.duration.Fast });
            }, 50);
        },
    });

    const scrimStyle = useAnimatedStyle(() => ({ opacity: progress.value }));
    const panelStyle = useAnimatedStyle(() =>
        wide
            ? { opacity: progress.value, transform: [{ scale: 0.96 + 0.04 * progress.value }] }
            : { transform: [{ translateY: (1 - progress.value) * height + drag.value }] },
    );

    const header = (
        <View>
            {wide ? null : (
                <View style={{ alignItems: 'center', paddingTop: space.sm, paddingBottom: space.xs }}>
                    <View testID="sheet-handle" style={{ width: 40, height: 4, borderRadius: radius.full, backgroundColor: colors.border }} />
                </View>
            )}
            {entry.title || (wide && entry.dismissible) ? (
                <Row gap="sm" justify="between">
                    <View onLayout={entry.title ? onPlaced : undefined} style={{ flex: 1, minWidth: 0, paddingHorizontal: space.lg, paddingVertical: space.sm }}>
                        {entry.title ? (
                            <Text ref={titleRef} role="title" weight="semibold" accessibilityRole="header" maxScale={entry.maxScale}>
                                {entry.title}
                            </Text>
                        ) : null}
                    </View>
                    {wide && entry.dismissible ? <IconButton icon={X} label={t('sp.closeShort')} variant="ghost" onPress={dismiss} /> : null}
                </Row>
            ) : null}
        </View>
    );

    return (
        <ParentSheetContext.Provider value={entry.id}>
        <SheetScrollContext.Provider value={scrollHandle}>
        <View
            style={StyleSheet.absoluteFill}
            accessibilityViewIsModal={!covered}
            onAccessibilityEscape={dismiss}
            testID="sheet-host-overlay"
            {...a11yVisibility({ accessibilityElementsHidden: covered, importantForAccessibility: covered ? 'no-hide-descendants' : 'auto' })}
        >
            <Animated.View style={[StyleSheet.absoluteFill, { backgroundColor: colors.bgModalOverlay }, scrimStyle]}>
                <RNPressable
                    style={StyleSheet.absoluteFill}
                    onPress={dismiss}
                    accessible={entry.dismissible}
                    accessibilityRole="button"
                    accessibilityLabel={t('sp.closeShort')}
                    testID="sheet-scrim"
                />
            </Animated.View>
            <KeyboardAvoidingView
                behavior="padding"
                pointerEvents="box-none"
                style={{ flex: 1, justifyContent: wide ? 'center' : 'flex-end', alignItems: wide ? 'center' : 'stretch' }}
            >
                <Animated.View
                    style={[
                        {
                            backgroundColor: colors.bgPrimary,
                            maxHeight,
                            width: '100%',
                            maxWidth: sheetMaxWidth,
                            alignSelf: 'center',
                            ...(wide
                                ? { width: sheetMaxWidth, maxWidth: '100%', borderRadius: radius.xl }
                                : { borderTopStartRadius: radius.xl, borderTopEndRadius: radius.xl, paddingBottom: keyboardHeight > 0 ? 0 : insets.bottom }),
                            boxShadow: shadows.lg,
                        },
                        panelStyle,
                    ]}
                >
                    {wide ? header : <GestureDetector gesture={pan}>{header}</GestureDetector>}
                    <ScrollView
                        ref={scrollRef}
                        testID={entry.scrollTestID}
                        onContentSizeChange={() => {
                            if (entry.scrollToEnd) scrollRef.current?.scrollToEnd({ animated: true });
                        }}
                        keyboardShouldPersistTaps="handled"
                        style={{ flexGrow: 0 }}
                        contentContainerStyle={{ paddingHorizontal: space.lg, paddingBottom: space.lg }}
                    >
                        <View ref={content} collapsable={false} onLayout={entry.title ? undefined : onPlaced}>
                            {entry.children}
                        </View>
                    </ScrollView>
                    {entry.footer ? (
                        <View style={{ borderTopWidth: StyleSheet.hairlineWidth, borderColor: colors.border, paddingTop: space.md, paddingHorizontal: space.gutter, paddingBottom: space.lg }}>
                            {entry.footer}
                        </View>
                    ) : null}
                </Animated.View>
            </KeyboardAvoidingView>
        </View>
        </SheetScrollContext.Provider>
        </ParentSheetContext.Provider>
    );
}
