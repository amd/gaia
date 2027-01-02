// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** When a download leaves the model drive too full, and how every screen says so. */

import type { SetupConfirm } from '../../types';
import type { Translate } from '../../i18n/useT';
import { formatSize, ltrIn } from './format';

/** "C:" from "C:\Users\me\.cache\huggingface\hub"; the folder itself elsewhere. */
export function driveName(path: string | null): string | null {
    if (!path) return null;
    const win = /^([A-Za-z]:)[\\/]/.exec(path);
    return win ? win[1] : path;
}

export interface DiskShort {
    needGb: number;
    freeGb: number;
    /** What the download should leave free: the backend's reserve. */
    reserveGb: number;
    /** How much to free to keep the reserve. */
    freeUpGb: number;
}

/** The backend's `disk_shortage_gb`: null when there is room, nothing to download, or a side is unknown. */
export function diskShort(needGb: number | null, freeGb: number | null, reserveGb: number): DiskShort | null {
    if (!needGb || freeGb == null) return null;
    const freeUpGb = Math.round((needGb + reserveGb - freeGb) * 10) / 10;
    return freeUpGb > 0 ? { needGb, freeGb, reserveGb, freeUpGb } : null;
}

interface Wording {
    /** "C:"; the model drive when unknown. */
    drive?: string | null;
    /** The one model whose skip clears the warning. */
    drop?: { name: string; size_gb: number | null } | null;
    /** What besides freeing space would help, where it would. */
    otherwise?: 'untick' | 'customize';
}

/** "This download leaves only 100 MB free on C:. Free 9.9 GB to keep 10.0 GB spare, or untick …" */
export function diskShortText(short: DiskShort, t: Translate, { drive, drop, otherwise }: Wording = {}): string {
    const size = (gb: number) => ltrIn(t.locale, formatSize(gb));
    const where = { drive: drive ? ltrIn(t.locale, drive) : t('setup.summary.theDrive') };
    const fits = short.needGb <= short.freeGb;
    const lead = fits
        ? t('setup.summary.leaves', { ...where, left: size(short.freeGb - short.needGb) })
        : t('setup.summary.short', { ...where, need: size(short.needGb), free: size(short.freeGb) });
    const room = { freeUp: size(short.freeUpGb), reserve: size(short.reserveGb) };
    // On a drive already under the reserve, no smaller choice clears the warning.
    const choiceHelps = !fits || short.freeGb >= short.reserveGb;
    const advice = drop ? t('setup.summary.freeUpDrop', { ...room, name: drop.name, saves: size(drop.size_gb ?? 0) })
        : otherwise === 'untick' && choiceHelps ? t('setup.summary.freeUpUntick', room)
            : otherwise === 'customize' && choiceHelps ? t('setup.summary.freeUpCustomize', room)
                : t('setup.summary.freeUp', room);
    return `${lead} ${advice}`;
}

/** Use the measured drive and reserve from the server, even when the plan is stale. */
export function diskWarningText(detail: SetupConfirm, t: Translate): string {
    const { need_gb: needGb, free_gb: freeGb, reserve_gb: reserveGb, free_up_gb: freeUpGb } = detail;
    if (detail.code !== 'low_disk' || needGb == null || freeGb == null || reserveGb == null || freeUpGb == null) {
        return detail.message;
    }
    return diskShortText({ needGb, freeGb, reserveGb, freeUpGb }, t, { drive: driveName(detail.path ?? null) });
}

/** The question's title: the download doesn't fit, or fits and leaves little. */
export function diskShortTitle(needGb: number | null | undefined, freeGb: number | null | undefined, t: Translate): string {
    return t(needGb != null && freeGb != null && needGb <= freeGb ? 'setup.confirm.littleDiskTitle' : 'setup.confirm.lowDiskTitle');
}
