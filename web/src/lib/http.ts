/**
 * HTTP 侧接口（读路径 + 配对）：所有请求都带 token，错误统一抛 ``ApiError``。
 *
 * 与 WS 的分工：读多写少的东西（会话列表、转录、文件、git diff）走 HTTP，
 * 执行类与实时流走 WS —— 避免把一次性查询也塞进长连接的消息队列。
 */

import { httpUrl, type Connection } from './connection';
import type { ProjectInfo, SessionSummary, TranscriptEntry } from '../protocol';
import type { UsageSummary } from './usage';
import type { TrashCollectResult, TrashPayload } from './trash';
import type { TaskInfo } from './tasks';

export type { UsageDayRow, UsageModelRow, UsageSummary, UsageTotals } from './usage';
export type { TrashCollectResult, TrashEntry, TrashLimits, TrashPayload, TrashStats } from './trash';
export type { TaskInfo, TaskStatus } from './tasks';

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details?: unknown;

  constructor(message: string, code: string, status: number, details?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

function authHeaders(connection: Connection): Record<string, string> {
  return connection.token
    ? { Authorization: `Bearer ${connection.token}`, 'X-PiMac-Token': connection.token }
    : {};
}

async function readError(response: Response): Promise<ApiError> {
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    try {
      body = await response.text();
    } catch {
      body = null;
    }
  }
  const error = (body as { error?: { code?: string; message?: string; details?: unknown } } | null)?.error;
  if (error && typeof error === 'object') {
    return new ApiError(
      String(error.message ?? '请求失败'),
      String(error.code ?? `HTTP_${response.status}`),
      response.status,
      error.details,
    );
  }
  return new ApiError(`请求失败：HTTP ${response.status}`, `HTTP_${response.status}`, response.status, body);
}

async function requestJson<T>(
  connection: Connection,
  path: string,
  init: { method?: string; params?: Record<string, string | number | boolean | undefined>; body?: unknown } = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json', ...authHeaders(connection) };
  if (init.body !== undefined) headers['Content-Type'] = 'application/json';
  let response: Response;
  try {
    response = await fetch(httpUrl(connection.baseUrl, path, init.params), {
      method: init.method ?? 'GET',
      headers,
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
      cache: 'no-store',
      credentials: 'omit',
    });
  } catch (error) {
    throw new ApiError(
      `无法连接 ${connection.baseUrl}：${(error as Error).message}`,
      'NETWORK_ERROR',
      0,
    );
  }
  if (!response.ok) throw await readError(response);
  return (await response.json()) as T;
}

export interface HealthPayload {
  ok?: boolean;
  serverVersion?: string;
  protocolVersion?: string;
  mode?: string;
  readonly?: boolean;
  piVersion?: string | null;
  [key: string]: unknown;
}

export async function fetchHealth(connection: Connection): Promise<HealthPayload> {
  return requestJson<HealthPayload>(connection, '/api/health');
}

export async function fetchStatus(connection: Connection): Promise<Record<string, unknown>> {
  return requestJson<Record<string, unknown>>(connection, '/api/status');
}

export async function fetchProjects(connection: Connection): Promise<ProjectInfo[]> {
  const payload = await requestJson<{ items?: ProjectInfo[] }>(connection, '/api/projects');
  return (payload.items ?? []).map((item) => ({
    projectId: item.projectId,
    name: item.name ?? item.projectId,
    path: item.path,
  }));
}

export async function fetchSessions(connection: Connection, keyword?: string): Promise<SessionSummary[]> {
  const payload = await requestJson<{ items?: SessionSummary[] }>(connection, '/api/sessions', {
    params: keyword ? { keyword } : undefined,
  });
  return payload.items ?? [];
}

export async function fetchTranscript(connection: Connection, sessionId: string): Promise<TranscriptEntry[]> {
  const payload = await requestJson<{ messages?: TranscriptEntry[] }>(
    connection,
    `/api/sessions/${encodeURIComponent(sessionId)}`,
  );
  return payload.messages ?? [];
}

export interface FsEntry {
  name: string;
  path: string;
  type: 'file' | 'directory';
  size?: number;
  modifiedAt?: number;
}

export async function fetchFiles(connection: Connection, projectId: string, path = ''): Promise<{ path: string; entries: FsEntry[] }> {
  const payload = await requestJson<{ path?: string; entries?: FsEntry[] }>(connection, '/api/fs/list', {
    params: { projectId, path },
  });
  return { path: payload.path ?? path, entries: payload.entries ?? [] };
}

export interface FileTextPayload {
  text: string;
  mime: string;
  size: number;
  truncated: boolean;
}

const TEXTUAL_MIME = /^(text\/|application\/(json|javascript|typescript|xml|x-sh))/i;
const MAX_PREVIEW_BYTES = 512 * 1024;

export async function fetchFilePreview(connection: Connection, projectId: string, path: string): Promise<FileTextPayload> {
  const response = await fetch(
    httpUrl(connection.baseUrl, '/api/fs/file', { projectId, path }),
    { headers: authHeaders(connection), cache: 'no-store', credentials: 'omit' },
  );
  if (!response.ok) throw await readError(response);
  const mime = response.headers.get('Content-Type') ?? 'application/octet-stream';
  const buffer = await response.arrayBuffer();
  if (!TEXTUAL_MIME.test(mime)) {
    return { text: '', mime, size: buffer.byteLength, truncated: false };
  }
  const truncated = buffer.byteLength > MAX_PREVIEW_BYTES;
  const slice = truncated ? buffer.slice(0, MAX_PREVIEW_BYTES) : buffer;
  return {
    text: new TextDecoder('utf-8', { fatal: false }).decode(slice),
    mime,
    size: buffer.byteLength,
    truncated,
  };
}

export async function fetchFileBlobUrl(connection: Connection, projectId: string, path: string): Promise<string> {
  const response = await fetch(
    httpUrl(connection.baseUrl, '/api/fs/file', { projectId, path }),
    { headers: authHeaders(connection), cache: 'no-store', credentials: 'omit' },
  );
  if (!response.ok) throw await readError(response);
  return URL.createObjectURL(await response.blob());
}

export interface GitChange {
  path: string;
  status: string;
  originalPath?: string;
  additions?: number;
  deletions?: number;
  directory?: string;
}

export async function fetchGitChanges(connection: Connection, projectId: string): Promise<GitChange[]> {
  const payload = await requestJson<{ files?: GitChange[] }>(connection, '/api/git/changes', { params: { projectId } });
  return payload.files ?? [];
}

export interface GitDiff {
  path: string;
  staged: boolean;
  truncated: boolean;
  lineCount: number;
  diff: string;
}

export async function fetchGitDiff(connection: Connection, projectId: string, path?: string): Promise<GitDiff> {
  return requestJson<GitDiff>(connection, '/api/git/diff', { params: { projectId, path } });
}

export async function fetchGitStage(connection: Connection, projectId: string, paths?: string[]): Promise<GitChange[]> {
  const payload = await requestJson<{ files?: GitChange[] }>(connection, '/api/git/stage', {
    method: 'POST',
    body: { projectId, paths: paths ?? null },
  });
  return payload.files ?? [];
}

export interface GitCommitResult {
  commit?: string;
  message?: string;
  changes?: { files?: GitChange[] };
}

export async function fetchGitCommit(
  connection: Connection,
  projectId: string,
  message: string,
  paths?: string[],
): Promise<GitCommitResult> {
  return requestJson<GitCommitResult>(connection, '/api/git/commit', {
    method: 'POST',
    body: { projectId, message, paths: paths ?? null },
  });
}

export async function fetchGitRevert(connection: Connection, projectId: string, path: string): Promise<{ action?: string }> {
  return requestJson<{ action?: string }>(connection, '/api/git/revert', {
    method: 'POST',
    body: { projectId, path },
  });
}

export async function fetchReveal(connection: Connection, projectId: string, path: string, open = false): Promise<void> {
  await requestJson<Record<string, unknown>>(connection, '/api/fs/reveal', {
    method: 'POST',
    body: { projectId, path, open },
  });
}

// ---- 轮次检查点（手机端补齐）----

export interface CheckpointInfo {
  checkpointId: string;
  commit: string;
  /** 秒级时间戳（服务端 checkpoint_list 的原样透传） */
  createdAt: number;
  label?: string;
}

export async function fetchCheckpoints(connection: Connection, projectId: string): Promise<CheckpointInfo[]> {
  const payload = await requestJson<{ checkpoints?: CheckpointInfo[] }>(connection, '/api/checkpoints', {
    params: { projectId },
  });
  return payload.checkpoints ?? [];
}

export interface CheckpointRestoreResult {
  projectId?: string;
  checkpointId?: string;
  commit?: string;
  removed?: number;
  /** 回退后仍留在原地的未跟踪文件（不在检查点里，回退不会删它们），最多 20 条。 */
  untracked?: string[];
  untrackedCount?: number;
  changes?: { files?: GitChange[] };
}

/**
 * 恢复检查点。
 *
 * `force=false` 时，工作区若存在已跟踪文件的未提交改动，服务端会回 409
 * `GIT_WORKTREE_DIRTY`（details 带 `count` / `paths`）——这是需要用户二次确认的
 * 正常分支，不是错误，调用方要按冲突引导而不是直接弹失败。`force=true` 表示
 * 用户已确认「覆盖这些改动」。
 */
export async function restoreCheckpoint(
  connection: Connection,
  projectId: string,
  checkpointId: string,
  force = false,
): Promise<CheckpointRestoreResult> {
  return requestJson<CheckpointRestoreResult>(connection, '/api/checkpoints/restore', {
    method: 'POST',
    body: { projectId, checkpointId, force },
  });
}

export interface CheckpointDeleteResult {
  projectId?: string;
  checkpointId?: string;
  deleted?: boolean;
}

/** 删除单个检查点（服务端只删 `refs/pimac/checkpoints/<id>`，不动工作树与索引）。 */
export async function deleteCheckpoint(
  connection: Connection,
  projectId: string,
  checkpointId: string,
): Promise<CheckpointDeleteResult> {
  return requestJson<CheckpointDeleteResult>(
    connection,
    `/api/checkpoints/${encodeURIComponent(checkpointId)}`,
    { method: 'DELETE', params: { projectId } },
  );
}

// ---- 并行工作树（手机端补齐）----

export interface WorktreeInfo {
  path: string;
  head?: string;
  branch?: string;
  bare?: boolean;
  detached?: boolean;
}

export async function fetchWorktrees(connection: Connection, projectId: string): Promise<WorktreeInfo[]> {
  const payload = await requestJson<{ worktrees?: WorktreeInfo[] }>(connection, '/api/git/worktrees', {
    params: { projectId },
  });
  return payload.worktrees ?? [];
}

export interface WorktreeAddResult {
  projectId?: string;
  path?: string;
  branch?: string;
  worktrees?: WorktreeInfo[];
  project?: { projectId: string; name?: string; path?: string };
}

export async function fetchWorktreeAdd(
  connection: Connection,
  projectId: string,
  branch: string,
  path?: string,
): Promise<WorktreeAddResult> {
  return requestJson<WorktreeAddResult>(connection, '/api/git/worktrees', {
    method: 'POST',
    body: { projectId, branch, path: path?.trim() ? path.trim() : null },
  });
}

export async function fetchWorktreeRemove(connection: Connection, projectId: string, path: string): Promise<void> {
  await requestJson<Record<string, unknown>>(connection, '/api/git/worktrees/remove', {
    method: 'POST',
    body: { projectId, path },
  });
}

// ---- 跨会话收件箱（手机端补齐）----

export interface InboxRuntime {
  projectId: string;
  name?: string;
  path?: string;
  state?: string;
  pid?: number;
  sessionId?: string;
  turnId?: string;
  lastError?: string;
}

export interface InboxPayload {
  count: number;
  counts: { permissions: number; crashed: number; busy: number };
  /** 待审批权限事件原样透传，由 model 层决定如何渲染。 */
  permissions: Array<Record<string, unknown>>;
  crashed: InboxRuntime[];
  busy: InboxRuntime[];
}

export async function fetchInbox(connection: Connection): Promise<InboxPayload> {
  const payload = await requestJson<Partial<InboxPayload>>(connection, '/api/inbox');
  return {
    count: payload.count ?? 0,
    counts: payload.counts ?? { permissions: 0, crashed: 0, busy: 0 },
    permissions: payload.permissions ?? [],
    crashed: payload.crashed ?? [],
    busy: payload.busy ?? [],
  };
}

/** 显式重启崩溃的 runtime：不必发一条消息才能把它唤醒。 */
export async function restartRuntime(connection: Connection, projectId: string): Promise<InboxRuntime> {
  return requestJson<InboxRuntime>(connection, '/api/runtimes/restart', {
    method: 'POST',
    body: { projectId },
  });
}

// ---- 会话操作（手机端补齐）----

export async function fetchSessionRename(connection: Connection, sessionId: string, name: string): Promise<void> {
  await requestJson<Record<string, unknown>>(connection, `/api/sessions/${encodeURIComponent(sessionId)}/rename`, {
    method: 'POST',
    body: { name },
  });
}

export async function fetchSessionExport(connection: Connection, sessionId: string): Promise<{ path?: string }> {
  return requestJson<{ path?: string }>(connection, `/api/sessions/${encodeURIComponent(sessionId)}/export`, {
    method: 'POST',
    body: {},
  });
}

export async function fetchSessionClone(connection: Connection, sessionId: string): Promise<{ sessionId?: string }> {
  return requestJson<{ sessionId?: string }>(connection, `/api/sessions/${encodeURIComponent(sessionId)}/clone`, {
    method: 'POST',
    body: {},
  });
}

export async function fetchSessionDelete(connection: Connection, sessionId: string): Promise<void> {
  await requestJson<Record<string, unknown>>(connection, `/api/sessions/${encodeURIComponent(sessionId)}/delete`, {
    method: 'POST',
    body: {},
  });
}

// ---- 配对（评审修正 B1 的三段式：new 仅本机 / claim 免认证 / status 轮询）----

export interface PairNewPayload {
  pairingId: string;
  code: string;
  expiresAt: number;
  createdAt: number;
  qrPayload: string;
}

export async function pairNew(connection: Connection, deviceName?: string): Promise<PairNewPayload> {
  return requestJson<PairNewPayload>(connection, '/api/pair/new', {
    method: 'POST',
    body: { deviceName: deviceName ?? null },
  });
}

export interface PairClaimPayload {
  pairingId: string;
  state: string;
  verifyCode: string;
  deadlineAt: number;
}

export async function pairClaim(baseUrl: string, code: string, deviceName: string): Promise<PairClaimPayload> {
  const connection: Connection = { baseUrl, token: '', deviceName };
  return requestJson<PairClaimPayload>(connection, '/api/pair/claim', {
    method: 'POST',
    body: { code, deviceName, deviceKind: 'phone' },
  });
}

export interface PairStatusPayload {
  pairingId: string;
  state: string;
  token?: string;
  deviceId?: string;
  verifyCode?: string;
  expiresAt?: number;
}

export async function pairStatus(baseUrl: string, pairingId: string): Promise<PairStatusPayload> {
  const connection: Connection = { baseUrl, token: '', deviceName: '' };
  return requestJson<PairStatusPayload>(connection, `/api/pair/status/${encodeURIComponent(pairingId)}`);
}

// ---- git 分支切换与提交历史 ---------------------------------------------

export interface GitBranchInfo {
  name: string;
  current: boolean;
  upstream: string | null;
  head: string | null;
}

export interface GitBranchesPayload {
  projectId: string;
  /** 当前分支名；detached HEAD 时为 null */
  current: string | null;
  detached: boolean;
  head: string | null;
  branches: GitBranchInfo[];
  /** checkout 响应附带：切换前的分支与是否新建 */
  previous?: string | null;
  created?: boolean;
}

export async function fetchGitBranches(connection: Connection, projectId: string): Promise<GitBranchesPayload> {
  return requestJson<GitBranchesPayload>(connection, '/api/git/branches', { params: { projectId } });
}

export interface GitCommitEntry {
  sha: string;
  shortSha: string;
  author: string;
  date: string;
  subject: string;
}

export interface GitLogPayload {
  projectId: string;
  current: string | null;
  detached: boolean;
  head: string | null;
  commits: GitCommitEntry[];
}

export async function fetchGitLog(connection: Connection, projectId: string, limit = 20): Promise<GitLogPayload> {
  return requestJson<GitLogPayload>(connection, '/api/git/log', { params: { projectId, limit } });
}

export async function fetchGitCheckout(
  connection: Connection,
  projectId: string,
  branch: string,
  create = false,
): Promise<GitBranchesPayload> {
  return requestJson<GitBranchesPayload>(connection, '/api/git/checkout', {
    method: 'POST',
    body: { projectId, branch, create },
  });
}

// ---- 用量汇总（只读，数据源是会话文件账本）------------------------------

export async function fetchUsageSummary(connection: Connection, days = 30): Promise<UsageSummary> {
  return requestJson<UsageSummary>(connection, '/api/usage/summary', { params: { days } });
}

/** 拉导出文件并包成可点击下载的 blob（带 Authorization，不把 token 拼进 URL）。 */
export async function fetchUsageExport(
  connection: Connection,
  format: 'csv' | 'json',
  days = 30,
): Promise<{ url: string; filename: string }> {
  const response = await fetch(
    httpUrl(connection.baseUrl, '/api/usage/export', { format, days }),
    { headers: authHeaders(connection), cache: 'no-store', credentials: 'omit' },
  );
  if (!response.ok) throw await readError(response);
  const disposition = response.headers.get('Content-Disposition') ?? '';
  const match = /filename="([^"]+)"/.exec(disposition);
  return {
    url: URL.createObjectURL(await response.blob()),
    filename: match?.[1] ?? `pimac-usage.${format}`,
  };
}

// ---- 会话回收站（`_trash`：只读 + 清理）---------------------------------

export async function fetchTrash(connection: Connection): Promise<TrashPayload> {
  return requestJson<TrashPayload>(connection, '/api/sessions-trash');
}

/** GC：默认 dryRun=true 只预览；`dryRun:false` 才真删（调用方须先预览并二次确认）。 */
export async function fetchTrashCollect(
  connection: Connection,
  body: { dryRun: boolean },
): Promise<TrashCollectResult> {
  return requestJson<TrashCollectResult>(connection, '/api/sessions-trash/collect', {
    method: 'POST',
    body,
  });
}

// ---- 后台任务（B5 扩展契约：PiCore 本地执行，argv 直传）-------------------

export async function fetchTasks(connection: Connection, projectId?: string): Promise<TaskInfo[]> {
  const payload = await requestJson<{ items?: TaskInfo[] }>(connection, '/api/tasks', {
    params: projectId ? { projectId } : undefined,
  });
  return payload.items ?? [];
}

export async function startTask(
  connection: Connection,
  input: { projectId: string; title?: string; argv: string[] },
): Promise<TaskInfo> {
  return requestJson<TaskInfo>(connection, '/api/tasks', { method: 'POST', body: input });
}

export async function cancelTask(connection: Connection, taskId: string): Promise<TaskInfo> {
  return requestJson<TaskInfo>(connection, `/api/tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: 'POST',
  });
}
