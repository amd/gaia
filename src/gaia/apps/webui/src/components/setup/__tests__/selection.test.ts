// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import {
    chatCandidates, extraModels, initialSelection, installedOnlyRows, mainRows, moreRows, overallFromPlan, recommendedSelection,
    chooseChat, pendingDownloads, pickChat, pickVision, resolveVision, savedVision, shortfall, skipChanges,
    toggle, tooBig, onlyTight, totals, visionSkipped, VISION_NONE,
} from '../selection';
import {
    COLD_BIG, EMBED, FLM, GEMMA, GEMMA_CHAT, GPT_OSS, QWEN, QWEN_READS, SDXL, entry, gpuStatus, plan, progress, runStatus,
} from './fixtures';
import coldStrixHalo from './coldStrixHalo.json';
import type { GpuMemoryStatus, SetupPlan } from '../../../types';

describe('the selection a plan starts from', () => {
    it('ticks what setup plans, so the recommended set is preselected', () => {
        const sel = initialSelection(COLD_BIG());
        expect([...sel.ticked].sort()).toEqual([EMBED.id, GEMMA.id, QWEN.id].sort());
        expect(sel.defaultChat).toBe(QWEN.id);
    });

    it("ticks GAIA's models already on disk, but not a skipped one", () => {
        const onDisk = entry({ id: 'Qwen3-VL-4B-Instruct-GGUF', downloaded: true, size_gb: 0 });
        const skipped = { ...GEMMA, skipped: true, selected: false, downloaded: true, size_gb: 0 };
        const sel = initialSelection(plan([QWEN, skipped, EMBED, onDisk]));
        expect(sel.ticked.has(onDisk.id)).toBe(true);
        expect(sel.ticked.has(GEMMA.id)).toBe(false);
    });

    it("splits GAIA's planned models, its other ones, and what only Lemonade has", () => {
        const catalog = [QWEN, GEMMA, EMBED, GPT_OSS, FLM];
        expect(mainRows(catalog).map((e) => e.id)).toEqual([QWEN.id, GEMMA.id, EMBED.id]);
        expect(moreRows(catalog).map((e) => e.id)).toEqual([GPT_OSS.id]);
        expect(installedOnlyRows(catalog).map((e) => e.id)).toEqual([FLM.id]);
    });
});

describe('totals against the model drive', () => {
    it('adds up only what is left to download, and what remains free after', () => {
        const p = COLD_BIG();
        expect(totals(p, initialSelection(p))).toEqual({ downloadGb: 29.6, freeGb: 412.3, afterGb: 382.7 });
    });

    it('updates on every tick', () => {
        const p = COLD_BIG();
        const sel = toggle(initialSelection(p), p.catalog!, QWEN.id, false);
        expect(totals(p, sel).downloadGb).toBe(6.3);
        expect(totals(p, toggle(sel, p.catalog!, GPT_OSS.id, true)).downloadGb).toBe(18.4);
    });

    it('counts an agent that still has to download, in megabytes, without touching the model drive', () => {
        const p = plan([EMBED]);
        const models = totals(p, initialSelection(p));
        const withAgent = totals(p, initialSelection(p), 0.012);
        expect(models.downloadGb).toBe(0.3);
        expect(withAgent.downloadGb).toBe(0.312);
        expect(withAgent.afterGb).toBe(models.afterGb);
    });

    it('never invents a size or a free-space number', () => {
        const unknownSize = { ...GPT_OSS, size_gb: null, selected: true, planned: true };
        const p = plan([EMBED, unknownSize], { disk: { path: null, free_gb: null, reserve_gb: 10, source: null } });
        const tt = totals(p, initialSelection(p));
        expect(tt).toEqual({ downloadGb: null, freeGb: null, afterGb: null });
        expect(shortfall(p, initialSelection(p))).toBeNull();
    });

    it('names how much to free and the single model whose skip makes it fit', () => {
        const p = plan([QWEN, GEMMA, EMBED], { disk: { path: 'D:\\hub', free_gb: 17, reserve_gb: 10, source: 'lemonade' } });
        expect(shortfall(p, initialSelection(p))).toMatchObject({ needGb: 29.6, freeGb: 17, freeUpGb: 22.6, drop: { id: QWEN.id } });
    });

    it('names no model when no single skip is enough', () => {
        const p = plan([QWEN, GEMMA, EMBED], { disk: { path: 'D:\\hub', free_gb: 2, reserve_gb: 10, source: 'lemonade' } });
        const short = shortfall(p, initialSelection(p));
        expect(short).not.toBeNull();
        expect(short?.drop).toBeNull();
    });

    it('warns once less than the reserve would be left', () => {
        const at = (free_gb: number) => {
            const p = plan([QWEN, GEMMA, EMBED], { disk: { path: null, free_gb, reserve_gb: 10, source: 'lemonade' } });
            return shortfall(p, initialSelection(p));
        };
        expect(at(39.6)).toBeNull();
        expect(at(39.5)).toMatchObject({ freeUpGb: 0.1 });
    });

    it('never warns with nothing to download, however full the drive', () => {
        const here = [QWEN, GEMMA, EMBED].map((e) => ({ ...e, downloaded: true, size_gb: 0 }));
        const p = plan(here, { disk: { path: null, free_gb: 0.5, reserve_gb: 10, source: 'lemonade' } });
        expect(shortfall(p, initialSelection(p))).toBeNull();
    });
});

describe('ticking and the default chat model', () => {
    it('moves the default to another usable chat model when its model is unticked', () => {
        const p = COLD_BIG();
        const sel = toggle(initialSelection(p), p.catalog!, QWEN.id, false);
        expect(sel.defaultChat).toBe(GEMMA.id);
        expect(sel.unticked.has(QWEN.id)).toBe(true);
    });

    it('leaves no default when no chat model is ticked or installed', () => {
        const p = COLD_BIG();
        let sel = toggle(initialSelection(p), p.catalog!, QWEN.id, false);
        sel = toggle(sel, p.catalog!, GEMMA.id, false);
        expect(sel.defaultChat).toBeNull();
    });

    it('keeps an installed FLM model as a chat choice with nothing ticked', () => {
        const p = plan([QWEN, GEMMA, EMBED, FLM]);
        let sel = toggle(initialSelection(p), p.catalog!, QWEN.id, false);
        sel = toggle(sel, p.catalog!, GEMMA.id, false);
        expect(chatCandidates(p.catalog!, sel.ticked).map((e) => e.id)).toEqual([FLM.id]);
        expect(sel.defaultChat).toBe(FLM.id);
    });

    it('resets to the recommended set', () => {
        const p = COLD_BIG();
        const sel = recommendedSelection(p);
        expect([...sel.ticked].sort()).toEqual([EMBED.id, GEMMA.id, QWEN.id].sort());
        expect(sel.defaultChat).toBe(QWEN.id);
    });

    it('reports an unticked vision model, the caveat being a caveat, not a block', () => {
        const p = COLD_BIG();
        expect(visionSkipped(p.catalog!, toggle(initialSelection(p), p.catalog!, GEMMA.id, false))?.id).toBe(GEMMA.id);
        expect(visionSkipped(p.catalog!, initialSelection(p))).toBeNull();
    });

    it('lists ticked models that may not fit memory', () => {
        const big = { ...QWEN, fits: false, need_gb: 27.1, capacity_gb: 16 };
        const p = plan([big, GEMMA, EMBED]);
        expect(tooBig(p.catalog!, initialSelection(p)).map((e) => e.id)).toEqual([QWEN.id]);
    });

    it('asks before a chosen chat model that fits but leaves other apps little room', () => {
        const tightGemma = { ...GEMMA_CHAT, fits: true, tight: true, need_gb: 9.0, capacity_gb: 10.7 };
        const p = plan([tightGemma, EMBED]);
        const chosen = { ...initialSelection(p), defaultChat: GEMMA.id };
        const asks = tooBig(p.catalog!, chosen);
        expect(asks.map((e) => e.id)).toEqual([GEMMA.id]);
        expect(onlyTight(asks)).toBe(true);
        // A tight model that is not the chat choice asks nothing.
        expect(tooBig(p.catalog!, { ...chosen, defaultChat: 'other' })).toEqual([]);
        expect(onlyTight([])).toBe(false);
    });
});

describe('turning the selection into choices', () => {
    it('skips unticked planned models and never skips the chat model in use', () => {
        const p = COLD_BIG();
        let sel = toggle(initialSelection(p), p.catalog!, GEMMA.id, false);
        sel = { ...sel, ticked: new Set([...sel.ticked].filter((id) => id !== QWEN.id)) };
        expect(skipChanges(p, sel)).toEqual([{ id: GEMMA.id, skipped: true }]);
    });

    it('takes a ticked model back off the skip list', () => {
        const skipped = { ...GEMMA, skipped: true, selected: false };
        const p = plan([QWEN, skipped, EMBED]);
        const sel = { ...initialSelection(p), ticked: new Set([QWEN.id, GEMMA.id, EMBED.id]) };
        expect(skipChanges(p, sel)).toEqual([{ id: GEMMA.id, skipped: false }]);
    });

    it('Skip for now skips a vision model already on disk, so setup does not test it (#10110)', () => {
        const onDisk = { ...GEMMA, downloaded: true, size_gb: 0 };
        const chat = { ...GPT_OSS, roles: ['chat' as const], planned: true, selected: true, downloaded: true, size_gb: 0 };
        const p = plan([chat, onDisk, EMBED]);
        const sel = pickVision(initialSelection(p), p.catalog!, VISION_NONE);
        // Still ticked: it stays on disk, nothing deletes it.
        expect(sel.ticked.has(GEMMA.id)).toBe(true);
        expect(skipChanges(p, sel)).toEqual([{ id: GEMMA.id, skipped: true }]);
        // Picking it again takes it back off the skip list.
        const back = { ...p, catalog: p.catalog!.map((e) => (e.id === GEMMA.id ? { ...e, skipped: true } : e)) };
        expect(skipChanges(back, pickVision(sel, back.catalog!, GEMMA.id))).toEqual([{ id: GEMMA.id, skipped: false }]);
    });

    it("Skip for now also skips Gemma on disk once the user's own chat model drops it from the plan", () => {
        const onDisk = { ...GEMMA, downloaded: true, planned: false, selected: false, size_gb: 0 };
        const chat = { ...GPT_OSS, roles: ['chat' as const], planned: true, selected: true, downloaded: true, size_gb: 0 };
        const p = plan([chat, onDisk, EMBED]);
        const sel = pickVision(initialSelection(p), p.catalog!, VISION_NONE);
        expect(skipChanges(p, sel)).toEqual([{ id: GEMMA.id, skipped: true }]);
        // Skipped already, with Skip for now still chosen: nothing to change.
        const skipped = { ...p, catalog: p.catalog!.map((e) => (e.id === GEMMA.id ? { ...e, skipped: true } : e)) };
        expect(skipChanges(skipped, pickVision(initialSelection(skipped), skipped.catalog!, VISION_NONE))).toEqual([]);
        // Picking it takes it back off.
        expect(skipChanges(skipped, pickVision(initialSelection(skipped), skipped.catalog!, GEMMA.id))).toEqual([{ id: GEMMA.id, skipped: false }]);
    });

    it('takes a removed model off the skip list when it is ticked again, so it downloads', () => {
        // Removed in Settings: on the skip list, and not one setup plans.
        const removed = { ...GPT_OSS, skipped: true, downloaded: false };
        const p = plan([QWEN, GEMMA, EMBED, removed]);
        const sel = toggle(initialSelection(p), p.catalog!, GPT_OSS.id, true);
        expect(skipChanges(p, sel)).toEqual([{ id: GPT_OSS.id, skipped: false }]);
        expect(extraModels(p, sel)).toEqual([GPT_OSS.id]);
        // Left unticked, it stays skipped.
        expect(skipChanges(p, initialSelection(p))).toEqual([]);
    });

    it("pulls ticked models setup doesn't plan beside the plan's", () => {
        const p = COLD_BIG();
        expect(extraModels(p, toggle(initialSelection(p), p.catalog!, GPT_OSS.id, true))).toEqual([GPT_OSS.id]);
        expect(extraModels(p, initialSelection(p))).toEqual([]);
    });
});



describe('overall download progress agrees with the rows', () => {
    it('counts the bytes each row shows, a resumed partial included', () => {
        // The embedder is on disk; Qwen was 7.6 GB in when this run started; Gemma is new.
        const p = plan([
            { ...QWEN, partial: true, partial_gb: 7.6, size_gb: 15.7 },
            GEMMA,
            { ...EMBED, downloaded: true, size_gb: 0 },
        ]);
        const status = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'verifying', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 9.6e9, bytes_total: 23.3e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'queued', bytes_total: 5.97e9 }),
        ]);
        const overall = overallFromPlan(status, p)!;
        expect(overall.bytes_done / 1e9).toBeCloseTo(9.9, 1);
        expect(overall.bytes_total / 1e9).toBeCloseTo(29.57, 1);
        expect(overall.percent).toBe(Math.floor((9.9 / 29.57) * 100));
    });

    it('after Stop, counts models downloaded but not yet checked as done (#8797)', () => {
        // The plan the download started from still lists them as not downloaded,
        // and a model already on disk at the run's start reports no byte counts.
        const p = plan([QWEN, EMBED, { ...EMBED, id: 'Whisper-Large-v3-Turbo', name: 'Whisper', size_gb: 1.6, full_size_gb: 1.6 }]);
        const status = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'unchecked', bytes_done: 0, bytes_total: 0 }),
            progress({ id: QWEN.id, state: 'unchecked', bytes_done: 0, bytes_total: 0 }),
            progress({ id: 'Whisper-Large-v3-Turbo', roles: ['speech'], state: 'cancelled', bytes_done: 0.56e9, bytes_total: 1.6e9 }),
        ], { state: 'cancelled' });
        const overall = overallFromPlan(status, p)!;
        const total = (QWEN.full_size_gb! + EMBED.full_size_gb! + 1.6) * 1e9;
        expect(overall.bytes_total).toBeCloseTo(total, -6);
        expect(overall.bytes_done).toBeCloseTo(total - 1.04e9, -6);
        expect(overall.percent).toBe(Math.floor(((total - 1.04e9) * 100) / total));
    });

    it('after a resume, never reads less than the rows already show (#8797)', () => {
        const p = plan([{ ...QWEN, partial: true, partial_gb: 1.0, size_gb: 22.3 }]);
        const status = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 1.1e9, bytes_total: 23.3e9 })]);
        const overall = overallFromPlan(status, p)!;
        expect(overall.bytes_done).toBe(1.1e9);
        expect(overall.bytes_total).toBe(23.3e9);
    });

    it('reads 100% when everything was already on this PC', () => {
        const p = plan([{ ...GEMMA, downloaded: true, size_gb: 0 }, { ...EMBED, downloaded: true, size_gb: 0 }]);
        const status = runStatus([progress({ id: GEMMA.id, state: 'verifying', bytes_done: 6e9, bytes_total: 6e9 })], { state: 'verifying' });
        expect(overallFromPlan(status, p)!.percent).toBe(100);
    });
});


describe('picking the chat model, and the vision model that follows it', () => {
    const OTHER_VISION = entry({ id: 'Qwen3-VL-4B-Instruct-GGUF', name: 'Qwen3 VL 4B', roles: ['vision'], chat_choice: false, gaia_model: false, size_gb: 3 });
    const P = () => plan([QWEN_READS, GEMMA_CHAT, EMBED, GPT_OSS, SDXL, OTHER_VISION]);
    const pending = (sel: ReturnType<typeof initialSelection>, p = P()) => pendingDownloads(p.catalog!, sel).map((e) => e.id);

    it("doesn't download Gemma when the chat model reads images itself", () => {
        const p = P();
        const sel = initialSelection(p);
        expect(resolveVision(p.catalog!, sel)).toBe(QWEN.id);
        expect(pending(sel)).not.toContain(GEMMA.id);
        expect(sel.unticked.has(GEMMA.id)).toBe(true);
    });

    it('preselects Gemma when the new chat model has no vision', () => {
        const p = P();
        const sel = pickChat(initialSelection(p), p.catalog!, GPT_OSS.id);
        expect(sel.defaultChat).toBe(GPT_OSS.id);
        expect(sel.chatChosen).toBe(true);
        expect(resolveVision(p.catalog!, sel)).toBe(GEMMA.id);
        expect(pending(sel)).toEqual(expect.arrayContaining([GPT_OSS.id, GEMMA.id]));
    });

    it('stops downloading the chat model it replaces, but keeps one on disk ticked', () => {
        const p = P();
        expect(pending(pickChat(initialSelection(p), p.catalog!, GPT_OSS.id))).not.toContain(QWEN.id);
        const onDisk = plan([{ ...QWEN_READS, downloaded: true, size_gb: 0 }, GEMMA_CHAT, EMBED, GPT_OSS]);
        expect(pickChat(initialSelection(onDisk), onDisk.catalog!, GPT_OSS.id).ticked.has(QWEN.id)).toBe(true);
    });

    it('drops Gemma again when the user comes back to a chat model that reads images', () => {
        const p = P();
        const away = pickChat(initialSelection(p), p.catalog!, GPT_OSS.id);
        const back = pickChat(away, p.catalog!, QWEN.id);
        expect(pending(back)).not.toContain(GEMMA.id);
        expect(pending(back)).not.toContain(GPT_OSS.id);
    });

    it('needs no second vision model when Gemma is the chat model', () => {
        const p = P();
        const sel = pickChat(initialSelection(p), p.catalog!, GEMMA.id);
        expect(resolveVision(p.catalog!, sel)).toBe(GEMMA.id);
        expect(pending(sel).filter((id) => id === GEMMA.id)).toHaveLength(1);
    });

    it("unticks image creation for a compact chat model, and doesn't put it back for a full one", () => {
        const p = P();
        const compact = pickChat(toggle(initialSelection(p), p.catalog!, SDXL.id, true), p.catalog!, GEMMA.id);
        expect(compact.ticked.has(SDXL.id)).toBe(false);
        expect(pickChat(compact, p.catalog!, QWEN.id).ticked.has(SDXL.id)).toBe(false);
    });

    it('keeps image creation ticked for a full chat model', () => {
        const p = P();
        const sel = pickChat(toggle(initialSelection(p), p.catalog!, SDXL.id, true), p.catalog!, GPT_OSS.id);
        expect(sel.ticked.has(SDXL.id)).toBe(true);
    });

    it('Skip for now drops the vision model from the download', () => {
        const p = P();
        const chat = pickChat(initialSelection(p), p.catalog!, GPT_OSS.id);
        const sel = pickVision(chat, p.catalog!, VISION_NONE);
        expect(resolveVision(p.catalog!, sel)).toBeNull();
        expect(pending(sel)).not.toContain(GEMMA.id);
        expect(sel.unticked.has(GEMMA.id)).toBe(true);
    });

    it('keeps a vision model on disk when it stops being the pick', () => {
        const p = plan([QWEN_READS, { ...GEMMA_CHAT, downloaded: true, size_gb: 0 }, EMBED, OTHER_VISION]);
        expect(pickVision(initialSelection(p), p.catalog!, OTHER_VISION.id).ticked.has(GEMMA.id)).toBe(true);
    });

    it("swaps the download when the user picks another vision model, and back on GAIA's choice", () => {
        const p = plan([GPT_OSS, GEMMA, EMBED, OTHER_VISION], { chat_model: { id: GPT_OSS.id, user_set: true, size_gb: 12.1, downloaded: false } });
        const other = pickVision(initialSelection(p), p.catalog!, OTHER_VISION.id);
        expect(pending(other, p)).toContain(OTHER_VISION.id);
        expect(pending(other, p)).not.toContain(GEMMA.id);
        const back = pickVision(other, p.catalog!, null);
        expect(pending(back, p)).toContain(GEMMA.id);
        expect(pending(back, p)).not.toContain(OTHER_VISION.id);
    });

    it('starts from the saved vision model, and treats a skipped one as Skip for now', () => {
        const chat = { id: GPT_OSS.id, user_set: true, size_gb: 12.1, downloaded: false };
        const chosen = plan([GPT_OSS, GEMMA, OTHER_VISION], { vision_model: OTHER_VISION.id, chat_model: chat });
        expect(resolveVision(chosen.catalog!, initialSelection(chosen))).toBe(OTHER_VISION.id);
        const skipped = plan([GPT_OSS, { ...GEMMA, skipped: true, selected: false }], { chat_model: chat });
        expect(initialSelection(skipped).vision).toBe(VISION_NONE);
    });
});

describe('what is saved as vision_model', () => {
    const OTHER_VISION = entry({ id: 'Qwen3-VL-4B-Instruct-GGUF', roles: ['vision'], chat_choice: false, gaia_model: false });
    const P = () => plan([QWEN_READS, GEMMA_CHAT, EMBED, GPT_OSS, OTHER_VISION]);

    it('saves nothing when the chat model does the job', () => {
        const p = P();
        expect(savedVision(p.catalog!, initialSelection(p))).toBeNull();
    });

    it("saves nothing for GAIA's own vision model beside a chat model without vision", () => {
        const p = P();
        expect(savedVision(p.catalog!, pickChat(initialSelection(p), p.catalog!, GPT_OSS.id))).toBeNull();
    });

    it("saves the user's pick when it differs from GAIA's", () => {
        const p = P();
        expect(savedVision(p.catalog!, pickVision(initialSelection(p), p.catalog!, GEMMA.id))).toBe(GEMMA.id);
        expect(savedVision(p.catalog!, pickVision(initialSelection(p), p.catalog!, OTHER_VISION.id))).toBe(OTHER_VISION.id);
    });

    it('saves nothing for Skip for now', () => {
        const p = P();
        const sel = pickVision(pickChat(initialSelection(p), p.catalog!, GPT_OSS.id), p.catalog!, VISION_NONE);
        expect(savedVision(p.catalog!, sel)).toBeNull();
    });

    it('saves an untested vision-labeled model when picked, while keeping GAIA default unchanged', () => {
        const customVl = entry({ id: 'my-vision', name: 'My vision model', gaia_model: false, downloaded: true, size_gb: 0, support: 'untested', planned: true, vision_label: true });
        const p = plan([customVl, GEMMA_CHAT, EMBED], { chat_model: { id: customVl.id, user_set: true, size_gb: 0, downloaded: true } });
        const init = initialSelection(p);
        expect(resolveVision(p.catalog!, init)).toBe(GEMMA.id);
        expect(savedVision(p.catalog!, init)).toBeNull();

        const picked = pickVision(init, p.catalog!, customVl.id);
        expect(resolveVision(p.catalog!, picked)).toBe(customVl.id);
        expect(savedVision(p.catalog!, picked)).toBe(customVl.id);
        expect(pendingDownloads(p.catalog!, picked).map((e) => e.id)).not.toContain(GEMMA.id);
    });
});

describe('reading images while chat runs on the NPU', () => {
    const NPU_GEMMA = entry({ id: 'gemma4-it-e4b-FLM', name: 'Gemma 4 E4B NPU', recipe: 'flm', roles: ['chat'], reads_images: true, gaia_model: true, size_gb: 9.1 });
    const OTHER_VISION = entry({ id: 'Qwen3-VL-4B-Instruct-GGUF', roles: ['vision'], chat_choice: false, gaia_model: false, size_gb: 3 });
    const onNpu = (chat: typeof NPU_GEMMA, extra: Partial<SetupPlan> = {}) =>
        plan([chat, GEMMA_CHAT, EMBED, OTHER_VISION], { chat_model: { id: chat.id, user_set: true, size_gb: 9.1, downloaded: false }, ...extra });

    it('lets an NPU model that reads images read them, with no second model', () => {
        const p = onNpu(NPU_GEMMA);
        const sel = initialSelection(p);
        expect(resolveVision(p.catalog!, sel)).toBe(NPU_GEMMA.id);
        expect(pendingDownloads(p.catalog!, sel).map((e) => e.id)).not.toContain(GEMMA.id);
        expect(savedVision(p.catalog!, sel)).toBeNull();
    });

    it('never loads a saved vision model beside the NPU model', () => {
        const p = onNpu(NPU_GEMMA, { vision_model: OTHER_VISION.id });
        const sel = initialSelection(p);
        expect(resolveVision(p.catalog!, sel)).toBe(NPU_GEMMA.id);
        expect(pendingDownloads(p.catalog!, sel).map((e) => e.id)).not.toContain(OTHER_VISION.id);
        expect(savedVision(p.catalog!, sel)).toBeNull();
    });

    it('keeps Skip for now on the NPU', () => {
        const p = onNpu(NPU_GEMMA);
        expect(resolveVision(p.catalog!, pickVision(initialSelection(p), p.catalog!, VISION_NONE))).toBeNull();
    });

    it('turns reading images off for an NPU model that reads none', () => {
        const p = onNpu({ ...FLM, reads_images: false });
        const sel = initialSelection(p);
        expect(resolveVision(p.catalog!, sel)).toBeNull();
        expect(pendingDownloads(p.catalog!, sel).map((e) => e.id)).not.toContain(GEMMA.id);
    });
});
