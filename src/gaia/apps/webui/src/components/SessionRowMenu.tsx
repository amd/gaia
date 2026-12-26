// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Copy, Hash, Pencil, Pin, PinOff, Shapes, Trash2 } from 'lucide-react';
import { useT } from '../i18n/useT';
import type { Session } from '../types';
import { FloatingMenu } from './FloatingMenu';

interface SessionRowMenuItemsProps {
    session: Session;
    variant: 'popover' | 'context';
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
    onRename,
    onChangeIcon,
    onPin,
    onCopyId,
    onCopyTitle,
    onDelete,
}: SessionRowMenuItemsProps) {
    const t = useT();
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
    return (
        <FloatingMenu key={session.id} x={x} y={y} label={t('row.actions')} returnFocusTo={returnFocusTo} onClose={onClose}>
            <SessionRowMenuItems
                session={session}
                variant="context"
                onRename={onRename}
                onChangeIcon={onChangeIcon}
                onPin={onPin}
                onCopyId={onCopyId}
                onCopyTitle={onCopyTitle}
                onDelete={onDelete}
            />
        </FloatingMenu>
    );
}
