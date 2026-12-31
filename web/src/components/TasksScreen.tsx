import { useState, type ReactElement } from 'react';
import { appModel } from '../state/model';
import { useModel } from '../hooks/useModel';
import { isTaskRunning, parseCommandLine, taskCommandText, taskResultDetail, taskStatusLabel } from '../lib/tasks';

/** 后台任务全屏面板（B5 扩展契约）：启动 / 查看输出 / 取消，命令由服务端 argv 直传。 */
export function TasksScreen(): ReactElement | null {
  const state = useModel();
  const [title, setTitle] = useState('');
  const [command, setCommand] = useState('');
  const [formError, setFormError] = useState('');

  if (!state.tasksOpen) return null;

  const activeProject = state.projects.find((project) => project.projectId === state.activeProjectId);
  const disabled = state.readonly || state.tasksInFlight;

  const submit = (): void => {
    setFormError('');
    let argv: string[];
    try {
      argv = parseCommandLine(command);
    } catch (error) {
      setFormError((error as Error).message);
      return;
    }
    if (argv.length === 0) {
      setFormError('命令不能为空');
      return;
    }
    void appModel.startBackgroundTask(title, argv).then((ok) => {
      if (ok) {
        setTitle('');
        setCommand('');
      }
    });
  };

  return (
    <div className="overlay" role="dialog" aria-modal="true" data-testid="pi-tasks-panel">
      <header className="overlay-head">
        <button
          type="button"
          className="btn ghost small"
          data-testid="pi-tasks-close"
          onClick={() => appModel.closeTasks()}
        >
          返回
        </button>
        <h2>后台任务</h2>
        <span className="badge">B5 扩展 · PiCore 本地执行</span>
      </header>

      <div className="overlay-body">
        <div className="drawer-actions changes-actions">
          <button
            type="button"
            className="btn ghost small"
            data-testid="pi-tasks-refresh"
            onClick={() => void appModel.loadTasks()}
          >
            刷新
          </button>
          <span className="field-hint">
            当前项目：{activeProject?.name ?? '未选择'}（argv 数组直传，不经过 shell）
          </span>
          {state.tasksLoading ? <span className="field-hint">加载中…</span> : null}
        </div>

        {state.tasksError ? (
          <p className="form-error" data-testid="pi-tasks-error">
            {state.tasksError}
          </p>
        ) : null}

        <div className="card tasks-form">
          <input
            type="text"
            className="input"
            placeholder="标题（可选，默认取命令）"
            data-testid="pi-tasks-title"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            disabled={disabled}
          />
          <input
            type="text"
            className="input mono"
            placeholder='命令，如: /bin/sh -c "npm test" 或 python3 -m pytest -q'
            data-testid="pi-tasks-command"
            value={command}
            onChange={(event) => setCommand(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') submit();
            }}
            disabled={disabled}
          />
          <button
            type="button"
            className="btn small"
            data-testid="pi-tasks-start"
            disabled={disabled || !state.activeProjectId}
            onClick={submit}
          >
            {state.tasksInFlight ? '提交中…' : '启动'}
          </button>
        </div>
        {state.readonly ? <p className="field-hint">只读模式下只能查看，不能启动或取消任务。</p> : null}
        {formError ? (
          <p className="form-error" data-testid="pi-tasks-form-error">
            {formError}
          </p>
        ) : null}

        {state.tasks.length === 0 && !state.tasksLoading ? (
          <p className="field-hint" data-testid="pi-tasks-empty">
            还没有后台任务。长耗时命令（测试 / 构建 / 本地服务）可放这里跑，输出只留尾部，PiCore 重启后清空。
          </p>
        ) : null}

        <ul className="file-list" data-testid="pi-tasks-list">
          {state.tasks.map((task) => (
            <li key={task.taskId} className="change-row" data-testid={`pi-task-${task.taskId}`}>
              <div className="file-row">
                <span className="file-name ellipsis">
                  {task.title} <span className="field-hint">· {taskStatusLabel(task.status)}</span>
                </span>
                <span className="file-size">
                  {taskResultDetail(task)}
                  {task.outputBytes ? ` · ${task.outputBytes} 字节` : ''}
                </span>
                {isTaskRunning(task) ? (
                  <button
                    type="button"
                    className="btn ghost small"
                    data-testid={`pi-task-cancel-${task.taskId}`}
                    disabled={disabled}
                    onClick={() => void appModel.cancelBackgroundTask(task.taskId)}
                  >
                    取消
                  </button>
                ) : null}
              </div>
              <div className="field-hint mono ellipsis">{taskCommandText(task.argv ?? [])}</div>
              {task.outputTail ? (
                <pre className="task-output" data-testid={`pi-task-output-${task.taskId}`}>
                  {task.outputTail}
                </pre>
              ) : null}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
