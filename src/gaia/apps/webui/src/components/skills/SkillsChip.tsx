// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronDown, Sparkles } from 'lucide-react';
import type { AddedSkill, SessionSkillLevels } from '../../types/api.gen';
import * as api from '../../services/skillsApi';
import { useT } from '../../i18n/useT';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { useSkillDialogStore } from '../../stores/skillDialogStore';
import { requestErrorText } from '../../utils/requestErrors';
import { log } from '../../utils/logger';
import { Popover } from '../Popover';
import { LEVELS, LEVEL_LABEL, SkillStatusMark, wantsSetup } from './skillStatus';
import './skills.css';

type Levels = SessionSkillLevels['skill_levels'];

/** The lower of the skill's own level and this chat's: a chat never raises it. */
function here(skill: AddedSkill, levels: Levels): api.SkillLevel {
    const own = (skill.level || 'read-only') as api.SkillLevel;
    const chat = levels[skill.name] as api.SkillLevel | undefined;
    return chat && LEVELS.indexOf(chat) < LEVELS.indexOf(own) ? chat : own;
}

/** This chat's added skills: whether each works, and a lower level for this chat alone. */
export function SkillsChip({ sessionId, disabled }: { sessionId: string; disabled?: boolean }) {
    const t = useT();
    const revision = useSkillDialogStore((s) => s.revision);
    const openSkill = useSkillDialogStore((s) => s.open);
    const native = useActiveAgentStore((s) => s.current) === 'gaiacpp';
    const [skills, setSkills] = useState<AddedSkill[]>([]);
    const [levels, setLevels] = useState<Levels>({});
    const [open, setOpen] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const anchor = useRef<HTMLButtonElement>(null);

    const load = useCallback(async () => {
        const { skills: added } = await api.listAddedSkills();
        return { skills: added, levels: added.length > 0 ? (await api.getChatSkillLevels(sessionId)).skill_levels : {} };
    }, [sessionId]);
    useEffect(() => {
        let gone = false;
        load()
            .then((r) => { if (!gone) { setSkills(r.skills); setLevels(r.levels); } })
            .catch((err) => log.ui.warn(`Could not read the added skills of session=${sessionId}`, err));
        return () => { gone = true; };
        // Opening it reads again, so the marks are current.
    }, [load, revision, open, sessionId]);

    if (skills.length === 0) return null;

    const set = async (skill: AddedSkill, level: api.SkillLevel) => {
        setError(null);
        try {
            const own = (skill.level || 'read-only') as api.SkillLevel;
            setLevels((await api.setChatSkillLevel(sessionId, skill.name, level === own ? null : level)).skill_levels);
        } catch (err) {
            setError(requestErrorText(err, t));
        }
    };
    const on = skills.filter((s) => here(s, levels) !== 'off').length;
    return (
        <div className="composer-chip-wrap">
            <button
                ref={anchor} type="button" className="composer-chip" onClick={() => setOpen((v) => !v)} disabled={disabled}
                aria-haspopup="dialog" aria-expanded={open}
            >
                <Sparkles size={13} aria-hidden="true" />
                <span className="composer-chip-label" dir="auto">{t('skill.chip.label', { on, all: skills.length })}</span>
                <ChevronDown size={12} aria-hidden="true" />
            </button>
            <Popover open={open} onClose={() => setOpen(false)} anchor={anchor} label={t('skill.chip.title')} className="skill-chip-menu">
                {!native && <div className="popover-message" role="status">{t('skill.needsNative')}</div>}
                {skills.map((s) => {
                    const own = (s.level || 'read-only') as api.SkillLevel;
                    const now = here(s, levels);
                    return (
                        <div key={s.name} className="skill-chip-row">
                            <div className="skill-line">
                                <button type="button" className="link-btn" onClick={() => { setOpen(false); openSkill({ kind: 'skill', name: s.name }); }}><bdi>{s.name}</bdi></button>
                                <SkillStatusMark status={s.status} detail={s.detail} />
                            </div>
                            {wantsSetup(s.status)
                                ? <button type="button" className="btn-secondary" onClick={() => { setOpen(false); openSkill({ kind: 'setup', name: s.name }); }}>{t('skill.continueSetup')}</button>
                                : own !== 'off' && (
                                    <div className="skill-levels is-small" role="group" aria-label={t('skill.chip.levelAria', { name: s.name })}>
                                        {LEVELS.filter((l) => LEVELS.indexOf(l) <= LEVELS.indexOf(own)).map((l) => (
                                            <button key={l} type="button" aria-pressed={now === l} disabled={!native} onClick={() => void set(s, l)}>{t(LEVEL_LABEL[l])}</button>
                                        ))}
                                    </div>
                                )}
                        </div>
                    );
                })}
                <div className="popover-message">{t('skill.chip.note')}</div>
                {error && <div className="popover-message is-error" role="alert"><bdi>{error}</bdi></div>}
            </Popover>
        </div>
    );
}
