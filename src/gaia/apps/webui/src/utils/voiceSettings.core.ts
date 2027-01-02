// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Voice settings facts both apps share; free of stores and the network so the phone can import them. */

export const SILENCE_MS_MIN = 300;
export const SILENCE_MS_MAX = 1200;

/** Only the recognizers voice ships with; `auto` picks between them by language. */
export const ASR_MODELS = ['auto', 'Moonshine-Tiny-Streaming', 'Whisper-Base'];

export const SILENCE_STEPS = Array.from({ length: (SILENCE_MS_MAX - SILENCE_MS_MIN) / 100 + 1 }, (_, i) => SILENCE_MS_MIN + i * 100);
