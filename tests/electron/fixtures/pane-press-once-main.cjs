// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The agent pressing the same button again in the real browser pane, on shops
// that answer in different ways. The shop counts what it got. Driven by
// tests/electron/pane-press-once-electron.test.mjs.

const http = require("http");
const path = require("path");
const { app, BrowserWindow, screen, session } = require("electron");

const PANE = path.join(__dirname, "..", "..", "..", "src", "gaia", "apps", "webui", "services", "browser-pane");
const { PaneHost, PANE_PARTITION } = require(path.join(PANE, "pane-host.cjs"));

const SEND = "fetch('/order' + location.search, { method: 'POST', body: new URLSearchParams(new FormData(f)) })";
const BY_SCRIPT = `f.onsubmit = async (e) => { e.preventDefault(); const r = await ${SEND}; m.textContent = r.ok ? 'Ordered ' + await r.text() : ''; };`;
const SCRIPTS = {
  slow: BY_SCRIPT,
  never: BY_SCRIPT,
  placing: `f.onsubmit = (e) => { e.preventDefault(); m.textContent = 'Placing your order'; ${SEND}; };`,
  banner: `f.onsubmit = (e) => { e.preventDefault(); document.body.prepend(Object.assign(document.createElement('form'), { textContent: 'Placing your order' })); ${SEND}; };`,
  elsewhere: `f.onsubmit = (e) => { e.preventDefault(); fetch('http://localhost:' + location.port + '/order?how=silent', { method: 'POST', mode: 'no-cors', body: 'one coffee' }); };`,
  silent: `f.onsubmit = (e) => { e.preventDefault(); ${SEND}; };`,
  error: BY_SCRIPT,
  replace: "",
  newtab: "f.target = '_blank';",
  stranger: `f.onsubmit = (e) => { e.preventDefault(); ${SEND}; window.open('http://localhost:' + location.port + '/thanks'); };`,
  busy: "const poll = () => { navigator.sendBeacon('/seen', 'x'); fetch('/seen', { method: 'POST', body: 'still here' }); }; const start = () => { poll(); setInterval(poll, 400); };",
  frozen: `f.onsubmit = (e) => { e.preventDefault(); ${SEND}; }; const freeze = () => setTimeout(() => { for (const end = Date.now() + 7000; Date.now() < end; ); }, 50);`,
};
const page = (how) => `<!doctype html><title>Shop</title><form id="f" method="post" action="/order?how=${how}">
<input id="i" name="name" value="Ada"><button id="b">Place order</button></form>
<button id="plus" onclick="fetch('/cart', { method: 'POST', body: '+1' }).then((r) => r.text()).then((t) => { n.textContent = t; })">+</button>
<b id="n">0</b><button id="idle">Nothing</button><p id="m"></p><script>${SCRIPTS[how]}</script>`;

app.setPath("userData", process.env.USER_DATA);
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

app.whenReady().then(async () => {
  let orders = 0;
  let cart = 0;
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, "http://shop");
    const how = url.searchParams.get("how");
    res.setHeader("Content-Type", "text/html");
    if (url.pathname === "/cart") return res.end(String((cart += 1)));
    if (url.pathname === "/seen") return res.writeHead(204).end();
    if (url.pathname === "/thanks") return res.end("<title>Thanks</title>Thank you");
    if (url.pathname !== "/order") return res.end(page(how));
    orders += 1;
    if (["never", "placing", "banner"].includes(how)) return undefined;
    if (how === "slow") await wait(3000);
    if (how === "error" && orders === 1) return res.writeHead(500).end("Try again");
    if (how === "replace") return res.writeHead(303, { Location: "/thanks" }).end();
    return res.end(`#${orders}`);
  });
  await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
  const site = `http://127.0.0.1:${server.address().port}`;
  // Off every screen, except in CI.
  const at = process.env.CI ? 40 : -32000;
  const win = new BrowserWindow({ show: false, x: at, y: at, width: 600, height: 450, focusable: false, skipTaskbar: true });
  const b = win.getBounds();
  if (!process.env.CI && screen.getAllDisplays().some(({ bounds: d }) => b.x < d.x + d.width && b.x + b.width > d.x && b.y < d.y + d.height && b.y + b.height > d.y)) {
    throw new Error("The test window would show on a screen.");
  }
  const host = new PaneHost({
    window: win,
    session: session.fromPartition(PANE_PARTITION),
    publish: () => {},
    blockedPorts: () => [],
    recentStore: { load: () => new Map(), save: () => {} },
    goneChats: new Set(),
    onToggleRequest: () => {},
    onShowRequest: () => {},
    openExternal: () => {},
    onPicked: () => {},
  });
  win.showInactive();
  host.setBounds({ x: 50, y: 20, width: 500, height: 380 });
  host.setView("chat", true);

  const results = {};
  const act = async (action, selector) => {
    const at = Date.now();
    const got = await host.agentAct("chat", null, action, { frameId: null, selector }, [site]).then(
      (r) => ({ after: (r.after || []).join(" "), pressed: r.pressed || [], unapproved: r.openedUnapproved === true }),
      (err) => ({ refused: err.code, message: err.message })
    );
    return { ...got, ms: Date.now() - at };
  };
  const press = (selector = "#b") => act({ kind: "click" }, selector);
  const enter = () => act({ kind: "press", key: "Enter" }, "#i");
  const type = (text) => act({ kind: "fill", text, pressEnter: true }, "#i");
  const open = (how) => host.agentNavigate("chat", null, `${site}/?how=${how}`, [site]);
  const shop = async (name, how, steps) => {
    host.endTurn("chat");
    orders = 0;
    cart = 0;
    await host.agentOpen("chat", `${site}/?how=${how}`, [site]);
    const got = [];
    for (const step of steps) got.push(await step());
    results[name] = { orders, cart, got };
  };
  const run = (code) => host.chatTabs("chat").at(-1).view.webContents.executeJavaScript(`${code}; 1`);
  const read = async () => (await host.agentEvaluate("chat", null, "() => 1", [], "main", [site])).pressed;

  await shop("slow", "slow", [press, press]);
  await shop("never", "never", [press, press, read]);
  await shop("placing", "placing", [press, press]);
  await shop("banner", "banner", [press, press]);
  await shop("elsewhere", "elsewhere", [press, press]);
  await shop("silent", "silent", [press, press]);
  await shop("newtab", "newtab", [press, async () => host.agentSelect("chat", host.chatTabs("chat").at(-2).state.id), press]);
  await shop("stranger", "stranger", [press]);
  await shop("replace", "replace", [press, () => open("replace"), press]);
  await shop("error", "error", [press, press]);
  await shop("enterAfterClick", "silent", [press, enter]);
  await shop("typeAfterClick", "silent", [press, () => type("Ada")]);
  await shop("clickAfterEnter", "silent", [enter, press]);
  await shop("changed", "silent", [press, () => type("Grace")]);
  await shop("nextMessage", "silent", [press, async () => host.endTurn("chat"), press]);
  await shop("plus", "silent", [() => press("#plus"), () => press("#plus"), () => press("#plus")]);
  await shop("busy", "busy", [() => run("start()"), () => wait(200), () => press("#idle"), () => press("#idle"), () => press("#idle")]);
  await shop("frozen", "frozen", [press, () => run("freeze()"), () => wait(300), press]);
  console.log(`FIXTURE ${JSON.stringify(results)}`);
  app.exit(0);
}).catch((err) => {
  console.error(err);
  app.exit(1);
});
