// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Voice mode's turn loop: listen, send each utterance as an ordinary chat
 * message with `reply_style: "voice"`, speak the reply's spoken block, and let
 * the user talk over it.
 *
 * The chat view owns sending and stopping (`VoiceHost`); this owns the socket,
 * the microphone and the speaker, and writes what the screen shows into
 * `useVoiceStore`.
 */

import { toolRowText } from '../components/AgentActivity';
import { getT, tEn } from '../i18n/useT';
import { ApiError } from '../services/api';
import { downloadVoiceModel, getVoiceSettings, getVoiceStatus, updateVoiceSettings, type VoiceSettings, type VoiceStatus } from '../services/voiceApi';
import { useChatStore } from '../stores/chatStore';
import { selectSessionPermissionPrompt, useNotificationStore } from '../stores/notificationStore';
import { useVoiceStore, VOICE_IDLE, type VoiceLogRow, type VoicePhase } from '../stores/voiceStore';
import { describeFailedTurn, failedTurnDetails, serverMessageText } from '../utils/failedTurn';
import { log } from '../utils/logger';
import { toolResultUpdates } from '../utils/toolEvents';
import { checkVoiceStatus, VoiceReplyInvalidError } from '../utils/voiceReply.core';
import { createVoiceContext, MicCapture, micErrorCode, micSupported, SpeechPlayer } from './audio';
import { isVoiceErrorCode, type ServerEvent, type SpeakKind, type VoiceFailure } from './protocol';
import { VoiceSocket } from './socket';
import { afterName, afterStopWord, asksForQuiet, FOLLOW_UP_MS, imageIn, isBackchannel, spokenApproval, yesOrNo } from './conversationRules.core';
import { VoiceTurnTap, type TurnOutcome } from './turnTap';

export { afterName, afterStopWord, asksForQuiet, FOLLOW_UP_MS, imageIn, isBackchannel, yesOrNo };

export interface VoiceHost {
    /** Send `text` as this chat's next message, spoken style. False when the chat can't take it now. */
    sendTurn: (text: string, tap: VoiceTurnTap) => boolean;
    /** Stop the running turn, as the Stop button does. */
    stopTurn: () => void;
    /** Answer this chat's open permission prompt. False when there is none. */
    answerPermission: (allow: boolean) => boolean;
}

/** Everything that lives only while the screen is open. */
interface Live {
    ctx: AudioContext;
    mic: MicCapture;
    player: SpeechPlayer;
    socket: VoiceSocket | null;
    host: VoiceHost;
    status: VoiceStatus | null;
    userPaused: boolean;
    /** The server said its speech for now is all sent. */
    speechSent: boolean;
    /** Stops watching the chat's questions. */
    unwatch: () => void;
    /** The "still waiting" timer of each open question. */
    reminders: Map<string, ReturnType<typeof setTimeout>>;
    /** Questions with text in their card's field. */
    drafting: Set<string>;
    /** The server hears speech right now. */
    hearing: boolean;
    /** When the user last said or typed something. */
    lastInput: number;
    /** A question arrived behind a permission card, and hasn't been said to be on screen. */
    unannounced: boolean;
    /** Utterances heard while a turn was still running, sent when it ends. */
    pending: string[];
    /** The running turn is being stopped because the user said something new. */
    replacing: boolean;
    /** GAIA asked for a yes or no and is waiting to hear it. */
    asking: boolean;
    /** GAIA's speech is still playing here, as last told to the server. */
    playing: boolean;
    /** Runs out when the user's hold on GAIA's attention does. */
    attention: ReturnType<typeof setTimeout> | null;
    /** Where each spoken piece starts on the playback timeline. */
    pieces: Array<{ kind: SpeakKind; words: number; start: number }>;
    spokenSoFar: string;
    spokeThisTurn: boolean;
    answerRow: number | null;
    ticker: ReturnType<typeof setInterval> | null;
    wakeLock: { release: () => Promise<void> } | null;
    phone: boolean;
}


const REMIND_MS = 60_000;
/** Quiet needed before a reminder, and the least wait a question must have left. */
const QUIET_MS = 20_000;
/** Each question is reminded of once, also across reopening voice mode. */
const reminded = new Set<string>();

let live: Live | null = null;
let rowId = 0;

const set = useVoiceStore.setState;
const get = useVoiceStore.getState;

const words = (text: string) => text.split(/\s+/).filter(Boolean).length;
const collapse = (text: string) => text.replace(/\s+/g, ' ').trim();

function addRow(row: Omit<VoiceLogRow, 'id'>): number {
    const id = ++rowId;
    set((s) => ({ log: [...s.log, { ...row, id }] }));
    return id;
}

function patchRow(id: number, patch: Partial<VoiceLogRow>): void {
    set((s) => ({ log: s.log.map((r) => (r.id === id ? { ...r, ...patch } : r)) }));
}

function note(key: Parameters<ReturnType<typeof getT>>[0]): void {
    addRow({ kind: 'note', text: getT()(key) });
}

/** A failed turn's reason, worded as the chat words it. */
function failureLine(reason: string): string {
    const failure = describeFailedTurn(reason);
    return failure.raw ? getT()(`failedTurn.${failure.kind}.body`) : serverMessageText(getT(), failedTurnDetails(reason));
}

/** Where the loop rests when nobody has the floor. */
function resting(): VoicePhase {
    if (!live) return 'paused';
    if (live.userPaused) return 'paused';
    if (get().pushToTalk) return get().holding ? 'listening' : 'ptt_idle';
    return 'listening';
}

function speaks(): boolean {
    return !!live?.status?.speaks;
}

/** Light caption words as their audio plays. */
function tick(): void {
    if (!live) return;
    const caption = get().caption;
    if (!caption || caption.lit === Infinity) return;
    const { pieces, player } = live;
    const mine = pieces.filter((p) => p.kind === caption.kind);
    let lit = 0;
    for (let i = 0; i < mine.length; i++) {
        const p = mine[i];
        const next = pieces[pieces.indexOf(p) + 1];
        const end = next ? next.start : player.pushed;
        if (player.played >= end) lit += p.words;
        else if (player.played > p.start && end > p.start) lit += Math.floor(p.words * (player.played - p.start) / (end - p.start));
    }
    if (lit !== caption.lit) set({ caption: { ...caption, lit: Math.min(lit, words(caption.text)) } });
}

function startTicker(): void {
    if (live && !live.ticker) live.ticker = setInterval(tick, 80);
}

function stopTicker(): void {
    if (live?.ticker) clearInterval(live.ticker);
    if (live) live.ticker = null;
}

function finishSpeakingIfDone(): void {
    if (!live || !live.speechSent || live.player.playing) return;
    live.speechSent = false;
    stopTicker();
    const caption = get().caption;
    if (caption) set({ caption: { ...caption, lit: Infinity } });
    if (get().phase === 'speaking') set({ phase: get().turnRunning ? 'thinking' : resting() });
    attend();
}

/** Tell the server whether GAIA's voice can still be heard here. */
function playback(on: boolean): void {
    if (!live || live.playing === on) return;
    live.playing = on;
    live.socket?.playback(on);
}

/** Drop everything GAIA has queued to say, at once. */
function hush(): void {
    if (!live) return;
    live.player.flush();
    playback(false);
}

/** Barge-in: silence GAIA here first, then tell the server. */
function bargeIn(): void {
    if (!live) return;
    hush();
    live.socket?.interrupt();
    live.speechSent = false;
    stopTicker();
    const caption = get().caption;
    if (caption) set({ caption: { ...caption, lit: Infinity } });
}

function wakeWord(): boolean {
    return !!live?.status?.wake_word && !get().pushToTalk;
}

/** The user has GAIA's attention: now, and for a while after she is done. */
function attend(): void {
    if (!live) return;
    if (live.attention) clearTimeout(live.attention);
    live.attention = null;
    if (get().standby) set({ standby: false });
    if (!wakeWord()) return;
    const mine = live;
    live.attention = setTimeout(() => {
        if (live !== mine) return;
        mine.attention = null;
        // She is still working or talking: the clock starts when she is done.
        if (get().turnRunning || get().phase === 'speaking' || mine.asking) attend();
        else set({ standby: true });
    }, FOLLOW_UP_MS);
}

/** Nothing is sent until someone says her name. */
function standBy(): void {
    if (!live) return;
    if (live.attention) clearTimeout(live.attention);
    live.attention = null;
    set({ standby: true });
}

/** Mute or unmute the microphone; GAIA keeps talking and working. */
export function toggleMute(): void {
    if (!live || get().error || get().pushToTalk) return;
    live.userPaused = !live.userPaused;
    set({ muted: live.userPaused });
    if (live.userPaused) {
        live.mic.pause();
        if (get().phase === 'listening') set({ phase: 'paused', heardPartial: false });
    } else {
        live.mic.resume();
        if (get().phase === 'paused') set({ phase: resting() });
        attend();
    }
}

function setAsking(on: boolean): void {
    if (!live || live.asking === on) return;
    live.asking = on;
    live.socket?.expect(on);
}

/** Say a fixed line out loud, or caption it when this language has no voice. */
function say(key: Parameters<ReturnType<typeof getT>>[0]): void {
    if (!speaks()) set({ caption: { kind: 'status', text: getT()(key), lit: Infinity } });
    else if (key === 'voice.askYesNo') live?.socket?.speakQuestion(tEn(key));
    else live?.socket?.speak(tEn(key), 'status');
}

function permissionOpen(sessionId: string | null): boolean {
    return !!sessionId && !!selectSessionPermissionPrompt(sessionId)(useNotificationStore.getState());
}

function announce(key: 'voice.askYesNo' | 'voice.question'): void {
    note(key);
    say(key);
}

/** GAIA went on, so a timed-out question's note has been seen. */
function clearLapsed(): void {
    if (get().lapsed.length && !permissionOpen(get().sessionId)) set({ lapsed: [] });
}

function startTurn(text: string): void {
    if (!live) return;
    // A new request never plays under the end of the last answer.
    if (live.player.playing) bargeIn();
    live.spokenSoFar = '';
    live.spokeThisTurn = false;
    live.answerRow = null;
    live.pieces = [];
    set({ turnRunning: true, waiting: false, lapsed: [], phase: 'thinking', caption: null });
    // A turn outlives the screen when voice mode closes mid-answer; it then writes nothing here.
    const mine = live;
    const own = <A extends unknown[]>(fn: (...args: A) => void) => (...args: A) => { if (live === mine) fn(...args); };
    const tap = new VoiceTurnTap({
        spokenPiece: own((piece) => {
            if (!live) return;
            clearLapsed();
            live.spokenSoFar += piece;
            live.spokeThisTurn = true;
            const shown = collapse(live.spokenSoFar);
            if (speaks()) {
                live.socket?.speak(piece, 'spoken');
                const caption = get().caption;
                set({ caption: { kind: 'spoken', text: shown, lit: caption?.kind === 'spoken' ? caption.lit : 0 } });
            } else {
                set({ caption: { kind: 'spoken', text: shown, lit: Infinity } });
            }
        }),
        spokenComplete: own(() => {
            if (speaks()) live?.socket?.speakEnd();
        }),
        statusLine: own((line) => {
            clearLapsed();
            addRow({ kind: 'status', text: line });
            if (!live) return;
            if (speaks() && live.status?.status_updates) live.socket?.speak(line, 'status');
            else if (!speaks()) set({ caption: { kind: 'status', text: line, lit: Infinity } });
        }),
        toolStarted: own((step) => {
            addRow({ kind: 'tool', text: '', tool: step.tool, step, label: toolRowText(step, getT()), done: false });
        }),
        toolDetailed: own((updates) => {
            const row = [...get().log].reverse().find((r) => r.kind === 'tool' && !r.done);
            if (!row?.step) return;
            const step = { ...row.step, ...updates };
            patchRow(row.id, { step, label: toolRowText(step, getT()) });
        }),
        needsYou: own((kind) => {
            set({ waiting: true });
            // A permission can be answered out loud; a question card is answered on screen.
            if (kind === 'permission') {
                setAsking(true);
                announce('voice.askYesNo');
            } else if (live && permissionOpen(get().sessionId)) {
                live.unannounced = true;
            } else {
                clearLapsed();
                announce('voice.question');
            }
        }),
        resumed: own(() => set({ waiting: unanswered(get().sessionId ?? '').length > 0 })),
        toolFinished: own((result, ok, event) => {
            setAsking(false);
            // A setting saved elsewhere is heard in this very reply.
            if (ok) refreshSettings();
            const row = [...get().log].reverse().find((r) => r.kind === 'tool' && !r.done);
            const image = ok ? imageIn(result) : undefined;
            if (!row) return;
            // Worded from the finished step, so it reads as the chat's row does.
            const step = row.step && {
                ...row.step,
                ...(event.type === 'tool_result' ? toolResultUpdates(event) : { active: false, success: ok }),
            };
            patchRow(row.id, {
                done: true, ok,
                ...(step ? { step, label: toolRowText(step, getT()) } : {}),
                ...(result ? { result } : {}), ...(image ? { image } : {}),
            });
        }),
        detail: own((detail) => {
            if (!live) return;
            const text = detail.trim();
            if (text) clearLapsed();
            if (!text) {
                if (live.answerRow !== null) set((s) => ({ log: s.log.filter((r) => r.id !== live?.answerRow) }));
                live.answerRow = null;
            } else if (live.answerRow === null) {
                live.answerRow = addRow({ kind: 'answer', text });
            } else {
                patchRow(live.answerRow, { text });
            }
        }),
        finished: own((outcome: TurnOutcome) => endTurn(outcome)),
    });
    if (!live.host.sendTurn(text, tap)) {
        // The chat is busy with a typed message; this goes when it ends.
        live.pending.push(text);
        set({ turnRunning: false, phase: resting() });
    }
}

function endTurn(outcome: TurnOutcome): void {
    if (!live) return;
    setAsking(false);
    // Settings may have been saved elsewhere during the turn.
    refreshSettings();
    set({ turnRunning: false, waiting: false, lapsed: [] });
    if (outcome.failed) {
        bargeIn();
        const text = outcome.reason ? failureLine(outcome.reason) : getT()('voice.turnFailed');
        addRow({ kind: 'note', text });
        set({ caption: { kind: 'status', text, lit: Infinity } });
    } else if (outcome.stopped) {
        // Stopped by the user's own new words: that turn follows, so no notice.
        if (!live.replacing) note('voice.stopped');
        bargeIn();
    } else if (!live.spokeThisTurn) {
        if (outcome.missing) log.ui.warn('voice_reply.missing_spoken: the answer had no <spoken> block');
        const line = getT()('voice.missingSpoken');
        if (speaks()) {
            live.socket?.speak(tEn('voice.missingSpoken'), 'spoken');
            live.socket?.speakEnd();
            set({ caption: { kind: 'spoken', text: line, lit: 0 } });
        } else {
            set({ caption: { kind: 'spoken', text: line, lit: Infinity } });
        }
    }
    live.replacing = false;
    if (get().phase !== 'speaking') set({ phase: resting() });
    attend();
    const next = live.pending.splice(0).join(' ').trim();
    if (next) startTurn(next);
}

function onEvent(event: ServerEvent): void {
    if (!live) return;
    if (event.type === 'speech_started') live.hearing = true;
    else if (['speech_stopped', 'ignored', 'recovering', 'final'].includes(event.type)) live.hearing = false;
    if (['partial', 'holding', 'final'].includes(event.type)) live.lastInput = Date.now();
    switch (event.type) {
        case 'ready':
            set({ phase: resting() });
            attend();
            return;
        case 'speech_started':
            // A sound is not yet an interruption: the server ducks, then decides.
            set({ heard: '', heardPartial: true });
            return;
        case 'duck':
            live.player.duck(event.on);
            return;
        case 'barge_in':
            hush();
            live.speechSent = false;
            stopTicker();
            if (get().caption) set({ caption: { ...get().caption!, lit: Infinity } });
            if (get().phase === 'speaking') set({ phase: 'listening' });
            return;
        case 'holding':
            // Trailed off ("and…"): keep listening, show what was heard so far.
            set({ heard: event.text, heardPartial: true });
            if (!get().turnRunning && get().phase === 'thinking') set({ phase: resting() });
            return;
        case 'ignored':
            // Typing or a cough: nothing was said.
            set({ heard: '', heardPartial: false });
            if (!get().turnRunning && get().phase === 'thinking') set({ phase: resting() });
            return;
        case 'recovering':
            log.ui.warn('Voice: the recognizer dropped; reopening it');
            if (!get().turnRunning && get().phase !== 'speaking') set({ phase: 'warming', heardPartial: false });
            return;
        case 'recovered':
            if (get().phase === 'warming') set({ phase: resting() });
            return;
        case 'timing':
            log.ui.info(`voice timing: heard ${event.heard_ms} ms, think ${event.think_ms} ms, voice ${event.voice_ms} ms, total ${event.total_ms} ms`);
            return;
        case 'partial':
            set({ heard: event.text, heardPartial: true });
            return;
        case 'speech_stopped':
            if (!get().turnRunning && get().phase !== 'speaking') set({ phase: 'thinking' });
            return;
        case 'final': {
            const text = event.text.trim();
            set({ heard: text, heardPartial: false });
            if (!text) {
                if (!get().turnRunning && get().phase === 'thinking') set({ phase: resting() });
                return;
            }
            if (get().turnRunning && live.asking) {
                const answer = spokenApproval(text, event.after_speech === true);
                // Ignored in silence: the card stays, and she keeps listening.
                if (answer === 'ignore') return;
                addRow({ kind: 'user', text });
                if (answer === null || !live.host.answerPermission(answer)) {
                    if (answer === null) say('voice.yesOrNo');
                    else setAsking(false);
                    return;
                }
                setAsking(false);
                note(answer ? 'voice.allowed' : 'voice.denied');
                set({ phase: 'thinking' });
                return;
            }
            if (get().turnRunning) {
                // "mm-hm" while GAIA works is not a new request.
                if (isBackchannel(text)) return;
                addRow({ kind: 'user', text });
                const rest = afterStopWord(text);
                if (rest === null) {
                    // Talk in the room while she works waits its turn; it never cancels the work.
                    live.pending.push(text);
                    return;
                }
                // "Stop", "wait, make it a cat": drop the work, then do what follows.
                if (rest) live.pending.push(rest);
                if (!live.replacing) {
                    live.replacing = true;
                    bargeIn();
                    live.host.stopTurn();
                }
                return;
            }
            let said = text;
            if (asksForQuiet(text)) {
                // "GAIA, go to sleep": back to waiting for her name, from any state.
                addRow({ kind: 'user', text });
                const already = get().standby;
                standBy();
                set({ phase: resting() });
                if (!already) {
                    note('voice.standbyOn');
                    say('voice.standbyOn');
                }
                return;
            }
            if (get().standby) {
                // Asked to stay out of it: only her name brings her back.
                const rest = afterName(text);
                if (rest === null) {
                    // Heard, not sent: say why, so silence doesn't look broken.
                    set({ heard: '', heardPartial: false, phase: resting(), caption: { kind: 'status', text: getT()('voice.sayName'), lit: Infinity } });
                    return;
                }
                attend();
                if (!rest) {
                    addRow({ kind: 'user', text });
                    say('voice.standbyOff');
                    set({ phase: resting() });
                    return;
                }
                said = rest;
            }
            addRow({ kind: 'user', text: said });
            startTurn(said);
            return;
        }
        case 'speaking':
            live.speechSent = false;
            set({ phase: 'speaking' });
            startTicker();
            return;
        case 'spoken_piece': {
            live.pieces.push({ kind: event.kind, words: words(event.text), start: live.player.pushed });
            if (event.kind === 'status') set({ caption: { kind: 'status', text: collapse(event.text), lit: 0 } });
            else if (get().caption?.kind !== 'spoken') set({ caption: { kind: 'spoken', text: collapse(live.spokenSoFar || event.text), lit: 0 } });
            return;
        }
        case 'speaking_done':
            live.speechSent = true;
            live.player.end();
            finishSpeakingIfDone();
            return;
        case 'flush':
            hush();
            return;
        case 'error':
            // Only tts_failed reaches here; the session goes on in text.
            note('voice.error.tts_failed');
            bargeIn();
            if (get().phase === 'speaking') set({ phase: get().turnRunning ? 'thinking' : resting() });
            return;
        case 'level':
        case 'speech_stopped_by_user':
        case 'limit':
            return;
    }
}

function fail(failure: VoiceFailure): void {
    log.ui.warn(`Voice mode stopped: ${failure.code}`, failure.detail ?? '');
    if (live) {
        live.mic.stop();
        hush();
        live.socket?.close();
        live.socket = null;
        stopTicker();
    }
    set({ error: failure, phase: 'paused' });
}

async function readStatus(locale: string): Promise<VoiceStatus> {
    return checkVoiceStatus(await getVoiceStatus(locale));
}

function invalidReply(err: VoiceReplyInvalidError): VoiceFailure {
    return { code: 'settings_invalid', detail: err.fields.join(', ') };
}

/** A settings call failed: an unusable answer stops voice with a visible error, anything else is logged. */
function settingsFailed(me: Live, what: string, err: unknown): void {
    if (err instanceof VoiceReplyInvalidError) {
        if (live === me) fail(invalidReply(err));
        return;
    }
    log.ui.warn(what, err);
}

function failureFromStatus(status: VoiceStatus): VoiceFailure {
    const code = isVoiceErrorCode(status.error_code) ? status.error_code : 'bad_request';
    const missing = status.models.filter((m) => !m.downloaded).map((m) => m.id).join(', ');
    return { code, detail: code === 'model_missing' ? missing : status.error ?? undefined };
}

async function connect(): Promise<void> {
    if (!live) return;
    const me = live;
    const locale = useChatStore.getState().locale;
    set({ error: null, phase: 'warming', downloadError: null });
    if (!micSupported()) {
        fail({ code: 'mic_missing', detail: 'this page has no microphone access (a secure context is required)' }); // english: logged only, never shown
        return;
    }
    const micReady = me.mic.start().then(() => null, (err: unknown) => err);
    let status: VoiceStatus;
    try {
        status = await readStatus(locale);
    } catch (err) {
        if (live !== me) return;
        if (err instanceof VoiceReplyInvalidError) {
            fail(invalidReply(err));
            return;
        }
        fail({ code: 'lemonade_unreachable', detail: err instanceof Error ? err.message : String(err) });
        return;
    }
    if (live !== me) return;
    me.status = status;
    me.player.setVolume(status.volume / 100);
    set({
        status,
        pushToTalk: status.turn_taking === 'push_to_talk',
        captions: status.speaks ? get().captions : true,
    });
    const micError = await micReady;
    if (live !== me) return;
    if (micError) {
        fail({ code: micErrorCode(micError), detail: micError instanceof Error ? micError.message : String(micError) });
        return;
    }
    if (!status.ready) {
        fail(failureFromStatus(status));
        return;
    }
    if (get().pushToTalk || me.userPaused) me.mic.pause();
    me.socket = new VoiceSocket('voice', status.language, {
        onEvent,
        onAudio: (pcm) => {
            if (live !== me) return;
            me.player.push(pcm);
            playback(true);
        },
        onFailure: (failure) => { if (live === me) fail(failure); },
    });
}

async function holdWakeLock(): Promise<void> {
    const nav = navigator as Navigator & { wakeLock?: { request: (type: 'screen') => Promise<{ release: () => Promise<void> }> } };
    if (!live || !nav.wakeLock) return;
    try {
        live.wakeLock = await nav.wakeLock.request('screen');
    } catch (err) {
        // Refused (battery saver, page hidden): the screen may dim; voice keeps working.
        log.ui.warn('Screen wake lock refused', err);
    }
}

function onVisibility(): void {
    if (!live?.phone) return;
    if (document.visibilityState === 'hidden') {
        if (get().phase !== 'paused') {
            live.userPaused = true; set({ muted: true });
            live.mic.pause();
            set({ phase: 'paused' });
        }
    } else {
        void holdWakeLock();
    }
}

/** The questions of a chat still waiting for an answer. */
function unanswered(sessionId: string, state = useChatStore.getState()): string[] {
    return Object.entries(state.liveQuestions)
        .filter(([id, q]) => q.sessionId === sessionId && !(id in state.questionAnswers))
        .map(([id]) => id);
}

function remindIn(me: Live, requestId: string, ms: number): void {
    me.reminders.set(requestId, setTimeout(() => remind(me, requestId), ms));
}

/** Say once that a question still waits, unless the user is busy or it is about to run out. */
function remind(me: Live, requestId: string): void {
    const question = useChatStore.getState().liveQuestions[requestId];
    if (live !== me || !question || (question.expiresAt !== null && question.expiresAt - Date.now() < QUIET_MS)) return;
    const busy = (me.hearing && !me.userPaused) || get().holding || me.asking || me.drafting.has(requestId)
        || permissionOpen(get().sessionId);
    const wait = busy ? QUIET_MS : me.lastInput + QUIET_MS - Date.now();
    if (wait > 0) {
        remindIn(me, requestId, wait);
        return;
    }
    reminded.add(requestId);
    note('voice.stillWaiting');
    say('voice.stillWaiting');
}

/** Start a reminder timer for each newly open question, and drop those of ended ones. */
function timeReminders(me: Live, open: string[]): void {
    for (const [id, timer] of me.reminders) {
        if (open.includes(id)) continue;
        clearTimeout(timer);
        me.reminders.delete(id);
    }
    for (const id of open) if (!me.reminders.has(id) && !reminded.has(id)) remindIn(me, id, REMIND_MS);
}

/** The card's field on the voice screen changed; only whether it holds text is kept. */
export function questionTyped(requestId: string, hasText: boolean): void {
    if (!live) return;
    live.lastInput = Date.now();
    if (hasText) live.drafting.add(requestId);
    else live.drafting.delete(requestId);
}

/** An answered or expired question, or an answered permission, ends "Waiting for you" when nothing else waits. */
function watchQuestions(me: Live, sessionId: string): () => void {
    let blocked = permissionOpen(sessionId);
    timeReminders(me, unanswered(sessionId));
    const unwatchQuestions = useChatStore.subscribe((state, before) => {
        if (state.liveQuestions === before.liveQuestions && state.questionAnswers === before.questionAnswers) return;
        const open = unanswered(sessionId, state);
        timeReminders(me, open);
        const ended = unanswered(sessionId, before).filter((id) => !open.includes(id));
        if (!ended.length) return;
        if (permissionOpen(sessionId)) {
            const timedOut = ended.filter((id) => !(id in state.questionAnswers)
                // The card's timer can fire a moment before the deadline.
                && (before.liveQuestions[id].expiresAt ?? Infinity) - Date.now() < 1000);
            if (timedOut.length) set((s) => ({ lapsed: [...s.lapsed, ...timedOut] }));
        } else if (!open.length) {
            set({ waiting: false });
        }
    });
    const unwatchPermissions = useNotificationStore.subscribe(() => {
        if (permissionOpen(sessionId) === blocked) return;
        blocked = !blocked;
        if (blocked) return;
        setAsking(false);
        // The reminder gives the returned question a moment first.
        me.lastInput = Date.now();
        const open = unanswered(sessionId);
        set({ waiting: open.length > 0 });
        if (me.unannounced && open.length) announce('voice.question');
        me.unannounced = false;
    });
    return () => {
        unwatchQuestions();
        unwatchPermissions();
    };
}

/** Open voice mode on a chat. Call from the click or tap itself: it creates the AudioContext. */
export function openVoice(sessionId: string, host: VoiceHost, { phone = false } = {}): void {
    if (live) closeVoice();
    const ctx = createVoiceContext();
    const player = new SpeechPlayer(ctx);
    const mic = new MicCapture(ctx, (frame) => live?.socket?.sendAudio(frame));
    live = {
        ctx, mic, player, socket: null, host, status: null, userPaused: false, speechSent: false, pending: [], replacing: false, asking: false, attention: null, playing: false, unwatch: () => {},
        reminders: new Map(), drafting: new Set(), hearing: false, lastInput: 0, unannounced: false,
        pieces: [], spokenSoFar: '', spokeThisTurn: false, answerRow: null, ticker: null, wakeLock: null, phone,
    };
    player.onIdle = () => {
        playback(false);
        finishSpeakingIfDone();
    };
    set({ ...VOICE_IDLE, open: true, sessionId });
    live.unwatch = watchQuestions(live, sessionId);
    document.addEventListener('visibilitychange', onVisibility);
    if (phone) void holdWakeLock();
    void connect();
}

export function closeVoice(): void {
    if (!live) {
        set({ ...VOICE_IDLE });
        return;
    }
    const me = live;
    live = null;
    me.unwatch();
    me.reminders.forEach(clearTimeout);
    stopTickerFor(me);
    me.socket?.close();
    me.mic.stop();
    me.player.close();
    void me.ctx.close();
    void me.wakeLock?.release().catch((err: unknown) => log.ui.warn('Wake lock release failed', err));
    document.removeEventListener('visibilitychange', onVisibility);
    set({ ...VOICE_IDLE });
}

function stopTickerFor(me: Live): void {
    if (me.ticker) clearInterval(me.ticker);
    me.ticker = null;
    if (me.attention) clearTimeout(me.attention);
    me.attention = null;
}

/** The big button: pause, resume, interrupt or stop, by state. */
export function primaryAction(): void {
    if (!live) return;
    const phase = get().phase;
    if (phase === 'speaking') {
        bargeIn();
        set({ phase: get().turnRunning ? 'thinking' : resting() });
    } else if (phase === 'thinking') {
        if (get().turnRunning) live.host.stopTurn();
        bargeIn();
    } else if (phase === 'listening' && !get().pushToTalk) {
        live.userPaused = true; set({ muted: true });
        live.mic.pause();
        set({ phase: 'paused', heardPartial: false });
    } else if (phase === 'paused') {
        live.userPaused = false; set({ muted: false });
        if (get().error) {
            retryVoice();
            return;
        }
        if (!get().pushToTalk) live.mic.resume();
        set({ phase: resting() });
    }
}

/** Push-to-talk: hold. */
export function holdStart(): void {
    if (!live || !get().pushToTalk || get().holding || get().error) return;
    if (get().phase === 'speaking') bargeIn();
    live.userPaused = false; set({ muted: false });
    live.mic.resume();
    set({ holding: true, phase: 'listening', heard: '', heardPartial: true });
}

/** Push-to-talk: release ends the utterance now. */
export function holdEnd(): void {
    if (!live || !get().holding) return;
    live.mic.pause();
    live.socket?.commit();
    set({ holding: false, phase: 'thinking' });
}

export function retryVoice(): void {
    if (!live) return;
    live.socket?.close();
    live.socket = null;
    live.mic.stop();
    live.mic = new MicCapture(live.ctx, (frame) => live?.socket?.sendAudio(frame));
    void live.ctx.resume();
    void connect();
}

/** Download one missing speech model (after the user clicked), then start again. */
export async function downloadModel(model: string): Promise<void> {
    if (!live || get().downloading) return;
    set({ downloading: model, downloadError: null });
    try {
        await downloadVoiceModel(model);
    } catch (err) {
        set({ downloading: null, downloadError: err instanceof ApiError ? err.detail || err.message : String(err) });
        return;
    }
    set({ downloading: null });
    if (!live) return;
    const status = await readStatus(useChatStore.getState().locale).catch((err: unknown) => {
        if (err instanceof VoiceReplyInvalidError) {
            set({ error: invalidReply(err) });
            return null;
        }
        set({ downloadError: err instanceof Error ? err.message : String(err) });
        return null;
    });
    if (!status) return;
    set({ status });
    if (status.ready) retryVoice();
    else set({ error: failureFromStatus(status) });
}

/** Take in voice settings saved elsewhere: the menu, Settings or the terminal app. */
function applySettings(saved: VoiceSettings): void {
    if (!live?.status) return;
    const before = live.status;
    live.status = { ...before, wake_word: saved.wake_word, volume: saved.volume, captions: saved.captions, chime: saved.chime };
    live.player.setVolume(saved.volume / 100);
    set({ status: live.status, ...(saved.captions !== before.captions && speaks() ? { captions: saved.captions } : {}) });
    if (saved.wake_word !== before.wake_word) attend();
}

function refreshSettings(): void {
    const me = live;
    if (!me) return;
    getVoiceSettings().then(
        (saved) => { if (live === me) applySettings(saved); },
        (err: unknown) => settingsFailed(me, 'Voice settings could not be re-read', err), // english: logged only, never shown
    );
}

/** How loud GAIA speaks, 0 to 1. */
export function voiceVolume(): number {
    const volume = live?.status?.volume;
    return volume === undefined ? 1 : volume / 100;
}

export function setVolume(volume: number): void {
    const me = live;
    if (!me) return;
    me.player.setVolume(volume);
    updateVoiceSettings({ volume: Math.round(volume * 100) }).then(
        (saved) => { if (live === me) applySettings(saved); },
        (err: unknown) => settingsFailed(me, 'The volume could not be saved', err), // english: logged only, never shown
    );
}

/** Turn the "heard you" tone on or off, here and in Settings. */
export function setChime(on: boolean): void {
    const me = live;
    if (!me?.status) return;
    updateVoiceSettings({ chime: on }).then(
        (saved) => { if (live === me) applySettings(saved); },
        (err: unknown) => settingsFailed(me, 'The chime setting could not be saved', err), // english: logged only, never shown
    );
}

/** Turn waiting for "Hey GAIA" on or off, here and in Settings. */
export function setWakeWord(on: boolean): void {
    const me = live;
    if (!me?.status) return;
    updateVoiceSettings({ wake_word: on }).then(
        (saved) => { if (live === me) applySettings(saved); },
        (err: unknown) => settingsFailed(me, 'The wake word setting could not be saved', err), // english: logged only, never shown
    );
}

export function setCaptions(on: boolean): void {
    if (!speaks() && live?.status) return; // shown, not spoken: captions stay on
    set({ captions: on });
}

/** The chat finished a typed turn: send what was said meanwhile. */
export function chatIdle(): void {
    if (!live || get().turnRunning || live.pending.length === 0) return;
    const next = live.pending.splice(0).join(' ').trim();
    if (next) startTurn(next);
}

/** Levels the shape follows; 0 when nothing is live. */
export const voiceLevels = {
    mic: (): number => live?.mic.level() ?? 0,
    speech: (): number => live?.player.level() ?? 0,
};

/** For tests: drive the loop as the socket would. */
export const __voiceTest = { onEvent, fail, endTurn, startTurn, isLive: () => live !== null };
