// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Pictures of the real browser pane in the states a page can be in. HOW picks
// the group. Driven by tests/electron/pane-screenshot-electron.test.mjs.

const http = require("http");
const path = require("path");
const { app, BrowserWindow, nativeImage, screen, session } = require("electron");

const PANE = path.join(__dirname, "..", "..", "..", "src", "gaia", "apps", "webui", "services", "browser-pane");
const { PaneHost, PANE_PARTITION } = require(path.join(PANE, "pane-host.cjs"));

// Without preserveDrawingBuffer, as three.js draws: reading such a canvas later gives nothing.
const webgl = (again) => `<!doctype html><body style="margin:0"><canvas id="c" width="500" height="400"></canvas><script>
  const g = c.getContext("webgl");
  const draw = () => { g.clearColor(1, 0, 0, 1); g.clear(g.COLOR_BUFFER_BIT); ${again ? "requestAnimationFrame(draw);" : ""} };
  if (g) draw(); else document.title = "no webgl";
</script>`;
const PAGES = {
  "/blue": `<!doctype html><body style="margin:0;background:#00f;min-height:100vh">`,
  "/webgl": webgl(true),
  "/webgl-once": webgl(false),
  "/tall": `<!doctype html><body style="margin:0;background:#00f"><div style="height:60000px">`,
  "/moving": `<!doctype html><style>@keyframes k { to { transform: translateX(300px) } } div { width: 50px; height: 50px; background: red; animation: k .3s infinite alternate }</style><div></div>`,
  "/empty": "",
  "/stuck": `<!doctype html><body><script>setTimeout(() => { for (;;); }, 200)</script>`,
};
const NAMES = { "255,0,0": "red", "0,0,255": "blue", "255,255,255": "white", "0,0,0": "black" };
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

app.commandLine.appendSwitch("enable-unsafe-swiftshader"); // CI runners have no GPU for WebGL
app.setPath("userData", process.env.USER_DATA);

app.whenReady().then(async () => {
  const server = http.createServer((req, res) => {
    res.setHeader("Content-Type", "text/html");
    if (req.url === "/loading") res.write(PAGES["/blue"]); // never finishes
    else res.end(PAGES[req.url.split("?")[0]] ?? "");
  });
  await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
  const site = `http://127.0.0.1:${server.address().port}`;
  // Shown, because an unshown window draws nothing, but off every screen (except in CI) and never focused.
  const at = process.env.CI ? 40 : -32000;
  const win = new BrowserWindow({ show: false, x: at, y: at, width: 700, height: 560, focusable: false, skipTaskbar: true });
  const show = () => {
    const b = win.getBounds();
    const onScreen = screen.getAllDisplays().some(({ bounds: d }) =>
      b.x < d.x + d.width && b.x + b.width > d.x && b.y < d.y + d.height && b.y + b.height > d.y);
    if (onScreen && !process.env.CI) throw new Error("The test window would show on this screen, so it was not opened.");
    win.showInactive();
  };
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
  const bounds = { x: 20, y: 20, width: 600, height: 450 };
  show();
  host.setBounds(bounds);
  host.setView("chat", true);
  await host.agentOpen("chat", `${site}/blue`, [site]);

  const page = (chat = "chat") => host.tabs.get(host.activeByChat.get(chat)).view.webContents;
  const go = (url) => host.agentNavigate("chat", null, `${site}${url}`, [site]);
  const shoot = async (chat = "chat", selector = null) => {
    const clip = selector && { frameId: null, selector };
    try {
      const shot = await host.agentScreenshot(chat, null, clip, 1280, [site]);
      const image = nativeImage.createFromBuffer(Buffer.from(shot.png, "base64"));
      const { width, height } = image.getSize();
      const at = (Math.floor(height / 3) * width + Math.floor(width / 4)) * 4;
      const [b, g, r] = image.toBitmap().subarray(at, at + 3);
      return { ...shot, png: undefined, seen: NAMES[`${r},${g},${b}`] || `${r},${g},${b}` };
    } catch (err) {
      return { seen: err.code || `threw ${err.message}`, message: err.message };
    }
  };
  const seen = async (...args) => (await shoot(...args)).seen;

  const groups = {
    pages: async () => {
      const got = { blue: await seen() };
      for (const url of ["/webgl", "/webgl-once", "/empty"]) {
        await go(url);
        got[url] = page().getTitle() === "no webgl" ? "no webgl" : await seen();
      }
      await go("/tall");
      const top = await shoot();
      const all = await shoot("chat", "body");
      got.tall = { top: top.cut, all: all.cut, seen: all.seen, height: all.height <= 4100 };
      page().loadURL(`${site}/loading`).catch(() => {});
      await wait(800);
      got.loading = await seen();
      return got;
    },
    hidden: async () => {
      const got = {};
      const rests = async () => {
        for (let i = 0; i < 50; i += 1) {
          if ((await page().executeJavaScript("document.visibilityState")) === "hidden") return true;
          await wait(100);
        }
        return false;
      };
      host.setView("chat", false);
      await go("/blue?closed"); // never drawn: the case that waited forever
      got.closed = [await seen(), await rests()];
      await go("/webgl");
      got.closedWebgl = await seen();
      host.setView("chat", true);
      win.hide();
      got.tray = await seen();
      show();
      await go("/blue?back");
      // The page keeps following the pane's size after a hidden picture.
      host.setBounds({ ...bounds, width: 300, height: 200 });
      await wait(300);
      const small = await shoot();
      got.after = [small.seen, small.width < 600];
      return got;
    },
    minimized: async () => {
      win.minimize();
      await wait(500);
      await go("/blue?min");
      const seenThen = await seen();
      win.restore();
      await wait(500);
      host.setBounds({ ...bounds, width: 300, height: 200 });
      await wait(300);
      const small = await shoot();
      return { minimized: seenThen, after: [small.seen, small.width < 600] };
    },
    broken: async () => {
      const got = {};
      page().executeJavaScript("setTimeout(() => alert('hi'), 0); 0");
      await wait(500);
      got.dialog = await seen();
      await host.agentAnswerDialog("chat", null, true, null, [site]);
      got.answered = await seen();
      const during = shoot();
      page().forcefullyCrashRenderer();
      got.crashing = ["no_page", "blue"].includes((await during).seen);
      await wait(500);
      got.crashed = await seen();
      await go("/blue?again");
      got.reopened = await seen();
      await go("/stuck");
      await wait(500);
      got.stuck = await seen();
      page().forcefullyCrashRenderer(); // a spinning page outlives the app
      return got;
    },
    many: async () => {
      host.setView("other", true);
      await host.agentOpen("other", `${site}/webgl`, [site]);
      host.setView("chat", true);
      await go("/blue?two");
      const two = await Promise.all([seen("chat"), seen("other")]);
      const same = await Promise.all([seen("chat"), seen("chat", "body"), seen("chat")]);
      await go("/moving");
      const memory = () => app.getAppMetrics().reduce((sum, m) => sum + m.memory.workingSetSize, 0) / 1024;
      const count = Number(process.env.SHOTS || 40);
      let failed = 0;
      for (let i = 0; i < count; i += 1) if ((await shoot()).message) failed += 1;
      const before = memory();
      for (let i = 0; i < count; i += 1) if ((await shoot()).message) failed += 1;
      return { two, same, failed, grewMb: Math.round(memory() - before) };
    },
  };
  console.log(`FIXTURE ${JSON.stringify(await groups[process.env.HOW]())}`);
  app.exit(0);
}).catch((err) => {
  console.error(err);
  app.exit(1);
});
