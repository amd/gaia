// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import { DownloadConfirmation } from '../components/setup/DownloadConfirmation';
import * as api from '../services/api';
import type { SetupConfirm } from '../types';

interface Question {
    model: string;
    detail: SetupConfirm;
    answer: (yes: boolean) => void;
}

/** Keep each system download's flags together until the user answers its own warning. */
export function useModelDownload() {
    const [question, setQuestion] = useState<Question | null>(null);
    // Closing the caller or replacing the question must never approve a download.
    useEffect(() => () => question?.answer(false), [question]);

    const requestDownload = useCallback(async (...args: [model: string, force?: boolean, loadAfter?: boolean]) => {
        try {
            await api.downloadModel(...args);
        } catch (error) {
            const detail = api.setupConfirmFrom(error);
            if (detail?.code !== 'low_disk' || detail.acknowledge !== 'acknowledge_low_disk') throw error;
            const [model, force = false, loadAfter = false] = args;
            const proceed = await new Promise<boolean>((answer) => setQuestion({ model, detail, answer }));
            if (!proceed) return false;
            await api.downloadModel(model, force, loadAfter, true);
        }
        return true;
    }, []);

    const answer = (yes: boolean) => {
        question?.answer(yes);
        setQuestion(null);
    };
    const downloadPrompt = question && (
        <DownloadConfirmation
            model={question.model}
            detail={question.detail}
            onConfirm={() => answer(true)}
            onCancel={() => answer(false)}
        />
    );
    return { requestDownload, downloadPrompt };
}
