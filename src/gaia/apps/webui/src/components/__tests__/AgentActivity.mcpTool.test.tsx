// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { AgentActivity, toolRowText } from '../AgentActivity';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

const LOG = Array.from({ length: 8 }, (_, i) => `Commit: abc${i}\nMessage: change ${i}`).join('\n');

function gitLog(overrides: Partial<AgentStep> = {}): AgentStep {
    return {
        id: 1, type: 'tool', label: 'Using mcp_git_git_log', tool: 'mcp_git_git_log',
        narration: 'Running mcp git git log', mcpServer: 'mcp-git', mcpServerLabel: 'Git', mcpTool: 'git_log',
        active: false, success: true, result: 'Commit: abc0 (+15 more lines)',
        mcpOutput: { text: LOG, truncated: false }, timestamp: 1,
        ...overrides,
    };
}

it('names the connector and tool on an MCP step, not "MCP tool"', () => {
    render(<AgentActivity steps={[gitLog()]} isActive={false} />);

    expect(screen.getByText('Used Git: git_log')).toBeInTheDocument();
    expect(screen.queryByText('MCP tool')).toBeNull();
    expect(screen.queryByText('Running mcp git git log')).toBeNull();
});

it('names the connector while the MCP call runs', () => {
    expect(toolRowText({ ...gitLog(), active: true, success: undefined, result: undefined }))
        .toBe('Using Git: git_log');
});

it('shows the first lines of an MCP tool\'s output and expands to all of it', () => {
    render(<AgentActivity steps={[gitLog()]} isActive={false} />);
    fireEvent.click(screen.getByRole('button', { name: /Used Git: git_log/ }));

    const output = screen.getByTestId('mcp-output');
    expect(output.textContent).toContain('Commit: abc0');
    expect(output.textContent).not.toContain('Commit: abc7');
    expect(screen.queryByText(/returned data/)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Show all 16 lines' }));

    expect(screen.getByTestId('mcp-output').textContent).toContain('Message: change 7');
});

it('keeps the old label for a saved MCP step that has no connector name', () => {
    const legacy = gitLog({ mcpServerLabel: undefined, mcpTool: undefined, narration: undefined, mcpOutput: undefined });
    render(<AgentActivity steps={[legacy]} isActive={false} />);

    expect(screen.getByText('MCP tool')).toBeInTheDocument();
});

it('renders compact thumbnails when collapsed and full thumbnails when expanded', () => {
    const withImage = gitLog({
        images: ['/api/files/uploads/tool-1-1.png', 'javascript:alert(1)'],
    });
    const { container } = render(<AgentActivity steps={[withImage]} isActive={false} />);

    const collapsedImgs = container.querySelectorAll('img.flow-step-thumb.is-compact');
    expect(collapsedImgs).toHaveLength(1);
    expect(collapsedImgs[0].getAttribute('src')).toBe('/api/files/uploads/tool-1-1.png');

    fireEvent.click(screen.getByRole('button', { name: /Used Git: git_log/ }));

    expect(container.querySelectorAll('img.flow-step-thumb.is-compact')).toHaveLength(0);
    const expandedImgs = container.querySelectorAll('img.flow-step-thumb');
    expect(expandedImgs).toHaveLength(1);
    expect(expandedImgs[0].getAttribute('src')).toBe('/api/files/uploads/tool-1-1.png');
});
