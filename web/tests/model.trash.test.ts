/**
 * 会话回收站的状态层动作（model.ts）。
 *
 * 断言四件事：请求打到哪、状态怎么变、真删前必须经过预览、只读/失败时用户看到什么。
 * 重点锁「真删授权链」：没有带可删条目的预览就不允许发 `dryRun:false`。
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppModel } from '../src/state/model';
import type { Connection } from '../src/lib/connection';

const connection: Connection = { baseUrl: 'http://127.0.0.1:8787', token: 't0', deviceName: 'phone' };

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

const projects = [{ projectId: 'proj-a', name: 'A', path: '/tmp/a' }];

const trashPayload = {
  items: [
    { path: '/tmp/sessions/_trash/old.jsonl', size: 512, updatedAt: 100 },
    { path: '/tmp/sessions/_trash/new.jsonl', size: 2048, updatedAt: 300 },
  ],
  stats: {
    count: 2,
    bytes: 2560,
    oldestAt: 100,
    newestAt: 300,
    overLimit: false,
    limits: { maxBytes: 512 * 1024 * 1024, maxEntries: 500, maxAgeDays: 30 },
  },
};

const previewResult = {
  dryRun: true,
  scannedCount: 2,
  scannedBytes: 2560,
  removed: [{ path: '/tmp/sessions/_trash/old.jsonl', size: 512, updatedAt: 100 }],
  removedCount: 1,
  freedBytes: 512,
  keptCount: 1,
  keptBytes: 2048,
  stats: { ...trashPayload.stats, count: 1, bytes: 2048 },
};

const collectResult = {
  ...previewResult,
  dryRun: false,
  removedCount: 1,
  freedBytes: 512,
  keptCount: 1,
  stats: { ...trashPayload.stats, count: 1, bytes: 2048 },
};

async function bootModel(handler: (url: string, method: string, init?: RequestInit) => Response): Promise<{ model: AppModel; calls: Call[] }> {
  const calls = stubFetch(handler);
  const model = new AppModel();
  model.connect(connection);
  model.ingestFrame({ type: 'hello.ack', mode: 'writable', serverVersion: '0.4.4', sessionId: 's-1' } as never);
  await vi.waitFor(() => expect(model.getSnapshot().activeProjectId).toBe('proj-a'));
  return { model, calls };
}

function defaultHandler(url: string, _method: string, init?: RequestInit): Response {
  if (url.includes('/api/projects')) return json({ items: projects });
  if (url.includes('/api/sessions-trash/collect') && init?.method === 'POST') {
    const body = JSON.parse(String(init.body ?? '{}')) as { dryRun?: boolean };
    return json(body.dryRun === false ? collectResult : previewResult);
  }
  if (url.includes('/api/sessions-trash')) return json(trashPayload);
  return json({});
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('回收站读取', () => {
  it('openTrash 打开面板并拉取条目，最新在前，统计落在状态里', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    model.openTrash();
    await vi.waitFor(() => expect(model.getSnapshot().trashLoading).toBe(false));
    const state = model.getSnapshot();
    expect(state.trashOpen).toBe(true);
    expect(state.trashItems.map((entry) => entry.path)).toEqual([
      '/tmp/sessions/_trash/new.jsonl',
      '/tmp/sessions/_trash/old.jsonl',
    ]);
    expect(state.trashStats?.count).toBe(2);
    expect(state.trashPreview).toBeNull();
    expect(state.trashError).toBeNull();
    expect(calls.some((call) => call.url.endsWith('/api/sessions-trash') && call.method === 'GET')).toBe(true);
  });

  it('loadTrash 失败时落 trashError 并结束 loading', async () => {
    const { model } = await bootModel((url) => {
      if (url.includes('/api/projects')) return json({ items: projects });
      if (url.includes('/api/sessions-trash')) {
        return json({ error: { code: 'INTERNAL_ERROR', message: '读取回收站失败' } }, 500);
      }
      return json({});
    });
    await model.loadTrash();
    const state = model.getSnapshot();
    expect(state.trashLoading).toBe(false);
    expect(state.trashError).toContain('读取回收站失败');
  });

  it('closeTrash 只关面板', async () => {
    const { model } = await bootModel(defaultHandler);
    model.openTrash();
    model.closeTrash();
    expect(model.getSnapshot().trashOpen).toBe(false);
  });
});

describe('清理授权链', () => {
  it('previewTrashCollect 发 dryRun=true，落预览与最新统计，清掉上一次真删结果', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    await model.loadTrash();
    const ok = await model.previewTrashCollect();
    expect(ok).toBe(true);
    const call = calls.find((item) => item.url.includes('/api/sessions-trash/collect'));
    expect(call?.method).toBe('POST');
    expect(call?.body).toEqual({ dryRun: true });
    const state = model.getSnapshot();
    expect(state.trashPreview?.dryRun).toBe(true);
    expect(state.trashPreview?.removedCount).toBe(1);
    expect(state.trashStats?.count).toBe(1);
    expect(state.trashLastCollect).toBeNull();
    expect(state.trashInFlight).toBe(false);
  });

  it('没有预览就调 collectTrash：不发请求，给出下一步提示', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    const ok = await model.collectTrash();
    expect(ok).toBe(false);
    expect(calls.some((call) => call.url.includes('/api/sessions-trash/collect'))).toBe(false);
    expect(model.getSnapshot().toast).toEqual({ kind: 'error', text: '先做一次预览清理，确认要删的条目。' });
  });

  it('预览里没有可删条目时也不允许真删', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    model.ingestFrame({ type: 'hello.ack', mode: 'writable', serverVersion: '0.4.4', sessionId: 's-1' } as never);
    await model.previewTrashCollect();
    // 手工把预览换成 0 条候选（模拟服务端阈值内无条目）
    (model as unknown as { patch: (p: Record<string, unknown>) => void }).patch({
      trashPreview: { ...previewResult, removedCount: 0, removed: [] },
    });
    const ok = await model.collectTrash();
    expect(ok).toBe(false);
    expect(calls.filter((call) => call.url.includes('/api/sessions-trash/collect'))).toHaveLength(1);
  });

  it('有预览后 collectTrash 发 dryRun=false，刷新列表，落真删结果并提示', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    await model.loadTrash();
    await model.previewTrashCollect();
    const ok = await model.collectTrash();
    expect(ok).toBe(true);
    const posts = calls.filter((call) => call.url.includes('/api/sessions-trash/collect'));
    expect(posts.map((call) => call.body)).toEqual([{ dryRun: true }, { dryRun: false }]);
    const state = model.getSnapshot();
    expect(state.trashPreview).toBeNull();
    expect(state.trashLastCollect?.dryRun).toBe(false);
    expect(state.trashLastCollect?.removedCount).toBe(1);
    expect(state.trashInFlight).toBe(false);
    expect(state.toast).toEqual({ kind: 'info', text: '已清理 1 条回收站条目' });
    // 真删之后又拉了一次列表
    expect(calls.filter((call) => call.url.endsWith('/api/sessions-trash') && call.method === 'GET').length).toBeGreaterThanOrEqual(2);
  });

  it('只读模式下预览与真删都不发请求', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    model.ingestFrame({ type: 'hello.ack', mode: 'readonly', serverVersion: '0.4.4', sessionId: 's-1' } as never);
    expect(model.getSnapshot().readonly).toBe(true);
    expect(await model.previewTrashCollect()).toBe(false);
    expect(model.getSnapshot().toast).toEqual({ kind: 'error', text: '只读模式下不能清理回收站。' });
    expect(await model.collectTrash()).toBe(false);
    expect(calls.some((call) => call.url.includes('/api/sessions-trash/collect'))).toBe(false);
  });

  it('预览失败：落 trashError、清预览并 toast；真删失败：保留预览不丢', async () => {
    let previewAttempts = 0;
    const { model } = await bootModel((url, _method, init) => {
      if (url.includes('/api/projects')) return json({ items: projects });
      if (url.includes('/api/sessions-trash/collect') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body ?? '{}')) as { dryRun?: boolean };
        if (body.dryRun !== false) {
          previewAttempts += 1;
          if (previewAttempts === 1) return json({ error: { code: 'INTERNAL_ERROR', message: '预览炸了' } }, 500);
          return json(previewResult);
        }
        return json({ error: { code: 'READ_ONLY_MODE', message: '只读模式，不能写入。' } }, 403);
      }
      if (url.includes('/api/sessions-trash')) return json(trashPayload);
      return json({});
    });
    const first = await model.previewTrashCollect();
    expect(first).toBe(false);
    expect(model.getSnapshot().trashPreview).toBeNull();
    expect(model.getSnapshot().trashError).toContain('预览炸了');
    expect(model.getSnapshot().toast?.kind).toBe('error');
    expect(model.getSnapshot().trashInFlight).toBe(false);

    const ok = await model.previewTrashCollect();
    expect(ok).toBe(true);
    const failed = await model.collectTrash();
    expect(failed).toBe(false);
    expect(model.getSnapshot().trashPreview).not.toBeNull();
    expect(model.getSnapshot().trashError).toContain('只读模式');
    expect(model.getSnapshot().toast?.text).toContain('清理失败');
    expect(model.getSnapshot().trashInFlight).toBe(false);
  });
});
