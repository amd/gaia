// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { ChevronRight } from 'lucide-react';
import { isFreshFocus, useSessionPanelStore, type PanelSectionId } from '../../stores/sessionPanelStore';
import { scrollBehavior } from '../../utils/motion';
import { useAppear } from './appear';

interface PanelSectionProps {
    id: PanelSectionId;
    title: string;
    /** A short fact shown beside the title, visible even when collapsed. */
    summary?: ReactNode;
    /** Start folded in this chat whatever was remembered, because another section already shows this. */
    startCollapsed?: boolean;
    children: ReactNode;
}

/**
 * One collapsible section of the session panel. Its body mounts only while
 * expanded, so whatever the body reads is not read while collapsed. A section
 * that shows only when it has content reads that content itself, collapsed or
 * not, to know whether to show.
 */
export function PanelSection({ id, title, summary, startCollapsed = false, children }: PanelSectionProps) {
    const remembered = useSessionPanelStore((s) => s.sections[id]);
    // The user's own click in this chat wins; it is not remembered for other chats.
    const [chosen, setChosen] = useState<boolean | null>(null);
    const open = chosen ?? (startCollapsed ? false : remembered);
    const setSection = useSessionPanelStore((s) => s.setSection);
    const focus = useSessionPanelStore((s) => s.focus);
    const ref = useRef<HTMLElement>(null);
    const bodyId = `sp-section-${id}`;
    const appear = useAppear();

    useEffect(() => {
        // A section that turns up later must not jump into view for a chip clicked a while ago.
        if (focus?.section === id && isFreshFocus(focus)) {
            setChosen(true);
            ref.current?.scrollIntoView?.({ block: 'start', behavior: scrollBehavior() });
        }
    }, [focus, id]);

    return (
        <section ref={ref} className={`sp-section${appear}`} data-section={id} aria-labelledby={`${bodyId}-title`}>
            <h3 className="sp-section-heading">
                <button
                    type="button"
                    id={`${bodyId}-title`}
                    className="sp-section-head"
                    aria-expanded={open}
                    aria-controls={bodyId}
                    onClick={() => (startCollapsed ? setChosen(!open) : setSection(id, !open))}
                >
                    <ChevronRight size={13} className={`sp-chevron${open ? ' is-open' : ''}`} aria-hidden="true" />
                    <span className="sp-section-title">{title}</span>
                    {summary != null && <span className="sp-section-summary">{summary}</span>}
                </button>
            </h3>
            {open && <div id={bodyId} className="sp-section-body">{children}</div>}
        </section>
    );
}
