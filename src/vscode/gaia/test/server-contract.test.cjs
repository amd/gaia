/*
Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
SPDX-License-Identifier: MIT
*/

const assert = require('node:assert/strict');
const Module = require('node:module');
const { test } = require('node:test');

class LanguageModelTextPart {
    constructor(value) { this.value = value; }
}
class LanguageModelToolCallPart {
    constructor(callId, name, input) { Object.assign(this, { callId, name, input }); }
}
const vscode = {
    LanguageModelTextPart,
    LanguageModelToolCallPart,
    LanguageModelChatMessageRole: { User: 1, Assistant: 2 },
    LanguageModelChatToolMode: { Auto: 1, Required: 2 },
    window: { showWarningMessage() {} },
    workspace: {},
};
const originalLoad = Module._load;
Module._load = function(name, parent, main) {
    return name === 'vscode' ? vscode : originalLoad.call(this, name, parent, main);
};
const { GaiaChatModelProvider } = require('../out/provider');
const { convertTools } = require('../out/utils');
Module._load = originalLoad;

const secrets = { get: async () => undefined };
const running = { isCancellationRequested: false };
const chunk = (content, event) => ({
    ...(event && { gaia_event: event }), choices: [{ delta: { content }, finish_reason: null }],
});
const STOP = { choices: [{ delta: {}, finish_reason: 'stop' }] };

/** Send one chat request against a server answering with *frames*. */
async function chat(t, frames, { messages, tools } = {}) {
    t.mock.method(console, 'log', () => {});
    t.mock.method(console, 'error', () => {});
    let sent;
    t.mock.method(globalThis, 'fetch', async (_url, options) => {
        sent = JSON.parse(options.body);
        const lines = [...frames, '[DONE]']
            .map((f) => `data: ${typeof f === 'string' ? f : JSON.stringify(f)}\n\n`);
        return new Response(lines.join(''));
    });
    const parts = [];
    let error;
    try {
        await new GaiaChatModelProvider(secrets, 'test').provideLanguageModelChatResponse(
            { id: 'gaia', maxInputTokens: 1000, maxOutputTokens: 1000 },
            messages ?? [{ role: 1, content: [new LanguageModelTextPart('hi')] }],
            { tools }, { report: (part) => parts.push(part) }, running,
        );
    } catch (caught) { error = caught; }
    return {
        error, sent,
        text: parts.filter((p) => p instanceof LanguageModelTextPart).map((p) => p.value).join(''),
        calls: parts.filter((p) => p instanceof LanguageModelToolCallPart),
    };
}

test('a server error chunk fails the request with the server\'s message', async (t) => {
    const { error, text } = await chat(t, [
        chunk('Partial'), { error: { message: 'model crashed', type: 'server_error' } },
    ]);
    assert.match(error?.message ?? '', /model crashed/);
    assert.equal(text, 'Partial');
});

test('an unreadable stream line fails the request', async (t) => {
    const { error } = await chat(t, ['{"choices":', STOP]);
    assert.match(error?.message ?? '', /can't read/);
});

test('a tool call with broken arguments fails the request', async (t) => {
    const { error } = await chat(t, [
        { choices: [{ delta: { tool_calls: [{ index: 0, id: 'c', function: { name: 'x', arguments: '{"a":' } }] } }] },
        STOP,
    ]);
    assert.match(error?.message ?? '', /Invalid JSON for tool call/);
});

for (const answer of [
    'Your Plan B is fine\n', 'Error: handling in Go works like this.\n',
    'Warning: hot\n', 'Using tool: grep\n', 'COMPLETION: done\n', 'Step 1/3\n',
]) {
    test(`answer text is shown as written: ${JSON.stringify(answer)}`, async (t) => {
        assert.equal((await chat(t, [chunk(answer, 'final_answer'), STOP])).text, answer);
        assert.equal((await chat(t, [chunk(answer), STOP])).text, answer);
    });
}

test('status lines are decorated by event, and bookkeeping is hidden', async (t) => {
    const { text } = await chat(t, [
        chunk('Processing request...\n', 'processing_start'),
        chunk('PLANNING: Creating or refining plan\n', 'state'),
        chunk('Using tool: read_file\n', 'tool_usage'),
        chunk('ERROR RECOVERY: Handling previous error\n', 'state'),
        chunk('COMPLETION: Finalizing response\n', 'state'),
        chunk('Warning: low memory\n', 'warning'),
        chunk('Completed in 2 steps\n', 'completion'),
        STOP,
    ]);
    assert.equal(text, '🚀 Processing request...\n🔄 PLANNING: Creating or refining plan\n'
        + '🔧 Using tool: read_file\n⚠️ Warning: low memory\n\n✅ Completed in 2 steps\n\n');
});

test('tool schemas keep the types they declare', () => {
    const { tools } = convertTools({ tools: [{ name: 'resize', description: '', inputSchema: {
        type: 'object',
        properties: { size: { type: 'number' }, width: { type: 'number' }, mode: { enum: ['fit', 'fill'] }, n: { type: 'integer' } },
    } }] });
    assert.deepEqual(tools[0].function.parameters.properties, {
        size: { type: 'number' }, width: { type: 'number' }, mode: { enum: ['fit', 'fill'] }, n: { type: 'integer' },
    });
});

test('every tool is sent under a distinct valid name', () => {
    const names = ['my.tool', 'my_tool', 'my__tool', '1st', 'a'.repeat(70) + 'x', 'a'.repeat(70) + 'y'];
    const { tools, toolNames } = convertTools({ tools: names.map((name) => ({ name, description: '' })) });
    const sent = tools.map((tool) => tool.function.name);
    assert.equal(new Set(sent).size, names.length);
    for (const name of sent) { assert.match(name, /^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/); }
    assert.deepEqual(sent.map((name) => toolNames.get(name)), names);
    assert.equal(sent[1], 'my_tool');
    assert.equal(sent[2], 'my__tool');
});

test('a returned call names the tool VS Code offered, and history uses the sent name', async (t) => {
    const tools = [{ name: 'my.tool', description: '' }];
    const native = { choices: [{ delta: { tool_calls: [{ index: 0, id: 'c', function: { name: 'my_tool', arguments: '{}' } }] } }] };
    const inText = chunk('<|tool_call_begin|>my_tool:0<|tool_call_argument_begin|>{"a":1}<|tool_call_end|>');
    const messages = [
        { role: 2, content: [new LanguageModelToolCallPart('c0', 'my.tool', {})] },
        { role: 1, content: [{ callId: 'c0', content: [] }] },
    ];
    const { calls, sent, error } = await chat(t, [native, inText, STOP], { tools, messages });
    assert.equal(error, undefined);
    assert.deepEqual(calls.map((call) => call.name), ['my.tool', 'my.tool']);
    assert.equal(sent.tools[0].function.name, 'my_tool');
    assert.equal(sent.messages[0].tool_calls[0].function.name, 'my_tool');
});

test('advertised limits are the server\'s, and modest when it gives none', async (t) => {
    t.mock.method(globalThis, 'fetch', async () => Response.json({ data: [
        { id: 'gaia', max_input_tokens: 32768, max_output_tokens: 16384 },
        { id: 'silent', max_input_tokens: null, max_output_tokens: null },
    ] }));
    const infos = await new GaiaChatModelProvider(secrets, 'test')
        .provideLanguageModelChatInformation({ silent: true }, running);
    assert.deepEqual(infos.map((i) => [i.maxInputTokens, i.maxOutputTokens]), [[32768, 16384], [8192, 4096]]);
});

test('a chat too long for the model says how long, the limit and what to do', async (t) => {
    const messages = [{ role: 1, content: [new LanguageModelTextPart('word '.repeat(2000))] }];
    const { error, sent } = await chat(t, [STOP], { messages });
    assert.equal(sent, undefined);
    assert.match(error?.message ?? '', /needs about \d{4} tokens, and gaia holds 1000\. Start a new chat/);
});
