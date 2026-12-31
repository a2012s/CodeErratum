/**
 * 会话回收站（`_trash`）的数据模型与纯展示逻辑。
 *
 * 与 macOS `TrashModels` 同一口径：
 * - 条目来自 `GET /api/sessions-trash`，统计里 `overLimit` 由服务端算好，老服务端没有时客户端按限额自判；
 * - GC（`POST /api/sessions-trash/collect`）默认 `dryRun=true` 只预览，`dryRun=false` 才真删；
 * - 界面只消费 `TrashCollectResult` 的派生文案，不自己拼数字。
 */

export interface TrashEntry {
  /** `_trash` 内的绝对路径（服务端已过 `ensure_within` 校验）。 */
  path: string;
  size?: number;
  /** 文件 mtime（Unix 秒）。 */
  updatedAt?: number;
}

export interface TrashLimits {
  maxBytes?: number;
  maxEntries?: number;
  maxAgeDays?: number;
}

export interface TrashStats {
  count?: number;
  bytes?: number;
  oldestAt?: number | null;
  newestAt?: number | null;
  overLimit?: boolean;
  limits?: TrashLimits;
}

export interface TrashPayload {
  items?: TrashEntry[];
  stats?: TrashStats;
}

export interface TrashCollectResult {
  dryRun?: boolean;
  scannedCount?: number;
  scannedBytes?: number;
  removed?: TrashEntry[];
  removedCount?: number;
  freedBytes?: number;
  keptCount?: number;
  keptBytes?: number;
  limits?: TrashLimits;
  stats?: TrashStats;
}

/** 只显示文件名：路径前缀对所有条目都一样。 */
export function trashEntryName(path: string): string {
  const trimmed = path.replace(/\/+$/, '');
  const parts = trimmed.split('/');
  return parts[parts.length - 1] || trimmed || path;
}

/** 字节数 → 人类可读；未知/负数返回 `—`。 */
export function formatBytes(bytes?: number | null): string {
  if (bytes === undefined || bytes === null || !Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

/** Unix 秒 → `MM-DD HH:mm`；缺值返回 `—`。 */
export function formatTrashStamp(seconds?: number | null): string {
  if (!seconds) return '—';
  const date = new Date(seconds * 1000);
  if (Number.isNaN(date.getTime())) return '—';
  const pad = (value: number): string => String(value).padStart(2, '0');
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function trashCount(stats?: TrashStats | null): number {
  return stats?.count ?? 0;
}

export function trashBytes(stats?: TrashStats | null): number {
  return stats?.bytes ?? 0;
}

export function isTrashOverLimit(stats?: TrashStats | null): boolean {
  if (!stats) return false;
  if (typeof stats.overLimit === 'boolean') return stats.overLimit;
  const limits = stats.limits;
  const bytesOver = limits?.maxBytes !== undefined && trashBytes(stats) > limits.maxBytes;
  const countOver = limits?.maxEntries !== undefined && trashCount(stats) > limits.maxEntries;
  return bytesOver || countOver;
}

/** 超限原因（界面直接展示）；未超限返回空数组。 */
export function trashOverLimitReasons(stats?: TrashStats | null): string[] {
  if (!stats) return [];
  const reasons: string[] = [];
  const limits = stats.limits;
  if (limits?.maxBytes !== undefined && trashBytes(stats) > limits.maxBytes) {
    reasons.push(`占用 ${formatBytes(trashBytes(stats))}，超过上限 ${formatBytes(limits.maxBytes)}`);
  }
  if (limits?.maxEntries !== undefined && trashCount(stats) > limits.maxEntries) {
    reasons.push(`条目 ${trashCount(stats)} 条，超过上限 ${limits.maxEntries} 条`);
  }
  return reasons;
}

/** 限额说明：`512.0 MB / 500 条 / 30 天`，缺失段显示 `—`。 */
export function trashLimitsLabel(limits?: TrashLimits | null): string {
  if (!limits) return '';
  const bytes = limits.maxBytes !== undefined ? formatBytes(limits.maxBytes) : '—';
  const entries = limits.maxEntries !== undefined ? `${limits.maxEntries} 条` : '—';
  const days = limits.maxAgeDays !== undefined ? `${limits.maxAgeDays} 天` : '—';
  return `${bytes} / ${entries} / ${days}`;
}

export function isTrashPreview(result: TrashCollectResult): boolean {
  return result.dryRun !== false;
}

export function trashRemovedCount(result: TrashCollectResult): number {
  return result.removedCount ?? result.removed?.length ?? 0;
}

export function trashKeptCount(result: TrashCollectResult): number {
  return result.keptCount ?? 0;
}

export function trashFreedLabel(result: TrashCollectResult): string {
  return formatBytes(result.freedBytes ?? 0);
}

/** 有东西可删（真删按钮据此解锁）。 */
export function trashHasCandidates(result?: TrashCollectResult | null): boolean {
  return Boolean(result && trashRemovedCount(result) > 0);
}

export function trashResultTitle(result: TrashCollectResult): string {
  return isTrashPreview(result) ? '清理预览（未删除任何文件）' : '清理完成';
}

export function trashResultSummary(result: TrashCollectResult): string {
  const kept = `保留 ${trashKeptCount(result)} 条`;
  if (isTrashPreview(result)) {
    return `将删除 ${trashRemovedCount(result)} 条，释放 ${trashFreedLabel(result)}；${kept}。`;
  }
  return `已删除 ${trashRemovedCount(result)} 条，释放 ${trashFreedLabel(result)}；${kept}。`;
}

/** 真删前的确认文案。 */
export function trashConfirmMessage(preview?: TrashCollectResult | null): string {
  if (!preview) return '没有可用的预览结果。';
  return `将永久删除 ${trashRemovedCount(preview)} 条回收站条目，释放 ${trashFreedLabel(preview)}。此操作不可撤销，进行中的会话不受影响。`;
}
