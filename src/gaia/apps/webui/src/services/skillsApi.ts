// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Added skills: put one in from a file, set it up, and see what it may do and did. */

import type {
    AddedSkills, SessionSkillLevels, SkillAccess, SkillActivity, SkillCheckState, SkillCodeTrust, SkillFilesSetting,
    SkillLinkAddResponse, SkillLinkPreviewResponse, SkillReviewModel, SkillSetup, SkillSetupRequest,
} from '../types/api.gen';
import { getApiBase } from '../utils/apiBase';
import { log } from '../utils/logger';
import { noteBackendAnswer } from '../stores/uiAuthStore';
import { ApiError, UI_HEADER, apiFetch, getFriendlyError, parseErrorBody, parseErrorFields, parseErrorStatus, shownErrorDetail } from './apiFetch';

export type SkillLevel = 'off' | 'read-only' | 'read-write';

const at = (name: string) => `/skills/${encodeURIComponent(name)}`;

async function postForm<T>(path: string, form: FormData): Promise<T> {
    const url = `${getApiBase()}${path}`;
    log.api.info(`POST ${url}`);
    const res = await fetch(url, { method: 'POST', headers: UI_HEADER, body: form });
    if (!res.ok) {
        const text = await res.text().catch(() => '');
        log.api.error(`POST ${url} - HTTP ${res.status}`, { errorText: text });
        noteBackendAnswer(res.status, text);
        const detail = shownErrorDetail(text);
        throw new ApiError(getFriendlyError(res.status, detail), res.status, detail, parseErrorStatus(text), parseErrorFields(text), parseErrorBody(text));
    }
    noteBackendAnswer(res.status);
    return await res.json() as T;
}

export const getSkillFiles = (): Promise<SkillFilesSetting> => apiFetch('GET', '/skills/files');

export const setSkillFiles = (enabled: boolean): Promise<SkillFilesSetting> => apiFetch('PUT', '/skills/files', { enabled });

/** Which model will read a skill's files if one is dropped now. */
export const getSkillReviewer = (): Promise<SkillReviewModel> => apiFetch('GET', '/skills/package/reviewer');

export function previewSkillPackage(file: File): Promise<SkillLinkPreviewResponse> {
    const form = new FormData();
    form.append('file', file);
    return postForm('/skills/package/preview', form);
}

export function addSkillPackage(file: File, pin: string, names: string[], replace: string[]): Promise<SkillLinkAddResponse> {
    const form = new FormData();
    form.append('file', file);
    form.append('pin', pin);
    names.forEach((n) => form.append('names', n));
    replace.forEach((n) => form.append('replace', n));
    // Turns scripts on only for a skill whose safety check passed; the server decides.
    form.append('allow_code', 'true');
    return postForm('/skills/package/add', form);
}

export const getSkillPackageCheck = (id: string): Promise<SkillCheckState> =>
    apiFetch('GET', `/skills/package/checks/${encodeURIComponent(id)}`);

export const listAddedSkills = (): Promise<AddedSkills> => apiFetch('GET', '/skills/added');

export const getSkillSetup = (name: string): Promise<SkillSetup> => apiFetch('GET', `${at(name)}/setup`);

export const runSkillSetup = (name: string, body: Partial<SkillSetupRequest> & Pick<SkillSetupRequest, 'action'>): Promise<SkillSetup> =>
    apiFetch('POST', `${at(name)}/setup`, body);

export const getSkillActivity = (name: string): Promise<SkillActivity> => apiFetch('GET', `${at(name)}/activity`);

export const getSkillAccess = (name: string): Promise<SkillAccess> => apiFetch('GET', `${at(name)}/access`);

export const setSkillAccess = (name: string, level: SkillLevel, confirmed = false): Promise<SkillAccess> =>
    apiFetch('PUT', `${at(name)}/access`, { level, confirmed });

export const dropSkillAlwaysRun = (name: string, action: string, allChanges: boolean): Promise<SkillAccess> =>
    apiFetch('DELETE', `${at(name)}/always-run?${allChanges ? 'all_changes=true' : `action=${encodeURIComponent(action)}`}`);

export const sortSkillCommand = (name: string, id: string, kind: 'read' | 'change', confirmed = false): Promise<SkillAccess> =>
    apiFetch('PUT', `${at(name)}/commands/${encodeURIComponent(id)}`, { kind, confirmed });

export const replaceBuiltIn = (name: string, chosen: boolean): Promise<SkillAccess> =>
    apiFetch('PUT', `${at(name)}/use-instead`, { chosen });

export const trustSkillCode = (name: string): Promise<SkillCodeTrust> => apiFetch('POST', `${at(name)}/trust-code`);

export const getChatSkillLevels = (sessionId: string): Promise<SessionSkillLevels> =>
    apiFetch('GET', `/sessions/${encodeURIComponent(sessionId)}/environment/skills`);

export const setChatSkillLevel = (sessionId: string, skill: string, level: SkillLevel | null): Promise<SessionSkillLevels> =>
    apiFetch('PUT', `/sessions/${encodeURIComponent(sessionId)}/environment/skills`, { skill, level });
