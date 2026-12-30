// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The chat's resource strip: what it shows, how it polls, how it fails, and which stats it shows. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
    GRAPH_SLOTS,
    ResourceMonitor,
    Sparkline,
    activeHardware,
    buildModelTiles,
    fillGaps,
    lastAnswerPlace,
    formatRate,
    formatTemp,
    formatWatts,
    modelStats,
    placeDevices,
    rateScale,
    rateUnit,
    activeModelKinds,
} from '../ResourceMonitor';
import { RETRY_MS } from '../../hooks/useResourceUsage';
import { tEn } from '../../i18n/useT';
import { tileVisible, useResourceMonitorStore } from '../../stores/resourceMonitorStore';
import { LIVE_FRESH_MS, liveRate, useLiveSpeedStore } from '../../stores/liveSpeedStore';
import type { ChatPerformance, Message, ResourceUsage, TurnPerformance } from '../../types';
import STRIP_CSS from '../ResourceMonitor.css?raw';

const GIB = 1024 ** 3;

const USAGE: ResourceUsage = {
    interval_ms: 1000,
    ready: true,
    cpu: { percent: 20.4, ghz: 4.7, history: [10, 20.4] },
    memory: { used_bytes: 45 * GIB, total_bytes: 63.6 * GIB, percent: 70.8, history: [70, 70.8] },
    devices: [
        { id: 'gpu', name: 'AMD Radeon(TM) 8060S Graphics', kind: 'gpu', percent: 14, memory_used_bytes: 30 * GIB, history: [12, 14] },
        { id: 'npu', name: 'NPU Compute Accelerator Device', kind: 'npu', percent: 0, memory_used_bytes: null, history: [0, 0] },
    ],
    networks: [
        { id: 'net_a', name: 'Ethernet 3', description: 'Realtek Gaming 2.5GbE', kind: 'ethernet', send_bps: 0, recv_bps: 8000, send_history: [0, 0], recv_history: [4000, 8000] },
    ],
    power: { watts: 33.54, source: 'chip', history: [30.1, null, 33.5] },
    temperature: { celsius: 64.1, level: null, throttled: false, speed_percent: 100, source: 'board', history: [60, 64.1] },
    on_battery: null,
};

let responses: Array<() => Response>;
let chatPerformance: ChatPerformance | null = null;
const fetchMock = vi.fn(async (input: string) => {
    const path = new URL(input, 'http://localhost').pathname;
    if (path.startsWith('/api/chat/performance/')) {
        if (!chatPerformance) throw new Error(`unexpected ${path}`);
        return json(chatPerformance)();
    }
    expect(path).toBe('/api/system/resources');
    const next = responses.length > 1 ? responses.shift()! : responses[0];
    return next();
});

/** How many times the strip polled this PC's usage. */
function usagePolls(): number {
    return fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/system/resources')).length;
}

function json(body: unknown, status = 200): () => Response {
    return () => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

/** A fresh profile that turned the strip on with the pulse button: every hardware stat shows. */
function stripTurnedOn(): void {
    window.localStorage.clear();
    useResourceMonitorStore.getState().reload();
    useResourceMonitorStore.getState().setVisible(true);
}

beforeEach(() => {
    responses = [json(USAGE)];
    chatPerformance = null;
    useLiveSpeedStore.setState({ reading: null });
    fetchMock.mockClear();
    vi.stubGlobal('fetch', fetchMock);
    stripTurnedOn();
});

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    window.localStorage.clear();
    useResourceMonitorStore.getState().reload();
});

function tile(label: string): HTMLElement {
    const el = screen.getByText((_, node) => node?.matches('.resource-label') === true && node.firstChild?.textContent === label).closest('li');
    if (!el) throw new Error(`no tile ${label}`);
    return el;
}

/** What a tile shows, without its hover tip or its hidden device name. */
function reading(el: HTMLElement): string {
    return [...el.querySelectorAll('.resource-label > bdi, .resource-value, .resource-detail')].map((n) => n.textContent).join(' ');
}

function tip(el: HTMLElement): string {
    return [...el.querySelectorAll('.resource-tip > span')].map((n) => n.textContent).join('\n');
}

async function stripReady(): Promise<HTMLElement> {
    const region = await screen.findByRole('region', { name: 'Resource usage on this PC' });
    await waitFor(() => expect(region.querySelector('.kind-cpu')).not.toBeNull());
    return region;
}

describe('ResourceMonitor', () => {
    const cpuHeat: ResourceUsage = {
        ...USAGE,
        cpu: { ...USAGE.cpu!, history: [20, 20.4] },
        temperature: { ...USAGE.temperature!, source: 'cpu', throttled: null, speed_percent: null },
    };

    it('reveals a busy CPU’s temperature without throttle counters after a local answer', async () => {
        window.localStorage.clear();
        useResourceMonitorStore.getState().reload();
        useResourceMonitorStore.getState().openForLocalAnswer(['speed']);
        responses = [json(cpuHeat)];
        render(<ResourceMonitor onClose={() => {}} />);
        await waitFor(() => expect(reading(tile('Temp'))).toBe('Temp 64 °C'));
        fireEvent.click(screen.getByRole('button', { name: 'Choose stats' }));
        const chooser = await screen.findByRole('dialog', { name: 'Choose stats' });
        const temp = within(chooser).getByRole('checkbox', { name: 'Temp' });
        expect(temp).toBeChecked();
        fireEvent.click(temp);
        expect(document.querySelector('.kind-temp')).toBeNull();
        useResourceMonitorStore.getState().reveal(activeHardware(cpuHeat));
        expect(temp).not.toBeChecked();
    });

    it('reveals a board reading under sustained load when the PC cannot report throttling', () => {
        const board = { ...USAGE.temperature!, throttled: null, speed_percent: null };
        expect(activeHardware({ ...cpuHeat, temperature: board })).toEqual(['temp']);
        expect(activeHardware({ ...USAGE, temperature: board })).toEqual([]);
        expect(activeHardware({ ...cpuHeat, temperature: { ...board, celsius: null } })).toEqual([]);
        expect(activeHardware({ ...cpuHeat, temperature: { ...board, throttled: false } })).toEqual([]);
    });

    it('requires sustained CPU activity and a reading unless throttling is reported', () => {
        expect(activeHardware({ ...cpuHeat, cpu: USAGE.cpu })).toEqual([]);
        expect(activeHardware({ ...cpuHeat, cpu: null })).toEqual([]);
        expect(activeHardware({ ...cpuHeat, temperature: null })).toEqual([]);
        expect(activeHardware({ ...cpuHeat, temperature: { ...cpuHeat.temperature!, throttled: false } })).toEqual(['temp']);
    });

    it('shows one number per tile, in the order CPU, GPU, NPU, memory, network, power, temperature', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        const region = await stripReady();
        const kinds = [...region.querySelectorAll('li')].map((li) => li.getAttribute('data-kind'));
        expect(kinds).toEqual(['cpu', 'gpu', 'npu', 'memory', 'network', 'power', 'temp']);

        expect(reading(tile('CPU'))).toBe('CPU 20%');
        expect(reading(tile('GPU'))).toBe('GPU 14%');
        expect(reading(tile('NPU'))).toBe('NPU 0%');
        expect(reading(tile('Memory'))).toBe('Memory 71%');
        expect(reading(tile('Ethernet'))).toBe('Ethernet ↑ 0 ↓ 8.0 Kbps');
        expect(reading(tile('Power'))).toBe('Power 34 W');
        expect(reading(tile('Temp'))).toBe('Temp 64 °C');
    });

    it('moves the details into each tile’s hover tip', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(tip(tile('CPU'))).toBe('CPU · 20% · 4.70 GHz');
        // Bytes are shown in binary GB, as Task Manager shows them: 45 GiB stays 45.0 GB.
        expect(tip(tile('Memory'))).toBe('Memory · 45.0/63.6 GB in use (71%)');
        expect(tip(tile('GPU'))).toBe('AMD Radeon(TM) 8060S Graphics · 14% · 30.0 GB in use');
        expect(tip(tile('Ethernet'))).toBe('Ethernet 3 · Realtek Gaming 2.5GbE\nSend 0 Kbps\nReceive 8.0 Kbps');
        expect(tip(tile('Power'))).toMatch(/^Chip power: .*Lower than power at the wall\.$/);
        expect(tip(tile('Temp'))).toBe(
            "The system's thermal zone, a board sensor. It reads lower than the processor's own core temperature.\nNot slowing down.",
        );
        // Each tile's ✕ is described by its tip, so a keyboard user hears it too.
        const x = within(tile('Temp')).getByRole('button', { name: 'Hide Temp' });
        expect(document.getElementById(x.getAttribute('aria-describedby')!)).toHaveAttribute('role', 'tooltip');
    });

    it('says when the PC is slowing down to cool off, in the warning colour', async () => {
        responses = [json({ ...USAGE, temperature: { ...USAGE.temperature!, celsius: 97.2, throttled: true, speed_percent: 62 } })];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(reading(tile('Temp'))).toBe('Temp 97 °C slowing');
        expect(tile('Temp')).toHaveClass('is-warn');
        expect(tip(tile('Temp'))).toContain('Slowing down to cool off: running at 62% of full speed.');
    });

    it('shows temperatures in Fahrenheit when chosen', async () => {
        useResourceMonitorStore.getState().setUnit('F');
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(reading(tile('Temp'))).toBe('Temp 147 °F');
    });

    it('gives macOS a heat level rather than degrees', async () => {
        responses = [json({ ...USAGE, temperature: { celsius: null, level: 'serious', throttled: true, speed_percent: null, source: 'system', history: [0, 2] } })];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(reading(tile('Temp'))).toBe('Temp Serious slowing');
        expect(tip(tile('Temp'))).toContain('macOS reports a heat level rather than degrees.');
    });

    it('says when a laptop is on battery, and shows no power or temperature where there is no reading', async () => {
        responses = [json({ ...USAGE, power: { watts: 14.2, source: 'battery', history: [14.2] }, temperature: null, on_battery: true })];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(reading(tile('Power'))).toBe('Power 14 W on battery');
        expect(tip(tile('Power'))).toContain('Running on battery.');
        expect(document.querySelector('.kind-temp')).toBeNull();
    });

    it('draws network receive as the filled line and send dashed', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        const spark = tile('Ethernet').querySelector('svg')!;
        expect(spark.querySelectorAll('.resource-spark-line')).toHaveLength(2);
        expect(spark.querySelector('.resource-spark-line.is-dashed')).not.toBeNull();
    });

    it('names each GPU and NPU for screen readers, not only in a hover tooltip', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        const name = await screen.findByText('(AMD Radeon(TM) 8060S Graphics)');
        expect(name).toHaveClass('resource-sr-only');
        expect(tile('CPU').querySelector('.resource-sr-only')).toBeNull();
    });

    it('announces a failure as a status, never the live numbers', async () => {
        responses = [json({ detail: 'boom' }, 503)];
        render(<ResourceMonitor onClose={() => {}} />);
        expect(await screen.findByRole('status')).toHaveTextContent("Can't read this PC's usage. Trying again…");
        expect(document.querySelector('[aria-live]')).toBeNull();
    });

    it('keeps numbers with units left-to-right so an RTL layout cannot reverse them', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        for (const el of document.querySelectorAll('.resource-value, .resource-detail')) {
            expect(el.tagName).toBe('BDI');
            expect(el).toHaveAttribute('dir', 'ltr');
        }
    });

    it('sets every reading in even-width digits inside a fixed-width column, so tiles never shift', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        for (const el of document.querySelectorAll('.resource-value, .resource-detail')) {
            expect(el.parentElement).toHaveClass('resource-reading');
            expect(el.closest('.resource-text')).not.toBeNull();
            expect(el.closest('li')!.className).toMatch(/\bkind-\w+/);
        }
        const rule = (selector: string) => STRIP_CSS.match(new RegExp(`(^|\\n)${selector.replace(/[.]/g, '\\.')}\\s*\\{([^}]*)\\}`))?.[2] ?? '';
        expect(rule('.resource-reading')).toMatch(/font-variant-numeric:\s*tabular-nums/);
        // "↑ 99.9 ↓ 99.9 Mbps" needs ~9.9em; the visual suite measures the real fit.
        const networkMin = Number(rule('.kind-network .resource-text').match(/min-width:\s*([\d.]+)em/)?.[1]);
        expect(networkMin).toBeGreaterThanOrEqual(10.5);
    });

    it('numbers several GPUs from 0, like Task Manager', async () => {
        const second = { ...USAGE.devices![0], id: 'gpu2', name: 'Radeon RX', percent: 50 };
        responses = [json({ ...USAGE, devices: [USAGE.devices![0], second] })];
        render(<ResourceMonitor onClose={() => {}} />);
        expect(await screen.findByText('GPU 0')).toBeInTheDocument();
        expect(screen.getByText('GPU 1')).toBeInTheDocument();
        // One ✕ hides both, since the chooser works by stat.
        expect(screen.getAllByRole('button', { name: 'Hide GPU' })).toHaveLength(1);
    });

    it('hides idle network adapters and names the busy one plainly', async () => {
        const idle = (id: string, name: string) => ({
            id, name, description: name, kind: 'network' as const,
            send_bps: 0, recv_bps: 0, send_history: [0, 0], recv_history: [0, 0],
        });
        const busy = { ...idle('en0', 'en0'), send_bps: 72900, recv_bps: 154000, recv_history: [0, 154000] };
        responses = [json({ ...USAGE, networks: [idle('en3', 'en3'), idle('en4', 'en4'), busy] })];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(screen.queryByText(/Network \d/)).toBeNull();
        expect(reading(tile('Network'))).toBe('Network ↑ 72.9 ↓ 154 Kbps');
    });

    it('still shows one network tile when every adapter is idle', async () => {
        const idle = (id: string) => ({
            id, name: id, description: id, kind: 'network' as const,
            send_bps: 0, recv_bps: 0, send_history: [0, 0], recv_history: [0, 0],
        });
        responses = [json({ ...USAGE, networks: [idle('en3'), idle('en4')] })];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(reading(tile('Network'))).toBe('Network ↑ 0 ↓ 0 Kbps');
        expect(document.querySelectorAll('.kind-network')).toHaveLength(1);
    });

    it('keeps CPU and memory when only the GPU and network fail, and says which part is missing', async () => {
        responses = [json({
            ...USAGE,
            devices: [],
            networks: [],
            devices_error: "function 'D3DKMTEnumAdapters3' not found",
            networks_error: 'GetIfTable2 failed (0x00000032)',
        })];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(reading(tile('Memory'))).toBe('Memory 71%');
        expect(reading(tile('GPU'))).toBe('GPU Unavailable');
        expect(tip(tile('GPU'))).toBe("GPU usage can't be read on this PC: function 'D3DKMTEnumAdapters3' not found");
        expect(reading(tile('Network'))).toBe('Network Unavailable');
        expect(screen.queryByRole('status')).toBeNull();
    });

    it('shows the GPU and says why when only the NPU cannot be read, as on an older Linux kernel', async () => {
        responses = [json({
            ...USAGE,
            devices: [USAGE.devices![0]],
            npus_error: 'its driver reports usage only on Linux 7.1 or later, with the AMD PMF driver loaded',
        })];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(reading(tile('GPU'))).toBe('GPU 14%');
        expect(reading(tile('NPU'))).toBe('NPU Unavailable');
        expect(tip(tile('NPU'))).toBe(
            "NPU usage can't be read on this PC: its driver reports usage only on Linux 7.1 or later, with the AMD PMF driver loaded",
        );
    });

    it('says it is reading until the first sample is in', async () => {
        responses = [json({ interval_ms: 1000, ready: false, devices: [] })];
        render(<ResourceMonitor onClose={() => {}} />);
        expect(await screen.findByText('Reading…')).toBeInTheDocument();
    });

    it('says when it cannot read usage, rather than showing nothing', async () => {
        responses = [json({ detail: "Could not read this PC's resource usage: PdhOpenQuery failed" }, 503)];
        render(<ResourceMonitor onClose={() => {}} />);
        expect(await screen.findByText("Can't read this PC's usage. Trying again…")).toBeInTheDocument();
    });

    it('dims the last reading and says so when a later read fails', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        responses = [json(USAGE), json({ detail: 'boom' }, 503)];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        await screen.findByText("Can't read this PC's usage. Trying again…");
        expect(document.querySelector('.resource-tiles')).toHaveClass('is-stale');
        expect(reading(tile('CPU'))).toBe('CPU 20%');
    });

    it('polls once per interval, backs off after a failure, and stops when closed', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        responses = [json(USAGE), json({ detail: 'boom' }, 503), json(USAGE)];
        const { unmount } = render(<ResourceMonitor onClose={() => {}} />);
        await waitFor(() => expect(usagePolls()).toBe(1));

        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        expect(usagePolls()).toBe(2); // this one fails

        await act(async () => { await vi.advanceTimersByTimeAsync(RETRY_MS - 100); });
        expect(usagePolls()).toBe(2);
        await act(async () => { await vi.advanceTimersByTimeAsync(200); });
        expect(usagePolls()).toBe(3);

        unmount();
        await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
        expect(usagePolls()).toBe(3);
    });

    it('stops polling while the window is hidden and catches up when it comes back', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        render(<ResourceMonitor onClose={() => {}} />);
        await waitFor(() => expect(usagePolls()).toBe(1));

        const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
        act(() => { document.dispatchEvent(new Event('visibilitychange')); });
        await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
        expect(usagePolls()).toBe(1);

        hidden.mockReturnValue(false);
        await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
        await waitFor(() => expect(usagePolls()).toBe(2));
    });

    it('closes from a named button', async () => {
        const onClose = vi.fn();
        render(<ResourceMonitor onClose={onClose} />);
        fireEvent.click(screen.getByRole('button', { name: 'Hide resource usage' }));
        expect(onClose).toHaveBeenCalledOnce();
    });
});

describe('closing and choosing stats', () => {
    it('hides one stat with its ✕ until GAIA restarts, and Undo brings it back', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        fireEvent.click(screen.getByRole('button', { name: 'Hide Network' }));
        expect(document.querySelector('.kind-network')).toBeNull();
        const note = screen.getByRole('status');
        expect(note).toHaveTextContent('Network hidden until GAIA restarts.');
        fireEvent.click(within(note).getByRole('button', { name: 'Undo' }));
        expect(document.querySelector('.kind-network')).not.toBeNull();
    });

    it('brings a closed stat back after a restart, unless kept hidden', () => {
        // CPU never "becomes active", so it must come back on its own, not by activity.
        useResourceMonitorStore.getState().close('cpu');
        expect(tileVisible(useResourceMonitorStore.getState(), 'cpu')).toBe(false);
        useResourceMonitorStore.getState().reload(); // a restart
        expect(tileVisible(useResourceMonitorStore.getState(), 'cpu')).toBe(true);

        // The same with automatic mode off: the chooser never shows it as turned off.
        useResourceMonitorStore.getState().setAuto(false);
        useResourceMonitorStore.getState().close('cpu');
        useResourceMonitorStore.getState().reload();
        expect(tileVisible(useResourceMonitorStore.getState(), 'cpu')).toBe(true);

        useResourceMonitorStore.getState().close('gpu');
        useResourceMonitorStore.getState().keepHidden();
        useResourceMonitorStore.getState().reload();
        useResourceMonitorStore.getState().reveal(['gpu']);
        expect(tileVisible(useResourceMonitorStore.getState(), 'gpu')).toBe(false);
        expect(useResourceMonitorStore.getState().off).toContain('gpu');
    });

    it('says why power or temperature stopped reading', async () => {
        responses = [json({ ...USAGE, power: null, power_error: 'could not read power1_average', temperature: null, temperature_error: null })];
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        expect(reading(tile('Power'))).toBe('Power Unavailable');
        expect(tip(tile('Power'))).toBe("Power usage can't be read on this PC: could not read power1_average");
        expect(document.querySelector('.kind-temp')).toBeNull();
    });

    it('offers to stop showing new stats after two are closed', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        fireEvent.click(screen.getByRole('button', { name: 'Hide Network' }));
        expect(screen.queryByRole('button', { name: 'Stop showing new stats' })).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Hide Power' }));
        fireEvent.click(screen.getByRole('button', { name: 'Stop showing new stats' }));
        expect(useResourceMonitorStore.getState().auto).toBe(false);
        useResourceMonitorStore.getState().reveal(['speed']);
        expect(useResourceMonitorStore.getState().shown).not.toContain('speed');
    });

    it('turns stats on and off and switches the unit from the chooser', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await stripReady();
        fireEvent.click(screen.getByRole('button', { name: 'Choose stats' }));
        const chooser = await screen.findByRole('dialog', { name: 'Choose stats' });
        fireEvent.click(within(chooser).getByRole('checkbox', { name: 'Memory' }));
        expect(document.querySelector('.kind-memory')).toBeNull();
        expect(within(chooser).getByText('off')).toBeInTheDocument();
        // A model stat with no answer yet waits for activity.
        expect(within(chooser).getAllByText('appears when active')).toHaveLength(4);
        fireEvent.click(within(chooser).getByRole('radio', { name: '°F' }));
        expect(reading(tile('Temp'))).toBe('Temp 147 °F');
    });

    it('shows hardware that becomes busy, with no banner explaining it', async () => {
        window.localStorage.clear();
        useResourceMonitorStore.getState().reload();
        useResourceMonitorStore.setState({ visible: true, chosen: true });
        const busyGpu = { ...USAGE, devices: [{ ...USAGE.devices![0], percent: 91, history: [88, 91] }, USAGE.devices![1]] };
        responses = [json(busyGpu)];
        render(<ResourceMonitor onClose={() => {}} />);
        await waitFor(() => expect(document.querySelector('.kind-gpu')).not.toBeNull());
        expect(document.querySelector('.kind-cpu')).toBeNull();
        expect(document.querySelector('.kind-npu')).toBeNull();
        expect(document.querySelector('.resource-hidden-note')).toBeNull();
    });
});

// ── The model's stats ───────────────────────────────────────────────────────

function perf(over: Partial<TurnPerformance> = {}): TurnPerformance {
    return {
        message_id: 1,
        created_at: '2026-11-30T10:00:00Z',
        model: 'Qwen3.6-35B-A3B-GGUF',
        time: { wall_seconds: 9.8, model_seconds: 7.6, gaia_seconds: 2.2, tool_seconds: 1.9, waiting_seconds: 0, own_seconds: 0.3 },
        first_token_seconds: 1.42,
        first_token_source: 'server',
        prefill_tokens_per_second: 812.4,
        prefill_source: 'server',
        generation_tokens_per_second: 48.6,
        generation_source: 'server',
        model_calls: 2,
        tokens_in: 20000,
        tokens_new: 5000,
        tokens_cached: 15000,
        tokens_out: 400,
        last_prompt_tokens: 10500,
        tool_calls: 1,
        tools: [],
        loads: [],
        cost: { kind: 'local', usd: 0 },
        ...over,
    };
}

function turn(id: number, performance: TurnPerformance): TurnPerformance {
    return { ...performance, message_id: id };
}

function answer(id: number, place: string): Message {
    return {
        id, session_id: 's', role: 'assistant', content: 'ok', created_at: '2026-11-30T10:00:00Z', rag_sources: null,
        stats: { tokens_per_second: 48.6, time_to_first_token: 1.4, input_tokens: 0, output_tokens: 0, place },
    } as Message;
}

function chat(turns: TurnPerformance[]): ChatPerformance {
    return {
        latest_message_id: turns.length ? turns[turns.length - 1].message_id : null,
        turns,
        totals: { turns: turns.length, wall_seconds: null, model_seconds: null, gaia_seconds: null, tokens_in: null, tokens_cached: null, tokens_out: null, tool_calls: null, loads: 0, load_seconds: null, usd: null, unpriced_turns: 0 },
        now: { model: null, provider: 'local', loaded: null, device: null, backend: null, ctx_size: null, weights_gb: null, kv_cache_gb: null, free_gb: null, error: null },
    };
}

describe('model stats', () => {
    it('reads speed, first word, reading and prompt reuse from the last answer', () => {
        const stats = modelStats([turn(1, perf({ generation_tokens_per_second: 40 })), turn(2, perf())])!;
        expect(stats).toMatchObject({ local: true, speed: 48.6, first: 1.42, reading: 812.4, reusedPercent: 75, chatUsd: null, lastId: 2 });
        expect(stats.history.speed).toEqual([40, 48.6]);
        const tiles = buildModelTiles(tEn, stats);
        expect(tiles.map((t) => `${t.label} ${t.value}`)).toEqual(['Speed 48.6 tok/s', 'First word 1.4 s', 'Reading 812 tok/s']);
        expect(tiles[0].tip).toContain('Last answer took 9.8 s: 7.6 s in the model, 1.9 s in tools.');
        // The model's name as the app shows it elsewhere; with no model list loaded, its short id.
        expect(tiles[0].tip[0]).toBe('How fast Qwen3.6-35B-A3B-GGUF writes. The graph is this chat\'s last answers.');
        expect(tiles[2].tip).toContain('75% of the last prompt was reused from cache, so only the rest was read.');
    });

    it('keeps the last measured speeds when an answer was too short to time', () => {
        const short = perf({
            generation_tokens_per_second: null, prefill_tokens_per_second: null, prefill_source: null,
            unknown: {
                generation_tokens_per_second: 'The reply was too short to time how fast it was written.',
                prefill_tokens_per_second: 'Too few new tokens to give a reading speed; the rest came from the cache.',
            },
        });
        const stats = modelStats([turn(1, perf()), turn(2, short), turn(3, short)]);
        const tiles = buildModelTiles(tEn, stats);
        expect(tiles.map((t) => `${t.label} ${t.value}`)).toEqual(['Speed 48.6 tok/s', 'First word 1.4 s', 'Reading 812 tok/s']);
        const why = 'This is the speed of an earlier answer.';
        expect(tiles[0].tip).toEqual(expect.arrayContaining(['The answer was too short to time how fast it was written.', why]));
        expect(tiles[2].tip).toEqual(expect.arrayContaining([tEn('ctx.tooFewTitle'), why]));
        expect(buildModelTiles(tEn, modelStats([turn(1, perf())])).flatMap((t) => t.tip)).not.toContain(why);
    });

    it('shows a dash, never another model\'s speed, when no answer could be timed', () => {
        const short = perf({ model: 'Gemma', generation_tokens_per_second: null, prefill_tokens_per_second: null, prefill_source: null });
        const stats = modelStats([turn(1, perf()), turn(2, short)]);
        const tiles = buildModelTiles(tEn, stats);
        expect(tiles.map((t) => `${t.label} ${t.value}`)).toEqual(['Speed – tok/s', 'First word 1.4 s', 'Reading – tok/s']);
        expect(tiles[0].tip).toContain('The last answer couldn\'t be timed.');
        expect(activeModelKinds(stats)).toEqual(['speed', 'first', 'reading']);
    });

    it('marks a reading speed measured from GAIA’s first-word time as approximate', () => {
        const tiles = buildModelTiles(tEn, modelStats([turn(1, perf({ prefill_source: 'client' }))]));
        const readingTile = tiles.find((t) => t.kind === 'reading')!;
        expect(readingTile.value).toBe('≈ 812 tok/s');
        expect(readingTile.tip).toContain('Measured from the first-word time, so it includes network time.');
    });

    it('adds the model load to the first word’s explanation', () => {
        const stats = modelStats([turn(1, perf({ loads: [{ model: 'Qwen3.6-35B-A3B-GGUF', seconds: 12.4, during: 'request' }] }))]);
        expect(buildModelTiles(tEn, stats).find((t) => t.kind === 'first')!.tip).toContain('Loading the model took 12 s.');
    });

    it('shows a cloud chat’s cost, never a reading speed, and a floor when an answer has no price', () => {
        const cloud = (usd: number | null, kind: TurnPerformance['cost']['kind'] = 'estimate') =>
            perf({ model: 'glm-5p3-flash', cost: { kind, usd }, prefill_source: 'client' });
        const stats = modelStats([turn(1, cloud(0.0123)), turn(2, cloud(0.0042)), turn(3, cloud(null, 'unreported'))])!;
        expect(stats.local).toBe(false);
        expect(stats.reading).toBeNull();
        expect(stats.chatUsd).toBeCloseTo(0.0165, 6);
        const partial = modelStats([turn(1, cloud(0.25)), turn(2, cloud(0.0123, 'partial'))])!;
        expect(partial.chatUsd).toBeCloseTo(0.2623, 6);
        expect(buildModelTiles(tEn, partial)[0].value).toBe('≥ $0.26');
        const tiles = buildModelTiles(tEn, stats);
        expect(tiles.map((t) => t.kind)).toEqual(['cost', 'speed', 'first']);
        expect(tiles[0].value).toBe('≥ $0.01');
        expect(tiles[0].tip).toContain('Some answers have no known price or usage, so the total is at least this.');
    });

    it('graphs only answers from the same kind of model', () => {
        const stats = modelStats([
            turn(1, perf({ generation_tokens_per_second: 50 })),
            turn(2, perf({ generation_tokens_per_second: 130, cost: { kind: 'estimate', usd: 0.01 } })),
            turn(3, perf({ generation_tokens_per_second: 52 })),
        ])!;
        expect(stats.history.speed).toEqual([50, 52]);
    });

    it('has nothing to show before an answer was measured', () => {
        expect(modelStats([])).toBeNull();
        expect(buildModelTiles(tEn, null)).toEqual([]);
    });

    it('shows the model’s stats on their own row, read again once an answer ends', async () => {
        chatPerformance = chat([]);
        const { rerender } = render(<ResourceMonitor onClose={() => {}} sessionId="s1" busy />);
        await stripReady();
        expect(document.querySelector('.kind-speed')).toBeNull();
        chatPerformance = chat([turn(7, perf())]);
        rerender(<ResourceMonitor onClose={() => {}} sessionId="s1" busy={false} />);
        await waitFor(() => expect(document.querySelector('.kind-speed')).not.toBeNull());
        expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/api/chat/performance/s1'))).toHaveLength(2);
        const kinds = [...document.querySelectorAll('.resource-tiles > li')].map((li) => li.getAttribute('data-kind') ?? 'break');
        expect(kinds).toEqual(['cpu', 'gpu', 'npu', 'memory', 'network', 'power', 'temp', 'break', 'speed', 'first', 'reading']);
        expect(reading(tile('Speed'))).toBe('Speed 48.6 tok/s');
    });

    it('shows the speed of the answer being written, after the chat’s last answers', () => {
        const stats = modelStats([turn(1, perf({ generation_tokens_per_second: 40 })), turn(2, perf())]);
        const tiles = buildModelTiles(tEn, stats, 37.25);
        expect(tiles.map((t) => `${t.label} ${t.value}`)).toEqual(['Speed 37.3 tok/s', 'First word 1.4 s', 'Reading 812 tok/s']);
        expect(tiles[0].live).toBe(true);
        expect(tiles[0].history).toEqual([40, 48.6, 37.25]);
        expect(tiles[0].tip).toEqual(['How fast the model is writing this answer, right now. Once it ends, the answer\'s measured speed takes its place.']);
    });

    it('shows a live speed on a chat’s first answer, and never graphs a cloud model’s answers with it', () => {
        expect(buildModelTiles(tEn, null, 20).map((t) => [t.kind, t.value, t.history])).toEqual([['speed', '20.0 tok/s', [20]]]);
        const cloud = modelStats([turn(1, perf({ generation_tokens_per_second: 130, cost: { kind: 'estimate', usd: 0.01 } }))]);
        expect(buildModelTiles(tEn, cloud, 20).find((t) => t.kind === 'speed')!.history).toEqual([20]);
    });

    it('takes a live reading only for this chat and this answer, while it answers', () => {
        const at = 1_000_000;
        const r = { sessionId: 's1', tokens: 150, ms: 3000, at };
        expect(liveRate(r, 's1', true, at - 50, at + 100)).toBe(50);
        expect(liveRate(r, 's1', false, at - 50, at + 100)).toBeNull();
        expect(liveRate(r, 's2', true, at - 50, at + 100)).toBeNull();
        // A reading from the answer before this one.
        expect(liveRate(r, 's1', true, at + 10, at + 100)).toBeNull();
        // The model stopped writing, e.g. to call a tool.
        expect(liveRate(r, 's1', true, at - 50, at + LIVE_FRESH_MS + 1)).toBeNull();
        expect(liveRate(null, 's1', true, 0, at)).toBeNull();
    });

    it('keeps the last reading through a step’s first, too-early half second', () => {
        const store = useLiveSpeedStore.getState();
        store.take('s1', 90, 3000);
        store.take('s1', 3, 400);
        expect(useLiveSpeedStore.getState().reading).toMatchObject({ tokens: 90, ms: 3000 });
    });

    it('marks the Speed tile live while the answer is written, then shows the measured one', async () => {
        chatPerformance = chat([turn(7, perf())]);
        const { rerender } = render(<ResourceMonitor onClose={() => {}} sessionId="s1" busy />);
        await stripReady();
        act(() => useLiveSpeedStore.getState().take('s1', 90, 3000));
        await waitFor(() => expect(reading(tile('Speed'))).toBe('Speed 30.0 tok/s'));
        expect(document.querySelector('.kind-speed')!.classList).toContain('is-live');
        rerender(<ResourceMonitor onClose={() => {}} sessionId="s1" busy={false} />);
        await waitFor(() => expect(reading(tile('Speed'))).toBe('Speed 48.6 tok/s'));
        expect(document.querySelector('.kind-speed')!.classList).not.toContain('is-live');
        // The next answer starts with no live reading of its own yet.
        rerender(<ResourceMonitor onClose={() => {}} sessionId="s1" busy />);
        expect(reading(tile('Speed'))).toBe('Speed 48.6 tok/s');
        expect(document.querySelector('.kind-speed')!.classList).not.toContain('is-live');
    });

    it('reads where the newest answer ran from its footer', () => {
        const user = { id: 3, session_id: 's', role: 'user', content: 'hi', created_at: '', rag_sources: null } as Message;
        expect(lastAnswerPlace([answer(1, 'via Fireworks AI'), answer(2, 'on your GPU'), user])).toEqual({ id: 2, local: true, devices: ['gpu'] });
        expect(lastAnswerPlace([answer(1, 'on your GPU'), answer(2, 'via Fireworks AI')])).toEqual({ id: 2, local: false, devices: [] });
        expect(lastAnswerPlace([user])).toBeNull();
    });

    it('names the devices an answer ran on', () => {
        expect(placeDevices('on your GPU')).toEqual(['gpu']);
        expect(placeDevices('on your GPU and NPU')).toEqual(['gpu', 'npu']);
        expect(placeDevices('via Fireworks AI')).toEqual([]);
        expect(placeDevices(null)).toEqual([]);
    });
});

describe('opening the strip on the first local answer', () => {
    beforeEach(() => {
        window.localStorage.clear();
        useResourceMonitorStore.getState().reload();
    });

    it('opens once, with what the answer used, for someone who never switched it', () => {
        useResourceMonitorStore.getState().openForLocalAnswer(['speed', 'first', 'reading', 'gpu']);
        const s = useResourceMonitorStore.getState();
        expect(s.visible).toBe(true);
        expect(s.shown).toEqual(['speed', 'first', 'reading', 'gpu']);
        expect(window.localStorage.getItem('gaia.resourceMonitor.visible')).toBe('1');
    });

    it('never opens again once closed, restarts included', () => {
        useResourceMonitorStore.getState().openForLocalAnswer(['speed']);
        useResourceMonitorStore.getState().setVisible(false);
        useResourceMonitorStore.getState().reload();
        useResourceMonitorStore.getState().openForLocalAnswer(['speed']);
        expect(useResourceMonitorStore.getState().visible).toBe(false);
    });

    it('never opens for someone who already chose', () => {
        window.localStorage.setItem('gaia.resourceMonitor.visible', '0');
        useResourceMonitorStore.getState().reload();
        useResourceMonitorStore.getState().openForLocalAnswer(['speed']);
        expect(useResourceMonitorStore.getState().visible).toBe(false);
    });

    it('keeps every hardware stat for someone who used the strip before it had choices', () => {
        window.localStorage.setItem('gaia.resourceMonitor.visible', '1');
        useResourceMonitorStore.getState().reload();
        expect(useResourceMonitorStore.getState().shown).toEqual(['cpu', 'gpu', 'npu', 'memory', 'network', 'power', 'temp']);
    });
});

describe('formatting', () => {
    it('words a rate the way Task Manager does', () => {
        expect(formatRate(0, rateUnit(0))).toBe('0');
        expect(formatRate(8000, rateUnit(8000))).toBe('8.0');
        expect(formatRate(160e3, rateUnit(160e3))).toBe('160');
        expect(rateUnit(1.2e6)[1]).toBe('Mbps');
        expect(formatRate(1.2e6, rateUnit(1.2e6))).toBe('1.2');
        expect(rateUnit(2.5e9)[1]).toBe('Gbps');
        // Send is shown in receive's unit, so a small send in Mbps rounds.
        expect(formatRate(96e3, rateUnit(2e6))).toBe('0.1');
    });

    it("scales the graph to the minute's peak in 1-2-5 steps, never below 100 Kbps", () => {
        expect(rateScale([0, 0])).toBe(100e3);
        expect(rateScale([150e3])).toBe(200e3);
        expect(rateScale([4.2e6])).toBe(5e6);
        expect(rateScale([10e6])).toBe(10e6);
    });

    it('converts and rounds temperatures, and words watts', () => {
        expect(formatTemp(64.1, 'C')).toBe('64 °C');
        expect(formatTemp(64.1, 'F')).toBe('147 °F');
        expect(formatTemp(100, 'F')).toBe('212 °F');
        expect(formatWatts(33.54)).toBe('34 W');
        expect(formatWatts(7.25)).toBe('7.3 W');
    });

    it('carries the last value across a gap so a graph never dips to zero', () => {
        expect(fillGaps([null, 30, null, 33])).toEqual([30, 30, 33]);
    });

    it('counts hardware as active only when busy for two samples, or slowing to cool', () => {
        expect(activeHardware(USAGE)).toEqual([]);
        const busy = { ...USAGE, devices: [{ ...USAGE.devices![0], history: [5, 90] }] };
        expect(activeHardware(busy)).toEqual([]);
        const sustained = { ...USAGE, devices: [{ ...USAGE.devices![0], history: [88, 90] }] };
        expect(activeHardware(sustained)).toEqual(['gpu']);
        const hot = { ...USAGE, temperature: { ...USAGE.temperature!, throttled: true } };
        expect(activeHardware(hot)).toEqual(['temp']);
    });
});

describe('Sparkline', () => {
    it('draws newest on the right and keeps values inside the box', () => {
        const { container } = render(<Sparkline values={[0, 50, 150]} />);
        const line = container.querySelector('.resource-spark-line')!.getAttribute('d')!;
        const points = line.split(/[ML]/).filter(Boolean).map((p) => p.trim().split(' ').map(Number));
        expect(points[points.length - 1][0]).toBe(100);
        expect(points[0][0]).toBeCloseTo(((GRAPH_SLOTS - 3) / (GRAPH_SLOTS - 1)) * 100);
        for (const [, y] of points) expect(y).toBeGreaterThanOrEqual(0);
        for (const [, y] of points) expect(y).toBeLessThanOrEqual(100);
    });

    it('scales to a given top instead of 100', () => {
        const { container } = render(<Sparkline values={[0, 1000]} max={1000} />);
        const line = container.querySelector('.resource-spark-line')!.getAttribute('d')!;
        expect(line.trim().endsWith('100.00 2.00')).toBe(true);
    });

    it('draws only the grid from a single sample', () => {
        const { container } = render(<Sparkline values={[42]} />);
        expect(container.querySelector('.resource-spark-line')).toBeNull();
        expect(container.querySelector('.resource-spark-grid')).not.toBeNull();
    });

    it('spreads the last answers across the box', () => {
        const { container } = render(<Sparkline values={[1, 2]} slots={20} />);
        const first = container.querySelector('.resource-spark-line')!.getAttribute('d')!.split('L')[0];
        expect(Number(first.slice(1).split(' ')[0])).toBeCloseTo((18 / 19) * 100);
    });
});
