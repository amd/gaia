// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { translator } from '../../i18n/translator';
import { useNotificationStore } from '../../stores/notificationStore';
import { permissionPromptText } from '../../utils/permissionPrompts.core';
import { permissionRequestNotification } from '../../utils/toolEvents.core';
import { PermissionPrompt } from '../PermissionPrompt';

const summary = 'The MCP server h is asking you this, in its own words (not GAIA’s):\n    Delete report.txt?';

function card(locale: string) {
    return permissionRequestNotification({
        type: 'permission_request', tool: 'connector_question', confirm_id: 'q-1',
        tool_label: 'answering a question from an MCP server', summary,
        args: { server: 'h', message: 'Delete report.txt?', confirms: ['approve: Allow this one call'] },
    }, 'chat-1', [], translator(locale));
}

afterEach(() => useNotificationStore.setState({ notifications: [] }));

it.each(['en', 'de', 'es-419', 'pt-BR', 'ar'])('localizes both connector headings in %s', (locale) => {
    const n = card(locale);
    const t = translator(locale);
    expect(n.title).toBe(t('prompt.title.connectorQuestion'));
    expect(n.message).toBe(summary);
    expect(permissionPromptText(n, t)).toEqual({ heading: n.title, question: summary });
    if (locale !== 'en') expect(n.title).not.toBe(card('en').title);
});

it('shows the server question and a one-time decision', () => {
    useNotificationStore.getState().addNotification(card('en'));
    render(<PermissionPrompt sessionId="chat-1" />);
    expect(screen.getByText(/Allow this request from an MCP server/)).toBeTruthy();
    expect(screen.getByText(/Delete report.txt/)).toBeTruthy();
    expect(screen.queryByText(/always allow/i)).toBeNull();
});
