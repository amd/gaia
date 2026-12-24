// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import * as api from '../services/api';
import { ensureModel } from '../stores/modelNeededStore';
import { log } from './logger';

/**
 * Before adding a document: offer the search model's download, unless Document
 * search is off under Settings › Abilities. Then the add goes ahead and the
 * server's refusal (features_documents_off) tells the user where to turn it on,
 * rather than asking them to download a model nothing will use.
 */
export async function ensureSearchModel(): Promise<boolean> {
    try {
        const view = await api.getHarness();
        if (view.parts.document_search === false) return true;
    } catch (err) {
        log.doc.warn('Could not read Features before adding a document; checking the search model as usual', err);
    }
    return ensureModel('embedding');
}
