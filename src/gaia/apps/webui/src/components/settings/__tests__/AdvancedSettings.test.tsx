// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { AdvancedSettings } from '../AdvancedSettings';
import * as api from '../../../services/api';
import { useChatStore } from '../../../stores/chatStore';
import { useModelStore } from '../../../stores/modelStore';
import type { SystemStatus } from '../../../types';

vi.mock('../../../services/api');
const modelActions = vi.hoisted(() => ({
    downloadError: null as string | null,
    downloadModel: vi.fn(),
}));
vi.mock('../../../hooks/useModelActions', () => ({
    useModelActions: () => ({
        isLoadingModel: false, isDownloadingModel: false, downloadError: modelActions.downloadError,
        loadModel: vi.fn(), downloadModel: modelActions.downloadModel,
    }),
}));

const mockedApi = vi.mocked(api);

function status(overrides: Partial<SystemStatus>): SystemStatus {
    return {
        lemonade_running: true, model_loaded: 'amd.o1-mini', embedding_model_loaded: true,
        disk_space_gb: 800, memory_available_gb: 30, initialized: true, version: '0.25.0',
        lemonade_version: '2026.40.0', model_size_gb: null, model_device: 'none',
        model_context_size: null, model_labels: ['cloud', 'chat'], gpu_name: null,
        gpu_vram_gb: null, tokens_per_second: null, time_to_first_token: null,
        processor_name: null, context_size_sufficient: true, model_downloaded: null,
        default_model_name: 'amd.DeepSeek-V4.1-Flash', default_model_size_gb: null,
        lemonade_url: 'http://localhost:13305', expected_model_loaded: false,
        download_progress: null, active_profile: 'gaia',
        ...overrides,
    } as SystemStatus;
}

beforeEach(() => {
    vi.clearAllMocks();
    modelActions.downloadError = null;
    modelActions.downloadModel.mockReset();
    useChatStore.getState().setSystemStatus(null);
    mockedApi.getMCPRuntimeStatus.mockResolvedValue({ servers: [] } as never);
    mockedApi.getLemonadeTarget.mockResolvedValue({
        mode: 'gaia', saved_mode: null, source: 'gaia', base_url: null, saved_base_url: null,
        api_key_stored: false, gaia_installed: true, offer: false, what_gaia_does: '',
    });
    mockedApi.getModelServer.mockResolvedValue({
        reachable: false, error: 'Lemonade is not answering at http://localhost:13305/api/v1.',
        base_url: 'http://localhost:13305/api/v1', owner: 'user',
    });
    mockedApi.getSettings.mockResolvedValue(
        { custom_model: null, dynamic_tools: false, dynamic_tools_locked: false } as never,
    );
});

describe('AdvancedSettings', () => {
    it('lays out its rows while it checks, so the page does not jump', () => {
        mockedApi.getSystemStatus.mockReturnValue(new Promise(() => {}));
        const { container } = render(<AdvancedSettings />);
        expect(screen.getByRole('status')).toHaveTextContent('Checking system');
        expect(container.querySelectorAll('.status-row')).toHaveLength(3);
    });

    it('offers no local model actions for a cloud model', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({ default_model_is_cloud: true }));
        render(<AdvancedSettings />);
        await screen.findByText('DeepSeek-V4.1-Flash');

        expect(screen.queryByText('Wrong model loaded.')).not.toBeInTheDocument();
        expect(screen.queryByText('Download again')).not.toBeInTheDocument();
        expect(screen.queryByText('Device')).not.toBeInTheDocument();
        expect(screen.queryByText('Context Size')).not.toBeInTheDocument();
        expect(screen.queryByText(/Expected:/)).not.toBeInTheDocument();
    });

    it.each([
        ['another local model is loaded', 'Gemma-4-E4B-it-GGUF'],
        ['nothing is loaded', null],
    ])('names the cloud model chats use, not the model server\'s, when %s', async (_name, loaded) => {
        mockedApi.getSystemStatus.mockResolvedValue(status({
            default_model_is_cloud: true, default_model_name: 'fireworks.deepseek-v4p1-flash', model_loaded: loaded,
        }));
        render(<AdvancedSettings />);

        expect(await screen.findByText('deepseek-v4p1-flash')).toBeInTheDocument();
        expect(screen.queryByText('Gemma-4-E4B-it-GGUF')).not.toBeInTheDocument();
        expect(screen.queryByText(/loads with the first message/)).not.toBeInTheDocument();
    });

    it('rounds the GPU memory Lemonade reports', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({ gpu_name: 'Apple M4', gpu_vram_gb: 11.840011596679688 }));
        render(<AdvancedSettings />);

        expect(await screen.findByText('Apple M4 (11.8 GB)')).toBeInTheDocument();
    });

    it.each([
        [128, 'Radeon 8060S (128.0 GB)'],
        [0.5, 'Radeon 8060S (under 1 GB)'],
        [0, 'Radeon 8060S'],
        [null, 'Radeon 8060S'],
    ])('shows %s GB of GPU memory as "%s"', async (vram, shown) => {
        mockedApi.getSystemStatus.mockResolvedValue(status({ gpu_name: 'Radeon 8060S', gpu_vram_gb: vram }));
        render(<AdvancedSettings />);

        expect(await screen.findByText(shown)).toBeInTheDocument();
    });

    it('keeps them for a local model', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({
            default_model_is_cloud: false, model_loaded: 'Qwen3-4B-GGUF', model_device: 'gpu',
            default_model_name: 'Gemma-4-E4B-it-GGUF', model_labels: null,
        }));
        render(<AdvancedSettings />);
        await screen.findByText('Wrong model loaded.');

        expect(screen.getByText('Download again')).toBeInTheDocument();
        expect(screen.getByText('Device')).toBeInTheDocument();
        // Context size lives in Settings › Models › Model provider, sized to what fits (#5213).
        expect(screen.queryByText('Context Size')).not.toBeInTheDocument();
    });

    it('offers no Load for an expected model Lemonade does not have', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({
            default_model_is_cloud: false, model_loaded: 'Qwen3-4B-GGUF', model_device: 'gpu',
            default_model_name: 'no-such-model-xyz-123', model_labels: null, model_downloaded: false,
        }));
        render(<AdvancedSettings />);
        await screen.findByText('Qwen3-4B-GGUF');

        expect(screen.queryByText('Wrong model loaded.')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Load model' })).not.toBeInTheDocument();
    });

    it('marks Custom model ID as a place Settings can jump to', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({}));
        const { container } = render(<AdvancedSettings />);
        await screen.findByText('amd.o1-mini');

        expect(container.querySelector('[data-settings-target="custom-model"]')).not.toBeNull();
    });

    it('shows why Force Re-download could not start', async () => {
        modelActions.downloadError = "Cannot download 'user.x': add it from its Hugging Face link.";
        mockedApi.getSystemStatus.mockResolvedValue(status({
            default_model_is_cloud: false, model_loaded: 'Qwen3-4B-GGUF', model_device: 'gpu',
            default_model_name: 'Gemma-4-E4B-it-GGUF', model_labels: null,
        }));
        render(<AdvancedSettings />);
        await screen.findByText('Download again');

        expect(screen.getByText(/Cannot download 'user.x'/)).toHaveAttribute('role', 'alert');
    });

    it('Force Re-download keeps the model in use, and loads the repaired one when none is', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({
            default_model_is_cloud: false, model_loaded: 'Qwen3-4B-GGUF', model_device: 'gpu',
            default_model_name: 'Gemma-4-E4B-it-GGUF', model_labels: null,
        }));
        const { unmount } = render(<AdvancedSettings />);
        fireEvent.click(await screen.findByText('Download again'));
        expect(modelActions.downloadModel).toHaveBeenCalledWith(true, undefined, false);
        unmount();

        modelActions.downloadModel.mockReset();
        mockedApi.getSystemStatus.mockResolvedValue(status({
            default_model_is_cloud: false, model_loaded: null,
            default_model_name: 'Gemma-4-E4B-it-GGUF', model_labels: null,
        }));
        render(<AdvancedSettings />);
        fireEvent.click(await screen.findByText('Download again'));
        expect(modelActions.downloadModel).toHaveBeenCalledWith(true, undefined, true);
    });

    it('shows why Download could not start, once', async () => {
        modelActions.downloadError = "Cannot download 'user.x': add it from its Hugging Face link.";
        mockedApi.getSystemStatus.mockResolvedValue(status({
            default_model_is_cloud: false, model_loaded: null, model_downloaded: false,
            default_model_name: 'user.x', model_labels: null,
        }));
        render(<AdvancedSettings />);
        const download = await screen.findByText('Download');
        fireEvent.click(download);

        expect(modelActions.downloadModel).toHaveBeenCalledWith(false, undefined, true);
        expect(screen.getAllByText(/Cannot download 'user.x'/)).toHaveLength(1);
    });

    it('shows no download error when there is none', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({
            default_model_is_cloud: false, model_loaded: null, model_downloaded: false,
            default_model_name: 'user.x', model_labels: null,
        }));
        render(<AdvancedSettings />);
        await screen.findByText('Download');

        expect(screen.queryByText(/Cannot download/)).not.toBeInTheDocument();
    });

    it('offers setup, not waiting, when no model server is installed', async () => {
        const notInstalled = status({
            initialized: false,
            lemonade_running: false, model_loaded: null, start_command: 'gaia init',
            start_instruction: 'Lemonade Server is not installed. Run `gaia init` to install it.',
        });
        mockedApi.getSystemStatus.mockResolvedValue(notInstalled);
        // The app's status poll fills the store the model server notice reads.
        useChatStore.getState().setSystemStatus(notInstalled);
        const opened = vi.fn();
        window.addEventListener('gaia:set-up-local', opened);
        render(<AdvancedSettings />);

        expect(await screen.findByText('Not Installed')).toBeInTheDocument();
        expect(screen.getByText('GAIA needs it for every chat, cloud ones too. Setup installs it for you.')).toBeInTheDocument();
        expect(screen.queryByText(/normally starts on its own/)).not.toBeInTheDocument();
        // The first sits on the status card; the closed server section carries another.
        fireEvent.click(screen.getAllByRole('button', { name: 'Set up local models' })[0]);
        expect(opened).toHaveBeenCalledOnce();
        window.removeEventListener('gaia:set-up-local', opened);
    });

    it('a server the user chose that is not answering says so, and never that cloud chats still work', async () => {
        const down = status({
            lemonade_running: false, lemonade_probe: 'down', model_loaded: null, start_command: null,
            start_instruction: "The model server GAIA uses is at 127.0.0.1:4328. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.",
        });
        mockedApi.getSystemStatus.mockResolvedValue(down);
        useChatStore.getState().setSystemStatus(down);
        render(<AdvancedSettings />);

        expect(await screen.findByText('Not answering')).toBeInTheDocument();
        expect(screen.queryByText('Not Installed')).not.toBeInTheDocument();
        expect(screen.queryByText(/Cloud providers still work/)).not.toBeInTheDocument();
        expect(screen.getByText("The model server GAIA uses is at 127.0.0.1:4328. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.")).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Set up local models' })).not.toBeInTheDocument();
    });

    it('a set-up PC whose server was removed still offers setup', async () => {
        const removed = status({
            initialized: true, lemonade_running: false, model_loaded: null, start_command: null,
            start_instruction: 'Lemonade Server is not installed. Run `gaia init` to install it.',
        });
        mockedApi.getSystemStatus.mockResolvedValue(removed);
        useChatStore.getState().setSystemStatus(removed);
        render(<AdvancedSettings />);

        expect(await screen.findByText('Not Installed')).toBeInTheDocument();
        expect(screen.getAllByRole('button', { name: 'Set up local models' }).length).toBeGreaterThan(0);
    });

    it('keeps a stopped server that is installed on its own start hint, with no setup button', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({
            lemonade_running: false, model_loaded: null, start_command: null,
            start_instruction: 'Start Lemonade from the tray icon.',
        }));
        render(<AdvancedSettings />);

        expect(await screen.findByText('Start Lemonade from the tray icon.')).toBeInTheDocument();
        expect(screen.getByText('Not answering')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Set up local models' })).not.toBeInTheDocument();
    });

    it('words a no-command start hint by its key, in Arabic too (#8080)', async () => {
        useChatStore.setState({ locale: 'ar' });
        onTestFinished(() => useChatStore.setState({ locale: 'en' }));
        mockedApi.getSystemStatus.mockResolvedValue(status({
            lemonade_running: false, model_loaded: null, start_command: null,
            start_instruction: "Start Lemonade Server from the Lemonade tray icon, or search for 'Lemonade' in the Start menu.",
            start_hint_key: 'windows_tray', start_hint_params: {},
        }));
        render(<AdvancedSettings />);

        await waitFor(() => expect(document.body.textContent).toContain('شغّل خادم Lemonade من أيقونة Lemonade'));
    });

    it.each([
        ['en', 'Run: /usr/bin/lemond', 'Run: /usr/bin/lemond'],
        ['ar', 'نفّذ:', '/usr/bin/lemond'],
    ])('words a run-command start hint by its key (%s) (#8080)', async (locale, framing, command) => {
        useChatStore.setState({ locale });
        onTestFinished(() => useChatStore.setState({ locale: 'en' }));
        mockedApi.getSystemStatus.mockResolvedValue(status({
            lemonade_running: false, model_loaded: null, start_command: '/usr/bin/lemond',
            start_instruction: 'Run: /usr/bin/lemond',
            start_hint_key: 'run_command', start_hint_params: { command: '/usr/bin/lemond' },
        }));
        render(<AdvancedSettings />);

        await waitFor(() => expect(document.body.textContent).toContain(framing));
        expect(document.body.textContent).toContain(command);
    });

    it.each([
        ['en', 'Start the Lemonade app from Applications, or run: /usr/local/bin/lemond'],
        ['ar', 'شغّل تطبيق Lemonade من مجلد التطبيقات'],
    ])('words a macOS app-or-command start hint by its key (%s) (#8080)', async (locale, framing) => {
        useChatStore.setState({ locale });
        onTestFinished(() => useChatStore.setState({ locale: 'en' }));
        mockedApi.getSystemStatus.mockResolvedValue(status({
            lemonade_running: false, model_loaded: null, start_command: '/usr/local/bin/lemond',
            start_instruction: 'Start the Lemonade app from Applications, or run: /usr/local/bin/lemond',
            start_hint_key: 'macos_app_or_command', start_hint_params: { command: '/usr/local/bin/lemond' },
        }));
        render(<AdvancedSettings />);

        await waitFor(() => expect(document.body.textContent).toContain(framing));
        expect(document.body.textContent).toContain('/usr/local/bin/lemond');
    });

    it("GAIA's own server that is not answering says it starts on its own, with no command", async () => {
        // The backend sends no start hint for the server GAIA runs.
        const down = status({
            lemonade_running: false, lemonade_probe: 'down', model_loaded: null,
            start_command: null, start_instruction: null,
        });
        mockedApi.getSystemStatus.mockResolvedValue(down);
        useChatStore.getState().setSystemStatus(down);
        render(<AdvancedSettings />);

        expect(await screen.findByText('Not answering')).toBeInTheDocument();
        expect(screen.getByText('Chats wait until it is back, cloud ones too. It normally starts on its own.')).toBeInTheDocument();
        expect(screen.getByText('It loads once the model server is back.')).toBeInTheDocument();
        expect(screen.queryByText(/first message/)).not.toBeInTheDocument();
        expect(document.body.textContent).not.toMatch(/gaia lemonade|run:/i);
    });

    it('says a model loads with the first message only while the server answers', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({ model_loaded: null }));
        render(<AdvancedSettings />);

        expect(await screen.findByText('None loaded yet — it loads with the first message.')).toBeInTheDocument();
    });

    it('clearing the custom model ID leaves the field empty and re-reads the model in use', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({ default_model_is_cloud: true }));
        mockedApi.getSettings.mockResolvedValue(
            { custom_model: 'fireworks.glm-5p3-flash', dynamic_tools: false, dynamic_tools_locked: false } as never,
        );
        // The backend goes back to the model picked under Model, which is not a custom ID.
        mockedApi.updateSettings.mockResolvedValue(
            { custom_model: null, dynamic_tools: false, dynamic_tools_locked: false } as never,
        );
        mockedApi.getActiveModel.mockResolvedValue({
            provider: 'fireworks', model: 'fireworks.deepseek-v4p1-flash', label: 'deepseek-v4p1-flash · Fireworks AI',
            remote: true, is_default: false,
        } as never);
        render(<AdvancedSettings />);
        const field = await screen.findByDisplayValue('fireworks.glm-5p3-flash');

        fireEvent.change(field, { target: { value: '' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save custom model' }));

        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ custom_model: '' }));
        await waitFor(() => expect(useModelStore.getState().active?.model).toBe('fireworks.deepseek-v4p1-flash'));
        expect(screen.getByRole('textbox', { name: 'Custom model override' })).toHaveValue('');
    });

    describe('Custom model ID', () => {
        async function save(id: string, modelStatus: { found: boolean; checked: boolean }) {
            mockedApi.getSystemStatus.mockResolvedValue(status({}));
            mockedApi.updateSettings.mockResolvedValue({
                custom_model: id, model_status: { downloaded: false, loaded: false, ...modelStatus },
                dynamic_tools: false, dynamic_tools_locked: false,
            } as never);
            render(<AdvancedSettings />);
            const input = await screen.findByRole('textbox', { name: 'Custom model override' });
            await waitFor(() => expect(input).toBeEnabled());
            fireEvent.change(input, { target: { value: id } });
            fireEvent.click(screen.getByRole('button', { name: 'Save custom model' }));
            await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ custom_model: id }));
        }

        function refusal(): Error {
            // pydantic's 422 text, as parseErrorDetail joins it.
            return Object.assign(Object.create(api.ApiError.prototype), {
                message: 'Value error, A model ID is a single line: remove the line break or control character.',
                httpStatus: 422, fields: ['custom_model'],
            });
        }

        it.each([
            ['en', 'A model ID is a single line of up to 256 characters.'],
            ['ar', 'معرّف النموذج سطر واحد لا يتجاوز 256 حرفًا.'],
        ])('says a refused ID in the UI language, not pydantic English (%s)', async (locale, text) => {
            useChatStore.setState({ locale } as never);
            onTestFinished(() => useChatStore.setState({ locale: 'en' } as never));
            mockedApi.getSystemStatus.mockResolvedValue(status({}));
            mockedApi.updateSettings.mockRejectedValue(refusal());
            render(<AdvancedSettings />);
            const input = await screen.findByRole('textbox');
            await waitFor(() => expect(input).toBeEnabled());
            fireEvent.change(input, { target: { value: 'two\nlines' } });
            fireEvent.keyDown(input, { key: 'Enter' });
            await waitFor(() => expect(
                screen.getAllByRole('alert').some((a) => a.textContent?.includes(text)),
            ).toBe(true));
            expect(screen.queryByText(/Value error/)).not.toBeInTheDocument();
        });

        it('says when the model server does not list the saved ID', async () => {
            await save('fireworks.no-such-model', { found: false, checked: true });
            expect(await screen.findByText(
                "Saved, but the model server doesn't list “fireworks.no-such-model”. Check the ID: messages will fail if the model doesn't exist.",
            )).toBeInTheDocument();
        });

        it('says when the ID could not be checked', async () => {
            await save('Qwen3-4B-GGUF', { found: false, checked: false });
            expect(await screen.findByText(
                "Saved, but GAIA couldn't check this ID because the model server isn't answering.",
            )).toBeInTheDocument();
        });

        it('adds nothing for an ID the model server lists', async () => {
            await save('Qwen3-4B-GGUF', { found: true, checked: true });
            expect(await screen.findByText('Saved')).toBeInTheDocument();
            expect(screen.queryByText(/Saved, but/)).not.toBeInTheDocument();
        });

        it('still carries the note when Settings is opened again on the saved bad ID', async () => {
            mockedApi.getSystemStatus.mockResolvedValue(status({}));
            mockedApi.getSettings.mockResolvedValue({
                custom_model: 'fireworks.no-such-model',
                model_status: { found: false, checked: true, downloaded: false, loaded: false },
                dynamic_tools: false, dynamic_tools_locked: false,
            } as never);
            render(<AdvancedSettings />);

            expect(await screen.findByDisplayValue('fireworks.no-such-model')).toBeInTheDocument();
            expect(await screen.findByText(/the model server doesn't list “fireworks.no-such-model”/)).toBeInTheDocument();
            expect(mockedApi.updateSettings).not.toHaveBeenCalled();
        });

        it('opens with no note on a saved ID the model server lists', async () => {
            mockedApi.getSystemStatus.mockResolvedValue(status({}));
            mockedApi.getSettings.mockResolvedValue({
                custom_model: 'Qwen3-4B-GGUF',
                model_status: { found: true, checked: true, downloaded: true, loaded: false },
                dynamic_tools: false, dynamic_tools_locked: false,
            } as never);
            render(<AdvancedSettings />);

            await screen.findByDisplayValue('Qwen3-4B-GGUF');
            expect(screen.queryByText(/Saved, but/)).not.toBeInTheDocument();
        });

        it('drops the note once the ID is edited', async () => {
            await save('fireworks.no-such-model', { found: false, checked: true });
            await screen.findByText(/Saved, but the model server/);
            fireEvent.change(screen.getByRole('textbox', { name: 'Custom model override' }), { target: { value: 'x' } });
            expect(screen.queryByText(/Saved, but/)).not.toBeInTheDocument();
        });
    });
});

describe('AdvancedSettings capabilities', () => {
    afterEach(() => useChatStore.setState({ locale: 'en' }));

    /** The text a reader sees, without the bidi isolate marks around each half. */
    const seen = (text: string | null) => (text ?? '').replace(/[⁦-⁩]/g, '');

    it('names capabilities in words, not Lemonade ids', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({ model_labels: ['cloud', 'chat', 'vision', 'tool-calling'] }));
        render(<AdvancedSettings />);
        expect(await screen.findByText('cloud, chat, vision, tool calling')).toBeInTheDocument();
    });

    it('names capabilities in Arabic, keeping a label it has no word for', async () => {
        useChatStore.setState({ locale: 'ar' });
        mockedApi.getSystemStatus.mockResolvedValue(status({ model_labels: ['chat', 'tool-calling', 'mtp'] }));
        render(<AdvancedSettings />);
        const row = await screen.findByText((_, el) => el?.classList.contains('status-value') === true && seen(el.textContent).startsWith('محادثة'));
        expect(seen(row.textContent)).toBe('محادثة، استدعاء الأدوات، mtp (chat, tool calling, mtp)');
    });

    it('lists every GPU, with memory beside the one it was read for', async () => {
        mockedApi.getSystemStatus.mockResolvedValue(status({
            gpu_name: 'AMD Radeon RX 7900 XTX', gpu_vram_gb: 24,
            gpu_names: ['AMD Radeon RX 7900 XTX', 'AMD Radeon 780M'],
        }));
        render(<AdvancedSettings />);

        expect(await screen.findByText('AMD Radeon RX 7900 XTX (24.0 GB)')).toBeInTheDocument();
        expect(screen.getByText('AMD Radeon 780M')).toBeInTheDocument();
    });
});
