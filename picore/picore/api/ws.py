"""WebSocket 通道：hello 握手、协议版本协商、消息分发、断点续传补发。

红线（IMPLEMENTATION_PLAN 第 2 节）：视图层不持进程与 Pipe —— 所有对 pi 的操作
都必须经过本模块转成 RPC 命令。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .auth import AuthContext, authenticate_ws
from ..paths import resolve_export_path
from ..errors import ErrorCode, PimacError

SERVER_CAPABILITIES = {
    "session": True,
    "turn": True,
    "stream": True,
    "ui": True,
    "fs": True,
    "git": True,
    # B5 扩展：PiCore 本地后台任务（启动/查询/取消 + task.updated 事件）。
    "backgroundTasks": True,
}

PROTOCOL_MAJOR = "1"

# 兼容别名：协议真源（protocol/bridge.schema.json）用 snake_case，
# 早先客户端用过 camelCase，服务端两种都接收，回包统一按 schema 命名。
TYPE_ALIASES = {
    "getMessages": "get_messages",
    "newSession": "new_session",
    "switchSession": "switch_session",
    "getState": "get_state",
    "getAvailableModels": "get_available_models",
    "setModel": "set_model",
    "cycleModel": "cycle_model",
    "setThinkingLevel": "set_thinking_level",
    "cycleThinkingLevel": "cycle_thinking_level",
    "setPlanMode": "set_plan_mode",
    "setSessionName": "set_session_name",
    "exportHtml": "export_html",
    "getSessionStats": "get_session_stats",
    "forkSession": "fork_session",
    "cloneSession": "clone_session",
    "getForkMessages": "get_fork_messages",
    "shareSession": "share_session",
    "getSessionTree": "get_session_tree",
}

#: 只读模式（PI_WEB_TOKEN=off）下必须拒绝的命令：都会改变 pi 的状态或写盘。
WRITE_COMMANDS = {
    "prompt",
    "steer",
    "abort",
    "new_session",
    "switch_session",
    "compact",
    "set_model",
    "cycle_model",
    "set_thinking_level",
    "cycle_thinking_level",
    "set_plan_mode",
    "set_session_name",
    "export_html",
    "fork_session",
    "clone_session",
    "share_session",
}


def _major(version: str | None) -> str:
    if not version:
        return ""
    return str(version).split(".")[0]


def _origin_of(connection: ClientConnection) -> tuple[str, str]:
    """按连接信息推断用户消息来源 ``(origin, originLabel)``。

    优先认 hello 里的 clientKind；缺失时按认证身份回落：配对设备的 token 说明是手机端，
    静态 token（或本机直连）说明是 Mac 壳，其余按接口调用处理。
    """
    kind = (connection.client_kind or "").strip().lower()
    device_kind = (connection.auth.device_kind or "").strip().lower()
    # 静态 token 场景 auth 会造一个 device_kind="mac"、name="local" 的占位身份，
    # 那里的 name 不是设备名（取来展示会变成「来自 local」），只在真实配对设备上采用。
    paired = bool(device_kind) and device_kind != "mac"
    device_name = (connection.auth.device_name or "").strip() if paired else ""
    if kind in {"mac", "macos", "desktop", "app"}:
        return "mac", device_name
    if kind in {"pwa", "web", "mobile", "ios", "android"}:
        return "pwa", device_name
    if paired:
        return "pwa", device_name
    if device_kind == "mac" or connection.auth.is_local:
        return "mac", device_name
    return "api", device_name


#: 导出落点校验与 REST 端点共用同一份实现，避免两条入口校验不一致。
_resolve_export_path = resolve_export_path


@dataclass
class ClientConnection:
    websocket: WebSocket
    loop: asyncio.AbstractEventLoop
    client_id: str
    auth: AuthContext
    queue: asyncio.Queue[str] = field(default_factory=lambda: asyncio.Queue(maxsize=2048))
    connected_at: float = field(default_factory=time.time)
    dropped: int = 0
    #: hello.clientKind 原样保存（mac / pwa / unknown），用于给用户消息标注来源。
    client_kind: str = ""

    def push(self, message: Mapping[str, Any]) -> None:
        payload = json.dumps(message, ensure_ascii=False, default=str)
        try:
            self.queue.put_nowait(payload)
        except asyncio.QueueFull:
            self.dropped += 1


class ConnectionManager:
    """线程安全的连接注册表：可以从任意线程广播。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._connections: dict[str, ClientConnection] = {}

    def add(self, connection: ClientConnection) -> None:
        with self._lock:
            self._connections[connection.client_id] = connection

    def remove(self, client_id: str) -> None:
        with self._lock:
            self._connections.pop(client_id, None)

    def broadcast(self, message: Mapping[str, Any]) -> None:
        with self._lock:
            connections = list(self._connections.values())
        for connection in connections:
            try:
                connection.loop.call_soon_threadsafe(connection.push, dict(message))
            except RuntimeError:
                with self._lock:
                    self._connections.pop(connection.client_id, None)

    def count(self) -> int:
        with self._lock:
            return len(self._connections)

    def local_sessions(self) -> int:
        with self._lock:
            return sum(1 for item in self._connections.values() if item.auth.is_local)


def create_ws_router(*, app_state) -> APIRouter:
    router = APIRouter()
    manager: ConnectionManager = app_state.connections
    engine = app_state.engine

    @router.websocket("/api/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        try:
            auth = authenticate_ws(websocket, engine.settings, engine.devices)
        except PimacError as exc:
            await websocket.accept()
            await websocket.send_text(
                json.dumps(
                    {"type": "error", "id": uuid.uuid4().hex, "error": exc.to_object()},
                    ensure_ascii=False,
                )
            )
            await websocket.close(code=4401)
            return
        await websocket.accept()
        connection = ClientConnection(
            websocket=websocket,
            loop=asyncio.get_running_loop(),
            client_id=f"{int(time.time() * 1000)}-{id(websocket)}",
            auth=auth,
        )
        manager.add(connection)
        sender = asyncio.create_task(_sender_loop(connection))

        try:
            raw = await asyncio.wait_for(websocket.receive_text(), timeout=15.0)
            hello = _parse(raw)
            if hello is None or hello.get("type") != "hello":
                await _reject(websocket, PimacError(ErrorCode.BAD_REQUEST, "首帧必须是 hello。"))
                return
            client_protocol = str(hello.get("protocolVersion") or "")
            if client_protocol and _major(client_protocol) != PROTOCOL_MAJOR:
                await _reject(
                    websocket,
                    PimacError(
                        ErrorCode.PROTOCOL_VERSION_UNSUPPORTED,
                        f"协议版本不兼容：客户端 {client_protocol}，服务端 {engine.settings_protocol}。",
                        details={"client": client_protocol, "server": engine.settings_protocol},
                    ),
                )
                return
            ack = {
                "type": "hello.ack",
                "id": hello.get("id") or "",
                "serverVersion": engine.settings_version,
                "protocolVersion": engine.settings_protocol,
                "piVersion": engine.pi_version(),
                "mode": "readonly" if engine.settings.readonly else "full",
                "clientKind": hello.get("clientKind") or "unknown",
                "capabilities": dict(SERVER_CAPABILITIES),
                "ts": time.time(),
            }
            connection.client_kind = str(hello.get("clientKind") or "")
            await connection.queue.put(json.dumps(ack, ensure_ascii=False))
            # 断点续传：hello.lastSeq = {messageId: seq}
            project_id = hello.get("projectId")
            last_seq = hello.get("lastSeq") or {}
            turn_id = hello.get("turnId")
            if project_id and isinstance(last_seq, dict) and engine.supervisor.find(str(project_id)):
                runtime = engine.supervisor.find(str(project_id))
                resolved_turn = turn_id or (runtime.turn.turn_id if runtime and runtime.turn else None)
                if resolved_turn:
                    for message in engine.stream.resend_for_last_seqs(
                        str(project_id), str(resolved_turn), {str(k): int(v) for k, v in last_seq.items()}
                    ):
                        await connection.queue.put(json.dumps(message, ensure_ascii=False))
            while True:
                raw = await websocket.receive_text()
                message = _parse(raw)
                if message is None:
                    await _send_error(connection, PimacError(ErrorCode.RPC_PARSE_ERROR, "消息不是合法 JSON 对象。"))
                    continue
                await _dispatch(engine, connection, message)
        except (WebSocketDisconnect, asyncio.TimeoutError):
            pass
        except Exception:  # noqa: BLE001 - 连接异常不应拖垮进程
            pass
        finally:
            sender.cancel()
            try:
                await sender
            except (asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                pass
            manager.remove(connection.client_id)
            try:
                await websocket.close()
            except (WebSocketDisconnect, RuntimeError):
                pass

    async def _sender_loop(connection: ClientConnection) -> None:
        try:
            while True:
                payload = await connection.queue.get()
                await connection.websocket.send_text(payload)
        except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
            return

    return router


def _parse(raw: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


async def _send_error(connection: ClientConnection, exc: PimacError, *, reply_to: str | None = None) -> None:
    """回一条 error 帧。

    ``reply_to`` 填触发它的请求 id：客户端做乐观更新时需要知道「这条错误是哪个
    请求失败的」，否则任何一个无关错误都会把界面上待确认的开关一起回滚。握手期
    的早退没有请求 id，留空即可。
    """
    payload: dict[str, Any] = {"type": "error", "id": uuid.uuid4().hex, "error": exc.to_object(), "ts": time.time()}
    if reply_to:
        payload["replyTo"] = reply_to
    await connection.queue.put(json.dumps(payload, ensure_ascii=False))


async def _reject(websocket: WebSocket, exc: PimacError, *, close_code: int = 4400) -> None:
    """握手期拒绝：直接写 socket 再关闭。

    握手早退时 ``_sender_loop`` 还没来得及消费队列，走 ``_send_error`` 只会把错误
    塞进队列然后被取消，客户端永远收不到响应也等不到关闭（表现为连接挂死）。
    """
    await websocket.send_text(
        json.dumps(
            {"type": "error", "id": uuid.uuid4().hex, "error": exc.to_object(), "ts": time.time()},
            ensure_ascii=False,
        )
    )
    await websocket.close(code=close_code)


async def _dispatch(engine, connection: ClientConnection, message: dict[str, Any]) -> None:
    msg_type = str(message.get("type", ""))
    msg_type = TYPE_ALIASES.get(msg_type, msg_type)
    request_id = message.get("id")
    project_id = message.get("projectId")

    def reply(payload: dict[str, Any]) -> None:
        payload.setdefault("id", request_id or "")
        payload.setdefault("replyTo", request_id or "")
        payload.setdefault("ts", time.time())
        if project_id:
            payload.setdefault("projectId", project_id)
        connection.push(payload)

    try:
        if msg_type == "ping":
            reply({"type": "pong", "ts": time.time()})
            return
        if msg_type == "sys.health":
            reply({"type": "sys.health", **engine.health()})
            return
        if not project_id:
            raise PimacError(ErrorCode.BAD_REQUEST, "该消息必须携带 projectId。")
        runtime = engine.supervisor.find(str(project_id))
        if msg_type in WRITE_COMMANDS and connection.auth.readonly:
            raise PimacError(ErrorCode.READ_ONLY_MODE, "当前为只读模式，服务端拒绝执行类请求。")

        if msg_type == "prompt":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            origin, origin_label = _origin_of(connection)
            turn_id = await asyncio.to_thread(
                runtime.prompt,
                message.get("text") or "",
                message.get("images"),
                origin,
                origin_label,
            )
            reply({"type": "result", "action": "prompt", "turnId": turn_id})
            return
        if msg_type == "steer":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            origin, origin_label = _origin_of(connection)
            request = await asyncio.to_thread(
                runtime.steer,
                message.get("text") or "",
                message.get("images"),
                origin,
                origin_label,
            )
            reply({"type": "result", "action": "steer", "requestId": request})
            return
        if msg_type == "abort":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            await asyncio.to_thread(runtime.abort)
            reply({"type": "result", "action": "abort"})
            return
        if msg_type == "get_messages":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.get_messages)
            reply(
                {
                    "type": "messages.result",
                    "sessionId": result.get("sessionId"),
                    "messages": result.get("messages") or [],
                    "result": result,
                }
            )
            return
        if msg_type == "new_session":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.new_session)
            reply({"type": "result", "action": "new_session", "sessionId": result.get("sessionId"), "result": result})
            return
        if msg_type == "switch_session":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.switch_session, str(message.get("sessionId") or ""))
            reply({"type": "result", "action": "switch_session", "sessionId": result.get("sessionId"), "result": result})
            return
        if msg_type == "compact":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.compact, message.get("instructions"))
            reply({"type": "result", "action": "compact", "result": result})
            return
        # ---- 控制面（与 CLI 对齐）-----------------------------------------
        if msg_type == "get_state":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            state = await asyncio.to_thread(runtime.state_snapshot)
            reply({"type": "session.state", **state})
            return
        if msg_type == "get_available_models":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.list_models)
            reply({"type": "result", "action": "get_available_models", "result": result})
            return
        if msg_type == "set_model":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(
                runtime.set_model, str(message.get("provider") or ""), str(message.get("modelId") or "")
            )
            reply({"type": "result", "action": "set_model", "result": result})
            return
        if msg_type == "cycle_model":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.cycle_model)
            reply({"type": "result", "action": "cycle_model", "result": result})
            return
        if msg_type == "set_thinking_level":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.set_thinking_level, str(message.get("level") or ""))
            reply({"type": "result", "action": "set_thinking_level", "result": result})
            return
        if msg_type == "cycle_thinking_level":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.cycle_thinking_level)
            reply({"type": "result", "action": "cycle_thinking_level", "result": result})
            return
        if msg_type == "set_plan_mode":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.set_plan_mode, bool(message.get("enabled")))
            reply({"type": "result", "action": "set_plan_mode", "result": result})
            return
        if msg_type == "set_session_name":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            name = str(message.get("name") or "").strip()
            if not name:
                raise PimacError(ErrorCode.BAD_REQUEST, "会话名称不能为空。")
            if len(name) > 200:
                raise PimacError(ErrorCode.BAD_REQUEST, "会话名称过长（上限 200 字符）。")
            result = await asyncio.to_thread(runtime.rename_session, name)
            reply({"type": "result", "action": "set_session_name", "result": result})
            return
        if msg_type == "export_html":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            output_path = _resolve_export_path(runtime.project.path, message.get("path") or message.get("outputPath"))
            result = await asyncio.to_thread(runtime.export_html, output_path)
            reply({"type": "result", "action": "export_html", "result": result})
            return
        if msg_type == "get_session_stats":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.session_stats)
            reply({"type": "result", "action": "get_session_stats", "result": result})
            return
        # ---- 分叉 / 克隆 / 分享（CLI 的 /fork /clone /tree /share）--------
        if msg_type == "get_fork_messages":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.fork_messages)
            reply({"type": "result", "action": "get_fork_messages", "result": result})
            return
        if msg_type == "fork_session":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            entry_id = str(message.get("entryId") or "").strip()
            if not entry_id:
                raise PimacError(ErrorCode.BAD_REQUEST, "fork_session 需要 entryId。")
            result = await asyncio.to_thread(runtime.fork_session, entry_id)
            reply(
                {
                    "type": "result",
                    "action": "fork_session",
                    "sessionId": result.get("sessionId"),
                    "result": result,
                }
            )
            return
        if msg_type == "clone_session":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(runtime.clone_session)
            reply(
                {
                    "type": "result",
                    "action": "clone_session",
                    "sessionId": result.get("sessionId"),
                    "result": result,
                }
            )
            return
        if msg_type == "share_session":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            result = await asyncio.to_thread(
                runtime.share_session,
                message.get("description"),
                upload=bool(message.get("upload")),
            )
            reply(
                {
                    "type": "result",
                    "action": "share_session",
                    "sessionId": result.get("sessionId"),
                    "result": result,
                }
            )
            return
        if msg_type == "get_session_tree":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            session_id = str(message.get("sessionId") or runtime.session_id or "")
            if not session_id:
                raise PimacError(ErrorCode.BAD_REQUEST, "get_session_tree 需要 sessionId。")
            result = await asyncio.to_thread(engine.sessions.read_tree, session_id)
            reply({"type": "result", "action": "get_session_tree", "result": result})
            return
        if msg_type == "stream.resend":
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            turn_id = str(message.get("turnId") or (runtime.turn.turn_id if runtime.turn else ""))
            message_id = str(message.get("messageId") or "")
            from_seq = int(message.get("lastSeq") or message.get("fromSeq") or 0)
            if not turn_id or not message_id:
                raise PimacError(ErrorCode.BAD_REQUEST, "stream.resend 需要 turnId 与 messageId。")
            reply(engine.stream.resend(str(project_id), turn_id, message_id, from_seq))
            return
        if msg_type == "ui.response":
            permission_id = str(message.get("permissionId") or "")
            answer = message.get("answer")
            if answer is None:
                answer = {
                    "value": message.get("value"),
                    "index": message.get("index"),
                    "text": message.get("text"),
                    "cancelled": message.get("cancelled", False),
                }
            if runtime is None:
                raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
            request = engine.permissions.answer(permission_id, answer)
            await asyncio.to_thread(runtime.deliver_permission, request)
            reply({"type": "result", "action": "ui.response", "permissionId": permission_id})
            return
        raise PimacError(ErrorCode.BAD_REQUEST, f"未知消息类型：{msg_type}", details={"type": msg_type})
    except PimacError as exc:
        await _send_error(connection, exc, reply_to=request_id)
    except Exception as exc:  # noqa: BLE001
        await _send_error(
            connection,
            PimacError(ErrorCode.INTERNAL_ERROR, f"处理消息失败：{exc}"),
            reply_to=request_id,
        )
