/**
 * 应用模型：把 WS/HTTP 的原始帧折叠成界面状态。
 *
 * 分层原则：
 * - ``BridgeClient`` 只管连接（握手/心跳/重连），不理解业务；
 * - ``SeqLedger`` 只管 seq 记账与正文重建；
 * - 本文件是唯一把二者拼成 ``entries``（对话流）、``permissions``（审批卡）的地方，
 *   组件只读状态、只调动作，不做协议解析。
 */

import { BridgeClient, type ConnStatus } from '../bridge/client';
import { clearConnection, saveConnection, type Connection } from '../lib/connection';
import { SeqLedger } from '../lib/ledger';
import {
  ApiError,
  cancelTask as cancelTaskRequest,
  deleteCheckpoint as deleteCheckpointRequest,
  fetchCheckpoints,
  fetchFilePreview,
  fetchFiles,
  fetchGitBranches,
  fetchGitChanges,
  fetchGitCheckout,
  fetchGitCommit,
  fetchGitDiff,
  fetchGitLog,
  fetchGitRevert,
  fetchGitStage,
  fetchInbox,
  fetchProjects,
  fetchReveal,
  fetchSessionClone,
  fetchSessionDelete,
  fetchSessionExport,
  fetchSessionRename,
  fetchSessions,
  fetchTrash,
  fetchTrashCollect,
  fetchTasks,
  fetchTranscript,
  fetchUsageExport,
  fetchUsageSummary,
  fetchWorktreeAdd,
  fetchWorktreeRemove,
  fetchWorktrees,
  pairClaim,
  pairNew,
  pairStatus,
  restartRuntime,
  startTask as startTaskRequest,
  restoreCheckpoint,
  type CheckpointInfo,
  type FsEntry,
  type GitBranchesPayload,
  type GitChange,
  type GitCommitEntry,
  type GitDiff,
  type InboxPayload,
  type PairNewPayload,
  type TrashCollectResult,
  type TrashEntry,
  type TaskInfo,
  type TrashStats,
  type UsageSummary,
  type WorktreeInfo,
} from '../lib/http';
import {
  isTrashPreview,
  trashHasCandidates,
  trashRemovedCount,
} from '../lib/trash';
import type {
  HelloAck,
  ModelOption,
  ProjectInfo,
  ServerFrame,
  SessionStateFrame,
  SessionSummary,
  StreamKind,
  TokenUsage,
  TranscriptEntry,
  UiRequest,
  UiResolved,
  UsageSessionFrame,
} from '../protocol';

export interface ToolRun {
  toolCallId: string;
  name: string;
  args?: unknown;
  result?: unknown;
  error?: unknown;
  phase: 'running' | 'done' | 'error';
  updatedAt: number;
}

export interface ChatEntry {
  key: string;
  role: 'user' | 'assistant' | 'system';
  text: string;
  thinking: string;
  toolStream: string;
  tools: ToolRun[];
  streaming: boolean;
  messageId?: string;
  turnId?: string;
  notice?: 'error' | 'info';
  at: number;
  /** 用户消息的来源键（mac / pwa / cli / api / unknown） */
  origin?: string;
  /** 来源展示名（「本机」「手机」或配对设备名） */
  originLabel?: string;
  /** 单条 assistant 消息的 token 用量（usage.message） */
  usage?: TokenUsage;
  model?: string;
}

export interface PermissionState {
  request: UiRequest;
  answeredLabel?: string;
  cancelled?: boolean;
}

export interface Toast {
  kind: 'error' | 'info';
  text: string;
}

export interface PairRuntimeState {
  phase: 'idle' | 'requesting' | 'claiming' | 'waiting' | 'approved' | 'failed';
  message: string;
  pairingId?: string;
  code?: string;
  verifyCode?: string;
  newCode?: PairNewPayload;
}

/** 文件抽屉的页签：改动 / 检查点 / 并行工作树 / 历史（分支切换 + 提交历史）。 */
export type FilesTab = 'files' | 'diff' | 'checkpoints' | 'worktrees' | 'history';

export interface AppState {
  connection: Connection | null;
  status: ConnStatus;
  statusDetail: string;
  ack: HelloAck | null;
  readonly: boolean;
  connectedAt: number | null;
  projects: ProjectInfo[];
  activeProjectId: string;
  sessions: SessionSummary[];
  sessionsLoading: boolean;
  activeSessionId: string;
  entries: ChatEntry[];
  permissions: Record<string, PermissionState>;
  streamingTurnId: string | null;
  sending: boolean;
  toast: Toast | null;
  sessionsOpen: boolean;
  filesOpen: boolean;
  filesPath: string;
  files: FsEntry[];
  filesLoading: boolean;
  filesError: string | null;
  filePreview: { path: string; text: string; mime: string; size: number; truncated: boolean } | null;
  changes: GitChange[];
  changesLoading: boolean;
  changesError: string | null;
  diff: GitDiff | null;
  diffPath: string;
  diffLoading: boolean;
  /** 文件页签：改动 / 检查点 / 并行工作树都挂在同一个抽屉里 */
  filesTab: FilesTab;
  /** 轮次检查点（每轮 prompt 前的 git 快照） */
  checkpoints: CheckpointInfo[];
  checkpointsLoading: boolean;
  checkpointsError: string | null;
  /**
   * 检查点回退被未提交改动挡住时待确认的冲突。
   *
   * 服务端回 409 `GIT_WORKTREE_DIRTY` 表示「需要你确认覆盖」，不是失败：把它落成
   * 一份待确认状态，界面据此出「覆盖并恢复 / 取消」，确认后带 `force` 重发。
   */
  restoreConflict: RestoreConflict | null;
  /** 并行工作树（各自登记为独立项目） */
  worktrees: WorktreeInfo[];
  worktreesLoading: boolean;
  worktreesError: string | null;
  /** 当前分支与本地分支列表（/api/git/branches） */
  branches: GitBranchesPayload | null;
  branchesLoading: boolean;
  branchesError: string | null;
  /** 提交历史（/api/git/log） */
  gitLog: GitCommitEntry[];
  gitLogLoading: boolean;
  gitLogError: string | null;
  /** 用量汇总面板（今日 / 最近 N 天 / 缓存命中率 / 导出） */
  usageOpen: boolean;
  usageDays: number;
  usage: UsageSummary | null;
  usageLoading: boolean;
  usageError: string | null;
  /** 会话回收站（`_trash`：只读 + 预览清理 + 真删） */
  trashOpen: boolean;
  trashItems: TrashEntry[];
  trashStats: TrashStats | null;
  trashLoading: boolean;
  trashError: string | null;
  /** 最近一次「预览清理」（dryRun=true）的结果：真删按钮的解锁凭据 */
  trashPreview: TrashCollectResult | null;
  /** 最近一次真删的结果（重置预览 / 切项目 / 刷新列表时清空） */
  trashLastCollect: TrashCollectResult | null;
  trashInFlight: boolean;
  pair: PairRuntimeState;
  /** 运行态快照（模型 / 思考等级 / Plan 模式） */
  sessionState: SessionStateFrame | null;
  /** 可选模型清单（get_available_models） */
  availableModels: ModelOption[];
  /** 任务级 Plan 模式：本轮只出计划、不改文件 */
  planMode: boolean;
  /** 会话级累计用量与上下文占用（usage.session） */
  sessionUsage: UsageSessionFrame | null;
  /** 上一轮出错/崩溃后可一键重试 */
  canRetryLastTurn: boolean;
  /** 变更操作进行中的标签（防重复点击） */
  changesAction: string | null;
  /** 会话搜索关键词 */
  searchKeyword: string;
  /** 跨会话收件箱：待审批权限 + 崩溃 runtime（手机端也能看到并重启） */
  inbox: InboxPayload | null;
  /** 后台任务面板（B5 扩展契约；仅 hello.ack.capabilities.backgroundTasks=true 时显示入口） */
  tasksOpen: boolean;
  tasks: TaskInfo[];
  tasksLoading: boolean;
  tasksError: string | null;
  tasksInFlight: boolean;
}

const initialState: AppState = {
  connection: null,
  status: 'idle',
  statusDetail: '',
  ack: null,
  readonly: false,
  connectedAt: null,
  projects: [],
  activeProjectId: '',
  sessions: [],
  sessionsLoading: false,
  activeSessionId: '',
  entries: [],
  permissions: {},
  streamingTurnId: null,
  sending: false,
  toast: null,
  sessionsOpen: false,
  filesOpen: false,
  filesPath: '',
  files: [],
  filesLoading: false,
  filesError: null,
  filePreview: null,
  changes: [],
  changesLoading: false,
  changesError: null,
  diff: null,
  diffPath: '',
  diffLoading: false,
  filesTab: 'files',
  checkpoints: [],
  checkpointsLoading: false,
  checkpointsError: null,
  restoreConflict: null,
  worktrees: [],
  worktreesLoading: false,
  worktreesError: null,
  branches: null,
  branchesLoading: false,
  branchesError: null,
  gitLog: [],
  gitLogLoading: false,
  gitLogError: null,
  usageOpen: false,
  usageDays: 30,
  usage: null,
  usageLoading: false,
  usageError: null,
  trashOpen: false,
  trashItems: [],
  trashStats: null,
  trashLoading: false,
  trashError: null,
  trashPreview: null,
  trashLastCollect: null,
  trashInFlight: false,
  pair: { phase: 'idle', message: '' },
  sessionState: null,
  availableModels: [],
  planMode: false,
  sessionUsage: null,
  canRetryLastTurn: false,
  changesAction: null,
  searchKeyword: '',
  inbox: null,
  tasksOpen: false,
  tasks: [],
  tasksLoading: false,
  tasksError: null,
  tasksInFlight: false,
};

const STREAM_KINDS: StreamKind[] = ['text', 'thinking', 'tool'];

function asStreamKind(value: unknown): StreamKind {
  return STREAM_KINDS.includes(value as StreamKind) ? (value as StreamKind) : 'text';
}

function describeError(error: unknown): string {
  if (error instanceof ApiError) return `${error.message}（${error.code}）`;
  if (error instanceof Error) return error.message;
  return String(error);
}

/** 检查点回退冲突的详情（服务端 409 `GIT_WORKTREE_DIRTY` 的 details）。 */
export interface RestoreConflict {
  checkpointId: string;
  commit?: string;
  count: number;
  paths: string[];
}

/**
 * 把 409 的 details 归一成待确认冲突。
 *
 * details 缺字段时以入参 checkpointId 与 paths 长度兜底，保证界面永远能显示出
 * 「哪份检查点 / 会有几个文件被覆盖」，不会因服务端少给一个键就弹出空白确认框。
 */
export function describeRestoreConflict(checkpointId: string, details: unknown): RestoreConflict {
  const raw = (details ?? {}) as Record<string, unknown>;
  const paths = Array.isArray(raw.paths) ? raw.paths.map((item) => String(item)) : [];
  const count = typeof raw.count === 'number' && Number.isFinite(raw.count) ? raw.count : paths.length;
  const serverId = typeof raw.checkpointId === 'string' && raw.checkpointId ? raw.checkpointId : checkpointId;
  return {
    checkpointId: serverId,
    commit: typeof raw.commit === 'string' ? raw.commit : undefined,
    count,
    paths,
  };
}

let entrySeq = 0;

function nextKey(prefix: string): string {
  entrySeq += 1;
  return `${prefix}-${entrySeq}`;
}

function textFromContent(content: unknown): { text: string; tools: { toolCallId: string; name: string; args?: unknown; result?: unknown }[] } {
  if (typeof content === 'string') return { text: content, tools: [] };
  if (!Array.isArray(content)) return { text: '', tools: [] };
  let text = '';
  const tools: { toolCallId: string; name: string; args?: unknown; result?: unknown }[] = [];
  for (const raw of content) {
    const part = raw as Record<string, unknown>;
    if (!part || typeof part !== 'object') continue;
    const type = String(part.type ?? '');
    if (type === 'text' && typeof part.text === 'string') {
      text += part.text;
    } else if (type === 'toolCall' || type === 'tool_call') {
      tools.push({
        toolCallId: String(part.id ?? part.toolCallId ?? nextKey('call')),
        name: String(part.name ?? 'tool'),
        args: part.args ?? part.arguments,
      });
    } else if (type === 'toolResult' || type === 'tool_result') {
      const id = String(part.toolCallId ?? part.id ?? '');
      const existing = tools.find((item) => item.toolCallId === id);
      if (existing) existing.result = part.result ?? part.content;
    } else if (typeof part.text === 'string') {
      text += part.text;
    }
  }
  return { text, tools };
}

export function transcriptToEntries(messages: TranscriptEntry[]): ChatEntry[] {
  const entries: ChatEntry[] = [];
  for (const message of messages) {
    if (!message || typeof message !== 'object') continue;
    const type = String(message.type ?? '');
    if (type === 'unparsed') {
      entries.push({
        key: nextKey('unparsed'),
        role: 'system',
        text: `无法解析的转录行：${String(message.raw ?? '').slice(0, 200)}`,
        thinking: '',
        toolStream: '',
        tools: [],
        streaming: false,
        notice: 'info',
        at: Date.now(),
      });
      continue;
    }
    const role = String(message.role ?? '');
    if (role !== 'user' && role !== 'assistant') continue;
    const { text, tools } = textFromContent(message.content);
    entries.push({
      key: nextKey(role),
      role,
      text,
      thinking: '',
      toolStream: '',
      tools: tools.map((tool) => ({
        toolCallId: tool.toolCallId,
        name: tool.name,
        args: tool.args,
        result: tool.result,
        phase: 'done' as const,
        updatedAt: Date.now(),
      })),
      streaming: false,
      at: typeof message.createdAt === 'number' ? message.createdAt * 1000 : Date.now(),
    });
  }
  return entries;
}

/**
 * Plan 开关乐观更新的回滚判定。
 *
 * 返回要回滚到的值；不该回滚时返回 null。抽成纯函数是为了单测能直接覆盖
 * 「别的请求出错不误回滚」这条，而不必起 WebSocket。
 */
export function planModeRollbackTarget(
  pending: { value: boolean; requestId: string } | null,
  replyTo: string | undefined,
): boolean | null {
  if (!pending || !replyTo || replyTo !== pending.requestId) return null;
  return !pending.value;
}

export class AppModel {
  private state: AppState = initialState;
  private readonly listeners = new Set<() => void>();
  private client: BridgeClient | null = null;
  private ledger = new SeqLedger();
  private turnMessageId = new Map<string, string>();
  private pairTimer: number | null = null;
  /** 最近一次发出的 prompt：出错/崩溃后「重试本轮」直接重发。 */
  private lastPromptText: string | null = null;
  /** lastPromptText 属于哪个项目：切项目后必须作废，否则会把 A 项目的输入重发进 B 项目。 */
  private lastPromptProjectId: string | null = null;
  /** 会话列表请求序号：慢网络下旧请求后返回会覆盖新关键词的结果，只接受最新一次。 */
  private sessionsRequestSeq = 0;
  /**
   * 乐观更新过的 planMode：服务端回 error 时要按它回滚开关。
   *
   * 必须和**这一条**请求绑定（requestId）而不是「最近一次乐观更新」：runtime 没启动时
   * 服务端只回 result 不广播 session.state，旧实现里 pendingPlanMode 会一直挂着，
   * 之后任意一条无关 error（比如别的 set_* 或 prompt 失败）都会把开关莫名回滚。
   */
  private pendingPlanMode: { value: boolean; requestId: string; timer: ReturnType<typeof setTimeout> } | null = null;
  /** 本轮出错的 turn.ended 已经通知过：紧随其后的 pi.exit 不再重复通知一次。 */
  private turnErrorNotified = false;

  /** 当前项目是否还有可重试的上一轮输入（跨项目一律不算）。 */
  private hasRetryablePrompt(): boolean {
    if (!this.lastPromptText) return false;
    return this.lastPromptProjectId === this.state.activeProjectId;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): AppState => this.state;

  private patch(partial: Partial<AppState>): void {
    this.state = { ...this.state, ...partial };
    for (const listener of this.listeners) listener();
  }

  // ---- 连接 -----------------------------------------------------------
  connect(connection: Connection): void {
    const normalized: Connection = {
      baseUrl: connection.baseUrl,
      token: connection.token,
      deviceName: connection.deviceName || 'PiMac PWA',
    };
    saveConnection(normalized);
    this.closeClient();
    this.ledger = new SeqLedger();
    this.turnMessageId.clear();
    this.patch({
      ...initialState,
      connection: normalized,
      status: 'connecting',
      pair: { phase: 'idle', message: '' },
    });
    const client = new BridgeClient(normalized, {
      onFrame: (frame) => this.handleFrame(frame),
      onStatus: (status, detail) => {
        this.patch({
          status,
          statusDetail: detail ?? '',
          connectedAt: status === 'connected' ? Date.now() : this.state.connectedAt,
        });
        if (status === 'reconnecting') {
          this.patch({ sending: false });
        }
      },
      lastSeq: () => this.ledger.lastSeqMap(),
      projectId: () => this.state.activeProjectId || undefined,
      turnId: () => this.state.streamingTurnId ?? undefined,
    });
    this.client = client;
    client.start();
  }

  disconnect(): void {
    this.closeClient();
    clearConnection();
    this.ledger.reset();
    this.patch({ ...initialState, status: 'idle', pair: { phase: 'idle', message: '' } });
  }

  private closeClient(): void {
    if (this.client) {
      this.client.stop();
      this.client = null;
    }
    if (this.pairTimer !== null) {
      window.clearInterval(this.pairTimer);
      this.pairTimer = null;
    }
  }

  retry(): void {
    if (!this.state.connection) return;
    this.client?.restart() ?? this.connect(this.state.connection);
  }

  dismissToast(): void {
    this.patch({ toast: null });
  }

  private toast(kind: Toast['kind'], text: string): void {
    this.patch({ toast: { kind, text } });
  }

  // ---- 帧处理 ---------------------------------------------------------
  /**
   * 把一帧服务端消息投进状态机。
   *
   * 生产路径由 ``BridgeClient.onFrame`` 调用；这里开一个显式入口给单测与协议重放用，
   * 否则「崩溃只通知一次」「Plan 开关按请求回滚」这类跨帧行为只能靠起真 WebSocket 验。
   */
  ingestFrame(frame: ServerFrame): void {
    this.handleFrame(frame);
  }

  private handleFrame(frame: ServerFrame): void {
    switch (frame.type) {
      case 'hello.ack': {
        const ack = frame as HelloAck;
        this.patch({ ack, readonly: ack.mode === 'readonly' });
        void this.bootstrap();
        return;
      }
      case 'stream.delta': {
        const delta = frame as Extract<ServerFrame, { type: 'stream.delta' }>;
        this.ledger.accept(delta.messageId, delta.seq, delta.text, asStreamKind(delta.kind));
        this.turnMessageId.set(delta.turnId, delta.messageId);
        this.applyStream(delta.messageId, delta.turnId);
        return;
      }
      case 'stream.resend': {
        const resend = frame as Extract<ServerFrame, { type: 'stream.resend' }>;
        this.ledger.acceptMany(
          resend.messageId,
          resend.deltas.map((item) => ({ seq: item.seq, text: item.text, kind: asStreamKind(item.kind) })),
        );
        this.turnMessageId.set(resend.turnId, resend.messageId);
        this.applyStream(resend.messageId, resend.turnId);
        if (resend.truncated) {
          // 服务端 ring 已淘汰缺口之前的片段：正文开头不可补齐，明确告知而不是静默残缺
          console.warn(
            `[pimac] 补发不完整：messageId=${resend.messageId} fromSeq=${resend.fromSeq}（服务端已淘汰更早片段）`,
          );
        }
        return;
      }
      case 'message.user': {
        this.applyIncomingUserMessage(frame as Extract<ServerFrame, { type: 'message.user' }>);
        return;
      }
      case 'turn.started': {
        const started = frame as Extract<ServerFrame, { type: 'turn.started' }>;
        this.patch({ streamingTurnId: started.turnId, sending: true, canRetryLastTurn: false });
        // turn.started 可能晚于首个 stream.delta 到达（服务端先回 result 再推事件）：
        // 此时本轮已有 assistant 条目，只标流式状态，不再新建占位条目（否则多出一条空气泡）。
        const existing = this.state.entries.some(
          (entry) => entry.role === 'assistant' && entry.turnId === started.turnId,
        );
        if (existing) {
          this.patch({
            entries: this.state.entries.map((entry) =>
              entry.role === 'assistant' && entry.turnId === started.turnId ? { ...entry, streaming: true } : entry,
            ),
          });
          return;
        }
        this.upsertAssistant(`turn-${started.turnId}`, (entry) => ({ ...entry, streaming: true }), started.turnId);
        return;
      }
      case 'turn.ended': {
        const ended = frame as Extract<ServerFrame, { type: 'turn.ended' }>;
        this.patch({
          streamingTurnId: this.state.streamingTurnId === ended.turnId ? null : this.state.streamingTurnId,
          sending: false,
        });
        this.patch({
          entries: this.state.entries.map((entry) =>
            entry.turnId === ended.turnId ? { ...entry, streaming: false } : entry,
          ),
        });
        if (ended.status === 'error') {
          this.patch({ canRetryLastTurn: this.hasRetryablePrompt() });
          this.toast('error', ended.error?.message ? `本轮出错：${ended.error.message}` : '本轮出错');
          this.notify('PiMac 本轮出错', ended.error?.message ?? '请回到窗口查看');
          // 崩溃时服务端先发 turn.ended 再发 pi.exit，标记一下避免连弹两条通知。
          this.turnErrorNotified = true;
          // 崩溃会把该项目 runtime 推进收件箱，立刻刷新，别等下次 bootstrap。
          void this.refreshInbox();
        } else if (ended.status === 'done') {
          this.patch({ canRetryLastTurn: false });
          this.turnErrorNotified = false;
          const preview = [...this.state.entries].reverse().find((entry) => entry.role === 'assistant')?.text ?? '';
          this.notify('PiMac 回复完成', preview.trim().slice(0, 160) || '本轮已完成');
        }
        void this.refreshSessions();
        return;
      }
      case 'usage.message': {
        const report = frame as Extract<ServerFrame, { type: 'usage.message' }>;
        if (!report.messageId || !report.usage) return;
        const entries = this.state.entries.map((entry) => {
          if (entry.messageId === report.messageId) {
            return { ...entry, usage: report.usage, model: report.model || entry.model };
          }
          if (
            entry.role === 'assistant' &&
            report.turnId !== undefined &&
            entry.turnId === report.turnId &&
            (!entry.messageId || entry.messageId === `turn-${report.turnId}`)
          ) {
            return { ...entry, usage: report.usage, model: report.model || entry.model };
          }
          return entry;
        });
        this.patch({ entries });
        return;
      }
      case 'usage.session': {
        this.patch({ sessionUsage: frame as UsageSessionFrame });
        return;
      }
      case 'session.state': {
        const state = frame as SessionStateFrame;
        // 服务端已回真值，之前的乐观更新不再需要回滚。
        if (this.pendingPlanMode) {
          clearTimeout(this.pendingPlanMode.timer);
          this.pendingPlanMode = null;
        }
        this.patch({
          sessionState: state,
          planMode: state.planMode ?? this.state.planMode,
        });
        return;
      }
      case 'ui.request': {
        const request = frame as UiRequest;
        const permissions = { ...this.state.permissions };
        if (!permissions[request.permissionId]) {
          permissions[request.permissionId] = { request };
          this.patch({ permissions });
          this.notify('PiMac 需要你确认', request.payload?.title ?? '有一条待确认的请求');
        }
        return;
      }
      case 'ui.resolved': {
        // 服务端对同一 permissionId 只投递一次 ui.request；作答/关闭/超时都以终态通知，
        // 这里只更新卡片状态，不新增卡片。
        const resolved = frame as UiResolved;
        this.resolvePermission(resolved);
        return;
      }
      case 'event': {
        this.handleEvent(frame as Extract<ServerFrame, { type: 'event' }>);
        return;
      }
      case 'result': {
        const result = frame as Extract<ServerFrame, { type: 'result' }>;
        if (result.permissionId && result.action === 'ui.response') {
          this.markPermissionAnswered(result.permissionId);
        }
        if (result.action === 'switch_session' || result.action === 'new_session') {
          this.patch({ sending: false });
        }
        if (result.action === 'get_available_models') {
          const raw = (result.result as { models?: unknown } | undefined)?.models;
          if (Array.isArray(raw)) {
            const models: ModelOption[] = [];
            for (const item of raw) {
              const obj = item as Record<string, unknown>;
              const id = String(obj?.id ?? '');
              if (!id) continue;
              models.push({ id, provider: String(obj?.provider ?? ''), name: String(obj?.name ?? '') });
            }
            this.patch({ availableModels: models });
          }
        }
        return;
      }
      case 'error': {
        const error = frame as Extract<ServerFrame, { type: 'error' }>;
        this.toast('error', `${error.error?.message ?? '服务端返回错误'}（${error.error?.code ?? 'UNKNOWN'}）`);
        // Plan 开关是乐观更新的：服务端拒绝（只读 / 非法 projectId 等）时回滚，
        // 不能让界面显示「已打开」而服务端根本没接受。
        // 只有**这条请求自己的**错误才回滚（见 planModeRollbackTarget）。
        const rollback = planModeRollbackTarget(this.pendingPlanMode, (frame as { replyTo?: string }).replyTo);
        if (rollback !== null) {
          this.patch({ planMode: rollback });
          if (this.pendingPlanMode) clearTimeout(this.pendingPlanMode.timer);
          this.pendingPlanMode = null;
        }
        this.patch({ sending: false });
        return;
      }
      case 'session.list': {
        const list = frame as Extract<ServerFrame, { type: 'session.list' }>;
        this.patch({ sessions: list.sessions ?? [] });
        return;
      }
      case 'messages.result': {
        const result = frame as Extract<ServerFrame, { type: 'messages.result' }>;
        this.patch({ entries: transcriptToEntries(result.messages ?? []), sending: false });
        return;
      }
      default:
        return;
    }
  }

  /**
   * 采纳服务端广播的用户消息：手机端发来的那条要显示出来，
   * 本机自己发的则用服务端 messageId 接管本地回显（同一句话不能出现两遍）。
   */
  private applyIncomingUserMessage(frame: Extract<ServerFrame, { type: 'message.user' }>): void {
    const text = (frame.text ?? '').trim();
    if (!text) return;
    const origin = frame.origin ?? 'unknown';
    const originLabel = (frame.originLabel ?? '').trim() || undefined;
    const entries = [...this.state.entries];

    const sameId = frame.messageId
      ? entries.findIndex((entry) => entry.messageId && entry.messageId === frame.messageId)
      : -1;
    if (sameId >= 0) {
      // 断线重放同一条：只刷新正文，不新增
      entries[sameId] = { ...entries[sameId], text, origin, originLabel };
      this.patch({ entries });
      return;
    }

    if (origin === 'pwa') {
      for (let index = entries.length - 1; index >= 0; index -= 1) {
        const entry = entries[index];
        if (entry.role === 'user' && !entry.messageId && entry.text === text) {
          entries[index] = {
            ...entry,
            messageId: frame.messageId ?? entry.messageId,
            turnId: frame.turnId ?? entry.turnId,
            origin,
            originLabel,
          };
          this.patch({ entries });
          return;
        }
      }
    }

    entries.push({
      key: nextKey('user-remote'),
      role: 'user',
      text,
      thinking: '',
      toolStream: '',
      tools: [],
      streaming: false,
      messageId: frame.messageId ?? undefined,
      turnId: frame.turnId ?? undefined,
      origin,
      originLabel,
      at: frame.at ?? Date.now(),
    });
    this.patch({ entries });
  }

  private handleEvent(frame: Extract<ServerFrame, { type: 'event' }>): void {
    const payload = (frame.payload ?? {}) as Record<string, unknown>;
    if (frame.event === 'tool_execution_start' || frame.event === 'tool_execution_update' || frame.event === 'tool_execution_end') {
      const toolCallId = String(payload.toolCallId ?? '');
      if (!toolCallId) return;
      const phase = frame.event === 'tool_execution_end' ? (payload.error ? 'error' : 'done') : 'running';
      const messageId = frame.turnId ? this.turnMessageId.get(frame.turnId) : undefined;
      const target = messageId ?? this.lastAssistantMessageId();
      const apply = (entry: ChatEntry): ChatEntry => {
        const tools = [...entry.tools];
        const index = tools.findIndex((tool) => tool.toolCallId === toolCallId);
        const next: ToolRun = {
          toolCallId,
          name: String(payload.name ?? tools[index]?.name ?? 'tool'),
          args: payload.args ?? tools[index]?.args,
          result: payload.result ?? tools[index]?.result,
          error: payload.error ?? tools[index]?.error,
          phase: phase as ToolRun['phase'],
          updatedAt: Date.now(),
        };
        if (index >= 0) tools[index] = next;
        else tools.push(next);
        return { ...entry, tools };
      };
      if (target) {
        this.upsertAssistant(target, apply, frame.turnId ?? undefined);
      } else {
        const entry: ChatEntry = {
          key: nextKey('tool'),
          role: 'assistant',
          text: '',
          thinking: '',
          toolStream: '',
          tools: [],
          streaming: true,
          at: Date.now(),
          turnId: frame.turnId ?? undefined,
        };
        this.patch({ entries: [...this.state.entries, apply(entry)] });
      }
      return;
    }
    if (frame.event === 'checkpoint.created' || frame.event === 'checkpoint.deleted') {
      // 检查点集合变了：另一台设备（Mac/手机）打点或删除之后，本端列表必须跟上，
      // 否则会留一条点开即 404 的幽灵快照。
      if (frame.projectId && frame.projectId !== this.state.activeProjectId) return;
      void this.loadCheckpoints();
      return;
    }
    if (frame.event === 'checkpoint.restored') {
      // 回退改写的是工作树本体：改动列表、检查点列表都要重拉。本端发起的回退自己在
      // runChangesAction 里已经刷过，这里只补刷新、不重复弹提示。
      if (frame.projectId && frame.projectId !== this.state.activeProjectId) return;
      const local = this.state.changesAction === '恢复检查点';
      void this.refreshAfterExternalRestore(local);
      return;
    }
    if (frame.event === 'plan.violation') {
      // Plan 模式只是 prompt 前缀，模型想改照样能改：轮次结束后服务端会拿工作树
      // 与开轮基线做差集，有增量就在这里如实报出来，别让用户以为工作树没被动过。
      if (frame.projectId && frame.projectId !== this.state.activeProjectId) return;
      const count = typeof payload.count === 'number' ? payload.count : 0;
      const paths = Array.isArray(payload.paths) ? payload.paths.map((item) => String(item)) : [];
      const sample = paths.slice(0, 3).join('、');
      const suffix = paths.length > 3 ? ` 等 ${count} 个文件` : '';
      this.toast(
        'error',
        sample
          ? `计划模式本轮改动了工作树：${sample}${suffix}。回退可用上一轮检查点。`
          : `计划模式本轮改动了 ${count} 个文件。回退可用上一轮检查点。`,
      );
      void this.loadChanges();
      return;
    }
    if (frame.event === 'task.updated') {
      // 后台任务状态变化（启动 / 取消 / 结束）：面板开着就重拉列表，避免显示过期的「运行中」。
      if (!this.state.tasksOpen) return;
      void this.loadTasks();
      return;
    }
    if (frame.event === 'ui.unsupported') {
      this.toast('error', '服务端不支持这种交互类型，已忽略一条扩展请求。');
      return;
    }
    if (frame.event === 'pi.exit') {
      const code = payload.code;
      const message = code !== undefined && code !== null
        ? `pi 进程意外退出（code=${String(code)}），本轮已中断。`
        : 'pi 进程意外退出，本轮已中断。';
      this.patch({
        sending: false,
        streamingTurnId: null,
        canRetryLastTurn: this.hasRetryablePrompt(),
        entries: this.state.entries.map((entry) => (entry.streaming ? { ...entry, streaming: false } : entry)),
      });
      this.toast('error', message);
      // 崩溃时 turn.ended 已经通知过一次；这里只补「空闲态 pi 自己退出」的通知。
      if (!this.turnErrorNotified) this.notify('PiMac 进程崩溃', message);
      this.turnErrorNotified = false;
      // 崩溃后 runtime 状态变 crashed，收件箱角标要立刻跟上。
      void this.refreshInbox();
      return;
    }
  }

  /** 浏览器通知（仅页面不可见且用户已授权时发送）。 */
  private notify(title: string, body: string): void {
    if (typeof Notification === 'undefined') return;
    if (Notification.permission !== 'granted') return;
    if (typeof document !== 'undefined' && !document.hidden) return;
    // 移动端（iOS Safari、Android Chrome）不支持用构造函数直接发通知，必须走
    // ServiceWorkerRegistration.showNotification；否则 new Notification() 会抛
    // TypeError（经典 JSC）或被静默忽略（部分 WebView）。
    const serviceWorker = typeof navigator !== 'undefined' ? navigator.serviceWorker : undefined;
    if (serviceWorker && typeof serviceWorker.getRegistration === 'function') {
      void serviceWorker
        .getRegistration()
        .then((registration) => {
          if (registration) {
            // showNotification 也可能 reject（权限被收回、平台不支持等），
            // 不 catch 会留下未处理的 Promise rejection；失败则回退构造函数。
            void registration
              .showNotification(title, { body, tag: 'pimac-turn' })
              .catch(() => {
                this.notifyViaConstructor(title, body);
              });
            return;
          }
          this.notifyViaConstructor(title, body);
        })
        .catch(() => {
          this.notifyViaConstructor(title, body);
        });
      return;
    }
    this.notifyViaConstructor(title, body);
  }

  /** 桌面浏览器回退路径：ServiceWorker 不可用时用构造函数发通知。 */
  private notifyViaConstructor(title: string, body: string): void {
    try {
      new Notification(title, { body });
    } catch {
      // 不支持的环境直接忽略，不打断会话
    }
  }

  /** 申请浏览器通知权限（设置/首次连接时由界面触发）。 */
  requestNotifications(): void {
    if (typeof Notification === 'undefined') return;
    if (Notification.permission !== 'default') return;
    try {
      void Notification.requestPermission();
    } catch {
      // 忽略不支持的环境
    }
  }

  private lastAssistantMessageId(): string | undefined {
    for (let index = this.state.entries.length - 1; index >= 0; index -= 1) {
      const entry = this.state.entries[index];
      if (entry.role === 'assistant' && entry.messageId) return entry.messageId;
      if (entry.role === 'assistant' && entry.turnId) return `turn-${entry.turnId}`;
    }
    return undefined;
  }

  private applyStream(messageId: string, turnId: string): void {
    const rendered = this.ledger.render(messageId);
    this.upsertAssistant(
      messageId,
      (entry) => ({
        ...entry,
        text: rendered.text,
        thinking: rendered.thinking,
        toolStream: rendered.tool,
        streaming: this.state.streamingTurnId === turnId || this.state.streamingTurnId === null,
        turnId,
      }),
      turnId,
    );
  }

  private upsertAssistant(messageId: string, update: (entry: ChatEntry) => ChatEntry, turnId?: string): void {
    // 先按服务端 messageId 精确匹配；再匹配本轮「占位条目」——turn.started 先到时会建一条
    // messageId 为 turn-<turnId> 的空 assistant 条目，等真实 messageId 的首个 delta 到达时必须
    // 就地接管，否则会多出一条空气泡。注意只接管占位条目，同一轮里第二条真实 message 仍独立成条。
    const placeholderId = turnId ? `turn-${turnId}` : undefined;
    const index = this.state.entries.findIndex((entry) => {
      if (entry.messageId === messageId) return true;
      if (entry.role !== 'assistant' || turnId === undefined || entry.turnId !== turnId) return false;
      return !entry.messageId || entry.messageId === placeholderId;
    });
    if (index >= 0) {
      const entries = [...this.state.entries];
      entries[index] = update({ ...entries[index], messageId });
      this.patch({ entries });
      return;
    }
    const base: ChatEntry = {
      key: nextKey('assistant'),
      role: 'assistant',
      text: '',
      thinking: '',
      toolStream: '',
      tools: [],
      streaming: true,
      messageId,
      turnId,
      at: Date.now(),
    };
    this.patch({ entries: [...this.state.entries, update(base)] });
  }

  private markPermissionAnswered(permissionId: string): void {
    const permissions = { ...this.state.permissions };
    const current = permissions[permissionId];
    if (!current) return;
    permissions[permissionId] = { ...current, answeredLabel: current.answeredLabel ?? '已提交' };
    this.patch({ permissions });
  }

  /** 终态回写：已回答保留标签，关闭/超时给出原因（卡片置灰保留现场，不再可作答）。 */
  private resolvePermission(resolved: UiResolved): void {
    const current = this.state.permissions[resolved.permissionId];
    if (!current) return;
    const permissions = { ...this.state.permissions };
    const reason =
      resolved.status === 'expired'
        ? '已超时，未作答'
        : resolved.closedReason
          ? `已关闭：${resolved.closedReason}`
          : '已关闭';
    permissions[resolved.permissionId] = {
      ...current,
      answeredLabel: current.answeredLabel ?? (resolved.status === 'answered' ? '已提交' : reason),
    };
    this.patch({ permissions });
  }

  // ---- 启动流程 -------------------------------------------------------
  private async bootstrap(): Promise<void> {
    if (!this.state.connection) return;
    const connection = this.state.connection;
    try {
      const projects = await fetchProjects(connection);
      const activeProjectId = this.state.activeProjectId || projects[0]?.projectId || '';
      this.patch({ projects, activeProjectId });
    } catch (error) {
      this.toast('error', `读取项目失败：${describeError(error)}`);
    }
    await this.refreshSessions();
    this.refreshState();
    void this.refreshInbox();
  }

  /** 跨会话收件箱：待审批权限 + 崩溃 runtime（手机端也要能看到有没有事要处理）。 */
  async refreshInbox(): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    try {
      const inbox = await fetchInbox(connection);
      this.patch({ inbox });
    } catch {
      // 收件箱是增强信息，失败不打断主流程
    }
  }

  /** 重启崩溃的 runtime（GAP-4）：手机端也能把它救回来，不用发一条消息。 */
  async restartRuntime(projectId: string): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    try {
      const runtime = await restartRuntime(connection, projectId);
      const label = runtime.name ?? projectId;
      this.toast('info', runtime.state === 'ready' ? `已重启 ${label}` : `已发起重启 ${label}`);
      await this.refreshInbox();
    } catch (error) {
      this.toast('error', `重启失败：${describeError(error)}`);
    }
  }

  async refreshSessions(): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    // 搜索框有 250ms 防抖，但请求本身没有先后保证：慢网络下先发出的旧关键词
    // 可能后返回并覆盖新关键词的结果。用单调递增序号只接受最新一次响应。
    const seq = (this.sessionsRequestSeq += 1);
    this.patch({ sessionsLoading: true });
    try {
      const keyword = this.state.searchKeyword.trim();
      const sessions = await fetchSessions(connection, keyword || undefined);
      if (seq !== this.sessionsRequestSeq) return;
      let activeSessionId = this.state.activeSessionId;
      // 列表接口可能暂时为空（例如服务端刚重启、或磁盘布局尚未被识别）。
      // 这时绝不能把当前会话置空：turn.ended 会触发本方法，流式刚结束就把
      // activeSessionId 清掉会让界面看起来「会话突然消失」，且之后无法续接。
      if (!activeSessionId && sessions.length > 0) {
        activeSessionId = sessions[0].sessionId;
      }
      this.patch({ sessions, sessionsLoading: false, activeSessionId });
      if (activeSessionId && this.state.entries.length === 0) {
        await this.loadTranscript(activeSessionId);
      }
    } catch (error) {
      if (seq !== this.sessionsRequestSeq) return;
      this.patch({ sessionsLoading: false });
      this.toast('error', `读取会话失败：${describeError(error)}`);
    }
  }

  async loadTranscript(sessionId: string): Promise<void> {
    const connection = this.state.connection;
    if (!connection || !sessionId) return;
    try {
      const messages = await fetchTranscript(connection, sessionId);
      this.patch({ entries: transcriptToEntries(messages) });
    } catch (error) {
      this.toast('error', `读取转录失败：${describeError(error)}`);
    }
  }

  async selectSession(sessionId: string): Promise<void> {
    if (!sessionId) return;
    this.ledger = new SeqLedger();
    this.turnMessageId.clear();
    this.patch({
      activeSessionId: sessionId,
      entries: [],
      permissions: {},
      sessionsOpen: false,
      sessionUsage: null,
      sessionState: null,
      canRetryLastTurn: false,
    });
    const projectId = this.state.activeProjectId;
    if (this.client && projectId) {
      this.client.send({ type: 'switch_session', projectId, sessionId });
    }
    await this.loadTranscript(sessionId);
    this.refreshState();
  }

  async newSession(): Promise<void> {
    const projectId = this.state.activeProjectId;
    if (!projectId || !this.client) {
      this.toast('error', '尚未登记项目，无法新建会话。');
      return;
    }
    this.ledger = new SeqLedger();
    this.turnMessageId.clear();
    this.patch({
      entries: [],
      activeSessionId: '',
      permissions: {},
      sessionsOpen: false,
      sessionUsage: null,
      sessionState: null,
      canRetryLastTurn: false,
    });
    this.client.send({ type: 'new_session', projectId });
    this.refreshState();
  }

  async selectProject(projectId: string): Promise<void> {
    if (!projectId || projectId === this.state.activeProjectId) return;
    this.ledger = new SeqLedger();
    this.turnMessageId.clear();
    // 上一轮的 prompt 属于旧项目，切项目后作废，禁止「重试本轮」跨项目重发。
    this.lastPromptText = null;
    this.lastPromptProjectId = null;
    this.patch({
      activeProjectId: projectId,
      entries: [],
      permissions: {},
      sessions: [],
      activeSessionId: '',
      files: [],
      filesPath: '',
      changes: [],
      diff: null,
      sessionUsage: null,
      sessionState: null,
      availableModels: [],
      planMode: false,
      canRetryLastTurn: false,
      searchKeyword: '',
    });
    await this.refreshSessions();
    this.refreshState();
  }

  // ---- 运行态：模型 / 思考等级 / Plan 模式 -----------------------------

  refreshState(): void {
    const projectId = this.state.activeProjectId;
    if (!projectId || !this.client) return;
    this.client.send({ type: 'get_state', projectId });
    this.client.send({ type: 'get_available_models', projectId });
  }

  selectModel(provider: string, modelId: string): boolean {
    const projectId = this.state.activeProjectId;
    if (!projectId || !this.client) return false;
    if (this.state.readonly) {
      this.toast('error', '当前为只读模式，服务端拒绝执行类请求。');
      return false;
    }
    const sent = this.client.send({ type: 'set_model', projectId, provider, modelId });
    if (!sent) this.toast('error', '连接已断开，模型切换未发出。');
    return sent;
  }

  setThinkingLevel(level: string): boolean {
    const projectId = this.state.activeProjectId;
    if (!projectId || !this.client) return false;
    if (this.state.readonly) {
      this.toast('error', '当前为只读模式，服务端拒绝执行类请求。');
      return false;
    }
    const sent = this.client.send({ type: 'set_thinking_level', projectId, level });
    if (!sent) this.toast('error', '连接已断开，思考等级未发出。');
    return sent;
  }

  setPlanMode(enabled: boolean): boolean {
    const projectId = this.state.activeProjectId;
    if (!projectId || !this.client) return false;
    if (this.state.readonly) {
      this.toast('error', '当前为只读模式，服务端拒绝执行类请求。');
      return false;
    }
    const requestId = `setPlanMode-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
    const sent = this.client.send({ type: 'set_plan_mode', projectId, enabled, id: requestId });
    if (sent) {
      // 乐观更新：开关立刻响应。服务端拒绝时只回 error 帧，所以要记下期望值与
      // 这条请求的 id，收到 replyTo 匹配的 error 再回滚，避免开关一直显示成
      // 「已打开」而服务端其实没开，也避免别的请求的错误把它误回滚。
      if (this.pendingPlanMode) clearTimeout(this.pendingPlanMode.timer);
      // 3 秒兜底：runtime 未启动时服务端不广播 session.state，不能一直挂着。
      const timer = setTimeout(() => {
        if (this.pendingPlanMode?.requestId === requestId) this.pendingPlanMode = null;
      }, 3000);
      this.pendingPlanMode = { value: enabled, requestId, timer };
      this.patch({ planMode: enabled });
    }
    return sent;
  }

  retryLastTurn(): boolean {
    if (!this.hasRetryablePrompt() || !this.lastPromptText) {
      this.patch({ canRetryLastTurn: false });
      this.toast('error', '没有可重试的上一轮输入。');
      return false;
    }
    this.patch({ canRetryLastTurn: false });
    return this.sendPrompt(this.lastPromptText);
  }

  compactSession(): void {
    const projectId = this.state.activeProjectId;
    if (!projectId || !this.client) return;
    if (this.state.readonly) {
      this.toast('error', '当前为只读模式，服务端拒绝执行类请求。');
      return;
    }
    if (this.client.send({ type: 'compact', projectId })) {
      this.toast('info', '已请求压缩上下文');
    } else {
      this.toast('error', '连接已断开，压缩请求未发出。');
    }
  }

  async searchSessions(keyword: string): Promise<void> {
    if (keyword === this.state.searchKeyword) return;
    this.patch({ searchKeyword: keyword });
    await this.refreshSessions();
  }

  // ---- 对话动作 -------------------------------------------------------
  sendPrompt(text: string): boolean {
    const trimmed = text.trim();
    if (!trimmed) return false;
    const projectId = this.state.activeProjectId;
    if (!projectId) {
      this.toast('error', '尚未登记项目：请先在 Mac 端登记项目。');
      return false;
    }
    if (!this.client) {
      this.toast('error', '尚未连接 PiCore。');
      return false;
    }
    if (this.state.readonly) {
      this.toast('error', '当前为只读模式，服务端拒绝执行类请求。');
      return false;
    }
    const entry: ChatEntry = {
      key: nextKey('user'),
      role: 'user',
      text: trimmed,
      thinking: '',
      toolStream: '',
      tools: [],
      streaming: false,
      at: Date.now(),
    };
    // 运行中发送 = steer 追加指令（不打断当前轮）；空闲时才开新 turn。
    if (this.state.streamingTurnId) {
      this.patch({ entries: [...this.state.entries, entry], sending: true });
      const sent = this.client.send({ type: 'steer', projectId, text: trimmed });
      if (!sent) {
        // 撤掉本地回显：不能留下「界面显示已发送、pi 其实没收到」的假象。
        this.patch({ entries: this.state.entries.filter((item) => item.key !== entry.key), sending: false });
        this.toast('error', '连接已断开，追加指令未发出。');
      }
      return sent;
    }
    this.lastPromptText = trimmed;
    this.lastPromptProjectId = projectId;
    this.patch({ entries: [...this.state.entries, entry], sending: true, canRetryLastTurn: false });
    const sent = this.client.send({
      type: 'prompt',
      projectId,
      text: trimmed,
      sessionId: this.state.activeSessionId || null,
    });
    if (!sent) {
      // 撤掉本地回显并把「重试本轮」点亮：保留 lastPromptText，用户可一键重发。
      this.patch({
        entries: this.state.entries.filter((item) => item.key !== entry.key),
        sending: false,
        canRetryLastTurn: this.hasRetryablePrompt(),
      });
      this.toast('error', '连接已断开，消息未发出。');
    }
    return sent;
  }

  abort(): void {
    const projectId = this.state.activeProjectId;
    if (!this.client || !projectId) return;
    this.client.send({ type: 'abort', projectId });
  }

  answerPermission(permissionId: string, value: unknown, label: string, cancelled = false): void {
    const permission = this.state.permissions[permissionId];
    if (!permission) return;
    const projectId = permission.request.projectId || this.state.activeProjectId;
    const sent = this.client?.send({
      type: 'ui.response',
      projectId: projectId || null,
      permissionId,
      value,
      cancelled,
    });
    if (!sent) {
      this.toast('error', '连接已断开，应答未发出。');
      return;
    }
    const permissions = { ...this.state.permissions };
    permissions[permissionId] = { request: permission.request, answeredLabel: label, cancelled };
    this.patch({ permissions });
  }

  // ---- 文件与 Diff ----------------------------------------------------
  openFiles(): void {
    this.patch({ filesOpen: true, filesTab: 'files', filePreview: null });
    void this.loadFiles('');
    void this.loadChanges();
    void this.loadBranches();
  }

  closeFiles(): void {
    this.patch({ filesOpen: false, filePreview: null, diff: null, restoreConflict: null });
  }

  setFilesTab(tab: FilesTab): void {
    this.patch({ filesTab: tab, restoreConflict: null });
    if (tab === 'diff' && this.state.changes.length === 0) void this.loadChanges();
    if (tab === 'checkpoints') void this.loadCheckpoints();
    if (tab === 'worktrees') void this.loadWorktrees();
    if (tab === 'history') {
      void this.loadBranches();
      void this.loadGitLog();
    }
  }

  async loadFiles(path: string): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) {
      this.patch({ filesError: '尚未登记项目，无法浏览文件。' });
      return;
    }
    this.patch({ filesLoading: true, filesError: null });
    try {
      const listing = await fetchFiles(connection, projectId, path);
      this.patch({ files: listing.entries, filesPath: listing.path, filesLoading: false });
    } catch (error) {
      this.patch({ filesLoading: false, filesError: describeError(error) });
    }
  }

  async openFile(path: string): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    this.patch({ filesError: null });
    try {
      const preview = await fetchFilePreview(connection, projectId, path);
      this.patch({ filePreview: { path, ...preview } });
    } catch (error) {
      this.patch({ filesError: `读取文件失败：${describeError(error)}` });
    }
  }

  closePreview(): void {
    this.patch({ filePreview: null });
  }

  async loadChanges(): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    this.patch({ changesLoading: true, changesError: null });
    try {
      const changes = await fetchGitChanges(connection, projectId);
      this.patch({ changes, changesLoading: false });
    } catch (error) {
      this.patch({ changesLoading: false });
      if (error instanceof ApiError && error.code === 'GIT_NOT_REPO') {
        this.patch({ changes: [], diff: null, changesError: '该项目不是 git 仓库，Diff 不可用。' });
      } else {
        this.patch({ changesError: describeError(error) });
      }
    }
  }

  async loadDiff(path: string): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    this.patch({ diffLoading: true, diffPath: path, diff: null });
    try {
      const diff = await fetchGitDiff(connection, projectId, path);
      this.patch({ diff, diffLoading: false });
    } catch (error) {
      this.patch({ diffLoading: false });
      this.patch({ changesError: describeError(error) });
    }
  }

  // ---- 变更操作（暂存 / 提交 / 还原 / 打开）----------------------------

  private async runChangesAction(label: string, body: () => Promise<void>): Promise<boolean> {
    if (this.state.changesAction) return false;
    this.patch({ changesAction: label });
    try {
      await body();
      return true;
    } catch (error) {
      this.toast('error', `${label}失败：${describeError(error)}`);
      return false;
    } finally {
      this.patch({ changesAction: null });
    }
  }

  async stageAll(): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    const ok = await this.runChangesAction('暂存', async () => {
      const changes = await fetchGitStage(connection, projectId);
      this.patch({ changes });
    });
    if (ok) this.toast('info', '已暂存全部改动');
  }

  async commitChanges(message: string): Promise<boolean> {
    const trimmed = message.trim();
    if (!trimmed) {
      this.toast('error', '提交说明不能为空。');
      return false;
    }
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return false;
    const ok = await this.runChangesAction('提交', async () => {
      const result = await fetchGitCommit(connection, projectId, trimmed);
      this.patch({ changes: result.changes?.files ?? [], diff: null, diffPath: '' });
    });
    if (ok) this.toast('info', '已提交改动');
    return ok;
  }

  async revertChange(path: string): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    const ok = await this.runChangesAction('还原', async () => {
      await fetchGitRevert(connection, projectId, path);
      this.patch({ diff: null, diffPath: '' });
      const changes = await fetchGitChanges(connection, projectId);
      this.patch({ changes });
    });
    if (ok) this.toast('info', `已还原 ${path}`);
  }

  async revealChange(path: string, open = false): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    await this.runChangesAction('打开文件', async () => {
      await fetchReveal(connection, projectId, path, open);
    });
  }

  // ---- 轮次检查点（手机端补齐）-----------------------------------------

  async loadCheckpoints(): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    this.patch({ checkpointsLoading: true, checkpointsError: null });
    try {
      const checkpoints = await fetchCheckpoints(connection, projectId);
      this.patch({ checkpoints, checkpointsLoading: false });
    } catch (error) {
      this.patch({ checkpointsLoading: false });
      if (error instanceof ApiError && error.code === 'GIT_NOT_REPO') {
        this.patch({ checkpoints: [], checkpointsError: '该项目不是 git 仓库，检查点不可用。' });
      } else {
        this.patch({ checkpointsError: describeError(error) });
      }
    }
  }

  /**
   * 恢复到某个检查点。
   *
   * 工作区有已跟踪文件的未提交改动时服务端会回 409，这属于「需要用户确认覆盖」，
   * 落成 `restoreConflict` 交给界面出确认，而不是直接当成失败弹 toast。
   */
  async restoreToCheckpoint(checkpointId: string, force = false): Promise<boolean> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return false;
    let leftover = 0;
    const ok = await this.runChangesAction('恢复检查点', async () => {
      try {
        const restored = await restoreCheckpoint(connection, projectId, checkpointId, force);
        leftover = restored.untrackedCount ?? 0;
      } catch (error) {
        if (!force && error instanceof ApiError && error.code === 'GIT_WORKTREE_DIRTY') {
          this.patch({ restoreConflict: describeRestoreConflict(checkpointId, error.details) });
          return;
        }
        throw error;
      }
      this.patch({ restoreConflict: null, diff: null, diffPath: '' });
      const changes = await fetchGitChanges(connection, projectId);
      this.patch({ changes });
      await this.loadCheckpoints();
    });
    if (ok && !this.state.restoreConflict) {
      // 未跟踪文件不在检查点里，回退不会删它们：不说清楚，用户会以为工作树已经
      // 完全回到那一刻，回头提交时把这些残留文件一并带了进去。
      this.toast(
        'info',
        leftover > 0
          ? `已恢复到该检查点，另有 ${leftover} 个未跟踪文件仍在工作区（回退不会删除它们）`
          : '已恢复到该检查点',
      );
    }
    return ok;
  }

  /** 用户确认「覆盖未提交改动并恢复」。 */
  async confirmRestoreOverwrite(): Promise<boolean> {
    const pending = this.state.restoreConflict;
    if (!pending) return false;
    const ok = await this.restoreToCheckpoint(pending.checkpointId, true);
    if (ok) this.patch({ restoreConflict: null });
    return ok;
  }

  dismissRestoreConflict(): void {
    this.patch({ restoreConflict: null });
  }

  /**
   * 删除单个检查点。
   *
   * 只删服务端的 ref（`update-ref -d`），不动工作树、索引与分支历史；删除后重拉
   * 列表，避免界面留着一条已经点不动的「幽灵快照」。
   */
  async deleteCheckpoint(checkpointId: string): Promise<boolean> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return false;
    const ok = await this.runChangesAction('删除检查点', async () => {
      await deleteCheckpointRequest(connection, projectId, checkpointId);
      await this.loadCheckpoints();
    });
    if (ok) this.toast('info', '已删除该检查点');
    return ok;
  }

  /**
   * 其他设备回退了工作树之后，把本端界面拉到真实状态。
   *
   * `local` 为真表示这轮回退是本端发起的（`runChangesAction` 已经刷过改动与列表），
   * 这里只做幂等补刷，避免同一次回退弹两遍提示。
   */
  private async refreshAfterExternalRestore(local: boolean): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    try {
      const [changes] = await Promise.all([
        fetchGitChanges(connection, projectId),
        this.loadCheckpoints(),
      ]);
      this.patch({ changes, diff: null, diffPath: '', restoreConflict: null });
    } catch (error) {
      this.toast('error', `刷新改动失败：${describeError(error)}`);
      return;
    }
    if (!local) this.toast('info', '工作树已被其他设备回退到检查点，已刷新改动列表。');
  }

  // ---- 并行工作树（手机端补齐）-----------------------------------------

  async loadWorktrees(): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    this.patch({ worktreesLoading: true, worktreesError: null });
    try {
      const worktrees = await fetchWorktrees(connection, projectId);
      this.patch({ worktrees, worktreesLoading: false });
    } catch (error) {
      this.patch({ worktreesLoading: false });
      if (error instanceof ApiError && error.code === 'GIT_NOT_REPO') {
        this.patch({ worktrees: [], worktreesError: '该项目不是 git 仓库，工作树不可用。' });
      } else {
        this.patch({ worktreesError: describeError(error) });
      }
    }
  }

  async addWorktree(branch: string, path?: string): Promise<boolean> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    const name = branch.trim();
    if (!connection || !projectId) return false;
    if (!name) {
      this.toast('error', '分支名不能为空。');
      return false;
    }
    const ok = await this.runChangesAction('新建工作树', async () => {
      const result = await fetchWorktreeAdd(connection, projectId, name, path);
      const worktrees = result.worktrees ?? (await fetchWorktrees(connection, projectId));
      this.patch({ worktrees });
      if (result.project?.projectId) {
        const projects = await fetchProjects(connection);
        this.patch({ projects });
      }
    });
    if (ok) this.toast('info', `已新建工作树 ${name}`);
    return ok;
  }

  async removeWorktree(path: string): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId || !path) return;
    const ok = await this.runChangesAction('移除工作树', async () => {
      await fetchWorktreeRemove(connection, projectId, path);
      const worktrees = await fetchWorktrees(connection, projectId);
      this.patch({ worktrees });
    });
    if (ok) this.toast('info', `已移除工作树 ${path}`);
  }

  // ---- 会话操作（手机端补齐）-------------------------------------------

  async renameSession(sessionId: string, name: string): Promise<void> {
    const connection = this.state.connection;
    const trimmed = name.trim();
    if (!connection || !trimmed) return;
    try {
      await fetchSessionRename(connection, sessionId, trimmed);
      await this.refreshSessions();
      this.toast('info', `已重命名为「${trimmed}」`);
    } catch (error) {
      this.toast('error', `重命名失败：${describeError(error)}`);
    }
  }

  async exportSession(sessionId: string): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    try {
      const result = await fetchSessionExport(connection, sessionId);
      this.toast('info', result.path ? `已导出：${result.path}` : '已导出会话 HTML');
    } catch (error) {
      this.toast('error', `导出失败：${describeError(error)}`);
    }
  }

  async cloneSession(sessionId: string): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    try {
      const result = await fetchSessionClone(connection, sessionId);
      await this.refreshSessions();
      if (result.sessionId) await this.selectSession(result.sessionId);
      this.toast('info', '已克隆出新会话');
    } catch (error) {
      this.toast('error', `克隆失败：${describeError(error)}`);
    }
  }

  async deleteSession(sessionId: string): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    try {
      await fetchSessionDelete(connection, sessionId);
      await this.refreshSessions();
      this.toast('info', '已移入回收站');
    } catch (error) {
      this.toast('error', `删除失败：${describeError(error)}`);
    }
  }

  // ---- 配对 -----------------------------------------------------------
  async requestPairCode(baseUrl: string): Promise<void> {
    this.patch({ pair: { phase: 'requesting', message: '正在申请配对码…' } });
    try {
      const payload = await pairNew({ baseUrl, token: '', deviceName: this.state.connection?.deviceName ?? 'PiMac PWA' });
      this.patch({
        pair: {
          phase: 'idle',
          message: '已在 Mac 端生成配对码，请在 Mac 上确认 4 位校验码。',
          pairingId: payload.pairingId,
          newCode: payload,
        },
      });
    } catch (error) {
      this.patch({ pair: { phase: 'failed', message: `申请配对码失败：${describeError(error)}（/api/pair/new 仅本机可调用）` } });
    }
  }

  async claimPairCode(baseUrl: string, code: string, deviceName: string): Promise<void> {
    this.patch({ pair: { phase: 'claiming', message: '正在提交配对码…' } });
    try {
      const claim = await pairClaim(baseUrl, code, deviceName);
      this.patch({
        pair: {
          phase: 'waiting',
          message: `已提交，请在 Mac 上核对校验码 ${claim.verifyCode} 并批准。`,
          pairingId: claim.pairingId,
          code,
          verifyCode: claim.verifyCode,
        },
      });
      this.pollPairStatus(baseUrl, claim.pairingId, deviceName);
    } catch (error) {
      this.patch({ pair: { phase: 'failed', message: `配对失败：${describeError(error)}` } });
    }
  }

  private pollPairStatus(baseUrl: string, pairingId: string, deviceName: string): void {
    if (this.pairTimer !== null) window.clearInterval(this.pairTimer);
    let elapsed = 0;
    this.pairTimer = window.setInterval(() => {
      elapsed += 1500;
      void (async () => {
        try {
          const status = await pairStatus(baseUrl, pairingId);
          if (status.token) {
            if (this.pairTimer !== null) window.clearInterval(this.pairTimer);
            this.pairTimer = null;
            this.patch({ pair: { ...this.state.pair, phase: 'approved', message: '已获得 token，正在连接…' } });
            this.connect({ baseUrl, token: status.token, deviceName });
            return;
          }
          if (status.state === 'denied' || status.state === 'expired' || status.state === 'closed') {
            if (this.pairTimer !== null) window.clearInterval(this.pairTimer);
            this.pairTimer = null;
            this.patch({ pair: { phase: 'failed', message: `配对未通过（状态：${status.state}）` } });
          }
        } catch (error) {
          if (elapsed > 20_000) {
            if (this.pairTimer !== null) window.clearInterval(this.pairTimer);
            this.pairTimer = null;
            this.patch({ pair: { phase: 'failed', message: `查询配对状态失败：${describeError(error)}` } });
          }
        }
      })();
    }, 1500);
  }

  clearPairState(): void {
    if (this.pairTimer !== null) {
      window.clearInterval(this.pairTimer);
      this.pairTimer = null;
    }
    this.patch({ pair: { phase: 'idle', message: '' } });
  }


  // ---- 分支切换与提交历史 ----------------------------------------------

  async loadBranches(): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    this.patch({ branchesLoading: true, branchesError: null });
    try {
      const branches = await fetchGitBranches(connection, projectId);
      this.patch({ branches, branchesLoading: false });
    } catch (error) {
      this.patch({ branchesLoading: false });
      if (error instanceof ApiError && error.code === 'GIT_NOT_REPO') {
        this.patch({ branches: null, branchesError: '该项目不是 git 仓库，分支与历史不可用。' });
      } else {
        this.patch({ branchesError: describeError(error) });
      }
    }
  }

  async loadGitLog(): Promise<void> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    if (!connection || !projectId) return;
    this.patch({ gitLogLoading: true, gitLogError: null });
    try {
      const payload = await fetchGitLog(connection, projectId);
      this.patch({
        gitLog: payload.commits,
        gitLogLoading: false,
        branches: this.state.branches
          ? {
              ...this.state.branches,
              current: payload.current,
              detached: payload.detached,
              head: payload.head,
            }
          : this.state.branches,
      });
    } catch (error) {
      this.patch({ gitLogLoading: false });
      if (error instanceof ApiError && error.code === 'GIT_NOT_REPO') {
        this.patch({ gitLog: [], gitLogError: '该项目不是 git 仓库，分支与历史不可用。' });
      } else {
        this.patch({ gitLogError: describeError(error) });
      }
    }
  }

  /**
   * 切换分支（``create=true`` 新建并切换）。
   *
   * 工作区有未提交改动时服务端回 409 ``GIT_WORKTREE_DIRTY``：这不是失败重试，
   * 而是必须先让用户提交/还原，所以单独给一句能指导下一步的提示，不重试。
   */
  async checkoutBranch(branch: string, create = false): Promise<boolean> {
    const connection = this.state.connection;
    const projectId = this.state.activeProjectId;
    const name = branch.trim();
    if (!connection || !projectId) return false;
    if (!name) {
      this.toast('error', '分支名不能为空。');
      return false;
    }
    if (this.state.readonly) {
      this.toast('error', '只读模式下不能切换分支。');
      return false;
    }
    let refused = false;
    const ok = await this.runChangesAction(create ? '新建分支' : '切换分支', async () => {
      try {
        const payload = await fetchGitCheckout(connection, projectId, name, create);
        this.patch({ branches: payload, branchesError: null, diff: null, diffPath: '' });
      } catch (error) {
        if (error instanceof ApiError && error.code === 'GIT_WORKTREE_DIRTY') {
          refused = true;
          const count = Number((error.details as { count?: number } | undefined)?.count ?? 0);
          this.patch({ branchesError: '工作区有未提交改动，已拒绝切换分支；请先提交或还原。' });
          this.toast(
            'error',
            count > 0
              ? `工作区有 ${count} 处未提交改动，先提交或还原再切换分支。`
              : '工作区有未提交改动，先提交或还原再切换分支。',
          );
          return;
        }
        throw error;
      }
      await Promise.all([this.loadChanges(), this.loadGitLog()]);
    });
    const switched = ok && !refused;
    if (switched) this.toast('info', create ? `已新建并切换到 ${name}` : `已切换到 ${name}`);
    return switched;
  }

  // ---- 用量汇总面板 ----------------------------------------------------

  openUsage(): void {
    this.patch({ usageOpen: true });
    void this.loadUsage();
  }

  closeUsage(): void {
    this.patch({ usageOpen: false });
  }

  setUsageDays(days: number): void {
    this.patch({ usageDays: days });
    void this.loadUsage();
  }

  async loadUsage(): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    this.patch({ usageLoading: true, usageError: null });
    try {
      const usage = await fetchUsageSummary(connection, this.state.usageDays);
      this.patch({ usage, usageLoading: false });
    } catch (error) {
      this.patch({ usageLoading: false, usageError: describeError(error) });
    }
  }

  /** 导出用量（CSV / JSON）：带 Authorization 拉 blob，再用临时 <a> 触发下载。 */
  async exportUsage(format: 'csv' | 'json'): Promise<boolean> {
    const connection = this.state.connection;
    if (!connection) return false;
    try {
      const { url, filename } = await fetchUsageExport(connection, format, this.state.usageDays);
      if (typeof document !== 'undefined') {
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
      }
      if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
      this.toast('info', `已导出 ${filename}`);
      return true;
    } catch (error) {
      this.toast('error', `导出失败：${describeError(error)}`);
      return false;
    }
  }

  // ---- 会话回收站（`_trash`：只读 + 预览清理 + 二次确认真删） ---------------

  openTrash(): void {
    this.patch({ trashOpen: true, trashPreview: null, trashLastCollect: null, trashError: null });
    void this.loadTrash();
  }

  closeTrash(): void {
    this.patch({ trashOpen: false });
  }

  /** 读回收站条目与统计；最新放入的排前面（与 macOS 一致）。 */
  async loadTrash(): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    this.patch({ trashLoading: true, trashError: null });
    try {
      const payload = await fetchTrash(connection);
      const items = [...(payload.items ?? [])].sort((a, b) => (b.updatedAt ?? 0) - (a.updatedAt ?? 0));
      this.patch({
        trashItems: items,
        trashStats: payload.stats ?? null,
        trashLoading: false,
        trashPreview: null,
      });
    } catch (error) {
      this.patch({ trashLoading: false, trashError: describeError(error) });
    }
  }

  /** 预览清理（dryRun=true）：只算「会删掉哪些」，磁盘无变化；成功后解锁确认清理。 */
  async previewTrashCollect(): Promise<boolean> {
    const connection = this.state.connection;
    if (!connection) return false;
    if (this.state.readonly) {
      this.toast('error', '只读模式下不能清理回收站。');
      return false;
    }
    this.patch({ trashInFlight: true, trashError: null, trashLastCollect: null });
    try {
      const result = await fetchTrashCollect(connection, { dryRun: true });
      this.patch({
        trashInFlight: false,
        trashPreview: result,
        trashStats: result.stats ?? this.state.trashStats,
      });
      return true;
    } catch (error) {
      const message = describeError(error);
      this.patch({ trashInFlight: false, trashError: message, trashPreview: null });
      this.toast('error', `预览清理失败：${message}`);
      return false;
    }
  }

  /** 真删（dryRun=false）：必须先有带可删条目的预览结果，否则不发请求。 */
  async collectTrash(): Promise<boolean> {
    const connection = this.state.connection;
    if (!connection) return false;
    if (this.state.readonly) {
      this.toast('error', '只读模式下不能清理回收站。');
      return false;
    }
    const preview = this.state.trashPreview;
    if (!preview || !trashHasCandidates(preview)) {
      this.toast('error', '先做一次预览清理，确认要删的条目。');
      return false;
    }
    this.patch({ trashInFlight: true, trashError: null, trashLastCollect: null });
    try {
      const result = await fetchTrashCollect(connection, { dryRun: false });
      this.patch({
        trashInFlight: false,
        trashLastCollect: result,
        trashPreview: null,
        trashStats: result.stats ?? this.state.trashStats,
      });
      await this.loadTrash();
      const removed = trashRemovedCount(result);
      this.toast('info', isTrashPreview(result) ? '已提交清理请求' : `已清理 ${removed} 条回收站条目`);
      return true;
    } catch (error) {
      const message = describeError(error);
      this.patch({ trashInFlight: false, trashError: message });
      this.toast('error', `清理失败：${message}`);
      return false;
    }
  }

  // ---- 后台任务（B5 扩展契约）------------------------------------------

  /** 服务端是否声明后台任务能力；未声明时入口不显示（B5「仅在探测到扩展时出现」）。 */
  hasBackgroundTasks(): boolean {
    return Boolean(this.state.ack?.capabilities?.backgroundTasks);
  }

  openTasks(): void {
    if (!this.hasBackgroundTasks()) {
      this.toast('error', '服务端未声明后台任务能力，入口不可用。');
      return;
    }
    this.patch({ tasksOpen: true, tasksError: null });
    void this.loadTasks();
  }

  closeTasks(): void {
    this.patch({ tasksOpen: false });
  }

  async loadTasks(): Promise<void> {
    const connection = this.state.connection;
    if (!connection) return;
    this.patch({ tasksLoading: true, tasksError: null });
    try {
      const tasks = await fetchTasks(connection);
      this.patch({ tasks, tasksLoading: false });
    } catch (error) {
      this.patch({ tasksLoading: false, tasksError: describeError(error) });
    }
  }

  async startBackgroundTask(title: string, argv: string[]): Promise<boolean> {
    const connection = this.state.connection;
    if (!connection) return false;
    if (this.state.readonly) {
      this.toast('error', '只读模式下不能启动后台任务。');
      return false;
    }
    if (!this.hasBackgroundTasks()) {
      this.toast('error', '服务端未声明后台任务能力。');
      return false;
    }
    const projectId = this.state.activeProjectId || this.state.projects[0]?.projectId || '';
    if (!projectId) {
      this.toast('error', '先打开一个项目再启动后台任务。');
      return false;
    }
    if (argv.length === 0) {
      this.toast('error', '命令不能为空。');
      return false;
    }
    this.patch({ tasksInFlight: true, tasksError: null });
    try {
      const task = await startTaskRequest(connection, {
        projectId,
        title: title.trim() || undefined,
        argv,
      });
      this.patch({ tasksInFlight: false });
      this.toast('info', `已启动后台任务：${task.title}`);
      await this.loadTasks();
      return true;
    } catch (error) {
      const message = describeError(error);
      this.patch({ tasksInFlight: false, tasksError: message });
      this.toast('error', `启动失败：${message}`);
      return false;
    }
  }

  async cancelBackgroundTask(taskId: string): Promise<boolean> {
    const connection = this.state.connection;
    if (!connection) return false;
    if (this.state.readonly) {
      this.toast('error', '只读模式下不能取消后台任务。');
      return false;
    }
    this.patch({ tasksInFlight: true, tasksError: null });
    try {
      await cancelTaskRequest(connection, taskId);
      this.patch({ tasksInFlight: false });
      this.toast('info', '已请求取消后台任务');
      await this.loadTasks();
      return true;
    } catch (error) {
      const message = describeError(error);
      this.patch({ tasksInFlight: false, tasksError: message });
      this.toast('error', `取消失败：${message}`);
      return false;
    }
  }

  openSessions(open: boolean): void {
    this.patch({ sessionsOpen: open });
  }
}

export const appModel = new AppModel();

// 只读调试入口：e2e / 手动排查时可从控制台读取当前状态，不参与业务逻辑。
if (typeof window !== 'undefined') {
  (window as unknown as { pimac?: unknown }).pimac = {
    state: () => appModel.getSnapshot(),
    entries: () =>
      appModel.getSnapshot().entries.map((entry) => ({
        key: entry.key,
        role: entry.role,
        messageId: entry.messageId,
        turnId: entry.turnId,
        streaming: entry.streaming,
        textLength: entry.text.length,
        tools: entry.tools.length,
      })),
  };
}
