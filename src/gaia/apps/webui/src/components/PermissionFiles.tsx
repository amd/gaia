// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState, type ReactNode } from 'react';
import { ChevronRight } from 'lucide-react';
import { useT } from '../i18n/useT';
import { askedFilesUnseen, FILES_SHOWN, type AskedFile, type AskedFiles } from '../utils/permissionFiles.core';
import { CHANGE_PREVIEW_LINES, fileText } from '../utils/permissionChange.core';
import { visibleStrict } from './CalendarApproval';
import { MarkedText, markLtr } from './MarkedText';
import { CodeBlock } from './PermissionPrompt';
import './PermissionFiles.css';

/** A list whose first few rows show, with the rest one click away and counted. */
function FoldedList<T>({ items, row, testId }: { items: T[]; row: (item: T, i: number) => ReactNode; testId: string }) {
    const t = useT();
    const [all, setAll] = useState(false);
    const long = items.length > FILES_SHOWN;
    return (
        <>
            <ul className="perm-files" data-testid={testId}>
                {(long && !all ? items.slice(0, FILES_SHOWN) : items).map((item, i) => <li key={i}>{row(item, i)}</li>)}
            </ul>
            {long && (
                <button type="button" className="perm-card-args-toggle" onClick={() => setAll((v) => !v)} aria-expanded={all}>
                    {all ? t('prompt.showLess') : t('prompt.files.showAll', { n: items.length })}
                </button>
            )}
        </>
    );
}

function FileRow({ file }: { file: AskedFile }) {
    const t = useT();
    const [open, setOpen] = useState(false);
    return (
        <>
            <button type="button" className="perm-file" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
                <ChevronRight size={14} className={open ? 'is-open' : ''} aria-hidden="true" />
                <bdi dir="ltr">{visibleStrict(file.name)}</bdi>
                {file.append && <span className="perm-file-note">{t('prompt.files.added')}</span>}
            </button>
            {open && (file.content
                ? <div className="perm-card-change"><CodeBlock code={fileText(file.content, true)} previewLines={CHANGE_PREVIEW_LINES} testId="perm-file-content" exact isolateRuns /></div>
                : <p className="perm-card-detail">{t('prompt.emptyFile')}</p>)}
        </>
    );
}

/** Exactly what each answer covers. `folder` is the one a lasting answer is offered for. */
export function FilesCover({ asked, folder }: { asked: AskedFiles | null; folder?: string }) {
    const t = useT();
    return (
        <p className="perm-card-detail perm-files-covers" data-testid="perm-files-covers">
            {asked && t.plural('prompt.files.covers', asked.files.length)}
            {asked?.outside && !asked.exists && <>{' '}{t('prompt.files.readBack')}</>}
            {folder && <>{' '}<MarkedText text={t(asked ? 'prompt.files.folderCovers' : 'prompt.files.readingCovers', { folder: markLtr(folder) })} /></>}
        </p>
    );
}

/** Where the files go and what they hold. */
export function FilesApproval({ asked, children }: { asked: AskedFiles; children?: ReactNode }) {
    const t = useT();
    const many = asked.files.length > 1;
    return (
        <>
            <p className="perm-card-detail" data-testid="perm-files-folder">
                <MarkedText text={t(asked.outside ? 'prompt.files.inOutside' : 'prompt.files.in', { folder: markLtr(visibleStrict(asked.folder)) })} />
            </p>
            {asked.exists && (
                <p className="perm-card-risk" role="note" data-testid="perm-files-exists">
                    {t(asked.files[0].append ? 'prompt.files.existsAdd' : 'prompt.files.exists')}
                </p>
            )}
            {many ? <FoldedList items={asked.files} row={(file) => <FileRow file={file} />} testId="perm-files" /> : children}
            {many && askedFilesUnseen(asked) && <p className="perm-card-risk" role="note" data-testid="perm-change-unseen">{t('prompt.unseenChars')}</p>}
        </>
    );
}

/** The files a folder card asks to read, each by its whole path. */
export function PathList({ paths }: { paths: string[] }) {
    return <FoldedList items={paths} row={(path) => <code dir="ltr">{visibleStrict(path)}</code>} testId="perm-paths" />;
}
