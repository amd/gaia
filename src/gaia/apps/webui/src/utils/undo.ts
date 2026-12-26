// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** How long a removal waits on its Undo before it is committed (documents, scheduled tasks, messages, memories). */
export const REMOVE_UNDO_MS = 6000;

/** How long a deleted chat waits on its Undo before the delete is committed. */
export const CHAT_DELETE_UNDO_MS = 10000;
