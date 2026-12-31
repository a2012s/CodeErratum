/**
 * Token 用量与上下文占用的纯格式化逻辑（供 Composer / ChatView 复用）。
 *
 * 约定：
 * - 未知字段返回空串，由调用方决定是否渲染，不显示 "undefined"；
 * - 上下文占用 >= 80% 视为偏高（用于预警样式）。
 */

import type { TokenUsage, UsageSessionFrame } from '../protocol';

/** 用量汇总：服务端 /api/usage/summary 的结构（口径见 picore/picore/usage.py）。 */
export interface UsageTotals {
  date?: string;
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
  totalTokens: number;
  cost: number;
  messages: number;
  /** cacheRead / (input + cacheRead)；分母为 0 时为 null */
  cacheHitRate: number | null;
}

export interface UsageDayRow extends UsageTotals {
  date: string;
}

export interface UsageModelRow extends UsageTotals {
  provider: string;
  model: string;
}

export interface UsageSummary {
  generatedAt: string;
  timezone: string;
  days: number;
  startDate: string;
  endDate: string;
  today: UsageTotals;
  range: UsageTotals;
  byDay: UsageDayRow[];
  byModel: UsageModelRow[];
  scan: { files: number; skipped: number };
}

export function formatTokens(value?: number | null): string {
  if (value === undefined || value === null || Number.isNaN(value)) return '';
  if (value < 1000) return String(Math.round(value));
  if (value < 1_000_000) return `${(value / 1000).toFixed(1)}k`;
  return `${(value / 1_000_000).toFixed(2)}M`;
}

/** cost 可能是对象 `{ total }` 或直接数字（不同版本 pi 的输出差异）。 */
export function costValue(cost: TokenUsage['cost']): number | undefined {
  if (typeof cost === 'number' && Number.isFinite(cost)) return cost;
  if (cost && typeof cost === 'object' && typeof cost.total === 'number' && Number.isFinite(cost.total)) {
    return cost.total;
  }
  return undefined;
}

/** 单条消息用量摘要：「入 1.2k · 出 300 · 缓存 4.0k · $0.0123」。 */
export function formatUsage(usage?: TokenUsage | null): string {
  if (!usage) return '';
  const parts: string[] = [];
  if (usage.input !== undefined) parts.push(`入 ${formatTokens(usage.input)}`);
  if (usage.output !== undefined) parts.push(`出 ${formatTokens(usage.output)}`);
  if (usage.cacheRead) parts.push(`缓存 ${formatTokens(usage.cacheRead)}`);
  const cost = costValue(usage.cost);
  if (cost !== undefined) parts.push(`$${cost.toFixed(4)}`);
  return parts.join(' · ');
}

/** 上下文占用文案：优先百分比，其次 tokens / window。 */
export function contextLabel(usage?: UsageSessionFrame | null): string {
  if (!usage) return '';
  if (typeof usage.contextPercent === 'number' && Number.isFinite(usage.contextPercent)) {
    return `${Math.round(usage.contextPercent)}%`;
  }
  if (usage.contextTokens !== undefined && usage.contextWindow) {
    return `${formatTokens(usage.contextTokens)} / ${formatTokens(usage.contextWindow)}`;
  }
  return '';
}

export function isContextHigh(usage?: UsageSessionFrame | null): boolean {
  return Boolean(usage && typeof usage.contextPercent === 'number' && usage.contextPercent >= 80);
}

/** 上下文 chip 的悬浮明细：累计输入/输出/缓存/成本。 */
export function sessionUsageTitle(usage?: UsageSessionFrame | null): string {
  if (!usage) return '';
  const parts: string[] = [];
  if (usage.contextTokens !== undefined && usage.contextWindow) {
    parts.push(`上下文 ${formatTokens(usage.contextTokens)} / ${formatTokens(usage.contextWindow)}`);
  }
  const totals = usage.usage;
  if (totals) {
    if (totals.input !== undefined) parts.push(`累计输入 ${formatTokens(totals.input)}`);
    if (totals.output !== undefined) parts.push(`累计输出 ${formatTokens(totals.output)}`);
    if (totals.cacheRead) parts.push(`缓存读 ${formatTokens(totals.cacheRead)}`);
    if (totals.cost !== undefined) parts.push(`累计成本 $${totals.cost.toFixed(4)}`);
  }
  return parts.join(' · ');
}

/** 成本展示：小额保留 4 位，大额 2 位；未知返回空串。 */
export function formatCost(value?: number | null): string {
  if (value === undefined || value === null || !Number.isFinite(value)) return '';
  return value >= 1 ? `$${value.toFixed(2)}` : `$${value.toFixed(4)}`;
}

/** 缓存命中率（0~1）→ 百分比文案；null / 非数返回 `—`（表示区间内没有输入）。 */
export function formatPercent(rate?: number | null): string {
  if (rate === undefined || rate === null || !Number.isFinite(rate)) return '—';
  return `${(rate * 100).toFixed(1)}%`;
}
