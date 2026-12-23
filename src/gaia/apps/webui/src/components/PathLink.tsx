// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState, type ReactNode } from 'react';
import * as api from '../services/api';
import type { Translate } from '../i18n/useT';
import { log } from '../utils/logger';
import { requestErrorParam } from '../utils/requestErrors';
import { visibleName } from './CalendarApproval';
import './PathLink.css';

interface PathLinkProps {
    path: string;
    className: string;
    title: string;
    dir?: 'ltr';
    t: Translate;
    children: ReactNode;
}

/** Shows *path* in the file manager, and says why when it couldn't. */
export function useReveal(path: string, t: Translate): { reveal: () => void; error: ReactNode } {
    const [error, setError] = useState<string | null>(null);
    const reveal = () => {
        setError(null);
        api.openFileOrFolder(path).catch((err) => {
            log.ui.error('Failed to open path', err);
            const name = path.split(/[\\/]/).filter(Boolean).pop() ?? path;
            setError(t('sp.couldntOpen', { name: visibleName(name), error: requestErrorParam(err) }));
        });
    };
    return { reveal, error: error && <span className="path-link-error" role="alert">{error}</span> };
}

/** A path in running text: shows it in the file manager, or says beside it why it couldn't. */
export function PathLink({ path, className, title, dir, t, children }: PathLinkProps) {
    const { reveal, error } = useReveal(path, t);
    return (
        <>
            <ActionText className={className} dir={dir} title={title} onAction={reveal}>{children}</ActionText>
            {error}
        </>
    );
}

/** Words that act like a button but wrap like text, which a `<button>` can't. */
export function ActionText({ onAction, className, title, dir, children }: { onAction: () => void; className: string; title: string; dir?: 'ltr'; children: ReactNode }) {
    return (
        <span
            className={className}
            dir={dir}
            onClick={(e) => { e.preventDefault(); onAction(); }}
            title={title}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onAction(); } }}
        >
            {children}
        </span>
    );
}
