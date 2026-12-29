// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The router's caching contract: Railway sends no Cache-Control, so every
// cacheable response must leave the router with one, and successful GETs must be
// served from the edge cache on the second request instead of round-tripping to
// Railway (#3548). Runs under `node --test` with fetch and caches.default faked.

import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, it } from "node:test";

import router from "../src/index.js";

const ORIGIN = "website-production-82ab.up.railway.app";
const ENV = { WEBSITE_ORIGIN: ORIGIN };

class FakeCache {
  constructor() {
    this.store = new Map();
    this.puts = [];
  }
  async match(request) {
    const hit = this.store.get(request.url);
    return hit ? hit.clone() : undefined;
  }
  async put(request, response) {
    assert.equal(request.method, "GET");
    assert.notEqual(response.status, 206, "the Cache API rejects partial content");
    this.puts.push(request.url);
    this.store.set(request.url, response.clone());
  }
}

let calls;
let cache;
let reply;

function ctx() {
  const pending = [];
  return { waitUntil: (p) => pending.push(p), settle: () => Promise.all(pending) };
}

async function get(path, init = {}) {
  const c = ctx();
  const res = await router.fetch(new Request(`https://amd-gaia.ai${path}`, init), ENV, c);
  await c.settle();
  return res;
}

beforeEach(() => {
  calls = [];
  cache = new FakeCache();
  reply = () => new Response("<html>ok</html>", { status: 200, headers: { etag: '"abc"' } });
  globalThis.caches = { default: cache };
  globalThis.fetch = async (request) => {
    calls.push(request);
    return reply(request);
  };
});

afterEach(() => {
  delete globalThis.caches;
  delete globalThis.fetch;
});

describe("Cache-Control on Railway responses", () => {
  it("gives HTML a 60 s public policy", async () => {
    const res = await get("/hub");
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("cache-control"), "public, max-age=60");
    assert.equal(res.headers.get("etag"), '"abc"');
    assert.equal(await res.text(), "<html>ok</html>");
  });

  it("gives content-hashed /_astro/* assets a year, immutable", async () => {
    const res = await get("/_astro/hub.zr_7_tm1.css");
    assert.equal(res.headers.get("cache-control"), "public, max-age=31536000, immutable");
  });

  for (const path of ["/_astro", "/_astrofoo/x.css", "/hub/_astro/x.css"]) {
    it(`does not treat ${path} as an immutable asset`, async () => {
      const res = await get(path);
      assert.equal(res.headers.get("cache-control"), "public, max-age=60");
    });
  }

  it("replaces a Cache-Control the origin might send", async () => {
    reply = () => new Response("x", { headers: { "cache-control": "private, max-age=9999" } });
    const res = await get("/");
    assert.equal(res.headers.get("cache-control"), "public, max-age=60");
  });

  for (const status of [404, 410, 500, 501]) {
    it(`marks a ${status} no-store and never caches it`, async () => {
      reply = () => new Response("nope", { status });
      const first = await get("/_astro/missing.js");
      assert.equal(first.status, status);
      assert.equal(first.headers.get("cache-control"), "no-store");
      await get("/_astro/missing.js");
      assert.equal(calls.length, 2);
      assert.deepEqual(cache.puts, []);
    });
  }

  it("leaves a redirect's headers alone and does not cache it", async () => {
    reply = () =>
      new Response(null, { status: 301, headers: { location: "https://amd-gaia.ai/hub/" } });
    const res = await get("/hub");
    assert.equal(res.status, 301);
    assert.equal(res.headers.get("cache-control"), null);
    assert.deepEqual(cache.puts, []);
  });
});

describe("edge cache", () => {
  it("serves the second GET from cache without touching Railway", async () => {
    await get("/");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, `https://${ORIGIN}/`);
    assert.equal(calls[0].method, "GET");
    // Keyed on the public URL, so a zone purge of amd-gaia.ai reaches it.
    assert.deepEqual(cache.puts, ["https://amd-gaia.ai/"]);

    const second = await get("/");
    assert.equal(calls.length, 1);
    assert.equal(second.status, 200);
    assert.equal(second.headers.get("cache-control"), "public, max-age=60");
    assert.equal(await second.text(), "<html>ok</html>");
  });

  it("keys the cache on the query string", async () => {
    await get("/hub?q=a");
    await get("/hub?q=b");
    assert.equal(calls.length, 2);
  });

  it("does not store a 206 partial response", async () => {
    reply = () => new Response("par", { status: 206 });
    const res = await get("/_astro/big.js", { headers: { range: "bytes=0-2" } });
    assert.equal(res.status, 206);
    assert.deepEqual(cache.puts, []);
  });

  for (const method of ["POST", "HEAD", "PUT"]) {
    it(`passes ${method} straight through without the cache`, async () => {
      cache.match = () => assert.fail("a non-GET must not read the cache");
      const res = await get("/api", { method, body: method === "HEAD" ? undefined : "x" });
      assert.equal(calls.length, 1);
      assert.equal(calls[0].method, method);
      assert.equal(res.headers.get("cache-control"), null);
      assert.deepEqual(cache.puts, []);
    });
  }

  it("does not cache an unreachable origin", async () => {
    globalThis.fetch = async () => {
      throw new Error("connection refused");
    };
    const res = await get("/");
    assert.equal(res.status, 502);
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.deepEqual(cache.puts, []);
  });

  it("does not cache an upstream 503", async () => {
    reply = () => new Response("down", { status: 503 });
    const res = await get("/");
    assert.equal(res.status, 502);
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.deepEqual(cache.puts, []);
  });
});

describe("unchanged paths", () => {
  it("proxies /docs to Mintlify without the cache or a new Cache-Control", async () => {
    cache.match = () => assert.fail("/docs must not read the cache");
    const res = await get("/docs/guides/chat");
    assert.equal(calls[0].url, "https://amd-gaia.ai/docs/guides/chat");
    assert.equal(res.headers.get("cache-control"), null);
  });

  it("serves a no-store config error when WEBSITE_ORIGIN is malformed", async () => {
    const res = await router.fetch(
      new Request("https://amd-gaia.ai/"),
      { WEBSITE_ORIGIN: "https://bad" },
      ctx()
    );
    assert.equal(res.status, 502);
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.equal(calls.length, 0);
  });
});

describe("Markdown for agents that ask for it", () => {
  const CLAUDE_CODE = "text/markdown, text/html, */*";
  const BROWSER =
    "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,*/*;q=0.8";
  const md = (accept, path = "/", init = {}) =>
    get(path, { ...init, headers: { accept, ...(init.headers || {}) } });

  beforeEach(() => {
    reply = (request) =>
      new URL(request.url).pathname.endsWith(".md")
        ? new Response("# GAIA", {
            status: 200,
            headers: { "content-type": "text/markdown; charset=utf-8" },
          })
        : new Response("<html>ok</html>", { status: 200 });
  });

  it("serves /index.md to Claude Code's Accept header", async () => {
    const res = await md(CLAUDE_CODE);
    assert.equal(calls[0].url, `https://${ORIGIN}/index.md`);
    assert.equal(await res.text(), "# GAIA");
    assert.equal(res.headers.get("content-type"), "text/markdown; charset=utf-8");
    assert.equal(res.headers.get("content-location"), "/index.md");
    assert.equal(res.headers.get("vary"), "Accept");
    assert.equal(res.headers.get("cache-control"), "public, max-age=60");
    assert.deepEqual(cache.puts, ["https://amd-gaia.ai/index.md"]);
  });

  for (const path of ["/hub", "/hub/"]) {
    it(`serves /hub.md for ${path}`, async () => {
      const res = await md(CLAUDE_CODE, path);
      assert.equal(calls[0].url, `https://${ORIGIN}/hub.md`);
      assert.equal(res.headers.get("content-location"), "/hub.md");
    });
  }

  const HTML_CASES = {
    "a browser": BROWSER,
    "a wildcard": "*/*",
    "text/*": "text/*",
    "Markdown ranked below HTML": "text/html;q=1, text/markdown;q=0.5",
    "Markdown refused with q=0": "text/markdown;q=0, text/html",
    "a malformed q": "text/markdown;q=abc",
    "Markdown ranked below a wildcard": "text/markdown;q=0.1, */*",
  };
  for (const [who, accept] of Object.entries(HTML_CASES)) {
    it(`serves HTML to ${who}`, async () => {
      const res = await md(accept);
      assert.equal(calls[0].url, `https://${ORIGIN}/`);
      assert.equal(await res.text(), "<html>ok</html>");
      assert.equal(res.headers.get("content-location"), null);
      assert.equal(res.headers.get("vary"), "Accept");
    });
  }

  it("serves HTML when there is no Accept header", async () => {
    const res = await get("/");
    assert.equal(await res.text(), "<html>ok</html>");
    assert.equal(res.headers.get("vary"), "Accept");
  });

  it("serves Markdown when it is ranked equal to or above HTML", async () => {
    assert.equal(await (await md("text/html;q=0.8, text/markdown;q=0.8")).text(), "# GAIA");
    assert.equal(await (await md("TEXT/Markdown ; Q=0.4")).text(), "# GAIA");
    assert.equal(await (await md("text/markdown, */*;q=0.8")).text(), "# GAIA");
  });

  for (const first of ["agent", "browser"]) {
    it(`keeps the two forms apart in the cache (${first} first)`, async () => {
      const order = first === "agent" ? [CLAUDE_CODE, BROWSER] : [BROWSER, CLAUDE_CODE];
      for (const accept of [...order, ...order]) {
        const res = await md(accept);
        const want = accept === CLAUDE_CODE ? "# GAIA" : "<html>ok</html>";
        assert.equal(await res.text(), want);
        assert.equal(res.headers.get("vary"), "Accept");
        assert.equal(
          res.headers.get("content-location"),
          accept === CLAUDE_CODE ? "/index.md" : null
        );
      }
      assert.equal(calls.length, 2);
    });
  }

  it("drops the query string from the Markdown fetch and cache key", async () => {
    await md(CLAUDE_CODE, "/?utm_source=x&a=<b>");
    await md(CLAUDE_CODE, "/?other=1");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, `https://${ORIGIN}/index.md`);
    assert.deepEqual(cache.puts, ["https://amd-gaia.ai/index.md"]);
  });

  it("shares the cache entry with a direct request for the .md file", async () => {
    await get("/index.md");
    const res = await md(CLAUDE_CODE);
    assert.equal(calls.length, 1);
    assert.equal(res.headers.get("content-location"), "/index.md");
  });

  it("answers HEAD with the Markdown headers and never touches the cache", async () => {
    cache.match = () => assert.fail("HEAD must not read the cache");
    const res = await md(CLAUDE_CODE, "/", { method: "HEAD" });
    assert.equal(calls[0].method, "HEAD");
    assert.equal(calls[0].url, `https://${ORIGIN}/index.md`);
    assert.equal(res.headers.get("content-location"), "/index.md");
    assert.equal(res.headers.get("vary"), "Accept");
    assert.deepEqual(cache.puts, []);
  });

  it("does not store or relabel a missing Markdown copy", async () => {
    reply = () => new Response("nope", { status: 404 });
    const res = await md(CLAUDE_CODE);
    assert.equal(res.status, 404);
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.equal(res.headers.get("content-location"), null);
    assert.deepEqual(cache.puts, []);
  });

  it("leaves every other path alone whatever the Accept header says", async () => {
    for (const path of ["/hub/email", "/_astro/x.css", "/llms.txt"]) {
      const res = await md(CLAUDE_CODE, path);
      assert.equal(new URL(calls.at(-1).url).pathname, path);
      assert.equal(res.headers.get("vary"), null);
      assert.equal(res.headers.get("content-location"), null);
    }
  });

  it("does not negotiate a POST", async () => {
    const res = await md(CLAUDE_CODE, "/", { method: "POST", body: "x" });
    assert.equal(calls[0].url, `https://${ORIGIN}/`);
    assert.equal(res.headers.get("vary"), null);
  });

  it("leaves /docs to Mintlify", async () => {
    await md(CLAUDE_CODE, "/docs");
    assert.equal(calls[0].url, "https://amd-gaia.ai/docs");
  });
});

describe("Install one-liner (/install.sh)", () => {
  const REF = "v0.28.2";
  const INSTALL_ENV = { ...ENV, INSTALL_SCRIPT_REF: REF };
  const SCRIPT = "#!/bin/sh\necho gaia\n";

  async function getInstall(init = {}, env = INSTALL_ENV) {
    const c = ctx();
    const res = await router.fetch(
      new Request("https://amd-gaia.ai/install.sh", init),
      env,
      c
    );
    await c.settle();
    return res;
  }

  beforeEach(() => {
    reply = () =>
      new Response(SCRIPT, {
        status: 200,
        headers: { "content-type": "text/plain; charset=utf-8" },
      });
  });

  it("serves the script from the pinned tag, never from main", async () => {
    const res = await getInstall();
    assert.equal(res.status, 200);
    assert.equal(calls.length, 1);
    assert.equal(
      calls[0].url,
      `https://raw.githubusercontent.com/amd/gaia/${REF}/installer/scripts/install.sh`
    );
    assert.ok(!calls[0].url.includes("/main/"));
    assert.equal(await res.text(), SCRIPT);
    assert.equal(res.headers.get("cache-control"), "public, max-age=60");
    assert.deepEqual(cache.puts, []);
  });

  it("does not read the edge cache for the install script", async () => {
    cache.match = () => assert.fail("/install.sh must not read the cache");
    const res = await getInstall();
    assert.equal(res.status, 200);
  });

  it("answers HEAD with the same policy", async () => {
    const res = await getInstall({ method: "HEAD" });
    assert.equal(res.status, 200);
    assert.equal(calls[0].method, "HEAD");
    assert.equal(res.headers.get("cache-control"), "public, max-age=60");
  });

  it("refuses other methods without calling any origin", async () => {
    const res = await getInstall({ method: "POST", body: "x" });
    assert.equal(res.status, 405);
    assert.equal(res.headers.get("allow"), "GET, HEAD");
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.equal(calls.length, 0);
  });

  it("is a no-store 502 naming the var when INSTALL_SCRIPT_REF is missing", async () => {
    const res = await getInstall({}, { WEBSITE_ORIGIN: ORIGIN });
    assert.equal(res.status, 502);
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.match(await res.text(), /INSTALL_SCRIPT_REF is not set/);
    assert.equal(calls.length, 0);
  });

  for (const bad of ["https://evil.example/x", "v1; rm -rf /", "v 1", "../main"]) {
    it(`rejects a malformed ref ${JSON.stringify(bad)}`, async () => {
      const res = await getInstall({}, { ...ENV, INSTALL_SCRIPT_REF: bad });
      assert.equal(res.status, 502);
      assert.equal(res.headers.get("cache-control"), "no-store");
      assert.match(await res.text(), /INSTALL_SCRIPT_REF must be a plain tag/);
      assert.equal(calls.length, 0);
    });
  }

  it("marks an upstream 404 no-store", async () => {
    reply = () => new Response("not found", { status: 404 });
    const res = await getInstall();
    assert.equal(res.status, 404);
    assert.equal(res.headers.get("cache-control"), "no-store");
  });

  it("turns an upstream 503 into a no-store 502 naming GitHub raw", async () => {
    reply = () => new Response("down", { status: 503 });
    const res = await getInstall();
    assert.equal(res.status, 502);
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.match(await res.text(), /GitHub raw \(tagged installer\)/);
  });

  it("does not need WEBSITE_ORIGIN to serve the script", async () => {
    const res = await getInstall({}, { INSTALL_SCRIPT_REF: REF });
    assert.equal(res.status, 200);
    assert.equal(
      calls[0].url,
      `https://raw.githubusercontent.com/amd/gaia/${REF}/installer/scripts/install.sh`
    );
  });

  it("serves the PowerShell one-liner from the same pinned tag", async () => {
    const c = ctx();
    const res = await router.fetch(
      new Request("https://amd-gaia.ai/install.ps1"),
      INSTALL_ENV,
      c
    );
    await c.settle();
    assert.equal(res.status, 200);
    assert.equal(
      calls[0].url,
      `https://raw.githubusercontent.com/amd/gaia/${REF}/installer/scripts/install.ps1`
    );
  });

  it("does not forward visitor headers to GitHub", async () => {
    const c = ctx();
    const res = await router.fetch(
      new Request("https://amd-gaia.ai/install.sh", {
        headers: { cookie: "session=secret", authorization: "Bearer secret" },
      }),
      INSTALL_ENV,
      c
    );
    await c.settle();
    assert.equal(res.status, 200);
    assert.equal(calls[0].headers.get("cookie"), null);
    assert.equal(calls[0].headers.get("authorization"), null);
  });
});
