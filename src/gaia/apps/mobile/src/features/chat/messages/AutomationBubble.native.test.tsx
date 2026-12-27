// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react-native';

import type { Message } from '@/api/client.types';
import { ThemeProvider } from '@/ui';

import { AutomationBubble } from './AutomationBubble';

describe('AutomationBubble', () => {
    it('says what it is, when it was due and what it says', async () => {
        const origin = { name: 'Venue', kind: 'reminder', due_at: new Date(2026, 10, 12, 18, 5).getTime() / 1000, late: true };
        const message: Message = {
            id: 1, session_id: 's', role: 'system', content: 'Call Sam', created_at: '2026-11-13T14:05:09Z', rag_sources: null, automation: origin,
        };
        await render(<AutomationBubble message={message} origin={origin} />, { wrapper: ThemeProvider });
        expect(screen.getByText(/Reminder.*Venue.*Late: this was due.*Nov 12/)).toBeTruthy();
        expect(screen.getByText('Call Sam')).toBeTruthy();
    });
});
