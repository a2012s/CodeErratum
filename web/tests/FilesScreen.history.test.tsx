/**
 * 文件抽屉「历史」页签：分支切换 + 提交历史。
 *
 * 守的口径：
 * 1. 当前分支明确标出，当前分支的切换按钮禁用（切自己没意义）；
 * 2. 其它分支点「切换」调 checkoutBranch(name)，新建分支调 checkoutBranch(name, true)
 *    并在成功后清空输入；
 * 3. 只读模式不渲染新建分支输入，切换按钮禁用；
 * 4. branchesError（工作区脏被拒）与提交历史条目都要真的渲染出来。
 */
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { FilesScreen } from '../src/components/FilesScreen';
import { appModel, type AppState } from '../src/state/model';

const baseState: AppState = appModel.getSnapshot();

let snapshotSpy: MockInstance;
let checkoutSpy: MockInstance;

const branches = {
  projectId: 'proj-1',
  current: 'main',
  detached: false,
  head: '2a576a1',
  branches: [
    { name: 'main', current: true, upstream: 'origin/main', head: '2a576a1' },
    { name: 'feature/usage', current: false, upstream: null, head: 'e845898' },
  ],
};

const gitLog = [
  { sha: '2a576a1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', shortSha: '2a576a1', author: 'gugu', date: '2027-01-01T09:00:00+08:00', subject: 'docs: 分支保护' },
  { sha: 'e845898bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', shortSha: 'e845898', author: 'gugu', date: '2027-01-01T08:00:00+08:00', subject: 'feat: 用量汇总' },
];

function stateWith(patch: Partial<AppState>): AppState {
  return {
    ...baseState,
    activeProjectId: 'proj-1',
    filesOpen: true,
    filesTab: 'history',
    readonly: false,
    changesAction: null,
    branches,
    branchesLoading: false,
    branchesError: null,
    gitLog,
    gitLogLoading: false,
    gitLogError: null,
    ...patch,
  };
}

function renderWith(patch: Partial<AppState>): void {
  snapshotSpy.mockReturnValue(stateWith(patch));
  render(<FilesScreen />);
}

beforeEach(() => {
  snapshotSpy = vi.spyOn(appModel, 'getSnapshot');
  checkoutSpy = vi.spyOn(appModel, 'checkoutBranch').mockResolvedValue(true);
  vi.spyOn(appModel, 'loadBranches').mockResolvedValue();
  vi.spyOn(appModel, 'loadGitLog').mockResolvedValue();
  vi.spyOn(appModel, 'setFilesTab').mockImplementation(() => undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('历史页签：分支切换', () => {
  it('标出当前分支，当前分支的切换按钮禁用', () => {
    renderWith({});
    expect(screen.getByTestId('pi-branch-head').textContent).toContain('当前分支：main');
    expect(screen.getByTestId('pi-branch-head').textContent).toContain('2a576a1');
    expect(screen.getByTestId('pi-branch-switch-main')).toBeDisabled();
    expect(screen.getByTestId('pi-branch-switch-feature/usage')).toBeEnabled();
  });

  it('点其它分支的「切换」只带分支名，不新建', async () => {
    const user = userEvent.setup();
    renderWith({});
    await user.click(screen.getByTestId('pi-branch-switch-feature/usage'));
    expect(checkoutSpy).toHaveBeenCalledWith('feature/usage');
  });

  it('新建分支：输入为空时禁用，点按钮传 create=true 并在成功后清空输入', async () => {
    const user = userEvent.setup();
    renderWith({});
    const createButton = screen.getByTestId('pi-branch-create');
    expect(createButton).toBeDisabled();
    const input = screen.getByTestId('pi-branch-new-name');
    await user.type(input, 'feat/new-ui');
    expect(createButton).toBeEnabled();
    await user.click(createButton);
    expect(checkoutSpy).toHaveBeenCalledWith('feat/new-ui', true);
    await vi.waitFor(() => expect((input as HTMLInputElement).value).toBe(''));
  });

  it('只读模式不显示新建分支输入，切换按钮禁用', () => {
    renderWith({ readonly: true });
    expect(screen.queryByTestId('pi-branch-new-name')).toBeNull();
    expect(screen.getByTestId('pi-branch-switch-feature/usage')).toBeDisabled();
  });

  it('工作区脏被拒时把 branchesError 渲染出来', () => {
    renderWith({ branchesError: '工作区有未提交改动，已拒绝切换分支；请先提交或还原。' });
    expect(screen.getByText('工作区有未提交改动，已拒绝切换分支；请先提交或还原。')).toBeInTheDocument();
  });
});

describe('历史页签：提交历史', () => {
  it('按服务端顺序渲染提交说明、短 SHA 与作者', () => {
    renderWith({});
    const list = screen.getByTestId('pi-commit-log');
    expect(list.textContent).toContain('docs: 分支保护');
    expect(list.textContent).toContain('feat: 用量汇总');
    expect(list.textContent).toContain('2a576a1');
    expect(list.textContent).toContain('gugu');
  });

  it('空仓库给出空态文案而不是空白', () => {
    renderWith({ gitLog: [] });
    expect(screen.getByText('还没有提交。')).toBeInTheDocument();
  });
});

describe('历史页签：边界态', () => {
  it('detached HEAD 时当前分支位置显示占位文案而不是空白', () => {
    renderWith({
      branches: { ...branches, current: null, detached: true, head: null, branches: [] },
    });
    expect(screen.getByTestId('pi-branch-head').textContent).toContain('（detached HEAD）');
    expect(screen.getByTestId('pi-branch-head').textContent).toContain('HEAD —');
    expect(screen.getByText(/还没有任何分支/)).toBeInTheDocument();
  });

  it('读取中提示与提交历史错误提示都渲染出来，且读取中不显示「还没有提交。」', () => {
    renderWith({
      branches: null,
      branchesLoading: true,
      gitLog: [],
      gitLogLoading: true,
      gitLogError: null,
    });
    expect(screen.getByText('读取中…')).toBeInTheDocument();
    expect(screen.queryByText('还没有提交。')).toBeNull();

    snapshotSpy.mockReturnValue(stateWith({ gitLog: [], gitLogLoading: false, gitLogError: '读取提交历史失败' }));
    const { container } = render(<FilesScreen />);
    expect(screen.getAllByText('读取提交历史失败').length).toBeGreaterThan(0);
    expect(container).toBeTruthy();
  });

  it('「改动」页签顶部展示当前分支，点「切换 / 历史」跳到历史页签', async () => {
    const user = userEvent.setup();
    const setTab = vi.spyOn(appModel, 'setFilesTab').mockImplementation(() => undefined);
    renderWith({ filesTab: 'diff' });
    expect(screen.getByTestId('pi-branch-current').textContent).toContain('main');
    await user.click(screen.getByTestId('pi-branch-open-history'));
    expect(setTab).toHaveBeenCalledWith('history');
  });

  it('「改动」页签里 detached HEAD 也显示占位文案', () => {
    renderWith({ filesTab: 'diff', branches: { ...branches, current: null, detached: true } });
    expect(screen.getByTestId('pi-branch-current').textContent).toContain('（detached HEAD）');
  });

  it('刷新按钮同时重新拉分支与提交历史', async () => {
    const user = userEvent.setup();
    const loadBranches = vi.spyOn(appModel, 'loadBranches').mockResolvedValue();
    const loadGitLog = vi.spyOn(appModel, 'loadGitLog').mockResolvedValue();
    renderWith({});
    await user.click(screen.getByTestId('pi-history-refresh'));
    expect(loadBranches).toHaveBeenCalled();
    expect(loadGitLog).toHaveBeenCalled();
  });
});
