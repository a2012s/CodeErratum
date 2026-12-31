/**
 * 后台任务面板（TasksScreen）：列表/输出/取消、命令拆词后的启动请求接线、
 * 表单错误提示、只读禁用与未打开不渲染。
 */
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { TasksScreen } from '../src/components/TasksScreen';
import { appModel, type AppState } from '../src/state/model';
import type { TaskInfo } from '../src/lib/tasks';

const baseState: AppState = appModel.getSnapshot();

const runningTask: TaskInfo = {
  taskId: 'task-run',
  projectId: 'proj-a',
  title: 'dev server',
  argv: ['/bin/sh', '-c', 'npm run dev'],
  status: 'running',
  exitCode: null,
  pid: 4321,
  outputTail: 'ready on http://localhost:5173',
  outputBytes: 28,
};

const doneTask: TaskInfo = {
  taskId: 'task-done',
  projectId: 'proj-a',
  title: 'pytest',
  argv: ['python3', '-m', 'pytest', '-q'],
  status: 'succeeded',
  exitCode: 0,
  outputTail: '437 passed',
  outputBytes: 10,
};

let snapshotSpy: MockInstance;
let closeSpy: MockInstance;
let refreshSpy: MockInstance;
let startSpy: MockInstance;
let cancelSpy: MockInstance;

function stateWith(patch: Partial<AppState>): AppState {
  return {
    ...baseState,
    tasksOpen: true,
    projects: [{ projectId: 'proj-a', name: 'A', path: '/tmp/a' }],
    activeProjectId: 'proj-a',
    tasks: [runningTask, doneTask],
    tasksLoading: false,
    tasksError: null,
    tasksInFlight: false,
    readonly: false,
    ...patch,
  } as AppState;
}

function renderWith(patch: Partial<AppState>): void {
  snapshotSpy.mockReturnValue(stateWith(patch));
  render(<TasksScreen />);
}

beforeEach(() => {
  snapshotSpy = vi.spyOn(appModel, 'getSnapshot');
  closeSpy = vi.spyOn(appModel, 'closeTasks').mockImplementation(() => undefined);
  refreshSpy = vi.spyOn(appModel, 'loadTasks').mockResolvedValue();
  startSpy = vi.spyOn(appModel, 'startBackgroundTask').mockResolvedValue(true);
  cancelSpy = vi.spyOn(appModel, 'cancelBackgroundTask').mockResolvedValue(true);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('TasksScreen 渲染', () => {
  it('未打开时不渲染', () => {
    snapshotSpy.mockReturnValue({ ...baseState, tasksOpen: false } as AppState);
    const { container } = render(<TasksScreen />);
    expect(container).toBeEmptyDOMElement();
  });

  it('展示任务状态、退出码、命令与输出尾，只有运行中的任务有取消按钮', () => {
    renderWith({});
    expect(screen.getByTestId('pi-task-task-run').textContent).toContain('运行中');
    expect(screen.getByTestId('pi-task-task-run').textContent).toContain('PID 4321');
    expect(screen.getByTestId('pi-task-task-run').textContent).toContain('/bin/sh -c "npm run dev"');
    expect(screen.getByTestId('pi-task-output-task-run').textContent).toContain('ready on http://localhost:5173');
    expect(screen.getByTestId('pi-task-task-done').textContent).toContain('已完成');
    expect(screen.getByTestId('pi-task-task-done').textContent).toContain('退出码 0');
    expect(screen.getByTestId('pi-task-output-task-done').textContent).toContain('437 passed');
    expect(screen.getByTestId('pi-task-cancel-task-run')).toBeInTheDocument();
    expect(screen.queryByTestId('pi-task-cancel-task-done')).not.toBeInTheDocument();
  });

  it('空列表与错误提示都有明确文案', () => {
    renderWith({ tasks: [], tasksError: '读取任务失败' });
    expect(screen.getByTestId('pi-tasks-empty').textContent).toContain('还没有后台任务');
    expect(screen.getByTestId('pi-tasks-error').textContent).toContain('读取任务失败');
  });

  it('点刷新与取消按钮会调用对应动作', async () => {
    const user = userEvent.setup();
    renderWith({});
    await user.click(screen.getByTestId('pi-tasks-refresh'));
    expect(refreshSpy).toHaveBeenCalledTimes(1);
    await user.click(screen.getByTestId('pi-task-cancel-task-run'));
    expect(cancelSpy).toHaveBeenCalledWith('task-run');
    await user.click(screen.getByTestId('pi-tasks-close'));
    expect(closeSpy).toHaveBeenCalledTimes(1);
  });
});

describe('TasksScreen 启动表单', () => {
  it('把命令行拆成 argv 后调用 startBackgroundTask（带标题）', async () => {
    const user = userEvent.setup();
    renderWith({});
    await user.type(screen.getByTestId('pi-tasks-title'), '跑单测');
    await user.type(screen.getByTestId('pi-tasks-command'), 'python3 -m pytest -q');
    await user.click(screen.getByTestId('pi-tasks-start'));
    expect(startSpy).toHaveBeenCalledWith('跑单测', ['python3', '-m', 'pytest', '-q']);
  });

  it('按 Enter 也能提交，成功后会清空表单', async () => {
    const user = userEvent.setup();
    renderWith({});
    const command = screen.getByTestId('pi-tasks-command') as HTMLInputElement;
    await user.type(command, '/bin/sh -c "npm test"');
    await user.type(command, '{Enter}');
    expect(startSpy).toHaveBeenCalledWith('', ['/bin/sh', '-c', 'npm test']);
    await vi.waitFor(() => expect(command.value).toBe(''));
  });

  it('引号未闭合 / 空命令时本地拦截，不发启动请求并显示表单错误', async () => {
    const user = userEvent.setup();
    renderWith({});
    const command = screen.getByTestId('pi-tasks-command');
    await user.type(command, 'echo "oops');
    await user.click(screen.getByTestId('pi-tasks-start'));
    expect(screen.getByTestId('pi-tasks-form-error').textContent).toContain('引号未闭合');
    expect(startSpy).not.toHaveBeenCalled();

    await user.clear(command);
    await user.click(screen.getByTestId('pi-tasks-start'));
    expect(screen.getByTestId('pi-tasks-form-error').textContent).toContain('命令不能为空');
    expect(startSpy).not.toHaveBeenCalled();
  });

  it('只读模式或没有选中项目时启动/取消按钮禁用', () => {
    renderWith({ readonly: true });
    expect(screen.getByTestId('pi-tasks-start')).toBeDisabled();
    expect(screen.getByTestId('pi-task-cancel-task-run')).toBeDisabled();

    snapshotSpy.mockReturnValue(stateWith({ activeProjectId: '', projects: [] }));
    render(<TasksScreen />);
    const starts = screen.getAllByTestId('pi-tasks-start');
    expect(starts[starts.length - 1]).toBeDisabled();
  });
});
