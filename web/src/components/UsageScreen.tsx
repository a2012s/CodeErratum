import type { ReactElement } from 'react';
import { appModel } from '../state/model';
import { useModel } from '../hooks/useModel';
import { formatCost, formatPercent, formatTokens, type UsageTotals } from '../lib/usage';

const RANGE_OPTIONS = [7, 30, 90] as const;

function messageBreakdown(totals: UsageTotals): string {
  return `入 ${formatTokens(totals.input)} · 出 ${formatTokens(totals.output)} · 缓存读 ${formatTokens(totals.cacheRead)} · ${totals.messages} 轮`;
}

/** 用量汇总全屏面板：今日 / 最近 N 天合计、缓存命中率、按模型 / 按日拆分与导出。 */
export function UsageScreen(): ReactElement | null {
  const state = useModel();
  if (!state.usageOpen) return null;

  const summary = state.usage;
  const days = state.usageDays;
  const maxDayTokens = summary ? Math.max(1, ...summary.byDay.map((row) => row.totalTokens)) : 1;

  return (
    <div className="overlay" role="dialog" aria-modal="true" data-testid="pi-usage-panel">
      <header className="overlay-head">
        <button
          type="button"
          className="btn ghost small"
          data-testid="pi-usage-close"
          onClick={() => appModel.closeUsage()}
        >
          返回
        </button>
        <h2>用量</h2>
        <span className="badge">最近 {days} 天</span>
      </header>

      <div className="tabs">
        {RANGE_OPTIONS.map((option) => (
          <button
            key={option}
            type="button"
            className={option === days ? 'tab active' : 'tab'}
            data-testid={`pi-usage-range-${option}`}
            onClick={() => appModel.setUsageDays(option)}
          >
            {option} 天
          </button>
        ))}
      </div>

      <div className="overlay-body">
        <div className="drawer-actions changes-actions">
          <button
            type="button"
            className="btn ghost small"
            data-testid="pi-usage-refresh"
            onClick={() => void appModel.loadUsage()}
          >
            刷新
          </button>
          <button
            type="button"
            className="btn ghost small"
            data-testid="pi-usage-export-csv"
            disabled={!summary}
            onClick={() => void appModel.exportUsage('csv')}
          >
            导出 CSV
          </button>
          <button
            type="button"
            className="btn ghost small"
            data-testid="pi-usage-export-json"
            disabled={!summary}
            onClick={() => void appModel.exportUsage('json')}
          >
            导出 JSON
          </button>
          {state.usageLoading ? <span className="field-hint">统计中…</span> : null}
        </div>

        {state.usageError ? <p className="form-error">{state.usageError}</p> : null}
        {!summary && !state.usageLoading && !state.usageError ? <p className="field-hint">暂无用量数据。</p> : null}

        {summary ? (
          <>
            <div className="usage-cards">
              <section className="card usage-card" data-testid="pi-usage-today">
                <span className="usage-label">今日（{summary.today.date}）</span>
                <strong className="usage-big">{formatTokens(summary.today.totalTokens) || '0'}</strong>
                <span className="usage-sub">{messageBreakdown(summary.today)}</span>
                <span className="usage-sub">成本 {formatCost(summary.today.cost) || '$0.0000'}</span>
              </section>
              <section className="card usage-card" data-testid="pi-usage-range">
                <span className="usage-label">
                  最近 {summary.days} 天合计（{summary.startDate} ~ {summary.endDate}）
                </span>
                <strong className="usage-big">{formatTokens(summary.range.totalTokens) || '0'}</strong>
                <span className="usage-sub">{messageBreakdown(summary.range)}</span>
                <span className="usage-sub">成本 {formatCost(summary.range.cost) || '$0.0000'}</span>
              </section>
              <section className="card usage-card" data-testid="pi-usage-hit">
                <span className="usage-label">缓存命中率（最近 {summary.days} 天）</span>
                <strong className="usage-big">{formatPercent(summary.range.cacheHitRate)}</strong>
                <span className="usage-sub">
                  缓存读 {formatTokens(summary.range.cacheRead) || '0'} / (输入 {formatTokens(summary.range.input) || '0'} + 缓存读{' '}
                  {formatTokens(summary.range.cacheRead) || '0'})
                </span>
              </section>
            </div>

            <h3 className="usage-section-title">按模型</h3>
            {summary.byModel.length === 0 ? (
              <p className="field-hint">这段时间没有 assistant 用量记录。</p>
            ) : (
              <ul className="file-list" data-testid="pi-usage-models">
                {summary.byModel.map((row) => (
                  <li key={`${row.provider}/${row.model}`} className="change-row">
                    <div className="file-row">
                      <span className="file-name mono ellipsis">
                        {row.model} <span className="field-hint">({row.provider})</span>
                      </span>
                      <span className="file-size">
                        {formatTokens(row.totalTokens)} tokens · {row.messages} 轮 · 命中 {formatPercent(row.cacheHitRate)} ·{' '}
                        {formatCost(row.cost)}
                      </span>
                    </div>
                  </li>
                ))}
              </ul>
            )}

            <h3 className="usage-section-title">按日</h3>
            <div className="usage-bars" data-testid="pi-usage-bars">
              {summary.byDay.map((row, index) => (
                <div
                  key={row.date}
                  className={row.totalTokens > 0 ? 'usage-bar-col' : 'usage-bar-col empty'}
                  title={`${row.date} · ${formatTokens(row.totalTokens) || '0'} tokens · ${row.messages} 轮`}
                >
                  <span
                    className="usage-bar"
                    style={{ height: `${Math.max(2, Math.round((row.totalTokens / maxDayTokens) * 100))}%` }}
                  />
                  {summary.byDay.length <= 31 && (index % 5 === 0 || index === summary.byDay.length - 1) ? (
                    <span className="usage-bar-label">{row.date.slice(5)}</span>
                  ) : null}
                </div>
              ))}
            </div>

            <p className="field-hint">
              口径：按本地时区（{summary.timezone}）归日；命中率 = 缓存读 /（输入 + 缓存读）；成本来自 pi 记录的 cost
              字段。数据源是会话文件账本（扫描 {summary.scan.files} 个文件
              {summary.scan.skipped > 0 ? `，${summary.scan.skipped} 条缺时间戳已跳过` : ''}）。
            </p>
          </>
        ) : null}
      </div>
    </div>
  );
}
