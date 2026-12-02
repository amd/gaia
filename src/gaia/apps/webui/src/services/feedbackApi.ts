// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Send feedback: the backend adds system details and the chat, then posts to amd-gaia.ai. */

import type { FeedbackPreview, FeedbackPromptStatus, FeedbackRequest, FeedbackSent } from '../types/api.gen';
import { apiFetch } from './api';

/** Where the UI is running, so a report says which app it came from. */
export function feedbackSurface(): FeedbackRequest['surface'] {
    if (typeof window !== 'undefined' && 'gaiaAPI' in window) return 'desktop';
    const host = typeof location !== 'undefined' ? location.hostname : '';
    return host === 'localhost' || host === '127.0.0.1' || host === '[::1]' || host === '' ? 'browser' : 'mobile';
}

export function previewFeedback(req: FeedbackRequest): Promise<FeedbackPreview> {
    return apiFetch('POST', '/feedback/preview', req);
}

export function sendFeedback(req: FeedbackRequest): Promise<FeedbackSent> {
    return apiFetch('POST', '/feedback', req);
}

/** Whether to ask for feedback now: once per GAIA version, after real use of it. */
export function getFeedbackPrompt(): Promise<FeedbackPromptStatus> {
    return apiFetch('GET', '/feedback/prompt');
}

/** Record that the UI asked, so this version never asks again. */
export function markFeedbackPrompted(): Promise<FeedbackPromptStatus> {
    return apiFetch('POST', '/feedback/prompt');
}
