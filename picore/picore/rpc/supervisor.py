"""每项目一个 ``pi`` 子进程的 supervisor：生命周期、turn 状态、事件扇出。

一个项目同时只允许一个 pi 进程（避免两个进程写同一份会话 ``.jsonl``）。
"""

from __future__ import annotations

import contextlib
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from ..audit import AuditLog
from ..config import SERVER_VERSION, Settings
from ..errors import ErrorCode, PimacError
from ..permissions import PermissionCenter, PermissionRequest
from ..pi_version import ensure_supported
from ..providers import KIND_SECRET, TIER_STANDARD, is_injectable, resolve
from ..secrets import SecretStore
from ..sessions import SessionStore
from ..share import create_gist
from . import events as event_utils
from .commands import (
    RpcClient,
    build_abort,
    build_clone,
    build_compact,
    build_cycle_model,
    build_cycle_thinking_level,
    build_export_html,
    build_fork,
    build_get_available_models,
    build_get_fork_messages,
    build_get_messages,
    build_get_session_stats,
    build_get_state,
    build_new_session,
    build_prompt,
    build_set_model,
    build_set_session_name,
    build_set_thinking_level,
    build_steer,
    build_switch_session,
    build_ui_response,
    prepare_images,
)
from .process import PiProcess
from ..stream import StreamAggregator
from ..translate import translate_command
from ..workspace import Project, project_id_for

STATE_STOPPED = "stopped"
STATE_STARTING = "starting"
STATE_READY = "ready"
STATE_BUSY = "busy"
STATE_CRASHED = "crashed"

#: 任务级 Plan 模式：开启后每轮 prompt 前置一段「只出计划、不动文件」的约束。
#: 不依赖 pi 端能力，任何模型都能生效；用户确认后关闭该模式再发「按计划执行」。
PLAN_MODE_PREFIX = (
    "[计划模式] 先只输出可执行的实现计划（步骤、涉及文件、风险），不要修改任何文件、"
    "不要执行任何写操作或安装命令；等我确认后再开始实施。用户需求如下：\n"
)

#: 同一 turn 内追加指令（steer）时的 Plan 模式前缀。
#:
#: 为什么 steer 也要带前缀：Plan 模式的约束原本只挂在首轮 prompt 上，turn 已经开始
#: 后用户再用 steer 补一句「顺便把那个文件改了」，agent 收到的是纯文本指令，
#: 于是绕过了「只出计划」的护栏。这里用一段不带「用户需求如下」的短前缀重新声明边界，
#: 既不改变 steer 的追加语义，也不让约束在 turn 中途失效。
PLAN_MODE_STEER_PREFIX = (
    "[计划模式] 仍在计划模式：只更新计划、不要改文件或执行写操作，等我确认后再实施。补充说明：\n"
)

#: 用户消息来源。服务端只认这几种，其余一律归为 unknown（避免客户端塞任意字符串）。
MESSAGE_ORIGINS = ("mac", "pwa", "cli", "api", "unknown")
ORIGIN_LABELS = {
    "mac": "本机",
    "pwa": "手机",
    "cli": "终端",
    "api": "接口",
    "unknown": "未知来源",
}


def normalize_origin(origin: str | None, label: str | None = None) -> tuple[str, str]:
    """把客户端声明的来源收敛成 ``(origin, originLabel)``。

    originLabel 优先用客户端给的设备名（如 ``iPhone``），否则回落到中文默认名。
    两个字段都只做展示用途，不参与任何鉴权判定。
    """
    key = (origin or "").strip().lower()
    if key not in MESSAGE_ORIGINS:
        key = "unknown"
    text = (label or "").strip()[:64]
    if not text:
        text = ORIGIN_LABELS[key]
    return key, text


@dataclass(slots=True)
class TurnState:
    turn_id: str
    message_id: str
    started_at: float
    prompt_preview: str = ""
    aborted: bool = False
    origin: str = "unknown"


class ProjectRuntime:
    """单个项目的 pi 进程与 turn 状态机。"""

    def __init__(
        self,
        project: Project,
        *,
        settings: Settings,
        audit: AuditLog,
        stream: StreamAggregator,
        permissions: PermissionCenter,
        publish: Callable[[dict[str, Any]], None],
        secrets: SecretStore | None = None,
        clock: Callable[[], float] = time.time,
        checkpoint_hook: Callable[[str, str, str], None] | None = None,
        plan_mode_persist: Callable[[str, bool], None] | None = None,
        session_prefs_seed: Callable[[str], Mapping[str, Any]] | None = None,
        session_prefs_persist: Callable[[str, Mapping[str, Any]], None] | None = None,
        plan_guard: Callable[[str], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self.project = project
        self.settings = settings
        self._audit = audit
        self._stream = stream
        self._permissions = permissions
        self._publish = publish
        self._secrets_store = secrets
        self._clock = clock
        self._checkpoint_hook = checkpoint_hook
        #: Plan 模式开关的落盘回调 ``(project_id, enabled)``；由 Engine 装配。
        self._plan_mode_persist = plan_mode_persist
        #: 模型与思考等级的落盘 / 重放回调；由 Engine 装配（见 _replay_session_prefs）。
        self._session_prefs_seed = session_prefs_seed
        self._session_prefs_persist = session_prefs_persist
        #: 工作树改动探测 ``(project_id) -> {count, paths} | None``；Plan 模式事后校验用。
        self._plan_guard = plan_guard

        self._lock = threading.RLock()
        self._process: PiProcess | None = None
        self._rpc: RpcClient | None = None
        self.state = STATE_STOPPED
        self.session_id: str | None = None
        self.turn: TurnState | None = None
        self.last_error: str | None = None
        self.pending_tools: dict[str, dict[str, Any]] = {}
        self.spawn_count = 0
        # 进程代际：每次 start() 自增，退出回调携带自己那一代的编号。主动 stop 后
        # 立刻 start（restart）时，旧进程的退出回调可能迟到，靠代际把它认出来丢弃，
        # 否则会把刚起来的 runtime 误判成崩溃、凭空广播一条 turn.ended。
        self._generation = 0
        # 任务级 Plan 模式开关（只出计划、不改文件），由 set_plan_mode 切换。
        self.plan_mode = False
        # Plan 模式本轮开始前的工作树改动基线（None 表示本轮没在 Plan 模式下跑 prompt）。
        self._plan_baseline: set[str] | None = None
        # pi 当前模型与上下文窗口：来自 get_state，用于把 usage 换算成「占上下文多少 %」
        self.model_id: str = ""
        self.context_window: int = 0
        # 版本门禁的结果（`<pi> --version` 首行）。None = 没探到/还没起过进程。
        self.pi_version: str | None = None

    # ---- 基本信息 -------------------------------------------------------
    @property
    def project_id(self) -> str:
        return self.project.project_id

    @property
    def rpc(self) -> RpcClient:
        if self._rpc is None:
            raise PimacError(ErrorCode.PI_SPAWN_FAILED, "pi 尚未启动。")
        return self._rpc

    @property
    def started(self) -> bool:
        """pi 是否已在运行。**纯读取**：不触发 spawn，只读路径据此决定能不能向 pi 问话。"""
        process = self._process
        return process is not None and process.alive

    def status(self) -> dict[str, Any]:
        process = self._process
        return {
            "projectId": self.project_id,
            "name": self.project.name,
            "path": str(self.project.path),
            "state": self.state,
            "pid": process.pid if process else None,
            "sessionId": self.session_id,
            "turnId": self.turn.turn_id if self.turn else None,
            "pendingPermissions": len(self._permissions.pending(self.project_id)),
            "stderrTail": list(process.stderr_tail) if process else [],
        }

    # ---- 进程生命周期 ---------------------------------------------------
    @staticmethod
    def _is_injectable(key: str) -> bool:
        """B8：键名必须落在 ``providers`` 注册表内（与 ``pi --help`` 对齐）。

        旧实现是两条硬编码前缀（``ANTHROPIC_API_KEY`` / ``OPENAI_API_KEY``），
        Azure / DeepSeek / Gemini 等 provider 的键全部进不去。现改为查表，
        但**注册表之外一律不加**——``PATH``、``DYLD_*`` 仍在 ``envpolicy`` 禁止项里。
        """
        return is_injectable(key)

    def injected_secrets(self) -> dict[str, str]:
        """本次 spawn 会注入子进程的密钥集合（键名 -> 明文，仅供内部使用）。

        优先级：环境变量基线 < 内存 SecretStore（客户端 Keychain 推送）。

        两个来源的收窄规则**不同**：
        - 宿主环境变量：只认 standard 档的 ``secret``。``config`` 类（端点）与
          ``cloud`` 档（AWS / Cloudflare）绝不从宿主 env 继承，否则宿主里塞一个
          ``AZURE_OPENAI_BASE_URL`` 就能把用户真金白银的 key 导流到任意网关；
        - SecretStore：用户显式推送的，secret 与 config 都放行。
        """
        env: dict[str, str] = {}
        for key, value in self.settings._env.items():  # noqa: SLF001 - 受限白名单
            resolved = resolve(key)
            if resolved is None or resolved.kind != KIND_SECRET or resolved.tier != TIER_STANDARD:
                continue
            env[resolved.name] = value
        store = self._secrets_store
        if store is not None:
            for key, value in store.env().items():
                if self._is_injectable(key):
                    env[key] = value
        return env

    def _env(self) -> dict[str, str]:
        env = {
            "PIMAC_PROJECT_PATH": str(self.project.path),
            "PIMAC_SERVER_VERSION": SERVER_VERSION,
        }
        # B8：只注入 API Key，不落盘、不进日志
        env.update(self.injected_secrets())
        return env

    def start(self, *, timeout: float | None = None) -> None:
        with self._lock:
            if self._process is not None and self._process.alive:
                return
            self.state = STATE_STARTING
            argv = self.settings.resolve_pi_argv()
            # 版本门禁：本仓对 pi 的假设（get_state 握手、agent_settled / agent_end 双认、
            # --mode rpc 事件形态）都是按 0.74 写的，先确认版本在支持面内再 spawn，
            # 否则不同形态的 pi 会把故障表现成"对话永远 busy"，比直接报错更难查。
            try:
                self.pi_version = ensure_supported(argv)
            except PimacError as exc:
                self.state = STATE_CRASHED
                self.last_error = exc.code.value
                self._audit.record(
                    actor="picore",
                    action="pi.version.reject",
                    argv=argv,
                    result="error",
                    project=self.project_id,
                    error=exc.code.value,
                    detail={"version": exc.details.get("version"), "requirement": exc.details.get("requirement")},
                )
                raise
            injected = self.injected_secrets()
            self._generation += 1
            generation = self._generation
            process = PiProcess(
                argv,
                cwd=self.project.path,
                env=self._env(),
                log_path=self.settings.pi_log_path(self.project_id),
                max_line_bytes=self.settings.max_message_bytes,
                queue_size=self.settings.stdin_queue_size,
                ready_timeout=self.settings.spawn_timeout,
                stderr_lines=self.settings.stderr_lines_kept,
                on_message=self._handle_message,
                on_invalid=self._handle_invalid,
                on_exit=lambda code, gen=generation: self._handle_exit(code, generation=gen),
                secrets=list(injected.values()),
                clock=self._clock,
            )
            self._process = process
            self._rpc = RpcClient(process.send, timeout=self.settings.rpc_timeout)
            self.state = STATE_READY
            self.spawn_count += 1
        try:
            process.start()
        except PimacError as exc:
            with self._lock:
                self.state = STATE_CRASHED
                self.last_error = exc.code.value
            raise
        # 就绪握手由 PiProcess.start() 负责（它 spawn 后立即发一条只读 get_state）：
        # 真实 pi 的 rpc 模式启动后不主动输出任何帧，只等 stdout 会互等到超时。
        ready = process.wait_ready(self.settings.spawn_timeout if timeout is None else timeout)
        if not ready:
            tail = list(process.stderr_tail)
            process.stop()
            with self._lock:
                self.state = STATE_CRASHED
                self.last_error = ErrorCode.PI_SPAWN_FAILED.value
            raise PimacError(
                ErrorCode.PI_SPAWN_FAILED,
                f"pi 在 {self.settings.spawn_timeout:.0f}s 内未就绪。",
                details={"stderrTail": tail, "argv": argv},
            )
        # 记下当前模型与上下文窗口：前端要用它把 usage 显示成「8.8k / 131k（6.7%）」，
        # 这是 pi 自己 footer 的口径。取不到就留空，不影响主流程。
        try:
            state = self._rpc.request({"type": "get_state"}, timeout=min(3.0, self.settings.spawn_timeout))
            handshake = state.get("data") or {}
            model = handshake.get("model") or {}
            self.model_id = str(model.get("id") or "")
            self.context_window = int(model.get("contextWindow") or 0)
            current_provider = str(model.get("provider") or "")
            current_thinking = str(handshake.get("thinkingLevel") or "")
        except (PimacError, AttributeError, TypeError, ValueError):
            self.model_id = ""
            self.context_window = 0
            current_provider = ""
            current_thinking = ""
        # 模型 / 思考等级是 pi 的会话配置，重启后它会退回默认值：把上次用户选的重放一遍，
        # 否则「昨天选了 xhigh，今天一开就是 off」这种静默降级根本没人发现。
        self._replay_session_prefs(
            current_provider=current_provider,
            current_model=self.model_id,
            current_thinking=current_thinking,
        )
        self._audit.record(
            actor="picore",
            action="pi.spawn",
            argv=argv,
            project=self.project_id,
            result="ok",
            detail={"cwd": str(self.project.path), "pid": process.pid},
        )
        self._publish(
            {
                "type": "event",
                "event": "pi.ready",
                "projectId": self.project_id,
                "payload": {"pid": process.pid, "spawnCount": self.spawn_count},
            }
        )

    def ensure_started(self) -> None:
        process = self._process
        if process is None or not process.alive:
            self.start()

    def stop(self, *, reason: str = "requested") -> None:
        with self._lock:
            process = self._process
            rpc = self._rpc
            # 先把状态收敛成 stopped 再杀进程：退出回调判崩溃看的是 state，如果等
            # process.stop() 之后才改，回调会读到 ready/busy 并把这次主动停止当成
            # 崩溃收尾，广播一条假的 turn.ended。
            self.state = STATE_STOPPED
            self.turn = None
            self.pending_tools.clear()
        if rpc is not None:
            rpc.fail_all(ErrorCode.PI_CRASHED, "pi 已停止。")
        if process is not None:
            process.stop()
        self._audit.record(
            actor="picore",
            action="pi.stop",
            argv=["pi", "--mode", "rpc"],
            project=self.project_id,
            result="ok",
            detail={"reason": reason},
        )

    def restart(self, *, reason: str = "requested", actor: str = "mac") -> dict[str, Any]:
        """显式重启 pi 进程：把 ``crashed`` 收敛成可用态。

        崩溃后 runtime 会一直停在 ``crashed``，此前只能靠下一轮 ``prompt()`` 触发
        ``ensure_started()`` 才被动重启；收件箱里的这条待办也就一直挂着。这里给它
        一个显式的「重启」入口。正在跑轮次时直接拒绝，避免把进行中的工作打断。
        """
        self._require_writable()
        with self._lock:
            state = self.state
        if state in {STATE_BUSY, STATE_STARTING}:
            raise PimacError(
                ErrorCode.AGENT_BUSY,
                "该会话正在运行，请先中止当前轮再重启。",
                details={"projectId": self.project_id, "state": state},
            )
        self.stop(reason=reason)
        with self._lock:
            self.last_error = None
        self.ensure_started()
        status = self.status()
        self._audit.record(
            actor=actor,
            action="pi.restart",
            argv=["pi", "--mode", "rpc"],
            project=self.project_id,
            result="ok",
            detail={"from": state, "to": status.get("state")},
        )
        return status

    # ---- 命令 -----------------------------------------------------------
    def _require_writable(self) -> None:
        if self.settings.readonly:
            raise PimacError(
                ErrorCode.READ_ONLY_MODE,
                "当前为只读模式（PI_WEB_TOKEN=off），服务端拒绝执行类请求。",
            )

    def prompt(
        self,
        text: str,
        images: list[dict[str, Any]] | None = None,
        origin: str | None = None,
        origin_label: str | None = None,
    ) -> str:
        self._require_writable()
        self.ensure_started()
        source, source_label = normalize_origin(origin, origin_label)
        with self._lock:
            if self.turn is not None:
                raise PimacError(
                    ErrorCode.AGENT_BUSY,
                    "当前 turn 尚未结束，请使用 steer 追加指令或先 abort。",
                    details={"turnId": self.turn.turn_id},
                )
            prepared = prepare_images(images)
            turn = TurnState(
                turn_id=uuid.uuid4().hex,
                message_id=uuid.uuid4().hex,
                started_at=self._clock(),
                prompt_preview=text[:200],
                origin=source,
            )
            self.turn = turn
            self.state = STATE_BUSY
            plan_mode = self.plan_mode
        if self._checkpoint_hook is not None:
            # 每轮开始前打一份工作树快照（非 git 仓库时由钩子静默跳过）。
            # 失败只吞掉：检查点坏掉不能阻断正常对话。
            try:
                # label 覆盖整段 prompt 的首行（换行折叠成空格），上限 120 字符：
                # 太短会让检查点列表里的 subject 全变成「…」看不出是哪一轮。
                first_line = " ".join(text.strip().split())[:120] if text.strip() else ""
                self._checkpoint_hook(self.project_id, turn.turn_id, first_line)
            except Exception:  # noqa: BLE001 - 检查点失败不影响主流程
                pass
        if plan_mode:
            # Plan 模式基线：记下本轮开始前工作树已有的改动，turn 结束只上报「增量」，
            # 免得把上一轮遗留的脏文件算到这一轮头上（那会天天误报）。
            self._plan_baseline = self._plan_paths()
        payload_text = f"{PLAN_MODE_PREFIX}{text}" if plan_mode else text
        payload = build_prompt(payload_text, prepared["images"] or None)
        request_id = self.rpc.fire(payload)
        self._audit.record(
            actor="agent",
            action="pi.prompt",
            argv=["prompt"],
            project=self.project_id,
            result="ok",
            detail={
                "turnId": turn.turn_id,
                "requestId": request_id,
                "chars": len(text),
                "images": len(prepared["images"]),
                "origin": source,
            },
        )
        # 用户消息由服务端统一广播：pi 不会把 prompt 文本回推，各端各自本地回显的
        # 话，一端发的消息另一端永远看不到（手机发起的对话在 Mac 上整段缺失）。
        # 先发 message.user 再发 turn.started，保证接收方按「用户先说话、AI 后响应」排序。
        self._publish(
            {
                "type": "message.user",
                "id": uuid.uuid4().hex,
                "projectId": self.project_id,
                "turnId": turn.turn_id,
                "messageId": turn.message_id,
                "sessionId": self.session_id,
                "text": text[:20000],
                "imageCount": len(prepared["images"]),
                "origin": source,
                "originLabel": source_label,
                "at": turn.started_at,
            }
        )
        self._publish(
            {
                "type": "turn.started",
                "id": uuid.uuid4().hex,
                "projectId": self.project_id,
                "turnId": turn.turn_id,
                "sessionId": self.session_id,
                "messageId": turn.message_id,
                "startedAt": turn.started_at,
                "warnings": prepared["warnings"],
            }
        )
        return turn.turn_id

    def steer(
        self,
        text: str,
        images: list[dict[str, Any]] | None = None,
        origin: str | None = None,
        origin_label: str | None = None,
    ) -> str:
        self._require_writable()
        self.ensure_started()
        source, source_label = normalize_origin(origin, origin_label)
        with self._lock:
            if self.turn is None:
                raise PimacError(ErrorCode.AGENT_BUSY, "当前没有进行中的 turn，无法 steer。")
            turn_id = self.turn.turn_id
            plan_mode = self.plan_mode
        prepared = prepare_images(images)
        payload_text = f"{PLAN_MODE_STEER_PREFIX}{text}" if plan_mode else text
        request_id = self.rpc.fire(build_steer(payload_text, prepared["images"] or None))
        self._audit.record(
            actor="agent",
            action="pi.steer",
            argv=["steer"],
            project=self.project_id,
            result="ok",
            detail={
                "turnId": turn_id,
                "requestId": request_id,
                "chars": len(text),
                "origin": source,
                "planMode": plan_mode,
            },
        )
        # steer 不新开 turn，没有自己的 messageId；用 requestId 作为这条用户消息的标识，
        # 各端按 origin 决定是本地已回显还是补一条。
        self._publish(
            {
                "type": "message.user",
                "id": uuid.uuid4().hex,
                "projectId": self.project_id,
                "turnId": turn_id,
                "messageId": request_id,
                "sessionId": self.session_id,
                "text": text[:20000],
                "imageCount": len(prepared["images"]),
                "origin": source,
                "originLabel": source_label,
                "at": self._clock(),
                "steer": True,
            }
        )
        return request_id

    def abort(self) -> str:
        self._require_writable()
        self.ensure_started()
        with self._lock:
            turn_id = self.turn.turn_id if self.turn else None
            if self.turn:
                self.turn.aborted = True
        request_id = self.rpc.fire(build_abort())
        self._audit.record(
            actor="agent",
            action="pi.abort",
            argv=["abort"],
            project=self.project_id,
            result="ok",
            detail={"turnId": turn_id},
        )
        return request_id

    def get_messages(self) -> dict[str, Any]:
        self.ensure_started()
        return self.rpc.request(build_get_messages())

    def new_session(self) -> dict[str, Any]:
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_new_session())
        session_id = _extract_session_id(response)
        if not session_id:
            # 真实 pi 的 new_session 响应 data 只有 {"cancelled": false}，新 sessionId 得从
            # get_state 读回来，否则 PiCore 会把旧 sessionId 继续当当前会话广播出去。
            session_id = str(self.state_snapshot().get("sessionId") or "")
        with self._lock:
            if session_id:
                self.session_id = session_id
            self.turn = None
            self.state = STATE_READY
        self._stream.reset(self.project_id)
        self._publish(
            {"type": "session.created", "projectId": self.project_id, "sessionId": self.session_id or ""}
        )
        return {**response, "sessionId": self.session_id or ""}

    def switch_session(self, session_id: str) -> dict[str, Any]:
        self._require_writable()
        if not session_id:
            raise PimacError(ErrorCode.BAD_REQUEST, "必须提供 sessionId。")
        path = SessionStore(self.settings.effective_sessions_root).session_path(session_id)
        if not path.is_file():
            raise PimacError(
                ErrorCode.SESSION_NOT_FOUND,
                "会话文件不存在。",
                details={"sessionId": session_id},
            )
        self.ensure_started()
        response = self.rpc.request(build_switch_session(str(path)))
        with self._lock:
            self.session_id = session_id
            self.turn = None
            self.state = STATE_READY
        self._stream.reset(self.project_id)
        self._publish({"type": "session.switched", "projectId": self.project_id, "sessionId": session_id})
        return {**response, "sessionId": session_id}

    def compact(self, instructions: str | None = None) -> dict[str, Any]:
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_compact(instructions))
        self._publish({"type": "session.compacted", "projectId": self.project_id, "sessionId": self.session_id or ""})
        return response

    # ---- 控制面（与 CLI 对齐：模型 / 思考等级 / 命名 / 导出 / 统计）-----
    def state_snapshot(self) -> dict[str, Any]:
        """只读：把 pi ``get_state`` 的 data 收敛成协议里的 sessionState。"""
        self.ensure_started()
        response = self.rpc.request(build_get_state())
        data = response.get("data")
        data = data if isinstance(data, Mapping) else {}
        model = data.get("model")
        model = model if isinstance(model, Mapping) else {}
        return {
            "sessionId": str(data.get("sessionId") or self.session_id or ""),
            "modelId": str(model.get("id") or model.get("modelId") or ""),
            "provider": str(model.get("provider") or ""),
            "modelName": str(model.get("name") or model.get("displayName") or ""),
            "thinkingLevel": str(data.get("thinkingLevel") or "off"),
            "sessionName": str(data.get("sessionName") or ""),
            "isStreaming": bool(data.get("isStreaming")),
            "isCompacting": bool(data.get("isCompacting")),
            "messageCount": int(data.get("messageCount") or 0),
            "planMode": bool(self.plan_mode),
        }

    def set_plan_mode(self, enabled: bool) -> dict[str, Any]:
        """任务级 Plan 模式开关：只影响后续 prompt / steer 的前置约束，不改 pi 配置。

        开关本身落盘（见 Engine 的 plan_mode 持久化）：Plan 模式是「别动我的文件」这道
        安全阀，重启 PiCore 或切走再切回来时静默复位成可写状态，用户会以为还在计划模式，
        实际下一句就直接改了工作树。模型与思考等级不在这里管——那是 pi 自己的会话配置。
        """
        self._require_writable()
        with self._lock:
            self.plan_mode = bool(enabled)
            persist = self._plan_mode_persist
        if persist is not None:
            with contextlib.suppress(Exception):
                # 落盘失败不回滚内存状态：本轮仍然按用户刚点的来，只是重启后不保留。
                persist(self.project_id, self.plan_mode)
        # 只在 pi 已启动时广播状态：纯开关操作不该把 pi 拉起来
        if self.started:
            self._publish_state()
        return {"planMode": self.plan_mode}

    # ---- 模型 / 思考等级的跨重启保持 ------------------------------------
    def _replay_session_prefs(
        self,
        *,
        current_provider: str = "",
        current_model: str = "",
        current_thinking: str = "",
    ) -> None:
        """把上次落盘的模型 / 思考等级重新应用到刚起来的 pi。

        pi 自己只在会话文件里记，进程重启后 CLI 会回到默认配置；PiCore 侧不记住
        就是「昨天选的 xhigh，今天一开变 off」这种静默降级。这里只在启动握手后重放
        一次，失败只记审计不抛错——配置没跟上不该让整个项目不可用。
        """
        seed = self._session_prefs_seed
        rpc = self._rpc
        if seed is None or rpc is None:
            return
        try:
            prefs = seed(self.project_id)
        except Exception:  # noqa: BLE001 - 读盘失败等同于「没有历史偏好」
            return
        if not isinstance(prefs, Mapping):
            return
        provider = str(prefs.get("provider") or "")
        model_id = str(prefs.get("modelId") or "")
        level = str(prefs.get("thinkingLevel") or "")
        applied: dict[str, Any] = {}
        if model_id and (model_id != current_model or (provider and provider != current_provider)):
            try:
                rpc.request(build_set_model(provider, model_id))
                applied["modelId"] = model_id
                self.model_id = model_id
            except (PimacError, AttributeError, TypeError):
                # provider 空或模型已下架：保持 pi 当前模型，不要因此启动失败
                pass
        if level and level != current_thinking:
            try:
                rpc.request(build_set_thinking_level(level))
                applied["thinkingLevel"] = level
            except (PimacError, AttributeError, TypeError):
                pass
        if applied:
            applied["provider"] = provider
            self._audit.record(
                actor="picore",
                action="pi.restore_prefs",
                argv=["set_model", "set_thinking_level"],
                project=self.project_id,
                result="ok",
                detail=applied,
            )

    def _remember_session_prefs(self, state: Mapping[str, Any] | None = None) -> None:
        """把当前生效的模型 / 思考等级写进 state.json（失败静默）。"""
        persist = self._session_prefs_persist
        if persist is None:
            return
        snapshot: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
        if not snapshot:
            try:
                snapshot = self.state_snapshot()
            except (PimacError, AttributeError, TypeError, ValueError):
                return
        prefs = {
            "provider": str(snapshot.get("provider") or ""),
            "modelId": str(snapshot.get("modelId") or ""),
            "thinkingLevel": str(snapshot.get("thinkingLevel") or ""),
        }
        if not prefs["modelId"] and not prefs["thinkingLevel"]:
            return
        with contextlib.suppress(Exception):
            persist(self.project_id, prefs)

    def _ensure_session_id(self) -> str:
        """会话 ID 可能尚未由 pi 事件回填，补齐一次。

        **只在 pi 已经跑起来时才向它问**（``state_snapshot`` 会 ``ensure_started``）。
        历史上这里无条件补一次，结果是「只读地看一眼会话 ID」也会把注册表里
        所有未启动的 pi 拉起来：缺 ``pi`` 二进制时每个要等 20s spawn 超时，
        HTTP 端点遍历 runtimes 时一个按钮能卡几分钟，异常还被静默吞掉。
        """
        if self.session_id:
            return self.session_id
        if not self.started:
            return ""
        try:
            state = self.state_snapshot()
        except PimacError:
            return ""
        session_id = str(state.get("sessionId") or "")
        if session_id:
            self.session_id = session_id
        return session_id

    def current_session_id(self) -> str:
        """对外的会话 ID 读取口：**纯读取，绝不启动 pi**。

        GUI 刚连上、还没 new/switch 时 ``session_id`` 仍是 ``None``：若 pi 已经在跑，
        这里顺带补一次（不产生新进程）；pi 没跑就返回空串，由调用方按「找不到活动会话」
        处理——宁可报一次「不是当前会话」，也不为了读 ID 拉起一堆进程。
        """
        return self._ensure_session_id()

    def _publish_state(self) -> dict[str, Any]:
        state = self.state_snapshot()
        self._publish(
            {
                "type": "session.state",
                "id": uuid.uuid4().hex,
                "projectId": self.project_id,
                **state,
            }
        )
        return state

    def list_models(self) -> dict[str, Any]:
        self.ensure_started()
        response = self.rpc.request(build_get_available_models())
        data = response.get("data")
        data = data if isinstance(data, Mapping) else {}
        models = data.get("models")
        models = models if isinstance(models, list) else []
        items = [
            {
                "id": str((item or {}).get("id") or (item or {}).get("modelId") or ""),
                "provider": str((item or {}).get("provider") or ""),
                "name": str((item or {}).get("name") or (item or {}).get("displayName") or ""),
            }
            for item in models
            if isinstance(item, Mapping)
        ]
        return {"models": [item for item in items if item["id"]], "count": len(items)}

    def set_model(self, provider: str, model_id: str) -> dict[str, Any]:
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_set_model(provider, model_id))
        self._audit.record(
            actor="user",
            action="pi.set_model",
            argv=["set_model"],
            project=self.project_id,
            result="ok",
            detail={"provider": provider, "modelId": model_id},
        )
        state = self._publish_state()
        self._remember_session_prefs(state)
        return response

    def cycle_model(self) -> dict[str, Any]:
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_cycle_model())
        data = response.get("data")
        detail = {"cycle": "model"}
        if isinstance(data, Mapping) and isinstance(data.get("model"), Mapping):
            detail["modelId"] = str(data["model"].get("id") or "")
            detail["provider"] = str(data["model"].get("provider") or "")
        state = self._publish_state()
        # 真实 pi 1.12.0 的 cycle_model 响应 data 为 null，审计 detail 不能留空：
        # 响应没给模型时回退到 get_state 的生效状态。
        if not detail.get("modelId") and state.get("modelId"):
            detail["modelId"] = str(state.get("modelId") or "")
            detail["provider"] = str(state.get("provider") or detail.get("provider") or "")
        self._audit.record(
            actor="user",
            action="pi.cycle_model",
            argv=["cycle_model"],
            project=self.project_id,
            result="ok",
            detail=detail,
        )
        self._remember_session_prefs(state)
        return response

    def set_thinking_level(self, level: str) -> dict[str, Any]:
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_set_thinking_level(level))
        self._audit.record(
            actor="user",
            action="pi.set_thinking",
            argv=["set_thinking_level"],
            project=self.project_id,
            result="ok",
            detail={"level": level},
        )
        state = self._publish_state()
        self._remember_session_prefs(state)
        return response

    def cycle_thinking_level(self) -> dict[str, Any]:
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_cycle_thinking_level())
        data = response.get("data")
        level = str(data.get("level") or "") if isinstance(data, Mapping) else ""
        state = self._publish_state()
        # 真实 pi 响应 data 为 null 时，以 get_state 读回的生效等级为准。
        if not level:
            level = str(state.get("thinkingLevel") or "")
        self._audit.record(
            actor="user",
            action="pi.cycle_thinking",
            argv=["cycle_thinking_level"],
            project=self.project_id,
            result="ok",
            detail={"level": level},
        )
        self._remember_session_prefs(state)
        return response

    def rename_session(self, name: str) -> dict[str, Any]:
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_set_session_name(name))
        self._audit.record(
            actor="user",
            action="pi.set_session_name",
            argv=["set_session_name"],
            project=self.project_id,
            result="ok",
            detail={"name": name},
        )
        self._publish(
            {
                "type": "session.renamed",
                "id": uuid.uuid4().hex,
                "projectId": self.project_id,
                "sessionId": self._ensure_session_id(),
                "name": name,
            }
        )
        self._publish_state()
        return response

    def export_html(self, output_path: str | None = None) -> dict[str, Any]:
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_export_html(output_path))
        data = response.get("data")
        path = str(data.get("path") or "") if isinstance(data, Mapping) else ""
        self._audit.record(
            actor="user",
            action="pi.export_html",
            argv=["export_html"],
            project=self.project_id,
            result="ok",
            detail={"path": path},
        )
        self._publish(
            {
                "type": "session.exported",
                "id": uuid.uuid4().hex,
                "projectId": self.project_id,
                "sessionId": self._ensure_session_id(),
                "path": path,
            }
        )
        return {"path": path, "raw": dict(response)}

    def session_stats(self) -> dict[str, Any]:
        self.ensure_started()
        response = self.rpc.request(build_get_session_stats())
        data = response.get("data")
        return {"stats": dict(data) if isinstance(data, Mapping) else {}, "raw": dict(response)}

    # ---- 分叉 / 克隆 / 分享（与 CLI 的 /fork /clone /share 对齐）--------
    def fork_messages(self) -> dict[str, Any]:
        """可作为分叉起点的用户消息列表（``[{entryId, text}]``）。"""
        self.ensure_started()
        response = self.rpc.request(build_get_fork_messages())
        data = response.get("data")
        data = data if isinstance(data, Mapping) else {}
        messages = data.get("messages")
        messages = messages if isinstance(messages, list) else []
        return {"messages": [dict(item) for item in messages if isinstance(item, Mapping)]}

    def fork_session(self, entry_id: str) -> dict[str, Any]:
        """从指定条目分叉出**新会话**：pi 会切换当前会话，这里同步重绑并广播。"""
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_fork(entry_id))
        data = response.get("data")
        data = data if isinstance(data, Mapping) else {}
        cancelled = bool(data.get("cancelled"))
        session_id = self.session_id or ""
        if not cancelled:
            session_id = self._rebind_after_branch()
        self._audit.record(
            actor="user",
            action="pi.fork",
            argv=["fork"],
            project=self.project_id,
            result="cancelled" if cancelled else "ok",
            detail={"entryId": entry_id, "sessionId": session_id},
        )
        return {
            "sessionId": session_id,
            "cancelled": cancelled,
            "text": str(data.get("text") or ""),
            "raw": dict(response),
        }

    def clone_session(self) -> dict[str, Any]:
        """克隆当前会话（对当前叶子条目分叉），成功后同样重绑到新会话。"""
        self._require_writable()
        self.ensure_started()
        response = self.rpc.request(build_clone())
        data = response.get("data")
        data = data if isinstance(data, Mapping) else {}
        cancelled = bool(data.get("cancelled"))
        session_id = self.session_id or ""
        if not cancelled:
            session_id = self._rebind_after_branch()
        self._audit.record(
            actor="user",
            action="pi.clone",
            argv=["clone"],
            project=self.project_id,
            result="cancelled" if cancelled else "ok",
            detail={"sessionId": session_id},
        )
        return {"sessionId": session_id, "cancelled": cancelled, "raw": dict(response)}

    def share_session(self, description: str | None = None, *, upload: bool = False) -> dict[str, Any]:
        """导出当前会话 HTML；只有 ``upload=True`` 才上传为 GitHub secret gist。

        默认只落盘（``upload=False``）：分享＝把导出的 HTML 交给用户自己发出去（微信 /
        邮件 / 内网盘），不经过任何第三方中继，与 IMPLEMENTATION_PLAN「``/share`` 不纳入
        v0.1 命令面板（与"无第三方中继"冲突）」一致。上传 gist 必须由调用方**显式**要求，
        客户端还需先做本机二次确认，本模块不做任何隐式上传。

        导出路径沿用 pi 的默认位置（不指定路径，避免触碰"导出必须落在项目内"的校验）。
        """
        self._require_writable()
        exported = self.export_html(None)
        path = str(exported.get("path") or "")
        if not path:
            raise PimacError(
                ErrorCode.INTERNAL_ERROR,
                "导出会话 HTML 失败，无法创建分享链接。",
                details={"sessionId": self._ensure_session_id()},
            )
        session_id = self._ensure_session_id()
        if not upload:
            self._audit.record(
                actor="user",
                action="pi.share",
                argv=["share"],
                project=self.project_id,
                result="ok",
                detail={"path": path, "uploaded": False},
            )
            return {"sessionId": session_id, "path": path, "uploaded": False}
        result = create_gist(path, description=description or f"PiMac session {session_id}")
        self._audit.record(
            actor="user",
            action="pi.share",
            argv=["share"],
            project=self.project_id,
            result="ok",
            detail={"url": result["url"], "path": path, "uploaded": True},
        )
        return {
            "sessionId": session_id,
            "url": result["url"],
            "gistId": result["id"],
            "path": path,
            "uploaded": True,
        }

    def _rebind_after_branch(self) -> str:
        """fork / clone 之后 pi 已切到新会话：清空 turn、重置流、广播新会话。"""
        with self._lock:
            self.turn = None
            self.state = STATE_READY
        self._stream.reset(self.project_id)
        state = self._publish_state()
        session_id = str(state.get("sessionId") or self.session_id or "")
        if session_id:
            self.session_id = session_id
        self._publish(
            {
                "type": "session.switched",
                "id": uuid.uuid4().hex,
                "projectId": self.project_id,
                "sessionId": self.session_id or "",
            }
        )
        return self.session_id or ""

    # ---- 权限回传 -------------------------------------------------------
    def deliver_permission(self, request: PermissionRequest) -> None:
        if request.answer is None:
            raise PimacError(ErrorCode.UI_REQUEST_INVALID, "该权限请求没有有效答案。")
        self.ensure_started()
        self.rpc.fire(build_ui_response(request.permission_id, request.answer))
        self._audit.record(
            actor="user",
            action="ui.answer",
            argv=["extension_ui_response", request.kind],
            project=self.project_id,
            result="ok",
            detail={"permissionId": request.permission_id, "answer": request.answer},
        )
        # 作答只广播终态（ui.resolved）：同一 permissionId 绝不再发一次 ui.request，
        # 否则客户端会把它当成"新卡"重复弹卡/重复作答。
        self._publish(request.to_resolved())

    # ---- pi 事件 -------------------------------------------------------
    def _handle_invalid(self, raw: str, reason: str) -> None:
        self._audit.record(
            actor="picore",
            action="rpc.parse_error",
            argv=["stdout"],
            project=self.project_id,
            result="error",
            error=reason,
            detail={"raw": raw[:200]},
        )

    def _handle_exit(self, code: int | None, *, generation: int | None = None) -> None:
        # 上一代进程的退出回调迟到（restart 时 stop() → start() 已经换了新进程）：
        # 丢掉它，否则会把新 runtime 当成崩溃、广播一条假的 turn.ended 并让
        # 两端弹出「进程意外退出」。
        if generation is not None and generation != self._generation:
            return
        with self._lock:
            crashed = self.state in {STATE_BUSY, STATE_READY, STATE_STARTING}
            turn = self.turn
            if crashed:
                self.state = STATE_CRASHED
                self.last_error = ErrorCode.PI_CRASHED.value
                # 崩溃收尾必须清 turn 并广播 turn.ended：否则下一轮 prompt 永远撞
                # AGENT_BUSY，各端也停在「正在处理」不再恢复。
                self.turn = None
                self.pending_tools.clear()
            rpc = self._rpc
        if rpc is not None:
            rpc.fail_all(ErrorCode.PI_CRASHED, f"pi 进程退出（code={code}）。")
        if crashed:
            self._permissions.close_turn(self.project_id, turn.turn_id if turn else None, reason="pi-crashed")
            with self._lock:
                for batch in self._stream.flush(project_id=self.project_id):
                    self._publish(batch)
                if turn is not None:
                    self._publish(
                        {
                            "type": "turn.ended",
                            "projectId": self.project_id,
                            "turnId": turn.turn_id,
                            "messageId": turn.message_id,
                            "status": "error",
                            "reason": "pi-crashed",
                            "error": {
                                "code": ErrorCode.PI_CRASHED.value,
                                "message": f"pi 进程意外退出（code={code}），本轮已中断。",
                            },
                            "endedAt": self._clock(),
                        }
                    )
            self._publish(
                {
                    "type": "event",
                    "event": "pi.exit",
                    "projectId": self.project_id,
                    "payload": {"code": code, "stderrTail": self._stderr_tail()},
                }
            )

    def _stderr_tail(self) -> list[str]:
        process = self._process
        return list(process.stderr_tail) if process else []

    def _handle_message(self, message: dict[str, Any]) -> None:
        rpc = self._rpc
        if rpc is not None and rpc.handle(message):
            return
        msg_type = str(message.get("type", ""))

        if msg_type == "agent_start":
            with self._lock:
                self.state = STATE_BUSY
            payload = {
                "type": "event",
                "event": "agent_start",
                "projectId": self.project_id,
                "payload": message,
            }
            self._publish(payload)
            return

        if msg_type == "message_update":
            delta = event_utils.extract_delta(message)
            if delta is None:
                return
            turn_id = self.turn.turn_id if self.turn else "outside-turn"
            # 真实 pi 的 message_update 不带 message id，按轮次造一个稳定 id，
            # 否则各轮共用一个 id 会被客户端当成重复 seq 丢弃。
            message_id = self._turn_scoped_message_id(delta["messageId"])
            batches = self._stream.feed(
                self.project_id, turn_id, message_id, delta["text"], delta["kind"]
            )
            for batch in batches:
                self._publish(batch)
            return

        if msg_type.startswith("tool_execution"):
            tool = event_utils.extract_tool_event(message)
            if tool is None:
                return
            if tool["phase"] == "start" and tool["toolCallId"]:
                with self._lock:
                    self.pending_tools[tool["toolCallId"]] = {"name": tool["name"], "args": tool["args"]}
            if tool["phase"] == "end":
                with self._lock:
                    self.pending_tools.pop(tool["toolCallId"], None)
            self._publish(
                {
                    "type": "event",
                    "event": f"tool_execution_{tool['phase']}",
                    "projectId": self.project_id,
                    "payload": {
                        "toolCallId": tool["toolCallId"],
                        "name": tool["name"],
                        "args": tool["args"],
                        "result": tool["result"],
                        "error": tool["error"],
                        "isError": tool["isError"],
                    },
                }
            )
            return

        if msg_type == "extension_ui_request":
            self._open_permission(message)
            return

        if msg_type in {"session_created", "session_switched"}:
            session_id = _extract_session_id(message)
            with self._lock:
                if session_id:
                    self.session_id = session_id
            self._publish(
                {
                    "type": "session.created" if msg_type == "session_created" else "session.switched",
                    "projectId": self.project_id,
                    "sessionId": session_id or (self.session_id or ""),
                }
            )
            return

        if msg_type == "message_end":
            # assistant 消息收口：把 pi 的 usage 单独广播一帧，前端用来在消息下方显示
            # ↑输入 ↓输出 R缓存 $成本（pi TUI footer 的同一份数据）。
            self._publish_message_usage(message)
            self._publish(event_utils.normalize_event({**message, "projectId": self.project_id}))
            return

        if msg_type in {"agent_settled", "agent_end"}:
            # fake_pi 发 agent_settled；真实 pi 0.74 的末尾是 turn_end → agent_end，
            # 没有 agent_settled。只认前者会让真机上的 turn 永远停在 busy。
            # agent_end 还带整份 messages，顺手算出会话级累计用量（口径同 pi footer）。
            if msg_type == "agent_end":
                self._publish_session_usage(message.get("messages"))
            self._finish_turn(reason="settled")
            return

        self._publish(event_utils.normalize_event({**message, "projectId": self.project_id}))

    def _turn_scoped_message_id(self, raw: str) -> str:
        """真实 pi 的事件不带 message id，统一按轮次造一个稳定的 id。

        不能沿用 ``message-unknown``：客户端按 messageId 记 seq 去重，而
        StreamAggregator 的 seq 每轮从 1 重算，共用 id 会让第二轮起被判成重复整段丢弃。
        """
        candidate = (raw or "").strip()
        if candidate and candidate != "message-unknown":
            return candidate
        turn_id = self.turn.turn_id if self.turn else "outside-turn"
        return f"{turn_id}-assistant"

    def _publish_message_usage(self, event: Mapping[str, Any]) -> None:
        """把单条 assistant 消息的 token 用量广播出去（前端画在消息底部）。"""
        usage = event_utils.extract_usage(event)
        if usage is None:
            return
        self._publish(
            {
                "type": "usage.message",
                "projectId": self.project_id,
                "turnId": self.turn.turn_id if self.turn else "outside-turn",
                "messageId": self._turn_scoped_message_id(str(usage.get("messageId") or "")),
                "model": usage["model"] or self.model_id,
                "provider": usage["provider"],
                "stopReason": usage["stopReason"],
                "usage": usage["usage"],
                "contextWindow": self.context_window,
            }
        )

    def _publish_session_usage(self, messages: Any) -> None:
        """会话级累计用量 + 上下文占用百分比（对口 pi footer 的 ``↑ ↓ R W $ 6.7%/131k``）。"""
        totals = event_utils.sum_usage(messages)
        # 上下文占用看「最近一次请求的 prompt 体量」：input + 命中的缓存读写，
        # 不是把历史累加（累加会轻易超过窗口，那是总计不是占用）。
        last_context_tokens = 0
        if isinstance(messages, (list, tuple)):
            for message in messages:
                if not isinstance(message, Mapping) or str(message.get("role", "")) != "assistant":
                    continue
                usage = message.get("usage")
                if not isinstance(usage, Mapping):
                    continue
                last_context_tokens = sum(
                    int(usage.get(key) or 0) for key in ("input", "cacheRead", "cacheWrite")
                )
        context_window = self.context_window
        percent = round(min(100.0, last_context_tokens / context_window * 100), 1) if context_window else 0.0
        self._publish(
            {
                "type": "usage.session",
                "projectId": self.project_id,
                "sessionId": self.session_id or "",
                "model": self.model_id,
                "contextWindow": context_window,
                "contextTokens": last_context_tokens,
                "contextPercent": percent,
                "usage": totals,
            }
        )

    def _finish_turn(self, *, reason: str) -> None:
        # flush 与 turn.ended 必须和 tick() 共用同一把锁，否则会出现：
        # ticker 线程先从 StreamAggregator 取走尾巴 delta（已出锁），pi 读线程
        # 先 flush（此时 pending 已空）并广播 turn.ended，随后 ticker 才广播那条
        # delta。客户端收到「已结束」后又收到流式增量，把 isStreaming 重新置真，
        # 界面永远停在「正在处理」，但服务端状态其实已是 ready。
        plan_check: tuple[str, str] | None = None
        with self._lock:
            turn = self.turn
            self.turn = None
            self.state = STATE_READY
            for batch in self._stream.flush(project_id=self.project_id):
                self._publish(batch)
            if turn is not None:
                self._permissions.close_turn(self.project_id, turn.turn_id, reason="turn-ended")
                self._publish(
                    {
                        "type": "turn.ended",
                        "projectId": self.project_id,
                        "turnId": turn.turn_id,
                        "messageId": turn.message_id,
                        "status": _turn_status(reason),
                        "reason": reason,
                        "endedAt": self._clock(),
                    }
                )
                if self.plan_mode and _turn_status(reason) == "done":
                    plan_check = (turn.turn_id, turn.message_id)
        # 校验要跑 git，必须在锁外做（持锁时 git status 会把 ticker 也堵住）。
        if plan_check is not None:
            self._check_plan_violation(*plan_check)

    def _plan_paths(self) -> set[str]:
        """当前工作树改动路径集合（探测回调缺失或失败时给空集，绝不抛错）。"""
        guard = self._plan_guard
        if guard is None:
            return set()
        try:
            found = guard(self.project_id)
        except Exception:  # noqa: BLE001 - 校验失败不能反噬正常对话
            return set()
        if not isinstance(found, Mapping):
            return set()
        return {str(item) for item in found.get("paths") or []}

    def _check_plan_violation(self, turn_id: str, message_id: str) -> None:
        """Plan 模式的事后校验：说好「只出计划」，结束时就对一遍工作树。

        pi 侧没有原生只读模式，``PLAN_MODE_PREFIX`` 只是 prompt 文本约束，模型想改
        照样能改——所以这里补一道 PiCore 侧硬校验：只统计本轮**新增**的改动路径，
        与基线做差集，命中就广播 ``plan.violation`` 并记审计。宁可让用户看到一次
        「计划模式这轮改了 N 个文件」的告警，也不要让他以为工作树没被动过。
        """
        baseline = self._plan_baseline
        self._plan_baseline = None
        if baseline is None:
            return
        touched = sorted(self._plan_paths() - baseline)
        if not touched:
            return
        payload = {"count": len(touched), "paths": touched[:10]}
        self._publish(
            {
                "type": "event",
                "event": "plan.violation",
                "projectId": self.project_id,
                "turnId": turn_id,
                "messageId": message_id,
                "payload": payload,
            }
        )
        self._audit.record(
            actor="picore",
            action="plan.violation",
            argv=["plan_mode"],
            project=self.project_id,
            result="error",
            detail={"turnId": turn_id, **payload},
        )

    def _open_permission(self, message: Mapping[str, Any]) -> None:
        normalized = event_utils.normalize_ui_request(message)
        turn = self.turn
        if normalized is None:
            self._publish(
                {
                    "type": "event",
                    "event": "ui.unsupported",
                    "projectId": self.project_id,
                    "payload": dict(message),
                }
            )
            self._audit.record(
                actor="picore",
                action="ui.unsupported",
                argv=["extension_ui_request"],
                project=self.project_id,
                result="error",
                error=ErrorCode.UI_REQUEST_UNSUPPORTED.value,
                detail={"raw": dict(message)},
            )
            return
        command: str | None = None
        with self._lock:
            for tool in reversed(list(self.pending_tools.values())):
                command = event_utils.extract_command(tool["args"])
                if command:
                    break
        explain = translate_command(command) if command else None
        permission_id = normalized["permissionId"] or None
        if permission_id and self._permissions.find(permission_id) is not None:
            # 同一 permissionId 已在册：只投递一次，重复事件不再建卡、不再广播。
            return
        request = self._permissions.open(
            project_id=self.project_id,
            kind=normalized["kind"],
            payload=normalized["payload"],
            turn_id=turn.turn_id if turn else None,
            message_id=turn.message_id if turn else None,
            explain=explain,
            raw_event=normalized["raw"],
            permission_id=normalized["permissionId"] or None,
        )
        payload = request.to_dict()
        payload["projectId"] = self.project_id
        self._publish(payload)
        self._audit.record(
            actor="picore",
            action="ui.request",
            argv=["extension_ui_request", normalized["kind"]],
            project=self.project_id,
            result="ok",
            detail={"permissionId": request.permission_id, "command": command},
        )

    def tick(self) -> None:
        # 与 _finish_turn 共用锁：保证「取增量 + 广播」是一个原子段，
        # 绝不会有一条 stream.delta 落到 turn.ended 之后。
        with self._lock:
            for batch in self._stream.tick():
                if batch.get("projectId") == self.project_id:
                    self._publish(batch)


def _turn_status(reason: str) -> str:
    """把内部结束原因映射到协议里的 ``status``（done / aborted / error）。"""
    normalized = (reason or "").lower()
    if "abort" in normalized or "cancel" in normalized:
        return "aborted"
    if any(token in normalized for token in ("error", "crash", "timeout", "fail")):
        return "error"
    return "done"


def _extract_session_id(message: Mapping[str, Any]) -> str | None:
    for key in ("sessionId", "session_id"):
        value = message.get(key)
        if isinstance(value, str) and value:
            return value
    for container in ("result", "session"):
        nested = message.get(container)
        if isinstance(nested, Mapping):
            for key in ("sessionId", "session_id", "id"):
                value = nested.get(key)
                if isinstance(value, str) and value:
                    return value
    return None


class Supervisor:
    """所有项目 runtime 的注册表与统一 tick / shutdown 入口。"""

    def __init__(
        self,
        *,
        settings: Settings,
        audit: AuditLog,
        stream: StreamAggregator,
        permissions: PermissionCenter,
        publish: Callable[[dict[str, Any]], None],
        secrets: SecretStore | None = None,
        clock: Callable[[], float] = time.time,
        plan_mode_seed: Callable[[str], bool] | None = None,
        plan_mode_persist: Callable[[str, bool], None] | None = None,
        session_prefs_seed: Callable[[str], Mapping[str, Any]] | None = None,
        session_prefs_persist: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self.settings = settings
        self.audit = audit
        self.stream = stream
        self.permissions = permissions
        self._publish_raw = publish
        self.secrets = secrets
        self._clock = clock
        self._lock = threading.RLock()
        self._runtimes: dict[str, ProjectRuntime] = {}
        #: 新建 runtime 时读取该项目的 Plan 模式初值（Engine 从 state.json 读）
        self._plan_mode_seed = plan_mode_seed
        self._plan_mode_persist = plan_mode_persist
        #: 模型 / 思考等级的初值与落盘（Engine 从 state.json 读写）
        self._session_prefs_seed = session_prefs_seed
        self._session_prefs_persist = session_prefs_persist
        #: 每轮 prompt 开始前的检查点钩子 ``(project_id, turn_id, label)``；
        #: 由 Engine 装配（workspace 在 supervisor 之后创建）。
        self.checkpoint_hook: Callable[[str, str, str], None] | None = None
        #: 工作树改动探测 ``(project_id) -> {count, paths}``；Plan 模式事后校验用。
        #: 同样由 Engine 在 workspace 建好后装配。
        self.plan_guard: Callable[[str], Mapping[str, Any] | None] | None = None

    def publish(self, message: dict[str, Any]) -> None:
        payload = dict(message)
        payload.setdefault("ts", self._clock())
        # Bridge 协议要求每条消息都带 id（见 protocol/bridge.schema.json）。
        payload.setdefault("id", uuid.uuid4().hex)
        self._publish_raw(payload)

    def register(self, path: str | Path) -> ProjectRuntime:
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_dir():
            raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目目录不存在。", details={"path": str(resolved)})
        project = Project(project_id=project_id_for(resolved), name=resolved.name, path=resolved)
        with self._lock:
            runtime = self._runtimes.get(project.project_id)
            if runtime is None:
                runtime = ProjectRuntime(
                    project,
                    settings=self.settings,
                    audit=self.audit,
                    stream=self.stream,
                    permissions=self.permissions,
                    publish=self.publish,
                    secrets=self.secrets,
                    clock=self._clock,
                    checkpoint_hook=self.checkpoint_hook,
                    plan_mode_persist=self._plan_mode_persist,
                    session_prefs_seed=self._session_prefs_seed,
                    session_prefs_persist=self._session_prefs_persist,
                    plan_guard=self.plan_guard,
                )
                if self._plan_mode_seed is not None:
                    with contextlib.suppress(Exception):
                        runtime.plan_mode = bool(self._plan_mode_seed(project.project_id))
                self._runtimes[project.project_id] = runtime
            return runtime

    def get(self, project_id: str) -> ProjectRuntime:
        with self._lock:
            runtime = self._runtimes.get(project_id)
        if runtime is None:
            raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
        return runtime

    def find(self, project_id: str) -> ProjectRuntime | None:
        with self._lock:
            return self._runtimes.get(project_id)

    def runtimes(self) -> list[ProjectRuntime]:
        with self._lock:
            return list(self._runtimes.values())

    def list(self) -> list[dict[str, Any]]:
        return [runtime.status() for runtime in self.runtimes()]

    def tick(self) -> None:
        for runtime in self.runtimes():
            runtime.tick()
        self.permissions.expire()

    def shutdown(self) -> None:
        for runtime in self.runtimes():
            runtime.stop(reason="shutdown")
