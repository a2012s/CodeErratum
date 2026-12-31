/**
 * 会话回收站面板（TrashScreen）的渲染与动作接线。
 *
 * 守的是一条授权链：`预览清理`（dryRun）→ 二次确认 → `确认清理`（真删）。
 * - 没有带可删条目的预览时，「确认清理」必须禁用且不调 collectTrash；
 * - 点「确认清理」只打开确认框，不直接发请求；点确认框里的按钮才调 collectTrash；
 * - 统计、超限提示、条目、预览/完成结果与错误都要真实渲染，而不是空白或 undefined。
 */
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { TrashScreen } from '../src/components/TrashScreen';
import { appModel, type AppState } from '../src/state/model';
import type { TrashCollectResult, TrashEntry, TrashStats } from '../src/lib/trash';

const baseState: AppState = appModel.getSnapshot();

const items: TrashEntry[] = [
  { path: '/tmp/sessions/_trash/s-2.jsonl', size: 1536, updatedAt: 1798737600 },
  { path: '/tmp/sessions/_trash/s-1.jsonl', size: 512, updatedAt: 1798734000 },
];

const stats: TrashStats = {
  count: 2,
  bytes: 2048,
  oldestAt: 1798734000,
  newestAt: 1798737600,
  overLimit: false,
  limits: { maxBytes: 512 * 1024 * 1024, maxEntries: 500, maxAgeDays: 30 },
};

const preview: TrashCollectResult = {
  dryRun: true,
  removedCount: 2,
  freedBytes: 2048,
  keptCount: 3,
  stats: { ...stats, count: 0, bytes: 0 },
};

const collected: TrashCollectResult = {
  dryRun: false,
  removedCount: 2,
  freedBytes: 2048,
  keptCount: 3,
  stats: { ...stats, count: 0, bytes: 0 },
};

let snapshotSpy: MockInstance;
let closeSpy: MockInstance;
let refreshSpy: MockInstance;
let previewSpy: MockInstance;
let collectSpy: MockInstance;

function stateWith(patch: Partial<AppState>): AppState {
  return {
    ...baseState,
    trashOpen: true,
    trashItems: items,
    trashStats: stats,
    trashLoading: false,
    trashError: null,
    trashPreview: null,
    trashLastCollect: null,
    trashInFlight: false,
    readonly: false,
    ...patch,
  } as AppState;
}

function renderWith(patch: Partial<AppState>): void {
  snapshotSpy.mockReturnValue(stateWith(patch));
  render(<TrashScreen />);
}

beforeEach(() => {
  snapshotSpy = vi.spyOn(appModel, 'getSnapshot');
  closeSpy = vi.spyOn(appModel, 'closeTrash').mockImplementation(() => undefined);
  refreshSpy = vi.spyOn(appModel, 'loadTrash').mockResolvedValue();
  previewSpy = vi.spyOn(appModel, 'previewTrashCollect').mockResolvedValue(true);
  collectSpy = vi.spyOn(appModel, 'collectTrash').mockResolvedValue(true);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('TrashScreen 渲染', () => {
  it('未打开时不渲染任何内容', () => {
    snapshotSpy.mockReturnValue({ ...baseState, trashOpen: false } as AppState);
    const { container } = render(<TrashScreen />);
    expect(container).toBeEmptyDOMElement();
  });

  it('展示统计、上限说明与条目（文件名、大小、路径）', () => {
    renderWith({});
    expect(screen.getByTestId('pi-trash-stats').textContent).toContain('2 条');
    expect(screen.getByTestId('pi-trash-stats').textContent).toContain('2.0 KB');
    expect(screen.getByText(/上限 512\.0 MB \/ 500 条 \/ 30 天/)).toBeInTheDocument();
    const list = screen.getByTestId('pi-trash-list');
    expect(list.textContent).toContain('s-2.jsonl');
    expect(list.textContent).toContain('s-1.jsonl');
    expect(list.textContent).toContain('1.5 KB');
    expect(list.textContent).toContain('/tmp/sessions/_trash/s-1.jsonl');
    expect(screen.queryByTestId('pi-trash-overlimit')).toBeNull();
  });

  it('超限时给出原因（占用超限 + 条目超限）', () => {
    renderWith({
      trashStats: { count: 3, bytes: 2048, overLimit: true, limits: { maxBytes: 1024, maxEntries: 2 } },
    });
    const banner = screen.getByTestId('pi-trash-overlimit').textContent ?? '';
    expect(banner).toContain('占用 2.0 KB，超过上限 1.0 KB');
    expect(banner).toContain('条目 3 条，超过上限 2 条');
  });

  it('加载中且无条目时显示读取中，不显示空态', () => {
    renderWith({ trashItems: [], trashLoading: true, trashStats: null });
    expect(screen.getByText('正在读取回收站…')).toBeInTheDocument();
    expect(screen.queryByTestId('pi-trash-empty')).toBeNull();
    expect(screen.getByTestId('pi-trash-stats').textContent).toContain('—');
  });

  it('空回收站给出空态文案，且预览/确认清理都禁用', () => {
    renderWith({ trashItems: [], trashStats: { ...stats, count: 0, bytes: 0 } });
    expect(screen.getByTestId('pi-trash-empty').textContent).toContain('回收站是空的');
    expect(screen.getByTestId('pi-trash-preview')).toBeDisabled();
    expect(screen.getByTestId('pi-trash-collect')).toBeDisabled();
  });

  it('错误信息渲染在面板内', () => {
    renderWith({ trashError: '读取失败（INTERNAL_ERROR）' });
    expect(screen.getByTestId('pi-trash-error').textContent).toContain('读取失败');
  });

  it('只读模式下确认清理禁用', () => {
    renderWith({ readonly: true, trashPreview: preview });
    expect(screen.getByTestId('pi-trash-collect')).toBeDisabled();
  });
});

describe('TrashScreen 动作与清理授权链', () => {
  it('返回 / 刷新 / 预览清理 分别调对应动作', async () => {
    const user = userEvent.setup();
    renderWith({});
    await user.click(screen.getByTestId('pi-trash-close'));
    expect(closeSpy).toHaveBeenCalled();
    await user.click(screen.getByTestId('pi-trash-refresh'));
    expect(refreshSpy).toHaveBeenCalled();
    await user.click(screen.getByTestId('pi-trash-preview'));
    expect(previewSpy).toHaveBeenCalled();
  });

  it('没有预览时「确认清理」禁用', () => {
    renderWith({});
    expect(screen.getByTestId('pi-trash-collect')).toBeDisabled();
  });

  it('预览无可删条目时「确认清理」仍禁用', () => {
    renderWith({ trashPreview: { ...preview, removedCount: 0, removed: [] } });
    expect(screen.getByTestId('pi-trash-preview-result').textContent).toContain('将删除 0 条');
    expect(screen.getByTestId('pi-trash-collect')).toBeDisabled();
  });

  it('预览结果渲染，确认清理需二次确认才调 collectTrash', async () => {
    const user = userEvent.setup();
    renderWith({ trashPreview: preview });
    expect(screen.getByTestId('pi-trash-preview-result').textContent).toContain('清理预览（未删除任何文件）');
    expect(screen.getByTestId('pi-trash-preview-result').textContent).toContain('将删除 2 条，释放 2.0 KB；保留 3 条。');

    const collectButton = screen.getByTestId('pi-trash-collect');
    expect(collectButton).toBeEnabled();
    await user.click(collectButton);
    expect(collectSpy).not.toHaveBeenCalled();
    const confirm = screen.getByTestId('pi-trash-confirm');
    expect(confirm.textContent).toContain('将永久删除 2 条回收站条目，释放 2.0 KB');
    expect(confirm.textContent).toContain('此操作不可撤销');

    await user.click(screen.getByTestId('pi-trash-confirm-cancel'));
    expect(screen.queryByTestId('pi-trash-confirm')).toBeNull();
    expect(collectSpy).not.toHaveBeenCalled();

    await user.click(screen.getByTestId('pi-trash-collect'));
    await user.click(screen.getByTestId('pi-trash-confirm-ok'));
    expect(collectSpy).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('pi-trash-confirm')).toBeNull();
  });

  it('真删完成后渲染清理结果', () => {
    renderWith({ trashLastCollect: collected, trashPreview: null, trashItems: [] });
    const box = screen.getByTestId('pi-trash-collect-result');
    expect(box.textContent).toContain('清理完成');
    expect(box.textContent).toContain('已删除 2 条，释放 2.0 KB；保留 3 条。');
    expect(screen.queryByTestId('pi-trash-preview-result')).toBeNull();
  });

  it('处理中显示"处理中…"', () => {
    renderWith({ trashInFlight: true, trashPreview: preview });
    expect(screen.getByText('处理中…')).toBeInTheDocument();
    expect(screen.getByTestId('pi-trash-preview')).toBeDisabled();
  });
});
