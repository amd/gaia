// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { FlagshipAgent } from './index';

/** How much of the GAIA agent runs (src/gaia/harness_modes.json). */
export type HarnessModeId = 'light' | 'balanced' | 'full';

export type HarnessPartId = 'memory' | 'document_search' | 'image_reading' | 'web' | 'skills' | 'pictures' | 'media' | 'email' | 'helpers' | 'full_model_server';

export type HarnessParts = Record<HarnessPartId, boolean>;

/** Why a part isn't reliable on the chat model: it failed GAIA's tests for it, or has no passing test yet. */
export type UnreliableReason = 'failed_tests' | 'not_tested';

/** Why Automatic picked its mode: the PC's RAM, the chat model, RAM GAIA couldn't read, or a cloud chat model. */
export type HarnessAutoReason = 'ram' | 'model' | 'unknown_ram' | 'cloud';

/** GET/PUT /api/harness. */
export interface HarnessView {
    /** The mode in effect, whether chosen or automatic. */
    mode: HarnessModeId;
    /** Nobody chose the mode: GAIA picked it for this PC. */
    auto: boolean;
    auto_reason: HarnessAutoReason | null;
    /** What Automatic picks on this PC. */
    recommended: HarnessModeId;
    /** Why: this PC's memory, its chat model, memory that couldn't be read, or a cloud chat model. */
    recommended_reason: HarnessAutoReason;
    /** Installed RAM in GiB, or null when it couldn't be read. */
    ram_gb: number | null;
    /** Display name of the chat model. */
    chat_model: string | null;
    /** False when the chat model has no text-only build, so turning Image reading off saves no memory. */
    image_reading_available: boolean;
    /** Document search loads the search model. Native Memory doesn't use it. */
    embedder_mb: number;
    /** Parts switched away from the mode. */
    overrides: Partial<HarnessParts>;
    /** Whether each part runs: the mode, what Automatic adds, then overrides. */
    parts: HarnessParts;
    /** The same before the overrides: what a change is made against. */
    base: HarnessParts;
    /** Parts Automatic left out because of the chat model, not this PC's memory. */
    model_off: HarnessPartId[];
    /** Parts that aren't reliable on the chat model, whether on or off. */
    unreliable: Partial<Record<HarnessPartId, UnreliableReason>>;
    /** GAIA's feature tests ran on this chat model at this size. */
    measured: boolean;
    part_ids: HarnessPartId[];
    modes: Record<HarnessModeId, HarnessParts>;
    applies_to: Record<HarnessPartId, FlagshipAgent[]>;
    harness: FlagshipAgent;
    /** Memory saved compared with Full, for the agent in use. */
    saved_mb: number;
    mode_saved_mb: Record<HarnessModeId, number>;
    /** A chat is answering, so a change now would be refused. */
    busy: boolean;
    /** GAIA chose a mode other than Full by itself and the user hasn't been told yet. */
    notice: boolean;
    /** PUT only: models the backend couldn't unload; the change is saved anyway. */
    not_freed?: string[];
    /** PUT only: the chat model swapped for its text-only build or back. */
    chat_model_changed?: { from: string; to: string } | null;
}

/** What Automatic changed when the chat model was switched. */
export interface FeaturesChanged {
    mode: HarnessModeId;
    reason: HarnessAutoReason | null;
    turned_on: HarnessPartId[];
    turned_off: HarnessPartId[];
}

export interface HarnessUpdate {
    /** `auto` hands the choice back to GAIA. */
    mode: HarnessModeId | 'auto';
    /** Relative to the mode in effect. */
    overrides: Partial<HarnessParts>;
}
