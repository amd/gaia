// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Adding a document with Document search off doesn't first ask to download the search model. */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ensureSearchModel } from '../ensureSearchModel';
import * as api from '../../services/api';
import { ensureModel } from '../../stores/modelNeededStore';
import type { HarnessView } from '../../types';

vi.mock('../../services/api');
vi.mock('../../stores/modelNeededStore', () => ({ ensureModel: vi.fn(async () => false) }));

const mockedApi = vi.mocked(api);
const features = (documentSearch: boolean) => ({ parts: { document_search: documentSearch } }) as unknown as HarnessView;

beforeEach(() => {
    vi.clearAllMocks();
});

describe('ensureSearchModel', () => {
    it('with Document search off, lets the add go ahead to the server without asking for the model', async () => {
        mockedApi.getHarness.mockResolvedValue(features(false));
        expect(await ensureSearchModel()).toBe(true);
        expect(ensureModel).not.toHaveBeenCalled();
    });

    it('with Document search on, asks for the search model as before', async () => {
        mockedApi.getHarness.mockResolvedValue(features(true));
        expect(await ensureSearchModel()).toBe(false);
        expect(ensureModel).toHaveBeenCalledExactlyOnceWith('embedding');
    });

    it("when Features can't be read, asks for the search model as before", async () => {
        mockedApi.getHarness.mockRejectedValue(new Error('down'));
        expect(await ensureSearchModel()).toBe(false);
        expect(ensureModel).toHaveBeenCalledExactlyOnceWith('embedding');
    });
});
