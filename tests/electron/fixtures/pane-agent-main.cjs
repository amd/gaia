// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The real gaiacpp (GAIACPP) working in the real browser pane, with a model
// that calls the tools the test asks for. Driven by
// tests/electron/pane-agent-electron.test.mjs.

const { randomUUID } = require("crypto");
const fs = require("fs");
const http = require("http");
const path = require("path");
const { spawn } = require("child_process");
const { app, BrowserWindow, ipcMain, screen, session, shell } = require("electron");

const PANE = path.join(__dirname, "..", "..", "..", "src", "gaia", "apps", "webui", "services", "browser-pane");
const { createBrowserPaneService, PANE_PARTITION } = require(path.join(PANE, "ipc.cjs"));
const { createHandlers, startBridge } = require(path.join(PANE, "bridge-server.cjs"));

const HOME = process.env.HOME;
const TOKEN = "pane-agent-test";
const SESSION = "chat-pane-agent";

app.setPath("userData", process.env.USER_DATA);

const listen = async (handler) => {
  const server = http.createServer(handler);
  await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
  return server.address().port;
};

/** One model turn after another: each queued tool call, then an answer. */
const calls = [];
function model(req, res) {
  let body = "";
  req.on("data", (chunk) => (body += chunk));
  req.on("end", () => {
    const json = (value) => res.setHeader("Content-Type", "application/json").end(JSON.stringify(value));
    if (req.url.endsWith("/health")) {
      const loaded = { model_name: "test", type: "llm", recipe: "llamacpp", recipe_options: { ctx_size: 65536 } };
      return json({ status: "ok", model_loaded: "test", all_models_loaded: [loaded] });
    }
    if (req.url.includes("/models")) return json({ data: [{ id: "test", labels: ["chat", "tool-calling"] }] });
    if (!req.url.endsWith("/chat/completions")) return json({ status: "ok" });
    const next = calls.shift();
    const message = { role: "assistant", content: next ? null : "Done." };
    if (next) {
      const fn = { name: next[0], arguments: JSON.stringify(next[1]) };
      message.tool_calls = [{ index: 0, id: `c${calls.length}`, type: "function", function: fn }];
    }
    if (!JSON.parse(body).stream) return json({ choices: [{ index: 0, message, finish_reason: "stop" }] });
    const chunk = { object: "chat.completion.chunk", choices: [{ index: 0, delta: message, finish_reason: "stop" }] };
    res.setHeader("Content-Type", "text/event-stream").end(`data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`);
  });
}

app.whenReady().then(async () => {
  const gaiaPort = await listen((_req, res) => res.end("GAIA's own service"));
  const sitePort = await listen((_req, res) =>
    res.setHeader("Content-Type", "text/html").end(
      `<title>Site</title><p>hello</p><a href="http://127.0.0.1:${gaiaPort}/">Admin</a>
       <select aria-label="Drink"><option>Espresso<option>Flat white${"<option>Tea".repeat(300)}</select>
       <div role="option" aria-selected="true">Oat milk</div><div role="option" aria-selected="false">No milk</div>
       <div role="radio" aria-checked="true">Large</div>`
    )
  );
  // GAIA gets to its order pages before their text does: one is slow, one never finishes, one is filled in by script.
  const strangerPort = await listen((req, res) => {
    res.setHeader("Content-Type", "text/html").write("<!doctype html>");
    const words = `secret words for ${req.url}`;
    if (req.url === "/order-42") return;
    if (req.url === "/order-43") res.end(`<div id="app"></div><script>setTimeout(() => { app.textContent = "${words}"; }, 2000)</script>`);
    else setTimeout(() => res.end(`<title>secret</title>${words}`), req.url === "/order-41" ? 4000 : 0);
  });
  // Each button orders once, then the page does something GAIA wasn't approved for or can't read.
  const stranger = `http://127.0.0.1:${strangerPort}/`;
  const then = {
    Popup: `window.open('${stranger}order-41')`,
    Leave: `location.href = '${stranger}'`,
    Late: `setTimeout(() => { location.href = '${stranger}'; }, 450)`,
    Close: "window.close()",
    Ask: "confirm('Really?')",
  };
  const more = { Endless: `window.open('${stranger}order-42')`, Script: `window.open('${stranger}order-43')` };
  let orders = 0;
  const shopPort = await listen((req, res) => {
    if (req.url === "/order") orders += 1;
    const buttons = Object.entries({ ...then, ...more }).map(([name, js]) => `<button onclick="order(); ${js}">${name}</button>`);
    res.setHeader("Content-Type", "text/html").end(
      `<title>Shop</title><script>const order = () => navigator.sendBeacon("/order");</script>${buttons.join("")}`
    );
  });
  // Each control that can't be undone says so on the page, one way or another.
  const riskyPort = await listen((req, res) => {
    const did = "onclick=\"p.textContent += ' did:' + this.id\"";
    const links = Array.from({ length: 130 }, (_, i) => `<a href="/${i}">Item ${i}</a> `).join("");
    let n = 0;
    if (req.url === "/many") return res.setHeader("Content-Type", "text/html").end(`<input aria-label="Promo">${links}<svg width="50" height="20"><a href="/chart"><text y="15">Chart</text></a></svg><button>Place order</button>`);
    // More than the page script even looks through.
    if (req.url === "/huge") return res.setHeader("Content-Type", "text/html").end(`<input aria-label="Voucher">${links.repeat(11).replace(/Item/g, () => `Item ${n++}`)}<button>Place order</button>`);
    // Nothing here can't be undone: what sits past the list's end is only what the user typed.
    if (req.url === "/typed") return res.setHeader("Content-Type", "text/html").end(`<input aria-label="Quiet"><input aria-label="Reason to delete">${links}<input type="password" value="delete everything"><textarea>place order</textarea><div contenteditable>place order</div><button>Sort order</button>`);
    if (req.url === "/pay") return res.setHeader("Content-Type", "text/html").end(`<input aria-label="Tip"><button>Pay</button>`);
    return res.setHeader("Content-Type", "text/html").end(
      `<meta charset="utf-8"><title>Account</title><p id="p"></p><button id="safe" ${did}>Show more</button>
       <button id="aslink" role="link" ${did}>Submit</button><a id="hash" href="#!" ${did}>Send</a>
       <button id="hidden" aria-label="Continue" ${did}>Delete account</button>
       <button id="other" ${did}>Konto l\u00f6schen</button><a href="/gone">Delete my profile</a>
       <form onsubmit="p.textContent += ' ordered'; return false"><input aria-label="Coupon"><button>Place order</button></form>`
    );
  });
  let slowVisits = 0;
  const slowPort = await listen((_req, res) => {
    slowVisits++;
    setTimeout(() => res.setHeader("Content-Type", "text/html").end("<title>Slow</title>here at last"), 12_000);
  });
  const unsavedPort = await listen((req, res) =>
    res.setHeader("Content-Type", "text/html").end(
      req.url === "/form"
        ? `<!doctype html><title>Form</title><input aria-label="Draft" oninput="onbeforeunload = (e) => e.preventDefault()"><a href="/next">Next</a>`
        : req.url === "/stuck" // freezes by itself each time it is loaded again
        ? `<!doctype html><title>Stuck</title>Works once<script>if (sessionStorage.seen) setTimeout(() => { for (;;); }, 100); sessionStorage.seen = 1;</script>`
        : `<!doctype html><title>${req.url}</title><p>This is ${req.url}</p>`
    )
  );
  // Far more text than one read holds: in the page, in a box that scrolls, and in one piece of text.
  const longPort = await listen((req, res) => {
    const lines = Array.from({ length: 300 }, (_, i) => `Line ${i + 1} of the story goes on for a while.`);
    const pinned = `<div style="position:fixed;top:0;height:20px">Saved just now</div><p style="display:none">hidden words</p>`;
    const story = lines.map((line) => `<p>${line.replace("story", "st<b>ory</b>")}</p>`).join("");
    const body = {
      "/box": `<style>html, body { margin: 0; height: 100%; overflow: hidden }</style><div style="height:100%;overflow:auto">${story}</div>`,
      "/app": `<div style="position:fixed;inset:0;display:flex"><div style="width:200px;overflow:auto">${`<p style="font-size:5px;margin:0">Folder ${"named ".repeat(12)}</p>`.repeat(900)}</div><div style="flex:1;overflow:auto">${story}</div></div>`,
      "/indented": lines.map((line) => `<p>\n${" ".repeat(40)}${line}\n${" ".repeat(36)}</p>`).join("\n"),
      "/menu": `${story}<nav id="menu" style="position:fixed;top:0;right:0;width:200px;height:100%;overflow:auto">${"<p>Menu entry</p>".repeat(900)}</nav><script>menu.scrollTop = 500</script>`,
      "/one": `<pre>${lines.join("\n")}</pre>`,
    }[req.url] || pinned + story;
    res.setHeader("Content-Type", "text/html").end(`<!doctype html><title>Story</title>${body}`);
  });
  // 200 products, each with the same button, and more links below them than the list holds.
  const storePort = await listen((_req, res) => {
    const rows = Array.from({ length: 200 }, (_, i) => `<li>Product ${i + 1} <div><b>$${i + 1}</b><button onclick="cart.textContent += ' got-${i + 1}'">Add to cart</button></div></li>`);
    res.setHeader("Content-Type", "text/html").end(
      `<!doctype html><title>Store</title><p id="cart" style="position:fixed;top:0;right:0">Cart:</p><ul>${rows.join("")}</ul><a href="/help">Help</a>${Array.from({ length: 150 }, (_, i) => ` <a href="/about/${i}">About ${i}</a>`).join("")}`
    );
  });
  // Headings and buttons side by side, a numbered choice, and a quantity far below more boxes than the list holds.
  const flatPort = await listen((req, res) => {
    const table = (who, at) => `<table>${Array.from({ length: 12 }, (_, i) => `<tr><td>${who} order ${i + 1}, paid in full by card</td><td>${i + 1 === at ? "<button>Refund</button>" : ""}</td></tr>`).join("")}</table>`;
    if (req.url === "/unsure") return res.setHeader("Content-Type", "text/html").end(
      `<!doctype html><title>Unsure</title><div><button>Delete</button> File A <button>Delete</button> File B</div>
       <form><input type="checkbox"> Tea<br><input type="checkbox"> Coffee</form><div>Milk <input type="radio"> Sugar <input type="radio"></div>
       <div><h3>Icon</h3><svg width="9" height="9"><rect width="9" height="9"/></svg><button>Go</button><h3>Plain</h3><button>Go</button></div>
       <div><h2>Files</h2><button>Remove</button><h3>Item A</h3><button>Remove</button><p>Old</p><h3>Item B</h3></div>
       ${["X", "Y"].map((it) => `<div><h3>First ${it}</h3><p>${"Some words. ".repeat(12)}</p><button>Erase</button><h3>Second ${it}</h3></div>`).join("")}
       ${["Lamp", "Chair"].map((it) => `<div><h4>${it}</h4><p>${"Made to last. ".repeat(12)}</p><div><b>$5</b> <button>Add</button></div></div>`).join("")}
       ${table("Ann", 9)}${table("Bob", 4)}`
    );
    const boxes = Array.from({ length: 150 }, (_, i) => `<p><input aria-label="Box ${i}"></p>`).join("");
    res.setHeader("Content-Type", "text/html").end(
      `<!doctype html><title>Flat</title><h3>Exercise one</h3><p>Sum</p><button>Solution</button><h3>Exercise two</h3><p>Sort</p><button>Solution</button>
       <ul><li role="option" value="3">Three</li></ul>${boxes}<input id="qty" aria-label="Quantity" value="0"><button onclick="qty.value++">More</button>`
    );
  });
  // One frame from the page's own site and one from another, which nothing else here opens.
  const cardPort = await listen((_req, res) => res.setHeader("Content-Type", "text/html").end("card number, please"));
  const framesPort = await listen((req, res) => {
    const frames = `<title>Shop front</title>Welcome<iframe src="/inner"></iframe><iframe src="http://127.0.0.1:${cardPort}/"></iframe>`;
    const inner = `<p id="p">Booking open</p><button onclick="p.textContent = 'Booking confirmed'">Book</button>`;
    res.setHeader("Content-Type", "text/html").end(req.url === "/inner" ? inner : frames);
  });
  const modelPort = await listen(model);

  // Drawn, so pages behave as they do in the app, but off every screen (except in CI) and never focused.
  const at = process.env.CI ? 40 : -32000;
  const win = new BrowserWindow({ show: false, x: at, y: at, width: 900, height: 700, focusable: false, skipTaskbar: true });
  const b = win.getBounds();
  const onScreen = screen.getAllDisplays().some(({ bounds: d }) =>
    b.x < d.x + d.width && b.x + b.width > d.x && b.y < d.y + d.height && b.y + b.height > d.y);
  if (onScreen && !process.env.CI) throw new Error("The test window would show on this screen, so it was not opened.");
  const devServers = { list: () => [] };
  const pane = createBrowserPaneService({
    ipcMain, session: session.fromPartition(PANE_PARTITION), shell, userDataDir: app.getPath("userData"),
    savePathFor: (name) => path.join(HOME, name), blockedPorts: () => [gaiaPort], devServers,
  });
  pane.attach(win);
  win.showInactive();
  pane.getHost().setBounds({ x: 0, y: 0, width: 900, height: 700 });
  pane.getHost().setView(SESSION, true);
  const discoveryFile = path.join(HOME, "pane.json");
  await startBridge({
    discoveryFile,
    handlers: createHandlers({ getHost: () => pane.getHost(), devServers, appVersion: "0.0.0" }),
  });

  const port = await new Promise((free) => {
    const probe = http.createServer().listen(0, "127.0.0.1", () => {
      const { port: found } = probe.address();
      probe.close(() => free(found));
    });
  });
  const args = ["--host", "127.0.0.1", "--port", String(port), "--base-url", `http://127.0.0.1:${modelPort}/api/v1`, "-m", "test"];
  const log = fs.openSync(path.join(HOME, "gaiacpp.log"), "w");
  const agent = spawn(process.env.GAIACPP, args, {
    // With GAIA_DAEMON_PID the agent ends itself if this process is killed.
    env: { ...process.env, GAIA_GAIA_SIDECAR_TOKEN: TOKEN, GAIA_BROWSER_PANE_DISCOVERY: discoveryFile, GAIA_DAEMON_PID: String(process.pid) },
    stdio: ["ignore", log, log], windowsHide: true,
  });
  process.on("exit", () => agent.kill());
  const sidecar = `http://127.0.0.1:${port}`;
  const post = (route, body) =>
    fetch(sidecar + route, {
      method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${TOKEN}` },
    });
  for (let i = 0; !(await fetch(`${sidecar}/health`).then((r) => r.ok, () => false)); i += 1) {
    if (i > 150) throw new Error("gaiacpp did not start");
    await new Promise((done) => setTimeout(done, 200));
  }

  /** Run `queued` in one turn, allowing each approval. Returns what was asked and what the tools said. */
  let chat = SESSION;
  let always = false;
  async function turn(...queued) {
    calls.push(...queued);
    const res = await post("/v1/gaia/query", {
      run_id: randomUUID(), query: "Go on.", context: [], session_id: chat, working_directory: process.env.FOLDER,
      allowed_paths: [process.env.FOLDER], model: "test",
    });
    if (!res.ok) throw new Error(`gaiacpp answered ${res.status}: ${await res.text()}`);
    const asked = [];
    const said = [];
    let rest = "";
    for await (const chunk of res.body.pipeThrough(new TextDecoderStream())) {
      const lines = (rest + chunk).split("\n");
      rest = lines.pop();
      for (const line of lines) {
        if (!line.startsWith("data: {")) continue;
        const event = JSON.parse(line.slice(6));
        if (event.type === "tool_result") said.push(JSON.stringify(event.data));
        if (event.type !== "needs_confirmation") continue;
        asked.push(event.summary);
        await post(`/v1/gaia/query/${event.run_id}/tool_decision`, { decision: always ? "always" : "allow", confirm_id: event.confirm_id });
      }
    }
    return { asked, said };
  }
  const own = `http://127.0.0.1:${gaiaPort}/`;
  const refused = {};
  refused.open = await turn(["browser_open", { url: own }]);
  refused.browse = await turn(["browser_browse", { goal: "read it", start_url: own }]);
  refused.login = await turn(["browser_wait_for_login", { reason: "sign in", url: own }]);
  refused.batch = await turn(["browser_batch", { steps: [{ tool: "open", args: { url: own } }] }]);
  const opened = await turn(["browser_open", { url: `http://127.0.0.1:${sitePort}/` }]);
  const ref = (opened.said.join().match(/g\d+e\d+/) || [])[0];
  refused.click = await turn(["browser_click", { ref }]);
  const [, drink] = /(g\d+e\d+)\W+select/.exec((await turn(["browser_snapshot", {}])).said.join()) || [];
  const chosen = await turn(["browser_type", { ref: drink, text: "Flat white" }]);
  const acted = {};
  for (const name of Object.keys(then)) {
    orders = 0;
    const shop = await turn(["browser_open", { url: `http://127.0.0.1:${shopPort}/?${name}` }]);
    const [, button] = new RegExp(`(g\\d+e\\d+)\\W+button\\W+${name}`).exec(shop.said.join()) || [];
    if (!button) throw new Error(`${name}: no button in ${shop.said}`);
    const { said } = await turn(["browser_click", { ref: button }]);
    await new Promise((done) => setTimeout(done, 300));
    const { url, active } = pane.getHost().listTabs(SESSION).tabs.map((t) => ({ url: t.url, active: t.active })).find((t) => t.active) || {};
    acted[name] = { orders, said: said.join(), url, active };
  }
  // What the result says to do reads the tab the click opened, once the user allows it.
  chat = "chat-pane-follow";
  pane.getHost().setView(chat, true);
  const followed = {};
  for (const name of ["Popup", "Endless", "Script"]) {
    const shop = await turn(["browser_open", { url: `http://127.0.0.1:${shopPort}/?follow=${name}` }]);
    const [, button] = new RegExp(`(g\\d+e\\d+)\\W+button\\W+${name}`).exec(shop.said.join()) || [];
    const { said } = await turn(["browser_click", { ref: button }]);
    const [, tab] = /new tab \((tab-\d+)\)/.exec(said.join()) || [];
    followed[name] = await turn(["browser_tabs", { switch_to: tab }], ["browser_snapshot", {}]);
  }
  // With the site always allowed, only what can't be undone asks.
  const risky = {};
  always = true;
  risky.site = (await turn(["browser_open", { url: `http://127.0.0.1:${riskyPort}/` }])).asked;
  always = false;
  for (const name of ["Show more", "Submit", "Send", "Continue", "Konto l\u00f6schen", "Delete my profile", "Coupon", "Promo", "Voucher", "Quiet", "Tip"]) {
    const page = await turn(["browser_open", { url: `http://127.0.0.1:${riskyPort}/${{ Promo: "many", Voucher: "huge", Quiet: "typed", Tip: "pay" }[name] || ""}` }], ["browser_snapshot", {}]);
    const [, at] = new RegExp(`(g\\d+e\\d+)\\W+(?:button|link|textbox)\\W+${name}`).exec(page.said.at(-1)) || [];
    const step = /Coupon|Promo|Voucher|Quiet|Tip/.test(name) ? ["browser_type", { ref: at, text: name === "Tip" ? "" : "TEN", press_enter: true }] : ["browser_click", { ref: at }];
    const batch = await turn(["browser_batch", { steps: [{ tool: step[0].slice(8), args: step[1] }] }]);
    risky[name] = { asked: (await turn(step)).asked, batch: batch.said.join() };
  }

  // A new tab has no page to leave, so a slow first answer is only slow.
  const slow = (await turn(["browser_open", { url: `http://127.0.0.1:${slowPort}/` }], ["browser_snapshot", {}])).said.at(-1);
  const long = {};
  for (const name of ["page", "box", "app", "one", "indented", "menu"]) {
    const top = await turn(["browser_open", { url: `http://127.0.0.1:${longPort}/${name}` }]);
    const down = await turn(["browser_scroll", { pages: 5 }]);
    const end = await turn(...Array(8).fill(["browser_scroll", { pages: 7 }]));
    const up = await turn(...Array(9).fill(["browser_scroll", { direction: "up", pages: 7 }]));
    long[name] = { top: top.said.join(), down: down.said.join(), end: end.said.at(-1), up: up.said.at(-1) };
  }
  const store = { page: (await turn(["browser_open", { url: `http://127.0.0.1:${storePort}/` }])).said.join() };
  const add = (page, product) => new RegExp(`(g\\d+e\\d+)\\W+button\\W+Add to cart\\W+in\\W+Product ${product} `).exec(page)?.[1];
  store.sixth = (await turn(["browser_click", { ref: add(store.page, 6) }])).said.join();
  store.end = (await turn(["browser_scroll", { pages: 7 }], ["browser_scroll", { pages: 7 }])).said.at(-1);
  store.last = (await turn(["browser_click", { ref: add(store.end, 200) }])).said.join();
  store.cart = await pane.getHost().shownTab().view.webContents.executeJavaScript("cart.textContent");
  const flat = { page: (await turn(["browser_open", { url: `http://127.0.0.1:${flatPort}/` }])).said.join() };
  flat.unsure = (await turn(["browser_open", { url: `http://127.0.0.1:${flatPort}/unsure` }])).said.join();
  await turn(["browser_open", { url: `http://127.0.0.1:${flatPort}/` }]);
  flat.end = (await turn(["browser_scroll", { pages: 9 }], ["browser_scroll", { pages: 9 }])).said.at(-1);
  for (let i = 0; i < 4; i++) {
    const [, more] = /(g\d+e\d+)\W+button\W+More\W/.exec(flat.end) || [];
    flat.end = (await turn(["browser_click", { ref: more }], ["browser_snapshot", {}])).said.at(-1);
  }
  flat.quantity = await pane.getHost().shownTab().view.webContents.executeJavaScript("qty.value");
  const framed = {};
  framed.opened = await turn(["browser_open", { url: `http://127.0.0.1:${framesPort}/` }]);
  const [, book] = /(f\d+g\d+e\d+)\W+button\W+Book/.exec(framed.opened.said.join()) || [];
  framed.clicked = await turn(["browser_click", { ref: book }]);
  framed.found = await turn(["browser_find", { text: "confirmed" }]);
  framed.approved = await turn(["browser_snapshot", { frame_site: `http://127.0.0.1:${cardPort}` }]);

  // A page stuck in a script still lets the next one open, and that one works.
  chat = "chat-pane-frozen";
  pane.getHost().setView(chat, true);
  await turn(["browser_open", { url: `http://127.0.0.1:${shopPort}/?Keep` }]);
  await pane.getHost().shownTab().view.webContents.executeJavaScript("setTimeout(() => { for (;;); }); 0");
  orders = 0;
  // Through the pane: gaiacpp would open this first address in a new tab.
  await pane.getHost().agentNavigate(chat, null, `http://127.0.0.1:${shopPort}/?Jump`, [`http://127.0.0.1:${shopPort}`]);
  const after = await turn(["browser_snapshot", {}]);
  const jump = /(g\d+e\d+)\W+button\W+Late/.exec(after.said.join());
  if (jump) await turn(["browser_click", { ref: jump[1] }]);
  const frozen = { said: after.said.join(), orders };
  // The same address again, with text typed in a form that warns before it is left: kept while the page answers.
  const formUrl = `http://127.0.0.1:${unsavedPort}/form`;
  const page = () => pane.getHost().shownTab().view.webContents;
  const freeze = () => page().executeJavaScript("setTimeout(() => { for (;;); }); 0");
  const draftText = () => page().executeJavaScript("document.querySelector('input').value");
  const writeDraft = async (said) => turn(["browser_type", { ref: /(g\d+e\d+)\W+\w+\W+Draft/.exec(said)[1], text: "Pat" }]);
  chat = "chat-pane-reopen";
  pane.getHost().setView(chat, true);
  // The second address opens in GAIA's own tab, which the form then follows.
  for (const at of ["first", "second"]) await turn(["browser_open", { url: `http://127.0.0.1:${unsavedPort}/${at}` }]);
  await writeDraft((await turn(["browser_open", { url: formUrl }])).said.join());
  const reopened = { alive: (await turn(["browser_open", { url: formUrl }])).said.join(), kept: await draftText() };
  await freeze();
  reopened.read = (await turn(["browser_snapshot", {}])).said.join();
  reopened.same = (await turn(["browser_open", { url: formUrl }])).said.join();
  reopened.cleared = await draftText();
  // Reload and Back, as the user presses them.
  for (const [action, path] of [["reload", "/form"], ["back", "/second"]]) {
    await writeDraft((await turn(["browser_open", { url: formUrl }])).said.join());
    await freeze();
    const loaded = new Promise((done) => page().once("did-navigate", (_event, url) => done(url)));
    pane.getHost().history(pane.getHost().shownTab().state.id, action);
    const landed = await Promise.race([loaded, new Promise((done) => setTimeout(done, 20_000, "nowhere"))]);
    reopened[action] = landed.endsWith(path) && (await page().executeJavaScript("document.body.innerText + location.pathname"));
  }
  // Back from a frozen page that doesn't warn before it is left, as the user and as GAIA.
  const visit = (path) => turn(["browser_open", { url: `http://127.0.0.1:${unsavedPort}/${path}` }]);
  await visit("third");
  await freeze();
  const shown = new Promise((done) => page().once("did-navigate", (_event, url) => done(url)));
  pane.getHost().history(pane.getHost().shownTab().state.id, "back");
  await Promise.race([shown, new Promise((done) => setTimeout(done, 20_000))]);
  reopened.plainBack = await Promise.race([page().executeJavaScript("document.body.innerText"), new Promise((done) => setTimeout(done, 3_000, "no answer"))]);
  await visit("fourth");
  await freeze();
  reopened.agentBack = (await turn(["browser_back", {}])).said.join();
  // A page that freezes again after its reload: said once, with no third try suggested.
  await visit("stuck");
  await freeze();
  reopened.again = (await visit("stuck")).said.join();
  // A form that warns before it is left: GAIA stays, and opens the next address beside it.
  const form = `http://127.0.0.1:${unsavedPort}/form`;
  const tabs = () => pane.getHost().listTabs(chat).tabs.map((t) => `${t.active ? "*" : ""}${new URL(t.url).pathname}`);
  chat = "chat-pane-unsaved";
  pane.getHost().setView(chat, true);
  for (const at of ["first", "second"]) await turn(["browser_open", { url: `http://127.0.0.1:${unsavedPort}/${at}` }]);
  const draft = await turn(["browser_open", { url: form }]);
  await turn(["browser_type", { ref: /(g\d+e\d+)\W+\w+\W+Draft/.exec(draft.said.join())[1], text: "My draft" }]);
  const unsaved = {};
  unsaved.back = (await turn(["browser_back", {}])).said.join();
  const link = /(g\d+e\d+)\W+link/.exec(unsaved.back)[1];
  unsaved.link = (await turn(["browser_click", { ref: link }])).said.join();
  unsaved.stayed = tabs();
  unsaved.open = (await turn(["browser_open", { url: `http://127.0.0.1:${unsavedPort}/other` }])).said.join();
  unsaved.tabs = tabs();
  console.log(`FIXTURE ${JSON.stringify({ gaiaPort, strangerPort, shopPort, refused, opened, chosen, acted, followed, long, store, flat, unsaved, riskyPort, risky, frozen, reopened, slow, slowVisits, framesPort, cardPort, framed })}`);
  // quit() would wait on the box the last page left open.
  app.exit(0);
}).catch((err) => {
  console.error(err);
  try { console.error(fs.readFileSync(path.join(HOME, "gaiacpp.log"), "utf8").slice(-3000)); } catch { /* not started */ }
  app.exit(1);
});
