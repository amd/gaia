// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { Copy, FolderInput, Hash, Pencil, Pin, PinOff, Square, Trash2 } from 'lucide-react';
import { useEscapeLayer } from '../hooks/useEscapeToClose';
import { pluralKey, ref } from '../i18n/registry';
import { useT } from '../i18n/useT';
import type { Session } from '../types';

const EDGE_GAP = 8;

interface SessionRowMenuItemsProps {
    session: Session;
    unsent: number;
    confirm: boolean;
    variant: 'popover' | 'context';
    onRename: () => void;
    onPin: () => void;
    onCopyId: () => void;
    onCopyTitle: () => void;
    onDelete: () => void;
    onConfirmDelete: () => void;
    /** Set while a started session's turn can be stopped. */
    onStop?: () => void;
    /** Set on a session that can be filed under a group. */
    onMoveToGroup?: () => void;
    /** False for a started session, which stays under the one that started it. */
    pinnable?: boolean;
}

export function SessionRowMenuItems({
    session,
    unsent,
    confirm,
    variant,
    onRename,
    onPin,
    onCopyId,
    onCopyTitle,
    onDelete,
    onConfirmDelete,
    onStop,
    onMoveToGroup,
    pinnable = true,
}: SessionRowMenuItemsProps) {
    const t = useT();
    const iconSize = variant === 'popover' ? 15 : 14;
    const itemRole = variant === 'context' ? 'menuitem' : undefined;
    const confirmKey = variant === 'popover' ? 'row.tapAgain' : 'row.clickAgainConfirm';

    return (
        <div className={variant === 'popover' ? 'sb-row-menu' : 'sb-row-menu is-context'}>
            <button type="button" role={itemRole} className="popover-item" onClick={onRename}>
                <Pencil size={iconSize} aria-hidden="true" />
                <span>{t('row.rename')}</span>
            </button>
            {onStop && (
                <button type="button" role={itemRole} className="popover-item" onClick={onStop}>
                    <Square size={iconSize} aria-hidden="true" />
                    <span>{t('row.stop')}</span>
                </button>
            )}
            {onMoveToGroup && (
                <button type="button" role={itemRole} className="popover-item" onClick={onMoveToGroup}>
                    <FolderInput size={iconSize} aria-hidden="true" />
                    <span>{t('group.moveTo')}</span>
                </button>
            )}
            {pinnable && (
                <button type="button" role={itemRole} className="popover-item" onClick={onPin}>
                    {session.pinned ? <PinOff size={iconSize} aria-hidden="true" /> : <Pin size={iconSize} aria-hidden="true" />}
                    <span>{session.pinned ? t('row.unpin') : t('row.pin')}</span>
                </button>
            )}
            <div className="popover-divider" role="separator" />
            <button
                type="button"
                role={itemRole}
                className="popover-item sb-row-menu-copy-id"
                onClick={onCopyId}
                title={session.id}
            >
                <Hash size={iconSize} className="sb-row-menu-copy-icon" aria-hidden="true" />
                <span className="sb-row-menu-copy-body">
                    <span>{t('row.copySessionId')}</span>
                    <code className="sb-row-menu-id" dir="ltr" aria-hidden="true">{session.id}</code>
                </span>
            </button>
            <button type="button" role={itemRole} className="popover-item" onClick={onCopyTitle}>
                <Copy size={iconSize} aria-hidden="true" />
                <span>{t('row.copyTitle')}</span>
            </button>
            <div className="popover-divider" role="separator" />
            <button
                type="button"
                role={itemRole}
                className="popover-item sb-row-menu-delete"
                onClick={() => (confirm ? onDelete() : onConfirmDelete())}
            >
                <Trash2 size={iconSize} aria-hidden="true" />
                <span>
                    {confirm
                        ? t(confirmKey, {
                            label: unsent > 0
                                ? ref(pluralKey('row.deleteUnsent', unsent), { n: unsent })
                                : ref('row.deleteConfirm'),
                        })
                        : t('row.delete')}
                </span>
            </button>
            {confirm && <p className="sb-row-menu-note">{t('row.deleteMemoryNote')}</p>}
        </div>
    );
}

interface SessionContextMenuProps {
    session: Session;
    unsent: number;
    x: number;
    y: number;
    returnFocusTo: HTMLElement | null;
    onClose: () => void;
    onRename: () => void;
    onPin: () => void;
    onCopyId: () => void;
    onCopyTitle: () => void;
    onDelete: () => void;
    onStop?: () => void;
    pinnable?: boolean;
}

export function SessionContextMenu({
    session,
    unsent,
    x,
    y,
    returnFocusTo,
    onClose,
    onRename,
    onPin,
    onCopyId,
    onCopyTitle,
    onDelete,
    onStop,
    pinnable,
}: SessionContextMenuProps) {
    const t = useT();
    const menuRef = useRef<HTMLDivElement>(null);
    const [confirm, setConfirm] = useState(false);
    const [pos, setPos] = useState<{ left: number; top: number }>({ left: x, top: y });

    // Opening on a different chat or pointer location starts with a fresh delete step.
    useEffect(() => {
        setConfirm(false);
    }, [session.id, x, y]);

    useLayoutEffect(() => {
        const el = menuRef.current;
        if (!el) return;
        const vw = window.innerWidth;
        const vh = window.innerHeight;
        const width = el.offsetWidth;
        const height = el.offsetHeight;
        const rtl = getComputedStyle(el).direction === 'rtl';

        const rawLeft = rtl
            ? (x - width >= EDGE_GAP ? x - width : x)
            : (x + width <= vw - EDGE_GAP ? x : x - width);
        const rawTop = y + height <= vh - EDGE_GAP ? y : y - height;

        const maxLeft = Math.max(EDGE_GAP, vw - width - EDGE_GAP);
        const maxTop = Math.max(EDGE_GAP, vh - height - EDGE_GAP);
        setPos({
            left: Math.min(Math.max(rawLeft, EDGE_GAP), maxLeft),
            top: Math.min(Math.max(rawTop, EDGE_GAP), maxTop),
        });
    }, [x, y, session.id, confirm]);

    useEscapeLayer(true);

    useEffect(() => {
        const first = menuRef.current?.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)');
        first?.focus({ preventScroll: true });
    }, [session.id, x, y]);

    useEffect(() => {
        const onDown = (e: MouseEvent) => {
            if (menuRef.current?.contains(e.target as Node)) return;
            onClose();
        };
        const onScroll = (e: Event) => {
            if (menuRef.current?.contains(e.target as Node)) return;
            onClose();
        };
        const onKey = (e: KeyboardEvent) => {
            if (e.key === 'Escape') {
                e.stopPropagation();
                e.preventDefault();
                onClose();
                returnFocusTo?.focus();
                return;
            }
            if (e.key === 'Tab') {
                onClose();
                return;
            }
            const items = Array.from(
                menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [],
            );
            if (items.length === 0) return;
            const current = items.indexOf(document.activeElement as HTMLElement);
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                items[(current + 1) % items.length].focus();
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                items[(current - 1 + items.length) % items.length].focus();
            } else if (e.key === 'Home') {
                e.preventDefault();
                items[0].focus();
            } else if (e.key === 'End') {
                e.preventDefault();
                items[items.length - 1].focus();
            }
        };
        document.addEventListener('mousedown', onDown);
        document.addEventListener('keydown', onKey, true);
        document.addEventListener('scroll', onScroll, true);
        window.addEventListener('resize', onClose);
        window.addEventListener('blur', onClose);
        return () => {
            document.removeEventListener('mousedown', onDown);
            document.removeEventListener('keydown', onKey, true);
            document.removeEventListener('scroll', onScroll, true);
            window.removeEventListener('resize', onClose);
            window.removeEventListener('blur', onClose);
        };
    }, [onClose, returnFocusTo]);

    const style: CSSProperties = { left: pos.left, top: pos.top };

    return createPortal(
        <div
            ref={menuRef}
            className="popover sb-context-menu"
            style={style}
            role="menu"
            aria-label={t('row.actions')}
            onContextMenu={(e) => e.preventDefault()}
        >
            <SessionRowMenuItems
                session={session}
                unsent={unsent}
                confirm={confirm}
                variant="context"
                onRename={onRename}
                onPin={onPin}
                onCopyId={onCopyId}
                onCopyTitle={onCopyTitle}
                onDelete={onDelete}
                onConfirmDelete={() => setConfirm(true)}
                onStop={onStop}
                pinnable={pinnable}
            />
        </div>,
        document.body,
    );
}
