/**
 * 后台任务状态层：能力探测（B5 UI 入口只在扩展存在时出现）、启动/取消/刷新、
 * task.updated 事件刷新、只读阻断与失败提示。
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppModel } from '../src/state/model';
import type { Connection } from '../src/lib/connection';

const connection: Connection = { baseUrl: 'http://127.0.0.1:8787', token: 't0', deviceName: 'phone' };
const projects = [{ projectId: 'proj-a', name: 'A', path: '/tmp/a' }];

function json(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), { status, headers: { 'Content-Type': 'application/json' } });
}

interface Call {
  url: string;
  method: string;
  body: Record<string, unknown>;
}

function stubFetch(handler: (url: string, method: string, init?: RequestInit) => Response): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: unknown, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      const body = (() => {
        try {
          return JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        } catch {
          return {};
        }
      })();
      calls.push({ url, method, body });
      return handler(url, method, init);
    }),
  );
  return calls;
}

const sampleTask = {
  taskId: 'task-1',
  projectId: 'proj-a',
  title: 'pytest',
  argv: ['python3', '-m', 'pytest', '-q'],
  status: 'running',
  exitCode: null,
  pid: 123,
  outputTail: 'collecting...',
  outputBytes: 12,
};

async function bootModel(
  handler: (url: string, method: string, init?: RequestInit) => Response,
  capabilities: Record<string, boolean> = { backgroundTasks: true },
): Promise<{ model: AppModel; calls: Call[] }> {
  const calls = stubFetch(handler);
  const model = new AppModel();
  // 不动真 WebSocket：直接把握手后的状态放进模型（与 model.frames.test.ts 同口径）。
  (model as unknown as { patch: (p: Record<string, unknown>) => void }).patch({
    connection,
    projects,
    activeProjectId: 'proj-a',
    ack: { type: 'hello.ack', mode: 'full', serverVersion: '0.4.4', capabilities },
  });
  return { model, calls };
}

function defaultHandler(url: string, method: string): Response {
  if (url.includes('/api/projects')) return json({ items: projects });
  if (url.includes('/api/tasks/task-1/cancel') && method === 'POST') return json({ ...sampleTask, status: 'cancelled', cancelRequested: true });
  if (url.includes('/api/tasks') && method === 'POST') return json(sampleTask);
  if (url.includes('/api/tasks')) return json({ items: [sampleTask] });
  return json({});
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('能力探测与入口', () => {
  it('hello.ack 带 backgroundTasks=true 时 hasBackgroundTasks 为真', async () => {
    const { model } = await bootModel(defaultHandler);
    expect(model.hasBackgroundTasks()).toBe(true);
  });

  it('服务端未声明能力时 openTasks 不发请求也不打开面板', async () => {
    const { model, calls } = await bootModel(defaultHandler, { session: true, turn: true, stream: true, ui: true });
    expect(model.hasBackgroundTasks()).toBe(false);
    model.openTasks();
    expect(model.getSnapshot().tasksOpen).toBe(false);
    expect(model.getSnapshot().toast?.kind).toBe('error');
    expect(calls.some((call) => call.url.includes('/api/tasks'))).toBe(false);
  });
});

describe('后台任务动作', () => {
  it('openTasks 拉列表并写入状态；closeTasks 关闭', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    model.openTasks();
    await vi.waitFor(() => expect(model.getSnapshot().tasksLoading).toBe(false));
    const state = model.getSnapshot();
    expect(state.tasksOpen).toBe(true);
    expect(state.tasks.map((task) => task.taskId)).toEqual(['task-1']);
    expect(state.tasksError).toBeNull();
    expect(calls.some((call) => call.url.endsWith('/api/tasks') && call.method === 'GET')).toBe(true);
    model.closeTasks();
    expect(model.getSnapshot().tasksOpen).toBe(false);
  });

  it('loadTasks 失败落 tasksError 并结束 loading', async () => {
    const { model } = await bootModel((url) => {
      if (url.includes('/api/projects')) return json({ items: projects });
      if (url.includes('/api/tasks')) return json({ error: { code: 'INTERNAL_ERROR', message: '读取任务失败' } }, 500);
      return json({});
    });
    await model.loadTasks();
    const state = model.getSnapshot();
    expect(state.tasksLoading).toBe(false);
    expect(state.tasksError).toContain('读取任务失败');
  });

  it('startBackgroundTask 以 activeProjectId 发 argv 请求并刷新列表', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    const ok = await model.startBackgroundTask('跑单测', ['python3', '-m', 'pytest', '-q']);
    expect(ok).toBe(true);
    const post = calls.find((call) => call.url.endsWith('/api/tasks') && call.method === 'POST');
    expect(post?.body).toEqual({ projectId: 'proj-a', title: '跑单测', argv: ['python3', '-m', 'pytest', '-q'] });
    expect(model.getSnapshot().tasksInFlight).toBe(false);
    expect(model.getSnapshot().toast?.text).toContain('已启动后台任务');
    expect(model.getSnapshot().tasks).toHaveLength(1);
  });

  it('startBackgroundTask 空 argv / 无项目 / 只读都拒绝且不发请求', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    expect(await model.startBackgroundTask('x', [])).toBe(false);
    (model as unknown as { patch: (p: Record<string, unknown>) => void }).patch({ projects: [], activeProjectId: '' });
    expect(await model.startBackgroundTask('x', ['echo'])).toBe(false);
    (model as unknown as { patch: (p: Record<string, unknown>) => void }).patch({ projects, activeProjectId: 'proj-a', readonly: true });
    expect(await model.startBackgroundTask('x', ['echo'])).toBe(false);
    expect(calls.some((call) => call.url.includes('/api/tasks'))).toBe(false);
  });

  it('startBackgroundTask 失败落 tasksError 与错误 toast', async () => {
    const { model } = await bootModel((url, method) => {
      if (url.includes('/api/projects')) return json({ items: projects });
      if (url.includes('/api/tasks') && method === 'POST') {
        return json({ error: { code: 'BAD_REQUEST', message: '找不到可执行文件：nope' } }, 400);
      }
      return json({ items: [] });
    });
    const ok = await model.startBackgroundTask('x', ['nope']);
    expect(ok).toBe(false);
    expect(model.getSnapshot().tasksError).toContain('找不到可执行文件');
    expect(model.getSnapshot().toast?.kind).toBe('error');
    expect(model.getSnapshot().tasksInFlight).toBe(false);
  });

  it('cancelBackgroundTask 发 cancel 请求并刷新，只读拒绝', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    expect(await model.cancelBackgroundTask('task-1')).toBe(true);
    expect(calls.some((call) => call.url.includes('/api/tasks/task-1/cancel') && call.method === 'POST')).toBe(true);
    expect(model.getSnapshot().toast?.text).toContain('已请求取消');

    const before = calls.length;
    (model as unknown as { patch: (p: Record<string, unknown>) => void }).patch({ readonly: true });
    expect(await model.cancelBackgroundTask('task-1')).toBe(false);
    expect(calls.length).toBe(before);
  });

  it('面板打开时收到 task.updated 事件会重新拉列表；面板关闭时不拉', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    const before = calls.filter((call) => call.url.endsWith('/api/tasks')).length;
    model.ingestFrame({ type: 'event', event: 'task.updated', projectId: 'proj-a', payload: sampleTask } as never);
    await Promise.resolve();
    expect(calls.filter((call) => call.url.endsWith('/api/tasks')).length).toBe(before);

    model.openTasks();
    await vi.waitFor(() => expect(model.getSnapshot().tasksLoading).toBe(false));
    const opened = calls.filter((call) => call.url.endsWith('/api/tasks')).length;
    model.ingestFrame({ type: 'event', event: 'task.updated', projectId: 'proj-a', payload: sampleTask } as never);
    await vi.waitFor(() => expect(calls.filter((call) => call.url.endsWith('/api/tasks')).length).toBe(opened + 1));
  });
});
