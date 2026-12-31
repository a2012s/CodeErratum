import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../src/App';
import { appModel, type AppState } from '../src/state/model';
import type { Connection } from '../src/lib/connection';

/**
 * 外壳（App）与连接页（ConnectScreen）的渲染测试。
 *
 * 这两个文件之前行覆盖 0：外壳里挂的「只读横幅 / 崩溃收件箱 / 断线重试 / toast」
 * 全是没有组件级用例的胶水代码，协议字段一改名，界面可能整块不显示而门禁全绿。
 * 这里钉住「状态 → 界面元素」的映射，以及按钮点击确实打到了对应动作。
 */

const baseState: AppState = appModel.getSnapshot();

const connection: Connection = {
  baseUrl: 'http://127.0.0.1:8787',
  token: 'token-abc',
  deviceName: 'PiMac PWA',
};

let snapshotSpy: MockInstance;
let store: Record<string, MockInstance> = {};

function stateWith(patch: Partial<AppState>): AppState {
  return {
    ...baseState,
    ...patch,
  };
}

function renderApp(patch: Partial<AppState>): void {
  snapshotSpy.mockReturnValue(stateWith(patch));
  render(<App />);
}

function spy(name: keyof typeof appModel, impl?: (...args: unknown[]) => unknown): MockInstance {
  const instance = vi.spyOn(appModel, name as never) as unknown as MockInstance;
  instance.mockImplementation((impl ?? (() => undefined)) as never);
  store[name as string] = instance;
  return instance;
}

beforeEach(() => {
  snapshotSpy = vi.spyOn(appModel, 'getSnapshot');
  store = {};
  spy('openSessions');
  spy('openFiles');
  spy('disconnect');
  spy('retry');
  spy('restartRuntime');
  spy('dismissToast');
  spy('connect');
  spy('claimPairCode', () => Promise.resolve());
  spy('requestPairCode', () => Promise.resolve());
  spy('clearPairState');
});

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
});

describe('App 未连接时落到连接页', () => {
  it('没有 connection 时渲染 ConnectScreen，不渲染主界面', () => {
    renderApp({ connection: null, status: 'idle' });
    expect(screen.getByRole('heading', { name: 'PiMac 手机端' })).toBeInTheDocument();
    expect(screen.queryByTestId('pi-status')).toBeNull();
  });

  it('有 connection 但 status 仍是 idle 时同样停在连接页（避免半连接状态露出空壳）', () => {
    renderApp({ connection, status: 'idle' });
    expect(screen.getByRole('heading', { name: 'PiMac 手机端' })).toBeInTheDocument();
    expect(screen.queryByTestId('pi-status')).toBeNull();
  });
});

describe('App 已连接时的外壳', () => {
  it('顶栏展示项目名与会话标题，状态点带 status 属性', () => {
    renderApp({
      connection,
      status: 'connected',
      activeProjectId: 'proj-1',
      projects: [{ projectId: 'proj-1', name: 'PiMac', path: '/Users/gugu/codes/PiMac' }],
      sessions: [{ sessionId: 's-1', title: '检查点收口', updatedAt: 1766300000, messageCount: 4 }],
      activeSessionId: 's-1',
    });
    expect(screen.getByText('PiMac')).toBeInTheDocument();
    expect(screen.getByText('检查点收口')).toBeInTheDocument();
    expect(screen.getByTestId('pi-status')).toHaveAttribute('data-status', 'connected');
  });

  it('项目未登记时回落到 projectId，会话未选中时显示「新会话」', () => {
    renderApp({ connection, status: 'connected', activeProjectId: 'proj-x', projects: [], sessions: [] });
    expect(screen.getByText('proj-x')).toBeInTheDocument();
    expect(screen.getByText('新会话')).toBeInTheDocument();
  });

  it('只读模式出横幅', () => {
    renderApp({ connection, status: 'connected', readonly: true });
    expect(screen.getByTestId('pi-readonly-banner')).toBeInTheDocument();
  });

  it('非只读不出横幅', () => {
    renderApp({ connection, status: 'connected', readonly: false });
    expect(screen.queryByTestId('pi-readonly-banner')).toBeNull();
  });

  it('收件箱有崩溃 runtime 时列出重启按钮，点击带 projectId 调 restartRuntime', async () => {
    const user = userEvent.setup();
    renderApp({
      connection,
      status: 'connected',
      inbox: {
        counts: { permissions: 0, crashed: 1 },
        permissions: [],
        crashed: [{ projectId: 'proj-9', name: 'PiMac-web' }],
      } as unknown as AppState['inbox'],
    });
    expect(screen.getByText('收件箱：1 个会话已崩溃')).toBeInTheDocument();
    await user.click(screen.getByTestId('pi-restart-proj-9'));
    expect(store.restartRuntime).toHaveBeenCalledWith('proj-9');
  });

  it('崩溃收件箱未展开为空时不渲染', () => {
    renderApp({
      connection,
      status: 'connected',
      inbox: { counts: { permissions: 0, crashed: 0 }, permissions: [], crashed: [] } as unknown as AppState['inbox'],
    });
    expect(screen.queryByTestId('pi-inbox-crashed')).toBeNull();
  });

  it('断线时出警告横幅，重试按钮调到 retry', async () => {
    const user = userEvent.setup();
    renderApp({ connection, status: 'reconnecting', statusDetail: '第 2 次重连' });
    expect(screen.getByText(/重连中 · 第 2 次重连/)).toBeInTheDocument();
    expect(screen.getByText(/按 lastSeq 补发缺口/)).toBeInTheDocument();
    await user.click(screen.getByText('立即重试'));
    expect(store.retry).toHaveBeenCalledTimes(1);
  });

  it('已连接时不出断线横幅', () => {
    renderApp({ connection, status: 'connected' });
    expect(screen.queryByText('立即重试')).toBeNull();
  });

  it('toast 存在时可点击关闭', async () => {
    const user = userEvent.setup();
    renderApp({ connection, status: 'connected', toast: { kind: 'info', text: '已删除该检查点' } });
    await user.click(screen.getByText('已删除该检查点'));
    expect(store.dismissToast).toHaveBeenCalledTimes(1);
  });

  it('顶栏三个入口分别打到会话/文件/断开', async () => {
    const user = userEvent.setup();
    renderApp({ connection, status: 'connected' });
    await user.click(screen.getByTestId('pi-sessions'));
    await user.click(screen.getByTestId('pi-files'));
    await user.click(screen.getByTestId('pi-disconnect'));
    expect(store.openSessions).toHaveBeenCalledWith(true);
    expect(store.openFiles).toHaveBeenCalledTimes(1);
    expect(store.disconnect).toHaveBeenCalledTimes(1);
  });
});

describe('ConnectScreen token 模式', () => {
  it('token 为空时不发起连接并给出行内错误', async () => {
    const user = userEvent.setup();
    renderApp({ connection: null, status: 'idle' });
    await user.click(screen.getByTestId('pi-connect'));
    expect(store.connect).not.toHaveBeenCalled();
    expect(screen.getByText('请填写 token（在 Mac 端 PiMac 设置或 token 文件中查看）')).toBeInTheDocument();
  });

  it('填了地址与 token 后提交，地址被规范化为可请求的 baseUrl', async () => {
    const user = userEvent.setup();
    renderApp({ connection: null, status: 'idle' });
    await user.type(screen.getByTestId('pi-address'), '192.168.1.20:8787');
    await user.type(screen.getByTestId('pi-token'), '  secret-token  ');
    await user.click(screen.getByTestId('pi-connect'));
    expect(store.connect).toHaveBeenCalledTimes(1);
    const payload = store.connect.mock.calls[0][0] as Connection;
    expect(payload.baseUrl).toContain('192.168.1.20:8787');
    // token 前后空白必须去掉，粘贴带换行时最容易带上
    expect(payload.token).toBe('secret-token');
    expect(payload.deviceName).toBe('PiMac PWA');
  });

  it('连接中（connecting）时按钮禁用并显示「连接中…」', () => {
    renderApp({ connection: null, status: 'connecting' });
    const button = screen.getByTestId('pi-connect');
    expect(button).toBeDisabled();
    expect(button).toHaveTextContent('连接中…');
  });

  it('statusDetail 一并展示，便于判断失败原因', () => {
    renderApp({ connection: null, status: 'closed', statusDetail: '握手被拒绝：token 无效' });
    expect(screen.getByText('握手被拒绝：token 无效')).toBeInTheDocument();
  });
});

describe('ConnectScreen 配对码模式', () => {
  it('切到配对码页签后展示配对码输入框', async () => {
    const user = userEvent.setup();
    renderApp({ connection: null, status: 'idle' });
    await user.click(screen.getByTestId('pi-tab-pair'));
    expect(screen.getByTestId('pi-pair-code')).toBeInTheDocument();
    expect(screen.queryByTestId('pi-token')).toBeNull();
  });

  it('配对码为空时提交只报错，不发请求', async () => {
    const user = userEvent.setup();
    renderApp({ connection: null, status: 'idle' });
    await user.click(screen.getByTestId('pi-tab-pair'));
    await user.click(screen.getByTestId('pi-connect'));
    expect(store.claimPairCode).not.toHaveBeenCalled();
    expect(screen.getByText('请填写 Mac 端显示的一次性配对码')).toBeInTheDocument();
  });

  it('填了配对码后提交正常请求', async () => {
    const user = userEvent.setup();
    renderApp({ connection: null, status: 'idle' });
    await user.click(screen.getByTestId('pi-tab-pair'));
    await user.type(screen.getByTestId('pi-pair-code'), ' 123456 ');
    await user.click(screen.getByTestId('pi-connect'));
    expect(store.claimPairCode).toHaveBeenCalledTimes(1);
    expect(store.claimPairCode.mock.calls[0][1]).toBe('123456');
  });

  it('pair.message 与生成的配对码都有渲染，失败态可关闭提示', async () => {
    const user = userEvent.setup();
    renderApp({
      connection: null,
      status: 'idle',
      pair: {
        phase: 'failed',
        message: '配对请求已过期',
        newCode: { code: '654321', expiresAt: 1766303600, pairingId: 'p-1' } as AppState['pair']['newCode'],
      },
    });
    expect(screen.getByText('配对请求已过期')).toBeInTheDocument();
    expect(screen.getByText('654321')).toBeInTheDocument();
    await user.click(screen.getByText('关闭提示'));
    expect(store.clearPairState).toHaveBeenCalledTimes(1);
  });
});

describe('App 顶栏后台任务入口（B5 能力门控）', () => {
  const connected = {
    connection,
    status: 'connected' as const,
    activeProjectId: 'proj-1',
    projects: [{ projectId: 'proj-1', name: 'PiMac', path: '/tmp/pimac' }],
  };

  it('hello.ack 未声明 backgroundTasks 时不渲染入口按钮', () => {
    renderApp({ ...connected, ack: { type: 'hello.ack', protocolVersion: '1.0', serverVersion: '0.4.4', mode: 'full', capabilities: { session: true } } });
    expect(screen.queryByTestId('pi-tasks')).toBeNull();
  });

  it('声明 backgroundTasks=true 时渲染入口按钮，点击调用 openTasks', async () => {
    spy('openTasks');
    const user = userEvent.setup();
    renderApp({
      ...connected,
      ack: {
        type: 'hello.ack',
        protocolVersion: '1.0',
        serverVersion: '0.4.4',
        mode: 'full',
        capabilities: { session: true, backgroundTasks: true },
      },
    });
    expect(screen.getByTestId('pi-tasks')).toBeInTheDocument();
    await user.click(screen.getByTestId('pi-tasks'));
    expect(store.openTasks).toHaveBeenCalledTimes(1);
  });
});
