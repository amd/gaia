// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useChatStore } from '../../stores/chatStore';
import { cardPositions } from '../../hooks/useCardOrder';
import { moveStarter, TryChips } from '../TryChips';
import type { StartCard } from '../../types';

afterEach(() => {
    act(() => useChatStore.getState().setLocale('en'));
});

const CARDS: StartCard[] = [
    { skill: 'document-brief', title: 'Ask about your documents', note: '2 indexed documents', prompt: 'Using my indexed documents, give me the key points and anything I should act on.', needs_input: false },
    { skill: 'research-report', title: 'Research a topic', note: 'A cited report from the web', prompt: 'Research and write a short cited report on: ', needs_input: true },
    { skill: 'coding', title: 'Work on code', note: 'In my-project', prompt: 'Look around my-project and tell me what this project does.', needs_input: false },
];

const names = () => screen.getAllByRole('button').map((b) => b.textContent);

describe('TryChips', () => {
    it('keeps tasks available, folded out of the way during attachment review', () => {
        const onPick = vi.fn();
        const { container, rerender } = render(<TryChips cards={CARDS} compact onPick={onPick} />);
        const toggle = screen.getByRole('button', { name: 'Show suggestions' });
        expect(container.querySelectorAll('.day-fan svg')).toHaveLength(3);
        expect(container.querySelector('.try-chip')).toBeNull();
        fireEvent.click(toggle);
        expect(toggle).toHaveAttribute('aria-expanded', 'true');
        expect(container.querySelectorAll('.try-chip')).toHaveLength(3);
        fireEvent.click(container.querySelector('.try-chip')!);
        expect(onPick).toHaveBeenCalledTimes(1);
        rerender(<TryChips cards={CARDS} onPick={onPick} />);
        expect(screen.queryByRole('button', { name: 'Fold suggestions' })).toBeNull();
        rerender(<TryChips cards={CARDS} compact onPick={onPick} />);
        expect(screen.getByRole('button', { name: 'Show suggestions' })).toHaveAttribute('aria-expanded', 'false');
    });

    it('uses the task to choose the print, leaving unknown tasks as text', () => {
        const { rerender } = render(<TryChips cards={CARDS} onPick={vi.fn()} />);
        const print = () => screen.getAllByRole('button')[0].querySelector('.try-print svg');
        const docs = print()!.innerHTML;
        rerender(<TryChips cards={[CARDS[1]]} onPick={vi.fn()} />);
        expect(print()!.innerHTML).not.toBe(docs);
        rerender(<TryChips cards={[{ ...CARDS[0], skill: 'future-task' }]} onPick={vi.fn()} />);
        expect(print()).toBeNull();
    });

    it('inserts at the drop position and leaves neighboring cards in order', () => {
        const original = [0, 1, 2];
        expect(moveStarter(original, 2, 0)).toEqual([2, 0, 1]);
        expect(moveStarter(original, 0, 2)).toEqual([1, 2, 0]);
        expect(moveStarter(original, 1, 1)).toEqual(original);
    });

    it('remembers surviving cards across dismiss and Undo but lets a new result take priority', () => {
        const placed = ['ski', 'climb', 'trip'];
        expect(cardPositions(['trip', 'climb', 'ski'], placed)).toEqual([2, 1, 0]);
        expect(cardPositions(['trip', 'ski'], placed)).toEqual([1, 0]);
        expect(cardPositions(['ask', 'trip', 'ski'], placed)).toEqual([0, 2, 1]);
        expect(cardPositions(['trip', 'climb', 'ski'], placed)).toEqual([2, 1, 0]);
        expect(cardPositions(['one', 'two', 'three'], placed)).toEqual([0, 1, 2]);
    });

    it('cancels a drag if a newly available task replaces the card under my pointer', () => {
        const onPick = vi.fn();
        const { rerender } = render(<TryChips onPick={onPick} />);
        const group = screen.getByRole('group');
        Object.defineProperty(group, 'clientWidth', { value: 720 });
        const chips = screen.getAllByRole('button');
        Object.defineProperty(chips[1], 'offsetLeft', { value: 240 });
        chips[0].setPointerCapture = vi.fn();
        const pointer = { pointerId: 1, button: 0, isPrimary: true };
        fireEvent.pointerDown(chips[0], { ...pointer, clientX: 20 });
        fireEvent.pointerMove(chips[0], { ...pointer, clientX: 300 });
        expect(chips[0]).toHaveClass('is-held');
        expect(chips[1].style.translate).toBe('-240px');
        rerender(<TryChips cards={CARDS} onPick={onPick} />);
        const next = screen.getAllByRole('button');
        expect(next.every(chip => !chip.style.translate)).toBe(true);
        fireEvent.pointerUp(next[1], { ...pointer, clientX: 300 });
        fireEvent.click(next[1], { detail: 1 });
        expect(onPick).not.toHaveBeenCalled();
        expect(names()).toEqual(['Ask about your documents', 'Research a topic', 'Recipe']);
        fireEvent.pointerDown(next[0], pointer);
        fireEvent.click(next[0], { detail: 1 });
        expect(onPick).toHaveBeenCalledWith(CARDS[0].prompt);
    });

    it('keeps the prompt attached when moved by keyboard', () => {
        const onPick = vi.fn();
        render(<TryChips onPick={onPick} />);
        fireEvent.keyDown(screen.getAllByRole('button')[1], { altKey: true, key: 'ArrowLeft' });
        expect(names()).toEqual(['Checklist', 'Recipe', 'Split a bill']);
        fireEvent.click(screen.getAllByRole('button')[0]);
        expect(onPick).toHaveBeenCalledWith('Packing list for a beach weekend');
    });

    it('fills the English prompt in English', () => {
        const onPick = vi.fn();
        render(<TryChips onPick={onPick} />);
        fireEvent.click(screen.getByRole('button', { name: /^Recipe:/ }));
        expect(onPick).toHaveBeenCalledWith('Give me a banana bread recipe');
    });

    it('shows three examples in one labelled group when this PC offers no tasks', () => {
        render(<TryChips cards={[]} onPick={vi.fn()} />);
        expect(screen.getByRole('group', { name: 'Things to try' })).toBeInTheDocument();
        expect(names()).toEqual(['Recipe', 'Checklist', 'Split a bill']);
    });

    it("puts this PC's first two tasks before one example, three in all", () => {
        render(<TryChips cards={CARDS} onPick={vi.fn()} />);
        expect(names()).toEqual(['Ask about your documents', 'Research a topic', 'Recipe']);
    });

    it('fills a task with the prompt as sent, even one that needs nothing typed', () => {
        const onPick = vi.fn();
        render(<TryChips cards={CARDS} onPick={onPick} />);
        fireEvent.click(screen.getByRole('button', { name: /^Ask about your documents:/ }));
        fireEvent.click(screen.getByRole('button', { name: /^Research a topic:/ }));
        expect(onPick.mock.calls).toEqual([[CARDS[0].prompt], [CARDS[1].prompt]]);
    });

    it('labels and fills every example in Arabic (#7203)', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        const onPick = vi.fn();
        render(<TryChips onPick={onPick} />);
        const chips = screen.getAllByRole('button');
        expect(chips).toHaveLength(3);
        for (const chip of chips) {
            expect(chip.textContent).toMatch(/[؀-ۿ]/);
            fireEvent.click(chip);
        }
        expect(onPick).toHaveBeenCalledTimes(3);
        for (const [prompt] of onPick.mock.calls) {
            expect(prompt).toMatch(/[؀-ۿ]/);
            expect(prompt).not.toMatch(/[A-Za-z]{2,}/);
        }
    });

    it("names this PC's tasks in Arabic", () => {
        act(() => useChatStore.getState().setLocale('ar'));
        render(<TryChips cards={CARDS} onPick={vi.fn()} />);
        const [docs, research] = names();
        expect(docs).toContain('اسأل عن مستنداتك');
        expect(research).toContain('البحث في موضوع');
    });

    it('localizes task chip prompts, tooltips, and accessible labels in pt-BR', () => {
        act(() => useChatStore.getState().setLocale('pt-BR'));
        const onPick = vi.fn();
        render(<TryChips cards={CARDS} onPick={onPick} />);
        const docs = screen.getByRole('button', { name: /^Pergunte sobre seus documentos:/ });
        const research = screen.getByRole('button', { name: /^Pesquisar um assunto:/ });
        expect(docs.getAttribute('aria-label')).toContain('Usando meus documentos indexados');
        expect(docs.getAttribute('title')).toContain('Usando meus documentos indexados');
        expect(docs.getAttribute('title')).not.toContain('Using my indexed documents');
        expect(research.getAttribute('aria-label')).toContain('Pesquise e escreva um relatório curto com fontes sobre:…');
        expect(research.getAttribute('title')).toContain('Pesquise e escreva um relatório curto com fontes sobre:…');
        fireEvent.click(docs);
        fireEvent.click(research);
        expect(onPick.mock.calls).toEqual([
            ['Usando meus documentos indexados, me dê os pontos principais e o que precisa da minha atenção.'],
            ['Pesquise e escreva um relatório curto com fontes sobre: '],
        ]);
    });

    it('localizes task chip prompts in Arabic without English brackets', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        const onPick = vi.fn();
        render(<TryChips cards={CARDS} onPick={onPick} />);
        const [docs, research] = screen.getAllByRole('button');
        fireEvent.click(docs);
        fireEvent.click(research);
        expect(onPick).toHaveBeenCalledTimes(2);
        for (const [prompt] of onPick.mock.calls) {
            expect(prompt).toMatch(/[؀-ۿ]/);
            expect(prompt).not.toMatch(/[A-Za-z]{2,}/);
            expect(prompt).not.toContain('(');
        }
    });
});
