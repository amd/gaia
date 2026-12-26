// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createElement, useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { EXIT_MARGIN } from './spec';
import type { PresenceKind } from './spec';
import { useMotion } from './useMotion';
import './motion.css';

export interface PresenceProps {
    show: boolean;
    /** `fade` by default; `slideUp` and `slideDown` also move 8 px; `height` grows and collapses the line so what is below slides. */
    kind?: PresenceKind;
    /** The wrapper's tag, for children of a list (`li`); `div` by default. */
    as?: 'div' | 'li' | 'span';
    className?: string;
    style?: CSSProperties;
    /** Animate in when first mounted shown; false for something that was already there. */
    appear?: boolean;
    /** Called once the exit has finished and the children are gone. */
    onExited?: () => void;
    children?: ReactNode;
}

/**
 * Shows its children with an enter animation and keeps them mounted through an
 * exit one before removing them, never instantly. Reduced motion makes both a
 * short opacity-only fade. The children shown during the exit are the last ones
 * given while `show` was true, so they may be null once `show` turns false.
 */
export function Presence({ show, kind = 'fade', as = 'div', className, style, appear = true, onExited, children }: PresenceProps) {
    const { reduced, exit } = useMotion();
    const [mounted, setMounted] = useState(show);
    const [prevShow, setPrevShow] = useState(show);
    const [entering, setEntering] = useState(show && appear);
    const last = useRef(children);
    if (show) last.current = children;
    if (prevShow !== show) {
        setPrevShow(show);
        if (show) {
            setMounted(true);
            setEntering(true);
        }
    }
    const exited = useRef(onExited);
    exited.current = onExited;
    const done = useRef(() => {});
    done.current = () => {
        setMounted(false);
        setEntering(false);
        exited.current?.();
    };

    const exitMs = exit(kind).duration;
    const node = useRef<HTMLElement | null>(null);
    useEffect(() => {
        if (show || !mounted) return;
        const timer = setTimeout(() => done.current(), exitMs + EXIT_MARGIN);
        // A native listener: React maps animationend to a vendor-prefixed name where AnimationEvent is missing.
        const el = node.current;
        const onEnd = (e: Event) => {
            const name = (e as AnimationEvent).animationName;
            if (e.target === el && (!name || /Out$/.test(name))) done.current();
        };
        el?.addEventListener('animationend', onEnd);
        return () => {
            clearTimeout(timer);
            el?.removeEventListener('animationend', onEnd);
        };
    }, [show, mounted, exitMs]);

    if (!mounted) return null;
    const classes = [
        'presence',
        `presence--${kind}`,
        show ? (entering ? 'is-entering' : '') : 'is-exiting',
        reduced ? 'presence--reduced' : '',
        className ?? '',
    ].filter(Boolean).join(' ');
    const body = show ? children : last.current;
    return createElement(
        as,
        {
            className: classes,
            style,
            ref: node,
            'aria-hidden': show ? undefined : true,
        },
        kind === 'height' ? createElement('div', { className: 'presence-inner' }, body) : body,
    );
}
