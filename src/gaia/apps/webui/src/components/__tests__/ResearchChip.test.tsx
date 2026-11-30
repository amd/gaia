// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { readSkillsForResearch, researchNeedsSkills, ResearchChip, withResearch } from '../ResearchChip';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { NEW_CHAT_RESEARCH, researchOn, useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { forgetInstalledSkills } from '../../utils/installedSkills';

vi.mock('../../services/api', () => ({ listSkills: vi.fn() }));
const listSkills = vi.mocked(api.listSkills);

beforeEach(() => {
    useActiveAgentStore.setState({ current: null });
    useChatStore.setState({ research: {}, localOnly: false, locale: 'en' });
    forgetInstalledSkills();
    listSkills.mockReset();
    listSkills.mockResolvedValue({ skills: [{ name: 'docx' }] as Awaited<ReturnType<typeof api.listSkills>>['skills'], invalid: {} });
});

describe('ResearchChip and skill commands', () => {
    it('sends an installed skill command as typed while research mode is on', async () => {
        render(<ResearchChip sessionId={null} />);
        await userEvent.click(screen.getByRole('button', { name: 'Research' }));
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
    it('toggles research mode and says what it does either way', async () => {
        render(<ResearchChip sessionId={null} />);
        const chip = screen.getByRole('button', { name: 'Research' });
        expect(chip).toHaveAttribute('aria-pressed', 'false');
        expect(chip).toHaveAttribute('title', expect.stringMatching(/start a message with \/research/));

        await userEvent.click(chip);
        expect(chip).toHaveAttribute('aria-pressed', 'true');
        expect(chip).toHaveClass('is-on');
        expect(chip).toHaveAttribute('title', expect.stringMatching(/Click to turn it off/));
        expect(researchOn(useChatStore.getState(), null)).toBe(true);

        await userEvent.click(chip);
        expect(researchOn(useChatStore.getState(), null)).toBe(false);
    });

    it('switches only its own chat', async () => {
        render(
            <>
                <ResearchChip sessionId="a" />
                <ResearchChip sessionId="b" />
            </>,
        );
        const [a, b] = screen.getAllByRole('button', { name: 'Research' });
        await userEvent.click(a);
        expect(a).toHaveAttribute('aria-pressed', 'true');
        expect(b).toHaveAttribute('aria-pressed', 'false');
        const state = useChatStore.getState();
        expect([researchOn(state, 'a'), researchOn(state, 'b'), researchOn(state, null)]).toEqual([true, false, false]);
    });

    it('cannot be switched while disabled', async () => {
        render(<ResearchChip sessionId={null} disabled />);
        const chip = screen.getByRole('button', { name: 'Research' });
        expect(chip).toBeDisabled();
        await userEvent.click(chip);
        expect(researchOn(useChatStore.getState(), null)).toBe(false);
    });
});

describe('ResearchChip in a chat', () => {
    it('drops its label when compact but keeps its name and tooltip', () => {
        render(<ResearchChip sessionId="a" compact />);
        const chip = screen.getByRole('button', { name: 'Research' });
        expect(chip.querySelector('.composer-chip-label')).toBeNull();
        expect(chip).toHaveAttribute('title', expect.stringMatching(/Research a topic/));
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

        render(<ResearchChip sessionId={null} />);
        const chip = screen.getByRole('button', { name: 'Research' });
        expect(chip).toBeInTheDocument();
        expect(chip).toHaveAttribute('aria-pressed', 'true');
        await waitFor(() => expect(listSkills).toHaveBeenCalled());
        expect(withResearch('best coffee roasters', null)).toBe('/research best coffee roasters');
        expect(researchNeedsSkills('/docx draft a memo', null)).toBe(false);
        forgetInstalledSkills();
        expect(researchNeedsSkills('/docx draft a memo', null)).toBe(true);
    });

    it('renders the chip when Full-featured is active', () => {
        useActiveAgentStore.setState({ current: 'gaiapy' });
        render(<ResearchChip sessionId={null} />);
        expect(screen.getByRole('button', { name: 'Research' })).toBeInTheDocument();
    });

    it('disables Research with a localized tooltip and clears active mode when Local only turns on', async () => {
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true, s1: true } });
        const { rerender } = render(<ResearchChip sessionId={null} localOnly={false} />);
        const chip = screen.getByRole('button', { name: 'Research' });
        expect(chip).toBeEnabled();
        expect(chip).toHaveAttribute('aria-pressed', 'true');

        rerender(<ResearchChip sessionId={null} localOnly />);
        expect(chip).toBeDisabled();
        expect(chip).toHaveAttribute('aria-pressed', 'false');
        expect(chip).toHaveAttribute('title', expect.stringMatching(/Local only/));
        expect(researchOn(useChatStore.getState(), null)).toBe(false);

        useChatStore.getState().setLocalOnly(true);
        expect(researchOn(useChatStore.getState(), 's1')).toBe(false);
        useChatStore.getState().setResearch(null, true);
        expect(researchOn(useChatStore.getState(), null)).toBe(false);

        useChatStore.setState({ locale: 'ar' });
        rerender(<ResearchChip sessionId={null} localOnly />);
        expect(screen.getByRole('button', { name: /Research/ })).toHaveAttribute('title', expect.stringMatching(/محلي فقط/));
    });
});
