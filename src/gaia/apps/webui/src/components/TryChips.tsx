// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useId, useState } from 'react';
import { useCardOrder } from '../hooks/useCardOrder';
export { moveStarter } from '../hooks/useCardOrder';
import { ArrowUpRight, ChefHat, ChevronDown, Code, FileText, History, ListChecks, Mail, Receipt, ScrollText, Search } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import './StartCards.css';
import { StarterPrint } from './StarterPrint';
import { cardPrompt, cardText } from './StartCards';
import { useT } from '../i18n/useT';
import type { MessageKey } from '../i18n/registry';
import type { StartCard } from '../types';

interface TryExample {
    icon: LucideIcon;
    label: MessageKey;
    prompt: MessageKey;
}

/** Examples that each end in a different kind of card, none needing the web; the first is shown most. */
export const TRY_EXAMPLES: readonly TryExample[] = [
    { icon: ChefHat, label: 'cards.try.recipe', prompt: 'cards.try.recipePrompt' },
    { icon: ListChecks, label: 'cards.try.checklist', prompt: 'cards.try.checklistPrompt' },
    { icon: Receipt, label: 'cards.try.bill', prompt: 'cards.try.billPrompt' },
];

/** Starters in one row: the backend's tasks first, then examples to fill it. */
export const STARTERS_SHOWN = 3;
/** Backend tasks shown, so at least one starter still ends in a card. */
export const CARDS_SHOWN = 2;

const CARD_ICONS: Record<string, LucideIcon> = {
    'document-brief': FileText,
    'inbox-triage': Mail,
    'research-report': Search,
    coding: Code,
    summarize: ScrollText,
    'check-in': History,
};

interface TryChipsProps {
    /** Tasks for what this PC is set up to do (`/api/onboarding/start`). */
    cards?: StartCard[];
    /** Every pick fills the box to edit or send; none sends by itself. */
    onPick: (prompt: string) => void;
    disabled?: boolean;
    /** Keep examples in reach without competing with a selected file or a draft review. */
    compact?: boolean;
    /** The tasks haven't arrived yet: hold the row's space, unseen, so the screen doesn't jump when they do. */
    pending?: boolean;
}

export function starterChoices(cards: StartCard[], t: ReturnType<typeof useT>) {
    const tasks = cards.slice(0, CARDS_SHOWN);
    return [
        ...tasks.map((card) => {
            const { title, note } = cardText(card, t);
            const prompt = cardPrompt(card, t);
            const preview = card.needs_input ? `${prompt.trimEnd()}…` : prompt;
            return { topic: card.skill, title, prompt, preview, tooltip: `${note}\n${preview}`, Icon: CARD_ICONS[card.skill] ?? ArrowUpRight };
        }),
        ...TRY_EXAMPLES.slice(0, STARTERS_SHOWN - tasks.length).map((example) => {
            const prompt = t.bare(example.prompt);
            return { topic: example.label, title: t(example.label), prompt, preview: prompt, tooltip: prompt, Icon: example.icon };
        }),
    ];
}

export function TryChips({ cards = [], onPick, disabled, pending = false, compact = false }: TryChipsProps) {
    const t = useT();
    const starters = starterChoices(cards, t);
    const ids = starters.map((item, i) => i + ':' + item.topic);
    const { order, cardEvents } = useCardOrder(ids);
    const id = useId();
    const [open, setOpen] = useState(false);
    useEffect(() => { if (!compact) setOpen(false); }, [compact]);
    const choices = (
        <div className={`try-chips${pending ? ' is-pending' : ''}`} role="group"
            aria-label={t('newChat.cardsLabel')} aria-hidden={pending || undefined} inert={pending || undefined}>
            {order.map((id, index) => {
                const { Icon, title, prompt, preview, tooltip, topic } = starters[id];
                return (
                    <button
                        key={ids[id]}
                        type="button"
                        className="try-chip"
                        data-scene={id}
                        title={tooltip}
                        aria-label={`${title}: ${preview}`}
                        disabled={disabled}
                        {...cardEvents(index)}
                        onClick={() => onPick(prompt)}
                    >
                        <span className="try-print" aria-hidden="true" data-preview={preview}>
                            <StarterPrint topic={topic} />
                        </span>
                        <Icon size={14} aria-hidden="true" />
                        <span><bdi>{title}</bdi></span>
                    </button>
                );
            })}
        </div>
    );
    if (!compact || pending || disabled) return choices;
    return <div className="day-examples">
        <div className="day-heading">
            <button type="button" className="day-toggle" aria-expanded={open} aria-controls={id}
                onClick={() => setOpen(!open)}>
                {!open && <span className="day-fan" aria-hidden="true">
                    {order.map(i => <span key={ids[i]} data-scene={i}><StarterPrint topic={starters[i].topic} /></span>)}
                </span>}
                {t(open ? 'work.fold' : 'work.unfold')}<ChevronDown size={14} />
            </button>
        </div>
        <div id={id} hidden={!open}>{open && choices}</div>
    </div>;
}
