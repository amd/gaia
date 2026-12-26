// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Keys the default app menu used to carry on Windows and Linux. The window has
 * no menu there, so zoom, reload, quit and DevTools are wired here instead.
 */

const ZOOM_STEP = 0.5;
const ZOOM_MIN = -3;
const ZOOM_MAX = 5;

/** The action a keyDown asks for, or null. `input` is Electron's before-input-event Input. */
function windowKeyAction(input, { devTools }) {
  if (input.type !== "keyDown") return null;
  const mod = input.control || input.meta;
  if (input.key === "F12") return devTools ? "devtools" : null;
  if (!mod || input.alt) return null;
  const key = input.key.toLowerCase();
  if (input.shift && key === "i") return devTools ? "devtools" : null;
  if (key === "=" || key === "+") return "zoom-in";
  if (key === "-" || key === "_") return "zoom-out";
  if (key === "0") return "zoom-reset";
  if (key === "r" && !input.shift) return "reload";
  // On a non-Latin layout, such as Arabic, `key` is that alphabet's letter, so the physical key decides.
  const latin = key.charCodeAt(0) < 128;
  if (!input.shift && (key === "q" || (!latin && input.code === "KeyQ"))) return "quit";
  return null;
}

/** How long a page that doesn't answer can delay Ctrl+Q. */
const FOCUS_CHECK_MS = 1000;
const TERMINAL_HAS_KEYBOARD = "!!document.activeElement?.closest('.xterm')";

/** Whether the keyboard is in the terminal, where Ctrl+Q belongs to the shell and its programs. */
async function terminalHasKeyboard(webContents) {
  let timer = null;
  const giveUp = new Promise((resolve) => {
    timer = setTimeout(() => resolve(false), FOCUS_CHECK_MS);
  });
  try {
    return (await Promise.race([webContents.executeJavaScript(TERMINAL_HAS_KEYBOARD), giveUp])) === true;
  } catch (err) {
    console.error(`[window-keys] Couldn't tell where the keyboard is, so Ctrl+Q quits: ${err.message}`);
    return false;
  } finally {
    clearTimeout(timer);
  }
}

/** Wire the keys onto a window's webContents; `onZoom` runs after each zoom key, `onQuit` on Ctrl+Q. */
function installWindowKeys(webContents, { devTools, onQuit, onZoom = () => {} }) {
  webContents.on("before-input-event", (event, input) => {
    const action = windowKeyAction(input, { devTools });
    if (!action) return;
    if (action === "quit") {
      // The key still reaches the page, so a terminal gets it. A held key repeats; one press asks once.
      if (!input.isAutoRepeat) void terminalHasKeyboard(webContents).then((inTerminal) => inTerminal || onQuit());
      return;
    }
    event.preventDefault();
    const level = webContents.getZoomLevel();
    if (action === "zoom-in") webContents.setZoomLevel(Math.min(ZOOM_MAX, level + ZOOM_STEP));
    else if (action === "zoom-out") webContents.setZoomLevel(Math.max(ZOOM_MIN, level - ZOOM_STEP));
    else if (action === "zoom-reset") webContents.setZoomLevel(0);
    else if (action === "reload") webContents.reload();
    else if (action === "devtools") webContents.toggleDevTools();
    if (action.startsWith("zoom-")) onZoom();
  });
}

module.exports = { windowKeyAction, installWindowKeys, ZOOM_STEP, ZOOM_MIN, ZOOM_MAX };
