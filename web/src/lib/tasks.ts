/**
 * 后台任务（B5 扩展契约）的数据模型与纯展示逻辑。
 *
 * 与 macOS 端 `TaskModels` 同一口径：
 * - 任务由 PiCore 直接启动（argv 数组直传，不经 shell），状态 running / succeeded / failed / cancelled；
 * - `GET /api/tasks` 返回列表，`POST /api/tasks` 启动，`POST /api/tasks/{id}/cancel` 取消；
 * - 入口是否显示取决于 `hello.ack.capabilities.backgroundTasks`。
 */

export type TaskStatus = 'running' | 'succeeded' | 'failed' | 'cancelled';

export interface TaskInfo {
  taskId: string;
  projectId: string;
  title: string;
  argv: string[];
  cwd?: string;
  status: TaskStatus | string;
  exitCode?: number | null;
  pid?: number | null;
  startedAt?: number;
  endedAt?: number | null;
  cancelRequested?: boolean;
  outputTail?: string;
  outputBytes?: number;
}

export function isTaskRunning(task: TaskInfo): boolean {
  return task.status === 'running';
}

export function taskStatusLabel(status: string): string {
  switch (status) {
    case 'running':
      return '运行中';
    case 'succeeded':
      return '已完成';
    case 'failed':
      return '失败';
    case 'cancelled':
      return '已取消';
    default:
      return status || '未知';
  }
}

/** 任务退出后的补充说明：退出码，或运行中被取消。 */
export function taskResultDetail(task: TaskInfo): string {
  if (task.status === 'running') {
    return task.pid ? `PID ${task.pid}` : '';
  }
  if (typeof task.exitCode === 'number') return `退出码 ${task.exitCode}`;
  if (task.status === 'cancelled') return '已请求取消';
  return '';
}

/** 命令数组 → 展示文本（只做视觉拼接，不负责重新解析执行）。 */
export function taskCommandText(argv: string[]): string {
  return argv
    .map((part) => (/[\s"'\\]/.test(part) ? JSON.stringify(part) : part))
    .join(' ');
}

/**
 * 把一行命令文本拆成 argv 数组（本地纯逻辑，不经过 shell）。
 *
 * 支持单引号（内部原样）、双引号（反斜杠转义 `"` 与 `\`）与反斜杠转义空格；
 * 引号未闭合抛错，由界面提示用户修正，而不是把残缺命令发给服务端。
 */
export function parseCommandLine(input: string): string[] {
  const argv: string[] = [];
  let current = '';
  let hasToken = false;
  let quote: '"' | "'" | null = null;
  for (let i = 0; i < input.length; i += 1) {
    const ch = input[i];
    if (quote === "'") {
      if (ch === "'") quote = null;
      else current += ch;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = null;
      } else if (ch === '\\' && i + 1 < input.length && ['"', '\\'].includes(input[i + 1])) {
        current += input[i + 1];
        i += 1;
      } else {
        current += ch;
      }
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      hasToken = true;
      continue;
    }
    if (ch === '\\' && i + 1 < input.length) {
      current += input[i + 1];
      hasToken = true;
      i += 1;
      continue;
    }
    if (/\s/.test(ch)) {
      if (hasToken) {
        argv.push(current);
        current = '';
        hasToken = false;
      }
      continue;
    }
    current += ch;
    hasToken = true;
  }
  if (quote) throw new Error('引号未闭合');
  if (hasToken) argv.push(current);
  return argv;
}
