// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Which models the user ticked, and what that costs: the rules the setup
 * checklist and Settings > Models share. Pure functions over the backend's
 * plan, so the numbers shown are the backend's numbers added up, never guesses.
 */

import type { SetupCatalogEntry, SetupOverall, SetupPlan, SetupRunStatus } from '../../types';

export interface Selection {
    /** Models the user wants on this PC. */
    ticked: ReadonlySet<string>;
    /** The chat model new chats use; null when none is ticked or installed. */
    defaultChat: string | null;
    /** Models the user unticked by hand (not ones never ticked). */
    unticked: ReadonlySet<string>;
    /** The user picked the chat model themselves, now or in an earlier setup. */
    chatChosen: boolean;
    /** The model that reads images; null is GAIA's choice, `VISION_NONE` none for now. */
    vision: string | null;
    /** An image model already on the server to create images with, instead of SDXL-Turbo. */
    image?: string | null;
}

export const VISION_NONE = 'none';

export const catalogOf = (plan: SetupPlan | null): SetupCatalogEntry[] => plan?.catalog ?? [];

export const isVision = (e: SetupCatalogEntry) => e.roles.includes('vision');
/** A model the user can pick to read images: GAIA's vision models, a downloaded model
 *  that reads images, or, only with experimental backends on, one Lemonade labels vision
 *  or a model that is experimental or on an untested backend. */
export const isVisionChoice = (e: SetupCatalogEntry, experimental = false) =>
    (experimental || (!e.experimental && !e.backend_untested))
    && (isVision(e) || (!!e.downloaded && (e.reads_images || (experimental && !!e.vision_label))));
export const isEmbedding = (e: SetupCatalogEntry) => e.roles.includes('embedding');
export const isNpu = (e: SetupCatalogEntry) => e.recipe === 'flm';
/** The NPU has its own pool. For other devices, reserve room for the user's apps. */
export const modelBudget = (e: SetupCatalogEntry, plan: SetupPlan) =>
    isNpu(e) || e.capacity_gb == null || plan.capacity_gb == null ? e.capacity_gb : Math.min(plan.capacity_gb, e.capacity_gb);

export const withModelBudget = (e: SetupCatalogEntry, plan: SetupPlan): SetupCatalogEntry =>
    ({ ...e, capacity_gb: modelBudget(e, plan) });

/** No second model loads beside an NPU chat model, so it reads images itself or none do. */
export const visionOffOnNpu = (chat: SetupCatalogEntry | undefined) => !!chat && isNpu(chat) && !chat.reads_images;
/** Nothing on this PC can run it, whatever its size: not a choice to confirm. */
export const cantRunHere = (e: SetupCatalogEntry) => e.fits === false && (e.fit_code === 'npu' || e.fit_code === 'backend');
export const isOptional = (e: SetupCatalogEntry) => e.support === null;
export const canCreateImages = (chat: SetupCatalogEntry | undefined) => chat?.feature_tier !== 'compact';

/** The model that reads images for this selection: the user's, else the chat model
 *  when it can, else GAIA's vision model. Null when the user skipped it. */
export function resolveVision(catalog: SetupCatalogEntry[], sel: Selection): string | null {
    const chat = catalog.find((e) => e.id === sel.defaultChat);
    if (visionOffOnNpu(chat)) return null;
    if (sel.vision === VISION_NONE) return null;
    if (chat && isNpu(chat)) return chat.id;
    if (sel.vision) return sel.vision;
    if (chat?.reads_images) return chat.id;
    return catalog.find((e) => isVision(e) && e.gaia_model)?.id ?? null;
}

/** Ticks follow the vision pick, so a model nothing uses is never downloaded. */
function applyVision(sel: Selection, catalog: SetupCatalogEntry[]): Selection {
    const pick = resolveVision(catalog, sel);
    const ticked = new Set(sel.ticked);
    const unticked = new Set(sel.unticked);
    for (const e of catalog) {
        if (!isVision(e) || e.id === sel.defaultChat) continue;
        if (e.id === pick) {
            ticked.add(e.id);
            unticked.delete(e.id);
        } else if (!e.downloaded) {
            ticked.delete(e.id);
            unticked.add(e.id);
        }
    }
    return { ...sel, ticked, unticked };
}

/** Pick the chat model: the one it replaces stops downloading, and the jobs that
 *  depend on it follow. */
export function pickChat(sel: Selection, catalog: SetupCatalogEntry[], id: string): Selection {
    const ticked = new Set(sel.ticked);
    const previous = catalog.find((e) => e.id === sel.defaultChat);
    if (previous && !previous.downloaded) ticked.delete(previous.id);
    const entry = catalog.find((e) => e.id === id);
    if (!entry?.downloaded) ticked.add(id);
    if (!canCreateImages(entry)) {
        for (const e of catalog) if (e.roles.includes('image_creation')) ticked.delete(e.id);
    }
    return applyVision({ ...sel, ticked, defaultChat: id, chatChosen: true, vision: null }, catalog);
}

/** Pick the model that reads images; null goes back to GAIA's choice. */
export function pickVision(sel: Selection, catalog: SetupCatalogEntry[], id: string | null): Selection {
    return applyVision({ ...sel, vision: id }, catalog);
}

/** SDXL-Turbo: GAIA's own image model, the one setup can download. */
export const sdxlOf = (catalog: SetupCatalogEntry[]) => catalog.find((e) => isOptional(e) && e.roles.includes('image_creation') && !e.image_choice);

/** Image models already on the server, offered beside SDXL-Turbo. */
export const imageChoices = (catalog: SetupCatalogEntry[]) => catalog.filter((e) => e.image_choice);

/** Create images with *id*, one already on the server; null goes back to SDXL-Turbo
 *  (ticked or not by *sdxlOn*), so it downloads only when picked. */
export function pickImage(sel: Selection, catalog: SetupCatalogEntry[], id: string | null, sdxlOn = false): Selection {
    const sdxl = sdxlOf(catalog);
    const ticked = new Set(sel.ticked);
    const unticked = new Set(sel.unticked);
    if (sdxl) {
        if (id === null && sdxlOn) {
            ticked.add(sdxl.id);
            unticked.delete(sdxl.id);
        } else {
            ticked.delete(sdxl.id);
            unticked.add(sdxl.id);
        }
    }
    return { ...sel, ticked, unticked, image: id };
}

/** The image model to save, or null when the saved one stands. */
export function savedImage(plan: SetupPlan, sel: Selection): string | null {
    const catalog = catalogOf(plan);
    const chat = catalog.find((e) => e.id === sel.defaultChat);
    if (!canCreateImages(chat)) return null;
    const saved = plan.image_model ?? null;
    if (sel.image) return sel.image === saved ? null : sel.image;
    // Back on SDXL-Turbo after a server model was saved.
    const sdxl = sdxlOf(catalog);
    return saved && sdxl && sel.ticked.has(sdxl.id) && catalog.some((e) => e.image_choice && e.id === saved) ? sdxl.id : null;
}

/** What to save as `vision_model`: nothing when the chat model does the job. */
export function savedVision(catalog: SetupCatalogEntry[], sel: Selection): string | null {
    if (sel.vision === VISION_NONE) return null;
    const pick = resolveVision(catalog, sel);
    const chat = catalog.find((e) => e.id === sel.defaultChat);
    if (chat && isNpu(chat)) return null;
    const gaiaChoice = chat?.reads_images ? chat.id : catalog.find((e) => isVision(e) && e.gaia_model)?.id;
    return pick === gaiaChoice ? null : pick;
}

/** GAIA's models: what setup plans, what fits this PC, what is on disk. Shown first. */
export function mainRows(catalog: SetupCatalogEntry[]): SetupCatalogEntry[] {
    return catalog.filter((e) => e.gaia_model && (e.planned || e.recommended || e.downloaded || e.partial));
}

/** GAIA's other models the user can tick: shown behind a disclosure. */
export function moreRows(catalog: SetupCatalogEntry[]): SetupCatalogEntry[] {
    const main = new Set(mainRows(catalog).map((e) => e.id));
    return catalog.filter((e) => e.gaia_model && !main.has(e.id));
}

/** Chat models already in Lemonade that GAIA didn't plan (FLM, NPU, the user's own). */
export function installedOnlyRows(catalog: SetupCatalogEntry[]): SetupCatalogEntry[] {
    return catalog.filter((e) => !e.gaia_model && e.downloaded);
}

/** What setup downloads now, plus GAIA's models already on disk. */
export function initialSelection(plan: SetupPlan): Selection {
    const catalog = catalogOf(plan);
    const ticked = new Set(
        catalog.filter((e) => e.selected || (e.gaia_model && e.downloaded && !e.skipped)).map((e) => e.id),
    );
    const chat = catalog.find((e) => e.id === plan.chat_model.id);
    const visionSkipped = !chat?.reads_images && catalog.some((e) => isVision(e) && e.gaia_model && e.skipped);
    const image = catalog.find((e) => e.image_choice && e.id === plan.image_model)?.id ?? null;
    return applyVision(
        { ticked, defaultChat: plan.chat_model.id, unticked: new Set(), chatChosen: plan.chat_model.user_set, vision: plan.vision_model ?? (visionSkipped ? VISION_NONE : null), image },
        catalog,
    );
}

/** A new plan's selection (*fresh*), keeping what the person changed in *sel* from the
 *  plan's selection they started from (*base*): their ticks, unticks and model picks.
 *  The chat model is the new plan's unless they chose it. */
export function reseedSelection(sel: Selection, base: Selection, fresh: Selection, catalog: SetupCatalogEntry[]): Selection {
    if (sel.chatChosen) return sel;
    const ticked = new Set(fresh.ticked);
    const unticked = new Set(fresh.unticked);
    for (const id of sel.ticked) {
        if (base.ticked.has(id)) continue;
        ticked.add(id);
        unticked.delete(id);
    }
    for (const id of base.ticked) {
        if (sel.ticked.has(id) || id === fresh.defaultChat) continue;
        ticked.delete(id);
        unticked.add(id);
    }
    const vision = sel.vision !== base.vision ? sel.vision : fresh.vision;
    const image = sel.image !== base.image ? sel.image : fresh.image;
    return applyVision({ ...fresh, ticked, unticked, vision, image }, catalog);
}

/** The chat models the user can make the default: ticked, or already on this PC. */
export function chatCandidates(catalog: SetupCatalogEntry[], ticked: ReadonlySet<string>): SetupCatalogEntry[] {
    return catalog.filter((e) => e.chat_choice && (ticked.has(e.id) || e.downloaded));
}

/** Tick or untick one model, keeping the default chat model one the user can still use. */
export function toggle(sel: Selection, catalog: SetupCatalogEntry[], id: string, on: boolean): Selection {
    const ticked = new Set(sel.ticked);
    const unticked = new Set(sel.unticked);
    if (on) {
        ticked.add(id);
        unticked.delete(id);
    } else {
        ticked.delete(id);
        unticked.add(id);
    }
    const candidates = chatCandidates(catalog, ticked);
    let defaultChat = sel.defaultChat;
    if (!defaultChat || !candidates.some((e) => e.id === defaultChat)) {
        const entry = catalog.find((e) => e.id === id);
        defaultChat = on && entry?.chat_choice ? id
            : (candidates.find((e) => e.recommended) ?? candidates[0])?.id ?? null;
    }
    return { ...sel, ticked, defaultChat, unticked };
}

/** Make *id* the default chat model by the user's choice, ticking it if it isn't on disk. */
export function chooseChat(sel: Selection, catalog: SetupCatalogEntry[], id: string): Selection {
    const onDisk = catalog.find((e) => e.id === id)?.downloaded;
    return { ...sel, defaultChat: id, chatChosen: true, ticked: onDisk ? sel.ticked : new Set([...sel.ticked, id]) };
}

/** Back to the recommended set for this PC. */
export function recommendedSelection(plan: SetupPlan): Selection {
    const catalog = catalogOf(plan);
    const ticked = new Set(catalog.filter((e) => e.recommended || (e.gaia_model && e.downloaded)).map((e) => e.id));
    const candidates = chatCandidates(catalog, ticked);
    const pick = plan.recommended_model && candidates.some((e) => e.id === plan.recommended_model)
        ? plan.recommended_model
        : (candidates.find((e) => e.recommended) ?? candidates[0])?.id ?? null;
    return applyVision({ ticked, defaultChat: pick, unticked: new Set(), chatChosen: false, vision: null }, catalog);
}

/** Models the selection still has to download, largest first. */
export function pendingDownloads(catalog: SetupCatalogEntry[], sel: Selection): SetupCatalogEntry[] {
    return catalog
        .filter((e) => sel.ticked.has(e.id) && !e.downloaded)
        .sort((a, b) => (b.size_gb ?? 0) - (a.size_gb ?? 0));
}

/** A download total: megabytes under 1 GB, where a small agent would otherwise round away. */
export const roundTotal = (gb: number): number => (gb < 1 ? Math.round(gb * 1000) / 1000 : round1(gb));

export interface Totals {
    /** GB to download, the agent's included; null when a ticked model's size is unknown. */
    downloadGb: number | null;
    freeGb: number | null;
    /** Free space after the download; null when either side is unknown. */
    afterGb: number | null;
}

/** *agentGb* is an agent still to download: in the total, but not on the model drive. */
export function totals(plan: SetupPlan, sel: Selection, agentGb = 0): Totals {
    const pending = pendingDownloads(catalogOf(plan), sel);
    const sizes = pending.map((e) => e.size_gb);
    const modelsGb = sizes.every((s): s is number => s != null) ? round1(sizes.reduce((a, b) => a + b, 0)) : null;
    const freeGb = plan.disk?.free_gb ?? null;
    return {
        downloadGb: modelsGb != null ? roundTotal(modelsGb + agentGb) : null,
        freeGb,
        afterGb: modelsGb != null && freeGb != null ? round1(freeGb - modelsGb) : null,
    };
}

export interface Shortfall {
    needGb: number;
    freeGb: number;
    /** How much to free for the whole selection to fit. */
    freeUpGb: number;
    /** The largest pending model whose skip alone makes it fit, else null. */
    drop: SetupCatalogEntry | null;
}

/** The disk shortfall of the selection, as the backend's `disk_shortfall` words it; null when it fits or is unknown. */
export function shortfall(plan: SetupPlan, sel: Selection): Shortfall | null {
    // The model drive only: an agent goes to GAIA's own folder.
    const { downloadGb, freeGb } = totals(plan, sel);
    if (downloadGb == null || freeGb == null || downloadGb <= freeGb) return null;
    const freeUpGb = round1(downloadGb - freeGb);
    const drop = pendingDownloads(catalogOf(plan), sel).find((e) => e.size_gb != null && downloadGb - e.size_gb <= freeGb) ?? null;
    return { needGb: downloadGb, freeGb, freeUpGb, drop };
}

/** Ticked models (and the default chat model) that may not fit this PC's memory,
 *  and a chosen chat model that fits but leaves other apps little room: both ask first. */
export function tooBig(catalog: SetupCatalogEntry[], sel: Selection): SetupCatalogEntry[] {
    return catalog.filter((e) => (e.fits === false && (sel.ticked.has(e.id) || e.id === sel.defaultChat))
        || (e.fits === true && !!e.tight && e.id === sel.defaultChat));
}

/** An installed model only needs confirmation when it will be the chat default. */
export function fitWarnings(plan: SetupPlan, sel: Selection): SetupCatalogEntry[] {
    return tooBig(catalogOf(plan), sel)
        .filter((e) => !e.downloaded || e.id === sel.defaultChat)
        .map((e) => withModelBudget(e, plan));
}

/** Every model in *asks* fits, so the question is about room for other apps. */
export function onlyTight(asks: SetupCatalogEntry[]): boolean {
    return asks.length > 0 && asks.every((e) => e.fits === true && !!e.tight);
}

/** Vision is lost when the vision model is neither ticked nor on disk. */
export function visionSkipped(catalog: SetupCatalogEntry[], sel: Selection): SetupCatalogEntry | null {
    return catalog.find((e) => isVision(e) && e.gaia_model && !sel.ticked.has(e.id)) ?? null;
}

/** The skip-list changes that turn `plan` (after any chat-model change) into the selection. */
export function skipChanges(plan: SetupPlan, sel: Selection): Array<{ id: string; skipped: boolean }> {
    const changes: Array<{ id: string; skipped: boolean }> = [];
    for (const e of catalogOf(plan)) {
        // The chat model in use is never skipped: setup would then have none.
        if (e.id === plan.chat_model.id) {
            if (e.skipped && (e.planned || sel.ticked.has(e.id))) changes.push({ id: e.id, skipped: false });
            continue;
        }
        // Skip for now leaves a vision model on disk ticked, planned or not: say so, or setup tests it.
        const visionOff = sel.vision === VISION_NONE && isVision(e) && e.downloaded;
        if (!e.planned && !visionOff) {
            // A model removed earlier is on the skip list, which drops it from
            // every download: ticking it again takes it off.
            if (e.skipped && sel.ticked.has(e.id)) changes.push({ id: e.id, skipped: false });
            continue;
        }
        const want = sel.ticked.has(e.id) && !visionOff;
        if (!want && !e.skipped) changes.push({ id: e.id, skipped: true });
        if (want && e.skipped) changes.push({ id: e.id, skipped: false });
    }
    return changes;
}

/** Search can share memory with chat. Preview its proposed download before saving either choice. */
export function searchChange(plan: SetupPlan, sel: Selection) {
    const catalog = catalogOf(plan);
    return skipChanges(plan, sel).find((c) => catalog.some((e) => e.id === c.id && isEmbedding(e)));
}

/** Ticked models setup doesn't plan and that aren't on disk: pulled beside the plan's. */
export function extraModels(plan: SetupPlan, sel: Selection): string[] {
    return catalogOf(plan).filter((e) => sel.ticked.has(e.id) && !e.planned && !e.downloaded).map((e) => e.id);
}

/**
 * The download's overall progress, from the same bytes the rows show: a model
 * on disk (ready, being checked, or kept unchecked after Stop) counts whole,
 * and a partial one counts what it has. The plan supplies a size a row lacks.
 */
export function overallFromPlan(status: SetupRunStatus, plan: SetupPlan | null): SetupOverall | undefined {
    const rows = (status.models ?? []).filter((m) => m.state !== 'skipped');
    if (rows.length === 0) return status.overall;
    let done = 0;
    let total = 0;
    for (const m of rows) {
        const entry = plan?.catalog?.find((e) => e.id === m.id);
        const size = m.bytes_total || (entry?.full_size_gb ?? 0) * 1e9;
        total += size;
        done += m.state === 'ready' || m.state === 'verifying' || m.state === 'unchecked' ? size : Math.min(size, m.bytes_done);
    }
    return {
        bytes_done: done,
        bytes_total: total,
        speed_bps: status.overall?.speed_bps ?? 0,
        eta_s: null,
        percent: total > 0 ? Math.floor((done * 100) / total) : 100,
        failed: rows.filter((m) => m.state === 'failed').length,
    };
}

function round1(n: number): number {
    return Math.round(n * 10) / 10;
}
