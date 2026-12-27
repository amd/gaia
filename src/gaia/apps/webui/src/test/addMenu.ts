// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, screen, within } from '@testing-library/react';

const PLUS = 'Add files, a folder or a skill';

/** Open the message box's plus menu. */
export async function openAddMenu(): Promise<HTMLElement> {
    const plus = await screen.findByRole('button', { name: PLUS });
    if (plus.getAttribute('aria-expanded') !== 'true') fireEvent.click(plus);
    return screen.getByRole('dialog', { name: PLUS });
}

/** A row of the plus menu, opened if it isn't. */
export async function addMenuRow(name: string | RegExp): Promise<HTMLElement> {
    return within(await openAddMenu()).findByRole('button', { name });
}

/** Pick a row of the plus menu, as a user does: open it, then click. */
export async function pickFromAddMenu(name: string | RegExp): Promise<void> {
    fireEvent.click(await addMenuRow(name));
}
