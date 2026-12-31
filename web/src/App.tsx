import type { ReactElement } from 'react';
import { ChatView } from './components/ChatView';
import { Composer } from './components/Composer';
import { ConnectScreen } from './components/ConnectScreen';
import { FilesScreen } from './components/FilesScreen';
import { SessionDrawer } from './components/SessionDrawer';
import { TasksScreen } from './components/TasksScreen';
import { TrashScreen } from './components/TrashScreen';
import { UsageScreen } from './components/UsageScreen';
import { appModel } from './state/model';
import { useModel } from './hooks/useModel';

const STATUS_TEXT: Record<string, string> = {
  idle: '未连接',
  connecting: '连接中',
  handshaking: '握手中',
  connected: '已连接',
  reconnecting: '重连中',
  closed: '已断开',
};

export function App(): ReactElement {
  const state = useModel();

  if (!state.connection || state.status === 'idle') {
    return <ConnectScreen />;
  }

  const projectName = state.projects.find((project) => project.projectId === state.activeProjectId)?.name
    ?? (state.activeProjectId || '未登记项目');
  const activeSession = state.sessions.find((session) => session.sessionId === state.activeSessionId);
  const canAskNotify = typeof Notification !== 'undefined' && Notification.permission === 'default';

  return (
    <div className="app">
      <header className="appbar">
        <button type="button" className="icon-btn" aria-label="会话" data-testid="pi-sessions" onClick={() => appModel.openSessions(true)}>
          ☰
        </button>
        <div className="appbar-title">
          <span className="project-name ellipsis">{projectName}</span>
          <span className="session-name ellipsis">{activeSession?.title || (state.activeSessionId ? state.activeSessionId : '新会话')}</span>
        </div>
        <span
          className={`status-dot ${state.status}`}
          data-testid="pi-status"
          data-status={state.status}
          title={STATUS_TEXT[state.status] ?? state.status}
        />
        {canAskNotify ? (
          <button
            type="button"
            className="icon-btn"
            aria-label="开启通知"
            title="开启系统通知（本轮完成 / 需要确认 / 进程崩溃）"
            data-testid="pi-enable-notify"
            onClick={() => appModel.requestNotifications()}
          >
            🔔
          </button>
        ) : null}
        <button type="button" className="icon-btn" aria-label="文件" data-testid="pi-files" onClick={() => appModel.openFiles()}>
          ▤
        </button>
        <button
          type="button"
          className="icon-btn"
          aria-label="用量"
          title="用量汇总（今日 / 最近 30 天 / 缓存命中率 / 导出）"
          data-testid="pi-usage"
          onClick={() => appModel.openUsage()}
        >
          📊
        </button>
        {state.ack?.capabilities?.backgroundTasks ? (
          <button
            type="button"
            className="icon-btn"
            aria-label="后台任务"
            title="后台任务（B5 扩展：长耗时命令在 PiCore 侧后台运行）"
            data-testid="pi-tasks"
            onClick={() => appModel.openTasks()}
          >
            ▶
          </button>
        ) : null}
        <button
          type="button"
          className="icon-btn"
          aria-label="回收站"
          title="会话回收站（预览 → 确认清理 _trash）"
          data-testid="pi-trash"
          onClick={() => appModel.openTrash()}
        >
          🗑
        </button>
        <button type="button" className="icon-btn" aria-label="断开" data-testid="pi-disconnect" onClick={() => appModel.disconnect()}>
          ⏻
        </button>
      </header>

      {state.readonly ? (
        <div className="banner readonly" data-testid="pi-readonly-banner">只读模式：PiCore 以 readonly 启动，本端只能浏览，无法发起 prompt 或写入类操作。</div>
      ) : null}
      {state.inbox && state.inbox.crashed.length > 0 ? (
        <div className="banner inbox" data-testid="pi-inbox-crashed">
          <span>收件箱：{state.inbox.counts.crashed} 个会话已崩溃</span>
          {state.inbox.crashed.map((runtime) => (
            <button
              key={runtime.projectId}
              type="button"
              className="link-btn"
              data-testid={`pi-restart-${runtime.projectId}`}
              disabled={state.readonly}
              onClick={() => appModel.restartRuntime(runtime.projectId)}
            >
              重启 {runtime.name ?? runtime.projectId}
            </button>
          ))}
        </div>
      ) : null}

      {state.status !== 'connected' ? (
        <div className="banner warn">
          {STATUS_TEXT[state.status] ?? state.status}
          {state.statusDetail ? ` · ${state.statusDetail}` : ''}
          {state.status === 'reconnecting' ? '（正在按 lastSeq 补发缺口）' : ''}
          <button type="button" className="btn ghost small" onClick={() => appModel.retry()}>
            立即重试
          </button>
        </div>
      ) : null}

      <ChatView />
      <Composer />

      <SessionDrawer />
      <FilesScreen />
      <UsageScreen />
      <TrashScreen />
      <TasksScreen />

      {state.toast ? (
        <button type="button" className={`toast ${state.toast.kind}`} onClick={() => appModel.dismissToast()}>
          {state.toast.text}
        </button>
      ) : null}
    </div>
  );
}
