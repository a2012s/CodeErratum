/**
 * 会话回收站纯函数（lib/trash.ts）：派生文案与兼容旧服务端的兜底判定。
 *
 * 这些函数决定「清理预览 / 完成 / 超限提示」上用户看到的字，错一个字就会让人
 * 以为已经删了或不知道删了多少，因此单独用表格用例钉住。
 */
import { describe, expect, it } from 'vitest';
import {
  formatBytes,
  formatTrashStamp,
  isTrashOverLimit,
  isTrashPreview,
  trashBytes,
  trashConfirmMessage,
  trashCount,
  trashEntryName,
  trashFreedLabel,
  trashHasCandidates,
  trashKeptCount,
  trashLimitsLabel,
  trashOverLimitReasons,
  trashRemovedCount,
  trashResultSummary,
  trashResultTitle,
} from '../src/lib/trash';

describe('格式与命名', () => {
  it('trashEntryName 只取末段；没有斜杠时原样返回', () => {
    expect(trashEntryName('/a/b/s-1.jsonl')).toBe('s-1.jsonl');
    expect(trashEntryName('s-1.jsonl')).toBe('s-1.jsonl');
    expect(trashEntryName('/a/b/')).toBe('b');
  });

  it('formatBytes 覆盖 B / KB / MB / GB 与未知值', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(1023)).toBe('1023 B');
    expect(formatBytes(1024)).toBe('1.0 KB');
    expect(formatBytes(1536)).toBe('1.5 KB');
    expect(formatBytes(1024 * 1024)).toBe('1.0 MB');
    expect(formatBytes(512 * 1024 * 1024)).toBe('512.0 MB');
    expect(formatBytes(1024 * 1024 * 1024 * 2.5)).toBe('2.50 GB');
    expect(formatBytes(undefined)).toBe('—');
    expect(formatBytes(null)).toBe('—');
    expect(formatBytes(-1)).toBe('—');
    expect(formatBytes(Number.NaN)).toBe('—');
  });

  it('formatTrashStamp 输出 MM-DD HH:mm，缺值或非法值给 —', () => {
    const stamp = formatTrashStamp(Math.floor(new Date(2027, 0, 1, 9, 5).getTime() / 1000));
    expect(stamp).toBe('01-01 09:05');
    expect(formatTrashStamp(undefined)).toBe('—');
    expect(formatTrashStamp(null)).toBe('—');
    expect(formatTrashStamp(0)).toBe('—');
    expect(formatTrashStamp(Number.NaN)).toBe('—');
  });

  it('trashLimitsLabel 缺失字段用 — 补位，无 limits 返回空串', () => {
    expect(trashLimitsLabel({ maxBytes: 512 * 1024 * 1024, maxEntries: 500, maxAgeDays: 30 })).toBe('512.0 MB / 500 条 / 30 天');
    expect(trashLimitsLabel({})).toBe('— / — / —');
    expect(trashLimitsLabel({ maxEntries: 10 })).toBe('— / 10 条 / —');
    expect(trashLimitsLabel(undefined)).toBe('');
  });
});

describe('统计与超限', () => {
  it('trashCount / trashBytes 缺字段按 0', () => {
    expect(trashCount(undefined)).toBe(0);
    expect(trashCount({})).toBe(0);
    expect(trashCount({ count: 3 })).toBe(3);
    expect(trashBytes(null)).toBe(0);
    expect(trashBytes({ bytes: 2048 })).toBe(2048);
  });

  it('isTrashOverLimit 优先用服务端 overLimit，没有时按 limits 自判', () => {
    expect(isTrashOverLimit(undefined)).toBe(false);
    expect(isTrashOverLimit({ overLimit: true })).toBe(true);
    expect(isTrashOverLimit({ overLimit: false, count: 999, bytes: 999 })).toBe(false);
    expect(isTrashOverLimit({ count: 501, limits: { maxEntries: 500 } })).toBe(true);
    expect(isTrashOverLimit({ bytes: 2048, limits: { maxBytes: 1024 } })).toBe(true);
    expect(isTrashOverLimit({ count: 10, bytes: 100, limits: { maxEntries: 500, maxBytes: 1024 } })).toBe(false);
    expect(isTrashOverLimit({ count: 10, bytes: 100 })).toBe(false);
  });

  it('trashOverLimitReasons 只列出实际超限的维度', () => {
    expect(trashOverLimitReasons(undefined)).toEqual([]);
    expect(trashOverLimitReasons({ count: 1, bytes: 1, limits: { maxEntries: 500, maxBytes: 1024 } })).toEqual([]);
    expect(trashOverLimitReasons({ bytes: 2048, limits: { maxBytes: 1024 } })).toEqual(['占用 2.0 KB，超过上限 1.0 KB']);
    expect(trashOverLimitReasons({ count: 3, limits: { maxEntries: 2 } })).toEqual(['条目 3 条，超过上限 2 条']);
    expect(trashOverLimitReasons({ count: 3, bytes: 2048, limits: { maxEntries: 2, maxBytes: 1024 } })).toEqual([
      '占用 2.0 KB，超过上限 1.0 KB',
      '条目 3 条，超过上限 2 条',
    ]);
  });
});

describe('清理结果派生', () => {
  it('isTrashPreview 只有显式 dryRun=false 才算真删', () => {
    expect(isTrashPreview({})).toBe(true);
    expect(isTrashPreview({ dryRun: true })).toBe(true);
    expect(isTrashPreview({ dryRun: false })).toBe(false);
  });

  it('removedCount 优先字段，缺省回落到 removed 数组长度；kept/freed 缺省为 0', () => {
    expect(trashRemovedCount({ removedCount: 2, removed: [] })).toBe(2);
    expect(trashRemovedCount({ removed: [{ path: 'a' }, { path: 'b' }] })).toBe(2);
    expect(trashRemovedCount({})).toBe(0);
    expect(trashKeptCount({ keptCount: 4 })).toBe(4);
    expect(trashKeptCount({})).toBe(0);
    expect(trashFreedLabel({ freedBytes: 1536 })).toBe('1.5 KB');
    expect(trashFreedLabel({})).toBe('0 B');
  });

  it('trashHasCandidates 只在可删条目数 > 0 时为真', () => {
    expect(trashHasCandidates(null)).toBe(false);
    expect(trashHasCandidates(undefined)).toBe(false);
    expect(trashHasCandidates({ removedCount: 0 })).toBe(false);
    expect(trashHasCandidates({ removed: [] })).toBe(false);
    expect(trashHasCandidates({ removedCount: 1 })).toBe(true);
    expect(trashHasCandidates({ removed: [{ path: 'a' }] })).toBe(true);
  });

  it('标题与摘要区分预览和真删', () => {
    const preview = { dryRun: true, removedCount: 2, freedBytes: 2048, keptCount: 3 };
    const done = { dryRun: false, removedCount: 2, freedBytes: 2048, keptCount: 3 };
    expect(trashResultTitle(preview)).toBe('清理预览（未删除任何文件）');
    expect(trashResultSummary(preview)).toBe('将删除 2 条，释放 2.0 KB；保留 3 条。');
    expect(trashResultTitle(done)).toBe('清理完成');
    expect(trashResultSummary(done)).toBe('已删除 2 条，释放 2.0 KB；保留 3 条。');
  });

  it('确认文案：无预览时明说没有预览，有预览时报数量与不可撤销', () => {
    expect(trashConfirmMessage(null)).toBe('没有可用的预览结果。');
    const text = trashConfirmMessage({ dryRun: true, removedCount: 2, freedBytes: 2048 });
    expect(text).toContain('永久删除 2 条');
    expect(text).toContain('释放 2.0 KB');
    expect(text).toContain('不可撤销');
  });
});
