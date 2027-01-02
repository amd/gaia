// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { useWorkStore } from '../../stores/workStore';
import type { WorkDesk } from '../../types/api.gen';
import { UnsavedNotice } from '../UnsavedNotice';
import { useQuickLine } from '../quickLine';
import { newTask } from '../taskModel';

vi.mock('../../services/api', () => ({ apiFetch: vi.fn() }));
const task = newTask('Buy milk', 'my-tasks', null);
const desk: WorkDesk = { revision: 1, mode: 'personal', projects: [], tasks: [], watches: [], choices: [], dismissed: [] };

beforeEach(() => {
    useWorkStore.setState({ ...useWorkStore.getInitialState(), desk });
    useQuickLine.setState({ ...useQuickLine.getInitialState(), unsaved: [{ id: task.id, title: task.title, project_id: 'my-tasks', task }] }, true);
});

it('says outside My work that a task was not saved, without naming it, and goes there', () => {
    render(<UnsavedNotice />);
    expect(screen.getByRole('alert')).toHaveTextContent('wasn\u2019t saved');
    expect(document.body.textContent).not.toContain('Buy milk');
    fireEvent.click(screen.getByRole('button'));
    expect(useWorkStore.getState().request).toEqual({ tab: 'tasks' });
    expect(screen.queryByRole('alert')).toBeNull();
});

it('stays quiet once the task is on the list', () => {
    useWorkStore.setState({ desk: { ...desk, tasks: [task] } });
    render(<UnsavedNotice />);
    expect(screen.queryByRole('alert')).toBeNull();
});
