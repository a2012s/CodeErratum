"""后台任务（评审 B5 的扩展契约，PiCore 本地执行）。

设计取舍：
- **不经过 shell**：``argv`` 数组直传（与 ``workspace.py`` 的 B9 口径一致），
  不拼接命令字符串，杜绝注入；需要管道/重定向的场景由调用方自己写成
  ``["/bin/sh", "-c", "..."]`` 并自行承担风险。
- **不依赖 pi RPC**：真实 pi 1.x 没有后台任务命令（见 ``docs/PI_RPC.md``），
  所以后台任务由 PiCore 自己管：子进程独立会话组（``start_new_session=True``），
  取消时按进程组先 SIGTERM、超时再 SIGKILL，避免只杀父进程留下孤儿。
- **内存态**：任务生命周期跟随 PiCore 进程，重启即清空（不写 state.json）；
  输出只保留尾部环形缓冲，避免长任务把内存撑爆。
- **事件**：状态变化时通过 ``publish`` 广播 ``event / task.updated``，
  payload 只带截断后的输出尾，完整输出走 ``GET /api/tasks/{id}``。
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from .audit import AuditLog
from .errors import ErrorCode, PimacError
from .workspace import WorkspaceService

MAX_TASKS = 200
MAX_ARGV = 64
MAX_ARG_CHARS = 4096
MAX_TITLE_CHARS = 120
DEFAULT_OUTPUT_LIMIT = 64 * 1024
EVENT_TAIL_CHARS = 1000
LIST_TAIL_CHARS = 2000
CANCEL_GRACE_SECONDS = 2.0


@dataclass
class BackgroundTask:
    task_id: str
    project_id: str
    title: str
    argv: list[str]
    cwd: str
    status: str = "running"
    exit_code: int | None = None
    pid: int | None = None
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    cancel_requested: bool = False
    output_bytes: int = 0
    _output: bytearray = field(default_factory=bytearray)
    _process: subprocess.Popen[bytes] | None = field(default=None, repr=False)

    def tail(self, limit: int) -> str:
        if limit <= 0:
            return ""
        data = bytes(self._output[-limit:])
        return data.decode("utf-8", errors="replace")

    def snapshot(self, *, tail_chars: int = LIST_TAIL_CHARS) -> dict[str, Any]:
        return {
            "taskId": self.task_id,
            "projectId": self.project_id,
            "title": self.title,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "status": self.status,
            "exitCode": self.exit_code,
            "pid": self.pid,
            "startedAt": self.started_at,
            "endedAt": self.ended_at,
            "cancelRequested": self.cancel_requested,
            "outputTail": self.tail(tail_chars),
            "outputBytes": self.output_bytes,
        }


def _clean_env() -> dict[str, str]:
    """子进程环境：剔除 PiCore 自身的认证变量与 ``GIT_*``（理由同 workspace._run）。"""
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key.startswith("GIT_") or key.startswith("PIMAC_"):
            continue
        if key in {"PI_WEB_TOKEN", "FAKE_PI_MODE"}:
            continue
        env[key] = value
    return env


class BackgroundTaskManager:
    """项目级后台任务管理：启动 / 查询 / 取消 / 关停。"""

    def __init__(
        self,
        workspace: WorkspaceService,
        audit: AuditLog,
        *,
        publish: Callable[[dict[str, Any]], None] | None = None,
        output_limit: int = DEFAULT_OUTPUT_LIMIT,
        max_tasks: int = MAX_TASKS,
    ) -> None:
        self._workspace = workspace
        self._audit = audit
        self._publish = publish
        self._output_limit = max(1024, output_limit)
        self._max_tasks = max(1, max_tasks)
        self._lock = threading.RLock()
        self._tasks: dict[str, BackgroundTask] = {}

    # ---- 查询 -----------------------------------------------------------
    def list(self, project_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            items = [
                task.snapshot(tail_chars=LIST_TAIL_CHARS)
                for task in sorted(self._tasks.values(), key=lambda item: item.started_at, reverse=True)
                if project_id is None or task.project_id == project_id
            ]
        return {"items": items}

    def get(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise PimacError(ErrorCode.NOT_FOUND, "后台任务不存在。", details={"taskId": task_id})
            return task.snapshot(tail_chars=self._output_limit)

    # ---- 启动 -----------------------------------------------------------
    def start(
        self,
        project_id: str,
        argv: Sequence[str],
        *,
        title: str | None = None,
        actor: str = "api",
    ) -> dict[str, Any]:
        cleaned = self._validate_argv(argv)
        project = self._workspace.get(project_id)
        label = (title or " ".join(cleaned)).strip()[:MAX_TITLE_CHARS]
        if not label:
            raise PimacError(ErrorCode.BAD_REQUEST, "任务标题不能为空。")
        task_id = f"task-{uuid.uuid4().hex[:16]}"
        try:
            process = subprocess.Popen(
                cleaned,
                cwd=str(project.path),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=_clean_env(),
            )
        except FileNotFoundError as exc:
            self._audit.record(
                actor=actor,
                action="task.start",
                argv=cleaned,
                project=project_id,
                result="error",
                error=str(exc),
            )
            raise PimacError(
                ErrorCode.BAD_REQUEST,
                f"找不到可执行文件：{cleaned[0]}",
                details={"executable": cleaned[0]},
            ) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            self._audit.record(
                actor=actor,
                action="task.start",
                argv=cleaned,
                project=project_id,
                result="error",
                error=str(exc),
            )
            raise PimacError(ErrorCode.BAD_REQUEST, f"任务启动失败：{exc}") from exc

        task = BackgroundTask(
            task_id=task_id,
            project_id=project_id,
            title=label,
            argv=cleaned,
            cwd=str(project.path),
            pid=process.pid,
            _process=process,
        )
        with self._lock:
            self._tasks[task_id] = task
            self._prune_locked()
            snapshot = task.snapshot(tail_chars=EVENT_TAIL_CHARS)
        self._audit.record(
            actor=actor,
            action="task.start",
            argv=cleaned,
            project=project_id,
            result="ok",
            detail={"taskId": task_id, "pid": process.pid, "title": label},
        )
        self._emit(task)
        reader = threading.Thread(target=self._read_loop, args=(task,), name=f"task-{task_id}", daemon=True)
        reader.start()
        return snapshot

    def _validate_argv(self, argv: Sequence[str]) -> list[str]:
        if not isinstance(argv, (list, tuple)) or not argv:
            raise PimacError(ErrorCode.BAD_REQUEST, "argv 不能为空，且必须是字符串数组（不经过 shell）。")
        if len(argv) > MAX_ARGV:
            raise PimacError(ErrorCode.BAD_REQUEST, f"argv 最多 {MAX_ARGV} 项。", details={"count": len(argv)})
        cleaned: list[str] = []
        for index, item in enumerate(argv):
            if not isinstance(item, str) or not item:
                raise PimacError(ErrorCode.BAD_REQUEST, "argv 每一项都必须是非空字符串。", details={"index": index})
            if len(item) > MAX_ARG_CHARS:
                raise PimacError(ErrorCode.BAD_REQUEST, f"argv 单项长度不能超过 {MAX_ARG_CHARS}。", details={"index": index})
            cleaned.append(item)
        if not cleaned[0].strip():
            raise PimacError(ErrorCode.BAD_REQUEST, "argv[0] 不能为空白。")
        return cleaned

    # ---- 取消 -----------------------------------------------------------
    def cancel(self, task_id: str, *, actor: str = "api") -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise PimacError(ErrorCode.NOT_FOUND, "后台任务不存在。", details={"taskId": task_id})
            if task.status != "running" or task._process is None or task._process.poll() is not None:
                return task.snapshot(tail_chars=LIST_TAIL_CHARS)
            task.cancel_requested = True
            pid = task.pid
        if pid is not None:
            self._signal_group(pid, signal.SIGTERM)
            threading.Timer(CANCEL_GRACE_SECONDS, self._force_kill, args=(task, pid)).start()
        self._audit.record(
            actor=actor,
            action="task.cancel",
            argv=["task.cancel", task_id],
            project=task.project_id,
            result="ok",
            detail={"taskId": task_id, "pid": pid},
        )
        self._emit(task)
        return self.get(task_id)

    @staticmethod
    def _signal_group(pid: int, sig: int) -> None:
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    def _force_kill(self, task: BackgroundTask, pid: int) -> None:
        process = task._process
        if process is None or process.poll() is not None:
            return
        self._signal_group(pid, signal.SIGKILL)

    # ---- 输出读取与收尾 -------------------------------------------------
    def _read_loop(self, task: BackgroundTask) -> None:
        process = task._process
        if process is None or process.stdout is None:
            return
        fd = process.stdout.fileno()
        try:
            while True:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                with self._lock:
                    task.output_bytes += len(chunk)
                    task._output.extend(chunk)
                    overflow = len(task._output) - self._output_limit
                    if overflow > 0:
                        del task._output[:overflow]
            exit_code = process.wait()
        finally:
            try:
                process.stdout.close()
            except OSError:
                pass
        with self._lock:
            task.exit_code = exit_code
            task.ended_at = time.time()
            task.pid = None
            if task.cancel_requested:
                task.status = "cancelled"
            elif exit_code == 0:
                task.status = "succeeded"
            else:
                task.status = "failed"
        self._audit.record(
            actor="picore",
            action="task.finish",
            argv=task.argv[:1],
            project=task.project_id,
            result=task.status,
            detail={"taskId": task.task_id, "exitCode": exit_code, "outputBytes": task.output_bytes},
        )
        self._emit(task)

    def _emit(self, task: BackgroundTask) -> None:
        if self._publish is None:
            return
        with self._lock:
            snapshot = task.snapshot(tail_chars=EVENT_TAIL_CHARS)
        try:
            self._publish(
                {
                    "type": "event",
                    "event": "task.updated",
                    "projectId": task.project_id,
                    "payload": snapshot,
                }
            )
        except Exception:  # noqa: BLE001 - 广播失败不影响任务本身
            pass

    def _prune_locked(self) -> None:
        if len(self._tasks) <= self._max_tasks:
            return
        finished = sorted(
            (task for task in self._tasks.values() if task.status != "running"),
            key=lambda item: item.ended_at or item.started_at,
        )
        for task in finished:
            if len(self._tasks) <= self._max_tasks:
                break
            self._tasks.pop(task.task_id, None)

    # ---- 关停 -----------------------------------------------------------
    def shutdown(self) -> None:
        """PiCore 退出时取消全部运行中任务，避免留下孤儿进程。"""
        with self._lock:
            running = [task for task in self._tasks.values() if task.status == "running"]
        for task in running:
            pid = task.pid
            task.cancel_requested = True
            if pid is not None:
                self._signal_group(pid, signal.SIGTERM)
                threading.Timer(CANCEL_GRACE_SECONDS, self._force_kill, args=(task, pid)).start()
        deadline = time.time() + CANCEL_GRACE_SECONDS + 0.5
        for task in running:
            process = task._process
            if process is None:
                continue
            remaining = max(0.0, deadline - time.time())
            try:
                process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                if task.pid is not None:
                    self._signal_group(task.pid, signal.SIGKILL)
