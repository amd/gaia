// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings > Phones and tablets: the pairing code never outlives its window, and the section stays hidden while pairing is off. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DevicesSettings } from '../DevicesSettings';
import { useDeviceStore } from '../../../stores/deviceStore';
import { useChatStore } from '../../../stores/chatStore';
import { pairingLink } from '../../../utils/pairingLink';
import type { DeviceAccessStatus, DevicePairingOffer } from '../../../services/devicesApi';

vi.mock('qrcode', () => ({ default: { toDataURL: async () => 'data:image/png;base64,AAAA' } }));

const STATUS: DeviceAccessStatus = {
    listening: true, port: 4243, error_code: null, error_detail: null, pairing_open: false, pairing_expires_at: null,
    idle_expiry_days: 90, pending_expiry_minutes: 10, failed_redemptions: [],
};
const OFFER: DevicePairingOffer = {
    v: 1, name: 'PC', pc_id: 'pc-1', origins: ['https://192.168.1.10:4243'], pin: 'a'.repeat(64),
    invite: 'invitation', exp: Math.floor(Date.now() / 1000) + 600,
};

let replies: Record<string, { status?: number; body: unknown }>;

beforeEach(() => {
    document.documentElement.style.setProperty('--text-primary', '#111111');
    document.documentElement.style.setProperty('--bg-primary', '#FFFFFF');
    useDeviceStore.setState({ available: null, status: null, devices: [], loadError: null });
    replies = {
        'GET /devices/status': { body: STATUS },
        'GET /devices': { body: { devices: [] } },
        'POST /devices/pairing': { body: OFFER },
    };
    vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
        const key = `${init?.method ?? 'GET'} ${new URL(input, 'http://localhost').pathname.replace(/^\/api/, '')}`;
        const reply = replies[key];
        if (!reply) throw new Error(`no route for ${key}`);
        return new Response(reply.status === 204 ? null : JSON.stringify(reply.body), { status: reply.status ?? 200, headers: { 'content-type': 'application/json' } });
    }));
});

afterEach(() => vi.unstubAllGlobals());

/** Every request sent so far, as `METHOD /path`. */
function sentKeys(): string[] {
    return (fetch as ReturnType<typeof vi.fn>).mock.calls.map(([input, init]) =>
        `${(init as RequestInit | undefined)?.method ?? 'GET'} ${new URL(String(input), 'http://localhost').pathname.replace(/^\/api/, '')}`);
}

describe('DevicesSettings', () => {
    it('clears the pairing code the moment the window closes, as it does on the first pairing', async () => {
        render(<DevicesSettings />);
        replies['GET /devices/status'] = { body: { ...STATUS, pairing_open: true } };
        fireEvent.click(await screen.findByRole('button', { name: 'Pair a phone or tablet' }));
        expect(await screen.findByAltText('Pairing code for the GAIA app')).toBeInTheDocument();

        // A device paired: the backend closed the window and the PC's event stream refreshed the state.
        replies['GET /devices/status'] = { body: STATUS };
        await act(() => useDeviceStore.getState().refresh());
        await waitFor(() => expect(screen.queryByAltText('Pairing code for the GAIA app')).not.toBeInTheDocument());
    });

    it('marks pairing unavailable on a 403, which hides the section and the indicator', async () => {
        replies['GET /devices/status'] = { status: 403, body: { detail: 'Device pairing is off.' } };
        await useDeviceStore.getState().refresh();
        expect(useDeviceStore.getState()).toMatchObject({ available: false, status: null, loadError: null });
    });

    it('copies the pairing link and says so, or shows why it could not', async () => {
        const writeText = vi.fn().mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error('denied'));
        vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
        render(<DevicesSettings />);
        replies['GET /devices/status'] = { body: { ...STATUS, pairing_open: true } };
        fireEvent.click(await screen.findByRole('button', { name: 'Pair a phone or tablet' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Copy pairing link' }));
        expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument();
        expect(writeText).toHaveBeenCalledWith(pairingLink(OFFER));

        fireEvent.click(screen.getByRole('button', { name: 'Copied' }));
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't copy the link");
    });

    it('glosses the paired-at line once in Arabic, with no nested gloss', async () => {
        useChatStore.setState({ locale: 'ar' });
        const created_at = new Date(Date.now() - 60_000).toISOString();
        replies['GET /devices'] = { body: { devices: [{ id: 'd1', name: 'Phone', platform: 'ios', status: 'pending', created_at, expires_at: null }] } };
        render(<DevicesSettings />);
        await screen.findByText('Phone');
        const line = document.querySelector('.devices-row .settings-hint')!.textContent!;
        expect(line).not.toContain('((');
        expect(line.match(/iPhone/g)).toHaveLength(2);
        expect(line.match(/Paired/g)).toHaveLength(1);
        useChatStore.setState({ locale: 'en' });
    });

    it('allows a waiting device, or denies it, by its own id', async () => {
        const created_at = new Date(Date.now() - 5 * 60_000).toISOString();
        const waiting = (id: string, name: string) => ({ id, name, platform: 'android', status: 'pending', created_at, expires_at: null });
        replies['GET /devices'] = { body: { devices: [waiting('d/1', 'Pixel'), waiting('d2', 'Tablet')] } };
        replies['POST /devices/d%2F1/allow'] = { body: { ...waiting('d/1', 'Pixel'), status: 'allowed' } };
        replies['DELETE /devices/d2'] = { status: 204, body: null };
        render(<DevicesSettings />);
        expect(await screen.findByText('Waiting for your OK')).toBeInTheDocument();
        expect(screen.getAllByText('Android · Paired 5m ago')).toHaveLength(2);

        fireEvent.click(screen.getByRole('button', { name: 'Allow Pixel' }));
        await waitFor(() => expect(sentKeys()).toContain('POST /devices/d%2F1/allow'));
        fireEvent.click(await screen.findByRole('button', { name: 'Deny Tablet' }));
        await waitFor(() => expect(sentKeys()).toContain('DELETE /devices/d2'));
        expect(sentKeys()).not.toContain('DELETE /devices/d%2F1');
    });

    it('removes a paired device only after the question is answered yes', async () => {
        const last_seen_at = new Date(Date.now() - 3 * 3_600_000).toISOString();
        const device = { id: 'd1', name: 'Phone', platform: 'ios', status: 'allowed', created_at: last_seen_at, last_seen_at, expires_at: null };
        replies['GET /devices'] = { body: { devices: [device, { ...device, id: 'd2', name: 'Spare', platform: 'ipados', last_seen_at: null }] } };
        replies['DELETE /devices/d1'] = { status: 204, body: null };
        render(<DevicesSettings />);
        expect(await screen.findByText('iPhone · Last connected 3h ago')).toBeInTheDocument();
        expect(screen.getByText('iPad · Not connected yet')).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Remove Phone' }));
        expect(await screen.findByText('Remove Phone?')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        expect(screen.queryByText('Remove Phone?')).not.toBeInTheDocument();
        expect(sentKeys()).not.toContain('DELETE /devices/d1');

        fireEvent.click(screen.getByRole('button', { name: 'Remove Phone' }));
        await screen.findByText('Remove Phone?');
        fireEvent.click(screen.getByRole('button', { name: 'Remove' }));
        await waitFor(() => expect(sentKeys()).toContain('DELETE /devices/d1'));
        await waitFor(() => expect(screen.queryByText('Remove Phone?')).not.toBeInTheDocument());
    });

    it('resets pairing after a yes, and takes the open code down with it', async () => {
        replies['POST /devices/pairing/reset'] = { body: STATUS };
        render(<DevicesSettings />);
        replies['GET /devices/status'] = { body: { ...STATUS, pairing_open: true } };
        fireEvent.click(await screen.findByRole('button', { name: 'Pair a phone or tablet' }));
        await screen.findByAltText('Pairing code for the GAIA app');

        fireEvent.click(screen.getByRole('button', { name: 'Reset pairing' }));
        expect(await screen.findByText('Reset pairing for every device?')).toBeInTheDocument();
        replies['GET /devices/status'] = { body: STATUS };
        fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
        await waitFor(() => expect(sentKeys()).toContain('POST /devices/pairing/reset'));
        await waitFor(() => expect(screen.queryByAltText('Pairing code for the GAIA app')).not.toBeInTheDocument());
    });

    it('cancels an open pairing code on the PC', async () => {
        replies['DELETE /devices/pairing'] = { body: STATUS };
        render(<DevicesSettings />);
        replies['GET /devices/status'] = { body: { ...STATUS, pairing_open: true } };
        fireEvent.click(await screen.findByRole('button', { name: 'Pair a phone or tablet' }));
        await screen.findByAltText('Pairing code for the GAIA app');
        replies['GET /devices/status'] = { body: STATUS };
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        await waitFor(() => expect(sentKeys()).toContain('DELETE /devices/pairing'));
        expect(await screen.findByRole('button', { name: 'Pair a phone or tablet' })).toBeInTheDocument();
    });

    it('turns connecting off and on with the switch, and will not pair while it is off', async () => {
        const off = { ...STATUS, listening: false };
        replies['DELETE /devices/listener'] = { body: off };
        replies['POST /devices/listener'] = { body: STATUS };
        render(<DevicesSettings />);
        const toggle = await screen.findByRole('switch');
        expect(toggle).toBeChecked();

        replies['GET /devices/status'] = { body: off };
        fireEvent.click(toggle);
        await waitFor(() => expect(sentKeys()).toContain('DELETE /devices/listener'));
        await waitFor(() => expect(screen.getByRole('switch')).not.toBeChecked());
        expect(screen.getByRole('button', { name: 'Pair a phone or tablet' })).toBeDisabled();
        expect(screen.getByText('Turn on “Allow paired devices to connect” to pair a device.')).toBeInTheDocument();

        replies['GET /devices/status'] = { body: STATUS };
        fireEvent.click(screen.getByRole('switch'));
        await waitFor(() => expect(sentKeys()).toContain('POST /devices/listener'));
        await waitFor(() => expect(screen.getByRole('switch')).toBeChecked());
    });

    it('says why devices cannot connect: a taken port by number, anything else by its detail', async () => {
        replies['GET /devices/status'] = { body: { ...STATUS, listening: false, error_code: 'port_in_use' } };
        const { unmount } = render(<DevicesSettings />);
        expect(await screen.findByRole('alert')).toHaveTextContent("Port 4243 is in use by another app, so devices can't connect.");
        unmount();

        useDeviceStore.setState({ available: null, status: null, devices: [], loadError: null });
        replies['GET /devices/status'] = { body: { ...STATUS, listening: false, error_code: 'tls_failed', error_detail: 'certificate unreadable' } };
        render(<DevicesSettings />);
        expect(await screen.findByRole('alert')).toHaveTextContent("Devices can't connect: certificate unreadable");
    });

    it('shows the server\'s reason when an action fails, and when the page cannot load', async () => {
        replies['POST /devices/pairing'] = { status: 409, body: { detail: 'Pairing is already open on this PC.' } };
        const { unmount } = render(<DevicesSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Pair a phone or tablet' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Pairing is already open on this PC.');
        expect(screen.queryByAltText('Pairing code for the GAIA app')).not.toBeInTheDocument();
        unmount();

        useDeviceStore.setState({ available: null, status: null, devices: [], loadError: null });
        replies['GET /devices/status'] = { status: 500, body: { detail: 'The device list could not be read.' } };
        render(<DevicesSettings />);
        expect(await screen.findByRole('alert')).toHaveTextContent('The device list could not be read.');
    });

    it('lists failed attempts with their reason, and shows a reason it does not know as sent', async () => {
        const at = new Date(Date.now() - 2 * 86_400_000).toISOString();
        replies['GET /devices/status'] = { body: { ...STATUS, failed_redemptions: [
            { at, address: '192.168.1.77', reason: 'wrong' },
            { at, address: '192.168.1.78', reason: 'brand_new_reason' },
        ] } };
        render(<DevicesSettings />);
        expect(await screen.findByText('Failed attempts')).toBeInTheDocument();
        const rows = [...document.querySelectorAll('.devices-failed')].map((row) => row.textContent);
        expect(rows[0]).toContain('2d ago · Wrong code · from');
        expect(rows[0]).toContain('192.168.1.77');
        expect(rows[1]).toContain('brand_new_reason');
    });

    it('offers a new code once the shown one runs out unused', async () => {
        replies['POST /devices/pairing'] = { body: { ...OFFER, exp: Math.floor(Date.now() / 1000) - 1 } };
        render(<DevicesSettings />);
        replies['GET /devices/status'] = { body: { ...STATUS, pairing_open: true } };
        fireEvent.click(await screen.findByRole('button', { name: 'Pair a phone or tablet' }));
        expect(await screen.findByRole('button', { name: 'Show a new code' })).toBeInTheDocument();
        expect(screen.getByText('The code expired before a device used it.')).toBeInTheDocument();
    });

    it('says so instead of drawing a code when the theme colours are missing', async () => {
        document.documentElement.style.removeProperty('--text-primary');
        render(<DevicesSettings />);
        replies['GET /devices/status'] = { body: { ...STATUS, pairing_open: true } };
        fireEvent.click(await screen.findByRole('button', { name: 'Pair a phone or tablet' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('--text-primary/--bg-primary');
        expect(screen.queryByAltText('Pairing code for the GAIA app')).not.toBeInTheDocument();
    });
});
