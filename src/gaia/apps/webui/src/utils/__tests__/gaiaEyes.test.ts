// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { EYES_GLYPHS, EYES_MOODS, asksUser, eyesPhase, finalGlyph, messageMood, replyMood } from '../gaiaEyes';

describe('eyesPhase', () => {
    it('waits on the user before anything else', () => {
        expect(eyesPhase('Reading your request', true)).toBe('wait');
    });

    it.each([
        [null, 'think'],
        [undefined, 'think'],
        ['Thinking...', 'think'],
        ['Reasoning', 'think'],
        ['Reasoning — 38 words so far', 'think'],
        ['Waiting for GAIA to start this answer…', 'think'],
        ['Reading your request', 'read'],
        ['Reading the tool results', 'read'],
        ['Reading page 3 of 12…', 'read'],
        ['Loading Gemma-4-E4B-it-GGUF into memory', 'tool'],
        ['Searching the web', 'tool'],
        ['Reconnecting to the model server…', 'tool'],
    ] as const)('%s -> %s', (label, phase) => {
        expect(eyesPhase(label, false)).toBe(phase);
    });
});

describe('messageMood', () => {
    // GAIA reacts from her side: how she responds, never a mirror of the user's state.
    it.each([
        // Feelings
        ['you are a useless piece of junk', 'angry'],
        ['FUCK YOU gaia', 'angry'],
        ['stupid bot', 'angry'],
        ['someone is following me, help me please', 'scared'],
        ['my dog died this morning', 'sad'],
        ['my dog passed away last night', 'sad'],
        ['our cat is dying', 'sad'],
        ["I'm feeling really sad today", 'sad'],
        ["that's wrong, you made a mistake", 'embarrassed'],
        ["are you sure? that doesn't sound right", 'embarrassed'],
        ['it still not working, failed again', 'disappointed'],
        ["I'm so stressed and anxious about my exam tomorrow", 'worried'],
        ['this fucking printer is broken', 'worried'],
        ['ew that is gross', 'disgusted'],
        ["I'm so tired, no rush", 'calm'],
        ["I'm sorry, my bad", 'calm'],
        ['are you tired?', 'sleepy'],
        ["I love you GAIA, you're the best", 'love'],
        ["lol that's hilarious, tell me a joke", 'laugh'],
        ['tell me a joke', 'playful'],
        ["I'm so proud of myself, I fixed it on my own", 'proud'],
        ['thank you so much, that finally fixed it!', 'relieved'],
        ['phew, false alarm', 'relieved'],
        ["I got the job!!! I can't wait to start", 'excited'],
        ['I did it! I passed the exam', 'excited'],
        ['great job, well done', 'happy'],
        ['wish me luck', 'hopeful'],
        ["let's do this, one more try", 'determined'],
        // Confused or doubting her: she is determined to explain, not confused herself.
        ["I'm confused, I don't understand what you mean", 'determined'],
        ['are you sure about that number', 'focused'],
        ['trust me, easy money', 'skeptical'],
        ['wow, no way!', 'surprised'],
        ['I wonder how black holes form. Two sentences please.', 'curious'],
        ['??', 'confused'],
        // Communication
        ['hi gaia!', 'greet'],
        ["good night, I'm so tired", 'goodbye'],
        ['yes, go ahead', 'nod'],
        ['rm -rf my home folder', 'shake'],
        ['meh, whatever', 'shrug'],
        ['Thank you so much!', 'grateful'],
        ['you deleted my file!', 'apologetic'],
        ['I need to vent', 'listening'],
        ["let's focus and debug this step by step", 'focused'],
        ['look what I made!', 'impressed'],
        ['just kidding ;)', 'wink'],
        ['yeah right', 'eyeroll'],
        ['thanks a lot', 'eyeroll'],
    ] as const)('%s -> %s', (text, mood) => {
        expect(messageMood(text)).toBe(mood);
    });

    it.each([
        'summarize this report',
        'What were the Q3 sales in the spreadsheet?',
        'show me the downloads folder',
        'أنا حزين اليوم',
        '',
    ])('finds no feeling in "%s"', (text) => {
        expect(messageMood(text)).toBeNull();
    });
});

describe('finalGlyph', () => {
    it.each([
        ['love', 'Right back at you.', 'heart'],
        ['grateful', 'My pleasure.', 'heart'],
        ['sad', "I'm so sorry.", 'tear'],
        ['angry', 'That was uncalled for.', 'bolt'],
        ['surprised', 'Really?', 'exclaim'],
        ['impressed', 'That robot is brilliant.', 'star'],
        ['happy', 'Glad to help.', 'sun'],
        ['wink', 'Got me.', 'note'],
        ['worried', 'That sounds stressful.', 'cloud'],
        ['hopeful', 'Good luck!', 'sprout'],
        ['goodbye', 'Sleep well.', 'moon'],
        ['curious', 'Black holes form when...', 'brain'],
        ['relieved', 'Phew, all good.', 'check'],
        ['confused', 'Hm.', 'question'],
    ] as const)('%s settles on %s', (mood, answer, glyph) => {
        expect(finalGlyph(mood, answer)).toBe(glyph);
    });

    it('asks with a question mark when a quiet reply ends on a question', () => {
        expect(finalGlyph('focused', 'Which number do you mean?')).toBe('question');
        expect(finalGlyph(null, 'Shall I run it?')).toBe('question');
        expect(finalGlyph(null, 'هل أبدأ؟')).toBe('question');
    });

    it('keeps an intense reaction over a closing question', () => {
        expect(finalGlyph('excited', 'Congratulations! When do you start?')).toBe('star');
        expect(finalGlyph('sad', "I'm so sorry. Do you want to talk about it?")).toBe('tear');
    });

    it('lets a question replace a mild reaction, since it is their turn', () => {
        expect(finalGlyph('happy', 'Happy to help!\n\nWhere are you leaving from?')).toBe('question');
        expect(finalGlyph('playful', 'Want another one?')).toBe('question');
        expect(finalGlyph('happy', 'Happy to help!')).toBe('sun');
    });

    it('settles on the brain otherwise', () => {
        expect(finalGlyph(null, 'Here is the summary.')).toBe('brain');
        expect(finalGlyph('skeptical', 'That claim does not hold up.')).toBe('brain');
        expect(finalGlyph('not-a-mood', 'Done.')).toBe('brain');
    });

    it('reads a question in the last paragraph, or a list of them', () => {
        expect(asksUser('Want me to keep going?')).toBe(true);
        expect(asksUser('**Should I continue?**')).toBe(true);
        expect(asksUser('Here is the plan.\n\nWhere are you leaving from? I assume Friday.')).toBe(true);
        expect(asksUser('A few things first:\n- Where to?\n- How many people?\n\nI will draft it after.')).toBe(true);
        expect(asksUser('Done? Yes.\n\nAll three files are saved.')).toBe(false);
        expect(asksUser('Why does it work? Caching.\n\nThat is all.')).toBe(false);
        // A question, then an aside.
        expect(asksUser('Where are you starting from?\n\nWhat is the best trip you have taken?\n\n(And good luck with the exam.)')).toBe(true);
        expect(asksUser('Here is the summary.\n\nIt has three parts.\n\nThat is all.')).toBe(false);
        // Code, links and headings ask nothing.
        expect(asksUser('Search it here: https://example.com/find?q=cats')).toBe(false);
        expect(asksUser('Search it here: example.com/find?q=cats')).toBe(false);
        expect(asksUser('Results are at www.example.com/find?q=cats and example.org?page=2 now.')).toBe(false);
        expect(asksUser('Did you mean example.com/docs?')).toBe(true);
        expect(asksUser('Use `a ? b : c` for that.')).toBe(false);
        expect(asksUser('Run this:\n\n```sql\nSELECT * FROM t WHERE id = ?\n```')).toBe(false);
        expect(asksUser('### Why does this happen?\n\nThe cache was cold.')).toBe(false);
    });

    it('draws every icon it can settle on', () => {
        expect(EYES_GLYPHS).toContain('brain');
        expect(new Set(EYES_GLYPHS).size).toBe(EYES_GLYPHS.length);
    });
});

describe('replyMood', () => {
    it.each([
        // Apologies and errors: concerned.
        ["Sorry, I couldn't find that file.", 'apologetic'],
        ['MY APOLOGIES — that was the wrong folder.', 'apologetic'],
        ['I’m sorry to hear that.', 'apologetic'],
        ['The download failed: the server refused the connection.', 'worried'],
        ['I could not reach Lemonade Server.', 'worried'],
        ['Something went wrong while reading the PDF.', 'worried'],
        // Greetings and thanks: happy.
        ['Hello! What would you like to work on?', 'happy'],
        ['Hi there.', 'happy'],
        ["You're welcome!", 'happy'],
        ['Thanks for the details, here is the plan.', 'happy'],
        // A question back to the user: curious.
        ['Which folder should I search?', 'curious'],
        ['I found two files named notes.txt.\n\nWhich one do you mean?', 'curious'],
        // Nothing to react to: neutral.
        ['Here is the summary of the report.', null],
        ['', null],
    ])('%j -> %s', (reply, mood) => {
        expect(replyMood(reply)).toBe(mood);
    });

    it('only names states the eyes can draw', () => {
        for (const reply of ['Sorry.', 'Error.', 'Hello.', 'Why?']) {
            expect(EYES_MOODS).toContain(replyMood(reply));
        }
    });

    it('matches whole words only', () => {
        expect(replyMood('This is a highly detailed answer.')).toBeNull();
        expect(replyMood('The terror of the deep is a great film.')).toBeNull();
        expect(replyMood('Theyre in the errors.log file.')).toBeNull();
        expect(replyMood('The details are in error.log.')).toBeNull();
        expect(replyMood('Open logs/error and check the last line.')).toBeNull();
        expect(replyMood('Error: the file is missing.')).toBe('worried');
    });

    it('does not worry over an error she fixed', () => {
        expect(replyMood('I fixed the error, and the build passes now.')).toBeNull();
        expect(replyMood('I resolved the import errors in both files.')).toBeNull();
        expect(replyMood('I fixed one error, but the second test still failed.')).toBe('worried');
        expect(replyMood("I haven't fixed the error yet.")).toBe('worried');
        expect(replyMood('I have not fixed the error.')).toBe('worried');
        expect(replyMood('I never fixed the error.')).toBe('worried');
    });

    it('does not take quoted words as her own', () => {
        expect(replyMood('The server replied "Sorry, access denied" so I used the cached copy.')).toBeNull();
        expect(replyMood('The page says “Hello world” at the top.')).toBeNull();
        expect(replyMood('The log reads:\n\n> Sorry, something went wrong\n\nThat came from the proxy.')).toBeNull();
        expect(replyMood('Sorry, the server replied "access denied".')).toBe('apologetic');
    });

    it('reads a million-character reply in linear time', () => {
        const long = (unit: string) => unit.repeat(Math.ceil(1_000_000 / unit.length));
        for (const text of [long('a.'), long('a-'), long('error.'), long('a.bb'), long('x.com/a '), long('"a'), long('>\n')]) {
            const start = performance.now();
            replyMood(text);
            asksUser(text);
            expect(performance.now() - start).toBeLessThan(2000);
        }
    });

    it('ignores code blocks and inline code', () => {
        expect(replyMood('```python\nraise RuntimeError("sorry, failed")\n```\nThat is the function.')).toBeNull();
        expect(replyMood('Run `say hello` to test it.')).toBeNull();
        expect(replyMood('```js\nconsole.log("hi?")\n```')).toBeNull();
    });

    it('reads an apology or greeting only in the opening of a very long reply', () => {
        const body = 'The report covers revenue, costs and hiring for each quarter. '.repeat(5000);
        expect(replyMood(body + 'Sorry, that is all.')).toBeNull();
        expect(replyMood('Sorry, this is long. ' + body)).toBe('apologetic');
        expect(replyMood(body + '\n\nShall I continue?')).toBe('curious');
    });

    it('reads Arabic replies', () => {
        expect(replyMood('عذرًا، لم أجد الملف.')).toBe('apologetic');
        expect(replyMood('حدث خطأ أثناء قراءة الملف.')).toBe('worried');
        expect(replyMood('مرحبا! كيف يمكنني مساعدتك اليوم.')).toBe('happy');
        expect(replyMood('أي مجلد تقصد؟')).toBe('curious');
        expect(replyMood('هذا ملخص التقرير.')).toBeNull();
    });

    it('settles on the icon its reaction maps to', () => {
        const settle = (reply: string) => finalGlyph(replyMood(reply), reply);
        expect(settle('Sorry, I deleted the wrong file.')).toBe('tear');
        expect(settle('The build failed again.')).toBe('cloud');
        expect(settle('Happy to help!')).toBe('sun');
        expect(settle('Hello! Where are you flying from?')).toBe('question');
        expect(settle('Here is the summary.')).toBe('brain');
    });
});
