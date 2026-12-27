// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The live status line under a question reads in the chosen language. */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { stripIsolates } from '../../i18n/registry';
import { tEn, translator } from '../../i18n/useT';
import { localizeContextReason, localizeLiveStatus, localizeNarration, localizeSpeedReason, splitToolAction } from '../liveStatus';
import { SEND_WAITING_NOTICE_TEXT } from '../../services/api';

const ar = (label: string) => stripIsolates(localizeLiveStatus(translator('ar'), label));

describe('localizeContextReason', () => {
    const NATIVE = "Not available yet: gaiacpp doesn't report what fills its context.";

    it('shows the legacy native reason as a per-turn measurement gap in English and Arabic', () => {
        expect(localizeContextReason(tEn, NATIVE)).toBe("No context usage measurement was available for this turn.");
        expect(stripIsolates(localizeContextReason(translator('ar'), NATIVE))).toContain('لم يتوفّر قياس لاستخدام السياق في هذا الدور.');
    });

    it('translates the per-turn reason from the current native sidecar', () => {
        const reason = 'No context usage measurement was available for this turn.';
        expect(stripIsolates(localizeContextReason(translator('ar'), reason))).toContain('لم يتوفّر قياس لاستخدام السياق في هذا الدور.');
    });

    it('shows a reason it does not know as the backend sent it', () => {
        const other = 'Measured once GAIA has answered in this chat.';
        expect(localizeContextReason(translator('ar'), other)).toBe(other);
    });
});

describe('localizeSpeedReason', () => {
    it('translates why a turn has no speed, and shows any other reason as sent', () => {
        const short = 'The reply was too short to time how fast it was written.';
        expect(localizeSpeedReason(tEn, short)).toBe('The answer was too short to time how fast it was written.');
        expect(stripIsolates(localizeSpeedReason(translator('ar'), short)!)).toContain('كانت الإجابة أقصر من أن تُقاس سرعة كتابتها.');
        expect(localizeSpeedReason(tEn, 'Too few new tokens to give a reading speed; the rest came from the cache.')).toBe(tEn('ctx.tooFewTitle'));
        expect(localizeSpeedReason(tEn, 'Something else.')).toBe('Something else.');
        expect(localizeSpeedReason(tEn, undefined)).toBeUndefined();
    });
});

describe('localizeLiveStatus', () => {
    it('leaves every known line unchanged in English', () => {
        for (const label of [
            'Reading your request',
            'Going over what it found',
            'Thinking it through',
            'Thinking it through — 1,234 words so far',
            'Thinking it through — 1 word so far',
            'Loading Gemma-4-E4B-it-GGUF into memory',
            'Downloading Gemma-4-E4B-it-GGUF',
            'Reconnecting to the model server…',
            'Connection lost. Reconnecting (attempt 2 of 3)…',
            'Waiting for GAIA to start this answer…',
            'The model server stopped. GAIA is restarting it…',
            'The model stopped working and is being loaded again. The request is then sent once more; this can take a few minutes.',
            'Starting the model server…',
            'Reading page 4 of 12…',
            'DuckDuckGo is limiting searches. Trying again in 45 s.',
            'DuckDuckGo refuses quick searches. Searching in 12 s.',
            'Waiting for the GPU — 3rd in line',
            'Waiting for the GPU — 11th in line',
        ]) {
            expect(localizeLiveStatus(tEn, label)).toBe(label);
        }
    });

    it('translates the reading line for Arabic', () => {
        expect(ar('Reading your request')).toBe('جارٍ قراءة طلبك (Reading your request)');
    });

    it('translates a wait for web search, in the words gaiacpp uses', () => {
        const source = readFileSync(resolve(process.cwd(), '../../../../cpp/src/web_tools.cpp'), 'utf8');
        expect(source).toContain('why + " in " + std::to_string(left) + " s."');
        for (const why of ['DuckDuckGo is limiting searches. Trying again', 'DuckDuckGo refuses quick searches. Searching']) {
            expect(source).toContain(`"${why}"`);
            for (const lang of ['ar', 'de', 'es-419', 'pt-BR'] as const) {
                const said = stripIsolates(localizeLiveStatus(translator(lang), `${why} in 45 s.`));
                expect(said).toContain('45');
                expect(said.startsWith(why)).toBe(false);
            }
        }
    });

    it('translates the model-server restart line for Arabic', () => {
        expect(ar('The model server stopped. GAIA is restarting it…')).toContain('توقف خادم النموذج');
    });

    it('localizes the skill reload warning while keeping the skill name', () => {
        const label = "Skill 'broken' was not restored after settings changed: its files could not be found. Reload it if needed.";
        expect(localizeLiveStatus(tEn, label)).toBe(label);
        expect(ar(label)).toContain('لم تُستعد المهارة broken');
        expect(ar(label)).toContain('تعذّر العثور على ملفاتها');
    });

    it('keeps counts, attempts and model names in the Arabic line', () => {
        expect(ar('Thinking it through — 1,234 words so far')).toContain('الكلمات حتى الآن: 1,234');
        expect(ar('Thinking it through — 1 word so far')).toContain('كلمة واحدة');
        expect(ar('Connection lost. Reconnecting (attempt 2 of 3)…')).toContain('المحاولة 2 من 3');
        expect(ar('Loading Gemma-4-E4B-it-GGUF into memory')).toContain('جارٍ تحميل Gemma-4-E4B-it-GGUF');
    });

    it('keeps the page counts in the Arabic extraction progress line', () => {
        expect(ar('Reading page 4 of 12…')).toContain('4');
        expect(ar('Reading page 4 of 12…')).toContain('12');
        expect(ar('Reading page 4 of 12…')).not.toBe('Reading page 4 of 12…');
    });

    it('translates the GPU queue line for Arabic, with a plain number', () => {
        expect(ar('Waiting for the GPU — 3rd in line')).toBe('بانتظار معالج الرسومات — رقم 3 في الدور (Waiting for the GPU — 3rd in line)');
    });

    it('says the speech model download in the chosen language, with its percent and size', () => {
        const running = 'Downloading the speech model, one time — 37% of 1.6 GB';
        expect(localizeLiveStatus(tEn, running)).toBe(running);
        expect(localizeLiveStatus(tEn, 'Downloading the speech model, one time (1.6 GB)'))
            .toBe('Downloading the speech model, one time (1.6 GB)');
        expect(localizeLiveStatus(tEn, 'Downloaded the speech model (1.6 GB)')).toBe('Downloaded the speech model (1.6 GB)');
        expect(ar(running)).toContain('37%');
        expect(ar(running)).toContain('1.6');
        expect(ar(running)).toContain('نموذج الكلام');
    });

    it('says the speech model download in the chosen language when no size is known', () => {
        const lines = [
            'Downloading the speech model, one time',
            'Downloading the speech model, one time — 37%',
            'Downloaded the speech model',
        ];
        for (const label of lines) {
            expect(localizeLiveStatus(tEn, label)).toBe(label);
            expect(ar(label)).toContain('نموذج الكلام');
        }
        expect(ar(lines[1])).toContain('37%');
    });

    it('says the NPU part of the speech model in the chosen language', () => {
        const percent = 'Downloading the speech model, one time — 37% of 1.6 GB, then 0.7 GB for the NPU';
        const npu = "Downloading the speech model's NPU part (0.7 GB), no progress shown";
        const npuNoSize = "Downloading the speech model's NPU part, no progress shown";
        for (const label of [percent, npu, npuNoSize, 'Loading the speech model']) {
            expect(localizeLiveStatus(tEn, label)).toBe(label);
            expect(ar(label)).toContain('نموذج الكلام');
        }
        expect(ar(percent)).toContain('37%');
        expect(ar(percent)).toContain('0.7');
        expect(ar(npu)).toContain('0.7');
        // No percent to show for the NPU part, so it says why instead of a bare timer.
        expect(ar(npu)).toContain('دون عرض للتقدّم');
    });

    it('says a call Full access or Accept edits ran without asking in the chosen language, keeping the action', () => {
        const full = "Full access is on, so GAIA didn't ask first. Writing file: notes.txt";
        const edits = "Accept edits is on, so GAIA didn't ask first. Editing file: notes.txt";
        const unknown = "Full access is on, so GAIA didn't ask first. Frobbing the widget";
        for (const label of [full, edits, unknown]) expect(localizeLiveStatus(tEn, label)).toBe(label);
        expect(ar(full)).toBe(
            "الوصول الكامل مفعّل، لذا لم يسأل GAIA أولًا. كتابة ملف: notes.txt (Full access is on, so GAIA didn't ask first. Writing file: notes.txt)",
        );
        expect(ar(edits)).toBe(
            "قبول التعديلات مفعّل، لذا لم يسأل GAIA أولًا. تحرير ملف: notes.txt (Accept edits is on, so GAIA didn't ask first. Editing file: notes.txt)",
        );
        // A narration with no tool label keeps its own words, inside the translated line.
        expect(ar(unknown)).toContain('الوصول الكامل مفعّل، لذا لم يسأل GAIA أولًا. Frobbing the widget');
    });

    it('says Auto is checking a call in the chosen language', () => {
        const checking = 'Checking whether this needs your OK…';
        expect(localizeLiveStatus(tEn, checking)).toBe(checking);
        expect(ar(checking)).toContain('يتحقق GAIA مما إذا كان هذا يحتاج إلى موافقتك…');
    });

    it('says a call Auto mode ran without asking in the chosen language, keeping the action', () => {
        const auto = "Auto mode is on, so GAIA didn't ask first. Writing file: notes.txt";
        expect(localizeLiveStatus(tEn, auto)).toBe(auto);
        expect(ar(auto)).toBe(
            "الوضع التلقائي مفعّل، لذا لم يسأل GAIA أولًا. كتابة ملف: notes.txt (Auto mode is on, so GAIA didn't ask first. Writing file: notes.txt)",
        );
    });

    it('says a file edit Workspace access ran without asking in the chosen language', () => {
        const workspace = "Workspace access is on, so GAIA didn't ask first. Editing file: notes.txt";
        expect(localizeLiveStatus(tEn, workspace)).toBe(workspace);
        expect(ar(workspace)).toContain('الوصول إلى مساحة العمل مفعّل، لذا لم يسأل GAIA أولًا. تحرير ملف: notes.txt');
    });

    it('shows a line it does not know as written', () => {
        for (const label of [
            'Writing file — 120 characters so far',
            'Downloading file — 120 characters so far',
            "Downloading the embedding model 'nomic-embed-text-v2-moe-GGUF' for memory: 40%",
            'Downloading Whisper-Large-v3-Turbo through Lemonade (~1.60 GB)',
            'The model stopped sending — retrying now (1/1)',
        ]) {
            expect(ar(label)).toBe(label);
        }
    });

    it('recognises the lines the UI itself writes', () => {
        expect(ar(SEND_WAITING_NOTICE_TEXT)).toContain('بانتظار أن يبدأ GAIA');
    });

    it.each(['ar', 'de', 'es-419', 'pt-BR'])('translates document searches without a tool ID in %s', (locale) => {
        const t = translator(locale);
        expect(localizeNarration(t, 'Searching your documents')).toBe(t('tool.query_documents.active'));
        const custom = 'Searching your documents for last week’s meeting';
        expect(localizeNarration(t, custom)).toBe(custom);
    });

    it.each(['active', 'done'] as const)('splits the Arabic exact-text search label (%s) from its detail', (tense) => {
        const t = translator('ar');
        const label = t(`tool.search_indexed_chunks.${tense}`);
        const detail = 'quarterly budget and forecast for the next fiscal year';
        expect(splitToolAction(t, `${label}: ${detail}`)).toEqual([label, detail]);
    });

    it('localizes browser_wait_for_login narration with detail in Arabic', () => {
        const line = 'Waiting for sign-in in browser: Sign in to GitHub';
        expect(localizeNarration(tEn, line)).toBe(line);
        const arabic = stripIsolates(localizeNarration(translator('ar'), line));
        expect(arabic).toContain('بانتظار تسجيل الدخول في المتصفح');
        expect(arabic).toContain('Sign in to GitHub');
    });
});
