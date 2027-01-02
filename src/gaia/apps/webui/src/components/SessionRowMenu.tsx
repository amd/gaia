// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { Eye, FolderPlus, Copy, Hash, Pencil, Pin, PinOff, Shapes, Trash2 } from 'lucide-react';
import { useEscapeLayer } from '../hooks/useEscapeToClose';
import { useWorkStore } from '../stores/workStore';
import { isChat } from '../workspace/workModel';
import { useT } from '../i18n/useT';
import type { Session } from '../types';

const EDGE_GAP = 8;

interface SessionRowMenuItemsProps {
    session: Session;
    variant: 'popover' | 'context';
    closeForWork: () => void;
    onRename: () => void;
    onChangeIcon: () => void;
    onPin: () => void;
    onCopyId: () => void;
    onCopyTitle: () => void;
    onDelete: () => void;
}

export function SessionRowMenuItems({
    session,
    variant,
    closeForWork,
    onRename,
    onChangeIcon,
    onPin,
    onCopyId,
    onCopyTitle,
    onDelete,
}: SessionRowMenuItemsProps) {
    const t = useT();
    const enabled = useWorkStore((s) => !!s.desk && !s.unavailable);
    const iconSize = variant === 'popover' ? 15 : 14;
    const itemRole = variant === 'context' ? 'menuitem' : undefined;

    return (
        <div className={variant === 'popover' ? 'sb-row-menu' : 'sb-row-menu is-context'}>
            <button type="button" role={itemRole} className="popover-item" onClick={onRename}>
                <Pencil size={iconSize} aria-hidden="true" />
                <span>{t('row.rename')}</span>
            </button>
            <button type="button" role={itemRole} className="popover-item" onClick={onChangeIcon}>
                <Shapes size={iconSize} aria-hidden="true" />
                <span>{t('chatIcon.change')}</span>
            </button>
            <button type="button" role={itemRole} className="popover-item" onClick={onPin}>
                {session.pinned ? <PinOff size={iconSize} aria-hidden="true" /> : <Pin size={iconSize} aria-hidden="true" />}
                <span>{session.pinned ? t('row.unpin') : t('row.pin')}</span>
            </button>
            {enabled && isChat(session) && <>
                <button type="button" role={itemRole} className="popover-item" onClick={() => {
                    closeForWork();
                    useWorkStore.getState().open({ add: { kind: 'chat', id: session.id, message_id: null } });
                }}>
                    <FolderPlus size={iconSize} aria-hidden="true" /><span>{t('work.add')}</span>
                </button>
                <button type="button" role={itemRole} className="popover-item" onClick={() => {
                    closeForWork();
                    useWorkStore.getState().open({ watch: { kind: 'chat', id: session.id } });
                }}>
                    <Eye size={iconSize} aria-hidden="true" /><span>{t('work.watch')}</span>
                </button>
            </>}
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
                onClick={onDelete}
            >
                <Trash2 size={iconSize} aria-hidden="true" />
                <span>{t('row.delete')}</span>
            </button>
            <p className="sb-row-menu-note">{t('row.deleteMemoryNote')}</p>
        </div>
    );
}

/** Where a menu opened at (x, y) goes so all of it stays in the window. */
export function useMenuPlacement(ref: RefObject<HTMLElement | null>, x: number, y: number): { left: number; top: number } {
    const [pos, setPos] = useState<{ left: number; top: number }>({ left: x, top: y });

    useLayoutEffect(() => {
        const el = ref.current;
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
    }, [ref, x, y]);
    return pos;
}

interface SessionContextMenuProps {
    session: Session;
    x: number;
    y: number;
    returnFocusTo: HTMLElement | null;
    onClose: () => void;
    onRename: () => void;
    onChangeIcon: () => void;
    onPin: () => void;
    onCopyId: () => void;
    onCopyTitle: () => void;
    onDelete: () => void;
}

export function SessionContextMenu({
    session,
    x,
    y,
    returnFocusTo,
    onClose,
    onRename,
    onChangeIcon,
    onPin,
    onCopyId,
    onCopyTitle,
    onDelete,
}: SessionContextMenuProps) {
    const t = useT();
    const menuRef = useRef<HTMLDivElement>(null);
    const pos = useMenuPlacement(menuRef, x, y);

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
                variant="context"
                closeForWork={onClose}
                onRename={onRename}
                onChangeIcon={onChangeIcon}
                onPin={onPin}
                onCopyId={onCopyId}
                onCopyTitle={onCopyTitle}
                onDelete={onDelete}
            />
        </div>,
        document.body,
    );
}
