// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ModelsFolderForm } from '../ModelsFolderForm';
import * as api from '../../../services/api';

afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    delete (window as { gaiaAPI?: unknown }).gaiaAPI;
});

const HUB = 'D:\\models\\huggingface\\hub';

function openForm(folder: string | null = null) {
    const onChanged = vi.fn();
    render(<ModelsFolderForm folder={folder} onChanged={onChanged} />);
    if (!folder) fireEvent.click(screen.getByRole('button', { name: /Use models already on this PC/ }));
    return onChanged;
}

describe('ModelsFolderForm', () => {
    it('starts closed until the user asks for it', () => {
        render(<ModelsFolderForm folder={null} onChanged={vi.fn()} />);
        expect(screen.queryByRole('textbox')).toBeNull();
    });

    it('uses a pasted folder and reloads the plan', async () => {
        const choose = vi.spyOn(api, 'chooseSetupModelsFolder').mockResolvedValue({} as never);
        const onChanged = openForm();
        const use = screen.getByRole('button', { name: /Use this folder/ });
        expect(use).toBeDisabled();
        expect(screen.getByText(/already downloaded stay in the old folder/)).toBeInTheDocument();
        fireEvent.change(screen.getByRole('textbox', { name: 'Models folder' }), { target: { value: `  ${HUB}  ` } });
        fireEvent.click(use);
        await waitFor(() => expect(onChanged).toHaveBeenCalled());
        expect(choose).toHaveBeenCalledWith(HUB);
    });

    it('says why a folder was refused and keeps the plan as it was', async () => {
        vi.spyOn(api, 'chooseSetupModelsFolder').mockRejectedValue(
            new api.ApiError("GAIA can't save files in D:\\empty.", 422, "GAIA can't save files in D:\\empty.", null),
        );
        const onChanged = openForm();
        fireEvent.change(screen.getByRole('textbox', { name: 'Models folder' }), { target: { value: 'D:\\empty' } });
        fireEvent.click(screen.getByRole('button', { name: /Use this folder/ }));
        expect(await screen.findByRole('alert')).toHaveTextContent("GAIA can't save files in D:\\empty.");
        expect(onChanged).not.toHaveBeenCalled();
    });

    it('shows the chosen folder open and goes back to the usual one', async () => {
        const choose = vi.spyOn(api, 'chooseSetupModelsFolder').mockResolvedValue({} as never);
        const onChanged = openForm(HUB);
        expect(screen.getByText(/already downloaded stay in the old folder/)).toBeInTheDocument();
        expect(screen.getByText(HUB)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /Go back to the usual folder/ }));
        await waitFor(() => expect(onChanged).toHaveBeenCalled());
        expect(choose).toHaveBeenCalledWith(null);
        expect(screen.getByRole('textbox', { name: 'Models folder' })).toHaveValue(HUB);
    });

    it('goes straight from one chosen folder to another', async () => {
        const choose = vi.spyOn(api, 'chooseSetupModelsFolder').mockResolvedValue({} as never);
        const onChanged = openForm(HUB);
        fireEvent.change(screen.getByRole('textbox', { name: 'Models folder' }), { target: { value: 'E:\\models' } });
        fireEvent.click(screen.getByRole('button', { name: /Use this folder/ }));
        await waitFor(() => expect(onChanged).toHaveBeenCalled());
        expect(choose.mock.calls).toEqual([['E:\\models']]);
    });

    it('says when the chosen folder is gone and what to do', () => {
        const { rerender } = render(<ModelsFolderForm folder={HUB} onChanged={vi.fn()} />);
        expect(screen.queryByRole('alert')).toBeNull();
        rerender(<ModelsFolderForm folder={HUB} missing onChanged={vi.fn()} />);
        expect(screen.getByRole('alert')).toHaveTextContent(/can't find this folder.*plug it back in, then go back to the usual folder and choose this one again/);
        expect(screen.getByRole('button', { name: /Go back to the usual folder/ })).toBeEnabled();
    });

    it('offers the folder picker only in the desktop app', async () => {
        openForm();
        expect(screen.queryByRole('button', { name: /Choose folder/ })).toBeNull();
        cleanup();

        const pickFolder = vi.fn(async () => HUB);
        (window as { gaiaAPI?: unknown }).gaiaAPI = { dialog: { pickFolder } };
        const choose = vi.spyOn(api, 'chooseSetupModelsFolder').mockResolvedValue({} as never);
        const onChanged = openForm();
        fireEvent.click(screen.getByRole('button', { name: /Choose folder/ }));
        await waitFor(() => expect(onChanged).toHaveBeenCalled());
        expect(choose).toHaveBeenCalledWith(HUB);
    });
});
