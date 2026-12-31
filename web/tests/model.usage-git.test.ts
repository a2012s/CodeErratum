/**
 * 分支切换 / 提交历史 / 用量汇总 的状态层动作（model.ts）。
 *
 * 断言三件事：请求打到哪、状态怎么变、被服务端拒绝时用户看到什么。
 * 重点锁「工作区脏被拒（409 GIT_WORKTREE_DIRTY）」这条：不能当成功提示，
 * 也不能静默吞掉——必须给出能指导下一步（先提交或还原）的可见提示。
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

const branchPayload = {
  projectId: 'proj-a',
  current: 'feature/x',
  detached: false,
  head: 'abc1234',
  previous: 'main',
  created: true,
  branches: [
    { name: 'feature/x', current: true, upstream: null, head: 'abc1234' },
    { name: 'main', current: false, upstream: null, head: 'def5678' },
  ],
};

const usageSummary = {
  generatedAt: '2027-01-01T10:00:00+08:00',
  timezone: 'Asia/Shanghai',
  days: 30,
  startDate: '2026-12-03',
  endDate: '2027-01-01',
  today: { date: '2027-01-01', input: 1, output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: 2, cost: 0, messages: 1, cacheHitRate: 0 },
  range: { input: 1, output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: 2, cost: 0, messages: 1, cacheHitRate: 0 },
  byDay: [],
  byModel: [],
  scan: { files: 1, skipped: 0 },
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
  if (url.includes('/api/git/branches')) return json({ ...branchPayload, current: 'main', branches: [{ name: 'main', current: true, upstream: null, head: 'def5678' }] });
  if (url.includes('/api/git/log')) return json({ projectId: 'proj-a', current: 'main', detached: false, head: 'def5678', commits: [] });
  if (url.includes('/api/git/changes')) return json({ files: [] });
  if (url.includes('/api/git/checkout') && init?.method === 'POST') return json(branchPayload);
  if (url.includes('/api/usage/summary')) return json(usageSummary);
  return json({});
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('分支与历史动作', () => {
  it('loadBranches 填充 branches；非 git 仓库给出明确文案', async () => {
    const { model } = await bootModel(defaultHandler);
    await model.loadBranches();
    expect(model.getSnapshot().branches?.current).toBe('main');

    const { model: other } = await bootModel((url) => {
      if (url.includes('/api/projects')) return json({ items: projects });
      if (url.includes('/api/git/branches')) return json({ error: { code: 'GIT_NOT_REPO', message: '不是 git 仓库' } }, 409);
      return json({});
    });
    await other.loadBranches();
    expect(other.getSnapshot().branches).toBeNull();
    expect(other.getSnapshot().branchesError).toBe('该项目不是 git 仓库，分支与历史不可用。');
  });

  it('checkoutBranch 新建分支：POST 带 create=true，成功后刷新分支/改动/历史并提示', async () => {
    const { model, calls } = await bootModel((url, method, init) => {
      if (url.includes('/api/git/branches')) {
        return json({ ...branchPayload, current: 'main', branches: [{ name: 'main', current: true, upstream: null, head: 'def5678' }] });
      }
      if (url.includes('/api/git/checkout') && init?.method === 'POST') return json(branchPayload);
      if (url.includes('/api/git/log')) return json({ projectId: 'proj-a', current: 'feature/x', detached: false, head: 'abc1234', commits: [] });
      return defaultHandler(url, method, init);
    });
    const ok = await model.checkoutBranch(' feature/x ', true);
    expect(ok).toBe(true);
    const checkout = calls.find((call) => call.url.includes('/api/git/checkout'));
    expect(checkout?.method).toBe('POST');
    expect(checkout?.body).toEqual({ projectId: 'proj-a', branch: 'feature/x', create: true });
    expect(model.getSnapshot().branches?.current).toBe('feature/x');
    expect(model.getSnapshot().toast).toEqual({ kind: 'info', text: '已新建并切换到 feature/x' });
    expect(calls.some((call) => call.url.includes('/api/git/changes'))).toBe(true);
    expect(calls.some((call) => call.url.includes('/api/git/log'))).toBe(true);
    expect(model.getSnapshot().changesAction).toBeNull();
  });

  it('工作区脏被拒（409 GIT_WORKTREE_DIRTY）：不当成功、给下一步提示、不刷新', async () => {
    const { model, calls } = await bootModel((url, method, init) => {
      if (url.includes('/api/git/checkout')) {
        return json(
          {
            error: {
              code: 'GIT_WORKTREE_DIRTY',
              message: '工作区有 2 处未提交改动，已拒绝切换分支；请先提交或还原。',
              details: { branch: 'main', count: 2, paths: ['a.ts', 'b.ts'] },
            },
          },
          409,
        );
      }
      return defaultHandler(url, method, init);
    });
    const ok = await model.checkoutBranch('main');
    expect(ok).toBe(false);
    expect(model.getSnapshot().toast?.kind).toBe('error');
    expect(model.getSnapshot().toast?.text).toContain('2 处未提交改动');
    expect(model.getSnapshot().branchesError).toBe('工作区有未提交改动，已拒绝切换分支；请先提交或还原。');
    expect(model.getSnapshot().changesAction).toBeNull();
    expect(calls.filter((call) => call.url.includes('/api/git/checkout'))).toHaveLength(1);
  });

  it('只读模式与空分支名：不发请求直接拒绝', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    expect(await model.checkoutBranch('   ')).toBe(false);
    expect(model.getSnapshot().toast).toEqual({ kind: 'error', text: '分支名不能为空。' });

    const { model: readonlyModel, calls: readonlyCalls } = await bootModel(defaultHandler);
    readonlyModel.ingestFrame({ type: 'hello.ack', mode: 'readonly', serverVersion: '0.4.4', sessionId: 's-1' } as never);
    expect(readonlyModel.getSnapshot().readonly).toBe(true);
    expect(await readonlyModel.checkoutBranch('main')).toBe(false);
    expect(readonlyModel.getSnapshot().toast).toEqual({ kind: 'error', text: '只读模式下不能切换分支。' });
    expect(calls.some((call) => call.url.includes('/checkout'))).toBe(false);
    expect(readonlyCalls.some((call) => call.url.includes('/checkout'))).toBe(false);
  });

  it('loadGitLog 拉提交并用返回的 current/head 校正 branches', async () => {
    const { model } = await bootModel((url) => {
      if (url.includes('/api/projects')) return json({ items: projects });
      if (url.includes('/api/git/branches')) {
        return json({ ...branchPayload, current: 'main', branches: [{ name: 'main', current: true, upstream: null, head: 'old' }] });
      }
      if (url.includes('/api/git/log')) {
        return json({
          projectId: 'proj-a',
          current: 'main',
          detached: false,
          head: 'newhead',
          commits: [{ sha: 'newhead000', shortSha: 'newhead', author: 'gugu', date: '2027-01-01T08:00:00+08:00', subject: '最新提交' }],
        });
      }
      return json({});
    });
    await model.loadBranches();
    await model.loadGitLog();
    expect(model.getSnapshot().gitLog[0].subject).toBe('最新提交');
    expect(model.getSnapshot().branches?.head).toBe('newhead');
  });
});

describe('用量面板动作', () => {
  it('openUsage 拉 summary；setUsageDays 按新区间重拉', async () => {
    const { model, calls } = await bootModel(defaultHandler);
    model.openUsage();
    expect(model.getSnapshot().usageOpen).toBe(true);
    await vi.waitFor(() => expect(model.getSnapshot().usage?.days).toBe(30));
    expect(calls.some((call) => call.url.includes('/api/usage/summary') && call.url.includes('days=30'))).toBe(true);

    model.setUsageDays(7);
    await vi.waitFor(() => expect(calls.some((call) => call.url.includes('/api/usage/summary') && call.url.includes('days=7'))).toBe(true));
    expect(model.getSnapshot().usageDays).toBe(7);
  });

  it('loadUsage 失败留下 usageError，关掉面板不影响错误态清理', async () => {
    const { model } = await bootModel((url) => {
      if (url.includes('/api/projects')) return json({ items: projects });
      if (url.includes('/api/usage/summary')) return json({ error: { code: 'INTERNAL_ERROR', message: '扫描失败' } }, 500);
      return json({});
    });
    await model.loadUsage();
    expect(model.getSnapshot().usage).toBeNull();
    expect(model.getSnapshot().usageError).toBe('扫描失败（INTERNAL_ERROR）');
    expect(model.getSnapshot().usageLoading).toBe(false);
  });

  it('exportUsage 带 Authorization 拉 csv 并触发下载与提示', async () => {
    const revoked: string[] = [];
    const createSpy = vi.fn(() => 'blob:usage-csv');
    Object.defineProperty(URL, 'createObjectURL', { value: createSpy, configurable: true, writable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn((url: string) => revoked.push(url)), configurable: true, writable: true });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    const { model, calls } = await bootModel((url, method, init) => {
      if (url.includes('/api/usage/export')) {
        return new Response('date,input\n2027-01-01,1\n', {
          status: 200,
          headers: {
            'Content-Type': 'text/csv; charset=utf-8',
            'Content-Disposition': 'attachment; filename="pimac-usage-2027-01-01.csv"',
          },
        });
      }
      return defaultHandler(url, method, init);
    });
    const ok = await model.exportUsage('csv');
    expect(ok).toBe(true);
    expect(calls.some((call) => call.url.includes('/api/usage/export') && call.url.includes('format=csv'))).toBe(true);
    expect(clickSpy).toHaveBeenCalled();
    expect(model.getSnapshot().toast).toEqual({ kind: 'info', text: '已导出 pimac-usage-2027-01-01.csv' });
    expect(revoked).toContain('blob:usage-csv');
    clickSpy.mockRestore();
  });
});
