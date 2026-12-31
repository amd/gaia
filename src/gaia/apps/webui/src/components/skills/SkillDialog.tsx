// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { useT } from '../../i18n/useT';
import { useSkillDialogStore, type SkillView } from '../../stores/skillDialogStore';
import { FolderTooBigError } from '../../utils/storedZip';
import type { SkillLinkAddResponse } from '../../types/api.gen';
import { SkillDetail } from './SkillDetail';
import { SkillReview } from './SkillReview';
import './skills.css';

function Added({ result }: { result: SkillLinkAddResponse }) {
    const t = useT();
    const open = useSkillDialogStore((s) => s.open);
    const failed = Object.entries(result.failed);
    return (
        <>
            <ul className="skill-commands">
                {result.added.map((a) => (
                    <li key={a.name} className="skill-line">
                        <bdi>{a.name}</bdi>
                        <button type="button" className="btn-secondary" onClick={() => open({ kind: 'setup', name: a.name })}>{t('skill.setUp')}</button>
                    </li>
                ))}
            </ul>
            {failed.map(([name, why]) => <p key={name} className="settings-error" role="alert"><bdi>{name}</bdi>: <bdi>{why}</bdi></p>)}
        </>
    );
}

/** The one dialog for added skills, over whatever the person was doing. */
export function SkillDialog({ onTry }: { onTry: (name: string) => void }) {
    const view = useSkillDialogStore((s) => s.view);
    return view ? <OpenDialog view={view} onTry={onTry} /> : null;
}

function OpenDialog({ view, onTry }: { view: SkillView; onTry: (name: string) => void }) {
    const t = useT();
    const { open, close, changed } = useSkillDialogStore.getState();
    const [result, setResult] = useState<SkillLinkAddResponse | null>(null);
    const panel = useRef<HTMLDivElement>(null);
    const titleId = useId();
    useFocusTrap(panel, true);
    useEscapeToClose(true, close);
    useEffect(() => {
        const returnTo = document.activeElement as HTMLElement | null;
        panel.current?.focus();
        return () => returnTo?.focus?.();
    }, []);
    useEffect(() => { setResult(null); }, [view]);

    const added = useCallback((r: SkillLinkAddResponse) => {
        changed();
        if (r.added.length === 1 && Object.keys(r.failed).length === 0) open({ kind: 'setup', name: r.added[0].name });
        else setResult(r);
    }, [changed, open]);

    const title = view.kind === 'add' || view.kind === 'reading' ? t(result ? 'skill.added' : 'skill.addTitle') : view.name;
    return createPortal(
        <div className="confirm-overlay skill-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget && view.kind !== 'add') close(); }}>
            <div ref={panel} className="confirm-sheet skill-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
                <div className="skill-dialog-head">
                    <h2 id={titleId} className="confirm-title"><bdi>{title}</bdi></h2>
                    <button type="button" className="skill-dialog-close" onClick={close} aria-label={t('skill.close')}><X size={16} aria-hidden="true" /></button>
                </div>
                <div className="skill-dialog-body">
                    {result ? <Added result={result} />
                        : view.kind === 'add' ? <SkillReview key={`${view.file.name}-${view.file.lastModified}-${view.file.size}`} file={view.file} onAdded={added} onCancel={close} />
                        : view.kind === 'reading' ? (
                            <p className={view.error ? 'settings-error' : 'settings-hint'} role={view.error ? 'alert' : 'status'}>
                                {t(!view.error ? 'skill.review.reading' : view.error instanceof FolderTooBigError ? 'skill.folderTooBig' : 'skill.folderUnreadable', { name: view.name })}
                            </p>
                        )
                        : <SkillDetail key={`${view.kind}-${view.name}`} name={view.name} setupFirst={view.kind === 'setup'} onTry={(name) => { close(); onTry(name); }} onClose={close} />}
                </div>
            </div>
        </div>,
        document.body,
    );
}
