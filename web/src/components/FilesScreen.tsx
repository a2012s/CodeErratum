import { useState, type ReactElement } from 'react';
import { appModel } from '../state/model';
import { useModel } from '../hooks/useModel';

/** 秒级时间戳渲染成 ``MM-DD HH:mm``，只做展示，不参与任何判定。 */
function formatStamp(seconds?: number): string {
  if (!seconds) return '';
  const date = new Date(seconds * 1000);
  if (Number.isNaN(date.getTime())) return '';
  const pad = (value: number): string => String(value).padStart(2, '0');
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** ISO 时间（git log 的 %aI）渲染成 ``MM-DD HH:mm``，只做展示。 */
function formatIso(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (part: number): string => String(part).padStart(2, '0');
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function parentPath(path: string): string {
  const trimmed = path.replace(/\/+$/, '');
  const index = trimmed.lastIndexOf('/');
  return index <= 0 ? '' : trimmed.slice(0, index);
}

function formatSize(bytes?: number): string {
  if (!bytes) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function FilesScreen(): ReactElement | null {
  const state = useModel();
  const [commitMessage, setCommitMessage] = useState('');
  const [confirmRevert, setConfirmRevert] = useState<string | null>(null);
  /** 待确认回退的检查点（先确认，再发请求；真正的「覆盖」确认由服务端 409 触发） */
  const [confirmCheckpoint, setConfirmCheckpoint] = useState<string | null>(null);
  // 删除与恢复是两条互斥的确认流程，各自独立状态，避免一个确认按钮被借去干另一件事
  const [confirmDeleteCheckpoint, setConfirmDeleteCheckpoint] = useState<string | null>(null);
  const [worktreeBranch, setWorktreeBranch] = useState('');
  const [worktreePath, setWorktreePath] = useState('');
  const [confirmWorktree, setConfirmWorktree] = useState<string | null>(null);
  const [newBranch, setNewBranch] = useState('');
  if (!state.filesOpen) return null;

  const preview = state.filePreview;
  const busy = state.changesAction !== null;

  const renderRevert = (path: string): ReactElement => {
    if (state.readonly) return <></>;
    if (confirmRevert === path) {
      return (
        <button
          type="button"
          className="btn stop small"
          data-testid="pi-revert-confirm"
          disabled={busy}
          onClick={() => {
            setConfirmRevert(null);
            void appModel.revertChange(path);
          }}
        >
          确认还原
        </button>
      );
    }
    return (
      <button
        type="button"
        className="btn ghost small"
        data-testid="pi-revert"
        disabled={busy}
        onClick={() => setConfirmRevert(path)}
      >
        还原
      </button>
    );
  };

  return (
    <div className="overlay" role="dialog" aria-modal="true">
      <header className="overlay-head">
        <button type="button" className="btn ghost small" onClick={() => appModel.closeFiles()}>
          返回
        </button>
        <h2>文件与变更</h2>
        <span className="badge">{state.readonly ? '只读' : '可操作'}</span>
      </header>

      <div className="tabs">
        <button
          type="button"
          className={state.filesTab === 'files' ? 'tab active' : 'tab'}
          onClick={() => appModel.setFilesTab('files')}
        >
          文件
        </button>
        <button
          type="button"
          className={state.filesTab === 'diff' ? 'tab active' : 'tab'}
          onClick={() => appModel.setFilesTab('diff')}
        >
          改动 {state.changes.length > 0 ? `(${state.changes.length})` : ''}
        </button>
        <button
          type="button"
          className={state.filesTab === 'checkpoints' ? 'tab active' : 'tab'}
          data-testid="pi-tab-checkpoints"
          onClick={() => appModel.setFilesTab('checkpoints')}
        >
          检查点 {state.checkpoints.length > 0 ? `(${state.checkpoints.length})` : ''}
        </button>
        <button
          type="button"
          className={state.filesTab === 'worktrees' ? 'tab active' : 'tab'}
          data-testid="pi-tab-worktrees"
          onClick={() => appModel.setFilesTab('worktrees')}
        >
          工作树 {state.worktrees.length > 0 ? `(${state.worktrees.length})` : ''}
        </button>
        <button
          type="button"
          className={state.filesTab === 'history' ? 'tab active' : 'tab'}
          data-testid="pi-tab-history"
          onClick={() => appModel.setFilesTab('history')}
        >
          历史
        </button>
      </div>

      {state.filesTab === 'files' ? (
        <div className="overlay-body">
          <div className="breadcrumb">
            <button type="button" className="btn ghost small" onClick={() => void appModel.loadFiles('')}>
              /
            </button>
            <span className="path mono">{state.filesPath ? `/${state.filesPath}` : '/'}</span>
            {state.filesPath ? (
              <button type="button" className="btn ghost small" onClick={() => void appModel.loadFiles(parentPath(state.filesPath))}>
                上一级
              </button>
            ) : null}
          </div>

          {state.filesLoading ? <p className="field-hint">读取中…</p> : null}
          {state.filesError ? <p className="form-error">{state.filesError}</p> : null}

          <ul className="file-list">
            {state.files.map((entry) => (
              <li key={entry.path}>
                <button
                  type="button"
                  className="file-row"
                  onClick={() => (entry.type === 'directory' ? void appModel.loadFiles(entry.path) : void appModel.openFile(entry.path))}
                >
                  <span className="file-icon">{entry.type === 'directory' ? '📁' : '📄'}</span>
                  <span className="file-name">{entry.name}</span>
                  <span className="file-size">{entry.type === 'directory' ? '' : formatSize(entry.size)}</span>
                </button>
              </li>
            ))}
          </ul>
          {!state.filesLoading && state.files.length === 0 && !state.filesError ? <p className="field-hint">目录为空。</p> : null}
        </div>
      ) : state.filesTab === 'diff' ? (
        <div className="overlay-body">
          {state.branches ? (
            <div className="branch-bar" data-testid="pi-branch-current">
              <span className="field-hint">当前分支</span>
              <span className="mono ellipsis">{state.branches.current ?? '（detached HEAD）'}</span>
              <button
                type="button"
                className="btn ghost small"
                data-testid="pi-branch-open-history"
                onClick={() => appModel.setFilesTab('history')}
              >
                切换 / 历史
              </button>
            </div>
          ) : null}
          <div className="drawer-actions changes-actions">
            <button type="button" className="btn ghost small" onClick={() => void appModel.loadChanges()}>
              刷新改动
            </button>
            <button
              type="button"
              className="btn ghost small"
              data-testid="pi-stage-all"
              disabled={state.readonly || state.changes.length === 0 || busy}
              onClick={() => void appModel.stageAll()}
            >
              暂存全部
            </button>
            {state.changesLoading ? <span className="field-hint">读取中…</span> : null}
            {busy ? <span className="field-hint">{state.changesAction}中…</span> : null}
          </div>

          {!state.readonly ? (
            <div className="commit-row">
              <input
                type="text"
                data-testid="pi-commit-message"
                placeholder="提交说明（必填）"
                value={commitMessage}
                onChange={(event) => setCommitMessage(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && commitMessage.trim() && state.changes.length > 0 && !busy) {
                    void appModel.commitChanges(commitMessage).then((ok) => {
                      if (ok) setCommitMessage('');
                    });
                  }
                }}
              />
              <button
                type="button"
                className="btn primary small"
                data-testid="pi-commit"
                disabled={busy || !commitMessage.trim() || state.changes.length === 0}
                onClick={() => {
                  void appModel.commitChanges(commitMessage).then((ok) => {
                    if (ok) setCommitMessage('');
                  });
                }}
              >
                提交
              </button>
            </div>
          ) : null}

          {state.changesError ? <p className="field-hint">{state.changesError}</p> : null}
          {state.changes.length === 0 && !state.changesLoading && !state.changesError ? (
            <p className="field-hint">工作区没有未提交改动。</p>
          ) : null}
          <ul className="file-list">
            {state.changes.map((change) => (
              <li key={`${change.status}-${change.path}`} className="change-row">
                <button type="button" className="file-row" onClick={() => void appModel.loadDiff(change.path)}>
                  <span className={`stat stat-${change.status?.[0] ?? '?'}`}>{change.status}</span>
                  <span className="file-name mono">{change.path}</span>
                  <span className="file-size">
                    {change.additions ? `+${change.additions}` : ''} {change.deletions ? `-${change.deletions}` : ''}
                  </span>
                </button>
                <div className="change-actions">
                  <button
                    type="button"
                    className="btn ghost small"
                    data-testid="pi-reveal"
                    disabled={busy}
                    onClick={() => void appModel.revealChange(change.path, true)}
                  >
                    打开
                  </button>
                  {renderRevert(change.path)}
                </div>
              </li>
            ))}
          </ul>

          {state.diffLoading ? <p className="field-hint">读取 diff…</p> : null}
          {state.diff ? (
            <div className="diff">
              <div className="diff-head mono">
                <span>
                  {state.diff.path} · {state.diff.lineCount} 行{state.diff.truncated ? '（已截断）' : ''}
                </span>
                <span className="diff-actions">
                  <button
                    type="button"
                    className="btn ghost small"
                    data-testid="pi-diff-reveal"
                    disabled={busy}
                    onClick={() => void appModel.revealChange(state.diff!.path, true)}
                  >
                    打开
                  </button>
                  {renderRevert(state.diff.path)}
                </span>
              </div>
              <pre className="diff-body mono">
                {state.diff.diff.split('\n').map((line, index) => {
                  const kind = line.startsWith('+++') || line.startsWith('---')
                    ? 'meta'
                    : line.startsWith('@@')
                      ? 'hunk'
                      : line.startsWith('+')
                        ? 'add'
                        : line.startsWith('-')
                          ? 'del'
                          : 'ctx';
                  return (
                    // eslint-disable-next-line react/no-array-index-key
                    <span key={`${index}-${kind}`} className={`diff-line ${kind}`}>
                      {line || ' '}
                      {'\n'}
                    </span>
                  );
                })}
              </pre>
            </div>
          ) : null}
        </div>
      ) : state.filesTab === 'checkpoints' ? (
        <div className="overlay-body">
          <div className="drawer-actions changes-actions">
            <button type="button" className="btn ghost small" onClick={() => void appModel.loadCheckpoints()}>
              刷新检查点
            </button>
            {state.checkpointsLoading ? <span className="field-hint">读取中…</span> : null}
            {busy ? <span className="field-hint">{state.changesAction}中…</span> : null}
          </div>

          {state.checkpointsError ? <p className="form-error">{state.checkpointsError}</p> : null}
          {!state.checkpointsLoading && !state.checkpointsError && state.checkpoints.length === 0 ? (
            <p className="field-hint">还没有检查点：工作树有未提交改动时，每轮任务开始前会自动打一份快照。</p>
          ) : null}

          <ul className="file-list">
            {state.checkpoints.map((checkpoint) => (
              <li key={checkpoint.checkpointId} className="change-row">
                <div className="file-row">
                  <span className="stat stat-M">{checkpoint.commit.slice(0, 7)}</span>
                  <span className="file-name mono ellipsis">{checkpoint.label || '（无说明）'}</span>
                  <span className="file-size">{formatStamp(checkpoint.createdAt)}</span>
                </div>
                <div className="change-actions">
                  {confirmDeleteCheckpoint === checkpoint.checkpointId ? (
                    <>
                      <button
                        type="button"
                        className="btn stop small"
                        data-testid="pi-checkpoint-delete-confirm"
                        disabled={busy}
                        onClick={() => {
                          setConfirmDeleteCheckpoint(null);
                          void appModel.deleteCheckpoint(checkpoint.checkpointId);
                        }}
                      >
                        确认删除
                      </button>
                      <button
                        type="button"
                        className="btn ghost small"
                        data-testid="pi-checkpoint-delete-cancel"
                        disabled={busy}
                        onClick={() => setConfirmDeleteCheckpoint(null)}
                      >
                        取消
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="btn ghost small"
                      data-testid="pi-checkpoint-delete"
                      disabled={busy || state.readonly}
                      onClick={() => setConfirmDeleteCheckpoint(checkpoint.checkpointId)}
                    >
                      删除
                    </button>
                  )}
                  {confirmCheckpoint === checkpoint.checkpointId ? (
                    <button
                      type="button"
                      className="btn stop small"
                      data-testid="pi-checkpoint-restore-confirm"
                      disabled={busy}
                      onClick={() => {
                        setConfirmCheckpoint(null);
                        void appModel.restoreToCheckpoint(checkpoint.checkpointId);
                      }}
                    >
                      确认恢复
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn ghost small"
                      data-testid="pi-checkpoint-restore"
                      disabled={busy || state.readonly}
                      onClick={() => setConfirmCheckpoint(checkpoint.checkpointId)}
                    >
                      恢复
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>

          {state.restoreConflict ? (
            <div className="restore-conflict" data-testid="pi-restore-conflict">
              <p className="field-hint">
                工作区还有 {state.restoreConflict.count} 个已跟踪文件未提交，恢复会覆盖这些改动。
              </p>
              <ul className="file-list">
                {state.restoreConflict.paths.slice(0, 5).map((path) => (
                  <li key={path} className="file-name mono ellipsis">
                    {path}
                  </li>
                ))}
              </ul>
              {state.restoreConflict.paths.length > 5 ? (
                <p className="field-hint">…另有 {state.restoreConflict.paths.length - 5} 个文件</p>
              ) : null}
              <div className="drawer-actions">
                <button
                  type="button"
                  className="btn stop small"
                  data-testid="pi-restore-overwrite"
                  disabled={busy}
                  onClick={() => void appModel.confirmRestoreOverwrite()}
                >
                  覆盖并恢复
                </button>
                <button
                  type="button"
                  className="btn ghost small"
                  data-testid="pi-restore-cancel"
                  disabled={busy}
                  onClick={() => appModel.dismissRestoreConflict()}
                >
                  取消
                </button>
              </div>
            </div>
          ) : null}
        </div>
      ) : state.filesTab === 'worktrees' ? (
        <div className="overlay-body">
          <div className="drawer-actions changes-actions">
            <button type="button" className="btn ghost small" onClick={() => void appModel.loadWorktrees()}>
              刷新工作树
            </button>
            {state.worktreesLoading ? <span className="field-hint">读取中…</span> : null}
            {busy ? <span className="field-hint">{state.changesAction}中…</span> : null}
          </div>

          {!state.readonly ? (
            <div className="commit-row">
              <input
                type="text"
                data-testid="pi-worktree-branch"
                placeholder="分支名（必填）"
                value={worktreeBranch}
                onChange={(event) => setWorktreeBranch(event.target.value)}
              />
              <input
                type="text"
                data-testid="pi-worktree-path"
                placeholder="自定义路径（可选，须在项目父目录下）"
                value={worktreePath}
                onChange={(event) => setWorktreePath(event.target.value)}
              />
              <button
                type="button"
                className="btn primary small"
                data-testid="pi-worktree-add"
                disabled={busy || !worktreeBranch.trim()}
                onClick={() => {
                  void appModel.addWorktree(worktreeBranch, worktreePath).then((ok) => {
                    if (!ok) return;
                    setWorktreeBranch('');
                    setWorktreePath('');
                  });
                }}
              >
                新建
              </button>
            </div>
          ) : null}

          {state.worktreesError ? <p className="form-error">{state.worktreesError}</p> : null}
          {!state.worktreesLoading && !state.worktreesError && state.worktrees.length === 0 ? (
            <p className="field-hint">还没有并行工作树。</p>
          ) : null}

          <ul className="file-list">
            {state.worktrees.map((worktree) => (
              <li key={worktree.path} className="change-row">
                <div className="file-row">
                  <span className="stat stat-M">{worktree.detached ? 'detached' : worktree.branch ?? ''}</span>
                  <span className="file-name mono ellipsis">{worktree.path}</span>
                  <span className="file-size mono">{worktree.head ? worktree.head.slice(0, 7) : ''}</span>
                </div>
                <div className="change-actions">
                  {confirmWorktree === worktree.path ? (
                    <button
                      type="button"
                      className="btn stop small"
                      data-testid="pi-worktree-remove-confirm"
                      disabled={busy}
                      onClick={() => {
                        setConfirmWorktree(null);
                        void appModel.removeWorktree(worktree.path);
                      }}
                    >
                      确认移除
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn ghost small"
                      data-testid="pi-worktree-remove"
                      disabled={busy || state.readonly}
                      onClick={() => setConfirmWorktree(worktree.path)}
                    >
                      移除
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
          <p className="field-hint">每棵工作树会各自登记为独立项目，可并行跑会话；有未提交改动时会拒绝移除。</p>
        </div>
      ) : (
        <div className="overlay-body">
          <div className="drawer-actions changes-actions">
            <button
              type="button"
              className="btn ghost small"
              data-testid="pi-history-refresh"
              onClick={() => {
                void appModel.loadBranches();
                void appModel.loadGitLog();
              }}
            >
              刷新分支与历史
            </button>
            {state.branchesLoading || state.gitLogLoading ? <span className="field-hint">读取中…</span> : null}
            {busy ? <span className="field-hint">{state.changesAction}中…</span> : null}
          </div>

          {state.branchesError ? <p className="form-error">{state.branchesError}</p> : null}
          {state.branches ? (
            <>
              <p className="field-hint" data-testid="pi-branch-head">
                当前分支：{state.branches.current ?? '（detached HEAD）'} · HEAD {state.branches.head ?? '—'}
              </p>
              <ul className="file-list" data-testid="pi-branch-list">
                {state.branches.branches.map((branch) => (
                  <li key={branch.name} className="change-row">
                    <div className="file-row">
                      <span className={branch.current ? 'stat stat-A' : 'stat stat-M'}>{branch.current ? '当前' : '分支'}</span>
                      <span className="file-name mono ellipsis">{branch.name}</span>
                      <span className="file-size mono">{branch.head ?? ''}</span>
                    </div>
                    <div className="change-actions">
                      <button
                        type="button"
                        className="btn ghost small"
                        data-testid={`pi-branch-switch-${branch.name}`}
                        disabled={branch.current || busy || state.readonly}
                        onClick={() => void appModel.checkoutBranch(branch.name)}
                      >
                        切换
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          {state.branches && state.branches.branches.length === 0 && !state.branchesLoading && !state.branchesError ? (
            <p className="field-hint">还没有任何分支：先在「改动」页签做第一次提交，或直接新建分支。</p>
          ) : null}

          {!state.readonly ? (
            <div className="commit-row">
              <input
                type="text"
                data-testid="pi-branch-new-name"
                placeholder="新分支名（从当前 HEAD 新建并切换）"
                value={newBranch}
                onChange={(event) => setNewBranch(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && newBranch.trim() && !busy) {
                    void appModel.checkoutBranch(newBranch, true).then((ok) => {
                      if (ok) setNewBranch('');
                    });
                  }
                }}
              />
              <button
                type="button"
                className="btn primary small"
                data-testid="pi-branch-create"
                disabled={busy || !newBranch.trim()}
                onClick={() => {
                  void appModel.checkoutBranch(newBranch, true).then((ok) => {
                    if (ok) setNewBranch('');
                  });
                }}
              >
                新建并切换
              </button>
            </div>
          ) : null}
          <p className="field-hint">工作区有未提交改动（含未跟踪文件）时会拒绝切换分支，先提交或还原再切。</p>

          <h3 className="usage-section-title">提交历史</h3>
          {state.gitLogError ? <p className="form-error">{state.gitLogError}</p> : null}
          {!state.gitLogLoading && !state.gitLogError && state.gitLog.length === 0 ? (
            <p className="field-hint">还没有提交。</p>
          ) : null}
          <ul className="file-list" data-testid="pi-commit-log">
            {state.gitLog.map((commit) => (
              <li key={commit.sha} className="change-row">
                <div className="file-row">
                  <span className="stat stat-M">{commit.shortSha}</span>
                  <span className="file-name ellipsis">{commit.subject}</span>
                  <span className="file-size">
                    {commit.author} · {formatIso(commit.date)}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {preview ? (
        <div className="preview-layer" role="dialog" aria-modal="true">
          <header className="overlay-head">
            <button type="button" className="btn ghost small" onClick={() => appModel.closePreview()}>
              关闭
            </button>
            <h3 className="mono ellipsis">{preview.path}</h3>
            <span className="badge">
              {preview.mime} · {formatSize(preview.size)}
            </span>
          </header>
          <pre className="preview-body mono">
            {preview.text}
            {preview.truncated ? '\n…（服务端返回已截断）' : ''}
          </pre>
        </div>
      ) : null}
    </div>
  );
}
