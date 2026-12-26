// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * First-run setup, one scene per screen and state, for `rtl.visual.ts` and
 * `screens.visual.ts`. A Strix Halo where Qwen won't fit 16 GB and an FLM model
 * is installed. Shapes follow /api/setup/plan and /api/setup/status.
 */

import { expect, type Locator, type Page } from '@playwright/test';
import { AGENT_DOWNLOAD_FAILED, AGENT_DOWNLOADING, SETTINGS, shownText, withAgentPrograms, type AgentProgramsAnswers } from './fixtures';

const entry = (over: Record<string, unknown> & { id: string }) => ({
    roles: ['chat'], purpose: 'Answers your chats', if_skipped: null, recipe: 'llamacpp', size_gb: 1, full_size_gb: 1,
    partial: false, partial_gb: 0, downloaded: false, in_lemonade: true, recommended: false, planned: false,
    gaia_model: true, selected: false, skipped: false, chat_choice: true, support: 'verified', reads_images: false,
    creates_images: true, reads_mail: true, source: 'huggingface.co/amd', fits: true, need_gb: 2, capacity_gb: 16, fit_reason: null,
    setup_offer: over.fits !== false, ...over,
});

const GEMMA_ID = 'Gemma-4-E4B-it-GGUF';
const QWEN_ID = 'Qwen3.6-35B-A3B-GGUF';
const EMBED_ID = 'user.embeddinggemma-300m-GGUF';
const LONG_NAME = 'Qwen3.6 35B A3B Multimodal Extended Reasoning Preview GGUF Q4_K_M with a 64K context window';

const GEMMA = entry({ id: GEMMA_ID, name: 'Gemma 4 E4B (Multimodal)', roles: ['chat', 'vision'], size_gb: 5.97, full_size_gb: 5.97, recommended: true, planned: true, selected: true, need_gb: 8.3, reads_images: true, creates_images: false, reads_mail: false });
const EMBED = entry({ id: EMBED_ID, name: 'EmbeddingGemma 300M', roles: ['embedding'], purpose: 'Searches your files', size_gb: 0.33, full_size_gb: 0.33, recommended: true, planned: true, selected: true, chat_choice: false, need_gb: 1.3 });
const QWEN = entry({ id: QWEN_ID, name: 'Qwen3.6 35B A3B (Multimodal)', roles: ['chat', 'vision'], size_gb: 23.3, full_size_gb: 23.3, fits: false, need_gb: 26.8, reads_images: true });
const MINE = entry({ id: 'user.my-own-model-GGUF', name: 'My own model', gaia_model: false, downloaded: true, size_gb: 0, support: 'untested', fits: null, need_gb: null, capacity_gb: null });
const FLM = entry({ id: 'gemma4-it-e2b-FLM', name: 'Gemma 4 E2B (NPU)', recipe: 'flm', size_gb: 0, downloaded: true, gaia_model: false, fits: null, need_gb: null, capacity_gb: null });
const SPEECH = entry({ id: 'Whisper-Large-v3-Turbo', name: 'Whisper Large v3 Turbo', roles: ['speech'], purpose: 'Turns speech into text', size_gb: 1.6, support: null, chat_choice: false });
const VOICE = entry({ id: 'kokoro-v1', name: 'Kokoro', roles: ['voice'], purpose: 'Reads answers aloud', size_gb: 0.3, support: null, chat_choice: false });
const IMAGES = entry({ id: 'SDXL-Turbo', name: 'SDXL Turbo', roles: ['image_creation'], purpose: 'Makes pictures', size_gb: 6.9, support: null, chat_choice: false });

// GAIA's own NPU model, which setup lists on a PC whose NPU holds it.
const NPU = entry({ id: 'gemma4-it-e4b-FLM', name: 'Gemma 4 E4B (NPU)', recipe: 'flm', roles: ['chat'], size_gb: 9.1, full_size_gb: 9.1, fits: true, need_gb: 10.2, reads_images: false });
const CATALOG = [GEMMA, EMBED, QWEN, NPU, MINE, FLM, SPEECH, VOICE, IMAGES];

const COMPONENTS = [
    { id: 'server', version: '10.9.1', size_gb: 0.007, source: 'github.com/lemonade-sdk/lemonade/releases', installed: false },
    { id: 'backend', version: null, size_gb: 0.141, source: 'github.com/ggml-org/llama.cpp', installed: null },
    { id: 'agent', version: null, size_gb: null, source: 'hub.amd-gaia.ai', installed: true },
];

const BACKENDS = [
    { recipe: 'llamacpp', backend: 'vulkan', state: 'installed', default: true },
    { recipe: 'llamacpp', backend: 'cpu', state: 'installable', default: false },
    { recipe: 'flm', backend: 'npu', state: 'unsupported', default: false },
];

const PLAN = {
    profile: 'gaia', lemonade: { mode: 'gaia', url: 'http://127.0.0.1:13305/api/v1', reachable: true },
    chat_model: { id: GEMMA_ID, user_set: false, size_gb: 5.97, downloaded: false },
    recommended_model: GEMMA_ID, decided_after_server: false, memory_gb: 16, memory_source: 'AMD iGPU',
    capacity_gb: 16, disk: { path: 'C:\\Users\\you\\.cache\\huggingface\\hub', free_gb: 25.3, source: 'lemonade' },
    download_gb: 6.3, disk_warning: null, skipped_models: [], options: [], models: [], catalog: CATALOG,
    components: COMPONENTS, backends: BACKENDS,
    system: {
        gaia_version: '0.25.4', gaia_home: 'C:\\Users\\you\\.gaia', agent_version: '0.3.3', lemonade_version: '2026.44.1',
        os: 'Windows 11 Pro 6.3 (Build 26300)', processor: 'AMD RYZEN AI MAX+ 395 w/ Radeon 8060S', physical_memory: '128.00 GB',
        devices: [
            { kind: 'cpu', name: 'AMD RYZEN AI MAX+ 395 w/ Radeon 8060S', family: 'x86_64', available: true, cores: 16, threads: 32 },
            { kind: 'amd_gpu', name: 'AMD Radeon(TM) 8060S Graphics', family: 'gfx1151', available: true, integrated: true },
            { kind: 'amd_npu', name: 'AMD RYZEN AI MAX+ 395 w/ Radeon 8060S', family: 'XDNA2', available: true },
        ],
    },
};

// A desktop APU plus a Radeon card: setup sizes models on the iGPU, which Lemonade lists second here.
const IGPU_NAME = 'AMD Radeon(TM) 8060S Graphics';
const DGPU_NAME = 'AMD Radeon RX 7900 XTX';
const PLAN_TWO_GPUS = {
    ...PLAN,
    gpu_name: IGPU_NAME,
    system: { ...PLAN.system, devices: [{ kind: 'amd_gpu', name: DGPU_NAME, family: 'gfx1100', available: true, integrated: false }, ...PLAN.system.devices] },
};

export const PLAN_COLD = { ...PLAN, lemonade: { mode: 'gaia', url: null, reachable: false }, decided_after_server: true, catalog: [] };
// Everything setup would recommend is already on the PC.
const PLAN_PRESENT = {
    ...PLAN,
    download_gb: 0,
    catalog: CATALOG.map((e) => (e.planned ? { ...e, downloaded: true, size_gb: 0 } : e)),
};
const PLAN_SHORT = { ...PLAN, disk: { ...PLAN.disk, free_gb: 2.1 } };
// The chat model is here; the document model's file is too, but the model server hasn't registered it.
const PLAN_FILE_FOUND = {
    ...PLAN,
    catalog: CATALOG.map((e) => (e.id === EMBED_ID
        ? { ...e, downloaded: false, size_gb: 0, partial: false }
        : e.planned ? { ...e, downloaded: true, size_gb: 0 } : e)),
};
// A 16 GB laptop: GAIA keeps 10.7 GB for other apps, so Qwen3.5 2B is the pick (13.1 GB left) and reads
// images itself; the 4B and Gemma would load but are tight.
const QWEN_2B = entry({ id: 'Qwen3.5-2B-GGUF', name: 'Qwen3.5 2B (Multimodal)', roles: ['chat'], size_gb: 2.01, full_size_gb: 2.01, recommended: true, planned: true, selected: true, need_gb: 4.1, capacity_gb: 10.7, reads_images: true, creates_images: false, reads_mail: false });
const QWEN_4B = entry({ id: 'Qwen3.5-4B-GGUF', name: 'Qwen3.5 4B (Multimodal)', roles: ['chat'], size_gb: 3.58, full_size_gb: 3.58, need_gb: 7.4, capacity_gb: 10.7, reads_images: true, creates_images: false, reads_mail: false, tight: true });
const PLAN_SMALL_PC = {
    ...PLAN,
    chat_model: { id: 'Qwen3.5-2B-GGUF', user_set: false, size_gb: 2.01, downloaded: false },
    recommended_model: 'Qwen3.5-2B-GGUF', left_for_apps_gb: 13.1, memory_gb: 10, capacity_gb: 10.7, download_gb: 2.3,
    catalog: [QWEN_2B, EMBED, QWEN_4B, { ...GEMMA, recommended: false, planned: false, selected: false, capacity_gb: 10.7, tight: true }, { ...QWEN, capacity_gb: 10.7 }],
};
// #6632: Linux with an NPU Lemonade reports, but memlock at 8 MB and no access to the device.
const PLAN_NPU_NOT_READY = {
    ...PLAN,
    npu: {
        present: true,
        ready: false,
        problems: [
            { code: 'access', title: '', fix: '', params: { device: '/dev/accel/accel0', group: 'render' } },
            { code: 'memlock', title: '', fix: '', params: { limit: '8 MB', fix: 'apply' } },
            { code: 'runtime', title: '', fix: '', params: { detail: 'flm-real: error while loading shared libraries: libreadline.so.8: cannot open shared object file' } },
        ],
    },
};
const PLAN_NO_VISION = { ...PLAN, chat_model: { id: MINE.id, user_set: true, size_gb: 0, downloaded: true }, recommended_model: null };
// A chat model that reads no images, beside four downloaded ones that do.
const TEXT_ONLY = entry({ id: 'gpt-oss-20b-mxfp4-GGUF', name: 'gpt-oss 20B', downloaded: true, size_gb: 0, planned: true, selected: true });
const PLAN_VISION_CHOICES = {
    ...PLAN,
    chat_model: { id: TEXT_ONLY.id, user_set: true, size_gb: 0, downloaded: true },
    catalog: [
        TEXT_ONLY,
        ...[{ ...QWEN, roles: ['chat'] }, GEMMA, QWEN_4B, QWEN_2B].map((e) => ({ ...e, fits: true, setup_offer: true, reads_images: true, downloaded: true, size_gb: 0 })),
        EMBED,
    ],
};
const PLAN_TOO_BIG = {
    ...PLAN,
    chat_model: { id: QWEN_ID, user_set: true, size_gb: 23.3, downloaded: false },
    catalog: CATALOG.map((e) => (e.id === QWEN_ID ? { ...e, planned: true, selected: true, setup_offer: true } : e)),
};
// Lemonade sees the NPU, but FastFlowLM can't run on this PC (#6632).
const NPU_UNUSABLE = { fits: false, fit_code: 'npu', fit_reason: 'needs an AMD Ryzen AI NPU and its driver' };
const PLAN_NPU_UNUSABLE = { ...PLAN, catalog: CATALOG.map((e) => (e.recipe === 'flm' ? { ...e, ...NPU_UNUSABLE } : e)) };
const PLAN_LONG = {
    ...PLAN,
    chat_model: { id: QWEN_ID, user_set: true, size_gb: 23.3, downloaded: false },
    catalog: CATALOG.map((e) => (e.id === QWEN_ID
        ? { ...e, name: LONG_NAME, planned: true, selected: true, fits: true, setup_offer: true, need_gb: 14.2, purpose: 'Answers your chats, reads your images and works through long documents', source: 'huggingface.co/amd/a-repository-with-a-very-long-name-that-keeps-on-going/resolve/main' }
        : e)),
};
const PLAN_DONE = { ...PLAN, catalog: CATALOG.map((e) => (e.gaia_model && !e.support ? e : { ...e, downloaded: true, size_gb: 0 })) };

const NO_GPU = { applies: false, show_in_setup: false, hidden_reason: 'This PC’s GPU has its own memory.', os: 'windows', method: 'unsupported', method_reason: '' };
const GPU = {
    applies: true, show_in_setup: true, hidden_reason: null, os: 'windows', method: 'guided',
    method_reason: 'On Windows this is set in AMD Software.', total_gb: 128, gpu_gb: 16, cpu_gb: 112,
    setting: { name: 'Variable Graphics Memory', current_gb: 16, min_gb: 4, max_gb: 96 }, reserve_gb: 16,
    needs_admin: true, needs_restart: true,
    presets: [{ setting_gb: 32, gpu_gb: 32, unlocks: [QWEN_ID] }, { setting_gb: 48, gpu_gb: 48, unlocks: [QWEN_ID] }, { setting_gb: 96, gpu_gb: 96, unlocks: [QWEN_ID] }],
    recommended_setting_gb: 32, models: [], pending: null, revert: { available: false, previous_setting_gb: null },
    guided_steps: ['Open AMD Software.', 'Set Variable Graphics Memory to 30 GiB.'],
};

const row = (id: string, roles: string[], state: string, done: number, total: number, extra: Record<string, unknown> = {}) => ({
    id, roles, state, bytes_done: done, bytes_total: total, speed_bps: 0, eta_s: null, error: null, error_kind: null,
    can_retry: state === 'failed', retrying_until: null, downloaded_before_gb: null, ...extra,
});

const test = (job: string, state: string, over: Record<string, unknown> = {}) => ({ job, subject: null, state, error: null, kind: null, seconds: null, ...over });

const RUN = {
    state: 'running', text: 'Downloading the models', chat_model: GEMMA_ID, skip_chat_model: false,
    steps: [], log_tail: [], command: 'gaia init --profile gaia',
    components: { server: 'done', backend: 'active' },
    logs: {
        check: ['$ gaia init --profile gaia --server-only', 'Step 1/5: Starting Lemonade Server...', 'server: done', 'The local model server is running'],
        download: ['$ gaia init --profile gaia', `Plan: ${EMBED_ID}, ${GEMMA_ID}`, 'backend: active', `${EMBED_ID}: downloaded`, `Downloading: ${GEMMA_ID} [====------] 34% (2.0 GB/5.97 GB)`],
    },
    models: [
        { ...row(EMBED_ID, ['embedding'], 'verifying', 330e6, 330e6), log: [`Downloading: ${EMBED_ID}`, '[==========] 100% (330 MB/330 MB)', 'Downloaded'] },
        { ...row(GEMMA_ID, ['chat', 'vision'], 'downloading', 2e9, 5.97e9), log: [`Downloading: ${GEMMA_ID}`, 'Fetching unsloth/gemma-4-E4B-it-GGUF:Q4_K_M from huggingface.co', '[===-------] 34% (2.0 GB/5.97 GB)'] },
    ],
    overall: { bytes_done: 2.33e9, bytes_total: 6.3e9, speed_bps: 0, eta_s: null, percent: 36, failed: 0 },
};
// Before any model row: the run is still fetching the parts around the models.
const RUN_PARTS = { ...RUN, models: [], overall: undefined, percent: 45, size: '63 MB of 141 MB' };
const RUN_ROW_FAILED = {
    ...RUN,
    components: { server: 'done', backend: 'failed' },
    models: [
        row(EMBED_ID, ['embedding'], 'verifying', 330e6, 330e6),
        row(GEMMA_ID, ['chat', 'vision'], 'failed', 2e9, 5.97e9, { error: 'Connection reset by peer', error_kind: 'network' }),
        row(QWEN_ID, ['chat'], 'downloading', 7.6e9, 23.3e9),
    ],
    overall: { bytes_done: 9.93e9, bytes_total: 29.6e9, speed_bps: 0, eta_s: null, percent: 33, failed: 1 },
};
// The models came down, then reading the candidate's own agent build timed out.
const RUN_AGENT_COMPONENT_FAILED = {
    ...RUN, state: 'failed',
    components: { server: 'done', backend: 'done', agent: 'failed' },
    component_kinds: { agent: 'transient' },
    error: "`gaia init --profile gaia` failed (exit 1): GAIA 0.25.4rc11 is release candidate v0.25.4-rc11, which installs the GAIA agent built from its own commit. Could not read https://github.com/amd/gaia/releases/download/v0.25.4-rc11/gaia-agent-release.json (tried 3 times): HTTPSConnectionPool(host='github.com', port=443): Read timed out. (read timeout=30)",
    models: [row(EMBED_ID, ['embedding'], 'ready', 330e6, 330e6), row(GEMMA_ID, ['chat', 'vision'], 'ready', 5.97e9, 5.97e9)],
    overall: { bytes_done: 6.3e9, bytes_total: 6.3e9, speed_bps: 0, eta_s: null, percent: 100, failed: 0 },
};
// Every model is down; the GAIA assistant, which reports no bytes, is still coming.
const RUN_AGENT_COMING = {
    ...RUN,
    components: { server: 'done', backend: 'done', agent: 'active' },
    models: [row(EMBED_ID, ['embedding'], 'verifying', 330e6, 330e6), row(GEMMA_ID, ['chat', 'vision'], 'verifying', 5.97e9, 5.97e9)],
    overall: { bytes_done: 6.3e9, bytes_total: 6.3e9, speed_bps: 0, eta_s: null, percent: 100, failed: 0 },
};
// Every byte is in and nothing else is coming; the models wait on their load check.
const RUN_CHECKING = {
    ...RUN,
    components: { server: 'done', backend: 'done' },
    models: [row(EMBED_ID, ['embedding'], 'verifying', 330e6, 330e6), row(GEMMA_ID, ['chat', 'vision'], 'verifying', 5.97e9, 5.97e9)],
    overall: { bytes_done: 6.3e9, bytes_total: 6.3e9, speed_bps: 0, eta_s: null, percent: 100, failed: 0 },
};
/** The overall line's time estimate, in English or Arabic. */
const TIME_ESTIMATE = /Estimating|\bleft\b|التقدير|يتبقى/;
const RUN_LONG = {
    ...RUN,
    models: [row(QWEN_ID, ['chat', 'vision'], 'downloading', 7.6e9, 23.3e9)],
    overall: { bytes_done: 7.6e9, bytes_total: 23.3e9, speed_bps: 0, eta_s: null, percent: 32, failed: 0 },
};

const DONE_ROWS = [row(EMBED_ID, ['embedding'], 'ready', 330e6, 330e6), row(GEMMA_ID, ['chat', 'vision'], 'verifying', 5.97e9, 5.97e9)];
const RUN_TESTING = {
    ...RUN, state: 'verifying', models: DONE_ROWS,
    tests: [
        test('server', 'passed', { seconds: 1 }),
        test('chat', 'passed', { subject: GEMMA_ID, seconds: 14 }),
        test('vision', 'running', { subject: GEMMA_ID }),
    ],
};
const failedTests = (kind: string, error: string) => ({
    ...RUN, state: 'failed', error, models: DONE_ROWS,
    tests: [test('server', 'passed', { seconds: 1 }), test('chat', 'failed', { subject: GEMMA_ID, kind, error })],
});
const LONG_ERROR = 'llama-server stopped with exit code 3221225477 while loading C:\\Users\\you\\.cache\\huggingface\\hub\\models--amd--a-very-long-repository-name\\snapshots\\0123456789abcdef\\model-00001-of-00002.gguf';
const RUN_TEST_LONG = {
    ...failedTests('broken', LONG_ERROR),
    tests: [test('server', 'passed', { seconds: 1 }), test('chat', 'failed', { subject: QWEN_ID, kind: 'broken', error: LONG_ERROR })],
};
const RUN_OPTIONAL_FAILED = {
    ...RUN, state: 'verifying', models: DONE_ROWS,
    tests: [
        test('chat', 'passed', { subject: GEMMA_ID, seconds: 14 }),
        test('speech', 'failed', { subject: SPEECH.id, kind: 'broken', error: 'The test sound came back empty.' }),
        test('agent', 'running'),
    ],
};
const NPU_CHAT_FAILED = "Gemma 4 E4B NPU loads on this PC's NPU, but GAIA's test chat on it got no answer. Test again, or choose another chat model. The setup report has the details.";
const RUN_AGENT_FAILED = {
    ...RUN, state: 'failed', error: NPU_CHAT_FAILED, models: DONE_ROWS,
    tests: [
        test('server', 'passed', { seconds: 1 }),
        test('chat', 'passed', { subject: NPU.id, seconds: 9 }),
        test('agent', 'failed', { subject: NPU.id, kind: 'agent', error: NPU_CHAT_FAILED, seconds: 31 }),
    ],
};
// The model passed; the real chat ran on the chosen gaiacpp, which could not reach the model server.
const NATIVE_SAID = 'the model server at http://127.0.0.1:13305/api/v1 did not answer (connection refused).';
const NATIVE_CHAT_FAILED = `The test chat runs on gaiacpp, and it didn't answer: ${NATIVE_SAID.slice(0, -1)}. Qwen3.6 35B A3B passed its own test, so the model isn't the problem. Finish setup on the Python agent, or test again. The setup report has the details.`;
const RUN_NATIVE_AGENT_FAILED = {
    ...RUN, state: 'failed', error: NATIVE_CHAT_FAILED, models: DONE_ROWS,
    tests: [
        test('server', 'passed', { seconds: 1 }),
        test('chat', 'passed', { subject: QWEN_ID, seconds: 21 }),
        test('agent', 'failed', { subject: QWEN_ID, kind: 'agent', agent: 'gaiacpp', agent_error: NATIVE_SAID, error: NATIVE_CHAT_FAILED, seconds: 4 }),
    ],
};
// The chosen gaiacpp isn't on this PC: the same two fixes a new chat offers (#8772).
const NATIVE_MISSING = 'gaiacpp is chosen as the agent but it is not installed on this PC (looked in: C:\\Users\\you\\.gaia\\bin\\gaiacpp.exe).';
const NATIVE_MISSING_FAILED = `The test chat couldn't run: ${NATIVE_MISSING.slice(0, -1)}. Download gaiacpp again, or finish setup on the Python agent. The setup report has the details.`;
const RUN_NATIVE_AGENT_MISSING = {
    ...RUN, state: 'failed', error: NATIVE_MISSING_FAILED, models: DONE_ROWS,
    tests: [
        test('server', 'passed', { seconds: 1 }),
        test('chat', 'passed', { subject: QWEN_ID, seconds: 21 }),
        test('agent', 'failed', {
            subject: QWEN_ID, kind: 'agent', agent: 'gaiacpp', agent_error: NATIVE_MISSING, error: NATIVE_MISSING_FAILED, seconds: 1,
            agent_problem: { code: 'gaiacpp_missing', detail: NATIVE_MISSING },
        }),
    ],
};
// The model passed, but this GAIA release has no gaiacpp to download: not a network fault.
const RUN_NATIVE_NO_RELEASE = {
    ...RUN, state: 'failed', models: DONE_ROWS,
    error: 'gaiacpp, the GAIA agent, could not be downloaded: this GAIA release has no gaiacpp to download. Use the Python agent, or update GAIA.',
    components: { server: 'done', backend: 'done', agent: 'failed' }, component_kinds: { agent: 'no_release' },
    tests: [test('server', 'passed', { seconds: 1 }), test('chat', 'passed', { subject: QWEN_ID, seconds: 21 })],
};
// A cloud setup: graphics support didn't arrive, so the search model was never fetched.
const RUN_CLOUD_BACKEND_FAILED = {
    ...RUN, state: 'failed', text: 'Setup stopped', chat_model: null, skip_chat_model: true,
    error: `Model '${EMBED_ID}' is not downloaded`,
    components: { server: 'done', backend: 'failed' }, component_kinds: { backend: 'transient' },
    models: [], overall: undefined,
    tests: [test('server', 'passed', { seconds: 1 })],
};
const RUN_CLOUD_READY = { ...RUN_CLOUD_BACKEND_FAILED, state: 'ready', text: 'GAIA is ready', error: null };
const RUN_READY = { ...RUN, state: 'ready', text: 'GAIA is ready', models: DONE_ROWS.map((m) => ({ ...m, state: 'ready' })) };

// Setup is ready; speech-to-text, added on the Download step, is downloading on its own.
const RUN_READY_EXTRA = {
    ...RUN_READY,
    models: [...RUN_READY.models, row(SPEECH.id, ['speech'], 'downloading', 0.56e9, 1.6e9, { speed_bps: 0.5e6, eta_s: 2080 })],
};
// Cancel › Stop with the required models on disk and only an extra still coming.
const RUN_EXTRAS_STOPPED = {
    ...RUN, state: 'cancelled', text: 'Setup stopped',
    models: [
        // Already on disk when this run started, so they report no byte counts (#8797).
        row(EMBED_ID, ['embedding'], 'unchecked', 0, 0),
        row(GEMMA_ID, ['chat', 'vision'], 'unchecked', 0, 0),
        row(SPEECH.id, ['speech'], 'cancelled', 0.56e9, 1.6e9),
    ],
    overall: { bytes_done: 0.56e9, bytes_total: 1.6e9, speed_bps: 0, eta_s: null, percent: 35, failed: 0 },
};

const SERVER_RUNNING = { state: 'running', server_only: true, text: 'Starting the local model server', steps: [], log_tail: [] };
/** GAIA's own engine won't start: a build that broke it (#7007). */
export const ENGINE_FAILED = {
    state: 'failed', server_only: true, steps: [], log_tail: [], components: { server: 'failed' },
    error: "lemond: /tmp/_MEIq1f0/libstdc++.so.6: version `GLIBCXX_3.4.32' not found (required by /usr/lib/lemonade/lemond)",
};
const SERVER_FAILED = {
    state: 'failed', server_only: true, steps: [], log_tail: [],
    error: "Your Lemonade Server at 127.0.0.1:9 isn't answering.",
    problem: {
        kind: 'server_unreachable', message: "Your Lemonade Server at 127.0.0.1:9 isn't answering.",
        start: "The model server GAIA uses is at 127.0.0.1:9. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.", use_gaia: true,
    },
};

const HARDWARE = { compatible: true, blockers: [], warnings: [], ram_gb: 128, gpu_name: 'AMD Radeon 8060S', npu_detected: true, disk_free_gb: 25, lemonade_running: true };
const HARDWARE_DISK_SHORT = {
    ...HARDWARE, compatible: false, disk_free_gb: 2.1,
    blockers: [`Not enough disk space: downloading ${GEMMA_ID} needs about 8.0 GB, but only 2.1 GB is free on ${PLAN.disk.path}.`],
    disk_short: { need_gb: 8, free_gb: 2.1, free_up_gb: 5.9, path: PLAN.disk.path },
};
/** No model server answered, so the GPU, NPU and model memory are unknown (#9584). */
const HARDWARE_TWO_GPUS = { ...HARDWARE, gpu_name: DGPU_NAME, gpu_names: [DGPU_NAME, 'AMD Radeon 8060S'] };
const HARDWARE_NO_SERVER = { ...HARDWARE, gpu_name: null, npu_detected: null, lemonade_running: false };
const HARDWARE_BLOCKED ={ ...HARDWARE, compatible: false, blockers: ['Needs 30 GB of disk; 4 GB free.'], warnings: ['Low memory: close other apps before you start.'] };

const providers = (gatewayReachable: boolean, envKey: boolean, localOnly = false) => {
    const blocked = localOnly
        ? { blocked: true, blocked_reason: 'Local only is on; turn it off in Settings to use cloud models.' }
        : {};
    return {
        providers: [
            { id: 'local', name: 'Local', remote: false, privacy_notice: '' },
            {
                id: 'fireworks', name: 'Fireworks AI', remote: true, privacy_notice: '', ...blocked,
                ...(envKey ? { key_source: 'environment', key_hint: '0000', env_var: 'FIREWORKS_API_KEY' } : {}),
            },
            { id: 'amd', name: 'AMD LLM Gateway', remote: true, privacy_notice: '', ...blocked, network: { reachable: gatewayReachable, detail: gatewayReachable ? null : "Can't reach llm-api.amd.com." } },
        ],
        active: { provider: 'local', model: GEMMA_ID, label: 'Gemma', remote: false, is_default: true },
        lemonade_error: null,
    };
};

interface SetupAnswers {
    status?: object;
    plan?: object;
    gpu?: object;
    hardware?: object;
    gatewayReachable?: boolean;
    /** A Fireworks key in the environment, which the Connect step names. */
    envKey?: boolean;
    /** Local only blocks cloud choices while leaving their explanation visible. */
    localOnly?: boolean;
    /** A Lemonade the user already runs, which Check this PC offers. */
    theirs?: boolean;
    /** The agent programs and the gaiacpp download, when a scene isn't about the default. */
    agent?: AgentProgramsAnswers;
    /** Continue was pressed with gaiacpp picked: setup's run waits for its download (as after a reload). */
    agentHeld?: boolean;
    /** How Test and connect goes: it works, it never answers (so Cancel shows), or the key is refused. */
    connect?: 'ok' | 'hang' | 'fail';
}

const CLOUD_MODELS = {
    provider: 'fireworks',
    models: [
        { id: 'accounts/fireworks/models/qwen3p6-35b-a3b', context_length: 262144, downloaded: true, labels: [], rank: 1, note: null, evidence: null },
        { id: 'accounts/fireworks/models/deepseek-v4p1-flash-1214', context_length: 131072, downloaded: true, labels: [], rank: 2, note: null, evidence: null },
    ],
};
const CONNECT_REFUSED = 'Fireworks AI did not accept this key (401 Unauthorized). Check the key and try again.';

const THEIRS_TARGET = {
    mode: 'gaia', saved_mode: null, source: 'default', base_url: null, saved_base_url: null, api_key_stored: false, offer: true,
    what_gaia_does: "GAIA downloads and runs its models on your server. It leaves your server's settings and your own models as they are.",
};
const THEIRS_FOUND = { found: { url: 'http://localhost:13305/api/v1', version: '2026.44.1', status: 'ok', message: null }, unchecked: [] };

/** First-run setup, every call the screens make answered from the backend's shapes. */
export async function withSetup(page: Page, { status = { state: 'idle' }, plan = PLAN, gpu = NO_GPU, hardware = HARDWARE, gatewayReachable = true, envKey = false, localOnly = false, theirs = false, agent, agentHeld = false, connect }: SetupAnswers = {}): Promise<void> {
    const prices = { provider: 'fireworks', models: [{ model: 'qwen', name: 'Qwen3.6', rank: 1, note: null, price: { input_per_million: 0.5, cached_input_per_million: 0.1, output_per_million: 3, source: 'list price' } }], source: 'Fireworks list price', note: null };
    const answers: Record<string, unknown> = {
        'GET /setup/check': { ready: false, stage: 'setup', reasons: [], steps: [{ key: 'server', label: 'Install the local model server', detail: 'about 1 minute' }] },
        'GET /setup/plan': plan,
        'GET /setup/status': status,
        'GET /gpu-memory': gpu,
        'GET /onboarding/preflight': hardware,
        'GET /onboarding/start': {
            cards: [
                { skill: 'research-report', title: 'Research a topic', note: 'A cited report from the web', prompt: 'Research: ', needs_input: true },
                { skill: 'check-in', title: 'Check in', note: 'Pick up where you left off', prompt: 'Good morning.', needs_input: false },
            ],
            working_folder: { path: '/home/you', name: 'you', gaia_folder: false, choosable: true },
        },
        'GET /lemonade/target': theirs ? THEIRS_TARGET : { mode: 'gaia', saved_mode: 'gaia', source: 'saved', base_url: null, saved_base_url: null, api_key_stored: false, offer: false, what_gaia_does: '' },
        'GET /lemonade/detect': theirs ? THEIRS_FOUND : { found: null, unchecked: [] },
        'GET /providers': providers(gatewayReachable, envKey, localOnly),
        'GET /spending/prices/fireworks': prices,
        'GET /spending/prices/amd': { provider: 'amd', models: [], source: null, note: 'Prices are set by the organization that runs the gateway.' },
        'GET /memory/settings': { enabled: true },
        'GET /settings': SETTINGS,
        'GET /spending': { month: '2026-10', total_usd: 0, turns: 0, unpriced_turns: 0, unreported_turns: 0, limit_usd: null, state: 'no_limit', by_model: [], price_source: 'list price', may_raise: true },
    };
    await page.route('**/api/**', async (route) => {
        const url = new URL(route.request().url());
        const key = `${route.request().method()} ${url.pathname.replace(/^\/api/, '')}`;
        if (key in answers) await route.fulfill({ json: answers[key] });
        else await route.fallback();
    });
    if (connect) await withConnect(page, connect);
    if (agent) await withAgentPrograms(page, agent);
    if (agentHeld) {
        await page.addInitScript(() => {
            sessionStorage.setItem('gaia.setup.agentPick', JSON.stringify({ id: 'gaiacpp', download: true, current: 'gaiapy' }));
            sessionStorage.setItem('gaia.setup.heldRun', JSON.stringify({ acknowledgeLowDisk: false }));
        });
    }
}

const hero = (page: Page) => page.locator('.setup-hero').first();

/** The checks stop on what they found; Continue goes on to the plan. */
export async function toPlan(page: Page): Promise<void> {
    await expect(page.locator('.found')).toBeVisible();
    await page.locator('.setup-footer .btn-primary').click();
    await expect(hero(page)).toBeVisible();
}

export async function toModels(page: Page): Promise<void> {
    await toPlan(page);
    await page.locator('.setup-footer .btn-secondary').click();
    await expect(page.locator('.mc-list').first()).toBeVisible();
}

/** GPU memory, opened from Customize. */
async function toGpu(page: Page): Promise<void> {
    await toModels(page);
    await page.locator('.setup-gpu-option .link-btn').click();
    await expect(page.locator('.gpu-presets')).toBeVisible();
}

/** Test and connect's calls; 'hang' leaves the connect unanswered so the screen stays mid-connect. */
async function withConnect(page: Page, how: 'ok' | 'hang' | 'fail'): Promise<void> {
    await page.route('**/api/providers/*/connect', async (route) => {
        if (how === 'hang') return;
        if (how === 'fail') await route.fulfill({ status: 400, json: { detail: CONNECT_REFUSED } });
        else await route.fulfill({ json: { provider: 'fireworks', connected: true } });
    });
    await page.route('**/api/providers/fireworks/models', (route) => route.fulfill({ json: CLOUD_MODELS }));
    // The priced rows name the same models the key lists, so the Default row connects.
    await page.route('**/api/spending/prices/fireworks', (route) => route.fulfill({
        json: { provider: 'fireworks', source: 'Fireworks list price', note: null, models: CLOUD_MODELS.models.map((m, i) => ({ model: m.id, name: i ? 'DeepSeek V4.1 Flash' : 'Qwen3.6 35B A3B', rank: m.rank, note: null, price: null })) },
    }));
    await page.route('**/api/providers/select', (route) => route.fulfill({
        json: { provider: 'fireworks', model: CLOUD_MODELS.models[0].id, label: 'Qwen3.6 35B A3B', remote: true, is_default: false },
    }));
}

/** "Use a cloud model" is always the last card on the plan. */
async function toKey(page: Page): Promise<void> {
    await toPlan(page);
    await page.locator('.setup-where-card').last().click();
    await page.locator('.setup-footer .btn-primary').click();
    await expect(page.locator('.setup-form')).toBeVisible();
}

/** The gateway's card sits between this PC and the cloud where the gateway answers. */
async function toGateway(page: Page): Promise<void> {
    await toPlan(page);
    await expect(page.locator('.setup-where-card')).toHaveCount(3);
    await page.locator('.setup-where-card').nth(1).click();
    await page.locator('.setup-footer .btn-primary').click();
    await expect(page.locator('.setup-form')).toBeVisible();
}

/** Type a key and press Test and connect. */
async function testAndConnect(page: Page): Promise<void> {
    await page.locator('#setup-key-input').fill('fw_test_0000');
    await page.locator('.setup-footer .btn-primary').click();
}

/** The Agent choice row for one agent program, found by its name: the rows' order is not part of the contract. */
export function agentRow(scope: Locator, id: 'gaiacpp' | 'gaiapy'): Locator {
    return scope.locator('[role="radio"]').filter({ has: scope.page().locator('.agent-choice-name', { hasText: new RegExp(`^${id}$`) }) });
}

// A tag hugs its words; a choice card stretches its spans unless told not to.
export async function expectSnugTags(scope: Locator): Promise<void> {
    const slack = await scope.locator('.setup-choice-tag').evaluateAll((tags) => tags.map((tag) => {
        const range = document.createRange();
        range.selectNodeContents(tag);
        return Math.round(tag.getBoundingClientRect().width - range.getBoundingClientRect().width);
    }));
    for (const s of slack) expect(s, 'a tag is wider than its words').toBeLessThan(30);
}

export interface SetupScene {
    name: string;
    answers?: SetupAnswers;
    reach: (page: Page) => Promise<void>;
}

/** Every setup screen, in its running, failed and long-content states. */
export const SETUP_SCENES: SetupScene[] = [
    {
        name: 'check-running',
        answers: { plan: PLAN_COLD, status: SERVER_RUNNING },
        reach: async (page) => {
            await expect(page.locator('.setup-result.is-done').first()).toBeVisible();
            await expect(page.locator('.setup-result.is-active').first()).toBeVisible();
            // A wait never leaves the bottom bar empty: it says what is going on and offers Cancel.
            await expect(page.locator('.setup-activity')).toBeVisible();
            await expect(page.locator('.setup-footer .btn-secondary')).toBeVisible();
        },
    },
    {
        name: 'check-found',
        reach: (page) => expect(page.locator('.found')).toBeVisible(),
    },
    {
        name: 'check-engine-failed',
        answers: { plan: PLAN_COLD, status: ENGINE_FAILED },
        reach: (page) => expect(page.locator('.setup-result.is-failed')).toBeVisible(),
    },
    {
        // Logs open: the page grows past the window, and the scrollbar belongs at the window's edge.
        name: 'check-help-open',
        reach: async (page) => {
            await expect(page.locator('.found')).toBeVisible();
            await page.locator('.setup-help-toggle').click();
            await expect(page.locator('#setup-help')).toBeVisible();
            await page.locator('#setup-help .setup-log-toggle').first().click();
            const edges = await page.evaluate(() => {
                const pane = document.querySelector('.setup-pane')!.getBoundingClientRect();
                const scroller = document.querySelector('.setup-scroll')!;
                const inner = document.querySelector('.setup-inner')!;
                return {
                    gap: Math.abs(pane.right - scroller.getBoundingClientRect().right) + Math.abs(pane.left - scroller.getBoundingClientRect().left),
                    innerScrolls: getComputedStyle(inner).overflowY !== 'visible',
                    gutter: getComputedStyle(scroller).scrollbarGutter,
                };
            });
            expect(edges.gap).toBeLessThan(1);
            expect(edges.innerScrolls).toBe(false);
            expect(edges.gutter).toContain('stable');
        },
    },
    {
        name: 'check-failed',
        answers: { plan: PLAN_COLD, status: SERVER_FAILED },
        reach: (page) => expect(page.locator('.setup-result.is-failed')).toBeVisible(),
    },
    {
        // Only the server failed: memory and the GPU are unknown, never failed or passed.
        name: 'check-server-down',
        // With no server the plan has no memory figures either.
        answers: { plan: { ...PLAN_COLD, memory_gb: null, capacity_gb: null }, status: SERVER_FAILED, hardware: HARDWARE_NO_SERVER },
        reach: async (page) => {
            await expect(page.locator('#setup-check-rows .setup-result.is-failed')).toHaveCount(1);
            await expect(page.locator('#setup-check-rows .setup-result.is-unchecked')).toHaveCount(2);
        },
    },
    {
        name: 'plan',
        reach: async (page) => {
            await toPlan(page);
            // This PC and the cloud are two cards of the same size, not a card and a link.
            const [local, cloud] = await page.locator('.setup-where-card').evaluateAll((cards) => cards.map((c) => c.getBoundingClientRect().width));
            expect(Math.abs(local - cloud)).toBeLessThan(1);
            await expect(page.locator('.setup-agent-line')).toBeVisible();
            await page.locator('.setup-disclosure summary').click();
            await expect(page.locator('.setup-contents')).toBeVisible();
        },
    },
    {
        // Moving on focuses the new step's title for screen readers, without drawing a box round it.
        name: 'plan-title-focused',
        reach: async (page) => {
            await toPlan(page);
            const title = page.locator('#setup-title');
            await expect(title).toBeFocused();
            expect(await title.evaluate((el) => getComputedStyle(el).outlineStyle)).toBe('none');
            expect(await title.evaluate((el) => getComputedStyle(el).boxShadow)).toBe('none');
        },
    },
    {
        name: 'plan-cloud-picked',
        reach: async (page) => {
            await toPlan(page);
            await page.locator('.setup-where-card').nth(1).click();
            await expect(page.locator('.setup-where-card.is-active')).toHaveCount(1);
            await expect(page.locator('.setup-where-card').nth(1)).toHaveClass(/is-active/);
        },
    },
    {
        // A 16 GB laptop says why it gets a smaller model.
        name: 'plan-small-pc',
        answers: { plan: PLAN_SMALL_PC },
        reach: async (page) => {
            await toPlan(page);
            // Private up front; evaluated, small PC and fits behind More about this.
            await expect(page.locator('.setup-where-card').first().locator('.setup-card-lines p, .setup-reasons li')).toHaveCount(4);
        },
    },
    {
        name: 'plan-disk-short',
        answers: { plan: PLAN_SHORT },
        reach: async (page) => {
            await toPlan(page);
            await expect(page.locator('.setup-stage .setup-error')).toBeVisible();
        },
    },
    {
        // Too little disk for the chat model: setup can't start until space is freed.
        name: 'plan-disk-blocked',
        answers: { plan: PLAN_SHORT, hardware: HARDWARE_DISK_SHORT },
        reach: async (page) => {
            await toPlan(page);
            // One disk message, not the plan's own beside it.
            await expect(page.locator('.setup-stage .setup-error')).toHaveCount(1);
            await page.locator('.setup-stage .setup-error .dl-details').scrollIntoViewIfNeeded();
        },
    },
    {
        name: 'plan-no-fit-confirm',
        answers: { plan: PLAN_TOO_BIG },
        reach: async (page) => {
            await toPlan(page);
            await page.locator('.setup-footer .btn-primary').click();
            await expect(page.getByRole('alertdialog')).toBeVisible();
        },
    },
    {
        name: 'plan-long',
        answers: { plan: PLAN_LONG },
        reach: async (page) => {
            await toPlan(page);
            await page.locator('.setup-disclosure summary').click();
            await expect(page.locator('.setup-contents')).toBeVisible();
        },
    },
    {
        // Every check opened, and All details: the long form of Check this PC.
        name: 'check-details',
        reach: async (page) => {
            await page.locator('.setup-checks-toggle').click();
            await page.locator('.found-more').click();
            await expect(page.locator('.setup-checks-done .setup-rows')).toBeVisible();
            await expect(page.locator('.found-table').last()).toBeVisible();
        },
    },
    {
        // Two GPUs: the checks name both, and "Runs models on" names the one setup sized models for.
        name: 'check-two-gpus',
        answers: { plan: PLAN_TWO_GPUS, hardware: HARDWARE_TWO_GPUS },
        reach: async (page) => {
            await page.locator('.setup-checks-toggle').click();
            await expect(page.locator('.setup-checks-done .setup-rows')).toContainText(`${DGPU_NAME} · AMD Radeon 8060S`);
            await expect(page.locator('.found-glance > div').first()).toContainText(IGPU_NAME);
            await expect(page.locator('.found-glance > div').first()).not.toContainText(DGPU_NAME);
        },
    },
    {
        name: 'plan-two-gpus',
        answers: { plan: PLAN_TWO_GPUS, hardware: HARDWARE_TWO_GPUS },
        reach: async (page) => {
            await toPlan(page);
            await expect(page.locator('.setup-where-card.is-active .setup-facts')).toContainText(IGPU_NAME);
            await expect(page.locator('.setup-where-card.is-active .setup-facts')).not.toContainText(DGPU_NAME);
        },
    },
    {
        // A Lemonade the user already runs: the choice up front, what GAIA does there behind a disclosure.
        name: 'check-offer',
        answers: { theirs: true },
        reach: async (page) => {
            await expect(page.locator('.setup-lemonade')).toBeVisible();
            await page.locator('.setup-offer-more').click();
            await expect(page.locator('#setup-offer-detail')).toBeVisible();
        },
    },
    {
        name: 'check-blocked',
        answers: { hardware: HARDWARE_BLOCKED },
        reach: (page) => expect(page.locator('.found-warnings')).toBeVisible(),
    },
    {
        name: 'gpu',
        answers: { gpu: GPU },
        reach: toGpu,
    },
    {
        // The split already runs the default model: keeping it is picked, and the main button keeps it.
        name: 'gpu-keep',
        answers: { gpu: { ...GPU, recommended_setting_gb: null, models: [{ id: QWEN_ID, size_gb: 23.3, need_gb: 26.8, default: true, fits_now: true, fits_at_setting_gb: null }] } },
        reach: async (page) => {
            await toGpu(page);
            await expect(page.locator('.gpu-preset').first()).toHaveClass(/is-active/);
            await expect(page.locator('.gpu-preset.is-active')).toHaveCount(1);
            await expect(page.locator('.setup-footer .btn-primary')).toHaveCount(1);
            await expect(page.locator('.gpu-unlock:not(.is-keep)')).toHaveCount(0);
        },
    },
    {
        // Max picked, with its warning; the split already runs the default model, so keeping it is the advice.
        name: 'gpu-max',
        answers: { gpu: { ...GPU, recommended_setting_gb: null, models: [{ id: QWEN_ID, size_gb: 23.3, need_gb: 26.8, default: true, fits_now: true, fits_at_setting_gb: null }] } },
        reach: async (page) => {
            await toGpu(page);
            await page.locator('.gpu-preset').last().click();
            await expect(page.locator('.gpu-unlock.is-warn')).toBeVisible();
        },
    },
    {
        name: 'models-npu-unusable',
        answers: { plan: PLAN_NPU_UNUSABLE },
        reach: async (page) => {
            await toModels(page);
            await expect(page.locator('.setup-backend [role="radio"]')).toHaveCount(1);
            await expect(page.locator('.setup-backend .setup-hint')).toBeVisible();
        },
    },
    {
        name: 'models',
        reach: async (page) => {
            await toModels(page);
            // A model too big for this PC is not offered; untested ones wait behind a closed disclosure.
            await expect(page.locator('.mc-job .mc-name', { hasText: 'Qwen3.6' })).toHaveCount(0);
            await expect(page.locator('.mc-job details.mc-more')).not.toHaveAttribute('open');
            await expect(page.locator('.mc-chip.is-untested')).toBeHidden();
            await expect(page.locator('.mc-row.is-off')).toBeVisible();
            await expect(page.getByRole('checkbox', { name: /Keep trying if the connection drops|واصل المحاولة/ })).toBeChecked();
        },
    },
    {
        name: 'models-untested-open',
        reach: async (page) => {
            await toModels(page);
            const more = page.locator('.mc-job details.mc-more');
            await more.locator('summary').focus();
            await page.keyboard.press('Enter');
            await expect(more).toHaveAttribute('open');
            await expect(more.locator('.mc-chip.is-untested')).toBeVisible();
        },
    },
    {
        // Several downloaded models read images; only the one GAIA would pick says Recommended.
        name: 'models-vision-choices',
        answers: { plan: PLAN_VISION_CHOICES },
        reach: async (page) => {
            await toModels(page);
            const images = page.locator('.mc-job').nth(1);
            await expect(images.getByRole('radio')).toHaveCount(5);
            await expect(images.locator('.mc-pill')).toHaveCount(1);
            await expect(images.locator('li', { has: page.locator('.mc-pill') }).getByRole('radio')).toBeChecked();
            await images.scrollIntoViewIfNeeded();
        },
    },
    {
        // The user's saved model stays listed, with why it may not run, though it doesn't fit.
        name: 'models-too-big-kept',
        answers: { plan: PLAN_TOO_BIG },
        reach: async (page) => {
            await toModels(page);
            await expect(page.locator('.mc-warn.is-big').first()).toBeVisible();
        },
    },
    ...[false, true].flatMap((noGaiacpp) => [false, true].map((expanded): SetupScene => ({
        name: `models-agent${noGaiacpp ? '-unavailable' : ''}-${expanded ? 'expanded' : 'collapsed'}`,
        answers: noGaiacpp ? { agent: { gaiacpp: 'unavailable' } } : {},
        reach: async (page) => {
            await toModels(page);
            const agent = page.locator('.agent-choice');
            await expect(agent.locator('[role="radio"]')).toHaveCount(2);
            await expect(agent.locator('[role="radio"][aria-checked="true"] bdi.agent-choice-name')).toHaveText('gaiapy');
            await expect(agent.locator('[aria-disabled="true"]')).toHaveCount(noGaiacpp ? 1 : 0);
            await expect(agent.locator('.agent-choice-size')).toHaveCount(noGaiacpp ? 1 : 2);
            const more = agent.locator('.agent-choice-more');
            if (expanded) await more.click();
            await expect(more).toHaveAttribute('aria-expanded', String(expanded));
            await expect(agent.locator('.agent-choice-detail')).toBeVisible({ visible: expanded });
            // Each row is one line at desktop width.
            for (const row of await agent.locator('[role="radio"]').all()) {
                const box = await row.boundingBox();
                if (page.viewportSize()!.width > 600) expect(box!.height).toBeLessThan(48);
            }
            await expectSnugTags(agent);
            await agent.scrollIntoViewIfNeeded();
        },
    }))),
    {
        // The plan's agent line opens Customize with the agent picker in view and focused.
        name: 'models-from-agent-line',
        reach: async (page) => {
            await toPlan(page);
            await page.locator('.setup-agent-line .link-btn').click();
            const title = page.locator('#setup-agent-title');
            await expect(title).toBeFocused();
            await expect(title).toBeInViewport();
        },
    },
    {
        name: 'plan-agent-unavailable',
        answers: { agent: { gaiacpp: 'unavailable' } },
        reach: async (page) => {
            const listed = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/agent-programs');
            await toPlan(page);
            await listed;
            await expect(page.locator('.setup-footer .btn-secondary')).toBeVisible();
            await expect(page.locator('.setup-agent-line')).toHaveCount(0);
        },
    },
    {
        name: 'models-agent-download-picked',
        answers: { agent: { gaiacpp: 'downloadable' } },
        reach: async (page) => {
            await toModels(page);
            const agent = page.locator('.agent-choice');
            await agentRow(agent, 'gaiacpp').click();
            await expect(agentRow(agent, 'gaiacpp')).toHaveAttribute('aria-checked', 'true');
            await expect(agent.locator('.agent-choice-off.is-quiet')).toBeVisible();
            await agent.locator('.agent-choice-more').click();
            await expectSnugTags(agent);
            await agent.scrollIntoViewIfNeeded();
        },
    },
    {
        // A model file already on disk is not a download; a picked agent that isn't here is, in megabytes.
        name: 'models-file-found',
        answers: { plan: PLAN_FILE_FOUND, agent: { gaiacpp: 'downloadable' } },
        reach: async (page) => {
            await toModels(page);
            const total = page.locator('.mc-summary .mc-stat-value').first();
            await expect(total).toHaveText('0.0 GB');
            await agentRow(page.locator('.agent-choice'), 'gaiacpp').click();
            await expect(total).toHaveText(/^[0-9]+ MB$/);
            const found = page.locator('.mc-status').filter({ hasText: /checked during setup|يُفحص أثناء الإعداد/ });
            await expect(found.first()).toBeVisible();
            await found.first().scrollIntoViewIfNeeded();
        },
    },
    {
        // A fresh PC: setup's run installs gaiapy, so both download totals count it.
        name: 'models-gaiapy-missing',
        answers: { plan: PLAN_FILE_FOUND, agent: { gaiacpp: 'installed', gaiapy: 'missing' } },
        reach: async (page) => {
            await toPlan(page);
            await expect(page.locator('.setup-facts dd').first()).toHaveText('153 MB');
            await page.locator('.setup-footer .btn-secondary').click();
            await expect(page.locator('.mc-list').first()).toBeVisible();
            const total = page.locator('.mc-summary .mc-stat-value').first();
            await expect(total).toHaveText('153 MB');
            await total.scrollIntoViewIfNeeded();
        },
    },
    {
        // An older installer's gaiacpp under a newer app: flagged on Customize, with Update, and still pickable.
        name: 'models-agent-outdated',
        answers: { agent: { gaiacpp: 'outdated' } },
        reach: async (page) => {
            await toModels(page);
            const agent = page.locator('.agent-choice');
            await expect(agent.locator('.agent-choice-why')).toBeVisible();
            await expect(agent.locator('.agent-choice-download')).toBeVisible();
            await expect(agentRow(agent, 'gaiacpp')).not.toHaveAttribute('aria-disabled', 'true');
            await agent.scrollIntoViewIfNeeded();
        },
    },
    {
        name: 'models-npu',
        reach: async (page) => {
            await toModels(page);
            await page.locator('.setup-backend [role="radio"]').nth(1).click();
            await expect(page.locator('.mc-job p.setup-hint[role="note"]')).toBeVisible();
        },
    },
    {
        name: 'models-npu-not-ready',
        answers: { plan: PLAN_NPU_NOT_READY },
        reach: async (page) => {
            await toModels(page);
            await expect(page.locator('.setup-npu-problems')).toBeVisible();
            await expect(page.locator('.setup-backend [role="radio"]').nth(1)).toBeDisabled();
        },
    },
    {
        name: 'models-untested-no-vision',
        answers: { plan: PLAN_NO_VISION },
        reach: async (page) => {
            await toModels(page);
            await expect(page.locator('.mc-job details.mc-more')).toHaveAttribute('open');
            await expect(page.locator('p.mc-warn')).toBeVisible();
        },
    },
    {
        name: 'models-all-present',
        answers: { plan: PLAN_PRESENT },
        reach: async (page) => {
            await toPlan(page);
            await page.locator('.setup-footer .btn-secondary').click();
            await expect(page.locator('.setup-present')).toBeVisible();
            // The link sits at the start edge under the sentence, not stretched across the box.
            const [box, link] = await Promise.all([
                page.locator('.setup-present').boundingBox(),
                page.locator('.setup-present .link-btn').boundingBox(),
            ]);
            expect(link!.width).toBeLessThan(box!.width / 2);
        },
    },
    {
        name: 'models-disk-short',
        answers: { plan: PLAN_SHORT },
        reach: async (page) => {
            await toModels(page);
            await expect(page.locator('.mc-disk-warn')).toBeVisible();
        },
    },
    {
        name: 'models-long',
        answers: { plan: PLAN_LONG },
        reach: toModels,
    },
    {
        name: 'key',
        reach: async (page) => {
            await toKey(page);
            await expect(page.locator('.setup-key-get')).toBeVisible();
            // Which model GAIA will use is a visible choice, and the key field has a visible name.
            await expect(page.locator('.cloud-prices-list.is-pickable input[type="radio"]:checked')).toHaveCount(1);
            await expect(page.locator('.setup-key-label')).toBeVisible();
            // This screen shares step 2's number with Your setup, so the counter names it too.
            await expect(page.locator('.setup-topnav bdi')).toHaveCount(2);
        },
    },
    {
        // Memory and document search turned off: the row says what stays off and where to add it.
        name: 'key-memory-off',
        reach: async (page) => {
            await toKey(page);
            const memory = page.locator('.setup-local-search input[type="checkbox"]');
            await expect(memory).toBeChecked();
            await page.locator('.setup-local-search .mc-row-main').click();
            await expect(memory).not.toBeChecked();
            await expect(page.locator('.setup-local-search .mc-note')).toBeVisible();
        },
    },
    {
        name: 'key-env',
        answers: { envKey: true },
        reach: async (page) => {
            await toKey(page);
            await expect(page.locator('#setup-key-form .setup-hint[role="status"]')).toBeVisible();
        },
    },
    {
        name: 'key-gateway-off',
        answers: { gatewayReachable: false },
        reach: async (page) => {
            await toPlan(page);
            // Off AMD's network the gateway isn't offered at all: no card, and no row in the cloud list.
            await expect(page.locator('.setup-where-card')).toHaveCount(2);
            await page.locator('.setup-where-card').last().click();
            await page.locator('.setup-footer .btn-primary').click();
            await expect(page.locator('.setup-form')).toBeVisible();
            await expect(page.locator('.setup-choice')).toHaveCount(3);
            await expect(page.locator('.setup-choice', { hasText: 'AMD' })).toHaveCount(0);
            await expect(page.locator('.setup-choice.is-disabled')).toHaveCount(0);
        },
    },
    {
        // The gateway's own screen: no provider list, a guide link, no price line.
        name: 'key-gateway',
        reach: async (page) => {
            await toGateway(page);
            await expect(page.locator('.setup-choices')).toHaveCount(0);
            await expect(page.locator('#setup-key-form a[href*="llm-gateway"]')).toBeVisible();
            await expect(page.locator('.cloud-prices-list')).toHaveCount(0);
        },
    },
    {
        // The cloud list: Fireworks, Venice and any other API, each a name only.
        name: 'key-cloud-list',
        reach: async (page) => {
            await toKey(page);
            await expect(page.locator('.setup-choice')).toHaveCount(3);
            await expect(page.locator('.setup-choice .setup-choice-note')).toHaveCount(0);
        },
    },
    {
        // Another OpenAI-compatible API: name, address and key, with the key header behind a toggle.
        name: 'key-add-custom',
        reach: async (page) => {
            await toKey(page);
            await page.locator('.setup-choice').last().click();
            await expect(page.locator('#setup-provider-name')).toBeVisible();
            await page.locator('#setup-provider-name').fill('OpenRouter');
            await page.locator('#setup-provider-url').fill('https://openrouter.ai/api/v1');
            await expect(page.locator('.setup-key-label')).toBeVisible();
            await expect(page.locator('.setup-key-get')).toHaveCount(0);
        },
    },
    {
        // Mid-connect: one status line for the stage, and Cancel where Back was.
        name: 'key-connecting',
        answers: { connect: 'hang' },
        reach: async (page) => {
            await toKey(page);
            await testAndConnect(page);
            await expect(page.locator('.setup-connect-stage')).toBeVisible();
            await expect(page.locator('.setup-footer .btn-secondary')).toBeEnabled();
            await expect(page.locator('.setup-footer .btn-primary')).toBeDisabled();
            await expect(page.locator('.setup-choice:not([disabled])')).toHaveCount(0);
        },
    },
    {
        // Connected: one line naming the provider and model, a model list, and Continue.
        name: 'key-connected',
        answers: { connect: 'ok' },
        reach: async (page) => {
            await toKey(page);
            await testAndConnect(page);
            await expect(page.locator('.setup-key-accepted')).toBeVisible();
            await expect(page.locator('#setup-model-pick')).toBeVisible();
            await expect(page.locator('.setup-footer .btn-primary')).toBeEnabled();
            await expect(page.locator('#setup-key-input')).toHaveCount(0);
        },
    },
    {
        // A refused key: the reason, with the form still filled in and Back available.
        name: 'key-failed',
        answers: { connect: 'fail' },
        reach: async (page) => {
            await toKey(page);
            await testAndConnect(page);
            await expect(page.locator('#setup-key-form .setup-error')).toBeVisible();
            await expect(page.locator('#setup-key-input')).toHaveValue('fw_test_0000');
            await expect(page.locator('.setup-footer .btn-secondary')).toBeEnabled();
        },
    },
    {
        // Local only is on: the cloud card stays in place, can't be picked, and says why.
        name: 'plan-local-only',
        answers: { localOnly: true },
        reach: async (page) => {
            await toPlan(page);
            const cloud = page.locator('.setup-where-card').nth(1);
            await expect(cloud).toHaveClass(/is-disabled/);
            await expect(cloud.locator('input[type="radio"]')).toBeDisabled();
            await expect(cloud.locator('.setup-hint')).toHaveText(/\S/);
            await expect(page.locator('.setup-error')).toHaveCount(0);
        },
    },
    {
        name: 'download-gaiacpp-downloading',
        answers: { agentHeld: true, agent: { gaiacpp: 'downloadable', download: AGENT_DOWNLOADING } },
        reach: async (page) => {
            const bar = page.getByRole('progressbar', { name: /gaiacpp/ });
            await expect(bar).toHaveAttribute('aria-valuenow', '40');
            // The run waits on the agent: the rest is listed as not started, with no overall bar yet.
            await expect(page.locator('.setup-contents .setup-content.is-waiting').first()).toBeVisible();
            await expect(page.getByRole('progressbar', { name: /Overall/ })).toHaveCount(0);
            await expect(page.locator('.setup-footer .btn-secondary')).toBeVisible();
        },
    },
    {
        name: 'download-gaiacpp-failed',
        answers: { agentHeld: true, agent: { gaiacpp: 'downloadable', download: AGENT_DOWNLOADING, poll: AGENT_DOWNLOAD_FAILED } },
        reach: async (page) => {
            const failed = page.locator('.agent-download .dl-fail');
            await expect(failed).toBeVisible();
            // Two ways on: Retry in the row, and carrying on with gaiapy in the bottom bar.
            await expect(failed.getByRole('button')).toBeVisible();
            await expect(page.locator('.setup-footer .btn-secondary')).toBeVisible();
            await failed.scrollIntoViewIfNeeded();
        },
    },
    {
        name: 'download-running',
        answers: { status: RUN },
        reach: async (page) => {
            await expect(page.locator('.dl-row').first()).toBeVisible();
            await expect(page.locator('.setup-contents')).toBeVisible();
            // Mid-download the line estimates the time left, which proves download-checking's absence check can fail.
            await expect(page.locator('.dl-overall-line')).toContainText(TIME_ESTIMATE);
            await expect(page.getByRole('button', { pressed: false }).first()).toBeVisible();
            // A running download keeps a way out in the same bar every step's actions sit in.
            await expect(page.locator('.setup-footer .btn-secondary')).toBeVisible();
        },
    },
    {
        name: 'download-parts',
        answers: { status: RUN_PARTS },
        reach: async (page) => {
            await expect(page.locator('.setup-contents')).toBeVisible();
            await expect(page.locator('.setup-activity progress')).toBeVisible();
            await expect(page.locator('.setup-footer .btn-secondary')).toBeVisible();
        },
    },
    {
        // The installer carries the model server: it read "From included with GAIA".
        name: 'download-bundled',
        answers: {
            status: RUN_PARTS,
            plan: { ...PLAN, components: COMPONENTS.map((c) => (c.id === 'server' ? { ...c, source: 'the GAIA installer', bundled: true } : c)) },
        },
        reach: async (page) => {
            const server = page.locator('.setup-content').first();
            await expect(server).toBeVisible();
            await expect(server.locator('.setup-content-from')).not.toContainText(/From|من /);
        },
    },
    {
        name: 'download-failed',
        answers: { status: RUN_ROW_FAILED },
        reach: (page) => expect(page.locator('.dl-row.is-failed')).toBeVisible(),
    },
    {
        // A cloud setup can finish without the pieces on this PC: the failed row keeps its Retry.
        name: 'download-cloud-backend-failed',
        answers: { status: RUN_CLOUD_BACKEND_FAILED },
        reach: async (page) => {
            await expect(page.locator('.setup-content.is-failed .setup-content-failure .btn-primary')).toBeVisible();
            await expect(page.locator('.setup-footer .btn-secondary')).toBeVisible();
        },
    },
    {
        name: 'download-agent-failed',
        answers: { status: RUN_AGENT_COMPONENT_FAILED },
        reach: (page) => expect(page.locator('.setup-content.is-failed .setup-content-failure .btn-primary')).toBeVisible(),
    },
    {
        name: 'download-agent-coming',
        answers: { status: RUN_AGENT_COMING },
        reach: (page) => expect(page.locator('.dl-overall-line')).toContainText(/GAIA/),
    },
    {
        // At 100% there is no time left to estimate, though the models are still being checked.
        name: 'download-checking',
        answers: { status: RUN_CHECKING },
        reach: async (page) => {
            const line = page.locator('.dl-overall-line');
            await expect.poll(() => shownText(line)).toContain('100%');
            await expect(page.getByRole('progressbar', { name: /Overall|الإجمالي/ })).toHaveAttribute('aria-valuenow', '100');
            await expect(line).not.toContainText(TIME_ESTIMATE);
        },
    },
    {
        name: 'download-long',
        answers: { status: RUN_LONG, plan: PLAN_LONG },
        reach: (page) => expect(page.locator('.dl-row').first()).toBeVisible(),
    },
    {
        // An extra still downloading after setup is ready: its Optional row reads Added, not Add.
        name: 'download-extra-in-flight',
        answers: { status: RUN_READY_EXTRA, plan: PLAN_DONE },
        reach: async (page) => {
            await expect(page.locator('.setup-done')).toBeVisible();
            await page.locator('.setup-rail-list > li').nth(2).getByRole('button').click();
            const optional = page.locator('section.setup-card', { has: page.locator('button[aria-pressed]') });
            await expect(optional.getByRole('button', { pressed: true })).toBeDisabled();
            await expect(optional.getByRole('button', { pressed: false })).toBeVisible();
            await optional.scrollIntoViewIfNeeded();
        },
    },
    {
        name: 'download-extras-stopped',
        answers: { status: RUN_EXTRAS_STOPPED },
        reach: async (page) => {
            await expect(page.locator('.dl-row.is-cancelled')).toBeVisible();
            // A way to finish without the extra, beside Resume all.
            await expect(page.locator('.setup-footer .btn-secondary')).toBeVisible();
            await expect(page.locator('.setup-rail-step.is-failed')).toHaveCount(0);
            // The overall line counts the kept models whole, as their rows show.
            await expect(page.locator('.dl-overall-line')).toContainText(/(?:^|\D)[89]\d\D{0,2}%/);
        },
    },
    {
        name: 'test-running',
        answers: { status: RUN_TESTING },
        reach: (page) => expect(page.locator('.setup-result.is-running')).toBeVisible(),
    },
    {
        name: 'test-optional-failed',
        answers: { status: RUN_OPTIONAL_FAILED },
        reach: (page) => expect(page.locator('.setup-result.is-failed')).toBeVisible(),
    },
    {
        name: 'test-failed-memory',
        answers: { status: failedTests('memory', 'Not enough free memory to load the model.') },
        reach: (page) => expect(page.locator('.setup-failure')).toBeVisible(),
    },
    {
        // Choose another model leads to Your setup, where the cloud model is offered beside the local one.
        name: 'test-failed-choose-another',
        answers: { status: failedTests('stuck', 'The model did not answer in time.'), gatewayReachable: false },
        reach: async (page) => {
            await page.getByRole('button', { name: /Choose another model|اختيار نموذج آخر/ }).click();
            await expect(page.locator('.setup-where-card')).toHaveCount(2);
        },
    },
    {
        name: 'test-failed-broken',
        answers: { status: failedTests('broken', 'The model file looks damaged.') },
        // A damaged file: Download it again is the bar's main action.
        reach: (page) => expect(page.locator('.setup-footer .btn-primary.setup-wrap-btn')).toBeVisible(),
    },
    {
        // The real chat ran on the chosen NPU model and got no answer: the row names it.
        name: 'test-failed-agent',
        answers: { status: RUN_AGENT_FAILED },
        reach: (page) => expect(page.locator('.setup-result.is-failed .setup-result-model')).toBeVisible(),
    },
    {
        // The chat failed on gaiacpp, not on the model: the way on is the Python agent.
        name: 'test-failed-agent-gaiacpp',
        answers: { status: RUN_NATIVE_AGENT_FAILED },
        reach: (page) => expect(page.locator('.setup-result-error-said')).toBeVisible(),
    },
    {
        // The chosen gaiacpp is missing: download it again or use the Python agent, right here.
        name: 'test-failed-agent-gaiacpp-missing',
        answers: { status: RUN_NATIVE_AGENT_MISSING, agent: { gaiacpp: 'downloadable' } },
        reach: (page) => expect(page.locator('.agent-recovery-actions button')).toHaveCount(2),
    },
    {
        // The release has no gaiacpp: the row says so, not "check your internet", and offers the Python agent.
        name: 'test-failed-agent-no-release',
        answers: { status: RUN_NATIVE_NO_RELEASE },
        reach: (page) => expect(page.locator('.setup-footer .btn-primary.setup-wrap-btn')).toBeVisible(),
    },
    {
        name: 'test-long',
        answers: { status: RUN_TEST_LONG, plan: PLAN_LONG },
        reach: (page) => expect(page.locator('.setup-result-error')).toBeVisible(),
    },
    {
        name: 'ready',
        answers: { status: RUN_READY, plan: PLAN_DONE },
        reach: async (page) => {
            await expect(page.locator('.setup-done')).toBeVisible();
            // A first run has nothing to pick up: the other tasks show, Check in waits.
            await expect(page.locator('.start-card')).toHaveCount(1);
        },
    },
    {
        // Finished without the pieces on this PC: Ready says what waits for them.
        name: 'ready-cloud-local-missing',
        answers: { status: RUN_CLOUD_BACKEND_FAILED },
        reach: async (page) => {
            const finish = page.locator('.setup-footer .btn-secondary');
            await expect(finish).toBeVisible();
            for (const [method, path, json] of [['POST', 'setup/models/skip', PLAN], ['POST', 'setup/run', RUN_CLOUD_READY], ['GET', 'setup/status', RUN_CLOUD_READY]] as const) {
                await page.route(`**/api/${path}*`, (route) => (route.request().method() === method ? route.fulfill({ json }) : route.fallback()));
            }
            await finish.click();
            await expect(page.locator('.setup-done')).toBeVisible();
            await expect(page.locator('.setup-hint[role="status"]')).toBeVisible();
            await expect(page.locator('.setup-failed-extra')).toHaveCount(0);
        },
    },
    {
        name: 'ready-extra-downloading',
        answers: { status: RUN_READY_EXTRA, plan: PLAN_DONE },
        reach: async (page) => {
            await expect(page.locator('.setup-done')).toBeVisible();
            await expect(page.locator('.setup-hint[role="status"]')).toBeVisible();
        },
    },
];

/** The screens whose rows wrap: each must hold together in a narrow window too. */
export const NARROW_SCENES = ['check-failed', 'plan', 'check-details', 'models', 'models-agent-unavailable-collapsed', 'models-agent-unavailable-expanded', 'models-agent-outdated', 'download-gaiacpp-failed', 'models-npu-not-ready', 'models-long', 'key', 'key-memory-off', 'key-gateway', 'key-add-custom', 'key-connecting', 'key-connected', 'key-failed', 'plan-local-only', 'download-running', 'download-failed', 'download-agent-failed', 'download-cloud-backend-failed', 'ready-cloud-local-missing', 'test-failed-agent-gaiacpp', 'test-failed-agent-gaiacpp-missing', 'test-long', 'ready'];

export const scene = (name: string): SetupScene => {
    const found = SETUP_SCENES.find((s) => s.name === name);
    if (!found) throw new Error(`no setup scene named ${name}`);
    return found;
};
