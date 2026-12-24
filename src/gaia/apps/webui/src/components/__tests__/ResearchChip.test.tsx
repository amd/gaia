// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { readSkillsForResearch, researchNeedsSkills, ResearchChip, useResearchItem, withResearch } from '../ResearchChip';
import { AddMenu } from '../AddMenu';
import { addMenuRow, pickFromAddMenu } from '../../test/addMenu';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { NEW_CHAT_RESEARCH, researchOn, useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { forgetInstalledSkills } from '../../utils/installedSkills';

vi.mock('../../services/api', () => ({ listSkills: vi.fn() }));
const listSkills = vi.mocked(api.listSkills);

/** The plus menu with its Research row, and the chip it puts in the box. */
function Research({ sessionId, disabled }: { sessionId: string | null; disabled?: boolean }) {
    const item = useResearchItem(sessionId, disabled);
    return (
        <>
            <AddMenu groups={[[item]]} onPicked={() => {}} />
            <ResearchChip sessionId={sessionId} disabled={disabled} />
        </>
    );
}

beforeEach(() => {
    useActiveAgentStore.setState({ current: null });
    useChatStore.setState({ research: {} });
    forgetInstalledSkills();
    listSkills.mockReset();
    listSkills.mockResolvedValue({ skills: [{ name: 'docx' }] as Awaited<ReturnType<typeof api.listSkills>>['skills'], invalid: {} });
});

describe('ResearchChip and skill commands', () => {
    it('sends an installed skill command as typed while research mode is on', async () => {
        render(<Research sessionId={null} />);
        await pickFromAddMenu('Research');
        await waitFor(() => expect(withResearch('/docx draft a memo', null)).toBe('/docx draft a memo'));
        expect(listSkills).toHaveBeenCalled();
        expect(withResearch('draft a memo', null)).toBe('/research draft a memo');
        expect(withResearch('/pptx a deck', null)).toBe('/research /pptx a deck');
    });

    it('reads the skills before a /name message sent ahead of the list', async () => {
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true } });
        await readSkillsForResearch('/Docx draft a memo', null);
        expect(listSkills).toHaveBeenCalledTimes(1);
        expect(withResearch('/Docx draft a memo', null)).toBe('/docx draft a memo');
        await readSkillsForResearch('/docx again', null);
        await readSkillsForResearch('plain question', null);
        expect(listSkills).toHaveBeenCalledTimes(1);
    });

    it('reads nothing for plain text or while research mode is off', async () => {
        await readSkillsForResearch('/docx draft a memo', null);
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true } });
        await readSkillsForResearch('what is RISC-V', null);
        expect(listSkills).not.toHaveBeenCalled();
    });

    it('rejects when the skills cannot be read, and asks again next time', async () => {
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true } });
        listSkills.mockRejectedValueOnce(new Error('GAIA is not running'));
        await expect(readSkillsForResearch('/docx draft a memo', null)).rejects.toThrow('GAIA is not running');
        await readSkillsForResearch('/docx draft a memo', null);
        expect(withResearch('/docx draft a memo', null)).toBe('/docx draft a memo');
    });
});

describe('ResearchChip', () => {
    it('turns on from the plus menu, shows as a chip, and turns off there', async () => {
        render(<Research sessionId={null} />);
        const row = await addMenuRow('Research');
        expect(row).toHaveAttribute('aria-pressed', 'false');
        expect(row).toHaveAttribute('title', expect.stringMatching(/start a message with \/research/));
        await userEvent.click(row);
        expect(researchOn(useChatStore.getState(), null)).toBe(true);

        // The menu has closed, so this is the chip.
        const chip = screen.getByRole('button', { name: 'Research' });
        expect(chip).toHaveAttribute('aria-pressed', 'true');
        expect(chip).toHaveClass('is-on');
        expect(chip).toHaveTextContent('Research');
        expect(chip).toHaveAttribute('title', expect.stringMatching(/Click to turn it off/));
        await userEvent.click(chip);
        expect(researchOn(useChatStore.getState(), null)).toBe(false);
        expect(screen.queryByRole('button', { name: 'Research' })).not.toBeInTheDocument();
    });

    it('turns off from the plus menu too', async () => {
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true } });
        render(<Research sessionId={null} />);
        const row = await addMenuRow('Research');
        expect(row).toHaveAttribute('aria-pressed', 'true');
        await userEvent.click(row);
        expect(researchOn(useChatStore.getState(), null)).toBe(false);
    });

    it('switches only its own chat', async () => {
        render(<><Research sessionId="a" /><ResearchChip sessionId="b" /></>);
        await pickFromAddMenu('Research');
        expect(screen.getAllByRole('button', { name: 'Research' })).toHaveLength(1);
        const state = useChatStore.getState();
        expect([researchOn(state, 'a'), researchOn(state, 'b'), researchOn(state, null)]).toEqual([true, false, false]);
    });

    it('cannot be switched while disabled', async () => {
        render(<Research sessionId={null} disabled />);
        const row = await addMenuRow('Research');
        expect(row).toBeDisabled();
        await userEvent.click(row);
        expect(researchOn(useChatStore.getState(), null)).toBe(false);
    });
});

describe('a new chat takes the Research choice', () => {
    it('when its first message went out as a research turn', () => {
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true } });
        useChatStore.getState().adoptDraftResearch('s1', '/research the EU AI Act');
        const state = useChatStore.getState();
        expect([researchOn(state, 's1'), researchOn(state, null)]).toEqual([true, false]);
    });

    it('not when the chat started from somewhere else with a plain message', () => {
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true } });
        useChatStore.getState().adoptDraftResearch('s2', 'Summarise this file');
        const state = useChatStore.getState();
        expect([researchOn(state, 's2'), researchOn(state, null)]).toEqual([false, true]);
    });
});

describe('ResearchChip on gaiacpp', () => {
    it('renders the chip and prepends /research when gaiacpp is active', async () => {
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true } });
        useActiveAgentStore.setState({ current: 'gaiacpp' });

        render(<Research sessionId={null} />);
        const chip = screen.getByRole('button', { name: 'Research' });
        expect(chip).toBeInTheDocument();
        expect(chip).toHaveAttribute('aria-pressed', 'true');
        await waitFor(() => expect(listSkills).toHaveBeenCalled());
        expect(withResearch('best coffee roasters', null)).toBe('/research best coffee roasters');
        expect(researchNeedsSkills('/docx draft a memo', null)).toBe(false);
        forgetInstalledSkills();
        expect(researchNeedsSkills('/docx draft a memo', null)).toBe(true);
    });

    it('is offered when Full-featured is active', async () => {
        useActiveAgentStore.setState({ current: 'gaiapy' });
        render(<Research sessionId={null} />);
        expect(await addMenuRow('Research')).toBeEnabled();
    });
});
