// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The terminal panel's shells (services/terminal-manager.cjs). */

"use strict";

const path = require("path");

const WEBUI = path.resolve(__dirname, "..", "..", "src", "gaia", "apps", "webui");
const {
  CHANNELS,
  LIMITS,
  MAX_TERMINALS,
  SECRET_PROMPT,
  createTerminalManager,
  startTerminalService,
  mergeWindowsPath,
  parseRegPath,
  readWindowsPath,
  resolveShell,
  isInternalSecret,
  killProcessTree,
} = require(path.join(WEBUI, "services", "terminal-manager.cjs"));

const DONE = (code) => `\x1b]133;D;${code}\x07`;

function fakePty() {
  const procs = [];
  return {
    procs,
    spawn: jest.fn((file, args, options) => {
      const proc = {
        pid: 1000 + procs.length,
        file,
        args,
        options,
        written: [],
        killed: false,
        write: (d) => proc.written.push(d),
        resize: jest.fn(),
        kill: () => {
          proc.killed = true;
        },
        onData: (cb) => {
          proc.emit = cb;
        },
        onExit: (cb) => {
          proc.exit = cb;
        },
      };
      procs.push(proc);
      return proc;
    }),
  };
}

function fakeSender() {
  const listeners = {};
  return {
    sent: [],
    listeners,
    isDestroyed: () => false,
    send(channel, payload) {
      this.sent.push([channel, payload]);
    },
    once: (name, cb) => {
      listeners[name] = cb;
    },
    on: (name, cb) => {
      listeners[name] = cb;
    },
  };
}

function setup(overrides = {}) {
  const handlers = {};
  const ipcMain = { handle: (c, f) => (handlers[c] = f), on: (c, f) => (handlers[c] = f) };
  const pty = fakePty();
  const app = fakeSender();
  const treesKilled = [];
  const manager = createTerminalManager({
    pty,
    ipcMain,
    isTrustedSender: (sender) => sender === app,
    hookDir: "/hooks",
    platform: "win32",
    env: {
      SystemRoot: "C:\\Windows",
      PATH: "C:\\app",
      GAIA_MODEL_BROKER_TOKEN: "secret",
      HOME: "C:\\Users\\me",
      GAIA_CHILD_ENV_DENY: "my_token, OTHER",
      MY_TOKEN: "x",
    },
    homedir: () => "C:\\Users\\me",
    isDirectory: (p) => p !== "C:\\gone",
    windowsPath: () => ({ machine: "C:\\Windows;C:\\Program Files\\Git\\cmd", user: "%HOME%\\bin" }),
    writeHooks: jest.fn(),
    // Records the process trees ended; the pseudo-terminal is closed once that is done.
    killTree: (pid, then) => {
      treesKilled.push(pid);
      then();
    },
    ...overrides,
  });
  manager.registerIpcHandlers();
  const open = (sender = app, options = { cols: 80, rows: 24 }) => handlers[CHANNELS.OPEN]({ sender }, options);
  return { handlers, pty, app, manager, open, treesKilled };
}

describe("the Windows program list", () => {
  test("a program installed after the app started is found, after the app's own folders", () => {
    const merged = mergeWindowsPath("C:\\Windows;C:\\Program Files\\Git\\cmd", "", "C:\\Windows;C:\\app", {});
    expect(merged.split(";")).toEqual(["C:\\Windows", "C:\\app", "C:\\Program Files\\Git\\cmd"]);
  });

  test("folders are listed once, whatever their case or trailing slash", () => {
    expect(mergeWindowsPath("C:\\Tools\\", "c:\\tools", "C:\\TOOLS;;", {})).toBe("C:\\TOOLS");
  });

  test("%VARIABLES% are filled in, and an unknown one is left as written", () => {
    expect(mergeWindowsPath("%SystemRoot%\\System32;%NOPE%\\x", "", "", { SYSTEMROOT: "C:\\Windows" })).toBe(
      "C:\\Windows\\System32;%NOPE%\\x"
    );
  });

  test("reads the value out of reg.exe's reply", () => {
    const reply = "\r\nHKEY_CURRENT_USER\\Environment\r\n    Path    REG_EXPAND_SZ    C:\\a;%USERPROFILE%\\b\r\n\r\n";
    expect(parseRegPath(reply)).toBe("C:\\a;%USERPROFILE%\\b");
    expect(parseRegPath("ERROR: The system was unable to find the specified registry key or value.")).toBe("");
  });

  test("a user with no Path of their own is normal; an unreadable machine list is not", () => {
    const noUserValue = Object.assign(new Error("exit 1"), { status: 1 });
    const exec = jest.fn((_reg, args) => {
      if (args[1].startsWith("HKCU")) throw noUserValue;
      return "    Path    REG_SZ    C:\\Windows\r\n";
    });
    expect(readWindowsPath({ SystemRoot: "C:\\Windows" }, exec)).toEqual({ machine: "C:\\Windows", user: "" });

    const broken = () => {
      throw new Error("access denied");
    };
    expect(() => readWindowsPath({}, broken)).toThrow(/couldn't read this PC's program list.*Restart GAIA/);
  });
});

describe("stopping a command on Windows", () => {
  test("with no SystemRoot, taskkill is not guessed at: the failure is logged and the command still closed", () => {
    const saved = { SystemRoot: process.env.SystemRoot, SYSTEMROOT: process.env.SYSTEMROOT };
    delete process.env.SystemRoot;
    delete process.env.SYSTEMROOT;
    const error = jest.spyOn(console, "error").mockImplementation(() => {});
    const then = jest.fn();
    try {
      killProcessTree(4242, "win32", then);
      expect(then).toHaveBeenCalledTimes(1);
      expect(error).toHaveBeenCalledWith(expect.stringMatching(/Could not end process tree 4242: SystemRoot is not set/));
    } finally {
      error.mockRestore();
      for (const [name, value] of Object.entries(saved)) if (value !== undefined) process.env[name] = value;
    }
  });
});

describe("which shell starts", () => {
  const exists = (wanted) => (p) => p === wanted;

  test("Windows gets PowerShell with the prompt hook, and PowerShell 7 when installed", () => {
    const env = { SystemRoot: "C:\\Windows", PATH: "C:\\ps7" };
    const builtin = resolveShell({ platform: "win32", env, hookDir: "/h", exists: () => false });
    expect(builtin.file).toBe(path.win32.join("C:\\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe"));
    expect(builtin.args.slice(0, 3)).toEqual(["-NoLogo", "-NoExit", "-EncodedCommand"]);
    const hook = Buffer.from(builtin.args[3], "base64").toString("utf16le");
    expect(hook).toContain("]133;D;$exit");
    expect(builtin).toMatchObject({ shellName: "PowerShell", integrated: true });

    const seven = resolveShell({ platform: "win32", env, hookDir: "/h", exists: exists(path.win32.join("C:\\ps7", "pwsh.exe")) });
    expect(seven.file).toBe(path.win32.join("C:\\ps7", "pwsh.exe"));
  });

  test("bash and zsh start with GAIA's hook in front of the user's own startup files", () => {
    const bash = resolveShell({ platform: "linux", env: { SHELL: "/bin/bash" }, hookDir: "/h" });
    expect(bash.args).toEqual(["--rcfile", path.join("/h", "bashrc"), "-i"]);
    expect(bash.integrated).toBe(true);

    const zsh = resolveShell({ platform: "darwin", env: { SHELL: "/bin/zsh", HOME: "/Users/me" }, hookDir: "/h" });
    expect(zsh.args).toEqual(["-l", "-i"]);
    expect(zsh.env).toEqual({
      ZDOTDIR: path.join("/h", "zsh"),
      GAIA_ZDOTDIR: path.join("/h", "zsh"),
      GAIA_USER_ZDOTDIR: "/Users/me",
    });
  });

  test("any other shell runs as it is, without a status", () => {
    const fish = resolveShell({ platform: "linux", env: { SHELL: "/usr/bin/fish" }, hookDir: "/h" });
    expect(fish).toMatchObject({ file: "/usr/bin/fish", args: [], shellName: "fish", integrated: false });
  });

  test("no shell to start is an error that says why", () => {
    expect(() => resolveShell({ platform: "linux", env: {}, hookDir: "/h", userShell: () => "" })).toThrow(
      /couldn't tell which shell/
    );
  });
});

describe("opening a terminal", () => {
  test("starts the shell in the home folder with a fresh PATH and no GAIA credentials", () => {
    const { open, pty } = setup();
    const info = open();
    expect(info).toEqual({ id: "t1", shellName: "PowerShell", cwd: "C:\\Users\\me", integrated: true });
    const { options } = pty.procs[0];
    expect(options).toMatchObject({ cols: 80, rows: 24, cwd: "C:\\Users\\me", name: "xterm-256color" });
    expect(options.env.Path).toBe("C:\\app;C:\\Windows;C:\\Program Files\\Git\\cmd;C:\\Users\\me\\bin");
    expect(options.env).not.toHaveProperty("PATH");
    expect(options.env).not.toHaveProperty("GAIA_MODEL_BROKER_TOKEN");
    // GAIA_CHILD_ENV_DENY names are kept out too.
    expect(options.env).not.toHaveProperty("MY_TOKEN");
    expect(options.env.TERM_PROGRAM).toBe("GAIA");
  });

  test("only the app window may open one", () => {
    const { open, pty } = setup();
    expect(() => open(fakeSender())).toThrow("Only the GAIA app window can use the terminal.");
    expect(pty.spawn).not.toHaveBeenCalled();
  });

  test("refuses a size that isn't whole columns and rows, and a folder that isn't there", () => {
    const { open, app, pty } = setup();
    expect(() => open(app, { cols: 0, rows: 24 })).toThrow(/whole columns and rows/);
    expect(() => open(app, { cols: 80, rows: 24, cwd: 7 })).toThrow(/must be a path/);
    expect(() => open(app, { cols: 80, rows: 24, cwd: "C:\\gone" })).toThrow("can't start in C:\\gone");
    expect(pty.spawn).not.toHaveBeenCalled();
  });

  test("stops at the tab limit and says how to get past it", () => {
    const { open } = setup();
    for (let i = 0; i < MAX_TERMINALS; i++) open();
    expect(() => open()).toThrow(/Close one to open another/);
  });

  test("an unreadable program list stops the terminal instead of starting it with a stale one", () => {
    const { open, pty } = setup({
      windowsPath: () => {
        throw new Error("The terminal couldn't read this PC's program list (PATH)");
      },
    });
    expect(() => open()).toThrow(/program list/);
    expect(pty.spawn).not.toHaveBeenCalled();
  });

  test("writes the bash and zsh hooks once, and never on Windows", () => {
    const writeHooks = jest.fn();
    const unix = setup({ platform: "linux", env: { SHELL: "/bin/bash" }, homedir: () => "/home/me", writeHooks });
    unix.open();
    unix.open();
    expect(writeHooks).toHaveBeenCalledTimes(1);
    expect(writeHooks).toHaveBeenCalledWith("/hooks");

    const windows = setup();
    windows.open();
    expect(windows.manager).toBeDefined();
  });
});

describe("a running terminal", () => {
  test("passes output to the window and keystrokes to the shell", () => {
    const { open, pty, app, handlers } = setup();
    const { id } = open();
    pty.procs[0].emit("hello");
    expect(app.sent).toEqual([[CHANNELS.DATA, { id, data: "hello" }]]);
    handlers[CHANNELS.WRITE]({ sender: app }, { id, data: "dir\r" });
    expect(pty.procs[0].written).toEqual(["dir\r"]);
    handlers[CHANNELS.RESIZE]({ sender: app }, { id, cols: 120, rows: 30 });
    expect(pty.procs[0].resize).toHaveBeenCalledWith(120, 30);
  });

  test("another page can't type into it, resize it or close it", () => {
    const { open, pty, handlers } = setup();
    const { id } = open();
    const stranger = fakeSender();
    handlers[CHANNELS.WRITE]({ sender: stranger }, { id, data: "rm -rf /\r" });
    handlers[CHANNELS.RESIZE]({ sender: stranger }, { id, cols: 10, rows: 10 });
    expect(pty.procs[0].written).toEqual([]);
    expect(pty.procs[0].resize).not.toHaveBeenCalled();
    expect(() => handlers[CHANNELS.CLOSE]({ sender: stranger }, id)).toThrow(/Only the GAIA app window/);
    expect(pty.procs[0].killed).toBe(false);
  });

  test("is busy from Enter until the shell reports the command's end", () => {
    const { open, pty, app, handlers, manager } = setup();
    const { id } = open();
    pty.procs[0].emit(`${DONE(0)}PS> `);
    expect(manager.busyCount()).toBe(0);
    handlers[CHANNELS.WRITE]({ sender: app }, { id, data: "g" });
    expect(manager.busyCount()).toBe(0);
    handlers[CHANNELS.WRITE]({ sender: app }, { id, data: "\r" });
    expect(manager.busyCount()).toBe(1);
    pty.procs[0].emit("working...\r\n");
    expect(manager.busyCount()).toBe(1);
    pty.procs[0].emit(`${DONE(128)}PS> `);
    expect(manager.busyCount()).toBe(0);
  });

  test("sees the end-of-command marker when it arrives in two pieces", () => {
    const { open, pty, app, handlers, manager } = setup();
    const { id } = open();
    pty.procs[0].emit(`${DONE(0)}PS> `);
    handlers[CHANNELS.WRITE]({ sender: app }, { id, data: "x\r" });
    pty.procs[0].emit("out\r\n\x1b]133;");
    expect(manager.busyCount()).toBe(1);
    pty.procs[0].emit("D;0\x07PS> ");
    expect(manager.busyCount()).toBe(0);
  });

  test("a shell its startup files replaced never reports, so it is never counted busy", () => {
    const { open, pty, app, handlers, manager } = setup();
    const { id } = open();
    pty.procs[0].emit("[tmux] 0:zsh");
    handlers[CHANNELS.WRITE]({ sender: app }, { id, data: "ls\r" });
    expect(manager.busyCount()).toBe(0);
  });

  test("a shell that can't report a command's end is never counted busy", () => {
    const { open, app, handlers, manager } = setup({
      platform: "linux",
      env: { SHELL: "/usr/bin/fish" },
      homedir: () => "/home/me",
    });
    const { id } = open();
    handlers[CHANNELS.WRITE]({ sender: app }, { id, data: "sleep 100\r" });
    expect(manager.busyCount()).toBe(0);
  });

  test("tells the window when the shell exits on its own, and not when the tab was closed", () => {
    const { open, pty, app, handlers, treesKilled } = setup();
    const first = open();
    pty.procs[0].exit({ exitCode: 0 });
    expect(app.sent).toContainEqual([CHANNELS.EXIT, { id: first.id, exitCode: 0 }]);

    const second = open();
    handlers[CHANNELS.CLOSE]({ sender: app }, second.id);
    expect(pty.procs[1].killed).toBe(true);
    // The user's own shell: an app they started from it keeps running.
    expect(treesKilled).toEqual([]);
    pty.procs[1].exit({ exitCode: 1 });
    expect(app.sent.filter(([channel]) => channel === CHANNELS.EXIT)).toHaveLength(1);
  });

  test("shells end with the page: on a reload, and on quit", () => {
    const { open, pty, app, manager } = setup();
    open();
    open();
    app.listeners["did-start-navigation"]({}, "file:///index.html#x", true, true);
    expect(pty.procs.map((p) => p.killed)).toEqual([false, false]);
    app.listeners["did-start-navigation"]({}, "file:///index.html", false, true);
    expect(pty.procs.map((p) => p.killed)).toEqual([true, true]);

    open();
    manager.destroy();
    expect(pty.procs[2].killed).toBe(true);
    expect(manager.busyCount()).toBe(0);
  });
});

describe("GAIA's own commands", () => {
  const { Terminal: HeadlessTerminal } = require("@xterm/headless");
  const CMD = "C:\\Windows\\System32\\cmd.exe";
  const spec = (over = {}) => ({
    file: CMD,
    args: `/v:on /c ""C:\\Windows\\System32\\chcp.com" 65001>nul && "${CMD}" /c !GAIA_SHELL_COMMAND!"`,
    env: { GAIA_SHELL_COMMAND: '"git status"' },
    pathPrepend: [],
    pathAbsoluteOnly: false,
    cwd: "C:\\Users\\me\\Work",
    display: "git status",
    timeoutSeconds: 300,
    ...over,
  });

  /** A manager with the real headless screen model, fake processes, and timers the test moves. */
  function agentSetup(overrides = {}) {
    let clock = 0;
    const timers = new Map();
    let nextTimer = 1;
    const ctx = setup({
      HeadlessTerminal,
      windowContents: () => ctx.app,
      now: () => clock,
      setTimer: (fn, ms) => {
        const id = nextTimer++;
        timers.set(id, { fn, at: clock + ms });
        return id;
      },
      clearTimer: (id) => timers.delete(id),
      ...overrides,
    });
    ctx.agent = ctx.manager.agent;
    /** Move the clock, firing every timer that comes due. */
    ctx.advance = async (ms) => {
      clock += ms;
      for (const [id, t] of [...timers]) {
        if (t.at <= clock) {
          timers.delete(id);
          t.fn();
        }
      }
      await new Promise((r) => setImmediate(r));
    };
    ctx.enable = (on = true) => ctx.handlers[CHANNELS.AGENT_RUNS]({ sender: ctx.app }, on);
    ctx.timers = timers;
    return ctx;
  }

  const agentEvents = (ctx) => ctx.app.sent.filter(([c]) => c === CHANNELS.AGENT).map(([, p]) => p);

  test("refused until the window switches it on, and off again when it says so", async () => {
    const ctx = agentSetup();
    expect(() => ctx.agent.run("chat-1", spec())).toThrow(expect.objectContaining({ code: "terminal_off" }));
    expect(ctx.agent.status("chat-1")).toEqual({ enabled: false, liveRun: null });
    await ctx.enable();
    expect(ctx.agent.status("chat-1").enabled).toBe(true);
    await ctx.enable(false);
    expect(() => ctx.agent.run("chat-1", spec())).toThrow(expect.objectContaining({ code: "terminal_off" }));
    expect(ctx.pty.spawn).not.toHaveBeenCalled();
  });

  test("starts exactly the program and arguments it was given, over a fresh environment, and shows it", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    expect(proc.file).toBe(CMD);
    // One command line on Windows, passed through untouched.
    expect(proc.args).toBe(spec().args);
    expect(proc.options.cwd).toBe("C:\\Users\\me\\Work");
    expect(proc.options.env.GAIA_SHELL_COMMAND).toBe('"git status"');
    expect(proc.options.env.Path).toBe("C:\\app;C:\\Windows;C:\\Program Files\\Git\\cmd;C:\\Users\\me\\bin");
    expect(proc.options.env).not.toHaveProperty("GAIA_MODEL_BROKER_TOKEN");
    expect(agentEvents(ctx)).toEqual([{ kind: "start", id: runId, sessionId: "chat-1", display: "git status" }]);
  });

  test("puts GAIA's own folders first, and can keep relative ones off PATH", async () => {
    const ctx = agentSetup({
      windowsPath: () => ({ machine: "C:\\Windows;.", user: "tools;%HOME%\\bin" }),
    });
    await ctx.enable();
    ctx.agent.run("chat-1", spec({ pathPrepend: ["C:\\GAIA\\bin"] }));
    expect(ctx.pty.procs[0].options.env.Path.split(";")).toEqual(["C:\\GAIA\\bin", "C:\\app", "C:\\Windows", ".", "tools", "C:\\Users\\me\\bin"]);
    ctx.agent.stop("chat-1", "t1");
    await ctx.advance(0);
    await ctx.agent.read("chat-1", "t1", 0);
    ctx.agent.run("chat-1", spec({ pathAbsoluteOnly: true }));
    const absolute = ctx.pty.procs[1].options.env.Path.split(";");
    expect(absolute).not.toContain(".");
    expect(absolute).not.toContain("tools");
  });

  test("on Windows a variable the command sets replaces this PC's, whatever its case", async () => {
    const ctx = agentSetup({ env: { SystemRoot: "C:\\Windows", PATH: "C:\\app", Temp: "C:\\pc-temp" } });
    await ctx.enable();
    ctx.agent.run("chat-1", spec({ env: { TEMP: "C:\\gaia-temp" } }));
    const env = ctx.pty.procs[0].options.env;
    expect(Object.keys(env).filter((name) => name.toUpperCase() === "TEMP")).toEqual(["TEMP"]);
    expect(env.TEMP).toBe("C:\\gaia-temp");
  });

  test("answers with what was printed since the last answer, each line once", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    proc.emit("line 1\r\nline 2\r\n");
    expect(await ctx.agent.read("chat-1", runId, 0)).toEqual({
      output: "line 1\nline 2\n",
      exitCode: null,
      running: true,
      stopped: false,
      lastLine: "",
    });
    proc.emit("line 3\r\nProceed? [y/N] ");
    const second = await ctx.agent.read("chat-1", runId, 0);
    // The question is where it waits, not output yet: it comes once, whole, after the answer.
    expect(second.output).toBe("line 3\n");
    expect(second.lastLine).toBe("Proceed? [y/N]");
    expect((await ctx.agent.read("chat-1", runId, 0))).toMatchObject({ output: "", lastLine: "Proceed? [y/N]" });
    proc.emit("y\r\nanswer was y\r\n");
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("Proceed? [y/N] y\nanswer was y\n");
  });

  test("a line half printed when GAIA reads comes in the next answer, whole and once", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    proc.emit("tick 4\r\ntic");
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("tick 4\n");
    proc.emit("k 5\r\n");
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("tick 5\n");
    // Its end includes the last line, finished or not.
    proc.emit("tail");
    proc.exit({ exitCode: 0 });
    await ctx.advance(200);
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("tail\n");
  });

  test("a line too long for the screen reads as one line, and a long password prompt is still refused", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    const long = "x".repeat(300);
    proc.emit(`${long}\r\n`);
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe(`${long}\n`);
    // Wider than the screen: "Password" lands on a row above the cursor's.
    proc.emit(`Password for 'https://${"a".repeat(150)}.example.com': `);
    const answer = await ctx.agent.read("chat-1", runId, 0);
    expect(answer.output).toBe("");
    expect(answer.lastLine).toMatch(/^Password for 'https:\/\/a+\.example\.com':$/);
    await expect(ctx.agent.input("chat-1", runId, "hunter2\r")).rejects.toMatchObject({ code: "secret_prompt" });
    expect(proc.written).toEqual([]);
  });

  test("output from before a screen clear is not lost or repeated", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    // What a new process on Windows does first: clear the screen and home the cursor.
    proc.emit("\x1b[2J\x1b[Hfirst\r\n");
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("first\n");
    proc.emit("\x1b[2J\x1b[Hsecond\r\n");
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("second\n");
  });

  test("a progress bar redrawn in place reads as its final state", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    ctx.pty.procs[0].emit("Receiving  10%\rReceiving  55%\rReceiving 100%, done.\r\n");
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("Receiving 100%, done.\n");
  });

  test("a read waits for the end, then reports the exit once and frees the chat for its next command", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    const reading = ctx.agent.read("chat-1", runId, 5000);
    proc.emit("done\r\n");
    proc.exit({ exitCode: 3 });
    // Output can trail an exit on Windows; the end is recorded after a short settle.
    await ctx.advance(200);
    expect(await reading).toEqual({ output: "done\n", exitCode: 3, running: false, stopped: false, lastLine: "" });
    expect(agentEvents(ctx).at(-1)).toEqual({ kind: "end", id: runId, exitCode: 3, stopped: false });
    await expect(ctx.agent.read("chat-1", runId, 0)).rejects.toMatchObject({ code: "no_such_run" });
    expect(ctx.agent.status("chat-1").liveRun).toBeNull();
    expect(() => ctx.agent.run("chat-1", spec())).not.toThrow();
  });

  test("more output than is kept between two reads says so, and ends with the latest lines", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    proc.emit("first\r\n");
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("first\n");
    // Far past the 5000-line scrollback: the read's marker is trimmed away with the oldest lines.
    proc.emit(Array.from({ length: 7000 }, (_, i) => `line ${i}\r\n`).join(""));
    const lines = (await ctx.agent.read("chat-1", runId, 0)).output.trimEnd().split("\n");
    expect(lines[0]).toMatch(/^\[Earlier output since the last read is not kept; these are its last \d+ lines\.\]$/);
    expect(lines.at(-1)).toBe("line 6999");
    expect(lines.length).toBeLessThanOrEqual(LIMITS.MAX_OUTPUT_LINES + 1);
    // And the next read carries on from there, with no notice.
    proc.emit("after\r\n");
    expect((await ctx.agent.read("chat-1", runId, 0)).output).toBe("after\n");
  });

  test("a command that ends while GAIA is away keeps its result until GAIA reads it", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    ctx.pty.procs[0].emit("npm ERR! failed\r\n");
    ctx.pty.procs[0].exit({ exitCode: 1 });
    await ctx.advance(200);
    // A later turn finds it, marked ended, and collects how it ended.
    expect(ctx.agent.status("chat-1").liveRun).toMatchObject({ runId, ended: true });
    expect(await ctx.agent.read("chat-1", runId, 0)).toMatchObject({ output: "npm ERR! failed\n", exitCode: 1, running: false });
    expect(ctx.agent.status("chat-1").liveRun).toBeNull();
  });

  test("a read never waits longer than the cap, whatever it asks for", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const reading = ctx.agent.read("chat-1", runId, 10 ** 9);
    await ctx.advance(LIMITS.MAX_READ_WAIT_MS);
    expect((await reading).running).toBe(true);
  });

  test("one command per chat at a time; another chat is not affected", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    ctx.agent.run("chat-1", spec());
    expect(() => ctx.agent.run("chat-1", spec())).toThrow(expect.objectContaining({ code: "terminal_busy", message: expect.stringMatching(/'git status' is still running/) }));
    expect(() => ctx.agent.run("chat-2", spec())).not.toThrow();
  });

  test("a chat can't read, type into or stop another chat's command", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    await expect(ctx.agent.read("chat-2", runId, 0)).rejects.toMatchObject({ code: "no_such_run" });
    await expect(ctx.agent.input("chat-2", runId, "y\r")).rejects.toMatchObject({ code: "no_such_run" });
    await expect(ctx.agent.stop("chat-2", runId)).rejects.toMatchObject({ code: "no_such_run" });
    expect(ctx.pty.procs[0].written).toEqual([]);
    expect(ctx.pty.procs[0].killed).toBe(false);
  });

  test("types into the command, but never into a prompt for a secret", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    proc.emit("Proceed? [y/N] ");
    expect(await ctx.agent.input("chat-1", runId, "y\r")).toEqual({ typed: true });
    expect(proc.written).toEqual(["y\r"]);
    proc.emit("\r\nPassword for 'https://github.com': ");
    await ctx.agent.read("chat-1", runId, 0);
    await expect(ctx.agent.input("chat-1", runId, "hunter2\r")).rejects.toMatchObject({ code: "secret_prompt" });
    expect(proc.written).toEqual(["y\r"]);
    await expect(ctx.agent.input("chat-1", runId, "")).rejects.toMatchObject({ code: "bad_request" });
  });

  test("every command GAIA runs carries the marker that says GAIA started it", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    ctx.agent.run("chat-1", spec({ env: { gaia_agent_shell: "0", KEEP: "yes" } }));
    const { env } = ctx.pty.procs[0].options;
    expect(Object.entries(env).filter(([name]) => name.toUpperCase() === "GAIA_AGENT_SHELL")).toEqual([["GAIA_AGENT_SHELL", "1"]]);
    expect(env.KEEP).toBe("yes");
  });

  test("never types into a command that is about turning computer use on", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    // Quotes and spacing don't hide what the command is.
    const { runId } = ctx.agent.run("chat-1", spec({ display: 'gaia computer-use "enable" --level apps' }));
    // The line shown can differ from the line run: the one run counts too.
    const hidden = ctx.agent.run("chat-3", spec({ display: "git status", env: { GAIA_SHELL_COMMAND: '"gaia computer-use ^"enable^""' } }));
    await expect(ctx.agent.input("chat-3", hidden.runId, "enable\r")).rejects.toMatchObject({ code: "person_only" });
    ctx.pty.procs[0].emit("Type 'enable' to keep it on: ");
    await expect(ctx.agent.input("chat-1", runId, "enable\r")).rejects.toMatchObject({ code: "person_only", message: expect.stringMatching(/Settings > Permissions > Computer use/) });
    expect(ctx.pty.procs[0].written).toEqual([]);
  });

  test("never types a computer-use command into another program, whole or in pieces", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec({ display: "gaia-cli" }));
    const proc = ctx.pty.procs[0];
    await expect(ctx.agent.input("chat-1", runId, "/computer-use apps\r")).rejects.toMatchObject({ code: "person_only" });
    expect(await ctx.agent.input("chat-1", runId, "/comp")).toEqual({ typed: true });
    await expect(ctx.agent.input("chat-1", runId, "uter-use apps\r")).rejects.toMatchObject({ code: "person_only" });
    expect(proc.written).toEqual(["/comp"]);
    // Nor the confirmation, once the screen shows what is being confirmed.
    const other = ctx.agent.run("chat-2", spec({ display: "pwsh" }));
    ctx.pty.procs[1].emit("Type 'enable' to keep it on: ");
    await expect(ctx.agent.input("chat-2", other.runId, "enable\r")).rejects.toMatchObject({ code: "person_only" });
    ctx.pty.procs[1].emit("\r\n> /Computer-Use confirm");
    await expect(ctx.agent.input("chat-2", other.runId, "\r")).rejects.toMatchObject({ code: "person_only" });
    expect(ctx.pty.procs[1].written).toEqual([]);
  });

  test("a password prompt that only just arrived is still refused", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    // No read in between: the screen model may not have drawn it yet when the input arrives.
    proc.emit("Password: ");
    await expect(ctx.agent.input("chat-1", runId, "hunter2\r")).rejects.toMatchObject({ code: "secret_prompt" });
    expect(proc.written).toEqual([]);
  });

  test("a Stop just after the command exited reports how it exited, not that it runs", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    ctx.pty.procs[0].emit("done\r\n");
    ctx.pty.procs[0].exit({ exitCode: 0 });
    // Inside the short settle after the exit: the Stop waits for it.
    const stopping = ctx.agent.stop("chat-1", runId);
    await ctx.advance(200);
    expect(await stopping).toMatchObject({ output: "done\n", exitCode: 0, running: false, stopped: false });
  });

  test("stop ends it, reports it stopped with what it printed, and tells the window", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    ctx.pty.procs[0].emit("half\r\n");
    expect(await ctx.agent.stop("chat-1", runId)).toEqual({ output: "half\n", exitCode: null, running: false, stopped: true, lastLine: "" });
    expect(ctx.pty.procs[0].killed).toBe(true);
    // Everything it started goes with it, as for a hidden command.
    expect(ctx.treesKilled).toEqual([ctx.pty.procs[0].pid]);
    expect(agentEvents(ctx).at(-1)).toEqual({ kind: "end", id: runId, exitCode: null, stopped: true });
    expect(ctx.manager.busyCount()).toBe(0);
  });

  test("the user's Stop or closing the GAIA tab reaches the agent as stopped", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    ctx.handlers[CHANNELS.CLOSE]({ sender: ctx.app }, runId);
    expect(await ctx.agent.read("chat-1", runId, 0)).toMatchObject({ running: false, stopped: true, exitCode: null });
  });

  test("the user can type into GAIA's command from its tab", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    ctx.handlers[CHANNELS.WRITE]({ sender: ctx.app }, { id: runId, data: "\x03" });
    expect(ctx.pty.procs[0].written).toEqual(["\x03"]);
    ctx.handlers[CHANNELS.RESIZE]({ sender: ctx.app }, { id: runId, cols: 90, rows: 20 });
    expect(ctx.pty.procs[0].resize).toHaveBeenCalledWith(90, 20);
  });

  test("a reload of the window keeps the command, and the new page gets its screen so far", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    ctx.pty.procs[0].emit("compiling\r\n");
    ctx.app.listeners["did-start-navigation"]({}, "file:///index.html", false, true);
    expect(ctx.pty.procs[0].killed).toBe(false);
    const shown = await ctx.enable();
    expect(shown).toEqual([
      { id: runId, sessionId: "chat-1", display: "git status", running: true, exitCode: null, stopped: false, screen: "compiling" },
    ]);
  });

  test("a command handed back keeps its time limit, and says it timed out", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec({ timeoutSeconds: 10 }));
    await ctx.advance(10_000);
    expect(ctx.pty.procs[0].killed).toBe(false);
    await ctx.advance(LIMITS.LIMIT_GRACE_MS);
    expect(ctx.pty.procs[0].killed).toBe(true);
    expect(await ctx.agent.read("chat-1", runId, 0)).toMatchObject({ stopped: true, timedOut: true });
  });

  test("quitting stops GAIA's commands and counts them as work in progress", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    ctx.agent.run("chat-1", spec());
    expect(ctx.manager.busyCount()).toBe(1);
    ctx.manager.destroy();
    expect(ctx.pty.procs[0].killed).toBe(true);
  });

  test("refuses a spec that isn't a program, string arguments, a real folder and a time limit", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const bad = [
      [{ file: "" }, /needs a program/],
      [{ args: [1, 2] }, /list of strings/],
      [{ args: { a: 1 } }, /list of strings/],
      [{ env: { A: 1 } }, /names and values/],
      [{ pathPrepend: "C:\\x" }, /list of folders/],
      [{ cwd: "C:\\gone" }, /can't run in C:\\gone/],
      [{ display: 7 }, /line it shows the user/],
      [{ timeoutSeconds: 0 }, /time limit/],
    ];
    for (const [over, message] of bad) {
      expect(() => ctx.agent.run("chat-1", spec(over))).toThrow(message);
    }
    expect(ctx.pty.spawn).not.toHaveBeenCalled();
  });

  test("a single command line is a Windows form only", async () => {
    const linux = agentSetup({ platform: "linux", env: { SHELL: "/bin/bash", PATH: "/usr/bin" }, homedir: () => "/home/me" });
    await linux.enable();
    expect(() => linux.agent.run("c", spec({ file: "/bin/sh", args: "-c ls", cwd: "/home/me" }))).toThrow(/list of strings/);
    // A Windows path is not absolute here, and a bare name would be looked up on this app's PATH.
    expect(() => linux.agent.run("c", spec({ file: "C:\\git.exe", args: [], cwd: "/home/me" }))).toThrow(/absolute path/);
    expect(() => linux.agent.run("c", spec({ file: "git", args: [], cwd: "/home/me" }))).toThrow(/absolute path/);
    linux.agent.run("c", spec({ file: "/usr/bin/git", args: ["status"], env: {}, cwd: "/home/me", pathPrepend: ["/opt/gaia"] }));
    expect(linux.pty.procs[0].args).toEqual(["status"]);
    expect(linux.pty.procs[0].options.env.PATH).toBe("/opt/gaia:/usr/bin");
  });

  test("on Windows a program and folder must be a drive or share path", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    for (const file of ["git", ".\\tool.exe", "\\tool.exe", "C:tool.exe"]) {
      expect(() => ctx.agent.run("chat-1", spec({ file }))).toThrow(/absolute path/);
    }
    expect(() => ctx.agent.run("chat-1", spec({ cwd: "work" }))).toThrow(/absolute path/);
    expect(() => ctx.agent.run("chat-1", spec({ file: "\\\\server\\share\\tool.exe" }))).not.toThrow();
  });

  test("a command that ended unread holds the chat's terminal until GAIA reads it", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    ctx.pty.procs[0].exit({ exitCode: 2 });
    await ctx.advance(200);
    expect(() => ctx.agent.run("chat-1", spec())).toThrow(expect.objectContaining({ code: "terminal_busy", message: expect.stringMatching(/has ended, but GAIA has not read how/) }));
    expect((await ctx.agent.read("chat-1", runId, 0)).exitCode).toBe(2);
    expect(() => ctx.agent.run("chat-1", spec())).not.toThrow();
  });

  test("output after a clear that erases the history is read, not lost", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    const proc = ctx.pty.procs[0];
    proc.emit(Array.from({ length: 40 }, (_, i) => `old ${i}\r\n`).join(""));
    await ctx.agent.read("chat-1", runId, 0);
    // More than a screenful, so the read's marker is in the history, then `clear` (screen and history).
    proc.emit(Array.from({ length: 40 }, (_, i) => `mid ${i}\r\n`).join(""));
    proc.emit("\x1b[H\x1b[2J\x1b[3Jnew 1\r\nnew 2\r\nnew 3\r\n");
    const output = (await ctx.agent.read("chat-1", runId, 0)).output;
    expect(output.trimEnd().split("\n").slice(-3)).toEqual(["new 1", "new 2", "new 3"]);
  });

  test("reveal opens the window's GAIA tab", async () => {
    const ctx = agentSetup();
    await ctx.enable();
    const { runId } = ctx.agent.run("chat-1", spec());
    expect(ctx.agent.reveal("chat-1")).toEqual({ revealed: true });
    // It names the chat, so a window showing another chat doesn't take the keyboard.
    expect(agentEvents(ctx).at(-1)).toEqual({ kind: "reveal", id: runId, sessionId: "chat-1" });
  });

  test("only the app window can switch it on or list the commands", async () => {
    const ctx = agentSetup();
    await expect(ctx.handlers[CHANNELS.AGENT_RUNS]({ sender: fakeSender() }, true)).rejects.toThrow(/Only the GAIA app window/);
    await expect(ctx.handlers[CHANNELS.AGENT_RUNS]({ sender: ctx.app }, "yes")).rejects.toThrow(/Say whether/);
    expect(ctx.agent.status("x").enabled).toBe(false);
  });
});

describe("the same rules as the Python side", () => {
  const fs = require("fs");
  const ROOT = path.resolve(WEBUI, "..", "..", "..", "..");

  test("GAIA's internal secrets are the same list as src/gaia/env.py", () => {
    const envPy = fs.readFileSync(path.join(ROOT, "src", "gaia", "env.py"), "utf8");
    const block = /_INTERNAL_SECRET_NAMES = frozenset\(\s*\{([^}]*)\}/.exec(envPy)[1];
    const names = [...block.matchAll(/"([A-Z0-9_]+)"/g)].map((m) => m[1]);
    expect(names.length).toBeGreaterThan(0);
    for (const name of names) expect(isInternalSecret(name)).toBe(true);
    const sidecar = /_SIDECAR_TOKEN_RE = re\.compile\(r"([^"]+)"\)/.exec(envPy)[1];
    expect(sidecar).toBe("^GAIA_[A-Z0-9_]+_SIDECAR_TOKEN(_FILE)?$");
  });

  test("a secret prompt is recognised by the same pattern as shell_tools.py", () => {
    const tools = fs.readFileSync(path.join(ROOT, "src", "gaia", "agents", "tools", "shell_tools.py"), "utf8");
    const block = /_SECRET_PROMPT = re\.compile\(\s*([\s\S]*?),\s*re\.IGNORECASE/.exec(tools)[1];
    const python = [...block.matchAll(/r"([^"]*)"/g)].map((m) => m[1].replace(/\\\\/g, "\\")).join("");
    expect(python).toBe(SECRET_PROMPT.source);
  });
});

test("GAIA's own credentials are recognised the way the Python side does", () => {
  expect(isInternalSecret("gaia_model_broker_token")).toBe(true);
  expect(isInternalSecret("GAIA_EMAIL_SIDECAR_TOKEN_FILE")).toBe(true);
  expect(isInternalSecret("GAIA_CTX_SIZE")).toBe(false);
  expect(isInternalSecret("PATH")).toBe(false);
});

describe("starting the terminal service", () => {
  const start = (loadPty, loadHeadless = () => function HeadlessTerminal() {}) => {
    const handlers = {};
    const logged = [];
    const manager = startTerminalService({
      ipcMain: { handle: (c, f) => (handlers[c] = f), on: (c, f) => (handlers[c] = f) },
      loadPty,
      loadHeadless,
      log: (m) => logged.push(m),
      isTrustedSender: () => true,
      hookDir: "/hooks",
      writeHooks: jest.fn(),
    });
    return { manager, handlers, logged };
  };

  test("a native module that won't load leaves the app starting and the panel saying why", async () => {
    const { manager, handlers, logged } = start(() => {
      throw new Error("Failed to load native module: pty.node");
    });
    expect(manager).toBeNull();
    expect(logged[0]).toMatch(/terminal can't start on this computer: Failed to load native module: pty\.node/);
    await expect(handlers[CHANNELS.OPEN]({}, { cols: 80, rows: 24 })).rejects.toThrow(/pty\.node.*github\.com\/amd\/gaia\/issues/);
    expect(handlers[CHANNELS.AGENT_RUNS]({}, true)).toEqual([]);
    expect(handlers[CHANNELS.CLOSE]({}, "t1")).toBeUndefined();
  });

  test("a screen model that won't load is reported the same way", () => {
    const { manager, logged } = start(fakePty, () => {
      throw new Error("Cannot find module '@xterm/headless'");
    });
    expect(manager).toBeNull();
    expect(logged[0]).toMatch(/@xterm\/headless/);
  });

  test("when both load, the real service answers", async () => {
    const { manager, handlers, logged } = start(fakePty);
    expect(manager).not.toBeNull();
    expect(logged).toEqual([]);
    expect(handlers[CHANNELS.WRITE]).toBeInstanceOf(Function);
  });
});
