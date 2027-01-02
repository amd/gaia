// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo, useState, type ReactNode } from 'react';
import { ArrowRight, ArrowUpRight, FolderPlus } from 'lucide-react';
import { useT } from '../i18n/useT';
import type { WorkLink } from '../types/api.gen';
import { useDesk } from './deskContext';
import { suggestions } from './suggestions';
import { SourceInfo } from './WorkParts';
import { filePrint, linkKey, topic, type Print } from './workModel';
import { WorkPrint } from './WorkPrint';
import './ProjectStart.css';

/** The same folder follows a source into the editor. One illustrated sheet
 * changes as links are added, regardless of the total number in the project. */
export function Pocket({ link, print: scene = 'collection' }: { link?: WorkLink; print?: Print | 'collection' }) {
    const { index } = useDesk();
    const file = link?.kind === 'document' && index.docs.get(link.id);
    const chat = link?.kind === 'chat' && index.chats.get(link.id);
    const print = file ? filePrint(file) : chat ? topic(chat.title, chat.icon) : scene;
    return <span className="work-pocket" aria-hidden="true" data-print={print}>
        <span className="work-pocket-note" />
        <span className="work-pocket-sheet" key={link ? linkKey(link) : ''}>
            <WorkPrint name={print} title={file ? file.filename : chat ? chat.title : undefined} />
        </span>
        <span className="work-pocket-front"><span /></span>
    </span>;
}

/** One picture and one sentence for a tab with nothing in it yet. */
export function Blank({ print, start, children }: {
    print: Print | 'collection';
    /** Only a chat can fill this tab, so offer one. */
    start?: boolean; children: ReactNode;
}) {
    const t = useT();
    const { prepare } = useDesk();
    return <div className="work-blank"><Pocket print={print} /><p>{children}</p>
        {start && <button type="button" className="work-primary" onClick={() => prepare('', [])}><ArrowUpRight size={15} />{t('work.projectStart')}</button>}
    </div>;
}

export function ProjectStart() {
    const { learn, index, desk, active, now, navigate } = useDesk();
    const t = useT();
    const [peek, setPeek] = useState<string>();
    // Use the home screen's privacy, dismissal and follow-up rules. These
    // are individual starting points, never a claim that they are related.
    const starters = useMemo(() => {
        const links: { link: WorkLink; showFile: boolean }[] = [];
        if (!learn || desk.mode !== 'personal') return links;
        for (const idea of suggestions(index, desk, active, Math.max(now, Date.now()), 'project')) {
            if (idea.kind !== 'chat' && idea.kind !== 'document') continue;
            links.push({ link: { kind: idea.kind, id: idea.id, message_id: null }, showFile: !!idea.detail });
            if (links.length === 3) break;
        }
        return links;
    }, [learn, index, desk, active, now]);
    const preview = starters.find((item) => linkKey(item.link) === peek)?.link ?? starters[0]?.link;
    return <section className="work-start">
        <Pocket link={preview} />
        <div>
            <h2>{t('work.firstProject')}</h2>
            <p className="work-hint">{t(starters.length ? 'work.startWith' : 'work.startEmpty')}</p>
            {starters.length > 0 && <div className="work-start-links">
                {starters.map(({ link, showFile }) => <button type="button" key={linkKey(link)} className="work-main work-forward"
                    data-preview={link === preview || undefined}
                    onMouseEnter={() => setPeek(linkKey(link))} onFocus={() => setPeek(linkKey(link))}
                    onClick={() => navigate({ view: 'edit', add: link })}>
                    <SourceInfo link={link} showFile={showFile} />
                    <ArrowRight size={16} />
                </button>)}
            </div>}
            <button type="button" className="work-primary" onClick={() => navigate({ view: 'edit' })}>
                <FolderPlus size={16} />{t(starters.length ? 'work.blankProject' : 'work.newProject')}
            </button>
        </div>
    </section>;
}
