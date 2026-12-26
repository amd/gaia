// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Tests for the menu-less window's keys (services/window-keys.cjs). */

const fs = require("fs");
const path = require("path");
const {
  windowKeyAction,
  installWindowKeys,
  ZOOM_MAX,
} = require("../../src/gaia/apps/webui/services/window-keys.cjs");

const down = (key, mods = {}) => ({ type: "keyDown", key, control: false, meta: false, shift: false, alt: false, ...mods });

describe("windowKeyAction", () => {
  test.each([
    [down("=", { control: true }), "zoom-in"],
    [down("+", { control: true, shift: true }), "zoom-in"],
    [down("-", { control: true }), "zoom-out"],
    [down("0", { control: true }), "zoom-reset"],
    [down("r", { control: true }), "reload"],
    [down("R", { control: true }), "reload"],
    [down("q", { control: true, code: "KeyQ" }), "quit"],
    // An Arabic layout names the letter, not Q.
    [down("ض", { control: true, code: "KeyQ" }), "quit"],
  ])("maps %o to %s", (input, action) => {
    expect(windowKeyAction(input, { devTools: false })).toBe(action);
  });

  test("DevTools keys only work when DevTools are allowed", () => {
    expect(windowKeyAction(down("I", { control: true, shift: true }), { devTools: false })).toBeNull();
    expect(windowKeyAction(down("F12"), { devTools: false })).toBeNull();
    expect(windowKeyAction(down("I", { control: true, shift: true }), { devTools: true })).toBe("devtools");
    expect(windowKeyAction(down("F12"), { devTools: true })).toBe("devtools");
  });

  test.each([
    down("=", {}),
    down("r", { control: true, shift: true }),
    down("0", { control: true, alt: true }),
    { ...down("=", { control: true }), type: "keyUp" },
    down("c", { control: true }),
    down("q", {}),
    down("q", { control: true, shift: true }),
    // AltGr+Q types @ on a German keyboard; a French keyboard's A sits on the KeyQ position.
    down("@", { control: true, alt: true, code: "KeyQ" }),
    down("a", { control: true, code: "KeyQ" }),
  ])("leaves %o to the page", (input) => {
    expect(windowKeyAction(input, { devTools: true })).toBeNull();
  });
});

describe("installWindowKeys", () => {
  function fakeContents(level = 0) {
    const handlers = {};
    return {
      level,
      on: (name, fn) => { handlers[name] = fn; },
      getZoomLevel() { return this.level; },
      setZoomLevel(l) { this.level = l; },
      executeJavaScript: jest.fn(async () => false),
      reload: jest.fn(),
      toggleDevTools: jest.fn(),
      press(input) {
        const event = { preventDefault: jest.fn() };
        handlers["before-input-event"](event, input);
        return event;
      },
    };
  }

  test("zooms in, out and back, and stops at the limit", () => {
    const wc = fakeContents(ZOOM_MAX - 0.25);
    installWindowKeys(wc, { devTools: false });
    expect(wc.press(down("=", { control: true })).preventDefault).toHaveBeenCalled();
    expect(wc.level).toBe(ZOOM_MAX);
    wc.press(down("-", { control: true }));
    expect(wc.level).toBe(ZOOM_MAX - 0.5);
    wc.press(down("0", { control: true }));
    expect(wc.level).toBe(0);
  });

  const settled = () => new Promise((r) => setImmediate(r));

  test("Ctrl+Q quits once, however long it is held", async () => {
    const wc = fakeContents();
    const onQuit = jest.fn();
    installWindowKeys(wc, { devTools: false, onQuit });
    wc.press(down("q", { control: true }));
    wc.press({ ...down("q", { control: true }), isAutoRepeat: true });
    await settled();
    expect(onQuit).toHaveBeenCalledTimes(1);
  });

  test("in the terminal, Ctrl+Q goes to the shell and GAIA stays open", async () => {
    const wc = fakeContents();
    const onQuit = jest.fn();
    wc.executeJavaScript.mockResolvedValue(true);
    installWindowKeys(wc, { devTools: false, onQuit });
    expect(wc.press(down("q", { control: true })).preventDefault).not.toHaveBeenCalled();
    await settled();
    expect(onQuit).not.toHaveBeenCalled();
  });

  test("Ctrl+Q still quits when the page can't answer", async () => {
    const wc = fakeContents();
    const onQuit = jest.fn();
    jest.spyOn(console, "error").mockImplementation(() => {});
    wc.executeJavaScript.mockRejectedValue(new Error("gone"));
    installWindowKeys(wc, { devTools: false, onQuit });
    wc.press(down("q", { control: true }));
    await settled();
    expect(onQuit).toHaveBeenCalledTimes(1);

    jest.useFakeTimers();
    wc.executeJavaScript.mockReturnValue(new Promise(() => {}));
    wc.press(down("q", { control: true }));
    await jest.advanceTimersByTimeAsync(1000);
    jest.useRealTimers();
    console.error.mockRestore();
    expect(onQuit).toHaveBeenCalledTimes(2);
  });

  test("reloads, and lets ordinary keys through", () => {
    const wc = fakeContents();
    installWindowKeys(wc, { devTools: false });
    wc.press(down("r", { control: true }));
    expect(wc.reload).toHaveBeenCalledTimes(1);
    expect(wc.press(down("c", { control: true })).preventDefault).not.toHaveBeenCalled();
  });
});

test("main.cjs sends Ctrl+Q and Settings › Quit GAIA through app.quit(), where the quit guard asks", () => {
  const main = fs.readFileSync(path.join(__dirname, "../../src/gaia/apps/webui/main.cjs"), "utf8");
  expect(main).toContain("onQuit: () => app.quit()");
  expect(main).toMatch(/ipcMain\.handle\("app:quit", \(\) => \{\s*app\.quit\(\);/);
});
