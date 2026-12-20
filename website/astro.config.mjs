// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { defineConfig } from 'astro/config';

export default defineConfig({
  site: 'https://amd-gaia.ai',
  // Astro 7's 'jsx' default drops the line breaks between words in our prose.
  compressHTML: true,
  vite: {
    server: {
      allowedHosts: [
        '.ngrok-free.app',
        '.ngrok.io',
        '.ngrok.app',
      ],
    },
  },
});
