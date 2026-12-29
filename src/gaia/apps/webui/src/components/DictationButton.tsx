// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { AudioLines, Mic, Square, X } from 'lucide-react';
import { useT } from '../i18n/useT';
import { dictate } from '../services/speechApi';
import { usePickedElementsStore } from '../stores/pickedElementsStore';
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
    context?: AudioContext;
    monitor?: ReturnType<typeof setInterval>;
    send?: boolean;
    detachMic?: () => void;
    command?: boolean;
};

function release(job: Capture) {
    job.detachMic?.();
    job.detachMic = undefined;
    clearTimeout(job.timer);
    clearInterval(job.clock);
    clearInterval(job.monitor);
    if (job.context) {
        void job.context.close();
        job.context = undefined;
    }
    if (job.recorder?.state === 'recording') job.recorder.stop();
    job.stream?.getTracks().forEach((track) => track.stop());
}

// A command owns the mic for one utterance. A pause before the first
// word, losing the device or reaching the cap must never submit a command.
function listenForPause(job: Capture, stream: MediaStream, onQuiet: () => void, onSpeech: () => void) {
    const context = job.context = new AudioContext();
    const analyser = context.createAnalyser();
    analyser.fftSize = 2048;
    context.createMediaStreamSource(stream).connect(analyser);
    const frame = new Float32Array(analyser.fftSize);
    let voiced = 0;
    let quiet = 0;
    job.monitor = setInterval(() => {
        if (job.recorder?.state !== 'recording') return;
        analyser.getFloatTimeDomainData(frame);
        let power = 0;
        for (const sample of frame) power += sample * sample;
        if (power > frame.length * 0.012 ** 2) {
            if (++voiced === 5) onSpeech();
            quiet = 0;
        } else if (++quiet >= 30 && voiced >= 5) {
            job.send = true;
            job.recorder.stop();
        } else if (quiet >= 200) {
            onQuiet();
        }
    }, 50);
}

// Whisper can mishear "Claude". Offer a correction only in navigation
// commands. Never substitute an app name in dictated or quoted content.
function ambiguousApp(text: string) {
    if (!/^(?:(?:please|could you|can you) )?(?:(?:switch|open|select|go to) |in \w+,? (?:open|switch to|select|go to) )/i.test(text)) return;
    if (/\b(?:type|write|say|dictate|paste|send|enter|insert|message)\b|["“”]/i.test(text)) return;
    // Require a Claude view as well as an app position. "Open cloud storage"
    // and "In Cloud, open files" must remain ordinary commands.
    const start = /(?:^|[.,!?] +(?:then )?| then |^(?:please|could you|can you) )/i.source;
    const routes = [
        /switch (claw|cloud|clod)(?= to (?:code|chats?)\b)/i,
        /in (claw|cloud|clod)(?=,? (?:open|switch to|select|go to) (?:the )?(?:code|chats?)\b)/i,
        /(?:open|switch to|select|go to) (?:the )?(?:code|chats?)(?: tab| mode)? in (claw|cloud|clod)(?=$|[.,!?]| then | app\b)/i,
    ];
    for (const route of routes) {
        const match = new RegExp(start + route.source, 'i').exec(text);
        if (match) {
            const end = match.index + match[0].length;
            return { text, index: end - match[1].length, end };
        }
    }
}

interface DictationProps {
    onText: (text: string) => void;
    onCommand?: (text: string) => void;
}

export function DictationButton({ onText, onCommand }: DictationProps) {
    const picked = usePickedElementsStore((state) => state.chips.length > 0);
    const callbacks = useRef({ onText, onCommand });
    callbacks.current = { onText, onCommand: picked ? undefined : onCommand };
    const [review, setReview] = useState<ReturnType<typeof ambiguousApp>>();
    const [command, setCommand] = useState(false);
    const t = useT();
    const current = useRef<Capture | null>(null);
    const [status, setStatus] = useState<'idle'|'waiting'|'listening'|'recognizing'>('idle');
    const [error, setError] = useState('');
    const [heardSpeech, setHeardSpeech] = useState(false);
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
    const click = async (voice = false) => {
        const active = current.current;
        if (active) {
            if (!active.command && active.recorder?.state === 'recording') {
                active.recorder.stop();
            } else {
                current.current = null;
                active.controller.abort();
                release(active);
                setStatus('idle');
            }
            return;
        }
        setHeardSpeech(false);
        setCommand(voice);
        const job: Capture = { controller: new AbortController(), command: voice };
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
                    const limited = job.reachedLimit || input.length > sampleLimit;
                    const spokenReply = Boolean(voice && job.send && !limited && callbacks.current.onCommand);
                    const text = await dictate(toPcm(input), job.controller.signal, spokenReply);
                    if (current.current !== job) return;
                    const commandText = text.trim();
                    if (voice && !commandText) { finish(t('composer.noVoice')); return; }
                    if (spokenReply && callbacks.current.onCommand) {
                        const suggestion = ambiguousApp(commandText);
                        if (suggestion) setReview(suggestion);
                        else callbacks.current.onCommand(commandText);
                    } else {
                        callbacks.current.onText(text);
                    }
                    finish(job.reachedLimit || input.length > sampleLimit ? t('composer.dictationLimit') : '');
                } catch (e) {
                    finish(e instanceof Error ? e.message : t('composer.micError'));
                }
            };
            if (voice) {
                // A muted or disconnected microphone can look just like a pause.
                const tracks = job.stream.getAudioTracks();
                const lost = () => finish(t('composer.micError'));
                if (!tracks.length || tracks.some(track => track.muted || track.readyState === 'ended')) {
                    lost();
                    return;
                }
                for (const track of tracks) {
                    track.addEventListener('ended', lost);
                    track.addEventListener('mute', lost);
                }
                job.detachMic = () => {
                    for (const track of tracks) {
                        track.removeEventListener('ended', lost);
                        track.removeEventListener('mute', lost);
                    }
                };
                listenForPause(job, job.stream, () => finish(t('composer.noVoice')), () => setHeardSpeech(true));
            }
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
    if (review) {
        const { text, index } = review;
        const before = text.slice(0, index);
        const after = text.slice(review.end);
        const replacement = 'Claude';
        const resolve = (accept: boolean) => {
            setReview(undefined);
            if (accept && callbacks.current.onCommand) callbacks.current.onCommand(before + replacement + after);
            else callbacks.current.onText(text);
        };
        return <div className="dictation-status voice-review" role="group" aria-label={t('composer.checkApp')}
            onKeyDown={(event) => {
                if (event.key === 'Escape') { event.stopPropagation(); resolve(false); }
            }}>
            <strong>{t('composer.checkApp')}</strong>
            <div dir="auto">{before}<span className="voice-app-change">
                <del>{text.slice(index, review.end)}</del> → <strong>{replacement}</strong>
            </span>{after}</div>
            {onCommand && !picked && <button type="button" onClick={() => resolve(true)}>{t('composer.useClaude')}</button>}
            <button autoFocus type="button" onClick={() => resolve(false)}>{t('composer.editTranscript')}</button>
        </div>;
    }
    const sendNow = () => {
        const job = current.current;
        if (!job?.command || !heardSpeech || job.recorder?.state !== 'recording') return;
        job.send = true;
        job.recorder.stop();
    };
    const Icon = status === 'idle' ? Mic : command ? X : status === 'listening' ? Square : X;
    const label = status === 'idle' ? t('composer.dictate') : command ? t('composer.cancelVoice') : status === 'listening' ? t('composer.finishVoice') : t('composer.cancelVoice');
    return <>
        <button type="button" className="composer-icon-btn dictation-control" onClick={() => void click()}
            title={label} aria-label={label} aria-pressed={status === 'listening'}>
            <Icon size={status === 'listening' ? 12 : 16} fill={!command && status === 'listening' ? 'currentColor' : 'none'} />
            {status === 'listening' && <span aria-hidden="true" dir="ltr">
                {Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, '0')}
            </span>}
        </button>
        {status === 'idle' && !picked && onCommand && <button type="button"
            className="composer-icon-btn voice-command" onClick={() => void click(true)}
            title={t('composer.voiceCommand')} aria-label={t('composer.voiceCommand')}>
            <AudioLines size={17} />
        </button>}
        {status !== 'idle' && <span role="status" className="dictation-status">
            {status === 'listening' ? t(command ? 'composer.commandListening' : 'composer.listening') : status === 'waiting' ? t('composer.waitingMic') : t('composer.recognizing')}
            {command && status === 'listening' && onCommand && !picked &&
                <button type="button" disabled={!heardSpeech} className="voice-send-now" onClick={sendNow}>{t('composer.sendVoiceNow')}</button>}
        </span>}
        {error && <span className="dictation-alert" role="alert">{error}</span>}
    </>;
}
