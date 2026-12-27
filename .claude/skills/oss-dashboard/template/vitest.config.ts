import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

const PROJECT_TESTS = ["test/assets.test.ts", "test/tags.test.ts", "test/config.test.ts"];

// Handlers use only Web-standard globals and D1 is real SQLite (test/d1.ts), so plain
// Node runs the tests. The threads pool avoids a tinypool IPC crash on some Node builds.
//
// "template" tests the dashboard's logic against test/example-config.ts, so it passes
// whatever a project puts in src/config.ts. "project" tests this project's own settings
// and data (its release files and tags) against the real src/config.ts.
export default defineConfig({
  test: {
    environment: "node",
    pool: "threads",
    projects: [
      {
        extends: true,
        test: { name: "template", include: ["test/**/*.test.ts"], exclude: PROJECT_TESTS },
        resolve: {
          alias: [{ find: /^\.\.?\/(src\/)?config$/, replacement: fileURLToPath(new URL("./test/example-config.ts", import.meta.url)) }],
        },
      },
      { extends: true, test: { name: "project", include: PROJECT_TESTS } },
    ],
  },
});
