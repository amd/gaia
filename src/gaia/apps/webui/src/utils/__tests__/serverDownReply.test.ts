// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A failed reply that names the model server down, in the interface language (#8245). */

import { describe, expect, it } from 'vitest';
import { ref, stripIsolates } from '../../i18n/registry';
import { tEn, translator } from '../../i18n/useT';
import { localizeServerDownReply } from '../serverDownReply';

const en = translator('en');
const ar = translator('ar');
const URL = '127.0.0.1:13305';
const NOTE = 'A problem report for this was saved on this PC as GF-123; nothing was sent anywhere.';

// Backend sentences: LemonadeServerDownError in lemonade_client.py, with the
// cloud rewrites wording_for_model in providers/lemonade.py applies to them.
const SUBJECTS = [
    "The local model server",
    'The model server',
    "GAIA's AI engine",
    'Your model server',
] as const;
const START_AGAIN = 'Start the model server, then send the message again.';
const FULL = SUBJECTS.flatMap((server) => [
    `${server} at ${URL} isn't answering, so the message never reached Fireworks AI. ${START_AGAIN}`,
    `${server} at ${URL} isn't answering. ${START_AGAIN}`,
    `${server} isn't answering, so the message never reached Fireworks AI. ${START_AGAIN}`,
    `${server} isn't answering. ${START_AGAIN}`,
]);
const EMBEDDED = (opening: string, cause: string) => `${opening}\n\n${cause}.\n\nNothing had run yet.\n\n${START_AGAIN}`;
const OPENING_FAILED = 'The model call failed at step 1, so this request is unfinished.';
const OPENING_STOPPED = 'The model stopped responding at step 2, so this request is unfinished.';
const CAUSE = `The local model server at ${URL} isn't answering, so the message never reached Fireworks AI`;
const ENGINE = en('server.engineStartFailed');
const RELAY_GAIA = `${en('server.serverDown')} ${en('server.serverDownHint')}`;
const RELAY_OTHER = `${en('server.serverDown')} ${en('server.otherServerDownHint')}`;
const TOOLS_ONE = 'Done before it stopped: 1 tool call (read_file 1x); what they changed is kept.';
const TOOLS_MANY = 'Done before it stopped: 3 tool calls (read_file 2x, run_shell_command 1x); what they changed is kept.';
const EMBEDDED_TOOLS = (done: string) => `${OPENING_FAILED} ${CAUSE}.\n\n${done}\n\n${START_AGAIN}`;
const SERVER_STOPPED = 'The model server stopped while answering, and GAIA could not restart it, so this request is unfinished.'
    + `\n\nNothing had run yet.\n\nPress Start the model server below, then send your message again.`;
const NATIVE_STOPPED = "GAIA's model server stopped, so this message wasn't answered. "
    + 'Press Start the model server below, then send your message again.';

describe('localizeServerDownReply', () => {
    it('pins every English template to the backend sentence, word for word', () => {
        // Template instantiation is the pin: a reworded backend sentence or a
        // reworded locale string breaks one of these equalities.
        expect(tEn('server.reply.subject.local')).toBe('The local model server');
        expect(tEn('server.reply.subject.model')).toBe('The model server');
        expect(tEn('server.reply.subject.gaiaEngine')).toBe("GAIA's AI engine");
        expect(tEn('server.reply.subject.your')).toBe('Your model server');
        expect(tEn('server.reply.full.atReached', {
            server: ref('server.reply.subject.local'), url: URL, provider: 'Fireworks AI',
        })).toBe(FULL[0]);
        expect(tEn('server.reply.full.at', {
            server: ref('server.reply.subject.model'), url: URL,
        })).toBe(FULL[5]);
        expect(tEn('server.reply.full.reached', {
            server: ref('server.reply.subject.gaiaEngine'), provider: 'Fireworks AI',
        })).toBe(FULL[10]);
        expect(tEn('server.reply.full.plain', {
            server: ref('server.reply.subject.your'),
        })).toBe(FULL[15]);
        expect(tEn('server.reply.cause.atReached', {
            server: ref('server.reply.subject.local'), url: URL, provider: 'Fireworks AI',
        })).toBe(`${CAUSE}.`);
        expect(tEn('server.reply.startAgain')).toBe(START_AGAIN);
        expect(tEn('server.reply.openingFailed', { n: '1' })).toBe(OPENING_FAILED);
        expect(tEn('server.reply.openingStopped', { n: '2' })).toBe(OPENING_STOPPED);
        expect(tEn('server.reply.openingServerStopped'))
            .toBe('The model server stopped while answering, and GAIA could not restart it, so this request is unfinished.');
        expect(tEn('server.reply.nothingRun')).toBe('Nothing had run yet.');
        expect(tEn('server.reply.pressStartAgain'))
            .toBe('Press Start the model server below, then send your message again.');
        expect(tEn('server.reply.nativeStopped')).toBe(NATIVE_STOPPED);
        expect(tEn.plural('server.reply.doneBefore', 1, { count: '1', tools: 'read_file 1x' })).toBe(TOOLS_ONE);
        expect(tEn.plural('server.reply.doneBefore', 3, { count: '3', tools: 'read_file 2x, run_shell_command 1x' }))
            .toBe(TOOLS_MANY);
    });

    it('renders every matched backend variant byte-identical in English', () => {
        for (const text of [...FULL, EMBEDDED(OPENING_FAILED, CAUSE), EMBEDDED(OPENING_STOPPED, CAUSE),
            EMBEDDED_TOOLS(TOOLS_ONE), EMBEDDED_TOOLS(TOOLS_MANY),
            RELAY_GAIA, RELAY_OTHER, ENGINE, SERVER_STOPPED, NATIVE_STOPPED]) {
            expect(localizeServerDownReply(en, text, 'model_server_down'), text).toBe(text);
        }
    });

    it('translates the standalone sentences in Arabic, the address isolated left to right', () => {
        const out = localizeServerDownReply(ar, FULL[0], 'model_server_down');
        expect(stripIsolates(out)).toContain(
            `خادم النماذج المحلي على ${URL} لا يستجيب، لذلك لم تصل الرسالة إلى Fireworks AI. شغّل خادم النماذج، ثم أرسل رسالتك مرة أخرى.`,
        );
        expect(out).toContain(`\u2068${URL}\u2069`);
        expect(out).toContain('\u2068Fireworks AI\u2069');
    });

    it('translates the cause inside a model failure answer and keeps the rest', () => {
        const text = `${EMBEDDED(OPENING_FAILED, CAUSE)}\n\n${NOTE}`;
        const out = stripIsolates(localizeServerDownReply(ar, text, 'model_server_down'));
        expect(out).toContain('فشل استدعاء النموذج عند الخطوة 1، لذلك هذا الطلب غير مكتمل.');
        expect(out).toContain(`خادم النماذج المحلي على ${URL} لا يستجيب، لذلك لم تصل الرسالة إلى Fireworks AI.`);
        expect(out).toContain('لم يعمل شيء بعد.');
        expect(out).toContain('شغّل خادم النماذج، ثم أرسل رسالتك مرة أخرى.');
        expect(out).toContain(NOTE);
    });

    it('translates the done-before line after one tool call and after several, tool list untouched', () => {
        const one = localizeServerDownReply(ar, EMBEDDED_TOOLS(TOOLS_ONE), 'model_server_down');
        expect(stripIsolates(one)).toContain('أُنجز قبل التوقف: 1 استدعاء أداة (read_file 1x)؛ وما غيّرته بقي محفوظًا.');
        expect(one).toContain('\u2068read_file 1x\u2069');
        const many = localizeServerDownReply(ar, `${EMBEDDED_TOOLS(TOOLS_MANY)}\n\n${NOTE}`, 'model_server_down');
        const stripped = stripIsolates(many);
        expect(stripped).toContain('أُنجز قبل التوقف: 3 من استدعاءات الأدوات (read_file 2x, run_shell_command 1x)؛ وما غيّرته بقي محفوظًا.');
        expect(many).toContain('\u2068read_file 2x, run_shell_command 1x\u2069');
        // The English sentence survives only as the bracketed gloss of its translation.
        expect(stripped).not.toContain(`\n\n${TOOLS_MANY}\n\n`);
        expect(stripped).toContain(NOTE);
    });

    it('translates the done-before line in German, Spanish and Portuguese, tool list untouched', () => {
        const cases = [
            ['de', 'Vor dem Abbruch erledigt: 3 Toolaufrufe (read_file 2x, run_shell_command 1x); die Änderungen bleiben erhalten.'],
            ['es-419', 'Hecho antes de detenerse: 3 llamadas a herramientas (read_file 2x, run_shell_command 1x); lo que cambió se conserva.'],
            ['pt-BR', 'Feito antes de parar: 3 chamadas de ferramenta (read_file 2x, run_shell_command 1x); o que foi alterado está mantido.'],
        ] as const;
        for (const [locale, sentence] of cases) {
            const out = localizeServerDownReply(translator(locale), EMBEDDED_TOOLS(TOOLS_MANY), 'model_server_down');
            expect(out, locale).toContain(sentence);
            expect(out, locale).toContain('read_file 2x, run_shell_command 1x');
        }
        const deOne = localizeServerDownReply(translator('de'), EMBEDDED_TOOLS(TOOLS_ONE), 'model_server_down');
        expect(deOne).toContain('Vor dem Abbruch erledigt: 1 Toolaufruf (read_file 1x); die Änderungen bleiben erhalten.');
    });

    it('keeps the fault note under a standalone sentence, in English as written', () => {
        const text = `${FULL[1]}\n\n${NOTE}`;
        const out = localizeServerDownReply(ar, text, 'model_server_down');
        expect(stripIsolates(out)).toContain(NOTE);
        expect(stripIsolates(out)).toContain(`خادم النماذج المحلي على ${URL}`);
    });

    it('translates the relay outage sentences for either owner, note included', () => {
        for (const [text, tail] of [[RELAY_GAIA, 'server.serverDownHint'], [RELAY_OTHER, 'server.otherServerDownHint']] as const) {
            const out = stripIsolates(localizeServerDownReply(ar, `${text}\n\n${NOTE}`, 'model_server_down'));
            expect(out).toContain(stripIsolates(ar('server.serverDown')));
            expect(out).toContain(stripIsolates(ar(tail)));
            expect(out).toContain(NOTE);
        }
        const engine = stripIsolates(localizeServerDownReply(ar, `${ENGINE}\n\n${NOTE}`, 'model_server_down'));
        expect(engine).toContain(stripIsolates(ar('server.engineStartFailed')));
        expect(engine).toContain(NOTE);
    });

    it('translates the server-stopped opening and the native stopped sentence', () => {
        const stopped = stripIsolates(localizeServerDownReply(ar, SERVER_STOPPED, 'model_server_down'));
        expect(stopped).toContain('توقف خادم النماذج أثناء الإجابة، ولم يتمكن GAIA من إعادة تشغيله، لذلك هذا الطلب غير مكتمل.');
        expect(stopped).toContain('لم يعمل شيء بعد.');
        expect(stopped).toContain('اضغط «تشغيل خادم النماذج» أدناه، ثم أرسل رسالتك مرة أخرى.');
        const native = stripIsolates(localizeServerDownReply(ar, NATIVE_STOPPED, 'model_server_down'));
        expect(native).toContain('توقف خادم النماذج في GAIA، لذلك لم تُجب عن هذه الرسالة.');
    });

    it('leaves unknown wording and other failures as sent, in any language', () => {
        const unknown = `The model server at ${URL} stopped answering and was not back within 30s. The daemon reports: boom.`;
        expect(localizeServerDownReply(ar, unknown, 'model_server_down')).toBe(unknown);
        expect(localizeServerDownReply(en, unknown, 'model_server_down')).toBe(unknown);
        expect(localizeServerDownReply(ar, FULL[0], 'model_unavailable')).toBe(FULL[0]);
        expect(localizeServerDownReply(ar, FULL[0], undefined)).toBe(FULL[0]);
        expect(localizeServerDownReply(ar, FULL[0], null)).toBe(FULL[0]);
        const malformed = EMBEDDED_TOOLS('Done before it stopped: many tool calls (read_file); what they changed is kept.');
        expect(stripIsolates(localizeServerDownReply(ar, malformed, 'model_server_down')))
            .toContain('Done before it stopped: many tool calls (read_file); what they changed is kept.');
    });
});
