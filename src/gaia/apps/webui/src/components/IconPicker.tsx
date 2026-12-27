// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { Circle } from 'lucide-react';
import { RadioGroup } from './RadioGroup';
import { useMenuPlacement } from './SessionRowMenu';
import { useEscapeLayer } from '../hooks/useEscapeToClose';
import { useT } from '../i18n/useT';
import { CHAT_HUES, CHAT_ICONS, CHAT_ICON_NAMES, chatHue, chatIconName, type ChatHue, type ChatIconName } from '../utils/chatIcons';
import type { Session } from '../types';

/** Picks a chat's icon and colour. Arrow keys move, Enter or Space picks, Escape closes. */
export function IconPicker({ session, anchor, onPick, onClose }: {
    session: Session;
    /** The control it opened from: placed under it, and focused again on Escape. */
    anchor: HTMLElement;
    onPick: (icon: ChatIconName | 'auto', hue?: ChatHue) => void;
    onClose: () => void;
}) {
    const t = useT();
    const ref = useRef<HTMLDivElement>(null);
    const box = anchor.getBoundingClientRect();
    const rtl = getComputedStyle(anchor).direction === 'rtl';
    const pos = useMenuPlacement(ref, rtl ? box.right : box.left, box.bottom);
    const icon = chatIconName(session.icon);
    const hue = chatHue(session.icon_hue, icon);

    useEscapeLayer(true);
    useEffect(() => {
        ref.current?.querySelector<HTMLElement>('[role="radio"][tabindex="0"]')?.focus({ preventScroll: true });
    }, []);
    useEffect(() => {
        const onDown = (e: MouseEvent) => {
            if (!ref.current?.contains(e.target as Node)) onClose();
        };
        const onKey = (e: KeyboardEvent) => {
            if (e.key !== 'Escape') return;
            e.stopPropagation();
            e.preventDefault();
            onClose();
            anchor.focus();
        };
        document.addEventListener('mousedown', onDown);
        document.addEventListener('keydown', onKey, true);
        window.addEventListener('resize', onClose);
        return () => {
            document.removeEventListener('mousedown', onDown);
            document.removeEventListener('keydown', onKey, true);
            window.removeEventListener('resize', onClose);
        };
    }, [anchor, onClose]);

    return createPortal(
        <div ref={ref} className="popover icon-picker" style={pos} role="dialog" aria-label={t('chatIcon.title')}>
            <p className="icon-picker-title" id="icon-picker-icon">{t('chatIcon.icon')}</p>
            <RadioGroup className="icon-picker-grid" aria-labelledby="icon-picker-icon" manual>
                {CHAT_ICON_NAMES.map((name) => {
                    const Glyph = CHAT_ICONS[name].icon;
                    const on = name === icon;
                    return (
                        <button key={name} type="button" role="radio" aria-checked={on} aria-label={t(`chatIcon.name.${name}`)} title={t(`chatIcon.name.${name}`)} onClick={() => onPick(name)}>
                            <Glyph size={18} className="duo" data-hue={on ? hue : 'neutral'} aria-hidden="true" />
                        </button>
                    );
                })}
            </RadioGroup>
            <p className="icon-picker-title" id="icon-picker-color">{t('chatIcon.color')}</p>
            <RadioGroup className="icon-picker-colors" aria-labelledby="icon-picker-color" manual>
                {CHAT_HUES.map((h) => (
                    <button key={h} type="button" role="radio" aria-checked={h === hue} aria-label={t(`chatIcon.hue.${h}`)} title={t(`chatIcon.hue.${h}`)} onClick={() => onPick(icon, h)}>
                        <Circle size={18} className="duo" data-hue={h} aria-hidden="true" />
                    </button>
                ))}
            </RadioGroup>
            {session.icon_is_custom && (
                <button type="button" className="icon-picker-auto" onClick={() => { onPick('auto'); onClose(); anchor.focus(); }}>
                    {t('chatIcon.auto')}
                </button>
            )}
        </div>,
        document.body,
    );
}
