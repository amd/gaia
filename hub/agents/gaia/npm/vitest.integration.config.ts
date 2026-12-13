// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
import { defineConfig } from "vitest/config";

/**
 * The real-sidecar suite, kept out of `vitest run` because it needs a Python
 * environment with the flagship agent installed. `npm run test:real-sidecar`
 * selects this config; the default run stays dependency-free.
 */
export default defineConfig({
  test: {
    include: ["test/integration/**/*.integration.ts"],
    environment: "node",
    testTimeout: 180_000,
    hookTimeout: 180_000,
  },
});
