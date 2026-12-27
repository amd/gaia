// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NotificationSettings } from '../NotificationSettings';
import { DEFAULT_ALERT_SETTINGS, useAlertSettings } from '../../../stores/notificationStore';

beforeEach(() => {
    localStorage.clear();
    useAlertSettings.setState(DEFAULT_ALERT_SETTINGS);
    window.gaiaAPI = {} as typeof window.gaiaAPI;
});

afterEach(() => { delete window.gaiaAPI; });

const group = (name: string) => screen.getByRole('radiogroup', { name });

describe('NotificationSettings', () => {
    it('turns each notification type off on its own', () => {
        render(<NotificationSettings />);
        fireEvent.click(within(group('Has a question')).getByRole('radio', { name: 'Off' }));
        expect(useAlertSettings.getState().modes).toEqual({
            needs_approval: 'banner', question: 'off', finished: 'banner', automation: 'banner',
        });
        fireEvent.click(within(group('Finished')).getByRole('radio', { name: 'Badge' }));
        expect(within(group('Finished')).getByRole('radio', { name: 'Badge' })).toHaveAttribute('aria-checked', 'true');
        expect(within(group('Needs your approval')).getByRole('radio', { name: 'Banner' })).toHaveAttribute('aria-checked', 'true');
        fireEvent.click(within(group('A reminder or other automation')).getByRole('radio', { name: 'Off' }));
        expect(useAlertSettings.getState().modes.automation).toBe('off');
    });

    it('sets sound, flash, keep-awake and the battery floor in the desktop app', () => {
        render(<NotificationSettings />);
        fireEvent.click(screen.getByRole('checkbox', { name: 'Play a sound' }));
        fireEvent.click(screen.getByRole('checkbox', { name: "Flash the taskbar when GAIA isn't focused" }));
        fireEvent.change(screen.getByLabelText('On battery, let it sleep below'), { target: { value: '30' } });
        const s = useAlertSettings.getState();
        expect([s.sound, s.flash, s.batteryFloor]).toEqual([true, false, 30]);
        fireEvent.click(screen.getByRole('checkbox', { name: 'Keep the PC awake while GAIA works' }));
        expect(useAlertSettings.getState().keepAwake).toBe(false);
        expect(screen.getByLabelText('On battery, let it sleep below')).toBeDisabled();
    });

    it('sends a test banner in the desktop app and says where to allow it', async () => {
        const show = vi.fn().mockResolvedValue(true);
        window.gaiaAPI = { notification: { show } } as unknown as typeof window.gaiaAPI;
        render(<NotificationSettings />);
        fireEvent.click(screen.getByRole('button', { name: 'Send a test banner' }));
        expect(show).toHaveBeenCalledWith({
            title: 'GAIA test banner', body: 'Banners from GAIA look like this.', sessionId: '',
        });
        expect(await screen.findByRole('status')).toHaveTextContent('System Settings › Notifications › GAIA');
    });

    it('says so when the system has no banners', async () => {
        window.gaiaAPI = { notification: { show: vi.fn().mockResolvedValue(false) } } as unknown as typeof window.gaiaAPI;
        render(<NotificationSettings />);
        fireEvent.click(screen.getByRole('button', { name: 'Send a test banner' }));
        expect(await screen.findByRole('status')).toHaveTextContent("This system can't show banners");
    });

    it('in a browser, offers the test only once banners are allowed', () => {
        delete window.gaiaAPI;
        const made = vi.fn();
        vi.stubGlobal('Notification', Object.assign(function Notification(title: string) { made(title); }, { permission: 'granted' }));
        render(<NotificationSettings />);
        fireEvent.click(screen.getByRole('button', { name: 'Send a test banner' }));
        expect(made).toHaveBeenCalledWith('GAIA test banner');
        vi.unstubAllGlobals();

        vi.stubGlobal('Notification', Object.assign(function Notification() {}, { permission: 'default', requestPermission: vi.fn() }));
        render(<NotificationSettings />);
        expect(screen.getAllByRole('button', { name: 'Send a test banner' })).toHaveLength(1);
        vi.unstubAllGlobals();
    });

    it('in a browser, asks for banner permission and omits desktop sleep controls', () => {
        delete window.gaiaAPI;
        const requestPermission = vi.fn().mockResolvedValue('granted');
        vi.stubGlobal('Notification', Object.assign(function Notification() {}, { permission: 'default', requestPermission }));
        render(<NotificationSettings />);
        fireEvent.click(screen.getByRole('button', { name: 'Allow banners in this browser' }));
        expect(requestPermission).toHaveBeenCalled();
        expect(screen.queryByRole('heading', { name: 'Keep awake' })).toBeNull();
        expect(screen.queryByText(/Keep-awake needs/)).toBeNull();
        expect(screen.queryByLabelText('On battery, let it sleep below')).toBeNull();
        vi.unstubAllGlobals();
    });
});
