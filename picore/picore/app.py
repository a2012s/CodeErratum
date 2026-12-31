"""应用装配：把各服务组装成一个 ``Engine``，供 HTTP / WS / CLI 共用。

启动顺序即依赖顺序：配置 → 审计 → 设备/配对 → 流式/权限 → supervisor → 工作区 →
会话 → 连接表。任何一步失败都应立刻抛出，不做"半启动"。
"""

from __future__ import annotations

import logging
import os
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from .api.ws import ConnectionManager
from .audit import AuditLog
from .config import PROTOCOL_VERSION, SERVER_VERSION, Settings, StateStore
from .devices import DeviceRegistry
from .errors import ErrorCode, PimacError
from .pairing import PairingManager
from .permissions import PermissionCenter, PermissionRequest
from .probes import run_probe
from .providers import KIND_CONFIG, KIND_SECRET, kind_of
from .rpc.supervisor import Supervisor
from .secrets import SecretStore, collect_from_env
from .sessions import SessionStore
from .stream import StreamAggregator
from .tasks import BackgroundTaskManager
from .workspace import WorkspaceService, ensure_git_available

logger = logging.getLogger("picore")

TICK_INTERVAL = 0.02
HOUSEKEEPING_INTERVAL = 1.0
# housekeeping 每秒跑一次，检查点全量清理按天节流，避免频繁起 git 进程。
CHECKPOINT_PRUNE_INTERVAL = 86400.0


def _bootstrap_token(settings: Settings) -> str | None:
    """确定本地 token：环境变量优先，其次持久化文件（0600），最后随机生成。

    评审修正 B8 / PRD §7.5：token 明文只出现在这个 0600 文件与环境变量中，
    **永不**写入 ``state.json``，**永不**进日志。
    """
    if settings.token:
        return settings.token
    if settings.readonly:
        return None
    token_path = settings.base_dir / "token"
    try:
        settings.base_dir.mkdir(parents=True, exist_ok=True)
        if token_path.exists():
            existing = token_path.read_text(encoding="utf-8").strip()
            if existing:
                os.chmod(token_path, 0o600)
                return existing
        token = secrets.token_urlsafe(32)
        token_path.write_text(token + "\n", encoding="utf-8")
        os.chmod(token_path, 0o600)
        logger.info("已生成新的本地 token，写入 %s（权限 0600）", token_path)
        return token
    except OSError as exc:  # 极端情况：目录不可写，退化为内存 token
        logger.warning("无法持久化 token（%s），本次运行使用临时 token。", exc)
        return secrets.token_urlsafe(32)


class Engine:
    """全局单例式的服务容器。测试里可以并行创建多个实例。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.started_at = time.time()
        self.settings.token = _bootstrap_token(self.settings)

        self.state = StateStore(self.settings.state_path)
        self.state.load()

        self.audit = AuditLog(self.settings.audit_log_path)
        if self.settings.token:
            self.audit.add_secret(self.settings.token)

        # B8：API Key 只在内存（来源是 macOS 客户端 Keychain 的推送），重启即失效。
        self.secrets = SecretStore(collect_from_env(self.settings._env))  # noqa: SLF001 - 受限白名单
        for value in self.secrets.values():
            self.audit.add_secret(value)

        self.devices = DeviceRegistry(self.state)
        self.pairing = PairingManager(
            self.devices,
            ttl=self.settings.pairing_ttl,
            approve_window=self.settings.pair_approve_window,
        )
        self.stream = StreamAggregator(
            interval_ms=self.settings.stream_interval_ms,
            max_chars=self.settings.stream_max_chars,
            ring_size=self.settings.stream_ring_size,
        )
        self.permissions = PermissionCenter(
            timeout=self.settings.ui_request_timeout,
            on_close=self._on_permission_close,
        )
        self.connections = ConnectionManager()
        self.supervisor = Supervisor(
            settings=self.settings,
            audit=self.audit,
            stream=self.stream,
            permissions=self.permissions,
            publish=self.connections.broadcast,
            secrets=self.secrets,
            plan_mode_seed=self.stored_plan_mode,
            plan_mode_persist=self._remember_plan_mode,
            session_prefs_seed=self.stored_session_prefs,
            session_prefs_persist=self._remember_session_prefs,
        )
        self.workspace = WorkspaceService(
            self.audit,
            max_file_bytes=self.settings.max_file_bytes,
            max_diff_lines=self.settings.max_diff_lines,
        )
        # 后台任务（B5 扩展契约）：PiCore 本地直传命令，不经 shell；不依赖 pi RPC。
        self.tasks = BackgroundTaskManager(
            self.workspace,
            self.audit,
            publish=self.supervisor.publish,
        )
        # 每轮 prompt 开始前打一份工作树检查点（workspace 晚于 supervisor 创建，这里补挂）
        self.supervisor.checkpoint_hook = self._checkpoint_for_turn
        # Plan 模式事后校验：说好「只出计划」，轮次结束就对一遍工作树（见 supervisor）。
        self.supervisor.plan_guard = self._plan_guard
        self.sessions = SessionStore(
            self.settings.effective_sessions_root,
            open_session_getter=self._open_session_ids,
        )
        self._ticker: threading.Thread | None = None
        self._stop = threading.Event()
        self._pi_version: str | None = None
        self._pi_version_probed = False
        # -inf：保证启动后第一次 housekeeping 就补跑一次检查点清理；不能写 0.0，
        # monotonic() 是开机计时，小数值会让「now - 0 < 一天」直接跳过首次清理。
        self._last_checkpoint_prune = float("-inf")
        self._lock = threading.RLock()

    # ---- 只读属性 -------------------------------------------------------
    @property
    def settings_version(self) -> str:
        return SERVER_VERSION

    @property
    def settings_protocol(self) -> str:
        return PROTOCOL_VERSION

    # ---- 生命周期 -------------------------------------------------------
    def start(self) -> "Engine":
        self.settings.base_dir.mkdir(parents=True, exist_ok=True)
        self.settings.logs_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if self._ticker is None:
                self._stop.clear()
                self._ticker = threading.Thread(target=self._run_ticker, name="picore-ticker", daemon=True)
                self._ticker.start()
        if not self.pi_available():
            logger.warning(
                "未找到 pi 可执行文件（PI_BIN=%s）。创建项目/对话时会返回 PI_NOT_FOUND，"
                "可用 PI_BIN 指定绝对路径，或安装 pi 后重启 PicCore。",
                self.settings.pi_bin,
            )
        self.audit.record(
            actor="picore",
            action="server.start",
            argv=["picore"],
            project=None,
            result="ok",
            detail={
                "host": self.settings.host,
                "port": self.settings.port,
                "readonly": self.settings.readonly,
                "protocolVersion": PROTOCOL_VERSION,
                "serverVersion": SERVER_VERSION,
            },
        )
        return self

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            ticker = self._ticker
            self._ticker = None
        if ticker is not None:
            ticker.join(timeout=2.0)
        self.tasks.shutdown()
        self.supervisor.shutdown()
        self.audit.record(actor="picore", action="server.stop", argv=["picore"], project=None, result="ok")

    def _run_ticker(self) -> None:
        last_housekeeping = 0.0
        while not self._stop.is_set():
            try:
                self.supervisor.tick()
                now = time.monotonic()
                if now - last_housekeeping >= HOUSEKEEPING_INTERVAL:
                    last_housekeeping = now
                    self._housekeeping()
            except Exception:  # noqa: BLE001 - ticker 不允许因单次异常退出
                logger.exception("ticker 单次循环异常")
            self._stop.wait(TICK_INTERVAL)

    def _housekeeping(self) -> None:
        # 周期任务：supervisor.tick() 在 ticker 主体里跑；这里只做低频维护。
        logger.debug("housekeeping: projects=%d", len(self.supervisor.runtimes()))
        self._prune_checkpoints_daily()

    def _prune_checkpoints_daily(self) -> None:
        """按天对已注册项目做一次检查点清理（``checkpoint_prune``）。

        打点路径只在「本轮有新检查点」时才 prune：一个长期不打点的仓库（工作树一直
        干净）永远走不到那段代码，旧 ref 以及它们钉住的对象会一直留着。这里按天补
        一遍兜底，单个项目失败只记日志，不影响 ticker。
        """
        now = time.monotonic()
        if now - self._last_checkpoint_prune < CHECKPOINT_PRUNE_INTERVAL:
            return
        self._last_checkpoint_prune = now
        for project in list(self.workspace.projects()):
            try:
                self.workspace.checkpoint_prune(project.project_id, actor="picore")
            except PimacError:
                logger.debug("checkpoint: prune skipped project=%s", project.project_id, exc_info=True)

    # ---- 辅助 -----------------------------------------------------------
    def _open_session_ids(self) -> Iterable[str]:
        ids = []
        for runtime in self.supervisor.runtimes():
            if runtime.session_id:
                ids.append(runtime.session_id)
        return ids

    # ---- Plan 模式持久化（state.json → settings.planMode）----------------
    def stored_plan_mode(self, project_id: str) -> bool:
        """读某项目上次落盘的 Plan 模式开关（缺省 False）。

        存在 ``state.json`` 的 ``settings.planMode`` 字典里，键是 projectId。
        刻意不做成全局布尔：用户常在 A 项目开计划模式、在 B 项目直接干活，
        一个全局开关会让另一侧莫名被拦。
        """
        with self.state.locked():
            settings = self.state.data.get("settings")
            settings = settings if isinstance(settings, Mapping) else {}
            modes = settings.get("planMode")
            modes = modes if isinstance(modes, Mapping) else {}
            return bool(modes.get(project_id, False))

    def _remember_plan_mode(self, project_id: str, enabled: bool) -> None:
        """把 Plan 模式写回 state.json（原子替换 + .bak，见 StateStore.save）。"""

        def mutate(data: dict[str, Any]) -> None:
            settings = data.setdefault("settings", {})
            if not isinstance(settings, dict):
                settings = {}
                data["settings"] = settings
            modes = settings.setdefault("planMode", {})
            if not isinstance(modes, dict):
                modes = {}
                settings["planMode"] = modes
            modes[project_id] = bool(enabled)

        self.state.update(mutate)

    def stored_session_prefs(self, project_id: str) -> dict[str, Any]:
        """读某项目上次落盘的模型与思考等级（可能为空字典）。

        存在 ``state.json`` 的 ``settings.sessionPrefs`` 里，键是 projectId，值形如
        ``{"provider": "anthropic", "modelId": "claude-sonnet", "thinkingLevel": "high"}``。
        和 Plan 模式一样按项目存：不同项目的任务性质不同，模型与思考等级常不一样。
        """
        with self.state.locked():
            settings = self.state.data.get("settings")
            settings = settings if isinstance(settings, Mapping) else {}
            prefs = settings.get("sessionPrefs")
            prefs = prefs if isinstance(prefs, Mapping) else {}
            value = prefs.get(project_id)
            return dict(value) if isinstance(value, Mapping) else {}

    def _remember_session_prefs(self, project_id: str, prefs: Mapping[str, Any]) -> None:
        """把模型 / 思考等级写回 state.json（原子替换 + .bak，见 StateStore.save）。

        这些值只是「重启后要重放的意图」，权威值仍以 pi 的 ``get_state`` 回读为准：
        pi 明确拒绝（模型下架、provider 不匹配）时界面上看到的就是 pi 的真值。
        """

        def mutate(data: dict[str, Any]) -> None:
            settings = data.setdefault("settings", {})
            if not isinstance(settings, dict):
                settings = {}
                data["settings"] = settings
            table = settings.setdefault("sessionPrefs", {})
            if not isinstance(table, dict):
                table = {}
                settings["sessionPrefs"] = table
            table[project_id] = {
                "provider": str(prefs.get("provider") or ""),
                "modelId": str(prefs.get("modelId") or ""),
                "thinkingLevel": str(prefs.get("thinkingLevel") or ""),
            }

        self.state.update(mutate)

    # ---- 检查点跨端同步（HTTP 入口统一走这里，保证广播不丢）---------------
    def checkpoint_delete(self, project_id: str, checkpoint_id: str, *, actor: str = "picore") -> dict[str, Any]:
        """删除检查点 ref，并广播 ``checkpoint.deleted``。

        历史上删除只走 HTTP，不做任何广播：同一账号下的另一台设备（Mac ↔ 手机）
        列表里会留着一条点开即 404 的「幽灵快照」。广播放在 Engine 层而不是路由层，
        是为了让所有入口（HTTP、将来的 CLI）行为一致。
        """
        result = self.workspace.checkpoint_delete(project_id, checkpoint_id, actor=actor)
        self.supervisor.publish(
            {
                "type": "event",
                "event": "checkpoint.deleted",
                "projectId": project_id,
                "payload": {"checkpointId": checkpoint_id},
            }
        )
        return result

    def checkpoint_restore(
        self,
        project_id: str,
        checkpoint_id: str,
        *,
        force: bool = False,
        actor: str = "picore",
    ) -> dict[str, Any]:
        """回退工作树到检查点，并广播 ``checkpoint.restored``。

        回退会改写工作树：其他设备的改动列表、检查点列表必须跟着刷新，否则界面会
        展示一份已经不存在的工作树状态。
        """
        result = self.workspace.checkpoint_restore(project_id, checkpoint_id, force=force, actor=actor)
        self.supervisor.publish(
            {
                "type": "event",
                "event": "checkpoint.restored",
                "projectId": project_id,
                "payload": {
                    "checkpointId": checkpoint_id,
                    "commit": result.get("commit", ""),
                    "removed": result.get("removed", 0),
                    # 未跟踪文件不返回给别的设备，它们只在回退这台机器的工作树里，
                    # 但「还剩几个」必须广播出去，否则其他端看到干净状态会误判。
                    "untrackedCount": result.get("untrackedCount", 0),
                },
            }
        )
        return result

    def _plan_guard(self, project_id: str) -> dict[str, Any] | None:
        """Plan 模式校验用的工作树概览；非 git 项目或读失败时返回 None（静默跳过）。

        路径上限 200 只影响 JSON 体积：runtime 侧广播时还会再截到 10 条，
        但做基线差集必须拿到完整集合，否则「第 11 个文件被改」会被漏掉。
        """
        try:
            return self.workspace.worktree_change_paths(project_id, limit=200)
        except PimacError:
            return None

    def _checkpoint_for_turn(self, project_id: str, turn_id: str, label: str) -> None:
        """每轮 prompt 前打工作树检查点；非 git 仓库静默跳过。

        两个保留性约束（历史上缺失会导致仓库单调膨胀）：
        - 工作树干净（``status --porcelain`` 为空）时**不打点**：那种 commit 的 tree
          与上一轮完全相同，只有 commit ID 不同，纯冗余；
        - 打完点按 ``CHECKPOINT_KEEP_RECENT`` / ``CHECKPOINT_KEEP_DAYS`` 清理旧 ref，
          否则每轮一个 ref 会让对应对象永不被 ``git gc`` 回收。
        """
        runtime = self.supervisor.find(project_id)
        if runtime is None:
            return
        try:
            project = self.workspace.get(project_id)
        except PimacError:
            project = self.workspace.register(runtime.project.path)
        if not self.workspace.worktree_has_changes(project.project_id):
            logger.debug("checkpoint: worktree clean, skip project=%s turn=%s", project_id, turn_id)
            return
        result = self.workspace.checkpoint_create(project.project_id, turn_id, label or "")
        if result:
            self.supervisor.publish(
                {
                    "type": "event",
                    "event": "checkpoint.created",
                    "projectId": project_id,
                    "turnId": turn_id,
                    "payload": result,
                }
            )
            try:
                self.workspace.checkpoint_prune(project.project_id, actor="picore")
            except PimacError:
                # 清理失败不能影响这一轮对话本身。
                logger.warning("checkpoint: prune failed project=%s", project_id, exc_info=True)

    def _on_permission_close(self, request: PermissionRequest, reason: str) -> None:
        # 关闭/超时同样只广播 ui.resolved 终态；不得再发 ui.request。
        self.connections.broadcast(request.to_resolved())

    # ---- API Key（B8） ---------------------------------------------------
    def store_secret(self, name: str, value: str, *, actor: str = "picore") -> dict[str, Any]:
        """写入一个白名单 API Key：只进内存，审计只记键名与结果。"""
        try:
            key = self.secrets.set(name, value)
        except PimacError as exc:
            self.audit.record(
                actor=actor,
                action="secret.set",
                argv=["secrets", "set"],
                result="error",
                error=exc.code.value,
                detail={"name": (name or "").strip()[:64]},
            )
            raise
        # 值注册进脱敏表：即使别处误记，也不会出现明文。
        self.audit.add_secret(value)
        self.audit.record(
            actor=actor,
            action="secret.set",
            argv=["secrets", "set", key],
            result="ok",
            detail={"name": key},
        )
        return self._secret_view(key)

    def remove_secret(self, name: str, *, actor: str = "picore") -> dict[str, Any]:
        try:
            existed = self.secrets.delete(name)
        except PimacError as exc:
            self.audit.record(
                actor=actor,
                action="secret.delete",
                argv=["secrets", "delete"],
                result="error",
                error=exc.code.value,
                detail={"name": (name or "").strip()[:64]},
            )
            raise
        key = (name or "").strip()
        self.audit.record(
            actor=actor,
            action="secret.delete",
            argv=["secrets", "delete", key],
            result="ok",
            detail={"name": key, "existed": existed},
        )
        return {"name": key, "deleted": existed}

    def secret_snapshot(self) -> list[dict[str, Any]]:
        """对外清单：键名 + 分类 + 显示值。

        ``secret`` 型只有 ``***`` + 尾 4 位；``config`` 型（端点 / api version 等）
        明文回显——用户必须能确认 key 会被发到哪个域名。
        """
        return self.secrets.snapshot()

    def probe_secret(self, name: str, value: str | None = None, *, actor: str = "picore") -> dict[str, Any]:
        """探活一个密钥：``value`` 为空时用内存里已存的那个。

        用户的心智是"我刚粘了个 key，想先试试通不通再决定存不存"，所以这里
        优先测调用方递进来的明文；没有才回退到内存里的已存值。审计只记键名、
        结论与状态码，**不记值**，值同时注册进脱敏表。
        """
        key = (name or "").strip()
        candidate = (value or "").strip()
        source = "input"
        if not candidate:
            stored = self.secrets.probe_value(key)
            candidate = (stored or "").strip()
            source = "stored"
        if not candidate:
            raise PimacError(
                ErrorCode.BAD_REQUEST,
                message="没有可测试的密钥：输入框为空，PiCore 内存里也没有这个键。",
                details={"name": key},
            )

        result = run_probe(key, candidate)
        # 先把值登记进脱敏表，再记审计——顺序反了万一 result 里带出明文就漏了。
        self.audit.add_secret(candidate)
        self.audit.record(
            actor=actor,
            action="secret.probe",
            argv=["secrets", "probe", key],
            detail={
                "name": key,
                "source": source,
                "outcome": result.get("outcome"),
                "status": result.get("status"),
            },
        )
        result["source"] = source
        return result

    def _secret_view(self, name: str) -> dict[str, Any]:
        """单个键的对外视图（写/删成功后的回执）。"""
        kind = kind_of(name) or KIND_SECRET
        view: dict[str, Any] = {"name": name, "kind": kind}
        if kind == KIND_CONFIG:
            view["masked"] = None
            view["value"] = self.secrets.plain_value(name)
        else:
            view["masked"] = self.secrets.masked_hint(name)
        return view

    def _pi_argv_prefix(self) -> list[str] | None:
        """去掉 ``--mode rpc`` 的启动前缀；解析失败返回 None（不抛异常）。"""
        try:
            argv = self.settings.resolve_pi_argv()
        except PimacError:
            return None
        if argv[-2:] == ["--mode", "rpc"]:
            return argv[:-2]
        return argv

    def pi_available(self) -> bool:
        argv = self._pi_argv_prefix()
        if not argv:
            return False
        # 脚本模式（PI_BIN=*.py）下 argv[0] 是解释器，必须校验脚本本身是否存在
        if len(argv) > 1 and argv[1].endswith(".py"):
            return Path(argv[1]).expanduser().exists()
        binary = argv[0]
        if os.path.sep in binary:
            return Path(binary).expanduser().exists()
        from shutil import which

        return which(binary) is not None

    def pi_bin_display(self) -> str:
        """用于 health / 日志展示的实际启动命令前缀。"""
        argv = self._pi_argv_prefix()
        return " ".join(argv) if argv else (self.settings.pi_bin or "pi")

    def pi_version(self) -> str | None:
        with self._lock:
            if self._pi_version_probed:
                return self._pi_version
            self._pi_version_probed = True
        argv = self._pi_argv_prefix()
        if not argv:
            return None
        try:
            completed = subprocess.run(
                [*argv, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode == 0:
            text = (completed.stdout or completed.stderr or "").strip().splitlines()
            self._pi_version = text[0].strip() if text else None
        return self._pi_version

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "serverVersion": SERVER_VERSION,
            "protocolVersion": PROTOCOL_VERSION,
            "mode": "readonly" if self.settings.readonly else "full",
            "piBin": self.pi_bin_display(),
            "piAvailable": self.pi_available(),
            "piVersion": self.pi_version(),
            "gitAvailable": ensure_git_available(),
            "projects": len(self.supervisor.runtimes()),
            "sessions": len(self.sessions.list_sessions(limit=1000)),
            "connections": self.connections.count(),
            "uptime": round(time.time() - self.started_at, 3),
            "sessionsRoot": str(self.settings.effective_sessions_root),
        }
