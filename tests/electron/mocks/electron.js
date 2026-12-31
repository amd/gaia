// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Mock Electron module for testing
 * Provides minimal mock implementations of Electron APIs
 */

const { EventEmitter } = require('events');

class MockBrowserWindow extends EventEmitter {
  constructor(options = {}) {
    super();
    this.options = options;
    this._isDestroyed = false;
    this.setOverlayIcon = jest.fn();

    this.webContents = {
      send: jest.fn(),
      on: jest.fn(),
      once: jest.fn(),
      removeListener: jest.fn(),
      loadFile: jest.fn(() => Promise.resolve()),
      loadURL: jest.fn(() => Promise.resolve()),
      openDevTools: jest.fn(),
      closeDevTools: jest.fn(),
      isDevToolsOpened: jest.fn(() => false),
      getZoomFactor: jest.fn(() => 1),
      session: {
        clearCache: jest.fn((callback) => callback()),
      },
    };
    this.contentView = {
      children: [],
      addChildView: jest.fn((view) => this.contentView.children.push(view)),
      removeChildView: jest.fn((view) => {
        this.contentView.children = this.contentView.children.filter((v) => v !== view);
      }),
    };
    this.getContentBounds = jest.fn(() => ({ x: 0, y: 0, width: 1200, height: 800 }));
  }

  loadFile(path) {
    return Promise.resolve();
  }

  loadURL(url) {
    return Promise.resolve();
  }

  show() {
    this._isHidden = false;
    this.emit('show');
  }

  hide() {
    this._isHidden = true;
    this.emit('hide');
  }

  isVisible() {
    return !this._isHidden;
  }

  close() {
    this._isDestroyed = true;
    this.emit('close');
  }

  destroy() {
    this._isDestroyed = true;
    this.emit('closed');
  }

  isDestroyed() {
    return this._isDestroyed;
  }

  focus() {
    this.emit('focus');
  }

  blur() {
    this.emit('blur');
  }

  isMinimized() {
    return this._isMinimized || false;
  }

  minimize() {
    this._isMinimized = true;
    this.emit('minimize');
  }

  restore() {
    this._isMinimized = false;
    this.emit('restore');
  }

  static getAllWindows() {
    return [];
  }

  static getFocusedWindow() {
    return null;
  }
}

class MockApp extends EventEmitter {
  constructor() {
    super();
    this._isReady = false;
    this._isQuitting = false;
    this._badgeCount = 0;
    this.setBadgeCount = jest.fn((count) => {
      this._badgeCount = count;
      return true;
    });
  }

  whenReady() {
    return Promise.resolve();
  }

  quit() {
    this._isQuitting = true;
    this.emit('before-quit');
    this.emit('will-quit');
    this.emit('quit');
  }

  exit(code = 0) {
    process.exit(code);
  }

  getPath(name) {
    const paths = {
      home: '/mock/home',
      appData: '/mock/appData',
      userData: '/mock/userData',
      temp: '/mock/temp',
      exe: '/mock/exe',
      module: '/mock/module',
      desktop: '/mock/desktop',
      documents: '/mock/documents',
      downloads: '/mock/downloads',
      music: '/mock/music',
      pictures: '/mock/pictures',
      videos: '/mock/videos',
      logs: '/mock/logs',
    };
    return paths[name] || `/mock/${name}`;
  }

  getName() {
    return 'MockApp';
  }

  getVersion() {
    return '1.0.0';
  }

  isReady() {
    return this._isReady;
  }

  getAppMetrics() {
    // Mirrors Electron's app.getAppMetrics() shape (memory sizes in KB).
    return [
      {
        pid: process.pid,
        type: 'Browser',
        name: 'Browser',
        creationTime: Date.now() - 5000,
        cpu: { percentCPUUsage: 1.5, idleWakeupsPerSecond: 0 },
        memory: { workingSetSize: 204800, peakWorkingSetSize: 262144 },
      },
      {
        pid: process.pid + 1,
        type: 'Tab',
        name: 'GAIA Agent UI',
        creationTime: Date.now() - 4000,
        cpu: { percentCPUUsage: 0.4, idleWakeupsPerSecond: 0 },
        memory: { workingSetSize: 102400, peakWorkingSetSize: 131072 },
      },
    ];
  }

  focus() {
    this.emit('browser-window-focus');
  }
}

class MockIpcMain extends EventEmitter {
  constructor() {
    super();
    this._handlers = new Map();
  }

  handle(channel, handler) {
    this._handlers.set(channel, handler);
  }

  handleOnce(channel, handler) {
    this.once(channel, handler);
  }

  removeHandler(channel) {
    this._handlers.delete(channel);
  }

  // Simulate IPC invoke from renderer
  async simulateInvoke(channel, ...args) {
    const handler = this._handlers.get(channel);
    if (handler) {
      return await handler({ sender: { send: jest.fn() } }, ...args);
    }
    throw new Error(`No handler registered for channel: ${channel}`);
  }
}

class MockIpcRenderer extends EventEmitter {
  constructor() {
    super();
  }

  send(channel, ...args) {
    this.emit('send', channel, ...args);
  }

  invoke(channel, ...args) {
    return Promise.resolve({ channel, args });
  }

  sendSync(channel, ...args) {
    return { channel, args };
  }
}

/** A page's webContents: emits Electron's events when a test calls emit(). */
class MockWebContents extends EventEmitter {
  constructor() {
    super();
    this._url = '';
    this._destroyed = false;
    this._devTools = false;
    this.windowOpenHandler = null;
    this.navigationHistory = {
      canGoBack: jest.fn(() => false),
      canGoForward: jest.fn(() => false),
      goBack: jest.fn(),
      goForward: jest.fn(),
      goToIndex: jest.fn(),
      removeEntryAtIndex: jest.fn(),
      clear: jest.fn(),
      getAllEntries: jest.fn(() => (this._url ? [{ url: this._url, title: this._url }] : [])),
      getActiveIndex: jest.fn(() => 0),
      getEntryAtIndex: jest.fn((index) => this.navigationHistory.getAllEntries()[index] ?? null),
      restore: jest.fn(({ entries, index }) => {
        this._url = entries[index].url;
        return Promise.resolve();
      }),
    };
    this.loadURL = jest.fn((url) => {
      this._url = url;
      return Promise.resolve();
    });
    this.getURL = jest.fn(() => this._url);
    this.getTitle = jest.fn(() => this._url);
    this.reload = jest.fn();
    this.stop = jest.fn();
    this.close = jest.fn(() => { this._destroyed = true; });
    this.isDestroyed = jest.fn(() => this._destroyed);
    this.setWindowOpenHandler = jest.fn((handler) => { this.windowOpenHandler = handler; });
    this.openDevTools = jest.fn(() => { this._devTools = true; });
    this.closeDevTools = jest.fn(() => { this._devTools = false; });
    this.isDevToolsOpened = jest.fn(() => this._devTools);
    this.capturePage = jest.fn(() => Promise.resolve({ toDataURL: () => 'data:image/png;base64,frame' }));
    this.isLoading = jest.fn(() => false);
    this.isCrashed = jest.fn(() => false);
    this.invalidate = jest.fn();
    this.setBackgroundThrottling = jest.fn();
    this.focus = jest.fn();
    // webContents.debugger: attach, sendCommand, and 'message' events a test can emit.
    const dbg = new EventEmitter();
    dbg.attach = jest.fn();
    dbg.sendCommand = jest.fn(() => Promise.resolve({}));
    this.debugger = dbg;
    // Electron's own handler for page boxes (lib/browser/api/web-contents.ts), which the pane replaces.
    this.on('-run-dialog', jest.fn());
    this.mainFrame = {
      url: '',
      processId: 1,
      routingId: 1,
      parent: null,
      framesInSubtree: [],
      executeJavaScript: jest.fn(() => Promise.resolve(null)),
    };
    this.mainFrame.framesInSubtree = [this.mainFrame];
  }
}

class MockWebContentsView {
  constructor(options = {}) {
    this.options = options;
    this.webContents = new MockWebContents();
    this.bounds = null;
    this.visible = true;
    this.setBounds = jest.fn((b) => { this.bounds = b; });
    this.setVisible = jest.fn((v) => { this.visible = v; });
    MockWebContentsView.instances.push(this);
  }
}
MockWebContentsView.instances = [];

const mockApp = new MockApp();
const mockIpcMain = new MockIpcMain();
const mockIpcRenderer = new MockIpcRenderer();

module.exports = {
  BrowserWindow: MockBrowserWindow,
  WebContentsView: MockWebContentsView,
  app: mockApp,
  ipcMain: mockIpcMain,
  ipcRenderer: mockIpcRenderer,
  
  // Additional Electron modules commonly used
  dialog: {
    showOpenDialog: jest.fn(() => Promise.resolve({ canceled: false, filePaths: [] })),
    showSaveDialog: jest.fn(() => Promise.resolve({ canceled: false, filePath: '' })),
    showMessageBox: jest.fn(() => Promise.resolve({ response: 0 })),
    showErrorBox: jest.fn(),
  },
  
  Menu: {
    setApplicationMenu: jest.fn(),
    buildFromTemplate: jest.fn((template) => ({ _template: template })),
  },
  
  // A usable fake, not a bare jest.fn(): TrayManager calls setToolTip/
  // setContextMenu/isDestroyed on the instance, and a `{}` would make every
  // one of those a TypeError inside the code under test.
  Tray: jest.fn().mockImplementation(function Tray(icon) {
    this._icon = icon;
    this._toolTip = null;
    this._contextMenu = null;
    this._destroyed = false;
    this._handlers = {};
    this.setToolTip = jest.fn(function (text) { this._toolTip = text; });
    this.setContextMenu = jest.fn(function (menu) { this._contextMenu = menu; });
    this.setImage = jest.fn(function (image) { this._icon = image; });
    this.on = jest.fn(function (event, fn) { this._handlers[event] = fn; });
    this.destroy = jest.fn(function () { this._destroyed = true; });
    this.isDestroyed = jest.fn(function () { return this._destroyed; });
  }),

  // Images carry a square size and an opaque grey bitmap, enough for the
  // tray to resize, read and redraw them; createEmpty() collects the
  // representations added to it.
  nativeImage: {
    createFromPath: jest.fn(function createFromPath(p, size = 32) {
      return {
        _path: p,
        _isTemplate: false,
        _size: size,
        isEmpty: () => false,
        getSize() {
          return { width: this._size, height: this._size };
        },
        resize({ width }) {
          return createFromPath(p, width);
        },
        toBitmap() {
          return Buffer.alloc(this._size * this._size * 4, 0x80);
        },
        setTemplateImage(flag) {
          this._isTemplate = flag;
        },
      };
    }),
    createEmpty: jest.fn(() => ({
      _path: null,
      _isTemplate: false,
      _reps: [],
      isEmpty() {
        return this._reps.length === 0;
      },
      addRepresentation(rep) {
        this._reps.push(rep);
      },
      setTemplateImage(flag) {
        this._isTemplate = flag;
      },
    })),
  },

  Notification: Object.assign(
    class MockNotification extends EventEmitter {
      constructor(options = {}) {
        super();
        this.options = options;
        this.title = options.title || '';
        this.body = options.body || '';
      }
      show() {
        this.emit('show');
      }
      close() {
        this.emit('close');
      }
    },
    {
      isSupported: jest.fn(() => true),
    }
  ),
  
  nativeTheme: {
    shouldUseDarkColors: false,
    themeSource: 'system',
  },
  
  shell: {
    openExternal: jest.fn(() => Promise.resolve()),
    openPath: jest.fn(() => Promise.resolve('')),
  },
  
  clipboard: {
    writeText: jest.fn(),
    readText: jest.fn(() => ''),
  },
  
  screen: {
    getPrimaryDisplay: jest.fn(() => ({
      bounds: { x: 0, y: 0, width: 1920, height: 1080 },
      workArea: { x: 0, y: 0, width: 1920, height: 1040 },
    })),
    getAllDisplays: jest.fn(() => []),
  },
};
