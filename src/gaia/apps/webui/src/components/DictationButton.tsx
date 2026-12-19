// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { Mic, Square, X } from 'lucide-react';
import { useT } from '../i18n/useT';
import { dictate } from '../services/speechApi';
import { useReadAloudStore } from '../stores/readAloudStore';

const dictationSeconds = 60;
const sampleRate = 16000;
const sampleLimit = dictationSeconds * sampleRate;

export function toPcm(input: Float32Array) {
    const samples = new Int16Array(Math.min(sampleLimit, input.length));
    for (let i = 0; i < samples.length; i++) {
        samples[i] = Math.round(Math.min(1, Math.max(-1, input[i])) * 32767);
    }
    return samples;
}

type Capture = {
    controller: AbortController;
    stream?: MediaStream;
    recorder?: MediaRecorder;
    timer?: ReturnType<typeof setTimeout>;
    clock?: ReturnType<typeof setInterval>;
    reachedLimit?: boolean;
};

function release(job: Capture) {
    clearTimeout(job.timer);
    clearInterval(job.clock);
    if (job.recorder?.state === 'recording') job.recorder.stop();
    job.stream?.getTracks().forEach((track) => track.stop());
}

export function DictationButton({ onText }: { onText: (text: string) => void }) {
    const t = useT();
    const current = useRef<Capture | null>(null);
    const [status, setStatus] = useState<'idle'|'waiting'|'listening'|'recognizing'>('idle');
    const [error, setError] = useState('');
    const [remaining, setRemaining] = useState(dictationSeconds);
    useEffect(() => () => {
        const job = current.current;
        current.current = null;
        if (job) {
            job.controller.abort();
            release(job);
        }
    }, []);

    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') return null;
    const click = async () => {
        const active = current.current;
        if (active) {
            if (active.recorder?.state === 'recording') {
                active.recorder.stop();
            } else {
                current.current = null;
                active.controller.abort();
                release(active);
                setStatus('idle');
            }
            return;
        }
        const job: Capture = { controller: new AbortController() };
        current.current = job;
        setError('');
        setStatus('waiting');
        useReadAloudStore.getState().stop();
        const finish = (problem = '') => {
            release(job);
            if (current.current !== job) return;
            current.current = null;
            setStatus('idle');
            setError(problem);
        };
        try {
            job.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true } });
            if (current.current !== job) { release(job); return; }
            const recorder = job.recorder = new MediaRecorder(job.stream);
            const parts: Blob[] = [];
            recorder.ondataavailable = (event) => parts.push(event.data);
            recorder.onerror = () => finish(t('composer.micError'));
            recorder.onstop = async () => {
                release(job);
                if (current.current !== job) return;
                setStatus('recognizing');
                try {
                    const ctx = new OfflineAudioContext(1, 1, sampleRate);
                    const audio = await ctx.decodeAudioData(await new Blob(parts).arrayBuffer());
                    const input = audio.getChannelData(0);
                    const text = await dictate(toPcm(input), job.controller.signal);
                    if (current.current === job) onText(text);
                    finish(job.reachedLimit || input.length > sampleLimit ? t('composer.dictationLimit') : '');
                } catch (e) {
                    finish(e instanceof Error ? e.message : t('composer.micError'));
                }
            };
            recorder.start();
            const start = performance.now();
            setRemaining(dictationSeconds);
            setStatus('listening');
            job.clock = setInterval(() => {
                setRemaining(Math.max(0, dictationSeconds - Math.floor((performance.now() - start) / 1000)));
            }, 1000);
            job.timer = setTimeout(() => {
                if (recorder.state === 'recording') {
                    job.reachedLimit = true;
                    recorder.stop();
                }
            }, dictationSeconds * 1000);
        } catch {
            finish(t('composer.micError'));
        }
    };
    const Icon = status === 'idle' ? Mic : status === 'listening' ? Square : X;
    const label = status === 'idle' ? t('composer.dictate') : status === 'listening' ? t('composer.finishVoice') : t('composer.cancelVoice');
    return <>
        <button type="button" className="composer-icon-btn dictation-control" onClick={click}
            title={label} aria-label={label} aria-pressed={status === 'listening'}>
            <Icon size={status === 'listening' ? 12 : 16} fill={status === 'listening' ? 'currentColor' : 'none'} />
            {status === 'listening' && <span aria-hidden="true" dir="ltr">
                {Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, '0')}
            </span>}
        </button>
        {status !== 'idle' && <span role="status" className="dictation-status">
            {status === 'listening' ? t('composer.listening') : status === 'waiting' ? t('composer.waitingMic') : t('composer.recognizing')}
        </span>}
        {error && <span className="dictation-alert" role="alert">{error}</span>}
    </>;
}
