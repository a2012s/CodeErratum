import { useState, type ReactElement } from 'react';
import { appModel } from '../state/model';
import { useModel } from '../hooks/useModel';
import {
  formatBytes,
  formatTrashStamp,
  isTrashOverLimit,
  trashBytes,
  trashConfirmMessage,
  trashCount,
  trashEntryName,
  trashHasCandidates,
  trashLimitsLabel,
  trashOverLimitReasons,
  trashResultSummary,
  trashResultTitle,
} from '../lib/trash';

/**
 * 会话回收站（`_trash`）：**只读 + 清理**。
 *
 * 数据全部来自 PiCore：`GET /api/sessions-trash` 给条目与统计，
 * `POST /api/sessions-trash/collect` 做 GC（默认 dryRun）。
 * 真删的授权链与 macOS 一致：`预览清理`（dryRun=true，磁盘无变化）→ 二次确认 → `确认清理`（dryRun=false）。
 * 删哪些由服务端按阈值（读取自 stats.limits）判定，本组件不逐条删文件。
 */
export function TrashScreen(): ReactElement | null {
  const state = useModel();
  const [confirmOpen, setConfirmOpen] = useState(false);
  if (!state.trashOpen) return null;

  const stats = state.trashStats;
  const items = state.trashItems;
  const preview = state.trashPreview;
  const last = state.trashLastCollect;
  const busy = state.trashInFlight;
  const canPreview = !busy && !state.trashLoading && items.length > 0;
  const canCollect = trashHasCandidates(preview) && !busy && !state.readonly;
  const reasons = trashOverLimitReasons(stats);

  return (
    <div className="overlay" role="dialog" aria-modal="true" data-testid="pi-trash-panel">
      <header className="overlay-head">
        <button
          type="button"
          className="btn ghost small"
          data-testid="pi-trash-close"
          onClick={() => appModel.closeTrash()}
        >
          返回
        </button>
        <h2>会话回收站</h2>
        <span className="badge">{stats ? `${trashCount(stats)} 条` : '—'}</span>
      </header>

      <div className="overlay-body">
        <p className="field-hint">
          删除的会话先落到 `_trash`，这里能看占用、按阈值清理。只清回收站，不影响进行中的会话。
        </p>

        <div className="drawer-actions changes-actions">
          <button
            type="button"
            className="btn ghost small"
            data-testid="pi-trash-refresh"
            disabled={busy || state.trashLoading}
            onClick={() => void appModel.loadTrash()}
          >
            刷新
          </button>
          <button
            type="button"
            className="btn ghost small"
            data-testid="pi-trash-preview"
            disabled={!canPreview}
            onClick={() => void appModel.previewTrashCollect()}
          >
            预览清理
          </button>
          <button
            type="button"
            className="btn ghost small"
            data-testid="pi-trash-collect"
            disabled={!canCollect}
            onClick={() => setConfirmOpen(true)}
          >
            确认清理
          </button>
          {busy ? <span className="field-hint">处理中…</span> : null}
          {state.trashLoading ? <span className="field-hint">读取中…</span> : null}
        </div>

        {state.trashError ? (
          <p className="form-error" data-testid="pi-trash-error">
            {state.trashError}
          </p>
        ) : null}

        {isTrashOverLimit(stats) ? (
          <p className="form-error" data-testid="pi-trash-overlimit">
            {reasons.length > 0 ? `回收站已超限：${reasons.join('；')}。` : '回收站已超过服务端阈值，建议清理。'}
          </p>
        ) : null}

        <div className="trash-stats" data-testid="pi-trash-stats">
          <div className="trash-stat">
            <span className="usage-label">条目</span>
            <span className="trash-stat-value">{stats ? `${trashCount(stats)} 条` : '—'}</span>
          </div>
          <div className="trash-stat">
            <span className="usage-label">占用</span>
            <span className="trash-stat-value">{stats ? formatBytes(trashBytes(stats)) : '—'}</span>
          </div>
          <div className="trash-stat">
            <span className="usage-label">最旧</span>
            <span className="trash-stat-value">{formatTrashStamp(stats?.oldestAt)}</span>
          </div>
          <div className="trash-stat">
            <span className="usage-label">最新</span>
            <span className="trash-stat-value">{formatTrashStamp(stats?.newestAt)}</span>
          </div>
          {stats?.limits ? (
            <span className="field-hint trash-limits">上限 {trashLimitsLabel(stats.limits)}</span>
          ) : null}
        </div>

        {state.trashLoading && items.length === 0 ? (
          <p className="field-hint">正在读取回收站…</p>
        ) : items.length === 0 ? (
          <div data-testid="pi-trash-empty">
            <p className="field-hint">回收站是空的。</p>
            <p className="field-hint">被删除的会话会先落到 `_trash`，到期或超限后再由这里的清理动作回收。</p>
          </div>
        ) : (
          <ul className="file-list" data-testid="pi-trash-list">
            {items.map((entry) => (
              <li key={entry.path} className="change-row trash-row">
                <div className="file-row">
                  <span className="file-name mono ellipsis">{trashEntryName(entry.path)}</span>
                  <span className="file-size">{formatBytes(entry.size)}</span>
                </div>
                <div className="file-row">
                  <span className="field-hint mono ellipsis">{entry.path}</span>
                  <span className="field-hint">{formatTrashStamp(entry.updatedAt)}</span>
                </div>
              </li>
            ))}
          </ul>
        )}

        {preview ? (
          <div className="trash-result preview" data-testid="pi-trash-preview-result">
            <strong>{trashResultTitle(preview)}</strong>
            <span>{trashResultSummary(preview)}</span>
          </div>
        ) : null}
        {last ? (
          <div className="trash-result done" data-testid="pi-trash-collect-result">
            <strong>{trashResultTitle(last)}</strong>
            <span>{trashResultSummary(last)}</span>
          </div>
        ) : null}

        {confirmOpen ? (
          <div className="trash-confirm" role="alertdialog" aria-label="清理回收站？" data-testid="pi-trash-confirm">
            <p className="form-error">{trashConfirmMessage(preview)}</p>
            <div className="drawer-actions changes-actions">
              <button
                type="button"
                className="btn ghost small"
                data-testid="pi-trash-confirm-cancel"
                onClick={() => setConfirmOpen(false)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn primary small"
                data-testid="pi-trash-confirm-ok"
                disabled={busy}
                onClick={() => {
                  setConfirmOpen(false);
                  void appModel.collectTrash();
                }}
              >
                确认清理
              </button>
            </div>
          </div>
        ) : null}

        <p className="field-hint">清理只删 `_trash` 里的会话文件，不能撤销。先「预览清理」再「确认清理」。</p>
      </div>
    </div>
  );
}
