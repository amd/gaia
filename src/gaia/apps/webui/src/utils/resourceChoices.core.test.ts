// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The phone's copies of the resource strip's rules must give what the desktop's store and tiles give. */

import { beforeEach, describe, expect, it } from 'vitest';
import { KIND_TEXT as DESKTOP_KIND_TEXT } from '../components/ResourceChoices';
import { buildModelTiles as desktopModelTiles, buildTiles as desktopTiles, modelStats as desktopStats } from '../components/ResourceMonitor';
import { tEn } from '../i18n/useT';
import { HARDWARE_KINDS as STORE_HARDWARE, MODEL_KINDS as STORE_MODEL, useResourceMonitorStore } from '../stores/resourceMonitorStore';
import type { ResourceUsage, TurnPerformance } from '../types';
import * as core from './resourceChoices.core';
import { buildModelTiles, buildTiles, modelStats } from './resourceTiles.core';

const GIB = 1024 ** 3;

describe('resource choices', () => {
    beforeEach(() => {
        window.localStorage.clear();
        useResourceMonitorStore.getState().reload();
    });

    it('lists the same stats as the desktop store', () => {
        expect(core.HARDWARE_KINDS).toEqual(STORE_HARDWARE);
        expect(core.MODEL_KINDS).toEqual(STORE_MODEL);
        expect(core.KIND_TEXT).toEqual(DESKTOP_KIND_TEXT);
    });

    it('moves through the same states as the desktop store', () => {
        const store = useResourceMonitorStore;
        let s = core.initialChoices();
        const apply = (patch: Partial<core.Choices> | null) => { if (patch) s = { ...s, ...patch }; };
        const same = () => {
            const d = store.getState();
            expect({ ...s }).toEqual({
                auto: d.auto, shown: d.shown, off: d.off, hintSeen: d.hintSeen, unit: d.unit,
                closed: d.closed, lastClosed: d.lastClosed, closes: d.closes, hint: d.hint,
            });
        };
        same();
        store.getState().setVisible(true);
        apply(core.showHardware(s));
        same();
        store.getState().reveal(['speed', 'network']);
        apply(core.reveal(s, ['speed', 'network'], true));
        same();
        store.getState().close('gpu');
        apply(core.close(s, 'gpu'));
        store.getState().close('speed');
        apply(core.close(s, 'speed'));
        same();
        store.getState().undoClose();
        apply(core.undoClose(s));
        store.getState().close('temp');
        apply(core.close(s, 'temp'));
        store.getState().keepHidden();
        apply(core.keepHidden(s));
        same();
        store.getState().setTile('cpu', false);
        apply(core.setTile(s, 'cpu', false));
        store.getState().setTile('gpu', true);
        apply(core.setTile(s, 'gpu', true));
        same();
        store.getState().setAuto(false);
        apply(core.setAuto(false));
        store.getState().setUnit('F');
        apply({ unit: 'F' });
        store.getState().dismissHint();
        apply(core.dismissHint());
        same();
        store.getState().resetTiles();
        apply(core.resetTiles(s, true));
        same();
    });
});

describe('resource tiles', () => {
    const usage: ResourceUsage = {
        interval_ms: 1000,
        ready: true,
        cpu: { percent: 20.4, ghz: 4.7, history: [10, 20.4] },
        memory: { used_bytes: 45 * GIB, total_bytes: 63.6 * GIB, percent: 70.8, history: [70, 70.8] },
        devices: [{ id: 'gpu', name: 'AMD Radeon', kind: 'gpu', percent: 14, memory_used_bytes: 30 * GIB, history: [12, 14] }],
        networks: [{ id: 'net_a', name: 'Ethernet 3', description: 'Realtek', kind: 'ethernet', send_bps: 0, recv_bps: 8000, send_history: [0, 0], recv_history: [4000, 8000] }],
        power: { watts: 33.54, source: 'chip', history: [30.1, null, 33.5] },
        temperature: { celsius: 64.1, level: null, throttled: true, speed_percent: 80, source: 'board', history: [60, null, 64.1] },
        on_battery: true,
        npus_error: 'no driver',
    };
    const turn = (id: number, over: Partial<TurnPerformance> = {}): TurnPerformance => ({
        message_id: id,
        created_at: '2026-11-30T10:00:00Z',
        model: 'Qwen3.6-35B-A3B-GGUF',
        time: { wall_seconds: 9.8, model_seconds: 7.6, gaia_seconds: 2.2, tool_seconds: 1.9, waiting_seconds: 0, own_seconds: 0.3 },
        first_token_seconds: 1.42,
        prefill_tokens_per_second: 812.4,
        prefill_source: 'client',
        generation_tokens_per_second: 48.6,
        model_calls: 2,
        tokens_in: 20000,
        tokens_new: 5000,
        tokens_cached: 15000,
        tokens_out: 400,
        last_prompt_tokens: 10500,
        tool_calls: 1,
        tools: [],
        loads: [{ model: 'x', seconds: 3 }],
        cost: { kind: 'local', usd: 0 },
        ...over,
    });

    it('builds the desktop tiles for the PC, in both units', () => {
        for (const unit of ['C', 'F'] as const) expect(buildTiles(tEn, usage, unit)).toEqual(desktopTiles(tEn, usage, unit));
    });

    it('builds the desktop tiles for a local and a cloud model, live and not', () => {
        const local = [turn(1), turn(2)];
        const cloud = [turn(3, { cost: { kind: 'estimate', usd: 0.0123 } }), turn(4, { cost: { kind: 'unknown', usd: null } })];
        for (const turns of [local, cloud]) {
            expect(modelStats(turns)).toEqual(desktopStats(turns));
            for (const live of [null, 33.3]) {
                expect(buildModelTiles(tEn, modelStats(turns), live)).toEqual(desktopModelTiles(tEn, desktopStats(turns), live));
            }
        }
    });
});
