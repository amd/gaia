// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type {
    AddedSkills,
    SessionSkillLevels,
    SkillAccess,
    SkillActivity,
    SkillCheckState,
    SkillCodeTrust,
    SkillFilesSetting,
    SkillLinkAddResponse,
    SkillLinkPreviewResponse,
    SkillReviewModel,
    SkillSetup,
    SkillSetupRequest,
} from '@webui/types/api.gen';

import { ENDPOINTS, fillPath } from './constants';

export type SkillLevel = 'off' | 'read-only' | 'read-write';

/** A skill's zip, already copied onto this phone's own storage so it can be sent twice. */
export interface SkillFile {
    uri: string;
    name: string;
}

/** Added skills: put one in from a file, set it up, and see what it may do and did. */
export interface SkillsClient {
    listAdded(signal?: AbortSignal): Promise<AddedSkills>;
    getFiles(signal?: AbortSignal): Promise<SkillFilesSetting>;
    setFiles(enabled: boolean): Promise<SkillFilesSetting>;
    /** Which model will read a skill's files if one is added now. */
    getReviewer(signal?: AbortSignal): Promise<SkillReviewModel>;
    preview(file: SkillFile, signal?: AbortSignal): Promise<SkillLinkPreviewResponse>;
    getCheck(checkId: string, signal?: AbortSignal): Promise<SkillCheckState>;
    /** `replace` names the ones whose copy from somewhere else the person agreed to replace. */
    add(file: SkillFile, pin: string, names: string[], replace: string[]): Promise<SkillLinkAddResponse>;
    remove(name: string): Promise<void>;
    getSetup(name: string, signal?: AbortSignal): Promise<SkillSetup>;
    runSetup(name: string, request: SkillSetupRequest): Promise<SkillSetup>;
    getAccess(name: string, signal?: AbortSignal): Promise<SkillAccess>;
    getActivity(name: string, signal?: AbortSignal): Promise<SkillActivity>;
    /** Raising to read-write answers 409 `confirm` unless `confirmed`. */
    setLevel(name: string, level: SkillLevel, confirmed?: boolean): Promise<SkillAccess>;
    dropAlwaysRun(name: string, action: string, allChanges: boolean): Promise<SkillAccess>;
    sortCommand(name: string, commandId: string, kind: 'read' | 'change', confirmed?: boolean): Promise<SkillAccess>;
    useInstead(name: string, chosen: boolean): Promise<SkillAccess>;
    trustCode(name: string): Promise<SkillCodeTrust>;
    getChatLevels(sessionId: string, signal?: AbortSignal): Promise<SessionSkillLevels>;
    /** `null` puts the chat back on the skill's own level. */
    setChatLevel(sessionId: string, skill: string, level: SkillLevel | null): Promise<SessionSkillLevels>;
}

type SendJson = <T>(method: string, path: string, body?: unknown, signal?: AbortSignal) => Promise<T>;

function skillForm(file: SkillFile): FormData {
    const form = new FormData();
    // React Native's own form file: read from disk by the transport.
    form.append('file', { uri: file.uri, name: file.name, type: 'application/zip' } as unknown as Blob);
    return form;
}

export function createSkillsClient(send: SendJson): SkillsClient {
    const at = (endpoint: string, name: string) => fillPath(endpoint, { name });
    return {
        listAdded: (signal) => send('GET', ENDPOINTS.skillsAdded, undefined, signal),
        getFiles: (signal) => send('GET', ENDPOINTS.skillFiles, undefined, signal),
        setFiles: (enabled) => send('PUT', ENDPOINTS.skillFiles, { enabled }),
        getReviewer: (signal) => send('GET', ENDPOINTS.skillReviewer, undefined, signal),
        preview: (file, signal) => send('POST', ENDPOINTS.skillPreview, skillForm(file), signal),
        getCheck: (checkId, signal) => send('GET', fillPath(ENDPOINTS.skillCheck, { check_id: checkId }), undefined, signal),
        add(file, pin, names, replace) {
            const form = skillForm(file);
            form.append('pin', pin);
            for (const name of names) form.append('names', name);
            for (const name of replace) form.append('replace', name);
            // Turns scripts on only for a skill whose safety check passed; the PC decides.
            form.append('allow_code', 'true');
            return send('POST', ENDPOINTS.skillAdd, form);
        },
        remove: (name) => send('DELETE', at(ENDPOINTS.skill, name)),
        getSetup: (name, signal) => send('GET', at(ENDPOINTS.skillSetup, name), undefined, signal),
        runSetup: (name, request) => send('POST', at(ENDPOINTS.skillSetup, name), request),
        getAccess: (name, signal) => send('GET', at(ENDPOINTS.skillAccess, name), undefined, signal),
        getActivity: (name, signal) => send('GET', at(ENDPOINTS.skillActivity, name), undefined, signal),
        setLevel: (name, level, confirmed = false) => send('PUT', at(ENDPOINTS.skillAccess, name), { level, confirmed }),
        dropAlwaysRun: (name, action, allChanges) =>
            send('DELETE', `${at(ENDPOINTS.skillAlwaysRun, name)}?${allChanges ? 'all_changes=true' : `action=${encodeURIComponent(action)}`}`),
        sortCommand: (name, commandId, kind, confirmed = false) =>
            send('PUT', fillPath(ENDPOINTS.skillCommand, { name, command_id: commandId }), { kind, confirmed }),
        useInstead: (name, chosen) => send('PUT', at(ENDPOINTS.skillUseInstead, name), { chosen }),
        trustCode: (name) => send('POST', at(ENDPOINTS.skillTrustCode, name)),
        getChatLevels: (sessionId, signal) =>
            send('GET', fillPath(ENDPOINTS.sessionSkills, { session_id: sessionId }), undefined, signal),
        setChatLevel: (sessionId, skill, level) =>
            send('PUT', fillPath(ENDPOINTS.sessionSkills, { session_id: sessionId }), { skill, level }),
    };
}
