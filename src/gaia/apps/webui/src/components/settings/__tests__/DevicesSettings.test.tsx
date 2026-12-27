// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings > Connectors > Phones and tablets: the pairing code never outlives its window, and the section stays hidden while pairing is off. */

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
        const copy = await screen.findByRole('button', { name: 'Copy pairing link' });
        await act(async () => { fireEvent.click(copy); });
        expect(screen.getByRole('button', { name: 'Copied' })).toBeInTheDocument();
        expect(writeText).toHaveBeenCalledWith(pairingLink(OFFER));

        await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Copied' })); });
        expect(screen.getByRole('alert')).toHaveTextContent("Couldn't copy the link");
    });

    it('turns the Tailscale route on from the PC and says why it can\'t when Tailscale is off', async () => {
        const off = { kind: 'tailnet' as const, on: false, origin: null, error_code: null };
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [off] } };
        replies['POST /devices/routes/tailnet'] = { status: 409, body: { detail: { code: 'no_tailscale_address', message: 'no address' } } };
        render(<DevicesSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Also allow from my Tailscale network' });
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [{ ...off, error_code: 'no_tailscale_address' }] } };
        fireEvent.click(toggle);
        expect(await screen.findByText("Tailscale isn't running on this PC. Start Tailscale and sign in, then turn this on again.")).toBeInTheDocument();
        expect(toggle).not.toBeChecked();

        const on = { ...off, on: true, origin: 'https://100.101.102.103:4243' };
        replies['POST /devices/routes/tailnet'] = { body: { ...STATUS, routes: [on] } };
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [on] } };
        fireEvent.click(toggle);
        await waitFor(() => expect(toggle).toBeChecked());
        expect(toggle).toHaveAccessibleDescription(/through Tailscale, at .*100\.101\.102\.103/);
    });

    it('shows the Tailscale route as on while it waits for Tailscale, and turning it off stops it', async () => {
        const off = { kind: 'tailnet' as const, on: false, wanted: false, origin: null, error_code: null };
        const waiting = { ...off, wanted: true };
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [waiting] } };
        render(<DevicesSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Also allow from my Tailscale network' });
        expect(toggle).toBeChecked();
        expect(screen.getByRole('status')).toHaveTextContent('Waiting for Tailscale on this PC. Start Tailscale, or install it');
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();

        replies['DELETE /devices/routes/tailnet'] = { body: { ...STATUS, routes: [off] } };
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [off] } };
        await act(async () => { fireEvent.click(toggle); });
        expect(sentKeys()).toContain('DELETE /devices/routes/tailnet');
        expect(sentKeys()).not.toContain('POST /devices/routes/tailnet');
        await waitFor(() => expect(toggle).not.toBeChecked());
        await waitFor(() => expect(screen.queryByText(/Waiting for Tailscale/)).not.toBeInTheDocument());
    });

    it('says an error a switch explains once, under the switch', async () => {
        const off = { kind: 'tailnet' as const, on: false, origin: null, error_code: null };
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [off] } };
        replies['POST /devices/routes/tailnet'] = { status: 409, body: { detail: { code: 'no_tailscale_address', message: 'no address' } } };
        render(<DevicesSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Also allow from my Tailscale network' });
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [{ ...off, error_code: 'no_tailscale_address' }] } };
        await act(async () => { fireEvent.click(toggle); });
        expect(screen.getByRole('alert')).toHaveTextContent("Tailscale isn't running on this PC.");
        expect(screen.queryByText('no address')).not.toBeInTheDocument();

        const on = { ...off, on: true, origin: 'https://100.101.102.103:4243' };
        replies['POST /devices/routes/tailnet'] = { body: { ...STATUS, routes: [on] } };
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [on] } };
        await act(async () => { fireEvent.click(toggle); });
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    it('says a taken port once when turning connecting on fails', async () => {
        const off = { ...STATUS, listening: false };
        replies['GET /devices/status'] = { body: off };
        replies['POST /devices/listener'] = { status: 409, body: { detail: { code: 'port_in_use', message: 'raw port message' } } };
        render(<DevicesSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Allow paired devices to connect' });
        replies['GET /devices/status'] = { body: { ...off, error_code: 'port_in_use' } };
        await act(async () => { fireEvent.click(toggle); });
        expect(screen.getByRole('alert')).toHaveTextContent('4243');
        expect(screen.queryByText('raw port message')).not.toBeInTheDocument();
    });

    it('still shows a failure no switch explains, and a refresh that fails', async () => {
        const off = { kind: 'tailnet' as const, on: false, origin: null, error_code: null };
        replies['GET /devices/status'] = { body: { ...STATUS, routes: [off] } };
        replies['POST /devices/routes/tailnet'] = { status: 500, body: { detail: 'the server broke' } };
        render(<DevicesSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Also allow from my Tailscale network' });
        await act(async () => { fireEvent.click(toggle); });
        expect(screen.getByRole('alert')).toHaveTextContent('the server broke');

        replies['POST /devices/routes/tailnet'] = { body: { ...STATUS, routes: [off] } };
        replies['GET /devices/status'] = { status: 500, body: { detail: 'could not read the status' } };
        await act(async () => { fireEvent.click(toggle); });
        expect(screen.getByRole('alert')).toHaveTextContent('could not read the status');
    });

    it('shows a listener waiting for the home network as on, with why, and turning it off stops the wait', async () => {
        const off = { ...STATUS, listening: false };
        const waiting = { ...off, waiting_for_home: true, error_code: 'no_home_network' as const, error_detail: 'This PC has no IPv4 default route.' };
        replies['GET /devices/status'] = { body: waiting };
        replies['DELETE /devices/listener'] = { body: off };
        render(<DevicesSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Allow paired devices to connect' });
        expect(toggle).toBeChecked();
        expect(screen.getByRole('status')).toHaveTextContent('Waiting for your home network…');
        expect(screen.getByRole('status')).toHaveTextContent("This PC isn't on your home network yet.");
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();

        replies['GET /devices/status'] = { body: off };
        fireEvent.click(toggle);
        await waitFor(() => expect(toggle).not.toBeChecked());
        expect(screen.queryByText('Waiting for your home network…')).not.toBeInTheDocument();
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

    const PAIRED = { id: 'd1', name: 'Pixel', platform: 'android', status: 'allowed', created_at: new Date().toISOString(), last_seen_at: null, changes_count: 2 };

    it('reads what a device changed when its section opens, and shows a kind it does not know as a generic change', async () => {
        const at = new Date(Date.now() - 5 * 60_000).toISOString();
        replies['GET /devices'] = { body: { devices: [PAIRED] } };
        replies['GET /devices/d1/changes'] = { body: { total: 2, changes: [
            { id: 'c1', kind: 'deviceRemoved', params: { device: 'Tab', device_id: 'x' }, at },
            { id: 'c2', kind: 'teleportCat', params: {}, at },
        ] } };
        render(<DevicesSettings />);
        fireEvent.click(await screen.findByText('Changes made from this device (2)'));
        await screen.findByText('teleportCat');
        const rows = Array.from(document.querySelectorAll('.devices-change'), (li) => li.textContent);
        expect(rows[0]).toMatch(/^Removed the paired device .*Tab.* · 5m ago$/);
        expect(rows[1]).toMatch(/^Changed a setting · 5m agoteleportCat$/);
        expect(screen.getByText('teleportCat')).toBeInTheDocument();
    });

    it.each([
        ['deviceRemoved', { device_id: 'x' }, /^Removed a paired device · 5m ago$/],
        ['pairingClosed', {}, /^Closed pairing to new devices · 5m ago$/],
        ['folderAdded', { folder: 'project' }, /^Gave a chat the folder .*project.* · 5m ago$/],
    ])('names the %s change from its params (%j)', async (kind, params, expected) => {
        const at = new Date(Date.now() - 5 * 60_000).toISOString();
        replies['GET /devices'] = { body: { devices: [PAIRED] } };
        replies['GET /devices/d1/changes'] = { body: { total: 1, changes: [{ id: 'c1', kind, params, at }] } };
        render(<DevicesSettings />);
        fireEvent.click(await screen.findByText('Changes made from this device (2)'));
        await waitFor(() => expect(document.querySelector('.devices-change')).not.toBeNull());
        const text = document.querySelector('.devices-change')!.textContent!;
        expect(text).toMatch(expected);
        expect(text).not.toContain('undefined');
    });

    it('mentions the changes that stay in the remove confirmation only when the device made some', async () => {
        replies['GET /devices'] = { body: { devices: [PAIRED, { ...PAIRED, id: 'd2', name: 'Tab', changes_count: 0 }] } };
        render(<DevicesSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Remove Pixel' }));
        expect(await screen.findByText(/It made 2 changes that stay after it's removed/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Remove Tab' }));
        await screen.findByText(/It can't reach GAIA on this PC anymore/);
        expect(screen.queryByText(/that stay after it's removed/)).not.toBeInTheDocument();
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
        expect(screen.queryByText(/to pair a device/)).toBeNull();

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
