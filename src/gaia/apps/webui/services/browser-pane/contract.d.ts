// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The browser pane's shared shapes. The .cjs services reference them through
// JSDoc imports and the renderer imports them as types.

export type TabId = string & { readonly __brand: "TabId" };

/** Whose tabs: a chat's session id, or null for the new-chat screen until its first message makes the chat. */
export type ChatKey = string | null;

/** A first send can outlive the new-chat page. A ticket holds that page's tabs
 * until the chat exists, the user restores the draft (null), or discards it. */
export type DraftClaim =
  | string
  | { action: "hold"; ticket: number }
  | { action: "claim"; ticket: number; sessionId: ChatKey }
  | { action: "discard"; ticket: number };

/** Why the pane refused or could not show something; cleared by the tab's next navigation. */
export type PaneNotice =
  | { kind: "blocked"; url: string; message: string }
  | { kind: "load-failed"; url: string; message: string }
  | { kind: "permission-denied"; permission: string; origin: string }
  | { kind: "auth-blocked"; url: string };

/** Who may drive a tab: shared with the agent, held by the user (the agent is paused), or private (hidden from the agent). */
export type TabControl = "shared" | "user" | "private";

/** Why the agent is paused on a user-held tab: manual pause or agent-requested sign-in handoff. */
export type TabPauseReason = "user" | "login";

/** A site with saved cookies in the browser pane session. */
export interface SignedInSite {
  /** Normalized base host without leading dot (e.g. "posthog.com", "github.com"). */
  site: string;
  /** Best https URL for opening the site in a new tab. */
  url: string;
  /** Number of stored cookies for this site in the pane session. */
  cookieCount: number;
}

/** A local Google Chrome profile discovered on macOS. */
export interface ChromeProfileInfo {
  /** Profile identifier (e.g. "Default", "Profile 1", or "dia:Default"). */
  dir: string;
  /** Display name from the browser's Local State, or the directory name when unavailable. */
  name: string;
  /** Signed-in Google account emails discovered in profile metadata, if any. */
  emails?: string[];
  /** Browser display name (e.g. "Google Chrome", "Dia", "Arc"). */
  browserName?: string;
  /** macOS Keychain Safe Storage service name for this browser. */
  keychainService?: string;
  /** Number of importable http(s) browsing history entries in this profile, if inspected. */
  historyCount?: number;
}

/** One browsing history entry used for address bar suggestions and New Tab recents. */
export interface HistoryEntry {
  url: string;
  title: string;
  visitCount: number;
  lastVisitedAt: number;
}

/** Optional extra data to include when importing from a local browser profile. */
export interface ChromeImportOptions {
  /** Off by default; when true, also imports recent browsing history for address bar suggestions. */
  includeHistory?: boolean;
}

/** A site whose cookies can be imported from a local Chrome profile. */
export interface ImportableChromeSite {
  /** Normalized base host without leading dot (e.g. "google.com", "github.com"). */
  site: string;
  /** Friendly label shown in the import picker ("Google & Gmail" for google.com). */
  label: string;
  /** Best https URL for opening the site after import. */
  url: string;
  /** Number of non-expired, non-junk cookies discovered for this site. */
  cookieCount: number;
  isGoogle: boolean;
}

/** Metadata preview of Chrome profiles and importable sites (no Keychain prompt). */
export interface ChromeImportPreview {
  supported: boolean;
  profiles: ChromeProfileInfo[];
  selectedProfile: string | null;
  sites: ImportableChromeSite[];
  /** Number of importable browsing history entries in the selected profile. */
  historyCount?: number;
}

/** Summary returned after importing selected sites from Chrome into the pane session. */
export interface ChromeImportResult {
  ok: true;
  importedSites: string[];
  importedCookies: number;
  skippedCookies: number;
  hasGoogle: boolean;
  /** Number of browsing history entries imported when includeHistory was enabled. */
  importedHistoryCount?: number;
}

/** App-wide summary of the user's last browser import for this GAIA profile. */
export interface BrowserImportStatus {
  lastImportedAt: number | null;
  profileDir: string | null;
  profileName: string | null;
  importedSiteCount: number;
  historyImportedCount: number;
}

/** A screen to emulate. size null fills the pane; colorScheme null follows the system. */
export interface ViewportChoice {
  size: { width: number; height: number; mobile: boolean } | null;
  colorScheme: "light" | "dark" | null;
}

/** The emulated screen, and who chose it. A user's choice wins over the agent's. */
export interface ViewportState extends ViewportChoice {
  source: "user" | "agent";
}

/** A box the page opened with alert(), confirm() or prompt(), or the pane's "leave this page?" for beforeunload. */
export type PageDialogType = "alert" | "confirm" | "prompt" | "beforeunload";

/** The box a tab's page is waiting on. The page is frozen until someone answers it. */
export interface PageDialog {
  type: PageDialogType;
  message: string;
  /** The prompt's starting text; "" for other boxes. */
  defaultText: string;
  /** The page or frame that opened it. */
  url: string;
  /** "agent" when it opened during the agent's op on this tab: dismissed when that agent's turn ends unanswered. */
  openedBy: "agent" | "page";
}

export interface TabState {
  id: TabId;
  /** null while the tab shows the new tab page and has no page of its own. */
  url: string | null;
  title: string;
  loading: boolean;
  canGoBack: boolean;
  canGoForward: boolean;
  devToolsOpen: boolean;
  notice: PaneNotice | null;
  /** The chat session whose agent opened this tab, or null when the user did. */
  openedBy: string | null;
  /** True while an agent op runs on this tab, and briefly after; drives the "GAIA is reading" strip. */
  agentBusy: boolean;
  /** True while the agent clicks or types here, and between its steps; drives "GAIA is using this tab". */
  agentActing: boolean;
  control: TabControl;
  /** Non-null only when control is "user": "login" marks an agent-requested sign-in handoff. */
  pauseReason: TabPauseReason | null;
  /** Optional model-supplied explanation shown when paused for login. */
  loginReason?: string | null;
  /** null when the page fills the pane at the system color scheme. */
  viewport: ViewportState | null;
  /** The box the page waits on, or null. One at a time per tab. */
  dialog: PageDialog | null;
}

export interface RecentPage {
  url: string;
  title: string;
}

/** Main owns this and pushes all of it on every change. The renderer only mirrors it. */
export interface PaneState {
  /** The chat the window shows; tabs and activeTabId are that chat's alone. */
  chat: ChatKey;
  visible: boolean;
  occluded: boolean;
  /** Empty only for a chat that never opened the pane; closing a chat's last tab leaves a new tab page. */
  tabs: TabState[];
  /** null while the chat has no tabs. */
  activeTabId: TabId | null;
  /** The shown chat's recently visited pages, newest first. */
  recent: RecentPage[];
  /** True while the user picks elements on the active tab (Cmd+Shift+S). */
  picking: boolean;
  /** Dev servers GAIA started this run, for the toolbar's Dev servers menu. */
  devServers: DevServerState[];
}

// ─── Dev servers ────────────────────────────────────────────────────────

/** One launch.json configuration as Python resolved it (gaia/browser/dev_servers.py). Never a shell string. */
export interface DevServerSpec {
  name: string;
  argv: string[];
  /** Absolute; Python checked it is inside the chat's allowed folders. */
  cwd: string;
  port: number;
  /** Only names in bridge/dev_server_env.json; the app's own environment passes through an allowlist too. */
  env: Record<string, string>;
  /** http://localhost:<port><path> */
  url: string;
  readyTimeoutMs: number;
}

/** starting until the port answers; failed when it exits first; exited when it ends later on its own. */
export type DevServerStatus = "starting" | "ready" | "failed" | "exited" | "stopped";

export interface DevServerState {
  /** Python's handle: sha256 of cwd and name, 16 hex digits. */
  key: string;
  name: string;
  argv: string[];
  cwd: string;
  port: number;
  env: Record<string, string>;
  url: string;
  status: DevServerStatus;
  /** null once it is no longer running. */
  pid: number | null;
  startedAt: number;
  exitCode: number | null;
  logFile: string;
  /** Session ids of the chats using it: the one that started it first. Deleting the last one stops it. */
  chats: string[];
}

/** The placeholder's rect in CSS pixels, from getBoundingClientRect. */
export interface CssRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export type HistoryAction = "back" | "forward" | "reload" | "stop";

// ─── Element picker ─────────────────────────────────────────────────────

/** The computed styles a pick carries. Mirrors STYLE_PROPS in picker.cjs and gaia/browser/picked.py. */
export type PickedStyleProp =
  | "display" | "position" | "width" | "height" | "margin" | "padding" | "gap"
  | "color" | "background-color" | "font-family" | "font-size" | "font-weight" | "line-height"
  | "border" | "border-radius" | "box-shadow" | "opacity" | "z-index";

/** A React component from the page's main world; source only where the dev build stamps it. */
export interface PickedComponent {
  name: string;
  source: { file: string; line: number } | null;
}

/** One element the user picked, as main builds it (picker.cjs). */
export interface PickedElement {
  /** "p1", "p2" ...: stamped on the element as data-gaia-pick, so browser_click("p1") clicks it. */
  ref: string;
  url: string;
  title: string;
  tag: string;
  /** tag.class, as the outline's label shows it. */
  label: string;
  /** Shortest unique: #id, [data-testid], then a tag:nth-of-type path. */
  selector: string;
  role: string;
  name: string;
  text: string;
  /** CSS px, relative to the viewport when picked. */
  rect: CssRect;
  component: PickedComponent | null;
  /** At most 1536 characters; descendants past depth 2 folded to a comment. */
  outerHTML: string;
  /** Only values that differ from the usual default. */
  styles: Partial<Record<PickedStyleProp, string>>;
  /** PNG crop, base64, at most 800 px wide; null when it had no size or could not be taken. */
  crop: string | null;
}

/**
 * One chip as the chat request carries it (`page_elements`), validated by
 * gaia/browser/picked.py. A toggle that is off sends null; the crop travels
 * as an uploaded file.
 */
export interface PageElementWire extends Omit<PickedElement, "crop" | "outerHTML" | "styles"> {
  outerHTML: string | null;
  styles: Partial<Record<PickedStyleProp, string>> | null;
  cropUrl: string | null;
}

/** The current selection of one picking run. A later event for the same run replaces it. */
export interface PickEvent {
  /** Reject selections still in transit from a different chat. */
  chat?: ChatKey;
  run: number;
  elements: PickedElement[];
}

/** Commands main sends the window: the toggle shortcut pressed inside a pane page, or a chat's agent showing a page. */
export type PaneCommand = { kind: "toggle" } | { kind: "show"; chat: string };

/** window.gaiaBrowserPane (preload.cjs). Present only in the desktop app. */
export interface GaiaBrowserPaneAPI {
  getState(): Promise<PaneState>;
  /** Returns its unsubscribe. */
  onState(cb: (state: PaneState) => void): () => void;
  onCommand(cb: (command: PaneCommand) => void): () => void;
  setBounds(rect: CssRect): void;
  /** The chat this window shows and whether its pane is open. Only that chat's agent may use the pane. */
  setView(chat: ChatKey, visible: boolean, pickingPaused?: boolean): void;
  /** The new-chat screen's first message made this chat: its tabs become the chat's. */
  claimDraft(claim: DraftClaim): void;
  /** The user deleted this chat: its tabs close, its dev servers stop, and its id is refused from now on. */
  forgetChat(sessionId: string): void;
  /** Hides the live page under an app overlay. Resolves with a still frame of it, or null when no page shows. */
  setOccluded(occluded: boolean): Promise<string | null>;
  openTab(url: string | null): Promise<TabId>;
  closeTab(tabId: TabId): Promise<void>;
  selectTab(tabId: TabId): Promise<void>;
  navigate(tabId: TabId, url: string): Promise<void>;
  history(tabId: TabId, action: HistoryAction): Promise<void>;
  toggleDevTools(tabId: TabId): Promise<void>;
  clearBrowsingData(): Promise<void>;
  /** Sites with saved cookies in the browser pane session. */
  listSignedInSites(): Promise<SignedInSite[]>;
  /** Clears cookies and site data for one site and returns the remaining signed-in sites. */
  signOutSite(site: string): Promise<SignedInSite[]>;
  /** Subscribes to signed-in site list changes (cookies or browsing data cleared). */
  onSignedInSitesChanged(cb: () => void): () => void;
  /** Lists Chrome profiles and importable sites on macOS without triggering Keychain. */
  previewChromeLogins(profileDir?: string): Promise<ChromeImportPreview>;
  /** Imports cookies for selected base sites (and optionally browsing history) from a local browser into the pane session. */
  importChromeLogins(sites: string[], profileDir?: string, options?: ChromeImportOptions): Promise<ChromeImportResult>;
  /** Searches GAIA Browser's recent pages and imported browsing history for address bar suggestions. */
  searchHistory?(query: string, limit?: number): Promise<HistoryEntry[]>;
  /** App-wide status of the user's browser import (last profile, timestamp, counts). */
  getImportStatus?(): Promise<BrowserImportStatus>;
  openExternal(tabId: TabId): Promise<void>;
  /** Pause and Resume on the strip, and marking a tab private. */
  setControl(tabId: TabId, control: TabControl): Promise<void>;
  /** The Responsive control. null fills the pane again and lets the agent choose. */
  setViewport(tabId: TabId, choice: ViewportChoice | null): Promise<void>;
  /** Select element (Cmd+Shift+S): starts picking on the active tab, or ends it. */
  togglePicking(): Promise<void>;
  onPicked(cb: (event: PickEvent) => void): () => void;
  /** Stop in the Dev servers menu. */
  stopDevServer(key: string): Promise<void>;
  /** The user's answer to the box in the pane. text is the prompt's answer; null keeps its starting text. */
  answerDialog(tabId: TabId, accept: boolean, text: string | null): Promise<void>;
}

// ─── Bridge (the agent, in Python, to main) ─────────────────────────────
// Served by bridge-server.cjs, called by gaia/browser/_pane_bridge.py.
// POST /v1/<op>, `Authorization: Bearer <token>`, a JSON body, a JSON reply.

/** Written at mode 0600 to the discovery file on start; removed on quit. */
export interface BridgeDiscovery {
  port: number;
  /** 32 random bytes, hex. */
  token: string;
  pid: number;
  protocol: number;
}

/** null in a request means the chat's active tab, the one the user is looking at. Any other chat's tab is no_such_tab. */
export type TabRef = TabId | null;

/**
 * Loopback needs no entry. Any other origin the op may read or land on, as
 * URL.origin spells it, approved for this one call by Python's site gate.
 */
export type AllowedOrigins = string[];

/** A tab as the agent sees it. Only its own chat's tabs, and never private ones. */
export interface TabSummary {
  id: TabId;
  url: string | null;
  title: string;
  active: boolean;
  openedBy: string | null;
  control: "shared" | "user";
  pauseReason: TabPauseReason | null;
  loginReason?: string | null;
}

export interface TabsReply {
  tabs: TabSummary[];
  /** On list and select, the chat's running dev servers whose tab details the agent may show. */
  devServerOrigins?: string[];
  /** null while the user looks at a private tab, or the chat has no tabs. */
  activeTabId: TabId | null;
  /** Set after a page missed a click because the app window was hidden: clicks and typing fail until the user opens it. */
  windowNeeded?: true;
}

/** The only keys the agent may press; anything else is refused before it reaches the page. */
export type AllowedKey =
  | "Enter" | "Escape" | "Tab" | "Backspace" | "Space"
  | "PageDown" | "PageUp" | "Home" | "End"
  | "ArrowLeft" | "ArrowUp" | "ArrowRight" | "ArrowDown";

/** One trusted input action. fill picks a <select> option by its label. */
export type ActAction =
  | { kind: "click" }
  | { kind: "fill"; text: string; pressEnter: boolean }
  | { kind: "press"; key: AllowedKey }
  | { kind: "scroll"; deltaY: number }
  | { kind: "upload"; files: string[] };

/** Built by Python from its snapshot ref table, never from model text. frameId null is the main frame; any frame, cross-site too. */
export interface ActTarget {
  frameId: string | null;
  selector: string;
}

export interface FrameEval {
  /** null for the main frame, else "processId:routingId". Main comes first. */
  frameId: string | null;
  url: string;
  /** The http(s) origin the frame acts as: a blank or srcdoc frame's is the page's that made it. null when it has none, as in a sandboxed frame. */
  origin: string | null;
  ok: boolean;
  value?: unknown;
  error?: string;
  /** Set when the frame was not read because its site isn't approved: that origin, or null when it has no http(s) one. */
  unapproved?: string | null;
  /** Set when the frame went to another site during the read, so nothing it returned was used. */
  moved?: boolean;
}

export interface LogEntry {
  /** Rises by one per entry in each tab; the reader's cursor. */
  seq: number;
  at: number;
  level: "log" | "info" | "warning" | "error";
  /** At most 500 characters. */
  text: string;
  /** url:line */
  source?: string;
}

export interface NetworkEntry {
  seq: number;
  at: number;
  method: string;
  /** At most 300 characters. */
  url: string;
  /** null when the request failed before a response. */
  status: number | null;
  resourceType: string;
  durationMs: number | null;
  failure?: string;
}

export interface BridgeOps {
  hello: { req: Record<string, never>; res: { protocol: number; appVersion: string; ops: BridgeOp[] } };
  /** not_in_desktop is an answer here, so Python uses its headless browser; every later op sends sessionId and fails with not_in_desktop once the user switches chats. */
  attach: {
    req: { sessionId: string };
    res: { status: "attached"; tabId: TabId | null; paneVisible: boolean } | { status: "not_in_desktop" };
  };
  /** Why the pane would refuse `url` whatever the user approves, or "". */
  checkUrl: { req: { url: string }; res: { refusal: string } };
  tabs: {
    req:
      | { sessionId: string; op: "list" }
      | { sessionId: string; op: "open"; url: string; allowedOrigins: AllowedOrigins }
      | { sessionId: string; op: "select"; tabId: TabId }
      | { sessionId: string; op: "show" }
      | { sessionId: string; op: "pause_for_login"; tabId: TabRef; reason?: string | null };
    res: TabsReply | { tabId: TabId; url: string | null; title: string; control: "user"; pauseReason: "login"; loginReason: string | null };
  };
  navigate: {
    req: { sessionId: string; tabId: TabRef; to: string | "back" | "forward" | "reload"; allowedOrigins: AllowedOrigins };
    /**
     * A back step can change the page before its load or follow-up read fails.
     * endedFrozen: the page before had stopped responding, so it was ended and what was typed in it is lost.
     */
    res: { tabId: TabId; url: string; title: string; endedFrozen?: boolean; uncertain?: boolean; after?: string[]; blockedUrl?: string; openedUnapproved?: boolean; dialog?: PageDialog };
  };
  /** Open the address the tab already shows. Loads it again only when the page froze, crashed or never loaded; a page that answers keeps what was typed in it. */
  reopen: {
    req: { sessionId: string; tabId: TabRef; allowedOrigins: AllowedOrigins };
    /** reloaded: a page was lost to a freeze or crash, with what was typed in it. */
    res: { reloaded: boolean };
  };
  /** The script is Python's own (the snapshot or find script), never model text. */
  evaluate: {
    req: { sessionId: string; tabId: TabRef; script: string; args: unknown; frames: "main" | "all"; allowedOrigins: AllowedOrigins };
    /** pressed: what this turn's presses sent from, or to a tab opened on, this page's site, in words. */
    res: { tabId: TabId; url: string; frames: FrameEval[]; pressed?: string[] };
  };
  origin: {
    req: { sessionId: string; tabId: TabRef };
    /** frameOrigins: the http(s) origins of the page's frames, other than the page's own, in document order. */
    res: { tabId: TabId; url: string | null; origin: string | null; hasCookies: boolean; frameOrigins: string[] };
  };
  screenshot: {
    req: { sessionId: string; tabId: TabRef; clip: { frameId: string | null; selector: string } | null; maxWidth: number; allowedOrigins: AllowedOrigins };
    /** cut: the element was larger than one picture shows, so its far end is missing. */
    res: { png: string; width: number; height: number; url: string; cut: boolean };
  };
  logs: {
    req: {
      sessionId: string;
      tabId: TabRef;
      kind: "console" | "network";
      afterSeq: number;
      errorsOnly: boolean;
      pattern: string | null;
      limit: number;
      allowedOrigins: AllowedOrigins;
    };
    res: { entries: (LogEntry | NetworkEntry)[]; lastSeq: number; dropped: number; url: string };
  };
  /**
   * Refused with user_active in a tab the user holds or touched in the last 4 s. press and scroll may have no target.
   * An error means the page was sent nothing, or the page never got the click: the step may be tried again.
   * A reply means input was sent. When `uncertain`, delivery was not confirmed; check before repeating it.
   * `after` says what happened next, and `did` what was done when only part of the step was.
   * Both are GAIA's own sentences. For an unapproved site, only the origin appears in them and in `url`.
   * `blockedUrl` is the address the page was stopped from going to, for asking the user about it.
   */
  act: {
    req: { sessionId: string; tabId: TabRef; action: ActAction; target: ActTarget | null; allowedOrigins: AllowedOrigins };
    res: { tabId: TabId; url: string; title: string; did?: string; uncertain?: boolean; after?: string[]; blockedUrl?: string; openedUnapproved?: boolean; pressed?: string[]; dialog?: PageDialog };
  };
  /**
   * The page's box. get reads it for the site gate; answer is refused with
   * off_scope when accepting a non-alert box on a site not in allowedOrigins;
   * release clears this turn's presses, even for a chat no longer shown.
   * Only the shown chat can dismiss boxes its agent opened and left.
   */
  dialog: {
    req:
      | { sessionId: string; op: "get"; tabId: TabRef }
      | { sessionId: string; op: "answer"; tabId: TabRef; accept: boolean; text: string | null; allowedOrigins: AllowedOrigins }
      | { sessionId: string; op: "release" };
    res:
      | { tabId: TabId; dialog: PageDialog | null }
      | { tabId: TabId; answered: PageDialog; url: string; title: string; after?: string[]; blockedUrl?: string; dialog: PageDialog | null }
      | { dismissed: number };
  };
  /** The model's expression in the page's main world (browser_eval). Refused with unsupported off loopback; page errors come back as ok false. */
  script: {
    req: { sessionId: string; tabId: TabRef; expression: string };
    res:
      | { tabId: TabId; url: string; ok: true; json: string; truncated: boolean; after?: string[]; blockedUrl?: string }
      | { tabId: TabId; url: string; ok: false; error: string; after?: string[]; blockedUrl?: string; dialog?: PageDialog };
  };
  /** applied is false when the user picked the viewport; theirs stays. */
  viewport: {
    req: { sessionId: string; tabId: TabRef } & ViewportChoice;
    res: { tabId: TabId; applied: boolean; viewport: ViewportState | null };
  };
  /** ensure is idempotent: the same spec returns the running server, a changed one restarts it. */
  devServers: {
    req:
      | { sessionId: string; op: "list" }
      | { sessionId: string; op: "ensure"; key: string; spec: DevServerSpec; searchPath: string | null }
      | { sessionId: string; op: "stop"; key: string }
      | { sessionId: string; op: "logs"; key: string; errorsOnly: boolean; pattern: string | null; limit: number };
    res:
      | { servers: DevServerState[] }
      | { server: DevServerState; reused: boolean; ms: number }
      | { server: DevServerState }
      | { server: DevServerState; lines: string[]; matched: number; total: number };
  };
  /**
   * GAIA's own commands, run by terminal-manager.cjs and shown in the panel's GAIA tab.
   * run needs this chat open in the window; read, input and stop follow the run it
   * started. read answers with what was printed since the last answer.
   */
  terminal: {
    req:
      | { sessionId: string; op: "status" | "reveal" }
      | { sessionId: string; op: "run"; spec: TerminalSpec }
      | { sessionId: string; op: "read"; runId: string; waitMs: number }
      | { sessionId: string; op: "input"; runId: string; data: string }
      | { sessionId: string; op: "stop"; runId: string };
    res:
      | { enabled: boolean; attached: boolean; liveRun: { runId: string; display: string; seconds: number; ended: boolean } | null }
      | { runId: string }
      | TerminalAnswer
      | { typed: boolean }
      | { revealed: boolean };
  };
}

/** One approved command, exactly as the agent would start it itself. */
export interface TerminalSpec {
  file: string;
  /** One command line on Windows, else a list of arguments. */
  args: string | string[];
  /** Only what the command adds to this PC's environment. */
  env: Record<string, string>;
  pathPrepend: string[];
  /** Drop PATH entries that mean the command's own folder (the agent's rule for unasked reads). */
  pathAbsoluteOnly: boolean;
  cwd: string;
  /** The command as the user would read it. */
  display: string;
  timeoutSeconds: number;
}

export interface TerminalAnswer {
  output: string;
  exitCode: number | null;
  running: boolean;
  stopped: boolean;
  lastLine: string;
  /** Set when its time limit ran out and the desktop app stopped it. */
  timedOut?: boolean;
}

export type BridgeOp = keyof BridgeOps;

/** Python maps each onto an exception in _pane_bridge.py; a test keeps the two lists equal. */
export type BridgeErrorCode =
  | "unauthorized"
  | "forbidden"
  | "bad_request"
  | "unknown_op"
  | "internal"
  | "no_such_tab"
  | "no_page"
  | "unsupported"
  | "blocked_navigation"
  | "off_scope"
  | "navigation_failed"
  | "blocked_url"
  | "element_not_found"
  | "not_in_desktop"
  | "timeout"
  | "user_active"
  | "private_tab"
  | "not_actionable"
  | "already_sent"
  | "window_hidden"
  | "dialog_open"
  | "dev_server_failed"
  | "port_in_use"
  | "no_such_server"
  // GAIA's own commands in the terminal (terminal-manager.cjs).
  | "no_such_run"
  | "secret_prompt"
  | "terminal_busy"
  | "terminal_off";

export interface BridgeErrorReply {
  error: { code: BridgeErrorCode; message: string; data: Record<string, unknown> };
}
