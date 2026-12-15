// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * Using GAIA after setup: chats, permission questions, documents and connectors,
 * through the real backend and the real gaiacpp. Only the model is fake: the
 * script says which tools it calls, and the agent runs them for real, so these
 * check the file on disk and what reached the model, not only the screen.
 */

import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import type { Page } from '@playwright/test';

import { CHAT_MODEL, EMBEDDER, GAIACPP, PYTHON, REPO, answers, expect, finished, send, test, type Rule } from './harness';

const card = (page: Page) => page.locator('.perm-card');

test.skip(!GAIACPP && !process.env.CI, 'set GAIA_E2E_GAIACPP to a built gaiacpp');

test.beforeEach(async ({ page, journey, say, open }) => {
    expect(GAIACPP, 'GAIA_E2E_GAIACPP must name the gaiacpp these journeys run').not.toBe('');
    journey.markSetUp();
    await journey.startFake({ models: [CHAT_MODEL, EMBEDDER] });
    await journey.startBackend({ GAIA_HARNESS_RAM_GB: '64' });
    await open();
    await expect(page.getByRole('main', { name: say('newChat.label') })).toBeVisible({ timeout: 2 * 60_000 });
});

test('a chat keeps its history over two turns, and both survive a reload', async ({ page, journey, say, shot }) => {
    journey.play([
        { when: 'first-turn', then: 'Answer one.' },
        { when: 'second-turn', then: 'Answer two.' },
    ]);
    await send(page, say, 'first-turn: my dog is called Biscuit');
    await expect(answers(page).last()).toContainText('Answer one.', { timeout: 2 * 60_000 });
    await send(page, say, 'second-turn: what is my dog called?');
    await expect(answers(page).last()).toContainText('Answer two.');
    await shot('two-turns');

    const turn = journey.turnsAsking('second-turn').at(-1);
    expect(turn?.said?.join('\n'), 'what the model was sent on the second turn').toContain('Biscuit');

    await page.reload();
    await expect(answers(page)).toHaveCount(2);
    await expect(answers(page).first()).toContainText('Answer one.');
    await expect(answers(page).last()).toContainText('Answer two.');
});

/** A scripted turn in which the agent writes a file outside the chat's folders. */
const writeRule = (when: string, path: string, content = 'written by GAIA'): Rule => ({
    when, tool_calls: [{ name: 'file_write', arguments: { path, content } }], then: 'The tool said:', echo_results: true,
});

test('a write asks first: Deny leaves no file, Allow once writes it, and Always allow stops asking', async ({ page, journey, say, shot }) => {
    const outside = journey.folder('outside');
    const path = (name: string) => join(outside, `${name}.txt`);
    journey.play([
        ...['denied', 'once', 'always'].map((name) => writeRule(`write-${name}`, path(name))),
        writeRule('write-again', path('once'), 'written again'),
    ]);

    // Asks for the file, lets the chat use its location, and leaves the write's own question up.
    const askToWrite = async (name: string) => {
        await send(page, say, `write-${name} please`);
        await expect(card(page)).toContainText(path(name), { timeout: 2 * 60_000 });
        await card(page).getByRole('button', { name: say('prompt.allowForChat') }).click();
        await expect(card(page)).toContainText('written by GAIA');
        expect(existsSync(path(name)), 'written before the answer').toBe(false);
    };

    await askToWrite('denied');
    await shot('write-question');
    await card(page).getByRole('button', { name: say('prompt.deny') }).click();
    await finished(page, say, 1);
    expect(existsSync(path('denied')), 'written though denied').toBe(false);

    await askToWrite('once');
    await card(page).getByRole('button', { name: say('prompt.allowOnce') }).click();
    await finished(page, say, 2);
    expect(readFileSync(path('once'), 'utf-8')).toBe('written by GAIA');

    await askToWrite('always');
    await card(page).getByRole('button', { name: /^Always allow/ }).click();
    await finished(page, say, 3);
    expect(readFileSync(path('always'), 'utf-8')).toBe('written by GAIA');

    await send(page, say, 'write-again please');
    await finished(page, say, 4);
    expect(readFileSync(path('once'), 'utf-8'), 'Always allow covers the folder').toBe('written again');
    await shot('always-allowed');
});

test('Stop ends a slow reply, and the chat takes the next message', async ({ page, journey, say, shot }) => {
    // Each reply is logged when it is sent, so one logged tool call means the second request is waiting.
    journey.play([
        { when: 'slow-turn', tool_calls: [{ name: 'list_skills', arguments: {} }], then: 'Too late.', delay: 12 },
        { when: 'after-stop', then: 'Back again.' },
    ]);
    await send(page, say, 'slow-turn');
    await expect.poll(() => journey.turnsAsking('slow-turn').length, { timeout: 60_000 }).toBeGreaterThan(0);
    const stop = page.getByRole('button', { name: say('composer.stop'), exact: true });
    await expect(stop).toBeVisible({ timeout: 60_000 });
    await shot('working');
    await stop.click();
    await expect(stop).toHaveCount(0, { timeout: 15_000 });
    await send(page, say, 'after-stop');
    await expect(answers(page).last()).toContainText('Back again.', { timeout: 30_000 });
    await expect(page.getByText('Too late.')).toHaveCount(0);
    await shot('stopped');
});

test('a message typed while GAIA answers waits its turn, then sends by itself', async ({ page, journey, say, shot }) => {
    journey.play([{ when: 'busy-turn', then: 'First done.', delay: 8 }, { when: 'queued-turn', then: 'Second done.' }]);
    await send(page, say, 'busy-turn');
    await expect(page.getByRole('button', { name: say('composer.stop'), exact: true })).toBeVisible({ timeout: 60_000 });
    await send(page, say, 'queued-turn');
    await expect(page.getByRole('list', { name: say('queue.listAria') })).toContainText('queued-turn');
    await shot('queued');
    await expect(answers(page).first()).toContainText('First done.', { timeout: 60_000 });
    await expect(answers(page).last()).toContainText('Second done.', { timeout: 60_000 });
    await expect(page.getByRole('list', { name: say('queue.listAria') })).toHaveCount(0);
    expect(journey.turnsAsking('queued-turn').length, 'sent once').toBe(1);
});

test('Full access runs a write without asking, in that chat only', async ({ page, journey, say, shot }) => {
    const outside = journey.folder('outside');
    journey.play(['trusted', 'other'].map((name) => writeRule(`write-${name}`, join(outside, `${name}.txt`))));
    const chip = page.locator('.composer-chip-permission');
    await chip.click();
    const menu = page.getByRole('dialog', { name: say('env.permission') });
    await menu.getByText(say('perm.full'), { exact: true }).click();
    const turnOn = menu.getByRole('button', { name: say('env.turnOn') });
    // A click scrolls to the button first; a person has to see it.
    await expect(turnOn).toBeInViewport({ ratio: 1 });
    await shot('confirm-full');
    await turnOn.click();
    await expect(chip).toContainText(say('perm.full'));
    await send(page, say, 'write-trusted please');
    await finished(page, say, 1);
    await expect(card(page)).toHaveCount(0);
    expect(existsSync(join(outside, 'trusted.txt'))).toBe(true);
    await shot('full-access');

    await page.getByRole('button', { name: say('sidebar.newChat') }).first().click();
    await expect(chip).toContainText(say('env.ask'));
    await send(page, say, 'write-other please');
    await expect(card(page)).toBeVisible({ timeout: 60_000 });
    expect(existsSync(join(outside, 'other.txt')), 'another chat writes unasked').toBe(false);
});

test('a document added to a chat is found and read by the agent', async ({ page, journey, say, shot }) => {
    const file = join(journey.folder('papers'), 'boathouse.txt');
    writeFileSync(file, 'Notes for the caretaker.\nThe access code for the Halvorsen boathouse is 7319-KESTREL.\nLock up by nine.\n');
    journey.play([{
        when: 'what-is-the-code', tool_calls: [{ name: 'query_documents', arguments: { query: 'Halvorsen boathouse access code' } }], then: 'The document says:', echo_results: true,
    }]);
    await page.getByRole('button', { name: say('sidebar.documents'), exact: true }).first().click();
    const library = page.getByRole('dialog', { name: say('docs.title') });
    await library.locator('input[type=file]').setInputFiles(file);
    await expect(library.locator('.doc-row')).toContainText('boathouse.txt', { timeout: 60_000 });
    await expect(library.locator('.doc-row .doc-meta')).toBeVisible({ timeout: 60_000 });
    await shot('library');
    await library.getByRole('button', { name: say('docs.close') }).click();
    await send(page, say, 'what-is-the-code?');
    await finished(page, say, 1);
    await shot('answer');
    await expect(answers(page).last()).toContainText('7319-KESTREL');
});

test('a tool server the user added works in chat, and goes when it is turned off', async ({ page, journey, say, shot }) => {
    const stub = join(REPO, 'tests', 'fixtures', 'gaia', 'mcp_stub', 'acme_mcp.py');
    writeFileSync(join(journey.home, '.gaia', 'mcp_servers.json'), JSON.stringify({
        mcpServers: { acme_orders: { command: PYTHON, args: [stub, '--server', 'orders'] } },
    }));
    const lookup = { tool_calls: [{ name: 'mcp_acme_orders_lookup_order', arguments: { order_id: 'ACME-40417' } }], then: 'The order says:', echo_results: true };
    journey.play([{ when: 'find-order', ...lookup }, { when: 'order-again', ...lookup }]);

    await send(page, say, 'find-order ACME-40417');
    // The server declares this lookup read-only, so it needs no approval.
    await finished(page, say, 1);
    await expect(answers(page).last()).toContainText('PW-7731-QX');

    await page.getByRole('button', { name: say('settings.section.connectors'), exact: true }).first().click();
    await page.locator('.connector-tile[data-connector-id*="acme"] .connector-tile-header').click();
    const use = page.getByRole('checkbox', { name: 'acme_orders' });
    await expect(use).toBeChecked();
    await shot('connectors');
    await page.locator('.toggle-switch', { has: use }).click();
    await expect(use).not.toBeChecked();
    await page.keyboard.press('Escape');

    await send(page, say, 'order-again ACME-40417');
    await finished(page, say, 2);
    await expect(answers(page).last()).not.toContainText('PW-7731-QX');
    await shot('turned-off');
});
