// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ArrowUp, Folder, Loader2, X } from 'lucide-react';
import * as api from '../../services/api';
import { expectShape } from '../../utils/responseShape';
import { usePanelDialog } from './usePanelDialog';
import type { MessageKey } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import type { BrowseResponse, FolderRefusalCode } from '../../types';
import { MarkedText, markLtr } from '../MarkedText';
import './SessionPanel.css';

const isHiddenName = (name: string) => name.startsWith('.');

const BROWSE_ERROR_KEY: Record<string, MessageKey> = {
    directory_not_found: 'pick.err.notFound',
    os_denied: 'pick.err.osDenied',
    invalid_path: 'pick.err.invalidPath',
    symlink_not_supported: 'pick.err.symlink',
};

const REFUSAL_KEY: Record<FolderRefusalCode, MessageKey> = {
    filesystem_root: 'pick.refusal.filesystemRoot',
    home_directory: 'pick.refusal.homeDirectory',
    contains_protected: 'pick.refusal.containsProtected',
    inside_protected: 'pick.refusal.insideProtected',
};

interface BrowseError {
    reason: string | null;
    text: string;
}

function toBrowseError(err: unknown): BrowseError {
    if (err instanceof api.ApiError) {
        return { reason: err.reason, text: err.detail || err.message };
    }
    const reason = typeof (err as { reason?: unknown })?.reason === 'string'
        ? (err as { reason: string }).reason
        : null;
    return {
        reason,
        text: err instanceof Error ? err.message : String(err),
    };
}

/** Pick a folder on this PC to give the chat, by browsing or by pasting its path. */
export function FolderPicker({ onPick, onClose }: { onPick: (path: string) => void; onClose: () => void }) {
    const t = useT();
    const [listing, setListing] = useState<BrowseResponse | null>(null);
    const [typed, setTyped] = useState('');
    const [error, setError] = useState<BrowseError | null>(null);
    const [loading, setLoading] = useState(false);
    const [showHidden, setShowHidden] = useState(false);
    const dialogRef = usePanelDialog(onClose);
    const request = useRef(0);

    const open = useCallback((path?: string) => {
        const id = ++request.current;
        setLoading(true);
        setError(null);
        Promise.resolve()
            .then(() => api.browseFiles(path))
            .then((res) => {
                if (id !== request.current) return;
                const listing = expectShape(res, (r) => Array.isArray(r.entries), 'folder listing');
                setListing(listing);
                setTyped(listing.current_path);
            })
            .catch((err: unknown) => { if (id === request.current) setError(toBrowseError(err)); })
            .finally(() => { if (id === request.current) setLoading(false); });
    }, []);
    useEffect(() => open(), [open]);

    const errorKey = error?.reason && error.reason in BROWSE_ERROR_KEY ? BROWSE_ERROR_KEY[error.reason] : null;
    const refusalDetail = listing?.folder_refusal_detail ?? null;
    const refusalText = refusalDetail
        ? t(REFUSAL_KEY[refusalDetail.code], {
            target: markLtr(refusalDetail.target),
            ...(refusalDetail.protected_path ? { protected: markLtr(refusalDetail.protected_path) } : {}),
        })
        : null;

    const allFolders = listing?.entries.filter((e) => e.type === 'folder') ?? [];
    const folders = showHidden ? allFolders : allFolders.filter((f) => !isHiddenName(f.name));
    return createPortal(
        <div className="modal-overlay" onClick={onClose}>
            <div
                ref={dialogRef}
                className="modal-panel sp-picker"
                role="dialog"
                aria-modal="true"
                aria-label={t('pick.label')}
                onClick={(e) => e.stopPropagation()}
            >
                <div className="modal-header">
                    <h3>{t('pick.title')}</h3>
                    <button type="button" className="btn-icon" onClick={onClose} aria-label={t('sp.closeShort')}>
                        <X size={18} />
                    </button>
                </div>
                <div className="modal-body sp-picker-body">
                    <p className="sp-meta">{t('pick.note')}</p>
                    <form
                        className="sp-picker-path"
                        onSubmit={(e) => { e.preventDefault(); if (typed.trim()) open(typed.trim()); }}
                    >
                        <input
                            value={typed}
                            onChange={(e) => {
                                // An earlier folder read must not replace a path being typed.
                                request.current++;
                                setLoading(false);
                                setError(null);
                                setTyped(e.target.value);
                            }}
                            aria-label={t('pick.path')}
                            spellCheck={false}
                            dir="ltr"
                        />
                        <button type="submit" className="sp-action">{t('pick.go')}</button>
                    </form>
                    {listing && (
                        <div className="sp-picker-quick">
                            {listing.quick_links.map((q) => (
                                <button key={q.path} type="button" className="sp-action" onClick={() => open(q.path)}>{q.name}</button>
                            ))}
                            <label className="sp-picker-hidden">
                                <input type="checkbox" checked={showHidden} onChange={(e) => setShowHidden(e.target.checked)} />
                                {t('pick.showHidden')}
                            </label>
                        </div>
                    )}
                    <ul className="sp-picker-list" aria-busy={loading}>
                        {listing?.parent_path && (
                            <li>
                                <button type="button" onClick={() => open(listing.parent_path ?? undefined)}>
                                    <ArrowUp size={13} aria-hidden="true" /> {t('pick.up')}
                                </button>
                            </li>
                        )}
                        {folders.map((f) => (
                            <li key={f.path}>
                                <button type="button" onClick={() => open(f.path)}>
                                    <Folder size={13} aria-hidden="true" /> {f.name}
                                </button>
                            </li>
                        ))}
                        {listing && folders.length === 0 && (
                            <li className="sp-meta">
                                {t(allFolders.length > 0 ? 'pick.onlyHidden' : 'pick.none')}
                            </li>
                        )}
                        {loading && <li className="sp-meta"><Loader2 size={12} className="spin" aria-hidden="true" /> {t('pick.loading')}</li>}
                    </ul>
                    {error && (
                        errorKey
                            ? <p className="sp-error" role="alert"><MarkedText text={t(errorKey)} /></p>
                            : <p className="sp-error" role="alert" dir="auto">{error.text}</p>
                    )}
                    {(refusalText || listing?.folder_refusal) && (
                        refusalText
                            ? <p className="sp-meta" role="status"><MarkedText text={refusalText} /></p>
                            : <p className="sp-meta" role="status" dir="auto">{listing?.folder_refusal}</p>
                    )}
                </div>
                <div className="sp-picker-actions">
                    <button type="button" className="btn-secondary" onClick={onClose}>{t('sp.cancel')}</button>
                    <button
                        type="button"
                        className="btn-primary"
                        disabled={!listing || loading || !!error || typed !== listing.current_path
                            || !!(listing.folder_refusal || listing.folder_refusal_detail)}
                        onClick={() => listing && onPick(listing.current_path)}
                    >
                        {t('pick.use')}
                    </button>
                </div>
            </div>
        </div>,
        document.body,
    );
}
