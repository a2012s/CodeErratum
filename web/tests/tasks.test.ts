/** 后台任务纯逻辑：命令拆词（不经 shell）、状态文案与展示辅助。 */
import { describe, expect, it } from 'vitest';
import {
  isTaskRunning,
  parseCommandLine,
  taskCommandText,
  taskResultDetail,
  taskStatusLabel,
  type TaskInfo,
} from '../src/lib/tasks';

function task(patch: Partial<TaskInfo> = {}): TaskInfo {
  return {
    taskId: 'task-1',
    projectId: 'proj-a',
    title: 'demo',
    argv: ['python3', '-m', 'pytest', '-q'],
    status: 'succeeded',
    exitCode: 0,
    ...patch,
  };
}

describe('parseCommandLine', () => {
  it('按空白拆分并保留引号内空格', () => {
    expect(parseCommandLine('python3 -m pytest -q')).toEqual(['python3', '-m', 'pytest', '-q']);
    expect(parseCommandLine('/bin/sh -c "npm test && npm run build"')).toEqual(['/bin/sh', '-c', 'npm test && npm run build']);
    expect(parseCommandLine("echo 'hello world'")).toEqual(['echo', 'hello world']);
  });

  it('支持双引号内转义与反斜杠转义空格', () => {
    expect(parseCommandLine('echo "say \\"hi\\""')).toEqual(['echo', 'say "hi"']);
    expect(parseCommandLine('cmd a\\ b')).toEqual(['cmd', 'a b']);
  });

  it('引号内原样保留，空引号也产生一个空参数', () => {
    expect(parseCommandLine("printf '%s' ''")).toEqual(['printf', '%s', '']);
    expect(parseCommandLine("echo 'a\\b$c'")).toEqual(['echo', 'a\\b$c']);
  });

  it('空白输入返回空数组，未闭合引号抛错', () => {
    expect(parseCommandLine('   ')).toEqual([]);
    expect(() => parseCommandLine('echo "unterminated')).toThrow('引号未闭合');
    expect(() => parseCommandLine("echo 'oops")).toThrow('引号未闭合');
  });
});

describe('任务展示辅助', () => {
  it('状态文案覆盖四种终态与未知态', () => {
    expect(taskStatusLabel('running')).toBe('运行中');
    expect(taskStatusLabel('succeeded')).toBe('已完成');
    expect(taskStatusLabel('failed')).toBe('失败');
    expect(taskStatusLabel('cancelled')).toBe('已取消');
    expect(taskStatusLabel('weird')).toBe('weird');
    expect(taskStatusLabel('')).toBe('未知');
  });

  it('isTaskRunning 与 taskResultDetail 口径', () => {
    expect(isTaskRunning(task({ status: 'running' }))).toBe(true);
    expect(isTaskRunning(task())).toBe(false);
    expect(taskResultDetail(task({ status: 'running', pid: 4321 }))).toBe('PID 4321');
    expect(taskResultDetail(task({ status: 'failed', exitCode: 2 }))).toBe('退出码 2');
    expect(taskResultDetail(task({ status: 'cancelled', exitCode: null }))).toBe('已请求取消');
    expect(taskResultDetail(task({ status: 'succeeded', exitCode: undefined }))).toBe('');
  });

  it('taskCommandText 对含空白/引号的参数加引号', () => {
    expect(taskCommandText(['git', 'log', '--oneline'])).toBe('git log --oneline');
    expect(taskCommandText(['/bin/sh', '-c', 'echo hi'])).toBe('/bin/sh -c "echo hi"');
  });
});
