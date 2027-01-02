// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ContextCap } from '@webui/types/contextCap';
import type {
    ActiveModel,
    CloudPriceList,
    ChatCompacted,
    ContextChoice,
    ContextFit,
    ThinkingChoice,
    CustomModelReport,
    AgentCapabilities,
    AgentDownload,
    AgentPrograms,
    FlagshipAgent,
    AgentInfo,
    AgentInstallStatus,
    AgentMcpServer,
    AutomationAction,
    AutomationList,
    MCPServerStatus,
    ChatPerformance,
    ConnectorAccount,
    ConnectorDeviceAuthResponse,
    DeviceChange,
    ConnectorListEntry,
    ConnectorRow,
    ConnectorSignInEnd,
    ConnectorSignInTarget,
    ConnectorTestResponse,
    DisconnectOutcome,
    ContextUsageResult,
    ConsolidateMemoryResult,
    CreateSessionRequest,
    DiscordStatus,
    BrowseResponse,
    EmbeddingCoverage,
    FilePreviewResponse,
    FileSearchResponse,
    FollowUpOutcome,
    DocumentListResponse,
    DocumentResponse,
    DocumentStatus,
    GaiaClient,
    GatewayFields,
    GpuMemoryStatus,
    HealthResponse,
    IndexFolderResponse,
    LemonadeFound,
    LemonadeTarget,
    LemonadeTargetRequest,
    LocalModelStatus,
    TunnelStatus,
    KnowledgeCreateBody,
    KnowledgeUpdateBody,
    KnowledgeListParams,
    MemoryActivityDay,
    MemoryCleared,
    MemoryConversation,
    MemoryKnowledgeEntry,
    MemoryKnowledgeItem,
    MemoryReinitializeResult,
    MemoryTurn,
    EmbedderView,
    MemorySettings,
    MemoryStore,
    MemoryStats,
    MemoryToolStat,
    MemoryUpcomingItem,
    Message,
    MessageList,
    ModelNeed,
    ModelServerInfo,
    PreflightReport,
    ProviderSummary,
    ProviderSummaryList,
    RetryChoice,
    RetryResult,
    Goal,
    GoalStats,
    ParsedSchedule,
    AllPermissions,
    CommandsAskReason,
    DefaultPermissionMode,
    PermissionMode,
    PickedFile,
    ProviderModelsResponse,
    RebuildEmbeddingsResult,
    ReconcileMemoryResult,
    RefreshSystemContextResult,
    Schedule,
    ScheduleResult,
    ResourceUsage,
    Session,
    FileStatusList,
    SessionChanges,
    SessionEnvironment,
    SessionGit,
    SessionOutputs,
    DocumentContent,
    DocumentSaved,
    DocumentEvent,
    DocumentList,
    SessionList,
    SavedGrant,
    SessionPermissions,
    SessionSearchResponse,
    SessionSearchResult,
    SetupCheck,
    SetupPlan,
    SetupRunStatus,
    Settings,
    SkillList,
    SpeechModel,
    ImageSettings,
    SpeechSettings,
    FeaturedLibraries,
    LinkAddResult,
    LinkPreview,
    SpendingReport,
    ChatSpending,
    UsageReport,
    StartScreen,
    StreamEvent,
    SystemStatus,
    WarmUpStatus,
    ToolConfirmRequest,
    FileDiff,
    TurnChanges,
    UndoResult,
    UndoSettings,
    ChatRetention,
    UserInputRequest,
    HarnessView,
    RunModesView,
    WhatsNewStatus,
} from './client.types';
import { foldText, splitMatch } from '@webui/utils/chatSearch';
import { FLAGSHIP_AGENT_ID } from '@webui/utils/newTask';

import { generatedAudioPath } from './constants';
import { GaiaApiError, GaiaConfigError } from './errors';

function cloneNested<T>(source: Record<string, Record<string, T>> | undefined): Record<string, Record<string, T>> {
    return Object.fromEntries(Object.entries(source ?? {}).map(([key, inner]) => [key, { ...inner }]));
}

/** Half the body, then all of it, as the pinned transport reports a real upload. */
function reportProgress(total: number, onUploadProgress?: (sent: number, total: number) => void): void {
    if (!onUploadProgress || total <= 0) return;
    onUploadProgress(Math.floor(total / 2), total);
    onUploadProgress(total, total);
}

const FULL_FEATURED_STORE: MemoryStore = { agent: 'gaiapy', supports: { goals: true } };
// The PC's words for a pc_or_device route a device it didn't allow calls (ui/security.py).
const SAVED_PC_ONLY = "Do this on the PC running GAIA or on a paired device the PC allowed. It isn't allowed over mobile access or from another computer.";
// The PC's refusals for Workspace (ui/routers/chat.py): a chat with no folders, and as the default for new chats.
const WORKSPACE_NO_FOLDERS = "Add a folder to this chat first: Workspace access covers only the chat's folders.";
const WORKSPACE_NOT_DEFAULT = "Workspace access is set per chat, because it covers that chat's folders. New chats can start in Ask, Auto or Full access.";
const ZERO_TOKENS = { answers: 0, tokens_in: 0, tokens_cached: 0, tokens_reuse_unknown: 0, tokens_out: 0, uncounted: 0 };

const EMPTY_PERFORMANCE: ChatPerformance = {
    latest_message_id: null,
    turns: [],
    totals: {
        turns: 0,
        wall_seconds: null,
        model_seconds: null,
        gaia_seconds: null,
        tokens_in: null,
        tokens_cached: null,
        tokens_out: null,
        tool_calls: null,
        loads: 0,
        load_seconds: null,
        usd: null,
        unpriced_turns: 0,
    },
    now: { model: null, provider: 'unknown', loaded: null, device: null, backend: null, ctx_size: null, weights_gb: null, kv_cache_gb: null, free_gb: null, error: null },
};

export interface FakeClientData {
    sessions?: Session[];
    schedules?: Schedule[];
    /** Past runs by schedule name, newest first. */
    scheduleResults?: Record<string, ScheduleResult[]>;
    /** What editSchedule does instead of saving: an Error is thrown, and `'saving'` never answers. */
    editScheduleError?: Error | 'saving';
    messages?: Record<string, Message[]>;
    /** What every send streams back; a function takes the sent text and streams what a test scripts. */
    replies?: StreamEvent[] | ((message: string) => AsyncIterable<StreamEvent>);
    /** What attachToRun replays, by chat; a chat not listed has no turn running. */
    running?: Record<string, StreamEvent[]>;
    connectors?: ConnectorListEntry[];
    agents?: AgentInfo[];
    /** Grants by connector id, then namespaced agent id. */
    grants?: Record<string, Record<string, string[]>>;
    /** Activations by connector id, then namespaced agent id. */
    activations?: Record<string, Record<string, boolean>>;
    agentMcps?: AgentMcpServer[];
    /** What each poll of getAgentInstallStatus answers, in turn; the last one repeats. */
    installStatuses?: AgentInstallStatus[];
    /** Makes uploadFile reject, as a refused file does. */
    uploadError?: GaiaApiError;
    /** What getActiveModel answers, and what selectModel last picked. */
    activeModel?: ActiveModel;
    /** What listProviderModels answers, by provider. */
    providerModels?: Record<string, ProviderModelsResponse>;
    /** What getWhatsNew answers; markWhatsNewShown turns it off. */
    whatsNew?: WhatsNewStatus;
    /** Makes markWhatsNewShown fail with this, as a 409 does once another app showed the list. */
    whatsNewShownError?: GaiaApiError;
    /** What getContextCap answers; setContextCap updates it. */
    contextCap?: ContextCap;
    /** What getContextChoice answers, by model; setContextChoice updates it. */
    contexts?: Record<string, ContextChoice>;
    /** What getThinkingChoice answers, by model; setThinkingChoice updates it. */
    thinking?: Record<string, ThinkingChoice>;
    /** Makes downloadModel fail with this, as the PC's 403 does for a phone. */
    modelDownloadError?: GaiaApiError;
    /** What checkCustomModel answers, by link. */
    customReports?: Record<string, CustomModelReport>;
    /** Makes selectModel fail with this. */
    selectError?: GaiaApiError;
    /** What getRunModes answers; a select, update or reset fails with 503 without it. */
    runModes?: RunModesView;
    /** Makes selectRunMode, updateRunMode and resetRunMode fail with this. */
    runModeError?: GaiaApiError;
    /** What getHarness answers (an Error rejects); a PC running Full with nothing to say when unset. */
    harness?: HarnessView | Error;
    /** Makes updateHarness and postHarnessNotice fail with this. */
    harnessError?: GaiaApiError;
    /** What getWarmUp answers; a function can answer differently per poll. */
    warmUp?: WarmUpStatus | (() => WarmUpStatus);
    /** Makes getWarmUp or requestWarmUp fail with this. */
    warmUpError?: GaiaApiError;
    /** What getPermissions answers, by chat; a chat not listed asks first. */
    permissions?: Record<string, PermissionMode>;
    /** The "always allow" grants by chat. */
    permissionGrants?: Record<string, { key: string; label: string }[]>;
    /** The chat's folders Workspace covers, by chat; a chat not listed has none, so Workspace is refused as on the PC. */
    workspaceFolders?: Record<string, string[]>;
    /** Why commands still ask in Workspace (the PC has no sandbox for them); unset, they run sandboxed. */
    commandsAsk?: CommandsAskReason;
    /** The mode new chats start in. */
    defaultPermissionMode?: DefaultPermissionMode;
    /** Answers the default-mode PUT with the 403 the PC gives a phone. */
    defaultModePcOnly?: boolean;
    /** The "always allow" answers kept for every chat. */
    savedGrants?: SavedGrant[];
    /** Answers a removal of a saved grant, and an allow kept for every chat, with the 403 the PC gives a device it didn't allow. */
    savedGrantsPcOnly?: boolean;
    /** Answers downloadModel and loadModel with that error, as a PC that refuses the phone does. */
    modelActionError?: GaiaApiError;
    /** What getContextUsage answers. */
    contextUsage?: ContextUsageResult;
    /** What getContextFit answers when it is asked without a size; asked with one, a local chat's `fit` is worked out from its history budget. */
    contextFit?: ContextFit;
    /** What compactChat answers; it throws a 503 when none is given. */
    compacted?: ChatCompacted;
    /** Makes compactChat fail with this, as the PC's 409 does while the chat is answering. */
    compactError?: GaiaApiError;
    /** What retryWith answers; an error is thrown as it is. */
    retryResult?: RetryResult | Error;
    /** What chooseRetry answers for a kept retry. */
    retryChoice?: RetryChoice;
    /** What getChatPerformance answers. */
    chatPerformance?: ChatPerformance;
    /** What getFollowUpOutcome answers; a function may throw to script a 409. */
    followUpOutcome?: FollowUpOutcome | (() => FollowUpOutcome);
    /** Makes sendFollowUp reject, as a turn that can't take the message does. */
    followUpRefusal?: GaiaApiError;
    status?: SystemStatus;
    /** What getLocalModelStatus answers; restarting it records the call. */
    localModel?: LocalModelStatus;
    /** What getTunnelStatus answers. */
    tunnel?: TunnelStatus;
    /** What getGpuMemory answers (the same status whatever size is asked for); an Error is thrown. */
    gpuMemory?: GpuMemoryStatus | Error;
    /** What getModelNeed answers, by job; a job not listed needs nothing. */
    modelNeeds?: Partial<Record<ModelNeed['job'], ModelNeed>>;
    /** What getSetupStatus answers. */
    setupStatus?: SetupRunStatus;
    skills?: SkillList;
    featuredLibraries?: FeaturedLibraries;
    linkPreview?: (url: string) => LinkPreview;
    linkAdd?: (request: { url: string; names: string[]; pin: string; allowCode: boolean }) => LinkAddResult;
    resources?: ResourceUsage;
    start?: StartScreen;
    /** What a sign-in with a code starts with; a connector without `supports_device_code` is refused, as the PC does. */
    deviceSignIn?: ConnectorDeviceAuthResponse;
    /** How the PC reports a sign-in ended; unset waits until the watch is dropped. */
    signInEnd?: ConnectorSignInEnd;
    /** What testConnector answers (`{ ok: true }` when unset); an Error is thrown. */
    connectorTest?: ConnectorTestResponse | Error;
    /** What a disconnect reports about the provider-side revoke; `{}` when unset. */
    disconnectOutcome?: DisconnectOutcome | null;
    /** What listDeviceChanges answers, newest first; an Error is thrown, and `'loading'` never answers. */
    deviceChanges?: DeviceChange[] | Error | 'loading';
    /** What watchSessionEvents streams before it ends; the real stream never ends on its own. */
    sessionEvents?: unknown[];
    /** Most chats a search returns before it says `truncated`. */
    searchLimit?: number;
    /** Makes the chat list fail with this error. */
    sessionsError?: Error;
    /** Makes every search fail with this message. */
    searchError?: string;
    /** Each check answers the next entry (the last one repeats); an Error entry is thrown. */
    setupChecks?: (SetupCheck | Error)[];
    /** Each status read answers the next entry (the last one repeats); defaults to idle. */
    setupStatuses?: (SetupRunStatus | Error)[];
    setupPlan?: SetupPlan;
    modelServer?: ModelServerInfo;
    providers?: ProviderSummaryList;
    /** What getSpending answers; setting the limit or allowing the month changes it. */
    spending?: SpendingReport;
    /** What getUsage answers; an Error is thrown. Clearing the history empties it. */
    usage?: UsageReport | Error;
    /** What getChatSpending answers. */
    chatSpending?: ChatSpending;
    /** What getCloudPrices answers, by provider. */
    cloudPrices?: Record<string, CloudPriceList>;
    /** What applyGpuMemory and revertGpuMemory answer (else `gpuMemory`); an Error is thrown. */
    gpuMemoryChange?: GpuMemoryStatus | Error;
    /** What fixSetupNpuMemlock answers (else `npuRecheck`); an Error is thrown. */
    npuMemlockFix?: SetupPlan | Error;
    /** What recheckSetupNpu answers; an Error is thrown. */
    npuRecheck?: SetupPlan | Error;
    /** What getPreflight answers; an Error is thrown. */
    preflight?: PreflightReport | Error;
    /** What getLemonadeTarget answers; an Error is thrown. */
    lemonadeTarget?: LemonadeTarget | Error;
    /** Thrown by setModelServerBackend and setLemonadeTarget, as the PC's 403 is. */
    serverChangeError?: Error;
    /** Thrown by addProvider. */
    providerAddError?: Error;
    /** Providers the PC's own Lemonade Server lacks: connect and add answer 409 `users_server_ask` until sent with the person's yes. */
    usersServerLacks?: string[];
    /** Thrown by removeProvider. */
    providerRemoveError?: Error;
    /** Thrown by chooseSetupModelsFolder. */
    modelsFolderError?: Error;
    /** What getMcpStatus answers. */
    mcpServers?: MCPServerStatus[];
    /** What detectLemonade answers; an Error is thrown. */
    lemonadeDetect?: { found: LemonadeFound | null; unchecked?: string[] } | Error;
    documents?: DocumentListResponse;
    /** Makes every upload fail with this error. */
    documentUploadError?: Error;
    /** The state an uploaded document comes back in; defaults to complete. */
    uploadStatus?: DocumentResponse['indexing_status'];
    /** Folders on the PC, by path: uploadDocumentByPath answers the PC's is_folder 400, and indexFolder answers this (an Error is thrown). */
    pcFolders?: Record<string, IndexFolderResponse | Error>;
    /** What getDocumentStatus answers, by document; one not listed reports its row's status. */
    documentStatuses?: Record<string, Partial<DocumentStatus>>;
    /** Makes a library action on a document reject with this message, by action. */
    documentFailures?: Partial<Record<DocumentAction, string>>;
    /** What browseFiles answers, by path ('' for no path); `'denied'` is the PC refusing the folder, and one not listed is a 404. */
    fileFolders?: Record<string, BrowseResponse | 'denied'>;
    /** What searchFiles answers, whatever the query. */
    fileSearch?: FileSearchResponse;
    /** What getFilePreview answers, by path; a path not listed is a 404. */
    filePreviews?: Record<string, FilePreviewResponse>;
    /** What getDocumentBytes answers, by document id; one not listed is a 404. */
    fileBytes?: Record<string, Uint8Array>;
    /** What getCapabilities answers, by chat; a chat not listed has no agent running (409). */
    capabilities?: Record<string, AgentCapabilities>;
    /** What listArtifacts answers, by chat; a chat not listed has written no documents. */
    artifacts?: Record<string, DocumentList['items']>;
    /** What readArtifact answers, by `chat\npath`; a `GaiaApiError` is thrown as it is, and one not listed is the PC's `gone` refusal. */
    artifactContent?: Record<string, DocumentContent | GaiaApiError>;
    /** What watchArtifact sends before it waits, by `chat\npath`; `hang` leaves the stream open after them. */
    artifactEvents?: Record<string, { events: DocumentEvent[]; hang?: boolean }>;
    /** What each saveArtifact answers, in turn: a `GaiaApiError` is thrown, `hang` never answers. Once used up, a save succeeds with version `saved-<n>` and later reads return the saved text. */
    artifactSaveAnswers?: (DocumentSaved | GaiaApiError | 'hang')[];
    /** What getOutputs answers, by chat; a chat not listed has produced nothing. */
    outputs?: Record<string, SessionOutputs>;
    /** What getFileStatus answers, by path; a path not listed is reported as unchecked. */
    fileStatus?: Record<string, FileStatusList['files'][number]>;
    /** What getEnvironment answers, by chat; removing a folder and the internet switch change it. A chat not listed is a 404. */
    environments?: Record<string, SessionEnvironment>;
    memorySettings?: MemorySettings;
    memoryEmbedder?: EmbedderView;
    /** What getImageSettings answers; updateImageSettings changes it. */
    imageSettings?: ImageSettings;
    /** What getSpeechSettings answers; updateSpeechSettings changes it. */
    speechSettings?: SpeechSettings;
    /** What getSpeechModel answers; defaults to downloaded. */
    speechModel?: SpeechModel;
    /** Thrown by speak. */
    speechError?: Error;
    /** What listGoals answers; approve, reject, cancel and delete change it. */
    goals?: Goal[] | Error;
    /** What getGoalStoreHealth answers. */
    goalStoreError?: string | null;
    /** Whether getGoalStoreHealth says the list is damaged; resetGoalStore clears it. */
    goalStoreDamaged?: boolean;
    /** Thrown by resetGoalStore. */
    goalStoreResetError?: Error;
    /** What getAgentPrograms answers; an Error is thrown. A save of the agent program changes `current`, and a finished download installs gaiacpp. */
    agentPrograms?: AgentPrograms | Error;
    /** What startAgentDownload answers (a download from nothing when unset); an Error is thrown. */
    agentDownloadStart?: AgentDownload | Error;
    /** Each getAgentDownload answers the next entry (the last one repeats); an Error entry is thrown. Unset, the listing's download. */
    agentDownloads?: (AgentDownload | Error)[];
    /** Thrown by updateSettings when it carries `flagship_agent`, as the PC's 403, 409 or 422 is. */
    flagshipAgentError?: Error;
    /** What getSettings answers; setNetworkPolicy changes it. */
    settings?: Settings;
    /** Thrown by setNetworkPolicy, as the PC's 403 is. */
    networkPolicyError?: Error;
    /** What listTurnChanges answers, by chat. */
    turnChanges?: Record<string, TurnChanges[]>;
    /** What getSessionChanges answers, by chat; a chat not listed has changed nothing. Undo all empties it. */
    sessionChanges?: Record<string, SessionChanges>;
    /** What getSessionGit answers, by chat; a chat not listed is in no repository. */
    sessionGit?: Record<string, SessionGit>;
    /** What getTurnDiff answers, by turn. */
    turnDiffs?: Record<string, FileDiff[]>;
    /** Answers undoTurn with this unless forced, as the PC does for a file changed since. */
    undoConflict?: GaiaApiError;
    /** What getChatRetention answers. */
    chatRetention?: ChatRetention;
    /** What getUndoSettings answers; updateUndoSettings changes it. */
    undoSettings?: UndoSettings;
    /** What listAutomations answers; an Error is thrown. Pause, resume and remove change it. */
    automations?: AutomationList | Error;
    /** What getDiscordStatus answers; an Error is thrown (a phone gets the PC's 403). Connect, pair, start, stop and disconnect change it. */
    discordStatus?: DiscordStatus | Error;
    /** The pairing code a connect or pair answers with; none when unset, as for a device that didn't start the pairing. */
    discordPairingCode?: string;
    /** Whether a connected bot is public (the connect answer's `bot_public`). */
    discordBotPublic?: boolean;
    /** Thrown by deleteSession for these chat ids. */
    deleteSessionErrors?: Record<string, Error>;
    /** Thrown by updateMemorySettings. */
    memorySettingsError?: Error;
    /** Whose memory the PC serves; Full-featured's when absent. */
    memoryStore?: MemoryStore;
    memoryStoreError?: Error;
    /** Thrown by removeSkill. */
    skillRemoveError?: Error;
    /** Thrown by setMemoryEmbedder. */
    memoryEmbedderError?: Error;
    /** Each stats read answers the next entry (the last one repeats); an Error entry is thrown. */
    memoryStats?: (MemoryStats | Error)[];
    embeddingCoverage?: EmbeddingCoverage;
    /** What the activity read answers for a range in days; an Error is thrown. */
    memoryActivity?: (days: number) => MemoryActivityDay[] | Error;
    memoryTools?: MemoryToolStat[] | Error;
    /** The memories the browsers list; an Error makes the list fail. Adds, edits and forgets change it. Fields a row leaves out read as a fresh, unused memory. */
    memoryKnowledge?: (MemoryKnowledgeItem & Partial<MemoryKnowledgeEntry>)[] | Error;
    /** What a knowledge list reports as its total, when more memories exist than the list holds (a short "Showing x of y" scene). */
    memoryKnowledgeTotal?: number;
    /** The conversations in memory, newest first, with each one's turns; an Error makes the reads fail. */
    memoryConversations?: { sessions: MemoryConversation[]; turns: Record<string, MemoryTurn[]> } | Error;
    memoryUpcoming?: MemoryUpcomingItem[] | Error;
    /** What each maintenance POST answers; an Error makes it fail. Unlisted ones answer a zero result. */
    memoryActionResults?: {
        consolidate?: ConsolidateMemoryResult | Error;
        rebuildEmbeddings?: RebuildEmbeddingsResult | Error;
        reconcile?: ReconcileMemoryResult | Error;
        rebuildFts?: Error;
        refreshSystemContext?: RefreshSystemContextResult | Error;
    };
}

export type DocumentAction = 'cancel' | 'delete' | 'reindex';

export type KnowledgeCall =
    | { action: 'add'; body: KnowledgeCreateBody }
    | { action: 'update'; id: string; body: KnowledgeUpdateBody }
    | { action: 'delete'; id: string };

export type GoalCall =
    | { action: 'create'; title: string; description: string; priority: string }
    | { action: 'approve' | 'reject' | 'cancel' | 'retry' | 'delete'; id: string }
    | { action: 'resetStore' };

export interface FakeGaiaClient extends GaiaClient {
    /** Each goal create, approve, reject, cancel and delete, in order. */
    readonly goalCalls: GoalCall[];
    readonly sent: { sessionId: string; message: string }[];
    readonly created: CreateSessionRequest[];
    readonly cancelled: string[];
    readonly deleted: { sessionId: string; messageId: number }[];
    readonly pinned: { sessionId: string; pinned: boolean }[];
    /** Each undoTurn call, in order. */
    readonly undone: { sessionId: string; turnId: string; force: boolean }[];
    readonly deletedSessions: string[];
    readonly read: string[];
    readonly deletedOne: { sessionId: string; messageId: number }[];
    readonly confirmations: ToolConfirmRequest[];
    readonly answers: UserInputRequest[];
    readonly scheduleActions: { action: 'pause' | 'resume' | 'run' | 'delete' | 'edit'; name: string }[];
    readonly automationActions: { action: AutomationAction | 'delete'; ref: string }[];
    readonly followUps: { sessionId: string; text: string }[];
    readonly restarts: { confirm: boolean }[];
    readonly selected: string[];
    /** Each run-mode write, in order: `select`, `update` (with its chat model) or `reset`. */
    readonly runModeCalls: { call: 'select' | 'update' | 'reset'; mode: string; chat?: string }[];
    /** Each updateHarness body, and `notice` for each postHarnessNotice, in order. */
    readonly harnessCalls: (HarnessUpdateBody | 'notice')[];
    readonly customAdds: { url: string; quant?: string }[];
    /** Every retryWith asked, in order. */
    readonly retries: { sessionId: string; messageId: number; model: string }[];
    /** Every chooseRetry asked, in order. */
    readonly kept: { sessionId: string; messageId: number; keep: 'original' | 'retry' }[];
    readonly customRemoved: string[];
    readonly skillsRemoved: string[];
    /** Every setContextCap asked, in order. */
    readonly capSets: { maxContextTokens: number | null; model: string | null }[];
    readonly contextSets: { model: string; ctxSize: number | null }[];
    /** The sizes compactChat was asked to fit, in order. */
    readonly compactions: { sessionId: string; ctxSize: number }[];
    /** The thinking levels setThinkingChoice was asked to save, in order. */
    readonly thinkingSets: { model: string; level: string | null }[];
    /** How often markWhatsNewShown succeeded. */
    readonly whatsNewMarks: { count: number };
    /** How often memory was wiped (clears) and wiped then re-collected (reinitializes). */
    readonly memoryWipes: { clears: number; reinitializes: number };
    /** The monthly limits saved (null removes it), and how often the month was allowed. */
    readonly spendingLimitSets: (number | null)[];
    readonly spendingAllows: { count: number };
    readonly usageClears: { count: number };
    /** The files uploadFile took, in order. */
    readonly uploads: { name: string; size: number }[];
    readonly downloads: { modelId: string; acknowledgeLowDisk: boolean }[];
    readonly dismissedDownloads: string[];
    readonly modelDownloads: { modelName: string; force: boolean; loadAfter: boolean }[];
    readonly warmUpRequests: boolean[];
    readonly modelLoads: { modelName: string; force: boolean; ctxSize?: number }[];
    readonly removals: string[];
    readonly backendSets: string[];
    /** The values setExperimentalBackends was asked to save, in order. */
    readonly experimentalSets: boolean[];
    /** How many times startAgentDownload was asked. */
    readonly agentDownloadStarts: number;
    /** The agent programs updateSettings was asked to save, in order, refused ones included. */
    readonly flagshipAgentSets: FlagshipAgent[];
    /** The text each speak call was given, in order. */
    readonly spoken: string[];
    readonly targetSets: LemonadeTargetRequest[];
    /** The setup model choices saved, in order. */
    readonly setupChoices: { kind: 'chat' | 'vision' | 'skip'; modelId: string | null; flag?: boolean }[];
    /** The providers connectProvider was asked for, in order. */
    readonly connects: string[];
    /** The connects and adds sent with the person's yes to change their own Lemonade Server, by provider id. */
    readonly serverChangesAllowed: string[];
    /** Each code sign-in started for another account or an existing one. */
    readonly deviceSignInTargets: { connectorId: string; target: ConnectorSignInTarget }[];
    /** Each account call made: a default choice, one account's removal, or a whole-connector disconnect. */
    readonly accountCalls: ({ kind: 'default' | 'disconnect'; connectorId: string; accountId: string } | { kind: 'disconnectAll'; connectorId: string })[];
    /** Each pending sign-in dropped. */
    readonly flowCancels: string[];
    /** The providers connectProvider was sent a typed key for, in order (never the key). */
    readonly keyedConnects: string[];
    /** The gateway fields each keyed connect carried, in order. */
    readonly gatewayConnects: { provider: string; gateway: GatewayFields }[];
    /** The providers whose saved key forgetProviderKey cleared, in order. */
    readonly keyRemovals: string[];
    /** Each provider addProvider was asked to add, by name and address (never the key), in order. */
    readonly providerAdds: { name: string; base_url: string }[];
    /** The providers removeProvider removed, in order. */
    readonly providerRemovals: string[];
    /** The models folders chooseSetupModelsFolder was asked for, in order; null is the default. */
    readonly modelsFolderChoices: (string | null)[];
    /** Every Discord write, in order; a connect is recorded without its token. */
    readonly discordActions: ('connect' | 'start' | 'takeOver' | 'stop' | 'restart' | 'forgetAlways' | 'pair' | 'disconnect')[];
    /** The GPU memory changes asked for, in order: an apply with its size, or a revert. */
    readonly gpuMemoryChanges: ({ action: 'apply'; settingGb: number } | { action: 'revert' })[];
    /** How many times fixSetupNpuMemlock was asked. */
    readonly npuMemlockFixes: number;
    /** How many times recheckSetupNpu was asked. */
    readonly npuRechecks: number;
    /** How many times retryKeyStore was asked. */
    readonly keyStoreRetries: number;
    readonly documentActions: { action: DocumentAction; docId: string }[];
    readonly setupStarts: { skipChatModel: boolean; gaiaLemonade: boolean; upgradeEmbedded: boolean; serverOnly: boolean }[];
    readonly detached: { sessionId: string; docId: string }[];
    readonly installs: string[];
    readonly uploaded: PickedFile[];
    /** The PC paths indexed with uploadDocumentByPath, with the chat that was named. */
    readonly uploadedPaths: { filepath: string; sessionId: string }[];
    /** Each indexFolder call, with the chat that was named. */
    readonly indexedFolders: { folderPath: string; recursive: boolean; sessionId: string }[];
    readonly attached: { sessionId: string; docId: string }[];
    readonly capabilityReads: string[];
    /** Each saveArtifact call, in order. */
    readonly artifactSaves: { sessionId: string; path: string; content: string; baseVersion: string }[];
    /** Each folder removal and internet switch, in order. */
    /** Each commit and pull request the phone confirmed, in order. */
    readonly gitActions: { sessionId: string; kind: 'commit' | 'pr'; root: string; text: string }[];
    readonly environmentChanges: ({ sessionId: string; add: string } | { sessionId: string; remove: string } | { sessionId: string; internet: boolean })[];
    /** Each memory maintenance POST, in order. */
    readonly memoryActions: string[];
    /** Each memory add, edit and forget, in order. */
    readonly knowledgeCalls: KnowledgeCall[];
    /** The params of each knowledge list read, in order. */
    readonly knowledgeReads: KnowledgeListParams[];
    /** Each conversation search's query, in order. */
    readonly conversationSearches: string[];
    /** The range of each activity read, in order. */
    readonly memoryActivityReads: number[];
    /** How many times the stats were read. */
    readonly memoryStatsReads: number;
}

type HarnessUpdateBody = Parameters<GaiaClient['updateHarness']>[0];

const ALL_PARTS: HarnessView['parts'] = { memory: true, document_search: true, image_reading: true, web: true, skills: true, media: true, helpers: true, full_model_server: true };

/** A PC that runs everything and has no lighter-mode notice to show. */
export const FULL_HARNESS: HarnessView = {
    mode: 'full', auto: true, auto_reason: 'ram', recommended: 'full', recommended_reason: 'ram', ram_gb: 64, chat_model: 'Gemma 4 E4B',
    image_reading_available: true, embedder_mb: 780, overrides: {}, parts: ALL_PARTS,
    part_ids: ['memory', 'document_search', 'image_reading', 'web', 'skills', 'media', 'helpers', 'full_model_server'],
    // As src/gaia/harness_modes.json.
    modes: {
        light: { ...ALL_PARTS, memory: false, document_search: false, image_reading: false, skills: false, media: false, helpers: false, full_model_server: false },
        balanced: { ...ALL_PARTS, media: false, helpers: false, full_model_server: false },
        full: ALL_PARTS,
    },
    applies_to: {
        memory: ['gaiapy', 'gaiacpp'], document_search: ['gaiapy', 'gaiacpp'], image_reading: ['gaiapy', 'gaiacpp'], web: ['gaiapy', 'gaiacpp'],
        skills: ['gaiapy', 'gaiacpp'], media: ['gaiapy'], helpers: ['gaiacpp'], full_model_server: ['gaiapy', 'gaiacpp'],
    },
    harness: 'gaiapy', saved_mb: 0, mode_saved_mb: { light: 2930, balanced: 1090, full: 0 }, busy: false, notice: false,
};

/** The PC in `mode`, chosen automatically for its 16 GB, with that mode's parts. */
export function harnessIn(mode: HarnessView['mode'], extra: Partial<HarnessView> = {}): HarnessView {
    return { ...FULL_HARNESS, mode, recommended: mode, ram_gb: 16, parts: FULL_HARNESS.modes[mode], saved_mb: FULL_HARNESS.mode_saved_mb[mode], ...extra };
}

export function createFakeClient(data: FakeClientData = {}): FakeGaiaClient {
    const sessions = [...(data.sessions ?? [])];
    const messages = data.messages ?? {};
    const replies = data.replies ?? [{ type: 'done' } as StreamEvent];
    const running = data.running ?? {};
    const sent: FakeGaiaClient['sent'] = [];
    const created: CreateSessionRequest[] = [];
    const cancelled: string[] = [];
    const deleted: FakeGaiaClient['deleted'] = [];
    const pinned: FakeGaiaClient['pinned'] = [];
    const undone: FakeGaiaClient['undone'] = [];
    const deletedSessions: string[] = [];
    const read: string[] = [];
    const deletedOne: FakeGaiaClient['deletedOne'] = [];
    const confirmations: ToolConfirmRequest[] = [];
    const answers: UserInputRequest[] = [];
    const grants: Record<string, Record<string, string[]>> = cloneNested(data.grants);
    const activations: Record<string, Record<string, boolean>> = cloneNested(data.activations);
    const restarts: FakeGaiaClient['restarts'] = [];
    const selected: string[] = [];
    const runModeCalls: FakeGaiaClient['runModeCalls'] = [];
    const harnessCalls: FakeGaiaClient['harnessCalls'] = [];
    const customAdds: FakeGaiaClient['customAdds'] = [];
    const retries: FakeGaiaClient['retries'] = [];
    const kept: FakeGaiaClient['kept'] = [];
    const customRemoved: string[] = [];
    const skillsRemoved: string[] = [];
    const capSets: FakeGaiaClient['capSets'] = [];
    const contextSets: FakeGaiaClient['contextSets'] = [];
    const compactions: FakeGaiaClient['compactions'] = [];
    const thinkingSets: FakeGaiaClient['thinkingSets'] = [];
    const whatsNewMarks = { count: 0 };
    const memoryWipes = { clears: 0, reinitializes: 0 };
    const spendingLimitSets: FakeGaiaClient['spendingLimitSets'] = [];
    const spendingAllows = { count: 0 };
    const usageClears = { count: 0 };
    const uploads: FakeGaiaClient['uploads'] = [];
    const downloads: FakeGaiaClient['downloads'] = [];
    const modelDownloads: FakeGaiaClient['modelDownloads'] = [];
    const dismissedDownloads: string[] = [];
    const modelLoads: FakeGaiaClient['modelLoads'] = [];
    const warmUpRequests: boolean[] = [];
    const removals: FakeGaiaClient['removals'] = [];
    const schedules = [...(data.schedules ?? [])];
    const scheduleActions: FakeGaiaClient['scheduleActions'] = [];
    const automationActions: FakeGaiaClient['automationActions'] = [];
    const documentActions: FakeGaiaClient['documentActions'] = [];
    const library: DocumentListResponse = data.documents ?? { documents: [], total: 0, total_chunks: 0, total_size_bytes: 0 };

    function findDocument(docId: string, action: DocumentAction): DocumentResponse {
        documentActions.push({ action, docId });
        const failure = data.documentFailures?.[action];
        if (failure) throw new GaiaApiError(500, failure);
        const doc = library.documents.find((d) => d.id === docId);
        if (!doc) throw new GaiaApiError(404, 'Document not found');
        return doc;
    }

    function permissionsOf(sessionId: string): SessionPermissions {
        const mode = data.permissions?.[sessionId] ?? 'ask';
        const view: SessionPermissions = { session_id: sessionId, mode, grants: [...(data.permissionGrants?.[sessionId] ?? [])] };
        // As the PC: only a Workspace chat carries its folders and why commands still ask.
        return mode === 'workspace' ? { ...view, workspace_folders: [...(data.workspaceFolders?.[sessionId] ?? [])], commands_ask: data.commandsAsk ?? null } : view;
    }

    function automationList(): AutomationList {
        if (!data.automations) throw new GaiaApiError(503, 'This fake client was given no automations.');
        if (data.automations instanceof Error) throw data.automations;
        return data.automations;
    }

    function findAutomation(ref: string): number {
        const index = automationList().automations.findIndex((a) => a.id === ref);
        if (index < 0) throw new GaiaApiError(404, `No automation matches '${ref}'.`);
        return index;
    }

    function findSchedule(name: string): Schedule {
        const schedule = schedules.find((s) => s.name === name);
        if (!schedule) throw new GaiaApiError(404, `Schedule '${name}' not found`);
        return schedule;
    }
    const followUps: FakeGaiaClient['followUps'] = [];
    const setupStarts: FakeGaiaClient['setupStarts'] = [];
    const backendSets: string[] = [];
    const experimentalSets: boolean[] = [];
    let agentDownloadStarts = 0;
    let agentDownloadAt = 0;
    const flagshipAgentSets: FlagshipAgent[] = [];
    const agentListing = (): AgentPrograms => {
        if (!data.agentPrograms) throw new GaiaApiError(503, 'This fake client was given no agent programs.');
        if (data.agentPrograms instanceof Error) throw data.agentPrograms;
        return data.agentPrograms;
    };
    // A finished download puts gaiacpp on the PC, as the next listing shows.
    const agentDownloadSeen = (job: AgentDownload): AgentDownload => {
        if (job.state === 'done' && data.agentPrograms && !(data.agentPrograms instanceof Error)) {
            const l = data.agentPrograms;
            data.agentPrograms = { ...l, programs: l.programs.map((p) => (p.id === 'gaiacpp' ? { ...p, installed: true, can_download: false } : p)), download: job };
        }
        return job;
    };
    const spoken: string[] = [];
    const targetSets: LemonadeTargetRequest[] = [];
    const setupChoices: FakeGaiaClient['setupChoices'] = [];
    const connects: string[] = [];
    const serverChangesAllowed: string[] = [];
    const usersServerAsk = (provider: string, allowed: boolean) => {
        if (!data.usersServerLacks?.includes(provider)) return;
        if (allowed) {
            serverChangesAllowed.push(provider);
            return;
        }
        const message = `Your Lemonade Server at http://localhost:13305 doesn't have ${provider} yet. Add it there?`;
        throw new GaiaApiError(409, message, undefined, undefined, { status: 'users_server_ask', message });
    };
    const accountCalls: FakeGaiaClient['accountCalls'] = [];
    const deviceSignInTargets: FakeGaiaClient['deviceSignInTargets'] = [];
    const flowCancels: string[] = [];
    const keyedConnects: string[] = [];
    const gatewayConnects: FakeGaiaClient['gatewayConnects'] = [];
    const keyRemovals: string[] = [];
    const providerAdds: FakeGaiaClient['providerAdds'] = [];
    const providerRemovals: string[] = [];
    const modelsFolderChoices: (string | null)[] = [];
    const discordActions: FakeGaiaClient['discordActions'] = [];
    const discordNow = (): DiscordStatus => {
        if (!data.discordStatus) throw new GaiaApiError(503, 'This fake client was given no Discord status.');
        if (data.discordStatus instanceof Error) throw data.discordStatus;
        return data.discordStatus;
    };
    const discordWrite = (action: FakeGaiaClient['discordActions'][number], change: Partial<DiscordStatus>): DiscordStatus => {
        discordActions.push(action);
        data.discordStatus = { ...discordNow(), ...change };
        return data.discordStatus;
    };
    const gpuMemoryChanges: ({ action: 'apply'; settingGb: number } | { action: 'revert' })[] = [];
    let npuMemlockFixes = 0;
    let npuRechecks = 0;
    let keyStoreRetries = 0;
    const gpuChangeAnswer = (): GpuMemoryStatus => {
        const answer = data.gpuMemoryChange ?? data.gpuMemory;
        if (answer instanceof Error) throw answer;
        if (!answer) throw new GaiaApiError(503, 'This fake client was given no GPU memory status.');
        return answer;
    };
    let checkAt = 0;
    let statusAt = 0;
    const nextOf = <T,>(list: (T | Error)[], at: number): T => {
        const item = list[Math.min(at, list.length - 1)]!;
        if (item instanceof Error) throw item;
        return item;
    };
    const detached: FakeGaiaClient['detached'] = [];
    const installs: string[] = [];
    let polls = 0;
    const uploaded: PickedFile[] = [];
    const uploadedPaths: { filepath: string; sessionId: string }[] = [];
    const indexedFolders: FakeGaiaClient['indexedFolders'] = [];
    const attached: FakeGaiaClient['attached'] = [];
    const capabilityReads: string[] = [];
    const artifactSaves: FakeGaiaClient['artifactSaves'] = [];
    const environmentChanges: FakeGaiaClient['environmentChanges'] = [];
    const gitActions: FakeGaiaClient['gitActions'] = [];
    const memoryActions: string[] = [];
    let memoryStatsReads = 0;
    const memoryActivityReads: number[] = [];
    const knowledgeCalls: KnowledgeCall[] = [];
    const knowledgeReads: KnowledgeListParams[] = [];
    const conversationSearches: string[] = [];
    const goalCalls: GoalCall[] = [];
    let storeError = data.goalStoreError ?? null;
    let storeDamaged = data.goalStoreDamaged ?? false;
    let goals = data.goals instanceof Error ? [] : [...(data.goals ?? [])];
    const goalById = (id: string): Goal => {
        const goal = goals.find((g) => g.id === id);
        if (!goal) throw new GaiaApiError(404, 'Goal not found');
        return goal;
    };
    const setGoal = (id: string, status: Goal['status']): Goal => {
        const goal = goalById(id);
        const next = { ...goal, status };
        goals = goals.map((g) => (g.id === id ? next : g));
        return next;
    };
    let knowledge = data.memoryKnowledge instanceof Error ? [] : [...(data.memoryKnowledge ?? [])];
    let knowledgeAdds = 0;
    function memoryAction<T>(name: string, result: T | Error): T {
        memoryActions.push(name);
        if (result instanceof Error) throw result;
        return result;
    }

    function findSession(sessionId: string): Session {
        const session = sessions.find((s) => s.id === sessionId);
        if (!session) throw new GaiaApiError(404, 'Session not found');
        return session;
    }

    // Replaces the object, so a refetch sees a changed row.
    function patch(sessionId: string, changes: Partial<Session>): Session {
        const at = sessions.findIndex((s) => s.id === sessionId);
        if (at < 0) throw new GaiaApiError(404, 'Session not found');
        sessions[at] = { ...sessions[at]!, ...changes };
        return sessions[at]!;
    }

    return {
        sent,
        created,
        cancelled,
        deleted,
        pinned,
        undone,
        deletedSessions,
        read,
        deletedOne,
        confirmations,
        answers,
        scheduleActions,
        automationActions,
        documentActions,
        followUps,
        restarts,
        selected,
        runModeCalls,
        harnessCalls,
        customAdds,
        retries,
        kept,
        customRemoved,
        skillsRemoved,
        capSets,
        contextSets,
        compactions,
        thinkingSets,
        whatsNewMarks,
        memoryWipes,
        spendingLimitSets,
        spendingAllows,
        usageClears,
        uploads,
        downloads,
        modelDownloads,
        dismissedDownloads,
        modelLoads,
        warmUpRequests,
        removals,
        setupStarts,
        backendSets,
        experimentalSets,
        get agentDownloadStarts() {
            return agentDownloadStarts;
        },
        flagshipAgentSets,
        spoken,
        targetSets,
        setupChoices,
        connects,
        serverChangesAllowed,
        accountCalls,
        deviceSignInTargets,
        flowCancels,
        keyedConnects,
        gatewayConnects,
        keyRemovals,
        providerAdds,
        providerRemovals,
        modelsFolderChoices,
        discordActions,
        gpuMemoryChanges,
        get npuMemlockFixes() {
            return npuMemlockFixes;
        },
        get npuRechecks() {
            return npuRechecks;
        },
        get keyStoreRetries() {
            return keyStoreRetries;
        },
        detached,
        installs,
        uploaded,
        uploadedPaths,
        indexedFolders,
        attached,
        capabilityReads,
        artifactSaves,
        environmentChanges,
        gitActions,
        memoryActions,
        memoryActivityReads,
        knowledgeCalls,
        knowledgeReads,
        conversationSearches,
        goalCalls,
        async listGoals() {
            if (data.goals instanceof Error) throw data.goals;
            return { goals, total: goals.length };
        },
        async getGoalStats(): Promise<GoalStats> {
            if (data.goals instanceof Error) throw data.goals;
            const count: GoalStats = { goals: {}, tasks: {} };
            for (const goal of goals) count.goals[goal.status] = (count.goals[goal.status] ?? 0) + 1;
            return count;
        },
        async getGoalStoreHealth() {
            return { error: storeError, damaged: storeDamaged };
        },
        async resetGoalStore() {
            goalCalls.push({ action: 'resetStore' });
            if (data.goalStoreResetError) throw data.goalStoreResetError;
            storeError = null;
            storeDamaged = false;
            return { kept: 'goals.json.damaged' };
        },
        async createGoal(body) {
            goalCalls.push({ action: 'create', ...body });
            const now = new Date().toISOString();
            const goal: Goal = {
                id: `goal-${goals.length + 1}`,
                ...body,
                status: 'queued',
                source: 'user',
                mode_required: 'goal_driven',
                approved_for_auto: true,
                progress_notes: '',
                created_at: now,
                updated_at: now,
                tasks: [],
            };
            goals = [goal, ...goals];
            return goal;
        },
        async approveGoal(id) {
            goalCalls.push({ action: 'approve', id });
            return setGoal(id, 'queued');
        },
        async rejectGoal(id) {
            goalCalls.push({ action: 'reject', id });
            return setGoal(id, 'rejected');
        },
        async cancelGoal(id) {
            goalCalls.push({ action: 'cancel', id });
            return setGoal(id, 'cancelled');
        },
        async retryGoal(id) {
            goalCalls.push({ action: 'retry', id });
            return setGoal(id, 'queued');
        },
        async deleteGoal(id) {
            goalCalls.push({ action: 'delete', id });
            goalById(id);
            goals = goals.filter((g) => g.id !== id);
        },
        get memoryStatsReads() {
            return memoryStatsReads;
        },
        async health(): Promise<HealthResponse> {
            return {
                status: 'ok',
                service: 'gaia-agent-ui',
                stats: { sessions: sessions.length, messages: 0, documents: 0, total_chunks: 0, total_size_bytes: 0 },
            };
        },
        async listSessions(): Promise<SessionList> {
            if (data.sessionsError) throw data.sessionsError;
            return { sessions: [...sessions], total: sessions.length };
        },
        async getSession(sessionId) {
            return findSession(sessionId);
        },
        async createSession(request = {}) {
            created.push(request);
            const now = new Date().toISOString();
            const session: Session = {
                id: `fake-${created.length}`,
                title: request.title ?? '',
                created_at: now,
                updated_at: now,
                model: request.model ?? '',
                system_prompt: request.system_prompt ?? null,
                message_count: 0,
                document_ids: request.document_ids ?? [],
            };
            sessions.unshift(session);
            return session;
        },
        async uploadFile(file, name, options) {
            if (data.uploadError) throw data.uploadError;
            reportProgress(file.size, options?.onUploadProgress);
            uploads.push({ name, size: file.size });
            return { filename: name, original_name: name, url: `/api/files/uploads/${name}`, size: file.size, content_type: file.type, is_image: file.type.startsWith('image/') };
        },
        async getWhatsNew() {
            return data.whatsNew ?? { due: false, version: '', releases: null, earlier: 0, releases_url: '' };
        },
        async markWhatsNewShown() {
            if (data.whatsNewShownError) throw data.whatsNewShownError;
            whatsNewMarks.count += 1;
            data.whatsNew = { due: false, version: data.whatsNew?.version ?? '', releases: null, earlier: 0, releases_url: data.whatsNew?.releases_url ?? '' };
            return { shown: true };
        },
        async getContextCap() {
            if (!data.contextCap) throw new GaiaApiError(503, 'This fake client was given no context cap.');
            return data.contextCap;
        },
        async setContextCap(maxContextTokens, model) {
            if (!data.contextCap) throw new GaiaApiError(503, 'This fake client was given no context cap.');
            capSets.push({ maxContextTokens, model });
            data.contextCap = { ...data.contextCap, max_context_tokens: maxContextTokens };
            return data.contextCap;
        },
        async getContextChoice(model) {
            const choice = data.contexts?.[model];
            if (!choice) throw new GaiaApiError(503, `This fake client was given no context sizes for ${model}.`);
            return choice;
        },
        async setContextChoice(model, ctxSize) {
            const choice = data.contexts?.[model];
            if (!choice) throw new GaiaApiError(503, `This fake client was given no context sizes for ${model}.`);
            contextSets.push({ model, ctxSize });
            const next = { ...choice, chosen: ctxSize, reload: { started: false, reason: 'already_loaded' as const } };
            data.contexts![model] = next;
            return next;
        },
        async getThinkingChoice(model) {
            const choice = data.thinking?.[model];
            if (!choice) throw new GaiaApiError(503, `This fake client was given no thinking levels for ${model}.`);
            return choice;
        },
        async setThinkingChoice(model, level) {
            const choice = data.thinking?.[model];
            if (!choice) throw new GaiaApiError(503, `This fake client was given no thinking levels for ${model}.`);
            thinkingSets.push({ model, level });
            const next = { ...choice, chosen: level, stale: null };
            data.thinking![model] = next;
            return next;
        },
        async getCloudPrices(provider) {
            const list = data.cloudPrices?.[provider];
            if (!list) throw new GaiaApiError(503, `This fake client was given no prices for ${provider}.`);
            return list;
        },
        async getSpending() {
            if (!data.spending) throw new GaiaApiError(503, 'This fake client was given no spending report.');
            return data.spending;
        },
        async getUsage(days) {
            if (!data.usage) throw new GaiaApiError(503, 'This fake client was given no usage report.');
            if (data.usage instanceof Error) throw data.usage;
            return { ...data.usage, days };
        },
        async clearUsage() {
            if (!data.usage || data.usage instanceof Error) throw data.usage ?? new GaiaApiError(503, 'This fake client was given no usage report.');
            usageClears.count += 1;
            data.usage = { ...data.usage, by_day: [], models: [], speed_by_day: [], totals: { local: ZERO_TOKENS, cloud: { ...ZERO_TOKENS, usd: 0, unpriced: 0 } } };
            return { cleared: usageClears.count };
        },
        async getChatSpending() {
            if (!data.chatSpending) throw new GaiaApiError(503, 'This fake client was given no chat spending.');
            return data.chatSpending;
        },
        async setSpendingLimit(limitUsd) {
            if (!data.spending) throw new GaiaApiError(503, 'This fake client was given no spending report.');
            if (limitUsd !== null && !(limitUsd > 0)) throw new GaiaApiError(422, 'The limit must be above zero.');
            spendingLimitSets.push(limitUsd);
            data.spending = { ...data.spending, limit_usd: limitUsd, state: limitUsd === null ? 'no_limit' : 'ok' };
            return data.spending;
        },
        async allowSpendingThisMonth() {
            if (!data.spending) throw new GaiaApiError(503, 'This fake client was given no spending report.');
            spendingAllows.count += 1;
            data.spending = { ...data.spending, state: 'allowed_over' };
            return data.spending;
        },
        async getActiveModel() {
            if (!data.activeModel) throw new GaiaApiError(503, 'This fake client was given no active model.');
            return data.activeModel;
        },
        async listProviderModels(provider) {
            return data.providerModels?.[provider] ?? { provider, models: [] };
        },
        async checkCustomModel(url) {
            const report = data.customReports?.[url];
            if (!report) throw new GaiaApiError(422, 'This fake client was given no report for that link.');
            return report;
        },
        async addCustomModel(url, quant) {
            const report = data.customReports?.[url];
            if (!report) throw new GaiaApiError(422, 'This fake client was given no report for that link.');
            customAdds.push({ url, quant });
            return { report };
        },
        async removeCustomModel(model) {
            customRemoved.push(model);
            return { removed: model, display_name: model, cleared: [] };
        },
        async selectModel(model) {
            if (data.selectError) throw data.selectError;
            selected.push(model);
            if (!data.activeModel) throw new GaiaApiError(503, 'This fake client was given no active model.');
            data.activeModel = { ...data.activeModel, model };
            return data.activeModel;
        },
        async getRunModes() {
            if (!data.runModes) throw new GaiaApiError(503, 'This fake client was given no run modes.');
            return data.runModes;
        },
        async selectRunMode(mode) {
            runModeCalls.push({ call: 'select', mode });
            if (data.runModeError) throw data.runModeError;
            if (!data.runModes) throw new GaiaApiError(503, 'This fake client was given no run modes.');
            data.runModes = { active: mode, modes: data.runModes.modes.map((m) => ({ ...m, active: m.id === mode })) };
            return data.runModes;
        },
        async updateRunMode(mode, chat) {
            runModeCalls.push({ call: 'update', mode, chat });
            if (data.runModeError) throw data.runModeError;
            if (!data.runModes) throw new GaiaApiError(503, 'This fake client was given no run modes.');
            data.runModes = {
                ...data.runModes,
                modes: data.runModes.modes.map((m) => (m.id === mode ? { ...m, chat: { ...m.chat, model: chat, display_name: chat, customized: chat !== m.chat.default_model } } : m)),
            };
            return data.runModes;
        },
        async resetRunMode(mode) {
            runModeCalls.push({ call: 'reset', mode });
            if (data.runModeError) throw data.runModeError;
            if (!data.runModes) throw new GaiaApiError(503, 'This fake client was given no run modes.');
            data.runModes = {
                ...data.runModes,
                modes: data.runModes.modes.map((m) => (m.id === mode ? { ...m, chat: { ...m.chat, model: m.chat.default_model, display_name: m.chat.default_display_name, customized: false } } : m)),
            };
            return data.runModes;
        },
        async getHarness() {
            if (data.harness instanceof Error) throw data.harness;
            return data.harness ?? FULL_HARNESS;
        },
        async updateHarness(body) {
            harnessCalls.push(body);
            if (data.harnessError) throw data.harnessError;
            const view = data.harness instanceof Error || !data.harness ? FULL_HARNESS : data.harness;
            const mode = body.mode === 'auto' ? view.recommended : body.mode;
            const parts = { ...view.modes[mode], ...body.overrides };
            data.harness = { ...view, mode, auto: body.mode === 'auto', overrides: body.overrides, parts, notice: false, saved_mb: view.mode_saved_mb[mode] ?? 0 };
            return data.harness;
        },
        async postHarnessNotice() {
            harnessCalls.push('notice');
            if (data.harnessError) throw data.harnessError;
            const view = data.harness instanceof Error || !data.harness ? FULL_HARNESS : data.harness;
            data.harness = { ...view, notice: false };
            return data.harness;
        },
        async getPermissions(sessionId): Promise<SessionPermissions> {
            return permissionsOf(sessionId);
        },
        async listAllPermissions(): Promise<AllPermissions> {
            const ids = new Set([...Object.keys(data.permissions ?? {}), ...Object.keys(data.permissionGrants ?? {})]);
            const sessions = [...ids].map(permissionsOf).filter((p) => p.mode !== 'ask' || p.grants.length > 0);
            return { default_mode: data.defaultPermissionMode ?? 'ask', sessions, ...(data.savedGrants ? { saved: [...data.savedGrants] } : {}) };
        },
        async setDefaultPermissionMode(mode) {
            if (data.defaultModePcOnly) throw new GaiaApiError(403, 'Change this on the PC running GAIA.');
            if ((mode as string) === 'workspace') throw new GaiaApiError(422, WORKSPACE_NOT_DEFAULT);
            data.defaultPermissionMode = mode;
            return { default_mode: mode };
        },
        async revokeGrants(sessionId, key): Promise<SessionPermissions> {
            const held = data.permissionGrants?.[sessionId] ?? [];
            if (key !== undefined && !held.some((g) => g.key === key)) throw new GaiaApiError(404, `No grant '${key}' in this chat.`);
            data.permissionGrants = { ...data.permissionGrants, [sessionId]: key === undefined ? [] : held.filter((g) => g.key !== key) };
            return permissionsOf(sessionId);
        },
        async removeSavedGrants(key) {
            if (data.savedGrantsPcOnly) throw new GaiaApiError(403, SAVED_PC_ONLY);
            const held = data.savedGrants ?? [];
            if (key !== undefined && !held.some((g) => g.key === key)) throw new GaiaApiError(404, `Nothing saved as '${key}'.`);
            data.savedGrants = key === undefined ? [] : held.filter((g) => g.key !== key);
            return { saved: [...data.savedGrants] };
        },
        async setPermissionMode(sessionId, mode): Promise<SessionPermissions> {
            if (mode === 'workspace' && !data.workspaceFolders?.[sessionId]?.length) throw new GaiaApiError(409, WORKSPACE_NO_FOLDERS);
            data.permissions = { ...data.permissions, [sessionId]: mode };
            return permissionsOf(sessionId);
        },
        async getContextUsage() {
            return data.contextUsage ?? { available: false, reason: 'Measured once GAIA has answered in this chat.' };
        },
        async getContextFit(_sessionId, ctxSize) {
            const fit = data.contextFit;
            if (!fit) throw new GaiaApiError(503, 'This fake client was given no context fit.');
            if (ctxSize == null || !fit.local) return fit;
            const budget = Math.max(0, Math.floor(ctxSize * (fit.history_budget / fit.window)));
            const fits = fit.history_tokens <= budget;
            return { ...fit, fit: { ctx_size: ctxSize, history_budget: budget, fits, turns_hidden: fits ? 0 : Math.max(1, Math.ceil(fit.turns * (1 - budget / fit.history_tokens))) } };
        },
        async compactChat(sessionId, ctxSize) {
            compactions.push({ sessionId, ctxSize });
            if (data.compactError) throw data.compactError;
            if (!data.compacted) throw new GaiaApiError(503, 'This fake client was given no compaction result.');
            return data.compacted;
        },
        async retryWith(sessionId, messageId, model) {
            retries.push({ sessionId, messageId, model });
            if (!data.retryResult) throw new GaiaApiError(503, 'This fake client was given no retry result.');
            if (data.retryResult instanceof Error) throw data.retryResult;
            return data.retryResult;
        },
        async chooseRetry(sessionId, messageId, keep) {
            kept.push({ sessionId, messageId, keep });
            return keep === 'original' || !data.retryChoice ? { kept: 'original' } : data.retryChoice;
        },
        async getChatPerformance() {
            return data.chatPerformance ?? EMPTY_PERFORMANCE;
        },
        async getFollowUpOutcome() {
            const outcome = data.followUpOutcome ?? { taken: [], returned: [] };
            return typeof outcome === 'function' ? outcome() : outcome;
        },
        async searchSessions(query): Promise<SessionSearchResponse> {
            if (data.searchError) throw new GaiaApiError(500, data.searchError);
            const needle = foldText(query);
            const results: SessionSearchResult[] = [];
            for (const s of sessions) {
                if (foldText(s.title).includes(needle)) {
                    results.push({ session_id: s.id, title: s.title, field: 'title', snippet: splitMatch(s.title, query)! });
                    continue;
                }
                for (const m of messages[s.id] ?? []) {
                    const snippet = splitMatch(m.content, query);
                    if (snippet) {
                        results.push({ session_id: s.id, title: s.title, field: 'message', snippet });
                        break;
                    }
                }
            }
            const limit = data.searchLimit ?? Infinity;
            return { query, results: results.slice(0, limit), truncated: results.length > limit };
        },
        async exportSessionMarkdown(sessionId) {
            const session = findSession(sessionId);
            return { content: `# ${session.title}\n` };
        },
        async setSessionPinned(sessionId, value) {
            findSession(sessionId);
            pinned.push({ sessionId, pinned: value });
            return patch(sessionId, { pinned: value });
        },
        async listTurnChanges(sessionId) {
            return { turns: data.turnChanges?.[sessionId] ?? [] };
        },
        async getSessionChanges(sessionId) {
            return data.sessionChanges?.[sessionId] ?? { files: [], totals: { files: 0, additions: 0, deletions: 0, uncounted: 0 }, turns: 0, pending: false, untracked: [], incomplete: false };
        },
        async undoAllChanges(sessionId, force = false) {
            undone.push({ sessionId, turnId: '*', force });
            if (data.undoConflict && !force) throw data.undoConflict;
            const found = data.sessionChanges?.[sessionId];
            if (!found) throw new GaiaApiError(404, 'Nothing to undo in this chat.');
            data.sessionChanges = { ...data.sessionChanges, [sessionId]: { ...found, files: [], totals: { files: 0, additions: 0, deletions: 0, uncounted: 0 } } };
            return {
                turn_ids: [],
                restored: found.files.filter((f) => f.change !== 'created').map((f) => f.path),
                removed: found.files.filter((f) => f.change === 'created').map((f) => f.path),
                kept_folders: [],
                untracked: [],
                incomplete: false,
            };
        },
        async getSessionGit(sessionId) {
            return data.sessionGit?.[sessionId] ?? { available: false, repos: [] };
        },
        async commitChanges(sessionId, root, message) {
            gitActions.push({ sessionId, kind: 'commit', root, text: message });
            const repo = data.sessionGit?.[sessionId]?.repos.find((r) => r.root === root);
            if (!repo) throw new GaiaApiError(404, 'No such repository.');
            return { root, commit: 'a1b2c3d', files: repo.uncommitted, ignored: repo.ignored };
        },
        async createPullRequest(sessionId, root, title) {
            gitActions.push({ sessionId, kind: 'pr', root, text: title });
            return { root, url: 'https://github.com/example/repo/pull/7' };
        },
        async getTurnDiff(_sessionId, turnId) {
            return { turn_id: turnId, files: data.turnDiffs?.[turnId] ?? [] };
        },
        async undoTurn(sessionId, turnId, force = false): Promise<UndoResult> {
            undone.push({ sessionId, turnId, force });
            if (data.undoConflict && !force) throw data.undoConflict;
            const turn = data.turnChanges?.[sessionId]?.find((t) => t.turn_id === turnId);
            if (!turn) throw new GaiaApiError(404, `No turn '${turnId}' in this chat.`);
            data.turnChanges = {
                ...data.turnChanges,
                [sessionId]: data.turnChanges![sessionId]!.map((t) => (t === turn ? { ...t, restored_at: new Date().toISOString() } : t)),
            };
            const restored = turn.files.filter((f) => f.change !== 'created').map((f) => f.path);
            const removed = turn.files.filter((f) => f.change === 'created').map((f) => f.path);
            return { turn_id: turnId, restored, removed, kept_folders: [], untracked: [], incomplete: false };
        },
        async deleteSession(sessionId) {
            findSession(sessionId);
            if (data.deleteSessionErrors?.[sessionId]) throw data.deleteSessionErrors[sessionId];
            deletedSessions.push(sessionId);
            sessions.splice(sessions.findIndex((s) => s.id === sessionId), 1);
            return { deleted: true };
        },
        async markSessionRead(sessionId) {
            findSession(sessionId);
            read.push(sessionId);
            return patch(sessionId, { unread: false });
        },
        async getMessages(sessionId): Promise<MessageList> {
            const list = messages[sessionId] ?? [];
            return { messages: list, total: list.length };
        },
        async deleteMessage(sessionId, messageId) {
            deletedOne.push({ sessionId, messageId });
            const list = messages[sessionId] ?? [];
            if (!list.some((m) => m.id === messageId)) throw new GaiaApiError(404, 'Message not found');
            messages[sessionId] = list.filter((m) => m.id !== messageId);
            return { deleted: true };
        },
        async deleteMessagesFrom(sessionId, messageId) {
            deleted.push({ sessionId, messageId });
            const list = messages[sessionId] ?? [];
            const at = list.findIndex((m) => m.id === messageId);
            if (at < 0) throw new GaiaApiError(404, 'Message not found');
            messages[sessionId] = list.slice(0, at);
            return { deleted: true, count: list.length - at };
        },
        async sendFollowUp(sessionId, text) {
            if (data.followUpRefusal) throw data.followUpRefusal;
            followUps.push({ sessionId, text });
            return { delivered: true };
        },
        async updateSession(sessionId, update) {
            const session = findSession(sessionId);
            if (update.title !== undefined) session.title = update.title;
            if (update.title_is_custom !== undefined) session.title_is_custom = update.title_is_custom;
            return { ...session };
        },
        async toggleSessionPrivate(sessionId) {
            const session = findSession(sessionId);
            session.private = !session.private;
            return { ...session };
        },
        async detachDocument(sessionId, docId) {
            const session = findSession(sessionId);
            detached.push({ sessionId, docId });
            session.document_ids = session.document_ids.filter((id) => id !== docId);
        },
        async getResourceUsage() {
            if (!data.resources) throw new GaiaApiError(503, 'This fake client was given no resource usage.');
            return data.resources;
        },
        async *sendMessage(sessionId, message, options) {
            sent.push({ sessionId, message });
            yield* typeof replies === 'function' ? replies(message) : replies;
        },
        async *attachToRun(sessionId) {
            yield* running[sessionId] ?? [];
        },
        async cancelChat(sessionId) {
            cancelled.push(sessionId);
            return { status: 'ok', cancelled: true };
        },
        async confirmTool(request) {
            if (request.everywhere && request.always && request.approved && data.savedGrantsPcOnly) throw new GaiaApiError(403, SAVED_PC_ONLY);
            confirmations.push(request);
            return { status: 'ok', approved: request.approved, granted: null };
        },
        async sendUserInput(request) {
            answers.push(request);
            return { status: 'ok', request_id: request.request_id };
        },
        async *watchSessionEvents() {
            yield* (data.sessionEvents ?? []) as StreamEvent[];
        },
        async listConnectors() {
            const connectors = [...(data.connectors ?? [])];
            return { connectors };
        },
        async startConnectorDeviceSignIn(connectorId, _scopes, options) {
            if (options?.target) deviceSignInTargets.push({ connectorId, target: options.target });
            const row = (data.connectors ?? []).find((c) => c.id === connectorId);
            if (!row || 'error' in row || !row.supports_device_code || !data.deviceSignIn) {
                throw new GaiaApiError(403, 'Connect this account on the PC running GAIA.');
            }
            return { ...data.deviceSignIn };
        },
        async watchConnectorSignIn(_connectorId, options) {
            if (data.signInEnd) return { ...data.signInEnd };
            await new Promise<void>((resolve) => {
                if (options?.signal?.aborted) resolve();
                else options?.signal?.addEventListener('abort', () => resolve());
            });
            return null;
        },
        async cancelConnectorFlow(flowId) {
            flowCancels.push(flowId);
        },
        // As the PC: an OAuth client keeps only its id and whether a secret was given; a server just turns configured.
        async configureConnector(connectorId, config) {
            const row = (data.connectors ?? []).find((c) => c.id === connectorId);
            if (!row || 'error' in row) throw new GaiaApiError(404, `Unknown connector: '${connectorId}'`);
            const clientId = typeof config.client_id === 'string' ? config.client_id : '';
            const next: ConnectorRow =
                row.type === 'mcp_server'
                    ? { ...row, configured: true }
                    : clientId
                      ? { ...row, configurable: true, config_error: null, oauth_client: { source: 'keyring', client_id: clientId, has_secret: !!config.client_secret } }
                      : row;
            data.connectors = (data.connectors ?? []).map((c) => (c.id === connectorId ? next : c));
            return row.type === 'mcp_server' ? { configured: true, connector_id: connectorId } : { status: 'saved', connector_id: connectorId };
        },
        async testConnector() {
            const answer = data.connectorTest ?? { ok: true, detail: '' };
            if (answer instanceof Error) throw answer;
            return { ...answer };
        },
        async disableConnector(connectorId) {
            data.connectors = (data.connectors ?? []).map((c) => (c.id === connectorId && !('error' in c) ? { ...c, enabled: false } : c));
        },
        async enableConnector(connectorId) {
            data.connectors = (data.connectors ?? []).map((c) => (c.id === connectorId && !('error' in c) ? { ...c, enabled: true } : c));
        },
        async disconnectConnector(connectorId, options) {
            const row = (data.connectors ?? []).find((c) => c.id === connectorId);
            const held = row && !('error' in row) ? (row.accounts ?? []) : [];
            if (held.length > 1 && !options?.all) {
                throw new GaiaApiError(409, 'This connector has several accounts.', undefined, undefined, { error: 'account_choice_required', choices: held.map((a) => a.email) });
            }
            if (held.length > 1) accountCalls.push({ kind: 'disconnectAll', connectorId });
            data.connectors = (data.connectors ?? []).map((c) =>
                c.id === connectorId && !('error' in c)
                    ? { ...c, configured: false, enabled: true, account_id: null, ...(c.accounts ? { accounts: [] } : {}) }
                    : c,
            );
            return data.disconnectOutcome ?? {};
        },
        // As the PC: the next account takes over as default, and the connector is disconnected with its last account.
        async disconnectConnectorAccount(connectorId, accountId) {
            accountCalls.push({ kind: 'disconnect', connectorId, accountId });
            data.connectors = (data.connectors ?? []).map((c) => {
                if (c.id !== connectorId || 'error' in c) return c;
                const left = (c.accounts ?? []).filter((a) => a.account_id !== accountId && a.email !== accountId);
                const accounts = left.length > 0 && !left.some((a) => a.is_default) ? left.map((a, i) => (i === 0 ? { ...a, is_default: true } : a)) : left;
                const first = accounts.find((a) => a.is_default);
                return { ...c, accounts, configured: accounts.length > 0, account_id: first ? first.email : null };
            });
        },
        async setDefaultConnectorAccount(connectorId, accountId) {
            accountCalls.push({ kind: 'default', connectorId, accountId });
            let accounts: ConnectorAccount[] = [];
            data.connectors = (data.connectors ?? []).map((c) => {
                if (c.id !== connectorId || 'error' in c) return c;
                accounts = (c.accounts ?? []).map((a) => ({ ...a, is_default: a.account_id === accountId || a.email === accountId }));
                return { ...c, accounts, account_id: accounts.find((a) => a.is_default)?.email ?? c.account_id };
            });
            return { accounts };
        },
        async listDeviceChanges(_deviceId, limit, options) {
            const rows = data.deviceChanges ?? [];
            if (rows === 'loading') {
                await new Promise<void>((resolve) => {
                    if (options?.signal?.aborted) resolve();
                    else options?.signal?.addEventListener('abort', () => resolve());
                });
                return { changes: [], total: 0 };
            }
            if (rows instanceof Error) throw rows;
            return { changes: rows.slice(0, limit), total: rows.length };
        },
        async listConnectorGrants(connectorId) {
            return { grants: { ...grants[connectorId] } };
        },
        async listConnectorActivations(connectorId) {
            return { activations: { ...activations[connectorId] } };
        },
        async grantConnectorAgent(connectorId, agentId, scopes) {
            grants[connectorId] = { ...grants[connectorId], [agentId]: [...scopes] };
        },
        async revokeConnectorAgentGrant(connectorId, agentId) {
            const { [agentId]: _gone, ...rest } = grants[connectorId] ?? {};
            grants[connectorId] = rest;
        },
        async activateConnectorAgent(connectorId, agentId, scopes) {
            if (scopes && !grants[connectorId]?.[agentId]) {
                grants[connectorId] = { ...grants[connectorId], [agentId]: [...scopes] };
            }
            activations[connectorId] = { ...activations[connectorId], [agentId]: true };
        },
        async deactivateConnectorAgent(connectorId, agentId) {
            const { [agentId]: _gone, ...rest } = activations[connectorId] ?? {};
            activations[connectorId] = rest;
        },
        async listAgentMcps() {
            return { agent_mcps: [...(data.agentMcps ?? [])] };
        },
        async listAgents() {
            const agents = data.agents ?? [
                { id: FLAGSHIP_AGENT_ID, name: 'GAIA', description: '', source: 'builtin', conversation_starters: [], models: [] },
            ];
            return { agents: [...agents] };
        },
        async installAgent(id) {
            installs.push(id);
            return { id, status: 'queued' };
        },
        async getAgentInstallStatus(id) {
            const statuses = data.installStatuses;
            if (!statuses?.length) throw new GaiaApiError(404, `No install status for '${id}'.`);
            return statuses[Math.min(polls++, statuses.length - 1)]!;
        },
        async removeSkill(name) {
            if (data.skillRemoveError) throw data.skillRemoveError;
            skillsRemoved.push(name);
            if (data.skills) data.skills = { ...data.skills, skills: data.skills.skills.filter((s) => s.name !== name) };
            return { removed: name };
        },
        async listSkills() {
            return { skills: [...(data.skills?.skills ?? [])], invalid: { ...(data.skills?.invalid ?? {}) } };
        },
        async listFeaturedSkillLibraries() {
            return { libraries: [...(data.featuredLibraries?.libraries ?? [])] };
        },
        async previewSkillLink(url) {
            if (!data.linkPreview) throw new GaiaApiError(400, 'This fake client was given no link preview.');
            return data.linkPreview(url);
        },
        async addSkillsFromLink(request) {
            if (!data.linkAdd) throw new GaiaApiError(400, 'This fake client was given no link add.');
            return data.linkAdd(request);
        },
        async getMemoryActivity(days) {
            memoryActivityReads.push(days);
            if (!data.memoryActivity) throw new GaiaApiError(503, 'This fake client was given no memory activity.');
            const rows = data.memoryActivity(days);
            if (rows instanceof Error) throw rows;
            return rows;
        },
        async getMemoryTools() {
            if (!data.memoryTools) throw new GaiaApiError(503, 'This fake client was given no memory tool stats.');
            if (data.memoryTools instanceof Error) throw data.memoryTools;
            return data.memoryTools;
        },
        async getMemoryUpcoming() {
            if (!data.memoryUpcoming) throw new GaiaApiError(503, 'This fake client was given no upcoming items.');
            if (data.memoryUpcoming instanceof Error) throw data.memoryUpcoming;
            return data.memoryUpcoming;
        },
        async listMemoryKnowledge(params) {
            if (data.memoryKnowledge instanceof Error) throw data.memoryKnowledge;
            knowledgeReads.push(params);
            const categories = ([] as string[]).concat(params.category ?? []);
            const needle = params.search?.toLowerCase();
            const rows = knowledge
                .filter((item) => params.include_sensitive || !item.sensitive)
                .filter((item) => params.include_superseded || !item.superseded_by)
                .filter((item) => categories.length === 0 || categories.includes(item.category))
                .filter((item) => !params.context || item.context === params.context)
                .filter((item) => !params.entity || item.entity === params.entity)
                .filter((item) => !needle || item.content.toLowerCase().includes(needle))
                .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
            const offset = params.offset ?? 0;
            const items = rows.slice(offset, offset + (params.limit ?? rows.length)).map(
                (item): MemoryKnowledgeEntry => ({
                    confidence: 0.8, metadata: null, use_count: 0, last_used: null, reminded_at: null, superseded_by: null, has_embedding: true, ...item,
                }),
            );
            return { items, total: data.memoryKnowledgeTotal ?? rows.length };
        },
        async listMemoryEntities() {
            if (data.memoryKnowledge instanceof Error) throw data.memoryKnowledge;
            const counts = new Map<string, { count: number; last: string }>();
            for (const item of knowledge) {
                if (!item.entity) continue;
                const seen = counts.get(item.entity);
                counts.set(item.entity, { count: (seen?.count ?? 0) + 1, last: seen && seen.last > item.updated_at ? seen.last : item.updated_at });
            }
            return [...counts].map(([entity, { count, last }]) => ({ entity, count, last_updated: last }));
        },
        async listMemoryConversations(limit) {
            const conversations = data.memoryConversations;
            if (conversations instanceof Error) throw conversations;
            return (conversations?.sessions ?? []).slice(0, limit);
        },
        async searchMemoryConversations(query, limit) {
            conversationSearches.push(query);
            const conversations = data.memoryConversations;
            if (conversations instanceof Error) throw conversations;
            const needle = query.toLowerCase();
            return Object.values(conversations?.turns ?? {})
                .flat()
                .filter((turn) => turn.content.toLowerCase().includes(needle))
                .slice(0, limit);
        },
        async getMemoryConversation(sessionId) {
            const conversations = data.memoryConversations;
            if (conversations instanceof Error) throw conversations;
            return conversations?.turns[sessionId] ?? [];
        },
        async addMemoryKnowledge(body) {
            knowledgeCalls.push({ action: 'add', body });
            const now = new Date().toISOString();
            const knowledgeId = `fake-knowledge-${++knowledgeAdds}`;
            knowledge.push({
                id: knowledgeId,
                category: body.category ?? 'fact',
                content: body.content,
                domain: body.domain ?? null,
                source: 'user',
                context: body.context ?? 'global',
                entity: body.entity ?? null,
                sensitive: body.sensitive ?? false,
                created_at: now,
                updated_at: now,
                due_at: body.due_at ?? null,
            });
            return { status: 'stored', knowledge_id: knowledgeId };
        },
        async updateMemoryKnowledge(id, body) {
            knowledgeCalls.push({ action: 'update', id, body });
            const at = knowledge.findIndex((item) => item.id === id);
            if (at < 0) throw new GaiaApiError(404, `Knowledge entry ${id} not found`);
            knowledge[at] = { ...knowledge[at]!, ...body, updated_at: new Date().toISOString() } as (typeof knowledge)[number];
            return { status: 'updated', knowledge_id: id };
        },
        async deleteMemoryKnowledge(id) {
            knowledgeCalls.push({ action: 'delete', id });
            if (!knowledge.some((item) => item.id === id)) throw new GaiaApiError(404, `Knowledge entry ${id} not found`);
            knowledge = knowledge.filter((item) => item.id !== id);
            return { status: 'deleted' };
        },
        async getMemoryStats() {
            if (!data.memoryStats?.length) throw new GaiaApiError(503, 'This fake client was given no memory stats.');
            return nextOf(data.memoryStats, memoryStatsReads++);
        },
        async getSettings() {
            if (!data.settings) throw new GaiaApiError(503, 'This fake client was given no settings.');
            return data.settings;
        },
        async updateSettings(patch) {
            if (patch.flagship_agent !== undefined) {
                flagshipAgentSets.push(patch.flagship_agent);
                if (data.flagshipAgentError) throw data.flagshipAgentError;
                const id = patch.flagship_agent;
                if (data.agentPrograms && !(data.agentPrograms instanceof Error)) data.agentPrograms = { ...data.agentPrograms, current: id };
                data.settings = { ...(data.settings as Settings), flagship_agent: id };
                return data.settings;
            }
            if (!data.settings) throw new GaiaApiError(503, 'This fake client was given no settings.');
            data.settings = {
                ...data.settings,
                ...(patch.custom_model !== undefined ? { custom_model: patch.custom_model || null } : {}),
                ...(patch.dynamic_tools !== undefined ? { dynamic_tools: patch.dynamic_tools } : {}),
                ...(patch.history_compaction !== undefined ? { history_compaction: patch.history_compaction } : {}),
            };
            return data.settings;
        },
        async setNetworkPolicy(policy) {
            if (!data.settings) throw new GaiaApiError(503, 'This fake client was given no settings.');
            if (data.networkPolicyError) throw data.networkPolicyError;
            data.settings = { ...data.settings, network_policy: policy };
            return data.settings;
        },
        async listAutomations() {
            const list = automationList();
            return { ...list, automations: list.automations.map((a) => ({ ...a })) };
        },
        async automationAction(ref, action) {
            const list = automationList();
            const index = findAutomation(ref);
            automationActions.push({ action, ref });
            const changed = { ...list.automations[index]!, paused: action === 'pause' };
            data.automations = { ...list, automations: list.automations.map((a, i) => (i === index ? changed : a)) };
            return { ...changed };
        },
        async deleteAutomation(ref) {
            const list = automationList();
            const index = findAutomation(ref);
            automationActions.push({ action: 'delete', ref });
            const gone = list.automations[index]!;
            data.automations = { ...list, automations: list.automations.filter((_, i) => i !== index) };
            return { ...gone };
        },
        async getDiscordStatus() {
            return discordNow();
        },
        async connectDiscord() {
            const status = discordWrite('connect', { connected: true, paired: false, running: true, state: 'pairing', owner_name: '', pairing_code: data.discordPairingCode ?? '' });
            const { bot_name, invite_url, bot_page_url } = status;
            return { connect: { connected: true, bot_name, application_id: '1', invite_url, bot_page_url, bot_public: !!data.discordBotPublic }, status };
        },
        async startDiscord(takeOver) {
            return discordWrite(takeOver ? 'takeOver' : 'start', { running: true, state: 'connected', autostart: true });
        },
        async stopDiscord() {
            return discordWrite('stop', { running: false, state: 'stopped', autostart: false });
        },
        async restartDiscord() {
            return discordWrite('restart', { running: true, state: 'connected' });
        },
        async forgetDiscordAlways() {
            return discordWrite('forgetAlways', { always_allowed: [] });
        },
        async pairDiscord() {
            return discordWrite('pair', { paired: false, owner_name: '', running: true, state: 'pairing', pairing_code: data.discordPairingCode ?? '' });
        },
        async disconnectDiscord() {
            return discordWrite('disconnect', { connected: false, paired: false, running: false, state: 'stopped', bot_name: '', owner_name: '', autostart: false, always_allowed: [], pairing_code: '' });
        },
        async getChatRetention() {
            if (!data.chatRetention) throw new GaiaApiError(503, 'This fake client was given no chat retention.');
            return data.chatRetention;
        },
        async getUndoSettings() {
            if (!data.undoSettings) throw new GaiaApiError(503, 'This fake client was given no undo settings.');
            return data.undoSettings;
        },
        async setChatRetention(days) {
            if (!data.chatRetention) throw new GaiaApiError(503, 'This fake client was given no chat retention.');
            data.chatRetention = { days };
            return { days, deleted: 0 };
        },
        async updateUndoSettings(retentionDays, maxMb) {
            if (!data.undoSettings) throw new GaiaApiError(503, 'This fake client was given no undo settings.');
            data.undoSettings = { ...data.undoSettings, retention_days: retentionDays, max_mb: maxMb };
            return data.undoSettings;
        },
        async getImageSettings() {
            if (!data.imageSettings) throw new GaiaApiError(503, 'This fake client was given no image settings.');
            return data.imageSettings;
        },
        async updateImageSettings(change) {
            if (!data.imageSettings) throw new GaiaApiError(503, 'This fake client was given no image settings.');
            data.imageSettings = { ...data.imageSettings, ...change };
            return data.imageSettings;
        },
        async getSpeechSettings() {
            if (!data.speechSettings) throw new GaiaApiError(503, 'This fake client was given no speech settings.');
            return data.speechSettings;
        },
        async updateSpeechSettings(change) {
            if (!data.speechSettings) throw new GaiaApiError(503, 'This fake client was given no speech settings.');
            data.speechSettings = { ...data.speechSettings, ...change };
            return data.speechSettings;
        },
        async getSpeechModel() {
            return data.speechModel ?? { downloaded: true, size_gb: null };
        },
        async getGeneratedAudio(src) {
            if (generatedAudioPath(src) === null) throw new GaiaConfigError('render.invalidPayload', { render: 'audio' });
            return { bytes: new TextEncoder().encode(src), contentType: 'audio/wav' };
        },
        async speak(text) {
            spoken.push(text);
            if (data.speechError) throw data.speechError;
            return { bytes: new TextEncoder().encode(text), contentType: 'audio/wav' };
        },
        async getMemorySettings() {
            if (!data.memorySettings) throw new GaiaApiError(503, 'This fake client was given no memory settings.');
            return data.memorySettings;
        },
        async getMemoryStore() {
            if (data.memoryStoreError) throw data.memoryStoreError;
            return data.memoryStore ?? FULL_FEATURED_STORE;
        },
        async updateMemorySettings(settings) {
            if (!data.memorySettings) throw new GaiaApiError(503, 'This fake client was given no memory settings.');
            if (data.memorySettingsError) throw data.memorySettingsError;
            data.memorySettings = { ...data.memorySettings, ...settings };
            return data.memorySettings;
        },
        async getMemoryEmbedder() {
            if (!data.memoryEmbedder) throw new GaiaApiError(503, 'This fake client was given no embedder.');
            return data.memoryEmbedder;
        },
        async setMemoryEmbedder(device) {
            if (!data.memoryEmbedder) throw new GaiaApiError(503, 'This fake client was given no embedder.');
            if (data.memoryEmbedderError) throw data.memoryEmbedderError;
            const next = device ?? data.memoryEmbedder.default_device;
            const changed = next !== data.memoryEmbedder.device;
            data.memoryEmbedder = { ...data.memoryEmbedder, device: next, chosen: device !== null };
            return { ...data.memoryEmbedder, changed };
        },
        async clearAllMemory(): Promise<MemoryCleared> {
            memoryWipes.clears += 1;
            const cleared = { knowledge: knowledge.length, tool_history: 0, conversations: 0 };
            knowledge = [];
            return cleared;
        },
        async reinitializeMemory(): Promise<MemoryReinitializeResult> {
            memoryWipes.reinitializes += 1;
            const cleared = { knowledge: knowledge.length, tool_history: 0, conversations: 0 };
            knowledge = [];
            return { cleared, system_context: { stored: 0 } };
        },
        async getEmbeddingCoverage() {
            if (!data.embeddingCoverage) throw new GaiaApiError(503, 'This fake client was given no embedding coverage.');
            return data.embeddingCoverage;
        },
        async consolidateMemory() {
            return memoryAction('consolidate', data.memoryActionResults?.consolidate ?? { status: 'ok', consolidated: 0, extracted_items: 0 });
        },
        async rebuildEmbeddings() {
            return memoryAction('rebuildEmbeddings', data.memoryActionResults?.rebuildEmbeddings ?? { backfilled: 0, total_without: 0 });
        },
        async reconcileMemory() {
            return memoryAction(
                'reconcile',
                data.memoryActionResults?.reconcile ?? { pairs_checked: 0, reinforced: 0, contradicted: 0, weakened: 0, neutral: 0 },
            );
        },
        async rebuildMemoryFts() {
            return memoryAction('rebuildFts', data.memoryActionResults?.rebuildFts ?? { status: 'ok' });
        },
        async refreshSystemContext() {
            return memoryAction('refreshSystemContext', data.memoryActionResults?.refreshSystemContext ?? { stored: 0, skipped: false });
        },
        async getActiveRuns() {
            return { session_ids: [], queued: [], awaiting_user: {} };
        },
        async listSchedules() {
            return { schedules: [...schedules], total: schedules.length };
        },
        async createSchedule(request) {
            if (schedules.some((s) => s.name === request.name)) throw new GaiaApiError(409, `Schedule '${request.name}' already exists`);
            const schedule: Schedule = {
                id: `schedule-${schedules.length + 1}`,
                name: request.name,
                interval_seconds: 3600,
                prompt: request.prompt,
                status: 'active',
                created_at: new Date().toISOString(),
                last_run_at: null,
                next_run_at: new Date(Date.now() + 3_600_000).toISOString(),
                last_result: null,
                run_count: 0,
                error_count: 0,
                session_id: null,
                schedule_config: null,
                description: request.interval,
                description_parts: { kind: 'every', count: 1, unit: 'hour', days: null, time: null, start_hour: null, end_hour: null },
                last_error: null,
            };
            schedules.push(schedule);
            return { ...schedule };
        },
        async parseSchedule(input): Promise<ParsedSchedule> {
            const valid = /every|daily|\d/i.test(input);
            return {
                interval_seconds: valid ? 3600 : 0,
                time_of_day: null,
                start_hour: null,
                end_hour: null,
                days_of_week: null,
                description: valid ? input : "Couldn't read that schedule",
                description_parts: valid ? { kind: 'every', count: 1, unit: 'hour', days: null, time: null, start_hour: null, end_hour: null } : null,
                next_run_at: valid ? new Date(Date.now() + 3_600_000).toISOString() : null,
                valid,
            };
        },
        async editSchedule(name, request) {
            const schedule = findSchedule(name);
            scheduleActions.push({ action: 'edit', name });
            if (data.editScheduleError === 'saving') return new Promise<never>(() => {});
            if (data.editScheduleError) throw data.editScheduleError;
            if (schedule.running) throw new GaiaApiError(409, `Schedule '${name}' is running`);
            Object.assign(schedule, { prompt: request.prompt, description: request.interval, schedule_config: JSON.stringify({ raw_input: request.interval }) });
            return { ...schedule };
        },
        async updateScheduleStatus(name, status) {
            const schedule = findSchedule(name);
            scheduleActions.push({ action: status === 'paused' ? 'pause' : 'resume', name });
            Object.assign(schedule, { status });
            return { ...schedule };
        },
        async runSchedule(name) {
            const schedule = findSchedule(name);
            scheduleActions.push({ action: 'run', name });
            if (schedule.running) throw new GaiaApiError(409, `Schedule '${name}' is already running`);
            Object.assign(schedule, { running: true, run_count: schedule.run_count + 1 });
            return { ...schedule };
        },
        async listScheduleResults(name, limit) {
            findSchedule(name);
            const all = data.scheduleResults?.[name] ?? [];
            return { results: all.slice(0, limit), total: all.length };
        },
        async deleteSchedule(name) {
            const schedule = findSchedule(name);
            scheduleActions.push({ action: 'delete', name });
            schedules.splice(schedules.indexOf(schedule), 1);
            return { deleted: true };
        },
        async uploadDocument(file, options) {
            if (data.documentUploadError) throw data.documentUploadError;
            reportProgress(file.size ?? 0, options?.onUploadProgress);
            uploaded.push(file);
            const doc = {
                id: `doc-${uploaded.length}`,
                filename: file.name,
                filepath: `/managed/${file.name}`,
                file_size: file.size ?? 0,
                chunk_count: 1,
                indexed_at: new Date().toISOString(),
                indexing_status: data.uploadStatus ?? 'complete',
            } as DocumentResponse;
            library.documents.push(doc);
            library.total += 1;
            return doc;
        },
        async uploadDocumentByPath(filepath, sessionId) {
            if (data.documentUploadError) throw data.documentUploadError;
            if (data.pcFolders?.[filepath]) {
                const message = `${filepath} is a folder, not a file. Index it as a folder to add the documents inside it.`;
                throw new GaiaApiError(400, message, undefined, undefined, { status: 'is_folder', message });
            }
            uploadedPaths.push({ filepath, sessionId });
            const name = filepath.split(/[\\/]/).pop() ?? filepath;
            const doc = {
                id: `doc-${uploadedPaths.length}`,
                filename: name,
                filepath,
                file_size: 0,
                chunk_count: 1,
                indexed_at: new Date().toISOString(),
                indexing_status: data.uploadStatus ?? 'complete',
            } as DocumentResponse;
            library.documents.push(doc);
            library.total += 1;
            return doc;
        },
        async indexFolder(folderPath, recursive, sessionId) {
            indexedFolders.push({ folderPath, recursive, sessionId });
            const result = data.pcFolders?.[folderPath];
            if (result === undefined) throw new GaiaApiError(404, 'Folder not found');
            if (result instanceof Error) throw result;
            for (const doc of result.documents) {
                library.documents.push(doc as DocumentResponse);
                library.total += 1;
            }
            return result;
        },
        async browseFiles(_sessionId, path) {
            const folder = data.fileFolders?.[path ?? ''];
            if (folder === 'denied') throw new GaiaApiError(403, 'Access denied', undefined, undefined, { status: 'os_denied', message: 'Access denied' });
            if (!folder) throw new GaiaApiError(404, 'Directory not found');
            return folder;
        },
        async searchFiles() {
            if (!data.fileSearch) throw new GaiaApiError(404, 'Search is not set up');
            return data.fileSearch;
        },
        async attachDocument(sessionId, docId) {
            findSession(sessionId);
            attached.push({ sessionId, docId });
        },
        async listDocuments() {
            return { ...library, documents: [...library.documents] };
        },
        async cancelDocumentIndexing(docId) {
            const doc = findDocument(docId, 'cancel');
            doc.indexing_status = 'cancelled';
            return { cancelled: true, id: docId };
        },
        async deleteDocument(docId) {
            const doc = findDocument(docId, 'delete');
            library.documents.splice(library.documents.indexOf(doc), 1);
            return { deleted: true };
        },
        async getFilePreview(path) {
            const preview = data.filePreviews?.[path];
            if (!preview) throw new GaiaApiError(404, 'File not found');
            return preview;
        },
        async getDocumentBytes(docId) {
            const bytes = data.fileBytes?.[docId];
            if (!bytes) throw new GaiaApiError(404, 'Document not found');
            return bytes;
        },
        async getDocumentStatus(docId) {
            const doc = library.documents.find((d) => d.id === docId);
            if (!doc) throw new GaiaApiError(404, 'Document not found');
            return {
                id: docId,
                indexing_status: doc.indexing_status ?? 'complete',
                chunk_count: doc.chunk_count,
                is_active: false,
                progress: null,
                ...data.documentStatuses?.[docId],
            };
        },
        async reindexDocument(docId) {
            const doc = findDocument(docId, 'reindex');
            doc.indexing_status = 'indexing';
            doc.last_error = null;
            doc.error_kind = null;
            return doc;
        },
        async getCapabilities(sessionId) {
            capabilityReads.push(sessionId);
            const found = data.capabilities?.[sessionId];
            if (!found) throw new GaiaApiError(409, "This chat's agent isn't running yet.");
            return found;
        },
        async listArtifacts(sessionId) {
            return { session_id: sessionId, items: data.artifacts?.[sessionId] ?? [] };
        },
        async readArtifact(sessionId, path) {
            const found = data.artifactContent?.[`${sessionId}\n${path}`];
            if (found instanceof GaiaApiError) throw found;
            if (found) return found;
            throw new GaiaApiError(404, 'This file is no longer on disk.', undefined, undefined, { message: 'This file is no longer on disk.', status: 'gone' });
        },
        async *watchArtifact(sessionId, path, options) {
            const script = data.artifactEvents?.[`${sessionId}\n${path}`];
            if (!script) return;
            yield* script.events;
            if (!script.hang) return;
            await new Promise<void>((resolve) => options?.signal?.addEventListener('abort', () => resolve(), { once: true }));
        },
        async saveArtifact(sessionId, path, content, baseVersion, options) {
            artifactSaves.push({ sessionId, path, content, baseVersion });
            const answer = data.artifactSaveAnswers?.shift();
            if (answer instanceof GaiaApiError) throw answer;
            if (answer === 'hang') {
                return new Promise<never>((_, reject) => options?.signal?.addEventListener('abort', () => reject(new Error('aborted')), { once: true }));
            }
            const key = `${sessionId}\n${path}`;
            const saved = answer ?? { path, version: `saved-${artifactSaves.length}`, size: content.length, modified: 1_764_000_000 + artifactSaves.length };
            const before = data.artifactContent?.[key];
            if (before && !(before instanceof GaiaApiError)) data.artifactContent = { ...data.artifactContent, [key]: { ...before, content, version: saved.version, size: saved.size, modified: saved.modified } };
            return saved;
        },
        async getOutputs(sessionId) {
            return data.outputs?.[sessionId] ?? { session_id: sessionId, items: [] };
        },
        async getFileStatus(paths) {
            return { files: paths.map((path) => data.fileStatus?.[path] ?? { path }) };
        },
        async getEnvironment(sessionId) {
            const found = data.environments?.[sessionId];
            if (!found) throw new GaiaApiError(404, 'Session not found');
            return found;
        },
        async addEnvironmentFolder(sessionId, path) {
            const env = data.environments?.[sessionId];
            if (!env) throw new GaiaApiError(404, 'Session not found');
            environmentChanges.push({ sessionId, add: path });
            const entry = { path, name: path.split('/').pop() ?? path, kind: 'folder' as const, source: 'added' as const, removable: true };
            const next = { ...env, folders: [...env.folders, entry], removed: env.removed.filter((r) => r !== path) };
            data.environments = { ...data.environments, [sessionId]: next };
            return next;
        },
        async removeEnvironmentFolder(sessionId, path) {
            const env = data.environments?.[sessionId];
            if (!env) throw new GaiaApiError(404, 'Session not found');
            environmentChanges.push({ sessionId, remove: path });
            const next = { ...env, folders: env.folders.filter((f) => f.path !== path), removed: [...env.removed, path] };
            data.environments = { ...data.environments, [sessionId]: next };
            return next;
        },
        async setInternet(sessionId, on) {
            const env = data.environments?.[sessionId];
            if (!env) throw new GaiaApiError(404, 'Session not found');
            environmentChanges.push({ sessionId, internet: on });
            const next = { ...env, internet: on };
            data.environments = { ...data.environments, [sessionId]: next };
            return next;
        },
        async getSystemStatus() {
            if (!data.status) throw new GaiaApiError(503, 'This fake client was given no system status.');
            return data.status;
        },
        async getWarmUp() {
            if (data.warmUpError) throw data.warmUpError;
            const warm = typeof data.warmUp === 'function' ? data.warmUp() : data.warmUp;
            return warm ?? { state: 'idle' };
        },
        async requestWarmUp(fresh) {
            if (data.warmUpError) throw data.warmUpError;
            warmUpRequests.push(fresh);
            const warm = typeof data.warmUp === 'function' ? data.warmUp() : data.warmUp;
            return warm ?? { state: 'idle' };
        },
        async downloadModel(model, options) {
            if (data.modelActionError) throw data.modelActionError;
            if (data.modelDownloadError) throw data.modelDownloadError;
            modelDownloads.push({ modelName: model, force: options?.force ?? false, loadAfter: options?.loadAfter ?? false });
            return { status: 'downloading', model };
        },
        async dismissDownloadFailure(modelName) {
            if (data.modelActionError) throw data.modelActionError;
            dismissedDownloads.push(modelName);
            if (data.status?.download_progress?.state === 'error') data.status = { ...data.status, download_progress: null };
            return { status: 'dismissed', model: modelName };
        },
        async loadModel(modelName, force, options) {
            if (data.modelActionError) throw data.modelActionError;
            modelLoads.push({ modelName, force, ctxSize: options?.ctxSize });
            return { status: 'loading', model: modelName, ctx_size: 65536 };
        },
        async getTunnelStatus() {
            if (!data.tunnel) throw new GaiaApiError(503, 'This fake client was given no phone access status.');
            return data.tunnel;
        },
        async getLocalModelStatus() {
            if (!data.localModel) throw new GaiaApiError(503, 'This fake client was given no model status.');
            return data.localModel;
        },
        async restartLocalModel(confirm) {
            restarts.push({ confirm });
            return { status: 'restarting', model: data.localModel?.model ?? '', starting_server: false };
        },
        async getGpuMemory() {
            if (!data.gpuMemory) throw new GaiaApiError(503, 'This fake client was given no GPU memory status.');
            if (data.gpuMemory instanceof Error) throw data.gpuMemory;
            return data.gpuMemory;
        },
        async applyGpuMemory(settingGb) {
            gpuMemoryChanges.push({ action: 'apply', settingGb });
            return gpuChangeAnswer();
        },
        async revertGpuMemory() {
            gpuMemoryChanges.push({ action: 'revert' });
            return gpuChangeAnswer();
        },
        async recordGpuMemoryPending() {
            if (!data.gpuMemory || data.gpuMemory instanceof Error) throw new GaiaApiError(503, 'This fake client was given no GPU memory status.');
            return data.gpuMemory;
        },
        async dismissGpuMemoryPending() {
            if (!data.gpuMemory || data.gpuMemory instanceof Error) throw new GaiaApiError(503, 'This fake client was given no GPU memory status.');
            return data.gpuMemory;
        },
        async getModelNeed(job) {
            return data.modelNeeds?.[job] ?? { job, needed: false, model: null, disk_free_gb: null };
        },
        async downloadSetupModel(modelId, acknowledgeLowDisk) {
            downloads.push({ modelId, acknowledgeLowDisk });
            return data.setupStatus ?? { state: 'running' };
        },
        async removeSetupModel(modelId) {
            removals.push(modelId);
            return { ...(data.setupPlan as SetupPlan), freed_gb: 0 };
        },
        async getSetupStatus() {
            if (data.setupStatuses?.length) return nextOf(data.setupStatuses, statusAt++);
            return data.setupStatus ?? { state: 'idle' };
        },
        async cancelSetup() {
            return { cancelled: true };
        },
        async getAgentPrograms() {
            return agentListing();
        },
        async startAgentDownload() {
            agentDownloadStarts += 1;
            if (data.agentDownloadStart instanceof Error) throw data.agentDownloadStart;
            return agentDownloadSeen(data.agentDownloadStart ?? { state: 'downloading', bytes_done: 0, bytes_total: null, error: null });
        },
        async getAgentDownload() {
            if (data.agentDownloads?.length) return agentDownloadSeen(nextOf(data.agentDownloads, agentDownloadAt++));
            return agentListing().download;
        },
        async getStartScreen() {
            if (!data.start) throw new GaiaApiError(503, 'This fake client was given no start screen.');
            return data.start;
        },
        async checkSetup() {
            if (!data.setupChecks?.length) throw new GaiaApiError(503, 'This fake client was given no setup checks.');
            return nextOf(data.setupChecks, checkAt++);
        },
        async listProviderSummaries() {
            if (!data.providers) throw new GaiaApiError(503, 'This fake client was given no providers.');
            return data.providers;
        },
        async getModelServer() {
            if (!data.modelServer) throw new GaiaApiError(503, 'This fake client was given no model server.');
            return data.modelServer;
        },
        async setModelServerBackend(backend) {
            if (data.serverChangeError) throw data.serverChangeError;
            backendSets.push(backend);
            return { ...(data.modelServer as ModelServerInfo), preferred_backend: backend };
        },
        async setExperimentalBackends(enabled) {
            if (data.serverChangeError) throw data.serverChangeError;
            experimentalSets.push(enabled);
            return { ...(data.modelServer as ModelServerInfo), experimental_backends: enabled };
        },
        async getPreflight() {
            if (!data.preflight) throw new GaiaApiError(503, 'This fake client was given no preflight.');
            if (data.preflight instanceof Error) throw data.preflight;
            return data.preflight;
        },
        async getLemonadeTarget() {
            if (!data.lemonadeTarget) throw new GaiaApiError(503, 'This fake client was given no model server target.');
            if (data.lemonadeTarget instanceof Error) throw data.lemonadeTarget;
            return data.lemonadeTarget;
        },
        async setLemonadeTarget(body) {
            if (data.serverChangeError) throw data.serverChangeError;
            if (!data.lemonadeTarget || data.lemonadeTarget instanceof Error) throw new GaiaApiError(503, 'This fake client was given no model server target.');
            targetSets.push(body);
            data.lemonadeTarget = { ...data.lemonadeTarget, mode: body.mode, base_url: body.base_url ?? data.lemonadeTarget.base_url, saved_base_url: body.base_url ?? data.lemonadeTarget.saved_base_url };
            return { ...data.lemonadeTarget, daemon: null };
        },
        async getMcpStatus() {
            return { servers: [...(data.mcpServers ?? [])] };
        },
        async detectLemonade() {
            if (!data.lemonadeDetect) return { found: null };
            if (data.lemonadeDetect instanceof Error) throw data.lemonadeDetect;
            return data.lemonadeDetect;
        },
        async connectProvider(provider, options) {
            usersServerAsk(provider, !!options?.allowServerChange);
            connects.push(provider);
            if (options?.apiKey) keyedConnects.push(provider);
            if (options?.apiKey && options.gateway) gatewayConnects.push({ provider, gateway: { ...options.gateway } });
            return { remembered: true };
        },
        async addProvider({ name, base_url, allow_server_change }) {
            const id = name.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-');
            usersServerAsk(id, !!allow_server_change);
            providerAdds.push({ name, base_url });
            if (data.providerAddError) throw data.providerAddError;
            if (data.providers) {
                const host = new URL(base_url).host;
                const added: ProviderSummary = { id, name, remote: true, privacy_notice: `Chat history is sent to ${name} (${host}).`, configured: true, blocked: false };
                data.providers = { ...data.providers, providers: [...data.providers.providers, added] };
            }
            return { id, name, remembered: true };
        },
        async removeProvider(provider) {
            if (data.providerRemoveError) throw data.providerRemoveError;
            providerRemovals.push(provider);
            if (data.providers) data.providers = { ...data.providers, providers: data.providers.providers.filter((p) => p.id !== provider) };
            return { removed: provider, cleared: [] };
        },
        async forgetProviderKey(provider) {
            keyRemovals.push(provider);
            return { removed: true };
        },
        async retryKeyStore() {
            keyStoreRetries += 1;
            return { retrying: true };
        },
        async fixSetupNpuMemlock() {
            npuMemlockFixes += 1;
            const answer = data.npuMemlockFix ?? data.npuRecheck;
            if (answer instanceof Error) throw answer;
            if (!answer) throw new GaiaApiError(503, 'This fake client was given no NPU fix plan.');
            return answer;
        },
        async recheckSetupNpu() {
            npuRechecks += 1;
            if (data.npuRecheck instanceof Error) throw data.npuRecheck;
            if (!data.npuRecheck) throw new GaiaApiError(503, 'This fake client was given no NPU recheck plan.');
            return data.npuRecheck;
        },
        async getSetupPlan() {
            if (!data.setupPlan) throw new GaiaApiError(503, 'This fake client was given no setup plan.');
            return data.setupPlan;
        },
        async chooseSetupChatModel(modelId, acknowledgeNoFit) {
            setupChoices.push({ kind: 'chat', modelId, flag: acknowledgeNoFit });
            return data.setupPlan as SetupPlan;
        },
        async chooseSetupVisionModel(modelId) {
            setupChoices.push({ kind: 'vision', modelId });
            return data.setupPlan as SetupPlan;
        },
        async chooseSetupModelsFolder(path) {
            modelsFolderChoices.push(path);
            if (data.modelsFolderError) throw data.modelsFolderError;
            if (!data.setupPlan) throw new GaiaApiError(503, 'This fake client was given no setup plan.');
            data.setupPlan = { ...data.setupPlan, lemonade: { ...data.setupPlan.lemonade, models_folder: path } };
            return data.setupPlan;
        },
        async skipSetupModel(modelId, skipped) {
            setupChoices.push({ kind: 'skip', modelId, flag: skipped });
            return data.setupPlan as SetupPlan;
        },
        async startSetup(skipChatModel, gaiaLemonade = false, options = {}) {
            setupStarts.push({ skipChatModel, gaiaLemonade, upgradeEmbedded: !!options.upgradeEmbedded, serverOnly: !!options.serverOnly });
            return { state: 'running', upgrade_embedded: !!options.upgradeEmbedded };
        },
    };
}
