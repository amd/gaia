// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The chat's resource strip: what it shows, how it polls, and how it fails. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { GRAPH_SLOTS, ResourceMonitor, Sparkline, diskUnit, formatRate, rateScale, rateUnit, shortTokens, tileLayout } from '../ResourceMonitor';
import { smoothPath } from '../resourceCharts';
import { diskScale } from '../resourceFormat';
import { RETRY_MS } from '../../hooks/useResourceUsage';
import { useResourceMonitorStore } from '../../stores/resourceMonitorStore';
import type { ChatPerformance, ContextUsage, ResourceUsage, TurnPerformance } from '../../types';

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
};

const MIB = 1024 ** 2;
const DISK = { read_bytes_per_s: 1.4 * MIB, write_bytes_per_s: 0.2 * MIB, read_history: [0, 1.4 * MIB], write_history: [0, 0.2 * MIB] };

const SESSION = 'chat-1';

function turn(over: Partial<TurnPerformance> = {}): TurnPerformance {
    return {
        message_id: 1, created_at: '2026-10-01T00:00:00Z', model: 'Gemma-4-E4B-it-GGUF',
        time: { wall_seconds: 14, model_seconds: 12, gaia_seconds: 2, tool_seconds: 1, waiting_seconds: 0, own_seconds: 1 },
        first_token_seconds: 0.9, prefill_tokens_per_second: 900, generation_tokens_per_second: 41.2, model_calls: 2,
        tokens_in: 18120, tokens_new: 640, tokens_cached: 17480, tokens_out: 412, last_prompt_tokens: 12400,
        tool_calls: 1, tools: [], loads: [], cost: { kind: 'local', usd: null },
        ...over,
    };
}

function performance(turns: TurnPerformance[], now: Partial<ChatPerformance['now']> = {}): ChatPerformance {
    return {
        latest_message_id: turns.length || null,
        turns,
        totals: {
            turns: turns.length, wall_seconds: 61, model_seconds: 49, gaia_seconds: 12, tokens_in: 44520, tokens_cached: 41960,
            tokens_out: 1272, tool_calls: 9, loads: 0, load_seconds: null, usd: 0, unpriced_turns: 0,
        },
        now: {
            model: 'Gemma-4-E4B-it-GGUF', provider: 'local', loaded: true, device: 'gpu', backend: 'metal', ctx_size: 65536,
            weights_gb: 4.9, kv_cache_gb: 1.3, free_gb: 38.5, error: null, ...now,
        },
    };
}

const CONTEXT = { window: 65536, used: 12400 } as ContextUsage;

let responses: Array<() => Response>;
/** What GET /api/chat/performance answers; a chat-less strip never asks. */
let performanceResponse: (() => Response) | null;
let performanceReads: number;
const fetchMock = vi.fn(async (input: string) => {
    const path = new URL(input, 'http://localhost').pathname;
    if (performanceResponse && path === `/api/chat/performance/${SESSION}`) {
        performanceReads += 1;
        return performanceResponse();
    }
    expect(path).toBe('/api/system/resources');
    const next = responses.length > 1 ? responses.shift()! : responses[0];
    return next();
});

function json(body: unknown, status = 200): () => Response {
    return () => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

beforeEach(() => {
    responses = [json(USAGE)];
    performanceResponse = null;
    performanceReads = 0;
    useResourceMonitorStore.setState({ detail: null });
    fetchMock.mockClear();
    vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

function tile(label: string): HTMLElement {
    const el = screen.getByText((_, node) => node?.matches('.resource-label') === true && node.firstChild?.textContent === label).closest('li');
    if (!el) throw new Error(`no tile ${label}`);
    return el;
}

describe('ResourceMonitor', () => {
    it('shows CPU, memory, GPU and NPU the way Task Manager words them', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        const region = await screen.findByRole('region', { name: 'Resource usage on this PC' });
        await waitFor(() => expect(region.querySelectorAll('li')).toHaveLength(5));

        expect(tile('CPU')).toHaveTextContent('20%4.70 GHz');
        expect(tile('Memory')).toHaveTextContent('71%45.0/63.6 GB');
        expect(tile('GPU')).toHaveTextContent('14%30.0 GB');
        expect(tile('NPU')).toHaveTextContent(/^NPU \(NPU Compute Accelerator Device\)0%$/);
        expect(tile('GPU')).toHaveAttribute('title', 'AMD Radeon(TM) 8060S Graphics · 14% · 30.0 GB in use');
        // The unit sits beside the label, so a narrow tile cuts neither it nor the figures.
        expect(tile('Ethernet')).toHaveTextContent(/^Ethernet \(Ethernet 3\)KbpsS: 0 R: 8\.0$/);
        expect(tile('Ethernet')).toHaveAttribute('title', 'Ethernet 3 · Realtek Gaming 2.5GbE · Send 0 Kbps · Receive 8.0 Kbps');
    });

    it('draws network receive as the filled line and send dashed', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('S: 0 R: 8.0');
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
        performanceResponse = json(performance([turn()]));
        render(<ResourceMonitor onClose={() => {}} chat={{ sessionId: SESSION, busy: false, context: CONTEXT, contextUnavailable: null }} />);
        await speed('41');
        const figures = [...document.querySelectorAll('.resource-value, .resource-detail')];
        for (const el of figures) expect(el.tagName).toBe('BDI');
        const ltr = figures.filter((el) => el.getAttribute('dir') === 'ltr').map((el) => el.textContent);
        expect(ltr).toEqual(expect.arrayContaining(['20%', '4.70 GHz', '45.0/63.6 GB', 'Kbps', 'S: 0 R: 8.0', '41', '18K → 412', '19%', '12K/64K']));
        // Words follow the language instead, so an Arabic phrase is not laid out left-to-right.
        const words = figures.filter((el) => el.getAttribute('dir') === 'auto').map((el) => el.textContent);
        expect(words).toEqual(['Gemma-4-E4B-it-GGUF', 'first word 0.9 s']);
    });

    it('shows disk read and write rates in one unit, with write dashed', async () => {
        responses = [json({ ...USAGE, disk: DISK })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('R: 1.4 W: 0.2');
        expect(tile('Disk')).toHaveTextContent(/^DiskMB\/sR: 1\.4 W: 0\.2$/);
        expect(tile('Disk')).toHaveAttribute('title', 'Disk · Read 1.4 MB/s · Write 205 KB/s');
        expect(tile('Disk').querySelector('.resource-spark-line.is-dashed')).not.toBeNull();
        // Disk sits between the GPUs and the network, as in Task Manager's list.
        const labels = [...document.querySelectorAll('.resource-label')].map((el) => el.firstChild?.textContent);
        expect(labels).toEqual(['CPU', 'Memory', 'GPU', 'NPU', 'Disk', 'Ethernet']);
    });

    it('says disk activity is unavailable instead of showing zero', async () => {
        responses = [json({ ...USAGE, disk: null, disk_error: 'This PC reports no disk counters' })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(tile('Disk')).toHaveTextContent(/^DiskUnavailable$/);
        expect(tile('Disk')).toHaveAttribute('title', "Disk usage can't be read on this PC: This PC reports no disk counters");
    });

    it('numbers several GPUs from 0, like Task Manager', async () => {
        const second = { ...USAGE.devices![0], id: 'gpu2', name: 'Radeon RX', percent: 50 };
        responses = [json({ ...USAGE, devices: [USAGE.devices![0], second] })];
        render(<ResourceMonitor onClose={() => {}} />);
        expect(await screen.findByText('GPU 0')).toBeInTheDocument();
        expect(screen.getByText('GPU 1')).toBeInTheDocument();
    });

    it('hides idle network adapters and names the busy one plainly', async () => {
        const idle = (id: string, name: string) => ({
            id, name, description: name, kind: 'network' as const,
            send_bps: 0, recv_bps: 0, send_history: [0, 0], recv_history: [0, 0],
        });
        const busy = { ...idle('en0', 'en0'), send_bps: 72900, recv_bps: 154000, recv_history: [0, 154000] };
        responses = [json({ ...USAGE, networks: [idle('en3', 'en3'), idle('en4', 'en4'), busy] })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(screen.queryByText(/Network \d/)).toBeNull();
        expect(screen.getAllByText(/^Network/)).toHaveLength(1);
        expect(tile('Network')).toHaveTextContent('KbpsS: 72.9 R: 154');
    });

    it('still shows one network tile when every adapter is idle', async () => {
        const idle = (id: string) => ({
            id, name: id, description: id, kind: 'network' as const,
            send_bps: 0, recv_bps: 0, send_history: [0, 0], recv_history: [0, 0],
        });
        responses = [json({ ...USAGE, networks: [idle('en3'), idle('en4')] })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(tile('Network')).toHaveTextContent('KbpsS: 0 R: 0');
        expect(screen.getAllByText(/^Network/)).toHaveLength(1);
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
        await screen.findByText('4.70 GHz');
        expect(tile('Memory')).toHaveTextContent('45.0/63.6 GB');
        expect(tile('GPU')).toHaveTextContent(/^GPUUnavailable$/);
        expect(tile('GPU')).toHaveAttribute('title', "GPU usage can't be read on this PC: function 'D3DKMTEnumAdapters3' not found");
        expect(tile('Network')).toHaveTextContent(/^NetworkUnavailable$/);
        expect(screen.queryByRole('status')).toBeNull();
    });

    it('shows the GPU and says why when only the NPU cannot be read, as on an older Linux kernel', async () => {
        responses = [json({
            ...USAGE,
            devices: [USAGE.devices![0]],
            npus_error: 'its driver reports usage only on Linux 7.1 or later, with the AMD PMF driver loaded',
        })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(tile('GPU')).toHaveTextContent('14%');
        expect(tile('NPU')).toHaveTextContent(/^NPUUnavailable$/);
        expect(tile('NPU')).toHaveAttribute(
            'title',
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
        await screen.findByText('4.70 GHz');
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        await screen.findByText("Can't read this PC's usage. Trying again…");
        expect(document.querySelector('.resource-tiles')).toHaveClass('is-stale');
        expect(screen.getByText('4.70 GHz')).toBeInTheDocument();
    });

    it('polls once per interval, backs off after a failure, and stops when closed', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        responses = [json(USAGE), json({ detail: 'boom' }, 503), json(USAGE)];
        const { unmount } = render(<ResourceMonitor onClose={() => {}} />);
        await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        expect(fetchMock).toHaveBeenCalledTimes(2); // this one fails

        await act(async () => { await vi.advanceTimersByTimeAsync(RETRY_MS - 100); });
        expect(fetchMock).toHaveBeenCalledTimes(2);
        await act(async () => { await vi.advanceTimersByTimeAsync(200); });
        expect(fetchMock).toHaveBeenCalledTimes(3);

        unmount();
        await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
        expect(fetchMock).toHaveBeenCalledTimes(3);
    });

    it('stops polling while the window is hidden and catches up when it comes back', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        render(<ResourceMonitor onClose={() => {}} />);
        await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

        const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
        act(() => { document.dispatchEvent(new Event('visibilitychange')); });
        await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
        expect(fetchMock).toHaveBeenCalledTimes(1);

        hidden.mockReturnValue(false);
        await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
        await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    });

    it('closes from a named button', async () => {
        const onClose = vi.fn();
        render(<ResourceMonitor onClose={onClose} />);
        fireEvent.click(screen.getByRole('button', { name: 'Hide resource usage' }));
        expect(onClose).toHaveBeenCalledOnce();
    });
});

function renderInChat(over: Partial<{ busy: boolean; context: ContextUsage | null; contextUnavailable: string | null }> = {}) {
    const chat = { sessionId: SESSION, busy: false, context: CONTEXT, contextUnavailable: null, ...over };
    return render(<ResourceMonitor onClose={() => {}} chat={chat} />);
}

/** Waits for the Tokens/s tile to show a rate. */
function speed(rate: string): Promise<HTMLElement> {
    return screen.findByText(rate, { selector: '.tone-model .resource-value' });
}

describe('the model tiles', () => {
    it("shows the model, where it runs, the last answer's speed and tokens, and the context window", async () => {
        performanceResponse = json(performance([
            turn({ message_id: 1, generation_tokens_per_second: 44.1, tokens_out: 180, last_prompt_tokens: 5400 }),
            turn({ message_id: 2 }),
        ]));
        renderInChat();
        await speed('41');

        expect(tile('Model')).toHaveTextContent(/^Model \(Gemma-4-E4B-it-GGUF\)GPUGemma-4-E4B-it-GGUF$/);
        expect(tile('Model')).toHaveAttribute('title', 'Gemma-4-E4B-it-GGUF · GPU · Metal · 64K context window');
        expect(tile('Tokens/s')).toHaveTextContent(/^Tokens\/s41first word 0\.9 s$/);
        expect(tile('Tokens/s')).toHaveAttribute('title', 'Writing at 41 tokens/s · first word 0.9 s · the graph has one point per answer in this chat');
        expect(tile('Tokens in/out')).toHaveTextContent(/^Tokens in\/out18K → 412$/);
        expect(tile('Tokens in/out')).toHaveAttribute(
            'title',
            'Last answer: 18,120 tokens in, 412 out · 17,480 reused from cache · This chat: 44,520 in, 1,272 out · the graph shows tokens out per answer',
        );
        expect(tile('Context')).toHaveTextContent(/^Context19%12K\/64K$/);
        expect(tile('Context')).toHaveAttribute('title', 'Context window: 12,400 of 65,536 tokens used');

        // After this PC's tiles, in this order.
        const labels = [...document.querySelectorAll('.resource-label')].map((el) => el.firstChild?.textContent);
        expect(labels.slice(-4)).toEqual(['Model', 'Tokens/s', 'Tokens in/out', 'Context']);
    });

    it('graphs one point per answer across the whole box, not one per second', async () => {
        performanceResponse = json(performance([
            turn({ generation_tokens_per_second: 25 }), turn({ generation_tokens_per_second: 50 }),
        ]));
        renderInChat();
        await speed('50');
        const line = tile('Tokens/s').querySelector('.resource-spark-line')!.getAttribute('d')!;
        // Two answers span the box edge to edge; the 50 tok/s ceiling puts the newest at the top.
        expect(line).toBe('M0.00 50.00 L100.00 2.00');
        expect(tile('Model').querySelector('svg.resource-spark')).toBeNull();
        expect(tile('Model').querySelector('.resource-spark.is-icon')).not.toBeNull();
    });

    it('leaves an answer with no reported speed out of the graph instead of plotting it as zero', async () => {
        performanceResponse = json(performance([
            turn({ generation_tokens_per_second: 25 }),
            turn({ generation_tokens_per_second: null, tokens_out: null, last_prompt_tokens: null }),
            turn({ generation_tokens_per_second: 50 }),
        ]));
        renderInChat();
        await speed('50');
        expect(tile('Tokens/s').querySelector('.resource-spark-line')!.getAttribute('d')).toBe('M0.00 50.00 L100.00 2.00');
        expect(tile('Tokens in/out').querySelector('.resource-spark-line')!.getAttribute('d')!.split('L')).toHaveLength(2);
        expect(tile('Context').querySelector('.resource-spark-line')!.getAttribute('d')!.split('L')).toHaveLength(2);
    });

    it('says why when the model server names no model', async () => {
        performanceResponse = json(performance([], { model: null, error: 'Lemonade is not running' }));
        renderInChat({ context: null });
        await waitFor(() => expect(tile('Model')).toHaveTextContent(/^ModelUnavailable$/));
        expect(tile('Model')).toHaveAttribute('title', "Model can't be read for this chat: Lemonade is not running");
    });

    it('says there is no answer yet in a new chat, never 0 tok/s', async () => {
        performanceResponse = json(performance([]));
        renderInChat({ context: null });
        await screen.findByText('No answer yet');
        expect(tile('Tokens/s')).toHaveTextContent(/^Tokens\/sNo answer yet$/);
        expect(tile('Tokens/s')).toHaveAttribute('title', 'Speed and tokens appear after the first answer in this chat.');
        expect(tile('Tokens/s').querySelector('.resource-value')).toBeNull();
        expect(screen.queryByText('Tokens in/out')).toBeNull();
        expect(screen.queryByText('Context')).toBeNull();
        expect(tile('Model')).toHaveTextContent('GPU');
    });

    it('says a figure is unavailable, with the reason, when the model server reported none', async () => {
        performanceResponse = json(performance([turn({
            generation_tokens_per_second: null, tokens_in: null, tokens_out: null,
            unknown: { generation_tokens_per_second: 'the answer was stopped', tokens: 'usage never came back' },
        })]));
        renderInChat();
        await screen.findByText('12K/64K');
        expect(tile('Tokens/s')).toHaveTextContent(/^Tokens\/sUnavailable$/);
        expect(tile('Tokens/s')).toHaveAttribute('title', "Tokens/s can't be read for this chat: the answer was stopped");
        expect(tile('Tokens in/out')).toHaveTextContent(/^Tokens in\/outUnavailable$/);
        expect(tile('Tokens in/out')).toHaveAttribute('title', "Tokens in/out can't be read for this chat: usage never came back");
    });

    it('keeps this PC and says the model is unavailable when its figures cannot be read', async () => {
        performanceResponse = json({ detail: 'Session not found' }, 404);
        renderInChat({ context: null, contextUnavailable: 'the model server is not running' });
        await waitFor(() => expect(tile('Model')).toHaveTextContent(/^ModelUnavailable$/));
        expect(tile('Model').getAttribute('title')).toMatch(/^Model can't be read for this chat: /);
        expect(tile('Context')).toHaveTextContent(/^ContextUnavailable$/);
        expect(tile('Context')).toHaveAttribute('title', "Context can't be read for this chat: the model server is not running");
        expect(tile('CPU')).toHaveTextContent('20%');
        expect(screen.queryByRole('status')).toBeNull();
    });

    it.each([
        ['a cloud model', { provider: 'fireworks', device: null, loaded: null }, 'Cloud', 'Gemma-4-E4B-it-GGUF'],
        ['a model on the NPU', { device: 'npu', backend: 'npu' }, 'NPU', 'Gemma-4-E4B-it-GGUF'],
        // Its name stays on hover; the tile says it is not in memory rather than naming a device.
        ['a model that is not loaded', { device: null, loaded: false }, null, 'Not loaded'],
    ])('names where %s runs', async (_, now, where, detail) => {
        performanceResponse = json(performance([turn()], now));
        renderInChat();
        await speed('41');
        const value = tile('Model').querySelector('.resource-value');
        if (where) expect(value).toHaveTextContent(where);
        else expect(value).toBeNull();
        expect(tile('Model').querySelector('.resource-detail')).toHaveTextContent(detail);
        expect(tile('Model').getAttribute('title')).toContain('Gemma-4-E4B-it-GGUF');
    });

    it('reads the figures again when a reply ends, not on a timer', async () => {
        performanceResponse = json(performance([turn()]));
        const { rerender } = renderInChat({ busy: true });
        await speed('41');
        expect(performanceReads).toBe(1);

        performanceResponse = json(performance([turn(), turn({ message_id: 2, generation_tokens_per_second: 37.6 })]));
        await new Promise((r) => setTimeout(r, 1200));
        expect(performanceReads).toBe(1);

        rerender(<ResourceMonitor onClose={() => {}} chat={{ sessionId: SESSION, busy: false, context: CONTEXT, contextUnavailable: null }} />);
        await speed('38');
        expect(performanceReads).toBe(2);
    });

    it('reads <1% for a nearly empty window, never 0%', async () => {
        performanceResponse = json(performance([]));
        renderInChat({ context: { window: 65536, used: 300 } as ContextUsage });
        await screen.findByText('300/64K');
        expect(tile('Context')).toHaveTextContent(/^Context<1%300\/64K$/);
    });
});

const DETAILED: ResourceUsage = {
    ...USAGE,
    cpu: { ...USAGE.cpu!, cores: [10, 20, 30, 90], core_groups: [{ name: 'Efficiency', count: 2 }, { name: 'Performance', count: 2 }] },
    memory: { ...USAGE.memory!, swap_used_bytes: 0.6 * GIB, swap_total_bytes: 2 * GIB, pressure: 'warning' },
    thermal: 'serious',
    disk: DISK,
    gaia: {
        cpu_percent: 12.4, memory_bytes: 26.2 * GIB, cpu_history: [10, 12.4], unreadable: 0,
        groups: [
            { role: 'backend', names: ['gaia'], count: 2, cpu_percent: 0.4, memory_bytes: 410 * MIB },
            { role: 'model_runtime', names: ['llama-server'], count: 1, cpu_percent: 12, memory_bytes: 25 * GIB },
        ],
    },
};

function open(label: string): HTMLElement {
    const button = tile(label).querySelector('button');
    if (!button) throw new Error(`the ${label} tile opens nothing`);
    fireEvent.click(button);
    return screen.getByRole('group', { name: `${label} details` });
}

function row(details: HTMLElement, label: string): HTMLElement {
    const dt = [...details.querySelectorAll('dt')].find((el) => el.textContent === label);
    if (!dt?.parentElement) throw new Error(`no row ${label}`);
    return dt.parentElement;
}

describe('the detail view', () => {
    beforeEach(() => { responses = [json(DETAILED)]; });

    it('opens from a tile, closes from it again, and shows one tile at a time', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(screen.queryByRole('group')).toBeNull();
        const cpu = tile('CPU').querySelector('button')!;
        expect(cpu).toHaveAttribute('aria-expanded', 'false');

        const details = open('CPU');
        expect(cpu).toHaveAttribute('aria-expanded', 'true');
        expect(cpu).toHaveAttribute('aria-controls', details.id);

        open('Memory');
        expect(screen.getAllByRole('group')).toHaveLength(1);
        expect(cpu).toHaveAttribute('aria-expanded', 'false');

        fireEvent.click(tile('Memory').querySelector('button')!);
        expect(screen.queryByRole('group')).toBeNull();
    });

    it('stays open on the same tile in the next chat', async () => {
        const first = render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        open('Disk');
        first.unmount();
        render(<ResourceMonitor onClose={() => {}} />);
        expect(await screen.findByRole('group', { name: 'Disk details' })).toBeInTheDocument();
    });

    it('shows CPU cores by kind and the thermal state', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        const details = open('CPU');
        expect(row(details, 'Utilization')).toHaveTextContent('20%');
        expect(row(details, 'Cores')).toHaveTextContent('4 (2 Efficiency · 2 Performance)');
        expect(row(details, 'Thermal state')).toHaveTextContent('Serious');
        expect(row(details, 'Thermal state')).toHaveClass('is-warning');
        const groups = within(details).getAllByRole('img');
        expect(groups.map((g) => g.getAttribute('aria-label'))).toEqual([
            'Efficiency cores: 2, the busiest at 20%',
            'Performance cores: 2, the busiest at 90%',
        ]);
        expect(details.querySelectorAll('.resource-core')).toHaveLength(4);
        expect(details.querySelectorAll('.resource-core')[3]).toHaveAttribute('title', 'Core 3: 90%');
    });

    it('names plain cores once where the PC has one kind', async () => {
        responses = [json({ ...DETAILED, cpu: { ...DETAILED.cpu!, core_groups: [] } })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        const details = open('CPU');
        expect(row(details, 'Cores')).toHaveTextContent(/^Cores4$/);
        expect(within(details).getByRole('img')).toHaveAttribute('aria-label', '4 cores, the busiest at 90%');
        expect(details.querySelector('.resource-core-kind')).toBeNull();
    });

    it('keeps a kind of core the OS names that GAIA has no word for', async () => {
        responses = [json({ ...DETAILED, cpu: { ...DETAILED.cpu!, core_groups: [{ name: 'Turbo', count: 4 }] } })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(row(open('CPU'), 'Cores')).toHaveTextContent('4 (4 Turbo)');
    });

    it('says how many GAIA processes could not be measured', async () => {
        responses = [json({ ...DETAILED, gaia: { ...DETAILED.gaia!, unreadable: 2 } })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(row(open('GAIA'), 'Not measured')).toHaveTextContent('2');
    });

    it('says a Mac reading is unavailable, with the reason, and hides it where the OS has none', async () => {
        responses = [json({ ...DETAILED, thermal: null, memory: { ...DETAILED.memory!, pressure: null }, detail_errors: { thermal: 'NSProcessInfo returned nothing' } })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        const cpu = open('CPU');
        expect(row(cpu, 'Thermal state')).toHaveTextContent('Unavailable');
        expect(row(cpu, 'Thermal state')).toHaveAttribute('title', "Thermal state can't be read on this PC: NSProcessInfo returned nothing");
        // Windows and Linux report no memory pressure, and that is not an error: no row.
        const memory = open('Memory');
        expect(within(memory).queryByText('Memory pressure')).toBeNull();
    });

    it('shows memory pressure and swap, the figures that matter on a Mac', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        const details = open('Memory');
        expect(row(details, 'In use')).toHaveTextContent('45.0/63.6 GB');
        expect(row(details, 'Available')).toHaveTextContent('18.6 GB');
        expect(row(details, 'Memory pressure')).toHaveTextContent('Warning');
        expect(row(details, 'Memory pressure')).toHaveClass('is-warning');
        expect(row(details, 'Swap used')).toHaveTextContent('614 MB / 2.0 GB');
    });

    it('says a PC has no swap file rather than 0 of 0', async () => {
        responses = [json({ ...DETAILED, memory: { ...DETAILED.memory!, swap_used_bytes: 0, swap_total_bytes: 0 } })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(row(open('Memory'), 'Swap used')).toHaveTextContent('No swap file');
    });

    it("says a GPU's memory is part of the system's when it is shared", async () => {
        responses = [json({ ...DETAILED, devices: [{ ...USAGE.devices![0], name: 'Apple M5 Pro', memory_shared: true }] })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        const details = open('GPU');
        expect(row(details, 'Device')).toHaveTextContent('Apple M5 Pro');
        expect(row(details, 'Memory in use')).toHaveTextContent('30.0 GB');
        expect(row(details, 'Memory')).toHaveTextContent('Shared with the system');
        expect(row(details, 'Memory').getAttribute('title')).toMatch(/part of the Memory figure/);
    });

    it('charts network receive and send apart, with a legend, a labelled axis and the peak', async () => {
        const net = { ...USAGE.networks![0], send_bps: 1.2e6, recv_bps: 154e3, send_history: [0, 1.2e6], recv_history: [3.1e6, 154e3] };
        responses = [json({ ...DETAILED, networks: [net] })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        const details = open('Ethernet');
        const legend = [...details.querySelectorAll('.resource-chart-key')].map((el) => el.textContent);
        // Each reading keeps its own unit, so a quiet direction never reads "0.1 Mbps".
        expect(legend).toEqual(['Receive154 Kbps', 'Send1.2 Mbps']);
        expect(details.querySelector('.resource-chart-key.is-second')).toHaveTextContent('Send');
        // The axis tops out at the minute's peak rounded up to a 1-2-5 step, not at whatever the last second was.
        expect(details.querySelector('.resource-chart-axis.is-top')).toHaveTextContent('5.0 Mbps');
        expect(row(details, 'Peak this minute')).toHaveTextContent('3.1 Mbps');
        expect(row(details, 'Adapter')).toHaveTextContent('Ethernet 3 · Realtek Gaming 2.5GbE');
        expect(details.querySelectorAll('.resource-chart-plot .resource-spark-line')).toHaveLength(2);
        expect(details.querySelector('.resource-chart-time')).toHaveTextContent('60 seconds agoNow');
    });

    it('charts disk read and write on an axis in the unit it labels', async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        const details = open('Disk');
        expect(details.querySelector('.resource-chart-axis.is-top')).toHaveTextContent('2.0 MB/s');
        expect(row(details, 'Read')).toHaveTextContent('1.4 MB/s');
        expect(row(details, 'Write')).toHaveTextContent('205 KB/s');
    });

    it("lists GAIA's own processes by what they do", async () => {
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(tile('GAIA')).toHaveTextContent(/^GAIA12%26\.2 GB$/);
        const details = open('GAIA');
        const rows = within(details).getAllByRole('row').map((r) => r.textContent);
        expect(rows).toEqual(['ProcessCPUMemory', 'GAIA backend×20.4%410 MB', 'Model runtime12%25.0 GB']);
        expect(within(details).getByRole('row', { name: /Model runtime/ })).toHaveAttribute('title', 'llama-server');
    });

    it("says GAIA's processes are unavailable, with the reason", async () => {
        responses = [json({ ...DETAILED, gaia: null, detail_errors: { gaia: 'access denied' } })];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('4.70 GHz');
        expect(tile('GAIA')).toHaveTextContent(/^GAIAUnavailable$/);
        expect(tile('GAIA').querySelector('button')).toBeNull();
    });

    it('opens nothing from a model tile, whose breakdown lives in the session panel', async () => {
        performanceResponse = json(performance([turn()]));
        renderInChat();
        await speed('41');
        expect(tile('Tokens/s').querySelector('button')).toBeNull();
    });
});

describe('a network tile holds its place', () => {
    it('keeps an adapter that goes quiet, so the tiles after it do not move', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        const adapter = (id: string, busy: boolean) => ({
            id, name: id, description: id, kind: 'network' as const,
            send_bps: 0, recv_bps: busy ? 8000 : 0, send_history: [0, 0], recv_history: busy ? [0, 8000] : [0, 0],
        });
        responses = [
            json({ ...USAGE, networks: [adapter('en0', true), adapter('en1', true)] }),
            json({ ...USAGE, networks: [adapter('en0', true), adapter('en1', false)] }),
        ];
        render(<ResourceMonitor onClose={() => {}} />);
        await screen.findByText('Network 1');
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
        expect(screen.getByText('Network 0')).toBeInTheDocument();
        expect(screen.getByText('Network 1')).toBeInTheDocument();
    });
});

describe('tile figures', () => {
    it('words a disk rate in binary units', () => {
        expect(diskUnit(0)[1]).toBe('KB/s');
        expect(diskUnit(1.4 * MIB)[1]).toBe('MB/s');
        expect(diskUnit(3 * 1024 ** 3)[1]).toBe('GB/s');
        expect(formatRate(1.4 * MIB, diskUnit(1.4 * MIB))).toBe('1.4');
    });

    it('scales a disk graph in the binary unit its label uses', () => {
        expect(diskScale([0])).toBe(MIB);
        expect(diskScale([1.4 * MIB])).toBe(2 * MIB);
        expect(diskScale([2.3 * MIB, 100])).toBe(5 * MIB);
        expect(diskScale([1.2 * 1024 ** 3])).toBe(2 * 1024 ** 3);
    });

    it('shortens token counts as the context panel does', () => {
        expect(shortTokens(412)).toBe('412');
        expect(shortTokens(1812)).toBe('1.8K');
        expect(shortTokens(18120)).toBe('18K');
        expect(shortTokens(1_200_000)).toBe('1.2M');
    });

    it('fills rows evenly instead of leaving one tile on its own row', () => {
        expect(tileLayout(9, 760)).toEqual({ columns: 5, graphs: true }); // five fit: 5 + 4
        expect(tileLayout(9, 1340)).toEqual({ columns: 5, graphs: true }); // eight fit, but 8 + 1 strands a tile
        expect(tileLayout(10, 1340)).toEqual({ columns: 5, graphs: true });
        expect(tileLayout(9, 1500)).toEqual({ columns: 9, graphs: true }); // one row once all nine fit
        expect(tileLayout(5, 760)).toEqual({ columns: 5, graphs: true });
    });

    it('drops the graphs rather than stack four rows of them', () => {
        // Four fit with graphs: nine tiles take three rows and keep them.
        expect(tileLayout(9, 640)).toEqual({ columns: 3, graphs: true });
        // Thirteen would take four; without graphs five fit, in three rows.
        expect(tileLayout(13, 640)).toEqual({ columns: 5, graphs: false });
        // A phone fits two either way.
        expect(tileLayout(10, 300)).toEqual({ columns: 2, graphs: false });
    });
});

describe('network rates', () => {
    it('words a rate the way Task Manager does', () => {
        expect(formatRate(0, rateUnit(0))).toBe('0');
        expect(formatRate(8000, rateUnit(8000))).toBe('8.0');
        expect(formatRate(160e3, rateUnit(160e3))).toBe('160');
        expect(rateUnit(1.2e6)[1]).toBe('Mbps');
        expect(formatRate(1.2e6, rateUnit(1.2e6))).toBe('1.2');
        expect(rateUnit(2.5e9)[1]).toBe('Gbps');
        // Both rates share the larger one's unit: "S: 0.1 R: 2.0 Mbps".
        expect(formatRate(96e3, rateUnit(2e6))).toBe('0.1');
    });

    it("scales the graph to the minute's peak in 1-2-5 steps, never below 100 Kbps", () => {
        expect(rateScale([0, 0])).toBe(100e3);
        expect(rateScale([120e3])).toBe(200e3);
        expect(rateScale([3.1e6, 10])).toBe(5e6);
        expect(rateScale([9e6])).toBe(10e6);
    });
});

describe('Sparkline', () => {
    it('draws newest on the right and keeps values inside the box', () => {
        const { container } = render(<Sparkline values={[-5, 50, 150]} />);
        const line = container.querySelector('.resource-spark-line')!.getAttribute('d')!;
        const points = line.split(/[ML]/).filter(Boolean).map((p) => p.trim().split(' ').map(Number));
        expect(points[points.length - 1]).toEqual([100, 2]); // 150% clamps to the top, at the right edge
        expect(points[0][1]).toBe(98); // -5% clamps to the bottom, still inside the border
        expect(points[0][0]).toBeCloseTo(((GRAPH_SLOTS - 3) / (GRAPH_SLOTS - 1)) * 100, 2);
        expect(container.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
    });

    it('scales to a given top instead of 100', () => {
        const { container } = render(<Sparkline values={[0, 50e3]} max={100e3} />);
        const line = container.querySelector('.resource-spark-line')!.getAttribute('d')!;
        expect(line.endsWith('L100.00 50.00')).toBe(true);
    });

    it('spreads a short series over the box when told how many points it holds', () => {
        const { container } = render(<Sparkline values={[0, 50, 100]} slots={3} />);
        const line = container.querySelector('.resource-spark-line')!.getAttribute('d')!;
        expect(line).toBe('M0.00 98.00 L50.00 50.00 L100.00 2.00');
    });

    it('smooths a rate without drawing a peak that was never measured', () => {
        const points: Array<[number, number]> = [[0, 98], [25, 98], [50, 2], [75, 98], [100, 98]];
        const path = smoothPath(points);
        expect(path.startsWith('M0.00 98.00 C')).toBe(true);
        // Every control point stays inside the box, between the readings it joins.
        const ys = [...path.matchAll(/[\d.]+ ([\d.]+)/g)].map((m) => Number(m[1]));
        expect(Math.min(...ys)).toBe(2);
        expect(Math.max(...ys)).toBe(98);
        expect(smoothPath(points.slice(0, 2))).toBe('M0.00 98.00 L25.00 98.00');
    });

    it('draws only the grid from a single sample', () => {
        const { container } = render(<Sparkline values={[40]} />);
        expect(container.querySelector('.resource-spark-line, .resource-spark-area')).toBeNull();
        expect(container.querySelector('.resource-spark-grid')).not.toBeNull();
    });
});
