// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as accountsApi from '../../../services/accountsApi';
import { ApiError } from '../../../services/api';
import { useAccountStore } from '../../../stores/accountStore';
import { tEn } from '../../../i18n/useT';
import type { AccountSummary, CurrentAccount } from '../../../types/accounts';
import { AccountSwitcher } from '../AccountSwitcher';
import { AccountLockScreen } from '../AccountLockScreen';
import { AccountGate, noticesFor } from '../AccountGate';

const ALEX: AccountSummary = {
    id: 'admin00001', name: 'Alex', color: '#1c7ed6', role: 'admin', has_lock: true, order: 0, last_used_at: null,
};
const SAM: AccountSummary = {
    id: 'guest00001', name: 'Sam', color: '#2b8a3e', role: 'guest', has_lock: false, order: 1, last_used_at: null,
    status: { running: true, busy: true, needs_approval: 1, reminders: 0 },
};
const ME: CurrentAccount = {
    ...ALEX,
    locked: false,
    idle_lock_minutes: 15,
    pin_reset_notice: false,
    lock_kind: 'pin',
    restrictions: { full_access: true, internet: true, cloud_models: true, connectors: true, skill_installs: true },
    has_guests: true,
    welcome_pending: false,
    legacy_keyring: true,
    ui_preferences: {},
};

function seed(accounts: AccountSummary[], me: CurrentAccount = ME) {
    useAccountStore.setState({
        enabled: true, me, accounts, isAdmin: me.role === 'admin', colors: [], locked: me.locked,
        switcherOpen: false, switchingTo: null, switchError: null,
    });
}

afterEach(() => {
    vi.restoreAllMocks();
    useAccountStore.setState({ enabled: false, me: null, accounts: [], switcherOpen: false, switchingTo: null, switchError: null });
});

describe('the account switcher', () => {
    it('is not there with a single account, so nothing changes for one person', () => {
        seed([ALEX]);
        const { container } = render(<AccountSwitcher collapsed={false} />);
        expect(container).toBeEmptyDOMElement();
    });

    it('names the open account and lists every account with what it needs', () => {
        seed([ALEX, SAM]);
        render(<AccountSwitcher collapsed={false} />);
        fireEvent.click(screen.getByRole('button', { name: 'Alex: switch account' }));
        const menu = screen.getByRole('menu', { name: 'Accounts' });
        expect(menu).toHaveTextContent('Alex');
        expect(menu).toHaveTextContent('Open now');
        expect(menu).toHaveTextContent('Sam');
        expect(menu).toHaveTextContent('Still answering · Needs your approval');
        expect(menu).toHaveTextContent('Add account');
    });

    it('opens an account by its number', async () => {
        seed([ALEX, SAM]);
        const switchTo = vi.fn(async () => {});
        useAccountStore.setState({ switchTo });
        render(<AccountSwitcher collapsed={false} />);
        fireEvent.click(screen.getByRole('button', { name: 'Alex: switch account' }));
        fireEvent.keyDown(screen.getByRole('menu', { name: 'Accounts' }), { key: '2' });
        expect(switchTo).toHaveBeenCalledWith('guest00001');
    });

    it('offers guests their own account, not management', () => {
        seed([ALEX, SAM], { ...ME, ...SAM, role: 'guest', id: SAM.id, name: 'Sam' } as CurrentAccount);
        render(<AccountSwitcher collapsed={false} />);
        fireEvent.click(screen.getByRole('button', { name: 'Sam: switch account' }));
        const menu = screen.getByRole('menu', { name: 'Accounts' });
        expect(menu).not.toHaveTextContent('Add account');
        expect(menu).toHaveTextContent('My account');
    });
});

describe('the lock screen', () => {
    beforeEach(() => seed([ALEX, SAM], { ...ME, locked: true }));

    it('says a wrong PIN plainly and stays locked', async () => {
        vi.spyOn(accountsApi, 'unlockAccount').mockRejectedValue(new ApiError('no', 403, 'no', null));
        render(<AccountLockScreen />);
        fireEvent.change(screen.getByLabelText('PIN'), { target: { value: '0000' } });
        fireEvent.click(screen.getByRole('button', { name: 'Unlock' }));
        expect(await screen.findByRole('alert')).toHaveTextContent("That PIN or passphrase isn't right.");
        expect(useAccountStore.getState().locked).toBe(true);
    });

    it('opens with the right PIN', async () => {
        vi.spyOn(accountsApi, 'unlockAccount').mockResolvedValue({ ...ME, locked: false });
        render(<AccountLockScreen />);
        fireEvent.change(screen.getByLabelText('PIN'), { target: { value: '1234' } });
        await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Unlock' })); });
        await waitFor(() => expect(useAccountStore.getState().locked).toBe(false));
    });

    it('shows only names and avatars of the other accounts', () => {
        render(<AccountLockScreen />);
        fireEvent.click(screen.getByRole('button', { name: 'Switch account' }));
        expect(screen.getByRole('button', { name: /Sam/ })).toBeInTheDocument();
        expect(screen.queryByText('Still answering')).toBeNull();
    });
});

describe('notices from other accounts', () => {
    it('name the account and nothing else', () => {
        const before = [ALEX, SAM];
        const after = [ALEX, { ...SAM, status: { running: true, busy: false, needs_approval: 2, reminders: 1 } }];
        expect(noticesFor(tEn, before, after, ALEX.id).map((n) => n.text)).toEqual([
            'Sam finished a reply',
            'Sam needs your approval',
            'Sam has a reminder',
        ]);
    });

    it('say nothing about the open account', () => {
        expect(noticesFor(tEn, [ALEX], [{ ...ALEX, status: SAM.status }], ALEX.id)).toEqual([]);
    });
});

describe('the account gate', () => {
    it('shows the app at once in a window that found no account', () => {
        // Accounts are still being read: a PC without them must not wait on that.
        vi.spyOn(accountsApi, 'listAccounts').mockReturnValue(new Promise(() => {}));
        render(<AccountGate><p>the app</p></AccountGate>);
        expect(screen.getByText('the app')).toBeInTheDocument();
    });

    it('shows the lock screen once it hears the account is locked', async () => {
        vi.spyOn(accountsApi, 'listAccounts').mockResolvedValue({ enabled: true, current_id: ALEX.id, accounts: [ALEX, SAM] });
        vi.spyOn(accountsApi, 'getCurrentAccount').mockResolvedValue({ ...ME, locked: true });
        render(<AccountGate><p>the app</p></AccountGate>);
        expect(await screen.findByRole('main', { name: /locked/i })).toBeInTheDocument();
        expect(screen.queryByText('the app')).not.toBeInTheDocument();
    });
});
