// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { defineConfig } from 'vite';

// Playwright releases page routes during teardown, sometimes before the last
// background poll. Never give fixture previews the dev server's authenticated
// proxy to the user's running GAIA instance.
export default defineConfig({
    plugins: [{
        name: 'gaia-fixture-preview',
        configurePreviewServer(server) {
            server.middlewares.use('/api', (_req, res) => {
                res.writeHead(501, { 'Content-Type': 'application/json' });
                res.end(JSON.stringify({ detail: 'Missing Playwright API fixture' }));
            });
        },
    }],
});
