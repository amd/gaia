// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState, type DragEvent, type InputHTMLAttributes } from 'react';
import { PackagePlus } from 'lucide-react';
import type { SkillReviewModel } from '../../types/api.gen';
import { getSkillReviewer } from '../../services/skillsApi';
import { useT } from '../../i18n/useT';
import { droppedFolders, FolderTooBigError, zipPickedFolder } from '../../utils/storedZip';
import { useSkillDialogStore } from '../../stores/skillDialogStore';
import { log } from '../../utils/logger';
import { requestErrorText } from '../../utils/requestErrors';
import './skills.css';

/** Folder pickers predate a standard attribute, so React's types don't list it. */
const PICKS_FOLDER = { webkitdirectory: '' } as InputHTMLAttributes<HTMLInputElement>;

/**
 * Drop a skill's folder or zip here, or choose one. Shown only while adding from a file is on,
 * unless `turnsOn`: then it always shows, and using it turns that on.
 */
export function SkillDropArea({ title, turnsOn = false }: { title: string; turnsOn?: boolean }) {
    const t = useT();
    const filesOn = useSkillDialogStore((s) => s.filesOn);
    const { addFiles, addFolder, readFilesOn, setFilesOn, open } = useSkillDialogStore.getState();
    const [over, setOver] = useState(false);
    const [reviewer, setReviewer] = useState<SkillReviewModel | null>(null);
    const [error, setError] = useState<string | null>(null);
    const shown = turnsOn || !!filesOn;
    const file = useRef<HTMLInputElement>(null);
    const folder = useRef<HTMLInputElement>(null);

    useEffect(() => { if (filesOn === null) void readFilesOn(); }, [filesOn, readFilesOn]);
    useEffect(() => {
        if (!shown) return;
        let gone = false;
        getSkillReviewer()
            .then((r) => { if (!gone) setReviewer(r); })
            .catch((err) => log.ui.warn('Could not read which model checks a dropped skill', err));
        return () => { gone = true; };
    }, [shown]);
    if (!shown) return null;

    const whenOn = async (add: () => void) => {
        setError(null);
        try {
            if (!filesOn) await setFilesOn(true);
        } catch (err) {
            setError(requestErrorText(err, t));
            return;
        }
        add();
    };
    const take = (files: File[]) => { if (files.length > 0) void whenOn(() => addFiles(files)); };

    const drop = (e: DragEvent) => {
        e.preventDefault();
        e.stopPropagation();
        setOver(false);
        const dir = droppedFolders(e.dataTransfer)[0];
        // Whatever it is, the review says whether it is a skill.
        if (dir) void whenOn(() => void addFolder(dir));
        else take(Array.from(e.dataTransfer.files));
    };
    const pickedFolder = async (files: File[]) => {
        const name = files[0].webkitRelativePath.split('/')[0];
        open({ kind: 'reading', name });
        try {
            addPicked(await zipPickedFolder(files));
        } catch (error) {
            if (!(error instanceof FolderTooBigError)) log.ui.warn(`Could not read the folder ${name}`, error);
            open({ kind: 'reading', name, error });
        }
    };
    const addPicked = (zip: File) => open({ kind: 'add', file: zip });
    return (
        <div
            className={`skill-drop${over ? ' is-over' : ''}`}
            onDragOver={(e) => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); e.stopPropagation(); setOver(true); } }}
            onDragLeave={() => setOver(false)}
            onDrop={drop}
        >
            <PackagePlus size={18} aria-hidden="true" />
            <div className="skill-drop-text">
                <span>{title}</span>
                {reviewer?.hosted && <span className="settings-hint">{t('skill.drop.hosted', { model: reviewer.model })}</span>}
                {error && <span className="settings-error" role="alert"><bdi>{error}</bdi></span>}
            </div>
            <div className="skill-step-actions">
                <button type="button" className="btn-secondary" onClick={() => file.current?.click()}>{t('skill.drop.file')}</button>
                <button type="button" className="btn-secondary" onClick={() => folder.current?.click()}>{t('skill.drop.folder')}</button>
            </div>
            <input ref={file} type="file" accept=".zip,.skill,.md" multiple hidden aria-label={t('skill.drop.file')}
                onChange={(e) => { take(Array.from(e.target.files ?? [])); e.target.value = ''; }} />
            <input ref={folder} type="file" hidden {...PICKS_FOLDER} aria-label={t('skill.drop.folder')}
                onChange={(e) => {
                    const files = Array.from(e.target.files ?? []);
                    e.target.value = '';
                    if (files.length > 0) void whenOn(() => void pickedFolder(files));
                }} />
        </div>
    );
}
