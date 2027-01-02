// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { AppWindow, Menu, X } from 'lucide-react';
import { Sidebar, type ChatListState } from './components/Sidebar';
import { ChatView } from './components/ChatView';
import { NewChat, type ChatOrigin } from './components/NewChat';
import { enqueueFirst } from './utils/messageQueue';
import { ModelNeededDialog } from './components/ModelNeededDialog';
import { LogsDialog } from './components/LogsDialog';
import { FeedbackDialog } from './components/FeedbackDialog';
import { FeedbackPrompt } from './components/FeedbackPrompt';
import { ShortcutsDialog } from './components/ShortcutsDialog';
import { SetupScreen } from './components/SetupScreen';
import { GoBackOffer } from './components/setup/GoBackOffer';
import { getUpdaterBridge } from './hooks/useUpdateStatus';
import { ensureModel } from './stores/modelNeededStore';
import { SettingsDialog } from './components/settings/SettingsDialog';
import { buildPersonalizePrompt, PERSONALIZE_EVENT, type PersonalizeRequest } from './utils/connectorPersonalize';
import { ErrorBoundary } from './components/ErrorBoundary';
import { ConnectionBanner } from './components/ConnectionBanner';
import { UpdateIndicator } from './components/UpdateIndicator';
import { DownloadChip } from './components/setup/DownloadChip';
import { NotificationCenter } from './components/NotificationCenter';
import { NotificationPopover } from './components/NotificationPopover';
import { FlagshipAgentNotice } from './components/FlagshipAgentNotice';
import { HarnessNotice } from './components/HarnessNotice';
import { WhatsNew } from './components/WhatsNew';
import { UnsavedNotice } from './workspace/UnsavedNotice';
import { leaveWork, rereadFollows, useWorkStore } from './stores/workStore';
import { collectNewChat, takeDraftProject } from './workspace/projectLink';
import { useWorkAccess } from './workspace/useWork';
import { BrowserPane } from './components/browser-pane/BrowserPane';
import { ArtifactPane } from './components/artifact-pane/ArtifactPane';
import { browserPaneApi, useBrowserPaneStore } from './stores/browserPaneStore';
import { hasPickedElements, usePickedElementsStore } from './stores/pickedElementsStore';
import { hasGaiaBrowserCommand } from './utils/builtinCommands';
import { acceptSessionRead, draftChoices, researchOn, restoreDraftChoices, startSessionRead, useChatStore } from './stores/chatStore';
import { isResearchMessage } from './utils/research';
import { useUiAuthStore } from './stores/uiAuthStore';
import { useModelStore } from './stores/modelStore';
import { isolate } from './i18n/registry';
import { restoreFailedText } from './utils/restoreNotice';
import { lostModelText } from './utils/lostModel';
import { LostModelActions } from './components/LostModelActions';
import { useNotificationStore } from './stores/notificationStore';
import { handleDeviceEvent, useDeviceStore } from './stores/deviceStore';
import { useScheduleStore } from './stores/scheduleStore';
import { useGoalHealthStore } from './stores/goalHealthStore';
import { useTrayBridge } from './hooks/useTrayBridge';
import { useChatAlerts } from './hooks/useChatAlerts';
import { useRetryServerWaitingDocs } from './hooks/useRetryServerWaitingDocs';
import { useWindowTitle } from './hooks/useWindowTitle';
import { isModalOpen } from './hooks/useEscapeToClose';
import { useMediaQuery } from './hooks/useMediaQuery';
import { startActiveRunsPoll } from './services/activeRuns';
import { applyStatusOutcome, startQueueDispatcher } from './services/queueDispatch';
import * as api from './services/api';
import { createStatusPoller, mayBeStarting, modelServerHealth, type StatusOutcome } from './services/statusPoll';
import { log, logBanner } from './utils/logger';
import { announceMobileAccess, useMobileAccessRequests } from './utils/mobileAccessEvents';
import { getSessionHash } from './utils/format';
import { sameChatList } from './utils/sessionList';
import { lastSessionTarget, readUrlTarget, rememberLastSession, resolveUrlNavTarget } from './utils/sessionNav';
import { NEW_CHAT_DRAFT_KEY, chatDraftKey, hasUnsavedDrafts, keepDraft, moveNewChatDraft, readDraft, takeNewChatDraft, watchUnsavedDrafts } from './utils/savedDraft';
import { editingDraft, keepInterrupted } from './utils/interruptedDrafts';
import { getApiBase } from './utils/apiBase';
import { isDesktopApp, isMacPlatform } from './utils/platform';
import { NEW_CHAT_TITLE } from './utils/constants';
import { requestErrorParam } from './utils/requestErrors';
import { followBackendLifecycle, resyncBackend, useBackendStore } from './stores/backendStore';
import { cleanupAbandonedDraft, isAbandonedDraft } from './utils/sessionCleanup';
import { FLAGSHIP_AGENT_ID, FlagshipMissing, hasFlagshipAgent, isFlagshipMissingError } from './utils/newTask';
import { runWhileVisible } from './utils/visibleInterval';
import { RETRY_INITIAL_MS, retryUntilOk, type Retrier } from './utils/retry';
import { shouldShowStartupScreen } from './utils/startupGate';
import { lazyPage, warmPages } from './utils/lazyPage';
import { DamagedFileScreen } from './components/DamagedFileScreen';
import { StartupFailed, StartupWaiting } from './components/StartupScreen';
import { getT, useT } from './i18n/useT';
import { MOBILE_MAX_PX } from './utils/constants';
import { startAgentTerminal } from './terminal/terminalActions';
import type { Session, SetupCheck, StartCard } from './types';

// Heavy, occasional screens stay out of the startup bundle and are fetched once the app is up.
const MemoryDashboard = lazyPage(() => import('./components/MemoryDashboard').then((m) => m.MemoryDashboard));
const UsageDashboard = lazyPage(() => import('./components/UsageDashboard').then((m) => m.UsageDashboard));
const ScheduleManager = lazyPage(() => import('./components/ScheduleManager').then((m) => m.ScheduleManager));
const DocumentLibrary = lazyPage(() => import('./components/DocumentLibrary').then((m) => m.DocumentLibrary));
const MyWork = lazyPage(() => import('./workspace/MyWork').then((m) => m.MyWork));
const FileBrowser = lazyPage(() => import('./components/FileBrowser').then((m) => m.FileBrowser));
const MobileAccessModal = lazyPage(() => import('./components/MobileAccessModal').then((m) => m.MobileAccessModal));

/** A connector, setup suggestion or file question leaves the composer editable.
 * Reserve its choices now, before the next message can change or reuse them. */
function reserveExternalChoices(documents?: string[]) {
    const before = useChatStore.getState();
    const text = readDraft(NEW_CHAT_DRAFT_KEY);
    // An existing draft owns its files, grants and recovery record. Never put
    // a file question's selection in the shared composer, even for one render.
    const separate = !!editingDraft() || !!before.draftDocumentIds.length || (!!text && (!!documents || !!before.draftFolder));
    const choices = draftChoices();
    if (documents) choices.draftDocumentIds = documents;
    if (separate) {
        choices.draftDocumentIds = documents ?? [];
        choices.draftFolder = null;
        choices.draftPermissionMode = 'ask';
        choices.draftPermissionModeChosen = true;
        choices.researchOn = false;
    } else {
        before.releaseDraftChoices(!!text && before.draftPrivate);
    }
    const original = useChatStore.getState();
    const edited = () => {
        const now = useChatStore.getState();
        return now.draftPermissionModeChosen !== original.draftPermissionModeChosen ||
            (now.draftPermissionModeChosen && now.draftPermissionMode !== original.draftPermissionMode) ||
            now.draftFolder !== original.draftFolder || now.draftDocumentIds !== original.draftDocumentIds ||
            now.draftPrivate !== original.draftPrivate || now.draftInternet !== original.draftInternet ||
            researchOn(now, null) !== researchOn(original, null) || readDraft(NEW_CHAT_DRAFT_KEY) !== text;
    };
    const restore = () => {
        if (!separate) restoreDraftChoices(choices, before.draftPrivate);
    };
    return { edited, restore, choices, separate };
}

function keepExternal(text: string, request: NonNullable<OpeningChat['external']>, privateChat: boolean) {
    const item = keepInterrupted({ text, privateChat, files: [], choices: request.choices });
    useChatStore.setState((s) => ({ unsentDrafts: [...s.unsentDrafts, item] }));
}

interface OpeningChat {
    privateChat: boolean;
    origin?: ChatOrigin;
    external?: ReturnType<typeof reserveExternalChoices>;
}

/** `checking` waits for readiness; `upgrading` blocks while an embedded server is replaced;
 * `needed` is the actual first-run flow. */
type SetupGate =
    | { state: 'checking' }
    | { state: 'upgrading' }
    | { state: 'ready' }
    | { state: 'needed'; check: SetupCheck }
    /** Set up before, but its model server isn't answering: the app, with a notice. */
    | { state: 'serverDown'; modelListUnread?: boolean }
    | { state: 'addingLocal' }
    /** `upgradeFailed`: the check answered, but updating GAIA's own model server failed. */
    | { state: 'unknown'; error: string; upgradeFailed?: boolean }
    /** GAIA's backend never answered at launch, or the desktop app gave up starting it. */
    | { state: 'backendDown'; error: string };

const LEMONADE_FAIL_THRESHOLD = 3;
/** A backend that has answered no status request for this long is treated as gone. */
const BACKEND_SILENT_LOST_MS = 5 * 60_000;
/** Outlasts the restore toast's own fade-out (`.app-restore-toast` hold + exit). */
const RESTORE_NOTICE_MS = 4000;
/** How long a refused setup check counts as "still starting"; about twice the desktop app's own startup limit. */
const BACKEND_START_WAIT_MS = 60_000;
const CHAT_LIST_TIMEOUT_MS = 30_000;

// fetch rejects with a TypeError only when no response arrived: nothing is listening yet.
const isRefused = (err: unknown) => err instanceof TypeError;
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const UPGRADE_WAIT_MS = 5 * 60_000;

/** The embedded server's update ended in failure, as opposed to still running. */
class UpgradeFailed extends Error {}

// The installer reports a plain-text stop refusal. Keep unknown failures intact.
function serverInUse(error: string): boolean {
    return error.includes("GAIA's Lemonade Server (pid ") &&
        (error.includes('belongs to GAIA daemon pid ') || error.includes('is managed by a running GAIA daemon'));
}

/** The setup check found nothing listening: GAIA's backend never started. */
class BackendNotStarted extends Error {
    constructor(readonly refusal: Error) {
        super(refusal.message);
    }
}

/** The model in use could not be read, so a setup check can't be trusted to say "not set up". */
class ModelUnread extends Error {
    constructor(reason: string) {
        super(getT().bare('setup.unknown.modelUnread', { error: reason }));
    }
}

async function waitForEmbeddedUpgrade(): Promise<void> {
    const deadline = Date.now() + UPGRADE_WAIT_MS;
    for (;;) {
        const status = await api.getSetupStatus();
        if (status.state === 'ready') return;
        if (status.state === 'failed' || status.state === 'cancelled') {
            throw new UpgradeFailed(status.error || getT().bare('setup.upgrading.stopped'));
        }
        if (Date.now() >= deadline) {
            throw new Error(getT().bare('setup.upgrading.slow'));
        }
        await sleep(RETRY_INITIAL_MS);
    }
}

function Loading() {
    const t = useT();
    return <div className="loading-spinner" role="status" aria-label={t('app.loading')} />;
}

// First failure, then every 10th (~5 min at the 30 s cap), so a stuck read stays in the log.
const shouldLogRetry = (attempt: number) => attempt === 1 || attempt % 10 === 0;

/** Local setup works on this version: the desktop app remembers it as the one to come back to. */
function noteSetupWorked() {
    // A cloud model skips the local engine, so it proves nothing about this version.
    if (useModelStore.getState().active?.remote) return;
    getUpdaterBridge()?.markSetupWorked().catch((err: unknown) => {
        log.system.warn("Couldn't record that setup works on this version", err);
    });
}

function clearChatLink() {
    const url = new URL(window.location.href);
    if (!url.hash && !url.searchParams.has('session')) return;
    url.searchParams.delete('session');
    url.hash = '';
    window.history.replaceState(window.history.state, '', url);
}

function App() {
    const t = useT();
    const signInRequired = useUiAuthStore((s) => s.signInRequired);
    useWindowTitle();
    const currentSessionId = useChatStore((s) => s.currentSessionId);
    const setSessions = useChatStore((s) => s.setSessions);
    const setCurrentSession = useChatStore((s) => s.setCurrentSession);
    const addSession = useChatStore((s) => s.addSession);
    const setMessages = useChatStore((s) => s.setMessages);
    const showDocLibrary = useChatStore((s) => s.showDocLibrary);
    const showMyWork = useWorkStore((s) => !!s.request);
    const showFileBrowser = useChatStore((s) => s.showFileBrowser);
    const showMemoryDashboard = useChatStore((s) => s.showMemoryDashboard);
    const showUsageDashboard = useChatStore((s) => s.showUsageDashboard);
    const showSchedules = useChatStore((s) => s.showSchedules);
    const sidebarOpen = useChatStore((s) => s.sidebarOpen);
    const sidebarCollapsed = useChatStore((s) => s.sidebarCollapsed);
    const setSidebarOpen = useChatStore((s) => s.setSidebarOpen);
    const setSystemStatus = useChatStore((s) => s.setSystemStatus);
    const setBackendConnected = useChatStore((s) => s.setBackendConnected);
    const setAgents = useChatStore((s) => s.setAgents);
    const agents = useChatStore((s) => s.agents);
    const setPendingPrompt = useChatStore((s) => s.setPendingPrompt);
    const setDefaultPermissionMode = useChatStore((s) => s.setDefaultPermissionMode);
    const openSettings = useChatStore((s) => s.openSettings);
    const settingsSection = useChatStore((s) => s.settingsSection);
    const syncSystemTheme = useChatStore((s) => s.syncSystemTheme);
    const restoreNotice = useModelStore((s) => s.restoreNotice);
    const retiredMove = useModelStore((s) => s.retiredMove);
    const dismissRetiredMove = useModelStore((s) => s.dismissRetiredMove);
    const dismissRestoreNotice = useModelStore((s) => s.dismissRestoreNotice);
    const showNotificationPanel = useNotificationStore((s) => s.showPanel);
    const initialized = useChatStore((s) => s.systemStatus?.initialized === true);
    const mainUiShownRef = useRef(false);
    const setShowNotificationPanel = useNotificationStore((s) => s.setShowPanel);

    // Tells the desktop app whether GAIA may run its commands in the terminal (once per window).
    useEffect(() => {
        startAgentTerminal();
    }, []);

    // A successful restore is news for a moment; a failed one waits for the user to pick a model.
    useEffect(() => {
        if (!restoreNotice?.ok) return;
        const t = setTimeout(dismissRestoreNotice, RESTORE_NOTICE_MS);
        return () => clearTimeout(t);
    }, [restoreNotice, dismissRestoreNotice]);

    const [setup, setSetup] = useState<SetupGate>({ state: 'checking' });
    const setupAgain = useChatStore((s) => s.setupAgain);
    const runSetupAgain = useChatStore((s) => s.runSetupAgain);
    const setupRef = useRef(setup);
    setupRef.current = setup;
    // The agent list has loaded at least once; until then "no flagship" is unknown, not missing.
    const [agentsKnown, setAgentsKnown] = useState(false);
    const agentsKnownRef = useRef(agentsKnown);
    agentsKnownRef.current = agentsKnown;
    // A new chat was refused because the flagship is not installed.
    const [flagshipRefused, setFlagshipRefused] = useState(false);
    // The setup check found no GAIA agent build for this PC: nothing to install.
    const [noAgentBuild, setNoAgentBuild] = useState(false);
    const flagshipMissing = flagshipRefused || (agentsKnown && !hasFlagshipAgent(agents));
    const flagshipMissingRef = useRef(flagshipMissing);
    flagshipMissingRef.current = flagshipMissing;
    const [createError, setCreateError] = useState<string | null>(null);
    const storageFull = useSyncExternalStore(watchUnsavedDrafts, hasUnsavedDrafts);
    const [browserDraft, setBrowserDraft] = useState<string | null>(null);
    // Page requests are already in the draft while startup or history is pending.
    // Leaving the chat stops the foreground send, even for a one-tick visit.
    useEffect(() => useChatStore.subscribe((state, previous) => {
        if (state.currentSessionId === previous.currentSessionId) return;
        const pending = previous.pendingPrompt;
        if (!pending?.browser || pending.sessionId !== previous.currentSessionId || state.pendingPrompt !== pending) return;
        const chat = state.sessions.find((s) => s.id === pending.sessionId);
        if (!chat) return;
        state.setPendingPrompt(null);
        setBrowserDraft(chat.id);
    }), []);
    const waitingForPage = useChatStore((s) => browserDraft && s.sessions.some((chat) => chat.id === browserDraft));
    useEffect(() => {
        if (browserDraft && (!waitingForPage || currentSessionId === browserDraft)) setBrowserDraft(null);
    }, [browserDraft, waitingForPage, currentSessionId]);
    // The New chat box holds a first message the missing agent refused.
    const [heldForAgent, setHeldForAgent] = useState(false);
    // A task picked at the end of setup that needs the user to finish typing it.
    const [draftText, setDraftText] = useState('');
    const consumePrefill = useCallback(() => setDraftText(''), []);
    const [tourRequested, setTourRequested] = useState(false);
    const consumeTourRequest = useCallback(() => setTourRequested(false), []);
    const [newChatFocus, setNewChatFocus] = useState(0);
    const [newChatAttachmentsReset, setNewChatAttachmentsReset] = useState(0);
    const [newChatSeed, setNewChatSeed] = useState(0);
    const [showMobileAccess, setShowMobileAccess] = useState(false);
    const [tunnelActive, setTunnelActive] = useState(false);
    const [tunnelError, setTunnelError] = useState<string | null>(null);
    const [tunnelSetup, setTunnelSetup] = useState<string[] | null>(null);

    // Set once the status poller and chat list exist further down.
    const refreshStatus = useRef<() => Promise<void>>(async () => {});
    const reloadSessions = useRef<(reconnect?: boolean, until?: AbortSignal) => Promise<boolean>>(async () => false);

    // ── First run: is GAIA set up? Same question the TUI asks. ──────────
    // Quiet: keep the current screen until the answer, so a re-check never blanks the app.
    // waitForStart: only the launch check treats a refused connection as "still starting".
    const checkSetup = useCallback(async (quiet = false, waitForStart = false) => {
        if (!quiet) setSetup({ state: 'checking' });
        let waited = 0;
        try {
            for (;;) {
                await useModelStore.getState().refresh();
                const active = useModelStore.getState().active;
                const remote = !!active?.remote;
                let check: SetupCheck;
                try {
                    check = await api.checkSetup(remote);
                    // Asked without the model, the answer is a local model's: a cloud install would read as not set up.
                    if (!active && !check.ready) {
                        throw new ModelUnread(useModelStore.getState().error ?? 'no answer');
                    }
                } catch (err) {
                    const starting = isRefused(err) || err instanceof ModelUnread;
                    // The desktop app gave up on its backend (missing, or crashed on every try): stop waiting.
                    const gaveUp = useBackendStore.getState().lifecycle?.status === 'stopped';
                    if (!waitForStart || !starting || gaveUp || waited >= BACKEND_START_WAIT_MS) {
                        // Nothing listening at launch, or still nothing on a re-check from that screen.
                        const noBackend = isRefused(err) && (waitForStart || setupRef.current.state === 'backendDown');
                        throw noBackend ? new BackendNotStarted(err as Error) : err;
                    }
                    // A refused local connection is cheap; poll steadily so the app opens as soon as it listens.
                    await sleep(RETRY_INITIAL_MS);
                    waited += RETRY_INITIAL_MS;
                    continue;
                }
                // A new pinned embedded server is an update, not first-run setup: the models stay.
                if (!check.ready && check.stage === 'upgrade') {
                    // A re-check after the wait timed out finds that update still going: follow it.
                    const run = await api.getSetupStatus();
                    // A reload shares the backend and its last refusal. Only an explicit retry
                    // should start another installer while the user is resolving ownership.
                    if (waitForStart && run.upgrade_embedded && run.state === 'failed' && run.error && serverInUse(run.error)) {
                        throw new UpgradeFailed(run.error);
                    }
                    setSetup({ state: 'upgrading' });
                    const updating = run.upgrade_embedded && (run.state === 'running' || run.state === 'verifying');
                    if (!updating) await api.startSetup(remote, false, { upgradeEmbedded: true });
                    await waitForEmbeddedUpgrade();
                    check = await api.checkSetup(remote);
                }
                // A slow chat list has its own loading state and must not hold up setup.
                if (waited > 0 || setupRef.current.state === 'backendDown') {
                    await refreshStatus.current();
                    reloadSessions.current();
                }
                setNoAgentBuild(!!check.no_agent_build);
                if (check.ready) noteSetupWorked();
                // Seen ready before: an unreachable server is an outage, not a first run.
                const serverDown = !check.ready && check.stage === 'server' && !!check.initialized;
                setSetup(check.ready ? { state: 'ready' }
                    : serverDown ? { state: 'serverDown', modelListUnread: !!check.model_list_unread }
                    : { state: 'needed', check });
                return;
            }
        } catch (err) {
            // Could not ask — not the same as "not set up"; the chat still works if it is.
            const error = err instanceof Error ? err.message : String(err);
            if (err instanceof UpgradeFailed) {
                log.system.warn('Updating the local model server failed', err);
                setSetup({ state: 'unknown', error, upgradeFailed: true });
                return;
            }
            if (err instanceof BackendNotStarted) {
                log.system.error("GAIA's backend did not start", err.refusal);
                setSetup({ state: 'backendDown', error });
                return;
            }
            log.system.warn('Setup check could not be answered', err);
            setSetup({ state: 'unknown', error });
        }
    }, []);

    // Listening but hung: the connection banner already says so; a second notice would replace it.
    const serverHung = useChatStore((s) => !!s.systemStatus && modelServerHealth(s.systemStatus) === 'unresponsive');
    // The status poll sees the model server again: ask whether GAIA is ready now.
    const lemonadeRunning = useChatStore((s) => s.systemStatus?.lemonade_running === true);
    useEffect(() => {
        if (setup.state === 'serverDown' && lemonadeRunning) void checkSetup(true);
    }, [setup.state, lemonadeRunning, checkSetup]);

    // The poll sees it gone while the app is open: show the launch notice without a reload.
    const lemonadeDown = useChatStore((s) => s.systemStatus?.lemonade_running === false);
    useEffect(() => {
        if (setup.state !== 'ready' || !lemonadeDown) return;
        let stale = false;
        api.checkSetup(!!useModelStore.getState().active?.remote)
            .then((check) => {
                // Only an outage: anything else missing is not a reason to leave the chat.
                if (!stale && !check.ready && check.stage === 'server' && check.initialized) setSetup({ state: 'serverDown', modelListUnread: !!check.model_list_unread });
            })
            .catch((err) => log.system.warn('Could not confirm the model server is down', err));
        return () => { stale = true; };
    }, [setup.state, lemonadeDown]);

    // Only the latest read may set the list; an older one in flight predates whatever setup installed.
    const agentsReadSeq = useRef(0);
    const loadAgents = useCallback(async () => {
        const seq = ++agentsReadSeq.current;
        const list = (await api.listAgents()).agents || [];
        if (seq !== agentsReadSeq.current) return;
        setAgents(list);
        setAgentsKnown(true);
        if (hasFlagshipAgent(list)) setFlagshipRefused(false);
    }, [setAgents]);
    // Setup just installed the agent: the list read at startup predates it, so say nothing until re-read.
    const reloadAgentsAfterSetup = useCallback(() => {
        const wasKnown = agentsKnownRef.current;
        setAgentsKnown(false);
        loadAgents().catch((err) => {
            log.api.warn('Agent list unavailable after setup', err);
            if (wasKnown) setAgentsKnown(true);
        });
    }, [loadAgents]);
    // The agent may be installed from the CLI while the app is open; re-check before claiming it isn't.
    useEffect(() => {
        const onFocus = () => {
            if (!flagshipMissingRef.current) return;
            loadAgents().catch((err) => log.api.warn('Agent list unavailable', err));
        };
        window.addEventListener('focus', onFocus);
        return () => window.removeEventListener('focus', onFocus);
    }, [loadAgents]);
    // A new chat starts in the configured mode (`full_access` in config).
    const loadDefaultPermissionMode = useCallback(async () => {
        setDefaultPermissionMode((await api.listAllPermissions()).default_mode);
    }, [setDefaultPermissionMode]);

    // The desktop window loads before the backend listens, so these retry until answered.
    const startupLoads = useRef<Retrier[]>([]);
    useEffect(() => {
        logBanner(__APP_VERSION__);
        void checkSetup(false, true);
        const loads = [
            retryUntilOk(loadAgents, {
                onError: (err, n) => { if (shouldLogRetry(n)) log.api.warn(`Agent list unavailable (attempt ${n}); retrying`, err); },
            }),
            retryUntilOk(loadDefaultPermissionMode, {
                onError: (err, n) => { if (shouldLogRetry(n)) log.api.warn(`Default permission mode unavailable (attempt ${n}); retrying`, err); },
            }),
        ];
        startupLoads.current = loads;
        return () => loads.forEach((l) => l.stop());
    }, [checkSetup, loadAgents, loadDefaultPermissionMode]);

    // The backend answered after being unreachable: read now what startup could not.
    const onBackendBack = useCallback(() => {
        startupLoads.current.forEach((l) => l.kick());
        useModelStore.getState().retryNow();
        reloadSessions.current(true);
        // Not after a failed update: reconnecting must not start another one unasked.
        const gate = setupRef.current;
        if ((gate.state === 'unknown' && !gate.upgradeFailed) || gate.state === 'backendDown') void checkSetup(true);
    }, [checkSetup]);
    const onBackendBackRef = useRef(onBackendBack);
    onBackendBackRef.current = onBackendBack;
    // Signed in again: what was refused meanwhile is read now, like after an outage.
    const wasSignedOut = useRef(false);
    useEffect(() => {
        if (signInRequired) wasSignedOut.current = true;
        else if (wasSignedOut.current) {
            wasSignedOut.current = false;
            onBackendBack();
        }
    }, [signInRequired, onBackendBack]);

    // ── Backend and model-server health ─────────────────────────────────
    const failCount = useRef(0);
    const slowCount = useRef(0);
    const slowSince = useRef<number | null>(null);
    const wasUnreachable = useRef(false);
    // A backend that answers late is busy, not gone; only a refused request means it is unreachable.
    const [backendSlow, setBackendSlow] = useState(false);
    // The backend answered the status request with an HTTP error: reachable, but failing.
    const [backendError, setBackendError] = useState<string | null>(null);
    const applyStatus = useCallback((outcome: StatusOutcome) => {
        if (outcome.kind === 'unreachable') {
            log.system.warn('System status check failed', outcome.error);
            // The backend may be back on another port; the next check goes wherever it is.
            resyncBackend();
            wasUnreachable.current = true;
            slowCount.current = 0;
            slowSince.current = null;
            setBackendSlow(false);
            setBackendError(null);
            useChatStore.getState().setBackendStalled(false);
            setBackendConnected(false);
            setSystemStatus(null);
            return;
        }
        if (outcome.kind === 'error') {
            log.system.warn(`System status answered HTTP ${outcome.httpStatus}`, outcome.message);
            if (wasUnreachable.current) onBackendBackRef.current();
            wasUnreachable.current = false;
            slowCount.current = 0;
            slowSince.current = null;
            setBackendSlow(false);
            setBackendError(getT()('banner.httpError', { status: outcome.httpStatus, message: outcome.message }));
            useChatStore.getState().setBackendStalled(false);
            setBackendConnected(true);
            return;
        }
        if (outcome.kind === 'slow') {
            slowCount.current += 1;
            slowSince.current ??= Date.now();
            setBackendError(null);
            log.system.warn(`System status did not answer in time (${slowCount.current} in a row)`);
            if (Date.now() - slowSince.current >= BACKEND_SILENT_LOST_MS) {
                // Busy does not last this long; one that never answers is as good as gone.
                setBackendSlow(false);
                setBackendConnected(false);
                setSystemStatus(null);
                return;
            }
            // Something accepted the request, so the backend is back, if slow. Fresh
            // from an outage, say so at once rather than show nothing until it answers.
            setBackendConnected(true);
            if (wasUnreachable.current || slowCount.current >= LEMONADE_FAIL_THRESHOLD) setBackendSlow(true);
            return;
        }
        const { status } = outcome;
        if (wasUnreachable.current) onBackendBackRef.current();
        wasUnreachable.current = false;
        slowCount.current = 0;
        slowSince.current = null;
        setBackendSlow(false);
        setBackendError(null);
        useChatStore.getState().setBackendStalled(false);
        // One slow health probe under load is not an outage.
        failCount.current = status.lemonade_running ? 0 : failCount.current + 1;
        const prev = useChatStore.getState().systemStatus;
        if (status.lemonade_running || failCount.current >= LEMONADE_FAIL_THRESHOLD || !prev?.lemonade_running) {
            setSystemStatus(status);
        } else {
            setSystemStatus({ ...prev, download_progress: status.download_progress });
        }
        // After the status, or a waiting message would go to a backend that is still starting.
        setBackendConnected(true);
    }, [setBackendConnected, setSystemStatus]);
    const applyStatusRef = useRef(applyStatus);
    applyStatusRef.current = applyStatus;
    const [statusPoller] = useState(() => createStatusPoller((outcome) => applyStatusOutcome(outcome, applyStatusRef.current)));
    const checkSystemStatus = statusPoller.check;
    refreshStatus.current = checkSystemStatus;

    useEffect(() => runWhileVisible(statusPoller.start), [statusPoller]);
    // A window loaded hidden still has to learn GAIA is up, or its queued messages wait until someone looks.
    useEffect(() => { void checkSystemStatus(); }, [checkSystemStatus]);
    // The desktop app restarts a crashed backend on a new port; re-check once it's back.
    useEffect(() => followBackendLifecycle(() => {
        void checkSystemStatus();
        void useDeviceStore.getState().refreshIfUnknown();
    }), [checkSystemStatus]);

    // ── Chats ───────────────────────────────────────────────────────────
    const [chatListState, setChatListState] = useState<ChatListState>('loading');
    // Keep the last server snapshot separate from optimistic edits in the store.
    const previousList = useRef<{ read: number; list: Session[] } | null>(null);
    /** The ids the server listed last time; a chat created here since is not yet among them. */
    const listedIds = useRef<Set<string>>(new Set());
    useEffect(() => {
        let pending: AbortController | null = null;
        let timer: ReturnType<typeof setTimeout>;
        let loaded = false;
        let failures = 0;
        const cancel = () => {
            clearTimeout(timer);
            pending?.abort();
            pending = null;
        };
        const verified = (sessionsReady: boolean) => {
            if (useWorkStore.getState().sessionsReady !== sessionsReady) useWorkStore.setState({ sessionsReady });
            return sessionsReady;
        };
        const failed = (err: unknown) => {
            verified(false);
            if (shouldLogRetry(++failures)) log.system.error('Could not load chats', err);
            if (!loaded && (!isRefused(err) || setupRef.current.state === 'ready')) setChatListState('retrying');
        };
        const load = (reconnect = false, until?: AbortSignal) => {
            if (reconnect) cancel();
            if (pending) return Promise.resolve(false);
            pending = new AbortController();
            const { signal } = pending;
            timer = setTimeout(() => {
                cancel();
                failed(new Error('Timed out loading chats'));
            }, CHAT_LIST_TIMEOUT_MS);
            const read = startSessionRead();
            return api.listSessions(until ? AbortSignal.any([signal, until]) : signal)
                .then(({ sessions: list, total, partial }) => {
                    if (signal.aborted) return false;
                    if (until?.aborted) return verified(false);
                    failures = 0;
                    const store = useChatStore.getState();
                    // Never wipe a populated list on a transient empty reply.
                    if (loaded && !list.length && store.sessions.length) return verified(false);
                    const previous = acceptSessionRead(read);
                    if (previous === null) return false;
                    // A moving list cannot resolve a startup link, confirm
                    // deletion or relax privacy. Apply only tighter privacy
                    // until a complete read reconciles the whole sidebar.
                    if (partial || list.length !== total) {
                        if (!loaded) setChatListState('retrying');
                        verified(false);
                        const hidden = new Set(list.filter((s) => s.private).map((s) => s.id));
                        if (store.sessions.some((s) => !s.private && hidden.has(s.id))) {
                            setSessions(store.sessions.map((s) => hidden.has(s.id) ? { ...s, private: true } : s), read);
                        }
                        previousList.current = null;
                        return false;
                    }
                    if (!loaded) setChatListState('ready');
                    loaded = true;
                    // A model refresh or a privacy toggle between polls may
                    // have changed the store even if the server list matches.
                    const prior = previousList.current;
                    if (prior?.read === previous && sameChatList(prior.list, list)) {
                        prior.read = read;
                        return verified(true);
                    }
                    previousList.current = { read, list };
                    const ids = new Set(list.map((s) => s.id));
                    const openId = store.currentSessionId;
                    if (openId && listedIds.current.has(openId) && !ids.has(openId)) {
                        store.closeDeletedSession(openId);
                    }
                    // A chat created during this read keeps its privacy flag until the server lists it.
                    const local = store.sessions.filter((s) => !listedIds.current.has(s.id) && !ids.has(s.id));
                    listedIds.current = ids;
                    setSessions(local.length ? [...local, ...list] : list, read);
                    verified(true);
                    // Another window or the TUI switched models: re-read it, or the footer and picker go stale.
                    const picked = useModelStore.getState().active?.model;
                    if (picked && list.some((s) => s.effective_model && s.effective_model !== picked)) {
                        void useModelStore.getState().refresh();
                    }
                    return true;
                })
                .catch((err) => {
                    if (!signal.aborted) failed(err);
                    return false;
                })
                .finally(() => {
                    if (signal.aborted) return;
                    clearTimeout(timer);
                    pending = null;
                });
        };
        reloadSessions.current = load;
        load();
        const poll = setInterval(load, 5_000);
        return () => {
            clearInterval(poll);
            cancel();
            reloadSessions.current = async () => false;
        };
    }, [setSessions]);

    useEffect(() => startActiveRunsPoll(), []);
    // Schedules run unattended: a failed run raises a notification even with the panel closed.
    useEffect(() => {
        const load = () => { void useScheduleStore.getState().loadSchedules(); };
        load();
        const t = setInterval(load, 30_000);
        return () => clearInterval(t);
    }, []);
    // Goals also run unattended: an unreadable goal store raises one notification.
    useEffect(() => {
        const check = () => { void useGoalHealthStore.getState().check(); };
        check();
        const t = setInterval(check, 30_000);
        return () => clearInterval(t);
    }, []);
    // Queued messages go out when their chat's turn ends, even with another chat open.
    useEffect(() => startQueueDispatcher(), []);

    useChatAlerts();
    useRetryServerWaitingDocs();

    // Open a chat named in the URL (?session= or #hash), on load and on back/forward.
    const urlResolved = useRef(false);
    useEffect(() => {
        const navigate = () => {
            const target = readUrlTarget(window.location);
            const { currentSessionId: cur, sessions } = useChatStore.getState();
            const id = resolveUrlNavTarget(target, cur, sessions);
            if (id) {
                setCurrentSession(id);
                setMessages([]);
            }
            return id;
        };
        // The link can only resolve once the chat list has loaded.
        const first = () => {
            if (urlResolved.current) return;
            urlResolved.current = true;
            // A link to a deleted chat: drop it, as the hash-sync effect would.
            if (navigate() || useChatStore.getState().currentSessionId) return;
            if (readUrlTarget(window.location)) {
                clearChatLink();
                return;
            }
            if (readDraft(NEW_CHAT_DRAFT_KEY)) return;
            const { sessions } = useChatStore.getState();
            const last = resolveUrlNavTarget(lastSessionTarget(), null, sessions);
            if (last) {
                setCurrentSession(last);
                setMessages([]);
            }
        };
        const unsubscribe = useChatStore.subscribe((state) => { if (state.sessions.length > 0) first(); });
        if (useChatStore.getState().sessions.length > 0) first();
        window.addEventListener('hashchange', navigate);
        window.addEventListener('popstate', navigate);
        return () => {
            unsubscribe();
            window.removeEventListener('hashchange', navigate);
            window.removeEventListener('popstate', navigate);
        };
    }, [setCurrentSession, setMessages]);

    // Whether paired devices exist for this window: their section and indicator show only on the PC with pairing on.
    useEffect(() => { void useDeviceStore.getState().refresh(); }, []);
    // The first read can run before the backend answers; ask again once setup finds it.
    useEffect(() => {
        if (setup.state === 'ready') void useDeviceStore.getState().refreshIfUnknown();
    }, [setup.state]);

    // Another client (MCP bridge) can ask this window to show a chat.
    useEffect(() => {
        let es: EventSource | null = null;
        let backoff = 2_000;
        let cancelled = false;
        let timer: ReturnType<typeof setTimeout> | null = null;
        const connect = () => {
            if (cancelled) return;
            es = new EventSource(`${getApiBase()}/sessions/events`);
            es.onopen = () => { backoff = 2_000; };
            es.onmessage = (ev) => {
                let data: { type?: string; session_id?: string };
                try {
                    data = JSON.parse(ev.data);
                } catch (err) {
                    log.api.warn('Malformed session event', err);
                    return;
                }
                if (handleDeviceEvent(data)) return;
                if (data.type === 'session_deleted' && data.session_id) {
                    useChatStore.getState().closeDeletedSession(data.session_id);
                    void rereadFollows();
                    return;
                }
                if (data.type === 'set_active_session' && data.session_id
                    && data.session_id !== useChatStore.getState().currentSessionId) {
                    setCurrentSession(data.session_id);
                    setMessages([]);
                }
            };
            es.onerror = () => {
                es?.close();
                es = null;
                if (cancelled) return;
                timer = setTimeout(connect, backoff);
                backoff = Math.min(backoff * 2, 30_000);
            };
        };
        connect();
        return () => {
            cancelled = true;
            if (timer) clearTimeout(timer);
            es?.close();
        };
    }, [setCurrentSession, setMessages]);

    useEffect(() => {
        if (urlResolved.current) rememberLastSession(currentSessionId);
        if (currentSessionId) {
            const hash = getSessionHash(currentSessionId);
            if (window.location.hash !== `#${hash}`) window.history.replaceState(null, '', `#${hash}`);
        } else if (urlResolved.current) {
            clearChatLink();
        }
    }, [currentSessionId]);

    // Release per-chat choices on departure. Waiting for the request to finish
    // would let a new chat inherit Full access or overwrite its own choices.
    const openingChat = useRef<OpeningChat | null>(null);
    const leavePendingComposer = useCallback(() => {
        const request = openingChat.current;
        if (!request) return false;
        openingChat.current = null;
        if (!request.origin) return false;
        request.origin.departed = takeNewChatDraft();
        request.origin.pane = useBrowserPaneStore.getState().holdDraft();
        useChatStore.getState().releaseDraftChoices();
        return true;
    }, []);

    // Local uploads belong to the mounted composer. An external chat opening
    // after a drop must not switch screens or restore its settings over them.
    const keepAttachedDraft = useCallback(() => {
        if (openingChat.current?.external) openingChat.current = null;
    }, []);

    // A new chat's first message: make the chat, then hand ChatView the text.
    const createChat = useCallback(async (text: string, request: OpeningChat) => {
        const origin = request.origin;
        // Snapshot choices before awaiting a model or session. A later New chat
        // can already have different folders, documents and privacy settings.
        const store = useChatStore.getState();
        const choices = request.external?.choices ?? draftChoices();
        setCreateError(null);
        setHeldForAgent(false);
        // While GAIA starts the message waits in the chat's queue, which checks the model when it sends.
        if (!mayBeStarting(useChatStore.getState()) && !(await ensureModel('chat'))) {
            // An open composer can put the text back alongside any follow-up.
            if (request.external) {
                if (request.external.separate || openingChat.current !== request || request.external.edited()) {
                    keepExternal(text, request.external, request.privateChat);
                } else {
                    request.external.restore();
                    setDraftText(text);
                    setNewChatSeed((n) => n + 1);
                }
            }
            return false;
        }
        let session;
        try {
            session = await api.createSession({
                title: NEW_CHAT_TITLE,
                agent_type: FLAGSHIP_AGENT_ID,
                document_ids: choices.draftDocumentIds,
                private: request.privateChat,
                folders: choices.draftFolder ? [choices.draftFolder] : [],
            });
        } catch (err) {
            if (!isFlagshipMissingError(err)) throw err;
            setFlagshipRefused(true);
            throw new FlagshipMissing();
        }
        if (flagshipMissingRef.current) {
            // Created after all: the agent list was stale (installed from the CLI meanwhile).
            setFlagshipRefused(false);
            void loadAgents().catch((err) => log.api.warn('Agent list unavailable', err));
        }
        // The chip may still show a guess if startup never reached the backend; the saved default wins.
        if (origin) origin.sessionId = session.id;
        let mode = choices.draftPermissionMode;
        if (!store.defaultPermissionModeKnown) {
            await loadDefaultPermissionMode()
                .catch((err) => log.api.warn("Default permission mode unavailable; using the chip's mode", err));
            if (!choices.draftPermissionModeChosen) mode = useChatStore.getState().defaultPermissionMode;
        }
        const offline = !choices.draftInternet;
        // Always sent, so the chat runs in exactly the mode its chip showed.
        // Set before the chat opens, so a refused message can wait in its box.
        let modeError: unknown = null;
        let internetUnset = false;
        try {
            await api.setPermissionMode(session.id, mode);
            // Off before the first turn, so not even that one goes online.
            internetUnset = true;
            if (offline) await api.setInternet(session.id, false);
        } catch (err) {
            modeError = err;
        }
        // The user may have moved on. Only the original, still-open composer
        // owns the follow-up, tabs and controls. Honor Send in the original chat.
        const left = openingChat.current !== request || request.external?.edited();
        if (openingChat.current === request) openingChat.current = null;
        // A hidden chat cannot use the desktop's page. Keep that request with
        // its tabs for review instead of dispatching it through the text queue.
        const browser = !!origin && (!!origin.elements || !!origin.pane?.open ||
            (!!browserPaneApi() && (hasGaiaBrowserCommand(text) || (!left && useBrowserPaneStore.getState().draftOpen))));
        if (origin?.elements) usePickedElementsStore.getState().restore(session.id, origin.elements);
        if (origin?.pane) useBrowserPaneStore.getState().finishDraft(origin.pane, session.id);
        const privateDraft = !!session.private || request.privateChat;
        // A queued reply must never overtake a page request still waiting for
        // its user. Keep the submitted replies with it until it actually starts.
        const followUps = browser ? origin?.followUps.splice(0) : undefined;
        if (origin) {
            const held = modeError || browser ? [text, ...(followUps ?? [])].join('\n\n') : '';
            moveNewChatDraft(session.id, privateDraft || !!origin.memoryOnly, held, origin.departed);
        } else if (modeError) keepDraft(chatDraftKey(session.id), text, privateDraft);
        addSession(session);
        if (origin?.project && !privateDraft) {
            void collectNewChat(origin.project, session.id).then((saved) => {
                if (!saved) setCreateError(getT()('work.notCollected'));
            });
        }
        if (left) {
            if (choices.researchOn && isResearchMessage(text)) store.setResearch(session.id, true);
            if (modeError) setCreateError(getT()(internetUnset ? 'newChat.internetFailed' : 'newChat.modeFailed', { error: requestErrorParam(modeError) }));
            else if (browser) setBrowserDraft(session.id);
            else store.updateQueue(session.id, (q) => enqueueFirst(q, text));
            return !modeError && !browser;
        }
        if (origin) {
            store.clearDraftDocuments();
            store.setDraftInternet(true);
            store.adoptDraftResearch(session.id, text);
            store.setDraftFolder(null);
            store.setDraftPrivate(false);
            store.resetDraftPermissionMode();
        }
        // Before the switch, so main moves the screen's tabs instead of showing the chat empty.
        // Setup and Connectors can start their own chats from a populated draft.
        if (origin) useBrowserPaneStore.getState().claimDraft(session.id);
        setCurrentSession(session.id);
        setMessages([]);
        setDraftText('');
        if (modeError) {
            const key = internetUnset
                ? (session.private ? 'newChat.internetFailed' : 'newChat.internetFailedKept')
                : (session.private ? 'newChat.modeFailed' : 'newChat.modeFailedKept');
            setCreateError(getT()(key, { error: requestErrorParam(modeError) }));
            return false;
        }
        setPendingPrompt({ sessionId: session.id, text, ...(origin?.memoryOnly && { memoryOnly: true }), ...(browser && { browser: true, followUps }) });
        return true;
    }, [addSession, setCurrentSession, setMessages, setPendingPrompt, loadAgents, loadDefaultPermissionMode]);

    const startChat = useCallback(async (text: string, origin?: ChatOrigin, documents?: string[]) => {
        if (leavePendingComposer()) {
            // A follow-up belongs to the departed box, including its privacy.
            setDraftText('');
            setNewChatSeed((n) => n + 1);
        }
        // Reserve privacy before releasing any of the composer's choices.
        const privateChat = useChatStore.getState().draftPrivate;
        const request: OpeningChat = { privateChat, origin, external: origin ? undefined : reserveExternalChoices(documents) };
        openingChat.current = request;
        try {
            return await createChat(text, request);
        } catch (err) {
            // The composer puts its own message back. An external request refused
            // for want of the agent waits under the same hint, unless we moved on.
            if (!request.external) throw err;
            const left = openingChat.current !== request || request.external.edited();
            if (!left) request.external.restore();
            if (!(err instanceof FlagshipMissing)) throw err;
            if (left || request.external.separate) {
                keepExternal(text, request.external, privateChat);
                return false;
            }
            const saved = readDraft(NEW_CHAT_DRAFT_KEY);
            const held = saved.trimEnd().endsWith(text) ? saved : [saved, text].filter(Boolean).join('\n\n');
            keepDraft(NEW_CHAT_DRAFT_KEY, held, useChatStore.getState().draftPrivate);
            setDraftText(held);
            setHeldForAgent(true);
            setNewChatSeed((n) => n + 1);
            return false;
        } finally {
            if (openingChat.current === request) openingChat.current = null;
        }
    }, [createChat, leavePendingComposer]);

    const newChat = useCallback(() => {
        // New chat while still on the start screen otherwise reuses the sending box.
        if (leavePendingComposer()) {
            setDraftText('');
            setNewChatSeed((n) => n + 1);
        }
        // The project stays while someone rewrites the message, not for the next one.
        if (!useWorkStore.getState().drafting && !readDraft(NEW_CHAT_DRAFT_KEY)) takeDraftProject();
        const store = useChatStore.getState();
        const outgoing = store.currentSessionId;
        // The caller may be inserting a skill into the same box.
        let returned: string | undefined;
        // A first message the chat had not sent yet comes back to the new chat's box.
        const unsent = store.pendingPrompt?.sessionId === outgoing ? store.pendingPrompt : null;
        if (unsent && !unsent.browser) {
            const key = chatDraftKey(unsent.sessionId);
            const followUp = readDraft(key);
            const privateChat = store.sessions.find((s) => s.id === outgoing)?.private;
            if ((unsent.memoryOnly && !privateChat) || followUp || readDraft(NEW_CHAT_DRAFT_KEY)) {
                // Keep it with its chat if the box is occupied or it depends on a window-only draft.
                keepDraft(key, [unsent.text, followUp].filter(Boolean).join('\n\n'), privateChat || unsent.memoryOnly);
            } else {
                if (privateChat) store.setDraftPrivate(true);
                returned = unsent.text;
                setDraftText(returned);
            }
            store.setPendingPrompt(null);
        }
        if (outgoing && isAbandonedDraft(outgoing, useChatStore.getState())) void cleanupAbandonedDraft(outgoing);
        store.setShowMemoryDashboard(false);
        store.setShowUsageDashboard(false);
        store.setShowSchedules(false);
        // New chat can be chosen before the initial link resolves, while the selection is already null.
        urlResolved.current = true;
        clearChatLink();
        rememberLastSession(null);
        setHeldForAgent(false);
        setCurrentSession(null);
        setMessages([]);
        setNewChatFocus((n) => n + 1);
        // Clear NewChat local attachments without unmounting a healthy NewChat.
        setNewChatAttachmentsReset((n) => n + 1);
        return returned;
    }, [leavePendingComposer, setCurrentSession, setMessages]);

    // ── Desktop tray: its icon follows this window; its menu acts here ──
    const openChatFromTray = useCallback((id: string) => leaveWork(() => {
        const store = useChatStore.getState();
        store.closeSettings();
        if (id !== store.currentSessionId) {
            void cleanupAbandonedDraft(store.currentSessionId);
            setMessages([]);
        }
        setCurrentSession(id);
    }), [setCurrentSession, setMessages]);
    const openChatFromNotification = useCallback((id: string) => {
        const store = useChatStore.getState();
        store.setShowMemoryDashboard(false);
        store.setShowUsageDashboard(false);
        store.setShowSchedules(false);
        setShowNotificationPanel(false);
        openChatFromTray(id);
    }, [openChatFromTray]);
    const prepareProject = useCallback((text: string, docs: string[], project?: string) => {
        const store = useChatStore.getState();
        const work = useWorkStore.getState();
        if (work.held || work.drafting || hasPickedElements(null) || openingChat.current || store.pendingPrompt ||
            readDraft(NEW_CHAT_DRAFT_KEY) || store.draftDocumentIds.length || store.unsentDrafts.length ||
            useBrowserPaneStore.getState().draftOpen) return false;
        newChat();
        store.addDraftDocuments(docs);
        useWorkStore.setState({ draftProject: project ?? null });
        setDraftText(text);
        setNewChatSeed((n) => n + 1);
        return true;
    }, [newChat]);
    const newChatFromTray = useCallback(() => leaveWork(() => {
        useChatStore.getState().closeSettings();
        newChat();
    }), [newChat]);
    // Settings would change what setup is choosing, so it waits with New chat.
    const setupOnScreen = setup.state === 'needed' || setup.state === 'addingLocal' || setup.state === 'upgrading' || setupAgain;
    useTrayBridge({
        openChat: openChatFromTray,
        newChat: newChatFromTray,
        refreshStatus: () => void checkSystemStatus(),
        setupRunning: setupOnScreen,
    });

    // The prompt waits in the box, so the user sees what goes to the model and sends it.
    // Written to the saved draft, which the new-chat box reads over a suggested prefill.
    const useSkill = useCallback((name: string) => {
        const unsent = newChat();
        const prompt = t.bare('settings.skills.tryPrompt', { name });
        const base = [readDraft(NEW_CHAT_DRAFT_KEY), unsent].filter(Boolean).join('\n\n');
        // A repeat Try with the prompt still in the box must not paste it twice.
        const text = base.trimEnd().endsWith(prompt) ? base : [base, prompt].filter(Boolean).join('\n\n');
        keepDraft(NEW_CHAT_DRAFT_KEY, text, useChatStore.getState().draftPrivate);
        setDraftText(text);
        // Remount even when the box is already open with this same text.
        setNewChatSeed((n) => n + 1);
    }, [newChat, t]);

    useEffect(() => {
        const onPersonalize = (e: Event) => {
            const req = (e as CustomEvent<PersonalizeRequest>).detail;
            useChatStore.getState().closeSettings();
            newChat();
            startChat(buildPersonalizePrompt(req))
                .catch((err) => setCreateError(err instanceof Error ? err.message : String(err)));
        };
        window.addEventListener(PERSONALIZE_EVENT, onPersonalize);
        return () => window.removeEventListener(PERSONALIZE_EVENT, onPersonalize);
    }, [newChat, startChat]);

    const finishSetup = useCallback((first?: StartCard) => {
        noteSetupWorked();
        setSetup({ state: 'ready' });
        reloadAgentsAfterSetup();
        void checkSystemStatus();
        if (!first) return;
        if (first.needs_input) {
            setDraftText(first.prompt);
            return;
        }
        startChat(first.prompt).catch((err) => setCreateError(err instanceof Error ? err.message : String(err)));
    }, [checkSystemStatus, startChat, reloadAgentsAfterSetup]);

    const leaveLocalSetup = useCallback(() => {
        setSetup({ state: 'ready' });
        void checkSystemStatus();
    }, [checkSystemStatus]);

    useEffect(() => {
        const open = () => {
            useChatStore.getState().closeSettings();
            setSetup({ state: 'addingLocal' });
        };
        window.addEventListener('gaia:set-up-local', open);
        return () => window.removeEventListener('gaia:set-up-local', open);
    }, []);

    // ── Keyboard shortcuts ─────────────────────────────────────────────
    const [showShortcuts, setShowShortcuts] = useState(false);
    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            const mod = e.ctrlKey || e.metaKey;
            if (!mod) return;
            // Behind a dialog these would act on a screen the user can't see; only the sheet's own key still closes it.
            if (isModalOpen()) {
                if (e.key === '/') { e.preventDefault(); setShowShortcuts(false); }
                return;
            }
            const key = e.key.toLowerCase();
            // Mod+N only in the desktop app (browsers open a window), and only ⌘ on a Mac, where Ctrl+N moves the caret.
            const modN = key === 'n' && !e.shiftKey && !e.altKey && isDesktopApp() && (isMacPlatform() ? e.metaKey : e.ctrlKey);
            if ((e.shiftKey && key === 'o') || modN) { e.preventDefault(); newChat(); }
            else if (!e.shiftKey && key === 'k') { e.preventDefault(); window.dispatchEvent(new CustomEvent('gaia:focus-search')); }
            else if (!e.shiftKey && key === 'b') { e.preventDefault(); useChatStore.getState().toggleSidebarCollapsed(); }
            else if (!e.shiftKey && e.key === ',') { e.preventDefault(); openSettings(); }
            else if (e.key === '/') { e.preventDefault(); setShowShortcuts((v) => !v); }
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [newChat, openSettings]);

    // The sidebar is a drawer on narrow windows: closed on load and when a
    // window narrows, open again when it widens (collapse is separate there).
    useEffect(() => {
        const mq = window.matchMedia?.(`(max-width: ${MOBILE_MAX_PX}px)`);
        if (!mq) return;
        const sync = () => setSidebarOpen(!mq.matches);
        sync();
        mq.addEventListener('change', sync);
        return () => mq.removeEventListener('change', sync);
    }, [setSidebarOpen]);

    // Follow the OS appearance when the preference is "match system".
    useEffect(() => {
        if (typeof window.matchMedia !== 'function') return;
        const mq = window.matchMedia('(prefers-color-scheme: light)');
        mq.addEventListener('change', syncSystemTheme);
        return () => mq.removeEventListener('change', syncSystemTheme);
    }, [syncSystemTheme]);

    // ── Mobile access ──────────────────────────────────────────────────
    useEffect(() => {
        api.getTunnelStatus()
            .then((s) => setTunnelActive(s.active === true))
            .catch((err) => log.system.debug('Mobile access unavailable', err));
    }, []);

    const tunnelActiveRef = useRef(tunnelActive);
    tunnelActiveRef.current = tunnelActive;

    // Every outcome is announced, so the session panel's switch never sticks on "Starting…".
    const openMobileAccess = useCallback(async () => {
        let active = tunnelActive;
        try {
            setShowMobileAccess(true);
            setTunnelError(null);
            if (tunnelActive) {
                setTunnelSetup(null);
                return;
            }
            const status = await api.startTunnel();
            // Kept until the retry answers, so the setup panel doesn't flash to "Starting".
            const notInstalled = status.reason === 'ngrok_not_installed';
            setTunnelSetup(notInstalled ? status.installCommands ?? [] : null);
            if (notInstalled) return;
            if (status.error) {
                log.system.error('Mobile access did not start', status.error);
                setTunnelError(status.error);
            } else {
                setTunnelActive(true);
                active = true;
            }
        } catch (err) {
            log.system.error('Could not start mobile access', err);
            setTunnelSetup(null);
            setTunnelError(err instanceof Error ? err.message : getT()('mobile.startFailed'));
        } finally {
            announceMobileAccess(active);
        }
    }, [tunnelActive]);

    const stopMobileAccess = useCallback(async () => {
        let active = tunnelActiveRef.current;
        try {
            await api.stopTunnel();
            setTunnelActive(false);
            active = false;
            setShowMobileAccess(false);
        } catch (err) {
            log.system.error('Could not stop mobile access', err);
            setTunnelError(err instanceof Error ? err.message : getT()('mobile.stopFailed'));
        } finally {
            announceMobileAccess(active);
        }
    }, []);

    // The session panel's Phone access toggle drives the same flow.
    useMobileAccessRequests((on) => { void (on ? openMobileAccess() : stopMobileAccess()); });
    useEffect(() => { announceMobileAccess(tunnelActive); }, [tunnelActive]);

    const damagedFile = useBackendStore((s) => s.lifecycle?.damagedFile ?? null);
    const isMobile = useMediaQuery(`(max-width: ${MOBILE_MAX_PX}px)`);

    // A transient status loss must not replace a UI that was already shown.
    const showStartup = shouldShowStartupScreen(
        setup.state === 'checking',
        initialized,
        mainUiShownRef.current,
    );
    const mainUiUp = !showStartup && setup.state !== 'needed' && setup.state !== 'backendDown';
    if (mainUiUp) mainUiShownRef.current = true;
    useEffect(() => { if (mainUiUp) void warmPages(); }, [mainUiUp]);
    useWorkAccess(mainUiUp && !damagedFile && !signInRequired, reloadSessions);

    // A remount on the same screen can already belong to a newer request.
    // Release only on navigation or an explicit New chat.
    const onNewChat = mainUiUp && !setupOnScreen && !damagedFile && !signInRequired &&
        !currentSessionId && !showMemoryDashboard && !showUsageDashboard;
    useLayoutEffect(() => {
        if (!onNewChat) leavePendingComposer();
    }, [onNewChat, leavePendingComposer]);

    // Nothing answers until it is repaired, whatever else was on screen.
    if (damagedFile) {
        return (
            <div className="app">
                <DamagedFileScreen file={damagedFile} onOpen={() => void useBackendStore.getState().openAfterRepair()} />
            </div>
        );
    }

    // Nothing works without the API token; the status poll clears this once the browser signs in.
    if (signInRequired) {
        return (
            <div className="app">
                <main className="startup" role="alert">
                    <p className="startup-text" dir="auto">{t('auth.signIn.title')}</p>
                    <p className="startup-text" dir="auto">{t('auth.signIn.hint', { command: 'gaia chat --ui' })}</p>
                </main>
            </div>
        );
    }

    // A PC set up before can chat while the check runs; a new one waits, so
    // the chat screen never appears and is then replaced by setup.
    if (showStartup) {
        return (
            <div className="app">
                <StartupWaiting />
            </div>
        );
    }

    if (setup.state === 'backendDown') {
        return (
            <div className="app">
                <StartupFailed error={setup.error} onCheckAgain={() => void checkSetup(true)} />
            </div>
        );
    }

    if (setup.state === 'upgrading') {
        return (
            <div className="app">
                <main className="startup" role="status" aria-live="polite" aria-label={t('setup.upgrading.notice')}>
                    <div className="loading-spinner" aria-hidden="true" />
                    <p className="startup-text">{t('setup.upgrading.notice')}</p>
                </main>
            </div>
        );
    }

    if (setup.state === 'needed' || setup.state === 'addingLocal' || setupAgain) {
        // Settings can open setup two ways; closing it goes back the way it came.
        const close = setupAgain
            ? () => runSetupAgain(false)
            : setup.state === 'addingLocal' ? leaveLocalSetup : undefined;
        return (
            <div className="app">
                <SetupScreen
                    onReady={(first, tour) => {
                        runSetupAgain(false);
                        if (tour) {
                            // A saved chat or a deep link can resolve while setup is open.
                            // Go to the composer and retire that pending navigation.
                            newChat();
                            setTourRequested(true);
                        }
                        finishSetup(first);
                    }}
                    onClose={close}
                />
                <ModelNeededDialog />
                <UpdateIndicator />
            </div>
        );
    }

    // Beside a chat or a new chat, in the desktop app only.
    const paneApi = !showMemoryDashboard && !showUsageDashboard && !showSchedules ? browserPaneApi() : undefined;
    const main = showMemoryDashboard ? (
        <Suspense fallback={<Loading />}><MemoryDashboard /></Suspense>
    ) : showUsageDashboard ? (
        <Suspense fallback={<Loading />}><UsageDashboard /></Suspense>
    ) : currentSessionId ? (
        <ChatView key={currentSessionId} sessionId={currentSessionId} />
    ) : (
        <NewChat key={newChatSeed} onSend={startChat} onWorkChat={openChatFromNotification} onFilesAdded={keepAttachedDraft} initialText={draftText} onPrefillUsed={consumePrefill} focusRequest={newChatFocus}
            clearAttachmentsRequest={newChatAttachmentsReset} agentMissing={flagshipMissing} agentRefused={heldForAgent}
            tourRequest={tourRequested ? consumeTourRequest : undefined} />
    );

    return (
        <div className="app">
            {!sidebarOpen && (
                <button className="sidebar-toggle" onClick={() => setSidebarOpen(true)} aria-label={t('sidebar.open')}>
                    <Menu size={18} />
                </button>
            )}
            <div
                className={`sidebar-overlay ${sidebarOpen ? 'visible' : ''}`}
                onClick={() => setSidebarOpen(false)}
                aria-hidden="true"
            />

            <ErrorBoundary area="sidebar" variant="compact">
                <Sidebar
                    chatListState={chatListState}
                    onNewChat={newChat}
                    onMobileAccess={isMobile ? undefined : () => void openMobileAccess()}
                    tunnelActive={tunnelActive}
                />
            </ErrorBoundary>

            <div className="main-content">
                {/* The setup check can wait a minute on a hung model server; the chat shows meanwhile, so the warning must too. */}
                {(setup.state === 'ready' || setup.state === 'checking' || (setup.state === 'serverDown' && serverHung)) && <ConnectionBanner onRetry={checkSystemStatus} backendSlow={backendSlow} backendError={backendError} />}
                {setup.state === 'serverDown' && !serverHung && (
                    <div className="app-notice is-warning" role="status">
                        <span>{t(setup.modelListUnread ? 'setup.modelListUnread.notice' : 'setup.serverDown.notice')}</span>
                        <button type="button" className="link-btn" onClick={() => void checkSetup(true)}>{t('setup.unknown.retry')}</button>
                        {/* Setup can't fix a list the server sends in the wrong shape. */}
                        {!setup.modelListUnread && <button type="button" className="link-btn" onClick={() => runSetupAgain(true)}>{t('setup.serverDown.setup')}</button>}
                    </div>
                )}
                {setup.state === 'unknown' && (setup.upgradeFailed ? (
                    <>
                        <div className="app-notice is-warning" role="status">
                            {serverInUse(setup.error) ? (
                                <div className="server-in-use">
                                    {t('setup.upgrading.inUse')}
                                    <details>
                                        <summary>{t('settings.errors.details')}</summary>
                                        <p dir="auto">{setup.error}</p>
                                    </details>
                                </div>
                            ) : <span>{t('setup.upgrading.failed', { error: setup.error })}</span>}
                            <button type="button" className="link-btn" onClick={() => void checkSetup()}>{t('setup.upgrading.retry')}</button>
                        </div>
                        <GoBackOffer className="app-go-back" />
                    </>
                ) : (
                    <div className="app-notice is-warning" role="status">
                        <span>{t('setup.unknown.failed', { error: setup.error })}</span>
                        <button type="button" className="link-btn" onClick={() => void checkSetup()}>{t('setup.unknown.retry')}</button>
                    </div>
                ))}
                {/* Model downloads, here when the sidebar that usually shows them is closed or collapsed. */}
                {(!sidebarOpen || sidebarCollapsed) && <DownloadChip placement="main" />}
                {flagshipMissing && <FlagshipAgentNotice onInstalled={loadAgents} noBuild={noAgentBuild} />}
                <HarnessNotice ready={setup.state === 'ready'} />
                <WhatsNew ready={setup.state === 'ready'} />
                {/* A restore that worked is passing news: a toast, so the page doesn't shift twice. */}
                {restoreNotice?.ok && (
                    <div className="toast app-restore-toast" role="status">{t('model.restore.done')}</div>
                )}
                {retiredMove && (
                    <div className="app-notice" role="status">
                        <span>{t('model.retired.moved', { from: isolate(retiredMove.from, 'ltr'), to: isolate(retiredMove.to, 'ltr') })}</span>
                        <button type="button" className="link-btn" onClick={() => { dismissRetiredMove(); openSettings('model'); }}>
                            {t('model.restore.pick')}
                        </button>
                        <button type="button" className="app-notice-close" onClick={dismissRetiredMove} aria-label={t('banner.dismiss')}>
                            <X size={14} />
                        </button>
                    </div>
                )}
                {restoreNotice && !restoreNotice.ok && (
                    <div className="app-notice is-warning is-dismissible" role="status">
                        <div className="app-notice-body">
                            <span>{restoreNotice.lost ? lostModelText(t, restoreNotice.lost) : restoreFailedText(t, restoreNotice)}</span>
                            <div className="app-notice-actions">
                                {restoreNotice.lost ? (
                                    <LostModelActions lost={restoreNotice.lost} className="link-btn" onUse={dismissRestoreNotice} onPick={() => openSettings('model')} />
                                ) : (
                                    <button type="button" className="link-btn" onClick={() => { dismissRestoreNotice(); openSettings('model'); }}>
                                        {t('model.restore.pick')}
                                    </button>
                                )}
                            </div>
                        </div>
                        <button type="button" className="app-notice-close" onClick={dismissRestoreNotice} aria-label={t('banner.dismiss')}>
                            <X size={14} />
                        </button>
                    </div>
                )}
                <UnsavedNotice />
                {storageFull && <div className="app-notice" role="alert">{t('newChat.unsavedStorage')}</div>}
                {browserDraft && waitingForPage && browserDraft !== currentSessionId && !createError && (
                    <div className="app-notice page-return" role="status">
                        <AppWindow size={18} aria-hidden="true" />
                        <span>{t('newChat.browserWaiting')}</span>
                        <button type="button" className="link-btn" onClick={() => {
                            openChatFromNotification(browserDraft);
                            setBrowserDraft(null);
                        }}>{t('notifications.devices.openChat')}</button>
                        <button type="button" className="app-notice-close" onClick={() => setBrowserDraft(null)} aria-label={t('banner.dismiss')}>
                            <X size={16} aria-hidden="true" />
                        </button>
                    </div>
                )}
                {/* Leaving the crashed area, or New chat again, clears the crash. */}
                <ErrorBoundary
                    resetKey={showMemoryDashboard ? 'memory' : showUsageDashboard ? 'usage' : (currentSessionId ?? `new-${newChatFocus}`)}
                    area="main"
                >
                    {main}
                </ErrorBoundary>
            </div>
            {paneApi && <BrowserPane api={paneApi} />}
            {!showMemoryDashboard && !showSchedules && <ArtifactPane />}

            {showMyWork && <Suspense fallback={null}><MyWork onOpen={openChatFromNotification} onPrepare={prepareProject} onDraft={newChat} /></Suspense>}
            {showSchedules && <Suspense fallback={null}><ScheduleManager /></Suspense>}
            {showDocLibrary && <Suspense fallback={null}><DocumentLibrary /></Suspense>}
            {showFileBrowser && <Suspense fallback={null}><FileBrowser onStartChat={(prompt, ids) => startChat(prompt, undefined, ids)} /></Suspense>}
            {showNotificationPanel && (
                <NotificationPopover>
                    <NotificationCenter onClose={() => setShowNotificationPanel(false)} onOpenChat={openChatFromNotification} />
                </NotificationPopover>
            )}
            {showMobileAccess && (
                <Suspense fallback={null}>
                    <MobileAccessModal
                        isOpen={showMobileAccess}
                        onClose={() => setShowMobileAccess(false)}
                        onStop={() => void stopMobileAccess()}
                        error={tunnelError}
                        setupCommands={tunnelSetup}
                        onRetry={() => void openMobileAccess()}
                    />
                </Suspense>
            )}
            {settingsSection && <SettingsDialog onUseSkill={useSkill} />}
            <ModelNeededDialog />
            <LogsDialog />
            <FeedbackPrompt />
            <FeedbackDialog />
            {showShortcuts && <ShortcutsDialog onClose={() => setShowShortcuts(false)} />}
            <UpdateIndicator />
            {createError && (
                <div className="toast toast-dismissible" role="alert">
                    <span>{createError}</span>
                    <button
                        type="button"
                        className="toast-dismiss"
                        onClick={() => setCreateError(null)}
                        aria-label={t('banner.dismiss')}
                    >
                        <X size={14} aria-hidden="true" />
                    </button>
                </div>
            )}
        </div>
    );
}

export default App;
