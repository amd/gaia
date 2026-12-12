// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// AUTO-GENERATED from the Agent UI backend's pydantic models — do not edit.
// Regenerate from the repo root: python -m gaia.ui.export_openapi && (cd src/gaia/apps/webui && npm run gen:api-types)
// Field names come straight from the wire; response fields with a backend
// default are optional here even though the server always sends them.

export interface ApiSchemas {
  AccountUpdateRequest: AccountUpdateRequest;
  ActivationRequest: ActivationRequest;
  AddProviderRequest: AddProviderRequest;
  AdminClearRequest: AdminClearRequest;
  AdminSeedItem: AdminSeedItem;
  AdminSeedRequest: AdminSeedRequest;
  AgentInfo: AgentInfo;
  AgentListResponse: AgentListResponse;
  AgentStepResponse: AgentStepResponse;
  ArtifactContent: ArtifactContent;
  ArtifactItem: ArtifactItem;
  ArtifactList: ArtifactList;
  ArtifactSave: ArtifactSave;
  ArtifactSaved: ArtifactSaved;
  AttachDocumentRequest: AttachDocumentRequest;
  AuthorizeRequest: AuthorizeRequest;
  BackendOption: BackendOption;
  Body_upload_document_blob_api_documents_upload_post: BodyUploadDocumentBlobApiDocumentsUploadPost;
  Body_upload_file_api_files_upload_post: BodyUploadFileApiFilesUploadPost;
  BrowseResponse: BrowseResponse;
  CancelRequest: CancelRequest;
  CancelStreamRequest: CancelStreamRequest;
  ChatModelRequest: ChatModelRequest;
  ChatRequest: ChatRequest;
  ChatRetentionSettings: ChatRetentionSettings;
  CloudUsageTokens: CloudUsageTokens;
  CommandOutputResponse: CommandOutputResponse;
  CommitRequest: CommitRequest;
  CompactRequest: CompactRequest;
  Component: Component;
  ConfigureRequest: ConfigureRequest;
  ConnectRequest: ConnectRequest;
  ContextCapRequest: ContextCapRequest;
  ContextRequest: ContextRequest;
  CpuUsage: CpuUsage;
  CreateScheduleRequest: CreateScheduleRequest;
  CreateSessionRequest: CreateSessionRequest;
  CustomModelRequest: CustomModelRequest;
  DeviceAccessStatus: DeviceAccessStatus;
  DeviceGrantLeft: DeviceGrantLeft;
  DevicePairRequest: DevicePairRequest;
  DevicePairResponse: DevicePairResponse;
  DevicePairingOffer: DevicePairingOffer;
  DeviceUsage: DeviceUsage;
  DiscordConnectRequest: DiscordConnectRequest;
  DiscordStartRequest: DiscordStartRequest;
  DiscoveryCommit: DiscoveryCommit;
  DiscoveryCommitItem: DiscoveryCommitItem;
  DismissDownloadRequest: DismissDownloadRequest;
  DocumentListResponse: DocumentListResponse;
  DocumentResponse: DocumentResponse;
  DocumentUploadRequest: DocumentUploadRequest;
  DownloadProgress: DownloadProgress;
  EditScheduleRequest: EditScheduleRequest;
  EmbedderBody: EmbedderBody;
  EvalMailboxRequest: EvalMailboxRequest;
  ExperimentalBackendsRequest: ExperimentalBackendsRequest;
  FailedRedemption: FailedRedemption;
  FeaturesUpdate: FeaturesUpdate;
  FileEntry: FileEntry;
  FileListResponse: FileListResponse;
  FilePreviewResponse: FilePreviewResponse;
  FileSearchResponse: FileSearchResponse;
  FileSearchResult: FileSearchResult;
  FileStatusEntry: FileStatusEntry;
  FileStatusRequest: FileStatusRequest;
  FileStatusResponse: FileStatusResponse;
  FileUploadResponse: FileUploadResponse;
  FolderFailure: FolderFailure;
  FolderRefusal: FolderRefusal;
  FolderRequest: FolderRequest;
  FollowUpRequest: FollowUpRequest;
  ForwardConnectionRequest: ForwardConnectionRequest;
  GoalCreate: GoalCreate;
  GoalStatusUpdate: GoalStatusUpdate;
  GpuMemoryApplyRequest: GpuMemoryApplyRequest;
  GpuMemoryPendingRequest: GpuMemoryPendingRequest;
  GpuMemoryRevertRequest: GpuMemoryRevertRequest;
  GrantRequest: GrantRequest;
  HTTPValidationError: HTTPValidationError;
  ImageModel: ImageModel;
  ImageSettings: ImageSettings;
  ImageSettingsUpdate: ImageSettingsUpdate;
  IndexFolderRequest: IndexFolderRequest;
  IndexFolderResponse: IndexFolderResponse;
  InferenceCommit: InferenceCommit;
  InferenceCommitItem: InferenceCommitItem;
  InferenceStatsResponse: InferenceStatsResponse;
  InitTaskInfo: InitTaskInfo;
  InstallRequest: InstallRequest;
  InternetRequest: InternetRequest;
  KnowledgeCreate: KnowledgeCreate;
  KnowledgeUpdate: KnowledgeUpdate;
  LimitRequest: LimitRequest;
  LoadModelRequest: LoadModelRequest;
  LoadedModelInfo: LoadedModelInfo;
  LogFileInfo: LogFileInfo;
  LogLineInfo: LogLineInfo;
  LogReadResponse: LogReadResponse;
  LogSourceInfo: LogSourceInfo;
  LogSourcesResponse: LogSourcesResponse;
  McpOutputResponse: McpOutputResponse;
  MemorySettingsBody: MemorySettingsBody;
  MemoryUsage: MemoryUsage;
  MessageListResponse: MessageListResponse;
  MessageResponse: MessageResponse;
  ModeUpdate: ModeUpdate;
  ModelServerBackendRequest: ModelServerBackendRequest;
  ModelServerInfo: ModelServerInfo;
  ModelStatus: ModelStatus;
  ModelsFolderRequest: ModelsFolderRequest;
  NetworkUsage: NetworkUsage;
  OpenFileRequest: OpenFileRequest;
  PageElement: PageElement;
  PairedDevice: PairedDevice;
  PairedDeviceList: PairedDeviceList;
  ParseScheduleRequest: ParseScheduleRequest;
  ParseScheduleResponse: ParseScheduleResponse;
  PermissionModeRequest: PermissionModeRequest;
  PickedRect: PickedRect;
  PolicyNotice: PolicyNotice;
  PowerUsage: PowerUsage;
  PreflightReport: PreflightReport;
  PullRequestRequest: PullRequestRequest;
  QuickLink: QuickLink;
  RateCard: RateCard;
  RemoveModelRequest: RemoveModelRequest;
  ResourceUsage: ResourceUsage;
  RestartRequest: RestartRequest;
  RetryChoiceRequest: RetryChoiceRequest;
  RetryWithRequest: RetryWithRequest;
  RunningAnswer: RunningAnswer;
  RunningIndexJob: RunningIndexJob;
  ScheduleDescription: ScheduleDescription;
  ScheduleListResponse: ScheduleListResponse;
  ScheduleResponse: ScheduleResponse;
  ScheduleResultsResponse: ScheduleResultsResponse;
  ScriptedUserRequest: ScriptedUserRequest;
  SearchSnippet: SearchSnippet;
  SelectModeRequest: SelectModeRequest;
  SelectModelRequest: SelectModelRequest;
  SessionListResponse: SessionListResponse;
  SessionPinRequest: SessionPinRequest;
  SessionResponse: SessionResponse;
  SessionSearchResponse: SessionSearchResponse;
  SessionSearchResult: SessionSearchResult;
  SettingsResponse: SettingsResponse;
  SettingsUpdateRequest: SettingsUpdateRequest;
  SetupRunRequest: SetupRunRequest;
  SkillLinkAddRequest: SkillLinkAddRequest;
  SkillLinkRequest: SkillLinkRequest;
  SkipModelRequest: SkipModelRequest;
  SkippedFile: SkippedFile;
  SourceInfo: SourceInfo;
  SourceLoc: SourceLoc;
  SpeakRequest: SpeakRequest;
  SpeechModel: SpeechModel;
  SpeechSettings: SpeechSettings;
  SpeechSettingsUpdate: SpeechSettingsUpdate;
  SystemStatus: SystemStatus;
  TargetRequest: TargetRequest;
  TaskCreate: TaskCreate;
  TaskStatusUpdate: TaskStatusUpdate;
  TemperatureUsage: TemperatureUsage;
  ThinkingRequest: ThinkingRequest;
  ToolConfirmRequest: ToolConfirmRequest;
  TurnRouteResponse: TurnRouteResponse;
  TurnSummaryCost: TurnSummaryCost;
  TurnSummaryDocument: TurnSummaryDocument;
  TurnSummaryFile: TurnSummaryFile;
  TurnSummaryLiveData: TurnSummaryLiveData;
  TurnSummaryModel: TurnSummaryModel;
  TurnSummaryOutput: TurnSummaryOutput;
  TurnSummaryPage: TurnSummaryPage;
  TurnSummaryResponse: TurnSummaryResponse;
  UndoRequest: UndoRequest;
  UndoSettings: UndoSettings;
  UnloadModelRequest: UnloadModelRequest;
  UnloadModelResponse: UnloadModelResponse;
  UpdateScheduleRequest: UpdateScheduleRequest;
  UpdateSessionRequest: UpdateSessionRequest;
  UsageDay: UsageDay;
  UsageModel: UsageModel;
  UsageReport: UsageReport;
  UsageSpeedDay: UsageSpeedDay;
  UsageSpeedSeries: UsageSpeedSeries;
  UsageTimeSplit: UsageTimeSplit;
  UsageTokens: UsageTokens;
  UsageTotals: UsageTotals;
  UserInputRequest: UserInputRequest;
  ValidationError: ValidationError;
  VisionModelRequest: VisionModelRequest;
  Voice: Voice;
  WarmUpStatus: WarmUpStatus;
  WindowVisibility: WindowVisibility;
  WorkInProgress: WorkInProgress;
  gaia__ui__routers__setup__DownloadModelRequest: Gaia_Ui_Routers_Setup__DownloadModelRequest;
  gaia__ui__routers__system__DownloadModelRequest: Gaia_Ui_Routers_System__DownloadModelRequest;
}
/**
 * Body for ``PATCH /api/connectors/{id}/accounts/{account_id}``. Only
 * ``true`` is accepted: to change the default, make another account it.
 */
export interface AccountUpdateRequest {
  is_default: boolean;
}
/**
 * Body for ``PUT /api/connectors/{id}/activations/{agent_id}``.
 *
 * Valid only for ``mcp_server`` connectors — see ``_require_mcp_server``.
 *
 * ``scopes`` is optional: when present and no grant exists for the pair,
 * it is used to auto-create the grant (one-click convenience). When the
 * pair already has a grant the body is ignored — see issue #1005.
 */
export interface ActivationRequest {
  scopes?: string[] | null;
}
/**
 * An OpenAI-compatible provider to add: its name, API address and key.
 */
export interface AddProviderRequest {
  api_key: string;
  auth_header_name?: string | null;
  auth_header_prefix?: string | null;
  base_url: string;
  name: string;
}
/**
 * Request body for the eval-only :func:`admin_clear` endpoint.
 *
 * ``scope`` selects which subset of memory to wipe.  Defaults to ``all``.
 */
export interface AdminClearRequest {
  scope?: string;
}
/**
 * One row for the eval-only :func:`admin_seed` endpoint.
 *
 * The shape mirrors :class:`KnowledgeCreate` but adds ``confidence`` and
 * ``source`` because seeding is meant to plant *known* memory state, not
 * user-generated content.  Dedup is bypassed in :meth:`MemoryStore.seed_bulk`
 * so two near-identical items become two rows — the whole point of seeding.
 */
export interface AdminSeedItem {
  category?: string;
  confidence?: number;
  content: string;
  context?: string;
  domain?: string | null;
  due_at?: string | null;
  entity?: string | null;
  sensitive?: boolean;
  source?: string;
}
export interface AdminSeedRequest {
  items: AdminSeedItem[];
}
/**
 * Information about a registered agent.
 */
export interface AgentInfo {
  category?: string;
  consumes_mcp_servers?: boolean;
  conversation_starters?: string[];
  description: string;
  device_configs?: {
    [k: string]: unknown | undefined;
  }[];
  icon?: string;
  id: string;
  language?: string;
  min_memory_gb?: number | null;
  model_tiers?: {
    [k: string]: unknown | undefined;
  }[];
  models?: string[];
  name: string;
  namespaced_agent_id?: string;
  required_connections?: {
    [k: string]: unknown | undefined;
  }[];
  source: "builtin" | "custom_python" | "native" | "installed";
  tags?: string[];
  tools_count?: number;
}
/**
 * List of registered agents.
 */
export interface AgentListResponse {
  agents: AgentInfo[];
  total: number;
}
/**
 * A single step in the agent's execution (persisted).
 */
export interface AgentStepResponse {
  active?: boolean;
  autoDeclined?: boolean | null;
  commandOutput?: CommandOutputResponse | null;
  currentStep?: number | null;
  data?: unknown;
  decision?: string | null;
  declined?: boolean | null;
  detail?: string | null;
  fileList?: FileListResponse | null;
  id: number;
  kept?: boolean | null;
  label: string;
  latencyMs?: number | null;
  mcpOutput?: McpOutputResponse | null;
  mcpServer?: string | null;
  mcpServerLabel?: string | null;
  mcpTool?: string | null;
  narration?: string | null;
  needsModel?: string | null;
  planNarrations?: string[] | null;
  planSteps?: string[] | null;
  policyVersion?: string | null;
  reason?: string | null;
  receiptId?: string | null;
  refused?: boolean | null;
  render?: string | null;
  result?: string | null;
  ruleIds?: string[] | null;
  skipped?: boolean | null;
  success?: boolean | null;
  timedOut?: boolean | null;
  timestamp?: number;
  tool?: string | null;
  type: string;
}
/**
 * Structured output from a shell command execution.
 */
export interface CommandOutputResponse {
  command?: string;
  cwd?: string | null;
  duration_seconds?: number | null;
  return_code?: number;
  stderr?: string;
  stdout?: string;
  truncated?: boolean;
}
/**
 * Structured file list from file search tool results.
 */
export interface FileListResponse {
  files?: {
    [k: string]: unknown | undefined;
  }[];
  total?: number;
}
/**
 * The text an MCP tool returned, capped for the tool row.
 */
export interface McpOutputResponse {
  text?: string;
  truncated?: boolean;
}
export interface ArtifactContent {
  content: string;
  kind: string;
  modified: number;
  name: string;
  path: string;
  /**
   * 'encoding' or 'hard_link' when the pane may not save it.
   */
  read_only_reason?: string | null;
  size: number;
  /**
   * Names this content; a save sends it back.
   */
  version: string;
}
export interface ArtifactItem {
  change?: string | null;
  created_at?: string | null;
  /**
   * 'markdown' or 'text'.
   */
  kind: string;
  message_id?: number | null;
  name: string;
  path: string;
}
export interface ArtifactList {
  items: ArtifactItem[];
  session_id: string;
}
export interface ArtifactSave {
  /**
   * The version the edit started from; a mismatch is a 409.
   */
  base_version: string;
  content: string;
  path: string;
}
export interface ArtifactSaved {
  modified: number;
  path: string;
  size: number;
  version: string;
}
/**
 * Request to attach a document to a session.
 */
export interface AttachDocumentRequest {
  document_id: string;
}
export interface AuthorizeRequest {
  account?: string | null;
  add_account?: boolean;
  grant_agents?: string[];
  scopes?: string[];
}
/**
 * A llama.cpp backend this machine can run, with Lemonade's state for it.
 */
export interface BackendOption {
  name: string;
  state: string;
  tested?: boolean;
}
export interface BodyUploadDocumentBlobApiDocumentsUploadPost {
  file: string;
}
export interface BodyUploadFileApiFilesUploadPost {
  file: string;
}
/**
 * Response from the file/folder browse endpoint.
 */
export interface BrowseResponse {
  current_path: string;
  entries: FileEntry[];
  folder_refusal?: string | null;
  folder_refusal_detail?: FolderRefusal | null;
  parent_path?: string | null;
  quick_links?: QuickLink[];
}
/**
 * A single file or folder entry in a directory listing.
 */
export interface FileEntry {
  extension?: string | null;
  modified?: string | null;
  name: string;
  path: string;
  size?: number;
  /**
   * Either 'file' or 'folder'
   */
  type: string;
}
/**
 * Structured reason a chat cannot be given a browsed folder.
 */
export interface FolderRefusal {
  code: "filesystem_root" | "home_directory" | "contains_protected" | "inside_protected";
  protected_path?: string | null;
  target: string;
}
/**
 * A quick-access link to a common filesystem location.
 */
export interface QuickLink {
  icon?: string;
  name: string;
  path: string;
}
export interface CancelRequest {
  model_id?: string | null;
}
export interface CancelStreamRequest {
  session_id: string;
}
/**
 * A chat model GAIA knows, or one already downloaded in Lemonade.
 */
export interface ChatModelRequest {
  acknowledge_no_fit?: boolean;
  model_id: string;
}
/**
 * Request to send a chat message.
 */
export interface ChatRequest {
  agent_type?: string | null;
  document_ids?: string[] | null;
  message: string;
  page_elements?:
    | []
    | [PageElement]
    | [PageElement, PageElement]
    | [PageElement, PageElement, PageElement]
    | [PageElement, PageElement, PageElement, PageElement]
    | [PageElement, PageElement, PageElement, PageElement, PageElement]
    | [PageElement, PageElement, PageElement, PageElement, PageElement, PageElement]
    | [PageElement, PageElement, PageElement, PageElement, PageElement, PageElement, PageElement]
    | [PageElement, PageElement, PageElement, PageElement, PageElement, PageElement, PageElement, PageElement]
    | null;
  session_id: string;
  stream?: boolean;
}
/**
 * One composer chip as the renderer sends it. A toggle that is off sends null.
 */
export interface PageElement {
  component?: Component | null;
  cropUrl?: string | null;
  label: string;
  name: string;
  outerHTML?: string | null;
  rect: PickedRect;
  ref: string;
  role: string;
  selector: string;
  styles?: {
    [k: string]: string | undefined;
  } | null;
  tag: string;
  text: string;
  title: string;
  url: string;
}
export interface Component {
  name: string;
  source?: SourceLoc | null;
}
export interface SourceLoc {
  file: string;
  line: number;
}
export interface PickedRect {
  height: number;
  width: number;
  x: number;
  y: number;
}
/**
 * ``days``: 0 keeps everything; otherwise chats older than this are deleted.
 */
export interface ChatRetentionSettings {
  days: number;
}
export interface CloudUsageTokens {
  answers: number;
  tokens_cached: number;
  tokens_in: number;
  tokens_out: number;
  tokens_reuse_unknown: number;
  uncounted: number;
  unpriced: number;
  usd: number;
}
export interface CommitRequest {
  /**
   * True only after the user saw and confirmed the commit.
   */
  confirmed?: boolean;
  message: string;
  root: string;
}
export interface CompactRequest {
  ctx_size: number;
}
export interface ConfigureRequest {
  config?: {
    [k: string]: unknown | undefined;
  };
}
/**
 * Register a cloud provider in Lemonade; ``api_key`` blank keeps the current key.
 */
export interface ConnectRequest {
  api_key?: string | null;
  auth_header_name?: string | null;
  auth_header_prefix?: string | null;
  base_url?: string | null;
}
/**
 * ``max_context_tokens`` None or 0 removes the cap.
 */
export interface ContextCapRequest {
  max_context_tokens?: number | null;
  model?: string | null;
}
/**
 * ``ctx_size`` None returns the model to GAIA's automatic size.
 */
export interface ContextRequest {
  ctx_size?: number | null;
  model: string;
}
export interface CpuUsage {
  /**
   * Current clock speed, when the OS reports it.
   */
  ghz: number | null;
  /**
   * Percent per sample, oldest first, one per interval_ms.
   */
  history: number[];
  percent: number;
}
/**
 * Request to create a new scheduled task.
 */
export interface CreateScheduleRequest {
  /**
   * Interval string, e.g. 'every 6h', 'every 30m', 'daily'
   */
  interval: string;
  /**
   * Unique name for the scheduled task
   */
  name: string;
  /**
   * The prompt to execute on each run
   */
  prompt: string;
  /**
   * IANA time zone the schedule's times are in, e.g. 'America/Los_Angeles'. Defaults to the server machine's zone.
   */
  timezone?: string | null;
}
/**
 * Request to create a new chat session.
 */
export interface CreateSessionRequest {
  agent_type?: string | null;
  device?: string | null;
  document_ids?: string[];
  folders?: string[];
  mail_provider?: string | null;
  model?: string | null;
  private?: boolean;
  system_prompt?: string | null;
  title?: string | null;
}
/**
 * ``quant`` picks a quantization; None lets GAIA choose one that fits.
 */
export interface CustomModelRequest {
  quant?: string | null;
  url: string;
}
/**
 * What the PC shows about access from the home network. Carries no secret.
 */
export interface DeviceAccessStatus {
  error_code?: ("port_in_use" | "unsafe_folder" | "certificate" | "start_failed") | null;
  error_detail?: string | null;
  failed_redemptions?: FailedRedemption[];
  grants_left?: DeviceGrantLeft[];
  idle_expiry_days: number;
  listening: boolean;
  pairing_expires_at?: string | null;
  pairing_open: boolean;
  pending_expiry_minutes: number;
  port: number;
}
/**
 * A pairing attempt that failed, and why; the device saw one refusal.
 */
export interface FailedRedemption {
  address: string;
  at: string;
  reason: "expired" | "used" | "wrong" | "closed" | "rate_limited";
}
/**
 * A folder an unpaired device gave a chat that GAIA could not take back.
 *
 * The chat's agent runs as its own process and keeps its folders until the
 * chat is closed; the PC removes the chat or works on in it knowingly.
 */
export interface DeviceGrantLeft {
  device_id: string;
  folder: string;
  session_id: string;
}
/**
 * A device redeeming the invitation it scanned.
 */
export interface DevicePairRequest {
  device_name: string;
  invitation: string;
  platform: "ios" | "ipados" | "android";
}
/**
 * The device's token, returned once. The device waits for Allow on the PC.
 */
export interface DevicePairResponse {
  device_id: string;
  expires_at: string;
  pc_id: string;
  pc_name: string;
  status: "pending" | "allowed";
  token: string;
}
/**
 * What the PC's pairing QR code carries, as compact JSON.
 *
 * Everything a device needs to pair: where the PC listens, the certificate
 * to pin, and a single-use invitation that dies at ``exp``.
 */
export interface DevicePairingOffer {
  /**
   * When the invitation dies, in Unix seconds
   */
  exp: number;
  /**
   * The single-use invitation
   */
  invite: string;
  /**
   * The PC's name, to show on the device
   */
  name: string;
  /**
   * ``https://<home-network IPv4>:<port>`` for each address
   */
  origins: string[];
  /**
   * Stays the same for this PC, across resets
   */
  pc_id: string;
  /**
   * SHA-256 of the listener's certificate, in hex
   */
  pin: string;
  /**
   * Format version
   */
  v: number;
}
export interface DeviceUsage {
  /**
   * Percent per sample, oldest first, one per interval_ms.
   */
  history: number[];
  id: string;
  kind: "gpu" | "npu";
  /**
   * Dedicated plus shared memory in use, when the OS reports it.
   */
  memory_used_bytes: number | null;
  name: string;
  /**
   * Load of the device's busiest engine.
   */
  percent: number;
}
export interface DiscordConnectRequest {
  model?: string | null;
  token: string;
}
export interface DiscordStartRequest {
  model?: string | null;
  take_over?: boolean;
}
export interface DiscoveryCommit {
  items: DiscoveryCommitItem[];
}
/**
 * One approved discovery finding; KnowledgeCreate caps its category.
 */
export interface DiscoveryCommitItem {
  category?: string;
  confidence?: number;
  content: string;
  context?: string;
  domain?: string | null;
  due_at?: string | null;
  entity?: string | null;
  sensitive?: boolean;
}
export interface DismissDownloadRequest {
  model_name: string;
}
/**
 * List of documents.
 */
export interface DocumentListResponse {
  documents: DocumentResponse[];
  total: number;
  total_chunks: number;
  total_size_bytes: number;
}
/**
 * A document in the library.
 */
export interface DocumentResponse {
  chunk_count: number;
  error_kind?: string | null;
  file_size: number;
  filename: string;
  filepath: string;
  id: string;
  indexed_at: string;
  indexing_status?: string;
  last_accessed_at?: string | null;
  last_error?: string | null;
  sessions_using?: number;
}
/**
 * Request to index a document by path.
 */
export interface DocumentUploadRequest {
  filepath: string;
}
/**
 * Progress of an in-flight Lemonade model download.
 *
 * Populated from Lemonade's ``POST /v1/pull`` SSE event stream
 * (``event: progress``). The frontend polls this on /api/system/status
 * so the download banner can show real progress instead of a bare spinner.
 *
 * ``state`` values:
 *   - ``starting``    — pull request issued, waiting for first byte
 *   - ``downloading`` — at least one progress event received
 *   - ``complete``    — all files done (transient — entry expires soon)
 *   - ``error``       — Lemonade returned an error event or the stream broke
 */
export interface DownloadProgress {
  downloaded_bytes?: number;
  file?: string | null;
  file_index?: number;
  message?: string | null;
  model_name: string;
  percent?: number;
  state: string;
  total_bytes?: number;
  total_files?: number;
}
/**
 * Request to change when a scheduled task runs and what it asks.
 */
export interface EditScheduleRequest {
  /**
   * New schedule, in the words the create form accepts
   */
  interval: string;
  /**
   * New prompt to execute on each run
   */
  prompt: string;
  /**
   * IANA time zone the schedule's times are in. Defaults to the server machine's zone.
   */
  timezone?: string | null;
}
/**
 * ``npu`` or ``gpu``; None is the default (the GPU).
 */
export interface EmbedderBody {
  device?: ("npu" | "gpu") | null;
}
export interface EvalMailboxRequest {
  attached: boolean;
}
/**
 * Turn the Experimental backends switch on or off.
 */
export interface ExperimentalBackendsRequest {
  enabled: boolean;
}
export interface FeaturesUpdate {
  mode: string;
  overrides?: {
    [k: string]: boolean | undefined;
  };
}
/**
 * Response with file content preview.
 */
export interface FilePreviewResponse {
  columns?: string[] | null;
  encoding?: string | null;
  extension: string;
  is_text: boolean;
  modified: string;
  name: string;
  path: string;
  preview_lines?: string[];
  row_count?: number | null;
  size: number;
  size_display: string;
  total_lines?: number | null;
}
/**
 * Response from file search.
 */
export interface FileSearchResponse {
  query: string;
  results: FileSearchResult[];
  searched_locations?: string[];
  total: number;
  truncated?: boolean;
}
/**
 * A single file search result.
 */
export interface FileSearchResult {
  directory: string;
  extension: string;
  modified: string;
  name: string;
  path: string;
  size: number;
  size_display: string;
}
/**
 * Whether a file exists now, and when it last changed.
 */
export interface FileStatusEntry {
  exists?: boolean | null;
  mtime?: number | null;
  path: string;
}
/**
 * Paths whose current state the side rail re-checks.
 */
export interface FileStatusRequest {
  /**
   * @maxItems 50
   */
  paths: string[];
}
/**
 * Current state of each requested path, in request order.
 */
export interface FileStatusResponse {
  files: FileStatusEntry[];
}
/**
 * Response from a file upload.
 */
export interface FileUploadResponse {
  content_type: string;
  filename: string;
  is_image: boolean;
  original_name: string;
  size: number;
  url: string;
}
/**
 * One file folder indexing couldn't add, with the error kind the UI translates.
 */
export interface FolderFailure {
  file: string;
  kind?: string | null;
}
export interface FolderRequest {
  /**
   * An absolute folder path.
   */
  path: string;
}
export interface FollowUpRequest {
  session_id: string;
  text: string;
}
/**
 * Body for ``POST /v1/connections/{provider}`` (#1292).
 *
 * A host app forwards the OAuth client it authenticated the user under
 * (``client_id`` + ``client_secret``) plus the user's ``refresh_token``.
 * GAIA persists both and refreshes AS THE HOST APP'S CLIENT — no second
 * OAuth, no consent step.
 *
 * ``refresh_token`` / ``client_secret`` are secret INPUTS — they are never
 * echoed back in any response. ``account_email`` picks which stored account
 * the forward replaces (the one with that address); with other accounts
 * stored and no match, the forward is refused. ``grant_agents`` is
 * the list of namespaced agent ids (e.g. ``installed:email``) to grant the
 * forwarded scopes so they can resolve the connection ambiently.
 */
export interface ForwardConnectionRequest {
  account_email?: string;
  client_id: string;
  client_secret?: string;
  grant_agents?: string[];
  refresh_token: string;
  scopes?: string[];
}
export interface GoalCreate {
  description: string;
  mode_required?: string;
  priority?: string;
  title: string;
}
export interface GoalStatusUpdate {
  progress_notes?: string | null;
  status: string;
}
export interface GpuMemoryApplyRequest {
  confirm?: boolean;
  /**
   * GPU memory to set, in decimal GB (10**9 bytes).
   */
  setting_gb: number;
}
export interface GpuMemoryPendingRequest {
  /**
   * GPU memory to set, in decimal GB (10**9 bytes).
   */
  setting_gb: number;
}
export interface GpuMemoryRevertRequest {
  confirm?: boolean;
}
export interface GrantRequest {
  scopes?: string[];
}
export interface HTTPValidationError {
  detail?: ValidationError[];
}
export interface ValidationError {
  ctx?: {};
  input?: unknown;
  loc: (string | number)[];
  msg: string;
  type: string;
}
export interface ImageModel {
  default_size: string;
  default_steps: number;
  download_progress?: DownloadProgress | null;
  downloaded: boolean;
  downloads_on_first_use: boolean;
  id: string;
  recipe?: string | null;
  size_gb?: number | null;
  sizes: string[];
}
export interface ImageSettings {
  chat_model: string;
  chat_model_creates_images: boolean;
  max_steps?: number;
  model: string;
  model_available: boolean;
  models: ImageModel[];
  size: string | null;
  steps: number | null;
}
/**
 * Fields left out keep their value; ``null`` size or steps means automatic.
 */
export interface ImageSettingsUpdate {
  model?: string | null;
  size?: string | null;
  steps?: number | null;
}
/**
 * Request to index all supported documents in a folder.
 */
export interface IndexFolderRequest {
  folder_path: string;
  recursive?: boolean;
}
/**
 * Response from folder indexing operation.
 */
export interface IndexFolderResponse {
  documents?: DocumentResponse[];
  errors?: string[];
  failed?: number;
  failures?: FolderFailure[];
  indexed?: number;
  skipped?: number;
  skipped_files?: SkippedFile[];
  skipped_files_truncated?: boolean;
  skipped_images?: number;
}
/**
 * One file left out of folder indexing, with the reason it was left out.
 */
export interface SkippedFile {
  file: string;
  reason: "unsupported_type" | "credential_file";
}
export interface InferenceCommit {
  insights: InferenceCommitItem[];
}
/**
 * One approved inference insight. Always stored as a global ``profile`` row.
 */
export interface InferenceCommitItem {
  category?: "profile";
  confidence?: number;
  content: string;
  context?: string;
  domain?: string | null;
  due_at?: string | null;
  entity?: string | null;
  sensitive?: boolean;
}
/**
 * LLM inference performance metrics for a message.
 */
export interface InferenceStatsResponse {
  input_tokens?: number;
  model?: string | null;
  output_tokens?: number;
  place?: string | null;
  retried?: boolean | null;
  route?: TurnRouteResponse | null;
  seconds?: number | null;
  steps?: number | null;
  time_to_first_token?: number;
  tokens_per_second?: number;
  waiting_seconds?: number | null;
}
/**
 * The model a ``hybrid`` turn was routed to, and why.
 */
export interface TurnRouteResponse {
  degraded?: boolean;
  model: string;
  notice?: string;
  reason?: string;
}
/**
 * Summary of a boot-time initialization task (embedded in SystemStatus).
 */
export interface InitTaskInfo {
  name: string;
  status: string;
  step?: string | null;
}
/**
 * Body for ``POST /api/agents/install``.
 */
export interface InstallRequest {
  id: string;
  trust_native?: boolean;
  version?: string | null;
}
export interface InternetRequest {
  on: boolean;
}
export interface KnowledgeCreate {
  category?: string;
  content: string;
  context?: string;
  domain?: string | null;
  due_at?: string | null;
  entity?: string | null;
  sensitive?: boolean;
}
export interface KnowledgeUpdate {
  category?: string | null;
  content?: string | null;
  context?: string | null;
  domain?: string | null;
  due_at?: string | null;
  entity?: string | null;
  reminded_at?: string | null;
  sensitive?: boolean | null;
}
/**
 * ``limit_usd`` None removes the limit.
 */
export interface LimitRequest {
  limit_usd?: number | null;
}
export interface LoadModelRequest {
  ctx_size?: number | null;
  force?: boolean;
  model_name: string;
}
/**
 * One model Lemonade has loaded, as the Model server panel shows it.
 */
export interface LoadedModelInfo {
  backend?: string | null;
  backend_source?: string | null;
  ctx_size?: number | null;
  device?: string | null;
  model_type?: string | null;
  name?: string | null;
  recipe?: string | null;
}
/**
 * One log file a source offers.
 */
export interface LogFileInfo {
  modified?: number | null;
  name: string;
  path: string;
  size_bytes?: number | null;
}
/**
 * One redacted log line.
 */
export interface LogLineInfo {
  severity?: string | null;
  tag?: string | null;
  text: string;
}
/**
 * A log's recent lines for the viewer, or a reason code when it can't be read.
 */
export interface LogReadResponse {
  available?: boolean;
  base_url?: string | null;
  cursor?: string | null;
  detail?: string | null;
  dropped?: number;
  lines?: LogLineInfo[];
  log_path?: string | null;
  owner?: string | null;
  reason?: string | null;
  reset?: boolean;
  server_answering?: boolean | null;
  source?: string | null;
}
/**
 * A group of logs: model_server | gaia | service | agent | desktop | other.
 */
export interface LogSourceInfo {
  files?: LogFileInfo[];
  id: string;
}
export interface LogSourcesResponse {
  sources: LogSourceInfo[];
}
/**
 * Typed request body for PUT /api/memory/settings.
 */
export interface MemorySettingsBody {
  mcp_memory_enabled?: boolean | null;
  memory_enabled?: boolean | null;
  system_discovery_consent?: boolean | null;
}
export interface MemoryUsage {
  /**
   * Percent per sample, oldest first, one per interval_ms.
   */
  history: number[];
  percent: number;
  total_bytes: number;
  used_bytes: number;
}
/**
 * List of messages for a session.
 */
export interface MessageListResponse {
  messages: MessageResponse[];
  total: number;
}
/**
 * A single message.
 */
export interface MessageResponse {
  agent_program?: string | null;
  agent_steps?: AgentStepResponse[] | null;
  content: string;
  created_at: string;
  failed?: boolean;
  failure?: string | null;
  id: number;
  library_notices?: string[] | null;
  page_elements?: PageElement[] | null;
  rag_sources?: SourceInfo[] | null;
  role: string;
  session_id: string;
  stats?: InferenceStatsResponse | null;
  stopped?: boolean;
  turn_summary?: TurnSummaryResponse | null;
}
/**
 * RAG source citation.
 */
export interface SourceInfo {
  chunk: string;
  document_id: string;
  filename: string;
  page?: number | null;
  score: number;
}
/**
 * Sources, files and data flow of one turn, for the side rail (#5222).
 */
export interface TurnSummaryResponse {
  cost: TurnSummaryCost;
  documents?: TurnSummaryDocument[];
  error?: string | null;
  files?: TurnSummaryFile[];
  live_data?: TurnSummaryLiveData;
  model?: TurnSummaryModel | null;
  outputs?: TurnSummaryOutput[];
  pages?: TurnSummaryPage[];
  sites?: string[];
}
/**
 * What the turn cost.
 */
export interface TurnSummaryCost {
  kind: string;
  usd?: number | null;
}
/**
 * A document the turn's answer drew passages from.
 */
export interface TurnSummaryDocument {
  name: string;
  pages?: number[];
  passages?: number;
  path: string;
}
/**
 * A file the turn created or changed.
 */
export interface TurnSummaryFile {
  mtime?: number | null;
  name: string;
  openable?: boolean;
  path: string;
}
/**
 * How the turn's internet tools fared.
 */
export interface TurnSummaryLiveData {
  attempted?: number;
  failed?: number;
}
/**
 * Where the turn's model ran.
 */
export interface TurnSummaryModel {
  name: string;
  provider: string;
  provider_name: string;
  remote: boolean;
}
/**
 * Something the turn made besides a file: an image, an indexed document,
 * a memory or a scheduled task.
 */
export interface TurnSummaryOutput {
  detail?: string | null;
  kind: string;
  name: string;
  path?: string | null;
  ref?: string | null;
}
/**
 * A web page the turn read, or a search hit when it read none.
 */
export interface TurnSummaryPage {
  kind: string;
  title?: string | null;
  url: string;
}
export interface ModeUpdate {
  chat: string;
}
/**
 * Choose the llama.cpp backend for chat models: ``auto`` or a backend name.
 */
export interface ModelServerBackendRequest {
  backend: string;
}
/**
 * Which Lemonade GAIA talks to and what it runs (Settings → Advanced).
 */
export interface ModelServerInfo {
  available_backends?: BackendOption[];
  base_url: string;
  chat_model?: LoadedModelInfo | null;
  default_backend?: string | null;
  embedding_model?: LoadedModelInfo | null;
  embedding_note?: string | null;
  error?: string | null;
  experimental_backends?: boolean;
  loaded_models?: LoadedModelInfo[];
  owner: string;
  port?: number | null;
  preferred_backend?: string | null;
  preferred_backend_tested?: boolean;
  reachable?: boolean;
  system_info_error?: string | null;
  version?: string | null;
}
/**
 * Status of a custom model on the Lemonade server.
 */
export interface ModelStatus {
  checked?: boolean;
  downloaded?: boolean;
  found?: boolean;
  loaded?: boolean;
}
/**
 * A folder of models another Lemonade downloaded, or null for the default.
 */
export interface ModelsFolderRequest {
  path?: string | null;
}
export interface NetworkUsage {
  /**
   * The adapter's hardware name.
   */
  description: string;
  id: string;
  kind: "ethernet" | "wifi" | "network";
  /**
   * The connection's name, such as "Ethernet 3".
   */
  name: string;
  /**
   * Bits per second received.
   */
  recv_bps: number;
  /**
   * Bits per second, oldest first.
   */
  recv_history: number[];
  /**
   * Bits per second sent.
   */
  send_bps: number;
  /**
   * Bits per second, oldest first.
   */
  send_history: number[];
}
/**
 * Request to open a file or folder in the system file explorer.
 */
export interface OpenFileRequest {
  launch?: boolean;
  path: string;
  reveal?: boolean;
  session_id?: string | null;
}
/**
 * A paired device, as the PC lists it. Never carries a token or its hash.
 */
export interface PairedDevice {
  created_at: string;
  expires_at?: string | null;
  id: string;
  last_seen_at?: string | null;
  name: string;
  platform: "ios" | "ipados" | "android";
  status: "pending" | "allowed";
}
/**
 * Every paired device.
 */
export interface PairedDeviceList {
  devices: PairedDevice[];
}
/**
 * Request to parse a natural language schedule description.
 */
export interface ParseScheduleRequest {
  /**
   * Natural language schedule description
   */
  input: string;
  /**
   * IANA time zone the schedule's times are in, e.g. 'America/Los_Angeles'. Defaults to the server machine's zone.
   */
  timezone?: string | null;
}
/**
 * Parsed schedule configuration.
 */
export interface ParseScheduleResponse {
  days_of_week?: number[] | null;
  description: string;
  description_parts?: ScheduleDescription | null;
  end_hour?: number | null;
  interval_seconds: number;
  next_run_at?: string | null;
  start_hour?: number | null;
  time_of_day?: string | null;
  timezone?: string | null;
  valid: boolean;
}
/**
 * When a schedule runs, as data the UI words in its own language.
 *
 * ``every``: count + unit, optional days. ``window``: that plus start/end
 * hour. ``days``: named days, optional time. ``daily``: a time each day.
 */
export interface ScheduleDescription {
  count?: number | null;
  /**
   * 0=Monday … 6=Sunday
   */
  days?: number[] | null;
  end_hour?: number | null;
  kind: "every" | "window" | "days" | "daily";
  start_hour?: number | null;
  /**
   * "HH:MM", 24-hour
   */
  time?: string | null;
  unit?: ("second" | "minute" | "hour" | "day" | "week") | null;
}
/**
 * ``ask`` prompts for every gated tool; ``auto`` lets GAIA decide which
 * need asking; ``workspace`` runs file edits and commands in the chat's
 * folders unasked; ``full_access`` runs them all unasked.
 */
export interface PermissionModeRequest {
  mode: string;
}
/**
 * Structured Local only notice translated by the Agent UI.
 */
export interface PolicyNotice {
  cause?: string | null;
  code: string;
  models?: string[] | null;
  reason?: string | null;
  severity: "info" | "warning";
  url?: string | null;
}
export interface PowerUsage {
  /**
   * Watts per sample, oldest first; null where there was no reading.
   */
  history: (number | null)[];
  /**
   * What the figure covers: the processor package's own meter, the AMD graphics driver, a discharging battery, or a Mac's whole-system input.
   */
  source: "chip" | "graphics" | "battery" | "system";
  watts: number;
}
/**
 * Result of the first-run hardware scan.
 */
export interface PreflightReport {
  blockers?: string[];
  compatible?: boolean;
  detected_platform?: string | null;
  disk_free_gb?: number | null;
  gpu_name?: string | null;
  gpu_names?: string[];
  gpu_vram_gb?: number | null;
  lemonade_error?: string | null;
  lemonade_running?: boolean;
  npu_detected?: boolean | null;
  os?: string | null;
  ram_gb?: number | null;
  recommended_model?: string;
  recommended_profile?: string;
  required_disk_gb?: number;
  required_memory_gb?: number;
  tier?: string;
  warnings?: string[];
}
export interface PullRequestRequest {
  body?: string;
  /**
   * True only after the user saw and confirmed the PR.
   */
  confirmed?: boolean;
  root: string;
  title: string;
}
export interface RateCard {
  cached: number;
  input: number;
  model: string;
  output: number;
}
export interface RemoveModelRequest {
  model_id: string;
}
export interface ResourceUsage {
  cpu?: CpuUsage | null;
  devices?: DeviceUsage[];
  /**
   * Why GPUs and NPUs can't be read, when CPU and memory still can.
   */
  devices_error?: string | null;
  interval_ms: number;
  memory?: MemoryUsage | null;
  networks?: NetworkUsage[];
  /**
   * Why network adapters can't be read, when CPU and memory still can.
   */
  networks_error?: string | null;
  /**
   * Why NPUs can't be read when they're read apart from GPUs (Linux).
   */
  npus_error?: string | null;
  /**
   * Null on a PC without a battery.
   */
  on_battery?: boolean | null;
  /**
   * Null where this PC has no power reading.
   */
  power?: PowerUsage | null;
  /**
   * Why power stopped reading after failing several times in a row.
   */
  power_error?: string | null;
  /**
   * False until the first sample is in.
   */
  ready: boolean;
  /**
   * Null where this PC has no temperature reading.
   */
  temperature?: TemperatureUsage | null;
  /**
   * Why temperature stopped reading after failing several times.
   */
  temperature_error?: string | null;
}
export interface TemperatureUsage {
  /**
   * Degrees where the OS gives them; null on macOS, which gives a level.
   */
  celsius: number | null;
  /**
   * Degrees, or the level's index (0 normal … 3 critical), oldest first.
   */
  history: (number | null)[];
  /**
   * macOS's heat level; null elsewhere.
   */
  level: ("normal" | "fair" | "serious" | "critical") | null;
  /**
   * A Windows thermal zone, the CPU's own sensor, or macOS's heat level.
   */
  source: "board" | "cpu" | "system";
  /**
   * The speed it is held to, in percent of full, where reported.
   */
  speed_percent: number | null;
  /**
   * True while the PC cuts its speed to cool off; null when it can't tell.
   */
  throttled: boolean | null;
}
/**
 * ``confirm`` is required to reload a model on a server GAIA does not run.
 */
export interface RestartRequest {
  confirm?: boolean;
}
export interface RetryChoiceRequest {
  keep: "original" | "retry";
  message_id: number;
  session_id: string;
}
export interface RetryWithRequest {
  message_id: number;
  model: string;
  session_id: string;
}
/**
 * A chat whose answer is still being written.
 */
export interface RunningAnswer {
  session_id: string;
  title?: string | null;
}
/**
 * A document still being indexed.
 */
export interface RunningIndexJob {
  document_id: string;
  filename?: string | null;
}
/**
 * List of scheduled tasks.
 */
export interface ScheduleListResponse {
  schedules: unknown[];
  total: number;
}
/**
 * A scheduled task.
 */
export interface ScheduleResponse {
  created_at?: string | null;
  description: string;
  description_parts: ScheduleDescription;
  error_count?: number;
  id: string;
  interval_seconds: number;
  last_error?: string | null;
  last_result?: string | null;
  last_run_at?: string | null;
  name: string;
  next_run_at?: string | null;
  prompt: string;
  run_count?: number;
  running?: boolean;
  schedule_config?: string | null;
  session_id?: string | null;
  status: string;
}
/**
 * List of schedule execution results.
 */
export interface ScheduleResultsResponse {
  results: unknown[];
  total: number;
}
/**
 * Commands the eval's scripted user declines; empty turns it off.
 */
export interface ScriptedUserRequest {
  decline_commands?: string[];
}
/**
 * Text around a search hit, split so the UI can highlight ``match``.
 */
export interface SearchSnippet {
  after: string;
  before: string;
  match: string;
}
export interface SelectModeRequest {
  chat?: string | null;
  mode: string;
}
export interface SelectModelRequest {
  model: string;
}
/**
 * List of sessions.
 */
export interface SessionListResponse {
  sessions: SessionResponse[];
  total: number;
}
/**
 * A chat session.
 */
export interface SessionResponse {
  agent_type?: string;
  created_at: string;
  device?: string;
  document_ids?: string[];
  effective_model?: string | null;
  id: string;
  inference_description?: string | null;
  inference_provider?: string | null;
  inference_provider_name?: string | null;
  inference_remote?: boolean | null;
  kind?: string;
  last_run_status?: string | null;
  mail_provider?: string | null;
  message_count?: number;
  model: string;
  pinned?: boolean;
  private?: boolean;
  system_prompt?: string | null;
  title: string;
  title_is_custom?: boolean;
  unread?: boolean;
  updated_at: string;
}
/**
 * Pin or unpin a chat.
 */
export interface SessionPinRequest {
  pinned: boolean;
}
/**
 * Chats matching a search query, newest first, at most ``limit``.
 */
export interface SessionSearchResponse {
  query: string;
  results: SessionSearchResult[];
  truncated?: boolean;
}
/**
 * One chat that matches a search, with where the first hit was.
 */
export interface SessionSearchResult {
  field: "title" | "message";
  session_id: string;
  snippet: SearchSnippet;
  title: string;
}
/**
 * Current user settings.
 */
export interface SettingsResponse {
  agent_mode?: string;
  custom_model?: string | null;
  developer_coder?: "gaia" | "claude-code";
  developer_coder_claude_code_installed?: boolean;
  developer_coder_model?: string;
  developer_coder_models?: string[];
  developer_mode?: boolean;
  developer_mode_blocked_by?: "" | "model" | "harness";
  developer_mode_chat_model?: string | null;
  developer_mode_locked?: boolean;
  developer_mode_recommended_model?: string;
  developer_settings_error?: string;
  dynamic_tools?: boolean;
  dynamic_tools_locked?: boolean;
  feature_tier?: "" | "full" | "compact";
  feature_tier_locked?: boolean;
  flagship_agent?: string;
  gaiacpp_available?: boolean;
  history_compaction?: boolean;
  history_compaction_locked?: boolean;
  model_status?: ModelStatus | null;
  network_policy?: "cloud_allowed" | "local_ai_only";
  policy_notices?: PolicyNotice[];
  policy_warnings?: string[];
}
/**
 * Request to update user settings.
 */
export interface SettingsUpdateRequest {
  /**
   * Agent operating mode. One of: 'manual' (request/response only), 'goal_driven' (execute approved goals). Default: 'goal_driven'. 'autonomous' (observe, infer, and execute own goals) is not implemented yet and is rejected (#2005).
   */
  agent_mode?: string | null;
  /**
   * HuggingFace model ID to use instead of the default model. Example: huihui-ai/Huihui-Qwen3.5-35B-A3B-abliterated. Set to empty string or null to clear the override.
   */
  custom_model?: string | null;
  /**
   * Who does a developer-mode fix: gaia (GAIA on DeepSeek) or claude-code (the Claude Code CLI, `claude -p`). Choosing claude-code where the CLI is not installed is refused. Applies to the next fix. Omit the field to leave it unchanged.
   */
  developer_coder?: ("gaia" | "claude-code") | null;
  /**
   * The model GAIA fixes on when it is the coder. One of developer_coder_models in the settings response; anything else is refused. Applies to the next fix. Omit to leave it unchanged.
   */
  developer_coder_model?: string | null;
  /**
   * Developer mode: GAIA can work on its own source through its engineering skill and tools. Runs only when the chat model is a DeepSeek model served by Fireworks and the agent is gaiapy. Applies from the next message. GAIA_DEVELOPER_MODE overrides the saved value. Omit the field to leave it unchanged.
   */
  developer_mode?: boolean | null;
  /**
   * Dynamic tool loading: send the tool list in short form and full docs only as needed, to cut first-turn TTFT without breaking the prompt cache. Applies to new chats. GAIA_DYNAMIC_TOOLS overrides this at runtime when set. Omit the field to leave the persisted value unchanged.
   */
  dynamic_tools?: boolean | null;
  /**
   * Force one feature tier for every chat model: full (every tool) or compact (the small-model set). An empty string follows the model again. A developer setting: small models have not passed the evals for the tools full adds. Applies from the next message. GAIA_FEATURE_TIER overrides the saved value. Omit to leave it unchanged.
   */
  feature_tier?: ("" | "full" | "compact") | null;
  /**
   * Which program is the GAIA agent: gaiacpp (the native C++ agent, the default) or gaiapy (the full-featured Python agent). Applies from the next message. Choosing gaiacpp where it is not installed is refused. Omit the field to leave the choice unchanged.
   */
  flagship_agent?: ("gaiapy" | "gaiacpp") | null;
  /**
   * Summarize a chat's older turns into one note once they outgrow the model's context window, instead of dropping them. GAIA_HISTORY_COMPACTION overrides this when set. Omit the field to leave the saved value unchanged.
   */
  history_compaction?: boolean | null;
  /**
   * Whether GAIA may use cloud AI models. Setting local_ai_only blocks cloud models, clears saved cloud model choices, and removes cloud keys from GAIA's running Lemonade server. Omit to leave the policy unchanged.
   */
  network_policy?: ("cloud_allowed" | "local_ai_only") | null;
}
/**
 * ``skip_chat_model`` when the chat runs on a cloud provider;
 * ``gaia_lemonade`` to set up GAIA's own server instead of the user's;
 * ``acknowledge_low_disk`` to download past a too-small model drive;
 * ``keep_trying`` to wait up to two minutes out a dropped connection;
 * ``extra_models`` to pull models beside the plan's (the user ticked them);
 * ``server_only`` to start the model server and stop, so the models can be
 * chosen against it before anything downloads;
 * ``upgrade_embedded`` to replace an older embedded server artifact without
 * downloading the existing model cache again.
 */
export interface SetupRunRequest {
  acknowledge_low_disk?: boolean;
  extra_models?: string[];
  gaia_lemonade?: boolean;
  keep_trying?: boolean;
  server_only?: boolean;
  skip_chat_model?: boolean;
  upgrade_embedded?: boolean;
}
export interface SkillLinkAddRequest {
  allow_code?: boolean;
  force?: boolean;
  names?: string[] | null;
  pin: string;
  url: string;
}
export interface SkillLinkRequest {
  url: string;
}
export interface SkipModelRequest {
  model_id: string;
  skipped?: boolean;
}
export interface SpeakRequest {
  speed?: number | null;
  text: string;
  voice?: string | null;
}
/**
 * Whether the voice model is on this PC, so a first read can say it downloads.
 */
export interface SpeechModel {
  downloaded: boolean;
  size_gb?: number | null;
}
export interface SpeechSettings {
  auto: boolean;
  available?: boolean;
  max_speed?: number;
  min_speed?: number;
  speed: number;
  unavailable_reason?: string | null;
  voice: string;
  voices: Voice[];
}
export interface Voice {
  accent: string;
  gender: string;
  id: string;
  name: string;
  quality: string;
}
export interface SpeechSettingsUpdate {
  auto?: boolean | null;
  speed?: number | null;
  voice?: string | null;
}
/**
 * System readiness status.
 */
export interface SystemStatus {
  active_profile?: string;
  config_error?: string | null;
  context_size_sufficient?: boolean;
  data_dir?: string | null;
  default_model_is_cloud?: boolean;
  default_model_name?: string | null;
  default_model_size_gb?: number | null;
  detected_devices?: string[];
  disk_space_gb?: number;
  download_progress?: DownloadProgress | null;
  embedding_model_loaded?: boolean;
  expected_model_loaded?: boolean;
  gpu_name?: string | null;
  gpu_names?: string[];
  gpu_vram_gb?: number | null;
  host_os?: "windows" | "macos" | "linux";
  init_state?: string;
  init_tasks?: InitTaskInfo[];
  initialized?: boolean;
  lemonade_error?: string | null;
  lemonade_probe?: ("ok" | "down" | "timed_out" | "error") | null;
  lemonade_running?: boolean;
  lemonade_url?: string | null;
  lemonade_version?: string | null;
  memory_available_gb?: number | null;
  model_context_size?: number | null;
  model_device?: string | null;
  model_downloaded?: boolean | null;
  model_labels?: string[] | null;
  model_loaded?: string | null;
  model_size_gb?: number | null;
  probe_warnings?: string[];
  processor_name?: string | null;
  setup_error?: string | null;
  start_command?: string | null;
  start_instruction?: string | null;
  time_to_first_token?: number | null;
  tokens_per_second?: number | null;
  version?: string;
  warm_up?: WarmUpStatus | null;
}
/**
 * Whether a new chat's first turn will find its prompt already read.
 */
export interface WarmUpStatus {
  cached_tokens?: number | null;
  device?: string | null;
  elapsed_seconds?: number | null;
  error?: string | null;
  model?: string | null;
  prompt_tokens?: number | null;
  state: string;
}
/**
 * ``mode`` "gaia" or "external"; the URL and key only for "external".
 */
export interface TargetRequest {
  api_key?: string | null;
  base_url?: string | null;
  mode: string;
}
export interface TaskCreate {
  description: string;
  order_index?: number;
}
export interface TaskStatusUpdate {
  result?: string | null;
  status: string;
}
/**
 * ``level`` None returns the model to its own default.
 */
export interface ThinkingRequest {
  level?: string | null;
  model: string;
}
/**
 * Request body for the tool confirmation endpoint.
 *
 * ``always`` answers "allow" and grants this exact invocation for the rest of
 * the chat (see ``gaia.agents.base.tool_grants``); with ``everywhere`` the
 * grant is kept for every chat, across restarts, instead
 * (``gaia.ui.saved_grants``). ``confirm_id`` echoes the prompt being
 * answered, so a late click cannot approve a newer prompt.
 */
export interface ToolConfirmRequest {
  always?: boolean;
  approved: boolean;
  confirm_id?: string | null;
  everywhere?: boolean;
  session_id: string;
}
export interface UndoRequest {
  /**
   * Undo even files changed after the turn, losing those changes.
   */
  force?: boolean;
}
export interface UndoSettings {
  max_mb: number;
  retention_days: number;
}
export interface UnloadModelRequest {
  model_name: string;
}
/**
 * The model server dropped its models from memory.
 */
export interface UnloadModelResponse {
  status: string;
}
/**
 * Request to update a scheduled task.
 */
export interface UpdateScheduleRequest {
  /**
   * New status: 'paused', 'active', or 'cancelled'
   */
  status?: string | null;
}
/**
 * Request to update a session.
 */
export interface UpdateSessionRequest {
  agent_type?: string | null;
  device?: string | null;
  document_ids?: string[] | null;
  mail_provider?: string | null;
  private?: boolean | null;
  system_prompt?: string | null;
  title?: string | null;
  title_is_custom?: boolean | null;
}
export interface UsageDay {
  cloud: UsageTokens;
  date: string;
  local: UsageTokens;
}
export interface UsageTokens {
  answers: number;
  tokens_cached: number;
  tokens_in: number;
  tokens_out: number;
  tokens_reuse_unknown: number;
  uncounted: number;
}
export interface UsageModel {
  answers: number;
  first_token_seconds: number | null;
  local: boolean;
  model: string | null;
  place: string | null;
  time: UsageTimeSplit;
  tokens_cached: number;
  tokens_in: number;
  tokens_out: number;
  tokens_per_second: number | null;
  tokens_reuse_unknown: number;
  uncounted: number;
  unpriced: number;
  usd: number | null;
}
export interface UsageTimeSplit {
  answers: number;
  loading: number | null;
  model: number | null;
  other: number | null;
  tools: number | null;
}
export interface UsageReport {
  by_day: UsageDay[];
  days: number;
  models: UsageModel[];
  price_source: string;
  rate_cards: RateCard[];
  since: string;
  speed_by_day: UsageSpeedSeries[];
  totals: UsageTotals;
}
export interface UsageSpeedSeries {
  days: UsageSpeedDay[];
  model: string;
  prompt_band: "short" | "medium" | "long";
}
export interface UsageSpeedDay {
  answers: number;
  date: string;
  slower: boolean;
  tokens_per_second: number;
}
export interface UsageTotals {
  cloud: CloudUsageTokens;
  local: UsageTokens;
}
/**
 * Request body for answering a mid-run ``needs_input`` question.
 */
export interface UserInputRequest {
  request_id: string;
  session_id: string;
  value: string;
}
/**
 * A model that reads images, or null to go back to GAIA's choice.
 */
export interface VisionModelRequest {
  model_id?: string | null;
}
/**
 * Whether the desktop app's window is out of sight.
 */
export interface WindowVisibility {
  hidden: boolean;
}
/**
 * Work that quitting or unloading the model would cut short.
 */
export interface WorkInProgress {
  answers: RunningAnswer[];
  indexing: RunningIndexJob[];
  setup?: boolean;
}
export interface Gaia_Ui_Routers_Setup__DownloadModelRequest {
  acknowledge_low_disk?: boolean;
  keep_trying?: boolean;
  model_id: string;
}
export interface Gaia_Ui_Routers_System__DownloadModelRequest {
  force?: boolean;
  load_after?: boolean;
  model_name: string;
}
