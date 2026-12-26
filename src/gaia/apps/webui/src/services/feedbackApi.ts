// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Send feedback: the backend adds the app details and attachments, then posts to amd-gaia.ai. */

import type { FeedbackPreview, FeedbackRequest, FeedbackSent } from '../types/api.gen';
import { apiFetch } from './api';

/** Feedback is sent from the PC running GAIA only: attachments can hold its logs. */
export function canSendFeedback(): boolean {
    return feedbackSurface() === 'desktop' || ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
}

/** Where the UI is running, so a report says which app it came from. */
export function feedbackSurface(): 'desktop' | 'browser' {
    return 'gaiaAPI' in window ? 'desktop' : 'browser';
}

export function previewFeedback(req: FeedbackRequest): Promise<FeedbackPreview> {
    return apiFetch('POST', '/feedback/preview', req);
}

/** Send the snapshot a preview showed. */
export function sendFeedback(token: string, sessionId: string | null): Promise<FeedbackSent> {
    return apiFetch('POST', '/feedback', { token, session_id: sessionId });
}
