// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Integration tests for GAIA Agent UI App (Electron / React+Vite)
 *
 * Validates:
 * - App configuration and structure
 * - React/TypeScript/Vite frontend structure
 * - API client completeness
 * - TypeScript type definitions
 * - Zustand store configuration
 * - React component structure
 * - Privacy-first design elements
 */

const path = require('path');
const fs = require('fs');

const CHAT_APP_PATH = path.join(__dirname, '../../src/gaia/apps/webui');

// Every theme write goes through this one module, so the callers below are
// checked for the delegation and this file for the DOM write itself.
/**
 * English UI strings, read from the locale file the components translate through.
 * A label check asserts both halves of the contract: the component wires the
 * attribute to that message key, and the English locale still says the old words.
 */
const EN_MESSAGES = (() => {
  const src = fs.readFileSync(path.join(CHAT_APP_PATH, 'src/i18n/locales/en.ts'), 'utf8');
  const messages = {};
  for (const m of src.matchAll(/^\s*'([\w.-]+)':\s*'((?:[^'\\]|\\.)*)',\s*$/gm)) {
    messages[m[1]] = m[2].replace(/\\(.)/g, '$1');
  }
  return messages;
})();

/** `content` contains `snippet` (the `t('key')` wiring), and English for `key` is `english`. */
function expectTranslated(content, snippet, key, english) {
  expect(content).toContain(snippet);
  expect(EN_MESSAGES[key]).toBe(english);
}

const themeWriter = () =>
  fs.readFileSync(path.join(CHAT_APP_PATH, 'src/utils/theme.ts'), 'utf8');

describe('Chat App Integration', () => {

  // ── App Configuration ──────────────────────────────────────────────

  describe('app configuration', () => {
    it('should have valid app.config.json with required fields', () => {
      const configPath = path.join(CHAT_APP_PATH, 'app.config.json');
      expect(fs.existsSync(configPath)).toBe(true);

      const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
      expect(config).toHaveProperty('name', 'agent-ui');
      expect(config).toHaveProperty('displayName', 'GAIA Agent UI');
      expect(config).toHaveProperty('version');
      expect(config).toHaveProperty('description');
      expect(config).toHaveProperty('window');
    });

    it('should have window dimensions suitable for chat UI', () => {
      const configPath = path.join(CHAT_APP_PATH, 'app.config.json');
      const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));

      expect(config.window.width).toBeGreaterThanOrEqual(800);
      expect(config.window.height).toBeGreaterThanOrEqual(500);

      if (config.window.minWidth) {
        expect(config.window.minWidth).toBeGreaterThanOrEqual(600);
      }
      if (config.window.minHeight) {
        expect(config.window.minHeight).toBeGreaterThanOrEqual(400);
      }
    });

    it('should have valid package.json', () => {
      const packagePath = path.join(CHAT_APP_PATH, 'package.json');
      expect(fs.existsSync(packagePath)).toBe(true);

      const pkg = JSON.parse(fs.readFileSync(packagePath, 'utf8'));
      expect(pkg).toHaveProperty('name');
      expect(pkg).toHaveProperty('version');
    });

    it('should specify devServer port matching backend default (4200)', () => {
      const configPath = path.join(CHAT_APP_PATH, 'app.config.json');
      const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));

      if (config.devServer) {
        expect(config.devServer.port).toBe(4200);
      }
    });
  });

  // ── React/Vite Project Structure ───────────────────────────────────

  describe('React/Vite project structure', () => {
    it('should have index.html as Vite entry point', () => {
      const htmlPath = path.join(CHAT_APP_PATH, 'index.html');
      expect(fs.existsSync(htmlPath)).toBe(true);
    });

    it('should have vite.config.ts', () => {
      const vitePath = path.join(CHAT_APP_PATH, 'vite.config.ts');
      expect(fs.existsSync(vitePath)).toBe(true);
    });

    it('should have tsconfig.json', () => {
      const tsconfigPath = path.join(CHAT_APP_PATH, 'tsconfig.json');
      expect(fs.existsSync(tsconfigPath)).toBe(true);
    });

    it('should have main.tsx entry point', () => {
      const mainPath = path.join(CHAT_APP_PATH, 'src/main.tsx');
      expect(fs.existsSync(mainPath)).toBe(true);
    });

    it('should have App.tsx root component', () => {
      const appPath = path.join(CHAT_APP_PATH, 'src/App.tsx');
      expect(fs.existsSync(appPath)).toBe(true);
    });

    it('should have API service module', () => {
      const apiPath = path.join(CHAT_APP_PATH, 'src/services/api.ts');
      expect(fs.existsSync(apiPath)).toBe(true);
    });

    it('should have TypeScript type definitions', () => {
      const typesPath = path.join(CHAT_APP_PATH, 'src/types/index.ts');
      expect(fs.existsSync(typesPath)).toBe(true);
    });

    it('should have Zustand store', () => {
      const storePath = path.join(CHAT_APP_PATH, 'src/stores/chatStore.ts');
      expect(fs.existsSync(storePath)).toBe(true);
    });
  });

  // ── React Components ───────────────────────────────────────────────

  describe('React components', () => {
    const requiredComponents = [
      'ChatView',
      'Sidebar',
      'NewChat',
      'Composer',
      'SetupScreen',
      'MessageBubble',
    ];

    requiredComponents.forEach(name => {
      it(`should have ${name} component (.tsx)`, () => {
        const componentPath = path.join(CHAT_APP_PATH, `src/components/${name}.tsx`);
        expect(fs.existsSync(componentPath)).toBe(true);
      });

      it(`should have ${name} CSS (.css)`, () => {
        const cssPath = path.join(CHAT_APP_PATH, `src/components/${name}.css`);
        expect(fs.existsSync(cssPath)).toBe(true);
      });
    });
  });

  // ── HTML Entry Point ───────────────────────────────────────────────

  describe('HTML entry point (index.html)', () => {
    let htmlContent;

    beforeAll(() => {
      const htmlPath = path.join(CHAT_APP_PATH, 'index.html');
      htmlContent = fs.readFileSync(htmlPath, 'utf8');
    });

    it('should have proper DOCTYPE', () => {
      expect(htmlContent).toContain('<!DOCTYPE html>');
    });

    it('should have html lang attribute', () => {
      expect(htmlContent).toMatch(/lang="en"/);
    });

    it('should have charset meta tag', () => {
      expect(htmlContent).toContain('charset="UTF-8"');
    });

    it('should have viewport meta tag', () => {
      expect(htmlContent).toContain('viewport');
    });

    it('should have GAIA title', () => {
      expect(htmlContent).toContain('<title>GAIA Agent UI</title>');
    });

    it('should have React root div', () => {
      expect(htmlContent).toContain('id="root"');
    });

    it('should load main.tsx as module', () => {
      expect(htmlContent).toContain('type="module"');
      expect(htmlContent).toContain('src="/src/main.tsx"');
    });
  });

  // ── Vite Configuration ─────────────────────────────────────────────

  describe('Vite configuration', () => {
    let viteContent;

    beforeAll(() => {
      const vitePath = path.join(CHAT_APP_PATH, 'vite.config.ts');
      viteContent = fs.readFileSync(vitePath, 'utf8');
    });

    it('should use React plugin', () => {
      expect(viteContent).toContain('react');
      expect(viteContent).toContain('@vitejs/plugin-react');
    });

    it('should proxy /api to the FastAPI backend', () => {
      expect(viteContent).toContain("'/api'");
      expect(viteContent).toContain('localhost:4200');
    });

    it('should NOT use port 4001 (reserved)', () => {
      expect(viteContent).not.toContain('4001');
    });

    it('should set relative base for Electron compatibility', () => {
      expect(viteContent).toContain("base: './'");
    });
  });

  // ── API Service Validation ─────────────────────────────────────────

  describe('API service (src/services/api.ts)', () => {
    let apiContent;

    beforeAll(() => {
      const apiPath = path.join(CHAT_APP_PATH, 'src/services/api.ts');
      apiContent = fs.readFileSync(apiPath, 'utf8');
    });

    it('should define API_BASE via getApiBase utility (which returns /api for non-file: origins)', () => {
      expect(apiContent).toContain('getApiBase');
      expect(apiContent).toContain("from '../utils/apiBase'");
    });

    it('should have system status endpoint function', () => {
      expect(apiContent).toContain('getSystemStatus');
      expect(apiContent).toContain('/system/status');
    });

    it('should have session CRUD functions', () => {
      expect(apiContent).toContain('listSessions');
      expect(apiContent).toContain('createSession');
      expect(apiContent).toContain('updateSession');
      expect(apiContent).toContain('deleteSession');
    });

    it('should have message retrieval function', () => {
      expect(apiContent).toContain('getMessages');
    });

    it('should have session export function', () => {
      expect(apiContent).toContain('exportSession');
    });

    it('should have streaming chat function with abort support', () => {
      expect(apiContent).toContain('sendMessageStream');
      expect(apiContent).toContain('AbortController');
      expect(apiContent).toContain('getReader');
      expect(apiContent).toContain('TextDecoder');
    });

    it('should parse SSE data format', () => {
      expect(apiContent).toContain("data: ");
      expect(apiContent).toContain('JSON.parse');
    });

    it('should handle streaming event types (chunk, done, error)', () => {
      expect(apiContent).toContain("'chunk'");
      expect(apiContent).toContain("'done'");
      expect(apiContent).toContain("'error'");
      expect(apiContent).toContain('onChunk');
      expect(apiContent).toContain('onDone');
      expect(apiContent).toContain('onError');
    });

    it('should route policy_alert as an agent activity event', () => {
      expect(apiContent).toContain('AGENT_EVENT_TYPES');
      expect(apiContent).toContain("'policy_alert'");
      expect(apiContent).toContain('callbacks.onAgentEvent(event)');
    });

    it('should have document management functions', () => {
      expect(apiContent).toContain('listDocuments');
      expect(apiContent).toContain('uploadDocumentByPath');
      expect(apiContent).toContain('deleteDocument');
    });

    it('should have document attachment functions', () => {
      expect(apiContent).toContain('attachDocument');
      expect(apiContent).toContain('detachDocument');
    });

    it('should use proper HTTP methods', () => {
      // apiFetch uses method as first arg: apiFetch('POST', ...), apiFetch('PUT', ...), etc.
      // The SSE streaming code also uses method: 'POST' directly in fetch options.
      expect(apiContent).toContain("'POST'");
      expect(apiContent).toContain("'PUT'");
      expect(apiContent).toContain("'DELETE'");
      expect(apiContent).toContain("'GET'");
    });

    it('should have copyright and license header', () => {
      expect(apiContent).toContain('Copyright');
      expect(apiContent).toContain('SPDX-License-Identifier');
    });
  });

  // ── TypeScript Type Definitions ────────────────────────────────────

  describe('TypeScript types (src/types/index.ts)', () => {
    let typesContent;

    beforeAll(() => {
      const typesPath = path.join(CHAT_APP_PATH, 'src/types/index.ts');
      typesContent = fs.readFileSync(typesPath, 'utf8');
    });

    it('should define Session interface', () => {
      expect(typesContent).toContain('interface Session');
      expect(typesContent).toContain('id: string');
      expect(typesContent).toContain('title: string');
      expect(typesContent).toContain('model: string');
      expect(typesContent).toContain('document_ids: string[]');
    });

    it('should define Message interface', () => {
      expect(typesContent).toContain('interface Message');
      expect(typesContent).toContain('role:');
      expect(typesContent).toContain('content: string');
    });

    it('should define SourceInfo interface', () => {
      expect(typesContent).toContain('interface SourceInfo');
      expect(typesContent).toContain('document_id: string');
      expect(typesContent).toContain('score: number');
    });

    it('should define Document interface', () => {
      expect(typesContent).toContain('interface Document');
      expect(typesContent).toContain('filename: string');
      expect(typesContent).toContain('filepath: string');
      expect(typesContent).toContain('chunk_count: number');
    });

    it('should define SystemStatus interface', () => {
      expect(typesContent).toContain('interface SystemStatus');
      expect(typesContent).toContain('lemonade_running: boolean');
      expect(typesContent).toContain('model_loaded:');
    });

    it('should define StreamEvent interface', () => {
      // Stream types live in their own module, re-exported from index.ts.
      expect(typesContent).toContain("export * from './stream';");
      const streamContent = fs.readFileSync(path.join(CHAT_APP_PATH, 'src/types/stream.ts'), 'utf8');
      expect(streamContent).toContain('interface StreamEvent');
      expect(streamContent).toContain("'chunk'");
      expect(streamContent).toContain("'done'");
      expect(streamContent).toContain("'error'");
      expect(streamContent).toContain("'policy_alert'");
      expect(streamContent).toContain('rule_ids?: string[]');
      expect(streamContent).toContain('policy_version?: string');
      expect(streamContent).toContain('receipt_id?: string');
    });
  });

  // ── Zustand Store Validation ───────────────────────────────────────

  describe('Zustand chat store', () => {
    let storeContent;

    beforeAll(() => {
      const storePath = path.join(CHAT_APP_PATH, 'src/stores/chatStore.ts');
      storeContent = fs.readFileSync(storePath, 'utf8');
    });

    it('should use zustand create', () => {
      expect(storeContent).toContain("from 'zustand'");
      expect(storeContent).toContain('create<');
    });

    it('should manage session state', () => {
      expect(storeContent).toContain('sessions:');
      expect(storeContent).toContain('currentSessionId:');
      expect(storeContent).toContain('setSessions');
      expect(storeContent).toContain('setCurrentSession');
      expect(storeContent).toContain('addSession');
      expect(storeContent).toContain('removeSession');
    });

    it('should manage message state', () => {
      expect(storeContent).toContain('messages:');
      expect(storeContent).toContain('setMessages');
      expect(storeContent).toContain('addMessage');
    });

    it('should manage streaming state', () => {
      expect(storeContent).toContain('isStreaming');
      expect(storeContent).toContain('streamingContent');
      expect(storeContent).toContain('setStreaming');
      expect(storeContent).toContain('clearStreamContent');
    });

    it('should manage document state', () => {
      expect(storeContent).toContain('documents:');
      expect(storeContent).toContain('setDocuments');
    });

    it('should manage UI state (theme, modals)', () => {
      expect(storeContent).toContain('theme:');
      expect(storeContent).toContain('showDocLibrary');
      expect(storeContent).toContain('settingsSection:');
      expect(storeContent).toContain('setThemePreference');
    });

    it('should support dark theme via data-theme attribute', () => {
      expect(storeContent).toMatch(/applyTheme\(/);
      expect(themeWriter()).toContain('data-theme');
    });

    it('should persist theme to localStorage', () => {
      expect(storeContent).toContain('localStorage');
      expect(storeContent).toContain('gaia-chat-theme');
    });

    it('should export useChatStore hook', () => {
      expect(storeContent).toContain('export const useChatStore');
    });
  });

  // ── App Component ──────────────────────────────────────────────────

  describe('App root component', () => {
    let appContent;

    beforeAll(() => {
      const appPath = path.join(CHAT_APP_PATH, 'src/App.tsx');
      appContent = fs.readFileSync(appPath, 'utf8');
    });

    it('should import required components', () => {
      expect(appContent).toContain('Sidebar');
      expect(appContent).toContain('ChatView');
      expect(appContent).toContain("import { NewChat, type ChatOrigin } from './components/NewChat'");
      expect(appContent).toContain("import { SetupScreen } from './components/SetupScreen'");
      expect(appContent).toContain("import { SettingsDialog } from './components/settings/SettingsDialog'");
    });

    it('should use Zustand chat store', () => {
      expect(appContent).toContain('useChatStore');
    });

    it('should use API service', () => {
      expect(appContent).toContain("from './services/api'");
    });

    it('should load sessions on mount', () => {
      expect(appContent).toContain('useEffect');
      expect(appContent).toContain('listSessions');
    });

    it('should handle new chat creation', () => {
      expect(appContent).toContain('const newChat = useCallback(');
      // The session is created lazily, on the first message of an empty chat.
      expect(appContent).toContain('const startChat = useCallback(');
      expect(appContent).toContain('api.createSession(');
    });

    it('should render the empty-chat screen (NewChat) when no session is active', () => {
      expect(appContent).toMatch(
        /currentSessionId \? \(\s*<ChatView[^>]*\/>\s*\) : \(\s*<NewChat [^>]*onSend=\{startChat\}[^>]*\/>/
      );
    });

    it('should render ChatView when a session is active', () => {
      expect(appContent).toContain('ChatView');
      expect(appContent).toContain('sessionId=');
    });

    it('should conditionally render DocumentLibrary', () => {
      expect(appContent).toContain('showDocLibrary');
      expect(appContent).toContain('DocumentLibrary');
    });

    it('should conditionally render SettingsDialog', () => {
      expect(appContent).toContain('useChatStore((s) => s.settingsSection)');
      expect(appContent).toContain('{settingsSection && <SettingsDialog');
    });

    it('should render SetupScreen when first-run setup is needed', () => {
      expect(appContent).toContain('<SetupScreen');
    });
  });

  // ── Package Dependencies ───────────────────────────────────────────

  describe('package dependencies', () => {
    let pkg;

    beforeAll(() => {
      const packagePath = path.join(CHAT_APP_PATH, 'package.json');
      pkg = JSON.parse(fs.readFileSync(packagePath, 'utf8'));
    });

    it('should have React as dependency', () => {
      expect(pkg.devDependencies.react).toBeDefined();
      expect(pkg.devDependencies['react-dom']).toBeDefined();
    });

    it('should have Zustand for state management', () => {
      expect(pkg.devDependencies.zustand).toBeDefined();
    });

    it('should have lucide-react for icons', () => {
      expect(pkg.devDependencies['lucide-react']).toBeDefined();
    });

    it('should have TypeScript as devDependency', () => {
      expect(pkg.devDependencies.typescript).toBeDefined();
    });

    it('should have Vite as devDependency', () => {
      expect(pkg.devDependencies.vite).toBeDefined();
    });

    it('should have Vite React plugin', () => {
      expect(pkg.devDependencies['@vitejs/plugin-react']).toBeDefined();
    });

    it('should have React type definitions', () => {
      expect(pkg.devDependencies['@types/react']).toBeDefined();
      expect(pkg.devDependencies['@types/react-dom']).toBeDefined();
    });

    it('should have build script', () => {
      expect(pkg.scripts.build).toBeDefined();
      expect(pkg.scripts.build).toContain('vite build');
    });

    it('should have dev script', () => {
      expect(pkg.scripts.dev).toBeDefined();
      expect(pkg.scripts.dev).toContain('vite');
    });

    it('should use ES modules (type: module)', () => {
      expect(pkg.type).toBe('module');
    });
  });

  // ── Additional Components ──────────────────────────────────────────

  describe('additional components', () => {
    const additionalComponents = [
      'DocumentLibrary',
      'FileBrowser',
      'MemoryDashboard',
      'ScheduleManager',
      'MobileAccessModal',
      'settings/SettingsDialog',
    ];

    additionalComponents.forEach(name => {
      it(`should have ${name} component (.tsx)`, () => {
        const componentPath = path.join(CHAT_APP_PATH, `src/components/${name}.tsx`);
        expect(fs.existsSync(componentPath)).toBe(true);
      });

      it(`should have ${name} CSS (.css)`, () => {
        const cssPath = path.join(CHAT_APP_PATH, `src/components/${name}.css`);
        expect(fs.existsSync(cssPath)).toBe(true);
      });
    });

    const settingsSections = [
      'GeneralSettings',
      'ModelSettings',
      'PermissionsSettings',
      'SkillsSettings',
      'ConnectorsPane',
      'MemorySettings',
      'PrivacySettings',
      'AdvancedSettings',
    ];

    settingsSections.forEach(name => {
      it(`should have ${name} settings section (.tsx)`, () => {
        const sectionPath = path.join(CHAT_APP_PATH, `src/components/settings/${name}.tsx`);
        expect(fs.existsSync(sectionPath)).toBe(true);
      });
    });
  });

  // ── main.tsx Entry Point Validation ─────────────────────────────────

  describe('main.tsx entry point', () => {
    let mainContent;

    beforeAll(() => {
      const mainPath = path.join(CHAT_APP_PATH, 'src/main.tsx');
      mainContent = fs.readFileSync(mainPath, 'utf8');
    });

    it('should import React', () => {
      expect(mainContent).toContain("import React");
    });

    it('should use ReactDOM.createRoot', () => {
      expect(mainContent).toContain('createRoot');
      expect(mainContent).toContain("getElementById('root')");
    });

    it('should wrap App in StrictMode', () => {
      expect(mainContent).toContain('StrictMode');
    });

    it('should import global styles', () => {
      expect(mainContent).toContain("./styles/index.css");
    });

    it('should apply saved theme on load', () => {
      expect(mainContent).toContain('gaia-chat-theme');
      expect(mainContent).toMatch(/applyTheme\(/);
      expect(themeWriter()).toContain('data-theme');
    });

    it('should have copyright header', () => {
      expect(mainContent).toContain('Copyright');
      expect(mainContent).toContain('SPDX-License-Identifier');
    });
  });

  // ── Styles ──────────────────────────────────────────────────────────

  describe('styles', () => {
    it('should have global index.css stylesheet', () => {
      const cssPath = path.join(CHAT_APP_PATH, 'src/styles/index.css');
      expect(fs.existsSync(cssPath)).toBe(true);
    });
  });

  // ── Zustand Store Advanced Validation ───────────────────────────────

  describe('Zustand store advanced', () => {
    let storeContent;

    beforeAll(() => {
      const storePath = path.join(CHAT_APP_PATH, 'src/stores/chatStore.ts');
      storeContent = fs.readFileSync(storePath, 'utf8');
    });

    it('should have updateSessionInList for inline editing', () => {
      expect(storeContent).toContain('updateSessionInList');
    });

    it('should clear currentSessionId when active session is removed', () => {
      // removeSession should reset currentSessionId if it matches
      expect(storeContent).toContain('currentSessionId === id ? null');
    });

    it('should clear messages when active session is removed', () => {
      // removeSession should clear messages if removing the active session
      expect(storeContent).toContain('currentSessionId === id ? []');
    });

    it('should follow the OS theme by default', () => {
      // Pinned to the fallback argument itself -- a looser line-level match
      // also hits the `'light' | 'dark'` annotation and passes on any default.
      expect(storeContent).toMatch(/['"]gaia-chat-theme['"]\s*,\s*['"]system['"]/);
    });

    it('should have setShowDocLibrary and open/close settings actions', () => {
      expect(storeContent).toContain('setShowDocLibrary');
      expect(storeContent).toContain('openSettings:');
      expect(storeContent).toContain('closeSettings:');
    });
  });

  // ── App Component Advanced ──────────────────────────────────────────

  describe('App component advanced', () => {
    let appContent;

    beforeAll(() => {
      const appPath = path.join(CHAT_APP_PATH, 'src/App.tsx');
      appContent = fs.readFileSync(appPath, 'utf8');
    });

    it('starts a chat with the prompt and tracks its originating composer', () => {
      // File Browser can also pass its own selection. The composer still owns its origin.
      expect(appContent).toMatch(/const startChat = useCallback\(async \(text: string, origin\?: ChatOrigin\b/);
      expect(appContent).toContain('origin ? undefined : reserveExternalChoices(documents)');
      expect(appContent).toContain('origin.sessionId = session.id');
    });

    it('should pass prompt handler to child components', () => {
      expect(appContent).toMatch(/<NewChat [^>]*onSend=\{startChat\}[^>]*\/>/);
    });

    it('should use useCallback for memoized handlers', () => {
      expect(appContent).toContain('useCallback');
    });

    it('should have copyright header', () => {
      expect(appContent).toContain('Copyright');
      expect(appContent).toContain('SPDX-License-Identifier');
    });
  });

  // ── API Service Error Handling ──────────────────────────────────────

  describe('API service error handling', () => {
    let apiContent;

    beforeAll(() => {
      const apiPath = path.join(CHAT_APP_PATH, 'src/services/api.ts');
      apiContent = fs.readFileSync(apiPath, 'utf8');
    });

    it('should handle AbortError gracefully in streaming', () => {
      expect(apiContent).toContain('AbortError');
    });

    it('should handle missing response body in streaming', () => {
      expect(apiContent).toContain('No response body');
    });

    it('should use content-type JSON headers for POST/PUT', () => {
      expect(apiContent).toContain("'Content-Type': 'application/json'");
    });

    it('should use signal for abort support in streaming fetch', () => {
      expect(apiContent).toContain('signal: controller.signal');
    });
  });

  // ── Package Electron Configuration ──────────────────────────────────

  describe('package Electron configuration', () => {
    let pkg;

    beforeAll(() => {
      const packagePath = path.join(CHAT_APP_PATH, 'package.json');
      pkg = JSON.parse(fs.readFileSync(packagePath, 'utf8'));
    });

    it('should have main field pointing to Electron entry', () => {
      expect(pkg.main).toBeDefined();
      // main can be .js or .cjs (CommonJS for Electron compatibility with ESM package)
      expect(pkg.main).toMatch(/main\.(c?js)$/);
    });

    it('should have Electron as devDependency', () => {
      expect(pkg.devDependencies.electron).toBeDefined();
    });

    it('should have package script for Electron packaging', () => {
      expect(pkg.scripts.package).toBeDefined();
      expect(pkg.scripts.package).toContain('build');
    });

    it('should have platform-specific packaging scripts', () => {
      // Uses electron-builder (not electron-forge)
      expect(pkg.scripts['package:win']).toBeDefined();
      expect(pkg.scripts['package:mac']).toBeDefined();
      expect(pkg.scripts['package:linux']).toBeDefined();
    });

    it('should have start script for Electron dev', () => {
      expect(pkg.scripts.start).toBeDefined();
      expect(pkg.scripts.start).toContain('electron');
    });

    it('should have electron-builder as devDependency', () => {
      expect(pkg.devDependencies['electron-builder']).toBeDefined();
    });

    it('should have electron-builder config file', () => {
      const builderConfig = path.join(CHAT_APP_PATH, 'electron-builder.yml');
      expect(fs.existsSync(builderConfig)).toBe(true);
    });
  });

  // ── Security Checks ────────────────────────────────────────────────

  describe('security', () => {
    it('should not contain hardcoded secrets', () => {
      const filesToCheck = [
        'src/services/api.ts',
        'src/stores/chatStore.ts',
        'src/App.tsx',
      ];

      const secretPatterns = [
        /api[_-]?key\s*[:=]\s*["'][^"']+["']/i,
        /secret\s*[:=]\s*["'][^"']+["']/i,
        /password\s*[:=]\s*["'][^"']+["']/i,
      ];

      filesToCheck.forEach(file => {
        const filePath = path.join(CHAT_APP_PATH, file);
        if (fs.existsSync(filePath)) {
          const content = fs.readFileSync(filePath, 'utf8');
          secretPatterns.forEach(pattern => {
            expect(content).not.toMatch(pattern);
          });
        }
      });
    });

    it('should not reference port 4001 (reserved)', () => {
      const filesToCheck = [
        'src/services/api.ts',
        'vite.config.ts',
        'app.config.json',
      ];

      filesToCheck.forEach(file => {
        const filePath = path.join(CHAT_APP_PATH, file);
        if (fs.existsSync(filePath)) {
          const content = fs.readFileSync(filePath, 'utf8');
          expect(content).not.toContain(':4001');
        }
      });
    });

    it('should not use eval() or Function constructor in source', () => {
      const tsFiles = [
        'src/services/api.ts',
        'src/stores/chatStore.ts',
        'src/App.tsx',
      ];

      tsFiles.forEach(file => {
        const filePath = path.join(CHAT_APP_PATH, file);
        if (fs.existsSync(filePath)) {
          const content = fs.readFileSync(filePath, 'utf8');
          expect(content).not.toMatch(/\beval\s*\(/);
          expect(content).not.toMatch(/new\s+Function\s*\(/);
        }
      });
    });
  });

  // ── Responsive Design & Accessibility ─────────────────────────────

  describe('responsive design', () => {
    let indexCss;

    beforeAll(() => {
      const cssPath = path.join(CHAT_APP_PATH, 'src/styles/index.css');
      indexCss = fs.readFileSync(cssPath, 'utf8');
    });

    it('should have mobile breakpoint at 768px', () => {
      expect(indexCss).toContain('max-width: 768px');
    });

    it('should have small mobile breakpoint at 480px', () => {
      expect(indexCss).toContain('max-width: 480px');
    });

    it('should have sidebar toggle button for mobile', () => {
      expect(indexCss).toContain('.sidebar-toggle');
    });

    it('should have sidebar overlay for mobile', () => {
      expect(indexCss).toContain('.sidebar-overlay');
    });

    it('should have focus-visible indicators for accessibility', () => {
      expect(indexCss).toContain(':focus-visible');
    });

    it('should position sidebar fixed on mobile', () => {
      expect(indexCss).toContain('position: fixed');
    });

    it('should have sidebar slide transform on mobile', () => {
      const sidebarCss = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/components/Sidebar.css'),
        'utf8'
      );
      const mobile = sidebarCss.slice(sidebarCss.indexOf('@media (max-width: 768px)'));
      expect(sidebarCss).toContain('@media (max-width: 768px)');
      expect(mobile).toContain('position: fixed');
      expect(mobile).toContain('translateX(-100%)');
      expect(mobile).toContain('translateX(0)');
    });
  });

  describe('empty chat screen (NewChat)', () => {
    let newChatContent;
    let newChatCss;

    beforeAll(() => {
      newChatContent = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/components/NewChat.tsx'),
        'utf8'
      );
      newChatCss = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/components/NewChat.css'),
        'utf8'
      );
    });

    it('should render only the composer, focused and ready to type', () => {
      expect(newChatContent).toContain('<Composer');
      expect(newChatContent).toContain('autoFocus');
      expectTranslated(newChatContent, "aria-label={t('newChat.label')}", 'newChat.label', 'New chat');
    });

    it('should surface a failed chat start as an alert', () => {
      expect(newChatContent).toContain('await onSend(message, origin)');
      expect(newChatContent).toContain('role="alert"');
    });

    it('should size the composer to the content column on any width', () => {
      expect(newChatCss).toContain('.new-chat {');
      expect(newChatCss).toContain('.new-chat-inner {');
      expect(newChatCss).toContain('width: 100%');
      expect(newChatCss).toContain('max-width: var(--content-w)');
      expect(newChatCss).toContain('.new-chat-error');
    });
  });

  describe('responsive chat view', () => {
    let chatCss;

    beforeAll(() => {
      const cssPath = path.join(CHAT_APP_PATH, 'src/components/ChatView.css');
      chatCss = fs.readFileSync(cssPath, 'utf8');
    });

    it('should reduce padding on mobile', () => {
      expect(chatCss).toMatch(
        /@media \(max-width: 768px\)\s*\{[\s\S]{0,200}?\.messages-column,\s*\.input-column\s*\{\s*padding:/
      );
    });
  });

  // ── Sidebar Enhancements ──────────────────────────────────────────

  describe('sidebar enhancements', () => {
    let sidebarContent;

    beforeAll(() => {
      const sidebarPath = path.join(CHAT_APP_PATH, 'src/components/Sidebar.tsx');
      sidebarContent = fs.readFileSync(sidebarPath, 'utf8');
    });

    it('should have keyboard accessibility on session items', () => {
      // Session rows are native buttons, so Tab/Enter/Space work without handlers.
      expect(sidebarContent).toMatch(
        /<button\s+ref=\{mainRef\}\s+type="button"\s+id=\{rowId\}\s+className="sb-row-main"\s+onClick=\{\(\) => onSelect\(session\.id\)\}/
      );
      expect(sidebarContent).not.toContain('role="button"');
    });

    it('should have accessible names on sidebar buttons', () => {
      expectTranslated(sidebarContent, "title={t.hint(t('sidebar.newChat'), formatShortcut(newChatShortcut()))}", 'sidebar.newChat', 'New chat');
      expectTranslated(sidebarContent, "aria-label={t('sidebar.settings')}", 'sidebar.settings', 'Settings');
      expectTranslated(sidebarContent, "aria-label={t('sidebar.search')}", 'sidebar.search', 'Search chats');
      expectTranslated(sidebarContent, "aria-label={isCollapsed ? t('sidebar.expand') : t('sidebar.collapse')}", 'sidebar.expand', 'Expand sidebar');
      expect(EN_MESSAGES['sidebar.collapse']).toBe('Collapse sidebar');
    });

    it('should have ARIA labels on session actions', () => {
      expectTranslated(sidebarContent, "aria-label={t('row.deleteAria', { title: shownTitle })}", 'row.deleteAria', 'Delete {title}');
      expectTranslated(sidebarContent, '<nav className="sb-list" id="sb-chat-list" aria-label={t(\'sidebar.recent\')}>', 'sidebar.recent', 'Recent chats');
    });

    it('should have aria-current on active session', () => {
      expect(sidebarContent).toContain('aria-current');
    });

    it('should start a pending delete on one click and offer Undo', () => {
      // One click hides the row and waits on Undo; no second click deletes.
      expect(sidebarContent).toContain('onClick={() => onDelete(session.id)}');
      expectTranslated(sidebarContent, "t('sidebar.chatDeleted')", 'sidebar.chatDeleted', 'Chat deleted');
      expect(sidebarContent).toContain('CHAT_DELETE_UNDO_MS');
    });

    it('should commit the pending delete after the Undo timeout', () => {
      expect(sidebarContent).toContain('setTimeout');
      expect(sidebarContent).toContain('CHAT_DELETE_UNDO_MS');
      expect(fs.readFileSync(path.join(CHAT_APP_PATH, 'src/utils/undo.ts'), 'utf8')).toContain('export const CHAT_DELETE_UNDO_MS = 10000;');
    });

    it('should auto-close sidebar on mobile after selection', () => {
      expect(sidebarContent).toContain('window.innerWidth <= MOBILE_MAX_PX');
      expect(fs.readFileSync(path.join(CHAT_APP_PATH, 'src/utils/constants.ts'), 'utf8')).toContain('export const MOBILE_MAX_PX = 768;');
      expect(sidebarContent).toContain('setSidebarOpen(false)');
    });

    it('should support sidebar open/close class', () => {
      expect(sidebarContent).toContain("sidebarOpen ? ' is-open' : ''");
    });

    it('should have search with aria-label', () => {
      expectTranslated(sidebarContent, "aria-label={t.hint(t('sidebar.search'), formatShortcut('Mod+K'))}", 'sidebar.search', 'Search chats');
    });
  });

  describe('sidebar CSS enhancements', () => {
    let sidebarCss;

    beforeAll(() => {
      const cssPath = path.join(CHAT_APP_PATH, 'src/components/Sidebar.css');
      sidebarCss = fs.readFileSync(cssPath, 'utf8');
    });

    it('should have the deleted-chat Undo toast style', () => {
      expect(sidebarCss).toContain('.sb-delete-toast');
      expect(sidebarCss).not.toContain('.sb-row-delete.is-confirm');
    });

    it('should have focus-visible style on session items', () => {
      // Session rows are <button>s, covered by the global button focus ring.
      const indexCss = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/styles/index.css'),
        'utf8'
      );
      expect(indexCss).toContain('button:focus-visible');
      expect(sidebarCss).not.toMatch(/\.sb-row-main:focus(-visible)?\s*\{[^}]*outline:\s*none/);
    });
  });

  // ── App Sidebar Toggle ────────────────────────────────────────────

  describe('App sidebar toggle', () => {
    let appContent;

    beforeAll(() => {
      const appPath = path.join(CHAT_APP_PATH, 'src/App.tsx');
      appContent = fs.readFileSync(appPath, 'utf8');
    });

    it('should import Menu icon for hamburger', () => {
      expect(appContent).toContain('Menu');
      expect(appContent).toContain('lucide-react');
    });

    it('should have sidebar toggle button', () => {
      expect(appContent).toContain('sidebar-toggle');
      expect(appContent).toContain('toggleSidebar');
    });

    it('should have sidebar overlay for mobile', () => {
      expect(appContent).toContain('sidebar-overlay');
    });

    it('should auto-restore sidebar on resize to desktop', () => {
      expect(appContent).toContain('window.matchMedia?.(`(max-width: ${MOBILE_MAX_PX}px)`)');
      expect(fs.readFileSync(path.join(CHAT_APP_PATH, 'src/utils/constants.ts'), 'utf8')).toContain('export const MOBILE_MAX_PX = 768;');
      expect(appContent).toContain('setSidebarOpen(!mq.matches)');
      expect(appContent).toContain("mq.addEventListener('change', sync)");
    });

    it('should close sidebar on mobile after creating new chat', () => {
      expect(appContent).toContain('setSidebarOpen(false)');
    });
  });

  // ── Zustand Store UI State ────────────────────────────────────────

  describe('Zustand store UI state', () => {
    let storeContent;

    beforeAll(() => {
      const storePath = path.join(CHAT_APP_PATH, 'src/stores/chatStore.ts');
      storeContent = fs.readFileSync(storePath, 'utf8');
    });

    it('should have sidebarOpen state', () => {
      expect(storeContent).toContain('sidebarOpen');
    });

    it('should have toggleSidebar action', () => {
      expect(storeContent).toContain('toggleSidebar');
    });

    it('should have setSidebarOpen action', () => {
      expect(storeContent).toContain('setSidebarOpen');
    });

    it('should have isLoadingMessages state', () => {
      expect(storeContent).toContain('isLoadingMessages');
    });

    it('should have setLoadingMessages action', () => {
      expect(storeContent).toContain('setLoadingMessages');
    });

    it('should default sidebarOpen based on window width', () => {
      // sidebarOpen uses responsive default: window.innerWidth > MOBILE_MAX_PX (768)
      expect(storeContent).toContain('sidebarOpen:');
      expect(storeContent).toMatch(/sidebarOpen.*window\.innerWidth\s*>\s*MOBILE_MAX_PX|sidebarOpen:\s*true/);
      expect(fs.readFileSync(path.join(CHAT_APP_PATH, 'src/utils/constants.ts'), 'utf8')).toContain('export const MOBILE_MAX_PX = 768;');
    });

    it('should default isLoadingMessages to false', () => {
      expect(storeContent).toContain('isLoadingMessages: false');
    });
  });

  // ── ChatView Enhancements ─────────────────────────────────────────

  describe('ChatView enhancements', () => {
    let chatContent;
    let dropContent;

    beforeAll(() => {
      const chatPath = path.join(CHAT_APP_PATH, 'src/components/ChatView.tsx');
      chatContent = fs.readFileSync(chatPath, 'utf8');
      dropContent = fs.readFileSync(path.join(CHAT_APP_PATH, 'src/hooks/useFileDrop.ts'), 'utf8');
    });

    it('should prompt differently on an empty chat, a reply, and during a running reply', () => {
      expectTranslated(chatContent, "messages.length === 0 ? t('composer.placeholder') : t('composer.reply')}", 'composer.placeholder', 'Ask GAIA anything');
      expect(EN_MESSAGES['composer.reply']).toBe('Reply to GAIA');
      // A waiting question outranks the queue: the box answers it.
      expect(chatContent).toContain('placeholder={answeringId');
      expect(chatContent).toContain("? t('composer.answerQuestion')");
      expect(chatContent).toContain(': isStreaming');
      expectTranslated(chatContent, "? t('composer.queueNext')", 'composer.queueNext', 'Queue your next message');
    });

    it('should use the shared Composer for input', () => {
      expect(chatContent).toContain("import { Composer } from './Composer'");
      expect(chatContent).toContain('<Composer');
      expect(chatContent).toContain('onStop={handleStop}');
    });

    it('should show loading skeleton during message fetch', () => {
      expect(chatContent).toContain('isLoadingMessages');
      expect(chatContent).toContain('skeleton-messages');
    });

    it('should have drag-and-drop with visual overlay', () => {
      expect(chatContent).toContain('isDragOver');
      expect(chatContent).toContain('drag-overlay');
      expectTranslated(chatContent, "{t('chat.dropOverlay')}", 'chat.dropOverlay', 'Drop files to add them to this chat');
    });

    it('should auto-upload dropped files', () => {
      const chatDocuments = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/utils/chatDocuments.ts'),
        'utf8'
      );
      expect(chatContent).toContain('{...dropTarget}');
      expect(dropContent).toContain('addDroppedFiles(sessionId');
      expect(chatDocuments).toContain('api.uploadDocumentBlob(file)');
    });

    it('should have drag active CSS class', () => {
      expect(chatContent).toContain('drag-active');
    });

    it('should handle dragLeave to reset overlay', () => {
      expect(dropContent).toContain('onDragLeave: handleDragLeave');
      expect(dropContent).toContain('setIsDragOver(false)');
    });

    it('should have ARIA labels on input and buttons', () => {
      const composerContent = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/components/Composer.tsx'),
        'utf8'
      );
      expectTranslated(composerContent, "aria-label={t('composer.message')}", 'composer.message', 'Message');
      expectTranslated(composerContent, "aria-label={t('composer.send')}", 'composer.send', 'Send');
      expectTranslated(composerContent, "aria-label={t('composer.stop')}", 'composer.stop', 'Stop');
      expectTranslated(composerContent, "aria-label={t('composer.attach')}", 'composer.attach', 'Attach files');
      expectTranslated(chatContent, "aria-label={t('chat.titleLabel')}", 'chat.titleLabel', 'Chat title');
      expectTranslated(chatContent, "aria-label={t('chat.exportLabel')}", 'chat.exportLabel', 'Export chat');
      expectTranslated(chatContent, "aria-label={t('chat.browseFiles')}", 'chat.browseFiles', 'Browse files on this PC');
    });
  });

  describe('Policy alert UI coverage', () => {
    let notificationCss;
    let agentTypesContent;

    beforeAll(() => {
      notificationCss = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/components/NotificationCenter.css'),
        'utf8'
      );
      agentTypesContent = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/types/agent.ts'),
        'utf8'
      );
    });

    it('should model policy notifications separately from permission prompts', () => {
      expect(agentTypesContent).toContain("| 'policy_alert'");
      expect(agentTypesContent).toContain('decision?: string');
      expect(agentTypesContent).toContain('reason?: string');
      expect(agentTypesContent).toContain('ruleIds?: string[]');
      expect(agentTypesContent).toContain('policyVersion?: string');
      expect(agentTypesContent).toContain('receiptId?: string');
    });

    it('should style policy notifications distinctly from permission requests', () => {
      expect(notificationCss).toContain('.notification-item.notif-type-policy');
      expect(notificationCss).toContain('.notif-type-policy .notification-icon');
      expect(notificationCss).toContain('.notification-policy-details');
      expect(notificationCss).toContain('.notification-policy-reason');
    });
  });

  describe('ChatView CSS enhancements', () => {
    let chatCss;

    beforeAll(() => {
      const cssPath = path.join(CHAT_APP_PATH, 'src/components/ChatView.css');
      chatCss = fs.readFileSync(cssPath, 'utf8');
    });

    it('should have drag overlay styles', () => {
      expect(chatCss).toContain('.drag-overlay');
      expect(chatCss).toContain('.drag-active');
    });

    it('fades a long chat title at its end instead of cutting it with "…"', () => {
      expect(chatCss).not.toContain('text-overflow: ellipsis');
      expect(chatCss).toContain('animation: fade-cut-inline');
    });

    it('should use the native browser caret instead of a custom block cursor', () => {
      const composerCss = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/components/Composer.css'),
        'utf8'
      );
      expect(composerCss).toContain('.composer-input');
      for (const css of [chatCss, composerCss]) {
        expect(css).not.toContain('.input-cursor');
        expect(css).not.toMatch(/caret-color:\s*transparent/);
      }
    });
  });

  // ── MessageBubble Enhancements ────────────────────────────────────

  describe('MessageBubble enhancements', () => {
    let msgContent;

    beforeAll(() => {
      const msgPath = path.join(CHAT_APP_PATH, 'src/components/MessageBubble.tsx');
      msgContent = fs.readFileSync(msgPath, 'utf8');
    });

    it('should detect error messages', () => {
      const answerErrors = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/utils/answerErrors.core.ts'),
        'utf8'
      );
      expect(msgContent).toContain('isErrorContent');
      expect(answerErrors).toContain('export function isErrorContent');
      expect(answerErrors).toContain("startsWith('error:')");
    });

    it('should render error banner with AlertTriangle icon', () => {
      expect(msgContent).toContain('AlertTriangle');
      expect(msgContent).toContain('error-banner');
      // A failure GAIA can name is headed with its cause; the rest keep the generic line.
      expectTranslated(msgContent, ": 'msg.error')", 'msg.error', 'Something went wrong');
      expect(msgContent).toContain('failedTurn.${failedTurn.kind}.title');
    });

    it('should apply error CSS class to error messages', () => {
      expect(msgContent).toContain('msg-error');
    });

    it('should have copy feedback with Check icon', () => {
      expect(msgContent).toContain("import { Copy, Check");
      expect(msgContent).toContain("import { useCopyFeedback } from '../hooks/useCopyFeedback'");
      expect(msgContent).toContain("copyState === 'copied' ? <Check");
    });

    it('should reset copy state after timeout', () => {
      const hook = fs.readFileSync(path.join(CHAT_APP_PATH, 'src/hooks/useCopyFeedback.ts'), 'utf8');
      expect(hook).toContain('COPIED_MS = 2000');
      expect(hook).toContain("setTimeout(() => setState('idle'), ms)");
    });

    it('should show Copied text in copy button', () => {
      expectTranslated(msgContent, "copyState === 'copied' ? t('code.copied')", 'code.copied', 'Copied');
      expect(EN_MESSAGES['code.copy']).toBe('Copy');
    });

    it('should have copy button aria-labels', () => {
      expectTranslated(msgContent, "aria-label={copyState === 'copied' ? t('msg.copiedAria')", 'msg.copiedAria', 'Copied to clipboard');
      expect(EN_MESSAGES['code.copyAria']).toBe('Copy code');
    });
  });

  describe('MessageBubble CSS enhancements', () => {
    let msgCss;

    beforeAll(() => {
      const cssPath = path.join(CHAT_APP_PATH, 'src/components/MessageBubble.css');
      msgCss = fs.readFileSync(cssPath, 'utf8');
    });

    it('should have error message styles', () => {
      expect(msgCss).toContain('.msg-error');
      expect(msgCss).toContain('.error-banner');
    });

    it('should have red start-edge border for errors', () => {
      // Logical, so the bar sits on the reading-start side in Arabic too.
      expect(msgCss).toContain('border-inline-start: 2px solid var(--danger)');
    });

    it('should have error background tint', () => {
      // Tinted from the danger role, like the border above it. Pinning the hex
      // instead would make any re-theming look like a broken error style.
      expect(msgCss).toContain('background: color-mix(in srgb, var(--danger)');
    });

    it('should have copy feedback green style', () => {
      expect(msgCss).toContain('.code-copy.copied');
      expect(msgCss).toContain('var(--accent-green)');
    });

    it('should have responsive message padding', () => {
      expect(msgCss).toContain('max-width: 768px');
    });
  });

  // ── Settings Page Enhancements ────────────────────────────────────

  describe('SettingsDialog enhancements', () => {
    const settingsDir = path.join(CHAT_APP_PATH, 'src/components/settings');
    let dialogContent;
    let advancedContent;
    let privacyContent;

    beforeAll(() => {
      dialogContent = fs.readFileSync(path.join(settingsDir, 'SettingsDialog.tsx'), 'utf8');
      advancedContent = fs.readFileSync(path.join(settingsDir, 'AdvancedSettings.tsx'), 'utf8');
      privacyContent = fs.readFileSync(path.join(settingsDir, 'PrivacySettings.tsx'), 'utf8');
    });

    it('should use dynamic version from build constant', () => {
      const aboutContent = fs.readFileSync(path.join(settingsDir, 'AboutSettings.tsx'), 'utf8');
      expect(aboutContent).toContain('`GAIA v${__APP_VERSION__}`');
    });

    it('should render as a modal settings dialog with section nav', () => {
      expect(dialogContent).toContain('className="settings-dialog" role="dialog" aria-modal="true"');
      expectTranslated(dialogContent, "aria-label={t('settings.sections')}", 'settings.sections', 'Settings sections');
      expect(dialogContent).toContain('className="settings-body"');
      expectTranslated(dialogContent, "aria-label={t('settings.close')}", 'settings.close', 'Close settings');
    });

    it('should lazy-load the heavy Connectors and Advanced sections', () => {
      expect(dialogContent).toContain("lazyPage(() => import('./ConnectorsPane')");
      expect(dialogContent).toContain("lazyPage(() => import('./AdvancedSettings')");
      expect(dialogContent).toContain('<Suspense');
    });

    it('should keep model-server status and the custom model in Advanced', () => {
      expect(advancedContent).toContain('className="status-grid"');
      expect(advancedContent).toContain('className="model-override-desc"');
      expect(advancedContent).not.toContain('settings.advanced.dynamicTitle');
    });

    it('should keep developer mode, dynamic tools and MCP status in Developer', () => {
      const developerContent = fs.readFileSync(path.join(settingsDir, 'DeveloperSettings.tsx'), 'utf8');
      expect(developerContent).toContain("t('settings.developer.modeTitle')");
      expect(developerContent).toContain('settings.advanced.dynamicTitle');
      expect(developerContent).toContain('mcp-status-connected');
      expect(developerContent).toContain("t('settings.developer.coderTitle')");
      expect(developerContent).toContain("t('settings.developer.tierTitle')");
      expect(dialogContent).toContain("lazyPage(() => import('./DeveloperSettings')");
    });

    it('should choose the context size in Model, sized to what fits, not in Advanced', () => {
      const inUseContent = fs.readFileSync(path.join(settingsDir, 'ModelInUse.tsx'), 'utf8');
      expect(advancedContent).not.toContain('ctx-preset-row');
      expect(inUseContent).toContain('<ModelContextSize model={model} />');
    });

    it('should have danger zone section in Privacy', () => {
      expect(privacyContent).toContain('danger-warning');
      expect(privacyContent).toContain('className="btn-danger"');
    });

    it('should have danger zone warning text and a confirmation sheet', () => {
      expect(privacyContent).toContain("t('settings.privacy.deleteWarning')");
      expect(privacyContent).toContain('<ConfirmSheet');
      expect(privacyContent).toContain("'settings.privacy.deleteYes'");
      expect(privacyContent).toContain("t('settings.privacy.deleteCancel')");
    });
  });

  describe('SettingsDialog CSS enhancements', () => {
    let dialogCss;
    let sharedCss;

    beforeAll(() => {
      dialogCss = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/components/settings/SettingsDialog.css'),
        'utf8'
      );
      sharedCss = fs.readFileSync(
        path.join(CHAT_APP_PATH, 'src/components/SettingsModal.css'),
        'utf8'
      );
    });

    it('should have dialog layout styles', () => {
      expect(dialogCss).toContain('.settings-overlay {');
      expect(dialogCss).toContain('.settings-dialog {');
      expect(dialogCss).toContain('.settings-nav {');
      expect(dialogCss).toContain('.settings-body {');
    });

    it('should go full-screen on mobile, with the section list filling it', () => {
      const mobile = dialogCss.slice(dialogCss.indexOf('@media (max-width: 768px)'));
      expect(dialogCss).toContain('@media (max-width: 768px)');
      expect(mobile).toMatch(/\.settings-dialog\s*\{[^}]*flex-direction:\s*column/);
      expect(mobile).toMatch(/\.settings-nav\s*\{[^}]*flex:\s*1;[^}]*width:\s*100%/);
    });

    it('should have danger zone styles', () => {
      expect(sharedCss).toContain('.danger-warning');
    });
  });

  // ── Document Library Accessibility ────────────────────────────────

  describe('DocumentLibrary accessibility', () => {
    let docContent;

    beforeAll(() => {
      const docPath = path.join(CHAT_APP_PATH, 'src/components/DocumentLibrary.tsx');
      docContent = fs.readFileSync(docPath, 'utf8');
    });

    it('should have ARIA role dialog', () => {
      expect(docContent).toContain('role="dialog"');
      expect(docContent).toContain('aria-modal="true"');
    });

    it('should label the file path input with a visible label', () => {
      expectTranslated(docContent, "htmlFor={pathInputId}>{t('docs.pathLabel')}</label>", 'docs.pathLabel', 'Add a file or folder by path');
      expect(docContent).toContain('id={pathInputId}');
    });

    it('should have aria-label on close button', () => {
      expectTranslated(docContent, "aria-label={t('docs.close')}", 'docs.close', 'Close document library');
    });

    it('labels document delete buttons with the safe file name and any folder hint', () => {
      expect(docContent).toContain('[visibleName(doc.filename), folderHint(doc)]');
      expectTranslated(docContent, "aria-label={t('docs.removeAria', { name: accessibleName(doc) })}", 'docs.removeAria', 'Remove {name}');
    });
  });

  // ── Vite Build Configuration ──────────────────────────────────────

  describe('Vite build configuration', () => {
    let viteContent;

    beforeAll(() => {
      const vitePath = path.join(CHAT_APP_PATH, 'vite.config.ts');
      viteContent = fs.readFileSync(vitePath, 'utf8');
    });

    it('should define __APP_VERSION__ at build time', () => {
      expect(viteContent).toContain('__APP_VERSION__');
      expect(viteContent).toContain('define');
    });

    it('should read version from version.py', () => {
      expect(viteContent).toContain('version.py');
      expect(viteContent).toContain('__version__');
    });

    it('should have fallback version from package.json', () => {
      expect(viteContent).toContain('package.json');
      expect(viteContent).toContain("'0.0.0'");
    });
  });

  // ── TypeScript Declarations ───────────────────────────────────────

  describe('TypeScript declarations', () => {
    it('should have vite-env.d.ts with __APP_VERSION__ declaration', () => {
      const dtsPath = path.join(CHAT_APP_PATH, 'src/vite-env.d.ts');
      expect(fs.existsSync(dtsPath)).toBe(true);

      const dtsContent = fs.readFileSync(dtsPath, 'utf8');
      expect(dtsContent).toContain('__APP_VERSION__');
      expect(dtsContent).toContain('declare const');
    });
  });

  // ── App Config ─────────────────────────────────────────────────────

  describe('app config', () => {
    it('should declare its name and display name', () => {
      const configPath = path.join(CHAT_APP_PATH, 'app.config.json');
      expect(fs.existsSync(configPath)).toBe(true);

      const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
      expect(config.name).toBe('agent-ui');
      expect(config.displayName).toBeDefined();
    });
  });
});
