// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useId, useRef, useState, type KeyboardEvent } from 'react';
import { Check, Plus, type LucideIcon } from 'lucide-react';
import { Popover } from './Popover';
import { useT } from '../i18n/useT';

/** One row of the message box's plus menu. */
export interface AddItem {
    key: string;
    Icon: LucideIcon;
    label: string;
    note?: string;
    title?: string;
    /** For a switch: whether it is on. Absent for an action. */
    pressed?: boolean;
    disabled?: boolean;
    /** Opens something that takes the focus, so the message box must not. */
    leaves?: boolean;
    onPick: () => void;
}

/** What can go with a message, behind one plus; whatever is on shows as a chip beside it. */
export function AddMenu({ groups, disabled, disabledReason, onPicked }: {
    groups: AddItem[][];
    disabled?: boolean;
    disabledReason?: string | null;
    /** After a choice that leaves the focus free. */
    onPicked: () => void;
}) {
    const t = useT();
    const noteId = useId();
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const close = useCallback(() => setOpen(false), []);

    const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
        if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
        const items = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')];
        if (!items.length) return;
        e.preventDefault();
        const at = items.indexOf(document.activeElement as HTMLButtonElement);
        const to = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1 : at + (e.key === 'ArrowDown' ? 1 : -1);
        items[(to + items.length) % items.length].focus();
    };

    return (
        <div className="composer-chip-wrap">
            <button
                ref={anchor}
                type="button"
                className={`composer-icon-btn composer-add${open ? ' is-open' : ''}`}
                onClick={() => setOpen((v) => !v)}
                disabled={disabled}
                aria-haspopup="dialog"
                aria-expanded={open}
                aria-label={t('composer.add')}
                title={(disabled && disabledReason) || t('composer.add')}
            >
                <Plus size={18} aria-hidden="true" />
            </button>
            <Popover open={open} onClose={close} anchor={anchor} label={t('composer.add')} className="add-menu">
                <div onKeyDown={onKeyDown}>
                    {groups.filter((g) => g.length > 0).map((items, g) => (
                        <div key={items[0].key} className="add-menu-group">
                            {g > 0 && <div className="popover-divider" />}
                            {items.map(({ key, Icon, label, note, title, pressed, disabled: off, leaves, onPick }) => (
                                <button
                                    key={key}
                                    type="button"
                                    className="popover-item"
                                    data-add={key}
                                    disabled={off}
                                    aria-pressed={pressed}
                                    aria-label={label}
                                    aria-describedby={note ? `${noteId}-${key}` : undefined}
                                    title={title}
                                    onClick={() => {
                                        setOpen(false);
                                        onPick();
                                        if (!leaves) onPicked();
                                    }}
                                >
                                    <span className="add-menu-icon" aria-hidden="true"><Icon size={15} /></span>
                                    <span className="popover-item-body">
                                        <span className="popover-item-title">{label}</span>
                                        {note && <span className="popover-item-note" id={`${noteId}-${key}`}>{note}</span>}
                                    </span>
                                    {pressed && <Check size={14} className="add-menu-on" aria-hidden="true" />}
                                </button>
                            ))}
                        </div>
                    ))}
                </div>
            </Popover>
        </div>
    );
}
