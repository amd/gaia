// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The browser pane's bridge: who may call it, what it parses, the discovery
 * file, and PaneHost's agent ops behind it (scope, blocked navigation, the
 * busy strip). Request bodies come from tests/fixtures/browser_pane/bridge,
 * the same files the Python tests check PaneDriver against.
 */

const fs = require("fs");
const http = require("http");
const os = require("os");
const path = require("path");
const { EventEmitter } = require("events");
const { BrowserWindow } = require("electron");

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const PANE = path.join(WEBUI, "services", "browser-pane");
const FIXTURES = path.resolve(__dirname, "..", "fixtures", "browser_pane", "bridge");
const { BRIDGE_PROTOCOL, LIMITS, PARSERS, createHandlers, devServerOrigins, discoveryPath, parseRequest, startBridge } = require(path.join(PANE, "bridge-server.cjs"));
const { BridgeError, PaneHost, inScope } = require(path.join(PANE, "pane-host.cjs"));
const { isLocalPageHost } = require(path.join(PANE, "navigation-policy.cjs"));
const { Ring, TabCdp } = require(path.join(PANE, "cdp-session.cjs"));

const fixture = (name) => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), "utf8"));
const CONTRACT = fs.readFileSync(path.join(PANE, "contract.d.ts"), "utf8");
const quiet = { log: () => {}, error: () => {} };

function post(port, op, body, headers = {}) {
  return new Promise((resolve, reject) => {
    const data = typeof body === "string" ? body : JSON.stringify(body);
    const req = http.request(
      { host: "127.0.0.1", port, path: `/v1/${op}`, method: "POST", headers: { "content-type": "application/json", ...headers } },
      (res) => {
        let text = "";
        res.on("data", (c) => { text += c; });
        res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, body: text ? JSON.parse(text) : null }));
      }
    );
    req.on("error", reject);
    req.end(data);
  });
}

const tempDirs = [];
afterAll(() => {
  for (const dir of tempDirs) fs.rmSync(dir, { recursive: true, force: true });
});

async function running(handlers = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-bridge-"));
  tempDirs.push(dir);
  const file = path.join(dir, "run", "browser-pane.json");
  const bridge = await startBridge({
    discoveryFile: file,
    handlers: { hello: async () => ({ protocol: BRIDGE_PROTOCOL, appVersion: "test", ops: Object.keys(PARSERS) }), ...handlers },
    logger: quiet,
  });
  const auth = { authorization: `Bearer ${bridge.discovery.token}` };
  return { bridge, file, dir, auth };
}

describe("discovery file", () => {
  test("is written at mode 0600 in a 0700 folder, with port, token, pid and protocol", async () => {
    const { bridge, file } = await running();
    const disc = JSON.parse(fs.readFileSync(file, "utf8"));
    expect(disc).toEqual({ port: bridge.port, token: bridge.discovery.token, pid: process.pid, protocol: 1 });
    expect(disc.token).toMatch(/^[0-9a-f]{64}$/);
    if (process.platform !== "win32") {
      expect(fs.statSync(file).mode & 0o777).toBe(0o600);
      expect(fs.statSync(path.dirname(file)).mode & 0o777).toBe(0o700);
    }
    await bridge.close();
  });

  test("is removed on quit", async () => {
    const { bridge, file } = await running();
    await bridge.close();
    expect(fs.existsSync(file)).toBe(false);
  });

  test("is left alone on quit when a newer app run has rewritten it", async () => {
    const { bridge, file } = await running();
    fs.writeFileSync(file, JSON.stringify({ port: 1, token: "someone-else", pid: 1, protocol: 1 }));
    await bridge.close();
    expect(JSON.parse(fs.readFileSync(file, "utf8")).token).toBe("someone-else");
  });

  test("a new run gets a new token", async () => {
    const first = await running();
    const second = await running();
    expect(first.bridge.discovery.token).not.toBe(second.bridge.discovery.token);
    await first.bridge.close();
    await second.bridge.close();
  });

  test("dev QA mode keeps it in the throwaway user data dir, never in ~/.gaia", () => {
    const gaiaDir = path.join(os.homedir(), ".gaia");
    expect(discoveryPath({ devQa: true, userDataDir: "/tmp/qa-ud", gaiaDir })).toBe(path.join("/tmp/qa-ud", "run", "browser-pane.json"));
    expect(discoveryPath({ devQa: false, userDataDir: "/tmp/qa-ud", gaiaDir })).toBe(path.join(gaiaDir, "run", "browser-pane.json"));
  });

  test("custom user-data-dir keeps it in that user data dir, never in ~/.gaia", () => {
    const gaiaDir = path.join(os.homedir(), ".gaia");
    expect(discoveryPath({ devQa: false, customUserData: true, userDataDir: "/tmp/isolated-ud", gaiaDir })).toBe(
      path.join("/tmp/isolated-ud", "run", "browser-pane.json")
    );
    expect(discoveryPath({ devQa: false, customUserData: false, userDataDir: "/tmp/default-ud", gaiaDir })).toBe(
      path.join(gaiaDir, "run", "browser-pane.json")
    );
    expect(discoveryPath({ devQa: false, userDataDir: "/tmp/default-ud", gaiaDir })).toBe(
      path.join(gaiaDir, "run", "browser-pane.json")
    );
  });

  test("does not overwrite a discovery file owned by another live process answering /v1/hello and leaves it intact on close", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-bridge-"));
    tempDirs.push(dir);
    const file = path.join(dir, "run", "browser-pane.json");
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    const owner = { port: 49999, token: "live-owner-token", pid: process.pid + 1000, protocol: 1 };
    fs.writeFileSync(file, JSON.stringify(owner), { mode: 0o600 });

    const error = jest.fn();
    const isPidAlive = jest.fn((pid) => pid === owner.pid);
    const probeBridge = jest.fn(async () => true);
    const bridge = await startBridge({
      discoveryFile: file,
      handlers: { hello: async () => ({ protocol: BRIDGE_PROTOCOL, appVersion: "test", ops: Object.keys(PARSERS) }) },
      logger: { log: () => {}, error },
      isPidAlive,
      probeBridge,
    });
    try {
      expect(isPidAlive).toHaveBeenCalledWith(owner.pid);
      expect(probeBridge).toHaveBeenCalledWith({ port: owner.port, token: owner.token, pid: owner.pid });
      expect(error).toHaveBeenCalledWith(expect.stringMatching(/Refusing to overwrite/));
      expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual(owner);
    } finally {
      await bridge.close();
    }
    expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual(owner);
  });

  test("probes a real running bridge before refusing to overwrite its discovery file", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-bridge-"));
    tempDirs.push(dir);
    const file = path.join(dir, "run", "browser-pane.json");
    const hello = async () => ({ protocol: BRIDGE_PROTOCOL, appVersion: "test", ops: Object.keys(PARSERS) });
    const ownerBridge = await startBridge({
      discoveryFile: file,
      handlers: { hello },
      logger: quiet,
    });
    const otherPid = process.pid + 1000;
    const owner = { ...ownerBridge.discovery, pid: otherPid };
    fs.writeFileSync(file, JSON.stringify(owner), { mode: 0o600 });

    const error = jest.fn();
    const isPidAlive = jest.fn((pid) => pid === otherPid);
    let second;
    try {
      second = await startBridge({
        discoveryFile: file,
        handlers: { hello },
        logger: { log: () => {}, error },
        isPidAlive,
      });
      expect(isPidAlive).toHaveBeenCalledWith(otherPid);
      expect(error).toHaveBeenCalledWith(expect.stringMatching(/Refusing to overwrite/));
      expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual(owner);
    } finally {
      if (second) await second.close();
      await ownerBridge.close();
    }
    expect(fs.existsSync(file)).toBe(false);
  });

  test("overwrites a discovery file when the owner PID is alive but the bridge probe fails (recycled PID)", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-bridge-"));
    tempDirs.push(dir);
    const file = path.join(dir, "run", "browser-pane.json");
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    const stale = { port: 49997, token: "recycled-pid-token", pid: process.pid + 1500, protocol: 1 };
    fs.writeFileSync(file, JSON.stringify(stale), { mode: 0o600 });

    const isPidAlive = jest.fn(() => true);
    const probeBridge = jest.fn(async () => false);
    const bridge = await startBridge({
      discoveryFile: file,
      handlers: { hello: async () => ({ protocol: BRIDGE_PROTOCOL, appVersion: "test", ops: Object.keys(PARSERS) }) },
      logger: quiet,
      isPidAlive,
      probeBridge,
    });
    try {
      expect(isPidAlive).toHaveBeenCalledWith(stale.pid);
      expect(probeBridge).toHaveBeenCalledWith({ port: stale.port, token: stale.token, pid: stale.pid });
      expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual({
        port: bridge.port,
        token: bridge.discovery.token,
        pid: process.pid,
        protocol: 1,
      });
    } finally {
      await bridge.close();
    }
    expect(fs.existsSync(file)).toBe(false);
  });

  test("overwrites a discovery file when the owner PID is alive but its loopback port is closed", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-bridge-"));
    tempDirs.push(dir);
    const file = path.join(dir, "run", "browser-pane.json");
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });

    const closedServer = http.createServer();
    await new Promise((resolve) => closedServer.listen(0, "127.0.0.1", resolve));
    const closedPort = closedServer.address().port;
    await new Promise((resolve) => closedServer.close(resolve));

    const stale = { port: closedPort, token: "closed-port-token", pid: process.pid + 1600, protocol: 1 };
    fs.writeFileSync(file, JSON.stringify(stale), { mode: 0o600 });

    const isPidAlive = jest.fn(() => true);
    const bridge = await startBridge({
      discoveryFile: file,
      handlers: { hello: async () => ({ protocol: BRIDGE_PROTOCOL, appVersion: "test", ops: Object.keys(PARSERS) }) },
      logger: quiet,
      isPidAlive,
    });
    try {
      expect(isPidAlive).toHaveBeenCalledWith(stale.pid);
      expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual({
        port: bridge.port,
        token: bridge.discovery.token,
        pid: process.pid,
        protocol: 1,
      });
    } finally {
      await bridge.close();
    }
    expect(fs.existsSync(file)).toBe(false);
  });

  test("overwrites a stale discovery file whose owner process is dead without probing and removes its own file on close", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gaia-bridge-"));
    tempDirs.push(dir);
    const file = path.join(dir, "run", "browser-pane.json");
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    const stale = { port: 49998, token: "stale-owner-token", pid: process.pid + 2000, protocol: 1 };
    fs.writeFileSync(file, JSON.stringify(stale), { mode: 0o600 });

    const isPidAlive = jest.fn(() => false);
    const probeBridge = jest.fn(async () => true);
    const bridge = await startBridge({
      discoveryFile: file,
      handlers: { hello: async () => ({ protocol: BRIDGE_PROTOCOL, appVersion: "test", ops: Object.keys(PARSERS) }) },
      logger: quiet,
      isPidAlive,
      probeBridge,
    });
    try {
      expect(isPidAlive).toHaveBeenCalledWith(stale.pid);
      expect(probeBridge).not.toHaveBeenCalled();
      expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual({
        port: bridge.port,
        token: bridge.discovery.token,
        pid: process.pid,
        protocol: 1,
      });
    } finally {
      await bridge.close();
    }
    expect(fs.existsSync(file)).toBe(false);
  });

  test("close does not throw when the discovery file contains JSON null", async () => {
    const { bridge, file } = await running();
    try {
      fs.writeFileSync(file, "null", { mode: 0o600 });
      await expect(bridge.close()).resolves.toBeUndefined();
      expect(fs.readFileSync(file, "utf8")).toBe("null");
    } finally {
      await bridge.close();
    }
  });

  test("main hands the path to the backend it starts", () => {
    const main = fs.readFileSync(path.join(WEBUI, "main.cjs"), "utf8");
    expect(main).toMatch(/customUserData:\s*app\.commandLine\.hasSwitch\("user-data-dir"\)/);
    expect(main).toMatch(/\[PANE_DISCOVERY_ENV\]: paneDiscoveryFile\(\)/);
    expect(main).toMatch(/paneBridge\.close\(\)/);
    expect(main).toMatch(/const appPorts = \(\) => \[backendPort, \.\.\.\(paneBridge \? \[paneBridge\.port\] : \[\]\), \.\.\.servicePorts\(\)\]/);
    expect(main).toMatch(/blockedPorts: appPorts,/);
  });
});

describe("who may call", () => {
  let ctx;
  beforeAll(async () => { ctx = await running(); });
  afterAll(async () => { await ctx.bridge.close(); });

  test("the token holder gets an answer, with no CORS headers", async () => {
    const res = await post(ctx.bridge.port, "hello", {}, ctx.auth);
    expect(res.status).toBe(200);
    expect(res.body.protocol).toBe(1);
    expect(Object.keys(res.headers).filter((h) => h.startsWith("access-control"))).toEqual([]);
  });

  test("a web page is refused even with the token", async () => {
    const res = await post(ctx.bridge.port, "hello", {}, { ...ctx.auth, origin: "http://127.0.0.1:5173" });
    expect(res.status).toBe(403);
    expect(res.body.error.code).toBe("forbidden");
    expect(Object.keys(res.headers).filter((h) => h.startsWith("access-control"))).toEqual([]);
  });

  test("a rebound DNS name is refused by its Host", async () => {
    const res = await post(ctx.bridge.port, "hello", {}, { ...ctx.auth, host: `evil.example:${ctx.bridge.port}` });
    expect(res.status).toBe(403);
  });

  test.each([
    ["no token", {}],
    ["a wrong token", { authorization: `Bearer ${"0".repeat(64)}` }],
    ["a token of another length", { authorization: "Bearer abc" }],
  ])("%s is refused", async (_name, headers) => {
    const res = await post(ctx.bridge.port, "hello", {}, headers);
    expect(res.status).toBe(401);
    expect(res.body.error.code).toBe("unauthorized");
  });

  test("an unknown op, a GET, or a body that is not JSON is refused before any handler", async () => {
    expect((await post(ctx.bridge.port, "click", {}, ctx.auth)).body.error.code).toBe("unknown_op");
    expect((await post(ctx.bridge.port, "hello", "{nope", ctx.auth)).body.error.code).toBe("bad_request");
    const get = await new Promise((resolve) => {
      http.get({ host: "127.0.0.1", port: ctx.bridge.port, path: "/v1/hello", headers: ctx.auth }, (res) => resolve(res.statusCode));
    });
    expect(get).toBe(404);
  });
});

test.each([
  [{ beforeInput: true }, 409],
  [{ beforeInput: false }, 504],
  [{}, 504],
])("only a timeout known to precede input is a refusal (%j)", async (data, status) => {
  const { bridge, auth } = await running({
    act: async () => { throw new BridgeError("timeout", "The page took too long.", data); },
  });
  try {
    const res = await post(bridge.port, "act", fixture("requests.json").act_click, auth);
    expect(res.status).toBe(status);
    expect(res.body.error).toMatchObject({ code: "timeout", data });
  } finally {
    await bridge.close();
  }
});

describe("byte caps", () => {
  const { MAX_BODY_BYTES, MAX_SCRIPT_CHARS, MAX_TYPED_CHARS, MAX_EXPRESSION_CHARS, MAX_ARGV } = LIMITS;
  const requests = fixture("requests.json");
  /** A JSON body of exactly `bytes` bytes, padded with `fill` (one or more bytes per character). */
  const bodyOf = (bytes, fill = "a") => {
    const shell = Buffer.byteLength('{"pad":""}');
    const each = Buffer.byteLength(fill);
    const body = `{"pad":"${fill.repeat(Math.floor((bytes - shell) / each))}${"a".repeat((bytes - shell) % each)}"}`;
    expect(Buffer.byteLength(body)).toBe(bytes);
    return body;
  };

  let ctx;
  let hello;
  beforeAll(async () => {
    hello = jest.fn(async () => ({ protocol: BRIDGE_PROTOCOL }));
    ctx = await running({ hello });
  });
  afterAll(async () => { await ctx.bridge.close(); });
  beforeEach(() => hello.mockClear());

  test("a body of exactly the cap is read", async () => {
    const res = await post(ctx.bridge.port, "hello", bodyOf(MAX_BODY_BYTES), ctx.auth);
    expect(res.status).toBe(200);
    expect(hello).toHaveBeenCalledTimes(1);
  });

  test("one byte over the cap is refused with an answer, not a reset, and no handler runs", async () => {
    const res = await post(ctx.bridge.port, "hello", bodyOf(MAX_BODY_BYTES + 1), ctx.auth);
    expect(res.status).toBe(400);
    expect(res.body.error).toMatchObject({ code: "bad_request", message: expect.stringMatching(/over 1048576 bytes/) });
    expect(hello).not.toHaveBeenCalled();
  });

  test("the cap counts bytes, not characters", async () => {
    const body = bodyOf(MAX_BODY_BYTES + 2, "é");
    expect(body.length).toBeLessThan(MAX_BODY_BYTES);
    const res = await post(ctx.bridge.port, "hello", body, ctx.auth);
    expect(res.status).toBe(400);
    expect(hello).not.toHaveBeenCalled();
  });

  test("the bridge still answers after refusing an oversized body", async () => {
    await post(ctx.bridge.port, "hello", bodyOf(MAX_BODY_BYTES * 2), ctx.auth);
    const res = await post(ctx.bridge.port, "hello", {}, ctx.auth);
    expect(res.status).toBe(200);
  });

  const fill = (text) => ({ ...requests.act_fill, action: { ...requests.act_fill.action, text } });
  test.each([
    ["evaluate script", "evaluate", (n) => ({ ...requests.evaluate, script: "x".repeat(n) }), MAX_SCRIPT_CHARS],
    ["typed text", "act", (n) => fill("x".repeat(n)), MAX_TYPED_CHARS],
    ["page box answer", "dialog", (n) => ({ ...requests.dialog_answer, text: "x".repeat(n) }), MAX_TYPED_CHARS],
    ["script expression", "script", (n) => ({ ...requests.script, expression: "x".repeat(n) }), MAX_EXPRESSION_CHARS],
    ["dev server argv", "devServers", (n) => ({ ...requests.devServers_ensure, spec: { ...requests.devServers_ensure.spec, argv: Array(n).fill("x") } }), MAX_ARGV],
    ["dev server argument", "devServers", (n) => ({ ...requests.devServers_ensure, spec: { ...requests.devServers_ensure.spec, argv: ["x".repeat(n)] } }), 4096],
    ["log pattern", "devServers", (n) => ({ ...requests.devServers_logs, pattern: "x".repeat(n) }), 200],
    ["search path", "devServers", (n) => ({ ...requests.devServers_ensure, searchPath: "x".repeat(n) }), 32768],
  ])("%s: the cap is allowed and one more is refused", (_name, op, make, cap) => {
    expect(() => parseRequest(op, make(cap))).not.toThrow();
    expect(() => parseRequest(op, make(cap + 1))).toThrow(BridgeError);
  });
});

describe("parsing", () => {
  const requests = fixture("requests.json");

  test.each(Object.keys(requests).filter((k) => !k.startsWith("_")))("the shared %s body parses", (key) => {
    const op = key.split("_")[0];
    expect(() => parseRequest(op, requests[key])).not.toThrow();
  });

  test.each([
    ["evaluate", { ...requests.evaluate, frames: "some" }, /"frames" must be one of main, all/],
    ["evaluate", { ...requests.evaluate, allowedOrigins: ["https://example.com/path"] }, /not an http\(s\) origin/],
    ["evaluate", { ...requests.evaluate, allowedOrigins: ["*"] }, /not an http\(s\) origin/],
    ["evaluate", { tabId: null, script: "x", frames: "main", allowedOrigins: [] }, /"args" is required/],
    ["logs", { ...requests.logs, limit: 0 }, /"limit"/],
    ["screenshot", { ...requests.screenshot, maxWidth: 99999 }, /"maxWidth"/],
    ["tabs", { sessionId: "c", op: "close", tabId: "tab-1" }, /"op" must be one of list, open, select, show/],
    ["navigate", { sessionId: "c", tabId: 3, to: "back", allowedOrigins: [] }, /"tabId"/],
    ["origin", { tabId: null }, /"sessionId"/],
  ])("a bad %s body names what is wrong", (op, body, message) => {
    expect(() => parseRequest(op, body)).toThrow(message);
  });

  test("every op has a parser, a handler, and a place in the contract", () => {
    const handlers = createHandlers({ getHost: () => null, devServers: { list: () => [] }, appVersion: "x" });
    const contractOps = [...CONTRACT.split("export interface BridgeOps {")[1].split(/\r?\n\}\r?\n/)[0].matchAll(/^  (\w+): \{/gm)].map((m) => m[1]);
    expect(Object.keys(handlers).sort()).toEqual(Object.keys(PARSERS).sort());
    expect(contractOps.sort()).toEqual(Object.keys(PARSERS).sort());
    expect(fixture("hello.json").ops.sort()).toEqual(Object.keys(PARSERS).sort());
  });

  test("every error code the code can send is in the contract and the shared list", () => {
    const sent = new Set();
    for (const file of ["bridge-server.cjs", "pane-host.cjs", "input.cjs", "dev-servers.cjs"]) {
      const src = fs.readFileSync(path.join(PANE, file), "utf8");
      for (const m of src.matchAll(/new BridgeError\("([a-z_]+)"/g)) sent.add(m[1]);
      for (const m of src.matchAll(/^const bad = .*BridgeError\("([a-z_]+)"/gm)) sent.add(m[1]);
    }
    const contract = [...CONTRACT.split("export type BridgeErrorCode =")[1].split(";")[0].matchAll(/"([a-z_]+)"/g)].map((m) => m[1]);
    expect(contract.sort()).toEqual(fixture("error_codes.json").codes);
    for (const code of sent) expect(contract).toContain(code);
  });

  test("pages on this computer match the list Python uses", () => {
    for (const [origin, expected] of fixture("loopback.json").cases) {
      expect([origin, isLocalPageHost(new URL(origin).hostname)]).toEqual([origin, expected]);
    }
  });

  test("a dev server's origins match the ones Python trusts", () => {
    const { port, origins } = fixture("dev_server_origins.json");
    expect(devServerOrigins(port)).toEqual(origins);
  });

  test.each(["list", "select"])("tabs %s identifies only the chat's running dev servers", async (op) => {
    const { host } = makeHost();
    const list = jest.fn(() => [
      { port: 5234, status: "ready" },
      { port: 5235, status: "starting" },
      { port: 5236, status: "stopped" },
    ]);
    const handlers = createHandlers({ getHost: () => host, devServers: { list }, appVersion: "x" });
    const tabId = host.activeTabId;
    const reply = await handlers.tabs({ sessionId: "chat-1", op, tabId });
    expect(list).toHaveBeenCalledWith("chat-1");
    expect(reply.activeTabId).toBe(tabId);
    expect(reply.devServerOrigins).toEqual([...devServerOrigins(5234), ...devServerOrigins(5235)]);
    list.mockReturnValue([]);
    expect((await handlers.tabs({ sessionId: "chat-1", op, tabId })).devServerOrigins ?? []).toEqual([]);
  });

  test("checkUrl says why an address can't open, without opening or looking it up", async () => {
    const { host, deps } = makeHost();
    deps.lookup = jest.fn();
    const handlers = createHandlers({ getHost: () => host, devServers: { list: () => [] }, appVersion: "x" });
    const refusal = async (url) => (await handlers.checkUrl({ url })).refusal;
    expect(await refusal("http://127.0.0.1:4321/")).toMatch(/port 4321\. Use another port/);
    expect(await refusal("http://2130706433:4321/")).toMatch(/port 4321/);
    expect(await refusal("https://not a url")).toMatch(/not a web address/);
    expect(await refusal("http://127.0.0.1:5500/")).toBe("");
    expect(await refusal("http://name.example:4321/")).toBe("");
    expect(deps.lookup).not.toHaveBeenCalled();
    expect(deps.onShowRequest).not.toHaveBeenCalled();
  });

  test("attach says not_in_desktop while no window is open", async () => {
    const handlers = createHandlers({ getHost: () => null, devServers: { list: () => [] }, appVersion: "x" });
    await expect(handlers.attach({ sessionId: "chat-1" })).resolves.toEqual({ status: "not_in_desktop" });
    await expect(handlers.evaluate({ sessionId: "chat-1", tabId: null })).rejects.toMatchObject({ code: "no_page" });
  });

  test("act scroll parses integer deltaY in [-5000, 5000] with null target, and refuses bad values", () => {
    const base = { sessionId: "chat-1", tabId: null, target: null, allowedOrigins: [] };
    expect(parseRequest("act", { ...base, action: { kind: "scroll", deltaY: 500 } }).req).toMatchObject({
      action: { kind: "scroll", deltaY: 500 },
      target: null,
    });
    expect(parseRequest("act", { ...base, action: { kind: "scroll", deltaY: -5000 } }).req.action.deltaY).toBe(-5000);
    expect(parseRequest("act", { ...base, action: { kind: "scroll", deltaY: 5000 } }).req.action.deltaY).toBe(5000);
    expect(() => parseRequest("act", { ...base, action: { kind: "scroll", deltaY: 5001 } })).toThrow(/"deltaY"/);
    expect(() => parseRequest("act", { ...base, action: { kind: "scroll", deltaY: -5001 } })).toThrow(/"deltaY"/);
    expect(() => parseRequest("act", { ...base, action: { kind: "scroll", deltaY: 12.5 } })).toThrow(/"deltaY"/);
    expect(() => parseRequest("act", { ...base, action: { kind: "scroll", deltaY: "300" } })).toThrow(/"deltaY"/);
    expect(() => parseRequest("act", { ...base, action: { kind: "scroll" } })).toThrow(/"deltaY"/);
  });
});

// ── PaneHost's agent ops ────────────────────────────────────────────────

function fakeSession() {
  const ses = new EventEmitter();
  ses.cookies = { get: jest.fn(() => Promise.resolve([{ name: "sid" }])) };
  return ses;
}

function fakeCdp(wcArg) {
  return { onNavigationStarted: jest.fn(), logs: jest.fn(), screenshot: jest.fn(), ready: Promise.resolve(), landingOrigin: jest.fn((_x, _y) => Promise.resolve(wcArg._landsIn || new URL(wcArg.getURL()).origin)), shownUnapprovedSites: jest.fn(() => Promise.resolve(wcArg._shownSites || [])), };
}

function makeHost() {
  const window = new BrowserWindow();
  const published = [];
  const deps = {
    window,
    session: fakeSession(),
    publish: (s) => published.push(s),
    blockedPorts: () => [4321],
    recentStore: { load: () => new Map(), save: () => {} },
    goneChats: new Set(),
    onToggleRequest: jest.fn(),
    onShowRequest: jest.fn(),
    openExternal: jest.fn(),
    createCdp: jest.fn(fakeCdp),
  };
  const host = new PaneHost(deps);
  host.setView("chat-1", false);
  host.openTab(null);
  return { host, deps, published };
}

/** Make the next loadURL in `wc` wait until the test resolves or rejects it. */
function holdLoad(wc) {
  const held = {};
  wc.loadURL.mockImplementationOnce((url) => {
    wc._url = url;
    return new Promise((resolve, reject) => Object.assign(held, { resolve, reject }));
  });
  return held;
}

describe("agent ops", () => {
  test("attach answers only for the chat the window shows", () => {
    const { host } = makeHost();
    expect(host.attachSession("chat-2")).toEqual({ status: "not_in_desktop" });
    expect(host.attachSession("chat-1")).toMatchObject({ status: "attached", tabId: host.activeTabId });
    host.setView("chat-2", false);
    expect(host.attachSession("chat-2")).toEqual({ status: "attached", tabId: null, paneVisible: false });
    expect(host.attachSession("chat-1")).toEqual({ status: "not_in_desktop" });
  });

  test("a chat the user switched away from can no longer read the pane", async () => {
    const { host } = makeHost();
    const handlers = createHandlers({ getHost: () => host, devServers: { list: () => [] }, appVersion: "x" });
    await expect(handlers.origin({ sessionId: "chat-1", tabId: null })).resolves.toMatchObject({ tabId: host.activeTabId });
    host.setView("chat-2", false);
    for (const op of ["origin", "evaluate", "screenshot", "logs", "navigate"]) {
      await expect(handlers[op]({ sessionId: "chat-1", tabId: null })).rejects.toMatchObject({ code: "not_in_desktop" });
    }
    await expect(handlers.tabs({ sessionId: "chat-1", op: "list" })).rejects.toMatchObject({ code: "not_in_desktop" });
  });

  test("the agent opens its own tab, shows the pane, and the strip says it is reading", async () => {
    const { host, deps, published } = makeHost();
    const tabs = await host.agentOpen("chat-1", "http://127.0.0.1:5000/", ["http://127.0.0.1:5000"]);
    const opened = tabs.tabs.find((t) => t.active);
    expect(opened).toMatchObject({ url: "http://127.0.0.1:5000/", openedBy: "chat-1" });
    expect(deps.onShowRequest).toHaveBeenCalled();
    expect(published.some((s) => s.tabs.find((t) => t.id === opened.id)?.agentBusy)).toBe(true);
    await new Promise((r) => setTimeout(r, 1600));
    expect(published[published.length - 1].tabs.find((t) => t.id === opened.id).agentBusy).toBe(false);
  });

  test("a site the gate did not approve is never opened", async () => {
    const { host } = makeHost();
    await expect(host.agentOpen("chat-1", "https://example.com/", [])).rejects.toMatchObject({
      code: "blocked_navigation",
      data: { origin: "https://example.com" },
    });
    await expect(host.agentOpen("chat-1", "https://example.com/", ["https://example.com"])).resolves.toBeTruthy();
  });

  test("a redirect off the approved sites during an op is stopped and reported", async () => {
    const { host } = makeHost();
    const id = host.activeTabId;
    host.navigate(id, "http://127.0.0.1:5000/");
    const wc = host.tabs.get(id).view.webContents;
    const held = holdLoad(wc);
    const op = host.agentNavigate("chat-1", id, "http://127.0.0.1:5000/redirect", ["http://127.0.0.1:5000"]);
    const redirect = { url: "https://evil.example/landing", preventDefault: jest.fn() };
    wc.emit("will-redirect", redirect);
    held.reject(new Error("ERR_ABORTED (-3) loading 'http://127.0.0.1:5000/redirect'"));
    await expect(op).rejects.toMatchObject({
      code: "blocked_navigation",
      data: { url: "https://evil.example/landing", origin: "https://evil.example" },
    });
    expect(redirect.preventDefault).toHaveBeenCalled();
  });

  test("an in-scope redirect that aborts loadURL with ERR_ABORTED (-3) settles and succeeds", async () => {
    const { host } = makeHost();
    const id = host.activeTabId;
    host.navigate(id, "https://www.reddit.com/r/Bitcoin/");
    const wc = host.tabs.get(id).view.webContents;
    const held = holdLoad(wc);
    const op = host.agentNavigate("chat-1", id, "https://www.reddit.com/r/cryptocurrency/", ["https://www.reddit.com"]);
    // Simulate canonical-case redirect aborting the original loadURL while the replacement load finishes.
    wc.isLoading = jest.fn(() => true);
    wc.getURL = jest.fn(() => "https://www.reddit.com/r/CryptoCurrency/");
    wc.getTitle = jest.fn(() => "r/CryptoCurrency");
    held.reject(Object.assign(new Error("ERR_ABORTED (-3) loading 'https://www.reddit.com/r/CryptoCurrency/'"), { errno: -3 }));
    setImmediate(() => {
      wc.isLoading = jest.fn(() => false);
      wc.emit("did-stop-loading");
    });
    await expect(op).resolves.toMatchObject({
      tabId: id,
      url: "https://www.reddit.com/r/CryptoCurrency/",
      title: "r/CryptoCurrency",
    });
  });

  test("browser traces follow the GAIA folder unless an explicit log or opt-out wins", () => {
    const { resolveTracePath } = require(path.join(PANE, "trace-log.cjs"));
    const home = path.join(os.tmpdir(), "gaia relocated");
    const expected = path.join(home, "logs", "browser-actions.jsonl");
    expect(resolveTracePath({ GAIA_HOME: home, GAIA_CONFIG_DIR: "older" })).toBe(expected);
    expect(resolveTracePath({ GAIA_CONFIG_DIR: home })).toBe(expected);
    expect(resolveTracePath({ GAIA_HOME: home, GAIA_BROWSER_TRACE_LOG: "elsewhere.jsonl" })).toBe("elsewhere.jsonl");
    expect(resolveTracePath({ GAIA_HOME: home, GAIA_BROWSER_TRACE_LOG: "off" })).toBeNull();
    expect(resolveTracePath({ GAIA_HOME: home, JEST_WORKER_ID: "1" })).toBeNull();
  });

  test("trace-log records bridge actions as JSONL without writing raw typed text, and skips ok tabs/list", async () => {
    const traceFile = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "gaia-trace-")), "browser-actions.jsonl");
    tempDirs.push(path.dirname(traceFile));
    const prev = process.env.GAIA_BROWSER_TRACE_LOG;
    process.env.GAIA_BROWSER_TRACE_LOG = traceFile;
    try {
      const ctx = await running({
        act: async () => ({ tabId: "tab-1", url: "https://example.com/login", title: "Login" }),
        tabs: async (req) => {
          if (req.sessionId === "bad-session") {
            throw new BridgeError("not_in_desktop", "Switched chats.");
          }
          return { tabs: [], activeTabId: null };
        },
      });
      try {
        // Read-only tabs/list success should not spam the trace log.
        const listOk = await post(ctx.bridge.port, "tabs", { sessionId: "chat-trace", op: "list" }, ctx.auth);
        expect(listOk.status).toBe(200);
        expect(fs.existsSync(traceFile)).toBe(false);

        // Failed tabs/list IS still traced.
        const listFail = await post(ctx.bridge.port, "tabs", { sessionId: "bad-session", op: "list" }, ctx.auth);
        expect(listFail.status).toBe(409);

        const res = await post(
          ctx.bridge.port,
          "act",
          {
            sessionId: "chat-trace",
            tabId: null,
            action: { kind: "fill", text: "super-secret-value", pressEnter: false, label: "Typing" },
            target: { frameId: null, selector: '[data-gaia-ref="g1e2"]' },
            allowedOrigins: ["https://example.com"],
          },
          ctx.auth
        );
        expect(res.status).toBe(200);
        const lines = fs.readFileSync(traceFile, "utf8").trim().split("\n");
        expect(lines).toHaveLength(2);
        expect(JSON.parse(lines[0])).toMatchObject({
          source: "electron",
          op: "tabs",
          actionKind: "list",
          ok: false,
          errorCode: "not_in_desktop",
        });
        const rec = JSON.parse(lines[1]);
        expect(rec).toMatchObject({
          source: "electron",
          op: "act",
          sessionId: "chat-trace",
          actionKind: "fill",
          textLen: "super-secret-value".length,
          ok: true,
        });
        expect(lines[1]).not.toContain("super-secret-value");
      } finally {
        await ctx.bridge.close();
      }
    } finally {
      if (prev === undefined) delete process.env.GAIA_BROWSER_TRACE_LOG;
      else process.env.GAIA_BROWSER_TRACE_LOG = prev;
    }
  });

  test("outside an op the user browses anywhere", () => {
    const { host } = makeHost();
    host.navigate(host.activeTabId, "http://127.0.0.1:5000/");
    const wc = host.tabs.get(host.activeTabId).view.webContents;
    const nav = { url: "https://example.org/", preventDefault: jest.fn() };
    wc.emit("will-navigate", nav);
    expect(nav.preventDefault).not.toHaveBeenCalled();
  });

  test("a page off the approved sites is withheld, naming its origin", async () => {
    const { host } = makeHost();
    host.navigate(host.activeTabId, "https://example.org/");
    await expect(host.agentEvaluate("chat-1", null, "() => 1", null, "main", [])).rejects.toMatchObject({
      code: "off_scope",
      data: { origin: "https://example.org" },
    });
    const wc = host.tabs.get(host.activeTabId).view.webContents;
    expect(wc.mainFrame.executeJavaScript).not.toHaveBeenCalled();
  });

  test("evaluate runs Python's script in every frame, main first", async () => {
    const { host } = makeHost();
    host.navigate(host.activeTabId, "http://localhost:5173/");
    const wc = host.tabs.get(host.activeTabId).view.webContents;
    const child = { url: "http://localhost:5173/frame", processId: 4, routingId: 7, executeJavaScript: jest.fn(() => Promise.reject(new Error("cross-origin"))) };
    wc.mainFrame.framesInSubtree = [child, wc.mainFrame];
    wc.mainFrame.executeJavaScript.mockResolvedValue({ title: "App" });
    const res = await host.agentEvaluate("chat-1", null, "(args) => ({ title: document.title })", { gen: 1 }, "all", ["http://localhost:5173"]);
    expect(wc.mainFrame.executeJavaScript).toHaveBeenCalledWith('((args) => ({ title: document.title }))({"gen":1})', false);
    expect(res.frames).toEqual([
      { frameId: null, url: "", origin: null, ok: true, value: { title: "App" } },
      { frameId: "4:7", url: "http://localhost:5173/frame", origin: "http://localhost:5173", ok: false, error: "cross-origin" },
    ]);
  });

  /** A tab on the chat's dev server at localhost:5173, holding `urls` as frames: [url] or [url, origin]. */
  function framedPage(specs) {
    const { host } = makeHost();
    host.navigate(host.activeTabId, "http://localhost:5173/");
    const wc = host.tabs.get(host.activeTabId).view.webContents;
    wc.mainFrame.executeJavaScript.mockResolvedValue({ title: "App" });
    const frames = specs.map(([url, origin], i) => ({ url, origin, processId: 9, routingId: i + 1, parent: wc.mainFrame, executeJavaScript: jest.fn(() => Promise.resolve({ read: url })) }));
    wc.mainFrame.framesInSubtree = [wc.mainFrame, ...frames];
    return { host, wc, frames };
  }

  test("a frame from a site that is not approved is not read; approving its site reads it", async () => {
    const { host, frames } = framedPage([
      ["https://widget.example/pay"],
      ["http://127.0.0.1:13305/"],
      ["http://127.0.0.1:13305/admin", "null"],
      ["http://[::ffff:7f00:1]:13305/"],
      ["http://0.0.0.0:8888/"],
      ["data:text/html,<p>hi</p>", "null"],
    ]);
    const [widget, lemonade, sandboxed, mapped, anyAddr, data] = frames;
    const res = await host.agentEvaluate("chat-1", null, "() => 1", null, "all", ["http://localhost:5173"]);
    for (const f of frames) expect(f.executeJavaScript).not.toHaveBeenCalled();
    expect(res.frames[0]).toMatchObject({ frameId: null, ok: true });
    expect(res.frames.slice(1).map((f) => [f.ok, f.unapproved])).toEqual([
      [false, "https://widget.example"],
      [false, "http://127.0.0.1:13305"],
      [false, null],
      [false, "http://[::ffff:7f00:1]:13305"],
      [false, "http://0.0.0.0:8888"],
      [false, null],
    ]);
    for (const f of res.frames.slice(1)) {
      expect(f).not.toHaveProperty("value");
      expect(f.error).toMatch(/not approved/);
    }

    // Approval is per frame origin: approving one site reads its frames and nothing else.
    const again = await host.agentEvaluate("chat-1", null, "() => 1", null, "all", ["http://localhost:5173", "https://widget.example"]);
    expect(widget.executeJavaScript).toHaveBeenCalled();
    expect(again.frames[1]).toMatchObject({ ok: true, value: { read: widget.url } });
    for (const f of [lemonade, sandboxed, mapped, anyAddr, data]) expect(f.executeJavaScript).not.toHaveBeenCalled();
    await host.agentEvaluate("chat-1", null, "() => 1", null, "all", ["http://localhost:5173", "http://127.0.0.1:13305"]);
    expect(lemonade.executeJavaScript).toHaveBeenCalled();
    // A sandboxed frame has an opaque origin: approving the site it came from does not cover it.
    for (const f of [sandboxed, mapped, anyAddr, data]) expect(f.executeJavaScript).not.toHaveBeenCalled();
  });

  test("the page's own frames and the chat's dev server frames are read with no further approval", async () => {
    const { host, frames } = framedPage([
      ["http://localhost:5173/inner"],
      ["about:srcdoc", "http://localhost:5173"],
      ["about:blank", "http://localhost:5173"],
      ["about:blank", "null"],
      ["http://127.0.0.1:5000/embed"],
    ]);
    const res = await host.agentEvaluate("chat-1", null, "() => 1", null, "all", ["http://localhost:5173", ...devServerOrigins(5000)]);
    const [inner, srcdoc, blank, opaque, devServer] = frames;
    for (const f of [inner, srcdoc, blank, devServer]) expect(f.executeJavaScript).toHaveBeenCalled();
    // A blank frame whose origin is opaque (sandboxed) has no site to approve, so it stays unread.
    expect(opaque.executeJavaScript).not.toHaveBeenCalled();
    expect(res.frames.filter((f) => !f.ok).map((f) => f.frameId)).toEqual([`9:${frames.indexOf(opaque) + 1}`]);
  });

  test("origin lists the page's frame origins, so a read can ask for them", async () => {
    const { host } = framedPage([
      ["https://widget.example/pay"],
      ["http://localhost:5173/inner"],
      ["https://widget.example/other"],
      ["about:srcdoc", "http://localhost:5173"],
      ["http://127.0.0.1:13305/", "null"],
      ["data:text/html,x", "null"],
    ]);
    await expect(host.agentOrigin("chat-1", null)).resolves.toMatchObject({
      origin: "http://localhost:5173",
      frameOrigins: ["https://widget.example"],
    });
  });

  /** A tab on localhost:5173 whose history holds `before` and `after` around it; each step lands on `landsOn` (default: the entry). */
  function withHistory({ before = null, after = null, landsOn = null } = {}) {
    const { host } = makeHost();
    host.navigate(host.activeTabId, "http://localhost:5173/");
    const wc = host.tabs.get(host.activeTabId).view.webContents;
    const entries = [before, "http://localhost:5173/", after].filter(Boolean).map((url) => ({ url, title: url }));
    const here = before ? 1 : 0;
    const nav = wc.navigationHistory;
    nav.getAllEntries.mockImplementation(() => entries);
    nav.getActiveIndex.mockImplementation(() => here);
    nav.canGoBack.mockImplementation(() => Boolean(before));
    nav.canGoForward.mockImplementation(() => Boolean(after));
    const land = (url) => () => {
      wc._url = landsOn || url;
      wc.getTitle = jest.fn(() => `Title of ${wc._url}`);
      setImmediate(() => wc.emit("did-stop-loading"));
    };
    nav.goBack.mockImplementation(land(before));
    nav.goForward.mockImplementation(land(after));
    wc.reload.mockImplementation(land("http://localhost:5173/"));
    return { host, wc, nav };
  }

  test.each([
    ["back", { before: "http://127.0.0.1:13305/" }],
    ["forward", { after: "https://mail.example/inbox" }],
  ])("going %s to a page on a site that is not approved is refused before the tab moves", async (to, history) => {
    const { host, nav } = withHistory(history);
    const err = await host.agentNavigate("chat-1", null, to, ["http://localhost:5173"]).catch((e) => e);
    expect(err).toMatchObject({ code: "off_scope" });
    expect(JSON.stringify(err.data)).not.toMatch(/13305\/|inbox/);
    expect(nav.goBack).not.toHaveBeenCalled();
    expect(nav.goForward).not.toHaveBeenCalled();
  });

  test("going back to an approved page moves and says where it landed", async () => {
    const { host, nav } = withHistory({ before: "https://docs.example/a" });
    const res = await host.agentNavigate("chat-1", null, "back", ["http://localhost:5173", "https://docs.example"]);
    expect(nav.goBack).toHaveBeenCalled();
    expect(res).toMatchObject({ url: "https://docs.example/a", title: "Title of https://docs.example/a" });
  });

  test("back already moved when the follow-up read fails", async () => {
    const { host, nav } = withHistory({ before: "https://docs.example/a" });
    host.settle = async () => { throw new Error("read failed"); };
    const res = await host.agentNavigate("chat-1", null, "back", ["http://localhost:5173", "https://docs.example"]);
    expect(nav.goBack).toHaveBeenCalledTimes(1);
    expect(res.uncertain).toBe(false);
    expect(res.after).toEqual(["GAIA could not check the page afterwards."]);
  });

  test("a step that lands somewhere not approved never returns that page's address or title", async () => {
    const { host } = withHistory({ landsOn: "https://other.example/secret-path" });
    const err = await host.agentNavigate("chat-1", null, "reload", ["http://localhost:5173"]).catch((e) => e);
    expect(err).toMatchObject({ code: "off_scope", data: { origin: "https://other.example" } });
    expect(err.message).not.toMatch(/secret-path|Title of/);
  });

  test("tabs show reveals the pane, publishes state, and refuses another chat", async () => {
    const { host, published } = makeHost();
    const beforeCount = published.length;
    const handlers = createHandlers({ getHost: () => host, devServers: { list: () => [] }, appVersion: "1.0.0" });
    const parsed = parseRequest("tabs", { sessionId: "chat-1", op: "show" });
    const res = await handlers.tabs(parsed.req);
    expect(host.deps.onShowRequest).toHaveBeenCalledWith("chat-1");
    expect(published.length).toBeGreaterThan(beforeCount);
    expect(res.tabs.length).toBeGreaterThanOrEqual(1);
    expect(res.activeTabId).toBeTruthy();

    await expect(handlers.tabs(parseRequest("tabs", { sessionId: "other-chat", op: "show" }).req)).rejects.toMatchObject({
      code: "not_in_desktop",
    });
  });

  test("tabs pause_for_login forwards reason, selects tab, hides cursor, and clears loginReason on resume", async () => {
    const { host, deps, published } = makeHost();
    const first = host.activeTabId;
    host.navigate(first, "https://app.example.com/login");
    const second = host.openTab("https://app.example.com/other");
    expect(host.activeTabId).toBe(second);

    const firstTab = host.tabs.get(first);
    firstTab.view.webContents.navigationHistory.getAllEntries.mockReturnValue([]);
    firstTab.cursor = { hide: jest.fn(() => Promise.resolve()), setStatus: jest.fn(() => Promise.resolve()), onNavigationStarted: jest.fn(), dispose: jest.fn(() => Promise.resolve()) };
    firstTab.state.agentBusy = true;
    firstTab.state.agentActing = true;

    const handlers = createHandlers({ getHost: () => host, devServers: { list: () => [] }, appVersion: "1.0.0" });
    const parsed = parseRequest("tabs", { sessionId: "chat-1", op: "pause_for_login", tabId: first, reason: "  Sign in with your GitHub account  " });
    const res = await handlers.tabs(parsed.req);

    expect(deps.onShowRequest).toHaveBeenCalledWith("chat-1");
    expect(host.activeTabId).toBe(first);
    expect(firstTab.cursor.hide).toHaveBeenCalledWith({ immediate: true });
    expect(res).toEqual({
      tabId: first,
      url: "https://app.example.com/login",
      title: "",
      control: "user",
      pauseReason: "login",
      loginReason: "Sign in with your GitHub account",
    });
    const stateTab = published[published.length - 1].tabs.find((t) => t.id === first);
    expect(stateTab).toMatchObject({
      control: "user",
      pauseReason: "login",
      loginReason: "Sign in with your GitHub account",
      agentBusy: false,
      agentActing: false,
    });
    expect(host.listTabs("chat-1").tabs.find((t) => t.id === first)).toMatchObject({
      control: "user",
      pauseReason: "login",
      loginReason: "Sign in with your GitHub account",
    });

    host.setControl(first, "shared");
    expect(host.listTabs("chat-1").tabs.find((t) => t.id === first)).toMatchObject({ pauseReason: null, loginReason: null });
    host.setControl(first, "user");
    expect(host.listTabs("chat-1").tabs.find((t) => t.id === first)).toMatchObject({ pauseReason: "user", loginReason: null });
  });

  test("tabs pause_for_login shows closed pane before refusing no_page and rejects blank tabs immediately", async () => {
    const window = new BrowserWindow();
    const deps = {
      window,
      session: fakeSession(),
      publish: jest.fn(),
      blockedPorts: () => [4321],
      recentStore: { load: () => new Map(), save: () => {} },
      goneChats: new Set(),
      onToggleRequest: jest.fn(),
      onShowRequest: jest.fn(),
      openExternal: jest.fn(),
      createCdp: jest.fn(fakeCdp),
    };
    const host = new PaneHost(deps);
    host.setView("chat-1", false);

    // No tabs yet: onShowRequest still fires to open the closed pane before no_page.
    expect(() => host.agentPauseForLogin("chat-1", null, "Sign in")).toThrow(/no tab in the browser pane/i);
    expect(deps.onShowRequest).toHaveBeenCalledWith("chat-1");

    // Blank tab (url === null) is refused immediately.
    deps.onShowRequest.mockClear();
    const blankId = host.openTab(null);
    expect(() => host.agentPauseForLogin("chat-1", blankId, "Sign in")).toThrow(/blank tab/i);
    expect(deps.onShowRequest).toHaveBeenCalledWith("chat-1");
    expect(host.listTabs("chat-1").tabs[0].control).toBe("shared");

    // about:blank tab is also refused immediately.
    const aboutBlankId = host.openTab("about:blank");
    expect(() => host.agentPauseForLogin("chat-1", aboutBlankId, "Sign in")).toThrow(/blank tab/i);

    // Invalid reason fails at parseRequest boundary.
    expect(() => parseRequest("tabs", { sessionId: "chat-1", op: "pause_for_login", reason: 123 })).toThrow(/"reason"/);
    expect(() => parseRequest("tabs", { sessionId: "chat-1", op: "pause_for_login", reason: "x".repeat(501) })).toThrow(/"reason"/);

    // act upload parsing: accepts 1..10 absolute paths, rejects empty/relative/NUL/>10.
    const uploadReq = parseRequest("act", {
      sessionId: "chat-1",
      tabId: null,
      target: { frameId: null, selector: '[data-gaia-ref="g1e9"]' },
      action: { kind: "upload", files: ["/tmp/screenshot.png"] },
      allowedOrigins: ["https://chrome.google.com"],
    });
    expect(uploadReq.req.action).toEqual({ kind: "upload", files: ["/tmp/screenshot.png"] });
    expect(() => parseRequest("act", {
      sessionId: "chat-1", tabId: null, target: { frameId: null, selector: "#f" },
      action: { kind: "upload", files: [] }, allowedOrigins: ["https://example.com"],
    })).toThrow(/action\.files/);
    expect(() => parseRequest("act", {
      sessionId: "chat-1", tabId: null, target: { frameId: null, selector: "#f" },
      action: { kind: "upload", files: ["relative/file.png"] }, allowedOrigins: ["https://example.com"],
    })).toThrow(/absolute file path/);
    expect(() => parseRequest("act", {
      sessionId: "chat-1", tabId: null, target: { frameId: null, selector: "#f" },
      action: { kind: "upload", files: ["/tmp/bad\0.png"] }, allowedOrigins: ["https://example.com"],
    })).toThrow(/absolute file path/);
  });

  test("CDP auth-host detach skips initial attach on auth URLs, handles attach races, ignores subframe redirects, and surfaces Google rejected notice", async () => {
    // 1. TabCdp constructed with suspendedForAuth skips debugger.attach().
    const authWc = new (require("electron").WebContentsView)().webContents;
    const preSuspended = new TabCdp(authWc, quiet, { suspendedForAuth: true });
    await preSuspended.ready;
    expect(authWc.debugger.attach).not.toHaveBeenCalled();
    expect(preSuspended.suspendedForAuth).toBe(true);
    expect(preSuspended.detachReason).toBe("sign-in");
    await expect(preSuspended.send("Runtime.evaluate")).rejects.toThrow(/does not inspect sign-in pages/);

    // 2. TabCdp.attach() racing suspendForAuth() never clobbers detachReason="sign-in".
    const raceWc = new (require("electron").WebContentsView)().webContents;
    let rejectEnable;
    raceWc.debugger.sendCommand.mockImplementationOnce(
      () => new Promise((_res, rej) => { rejectEnable = rej; })
    );
    raceWc.debugger.isAttached = jest.fn(() => true);
    raceWc.debugger.detach = jest.fn(() => {
      raceWc.debugger.emit("detach", {}, "canceled_by_user");
    });
    const racingCdp = new TabCdp(raceWc, quiet);
    racingCdp.suspendForAuth();
    rejectEnable(new Error("Detached while pending"));
    await racingCdp.ready;
    expect(racingCdp.suspendedForAuth).toBe(true);
    expect(racingCdp.attached).toBe(false);
    expect(racingCdp.detachReason).toBe("sign-in");
    await expect(racingCdp.send("Page.captureScreenshot")).rejects.toThrow(/does not inspect sign-in pages/);

    // 3. openTab/loadURL to an auth host passes { suspendedForAuth: true } so CDP never attaches before navigation.
    const { host, published } = makeHost();
    const authTabId = host.openTab("https://accounts.google.com/v3/signin/identifier");
    expect(host.deps.createCdp).toHaveBeenLastCalledWith(
      host.tabs.get(authTabId).view.webContents,
      { suspendedForAuth: true }
    );

    // 4. Subframe will-redirect / will-navigate (e.g. Google One Tap iframe) must NOT suspend main-frame CDP.
    const appTabId = host.openTab("https://example.com/");
    const appTab = host.tabs.get(appTabId);
    appTab.cdp.suspendForAuth = jest.fn();
    const appWc = appTab.view.webContents;
    appWc.emit("will-redirect", { url: "https://accounts.google.com/gsi/iframe/select", isMainFrame: false, preventDefault: jest.fn() });
    appWc.emit("will-navigate", { url: "https://accounts.google.com/gsi/status", preventDefault: jest.fn() }, "https://accounts.google.com/gsi/status", false, false);
    expect(appTab.cdp.suspendForAuth).not.toHaveBeenCalled();

    // Main-frame redirect to an auth host DOES suspend CDP.
    appWc.emit("will-redirect", { url: "https://accounts.google.com/o/oauth2/auth", isMainFrame: true, preventDefault: jest.fn() });
    expect(appTab.cdp.suspendForAuth).toHaveBeenCalledTimes(1);

    // 5. Navigating to accounts.google.com/v3/signin/rejected sets auth-blocked notice, cleared on next main-frame navigation.
    appWc.emit("did-navigate", {}, "https://accounts.google.com/v3/signin/rejected?hl=en");
    expect(published[published.length - 1].tabs.find((t) => t.id === appTabId).notice).toEqual({
      kind: "auth-blocked",
      url: "https://accounts.google.com/v3/signin/rejected?hl=en",
    });
    appWc.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false, url: "https://example.com/login" });
    expect(published[published.length - 1].tabs.find((t) => t.id === appTabId).notice).toBeNull();
  });

  test("CDP auth-host suspension resumes on did-navigate, main-frame did-navigate-in-page, and non-auth agentAct, while staying suspended on auth hosts", async () => {
    const { host } = makeHost();

    // 1. Server-side OAuth redirect: will-redirect suspends on accounts.google.com,
    //    then did-navigate lands on a non-auth URL without another did-start-navigation.
    const appTabId = host.openTab("https://chrome.google.com/webstore/devconsole/123/edit");
    const appTab = host.tabs.get(appTabId);
    const appWc = appTab.view.webContents;
    appTab.cdp.suspendedForAuth = false;
    appTab.cdp.suspendForAuth = jest.fn(() => { appTab.cdp.suspendedForAuth = true; });
    appTab.cdp.resumeAfterAuth = jest.fn(() => { appTab.cdp.suspendedForAuth = false; });

    appWc.emit("will-redirect", { url: "https://accounts.google.com/o/oauth2/auth", isMainFrame: true, preventDefault: jest.fn() });
    expect(appTab.cdp.suspendedForAuth).toBe(true);

    // Staying on an auth host keeps CDP suspended.
    appWc.emit("did-navigate", {}, "https://accounts.google.com/v3/signin/challenge/pwd");
    expect(appTab.cdp.suspendedForAuth).toBe(true);
    expect(appTab.cdp.resumeAfterAuth).not.toHaveBeenCalled();

    // Landing on a non-auth page via did-navigate resumes CDP.
    appWc.emit("did-navigate", {}, "https://chrome.google.com/webstore/devconsole/123/edit");
    expect(appTab.cdp.resumeAfterAuth).toHaveBeenCalledTimes(1);
    expect(appTab.cdp.suspendedForAuth).toBe(false);

    // 2. Subframe did-navigate-in-page never resumes while main frame is suspended;
    //    main-frame did-navigate-in-page to a non-auth URL resumes.
    appTab.cdp.suspendForAuth();
    appTab.cdp.resumeAfterAuth.mockClear();
    appWc.emit("did-navigate-in-page", {}, "https://chrome.google.com/subframe", false);
    expect(appTab.cdp.suspendedForAuth).toBe(true);
    expect(appTab.cdp.resumeAfterAuth).not.toHaveBeenCalled();

    appWc.emit("did-navigate-in-page", {}, "https://chrome.google.com/webstore/devconsole/123/edit", true);
    expect(appTab.cdp.resumeAfterAuth).toHaveBeenCalledTimes(1);
    expect(appTab.cdp.suspendedForAuth).toBe(false);

    // 3. Stale suspendedForAuth on a non-auth page reconciles before agentAct dispatches CDP.
    appTab.cdp.suspendForAuth();
    appTab.cdp.resumeAfterAuth.mockClear();
    appTab.cdp.send = jest.fn(async () => ({}));
    appWc.getURL = jest.fn(() => "https://chrome.google.com/webstore/devconsole/123/edit");
    appWc.mainFrame.executeJavaScript = jest.fn(async () => ({ fail: "gone" }));
    await expect(
      host.agentAct("chat-1", appTabId, { kind: "click" }, { selector: "#missing", frameId: null }, ["https://chrome.google.com"])
    ).rejects.toThrow(/not on the page/);
    expect(appTab.cdp.resumeAfterAuth).toHaveBeenCalledTimes(1);
    expect(appTab.cdp.suspendedForAuth).toBe(false);

    // 4. Security invariant: agentAct on an auth host never calls resumeAfterAuth.
    appTab.cdp.suspendForAuth();
    appTab.cdp.resumeAfterAuth.mockClear();
    appWc.getURL = jest.fn(() => "https://accounts.google.com/v3/signin/identifier");
    await expect(
      host.agentAct("chat-1", appTabId, { kind: "click" }, { selector: "#btn", frameId: null }, ["https://accounts.google.com"])
    ).rejects.toThrow();
    expect(appTab.cdp.resumeAfterAuth).not.toHaveBeenCalled();
    expect(appTab.cdp.suspendedForAuth).toBe(true);

    // 5. Security invariant: did-start-navigation to a non-auth URL while on an auth host
    //    must NOT resume CDP before did-navigate commits.
    appTab.cdp.resumeAfterAuth.mockClear();
    appWc.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false, url: "https://chrome.google.com/webstore/devconsole/123/edit" });
    expect(appTab.cdp.resumeAfterAuth).not.toHaveBeenCalled();
    expect(appTab.cdp.suspendedForAuth).toBe(true);

    // 6. Security invariant: while an auth navigation is in flight (will-redirect fired,
    //    wc.getURL() still shows prior non-auth page, wc.isLoading() === true), neither
    //    did-navigate-in-page nor agentAct/agentEvaluate may resume CDP.
    appWc.emit("did-navigate", {}, "https://chrome.google.com/webstore/devconsole/123/edit");
    expect(appTab.cdp.suspendedForAuth).toBe(false);
    appTab.cdp.resumeAfterAuth.mockClear();
    appWc.getURL = jest.fn(() => "https://chrome.google.com/webstore/devconsole/123/edit");
    appWc.isLoading = jest.fn(() => true);
    appWc.emit("will-redirect", { url: "https://accounts.google.com/o/oauth2/auth", isMainFrame: true, preventDefault: jest.fn() });
    expect(appTab.cdp.suspendedForAuth).toBe(true);

    appWc.emit("did-navigate-in-page", {}, "https://chrome.google.com/webstore/devconsole/123/edit#step2", true);
    expect(appTab.cdp.resumeAfterAuth).not.toHaveBeenCalled();
    expect(appTab.cdp.suspendedForAuth).toBe(true);

    appWc.mainFrame.executeJavaScript = jest.fn(async () => ({ ok: true }));
    await host.agentEvaluate("chat-1", appTabId, "() => ({ ok: true })", null, "main", ["https://chrome.google.com"]);
    expect(appTab.cdp.resumeAfterAuth).not.toHaveBeenCalled();
    expect(appTab.cdp.suspendedForAuth).toBe(true);

    // 7. Aborted auth navigation recovers cleanly on did-stop-loading when still on non-auth URL.
    appWc.isLoading = jest.fn(() => false);
    appWc.emit("did-stop-loading");
    expect(appTab.cdp.resumeAfterAuth).toHaveBeenCalledTimes(1);
    expect(appTab.cdp.suspendedForAuth).toBe(false);

    // 8. A defaultPrevented will-navigate to an auth host does not suspend CDP.
    appTab.cdp.suspendForAuth.mockClear();
    appWc.emit("will-navigate", { url: "https://accounts.google.com/o/oauth2/auth", isMainFrame: true, defaultPrevented: true });
    expect(appTab.cdp.suspendForAuth).not.toHaveBeenCalled();
    expect(appTab.cdp.suspendedForAuth).toBe(false);
  });

  test("releaseDialogs and busy linger hide the agent cursor so Observing page never sticks", async () => {
    const { host } = makeHost();
    const id = host.activeTabId;
    host.navigate(id, "http://127.0.0.1:5000/");
    const tab = host.tabs.get(id);
    const hide = jest.fn(() => Promise.resolve());
    tab.cursor = {
      hide,
      setStatus: jest.fn(() => Promise.resolve()),
      onNavigationStarted: jest.fn(),
      dispose: jest.fn(() => Promise.resolve()),
    };

    host.releaseDialogs("chat-1");
    expect(hide).toHaveBeenCalledTimes(1);

    hide.mockClear();
    const wc = tab.view.webContents;
    wc.mainFrame.executeJavaScript.mockResolvedValue({ ok: true });
    await host.agentEvaluate("chat-1", id, "() => ({ ok: true })", null, "main", ["http://127.0.0.1:5000"]);
    await new Promise((r) => setTimeout(r, 1600));
    expect(hide).toHaveBeenCalledTimes(1);
  });

  test("the agent can't open a name that resolves to one of GAIA's own ports", async () => {
    const { host } = makeHost();
    host.deps.lookup = jest.fn(async () => [{ address: "127.0.0.1" }]);
    const before = host.tabs.size;
    await expect(host.agentOpen("chat-1", "http://rebind.example:4321/", ["http://rebind.example:4321"])).rejects.toMatchObject({ code: "blocked_url" });
    expect(host.deps.lookup).toHaveBeenCalledWith("rebind.example");
    expect(host.tabs.size).toBe(before);
    host.deps.lookup = jest.fn(async () => [{ address: "93.184.216.34" }]);
    await expect(host.agentOpen("chat-1", "http://site.example:4321/", ["http://site.example:4321"])).resolves.toBeTruthy();
  });

  test("a new tab page has nothing to read", async () => {
    const { host } = makeHost();
    await expect(host.agentEvaluate("chat-1", null, "() => 1", null, "main", [])).rejects.toMatchObject({ code: "no_page" });
  });

  test("origin reports where the page is and whether the pane holds cookies there", async () => {
    const { host, deps } = makeHost();
    host.navigate(host.activeTabId, "https://example.com/a");
    await expect(host.agentOrigin("chat-1", null)).resolves.toMatchObject({ origin: "https://example.com", hasCookies: true });
    expect(deps.session.cookies.get).toHaveBeenCalledWith({ url: "https://example.com" });
  });

  test("scope: only by exact origin, localhost included", () => {
    expect(inScope("http://127.0.0.1:9/x", [])).toBe(false);
    expect(inScope("http://127.0.0.1:9/x", ["http://127.0.0.1:9"])).toBe(true);
    expect(inScope("http://localhost:9/x", ["http://127.0.0.1:9"])).toBe(false);
    expect(inScope("https://example.com/x", ["https://example.com"])).toBe(true);
    expect(inScope("https://example.com:8443/x", ["https://example.com"])).toBe(false);
    expect(inScope("file:///etc/passwd", ["https://example.com"])).toBe(false);
    expect(inScope("about:blank", [])).toBe(true);
  });

  test("BridgeError carries a code and data", () => {
    const err = new BridgeError("timeout", "slow", { x: 1 });
    expect(err).toMatchObject({ code: "timeout", message: "slow", data: { x: 1 } });
  });
});

describe("console and network rings", () => {
  test("a reader's cursor returns only what is new, and says what was dropped", () => {
    const ring = new Ring(3);
    for (const text of ["a", "b", "c", "d", "e"]) ring.push({ text });
    expect(ring.query({ afterSeq: 0, limit: 10, keep: () => true })).toEqual({
      entries: [{ seq: 3, text: "c" }, { seq: 4, text: "d" }, { seq: 5, text: "e" }],
      lastSeq: 5,
      dropped: 2,
    });
    expect(ring.query({ afterSeq: 4, limit: 10, keep: () => true }).entries).toEqual([{ seq: 5, text: "e" }]);
  });

  test("a tab records console errors, exceptions and failed requests from the moment it opens", async () => {
    const wc = new (require("electron").WebContentsView)().webContents;
    const cdp = new TabCdp(wc, quiet);
    await cdp.ready;
    expect(wc.debugger.attach).toHaveBeenCalledWith("1.3");
    expect(wc.debugger.sendCommand).toHaveBeenCalledWith("Network.enable");
    const emit = (method, params) => wc.debugger.emit("message", {}, method, params);
    emit("Runtime.consoleAPICalled", { type: "log", args: [{ type: "string", value: "hi" }] });
    emit("Runtime.exceptionThrown", { exceptionDetails: { text: "Uncaught", exception: { description: "TypeError: x is null" }, url: "http://localhost/a.js", lineNumber: 11 } });
    emit("Network.requestWillBeSent", { requestId: "1", request: { url: "http://localhost/api", method: "POST" }, type: "Fetch" });
    emit("Network.responseReceived", { requestId: "1", response: { status: 500 } });
    emit("Network.loadingFinished", { requestId: "1" });
    emit("Network.requestWillBeSent", { requestId: "2", request: { url: "http://localhost/ok", method: "GET" }, type: "Fetch" });
    emit("Network.responseReceived", { requestId: "2", response: { status: 200 } });
    emit("Network.loadingFinished", { requestId: "2" });

    const errors = cdp.logs({ kind: "console", afterSeq: 0, errorsOnly: true, pattern: null, limit: 50 });
    expect(errors.entries).toEqual([expect.objectContaining({ level: "error", text: "TypeError: x is null", source: "http://localhost/a.js:12" })]);
    const failed = cdp.logs({ kind: "network", afterSeq: 0, errorsOnly: true, pattern: null, limit: 50 });
    expect(failed.entries).toEqual([expect.objectContaining({ method: "POST", url: "http://localhost/api", status: 500 })]);
    expect(cdp.logs({ kind: "network", afterSeq: 0, errorsOnly: false, pattern: "OK", limit: 50 }).entries).toHaveLength(1);

    cdp.onNavigationStarted();
    expect(cdp.logs({ kind: "console", afterSeq: 0, errorsOnly: false, pattern: null, limit: 50 }).entries).toEqual([]);
  });
});

describe("the browser's own view of the page's frames", () => {
  const PAGE = "http://127.0.0.1:5000";
  const WIDGET = "https://widget.example";

  /**
   * A fake DevTools target: `frames` is the frame tree per session, `hits`
   * answers DOM.getNodeForLocation per session, `boxes` DOM.getBoxModel by node.
   */
  async function browserSees({ frames, hits = {}, boxes = {}, owners = {} }) {
    const wc = new (require("electron").WebContentsView)().webContents;
    const cdp = new TabCdp(wc, quiet);
    await cdp.ready;
    for (const sid of Object.keys(frames)) {
      if (sid !== "main") wc.debugger.emit("message", {}, "Target.attachedToTarget", { sessionId: sid, targetInfo: { type: "iframe" } });
    }
    const sent = [];
    wc.debugger.sendCommand.mockImplementation((method, params = {}, sid) => {
      const session = sid || "main";
      sent.push([method, session]);
      if (method === "Page.getFrameTree") return Promise.resolve({ frameTree: frames[session] });
      if (method === "DOM.getDocument") return Promise.resolve({ root: { nodeId: 1 } });
      if (method === "DOM.getNodeForLocation") return Promise.resolve(hits[session](params.x, params.y));
      if (method === "DOM.describeNode") return Promise.resolve({ node: { nodeName: params.backendNodeId >= 100 ? "IFRAME" : "DIV", frameId: params.frameIdOf } });
      if (method === "DOM.getBoxModel") {
        const box = boxes[params.backendNodeId];
        return box ? Promise.resolve({ model: box }) : Promise.reject(new Error("Could not compute box model."));
      }
      if (method === "DOM.getFrameOwner") return Promise.resolve({ backendNodeId: owners[params.frameId] });
      return Promise.resolve({});
    });
    return { cdp, sent };
  }

  const tree = (id, url, children = [], parentId) => ({ frame: { id, url, parentId }, childFrames: children });

  test("a point is followed into an out-of-process frame, by the browser's layout", async () => {
    const describeNode = (backendNodeId) => ({ 101: "W" })[backendNodeId];
    const { cdp } = await browserSees({
      frames: { main: tree("M", `${PAGE}/`), s1: tree("W", `${WIDGET}/pay`, [], "M") },
      hits: { main: () => ({ backendNodeId: 101, frameId: "M" }), s1: (x, y) => ({ backendNodeId: 5, frameId: "W", at: [x, y] }) },
      boxes: { 101: { content: [100, 200, 400, 200, 400, 300, 100, 300], width: 300, height: 100 } },
    });
    const send = cdp.wc.debugger.sendCommand.getMockImplementation();
    cdp.wc.debugger.sendCommand.mockImplementation((method, params = {}, sid) =>
      method === "DOM.describeNode" ? Promise.resolve({ node: { nodeName: "IFRAME", frameId: describeNode(params.backendNodeId) || (sid ? "W" : "M") } }) : send(method, params, sid)
    );
    await expect(cdp.landingOrigin(150, 250)).resolves.toBe(WIDGET);
    const located = cdp.wc.debugger.sendCommand.mock.calls.filter(([m]) => m === "DOM.getNodeForLocation");
    expect(located.at(-1)).toEqual(["DOM.getNodeForLocation", expect.objectContaining({ x: 50, y: 50 }), "s1"]);
  });

  test("GAIA's cursor layer over the page doesn't hide the embedded page under it", async () => {
    const { cdp } = await browserSees({
      frames: { main: tree("M", `${PAGE}/`), s1: tree("W", `${WIDGET}/pay`, [], "M") },
      boxes: { 101: { content: [100, 200, 400, 200, 400, 300, 100, 300], width: 300, height: 100 } },
    });
    const CURSOR_LAYER = 7;
    const send = cdp.wc.debugger.sendCommand.getMockImplementation();
    cdp.wc.debugger.sendCommand.mockImplementation((method, params = {}, sid) => {
      if (method === "DOM.getNodeForLocation") {
        if (sid) return Promise.resolve({ backendNodeId: 5, frameId: "W" });
        // As in Chromium: true also hits elements with pointer-events: none.
        return Promise.resolve({ backendNodeId: params.ignorePointerEventsNone ? CURSOR_LAYER : 101, frameId: "M" });
      }
      if (method === "DOM.describeNode") {
        return Promise.resolve({ node: params.backendNodeId === 101 ? { nodeName: "IFRAME", frameId: "W" } : { nodeName: "DIV" } });
      }
      return send(method, params, sid);
    });
    await expect(cdp.landingOrigin(150, 250)).resolves.toBe(WIDGET);
  });

  test("a point in the page itself, or in a blank frame it wrote, is the page's site", async () => {
    const { cdp } = await browserSees({
      frames: { main: tree("M", `${PAGE}/`, [tree("B", "about:srcdoc", [], "M")]) },
      hits: { main: (x) => ({ backendNodeId: 5, frameId: x < 100 ? "M" : "B" }) },
    });
    await expect(cdp.landingOrigin(10, 10)).resolves.toBe(PAGE);
    await expect(cdp.landingOrigin(150, 10)).resolves.toBe(PAGE);
  });

  test("a point on a scrolled page adds layout viewport scroll offsets", async () => {
    const { cdp } = await browserSees({
      frames: { main: tree("M", `${PAGE}/`) },
      hits: { main: (x, y) => ({ backendNodeId: 5, frameId: "M", at: [x, y] }) },
    });
    const send = cdp.wc.debugger.sendCommand.getMockImplementation();
    cdp.wc.debugger.sendCommand.mockImplementation((method, params = {}, sid) =>
      method === "Page.getLayoutMetrics"
        ? Promise.resolve({ cssLayoutViewport: { pageX: 20, pageY: 1200, clientWidth: 600, clientHeight: 800 } })
        : send(method, params, sid)
    );
    await expect(cdp.landingOrigin(160, 320)).resolves.toBe(PAGE);
    const located = cdp.wc.debugger.sendCommand.mock.calls.filter(([m]) => m === "DOM.getNodeForLocation");
    expect(located.at(-1)).toEqual([
      "DOM.getNodeForLocation",
      expect.objectContaining({ x: 180, y: 1520, ignorePointerEventsNone: false }),
    ]);
  });

  test("a point is followed through scrolled pages into an embedded page and one inside it", async () => {
    const NESTED = "https://nested.example";
    const { cdp } = await browserSees({
      frames: { main: tree("M", `${PAGE}/`), s1: tree("W", `${WIDGET}/pay`, [], "M"), s2: tree("N", `${NESTED}/`, [], "W") },
      hits: {
        main: () => ({ backendNodeId: 101, frameId: "M" }),
        s1: () => ({ backendNodeId: 102, frameId: "W" }),
        s2: () => ({ backendNodeId: 5, frameId: "N" }),
      },
      boxes: {
        101: { content: [100, 200, 400, 200, 400, 300, 100, 300], width: 300, height: 100 },
        102: { content: [10, 20, 210, 20, 210, 80, 10, 80], width: 200, height: 60 },
      },
    });
    const scrolled = { main: 1200, s1: 300, s2: 40 };
    const inside = { 101: "W", 102: "N" };
    const send = cdp.wc.debugger.sendCommand.getMockImplementation();
    cdp.wc.debugger.sendCommand.mockImplementation((method, params = {}, sid) => {
      if (method === "Page.getLayoutMetrics") return Promise.resolve({ cssLayoutViewport: { pageX: 0, pageY: scrolled[sid || "main"] } });
      if (method === "DOM.describeNode") return Promise.resolve({ node: { frameId: inside[params.backendNodeId] } });
      return send(method, params, sid);
    });
    await expect(cdp.landingOrigin(150, 250)).resolves.toBe(NESTED);
    const located = cdp.wc.debugger.sendCommand.mock.calls.filter(([m]) => m === "DOM.getNodeForLocation");
    // Each frame gets the point inside it, plus only its own scroll.
    expect(located.map(([, p, sid]) => [sid || "main", p.x, p.y])).toEqual([
      ["main", 150, 250 + 1200],
      ["s1", 50, 50 + 300],
      ["s2", 40, 30 + 40],
    ]);
  });

  test("a point in a data: frame has no site", async () => {
    const { cdp } = await browserSees({
      frames: { main: tree("M", `${PAGE}/`, [tree("D", "data:text/html,x", [], "M")]) },
      hits: { main: () => ({ backendNodeId: 5, frameId: "D" }) },
    });
    await expect(cdp.landingOrigin(10, 10)).resolves.toBeNull();
  });

  test("only frames that show, from sites not approved, and the outermost of them, are named", async () => {
    const { cdp } = await browserSees({
      frames: {
        main: tree("M", `${PAGE}/`, [tree("H", "https://hidden.example/", [], "M"), tree("Z", "https://zero.example/", [], "M")]),
        s1: tree("W", `${WIDGET}/pay`, [tree("N", "https://nested.example/", [], "W")], "M"),
        s2: tree("A", "https://ads.example/", [], "M"),
      },
      owners: { H: 1, Z: 2, W: 3, A: 4, N: 5 },
      boxes: { 2: { width: 0, height: 0 }, 3: { width: 300, height: 100 }, 4: { width: 10, height: 10 }, 5: { width: 50, height: 50 } },
    });
    await expect(cdp.shownUnapprovedSites([PAGE])).resolves.toEqual([WIDGET, "https://ads.example"]);
    await expect(cdp.shownUnapprovedSites([PAGE, WIDGET])).resolves.toEqual(["https://nested.example", "https://ads.example"]);
    await expect(cdp.shownUnapprovedSites([PAGE, WIDGET, "https://nested.example", "https://ads.example"])).resolves.toEqual([]);
  });

  test("a frame session that can't be read fails the check instead of passing it", async () => {
    const { cdp } = await browserSees({ frames: { main: tree("M", `${PAGE}/`), s1: tree("W", `${WIDGET}/`, [], "M") } });
    const send = cdp.wc.debugger.sendCommand.getMockImplementation();
    cdp.wc.debugger.sendCommand.mockImplementation((method, params, sid) =>
      method === "Page.getFrameTree" && sid === "s1" ? Promise.reject(new Error("Target crashed")) : send(method, params, sid)
    );
    await expect(cdp.shownUnapprovedSites([PAGE])).rejects.toThrow(/Target crashed/);
  });

  test("events from frame sessions never land in the tab's own logs", async () => {
    const wc = new (require("electron").WebContentsView)().webContents;
    const cdp = new TabCdp(wc, quiet);
    await cdp.ready;
    expect(wc.debugger.sendCommand).toHaveBeenCalledWith("Target.setAutoAttach", expect.objectContaining({ autoAttach: true, flatten: true }));
    wc.debugger.emit("message", {}, "Runtime.consoleAPICalled", { type: "error", args: [{ type: "string", value: "from a frame" }] }, "s9");
    expect(cdp.logs({ kind: "console", afterSeq: 0, errorsOnly: false, pattern: null, limit: 50 }).entries).toEqual([]);
  });
});

describe("the terminal op", () => {
  const requests = fixture("requests.json");

  /** The handlers with a fake host (which chat the window shows) and fake terminals. */
  function terminalHandlers({ shown = "chat-1", terminals = undefined } = {}) {
    const host = {
      attachSession: (id) => (id === shown ? { status: "attached", tabId: null, paneVisible: false } : { status: "not_in_desktop" }),
      requireSession: (id) => {
        if (id !== shown) throw new BridgeError("not_in_desktop", "The user switched GAIA desktop to another chat.");
      },
    };
    const calls = [];
    const fake = terminals ?? {
      status: (id) => ({ enabled: true, liveRun: null, id }),
      run: (id, spec) => (calls.push(["run", id, spec]), { runId: "t9" }),
      read: async (id, runId, waitMs) => (calls.push(["read", id, runId, waitMs]), { output: "", exitCode: 0, running: false, stopped: false, lastLine: "" }),
      input: (id, runId, data) => (calls.push(["input", id, runId, data]), { typed: true }),
      stop: async (id, runId) => (calls.push(["stop", id, runId]), { output: "", exitCode: null, running: false, stopped: true, lastLine: "" }),
      reveal: (id) => (calls.push(["reveal", id]), { revealed: true }),
    };
    const handlers = createHandlers({ getHost: () => host, devServers: { list: () => [] }, appVersion: "x", getTerminals: () => fake });
    const call = (key, over = {}) => handlers.terminal(parseRequest("terminal", { ...requests[key], ...over }).req);
    return { handlers, calls, call };
  }

  test("status says whether this chat is the one open in the window", async () => {
    const { call } = terminalHandlers();
    await expect(call("terminal_status")).resolves.toMatchObject({ enabled: true, attached: true });
    await expect(call("terminal_status", { sessionId: "chat-2" })).resolves.toMatchObject({ attached: false });
  });

  test("a chat starts a command only while it is the chat open in the window", async () => {
    const { call, calls } = terminalHandlers({ shown: "chat-2" });
    await expect(call("terminal_run")).rejects.toMatchObject({ code: "not_in_desktop" });
    expect(calls).toEqual([]);
  });

  test("it follows the command it started after the user switched chats", async () => {
    const { call, calls } = terminalHandlers({ shown: "chat-2" });
    await call("terminal_read");
    await call("terminal_input");
    await call("terminal_stop");
    expect(calls.map((c) => c[0])).toEqual(["read", "input", "stop"]);
  });

  test("passes on exactly the spec the agent sent", async () => {
    const { call, calls } = terminalHandlers();
    await expect(call("terminal_run")).resolves.toEqual({ runId: "t9" });
    expect(calls).toEqual([["run", "chat-1", requests.terminal_run.spec]]);
  });

  test("the terminal's own refusals keep their codes; anything else is internal", async () => {
    const refusing = (code) => ({ status: () => ({}), run: () => { throw Object.assign(new Error(`no: ${code}`), { code }); } });
    for (const code of ["terminal_busy", "terminal_off", "no_such_run", "person_only", "secret_prompt", "bad_request"]) {
      const { call } = terminalHandlers({ terminals: refusing(code) });
      await expect(call("terminal_run")).rejects.toMatchObject({ code, message: `no: ${code}` });
    }
    const { call } = terminalHandlers({ terminals: refusing("EPERM") });
    await expect(call("terminal_run")).rejects.toThrow("no: EPERM");
    await expect(call("terminal_run")).rejects.not.toBeInstanceOf(BridgeError);
  });

  test("a desktop app with no terminal says so", async () => {
    const handlers = createHandlers({ getHost: () => null, devServers: { list: () => [] }, appVersion: "x" });
    await expect(handlers.terminal(parseRequest("terminal", requests.terminal_status).req)).rejects.toMatchObject({ code: "terminal_off" });
  });

  test.each([
    [{ op: "remove" }, /"op" must be one of status, run, read, input, stop, reveal/],
    [{ op: "read", runId: "t1", waitMs: 60000 }, /"waitMs"/],
    [{ op: "read", runId: 3, waitMs: 1 }, /"runId"/],
    [{ op: "input", runId: "t1", data: "y".repeat(2002) }, /"data"/],
    [{ op: "input", runId: "t1" }, /"data"/],
    [{ op: "run", spec: null }, /"spec" must be an object/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, args: [1] } }, /"args"/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, args: Array(257).fill("a") } }, /"args"/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, env: { "BAD NAME": "x" } } }, /"env" entry/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, env: { A: 1 } } }, /"env" entry/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, pathPrepend: "C:/x" } }, /"pathPrepend"/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, pathAbsoluteOnly: "yes" } }, /"pathAbsoluteOnly"/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, timeoutSeconds: Infinity } }, /"timeoutSeconds"/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, timeoutSeconds: "300" } }, /"timeoutSeconds"/],
    [{ op: "run", spec: { ...requests.terminal_run.spec, display: undefined } }, /"display"/],
  ])("a bad terminal body names what is wrong (%#)", (over, message) => {
    expect(() => parseRequest("terminal", { sessionId: "chat-1", ...over })).toThrow(message);
  });

  test("a terminal call from a web page, without the token, or for another host is refused before any handler", async () => {
    const run = jest.fn();
    const ctx = await running({ terminal: run });
    const body = requests.terminal_run;
    expect((await post(ctx.bridge.port, "terminal", body)).status).toBe(401);
    expect((await post(ctx.bridge.port, "terminal", body, { ...ctx.auth, origin: "https://evil.example" })).status).toBe(403);
    expect((await post(ctx.bridge.port, "terminal", body, { ...ctx.auth, host: "evil.example" })).status).toBe(403);
    expect(run).not.toHaveBeenCalled();
    await ctx.bridge.close();
  });
});
