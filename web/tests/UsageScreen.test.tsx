/**
 * 用量汇总面板（UsageScreen）的渲染与动作接线。
 *
 * 守的是「用户能不能看懂这几个数」：今日、最近 N 天合计、缓存命中率三张卡必须出现
 * 并且数值来自 summary；导出按钮调对应 format；切换区间调 setUsageDays；空/错误态
 * 有可见提示，而不是渲染出 undefined。
 */
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { UsageScreen } from '../src/components/UsageScreen';
import { appModel, type AppState } from '../src/state/model';
import type { UsageSummary } from '../src/lib/http';

const baseState: AppState = appModel.getSnapshot();

const summary: UsageSummary = {
  generatedAt: '2027-01-01T10:00:00+08:00',
  timezone: 'Asia/Shanghai',
  days: 30,
  startDate: '2026-12-03',
  endDate: '2027-01-01',
  today: {
    date: '2027-01-01',
    input: 300,
    output: 70,
    cacheRead: 500,
    cacheWrite: 0,
    totalTokens: 880,
    cost: 0.05,
    messages: 2,
    cacheHitRate: 0.625,
  },
  range: {
    input: 700,
    output: 170,
    cacheRead: 500,
    cacheWrite: 0,
    totalTokens: 1370,
    cost: 0.1,
    messages: 3,
    cacheHitRate: 0.4167,
  },
  byDay: [
    {
      date: '2026-12-31',
      input: 10,
      output: 5,
      cacheRead: 0,
      cacheWrite: 0,
      totalTokens: 15,
      cost: 0,
      messages: 1,
      cacheHitRate: 0,
    },
    {
      date: '2027-01-01',
      input: 300,
      output: 70,
      cacheRead: 500,
      cacheWrite: 0,
      totalTokens: 880,
      cost: 0.05,
      messages: 2,
      cacheHitRate: 0.625,
    },
  ],
  byModel: [
    {
      provider: 'bailian',
      model: 'qwen3.8-flash',
      input: 700,
      output: 170,
      cacheRead: 500,
      cacheWrite: 0,
      totalTokens: 1370,
      cost: 0.1,
      messages: 3,
      cacheHitRate: 0.4167,
    },
  ],
  scan: { files: 4, skipped: 1 },
};

let snapshotSpy: MockInstance;
let closeSpy: MockInstance;
let refreshSpy: MockInstance;
let exportSpy: MockInstance;
let daysSpy: MockInstance;

function stateWith(patch: Partial<AppState>): AppState {
  return { ...baseState, usageOpen: true, usageDays: 30, usage: summary, usageLoading: false, usageError: null, ...patch } as AppState;
}

function renderWith(patch: Partial<AppState>): void {
  snapshotSpy.mockReturnValue(stateWith(patch));
  render(<UsageScreen />);
}

beforeEach(() => {
  snapshotSpy = vi.spyOn(appModel, 'getSnapshot');
  closeSpy = vi.spyOn(appModel, 'closeUsage').mockImplementation(() => undefined);
  refreshSpy = vi.spyOn(appModel, 'loadUsage').mockResolvedValue();
  exportSpy = vi.spyOn(appModel, 'exportUsage').mockResolvedValue(true);
  daysSpy = vi.spyOn(appModel, 'setUsageDays').mockImplementation(() => undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('UsageScreen 渲染', () => {
  it('未打开时不渲染任何内容', () => {
    snapshotSpy.mockReturnValue({ ...baseState, usageOpen: false } as AppState);
    const { container } = render(<UsageScreen />);
    expect(container).toBeEmptyDOMElement();
  });

  it('展示今日、最近 30 天合计与缓存命中率', () => {
    renderWith({});
    expect(screen.getByText('今日（2027-01-01）')).toBeInTheDocument();
    expect(screen.getByText('最近 30 天合计（2026-12-03 ~ 2027-01-01）')).toBeInTheDocument();
    expect(screen.getByText('缓存命中率（最近 30 天）')).toBeInTheDocument();
    expect(screen.getByText('41.7%', { selector: 'strong.usage-big' })).toBeInTheDocument(); // range.cacheHitRate
    expect(screen.getByTestId('pi-usage-models').textContent).toContain('qwen3.8-flash');
    expect(screen.getByTestId('pi-usage-models').textContent).toContain('bailian');
    expect(screen.getByText(/扫描 4 个文件/)).toBeInTheDocument();
    expect(screen.getByText(/1 条缺时间戳已跳过/)).toBeInTheDocument();
  });

  it('没有数据时给出空态与错误提示', () => {
    renderWith({ usage: null, usageError: '网络错误（NETWORK_ERROR）' });
    expect(screen.getByText('网络错误（NETWORK_ERROR）')).toBeInTheDocument();
    expect(screen.queryByTestId('pi-usage-today')).toBeNull();
  });
});

describe('UsageScreen 动作', () => {
  it('关闭、刷新、切换区间', async () => {
    const user = userEvent.setup();
    renderWith({});
    await user.click(screen.getByTestId('pi-usage-close'));
    expect(closeSpy).toHaveBeenCalled();
    await user.click(screen.getByTestId('pi-usage-refresh'));
    expect(refreshSpy).toHaveBeenCalled();
    await user.click(screen.getByTestId('pi-usage-range-7'));
    expect(daysSpy).toHaveBeenCalledWith(7);
  });

  it('导出按钮分别调 csv / json，无数据时禁用', async () => {
    const user = userEvent.setup();
    renderWith({});
    await user.click(screen.getByTestId('pi-usage-export-csv'));
    await user.click(screen.getByTestId('pi-usage-export-json'));
    expect(exportSpy).toHaveBeenNthCalledWith(1, 'csv');
    expect(exportSpy).toHaveBeenNthCalledWith(2, 'json');
  });

  it('没有 summary 时导出按钮禁用', () => {
    renderWith({ usage: null });
    expect(screen.getByTestId('pi-usage-export-csv')).toBeDisabled();
    expect(screen.getByTestId('pi-usage-export-json')).toBeDisabled();
  });
});
